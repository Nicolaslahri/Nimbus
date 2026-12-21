"""Native smooth scroll for Linux/Hyprland (loop kind 'scroll_native').

One /dev/uinput device ('nimbus-wheel') is opened once at start. Every ~16 ms the driver integrates the eased speed
over the real elapsed time (time.monotonic), keeps the fractional hi-res remainder, and writes whole REL_WHEEL_HI_RES
units (120 per notch). REL_WHEEL is written whenever the hi-res total crosses a whole notch, so apps that ignore
hi-res still scroll at the same rate. If uinput is unavailable it falls back to ydotool at 10 Hz in whole notches;
with neither it raises LoopError. Device, pointer move, ydotool and clock are injectable for tests.

Params: speed (ladder multiplier or word), multiplier, dir (+1 down, -1 up), x/y or at=[x,y] (pointer is moved there
once at start through the injected move(x, y)). Standard library only; python-evdev is imported lazily.
"""
from __future__ import annotations

import math
import shutil
import subprocess
import time
from typing import Callable

from .runtime import INPUT_LOCK, Driver, LoopError, speed_value

KIND = "scroll_native"
BASE_NOTCHES_PER_S = 2.0     # speed 1.0 = 2 notches/s; "slowly" (0.5) = 1/s: readable and visibly moving (0.6 looked dead)
HI_RES_PER_NOTCH = 120
TICK_S = 1.0 / 60.0
YDOTOOL_TICK_S = 0.1         # 10 Hz, bigger (whole-notch) steps
EASE_PER_S = 8.0             # speed changes close 1 - e^-8 of the gap per second
MAX_DT = 0.25                # a stalled thread must not turn into a jump

# linux/input-event-codes.h (kept here so the module imports and tests run without python-evdev)
EV_REL = 0x02
REL_WHEEL = 0x08
REL_WHEEL_HI_RES = 0x0B


def uinput_device():
    """A python-evdev UInput with the two wheel axes, or None when evdev or /dev/uinput is not usable."""
    try:
        from evdev import UInput, ecodes as e  # type: ignore
        return UInput({e.EV_REL: [e.REL_WHEEL, e.REL_WHEEL_HI_RES]}, name="nimbus-wheel")
    except Exception:  # noqa: BLE001
        return None


def ydotool_run(args: list[str]) -> None:
    try:   # bounded: a hung ydotoold must not hold INPUT_LOCK, which stop() needs (stop within 200 ms)
        subprocess.run(["ydotool", *args], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=0.15)
    except subprocess.TimeoutExpired:
        pass


