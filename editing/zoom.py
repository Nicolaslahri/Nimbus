"""Zoom and motion skill: punch-ins, push-ins and pull-outs, reset, nudge, scale to fill/fit, Ken Burns on stills.

Everything is the clip's Motion effect (Scale and Position), changed in one bridge call (nimbusZoomApply in
host/nimbus/zoom.jsx) after one read (nimbusZoomRead). The planning is pure Python on numbers, unit-tested:

  zoom     "zoom in slightly"      a fixed punch-in (Scale x 1.10..1.30, Position moved to keep a subject point framed)
  motion   "slow push in"          Scale (and Position) keyframes over the clip, eased by sampling a curve into
                                   linear keyframes (so the curve is exact whatever the Premiere version)
  reset    "reset the zoom"        back to the clip's own framing (remembered), keyframes removed
  fit      "scale to fill"         Scale computed from the real source size so the frame is covered (or contained)
  kenburns "ken burns"             a slow zoom or pan across a still, never exposing the picture's edge

Words used here: a "factor" is the zoom multiplier (1.15 = 15 percent bigger than the clip's base framing). Position
is Premiere's normalised frame space: (0.5, 0.5) is the centre. The "base" of a clip is the framing before Nimbus
zoomed it (remembered in this process, else read from the keyframes, else 100 percent and centred).
Every number is read back from Premiere; a clip that does not verify is reported, never claimed.
"""
from __future__ import annotations

import json
import os
import re
import subprocess

from .core import NeedsApproval, SkillError, command, num, tool, track as parse_track

# ================================================================ settings

SLIGHT, NORMAL, BIG, HUGE = 1.10, 1.15, 1.30, 1.50     # factors for "slightly", the default, "a lot", "way in"
MIN_FACTOR, MAX_FACTOR = 0.25, 4.0
APPROVAL_CLIPS = 8          # more clips than this at once asks first
MAX_SEGMENTS = 16           # a curve becomes at most this many linear keyframe segments
# Where Premiere counts keyframe time from: source (in point + time in clip), clip, or sequence. One switch if a build differs.
KEY_ORIGIN = os.environ.get("NIMBUS_ZOOM_KEY_ORIGIN", "source")
STILL_EXT = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".psd", ".ai", ".heic", ".webp", ".tga", ".exr", ".dng", ".svg"}

CENTER = (0.5, 0.5)
FOCUS = {"left": (0.28, 0.5), "right": (0.72, 0.5), "top": (0.5, 0.28), "bottom": (0.5, 0.72),
         "center": CENTER, "centre": CENTER, "middle": CENTER,
         "top left": (0.28, 0.28), "top right": (0.72, 0.28), "bottom left": (0.28, 0.72), "bottom right": (0.72, 0.72)}
_AMOUNT = {"slightly": SLIGHT, "a bit": SLIGHT, "a little": SLIGHT, "a little bit": SLIGHT, "a touch": SLIGHT, "subtly": SLIGHT,
           "slight": SLIGHT, "subtle": SLIGHT, "gentle": SLIGHT, "slow": SLIGHT, "slowly": SLIGHT,
           "a lot": BIG, "much": BIG, "more": BIG, "tight": BIG, "tighter": BIG, "big": BIG, "hard": BIG, "dramatic": BIG, "fast": BIG,
           "way in": HUGE}
# Words for a fixed punch-in; the slow/fast ones belong to push-ins (they are animated).
_STATIC_WORDS = ["slightly", "a bit", "a little", "a little bit", "a touch", "subtly", "a lot", "much", "more", "tight", "tighter", "hard", "way in"]
_AMOUNT_RX = "|".join(sorted((re.escape(k) for k in _STATIC_WORDS), key=len, reverse=True))

# Clip framings Nimbus changed: (media, start, track) -> (base scale, base position). In memory only.
_BASE: dict = {}


# ================================================================ pure math (no Premiere)

def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def amount_factor(word: str | None, default: float = NORMAL) -> float:
    """'slightly' -> 1.10, 'a lot' -> 1.30, nothing -> the default."""
    if not word:
        return default
    return _AMOUNT.get(re.sub(r"\s+", " ", str(word).strip().lower()), default)


def percent_factor(pct) -> float:
    """15 -> 1.15 (15 percent bigger). Negative zooms out: -13 -> 0.87."""
    p = num(pct)
    if p is None:
        raise SkillError(f"I could not read {pct!r} as a percentage")
    return 1.0 + p / 100.0


def check_factor(k: float) -> float:
    if not (MIN_FACTOR <= k <= MAX_FACTOR):
        raise SkillError(f"a zoom of {round((k - 1) * 100)}% is outside what I will do ({round((MIN_FACTOR - 1) * 100)}% to +{round((MAX_FACTOR - 1) * 100)}%)")
    return k


def parse_easing(word: str | None) -> str:
    w = re.sub(r"[\s_-]+", " ", str(word or "ease").strip().lower())
    if w in ("linear", "constant", "steady", "even"):
        return "linear"
    if w in ("in", "ease in", "slow start", "starts slow"):
        return "in"
    if w in ("out", "ease out", "slow end", "settle", "settles"):
        return "out"
    return "ease"


def ease(x: float, kind: str) -> float:
    """Progress 0..1 -> eased progress 0..1. ease = smooth start and finish (cubic in-out)."""
    x = clamp(x, 0.0, 1.0)
    if kind == "linear":
        return x
    if kind == "in":
        return x * x * x
    if kind == "out":
        return 1 - (1 - x) ** 3
    return 4 * x ** 3 if x < 0.5 else 1 - ((-2 * x + 2) ** 3) / 2


def ease_samples(duration: float, fps: float, easing: str = "ease", max_segments: int = MAX_SEGMENTS) -> list[tuple[float, float]]:
    """[(seconds into the clip, eased progress)] on whole frames from the first frame to the last shown frame.
    A straight move needs 2 keyframes; a curve is sampled into up to max_segments linear segments."""
    frames = int(round(duration * fps))
    if frames < 2:
        raise SkillError("that clip is shorter than 2 frames: nothing to animate")
    last = frames - 1
    n = 1 if easing == "linear" else min(max_segments, last)
    idx = sorted({int(round(last * i / n)) for i in range(n + 1)})
    return [(i / fps, ease(i / last, easing)) for i in idx]


def cover(src, seq, scale: float):
    """The clip's size as a fraction of the frame at this Scale (percent), or None when the source size is unknown."""
    if not src or not seq or not src[0] or not src[1] or not seq[0] or not seq[1]:
        return None
    return (src[0] * scale / 100.0 / seq[0], src[1] * scale / 100.0 / seq[1])


