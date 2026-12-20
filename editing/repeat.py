"""Repeat skill: "again", "a bit more", "a bit less", "same on the next clip", "do that to all clips on v2".

Pure Python on top of the other skills. Nothing here talks to Premiere except ctx.pp("setPlayheadPosition"),
ctx.selected()/ctx.timeline() reads and the selection skill's nimbusSelectionApply call; the repeated work is the
original command or tool handler run again.

How it works
- An editing.core.AFTER_RUN hook remembers the last successful command/tool that changed the sequence (ctx.steps > 0):
  kind, name, slots/args, the clips it hit, and the time. State is per sequence id and expires after 30 minutes.
  Read-only commands, selection, undo and our own repeat_* commands are never remembered.
- When editing.core has no AFTER_RUN yet, run_command/run_tool are wrapped at import; the wrap removes itself (and
  registers the hook) as soon as core.AFTER_RUN exists.
- A repeat runs the remembered handler again inside ONE ctx.group (nested groups of the handler are folded into it), so
  "undo that" takes back the whole repeat, including an "all clips on V2" loop, and one snapshot covers it.
- "more"/"less" step the numeric slot, see NUDGE below.

UNVERIFIED (needs the real app): that Premiere keeps the playhead where setPlayheadPosition puts it between the
select and the handler (checked by tools/smoke_checks/pr_repeat.py).
"""
from __future__ import annotations

import contextlib
import copy
import math
import re
import sys
import threading
import time

from . import core
from .core import SkillError, command, num, tool

TTL = 30 * 60.0      # a remembered command expires after this many seconds
EPS = 1e-4
NAME_LIMIT = 3

_LOCK = threading.Lock()
_STATE: dict[str, dict] = {}       # sequence id -> record


def _now() -> float:
    return time.time()


# ================================================================ nudge tables

# command or tool name -> (slot, mode, step) or a list of such rows (the first whose slot was given wins).
#   mode "rel": the command is relative ("louder by 3"): "more" runs it again with the same delta, "less" runs the
#               opposite command (INVERSE) with half the delta.
#   mode "relx": like rel, but the value is a factor (speed 2x): "less" uses the square root of the factor.
#   mode "abs": the slot is an absolute value: "more" = value * (1 + step), "less" = value * (1 - step). A negative
#               step means a bigger number is *less* in the user's ears (a level of -6 dB: more = -4.8).
NUDGE: dict[str, object] = {
    # commands
    "gain_louder": ("db", "rel", 1.0),
    "gain_quieter": ("db", "rel", 1.0),
    "gain_set_level": ("db", "abs", -0.2),
    "fades_edge": ("amount", "abs", 0.2),
    "fades_both": ("amount", "abs", 0.2),
    "zoom_in": [("pct", "rel", 1.0), ("to", "abs", 0.2)],
    "zoom_out": ("pct", "rel", 1.0),
    "zoom_set": ("n", "abs", 0.2),
    "zoom_nudge": ("n", "rel", 1.0),
    "speed_up": ("amount", "relx", 1.0),
    "speed_slow": ("amount", "relx", 1.0),
    "speed_to": ("amount", "abs", 0.2),
    "clipprops_opacity": ("value", "abs", 0.2),
    "trim_off": ("n", "rel", 1.0),
    "trim_extend": ("n", "rel", 1.0),
    "trim_roll": ("n", "rel", 1.0),
    "trim_slip": ("n", "rel", 1.0),
    "trim_slide": ("n", "rel", 1.0),
    "transitions_set_length": [("secs", "abs", 0.2), ("frames", "abs", 0.2)],
    # tools
    "gain_adjust": [("by_db", "rel", 1.0), ("set_db", "abs", -0.2)],
    "zoom_punch": [("percent", "rel", 1.0), ("to_percent", "abs", 0.2)],
    "speed_set": ("speed", "abs", 0.2),
    "fades_apply": [("frames", "abs", 0.2), ("seconds", "abs", 0.2)],   # frames beats seconds in the skill
    "clipprops_set": ("opacity", "abs", 0.2),
    "trim_edge": [("frames", "rel", 1.0), ("seconds", "rel", 1.0)],
    "transitions_set_length#tool": [("seconds", "abs", 0.2), ("frames", "abs", 0.2)],
}
INVERSE = {"gain_louder": "gain_quieter", "gain_quieter": "gain_louder", "zoom_in": "zoom_out", "zoom_out": "zoom_in",
           "speed_up": "speed_slow", "speed_slow": "speed_up", "trim_off": "trim_extend", "trim_extend": "trim_off"}
