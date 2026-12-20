"""Camera discovery and opening. Nothing here runs at import time and nothing opens a device until open_device().

Linux: V4L2 through OpenCV. Windows: Media Foundation, falling back to DirectShow.
TODO (optional, not required): a PipeWire path (`gst-launch-1.0 pipewiresrc`) so the desktop portal can mediate access.
OpenCV is imported lazily; without it list_devices() is [] and open_device() raises CameraError("opencv not installed").
"""
import os
import re
import sys
import threading
import time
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


# ---------------------------------------------------------------- Windows: choose a camera that really gives pictures
# On some Windows machines index 0 opens (isOpened() is True) but never returns a frame, for both MSMF and DirectShow,
# while index 1 works. With no device chosen we therefore try the candidates in order and keep the first that returns a
# real frame within FRAME_TIMEOUT_S. The remembered one (camera.json "device_auto") goes first. Every attempt runs on its
# own short-lived thread, so a driver that hangs costs one timeout and never blocks the caller (nor the UI).
FRAME_TIMEOUT_S = 1.5
SEARCH_BUDGET_S = 10.0
OPEN_TIMEOUT_S = 6.0
PROPS_TIMEOUT_S = 1.5
WIN_INDEXES = 6
_PROPS = (("CAP_PROP_FRAME_WIDTH", 0), ("CAP_PROP_FRAME_HEIGHT", 1), ("CAP_PROP_FPS", 2), ("CAP_PROP_BUFFERSIZE", 3))


# ---------------------------------------------------------------- Windows: names, and which cameras are virtual
# A virtual camera (OBS Virtual Camera and friends) opens fine and may even hang or stay black when nothing feeds it.
# Auto-pick must never choose one; only the user may, by naming it (device_id given, or camera.json "device").
_VIRTUAL_RE = re.compile(r"virtual|obs[\s_-]*(?:virtual[\s_-]*)?cam|snap\s*camera|manycam|xsplit|nvidia\s*broadcast|\bcamo\b|ivcam|"
                         r"droidcam|epoccam|splitcam|youcam|vcam|webcamoid|streamlabs", re.I)
_NAMES_TTL_S = 60.0
_names_cache: tuple = (0.0, None)


def is_virtual_name(name) -> bool:
    return bool(name) and bool(_VIRTUAL_RE.search(str(name)))


def _names_pygrabber() -> list | None:
    try:
        from pygrabber.dshow_graph import FilterGraph  # noqa: PLC0415
        return [str(n) for n in FilterGraph().get_input_devices()]
    except Exception:  # noqa: BLE001  (not installed, or COM not ready)
        return None


def _bounded(fn, timeout_s: float, default=None):
    """fn() on a daemon thread; its result, or `default` if it has not finished in timeout_s (the thread is abandoned)."""
    box: list = []

    def run():
        try:
            box.append(fn())
        except Exception:  # noqa: BLE001
            pass

    t = threading.Thread(target=run, name="camera-bounded", daemon=True)
    t.start()
    t.join(timeout_s)
    return box[0] if box else default


def windows_camera_names() -> list | None:
    """Camera names in DirectShow index order (pygrabber), or None when they cannot be read. Cached for a minute and
    bounded in time: a COM call that hangs must not hold up the camera."""
    global _names_cache
    at, val = _names_cache
    if time.monotonic() - at < _NAMES_TTL_S and at:
        return val
    val = _bounded(_names_pygrabber, 3.0)
    _names_cache = (time.monotonic(), val)
    return val


def _virtual_index_set(names) -> set:
    """Indexes to skip when auto-picking: the ones whose name says virtual. Unknown names (no pygrabber) skip nothing;
    the per-probe timeouts then keep a bad camera from blocking the rest."""
    return {i for i, n in enumerate(names or []) if is_virtual_name(n)}


def _is_frame(ok, frame) -> bool:
    if not ok or frame is None:
        return False
    size = getattr(frame, "size", 1)
    return bool(size)


def _apply_props(cv2, cap, w, h, fps, backend: str = "dshow") -> None:
    """Ask for the size / rate / one-frame buffer. Never part of a probe: on some drivers cap.set() blocks for good
    (py-spy 2026-12: camera-probe-msmf0 stuck here). Media Foundation is left at its defaults (the broker paces reads
    anyway); for the others it runs on its own thread and is abandoned after PROPS_TIMEOUT_S."""
    if backend == "msmf":
        return

    def apply():
        for (prop, _), val in zip(_PROPS, (w, h, fps, 1)):
            try:
                cap.set(getattr(cv2, prop), val)
            except AttributeError:
                pass

    _bounded(apply, PROPS_TIMEOUT_S)


def _win_cap(cv2, backend: str, idx: int):
    return cv2.VideoCapture(idx, cv2.CAP_MSMF if backend == "msmf" else cv2.CAP_DSHOW)


def _try_candidate(cv2, backend: str, idx: int, w: int, h: int, fps: int, timeout_s: float):
    """(capture, hung): an opened capture that has returned a real frame or None, and whether the probe was still stuck
    (open or read never came back) when the deadline passed. Opening and the first read share one deadline; no
    property is set here (that is where a driver hung)."""
    box: dict = {}
    done = threading.Event()
    lock = threading.Lock()

    def work():
        cap = None
        try:
            cap = _win_cap(cv2, backend, idx)
            if not cap.isOpened():
                return
            end = time.monotonic() + timeout_s
            while time.monotonic() < end:
                ok, frame = cap.read()
                if _is_frame(ok, frame):
                    box["cap"] = cap
                    return
                time.sleep(0.03)
        except Exception:  # noqa: BLE001  (a driver error is one candidate failing, not the search)
            pass
        finally:
            with lock:
                late = box.get("abandoned")
                if "cap" not in box and cap is not None:
                    try:
                        cap.release()
                    except Exception:  # noqa: BLE001
                        pass
                elif late and "cap" in box:
                    try:
                        box.pop("cap").release()
                    except Exception:  # noqa: BLE001
                        pass
            done.set()

    threading.Thread(target=work, name=f"camera-probe-{backend}{idx}", daemon=True).start()
    if not done.wait(timeout_s + 0.5):
        with lock:
            box["abandoned"] = True   # the worker releases the device itself if it ever wakes up
            return box.pop("cap", None), True
    return box.get("cap"), False


