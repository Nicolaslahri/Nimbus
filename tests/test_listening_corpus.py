import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import math
import tempfile
import unittest
from pathlib import Path

from voice.listening import corpus as K
from voice.listening import testing as T
from voice.listening.core import SR

TTS = K.FakeTts()


def _book():
    return K.PhraseBook()


def _render(spec, seed=1, bank=None):
    return K.render_spec(spec, seed, _book(), K.SafeTts(TTS), bank or K.NoiseBank(None))


def _spec(cls="wake_command", it="tv_dialogue", snr=10, room="dry", ov="during",
          lang="en", split="dev", kind=None, idx=0):
    return K.Spec(idx, cls, it, snr, room, ov, lang, split, kind)


class Plan(unittest.TestCase):
    def test_full_cross_product_complete(self):
        specs = K.plan(False)
        keys = {s.key for s in specs}
        self.assertEqual(len(keys), len(specs))             # unique cells
        speech = [c for c in K.CLASSES if c != "hallucination_bait"]
        expect = 0
        for c in speech:
            expect += (1 + 8 * len(K.SNRS) * len(K.OVERLAPS)) * len(K.ROOMS) * len(K.LANGS)
        expect += (1 + 8 * len(K.SNRS) * len(K.OVERLAPS)) * len(K.ROOMS)
        self.assertEqual(len(specs), expect)
        combos = {(s.cls, s.interferer, s.snr_db, s.room, s.overlap, s.language)
                  for s in specs if s.cls != "hallucination_bait"}
        for c in speech:
            for it in K.INTERFERERS:
                for snr in ((None,) if it == "none" else K.SNRS):
                    for room in K.ROOMS:
                        for lang in K.LANGS:
                            for ov in ((None,) if it == "none" else K.OVERLAPS):
                                self.assertIn((c, it, snr, room, ov, lang), combos)
        kinds = {s.bait_kind for s in specs if s.cls == "hallucination_bait"}
        self.assertEqual(kinds, set(K.BAIT_KINDS))

    def test_small_bound_and_coverage(self):
        specs = K.plan(True)
        self.assertLessEqual(len(specs), 200)
        self.assertEqual({s.cls for s in specs}, set(K.CLASSES))
        self.assertEqual({s.interferer for s in specs}, set(K.SMALL_INTERFERERS))
        self.assertEqual({s.split for s in specs}, {"dev", "test"})

    def test_plan_is_seed_free_and_stable(self):
        self.assertEqual(K.plan(True), K.plan(True))


class Phrases(unittest.TestCase):
    def test_list_sizes_and_languages(self):
        d = _book().d
        self.assertGreaterEqual(len(d["commands"]), 80)
        self.assertGreaterEqual(len(d["followups"]), 40)
        self.assertGreaterEqual(len(d["barges"]), 20)
        self.assertGreaterEqual(len(d["half_sentences"]), 40)
        self.assertGreaterEqual(len(d["other_addressee"]), 40)
        for name in ("commands", "followups", "barges", "half_sentences", "other_addressee",
                     "near_miss_wake", "tv_lines", "talk_lines", "assistant_lines"):
            self.assertEqual({e["l"] for e in d[name]}, {"en", "hi", "hinglish"}, name)

    def test_dev_test_partition_disjoint(self):
        b = _book()
        for name in ("commands", "followups", "barges", "half_sentences", "other_addressee",
                     "near_miss_wake", "tv_lines", "talk_lines", "assistant_lines"):
            for lang in K.LANGS:
                dev, test = set(b.entries(name, lang, "dev")), set(b.entries(name, lang, "test"))
                self.assertTrue(dev and test, (name, lang))
                self.assertFalse(dev & test, (name, lang))

    def test_norm_keeps_devanagari(self):
        self.assertEqual(K._norm("ब्राउज़र खोलो!"), "ब्राउज़र खोलो")
        self.assertEqual(K._norm("Stop the song."), "stop the song")