# tools whose signed slot flips for the opposite direction (by_db -3 is quieter)
SIGNED = {"gain_adjust": "by_db", "zoom_punch": "percent"}
DEFAULT_VALUE = {"gain_louder": 3.0, "gain_quieter": 3.0, "gain_adjust": 3.0}   # what the command does with no number
LIMITS = {"clipprops_opacity": (0.0, 100.0), "clipprops_set": (0.0, 100.0)}

# names never remembered: read-only, navigation, selection, undo, and repeat itself
_SKIP = re.compile(r"^(?:repeat|undo|redo|selection|nav|go_?to|goto|history|status|list|next|prev|find|info|check|measure|peak|"
                   r"read|probe|help)|(?:_info|_list|_status|_check|_peak|_measure|_handles)$")


def skipped(name: str) -> bool:
    return bool(_SKIP.search(name or ""))


# ================================================================ number helpers

_NUM_RX = re.compile(r"[-+]?\d+(?:\.\d+)?")


def _val(v):
    """A slot value as a float ('4', 'minus 6', 'two', 6) or None."""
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
    """new as the same type the slot had (commands carry strings, tools numbers)."""
    if isinstance(old, str) or old is None:
        return _fmt_num(new)
    if isinstance(old, int) and float(new).is_integer():
        return int(new)
    return round(new, 3)


def _rows(name: str, kind: str) -> list[tuple] | None:
    rows = NUDGE.get(f"{name}#tool" if kind == "tool" and f"{name}#tool" in NUDGE else name)
    if rows is None:
        return None
    return [rows] if isinstance(rows, tuple) else list(rows)


def _entry(name: str, args: dict, kind: str):
    """(slot, mode, step) for what was given, the first row when none was; None when the name has no table row."""
    rows = _rows(name, kind)
    if rows is None:
        return None
    for r in rows:
        if args.get(r[0]) is not None:
            return r
    return rows[0]


# slots that widen a tool beyond the clip(s) it was first run on; dropped when the repeat targets other clips
WIDE_ARGS = ("track", "scope", "which")
# ripple default per name when the user said neither "ripple" nor "without ripple" (trim cuts ripple, extend does not)
_RIPPLE_DEFAULT = {"trim_off": True, "trim_extend": False}


def _normalise(kind: str, name: str, args: dict) -> dict:
    """Spoken slots that stand for a number: 'half a second' (transitions) is 0.5 seconds."""
    args = dict(args)
    if name == "transitions_set_length" and kind == "command" and args.get("half"):
        if args.get("secs") is None and args.get("frames") is None:
            args["secs"] = "0.5"
        args.pop("half", None)
    return args


def _ripple_slots(name: str, args: dict, to_name: str) -> dict:
    """rip / nr slots for the opposite trim command that keep the original's ripple behaviour."""
    if args.get("nr"):
        eff = False
    elif args.get("rip"):
        eff = True
    else:
        eff = _RIPPLE_DEFAULT.get(name, False)
    return {"rip": "ripple " if eff else None, "nr": None if eff else " without ripple"}


