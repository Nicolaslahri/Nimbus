"""Reframe skill: keep the subject in frame when a clip's shape does not match the sequence (16:9 footage in a 9:16 sequence).

How it works, in plain words:
  1. Sample the clip's source with ONE ffmpeg pass: small JPEG frames (for face detection) and tiny grey frames (for
     movement and hard cuts). Nothing is rendered or exported.
  2. Find faces with OpenCV (a short worker script run in whichever Python has it; media_tools installs it on demand).
     No OpenCV or no face: follow where the picture moves; no movement either: centre. The message says which.
  3. Pick the subject (largest face, kept consistent over time, or the left/right person), fill short gaps, smooth the
     path like a camera operator (smoothing, a dead zone so the camera does not twitch, a speed limit), and thin it to a
     handful of keyframes. A hard cut inside the clip becomes a jump, not a slow pan across two shots.
  4. Set the clip's Motion Scale so the picture fills the frame, then Position keyframes so the subject stays framed.
     One bridge call (nimbusReframeApply in host/nimbus/reframe.jsx); every value is read back.

Words: "source coordinates" are 0..1 across the original picture; "frame coordinates" are 0..1 across the sequence frame.
Position is Premiere's normalised frame space ((0.5, 0.5) is the centre); a source point u shows at
    frame = position + (u - anchor) * size        where size = source pixels * scale / 100 / sequence pixels.

For other skills (for example caption placement):
    face_boxes(ctx, clip=None, at=None)   -> {"faces": [{x, y, w, h, cx, cy}], "caption": {"band": "bottom", "y": 0.8}, ...}
    (the tool reframe_faces does the same for the AI). Boxes are in frame coordinates at the current Motion, so they say
    where the face really is on screen right now.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time

from .core import NeedsApproval, SkillError, command, num, tool, track as parse_track

# ================================================================ settings

SAMPLE_RATE = 4.0           # frames looked at per second of clip
MAX_SAMPLES = 400           # long clips are sampled more sparsely, never above this
FRAME_WIDTH = 384           # pixels wide for face detection: plenty for a face, cheap to decode
TINY = (64, 36)             # movement frames
MIN_FACE = 0.03             # a face narrower than this share of the frame is noise
MAX_GAP = 1.5               # seconds: a gap in detections shorter than this is bridged by interpolation
CUT_DIFF = 28.0             # mean grey difference (0..255) between two samples that means a hard cut
HEADROOM = 0.42             # where the face sits down the frame when there is vertical room (0 top .. 1 bottom)
KEY_TOL = 0.004             # frame fraction: keyframes are thinned until the path moves less than this off the curve
MAX_KEYS = 60               # keyframes per clip
APPROVAL_CLIPS = 6          # more clips than this at once asks first
KEY_ORIGIN = os.environ.get("NIMBUS_REFRAME_KEY_ORIGIN", "source")   # where Premiere counts keyframe time from

# smoothing presets: gaussian sigma (s), dead zone (share of the visible width), speed limit (visible widths per second)
SMOOTHING = {
    "tight": {"sigma": 0.30, "dead": 0.06, "speed": 1.2},
    "normal": {"sigma": 0.60, "dead": 0.12, "speed": 0.6},
    "smooth": {"sigma": 1.20, "dead": 0.20, "speed": 0.35},
}
_SMOOTH_WORDS = {"tight": "tight", "tighter": "tight", "responsive": "tight", "fast": "tight", "quick": "tight",
                 "normal": "normal", "default": "normal", "medium": "normal", "natural": "normal",
                 "smooth": "smooth", "smoother": "smooth", "cinematic": "smooth", "slow": "smooth", "gentle": "smooth", "steady": "smooth"}

_ASPECTS = {"9:16": 9 / 16, "vertical": 9 / 16, "portrait": 9 / 16, "tiktok": 9 / 16, "reels": 9 / 16, "shorts": 9 / 16,
            "instagram reels": 9 / 16, "youtube shorts": 9 / 16, "story": 9 / 16, "stories": 9 / 16,
            "1:1": 1.0, "square": 1.0, "4:5": 4 / 5, "instagram portrait": 4 / 5, "16:9": 16 / 9, "landscape": 16 / 9,
            "widescreen": 16 / 9, "horizontal": 16 / 9, "4:3": 4 / 3}

# What we changed, to undo it: (media, start, track) -> {"scale", "position"} from before the first reframe. In memory only.
_BEFORE: dict = {}
_CACHE: dict = {}                    # analysis cache: (path, in, length, rate, detector) -> Analysis
_CACHE_LOCK = threading.Lock()
_PY: dict = {}                       # the Python that has OpenCV, once found; "no_cv": (reason, when) after a miss


# ================================================================ pure math (no Premiere, no files)

def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def parse_aspect(text) -> float | None:
    """'9:16', 'vertical', 'tiktok', 'square' -> width/height, else None."""
    if text is None or str(text).strip() == "":
        return None
    t = re.sub(r"\s+", " ", str(text).strip().lower())
    if t in _ASPECTS:
        return _ASPECTS[t]
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[:/x]\s*(\d+(?:\.\d+)?)", t)
    if m and float(m.group(2)) > 0 and float(m.group(1)) > 0:
        return float(m.group(1)) / float(m.group(2))
    raise SkillError(f"I do not know the shape {text!r}: use 9:16, 1:1, 4:5, 16:9 or vertical/square")


def parse_smoothing(word) -> dict:
    if word is None or str(word).strip() == "":
        return SMOOTHING["normal"]
    k = _SMOOTH_WORDS.get(re.sub(r"\s+", " ", str(word).strip().lower()))
    if not k:
        raise SkillError(f"smoothing is tight, normal or smooth (not {word!r})")
    return SMOOTHING[k]


def plan_samples(duration: float, rate: float = SAMPLE_RATE, cap: int = MAX_SAMPLES) -> tuple[float, int]:
    """(samples per second, number of samples) for a stretch of this many seconds."""
    d = max(0.0, float(duration))
    if d <= 0:
        return rate, 1
    if d < 2.0:
        rate = max(rate, 8.0)            # a very short clip still gets a few looks
    n = int(d * rate)
    if n > cap:
        rate, n = cap / d, cap
    return rate, max(1, n)


def hypot(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def pick_subject(frames: list[list[tuple]], prefer: str = "auto") -> list[tuple | None]:
    """One face per sample from each sample's candidate boxes (cx, cy, w, h), all 0..1 of the picture.
    auto: the biggest face, kept on the same person over time (a nearby face beats a slightly bigger one far away);
    left / right: the left- or right-most face."""
    out, prev, since = [], None, 99
    for boxes in frames:
        boxes = [b for b in boxes if b[2] >= MIN_FACE and b[3] >= MIN_FACE]
        if not boxes:
            out.append(None)
            since += 1
            continue
        if prefer == "left":
            b = min(boxes, key=lambda b: b[0])
        elif prefer == "right":
            b = max(boxes, key=lambda b: b[0])
        else:
            def score(b, prev=prev, since=since):
                s = b[2] * b[3]
                if prev is not None and since <= 8:
                    s *= math.exp(-(hypot(b, prev) / 0.25) ** 2)
                return s
            b = max(boxes, key=score)
        out.append(b)
        prev, since = b, 0
    return out


def reject_isolated(points: list, window: int = 3, dist: float = 0.2) -> list:
    """A face seen once with no other detection near it in space and time is most likely a false hit: drop it.
    With three or fewer detections in all, nothing is dropped (a short clip has no spare evidence)."""
    found = [i for i, p in enumerate(points) if p]
    if len(found) <= 3:
        return list(points)
    out = list(points)
    for i in found:
        if not any(j != i and abs(j - i) <= window and hypot(points[j], points[i]) <= dist for j in found):
            out[i] = None
    return out


def fill_path(faces: list, motion: list, times: list[float], max_gap: float = MAX_GAP, mode: str = "auto"):
    """The subject's (x, y) per sample, in source coordinates, with where each came from.
    -> (path, labels, method): labels are face / interp (bridged gap) / motion / hold; method is faces, motion or center."""
    n = len(times)
    use_faces = mode in ("auto", "face") and any(faces)
    use_motion = mode in ("auto", "motion") and any(motion)
    if mode == "center" or not (use_faces or use_motion):
        return [(0.5, 0.5)] * n, ["hold"] * n, "center"
    pts = [(f[0], f[1]) if (use_faces and f) else None for f in faces]
    path, labels = [None] * n, [None] * n
    idx = [i for i, p in enumerate(pts) if p]
    for i in range(n):
        if pts[i]:
            path[i], labels[i] = pts[i], "face"
            continue
        before = max([j for j in idx if j < i], default=None)
        after = min([j for j in idx if j > i], default=None)
        if before is not None and after is not None and times[after] - times[before] <= max_gap:
            u = (times[i] - times[before]) / (times[after] - times[before])
            path[i] = (pts[before][0] + (pts[after][0] - pts[before][0]) * u, pts[before][1] + (pts[after][1] - pts[before][1]) * u)
            labels[i] = "interp"
        elif use_motion and motion[i]:
            path[i], labels[i] = motion[i], "motion"
    # Anything left is a stretch with no face, no movement: hold the nearest known place.
    known = [i for i in range(n) if path[i]]
    if not known:
        return [(0.5, 0.5)] * n, ["hold"] * n, "center"
    for i in range(n):
        if not path[i]:
            j = min(known, key=lambda k: abs(k - i))
            path[i], labels[i] = path[j], "hold"
    return path, labels, ("faces" if idx else "motion")


def gauss(values: list[float], times: list[float], sigma: float) -> list[float]:
    """Zero-lag smoothing of a path sampled at uneven times (a gaussian window each side)."""
    if sigma <= 0 or len(values) < 3:
        return list(values)
    out = []
    for i, ti in enumerate(times):
        tot = acc = 0.0
        for j in range(i, -1, -1):
            dt = times[j] - ti
            if dt < -3 * sigma:
                break
            w = math.exp(-0.5 * (dt / sigma) ** 2)
            tot, acc = tot + w, acc + w * values[j]
        for j in range(i + 1, len(times)):
            dt = times[j] - ti
            if dt > 3 * sigma:
                break
            w = math.exp(-0.5 * (dt / sigma) ** 2)
            tot, acc = tot + w, acc + w * values[j]
        out.append(acc / tot)
    return out


def follow(values: list[float], times: list[float], dead: float, vmax: float) -> list[float]:
    """A virtual camera: it stays put while the subject is inside the dead zone, then glides after it at no more than
    vmax (source units per second), stopping as soon as the subject is back inside."""
    if not values:
        return []
    cam, out = values[0], [values[0]]
    for i in range(1, len(values)):
        dt = max(0.0, times[i] - times[i - 1])
        err = values[i] - cam
        if abs(err) > dead:
            want = err - math.copysign(dead * 0.5, err)
            cam += clamp(want, -vmax * dt, vmax * dt)
        out.append(cam)
    return out


def segments(n: int, breaks: list[int]) -> list[tuple[int, int]]:
    """[a, b) sample ranges split at the samples where a new shot starts."""
    cuts = [0] + sorted({b for b in breaks if 0 < b < n}) + [n]
    return [(cuts[i], cuts[i + 1]) for i in range(len(cuts) - 1)]


def simplify(points: list[tuple], tol: float, max_keys: int) -> list[tuple]:
    """Thin (t, x, y) points to the few that keep the path within tol (frame fraction) of the straight lines between
    keys; if that is still more than max_keys, tolerate more until it fits. Always keeps the first and last."""
    if len(points) <= 2:
        return list(points)

    def run(tol_):
        keep = {0, len(points) - 1}
        stack = [(0, len(points) - 1)]
        while stack:
            a, b = stack.pop()
            ta, xa, ya = points[a]
            tb, xb, yb = points[b]
            worst, wi = -1.0, None
            for i in range(a + 1, b):
                u = (points[i][0] - ta) / (tb - ta) if tb > ta else 0.0
                e = max(abs(points[i][1] - (xa + (xb - xa) * u)), abs(points[i][2] - (ya + (yb - ya) * u)))
                if e > worst:
                    worst, wi = e, i
            if wi is not None and worst > tol_:
                keep.add(wi)
                stack += [(a, wi), (wi, b)]
        return [points[i] for i in sorted(keep)]

    t = tol
    for _ in range(40):
        keys = run(t)
        if len(keys) <= max_keys:
            return keys
        t *= 1.4
    return run(t)


class Framing:
    """Where a clip sits in the sequence frame: source and sequence pixels, Scale (percent), Anchor Point (0..1)."""

    def __init__(self, src, seq, scale: float, anchor=(0.5, 0.5)):
        self.src, self.seq, self.scale, self.anchor = src, seq, float(scale), (float(anchor[0]), float(anchor[1]))
        self.size = (src[0] * self.scale / 100.0 / seq[0], src[1] * self.scale / 100.0 / seq[1])

    def has_room(self, axis: int) -> bool:
        """Can the picture move on this axis without showing an edge?"""
        return self.size[axis] > 1.01

    def bounds(self, axis: int) -> tuple[float, float]:
        """Position range that keeps the picture covering the frame on this axis."""
        a, s = self.anchor[axis], self.size[axis]
        return 1 - (1 - a) * s, a * s

    def centered(self, axis: int) -> float:
        """Position that puts the middle of the picture in the middle of the frame."""
        return 0.5 - (0.5 - self.anchor[axis]) * self.size[axis]

    def camera_range(self, axis: int, target: float) -> tuple[float, float]:
        """Where the camera (the source point shown at 'target' in the frame) may be: (low, high) in source coordinates."""
        s = self.size[axis]
        return target / s, 1 - (1 - target) / s

    def position(self, cam: float, axis: int, target: float) -> float:
        """Position that shows source point 'cam' at 'target' in the frame; clamped so no edge shows."""
        if not self.has_room(axis):
            return self.centered(axis)
        lo, hi = self.bounds(axis)
        return clamp(target - (cam - self.anchor[axis]) * self.size[axis], lo, hi)

    def where(self, u: float, v: float, position) -> tuple[float, float]:
        """Frame coordinates of the source point (u, v) at this Position."""
        return (position[0] + (u - self.anchor[0]) * self.size[0], position[1] + (v - self.anchor[1]) * self.size[1])


def fill_scale(src, seq) -> float:
    """Scale (percent) at which the source covers the whole sequence frame."""
    return max(seq[0] / src[0], seq[1] / src[1]) * 100.0


def plan_keys(times: list[float], path: list[tuple], breaks: list[int], fr: Framing, fps: float, smoothing: dict,
              headroom: float = HEADROOM, tol: float = KEY_TOL, max_keys: int = MAX_KEYS) -> list[tuple]:
    """The Position keyframes [(clip seconds, x, y)] that follow the subject path.
    times: seconds into the clip per sample; path: subject (x, y) in source coordinates per sample."""
    n = len(times)
    target = (0.5, clamp(headroom, 0.2, 0.8))
    rooms = [fr.has_room(0), fr.has_room(1)]
    snap = lambda t: round(t * fps) / fps  # noqa: E731
    all_keys: list[list[tuple]] = []
    for a, b in segments(n, breaks):
        ts = times[a:b]
        cols = []
        for ax in (0, 1):
            vals = [p[ax] for p in path[a:b]]
            if rooms[ax]:
                lo, hi = fr.camera_range(ax, target[ax])
                lo, hi = (lo, hi) if lo <= hi else (0.5, 0.5)
                vals = [clamp(v, lo, hi) for v in vals]
                width = 1.0 / fr.size[ax]                       # visible share of the picture on this axis
                vals = gauss(vals, ts, smoothing["sigma"])
                vals = follow(vals, ts, smoothing["dead"] * width, smoothing["speed"] * width)
                vals = gauss(vals, ts, smoothing["sigma"] * 0.5)
            cols.append([fr.position(v, ax, target[ax]) for v in vals])
        all_keys.append([(snap(ts[i]), cols[0][i], cols[1][i]) for i in range(len(ts))])
    first_t, last_t = 0.0, snap(max(times[-1], 1.0 / fps)) if times else 0.0
    t = tol
    for _ in range(30):
        keys: list[tuple] = []
        for si, seg in enumerate(all_keys):
            part = simplify(seg, t, max(2, max_keys))
            if si == 0:
                part = [(first_t, part[0][1], part[0][2])] + [k for k in part if k[0] > first_t]
            else:   # hold the old shot's last place until the frame before the cut, then jump
                hold = snap(part[0][0] - 1.0 / fps)
                if keys and hold > keys[-1][0] + 0.5 / fps:
                    keys.append((hold, keys[-1][1], keys[-1][2]))
            keys += [k for k in part if not keys or k[0] > keys[-1][0] + 0.5 / fps]
        if keys and keys[-1][0] < last_t - 0.5 / fps:
            keys.append((last_t, keys[-1][1], keys[-1][2]))
        if len(keys) <= max_keys:
            break
        t *= 1.4
    return keys


def is_static(keys: list[tuple], tol: float = KEY_TOL) -> bool:
    return all(abs(k[1] - keys[0][1]) <= tol and abs(k[2] - keys[0][2]) <= tol for k in keys)


def cut_indices(frames: list[bytes], thresh: float = CUT_DIFF) -> list[int]:
    """Samples where a new shot begins: the mean grey difference to the previous sample is above thresh."""
    out = []
    for i in range(1, len(frames)):
        a, b = frames[i - 1], frames[i]
        n = min(len(a), len(b))
        if n and sum(abs(a[k] - b[k]) for k in range(n)) / n > thresh:
            out.append(i)
    return out


def motion_centroids(frames: list[bytes], w: int, h: int, thresh: int = 18, min_frac: float = 0.01, cuts=()) -> list:
    """Where the picture moves, per sample, as (x, y) in 0..1, or None when almost nothing moved (or at a cut)."""
    n = len(frames)
    out: list = [None] * n
    for i in range(1, n):
        if i in cuts:
            continue
        a, b = frames[i - 1], frames[i]
        sx = sy = tot = changed = 0
        for k in range(min(len(a), len(b), w * h)):
            d = abs(a[k] - b[k])
            if d > thresh:
                changed += 1
                tot += d
                sx += d * (k % w)
                sy += d * (k // w)
        if tot and changed / (w * h) >= min_frac:
            out[i] = ((sx / tot + 0.5) / w, (sy / tot + 0.5) / h)
    if n > 1 and out[1] is not None and out[0] is None:
        out[0] = out[1]
    return out


def position_at(keys: list[dict], static, rel: float) -> list[float]:
    """Position at 'rel' seconds into the clip from keys [{"t": clip seconds, "v": [x, y]}] (linear between keys)."""
    if not keys:
        return list(static)
    if rel <= keys[0]["t"]:
        return list(keys[0]["v"])
    for a, b in zip(keys, keys[1:]):
        if rel <= b["t"]:
            u = (rel - a["t"]) / (b["t"] - a["t"]) if b["t"] > a["t"] else 1.0
            return [a["v"][i] + (b["v"][i] - a["v"][i]) * u for i in (0, 1)]
    return list(keys[-1]["v"])


def caption_band(boxes: list[dict]) -> dict:
    """Where captions fit without covering a face: the roomier of the bands above and below the faces (frame coordinates)."""
    on = [b for b in boxes if 0 <= b["cy"] <= 1]
    if not on:
        return {"band": "bottom", "y": 0.8}
    top, bottom = min(b["y"] for b in on), max(b["y"] + b["h"] for b in on)
    if 1.0 - bottom >= top:
        return {"band": "bottom", "y": round(clamp((bottom + 1.0) / 2, 0.55, 0.85), 3)}
    return {"band": "top", "y": round(clamp(top / 2, 0.12, 0.3), 3)}


# ================================================================ sampling the source (one ffmpeg pass)

class Analysis:
    """What was found in a stretch of source: per sample the time (source seconds), face boxes, movement, and cuts."""

    def __init__(self, times, faces, motion, breaks, detector, note="", clip_seconds=None):
        self.times, self.faces, self.motion, self.breaks = times, faces, motion, breaks
        self.detector, self.note = detector, note            # detector: "opencv" or "none"
        self.clip_seconds = clip_seconds or times                # seconds into the clip per sample

    def coverage(self) -> float:
        return sum(1 for f in self.faces if f) / max(1, len(self.faces))


WORKER = r'''
import sys, json, glob, os
for p in json.loads(sys.argv[1]):
    sys.path.insert(0, p)
try:
    import cv2
except Exception as e:
    print(json.dumps({"error": "OpenCV is not available: " + str(e)[:120]})); sys.exit(0)
folder = sys.argv[2]
base = cv2.data.haarcascades
front = cv2.CascadeClassifier(base + "haarcascade_frontalface_default.xml")
side = cv2.CascadeClassifier(base + "haarcascade_profileface.xml")
if front.empty():
    print(json.dumps({"error": "OpenCV has no face model"})); sys.exit(0)
out = []
for f in sorted(glob.glob(os.path.join(folder, "f*.jpg"))):
    g = cv2.imread(f, 0)
    if g is None:
        out.append([]); continue
    H, W = g.shape[:2]
    g = cv2.equalizeHist(g)
    m = max(14, int(W * 0.05))
    rects = [tuple(r) for r in front.detectMultiScale(g, 1.1, 5, minSize=(m, m))]
    if not rects and not side.empty():
        rects = [tuple(r) for r in side.detectMultiScale(g, 1.1, 5, minSize=(m, m))]
        if not rects:
            fl = cv2.flip(g, 1)
            rects = [(W - x - w, y, w, h) for (x, y, w, h) in side.detectMultiScale(fl, 1.1, 5, minSize=(m, m))]
    out.append([[(x + w / 2.0) / W, (y + h / 2.0) / H, float(w) / W, float(h) / H] for (x, y, w, h) in rects])
print(json.dumps({"frames": out}))
'''


def _python_candidates() -> list[str]:
    import video
    seen, out = set(), []
    for p in (video.venv_python(), sys.executable):
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _opencv_paths() -> list[str]:
    try:
        import media_tools
        p = media_tools.installed("opencv")
        return [str(p.parent)] if p else []
    except Exception:  # noqa: BLE001
        return []


def run_detector(folder: str, stopped=None) -> tuple[list | None, str]:
    """Face boxes per JPEG in folder -> (frames, "") or (None, why not). Tries each Python until one has OpenCV."""
    import video
    why = "OpenCV is not installed"
    for py in ([_PY["py"]] if _PY.get("py") else _python_candidates()):
        try:
            r = video._run([py, "-c", WORKER, json.dumps(_opencv_paths()), folder], timeout=240, stopped=stopped)
        except (OSError, video.VideoError) as e:
            why = str(e)[:100]
            continue
        line = (r.stdout or "").strip().splitlines()[-1:] or [""]
        try:
            data = json.loads(line[0])
        except ValueError:
            why = (r.stderr or "the face detector did not answer")[-120:]
            continue
        if "frames" in data:
            _PY["py"] = py
            return data["frames"], ""
        why = data.get("error", why)
    return None, why


def sample_source(path: str, start: float, length: float, rate: float, n: int, want_faces: bool, stopped=None):
    """ONE ffmpeg pass over [start, start+length] of the file: JPEGs (when want_faces) and tiny grey frames.
    -> (folder or None, tiny frames [bytes]). The caller deletes the folder."""
    import video
    folder = tempfile.mkdtemp(prefix="nimbus-reframe-")
    tw, th = TINY
    raw = os.path.join(folder, "tiny.raw")
    head = [video.ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0.0, start):.3f}",
            "-t", f"{max(0.05, length):.3f}", "-i", path]
    if want_faces:   # one decode feeds both outputs
        chain = f"[0:v]fps={rate:.5f},split=2[a][b];[a]scale={FRAME_WIDTH}:-2[a2];[b]scale={tw}:{th},format=gray[b2]"
        cmd = head + ["-filter_complex", chain, "-map", "[b2]", "-frames:v", str(n), "-f", "rawvideo", raw,
                      "-map", "[a2]", "-frames:v", str(n), "-q:v", "5", os.path.join(folder, "f%05d.jpg")]
    else:
        chain = f"[0:v]fps={rate:.5f},scale={tw}:{th},format=gray[b2]"
        cmd = head + ["-filter_complex", chain, "-map", "[b2]", "-frames:v", str(n), "-f", "rawvideo", raw]
    r = video._run(cmd, timeout=max(60, length * 2), stopped=stopped)
    if r.returncode != 0 or not os.path.isfile(raw):
        shutil.rmtree(folder, ignore_errors=True)
        raise SkillError("ffmpeg could not read frames from " + os.path.basename(path) + ": " + (r.stderr or "").strip()[-120:])
    with open(raw, "rb") as fh:
        data = fh.read()
    size = tw * th
    tiny = [data[i:i + size] for i in range(0, len(data) - size + 1, size)]
    return folder, tiny


def analyze_range(path: str, start: float, length: float, speed: float = 1.0, stopped=None, use_cache: bool = True) -> Analysis:
    """Look at a stretch of source (seconds). Cached, so adjusting the look of a reframe does not re-detect."""
    rate, n = plan_samples(length)
    miss = _PY.get("no_cv")
    want = not (miss and time.time() - miss[1] < 600)
    key = (path, round(start, 3), round(length, 3), round(rate, 3), want)
    with _CACHE_LOCK:
        if use_cache and key in _CACHE:
            return _CACHE[key]
    folder, tiny = sample_source(path, start, length, rate, n, want, stopped)
    try:
        faces_raw, note = None, ""
        if want:
            faces_raw, note = run_detector(folder, stopped)
            if faces_raw is None:
                _PY["no_cv"] = (note, time.time())
        count = min(len(tiny), len(faces_raw)) if faces_raw else len(tiny)
        if count == 0:
            raise SkillError("could not read any frames from " + os.path.basename(path))
        tiny = tiny[:count]
        times = [start + i / rate for i in range(count)]
        faces = [[tuple(b) for b in (faces_raw[i] if faces_raw and i < len(faces_raw) else [])] for i in range(count)]
        breaks = cut_indices(tiny)
        motion = motion_centroids(tiny, TINY[0], TINY[1], cuts=set(breaks))
        a = Analysis(times, faces, motion, breaks, "opencv" if faces_raw is not None else "none",
                     note if faces_raw is None else "", [i / rate / max(speed, 1e-6) for i in range(count)])
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    with _CACHE_LOCK:
        if len(_CACHE) > 24:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = a
    return a


# ================================================================ reading Premiere

def _name(c: dict) -> str:
    n = str(c.get("name") or "clip")
    return n if len(n) <= 36 else n[:33] + "..."


def _names(clips: list[dict]) -> str:
    if len(clips) == 1:
        return _name(clips[0])
    if len(clips) <= 3:
        return ", ".join(_name(c) for c in clips)
    return f"{len(clips)} clips"


def _fmt(x) -> str:
    x = float(x)
    return str(int(round(x))) if abs(x - round(x)) < 0.05 else f"{x:.1f}"


class State:
    """One target clip: its timeline row and its Motion values as Premiere reports them now."""

    def __init__(self, clip: dict, row: dict, tl: dict):
        self.clip, self.row = clip, row
        self.name = _name(clip)
        self.seq = (float(tl.get("width") or 0), float(tl.get("height") or 0))
        self.fps = float(tl.get("fps") or 30)
        self.scale = float(row["scale"]) if row.get("scale") is not None else 100.0
        pos = row.get("position") or [0.5, 0.5]
        self.position = [float(pos[0]), float(pos[1])]
        a = row.get("anchor") or [0.5, 0.5]
        self.anchor = [float(a[0]), float(a[1])]
        self.key = (str(clip.get("mediaPath") or clip.get("name")), round(float(clip["start"]), 2), clip.get("track"))
        self.speed = abs(float(clip.get("speed") or 1.0)) or 1.0
        self._src = "unread"

    @property
    def duration(self) -> float:
        return float(self.clip["end"]) - float(self.clip["start"])

    def source_range(self) -> tuple[float, float]:
        """(start, length) of the source this clip shows, in source seconds."""
        s = float(self.clip.get("inPoint") or 0.0)
        e = self.clip.get("outPoint")
        length = float(e) - s if e is not None and float(e) > s else self.duration * self.speed
        return s, length

    def src(self):
        """Source (width, height): Premiere's metadata, else ffmpeg's report, else None."""
        if self._src == "unread":
            s = self.row.get("source")
            self._src = (float(s["w"]), float(s["h"])) if s and s.get("w") and s.get("h") else None
            if self._src is None and self.clip.get("mediaPath"):
                try:
                    import video
                    info = video.probe(str(self.clip["mediaPath"]))
                    if info.get("width") and info.get("height"):
                        self._src = (float(info["width"]), float(info["height"]))
                except Exception:  # noqa: BLE001
                    self._src = None
        return self._src

    def anchor_normalised(self) -> tuple[float, float]:
        """Anchor Point as 0..1 of the source. Some builds report pixels: turn those into a share of the picture."""
        a, s = self.anchor, self.src()
        if s and (abs(a[0]) > 2 or abs(a[1]) > 2):
            return a[0] / s[0], a[1] / s[1]
        return a[0], a[1]

    def framing(self, scale: float | None = None) -> Framing:
        s = self.src()
        if not s or not self.seq[0] or not self.seq[1]:
            raise SkillError(f"{self.name}: I cannot tell the picture size, so I cannot place it in the frame")
        return Framing(s, self.seq, self.scale if scale is None else scale, self.anchor_normalised())


def _targets(ctx, track=None, scope=None) -> list[dict]:
    """The clips 'this' means: selected clips, else the clip under the playhead; scope 'track' = every clip on a track."""
    tl = ctx.timeline()
    vids = tl["tracks"]["video"]
    ti = None
    if track:
        tr = parse_track(str(track))
        if not tr or tr[0] != "video":
            raise SkillError(f"{track!r} is not a video track (try V1 or V2)")
        ti = tr[1]
        if ti >= len(vids):
            raise SkillError(f"there is no video track V{ti + 1}")
    if str(scope or "").strip().lower() in ("track", "all", "every clip", "whole track"):
        use = [vids[ti]] if ti is not None else [next((t for t in vids if t["clips"]), None)]
        if use[0] is None:
            raise SkillError("there are no video clips on the timeline")
        out = [dict(c, track=t["index"]) for t in use for c in t["clips"]]
    else:
        out = [dict(c, track=t["index"]) for t in vids if ti in (None, t["index"]) for c in t["clips"] if c.get("selected")]
        if not out:
            ph = float(tl.get("playhead") or 0.0)
            for t in reversed(vids):
                if ti not in (None, t["index"]):
                    continue
                hit = next((c for c in t["clips"] if c["start"] - 1e-6 <= ph < c["end"] - 1e-6 and c.get("enabled", True)), None)
                if hit:
                    out = [dict(hit, track=t["index"])]
                    break
        if not out:
            raise SkillError("select a clip or put the playhead over one")
    out = [c for c in out if c.get("enabled", True)] or out
    locked = [c for c in out if vids[c["track"]].get("locked")]
    if locked:
        raise SkillError(f"{_name(locked[0])} is on a locked track (V{locked[0]['track'] + 1}); unlock it first")
    out.sort(key=lambda c: (c["start"], c["track"]))
    return out


def _read(ctx, targets: list[dict]) -> list[State]:
    tl = ctx.timeline()
    data = ctx.pp("nimbusReframeRead", {"specJson": json.dumps({"clips": [{"track": t["track"], "clip": t["index"]} for t in targets]})}, timeout=30)
    rows = data.get("clips", [])
    if len(rows) != len(targets):
        raise SkillError("Premiere did not answer for every clip; try again")
    out = []
    for t, r in zip(targets, rows):
        if not r.get("ok"):
            raise SkillError(f"{_name(t)}: {r.get('error') or 'could not read the Motion settings'}")
        out.append(State(t, r, tl))
    return out


def _check_shape(st: State, want_aspect: float | None) -> None:
    if want_aspect is None:
        return
    seq_aspect = st.seq[0] / st.seq[1]
    if abs(seq_aspect / want_aspect - 1) > 0.04:
        raise SkillError(f"the sequence is {int(st.seq[0])}x{int(st.seq[1])}, not that shape. Reframing fills the sequence frame: "
                         "make a sequence of the shape you want first (for example a vertical copy), then reframe there")


# ================================================================ the operation

def _key_clock(origin: str, st: State) -> float:
    """Seconds to add to a clip time to get Premiere's key time (informational for reading keys back)."""
    if origin == "sequence":
        return float(st.clip["start"])
    if origin == "clip":
        return 0.0
    return float(st.clip.get("inPoint") or 0.0)


