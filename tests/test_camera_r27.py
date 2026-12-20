"""Round 27: a camera loop never lies about running, and a start that fails says so (fakes only, no camera, no mediapipe)."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),) if _p not in _sys.path]  # noqa: E402,E702
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E402
import threading
import time
import unittest
from unittest import mock

from camera_testkit import CamCase
import test_camera_gesture_keys as tgk
import test_camera_posture_coach as tpc
import test_camera_presence_pause as tpp
from camera import consent, devices, live, router, settings_api
from camera import features as feat
from camera.errors import CameraError
from camera.features import FeatureSpec, Result
from camera.features import gesture_keys as gk
from camera.features import posture_coach as pc
from camera.features import presence_pause as pp


class GestureLoopDies(tgk.LoopCase):
    def test_a_crash_in_the_thread_stops_the_loop_says_so_and_frees_the_camera(self):
        lp = self.loop(tgk.script(("Open_Palm", 3))).open()
        gk._loop = lp
        self.addCleanup(lambda: setattr(gk, "_loop", None))
        with mock.patch.object(lp, "step", side_effect=ValueError("boom")):
            lp._run()   # what the thread does; it must not raise out of the thread
        self.assertFalse(lp.running)
        self.assertFalse(gk.is_running())
        self.assertIn("ValueError", lp.reason)
        self.assertTrue(any("Gestures stopped" in str(s) for s in self.ctx.said))
        self.assertEqual(self.broker.active_leases(), [])

    def test_a_loop_whose_thread_is_gone_is_not_running(self):
        lp = self.loop(tgk.script(("Open_Palm", 3))).open()
        t = threading.Thread(target=lambda: None)
        t.start(); t.join()
        lp._thread = t
        gk._loop = lp
        self.addCleanup(lambda: setattr(gk, "_loop", None))
        self.assertTrue(lp.running)
        self.assertFalse(gk.is_running())


class PostureLoopDies(tpc.CoachCase):
    def test_a_crash_stops_the_coach_and_closes_the_lease(self):
        c = self.coach()
        c.start()
        self.assertTrue(c.running)
        with mock.patch.object(c, "step_once", side_effect=KeyError("x")):
            c._loop()
        self.assertFalse(c.running)
        self.assertTrue(any("stopped" in s for s in self.said))
        self.assertEqual(self.broker.active_leases(), [])


class PresenceFailsLoudly(tpp.Presence):
    def test_a_detector_that_always_fails_stops_the_watch_with_a_message(self):
        class Broken:
            def count(self, image):
                raise RuntimeError("api changed")
        self.det = Broken()
        w = self.make()
        for _ in range(pp.MAX_BAD_TICKS + 2):
            self.second(w)
        self.assertFalse(w.running)
        self.assertTrue(any("face detector failed" in s for s in self.said), self.said)

    def test_a_ticking_error_that_repeats_stops_the_thread(self):
        w = self.make()
        with mock.patch.object(w, "tick", side_effect=OSError("x")), mock.patch.object(pp, "SAMPLE_S", 0.001):
            w._stop.clear()
            w._run()
        self.assertFalse(w.running)
        self.assertTrue(any("kept failing" in s for s in self.said), self.said)


class OpenFailureText(unittest.TestCase):
    def test_busy_and_permission_are_told_apart(self):
        dev = devices.Device("v4l2:0", "Cam", "v4l2", "/dev/video0")
        with mock.patch.object(devices.os, "access", return_value=True):
            self.assertIn("another program", devices._open_failure(dev))
        with mock.patch.object(devices.os, "access", return_value=False):
            self.assertIn("video group", devices._open_failure(dev))
        self.assertEqual(devices._open_failure(devices.Device("msmf:0", "C", "msmf", "0")), "could not open the camera")


class StartReports(CamCase):
    def setUp(self):
        super().setUp()
        saved, saved_env, saved_sink = dict(feat.registry), dict(router._env), live._result_sink
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved), router._env.update(saved_env),
                                 live.set_result_sink(saved_sink)))
        feat.registry.clear()
        self.out, self.sink = [], []
        self.result = Result(ok=False, text="Gestures could not start: /dev/video0 is busy.")
        self.alive = False

        def run(ctx, text):
            ctx.say(self.result.text)
            return self.result
        feat.register_feature(FeatureSpec(id="gesture-keys", title="Gestures", icon="x", default_fps=1, phrases=[r"enable gestures"],
                                          needs_vision=False, cloud_capable=False, run=run, description="d"))
        broker = mock.Mock()
        broker.active_leases = lambda block_s=None: []
        router._env.update(emit=lambda ev, d: self.out.append((ev, d)), broker=broker, confirm=None, vision=None)
        for p in (mock.patch.object(feat, "discover", return_value=[]),
                  mock.patch.object(live, "thread_alive", lambda fid: self.alive)):
            p.start(); self.addCleanup(p.stop)
        live.set_result_sink(lambda fid, ok, text: self.sink.append((fid, ok, text)))
        consent.grant("gesture-keys")

    def test_a_failed_resume_start_shows_a_card_and_tells_settings(self):
        live.start_reporting("gesture-keys")
        self.assertEqual(self.sink, [("gesture-keys", False, "Gestures could not start: /dev/video0 is busy.")])
        cards = [d for ev, d in self.out if ev == "card"]
        self.assertTrue(cards and "busy" in cards[-1]["text"])
        self.assertEqual([d for ev, d in self.out if ev == "say"], ["Gestures could not start: /dev/video0 is busy."])   # said once

    def test_an_on_that_has_no_loop_behind_it_is_a_failure(self):
        self.result = Result(ok=True, text="Gestures are on.")
        self.alive = False
        self.assertIn("did not start", live.start("gesture-keys"))

    def test_a_real_start_is_reported_ok_to_settings(self):
        self.result = Result(ok=True, text="Gestures are on.")
        self.alive = True
        live.start_reporting("gesture-keys")
        self.assertEqual(self.sink, [("gesture-keys", True, "")])

    def test_resume_uses_the_reporting_start(self):
        live.set_paused(["gesture-keys"])
        calls = []
        with mock.patch.object(live, "start_reporting", side_effect=calls.append):
            self.assertIn("Resuming", router.resume_paused())
            for t in threading.enumerate():
                if t.name.startswith("camera-start-"):
                    t.join(2)
        self.assertEqual(calls, ["gesture-keys"])


class BadBroker:
    def __init__(self):
        self.observers = []

    def add_observer(self, cb):
        self.observers.append(cb)


class SettingsFollowsLeases(unittest.TestCase):
    def test_a_lease_change_pushes_the_state(self):
        b, pushed = BadBroker(), []
        saved = (settings_api._notifier, settings_api._watched, settings_api._push_timer)
        self.addCleanup(lambda: (setattr(settings_api, "_notifier", saved[0]), setattr(settings_api, "_watched", saved[1]),
                                 setattr(settings_api, "_push_timer", saved[2])))
        with mock.patch.object(live, "_broker", return_value=b), mock.patch.object(settings_api, "PUSH_DELAY_S", 0.01), \
                mock.patch.object(settings_api, "_push", lambda error="": pushed.append(1)), mock.patch.object(settings_api.deps, "set_notifier"):
            settings_api._watched = None
            settings_api.set_notifier(lambda st: None)
            self.assertEqual(b.observers, [settings_api._lease_changed])
            for _ in range(3):
                b.observers[0]({"event": "open"})   # a burst is one push
            time.sleep(0.2)
        self.assertEqual(pushed, [1])


if __name__ == "__main__":
    unittest.main()
