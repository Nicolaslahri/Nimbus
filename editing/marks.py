"""marks: sequence In/Out points and ranges.

Mark in/out at the playhead or at a time, mark around the selection or the clip under the playhead, mark
playhead-to-end, clear points, restore the previous points, select clips by range, and render In to Out.

Premiere's own functions (setInPoint, clearInOutPoints) do not read back what they set; the nimbusMarks* functions in
host/nimbus/marks.jsx do the whole job in one call and verify it. Simple commands cost two round trips: one to read
the timeline (playhead, current points) and one to change.

Mark changes are not counted as Premiere undo steps (undo_steps=0): In/Out edits are cheap, non-destructive, and
whether Premiere's Undo covers them differs by version, so counting them could make "undo everything" take back a real
edit. Every reply states the old points instead, and "put the in and out back" restores them.
"""
from __future__ import annotations

import re

from .core import SkillError, command, normalize, num, tool  # noqa: F401  (normalize re-exported for tests)

# ================================================================ pure logic (tested without Premiere)

_UNITS = {"second": 1, "seconds": 1, "sec": 1, "secs": 1, "minute": 60, "minutes": 60, "min": 60, "mins": 60}
# A time as people say it: "1:30", "1:02:03", "12", "twelve seconds", "2 minutes".
_T = r"(?:\d+(?::\d{1,2}){1,2}|{num})(?: (?:seconds?|secs?|minutes?|mins?))?"


def split_unit(text: str) -> tuple[str, int | None]:
    """'2 minutes' -> ('2', 60); '12' -> ('12', None)."""
    parts = text.strip().lower().rsplit(" ", 1)
    if len(parts) == 2 and parts[1] in _UNITS:
        return parts[0], _UNITS[parts[1]]
    return text.strip().lower(), None


def parse_time(text, default_unit: int = 1) -> float | None:
    """Seconds from '1:30', '1:02:03', '12', 'twelve seconds', '2 minutes', 90 or 2.5; None when unreadable."""
    if text is None or text == "":
        return None
    if isinstance(text, (int, float)):
        return float(text)
    body, unit = split_unit(str(text))
    if re.fullmatch(r"\d+(?::\d{1,2}){1,2}", body):
        total = 0
        for p in body.split(":"):
            total = total * 60 + int(p)
        return float(total)
    n = num(body)
    return None if n is None else n * (unit or default_unit)


def parse_range(a: str, b: str) -> tuple[float, float]:
    """'1' to '2 minutes' means 1 to 2 minutes: the first number borrows the second one's unit when it has none."""
    _, ub = split_unit(b)
    _, ua = split_unit(a)
    start = parse_time(a, ua or ub or 1)
    end = parse_time(b)
    if start is None or end is None:
        raise SkillError("I could not read those times")
    return start, end


def fmt_time(seconds: float, fps: float = 30.0) -> str:
    """0:05, 1:05, 1:02:03; frames shown only when off the second ('0:05+12f')."""
    fps = fps or 30.0
    total = int(round(max(seconds, 0) * fps))
    whole, fr = divmod(total, int(round(fps)))
    h, rem = divmod(whole, 3600)
    m, s = divmod(rem, 60)
    base = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
    return base + (f"+{fr}f" if fr else "")


def fmt_dur(seconds: float) -> str:
    """'28 s', '1.5 s', '1 min 5 s', '1 h 2 min'."""
    seconds = max(seconds, 0.0)
    if seconds < 60:
        return f"{seconds:.1f}".rstrip("0").rstrip(".") + " s" if seconds % 1 else f"{int(seconds)} s"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{m} min {sec} s" if sec else f"{m} min"


def is_unset(a: float, b: float, end: float, frame: float) -> bool:
    """Premiere reports the whole sequence when nothing is marked."""
    return a <= frame * 0.5 and b >= end - frame * 0.5


def describe(a: float, b: float, end: float, fps: float) -> str:
    frame = 1.0 / (fps or 30.0)
    if is_unset(a, b, end, frame):
        return f"not set (whole sequence, {fmt_dur(end)})"
    return f"{fmt_time(a, fps)} to {fmt_time(b, fps)} ({fmt_dur(b - a)})"


