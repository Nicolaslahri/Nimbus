"""Air draw -> drawing v2. Air draw (camera/features/air_draw.py) emits the old 'draw' event: one growing stroke
{shape: "path", id, points, color, width} in the focused monitor's own coordinates, or {"clear": True}. The overlay now
speaks 'draw2' (drawing/engine.py), so the daemon runs every camera 'draw' event through convert() on its way out.
Pure functions: no screenshots and no drawing engine are involved, so a stroke can be re-sent many times a second."""
from __future__ import annotations


def _monitor(monitors):
    """The monitor a stroke belongs to: Air draw maps the finger onto the first (focused) monitor's size."""
    for m in monitors or []:
        return m
    return None


def stroke_to_draw2(data: dict, monitors=None) -> dict | None:
    from drawing import layout  # noqa: PLC0415  (imported late: the camera layer must not need drawing to import)
    pts_in = data.get("points") or []
    if not pts_in:
        return None
    m = _monitor(monitors)
    ox, oy = (m.x, m.y) if m else (0.0, 0.0)
    pts = [(float(p[0]) + ox, float(p[1]) + oy) for p in pts_in]
    d, ln = layout.catmull_path(pts)
    w = float(data.get("width") or 8)
    color = data.get("color") or "#ff4d4d"
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    box = [min(xs), min(ys), (max(xs) - min(xs)) or 1.0, (max(ys) - min(ys)) or 1.0]
    return {"op": "upsert", "d": {
        "id": str(data.get("id") or "airdraw"), "shape": "ink", "screen": m.name if m else "",
        "prims": [{"k": "path", "d": d, "len": round(ln, 1), "w": round(w, 1), "c": color, "role": "stroke",
                   "cap": "round", "join": "round"}],
        "hits": [], "animate": "none", "color": color, "label": "", "group": "", "step": 0, "pulse": False,
        "box": box, "await": "", "seconds": float(data.get("seconds") or 0)}}


def convert(ev: str, data, monitors=None):
    """[(event, payload)] to send in place of one camera event; anything that is not a draw event passes through."""
    if ev != "draw" or not isinstance(data, dict):
        return [(ev, data)]
    if data.get("clear"):
        return [("draw2", {"op": "clear"})]
    if data.get("shape") == "path":
        p = stroke_to_draw2(data, monitors)
        return [("draw2", p)] if p else []
    return [(ev, data)]
