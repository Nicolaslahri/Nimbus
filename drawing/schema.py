"""Schema v2 for {"do":"draw"}: validation, defaults, and the upgrade of v1 (x, y, x2, y2, r, w, h in screenshot px).

normalize(action) -> (specs, errors). A spec is a plain dict with only known keys, every anchor in canonical form:
  {"n": 12} | {"mark": "m7"} | {"win": "active"} | {"text": "Save", "near": [x,y], "nth": 1} | {"px": [x,y], "wh": [w,h]}
"""
from __future__ import annotations

import re

from . import tokens

SHAPES = ("text", "arrow", "line", "circle", "ellipse", "box", "rbox", "underline", "highlight", "badge", "callout",
          "spotlight", "blur", "ink", "measure", "label")
NEEDS_TO = {"arrow", "line", "measure"}
NEEDS_TEXT = {"text", "label", "callout"}
NEEDS_AT = set(SHAPES) - {"text", "ink"}
ANIMATE = ("draw", "fade", "pop", "none")
FONTS = ("ui", "mono", "hand", "serif")
ANCHOR_KEYS = ("n", "mark", "win", "text", "px")
MAX_BATCH = 24
MAX_INK_POINTS = 600
DEFAULT_SECONDS = 30.0


class SchemaError(ValueError):
    pass


def _num(v, lo: float, hi: float, name: str, default=None):
    if v is None or v == "":
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise SchemaError(f"{name} must be a number") from None
    if f != f:
        raise SchemaError(f"{name} must be a number")
    return max(lo, min(hi, f))


def _pair(v, name: str) -> list[float]:
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        raise SchemaError(f"{name} must be [x, y]")
    try:
        return [float(v[0]), float(v[1])]
    except (TypeError, ValueError):
        raise SchemaError(f"{name} must be [x, y]") from None


def anchor_of(v, name: str = "at") -> dict:
    """Canonical anchor from what the model sent: a dict, an [x, y] pair, or a bare node id string like "m7"."""
    if isinstance(v, (list, tuple)):
        return {"px": _pair(v, name)}
    if isinstance(v, str):
        s = v.strip()
        if re.fullmatch(r"m\d+", s):
            return {"mark": s}
        if s in ("active", "window"):
            return {"win": "active"}
        raise SchemaError(f"{name}: give {{\"n\":..}}, {{\"mark\":..}}, {{\"text\":..}}, {{\"win\":..}} or {{\"px\":[x,y]}}")
    if not isinstance(v, dict):
        raise SchemaError(f"{name} must be an anchor object")
    a: dict = {}
    if "n" in v and v["n"] is not None:
        try:
            a["n"] = int(v["n"])
        except (TypeError, ValueError):
            raise SchemaError(f"{name}.n must be an element number") from None
    if v.get("mark"):
        a["mark"] = str(v["mark"])
    if v.get("win"):
        a["win"] = str(v["win"])
    if v.get("text"):
        a["text"] = str(v["text"])[:120]
        if v.get("near") is not None:
            a["near"] = _pair(v["near"], f"{name}.near")
        if v.get("nth") is not None:
            a["nth"] = max(1, int(_num(v["nth"], 1, 50, "nth", 1)))
    if v.get("px") is not None:
        a["px"] = _pair(v["px"], f"{name}.px")
        if v.get("wh") is not None:
            a["wh"] = _pair(v["wh"], f"{name}.wh")
    if v.get("rect") is not None and "px" not in a:  # [x, y, w, h] screenshot px
        r = v["rect"]
        if not isinstance(r, (list, tuple)) or len(r) != 4:
            raise SchemaError(f"{name}.rect must be [x, y, w, h]")
        a["px"], a["wh"] = [float(r[0]), float(r[1])], [float(r[2]), float(r[3])]
    if not any(k in a for k in ANCHOR_KEYS):
        raise SchemaError(f"{name}: no usable target (n, mark, text, win or px)")
    return a


def describe_anchor(a: dict) -> str:
    if "n" in a:
        return f"element n{a['n']}"
    if "mark" in a:
        return f"mark {a['mark']}"
    if "text" in a:
        return f"text \"{a['text']}\""
    if "win" in a:
        return f"window {a['win']}"
    if "px" in a:
        return f"px {a['px'][0]:.0f},{a['px'][1]:.0f}"
    return "?"


