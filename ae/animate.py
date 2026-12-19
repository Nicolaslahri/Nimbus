"""Easing and A-to-B animation: "easy ease", "snappy", "scale 0 to 100 in half a second", "fade in over 10 frames",
"slide in from the left", "pop in", "rotate 360 in 2 seconds", "reverse these keyframes".

Python does the language and the curve math (ae/easing.py), the host (host/nimbus/animate.jsx) does the writing in ONE
undo group: BEZIER first, then ease arrays of the length the property wants, setValueAtTime for A and B (never setValue
on a keyed property), then reads everything back and reports `verified`.
"""
from __future__ import annotations

import json
import re

from . import easing
from .core import SkillError, command, fmt_secs, parse_time, tool

try:
    from . import resolve as _resolve
except Exception:  # noqa: BLE001  A03 not there yet: selection-only fallbacks below
    _resolve = None

TG = "ADBE Transform Group"
_PATHS = {
    "position": ([TG, "ADBE Position"], 2), "scale": ([TG, "ADBE Scale"], 2), "rotation": ([TG, "ADBE Rotate Z"], 1),
    "opacity": ([TG, "ADBE Opacity"], 1), "anchor point": ([TG, "ADBE Anchor Point"], 2),
}


# ================================================================ resolving layers and properties

def _layers(ctx, phrase) -> list[dict]:
    p = (phrase or "").strip().lower()
    if _resolve is not None:
        return _resolve.layers(ctx, None if p in ("", "this", "these", "it", "them", "selected", "selection") else phrase)
    rows = [r for r in ctx.snapshot().get("layers", []) if r.get("selected")]
    if not rows:
        raise SkillError("select a layer first")
    return rows


def _prop(phrase, row: dict | None = None) -> dict:
    p = " ".join(str(phrase or "").lower().split())
    if p in _PATHS:
        path, dims = _PATHS[p]
        return {"path": list(path), "dims": dims, "key": p}
    if _resolve is not None:
        return _resolve.prop(phrase, three_d=bool((row or {}).get("threeD")))
    raise SkillError(f"don't know a property called '{phrase}'. try position, scale, rotation, opacity, anchor point")


def _targets(ctx, layer, prop) -> list[dict]:
    """[{"layer": idx, "path": [...]|None}]. None for both = whatever keys are selected in the comp."""
    if layer is None and prop is None:
        return []
    out = []
    for row in _layers(ctx, layer):
        out.append({"layer": row["index"], "path": _prop(prop, row)["path"] if prop else None})
    return out


# ================================================================ language

_WORD_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
             "ten": 10, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "half": 0.5, "half a": 0.5, "half an": 0.5, "a half": 0.5, "quarter of an": 0.25,
             "quarter": 0.25, "quarter of a": 0.25, "a quarter": 0.25, "quarter of": 0.25}
_UNIT = r"(?:ms|milliseconds?|secs?|seconds?|s|frames?|f)"
_DUR_N = r"(?:\d+(?:\.\d+)?|half an?|half|a half|quarter of an?|quarter|a quarter|an?|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen|twenty|thirty)"
_DUR = re.compile(rf"(?P<n>{_DUR_N})\s*(?P<u>{_UNIT})\b")
_DUR_IN = re.compile(rf"\b(?:in|over|for|within|during|across|takes?|lasting|taking)\s+(?P<n>{_DUR_N})\s*(?P<u>{_UNIT})\b")


def _to_seconds(n: str, u: str, fps: float) -> float:
    v = float(n) if re.fullmatch(r"\d+(?:\.\d+)?", n) else float(_WORD_NUM.get(n, 1))
    if u.startswith("ms") or u.startswith("milli"):
        return v / 1000.0
    if u.startswith("f"):
        return v / fps
    return v


def parse_duration(text: str, fps: float = 25.0, anywhere: bool = True) -> float | None:
    """'half a second', 'over 10 frames', '2 seconds', '250ms' -> seconds."""
    t = (text or "").lower()
    m = _DUR_IN.search(t) or (_DUR.search(t) if anywhere else None)
    return _to_seconds(m.group("n"), m.group("u"), fps) if m else None