def step_args(kind: str, name: str, args: dict, direction: str, scale: float | None = None):
    """The (name, args) that "a bit more" / "a bit less" runs. direction: more|less. Raises SkillError when the last
    command has no number to step."""
    args = _normalise(kind, name, args)
    ent = _entry(name, args, kind)
    if ent is None:
        raise SkillError(f"the last thing I did ({name.replace('_', ' ')}) has no number I can make more or less; "
                         "say the new value, for example 'undo that and try 40'")
    slot, mode, step = ent
    if scale is not None:
        step = float(scale) * (1 if step >= 0 else -1)
    v = _val(args.get(slot))
    if v is None and name in DEFAULT_VALUE and slot in ("db", "by_db"):
        v = DEFAULT_VALUE[name]
        if name in ("gain_louder", "gain_quieter") and args.get("amt"):    # "a bit" / "a lot": the skill's own size
            try:
                from .gain import amount_db
                v = amount_db(None, args.get("amt"))
            except Exception:  # noqa: BLE001
                pass
    if mode == "abs":
        if v is None:
            raise SkillError(f"the last {name.replace('_', ' ')} used the default, not a number I can step; "
                             "say the value, for example 'undo that and try 40'")
        if v == 0:
            raise SkillError("the last value was zero, so a bit more or less of it is still zero; say the number you want")
        new = v * (1 + step) if direction == "more" else v * (1 - step)
        lo, hi = LIMITS.get(name, (None, None))
        if lo is not None:
            new = min(hi, max(lo, new))
        if abs(new - v) < 1e-9:
            raise SkillError(f"it is already at the limit ({_fmt_num(v)})")
        args[slot] = _like(args.get(slot), new)
        return name, args
    if direction == "more":              # same delta again
        return name, args
    # less: the opposite move, half as big
    if v is None:
        raise SkillError(f"the last {name.replace('_', ' ')} had no number, so I cannot say how much less; "
                         "undo it and say the amount")
    if mode == "relx" and not str(args.get("unit") or "").strip().startswith(("%", "p")) and v > 1:
        half = math.sqrt(v)
    else:
        half = abs(v) / 2.0
    if kind == "tool" and name in SIGNED:
        args[SIGNED[name]] = _like(args.get(SIGNED[name]), -v / 2.0)
        return name, args
    if kind == "tool" and name == "trim_edge":
        was_trim = str(args.get("action") or "trim").lower().startswith("trim")
        if args.get("ripple") is None:       # trim ripples and extend does not by default: keep what the user had
            args["ripple"] = was_trim
        args["action"] = "extend" if was_trim else "trim"
        args[slot] = _like(args.get(slot), max(1.0, round(half)) if slot == "frames" else half)
        return name, args
    inv = INVERSE.get(name)
    if inv is None:
        raise SkillError(f"I do not know the opposite of {name.replace('_', ' ')}; undo it and say the amount")
    out = {k: v2 for k, v2 in args.items() if k in (slot, "unit", "edge", "opts") and v2 is not None}
    if name in _RIPPLE_DEFAULT:
        out.update({k: v2 for k, v2 in _ripple_slots(name, args, inv).items() if v2 is not None})
    out[slot] = _like(args.get(slot), half)
    return inv, out


def set_value(kind: str, name: str, args: dict, value: float):
    """'undo that and try N': the same command with its number replaced."""
    args = _normalise(kind, name, args)
    ent = _entry(name, args, kind)
    if ent is None:
        raise SkillError(f"{name.replace('_', ' ')} has no number to replace; repeat it with 'again' instead")
    slot = ent[0]
    for r in _rows(name, kind) or []:
        if r[0] != slot:
            args.pop(r[0], None)
    args[slot] = _like(args.get(slot), float(value))
    return name, args


# ================================================================ remembering

def _seq_key(tl: dict) -> str:
    return str(tl.get("id") or tl.get("name") or "sequence")


def fmt_tc(s: float) -> str:
    s = max(0.0, float(s))
    return f"{int(s // 60):02d}:{int(s % 60):02d}"


def _tlabel(kind: str, i: int) -> str:
    return f"{'V' if kind == 'video' else 'A'}{i + 1}"


def _row(kind: str, t: dict, c: dict) -> dict:
    return {"kind": kind, "trackType": kind, "track": t["index"], "index": c["index"], "name": c.get("name", ""),
            "nodeId": c.get("nodeId"), "start": float(c["start"]), "end": float(c["end"])}


