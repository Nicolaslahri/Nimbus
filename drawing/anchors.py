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
from difflib import SequenceMatcher
from typing import Callable

from .geometry import Box, ShotMap

SNAP_PX = 40.0
OCR_MIN_CONF = 0.6
OCR_MIN_SCORE = 0.6
SNAP_SHAPES = {"circle", "ellipse", "box", "rbox", "underline", "highlight", "badge", "spotlight", "blur", "callout",
               "label"}


class Unresolved(Exception):
    """The target could not be found. `why` goes back to the model."""

    def __init__(self, why: str, anchor: dict | None = None):
        super().__init__(why)
        self.why = why
        self.anchor = anchor or {}


@dataclass
class Word:
    text: str
    box: Box
    conf: float = 1.0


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
    words: Callable[[], list[Word]] | None = None               # OCR word boxes (layout points)
    elements: Callable[[], list[Box]] | None = None             # every known element box, for snapping
    labels: dict = field(default_factory=dict)                  # id -> element name, for context lines
    now: Callable[[], float] = time.time


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", s.lower()).strip()


def match_words(query: str, words: list[Word], near=None, nth: int = 1) -> Box | None:
    """Fuzzy OCR match of `query` (one or more words). Consecutive words on one line are joined."""
    q = _norm(query)
    if not q:
        return None
    qn = len(q.split())
    ws = [w for w in words if w.conf >= OCR_MIN_CONF and _norm(w.text)]
    ws.sort(key=lambda w: (round(w.box.cy / max(w.box.h, 1) * 0.5), w.box.x))
    cands: list[tuple[float, Box]] = []
    for i in range(len(ws)):
        for n in range(max(1, qn - 1), qn + 2):
            run = ws[i:i + n]
            if len(run) < n:
                break
            if n > 1 and any(abs(r.box.cy - run[0].box.cy) > max(run[0].box.h, 1) * 0.6 for r in run):
                break
            text = _norm(" ".join(r.text for r in run))
            score = SequenceMatcher(None, q, text).ratio()
            if q in text.split() or (len(q) > 3 and q in text):
                score = max(score, 0.9)
            if score >= OCR_MIN_SCORE:
                x0, y0 = min(r.box.x for r in run), min(r.box.y for r in run)
                x1, y1 = max(r.box.x2 for r in run), max(r.box.y2 for r in run)
                cands.append((score, Box(x0, y0, x1 - x0, y1 - y0, run[0].box.screen, "ocr")))
    if not cands:
        return None
    best = max(s for s, _ in cands)
    good = [b for s, b in cands if s >= best - 0.08]
    # the same word can match as a 1-word and as a 2-word run: keep distinct boxes only
    uniq: list[Box] = []
    for b in good:
        if not any(abs(b.x - u.x) < 2 and abs(b.y - u.y) < 2 for u in uniq):
            uniq.append(b)
    if near is not None:
        uniq.sort(key=lambda b: (b.cx - near[0]) ** 2 + (b.cy - near[1]) ** 2)
    return uniq[min(max(nth, 1), len(uniq)) - 1]


def snap(px: tuple[float, float], boxes: list[Box], limit: float = SNAP_PX) -> Box | None:
    """The real box a guessed point means: the smallest one containing it, else the nearest within `limit`."""
    inside = [b for b in boxes if b.contains(*px) and b.w > 2 and b.h > 2]
    if inside:
        return min(inside, key=lambda b: b.w * b.h)
    near = [(b.distance(*px), b) for b in boxes if b.w > 2 and b.h > 2 and b.distance(*px) <= limit]
    return min(near, key=lambda t: (t[0], t[1].w * t[1].h))[1] if near else None


def _with_window(r: Resolved, src: Sources) -> Resolved:
    if src.window_at and not r.window:
        try:
            hit = src.window_at(r.box.cx, r.box.cy)
        except Exception:  # noqa: BLE001
            hit = None
        if hit:
            r.window, r.window_box = hit[0], hit[1]
    return r


def _stamped(b: Box, src: Sources, source: str) -> Box:
    from dataclasses import replace
    return replace(b, source=source, stamp=src.now(), screen=b.screen or src.shot.name)


def resolve(anchor: dict, src: Sources, shape: str = "") -> Resolved:
    """One anchor -> Resolved. Named kinds win over a px the model also gave."""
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
        return Resolved(_stamped(b, src, "win"), "win", window=str(anchor["win"]), window_box=b)
    if "text" in anchor:
        q = anchor["text"]
        near_px = anchor.get("near")
        near = None
        if near_px is not None:
            try:
                near = src.shot.point(*near_px)
            except ValueError as e:
                raise Unresolved(str(e), anchor) from None
        found = src.named(q) if src.named else []
        if found:
            if near:
                found = sorted(found, key=lambda b: (b.cx - near[0]) ** 2 + (b.cy - near[1]) ** 2)
            b = found[min(anchor.get("nth", 1), len(found)) - 1]
            return _with_window(Resolved(_stamped(b, src, "a11y" if b.source != "dom" else "dom"), "text", label=q), src)
        b = match_words(q, src.words() if src.words else [], near, anchor.get("nth", 1))
        if b is None:
            raise Unresolved(f"text \"{q}\" not found on screen (target not found)", anchor)
        return _with_window(Resolved(_stamped(b, src, "ocr"), "text", label=q), src)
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
            hit = snap((lx, ly), boxes)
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