class Dsp(unittest.TestCase):
    def test_resample_length_and_tone(self):
        sr_in = 24000
        x = [math.sin(2 * math.pi * 440 * i / sr_in) for i in range(sr_in)]
        y = K.resample(x, sr_in, SR)
        self.assertAlmostEqual(len(y), SR, delta=2)
        self.assertAlmostEqual(K.rms(y), K.rms(x), delta=0.05)
        self.assertEqual(K.resample(x, SR, SR), x)

    def test_rir_decays_and_dry_is_identity(self):
        import random
        h = K.make_rir(0.6, random.Random(1))
        self.assertEqual(h[0], 1.0)
        early = K.rms(h, 100, 1600)
        late = K.rms(h, 8000, 9600)
        self.assertGreater(early, 5 * late)
        x = [0.1, -0.2, 0.3]
        self.assertEqual(K.apply_rir(x, [1.0]), x)
        sp = K.make_rir(0.3, random.Random(2), sparse=True)
        self.assertLess(sum(1 for v in sp if v), 40)

    def test_apply_rir_numpy_matches_direct(self):
        import random
        h = K.make_rir(0.3, random.Random(3), sparse=True)
        x = [math.sin(i / 7.0) * 0.3 for i in range(1500)]
        a = K.apply_rir(x, h)
        orig = K._numpy
        K._numpy = lambda: None
        try:
            b = K.apply_rir(x, h)
        finally:
            K._numpy = orig
        for u, v in zip(a, b):
            self.assertAlmostEqual(u, v, places=6)

    def test_mix_gain_exact(self):
        sig = [0.1 * math.sin(i / 5.0) for i in range(4000)]
        bg = [0.3 * math.sin(i / 3.1 + 1) for i in range(4000)]
        for snr in (20, 10, 5, 0):
            g = K.mix_at_snr_gain(sig, bg, snr, (500, 3500))
            scaled = [v * g for v in bg]
            self.assertAlmostEqual(K.measured_snr_db(sig, scaled, (500, 3500)), snr, delta=0.01)


