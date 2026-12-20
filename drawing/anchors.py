"""Anchor resolution: turn "the Save button" into a real box instead of a guessed pixel.

Order: DOM element (extension numbers), a11y control (AT-SPI / UIA mark), window, OCR word box, then raw px.
A px the model also gave within SNAP_PX of a real box snaps to that box. An unresolvable target raises Unresolved
(the action result becomes {"ok": false, "why": ...}); nothing is ever drawn at 0,0 and off-image px are rejected.

All providers are plain callables, so the daemon plugs in its bridge / marks / OCR and tests plug in fakes.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable

from .geometry import Box, ShotMap
from .resolve_ocr import OCR_MIN_CONF, OCR_MIN_SCORE, Word, _norm, label_core, match_words  # noqa: F401

SNAP_PX = 40.0
SNAP_SHAPES = {"circle", "ellipse", "box", "rbox", "underline", "highlight", "badge", "spotlight", "blur", "callout",
               "label"}


class Unresolved(Exception):
    """The target could not be found. `why` goes back to the model."""

    def __init__(self, why: str, anchor: dict | None = None):
        super().__init__(why)
        self.why = why
        self.anchor = anchor or {}


@dataclass
class Resolved:
    box: Box
    kind: str                      # n | mark | win | text | px
    snapped: bool = False
    rel: tuple[float, float] = (0.5, 0.5)   # where inside the box the model pointed (fractions)
    window: str = ""               # address of the window the box sits in (for following)
    window_box: Box | None = None
    label: str = ""                # the element's name, for the model's context line
    nd: str = ""                   # stable DOM id (data-nd) so following survives page renumbering
    ref: str = ""                  # mark id / text, to re-resolve a native control while following

    @property
    def point(self) -> tuple[float, float]:
        return self.box.x + self.rel[0] * self.box.w, self.box.y + self.rel[1] * self.box.h


@dataclass
class Sources:
    """What the resolver can ask for. Every provider is optional; a missing one just means that kind is unavailable."""
    shot: ShotMap
    dom: Callable[[int], Box | None] | None = None              # element number -> box (layout points)
    marks: Callable[[str], Box | None] | None = None            # mark id -> box
    dom_id: Callable[[int], str | None] | None = None           # element number -> stable data-nd id
    dom_by_id: Callable[[str], Box | None] | None = None        # stable id -> box (None: gone or out of viewport)
    named: Callable[[str], list[Box]] | None = None             # DOM / a11y elements whose name matches text
    windows: Callable[[str], Box | None] | None = None          # "active" | address -> window box
    window_at: Callable[[float, float], tuple[str, Box] | None] | None = None   # layout point -> (address, box)
    window_addr: Callable[[str], str] | None = None             # "active" | class/title word | address -> the real address
    words: Callable[[], list[Word]] | None = None               # OCR word boxes (layout points)
    elements: Callable[[], list[Box]] | None = None             # every known element box, for snapping
    labels: dict = field(default_factory=dict)                  # id -> element name, for context lines
    now: Callable[[], float] = time.time


def snap(px: tuple[float, float], boxes: list[Box], limit: float = SNAP_PX) -> Box | None:
    """The real box a guessed point means: the smallest one containing it, else the nearest within `limit`.
    A nearby small control beats a huge container (pane, window) that merely happens to hold the point."""
    ok = [b for b in boxes if b.w > 2 and b.h > 2]
    inside = [b for b in ok if b.contains(*px)]
    near = [(b.distance(*px), b) for b in ok if not b.contains(*px) and b.distance(*px) <= limit]
    best_in = min(inside, key=lambda b: b.w * b.h) if inside else None
    best_near = min(near, key=lambda t: (t[0], t[1].w * t[1].h))[1] if near else None
    if best_in is not None and best_near is not None and best_in.w * best_in.h > 20 * best_near.w * best_near.h:
        return best_near
    return best_in or best_near


def _with_window(r: Resolved, src: Sources) -> Resolved:
    if src.window_at and not r.window:
        try:
            hit = src.window_at(r.box.cx, r.box.cy)
        except Exception:  # noqa: BLE001
            hit = None
        if hit:
            r.window, r.window_box = hit[0], hit[1]
    return r


def _real_address(which, box: Box, src: Sources) -> str:
    """The compositor address of the window a {"win": ...} anchor named. Following asks the compositor about this
    address, so it must be the real one: "active" or a class word is not an address, and following it would find no
    such window, count two misses and drop the drawing a second after it appeared."""
    addr = ""
    if src.window_addr:
        try:
            addr = src.window_addr(str(which)) or ""
        except Exception:  # noqa: BLE001
            addr = ""
    if not addr and re.fullmatch(r"(?:0x)?[0-9a-fA-F]{6,}", str(which).strip()):
        addr = str(which).strip()
    if not addr and src.window_at:
        try:
            hit = src.window_at(box.cx, box.cy)
        except Exception:  # noqa: BLE001
            hit = None
        if hit and abs(hit[1].x - box.x) < 1 and abs(hit[1].y - box.y) < 1 and abs(hit[1].w - box.w) < 1:
            addr = hit[0]
    return addr


def _stamped(b: Box, src: Sources, source: str) -> Box:
    from dataclasses import replace
    return replace(b, source=source, stamp=src.now(), screen=b.screen or src.shot.name)


def resolve(anchor: dict, src: Sources, shape: str = "") -> Resolved:
    """One anchor -> Resolved. Named kinds win over a px the model also gave; when the name is not found and the
    model also gave a px, that px is used (before this the whole draw failed and nothing appeared on screen)."""
    try:
        return _resolve(anchor, src, shape)
    except Unresolved as e:
        if "px" in anchor and any(k in anchor for k in ("n", "mark", "win", "text")):
            return _resolve({k: v for k, v in anchor.items() if k in ("px", "wh")}, src, shape)
        raise e


def _resolve(anchor: dict, src: Sources, shape: str = "") -> Resolved:
    if "n" in anchor:
        b = src.dom(anchor["n"]) if src.dom else None
        if b is None:
            raise Unresolved(f"element {anchor['n']} is not on the page any more (target not found)", anchor)
        nd = (src.dom_id(anchor["n"]) if src.dom_id else None) or ""
        return _with_window(Resolved(_stamped(b, src, "dom"), "n", label=src.labels.get(f"n{anchor['n']}", ""), nd=nd), src)
    if "mark" in anchor:
        b = src.marks(anchor["mark"]) if src.marks else None
        if b is None:
            raise Unresolved(f"mark {anchor['mark']} not found (target not found)", anchor)
        return _with_window(Resolved(_stamped(b, src, "a11y"), "mark", label=src.labels.get(anchor["mark"], ""),
                                     ref=anchor["mark"]), src)
    if "win" in anchor:
        b = src.windows(anchor["win"]) if src.windows else None
        if b is None:
            raise Unresolved(f"window {anchor['win']} not found (target not found)", anchor)
        return Resolved(_stamped(b, src, "win"), "win", window=_real_address(anchor["win"], b, src), window_box=b)
    if "text" in anchor:
        q = anchor["text"]
        near_px = anchor.get("near")
        near = None
        if near_px is not None:
            try:
                near = src.shot.point(*near_px)
            except ValueError as e:
                raise Unresolved(str(e), anchor) from None
        core = label_core(q)
        for qq in ((q, core) if core != q else (q,)):
            found = src.named(qq) if src.named else []
            if found:
                if near:
                    found = sorted(found, key=lambda b: (b.cx - near[0]) ** 2 + (b.cy - near[1]) ** 2)
                b = found[min(anchor.get("nth", 1), len(found)) - 1]
                return _with_window(Resolved(_stamped(b, src, "a11y" if b.source != "dom" else "dom"), "text", label=q), src)
            b = match_words(qq, src.words() if src.words else [], near, anchor.get("nth", 1))
            if b is not None:
                return _with_window(Resolved(_stamped(b, src, "ocr"), "text", label=q), src)
        how = "" if src.words else (" (text search on the screen is not available here, it needs the tesseract OCR program: "
                                    "use px [x,y] or rect [x,y,w,h] from the screenshot)")
        raise Unresolved(f"text \"{q}\" not found on screen (target not found){how}", anchor)
    if "px" in anchor:
        px, py = anchor["px"]
        wh = anchor.get("wh")
        try:
            if wh and (wh[0] > 0 and wh[1] > 0):
                parts = src.shot.rect(px, py, wh[0], wh[1])
                return _with_window(Resolved(_stamped(parts[0], src, "px"), "px"), src)
            lx, ly = src.shot.point(px, py)
        except ValueError as e:
            raise Unresolved(str(e), anchor) from None
        if shape in SNAP_SHAPES and src.elements and not wh:
            try:
                boxes = src.elements()
            except Exception:  # noqa: BLE001
                boxes = []
            cap = 0.15 * src.shot.w * src.shot.h      # a pane or window is not what a guessed point means
            hit = snap((lx, ly), [b for b in boxes if b.w * b.h <= cap])
            if hit is not None:
                rel = ((lx - hit.x) / hit.w, (ly - hit.y) / hit.h)
                return _with_window(Resolved(_stamped(hit, src, hit.source if hit.source != "px" else "a11y"), "px", True,
                                             (min(max(rel[0], 0), 1), min(max(rel[1], 0), 1))), src)
        return _with_window(Resolved(Box(lx, ly, 0, 0, src.shot.name, "px", src.now()), "px"), src)
    raise Unresolved("no usable target", anchor)


def pieces(anchor: dict, src: Sources) -> list[Box]:
    """For a px rectangle on an ultrawide that crosses the half divider: one box per half (server-side seam split)."""
    px = anchor.get("px")
    wh = anchor.get("wh")
    if px and wh and wh[0] > 0 and wh[1] > 0:
        try:
            return src.shot.rect(px[0], px[1], wh[0], wh[1])
        except ValueError:
            return []
    return []


def compose(shot: ShotMap, dom=None, a11y=None, ocr=None, win=None, now: Callable[[], float] = time.time) -> Sources:
    """Sources from the resolver classes (resolve_dom / resolve_a11y / resolve_ocr / resolve_win), in the order
    DOM, a11y, OCR, px. Any of them may be None."""
    src = Sources(shot=shot, now=now)
    if dom is not None and dom.ready:
        src.dom, src.dom_id = dom.box, (lambda n: dom.nd(n) or None)
    if a11y is not None:
        src.marks = a11y.box
    parts = [p.named for p in (dom if dom is not None and dom.ready else None, a11y) if p is not None]
    if parts:
        src.named = lambda t: [b for f in parts for b in f(t)]
    if win is not None:
        src.windows, src.window_at, src.window_addr = win.box, win.at, win.address
    if ocr is not None:
        src.words = ocr.words

    def elements() -> list[Box]:
        out: list[Box] = []
        if dom is not None and dom.ready:
            out += dom.elements()
        if a11y is not None:
            out += a11y.elements()
        return out
    src.elements = elements
    src.labels = {**(dom.labels() if dom is not None else {}), **(a11y.labels() if a11y is not None else {})}
    return src
