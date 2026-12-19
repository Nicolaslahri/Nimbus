"""Hold-type loops that never inject fake input: keep_awake asks the OS not to sleep (systemd-inhibit / D-Bus on
Linux, SetThreadExecutionState on Windows). hold_volume re-applies a level through an injected setter."""
from __future__ import annotations

import subprocess
import sys

from .runtime import Driver, LoopError


class KeepAwakeDriver(Driver):
    kind = "keep_awake"
    label = "keeping the PC awake"
    icon = "awake"

    def __init__(self, spawn=None, win_state=None) -> None:
        self.spawn, self.win_state = spawn, win_state
        self.proc = None
        self.win = False

    def start(self, loop) -> None:
        if sys.platform.startswith("win") or self.win_state is not None:
            fn = self.win_state or _win_execution_state
            fn(True)
            self.win = True
            return
        spawn = self.spawn or (lambda: subprocess.Popen(
            ["systemd-inhibit", "--what=idle:sleep", "--who=Nimbus", "--why=keep awake", "--mode=block", "sleep", "infinity"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        try:
            self.proc = spawn()
        except OSError as e:
            raise LoopError(f"cannot keep the PC awake here: {e}")

    def stop(self, loop, why: str) -> None:
        if self.win:
            self.win = False
            (self.win_state or _win_execution_state)(False)
        if self.proc is not None:
            p, self.proc = self.proc, None
            try:
                p.terminate()
            except Exception:  # noqa: BLE001
                pass


def _win_execution_state(on: bool) -> None:
    import ctypes
    ES_CONTINUOUS, ES_SYSTEM, ES_DISPLAY = 0x80000000, 0x1, 0x2
    ctypes.windll.kernel32.SetThreadExecutionState(  # type: ignore[attr-defined]
        ES_CONTINUOUS | ES_SYSTEM | ES_DISPLAY if on else ES_CONTINUOUS)


class HoldVolumeDriver(Driver):
    kind = "hold_volume"
    label = "holding the volume"
    icon = "volume"
    adjustable = True

    def __init__(self, get=None, set_=None) -> None:
        self.get, self.set = get, set_
        self.saved = None

    def start(self, loop) -> None:
        if self.get is None or self.set is None:
            raise LoopError("no volume control available")
        self.saved = self.get()

    def tick(self, loop):
        want = int(loop.params.get("level", 25))
        if self.get() != want:
            self.set(want)
        return 2.0

    def adjust(self, loop, op, amount=None) -> dict:
        lvl = int(loop.params.get("level", 25))
        if op in ("faster", "more"):
            return {"level": min(100, lvl + (5 if amount == "half" else 10))}
        if op in ("slower", "less"):
            return {"level": max(0, lvl - (5 if amount == "half" else 10))}
        if op == "set" and isinstance(amount, (int, float)):
            return {"level": int(amount)}
        return {}

    def stop(self, loop, why: str) -> None:
        if self.saved is not None and self.set is not None:
            try:
                self.set(self.saved)
            except Exception:  # noqa: BLE001
                pass
            self.saved = None

    def status(self, loop) -> dict:
        return {"speed": None, "detail": f"{loop.params.get('level', 25)}%"}


def install(registry, volume_get=None, volume_set=None, **_) -> None:
    registry.drivers.setdefault("keep_awake", KeepAwakeDriver)
    registry.drivers.setdefault("hold_volume", lambda: HoldVolumeDriver(volume_get, volume_set))