def fill_scale(src, seq) -> float:
    """Scale (percent) at which the source covers the whole frame."""
    return max(seq[0] / src[0], seq[1] / src[1]) * 100.0


def fit_scale(src, seq) -> float:
    """Scale (percent) at which the whole source is visible inside the frame."""
    return min(seq[0] / src[0], seq[1] / src[1]) * 100.0


def _bounds(anchor: float, size: float) -> tuple[float, float]:
    """Range of Position on one axis that keeps a clip of this size (frame fractions) covering the frame."""
    return 1 - (1 - anchor) * size, anchor * size


def clamp_position(pos, anchor, size, base_pos=None, base_size=None):
    """Move pos the least needed so a clip of size (w, h) frame-fractions still covers the frame. An axis the clip was
    already not covering at its base framing (a letterboxed or hand-placed clip) is left alone. -> (pos, moved)."""
    out, moved = list(pos), False
    for i in (0, 1):
        if size[i] <= 1:
            continue
        if base_pos is not None and base_size is not None and base_size[i] > 1:
            lo0, hi0 = _bounds(anchor[i], base_size[i])
            if not (lo0 - 1e-6 <= base_pos[i] <= hi0 + 1e-6):
                continue
        lo, hi = _bounds(anchor[i], size[i])
        v = clamp(out[i], lo, hi)
        if abs(v - out[i]) > 1e-9:
            out[i], moved = v, True
    return out, moved


def zoom_pose(p0, anchor, cover0, k: float, focus=None, drift: float = 1.0, progress: float = 1.0):
    """Position that goes with scaling a clip by k. Scaling happens around the anchor, so with no focus the Position
    stays. With a focus (the subject's place in the frame, 0..1) the subject moves toward the frame centre by
    drift x progress while it grows, as far as the clip still covers the frame. -> (position, clamped)."""
    if focus is None or k <= 1.0:
        return [float(p0[0]), float(p0[1])], False
    pos = []
    for i in (0, 1):
        s0 = focus[i]
        target = s0 + drift * progress * (CENTER[i] - s0)
        pos.append(target - (s0 - p0[i]) * k)
    size = (cover0[0] * k, cover0[1] * k) if cover0 else (k, k)
    return clamp_position(pos, anchor, size, p0, cover0 or (1.0, 1.0))


def lerp(a, b, t: float):
    if isinstance(a, (list, tuple)):
        return [x + (y - x) * t for x, y in zip(a, b)]
    return a + (b - a) * t


def kenburns_styles(src, seq, index: int = 0) -> str:
    """auto: a wide picture pans (alternating direction); anything else zooms (alternating in and out)."""
    if src and seq and (src[0] / src[1]) > 1.25 * (seq[0] / seq[1]):
        return "pan_right" if index % 2 == 0 else "pan_left"
    return "zoom_in" if index % 2 == 0 else "zoom_out"


def kenburns_plan(style: str, base_scale: float, base_pos, cover_base, anchor, k: float, focus=None, drift: float = 1.0):
    """Start and end framing of a Ken Burns move: {'start': (scale, pos), 'end': (scale, pos)}.
    base_scale is the scale that exactly fills the frame. Pans use a bit under the whole slack so no edge shows.
    pan_left/pan_right move the camera that way (the picture slides the other way)."""
    cb = cover_base or (1.0, 1.0)
    if style in ("zoom_in", "zoom_out"):
        pos, _ = zoom_pose(base_pos, anchor, cb, k, focus, drift, 1.0)
        a, b = (base_scale, list(base_pos)), (base_scale * k, pos)
        return {"start": a, "end": b} if style == "zoom_in" else {"start": b, "end": a}
    if style not in ("pan_left", "pan_right", "pan_up", "pan_down"):
        raise SkillError(f"unknown Ken Burns style {style!r}")
    s = base_scale * k
    w, h = cb[0] * k, cb[1] * k
    mx, my = max(0.0, (w - 1) / 2) * 0.9, max(0.0, (h - 1) / 2) * 0.9
    if style in ("pan_left", "pan_right") and mx <= 0.002 or style in ("pan_up", "pan_down") and my <= 0.002:
        raise SkillError("this picture has no spare width/height to pan across at that zoom; try a bigger zoom")
    c = list(base_pos)
    lo_hi = {"pan_right": ([c[0] + mx, c[1]], [c[0] - mx, c[1]]), "pan_left": ([c[0] - mx, c[1]], [c[0] + mx, c[1]]),
             "pan_down": ([c[0], c[1] + my], [c[0], c[1] - my]), "pan_up": ([c[0], c[1] - my], [c[0], c[1] + my])}
    a, b = lo_hi[style]
    return {"start": (s, a), "end": (s, b)}


def nudge_delta(direction: str, amount: float) -> tuple[float, float]:
    """left/right/up/down by a fraction of the frame. Left means the picture moves left (Position x gets smaller)."""
    d = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}.get(direction)
    if d is None:
        raise SkillError(f"nudge which way? left, right, up or down (not {direction!r})")
    return d[0] * amount, d[1] * amount


# ================================================================ small helpers

def _f(v, what: str = "value") -> float:
    n = num(v)
    if n is None:
        raise SkillError(f"I could not read {what} {v!r} as a number")
    return float(n)


def _fmt(x) -> str:
    x = float(x)
    return str(int(round(x))) if abs(x - round(x)) < 0.05 else f"{x:.1f}"


def _pct_text(k: float) -> str:
    return f"{abs(round((k - 1) * 100))}%"


def _name(c: dict) -> str:
    n = str(c.get("name") or "clip")
    return n if len(n) <= 36 else n[:33] + "..."


def _names(clips: list[dict]) -> str:
    if len(clips) == 1:
        return _name(clips[0])
    if len(clips) <= 3:
        return ", ".join(_name(c) for c in clips)
    return f"{len(clips)} clips"


def parse_focus(focus=None, x=None, y=None):
    """A named place ('left', 'top right') or x/y in 0..1 (or percent) from the left/top -> (x, y) or None."""
    if x is not None or y is not None:
        def one(v):
            n = _f(v, "focus position")
            n = n / 100.0 if n > 1 else n
            if not 0 <= n <= 1:
                raise SkillError("focus x and y go from 0 (left/top) to 1 (right/bottom)")
            return n
        return (one(x if x is not None else 0.5), one(y if y is not None else 0.5))
    if not focus:
        return None
    key = re.sub(r"\s+", " ", str(focus).strip().lower().replace("_", " ").replace("-", " "))
    key = re.sub(r" (?:side|half|corner|third)$", "", key)
    if key in FOCUS:
        return FOCUS[key]
    raise SkillError(f"focus on what? left, right, top, bottom, a corner like top right, or x and y from 0 to 1 (not {focus!r})")


