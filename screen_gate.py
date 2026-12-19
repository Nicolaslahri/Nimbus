"""Screenshot gating, the draw-step label, and the silent drawing clear. Pure helpers, no imports from nimbusd.

A screenshot costs 40-360 ms plus a bigger model request, so it is only taken when the request is about what is on
screen. needs_screen() answers "do I need a picture this turn?"; when unsure it says yes."""
from __future__ import annotations

import re
import time

# Device state the OS can answer or change without looking at anything.
STATE_RX = re.compile(
    r"\b(?:volume|loud(?:er)?|quieter|mute|unmute|brightness|dim(?:mer)?|battery|wi-?fi|bluetooth|airplane|night light|"
    r"do not disturb|dnd|power (?:profile|mode|saver)|timer|alarm|reminder|clipboard|awaaz|volume)\b", re.I)
# Words that point at something visible: the request is about the screen after all.
VISUAL_RX = re.compile(
    r"\b(?:screen|screenshot|page|window|tab|click|tap|see|look|show me|where|point|highlight|circle|underline|this|that|"
    r"these|those|here|there|image|picture|photo|video|app|icon|button|menu|popup|pop-up|read|describe|drag|type|"
    r"scroll|open|play|pause)\b", re.I)
# Results of steps that change nothing on screen: the next turn does not need a new picture of it.
NONVISUAL_RESULT = re.compile(r"^(?:Volume|Play / pause|Pause|Play|Next|Previous|Remember|Learned|Run |Set |Check )", re.I)


def system_state_request(text: str) -> bool:
    return bool(STATE_RX.search(text)) and not VISUAL_RX.search(text)


def needs_screen(text: str, turn: int = 0, results: list[str] | None = None) -> bool:
    """True when the model should be sent a fresh screenshot this turn."""
    if not system_state_request(text):
        return True
    if turn == 0:
        return False
    res = results or []
    if not res:
        return True                      # nothing known about the last turn: look
    if any("FAILED" in r or "said no" in r for r in res):
        return True                      # something went wrong: the picture is how it finds out what
    return not all(NONVISUAL_RESULT.match(r) for r in res)


_VERB = {"circle": "Circle", "ellipse": "Circle", "arrow": "Point at", "box": "Box", "rbox": "Box",
         "underline": "Underline", "highlight": "Highlight", "badge": "Mark", "spotlight": "Spotlight",
         "blur": "Blur", "label": "Label", "callout": "Note"}


def _anchor_name(at) -> str:
    if isinstance(at, str):
        return at.strip()
    if isinstance(at, dict):
        return str(at.get("text") or at.get("label") or "").strip()
    return ""


def draw_label(a: dict) -> str:
    """The step label of a draw action. Never empty and never `Draw “”`."""
    shapes = a.get("shapes")
    first = shapes[0] if isinstance(shapes, list) and shapes and isinstance(shapes[0], dict) else a
    shape = str(first.get("shape") or a.get("shape") or "text")
    name = str(first.get("text") or first.get("label") or a.get("label") or "").strip()
    target = _anchor_name(first.get("at") or a.get("at"))
    extra = f" +{len(shapes) - 1}" if isinstance(shapes, list) and len(shapes) > 1 else ""
    if shape == "text":
        return (f"Draw “{name}”" if name else f"Write on screen" if not target else f"Write near {target}") + extra
    verb = _VERB.get(shape, shape.capitalize())
    what = name or target
    return (f"{verb} {what}" if what else (verb if shape in _VERB else f"Draw {shape}")) + extra


def silent_clear(daemon) -> bool:
    """Wipe our own drawings without a visible step, and only when something is on screen."""
    if time.time() >= getattr(daemon, "overlay_until", 0.0):
        return False
    try:
        daemon.draw.clear({})
    finally:
        daemon.overlay_until, daemon.overlay = 0.0, []
    return True