def op_reframe(ctx, aspect=None, scope=None, track=None, subject="auto", tighten=1.0, headroom=HEADROOM,
               smoothing=None, mode="auto") -> str:
    """Reframe the target clips so the subject stays in the sequence frame."""
    mode = str(mode or "auto").strip().lower()
    if mode not in ("auto", "face", "motion", "center"):
        raise SkillError("mode is auto, face, motion or center")
    prefer = str(subject or "auto").strip().lower()
    if prefer in ("centre", "middle"):
        prefer = "auto"
    if prefer not in ("auto", "left", "right", "largest", "biggest"):
        raise SkillError("subject is auto, left or right")
    prefer = "auto" if prefer in ("largest", "biggest") else prefer
    k = num(tighten, 1.0)
    if k is None or not (1.0 <= k <= 3.0):
        raise SkillError("tighten is a zoom multiplier from 1 (just fill the frame) to 3")
    hr = num(headroom, HEADROOM)
    sm = parse_smoothing(smoothing)
    want = parse_aspect(aspect)
    targets = _targets(ctx, track, scope)
    if len(targets) > APPROVAL_CLIPS and not ctx.approved:
        raise NeedsApproval(f"Reframe {len(targets)} clips? This looks at every clip and sets Position keyframes.",
                            [_name(c) for c in targets[:12]] + (["..."] if len(targets) > 12 else []))
    states = _read(ctx, targets)
    for st in states:
        _check_shape(st, want)
        if st.row.get("scaleAnimated"):
            raise SkillError(f"{st.name} has an animated Scale (a zoom move): reset the zoom first, then reframe")

    plans, results = [], []
    for i, st in enumerate(states):
        ctx.progress(f"Looking at {st.name} ({i + 1}/{len(states)})")
        path = st.clip.get("mediaPath")
        if not path or not os.path.exists(str(path)):
            raise SkillError(f"{st.name}: I cannot find its media file on disk ({path or 'no path'}), so I cannot look at it")
        s0, length = st.source_range()
        an = analyze_range(str(path), s0, length, st.speed, stopped=ctx.stopped)
        subjects = reject_isolated(pick_subject(an.faces, prefer))
        pts, labels, method = fill_path(subjects, an.motion, an.clip_seconds, MAX_GAP, mode)
        scale = round(fill_scale(st.src() or (1, 1), st.seq) * k, 3) if st.src() else None
        fr = st.framing(scale)
        if not (1 <= fr.scale <= 1000):
            raise SkillError(f"{st.name} would need {_fmt(fr.scale)}% scale, outside what Premiere accepts")
        if not fr.has_room(0) and not fr.has_room(1):
            raise SkillError(f"{st.name} already has the same shape as the frame, so there is nothing to pan. "
                             "Ask for a tighter framing (tighten 1.2) to zoom in and follow the subject")
        keys = plan_keys(an.clip_seconds, pts, an.breaks, fr, st.fps, sm, hr if hr is not None else HEADROOM)
        item = {"track": st.clip["track"], "clip": st.clip["index"], "start": float(st.clip["start"]), "scale": scale,
                "origin": KEY_ORIGIN, "speed": st.speed, "clearPosition": True}
        if len(keys) < 2 or is_static(keys):
            item["position"] = [round(keys[0][1], 6), round(keys[0][2], 6)]
        else:
            item["positionKeys"] = [{"t": round(t, 6), "v": [round(x, 6), round(y, 6)]} for t, x, y in keys]
        plans.append((st, item))
        results.append({"method": method, "coverage": an.coverage(), "detector": an.detector, "note": an.note,
                        "cuts": len(an.breaks), "keys": len(keys), "scale": scale})

    with ctx.group("Reframe"):
        for st, _ in plans:
            _BEFORE.setdefault(st.key, {"scale": st.scale, "position": list(st.position)})
        undo = sum(2 + 2 * len(it.get("positionKeys") or []) for _, it in plans)
        data = ctx.change("nimbusReframeApply", {"specJson": json.dumps({"clips": [it for _, it in plans]})},
                          undo_steps=max(1, undo), timeout=60 + 4 * len(plans))
    rows = data.get("clips", [])
    done, failed = [], []
    for i, (st, it) in enumerate(plans):
        row = rows[i] if i < len(rows) else {"ok": False, "reason": "no answer from Premiere"}
        why = None
        if not row.get("ok"):
            why = row.get("reason") or "failed"
        elif not row.get("verified"):
            why = "; ".join(row.get("notes") or ["Premiere read back different values"])
        elif it.get("positionKeys") and not (row.get("after") or {}).get("positionAnimated", True):
            why = "the Position keyframes are missing"
        elif it.get("scale") is not None and (row.get("after") or {}).get("scale") is not None \
                and abs(float(row["after"]["scale"]) - it["scale"]) > max(0.01, it["scale"] * 0.001):
            why = "Scale did not stick"
        (failed if why else done).append((st, it, results[i], why))
    if not done:
        raise SkillError(f"{failed[0][0].name}: {failed[0][3]}" + (f" (and {len(failed) - 1} more clip(s))" if len(failed) > 1 else ""))
    return _report(done, failed)