_SIZE_CACHE: dict = {}


def _media_size(path: str):
    """(width, height) of a media file from ffmpeg's own report, or None. Cached; never installs anything."""
    if not path:
        return None
    if path in _SIZE_CACHE:
        return _SIZE_CACHE[path]
    size = None
    try:
        import video
        if os.path.isfile(path):
            r = subprocess.run([video.ffmpeg_path(), "-hide_banner", "-i", path], capture_output=True, text=True, timeout=15, encoding="utf-8", errors="replace")
            m = re.search(r"Video: .*?, (\d{2,5})x(\d{2,5})", r.stderr or "")
            if m:
                size = (int(m.group(1)), int(m.group(2)))
    except Exception:  # noqa: BLE001
        size = None
    _SIZE_CACHE[path] = size
    return size


def is_still(clip: dict) -> bool:
    return os.path.splitext(str(clip.get("mediaPath") or ""))[1].lower() in STILL_EXT


class State:
    """One target clip: its timeline row, its Motion values as Premiere has them now, and the sequence frame."""

    def __init__(self, clip: dict, row: dict, tl: dict):
        self.clip, self.row = clip, row
        self.name = _name(clip)
        self.seq = (float(tl.get("width") or 0), float(tl.get("height") or 0))
        self.fps = float(tl.get("fps") or 30)
        self.scale = float(row.get("scale") if row.get("scale") is not None else 100.0)
        pos = row.get("position") or [0.5, 0.5]
        self.position = [float(pos[0]), float(pos[1])]
        a = row.get("anchor") or [0.5, 0.5]
        self.anchor = [float(a[0]), float(a[1])]
        self.scale_keys = list(row.get("scaleKeys") or [])
        self.pos_keys = list(row.get("positionKeys") or [])
        self.animated = bool(self.scale_keys or self.pos_keys)
        self.key = (str(clip.get("mediaPath") or clip.get("name")), round(float(clip["start"]), 2), clip.get("track"))
        self._src = "unread"

    @property
    def duration(self) -> float:
        return float(self.clip["end"]) - float(self.clip["start"])

    def src(self):
        """Source (width, height): Premiere's metadata, else ffmpeg's report, else None."""
        if self._src == "unread":
            s = self.row.get("source")
            self._src = (float(s["w"]), float(s["h"])) if s and s.get("w") and s.get("h") else None
            if self._src is None:
                m = _media_size(str(self.clip.get("mediaPath") or ""))
                self._src = (float(m[0]), float(m[1])) if m else None
        return self._src

    def cover(self, scale: float | None = None):
        """Clip size as a frame fraction at a scale; without the source size, assume it fills the frame at its base scale."""
        s = self.scale if scale is None else scale
        c = cover(self.src(), self.seq, s)
        if c:
            return c
        b = self.base()[0] or 100.0
        return (s / b, s / b)

    def base(self):
        """(scale, position) before any zoom: remembered, else the least-zoomed keyframe, else what it is now."""
        m = _BASE.get(self.key)
        if m:
            return m[0], list(m[1])
        if self.scale_keys:
            i = min(range(len(self.scale_keys)), key=lambda j: self.scale_keys[j]["v"])
            pos = self.pos_keys[i]["v"] if len(self.pos_keys) == len(self.scale_keys) else (
                self.pos_keys[0]["v"] if self.pos_keys else self.position)
            return float(self.scale_keys[i]["v"]), [float(pos[0]), float(pos[1])]
        return self.scale, list(self.position)

    def reset_target(self):
        """What 'reset' returns to: remembered framing, else the least-zoomed keyframe, else Premiere's own default."""
        if self.key in _BASE or self.scale_keys:
            return self.base()
        return 100.0, [0.5, 0.5]

    def remember(self) -> None:
        """Keep the framing before our first change so reset and later zooms start from it."""
        if self.key not in _BASE:
            s, p = self.base()
            if len(_BASE) >= 256:
                _BASE.pop(next(iter(_BASE)))
            _BASE[self.key] = (s, list(p))

    def item(self, **kw) -> dict:
        d = {"track": self.clip["track"], "clip": self.clip["index"], "name": self.clip.get("name"),
             "start": float(self.clip["start"]), "speed": abs(float(self.clip.get("speed") or 1.0)), "origin": KEY_ORIGIN}
        d.update({k: v for k, v in kw.items() if v is not None})
        return d


def _refuse_animated(st: State, why: str = "reset the zoom first") -> None:
    if st.animated:
        raise SkillError(f"{st.name} already has zoom keyframes; {why}")


# ================================================================ talking to Premiere

def _targets(ctx, track=None, which=None, verb: str = "change", always_ask: bool = False) -> list[dict]:
    """The clips 'this' means: selected clips, else the clip under the playhead, or every clip on a track (which='all').
    Reads only the timeline snapshot (one call). Asks first when it is many clips."""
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
    which = (which or "").strip().lower()
    out: list[dict] = []
    if which == "all":
        use = [vids[ti]] if ti is not None else [next((t for t in vids if t["clips"]), None)]
        if use[0] is None:
            raise SkillError("there are no video clips on the timeline")
        out = [dict(c, track=t["index"]) for t in use for c in t["clips"]]
    else:
        if which != "playhead":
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
    locked = [c for c in out if vids[c["track"]].get("locked")]
    if locked:
        raise SkillError(f"{_name(locked[0])} is on a locked track (V{locked[0]['track'] + 1}); unlock it first")
    out.sort(key=lambda c: (c["start"], c["track"]))
    if (len(out) > APPROVAL_CLIPS or always_ask) and not ctx.approved:
        raise NeedsApproval(f"{verb.capitalize()} {len(out)} clips?", [_name(c) for c in out[:12]] + (["..."] if len(out) > 12 else []))
    return out


def _read(ctx, targets: list[dict]) -> list[State]:
    tl = ctx.timeline()
    data = ctx.pp("nimbusZoomRead", {"specJson": json.dumps({"clips": [{"track": t["track"], "clip": t["index"]} for t in targets]})}, timeout=30)
    rows = data.get("clips", [])
    if len(rows) != len(targets):
        raise SkillError("Premiere did not answer for every clip; try again")
    states = []
    for t, r in zip(targets, rows):
        if not r.get("ok"):
            raise SkillError(f"{_name(t)}: {r.get('error') or 'could not read the Motion settings'}")
        states.append(State(t, r, tl))
    return states


