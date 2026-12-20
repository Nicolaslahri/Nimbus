"""Keyframes: add, animate, ease/smooth, clear, speed ramps and motion blur on clips in Premiere.

Instant commands ("ease these keyframes", "remove all scale keyframes", "speed ramp", "add motion blur") and AI tools
(keyframes_*). The Premiere side is integrations/premiere/panel/src/host/nimbus/keyframes.jsx; every change there is
read back and comes with verified:true/false/null.

What Premiere's scripting allows (the honest limits)
- Interpolation is per keyframe: linear (0), hold (4), bezier (5) or time (6). Bezier keys get Premiere's default
  handles: handle length/influence and one-sided easing are not scriptable.
- "Ease in", "ease out", "ease in and out" and "smooth" therefore do not use Bezier handles. They sample the curve into
  linear keyframes (cubic curves, whole frames, at most 16 keys per move, first and last key untouched) so the motion is
  a true ease whatever the handles do. "Ease in" = slow start, "ease out" = slow end (same as the zoom skill).
- Keys are written with setTimeVarying -> addKey -> setValueAtKey, or the other order when this Premiere drops keys; the
  host reports which order and which time base (generated media has a one-hour in-point) worked.
- Premiere 26.2+ can hold keys that read back but do not show, so a read-back is not proof until the capability probe has
  shown it is; until then answers say "check the Effect Controls".
- Speed ramps use the Time Remapping Speed keyframes when Premiere exposes them. If not, the clip is cut into pieces
  with different constant speeds (after approval); that fallback changes video only and steps the speed.
- Motion blur is the Transform effect's Shutter Angle. It only blurs motion animated on Transform, not on Motion.
"""
from __future__ import annotations

import json
import re

from .core import NeedsApproval, SkillError, command, num, tool

# ================================================================ property names

# canonical name -> (jsx property, track kind, label shown to the user)
PROPS = {
    "position": ("position", "video", "position"),
    "scale": ("scale", "video", "scale"),
    "rotation": ("rotation", "video", "rotation"),
    "opacity": ("opacity", "video", "opacity"),
    "anchor point": ("anchor point", "video", "anchor point"),
    "volume": ("volume", "audio", "volume"),
}
SYNONYMS = {
    "pos": "position", "movement": "position", "scale": "scale", "zoom": "scale", "size": "scale",
    "rotate": "rotation", "angle": "rotation", "transparency": "opacity", "fade": "opacity",
    "audio level": "volume", "level": "volume", "gain": "volume", "anchor": "anchor point",
}
PROP_WORDS = sorted(set(list(PROPS) + list(SYNONYMS)), key=len, reverse=True)
PROP = "(?:" + "|".join(re.escape(w) for w in PROP_WORDS) + ")"
KF = r"key ?frames?"
WHEN = (r"here|now|at the playhead|at playhead|at the start|at the beginning|at the end|at both ends|at the edges|"
        r"at the start and end|at start and end|on both ends|at both ends of the clip")


def resolve_prop(text: str | None) -> tuple[str, str, str] | None:
    """'zoom' -> ('scale','video','scale'). 'Gaussian Blur:Blurriness' (an exact effect parameter) passes through."""
    if not text:
        return None
    t = re.sub(r"\s+", " ", str(text).strip().lower())
    if t in ("all", "everything", "keyframes", "keyframe"):
        return None
    t = SYNONYMS.get(t, t)
    if t in PROPS:
        return PROPS[t]
    if t in ("speed", "time remapping"):
        return ("speed", "video", "speed")
    if ":" in t or t:
        return (str(text).strip(), "video", str(text).strip())  # any effect parameter, searched by name in Premiere
    return None


# ================================================================ pure logic (no Premiere)

