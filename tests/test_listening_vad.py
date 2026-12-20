import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import tempfile
import unittest
from pathlib import Path

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening.vad import (EnergyVad, FakeVad, NoiseFloor, Reframer,
                                 SileroOnnx, Vad, WINDOW_SAMPLES)

LOUD = T.tone(300, 0.02, amp=0.3)          # one 20 ms frame, rms ~0.2


def frame(i, pcm=LOUD):
    return C.Frame(i, i * 0.02, pcm)


def run(vad, probs=None, pcm=LOUD, n=None):
    out = []
    for i in range(n if n is not None else len(probs)):
        vad.process(frame(i, pcm))
        out.append(vad.last.is_speech)
    return out


def make(script, **kw):
    ctx = T.make_ctx()
    v = Vad(ctx, backend=FakeVad(script), **kw)
    v.start(ctx)
    return v, ctx


class Hysteresis(unittest.TestCase):
    def test_no_chatter_between_thresholds(self):
        # on at 0.5, off at 0.35: wobble in 0.4..0.6 must not flip off
        script = [0.1, 0.6, 0.4, 0.6, 0.45, 0.55, 0.38, 0.5, 0.4]
        v, _ = make(script)
        s = run(v, script)
        self.assertEqual(s, [False, True, True, True, True, True, True, True, True])

    def test_off_below_off_threshold(self):
        script = [0.9, 0.9, 0.3, 0.3, 0.6]
        v, _ = make(script)
        self.assertEqual(run(v, script), [True, True, False, False, True])

    def test_gate_blocks_silent_onset_but_not_tail(self):
        v, _ = make([0.9] * 3)
        run(v, n=3, pcm=T.silence(0.02))
        self.assertFalse(v.last.is_speech)           # prob high but no energy
        v2, _ = make([0.9, 0.9, 0.2])
        run(v2, n=2)
        self.assertTrue(v2.last.is_speech)

    def test_last_and_pass_through(self):
        v, _ = make([0.8])
        f = frame(7)
        self.assertIs(v.process(f), f)
        self.assertEqual(v.last.seq, 7)
        self.assertAlmostEqual(v.last.prob, 0.8)
        self.assertGreater(v.last.rms, 0.1)
        self.assertIs(v.state_for(7), v.last)


class Bias(unittest.TestCase):
    def test_tts_raises_threshold(self):
        v, _ = make([0.55] * 3)
        run(v, n=1)
        self.assertTrue(v.last.is_speech)
        v2, _ = make([0.55] * 3)
        v2.set_tts(True)
        run(v2, n=3)
        self.assertFalse(v2.last.is_speech)
        self.assertEqual([round(x, 6) for x in v2.thresholds()], [0.6, 0.45])

    def test_media_and_game_mode_bias_via_bus(self):
        v, ctx = make([0.55] * 3)
        ctx.bus.publish("mode.changed", {"mode": "media"})
        ctx.bus.drain()
        self.assertAlmostEqual(v.bias, 0.1)
        run(v, n=2)
        self.assertFalse(v.last.is_speech)
        ctx.bus.publish("tts.start", {})
        ctx.bus.drain()
        self.assertAlmostEqual(v.bias, 0.2)
        ctx.bus.publish("tts.end", {})
        ctx.bus.publish("mode.changed", {"mode": C.Mode.ACTIVE})
        ctx.bus.drain()
        self.assertEqual(v.bias, 0.0)

    def test_stop_unsubscribes(self):
        v, ctx = make([0.0])
        v.stop()
        ctx.bus.publish("tts.start", {})
        ctx.bus.drain()
        self.assertFalse(v.tts)


class Floor(unittest.TestCase):
    def test_steady_tone_does_not_become_floor(self):
        nf = NoiseFloor(2.8, 0.012)
        t = 0.0
        for _ in range(100 * 50):                 # 100 s quiet room
            nf.update(t, 0.002, False)
            t += 0.02
        base = nf.value
        self.assertAlmostEqual(base, 0.002, places=4)
        for _ in range(300 * 50):                 # 5 min steady loud TV
            nf.update(t, 0.1, False)
            t += 0.02
        self.assertLess(nf.value, 0.1 * 0.1)
        self.assertLess(nf.value, base * 1.10 ** 5.2)   # <= 10 %/min
        self.assertGreaterEqual(nf.gate, 0.012)

    def test_frozen_during_speech_and_drops_fast(self):
        nf = NoiseFloor()
        t = 0.0
        for _ in range(200):
            nf.update(t, 0.01, False)
            t += 0.02
        v = nf.value
        for _ in range(2000):
            nf.update(t, 0.3, True)
            t += 0.02
        self.assertEqual(nf.value, v)
        nf.update(t, 0.004, False)
        self.assertLess(nf.value, v)

    def test_floor_tracks_minimum_over_window(self):
        nf = NoiseFloor()
        t = 0.0
        for _ in range(100):
            nf.update(t, 0.01, False)
            t += 0.02
        nf.update(t, 0.003, False)
        self.assertAlmostEqual(nf.value, 0.003)

    def test_gap_does_not_inflate(self):
        nf = NoiseFloor()
        t = 0.0
        for _ in range(100):
            nf.update(t, 0.004, False)
            t += 0.02
        v = nf.value
        nf.update(t + 3600, 0.5, False)
        self.assertLessEqual(nf.value, v * 1.0001)


