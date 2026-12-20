"""Vector shape presets for After Effects: underlines, callouts, arrows, highlight boxes, bars, badges, buttons, marks
(host: host/nimbus/shapes.jsx, one generic builder aeShapeBuild that takes a JSON tree).

  "underline this" / "draw an underline under the title" / "circle this" / "circle callout on the product" /
  "add an arrow pointing at the logo" / "box behind the text" / "highlight box" / "add a progress bar" / "add a sale badge" /
  "draw on line" / "add a button" / "strike through the old price" / "add a check mark" / "make the line thicker" /
  "make it red" / "animate it out" / "isko circle karo"; tool ae_shape {preset, target, params}.

A preset is plain Python that turns brand params + the target's measured bounds into a JSON TREE:

  {"name", "layer": {"target": idx|None, "place": "above|below|top|bottom", "parent": bool, "inPoint", "outPoint"},
   "contents": [group, ...], "text": {...}|None}
  group = {"type": "group", "name", "transform": {position, anchor, scale, rotation, opacity}, "contents": [node, ...]}
  node  = rect | ellipse | star | path | stroke | fill | gfill | trim | repeater | roundcorners | offset | wiggle | merge | group

Every property value is a number / list, {"keys": [{"t","v","interp"?,"ease"?:{"in","out"}}]} (easing comes from ae.easing,
linear when it cannot be imported) or {"v": base, "expr": "..."} / {"expr": "..."}. The shape layer sits at position 0,0 with
its anchor at 0,0, so every coordinate in the tree is a COMP pixel. Geometry comes from one aeShapeBounds call
(layer.sourceRectAtTime mapped through position / anchor / scale); layer ROTATION and PARENTS ARE IGNORED, which is documented
and reported back as a warning. The highlight box follows its target by expression (toComp for the position, scale for the size).
"""
from __future__ import annotations

import json
import math
import os
import re
import zlib

from . import platforms as P
from . import core
from .core import SkillError, command, normalize, tool

try:                                                   # ease params come from A04; linear when it is not there
    from . import easing as E
except Exception:  # noqa: BLE001
    E = None

DEFAULT_BRAND = {"color": "#ffcc00", "text": "#ffffff", "stroke_width": 8.0, "roundness": 24.0}
SUCCESS = [0.18, 0.8, 0.44]
ERROR = [1.0, 0.23, 0.19]

COLORS = {
    "red": "#ff3b30", "green": "#2ecc71", "blue": "#2f80ff", "yellow": "#ffcc00", "orange": "#ff9500", "pink": "#ff4d94",
    "purple": "#a259ff", "cyan": "#22d3ee", "white": "#ffffff", "black": "#000000", "gold": "#f5b800", "grey": "#9aa0a6",
    "gray": "#9aa0a6", "teal": "#14b8a6", "magenta": "#ff00cc", "lime": "#a3e635",
}


# ================================================================ brand and colour

def brand_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".nimbus", "brand.json")


def parse_color(c, default=None) -> list[float]:
    """'#ff0000', '#f00', 'red', [1, 0, 0] or [255, 0, 0] -> [r, g, b] in 0..1."""
    if c is None:
        if default is None:
            raise SkillError("no colour given")
        return parse_color(default)
    if isinstance(c, (list, tuple)):
        v = [float(x) for x in c[:3]]
        if len(v) < 3:
            raise SkillError(f"a colour needs 3 numbers, got {c!r}")
        return [round(x / 255.0 if max(v) > 1.0 else x, 4) for x in v]
    t = str(c).strip().lower()
    t = COLORS.get(t, t)
    m = re.fullmatch(r"#?([0-9a-f]{3}|[0-9a-f]{6})", t)
    if not m:
        raise SkillError(f"I do not know the colour {c!r}; use a name like red or a hex like #ff3b30")
    h = m.group(1)
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return [round(int(h[i:i + 2], 16) / 255.0, 4) for i in (0, 2, 4)]


def _first(d, *keys):
    for k in keys:
        if isinstance(d, dict) and d.get(k) is not None:
            return d[k]
    return None


def _ok_color(c) -> bool:
    if c is None:
        return False
    try:
        parse_color(c)
        return True
    except (SkillError, ValueError, TypeError):
        return False