def norm_value(v):
    """What the user or AI said -> what the jsx accepts: None keeps the current value; numbers; [x, y];
    '110%' -> 110; 'x1.15' -> {mul: 1.15}; '+10' -> {add: 10}; {dx, dy} moves a position by fractions of the frame."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, (list, tuple)):
        return [float(x) for x in v]
    if isinstance(v, dict):
        return {k: float(x) for k, x in v.items() if k in ("mul", "add", "dx", "dy")} or None
    s = str(v).strip().lower().replace("percent", "%").replace("degrees", "").replace("degree", "").replace("°", "")
    if s in ("", "current", "now", "same", "as is", "none"):
        return None
    m = re.fullmatch(r"[x*]\s*(\d+(?:\.\d+)?)", s)
    if m:
        return {"mul": float(m.group(1))}
    m = re.fullmatch(r"\+\s*(\d+(?:\.\d+)?)\s*%?", s)
    if m:
        return {"add": float(m.group(1))}
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*%?", s)
    if m:
        return float(m.group(1))
    if "," in s:
        try:
            return [float(x) for x in s.strip("[]() ").split(",")]
        except ValueError:
            pass
    raise SkillError(f"I could not read the value {v!r}")


def last_frame(clip: dict, fps: float) -> float:
    """The last frame a clip shows (its end is exclusive, so keys exactly at 'end' fall outside it)."""
    return max(clip["start"], clip["end"] - 1.0 / fps)


def _snap(t: float, fps: float) -> float:
    return round(t * fps) / fps


def resolve_times(when, clip: dict, playhead: float, fps: float) -> list[float]:
    """Where keyframes go, in sequence seconds on the frame grid. when: 'playhead' | 'start' | 'end' | 'edges' | a
    number or list of numbers (seconds from the clip start). Empty list = the playhead is not over this clip."""
    lo, hi = clip["start"], last_frame(clip, fps)
    if when is None or (isinstance(when, str) and not when.strip()):
        when = "playhead"
    if isinstance(when, (int, float)):
        when = [when]
    if isinstance(when, str):
        w = when.lower().strip()
        if re.fullmatch(r"-?\d+(?:\.\d+)?(?:\s*,\s*-?\d+(?:\.\d+)?)*", w):
            when = [float(x) for x in w.split(",")]
        elif w in ("start", "beginning", "at the start", "at the beginning", "in"):
            return [_snap(lo, fps)]
        elif w in ("end", "at the end", "out"):
            return [_snap(hi, fps)]
        elif w in ("edges", "both", "both ends", "at the edges", "at both ends", "on both ends", "start and end",
                   "at the start and end", "at start and end", "at both ends of the clip", "ends"):
            return [_snap(lo, fps), _snap(hi, fps)] if hi > lo else [_snap(lo, fps)]
        elif w in ("playhead", "here", "now", "at the playhead", "at playhead", "current"):
            return [_snap(playhead, fps)] if lo - 1e-6 <= playhead <= clip["end"] - 1e-6 else []
        else:
            raise SkillError(f"I don't know where {when!r} is; use playhead, start, end, edges, or seconds from the clip start")
    out = []
    for x in when:
        t = clip["start"] + float(x)
        if t < lo - 1e-6 or t > clip["end"] + 1e-6:
            raise SkillError(f"{x} s is outside this {clip['end'] - clip['start']:.2f} s clip")
        out.append(_snap(min(max(t, lo), hi), fps))
    return sorted(set(out))


def plan_animation(clip: dict, fps: float, frm, to, over: str = "clip", seconds: float | None = None) -> list[dict]:
    """Two keyframes that animate a property from frm to to. over: clip (whole clip) | first | last (seconds long)."""
    lo, hi = _snap(clip["start"], fps), _snap(last_frame(clip, fps), fps)
    over = (over or "clip").lower()
    if over in ("first", "start", "beginning", "in"):
        hi = _snap(min(hi, lo + float(seconds or 1.0)), fps)
    elif over in ("last", "end", "out"):
        lo = _snap(max(lo, hi - float(seconds or 1.0)), fps)
    elif over != "clip":
        raise SkillError("over must be clip, first or last")
    if hi - lo < 1.0 / fps - 1e-9:
        raise SkillError("that clip is too short to animate")
    return [{"time": lo, "value": norm_value(frm)}, {"time": hi, "value": norm_value(to)}]


def ease_selection(n_keys: int, side: str) -> list[int]:
    """Which keys (by index) get eased. in = every key except the first (motion arrives); out = every key except the
    last (motion leaves); both = all. Mirrors nimbusKeyframesInterp."""
    idx = list(range(n_keys))
    if n_keys > 1 and side == "in":
        return idx[1:]
    if n_keys > 1 and side == "out":
        return idx[:-1]
    return idx


# ---- speed ramps

RAMP_STYLES = {
    "dip": "100% to slow and back to 100%",
    "ramp_down": "100% easing down to slow, staying slow",
    "ramp_up": "100% accelerating to fast",
    "pulse": "fast, dropping to slow in the middle, fast again",
    "slow_start": "slow first, then back to 100%",
    "slow_end": "100%, then slow for the last part",
}


def ramp_points(style: str, duration: float, slow: float = 25.0, fast: float = 300.0) -> list[tuple[float, float]]:
    """Speed curve as [(seconds from clip start, speed %)], first at 0 and last at duration."""
    d = float(duration)
    r = min(max(0.12 * d, 0.2), 0.15 * d)       # how long each change takes
    pts = {
        "dip": [(0, 100), (0.35 * d, 100), (0.35 * d + r, slow), (0.65 * d - r, slow), (0.65 * d, 100), (d, 100)],
        "ramp_down": [(0, 100), (0.4 * d, 100), (0.4 * d + 2 * r, slow), (d, slow)],
        "ramp_up": [(0, 100), (0.4 * d, 100), (d, fast)],
        "pulse": [(0, fast), (0.3 * d, fast), (0.3 * d + r, slow), (0.7 * d - r, slow), (0.7 * d, fast), (d, fast)],
        "slow_start": [(0, slow), (0.3 * d, slow), (0.3 * d + r, 100), (d, 100)],
        "slow_end": [(0, 100), (0.7 * d - r, 100), (0.7 * d, slow), (d, slow)],
    }.get(style)
    if pts is None:
        raise SkillError(f"unknown speed ramp {style!r}; choose from {', '.join(RAMP_STYLES)}")
    out: list[tuple[float, float]] = []
    for t, s in pts:
        if out and t <= out[-1][0] + 1e-6:
            continue
        out.append((round(t, 4), float(s)))
    if out[-1][0] < d - 1e-6:
        out.append((d, out[-1][1]))
    return out


def ramp_source_used(points: list[tuple[float, float]]) -> float:
    """Seconds of source footage the speed curve plays (area under the speed line)."""
    return sum((b[0] - a[0]) * (a[1] + b[1]) / 200.0 for a, b in zip(points, points[1:]))


def ramp_segments(points: list[tuple[float, float]], fps: float, steps: int = 4) -> list[tuple[float, float, float]]:
    """The ramp as pieces of constant speed [(start, end, speed %)] for the cut-and-retime fallback. Flat parts stay
    one piece; each changing part becomes `steps` pieces at their average speed. Boundaries sit on frames."""
    raw: list[tuple[float, float, float]] = []
    for (t0, s0), (t1, s1) in zip(points, points[1:]):
        if abs(s1 - s0) < 0.5:
            raw.append((t0, t1, s0))
            continue
        for i in range(steps):
            a, b = t0 + (t1 - t0) * i / steps, t0 + (t1 - t0) * (i + 1) / steps
            sa, sb = s0 + (s1 - s0) * i / steps, s0 + (s1 - s0) * (i + 1) / steps
            raw.append((a, b, (sa + sb) / 2))
    out: list[tuple[float, float, float]] = []
    for a, b, s in raw:
        a, b = _snap(a, fps), _snap(b, fps)
        if b - a < 1.0 / fps - 1e-9:
            continue
        if out and abs(out[-1][2] - s) < 0.5 and abs(out[-1][1] - a) < 1e-6:
            out[-1] = (out[-1][0], b, out[-1][2])
        else:
            out.append((a, b, round(s, 1)))
    return out


def fmt_time(s: float) -> str:
    s = float(s)
    return f"{int(s // 60)}:{s % 60:05.2f}" if s >= 60 else f"{s:.2f}".rstrip("0").rstrip(".") + " s"


# ================================================================ shared helpers

def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _clips(ctx, kinds: tuple[str, ...]) -> list[dict]:
    """Selected clips of these kinds, else the clip under the playhead (first kind that has one)."""
    sel = [c for k in kinds for c in ctx.selected(k)]
    if sel:
        return sel
    ph = ctx.timeline()["playhead"]
    for k in kinds:
        c = ctx.clip_at(ph, k)
        if c:
            return [c]
    raise SkillError("select a clip or put the playhead over one")


def _args(c: dict, **extra) -> dict:
    return dict({"trackType": c["trackType"], "trackIndex": c["track"], "clipIndex": c["index"]}, **extra)


def _run(ctx, steps: list[tuple[str, dict]]) -> list[dict]:
    """One bridge round trip; counts Premiere's undo steps (each result reports its own `ops`)."""
    rows = ctx.batch(steps, stop_on_error=False)
    for r in rows:
        if isinstance(r, dict) and r.get("ok") is not False:
            ctx.steps += int(r.get("ops", 0 if r.get("available") is False else 1))
    ctx.stale()
    return rows


