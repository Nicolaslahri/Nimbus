"""Round 30, a switch the user flipped on stays on: a continuous camera feature (gestures, presence pause, posture coach)
that was running because the user started it comes back by itself after a daemon restart; one the user stopped, camera
off, and one that stopped by itself stay off; a shutdown never clears the wanted set. No real camera (camera/fakes.py).
Run alone: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_r30_stayon"""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.dirname(_os.path.abspath(__file__))) if _p not in _sys.path]  # noqa: E402,E702
import threading
import unittest
from unittest import mock

from camera import consent, kill, live, router, wanted
from camera import features as feat
from camera.features import FeatureSpec, Result
from camera_testkit import CamCase

FIDS = ("gesture-keys", "presence-pause", "posture-coach")
START = {"gesture-keys": "enable gestures", "presence-pause": "pause when I leave", "posture-coach": "start posture coach"}
STOP = {"gesture-keys": "gestures off", "presence-pause": "stop watching", "posture-coach": "stop posture coach"}


class StayOn(CamCase):
    def setUp(self):
        super().setUp()
        self.out, self.ran, self.leases = [], [], {}
        saved, saved_reg = dict(router._env), dict(feat.registry)
        self.addCleanup(lambda: (router._env.update(saved), feat.registry.clear(), feat.registry.update(saved_reg)))
        self.addCleanup(live.clear_paused)
        feat.registry.clear()
        for fid in FIDS:
            feat.register_feature(FeatureSpec(id=fid, title=fid, icon="x", default_fps=1, phrases=[START[fid], STOP[fid]],
                                              needs_vision=False, cloud_capable=False, run=self._runner(fid), description="d"))
        for target in (mock.patch.object(feat, "discover", return_value=[]),
                       mock.patch.object(live, "thread_alive", lambda fid: fid in self.leases),   # the fakes have no thread: a lease stands in
                       mock.patch.object(live, "START_WAIT_S", 3.0),
                       mock.patch.object(live, "LEASE_END_GRACE_S", 0.05)):
            target.start(); self.addCleanup(target.stop)
        self.new_session()

    def _runner(self, fid):
        def run(ctx, text):
            self.ran.append((fid, text))
            if text == START[fid]:
                self.leases[fid] = ctx.broker.lease(fid, "x", fps=1)
            else:
                ls = self.leases.pop(fid, None)
                if ls is not None:
                    ls.close()
            return Result(ok=True, text="ok")
        return run

    def new_session(self):
        """A daemon start: a fresh broker, the router wired to it, boot() run. Returns what boot launched."""
        self.leases.clear()
        self.broker = self.make_broker()
        router._env.update(emit=lambda ev, d: self.out.append((ev, d)), confirm=lambda q: True, broker=self.broker, vision=None)
        return router.boot()

    def restart(self, graceful=True):
        """The daemon stops (SIGTERM/update: the broker shuts down, leases end with reason "shutdown"), then starts again."""
        self.broker.shutdown()
        self.leases.clear()
        self.ran.clear(); self.out.clear()
        return self.new_session()

    def settle(self, n=1):
        for _ in range(150):
            if len(self.ran) >= n:
                return
            threading.Event().wait(0.02)

    def evs(self, name):
        return [d for ev, d in self.out if ev == name]

    def say(self, text):
        self.assertTrue(router.route(text, sync=True))

    # ------------------------------------------------------------------ the five rules
    def test_on_then_restart_is_on(self):
        for fid in FIDS:
            consent.grant(fid)
        self.say("enable gestures"); self.say("start posture coach")
        self.assertEqual(sorted(wanted.ids()), ["gesture-keys", "posture-coach"])
        launched = self.restart()
        self.assertEqual(sorted(launched), ["gesture-keys", "posture-coach"])
        self.settle(2)
        self.assertEqual(sorted(self.ran), [("gesture-keys", "enable gestures"), ("posture-coach", "start posture coach")])
        self.assertEqual(sorted(self.leases), ["gesture-keys", "posture-coach"])   # the camera is on again, indicator via the broker
        self.assertEqual(self.evs("camera_paused"), [])
        self.assertEqual(live.paused_ids(), [])
        self.assertTrue(self.camera_events())   # the usual indicator event

    def test_stopped_then_restart_is_off(self):
        consent.grant("gesture-keys"); consent.grant("presence-pause")
        self.say("enable gestures"); self.say("pause when I leave")
        self.say("gestures off")
        self.say("stop watching")
        self.assertEqual(wanted.ids(), [])
        self.assertEqual(self.restart(), [])
        threading.Event().wait(0.15)
        self.assertEqual(self.ran, [])
        self.assertEqual(self.leases, {})

    def test_only_the_stopped_one_stays_off(self):
        consent.grant("gesture-keys"); consent.grant("posture-coach")
        self.say("enable gestures"); self.say("start posture coach"); self.say("stop posture coach")
        self.assertEqual(self.restart(), ["gesture-keys"])
        self.settle()
        self.assertEqual(self.ran, [("gesture-keys", "enable gestures")])

    def test_kill_then_restart_is_off_even_after_camera_on(self):
        for fid in FIDS:
            consent.grant(fid)
        self.say("enable gestures"); self.say("pause when I leave")
        self.say("camera off")
        self.assertEqual(wanted.ids(), [])
        self.assertEqual(self.restart(), [])
        kill.clear(confirmed=True)   # the user turns the camera back on: features still need their own start
        self.assertEqual(self.restart(), [])
        threading.Event().wait(0.15)
        self.assertEqual(self.ran, [])

    def test_a_feature_that_stopped_itself_is_not_restarted(self):
        consent.grant("posture-coach"); consent.grant("gesture-keys")
        self.say("start posture coach"); self.say("enable gestures")
        self.leases.pop("posture-coach").close()   # the 2 h limit (or a crash): the feature closes its own lease
        threading.Event().wait(0.4)
        self.assertEqual(wanted.ids(), ["gesture-keys"])
        self.assertEqual(self.restart(), ["gesture-keys"])
        self.settle()
        self.assertEqual(self.ran, [("gesture-keys", "enable gestures")])

    def test_a_lease_let_go_while_the_feature_keeps_running_stays_wanted(self):
        consent.grant("presence-pause")
        self.say("pause when I leave")
        self.leases["presence-pause"].close()   # a call starts: presence pause lets go of the camera, its loop keeps running
        threading.Event().wait(0.4)
        self.assertEqual(wanted.ids(), ["presence-pause"])
        self.assertEqual(self.restart(), ["presence-pause"])

    def test_shutdown_does_not_clear_the_set(self):
        consent.grant("gesture-keys")
        self.say("enable gestures")
        self.broker.shutdown()   # leases close with reason "shutdown"
        self.assertEqual(wanted.ids(), ["gesture-keys"])
        import camera  # noqa: PLC0415
        with mock.patch("camera.broker._broker", self.broker):
            camera.shutdown()    # what the daemon calls on exit
        self.assertEqual(wanted.ids(), ["gesture-keys"])
        self.assertEqual(wanted.ids(), ["gesture-keys"])
        self.assertEqual(self.restart(), ["gesture-keys"])

    # ------------------------------------------------------------------ every user start/stop path
    def test_settings_paths_record_intent(self):
        consent.grant("gesture-keys")
        self.assertEqual(live.start("gesture-keys"), "")
        self.assertEqual(wanted.ids(), ["gesture-keys"])
        live.stop("gesture-keys")
        self.assertEqual(wanted.ids(), [])
        self.assertEqual(live.on_grant("gesture-keys"), "")   # the Settings toggle on
        self.assertEqual(wanted.ids(), ["gesture-keys"])
        consent.revoke("gesture-keys"); live.on_revoke("gesture-keys")   # the toggle off
        self.assertEqual(wanted.ids(), [])

    def test_voice_grant_and_resume_record_intent(self):
        self.say("turn on camera for gesture keys")
        for _ in range(100):
            if wanted.ids():
                break
            threading.Event().wait(0.02)
        self.assertEqual(wanted.ids(), ["gesture-keys"])
        live.stop("gesture-keys")
        live.set_paused(["gesture-keys"])
        self.say("resume camera")
        for _ in range(100):
            if wanted.ids():
                break
            threading.Event().wait(0.02)
        self.assertEqual(wanted.ids(), ["gesture-keys"])

    def test_revoke_alone_forgets(self):
        consent.grant("gesture-keys"); wanted.add("gesture-keys")
        consent.revoke("gesture-keys")
        self.assertEqual(wanted.ids(), [])

    def test_a_failed_start_is_not_wanted(self):
        consent.grant("gesture-keys")
        feat.registry["gesture-keys"].run = lambda ctx, t: Result(ok=False, text="MediaPipe is not installed.")
        self.assertIn("MediaPipe", live.start("gesture-keys"))
        self.assertEqual(wanted.ids(), [])

    def test_stale_or_ungranted_records_start_nothing(self):
        wanted.add("gesture-keys")   # not granted any more
        consent.grant("posture-coach")
        self.assertEqual(self.restart(), [])

    def test_wanted_file_is_atomic_and_survives_garbage(self):
        wanted.add("gesture-keys")
        self.assertEqual(oct(_os.stat(wanted.path()).st_mode & 0o777), "0o600")
        self.assertFalse([f for f in _os.listdir(_os.path.dirname(wanted.path())) if f.endswith(".tmp")])
        with open(wanted.path(), "w") as f:
            f.write("{not json")
        self.assertEqual(wanted.ids(), [])


if __name__ == "__main__":
    unittest.main()