_PRESET_WORDS = [
    (r"\bsnappy\b|\bsnap\b|\bpunchy\b", "snappy"), (r"\bsmooth(?:ly)?\b", "smooth"), (r"\bexpo(?:nential)?\b", "expo out"),
    (r"\boversho+t(?:ting)?\b|\bease out back\b", "back"), (r"\bbounc(?:e|y|ing)\b", "bounce"), (r"\belastic\b|\bspring(?:y)?\b", "elastic"),
    (r"\blinear(?:ly)?\b|\bno ease\b|\bwithout ease\b|\bconstant speed\b", "linear"), (r"\bhold\b", "hold"),
    (r"\bease[- ]in[- ](?:and[- ])?out\b|\beasy ease\b", "easy ease"), (r"\bease[- ]in\b", "ease in"), (r"\bease[- ]out\b", "ease out"),
    (r"\beas(?:e|ed|y|ing)\b", "easy ease"),
]


def find_preset(text: str) -> str | None:
    t = (text or "").lower()
    for rx, name in _PRESET_WORDS:
        if re.search(rx, t):
            return name
    return None


_DIRS = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}      # y grows down in AE


def _fnum(s: str) -> float:
    return float(s)


_VAL = r"-?\d+(?:\.\d+)?"


def parse_animation(text: str, fps: float = 25.0) -> dict:
    """The words of an animation request -> ae_animate arguments. Raises SkillError when it cannot tell what to animate."""
    t = " ".join(text.lower().replace("°", " degrees").replace("%", " percent").split())
    out: dict = {"preset": find_preset(t)}
    # stagger first so its duration is not read as the animation's
    st = re.search(rf"\bstagger(?:ed)?(?: (?:them |it )?(?:by|with|of))?\s+(?P<n>{_DUR_N})\s*(?P<u>{_UNIT})\b", t) or \
        re.search(rf"\bwith an? (?P<n>{_DUR_N})\s*(?P<u>{_UNIT}) (?:stagger|delay|offset)\b", t) or \
        re.search(rf"\boffset(?: each| them)? by\s+(?P<n>{_DUR_N})\s*(?P<u>{_UNIT})\b", t)
    if st:
        out["stagger"] = _to_seconds(st.group("n"), st.group("u"), fps)
        t = (t[:st.start()] + " " + t[st.end():]).strip()
    dur = parse_duration(t, fps)
    if dur is not None:
        out["duration"] = dur
    # where in time
    if re.search(r"\bat the (?:end|out ?point)\b|\bto the end\b|\bby the end\b|\bbefore (?:it|the layer) ends?\b", t):
        out["at"], out["align"] = "out", "end"
    elif re.search(r"\bat the (?:start|beginning)\b|\bat the in ?point\b", t):
        out["at"] = "in"
    elif re.search(r"\bfrom here\b|\bfrom now\b|\bhere\b|\bat the playhead\b|\bfrom the playhead\b|\bat playhead\b|\bfrom the cursor\b", t):
        out["at"] = "playhead"
    m = re.search(r"\b(?:starting |start |beginning )?at (\d+(?:\.\d+)?(?::\d{2})*)(?: ?(?:s|secs?|seconds?))?\b", t)
    if m and "at" not in out:
        v = parse_time(m.group(1), fps)
        if v is not None:
            out["at"] = v

    m = re.match(r"fade (?:it |this |these |them )?(in|out)\b", t)
    if m:
        out.setdefault("duration", 0.5)
        if m.group(1) == "in":
            out.update(property="opacity", from_value=0, to_value={"orig": 100})
            out.setdefault("at", "in")
        else:
            out.update(property="opacity", to_value=0)
            if "at" not in out:
                out["at"], out["align"] = "out", "end"
        return out

    m = re.match(r"slide (?:it |this |these |them )?(in|out)\b", t)
    if m:
        d = re.search(r"\b(left|right|top|bottom|above|below)\b", t)
        side = {"above": "top", "below": "bottom"}.get(d.group(1), d.group(1)) if d else "left"
        out.setdefault("duration", 0.5)
        out["property"] = "position"
        if m.group(1) == "in":
            out["from_value"] = {"offscreen": side}
            out.setdefault("at", "in")
        else:
            out["to_value"] = {"offscreen": side}
            if "at" not in out:
                out["at"], out["align"] = "out", "end"
        return out

    m = re.match(r"(pop|bounce|spring|elastic|overshoot)(?: it| this| these| them)?(?: (in|out))?\b", t)
    if m:
        kind, way = m.group(1), m.group(2) or "in"
        out["property"] = "scale"
        if way == "out":
            out["to_value"] = 0
            out.setdefault("preset", "ease in")
            if "at" not in out:
                out["at"], out["align"] = "out", "end"
            out.setdefault("duration", 0.3)
        else:
            out["from_value"], out["to_value"] = 0, {"orig": 100}
            out.setdefault("at", "in")
            out["preset"] = out["preset"] if out["preset"] not in (None, "easy ease") else \
                {"pop": "back", "overshoot": "back", "bounce": "bounce", "spring": "elastic", "elastic": "elastic"}[kind]
            out.setdefault("duration", 0.4 if kind in ("pop", "overshoot") else 0.8)
        return out

    m = re.match(r"(?:scale|grow|shrink)\b(?P<rest>.*)", t)
    if m:
        rest = m.group("rest")
        a = re.search(rf"(?:from )?(?P<a>{_VAL})\s*(?:percent)?\s*(?:to|->|until)\s*(?P<b>{_VAL})", rest)
        out["property"] = "scale"
        if a:
            out["from_value"], out["to_value"] = _fnum(a.group("a")), _fnum(a.group("b"))
        else:
            b = re.search(rf"\bto\s+(?P<b>{_VAL}|double|twice|half)\b", rest)
            by = re.search(rf"\b(?P<d>up|down)?\s*by\s+(?P<n>{_VAL})\s*percent", rest)
            if b:
                w = b.group("b")
                out["to_value"] = {"mul": 2.0} if w in ("double", "twice") else {"mul": 0.5} if w == "half" else _fnum(w)
            elif by:
                f = _fnum(by.group("n")) / 100.0
                out["to_value"] = {"mul": max(0.0, 1.0 - f) if by.group("d") == "down" else 1.0 + f}
            else:
                raise SkillError("scale from what to what? e.g. scale 0 to 100 in half a second")
        return out

    m = re.match(r"(?:rotate|spin|turn)\b(?P<rest>.*)", t)
    if m:
        rest = m.group("rest")
        n = re.search(rf"(?P<n>{_VAL})(?!\s*(?:{_UNIT})\b)", re.sub(_DUR_IN, " ", rest))
        turns = re.search(r"\b(?:a |one )?(full|whole|half|quarter) (?:turn|rotation|spin|circle)\b", rest)
        if turns:
            deg = {"full": 360.0, "whole": 360.0, "half": 180.0, "quarter": 90.0}[turns.group(1)]
        elif n:
            deg = _fnum(n.group("n"))
            if re.search(r"\bturns?\b|\brotations?\b|\brevolutions?\b", rest):
                deg *= 360.0
        else:
            raise SkillError("rotate by how much? e.g. rotate 360 in 2 seconds")
        if re.search(r"counter ?clockwise|anti ?clockwise|\bccw\b|\bbackwards?\b", rest):
            deg = -abs(deg)
        out["property"] = "rotation"
        out["to_value"] = {"by": deg}
        return out

    m = re.match(r"(?:move|shift|push|nudge|drift)\b(?P<rest>.*)", t)
    if m:
        rest = re.sub(_DUR_IN, " ", m.group("rest"))
        n = re.search(rf"(?P<n>{_VAL})\s*(?:pixels?|px)?", rest)
        d = re.search(r"\b(up|down|left|right)\b", rest)
        if not n or not d:
            raise SkillError("move it how far and which way? e.g. move this 200 pixels up over 20 frames")
        dx, dy = _DIRS[d.group(1)]
        k = _fnum(n.group("n"))
        out["property"] = "position"
        out["to_value"] = {"by": [dx * k, dy * k]}
        return out

    raise SkillError("what should move? try: fade in, slide in from the left, pop in, scale 0 to 100 in half a second, "
                     "rotate 360 in 2 seconds, move this 200 pixels up over 20 frames")