def _failed(r) -> bool:
    return isinstance(r, dict) and r.get("ok") is False


def _split(rows: list[dict], clips: list[dict]) -> tuple[list[tuple[dict, dict]], list[str]]:
    good, bad = [], []
    for c, r in zip(clips, rows):
        if _failed(r):
            bad.append(f"{c['name']}: {r.get('error')}")
        else:
            good.append((c, r))
    return good, bad


def _skipped(bad: list[str]) -> str:
    return f" Skipped {_plural(len(bad), 'clip')} ({'; '.join(bad[:2])})." if bad else ""


def _require_verified(good: list[tuple[dict, dict]], what: str) -> bool | None:
    """False -> raise; None -> the change is in but Premiere cannot confirm it; True -> confirmed."""
    unconfirmed = [c["name"] for c, r in good if r.get("verified") is False]
    if unconfirmed:
        raise SkillError(f"Premiere did not take the {what} on {', '.join(unconfirmed[:3])}. Nothing is claimed; "
                         "say 'undo everything you just did' to put it back")
    return None if any(r.get("verified") is None for _, r in good) else True


# ================================================================ add keyframes

def _when_key(when: str | None) -> str | None:
    if not when:
        return None
    w = when.lower()
    if "both" in w or "edges" in w or "start and end" in w:
        return "edges"
    if "start" in w or "beginning" in w:
        return "start"
    if "end" in w:
        return "end"
    return "playhead"


INTERP_MODES = ("linear", "hold", "bezier", "time")       # Premiere codes 0, 4, 5, 6 (read from the capability table in the host)
CURVES = {"in": "slow start", "out": "slow end", "in_out": "slow start and finish", "smooth": "soft slow start and finish"}


def parse_style(word) -> tuple[str, str] | None:
    """What the user said -> ("interp", mode) or ("curve", style); None = no easing asked. Unknown words are errors."""
    w = re.sub(r"[\s_-]+", " ", str(word or "").strip().lower())
    if w in ("", "none", "no", "off"):
        return None
    if w in INTERP_MODES:
        return ("interp", w)
    if w in ("ease", "easy", "easy ease", "eased", "ease in out", "ease in and out", "in out", "in and out", "both", "easy ease in out"):
        return ("curve", "in_out")
    if w in ("in", "ease in", "slow start", "starts slow"):
        return ("curve", "in")
    if w in ("out", "ease out", "slow end", "settle"):
        return ("curve", "out")
    if w in ("smooth", "smoother", "smoothly", "soft", "continuous", "auto"):
        return ("curve", "smooth")
    raise SkillError(f"I don't know the interpolation {word!r}; use ease, ease in, ease out, smooth, linear, hold or bezier")


def _proof_note(good: list[tuple[dict, dict]]) -> str:
    """Premiere 26.2+ can keep keys that read back but do not show: say so until the probe has shown read-back is proof."""
    if any(r.get("readbackProof") is not True for _, r in good):
        return " Written and read back; check the Effect Controls (read-back is not proof on Premiere 26.2+)."
    return ""


def _report_order(rows) -> None:
    """Tell the capability table which key-writing order worked (P01 caches it per Premiere version)."""
    try:
        from . import capabilities
    except ImportError:
        return
    for r in rows:
        order = r.get("order") if isinstance(r, dict) else None
        if order in ("tv_first", "add_first"):
            try:
                capabilities.report("time_varying_first", "native", order == "tv_first")
            except Exception:
                pass
            return


def _span(times: list[float]) -> tuple[float, float]:
    return (min(times), max(times))


def add_keyframes(ctx, prop: str, when="playhead", value=None, ease: str = "") -> str:
    p = resolve_prop(prop)
    if not p:
        raise SkillError("say which property to keyframe: position, scale, rotation, opacity, anchor point or volume")
    jsx_prop, kind, label = p
    clips = _clips(ctx, (kind,))
    ph, fps = ctx.timeline()["playhead"], ctx.fps
    v, style = norm_value(value), parse_style(ease)
    mode = style[1] if style and style[0] == "interp" else ("linear" if style else "")
    todo = [(c, resolve_times(when, c, ph, fps)) for c in clips]
    todo = [(c, t) for c, t in todo if t]
    if not todo:
        raise SkillError("the playhead is not over the clip" if _when_key(when if isinstance(when, str) else None) == "playhead"
                         else "no keyframe times fall on the clip")
    curve = style[1] if style and style[0] == "curve" else None
    steps = []
    for c, ts in todo:
        steps.append(("nimbusKeyframesSet", _args(c, prop=jsx_prop, keysJson=json.dumps([{"time": t, "value": v} for t in ts]),
                                                  interp=mode, timeBase="media")))
        if curve and len(ts) > 1:
            lo, hi = _span(ts)
            steps.append(("nimbusKeyframesEase", _args(c, prop=jsx_prop, style=curve, fromSec=lo, toSec=hi)))
    with ctx.group(f"Add {label} keyframes"):
        rows = _run(ctx, steps)
    # rows come back in step order: a Set row is followed by its Ease row when one was asked for
    paired, i = [], 0
    for c, ts in todo:
        set_row = rows[i]
        i += 1
        ease_row = None
        if curve and len(ts) > 1:
            ease_row = rows[i]
            i += 1
        paired.append((c, set_row, ease_row))
    good, bad = _split([p[1] for p in paired], [p[0] for p in paired])
    if not good:
        raise SkillError(bad[0] if bad else "no keyframes added")
    _require_verified(good, f"{label} keyframes")
    _report_order([r for _, r in good])
    eased = [(c_, e) for c_, s_, e in paired if e is not None and not _failed(e) and not _failed(s_)]
    ease_bad = [e.get("error") for _, s_, e in paired if e is not None and _failed(e) and not _failed(s_)]
    if eased:
        _require_verified(eased, f"{label} ease")
    n = sum(r.get("added", 0) for _, r in good)
    times = sorted({t for c, ts in todo for t in ts})
    where = " and ".join(fmt_time(t - good[0][0]["start"]) for t in times[:3]) if len(good) == 1 else f"{_plural(len(good), 'clip')}"
    how = ""
    if curve:
        sampled = sum(e.get("added", 0) for _, e in eased)
        how = (f" ({CURVES[curve]}: {_plural(sampled, 'extra key')} sampled)" if sampled
               else f" (not eased: {ease_bad[0]})" if ease_bad else " (an ease needs two keys)")
    elif mode == "bezier":
        how = " (bezier, Premiere's default handles)"
    elif mode:
        how = f" ({mode})"
    return f"Added {_plural(n, label + ' keyframe')} on {where}{how}." + _skipped(bad) + _proof_note(good)


