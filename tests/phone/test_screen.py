"""Screen view manager: approval flow, auto-stop reasons, fail-closed indicator, frame pacing (part 10).
No real capture, no threads, no network: a fake capturer, a fake clock and recording send/emit."""
import base64
import io
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from phone import consent, screen  # noqa: E402

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None


def jpeg_of(color, size=(64, 40)):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "JPEG")
    return out.getvalue()


class FakeCapturer:
    def __init__(self):
        self.i = 0
        self.fail = 0
        self.same = False
        self.calls = 0

    def available(self):
        return True

    def grab(self):
        self.calls += 1
        if self.fail:
            raise screen.CaptureError("x")
        if not self.same:
            self.i += 1
        return jpeg_of(((self.i * 40) % 250, (self.i * 90) % 250, 10)), 64, 40


class Rig(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self._old = os.environ.get("NIMBUS_PHONE_CONSENT")
        os.environ["NIMBUS_PHONE_CONSENT"] = os.path.join(self.d.name, "c.json")
        consent.reset_cache()
        consent.set_allowed(True)
        self.t = [1000.0]
        self.sent, self.events = [], []
        self.alive = True
        self.locked = False
        self.cap = FakeCapturer()
        self.mgr = screen.ScreenManager(self.send, self.emit, capturer=self.cap, clock=lambda: self.t[0],
                                        locked=lambda: self.locked, max_s=60, idle_s=10, run_thread=False)

    def tearDown(self):
        self.mgr.shutdown()
        if self._old is None:
            os.environ.pop("NIMBUS_PHONE_CONSENT", None)
        else:
            os.environ["NIMBUS_PHONE_CONSENT"] = self._old
        consent.reset_cache()
        self.d.cleanup()

    def send(self, device, msg):
        self.sent.append((device, msg))
        return self.alive

    def emit(self, ev, data):
        self.events.append((ev, data))

    def of(self, t):
        return [m for _, m in self.sent if m["t"] == t]

    def ev(self, name):
        return [d for e, d in self.events if e == name]

    def start(self, fps=None):
        self.mgr.handle("d1", "Pixel 8", {"t": "screen_start", "fps": fps} if fps else {"t": "screen_start"})
        req = self.ev("phone_screen_request")[-1]
        self.assertTrue(self.mgr.answer(req["id"], True))
        return req

    def step(self, dt=1.0):
        self.t[0] += dt
        s = self.mgr._session
        r = s.step(self.t[0])
        if r:
            self.mgr.stop(r, device=s.device)
        return r


class Approval(Rig):
    def test_request_shows_pc_card_and_waits(self):
        self.mgr.handle("d1", "Pixel 8", {"t": "screen_start"})
        self.assertEqual(len(self.ev("phone_screen_request")), 1)
        self.assertEqual(self.ev("phone_screen_request")[0]["name"], "Pixel 8")
        self.assertEqual(len(self.of("screen_pending")), 1)
        self.assertIsNone(self.mgr.active())
        self.assertEqual(self.cap.calls, 0)  # nothing captured before approval
        self.assertEqual(self.ev("phone_indicator"), [])

    def test_approve_starts_with_indicator_first(self):
        self.start()
        self.assertIsNotNone(self.mgr.active())
        ind = self.ev("phone_indicator")
        self.assertTrue(ind and ind[0]["active"] and ind[0]["name"] == "Pixel 8")
        self.assertEqual(self.of("screen_started")[0]["max_s"], 60)
        self.assertEqual(self.cap.calls, 0)

    def test_deny(self):
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        rid = self.ev("phone_screen_request")[0]["id"]
        self.assertFalse(self.mgr.answer(rid, False))
        self.assertEqual(self.of("screen_denied")[-1]["reason"], "denied")
        self.assertIsNone(self.mgr.active())
        self.assertEqual(self.ev("phone_screen_request_done")[-1]["result"], "denied")
        self.mgr.handle("d1", "P", {"t": "screen_start"})  # cooldown
        self.assertEqual(self.of("screen_denied")[-1]["reason"], "cooldown")

    def test_phone_cannot_approve_itself(self):
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        rid = self.ev("phone_screen_request")[0]["id"]
        self.assertFalse(self.mgr.answer(rid, True, by="phone"))
        self.assertIsNone(self.mgr.active())
        self.assertTrue(self.mgr.approvals.pending())

    def test_not_allowed_in_settings(self):
        consent.set_allowed(False)
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        self.assertEqual(self.of("screen_denied")[-1]["reason"], "disabled")
        self.assertEqual(self.ev("phone_screen_request"), [])

    def test_killed_blocks(self):
        consent.trip()
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        self.assertEqual(self.of("screen_denied")[-1]["reason"], "killed")

    def test_opt_in_withdrawn_between_request_and_approval(self):
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        rid = self.ev("phone_screen_request")[0]["id"]
        consent.set_allowed(False)
        self.assertFalse(self.mgr.answer(rid, True))
        self.assertIsNone(self.mgr.active())
        self.assertEqual(self.of("screen_denied")[-1]["reason"], "disabled")

    def test_no_capture_tool(self):
        class Nope(FakeCapturer):
            def available(self):
                return False
        self.mgr.capturer = Nope()
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        self.assertEqual(self.of("screen_denied")[-1]["reason"], "no_capture")

    def test_second_device_is_busy(self):
        self.start()
        self.mgr.handle("d2", "Other", {"t": "screen_start"})
        self.assertEqual(self.of("screen_denied")[-1]["reason"], "busy")

    def test_request_times_out(self):
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        self.t[0] += 61
        self.mgr.tick_requests()
        self.assertEqual(self.of("screen_denied")[-1]["reason"], "timeout")
        self.assertEqual(self.ev("phone_screen_request_done")[-1]["result"], "timeout")

    def test_cancel_by_phone(self):
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        self.mgr.handle("d1", "P", {"t": "screen_cancel"})
        self.assertEqual(self.ev("phone_screen_request_done")[-1]["result"], "cancelled")
        self.assertFalse(self.mgr.approvals.pending())

    def test_bad_fps_is_clamped(self):
        for given, want in ((99, 2.0), (0.01, 0.5), ("x", 1.0), (float("nan"), 1.0), (None, 1.0), (1.5, 1.5)):
            self.assertEqual(self.mgr._fps(given), want, given)


class Indicator(Rig):
    def test_fail_closed_no_emit(self):
        self.mgr.indicator.set_emit(None)
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        self.assertEqual(self.of("screen_denied")[-1]["reason"], "no_indicator")
        self.assertEqual(self.cap.calls, 0)

    def test_fail_closed_emit_breaks_at_start(self):
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        rid = self.ev("phone_screen_request")[0]["id"]

        def boom(ev, d):
            if ev == "phone_indicator":
                raise RuntimeError("x")
        self.mgr.indicator.set_emit(boom)
        self.assertFalse(self.mgr.answer(rid, True))
        self.assertEqual(self.cap.calls, 0)
        self.assertIsNone(self.mgr.active())

    def test_emit_breaks_mid_session_stops(self):
        self.start()
        self.step(1.0)

        def boom(ev, d):
            raise RuntimeError("x")
        self.mgr.indicator.set_emit(boom)
        self.assertEqual(self.step(1.0), "indicator")
        self.assertIsNone(self.mgr.active())
        self.assertEqual(self.of("screen_stopped")[-1]["reason"], "indicator")

    def test_repeats_each_second_then_goes_off(self):
        self.start()
        n0 = len(self.ev("phone_indicator"))
        self.step(0.4)
        self.assertEqual(len(self.ev("phone_indicator")), n0)
        self.step(0.7)
        self.assertEqual(len(self.ev("phone_indicator")), n0 + 1)
        self.mgr.stop("user")
        last = self.ev("phone_indicator")[-1]
        self.assertFalse(last["active"])

    def test_stop_sends_off_even_if_emit_fails(self):
        self.start()
        self.mgr.indicator.set_emit(lambda e, d: 1 / 0)
        self.assertTrue(self.mgr.stop("user"))
        self.assertEqual(self.of("screen_stopped")[-1]["reason"], "user")


class Frames(Rig):
    def ack_all(self):
        n = max([m["n"] for m in self.of("screen_frame")] or [0])
        self.mgr.handle("d1", "P", {"t": "screen_ack", "n": n})

    def test_frames_are_jpeg_base64_to_the_one_device(self):
        self.start()
        self.step(1.0)
        fr = self.of("screen_frame")
        self.assertEqual(len(fr), 1)
        self.assertEqual(self.sent[-1][0], "d1")
        raw = base64.b64decode(fr[0]["b64"])
        self.assertEqual(raw[:3], b"\xff\xd8\xff")
        self.assertEqual((fr[0]["w"], fr[0]["h"], fr[0]["n"]), (64, 40, 1))

    def test_pacing_matches_fps(self):
        self.start(fps=2)
        for _ in range(10):
            self.step(0.25)
            self.ack_all()
        self.assertEqual(len(self.of("screen_frame")), 5)

    def test_identical_frames_not_resent(self):
        self.start()
        self.step(1.0)
        self.cap.same = True
        for _ in range(5):
            self.step(1.0)
            self.ack_all()
        self.assertEqual(len(self.of("screen_frame")), 1)

    def test_slow_viewer_frames_dropped_not_queued(self):
        self.start(fps=2)
        for _ in range(12):
            self.step(0.5)
            self.mgr.handle("d1", "P", {"t": "screen_ack", "n": 0})  # alive but not consuming
        self.assertEqual(len(self.of("screen_frame")), screen.Session.MAX_INFLIGHT)

    def test_ack_from_wrong_device_ignored(self):
        self.start()
        self.step(1.0)
        self.mgr.handle("d2", "Other", {"t": "screen_ack", "n": 1})
        self.assertEqual(self.mgr._session.acked, 0)

    def test_bogus_ack_values(self):
        self.start()
        self.step(1.0)
        for n in (-1, 99, "1", None, True, 1.5):
            self.mgr.handle("d1", "P", {"t": "screen_ack", "n": n})
        self.assertEqual(self.mgr._session.acked, 0)

    def test_capture_failures_stop_after_three(self):
        self.start()
        self.cap.fail = 1
        self.assertIsNone(self.step(1.0))
        self.assertIsNone(self.step(1.0))
        self.assertEqual(self.step(1.0), "error")
        self.assertEqual(self.of("screen_stopped")[-1]["reason"], "error")

    def test_one_good_frame_resets_error_count(self):
        self.start()
        self.cap.fail = 1
        self.step(1.0)
        self.step(1.0)
        self.cap.fail = 0
        self.step(1.0)
        self.ack_all()
        self.cap.fail = 1
        self.assertIsNone(self.step(1.0))
        self.assertIsNone(self.step(1.0))

    def test_send_false_means_disconnect(self):
        self.start()
        self.alive = False
        self.assertEqual(self.step(1.0), "disconnect")

    def test_send_raising_means_disconnect(self):
        self.start()

        def boom(d, m):
            raise OSError("x")
        self.mgr.send = boom
        self.assertEqual(self.step(1.0), "disconnect")


class AutoStop(Rig):
    def ack_loop(self, seconds, dt=1.0):
        for _ in range(int(seconds / dt)):
            r = self.step(dt)
            if r:
                return r
            self.mgr.handle("d1", "P", {"t": "screen_ack", "n": self.mgr._session.n})

    def test_max_duration(self):
        self.start()
        self.assertEqual(self.ack_loop(100), "max_duration")
        self.assertEqual(self.of("screen_stopped")[-1]["reason"], "max_duration")
        self.assertTrue(self.t[0] - 1000 <= 61)

    def test_idle_when_viewer_silent(self):
        self.start()
        r = None
        for _ in range(20):
            r = self.step(1.0)
            if r:
                break
        self.assertEqual(r, "idle")
        self.assertTrue(self.t[0] - 1000 <= 11)

    def test_acks_keep_it_alive(self):
        self.start()
        self.assertIsNone(self.ack_loop(30))

    def test_locked(self):
        self.start()
        self.step(1.0)
        self.locked = True
        self.assertEqual(self.step(1.0), "locked")
        self.assertEqual(self.cap.calls, 1)  # no capture once locked

    def test_disconnect_event(self):
        self.start()
        self.mgr.on_disconnect("d1")
        self.assertIsNone(self.mgr.active())
        self.assertEqual(self.of("screen_stopped")[-1]["reason"], "disconnect")
        self.assertFalse(self.ev("phone_indicator")[-1]["active"])

    def test_disconnect_cancels_pending_request(self):
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        self.mgr.on_disconnect("d1")
        self.assertFalse(self.mgr.approvals.pending())

    def test_user_stop_from_phone_only_own_session(self):
        self.start()
        self.mgr.handle("d2", "Other", {"t": "screen_stop"})
        self.assertIsNotNone(self.mgr.active())
        self.mgr.handle("d1", "P", {"t": "screen_stop"})
        self.assertIsNone(self.mgr.active())

    def test_pc_stop(self):
        self.start()
        self.assertTrue(self.mgr.stop("pc"))
        self.assertEqual(self.of("screen_stopped")[-1]["reason"], "pc")

    def test_kill_switch_stops_everything(self):
        self.start()
        self.mgr.handle("d2", "Other", {"t": "screen_start"})  # busy, no pending
        self.mgr.kill()
        self.assertIsNone(self.mgr.active())
        self.assertEqual(self.of("screen_stopped")[-1]["reason"], "killed")
        last = self.ev("phone_indicator")[-1]
        self.assertFalse(last["active"])
        self.assertTrue(last["killed"])
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        self.assertEqual(self.of("screen_denied")[-1]["reason"], "killed")

    def test_kill_cancels_pending(self):
        self.mgr.handle("d1", "P", {"t": "screen_start"})
        consent.trip()
        self.assertFalse(self.mgr.approvals.pending())
        self.assertEqual(self.ev("phone_screen_request_done")[-1]["result"], "killed")

    def test_opt_in_off_mid_session(self):
        self.start()
        consent.set_allowed(False)
        self.assertIsNone(self.mgr.active())
        self.assertEqual(self.of("screen_stopped")[-1]["reason"], "disabled")

    def test_stopped_session_never_captures_again(self):
        self.start()
        self.step(1.0)
        s = self.mgr._session
        self.mgr.stop("user")
        n = self.cap.calls
        self.assertEqual(s.step(self.t[0] + 5), "user")
        self.assertEqual(self.cap.calls, n)

    def test_frames_never_in_daemon_events(self):
        self.start()
        self.step(1.0)
        self.assertTrue(self.of("screen_frame"))
        for _, data in self.events:
            self.assertNotIn("b64", data)


class Threaded(Rig):
    """One real-thread run with a real (tiny) clock to prove the loop starts, streams and stops."""

    def test_thread_streams_and_stops(self):
        got = threading.Event()
        frames = []

        def send(d, m):
            if m["t"] == "screen_frame":
                frames.append(m)
                got.set()
            return True
        mgr = screen.ScreenManager(send, self.emit, capturer=self.cap, max_s=5, idle_s=5, locked=lambda: False,
                                   default_fps=2)
        try:
            mgr.handle("d1", "P", {"t": "screen_start"})
            rid = self.ev("phone_screen_request")[-1]["id"]
            self.assertTrue(mgr.answer(rid, True))
            self.assertTrue(got.wait(3.0))
            mgr.stop("user")
            th = mgr._thread
            th.join(2.0)
            self.assertFalse(th.is_alive())
        finally:
            mgr.shutdown()


class Encode(unittest.TestCase):
    @unittest.skipIf(Image is None, "Pillow missing")
    def test_downscale_and_format(self):
        out = io.BytesIO()
        Image.new("RGB", (2560, 1440), (30, 60, 90)).save(out, "PNG")
        jpg, w, h = screen.encode_jpeg(out.getvalue(), max_width=1280, quality=50)
        self.assertEqual((w, h), (1280, 720))
        self.assertEqual(jpg[:2], b"\xff\xd8")
        self.assertEqual(Image.open(io.BytesIO(jpg)).size, (1280, 720))

    @unittest.skipIf(Image is None, "Pillow missing")
    def test_rgba_and_small_not_upscaled(self):
        out = io.BytesIO()
        Image.new("RGBA", (100, 50), (1, 2, 3, 0)).save(out, "PNG")
        _, w, h = screen.encode_jpeg(out.getvalue())
        self.assertEqual((w, h), (100, 50))

    def test_garbage_raises(self):
        with self.assertRaises(screen.CaptureError):
            screen.encode_jpeg(b"not an image")


class Backends(unittest.TestCase):
    def names(self, plat, env):
        return [b.name for b in screen.candidates(plat, env)]

    def test_wayland_order(self):
        self.assertEqual(self.names("linux", {"WAYLAND_DISPLAY": "wayland-1"})[0], "grim")
        self.assertEqual(self.names("linux", {"XDG_SESSION_TYPE": "wayland"})[0], "grim")

    def test_x11_and_windows(self):
        self.assertEqual(self.names("linux", {"DISPLAY": ":0"})[0], "mss")
        self.assertIn("imagegrab", self.names("win32", {}))
        self.assertNotIn("grim", self.names("win32", {}))

    def test_pick_none_when_nothing(self):
        orig = screen.candidates
        screen.candidates = lambda p=None, e=None: []
        try:
            self.assertIsNone(screen.pick_backend())
            self.assertFalse(screen.Capturer(backend=None).available())
            with self.assertRaises(screen.CaptureError):
                screen.Capturer(backend=None).grab()
        finally:
            screen.candidates = orig

    def test_locked_probe(self):
        os.environ["XDG_SESSION_ID"] = "1"
        try:
            orig = screen.shutil.which
            screen.shutil.which = lambda n: "/bin/" + n
            try:
                self.assertTrue(screen.is_locked("linux", run=lambda c: "yes\n"))
                self.assertFalse(screen.is_locked("linux", run=lambda c: "no\n"))
                self.assertFalse(screen.is_locked("linux", run=lambda c: 1 / 0))
            finally:
                screen.shutil.which = orig
        finally:
            os.environ.pop("XDG_SESSION_ID", None)


if __name__ == "__main__":
    unittest.main()
