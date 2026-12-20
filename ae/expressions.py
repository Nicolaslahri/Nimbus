"""Expressions in After Effects: a tested library, applied with read-back (host/nimbus/expressions.jsx).

  "add wiggle" / "wiggle 2 times a second by 30 pixels" / "loop this" / "ping pong loop" / "add bounce" /
  "make it follow the layer above with a 3 frame delay" / "spin it" / "count up from 0 to 499" /
  "link this to a slider" / "remove the expression" / "turn off expressions" / "bake the expression" /
  "any expression errors" / "isme wiggle laga do"

Every apply goes through aeExpressionSet: canSetExpression is checked, the old text is remembered, the new text is set and
expressionEnabled + expressionError are READ BACK. A non-empty error (or enabled=false) means it failed: the previous
expression is restored and AE's own message, line included, comes back verbatim. Empty text clears.

The library renders text per property dimension (1D, 2D, 3D) and per expression engine. The legacy text is ES3 only
(`var`, no let/const/arrow, no template strings) and is also what is used when the engine is unknown, because it runs in
both engines. The JavaScript-engine text may use const/let. Presets that need keyframes or a newer AE say so before any
change is made.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Callable

from .core import NUM, SkillError, command, num, tool

# ================================================================ small renderers


def q(text) -> str:
    """A JavaScript string literal (ASCII only: non-ASCII becomes \\uXXXX, valid in both engines)."""
    return json.dumps(str(text))


def n(v) -> str:
    """A number as expression text."""
    v = float(v)
    if v == int(v) and abs(v) < 1e12:
        return str(int(v))
    return f"{v:.6f}".rstrip("0").rstrip(".")


def vec(v, dims: int) -> str:
    """A scalar spread over `dims` axes, or a list taken as given (length checked)."""
    if isinstance(v, (list, tuple)):
        if len(v) != dims:
            raise SkillError(f"this property has {dims} value{'s' if dims != 1 else ''}, got {len(v)}")
        return "[" + ", ".join(n(x) for x in v) + "]"
    if dims <= 1:
        return n(v)
    return "[" + ", ".join(n(v) for _ in range(dims)) + "]"


def slider_ref(name: str, controller: str | None = None) -> str:
    """Reference to a control's first parameter by INDEX ((1)), so it also works in a localised AE."""
    base = f"thisComp.layer({q(controller)})." if controller else ""
    return f"{base}effect({q(name)})(1)"


# ================================================================ property table (matchNames, never display names)

TRANSFORM = "ADBE Transform Group"
_RECT = ["ADBE Root Vectors Group", "ADBE Vector Group", "ADBE Vectors Group", "ADBE Vector Shape - Rect"]
PROPS: dict[str, dict] = {
    "position": {"path": [TRANSFORM, "ADBE Position"], "dims": 2, "accessor": "transform.position"},
    "x position": {"path": [TRANSFORM, "ADBE Position_0"], "dims": 1, "accessor": "transform.xPosition"},   # VERIFY ON LAPTOP: needs Separate Dimensions
    "y position": {"path": [TRANSFORM, "ADBE Position_1"], "dims": 1, "accessor": "transform.yPosition"},
    "scale": {"path": [TRANSFORM, "ADBE Scale"], "dims": 2, "accessor": "transform.scale"},
    "rotation": {"path": [TRANSFORM, "ADBE Rotate Z"], "dims": 1, "accessor": "transform.rotation"},
    "orientation": {"path": [TRANSFORM, "ADBE Orientation"], "dims": 3, "accessor": "transform.orientation"},
    "x rotation": {"path": [TRANSFORM, "ADBE Rotate X"], "dims": 1, "accessor": "transform.xRotation"},
    "y rotation": {"path": [TRANSFORM, "ADBE Rotate Y"], "dims": 1, "accessor": "transform.yRotation"},
    "opacity": {"path": [TRANSFORM, "ADBE Opacity"], "dims": 1, "accessor": "transform.opacity"},
    "anchor point": {"path": [TRANSFORM, "ADBE Anchor Point"], "dims": 2, "accessor": "transform.anchorPoint"},
    "source text": {"path": ["ADBE Text Properties", "ADBE Text Document"], "dims": 0, "accessor": "text.sourceText"},
    "time remap": {"path": ["ADBE Time Remapping"], "dims": 1, "accessor": "timeRemap"},
    "box size": {"path": _RECT + ["ADBE Vector Rect Size"], "dims": 2, "accessor": None},
    "box position": {"path": _RECT + ["ADBE Vector Rect Position"], "dims": 2, "accessor": None},
}
_ALIASES = {"pos": "position", "move": "position", "movement": "position", "x": "x position", "y": "y position", "zoom": "scale",
            "size": "scale", "rot": "rotation", "angle": "rotation", "turn": "rotation", "fade": "opacity", "alpha": "opacity",
            "transparency": "opacity", "anchor": "anchor point", "text": "source text", "counter": "source text",
            "time remapping": "time remap", "rectangle size": "box size", "rectangle position": "box position",
            "rotate": "rotation", "z rotation": "rotation"}
PROP_WORDS = r"(?:x position|y position|position|scale|rotation|orientation|opacity|anchor point|anchor|source text|text|zoom|fade|angle|pos)"


def resolve_prop(phrase) -> dict | None:
    """'position' | 'ADBE Transform Group > ADBE Position' | ['ADBE ...', ...] -> {path, dims, accessor, key}."""
    if phrase in (None, "", "auto"):
        return None
    if isinstance(phrase, (list, tuple)):
        return {"path": list(phrase), "dims": 0, "accessor": None, "key": " > ".join(map(str, phrase))}
    t = re.sub(r"^the ", "", re.sub(r"\s+", " ", str(phrase).strip().lower()))
    t = _ALIASES.get(t, t)
    if t in PROPS:
        return {**PROPS[t], "path": list(PROPS[t]["path"]), "key": t}
    if "ADBE " in str(phrase) or ">" in str(phrase):
        parts = [x.strip() for x in str(phrase).split(">") if x.strip()]
        return {"path": parts, "dims": 0, "accessor": None, "key": " > ".join(parts)}
    raise SkillError(f"I do not know the property {phrase!r}; say position, scale, rotation, opacity, anchor point, source text, "
                     "or give the matchName path ('ADBE Transform Group > ADBE Position')")


# ================================================================ the library

JS, LEGACY = "javascript", "legacy"


@dataclass
class Preset:
    name: str
    summary: str
    params: dict                      # name -> (default, meaning)
    render: Callable                  # (dims, js, p) -> str
    default_prop: str = "position"
    dims: tuple = (1, 2, 3)
    needs_keys: int = 0
    min_version: float = 0.0
    note: str = ""
    controls: Callable | None = None  # (p) -> [control spec] created before the expression is set
    aliases: tuple = ()


PRESETS: dict[str, Preset] = {}


def preset(name, summary, params, *, default_prop="position", dims=(1, 2, 3), needs_keys=0, min_version=0.0, note="",
           controls=None, aliases=()):
    def wrap(fn):
        p = Preset(name, summary, params, fn, default_prop, tuple(dims), needs_keys, min_version, note, controls, tuple(aliases))
        PRESETS[name] = p
        for a in aliases:
            PRESETS[a] = p
        return fn
    return wrap


def get_preset(name: str) -> Preset:
    key = re.sub(r"[\s\-]+", "_", str(name).strip().lower())
    if key not in PRESETS:
        raise SkillError(f"no expression preset {name!r}; presets: " + ", ".join(sorted({p.name for p in PRESETS.values()})))
    return PRESETS[key]