def resolve(ctx, tl: dict | None = None) -> list[dict]:
    """The clips 'this' means right now: selected video clips, else selected audio clips, else the clip under the
    playhead. [] when there is none (the playhead sits on a gap)."""
    tl = tl or ctx.timeline()
    for kind in ("video", "audio"):
        rows = [_row(kind, t, c) for t in tl["tracks"][kind] for c in t["clips"] if c.get("selected")]
        if rows:
            return rows
    p = float(tl.get("playhead") or 0)
    for kind in ("video", "audio"):
        order = reversed(tl["tracks"][kind]) if kind == "video" else tl["tracks"][kind]
        for t in order:
            for c in t["clips"]:
                if c["start"] - 1e-6 <= p < c["end"] - 1e-6 and c.get("enabled", True):
                    return [_row(kind, t, c)]
    return []


def describe(ctx, target: dict) -> str:
    d = getattr(ctx, "describe", None)
    if callable(d):
        try:
            return str(d(target))
        except Exception:  # noqa: BLE001
            pass
    return f"{target.get('name') or 'clip'} at {fmt_tc(target['start'])} on {_tlabel(target['kind'], target['track'])}"


def describe_all(ctx, rows: list[dict]) -> str:
    if not rows:
        return "nothing"
    first = describe(ctx, rows[0])
    return first if len(rows) == 1 else f"{first} and {len(rows) - 1} more"


def _hist_top():
    items = getattr(getattr(core, "HISTORY", None), "items", None)
    return items[-1] if items else None


def _after(kind, name, args, ctx, result=None):
    """core.AFTER_RUN hook: remember a successful command/tool that changed the sequence."""
    try:
        if skipped(name) or not getattr(ctx, "steps", 0) or not getattr(ctx, "safety", True):
            return
        tl = ctx.timeline()
        rec = {"kind": kind, "name": name, "args": copy.deepcopy(dict(args or {})), "targets": resolve(ctx, tl),
               "t": _now(), "seq": _seq_key(tl), "hist": _hist_top()}
        with _LOCK:
            _STATE[rec["seq"]] = rec
    except Exception:  # noqa: BLE001  - remembering must never break the command that just worked
        return


def forget(seq: str | None = None) -> None:
    with _LOCK:
        if seq is None:
            _STATE.clear()
        else:
            _STATE.pop(seq, None)


def last(ctx) -> dict:
    tl = ctx.timeline()
    key = _seq_key(tl)
    with _LOCK:
        rec = _STATE.get(key)
        if rec and _now() - rec["t"] > TTL:
            _STATE.pop(key, None)
            rec = None
    if not rec:
        raise SkillError("I have nothing to repeat on this sequence yet (or it was more than 30 minutes ago); do the edit first")
    return rec


def _remember(ctx, rec: dict, name: str, args: dict, targets: list[dict]) -> None:
    ctx.stale()
    new = dict(rec, name=name, args=copy.deepcopy(args), targets=targets or rec["targets"], t=_now(), hist=_hist_top())
    with _LOCK:
        _STATE[rec["seq"]] = new


# ---- hook installation (wrap run_command/run_tool until core has AFTER_RUN)

_ORIG: dict[str, object] = {}


def _wrap_command(orig):
    def run_command(cmd, slots, ctx=None):
        ctx = ctx or core.Context()
        r = orig(cmd, slots, ctx)
        _after_wrapped("command", cmd.name, dict(slots or {}), ctx, r)
        return r
    return run_command


def _wrap_tool(orig):
    def run_tool(name, args, ctx=None):
        ctx = ctx or core.Context()
        r = orig(name, args, ctx)
        _after_wrapped("tool", name, dict(args or {}), ctx, r)
        return r
    return run_tool


def _after_wrapped(kind, name, args, ctx, result):
    if hasattr(core, "AFTER_RUN"):       # core caught up: stop wrapping, let core call the hook from now on
        _uninstall()
        if _after not in core.AFTER_RUN:
            core.AFTER_RUN.append(_after)
        return
    _after(kind, name, args, ctx, result)


def _targets_of_package():
    pkg = sys.modules.get(__package__ or "editing")
    return pkg


