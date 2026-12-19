"""Reframe track: face-follow keyframes for footage the user owns, from a video FILE.

This is analysis only. It never touches the live camera, so it needs no camera indicator and no broker, but it does run
face detection, so it is gated by the same consent store as every other camera feature (entry 'reframe-track') and by
the kill switch. Nothing is recognised or identified: the detector says "a face is here, this big", nothing more.

How it works, in plain words:
  1. Sample the clip at 5 frames a second (OpenCV reads the file; nothing is decoded twice, nothing is uploaded).
  2. Per sample, take the largest face (MediaPipe face detection, optional dependency, lazy import).
  3. Fill gaps: a short gap holds the last place; after a full second without a face the crop holds, then eases to the
     centre of the frame.
  4. Smooth the centre path (One-Euro filter), then a dead zone so small movement does not pan at all.
  5. Clamp so the crop window never leaves the frame, thin to a handful of keyframes.
  6. Output numbers only, for 9:16, 1:1 and 4:5. No frame is kept.

Keyframe format (the same shape editing/reframe.py reads: "t" seconds and "v" = Premiere Position, so
editing.reframe.position_at works on it directly; zoom.py's Scale/Position vocabulary is the rest):
    {"t": seconds, "cx": 0..1, "cy": 0..1, "zoom": >=1, "scale": Motion Scale percent, "v": [Position x, Position y]}
cx and cy are where the crop's centre sits on the source picture; zoom 1 is the widest crop of that shape.

The result JSON is only written by save_json(..., confirmed=True), which the feature calls after the user presses the
button that asks for it.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass

from . import consent, kill
from .errors import CameraError

FEATURE_ID = "reframe-track"

ASPECTS = {"9:16": 9 / 16, "1:1": 1.0, "4:5": 4 / 5}
SAMPLE_FPS = 5.0
GAP_HOLD_S = 1.0            # no face for longer than this: stop holding and head for the centre
EASE_S = 0.9                # how long the ease to the centre takes
DEAD_ZONE = 0.06            # share of the crop's size the target may drift before the crop moves at all
SAFE_MARGIN = 0.004         # the crop edge never comes closer than this to the picture edge when there is room to spare
MIN_FACE = 0.03             # a face narrower than this share of the picture is noise
HEADROOM = 0.08             # crop centre sits this share of the crop height below the face centre (face in the upper half)
FACE_TARGET = 0.34          # zoom mode: the face fills this share of the crop height
MAX_ZOOM = 2.0
KEY_TOL = 0.0025            # keyframes thinned until the path moves less than this (share of the picture) off the curve
MAX_KEYS = 60
DETECT_WIDTH = 480          # frames are shrunk to this width before detection
MAX_SAMPLES = 3000          # 10 minutes at 5 fps; longer files are sampled more sparsely, never above this
JSON_SUFFIX = ".reframe-track.json"


# ================================================================ consent

def require_consent() -> None:
    """Same gate as the live features, for symmetry: kill switch clear and 'reframe-track' granted."""
    if kill.is_tripped():
        raise CameraError("killed")
    if not consent.is_granted(FEATURE_ID):
        raise CameraError("no consent")


# ================================================================ small maths

def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def crop_size(src_w: float, src_h: float, aspect: float, zoom: float = 1.0) -> tuple[float, float]:
    """(width, height) of the widest crop of this shape, as shares of the source picture, divided by the zoom."""
    if src_w / src_h >= aspect:
        ph = src_h
        pw = ph * aspect
    else:
        pw = src_w
        ph = pw / aspect
    z = max(1.0, zoom)
    return pw / src_w / z, ph / src_h / z


def clamp_centre(c: float, size: float, margin: float = SAFE_MARGIN) -> float:
    """Centre on one axis that keeps a window of this size inside 0..1 (centred when there is no room to move)."""
    lo, hi = size / 2 + margin, 1 - size / 2 - margin
    if lo >= hi:
        return 0.5
    return clamp(c, lo, hi)


def smoothstep(u: float) -> float:
    u = clamp(u, 0.0, 1.0)
    return u * u * (3 - 2 * u)


def std(xs: list[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def velocities(values: list[float], times: list[float]) -> list[float]:
    return [(values[i] - values[i - 1]) / (times[i] - times[i - 1]) for i in range(1, len(values)) if times[i] > times[i - 1]]


# ================================================================ the path

def fill_gaps(times: list[float], faces: list, hold_s: float = GAP_HOLD_S, ease_s: float = EASE_S,
              centre=(0.5, 0.5)) -> list[tuple[float, float, float]]:
    """One (x, y, face height) per sample. faces: (cx, cy, w, h) in source shares, or None.
    A gap holds the last place for hold_s, then eases to the centre over ease_s (and stays there). Samples before the
    first face take its place when it is within hold_s, else the centre. face height at the centre is the last known."""
    n = len(times)
    out: list[tuple[float, float, float]] = [(centre[0], centre[1], 0.0)] * n
    last_i = None
    first = next((i for i in range(n) if faces[i]), None)
    for i in range(n):
        f = faces[i]
        if f:
            out[i] = (f[0], f[1], f[3])
            last_i = i
            continue
        if last_i is None:
            if first is not None and times[first] - times[i] <= hold_s:
                ff = faces[first]
                out[i] = (ff[0], ff[1], ff[3])
            continue
        lf = faces[last_i]
        gap = times[i] - times[last_i]
        if gap <= hold_s:
            out[i] = (lf[0], lf[1], lf[3])
        else:
            u = smoothstep((gap - hold_s) / max(ease_s, 1e-6))
            out[i] = (lf[0] + (centre[0] - lf[0]) * u, lf[1] + (centre[1] - lf[1]) * u, lf[3])
    return out


def one_euro(values: list[float], times: list[float], min_cutoff: float = 0.4, beta: float = 0.25,
             d_cutoff: float = 1.0) -> list[float]:
    """One-Euro filter: heavy smoothing while the subject is still, light smoothing when it moves fast."""
    if not values:
        return []

    def alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    out = [values[0]]
    dx_hat, x_hat = 0.0, values[0]
    for i in range(1, len(values)):
        dt = max(times[i] - times[i - 1], 1e-3)
        dx = (values[i] - x_hat) / dt
        dx_hat += alpha(d_cutoff, dt) * (dx - dx_hat)
        cutoff = min_cutoff + beta * abs(dx_hat)
        x_hat += alpha(cutoff, dt) * (values[i] - x_hat)
        out.append(x_hat)
    return out


def dead_zone(values: list[float], zone: float) -> list[float]:
    """The value stays put until the input is more than `zone` away; then it follows, trailing by `zone`."""
    if not values:
        return []
    held = values[0]
    out = []
    for v in values:
        if v - held > zone:
            held = v - zone
        elif held - v > zone:
            held = v + zone
        out.append(held)
    return out


def rdp(points: list[tuple], tol: float) -> list[tuple]:
    """Ramer-Douglas-Peucker over (t, a, b, c...) tuples: keeps the points a straight line between kept ones misses by more than tol."""
    if len(points) <= 2:
        return list(points)
    keep = {0, len(points) - 1}
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        pa, pb = points[a], points[b]
        worst, wi = -1.0, None
        for i in range(a + 1, b):
            u = (points[i][0] - pa[0]) / (pb[0] - pa[0]) if pb[0] > pa[0] else 0.0
            e = max(abs(points[i][k] - (pa[k] + (pb[k] - pa[k]) * u)) for k in range(1, len(pa)))
            if e > worst:
                worst, wi = e, i
        if wi is not None and worst > tol:
            keep.add(wi)
            stack += [(a, wi), (wi, b)]
    return [points[i] for i in sorted(keep)]


def thin(points: list[tuple], tol: float = KEY_TOL, max_keys: int = MAX_KEYS) -> list[tuple]:
    t = tol
    for _ in range(40):
        keys = rdp(points, t)
        if len(keys) <= max_keys:
            return keys
        t *= 1.4
    return rdp(points, t)


def premiere_position(cx: float, cy: float, zoom: float, src_w: float, src_h: float, aspect: float) -> tuple[float, float, float]:
    """(Position x, Position y, Motion Scale percent) that make a sequence frame of this shape show the crop centred on
    (cx, cy). Same maths as editing.reframe.Framing with the anchor in the middle (a test checks the two agree)."""
    cw0, ch0 = crop_size(src_w, src_h, aspect)
    seq_w, seq_h = cw0 * src_w, ch0 * src_h            # the sequence frame, in pixels, at zoom 1
    scale = max(seq_w / src_w, seq_h / src_h) * 100.0 * max(1.0, zoom)
    size = (src_w * scale / 100.0 / seq_w, src_h * scale / 100.0 / seq_h)
    pos = []
    for c, s in zip((cx, cy), size):
        if s > 1.01:
            lo, hi = 1 - 0.5 * s, 0.5 * s
            pos.append(clamp(0.5 - (c - 0.5) * s, lo, hi))
        else:
            pos.append(0.5)
    return pos[0], pos[1], scale


def plan_track(times: list[float], faces: list, src_w: float, src_h: float, aspect: float, *, mode: str = "follow",
               dead: float = DEAD_ZONE, margin: float = SAFE_MARGIN, tol: float = KEY_TOL,
               max_keys: int = MAX_KEYS) -> list[dict]:
    """The keyframes for one crop shape. mode 'follow' keeps the crop width fixed; 'zoom' also eases the zoom so the
    face keeps a steady share of the crop. Every crop window stays inside the picture."""
    if not times:
        return []
    cw0, ch0 = crop_size(src_w, src_h, aspect)
    path = fill_gaps(times, faces)
    xs = [p[0] for p in path]
    ys = [p[1] for p in path]
    if mode == "zoom":
        zs = []
        for p in path:
            face_share = p[2] / ch0 if p[2] > 0 else 0.0           # face height as a share of the widest crop
            zs.append(clamp(FACE_TARGET / face_share, 1.0, MAX_ZOOM) if face_share > 0 else 1.0)
        zs = dead_zone(one_euro(zs, times, 0.25, 0.1), 0.04)
        zs = [clamp(z, 1.0, MAX_ZOOM) for z in zs]
    else:
        zs = [1.0] * len(times)
    xs = one_euro(xs, times)
    ys = one_euro(ys, times)
    # the dead zone is a share of the (average) crop size, so a close-up crop is not twitchier than a wide one
    mz = sum(zs) / len(zs)
    xs = dead_zone(xs, dead * cw0 / mz)
    ys = dead_zone(ys, dead * ch0 / mz)
    pts = []
    for i, t in enumerate(times):
        cw, ch = cw0 / zs[i], ch0 / zs[i]
        cx = clamp_centre(xs[i], cw, margin)
        cy = clamp_centre(ys[i] + (HEADROOM * ch if mode == "zoom" else 0.0), ch, margin)
        pts.append((round(t, 3), cx, cy, zs[i]))
    keep = thin(pts, tol, max_keys)
    out = []
    for t, cx, cy, z in keep:
        px, py, scale = premiere_position(cx, cy, z, src_w, src_h, aspect)
        out.append({"t": round(t, 3), "cx": round(cx, 5), "cy": round(cy, 5), "zoom": round(z, 4),
                    "scale": round(scale, 3), "v": [round(px, 6), round(py, 6)]})
    return out


def build_result(path: str, info: dict, times: list[float], faces: list, aspects=("9:16", "1:1", "4:5"),
                 mode: str = "follow") -> dict:
    """Everything the card, the Premiere apply and the JSON file need. Numbers only: no frames."""
    w, h = float(info["width"]), float(info["height"])
    tracks = {}
    for name in aspects:
        if name not in ASPECTS:
            raise CameraError(f"unknown shape {name!r}: use 9:16, 1:1 or 4:5")
        cw, ch = crop_size(w, h, ASPECTS[name])
        tracks[name] = {"aspect": round(ASPECTS[name], 6), "crop": {"w": round(cw, 5), "h": round(ch, 5)},
                        "keyframes": plan_track(times, faces, w, h, ASPECTS[name], mode=mode)}
    seen = sum(1 for f in faces if f)
    return {"version": 1, "kind": "nimbus-reframe-track", "mode": mode, "sample_fps": SAMPLE_FPS,
            "source": {"name": os.path.basename(path), "path": os.path.abspath(path), "width": int(w), "height": int(h),
                       "fps": round(float(info.get("fps") or 0), 3), "duration": round(float(info.get("duration") or 0), 3)},
            "coverage": round(seen / len(faces), 3) if faces else 0.0, "tracks": tracks}


def summary(track: dict) -> dict:
    """What the card's mini timeline shows: key count and the time span they cover."""
    ks = track.get("keyframes") or []
    return {"keys": len(ks), "start": ks[0]["t"] if ks else 0.0, "end": ks[-1]["t"] if ks else 0.0}