def _params(p: Preset, given: dict | None) -> dict:
    out = {k: v[0] for k, v in p.params.items()}
    for k, v in (given or {}).items():
        if k.startswith("_"):
            out[k] = v
            continue
        if k not in p.params:
            raise SkillError(f"{p.name} has no parameter {k!r}; it takes: " + ", ".join(p.params))
        out[k] = v
    return out


def check_dims(p: Preset, dims: int) -> None:
    if dims not in p.dims:
        have = "a text, shape or other non-numeric property" if not dims else f"a {dims}-value property"
        fits = "text" if p.dims == (0,) else ", ".join(map(str, p.dims)) + " value(s)"
        raise SkillError(f"{p.name} does not fit {have} (it fits {fits}); {p.note or 'pick another property'}")


def render(name: str, dims: int = 2, engine: str = LEGACY, **params) -> str:
    """The expression text for a preset. engine 'javascript' may use const/let; anything else gets ES3-only text."""
    pr = get_preset(name)
    if dims in (None, 0):
        dims = pr.dims[0] if pr.dims else 1
    check_dims(pr, dims)
    return pr.render(dims, engine == JS, _params(pr, params)).strip()


def required_controls(name: str, **params) -> list[dict]:
    pr = get_preset(name)
    return pr.controls(_params(pr, params)) if pr.controls else []


def catalog() -> list[dict]:
    seen, out = set(), []
    for p in PRESETS.values():
        if p.name in seen:
            continue
        seen.add(p.name)
        out.append({"name": p.name, "does": p.summary, "params": {k: {"default": v[0], "meaning": v[1]} for k, v in p.params.items()},
                    "default_property": p.default_prop, "fits_values": list(p.dims), "needs_keyframes": p.needs_keys,
                    "min_ae_version": p.min_version or None, "note": p.note, "aliases": list(p.aliases)})
    return out


def _axes(axis, dims: int) -> str:
    a = "".join(sorted({c for c in str(axis or "").lower() if c in "xyz"}))
    if a and dims < 2:
        raise SkillError("a one-axis wiggle needs a property with 2 or 3 values (position, scale, anchor)")
    if a and max("xyz".index(c) for c in a) >= dims:
        raise SkillError(f"axis {a!r} does not exist on a {dims}-value property")
    return a


def _pick(axes: str, dims: int, src: str) -> str:
    """[w[0], value[1]] style: axes listed come from src, the rest keep `value`."""
    return "[" + ", ".join((f"{src}[{i}]" if "xyz"[i] in axes else f"value[{i}]") for i in range(dims)) + "]"


# ---- wiggle ----------------------------------------------------------------------------------------------------------

def _slider_name(p, key, label):
    v = p.get(key)
    return v if isinstance(v, str) and v else label


def _wiggle_controls(p):
    out = []
    for key, label, default in (("freq_slider", "Wiggle Frequency", p["freq"]), ("amp_slider", "Wiggle Amount", p["amp"])):
        if p.get(key):
            out.append({"type": "slider", "name": _slider_name(p, key, label), "layer": p.get("controller"), "create": True,
                        "value": float(default)})
    return out


@preset("wiggle", "Random movement: wiggle(freq, amp). Optional one axis, seed, octaves, looping, slider-driven amount.",
        {"freq": (2, "wiggles per second"), "amp": (30, "amount in the property's units (pixels, percent, degrees)"),
         "axis": (None, "x, y, z or xy: wiggle only those axes"), "seed": (None, "different number = different wiggle"),
         "octaves": (1, "detail layers"), "mult": (0.5, "detail amount multiplier"),
         "loop_secs": (None, "make the wiggle repeat seamlessly every N seconds"),
         "freq_slider": (None, "name of a slider that drives the frequency (created if missing)"),
         "amp_slider": (None, "name of a slider that drives the amount (created if missing)"),
         "controller": (None, "layer that holds the sliders (null is created if missing); default the same layer")},
        controls=_wiggle_controls, aliases=("shake",))
def _wiggle(dims, js, p):
    axes = _axes(p["axis"], dims)
    f = slider_ref(_slider_name(p, "freq_slider", "Wiggle Frequency"), p["controller"]) if p["freq_slider"] else n(p["freq"])
    a = slider_ref(_slider_name(p, "amp_slider", "Wiggle Amount"), p["controller"]) if p["amp_slider"] else n(p["amp"])
    plain = (p["octaves"] == 1 and p["mult"] == 0.5 and p["seed"] is None and not p["loop_secs"])
    seed = n(float(p["seed"]) * 1000) if p["seed"] is not None else "0"
    if plain:
        w = f"wiggle({f}, {a})"
        return w if not axes else f"var w = {w};\n{_pick(axes, dims, 'w')}"
    o, m = n(p["octaves"]), n(p["mult"])
    decl = "const" if js else "var"
    lines = [f"{decl} freq = {f};", f"{decl} amp = {a};"]
    if p["loop_secs"]:
        lines += [f"{decl} loopTime = {n(p['loop_secs'])};", f"{decl} t = time % loopTime;", f"{decl} s = {seed};",
                  f"{decl} w1 = wiggle(freq, amp, {o}, {m}, t + s);", f"{decl} w2 = wiggle(freq, amp, {o}, {m}, t - loopTime + s);",
                  f"{decl} w = linear(t, 0, loopTime, w1, w2);"]
    else:
        lines += [f"{decl} w = wiggle(freq, amp, {o}, {m}, time + {seed});"]
    lines.append(_pick(axes, dims, "w") if axes else "w")
    return "\n".join(lines)


# ---- loops --------------------------------------------------------------------------------------------------------------

_LOOP_KINDS = {"cycle": "cycle", "pingpong": "pingpong", "ping pong": "pingpong", "ping-pong": "pingpong", "offset": "offset",
               "continue": "continue"}


@preset("loop", "Repeat the keyframes: loopOut/loopIn with cycle, pingpong, offset or continue. Needs 2 or more keyframes.",
        {"kind": ("cycle", "cycle | pingpong | offset | continue"), "direction": ("out", "out | in | both"),
         "keyframes": (0, "loop only the last/first N keyframes (0 = all)")},
        needs_keys=2, note="loop needs at least 2 keyframes on the property; add them first")
def _loop(dims, js, p):
    kind = _LOOP_KINDS.get(str(p["kind"]).lower().strip())
    if not kind:
        raise SkillError("loop kind is cycle, pingpong, offset or continue")
    k = f", {int(p['keyframes'])}" if p["keyframes"] and kind != "continue" else ""
    out, inn = f'loopOut("{kind}"{k})', f'loopIn("{kind}"{k})'
    d = str(p["direction"]).lower()
    if d in ("out", ""):
        body = out
    elif d == "in":
        body = inn
    elif d in ("both", "in and out"):
        body = f"time < key(1).time ? {inn} : {out}"
    else:
        raise SkillError("loop direction is out, in or both")
    return f"numKeys > 1 ? ({body}) : value"


# ---- inertia / bounce ----------------------------------------------------------------------------------------------------

@preset("bounce", "Overshoot and settle after each keyframe (the standard inertial bounce). Needs 2 or more keyframes.",
        {"amp": (0.05, "overshoot size (0.05 = 5% of the speed)"), "freq": (4.0, "bounces per second"),
         "decay": (8.0, "how fast it settles (higher = quicker)")},
        needs_keys=2, aliases=("inertia", "overshoot", "elastic"),
        note="bounce reads the velocity at each keyframe, so the property needs at least 2 keyframes")