@tool("keyframes_add", "Add keyframes on a clip property (position, scale, rotation, opacity, anchor point, volume, or "
      "'Effect:Parameter') at the playhead, clip start, clip end or both edges, keeping the current value or setting one.",
      {"prop": "position|scale|rotation|opacity|anchor point|volume|'Effect:Parameter'",
       "when": "playhead|start|end|edges, or seconds from the clip start (number or comma list)",
       "value": "optional: number, [x,y], 'x1.2' (times current), '+10' (add), {dx,dy} (move by frame fractions); omit to keep current",
       "ease": "optional: ease|smooth|linear|hold applied to the new keys"},
      keywords=["keyframe", "animate", "keyframes", "key frame"])
def keyframes_add_tool(ctx, prop, when="playhead", value=None, ease=""):
    return add_keyframes(ctx, prop, when, value, ease)


@command("keyframes_add",
         rf"(?:add|set|put|drop|make|create) (?:a |an )?{KF} (?:on|for|to) (?:the )?(?P<prop>{PROP})(?: (?P<when>{WHEN}))?",
         rf"(?:add|set|put|drop|make|create) (?:a |an )?(?P<prop>{PROP}) {KF}(?: (?P<when>{WHEN}))?",
         rf"{KF} (?:the )?(?P<prop>{PROP})(?: (?P<when>{WHEN}))?",
         examples=["add a keyframe on scale", "add a scale keyframe at the start", "keyframe the position at both ends",
                   "set a keyframe for opacity here"])
def keyframes_add_cmd(ctx, prop, when=None):
    return add_keyframes(ctx, prop, _when_key(when) or "playhead")


# ================================================================ animate (two keys, one move)

def animate(ctx, prop: str, to_value, from_value=None, over: str = "clip", seconds=None, ease: str = "ease",
            effect: str = "motion") -> str:
    p = resolve_prop(prop)
    if not p or p[1] != "video":
        raise SkillError("animate works on position, scale, rotation or opacity (use the audio tools for volume)")
    jsx_prop, _, label = p
    if str(effect).lower() == "transform":
        jsx_prop = "transform " + jsx_prop      # lets the Transform effect's shutter angle blur this move
    if to_value is None:
        raise SkillError("say what to animate to")
    clips = _clips(ctx, ("video",))
    fps, style = ctx.fps, parse_style(ease)
    curve = style[1] if style and style[0] == "curve" else None
    mode = style[1] if style and style[0] == "interp" else ("linear" if curve else "")
    steps, plans = [], []
    for c in clips:
        keys = plan_animation(c, fps, from_value, to_value, over, num(seconds))
        plans.append(keys)
        steps.append(("nimbusKeyframesSet", _args(c, prop=jsx_prop, keysJson=json.dumps(keys), interp=mode, timeBase="media")))
        if curve:
            steps.append(("nimbusKeyframesEase", _args(c, prop=jsx_prop, style=curve, fromSec=keys[0]["time"], toSec=keys[1]["time"])))
    with ctx.group(f"Animate {label}"):
        rows = _run(ctx, steps)
    step = 2 if curve else 1
    set_rows, ease_rows = rows[0::step], (rows[1::step] if curve else [])
    good, bad = _split(set_rows, clips)
    if not good:
        raise SkillError(bad[0])
    _require_verified(good, f"{label} animation")
    _report_order([r for _, r in good])
    eased = [(c, e) for (c, s_), e in zip(zip(clips, set_rows), ease_rows) if not _failed(e) and not _failed(s_)] if curve else []
    ease_bad = [e.get("error") for e in ease_rows if _failed(e)]
    if eased:
        _require_verified(eased, f"{label} ease")
    a = "from the current value " if from_value is None else f"from {from_value} "
    span = {"clip": "over the whole clip", "first": f"over the first {num(seconds) or 1:g} s", "last": f"over the last {num(seconds) or 1:g} s"}.get(over, "")
    how = ""
    if curve:
        sampled = sum(e.get("added", 0) for _, e in eased)
        how = (f" ({CURVES[curve]}, {_plural(sampled + 2, 'key')})" if eased else f" (not eased: {ease_bad[0] if ease_bad else 'unknown error'})")
    elif mode == "bezier":
        how = " (bezier, Premiere's default handles)"
    return f"Animated {label} {a}to {to_value} {span} on {_plural(len(good), 'clip')}{how}." + _skipped(bad) + _proof_note(good)


@tool("keyframes_animate", "Animate a property between two values with two keyframes (slow push-in, drift, spin, fade). "
      "effect=transform animates on the Transform effect so motion blur applies.",
      {"prop": "position|scale|rotation|opacity", "to_value": "number, [x,y], 'x1.15' (15% bigger), '+10', {dx,dy}",
       "from_value": "optional start value (default: the current value)", "over": "clip|first|last",
       "seconds": "length for first/last", "ease": "ease|in|out|smooth|linear|hold|bezier", "effect": "motion|transform"},
      keywords=["zoom", "push in", "slow zoom", "drift", "ken burns", "move", "spin", "fade opacity"])
