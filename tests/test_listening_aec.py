import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import tempfile
import unittest
from pathlib import Path

from voice.listening import aec as A
from voice.listening import testing as T
from voice.listening.core import (F_AEC, FRAME_BYTES, FRAME_SAMPLES, SR, Config, FakeClock, Frame)

DELAY = 1280        # 80 ms at 16 kHz


def delayed_echo(ref: bytes, delay: int, g: float) -> bytes:
    pad = bytes(delay * 2)
    return T.gain((pad + ref)[: len(ref)], g)


def make_stage(mode="fake", **kw):
    cfg = Config()
    cfg.aec.mode = mode
    cfg.test.sync = True
    ctx = T.make_ctx(cfg)
    st = A.AecStage(ctx, auto_monitor=False, **kw)
    st.start(ctx)
    return st, ctx


def run_echo(st, ctx, secs=4.0, delay=DELAY, g=0.4, seed=3, near=None):
    """Feed ref + delayed echo (+ optional near speech) frame by frame. Returns out frames."""
    ref = T.noise(secs, amp=0.3, seed=seed)
    echo = delayed_echo(ref, delay, g)
    if near is not None:
        echo = T.mix(echo, near[: len(echo)])
    outs = []
    n = len(ref) // FRAME_BYTES
    for k in range(n):
        t = k * 0.02
        st.feed_ref(ref[k * FRAME_BYTES:(k + 1) * FRAME_BYTES], t)
        fr = Frame(k, t, echo[k * FRAME_BYTES:(k + 1) * FRAME_BYTES])
        outs.append(st.process(fr))
        ctx.clock.advance(0.02)
    return outs, echo


class FakeAecTests(unittest.TestCase):
    def test_cancels_synthetic_tone(self):
        far = T.tone(440, 0.02, amp=0.4)
        near = T.gain(far, 0.5)
        out = A.FakeAec().process(near, far)
        self.assertEqual(len(out), len(near))
        self.assertLess(T.rms(out), T.rms(near) * 0.02)

    def test_keeps_near_speech(self):
        far = T.noise(0.02, amp=0.3, seed=1)
        speech = T.tone(300, 0.02, amp=0.2)
        out = A.FakeAec().process(T.mix(T.gain(far, 0.4), speech), far)
        self.assertGreater(T.rms(out), T.rms(speech) * 0.5)


class DelayTests(unittest.TestCase):
    def test_recovers_80ms(self):
        ref = T.noise(2.0, amp=0.3, seed=7)
        echo = delayed_echo(ref, DELAY, 0.4)
        lo, hi = int(A.MIN_LAG_S * SR), int(A.MAX_LAG_S * SR)
        s = 16000                                     # mic window starts 1 s in
        mic = echo[s * 2: (s + 12000) * 2]
        base = s - hi
        refw = ref[base * 2: (base + 12000 + hi - lo) * 2]
        lag, conf = A.estimate_delay(mic, refw, lo, hi)
        self.assertIsNotNone(lag)
        self.assertLessEqual(abs(lag - DELAY), 2)
        self.assertGreater(conf, 0.5)

    def test_rejects_uncorrelated(self):
        ref = T.noise(2.0, amp=0.3, seed=7)
        mic = T.noise(0.75, amp=0.3, seed=99)
        lo, hi = int(A.MIN_LAG_S * SR), int(A.MAX_LAG_S * SR)
        lag, _ = A.estimate_delay(mic, ref[: (12000 + hi - lo) * 2], lo, hi)
        self.assertIsNone(lag)


