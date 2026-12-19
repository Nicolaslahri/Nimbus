"""Repeat [A15]: "again", "a bit more", "a bit less", "same on the next layer", "do that to all selected",
"do that to all text layers". Pure Python on top of the other AE skills: the repeated work is the original command or
tool handler run again, nothing new talks to After Effects except the layer selection (aeQuickLayer) and, for loops,
the undo-group pair (aeQuickGroupBegin / aeQuickGroupEnd).

How it works (same logic as the Premiere worktree's editing/repeat.py)
- An ae.core.AFTER_RUN hook remembers the last command or tool that CHANGED the project: kind, name, slots/args, the
  layers it hit, the time. A change is: ctx.steps > 0 (ctx.change was used) or a new ae.core.HISTORY entry (ctx.group
  was used). Reads, time navigation, selection and our own ae_repeat_* commands are never remembered. Expires after 30 min.
- Layers it hit: ctx.ae_targets when the handler set it (the quick commands do, from the host's reply), else the
  selected layers of a snapshot the request already had, else unknown, which means "whatever is selected now".
- "again" runs the handler again on the current selection (when nothing is selected and layers were remembered, those
  are selected first). "same on the next layer" selects the layers one below (or above) the remembered ones. "all selected"
  / "all text layers" selects them and runs the handler ONCE (handlers act on every selected layer); a handler that
  insists on one layer is looped inside ONE After Effects undo group instead.
- "more"/"less" step the numeric slot, see NUDGE.

UNVERIFIED (needs the real app): that an undo group opened by aeQuickGroupBegin stays open across evalScript calls
(checked by tools/smoke_checks/ae_quick.py).
"""
from __future__ import annotations

import contextlib
import copy
import json
import re
import threading
import time

from . import core
from .core import HISTORY, SkillError, command, num, tool

TTL = 30 * 60.0
_LOCK = threading.Lock()
_STATE: dict[str, dict] = {}           # comp id (or "?") -> record
_NEWEST: list[str] = []                # key of the newest record
_SEEN: list = [None]                   # the last HISTORY entry the hook has looked at


def _now() -> float:
    return time.time()


# ================================================================ nudge tables

# command or tool name -> (slot, mode, step) or a list of such rows (the first whose slot was given wins).
#   mode "rel": the command is relative ("move left 50"): "more" runs it again with the same delta, "less" runs the
#               opposite (INVERSE name, FLIP direction slot) with half the delta.
#   mode "abs": the slot is an absolute value: "more" = value * (1 + step), "less" = value * (1 - step).
NUDGE: dict[str, object] = {
    "ae_q_scale_to": ("n", "abs", 0.2),
    "ae_q_bigger": ("n", "rel", 1.0),
    "ae_q_smaller": ("n", "rel", 1.0),
    "ae_q_move": ("n", "rel", 1.0),
    "ae_q_rotate": ("n", "rel", 1.0),
    "ae_q_rotate_to": ("n", "abs", 0.2),
    "ae_q_opacity": ("n", "abs", 0.2),
}
INVERSE = {"ae_q_bigger": "ae_q_smaller", "ae_q_smaller": "ae_q_bigger"}
DEFAULT_VALUE = {"ae_q_bigger": 20.0, "ae_q_smaller": 20.0, "ae_q_move": 10.0}      # what the command does with no number
LIMITS = {"ae_q_opacity": (0.0, 100.0)}
# a direction slot whose opposite is what "less" means
OPPOSITE = {"left": "right", "right": "left", "up": "down", "down": "up", "clockwise": "counterclockwise",
            "counterclockwise": "clockwise", "cw": "ccw", "ccw": "cw"}
_SIGNED = {"ae_q_rotate_to": "sign", "ae_q_rotate": "sign"}        # the number carries a separate "-"/"minus" slot

# names never remembered: reads, navigation, selection, menu commands, and repeat itself
_SKIP = re.compile(r"^(?:ae_repeat|ae_go_to|ae_step_time|ae_next_|ae_work_area_|ae_what|ae_which|ae_list|ae_comp_length|ae_now_time|"
                   r"ae_connect|ae_setup|ae_q_(?:select|deselect|play|stop|preview|save|undo|redo|purge)|ae_select|ae_quick_probe|"
                   r"ae_render_status|ae_where|ae_alias)|(?:_info|_list|_status|_check|_probe)$")


