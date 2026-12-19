"""editing/gain.py: planning maths, ffmpeg report parsing, and every handler against FakePremiere."""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from editing import NeedsApproval, SkillError, gain, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

ASTATS = """[Parsed_astats_0 @ 0x1] Channel: 1
[Parsed_astats_0 @ 0x1] Peak level dB: -6.020600
[Parsed_astats_0 @ 0x1] RMS level dB: -20.5
[Parsed_astats_0 @ 0x1] Channel: 2
[Parsed_astats_0 @ 0x1] Peak level dB: -inf
[Parsed_astats_0 @ 0x1] RMS level dB: -inf
[Parsed_astats_0 @ 0x1] Overall
[Parsed_astats_0 @ 0x1] Peak level dB: -6.0206
[Parsed_astats_0 @ 0x1] RMS level dB: -23.5
"""


def stereo(peak, rms=-20.0):
    return [{"peak": peak, "rms": rms}, {"peak": peak, "rms": rms}]


class Fixture:
    """A fake Premiere with a Volume level store per clip, and a fake peak per file."""

    def __init__(self, clips=None, selected=("Voice",), peaks=None, levels=None, keyframes=()):
        clips = clips or [("Voice", 0, 5), ("Music", 5, 9)]
        self.fake = FakePremiere(make_timeline(video=[], audio=[clips], selected=selected))
        self.levels = dict(levels or {})
        self.peaks = peaks or {}
        self.keyframes = set(keyframes)
        self.fake.on("nimbusGainRead", self.read).on("nimbusGainSet", self.set)
        self.fake.on("nimbusGainClipEnabled", self.enable).on("nimbusGainTrackMute", self.mute)
        self.fake.on("nimbusGainSolo", self.solo).on("nimbusGainFixMono", self.fix)
        self.patch = mock.patch.object(gain, "measure_audio", self.measure)
        self.patch.start()

    def close(self):
        self.patch.stop()

    def clip(self, op):
        return self.fake.timeline["tracks"]["audio"][op["t"]]["clips"][op["c"]]

    def read(self, a):
        rows = []
        for op in json.loads(a["clipsJson"]):
            n = op["name"]
            rows.append({"t": op["t"], "c": op["c"], "ok": True, "name": n, "levelDb": self.levels.get(n, 0.0),
                         "keyframes": 3 if n in self.keyframes else 0})
        return {"results": rows}

    def set(self, a):
        rows = []
        for op in json.loads(a["opsJson"]):
            self.levels[op["name"]] = op["levelDb"]
            rows.append({"t": op["t"], "c": op["c"], "ok": True, "levelDb": op["levelDb"], "verified": True})
        return {"results": rows}

    def enable(self, a):
        rows = []
        for op in json.loads(a["opsJson"]):
            self.clip(op)["enabled"] = op["enabled"]
            rows.append({"ok": True, "enabled": op["enabled"], "verified": True})
        return {"results": rows}

    def mute(self, a):
        for i in json.loads(a["tracksJson"]):
            self.fake.timeline["tracks"]["audio"][i]["muted"] = a["muted"]
        return {"results": [{"index": i, "ok": True, "muted": a["muted"], "verified": True} for i in json.loads(a["tracksJson"])]}

    def solo(self, a):
        return {"results": [{"index": o["index"], "ok": True, "solo": o["solo"], "readable": True, "verified": True}
                            for o in json.loads(a["opsJson"])]}

    def fix(self, a):
        return {"effect": a["effectName"], "already": False, "verified": True}

    def measure(self, path, start, dur, stopped=None):
        name = os.path.basename(path)[:-4]
        v = self.peaks.get(name, -10.0)
        return v if isinstance(v, list) else stereo(v)


