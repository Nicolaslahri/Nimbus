"""Pure geometry for the posture and break coach. No numpy, no camera, no mediapipe: plain tuples in, numbers out.

Landmarks are the normalised points MediaPipe returns: (x, y) or (x, y, z), x and y in 0..1 of the frame width and
height, y growing downwards, z a depth in roughly the same scale as x (smaller means nearer the camera). `aspect` is
frame width / frame height, so an angle measured on a 640x480 picture is the angle a person would see.

Everything here describes the user's own sitting position. It makes no judgement about the person.
"""
import math
from collections import deque
from dataclasses import dataclass

# MediaPipe Pose landmark indices
POSE_NOSE, POSE_LEFT_EAR, POSE_RIGHT_EAR, POSE_LEFT_SHOULDER, POSE_RIGHT_SHOULDER = 0, 7, 8, 11, 12
# MediaPipe Face Landmarker (478 points) indices
FACE_NOSE_TIP, FACE_RIGHT_CHEEK, FACE_LEFT_CHEEK = 1, 234, 454
FACE_RIGHT_EYE = (33, 160, 158, 133, 153, 144)    # corner, upper, upper, corner, lower, lower
FACE_LEFT_EYE = (362, 385, 387, 263, 373, 380)

DEFAULT_ASPECT = 4 / 3
BLINK_CLOSED = 0.21      # eye aspect ratio below this counts as closed
BLINK_OPEN = 0.25        # and back above this counts as open again (hysteresis keeps noise from counting twice)
AWAY_TURN = 0.30         # head turned this far (fraction of face width) counts as looking away


def _xy(p) -> tuple:
    return float(p[0]), float(p[1])


def _z(p):
    return float(p[2]) if len(p) > 2 and p[2] is not None else None


def _dist_px(a, b, aspect: float) -> float:
    """Distance in 'picture height' units, so x is stretched by the aspect ratio."""
    return math.hypot((a[0] - b[0]) * aspect, a[1] - b[1])


def shoulder_tilt_deg(left, right, aspect: float = DEFAULT_ASPECT) -> float:
    """How far the line between the shoulders leans from level, in degrees, 0 to 90. Mirror-proof (left and right
    can be in either order)."""
    (x1, y1), (x2, y2) = _xy(left), _xy(right)
    return math.degrees(math.atan2(abs(y1 - y2), abs(x1 - x2) * aspect))


def shoulder_width(left, right, aspect: float = DEFAULT_ASPECT) -> float:
    """Shoulder width in picture-height units (the unit the forward offset is measured against)."""
    return _dist_px(_xy(left), _xy(right), aspect)


def head_forward_offset(left_ear, right_ear, left_shoulder, right_shoulder, aspect: float = DEFAULT_ASPECT):
    """How far the ears sit ahead of the shoulders towards the screen, as a fraction of shoulder width. Positive
    means the head is forward, 0 is stacked over the shoulders. Uses depth (z); None when depth is missing or the
    shoulders are too close together to measure."""
    zs = [_z(p) for p in (left_ear, right_ear, left_shoulder, right_shoulder)]
    if any(z is None for z in zs):
        return None
    w = shoulder_width(left_shoulder, right_shoulder, aspect) / aspect   # width in picture-width units, like z
    if w < 1e-6:
        return None
    ear_z = (zs[0] + zs[1]) / 2
    sh_z = (zs[2] + zs[3]) / 2
    return (sh_z - ear_z) / w


def face_size_ratio(left_cheek, right_cheek) -> float:
    """Width of the face as a fraction of the frame width: a stand-in for how close the user sits to the screen."""
    return abs(left_cheek[0] - right_cheek[0])


def head_turn_ratio(nose, left_cheek, right_cheek):
    """Nose position across the face, -0.5 to 0.5 (0 facing the screen). None for a degenerate face."""
    w = abs(left_cheek[0] - right_cheek[0])
    if w < 1e-6:
        return None
    mid = (left_cheek[0] + right_cheek[0]) / 2
    return (nose[0] - mid) / w


def eye_aspect_ratio(pts) -> float:
    """Soukupova and Cech eye aspect ratio from six points (corner, upper, upper, corner, lower, lower): about 0.3
    for an open eye and under 0.2 for a closed one."""
    p1, p2, p3, p4, p5, p6 = (_xy(p) for p in pts)
    horizontal = math.dist(p1, p4)
    if horizontal < 1e-9:
        return 0.0
    return (math.dist(p2, p6) + math.dist(p3, p5)) / (2.0 * horizontal)


def mean_eye_aspect_ratio(left_pts, right_pts) -> float:
    return (eye_aspect_ratio(left_pts) + eye_aspect_ratio(right_pts)) / 2