def _bounce(dims, js, p):
    a, f, d = n(p["amp"]), n(p["freq"]), n(p["decay"])
    if js:
        return (f"const amp = {a};\nconst freq = {f};\nconst decay = {d};\nlet n = 0;\n"
                "if (numKeys > 0) {\n  n = nearestKey(time).index;\n  if (key(n).time > time) n--;\n}\n"
                "const t = n === 0 ? 0 : time - key(n).time;\n"
                "n > 0 ? value + velocityAtTime(key(n).time - thisComp.frameDuration / 10) * (amp * Math.sin(freq * t * 2 * Math.PI) / Math.exp(decay * t)) : value")
    return (f"var amp = {a};\nvar freq = {f};\nvar decay = {d};\nvar n = 0;\n"
            "if (numKeys > 0) {\n  n = nearestKey(time).index;\n  if (key(n).time > time) { n--; }\n}\n"
            "var t = (n == 0) ? 0 : time - key(n).time;\n"
            "if (n > 0) {\n  var v = velocityAtTime(key(n).time - thisComp.frameDuration / 10);\n"
            "  value + v * (amp * Math.sin(freq * t * 2 * Math.PI) / Math.exp(decay * t));\n} else {\n  value;\n}")


# ---- spin -----------------------------------------------------------------------------------------------------------------

@preset("spin", "Rotate continuously: value + time * speed.", {"speed": (90, "degrees per second (negative = other way)"),
                                                              "axis": ("y", "for a 3-value orientation: x, y or z")},
        default_prop="rotation", dims=(1, 3), note="spin goes on a rotation property (or orientation of a 3D layer)")
def _spin(dims, js, p):
    s = n(p["speed"])
    if dims == 1:
        return f"value + time * {s}"
    ax = str(p["axis"]).lower()
    if ax not in ("x", "y", "z"):
        raise SkillError("spin axis is x, y or z")
    parts = [f"time * {s}" if "xyz"[i] == ax else "0" for i in range(3)]
    return f"value + [{', '.join(parts)}]"


# ---- follow / delay ---------------------------------------------------------------------------------------------------------

@preset("follow", "Follow another layer's value a few frames late (cascade grows with the layer distance).",
        {"frames": (3, "delay in frames"), "leader": ("above", "above | below | a layer name"),
         "cascade": (True, "multiply the delay by how many layers apart they are"), "accessor": (None, "e.g. transform.position (derived from the property)")},
        note="follow needs a property with the same meaning on the leader (transform properties)")
def _follow(dims, js, p):
    acc = p["accessor"] or "transform.position"
    d = f"framesToTime({n(p['frames'])})"
    lead = str(p["leader"] or "above")
    if lead.lower() == "above":
        return f"index > 1 ? thisComp.layer(index - 1).{acc}.valueAtTime(time - {d}) : value"
    if lead.lower() == "below":
        return f"index < thisComp.numLayers ? thisComp.layer(index + 1).{acc}.valueAtTime(time - {d}) : value"
    mult = " * Math.max(1, Math.abs(index - L.index))" if p["cascade"] else ""
    return f"var L = thisComp.layer({q(lead)});\nL.{acc}.valueAtTime(time - {d}{mult})"


# ---- look at ----------------------------------------------------------------------------------------------------------------

@preset("look_at", "Point this layer at another layer (rotation for 2D, orientation for 3D).",
        {"target": (None, "layer name to point at"), "offset": (0, "degrees added (use -90 when the art points up)")},
        default_prop="rotation", dims=(1, 3), aliases=("point_at",), note="look_at goes on rotation (2D layer) or orientation (3D layer)")
def _look_at(dims, js, p):
    if not p["target"]:
        raise SkillError("look_at needs target: the name of the layer to point at")
    head = f"var t = thisComp.layer({q(p['target'])});\n"
    if dims == 3:
        return head + "lookAt(thisLayer.toWorld(thisLayer.anchorPoint), t.toWorld(t.anchorPoint))"
    return (head + "var v = sub(t.toWorld(t.anchorPoint), thisLayer.toWorld(thisLayer.anchorPoint));\n"
            f"radiansToDegrees(Math.atan2(v[1], v[0])) + {n(p['offset'])}")


# ---- fit box to text ----------------------------------------------------------------------------------------------------------

@preset("fit_box_size", "Size a rectangle shape to a text layer (sourceRectAtTime) plus padding.",
        {"text": (None, "text layer name"), "pad_x": (20, "horizontal padding"), "pad_y": (10, "vertical padding")},
        default_prop="box size", dims=(2,), note="put it on the Size of a rectangle path")
def _box_size(dims, js, p):
    if not p["text"]:
        raise SkillError("fit_box_size needs text: the name of the text layer")
    return (f"var t = thisComp.layer({q(p['text'])});\nvar r = t.sourceRectAtTime(time, false);\n"
            f"[r.width + {n(p['pad_x'])} * 2, r.height + {n(p['pad_y'])} * 2]")


@preset("fit_box_position", "Centre a rectangle shape on a text layer.", {"text": (None, "text layer name")},
        default_prop="box position", dims=(2,), note="put it on the Position of a rectangle path")
def _box_pos(dims, js, p):
    if not p["text"]:
        raise SkillError("fit_box_position needs text: the name of the text layer")
    return (f"var t = thisComp.layer({q(p['text'])});\nvar r = t.sourceRectAtTime(time, false);\n"
            "fromComp(t.toComp([r.left + r.width / 2, r.top + r.height / 2]))")


# ---- counter ---------------------------------------------------------------------------------------------------------------------

def _counter_controls(p):
    if p.get("slider"):
        return [{"type": "slider", "name": p["slider"], "layer": p.get("controller"), "create": True, "value": float(p["end"])}]
    return []


@preset("counter", "Number count-up for a text layer: toFixed, thousands separators (Indian grouping optional), prefix such as the rupee sign.",
        {"start": (0, "first number"), "end": (100, "last number"), "duration": (2.0, "seconds the count takes"),
         "delay": (0.0, "seconds before it starts"), "decimals": (0, "digits after the point"), "thousands": (True, "separate thousands"),
         "indian": (False, "lakh/crore grouping 12,34,567"), "prefix": ("", "text before the number"), "suffix": ("", "text after"),
         "rupee": (False, "prefix the rupee sign"), "ease": (False, "ease in and out"),
         "slider": (None, "drive the number from this slider instead of time (created if missing)"),
         "controller": (None, "layer that holds the slider")},
        default_prop="source text", dims=(0,), controls=_counter_controls, aliases=("count_up",),
        note="counter goes on Source Text")
def _counter(dims, js, p):
    prefix = ("₹" if p["rupee"] else "") + str(p["prefix"] or "")
    dec = int(p["decimals"])
    if p["slider"]:
        src = slider_ref(p["slider"], p["controller"])
    else:
        fn = "ease" if p["ease"] else "linear"
        t0, d = n(p["delay"]), n(p["duration"])
        src = f"{fn}(time, {t0}, {t0} + {d}, {n(p['start'])}, {n(p['end'])})"
    decl = "const" if js else "var"
    lines = [f"{decl} x = {src};", f"{decl} parts = Math.abs(x).toFixed({dec}).split(\".\");", ("let" if js else "var") + " whole = parts[0];"]
    if p["thousands"]:
        grp = r"/\B(?=(\d{2})+(?!\d))/g" if p["indian"] else r"/\B(?=(\d{3})+(?!\d))/g"
        if p["indian"]:
            lines.append("if (whole.length > 3) {\n  whole = whole.substr(0, whole.length - 3).replace(" + grp + ', ",") + "," + whole.substr(whole.length - 3);\n}')
        else:
            lines.append(f'whole = whole.replace({grp}, ",");')
    lines.append(f'(x < 0 ? "-" : "") + {q(prefix)} + whole + (parts.length > 1 ? "." + parts[1] : "") + {q(p["suffix"] or "")}')
    return "\n".join(lines)