class NativeTests(unittest.TestCase):
    PACTL = ("1\talsa_input.pci-0000_00_1f.3.analog-stereo\tPipeWire\ts16le 2ch 48000Hz\tSUSPENDED\n"
             "2\talsa_output.pci.analog-stereo.monitor\tPipeWire\ts16le 2ch 48000Hz\tRUNNING\n"
             "3\techo-cancel-source\tPipeWire\ts16le 1ch 48000Hz\tRUNNING\n")

    def test_detects_echo_cancel_source(self):
        self.assertEqual(A.detect_native(lambda cmd: self.PACTL), "echo-cancel-source")
        self.assertIsNone(A.detect_native(lambda cmd: self.PACTL.splitlines()[0] + "\n"))
        self.assertIsNone(A.detect_native(lambda cmd: ""))

    def test_prefers_nimbus_source_and_skips_monitors(self):
        txt = "1\techo-cancel-x.monitor\tP\n2\techo-cancel-y\tP\n3\tNimbus Mic (AEC)\tP\n"
        self.assertEqual(A.detect_native(lambda c: txt), "Nimbus Mic (AEC)")

    def test_native_mode_hints_and_tags(self):
        cfg = Config()
        ctx = T.make_ctx(cfg)
        seen = []
        ctx.bus.subscribe("device.changed", seen.append)
        st = A.AecStage(ctx, runner=lambda c: self.PACTL, auto_monitor=False)
        st.start(ctx)
        ctx.bus.drain()
        self.assertEqual(st.mode, "native")
        self.assertTrue(any(p.get("hint") == "aec_source" and p.get("source") == "echo-cancel-source" for p in seen))
        fr = Frame(0, 0.0, T.noise(0.02, seed=1))
        out = st.process(fr)
        self.assertTrue(out.flags & F_AEC)
        self.assertEqual(out.pcm, fr.pcm)
        self.assertTrue(st.health().state.startswith("native:"))

    def test_auto_falls_back_to_soft(self):
        ctx = T.make_ctx(Config())
        st = A.AecStage(ctx, runner=lambda c: "", auto_monitor=False)
        st.start(ctx)
        self.assertEqual(st.mode, "soft")


class DoctorTests(unittest.TestCase):
    def test_writes_expected_conf_and_never_restarts(self):
        calls = []

        def runner(cmd):
            calls.append(cmd)
            return ""
        with tempfile.TemporaryDirectory() as d:
            rep = A.doctor(Path(d) / "pipewire.conf.d", platform="linux", runner=runner)
            p = Path(rep.conf_path)
            self.assertEqual(p.name, "50-nimbus-aec.conf")
            txt = p.read_text(encoding="utf-8")
            for needle in ("libpipewire-module-echo-cancel", "aec/libspa-aec-webrtc", "monitor.mode = true",
                           "Nimbus Mic (AEC)", "webrtc.gain_control = false", "webrtc.noise_suppression = true",
                           "webrtc.extended_filter = true", "webrtc.delay_agnostic = true",
                           "webrtc.voice_detection = false"):
                self.assertIn(needle, txt)
            self.assertTrue(rep.written and rep.changed)
            self.assertTrue(any("systemctl --user restart" in i for i in rep.instructions))
            self.assertTrue(all(c[0] == "pactl" for c in calls))      # only reads; no restart issued
            rep2 = A.doctor(Path(d) / "pipewire.conf.d", platform="linux", runner=runner)
            self.assertFalse(rep2.changed)

    def test_doctor_reports_existing_source(self):
        with tempfile.TemporaryDirectory() as d:
            rep = A.doctor(Path(d), platform="linux", runner=lambda c: "1\techo-cancel-source\tP\n")
            self.assertTrue(rep.ok)
            self.assertEqual(rep.native_source, "echo-cancel-source")

    def test_windows_has_nothing_to_write(self):
        rep = A.doctor(platform="win")
        self.assertIsNone(rep.conf_path)
        self.assertTrue(rep.ok)


