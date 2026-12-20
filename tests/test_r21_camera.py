import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),) if _p not in _sys.path]  # noqa: E402,E702
import sys
import threading
import time
import types
import unittest
from unittest import mock

from camera import config, devices, live
from camera.broker import CameraBroker
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E402
from camera_testkit import CamCase
from test_camera_r20 import WinCap, win_cv2

NAMES = ["Kreo Owl Camera", "Integrated Camera", "OBS Virtual Camera"]


class WinCapSetHangs(WinCap):
    """cap.set() never comes back (the laptop's msmf0)."""
    def set(self, *_):
        threading.Event().wait(30)


class VirtualCameras(unittest.TestCase):
    def test_names(self):
        for n in ("OBS Virtual Camera", "OBS-Camera", "Snap Camera", "ManyCam Virtual Webcam", "XSplit VCam", "NVIDIA Broadcast",
                  "Camo", "iVCam", "DroidCam Virtual", "Some virtual thing"):
            self.assertTrue(devices.is_virtual_name(n), n)
        for n in ("Kreo Owl Camera", "Integrated Camera", "HD Webcam C920", "Logitech BRIO", "", None):
            self.assertFalse(devices.is_virtual_name(n), n)


class AutoPick(CamCase):
    def go(self, behaviour, device_id=None, names=NAMES, cap_cls=WinCap):
        cv2 = win_cv2(behaviour)
        cv2.VideoCapture = cap_cls
        with mock.patch.dict(sys.modules, {"cv2": cv2}), mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(devices, "FRAME_TIMEOUT_S", 0.25), mock.patch.object(devices, "windows_camera_names", return_value=names):
            return devices.open_device(device_id)

    def test_remembered_virtual_camera_is_dropped_and_never_probed(self):
        config.set_option("device_auto", "dshow:2")    # what round 20 wrote
        cap = self.go({("dshow", 2): "frame", ("msmf", 0): "frame", ("msmf", 2): "frame"})
        self.assertIsNotNone(cap.read())
        self.assertNotIn(2, [c.idx for c in WinCap.log])                # index 2 is OBS Virtual Camera: untouched
        self.assertEqual(config.load()["device_auto"], "msmf:0")        # and the working one is remembered instead

    def test_media_foundation_is_tried_before_directshow(self):
        self.go({("msmf", 1): "frame", ("dshow", 0): "frame"})
        self.assertEqual([(c.backend, c.idx) for c in WinCap.log][:2], [("msmf", 0), ("msmf", 1)])
        self.assertEqual(config.load()["device_auto"], "msmf:1")

    def test_only_a_virtual_camera_works_means_no_picture(self):
        with mock.patch.object(devices, "SEARCH_BUDGET_S", 1.0):
            with self.assertRaisesRegex(devices.CameraError, "no camera returned a picture"):
                self.go({("msmf", 2): "frame", ("dshow", 2): "frame"})

    def test_an_explicit_choice_may_use_a_virtual_camera(self):
        cap = self.go({("dshow", 2): "frame"}, device_id="dshow:2")
        self.assertIsNotNone(cap.read())

    def test_property_setting_never_hangs_the_pick(self):
        t0 = time.monotonic()
        with mock.patch.object(devices, "PROPS_TIMEOUT_S", 0.3):
            cap = self.go({("dshow", 0): "frame"}, cap_cls=WinCapSetHangs)
        self.assertLess(time.monotonic() - t0, 5.0)
        self.assertIsNotNone(cap.read())

    def test_media_foundation_properties_are_not_set_at_all(self):
        calls = []

        class Spy(WinCap):
            def set(self, *a):
                calls.append((self.backend, a))
                return True
        self.go({("msmf", 0): "frame"}, cap_cls=Spy)
        self.assertEqual(calls, [])

    def test_a_hung_media_foundation_probe_does_not_block_the_rest(self):
        t0 = time.monotonic()
        cap = self.go({("msmf", 0): "hang", ("msmf", 1): "frame", ("dshow", 0): "frame"})
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertIsNotNone(cap.read())
        self.assertEqual(config.load()["device_auto"], "dshow:0")   # msmf was suspect after the hang, so directshow went first
        self.assertTrue(WinCap.log[0].released.wait(3))

    def test_broker_does_not_list_every_camera_on_windows(self):
        b = CameraBroker(threaded=False)
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(sys.modules, {"cv2": types.SimpleNamespace()}), \
                mock.patch.object(devices, "list_devices", side_effect=AssertionError("probed every index")):
            self.assertTrue(b._device_available())


class RealState(CamCase):
    def test_a_lease_without_a_feature_thread_is_not_running(self):
        broker = mock.Mock()
        broker.active_leases = lambda block_s=None: [{"feature_id": "gesture-keys"}]
        with mock.patch.object(live, "_broker", return_value=broker):
            self.assertFalse(live.running("gesture-keys"))
            stop = threading.Event()
            t = threading.Thread(target=stop.wait, name="camera-gestures", daemon=True)
            t.start()
            self.addCleanup(stop.set)
            self.assertTrue(live.running("gesture-keys"))
            stop.set(); t.join(1)
            self.assertFalse(live.running("gesture-keys"))

    def test_stop_always_sends_stop_and_closes_leftover_leases(self):
        from camera import features as feat
        feat.discover()
        broker = mock.Mock()
        with mock.patch.object(live, "_broker", return_value=broker), \
                mock.patch.object(live, "_run_phrase", return_value=(True, "Gestures were not on.")) as run:
            self.assertEqual(live.stop("gesture-keys"), "")
        run.assert_called_once_with("gesture-keys", "gestures off")
        broker.close_feature.assert_called_once_with("gesture-keys")

    def test_busy_broker_does_not_freeze_the_page(self):
        b = CameraBroker(threaded=False)
        held, go = threading.Event(), threading.Event()

        def hold():
            with b._lock:
                held.set(); go.wait(5)
        threading.Thread(target=hold, daemon=True).start()
        held.wait(2)
        self.addCleanup(go.set)
        t0 = time.monotonic()
        self.assertEqual(b.active_leases(block_s=0.2), [])
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_camera_page_refreshes_on_a_timer(self):
        root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        with open(_os.path.join(root, "shell/ui/CameraPage.qml"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn('onTriggered: root.camera({ op: "state" })', text)
        self.assertIn("running: root.visible", text)


if __name__ == "__main__":
    unittest.main()
