"""User pen mode ("let me draw"): strokes the user draws, then "explain what I circled".

PenSession collects strokes (screenshot-independent layout points), decides when the user is finished (1.2 s pause,
Enter, "done"), and builds the payload for the model: the padded bounding box, the crop of the frame, the polyline.
The full-screen InkLayer (shell/draw/InkLayer.qml) only reports points; all decisions live here so they are tested.
"""
from __future__ import annotations

import io
import base64
import time
from dataclasses import dataclass, field

PAUSE_S = 1.2
PAD_PX = 24
MAX_POINTS = 400
MIN_POINTS = 3


@dataclass
class PenSession:
    screen: str
    started: float = field(default_factory=time.time)
    strokes: list[list[list[float]]] = field(default_factory=list)   # [[x, y, pressure], ...] per stroke
    last_input: float = 0.0
    state: str = "drawing"           # drawing | done | cancelled

    def add_stroke(self, pts: list[list[float]], now: float | None = None) -> None:
        pts = [p if len(p) >= 3 else [p[0], p[1], 0.5] for p in pts]
        if len(pts) >= 1 and self.state == "drawing":
            self.strokes.append(pts)
            self.last_input = now or time.time()

    def idle_done(self, now: float | None = None) -> bool:
        """The user lifted the pen and has paused long enough to mean 'that is it'."""
        return bool(self.strokes) and self.state == "drawing" and (now or time.time()) - self.last_input >= PAUSE_S

    def finish(self) -> bool:
        if self.state != "drawing":
            return False
        self.state = "done" if self.points_count() >= MIN_POINTS else "cancelled"
        return self.state == "done"

    def cancel(self) -> None:
        self.state = "cancelled"

    def points_count(self) -> int:
        return sum(len(s) for s in self.strokes)

    def bbox(self, pad: float = PAD_PX) -> list[float] | None:
        pts = [p for s in self.strokes for p in s]
        if not pts:
            return None
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return [min(xs) - pad, min(ys) - pad, max(xs) - min(xs) + 2 * pad, max(ys) - min(ys) + 2 * pad]

    def polylines(self, scale: float = 1.0, limit: int = MAX_POINTS) -> list[list[list[float]]]:
        """Strokes thinned to at most `limit` points in total, in the model's units (scale: px per layout point)."""
        total = self.points_count()
        k = max(1, -(-total // limit))
        out = []
        for s in self.strokes:
            t = s[::k]
            if t[-1] is not s[-1]:
                t.append(s[-1])
            out.append([[round(p[0] * scale, 1), round(p[1] * scale, 1)] for p in t])
        return out

    def shape_hint(self) -> str:
        """A guess at what was drawn (circle / underline / arrow / scribble) to help the model."""
        pts = [p for s in self.strokes for p in s]
        if len(pts) < MIN_POINTS:
            return "mark"
        x0, y0, w, h = self.bbox(0)
        first, last = pts[0], pts[-1]
        diag = (w * w + h * h) ** 0.5 or 1
        closed = ((first[0] - last[0]) ** 2 + (first[1] - last[1]) ** 2) ** 0.5 < 0.25 * diag
        if len(self.strokes) == 1 and closed and w > 12 and h > 12:
            return "circle or loop"
        if len(self.strokes) == 1 and h < 0.18 * w:
            return "underline"
        if len(self.strokes) == 1 and w < 0.18 * h:
            return "vertical line"
        return "scribble" if len(self.strokes) > 2 else "mark"


def payload(session: PenSession, frame=None, origin=(0.0, 0.0), px_per_pt: float = 1.0, ask: str = "") -> dict:
    """What goes to the model: drawn_region (box in frame px), crop (jpeg b64, if a frame is given), polyline, hint."""
    bb = session.bbox()
    if bb is None:
        return {"ok": False, "why": "nothing drawn"}
    fx = [(bb[0] - origin[0]) * px_per_pt, (bb[1] - origin[1]) * px_per_pt, bb[2] * px_per_pt, bb[3] * px_per_pt]
    out = {"ok": True, "ask": ask or "explain what I circled", "hint": session.shape_hint(),
           "drawn_region": [round(v) for v in fx], "polyline": session.polylines(px_per_pt)}
    if frame is not None:
        x0, y0 = max(0, int(fx[0])), max(0, int(fx[1]))
        x1, y1 = min(frame.width, int(fx[0] + fx[2])), min(frame.height, int(fx[1] + fx[3]))
        if x1 > x0 and y1 > y0:
            buf = io.BytesIO()
            frame.crop((x0, y0, x1, y1)).convert("RGB").save(buf, "JPEG", quality=85)
            out["crop"] = base64.b64encode(buf.getvalue()).decode()
            out["drawn_region"] = [x0, y0, x1 - x0, y1 - y0]
    return out
