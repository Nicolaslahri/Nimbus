"""What is open and selected in After Effects: one round trip (aeSnapshot), one short sentence back.

  "what comp is this" / "what is selected" / "which layer is selected" / "list layers" / "how long is this comp" /
  "what time am i at" / "kaunsa layer selected hai"; tool ae_state for the AI.
"""
from __future__ import annotations

from .core import SkillError, command, fmt_secs, tool


def _comp(ctx, light: bool = True) -> tuple[dict, dict]:
    snap = ctx.snapshot(light=light)
    c = snap.get("comp")
    if not c:
        if snap.get("activeKind") == "footage":
            raise SkillError("a footage item is active, open a composition")
        if (snap.get("projectSelection") or 0) > 1:
            raise SkillError("several project items are selected, click one composition")
        raise SkillError("no composition is open")
    return snap, c


def _fps(c: dict) -> float:
    return float(c.get("fps") or c.get("frameRate") or 30)


def _num(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _label(layer: dict) -> str:
    return f"{layer['index']} {layer['name']}"


def _selected_layers(snap: dict) -> list[dict]:
    sel = set(snap.get("selection") or [])
    return [dict(l) for l in snap.get("layers") or [] if l.get("selected") or l.get("index") in sel]


def _layer_sentence(snap: dict) -> str:
    sel = _selected_layers(snap)
    if not sel:
        return "No layer is selected"
    if len(sel) == 1:
        l = sel[0]
        return f"Layer {l['index']}: {l['name']} ({l['type']})"
    head = ", ".join(_label(l) for l in sel[:5])
    more = f" and {len(sel) - 5} more" if len(sel) > 5 else ""
    return f"{len(sel)} layers selected: {head}{more}"


def _prop_sentence(snap: dict) -> str | None:
    props = [p for p in snap.get("selectedProperties") or [] if not p.get("isGroup")]
    if not props:
        return None
    by_layer = {p.get("layer") for p in props if p.get("layer") is not None}
    if not by_layer:
        by_layer = {"?"}
    names = ", ".join(dict.fromkeys(p["name"] for p in props[:6]))
    keys = sum(len(p.get("selectedKeys") or []) for p in props)
    tail = f", {keys} key{'s' if keys != 1 else ''} selected" if keys else ""
    where = f"on {len(by_layer)} layers" if len(by_layer) > 1 else f"on layer {next(iter(by_layer))}"
    return f"{len(props)} propert{'ies' if len(props) != 1 else 'y'} selected {where}: {names}{tail}"


def comp_sentence(snap: dict, c: dict) -> str:
    proj = (snap.get("project") or {}).get("name")
    where = f" in {proj}" if proj else ""
    return f"{c['name']}, {c['width']}x{c['height']} at {_num(_fps(c))} fps, {fmt_secs(c['duration'])}{where}"


@command("ae_what_comp", r"what(?:'s| is) (?:this|the|my|the current|the active|the open) comp(?:osition)?(?: name| called)?",
         r"which comp(?:osition)?(?: is (?:this|open|active|selected))?", r"what comp(?:osition)? (?:is this|is open|am i (?:in|on))",
         examples=["what comp is this", "which comp is open"])
def what_comp(ctx):
    snap, c = _comp(ctx)
    return comp_sentence(snap, c) + "."


@command("ae_what_selected", r"what(?:'s| is| do i have| have i got| have i) selected(?: right now)?",
         r"show (?:me )?(?:the )?selection", examples=["what is selected"])
def what_selected(ctx):
    snap, c = _comp(ctx)
    props = _prop_sentence(snap)
    sel = _selected_layers(snap)
    if props:
        return props + "."
    if sel:
        return _layer_sentence(snap) + "."
    return f"Nothing is selected in {c['name']}."


@command("ae_which_layer", r"(?:which|what) layers? (?:is|are) selected", r"which layer(?: am i on)?", r"(?:kaun ?sa|konsa|kon sa) layers? (?:selected|select) (?:hai|he|h)",
         r"(?:kaun ?sa|konsa|kon sa) layers? (?:hai|he|h)",
         examples=["which layer is selected", "kaunsa layer selected hai"])
def which_layer(ctx):
    snap, _ = _comp(ctx)
    return _layer_sentence(snap) + "."


@command("ae_list_layers", r"(?:list|show|read)(?: me)?(?: out)? (?:the |all |all the |my )?layers", r"what layers (?:are there|do i have|are in (?:this|the) comp)(?: in (?:this|the) comp)?",
         examples=["list layers"])
def list_layers(ctx):
    snap, c = _comp(ctx, light=True)
    layers = snap.get("layers") or []
    if not layers:
        return f"{c['name']} has no layers."
    total = c.get("numLayers") or len(layers)
    head = ", ".join(_label(l) for l in layers[:12])
    more = f", and {total - 12} more" if total > 12 else ""
    return f"{total} layer{'s' if total != 1 else ''}: {head}{more}."


@command("ae_comp_length", r"how long is (?:this|the|my) comp(?:osition)?", r"what(?:'s| is) the (?:comp(?:osition)? )?(?:duration|length)(?: of (?:this|the) comp(?:osition)?)?",
         r"how long (?:is it|does (?:this|the) comp(?:osition)? run)", examples=["how long is this comp"])
def comp_length(ctx):
    _, c = _comp(ctx)
    f = _fps(c)
    return f"{fmt_secs(c['duration'])}, {int(round(c['duration'] * f))} frames at {_num(f)} fps."


@command("ae_now_time", r"what time am i at", r"what(?:'s| is) the (?:current )?time", r"where(?:'s| is) the (?:playhead|cti|current time(?: indicator)?)",
         r"what(?:'s| is) the (?:playhead|cti) at", r"what frame am i (?:on|at)", examples=["what time am i at"])
def now_time(ctx):
    _, c = _comp(ctx)
    f = _fps(c)
    shown = int(round((c["time"] + (c.get("displayStartTime") or 0)) * f))     # the frame number the timeline shows
    return f"{fmt_secs(c['time'])}, frame {shown} at {_num(f)} fps."


@tool("ae_state", "Read the open After Effects project: comp (name, size, fps, duration, current time), selected layers and "
      "properties, or the layer list. One round trip.",
      {"what": "comp|selection|layers|all (default comp)", "light": "bool, skip per-layer extras (default true except layers/all)"},
      keywords=["comp", "composition", "selected", "selection", "layers", "playhead", "time", "duration", "fps", "project", "state", "active"])
def state_tool(ctx, what: str = "comp", light=None):
    what = (what or "comp").lower()
    if what not in ("comp", "selection", "layers", "all"):
        raise SkillError("what must be comp, selection, layers or all")
    want_light = (what in ("comp", "selection")) if light is None else bool(light)
    snap = ctx.snapshot(light=want_light)
    c = snap.get("comp")
    out: dict = {"project": snap.get("project"), "comp": c, "summary": None}
    if not c:
        out["summary"] = ("a footage item is active, not a comp" if snap.get("activeKind") == "footage" else
                          "several project items are selected, click one composition" if (snap.get("projectSelection") or 0) > 1
                          else "no composition is open")
        out["activeKind"] = snap.get("activeKind")
        return out
    out["summary"] = comp_sentence(snap, c)
    if what in ("selection", "all", "comp"):
        out["selection"] = [{"index": l["index"], "name": l["name"], "type": l["type"]} for l in _selected_layers(snap)]
        out["selectedProperties"] = snap.get("selectedProperties") or []
    if what in ("layers", "all"):
        out["layers"] = snap.get("layers") or []
        out["more"] = bool(snap.get("more"))
    return out
