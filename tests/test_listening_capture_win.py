import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import threading
import time
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening.capture_win import (CaptureStall, CaptureUnavailable,
                                         SoundDeviceSource)

PCM = bytes(640)


class Flags:
    def __init__(self, over=False, under=False):
        self.input_overflow, self.input_underflow = over, under

    def __bool__(self):
        return self.input_overflow or self.input_underflow


class FakeStream:
    hang_stop = False

    def __init__(self, **kw):
        self.kw = kw
        self.callback = kw["callback"]
        self.started = self.closed = False
        self.hung = threading.Event()

    def start(self):
        self.started = True

    def abort(self):
        if FakeStream.hang_stop:
            self.hung.wait(30)

    stop = abort

    def close(self):
        self.closed = True


class FakeSD:
    def __init__(self, wasapi=True):
        self.default = type("D", (), {"device": (1, 3)})()
        self.devs = {1: "Mic A", 2: "Mic B", 3: "Spk"}
        self.streams = []
        self.wasapi = wasapi
        self.kind_idx = 1

    def query_hostapis(self):
        return [{"name": "MME"}] + ([{"name": "Windows WASAPI", "default_input_device": self.default.device[0],
                                      "default_output_device": 3}] if self.wasapi else [])

    def query_devices(self, dev=None, kind=None):
        if kind == "input":
            i = self.default.device[0]
        elif kind == "output":
            i = 3
        else:
            i = dev
        return {"index": i, "name": self.devs[i]}

    class WasapiSettings:
        def __init__(self, auto_convert=False, loopback=False, **kw):
            self.auto_convert, self.loopback = auto_convert, loopback

    def RawInputStream(self, **kw):
        s = FakeStream(**kw)
        self.streams.append(s)
        return s


def make(sd=None, **kw):
    clock = T.FakeClock()
    ctx = T.make_ctx(clock=clock)
    kw.setdefault("poller", False)
    return SoundDeviceSource(ctx, sd=sd or FakeSD(), **kw), clock, ctx


def run_gen(src, out, err):
    def go():
        try:
            for f in src.frames():
                out.append(f)
        except BaseException as e:  # noqa: BLE001
            err.append(e)
    th = threading.Thread(target=go, daemon=True)
    th.start()
    return th


def wait_for(pred, t=3.0):
    end = time.monotonic() + t
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