# ---- time effects ---------------------------------------------------------------------------------------------------------------

@preset("posterize", "Stop-motion feel: posterizeTime(fps), optionally around another expression.",
        {"fps": (12, "frames per second to hold"), "then": (None, "expression text to run after (default: the value)")},
        aliases=("stop_motion",))
def _posterize(dims, js, p):
    return f"posterizeTime({n(p['fps'])});\n{p['then'] or 'value'}"


@preset("trail", "Echo: valueAtTime a few frames in the past (per layer index for stacked duplicates).",
        {"frames": (2, "delay in frames"), "per_layer": (False, "multiply by (index - base_index) so duplicates trail each other"),
         "base_index": (1, "layer index that gets no delay")}, aliases=("echo",))
def _trail(dims, js, p):
    mult = f" * (index - {int(p['base_index'])})" if p["per_layer"] else ""
    return f"valueAtTime(time - framesToTime({n(p['frames'])}){mult})"


@preset("random_hold", "A new random value every N frames (held in between).",
        {"frames": (6, "hold length in frames"), "lo": (0, "lowest value"), "hi": (100, "highest value"), "seed": (1, "seed")},
        aliases=("hold",))
def _hold(dims, js, p):
    return (f"var step = Math.floor(time / framesToTime({n(p['frames'])}));\nseedRandom(step + {n(p['seed'])}, true);\n"
            f"random({vec(p['lo'], dims)}, {vec(p['hi'], dims)})")


@preset("flicker", "Opacity flicker: random on/off steps.",
        {"rate": (12, "steps per second"), "lo": (20, "dim value"), "hi": (100, "bright value"),
         "probability": (0.5, "chance of the dim value per step"), "seed": (0, "seed")},
        default_prop="opacity", dims=(1,), note="flicker goes on opacity")
def _flicker(dims, js, p):
    return (f"var step = Math.floor(time * {n(p['rate'])});\nseedRandom(step + index * 1000 + {n(p['seed'])}, true);\n"
            f"random() < {n(p['probability'])} ? {n(p['lo'])} : {n(p['hi'])}")


@preset("squash_stretch", "Stretch along the movement, squash across it, from the position's speed.",
        {"amount": (0.3, "0.3 = up to 30% stretch"), "max_speed": (2000, "pixels per second that gives the full amount")},
        default_prop="scale", dims=(2, 3), note="squash_stretch goes on scale")
def _squash(dims, js, p):
    z = ", value[2]" if dims == 3 else ""
    return (f"var sp = transform.position.speed;\nvar k = clamp(sp / {n(p['max_speed'])}, 0, 1) * {n(p['amount'])};\n"
            f"[value[0] * (1 + k), value[1] / (1 + k){z}]")


@preset("parallax", "Shift this layer against a controller layer's position, scaled by depth.",
        {"controller": (None, "controller layer name (usually a null)"), "depth": (0.2, "1 = moves with the controller, 0 = stays"),
         "depth_slider": (None, "slider on the controller that sets the depth"), "invert": (False, "move the other way")},
        dims=(2, 3), note="parallax goes on position", controls=lambda p: (
            [{"type": "slider", "name": p["depth_slider"], "layer": p["controller"], "create": True, "value": float(p["depth"])}] if p["depth_slider"] else []))
def _parallax(dims, js, p):
    if not p["controller"]:
        raise SkillError("parallax needs controller: the name of the controller layer")
    d = slider_ref(p["depth_slider"], p["controller"]) if p["depth_slider"] else n(p["depth"])
    sign = "-" if p["invert"] else ""
    z = ", 0" if dims == 3 else ""
    return (f"var c = thisComp.layer({q(p['controller'])});\nvar cp = c.transform.position;\nvar d = {sign}{d};\n"
            f"value + [(cp[0] - thisComp.width / 2) * d, (cp[1] - thisComp.height / 2) * d{z}]")


# ---- sliders ----------------------------------------------------------------------------------------------------------------------

_CTRL_TYPES = {"slider": "slider", "angle": "angle", "point": "point", "colour": "color", "color": "color", "checkbox": "checkbox",
               "3d point": "point3d", "point3d": "point3d"}


def _link_controls(p):
    t = _CTRL_TYPES.get(str(p["type"]).lower())
    if not t:
        raise SkillError("control type is slider, angle, point, color or checkbox")
    return [{"type": t, "name": p["control"], "layer": p["controller"], "create": bool(p["create"]), "value": p["value"]}]


@preset("slider_link", "Link the property to a control (Slider/Angle/Point/Color/Checkbox) by name; the control is added and given a value.",
        {"control": ("Amount", "name of the control effect"), "type": ("slider", "slider | angle | point | color | checkbox"),
         "controller": (None, "layer holding the control (a null is created if it does not exist); default the same layer"),
         "value": (None, "starting value of the control"), "mult": (1, "multiply a slider by this"), "add": (0, "add this to a slider"),
         "create": (True, "create the controller null when missing")},
        controls=_link_controls, aliases=("link_slider", "slider"))
def _slider_link(dims, js, p):
    t = _CTRL_TYPES.get(str(p["type"]).lower())
    ref = slider_ref(p["control"], p["controller"])
    if t in ("point", "point3d", "color", "angle"):
        return ref
    if t == "checkbox":
        return f"{ref} ? value : {vec(0, dims) if dims else '0'}"
    mult = f" * {n(p['mult'])}" if p["mult"] != 1 else ""
    add = f" + {n(p['add'])}" if p["add"] else ""
    if dims <= 1:
        return f"{ref}{mult}{add}"
    return f"var s = {ref}{mult}{add};\n[" + ", ".join("s" for _ in range(dims)) + "]"


@preset("remap", "Map a slider's range onto this property's range (clamped by default).",
        {"slider": ("Amount", "slider name"), "controller": (None, "layer holding it"), "in_min": (0, ""), "in_max": (100, ""),
         "out_min": (0, "value (or list) at in_min"), "out_max": (100, "value (or list) at in_max"), "clamp": (True, "stop at the ends")},
        controls=lambda p: [{"type": "slider", "name": p["slider"], "layer": p["controller"], "create": True, "value": float(p["in_min"])}])
def _remap(dims, js, p):
    ref = slider_ref(p["slider"], p["controller"])
    a, b, c, d = n(p["in_min"]), n(p["in_max"]), vec(p["out_min"], dims), vec(p["out_max"], dims)
    if p["clamp"]:
        return f"linear({ref}, {a}, {b}, {c}, {d})"
    return f"var s = {ref};\nvar t = (s - {a}) / ({b} - {a});\n{c} + ({d} - {c}) * t"


@preset("clamp", "Keep the value between a low and a high limit.", {"lo": (0, "lowest"), "hi": (100, "highest")})
def _clamp(dims, js, p):
    return f"clamp(value, {vec(p['lo'], dims)}, {vec(p['hi'], dims)})"


# ---- 26.0+ key helpers ------------------------------------------------------------------------------------------------------------

@preset("key_hold", "Hold the previous keyframe's value (stepped playback). Uses previousKey: After Effects 26.0 and newer.",
        {}, min_version=26.0, needs_keys=1, note="VERIFY ON LAPTOP: previousKey/nextKey expression API (26.0+)")
def _key_hold(dims, js, p):
    return "var k = previousKey(time);\nk ? k.value : value"


@preset("key_progress", "0 to 1 progress between the previous and next keyframe (26.0+).", {}, min_version=26.0, needs_keys=2,
        dims=(1,), note="VERIFY ON LAPTOP: previousKey/nextKey expression API (26.0+)")
