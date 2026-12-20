"""After Effects easing math (pure, no I/O). Not a module with commands: ae/animate.py uses it.

AE temporal ease is (speed, influence) per side of a key. Influence is the handle length as a percent of the
segment (0.1..100). Speed is the slope at the key in value units per second. A CSS-style cubic-bezier(x1,y1,x2,y2)
maps onto them like this (avg = value change / duration, per dimension):

    outgoing:  influence = x1 * 100            speed = (y1 / x1) * avg
    incoming:  influence = (1 - x2) * 100      speed = ((1 - y2) / (1 - x2)) * avg

A "side" here is the part that does not depend on the values: {"influence": pct, "ratio": speed / avg}. The host
(animate.jsx) multiplies the ratio by the real average speed of each segment, so the same side works for any
property. Easy Ease is influence 33.33 with ratio 0 on both sides.

Array rules (AE throws otherwise): the ease array has one element per value dimension, EXCEPT spatial properties
(position, anchor point, ...) which take exactly ONE element holding the speed along the path (a magnitude).
Scale takes 2 (or 3 for a 3D layer).
"""
from __future__ import annotations

import math

INF_MIN = 0.1
INF_MAX = 100.0
EASY_INFLUENCE = 33.33
RATIO_CAP = 100.0           # a handle of ~0 influence with a slope y/x would be unbounded; AE gets a finite speed


def clamp_influence(x: float) -> float:
    return round(min(INF_MAX, max(INF_MIN, float(x))), 2)


def _ratio(y: float, x: float) -> float:
    """slope y/x of a handle, with the x=0 / x=1 edge (zero-length handle) kept finite."""
    if y == 0:
        return 0.0
    x = max(abs(x), INF_MIN / 100.0)
    r = y / x
    return round(max(-RATIO_CAP, min(RATIO_CAP, r)), 6)


def out_side(x1: float, y1: float) -> dict:
    """The outgoing side of the key at the START of a cubic-bezier(x1, y1, ., .)."""
    return {"influence": clamp_influence(x1 * 100), "ratio": _ratio(y1, x1)}


def in_side(x2: float, y2: float) -> dict:
    """The incoming side of the key at the END of a cubic-bezier(., ., x2, y2)."""
    return {"influence": clamp_influence((1 - x2) * 100), "ratio": _ratio(1 - y2, 1 - x2)}


def bezier_sides(b) -> tuple[dict, dict]:
    """cubic-bezier(x1,y1,x2,y2) -> (outgoing side of the first key, incoming side of the second)."""
    x1, y1, x2, y2 = (float(v) for v in b)
    if not (0 <= x1 <= 1 and 0 <= x2 <= 1):
        raise ValueError("bezier x values must be between 0 and 1")
    return out_side(x1, y1), in_side(x2, y2)


def speed(side: dict | None, avg: float) -> float:
    return round(side["ratio"] * avg, 6) + 0.0 if side else 0.0


def segment_avg(a, b, duration: float, spatial: bool = False) -> list[float]:
    """Average speed of a segment from value a to value b per dimension. Spatial: ONE element, the path length / time."""
    aa = list(a) if isinstance(a, (list, tuple)) else [a]
    bb = list(b) if isinstance(b, (list, tuple)) else [b]
    if duration <= 0:
        return [0.0] if spatial else [0.0] * len(aa)
    if spatial:
        return [math.sqrt(sum((y - x) ** 2 for x, y in zip(aa, bb))) / duration]
    return [(y - x) / duration for x, y in zip(aa, bb)]


def ease_for(side: dict | None, avg: list[float], length: int | None = None) -> list[dict]:
    """The KeyframeEase list for one side: [{"speed","influence"}] with `length` elements (default len(avg)).
    A shorter avg is padded with its last value, a longer one cut; length 1 on a multi-D avg is the spatial rule
    and takes avg[0]."""
    n = length if length is not None else len(avg)
    if n < 1:
        raise ValueError("ease array length must be at least 1")
    avg = list(avg) or [0.0]
    avg = (avg + [avg[-1]] * n)[:n]
    infl = clamp_influence(side["influence"]) if side else EASY_INFLUENCE
    return [{"speed": speed(side, v), "influence": infl} for v in avg]


def ease_length(value_type: str, dims: int = 1) -> int:
    """How many elements AE wants. value_type is the PropertyValueType name."""
    t = (value_type or "").upper()
    if "SPATIAL" in t:
        return 1
    if t in ("TWOD",):
        return 2
    if t in ("THREED",):
        return 3
    if t == "COLOR":
        return 4
    return 1 if dims <= 1 else dims


# ================================================================ presets

# Each segment kind gives the first key's outgoing handle and the second key's incoming handle.
SEGMENTS = {
    "easy": ((1 / 3, 0.0), (2 / 3, 1.0)),
    "fall": ((0.55, 0.085), (0.68, 0.53)),      # ease-in quad: accelerates into the hit
    "rise": ((0.215, 0.61), (0.355, 1.0)),      # ease-out cubic: leaves the hit fast, stops at the apex
}


def _sequence(points: list[tuple[float, float, str]]) -> list[dict]:
    """points = [(frac of the duration, value as a fraction of (b - a), kind of the segment that follows)]."""
    keys = [{"frac": f, "v": v, "in": None, "out": None} for f, v, _ in points]
    for i in range(len(points) - 1):
        (x1, y1), (x2, y2) = SEGMENTS[points[i][2]]
        keys[i]["out"] = out_side(x1, y1)
        keys[i + 1]["in"] = in_side(x2, y2)
    return keys