def keyframes_animate_tool(ctx, prop, to_value, from_value=None, over="clip", seconds=None, ease="ease", effect="motion"):
    return animate(ctx, prop, to_value, from_value, over, seconds, ease, effect)


_UNIT = r"(?: ?%| percent| degrees?)?"
_N = r"-?\d+(?:\.\d+)?"
_OVER = r"(?: over (?:the )?(?P<which>first |last )?(?P<secs>\d+(?:\.\d+)?) ?(?:s|sec|secs|second|seconds))?"


@command("keyframes_animate",
         rf"animate (?:the )?(?P<prop>{PROP}) from (?P<a>{_N}){_UNIT} to (?P<b>{_N}){_UNIT}{_OVER}",
         rf"(?P<prop>scale|zoom|size|rotation|opacity) from (?P<a>{_N}){_UNIT} to (?P<b>{_N}){_UNIT}{_OVER}",
         rf"zoom (?:to )?(?P<b>{_N}) ?(?:%|percent){_OVER}",
         examples=["animate scale from 100 to 115", "animate the opacity from 0 to 100 percent", "rotation from 0 to 90 degrees",
                   "animate opacity from 0 to 100 over 1 second", "zoom 110 percent over 2 seconds",
                   "animate scale from 100 to 110 over the last 3 seconds"])
def keyframes_animate_cmd(ctx, b, prop=None, a=None, secs=None, which=None):
    over = "clip"
    if secs is not None:
        over = "last" if (which or "").strip() == "last" else "first"
    return animate(ctx, prop or "scale", float(b), None if a is None else float(a), over, None if secs is None else float(secs))


# ================================================================ ease / smooth / interpolation

def _curve_report(good: list[tuple[dict, dict]]) -> tuple[int, int, list[str]]:
    """(keys sampled, moves eased, why some were skipped) from the Ease rows."""
    added = sum(r.get("added", 0) for _, r in good)
    segs = sum(q.get("segments", 0) for _, r in good for q in r.get("properties", []))
    why = sorted({q["skipped"] for _, r in good for q in r.get("properties", []) if q.get("skipped")})
    return added, segs, why


def set_interpolation(ctx, prop: str | None, style: str = "ease", side: str = "both", part: str = "all") -> str:
    side = (side or "both").lower()
    side = {"in and out": "both", "in out": "both", "": "both"}.get(side, side)
    if side not in ("in", "out", "both"):
        raise SkillError("side must be in, out or both")
    parsed = parse_style(style or "ease")
    if parsed is None:
        raise SkillError("style must be ease, smooth, linear or hold")
    kind, what = parsed
    if kind == "curve" and what == "in_out" and side != "both":
        what = side                       # "ease in" / "ease out" said as a side
    p = resolve_prop(prop)
    jsx_prop = p[0] if p else "all"
    kinds = (p[1],) if p else ("video", "audio")
    clips = _clips(ctx, kinds)
    ph = ctx.timeline()["playhead"]
    lo, hi = {"before": (-1, ph), "after": (ph, -1)}.get(part or "all", (-1, -1))
    if kind == "curve":
        steps = [("nimbusKeyframesEase", _args(c, prop=jsx_prop, style=what, fromSec=lo, toSec=hi)) for c in clips]
    else:
        steps = [("nimbusKeyframesInterp", _args(c, prop=jsx_prop, mode=what, side=side, fromSec=lo, toSec=hi)) for c in clips]
    with ctx.group(f"{(what if kind == 'interp' else 'ease ' + what).replace('_', ' ').title()} keyframes"):
        rows = _run(ctx, steps)
    good, bad = _split(rows, clips)
    if not good:
        raise SkillError(bad[0])
    scope = f" ({side} side)" if side != "both" and kind == "interp" else ""
    if kind == "curve":
        added, segs, why = _curve_report(good)
        if segs == 0 and added == 0:
            if why:
                raise SkillError(f"there was nothing to ease: {why[0]}")
            raise SkillError("there were no moves between keyframes in that range" if part in ("before", "after") else "there is no move between two keyframes to ease")
        _require_verified(good, "ease")
        _report_order([r for _, r in good])
        return (f"Eased {_plural(segs, 'move')} ({CURVES[what]}) on {_plural(len(good), 'clip')}: sampled {_plural(added, 'extra key')}, "
                f"first and last keys unchanged, every key linear.{_skipped(bad)}{_proof_note(good)}")
    total = sum(r.get("applied", 0) for _, r in good)
    if total == 0:
        raise SkillError("there were no keyframes in that range" if part in ("before", "after") else "nothing is animated on that clip")
    state = _require_verified(good, "keyframe change")
    label = {"linear": "set to linear", "hold": "set to hold", "bezier": "set to bezier (Premiere's default handles)", "time": "set to time"}[what]
    note = "" if state else " Premiere cannot confirm the interpolation type, so check the keys in Effect Controls."
    return f"{_plural(total, 'keyframe')} {label}{scope} on {_plural(len(good), 'clip')}.{note}" + _skipped(bad) + _proof_note(good)


@tool("keyframes_ease", "Ease, smooth, linearize or hold the keyframes of a property or of everything animated on the "
      "selected clips. Ease and smooth sample a true cubic/sine curve into linear keys (frame-snapped, max 16 keys per move, "
      "end keys untouched); linear, hold and bezier set the key interpolation (bezier = Premiere default handles). "
      "side in = slow start, out = slow end.",
      {"prop": "optional: position|scale|rotation|opacity|volume|anchor point; omit for every animated property",
       "style": "ease|smooth|linear|hold|bezier", "side": "both|in|out (ease only)", "part": "all|before|after (the playhead)"},
      keywords=["ease", "easy ease", "ease in", "ease out", "smooth keyframes", "bezier", "linear keyframes", "hold keyframes", "interpolation"])
