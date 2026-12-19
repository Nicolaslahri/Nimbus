"""v1 -> v2 mapping. v1 drawings used raw screenshot pixels (x, y, x2, y2, r, w, h) and `clear`; they become v2 px
anchors so the engine can snap them to a real element. Pure functions, no imports from schema (schema imports us)."""
from __future__ import annotations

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


def v1_clear(action: dict) -> dict:
    """Old clears ({"do":"draw","shape":"clear"} or {"do":"draw","clear":true}) -> a clear_drawing action."""
    if not isinstance(action, dict):
        return {"do": "clear_drawing"}
    out = {"do": "clear_drawing"}
    for k in ("id", "group"):
        if action.get(k):
            out[k] = action[k]
    return out


def is_v1_clear(action: dict) -> bool:
    return isinstance(action, dict) and (str(action.get("shape", "")).lower() == "clear" or action.get("clear") is True)
