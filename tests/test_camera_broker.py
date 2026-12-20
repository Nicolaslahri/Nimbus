import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import builtins
import importlib
import logging
import os
import pickle
import sys
import time
import types
import unittest
from unittest import mock

from camera import consent, devices
from camera.broker import CameraBroker, Frame, GRACE_S
from camera.errors import CameraError
from camera.fakes import FakeCapture, synthetic_frame
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase


class Broker(CamCase):
    def grant(self, *ids):
        for i in ids or ("f",):
            consent.grant(i)

    # --- 1. nothing opens by itself
    def test_import_and_boot_open_no_device(self):
        spy = mock.Mock(side_effect=AssertionError("a camera was opened"))
        with mock.patch.object(devices, "open_device", spy), mock.patch.object(devices, "list_devices", return_value=[]):
            for name in ("camera", "camera.broker", "camera.devices", "camera.consent", "camera.kill", "camera.indicator",
                         "camera.vision", "camera.router", "camera.features", "camera.fakes", "camera.enroll"):
                importlib.import_module(name)
            import camera
            from camera import router
            camera.get_broker()
            camera.configure(emit=lambda ev, d: None)
            self.assertEqual(router.boot(), [])  # empty consent: nothing starts
            camera.shutdown()
        spy.assert_not_called()
        self.assertEqual(self.factory_calls, 0)

    # --- 2. no consent, no kill
    def test_lease_without_consent_raises_and_emits_nothing(self):
        b = self.make_broker()
        with self.assertRaisesRegex(CameraError, "no consent"):
            b.lease("f", "test")
        self.assertEqual(self.events, [])
        self.assertEqual(self.factory_calls, 0)

    def test_lease_while_killed_raises_and_emits_nothing(self):
        from camera import kill
        self.grant()
        b = self.make_broker()
        kill.trip()
        self.events.clear()
        with self.assertRaisesRegex(CameraError, "killed"):
            b.lease("f", "test")
        self.assertEqual([e for e in self.events if e[0] != "camera"], [])
        self.assertEqual(self.factory_calls, 0)

    # --- 3. indicator first, off within 1.5 s
    def test_indicator_is_emitted_before_the_device_opens_and_before_any_frame(self):
        self.grant()
        b = self.make_broker()
        lease = b.lease("f", "look")
        names = [e[0] for e in self.events]
        self.assertEqual(names[:2], ["camera", "factory"])
        first = self.camera_events()[0]
        self.assertTrue(first["active"])
        self.assertEqual(first["level"], "local")
        self.assertEqual(first["features"], ["f"])
        self.assertIsNone(lease.frame())  # nothing delivered yet
        self.pump(b, 0.5)
        self.assertIsNotNone(lease.frame())

    def test_active_false_within_a_second_and_a_half_of_the_last_lease(self):
        self.grant()
        b = self.make_broker()
        lease = b.lease("f", "look")
        t0 = self.clock()
        lease.close()
        last = self.camera_events()[-1]
        self.assertFalse(last["active"])
        self.assertEqual(last["level"], "off")
        self.assertLessEqual(self.clock() - t0, 1.5)
        self.assertFalse(self.caps[0].closed)  # still held: the grace window
        self.pump(b, GRACE_S + 0.05)
        self.assertTrue(self.caps[0].closed)
        self.assertFalse(b.stats()["device_open"])

    # --- 7. reference counting and rates
    def test_three_leases_share_one_device_and_each_gets_its_own_rate(self):
        self.grant()
        b = self.make_broker()
        l1, l2, l5 = (b.lease("f", "p", fps=n) for n in (1, 2, 5))
        self.assertEqual(self.factory_calls, 1)
        self.pump(b, 10)
        reads = self.caps[0].reads
        self.assertTrue(48 <= reads <= 52, reads)           # the capture runs at 5 fps
        for lease, want in ((l1, 10), (l2, 20), (l5, 50)):  # each lease sees about its own rate
            self.assertTrue(want - 2 <= lease.received <= want + 2, (lease, lease.received))
        l5.close()
        reads_before = self.caps[0].reads
        self.pump(b, 10)
        self.assertTrue(18 <= self.caps[0].reads - reads_before <= 22)  # slows to the fastest live lease (2 fps)
        l1.close()
        l2.close()
        self.assertFalse(self.caps[0].closed)
        self.pump(b, 0.9)
        self.assertFalse(self.caps[0].closed)
        self.pump(b, 0.2)
        self.assertTrue(self.caps[0].closed)               # 1.0 s after the last lease
        self.assertEqual(self.factory_calls, 1)

    def test_capture_never_exceeds_15_fps(self):
        self.grant()
        b = self.make_broker()
        b.lease("f", "p", fps=60)
        self.pump(b, 4)
        self.assertLessEqual(self.caps[0].reads, 4 * 15 + 2)

    def test_a_new_lease_inside_the_grace_window_reuses_the_device(self):
        self.grant()
        b = self.make_broker()
        b.lease("f", "p").close()
        self.pump(b, 0.5)
        b.lease("f", "p")
        self.assertEqual(self.factory_calls, 1)
        self.pump(b, 2)
        self.assertFalse(self.caps[0].closed)

    # --- ttl and bursts
    def test_frames_expire_by_age(self):
        self.grant()
        b = self.make_broker()
        lease = b.lease("f", "p", fps=5, ttl_s=1.0)
        self.pump(b, 0.5)
        self.assertIsNotNone(lease.frame())
        self.clock.advance(1.5)  # no capture step: the frame just ages
        self.assertIsNone(lease.frame())

    def test_burst_returns_the_last_n_fresh_frames(self):
        self.grant()
        b = self.make_broker()
        lease = b.lease("f", "p", fps=10, want="burst")
        self.pump(b, 1)
        got = lease.frames(3, timeout_s=0)
        self.assertEqual(len(got), 3)
        self.assertEqual([f.seq for f in got], sorted(f.seq for f in got))
        self.assertLessEqual(len(lease.frames(99, timeout_s=0)), 4)  # the ring is 4 deep

    def test_bad_want_is_refused(self):
        self.grant()
        with self.assertRaises(CameraError):
            self.make_broker().lease("f", "p", want="stream")

    # --- 4. frames are never written, logged or pickled
    def test_a_full_lease_cycle_writes_nothing_and_logs_no_pixels(self):
        self.grant()
        b = self.make_broker()
        fake_cv2 = types.SimpleNamespace(imwrite=mock.Mock(side_effect=AssertionError("imwrite")))
        records = []
        handler = logging.Handler()
        handler.emit = records.append
        root = logging.getLogger()
        old = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(handler)
        self.addCleanup(root.removeHandler, handler)
        self.addCleanup(root.setLevel, old)
        boom = mock.Mock(side_effect=AssertionError("a frame was written"))
        from PIL import Image
        with mock.patch.object(builtins, "open", boom), mock.patch.object(os, "write", boom), \
                mock.patch.object(Image.Image, "save", boom), mock.patch.dict(sys.modules, {"cv2": fake_cv2}):
            lease = b.lease("f", "p", fps=10)
            self.pump(b, 1)
            f = lease.frame()
            self.assertIsNotNone(f)
            text = repr(f) + str(f) + repr(lease) + repr(b.stats()) + repr(b.active_leases())
            lease.close()
            self.pump(b, 1.2)
        boom.assert_not_called()
        fake_cv2.imwrite.assert_not_called()
        self.assertNotIn("array", text)
        self.assertNotIn("uint8", text)
        self.assertIn("redacted", repr(f))
        self.assertTrue(all("array" not in r.getMessage() for r in records))

    def test_frames_cannot_be_pickled_or_edited(self):
        self.grant()
        b = self.make_broker()
        lease = b.lease("f", "p", fps=10)
        self.pump(b, 0.5)
        f = lease.frame()
        with self.assertRaises(TypeError):
            pickle.dumps(f)
        with self.assertRaises(ValueError):
            f.data[0, 0, 0] = 1  # shared between leases: read-only

    def test_frame_repr_is_redacted(self):
        f = Frame(1.0, 4, 3, synthetic_frame("blank", 4, 3), 7)
        self.assertEqual(repr(f), "Frame(seq=7, 4x3, pixels redacted)")

    # --- 8. fail closed
    def test_no_emit_means_no_camera(self):
        self.grant()
        b = self.make_broker(emit=None)
        with self.assertRaises(CameraError):
            b.lease("f", "p")
        self.assertEqual(self.factory_calls, 0)

    def test_an_emit_that_raises_means_no_camera(self):
        self.grant()
        b = self.make_broker(emit=lambda ev, d: 1 / 0)
        with self.assertRaisesRegex(CameraError, "indicator"):
            b.lease("f", "p")
        self.assertEqual(self.factory_calls, 0)
        self.assertEqual(b.active_leases(), [])

    def test_heartbeats_that_keep_failing_drop_every_lease(self):
        self.grant()
        ok = [True]

        def emit(ev, d):
            if not ok[0]:
                raise OSError("daemon gone")
        b = self.make_broker(emit=emit)
        lease = b.lease("f", "p")
        ok[0] = False
        for _ in range(3):
            b.heartbeat()
        self.assertEqual(b.active_leases(), [])
        with self.assertRaisesRegex(CameraError, "indicator failed"):
            lease.frame()
        self.assertTrue(self.caps[0].closed)

    def test_device_that_cannot_open_leaves_no_lease(self):
        self.grant()

        def bad(w, h, fps):
            raise CameraError("could not open the camera")
        b = self.make_broker(factory=bad)
        with self.assertRaises(CameraError):
            b.lease("f", "p")
        self.assertEqual(b.active_leases(), [])
        self.assertFalse(self.camera_events()[-1]["active"])

    def test_a_camera_that_stops_giving_frames_is_dropped(self):
        self.grant()
        b = self.make_broker(factory=lambda w, h, fps: FakeCapture(frames=[]))
        lease = b.lease("f", "p", fps=15)
        self.pump(b, 4)
        with self.assertRaisesRegex(CameraError, "camera lost"):
            lease.frame()
        self.assertFalse(b.is_active())

    # --- consent changes while a lease is live
    def test_revoking_consent_ends_the_lease(self):
        self.grant("f", "g")
        b = self.make_broker()
        lf, lg = b.lease("f", "p"), b.lease("g", "p")
        consent.revoke("f")
        with self.assertRaisesRegex(CameraError, "no consent"):
            lf.frame()
        self.assertIsNone(lg.frame())  # still fine, just no frame yet
        self.assertEqual([l["feature_id"] for l in b.active_leases()], ["g"])
        self.assertEqual(self.camera_events()[-1]["features"], ["g"])

    def test_shutdown_closes_everything(self):
        self.grant()
        b = self.make_broker()
        lease = b.lease("f", "p")
        b.shutdown()
        self.assertTrue(self.caps[0].closed)
        self.assertFalse(self.camera_events()[-1]["active"])
        with self.assertRaises(CameraError):
            lease.frame()
        with self.assertRaises(CameraError):
            b.lease("f", "p")

    # --- the real thread, with the real clock (kept short)
    def test_threaded_capture_delivers_and_releases_the_device(self):
        self.grant()
        b = CameraBroker(capture_factory=self.factory, emit=lambda ev, d: self.events.append((ev, d)), threaded=True)
        self.addCleanup(b.shutdown)
        with b.lease("f", "p", fps=15) as lease:
            self.assertIsNotNone(lease.frame(timeout_s=2))
            self.assertEqual(len(lease.frames(3, timeout_s=2)), 3)
        end = time.monotonic() + 3
        while b.stats()["device_open"] and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(b.stats()["device_open"])
        self.assertTrue(self.caps[0].closed)
        self.assertEqual(self.factory_calls, 1)


if __name__ == "__main__":
    unittest.main()
