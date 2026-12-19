"""The instant tier [A15]: everything that needs no AI and belongs to no feature skill.

Each phrase is one regex, one host call (host/nimbus/quick.jsx), no snapshot, no AI. Our own work stays far under 150 ms;
the rest is the round trip to After Effects.

  time        "go to 2 seconds", "go to frame 48", "go to the start", "forward 10 frames", "back 1 second",
              "go to the in point of this layer", "next keyframe", "previous marker"
  work area   "set work area start here", "work area to this layer", "work area to the whole comp"
  markers     "add a marker", "add a marker called beat" (selected layers, else the comp), "add a comp marker"
  transform   "scale to 80 percent", "bigger", "move left 50 pixels", "rotate 15 degrees", "opacity 50", "centre it",
              "flip horizontal", "reset transform" (on the selected layers; keyed properties get a key at the playhead)
  layers      "select all", "deselect", "select next layer", "delete this layer", "duplicate"
  preview     "play", "stop", "preview from start"        (menu command, found by name, probed: tool ae_quick_probe)
  project     "save", "save a copy", "undo", "redo"
  view        "half resolution", "full resolution", "toggle motion blur", "make it fast", "full quality", "purge memory"

A command whose phrases another AE module already claims at import (ae.layers owns "duplicate" if it says so) is not
registered; SKIPPED lists them. Menu commands come from a fixed allow-list (play, stop, preview, undo, redo): this module
never runs an arbitrary menu id. Every one of them is VERIFY ON LAPTOP, see quick.jsx and tools/smoke_checks/ae_quick.py.
"""
from __future__ import annotations

import json
import re

from . import core
from .core import NUM, SkillError, command, fmt_secs, num, parse_time, tool

SKIPPED: list[str] = []           # commands left out because another module already owns their phrases

# ================================================================ plumbing

_PREFIX = re.compile(r"^ae[A-Z]\w* failed: ")


def _clean(msg: str) -> str:
    return _PREFIX.sub("", str(msg))


def _host(ctx, fn: str, spec: dict, change: bool = False, timeout: float = 20.0):
    """One host call with a spec object. change=True counts it as one undo entry (Nimbus 'undo that', 'again')."""
    args = {"specJson": json.dumps(spec)}
    try:
        if change:
            r = ctx.ae(fn, args, timeout)
            with ctx.group("Nimbus " + str(spec.get("op") or spec.get("mode") or fn)):   # one AE undo entry, only once it worked
                ctx.steps += 1
                ctx.stale()
        else:
            r = ctx.ae(fn, args, timeout)
    except SkillError as e:
        raise SkillError(_clean(e)) from None
    if isinstance(r, dict) and r.get("layers") is not None:
        ctx.ae_targets = [dict(x) for x in r["layers"]]              # for ae.repeat: which layers this hit
    return r if isinstance(r, dict) else {}


def _verified(r: dict, what: str) -> None:
    if r.get("verified") is False:
        raise SkillError(f"asked After Effects to {what} but reading it back shows it did not take")