def keyframes_ease_tool(ctx, prop=None, style="ease", side="both", part="all"):
    return set_interpolation(ctx, prop, style, side, part)


_EASY = r"(?:the |these |all )?"


@command("keyframes_ease",
         rf"ease (?P<side>in and out|in out|in|out)(?: {_EASY}(?:(?P<prop>{PROP})(?: {KF})?|{KF}))?",
         rf"(?:easy ease|ease)(?: (?:the |these |all )?(?:(?P<prop>{PROP}) )?{KF})",
         rf"easy ease(?: (?:the )?(?P<prop>{PROP}))?",
         rf"ease (?:the |these )(?P<prop>{PROP})(?: {KF})?",
         examples=["ease in", "ease out", "ease in the scale", "ease out the scale keyframes", "easy ease", "ease these keyframes",
                   "easy ease the position", "ease in and out"])
def keyframes_ease_cmd(ctx, side="both", prop=None):
    return set_interpolation(ctx, prop, "ease", side)


@command("keyframes_smooth",
         rf"(?:smooth|smoothen|soften|smooth out)(?: (?:the |these |all )?(?:(?P<prop>{PROP}) )?{KF})",
         rf"(?:smooth|smooth out|smoothen) (?:the |these )?(?P<prop>{PROP})(?: animation| movement| motion)?",
         examples=["smooth these keyframes", "smooth out the scale keyframes", "smooth the position animation"])
def keyframes_smooth_cmd(ctx, prop=None):
    return set_interpolation(ctx, prop, "smooth")


@command("keyframes_interpolation",
         rf"make (?:the |these |all )?(?:(?P<prop>{PROP}) )?{KF} (?P<mode>linear|hold|smooth|smoother|bezier|eased)",
         rf"(?:set|change) (?:the |these |all )?(?:(?P<prop>{PROP}) )?{KF} to (?P<mode>linear|hold|smooth|bezier|eased)",
         rf"(?P<mode>linear|hold|bezier) (?:the |these |all )?(?:(?P<prop>{PROP}) )?{KF}",
         examples=["make the keyframes linear", "make these scale keyframes hold", "hold keyframes", "linear keyframes",
                   "set the keyframes to hold", "hold the scale keyframes"])
def keyframes_interpolation_cmd(ctx, mode, prop=None):
    style = {"smooth": "smooth", "smoother": "smooth", "eased": "ease", "bezier": "bezier"}.get(mode, mode)
    return set_interpolation(ctx, prop, style)


# ================================================================ clear

def clear_keyframes(ctx, prop: str | None = None, part: str = "all") -> str:
    p = resolve_prop(prop)
    jsx_prop = p[0] if p else "all"
    kinds = (p[1],) if p else ("video", "audio")
    clips = _clips(ctx, kinds)
    label = p[2] if p else "all"
    shots = {(c["name"], c["start"], c["end"]) for c in clips}      # a linked video+audio pair counts once
    if len(shots) > 1 and not ctx.approved:
        raise NeedsApproval(f"Remove {label} keyframes from {len(shots)} clips?", [n for n, _, _ in sorted(shots, key=lambda x: x[1])[:8]])
    ph = ctx.timeline()["playhead"]
    lo, hi = {"before": (-1, ph), "after": (ph, -1)}.get(part or "all", (-1, -1))
    with ctx.group(f"Remove {label} keyframes"):
        rows = _run(ctx, [("nimbusKeyframesClear", _args(c, prop=jsx_prop, fromSec=lo, toSec=hi, atSec=ph)) for c in clips])
    good, bad = _split(rows, clips)
    if not good:
        raise SkillError(bad[0])
    _require_verified(good, "keyframe removal")
    removed = sum(r.get("removed", 0) for _, r in good)
    if removed == 0:
        return "There were no keyframes to remove." + _skipped(bad)
    per = {}
    for _, r in good:
        for q in r.get("properties", []):
            if q.get("removed"):
                per[q["property"].lower()] = per.get(q["property"].lower(), 0) + q["removed"]
    detail = ", ".join(f"{k} {v}" for k, v in per.items())
    keeps = "" if part in ("before", "after") else " Values stay where they were at the playhead."
    return f"Removed {_plural(removed, 'keyframe')} ({detail}) from {_plural(len(good), 'clip')}.{keeps}" + _skipped(bad)


@tool("keyframes_clear", "Remove keyframes from one property or from everything animated on the selected clips (all, or only "
      "before/after the playhead). The value stays at the key nearest the playhead.",
      {"prop": "optional: position|scale|rotation|opacity|volume|anchor point|speed; omit for all animated properties",
       "part": "all|before|after (the playhead)"},
      keywords=["remove keyframes", "delete keyframes", "clear keyframes", "reset animation"])
def keyframes_clear_tool(ctx, prop=None, part="all"):
    return clear_keyframes(ctx, prop, part)


@command("keyframes_clear",
         rf"(?:remove|delete|clear|strip|get rid of) (?:all )?(?:the |these |my )?(?:(?P<prop>{PROP}) )?{KF}s?(?: (?:from|on) (?:this|the selected|the) clip)?",
         rf"(?:remove|delete|clear) (?:the )?(?P<prop>{PROP}) animation",
         rf"(?:remove|delete|clear) (?:all )?(?:the |these )?(?:(?P<prop>{PROP}) )?{KF} (?P<part>before|after) (?:the )?playhead",
         examples=["remove all keyframes", "clear the scale keyframes", "delete opacity keyframes from this clip",
                   "remove the position animation", "remove keyframes after the playhead"])
def keyframes_clear_cmd(ctx, prop=None, part="all"):
    return clear_keyframes(ctx, prop, part)


# ================================================================ inspect

def inspect(ctx, prop: str | None = None) -> str:
    p = resolve_prop(prop)
    kinds = (p[1],) if p else ("video", "audio")
    clips = _clips(ctx, kinds)
    rows = ctx.batch([("nimbusKeyframesInspect", _args(c, prop=p[0] if p else "all")) for c in clips], stop_on_error=False)
    out = []
    for c, r in zip(clips, rows):
        if _failed(r):
            out.append(f"{c['name']}: {r.get('error')}")
        elif p:
            ks = r.get("keys", [])
            out.append(f"{c['name']}: {r['property']} has {_plural(len(ks), 'keyframe')}"
                       + (f" ({', '.join(fmt_time(k['time'] - r['start']) for k in ks[:6])})" if ks else f", value {r.get('value')}"))
        else:
            an = r.get("animated", [])
            out.append(f"{c['name']}: " + (", ".join(f"{a['property']} {a['keyCount']}" for a in an) if an else "nothing animated"))
    return "\n".join(out)