def brand() -> dict:
    """~/.nimbus/brand.json over the defaults: colour (accent | color | primary, or colors.{accent,primary}), text colour,
    stroke_width, roundness. Optional success / error colours feed the check, cross and strike-through. A broken file is ignored."""
    data: dict = {}
    try:
        with open(brand_path(), encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    cols = data.get("colors") if isinstance(data.get("colors"), dict) else {}
    pick = _first(data, "accent", "color", "colour", "primary") or _first(cols, "accent", "primary", "color")
    txt = _first(data, "text_color", "textColor") or _first(cols, "text", "foreground")
    out = {"color": parse_color(pick) if _ok_color(pick) else parse_color(DEFAULT_BRAND["color"]),
           "text": parse_color(txt) if _ok_color(txt) else parse_color(DEFAULT_BRAND["text"])}
    for key, names in (("stroke_width", ("stroke_width", "strokeWidth", "stroke")), ("roundness", ("roundness", "corner_radius", "radius"))):
        v = _first(data, *names)
        try:
            out[key] = float(v) if v is not None and float(v) > 0 else DEFAULT_BRAND[key]
        except (TypeError, ValueError):
            out[key] = DEFAULT_BRAND[key]
    for key in ("success", "error"):
        v = _first(data, key) or _first(cols, key)
        if _ok_color(v):
            out[key] = parse_color(v)
    return out


# ================================================================ tree builders (pure)

def rnd(x, n: int = 2):
    return round(float(x), n)


def vec(v):
    return [rnd(x) for x in v]


def keys(points, ease: str = "easy ease") -> dict:
    """[(time, value)] -> {"keys": [...]} with ease from ae.easing. value is a number or a list. Both ease sides are always
    given (the host passes both arrays to setTemporalEaseAtKey). Without ae.easing: linear keys."""
    pts = [(float(t), v) for t, v in points]
    res = None
    if E is not None:
        try:
            res = E.resolve(ease)
        except Exception:  # noqa: BLE001
            res = None
    out = []
    for i, (t, v) in enumerate(pts):
        k = {"t": rnd(t, 4), "v": vec(v) if isinstance(v, (list, tuple)) else rnd(v, 3)}
        if res is None:
            k["interp"] = "linear"
        elif res["interp"] != "bezier":
            k["interp"] = res["interp"]
        else:
            n = len(v) if isinstance(v, (list, tuple)) else 1
            nxt = pts[i + 1] if i + 1 < len(pts) else None
            prv = pts[i - 1] if i > 0 else None
            o = E.ease_for(res["out"], E.segment_avg(v, nxt[1], nxt[0] - t), n) if nxt else None
            ii = E.ease_for(res["in"], E.segment_avg(prv[1], v, t - prv[0]), n) if prv else None
            k["interp"] = "bezier"
            k["ease"] = {"in": ii or o, "out": o or ii}
        out.append(k)
    return {"keys": out}


def rect(size, position=(0, 0), roundness=0, name=None) -> dict:
    return {"type": "rect", "name": name, "size": size if isinstance(size, dict) else vec(size),
            "position": position if isinstance(position, dict) else vec(position), "roundness": roundness}


def ellipse(size, position=(0, 0), name=None) -> dict:
    return {"type": "ellipse", "name": name, "size": vec(size), "position": vec(position)}


def star(points, outer, inner, position=(0, 0), rotation=0, polygon=False, outer_round=0, inner_round=0, name=None) -> dict:
    return {"type": "star", "name": name, "points": int(points), "outer": rnd(outer), "inner": rnd(inner), "position": vec(position),
            "rotation": rotation, "polygon": bool(polygon), "outerRoundness": outer_round, "innerRoundness": inner_round}


def path(vertices, closed=False, in_tangents=None, out_tangents=None, name=None) -> dict:
    n = len(vertices)
    z = [[0.0, 0.0]] * n
    return {"type": "path", "name": name, "vertices": [vec(v) for v in vertices], "closed": bool(closed),
            "inTangents": [vec(v) for v in (in_tangents or z)], "outTangents": [vec(v) for v in (out_tangents or z)]}


def stroke(color, width, cap="round", join="round", dashes=None, opacity=100, name=None) -> dict:
    return {"type": "stroke", "name": name, "color": color, "width": rnd(width), "cap": cap, "join": join,
            "dashes": [rnd(d) for d in dashes] if dashes else None, "opacity": opacity}


def fill(color, opacity=100, name=None) -> dict:
    return {"type": "fill", "name": name, "color": color, "opacity": opacity}


def trim(start=0, end=100, offset=0, name=None) -> dict:
    return {"type": "trim", "name": name, "start": start, "end": end, "offset": offset}


def repeater(copies, position=None, rotation=None, scale=None, offset=0, start_opacity=None, end_opacity=None, name=None) -> dict:
    return {"type": "repeater", "name": name, "copies": copies, "offset": offset, "position": position, "rotation": rotation,
            "scale": scale, "startOpacity": start_opacity, "endOpacity": end_opacity}


def merge(mode="add", name=None) -> dict:
    return {"type": "merge", "name": name, "mode": mode}


def group(name, contents, position=None, anchor=None, scale=None, rotation=None, opacity=None) -> dict:
    t = {k: v for k, v in (("position", position), ("anchor", anchor), ("scale", scale), ("rotation", rotation),
                           ("opacity", opacity)) if v is not None}
    return {"type": "group", "name": name, "transform": t, "contents": contents}


def spec(name, contents, *, target=None, place="above", parent=False, in_point=None, out_point=None, text=None) -> dict:
    return {"version": 1, "name": name,
            "layer": {"target": target, "place": place, "parent": bool(parent), "inPoint": in_point, "outPoint": out_point},
            "contents": contents, "text": text}


# ================================================================ environment for a preset

class Env:
    """Everything a preset needs: brand, comp, the measured target (or None), safe zone, timing."""

    def __init__(self, brand_: dict, comp: dict, bounds: dict | None = None, target: dict | None = None):
        self.brand, self.comp, self.bounds, self.target = brand_, comp, bounds, target
        self.w = float(comp.get("width") or 1920)
        self.h = float(comp.get("height") or 1080)
        self.duration = float(comp.get("duration") or 10)
        self.time = float(comp.get("time") or 0)

    @property
    def rect(self) -> dict:
        if not self.bounds:
            raise SkillError("this one needs a target layer: select it or name it")
        return self.bounds["rect"]

    @property
    def tname(self) -> str:
        return (self.target or {}).get("name") or "layer"

    def start_time(self, p: dict) -> float:
        if p.get("start") is not None:
            return max(0.0, float(p["start"]))
        if self.target:
            a, b = float(self.target.get("inPoint", 0)), float(self.target.get("outPoint", self.duration))
            return max(a, self.time) if a <= self.time <= b else a
        return self.time

    def out_point(self) -> float:
        return float(self.target.get("outPoint", self.duration)) if self.target else self.duration

    def safe(self, platform=None) -> dict:
        if platform and str(platform).lower() in P.PLATFORMS:
            return dict(P.PLATFORMS[str(platform).lower()]["safe"])
        for v in P.PLATFORMS.values():
            if int(v["width"]) == int(self.w) and int(v["height"]) == int(self.h):
                return dict(v["safe"])
        return {"top": 0.05, "bottom": 0.05, "left": 0.05, "right": 0.05}


def num(p: dict, *names, default=None):
    for n in names:
        if p.get(n) is not None:
            try:
                return float(p[n])
            except (TypeError, ValueError):
                raise SkillError(f"{n} must be a number, got {p[n]!r}") from None
    return default


def _color(env: Env, p: dict, semantic: str | None = None, fallback=None) -> list[float]:
    """The user's colour, else the brand's semantic colour (success / error), else the fallback, else the brand colour."""
    c = p.get("color", p.get("colour"))
    if c is not None:
        return parse_color(c)
    if semantic:
        return list(env.brand.get(semantic) or fallback)
    return list(env.brand["color"])


def _width(env: Env, p: dict, default=None) -> float:
    return num(p, "stroke_width", "width", "thickness", "stroke", default=default if default is not None else env.brand["stroke_width"])


def _anim(p: dict) -> bool:
    return p.get("animate", True) not in (False, "false", "no", 0)


def _ease(p: dict) -> str:
    return str(p.get("easing") or p.get("ease") or "easy ease")


def _dur(p: dict, default=0.6) -> float:
    return max(0.05, num(p, "duration", "seconds", default=default))


def _draw_on(t0: float, dur: float, p: dict, frm=0, to=100):
    return keys([(t0, frm), (t0 + dur, to)], _ease(p))


def _name(env: Env, p: dict, label: str) -> str:
    return str(p.get("name") or (f"{label} - {env.tname}" if env.target else label))


def _layer_kw(env: Env, p: dict, place: str, t0: float | None = None, with_target: bool = True) -> dict:
    return {"target": (env.target or {}).get("index") if with_target and env.target else None,
            "place": str(p.get("place") or place), "parent": bool(p.get("parent", False)) and with_target,
            "in_point": rnd(t0 if t0 is not None else env.start_time(p), 4), "out_point": rnd(env.out_point(), 4)}


def _text(env: Env, string, center, size, color, t0) -> dict | None:
    if not string:
        return None
    return {"string": str(string), "fontSize": rnd(size), "color": color, "position": vec(center), "justification": "center",
            "inPoint": rnd(t0, 4), "outPoint": rnd(env.out_point(), 4)}


def point(v, comp: dict | None = None):
    """[x, y], {"x","y"}, 'x,y', '50%,30%' or 'top left' / 'center' / 'bottom' -> [x, y] comp pixels."""
    w = float((comp or {}).get("width") or 1920)
    h = float((comp or {}).get("height") or 1080)
    if v is None:
        return None
    if isinstance(v, dict):
        return [float(v.get("x", 0)), float(v.get("y", 0))]
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        return [float(v[0]), float(v[1])]
    t = str(v).strip().lower()
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)(%?)\s*[, ]\s*(-?\d+(?:\.\d+)?)(%?)", t)
    if m:
        x, y = float(m.group(1)), float(m.group(3))
        return [x * w / 100 if m.group(2) else x, y * h / 100 if m.group(4) else y]
    words = set(re.findall(r"[a-z]+", t))
    if words & {"top", "bottom", "left", "right", "center", "centre", "middle", "above", "below", "under"}:
        x = w * (0.2 if "left" in words else 0.8 if "right" in words else 0.5)
        y = h * (0.2 if words & {"top", "above"} else 0.8 if words & {"bottom", "below", "under"} else 0.5)
        return [x, y]
    raise SkillError(f"I cannot read {v!r} as a position; give x,y in pixels, percentages, or words like 'top left'")