def _undo_steps(item: dict) -> int:
    """Premiere undo entries a plan makes (one per value or keyframe written)."""
    n = sum(1 for k in ("scale", "position", "anchor") if item.get(k) is not None)
    n += 2 * (len(item.get("scaleKeys") or []) + len(item.get("positionKeys") or []))
    return n + (2 if item.get("clear") else 0)


def _confirm(item: dict, row: dict) -> str | None:
    """Our own check of what Premiere reports back, on top of the host's. None when it matches the plan."""
    a = row.get("after") or {}
    if item.get("scale") is not None and a.get("scale") is not None and abs(float(a["scale"]) - float(item["scale"])) > max(0.01, abs(item["scale"]) * 0.001):
        return f"Scale is {_fmt(a['scale'])}, not {_fmt(item['scale'])}"
    if item.get("position") is not None and a.get("position"):
        if max(abs(a["position"][i] - item["position"][i]) for i in (0, 1)) > 0.002:
            return "Position did not stick"
    if item.get("scaleKeys") and not a.get("scaleAnimated", True):
        return "the Scale keyframes are missing"
    if item.get("positionKeys") and not a.get("positionAnimated", True):
        return "the Position keyframes are missing"
    return None


def _commit(ctx, label: str, plans: list[tuple[State, dict]]):
    """Send the plan, one call. -> (done [(state, item, row)], failed [(state, reason)]); never claims an unverified clip."""
    if not plans:
        raise SkillError("nothing to change")
    items = [it for _, it in plans]
    with ctx.group(label):
        data = ctx.change("nimbusZoomApply", {"specJson": json.dumps({"clips": items})},
                          undo_steps=max(1, sum(_undo_steps(it) for it in items)), timeout=60 + 3 * len(items))
    rows = data.get("clips", [])
    done, failed = [], []
    for i, (st, it) in enumerate(plans):
        row = rows[i] if i < len(rows) else {"ok": False, "reason": "no answer from Premiere"}
        if not row.get("ok"):
            failed.append((st, row.get("reason") or "failed"))
            continue
        why = None if row.get("verified") else "; ".join(row.get("notes") or ["Premiere read back different values"])
        why = why or _confirm(it, row)
        if why:
            failed.append((st, why))
        else:
            done.append((st, it, row))
    if not done:
        raise SkillError(f"{failed[0][0].name}: {failed[0][1]}" + (f" (and {len(failed) - 1} more clip(s))" if len(failed) > 1 else ""))
    return done, failed


def _tail(done, failed) -> str:
    return "" if not failed else f" {len(failed)} could not be changed: " + "; ".join(f"{s.name}: {w}" for s, w in failed[:3]) + "."


def _after_scale(row: dict) -> float | None:
    return (row.get("after") or {}).get("scale")


# ================================================================ operations

def op_punch(ctx, k: float, focus=None, drift: float = 1.0, track=None, which=None, absolute: bool = False) -> str:
    """A fixed punch-in (k > 1) or zoom-out (k < 1) on the target clips. absolute: k applies to the clip's base framing."""
    k = check_factor(k)
    states = _read(ctx, _targets(ctx, track, which, "zoom"))
    if k < 1 and focus:
        focus = None
    plans, clamped_on, warnings = [], [], []
    for st in states:
        _refuse_animated(st)
        base_s, base_p = st.base()
        s0 = base_s if absolute else st.scale
        p_from = base_p if absolute else st.position
        s1 = s0 * k
        if not 1 <= s1 <= 1000:
            raise SkillError(f"{st.name} would end up at {_fmt(s1)}% scale, outside what Premiere accepts here")
        pos, clamped = zoom_pose(p_from, st.anchor, st.cover(s0), k, focus, drift)
        if clamped:
            clamped_on.append(st.name)
        st.remember()
        c = st.cover(s1)
        if k < 1 and c and (c[0] < 0.999 or c[1] < 0.999):
            warnings.append(f"{st.name}: the picture no longer fills the frame")
        moved = any(abs(pos[i] - st.position[i]) > 1e-6 for i in (0, 1))
        plans.append((st, st.item(scale=round(s1, 4), position=[round(pos[0], 6), round(pos[1], 6)] if moved else None)))
    done, failed = _commit(ctx, "Zoom", plans)
    st0, _, row0 = done[0]
    what = f"Zoomed {'in' if k > 1 else 'out'} {_pct_text(k)} on {_names([s.clip for s, _, _ in done])}"
    if len(done) == 1:
        what += f" (scale {_fmt(st0.scale)} to {_fmt(_after_scale(row0))})"
    extra = ("" if not clamped_on else " The subject sits as close to centre as the picture's edges allow.") + \
            "".join(f" Note: {n}." for n in warnings)
    return what + "." + extra + _tail(done, failed)


def op_motion(ctx, direction: str, k: float, easing: str = "ease", seconds=None, focus=None, drift: float = 1.0,
              track=None, which=None) -> str:
    """Animate Scale (and Position when focusing) over the clip: push in = base to tighter, pull out = tighter to base."""
    k = check_factor(k)
    if k <= 1.0:
        raise SkillError("a push or pull needs a zoom amount above 0%")
    states = _read(ctx, _targets(ctx, track, which, "animate"))
    plans = []
    for st in states:
        base_s, base_p = st.base()
        dur = st.duration if seconds is None else min(st.duration, _f(seconds, "seconds"))
        if dur <= 0:
            raise SkillError("the length of the move must be above 0 seconds")
        samples = ease_samples(dur, st.fps, easing)
        cov0 = st.cover(base_s)
        skeys, pkeys = [], []
        for t, e in samples:
            kf = 1 + (k - 1) * e if direction == "in" else k - (k - 1) * e
            s = base_s * kf
            if not 1 <= s <= 1000:
                raise SkillError(f"{st.name} would reach {_fmt(s)}% scale, outside what Premiere accepts here")
            skeys.append({"t": round(t, 6), "v": round(s, 4)})
            if focus:
                pos, _ = zoom_pose(base_p, st.anchor, cov0, kf, focus, drift, (kf - 1) / (k - 1))
                pkeys.append({"t": round(t, 6), "v": [round(pos[0], 6), round(pos[1], 6)]})
        st.remember()
        plans.append((st, st.item(clear=True, scaleKeys=skeys, positionKeys=pkeys or None,
                                  position=None if pkeys else [round(base_p[0], 6), round(base_p[1], 6)])))
    done, failed = _commit(ctx, "Push in" if direction == "in" else "Pull out", plans)
    st0, it0, _ = done[0]
    word = "Pushed in" if direction == "in" else "Pulled out"
    base_s = st0.base()[0]
    span = f" over {_fmt(dur)} s" if seconds is not None else f" over the {'clip' if len(done) == 1 else 'clips'}"
    return (f"{word} {_pct_text(k)} on {_names([s.clip for s, _, _ in done])}{span}, "
            f"{'easing in and out' if easing == 'ease' else easing + ' motion'} ({len(it0['scaleKeys'])} keyframes, "
            f"scale {_fmt(base_s)} {'to' if direction == 'in' else 'from'} {_fmt(base_s * k)}).") + _tail(done, failed)