@tool("keyframes_inspect", "List what is animated on the selected clip (or the keyframes of one property).",
      {"prop": "optional property name"}, keywords=["what is animated", "list keyframes", "show keyframes"])
def keyframes_inspect_tool(ctx, prop=None):
    return inspect(ctx, prop)


@command("keyframes_inspect",
         rf"(?:what|which) (?:{KF}|properties|things) (?:are|is|does|do) (?:on |animated on )?(?:this|the selected|the) clip(?: have| has)?",
         rf"(?:list|show) (?:the |all )?(?:(?P<prop>{PROP}) )?{KF}",
         r"what(?:'s| is) animated(?: on (?:this|the selected) clip)?",
         examples=["what keyframes are on this clip", "list the keyframes", "show scale keyframes", "what's animated"])
def keyframes_inspect_cmd(ctx, prop=None):
    return inspect(ctx, prop)


# ================================================================ speed ramps

def speed_ramp(ctx, style: str = "dip", slow=None, fast=None) -> str:
    style = (style or "dip").lower().replace(" ", "_")
    c = _clips(ctx, ("video",))
    if len(c) != 1:
        raise SkillError("select one clip for a speed ramp")
    c = c[0]
    dur, fps = c["end"] - c["start"], ctx.fps
    if dur < 1.0:
        raise SkillError("that clip is shorter than a second: too short for a speed ramp")
    slow = min(max(num(slow, 25.0), 5.0), 95.0)
    fast = min(max(num(fast, 300.0), 110.0), 1000.0)
    rel = ramp_points(style, dur, slow, fast)
    pts = [{"time": _snap(min(c["start"] + t, last_frame(c, fps)), fps), "speed": s} for t, s in rel]
    pts = [p for i, p in enumerate(pts) if i == 0 or p["time"] > pts[i - 1]["time"] + 1e-6]
    used, span = ramp_source_used(rel), (c.get("outPoint", dur) - c.get("inPoint", 0.0)) or dur
    warn = (f" Heads up: this ramp plays {used:.1f} s of footage and the clip only uses {span:.1f} s, so it will run past "
            "the trimmed end (fine if the file has more handle)." if used > span * 1.02 else "")
    with ctx.group("Speed ramp"):
        r = _run(ctx, [("nimbusKeyframesRemap", _args(c, pointsJson=json.dumps(pts), interp="bezier", timeBase="media"))])[0]
        if _failed(r):
            raise SkillError(r.get("error"))
        if r.get("available") is False:
            return _ramp_by_cutting(ctx, c, rel, style, fps) + warn
    if r.get("verified") is False:
        raise SkillError("Premiere did not take the speed keyframes as asked; say 'undo everything you just did' to put it back")
    _report_order([r])
    grew = r.get("lengthAfter", dur) - r.get("lengthBefore", dur)
    length = f" The clip is now {fmt_time(r['lengthAfter'])} (was {fmt_time(r['lengthBefore'])})." if abs(grew) > 1.0 / fps else ""
    return (f"Speed ramp on {c['name']}: {RAMP_STYLES[style]} ({_plural(len(r.get('keys', [])), 'speed keyframe')}, "
            f"slow {slow:g}%{', fast ' + format(fast, 'g') + '%' if style in ('ramp_up', 'pulse') else ''}).{length}{warn}"
            + _proof_note([(c, r)]))


def _ramp_by_cutting(ctx, c: dict, rel: list[tuple[float, float]], style: str, fps: float) -> str:
    """Fallback: cut the clip where the speed changes and give each piece its own constant speed (video only)."""
    segs = ramp_segments(rel, fps)
    if len(segs) < 2:
        raise SkillError("this ramp is too short to build from cuts")
    if not ctx.approved:
        raise NeedsApproval(
            f"This Premiere version can't script Time Remapping. I can cut '{c['name']}' into {len(segs)} pieces and set a different "
            "speed on each (the speed will step instead of glide, and video only: its audio stays at normal speed). Go ahead?",
            [f"{fmt_time(a)} to {fmt_time(b)}: {s:g}%" for a, b, s in segs])
    ti, start = c["track"], c["start"]
    cuts = [start + a for a, _, _ in segs[1:]]
    ctx.batch([("razorClip", {"trackType": "video", "trackIndex": ti, "time": t}) for t in cuts])
    ctx.steps += len(cuts)
    ctx.stale()
    pieces = sorted((x for x in ctx.timeline(fresh=True)["tracks"]["video"][ti]["clips"]
                     if x["start"] >= start - 0.01 and x["end"] <= c["end"] + 0.01), key=lambda x: x["start"])
    if len(pieces) != len(segs):
        raise SkillError(f"expected {len(segs)} pieces after cutting but found {len(pieces)}; say 'undo everything you just did' and try again")
    todo = [(p, s) for p, (_, _, s) in zip(pieces, segs) if abs(s - 100) >= 0.5]
    # last piece first, so earlier pieces keep their positions while later ones ripple
    ctx.batch([("setClipSpeed", {"trackType": "video", "trackIndex": ti, "clipIndex": p["index"], "speed": s / 100.0, "ripple": True})
               for p, s in reversed(todo)])
    ctx.steps += len(todo)
    ctx.stale()
    after = sorted((x for x in ctx.timeline(fresh=True)["tracks"]["video"][ti]["clips"] if x["start"] >= start - 0.01), key=lambda x: x["start"])
    bad = [f"piece {i + 1}" for i, (_, _, s) in enumerate(segs) if i >= len(after) or abs(float(after[i].get("speed", 1.0)) * 100 - s) > 1.0]
    if bad:
        raise SkillError(f"Premiere did not set the speed on {', '.join(bad[:3])}; say 'undo everything you just did' to put it back")
    new_len = sum(x["end"] - x["start"] for x in after[:len(segs)])
    return (f"Speed ramp ({RAMP_STYLES[style]}) built from {len(segs)} cut pieces on {c['name']}; the clip is now "
            f"{fmt_time(new_len)} (was {fmt_time(c['end'] - c['start'])}). Video only: its audio is untouched.")


