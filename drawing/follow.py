"""Live following: an annotation stays attached while the page scrolls or the window moves.

FollowTracker sits next to a DrawEngine and is fed three ways:
  * compositor events (Hyprland socket2 lines)      -> window move / focus / workspace / close
  * browser pushes {"ev":"scroll"|"resize"|"layout"} -> re-ask the extension for the tagged elements' boxes
  * poll() every ~300 ms as the fallback            -> re-resolve a11y marks, compare window boxes

Providers are plain callables (see FollowSources) so tests drive it without a desktop.
Vanished or out-of-viewport targets fade out and are dropped (never left floating where the target used to be).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, replace
from typing import Callable

from .engine import DrawEngine
from .geometry import Box
from .store import Drawing

EPS = 0.75            # layout points: smaller moves are ignored (no jitter)
MARK_EVERY = 0.6      # seconds between a11y re-resolves
POLL_S = 0.3
MAX_HZ = 30


@dataclass
class FollowSources:
    window_box: Callable[[str], Box | None] | None = None          # address -> current window box (None: gone)
    active_window: Callable[[], str] | None = None
    workspace_of: Callable[[str], str] | None = None
    dom_boxes: Callable[[list[str]], dict[str, Box | None]] | None = None   # nd ids -> boxes (None: gone / off viewport)
    mark_box: Callable[[str], Box | None] | None = None


def parse_hypr_event(line: str) -> tuple[str, list[str]]:
    """'movewindowv2>>80a1b2,2,web' -> ('movewindowv2', ['80a1b2', '2', 'web'])."""
    name, _, rest = line.strip().partition(">>")
    return name, rest.split(",") if rest else []


class FollowTracker:
    def __init__(self, engine: DrawEngine, src: FollowSources, now: Callable[[], float] = time.time):
        self.eng = engine
        self.src = src
        self.now = now
        self._last_mark = 0.0
        self._last_emit: dict[str, float] = {}
        self.focused = ""

    # ---- moving things
    def _shift(self, d: Drawing, dx: float, dy: float) -> None:
        if abs(dx) < EPS and abs(dy) < EPS:
            return
        if d.at:
            d.at = replace(d.at, box=d.at.box.moved(dx, dy), window_box=d.at.window_box.moved(dx, dy) if d.at.window_box else None)
        if d.to:
            d.to = replace(d.to, box=d.to.box.moved(dx, dy))
        if d.shape == "ink" and d.spec.get("points"):
            pass   # px points are screenshot px: handled by re-render below via shift
        sh = d.spec.get("shift")
        if d.shape == "ink":
            d.spec["shift"] = [(sh or [0, 0])[0] + dx, (sh or [0, 0])[1] + dy]
        self.eng.reflow(d)

    def _drop(self, d: Drawing) -> None:
        self.eng.store.remove(d.id)
        self.eng.emit("draw2", {"op": "remove", "id": d.id, "fade": True})

    def window_moved(self, addr: str) -> int:
        """A window moved or resized: shift every drawing anchored in it by the delta."""
        nb = self.src.window_box(addr) if self.src.window_box else None
        n = 0
        for d in list(self.eng.store.items.values()):
            if d.window != addr or d.at is None or d.at.window_box is None or d.state != "visible" \
                    or not d.spec.get("follow", True):
                continue
            if nb is None:
                continue
            ob = d.at.window_box
            if abs(nb.x - ob.x) < EPS and abs(nb.y - ob.y) < EPS and abs(nb.w - ob.w) < EPS and abs(nb.h - ob.h) < EPS:
                continue
            self._shift(d, nb.x - ob.x, nb.y - ob.y)
            if d.at:
                d.at = replace(d.at, window_box=nb)
            n += 1
        return n

    def window_event(self, line: str) -> None:
        """One Hyprland socket2 line."""
        name, a = parse_hypr_event(line)
        st = self.eng.store
        if name == "movewindowv2" and a:
            if self.window_moved(a[0]) == 0 and len(a) > 1:
                pass
            ws = a[1] if len(a) > 1 else ""
            if ws:   # moved to another workspace: hide (not delete); it comes back if it returns within the grace
                for d in st.hide_window(a[0], "workspace", self.now()):
                    self.eng.emit("draw2", {"op": "hide", "id": d.id})
        elif name == "activewindowv2" and a:
            prev, self.focused = self.focused, a[0]
            if prev and prev != self.focused:
                for d in st.hide_window(prev, "window", self.now()):
                    self.eng.emit("draw2", {"op": "hide", "id": d.id})
            for d in st.restore_window(self.focused, self.now()):
                self.eng.reflow(d)
        elif name == "closewindow" and a:
            for d in [x for x in st.items.values() if x.window == a[0]]:
                self._drop(d)
        elif name in ("workspacev2", "workspace"):
            self.poll(force=True)

    # ---- browser
    def dom_event(self, ev: dict) -> int:
        """The extension pushed scroll / resize / layout (rate limited to MAX_HZ): refresh tagged elements."""
        t = self.now()
        if t - self._last_emit.get("dom", 0.0) < 1.0 / MAX_HZ:
            return 0
        self._last_emit["dom"] = t
        return self._refresh_dom()

    def _refresh_dom(self) -> int:
        if not self.src.dom_boxes:
            return 0
        ds = [d for d in self.eng.store.items.values() if d.at and d.at.nd and d.state == "visible" and d.spec.get("follow", True)]
        if not ds:
            return 0
        boxes = self.src.dom_boxes(sorted({d.at.nd for d in ds}))
        n = 0
        for d in ds:
            b = boxes.get(d.at.nd)
            if b is None:  # vanished or scrolled out of the viewport
                self._drop(d)
                n += 1
                continue
            ob = d.at.box
            if abs(b.x - ob.x) < EPS and abs(b.y - ob.y) < EPS and abs(b.w - ob.w) < EPS and abs(b.h - ob.h) < EPS:
                continue
            dx, dy = b.x - ob.x, b.y - ob.y
            d.at = replace(d.at, box=replace(b, source="dom", stamp=self.now()))
            if d.to and not d.to.nd:
                d.to = replace(d.to, box=d.to.box.moved(dx, dy))
            self.eng.reflow(d)
            n += 1
        return n

    # ---- the fallback
    def poll(self, force: bool = False) -> int:
        t = self.now()
        n = 0
        for addr in {d.window for d in self.eng.store.items.values() if d.window and d.state == "visible"}:
            if self.src.window_box and self.src.window_box(addr) is None:
                for d in [x for x in self.eng.store.items.values() if x.window == addr]:
                    self._drop(d)
                    n += 1
            else:
                n += self.window_moved(addr)
        n += self._refresh_dom()
        if self.src.mark_box and (force or t - self._last_mark >= MARK_EVERY):
            self._last_mark = t
            for d in list(self.eng.store.items.values()):
                if d.at and d.at.ref and d.at.kind == "mark" and d.state == "visible":
                    b = self.src.mark_box(d.at.ref)
                    if b is None:
                        self._drop(d)
                        n += 1
                    elif abs(b.x - d.at.box.x) >= EPS or abs(b.y - d.at.box.y) >= EPS:
                        d.at = replace(d.at, box=replace(b, source="a11y", stamp=t))
                        self.eng.reflow(d)
                        n += 1
        self.eng.tick(t)
        return n