def _n(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") or "0"


def _names(r: dict, limit: int = 3) -> str:
    rows = r.get("layers") or []
    if not rows:
        return "the layers"
    nm = [str(x.get("name") or x.get("index")) for x in rows[:limit]]
    if len(rows) == 1:
        return f"layer {rows[0].get('index')} ({nm[0]})"
    return f"{len(rows)} layers ({', '.join(nm)}{', ...' if len(rows) > limit else ''})"


def _free(example: str) -> bool:
    """True when no command registered so far owns this phrase. A fallback (priority below 0, like ae.resolve's generic
    "select <anything>") does not count as owning it."""
    m = core.match(example)
    return m is None or m[0].priority < 0


def _reg(name: str, patterns: list[str], examples: list[str], claim: bool = False, priority: int = 0):
    """command() that steps aside when claim=True and another AE module already owns the phrases."""
    def wrap(fn):
        mine = [e for e in examples if _free(e)] if claim else list(examples)
        if not mine:                                    # every phrase already has an owner
            SKIPPED.append(name)
            return fn
        return command(name, *patterns, examples=mine, priority=priority)(fn)
    return wrap


# ================================================================ time navigation

_AMT = rf"(?P<n>{NUM})(?: ?(?P<u>ms|s|secs?|seconds?|f|frames?))?"
_TC = r"(?P<tc>\d+:\d{2}(?::\d{2}(?:[:;]\d{2})?)?)"
_GO = r"(?:go|jump|skip|seek|scrub)"


def _split(n, u) -> tuple[float, float]:
    """(seconds, frames) for '48' + 'frames' / '2' + 's' / '500' + 'ms'; no unit counts as default (see callers)."""
    v = num(n)
    if v is None:
        raise SkillError(f"I did not understand {n!r} as a number")
    u = (u or "").lower()
    if u.startswith("f"):
        return 0.0, v
    if u == "ms":
        return v / 1000.0, 0.0
    return v, 0.0


def _moved(r: dict) -> str:
    return f"at {fmt_secs(r['time'])} (frame {r['frame']})" + (", the end of the comp" if r.get("clamped") else "")


def _time(ctx, spec: dict) -> str:
    r = _host(ctx, "aeQuickTime", spec, change=False, timeout=10)
    _verified(r, "move the playhead")
    return _moved(r)


@_reg("ae_go_to_time",
      [rf"{_GO} to (?:the )?(?:playhead |time |cti )?(?:{_TC}|{_AMT})", rf"(?:set|move) (?:the )?(?:playhead|cti|time) to (?:{_TC}|{_AMT})",
       rf"playhead to (?:{_TC}|{_AMT})"],
      ["go to 2 seconds", "go to 1:30", "jump to 500 ms", "set the playhead to 10 seconds"])
def go_to_time(ctx, tc=None, n=None, u=None):
    if tc:
        secs = parse_time(tc, ctx.fps if tc.count(":") > 2 or ";" in tc else 30.0)
        if secs is None:
            raise SkillError(f"I did not understand the time {tc!r}")
        return "Moved " + _time(ctx, {"mode": "set", "seconds": secs})
    s, f = _split(n, u)
    return "Moved " + _time(ctx, {"mode": "frame", "frame": f} if f else {"mode": "set", "seconds": s})


@_reg("ae_go_to_frame", [rf"{_GO} to frame (?P<frame>\d+)", r"(?:set )?(?:the )?playhead to frame (?P<frame>\d+)", r"frame (?P<frame>\d+)"],
      ["go to frame 48", "jump to frame 120", "frame 12"])
def go_to_frame(ctx, frame):
    return "Moved " + _time(ctx, {"mode": "frame", "frame": int(frame)})


@_reg("ae_go_to_edge",
      [rf"{_GO} to (?:the )?(?P<edge>start|beginning|top|end)(?: of (?:the )?comp(?:osition)?)?", r"(?:rewind|go home|home)",
       rf"{_GO} to (?:the )?(?:work ?area )(?P<wa>start|end)"],
      ["go to the start", "go to the end", "jump to the beginning", "go to the work area end", "rewind"])
def go_to_edge(ctx, edge=None, wa=None):
    if wa:
        return "Moved " + _time(ctx, {"mode": "workStart" if wa == "start" else "workEnd"})
    mode = "end" if edge == "end" else "start"
    return "Moved " + _time(ctx, {"mode": mode})


@_reg("ae_step_time",
      [rf"(?:(?:go|step|skip|jump|nudge|scrub) )?(?P<dir>forward|forwards|ahead|back|backward|backwards|earlier|later)(?: by)? {_AMT}",
       r"(?:go |step |nudge )(?P<dir>forward|forwards|back|backward|backwards)", r"(?P<dir>next|previous|prev) frame",
       r"(?:one |a )?frame (?P<dir>forward|back|backward)"],
      ["forward 10 frames", "back 1 second", "skip ahead 5 seconds", "step forward", "next frame", "go back 2 seconds"])
def step_time(ctx, dir, n=None, u=None):
    sign = -1 if dir.startswith(("back", "earlier", "prev")) else 1
    if n is None:
        return "Moved " + _time(ctx, {"mode": "delta", "frames": sign})
    s, f = _split(n, u)
    if not u:
        f, s = s, 0.0                                   # "forward 10" means frames
    return "Moved " + _time(ctx, {"mode": "delta", "seconds": sign * s, "frames": sign * f})


@_reg("ae_go_to_layer_point",
      [r"(?:go|jump|skip|seek) to (?:the )?(?P<which>in|out) ?point(?: of (?:this|that|it|the selected|selected)(?: layer)?| of layer (?P<layer>\d+))?",
       r"(?:go|jump|skip|seek) to (?:the )?layer (?P<which>in|out)(?: ?point)?", r"(?:go|jump|skip|seek) to (?:the )?(?P<which>start|end) of (?:this|that|the selected) layer"],
      ["go to the in point of this layer", "jump to the out point", "go to the layer in point", "go to the start of this layer"])
def go_to_layer_point(ctx, which, layer=None):
    mode = "layerIn" if which in ("in", "start") else "layerOut"
    spec = {"mode": mode}
    if layer:
        spec["layer"] = int(layer)
    return "Moved " + _time(ctx, spec)


@_reg("ae_next_keyframe", [rf"(?:(?:go|jump|skip) to )?(?:the )?(?P<d>next|previous|prev) key(?:frame)?s?"],
      ["next keyframe", "previous keyframe", "go to the next keyframe", "prev key"])
def next_keyframe(ctx, d):
    return "Keyframe " + _time(ctx, {"mode": "nextKey" if d == "next" else "prevKey"})


@_reg("ae_next_marker", [rf"(?:(?:go|jump|skip) to )?(?:the )?(?P<d>next|previous|prev) marker"],
      ["next marker", "previous marker", "go to the next marker"])
def next_marker(ctx, d):
    return "Marker " + _time(ctx, {"mode": "nextMarker" if d == "next" else "prevMarker"})


# ================================================================ work area

@_reg("ae_work_area_edge",
      [r"(?:set |move )?(?:the )?work ?area (?P<edge>start|end|in|out)(?: (?:to )?(?:here|now|the playhead|the current time))?",
       r"(?:set )?(?:the )?(?P<edge>in|out) ?point of the work ?area(?: here)?"],
      ["set work area start here", "work area end here", "set the work area end", "set the work area start to the playhead"])
def work_area_edge(ctx, edge):
    r = _host(ctx, "aeQuickWorkArea", {"mode": "startHere" if edge in ("start", "in") else "endHere"}, change=True)
    _verified(r, "set the work area")
    return f"Work area is now {fmt_secs(r['start'])} to {fmt_secs(r['end'])}"


@_reg("ae_work_area_layer", [r"(?:set |fit |snap )?(?:the )?work ?area to (?:this|that|the selected|selected) layers?",
                             r"(?:set |fit )?(?:the )?work ?area to (?:the )?layer"],
      ["work area to this layer", "set the work area to the selected layers"])
def work_area_layer(ctx):
    r = _host(ctx, "aeQuickWorkArea", {"mode": "layer"}, change=True)
    _verified(r, "set the work area")
    return f"Work area is now {fmt_secs(r['start'])} to {fmt_secs(r['end'])}"


@_reg("ae_work_area_comp", [r"(?:set |reset |fit )?(?:the )?work ?area to (?:the )?(?:whole|entire|full|complete)? ?comp(?:osition)?",
                            r"reset (?:the )?work ?area", r"(?:whole|entire|full) work ?area"],
      ["work area to the whole comp", "reset the work area", "set the work area to the entire comp"])
def work_area_comp(ctx):
    r = _host(ctx, "aeQuickWorkArea", {"mode": "comp"}, change=True)
    _verified(r, "set the work area")
    return f"Work area is the whole comp ({fmt_secs(r['end'])})"


# ================================================================ markers

@_reg("ae_add_marker",
      [r"(?:add|drop|put|set|place|make|create) (?:a |another |one )?(?P<scope>comp(?:osition)? |layer )?marker(?: here| now)?"
       r"(?: (?:called|named|saying|labell?ed|titled|as|with the name) (?P<name>.+?))?"
       r"(?: (?P<where>on (?:this|the selected|selected) layers?|on (?:the )?comp(?:osition)?|to (?:the )?comp(?:osition)?|in (?:the )?comp(?:osition)?))?",
       r"(?:mark|marker) (?:here|this spot|this frame|now)(?: (?:called|named|as) (?P<name>.+))?"],
      ["add a marker", "add a marker called beat", "add a comp marker", "drop a marker here", "add a marker named drop on this layer", "mark here"])
def add_marker(ctx, scope=None, name=None, where=None):
    s = ((scope or "") + " " + (where or "")).strip()
    mode = "comp" if "comp" in s else "layer" if ("layer" in s) else "auto"
    r = _host(ctx, "aeQuickMarker", {"name": name or "", "scope": mode}, change=True)
    _verified(r, "add the marker")
    label = f" '{r['name']}'" if r.get("name") else ""
    where_ = "on the comp" if r.get("scope") == "comp" else f"on {', '.join(r.get('targets') or [])}"
    return f"Added marker{label} at {fmt_secs(r['time'])} {where_}"


# ================================================================ transforms

_ITEM = r"(?: it| this| that| them| these| the layer| the layers| the selected layers?| the selection| selected layers?)?"
_PCT = r"(?: ?(?:percent|%|pct))?"
_NUMBER = r"\d+(?:\.\d+)?"


def _xf(ctx, op: str, **spec) -> dict:
    r = _host(ctx, "aeQuickTransform", dict(spec, op=op), change=True)
    _verified(r, "change the layers")
    sk = r.get("skipped") or []
    r["_note"] = f" ({len(sk)} skipped: {sk[0].get('why')})" if sk else ""
    return r


@_reg("ae_q_scale_to", [rf"(?:scale|size|resize){_ITEM} to (?P<n>{_NUMBER}){_PCT}", rf"set (?:the )?scale to (?P<n>{_NUMBER}){_PCT}",
                        rf"scale (?P<n>{_NUMBER}){_PCT}"],
      ["scale to 80 percent", "scale it to 120", "set the scale to 50%"])
def scale_to(ctx, n):
    r = _xf(ctx, "scaleTo", value=float(n))
    return f"Scaled {_names(r)} to {_n(float(n))}%{r['_note']}"


@_reg("ae_q_bigger", [rf"(?:make{_ITEM} )?(?:a (?:bit|little) |slightly |much )?(?:bigger|larger)(?: by (?P<n>{_NUMBER}){_PCT})?",
                      rf"make{_ITEM} (?P<n>{_NUMBER}){_PCT} (?:bigger|larger)", rf"(?:grow|enlarge|scale up){_ITEM}(?: by (?P<n>{_NUMBER}){_PCT})?"],
      ["bigger", "make it bigger", "make it a bit bigger", "make it 10 percent bigger", "scale up"])
def bigger(ctx, n=None):
    pct = float(n) if n else 20.0
    r = _xf(ctx, "scaleBy", factor=1 + pct / 100.0)
    return f"Made {_names(r)} {_n(pct)}% bigger{r['_note']}"


@_reg("ae_q_smaller", [rf"(?:make{_ITEM} )?(?:a (?:bit|little) |slightly |much )?smaller(?: by (?P<n>{_NUMBER}){_PCT})?",
                       rf"make{_ITEM} (?P<n>{_NUMBER}){_PCT} smaller", rf"(?:shrink|scale down){_ITEM}(?: by (?P<n>{_NUMBER}){_PCT})?"],
      ["smaller", "make it smaller", "make it a little smaller", "shrink it by 25 percent", "scale down"])
def smaller(ctx, n=None):
    pct = min(float(n), 99.0) if n else 20.0
    r = _xf(ctx, "scaleBy", factor=1 - pct / 100.0)
    return f"Made {_names(r)} {_n(pct)}% smaller{r['_note']}"


_DIRS = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}
DEFAULT_MOVE = 10.0


