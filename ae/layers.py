"""Layer rigging and timing in After Effects (A07): nulls, parenting, adjustment layers, solids, precomps, duplicate,
rename, reorder, switches, trim/split, sequence, stagger, align/distribute, fit to comp, centre anchor.

  "parent these to a null" / "add a null" / "parent this to the logo" / "unparent" / "add an adjustment layer" /
  "new solid black" / "precompose these as hero" / "duplicate this" / "rename this to title" / "move this to the top" /
  "solo this" / "hide this" / "lock this" / "turn on motion blur" / "make it 3d" / "trim to here" / "split here" /
  "sequence layers" / "stagger by 3 frames" / "align left" / "centre this" / "distribute horizontally" / "fit to comp" /
  "centre the anchor point" / "in sab ko null se parent karo"; tools ae_layers_rig and ae_layers_timing for the AI.

Targets are resolved HERE (ae.resolve when it exists, else the selection / "layer 3" / name) and sent to the host as
1-based indexes; every host call (host/nimbus/layers.jsx) is one undo group and one round trip.
"""
from __future__ import annotations

import random
import re

from .core import SkillError, command, fmt_secs, tool

try:                                                  # A03; guarded so this module loads before resolve.py exists
    from . import resolve as _resolve
except Exception:  # noqa: BLE001
    _resolve = None

SELF = r"(?:this|these|them|it|selected(?: layers?)?|the selected layers?|layer \d+)"
_SELF_WORDS = {"this", "these", "them", "it", "that", "those", "selected", "selection", "the selection", "selected layer",
               "selected layers", "the selected layer", "the selected layers", "this layer", "these layers", "this one", "ye",
               "yeh", "isko", "inko", "sab", "sabko", "sab ko", "in sab ko", "all selected", "everything selected"}


# ================================================================ target resolution

def _clean(phrase: str) -> str:
    p = re.sub(r"^(?:the|a|an|my)\s+", "", str(phrase).strip().lower())
    return re.sub(r"\s+layers?$", "", p).strip(" '\"")


def _layers(ctx) -> list[dict]:
    return ctx.snapshot().get("layers") or []


def _selection(ctx) -> list[dict]:
    snap = ctx.snapshot()
    sel = set(snap.get("selection") or [])
    return [l for l in snap.get("layers") or [] if l.get("selected") or l.get("index") in sel]


def _lookup(ctx, phrase) -> list[dict]:
    """Layers for a phrase: selection words, 'layer 3', an index, a name (exact, then contains)."""
    if isinstance(phrase, int) or (isinstance(phrase, str) and phrase.strip().isdigit()):
        n = int(phrase)
        hit = [l for l in _layers(ctx) if l["index"] == n]
        if not hit:
            raise SkillError(f"there is no layer {n}")
        return hit
    p = _clean(phrase)
    m = re.fullmatch(r"layer (\d+)", p)
    if m:
        return _lookup(ctx, int(m.group(1)))
    if _resolve is not None and hasattr(_resolve, "layers"):
        return list(_resolve.layers(ctx, str(phrase)))
    ls = _layers(ctx)
    exact = [l for l in ls if str(l.get("name", "")).lower() == p]
    if exact:
        return exact[:1] if len(exact) == 1 else exact
    part = [l for l in ls if p and p in str(l.get("name", "")).lower()]
    if len(part) == 1:
        return part
    if len(part) > 1:
        raise SkillError("which one: " + ", ".join(f"{l['index']} {l['name']}" for l in part[:6]))
    raise SkillError(f"no layer called {phrase!r}")


def _pick(ctx, who=None, *, need: int = 1, what: str = "layers") -> list[dict]:
    """The layers a request means: None / 'this' / 'these' = the selection; a list of indexes or names; a phrase."""
    if who is None or (isinstance(who, str) and _clean(who) in _SELF_WORDS) or (isinstance(who, (list, tuple)) and not who):
        out = _selection(ctx)
        if not out:
            raise SkillError(f"select the {what} first")
    elif isinstance(who, (list, tuple)):
        out, seen = [], set()
        for w in who:
            for l in _lookup(ctx, w):
                if l["index"] not in seen:
                    seen.add(l["index"])
                    out.append(l)
    else:
        out = _lookup(ctx, who)
    out = sorted(out, key=lambda l: l["index"])
    if len(out) < need:
        raise SkillError(f"select {need} or more {what} first" if need > 1 else f"select the {what} first")
    return out


def _idx(layers: list[dict]) -> list[int]:
    return [l["index"] for l in layers]


def _label(layers: list[dict]) -> str:
    if len(layers) == 1:
        return f"layer {layers[0]['index']} ({layers[0]['name']})"
    return f"{len(layers)} layers"


def _plural(n: int, word: str = "layer") -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _original_case(ctx, text: str) -> str:
    """normalize() lowercases; take the user's own spelling back from the raw request when it is there."""
    raw = getattr(ctx, "text", "") or ""
    i = raw.lower().find(text.lower())
    return raw[i:i + len(text)] if i >= 0 and text else text


def _run(ctx, fn: str, args: dict, timeout: float = 30.0):
    r = ctx.change(fn, args, timeout=timeout)
    if isinstance(r, dict) and r.get("verified") is False:
        raise SkillError(f"{fn[2:].lower()} did not take effect in After Effects; check the layers and try again")
    return r


# ================================================================ colours and blend modes

COLORS = {
    "black": (0, 0, 0), "white": (1, 1, 1), "red": (1, 0, 0), "green": (0, 0.6, 0), "blue": (0, 0, 1), "yellow": (1, 1, 0),
    "orange": (1, 0.5, 0), "purple": (0.5, 0, 0.5), "pink": (1, 0.4, 0.7), "cyan": (0, 1, 1), "magenta": (1, 0, 1),
    "grey": (0.5, 0.5, 0.5), "gray": (0.5, 0.5, 0.5), "dark grey": (0.2, 0.2, 0.2), "dark gray": (0.2, 0.2, 0.2),
    "light grey": (0.8, 0.8, 0.8), "light gray": (0.8, 0.8, 0.8), "brown": (0.4, 0.2, 0.05), "navy": (0, 0, 0.5),
    "teal": (0, 0.5, 0.5), "gold": (1, 0.84, 0), "lime": (0.5, 1, 0),
}


