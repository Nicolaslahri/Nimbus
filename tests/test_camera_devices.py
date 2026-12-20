import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from camera import devices
from camera.errors import CameraError


def fake_tree(root: Path):
    sysd, dev = root / "sys", root / "dev"
    dev.mkdir()
    for name, label, extra in (("video0", "Integrated Camera: Integrated C", {"index": "0"}),
                               ("video1", "Integrated Camera: Integrated C", {"index": "1"}),       # UVC metadata node
                               ("video2", "Capture card", {"device_caps": "84200001"}),             # capture bit
                               ("video3", "Capture card", {"device_caps": "84200000"}),             # no capture bit
                               ("video4", "Meta only", {"device_caps": "84a00000"}),                # metadata bit
                               ("video10", "Late camera", {"index": "0"})):
        d = sysd / "class" / "video4linux" / name
        d.mkdir(parents=True)
        (d / "name").write_text(label + "\n", encoding="utf-8")
        for k, v in extra.items():
            (d / k).write_text(v + "\n", encoding="utf-8")
    (sysd / "class" / "video4linux" / "notvideo").mkdir()
    return str(sysd / "class" / "video4linux"), str(dev)


class FakeCap:
    log = []

    def __init__(self, target, backend=None):
        self.target, self.backend, self.props, self.released = target, backend, {}, False
        FakeCap.log.append(self)
        self.open = self.backend != 999 and not (isinstance(target, int) and target in FakeCap.bad.get(backend, ()))

    bad = {}

    def isOpened(self):
        return self.open

    def set(self, prop, val):
        self.props[prop] = val
        return True

    def read(self):
        return True, "frame"

    def release(self):
        self.released = True


def fake_cv2(open_msmf=(), open_dshow=()):
    m = types.SimpleNamespace(VideoCapture=FakeCap, CAP_V4L2=200, CAP_MSMF=1400, CAP_DSHOW=700, CAP_PROP_FRAME_WIDTH=3,
                              CAP_PROP_FRAME_HEIGHT=4, CAP_PROP_FPS=5, CAP_PROP_BUFFERSIZE=38)
    FakeCap.log = []
    FakeCap.bad = {1400: {i for i in range(6)} - set(open_msmf), 700: {i for i in range(6)} - set(open_dshow)}
    return m


class Devices(unittest.TestCase):
    def test_importing_opens_nothing(self):
        FakeCap.log = []
        with mock.patch.dict(sys.modules, {"cv2": fake_cv2()}):
            import importlib
            importlib.reload(devices)
        self.assertEqual(FakeCap.log, [])

    def test_no_opencv_means_no_devices_and_a_clear_error(self):
        with mock.patch.dict(sys.modules, {"cv2": None}):
            self.assertEqual(devices.list_devices(), [])
            with self.assertRaisesRegex(CameraError, "opencv not installed"):
                devices.open_device()

    def test_v4l2_enumeration_skips_metadata_nodes_and_sorts_numerically(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(sys.modules, {"cv2": fake_cv2()}), \
                mock.patch.object(sys, "platform", "linux"):
            sysd, dev = fake_tree(Path(t))
            got = devices.list_devices(sysd, dev)
        self.assertEqual([d.id for d in got], ["v4l2:0", "v4l2:2", "v4l2:10"])
        self.assertEqual(got[0].name, "Integrated Camera: Integrated C")
        self.assertEqual(got[0].path, os.path.join(dev, "video0"))
        self.assertTrue(all(d.backend == "v4l2" for d in got))
        self.assertEqual(FakeCap.log, [])  # listing never opens a camera on Linux

    def test_open_on_linux_uses_v4l2_and_sets_the_mode(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(sys.modules, {"cv2": fake_cv2()}), \
                mock.patch.object(sys, "platform", "linux"), mock.patch.object(devices, "SYS_V4L", fake_tree(Path(t))[0]), \
                mock.patch.object(devices, "DEV_DIR", "/dev"):
            cap = devices.open_device("v4l2:2", 800, 600, 10)
            self.assertEqual(FakeCap.log[0].target, "/dev/video2")
            self.assertEqual(FakeCap.log[0].backend, 200)
            self.assertEqual(FakeCap.log[0].props[3], 800)
            self.assertEqual(cap.read(), "frame")
            cap.close()
            cap.close()  # idempotent
            self.assertTrue(FakeCap.log[0].released)
            self.assertIsNone(cap.read())
            with self.assertRaisesRegex(CameraError, "not found"):
                devices.open_device("v4l2:7")

    def test_windows_probes_indexes_0_to_5_with_msmf_then_dshow(self):
        with mock.patch.dict(sys.modules, {"cv2": fake_cv2(open_msmf=(0, 2), open_dshow=(3,))}), mock.patch.object(sys, "platform", "win32"):
            got = devices.list_devices()
        self.assertEqual([(d.id, d.backend) for d in got], [("msmf:0", "msmf"), ("msmf:2", "msmf"), ("dshow:3", "dshow")])
        self.assertTrue(all(c.released for c in FakeCap.log))  # probing closes what it opened

    def test_windows_open_falls_back_to_dshow(self):
        with mock.patch.dict(sys.modules, {"cv2": fake_cv2(open_msmf=(), open_dshow=(1,))}), mock.patch.object(sys, "platform", "win32"):
            cap = devices.open_device("msmf:1")  # a known id is opened without probing every camera
            self.assertEqual([c.backend for c in FakeCap.log], [1400, 700])
            self.assertTrue(FakeCap.log[0].released)
            self.assertEqual(cap.read(), "frame")

    def test_unopenable_device_raises(self):
        with mock.patch.dict(sys.modules, {"cv2": fake_cv2()}), mock.patch.object(sys, "platform", "win32"):
            with self.assertRaisesRegex(CameraError, "could not open"):
                devices.open_device("dshow:4")

    def test_nothing_found(self):
        with mock.patch.dict(sys.modules, {"cv2": fake_cv2()}), mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(devices, "SYS_V4L", "/nonexistent"):
            self.assertEqual(devices.list_devices(), [])
            with self.assertRaisesRegex(CameraError, "no camera"):
                devices.open_device()


if __name__ == "__main__":
    unittest.main()