@_reg("ae_q_move", [rf"(?:move|nudge|shift|push){_ITEM} (?P<dir>left|right|up|down)(?: by)?(?: (?P<n>{_NUMBER})(?: ?(?:px|pixels?|pix))?)?"],
      ["move left 50 pixels", "nudge it up", "shift right by 20", "move down 5 px"])
def move(ctx, dir, n=None):
    px = float(n) if n else DEFAULT_MOVE
    dx, dy = _DIRS[dir]
    r = _xf(ctx, "move", dx=dx * px, dy=dy * px)
    return f"Moved {_names(r)} {dir} {_n(px)} px{r['_note']}"


_CCW = ("left", "counterclockwise", "counter clockwise", "anticlockwise", "anti clockwise", "ccw", "counter-clockwise")


@_reg("ae_q_rotate", [rf"rotate{_ITEM}(?: by)? (?P<sign>-|minus |negative )?(?P<n>{_NUMBER})(?: ?(?:degrees?|deg|°))?"
                      rf"(?: (?P<dir>clockwise|cw|counter ?-?clockwise|anti ?-?clockwise|ccw|left|right))?"],
      ["rotate 15 degrees", "rotate it by 30", "rotate it 90 degrees clockwise", "rotate 10 degrees counterclockwise"])
def rotate(ctx, n, sign=None, dir=None):
    deg = float(n) * (-1 if sign else 1) * (-1 if dir and dir in _CCW or (dir or "").startswith(("counter", "anti")) else 1)
    r = _xf(ctx, "rotateBy", value=deg)
    return f"Rotated {_names(r)} {_n(abs(deg))} degrees {'counterclockwise' if deg < 0 else 'clockwise'}{r['_note']}"