def overshoot_keys(amount: float = 0.1) -> list[dict]:
    """AE speed alone cannot leave the value range between two keys, so overshoot is a 3rd key past B (at 60% of the
    time, amount x the change beyond B) that settles back onto B. Every key is easy-eased (speed 0 at the peak)."""
    return _sequence([(0.0, 0.0, "easy"), (0.6, 1.0 + amount, "easy"), (1.0, 1.0, "easy")])


def bounce_keys() -> list[dict]:
    """A ball landing: falls to B, bounces back up 25% then 7%, settles. fall = accelerate, rise = decelerate."""
    return _sequence([(0.0, 0.0, "fall"), (0.5, 1.0, "rise"), (0.65, 0.75, "fall"), (0.8, 1.0, "rise"),
                      (0.9, 0.93, "fall"), (1.0, 1.0, "fall")])


def elastic_keys() -> list[dict]:
    """Damped springs around B: 125%, 90%, 107%, 98%, 100%."""
    return _sequence([(0.0, 0.0, "easy"), (0.3, 1.25, "easy"), (0.5, 0.9, "easy"), (0.68, 1.07, "easy"),
                      (0.84, 0.98, "easy"), (1.0, 1.0, "easy")])


# name -> {"b": (x1,y1,x2,y2)}                  a cubic-bezier on both sides
#         {"out": (x1,y1)|None, "in": (x2,y2)|None}   one side only (the other side is left as it is)
#         {"interp": "linear"|"hold"}
#         {"keys": callable}                    a generated key sequence
PRESETS: dict[str, dict] = {
    "easy ease": {"b": (1 / 3, 0.0, 2 / 3, 1.0)},
    "ease in": {"in": (2 / 3, 1.0), "out": None},
    "ease out": {"out": (1 / 3, 0.0), "in": None},
    "snappy": {"b": (0.2, 0.0, 0.0, 1.0)},
    "smooth": {"b": (0.4, 0.0, 0.2, 1.0)},
    "expo out": {"b": (0.16, 1.0, 0.3, 1.0)},
    "back": {"b": (0.34, 1.56, 0.64, 1.0), "keys": overshoot_keys},
    "bounce": {"b": (0.34, 1.56, 0.64, 1.0), "keys": bounce_keys},
    "elastic": {"b": (0.34, 1.56, 0.64, 1.0), "keys": elastic_keys},
    "linear": {"interp": "linear"},
    "hold": {"interp": "hold"},
}

ALIASES = {
    "easy": "easy ease", "ease": "easy ease", "easy ease in out": "easy ease", "ease in out": "easy ease",
    "ease in and out": "easy ease", "easeinout": "easy ease", "easy ease both": "easy ease",
    "easy ease in": "ease in", "easy ease out": "ease out", "ease-in": "ease in", "ease-out": "ease out",
    "snap": "snappy", "punchy": "snappy", "fast": "snappy", "quick": "snappy",
    "smoothly": "smooth", "soft": "smooth", "gentle": "smooth", "slow": "smooth",
    "expo": "expo out", "exponential": "expo out", "expo-out": "expo out", "ease out expo": "expo out",
    "overshoot": "back", "back out": "back", "ease out back": "back", "pop": "back", "springy": "elastic",
    "spring": "elastic", "bouncy": "bounce", "bounce in": "bounce", "bounce out": "bounce",
    "none": "linear", "straight": "linear", "constant": "linear", "freeze": "hold", "stop": "hold",
    "step": "hold", "stepped": "hold",
}


def canonical(name) -> str:
    n = " ".join(str(name or "easy ease").lower().replace("_", " ").split())
    n = ALIASES.get(n, n)
    if n not in PRESETS:
        raise ValueError(f"unknown ease {name!r}; try one of: " + ", ".join(sorted(PRESETS)))
    return n


def resolve(name=None, bezier=None, amount: float | None = None) -> dict:
    """A preset (or an explicit cubic-bezier) -> {"name","interp","out","in","keys"}.
    out / in are sides or None (None = leave that side alone). keys is a list for generated sequences, else None."""
    if bezier is not None:
        o, i = bezier_sides(bezier)
        return {"name": "bezier", "interp": "bezier", "out": o, "in": i, "keys": None}
    n = canonical(name)
    p = PRESETS[n]
    if "interp" in p:
        return {"name": n, "interp": p["interp"], "out": None, "in": None, "keys": None}
    if "keys" in p:
        keys = overshoot_keys(amount) if n == "back" and amount is not None else p["keys"]()
        o, i = bezier_sides(p["b"])
        return {"name": n, "interp": "bezier", "out": o, "in": i, "keys": keys}
    if "b" in p:
        o, i = bezier_sides(p["b"])
        return {"name": n, "interp": "bezier", "out": o, "in": i, "keys": None}
    return {"name": n, "interp": "bezier", "out": out_side(*p["out"]) if p.get("out") else None,
            "in": in_side(*p["in"]) if p.get("in") else None, "keys": None}


def two_key_sequence(r: dict) -> list[dict]:
    """The key list aeAnimate writes for a resolved preset: its generated sequence, or just A and B."""
    if r["keys"]:
        return r["keys"]
    return [{"frac": 0.0, "v": 0.0, "in": None, "out": r["out"]}, {"frac": 1.0, "v": 1.0, "in": r["in"], "out": None}]