def install() -> str:
    """Register the hook: AFTER_RUN when core has it, else wrap run_command/run_tool. Returns "hook" or "wrap"."""
    if hasattr(core, "AFTER_RUN"):
        if _after not in core.AFTER_RUN:
            core.AFTER_RUN.append(_after)
        return "hook"
    if _ORIG:
        return "wrap"
    pkg = _targets_of_package()
    for attr, wrapper in (("run_command", _wrap_command), ("run_tool", _wrap_tool)):
        orig = getattr(core, attr)
        _ORIG[attr] = orig
        w = wrapper(orig)
        setattr(core, attr, w)
        if pkg is not None and getattr(pkg, attr, None) is orig:
            setattr(pkg, attr, w)
    return "wrap"


def _uninstall() -> None:
    pkg = _targets_of_package()
    for attr, orig in list(_ORIG.items()):
        w = getattr(core, attr)
        setattr(core, attr, orig)
        if pkg is not None and getattr(pkg, attr, None) is w:
            setattr(pkg, attr, orig)
    _ORIG.clear()


# ================================================================ running

def _nested_group(ctx):
    @contextlib.contextmanager
    def g(label, snapshot=True):
        try:
            yield ctx
        finally:
            ctx.stale()
    return g


@contextlib.contextmanager
def one_unit(ctx, label: str):
    """ONE group for everything inside: handlers' own groups fold into it (one undo unit, one snapshot)."""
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
    """Run the remembered handler again (directly: not through run_command, so it is not remembered twice)."""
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


def _question(ctx, tl: dict) -> SkillError:
    """Nothing selected and the playhead is on a gap: ask which clip, naming the nearest on each side."""
    p = float(tl.get("playhead") or 0)
    left = right = None
    for kind in ("video", "audio"):
        for t in tl["tracks"][kind]:
            for c in t["clips"]:
                if c["end"] <= p + 1e-6 and (left is None or c["end"] > left[1]["end"]):
                    left = (kind, c, t)
                if c["start"] >= p - 1e-6 and (right is None or c["start"] < right[1]["start"]):
                    right = (kind, c, t)

    def nm(x):
        return f"{x[1].get('name') or 'a clip'} on {_tlabel(x[0], x[2]['index'])} ({fmt_tc(x[1]['start'])})"
    if left and right:
        near = f"the nearest are {nm(left)} on the left and {nm(right)} on the right"
    elif left or right:
        near = f"the nearest is {nm(left or right)}"
    else:
        near = "the timeline has no clips"
    return SkillError(f"Which clip? Nothing is selected and the playhead at {fmt_tc(p)} is on a gap; {near}. Select one and say it again.")


def current(ctx) -> list[dict]:
    tl = ctx.timeline()
    rows = resolve(ctx, tl)
    if not rows:
        raise _question(ctx, tl)
    return rows


def _select_rows(ctx, rows: list[dict], playhead: float | None = None) -> None:
    from . import selection
    res = selection._apply(ctx, [selection.ref(r["kind"], r["track"], {"index": r["index"], "name": r["name"],
                                                                       "start": r["start"], "end": r["end"]}) for r in rows])
    if isinstance(res, dict) and not res.get("verified", True):     # Premiere's read-back, not our request
        raise SkillError(f"Premiere would not select {describe_all(ctx, rows)} (it selected {res.get('matched', 0)} of "
                         f"{res.get('requested', len(rows))}); nothing was repeated there")
    if playhead is not None:
        ctx.pp("setPlayheadPosition", {"seconds": float(playhead)})
    ctx.stale()


def _narrow(args: dict) -> dict:
    """The remembered args for a repeat that picks its own clips: a whole-track / whole-sequence scope would edit
    far more than the one clip we just selected."""
    return {k: v for k, v in args.items() if k not in WIDE_ARGS}


def _refind(ctx, r: dict) -> dict:
    """The row for this clip as the timeline is NOW (earlier edits in a loop can move or renumber clips): same nodeId,
    else same index with the same name. Raises when it is not there any more."""
    ctx.stale()
    tl = ctx.timeline()
    t = next((t for t in tl["tracks"][r["kind"]] if t["index"] == r["track"]), None)
    clips = t["clips"] if t else []
    c = None
    if r.get("nodeId"):
        c = next((c for c in clips if c.get("nodeId") == r["nodeId"]), None)
    if c is None:
        c = next((c for c in clips if c["index"] == r["index"] and c.get("name", "") == r["name"]), None)
    if c is None:
        raise SkillError(f"{r['name'] or 'a clip'} on {_tlabel(r['kind'], r['track'])} moved while I was working")
    return _row(r["kind"], t, c)