def _method_text(r: dict) -> str:
    if r["method"] == "faces":
        return f"followed the face, found in {round(r['coverage'] * 100)}% of the frames I looked at"
    if r["method"] == "motion":
        why = " (no face detector yet: say install opencv for face tracking)" if r["detector"] == "none" else " (no face found)"
        return "followed the movement" + why
    why = " (no face detector yet: say install opencv for face tracking)" if r["detector"] == "none" else ""
    return "found no face or movement, so centred it" + why


def _report(done, failed) -> str:
    first = done[0]
    if len(done) == 1:
        st, it, r, _ = first
        keys = f"{r['keys']} keyframes" if it.get("positionKeys") else "no keyframes needed"
        cuts = f", jumping at {r['cuts']} cut{'s' if r['cuts'] != 1 else ''}" if r["cuts"] and it.get("positionKeys") else ""
        text = f"Reframed {st.name}: {_method_text(r)}; scale {_fmt(st.scale)} to {_fmt(it['scale'])}, {keys}{cuts}."
    else:
        kinds: dict[str, int] = {}
        for _, _, r, _ in done:
            kinds[r["method"]] = kinds.get(r["method"], 0) + 1
        parts = [f"{n} by {'face' if m == 'faces' else m}" for m, n in kinds.items()]
        text = f"Reframed {_names([d[0].clip for d in done])} ({', '.join(parts)})."
        notes = {_method_text(r) for _, _, r, _ in done if r["method"] != "faces" and r["detector"] == "none"}
        if notes:
            text += " No face detector yet: say install opencv for face tracking."
    if failed:
        text += f" {len(failed)} could not be changed: " + "; ".join(f"{s.name}: {w}" for s, _, _, w in failed[:3]) + "."
    return text