def skipped(name: str) -> bool:
    return bool(_SKIP.search(name or ""))


# ================================================================ number helpers

_NUM_RX = re.compile(r"[-+]?\d+(?:\.\d+)?")


def _val(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().lower()
    m = re.match(r"^(minus|negative)\s+(.*)$", s)
    if m:
        n = _val(m.group(2))
        return None if n is None else -n
    n = num(s)
    if n is not None:
        return n
    m = _NUM_RX.search(s)
    return float(m.group(0)) if m else None


def _fmt_num(x: float) -> str:
    s = f"{x:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _like(old, new: float):
    if isinstance(old, str) or old is None:
        return _fmt_num(new)
    if isinstance(old, int) and float(new).is_integer():
        return int(new)
    return round(new, 3)


def _rows(name: str, kind: str):
    rows = NUDGE.get(f"{name}#tool" if kind == "tool" and f"{name}#tool" in NUDGE else name)
    if rows is None:
        return None
    return [rows] if isinstance(rows, tuple) else list(rows)


def _entry(name: str, args: dict, kind: str):
    rows = _rows(name, kind)
    if rows is None:
        return None
    for r in rows:
        if args.get(r[0]) is not None:
            return r
    return rows[0]


def _negative(args: dict) -> bool:
    """A rotate slot set that turns counterclockwise: a '-' sign, or a left/counterclockwise direction."""
    d = str(args.get("dir") or "").replace("-", "").replace(" ", "")
    return bool(args.get("sign")) or d in ("left", "ccw") or d.startswith(("counter", "anti"))


def step_args(kind: str, name: str, args: dict, direction: str, scale: float | None = None):
    """The (name, args) that "a bit more" / "a bit less" runs. direction: more|less. SkillError when there is no number."""
    args = dict(args)
    ent = _entry(name, args, kind)
    if ent is None:
        raise SkillError(f"the last thing I did ({name.replace('_', ' ')}) has no number I can make more or less; "
                         "say the new value instead")
    slot, mode, step = ent
    if scale is not None:
        step = float(scale) * (1 if step >= 0 else -1)
    v = _val(args.get(slot))
    if v is None and name in DEFAULT_VALUE:
        v = DEFAULT_VALUE[name]
    pretty = name.replace("_", " ")
    if mode == "abs":
        if v is None:
            raise SkillError(f"the last {pretty} had no number I can step; say the value")
        if name in _SIGNED and _negative(args):
            v = -v
        if v == 0:
            raise SkillError("the last value was zero, so a bit more or less of it is still zero; say the number you want")
        new = v * (1 + step) if direction == "more" else v * (1 - step)
        lo, hi = LIMITS.get(name, (None, None))
        if lo is not None:
            new = min(hi, max(lo, new))
        if abs(new - v) < 1e-9:
            raise SkillError(f"it is already at the limit ({_fmt_num(v)})")
        if name in _SIGNED:
            args.pop(_SIGNED[name], None)
            args[slot] = _like(args.get(slot), abs(new))
            if new < 0:
                args[_SIGNED[name]] = "-"
        else:
            args[slot] = _like(args.get(slot), new)
        return name, args
    if v is None:
        raise SkillError(f"the last {pretty} had no number, so I cannot say how much more or less; say the amount")
    if direction == "more":
        if scale is not None:                                          # "a lot more": a bigger step than the last one
            args[slot] = _like(args.get(slot), abs(v) * (1 + abs(step)))
        else:
            args[slot] = _like(args.get(slot), abs(v)) if args.get(slot) is not None else _fmt_num(abs(v))
        return name, args
    half = abs(v) / 2.0
    out = {k: x for k, x in args.items() if x is not None}
    out[slot] = _like(args.get(slot), half)
    inv = INVERSE.get(name)
    if inv:
        return inv, {slot: out[slot]}
    if name == "ae_q_move":
        out["dir"] = OPPOSITE.get(str(args.get("dir")), "left")
        return name, out
    if name == "ae_q_rotate":
        was_ccw = _negative(args)
        out.pop("sign", None)
        out["dir"] = "clockwise" if was_ccw else "counterclockwise"
        return name, out
    raise SkillError(f"I do not know the opposite of {pretty}; undo it and say the amount")


# ================================================================ remembering

def _comp_key(ctx) -> str:
    snap = getattr(ctx, "_snap", None)
    c = (snap or {}).get("comp") or {}
    return str(c.get("id") if c.get("id") is not None else "?")


def _cached_targets(ctx) -> list[dict] | None:
    snap = getattr(ctx, "_snap", None)
    if not snap:
        return None
    rows = [{"index": l["index"], "name": l.get("name", "")} for l in snap.get("layers") or [] if l.get("selected")]
    return rows or None


def _new_history() -> bool:
    items = HISTORY.items
    top = items[-1] if items else None
    fresh = top is not None and top is not _SEEN[0]
    _SEEN[0] = top
    return fresh


def _after(kind, name, args, ctx, result=None):
    """core.AFTER_RUN hook: remember a command/tool that changed the project."""
    try:
        fresh = _new_history()
        if skipped(name) or not (getattr(ctx, "steps", 0) or fresh):
            return
        rec = {"kind": kind, "name": name, "args": copy.deepcopy(dict(args or {})), "t": _now(), "comp": _comp_key(ctx),
               "targets": (copy.deepcopy(ctx.ae_targets) if getattr(ctx, "ae_targets", None) is not None else _cached_targets(ctx))}
        with _LOCK:
            _STATE[rec["comp"]] = rec
            _NEWEST[:] = [rec["comp"]]
    except Exception:  # noqa: BLE001  remembering must never break the command that just worked
        return


def install() -> None:
    if _after not in core.AFTER_RUN:
        core.AFTER_RUN.append(_after)


def forget() -> None:
    with _LOCK:
        _STATE.clear()
        _NEWEST.clear()
    _SEEN[0] = HISTORY.items[-1] if HISTORY.items else None


def last(ctx) -> dict:
    with _LOCK:
        key = _comp_key(ctx)
        if key == "?" or key not in _STATE:
            key = _NEWEST[0] if _NEWEST else None
        rec = _STATE.get(key) if key else None
        if rec and _now() - rec["t"] > TTL:
            _STATE.pop(key, None)
            rec = None
    if not rec:
        raise SkillError("I have nothing to repeat yet (or it was more than 30 minutes ago); do the edit first")
    return rec


def _remember(rec: dict, name: str, args: dict, targets) -> None:
    with _LOCK:
        new = dict(rec, name=name, args=copy.deepcopy(args), targets=targets or rec.get("targets"), t=_now())
        _STATE[rec["comp"]] = new
        _NEWEST[:] = [rec["comp"]]


install()


# ================================================================ running

def _nested_group(ctx):
    @contextlib.contextmanager
    def g(label, *a, **k):
        try:
            yield ctx
        finally:
            ctx.stale()
    return g


@contextlib.contextmanager
def one_unit(ctx, label: str):
    """ONE Nimbus group for everything inside: handlers' own groups fold into it (one undo unit)."""
    real = ctx.group
    with real(label):
        ctx.group = _nested_group(ctx)
        try:
            yield
        finally:
            ctx.__dict__.pop("group", None)


def _reply(r) -> str:
    if isinstance(r, str):
        return r
    if isinstance(r, dict):
        for k in ("say", "text", "message", "summary"):
            if isinstance(r.get(k), str):
                return r[k]
    return "done"


def execute(ctx, kind: str, name: str, args: dict) -> str:
    """Run the remembered handler again (directly, not through run_command, so it is not remembered twice)."""
    if kind == "command":
        cmd = next((c for c in core.COMMANDS if c.name == name), None)
        if cmd is None:
            raise SkillError(f"the command {name!r} is not available any more")
        return _reply(cmd.handler(ctx, **args))
    t = core.TOOLS.get(name)
    if t is None:
        raise SkillError(f"the skill {name!r} is not available any more")
    code = t.handler.__code__
    allowed = code.co_varnames[1:code.co_argcount]
    return _reply(t.handler(ctx, **{k: v for k, v in args.items() if k in allowed}))


def _host(ctx, fn: str, args: dict, timeout: float = 15.0):
    try:
        return ctx.ae(fn, args, timeout)
    except SkillError as e:
        raise SkillError(re.sub(r"^ae[A-Z]\w* failed: ", "", str(e))) from None


def select_layers(ctx, indexes: list[int]) -> list[dict]:
    r = _host(ctx, "aeQuickLayer", {"specJson": json.dumps({"op": "select", "layers": list(indexes)})})
    ctx.stale()
    if isinstance(r, dict) and r.get("verified") is False:
        raise SkillError("asked After Effects to select those layers but the selection did not change")
    return [dict(x) for x in (r or {}).get("layers") or []]


def _label(rows: list[dict] | None) -> str:
    if not rows:
        return "the selected layers"
    if len(rows) == 1:
        return f"layer {rows[0].get('index')} ({rows[0].get('name')})"
    return f"{len(rows)} layers ({', '.join(str(r.get('name') or r.get('index')) for r in rows[:3])}{', ...' if len(rows) > 3 else ''})"


_NEEDS_ONE = re.compile(r"which one|which layer|\b\d+ layers\b|exactly one|only one layer|one layer at a time", re.I)


def _run(ctx, rec: dict, name: str, args: dict, label: str, targets: list[dict] | None) -> tuple[str, list[dict] | None]:
    """The handler once inside one Nimbus group; (reply, layers it reports having hit)."""
    ctx.ae_targets = None
    with one_unit(ctx, f"Repeat: {label}"):
        reply = execute(ctx, rec["kind"], name, args)
    return reply, getattr(ctx, "ae_targets", None) or targets


def _loop(ctx, rec: dict, name: str, args: dict, label: str, targets: list[dict]) -> str:
    """Per layer, all inside ONE After Effects undo group (and one Nimbus group)."""
    _host(ctx, "aeQuickGroupBegin", {"label": f"Nimbus repeat: {label}"})
    replies = []
    start = ctx.steps
    try:
        with one_unit(ctx, f"Repeat: {label}"):
            for t in targets:
                select_layers(ctx, [t["index"]])
                ctx.ae_targets = None
                replies.append(execute(ctx, rec["kind"], name, args))
            select_layers(ctx, [t["index"] for t in targets])
            ctx.steps = start + 1             # the held-open After Effects group is ONE undo entry, however many layers
    finally:
        with contextlib.suppress(Exception):
            ctx.ae("aeQuickGroupEnd", {}, 10)
    return replies[-1] if replies else "done"


def _targets_now(ctx) -> list[dict]:
    snap = ctx.snapshot(light=True)
    rows = [{"index": l["index"], "name": l.get("name", "")} for l in snap.get("layers") or [] if l.get("selected")]
    if not rows:
        raise SkillError("nothing is selected, select the layers first")
    return rows


def op_again(ctx, direction: str | None = None, scale=None) -> str:
    rec = last(ctx)
    name, args = rec["name"], rec["args"]
    label = name.replace("_", " ")
    if direction:
        name, args = step_args(rec["kind"], name, args, direction, _scale(scale))
        label = f"{rec['name'].replace('_', ' ')} a bit {direction}"
    try:
        reply, hit = _run(ctx, rec, name, args, label, rec.get("targets"))
    except SkillError as e:
        if "no layer is selected" not in str(e) or not rec.get("targets"):
            raise
        select_layers(ctx, [t["index"] for t in rec["targets"]])           # nothing selected any more: the same layers again
        reply, hit = _run(ctx, rec, name, args, label, rec.get("targets"))
    _remember(rec, name, args, hit)
    suffix = f"a bit {direction}" if direction else "again"
    return f"{_label(hit)} {suffix}: {reply}"


def _scale(v):
    n = _val(v) if v is not None else None
    return None if n is None or n <= 0 else n


def op_neighbour(ctx, d: str) -> str:
    rec = last(ctx)
    step = 1 if d in ("next", "below") else -1
    base = rec.get("targets") or _targets_now(ctx)
    snap = ctx.snapshot(light=True)
    count = int((snap.get("comp") or {}).get("numLayers") or len(snap.get("layers") or []))
    moved = [t["index"] + step for t in base]
    if min(moved) < 1 or max(moved) > count:
        raise SkillError(f"there is no layer {'below' if step > 0 else 'above'} {_label(base)}")
    chosen = select_layers(ctx, moved)
    reply, hit = _run(ctx, rec, rec["name"], rec["args"], rec["name"].replace("_", " "), chosen)
    _remember(rec, rec["name"], rec["args"], hit or chosen)
    return f"{_label(hit or chosen)}: {reply}"


def op_all(ctx, what: str) -> str:
    rec = last(ctx)
    w = re.sub(r"\s+", " ", (what or "").strip().lower())
    if re.fullmatch(r"(?:(?:all|every|each)(?: of)?(?: the)? )?(?:selected|these|them)(?: layers?| ones)?", w):
        targets = _targets_now(ctx)
    else:
        from . import resolve
        rows = resolve.layers(ctx, w)
        targets = [{"index": r["index"], "name": r.get("name", "")} for r in rows]
        if not targets:
            raise SkillError("no layers match that")
        select_layers(ctx, [t["index"] for t in targets])
    name, args = rec["name"], rec["args"]
    label = f"{name.replace('_', ' ')} on {len(targets)} layer{'s' if len(targets) != 1 else ''}"
    try:
        reply, hit = _run(ctx, rec, name, args, label, targets)
    except SkillError as e:
        if len(targets) < 2 or not _NEEDS_ONE.search(str(e)):
            raise
        reply, hit = _loop(ctx, rec, name, args, label, targets), targets          # a one-layer handler: loop in one group
    _remember(rec, name, args, targets)
    return f"{_label(targets)}: {reply}"


# ================================================================ phrases

_VERB = r"(?:same|do that|repeat(?: that)?|do the same|again|same thing)"


@command("ae_repeat_again", r"(?:do (?:it|that) |repeat (?:that |it )?|go )?again", r"repeat(?: that| it| the last (?:thing|one|command))?",
         r"(?:do|run) (?:that|it) (?:once more|one more time)", r"once more", r"one more time", r"same again", r"do the same(?: thing)? again",
         examples=["again", "do that again", "repeat that", "once more", "one more time"], priority=3)
def again(ctx):
    return op_again(ctx)


@command("ae_repeat_more", r"(?:a )?(?:bit|little|touch|tad|slightly|even) more", r"more", r"(?P<big>(?:a )?lot|much|way) more", examples=["a bit more", "a little more", "more", "a lot more"], priority=3)
def more(ctx, big=None):
    return op_again(ctx, "more", 1.0 if big else None)


@command("ae_repeat_less", r"(?:a )?(?:bit|little|touch|tad|slightly|even) less", r"less", r"(?P<big>(?:a )?lot|much|way) less", examples=["a bit less", "a little less", "less", "a lot less"], priority=3)
def less(ctx, big=None):
    return op_again(ctx, "less", 0.5 if big else None)


@command("ae_repeat_next_layer", rf"{_VERB} (?:on|to|for|with) (?:the )?(?P<d>next|previous|prev) layer",
         rf"{_VERB} (?:on|to|for|with) (?:the )?layer (?P<d>below|above)",
         rf"{_VERB} (?:on|to|for|with) the (?P<d>next|previous) one", examples=["same on the next layer", "do that on the previous layer",
                                                                                  "same for the layer below"], priority=3)
def next_layer(ctx, d):
    return op_neighbour(ctx, d if d != "prev" else "previous")


@command("ae_repeat_all", rf"{_VERB} (?:on|to|for|with) (?P<what>(?:all|every|each|everything|the selected|selected|these|them).*)",
         examples=["do that to all selected", "same on all text layers", "do that to all text layers", "repeat that on every layer"], priority=3)
def all_layers(ctx, what):
    return op_all(ctx, what)


# ================================================================ the AI tool

@tool("ae_repeat", "Repeat the last After Effects change: again, a bit more, a bit less, next or previous layer, all selected.",
      {"action": "again|more|less|next|previous|all", "target": "for all: 'selected' or a layer phrase such as 'all text layers'"},
      ["repeat", "again", "bit more", "bit less"])
def repeat_tool(ctx, action="again", target="selected"):
    if action == "again":
        return {"message": op_again(ctx)}
    if action in ("more", "less"):
        return {"message": op_again(ctx, action)}
    if action in ("next", "previous"):
        return {"message": op_neighbour(ctx, action)}
    if action == "all":
        return {"message": op_all(ctx, target or "selected")}
    raise SkillError("action is again, more, less, next, previous or all")
