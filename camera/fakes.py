"""Test doubles that ship with the package so feature authors can test without a camera. numpy only.

Nothing here touches a real device. Never import this from production code paths.
"""
import itertools
import threading

import numpy as np

from .devices import Device


def synthetic_frame(kind: str = "blank", w: int = 320, h: int = 240):
    """A BGR uint8 image made with numpy: 'blank' grey, 'face' (skin oval, dark eyes and mouth), 'hand' (palm and five
    fingers), 'text' (black stripes of 'writing' on white). Shapes are crude on purpose; they are for plumbing tests."""
    img = np.full((h, w, 3), 128, np.uint8)
    yy, xx = np.mgrid[0:h, 0:w]
    if kind == "blank":
        return img
    if kind == "face":
        cx, cy, a, b = w / 2, h / 2, w * 0.2, h * 0.32
        img[((xx - cx) / a) ** 2 + ((yy - cy) / b) ** 2 <= 1] = (150, 180, 230)
        for ex in (cx - a * 0.4, cx + a * 0.4):
            img[((xx - ex) / (a * 0.15)) ** 2 + ((yy - (cy - b * 0.25)) / (b * 0.07)) ** 2 <= 1] = (30, 30, 30)
        img[(abs(xx - cx) < a * 0.35) & (abs(yy - (cy + b * 0.5)) < b * 0.05)] = (60, 60, 160)
        return img
    if kind == "hand":
        cx, cy = w / 2, h * 0.62
        img[(abs(xx - cx) < w * 0.12) & (abs(yy - cy) < h * 0.15)] = (150, 180, 230)
        for i in range(5):
            fx = cx - w * 0.1 + i * w * 0.05
            img[(abs(xx - fx) < w * 0.017) & (yy > cy - h * 0.4) & (yy < cy)] = (150, 180, 230)
        return img
    if kind == "text":
        img[:] = 240
        for row in range(int(h * 0.1), int(h * 0.9), max(6, h // 12)):
            img[row:row + max(2, h // 60), int(w * 0.1):int(w * 0.9)] = 20
        return img
    raise ValueError(f"unknown frame kind {kind!r}")


class FakeClock:
    """A monotonic clock you move by hand: clock() reads it, advance(dt) or sleep(dt) moves it."""

    def __init__(self, start: float = 1000.0) -> None:
        self.t = float(start)

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> float:
        self.t += dt
        return self.t

    sleep = advance


class FakeCapture:
    """read() hands out frames from a list or generator (None when it runs out); blank frames if none given."""

    def __init__(self, frames=None, fps: float = 30.0, loop: bool = False) -> None:
        if frames is None:
            frames = itertools.repeat(synthetic_frame("blank"))
        elif loop:
            frames = itertools.cycle(list(frames))
        self._it = iter(frames)
        self.fps = fps
        self.reads = 0
        self.closed = False
        self._lock = threading.Lock()

    def read(self):
        with self._lock:
            if self.closed:
                return None
            self.reads += 1
            return next(self._it, None)

    def close(self) -> None:
        self.closed = True


class FakeDeviceList:
    """Stands in for camera.devices: list_devices() and open_device() with a call counter."""

    def __init__(self, devices=None, frames=None) -> None:
        self.devices = list(devices) if devices is not None else [Device("v4l2:0", "Fake camera", "v4l2", "/dev/video0")]
        self.frames = frames
        self.opened = []

    def list_devices(self):
        return list(self.devices)

    def open_device(self, device_id=None, w=640, h=480, fps=15):
        cap = FakeCapture(self.frames)
        self.opened.append(cap)
        return cap


class FakeVision:
    """Scripted answers for ask(image, prompt): a list (used in order, last repeats) or a callable(prompt) -> str."""

    def __init__(self, answers=("ok",)) -> None:
        self.answers = answers
        self.calls = []  # (prompt, system, feature_id, image shape): never the pixels

    def ask(self, image, prompt, system=None, *, feature_id):
        self.calls.append((prompt, system, feature_id, getattr(image, "shape", None)))
        if callable(self.answers):
            return self.answers(prompt)
        i = min(len(self.calls) - 1, len(self.answers) - 1)
        return self.answers[i]

    def ocr(self, image, *, feature_id="ocr"):
        return self.ask(image, "ocr", feature_id=feature_id)