def clamp_range(a: float, b: float, end: float, fps: float) -> tuple[float, float]:
    """Frame-snapped range inside the sequence; raises when nothing is left."""
    fps = fps or 30.0
    a = max(0.0, round(a * fps) / fps)
    b = min(end, round(b * fps) / fps)
    if b - a < 0.5 / fps:
        raise SkillError("that range is empty: the out point has to be after the in point")
    return a, b


def plan_in(t: float, cur_in: float, cur_out: float, end: float, fps: float) -> tuple[float, float | None, str]:
    """Mark in at t. Returns (in, out-or-None-to-keep, note). An in at or past the Out resets the Out to the end."""
    frame = 1.0 / fps
    t = round(t * fps) / fps
    if t >= end - frame * 0.5:
        raise SkillError("the playhead is at the end of the sequence, so there is nothing to mark after it")
    t = max(t, 0.0)
    if cur_out < end - frame * 0.5 and t >= cur_out - frame * 0.5:
        return t, end, "The old out point was before it, so I moved the out to the end."
    return t, None, ""


def plan_out(t: float, cur_in: float, cur_out: float, end: float, fps: float) -> tuple[float | None, float, str]:
    """Mark out at t. An out at or before the In resets the In to the start."""
    frame = 1.0 / fps
    t = round(t * fps) / fps
    if t <= frame * 0.5:
        raise SkillError("the playhead is at the start of the sequence, so there is nothing to mark before it")
    t = min(t, end)
    if cur_in > frame * 0.5 and t <= cur_in + frame * 0.5:
        return 0.0, t, "The old in point was after it, so I moved the in to the start."
    return None, t, ""


def bounds_of(clips: list[dict], pad: float = 0.0) -> tuple[float, float]:
    """Earliest start and latest end of clips, widened by pad seconds each side."""
    return min(c["start"] for c in clips) - pad, max(c["end"] for c in clips) + pad


def clips_in_range(tl: dict, a: float, b: float, kind: str = "both", strict: bool = False) -> tuple[list[dict], int]:
    """Clips overlapping [a, b) (or starting inside it when strict), and how many were skipped on locked tracks.
    Same rule as nimbusMarksSelect in marks.jsx."""
    out, locked = [], 0
    for k in ("video", "audio"):
        if kind not in (k, "both"):
            continue
        for tr in tl["tracks"][k]:
            for c in tr["clips"]:
                s, e = c["start"], c["end"]
                hit = (a - 0.0005 <= s < b) if strict else (e > a + 0.0005 and s < b - 0.0005)
                if not hit:
                    continue
                if tr.get("locked"):
                    locked += 1
                else:
                    out.append(dict(c, track=tr["index"], trackType=k))
    return out, locked


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# ================================================================ Premiere access

# What the points were before our last change, so "put them back" works: {sequence id: (in, out)}.
_PREVIOUS: dict[str, tuple[float, float]] = {}


def _state(ctx) -> tuple[dict, float, float, float, float]:
    tl = ctx.timeline()
    end = float(tl.get("seconds") or 0)
    if end <= 0:
        raise SkillError("the sequence is empty")
    fps = float(tl.get("fps") or 30)
    return tl, fps, end, float(tl.get("inPoint") or 0), float(tl.get("outPoint") or end) or end


def _apply(ctx, label: str, new_in: float | None, new_out: float | None, lead: str, note: str = "") -> str:
    """Set the points in one call, verify, remember the old ones and describe the result."""
    tl, fps, end, cur_in, cur_out = _state(ctx)
    args = {}
    if new_in is not None:
        args["inSeconds"] = round(new_in, 4)
    if new_out is not None:
        args["outSeconds"] = round(new_out, 4)
    with ctx.group(label):
        # undo_steps=0: see the module note about undo.
        r = ctx.change("nimbusMarksSet", args, undo_steps=0)
    if not r.get("verified"):
        got = r.get("after") or {}
        raise SkillError(f"I tried to set the points but Premiere reads them as "
                         f"{describe(got.get('inPoint', 0), got.get('outPoint', end), end, fps)}")
    _PREVIOUS[str(tl.get("id") or tl.get("name"))] = (cur_in, cur_out)
    a, b = r["after"]["inPoint"], r["after"]["outPoint"]
    msg = f"{lead}. In to out: {describe(a, b, end, fps)}."
    if not is_unset(cur_in, cur_out, end, 1.0 / fps) and (abs(cur_in - a) > 0.5 / fps or abs(cur_out - b) > 0.5 / fps):
        msg += f" Before: {describe(cur_in, cur_out, end, fps)}."
    return (msg + (" " + note if note else "")).strip()


