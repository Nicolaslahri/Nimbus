"""Gaps: list them, jump to them, close them without breaking sync.

Two ways to close a gap, both planned in plain Python (frame-exact) and carried out by nimbusGapsApply:

  sync  (default)  a gap is only closed when it is empty on EVERY track. Everything after it moves left by the
                   same amount, so linked audio/video and music never drift. Locked tracks never move, so a gap
                   with clips on a locked track after it is skipped (and reported).
  track            "close the gaps on V1": only that track's gaps, and clips linked to the moved ones (same media,
                   same start and end, on another unlocked track) move with them. If other tracks have clips
                   after the gap that stay put, they would drift against it, so that needs a yes first.

Big changes (many clips or gaps) also ask first. Everything changing the timeline is one undo group, verified by
reading the timeline back.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .core import NeedsApproval, SkillError, command, num, track as parse_track, tool

BIG_CLIPS = 30        # moving more clips than this asks first
BIG_GAPS = 10         # closing more gaps than this asks first
MAX_PLAN_LOOPS = 5000


# ================================================================ model (all times in whole frames)

@dataclass
class Clip:
    kind: str
    track: int
    index: int
    name: str
    s: int
    e: int
    media: str = ""
    orig_s: int = 0
    orig_e: int = 0

    @property
    def key(self):
        return (self.kind, self.track, self.index)


@dataclass
class Gap:
    start: int
    end: int
    scope: str = "all"                 # "all" = empty on every track, else the track label like "V1"
    track: tuple | None = None
    blocked: str = ""                  # why it cannot be closed safely, "" when it can

    @property
    def length(self):
        return self.end - self.start


@dataclass
class Move:
    kind: str
    track: int
    index: int
    name: str
    s: int
    e: int
    ns: int


@dataclass
class Plan:
    moves: list = field(default_factory=list)
    closed: list = field(default_factory=list)      # Gap objects that will be closed
    skipped: list = field(default_factory=list)     # (Gap, reason)
    drift: set = field(default_factory=set)         # track labels with clips after a gap that stay put
    mode: str = "sync"

    @property
    def frames_closed(self):
        return sum(g.length for g in self.closed)

    @property
    def tracks_moved(self):
        return sorted({label(m.kind, m.track) for m in self.moves}, key=_label_order)


def label(kind: str, index: int) -> str:
    return ("V" if kind == "video" else "A") + str(index + 1)


def _label_order(lab: str):
    return (lab[0] != "V", int(lab[1:]))


def build_model(tl: dict) -> dict:
    """{(kind, trackIndex): {"name", "locked", "clips": [Clip sorted by start]}} from ctx.timeline()."""
    fps = float(tl.get("fps") or 30)
    model = {}
    for kind in ("video", "audio"):
        for t in tl["tracks"].get(kind, []):
            clips = []
            for c in t["clips"]:
                s, e = round(c["start"] * fps), round(c["end"] * fps)
                if e <= s:
                    continue
                clips.append(Clip(kind, t["index"], c["index"], c.get("name", ""), s, e,
                                  c.get("mediaPath") or "", s, e))
            clips.sort(key=lambda c: (c.s, c.e))
            model[(kind, t["index"])] = {"name": t.get("name") or label(kind, t["index"]),
                                         "locked": bool(t.get("locked")), "clips": clips}
    return model


def _holes(clips: list, include_leading: bool) -> list:
    """(start, end) of every empty stretch between the clips of one list (overlaps are not gaps)."""
    out, reach = [], 0 if include_leading else None
    for c in sorted(clips, key=lambda c: (c.s, c.e)):
        if reach is None:
            reach = c.e
            continue
        if c.s > reach:
            out.append((reach, c.s))
        reach = max(reach, c.e)
    return out


def global_gaps(model: dict, include_leading: bool = True) -> list[Gap]:
    """Stretches empty on every track (locked and disabled clips still count as content)."""
    everything = [c for t in model.values() for c in t["clips"]]
    gaps = [Gap(a, b) for a, b in _holes(everything, include_leading)]
    for g in gaps:
        for key, t in model.items():
            if t["locked"] and any(c.s >= g.end for c in t["clips"]):
                g.blocked = f"{label(*key)} is locked and has clips after it"
                break
    return gaps


def track_gaps(model: dict, key: tuple, include_leading: bool = False) -> list[Gap]:
    t = model[key]
    gaps = [Gap(a, b, label(*key), key) for a, b in _holes(t["clips"], include_leading)]
    if t["locked"]:
        for g in gaps:
            g.blocked = f"{label(*key)} is locked"
    return gaps


def partial_gaps(model: dict, only: tuple | None = None) -> list[Gap]:
    """Per-track gaps that are NOT part of a gap on all tracks (some other track has content there)."""
    sync = global_gaps(model, include_leading=False)
    out = []
    for key in ([only] if only else sorted(model, key=lambda k: (k[0] != "video", k[1]))):
        if key not in model:
            continue
        for g in track_gaps(model, key):
            if not any(g.start >= s.start and g.end <= s.end for s in sync):
                out.append(g)
    return out


def _in_range(g: Gap, min_f: int, max_f: int | None) -> bool:
    return g.length >= max(min_f, 1) and (max_f is None or g.length <= max_f)


# ================================================================ planning

def plan_sync(model: dict, min_f: int = 1, max_f: int | None = None, include_leading: bool = True,
              within: tuple | None = None) -> Plan:
    """Close gaps that are empty on every track. within=(start, end) frames limits which gaps are touched."""
    plan = Plan(mode="sync")
    for g in global_gaps(model, include_leading):
        if not _in_range(g, min_f, max_f):
            continue
        if within and not (g.end > within[0] and g.start < within[1]):
            continue
        if g.blocked:
            plan.skipped.append((g, g.blocked))
        else:
            plan.closed.append(g)
    for key, t in model.items():
        if t["locked"]:
            continue
        for c in t["clips"]:
            shift = sum(g.length for g in plan.closed if g.end <= c.s)
            if shift:
                plan.moves.append(Move(c.kind, c.track, c.index, c.name, c.s, c.e, c.s - shift))
    plan.moves.sort(key=lambda m: (m.kind != "video", m.track, m.s))
    return plan


def _overlaps(a_s, a_e, b_s, b_e) -> bool:
    return a_s < b_e and b_s < a_e


def plan_track(model: dict, keys: list, min_f: int = 1, max_f: int | None = None, include_leading: bool = False,
               within: tuple | None = None) -> Plan:
    """Close gaps on the given tracks only; linked clips (same media, same start and end) move along."""
    plan = Plan(mode="track")
    work = {k: [Clip(c.kind, c.track, c.index, c.name, c.s, c.e, c.media, c.s, c.e) for c in t["clips"]]
            for k, t in model.items()}
    locked = {k for k, t in model.items() if t["locked"]}
    refused: set = set()
    for key in keys:
        if key in locked:
            plan.skipped.append((Gap(0, 0, label(*key), key), f"{label(*key)} is locked"))
    keys = [k for k in keys if k not in locked and k in work]
    for _ in range(MAX_PLAN_LOOPS):
        # the leftmost eligible gap across the tracks being closed
        cand = None
        for key in keys:
            for a, b in _holes(work[key], include_leading):
                g = Gap(a, b, label(*key), key)
                if (key, a, b) in refused or not _in_range(g, min_f, max_f):
                    continue
                if within and not (b > within[0] and a < within[1]):
                    continue
                if cand is None or a < cand.start:
                    cand = g
                break
        if cand is None:
            break
        key, length = cand.track, cand.length
        movers = [c for c in work[key] if c.s >= cand.end]
        # partners: same media, same start and end, on another track
        partners = []
        for c in movers:
            if not c.media:
                continue
            for k2, clips in work.items():
                if k2 == key:
                    continue
                for o in clips:
                    if o.media == c.media and o.s == c.s and o.e == c.e and o not in movers and o not in partners:
                        partners.append(o)
        everyone = movers + partners
        reason = ""
        bad = next((k for k in {(c.kind, c.track) for c in everyone} if k in locked), None)
        if bad:
            reason = f"linked clip on {label(*bad)}, which is locked"
        else:
            ids = {id(c) for c in everyone}
            for k2 in {(c.kind, c.track) for c in everyone}:
                for o in work[k2]:
                    if id(o) in ids:
                        continue
                    if any(_overlaps(m.s - length, m.e - length, o.s, o.e) for m in everyone if (m.kind, m.track) == k2):
                        reason = f"it would overlap {o.name} on {label(*k2)}"
                        break
                if reason:
                    break
        if reason:
            plan.skipped.append((cand, reason))
            refused.add((key, cand.start, cand.end))
            continue
        for c in everyone:
            c.s -= length
            c.e -= length
        plan.closed.append(cand)
        involved = {(c.kind, c.track) for c in everyone}
        for k2, clips in work.items():
            if k2 not in involved and any(o.s >= cand.end for o in clips):
                plan.drift.add(label(*k2))
    for k, clips in work.items():
        for c in clips:
            if c.s != c.orig_s:
                plan.moves.append(Move(c.kind, c.track, c.index, c.name, c.orig_s, c.orig_e, c.s))
    plan.moves.sort(key=lambda m: (m.kind != "video", m.track, m.s))
    return plan


def moves_in_apply_order(moves: list) -> list:
    """Left shifts must go earliest first on each track so a clip never lands on one still in the way."""
    return sorted(moves, key=lambda m: (m.kind != "video", m.track, m.s))


# ================================================================ words

def fmt_time(sec: float) -> str:
    if sec >= 60:
        m, s = divmod(sec, 60)
        return f"{int(m)}:{s:04.1f}"
    return f"{sec:.1f} s"


def fmt_len(frames: int, fps: float) -> str:
    sec = frames / fps
    if frames < fps / 2:
        return f"{frames} frame{'s' if frames != 1 else ''}"
    return f"{sec:.1f} s" if sec < 10 else f"{sec:.0f} s"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def describe_gap(g: Gap, fps: float) -> str:
    where = "all tracks" if g.scope == "all" else g.scope
    extra = f" (blocked: {g.blocked})" if g.blocked else ""
    return f"{fmt_time(g.start / fps)} for {fmt_len(g.length, fps)} on {where}{extra}"


# ================================================================ doing the work

def _parse_track(v):
    if not v:
        return None
    p = parse_track(str(v))
    if not p:
        raise SkillError(f"{v!r} is not a track like V1 or A2")
    return p


def _tolerance(fps: float) -> float:
    return max(0.002, 1.1 / fps)


def _ask_if_needed(ctx, plan: Plan, fps: float, what: str) -> None:
    """Large or drifting plans need a yes first."""
    reasons = []
    if len(plan.closed) > BIG_GAPS:
        reasons.append(f"{len(plan.closed)} gaps will be closed")
    if len(plan.moves) > BIG_CLIPS:
        reasons.append(f"{len(plan.moves)} clips will move")
    if plan.drift:
        reasons.append("clips on " + ", ".join(sorted(plan.drift, key=_label_order)) +
                       " come after the gap but will NOT move, so they will drift out of sync with the moved clips")
    if reasons and not ctx.approved:
        details = [describe_gap(g, fps) for g in plan.closed[:12]]
        if len(plan.closed) > 12:
            details.append(f"... and {len(plan.closed) - 12} more")
        raise NeedsApproval(f"{what}: " + "; ".join(reasons) + f". Moves {fmt_time(plan.frames_closed / fps)} of "
                            f"empty space in total on {', '.join(plan.tracks_moved)}. Undo takes it back.", details)


def _skipped_text(plan: Plan, fps: float) -> str:
    if not plan.skipped:
        return ""
    bits = []
    for g, why in plan.skipped[:3]:
        bits.append((f"gap at {fmt_time(g.start / fps)} " if g.length else "") + f"skipped: {why}")
    more = len(plan.skipped) - 3
    return " Not closed: " + "; ".join(bits) + (f"; +{more} more" if more > 0 else "") + "."


def _nothing_text(plan: Plan, fps: float, what: str) -> str:
    return f"No {what} to close." + _skipped_text(plan, fps)


def _report_method(method) -> None:
    """Tell the capability table which rung of the ripple ladder actually worked (editing/capabilities.py, P01)."""
    if method not in ("remove_ripple", "move", "rewrite"):
        return
    try:
        from . import capabilities
        capabilities.report("ripple_remove", method, True)
    except Exception:       # table missing or unwritable: never block an edit
        pass


def _apply(ctx, plan: Plan, label_text: str) -> str:
    """Run the plan in one verified call and say what happened."""
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    ordered = moves_in_apply_order(plan.moves)
    payload = [{"t": m.kind, "k": m.track, "i": m.index, "name": m.name, "s": m.s / fps, "e": m.e / fps,
                "ns": m.ns / fps} for m in ordered]
    with ctx.group(label_text):
        # one Premiere undo entry per clip with trackItem.move; two (start and end) when only the rewrite rung worked
        r = ctx.change("nimbusGapsApply", {"movesJson": json.dumps(payload), "tolerance": _tolerance(fps)},
                       undo_steps=lambda res: max(1, len(ordered) * (1 if (res or {}).get("method") == "move" else 2)),
                       timeout=60 + len(ordered))
        _report_method((r or {}).get("method"))
        if not r or not r.get("verified") or r.get("moved") != len(ordered):
            raise SkillError("Premiere did not confirm the clip moves; check the timeline (undo if it looks wrong)")
        # independent read-back: every moved clip must sit where the plan says
        after = build_model(ctx.timeline(fresh=True))
        wrong = []
        for m in ordered:
            row = after.get((m.kind, m.track))
            hit = next((c for c in row["clips"] if c.index == m.index), None) if row else None
            if not hit or abs(hit.s - m.ns) > 1 or hit.name != m.name:
                wrong.append(m.name)
        if wrong:
            raise SkillError("The timeline does not match the plan after the move (" + ", ".join(sorted(set(wrong))[:3]) +
                             "); use undo and check it")
    n_gaps = len(plan.closed)
    out = (f"Closed {_plural(n_gaps, 'gap')} ({fmt_time(plan.frames_closed / fps)} in total), "
           f"moved {_plural(len(ordered), 'clip')} on {', '.join(plan.tracks_moved)}.")
    if plan.mode == "sync":
        out += " Every track shifted together, so sync is kept."
    elif plan.drift:
        out += " " + ", ".join(sorted(plan.drift, key=_label_order)) + " did not move."
    if (r or {}).get("method") == "rewrite":
        out += " Only the slow start/end rewrite worked in this Premiere, so transitions next to moved clips may need a look."
    return out + _skipped_text(plan, fps)


def close_gaps(ctx, mode: str = "sync", track=None, min_seconds: float = 0, max_seconds: float | None = None,
               include_start: bool | None = None) -> str:
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    model = build_model(tl)
    min_f = max(1, ctx.frames(min_seconds)) if min_seconds else 1
    max_f = ctx.frames(max_seconds) if max_seconds else None
    key = _parse_track(track)
    if key and key not in model:
        raise SkillError(f"this sequence has no {label(*key)} track")
    if key or mode == "track":
        if not key:
            raise SkillError("which track? say for example: close gaps on V1")
        plan = plan_track(model, [key], min_f, max_f, bool(include_start))
        what = f"gaps on {label(*key)}"
    else:
        plan = plan_sync(model, min_f, max_f, True if include_start is None else bool(include_start))
        what = "gaps"
    if not plan.moves:
        extra = ""
        if plan.mode == "sync":
            partial = partial_gaps(model)
            if partial:
                extra = (f" There are {_plural(len(partial), 'gap')} on single tracks only; closing them would shift "
                         "that track against the others (say: close gaps on V1).")
        return _nothing_text(plan, fps, what) + extra
    _ask_if_needed(ctx, plan, fps, f"Close {_plural(len(plan.closed), 'gap')}")
    return _apply(ctx, plan, "Close gaps")


def close_gap_here(ctx) -> str:
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    model = build_model(tl)
    ph = ctx.frames(tl.get("playhead", 0.0))
    slack = 1
    sync_hit = next((g for g in global_gaps(model) if g.start - slack <= ph <= g.end + slack), None)
    if sync_hit:
        plan = plan_sync(model, include_leading=True, within=(sync_hit.start, sync_hit.end))
        if not plan.moves:
            return _nothing_text(plan, fps, "gap here")
        _ask_if_needed(ctx, plan, fps, "Close the gap")
        return _apply(ctx, plan, "Close gap")
    # not empty on every track: the tracks with a gap under the playhead (and clips after it)
    keys = [k for k in model if any(g.start - slack <= ph <= g.end + slack for g in track_gaps(model, k))
            and any(c.s > ph for c in model[k]["clips"])]
    if not keys:
        raise SkillError("the playhead is not in a gap; put it in the empty space first (or say: next gap)")
    plan = plan_track(model, keys, within=(ph - slack, ph + slack))
    if not plan.moves:
        return _nothing_text(plan, fps, "gap here")
    _ask_if_needed(ctx, plan, fps, "Close the gap on " + ", ".join(label(*k) for k in keys))
    return _apply(ctx, plan, "Close gap")


def list_gaps(ctx, track=None, min_seconds: float = 0) -> str:
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    model = build_model(tl)
    key = _parse_track(track)
    min_f = max(1, ctx.frames(min_seconds)) if min_seconds else 1
    if key:
        if key not in model:
            raise SkillError(f"this sequence has no {label(*key)} track")
        gaps = [g for g in track_gaps(model, key) if g.length >= min_f]
        if not gaps:
            return f"No gaps on {label(*key)}."
        lines = [describe_gap(g, fps) for g in gaps[:10]]
        return f"{_plural(len(gaps), 'gap')} on {label(*key)}: " + "; ".join(lines) + \
            (f"; +{len(gaps) - 10} more" if len(gaps) > 10 else "") + "."
    sync = [g for g in global_gaps(model, include_leading=True) if g.length >= min_f]
    part = [g for g in partial_gaps(model) if g.length >= min_f]
    if not sync and not part:
        return "No gaps in the sequence."
    out = []
    if sync:
        total = sum(g.length for g in sync)
        out.append(f"{_plural(len(sync), 'gap')} on all tracks ({fmt_time(total / fps)} in total): " +
                   "; ".join(describe_gap(g, fps) for g in sync[:8]) + (f"; +{len(sync) - 8} more" if len(sync) > 8 else ""))
    if part:
        out.append(f"{_plural(len(part), 'gap')} on single tracks only: " +
                   "; ".join(describe_gap(g, fps) for g in part[:6]) + (f"; +{len(part) - 6} more" if len(part) > 6 else ""))
    return ". ".join(out) + "."


def go_to_gap(ctx, direction: str = "next") -> str:
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    model = build_model(tl)
    ph = ctx.frames(tl.get("playhead", 0.0))
    cands = global_gaps(model, include_leading=True) + partial_gaps(model)
    if str(direction).lower().startswith("prev") or str(direction).lower() == "last":
        pool = [g for g in cands if g.start < ph - 0]
        hit = max(pool, key=lambda g: (g.start, g.scope == "all"), default=None)
    else:
        pool = [g for g in cands if g.start > ph]
        hit = min(pool, key=lambda g: (g.start, g.scope != "all"), default=None)
    if not hit:
        return "No " + ("previous" if str(direction).lower().startswith("prev") else "next") + " gap."
    secs = hit.start / fps
    r = ctx.pp("setPlayheadPosition", {"seconds": secs})
    got = float((r or {}).get("seconds", secs)) if isinstance(r, dict) else secs
    if abs(got - secs) > _tolerance(fps):
        raise SkillError("Premiere did not move the playhead to the gap")
    return f"Playhead at the gap at {fmt_time(secs)}: {fmt_len(hit.length, fps)} on " + \
        ("all tracks" if hit.scope == "all" else hit.scope) + "."


# ================================================================ commands (instant, no AI)

_THE = r"(?:the |all |all the |all of the |every )?"


@command("gaps_list",
         r"(?:list|show|find|check)(?: me)? " + _THE + r"(?:gaps|empty spaces?)(?: in (?:the |this )?(?:timeline|sequence))?",
         r"how many gaps(?: are there)?(?: in (?:the |this )?(?:timeline|sequence))?",
         r"are there any (?:gaps|empty spaces)(?: in (?:the |this )?(?:timeline|sequence))?",
         r"(?:list|show|find) (?:the )?gaps on (?P<track>{track})",
         examples=["list the gaps", "how many gaps are there", "show me all gaps in the timeline", "find gaps on v1"])
def gaps_list(ctx, track=None):
    return list_gaps(ctx, track=track)


@command("gaps_next",
         r"(?:go to |jump to |skip to |find )?(?:the )?next gap",
         examples=["go to the next gap", "next gap", "jump to the next gap"])
def gaps_next(ctx):
    return go_to_gap(ctx, "next")


@command("gaps_previous",
         r"(?:go to |jump to |skip to |find )?(?:the )?(?:previous|last|prior) gap",
         examples=["go to the previous gap", "previous gap", "jump to the last gap"])
def gaps_previous(ctx):
    return go_to_gap(ctx, "previous")


@command("gaps_close_all",
         r"(?:remove|close|delete|fill|ripple delete|get rid of) " + _THE + r"(?:gaps|empty spaces?)(?: in (?:the |this )?(?:timeline|sequence))?",
         r"close up (?:all )?(?:the )?gaps",
         examples=["remove all gaps", "close all the gaps in the timeline", "get rid of the empty spaces", "close up the gaps"])
def gaps_close_all(ctx):
    return close_gaps(ctx)


@command("gaps_close_track",
         r"(?:remove|close|delete|fill|ripple delete) " + _THE + r"gaps (?:on|in) (?P<track>{track})",
         examples=["close the gaps on v1", "remove all gaps on audio 2"])
def gaps_close_track(ctx, track):
    return close_gaps(ctx, mode="track", track=track)


@command("gaps_close_small",
         r"(?:remove|close|delete) (?:all )?(?:the )?gaps (?:shorter|smaller|less) than (?P<secs>{num})(?: a)? (?:seconds?|secs?)",
         r"(?:remove|close|delete) (?:all )?(?:the )?(?:tiny|small|little|short) gaps",
         examples=["remove gaps shorter than half a second", "close the tiny gaps", "close all gaps less than 2 seconds"])
def gaps_close_small(ctx, secs=None):
    return close_gaps(ctx, max_seconds=num(secs, 1.0) or 1.0)


@command("gaps_close_here",
         r"(?:remove|close|delete|fill|ripple delete) (?:this|the|that) gap(?: here)?",
         r"close (?:the )?gap (?:here|at the playhead|under the playhead)",
         examples=["close this gap", "remove the gap here", "ripple delete this gap", "close the gap at the playhead"])
def gaps_close_here(ctx):
    return close_gap_here(ctx)


# ================================================================ tools (for the AI)

@tool("gaps_list", "List the gaps (empty stretches) in the timeline: gaps on all tracks and gaps on single tracks, "
      "with time, length and anything that blocks closing them (locked tracks).",
      {"track": "optional, like V1 or A2: only that track", "min_seconds": "optional number: ignore shorter gaps"},
      keywords=["gap", "empty", "space", "find gaps", "dead air"])
def gaps_list_tool(ctx, track=None, min_seconds=0):
    return list_gaps(ctx, track=track, min_seconds=float(min_seconds or 0))


@tool("gaps_goto", "Move the playhead to the next or previous gap in the timeline.",
      {"direction": "next|previous"}, keywords=["gap", "jump", "navigate", "empty"])
def gaps_goto_tool(ctx, direction="next"):
    return go_to_gap(ctx, direction)


@tool("gaps_close", "Close gaps by moving clips left without breaking sync. mode=sync (default) closes only gaps empty on "
      "every track and shifts all tracks together; mode=track closes the gaps of one track and moves linked clips with "
      "them. Skips locked tracks. Large changes ask the user first. Use here=true for the gap under the playhead.",
      {"mode": "sync|track", "track": "required for mode=track, like V1", "here": "true: only the gap under the playhead",
       "min_seconds": "optional: only gaps at least this long", "max_seconds": "optional: only gaps at most this long",
       "include_start": "true/false: also close the empty space before the first clip (default true for sync, false for track)"},
      keywords=["gap", "ripple delete", "close gaps", "remove gaps", "empty space", "remove silence gaps", "tighten"])
def gaps_close_tool(ctx, mode="sync", track=None, here=False, min_seconds=0, max_seconds=None, include_start=None):
    if str(here).lower() in ("true", "1", "yes"):
        return close_gap_here(ctx)
    return close_gaps(ctx, mode=str(mode or "sync").lower(), track=track, min_seconds=float(min_seconds or 0),
                      max_seconds=float(max_seconds) if max_seconds not in (None, "") else None,
                      include_start=None if include_start in (None, "") else str(include_start).lower() in ("true", "1", "yes"))