def window_keys(keys: list[dict], start: float, length: float, speed: float = 1.0) -> list[dict]:
    """The part of a keyframe list a timeline clip shows, in seconds into the clip: source time start..start+length.
    The two ends are interpolated so the clip is covered from its first to its last frame."""
    speed = abs(speed) or 1.0
    if not keys:
        return []
    end = start + length

    def at(t: float) -> dict:
        if t <= keys[0]["t"]:
            return dict(keys[0])
        for a, b in zip(keys, keys[1:]):
            if t <= b["t"]:
                u = (t - a["t"]) / (b["t"] - a["t"]) if b["t"] > a["t"] else 1.0
                row = {k: a[k] + (b[k] - a[k]) * u for k in ("cx", "cy", "zoom", "scale")}
                row["v"] = [a["v"][i] + (b["v"][i] - a["v"][i]) * u for i in (0, 1)]
                return row
        return dict(keys[-1])

    inside = [k for k in keys if start < k["t"] < end]
    rows = [dict(at(start), t=start)] + inside + [dict(at(end), t=end)]
    return [dict(r, t=round((r["t"] - start) / speed, 6)) for r in rows]


# ================================================================ reading the file (OpenCV, optional)

INSTALL_HINT = ("Reframe track needs OpenCV and MediaPipe: pip install opencv-python mediapipe. "
                "Nimbus does not install them without asking.")