@_reg("ae_q_rotate_to", [rf"(?:rotate{_ITEM} to|set (?:the )?rotation to|rotation) (?P<sign>-|minus |negative )?(?P<n>{_NUMBER})(?: ?(?:degrees?|deg|°))?"],
      ["rotate to 45 degrees", "set the rotation to 0", "rotation 90"])
def rotate_to(ctx, n, sign=None):
    deg = float(n) * (-1 if sign else 1)
    r = _xf(ctx, "rotateTo", value=deg)
    return f"Set rotation of {_names(r)} to {_n(deg)} degrees{r['_note']}"


@_reg("ae_q_opacity", [rf"(?:set )?(?:the )?opacity(?: to)? (?P<n>{_NUMBER}){_PCT}", rf"(?P<n>{_NUMBER}){_PCT} opacity"],
      ["opacity 50", "set opacity to 30 percent", "opacity to 100%", "25 percent opacity"])
def opacity(ctx, n):
    r = _xf(ctx, "opacity", value=float(n))
    return f"Set opacity of {_names(r)} to {_n(max(0.0, min(100.0, float(n))))}%{r['_note']}"


@_reg("ae_q_center", [rf"(?:centre|center){_ITEM}(?: in(?:side)? (?:the )?comp(?:osition)?)?", r"put (?:it|this|them) in the (?:centre|center)"],
      ["centre it", "center this", "center the selected layers", "center it in the comp"], claim=True)
