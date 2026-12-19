"""Camera discovery and opening. Nothing here runs at import time and nothing opens a device until open_device().

Linux: V4L2 through OpenCV. Windows: Media Foundation, falling back to DirectShow.
TODO (optional, not required): a PipeWire path (`gst-launch-1.0 pipewiresrc`) so the desktop portal can mediate access.
OpenCV is imported lazily; without it list_devices() is [] and open_device() raises CameraError("opencv not installed").
"""
import os
import re
import sys
from dataclasses import dataclass

from .errors import CameraError

SYS_V4L = "/sys/class/video4linux"
DEV_DIR = "/dev"
V4L2_CAP_VIDEO_CAPTURE = 0x1
V4L2_CAP_VIDEO_CAPTURE_MPLANE = 0x1000
V4L2_CAP_META_CAPTURE = 0x00800000


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    backend: str   # "v4l2" | "msmf" | "dshow"
    path: str      # /dev/videoN, or the index as text on Windows


def _cv2():
    try:
        import cv2  # noqa: PLC0415
        return cv2
    except ImportError:
        return None


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def _is_capture_node(node_dir: str) -> bool:
    """A UVC camera registers two nodes: the picture (index 0) and a metadata node (index 1) that cannot be read as
    video. Use the capability bits when the kernel exposes them, else the node index."""
    caps = _read(os.path.join(node_dir, "device_caps"))
    if caps is not None:
        try:
            bits = int(caps, 16)
        except ValueError:
            bits = None
        if bits is not None:
            return not bits & V4L2_CAP_META_CAPTURE and bool(bits & (V4L2_CAP_VIDEO_CAPTURE | V4L2_CAP_VIDEO_CAPTURE_MPLANE))
    idx = _read(os.path.join(node_dir, "index"))
    return idx in (None, "0")


def _linux_devices(sys_root: str, dev_root: str) -> list[Device]:
    try:
        names = os.listdir(sys_root)
    except OSError:
        return []
    out = []
    for n in sorted((n for n in names if re.fullmatch(r"video\d+", n)), key=lambda s: int(s[5:])):
        d = os.path.join(sys_root, n)
        if not _is_capture_node(d):
            continue
        out.append(Device(f"v4l2:{n[5:]}", _read(os.path.join(d, "name")) or n, "v4l2", os.path.join(dev_root, n)))
    return out


def _windows_devices(cv2) -> list[Device]:
    """Windows has no cheap listing through OpenCV: probe indexes 0-5 (this briefly opens each camera)."""
    out = []
    for i in range(6):
        for backend, flag in (("msmf", "CAP_MSMF"), ("dshow", "CAP_DSHOW")):
            cap = cv2.VideoCapture(i, getattr(cv2, flag))
            ok = bool(cap.isOpened())
            cap.release()
            if ok:
                out.append(Device(f"{backend}:{i}", f"Camera {i}", backend, str(i)))
                break
    return out


def list_devices(sys_root: str | None = None, dev_root: str | None = None) -> list[Device]:
    if _cv2() is None:
        return []
    if sys.platform == "win32":
        return _windows_devices(_cv2())
    return _linux_devices(sys_root or SYS_V4L, dev_root or DEV_DIR)


class Capture:
    """read() -> BGR ndarray or None; close(). Wraps a cv2.VideoCapture."""

    def __init__(self, cap) -> None:
        self._cap = cap

    def read(self):
        if self._cap is None:
            return None
        ok, frame = self._cap.read()
        return frame if ok else None

    def close(self) -> None:
        cap, self._cap = self._cap, None
        if cap is not None:
            cap.release()


def open_device(device_id: str | None = None, w: int = 640, h: int = 480, fps: int = 15) -> Capture:
    cv2 = _cv2()
    if cv2 is None:
        raise CameraError("opencv not installed")
    m = re.fullmatch(r"(msmf|dshow):(\d+)", device_id or "") if sys.platform == "win32" else None
    if m:  # a known Windows id: do not probe (and so briefly open) every camera first
        dev = Device(device_id, f"Camera {m.group(2)}", m.group(1), m.group(2))
    else:
        devs = list_devices()
        dev = next((d for d in devs if d.id == device_id), None) if device_id else (devs[0] if devs else None)
    if dev is None:
        raise CameraError("no camera found" if not device_id else f"camera {device_id} not found")
    if dev.backend == "v4l2":
        cap = cv2.VideoCapture(dev.path, cv2.CAP_V4L2)
    else:
        cap = cv2.VideoCapture(int(dev.path), cv2.CAP_MSMF if dev.backend == "msmf" else cv2.CAP_DSHOW)
        if not cap.isOpened() and dev.backend == "msmf":
            cap.release()
            cap = cv2.VideoCapture(int(dev.path), cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap.release()
        raise CameraError("could not open the camera")
    for prop, val in (("CAP_PROP_FRAME_WIDTH", w), ("CAP_PROP_FRAME_HEIGHT", h), ("CAP_PROP_FPS", fps),
                      ("CAP_PROP_BUFFERSIZE", 1)):
        try:
            cap.set(getattr(cv2, prop), val)
        except AttributeError:
            pass
    return Capture(cap)
