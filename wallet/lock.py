# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Idle auto-lock, plus lock on screen lock and on suspend where detectable."""
from __future__ import annotations

import subprocess
import sys
import threading
import time
from typing import Callable, Optional


class LockManager:
    """Calls on_lock() once when the wallet has been idle for idle_s, when the session screen locks, or when the
    machine appears to have been suspended (wall clock advanced much more than the monotonic clock).

    Clocks are injectable so the behaviour is testable without sleeping."""

    def __init__(self, on_lock: Callable[[str], None], idle_s: float = 300, *,
                 monotonic: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 screen_locked: Optional[Callable[[], bool]] = None, suspend_gap_s: float = 30.0) -> None:
        self.on_lock, self.idle_s = on_lock, float(idle_s)
        self._mono, self._wall = monotonic, wall
        self._screen_locked = screen_locked if screen_locked is not None else linux_screen_locked
        self._gap = suspend_gap_s
        self._last_touch = self._mono()
        self._last_mono, self._last_wall = self._mono(), self._wall()
        self.armed = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def arm(self) -> None:
        with self._lock:
            self.armed = True
            self._last_touch = self._mono()

    def disarm(self) -> None:
        with self._lock:
            self.armed = False

    def touch(self) -> None:
        with self._lock:
            self._last_touch = self._mono()

    def set_idle(self, idle_s: float) -> None:
        self.idle_s = float(idle_s)

    def check(self) -> Optional[str]:
        """Run one check; returns the lock reason if it locked."""
        m, w = self._mono(), self._wall()
        with self._lock:
            suspended = (w - self._last_wall) - (m - self._last_mono) > self._gap
            self._last_mono, self._last_wall = m, w
            armed, idle = self.armed, m - self._last_touch
        if not armed:
            return None
        reason = None
        if suspended:
            reason = "suspend"
        elif self.idle_s > 0 and idle >= self.idle_s:   # 0 = idle lock off
            reason = "idle"
        else:
            try:
                if self._screen_locked():
                    reason = "screen_lock"
            except Exception:  # noqa: BLE001  unknown means do not guess
                pass
        if reason:
            self.disarm()
            self.on_lock(reason)
        return reason

    def start(self, interval: float = 1.0) -> None:
        if self._thread:
            return

        def loop() -> None:
            while not self._stop.wait(interval):
                try:
                    self.check()
                except Exception:  # noqa: BLE001
                    pass
        self._thread = threading.Thread(target=loop, name="wallet-autolock", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


_last_poll = [0.0, False]


def linux_screen_locked() -> bool:
    """LockedHint from logind (polled at most every 5 s). False when it cannot be determined (non-Linux, no logind)."""
    if not sys.platform.startswith("linux"):
        return False
    now = time.monotonic()
    if now - _last_poll[0] < 5:
        return bool(_last_poll[1])
    _last_poll[0] = now
    try:
        out = subprocess.run(["loginctl", "show-session", "self", "-p", "LockedHint", "--value"],
                             capture_output=True, text=True, timeout=2, encoding="utf-8", errors="replace").stdout.strip()
        _last_poll[1] = out == "yes"
    except (OSError, subprocess.SubprocessError):
        _last_poll[1] = False
    return bool(_last_poll[1])