def _target_clips(ctx) -> list[dict]:
    """Selected clips (video and audio), else the clip under the playhead."""
    sel = ctx.selected("video") + ctx.selected("audio")
    if sel:
        return sel
    t = float(ctx.timeline().get("playhead") or 0)
    c = ctx.clip_at(t, "video") or ctx.clip_at(t, "audio")
    if not c:
        raise SkillError("select a clip or put the playhead over one")
    return [c]


def _playhead(ctx) -> float:
    return float(ctx.timeline().get("playhead") or 0)


# ---------------------------------------------------------------- operations

def do_mark_in(ctx, at: float | None = None) -> str:
    tl, fps, end, cur_in, cur_out = _state(ctx)
    t = _playhead(ctx) if at is None else at
    a, b, note = plan_in(t, cur_in, cur_out, end, fps)
    return _apply(ctx, "Mark in", a, b, f"In point set at {fmt_time(a, fps)}", note)


def do_mark_out(ctx, at: float | None = None) -> str:
    tl, fps, end, cur_in, cur_out = _state(ctx)
    t = _playhead(ctx) if at is None else at
    a, b, note = plan_out(t, cur_in, cur_out, end, fps)
    return _apply(ctx, "Mark out", a, b, f"Out point set at {fmt_time(b, fps)}", note)


def do_mark_range(ctx, start: float, end_: float, lead: str = "Marked", label: str = "Mark range") -> str:
    tl, fps, end, _, _ = _state(ctx)
    a, b = clamp_range(start, end_, end, fps)
    return _apply(ctx, label, a, b, lead)


def do_mark_clip(ctx, pad: float = 0.0) -> str:
    clips = _target_clips(ctx)
    tl, fps, end, _, _ = _state(ctx)
    a, b = bounds_of(clips, max(pad, 0.0))
    a, b = clamp_range(a, b, end, fps)
    what = clips[0].get("name") or "the clip" if len(clips) == 1 else plural(len(clips), "clip")
    padtxt = f" with {fmt_dur(pad)} of padding" if pad else ""
    return _apply(ctx, "Mark clip", a, b, f"Marked in and out around {what}{padtxt}")


def do_mark_to_end(ctx) -> str:
    tl, fps, end, _, _ = _state(ctx)
    a, b = clamp_range(_playhead(ctx), end, end, fps)
    return _apply(ctx, "Mark to end", a, b, "Marked from the playhead to the end")


def do_mark_from_start(ctx) -> str:
    tl, fps, end, _, _ = _state(ctx)
    a, b = clamp_range(0.0, _playhead(ctx), end, fps)
    return _apply(ctx, "Mark from start", a, b, "Marked from the start to the playhead")


def do_clear(ctx, which: str = "both") -> str:
    which = {"in": "in", "out": "out"}.get(str(which or "both").lower(), "both")
    tl, fps, end, cur_in, cur_out = _state(ctx)
    frame = 1.0 / fps
    in_set, out_set = cur_in > frame * 0.5, cur_out < end - frame * 0.5
    needed = (which in ("in", "both") and in_set) or (which in ("out", "both") and out_set)
    if not needed:
        return {"in": "The in point was not set.", "out": "The out point was not set.",
                "both": "There were no in or out points to clear."}[which]
    with ctx.group("Clear in/out"):
        r = ctx.change("nimbusMarksClear", {"which": which}, undo_steps=0)
    if not r.get("verified"):
        raise SkillError("I tried to clear the points but Premiere still shows them")
    _PREVIOUS[str(tl.get("id") or tl.get("name"))] = (cur_in, cur_out)
    words = {"in": "in point", "out": "out point", "both": "in and out points"}[which]
    return f"Cleared the {words}. Before: {describe(cur_in, cur_out, end, fps)}."


