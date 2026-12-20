"""Window anchors: "active", an address, or a class/title word -> the window's box in layout points.

Linux gives Hyprland clients ({address, at, size, class, title, mapped, focusHistoryID}); Windows gives top-level
windows in physical pixels, which `from_win32` converts with the monitor's dpr."""
from __future__ import annotations

from .geometry import Box, Monitor, monitor_for
from .resolve_ocr import label_core


def _box(c: dict, screen: str, stamp: float = 0.0) -> Box:
    return Box(float(c["at"][0]), float(c["at"][1]), float(c["size"][0]), float(c["size"][1]), screen, "win", stamp)


def from_win32(rows: list[dict], monitors: list[Monitor]) -> list[dict]:
    """[{hwnd, title, class, rect:[l,t,r,b] physical px, visible, z}] -> client dicts in layout points.
    The monitor is picked by majority overlap; its dpr turns physical into layout units."""
    out = []
    for r in rows:
        if r.get("visible", True) is False or r.get("minimized"):
            continue
        l, t, rt, b = r["rect"]
        # rough monitor choice on physical coordinates: dpr 1 first, then refine with the real one
        guess = Box(l, t, rt - l, b - t)
        mon = monitor_for(guess, monitors) or (monitors[0] if monitors else None)
        d = (mon.dpr if mon else 1.0) or 1.0
        out.append({"address": str(r.get("hwnd", r.get("address", ""))), "class": r.get("class", ""),
                    "title": r.get("title", ""), "at": [l / d, t / d], "size": [(rt - l) / d, (b - t) / d],
                    "mapped": True, "focusHistoryID": r.get("z", 99)})
    return out


class WinResolver:
    def __init__(self, clients: list[dict] | None, active: str = "", screen: str = ""):
        self.clients = [c for c in (clients or []) if c.get("mapped", True) and not c.get("hidden")
                        and c.get("size") and c["size"][0] > 0 and c["size"][1] > 0]
        self.active, self.screen = active, screen

    def find(self, which: str) -> dict | None:
        which = str(which or "")
        if which == "active":
            which = self.active or (min(self.clients, key=lambda c: c.get("focusHistoryID", 99))["address"]
                                    if self.clients else "")
        for c in self.clients:
            if c.get("address") == which:
                return c
        w = which.lower()
        if not w:
            return None
        hits = self._hits(w)
        if not hits and label_core(which).lower() != w:
            hits = self._hits(label_core(which).lower())
        return min(hits, key=lambda c: c.get("focusHistoryID", 99)) if hits else None

    def _hits(self, w: str) -> list[dict]:
        return [c for c in self.clients if w in str(c.get("class", "")).lower() or w in str(c.get("title", "")).lower()]

    def box(self, which: str, stamp: float = 0.0) -> Box | None:
        c = self.find(which)
        return _box(c, self.screen, stamp) if c else None

    def address(self, which: str) -> str:
        c = self.find(which)
        return str(c["address"]) if c else ""

    def at(self, x: float, y: float) -> tuple[str, Box] | None:
        """Topmost window under a layout point (focusHistoryID 0 is the front)."""
        for c in sorted(self.clients, key=lambda c: c.get("focusHistoryID", 99)):
            b = _box(c, self.screen)
            if b.contains(x, y):
                return c["address"], b
        return None

    def origin(self, address: str) -> tuple[float, float] | None:
        c = self.find(address)
        return (float(c["at"][0]), float(c["at"][1])) if c else None