def upgrade_v1(a: dict) -> dict:
    """v1 fields -> v2 anchors. v1 shapes keep their meaning: circle r is a radius around x,y, box x,y is top-left."""
    b = dict(a)
    shape = b.get("shape", "text")
    has = lambda *ks: all(b.get(k) is not None for k in ks)  # noqa: E731
    if "at" not in b and has("x", "y"):
        if shape == "box" and has("w", "h"):
            b["at"] = {"px": [b["x"], b["y"]], "wh": [b["w"], b["h"]]}
        elif shape == "circle":
            r = float(b.get("r", 60))
            b["at"] = {"px": [b["x"], b["y"]], "wh": [0, 0]}
            b["radius_px"] = r
        else:
            b["at"] = {"px": [b["x"], b["y"]]}
    if "to" not in b and has("x2", "y2"):
        b["to"] = {"px": [b["x2"], b["y2"]]}
    if shape == "box" and "wh" not in b.get("at", {}) and has("w", "h") and "at" in b and isinstance(b["at"], dict):
        b["at"] = dict(b["at"], wh=[b["w"], b["h"]])
    if b.get("fill") is True:
        b["fill"] = 0.22
    elif b.get("fill") is False:
        b["fill"] = 0
    if shape == "text" and b.get("box") and "fill" not in b:
        b["fill"] = 0.96
    return b


def normalize_one(a: dict, defaults: dict | None = None) -> dict:
    a = upgrade_v1({**(defaults or {}), **a})
    shape = str(a.get("shape") or "text").lower()
    if shape == "clear":
        shape = "text"
    if shape not in SHAPES:
        raise SchemaError(f"unknown shape {shape!r}; use one of {', '.join(SHAPES)}")
    s: dict = {"shape": shape}
    if a.get("id") not in (None, ""):
        s["id"] = re.sub(r"[^\w.-]", "", str(a["id"]))[:24] or None
        if not s["id"]:
            del s["id"]
    if "at" in a and a["at"] not in (None, ""):
        s["at"] = anchor_of(a["at"], "at")
    if "to" in a and a["to"] not in (None, ""):
        s["to"] = anchor_of(a["to"], "to")
    if shape in NEEDS_AT and "at" not in s:
        raise SchemaError(f"{shape} needs a target: at:{{\"n\"|\"mark\"|\"text\"|\"win\"|\"px\"..}}")
    if shape in NEEDS_TO and "to" not in s:
        raise SchemaError(f"{shape} needs both at and to")
    if shape in NEEDS_TEXT and not str(a.get("text") or "").strip():
        raise SchemaError(f"{shape} needs text")
    if a.get("text") is not None:
        s["text"] = str(a["text"])[:400]
    if a.get("label"):
        s["label"] = str(a["label"])[:160]
    if a.get("color"):
        c = str(a["color"]).strip()
        if not tokens.valid_color(c):
            raise SchemaError(f"color {c!r}: use cyan violet amber danger ink dim or a #rrggbb hex")
        s["color"] = c.lower()
    w = _num(a.get("width"), 1, 40, "width")
    if w is not None:
        s["width"] = w
    sz = _num(a.get("size"), 8, 400, "size")
    if sz is not None:
        s["size"] = sz
    fill = _num(a.get("fill"), 0, 1, "fill")
    if fill is not None:
        s["fill"] = fill
    cv = _num(a.get("curve"), -1, 1, "curve")
    if cv is not None:
        s["curve"] = cv
    if a.get("font"):
        f = str(a["font"]).lower()
        if f not in FONTS:
            raise SchemaError(f"font must be one of {', '.join(FONTS)}")
        s["font"] = f
    if a.get("align") in ("left", "center"):
        s["align"] = a["align"]
    secs = _num(a.get("seconds"), 0, 3600, "seconds", None)
    if secs is not None:
        s["seconds"] = secs
    if a.get("group") not in (None, ""):
        s["group"] = re.sub(r"[^\w.-]", "", str(a["group"]))[:24]
    st = _num(a.get("step"), 1, 99, "step")
    if st is not None:
        s["step"] = int(st)
    if "step" in s and "group" not in s:
        s["group"] = "g"  # a lone step still needs somewhere to live
    if a.get("animate"):
        an = str(a["animate"]).lower()
        if an not in ANIMATE:
            raise SchemaError(f"animate must be one of {', '.join(ANIMATE)}")
        s["animate"] = an
    if "follow" in a:
        s["follow"] = bool(a["follow"])
    if a.get("num") is not None:
        s["num"] = int(_num(a["num"], 0, 99, "num", 1))
    for k in ("wavy", "pulse"):
        if a.get(k):
            s[k] = True
    if a.get("await") == "click":
        s["await"] = "click"
    if a.get("box") is not None and shape == "text":
        s["box"] = bool(a["box"])
    if a.get("radius_px") is not None:
        s["radius_px"] = float(a["radius_px"])
    elif shape in ("circle", "ellipse") and a.get("r") is not None and "at" in s and "px" in s["at"] and "wh" not in s["at"]:
        s["radius_px"] = float(a["r"])
    if shape == "ink":
        pts = a.get("points")
        if not isinstance(pts, (list, tuple)) or len(pts) < 2:
            raise SchemaError("ink needs points:[[x,y],...] (at least 2)")
        if len(pts) > MAX_INK_POINTS:
            step = len(pts) / MAX_INK_POINTS
            pts = [pts[int(i * step)] for i in range(MAX_INK_POINTS)]
        s["points"] = [_pair(p, "points[]") for p in pts]
        s.setdefault("at", {"px": s["points"][0]})
        if a.get("pressure"):
            s["pressure"] = [round(float(v), 3) for v in a["pressure"]][: len(s["points"])]
    if shape == "text" and "at" not in s and a.get("at") is None:
        pass  # centred on the screen by the layout step
    return s


