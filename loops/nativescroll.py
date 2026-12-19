"""Native smooth scroll for apps that are not the browser (terminal, PDF viewer, editor).
Slow scrolling is a stream of small wheel events at high frequency, not a notch every second: a drift-free monotonic
accumulator turns 'pixels per second' into fractional wheel units, and only whole sub-notch units are sent.
Linux: a uinput virtual device with REL_WHEEL_HI_RES (kernel 5.0+) via python-evdev, else ydotool whole notches.
Windows: SendInput MOUSEEVENTF_WHEEL with sub-WHEEL_DELTA values. The sink is injectable for tests."""
from __future__ import annotations

import sys
import time
from typing import Callable

from .runtime import INPUT_LOCK, Driver, LoopError, register_driver, speed_value

BASE_NOTCHES_PER_S = 1.0     # speed 1.0 = about one wheel notch per second (a gentle read)
HI_RES_PER_NOTCH = 120       # kernel hi-res units per notch, same scale as Windows WHEEL_DELTA
TICK_S = 0.016               # ~60 Hz


def linux_sink() -> Callable[[float], None]:
    """A callable(units) that sends hi-res wheel units (positive = down). Raises LoopError if no way exists."""
    try:
        import evdev  # type: ignore
        from evdev import UInput, ecodes as e  # type: ignore
        ui = UInput({e.EV_REL: [e.REL_WHEEL, e.REL_WHEEL_HI_RES]}, name="nimbus-wheel")
        carry = {"notch": 0.0}

        def send(units: float) -> None:
            with INPUT_LOCK:
                ui.write(e.EV_REL, e.REL_WHEEL_HI_RES, -int(units))   # evdev: positive = up
                carry["notch"] += units / HI_RES_PER_NOTCH
                whole = int(carry["notch"])
                if whole:
                    ui.write(e.EV_REL, e.REL_WHEEL, -whole)
                    carry["notch"] -= whole
                ui.syn()
        send.close = ui.close  # type: ignore[attr-defined]
        return send
    except Exception:  # noqa: BLE001
        pass
    import shutil
    import subprocess
    if not shutil.which("ydotool"):
        raise LoopError("no way to scroll smoothly here: install python-evdev or ydotool")
    carry = {"n": 0.0}

    def send(units: float) -> None:
        carry["n"] += units / HI_RES_PER_NOTCH
        whole = int(carry["n"])
        if whole:
            carry["n"] -= whole
            with INPUT_LOCK:
                subprocess.run(["ydotool", "mousemove", "-w", "-x", "0", "-y", str(-whole)], check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    send.close = lambda: None  # type: ignore[attr-defined]
    return send


def windows_sink() -> Callable[[float], None]:
    import ctypes
    from ctypes import wintypes  # noqa: F401
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    MOUSEEVENTF_WHEEL = 0x0800

    def send(units: float) -> None:
        with INPUT_LOCK:
            user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, ctypes.c_uint(int(-units) & 0xFFFFFFFF).value, 0)
    send.close = lambda: None  # type: ignore[attr-defined]
    return send


def default_sink() -> Callable[[float], None]:
    return windows_sink() if sys.platform.startswith("win") else linux_sink()


class NativeScrollDriver(Driver):
    kind = "scroll"
    label = "scrolling"
    icon = "scroll"
    adjustable = True
    injects_input = True

    def __init__(self, sink_factory: Callable[[], Callable[[float], None]] | None = None, monotonic=time.monotonic) -> None:
        self.sink_factory = sink_factory or default_sink
        self.sink = None
        self.mono = monotonic
        self.acc = 0.0           # fractional hi-res units not yet sent
        self.last = None
        self.sent = 0

    def start(self, loop) -> None:
        self.sink = self.sink_factory()
        self.last = self.mono()

    def rate(self, loop) -> float:
        """Hi-res units per second, signed (positive = down)."""
        return speed_value(loop.params.get("speed", 1.0)) * BASE_NOTCHES_PER_S * HI_RES_PER_NOTCH * \
            (1 if loop.params.get("dir", 1) >= 0 else -1)

    def tick(self, loop):
        now = self.mono()
        dt = min(max(now - self.last, 0.0), 0.25)   # a stall must not become a jump
        self.last = now
        self.acc += self.rate(loop) * dt             # drift-free: only what was owed is sent
        whole = int(self.acc)
        if whole and self.sink:
            self.acc -= whole
            self.sink(float(whole))
            self.sent += whole
        return TICK_S

    def pause(self, loop) -> None:
        self.last = self.mono()

    def resume(self, loop) -> None:
        self.last = self.mono()
        self.acc = 0.0

    def stop(self, loop, why: str) -> None:
        s, self.sink = self.sink, None
        close = getattr(s, "close", None)
        if close:
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def install(registry, sink_factory=None, **_) -> None:
    registry.drivers.setdefault("scroll_native", lambda: NativeScrollDriver(sink_factory))