class Planning(unittest.TestCase):
    def test_parse_db(self):
        self.assertEqual(gain.parse_db("minus 6"), -6)
        self.assertEqual(gain.parse_db("-3 db"), -3)
        self.assertEqual(gain.parse_db("minus one"), -1)
        self.assertEqual(gain.parse_db("2.5"), 2.5)
        self.assertEqual(gain.parse_db("zero"), 0)
        self.assertIsNone(gain.parse_db("loud"))

    def test_amount(self):
        self.assertEqual(gain.amount_db(), 3)
        self.assertEqual(gain.amount_db(amt="a bit"), 2)
        self.assertEqual(gain.amount_db("4"), 4)
        self.assertEqual(gain.amount_db("a"), 1)

    def test_boost_with_room(self):
        p = gain.plan_level(-10.0, 0.0, 3.0)
        self.assertEqual((p.status, p.target), ("ok", 3.0))
        self.assertAlmostEqual(p.peak_after, -7.0)

    def test_boost_limited_by_headroom(self):
        p = gain.plan_level(-4.0, 0.0, 6.0)          # room is 3.9 dB to -0.1
        self.assertEqual(p.status, "limited")
        self.assertEqual(p.target, 3.9)
        self.assertLessEqual(p.peak_after, gain.CEILING_DB + 1e-9)

    def test_boost_refused_when_already_hot(self):
        p = gain.plan_level(-0.2, 0.0, 3.0)
        self.assertEqual(p.status, "refused")
        self.assertIn("already peaks", p.reason)

    def test_already_clipping_never_boosted(self):
        self.assertEqual(gain.plan_level(2.0, 0.0, 1.0).status, "refused")

    def test_cut_never_checked(self):
        self.assertEqual(gain.plan_level(None, 0.0, -6.0).status, "ok")

    def test_unmeasured_boost_refused_unless_forced(self):
        self.assertEqual(gain.plan_level(None, 0.0, 3.0).status, "refused")
        self.assertEqual(gain.plan_level(None, 0.0, 3.0, force=True).status, "ok")

    def test_premiere_maximum(self):
        p = gain.plan_level(-60.0, 10.0, 20.0)
        self.assertEqual((p.status, p.target), ("limited", 15.0))

    def test_no_change(self):
        self.assertEqual(gain.plan_level(-10.0, 2.0, 2.02).status, "nochange")

    def test_normalize(self):
        p = gain.plan_normalize(-9.0, 0.0)
        self.assertEqual((p.status, p.target), ("ok", 8.0))
        self.assertAlmostEqual(p.peak_after, -1.0)
        p = gain.plan_normalize(3.0, 0.0)           # a hot clip comes down
        self.assertEqual(p.target, -4.0)
        self.assertEqual(gain.plan_normalize(-1.0, 0.0).status, "nochange")
        self.assertEqual(gain.plan_normalize(-70.0, 0.0).status, "limited")   # too quiet for +15 dB
        self.assertEqual(gain.plan_normalize(-120.0, 0.0).status, "skipped")
        self.assertEqual(gain.plan_normalize(None, 0.0).status, "skipped")

    def test_parse_astats(self):
        ch = gain.parse_astats(ASTATS)
        self.assertEqual(len(ch), 2)
        self.assertAlmostEqual(ch[0]["peak"], -6.0206, places=3)
        self.assertEqual(ch[1]["rms"], -120.0)
        self.assertAlmostEqual(gain.peak_of(ch), -6.0206, places=3)
        self.assertEqual(gain.parse_astats("nothing here"), [])

    def test_classify(self):
        self.assertEqual(gain.classify_channels(gain.parse_astats(ASTATS)), "left_only")
        self.assertEqual(gain.classify_channels([{"peak": -3, "rms": -60}, {"peak": -3, "rms": -20}]), "right_only")
        self.assertEqual(gain.classify_channels(stereo(-3)), "balanced")
        self.assertEqual(gain.classify_channels([{"peak": -3, "rms": -20}]), "mono_source")
        self.assertEqual(gain.classify_channels([{"peak": -90, "rms": -95}] * 2), "silent")

    def test_mono_effect(self):
        self.assertEqual(gain.mono_effect("left_only"), gain.COPY_LEFT)
        self.assertEqual(gain.mono_effect("right_only"), gain.COPY_RIGHT)
        self.assertIsNone(gain.mono_effect("balanced"))
        self.assertEqual(gain.mono_effect("balanced", "right"), gain.COPY_RIGHT)