class EnergyBackend(unittest.TestCase):
    def feed(self, v, pcm):
        fr = T.to_frames(pcm)
        res = []
        for i, f in enumerate(fr):
            v.process(C.Frame(self.seq + i, self.t + i * 0.02, f.pcm))
            res.append(v.last.is_speech)
        self.seq += len(fr)
        self.t += len(fr) * 0.02
        return res

    def setUp(self):
        self.seq = 0
        self.t = 0.0
        ctx = T.make_ctx()
        ctx.cfg.vad.engine = "energy"
        self.v = Vad(ctx)
        self.v.start(ctx)

    def test_status_energy(self):
        self.assertEqual(self.v.status, "vad: energy")

    def test_quiet_room_not_speech(self):
        r = self.feed(self.v, T.noise(3.0, amp=0.004, seed=1))
        self.assertFalse(any(r))

    def test_speech_detected_after_quiet(self):
        self.feed(self.v, T.noise(2.0, amp=0.004, seed=1))
        r = self.feed(self.v, T.speech_like(2.0, amp=0.3, seed=2))
        self.assertGreater(sum(r), len(r) * 0.4)

    def test_steady_tone_after_calibration_is_not_speech(self):
        self.feed(self.v, T.noise(2.0, amp=0.004, seed=1))
        r = self.feed(self.v, T.tone(440, 6.0, amp=0.3))
        # allowed to blip while the steadiness window fills, then must be off
        self.assertFalse(any(r[100:]))

    def test_speech_over_steady_noise_still_detected(self):
        bg = T.noise(8.0, amp=0.05, seed=3)
        self.feed(self.v, bg[: 16000 * 2 * 3])
        sp = T.mix(T.speech_like(4.0, amp=0.4, seed=4), bg[16000 * 2 * 3: 16000 * 2 * 7])
        r = self.feed(self.v, sp)
        self.assertGreater(sum(r), 20)

    def test_steady_noise_alone_not_speech(self):
        r = self.feed(self.v, T.noise(8.0, amp=0.05, seed=3))
        self.assertFalse(any(r[150:]))


class Fallback(unittest.TestCase):
    def test_factory_failure_falls_back(self):
        def boom(path):
            raise RuntimeError("onnx load failed")
        ctx = T.make_ctx()
        v = Vad(ctx, silero_factory=boom, allow_download=False)
        v.start(ctx)
        self.assertEqual(v.status, "vad: energy fallback")
        self.assertIn("onnx load failed", v.error)
        self.assertIsInstance(v.backend, EnergyVad)
        self.assertTrue(v.health().ok)
        v.process(frame(0))                       # still works
        self.assertEqual(v.counters["load_failed"], 1)

    def test_corrupt_model_file_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "silero_vad.onnx"
            p.write_bytes(b"not a model")
            ctx = T.make_ctx()
            ctx.cfg.vad.model_path = str(p) if hasattr(ctx.cfg.vad, "__dict__") else ""
            v = Vad(ctx, allow_download=False)
            v.model_path = lambda: p
            v.start(ctx)
        self.assertEqual(v.status, "vad: energy fallback")
        self.assertTrue(v.error)

    def test_missing_model_no_download_falls_back(self):
        ctx = T.make_ctx()
        v = Vad(ctx, allow_download=False)
        v.start(ctx)
        self.assertEqual(v.status, "vad: energy fallback")

    def test_good_factory_is_silero(self):
        ctx = T.make_ctx()
        v = Vad(ctx, silero_factory=lambda p: FakeVad([0.1]))
        v.start(ctx)
        self.assertEqual(v.status, "vad: silero")

    def test_backend_errors_fall_back(self):
        class Bad:
            name = "silero"
            def prob(self, pcm):
                raise RuntimeError("x")
        ctx = T.make_ctx()
        v = Vad(ctx, silero_factory=lambda p: Bad(), allow_download=False)
        v.start(ctx)
        run(v, n=6)
        self.assertEqual(v.status, "vad: energy fallback")

    def test_injected_fault_does_not_raise(self):
        v, ctx = make([0.9] * 5)
        ctx.fault.arm("vad.process", "raise", n=2)
        run(v, n=5)
        self.assertEqual(v.counters["backend_error"], 2)
        self.assertTrue(v.last.is_speech)

    def test_overrun_still_uses_late_answer(self):
        t = {"v": 0.0, "slow": False}

        def perf():
            t["v"] += 0.010 if t["slow"] else 0.0001
            return t["v"]
        v, ctx = make([0.9, 0.9, 0.0, 0.0], perf=perf)
        run(v, n=2)
        self.assertTrue(v.last.is_speech)
        t["slow"] = True
        # backend says 0.0 but late: still a valid answer, so it is used (no stale speech)
        for i in range(2, 4):
            v.process(frame(i))
        self.assertAlmostEqual(v.last.prob, 0.0)
        self.assertFalse(v.last.is_speech)
        self.assertEqual(v.counters["overrun"], 2)

    def test_hot_swap_pending_backend(self):
        v, ctx = make([0.0])
        v._injected = None
        v._pending = FakeVad([0.9])
        v.process(frame(0))
        self.assertEqual(v.status, "vad: fake" if False else "vad: silero")
        self.assertTrue(v.last.is_speech)


