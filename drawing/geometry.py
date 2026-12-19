"""Boxes, monitors and the screenshot-pixel <-> layout-point maths (DPI, several monitors, ultrawide seam)."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import NamedTuple


class Point(NamedTuple):
    """A point in absolute layout points."""
    x: float
    y: float


@dataclass(frozen=True)
class Box:
    """A rectangle in absolute layout points. `source` says who found it: dom, a11y, ocr, win, px."""
    x: float
    y: float
    w: float
    h: float
    screen: str = ""
    source: str = "px"
    stamp: float = 0.0

    @property
    def x2(self) -> float:
        return self.x + self.w

    @property
    def y2(self) -> float:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    def rect(self) -> list[float]:
        return [round(self.x, 1), round(self.y, 1), round(self.w, 1), round(self.h, 1)]

    def moved(self, dx: float, dy: float) -> "Box":
        return replace(self, x=self.x + dx, y=self.y + dy)

    def pad(self, p: float) -> "Box":
        return replace(self, x=self.x - p, y=self.y - p, w=self.w + 2 * p, h=self.h + 2 * p)

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px <= self.x2 and self.y <= py <= self.y2

    def distance(self, px: float, py: float) -> float:
        """0 inside; else the distance from the point to the nearest edge."""
        dx = max(self.x - px, 0, px - self.x2)
        dy = max(self.y - py, 0, py - self.y2)
        return (dx * dx + dy * dy) ** 0.5

    def overlap(self, other: "Box") -> float:
        w = min(self.x2, other.x2) - max(self.x, other.x)
        h = min(self.y2, other.y2) - max(self.y, other.y)
        return w * h if w > 0 and h > 0 else 0.0

    def to_json(self) -> dict:
        return {"x": round(self.x, 1), "y": round(self.y, 1), "w": round(self.w, 1), "h": round(self.h, 1),
                "screen": self.screen, "source": self.source}


@dataclass(frozen=True)
class Monitor:
    """One monitor: origin and size in layout points; `dpr` is only used by Windows (physical px per window px)."""
    name: str
    x: float
    y: float
    w: float
    h: float
    dpr: float = 1.0

    def box(self) -> Box:
        return Box(self.x, self.y, self.w, self.h, self.name, "mon")

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h

    def to_json(self) -> dict:
        return {"name": self.name, "x": self.x, "y": self.y, "w": self.w, "h": self.h, "dpr": self.dpr}

    @classmethod
    def from_json(cls, o: dict) -> "Monitor":
        return cls(str(o.get("name", "")), float(o.get("x", 0)), float(o.get("y", 0)), float(o.get("w", 0)),
                   float(o.get("h", 0)), float(o.get("dpr") or 1.0))


def monitor_for(box: Box, monitors: list[Monitor]) -> Monitor | None:
    """The monitor holding most of the box (by area); a degenerate box goes by its centre. None if off every one."""
    best, best_a = None, 0.0
    for m in monitors:
        a = box.overlap(m.box())
        if a > best_a:
            best, best_a = m, a
    if best:
        return best
    return next((m for m in monitors if m.contains(box.cx, box.cy)), None)


def to_local(box_or_pt, mon: Monitor):
    """Window-local coordinates (what DrawMap.js does in QML): minus the monitor origin, / dpr."""
    d = mon.dpr or 1.0
    if isinstance(box_or_pt, Box):
        return [(box_or_pt.x - mon.x) / d, (box_or_pt.y - mon.y) / d, box_or_pt.w / d, box_or_pt.h / d]
    return [(box_or_pt[0] - mon.x) / d, (box_or_pt[1] - mon.y) / d]


def from_local(pt, mon: Monitor) -> list[float]:
    d = mon.dpr or 1.0
    return [pt[0] * d + mon.x, pt[1] * d + mon.y]


def clip_to_monitors(box: Box, monitors: list[Monitor]) -> list[Box]:
    """A box across several monitors as one piece per monitor (a drawing lives on one overlay per monitor)."""
    out = []
    for m in monitors:
        x0, y0, x1, y1 = max(box.x, m.x), max(box.y, m.y), min(box.x2, m.x + m.w), min(box.y2, m.y + m.h)
        if x1 > x0 and y1 > y0:
            out.append(replace(box, x=x0, y=y0, w=x1 - x0, h=y1 - y0, screen=m.name))
    return out


# ---------------------------------------------------------------- screenshot pixels <-> layout points

@dataclass
class ShotMap:
    """The model's screenshot of one monitor: duck-types desktop.Screen (x y w h iw ih k split hw hh GAP name)."""
    name: str
    x: float
    y: float
    w: float
    h: float
    iw: int
    ih: int
    k: float
    split: bool = False
    hw: float = 0.0
    hh: int = 0
    GAP: int = 6
    monitors: list = field(default_factory=list)

    @classmethod
    def of(cls, screen, monitors: list[Monitor] | None = None) -> "ShotMap":
        return cls(screen.name, screen.x, screen.y, screen.w, screen.h, screen.iw, screen.ih, screen.k,
                   bool(screen.split), getattr(screen, "hw", screen.w), getattr(screen, "hh", screen.ih),
                   getattr(screen, "GAP", 6), monitors or [])

    @classmethod
    def plain(cls, name: str, x: float, y: float, w: float, h: float, iw: int = 0, ih: int = 0) -> "ShotMap":
        k = (iw / w) if iw else 1.0
        return cls(name, x, y, w, h, iw or round(w), ih or round(h), k, False, w, ih or round(h))

    def monitor(self) -> Monitor:
        return next((m for m in self.monitors if m.name == self.name), Monitor(self.name, self.x, self.y, self.w, self.h))

    def inside(self, px: float, py: float) -> bool:
        return 0 <= px < self.iw and 0 <= py < self.ih

    def point(self, px: float, py: float) -> tuple[float, float]:
        """Screenshot pixel -> absolute layout point. Off-image pixels are rejected, never clamped."""
        if not self.inside(px, py):
            raise ValueError(f"point {px:.0f},{py:.0f} is outside the {self.iw}x{self.ih} screenshot")
        dx = 0.0
        if self.split:
            if py >= self.hh + self.GAP:
                py, dx = py - self.hh - self.GAP, self.hw
            elif py >= self.hh:
                py = self.hh - 1
        return self.x + dx + px / self.k, self.y + py / self.k

    def image_point(self, lx: float, ly: float) -> tuple[float, float]:
        rx, ry = lx - self.x, ly - self.y
        if self.split and rx >= self.hw:
            return (rx - self.hw) * self.k, self.hh + self.GAP + ry * self.k
        return rx * self.k, ry * self.k

    def rect(self, px: float, py: float, pw: float, ph: float) -> list[Box]:
        """A screenshot rectangle as layout boxes. On an ultrawide the image is two halves stacked, so a rectangle
        crossing the divider (or the seam in the middle of a window) becomes one box per half."""
        if pw <= 0 or ph <= 0:
            raise ValueError("empty rectangle")
        if not (self.inside(px, py) and self.inside(px + pw - 1e-6, py + ph - 1e-6)):
            raise ValueError(f"rectangle {px:.0f},{py:.0f} {pw:.0f}x{ph:.0f} is outside the {self.iw}x{self.ih} screenshot")
        if not self.split:
            return [Box(self.x + px / self.k, self.y + py / self.k, pw / self.k, ph / self.k, self.name, "px")]
        parts = []
        for y0, y1, dx in ((0, self.hh, 0.0), (self.hh + self.GAP, self.ih, self.hw)):
            t, b = max(py, y0), min(py + ph, y1)
            if b > t:
                parts.append(Box(self.x + dx + px / self.k, self.y + (t - y0) / self.k, pw / self.k, (b - t) / self.k,
                                 self.name, "px"))
        return parts or [Box(*self.point(px, min(py, self.hh - 1)), pw / self.k, ph / self.k, self.name, "px")]

    # -------- seam helpers (ultrawide: the image is two halves stacked) --------
    @property
    def seam_x(self) -> float:
        """Layout x where the left half ends and the right half starts (only meaningful when split)."""
        return self.x + self.hw

    def half_of(self, py: float) -> int:
        """0 = left half, 1 = right half, -1 = on the divider strip (or not split: always 0)."""
        if not self.split:
            return 0
        if py < self.hh:
            return 0
        return 1 if py >= self.hh + self.GAP else -1

    def points(self, pts: list) -> list[tuple[float, float]]:
        """A polyline of screenshot pixels as layout points. A stroke that crosses the divider just jumps to the
        other half in layout space (a straight segment between the mapped ends is the true line on screen)."""
        return [self.point(p[0], p[1]) for p in pts]

    def split_layout_box(self, box: Box) -> list[Box]:
        """A layout box cut at the seam, one box per half (so it can be mapped back to image rectangles)."""
        if not self.split or not (box.x < self.seam_x < box.x2):
            return [box]
        return [replace(box, w=self.seam_x - box.x), replace(box, x=self.seam_x, w=box.x2 - self.seam_x)]

    def image_rects(self, box: Box) -> list[list[float]]:
        """Layout box -> rectangles [x, y, w, h] in screenshot pixels (two when it crosses the seam)."""
        out = []
        for b in self.split_layout_box(box):
            x, y = self.image_point(b.x, b.y)
            out.append([x, y, b.w * self.k, b.h * self.k])
        return out


def screenshot_to_layout(shots: list[ShotMap], name: str, px: float, py: float) -> Point:
    """Pixel of the named monitor's screenshot -> absolute layout point. Unknown monitor name is an error."""
    shot = next((s for s in shots if s.name == name), None)
    if shot is None:
        raise ValueError(f"no screenshot for monitor {name!r}")
    return Point(*shot.point(px, py))


def overlay_pieces(box: Box, monitors: list[Monitor]) -> list[tuple[Monitor, Box]]:
    """Which overlays draw this box and the part each one is responsible for: the whole box on the majority
    monitor (so strokes and text stay in one piece), plus nothing on the others. Clipped parts only matter for
    hit regions; use clip_to_monitors for those."""
    m = monitor_for(box, monitors)
    return [(m, box)] if m else []