def op_reset(ctx, what: str = "all", track=None, which=None) -> str:
    """Back to the clip's own framing and remove zoom keyframes. what: all, scale or position."""
    what = (what or "all").lower()
    if what not in ("all", "scale", "position"):
        raise SkillError("reset what? all, scale or position")
    states = _read(ctx, _targets(ctx, track, which, "reset the zoom on"))
    plans, skipped, had_memory = [], [], {}
    for st in states:
        s, p = st.reset_target()
        had_memory[st.key] = st.key in _BASE
        do_scale, do_pos = what in ("all", "scale"), what in ("all", "position")
        clear_scale, clear_pos = do_scale and bool(st.scale_keys), do_pos and bool(st.pos_keys)
        clear = "all" if clear_scale and clear_pos else "scale" if clear_scale else "position" if clear_pos else None
        set_scale = do_scale and (clear_scale or abs(st.scale - s) >= 0.01)
        set_pos = do_pos and (clear_pos or max(abs(st.position[0] - p[0]), abs(st.position[1] - p[1])) >= 1e-4)
        if not (set_scale or set_pos or clear):
            skipped.append(st)
            continue
        plans.append((st, st.item(clear=clear, scale=round(s, 4) if set_scale else None,
                                  position=[round(p[0], 6), round(p[1], 6)] if set_pos else None)))
    if not plans:
        return f"{_names([s.clip for s in skipped])} {'is' if len(skipped) == 1 else 'are'} already at the base framing."
    done, failed = _commit(ctx, "Reset zoom", plans)
    for st, _, _ in done:
        if what == "all":
            _BASE.pop(st.key, None)
    st0, it0, row0 = done[0]
    noun = {"all": "zoom", "scale": "scale", "position": "position"}[what]
    detail = f" (scale {_fmt(st0.scale)} to {_fmt(_after_scale(row0))})" if len(done) == 1 and what != "position" and _after_scale(row0) is not None else ""
    mem = "" if had_memory[st0.key] or st0.animated or what == "position" else " to 100% and centred"
    anim = " and removed the keyframes" if any(s.animated for s, _, _ in done) else ""
    return f"Reset the {noun} on {_names([s.clip for s, _, _ in done])}{anim}{detail}{mem}." + _tail(done, failed)


def op_nudge(ctx, direction: str, amount: float, track=None, which=None) -> str:
    """Move the picture by a fraction of the frame width/height."""
    dx, dy = nudge_delta(direction, amount)
    states = _read(ctx, _targets(ctx, track, which, "nudge"))
    plans, warn = [], []
    for st in states:
        _refuse_animated(st, "reset it before nudging")
        pos = [st.position[0] + dx, st.position[1] + dy]
        c = st.cover()
        if c:
            _, moved = clamp_position(pos, st.anchor, c)
            if moved:
                warn.append(st.name)
        st.remember()
        plans.append((st, st.item(position=[round(pos[0], 6), round(pos[1], 6)])))
    done, failed = _commit(ctx, "Nudge", plans)
    d = f"{round(amount * 100, 1):g}% of the frame {'width' if direction in ('left', 'right') else 'height'}"
    msg = f"Nudged {_names([s.clip for s, _, _ in done])} {direction} by {d}."
    if warn:
        msg += " The picture's edge now shows on " + (", ".join(warn) if len(warn) <= 3 else f"{len(warn)} clips") + "."
    return msg + _tail(done, failed)


def op_fit(ctx, mode: str = "fill", track=None, which=None) -> str:
    """Scale so the picture covers the frame (fill) or sits whole inside it (fit), from the real source size."""
    states = _read(ctx, _targets(ctx, track, which, "rescale"))
    plans = []
    for st in states:
        _refuse_animated(st, "reset it first")
        src = st.src()
        if not src or not st.seq[0]:
            raise SkillError(f"I cannot read the size of {st.name}'s media, so I cannot work out the fit; set the scale with zoom_set instead")
        s = fill_scale(src, st.seq) if mode == "fill" else fit_scale(src, st.seq)
        st.remember()
        plans.append((st, st.item(scale=round(s, 4))))
    done, failed = _commit(ctx, "Scale to " + mode, plans)
    st0, it0, row0 = done[0]
    msg = f"Scaled {_names([s.clip for s, _, _ in done])} to {'fill' if mode == 'fill' else 'fit'} the frame"
    if len(done) == 1:
        msg += f" (scale {_fmt(st0.scale)} to {_fmt(_after_scale(row0))})"
        c = cover(st0.src(), st0.seq, it0["scale"])
        if c and mode == "fill":
            cut = max(1 - 1 / c[0], 1 - 1 / c[1])
            if cut > 0.01:
                msg += f"; about {round(cut * 100)}% of the picture's {'sides' if c[0] > c[1] else 'top and bottom'} is cropped"
        elif c and mode == "fit":
            bars = "left and right" if c[0] < c[1] else "top and bottom"
            if min(c) < 0.99:
                msg += f"; bars show at the {bars}"
    return msg + "." + _tail(done, failed)


def op_set(ctx, scale=None, x=None, y=None, track=None, which=None) -> str:
    """Set Scale (percent) and/or Position (frame fractions) exactly."""
    if scale is None and x is None and y is None:
        raise SkillError("set what? a scale in percent and/or a position")
    sc = None if scale is None else _f(scale, "scale")
    if sc is not None and not 1 <= sc <= 1000:
        raise SkillError("scale must be between 1% and 1000%")
    states = _read(ctx, _targets(ctx, track, which, "set the scale on"))
    plans = []
    for st in states:
        _refuse_animated(st, "reset it first")
        pos = None
        if x is not None or y is not None:
            pos = [st.position[0] if x is None else _frac(x), st.position[1] if y is None else _frac(y)]
        st.remember()
        plans.append((st, st.item(scale=sc, position=None if pos is None else [round(pos[0], 6), round(pos[1], 6)])))
    done, failed = _commit(ctx, "Set scale", plans)
    bits = ([f"scale {_fmt(sc)}%"] if sc is not None else []) + ([f"position {_fmt(plans[0][1]['position'][0] * 100)}%, {_fmt(plans[0][1]['position'][1] * 100)}%"] if plans[0][1].get("position") else [])
    return f"Set {_names([s.clip for s, _, _ in done])} to {' and '.join(bits)}." + _tail(done, failed)