def do_restore(ctx) -> str:
    tl, fps, end, cur_in, cur_out = _state(ctx)
    prev = _PREVIOUS.get(str(tl.get("id") or tl.get("name")))
    if not prev:
        raise SkillError("I have not changed the in and out points in this sequence, so there is nothing to put back")
    a, b = prev
    r = None
    with ctx.group("Restore in/out"):
        if is_unset(a, b, end, 1.0 / fps):
            r = ctx.change("nimbusMarksClear", {"which": "both"}, undo_steps=0)
        else:
            r = ctx.change("nimbusMarksSet", {"inSeconds": a, "outSeconds": b}, undo_steps=0)
    if not r.get("verified"):
        raise SkillError("Premiere did not take the old points back")
    _PREVIOUS[str(tl.get("id") or tl.get("name"))] = (cur_in, cur_out)  # asking again swaps back
    return f"Put the in and out points back. In to out: {describe(a, b, end, fps)}."


def do_select(ctx, a: float, b: float, label: str, kind: str = "both", add: bool = False, strict: bool = False) -> str:
    tl, fps, end, _, _ = _state(ctx)
    a, b = max(a, 0.0), min(b, end)
    if b <= a:
        raise SkillError("there is nothing in that range")
    hits, locked = clips_in_range(tl, a, b, kind, strict)
    if not hits:
        extra = f" ({plural(locked, 'clip')} on locked tracks skipped)" if locked else ""
        raise SkillError(f"there are no clips {label}{extra}")
    r = ctx.pp("nimbusMarksSelect", {"startSeconds": round(a, 4), "endSeconds": round(b, 4), "kind": kind,
                                     "add": bool(add), "strict": bool(strict)})
    ctx.stale()
    if not r.get("verified") or not r.get("selected"):
        raise SkillError(f"Premiere would not select the clips {label}")
    msg = f"Selected {plural(r['selected'], 'clip')} {label}."
    if r.get("skippedLocked"):
        msg += f" Skipped {plural(r['skippedLocked'], 'clip')} on locked tracks."
    return msg


def do_select_after(ctx, kind: str = "both") -> str:
    tl, fps, end, _, _ = _state(ctx)
    t = _playhead(ctx)
    return do_select(ctx, t, end, f"from {fmt_time(t, fps)} to the end", kind)


def do_select_before(ctx, kind: str = "both") -> str:
    tl, fps, end, _, _ = _state(ctx)
    t = _playhead(ctx)
    return do_select(ctx, 0.0, t, f"from the start to {fmt_time(t, fps)}", kind)


def do_select_in_out(ctx, kind: str = "both") -> str:
    tl, fps, end, a, b = _state(ctx)
    if is_unset(a, b, end, 1.0 / fps):
        raise SkillError("no in and out points are set; mark a range first")
    return do_select(ctx, a, b, f"between in and out ({fmt_time(a, fps)} to {fmt_time(b, fps)})", kind)


def do_render(ctx, start: float | None = None, end_: float | None = None) -> str:
    tl, fps, end, a, b = _state(ctx)
    lead = ""
    if start is not None or end_ is not None:  # an explicit range: mark it first, then render it
        s = a if start is None else start
        e = b if end_ is None else end_
        s, e = clamp_range(s, e, end, fps)
        lead = do_mark_range(ctx, s, e, "Marked") + " "
        a, b = s, e
    r = ctx.pp("nimbusMarksRender", {}, timeout=60)
    if not r.get("started"):
        raise SkillError("Premiere did not start rendering")
    span = describe(a, b, end, fps)
    where = "the whole sequence" if is_unset(a, b, end, 1.0 / fps) else f"in to out, {span}"
    return f"{lead}Started rendering previews for {where}. Premiere finishes it in the background."


def do_status(ctx) -> str:
    tl, fps, end, a, b = _state(ctx)
    return f"In to out: {describe(a, b, end, fps)}. Playhead at {fmt_time(_playhead(ctx), fps)}."


# ================================================================ instant commands

def _at(at: str | None) -> float | None:
    if at is None:
        return None
    t = parse_time(at)
    if t is None:
        raise SkillError(f"I could not read the time {at!r}")
    return t


