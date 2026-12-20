"""Round 22 (boot rule changed in round 30: what was on comes back on, see tests/test_r30_stayon.py), the orb's toast with one Resume
for a start that failed at boot, Settings shows them Paused with Start, and "switch the camera to Kreo" works as a
fast path. No real camera is ever opened (camera/fakes.py).
Run alone: PYTHONPATH=. python3 -m unittest tests.test_r22_camera"""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.dirname(_os.path.abspath(__file__))) if _p not in _sys.path]  # noqa: E402,E702
import json
import threading
import unittest
from unittest import mock

from camera import camdevice, config, consent, kill, live, router, settings_api, wanted
from camera import features as feat
from camera.features import FeatureSpec, Result
from camera_testkit import CamCase


def _spec(fid, title, loop=None):
    return FeatureSpec(id=fid, title=title, icon="x", default_fps=5, phrases=[], needs_vision=False, cloud_capable=False,
                       run=lambda c, t: Result(ok=True, text="ok"), start_loop=loop)


class BootBringsBackWhatWasOn(CamCase):
    """Round 30 (was: boot opens nothing). A continuous feature the user had on comes back by itself at boot, through
    live.start_reporting; a failed start still leaves the one-click Resume toast. Detailed on/off/kill/self-stop/shutdown
    cases are in tests/test_r30_stayon.py."""
    def setUp(self):
        super().setUp()
        self.out = []
        saved, saved_reg = dict(router._env), dict(feat.registry)
        router._env.update(emit=lambda ev, d: self.out.append((ev, d)), confirm=None, broker=self.make_broker(), vision=None)
        self.addCleanup(router._env.update, saved)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved_reg)))
        self.addCleanup(live.clear_paused)
        feat.registry.clear()
        self.loops, self.starts, self.fail = [], [], False
        feat.register_feature(_spec("gesture-keys", "Gestures", loop=lambda ctx: self.loops.append("gesture-keys")))
        feat.register_feature(_spec("presence-pause", "Presence", loop=lambda ctx: self.loops.append("presence-pause")))
        feat.register_feature(_spec("posture-coach", "Posture coach"))
        p = mock.patch.object(feat, "discover", return_value=[])
        p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(live, "start_reporting", side_effect=self._start_reporting)
        p.start(); self.addCleanup(p.stop)

    def _start_reporting(self, fid, on_fail=None, quiet=False):
        if self.fail and on_fail:
            on_fail(fid)
        self.starts.append(fid)

    def evs(self, name):
        return [d for ev, d in self.out if ev == name]

    def wait_starts(self, n):
        for _ in range(100):
            if len(self.starts) >= n:
                break
            threading.Event().wait(0.02)

    def test_granted_but_never_started_features_stay_off(self):
        for f in ("gesture-keys", "presence-pause", "posture-coach"):
            consent.grant(f)
        self.assertEqual(router.boot(), [])
        threading.Event().wait(0.1)
        self.assertEqual(self.loops, [])
        self.assertEqual(self.starts, [])
        self.assertEqual(self.factory_calls, 0, "no capture opened")
        self.assertEqual(self.camera_events(), [])
        self.assertEqual(self.evs("camera_paused"), [])
        self.assertEqual(live.paused_ids(), [])

    def test_a_feature_that_was_on_starts_again_and_nothing_is_paused_or_toasted(self):
        consent.grant("gesture-keys"); consent.grant("presence-pause"); consent.grant("posture-coach")
        wanted.add("gesture-keys"); wanted.add("posture-coach")
        self.assertEqual(router.boot(), ["gesture-keys", "posture-coach"])
        self.wait_starts(2)
        self.assertEqual(sorted(self.starts), ["gesture-keys", "posture-coach"])
        self.assertEqual(live.paused_ids(), [])
        self.assertEqual(self.evs("camera_paused"), [])

    def test_a_start_that_fails_at_boot_waits_for_one_click_resume(self):
        consent.grant("gesture-keys"); wanted.add("gesture-keys")
        self.fail = True
        router.boot()
        self.wait_starts(1)
        self.assertEqual(live.paused_ids(), ["gesture-keys"])
        ev = self.evs("camera_paused")
        self.assertEqual([f["title"] for f in ev[-1]["features"]], ["Gestures"])

    def test_kill_switch_starts_nothing(self):
        consent.grant("gesture-keys"); wanted.add("gesture-keys")
        kill.trip()   # camera off also forgets the wanted set
        self.assertEqual(router.boot(), [])
        wanted.add("gesture-keys")   # even a stale record never starts anything while the switch is tripped
        self.assertEqual(router.boot(), [])
        self.assertEqual(self.starts, [])
        self.assertEqual(live.paused_ids(), [])

    def test_resume_starts_each_paused_feature_once_and_clears_the_wait(self):
        consent.grant("gesture-keys"); consent.grant("posture-coach")
        live.set_paused(["gesture-keys", "posture-coach"])
        said = router.resume_paused()
        self.assertEqual(said, "Resuming Gestures, Posture coach.")
        self.wait_starts(2)
        self.assertEqual(sorted(self.starts), ["gesture-keys", "posture-coach"])

    def test_resume_by_voice_needs_no_second_confirm(self):
        consent.grant("gesture-keys")
        confirms = []
        router._env["confirm"] = lambda q: confirms.append(q) or True
        for phrase in ("resume camera", "Resume the camera", "resume camera features"):
            live.set_paused(["gesture-keys"])
            self.assertTrue(router.route(phrase, sync=True))
        self.assertEqual(confirms, [])
        self.assertIn("Resuming Gestures.", [d.get("text") for ev, d in self.out if ev == "card"])

    def test_resume_while_the_kill_switch_is_tripped_says_so(self):
        consent.grant("gesture-keys")
        live.set_paused(["gesture-keys"])
        kill.trip()
        self.assertIn("switched off", router.resume_paused())
        self.assertEqual(self.starts, [])

    def test_resume_with_nothing_paused(self):
        self.assertEqual(router.resume_paused(), "No camera features are paused.")

    def test_settings_marks_paused_and_a_start_clears_it(self):
        consent.grant("gesture-keys")
        live.set_paused(["gesture-keys"])
        with mock.patch.object(live, "running", return_value=False):
            row = next(r for r in settings_api.state()["features"] if r["id"] == "gesture-keys")
            self.assertTrue(row["paused"])
            self.assertTrue(row["enabled"])
            self.assertEqual(settings_api.state()["paused"], ["gesture-keys"])
            live.clear_paused("gesture-keys")
            row = next(r for r in settings_api.state()["features"] if r["id"] == "gesture-keys")
            self.assertFalse(row["paused"])

    def test_settings_resume_op_runs_through_the_same_path(self):
        consent.grant("gesture-keys")
        live.set_paused(["gesture-keys"])
        with mock.patch.object(live, "running", return_value=False):
            settings_api.handle({"op": "resume"})
        self.wait_starts(1)
        self.assertEqual(self.starts, ["gesture-keys"])

    def test_the_real_start_consumes_the_pause(self):
        live.set_paused(["presence-pause"])
        self.assertTrue(live.is_paused("presence-pause"))
        live.clear_paused("presence-pause")
        self.assertFalse(live.is_paused("presence-pause"))