def _frac(v) -> float:
    n = _f(v, "position")
    return n / 100.0 if abs(n) > 5 else n


def op_kenburns(ctx, style: str = "auto", k: float = NORMAL, easing: str = "ease", focus=None, drift: float = 1.0,
                track=None, which=None) -> str:
    """A slow zoom or pan across a still (or any clip): the picture starts filling the frame and never shows an edge."""
    k = check_factor(k)
    if k <= 1.0:
        raise SkillError("Ken Burns needs a zoom amount above 0%")
    style = re.sub(r"[\s-]+", "_", (style or "auto").strip().lower())
    states = _read(ctx, _targets(ctx, track, which, "add Ken Burns to"))
    plans, used = [], []
    for i, st in enumerate(states):
        src = st.src()
        chosen = kenburns_styles(src, st.seq, i) if style == "auto" else style
        base_s = fill_scale(src, st.seq) if src and st.seq[0] else st.base()[0]
        base_p = [0.5, 0.5] if src else st.base()[1]
        cb = cover(src, st.seq, base_s) or (1.0, 1.0)
        mv = kenburns_plan(chosen, base_s, base_p, cb, st.anchor, k, focus, drift)
        samples = ease_samples(st.duration, st.fps, easing)
        s0, p0 = mv["start"]
        s1, p1 = mv["end"]
        skeys = [{"t": round(t, 6), "v": round(lerp(s0, s1, e), 4)} for t, e in samples]
        pkeys = [{"t": round(t, 6), "v": [round(v, 6) for v in lerp(p0, p1, e)]} for t, e in samples]
        if max(abs(p0[0] - p1[0]), abs(p0[1] - p1[1])) < 1e-6:
            pkeys = []
        st.remember()
        plans.append((st, st.item(clear=True, scaleKeys=skeys, positionKeys=pkeys or None,
                                  position=None if pkeys else [round(p0[0], 6), round(p0[1], 6)])))
        used.append(chosen)
    done, failed = _commit(ctx, "Ken Burns", plans)
    kinds = sorted(set(used))
    how = ", ".join(x.replace("_", " ") for x in kinds)
    return (f"Added a Ken Burns {how} ({_pct_text(k)}) to {_names([s.clip for s, _, _ in done])}, "
            f"easing {'in and out' if easing == 'ease' else easing}; the picture starts filling the frame.") + _tail(done, failed)


def op_alternate(ctx, k: float = NORMAL, start_with: str = "second", track=None) -> str:
    """Punch in on every other selected clip (or every other clip on a track): the classic interview rhythm."""
    k = check_factor(k)
    if k <= 1.0:
        raise SkillError("alternating punch-ins need a zoom amount above 0%")
    tl = ctx.timeline()
    has_sel = any(c.get("selected") for t in tl["tracks"]["video"] for c in t["clips"])
    targets = _targets(ctx, track, None if has_sel else "all", "punch in on every other clip of", always_ask=not has_sel)
    if len(targets) < 2:
        raise SkillError("I need at least two clips: select them, or tell me the track")
    first = 0 if str(start_with).lower().startswith("first") else 1
    states = _read(ctx, targets)
    plans = []
    for i, st in enumerate(states):
        if i % 2 != first:
            continue
        _refuse_animated(st)
        base_s, base_p = st.base()
        st.remember()
        plans.append((st, st.item(scale=round(base_s * k, 4), position=[round(base_p[0], 6), round(base_p[1], 6)])))
    done, failed = _commit(ctx, "Alternate punch-ins", plans)
    return (f"Punched in {_pct_text(k)} on {len(done)} of {len(states)} clips, every other one starting with the "
            f"{'first' if first == 0 else 'second'}; the rest stay wide.") + _tail(done, failed)


def op_info(ctx, track=None, which=None) -> str:
    states = _read(ctx, _targets(ctx, track, which, "read"))
    rows = []
    for st in states[:4]:
        b = _BASE.get(st.key)
        z = ""
        if st.animated:
            z = f", animated {_fmt(min(k['v'] for k in st.scale_keys))} to {_fmt(max(k['v'] for k in st.scale_keys))}" if st.scale_keys else ", position animated"
        elif b and b[0]:
            z = f", {_pct_text(st.scale / b[0])} {'tighter' if st.scale > b[0] else 'wider'} than before"
        rows.append(f"{st.name}: scale {_fmt(st.scale)}%, position {_fmt(st.position[0] * 100)}% / {_fmt(st.position[1] * 100)}%{z}")
    more = f" (and {len(states) - 4} more)" if len(states) > 4 else ""
    return "; ".join(rows) + more + "."


# ================================================================ instant commands

_THIS = r"(?:it|this|that|the clip|this clip|that clip|the shot|this shot|that shot)"
_ON_THIS = r"(?: (?:on|of|for|to) " + _THIS + r")?"
_AMT = r"(?: (?P<amt>" + _AMOUNT_RX + r"))?"
_PCT = r"(?: ?(?:%|percent))"


@command("zoom_in",
         r"(?:zoom in|punch in)" + _ON_THIS + _AMT,
         r"(?:zoom in|punch in)(?: by)? (?P<pct>{num})" + _PCT,
         r"(?:zoom|punch|scale)(?: in)? (?:to|up to) (?P<to>{num})" + _PCT,
         r"(?:zoom in|punch in) on the (?P<focus>left|right|top|bottom|center|centre|top left|top right|bottom left|bottom right)(?: side| half)?" + _AMT,
         examples=["zoom in slightly", "punch in", "zoom in 10 percent", "zoom in on the left", "punch in a lot"])
def zoom_in_cmd(ctx, amt=None, pct=None, to=None, focus=None):
    if to is not None:
        k = _f(to) / 100.0
    elif pct is not None:
        k = percent_factor(pct)
    else:
        k = amount_factor(amt)
    return op_punch(ctx, k, parse_focus(focus))