def op_reset(ctx, track=None, scope=None) -> str:
    """Remove the subject-following keyframes; put Position (and Scale, when we changed it) back as it was."""
    targets = _targets(ctx, track, scope)
    if len(targets) > APPROVAL_CLIPS and not ctx.approved:
        raise NeedsApproval(f"Reset the framing of {len(targets)} clips?", [_name(c) for c in targets[:12]])
    states = _read(ctx, targets)
    items, back = [], []
    for st in states:
        was = _BEFORE.get(st.key)
        it = {"track": st.clip["track"], "clip": st.clip["index"], "start": float(st.clip["start"]), "clearPosition": True,
              "origin": KEY_ORIGIN, "speed": st.speed}
        if was and not st.row.get("scaleAnimated"):
            it["scale"], it["position"] = float(was["scale"]), [float(was["position"][0]), float(was["position"][1])]
        else:
            it["position"] = [0.5, 0.5]
        items.append(it)
        back.append(bool(was))
    with ctx.group("Reset reframe"):
        data = ctx.change("nimbusReframeApply", {"specJson": json.dumps({"clips": items})}, undo_steps=max(1, 2 * len(items)), timeout=60)
    rows = data.get("clips", [])
    ok = [(st, b) for (st, b), r in zip(zip(states, back), rows) if r.get("ok") and r.get("verified")]
    bad = [(st, r) for st, r in zip(states, rows) if not (r.get("ok") and r.get("verified"))]
    if not ok:
        raise SkillError(f"{bad[0][0].name}: {bad[0][1].get('reason') or '; '.join(bad[0][1].get('notes') or ['not verified'])}")
    for st, was in ok:
        _BEFORE.pop(st.key, None)
    text = f"Removed the reframe keyframes on {_names([s.clip for s, _ in ok])}"
    if any(b for _, b in ok):
        text += " and put the framing back as it was"
    else:
        text += " and centred the picture (I do not remember the old scale, so Scale is unchanged)"
    return text + "." + (f" {len(bad)} could not be reset: {bad[0][0].name}." if bad else "")


