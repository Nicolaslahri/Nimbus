"""DOM anchors: page element number / name -> a box in absolute layout points.

Same maths as Task.point() for web_click: window width over the viewport's CSS width (side panel included), the
page anchored at the window's bottom-left minus the viewport height, so toolbars of any height cancel out."""
from __future__ import annotations

import time
from dataclasses import replace
from typing import Callable

from .geometry import Box


def css_scale(page: dict, win: dict) -> tuple[float, float, float]:
    """(factor, left, top): layout point = left + css_x * factor, top + css_y * factor."""
    vw, vh = page["viewport"]
    side = max(0, (page.get("chrome") or [0, 0])[0])
    f = win["lsize"][0] / max(1, vw + side)
    top = win["lat"][1] + win["lsize"][1] - vh * f
    return f, float(win["lat"][0]), top


def css_to_box(css: list[float], page: dict, win: dict, screen: str = "", stamp: float = 0.0) -> Box:
    f, left, top = css_scale(page, win)
    return Box(left + css[0] * f, top + css[1] * f, css[2] * f, css[3] * f, screen, "dom", stamp)


def point_to_css(x: float, y: float, page: dict, win: dict) -> tuple[float, float]:
    """Inverse of css_to_box for a layout point (used to hit-test a drawing against the page)."""
    f, left, top = css_scale(page, win)
    return (x - left) / f, (y - top) / f


def _in_viewport(css: list[float], page: dict) -> bool:
    vw, vh = page["viewport"]
    return css[0] + css[2] > 0 and css[1] + css[3] > 0 and css[0] < vw and css[1] < vh


def _score(query: str, e: dict) -> float:
    """0 = no match; 3 exact name, 2 name starts with, 1 name or text contains (3+ chars)."""
    t = query.lower().strip()
    if not t:
        return 0.0
    best = 0.0
    for k in ("name", "text", "label", "title", "placeholder"):
        v = str(e.get(k) or "").lower().strip()
        if not v:
            continue
        if v == t:
            best = max(best, 3.0)
        elif v.startswith(t) and len(t) > 1:
            best = max(best, 2.0)
        elif len(t) > 2 and t in v:
            best = max(best, 1.0 + min(len(t) / max(len(v), 1), 1.0) * 0.5)
    return best


class DomResolver:
    """Everything the page told us (`page` from the extension: viewport, chrome, elements[{n,name,role,box}])."""

    def __init__(self, page: dict | None, win: dict | None, screen: str = "", now: Callable[[], float] = time.time):
        self.page, self.win, self.screen, self.now = page or {}, win, screen, now
        self.by_n = {e.get("n"): e for e in self.page.get("elements", []) if isinstance(e, dict)}

    @property
    def ready(self) -> bool:
        return bool(self.win and self.page.get("viewport"))

    def why(self, n: int) -> str:
        e = self.by_n.get(n)
        if e is None:
            return f"element {n} is not on the page any more"
        if not e.get("box"):
            return f"element {n} has no box (hidden)"
        if self.ready and not _in_viewport(e["box"], self.page):
            return f"element {n} is scrolled out of view"
        return ""

    def _box(self, e: dict) -> Box | None:
        css = e.get("box")
        if not (self.ready and css) or len(css) < 4 or css[2] <= 0 or css[3] <= 0:
            return None
        if not _in_viewport(css, self.page):
            return None
        return css_to_box(css, self.page, self.win, self.screen, self.now())

    def box(self, n: int) -> Box | None:
        e = self.by_n.get(n)
        return self._box(e) if e else None

    def nd(self, n: int) -> str:
        return str((self.by_n.get(n) or {}).get("nd") or "")

    def named(self, text: str) -> list[Box]:
        """Visible elements matching `text`, best match first; ties in page order."""
        scored = []
        for i, e in enumerate(self.page.get("elements", [])):
            s = _score(text, e) if isinstance(e, dict) else 0.0
            b = self._box(e) if s else None
            if b is not None:
                scored.append((-s, i, b))
        return [b for _, _, b in sorted(scored, key=lambda t: (t[0], t[1]))]

    def elements(self) -> list[Box]:
        out = []
        for e in self.page.get("elements", []):
            b = self._box(e) if isinstance(e, dict) else None
            if b is not None:
                out.append(b)
        return out

    def labels(self) -> dict:
        return {f"n{e.get('n')}": e.get("name", "") for e in self.page.get("elements", []) if isinstance(e, dict)}

    def rebased(self, win: dict) -> "DomResolver":
        """The same page seen through a window that moved or resized (follows a browser window without a re-scan)."""
        return DomResolver(self.page, win, self.screen, self.now)


def with_stamp(b: Box, stamp: float) -> Box:
    return replace(b, stamp=stamp)