class StageTests(unittest.TestCase):
    def test_erle_over_10db_and_delay_learned(self):
        st, ctx = make_stage()
        seen = []
        ctx.bus.subscribe("aec.erle", seen.append)
        outs, echo = run_echo(st, ctx, secs=4.0)
        self.assertIsNotNone(st.delay_samples)
        self.assertLessEqual(abs(st.delay_samples - DELAY), 2)
        self.assertGreater(st.erle_db, 10.0)
        tail = slice(-50, None)
        pin = T.rms(b"".join(f.pcm for f in [Frame(0, 0, echo[i * 640:(i + 1) * 640]) for i in range(len(outs))][tail]))
        pout = T.rms(b"".join(f.pcm for f in outs[tail]))
        self.assertGreater(20 * __import__("math").log10(pin / max(pout, 1e-9)), 10.0)
        self.assertTrue(outs[-1].flags & F_AEC)
        ctx.bus.drain()
        self.assertTrue(seen and "erle_db" in seen[-1])

    def test_near_speech_survives_echo_cancellation(self):
        st, ctx = make_stage()
        speech = T.tone(300, 4.0, amp=0.15)
        outs, _ = run_echo(st, ctx, secs=4.0, near=speech)
        last = b"".join(f.pcm for f in outs[-25:])
        self.assertGreater(T.rms(last), T.rms(speech[-16000:]) * 0.5)

    def test_overrun_falls_back_to_passthrough(self):
        clk = FakeClock()
        # simulated timer: backend "takes" 20 ms of it per call
        class Tm:
            t = 0.0

            def __call__(self):
                return self.t

            def advance(self, dt):
                self.t += dt
        tm = Tm()
        st, ctx = make_stage(backend=A.FakeAec(process_s=0.02, timer=tm), timer=tm)
        ref = T.noise(0.2, amp=0.3, seed=1)
        st.feed_ref(ref, 0.0)
        fr = Frame(0, 0.1, T.gain(ref[3200:3840], 0.4))
        out = st.process(fr)
        self.assertIs(out, fr)
        self.assertEqual(out.pcm, fr.pcm)
        self.assertEqual(st.counters["overruns"], 1)
        self.assertFalse(out.flags & F_AEC)

    def test_persistent_overrun_enters_cooldown(self):
        class Tm:
            t = 0.0

            def __call__(self):
                return self.t

            def advance(self, dt):
                self.t += dt
        tm = Tm()
        st, ctx = make_stage(backend=A.FakeAec(process_s=0.02, timer=tm), timer=tm)
        ref = T.noise(1.0, amp=0.3, seed=1)
        st.feed_ref(ref, 0.0)
        for k in range(10):
            st.process(Frame(k, k * 0.02, ref[k * 640:(k + 1) * 640]))
        self.assertGreaterEqual(st.counters["cooldowns"], 1)
        n_calls = st.backend.calls
        st.process(Frame(11, 0.22, ref[11 * 640:12 * 640]))
        self.assertEqual(st.backend.calls, n_calls)               # bypassed during cooldown
        self.assertGreaterEqual(st.counters["bypassed"], 1)

    def test_backend_exception_passes_raw_frame(self):
        class Boom(A.FakeAec):
            def process(self, near, far):
                raise RuntimeError("boom")
        st, ctx = make_stage(backend=Boom())
        ref = T.noise(0.2, amp=0.3, seed=1)
        st.feed_ref(ref, 0.0)
        fr = Frame(0, 0.1, T.gain(ref[3200:3840], 0.4))
        self.assertIs(st.process(fr), fr)
        self.assertEqual(st.counters["errors"], 1)
        self.assertIn("boom", st.last_error)

    def test_injected_fault_passes_raw_frame(self):
        st, ctx = make_stage()
        ctx.fault.arm("aec.process", "raise", n=1)
        fr = Frame(0, 0.1, T.noise(0.02, seed=2))
        self.assertIs(st.process(fr), fr)
        self.assertEqual(st.counters["errors"], 1)
        self.assertEqual(st.process(Frame(1, 0.12, fr.pcm)).pcm, fr.pcm)   # recovers, no ref -> unchanged

    def test_bypass_and_off(self):
        st, ctx = make_stage()
        st.set_bypass(True)
        fr = Frame(0, 0.0, T.noise(0.02, seed=2))
        self.assertIs(st.process(fr), fr)
        self.assertEqual(st.health().state, "bypass")
        st2, _ = make_stage(mode="off")
        self.assertIs(st2.process(fr), fr)

    def test_bad_frame_length_passes_through(self):
        st, ctx = make_stage()
        fr = Frame(0, 0.0, b"\x00\x01" * 100)
        self.assertIs(st.process(fr), fr)

    def test_no_backend_reports_not_installed(self):
        cfg = Config()
        cfg.aec.mode = "speex"
        ctx = T.make_ctx(cfg)
        st = A.AecStage(ctx, auto_monitor=False)
        st.start(ctx)
        h = st.health()
        if not st.backend.available() or not getattr(st.backend, "real", False):
            self.assertTrue(h.state.startswith("passthrough:"))
            self.assertIn("not installed", h.state)
        fr = Frame(0, 0.0, T.noise(0.02, seed=2))
        self.assertEqual(st.process(fr).pcm, fr.pcm)

    def test_exact_tts_pcm_via_bus_is_reference(self):
        st, ctx = make_stage()
        ref = T.noise(3.0, amp=0.3, seed=5)
        ctx.bus.publish("tts.pcm", {"pcm": ref, "t0": 0.0, "sr": SR})
        ctx.bus.drain()
        self.assertEqual(st.counters["tts_pcm"], 1)
        self.assertGreater(st.ref_ring.rms_at(1.0, 0.1), 1000)
        echo = delayed_echo(ref, DELAY, 0.4)
        for k in range(150):
            st.process(Frame(k, k * 0.02, echo[k * 640:(k + 1) * 640]))
        self.assertLessEqual(abs((st.delay_samples or 0) - DELAY), 2)
        self.assertGreater(st.erle_db, 10.0)

    def test_device_change_resets_delay(self):
        st, ctx = make_stage()
        st.delay_samples = 100
        ctx.bus.publish("device.changed", {"kind": "sink"})
        ctx.bus.drain()
        self.assertIsNone(st.delay_samples)

    def test_stop_and_reset_are_idempotent(self):
        st, ctx = make_stage()
        st.reset()
        st.reset()
        st.stop()
        st.stop()

    def test_registered(self):
        from voice.listening import core
        ctx = T.make_ctx(Config())
        self.assertIsInstance(core.build("aec", ctx), A.AecStage)