class VoiceCameraSwitch(CamCase):
    ENTRIES = [("dshow:0", "Kreo Owl Camera"), ("dshow:1", "Integrated Camera"), ("dshow:2", "OBS Virtual Camera")]

    def setUp(self):
        super().setUp()
        self.out = []
        saved, saved_reg = dict(router._env), dict(feat.registry)
        router._env.update(emit=lambda ev, d: self.out.append((ev, d)), confirm=None, broker=self.make_broker(), vision=None)
        self.addCleanup(router._env.update, saved)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved_reg)))
        feat.registry.clear()
        p = mock.patch.object(camdevice, "entries", side_effect=lambda: list(self.ENTRIES))
        p.start(); self.addCleanup(p.stop)

    def said(self):
        return [d["text"] for ev, d in self.out if ev == "card"]

    def test_switch_by_name_saves_the_device_and_answers_plainly(self):
        self.assertTrue(router.route("switch the camera to Kreo", sync=True))
        self.assertEqual(config.load()["device"], "dshow:0")
        self.assertEqual(self.said(), ["Okay, the camera is now Kreo Owl Camera."])
        self.assertEqual(router._env["broker"]._cfg["device"], "dshow:0")

    def test_heard_as_kilo_still_finds_kreo(self):
        for phrase in ("Switch the camera to Kilo", "use the camera Kilo", "change the camera to the Kilo camera", "switch camera to kreo owl"):
            config.set_option("device", None)
            self.assertTrue(router.route(phrase, sync=True), phrase)
            self.assertEqual(config.load()["device"], "dshow:0", phrase)

    def test_other_names(self):
        self.assertTrue(router.route("change the camera to integrated", sync=True))
        self.assertEqual(config.load()["device"], "dshow:1")
        self.assertTrue(router.route("use the OBS virtual camera as my camera", sync=True))
        self.assertEqual(config.load()["device"], "dshow:2")

    def test_unknown_name_lists_what_exists_and_changes_nothing(self):
        self.assertTrue(router.route("switch the camera to banana", sync=True))
        self.assertIsNone(config.load()["device"])
        self.assertIn("I could not find a camera called banana", self.said()[0])
        self.assertIn("Kreo Owl Camera", self.said()[0])

    def test_a_longer_unrelated_phrase_is_not_taken(self):
        self.assertFalse(router.route("use the camera to read this document aloud", sync=True))
        self.assertFalse(router.route("use the camera to scan this", sync=True))
        self.assertIsNone(config.load()["device"])

    def test_list_cameras(self):
        config.set_option("device", "dshow:1")
        for phrase in ("list cameras", "which cameras do I have", "show me all the cameras"):
            del self.out[:]
            self.assertTrue(router.route(phrase, sync=True), phrase)
            self.assertEqual(self.said(), ["I can see 3 cameras: Kreo Owl Camera, Integrated Camera (in use), OBS Virtual Camera."], phrase)

    def test_no_cameras(self):
        with mock.patch.object(camdevice, "entries", return_value=[]):
            self.assertTrue(router.route("list cameras", sync=True))
            self.assertTrue(router.route("switch the camera to kreo", sync=True))
        self.assertEqual(self.said(), ["I cannot see any cameras on this computer."] * 2)

    def test_no_cameras_does_not_swallow_other_use_the_camera_requests(self):
        with mock.patch.object(camdevice, "entries", return_value=[]):
            self.assertFalse(router.route("use the camera to scan this", sync=True))

    def test_two_close_names_ask_which(self):
        two = [("v4l2:0", "Logitech C920"), ("v4l2:1", "Logitech C922")]
        with mock.patch.object(camdevice, "entries", return_value=two):
            self.assertEqual(camdevice.switch_to("logitech"), "Which one: Logitech C920 or Logitech C922?")

    def test_linux_names(self):
        lin = [("v4l2:0", "Integrated_Webcam_HD: Integrate"), ("v4l2:2", "Kreo Owl Camera")]
        with mock.patch.object(camdevice, "entries", return_value=lin):
            self.assertEqual(camdevice.switch_to("kilo"), "Okay, the camera is now Kreo Owl Camera.")
        self.assertEqual(config.load()["device"], "v4l2:2")

    def test_existing_phrases_are_untouched(self):
        self.assertFalse(router.route("switch to the browser", sync=True))
        self.assertFalse(router.route("what is the weather", sync=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