def _num_scale(scale):
    v = _val(scale)
    return None if v is None or v <= 0 else v


def _rerun_current(ctx, rec: dict, name: str, args: dict, label: str, suffix: str) -> str:
    targets = current(ctx)
    with one_unit(ctx, f"Repeat: {label}"):
        reply = execute(ctx, rec["kind"], name, args)
    _remember(ctx, rec, name, args, targets)
    return f"{describe_all(ctx, targets)} {suffix}: {reply}"


def op_again(ctx) -> str:
    rec = last(ctx)
    return _rerun_current(ctx, rec, rec["name"], rec["args"], rec["name"].replace("_", " "), "again")


def op_step(ctx, direction: str, scale=None) -> str:
    rec = last(ctx)
    current(ctx)         # ask which clip before changing anything
    name, args = step_args(rec["kind"], rec["name"], rec["args"], direction, _num_scale(scale))
    return _rerun_current(ctx, rec, name, args, f"{rec['name'].replace('_', ' ')} a bit {direction}",
                          f"a bit {direction}")


def op_try(ctx, value) -> str:
    v = _val(value)
    if v is None:
        raise SkillError(f"I did not understand the value {value!r}")
    rec = last(ctx)
    name, args = set_value(rec["kind"], rec["name"], rec["args"], v)
    current(ctx)         # ask which clip BEFORE taking anything back
    if rec.get("hist") is not None and _hist_top() is not rec["hist"]:
        raise SkillError("something else was done after that edit, so I will not undo it blind; undo what you want first, "
                         "then say it again")
    try:
        from . import undo
    except ImportError as e:  # pragma: no cover
        raise SkillError("the undo skill is not available") from e
    undo.undo_ops(ctx, "last", 1)
    ctx.stale()
    reply = _rerun_current(ctx, rec, name, args, f"{rec['name'].replace('_', ' ')} at {_fmt_num(v)}", f"retried at {_fmt_num(v)}")
    return "Undid it. " + reply


def _neighbour(ctx, rec: dict, step: int) -> dict:
    tl = ctx.timeline()
    here = current(ctx)
    base = here[0]
    track = next((t for t in tl["tracks"][base["kind"]] if t["index"] == base["track"]), None)
    clips = sorted(track["clips"], key=lambda c: c["start"]) if track else []
    if step > 0:
        nxt = next((c for c in clips if c["start"] > base["start"] + EPS), None)
    else:
        nxt = next((c for c in reversed(clips) if c["start"] < base["start"] - EPS), None)
    if nxt is None:
        where = "last" if step > 0 else "first"
        raise SkillError(f"{base['name'] or 'this clip'} is the {where} clip on {_tlabel(base['kind'], base['track'])}")
    return _row(base["kind"], track, nxt)


def op_neighbour(ctx, step: int) -> str:
    rec = last(ctx)
    target = _neighbour(ctx, rec, step)
    with one_unit(ctx, f"Repeat: {rec['name'].replace('_', ' ')} on the {'next' if step > 0 else 'previous'} clip"):
        _select_rows(ctx, [target], playhead=target["start"])
        reply = execute(ctx, rec["kind"], rec["name"], _narrow(rec["args"]))
    _remember(ctx, rec, rec["name"], rec["args"], [target])
    return f"{describe(ctx, target)} on the {'next' if step > 0 else 'previous'} clip: {reply}"