def _cv2():
    try:
        import cv2  # noqa: PLC0415
        return cv2
    except ImportError:
        raise CameraError(INSTALL_HINT) from None


class VideoFile:
    """Frames from a file at a steady rate, newest last. Only the sample being looked at is in memory."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.cap = None
        self.info: dict = {}

    def __enter__(self):
        cv2 = _cv2()
        if not os.path.isfile(self.path):
            raise CameraError(f"I cannot find {self.path}")
        self.cap = cv2.VideoCapture(self.path)
        if not self.cap.isOpened():
            raise CameraError(f"I cannot open {os.path.basename(self.path)} as a video")
        fps = float(self.cap.get(cv2.CAP_PROP_FPS) or 0) or 30.0
        n = float(self.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        self.info = {"width": int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0), "height": int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0),
                     "fps": fps, "duration": n / fps if n > 0 else 0.0}
        if not self.info["width"] or not self.info["height"]:
            raise CameraError(f"{os.path.basename(self.path)} has no picture size I can read")
        return self

    def __exit__(self, *exc) -> None:
        if self.cap is not None:
            self.cap.release()
            self.cap = None

    def samples(self, rate: float = SAMPLE_FPS):
        """Yield (seconds, BGR frame shrunk for detection) at `rate` a second."""
        cv2 = _cv2()
        fps = self.info["fps"]
        total = self.info["duration"]
        step_s = 1.0 / rate
        if total and total / step_s > MAX_SAMPLES:
            step_s = total / MAX_SAMPLES
        next_t, i = 0.0, 0
        while True:
            t = i / fps
            if t + 1e-9 < next_t:
                if not self.cap.grab():
                    return
                i += 1
                continue
            ok, frame = self.cap.read()
            if not ok:
                return
            i += 1
            h, w = frame.shape[:2]
            if w > DETECT_WIDTH:
                frame = cv2.resize(frame, (DETECT_WIDTH, max(1, round(h * DETECT_WIDTH / w))))
            yield t, frame
            next_t += step_s


class FaceDetector:
    """The largest face per frame with MediaPipe. Detection only: no landmarks, no recognition, no identity.
    detect(frame_bgr) -> (cx, cy, w, h) as shares of the picture, or None."""

    def __init__(self) -> None:
        self._det = None

    def _load(self):
        try:
            import mediapipe as mp  # noqa: PLC0415
        except ImportError:
            raise CameraError(INSTALL_HINT) from None
        sol = getattr(mp, "solutions", None)
        if sol is not None and hasattr(sol, "face_detection"):
            self._kind = "solutions"
            self._det = sol.face_detection.FaceDetection(model_selection=1, min_detection_confidence=0.5)
            return
        from mediapipe.tasks import python as mpt  # noqa: PLC0415
        from mediapipe.tasks.python import vision as mpv  # noqa: PLC0415
        from . import paths  # noqa: PLC0415
        model = os.path.join(paths.config_dir(), "models", "face_detector.tflite")
        if not os.path.exists(model):
            raise CameraError(f"missing face_detector.tflite in {os.path.dirname(model)}: download the BlazeFace short-range model "
                              "from the MediaPipe model page (Nimbus does not download it for you)")
        opts = mpv.FaceDetectorOptions(base_options=mpt.BaseOptions(model_asset_path=model), min_detection_confidence=0.5)
        self._kind = "tasks"
        self._det = mpv.FaceDetector.create_from_options(opts)

    def detect(self, frame_bgr):
        if self._det is None:
            self._load()
        import mediapipe as mp  # noqa: PLC0415
        h, w = frame_bgr.shape[:2]
        rgb = frame_bgr[:, :, ::-1].copy()
        boxes = []
        if self._kind == "solutions":
            res = self._det.process(rgb)
            for d in res.detections or []:
                b = d.location_data.relative_bounding_box
                boxes.append((b.xmin, b.ymin, b.width, b.height))
        else:
            res = self._det.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb))
            for d in res.detections:
                b = d.bounding_box
                boxes.append((b.origin_x / w, b.origin_y / h, b.width / w, b.height / h))
        boxes = [b for b in boxes if b[2] >= MIN_FACE]
        if not boxes:
            return None
        x, y, bw, bh = max(boxes, key=lambda b: b[2] * b[3])
        return (clamp(x + bw / 2, 0, 1), clamp(y + bh / 2, 0, 1), bw, bh)

    def close(self) -> None:
        if self._det is not None and hasattr(self._det, "close"):
            self._det.close()
        self._det = None


# ================================================================ the whole job

def track_file(path: str, aspects=("9:16", "1:1", "4:5"), mode: str = "follow", *, detector=None, source=None,
               stopped=None, progress=None) -> dict:
    """Analyse a video file and return the result dict (numbers only). `detector` has detect(frame) -> (cx, cy, w, h) | None
    and `source` is a context manager with .info and .samples(); both default to OpenCV and MediaPipe."""
    require_consent()
    if mode not in ("follow", "zoom"):
        raise CameraError("mode is follow or zoom")
    det = detector or FaceDetector()
    src = source or VideoFile(path)
    times, faces = [], []
    try:
        with src as video:
            total = max(video.info.get("duration") or 0.0, 1e-6)
            for t, frame in video.samples(SAMPLE_FPS):
                if stopped and stopped():
                    raise CameraError("stopped")
                if kill.is_tripped():
                    raise CameraError("killed")
                times.append(t)
                f = det.detect(frame)
                faces.append(tuple(float(x) for x in f) if f else None)
                if progress and len(times) % 10 == 0:
                    progress(f"Looking at the clip, {min(99, int(100 * t / total))} percent")
            info = dict(video.info)
    finally:
        if detector is None and hasattr(det, "close"):
            det.close()
    if not times:
        raise CameraError("the clip has no frames I can read")
    return build_result(path, info, times, faces, aspects, mode)


# ================================================================ writing (only after the user said yes)

def json_path_for(clip_path: str) -> str:
    base, _ = os.path.splitext(os.path.abspath(clip_path))
    return base + JSON_SUFFIX


def save_json(result: dict, path: str | None = None, *, confirmed: bool = False) -> str:
    """Write the result next to the clip. Refuses unless the user confirmed; the file holds numbers only."""
    if confirmed is not True:
        raise CameraError("not confirmed: nothing was written")
    path = path or json_path_for(result["source"]["path"])
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".reframe-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def preview_still(path: str, result: dict, aspect: str, out_path: str, *, width: int = 640) -> str:
    """Draw the crop path over one scaled still from the middle of the clip, and save it as a PNG at out_path.
    The caller owns out_path (a temporary file, removed when the card goes away). Needs OpenCV."""
    cv2 = _cv2()
    with VideoFile(path) as v:
        cap = v.cap
        n = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        if n > 1:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(n // 2))
        ok, frame = cap.read()
        if not ok:
            raise CameraError("I could not read a picture from the clip for the preview")
    h, w = frame.shape[:2]
    img = cv2.resize(frame, (width, max(1, round(h * width / w))))
    ih, iw = img.shape[:2]
    track = result["tracks"][aspect]
    keys = track["keyframes"]
    cw, ch = track["crop"]["w"], track["crop"]["h"]
    pts = [(int(k["cx"] * iw), int(k["cy"] * ih)) for k in keys]
    for a, b in zip(pts, pts[1:]):
        cv2.line(img, a, b, (146, 231, 145), 2, cv2.LINE_AA)
    for p in pts:
        cv2.circle(img, p, 3, (255, 255, 255), -1, cv2.LINE_AA)
    for k, col in ((keys[0], (250, 228, 131)), (keys[-1], (255, 170, 189))):
        z = k.get("zoom", 1.0) or 1.0
        x0, y0 = int((k["cx"] - cw / z / 2) * iw), int((k["cy"] - ch / z / 2) * ih)
        x1, y1 = int((k["cx"] + cw / z / 2) * iw), int((k["cy"] + ch / z / 2) * ih)
        cv2.rectangle(img, (x0, y0), (x1, y1), col, 2, cv2.LINE_AA)
    if not cv2.imwrite(out_path, img):
        raise CameraError("I could not write the preview picture")
    return out_path


@dataclass
class ReadyCheck:
    ok: bool
    why: str = ""


def ready() -> ReadyCheck:
    """Can this machine run the analysis? (Imports only; opens nothing.)"""
    import importlib.util  # noqa: PLC0415
    missing = [m for m in ("cv2", "mediapipe") if importlib.util.find_spec(m) is None]
    return ReadyCheck(not missing, INSTALL_HINT if missing else "")