def _key_progress(dims, js, p):
    return "var a = previousKey(time);\nvar b = nextKey(time);\n(a && b) ? linear(time, a.time, b.time, 0, 1) : 0"


# ================================================================ resolving what to change

def _snapshot_layers(ctx) -> list[dict]:
    return list(ctx.snapshot().get("layers") or [])


def _selected_layers(snap: dict) -> list[dict]:
    sel = set(snap.get("selection") or [])
    return [l for l in snap.get("layers") or [] if l.get("selected") or l.get("index") in sel]


def _find_layers(ctx, phrase) -> list[dict]:
    snap = ctx.snapshot()
    layers = snap.get("layers") or []
    if phrase in (None, "", "this", "these", "it", "selected", "selection", "the selected layers"):
        return _selected_layers(snap)
    if isinstance(phrase, (list, tuple)):
        out = []
        for x in phrase:
            out += _find_layers(ctx, x)
        return out
    if isinstance(phrase, int) or (isinstance(phrase, str) and phrase.strip().isdigit()):
        i = int(phrase)
        hit = [l for l in layers if l.get("index") == i]
        if not hit:
            raise SkillError(f"there is no layer {i} (the comp has {len(layers)})")
        return hit
    t = str(phrase).strip().lower()
    if t in ("all", "all layers", "every layer", "everything", "the comp"):
        return list(layers)
    m = re.fullmatch(r"layer (\d+)", t)
    if m:
        return _find_layers(ctx, int(m.group(1)))
    t = re.sub(r"^the ", "", t)
    exact = [l for l in layers if str(l.get("name", "")).lower() == t]
    if exact:
        return exact
    part = [l for l in layers if t in str(l.get("name", "")).lower()]
    if len(part) == 1:
        return part
    if part:
        raise SkillError(f"{phrase!r} could be " + ", ".join(f"{l['index']} {l['name']}" for l in part[:6]) + "; say which")
    raise SkillError(f"no layer called {phrase!r}")


def _selected_props(snap: dict) -> list[dict]:
    return [p for p in snap.get("selectedProperties") or [] if not p.get("isGroup") and p.get("canSetExpression", True) and p.get("path")]


def resolve_targets(ctx, layer=None, prop=None, default_prop: str = "position") -> list[dict]:
    """[{layer: index, layerName, path:[...], key}]. An explicit property wins; then selected properties (when no
    layer was named); then the layer's default property."""
    snap = ctx.snapshot()
    names = {l.get("index"): l.get("name") for l in snap.get("layers") or []}
    pr = resolve_prop(prop)
    if pr is None and layer in (None, "", "this", "these", "it", "selected"):
        sp = _selected_props(snap)
        if sp:
            return [{"layer": p["layer"], "layerName": names.get(p["layer"], ""), "path": list(p["path"]), "key": p.get("name", "")} for p in sp]
    if pr is None:
        pr = resolve_prop(default_prop)
    layers = _find_layers(ctx, layer)
    if not layers:
        raise SkillError("select a layer first, or name one")
    return [{"layer": l["index"], "layerName": l.get("name", ""), "path": list(pr["path"]), "key": pr["key"], "accessor": pr.get("accessor")}
            for l in layers]


def _read(ctx, targets: list[dict]) -> dict:
    spec = {"targets": [{"layer": t["layer"], "path": t["path"]} for t in targets]}
    r = ctx.ae("aeExpressionRead", {"specJson": json.dumps(spec)}, timeout=30)
    by = {(i.get("layer"), tuple(i.get("path") or [])): i for i in r.get("items") or []}
    bad = {(p.get("layer"), tuple(p.get("path") or [])): p.get("error") for p in r.get("problems") or []}
    for t in targets:
        k = (t["layer"], tuple(t["path"]))
        t["info"] = by.get(k)
        t["problem"] = bad.get(k)
    return r


def _accessor_for(t: dict) -> str | None:
    if t.get("accessor"):
        return t["accessor"]
    path = t.get("path") or []
    for v in PROPS.values():
        if v["path"] == path:
            return v["accessor"]
    return None


def _where(t: dict) -> str:
    return f"{t.get('layerName') or t['layer']} > {t.get('key') or '/'.join(map(str, t['path']))}"


def failure_text(row: dict) -> str:
    """AE's own message, verbatim, with the line when it gave one."""
    err = str(row.get("error") or "").strip()
    line = f" [line {row['line']}]" if row.get("line") and f"line {row['line']}" not in err else ""
    kept = "; the previous expression was put back" if row.get("restored") else ""
    return f"{row.get('layerName') or row.get('layer')} > {row.get('property') or '/'.join(map(str, row.get('path') or []))}: {err}{line}{kept}"


# ================================================================ applying

def apply_code(ctx, targets: list[dict], code: str, controls: list[dict] | None = None, label: str = "expression") -> dict:
    """Set `code` (same text on every target) with read-back. Returns the host's result."""
    spec = {"label": f"Nimbus: {label}", "targets": [{"layer": t["layer"], "path": t["path"], "code": code} for t in targets]}
    if controls:
        spec["controls"] = controls
    with ctx.group(f"expression: {label}"):
        return ctx.change("aeExpressionSet", {"specJson": json.dumps(spec)}, undo_steps=1, timeout=60)


def apply_preset(ctx, name: str, params: dict | None = None, layer=None, prop=None) -> dict:
    pr = get_preset(name)
    targets = resolve_targets(ctx, layer, prop, pr.default_prop)
    info = _read(ctx, targets)
    engine = JS if info.get("engine") == JS else LEGACY          # unknown -> ES3-safe text, which runs in both
    version = float(info.get("version") or 0)
    if pr.min_version and version and version < pr.min_version:
        raise SkillError(f"{pr.name} needs After Effects {n(pr.min_version)} or newer (this is {version:g}); "
                         "nearestKey/key(n) based expressions work on older versions")
    todo, skipped = [], []
    for t in targets:
        i = t["info"]
        if not i:
            skipped.append(f"{_where(t)}: {t['problem'] or 'property not found'}")
            continue
        if not i.get("canSetExpression"):
            skipped.append(f"{_where(t)}: this property cannot hold an expression")
            continue
        if pr.needs_keys and int(i.get("numKeys") or 0) < pr.needs_keys:
            skipped.append(f"{_where(t)}: {pr.name} needs {pr.needs_keys} or more keyframes, it has {i.get('numKeys') or 0}")
            continue
        dims = 0 if i.get("kind") in ("text", "shape", "marker", "other") else int(i.get("dims") or 0)
        try:
            check_dims(pr, dims)
        except SkillError as e:
            skipped.append(f"{_where(t)}: {e}")
            continue
        t["dims"] = dims
        todo.append(t)
    if not todo:
        raise SkillError("nothing to change. " + "; ".join(skipped))
    rows, controls, results = [], [], []
    for t in todo:
        p = dict(params or {})
        if pr.name == "follow" and "accessor" not in p and _accessor_for(t):
            p["accessor"] = _accessor_for(t)
        text = pr.render(t["dims"] or (pr.dims[0] if pr.dims else 1), engine == JS, _params(pr, p))
        rows.append({"layer": t["layer"], "path": t["path"], "code": text})
    controls = pr.controls(_params(pr, params)) if pr.controls else []
    spec = {"label": f"Nimbus: {pr.name}", "targets": rows}
    if controls:
        spec["controls"] = controls
    with ctx.group(f"expression: {pr.name}"):
        res = ctx.change("aeExpressionSet", {"specJson": json.dumps(spec)}, undo_steps=1, timeout=60)
    results = res.get("results") or []
    ok = [r for r in results if r.get("ok")]
    bad = [r for r in results if not r.get("ok")]
    return {"ok": not bad and not skipped, "preset": pr.name, "engine": res.get("engine") or info.get("engine"), "applied": len(ok),
            "failed": [failure_text(r) for r in bad], "skipped": skipped, "controls": res.get("controls") or [],
            "expression": rows[0]["code"], "results": results}