_IN = r"(?:mark in|mark (?:the )?in point|set (?:the )?in(?: point)?|in point)"
_OUT = r"(?:mark out|mark (?:the )?out point|set (?:the )?out(?: point)?|out point)"
_HERE = r"(?: (?:here|now|at (?:the )?playhead|at (?:the )?cursor))?"


@command("marks_in", _IN + _HERE, _IN + r" (?:at|to) (?P<at>" + _T + ")",
         examples=["mark in", "set in point here", "mark in at 1:30", "set the in point at 12 seconds"])
def cmd_in(ctx, at=None):
    return do_mark_in(ctx, _at(at))


@command("marks_out", _OUT + _HERE, _OUT + r" (?:at|to) (?P<at>" + _T + ")",
         examples=["mark out", "set out point here", "mark out at 2:10", "set the out point at 45 seconds"])
def cmd_out(ctx, at=None):
    return do_mark_out(ctx, _at(at))


_CLIPWORD = r"(?:the |this |that |my )?(?:clip|clips|selection|selected clips?|selected)"


@command("marks_clip", r"mark " + _CLIPWORD, r"mark in and out (?:around|on|to|for) " + _CLIPWORD,
         r"set (?:the )?in and out (?:points )?(?:around|on|to|for) " + _CLIPWORD,
         r"(?:mark|set in and out) (?:around|on) (?:the )?clip under (?:the )?playhead",
         examples=["mark clip", "mark the selection", "mark in and out around the clip", "set in and out around the selected clips"])
def cmd_clip(ctx):
    return do_mark_clip(ctx)


@command("marks_clip_pad", r"mark " + _CLIPWORD + r" (?:with|plus) (?P<pad>" + _T + r") (?:of )?(?:padding|handles?|extra)",
         r"mark " + _CLIPWORD + r" with (?P<pad2>" + _T + r") (?:on|either) (?:each|both) side",
         examples=["mark the clip with 1 second of padding", "mark clip with two seconds handles"])
def cmd_clip_pad(ctx, pad=None, pad2=None):
    p = parse_time(pad or pad2)
    if p is None:
        raise SkillError("I could not read the padding")
    return do_mark_clip(ctx, p)


@command("marks_range", r"(?:mark|set in and out)(?: from)? (?P<a>" + _T + r") (?:to|and|through) (?P<b>" + _T + ")",
         r"set in (?:to |at )?(?P<a2>" + _T + r") (?:and )?out (?:to |at )?(?P<b2>" + _T + ")",
         examples=["mark from 5 to 10 seconds", "mark 1:00 to 1:30", "set in at 5 seconds and out at 20 seconds"])
def cmd_range(ctx, a=None, b=None, a2=None, b2=None):
    s, e = parse_range(a or a2, b or b2)
    return do_mark_range(ctx, s, e, "Marked", "Mark range")


@command("marks_to_end", r"mark (?:from )?(?:the )?(?:playhead|here|cursor)(?: to| until| through) (?:the )?end(?: of the sequence)?",
         r"mark (?:to|until) (?:the )?end", r"mark (?:everything )?(?:after|from) (?:the )?(?:playhead|here|cursor)(?: on)?",
         examples=["mark from the playhead to the end", "mark everything after the playhead", "mark to the end"])
def cmd_to_end(ctx):
    return do_mark_to_end(ctx)


@command("marks_from_start", r"mark (?:from )?(?:the )?(?:start|beginning)(?: of the sequence)? (?:to|until|up to) (?:the )?(?:playhead|here|cursor)",
         r"mark (?:everything )?(?:before|up to) (?:the )?(?:playhead|here|cursor)", r"mark (?:up )?to (?:the )?(?:playhead|here|cursor)",
         examples=["mark from the start to the playhead", "mark everything before the playhead", "mark up to here"])
def cmd_from_start(ctx):
    return do_mark_from_start(ctx)


@command("marks_clear", r"(?:clear|reset|remove|delete) (?:the |my )?(?:(?P<which>in|out)(?: point)?|(?:in and out|in out|in/out|both|all)(?: points?)?)",
         examples=["clear in and out", "clear the in point", "clear out point", "reset in and out points", "remove both points"])
