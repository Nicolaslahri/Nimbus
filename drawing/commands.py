"""Voice / text commands about drawings, mapped onto the engine's actions.

intents.py decides what a phrase means; this module turns that into the same action dicts the model uses
(`clear_drawing`, `draw_step`, `draw_edit`) and can run them through the DrawEngine's public API:

    "clear drawings" / "clear the annotations"   -> clear_drawing
    "clear it" / "remove the arrow"              -> clear_drawing {id} (needs the store to find the drawing)
    "next" / "back" / "step 3" / "start over"    -> draw_step
    "draw that again bigger" / "move it left"    -> draw_edit {patch}
    "let me draw"                                -> pen_start

`parse` is pure (no engine). `run(engine, text)` parses with the live store and executes.
"""
from __future__ import annotations

import re

from . import intents
from .intents import Intent

SHIFT = intents.SHIFT
COLORS = intents.COLORS
DEFAULT_WIDTH = 4.0
MIN_W, MAX_W = 1.5, 14.0
_BACKDROP = ("badge", "spotlight", "blur")     # a "make it bigger" means the main shape, not its number or dim


def wants_circled(text: str) -> bool:
    """'explain what I circled': the ask that goes with the region the user drew."""
    return intents.wants_circled(text)


def target(store) -> "object | None":
    """The drawing an edit like 'make it bigger' refers to: the newest one on screen, preferring a real shape over
    its badge / spotlight / blur companions."""
    vis = store.visible() if store is not None else []
    if not vis:
        return None
    main = [d for d in vis if d.shape not in _BACKDROP]
    return (main or vis)[-1]


def _edit(patch: dict, d=None) -> dict:
    a = {"do": "draw_edit", "patch": patch}
    if d is not None:
        a["id"] = d.id
    return a


def _clear_action(i: Intent, store) -> dict:
    if i.kind == intents.CLEAR_LAST:
        d = target(store)
        if d is None:
            return {"do": "clear_drawing", "last": True}
        return {"do": "clear_drawing", "group": d.group} if (d.group and d.step) else {"do": "clear_drawing", "id": d.id}
    if i.kind == intents.CLEAR_SHAPE:
        if store is None:
            return {"do": "clear_drawing", "shape": i.word}
        ids = [d.id for d in store.all() if d.shape == i.word]
        if not ids:
            return {"do": "noop", "why": f"no {i.word} on screen"}
        return {"do": "clear_drawing", "id": ids[-1], "ids": ids, "shape": i.word}
    return {"do": "clear_drawing"}


def parse(text: str, drawing_open: bool = False, tutorial_open: bool | None = None, pen_open: bool = False,
          store=None) -> dict | None:
    """The drawing action a phrase means, or None. Actions: clear_drawing, draw_step, draw_edit, pen_start, pen_done.
    With a `store`, "it/that" and shape words resolve to real drawing ids; without one, draw_edit means "the newest"."""
    i = intents.match(text, drawing_open, tutorial_open, pen_open)
    if i is None:
        return None
    k = i.kind
    if k in (intents.CLEAR_ALL, intents.CLEAR_LAST, intents.CLEAR_SHAPE):
        return _clear_action(i, store)
    if k == intents.CLEAR_TUTORIAL:
        return {"do": "clear_drawing", "tutorial": True}
    if k == intents.NEXT:
        return {"do": "draw_step", "dir": 1}
    if k == intents.BACK:
        return {"do": "draw_step", "dir": -1}
    if k == intents.GOTO:
        return {"do": "draw_step", "step": int(i.value)}
    if k == intents.RESTART:
        return {"do": "draw_step", "step": 1}
    d = target(store)
    if k == intents.SCALE:
        return _edit({"scale": i.value}, d)
    if k == intents.WIDTH:
        w = float(d.spec.get("width") or DEFAULT_WIDTH) if d is not None else 0.0
        if w:
            w = min(MAX_W, w * 1.6) if i.word == "thicker" else max(MIN_W, w / 1.6)
        return _edit({"width": round(w, 1) if w else i.value}, d)
    if k == intents.COLOR:
        return _edit({"color": i.word}, d)
    if k == intents.MOVE:
        return _edit({"dx": i.dx, "dy": i.dy}, d)
    if k == intents.AGAIN:
        return _edit({}, d)
    if k == intents.PEN_START:
        return {"do": "pen_start"}
    if k == intents.PEN_DONE:
        return {"do": "pen_done"}
    return None


def run(engine, text: str) -> dict | None:
    """Parse and execute a phrase against a DrawEngine. Returns the result dict, or None if the phrase is not ours
    (so the caller sends it on to the model / other commands)."""
    store = engine.store
    group = engine.tutorial.active_group()
    a = parse(text, drawing_open=bool(store.items), tutorial_open=bool(group), pen_open=engine.pen is not None, store=store)
    if a is None:
        return None
    do = a["do"]
    if do == "noop":
        return {"do": do, "ok": False, "why": a["why"]}
    if do == "clear_drawing":
        if a.get("tutorial"):
            return {"do": do, **engine.clear({"group": group} if group else {})}
        if a.get("ids") and len(a["ids"]) > 1:
            gone: list[str] = []
            for i in a["ids"]:
                gone += engine.clear({"id": i}).get("cleared", [])
            return {"do": do, "ok": True, "cleared": gone}
        return {"do": do, **engine.clear({k: a[k] for k in ("id", "group") if k in a})}
    if do == "draw_step":
        if "step" in a:
            if not group:
                return {"do": do, "ok": False, "why": "no tutorial on screen"}
            r = engine.cmd({"cmd": "draw_step", "group": group, "step": a["step"]}) or {"ok": False}
            for d in engine.tutorial.at_step(group, engine.tutorial.current(group)):   # the page may have moved on
                engine.edit({"id": d.id, "patch": {}})
            return {"do": do, "group": group, "step": engine.tutorial.current(group), **r}
        return {"do": do, **engine.step(a["dir"], group)}
    if do == "draw_edit":
        return {"do": do, **engine.edit(a)}
    if do == "pen_start":
        return {"do": do, **engine.pen_start()}
    if do == "pen_done":
        if engine.pen is None:
            return {"do": do, "ok": False, "why": "pen is not on"}
        engine.emit("draw2", {"op": "pen_finish"})     # the overlay answers with ink_done and its strokes
        return {"do": do, "ok": True}
    return None


_ASKS_TO_DRAW = re.compile(
    r"\b(?:draw|circle|circled|highlight|underline|outline|box|arrow|annotate|spotlight|sketch|mark|ring)\b|"
    r"\bpoint\s+(?:to|at|out)\b|\bshow\s+me\s+where\b", re.I)


def asks_to_draw(text: str) -> bool:
    """True when the user's own words ask for something to be drawn / highlighted / pointed at. A draw the model adds to a
    plain answer ('Can you hear me?') is decoration: if it has no target it is dropped, not a failed task."""
    return bool(_ASKS_TO_DRAW.search(text or ""))