def _remember_auto(dev_id: str) -> None:
    try:
        from . import config  # noqa: PLC0415
        if config.load().get("device_auto") != dev_id:
            config.set_option("device_auto", dev_id)
    except Exception:  # noqa: BLE001  (the camera works without remembering it)
        pass


def _remembered_auto() -> str | None:
    try:
        from . import config  # noqa: PLC0415
        v = config.load().get("device_auto")
    except Exception:  # noqa: BLE001
        return None
    return v if isinstance(v, str) and re.fullmatch(r"(msmf|dshow):\d+", v) else None


def _candidates(names) -> list:
    """Auto-pick order: the remembered camera, then Media Foundation indexes, then DirectShow ones. Virtual cameras (by
    name) are left out, the remembered one included: only an explicit choice may use them."""
    skip = _virtual_index_set(names)
    mem = _remembered_auto()
    if mem and int(mem.split(":")[1]) in skip:
        mem = None
    cands = [mem] if mem else []
    cands += [f"{b}:{i}" for b in ("msmf", "dshow") for i in range(WIN_INDEXES) if i not in skip and f"{b}:{i}" != mem]
    return cands


def _pick_windows(cv2, w: int, h: int, fps: int):
    """-> (Device, cv2.VideoCapture) for the first candidate that returns a real frame. Raises CameraError if none does.
    A probe that hangs is abandoned (its thread releases the device if it ever wakes) and the rest of that backend goes
    to the back of the line, because a stuck Media Foundation call tends to stall the next one too."""
    names = windows_camera_names()
    cands = _candidates(names)
    deadline = time.monotonic() + SEARCH_BUDGET_S
    deferred: list = []
    i = 0
    while i < len(cands):
        if time.monotonic() > deadline:
            break
        cid = cands[i]
        i += 1
        backend, idx = cid.split(":")
        cap, hung = _try_candidate(cv2, backend, int(idx), w, h, fps, FRAME_TIMEOUT_S)
        if cap is not None:
            _apply_props(cv2, cap, w, h, fps, backend)
            _remember_auto(cid)
            name = names[int(idx)] if names and int(idx) < len(names) else f"Camera {idx}"
            return Device(cid, name, backend, idx), cap
        if hung:
            same = [c for c in cands[i:] if c.startswith(backend + ":")]
            cands = [c for c in cands[i:] if c not in same] + same
            i = 0
    raise CameraError("no camera returned a picture")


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


def _open_failure(dev: Device) -> str:
    """Why a camera would not open, as one sentence. OpenCV only says "not opened": on Linux look at the node itself."""
    if dev.backend == "v4l2":
        if not os.access(dev.path, os.R_OK | os.W_OK):
            return f"no permission to use {dev.path}: add this user to the video group and log in again"
        return f"{dev.path} could not be opened, another program is probably using the camera: close it and try again"
    return "could not open the camera"


def open_device(device_id: str | None = None, w: int = 640, h: int = 480, fps: int = 15) -> Capture:
    cv2 = _cv2()
    if cv2 is None:
        raise CameraError("opencv not installed")
    m = re.fullmatch(r"(msmf|dshow):(\d+)", device_id or "") if sys.platform == "win32" else None
    if sys.platform == "win32" and not device_id:   # nothing chosen: the first camera that really delivers a picture
        return Capture(_pick_windows(cv2, w, h, fps)[1])
    if m:  # a known Windows id: do not probe (and so briefly open) every camera first
        dev = Device(device_id, f"Camera {m.group(2)}", m.group(1), m.group(2))
    else:
        devs = list_devices()
        dev = next((d for d in devs if d.id == device_id), None) if device_id else (devs[0] if devs else None)
    if dev is None:
        raise CameraError("no camera found" if not device_id else f"camera {device_id} not found")
    def open_it():
        if dev.backend == "v4l2":
            c = cv2.VideoCapture(dev.path, cv2.CAP_V4L2)   # OpenCV 5 warns "by name" and falls back to the index itself
        else:
            c = cv2.VideoCapture(int(dev.path), cv2.CAP_MSMF if dev.backend == "msmf" else cv2.CAP_DSHOW)
            if not c.isOpened() and dev.backend == "msmf":
                c.release()
                c = cv2.VideoCapture(int(dev.path), cv2.CAP_DSHOW)
        return c

    box: dict = {"abandoned": False}
    lock = threading.Lock()

    def open_guarded():
        c = open_it()
        with lock:
            if box["abandoned"]:   # the caller gave up: do not leave the camera (and its light) held
                try:
                    c.release()
                except Exception:  # noqa: BLE001
                    pass
                return None
        return c

    cap = _bounded(open_guarded, OPEN_TIMEOUT_S)   # a driver that never answers must not hang the caller
    if cap is None:
        with lock:
            box["abandoned"] = True
        raise CameraError("the camera did not respond")
    if not cap.isOpened():
        cap.release()
        raise CameraError(_open_failure(dev))
    _apply_props(cv2, cap, w, h, fps, dev.backend)
    return Capture(cap)