# ================================================================ face boxes for other skills

def face_boxes(ctx, clip: dict | None = None, at: float | None = None) -> dict:
    """Where the faces are on screen at a sequence time (default: the playhead), for captions and titles.
    -> {"clip", "at", "faces": [{x, y, w, h, cx, cy}] (frame coordinates), "source": [... source coordinates],
        "caption": {"band", "y"}, "detector"}"""
    tl = ctx.timeline()
    t = float(tl.get("playhead") or 0.0) if at is None else float(at)
    if clip is None:
        c = ctx.clip_at(t, "video")
        if not c:
            raise SkillError("there is no video clip at that time")
        clip = c
    st = _read(ctx, [dict(clip, track=clip.get("track", 0))])[0]
    path = st.clip.get("mediaPath")
    if not path or not os.path.exists(str(path)):
        raise SkillError(f"{st.name}: I cannot find its media file, so I cannot look for faces")
    rel = clamp(t - float(st.clip["start"]), 0.0, max(st.duration - 1e-3, 0.0))
    ts = float(st.clip.get("inPoint") or 0.0) + rel * st.speed
    # Look at a short window around the moment, not the whole clip.
    an = analyze_range(str(path), max(0.0, ts - 0.75), 1.5, 1.0, stopped=ctx.stopped, use_cache=False)
    best = min(range(len(an.times)), key=lambda i: abs(an.times[i] - ts))
    raw = [b for b in an.faces[best] if b[2] >= MIN_FACE and b[3] >= MIN_FACE]
    fr = st.framing()
    # Keys come back in Premiere's key clock: turn them into seconds into the clip.
    keys = [{"t": (k["t"] - _key_clock(KEY_ORIGIN, st)) / (st.speed if KEY_ORIGIN == "source" else 1.0), "v": k["v"]}
            for k in (st.row.get("positionKeys") or [])]
    pos = position_at(keys, st.position, rel)
    faces, source = [], []
    for cx, cy, w, h in raw:
        fx, fy = fr.where(cx, cy, pos)
        fw, fh = w * fr.size[0], h * fr.size[1]
        faces.append({"x": round(fx - fw / 2, 4), "y": round(fy - fh / 2, 4), "w": round(fw, 4), "h": round(fh, 4),
                      "cx": round(fx, 4), "cy": round(fy, 4)})
        source.append({"cx": round(cx, 4), "cy": round(cy, 4), "w": round(w, 4), "h": round(h, 4)})
    return {"clip": st.name, "at": round(t, 3), "faces": faces, "source": source, "caption": caption_band(faces),
            "detector": an.detector, "note": an.note}


