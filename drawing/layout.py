"""Spec + resolved anchors -> render primitives and hit regions, all in absolute layout points.

QML only draws what is here (paths with a length for the draw-on, text, rects, discs); it never decides geometry.
Primitive kinds:
  path  {d, len, w, c, fill?, role: stroke|head|fill, cap}      stroked path, casing + draw-on handled by the host
  rect  {x,y,w,h,r,c,alpha,border,role: card|fill|wipe}          rounded rectangle
  text  {x,y,w,h,text,size,font,c,align,outline}                 text inside the rect x,y,w,h
  disc  {x,y,r,c,text}                                           numbered badge
  dim   {d, c}                                                   spotlight: even-odd outer rect minus hole
  image {x,y,w,h,src}                                            blur: a pixelated capture of the target
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import tokens
from .anchors import Resolved
from .geometry import Box, Monitor

PAD_RING = 8.0
PAD_BOX = 4.0
PAD_SPOT = 12.0
MAX_HITS = 64
HIT_PAD = 8.0
EDGE_INSET = 2.0       # hit rects stay this far inside the monitor: never over a panel / bar at the very edge
DEFAULT_STROKE = 5.0   # layout points at 1x; the QML adds a dark casing and a soft glow around it
K_BEZIER = 0.5523


@dataclass
class Rendered:
    prims: list = field(default_factory=list)
    hits: list = field(default_factory=list)       # [x, y, w, h] absolute layout points, cap MAX_HITS
    box: Box | None = None                          # the drawing's own bounds (for the monitor choice)
    anchor_rect: Box | None = None                  # the target box (for hover label / step chip)


def f(v: float) -> str:
    return f"{v:.1f}"


def poly_len(pts: list[tuple[float, float]]) -> float:
    return sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))


def bezier_pts(p0, p1, p2, n: int = 16) -> list[tuple[float, float]]:
    return [((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0],
             (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1]) for t in (i / n for i in range(n + 1))]


def edge_point(box: Box, toward: tuple[float, float], pad: float = 0.0) -> tuple[float, float]:
    """Where a ray from the box centre toward a point leaves the (padded) box. A zero box is its own point."""
    if box.w <= 0 and box.h <= 0:
        return box.x, box.y
    cx, cy = box.cx, box.cy
    dx, dy = toward[0] - cx, toward[1] - cy
    if dx == 0 and dy == 0:
        return cx, cy
    hw, hh = box.w / 2 + pad, box.h / 2 + pad
    t = min(hw / abs(dx) if dx else math.inf, hh / abs(dy) if dy else math.inf)
    return cx + dx * t, cy + dy * t


def ellipse_path(cx: float, cy: float, rx: float, ry: float) -> str:
    """Closed ellipse from four cubic Béziers, starting top-centre going clockwise (so draw-on looks hand-drawn).
    No arc commands: DrawMap.js maps every x y pair."""
    kx, ky = rx * K_BEZIER, ry * K_BEZIER
    return (f"M {f(cx)} {f(cy - ry)} C {f(cx + kx)} {f(cy - ry)} {f(cx + rx)} {f(cy - ky)} {f(cx + rx)} {f(cy)} "
            f"C {f(cx + rx)} {f(cy + ky)} {f(cx + kx)} {f(cy + ry)} {f(cx)} {f(cy + ry)} "
            f"C {f(cx - kx)} {f(cy + ry)} {f(cx - rx)} {f(cy + ky)} {f(cx - rx)} {f(cy)} "
            f"C {f(cx - rx)} {f(cy - ky)} {f(cx - kx)} {f(cy - ry)} {f(cx)} {f(cy - ry)} Z")


def ellipse_pts(cx, cy, rx, ry, n: int = 28):
    return [(cx + rx * math.sin(2 * math.pi * i / n), cy - ry * math.cos(2 * math.pi * i / n)) for i in range(n + 1)]


def rect_path(x: float, y: float, w: float, h: float, r: float = 0.0) -> str:
    """Closed rectangle starting top-centre, clockwise; r rounds the corners (quadratic)."""
    r = min(r, w / 2, h / 2)
    mx = x + w / 2
    if r <= 0.5:
        return (f"M {f(mx)} {f(y)} L {f(x + w)} {f(y)} L {f(x + w)} {f(y + h)} L {f(x)} {f(y + h)} L {f(x)} {f(y)} "
                f"L {f(mx)} {f(y)} Z")
    return (f"M {f(mx)} {f(y)} L {f(x + w - r)} {f(y)} Q {f(x + w)} {f(y)} {f(x + w)} {f(y + r)} "
            f"L {f(x + w)} {f(y + h - r)} Q {f(x + w)} {f(y + h)} {f(x + w - r)} {f(y + h)} "
            f"L {f(x + r)} {f(y + h)} Q {f(x)} {f(y + h)} {f(x)} {f(y + h - r)} "
            f"L {f(x)} {f(y + r)} Q {f(x)} {f(y)} {f(x + r)} {f(y)} L {f(mx)} {f(y)} Z")


def catmull_path(pts: list[tuple[float, float]]) -> tuple[str, float]:
    """Smooth path through freehand points (Catmull-Rom as cubic Béziers) and its approximate length."""
    if len(pts) == 1:
        pts = [pts[0], (pts[0][0] + 0.1, pts[0][1])]
    d = [f"M {f(pts[0][0])} {f(pts[0][1])}"]
    flat = [pts[0]]
    for i in range(len(pts) - 1):
        p0, p1, p2, p3 = pts[max(i - 1, 0)], pts[i], pts[i + 1], pts[min(i + 2, len(pts) - 1)]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        d.append(f"C {f(c1[0])} {f(c1[1])} {f(c2[0])} {f(c2[1])} {f(p2[0])} {f(p2[1])}")
        flat.append(p2)
    return " ".join(d), poly_len(flat)


# ---------------------------------------------------------------- hit regions

def polyline_rects(pts: list[tuple[float, float]], pad: float) -> list[list[float]]:
    """Stroke-padded click rects along a polyline: one per axis-aligned segment, up to 5 small ones per diagonal
    (a single bounding rect of a diagonal would swallow clicks on everything inside it)."""
    out = []
    for a, b in zip(pts, pts[1:]):
        dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
        n = 1 if min(dx, dy) < pad else min(5, max(2, int(max(dx, dy) // (pad * 3)) + 1))
        for i in range(n):
            p = (a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n)
            q = (a[0] + (b[0] - a[0]) * (i + 1) / n, a[1] + (b[1] - a[1]) * (i + 1) / n)
            out.append([min(p[0], q[0]) - pad, min(p[1], q[1]) - pad, abs(q[0] - p[0]) + 2 * pad, abs(q[1] - p[1]) + 2 * pad])
    return out


def cap_hits(rects: list[list[float]], cap: int = MAX_HITS) -> list[list[float]]:
    """Merge neighbouring rects until at most `cap` remain (a bigger merged rect only ever covers its own stretch)."""
    rects = [[round(v, 1) for v in r] for r in rects if r[2] > 0 and r[3] > 0]
    while len(rects) > cap:
        merged = []
        for i in range(0, len(rects), 2):
            if i + 1 < len(rects):
                a, b = rects[i], rects[i + 1]
                x0, y0 = min(a[0], b[0]), min(a[1], b[1])
                x1, y1 = max(a[0] + a[2], b[0] + b[2]), max(a[1] + a[3], b[1] + b[3])
                merged.append([x0, y0, x1 - x0, y1 - y0])
            else:
                merged.append(rects[i])
        rects = merged
    return rects


def box_edge_rects(x, y, w, h, pad) -> list[list[float]]:
    """A hollow box: four edge rects, so clicks inside the box reach the app below."""
    return [[x - pad, y - pad, w + 2 * pad, 2 * pad], [x - pad, y + h - pad, w + 2 * pad, 2 * pad],
            [x - pad, y - pad, 2 * pad, h + 2 * pad], [x + w - pad, y - pad, 2 * pad, h + 2 * pad]]


# ---------------------------------------------------------------- text metrics (estimate; QML measures for real)

FONT_K = {"ui": 0.56, "mono": 0.62, "hand": 0.5, "serif": 0.54}


def wrap_text(text: str, size: float, font: str, max_w: float) -> list[str]:
    cw = size * FONT_K.get(font, 0.56)
    per = max(4, int(max_w // cw))
    lines: list[str] = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split():
            while len(word) > per:
                if cur:
                    lines.append(cur)
                    cur = ""
                lines.append(word[:per])
                word = word[per:]
            nxt = f"{cur} {word}".strip()
            if len(nxt) <= per:
                cur = nxt
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return [ln for ln in lines if ln != ""] or [""]


def text_size(text: str, size: float, font: str, max_w: float) -> tuple[float, float, list[str]]:
    lines = wrap_text(text, size, font, max_w)
    cw = size * FONT_K.get(font, 0.56)
    return min(max_w, max(len(ln) for ln in lines) * cw + 2), len(lines) * size * 1.32, lines


# ---------------------------------------------------------------- card placement

def place_card(w: float, h: float, target: Box, mon: Box, gap: float = 28.0, margin: float = 12.0,
               avoid: list[Box] | None = None) -> tuple[float, float, str]:
    """Top-left of a w x h card beside the target on the first side that fits the monitor and does not cover the
    target (right, below, above, left). Falls back to the least-overflowing side, clamped on screen."""
    t = target
    cands = {
        "right": (t.x2 + gap, t.cy - h / 2), "below": (t.cx - w / 2, t.y2 + gap),
        "above": (t.cx - w / 2, t.y - gap - h), "left": (t.x - gap - w, t.cy - h / 2),
    }
    best, best_over = None, 1e18
    for side, (x, y) in cands.items():
        over = max(0, mon.x + margin - x) + max(0, x + w - (mon.x2 - margin)) + \
            max(0, mon.y + margin - y) + max(0, y + h - (mon.y2 - margin))
        card = Box(x, y, w, h)
        if over == 0 and card.overlap(t.pad(6)) == 0 and not any(card.overlap(a) for a in (avoid or [])):
            return x, y, side
        score = over + card.overlap(t.pad(6)) / 50
        if score < best_over:
            best, best_over = (side, x, y), score
    side, x, y = best
    x = min(max(x, mon.x + margin), max(mon.x + margin, mon.x2 - margin - w))
    y = min(max(y, mon.y + margin), max(mon.y + margin, mon.y2 - margin - h))
    return x, y, side


# ---------------------------------------------------------------- builders

def build(spec: dict, at: Resolved | None, to: Resolved | None, mon: Monitor, scale: float,
          blur_src: str = "") -> Rendered:
    """`scale` = layout points per screenshot pixel (1/k), for the sizes the model gives in screenshot px.
    Default text sizes are layout points (design language: 14-19), so they read the same at 1x, 2x and on a
    downscaled screenshot."""
    shape = spec["shape"]
    color = spec.get("color") or tokens.DEFAULT_COLOR.get(shape, "cyan")
    sc = float(spec.get("scale", 1.0))
    shift = spec.get("shift") or [0, 0]
    wpt = (spec["width"] * scale if "width" in spec else DEFAULT_STROKE) * sc
    r = Rendered()
    mbox = mon.box()
    tb = at.box if at else None
    if tb is not None and (shift[0] or shift[1]):
        tb = tb.moved(shift[0], shift[1])
    r.anchor_rect = tb
    fn = _BUILDERS[shape]
    fn(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src)
    if r.box is None and tb is not None:
        r.box = tb
    r.hits = cap_hits(clip_hits(r.hits, mbox, at.box if at is not None and at.kind == "win" and shape in _OUTLINES else None))
    return r


_OUTLINES = ("box", "rbox", "circle", "ellipse", "underline", "highlight")


def clip_hits(rects: list[list[float]], mbox: Box, window: Box | None = None) -> list[list[float]]:
    """Click rects only where the drawing may take clicks: inside the monitor (inset a little) and, for a drawing
    that outlines a whole window, inside that window. Without this the edge bands of a box around a maximized
    window sit over the user's bar / panel and swallow their clicks (and a click there dismissed the drawing)."""
    lim = [mbox.x + EDGE_INSET, mbox.y + EDGE_INSET, mbox.x2 - EDGE_INSET, mbox.y2 - EDGE_INSET]
    if window is not None:
        lim = [max(lim[0], window.x), max(lim[1], window.y), min(lim[2], window.x2), min(lim[3], window.y2)]
    out = []
    for x, y, w, h in rects:
        x0, y0, x1, y1 = max(x, lim[0]), max(y, lim[1]), min(x + w, lim[2]), min(y + h, lim[3])
        if x1 - x0 > 0.5 and y1 - y0 > 0.5:
            out.append([x0, y0, x1 - x0, y1 - y0])
    return out