class BlinkDetector:
    """Counts closed-then-open transitions of the eye aspect ratio and keeps their times for a rolling window.

    The coach looks once every 2 s, and a blink is shorter than that, so at the coach's pace this is a rough
    estimate: treat the rate as a trend, never a measurement. Only counts and times are kept, in memory."""

    def __init__(self, window_s: float = 300.0) -> None:
        self.window_s = window_s
        self._closed = False
        self._times: deque = deque()

    def feed(self, ear, now: float) -> bool:
        """One eye-aspect-ratio sample. True when this sample completes a blink."""
        blink = False
        if ear is not None:
            if not self._closed and ear < BLINK_CLOSED:
                self._closed = True
            elif self._closed and ear > BLINK_OPEN:
                self._closed = False
                self._times.append(now)
                blink = True
        while self._times and now - self._times[0] > self.window_s:
            self._times.popleft()
        return blink

    def rate_per_min(self, now: float):
        """Blinks per minute, averaged over the rolling window."""
        while self._times and now - self._times[0] > self.window_s:
            self._times.popleft()
        return len(self._times) * 60.0 / self.window_s


@dataclass
class Observation:
    """Everything one frame tells us, as numbers. No pixels."""
    present: bool = False
    tilt: float | None = None        # shoulder tilt, degrees
    forward: float | None = None     # head forward offset, fraction of shoulder width
    face: float | None = None        # face width / frame width
    turn: float | None = None        # head turn ratio
    ear: float | None = None         # eye aspect ratio, both eyes averaged


def observe(pose, face, aspect: float = DEFAULT_ASPECT) -> Observation:
    """Landmarks of one person (pose: 33 points or None, face: 468+ points or None) to an Observation. A person is
    present when either was found."""
    obs = Observation(present=bool(pose) or bool(face))
    if pose and len(pose) > POSE_RIGHT_SHOULDER:
        ls, rs = pose[POSE_LEFT_SHOULDER], pose[POSE_RIGHT_SHOULDER]
        obs.tilt = shoulder_tilt_deg(ls, rs, aspect)
        obs.forward = head_forward_offset(pose[POSE_LEFT_EAR], pose[POSE_RIGHT_EAR], ls, rs, aspect)
    if face and len(face) > FACE_LEFT_CHEEK:
        obs.face = face_size_ratio(face[FACE_LEFT_CHEEK], face[FACE_RIGHT_CHEEK])
        obs.turn = head_turn_ratio(face[FACE_NOSE_TIP], face[FACE_LEFT_CHEEK], face[FACE_RIGHT_CHEEK])
        obs.ear = mean_eye_aspect_ratio([face[i] for i in FACE_LEFT_EYE], [face[i] for i in FACE_RIGHT_EYE])
    return obs


# --------------------------------------------------------------------------- the user's own thresholds
DEFAULT_TILT_DEG = 8.0
DEFAULT_FORWARD = 0.50
DEFAULT_CLOSE_FACE = 0.42
TILT_MARGIN_DEG = 6.0      # leaning this much more than your own good posture counts as slouching
FORWARD_MARGIN = 0.25
CLOSE_FACTOR = 1.25        # a face 25% wider than at your own good distance counts as too close


@dataclass
class Baseline:
    """The user's own good posture, from a short calibration. Three numbers; no picture."""
    tilt: float = 0.0
    forward: float = 0.0
    face: float = 0.0


@dataclass
class Thresholds:
    tilt: float = DEFAULT_TILT_DEG
    forward: float = DEFAULT_FORWARD
    close: float = DEFAULT_CLOSE_FACE


def thresholds_for(baseline: Baseline | None) -> Thresholds:
    """Without a baseline, fixed defaults. With one, each limit sits a margin beyond the user's own good posture."""
    if baseline is None:
        return Thresholds()
    return Thresholds(tilt=baseline.tilt + TILT_MARGIN_DEG,
                      forward=baseline.forward + FORWARD_MARGIN,
                      close=baseline.face * CLOSE_FACTOR if baseline.face > 0 else DEFAULT_CLOSE_FACE)


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return None
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def baseline_from(observations) -> Baseline | None:
    """Median of the samples where the user was found. None when there are fewer than 3 usable samples. A metric
    that was never measured falls back to the default's own centre so thresholds stay sane."""
    obs = [o for o in observations if o.present]
    if len(obs) < 3:
        return None
    tilt = _median([o.tilt for o in obs if o.tilt is not None])
    fwd = _median([o.forward for o in obs if o.forward is not None])
    face = _median([o.face for o in obs if o.face is not None])
    if tilt is None and face is None:
        return None
    return Baseline(tilt=tilt if tilt is not None else DEFAULT_TILT_DEG - TILT_MARGIN_DEG,
                    forward=fwd if fwd is not None else DEFAULT_FORWARD - FORWARD_MARGIN,
                    face=face if face is not None else DEFAULT_CLOSE_FACE / CLOSE_FACTOR)


def is_slouching(obs: Observation, th: Thresholds) -> bool:
    return bool(obs.present and ((obs.tilt is not None and obs.tilt > th.tilt)
                                 or (obs.forward is not None and obs.forward > th.forward)))


def is_too_close(obs: Observation, th: Thresholds) -> bool:
    return bool(obs.present and obs.face is not None and obs.face >= th.close)


def is_looking_away(obs: Observation) -> bool:
    """Not at the screen: nobody in front of the camera, or the head turned well to one side."""
    if not obs.present:
        return True
    return obs.turn is not None and abs(obs.turn) >= AWAY_TURN