# ================================================================ commands (instant, no AI)

_THIS = r"(?:this|it|the clip|this clip|the selected clips?|the clips?|selected clips?)"
_SHAPE = (r"(?P<aspect>vertical|portrait|9:16|tiktok|reels|shorts|instagram reels|youtube shorts|stories|square|1:1|4:5|"
          r"landscape|16:9)")


@command("reframe_auto",
         rf"auto ?reframe(?: {_THIS})?",
         rf"reframe(?: {_THIS})?(?: (?:to|for|into|as) (?:a |the )?{_SHAPE})?",
         rf"(?:reframe|crop) (?:on|to|around) (?:the |my )?(?:face|subject|speaker)(?: in {_THIS})?",
         examples=["auto reframe", "reframe this clip", "reframe to vertical", "reframe for tiktok", "reframe on my face"])
def reframe_auto(ctx, aspect=None) -> str:
    return op_reframe(ctx, aspect=aspect)


@command("reframe_follow",
         r"(?:follow|track) (?:the |my |his |her )?(?:subject|face|speaker|person|talent|host)(?: (?:in|on) (?:this|the selected) clips?)?",
         r"(?:follow|track) me",
         r"keep (?:me|the subject|the speaker|my face|the face|him|her) (?:in frame|in shot|centered|centred|in the frame|in the middle)",
         examples=["follow the subject", "track my face", "follow me", "keep me in frame", "keep the speaker centered"])