def _stroke(r: Rendered, d: str, ln: float, w: float, c: str, **kw) -> None:
    r.prims.append({"k": "path", "d": d, "len": round(ln, 1), "w": round(w, 1), "c": c, "role": "stroke", **kw})


def _b_line(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    tt = to.box.moved(*(spec.get("shift") or [0, 0])) if to else tb
    shape = spec["shape"]
    cv = spec.get("curve", 0.0)
    ca, cb = (tb.cx, tb.cy), (tt.cx, tt.cy)
    gap_a, gap_b = (0, 0) if shape == "measure" else (4, 6 if shape == "arrow" else 2)   # a measure reads edge to edge
    a = edge_point(tb, cb, gap_a) if tb.w or tb.h else ca
    b = edge_point(tt, ca, gap_b) if tt.w or tt.h else cb
    length = math.dist(a, b)
    if length < 1:
        b = (a[0] + 1, a[1])
        length = 1
    nx, ny = -(b[1] - a[1]) / length, (b[0] - a[0]) / length
    ctrl = ((a[0] + b[0]) / 2 + nx * cv * length * 0.35, (a[1] + b[1]) / 2 + ny * cv * length * 0.35)
    if cv:
        pts = bezier_pts(a, ctrl, b)
        d = f"M {f(a[0])} {f(a[1])} Q {f(ctrl[0])} {f(ctrl[1])} {f(b[0])} {f(b[1])}"
        ang_from = ctrl
    else:
        pts = [a, b]
        d = f"M {f(a[0])} {f(a[1])} L {f(b[0])} {f(b[1])}"
        ang_from = a
    ln = poly_len(pts)
    _stroke(r, d, ln, wpt, color, cap="round")
    if shape == "arrow":
        ang = math.atan2(b[1] - ang_from[1], b[0] - ang_from[0])
        hl = 12 + wpt * 2.5
        p1 = (b[0] - hl * math.cos(ang - 0.5), b[1] - hl * math.sin(ang - 0.5))
        p2 = (b[0] - hl * math.cos(ang + 0.5), b[1] - hl * math.sin(ang + 0.5))
        r.prims.append({"k": "path", "d": f"M {f(p1[0])} {f(p1[1])} L {f(b[0])} {f(b[1])} L {f(p2[0])} {f(p2[1])}",
                        "len": round(2 * hl, 1), "w": round(wpt, 1), "c": color, "role": "head", "cap": "round"})
    if shape == "measure":
        ang = math.atan2(b[1] - a[1], b[0] - a[0]) + math.pi / 2
        for p in (a, b):
            dx, dy = 8 * math.cos(ang), 8 * math.sin(ang)
            r.prims.append({"k": "path", "d": f"M {f(p[0] - dx)} {f(p[1] - dy)} L {f(p[0] + dx)} {f(p[1] + dy)}",
                            "len": 16, "w": round(wpt, 1), "c": color, "role": "head", "cap": "round"})
        txt = f"{round(math.dist(a, b) / scale)} px"
        _pill(r, txt, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2, mbox, color, size=15 * sc, font="mono", center=True)
    elif spec.get("text"):
        mid = bezier_pts(a, ctrl, b, 2)[1] if cv else ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        _pill(r, spec["text"], mid[0], mid[1], mbox, color, size=(spec.get("size") or 19) * sc, center=True,
              offset=(nx * 40, ny * 40))
    r.hits += polyline_rects(pts, max(HIT_PAD, wpt))
    r.box = Box(min(a[0], b[0]), min(a[1], b[1]), abs(a[0] - b[0]) or 1, abs(a[1] - b[1]) or 1, mon.name)


def _pill(r: Rendered, text: str, cx: float, cy: float, mbox: Box, color: str, size: float = 18, font: str = "ui",
          center: bool = False, offset=(0, 0), hit: bool = True) -> Box:
    w, h, lines = text_size(text, size, font, 280)
    pw, ph = w + 24, h + 14
    x = min(max(cx + offset[0] - pw / 2, mbox.x + 6), mbox.x2 - 6 - pw)
    y = min(max(cy + offset[1] - ph / 2, mbox.y + 6), mbox.y2 - 6 - ph)
    r.prims.append({"k": "rect", "x": round(x, 1), "y": round(y, 1), "w": round(pw, 1), "h": round(ph, 1), "r": min(14, ph / 2),
                    "c": "glass", "border": color, "role": "card"})
    r.prims.append({"k": "text", "x": round(x + 12, 1), "y": round(y + 7, 1), "w": round(w, 1), "h": round(h, 1),
                    "text": text, "size": round(size, 1), "font": font, "c": "ink", "align": "center", "lines": len(lines)})
    if hit:
        r.hits.append([x, y, pw, ph])
    return Box(x, y, pw, ph)


def _b_ring(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    shape = spec["shape"]
    pad = PAD_RING * sc
    if "radius_px" in spec and tb.w == 0 and tb.h == 0:
        rr = spec["radius_px"] * scale * sc
        rx = ry = rr
    elif shape == "circle":
        rx = ry = max(tb.w, tb.h) / 2 * (1.0 if max(tb.w, tb.h) < 2 * min(tb.w, tb.h) else 0.9) + pad
        rx = ry = max(rx, 10)
    else:
        rx, ry = max(tb.w / 2 * 1.25 + pad, 10), max(tb.h / 2 * 1.25 + pad, 10)
    if shape == "circle" and "radius_px" not in spec and max(tb.w, tb.h) >= 2 * min(tb.w, tb.h):
        rx, ry = max(tb.w / 2 * 1.25 + pad, 10), max(tb.h / 2 * 1.25 + pad, 10)  # a wide button: an ellipse reads as "that"
    cx, cy = tb.cx, tb.cy
    _stroke(r, ellipse_path(cx, cy, rx, ry), math.pi * (3 * (rx + ry) - math.sqrt((3 * rx + ry) * (rx + 3 * ry))), wpt, color,
            cap="round")
    if spec.get("pulse"):
        r.prims.append({"k": "pulse", "x": round(cx, 1), "y": round(cy, 1), "rx": round(rx, 1), "ry": round(ry, 1), "c": color})
    r.hits += polyline_rects(ellipse_pts(cx, cy, rx, ry), max(HIT_PAD, wpt))
    r.box = Box(cx - rx, cy - ry, 2 * rx, 2 * ry, mon.name)


def _b_box(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    pad = PAD_BOX * sc
    x, y, w, h = tb.x - pad, tb.y - pad, tb.w + 2 * pad, tb.h + 2 * pad
    rr = 0.0 if spec["shape"] == "box" else min(12.0 * sc, w / 2, h / 2)
    fill = spec.get("fill", 0)
    if fill:
        r.prims.append({"k": "rect", "x": round(x, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1), "r": rr,
                        "c": color, "alpha": fill, "role": "fill"})
    _stroke(r, rect_path(x, y, w, h, rr), 2 * (w + h), wpt, color, cap="round", join="round")
    r.hits += box_edge_rects(x, y, w, h, max(HIT_PAD, wpt))
    r.box = Box(x, y, w, h, mon.name)


def _b_underline(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    y = tb.y2 + 3 * sc
    x0, x1 = tb.x - 2, tb.x2 + 2
    if spec.get("wavy"):
        amp, step = 3.0 * sc, 8.0 * sc
        n = max(2, int((x1 - x0) // step))
        d = [f"M {f(x0)} {f(y)}"]
        pts = [(x0, y)]
        for i in range(n):
            xa, xb = x0 + (x1 - x0) * i / n, x0 + (x1 - x0) * (i + 1) / n
            cy = y + (amp if i % 2 == 0 else -amp) * 2
            d.append(f"Q {f((xa + xb) / 2)} {f(cy)} {f(xb)} {f(y)}")
            pts.append((xb, y))
        _stroke(r, " ".join(d), (x1 - x0) * 1.15, wpt, color, cap="round")
    else:
        _stroke(r, f"M {f(x0)} {f(y)} L {f(x1)} {f(y)}", x1 - x0, wpt, color, cap="round")
        pts = [(x0, y), (x1, y)]
    r.hits += polyline_rects(pts, max(HIT_PAD, wpt))
    r.box = Box(x0, y - 4, x1 - x0, 8, mon.name)


def _b_highlight(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    x, y, w, h = tb.x - 3, tb.y - 1, tb.w + 6, tb.h + 2
    r.prims.append({"k": "rect", "x": round(x, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1), "r": min(6, h / 2),
                    "c": color, "alpha": spec.get("fill") or 0.35, "role": "wipe"})
    r.hits.append([x, y, w, h])
    r.box = Box(x, y, w, h, mon.name)


def _b_badge(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    rad = 13 * sc
    cx = min(max(tb.x - 2, mbox.x + rad + 2), mbox.x2 - rad - 2)
    cy = min(max(tb.y - 2, mbox.y + rad + 2), mbox.y2 - rad - 2)
    n = spec.get("num", 1)
    ink = tokens.pill_text_color(tokens.hex_of(color))
    r.prims.append({"k": "disc", "x": round(cx, 1), "y": round(cy, 1), "r": round(rad, 1), "c": color, "text": str(n),
                    "tc": "ink" if ink == tokens.TOKENS["ink"] else "glass"})
    r.hits.append([cx - rad - 2, cy - rad - 2, 2 * rad + 4, 2 * rad + 4])
    r.box = Box(cx - rad, cy - rad, 2 * rad, 2 * rad, mon.name)


def _card(r: Rendered, text: str, tb: Box, mbox: Box, color: str, size: float, font: str, mon: Monitor,
          gap: float, avoid=None) -> Box:
    w, h, lines = text_size(text, size, font, 300)
    pw, ph = w + 28, h + 20
    x, y, side = place_card(pw, ph, tb, mbox, gap, avoid=avoid)
    r.prims.append({"k": "rect", "x": round(x, 1), "y": round(y, 1), "w": round(pw, 1), "h": round(ph, 1), "r": 14,
                    "c": "glass", "border": color, "role": "card"})
    r.prims.append({"k": "text", "x": round(x + 14, 1), "y": round(y + 10, 1), "w": round(w, 1), "h": round(h, 1),
                    "text": text, "size": round(size, 1), "font": font, "c": "ink", "align": "left", "lines": len(lines)})
    card = Box(x, y, pw, ph)
    # leader from the card's nearest edge to the target's edge
    if tb.w or tb.h:
        a = edge_point(card, (tb.cx, tb.cy))
        b = edge_point(tb, a, 4)
    else:
        a, b = edge_point(card, (tb.x, tb.y)), (tb.x, tb.y)
    r.prims.append({"k": "path", "d": f"M {f(a[0])} {f(a[1])} L {f(b[0])} {f(b[1])}", "len": round(math.dist(a, b), 1),
                    "w": 2.0, "c": color, "role": "head", "cap": "round"})
    r.prims.append({"k": "disc", "x": round(b[0], 1), "y": round(b[1], 1), "r": 3.5, "c": color, "text": "", "tc": "glass"})
    r.hits.append([x, y, pw, ph])
    r.hits += polyline_rects([a, b], HIT_PAD)
    r.box = Box(min(x, tb.x), min(y, tb.y), max(x + pw, tb.x2) - min(x, tb.x), max(y + ph, tb.y2) - min(y, tb.y), mon.name)
    return card


def _b_callout(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    size = (spec.get("size") or 17) * sc
    _card(r, spec["text"], tb, mbox, color, size, spec.get("font", "ui"), mon, 34 * sc, spec.get("_avoid"))


def _b_label(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    size = (spec.get("size") or 14) * sc
    _card(r, spec["text"], tb, mbox, color, size, spec.get("font", "ui"), mon, 22 * sc, spec.get("_avoid"))


def _b_text(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    size = (spec.get("size") or 56) * sc
    font = spec.get("font", "ui")
    pill = bool(spec.get("box"))
    maxw = mbox.w - 80
    w, h, lines = text_size(spec["text"], size, font, maxw)
    if h > mbox.h - 80:  # shrink to fit
        k = (mbox.h - 80) / h
        size *= k
        w, h, lines = text_size(spec["text"], size, font, maxw)
    pad = size * 0.35 if pill else 0
    cx, cy = (tb.cx, tb.cy) if tb is not None else (mbox.cx, mbox.cy)
    pw, ph = w + 2 * pad, h + 2 * pad
    left = spec.get("align") == "left"
    x = cx if left else cx - pw / 2
    x = min(max(x, mbox.x + 24), max(mbox.x + 24, mbox.x2 - 24 - pw))
    y = min(max(cy - ph / 2, mbox.y + 24), max(mbox.y + 24, mbox.y2 - 24 - ph))
    if pill:
        r.prims.append({"k": "rect", "x": round(x, 1), "y": round(y, 1), "w": round(pw, 1), "h": round(ph, 1),
                        "r": min(24, ph / 3), "c": "glass", "border": color, "role": "card"})
        tc = tokens.TOKENS["ink"] if tokens.contrast(tokens.hex_of(color), tokens.over(tokens.TOKENS["glass"], "#000000")) < 4.5 \
            else color
        tcol = "ink" if tc == tokens.TOKENS["ink"] else color
    else:
        tcol = color
    r.prims.append({"k": "text", "x": round(x + pad, 1), "y": round(y + pad, 1), "w": round(w, 1), "h": round(h, 1),
                    "text": spec["text"], "size": round(size, 1), "font": font, "c": tcol, "lines": len(lines),
                    "align": "left" if left else "center", "outline": not pill, "bold": True})
    r.hits.append([x - 8, y - 8, pw + 16, ph + 16])
    r.box = Box(x, y, pw, ph, mon.name)


def _b_spotlight(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    p = PAD_SPOT * sc
    hx, hy, hw, hh = tb.x - p, tb.y - p, tb.w + 2 * p, tb.h + 2 * p
    hole = rect_path(hx, hy, hw, hh, min(14 * sc, hw / 2, hh / 2))
    outer = f"M {f(mbox.x)} {f(mbox.y)} L {f(mbox.x2)} {f(mbox.y)} L {f(mbox.x2)} {f(mbox.y2)} L {f(mbox.x)} {f(mbox.y2)} Z"
    r.prims.append({"k": "dim", "d": outer + " " + hole, "c": "scrim", "alpha": spec.get("fill") or 1.0,
                    "hole": [round(hx, 1), round(hy, 1), round(hw, 1), round(hh, 1)]})
    r.box = Box(hx, hy, hw, hh, mon.name)  # NO hit region: the dim never swallows a click


def _b_blur(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    x, y, w, h = tb.x - 2, tb.y - 2, tb.w + 4, tb.h + 4
    r.prims.append({"k": "image" if blur_src else "rect", "x": round(x, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1),
                    **({"src": blur_src} if blur_src else {"r": 4, "c": "glass", "role": "card", "alpha": 1.0})})
    r.hits.append([x, y, w, h])
    r.box = Box(x, y, w, h, mon.name)


def _b_ink(r, spec, tb, to, mon, mbox, color, wpt, scale, sc, blur_src):
    pts = spec["_layout_points"]
    d, ln = catmull_path([(p[0], p[1]) for p in pts])
    w = wpt if "width" in spec else 5.0 * sc
    if spec.get("pressure"):
        w *= 0.6 + 0.8 * (sum(spec["pressure"]) / len(spec["pressure"]))
    _stroke(r, d, ln, w, color, cap="round", join="round")
    r.hits += polyline_rects([(p[0], p[1]) for p in pts][:: max(1, len(pts) // 30)], max(HIT_PAD, w))
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    r.box = Box(min(xs), min(ys), (max(xs) - min(xs)) or 1, (max(ys) - min(ys)) or 1, mon.name)


_BUILDERS = {
    "arrow": _b_line, "line": _b_line, "measure": _b_line, "circle": _b_ring, "ellipse": _b_ring, "box": _b_box,
    "rbox": _b_box, "underline": _b_underline, "highlight": _b_highlight, "badge": _b_badge, "callout": _b_callout,
    "label": _b_label, "text": _b_text, "spotlight": _b_spotlight, "blur": _b_blur, "ink": _b_ink,
}