class Reframing(unittest.TestCase):
    def test_reframer_preserves_samples(self):
        r = Reframer()
        total = 0
        wins = 0
        for i in range(101):
            wins += len(r.push(bytes(640)))
            total += 640
        self.assertEqual(wins * WINDOW_SAMPLES * 2 + r.pending, total)
        self.assertEqual(r.fed, total)
        self.assertLess(r.pending, WINDOW_SAMPLES * 2)
        self.assertEqual(wins, total // (WINDOW_SAMPLES * 2))

    def test_odd_chunks_preserved(self):
        r = Reframer()
        total = 0
        for n in (1, 333, 1023, 7, 2048, 5):
            r.push(bytes(n))
            total += n
        self.assertEqual(r.emitted * 1024 + r.pending, total)

    def test_silero_windows_are_512_and_nothing_lost(self):
        seen = []
        def infer(a):
            seen.append(len(a))
            return 0.7 if len(seen) % 2 else 0.2
        s = SileroOnnx(infer=infer)
        n_frames = 160                               # 3.2 s
        for i in range(n_frames):
            p = s.prob(bytes(640))
            self.assertTrue(0.0 <= p <= 1.0)
        self.assertEqual(set(seen), {512})
        self.assertEqual(len(seen) * 512 + s.re.pending // 2, n_frames * 320)

    def test_silero_reset_clears_carry(self):
        s = SileroOnnx(infer=lambda a: 0.5)
        s.prob(bytes(640))
        self.assertGreater(s.re.pending, 0)
        s.reset()
        self.assertEqual(s.re.pending, 0)


class Misc(unittest.TestCase):
    def test_level_published_at_20hz(self):
        v, ctx = make([0.0])
        got = []
        ctx.bus.subscribe("level", got.append)
        run(v, n=100)                                # 2 s
        ctx.bus.drain()
        self.assertTrue(38 <= len(got) <= 42, len(got))
        self.assertIn("rms", got[0])

    def test_beats_every_call(self):
        v, ctx = make([0.0])
        ctx.clock.advance(10)
        self.assertIn("vad", ctx.beats.stale())
        v.process(frame(0))
        self.assertNotIn("vad", ctx.beats.stale())

    def test_registry_builds_vad(self):
        ctx = T.make_ctx()
        st = C.build("vad", ctx)
        self.assertIsInstance(st, Vad)
        self.assertIsInstance(st, C.FrameStage)

    def test_reset_and_restart_idempotent(self):
        v, ctx = make([0.9])
        run(v, n=3)
        v.reset()
        v.reset()
        self.assertFalse(v.speech)
        v.restart(1)
        self.assertEqual(v.status, "vad: fake")

    def test_odd_and_empty_pcm_do_not_raise(self):
        v, _ = make([0.0])
        for pcm in (b"", b"\x01", bytes(641)):
            v.process(C.Frame(0, 0.0, pcm))
        self.assertEqual(v.counters["process_error"], 0)

    def test_fakevad_loop_and_callable(self):
        f = FakeVad([0.1, 0.9], loop=True)
        self.assertEqual([f.prob(b"") for _ in range(4)], [0.1, 0.9, 0.1, 0.9])
        g = FakeVad(lambda i: i / 10)
        self.assertEqual(g.prob(b""), 0.0)
        self.assertAlmostEqual(g.prob(b""), 0.1)


if __name__ == "__main__":
    unittest.main()
