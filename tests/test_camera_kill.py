import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from camera import consent, kill
from camera.errors import CameraError
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase


class Kill(CamCase):
    def test_kill_phrases_match_in_any_case_and_nothing_else(self):
        for p in ("camera off", "Camera Off.", "turn the camera off", "TURN THE CAMERA OFF", "stop camera", "kill camera",
                  "disable camera", "hey nimbus, camera off", "please turn off the camera", "switch my camera off"):
            with self.subTest(p=p):
                self.assertTrue(kill.is_kill_phrase(p))
        for p in ("camera on", "what is a camera", "take a photo with the camera off the table", "camera", "", "turn on camera for look"):
            with self.subTest(p=p):
                self.assertFalse(kill.is_kill_phrase(p))

    def test_trip_revokes_leases_closes_device_and_says_off(self):
        consent.grant("f")
        b = self.make_broker()
        lease = b.lease("f", "p", fps=10)
        self.pump(b, 0.3)
        kill.trip()
        self.assertTrue(kill.is_tripped())
        with self.assertRaisesRegex(CameraError, "killed"):
            lease.frame()
        with self.assertRaisesRegex(CameraError, "killed"):
            lease.frames(2, timeout_s=0)
        self.assertTrue(self.caps[0].closed)
        self.assertEqual(b.active_leases(), [])
        last = self.camera_events()[-1]
        self.assertEqual((last["active"], last["level"], last["killed"]), (False, "off", True))
        self.assertFalse(b.step())  # nothing left for the capture loop

    def test_no_new_lease_until_cleared(self):
        consent.grant("f")
        b = self.make_broker()
        kill.trip()
        for _ in range(2):
            with self.assertRaisesRegex(CameraError, "killed"):
                b.lease("f", "p")
        self.assertEqual(self.factory_calls, 0)

    def test_clear_needs_explicit_confirmation(self):
        kill.trip()
        for bad in (False, None, "yes", 1):
            with self.subTest(bad=bad), self.assertRaises(CameraError):
                kill.clear(bad)
        self.assertTrue(kill.is_tripped())
        kill.clear(confirmed=True)
        self.assertFalse(kill.is_tripped())

    def test_clear_does_not_grant_anything_and_trip_survives_a_restart(self):
        consent.grant("f")
        kill.trip()
        consent._reset_cache()
        self.assertTrue(kill.is_tripped())
        kill.clear(confirmed=True)
        b = self.make_broker()
        lease = b.lease("f", "p")  # consent was kept: the user's toggles are theirs
        lease.close()
        consent.forget_all()
        with self.assertRaisesRegex(CameraError, "no consent"):
            b.lease("f", "p")

    def test_after_clear_the_old_lease_stays_dead(self):
        consent.grant("f")
        b = self.make_broker()
        old = b.lease("f", "p")
        kill.trip()
        kill.clear(confirmed=True)
        with self.assertRaisesRegex(CameraError, "killed"):
            old.frame()
        self.assertFalse(self.camera_events()[-1]["killed"])

    def test_features_are_told_and_a_broken_listener_cannot_block(self):
        heard = []
        kill.add_listener(lambda t: 1 / 0)
        kill.add_listener(heard.append)
        consent.grant("f")
        b = self.make_broker()
        b.lease("f", "p")
        kill.trip()
        kill.clear(confirmed=True)
        self.assertEqual(heard, [True, False])
        self.assertEqual(b.active_leases(), [])

    def test_hotkey_hook_registers_trip(self):
        got = {}
        kill.bind_hotkey(lambda name, cb: got.update({name: cb}))
        self.assertIs(got["camera-off"], kill.trip)
        kill.bind_hotkey(None)


if __name__ == "__main__":
    unittest.main()