class RingTests(unittest.TestCase):
    def test_timering_wrap_and_gap(self):
        r = A.TimeRing(0.1)                   # 1600 samples
        import array
        r.write(array.array("h", range(1000)), 0)
        r.write(array.array("h", [5] * 1000), 1500)           # gap zero filled, wraps
        a, cov = r.read(1500, 1000)
        self.assertEqual(cov, 1.0)
        self.assertEqual(set(a), {5})
        a, cov = r.read(0, 100)                               # overwritten/out of window
        self.assertEqual(cov, 0.0)

    def test_track_overlays_monitor(self):
        rr = A.RefRing()
        rr.mon.write(A._to_arr(T.tone(440, 1.0)), 0)
        rr.add_track(T.silence(0.5), 0.25)
        a, cov = rr.read(0, 16000)
        self.assertEqual(cov, 1.0)
        self.assertEqual(max(abs(x) for x in a[4000:12000]), 0)
        self.assertGreater(max(abs(x) for x in a[0:3000]), 1000)

    def test_chirp(self):
        c = A.chirp_pcm(0.2)
        self.assertEqual(len(c), int(0.2 * SR) * 2)
        self.assertGreater(T.rms(c), 0.05)


class NlmsTests(unittest.TestCase):
    def test_nlms_converges(self):
        b = A.NlmsBackend(filter_ms=10, mu=0.8)
        if not b.available():
            self.skipTest(b.reason)
        ref = T.noise(6.0, amp=0.3, seed=4)
        echo = delayed_echo(ref, 20, 0.4)
        pin = pout = 0.0
        n = len(ref) // 640
        for k in range(n):
            o = b.process(echo[k * 640:(k + 1) * 640], ref[k * 640:(k + 1) * 640])
            if k >= n - 20:
                pin += T.rms(echo[k * 640:(k + 1) * 640]) ** 2
                pout += T.rms(o) ** 2
        import math
        self.assertGreater(10 * math.log10(pin / max(pout, 1e-9)), 10.0)