def _scope_rows(ctx, rec: dict, scope: str) -> tuple[list[dict], str]:
    """The clips an 'all' repeat covers and a phrase for them."""
    tl = ctx.timeline()
    s = (scope or "selected").strip().lower()
    m = re.match(r"^(?:track[: ]*)?(?P<t>[va]\s*\d+|(?:video|audio)(?: track)? \d+|track \d+)$", s)
    if m:
        tr = core.track(m.group("t"))
        if not tr or tr[1] >= len(tl["tracks"][tr[0]]):
            raise SkillError(f"there is no {m.group('t').upper().replace(' ', '')} in this sequence")
        t = tl["tracks"][tr[0]][tr[1]]
        if t.get("locked"):
            raise SkillError(f"{_tlabel(tr[0], tr[1])} is locked")
        return [_row(tr[0], t, c) for c in t["clips"]], f"on {_tlabel(tr[0], tr[1])}"
    if s in ("selected", "selection", "all selected"):
        rows = [_row(k, t, c) for k in ("video", "audio") for t in tl["tracks"][k] for c in t["clips"] if c.get("selected")]
        vids = [r for r in rows if r["kind"] == "video"]
        return vids or rows, "selected"
    if s in ("same name", "same_name", "name"):
        want = (rec["targets"][0]["name"] if rec["targets"] else "").strip().lower()
        if not want:
            raise SkillError("the last edit had no clip name to match")
        rows = [_row("video", t, c) for t in tl["tracks"]["video"] for c in t["clips"]
                if str(c.get("name", "")).strip().lower() == want]
        return rows, f"named {rec['targets'][0]['name']}"
    m = re.match(r"^(?:label[: ]*)?(?P<c>[a-z]+)(?: label)?$", s)
    if m:
        from . import selection
        if selection.label_index(m.group("c")) is None:
            raise SkillError(f"{m.group('c')!r} is not a track, a name scope or a label colour; scopes are a track like v2, selected, same name, or a label colour")
        selection.select_label(ctx, m.group("c"))
        ctx.stale()
        tl = ctx.timeline()
        rows = [_row("video", t, c) for t in tl["tracks"]["video"] for c in t["clips"] if c.get("selected")]
        return rows, f"labelled {m.group('c')}"
    raise SkillError(f"I do not know the scope {scope!r}; use a track like v2, selected, same name, or a label colour")


def op_all(ctx, scope: str) -> str:
    rec = last(ctx)
    rows, what = _scope_rows(ctx, rec, scope)
    # last clip first: a ripple edit then only moves clips that are already done, so the start times and clip numbers of
    # the ones still to do stay what we read
    rows = sorted(rows, key=lambda r: (-r["start"], r["track"], r["kind"]))
    if not rows:
        raise SkillError(f"no clips {what} to repeat it on")
    play0 = float(ctx.timeline().get("playhead") or 0)
    n = len(rows)
    done = 0
    args = _narrow(rec["args"])
    with one_unit(ctx, f"Repeat: {rec['name'].replace('_', ' ')} on {n} clips"):
        try:
            for i, r in enumerate(rows):
                ctx.progress(f"{rec['name'].replace('_', ' ')}: clip {i + 1} of {n}")
                r = _refind(ctx, r) if i else r
                _select_rows(ctx, [r], playhead=r["start"])
                execute(ctx, rec["kind"], rec["name"], args)
                done += 1
        except SkillError as e:
            if done:
                raise SkillError(f"stopped after {done} of {n} clips ({what}): {e}. The {done} done are one undo step for Nimbus.") from e
            raise
        finally:
            if done:
                try:
                    back = []
                    for r in rows:
                        try:
                            back.append(_refind(ctx, r))
                        except SkillError:
                            pass
                    if back:
                        _select_rows(ctx, back, playhead=play0)
                except SkillError:
                    pass
    first = min(rows, key=lambda r: (r["start"], r["track"]))
    _remember(ctx, rec, rec["name"], rec["args"], [first])
    return f"{describe(ctx, first)} and the same on {n - 1} more: {rec['name'].replace('_', ' ')} done on {n} clips {what}"


def op_mode(ctx, mode: str, scale=None, scope=None) -> str:
    m = (mode or "again").strip().lower()
    if m in ("again", "same", "repeat"):
        return op_again(ctx)
    if m in ("more", "less"):
        return op_step(ctx, m, scale)
    if m in ("try", "value"):
        return op_try(ctx, scale)
    if m in ("next", "next_clip"):
        return op_neighbour(ctx, +1)
    if m in ("previous", "prev", "previous_clip"):
        return op_neighbour(ctx, -1)
    if m in ("all", "every"):
        return op_all(ctx, scope or "selected")
    raise SkillError(f"mode must be again, more, less, try, next, previous or all; got {mode!r}")