_DIRS = {"left": (-1, 0), "right": (1, 0), "above": (0, -1), "top": (0, -1), "up": (0, -1), "below": (0, 1), "bottom": (0, 1),
         "down": (0, 1)}


def _is_dir(v) -> bool:
    return isinstance(v, str) and bool(re.fullmatch(r"(?:\s*(?:left|right|above|top|up|below|bottom|down)\s*)+", v.lower()))


def direction(word) -> tuple[float, float]:
    """'left', 'top right' ... -> unit vector from the tip back to the tail (y grows downward)."""
    dx = dy = 0.0
    for w in re.findall(r"[a-z]+", str(word or "left").lower()):
        if w in _DIRS:
            dx += _DIRS[w][0]
            dy += _DIRS[w][1]
    if dx == 0 and dy == 0:
        dx = -1
    n = math.hypot(dx, dy)
    return dx / n, dy / n


def rect_edge(rc: dict, toward) -> tuple[float, float]:
    """Where a ray from the rect centre to `toward` leaves the rect (the centre when toward is the centre)."""
    cx, cy = rc["left"] + rc["width"] / 2, rc["top"] + rc["height"] / 2
    dx, dy = toward[0] - cx, toward[1] - cy
    if dx == 0 and dy == 0:
        return cx, cy
    sx = (rc["width"] / 2) / abs(dx) if dx else math.inf
    sy = (rc["height"] / 2) / abs(dy) if dy else math.inf
    s = min(sx, sy)
    return cx + dx * s, cy + dy * s


def _jitter(seed: str, n: int) -> list[float]:
    """Deterministic pseudo-random numbers in -1..1 (the same title always gets the same wobble)."""
    x = zlib.crc32(seed.encode("utf-8")) or 1
    out = []
    for _ in range(n):
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        out.append((x / 0x7FFFFFFF) * 2 - 1)
    return out


# ================================================================ presets

def p_underline(env: Env, p: dict) -> dict:
    rc = env.rect
    w = _width(env, p)
    gap = num(p, "gap", "offset", default=6 + w / 2)
    pad = num(p, "padding", default=0)
    y = rc["top"] + rc["height"] + gap
    x1, x2 = rc["left"] - pad, rc["left"] + rc["width"] + pad
    t0, dur = env.start_time(p), _dur(p)
    c = [stroke(_color(env, p), w, "round", "round")]
    if _anim(p):
        c.append(trim(0, _draw_on(t0, dur, p)))
    return spec(_name(env, p, "Underline"), [group("Underline", [path([[x1, y], [x2, y]]), *c])], **_layer_kw(env, p, "above", t0))


def p_hand_underline(env: Env, p: dict) -> dict:
    rc = env.rect
    w = _width(env, p)
    gap = num(p, "gap", "offset", default=8 + w / 2)
    n = max(4, min(10, int(rc["width"] / 90) + 3))
    amp = min(5.0, 1.5 + w * 0.4)
    jit = _jitter(env.tname, n)
    x0, x1 = rc["left"] - 4, rc["left"] + rc["width"] + 4
    base = rc["top"] + rc["height"] + gap
    xs = [x0 + (x1 - x0) * i / (n - 1) for i in range(n)]
    ys = [base + jit[i] * amp - (i / (n - 1)) * amp * 0.8 for i in range(n)]       # a slight upward drift, like a quick pen stroke
    d = (x1 - x0) / (n - 1) / 3
    tin = [[0, 0]] + [[-d, 0]] * (n - 1)
    tout = [[d, 0]] * (n - 1) + [[0, 0]]
    t0, dur = env.start_time(p), _dur(p, 0.7)
    c = [stroke(_color(env, p), w, "round", "round")]
    if _anim(p):
        c.append(trim(0, _draw_on(t0, dur, p)))
    return spec(_name(env, p, "Hand Underline"), [group("Hand Underline", [path(list(zip(xs, ys)), False, tin, tout), *c])],
                **_layer_kw(env, p, "above", t0))


def p_circle(env: Env, p: dict) -> dict:
    rc = env.rect
    w = _width(env, p)
    pad = num(p, "padding", default=14)
    cx, cy = rc["left"] + rc["width"] / 2, rc["top"] + rc["height"] / 2
    size = [rc["width"] * math.sqrt(2) + 2 * pad, rc["height"] * math.sqrt(2) + 2 * pad]       # the ellipse holds the rect's corners
    t0, dur = env.start_time(p), _dur(p, 0.7)
    c = [stroke(_color(env, p), w, "round", "round")]
    if _anim(p):
        c.append(trim(0, _draw_on(t0, dur, p)))
    return spec(_name(env, p, "Circle"), [group("Circle", [ellipse(size), *c], position=[cx, cy], rotation=num(p, "rotation", default=-6))],
                **_layer_kw(env, p, "above", t0))


