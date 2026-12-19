"""From the user's pen strokes to what the model needs: the padded stroke box, the cropped frame, a short polyline.

Pure functions, no Qt. Strokes are [[x, y, pressure], ...] in absolute layout points (the same space as Monitor.x/y).
`px_per_pt` converts layout points to frame pixels; `origin` is the monitor's top-left in layout points.
"""
from __future__ import annotations

import base64
import io

PAD_PX = 24
MAX_POINTS = 400
MAX_CROP_SIDE = 1600       # a crop bigger than this is shrunk before it is sent to the model
DEFAULT_ASK = "explain what I circled"


def bbox(strokes, pad: float = PAD_PX):
    """[x, y, w, h] around every point, grown by `pad`; None when nothing was drawn."""
    pts = [p for s in strokes for p in s]
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return [min(xs) - pad, min(ys) - pad, max(xs) - min(xs) + 2 * pad, max(ys) - min(ys) + 2 * pad]


def _dist(p, a, b) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    if n == 0:
        return ((p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2) ** 0.5
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n))
    return ((p[0] - a[0] - t * dx) ** 2 + (p[1] - a[1] - t * dy) ** 2) ** 0.5


def rdp(pts, eps: float):
    """Ramer-Douglas-Peucker, iterative (a long scribble must not hit the recursion limit)."""
    if len(pts) < 3:
        return list(pts)
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        far, at = 0.0, -1
        for k in range(i + 1, j):
            d = _dist(pts[k], pts[i], pts[j])
            if d > far:
                far, at = d, k
        if at >= 0 and far > eps:
            keep[at] = True
            stack += [(i, at), (at, j)]
    return [p for p, k in zip(pts, keep) if k]


def simplify(strokes, scale: float = 1.0, limit: int = MAX_POINTS):
    """Strokes as [[x, y], ...] in frame px, at most `limit` points in total, shape kept (RDP, eps grows until it fits)."""
    pts = [[[p[0] * scale, p[1] * scale] for p in s] for s in strokes if s]
    eps = 0.6
    while sum(len(s) for s in pts) > limit and eps < 200:
        pts = [rdp([[p[0], p[1]] for p in s], eps) for s in pts]
        eps *= 1.6
    if sum(len(s) for s in pts) > limit:     # last resort, a hard cap: an even point budget per stroke
        if len(pts) * 2 > limit:             # more strokes than the cap can hold: keep evenly spaced ones
            step = len(pts) / (limit // 2)
            pts = [pts[int(i * step)] for i in range(limit // 2)]
        per = max(2, limit // len(pts))
        pts = [s if len(s) <= per else [s[round(i * (len(s) - 1) / (per - 1))] for i in range(per)] for s in pts]
    return [[[round(p[0], 1), round(p[1], 1)] for p in s] for s in pts]


def region_px(strokes, origin=(0.0, 0.0), px_per_pt: float = 1.0, size=None, pad: float = PAD_PX):
    """Padded stroke box in frame pixels [x, y, w, h], clamped to the frame when `size` (w, h) is known."""
    bb = bbox(strokes, pad)
    if bb is None:
        return None
    x0, y0 = (bb[0] - origin[0]) * px_per_pt, (bb[1] - origin[1]) * px_per_pt
    x1, y1 = x0 + bb[2] * px_per_pt, y0 + bb[3] * px_per_pt
    if size:
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(size[0], x1), min(size[1], y1)
        if x1 <= x0 or y1 <= y0:
            return None
    return [round(x0), round(y0), round(x1) - round(x0), round(y1) - round(y0)]


def crop_jpeg_b64(frame, region, quality: int = 85) -> str:
    """The frame (PIL image) cut to `region` [x, y, w, h], shrunk if huge, as base64 JPEG."""
    x, y, w, h = region
    im = frame.crop((x, y, x + w, y + h)).convert("RGB")
    big = max(im.width, im.height)
    if big > MAX_CROP_SIDE:
        r = MAX_CROP_SIDE / big
        im = im.resize((max(1, round(im.width * r)), max(1, round(im.height * r))))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode()


def request_text(ask: str, region, hint: str) -> str:
    """The sentence the model reads next to the crop."""
    x, y, w, h = region
    return (f"{ask or DEFAULT_ASK}. The user drew a {hint} with a pen over the screen; the image is the area around it "
            f"({w}x{h} px at {x},{y} in the screenshot) and the polyline gives the stroke path in screenshot pixels. "
            f"Answer about what is inside or under the drawing.")


def build(strokes, hint: str, frame=None, origin=(0.0, 0.0), px_per_pt: float = 1.0, ask: str = "") -> dict:
    """The model payload for 'explain what I circled': drawn_region, crop (when a frame is given), polyline, text."""
    size = (frame.width, frame.height) if frame is not None else None
    region = region_px(strokes, origin, px_per_pt, size)
    if region is None:
        return {"ok": False, "why": "nothing drawn"}
    local = [[[p[0] - origin[0], p[1] - origin[1], *p[2:]] for p in s] for s in strokes]
    out = {"ok": True, "ask": ask or DEFAULT_ASK, "hint": hint, "drawn_region": region,
           "polyline": simplify(local, px_per_pt), "text": request_text(ask, region, hint)}
    if frame is not None:
        out["crop"] = crop_jpeg_b64(frame, region)
    return out