class LinuxScrollDriver(Driver):
    kind = KIND
    label = "scrolling"
    icon = "scroll"
    adjustable = True
    injects_input = True

    def __init__(self, device_factory: Callable[[], object | None] | None = None,
                 move: Callable[[int, int], None] | None = None, monotonic=time.monotonic,
                 ydotool: Callable[[list[str]], None] | None = None, have_ydotool: Callable[[], bool] | None = None
                 ) -> None:
        self.device_factory = device_factory or uinput_device
        self.move = move
        self.mono = monotonic
        self.ydotool = ydotool or ydotool_run
        self.have_ydotool = have_ydotool or (lambda: bool(shutil.which("ydotool")))
        self.dev = None
        self.mode = ""            # 'uinput' | 'ydotool'
        self.last: float | None = None
        self.acc = 0.0            # hi-res units owed, not yet sent (fractional, signed, positive = down)
        self.hr_carry = 0.0       # hi-res units sent since the last REL_WHEEL notch
        self.cur: float | None = None   # eased signed speed in notches/s
        self.paused = False
        self.stopped = False
        self.sent_hires = 0       # signed totals in "down is positive" terms, for status and tests
        self.sent_notches = 0

    # ---- helpers
    def target(self, loop) -> float:
        """Signed target in notches per second (positive = down)."""
        p = loop.params
        mult = p.get("multiplier", 1.0)
        mult = float(mult) if isinstance(mult, (int, float)) and not isinstance(mult, bool) else 1.0
        sign = -1.0 if p.get("dir", 1) < 0 else 1.0
        return BASE_NOTCHES_PER_S * speed_value(p.get("speed", 1.0)) * max(mult, 0.0) * sign

    def _point(self, loop):
        p = loop.params
        at = p.get("at")
        if isinstance(at, (list, tuple)) and len(at) == 2:
            return at[0], at[1]
        if p.get("x") is not None and p.get("y") is not None:
            return p["x"], p["y"]
        return None

    # ---- Driver
    def start(self, loop) -> None:
        dev = self.device_factory()
        if dev is not None:
            self.dev, self.mode = dev, "uinput"
        elif self.have_ydotool():
            self.mode = "ydotool"
        else:
            raise LoopError("no way to scroll smoothly here: allow /dev/uinput (python-evdev) or install ydotool")
        pt = self._point(loop)
        if pt is not None and self.move is not None:
            try:
                with INPUT_LOCK:
                    self.move(int(pt[0]), int(pt[1]))      # once, so the wheel lands on the target window
            except Exception:  # noqa: BLE001
                self.stop(loop, "move failed")
                raise LoopError("couldn't move the pointer over the window") from None
        self.cur = self.target(loop)    # start at speed: no ramp-in lag on the first scroll
        self.last = self.mono()

    def tick(self, loop) -> float | None:
        step = YDOTOOL_TICK_S if self.mode == "ydotool" else TICK_S
        if self.stopped or self.last is None:
            return step
        now = self.mono()
        dt = min(max(now - self.last, 0.0), MAX_DT)
        self.last = now
        if self.paused:
            return step
        tgt = self.target(loop)
        if tgt * self.acc < 0:                 # reversed: what was owed the old way is void
            self.acc = 0.0
        if tgt * self.hr_carry < 0:
            self.hr_carry = 0.0
        c0 = self.cur if self.cur is not None else tgt
        k = EASE_PER_S
        decay = math.exp(-k * dt)
        # exact integral of the eased speed over dt (drift-free, independent of tick jitter)
        notches = tgt * dt + (c0 - tgt) * (1.0 - decay) / k
        self.cur = tgt + (c0 - tgt) * decay
        self.acc += notches * HI_RES_PER_NOTCH
        if self.mode == "uinput":
            self._emit_uinput()
        else:
            self._emit_ydotool()
        return step

    def _emit_uinput(self) -> None:
        whole = int(self.acc)          # truncates toward zero, so the remainder keeps its sign
        if not whole:
            return
        self.acc -= whole
        self.hr_carry += whole
        notch = int(self.hr_carry / HI_RES_PER_NOTCH)
        self.hr_carry -= notch * HI_RES_PER_NOTCH
        with INPUT_LOCK:
            if self.stopped or self.dev is None:
                return
            self.dev.write(EV_REL, REL_WHEEL_HI_RES, -whole)     # evdev: positive = wheel up
            if notch:
                self.dev.write(EV_REL, REL_WHEEL, -notch)
            self.dev.syn()
        self.sent_hires += whole
        self.sent_notches += notch

    def _emit_ydotool(self) -> None:
        notch = int(self.acc / HI_RES_PER_NOTCH)
        if not notch:
            return
        self.acc -= notch * HI_RES_PER_NOTCH
        with INPUT_LOCK:
            if self.stopped:
                return
            self.ydotool(["mousemove", "-w", "-x", "0", "-y", str(-notch)])
        self.sent_notches += notch
        self.sent_hires += notch * HI_RES_PER_NOTCH

    def pause(self, loop) -> None:
        self.paused = True
        self.last = self.mono()

    def resume(self, loop) -> None:
        self.last = self.mono()
        self.acc = 0.0
        self.cur = 0.0                 # ease back in from rest instead of lurching
        self.paused = False

    def stop(self, loop, why: str) -> None:
        with INPUT_LOCK:
            self.stopped = True
            dev, self.dev = self.dev, None
        if dev is not None:
            try:
                dev.close()
            except Exception:  # noqa: BLE001
                pass

    def status(self, loop) -> dict:
        sp = speed_value(loop.params.get("speed", 1.0))
        d = "up" if loop.params.get("dir", 1) < 0 else "down"
        return {"speed": sp, "detail": f"{d}, {abs(self.target(loop)):.2f} notches/s"}


def install(registry, device_factory=None, move=None, **_) -> None:
    registry.drivers.setdefault(KIND, lambda: LinuxScrollDriver(device_factory, move))