# ================================================================ values and spec building

def _value(ctx, v, prop_name: str, rows: list[dict]):
    """A spoken or structured value -> a host value form (number, list, {by}, {mul}, {offscreen}, {orig})."""
    if v is None or isinstance(v, (int, float, list)) and not isinstance(v, bool):
        return v
    if isinstance(v, dict):
        return v
    s = str(v).strip().lower()
    m = re.fullmatch(r"(?:from |to )?(?:the )?(?:off ?screen )?(left|right|top|bottom)(?: edge| off ?screen)?", s)
    if m:
        return {"offscreen": m.group(1)}
    if re.fullmatch(_VAL, s):
        return float(s)
    if _resolve is None:
        raise SkillError(f"can't read the value '{v}'")
    p = _prop(prop_name, rows[0] if rows else None)
    r = _resolve.value(s, p, ctx.snapshot().get("comp"))
    mode, val = r.get("mode"), r.get("value")
    return {"by": val} if mode == "add" else {"mul": val} if mode == "mul" else val


def _dur_arg(v, fps: float) -> float:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    d = parse_duration(str(v), fps)
    if d is None:
        d = parse_time(str(v), fps)
    if d is None:
        raise SkillError(f"couldn't read the duration '{v}'")
    return d


def _side(spec_side: str | None, r: dict) -> dict:
    s = dict(r)
    if spec_side == "in":
        s["out"] = None
    elif spec_side == "out":
        s["in"] = None
    return s