@tool("keyframes_speed_ramp", "Speed-ramp the selected clip with Time Remapping keyframes (smooth). Styles: dip (100% to slow "
      "and back), ramp_down, ramp_up, pulse (fast-slow-fast), slow_start, slow_end. Falls back to cut pieces (asks first).",
      {"style": "dip|ramp_down|ramp_up|pulse|slow_start|slow_end", "slow": "slow speed %, default 25", "fast": "fast speed %, default 300"},
      keywords=["speed ramp", "slow motion", "slow mo", "time remap", "time remapping", "ramp"])
def keyframes_speed_ramp_tool(ctx, style="dip", slow=None, fast=None):
    return speed_ramp(ctx, style, slow, fast)


_RAMP_WORDS = {"up": "ramp_up", "out": "ramp_up", "down": "ramp_down", "in": "ramp_down", "pulse": "pulse", "punch": "pulse"}
_WHERE = {"start": "slow_start", "beginning": "slow_start", "middle": "dip", "end": "slow_end"}


@command("keyframes_speed_ramp",
         r"(?:add |do |make |create )?(?:a )?speed ramp(?: (?P<style>up|down|in|out|pulse|punch))?",
         r"ramp (?:the )?speed(?: (?P<style>up|down|in|out))?",
         r"speed ramp (?:down )?to (?P<slow>\d+) ?(?:%|percent)",
         r"slow(?:-| )?mo(?:tion)? (?:at|in|towards|toward) the (?P<where>start|beginning|middle|end)",
         examples=["speed ramp", "add a speed ramp", "speed ramp up", "speed ramp to 20 percent", "slow motion at the end",
                   "ramp the speed down"],
         priority=1)
def keyframes_speed_ramp_cmd(ctx, style=None, slow=None, where=None):
    if where:
        return speed_ramp(ctx, _WHERE[where], slow)
    return speed_ramp(ctx, _RAMP_WORDS.get(style or "", "dip"), slow)


def clear_speed_ramp(ctx) -> str:
    c = _clips(ctx, ("video",))
    with ctx.group("Remove speed ramp"):
        rows = _run(ctx, [("nimbusKeyframesClear", _args(x, prop="speed", fromSec=-1, toSec=-1, atSec=-1)) for x in c])
    good, bad = _split(rows, c)
    if not good:
        raise SkillError(bad[0])
    _require_verified(good, "speed reset")
    n = sum(r.get("removed", 0) for _, r in good)
    return (f"Removed the speed ramp ({_plural(n, 'keyframe')}); speed is back to 100%." if n else "There was no speed ramp to remove.") + _skipped(bad)


@tool("keyframes_speed_ramp_clear", "Remove Time Remapping speed keyframes from the selected clips (back to 100%).", {},
      keywords=["remove speed ramp", "reset time remap"])
def keyframes_speed_ramp_clear_tool(ctx):
    return clear_speed_ramp(ctx)


@command("keyframes_speed_ramp_clear",
         r"(?:remove|clear|reset|delete) (?:the )?(?:speed ramp|time remap(?:ping)?|speed key ?frames)",
         examples=["remove the speed ramp", "reset time remapping", "clear speed keyframes"])
def keyframes_speed_ramp_clear_cmd(ctx):
    return clear_speed_ramp(ctx)


# ================================================================ motion blur

def motion_blur(ctx, angle=180.0) -> str:
    a = num(angle, 180.0)
    if not 0 <= a <= 360:
        raise SkillError("shutter angle must be between 0 and 360 degrees")
    clips = _clips(ctx, ("video",))
    with ctx.group("Motion blur"):
        rows = _run(ctx, [("nimbusKeyframesShutter", {"trackIndex": c["track"], "clipIndex": c["index"], "angle": a}) for c in clips])
    good, bad = _split(rows, clips)
    if not good:
        raise SkillError(bad[0])
    _require_verified(good, "shutter angle")
    made = sum(1 for _, r in good if r.get("createdTransform"))
    still = [c["name"] for c, r in good if a > 0 and not r.get("animatedOnTransform")]
    what = "Motion blur off (shutter angle 0)" if a == 0 else f"Shutter angle set to {a:g} degrees"
    out = f"{what} on {_plural(len(good), 'clip')}" + (f"; added the Transform effect to {_plural(made, 'clip')}" if made else "") + "."
    if still:
        out += (" It only blurs movement animated on the Transform effect; Motion-effect keyframes are not blurred "
                "(animate with effect=transform to get blur).")
    return out + _skipped(bad)


@tool("keyframes_motion_blur", "Turn motion blur on/off for the selected clips by setting the Transform effect's Shutter Angle "
      "(adds Transform if missing). Blur only applies to movement keyframed on Transform.",
      {"angle": "shutter angle 0-360 (180 = natural, 0 = off), default 180"},
      keywords=["motion blur", "shutter angle", "blur movement"])
def keyframes_motion_blur_tool(ctx, angle=180.0):
    return motion_blur(ctx, angle)


@command("keyframes_motion_blur",
         r"(?:add|turn on|enable|apply|switch on) motion blur(?: (?:at|of|with) (?P<angle>\d+)(?: degrees?)?)?",
         r"motion blur on",
         r"set (?:the )?shutter angle (?:to )?(?P<angle>\d+)(?: degrees?)?",
         examples=["add motion blur", "turn on motion blur", "set the shutter angle to 270", "add motion blur at 90 degrees"])
def keyframes_motion_blur_cmd(ctx, angle=None):
    return motion_blur(ctx, angle or 180.0)


@command("keyframes_motion_blur_off",
         r"(?:remove|turn off|disable|switch off|kill) motion blur",
         r"motion blur off",
         examples=["remove motion blur", "turn off motion blur", "motion blur off"])
def keyframes_motion_blur_off_cmd(ctx):
    return motion_blur(ctx, 0.0)