class CaptureWin(unittest.TestCase):
    def setUp(self):
        FakeStream.hang_stop = False

    def test_stream_params_and_wasapi(self):
        sd = FakeSD()
        src, _, _ = make(sd)
        out, err = [], []
        th = run_gen(src, out, err)
        self.assertTrue(wait_for(lambda: sd.streams))
        kw = sd.streams[0].kw
        self.assertEqual((kw["samplerate"], kw["channels"], kw["dtype"], kw["blocksize"]),
                         (16000, 1, "int16", 320))
        self.assertTrue(kw["extra_settings"].auto_convert)
        sd.streams[0].callback(PCM, 320, None, Flags())
        self.assertTrue(wait_for(lambda: out))
        self.assertEqual(out[0].pcm, PCM)
        src.close()
        th.join(2)
        self.assertFalse(th.is_alive())

    def test_no_wasapi_fallback(self):
        sd = FakeSD(wasapi=False)
        src, _, _ = make(sd)
        th = run_gen(src, [], [])
        self.assertTrue(wait_for(lambda: sd.streams))
        self.assertNotIn("extra_settings", sd.streams[0].kw)
        src.close()
        th.join(2)

    def test_status_flag_counting_and_unhealthy(self):
        sd = FakeSD()
        src, clock, _ = make(sd)
        th = run_gen(src, [], [])
        self.assertTrue(wait_for(lambda: sd.streams))
        cb = sd.streams[0].callback
        for _ in range(3):
            cb(PCM, 320, None, Flags(over=True))
        cb(PCM, 320, None, Flags(under=True))
        self.assertEqual(src.counters["input_overflow"], 3)
        self.assertEqual(src.counters["input_underflow"], 1)
        self.assertTrue(src.healthy())
        for _ in range(3):
            cb(PCM, 320, None, Flags(over=True))
        self.assertFalse(src.healthy())
        self.assertFalse(src.health().ok)
        clock.advance(11)
        self.assertTrue(src.healthy())
        src.close()
        th.join(2)

    def test_queue_overflow_drops_oldest_with_gap(self):
        sd = FakeSD()
        src, _, _ = make(sd)
        src._open()
        cb = sd.streams[0].callback
        for i in range(105):
            cb(bytes([i % 256]) * 640, 320, None, Flags())
        self.assertEqual(src._q.qsize(), 100)
        self.assertEqual(src.counters["dropped"], 5)
        items = []
        while not src._q.empty():
            items.append(src._q.get_nowait())
        self.assertEqual(items[0][1][0], 5)  # oldest five gone
        self.assertEqual(items[-1][1][0], 104)
        self.assertTrue(items[-1][2] & C.F_GAP)
        src.close()

    def test_gap_flag_on_next_frame_after_drop(self):
        sd = FakeSD()
        src, _, _ = make(sd)
        src._open()
        cb = sd.streams[0].callback
        for _ in range(101):
            cb(PCM, 320, None, Flags())
        self.assertTrue(src._gap_pending)
        cb(PCM, 320, None, Flags())  # queue full again, drops, flags this one
        self.assertEqual(src.counters["dropped"], 2)
        src.close()

    def test_silent_callback_raises_stall(self):
        sd = FakeSD()
        src, clock, _ = make(sd, stall_s=1.0)
        out, err = [], []
        th = run_gen(src, out, err)
        self.assertTrue(wait_for(lambda: sd.streams))
        sd.streams[0].callback(PCM, 320, None, Flags())
        self.assertTrue(wait_for(lambda: out))
        clock.advance(2.0)
        th.join(3)
        self.assertFalse(th.is_alive())
        self.assertTrue(err and isinstance(err[0], CaptureStall))
        self.assertTrue(sd.streams[0].closed)
        self.assertEqual(src.health().state, "stalled")

    def test_fault_hook_open_raises(self):
        src, _, ctx = make()
        ctx.fault.arm("capture.open", "raise")
        with self.assertRaises(C.InjectedFault):
            next(iter(src.frames()))

    def test_device_change_event(self):
        sd = FakeSD()
        src, _, ctx = make(sd)
        got = []
        ctx.bus.subscribe("device.changed", got.append)
        self.assertFalse(src.poll_once())
        self.assertFalse(src.poll_once())
        sd.default.device = (2, 3)
        self.assertTrue(src.poll_once())
        ctx.bus.drain()
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["old"], got[0]["new"]), ("Mic A", "Mic B"))

    def test_device_change_restarts_stream(self):
        sd = FakeSD()
        src, _, _ = make(sd)
        out, err = [], []
        th = run_gen(src, out, err)
        self.assertTrue(wait_for(lambda: sd.streams))
        sd.default.device = (2, 3)
        src.poll_once()
        th.join(3)
        self.assertTrue(err and isinstance(err[0], CaptureStall))

    def test_close_with_hung_stop_abandoned_within_1s(self):
        sd = FakeSD()
        src, _, _ = make(sd)
        src._open()
        FakeStream.hang_stop = True
        t0 = time.monotonic()
        src.close()
        dt = time.monotonic() - t0
        sd.streams[0].hung.set()
        self.assertLess(dt, 1.6)
        self.assertEqual(src.counters["close_abandoned"], 1)

    def test_sounddevice_missing_reports(self):
        src = SoundDeviceSource(T.make_ctx(clock=T.FakeClock()), poller=False)
        try:
            import sounddevice  # noqa: F401
            self.skipTest("sounddevice installed")
        except Exception:
            pass
        with self.assertRaises(CaptureUnavailable):
            next(iter(src.frames()))

    def test_loopback_source(self):
        src, _, _ = make(FakeSD())
        lb = src.loopback_source()
        self.assertIsNotNone(lb)
        lb._open()
        self.assertTrue(lb._sd.streams[-1].kw["extra_settings"].loopback)
        self.assertEqual(lb._sd.streams[-1].kw["device"], 3)
        lb.close()
        src2, _, _ = make(FakeSD(wasapi=False))
        self.assertIsNone(src2.loopback_source())

    def test_open_failure_is_unavailable(self):
        sd = FakeSD()
        sd.RawInputStream = lambda **kw: (_ for _ in ()).throw(OSError("boom"))
        src, _, _ = make(sd)
        with self.assertRaises(CaptureUnavailable):
            next(iter(src.frames()))



