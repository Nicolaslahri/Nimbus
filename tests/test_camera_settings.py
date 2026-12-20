import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest
from unittest import mock

from camera import consent, kill, settings_api
from camera import features as feat
from camera.features import FeatureSpec, Result
from camera.vision import Endpoint
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase


class Settings(CamCase):
    def setUp(self):
        super().setUp()
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        feat.registry.clear()
        for fid, cloud in (("look", True), ("local-only", False)):
            feat.register_feature(FeatureSpec(id=fid, title=fid.title(), icon="x", default_fps=1, phrases=[], needs_vision=True,
                                              cloud_capable=cloud, run=lambda c, t: Result(), description="d"))
        p = mock.patch.object(feat, "discover", return_value=[])
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(settings_api.vision, "default_endpoints",
                              lambda cloud: Endpoint("gpt-x", "https://api.example.com/v1", cloud=True) if cloud else None)
        p.start()
        self.addCleanup(p.stop)

    def feat_state(self, st, fid):
        return next(f for f in st["features"] if f["id"] == fid)

    def test_state_lists_features_all_off(self):
        st = settings_api.handle({"op": "state"})
        self.assertEqual([f["id"] for f in st["features"]], ["look", "local-only"])
        self.assertFalse(any(f["enabled"] or f["cloud"] for f in st["features"]))
        self.assertEqual(st["cloud_target"], {"model": "gpt-x", "host": "api.example.com"})
        self.assertFalse(st["killed"])

    def test_toggle_on_and_off(self):
        self.assertTrue(self.feat_state(settings_api.handle({"op": "grant", "feature": "look"}), "look")["enabled"])
        self.assertTrue(consent.is_granted("look"))
        self.assertFalse(self.feat_state(settings_api.handle({"op": "revoke", "feature": "look"}), "look")["enabled"])
        self.assertIn("Unknown", settings_api.handle({"op": "grant", "feature": "nope"})["error"])
        self.assertFalse(consent.is_granted("nope"))

    def test_cloud_needs_the_notice_and_a_cloud_capable_feature(self):
        settings_api.handle({"op": "grant", "feature": "look"})
        self.assertIn("notice", settings_api.handle({"op": "cloud", "feature": "look", "on": True})["error"])
        self.assertFalse(consent.cloud_allowed("look"))
        st = settings_api.handle({"op": "cloud", "feature": "look", "on": True, "ack": True})
        self.assertEqual(st["error"], "")
        self.assertTrue(consent.cloud_allowed("look"))
        settings_api.handle({"op": "cloud", "feature": "look", "on": False})
        self.assertFalse(consent.cloud_allowed("look"))
        settings_api.handle({"op": "grant", "feature": "local-only"})
        self.assertIn("cannot", settings_api.handle({"op": "cloud", "feature": "local-only", "on": True, "ack": True})["error"])

    def test_kill_and_clear(self):
        self.assertTrue(settings_api.handle({"op": "kill"})["killed"])
        self.assertTrue(settings_api.handle({"op": "clear"})["killed"])  # no confirmation: stays off
        self.assertFalse(settings_api.handle({"op": "clear", "confirmed": True})["killed"])

    def test_forget_my_face_is_honest_about_there_being_nothing(self):
        self.assertIn("No face is stored", settings_api.handle({"op": "forget_face"})["error"])


class DaemonWiring(CamCase):
    """The daemon's start() hands camera phrases to the camera layer before it does anything else."""

    def test_camera_off_never_reaches_the_task_machinery(self):
        import nimbusd
        if nimbusd.camera_router is None:
            self.fail("camera did not import into nimbusd")
        sent = []
        fake = mock.MagicMock()
        fake.loop_control.return_value = False   # loop_control (another feature) would otherwise be a truthy MagicMock and swallow the phrase
        fake.shortcut.side_effect = lambda o: o
        fake.phone = None                        # no phone gateway in this test (a MagicMock one would claim every phrase as its kill phrase)
        with mock.patch.object(nimbusd, "emit", lambda ev, d: sent.append((ev, d))), \
                mock.patch.object(nimbusd.camera_router, "_env", {"emit": lambda ev, d: sent.append((ev, d)), "confirm": None,
                                                                   "broker": None, "vision": None}):
            nimbusd.Daemon.start(fake, {"cmd": "run", "text": "Turn the camera off"})
        self.assertTrue(kill.is_tripped())
        fake.end_run.assert_called_once()   # the run now ends through Daemon.end_run (feedback layer), not a bare 'exit' event
        self.assertEqual(fake.end_run.call_args.args[1], "done")
        fake.jobs.approve_only.assert_not_called()
        self.assertFalse(hasattr(fake.task, "go") and fake.task.go.called)


if __name__ == "__main__":
    unittest.main()
