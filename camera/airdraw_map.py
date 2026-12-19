"""Air-draw maths: pure functions and small state machines, no camera, no Qt, no numpy needed.

Landmarks are the 21 MediaPipe hand points as (x, y) or (x, y, z) in 0..1 of the camera frame (x to the right in the
camera's own picture). Index fingertip = 8, thumb tip = 4, wrist = 0, middle-finger knuckle = 9.

Screen coordinates are layout points relative to the monitor, the same space nimbusd's draw payloads use.
"""
import math
import re
from dataclasses import dataclass

WRIST, THUMB_TIP, INDEX_TIP, MIDDLE_MCP = 0, 4, 8, 9
FINGERS = {"index": (6, 8), "middle": (10, 12), "ring": (14, 16), "pinky": (18, 20)}   # (PIP, tip)

PINCH_DOWN = 0.25      # pinch ratio under this puts the pen down
PINCH_UP = 0.35        # and it stays down until the ratio goes over this
HOLD_S = 1.0           # palm held this long clears, fist held this long exits
MIN_STEP = 3.0         # screen points: a new stroke point must be at least this far from the last
EXTENDED = 1.15        # fingertip is this much further from the wrist than its middle joint: finger is out
CURLED = 0.90          # and under this: finger is folded in

DEFAULT_COLOR = "#ff4d4d"
PENS = {"red": DEFAULT_COLOR, "blue": "#83e4fa", "green": "#9debd0"}


# ------------------------------------------------------------------ geometry
def dist(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def pinch_ratio(lm) -> float:
    """Thumb tip to index tip, in units of palm size (wrist to middle knuckle), so it does not depend on distance."""
    palm = dist(lm[WRIST], lm[MIDDLE_MCP])
    return dist(lm[THUMB_TIP], lm[INDEX_TIP]) / palm if palm > 1e-6 else 9.0


def finger_state(lm, name: str) -> str:
    """'out', 'curled' or 'mid' for one finger, judged by how far the tip is from the wrist compared with the PIP joint."""
    pip, tip = FINGERS[name]
    base = dist(lm[WRIST], lm[pip])
    if base < 1e-6:
        return "mid"
    r = dist(lm[WRIST], lm[tip]) / base
    return "out" if r >= EXTENDED else "curled" if r <= CURLED else "mid"


def is_open_palm(lm) -> bool:
    """All four fingers out and the thumb not pinched on the index."""
    return all(finger_state(lm, f) == "out" for f in FINGERS) and pinch_ratio(lm) > PINCH_UP


def is_fist(lm) -> bool:
    """All four fingers folded in (the index too, which tells a fist from a pointing hand or a pinch)."""
    return all(finger_state(lm, f) == "curled" for f in FINGERS)


# ------------------------------------------------------------------ mapping to the screen
@dataclass(frozen=True)
class CalibBox:
    """The user's comfortable hand box, in the mirrored picture (what they see as a mirror), 0..1 each way."""
    x0: float = 0.2
    y0: float = 0.2
    x1: float = 0.8
    y1: float = 0.8

    def __post_init__(self):
        if not (0 <= self.x0 < self.x1 <= 1 and 0 <= self.y0 < self.y1 <= 1):
            raise ValueError("calibration box must sit inside 0..1 and have a positive size")

    @classmethod
    def from_setting(cls, v):
        """[x0, y0, x1, y1] from settings; anything unusable gives the default centre 60 percent."""
        try:
            return cls(*[float(x) for x in v])
        except (TypeError, ValueError):
            return cls()

    @classmethod
    def from_points(cls, pts, margin: float = 0.03):
        """The box around hand positions the user showed (already mirrored), grown a little by `margin`."""
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return cls(max(0.0, min(xs) - margin), max(0.0, min(ys) - margin), min(1.0, max(xs) + margin), min(1.0, max(ys) + margin))


def mirror_x(x: float) -> float:
    return 1.0 - x


def to_box(nx: float, ny: float, box: CalibBox, mirror: bool = True):
    """Frame position -> 0..1 inside the calibration box (clamped). The picture is mirrored first, like a mirror."""
    if mirror:
        nx = mirror_x(nx)
    u = (nx - box.x0) / (box.x1 - box.x0)
    v = (ny - box.y0) / (box.y1 - box.y0)
    return min(1.0, max(0.0, u)), min(1.0, max(0.0, v))


def to_screen(u: float, v: float, w: float, h: float):
    return min(w - 1.0, max(0.0, u * (w - 1.0))), min(h - 1.0, max(0.0, v * (h - 1.0)))


def map_point(nx: float, ny: float, box: CalibBox, w: float, h: float, mirror: bool = True):
    """Frame position -> screen point: mirror, calibration box, clamp to the screen."""
    return to_screen(*to_box(nx, ny, box, mirror), w, h)


# ------------------------------------------------------------------ smoothing
class OneEuro:
    """The One-Euro filter (Casiez et al.): heavy smoothing when slow (no jitter), light when fast (no lag)."""

    def __init__(self, min_cutoff: float = 1.5, beta: float = 8.0, d_cutoff: float = 1.0) -> None:
        self.min_cutoff, self.beta, self.d_cutoff = min_cutoff, beta, d_cutoff
        self.reset()

    def reset(self) -> None:
        self._x = self._raw = self._dx = self._t = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, x: float, t: float) -> float:
        if self._x is None:
            self._x, self._raw, self._dx, self._t = x, x, 0.0, t
            return x
        dt = max(t - self._t, 1e-3)
        dx = (x - self._raw) / dt
        a_d = self._alpha(self.d_cutoff, dt)
        self._dx = a_d * dx + (1 - a_d) * self._dx
        a = self._alpha(self.min_cutoff + self.beta * abs(self._dx), dt)
        self._x = a * x + (1 - a) * self._x
        self._raw, self._t = x, t
        return self._x