def _sentence(r: dict, what: str) -> str:
    if r["applied"] and not r["failed"] and not r["skipped"]:
        extra = ""
        if r.get("controls"):
            extra = " with " + ", ".join(c.get("name", "control") for c in r["controls"] if c.get("created") or c.get("ok")) + " added"
        return f"{what} on {r['applied']} propert{'ies' if r['applied'] != 1 else 'y'}, no expression errors{extra}"
    parts = []
    if r["applied"]:
        parts.append(f"{what} on {r['applied']}")
    parts += [f"AE rejected it: {x}" for x in r["failed"]]
    parts += [f"skipped {x}" for x in r["skipped"]]
    msg = "; ".join(parts)
    if not r["applied"]:
        raise SkillError(msg)
    return msg


# ================================================================ remove / toggle / bake / errors

def _scope_spec(ctx, layer, prop, scope, default_comp: bool) -> dict:
    snap = ctx.snapshot()
    pr = resolve_prop(prop)
    sc = str(scope or "").lower()
    if pr is None and sc not in ("comp", "all", "everything", "project") and layer in (None, "", "this", "these", "it", "selected"):
        sp = _selected_props(snap)
        if sp:
            return {"targets": [{"layer": p["layer"], "path": list(p["path"])} for p in sp]}
    if sc in ("comp", "all", "everything"):
        return {"scope": "comp"}
    if pr is not None:
        return {"targets": [{"layer": l["index"], "path": list(pr["path"])} for l in _find_layers(ctx, layer)]}
    sel = _find_layers(ctx, layer) if (layer not in (None, "", "this", "these", "it", "selected") or _selected_layers(snap)) else []
    if sel:
        return {"scope": "layers", "layers": [l["index"] for l in sel]}
    if default_comp:
        return {"scope": "comp"}
    raise SkillError("select a layer (or a property) first, or say 'everything'")


def remove(ctx, layer=None, prop=None, scope=None) -> dict:
    spec = _scope_spec(ctx, layer, prop, scope, default_comp=False)
    spec["label"] = "Nimbus: remove expressions"
    with ctx.group("remove expressions"):
        return ctx.change("aeExpressionClear", {"specJson": json.dumps(spec)}, undo_steps=1)


def toggle(ctx, enabled, layer=None, prop=None, scope=None) -> dict:
    spec = _scope_spec(ctx, layer, prop, scope, default_comp=True)
    spec["enabled"] = enabled
    spec["label"] = "Nimbus: expressions " + ("on" if enabled is True else "off" if enabled is False else "toggle")
    with ctx.group("toggle expressions"):
        return ctx.change("aeExpressionToggle", {"specJson": json.dumps(spec)}, undo_steps=1)


def bake(ctx, layer=None, prop=None, start=None, end=None, step=1) -> dict:
    spec = _scope_spec(ctx, layer, prop, None, default_comp=False)
    spec.update({"label": "Nimbus: bake expression", "step": max(1, int(step or 1))})
    if start is not None:
        spec["from"] = float(start)
    if end is not None:
        spec["to"] = float(end)
    with ctx.group("bake expression"):
        return ctx.change("aeExpressionBake", {"specJson": json.dumps(spec)}, undo_steps=1, timeout=180)


def errors(ctx, scope="comp") -> dict:
    return ctx.ae("aeExpressionErrors", {"specJson": json.dumps({"scope": "project" if str(scope).lower() == "project" else "comp"})}, timeout=120)


def errors_sentence(r: dict) -> str:
    errs, off = r.get("errors") or [], r.get("disabled") or []
    if not errs and not off:
        return f"No expression errors ({r.get('scanned', 0)} expression{'s' if r.get('scanned', 0) != 1 else ''} checked)"
    lines = []
    for e in errs[:8]:
        lines.append(f"{e['comp']} > {e['layerName']} > {e['property']}: {str(e['error']).strip()}")
    if len(errs) > 8:
        lines.append(f"and {len(errs) - 8} more")
    head = f"{len(errs)} expression error{'s' if len(errs) != 1 else ''}"
    if off:
        head += f", {len(off)} turned off"
    return head + ":\n" + "\n".join(lines) if lines else head + ": " + ", ".join(f"{e['layerName']} > {e['property']}" for e in off[:8])


def _toggle_sentence(r: dict, on) -> str:
    word = "on" if on is True else "off" if on is False else "flipped"
    if r.get("failed"):
        bad = [x for x in r["items"] if not x.get("ok") and not x.get("skipped")]
        raise SkillError(f"{r.get('changed', 0)} turned {word}; {len(bad)} would not: " + "; ".join(
            f"{x.get('layerName', x.get('layer'))} > {x.get('property', '')}: {str(x.get('error', '')).strip()}" for x in bad[:4]))
    if not r.get("changed"):
        return "No expressions found there"
    return f"{r['changed']} expression{'s' if r['changed'] != 1 else ''} turned {word}"


def _bake_sentence(r: dict) -> str:
    bad = [x for x in r["items"] if not x.get("ok")]
    good = [x for x in r["items"] if x.get("ok")]
    if bad and not good:
        raise SkillError("; ".join(f"{x.get('layerName', x.get('layer'))} > {x.get('property', '')}: {x.get('error')}" for x in bad[:4]))
    msg = f"Baked {len(good)} expression{'s' if len(good) != 1 else ''} to keyframes ({good[0]['keys']} keys each)" if good else "Nothing baked"
    if bad:
        msg += "; " + "; ".join(f"{x.get('property', '')}: {x.get('error')}" for x in bad[:3])
    return msg


# ================================================================ commands

_PROP_OPT = r"(?: (?:on |to |for |in )?(?:the )?(?P<prop>" + PROP_WORDS + r"))?"
_THIS = r"(?: (?:on |to |for |in )?(?:this|these|it|the selected(?: layers?)?|selected(?: layers?)?))?"
_KIND = r"(?:ping ?-?pong|offset|continue|cycle)"


def _clean_kind(k) -> str:
    return re.sub(r"[\s\-]+", "", k or "cycle") if k else "cycle"


def _go(ctx, name, params, prop=None, what=None) -> str:
    r = apply_preset(ctx, name, params, prop=prop)
    return _sentence(r, what or name.replace("_", " "))


@command("ae_expr_wiggle",
         r"(?:add |apply |put |give (?:it )?)?(?:a )?wiggle" + _PROP_OPT + r"(?: (?:at )?(?P<freq>{num}) times? (?:a|per|every) (?:second|sec))?"
         r"(?: (?:by|with|of|amount(?: of)?|amplitude) (?P<amp>{num}) ?(?:pixels?|px|percent|%|degrees?|units?)?)?" + _THIS,
         r"(?:isme|isme ko|isko|is me|ispe) (?:ek )?wiggle (?:laga do|laga de|lagao|laga dijiye|add karo|kar do|lagana)",
         r"wiggle (?:laga do|laga de|lagao|add karo)",
         examples=["add wiggle", "wiggle 2 times a second by 30 pixels", "wiggle the position", "isme wiggle laga do"])
def wiggle_cmd(ctx, prop=None, freq=None, amp=None):
    p = {}
    if freq is not None:
        p["freq"] = num(freq)
    if amp is not None:
        p["amp"] = num(amp)
    return _go(ctx, "wiggle", p, prop, f"wiggle({n(p.get('freq', 2))}, {n(p.get('amp', 30))})")