def reframe_follow(ctx) -> str:
    return op_reframe(ctx)


@command("reframe_side",
         r"(?:follow|track|reframe (?:on|to)) the (?:person|speaker|guy|man|woman|face) on the (?P<side>left|right)",
         r"reframe (?:on|to) the (?P<side>left|right) (?:person|speaker|face)",
         examples=["follow the person on the left", "reframe on the right speaker"])
def reframe_side(ctx, side="left") -> str:
    return op_reframe(ctx, subject=side)


@command("reframe_reset",
         r"(?:reset|remove|clear|undo) (?:the )?(?:auto ?reframe|reframe|reframing|face tracking|subject tracking|subject follow)(?: (?:on|in|for) (?:this|the selected) clips?)?",
         examples=["reset the reframe", "remove the face tracking", "clear the auto reframe"])
def reframe_reset(ctx) -> str:
    return op_reset(ctx)


# ================================================================ tools (the AI asks for these)

@tool("reframe_apply",
      "Subject-aware reframing: make clips fill the sequence frame (for example 16:9 footage in a vertical 9:16 sequence) "
      "and keep the person's face in frame with smooth Position keyframes. Finds faces with OpenCV, falls back to movement, "
      "then the centre. Works on the selected clips, else the clip under the playhead. Idempotent: it recomputes from the source.",
      {"aspect": "optional shape the sequence must be, e.g. 9:16, vertical, square (only checked: it reframes into the sequence's own frame)",
       "scope": "selected (default) | track (every clip on `track`)", "track": "video track like V1 (optional)",
       "subject": "auto (largest face) | left | right: which person to follow when there are several",
       "tighten": "number 1..3: extra zoom on top of filling the frame (1.2 = 20% tighter), default 1",
       "headroom": "0..1: how far down the frame the face sits when there is vertical room, default 0.42",
       "smoothing": "tight | normal | smooth: how closely the camera chases the subject, default normal",
       "mode": "auto | face | motion | center"},
      keywords=["reframe", "vertical", "9:16", "tiktok", "reels", "shorts", "face", "track", "follow", "subject", "crop", "auto reframe", "portrait", "speaker"])