@command("zoom_out",
         r"zoom out" + _ON_THIS + r"(?: (?P<amt>slightly|a bit|a little|a touch|a lot|more))?",
         r"zoom out(?: by)? (?P<pct>{num})" + _PCT,
         examples=["zoom out a bit", "zoom out 10 percent", "zoom out on this clip"])
def zoom_out_cmd(ctx, amt=None, pct=None):
    k = 1 / (percent_factor(pct) if pct is not None else amount_factor(amt))
    return op_punch(ctx, k)


@command("zoom_push",
         r"(?:add (?:a |an )?)?(?:(?P<how>slow|slowly|subtle|gentle|slight|dramatic|big|fast) )?push in" + _ON_THIS + r"(?: (?P<how2>slowly|slightly|a bit|a little))?",
         r"(?:slowly zoom in|zoom in slowly|slow zoom in)" + _ON_THIS,
         r"(?:add (?:a |an )?)?(?:slow )?push in(?: by)? (?P<pct>{num})" + _PCT,
         examples=["slow push in", "push in slowly", "add a push in", "slowly zoom in", "push in 20 percent"])
def zoom_push_cmd(ctx, how=None, how2=None, pct=None):
    k = percent_factor(pct) if pct is not None else amount_factor(how or how2, NORMAL)
    return op_motion(ctx, "in", k)


@command("zoom_pull",
         r"(?:add (?:a |an )?)?(?:(?P<how>slow|slowly|subtle|gentle|slight|dramatic|big|fast) )?(?:pull out|pull back)" + _ON_THIS + r"(?: (?P<how2>slowly|slightly|a bit|a little))?",
         r"(?:slowly zoom out|zoom out slowly|slow zoom out)" + _ON_THIS,
         examples=["slow pull out", "pull out slowly", "add a pull back", "slowly zoom out"])
def zoom_pull_cmd(ctx, how=None, how2=None):
    return op_motion(ctx, "out", amount_factor(how or how2, NORMAL))


@command("zoom_reset",
         r"(?:reset|clear|remove|cancel|get rid of) (?:the |this |that )?(?P<what>zoom|punch in|push in|pull out|ken burns|zoom keyframes|zoom animation)" + _ON_THIS,
         r"(?:unzoom|un zoom)" + _ON_THIS,
         r"(?:put|set) (?:the )?(?:zoom|scale) back to normal" + _ON_THIS,
         examples=["reset the zoom", "remove the ken burns", "unzoom", "clear the zoom on this clip"])
def zoom_reset_cmd(ctx, what=None):
    return op_reset(ctx, "all")


@command("zoom_nudge",
         r"(?:nudge(?: " + _THIS + r")?|(?:move|shift) " + _THIS + r") (?P<way>left|right|up|down)(?: (?P<size>a bit|a little|slightly|a lot|a touch))?",
         r"(?:nudge(?: " + _THIS + r")?|(?:move|shift) " + _THIS + r") (?P<way>left|right|up|down)(?: by)? (?P<n>{num}) ?(?P<unit>%|percent|pixels?|px)",
         examples=["nudge it left", "move this up a bit", "nudge the clip right by 50 pixels", "shift it down 5 percent"])
def zoom_nudge_cmd(ctx, way=None, size=None, n=None, unit=None):
    return op_nudge(ctx, way, _nudge_amount(ctx, way, size, n, unit))


def _nudge_amount(ctx, direction, size=None, n=None, unit=None) -> float:
    """A nudge as a fraction of the frame: 'a bit' 2%, default 5%, 'a lot' 15%, or N percent / N pixels."""
    if n is not None:
        v = _f(n, "amount")
        u = str(unit or "").strip().lower()
        if u.startswith("pix") or u == "px":
            tl = ctx.timeline()
            size_px = float((tl.get("width") if direction in ("left", "right") else tl.get("height")) or 0)
            if not size_px:
                raise SkillError("I do not know the sequence size, so I cannot convert pixels; say percent")
            return v / size_px
        return v / 100.0
    return {"a bit": 0.02, "a little": 0.02, "slightly": 0.02, "a touch": 0.01, "a lot": 0.15}.get(size or "", 0.05)


# "scale to fill", "scale to fit" and "reset position/scale/motion" are clipprops' instant commands; the AI tools
# zoom_fit and zoom_reset below do the same work with the exact source size and the remembered framing.


@command("zoom_set",
         r"(?:set|change)(?: the)? (?:scale|zoom)" + _ON_THIS + r" to (?P<n>{num})" + _PCT + "?",
         r"scale " + _THIS + r" to (?P<n>{num})" + _PCT,
         examples=["set scale to 120", "set the zoom to 90 percent", "scale this clip to 150%"])
def zoom_set_cmd(ctx, n=None):
    return op_set(ctx, scale=n)


@command("zoom_kenburns",
         r"(?:(?:add|apply|do|give " + _THIS + r") )?(?:a |the )?ken burns(?: effect)?(?: (?:on|to|for) (?:this|it|that|the)(?: photo| image| still| picture| clip)?)?",
         r"(?:animate|make a move on|add motion to) (?:this|it|that|the) (?:photo|image|still|picture)",
         r"(?:slow zoom|slowly zoom) on (?:this|the) (?:photo|image|still|picture)",
         examples=["ken burns", "add a ken burns effect", "animate this photo", "slow zoom on this still"])
def zoom_kenburns_cmd(ctx):
    return op_kenburns(ctx)


@command("zoom_alternate",
         r"(?:punch in|zoom in)(?: on)? every other (?:clip|shot|cut)",
         r"alternate(?: the)? (?:zoom|punch ?ins?)",
         r"alternating punch ?ins?",
         examples=["punch in on every other clip", "alternate the zoom", "alternating punch ins"])
def zoom_alternate_cmd(ctx):
    return op_alternate(ctx)


@command("zoom_info",
         r"what(?:'s| is) the (?:zoom|scale)" + _ON_THIS,
         r"how (?:far )?zoomed in is " + _THIS,
         examples=["what's the zoom on this clip", "what is the scale", "how zoomed in is this"])
def zoom_info_cmd(ctx):
    return op_info(ctx)


# ================================================================ tools for the AI

_COMMON = {"track": "optional video track like V2 (default: the selected clips, else the clip under the playhead)",
           "which": "selected|playhead|all (all = every clip on the track; asks first)"}


def _k_from(percent, to_percent=None, default=NORMAL):
    if to_percent is not None:
        return _f(to_percent, "to_percent") / 100.0
    if percent is not None:
        return percent_factor(percent)
    return default