@command("ae_expr_loop",
         r"(?:add |apply |make )?(?:a )?(?P<kind>" + _KIND + r" )?loop(?: (?P<dir>out|in|in and out|both))?(?: (?P<kind2>" + _KIND + r"))?"
         r"(?: (?:this|it|forever|the (?:animation|keyframes|keys)|on repeat))*",
         r"(?:make )?(?:this|it) (?P<kind3>ping ?-?pong|loop|repeat)(?: forever)?",
         r"(?:repeat|cycle)(?: (?:this|it))?(?: forever)?",
         r"(?:isme|isko|is me) loop (?:laga do|laga de|lagao|kar do)",
         examples=["loop this", "ping pong loop", "loop out", "loop in and out", "make it ping pong", "isme loop laga do"])
def loop_cmd(ctx, kind=None, kind2=None, kind3=None, dir=None):
    k = _clean_kind(kind or kind2 or (kind3 if kind3 and "pong" in kind3 else None))
    d = {"in and out": "both"}.get(dir or "out", dir or "out")
    return _go(ctx, "loop", {"kind": k, "direction": d}, None, f"{'ping pong' if k == 'pingpong' else k} loop ({d})")


@command("ae_expr_bounce",
         r"(?:add |apply |give (?:it )?|put )?(?:a )?(?:inertial |inertia )?(?:bounce|inertia|elastic)(?: (?:to|on) (?:this|it))?(?: (?:effect|expression))?",
         r"make (?:this|it) bounce",
         r"(?:isme|isko) bounce (?:laga do|lagao|add karo)",
         examples=["add bounce", "make it bounce", "add inertia"])
def bounce_cmd(ctx):
    return _go(ctx, "bounce", {}, None, "bounce")


@command("ae_expr_follow",
         r"(?:make |have )?(?:this|it) follow (?:the )?(?P<leader>layer (?:above|below)|[\w' \-]+?)(?: layer)?"
         r"(?: with (?:a |an )?(?P<frames>{num})[ -]frames?(?: of)? (?:delay|lag|offset))?",
         r"follow (?:the )?(?P<leader2>layer (?:above|below))(?: with (?:a |an )?(?P<frames2>{num})[ -]frames?(?: of)? (?:delay|lag|offset))?",
         examples=["make it follow the layer above with a 3 frame delay", "follow the layer above"])
def follow_cmd(ctx, leader=None, frames=None, leader2=None, frames2=None):
    ld = (leader or leader2 or "above").strip()
    ld = "above" if ld.endswith("above") else "below" if ld.endswith("below") else ld
    f = num(frames if frames is not None else frames2) if (frames is not None or frames2 is not None) else 3
    return _go(ctx, "follow", {"leader": ld, "frames": f}, None, f"follow {ld if ld in ('above', 'below') else repr(ld)} with {n(f)} frame delay")


@command("ae_expr_spin",
         r"(?:spin|keep spinning|keep rotating|rotate (?:forever|continuously|constantly))(?: (?:this|it))?"
         r"(?: (?:at |by )?(?P<speed>-?{num}) ?(?:degrees?|deg|°)(?: (?:a|per) second)?)?(?P<rev> (?:backwards?|the other way|counter ?clockwise))?",
         r"(?:isko|isse|ise) (?:ghuma do|spin kar do)",
         examples=["spin it", "spin it 180 degrees a second", "keep rotating"])
def spin_cmd(ctx, speed=None, rev=None):
    s = num(speed) if speed is not None else 90.0
    if rev:
        s = -abs(s)
    return _go(ctx, "spin", {"speed": s}, None, f"spin at {n(s)} degrees a second")


@command("ae_expr_counter",
         r"(?:make a )?(?:counter|count ?up|count|count up) (?:up )?from (?P<a>{num}) to (?P<b>{num})(?: (?:in|over) (?P<dur>{num}) ?(?:seconds?|secs?|s))?"
         r"(?P<rupee> (?:in rupees|with (?:a )?rupee(?: sign| symbol)?|with rs|with ₹))?(?P<indian> (?:indian|lakh) (?:style|grouping|format|commas))?",
         examples=["count up from 0 to 499", "count from 0 to 1500 in 3 seconds", "count up from 0 to 100000 in rupees"])
def counter_cmd(ctx, a, b, dur=None, rupee=None, indian=None):
    p = {"start": num(a), "end": num(b)}
    if dur is not None:
        p["duration"] = num(dur)
    if rupee or indian:
        p["rupee"] = bool(rupee)
        p["indian"] = bool(indian or rupee)
    return _go(ctx, "counter", p, "source text", f"count up from {n(p['start'])} to {n(p['end'])}")


@command("ae_expr_slider",
         r"link (?:this|it)(?: (?:to|with))? (?:a |the |an )?(?P<type>slider|angle|point|colou?r|checkbox)(?: control)?(?: (?:called|named) (?P<name>[\w ]+))?",
         r"(?:add|make) (?:a |an )?(?P<type2>slider|angle|point|colou?r|checkbox) (?:control )?(?:for|to drive|that drives) (?:this|it)(?: (?:called|named) (?P<name2>[\w ]+))?",
         r"(?:isko|isse|ise) slider (?:se )?(?:link|jod) (?:kar do|karo)",
         examples=["link this to a slider", "link it to an angle control", "add a slider for this"], priority=20)   # "link X to Y" is also parenting
def slider_cmd(ctx, type=None, name=None, type2=None, name2=None):
    t = (type or type2 or "slider").lower().replace("colour", "color")
    nm = (name or name2 or {"slider": "Amount", "angle": "Angle", "point": "Point", "color": "Colour", "checkbox": "Toggle"}[t]).strip().title()
    r = apply_preset(ctx, "slider_link", {"control": nm, "type": t}, prop=None)
    return _sentence(r, f"linked to the '{nm}' {t} control")


@command("ae_expr_remove",
         r"(?:remove|delete|clear|get rid of|kill|strip)(?: (?:all|the|this|that|every))*(?: (?:wiggle|loop|bounce))? ?expressions?"
         r"(?: (?:from|on|for) (?P<scope>this|it|selected|everything|all layers|the comp|the whole comp|all))?",
         r"(?:remove|clear) (?:the )?(?:wiggle|loop|bounce)",
         r"expressions? (?:hata do|hatao|delete kar do)",
         examples=["remove the expression", "remove expressions from everything", "clear the wiggle"])
def remove_cmd(ctx, scope=None):
    sc = "comp" if scope and scope not in ("this", "it", "selected") else None
    r = remove(ctx, scope=sc)
    bad = [x for x in r["items"] if not x.get("ok")]
    if bad:
        raise SkillError("; ".join(f"{x.get('layerName', x.get('layer'))} > {x.get('property', '')}: {x.get('error')}" for x in bad[:4]))
    return f"Removed {r['removed']} expression{'s' if r['removed'] != 1 else ''}" if r.get("removed") else "There were no expressions there"


@command("ae_expr_toggle",
         r"(?:turn|switch) (?P<onoff>off|on) (?:all |the |this |that |my )*expressions?(?: (?:on|for|from|in) (?P<scope>this|it|selected|everything|all layers|the comp|this layer))?",
         r"(?P<onoff2>disable|enable) (?:all |the |this |that |my )*expressions?(?: (?:on|for|from|in) (?P<scope2>this|it|selected|everything|all layers|the comp|this layer))?",
         r"expressions? (?P<onoff3>off|on) (?:kar do|karo)",
         r"(?:turn|switch) (?:all |the |my )*expressions? (?:back )?(?P<onoff3>off|on)",
         examples=["turn off expressions", "turn expressions back on", "disable the expression on this layer"])
