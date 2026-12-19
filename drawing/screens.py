"""The monitor table the drawing engine and the overlays share.

* One list of Monitor (name, origin, size, dpr) in the daemon's units, refreshed when the screen set changes
  (hotplug, scale change, resolution change), not once at startup.
* Names are normalised so the daemon's name and Qt's name for the same screen match (Windows: "\\\\.\\DISPLAY2"
  vs "DISPLAY2" vs different case; Hyprland: "DP-1").
* ScreenEmitter wraps the engine's emit: every draw2 event leaves tagged with the screen it belongs to, and a
  "monitors" event goes out first whenever the table changed, so each overlay maps with the right origin and dpr.
"""
from __future__ import annotations

import time
from typing import Callable

from .geometry import Box, Monitor, monitor_for

TTL_S = 2.0


def norm_name(name: str) -> str:
    """Comparable form of a monitor name: case-folded, no `\\\\.\\` device prefix."""
    n = (name or "").strip()
    if n.startswith("\\\\.\\"):
        n = n[4:]
    return n.lower()


class ScreenTable:
    """provider() -> list[Monitor] as the OS reports them. dpr per monitor comes from the overlay host (Qt knows it),
    pushed through set_dpr()/update_from_overlay(); until then it is 1.0."""

    def __init__(self, provider: Callable[[], list[Monitor]], windows: bool = False,
                 now: Callable[[], float] = time.monotonic, ttl: float = TTL_S) -> None:
        self.provider, self.windows, self.now, self.ttl = provider, windows, now, ttl
        self._mons: list[Monitor] = []
        self._at = -1e9
        self._dpr: dict[str, float] = {}      # normalised name -> dpr
        self.version = 0
        self._sig: tuple = ()

    # -------------------------------------------------------------- refresh
    def invalidate(self) -> None:
        """Screen-change signal (hotplug, Hyprland monitoradded/removed/config, Qt screenAdded...)."""
        self._at = -1e9

    def monitors(self) -> list[Monitor]:
        if self.now() - self._at >= self.ttl:
            self._refresh()
        return list(self._mons)

    def _refresh(self) -> None:
        try:
            raw = list(self.provider() or [])
        except Exception:  # noqa: BLE001
            raw = []
        self._at = self.now()
        if not raw and self._mons:
            return                              # a failed read keeps the last good table
        mons = [Monitor(m.name, m.x, m.y, m.w, m.h, self._dpr_for(m)) for m in raw]
        sig = tuple((m.name, m.x, m.y, m.w, m.h, m.dpr) for m in mons)
        if sig != self._sig:
            self._sig = sig
            self.version += 1
        self._mons = mons

    def _dpr_for(self, m: Monitor) -> float:
        if not self.windows:
            return 1.0                          # Linux units are layout points already
        return self._dpr.get(norm_name(m.name)) or m.dpr or 1.0

    # -------------------------------------------------------------- dpr
    def set_dpr(self, name: str, dpr: float) -> bool:
        """Windows: the overlay reports a monitor's devicePixelRatio. True if it changed."""
        key, dpr = norm_name(name), float(dpr or 1.0)
        if dpr <= 0 or self._dpr.get(key) == dpr:
            return False
        self._dpr[key] = dpr
        self.invalidate()
        return True

    def update_from_overlay(self, items: list[dict]) -> bool:
        """The overlay host's own view: [{name, x, y, w, h, dpr}]. Adopts the dprs; true if anything changed."""
        changed = False
        for it in items or []:
            changed |= self.set_dpr(str(it.get("name", "")), it.get("dpr") or 1.0)
        return changed

    # -------------------------------------------------------------- lookup
    def by_name(self, name: str) -> Monitor | None:
        key = norm_name(name)
        return next((m for m in self.monitors() if norm_name(m.name) == key), None)

    def at(self, x: float, y: float) -> Monitor | None:
        return next((m for m in self.monitors() if m.contains(x, y)), None)

    def for_box(self, box: Box) -> Monitor | None:
        return monitor_for(box, self.monitors())

    def to_json(self) -> dict:
        return {"op": "monitors", "version": self.version, "list": [m.to_json() for m in self.monitors()]}


class ScreenEmitter:
    """emit(kind, payload) -> same, but every draw2 event says which screen it is for.

    upsert/hide carry d.screen already; remove/hide/clear are broadcast (screen "") unless the drawing is known,
    so the overlay that holds it removes it; pen events carry the pen's screen."""

    def __init__(self, emit: Callable, table: ScreenTable) -> None:
        self._emit, self.table = emit, table
        self._sent = -1
        self._where: dict[str, str] = {}      # drawing id -> screen name

    def __call__(self, kind: str, payload: dict) -> None:
        if kind != "draw2":
            return self._emit(kind, payload)
        self.table.monitors()
        if self._sent != self.table.version:
            self._sent = self.table.version
            self._emit("draw2", self.table.to_json())
        p = dict(payload)
        op = p.get("op")
        if op == "upsert":
            d = p.get("d") or {}
            self._where[d.get("id", "")] = d.get("screen", "")
            p["screen"] = d.get("screen", "")
        elif op in ("remove", "hide"):
            p.setdefault("screen", self._where.get(p.get("id", ""), ""))
            if op == "remove":
                self._where.pop(p.get("id", ""), None)
        elif op == "clear":
            self._where.clear()
            p.setdefault("screen", "")
        self._emit("draw2", p)