def _say(data: dict, what: str) -> str:
    if not isinstance(data, dict):
        return what
    msg = what
    if data.get("verified") is False:
        msg += " (After Effects read back something different. check the keys)"
    w = data.get("warnings") or []
    if w:
        msg += " (" + w[0] + ")"
    f = data.get("failed") or []
    if f:
        msg += f". skipped {len(f)}: {f[0].get('error')}"
    return msg


# ================================================================ tools

@tool("ae_ease", "Ease keyframes like Easy Ease (F9) but with real bezier handles: easy ease, ease in, ease out, snappy, smooth, "
      "expo out, linear, hold, or any cubic-bezier. Works on the selected keys, or all keys of a named layer/property.",
      {"preset": "easy ease|ease in|ease out|snappy|smooth|expo out|linear|hold", "layer": "layer phrase (omit = selected keys)",
       "property": "position|scale|rotation|opacity|... (omit = every animated property)", "keys": "selected|all",
       "bezier": "[x1,y1,x2,y2] instead of a preset", "side": "both|in|out", "continuous": "bool: link in and out handles"},
      ["ease", "easy ease", "keyframe", "snappy", "smooth", "bezier", "handles", "F9", "ease in", "ease out", "linear", "hold"])
def ae_ease(ctx, preset="easy ease", layer=None, property=None, keys="selected", bezier=None, side="both", continuous=None):
    if isinstance(bezier, str):
        try:
            bezier = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", bezier)]
        except ValueError:
            bezier = None
    try:
        r = easing.resolve(preset, bezier=bezier if bezier and len(bezier) == 4 else None)
    except ValueError as e:
        raise SkillError(str(e)) from e
    if r["keys"]:
        raise SkillError(f"{r['name']} needs an extra key, so it can't ease keys that already exist. "
                         f"use ae_animate with preset {r['name']} to build it")
    r = _side(side if side in ("in", "out") else None, r)
    spec = {"targets": _targets(ctx, layer, property), "keys": keys if keys in ("selected", "all") else "selected",
            "interp": r["interp"], "in": r["in"], "out": r["out"]}
    if continuous is not None:
        spec["continuous"] = bool(continuous)
    with ctx.group("ease keys"):
        data = ctx.change("aeEaseKeys", {"specJson": json.dumps(spec)})
    n = data.get("changed", 0) if isinstance(data, dict) else 0
    return _say(data, f"{r['name']} on {n} key{'s' if n != 1 else ''}")


@tool("ae_animate", "Animate a property from A to B with real easing, in one undo step: fade in/out, slide in/out, scale 0 to 100, "
      "rotate 360, move 200 px up, pop in, overshoot, bounce, elastic. Several layers can be staggered. Times snap to frames.",
      {"property": "opacity|scale|position|rotation|anchor point|...", "layer": "layer phrase (omit = selected layers)",
       "from_value": "A: number, [x,y], '50%', 'left' (off screen), or {by|mul|orig|offscreen}; omit = current value",
       "to_value": "B: same forms; omit = current value", "duration": "seconds, or '10 frames' / 'half a second'",
       "at": "auto|in|out|playhead|seconds", "align": "start|end (end: B lands on `at`)",
       "preset": "easy ease|ease in|ease out|snappy|smooth|expo out|overshoot|bounce|elastic|linear|hold",
       "stagger": "seconds or '3 frames' between layers", "bezier": "[x1,y1,x2,y2]", "overshoot": "fraction past B, default 0.1"},
      ["animate", "keyframe", "fade", "slide", "scale", "rotate", "move", "pop", "overshoot", "bounce", "elastic", "stagger",
       "ease", "ease in", "ease out"])