def toggle_cmd(ctx, onoff=None, scope=None, onoff2=None, scope2=None, onoff3=None):
    w = (onoff or onoff3 or ("on" if onoff2 == "enable" else "off")).lower()
    sc = scope or scope2
    r = toggle(ctx, w == "on", scope=("comp" if sc in ("everything", "all layers", "the comp") else None))
    return _toggle_sentence(r, w == "on")


@command("ae_expr_bake",
         r"bake(?: (?:all|the|this|that|my))* expressions?(?: (?:to|into) (?:key ?frames|keys))?(?: (?:on|for) (?:this|it|selected))?",
         r"convert (?:the |this )?expressions? to (?:key ?frames|keys)",
         examples=["bake the expression", "convert the expression to keyframes"])
def bake_cmd(ctx):
    return _bake_sentence(bake(ctx))


@command("ae_expr_errors",
         r"(?:are there |do i have |is there |any |show |list |find |check for |check |scan for |look for )(?:any |the |my |me |all )*expression "
         r"(?:errors?|problems?|issues?|warnings?)(?P<proj> in the (?:whole )?project)?(?: in (?:this|the) comp(?:osition)?)?(?: (?:right now|here))?",
         r"(?:check|scan) (?:the |my )?expressions?",
         r"(?:koi )?expression error(?:s)? (?:hai|he|h)",
         examples=["any expression errors", "are there expression errors", "check expressions", "any expression errors in the project"])
def errors_cmd(ctx, proj=None):
    return errors_sentence(errors(ctx, "project" if proj else "comp"))


@command("ae_expr_posterize", r"(?:(?:add |apply )?posterize(?: time)? expression|stop motion(?: look| feel)?)(?: (?:to |at )?(?P<fps>{num})(?: ?fps)?)?" + _PROP_OPT + _THIS,
         examples=["posterize expression 12", "stop motion look"], priority=20)    # "posterize time 12" is the Posterize Time effect
def posterize_cmd(ctx, fps=None, prop=None):
    p = {"fps": num(fps)} if fps is not None else {}
    return _go(ctx, "posterize", p, prop, f"posterizeTime({n(p.get('fps', 12))})")


@command("ae_expr_flicker", r"(?:add |make )?(?:a )?flicker(?:(?:ing)?(?: the)? opacity)?(?: (?:to |on )?(?:this|it))?", examples=["flicker the opacity", "add flicker"])
def flicker_cmd(ctx):
    return _go(ctx, "flicker", {}, "opacity", "opacity flicker")


@command("ae_expr_squash", r"(?:add )?squash (?:and|&|n) stretch(?: (?:to|on) (?:this|it))?", examples=["add squash and stretch"])
def squash_cmd(ctx):
    return _go(ctx, "squash_stretch", {}, "scale", "squash and stretch")


# ================================================================ tools for the AI

@tool("ae_expression",
      "Set your own expression text on a property, with read-back: if After Effects rejects it the old expression is put back "
      "and AE's exact error (with line) is returned. Empty code clears the expression. Use a preset (ae_expression_preset) "
      "when one fits.",
      {"target": "layer: 'this' (selected), a name, an index, 'layer 3', or a list", "property": "position|scale|rotation|opacity|anchor point|source text|"
       "or a matchName path 'ADBE Transform Group > ADBE Position' (default: the selected property, else position)",
       "code": "expression text ('' clears)", "controls": "optional [{type: slider|angle|point|color|checkbox, name, value, layer, create}] added first"},
      keywords=["expression", "wiggle", "javascript", "custom", "script", "link", "pickwhip"])
def expression_tool(ctx, code: str = "", target=None, property=None, controls=None):
    targets = resolve_targets(ctx, target, property, "position")
    r = apply_code(ctx, targets, str(code), controls, "custom expression")
    rows = r.get("results") or []
    bad = [x for x in rows if not x.get("ok")]
    return {"ok": not bad, "applied": len(rows) - len(bad), "engine": r.get("engine"), "controls": r.get("controls") or [],
            "errors": [{"where": failure_text(x), "error": x.get("error"), "line": x.get("line"), "restored": x.get("restored")} for x in bad],
            "enabled": [x.get("enabled") for x in rows]}


@tool("ae_expression_preset",
      "Apply a tested expression: wiggle, loop, bounce, spin, follow, look_at, fit_box_size, fit_box_position, counter, posterize, trail, "
      "random_hold, flicker, squash_stretch, parallax, slider_link, remap, clamp, key_hold, key_progress. Fits the property's "
      "dimensions and the project's expression engine, reads the result back. List parameters with ae_expression_presets.",
      {"preset": "preset name", "target": "layer ('this' = selected)", "property": "as ae_expression", "params": "{freq: 2, amp: 30, ...}"},
      keywords=["expression", "wiggle", "loop", "bounce", "spin", "follow", "counter", "slider", "posterize", "flicker", "parallax"])
def expression_preset_tool(ctx, preset: str, target=None, property=None, params=None):
    r = apply_preset(ctx, preset, params, layer=target, prop=property)
    return {k: r[k] for k in ("ok", "preset", "engine", "applied", "failed", "skipped", "controls", "expression")}


@tool("ae_expression_presets", "List the expression presets with their parameters, the property each fits and what it needs.",
      {"query": "optional word to filter on"}, keywords=["expression", "presets", "library", "list"])
def expression_presets_tool(ctx, query: str | None = None):
    rows = catalog()
    if query:
        w = query.lower()
        rows = [r for r in rows if w in r["name"] or w in r["does"].lower() or any(w == a for a in r["aliases"])]
    return rows


@tool("ae_expression_read", "Read the expression text, on/off state and error of properties.", {"target": "layer", "property": "property"},
      keywords=["expression", "read", "show"])
def expression_read_tool(ctx, target=None, property=None):
    targets = resolve_targets(ctx, target, property, "position")
    _read(ctx, targets)
    return [{"where": _where(t), **{k: (t["info"] or {}).get(k) for k in ("expression", "enabled", "error", "numKeys", "dims", "canSetExpression")}} for t in targets]


@tool("ae_expression_remove", "Remove (clear) expressions on a property, a layer or everything.",
      {"target": "layer", "property": "property (omit for every expression on the layer)", "scope": "'comp' = everything in the comp"},
      keywords=["expression", "remove", "clear", "delete"])
def expression_remove_tool(ctx, target=None, property=None, scope=None):
    return remove(ctx, target, property, scope)


@tool("ae_expression_toggle", "Turn expressions on or off (expressionEnabled) without losing them.",
      {"enabled": "true | false | 'toggle'", "target": "layer", "property": "property", "scope": "'comp' = everything (default when nothing is selected)"},
      keywords=["expression", "enable", "disable", "turn off", "turn on"])
def expression_toggle_tool(ctx, enabled=False, target=None, property=None, scope=None):
    return toggle(ctx, enabled if enabled in (True, False) else "toggle", target, property, scope)


@tool("ae_expression_bake", "Bake an expression to keyframes (samples every frame of the work area, then clears the expression). One undo step.",
      {"target": "layer", "property": "property", "start": "seconds (default work area start)", "end": "seconds (default work area end)",
       "step": "frames between keys (default 1)"}, keywords=["expression", "bake", "keyframes", "convert"])
def expression_bake_tool(ctx, target=None, property=None, start=None, end=None, step=1):
    return bake(ctx, target, property, start, end, step)


@tool("ae_expression_errors", "Find every property whose expression has an error (or is turned off) in the comp or the whole project.",
      {"scope": "comp | project"}, keywords=["expression", "errors", "broken", "check", "scan"])
def expression_errors_tool(ctx, scope: str = "comp"):
    r = errors(ctx, scope)
    return {**r, "summary": errors_sentence(r)}