def p_box(env: Env, p: dict) -> dict:
    rc = env.rect
    pad = num(p, "padding", default=12)
    rad = num(p, "roundness", "radius", default=min(env.brand["roundness"], 12))
    base = f"var L = thisComp.layer({json.dumps(env.tname)}); var r = L.sourceRectAtTime(time, false); "
    size_expr = base + f"var s = L.transform.scale; [r.width * s[0] / 100 + {pad * 2:g}, r.height * s[1] / 100 + {pad * 2:g}];"
    pos_expr = base + "L.toComp([r.left + r.width / 2, r.top + r.height / 2]);"
    size0 = [rc["width"] + 2 * pad, rc["height"] + 2 * pad]
    pos0 = [rc["left"] + rc["width"] / 2, rc["top"] + rc["height"] / 2]
    t0 = env.start_time(p)
    node = rect({"v": vec(size0), "expr": size_expr}, {"v": vec(pos0), "expr": pos_expr}, rad)
    return spec(_name(env, p, "Highlight"), [group("Highlight", [node, fill(_color(env, p), num(p, "opacity", default=100))])],
                **_layer_kw(env, p, "below", t0))


def p_arrow(env: Env, p: dict) -> dict:
    w = _width(env, p)
    gap = num(p, "gap", default=14 + w)
    length = num(p, "length", default=max(160.0, min(env.w, env.h) * 0.24))
    head = num(p, "head", "head_size", default=max(26.0, w * 4.5))
    to = point(p.get("at") or p.get("position") or p.get("to"), env.comp)
    raw_from = p.get("from")
    frm = point(raw_from, env.comp) if raw_from not in (None, "") and not _is_dir(raw_from) else None
    ux, uy = direction(raw_from if _is_dir(raw_from) else p.get("direction", "left"))
    if to is None and env.bounds:
        rc = env.rect
        probe_pt = frm or (rc["left"] + rc["width"] / 2 + ux * 1000, rc["top"] + rc["height"] / 2 + uy * 1000)
        ex, ey = rect_edge(rc, probe_pt)
        d = math.hypot(probe_pt[0] - ex, probe_pt[1] - ey) or 1
        to = [ex + (probe_pt[0] - ex) / d * gap, ey + (probe_pt[1] - ey) / d * gap]
    if to is None:
        raise SkillError("point the arrow at a layer (select it or name it) or give a position")
    if frm is None:
        frm = [to[0] + ux * length, to[1] + uy * length]
    ang = math.atan2(frm[1] - to[1], frm[0] - to[0])                       # tip -> tail
    wing = math.radians(28)
    w1 = [to[0] + head * math.cos(ang + wing), to[1] + head * math.sin(ang + wing)]
    w2 = [to[0] + head * math.cos(ang - wing), to[1] + head * math.sin(ang - wing)]
    col = _color(env, p)
    t0, dur = env.start_time(p), _dur(p, 0.6)
    shaft = [path([frm, to]), stroke(col, w, "round", "round")]
    hd = [path([w1, to, w2]), stroke(col, w, "round", "round")]
    if _anim(p):
        shaft.append(trim(0, _draw_on(t0, dur * 0.7, p)))
        hd.append(trim(0, _draw_on(t0 + dur * 0.55, dur * 0.45, p)))
    return spec(_name(env, p, "Arrow"), [group("Head", hd), group("Shaft", shaft)], **_layer_kw(env, p, "top", t0))


def p_divider(env: Env, p: dict) -> dict:
    w = _width(env, p, env.brand["stroke_width"] / 2)
    sf = env.safe(p.get("platform"))
    if env.bounds and p.get("y") is None:
        rc = env.rect
        x1, x2 = rc["left"], rc["left"] + rc["width"]
        y = rc["top"] + rc["height"] + num(p, "gap", default=16 + w)
    else:
        frac = min(1.0, max(0.05, num(p, "length", default=1.0)))
        span = env.w * (1 - sf["left"] - sf["right"]) * frac
        cx = env.w * (sf["left"] + (1 - sf["left"] - sf["right"]) / 2)
        x1, x2 = cx - span / 2, cx + span / 2
        y = num(p, "y", default=env.h / 2)
    if p.get("x1") is not None and p.get("x2") is not None:
        x1, x2 = float(p["x1"]), float(p["x2"])
    t0, dur = env.start_time(p), _dur(p, 0.6)
    c = [stroke(_color(env, p), w, str(p.get("cap") or "butt"), "round")]
    if _anim(p):
        if p.get("from_center"):
            c.append(trim(_draw_on(t0, dur, p, 50, 0), _draw_on(t0, dur, p, 50, 100)))
        else:
            c.append(trim(0, _draw_on(t0, dur, p)))
    return spec(_name(env, p, "Line"), [group("Line", [path([[x1, y], [x2, y]]), *c])], **_layer_kw(env, p, "top", t0))


def p_progress_bar(env: Env, p: dict) -> dict:
    sf = env.safe(p.get("platform"))
    t = num(p, "thickness", "height", "stroke_width", default=max(6.0, round(env.h * 0.008)))
    edge = bool(p.get("edge"))
    full = bool(p.get("full_width")) or edge
    x0 = 0.0 if full else env.w * sf["left"]
    x1 = env.w if full else env.w * (1 - sf["right"])
    width = x1 - x0
    if str(p.get("position", "")).lower() == "top":
        y = t / 2 if edge else env.h * sf["top"] + t / 2
    else:
        y = env.h - t / 2 if edge else env.h * (1 - sf["bottom"]) - t / 2
    rad = t / 2
    expr = "var p = time / thisComp.duration; [100 * Math.max(0, Math.min(1, p)), 100];"
    contents = [group("Bar", [rect([width, t], [width / 2, 0], rad), fill(_color(env, p))], position=[x0, y], anchor=[0, 0],
                      scale={"v": [100, 100], "expr": expr})]
    if p.get("track", True) not in (False, "false", "no"):
        contents.append(group("Track", [rect([width, t], [width / 2, 0], rad), fill(env.brand["text"], 25)], position=[x0, y]))
    return spec(str(p.get("name") or "Progress Bar"), contents, place=str(p.get("place") or "top"), in_point=0,
                out_point=rnd(env.duration, 4))


