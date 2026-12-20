"""Live following: an annotation stays attached while the page scrolls or the window moves.

FollowTracker sits next to a DrawEngine and is fed three ways:
  * compositor events (win_events.WindowEvent / Hyprland socket2 lines) -> window move / focus / workspace / close
  * browser pushes {"draw_ev": "scroll"|"resize"|"layout"} (<= 30 Hz)    -> re-ask the extension for the tagged boxes
  * poll() every ~300 ms as the fallback                                 -> re-resolve a11y marks, compare window boxes

Rules:
  * A target that scrolled out of the viewport (or whose element is gone) fades out and is dropped, never left
    floating where the target used to be.
  * A workspace change or a window that now covers the drawing hides it; it returns when the window does, within the
    store's grace (10 s), at the window's CURRENT position (a window moved while the drawing was hidden still lines up).
  * A closed window drops its drawings. The poll needs two misses in a row, so one failed `hyprctl clients` is not
    mistaken for a closed window.
Providers are plain callables (see FollowSources) so tests drive it without a desktop.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from typing import Callable

from .engine import DrawEngine
from .geometry import Box
from .store import GRACE_S, HIDDEN, VISIBLE, Drawing
from .win_events import WindowEvent, hypr_event, norm_addr, parse_hypr_line as parse_hypr_event  # noqa: F401  (re-exported)

EPS = 0.75            # layout points: smaller moves are ignored (no jitter)
MARK_EVERY = 0.6      # seconds between a11y re-resolves
POLL_S = 0.3
MAX_HZ = 30
MISSES = 2            # consecutive polls a window / mark must be missing before it counts as closed

REASONS_BACK = ("window", "workspace")   # hide reasons that end when the window is back


@dataclass
class FollowSources:
    window_box: Callable[[str], Box | None] | None = None          # address -> current window box (None: gone)
    active_window: Callable[[], str] | None = None
    workspace_of: Callable[[str], str] | None = None
    dom_boxes: Callable[[list[str]], dict[str, Box | None]] | None = None   # nd ids -> boxes (None: gone / off viewport)
    mark_box: Callable[[str], Box | None] | None = None
    active_workspace: Callable[[], str] | None = None


def _same(a: Box, b: Box) -> bool:
    return abs(a.x - b.x) < EPS and abs(a.y - b.y) < EPS and abs(a.w - b.w) < EPS and abs(a.h - b.h) < EPS


def _is_addr(a: str) -> bool:
    return bool(re.fullmatch(r"0x[0-9a-f]+", a or ""))


def _overlap(a: Box, b: Box) -> bool:
    return a.x < b.x2 and b.x < a.x2 and a.y < b.y2 and b.y < a.y2


class FollowTracker:
    def __init__(self, engine: DrawEngine, src: FollowSources, now: Callable[[], float] = time.time):
        self.eng = engine
        self.src = src
        self.now = now
        self._last_mark = 0.0
        self._last_emit: dict[str, float] = {}
        self._gone: dict[str, int] = {}         # window / mark key -> consecutive misses
        self.focused = ""
        self.workspace = ""

    # ---- helpers
    def _all(self) -> list[Drawing]:
        return list(self.eng.store.items.values())

    def _of_window(self, addr: str) -> list[Drawing]:
        a = norm_addr(addr)
        return [d for d in self._all() if a and norm_addr(d.window) == a]

    def _drop(self, d: Drawing) -> None:
        self.eng.store.remove(d.id)
        self.eng.emit("draw2", {"op": "remove", "id": d.id, "fade": True})

    def _hide(self, d: Drawing, reason: str) -> None:
        if d.state != VISIBLE:
            return
        d.state, d.hidden_at, d.hidden_reason = HIDDEN, self.now(), reason
        self.eng.emit("draw2", {"op": "hide", "id": d.id})

    def _show(self, d: Drawing) -> None:
        d.state, d.hidden_reason = VISIBLE, ""
        self.eng.reflow(d)

    def _shift(self, d: Drawing, dx: float, dy: float) -> None:
        if d.at:
            d.at = replace(d.at, box=d.at.box.moved(dx, dy))
        if d.to and not d.to.nd:
            d.to = replace(d.to, box=d.to.box.moved(dx, dy))
        if d.shape == "ink":
            sh = d.spec.get("shift") or [0, 0]
            d.spec["shift"] = [sh[0] + dx, sh[1] + dy]

    def _hide_window(self, addr: str, reason: str) -> int:
        n = 0
        for d in self._of_window(addr):
            if d.state == VISIBLE:
                self._hide(d, reason)
                n += 1
        return n

    def _restore_window(self, addr: str, reasons=REASONS_BACK) -> int:
        """Bring back what was hidden for this window within the grace, lined up with where the window is now."""
        self.window_moved(addr)
        n = 0
        for d in self._of_window(addr):
            if d.state == HIDDEN and d.hidden_reason in reasons and self.now() - d.hidden_at <= GRACE_S:
                self._show(d)
                n += 1
        return n

    # ---- windows
    def window_moved(self, addr: str) -> int:
        """A window moved or resized: shift every drawing anchored in it by the delta (hidden ones too, silently)."""
        a = norm_addr(addr)
        nb = self.src.window_box(a) if self.src.window_box else None
        if nb is None:
            return 0
        n = 0
        for d in self._of_window(a):
            if d.at is None or d.at.window_box is None or not d.spec.get("follow", True):
                continue
            ob = d.at.window_box
            if _same(nb, ob):
                continue
            self._shift(d, nb.x - ob.x, nb.y - ob.y)
            d.at = replace(d.at, window_box=nb)
            if d.state == VISIBLE:
                self.eng.reflow(d)
            n += 1
        return n

    def window_event(self, line: str) -> None:
        """One Hyprland socket2 line."""
        ev = hypr_event(line)
        if ev is not None:
            self.on_window(ev)

    def on_window(self, ev: WindowEvent) -> None:
        a = ev.addr
        if ev.kind == "move":
            self.window_moved(a)
            if ev.workspace and self.workspace:
                if ev.workspace != self.workspace:
                    self._hide_window(a, "workspace")
                else:
                    self._restore_window(a, ("workspace",))
            elif ev.workspace and not self.workspace:
                # active workspace unknown: moved away is the common case, and the grace forgives a wrong guess
                aw = self.src.active_workspace() if self.src.active_workspace else ""
                if aw and ev.workspace != aw:
                    self._hide_window(a, "workspace")
        elif ev.kind == "focus":
            self._focus(a)
        elif ev.kind == "close":
            for d in self._of_window(a):
                self._drop(d)
        elif ev.kind == "minimize":
            self._hide_window(a, "window")
        elif ev.kind == "restore":
            self._restore_window(a)
        elif ev.kind == "workspace":
            self._workspace(ev.workspace)

    def _focus(self, addr: str) -> None:
        if not addr:                       # focus left every window (desktop, a layer surface): nothing is covered
            return
        self.focused = addr
        nb = self.src.window_box(addr) if self.src.window_box else None
        for d in self._all():
            if d.state != VISIBLE or not d.window or norm_addr(d.window) == addr:
                continue
            if nb is None or d.at is None or d.at.window_box is None or _overlap(nb, d.at.window_box):
                self._hide(d, "window")      # the newly focused window may cover it
        self._restore_window(addr, ("window",))

    def _workspace(self, ws: str) -> None:
        if ws:
            self.workspace = ws
        of = self.src.workspace_of
        for d in self._all():
            if not d.window:
                continue
            if of:
                w = of(norm_addr(d.window))
                if w is None or w == "":
                    continue
                if w != ws and d.state == VISIBLE:
                    self._hide(d, "workspace")
            elif d.state == VISIBLE:
                self._hide(d, "workspace")     # no way to ask: hide, and the next switch back restores
        # restore what lives on the workspace now shown
        for addr in {norm_addr(d.window) for d in self._all() if d.state == HIDDEN and d.hidden_reason == "workspace"}:
            on_now = (of(addr) == ws) if of else True
            if on_now:
                self._restore_window(addr, ("workspace",))

    # ---- browser
    def dom_event(self, ev: dict | None = None) -> int:
        """The extension pushed scroll / resize / layout (rate limited to MAX_HZ): refresh tagged elements."""
        t = self.now()
        if t - self._last_emit.get("dom", 0.0) < 1.0 / MAX_HZ:
            return 0       # the 300 ms poll refreshes too, so a skipped frame at the end of a scroll is caught
        self._last_emit["dom"] = t
        return self._refresh_dom()

    def _refresh_dom(self) -> int:
        if not self.src.dom_boxes:
            return 0
        ds = [d for d in self._all() if d.at and (d.at.nd or (d.to and d.to.nd)) and d.spec.get("follow", True)
              and d.state == VISIBLE]
        if not ds:
            return 0
        ids = sorted({x for d in ds for x in ((d.at.nd if d.at else ""), (d.to.nd if d.to else "")) if x})
        boxes = self.src.dom_boxes(ids)
        t = self.now()
        n = 0
        for d in ds:
            b = boxes.get(d.at.nd) if d.at.nd else d.at.box
            if b is None:                          # vanished, or scrolled out of the viewport
                self._drop(d)
                n += 1
                continue
            changed = False
            ob = d.at.box
            if d.at.nd and not _same(b, ob):
                dx, dy = b.x - ob.x, b.y - ob.y
                d.at = replace(d.at, box=replace(b, source="dom", stamp=t))
                if d.to and not d.to.nd:
                    d.to = replace(d.to, box=d.to.box.moved(dx, dy))
                changed = True
            if d.to and d.to.nd:
                tb = boxes.get(d.to.nd)
                if tb is not None and not _same(tb, d.to.box):
                    d.to = replace(d.to, box=replace(tb, source="dom", stamp=t))
                    changed = True
            if changed:
                self.eng.reflow(d)
                n += 1
        return n

    # ---- the fallback
    def _poll_restore(self) -> None:
        act = norm_addr(self.src.active_window()) if self.src.active_window else self.focused
        aw = self.src.active_workspace() if self.src.active_workspace else self.workspace
        if aw:
            self.workspace = aw
        for addr in {norm_addr(d.window) for d in self._all() if d.state == HIDDEN and d.hidden_reason in REASONS_BACK}:
            ds = [d for d in self._of_window(addr) if d.state == HIDDEN]
            if not ds:
                continue
            if ds[0].hidden_reason == "window" and act == addr:
                self._restore_window(addr, ("window",))
            elif ds[0].hidden_reason == "workspace" and aw and self.src.workspace_of and self.src.workspace_of(addr) == aw:
                self._restore_window(addr, ("workspace",))

    def poll(self, force: bool = False) -> int:
        t = self.now()
        n = 0
        self._poll_restore()
        for addr in {norm_addr(d.window) for d in self._all() if d.window}:
            if not _is_addr(addr):      # not a compositor address (a class word, "active"): nothing to ask about
                continue
            if self.src.window_box and self.src.window_box(addr) is None:
                c = self._gone[addr] = self._gone.get(addr, 0) + 1
                if c >= MISSES:
                    for d in self._of_window(addr):
                        self._drop(d)
                        n += 1
                    self._gone.pop(addr, None)
            else:
                self._gone.pop(addr, None)
                n += self.window_moved(addr)
        n += self._refresh_dom()
        if self.src.mark_box and (force or t - self._last_mark >= MARK_EVERY):
            self._last_mark = t
            for d in self._all():
                if d.at and d.at.ref and d.at.kind == "mark" and d.state == VISIBLE:
                    b = self.src.mark_box(d.at.ref)
                    key = "m:" + d.id
                    if b is None:
                        c = self._gone[key] = self._gone.get(key, 0) + 1
                        if c >= MISSES:
                            self._drop(d)
                            self._gone.pop(key, None)
                            n += 1
                        continue
                    self._gone.pop(key, None)
                    if abs(b.x - d.at.box.x) >= EPS or abs(b.y - d.at.box.y) >= EPS:
                        d.at = replace(d.at, box=replace(b, source="a11y", stamp=t))
                        self.eng.reflow(d)
                        n += 1
        self.eng.tick(t)
        return n