def ae_animate(ctx, property, layer=None, from_value=None, to_value=None, duration=None, at="auto", align="start",
               preset=None, stagger=None, bezier=None, overshoot=None):
    fps = ctx.fps
    rows = _layers(ctx, layer)
    if from_value is None and to_value is None:
        raise SkillError("animate from what to what?")
    d = _dur_arg(duration if duration is not None else 0.5, fps)
    if d <= 0:
        raise SkillError("the duration must be more than zero")
    if isinstance(bezier, str):
        bezier = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", bezier)]
    try:
        r = easing.resolve(preset, bezier=bezier if bezier and len(bezier) == 4 else None,
                           amount=float(overshoot) if overshoot is not None else None)
    except ValueError as e:
        raise SkillError(str(e)) from e
    if isinstance(at, str) and at not in ("auto", "in", "out", "playhead"):
        t = parse_time(at, fps)
        at = t if t is not None else "auto"
    spec = {"targets": [{"layer": row["index"], "path": _prop(property, row)["path"]} for row in rows],
            "from": _value(ctx, from_value, property, rows), "to": _value(ctx, to_value, property, rows),
            "duration": d, "at": at, "align": "end" if align == "end" else "start", "interp": r["interp"],
            "keys": easing.two_key_sequence(r)}
    if stagger is not None:
        spec["stagger"] = _dur_arg(stagger, fps)
    with ctx.group("animate"):
        data = ctx.change("aeAnimate", {"specJson": json.dumps(spec)})
    n = data.get("animated", 0) if isinstance(data, dict) else 0
    return _say(data, f"{property} animated on {len(rows)} layer{'s' if len(rows) != 1 else ''} over {fmt_secs(d)}, {r['name']}"
                if n else f"animated {property}")


@tool("ae_keys", "Move or reshape the selected keyframes: shift in time, stretch to a length, reverse, or delete. "
      "Keeps values, interpolation and ease.",
      {"action": "shift|stretch|reverse|delete", "seconds": "shift by this many seconds (negative = earlier), or '10 frames'",
       "factor": "stretch by this factor (2 = twice as long)", "duration": "stretch the selected keys to span this long",
       "layer": "layer phrase (omit = selected keys)", "property": "property (omit = every animated property of the layer)"},
      ["keyframes", "shift keys", "move keys", "stretch keys", "reverse keys", "delete keys", "retime"])
def ae_keys(ctx, action, seconds=None, factor=None, duration=None, layer=None, property=None):
    spec: dict = {"targets": _targets(ctx, layer, property), "keys": "selected"}
    fn = {"shift": "aeKeysShift", "stretch": "aeKeysScale", "reverse": "aeKeysReverse", "delete": "aeKeysDelete"}.get(
        str(action).lower())
    if not fn:
        raise SkillError("action is one of shift, stretch, reverse, delete")
    if fn == "aeKeysShift":
        if seconds is None:
            raise SkillError("shift by how much?")
        fps = ctx.fps
        neg = isinstance(seconds, str) and seconds.strip().startswith("-")
        v = _dur_arg(str(seconds).lstrip("-") if isinstance(seconds, str) else seconds, fps)
        spec["seconds"] = -abs(v) if neg else v
    elif fn == "aeKeysScale":
        if factor is not None:
            spec["factor"] = float(factor)
        elif duration is not None:
            spec["duration"] = _dur_arg(duration, ctx.fps)
        else:
            raise SkillError("stretch by what factor, or to how long?")
    with ctx.group(f"{action} keys"):
        data = ctx.change(fn, {"specJson": json.dumps(spec)})
    n = (data.get("changed") if fn != "aeKeysDelete" else data.get("deleted")) if isinstance(data, dict) else 0
    verb = {"aeKeysShift": "shifted", "aeKeysScale": "stretched", "aeKeysReverse": "reversed", "aeKeysDelete": "deleted"}[fn]
    return _say(data, f"{verb} {n} key{'s' if n != 1 else ''}")


# ================================================================ instant commands

_STYLE = {"snappy": "snappy", "punchy": "snappy", "smooth": "smooth", "bouncy": "elastic", "linear": "linear", "hold": "hold"}
_DURWORD = rf"(?:in|over|for|within) (?:{_DUR_N}) ?{_UNIT}\b"


@command("ae_easy_ease", r"(?:easy ease|ease)(?: (?P<side>in|out|both))?(?: (?:these|the|my|selected|all))?(?: (?:keys|keyframes))?",
         r"(?:isko |ise |inhe |ye |yeh |isme )?(?:easy )?ease (?:kar do|karo|kardo|laga do|lagao|kar de|lagado)",
         examples=["easy ease", "ease in", "ease out", "easy ease these keys", "isko ease kar do"])
