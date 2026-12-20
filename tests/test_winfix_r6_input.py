"""winfix-r6 (mic stream thread, window clamping, draw with no target, open-app verify)."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402
import threading
import time
import types
import unittest
import unittest.mock

from voice.listening import capture_win as CW
from voice.listening import testing as T

import win_bar_support as sup
from drawing import host as dhost


class ThreadedStream:
    """Like WASAPI: start() fails unless it runs on the thread that created the stream."""

    def __init__(self, **kw):
        self.owner = threading.get_ident()
        self.started = self.closed = False

    def start(self):
        if threading.get_ident() != self.owner:
            raise OSError("-9999 WdmSyncIoctl 0x490")
        self.started = True

    def abort(self):
        pass

    stop = abort

    def close(self):
        self.closed = True


class SD:
    default = type("D", (), {"device": (1, 3)})()

    def __init__(self):
        self.streams = []

    def query_hostapis(self):
        return [{"name": "MME"}]

    def query_devices(self, dev=None, kind=None):
        return {"index": 1, "name": "Mic"}

    def RawInputStream(self, **kw):
        s = ThreadedStream(**kw)
        self.streams.append(s)
        return s


class StreamThread(unittest.TestCase):
    def test_stream_is_created_and_started_on_one_thread(self):
        sd = SD()
        src = CW.SoundDeviceSource(T.make_ctx(clock=T.FakeClock()), sd=sd, poller=False)
        src._open()
        self.assertTrue(sd.streams[0].started)
        self.assertEqual(src._state, "running")

    def test_start_failure_closes_stream_and_reports_unavailable(self):
        sd = SD()

        class Bad(ThreadedStream):
            def start(self):
                raise OSError("boom")
        sd.RawInputStream = lambda **kw: sd.streams.append(Bad(**kw)) or sd.streams[-1]
        src = CW.SoundDeviceSource(T.make_ctx(clock=T.FakeClock()), sd=sd, poller=False)
        with self.assertRaises(CW.CaptureUnavailable):
            src._open()
        self.assertTrue(sd.streams[0].closed)

    def test_slow_open_still_times_out(self):
        sd = SD()
        gate = threading.Event()
        orig = sd.RawInputStream
        sd.RawInputStream = lambda **kw: (gate.wait(3), orig(**kw))[1]
        src = CW.SoundDeviceSource(T.make_ctx(clock=T.FakeClock()), sd=sd, poller=False)
        old, CW.OPEN_BOUND_S = CW.OPEN_BOUND_S, 0.05
        try:
            with self.assertRaises(CW.CaptureUnavailable):
                src._open()
        finally:
            CW.OPEN_BOUND_S = old
            gate.set()
        end = time.monotonic() + 2
        while not sd.streams and time.monotonic() < end:
            time.sleep(0.01)
        time.sleep(0.1)
        self.assertTrue(sd.streams[0].closed)   # late stream released, not leaked


class Clamp(unittest.TestCase):
    PANEL = (0, -160, 2560, 1400)     # laptop panel whose work area starts above 0

    def test_settings_window_off_the_top_is_pulled_down(self):
        x, y = sup.clamp_to_work_area(3062, -697, 960, 700, [self.PANEL, (2560, 0, 1920, 1040)], top_margin=48)
        self.assertGreaterEqual(y, -160 + 48)
        self.assertEqual(x, 3062)   # already inside the second monitor: only y moves

    def test_window_inside_is_untouched(self):
        self.assertEqual(sup.clamp_to_work_area(100, 50, 960, 700, [self.PANEL], top_margin=48), (100, 50))

    def test_nothing_overlaps_goes_to_first_area(self):
        x, y = sup.clamp_to_work_area(9000, 9000, 400, 300, [self.PANEL])
        self.assertEqual((x, y), (2160, 940))

    def test_taller_than_area_pins_title_or_bottom(self):
        self.assertEqual(sup.clamp_to_work_area(0, 0, 500, 2000, [(0, 0, 1000, 1000)], top_margin=48)[1], 48)
        self.assertEqual(sup.clamp_to_work_area(0, 0, 500, 2000, [(0, 0, 1000, 1000)], keep_bottom=True)[1], -1000)

    def test_no_areas_is_a_no_op(self):
        self.assertEqual(sup.clamp_to_work_area(5, 6, 1, 1, []), (5, 6))


class DrawNoTarget(unittest.TestCase):
    def task(self, ret):
        eng = types.SimpleNamespace(draw=lambda a: ret, open=lambda: False, context=lambda: [])
        return types.SimpleNamespace(d=types.SimpleNamespace(draw=eng, overlay_until=0, overlay=[]))

    def test_no_target_is_its_own_non_retried_failure(self):
        t = self.task({"ok": False, "why": "d1: no usable target (n, mark, text, win or px)"})
        with self.assertRaises(dhost.DrawNoTarget):
            dhost.act(t, {"do": "draw", "shape": "label", "text": "Note"})

    def test_other_failures_stay_plain_draw_failed(self):
        t = self.task({"ok": False, "why": "text 'x' not found"})
        with self.assertRaises(dhost.DrawFailed) as c:
            dhost.act(t, {"do": "draw"})
        self.assertNotIsInstance(c.exception, dhost.DrawNoTarget)

    def test_real_engine_reports_no_target(self):
        from drawing import schema
        try:
            specs, errs = schema.normalize({"do": "draw", "shape": "box"})
        except schema.SchemaError as e:
            errs, specs = [str(e)], []
        self.assertFalse(specs)


class OpenVerify(unittest.TestCase):
    def test_window_found_marks_open_verified(self):
        import nimbusd
        t = types.SimpleNamespace(did=["open"])
        with unittest.mock.patch.object(nimbusd, "find_app_window", return_value={"address": "1"}):
            self.assertTrue(nimbusd.Task.verify_app_opened(t, "calculator"))
        self.assertEqual(t.did, ["open_verified"])
        self.assertIn("open_verified", nimbusd.DETERMINISTIC)

    def test_no_window_stays_unverified(self):
        import nimbusd
        t = types.SimpleNamespace(did=["open"])
        with unittest.mock.patch.object(nimbusd, "find_app_window", return_value=None), \
                unittest.mock.patch.object(nimbusd.time, "sleep"):
            self.assertFalse(nimbusd.Task.verify_app_opened(t, "calculator"))
        self.assertEqual(t.did, ["open"])


if __name__ == "__main__":
    unittest.main()