def reframe_apply(ctx, aspect=None, scope=None, track=None, subject="auto", tighten=1.0, headroom=HEADROOM, smoothing=None, mode="auto") -> str:
    return op_reframe(ctx, aspect, scope, track, subject, tighten, headroom, smoothing, mode)


@tool("reframe_faces",
      "Where the faces are on screen right now (frame coordinates 0..1) and where captions or titles can go without covering "
      "a face. At a sequence time (default: the playhead), on the clip there.",
      {"at": "sequence seconds (default: the playhead)", "subject": "auto | left | right (only picks which face comes first)"},
      keywords=["face", "faces", "where", "caption", "placement", "safe", "title", "position", "detect", "bounding box"])
def reframe_faces(ctx, at=None, subject="auto"):
    a = num(at) if at is not None else None
    r = face_boxes(ctx, None, a)
    if str(subject or "auto").lower() in ("left", "right"):
        r["faces"].sort(key=lambda f: f["cx"], reverse=str(subject).lower() == "right")
    return r


@tool("reframe_reset",
      "Remove the subject-following Position keyframes and restore the framing from before the reframe (if remembered).",
      {"scope": "selected (default) | track", "track": "video track like V1 (optional)"},
      keywords=["reframe", "reset", "remove", "undo", "keyframes", "framing"])
def reframe_reset_tool(ctx, scope=None, track=None) -> str:
    return op_reset(ctx, track, scope)