class Handlers(unittest.TestCase):
    def run_text(self, text, fx, approved=False):
        cmd, slots = match(text)
        return run_command(cmd, slots, ctx=fx.fake.context(approved=approved))

    def test_louder_with_room_is_one_set_call(self):
        fx = Fixture(peaks={"Voice": -12.0})
        self.addCleanup(fx.close)
        msg = self.run_text("make this louder by 4 db", fx)
        self.assertEqual(fx.levels["Voice"], 4.0)
        self.assertIn("Raised Voice by 4.0 dB", msg)
        self.assertIn("peak now -8.0 dBFS", msg)
        self.assertEqual(len(fx.fake.called("nimbusGainSet")), 1)
        self.assertEqual(len(fx.fake.called("nimbusTimeline")), 1)      # one snapshot, one read, one write

    def test_louder_limited_says_why(self):
        fx = Fixture(peaks={"Voice": -3.0})
        self.addCleanup(fx.close)
        msg = self.run_text("make this louder by 6 db", fx)
        self.assertEqual(fx.levels["Voice"], 2.9)
        self.assertIn("Limited", msg)
        self.assertIn("-0.1 dBFS", msg)

    def test_louder_refused_changes_nothing(self):
        fx = Fixture(peaks={"Voice": -0.1})
        self.addCleanup(fx.close)
        with self.assertRaises(SkillError) as e:
            self.run_text("make this louder", fx)
        self.assertIn("already peaks", str(e.exception))
        self.assertEqual(fx.fake.called("nimbusGainSet"), [])

    def test_allow_clipping_tool(self):
        fx = Fixture(peaks={"Voice": -0.1})
        self.addCleanup(fx.close)
        run_tool("gain_adjust", {"by_db": 3, "allow_clipping": "true"}, ctx=fx.fake.context())
        self.assertEqual(fx.levels["Voice"], 3.0)

    def test_quieter_skips_measuring(self):
        fx = Fixture(levels={"Voice": 0.0})
        self.addCleanup(fx.close)
        with mock.patch.object(gain, "measure_audio", side_effect=AssertionError("no ffmpeg needed")):
            msg = self.run_text("make this quieter by 6 db", fx)
        self.assertEqual(fx.levels["Voice"], -6.0)
        self.assertIn("Lowered Voice by 6.0 dB", msg)

    def test_boost_counts_existing_clip_level(self):
        fx = Fixture(peaks={"Voice": -10.0}, levels={"Voice": -6.0})     # peaks at -16 now
        self.addCleanup(fx.close)
        self.run_text("make this louder by 20 db", fx)
        self.assertEqual(fx.levels["Voice"], 9.9)                         # room to -0.1 is 9.9 dB total

    def test_keyframed_clip_left_alone(self):
        fx = Fixture(keyframes=("Voice",))
        self.addCleanup(fx.close)
        with self.assertRaises(SkillError) as e:
            self.run_text("make this quieter", fx)
        self.assertIn("keyframes", str(e.exception))
        self.assertEqual(fx.fake.called("nimbusGainSet"), [])

    def test_set_level_and_reset(self):
        fx = Fixture(levels={"Voice": -4.0})
        self.addCleanup(fx.close)
        msg = self.run_text("set the volume to minus 6 db", fx)
        self.assertEqual(fx.levels["Voice"], -6.0)
        self.assertIn("Set Voice to -6.0 dB", msg)
        self.run_text("reset the volume", fx)
        self.assertEqual(fx.levels["Voice"], 0.0)

    def test_normalize_to_default_and_custom(self):
        fx = Fixture(peaks={"Voice": -9.0})
        self.addCleanup(fx.close)
        msg = self.run_text("normalize this", fx)
        self.assertEqual(fx.levels["Voice"], 8.0)
        self.assertIn("peak now -1.0 dBFS", msg)
        self.run_text("normalize to minus 3 db", fx)
        self.assertEqual(fx.levels["Voice"], 6.0)

    def test_normalize_already_done(self):
        fx = Fixture(peaks={"Voice": -1.0})
        self.addCleanup(fx.close)
        self.assertIn("Nothing to change", self.run_text("normalize this", fx))

    def test_normalize_silent_clip_refused(self):
        fx = Fixture(peaks={"Voice": -120.0})
        self.addCleanup(fx.close)
        with self.assertRaises(SkillError):
            self.run_text("normalize this", fx)

    def test_whole_track_normalize_needs_approval_when_big(self):
        clips = [(f"C{i}", i, i + 1) for i in range(8)]
        fx = Fixture(clips=clips, selected=(), peaks={f"C{i}": -9.0 for i in range(8)})
        self.addCleanup(fx.close)
        with self.assertRaises(NeedsApproval):
            run_tool("gain_peak_normalize", {"track": 1}, ctx=fx.fake.context())
        self.assertEqual(fx.fake.called("nimbusGainSet"), [])
        msg = run_tool("gain_peak_normalize", {"track": 1}, ctx=fx.fake.context(approved=True))
        self.assertIn("Normalized 8 clips", msg)
        self.assertEqual(len(fx.levels), 8)

    def test_playhead_fallback_and_nothing_there(self):
        fx = Fixture(selected=())
        self.addCleanup(fx.close)
        fx.fake.timeline["playhead"] = 6.0
        fx.peaks["Music"] = -20.0
        self.run_text("make this louder", fx)
        self.assertEqual(list(fx.levels), ["Music"])
        fx.fake.timeline["playhead"] = 50.0
        with self.assertRaises(SkillError):
            self.run_text("make this louder", fx)

    def test_locked_track_is_skipped(self):
        fx = Fixture()
        self.addCleanup(fx.close)
        fx.fake.timeline["tracks"]["audio"][0]["locked"] = True
        with self.assertRaises(SkillError) as e:
            self.run_text("make this quieter", fx)
        self.assertIn("locked", str(e.exception))

    def test_linked_audio_of_selected_video(self):
        fx = Fixture(selected=())
        self.addCleanup(fx.close)
        fx.fake.timeline["tracks"]["video"] = [{"index": 0, "name": "V1", "locked": False, "muted": False, "targeted": True,
                                                 "clips": [{"index": 0, "name": "Voice", "start": 0.0, "end": 5.0, "inPoint": 0.0,
                                                            "outPoint": 5.0, "selected": True, "enabled": True, "speed": 1.0}]}]
        self.run_text("make this quieter", fx)
        self.assertEqual(list(fx.levels), ["Voice"])

    def test_failed_verification_is_reported_not_claimed(self):
        fx = Fixture()
        self.addCleanup(fx.close)
        fx.fake.on("nimbusGainSet", lambda a: {"results": [{"t": 0, "c": 0, "ok": True, "levelDb": 0.0, "verified": False}]})
        with self.assertRaises(SkillError) as e:
            self.run_text("make this quieter", fx)
        self.assertIn("Premiere reports", str(e.exception))

    def test_measure_report(self):
        fx = Fixture(peaks={"Voice": -4.0}, levels={"Voice": -2.0})
        self.addCleanup(fx.close)
        msg = self.run_text("how loud is this", fx)
        self.assertIn("source peak -4.0 dBFS", msg)
        self.assertIn("peaks at -6.0 dBFS", msg)
        self.assertIn("5.9 dB of headroom", msg)
        self.assertEqual(fx.fake.called("nimbusGainSet"), [])

    def test_mute_and_unmute_clip(self):
        fx = Fixture()
        self.addCleanup(fx.close)
        self.assertIn("Muted Voice", self.run_text("mute this", fx))
        self.assertFalse(fx.fake.timeline["tracks"]["audio"][0]["clips"][0]["enabled"])
        self.assertIn("already muted", self.run_text("mute this", fx))
        self.assertIn("Unmuted Voice", self.run_text("unmute this", fx))
        self.assertTrue(fx.fake.timeline["tracks"]["audio"][0]["clips"][0]["enabled"])

    def test_mute_track(self):
        fx = Fixture()
        self.addCleanup(fx.close)
        self.assertEqual(self.run_text("mute a1", fx), "Muted A1, confirmed in Premiere.")
        self.assertTrue(fx.fake.timeline["tracks"]["audio"][0]["muted"])
        self.assertIn("already muted", self.run_text("mute audio 1", fx))
        self.assertIn("Unmuted A1", self.run_text("unmute a1", fx))
        with self.assertRaises(SkillError) as e:
            self.run_text("mute a5", fx)
        self.assertIn("A5", str(e.exception))

    def test_solo(self):
        fx = Fixture()
        fx.fake.timeline["tracks"]["audio"].append(dict(fx.fake.timeline["tracks"]["audio"][0], index=1, name="A2", clips=[]))
        self.addCleanup(fx.close)
        msg = self.run_text("solo a2", fx)
        self.assertIn("Soloed A2 and unsoloed the others", msg)
        ops = json.loads(fx.fake.called("nimbusGainSolo")[0]["opsJson"])
        self.assertEqual(ops, [{"index": 0, "solo": False}, {"index": 1, "solo": True}])
        self.run_text("clear solo", fx)
        self.assertTrue(all(not o["solo"] for o in json.loads(fx.fake.called("nimbusGainSolo")[1]["opsJson"])))

    def test_solo_state_unreadable_is_not_claimed(self):
        fx = Fixture()
        self.addCleanup(fx.close)
        fx.fake.on("nimbusGainSolo", lambda a: {"results": [{"index": 0, "ok": True, "solo": None, "readable": False, "verified": False}]})
        self.assertIn("could not confirm", self.run_text("solo a1", fx))

    def test_fix_mono_picks_the_good_side(self):
        fx = Fixture(peaks={"Voice": [{"peak": -6, "rms": -20}, {"peak": -120, "rms": -120}]})
        self.addCleanup(fx.close)
        msg = self.run_text("fix the mono audio", fx)
        call = fx.fake.called("nimbusGainFixMono")[0]
        self.assertEqual(call["effectName"], gain.COPY_LEFT)
        self.assertIn("only the left channel", msg)

    def test_fix_mono_nothing_to_fix(self):
        fx = Fixture(peaks={"Voice": stereo(-6)})
        self.addCleanup(fx.close)
        with self.assertRaises(SkillError) as e:
            self.run_text("fix the mono audio", fx)
        self.assertIn("both channels", str(e.exception))
        self.assertEqual(fx.fake.called("nimbusGainFixMono"), [])

    def test_fix_mono_forced_side_tool(self):
        fx = Fixture(peaks={"Voice": stereo(-6)})
        self.addCleanup(fx.close)
        run_tool("gain_fix_one_sided", {"use": "right"}, ctx=fx.fake.context())
        self.assertEqual(fx.fake.called("nimbusGainFixMono")[0]["effectName"], gain.COPY_RIGHT)

    def test_tool_names_are_unique_and_prefixed(self):
        from editing import TOOLS, COMMANDS
        names = [t for t in TOOLS if t.startswith("gain_")]
        cmds = [c.name for c in COMMANDS if c.module.endswith("gain")]
        self.assertGreaterEqual(len(names), 6)
        self.assertEqual(set(names) & set(cmds), set())


class Parsing(unittest.TestCase):
    def test_measure_audio_uses_ffmpeg_report(self):
        import types
        fake_video = types.SimpleNamespace(ffmpeg_path=lambda: "ffmpeg",
                                           _run=lambda cmd, timeout=None, stopped=None: types.SimpleNamespace(stderr=ASTATS, returncode=0))
        with mock.patch.dict(sys.modules, {"video": fake_video}), mock.patch.object(os.path, "isfile", return_value=True):
            gain._cache.clear()
            ch = gain.measure_audio("/x/a.mp4", 1.0, 2.0)
        self.assertEqual(len(ch), 2)


if __name__ == "__main__":
    unittest.main()