def p_badge(env: Env, p: dict) -> dict:
    r = num(p, "radius", "size", default=min(env.w, env.h) * 0.11)
    pts = int(num(p, "points", default=16))
    sf = env.safe(p.get("platform"))
    pos = point(p.get("position") or p.get("at"), env.comp)
    if pos is None:
        if env.bounds:
            rc = env.rect
            pos = [rc["left"] + rc["width"], rc["top"]]
        else:
            pos = [env.w * (1 - sf["right"]) - r, env.h * sf["top"] + r]
    t0 = env.start_time(p)
    pop = keys([(t0, [0, 0]), (t0 + 0.22, [115, 115]), (t0 + 0.38, [100, 100])], _ease(p)) if _anim(p) else [100, 100]
    c = [star(pts, r, r * num(p, "inner", default=0.84), [0, 0]), fill(_color(env, p))]
    if p.get("outline"):
        c.append(stroke(parse_color(p["outline"]), max(3.0, r * 0.05)))
    return spec(_name(env, p, "Badge"),
                [group("Badge", c, position=pos, scale=pop, rotation=num(p, "rotation", default=-8))],
                text=_text(env, p.get("text"), pos, r * 0.55, env.brand["text"], t0 + 0.12),
                **_layer_kw(env, p, "top", t0, with_target=bool(p.get("parent"))))


def p_button(env: Env, p: dict) -> dict:
    label = str(p.get("text") or p.get("label") or "Learn more")
    h = num(p, "height", default=min(env.w, env.h) * 0.075)
    w = num(p, "width", default=max(h * 3.0, len(label) * h * 0.42 + h * 1.4))
    sf = env.safe(p.get("platform"))
    pos = point(p.get("position") or p.get("at"), env.comp)
    if pos is None:
        if env.bounds:
            rc = env.rect
            pos = [rc["left"] + rc["width"] / 2, rc["top"] + rc["height"] + h]
        else:
            pos = [env.w / 2, env.h * (1 - sf["bottom"]) - h]
    rad = num(p, "roundness", "radius", default=h / 2)
    t0 = env.start_time(p)
    sc = keys([(t0, [85, 85]), (t0 + 0.3, [100, 100])], _ease(p)) if _anim(p) else [100, 100]
    op = keys([(t0, 0), (t0 + 0.3, 100)], _ease(p)) if _anim(p) else 100
    return spec(_name(env, p, "Button"), [group("Button", [rect([w, h], [0, 0], rad), fill(_color(env, p))], position=pos, scale=sc, opacity=op)],
                text=_text(env, label, pos, h * 0.42, env.brand["text"], t0), **_layer_kw(env, p, "top", t0, with_target=bool(p.get("parent"))))


def p_speech_bubble(env: Env, p: dict) -> dict:
    label = p.get("text")
    h = num(p, "height", default=min(env.w, env.h) * 0.12)
    w = num(p, "width", default=max(h * 2.4, len(str(label or "")) * h * 0.3 + h))
    tail = num(p, "tail", default=h * 0.35)
    rad = num(p, "roundness", "radius", default=min(env.brand["roundness"], h / 2))
    if env.bounds:
        rc = env.rect
        tip = [rc["left"] + rc["width"] / 2, rc["top"] - num(p, "gap", default=10)]
        cx, cy = tip[0], tip[1] - tail - h / 2
    else:
        cx, cy = point(p.get("position") or p.get("at"), env.comp) or [env.w / 2, env.h / 2]
        tip = [cx - w * 0.25, cy + h / 2 + tail]
    tx = max(-w / 2 + rad + 24, min(w / 2 - rad - 24, tip[0] - cx))                      # the tail root stays on the flat bottom edge
    tri = [[tx - 22, h / 2 - 1], [tip[0] - cx, tip[1] - cy], [tx + 22, h / 2 - 1]]
    t0 = env.start_time(p)
    sc = keys([(t0, [80, 80]), (t0 + 0.25, [100, 100])], _ease(p)) if _anim(p) else [100, 100]
    c = [rect([w, h], [0, 0], rad), path(tri, True), merge("add"), fill(_color(env, p))]
    return spec(_name(env, p, "Speech Bubble"), [group("Bubble", c, position=[cx, cy], scale=sc)],
                text=_text(env, label, [cx, cy], h * 0.34, [0.07, 0.07, 0.07], t0), **_layer_kw(env, p, "top", t0))


def p_stripes(env: Env, p: dict) -> dict:
    sw = num(p, "stripe_width", "size", default=60)
    pitch = num(p, "pitch", "spacing", default=sw * 2)
    diag = math.hypot(env.w, env.h)
    copies = int(math.ceil(diag / pitch)) + 2
    g = group("Stripes", [rect([sw, diag * 1.3], [0, 0]), fill(_color(env, p), num(p, "opacity", default=18)),
                          repeater(copies, position=[pitch, 0], offset=-copies / 2.0)],
              position=[env.w / 2, env.h / 2], rotation=num(p, "angle", "rotation", default=35))
    return spec(str(p.get("name") or "Stripes"), [g], place=str(p.get("place") or "bottom"), in_point=0, out_point=rnd(env.duration, 4))