def cmd_clear(ctx, which=None):
    return do_clear(ctx, which or "both")


@command("marks_restore", r"(?:put|set) (?:the |my )?in and out(?: points?)? back", r"(?:restore|bring back) (?:the |my )?(?:previous |old |last )?in and out(?: points?)?",
         r"(?:undo|revert) (?:the )?(?:last )?(?:mark|in and out)(?: change)?",
         examples=["put the in and out points back", "restore the previous in and out", "undo the last mark"])
def cmd_restore(ctx):
    return do_restore(ctx)


_RENDER_WHAT = (r"(?:in to out|in and out|in/out|in out|(?:the )?work ?area|(?:the )?(?:marked|selected) "
                r"(?:area|section|range|part|region)|(?:this|that|the) (?:section|range|part|area))")


@command("marks_render", r"render(?: previews?(?: for)?)?(?: the)? " + _RENDER_WHAT, r"render from in to out",
         r"render (?:the )?(?:in to out|work ?area) previews?",
         examples=["render in to out", "render the work area", "render previews for in to out", "render the marked section"])
def cmd_render(ctx):
    return do_render(ctx)


@command("marks_select_after", r"select (?:everything |all(?: the)? (?:clips )?|all clips )?(?:from (?:the )?(?:playhead|here|cursor) (?:to|until|through) (?:the )?end(?: of the sequence)?|"
         r"(?:after|from) (?:the )?(?:playhead|here|cursor)(?: on)?|to (?:the )?end|(?:to|until) (?:the )?end of the (?:sequence|timeline))",
         examples=["select from the playhead to the end", "select everything after the playhead", "select all clips from here on"])
def cmd_select_after(ctx):
    return do_select_after(ctx)


@command("marks_select_before", r"select (?:everything |all(?: the)? (?:clips )?|all clips )?(?:before (?:the )?(?:playhead|here|cursor)|"
         r"from (?:the )?(?:start|beginning) (?:to|until|up to) (?:the )?(?:playhead|here|cursor)|up to (?:the )?(?:playhead|here|cursor))",
         examples=["select everything before the playhead", "select from the start to the playhead"])
def cmd_select_before(ctx):
    return do_select_before(ctx)


@command("marks_select_in_out", r"select (?:everything |all(?: the)? (?:clips )?|all clips )?(?:between in and out|from in to out|in to out|in the (?:marked|in to out) (?:area|range|section)|"
         r"in the (?:marked|selected) (?:area|range|section)|the marked (?:area|range|section))",
         examples=["select everything between in and out", "select all clips from in to out", "select the marked section"])
def cmd_select_in_out(ctx):
    return do_select_in_out(ctx)


@command("marks_status", r"(?:what(?:'s| is| are) (?:my |the )?(?:in and out(?: points?)?|in to out|marked)|show (?:me )?(?:the |my )?in and out(?: points?)?|"
         r"how long is (?:the )?(?:in to out|marked (?:area|range|section)|in and out))(?: range)?",
         examples=["what are my in and out points", "how long is in to out", "what's marked", "show me the in and out points"])
def cmd_status(ctx):
    return do_status(ctx)


# ================================================================ AI tools

def _need(v, name: str) -> float | None:
    if v is None or v == "":
        return None
    t = parse_time(v)
    if t is None:
        raise SkillError(f"{name} must be a number of seconds or a time like 1:30")
    return t


@tool("marks_set", "Set the sequence In and/or Out point at exact times (verified). Omit one to leave it as it is.",
      {"in_seconds": "number or m:ss, optional: new In", "out_seconds": "number or m:ss, optional: new Out"},
      keywords=["mark in", "mark out", "in point", "out point", "range", "work area"])
def marks_set(ctx, in_seconds=None, out_seconds=None):
    a, b = _need(in_seconds, "in_seconds"), _need(out_seconds, "out_seconds")
    if a is None and b is None:
        raise SkillError("give in_seconds, out_seconds, or both")
    tl, fps, end, cur_in, cur_out = _state(ctx)
    if a is not None and b is not None:
        a, b = clamp_range(a, b, end, fps)
        return _apply(ctx, "Mark range", a, b, "Marked")
    if a is not None:
        return do_mark_in(ctx, a)
    return do_mark_out(ctx, b)