# ================================================================ instant commands

@command("repeat_again",
         r"(?:do (?:that|it|this|the same) again|again|same again|do (?:that|the same) one more time|one more time|ek (?:baar|bar) aur|"
         r"phir se|dobara|repeat (?:that|it|the last (?:edit|thing))|do it once more)",
         examples=["do that again", "same again", "ek baar aur", "repeat that"])
def repeat_again_cmd(ctx):
    return op_again(ctx)


@command("repeat_more",
         r"(?:a (?:bit|little|touch|tad) more|(?:a )?bit more|more|even more|thoda aur|thoda zyada)",
         examples=["a bit more", "more", "thoda aur"])
def repeat_more_cmd(ctx):
    return op_step(ctx, "more")


@command("repeat_less",
         r"(?:a (?:bit|little|touch|tad) less|(?:a )?bit less|less|even less|thoda kam)",
         examples=["a bit less", "less", "thoda kam"])
def repeat_less_cmd(ctx):
    return op_step(ctx, "less")


@command("repeat_try",
         r"undo (?:that|it) and (?:try|use|make it|go (?:with|for)) (?P<n>-?\d+(?:\.\d+)?)(?: ?(?:%|percent|db|decibels?|frames?|seconds?|secs?|x))?",
         examples=["undo that and try 50", "undo it and try 2.5 seconds"])
def repeat_try_cmd(ctx, n):
    return op_try(ctx, n)


@command("repeat_next_clip",
         r"(?:same|do (?:that|it|the same)|and (?:the )?same) (?:on|to|for) the next clip",
         r"(?:same|do (?:that|it|the same)) (?:again )?(?:on|to|for) (?:the )?next one",
         examples=["same on the next clip", "do that to the next clip"])
def repeat_next_cmd(ctx):
    return op_neighbour(ctx, +1)


@command("repeat_previous_clip",
         r"(?:same|do (?:that|it|the same)) (?:on|to|for) the (?:previous|prev|clip before)(?: clip)?",
         examples=["same on the previous clip", "do that to the previous clip"])
def repeat_prev_cmd(ctx):
    return op_neighbour(ctx, -1)


_ALL = (r"(?:do (?:that|it|the same)|same|repeat (?:that|it))(?: again)? (?:to|on|for) "
        r"(?:(?:all|every)(?: the)? (?:clips? )?(?:on|in) (?P<trk>{track})|"
        r"(?P<sel>all(?: the)? selected(?: clips)?|the selected clips)|"
        r"(?P<same>(?:every|each|all)(?: the)? clips? (?:with|named) the same name|every clip with the same name)|"
        r"all(?: the)? (?!selected)(?P<color>[a-z]+)(?: label(?:l?ed)?)? clips)")


@command("repeat_all", _ALL,
         examples=["do that to all clips on v2", "do that to all selected", "do that to every clip with the same name",
                   "do that to all blue clips"])
def repeat_all_cmd(ctx, trk=None, sel=None, same=None, color=None):
    return op_all(ctx, trk or ("selected" if sel else "same name" if same else color or "selected"))


# ================================================================ tool for the AI

@tool("repeat_last",
      "Repeat the last timeline edit Nimbus made: again on the current clip, a bit more or less (steps its number), on the "
      "next or previous clip, or on a whole set of clips in one undo step. Say mode and, for all, the scope.",
      {"mode": "again|more|less|try|next|previous|all (default again)",
       "scale": "number: more/less: how big the step is as a fraction (default 0.2); try: the new value to use",
       "scope": "for mode=all: a track like v2, selected, same name, or a label colour like blue"},
      keywords=["again", "repeat", "same", "do that", "next clip", "a bit more", "a bit less", "all clips", "redo edit"])
def repeat_last_tool(ctx, mode="again", scale=None, scope=None):
    return op_mode(ctx, mode, scale, scope)


install()
