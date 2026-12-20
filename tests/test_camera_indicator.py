import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from camera import consent, indicator, kill
from camera.features import FeatureContext
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase


class Indicator(CamCase):
    def test_payload_shape(self):
        p = indicator.build([("a", "reading a page", 2, False), ("b", "gestures", 5, False)])
        self.assertEqual(p, {"active": True, "level": "local", "features": ["a", "b"], "purposes": ["reading a page", "gestures"],
                             "fps": 5, "killed": False})
        self.assertEqual(indicator.build([]), {"active": False, "level": "off", "features": [], "purposes": [], "fps": 0, "killed": False})
        self.assertEqual(indicator.build([("a", "p", 2, True), ("b", "q", 1, False)])["level"], "cloud")
        self.assertTrue(indicator.build([], killed=True)["killed"])

    def test_emitted_on_open_close_and_each_second_while_active(self):
        consent.grant("a")
        b = self.make_broker()
        l1 = b.lease("a", "p")
        l2 = b.lease("a", "q")
        self.assertEqual(len(self.camera_events()), 2)
        b.heartbeat()
        b.heartbeat()
        self.assertEqual(len(self.camera_events()), 4)
        self.assertTrue(all(e["active"] for e in self.camera_events()))
        l1.close()
        self.assertEqual(self.camera_events()[-1]["purposes"], ["q"])
        l2.close()
        self.assertFalse(self.camera_events()[-1]["active"])
        n = len(self.camera_events())
        b.heartbeat()  # nothing active: silence, so the UI hides the dot
        self.assertEqual(len(self.camera_events()), n)

    def test_cloud_level_follows_the_lease_flag(self):
        consent.grant("a")
        consent.grant("b")
        b = self.make_broker()
        la, lb = b.lease("a", "p"), b.lease("b", "p")
        self.assertEqual(b.mark_cloud("a"), 1)
        self.assertEqual(self.camera_events()[-1]["level"], "cloud")
        la.close()
        self.assertEqual(self.camera_events()[-1]["level"], "local")
        lb.close()

    def test_emitted_on_kill_and_consent_change(self):
        consent.grant("a")
        b = self.make_broker()
        b.lease("a", "p")
        n = len(self.camera_events())
        consent.revoke("a")
        self.assertEqual(len(self.camera_events()), n + 1)
        self.assertFalse(self.camera_events()[-1]["active"])
        consent.grant("a")
        b.lease("a", "p")
        kill.trip()
        self.assertTrue(self.camera_events()[-1]["killed"])
        kill.clear(confirmed=True)
        self.assertFalse(self.camera_events()[-1]["killed"])

    def test_events_are_named_camera_and_features_cannot_emit_them(self):
        consent.grant("a")
        b = self.make_broker()
        b.lease("a", "p")
        self.assertEqual({ev for ev, _ in self.events} - {"factory"}, {"camera"})
        self.assertNotIn("emit", FeatureContext.__dataclass_fields__)
        self.assertNotIn("indicator", FeatureContext.__dataclass_fields__)

    def test_default_emit_finds_the_daemon_without_importing_it(self):
        import sys
        import types
        calls = []
        fake = types.SimpleNamespace(emit=lambda ev, d: calls.append((ev, d)))
        from unittest import mock
        with mock.patch.dict(sys.modules, {"nimbusd": fake}):
            indicator.default_emit()("camera", {"x": 1})
        self.assertEqual(calls, [("camera", {"x": 1})])


if __name__ == "__main__":
    unittest.main()