@tool("marks_around", "Mark In and Out around something: the selected clips (or the clip under the playhead), from "
      "the playhead to the end, or from the start to the playhead.",
      {"target": "clip|playhead_to_end|start_to_playhead", "padding_seconds": "number, optional extra on each side (clip only)"},
      keywords=["mark clip", "mark selection", "in out around clip", "playhead to end"])
def marks_around(ctx, target="clip", padding_seconds=0):
    t = str(target or "clip").lower()
    if t in ("clip", "selection", "selected"):
        return do_mark_clip(ctx, float(num(padding_seconds, 0) or 0))
    if t in ("playhead_to_end", "to_end", "after_playhead"):
        return do_mark_to_end(ctx)
    if t in ("start_to_playhead", "from_start", "before_playhead"):
        return do_mark_from_start(ctx)
    raise SkillError("target must be clip, playhead_to_end or start_to_playhead")


@tool("marks_clear", "Clear the In point, the Out point or both (back to the whole sequence).",
      {"which": "in|out|both"}, keywords=["clear in out", "reset points"])
def marks_clear(ctx, which="both"):
    return do_clear(ctx, which)


@tool("marks_restore", "Put the In and Out points back to what they were before Nimbus last changed them.", {},
      keywords=["undo mark", "previous in out"])
def marks_restore(ctx):
    return do_restore(ctx)


@tool("marks_select", "Select clips by time range: from the playhead to the end, from the start to the playhead, "
      "between In and Out, or between two times. Replaces the current selection unless add is true.",
      {"scope": "playhead_to_end|start_to_playhead|in_to_out|range", "start_seconds": "number, for scope=range",
       "end_seconds": "number, for scope=range", "kind": "video|audio|both (default both)", "add": "bool, keep the current selection",
       "only_starting_inside": "bool, skip clips that start before the range"},
      keywords=["select from playhead", "select after", "select before", "select range", "select between in and out"])
def marks_select(ctx, scope="playhead_to_end", start_seconds=None, end_seconds=None, kind="both", add=False,
                 only_starting_inside=False):
    kind = kind if kind in ("video", "audio", "both") else "both"
    tl, fps, end, a, b = _state(ctx)
    sc = str(scope or "playhead_to_end").lower()
    strict = bool(only_starting_inside)
    if sc == "playhead_to_end":
        t = _playhead(ctx)
        return do_select(ctx, t, end, f"from {fmt_time(t, fps)} to the end", kind, bool(add), strict)
    if sc == "start_to_playhead":
        t = _playhead(ctx)
        return do_select(ctx, 0.0, t, f"from the start to {fmt_time(t, fps)}", kind, bool(add), strict)
    if sc == "in_to_out":
        if is_unset(a, b, end, 1.0 / fps):
            raise SkillError("no in and out points are set; mark a range first")
        return do_select(ctx, a, b, f"between in and out ({fmt_time(a, fps)} to {fmt_time(b, fps)})", kind, bool(add), strict)
    if sc == "range":
        s, e = _need(start_seconds, "start_seconds"), _need(end_seconds, "end_seconds")
        if s is None or e is None:
            raise SkillError("scope=range needs start_seconds and end_seconds")
        return do_select(ctx, s, e, f"from {fmt_time(s, fps)} to {fmt_time(e, fps)}", kind, bool(add), strict)
    raise SkillError("scope must be playhead_to_end, start_to_playhead, in_to_out or range")


@tool("marks_render", "Render preview files for In to Out (the whole sequence when nothing is marked) so playback is "
      "smooth. Give a range to mark and render it in one step.",
      {"in_seconds": "number, optional", "out_seconds": "number, optional"},
      keywords=["render in to out", "render work area", "render preview", "preview render"])
def marks_render(ctx, in_seconds=None, out_seconds=None):
    return do_render(ctx, _need(in_seconds, "in_seconds"), _need(out_seconds, "out_seconds"))


@tool("marks_info", "Read the current In and Out points, their length and the playhead.", {},
      keywords=["in out points", "marked range", "how long"])
def marks_info(ctx):
    return do_status(ctx)
