"""Review pause: where the pointer and the highlight go while the countdown runs.

The pause rests the real cursor on the final control (Send, Submit, ...) and, on a web page, draws a ring around it
through the browser extension. Nothing here clicks, types or presses a key: it only looks and parks.

No import from nimbusd. Everything it touches arrives through an adapter (the Task, or a fake in tests):

    adapter.hands      Hands / _WinHands: .move(lx, ly), .moved (time.time() of our last motion), .dry
    adapter.screen     Screen: .x .y .w .h (layout points of the focused monitor)
    adapter.bridge     Bridge: .call(op, timeout=..., **kw), may be None or down
    adapter.page       last page state from the bridge ({"viewport": [w, h], "chrome": [dx, dy], "elements": [...]}) or None
    adapter.win        the VISIBLE browser window dict ({"id", "lat", "lsize"}) or None when the page is not on screen
    adapter.draw(d)    optional: show a drawing (the bar's overlay, same dict shape as Task.drawing) - the keyboard frame
    adapter.undraw(i)  optional: remove the drawing with this id (core wires it to emit("draw", {"clear": True, "id": i}))
    adapter.window_arg optional: dict of extra bridge kwargs naming the browser window ({"windowId": n})

Layout points are used throughout (the same units as Hands.move and Screen.to_layout); this module never scales
anything by DPI itself, the Target already arrives converted.
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from typing import Callable

from review_types import DEFAULT_SECONDS, Target

KINDS = ("pixel", "web", "keyboard", "command")
RING = 56                  # px side of the ring drawn around a pixel click point (box unknown)
FRAME_SHARE = 0.20         # keyboard sends: the bottom fifth of the window is the composer
OWN_MOVE_GRACE = 0.15      # s: a pointer move this close to Hands.moved is ours, not the user's
BRIDGE_WAIT = 0.9          # s: one bridge call must not eat the 1.2 s the whole begin() may take
CYAN = "#83e4fa"           # the design language's accent: no new hue
FRAME_ID, RING_ID = "review-frame", "review-ring"


@dataclass
class HoverResult:
    pointer: tuple[int, int] | None = None     # where the real cursor was parked (None: it was not moved)
    rect: tuple[int, int, int, int] | None = None   # layout points of the control, or the frame around it
    ring: bool = False                         # something was drawn (extension ring or bar overlay)
    note: str = ""


def norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", str(s or ""), flags=re.U).strip().casefold()


def same_name(want: str, have: str) -> bool:
    """Is this still the control we meant? "Send" matches "Send ▾" and "Send now"; "Send" never matches "Discard"."""
    a, b = norm(want), norm(have)
    if not a or not b:
        return True      # no name on one side: nothing to compare, so do not cancel on that
    return a == b or a in b or b in a


def _default_find_window(address: str = "") -> dict | None:
    import desktop
    ws = desktop.list_windows()
    if address:
        return next((w for w in ws if str(w.get("address")) == str(address)), None)
    return desktop.target_window(ws)


def _default_cursor() -> tuple[int, int] | None:
    import desktop
    c = desktop.hypr("cursorpos")
    return int(c["x"]), int(c["y"])


class Hover:
    def __init__(self, task, *, clock: Callable[[], float] = time.time,
                 find_window: Callable[[str], dict | None] | None = None,
                 cursor: Callable[[], tuple[int, int] | None] | None = None) -> None:
        self.task = task
        self.clock = clock
        self._find = find_window or _default_find_window
        self._cursor = cursor or _default_cursor
        self.target = Target()
        self.kind = "command"
        self.result = HoverResult()
        self.park: tuple[int, int] | None = None
        self._highlighted = False
        self._drawn: list[str] = []

    # ------------------------------------------------------------------ begin
    def begin(self, target: Target, kind: str = "pixel", seconds: float = DEFAULT_SECONDS) -> HoverResult:
        """Park the cursor and draw the ring. Never raises: a pause without a hover is still a pause."""
        self.release()
        self.target, self.kind, self.park = target, kind if kind in KINDS else "pixel", None
        try:
            res = {"pixel": self._pixel, "web": self._web, "keyboard": self._keyboard}.get(self.kind, self._command)(target, seconds)
        except Exception as e:  # noqa: BLE001
            res = HoverResult(note=f"no hover ({e})")
        self.result = res
        return res

    def _command(self, target: Target, seconds: float) -> HoverResult:
        return HoverResult(note="command: nothing to point at")

    def _pixel(self, t: Target, seconds: float) -> HoverResult:
        if t.x is None or t.y is None:
            return HoverResult(note="no position")
        half_w, half_h = (t.w / 2, t.h / 2) if t.w > 0 and t.h > 0 else (RING / 2, RING / 2)
        rect = (round(t.x - half_w), round(t.y - half_h), round(half_w * 2), round(half_h * 2))
        pointer = self._park((t.x, t.y))
        drawn = False
        if t.w > 0 and t.h > 0:
            drawn = self._draw_box(rect, RING_ID, seconds)
        else:
            drawn = self._draw_circle((t.x, t.y), RING / 2, RING_ID, seconds)
        return HoverResult(pointer, rect, drawn, "pointer parked" if pointer else "pointer not moved")

    def _web(self, t: Target, seconds: float) -> HoverResult:
        win, bridge = self.task.win, self._bridge()
        visible = bool(win) and (not t.window or str(win.get("id")) == str(t.window))
        info = None
        if bridge is not None and (t.element_n or t.selector):
            try:
                kw = {"n": t.element_n, "selector": t.selector, "seconds": seconds,
                      "label": "Nimbus is about to click this", "timeout": BRIDGE_WAIT, **self._window_kw()}
                info = bridge.call("highlight", **kw)
                self._highlighted = bool(info and info.get("exists"))
            except Exception:  # noqa: BLE001
                info = None
        ring = self._highlighted
        x, y = t.x, t.y
        rect = None
        if info and info.get("exists") and info.get("rect"):
            rect = self._css_rect_to_layout(info["rect"], info.get("viewport"))
            if (x is None or y is None) and rect:
                x, y = rect[0] + rect[2] // 2, rect[1] + rect[3] // 2
        if rect is None and x is not None and y is not None:
            rect = (round(x - max(t.w, RING) / 2), round(y - max(t.h, RING) / 2), max(t.w, RING), max(t.h, RING))
        if not visible:
            # the page is on another workspace, minimised or in a background window: moving the cursor would point at
            # something else on screen, so only the extension ring runs
            return HoverResult(None, rect, ring, "in the background tab" if ring else "page not on screen")
        pointer = self._park((x, y)) if x is not None and y is not None else None
        note = "pointer parked" if pointer else "pointer not moved"
        return HoverResult(pointer, rect, ring, note + (" + page ring" if ring else ""))

    def _keyboard(self, t: Target, seconds: float) -> HoverResult:
        """No button to rest on: frame the composer (bottom fifth of the window), do not move the cursor."""
        w = self._window_for(t)
        if not w:
            return HoverResult(note="no window rect: pill only")
        x, y, ww, hh = self._clamp(self._window_rect(w))   # a window hanging off the monitor: frame the part on it
        if ww <= 0 or hh <= 0:
            return HoverResult(note="no window rect: pill only")
        fh = max(1, round(hh * FRAME_SHARE))
        rect = (x, y + hh - fh, ww, fh)
        drawn = self._draw_box(rect, FRAME_ID, seconds)
        return HoverResult(None, rect, drawn, "composer frame" if drawn else "composer frame unavailable")

    # ------------------------------------------------------------------ pointer
    def _park(self, xy: tuple[float, float]) -> tuple[int, int] | None:
        hands = self.task.hands
        if hands is None or getattr(hands, "dry", False):
            return None
        x, y = round(xy[0]), round(xy[1])
        try:
            hands.move(x, y)
        except Exception:  # noqa: BLE001
            return None
        self.park = (x, y)
        return self.park

    def moved_away(self, tol_px: int = 24) -> bool:
        """Is the real cursor farther than tol from where we parked it? Our own motion never counts."""
        if self.park is None:
            return False
        hands = self.task.hands
        if self.clock() - float(getattr(hands, "moved", 0.0) or 0.0) < OWN_MOVE_GRACE:
            return False
        try:
            pos = self._cursor()
        except Exception:  # noqa: BLE001
            return False
        if not pos:
            return False
        return math.hypot(pos[0] - self.park[0], pos[1] - self.park[1]) > tol_px

    # ------------------------------------------------------------------ verify
    def verify(self) -> bool:
        """Is the control still there with the same name (and the same window)? False means target_lost."""
        try:
            if self.kind == "web":
                return self._verify_web()
            if self.kind in ("pixel", "keyboard") and self.target.window:
                return self._find(self.target.window) is not None
        except Exception:  # noqa: BLE001
            return self.kind not in ("web",)   # a window lookup that fails says nothing; a page we cannot read is not safe
        return True

    def _verify_web(self) -> bool:
        t = self.target
        win = self.task.win
        if t.window and win and str(win.get("id")) != str(t.window):
            return False
        if not (t.element_n or t.selector):
            return True
        bridge = self._bridge()
        if bridge is None:
            return False
        r = bridge.call("probe", n=t.element_n, selector=t.selector, timeout=BRIDGE_WAIT, **self._window_kw())
        if not r or not r.get("exists") or r.get("disabled"):
            return False
        return same_name(t.name, r.get("name", ""))

    # ------------------------------------------------------------------ release
    def release(self) -> None:
        """Take the ring and frames away. The pointer stays where it is."""
        if self._highlighted:
            self._highlighted = False
            try:
                self._bridge().call("unhighlight", timeout=BRIDGE_WAIT, **self._window_kw())
            except Exception:  # noqa: BLE001
                pass
        for i in self._drawn:
            try:
                undraw = getattr(self.task, "undraw", None)
                if undraw:
                    undraw(i)
                elif getattr(self.task, "draw", None):
                    self.task.draw({"clear": True, "id": i})
            except Exception:  # noqa: BLE001
                pass
        self._drawn = []

    # ------------------------------------------------------------------ helpers
    def _bridge(self):
        return getattr(self.task, "bridge", None)

    def _window_kw(self) -> dict:
        f = getattr(self.task, "window_arg", None)
        try:
            return dict(f()) if callable(f) else dict(f or {})
        except Exception:  # noqa: BLE001
            return {}

    def _window_for(self, t: Target) -> dict | None:
        win = getattr(self.task, "win", None)
        if win and (not t.window or str(win.get("id")) == str(t.window)):
            return win
        try:
            return self._find(t.window)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _window_rect(w: dict) -> tuple[int, int, int, int]:
        at = w.get("lat") or w.get("at") or (0, 0)
        size = w.get("lsize") or w.get("size") or (0, 0)
        return int(at[0]), int(at[1]), int(size[0]), int(size[1])

    def _clamp(self, r: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        sc = self.task.screen
        x0, y0 = max(r[0], sc.x), max(r[1], sc.y)
        x1, y1 = min(r[0] + r[2], sc.x + sc.w), min(r[1] + r[3], sc.y + sc.h)
        return x0, y0, max(0, x1 - x0), max(0, y1 - y0)

    def _css_rect_to_layout(self, box, viewport) -> tuple[int, int, int, int] | None:
        """A page rectangle (CSS px, viewport relative) in layout points: the same maths as Task.point()."""
        w, page = self.task.win, self.task.page or {}
        try:
            vw, vh = viewport or page["viewport"]
            if not w:
                return None
            side = max(0, (page.get("chrome") or [0, 0])[0])
            f = w["lsize"][0] / max(1, vw + side)
            top = w["lat"][1] + w["lsize"][1] - vh * f
            return (round(w["lat"][0] + box[0] * f), round(top + box[1] * f), round(box[2] * f), round(box[3] * f))
        except (KeyError, TypeError, ValueError, IndexError):
            return None

    # drawings go to the bar's overlay in points relative to the monitor, same shape as Task.drawing()
    def _draw(self, d: dict) -> bool:
        draw = getattr(self.task, "draw", None)
        if not callable(draw):
            return False
        draw(d)
        self._drawn.append(d["id"])
        return True

    def _base(self, shape: str, did: str, seconds: float) -> dict:
        return {"shape": shape, "color": CYAN, "width": 4, "seconds": max(1.0, float(seconds)) + 1.0, "id": did}

    def _draw_box(self, rect, did: str, seconds: float) -> bool:
        sc = self.task.screen
        d = self._base("box", did, seconds)
        d.update(at=[rect[0] - sc.x, rect[1] - sc.y], size2=[rect[2], rect[3]], fill=False)
        return self._draw(d)

    def _draw_circle(self, xy, r: float, did: str, seconds: float) -> bool:
        sc = self.task.screen
        d = self._base("circle", did, seconds)
        d.update(at=[round(xy[0]) - sc.x, round(xy[1]) - sc.y], r=round(r))
        return self._draw(d)
