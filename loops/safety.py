"""Safety guards for loops: takeover (the user moves the mouse), game mode, window closed, focus switched away.
Time limits, the 90% warning and per-loop errors live in the registry itself. Everything the guards read is injected,
so tests need no real devices."""
from __future__ import annotations

import time
from typing import Callable

GRACE_S = 1.5            # after Nimbus's own input, pointer movement is not a takeover
MOVE_PX = 6              # a takeover is more than this many pixels of movement
SAMPLE_S = 0.1

KIND_DEFAULTS = {
    "scroll": {"max_s": 1800, "stop_on": ["blur", "takeover", "end"]},
    "click": {"max_s": 3600, "stop_on": ["blur", "takeover"]},
    "skip_ads": {"max_s": 4 * 3600, "stop_on": []},
    "refresh": {"max_s": 8 * 3600, "stop_on": ["takeover"]},
    "watch": {"max_s": 8 * 3600, "stop_on": []},
    "keep_awake": {"max_s": 8 * 3600, "stop_on": []},
    "hold_volume": {"max_s": 4 * 3600, "stop_on": []},
}


class Safety:
    def __init__(self, registry, pointer: Callable[[], tuple | None] | None = None,
                 game_mode: Callable[[], bool] | None = None, active_window: Callable[[], str] | None = None,
                 window_alive: Callable[[str], bool] | None = None, clock=time.monotonic) -> None:
        self.reg, self.pointer, self.game_mode = registry, pointer, game_mode
        self.active_window, self.window_alive, self.clock = active_window, window_alive, clock
        self._own_until = 0.0
        self._last_pt: tuple | None = None
        self._last_sample = -1e9
        self._blur_since: dict[str, float] = {}
        self._game_paused: set[str] = set()
        for k, v in KIND_DEFAULTS.items():
            registry.kind_defaults.setdefault(k, dict(v))
        registry.add_guard(self.guard)

    def own_input(self) -> None:
        """Nimbus is about to inject input: ignore the pointer for a moment (call from Hands wrappers)."""
        self._own_until = self.clock() + GRACE_S
        self._last_pt = None

    def _takeover(self) -> bool:
        if self.pointer is None:
            return False
        now = self.clock()
        if now - self._last_sample < SAMPLE_S:
            return False
        self._last_sample = now
        try:
            pt = self.pointer()
        except Exception:  # noqa: BLE001
            return False
        if pt is None:
            return False
        if now < self._own_until:
            self._last_pt = pt
            return False
        last, self._last_pt = self._last_pt, pt
        if last is None:
            return False
        return abs(pt[0] - last[0]) + abs(pt[1] - last[1]) > MOVE_PX

    def guard(self, loop) -> str | None:
        inject = bool(getattr(loop.driver, "injects_input", False))
        if inject and loop.state == "running" and "takeover" in loop.limits["stop_on"] and self._takeover():
            return "you took the mouse"
        if inject and self.game_mode is not None:
            try:
                gaming = bool(self.game_mode())
            except Exception:  # noqa: BLE001
                gaming = False
            if gaming and loop.state == "running":
                self._game_paused.add(loop.id)
                return "pause:game mode"
            if not gaming and loop.id in self._game_paused and loop.state == "paused":
                self._game_paused.discard(loop.id)
                self.reg.resume(loop)
        if loop.window:
            if self.window_alive is not None:
                try:
                    if not self.window_alive(loop.window):
                        return "the window closed"
                except Exception:  # noqa: BLE001
                    pass
            if "blur" in loop.limits["stop_on"] and self.active_window is not None and loop.state == "running":
                try:
                    cur = self.active_window()
                except Exception:  # noqa: BLE001
                    cur = loop.window
                if cur and cur != loop.window:
                    since = self._blur_since.setdefault(loop.id, self.clock())
                    if self.clock() - since > 0.4:   # alt-tab flicker is not leaving
                        return "you switched away"
                else:
                    self._blur_since.pop(loop.id, None)
        return None


def install(registry, **kw) -> Safety:
    return Safety(registry, **kw)
