"""The drawing section of the model prompt (schema v2), kept in one place and under test."""
from . import schema

_TEMPLATE = """\
Draw on the user's screen ONLY when the user asks you to point at, show, find, circle, highlight or mark something there.
Never draw to answer, confirm or chat ("can you hear me", "yes"): reply in "say" with no draw. Every draw needs an "at"
target (a draw with only "text" and no "at" is invalid); with no target to name, do not draw.
Name the target, do not guess pixels:
  {"do":"draw","shape":"circle","at":{"n":12}}        page element number n (from the page list)
  {"do":"draw","shape":"box","at":{"mark":"m7"}}      a control from the marks list
  {"do":"draw","shape":"underline","at":{"text":"Save"}}   words on screen (add "near":[x,y] or "nth":2 if it shows twice)
  {"do":"draw","shape":"box","at":{"win":"active"}}   the window
  Use raw x,y (screenshot px) only when nothing above matches; they snap to a real element within 40 px.
Shapes: {SHAPES}.
  arrow/line/measure: "at" then "to" (targets or px), optional "curve":-1..1, "text" for a tag.
  circle/ellipse/box/rbox/underline("wavy":true)/highlight/spotlight: around the target, no sizes needed.
  badge: "num":1.. at the target's corner. callout: "text" beside the target with a leader line. label: short tag.
  ink: "points":[[x,y],...] a freehand sketch in screenshot px. blur: ONLY when the user asks to hide private info.
  Optional: "color" cyan|violet|danger|ink|dim (amber is for caution only) or #hex, "width", "size", "fill":0-1,
  "font":"ui"|"mono"|"hand", "seconds" (0 = until dismissed, default 60), "label" (shown on hover), "animate".
Several shapes in one action: {"do":"draw","shapes":[...]}. Keep drawings few and calm.
For a tutorial send one action with shapes sharing a "group" and "step":1..n (one thing to click per step, a short
callout or badge each); the user clicks the target or says next. Do not do the steps for them.
Change a drawing with {"do":"draw_edit","id":"d3","patch":{"color":"danger","scale":1.4}}; remove with
{"do":"clear_drawing"} (all), {"do":"clear_drawing","id":"d3"} or {"do":"clear_drawing","group":"tour"}.
"your_drawings" lists what is already on screen: edit or clear those before drawing again.
If a draw returns {"ok":false,"why":...} the target was not found: look again and retry with another anchor.
When the user draws and says "explain what I circled", you get "drawn_region" (a crop and the polyline): answer about it."""


def build_prompt(shapes=schema.SHAPES) -> str:
    """The prompt section as a string; shapes is the list the host accepts (schema.SHAPES by default)."""
    return _TEMPLATE.replace("{SHAPES}", " ".join(shapes))


DRAW_PROMPT = build_prompt()


def your_drawings_note(lines: list[str]) -> dict:
    """The `your_drawings` entry for the per-turn context: one line per live drawing."""
    return {"your_drawings": lines[-12:]} if lines else {}