def easy_ease(ctx, side=None):
    return ae_ease(ctx, preset="ease in" if side == "in" else "ease out" if side == "out" else "easy ease")


@command("ae_ease_style",
         r"(?:make (?:it|this|that|them|these|the keys|these keys|the keyframes) )(?P<style>snappy|smooth|punchy|linear)",
         r"(?P<style>smooth|snappy|linear|hold) (?:these |the |my |selected )?(?:keys|keyframes)",
         examples=["make it snappy", "smooth these keys", "linear keys", "hold keys"])
def ease_style(ctx, style):
    return ae_ease(ctx, preset=_STYLE[style])


@command("ae_fade", rf"(?P<full>fade (?:it |this |these |them )?(?:in|out)\b.*)",
         examples=["fade in over 10 frames", "fade out at the end", "fade this out"])
def fade_cmd(ctx, full):
    return _animate_from_text(ctx, full)


@command("ae_slide", rf"(?P<full>slide (?:it |this |these |them )?(?:in|out)\b.*)",
         examples=["slide in from the left over 1 second", "slide out to the right"])
def slide_cmd(ctx, full):
    return _animate_from_text(ctx, full)


@command("ae_pop", r"(?P<full>(?:pop|bounce|spring|elastic) (?:it |this |these |them )?(?:in|out)\b.*)",
         r"(?P<full>(?:overshoot|bounce|elastic)(?: it| this| these| them)?(?: in)?)",
         examples=["pop in", "bounce in", "overshoot"])
def pop_cmd(ctx, full):
    return _animate_from_text(ctx, full)


@command("ae_scale_anim", rf"(?P<full>scale\b.*\d+ ?(?:%|percent)? to .*)", rf"(?P<full>scale\b.*{_DURWORD}.*)",
         examples=["scale 0 to 100 in half a second with ease"])
def scale_cmd(ctx, full):
    return _animate_from_text(ctx, full)


@command("ae_rotate_anim", rf"(?P<full>(?:rotate|spin)\b.*{_DURWORD}.*)", examples=["rotate 360 in 2 seconds"])
def rotate_cmd(ctx, full):
    return _animate_from_text(ctx, full)


@command("ae_move_anim", rf"(?P<full>move\b.*(?:up|down|left|right).*{_DURWORD}.*)",
         examples=["move this 200 pixels up over 20 frames"])
def move_cmd(ctx, full):
    return _animate_from_text(ctx, full)


def _animate_from_text(ctx, text: str) -> str:
    kw = parse_animation(text, ctx.fps)
    return ae_animate(ctx, **kw)


@command("ae_reverse_keys", r"(?:reverse|flip) (?:these |the |my |selected )?(?:keyframes|keys)(?: in time)?",
         examples=["reverse these keyframes"])
def reverse_cmd(ctx):
    return ae_keys(ctx, "reverse")


@command("ae_stretch_keys", r"(?:stretch|scale|squash|compress) (?:these |the |my |selected )?(?:keyframes|keys) (?:to|over|by) (?P<amount>.+)",
         examples=["stretch these keys to 2 seconds"])
def stretch_cmd(ctx, amount):
    m = re.fullmatch(r"(?:x|times )?(\d+(?:\.\d+)?)(?:x| times| percent)?(?: as long)?", amount.strip())
    if m and not re.search(_UNIT, amount):
        f = float(m.group(1))
        return ae_keys(ctx, "stretch", factor=f / 100.0 if "percent" in amount else f)
    if "twice" in amount or "double" in amount:
        return ae_keys(ctx, "stretch", factor=2.0)
    return ae_keys(ctx, "stretch", duration=amount)


@command("ae_shift_keys", r"(?:shift|nudge|move|offset) (?:these |the |my |selected )?(?:keyframes|keys) (?P<rest>.+)",
         examples=["shift these keys 10 frames later"])
def shift_cmd(ctx, rest):
    d = parse_duration(rest, ctx.fps)
    if d is None:
        raise SkillError("shift them by how much? e.g. shift these keys 10 frames later")
    earlier = re.search(r"\b(?:earlier|before|back|backwards?|left|sooner)\b", rest) is not None
    return ae_keys(ctx, "shift", seconds=-d if earlier else d)


@command("ae_delete_keys", r"(?:delete|remove) (?:these |the |my |selected )?(?:keyframes|keys)",
         examples=["delete these keyframes"])
def delete_cmd(ctx):
    return ae_keys(ctx, "delete")
