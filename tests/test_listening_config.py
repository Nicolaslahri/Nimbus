import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import tempfile
import time
import unittest
from pathlib import Path

from voice.listening import config as K
from voice.listening.core import Config


def write(d, text, name="listening.toml"):
    p = Path(d) / name
    p.write_text(text, encoding="utf-8")
    return p


class Base(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.d = self._td.name
        self.addCleanup(self._td.cleanup)


class Precedence(Base):
    def test_defaults_when_no_file(self):
        cfg = K.load(Path(self.d) / "nope.toml", env={})
        self.assertEqual(cfg.to_dict(), Config().to_dict())
        self.assertTrue(any("not found" in w for w in cfg._warnings))

    def test_default_path_missing_is_silent(self):
        old = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = self.d
        try:
            cfg = K.load(env={})
        finally:
            if old is None:
                del os.environ["XDG_CONFIG_HOME"]
            else:
                os.environ["XDG_CONFIG_HOME"] = old
        self.assertEqual(cfg._warnings, [])

    def test_file_beats_defaults_env_beats_file_profile_beats_env(self):
        p = write(self.d, "[vad]\non = 0.55\n[wake]\nthreshold = 0.6\n")
        cfg = K.load(p, env={})
        self.assertEqual(cfg.vad.on, 0.55)
        cfg = K.load(p, env={"NIMBUS_VAD_ON": "0.65"})
        self.assertEqual(cfg.vad.on, 0.65)
        cfg = K.load(p, env={"NIMBUS_VAD_ON": "0.65"}, profile="tv")
        self.assertEqual(cfg.vad.on, 0.6)           # profile wins over env
        self.assertAlmostEqual(cfg.wake.threshold, 0.7)  # file 0.6 + 0.1 from tv

    def test_env_key_with_underscores_and_types(self):
        cfg = K.load(Path(self.d) / "x", env={
            "NIMBUS_ENDPOINT_SILENCE_MS": "700", "NIMBUS_SPEAKER_ENABLED": "off",
            "NIMBUS_ASR_LANGS": "en, hi ,ta", "NIMBUS_TIMEOUTS_SUSPEND_S": "30"})
        self.assertEqual(cfg.endpoint.silence_ms, 700)
        self.assertIs(cfg.speaker.enabled, False)
        self.assertEqual(cfg.asr.langs, ("en", "hi", "ta"))
        self.assertEqual(cfg.timeouts.suspend_s, 30.0)

    def test_foreign_nimbus_env_ignored_silently(self):
        cfg = K.load(Path(self.d) / "x", env={"NIMBUS_VENV": "/v", "NIMBUS_FOO_BAR": "1",
                                              "NIMBUS_VAD_BOGUS": "1"})
        self.assertEqual([w for w in cfg._warnings if "not found" not in w], [])

    def test_legacy_env(self):
        cfg = K.load(Path(self.d) / "x", env={"NIMBUS_MIC": "3", "NIMBUS_LANGS": "en,hi,fr",
                                              "NIMBUS_WHISPER": "small"})
        self.assertEqual(cfg.audio.source, "3")
        self.assertEqual(cfg.asr.langs, ("en", "hi", "fr"))
        self.assertEqual(cfg.asr.model, "small")

    def test_new_env_beats_legacy(self):
        cfg = K.load(Path(self.d) / "x", env={"NIMBUS_MIC": "3", "NIMBUS_AUDIO_SOURCE": "hw:1"})
        self.assertEqual(cfg.audio.source, "hw:1")

    def test_profile_from_env_and_file(self):
        p = write(self.d, 'profile = "headset"\n')
        self.assertEqual(K.load(p, env={}).aec.mode, "off")
        cfg = K.load(p, env={"NIMBUS_PROFILE": "tv"})
        self.assertEqual(cfg._profile, "tv")
        self.assertEqual(cfg.aec.mode, "auto")


class BadValues(Base):
    def test_wrong_types_and_ranges_fall_back(self):
        p = write(self.d, '[vad]\non = "loud"\noff = 7\nmin_speech_ms = 1.5\n'
                          '[wake]\npatience = true\nthreshold = 0.8\n')
        cfg = K.load(p, env={})
        d = Config()
        self.assertEqual(cfg.vad.on, d.vad.on)
        self.assertEqual(cfg.vad.off, d.vad.off)
        self.assertEqual(cfg.vad.min_speech_ms, d.vad.min_speech_ms)
        self.assertEqual(cfg.wake.patience, d.wake.patience)
        self.assertEqual(cfg.wake.threshold, 0.8)   # good key survives
        self.assertEqual(len(cfg._warnings), 4)

    def test_unknown_keys_dropped_and_reported(self):
        p = write(self.d, "[vad]\nbogus = 1\n[nothing]\nx = 2\n")
        cfg = K.load(p, env={})
        self.assertEqual(sorted(cfg._unknown), ["nothing", "vad.bogus"])
        self.assertEqual(cfg.vad.on, 0.5)
        self.assertIn("unknown key: vad.bogus", K.validate(cfg))

    def test_cross_field_violation_dropped(self):
        p = write(self.d, "[addressee]\nask = 0.9\n[endpoint]\nsilence_ms = 1500\n")
        cfg = K.load(p, env={})
        self.assertEqual(cfg.addressee.ask, 0.40)
        self.assertEqual(cfg.endpoint.silence_ms, 600)
        self.assertEqual(K.validate(cfg)[0:0], [])

    def test_cross_field_ok_in_either_order(self):
        # raising silence_ms needs silence_max_ms raised too, regardless of file order
        p = write(self.d, "[endpoint]\nsilence_ms = 1500\nsilence_max_ms = 2000\n")
        cfg = K.load(p, env={})
        self.assertEqual((cfg.endpoint.silence_ms, cfg.endpoint.silence_max_ms), (1500, 2000))
        self.assertEqual(cfg._warnings, [])

    def test_garbage_file_gives_defaults(self):
        p = write(self.d, "this is [[ not toml ===")
        cfg = K.load(p, env={})
        self.assertEqual(cfg.to_dict(), Config().to_dict())
        self.assertTrue(cfg._warnings)

    def test_binary_file_does_not_raise(self):
        p = Path(self.d) / "b.toml"
        p.write_bytes(b"\xff\xfe\x00\x01")
        cfg = K.load(p, env={})
        self.assertTrue(cfg._warnings)

    def test_bad_env_values(self):
        cfg = K.load(Path(self.d) / "x", env={"NIMBUS_VAD_ON": "abc", "NIMBUS_VAD_OFF": "nan",
                                              "NIMBUS_WAKE_THRESHOLD": "inf",
                                              "NIMBUS_SPEAKER_ENABLED": "maybe"})
        self.assertEqual(cfg.vad.on, 0.5)
        self.assertEqual(cfg.vad.off, 0.35)
        self.assertEqual(cfg.wake.threshold, 0.5)
        self.assertTrue(cfg.speaker.enabled)
        self.assertEqual(len([w for w in cfg._warnings if "dropped" in w]), 4)

    def test_unknown_profile_warns(self):
        cfg = K.load(Path(self.d) / "x", env={}, profile="nope")
        self.assertEqual(cfg._profile, "")
        self.assertTrue(any("profile 'nope'" in w for w in cfg._warnings))

    def test_load_never_raises_on_weird_input(self):
        weird = {"NIMBUS_VAD_ON": "\x00", "NIMBUS_ASR_LANGS": ",,,", "NIMBUS_MIC": "  "}
        cfg = K.load(Path(self.d) / "x", env=weird)
        self.assertEqual(cfg.asr.langs, ("en", "hi"))
        self.assertEqual(cfg.audio.source, "default")


class Profiles(Base):
    def test_tv(self):
        cfg = K.load(Path(self.d) / "x", env={}, profile="tv")
        self.assertEqual(cfg.vad.on, 0.6)
        self.assertAlmostEqual(cfg.wake.threshold, 0.6)
        self.assertEqual(cfg.addressee.act, 0.75)
        self.assertTrue(cfg.speaker.enabled)
        self.assertEqual(cfg._warnings, [w for w in cfg._warnings if "not found" in w])

    def test_headset(self):
        cfg = K.load(Path(self.d) / "x", env={}, profile="headset")
        self.assertEqual(cfg.aec.mode, "off")
        self.assertEqual(cfg.wake.media_bonus, 0.0)
        self.assertEqual(cfg.addressee.media_bonus, 0.0)

    def test_quiet(self):
        cfg = K.load(Path(self.d) / "x", env={}, profile="quiet")
        self.assertLess(cfg.vad.on, Config().vad.on)
        self.assertLess(cfg.wake.threshold, Config().wake.threshold)

    def test_all_builtin_profiles_valid(self):
        for name in K.PROFILES:
            cfg = K.load(Path(self.d) / "x", env={}, profile=name)
            self.assertEqual([w for w in cfg._warnings if "not found" not in w], [], name)
            self.assertEqual(K.validate(cfg), [], name)

    def test_add_clamps_to_unit_interval(self):
        p = write(self.d, "[wake]\nthreshold = 0.95\n")
        cfg = K.load(p, env={}, profile="tv")
        self.assertEqual(cfg.wake.threshold, 1.0)

    def test_user_defined_profile(self):
        p = write(self.d, "[profiles.cafe.vad]\non = 0.7\n[profiles.cafe.wake]\nthreshold = 0.65\n")
        cfg = K.load(p, env={}, profile="cafe")
        self.assertEqual((cfg.vad.on, cfg.wake.threshold, cfg._profile), (0.7, 0.65, "cafe"))


class Validate(Base):
    def test_default_is_clean(self):
        self.assertEqual(K.validate(Config()), [])

    def test_catches_ranges_and_cross_field(self):
        c = Config()
        c.vad.on = 1.5
        c.addressee.ask, c.addressee.act = 0.9, 0.5
        c.endpoint.silence_ms = 5000
        errs = " | ".join(K.validate(c))
        self.assertIn("vad.on", errs)
        self.assertIn("addressee.ask", errs)
        self.assertIn("silence_ms", errs)

    def test_catches_nan(self):
        c = Config()
        c.wake.threshold = float("nan")
        self.assertTrue(any("wake.threshold" in e for e in K.validate(c)))


class RoundTrip(Base):
    def test_dump_load_equal(self):
        c = Config()
        c.vad.on = 0.61
        c.asr.langs = ("en", "hi", "fr")
        c.timeouts.suspend_s = 45.0
        c.audio.source = 'we"ird\\name'
        c.speaker.enabled = False
        p = write(self.d, K.dump(c))
        back = K.load(p, env={})
        self.assertEqual(back._warnings, [])
        self.assertEqual(back.to_dict(), c.to_dict())

    def test_default_round_trip(self):
        p = write(self.d, K.dump(Config()))
        self.assertEqual(K.load(p, env={}).to_dict(), Config().to_dict())

    def test_mini_parser_matches_tomllib(self):
        text = K.dump(Config())
        self.assertEqual(K._mini_toml(text), K.parse_toml(text))
        c = Config()
        c.audio.source = "a#b"
        text = K.dump(c) + "# comment\n"
        self.assertEqual(K._mini_toml(text), K.parse_toml(text))

    def test_mini_parser_errors(self):
        with self.assertRaises(ValueError):
            K._mini_toml("[a]\nnot a pair\n")


class Watch(Base):
    def make(self, text="[vad]\non = 0.5\n"):
        p = write(self.d, text)
        got = []
        w = K.watch(p, got.append, env={}, start=False)
        return p, w, got

    def bump(self, p, text):
        write(self.d, text)
        t = time.time() + 10 * (getattr(self, "_n", 0) + 1)
        self._n = getattr(self, "_n", 0) + 1
        os.utime(p, (t, t))

    def test_unchanged_file_no_callback(self):
        p, w, got = self.make()
        self.assertFalse(w.poll_once())
        self.assertEqual(got, [])

    def test_valid_change_applies_live_key(self):
        p, w, got = self.make()
        self.bump(p, "[vad]\non = 0.62\n")
        self.assertTrue(w.poll_once())
        self.assertEqual(got[0].vad.on, 0.62)
        self.assertEqual(got[0]._restart_required, [])
        self.assertFalse(w.poll_once())             # same stamp, no repeat

    def test_invalid_file_ignored_then_recovers(self):
        p, w, got = self.make()
        self.bump(p, "[vad]\non = 9\n")
        self.assertFalse(w.poll_once())
        self.assertEqual(got, [])
        self.assertEqual(w.rejected, 1)
        self.assertEqual(w.current.vad.on, 0.5)
        self.bump(p, "this = = broken")
        self.assertFalse(w.poll_once())
        self.bump(p, "[vad]\nbogus = 1\n")           # unknown key also rejects
        self.assertFalse(w.poll_once())
        self.assertEqual(w.rejected, 3)
        self.bump(p, "[vad]\non = 0.58\n")
        self.assertTrue(w.poll_once())
        self.assertEqual(got[-1].vad.on, 0.58)

    def test_restart_keys_flagged_not_applied(self):
        p, w, got = self.make()
        self.bump(p, '[vad]\non = 0.55\n[asr]\nmodel = "small"\n[aec]\nmode = "off"\n')
        self.assertTrue(w.poll_once())
        c = got[0]
        self.assertEqual(c.vad.on, 0.55)
        self.assertEqual(c.asr.model, "large-v3-turbo")      # not applied
        self.assertEqual(sorted(c._restart_required), ["aec.mode", "asr.model"])

    def test_only_restart_keys_still_notifies(self):
        p, w, got = self.make()
        self.bump(p, '[asr]\nmodel = "small"\n')
        self.assertTrue(w.poll_once())
        self.assertEqual(got[0]._restart_required, ["asr.model"])

    def test_deleted_file_keeps_config(self):
        p, w, got = self.make()
        p.unlink()
        self.assertFalse(w.poll_once())
        self.assertEqual(w.current.vad.on, 0.5)

    def test_callback_exception_does_not_kill_watcher(self):
        p = write(self.d, "[vad]\non = 0.5\n")

        def boom(c):
            raise RuntimeError("x")
        w = K.watch(p, boom, env={}, start=False)
        self.bump(p, "[vad]\non = 0.6\n")
        self.assertTrue(w.poll_once())
        self.assertIn("callback raised", w.last_error)

    def test_thread_starts_and_stops(self):
        p = write(self.d, "[vad]\non = 0.5\n")
        got = []
        w = K.watch(p, got.append, 0.05, env={})
        try:
            self.bump(p, "[vad]\non = 0.57\n")
            for _ in range(60):
                if got:
                    break
                time.sleep(0.05)
        finally:
            w.stop()
        self.assertTrue(got and got[0].vad.on == 0.57)



class Review(Base):
    def test_user_profile_names_are_case_insensitive(self):
        p = write(self.d, '[profiles.Gaming.vad]\non = 0.77\n')
        cfg = K.load(p, env={}, profile="GAMING")
        self.assertAlmostEqual(cfg.vad.on, 0.77)
        self.assertEqual(cfg._profile, "gaming")

    def test_huge_file_is_not_read(self):
        p = Path(self.d) / "listening.toml"
        p.write_text("# " + "x" * (K.MAX_FILE_BYTES + 10) + "\n[vad]\non = 0.9\n", encoding="utf-8")
        cfg = K.load(p, env={})
        self.assertEqual(cfg.to_dict(), Config().to_dict())
        self.assertTrue(any("larger than" in w for w in cfg._layer_warnings["file"]))


if __name__ == "__main__":
    unittest.main()