def normalize(action: dict) -> tuple[list[dict], list[str]]:
    """A whole {"do":"draw"} action -> (specs, errors). One bad shape does not lose the others."""
    if not isinstance(action, dict):
        return [], ["draw action must be an object"]
    shapes = action.get("shapes")
    if shapes is None:
        items, defaults = [action], {}
    else:
        if not isinstance(shapes, list) or not shapes:
            return [], ["shapes must be a non-empty list"]
        if len(shapes) > MAX_BATCH:
            return [], [f"too many shapes ({len(shapes)}); at most {MAX_BATCH} per draw"]
        defaults = {k: action[k] for k in ("group", "seconds", "color", "animate", "follow") if k in action}
        items = [s for s in shapes if isinstance(s, dict)]
    specs, errs = [], []
    for i, it in enumerate(items):
        try:
            specs.append(normalize_one({k: v for k, v in it.items() if k not in ("do", "shapes")}, defaults))
        except (SchemaError, TypeError, KeyError) as e:
            errs.append(f"shape {i + 1}: {e}" if shapes is not None else str(e))
    return specs, errs


def apply_patch(spec: dict, patch: dict) -> dict:
    """draw_edit: patch fields over a stored spec. Special keys: scale (multiply size/width/padding), dx/dy (px move
    in layout points, for px anchors), bigger/smaller shortcuts."""
    p = dict(patch or {})
    scale = _num(p.pop("scale", None), 0.2, 5, "scale")
    if p.pop("bigger", False):
        scale = (scale or 1) * 1.4
    if p.pop("smaller", False):
        scale = (scale or 1) / 1.4
    dx, dy = _num(p.pop("dx", None), -5000, 5000, "dx", 0), _num(p.pop("dy", None), -5000, 5000, "dy", 0)
    for k in ("id", "shape", "group"):
        p.pop(k, None)
    merged = {**spec, **p}
    merged["shape"] = spec["shape"]
    merged["id"] = spec.get("id")
    new = normalize_one({k: v for k, v in merged.items() if v is not None})
    if scale:
        new["scale"] = round(float(spec.get("scale", 1)) * scale, 3)
    elif "scale" in spec:
        new["scale"] = spec["scale"]
    if dx or dy:
        new["shift"] = [float(spec.get("shift", [0, 0])[0]) + dx, float(spec.get("shift", [0, 0])[1]) + dy]
    elif "shift" in spec:
        new["shift"] = spec["shift"]
    return new