class LateOpen(unittest.TestCase):
    def test_stream_that_opens_after_the_deadline_is_released(self):
        from voice.listening import capture_win as CW
        gate = threading.Event()
        made = []

        def slow():
            gate.wait(5)
            st = FakeStream(callback=lambda *a: None)
            made.append(st)
            return st
        late = []
        done, res, exc = CW._bounded(slow, 0.05, on_late=lambda st: late.append(st))
        self.assertFalse(done)
        gate.set()
        end = time.monotonic() + 2
        while not late and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(late, made)

    def test_bounded_fast_path_unchanged(self):
        from voice.listening import capture_win as CW
        self.assertEqual(CW._bounded(lambda: 7, 1.0), (True, 7, None))
        done, r, e = CW._bounded(lambda: 1 / 0, 1.0)
        self.assertTrue(done)
        self.assertIsInstance(e, ZeroDivisionError)


if __name__ == "__main__":
    unittest.main()


class StartFailureFallsBack(unittest.TestCase):
    """Round 17, real laptop: WASAPI created fine but every start() failed with -9999 WdmSyncIoctl, and nothing
    fell back. Each candidate is now created AND started; the same mic under MME is tried next."""

    def test_start_failure_tries_mme_twin(self):
        import voice.listening.capture_win as cw
        started = []

        class Stream:
            def __init__(self, device=None, extra_settings=None, **kw):
                self.device, self.extra = device, extra_settings
            def start(self):
                if self.device == 24:   # WASAPI Kreo Owl: starts fail on that laptop
                    raise RuntimeError("Error starting stream: Unanticipated host error [PaErrorCode -9999]")
                started.append(self.device)
            def stop(self): pass
            def close(self): pass
            def abort(self): pass

        apis = [{"name": "MME", "default_input_device": 1}, {"name": "Windows WASAPI", "default_input_device": 24}]
        devs = [{"name": "x", "max_input_channels": 0, "hostapi": 0}] * 1 + \
               [{"name": "Microphone (Kreo Owl Audio)", "max_input_channels": 2, "hostapi": 0}] + \
               [{"name": "y", "max_input_channels": 0, "hostapi": 0}] * 22 + \
               [{"name": "Microphone (Kreo Owl Audio)", "max_input_channels": 2, "hostapi": 1}]

        class SD:
            RawInputStream = Stream
            class WasapiSettings:
                def __init__(self, **kw): pass
            default = type("D", (), {"device": [1, 5]})()
            def query_hostapis(self, i=None): return apis if i is None else apis[i]
            def query_devices(self, i=None, kind=None):
                if i is None and kind is None:
                    return devs
                if i is None:
                    return {**devs[24], "index": 24}
                return devs[i]

        src = cw.SoundDeviceSource(sd=SD())
        st = None
        for label, make in src._candidates():
            try:
                st = make(); st.start(); break
            except RuntimeError:
                st = None
        self.assertIsNotNone(st)
        self.assertEqual(started, [1])          # WASAPI 24 failed at start, then plain 24 failed, then the MME twin