@tool("zoom_punch", "Zoom the selected clip(s) in or out by a fixed amount (a punch-in), anchored on the centre or on a subject "
      "point so the subject stays framed without exposing the picture's edge. Relative to the clip's current framing.",
      dict({"percent": "number, 15 = 15% bigger (default 15), -13 = zoom out",
            "to_percent": "number, alternative: framing as % of the clip's original (120 = 20% bigger than it started)",
            "focus": "left|right|top|bottom|center|top left|top right|bottom left|bottom right",
            "focus_x": "0..1 from the left edge of the frame, the subject's place", "focus_y": "0..1 from the top",
            "drift": "0..1 how far the subject moves toward the centre (default 1)"}, **_COMMON),
      keywords=["punch in", "zoom in", "zoom out", "scale up", "tighter", "closer", "crop in", "bigger", "enlarge", "scale", "subject"])
def zoom_punch_tool(ctx, percent=None, to_percent=None, focus=None, focus_x=None, focus_y=None, drift=1.0, track=None, which=None):
    k = _k_from(percent, to_percent)
    return op_punch(ctx, k, parse_focus(focus, focus_x, focus_y), clamp(_f(drift, "drift"), 0, 1), track, which, absolute=to_percent is not None)


@tool("zoom_motion", "Animate a slow push-in (zoom in over the clip) or pull-out (start tight, end wide) with eased keyframes on Scale "
      "(and Position when a focus point is given). Replaces any earlier zoom animation on the clip.",
      dict({"direction": "in|out (in = push in, out = pull out)", "percent": "number, total zoom change, default 15",
            "easing": "ease|linear|in|out (default ease: smooth start and finish)",
            "seconds": "optional length of the move from the clip start (default the whole clip)",
            "focus": "left|right|top|bottom|center|corner names", "focus_x": "0..1", "focus_y": "0..1",
            "drift": "0..1 how far the subject drifts to centre (default 1)"}, **_COMMON),
      keywords=["push in", "pull out", "pull back", "slow zoom", "dolly", "camera move", "keyframes", "animate zoom", "ease", "scale keyframes", "motion"])
def zoom_motion_tool(ctx, direction="in", percent=None, easing="ease", seconds=None, focus=None, focus_x=None, focus_y=None, drift=1.0, track=None, which=None):
    d = "out" if str(direction).lower().startswith("o") else "in"
    return op_motion(ctx, d, _k_from(percent), parse_easing(easing), seconds, parse_focus(focus, focus_x, focus_y),
                     clamp(_f(drift, "drift"), 0, 1), track, which)


@tool("zoom_reset", "Reset the zoom: back to the clip's own framing (remembered, else 100% centred) and remove zoom keyframes.",
      dict({"what": "all|scale|position (default all)"}, **_COMMON), keywords=["reset zoom", "reset scale", "reset position", "remove keyframes", "undo zoom", "unzoom", "normal size", "default motion"])
def zoom_reset_tool(ctx, what="all", track=None, which=None):
    return op_reset(ctx, what, track, which)


@tool("zoom_nudge", "Move the picture (Position) left/right/up/down by a fraction of the frame, or by pixels.",
      dict({"direction": "left|right|up|down", "amount": "number, default 5", "unit": "percent|pixels (default percent of the frame)"}, **_COMMON),
      keywords=["nudge", "move", "shift", "reposition", "position", "offset", "pan"])
def zoom_nudge_tool(ctx, direction="left", amount=5, unit="percent", track=None, which=None):
    d = str(direction).lower()
    return op_nudge(ctx, d, _nudge_amount(ctx, d, None, amount, unit), track, which)


@tool("zoom_fit", "Scale the clip(s) from their real source size so the picture fills the frame (crops the overflow) or fits "
      "whole inside it (bars). For stills and mismatched footage.",
      dict({"mode": "fill|fit (default fill)"}, **_COMMON), keywords=["scale to fill", "fit to frame", "frame size", "fill frame", "letterbox", "pillarbox", "black bars", "crop to fill", "resize", "scale to frame"])
def zoom_fit_tool(ctx, mode="fill", track=None, which=None):
    return op_fit(ctx, "fit" if str(mode).lower().startswith("fit") else "fill", track, which)


@tool("zoom_set", "Set Scale (percent of the source) and/or Position (0..1 frame fractions, 0.5 = centre) exactly.",
      dict({"scale": "number, percent (100 = source size)", "x": "number 0..1, picture centre across the frame", "y": "number 0..1, down the frame"}, **_COMMON),
      keywords=["set scale", "set position", "exact scale", "motion values", "scale to", "position to"])
def zoom_set_tool(ctx, scale=None, x=None, y=None, track=None, which=None):
    return op_set(ctx, scale, x, y, track, which)


@tool("zoom_kenburns", "Ken Burns on stills (or any clip): a slow eased zoom or pan across the picture that never shows an edge. "
      "auto picks zoom for tall/normal pictures and a pan for wide ones, alternating on several clips.",
      dict({"style": "auto|zoom_in|zoom_out|pan_left|pan_right|pan_up|pan_down", "percent": "number, zoom amount, default 15",
            "easing": "ease|linear|in|out", "focus": "optional subject place for zooms", "focus_x": "0..1", "focus_y": "0..1"}, **_COMMON),
      keywords=["ken burns", "photo", "still image", "picture", "pan and zoom", "slideshow", "animate photo", "pan", "documentary"])
def zoom_kenburns_tool(ctx, style="auto", percent=None, easing="ease", focus=None, focus_x=None, focus_y=None, track=None, which=None):
    return op_kenburns(ctx, style, _k_from(percent), parse_easing(easing), parse_focus(focus, focus_x, focus_y), 1.0, track, which)


@tool("zoom_alternate", "Punch in on every other clip (selected clips, or a whole track) for an interview or talking-head rhythm; "
      "the other clips stay wide. Idempotent: it zooms from each clip's original framing.",
      {"percent": "number, default 15", "start_with": "first|second (which clip gets the punch-in; default second)",
       "track": "video track like V1 when nothing is selected"},
      keywords=["every other", "alternate", "interview", "talking head", "rhythm", "punch in", "two camera", "jump cut"])
def zoom_alternate_tool(ctx, percent=None, start_with="second", track=None):
    return op_alternate(ctx, _k_from(percent), start_with, track)


@tool("zoom_info", "Read the Scale and Position (and animation) of the selected clip(s) or the clip under the playhead.",
      dict({}, **_COMMON), keywords=["scale value", "position value", "how zoomed", "motion values", "read zoom"])
def zoom_info_tool(ctx, track=None, which=None):
    return op_info(ctx, track, which)