class ReviewTests(unittest.TestCase):
    def test_timering_ignores_writes_older_than_it_holds(self):
        import array
        r = A.TimeRing(1.0)                              # 16000 samples
        r.write(array.array("h", [5] * 32000), 0)        # hw = 32000, holds [16000, 32000)
        r.write(array.array("h", [9] * 100), 100)        # stale: would wrap onto newer audio
        out, cov = r.read(16000, 16000)
        self.assertEqual(set(out), {5})
        r.write(array.array("h", [7] * 200), 15900)      # partly stale: only the live part lands
        out, _ = r.read(16000, 100)
        self.assertEqual(set(out), {7})
        out, _ = r.read(20000, 100)
        self.assertEqual(set(out), {5})

    def test_resample_keeps_duration_and_pitch(self):
        a = A._to_arr(T.tone(440, 0.5, amp=0.4))
        up = A._resample_linear(a, SR)
        self.assertIs(up, a)
        import array
        src24 = array.array("h", [int(8000 * __import__("math").sin(2 * 3.14159 * 440 * i / 24000)) for i in range(12000)])
        out = A._resample_linear(src24, 24000)
        self.assertEqual(len(out), 8000)
        self.assertGreater(max(out), 7000)

    def test_tts_pcm_at_other_rates_becomes_a_reference(self):
        st, ctx = make_stage()
        import array
        pcm = A._to_bytes(array.array("h", [int(8000 * __import__("math").sin(i * 0.2)) for i in range(24000)]))
        ctx.bus.publish("tts.pcm", {"pcm": pcm, "t0": 0.0, "sr": 24000})
        ctx.bus.publish("tts.pcm", {"pcm": pcm, "t0": 0.0, "sr": 24000, "channels": 2})
        ctx.bus.drain()
        self.assertEqual(st.counters["tts_pcm_resampled"], 1)
        self.assertEqual(st.counters["tts_pcm_rejected"], 1)
        self.assertGreater(st.ref_ring.rms_at(0.5, 0.1), 1000)

    def test_nlms_full_size_filter_converges_inside_the_frame_budget(self):
        import time as _t
        b = A.NlmsBackend(filter_ms=250, mu=0.6)
        if not b.available():
            self.skipTest(b.reason)
        ref = T.noise(8.0, amp=0.3, seed=11)
        echo = delayed_echo(ref, 100, 0.5)
        pin = pout = worst = 0.0
        n = len(ref) // FRAME_BYTES
        for k in range(n):
            s0 = _t.perf_counter()
            o = b.process(echo[k * FRAME_BYTES:(k + 1) * FRAME_BYTES], ref[k * FRAME_BYTES:(k + 1) * FRAME_BYTES])
            worst = max(worst, _t.perf_counter() - s0)
            if k >= n - 20:
                pin += T.rms(echo[k * FRAME_BYTES:(k + 1) * FRAME_BYTES]) ** 2
                pout += T.rms(o) ** 2
        import math
        self.assertGreater(10 * math.log10(pin / max(pout, 1e-9)), 20.0)   # was ~0 dB: step was 320x too small
        self.assertLess(worst, 0.02)       # generous: CI noise; typical is under 1 ms (budget is 5 ms)

    def test_nlms_does_not_adapt_over_loud_near_speech(self):
        b = A.NlmsBackend(filter_ms=250, mu=0.6)
        if not b.available():
            self.skipTest(b.reason)
        ref = T.noise(4.0, amp=0.1, seed=2)
        for k in range(len(ref) // FRAME_BYTES):
            b.process(T.gain(ref[k * 640:(k + 1) * 640], 0.5), ref[k * 640:(k + 1) * 640])
        w0 = b.w.copy()
        loud = T.noise(0.02, amp=0.9, seed=8)
        b.process(loud, ref[:640])
        self.assertTrue((b.w == w0).all())

    def test_fast_len(self):
        for n in (1, 2, 7, 64, 4319, 5000):
            v = A._fast_len(n)
            self.assertGreaterEqual(v, n)
            while v % 2 == 0:
                v //= 2
            while v % 3 == 0:
                v //= 3
            while v % 5 == 0:
                v //= 5
            self.assertEqual(v, 1)


class FakeMon:
    """A reference source that ends after `n` frames (a dying PipeWire monitor)."""

    def __init__(self, n=3):
        self.n, self.closed = n, False

    def frames(self):
        for i in range(self.n):
            yield Frame(i, 0.0, T.noise(0.02, amp=0.3, seed=i))

    def close(self):
        self.closed = True


class MonitorSupervision(unittest.TestCase):
    def mk(self, factory):
        cfg = Config()
        cfg.aec.mode = "fake"
        ctx = T.make_ctx(cfg)
        st = A.AecStage(ctx, monitor_factory=factory)
        st.start(ctx)
        self.addCleanup(st.stop)
        return st

    def wait(self, fn, t=5.0):
        import time as _t
        end = _t.monotonic() + t
        while _t.monotonic() < end and not fn():
            _t.sleep(0.01)
        return fn()

    def test_dead_monitor_is_reopened(self):
        made = []

        def fac():
            m = FakeMon(3)
            made.append(m)
            return m
        st = self.mk(fac)
        self.assertTrue(self.wait(lambda: len(made) >= 2 and st.counters["monitor_restarts"] >= 1))
        self.assertTrue(made[0].closed)
        self.assertGreaterEqual(st.counters["monitor_frames"], 6)

    def test_factory_errors_retry_instead_of_giving_up(self):
        calls = []

        def fac():
            calls.append(1)
            if len(calls) < 2:
                raise RuntimeError("pactl gone")
            return FakeMon(2)
        st = self.mk(fac)
        self.assertTrue(self.wait(lambda: st.counters["monitor_frames"] >= 2))
        self.assertGreaterEqual(st.counters["monitor_errors"], 1)

    def test_stop_returns_fast_while_monitor_is_wedged(self):
        import threading as _th
        import time as _t
        gate = _th.Event()
        self.addCleanup(gate.set)

        class Wedged:
            def frames(self):
                gate.wait(30)
                return iter(())

            def close(self):
                gate.wait(30)                            # even close() hangs

        st = self.mk(lambda: Wedged())
        _t.sleep(0.1)
        t0 = _t.monotonic()
        st.stop()
        self.assertLess(_t.monotonic() - t0, 3.0)

    def test_default_factories_build_real_sources(self):
        cfg = Config()
        ctx = T.make_ctx(cfg)
        st = A.AecStage(ctx, auto_monitor=False)
        st.start(ctx)
        from voice.listening import capture_linux as CL
        orig = CL.monitor_of_default_sink
        CL.monitor_of_default_sink = lambda runner=None: "alsa_output.x.monitor"
        try:
            src = st._default_monitor_factory()
        finally:
            CL.monitor_of_default_sink = orig
        self.assertTrue(hasattr(src, "frames"))
        self.assertTrue(src._monitor)
        self.assertEqual(src._fixed, "alsa_output.x.monitor")
        CL.monitor_of_default_sink = lambda runner=None: ""
        try:
            self.assertIsNone(st._default_monitor_factory())
        finally:
            CL.monitor_of_default_sink = orig

    def test_device_change_does_not_run_pactl_on_the_bus_thread(self):
        import threading as _th
        import time as _t
        cfg = Config()
        cfg.aec.mode = "auto"
        ctx = T.make_ctx(cfg)
        ctx.platform = "linux"
        gate = _th.Event()
        self.addCleanup(gate.set)

        def slow(cmd):
            gate.wait(5)
            return ""
        st = A.AecStage(ctx, runner=slow, auto_monitor=False, backend=A.FakeAec())
        ctx.cfg.test.sync = False
        st.ctx = ctx
        st._started = True
        t0 = _t.monotonic()
        st._on_device({"kind": "sink"})
        self.assertLess(_t.monotonic() - t0, 0.5)
        gate.set()

    def test_repeated_divergence_resets_the_filter(self):
        class Bad:
            name, real = "bad", True
            resets = 0

            def available(self):
                return True

            def process(self, near, far):
                return T.gain(near, 3.0)                 # amplifies: always "diverged"

            def reset(self):
                Bad.resets += 1
        st, ctx = make_stage(backend=Bad())
        ref = T.noise(2.0, amp=0.3, seed=1)
        echo = delayed_echo(ref, 0, 0.4)
        for k in range(60):
            st.feed_ref(ref[k * 640:(k + 1) * 640], k * 0.02)
            st.process(Frame(k, k * 0.02, echo[k * 640:(k + 1) * 640]))
        self.assertGreaterEqual(st.counters["guard_resets"], 1)
        self.assertGreaterEqual(Bad.resets, 1)


if __name__ == "__main__":
    unittest.main()