def center(ctx):
    r = _xf(ctx, "center")
    return f"Centered {_names(r)} in the comp{r['_note']}"


@_reg("ae_q_flip", [r"flip(?: it| this| them| the layer| the selected layers?)?(?: (?P<axis>horizontal|horizontally|vertical|vertically))?",
                    r"flip (?P<axis>horizontal|vertical)(?:ly)?"],
      ["flip horizontal", "flip it vertically", "flip this", "flip"])
def flip(ctx, axis=None):
    vertical = bool(axis) and axis.startswith("vert")
    r = _xf(ctx, "flipV" if vertical else "flipH")
    return f"Flipped {_names(r)} {'vertically' if vertical else 'horizontally'}{r['_note']}"


@_reg("ae_q_reset_transform", [r"reset(?: the)?(?: layer'?s?)? transforms?(?:ation)?(?: on (?:it|this|them|the selected layers?))?",
                               r"reset (?:the )?(?:layer|selected layers?) transform"],
      ["reset transform", "reset the transform", "reset the transform on this", "reset transforms"])
def reset_transform(ctx):
    r = _xf(ctx, "reset")
    return f"Reset the transform of {_names(r)}{r['_note']}"


# ================================================================ layer basics (step aside when ae.layers owns the phrase)

@_reg("ae_q_select_all", [r"select all(?: layers)?", r"select everything"], ["select all", "select all layers"], claim=True)
def select_all(ctx):
    r = _host(ctx, "aeQuickLayer", {"op": "selectAll"})
    _verified(r, "select the layers")
    return f"Selected all {r.get('selected')} layers"


