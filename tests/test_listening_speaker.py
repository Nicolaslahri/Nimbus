import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import tempfile
import unittest
from pathlib import Path

from voice.listening import core
from voice.listening.core import ConvState, Mode
from voice.listening.speaker import (FakeSpeaker, SpeakerStage, fake_clip, cosine,
                                     load_profile, save_profile, MIN_AUDIO_S)
from voice.listening.testing import make_ctx, make_evidence, make_utterance


def ev_for(pcm, uid=1, feats=None):
    return make_evidence(make_utterance(uid, pcm, feats=feats), "hello", feats=feats)


class SpeakerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "sub" / "speaker.npz"
        self.addCleanup(self.tmp.cleanup)
        self.fake = FakeSpeaker()
        self.st = SpeakerStage(self.fake, path=self.path)

    def enrolled(self, tag=7, n=5):
        self.st.enroll([fake_clip(tag, 1.2, v) for v in range(n)])
        return self.st

    def test_not_enrolled_is_absent_no_penalty(self):
        fs = self.st.compute(ev_for(fake_clip(7)))
        self.assertNotIn("spk.sim", fs.values)
        self.assertEqual(fs.values.get("spk.enrolled"), 0.0)
        self.assertEqual(fs.reasons, ())
        self.assertIsNone(fs.hard)

    def test_enroll_and_same_vs_different_speaker(self):
        self.enrolled(7)
        same = self.st.compute(ev_for(fake_clip(7, 1.0, 99)))
        diff = self.st.compute(ev_for(fake_clip(8, 1.0, 0)))
        self.assertEqual(same.values["spk.enrolled"], 1.0)
        self.assertGreater(same.values["spk.sim"], 0.6)
        self.assertEqual([r.code for r in same.reasons], ["spk_high"])
        self.assertLess(diff.values["spk.sim"], 0.4)
        self.assertEqual([r.code for r in diff.reasons], ["spk_low"])
        self.assertLess(diff.reasons[0].weight, 0)
        self.assertIsNone(same.hard)
        self.assertIsNone(diff.hard)

    def test_short_clip_absent(self):
        self.enrolled(7)
        fs = self.st.compute(ev_for(fake_clip(7, 0.5)))
        self.assertNotIn("spk.sim", fs.values)
        self.assertEqual(fs.values["spk.enrolled"], 1.0)
        self.assertEqual(self.fake.calls, 5)  # no embed for the short clip

    def test_enroll_skips_short_and_rejects_empty(self):
        with self.assertRaises(ValueError):
            self.st.enroll([fake_clip(7, 0.3)])
        self.assertFalse(self.st.enrolled)

    def test_passive_enrollment_rejects_outliers(self):
        clips = [fake_clip(7, 1.2, v) for v in range(9)] + [fake_clip(40, 1.2), fake_clip(41, 1.2)]
        res = self.st.enroll_from_log(n=11, clips=clips)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["rejected"], 2)
        self.assertEqual(res["used"], 9)
        self.assertGreater(self.st.compute(ev_for(fake_clip(7, 1.0, 50))).values["spk.sim"], 0.6)
        self.assertLess(self.st.compute(ev_for(fake_clip(40, 1.0))).values["spk.sim"], 0.4)

    def test_passive_needs_min_clips(self):
        res = self.st.enroll_from_log(clips=[fake_clip(7, 1.2, v) for v in range(5)])
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "not_enough_clips")
        self.assertFalse(self.st.enrolled)

    def test_passive_fails_when_too_many_outliers(self):
        clips = [fake_clip(7, 1.2, v) for v in range(4)] + [fake_clip(50 + i, 1.2) for i in range(6)]
        res = self.st.enroll_from_log(n=10, clips=clips)
        self.assertFalse(res["ok"])
        self.assertFalse(self.st.enrolled)

    def test_passive_does_not_overwrite_without_force(self):
        self.enrolled(7)
        res = self.st.enroll_from_log(clips=[fake_clip(9, 1.2, v) for v in range(9)])
        self.assertEqual(res["reason"], "already_enrolled")

    def test_passive_pool_from_note_acted(self):
        for i in range(9):
            ev = ev_for(fake_clip(7, 1.2, i), uid=i, feats={"wake.text": 1.0})
            self.st.note_acted(ev)
        self.st.note_acted(ev_for(fake_clip(8, 1.2), uid=99))  # no wake.text: not pooled
        res = self.st.enroll_from_log(n=10)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["used"], 9)

    def test_adaptation_moves_two_percent_and_is_bounded(self):
        self.enrolled(7)
        c0 = self.st._centroid.copy()
        ev = ev_for(fake_clip(7, 1.0, 120), uid=5, feats={"wake.text": 1.0})
        fs = self.st.compute(ev)
        ev.feats["spk.sim"] = fs.values["spk.sim"]
        self.st.note_acted(ev)
        self.assertEqual(self.st.counters["adapted"], 1)
        moved = cosine(c0, self.st._centroid)
        self.assertLess(moved, 1.0)
        self.assertGreater(moved, 0.99)
        # hammer with a far embedding: drift from anchor is clamped
        far = self.fake.embed(fake_clip(9))
        for i in range(500):
            self.st._emb_cache[1000 + i] = far
            self.st._adapt(1000 + i)
        self.assertGreaterEqual(cosine(self.st._centroid, self.st._anchor), 0.85 - 1e-4)
        self.assertGreater(self.st.counters["adapt_clamped"], 0)

    def test_adaptation_needs_wake_text_and_high_sim(self):
        self.enrolled(7)
        ev = ev_for(fake_clip(7, 1.0, 3), uid=2)
        ev.feats["spk.sim"] = self.st.compute(ev).values["spk.sim"]
        self.st.note_acted(ev)  # no wake.text
        ev2 = ev_for(fake_clip(7, 1.0, 4), uid=3, feats={"wake.text": 1.0})
        self.st.compute(ev2)
        ev2.feats["spk.sim"] = 0.5
        self.st.note_acted(ev2)  # sim not > 0.6
        self.assertEqual(self.st.counters["adapted"], 0)

    def test_timeout_yields_absent_and_busy_is_instant(self):
        self.enrolled(7)
        slow = SpeakerStage(FakeSpeaker(sleep_s=0.6), path=self.path, timeout_s=0.05)
        slow._load()
        self.assertTrue(slow.enrolled)
        import time
        t0 = time.monotonic()
        fs = slow.compute(ev_for(fake_clip(7)))
        self.assertLess(time.monotonic() - t0, 0.4)
        self.assertNotIn("spk.sim", fs.values)
        self.assertEqual(slow.counters["timeout"], 1)
        t0 = time.monotonic()
        fs = slow.compute(ev_for(fake_clip(7)))  # worker still busy
        self.assertLess(time.monotonic() - t0, 0.05)
        self.assertEqual(slow.counters["busy"], 1)
        self.assertNotIn("spk.sim", fs.values)
        slow.reset()
        slow.stop()

    def test_fault_hook_raise_and_hang_never_block(self):
        ctx = make_ctx()
        st = SpeakerStage(self.fake, ctx, path=self.path, timeout_s=0.05)
        st.start(ctx)
        st._embedder = self.fake
        st.enroll([fake_clip(7, 1.2, v) for v in range(4)])
        ctx.fault.arm("speaker.embed", "raise")
        fs = st.compute(ev_for(fake_clip(7)))
        self.assertNotIn("spk.sim", fs.values)
        self.assertEqual(st.counters["err"], 1)
        ctx.fault.arm("speaker.embed", "hang")
        fs = st.compute(ev_for(fake_clip(7)))
        self.assertNotIn("spk.sim", fs.values)
        self.assertEqual(st.counters["timeout"], 1)
        ctx.fault.release()
        ctx.fault.disarm()
        st.stop()

    def test_atomic_save_and_load(self):
        self.enrolled(7)
        prof = load_profile(self.path)
        self.assertEqual(prof["n"], 5)
        self.assertEqual(prof["spread"].shape, (5,))
        self.assertEqual(prof["model"], "fake")
        self.assertEqual([p for p in os.listdir(self.path.parent) if p.endswith(".tmp")], [])
        st2 = SpeakerStage(FakeSpeaker(), path=self.path)
        st2._load()
        self.assertTrue(st2.enrolled)
        self.assertGreater(st2.compute(ev_for(fake_clip(7, 1.0, 77))).values["spk.sim"], 0.6)

    def test_failed_write_keeps_old_file(self):
        self.enrolled(7)
        before = self.path.read_bytes()
        from unittest import mock
        with mock.patch("voice.listening.speaker.os.replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                save_profile(self.path, [1.0] * 3, [1.0] * 3, [1.0], 1, "x")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual([p for p in os.listdir(self.path.parent) if p.endswith(".tmp")], [])

    def test_corrupt_file_means_not_enrolled(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"garbage")
        self.st._load()
        self.assertFalse(self.st.enrolled)

    def test_dimension_mismatch_is_absent(self):
        self.enrolled(7)
        other = SpeakerStage(FakeSpeaker(dim=256), path=self.path)
        other._load()
        fs = other.compute(ev_for(fake_clip(7)))
        self.assertNotIn("spk.sim", fs.values)

    def test_disabled_and_no_backend(self):
        cfg = core.Config()
        cfg.speaker.enabled = False
        ctx = make_ctx(cfg)
        st = SpeakerStage(self.fake, ctx, path=self.path)
        self.assertEqual(st.compute(ev_for(fake_clip(7))).values, {})
        nb = SpeakerStage(None, path=self.path)
        self.assertIn("no backend", nb.health().state)
        self.assertEqual(nb.compute(ev_for(fake_clip(7))).values.get("spk.enrolled"), 0.0)
        self.assertRaises(RuntimeError, nb.enroll, [fake_clip(7)])

    def test_health_and_provider_protocol(self):
        self.assertTrue(isinstance(self.st, core.FeatureProvider))
        self.assertEqual(self.st.health().state, "not enrolled")
        self.enrolled(7)
        self.assertEqual(self.st.health().state, "running")


if __name__ == "__main__":
    unittest.main()