def p_dots(env: Env, p: dict) -> dict:
    pitch = num(p, "pitch", "spacing", default=80)
    d = num(p, "size", "dot", default=10)
    cols, rows = int(env.w // pitch) + 1, int(env.h // pitch) + 1
    x0, y0 = (env.w - (cols - 1) * pitch) / 2, (env.h - (rows - 1) * pitch) / 2
    g = group("Dots", [ellipse([d, d]), fill(_color(env, p), num(p, "opacity", default=25)),
                       repeater(cols, position=[pitch, 0], name="Columns"), repeater(rows, position=[0, pitch], name="Rows")],
              position=[x0, y0])
    return spec(str(p.get("name") or "Dots"), [g], place=str(p.get("place") or "bottom"), in_point=0, out_point=rnd(env.duration, 4))


def _mark_center_size(env: Env, p: dict) -> tuple[list[float], float]:
    pos = point(p.get("position") or p.get("at"), env.comp)
    size = num(p, "size", default=None)
    if env.bounds:
        rc = env.rect
        pos = pos or [rc["left"] + rc["width"] / 2, rc["top"] + rc["height"] / 2]
        size = size or max(60.0, min(rc["height"] * 1.1, 260.0))
    return (pos or [env.w / 2, env.h / 2]), (size or min(env.w, env.h) * 0.14)


def p_check(env: Env, p: dict) -> dict:
    c, s = _mark_center_size(env, p)
    w = _width(env, p, max(6.0, s * 0.09))
    pts = [[-0.32 * s, 0.02 * s], [-0.08 * s, 0.28 * s], [0.36 * s, -0.26 * s]]
    t0, dur = env.start_time(p), _dur(p, 0.45)
    cc = [path(pts), stroke(_color(env, p, "success", SUCCESS), w, "round", "round")]
    if _anim(p):
        cc.append(trim(0, _draw_on(t0, dur, p)))
    return spec(_name(env, p, "Check Mark"), [group("Check", cc, position=c)], **_layer_kw(env, p, "top", t0))


def p_cross(env: Env, p: dict) -> dict:
    c, s = _mark_center_size(env, p)
    w = _width(env, p, max(6.0, s * 0.09))
    t0, dur = env.start_time(p), _dur(p, 0.4)
    col = _color(env, p, "error", ERROR)
    gs = []
    for i, pts in enumerate(([[-0.3 * s, -0.3 * s], [0.3 * s, 0.3 * s]], [[0.3 * s, -0.3 * s], [-0.3 * s, 0.3 * s]])):
        cc = [path(pts), stroke(col, w, "round", "round")]
        if _anim(p):
            cc.append(trim(0, _draw_on(t0 + i * dur * 0.45, dur * 0.55, p)))
        gs.append(group("Stroke %d" % (i + 1), cc, position=c))
    return spec(_name(env, p, "Cross"), gs, **_layer_kw(env, p, "top", t0))


def p_strike(env: Env, p: dict) -> dict:
    rc = env.rect
    w = _width(env, p, max(4.0, rc["height"] * 0.08))
    y = rc["top"] + rc["height"] * 0.52
    x1, x2 = rc["left"] - 6, rc["left"] + rc["width"] + 6
    t0, dur = env.start_time(p), _dur(p, 0.35)
    c = [path([[x1, y], [x2, y]]), stroke(_color(env, p, "error", ERROR), w, "round", "round")]
    if _anim(p):
        c.append(trim(0, _draw_on(t0, dur, p)))
    return spec(_name(env, p, "Strike"), [group("Strike", c)], **_layer_kw(env, p, "above", t0))


class Preset:
    def __init__(self, name, fn, label, target, aliases=(), doc=""):
        self.name, self.fn, self.label, self.target, self.aliases, self.doc = name, fn, label, target, tuple(aliases), doc


# target: True = needs one; None = optional (a named target is used, or the selection for the presets in SELECTION_AWARE); False = never
PRESETS: dict[str, Preset] = {x.name: x for x in (
    Preset("underline", p_underline, "underline", True, (), "straight draw-on line under the target"),
    Preset("hand_underline", p_hand_underline, "hand-drawn underline", True, ("handwritten underline", "sketchy underline", "hand drawn underline"),
           "wobbly pen-stroke underline"),
    Preset("circle", p_circle, "circle callout", True, ("circle callout", "ellipse", "oval", "callout", "ring"),
           "ellipse that draws on around the target"),
    Preset("box", p_box, "highlight box", True, ("highlight", "highlight box", "box highlight", "text box", "box behind", "highlighter"),
           "rectangle behind the target that follows it by expression"),
    Preset("arrow", p_arrow, "arrow", None, (), "line plus head that draws on, pointing at a layer or a position"),
    Preset("divider", p_divider, "line", None, ("line", "draw on line", "line divider", "draw-on line", "rule"), "draw-on line"),
    Preset("progress_bar", p_progress_bar, "progress bar", False, ("progress", "progressbar"), "bar that fills across the comp duration"),
    Preset("badge", p_badge, "badge", None, ("burst", "starburst", "sale badge", "sticker", "sale"), "many-point star with optional text"),
    Preset("button", p_button, "button", None, ("rounded button", "pill"), "rounded rectangle with a label"),
    Preset("speech_bubble", p_speech_bubble, "speech bubble", None, ("bubble", "speech", "callout bubble", "chat bubble"),
           "rounded box with a tail pointing at the target"),
    Preset("stripes", p_stripes, "stripes", False, ("stripe", "stripe pattern"), "repeater stripe background"),
    Preset("dots", p_dots, "dots", False, ("dot grid", "dots grid", "dot pattern", "polka"), "repeater dot grid background"),
    Preset("check", p_check, "check mark", None, ("checkmark", "check mark", "tick", "tick mark"), "check mark that draws on"),
    Preset("cross", p_cross, "cross", None, ("x", "x mark", "cross mark"), "cross that draws on"),
    Preset("strike", p_strike, "strike-through", True, ("strike through", "strikethrough", "cross out", "line through"),
           "line through the target, for a compare price"),
)}
SELECTION_AWARE = {"arrow", "check", "cross", "speech_bubble"}

MODIFY = {"thicker": "stroke_width", "thinner": "stroke_width", "color": "color", "colour": "color", "animate_out": "animate_out"}

_ALIAS_MAP: dict[str, str] = {}
for _p in PRESETS.values():
    _ALIAS_MAP[_p.name.replace("_", " ")] = _p.name
    for _a in _p.aliases:
        _ALIAS_MAP[_a.lower().replace("_", " ").replace("-", " ")] = _p.name


def canonical(name) -> str:
    n = " ".join(str(name or "").lower().replace("_", " ").replace("-", " ").split())
    if n in _ALIAS_MAP:
        return _ALIAS_MAP[n]
    raise SkillError(f"unknown shape {name!r}; try one of: " + ", ".join(sorted(PRESETS)))


# ================================================================ running

def _targets(ctx, preset: Preset, target, params: dict) -> list[dict]:
    """Resolved target layers ([] for a preset that works without one)."""
    if preset.target is False:
        return []
    if preset.target is None and not target:
        if params.get("at") or params.get("position") or params.get("to") or preset.name not in SELECTION_AWARE:
            return []
        if not any(l.get("selected") for l in ctx.snapshot().get("layers", [])):
            return []
        target = "this"
    from . import resolve as R
    return R.layers(ctx, target or "this")


def build_specs(ctx, preset_name, target=None, params=None) -> list[tuple[dict, dict | None]]:
    """[(spec, bounds)], one per target layer. Calls aeShapeBounds for each target; changes nothing."""
    name = canonical(preset_name)
    preset = PRESETS[name]
    p = dict(params or {})
    comp = ctx.comp()
    br = brand()
    layers = _targets(ctx, preset, target, p)
    if not layers:
        if preset.target is True:
            raise SkillError("which layer? select it or name it")
        return [(preset.fn(Env(br, comp), p), None)]
    out = []
    for lay in layers:
        t = float(comp.get("time") or 0)
        a, b = float(lay.get("inPoint", 0)), float(lay.get("outPoint", comp.get("duration") or 10))
        bounds = ctx.ae("aeShapeBounds", {"specJson": json.dumps({"layer": lay["index"], "time": t if a <= t <= b else a})}, timeout=20)
        out.append((preset.fn(Env(br, comp, bounds, lay), p), bounds))
    return out


def _shift_target(sp: dict, added: list[int]) -> None:
    """Targets were resolved before the first build; every layer added since pushes the layers below it down by one."""
    lay = sp.get("layer") or {}
    i = lay.get("target")
    if not isinstance(i, int):
        return
    for a in added:                                  # ascending final indexes: an added layer at or above i pushes it down
        if a <= i:
            i += 1
    lay["target"] = i


def make(ctx, preset, target=None, params=None) -> dict:
    """Build the preset's tree and run it in After Effects: one undo group per shape layer."""
    name = canonical(preset)
    results, warnings = [], []
    with ctx.group(f"Add {PRESETS[name].label}"):
        built = build_specs(ctx, name, target, params)
        for n, (sp, bounds) in enumerate(built):
            if bounds and bounds.get("rotated"):
                warnings.append(f"{bounds.get('name')} is rotated; the shape ignores rotation")
            r = ctx.change("aeShapeBuild", {"specJson": json.dumps(sp)}, undo_steps=1)
            if isinstance(r, dict):                # the layers just added push the later targets down: keep their indexes current
                added = sorted(int(r[k]) for k in ("layer", "text") if isinstance(r.get(k), int))
                for later_sp, _b in built[n + 1:]:
                    _shift_target(later_sp, added)
            results.append(r)
            warnings += list(r.get("warnings") or []) if isinstance(r, dict) else []
    return {"preset": name, "layers": results, "verified": all(isinstance(r, dict) and r.get("verified") for r in results),
            "warnings": warnings}


def modify(ctx, op, target=None, params=None) -> dict:
    p = dict(params or {})
    key = str(op).lower().replace(" ", "_")
    kind = MODIFY.get(key)
    if kind is None:
        raise SkillError(f"I can do thicker, thinner, color and animate_out on a shape, not {op!r}")
    from . import resolve as R
    rows = [r for r in R.layers(ctx, target or "this") if R.ltype(r) == "shape"]
    if not rows:
        raise SkillError("that works on shape layers; select the shape layer first")
    s: dict = {"op": kind, "layers": [r["index"] for r in rows]}
    if kind == "stroke_width":
        if num(p, "width", "stroke_width") is not None:
            s["width"] = num(p, "width", "stroke_width")
        else:
            f = abs(num(p, "factor", default=1.5)) or 1.5
            s["factor"] = round(1 / f if key == "thinner" and f > 1 else f, 4)
    elif kind == "color":
        s["color"] = parse_color(p.get("color") or p.get("colour"))
    else:
        s["start"] = num(p, "start", default=float((ctx.snapshot().get("comp") or {}).get("time") or 0))
        s["duration"] = _dur(p, 0.4)
    r = ctx.change("aeShapeModify", {"specJson": json.dumps(s)}, undo_steps=1)
    return {"op": kind, "layers": s["layers"], "result": r}


def probe(ctx) -> dict:
    """The capability table: which match names and calls this After Effects accepts (uses and removes a scratch layer)."""
    return ctx.change("aeShapeProbe", {}, undo_steps=1)


# ================================================================ the tool

@tool("ae_shape",
      "Draw a vector shape preset on a shape layer, one undo step. preset: underline, hand_underline, circle (callout), box "
      "(highlight behind text, follows the layer by expression), arrow (at a layer or position), divider (draw-on line), "
      "progress_bar (fills over the comp, safe-zone aware), badge (star burst, optional text), button, speech_bubble, stripes, "
      "dots, check, cross, strike (through a price). Or change the selected shape layers: preset thicker | thinner | color | "
      "animate_out. target is a layer phrase (default: the selection). Colour, stroke width and roundness come from "
      "~/.nimbus/brand.json unless given. Geometry uses the target's bounds at the current time; rotation and parents are ignored. "
      "preset probe reports which shape match names this After Effects accepts.",
      {"preset": "underline|hand_underline|circle|box|arrow|divider|progress_bar|badge|button|speech_bubble|stripes|dots|check|cross|strike"
                 "|thicker|thinner|color|animate_out|probe",
       "target": "layer phrase, default the selection",
       "params": "dict, optional: color (name or #hex), stroke_width, roundness, padding, gap, duration (draw-on seconds), start (seconds), "
                 "animate (bool), easing, parent (bool), place (above|below|top|bottom), text, position/at ('x,y', '50%,20%', 'top left'), "
                 "from (arrow tail: position or left|right|above|below), length, size, platform (safe zone), factor or width (thicker)"},
      keywords=["underline", "circle", "callout", "arrow", "highlight", "box", "progress bar", "badge", "burst", "sale", "button", "bubble",
                "strike", "check mark", "cross", "divider", "line", "draw on", "trim paths", "shape", "stripes", "dots", "thicker", "red"])
def shape_tool(ctx, preset, target=None, params=None):
    key = " ".join(str(preset or "").lower().replace("_", " ").split())
    if key == "probe":
        return probe(ctx)
    if key.replace(" ", "_") in MODIFY:
        return modify(ctx, key, target, params)
    return make(ctx, preset, target, params)


# ================================================================ phrases

_TGT = r"(?:this|these|it|that|{layer})"
_VERB = r"(?:(?:add|draw|put|make|create|give me)(?: me)?(?: an?| the| some)? )?"


def _say(r: dict, what: str, target: str | None = None) -> str:
    n = len(r["layers"])
    out = [f"Added {n} x {what}" if n > 1 else f"Added {what}" + (f" for {target}" if target else "")]
    if not r["verified"]:
        out.append("could not read it all back")
    if r["warnings"]:
        out.append("; ".join(r["warnings"][:2]))
    return ". ".join(out)


def _do(ctx, preset, t=None, **params):
    tgt = None if t in (None, "this", "these", "it", "that") else t
    return _say(make(ctx, preset, tgt, params), PRESETS[canonical(preset)].label, tgt)


@command("ae_shape_underline",
         rf"{_VERB}(?P<hand>hand[ -]?(?:drawn|written) |sketchy )?underline(?: (?:under|below|beneath|on|for|to))?(?: (?P<t>{_TGT}))?",
         examples=["underline this", "draw an underline under the title", "add a hand drawn underline under the title"], priority=1)
def cmd_underline(ctx, hand=None, t=None):
    return _do(ctx, "hand_underline" if hand else "underline", t)


@command("ae_shape_circle",
         rf"{_VERB}(?:circle|ellipse|oval)(?: callout)?(?: (?:around|on|over|at))?(?: (?P<t>{_TGT}))?",
         r"(?:isko|ise) (?:circle|gol|ghera) (?:karo|kar do|kardo|banao|kar de)",
         examples=["circle this", "circle callout on the product", "isko circle karo"], priority=1)
def cmd_circle(ctx, t=None):
    return _do(ctx, "circle", t)


@command("ae_shape_arrow",
         rf"{_VERB}arrow(?: pointing)?(?: (?:at|to|towards|on) (?P<t>{_TGT}))?",
         examples=["add an arrow pointing at the logo", "draw an arrow"], priority=1)
def cmd_arrow(ctx, t=None):
    return _do(ctx, "arrow", t)


@command("ae_shape_box",
         rf"{_VERB}(?:highlight box|box highlight|highlighter)(?: (?:behind|under|on|for))?(?: (?P<t>{_TGT}))?",
         rf"{_VERB}(?:box|rectangle|rect) (?:behind|under|beneath) (?P<t2>{_TGT})",
         r"highlight (?P<t3>this|it|that)",
         examples=["box behind the text", "highlight box", "highlight this"], priority=1)
def cmd_box(ctx, t=None, t2=None, t3=None):
    return _do(ctx, "box", t or t2 or t3)


@command("ae_shape_progress",
         rf"{_VERB}progress ?bar(?P<edge> (?:at|on) the (?:very )?bottom edge)?",
         examples=["add a progress bar"], priority=1)
def cmd_progress(ctx, edge=None):
    return _do(ctx, "progress_bar", None, edge=bool(edge))


@command("ae_shape_badge",
         rf"{_VERB}(?P<kind>sale |discount |new |hot |burst |starburst )?(?:badge|burst|starburst|sticker)",
         examples=["add a sale badge", "add a starburst"], priority=1)
def cmd_badge(ctx, kind=None):
    text = {"sale": "SALE", "new": "NEW", "hot": "HOT", "discount": "% OFF"}.get((kind or "").strip())
    return _do(ctx, "badge", None, text=text) if text else _do(ctx, "badge", None)


@command("ae_shape_divider",
         rf"{_VERB}(?:draw[ -]on line|draw on a line|line divider|divider(?: line)?|animated line)",
         examples=["draw on line", "add a divider"], priority=1)
def cmd_divider(ctx):
    return _do(ctx, "divider", None)


@command("ae_shape_button",
         r"(?:add|make|put|draw|create)(?: me)?(?: an?| the)? (?:(?P<label>(?!round|rounded|pill)[a-z]+(?: [a-z]+)?) )?(?:rounded |pill )?button",
         examples=["add a button", "add a subscribe button"], priority=1)
def cmd_button(ctx, label=None):
    return _do(ctx, "button", None, text=label.title()) if label else _do(ctx, "button", None)


@command("ae_shape_strike",
         rf"(?:strike ?through|strikethrough|cross out|line through)(?: (?P<t>{_TGT}))?",
         rf"strike (?P<t2>this|it|that|{{layer}}) out",
         examples=["strike through the old price", "strike through this"], priority=1)
def cmd_strike(ctx, t=None, t2=None):
    return _do(ctx, "strike", t or t2)


@command("ae_shape_check",
         rf"{_VERB}(?:check ?mark|tick(?: mark)?)(?: (?:on|at|over|next to|by) (?P<t>{_TGT}))?",
         examples=["add a check mark", "add a tick on the feature"], priority=1)
def cmd_check(ctx, t=None):
    return _do(ctx, "check", t)


@command("ae_shape_cross",
         rf"(?:add|draw|put|make)(?: an?| the)? (?:cross(?: mark)?|x mark)(?: (?:on|at|over|next to|by) (?P<t>{_TGT}))?",
         examples=["add a cross mark"], priority=1)
def cmd_cross(ctx, t=None):
    return _do(ctx, "cross", t)


_SHAPEY = r"(?:it|this|that|the line|the stroke|the outline|the underline|the arrow|the circle|the shape|the box|the border)"
_COLOR_WORDS = "|".join(sorted(COLORS, key=len, reverse=True))


@command("ae_shape_thicker",
         rf"make {_SHAPEY} (?:a bit |a little |much )?(?P<d>thicker|thinner|bolder|heavier|lighter|fatter|slimmer)",
         r"(?P<d2>thicken|thin) (?:the |this |it)?(?:line|stroke|outline|underline|arrow|circle|border)?",
         examples=["make the line thicker", "make the line thinner"], priority=-1)
def cmd_thicker(ctx, d=None, d2=None):
    thin = (d or d2 or "") in ("thinner", "lighter", "slimmer", "thin")
    r = modify(ctx, "thinner" if thin else "thicker", None, {})
    return f"Made the line {'thinner' if thin else 'thicker'} on {len(r['layers'])} shape layer(s)"


def _shape_selected(ctx) -> bool:
    from . import resolve as R
    return any(l.get("selected") and R.ltype(l) == "shape" for l in ctx.snapshot().get("layers", []))


def _defer(ctx):
    """"make it red" and "animate it out" are also text phrases (ae/text.py). With no shape layer selected, hand the sentence to
    the next command that matches it."""
    t = normalize(ctx.text or "")
    for c in core.COMMANDS:
        if c.module == __name__:
            continue
        for rx in c.patterns:
            m = rx.match(t)
            if m:
                return str(c.handler(ctx, **{k: v for k, v in m.groupdict().items() if v is not None}) or "Done")
    raise SkillError("select a shape layer first")


@command("ae_shape_recolor",
         rf"make {_SHAPEY} (?P<c>{_COLOR_WORDS})",
         examples=["make it red"], priority=7)
def cmd_recolor(ctx, c):
    if not _shape_selected(ctx):
        return _defer(ctx)
    r = modify(ctx, "color", None, {"color": c})
    return f"Made it {c} on {len(r['layers'])} shape layer(s)"


@command("ae_shape_out",
         rf"animate {_SHAPEY} out",
         rf"(?:draw|wipe) {_SHAPEY} off",
         examples=["animate it out"], priority=7)
def cmd_out(ctx):
    if not _shape_selected(ctx):
        return _defer(ctx)
    r = modify(ctx, "animate_out", None, {})
    return f"Animated {len(r['layers'])} shape layer(s) out from the playhead"