@_reg("ae_q_deselect", [r"(?:deselect|unselect)(?: all| everything| all layers)?", r"select (?:none|nothing)", r"clear (?:the )?selection"],
      ["deselect", "deselect all", "clear the selection", "select none"], claim=True)
def deselect(ctx):
    r = _host(ctx, "aeQuickLayer", {"op": "deselect"})
    _verified(r, "clear the selection")
    return "Nothing selected"


@_reg("ae_q_select_next", [r"select (?:the )?(?P<d>next|previous|prev) layer", r"(?:the )?(?P<d>next|previous|prev) layer",
                           r"select (?:the )?layer (?P<d>below|above)"],
      ["select next layer", "select the previous layer", "select the layer below", "next layer"], claim=True)
def select_next(ctx, d):
    down = d in ("next", "below")
    r = _host(ctx, "aeQuickLayer", {"op": "selectNext" if down else "selectPrev"})
    _verified(r, "select it")
    return f"Selected {_names(r)}"


@_reg("ae_q_delete_layer", [r"(?:delete|remove) (?:this|the|that|the selected|selected|these) layers?", r"(?:delete|remove) (?:it|them)"],
      ["delete this layer", "delete the selected layers", "remove this layer"], claim=True)
def delete_layer(ctx):
    # A layer in the timeline: Ctrl+Z brings it back. Footage files on disk are never touched, so this never asks.
    r = _host(ctx, "aeQuickLayer", {"op": "delete"}, change=True)
    _verified(r, "delete the layers")
    ctx.ae_targets = []
    return f"Deleted {_names(r)}"


@_reg("ae_q_duplicate", [r"(?:duplicate|clone)(?: it| this| that| them| these| the layer| the selected layers?| this layer| selected layers?)?"],
      ["duplicate", "duplicate this layer", "duplicate the selected layers"], claim=True)
def duplicate(ctx):
    r = _host(ctx, "aeQuickLayer", {"op": "duplicate"}, change=True)
    _verified(r, "duplicate the layers")
    ctx.ae_targets = []                                              # indexes shifted: repeat must use the live selection
    return f"Duplicated {_names(r)}"


# ================================================================ preview, project, view

def _menu(ctx, name: str, _timeout: float = 15.0, **extra) -> dict:
    r = _host(ctx, "aeQuickMenu", dict(extra, name=name), timeout=_timeout)
    return r


@_reg("ae_q_play", [r"play(?: it| the comp| the comp(?:osition)?| preview| the preview| playback)?", r"start playing", r"(?:play|pause)(?:/| or )(?:pause|play)"],
      ["play", "play the comp", "start playing"], claim=True)
def play(ctx):
    _menu(ctx, "play")
    return "Sent play/pause (it toggles, so if it was already playing this paused it)"


@_reg("ae_q_stop", [r"(?:stop|pause)(?: it| playing| the preview| playback| the playback| preview)?"], ["stop", "pause", "stop playback"], claim=True)
def stop(ctx):
    _menu(ctx, "stop")
    return "Sent play/pause (it toggles, so if nothing was playing this started playback)"


@_reg("ae_q_preview_start", [r"(?:ram )?preview from (?:the )?(?:start|beginning|top)", r"play from (?:the )?(?:start|beginning|top)",
                             r"(?:ram )?preview(?: the comp(?:osition)?| it)?"],
      ["preview from start", "play from the beginning", "ram preview"], claim=True)
def preview_start(ctx):
    _menu(ctx, "preview", fromStart=True, _timeout=60)
    return "Previewing from the start"


@_reg("ae_q_save", [r"save(?: it| the project| project| this| the file| my work)?"], ["save", "save the project"], claim=True)
def save(ctx):
    r = _host(ctx, "aeQuickSave", {})
    _verified(r, "save")
    return "Saved"


@_reg("ae_q_save_copy", [r"save (?:a )?(?:copy|backup|snapshot)(?: of (?:the |this )?project)?", r"(?:make|take|keep) (?:a )?(?:backup|snapshot)(?: of (?:the |this )?project)?",
                         r"back ?up (?:the |this )?project"],
      ["save a copy", "make a backup", "back up the project", "take a snapshot"], claim=True)