class Smoother2D:
    def __init__(self, **kw) -> None:
        self._fx, self._fy = OneEuro(**kw), OneEuro(**kw)

    def reset(self) -> None:
        self._fx.reset()
        self._fy.reset()

    def __call__(self, x: float, y: float, t: float):
        return self._fx(x, t), self._fy(y, t)


# ------------------------------------------------------------------ gestures
class Pinch:
    """Thumb and index closed = pen down, with hysteresis so the pen does not flicker at the threshold."""

    def __init__(self, down: float = PINCH_DOWN, up: float = PINCH_UP) -> None:
        self.down, self.up, self.is_down = down, up, False

    def update(self, ratio: float) -> bool:
        if self.is_down:
            if ratio > self.up:
                self.is_down = False
        elif ratio < self.down:
            self.is_down = True
        return self.is_down

    def reset(self) -> None:
        self.is_down = False


class Hold:
    """Fires once when `active` has been true for `seconds` without a break; must be released before it can fire again."""

    def __init__(self, seconds: float = HOLD_S) -> None:
        self.seconds, self._since, self._fired = seconds, None, False

    def update(self, active: bool, now: float) -> bool:
        if not active:
            self._since, self._fired = None, False
            return False
        if self._since is None:
            self._since = now
        if not self._fired and now - self._since >= self.seconds - 1e-6:
            self._fired = True
            return True
        return False

    def progress(self, now: float) -> float:
        return 0.0 if self._since is None else min(1.0, (now - self._since) / self.seconds)


# ------------------------------------------------------------------ strokes and payloads
class Strokes:
    """Collects pen-down points into strokes. A pen-up (or a lost hand) ends the stroke; the next pen-down starts a new one."""

    def __init__(self, min_step: float = MIN_STEP) -> None:
        self.min_step = min_step
        self.done: list = []     # finished strokes, each a list of [x, y]
        self.cur: list | None = None

    def update(self, pen_down: bool, pt):
        """Returns 'start', 'point', 'end' or None for what just happened."""
        if pen_down:
            p = [round(pt[0], 1), round(pt[1], 1)]
            if self.cur is None:
                self.cur = [p]
                return "start"
            if dist(self.cur[-1], p) >= self.min_step:
                self.cur.append(p)
                return "point"
            return None
        return self.end()

    def end(self):
        if self.cur is None:
            return None
        self.done.append(self.cur)
        self.cur = None
        return "end"

    def clear(self) -> None:
        self.done.clear()
        self.cur = None


def stroke_payload(sid: str, points, color: str = DEFAULT_COLOR, width: float = 8, seconds: float = 0) -> dict:
    """A draw event for one stroke. Same base keys as nimbusd's own drawings (shape, color, width, seconds, id) plus
    `points`. One point is doubled so a tap still shows as a dot. seconds 0 = until cleared."""
    pts = [[float(x), float(y)] for x, y in points]
    if len(pts) == 1:
        pts.append(list(pts[0]))
    return {"shape": "path", "color": color, "width": float(width), "seconds": float(seconds), "id": sid, "points": pts}


# ------------------------------------------------------------------ phrases
START_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:(?:start|begin|turn on)\s+)?"
                      r"(?:air[\s-]?draw(?:ing)?|draw in the air|let me draw(?:\s+(?:in the air|with my finger))?)\W*$", re.I)
STOP_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:stop|end|exit|finish)\s+(?:air[\s-]?draw(?:ing)?|drawing)\W*$", re.I)
CLEAR_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:clear|erase|wipe)\s+(?:the\s+|my\s+)?(?:air[\s-]?)?drawings?\W*$", re.I)
PEN_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:(?:use|switch to|pick|change to)\s+(?:the\s+)?)?(?P<c>red|blue|green)\s+pen\W*$", re.I)
KEEP_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?keep\s+(?:it|that|this|them|the drawing)\W*$", re.I)


def classify(text: str):
    """('start'|'stop'|'clear'|'keep'|'pen', arg) for a phrase air-draw owns, else (None, None)."""
    t = (text or "").strip()
    if START_RE.match(t):
        return "start", None
    if STOP_RE.match(t):
        return "stop", None
    if CLEAR_RE.match(t):
        return "clear", None
    m = PEN_RE.match(t)
    if m:
        return "pen", PENS[m.group("c").lower()]
    if KEEP_RE.match(t):
        return "keep", None
    return None, None