def parse_color(text) -> tuple[float, float, float]:
    """'black', 'dark grey', '#ff8800', '#f80', [r, g, b] (0..1 or 0..255) -> (r, g, b) in 0..1."""
    if isinstance(text, (list, tuple)) and len(text) >= 3:
        v = [float(x) for x in text[:3]]
        return tuple(x / 255 if max(v) > 1 else x for x in v)  # type: ignore[return-value]
    t = str(text or "").strip().lower().lstrip("#") if str(text or "").strip().startswith("#") else str(text or "").strip().lower()
    if str(text or "").strip().startswith("#") or re.fullmatch(r"[0-9a-f]{6}", t):
        if len(t) == 3:
            t = "".join(c * 2 for c in t)
        if re.fullmatch(r"[0-9a-f]{6}", t):
            return tuple(int(t[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]
        raise SkillError(f"{text!r} is not a hex colour like #ff8800")
    t = re.sub(r"\s+", " ", t)
    if t in COLORS:
        return COLORS[t]
    raise SkillError(f"I do not know the colour {text!r}; use a name like black, white, red or a hex code like #ff8800")


BLEND_MODES = ["normal", "dissolve", "darken", "multiply", "color burn", "linear burn", "darker color", "add", "lighten", "screen",
               "color dodge", "linear dodge", "lighter color", "overlay", "soft light", "hard light", "linear light", "vivid light",
               "pin light", "hard mix", "difference", "exclusion", "hue", "saturation", "color", "luminosity", "stencil alpha",
               "stencil luma", "silhouette alpha", "silhouette luma"]
_BLEND_ALIASES = {"colour": "color", "colour burn": "color burn", "colour dodge": "color dodge", "darker colour": "darker color",
                  "lighter colour": "lighter color", "addition": "add", "plus": "add", "lumi": "luminosity", "soft": "soft light",
                  "hard": "hard light", "burn": "color burn", "dodge": "color dodge"}


def blend_mode(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text).strip().lower().replace("_", " "))
    t = _BLEND_ALIASES.get(t, t)
    if t not in BLEND_MODES:
        raise SkillError(f"unknown blend mode {text!r}; try multiply, screen, overlay, add, soft light, difference")
    return t


# ================================================================ rules checked here AND in the host

def parent_chain_error(layers: list[dict], kids: list[int], parent: int) -> str | None:
    """Parenting `kids` to `parent` would loop when the parent is a kid or a descendant of one. None when fine."""
    by = {l["index"]: l for l in layers}
    names = lambda i: f"{i} {by[i]['name']}" if i in by else str(i)  # noqa: E731
    for k in kids:
        if k == parent:
            return f"a layer cannot be its own parent ({names(k)})"
        p, seen = parent, set()
        while p is not None and p not in seen:
            if p == k:
                return (f"cannot parent {names(k)} to {names(parent)}: {by[parent]['name'] if parent in by else parent} "
                        f"is already a child of {by[k]['name'] if k in by else k} (that would be a loop)")
            seen.add(p)
            p = (by.get(p) or {}).get("parent")
    return None


def precompose_rule(count: int, move_all: bool) -> None:
    if count > 1 and not move_all:
        raise SkillError('"leave attributes" only works with ONE layer; with several layers every attribute moves into the precomp')


# ================================================================ rig operations (shared by phrases and tools)

def null_parent(ctx, who=None, name=None, parent: bool = True, match3d: bool = True, jump: bool = False) -> str:
    sel = _pick(ctx, who)
    r = _run(ctx, "aeNullParent", {"targets": _idx(sel), "name": name or "Control", "match3d": bool(match3d), "parent": bool(parent),
                                   "jump": bool(jump)})
    n = r.get("name", "Control") if isinstance(r, dict) else "Control"
    if not parent:
        return f"Added null {n} at {_label(sel)}"
    return f"Added null {n} and parented {_plural(len(sel))} to it"


def add_null(ctx, name=None) -> str:
    sel = _selection(ctx)
    r = _run(ctx, "aeNullParent", {"targets": _idx(sel), "name": name or "Control", "parent": False})
    return f"Added null {r.get('name', 'Control') if isinstance(r, dict) else 'Control'}" + (f" at {_label(sel)}" if sel else "")


def parent_to(ctx, who, to, jump: bool = False) -> str:
    kids = _pick(ctx, who)
    target = _pick(ctx, to, what="parent layer")
    if len(target) != 1:
        raise SkillError("which layer is the parent: " + ", ".join(f"{l['index']} {l['name']}" for l in target[:6]))
    p = target[0]
    k = [i for i in _idx(kids) if i != p["index"]]
    if not k:
        raise SkillError("a layer cannot be its own parent")
    err = parent_chain_error(_layers(ctx), k, p["index"])
    if err:
        raise SkillError(err)
    _run(ctx, "aeParent", {"childIndexes": k, "parentIndex": p["index"], "jump": bool(jump)})
    return f"Parented {_plural(len(k))} to {p['name']}"


def unparent(ctx, who=None) -> str:
    kids = _pick(ctx, who)
    _run(ctx, "aeParent", {"childIndexes": _idx(kids), "parentIndex": None})
    return f"Unparented {_label(kids)}"


def adjustment(ctx, who=None, name=None) -> str:
    sel = _selection(ctx) if who in (None, "") or (isinstance(who, str) and _clean(who) in _SELF_WORDS) else _pick(ctx, who)
    r = _run(ctx, "aeAdjustmentLayer", {"targets": _idx(sel), "name": name or "Adjustment Layer"})
    return "Added an adjustment layer" + (f" above {_label(sel)}" if sel else " on top") + (f" (layer {r['index']})" if isinstance(r, dict) and "index" in r else "")


def solid(ctx, color="black", name=None, width=None, height=None) -> str:
    rgb = parse_color(color)
    nm = name or (f"{str(color).strip().title()} Solid" if not str(color).startswith("#") and not isinstance(color, (list, tuple)) else "Solid")
    args = {"color": list(rgb), "name": nm}
    if width:
        args["width"] = int(width)
    if height:
        args["height"] = int(height)
    ctx.comp()
    _run(ctx, "aeSolid", args)
    return f"Added solid {nm}"


def precompose(ctx, who=None, name=None, move_all: bool = True, trim: bool = False, open_: bool = False) -> str:
    sel = _pick(ctx, who)
    precompose_rule(len(sel), bool(move_all))
    nm = name or (f"{sel[0]['name']} comp" if len(sel) == 1 else "Pre-comp")
    r = _run(ctx, "aePrecompose", {"indexes": _idx(sel), "name": nm, "moveAllAttributes": bool(move_all), "trim": bool(trim),
                                   "open": bool(open_)}, timeout=60)
    return f"Precomposed {_plural(len(sel))} as {r.get('comp', nm) if isinstance(r, dict) else nm}"


def duplicate(ctx, who=None, copies: int = 1, name=None) -> str:
    sel = _pick(ctx, who)
    n = max(1, int(copies or 1))
    _run(ctx, "aeDuplicate", {"indexes": _idx(sel), "copies": n, "name": name})
    return f"Duplicated {_label(sel)}" + (f" {n} times" if n > 1 else "")


def delete(ctx, who=None) -> str:
    sel = _pick(ctx, who)
    _run(ctx, "aeDelete", {"indexes": _idx(sel)})
    return f"Deleted {_label(sel)} (undo brings it back)"


def rename(ctx, who, name: str) -> str:
    if not name or not str(name).strip():
        raise SkillError("say what to rename it to")
    sel = _pick(ctx, who)
    _run(ctx, "aeRename", {"indexes": _idx(sel), "name": str(name).strip()})
    return f"Renamed {_label(sel)} to {str(name).strip()}" if len(sel) == 1 else f"Renamed {len(sel)} layers to {str(name).strip()} 1, 2 ..."


_WHERE = {"top": "top", "front": "top", "bottom": "bottom", "back": "bottom", "up": "up", "forward": "up", "forwards": "up",
          "down": "down", "backward": "down", "backwards": "down", "above": "before", "over": "before", "before": "before",
          "below": "after", "under": "after", "after": "after"}


def reorder(ctx, who, mode: str, ref=None) -> str:
    m = _WHERE.get(str(mode).strip().lower())
    if not m:
        raise SkillError("reorder mode is top, bottom, up, down, above or below")
    sel = _pick(ctx, who)
    args = {"indexes": _idx(sel), "mode": m}
    if m in ("before", "after"):
        r = _pick(ctx, ref, what="reference layer")
        if len(r) != 1:
            raise SkillError("which layer: " + ", ".join(f"{l['index']} {l['name']}" for l in r[:6]))
        args["ref"] = r[0]["index"]
    _run(ctx, "aeReorder", args)
    return f"Moved {_label(sel)} {'to the ' + m if m in ('top', 'bottom') else m if m in ('up', 'down') else ('above ' if m == 'before' else 'below ') + str(r[0]['name'])}"


def set_switches(ctx, who=None, **kw) -> str:
    """kw: solo, shy, lock, enabled, motionBlur, threeD, collapse, guide, effects, compMotionBlur, quality, blendingMode."""
    spec = {k: v for k, v in kw.items() if v is not None}
    if "blendingMode" in spec:
        spec["blendingMode"] = blend_mode(spec["blendingMode"])
    if set(spec) <= {"compMotionBlur"}:
        ctx.comp()
        _run(ctx, "aeSwitches", dict(spec, indexes=[]))
        return f"Comp motion blur {'on' if spec['compMotionBlur'] else 'off'}"
    sel = _pick(ctx, who)
    r = _run(ctx, "aeSwitches", dict(spec, indexes=_idx(sel)))
    skipped = (r or {}).get("skipped") if isinstance(r, dict) else None
    bits = ", ".join(f"{k} {'on' if v is True else 'off' if v is False else v}" for k, v in spec.items())
    return f"Set {bits} on {_label(sel)}" + (f" ({len(skipped)} not supported by that layer type)" if skipped else "")


def motion_blur(ctx, who, on: bool) -> str:
    """Layer switch plus the comp's master switch (a layer switch does nothing while the master is off). With nothing
    selected it is just the comp's master switch."""
    if not _selection(ctx) and (who is None or (isinstance(who, str) and _clean(who) in _SELF_WORDS)):
        return set_switches(ctx, None, compMotionBlur=bool(on))
    if on:
        return set_switches(ctx, who, motionBlur=True, compMotionBlur=True) + " (comp motion blur on too)"
    return set_switches(ctx, who, motionBlur=False)


# ================================================================ timing operations

def _time_here(ctx, time=None) -> float:
    c = ctx.comp()
    if time is None or str(time).strip().lower() in ("", "here", "now", "playhead", "current", "cti"):
        t = float(c.get("time") or 0)
    else:
        from .core import parse_time
        t = parse_time(time, float(c.get("fps") or c.get("frameRate") or 30))
        if t is None:
            raise SkillError(f"I do not understand the time {time!r}")
    return ctx.snap(t)


def trim_layers(ctx, who=None, mode: str | None = None, time=None) -> str:
    sel = _pick(ctx, who)
    t = _time_here(ctx, time)
    m = (mode or "").lower()
    if m in ("start", "head", "in"):
        m = "in"
    elif m in ("end", "tail", "out"):
        m = "out"
    elif m in ("", "auto", "nearest"):
        first = sel[0]
        mid = (float(first.get("inPoint", 0)) + float(first.get("outPoint", 0))) / 2
        m = "in" if t <= mid else "out"
    elif m != "split":
        raise SkillError("trim mode is in, out or split")
    r = _run(ctx, "aeTrim", {"indexes": _idx(sel), "mode": m, "time": t})
    if m == "split":
        n = len((r or {}).get("splits") or []) if isinstance(r, dict) else len(sel)
        return f"Split {_plural(n)} at {fmt_secs(t)}"
    return f"Trimmed the {'start' if m == 'in' else 'end'} of {_label(sel)} to {fmt_secs(t)}"


def _frames_from(ctx, n, unit) -> float:
    """'3' + frames/f -> 3; '0.1' + seconds -> frames at the comp's rate."""
    u = (unit or "frames").lower()
    return float(n) * ctx.fps if u.startswith("s") else float(n)


def sequence(ctx, who=None, overlap_frames: float | None = None, crossfade: bool = False, start_at=None, bottom_first: bool = False) -> str:
    sel = _pick(ctx, who, need=2, what="layers to sequence")
    order = _idx(sel)[::-1] if bottom_first else _idx(sel)
    ov = overlap_frames
    if ov is None and crossfade:
        ov = max(2, round(ctx.fps * 0.4))
    args = {"indexes": order, "overlapFrames": float(ov or 0), "crossfade": bool(crossfade)}
    if start_at is not None:
        args["startAt"] = _time_here(ctx, start_at)
    _run(ctx, "aeSequence", args)
    extra = f", overlapping {int(ov)} frames" if ov else ""
    return f"Sequenced {_plural(len(sel))} end to end{extra}" + (" with a crossfade" if crossfade and ov else "")


def stagger(ctx, who=None, frames=None, order: str = "index", seed=None) -> str:
    sel = _pick(ctx, who, need=2, what="layers to stagger")
    if frames is None or float(frames) == 0:
        raise SkillError("say how many frames to stagger by")
    o = (order or "index").lower().replace("_", " ").strip()
    idx = _idx(sel)
    args: dict = {"frames": float(frames)}
    if o in ("index", "selection", "top to bottom", "given", ""):
        pass
    elif o in ("reverse", "bottom to top", "reversed", "in reverse"):
        idx = idx[::-1]
    elif o in ("position", "left to right"):
        args["sortBy"] = "position"
    elif o in ("right to left",):
        args["sortBy"] = "position"
        args["reverse"] = True
    elif o in ("random", "randomly", "in random order", "shuffle"):
        rnd = random.Random(seed)
        rnd.shuffle(idx)
    else:
        raise SkillError("order is index, reverse, position, selection or random")
    args["indexes"] = idx
    r = _run(ctx, "aeStagger", args)
    return f"Staggered {_plural(len(sel))} by {float(frames):g} frames" + (f" ({o})" if o not in ("index", "") else "")


_EDGES = {"left": "left", "right": "right", "top": "top", "bottom": "bottom", "center": "center", "centre": "center",
          "middle": "vcenter", "hcenter": "hcenter", "vcenter": "vcenter", "horizontal center": "hcenter", "horizontal centre": "hcenter",
          "horizontally centered": "hcenter", "horizontal": "hcenter", "vertical center": "vcenter", "vertical centre": "vcenter",
          "vertical": "vcenter", "horizontally center": "hcenter", "vertically center": "vcenter", "horizontally centre": "hcenter",
          "vertically centre": "vcenter"}


def align(ctx, who=None, edge: str = "center", to: str | None = None) -> str:
    e = _EDGES.get(re.sub(r"\s+", " ", str(edge).strip().lower()))
    if not e:
        raise SkillError("align left, right, top, bottom, centre, middle, horizontal centre or vertical centre")
    sel = _pick(ctx, who)
    tgt = (to or "").lower()
    if tgt in ("composition", "screen", "frame"):
        tgt = "comp"
    if not tgt:
        tgt = "selection" if len(sel) > 1 else "comp"
    if tgt not in ("comp", "selection"):
        raise SkillError("align to the comp or to the selection")
    _run(ctx, "aeAlign", {"indexes": _idx(sel), "edge": e, "to": tgt})
    return f"Aligned {_label(sel)} {e.replace('hcenter', 'horizontally centred').replace('vcenter', 'vertically centred')} to the {tgt}"


def distribute(ctx, who=None, axis: str = "horizontal") -> str:
    a = "vertical" if str(axis).lower().startswith("v") else "horizontal"
    sel = _pick(ctx, who, need=3, what="layers to distribute")
    _run(ctx, "aeAlign", {"indexes": _idx(sel), "distribute": a})
    return f"Distributed {_plural(len(sel))} {a}ly"


def fit(ctx, who=None, mode: str = "fit") -> str:
    m = {"fit": "fit", "contain": "fit", "comp": "fit", "width": "width", "height": "height", "fill": "fill", "cover": "fill"}.get(
        str(mode or "fit").lower())
    if not m:
        raise SkillError("fit mode is fit, width, height or fill")
    sel = _pick(ctx, who)
    _run(ctx, "aeFitToComp", {"indexes": _idx(sel), "mode": m})
    return f"Scaled {_label(sel)} to {'fill' if m == 'fill' else 'fit the ' + m if m in ('width', 'height') else 'fit'} the comp"


def center_anchor(ctx, who=None) -> str:
    sel = _pick(ctx, who)
    _run(ctx, "aeCenterAnchor", {"indexes": _idx(sel)})
    return f"Centred the anchor point of {_label(sel)}"


def capabilities(ctx) -> dict:
    """What the live After Effects does for the calls this module could not confirm (aeLayersProbe)."""
    return ctx.ae("aeLayersProbe", {}, timeout=30)


# ================================================================ phrases

_NAME = r"[\w][\w '\-\.]*"


@command("ae_layers_null_parent",
         rf"(?:parent|attach|link|connect) {SELF}(?: layers?)? to (?:a |an |the |one )?(?:new )?null(?: layer| object)?(?: (?:called|named) (?P<name>{_NAME}))?",
         rf"(?:add|make|create|new) (?:a |an )?(?:new )?null(?: layer| object)? and (?:parent|attach|link) {SELF} to it",
         rf"(?:in |inn )?(?:sab|sabhi|saare|sare|inhe|inko)(?: ko)? (?:ek )?null (?:se|ke saath) parent (?:karo|kar do|kardo)",
         rf"(?:isko|ise) (?:ek )?null (?:se|ke saath) parent (?:karo|kar do|kardo)",
         examples=["parent these to a null", "in sab ko null se parent karo"], priority=6)
def _cmd_null_parent(ctx, name=None):
    return null_parent(ctx, None, _original_case(ctx, name) if name else None)


@command("ae_layers_add_null", r"(?:add|make|create|new|insert) (?:a |an )?(?:new )?null(?: layer| object)?(?: (?:called|named) (?P<name>" + _NAME + r"))?",
         examples=["add a null"], priority=5)
def _cmd_add_null(ctx, name=None):
    return add_null(ctx, _original_case(ctx, name) if name else None)


@command("ae_layers_parent_to",
         rf"(?:parent|attach|link|connect) (?P<who>{SELF}) to (?P<to>{{layer}})",
         rf"make (?P<who>{SELF}) (?:a )?child(?:ren)? of (?P<to>{{layer}})",
         rf"(?:isko|inko|ise) (?P<to>{{layer}}) (?:se|ke saath) parent (?:karo|kar do|kardo)",
         examples=["parent this to the logo"], priority=1)
def _cmd_parent_to(ctx, to, who="this"):
    return parent_to(ctx, who, to)


@command("ae_layers_unparent",
         rf"unparent(?: (?:{SELF}))?", rf"(?:remove|clear|break|detach|delete) (?:the )?parent(?:ing)?(?: (?:from|of) {SELF})?",
         rf"detach {SELF} from (?:its|their|the) parent", r"(?:isko|inko) unparent (?:karo|kar do|kardo)",
         examples=["unparent", "unparent these"], priority=1)
def _cmd_unparent(ctx):
    return unparent(ctx)


@command("ae_layers_adjustment",
         rf"(?:add|make|create|new|insert) (?:a |an )?(?:new )?adjustment layer(?: (?:above|over|on top of) {SELF})?",
         r"adjustment layer", examples=["add an adjustment layer"])
def _cmd_adjustment(ctx):
    return adjustment(ctx)


@command("ae_layers_solid",
         r"(?:add |make |create )?(?:a |an )?new solid(?: layer)?(?: (?:in|of|that is|colou?r(?:ed)?)? ?(?P<color>#[0-9a-f]{3,6}|[a-z]+(?: [a-z]+)?))?",
         r"(?:add|make|create|new) (?:a |an )?(?:new )?(?P<color2>#[0-9a-f]{3,6}|[a-z]+(?: [a-z]+)?) solid(?: layer)?",
         examples=["new solid black", "add a white solid"])
def _cmd_solid(ctx, color=None, color2=None):
    c = (color or color2 or "black").strip()
    if c in ("layer", "colour", "color"):
        c = "black"
    return solid(ctx, c)


@command("ae_layers_precompose",
         rf"pre[- ]?comp(?:ose)?(?: {SELF})?(?: (?:as|into|called|named|to) (?P<name>{_NAME}?))?(?: and (?P<opt>trim|open|trim and open|open and trim))?",
         rf"(?:make|turn) {SELF} (?:in)?to a pre[- ]?comp(?: (?:called|named|as) (?P<name2>{_NAME}?))?",
         r"(?:isko|inko|in sab ko) pre[- ]?comp(?:ose)? (?:karo|kar do|kardo)",
         examples=["precompose", "precompose these as hero"])
def _cmd_precompose(ctx, name=None, name2=None, opt=None):
    nm = name or name2
    o = opt or ""
    return precompose(ctx, None, _original_case(ctx, nm) if nm else None, True, "trim" in o, "open" in o)


@command("ae_layers_duplicate",
         rf"(?:duplicate|clone) (?:{SELF})?(?: layers?)?(?: (?P<n>{{num}}) times)?", rf"duplicate", r"(?:isko|inko|ise) duplicate (?:karo|kar do|kardo)",
         examples=["duplicate this", "duplicate these 3 times"])
def _cmd_duplicate(ctx, n=None):
    from .core import num
    return duplicate(ctx, None, int(num(n, 1) or 1))


@command("ae_layers_rename", rf"rename (?:{SELF})?(?: layer)? (?:to|as) (?P<name>{_NAME})", r"(?:isko|ise) (?P<name2>[\w][\w '\-\.]*) (?:naam|name) (?:do|de do)",
         examples=["rename this to title"])
def _cmd_rename(ctx, name=None, name2=None):
    nm = name or name2
    return rename(ctx, None, _original_case(ctx, nm))


@command("ae_layers_move",
         rf"(?:move|send|bring|put|push) (?:{SELF})(?: layers?)? to (?:the )?(?P<where>top|front|bottom|back)(?: of the (?:stack|comp))?",
         rf"(?:move|send|bring|put|push) (?:{SELF})(?: layers?)? (?P<where2>up|down|forwards?|backwards?)(?: one(?: layer)?)?",
         rf"(?:bring|send) (?:{SELF})(?: layers?)? (?P<where3>forward|backward)",
         rf"(?:bring|send|move|put) (?:{SELF})(?: layers?)? to (?:the )?(?P<where4>front|back)",
         rf"(?:move|put|place) (?:{SELF})(?: layers?)? (?P<rel>above|below|over|under|before|after) (?P<ref>{{layer}})",
         examples=["move this to the top", "move this above the logo"])
def _cmd_move(ctx, where=None, where2=None, where3=None, where4=None, rel=None, ref=None):
    w = where or where2 or where3 or where4 or rel
    return reorder(ctx, None, w, ref)


@command("ae_layers_solo", rf"solo (?:{SELF})(?: layers?)?", rf"un[- ]?solo(?: {SELF})?(?P<off>)", r"(?:isko|inko) solo (?:karo|kar do)",
         examples=["solo this", "unsolo"])
def _cmd_solo(ctx, off=None):
    return set_switches(ctx, None, solo=(off is None))


@command("ae_layers_hide", rf"(?:hide|disable|turn off) (?:{SELF})(?: layers?)?", rf"(?:show|unhide|enable|turn on) (?:{SELF})(?: layers?)?(?P<on>)",
         r"(?:isko|inko) (?:hide|chhupa) (?:karo|kar do|do)", examples=["hide this", "show this"])
def _cmd_hide(ctx, on=None):
    return set_switches(ctx, None, enabled=(on is not None))


@command("ae_layers_lock", rf"lock (?:{SELF})(?: layers?)?", rf"un[- ]?lock(?: {SELF})?(?P<off>)", r"(?:isko|inko) lock (?:karo|kar do)",
         examples=["lock this", "unlock"])
def _cmd_lock(ctx, off=None):
    return set_switches(ctx, None, lock=(off is None))


@command("ae_layers_shy", rf"(?:make )?(?:{SELF}) shy", rf"shy (?:{SELF})", rf"un[- ]?shy(?: {SELF})?(?P<off>)", examples=["make this shy", "unshy"])
def _cmd_shy(ctx, off=None):
    return set_switches(ctx, None, shy=(off is None))


@command("ae_layers_motion_blur",
         rf"turn (?P<s>on|off) motion blur(?: (?:for|on) (?:{SELF}|the comp(?:osition)?))?",
         rf"(?P<s2>enable|disable) motion blur(?: (?:for|on) (?:{SELF}|the comp(?:osition)?))?",
         rf"motion blur (?P<s3>on|off)", rf"(?:add|apply) motion blur(?: to {SELF})?(?P<s4>)",
         r"motion blur (?:on )?(?:karo|kar do|chalu karo)(?P<s5>)", examples=["turn on motion blur"])
def _cmd_motion_blur(ctx, s=None, s2=None, s3=None, s4=None, s5=None):
    on = (s or s3) == "on" or s2 == "enable" or s4 is not None or s5 is not None
    return motion_blur(ctx, None, on)


@command("ae_layers_3d", rf"make (?:{SELF})(?: layers?)? (?:a )?3d(?: layers?)?", rf"turn (?P<s>on|off) 3d(?: (?:for|on) {SELF})?",
         rf"enable 3d(?: (?:for|on) {SELF})?", rf"disable 3d(?: (?:for|on) {SELF})?(?P<off>)", rf"(?:make|turn) (?:{SELF}) (?:back )?(?:to )?2d(?P<off2>)",
         r"3d (?:layer )?(?:karo|kar do|on karo)", examples=["make it 3d", "turn off 3d"])
def _cmd_3d(ctx, s=None, off=None, off2=None):
    return set_switches(ctx, None, threeD=not (s == "off" or off is not None or off2 is not None))


@command("ae_layers_guide", rf"make (?:{SELF})(?: layers?)? (?:a )?guide(?: layers?)?", rf"(?:un[- ]?guide|remove guide(?: from)?) (?:{SELF})(?P<off>)",
         examples=["make this a guide layer"])
def _cmd_guide(ctx, off=None):
    return set_switches(ctx, None, guide=(off is None))


@command("ae_layers_collapse", r"turn (?P<s>on|off) (?:collapse transformations?|continuous(?:ly)? rasteri[sz]e|continuous(?:ly)? rasteri[sz]ation)(?: (?:for|on) " + SELF + r")?",
         r"(?:collapse transformations?|continuous(?:ly)? rasteri[sz]e)(?P<on>)", examples=["turn on collapse transformations"])
def _cmd_collapse(ctx, s=None, on=None):
    return set_switches(ctx, None, collapse=(s != "off"))


_BLEND_RX = "|".join(sorted((re.escape(b) for b in BLEND_MODES + list(_BLEND_ALIASES)), key=len, reverse=True))


@command("ae_layers_blend", rf"(?:set )?blend(?:ing)?(?: mode)?(?: (?:of|for) {SELF})? (?:to |as )?(?P<mode>{_BLEND_RX})(?: mode)?",
         rf"make (?:{SELF}) (?:a )?(?P<mode2>{_BLEND_RX})(?: layer)?", rf"(?:set|change) (?:{SELF}) (?:blend(?:ing)?(?: mode)? )?to (?P<mode3>{_BLEND_RX})",
         examples=["set blend mode to multiply", "make this screen"])
def _cmd_blend(ctx, mode=None, mode2=None, mode3=None):
    return set_switches(ctx, None, blendingMode=mode or mode2 or mode3)


@command("ae_layers_trim",
         r"trim(?: (?P<which>in|out|start|end))?(?: (?:the )?(?:layer|clip))? (?:to|at) (?:here|the playhead|the cti|the current time|now)",
         r"trim (?P<which2>in|out|start|end) here", r"(?:set|move) (?P<which3>in|out) (?:point )?to (?:here|the playhead)",
         r"(?:cut|trim) (?:the )?(?P<which4>start|end|head|tail) (?:at|to) (?:here|the playhead)",
         examples=["trim to here", "trim out here"])
def _cmd_trim(ctx, which=None, which2=None, which3=None, which4=None):
    return trim_layers(ctx, None, which or which2 or which3 or which4)


@command("ae_layers_split", r"split(?: (?:this|these|them|it|selected(?: layers?)?|layer \d+))?(?: (?:at|here|at the playhead|at the cti|at the current time|at here))?",
         r"(?:cut|slice) (?:here|at the playhead|at the cti)", r"(?:isko|inko) (?:yahan|yaha|yaha pe|yahan pe) (?:split|kaato|cut) (?:karo|kar do)?",
         examples=["split here", "split this at the playhead"])
def _cmd_split(ctx):
    return trim_layers(ctx, None, "split")


@command("ae_layers_sequence",
         r"sequence (?:(?:the|these|selected|my|all) )*layers?(?: end to end| one after another| back to back)?",
         r"sequence (?:(?:the|these|selected|my|all) )*layers?(?: end to end)? (?:with|and) (?:an? )?(?P<n>{num})[ -]?(?P<unit>frames?|f|seconds?|secs?|s)? overlap(?P<xf> and (?:a )?cross ?fade)?",
         r"sequence (?:(?:the|these|selected|my|all) )*layers?(?: end to end)? (?:with|and) (?:a )?(?P<xf2>cross ?fade)",
         r"layers? (?:ko )?(?:ek )?(?:ke baad ek|sequence mein|sequence me) (?:lagao|karo|rakho)",
         examples=["sequence layers", "sequence layers with a 10 frame overlap", "sequence layers with a crossfade"])
def _cmd_sequence(ctx, n=None, unit=None, xf=None, xf2=None):
    from .core import num
    ov = None
    if n is not None:
        ov = _frames_from(ctx, num(n, 0) or 0, unit)
    return sequence(ctx, None, ov, crossfade=bool(xf or xf2))


@command("ae_layers_stagger",
         r"stagger(?: (?:the|these|them|selected|my|layers?))*(?: by| with)? (?P<n>{num})[ -]?(?P<unit>frames?|f|seconds?|secs?|s)?"
         r"(?: (?P<order>left to right|right to left|top to bottom|bottom to top|randomly|at random|in random order|in reverse|reversed))?",
         r"stagger(?: (?:the|these|them|selected|my|layers?))*(?: (?P<order2>left to right|right to left|top to bottom|bottom to top|randomly|in random order))?",
         r"(?:in sab ko|inko|in layers ko) (?P<n2>{num}) frames? (?:se )?stagger (?:karo|kar do)",
         examples=["stagger by 3 frames", "stagger by 2 frames left to right"])
def _cmd_stagger(ctx, n=None, unit=None, order=None, order2=None, n2=None):
    from .core import num
    raw = num(n if n is not None else n2, 0) or 0
    if n is None and n2 is None:
        raise SkillError("say how many frames to stagger by")
    frames = _frames_from(ctx, raw, unit)
    o = (order or order2 or "index").replace("at random", "random").replace("randomly", "random").replace("in random order", "random")
    return stagger(ctx, None, frames, o)


@command("ae_layers_align",
         r"align(?: (?:this|these|them|it|selected(?: layers?)?|the selected layers?|layers?))*(?: (?:to|on|at))? (?:the )?"
         r"(?P<edge>left|right|top|bottom|centre|center|middle|horizontal(?:ly)? cent(?:er|re)(?:ed)?|vertical(?:ly)? cent(?:er|re)(?:ed)?)(?: edges?)?"
         r"(?: (?:to|on|in|with) (?:the )?(?P<to>comp(?:osition)?|selection|screen|frame))?",
         examples=["align left", "align right to the comp", "align top to selection"])
def _cmd_align(ctx, edge="center", to=None):
    e = re.sub(r"(horizontal)ly", r"\1", edge)
    e = re.sub(r"(vertical)ly", r"\1", e)
    e = e.replace("centered", "center").replace("centred", "centre")
    return align(ctx, None, e, to)


@command("ae_layers_centre",
         rf"cent(?:er|re) (?:{SELF})(?: layers?)?(?: (?:in|on|to) (?:the )?(?:comp(?:osition)?|screen|frame))?",
         rf"cent(?:er|re) (?:{SELF})(?: layers?)? (?P<axis>horizontally|vertically)(?: (?:in|on|to) (?:the )?(?:comp(?:osition)?|screen|frame))?",
         r"(?:isko|inko) (?:center|centre) (?:karo|kar do)", examples=["centre this", "center this horizontally"], priority=1)
def _cmd_centre(ctx, axis=None):
    e = "hcenter" if axis == "horizontally" else "vcenter" if axis == "vertically" else "center"
    return align(ctx, None, e, "comp")


@command("ae_layers_distribute",
         r"distribute(?: (?:the|these|them|selected|my|layers?))*(?: (?P<axis>horizontal|vertical)(?:ly)?)?(?: evenly)?",
         r"space(?: (?:the|these|them|selected|my|layers?))* evenly(?: (?P<axis2>horizontal|vertical)(?:ly)?)?",
         r"(?:inko|in sab ko) (?P<axis3>horizontal|vertical)(?:ly)? (?:distribute|barabar) (?:karo|kar do)",
         examples=["distribute horizontally", "distribute vertically"])
def _cmd_distribute(ctx, axis=None, axis2=None, axis3=None):
    return distribute(ctx, None, axis or axis2 or axis3 or "horizontal")


@command("ae_layers_fit",
         rf"fit(?: (?:{SELF}))?(?: layers?)? to (?:the )?(?:comp(?:osition)?|screen|frame)(?: (?P<m>width|height))?",
         rf"fit(?: (?:{SELF}))?(?: layers?)? to (?P<m2>width|height)", rf"(?:fill|cover) (?:the )?(?:comp(?:osition)?|screen|frame)(?P<f>)",
         rf"scale (?:{SELF})?(?: layers?)? to fill(?: the)?(?: comp(?:osition)?| screen| frame)?(?P<f2>)", r"(?:isko|inko) comp (?:mein|me) fit (?:karo|kar do)",
         examples=["fit to comp", "fit to comp width", "fill the comp"])
def _cmd_fit(ctx, m=None, m2=None, f=None, f2=None):
    return fit(ctx, None, "fill" if (f is not None or f2 is not None) else (m or m2 or "fit"))


@command("ae_layers_center_anchor",
         rf"cent(?:er|re) (?:the )?anchor(?: point)?(?: (?:on|of|for|in) (?:{SELF}))?", r"anchor point (?:to )?(?:the )?cent(?:er|re)(?: of (?:the )?layer)?",
         r"anchor (?:ko )?(?:center|centre) (?:karo|kar do|mein karo)", examples=["centre the anchor point"], priority=3)
def _cmd_center_anchor(ctx):
    return center_anchor(ctx, None)


@command("ae_layers_delete", rf"(?:delete|remove) (?:this|these|the selected) layers?", examples=["delete this layer"])
def _cmd_delete(ctx):
    return delete(ctx, None)


# ================================================================ tools for the AI

@tool("ae_layers_rig",
      "Structure and layout of layers in the open comp: null + parent (visual position kept), parent/unparent, adjustment layer, solid, "
      "precompose (several layers always move all attributes), duplicate, delete, rename, reorder, switches (solo/shy/lock/enabled/motionBlur/"
      "threeD/collapse/guide/quality/blendingMode/compMotionBlur), align, distribute, fit to comp, centre anchor. Layers: names, indexes or the selection. "
      "One undo step each.",
      {"action": "null|add_null|parent|unparent|adjustment|solid|precompose|duplicate|delete|rename|reorder|switches|align|distribute|fit|anchor|capabilities",
       "layers": "selection (default) | list of 1-based indexes or names | one phrase like 'the logo'",
       "to": "parent layer (action parent), or comp|selection (action align)",
       "name": "null / adjustment / solid / precomp / new layer name",
       "color": "solid colour: name or #hex",
       "move_all": "bool, precompose: move all attributes (default true; false only for ONE layer)",
       "trim": "bool, precompose: cut the precomp to the layers' span", "open": "bool, precompose: open it",
       "copies": "int, duplicate", "mode": "reorder: top|bottom|up|down|above|below; fit: fit|width|height|fill",
       "ref": "reference layer for reorder above/below", "edge": "align: left|right|top|bottom|center|middle|hcenter|vcenter",
       "axis": "distribute: horizontal|vertical", "match3d": "bool, null: 3D when a target is 3D (default true)",
       "jump": "bool, parent: keep values and let the layer jump instead of keeping its place",
       "switches": "dict for action switches: {solo, shy, lock, enabled, motionBlur, threeD, collapse, guide, effects, compMotionBlur, "
                   "quality: best|draft|wireframe, blendingMode: 'multiply'}"},
      keywords=["null", "parent", "unparent", "child", "adjustment", "solid", "precompose", "precomp", "duplicate", "rename", "reorder", "move",
                "front", "back", "solo", "shy", "lock", "hide", "show", "3d", "motion blur", "blend", "align", "distribute", "fit", "anchor",
                "centre", "center", "layer", "rig", "delete"])
def rig_tool(ctx, action, layers=None, to=None, name=None, color=None, move_all=True, trim=False, open=False, copies=1, mode=None,
             ref=None, edge=None, axis=None, match3d=True, jump=False, switches=None):
    a = str(action or "").lower().replace("-", "_")
    if a in ("null", "null_parent"):
        return {"summary": null_parent(ctx, layers, name, True, match3d, jump)}
    if a == "add_null":
        return {"summary": null_parent(ctx, layers, name, False, match3d) if layers is not None else add_null(ctx, name)}
    if a == "parent":
        if to is None:
            raise SkillError("parent to which layer? give `to`")
        return {"summary": parent_to(ctx, layers, to, jump)}
    if a == "unparent":
        return {"summary": unparent(ctx, layers)}
    if a == "adjustment":
        return {"summary": adjustment(ctx, layers, name)}
    if a == "solid":
        return {"summary": solid(ctx, color or "black", name)}
    if a == "precompose":
        return {"summary": precompose(ctx, layers, name, move_all is not False, bool(trim), bool(open))}
    if a == "duplicate":
        return {"summary": duplicate(ctx, layers, copies or 1, name)}
    if a == "delete":
        return {"summary": delete(ctx, layers)}
    if a == "rename":
        return {"summary": rename(ctx, layers, name)}
    if a == "reorder":
        return {"summary": reorder(ctx, layers, mode or "top", ref)}
    if a == "switches":
        sw = dict(switches or {})
        known = {"solo", "shy", "lock", "enabled", "motionBlur", "threeD", "collapse", "guide", "effects", "compMotionBlur", "quality", "blendingMode"}
        bad = set(sw) - known
        if bad:
            raise SkillError(f"unknown switch {sorted(bad)[0]!r}; known: {', '.join(sorted(known))}")
        if sw.get("motionBlur") and "compMotionBlur" not in sw:
            sw["compMotionBlur"] = True
        return {"summary": set_switches(ctx, layers, **sw)}
    if a == "align":
        return {"summary": align(ctx, layers, edge or "center", to)}
    if a == "distribute":
        return {"summary": distribute(ctx, layers, axis or "horizontal")}
    if a == "fit":
        return {"summary": fit(ctx, layers, mode or "fit")}
    if a == "anchor":
        return {"summary": center_anchor(ctx, layers)}
    if a == "capabilities":
        return capabilities(ctx)
    raise SkillError(f"unknown action {action!r}; see the action list")


@tool("ae_layers_timing",
      "Layer timing in the open comp: trim the in/out point to the playhead (or a time), split at the playhead, sequence layers end to end "
      "(optional overlap and crossfade opacity keys), stagger start times by N frames (by index, position, selection order or random). "
      "Frame maths follows the comp frame rate (23.976/25/30). One undo step each.",
      {"action": "trim_in|trim_out|trim|split|sequence|stagger",
       "layers": "selection (default) | list of 1-based indexes or names",
       "time": "seconds, frames like '12f', 'm:ss' or 'here' (default the playhead)",
       "overlap_frames": "sequence: frames of overlap (negative = a gap)", "crossfade": "bool, sequence: opacity keys over the overlap",
       "start_at": "sequence: time the first layer starts (default where it is)", "bottom_first": "bool, sequence: play bottom layer first",
       "frames": "stagger: frames between layers (negative = backwards)",
       "order": "stagger: index|reverse|position|right to left|selection|random", "seed": "stagger random seed"},
      keywords=["trim", "split", "cut", "playhead", "sequence", "stagger", "offset", "overlap", "crossfade", "timing", "in point", "out point",
                "start time", "end to end", "delay"])
def timing_tool(ctx, action, layers=None, time=None, overlap_frames=None, crossfade=False, start_at=None, bottom_first=False,
                frames=None, order="index", seed=None):
    a = str(action or "").lower().replace("-", "_")
    if a == "trim_in":
        return {"summary": trim_layers(ctx, layers, "in", time)}
    if a == "trim_out":
        return {"summary": trim_layers(ctx, layers, "out", time)}
    if a == "trim":
        return {"summary": trim_layers(ctx, layers, None, time)}
    if a == "split":
        return {"summary": trim_layers(ctx, layers, "split", time)}
    if a == "sequence":
        return {"summary": sequence(ctx, layers, overlap_frames, bool(crossfade), start_at, bool(bottom_first))}
    if a == "stagger":
        return {"summary": stagger(ctx, layers, frames, order or "index", seed)}
    raise SkillError(f"unknown action {action!r}; trim_in, trim_out, trim, split, sequence or stagger")