def save_copy(ctx):
    r = _host(ctx, "aeQuickSave", {"copy": True}, timeout=60)
    return f"Saved a copy at {r.get('path')}"


@_reg("ae_q_undo", [r"undo", r"undo (?:in after effects|once)"], ["undo", "undo once"], claim=True)
def undo(ctx):
    _menu(ctx, "undo")
    return "Undone"


@_reg("ae_q_redo", [r"redo", r"redo (?:in after effects|once)"], ["redo", "redo once"], claim=True)
def redo(ctx):
    _menu(ctx, "redo")
    return "Redone"


_RES = {"full": 1, "half": 2, "third": 3, "quarter": 4}


@_reg("ae_q_resolution", [r"(?P<q>full|half|third|quarter) res(?:olution)?", r"(?:set )?(?:the )?(?:resolution|res) to (?P<q>full|half|third|quarter)",
                          r"(?:switch to |go to |use )(?P<q>full|half|third|quarter) res(?:olution)?"],
      ["half resolution", "full resolution", "set the resolution to quarter", "third res"])
def resolution(ctx, q):
    r = _host(ctx, "aeQuickView", {"op": "res", "factor": _RES[q]}, change=True)
    _verified(r, "change the resolution")
    return f"Resolution is {q}"


@_reg("ae_q_motion_blur", [r"toggle (?:the )?(?:comp(?:osition)? )?motion blur", r"(?:turn |switch )?comp(?:osition)? motion blur (?P<st>on|off)",
                           r"(?:turn|switch) (?P<st>on|off) (?:the )?comp(?:osition)? motion blur"],
      ["toggle motion blur", "comp motion blur on", "turn off the comp motion blur"])
def motion_blur(ctx, st=None):
    r = _host(ctx, "aeQuickView", {"op": "motionBlur", "state": st or "toggle"}, change=True)
    _verified(r, "change motion blur")
    return f"Motion blur is {'on' if r.get('motionBlur') else 'off'}"


@_reg("ae_q_fast", [r"make it (?:fast|quick|faster)", r"(?:fast|draft|quick) (?:preview|mode|quality)", r"speed up (?:the )?preview",
                    r"make (?:the )?preview (?:fast|faster|quick)"],
      ["make it fast", "draft quality", "fast preview"])
def fast(ctx):
    r = _host(ctx, "aeQuickView", {"op": "fast"}, change=True)
    _verified(r, "switch to fast preview")
    return "Fast preview: half resolution, motion blur off, frame blending off. Say 'full quality' to put it back"


@_reg("ae_q_full_quality", [r"full quality", r"(?:back to|restore|reset) (?:full )?quality", r"(?:make it|back to) (?:full )?(?:quality|normal quality|pretty)",
                            r"(?:turn|put) quality (?:back )?(?:up|on)"],
      ["full quality", "back to full quality", "restore quality"])
def full_quality(ctx):
    r = _host(ctx, "aeQuickView", {"op": "full"}, change=True)
    _verified(r, "restore quality")
    return "Back to your settings" if r.get("restored") else "Full resolution (no earlier settings were remembered, motion blur untouched)"


@_reg("ae_q_purge", [r"purge(?: all)?(?: the)?(?: memory| cache| caches| ram)?(?: and (?:disk )?cache)?", r"(?:clear|empty|free up) (?:the )?(?:memory|cache|ram|caches)"],
      ["purge memory", "clear the cache", "free up memory", "purge"], claim=True)
def purge(ctx):
    _host(ctx, "aeQuickPurge", {}, timeout=60)
    return "Purged memory and disk cache"


# ================================================================ the AI tool

@tool("ae_quick_probe", "Probe which scripting calls the instant commands rely on (comp markers, frame blending, preview and "
      "undo menu commands) exist in this version.", {}, ["probe", "capability", "menu command", "marker property"])
def quick_probe(ctx):
    try:
        return ctx.ae("aeQuickProbe", {}, 20)
    except SkillError as e:
        raise SkillError(_clean(e)) from None