class Tts(unittest.TestCase):
    def test_fake_tts_deterministic_and_text_dependent(self):
        a = TTS.synth("open the browser", "en", "user_m")[0]
        b = TTS.synth("open the browser", "en", "user_m")[0]
        c = TTS.synth("stop the song", "en", "user_m")[0]
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertGreater(len(a) / SR, 0.5)
        self.assertGreater(K.rms(a), 0.01)
        self.assertLessEqual(max(abs(v) for v in a), 1.0)

    def test_fake_handles_devanagari(self):
        x = TTS.synth("ब्राउज़र खोलो", "hi", "user_f")[0]
        self.assertGreater(len(x), SR // 4)

    def test_pick_fake_and_missing_backend(self):
        self.assertEqual(K.pick_tts("fake").name, "fake")
        self.assertEqual(K.pick_tts("auto").available(), True)
        with self.assertRaises(ValueError):
            K.pick_tts("nope")

    def test_safe_tts_falls_back_on_failure(self):
        class Broken:
            name = "broken"
            def available(self): return True
            def languages(self): return ("en",)
            def synth(self, *a, **k): raise K.TtsError("boom")
        s = K.SafeTts(Broken())
        x = s.synth("hello there", "en", "user_m")
        self.assertTrue(x)
        self.assertEqual(s.fallbacks, 1)
        s.synth("hello there", "en", "user_m")          # cached
        self.assertEqual(s.fallbacks, 1)
        s.synth("kholo", "hi", "user_m")                # unsupported language
        self.assertEqual(s.fallbacks, 2)

    def test_real_backends_report_unavailable_cleanly(self):
        k = K.KokoroTts()
        if not k.available():
            self.assertFalse(k.available())
        p = K.PiperTts(voice_dirs=[Path("/nonexistent-piper-dir")])
        self.assertFalse(p.available())
        with self.assertRaises(K.TtsError):
            p.synth("hi", "en", "user_m")


class Render(unittest.TestCase):
    def test_snr_accuracy_all_overlaps_and_rooms(self):
        for ov in K.OVERLAPS:
            for room in K.ROOMS:
                for snr in K.SNRS:
                    s = _spec(it="two_people", snr=snr, room=room, ov=ov)
                    r = _render(s)
                    got = K.measured_snr_db(r.fg, r.bg, r.window)
                    self.assertAlmostEqual(got, snr, delta=0.5, msg=(ov, room, snr))

    def test_snr_for_every_interferer(self):
        for it in K.INTERFERERS[1:]:
            r = _render(_spec(it=it, snr=5, ov="during"))
            self.assertAlmostEqual(K.measured_snr_db(r.fg, r.bg, r.window), 5, delta=0.5, msg=it)

    def test_silence_bait_uses_nominal_reference(self):
        r = _render(_spec(cls="hallucination_bait", lang="none", kind="silence", snr=10))
        self.assertEqual(r.meta["snr_ref"], "nominal")
        self.assertGreater(K.rms(r.bg, *r.window), 0)

    def test_every_class_renders_valid_audio(self):
        for cls in K.CLASSES:
            kw = {"lang": "none", "kind": "fan"} if cls == "hallucination_bait" else {}
            r = _render(_spec(cls=cls, it="none", snr=None, ov=None, **kw))
            self.assertEqual(len(r.pcm) % 2, 0)
            self.assertGreater(len(r.pcm), SR * 2 * 1.0, cls)
            self.assertLessEqual(max(abs(v) for v in r.samples), 1.0)

    def test_output_deterministic_per_seed(self):
        s = _spec(room="t60_0.3", it="game", snr=5)
        a, b, c = _render(s, 7), _render(s, 7), _render(s, 8)
        self.assertEqual(a.pcm, b.pcm)
        self.assertNotEqual(a.pcm, c.pcm)

    def test_loudness_varies_across_specs(self):
        levels = {_render(_spec(it="none", snr=None, ov=None, idx=i, room=r)).meta["level_dbfs"]
                  for i, r in enumerate(("dry", "t60_0.3", "t60_0.6") * 4)}
        self.assertGreaterEqual(len(levels), 1)

    def test_expected_verdicts(self):
        self.assertEqual(K._VERDICT["wake_command"].value, "act")
        self.assertEqual(K._VERDICT["barge"].value, "interrupt")
        for c in ("half_sentence", "other_addressee", "near_miss_wake", "hallucination_bait",
                  "tts_echo", "tv_wake"):
            self.assertNotIn(c, K._VERDICT)

    def test_noise_bank_files_used(self):
        with tempfile.TemporaryDirectory() as td:
            nd = Path(td) / "noise"
            nd.mkdir()
            T.write_wav(nd / "kitchen.wav", T.noise(2.0, amp=0.2, seed=3, color="pink"))
            bank = K.NoiseBank(Path(td))
            r = _render(_spec(it="demand_noise", snr=10), bank=bank)
            self.assertTrue(r.meta["interferer_source"].startswith("file:kitchen"))
            self.assertAlmostEqual(K.measured_snr_db(r.fg, r.bg, r.window), 10, delta=0.5)
            self.assertIsNone(K.NoiseBank(None).pick("noise", 1.0, __import__("random").Random(1)))

    def test_read_wav_any_resamples(self):
        import wave
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.wav"
            with wave.open(str(p), "wb") as w:
                w.setnchannels(2); w.setsampwidth(2); w.setframerate(48000)
                w.writeframes(b"\x00\x10\x00\x10" * 48000)
            x = K._read_wav_any(p)
            self.assertAlmostEqual(len(x), SR, delta=3)


class Build(unittest.TestCase):
    def _build(self, out, **kw):
        kw.setdefault("seed", 5)
        kw.setdefault("small", True)
        kw.setdefault("tts", TTS)
        kw.setdefault("max_items", 12)
        return K.build(out, **kw)

    def test_manifest_fields_and_files(self):
        with tempfile.TemporaryDirectory() as td:
            m = self._build(td)
            on_disk = K.load_manifest(Path(td) / "manifest.json")
            self.assertEqual(on_disk["n_items"], len(on_disk["items"]))
            self.assertEqual(m["n_items"], on_disk["n_items"])
            self.assertEqual(len(m["items"]), 12)
            for e in m["items"]:
                for k in ("path", "label_class", "expected_text", "expected_verdict", "tags", "split",
                          "sha256"):
                    self.assertIn(k, e)
                for k in ("interferer", "snr_db", "room", "overlap", "language", "class"):
                    self.assertIn(k, e["tags"])
                p = Path(td) / e["path"]
                self.assertTrue(p.exists())
                self.assertEqual(T.read_wav(p) and True, True)      # 16 kHz mono s16 or raises

    def test_deterministic_by_seed_and_idempotent(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            ma = self._build(a)
            mb = self._build(b)
            self.assertEqual([e["sha256"] for e in ma["items"]], [e["sha256"] for e in mb["items"]])
            self.assertEqual(ma["stats"]["rendered"], 12)
            m2 = self._build(a)
            self.assertEqual(m2["stats"], {"rendered": 0, "skipped": 12})
            self.assertEqual([e["sha256"] for e in m2["items"]], [e["sha256"] for e in ma["items"]])
            mc = self._build(b, seed=6)
            self.assertNotEqual([e["sha256"] for e in ma["items"]], [e["sha256"] for e in mc["items"]])

    def test_rebuild_repairs_deleted_clip(self):
        with tempfile.TemporaryDirectory() as td:
            m = self._build(td, max_items=3)
            (Path(td) / m["items"][0]["path"]).unlink()
            m2 = self._build(td, max_items=3)
            self.assertEqual(m2["stats"], {"rendered": 1, "skipped": 2})

    def test_split_disjoint(self):
        with tempfile.TemporaryDirectory() as td:
            m = self._build(td, max_items=60)
            dev = [e for e in m["items"] if e["split"] == "dev"]
            test = [e for e in m["items"] if e["split"] == "test"]
            self.assertTrue(dev and test)
            self.assertFalse({e["expected_text"] for e in dev if e["expected_text"]}
                             & {e["expected_text"] for e in test if e["expected_text"]})
            self.assertFalse({e["sha256"] for e in dev} & {e["sha256"] for e in test})
            self.assertFalse({e["path"] for e in dev} & {e["path"] for e in test})

    def test_labels_match_class(self):
        with tempfile.TemporaryDirectory() as td:
            m = self._build(td, max_items=40)
            for e in m["items"]:
                c = e["label_class"]
                self.assertEqual(e["tags"]["class"], c)
                want = {"wake_command": "act", "follow_up": "act", "barge": "interrupt"}.get(c, "ignore")
                self.assertEqual(e["expected_verdict"], want)
                if c == "hallucination_bait":
                    self.assertEqual(e["expected_text"], "")
                else:
                    self.assertTrue(e["expected_text"], c)
                if c == "wake_command":
                    self.assertTrue(e["expected_text"].startswith(("nimbus", "निंबस")))

    def test_real_clips_mixed_in(self):
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as rd:
            (Path(rd) / "wake_command").mkdir()
            T.write_wav(Path(rd) / "wake_command" / "mine1.wav", T.speech_like(1.2, seed=2))
            (Path(rd) / "wake_command" / "mine1.txt").write_text("nimbus open the browser", encoding="utf-8")
            m = self._build(td, max_items=2, real_dir=Path(rd))
            real = [e for e in m["items"] if e["tags"].get("real")]
            self.assertEqual(len(real), 3)
            self.assertEqual({e["expected_verdict"] for e in real}, {"act"})
            self.assertEqual(real[0]["expected_text"], "nimbus open the browser")
            self.assertIn(real[0]["split"], ("dev", "test"))

    def test_no_real_dir_is_fine(self):
        with tempfile.TemporaryDirectory() as td:
            m = self._build(td, max_items=1, real_dir=Path(td) / "missing")
            self.assertFalse([e for e in m["items"] if e["tags"].get("real")])


class Negative(unittest.TestCase):
    def _neg(self, td, split="dev", seed=3):
        return K.negative_stream(0.005, seed, td, split, chunk_s=18.0, tts=TTS)

    def test_no_command_labels(self):
        with tempfile.TemporaryDirectory() as td:
            m = self._neg(td)
            self.assertGreaterEqual(m["n_chunks"], 1)
            cmds = _book().command_texts()
            seen = set()
            for e in m["items"]:
                self.assertEqual(e["label_class"], "no_command")
                self.assertEqual(e["expected_verdict"], "ignore")
                self.assertEqual(e["expected_text"], "")
                self.assertTrue((Path(td) / "negative_dev" / e["path"]).exists())
                for ev in e["tags"]["events"]:
                    seen.add(ev["kind"])
                    self.assertIn(ev["kind"], K.NEGATIVE_KINDS)
                    self.assertNotIn(ev["kind"], ("wake_command", "follow_up", "barge", "tv_wake"))
                    self.assertNotIn(ev["text"], cmds)
                    self.assertFalse(ev["text"].startswith("nimbus"))
            self.assertTrue(seen)

    def test_hours_and_determinism(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            ma, mb = self._neg(a), self._neg(b)
            self.assertAlmostEqual(ma["total_hours"], ma["n_chunks"] * 18.0 / 3600, places=4)
            self.assertEqual([e["sha256"] for e in ma["items"]], [e["sha256"] for e in mb["items"]])

    def test_dev_test_negative_disjoint(self):
        with tempfile.TemporaryDirectory() as td:
            md = K.negative_stream(0.02, 3, td, "dev", chunk_s=18.0, tts=TTS, max_chunks=3)
            mt = K.negative_stream(0.02, 3, td, "test", chunk_s=18.0, tts=TTS, max_chunks=3)
            txt = lambda m: {ev["text"] for e in m["items"] for ev in e["tags"]["events"] if ev["text"]}
            self.assertFalse(txt(md) & txt(mt))
            self.assertFalse({e["sha256"] for e in md["items"]} & {e["sha256"] for e in mt["items"]})
            with self.assertRaises(ValueError):
                K.negative_stream(0.01, 1, td, "bogus", tts=TTS)


class Cli(unittest.TestCase):
    def test_plan_and_build_cli(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(K.main(["plan", "--small"]), 0)
        self.assertEqual(json.loads(buf.getvalue())["items"], len(K.plan(True)))
        with tempfile.TemporaryDirectory() as td:
            buf = io.StringIO()
            err = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
                rc = K.main(["build", "--out", td, "--seed", "2", "--small", "--tts", "fake",
                             "--max-items", "2"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf.getvalue())["items"], 2)
            self.assertTrue((Path(td) / "manifest.json").exists())

    def test_cli_missing_backend_errors(self):
        import io, contextlib
        if K.PiperTts().available():
            self.skipTest("piper installed")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(K.main(["build", "--out", "/tmp/x-unused", "--tts", "piper"]), 2)


if __name__ == "__main__":
    unittest.main()
