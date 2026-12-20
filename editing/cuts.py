"""Cutting: cut on targeted or named tracks, cut at a time, extract / lift the in-to-out range, ripple delete / lift clips.

Everything is planned in plain Python from one timeline snapshot (plan_cut, plan_range, plan_delete: unit-tested
without Premiere) and then done by ONE bridge call, nimbusCutsApply (host/nimbus/cuts.jsx), which reads the
timeline back to verify. Locked tracks are never touched; linked audio/video partners go with their clip.

Words: "cut" = razor, "lift" = remove and leave the gap, "extract" / "ripple delete" = remove and close the gap.
"""
from __future__ import annotations

import json
import re

import premiere

from .core import Context, NeedsApproval, SkillError, command, normalize, tool

KINDS = ("video", "audio")
BIG_CLIPS = 6          # removing this many clips at once asks first
BIG_SHARE = 0.5        # ...as does extracting half the sequence or more


# ================================================================ pure helpers (no Premiere)

def label(kind: str, idx: int) -> str:
    return ("V" if kind == "video" else "A") + str(idx + 1)


def labels(refs) -> str:
    return ", ".join(label(k, i) for k, i in refs)


def fmt(t: float) -> str:
    """12.5 -> '12.50 s'; 95.5 -> '1:35.50'; 3725 -> '1:02:05.00'."""
    t = max(0.0, float(t))
    if t < 60:
        return f"{t:.2f} s"
    h, rest = divmod(t, 3600)
    m, s = divmod(rest, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}" if h else f"{int(m)}:{s:05.2f}"


def parse_time(v) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    s = premiere._seconds(str(v))
    if s is None:
        raise SkillError(f"not a time: {v}")
    return float(s)


def as_bool(v, default: bool) -> bool:
    if v is None or v == "":
        return default
    if isinstance(v, str):
        return v.strip().lower() not in ("false", "no", "0", "off")
    return bool(v)


def tol(tl: dict) -> float:
    """Half a frame: times closer than this are the same edit point."""
    return 0.45 / float(tl.get("fps") or 30)


_TRK_ITEM = re.compile(r"(video|audio)(?: track)? (\d+)|track (\d+)|(?<![a-z])([va])\s*(\d+)")


def parse_track_list(text: str) -> list[tuple[str, int | None]]:
    """'v1 and a1' -> [('video',0),('audio',0)]; 'video' -> [('video',None)] (None = every track of that kind)."""
    t = normalize(str(text))
    out: list[tuple[str, int | None]] = []
    for m in _TRK_ITEM.finditer(t):
        if m.group(1):
            out.append((m.group(1), int(m.group(2)) - 1))
        elif m.group(3):
            out.append(("video", int(m.group(3)) - 1))
        else:
            out.append(("video" if m.group(4) == "v" else "audio", int(m.group(5)) - 1))
    if not out:
        if re.search(r"\b(?:all|everything)\b", t):
            out = [("video", None), ("audio", None)]
        else:
            if re.search(r"\bvideo\b", t):
                out.append(("video", None))
            if re.search(r"\baudio\b", t):
                out.append(("audio", None))
    return out


def resolve_tracks(tl: dict, spec) -> tuple[list[tuple[str, int]], list[str]]:
    """Which tracks to work on. spec None/'targeted' = the targeted tracks, 'all', or 'v1 and a1' / 'video'.
    Locked tracks are dropped (and reported). Returns (refs, notes)."""
    tracks = tl["tracks"]
    if isinstance(spec, (list, tuple)):
        spec = " and ".join(str(s) for s in spec)
    word = str(spec or "").strip().lower()
    if word in ("", "targeted", "target", "active", "selected", "enabled"):
        refs = [(k, t["index"]) for k in KINDS for t in tracks[k] if t.get("targeted")]
        if not refs:
            raise SkillError("no tracks are targeted: switch on the track targets, or name tracks, like \"cut v1 and a1 here\"")
    else:
        items = parse_track_list(word)
        if not items:
            raise SkillError(f"I did not understand the tracks: {spec}")
        refs = []
        for kind, idx in items:
            if idx is None:
                refs += [(kind, t["index"]) for t in tracks[kind]]
            elif idx >= len(tracks[kind]):
                raise SkillError(f"this sequence has no {label(kind, idx)} (it has {len(tracks[kind])} {kind} tracks)")
            else:
                refs.append((kind, idx))
    seen, ordered = set(), []
    for r in sorted(refs, key=lambda r: (KINDS.index(r[0]), r[1])):
        if r not in seen:
            seen.add(r)
            ordered.append(r)
    locked = [r for r in ordered if tracks[r[0]][r[1]].get("locked")]
    usable = [r for r in ordered if r not in locked]
    if not usable:
        raise SkillError(f"{labels(locked)} {'is' if len(locked) == 1 else 'are'} locked: unlock {'it' if len(locked) == 1 else 'them'} first")
    notes = [f"skipped locked {labels(locked)}"] if locked else []
    return usable, notes


def _clips(tl: dict, ref) -> list[dict]:
    return tl["tracks"][ref[0]][ref[1]]["clips"]


def inout_range(tl: dict) -> tuple[float, float] | None:
    """The marked in/out range, or None when none is set (unset reads as nothing, or as the whole sequence)."""
    a, b, total, e = float(tl.get("inPoint") or 0), float(tl.get("outPoint") or 0), float(tl.get("seconds") or 0), tol(tl)
    if b <= a + e:
        return None
    if a <= e and b >= total - e:
        return None
    return a, b


def plan_cut(tl: dict, time: float, refs) -> tuple[list[dict], list[str]]:
    """Razors needed to cut at `time` on refs, and why some tracks need none."""
    e, razors, notes = tol(tl), [], []
    for ref in refs:
        clips = _clips(tl, ref)
        if any(c["start"] + e < time < c["end"] - e for c in clips):
            razors.append({"type": ref[0], "index": ref[1], "time": time})
        elif any(abs(time - c["start"]) <= e or abs(time - c["end"]) <= e for c in clips):
            notes.append(f"{label(*ref)} already has an edit there")
        else:
            notes.append(f"nothing on {label(*ref)} there")
    return razors, notes


def plan_range(tl: dict, start: float, end: float, refs, ripple: bool, sync: bool = False) -> dict:
    """Take [start,end] out of refs. ripple closes the gap on those tracks (sync: on other free tracks too)."""
    e = tol(tl)
    if end - start <= e:
        raise SkillError("that range is empty: put the out point after the in point")
    razors, removes, shifts, notes, left_alone = [], [], [], [], []
    touched = whole = 0
    for ref in refs:
        clips = _clips(tl, ref)
        for t in (start, end):
            if any(c["start"] + e < t < c["end"] - e for c in clips):
                razors.append({"type": ref[0], "index": ref[1], "time": t})
        over = [c for c in clips if c["start"] < end - e and c["end"] > start + e]
        if over:
            removes.append({"type": ref[0], "index": ref[1], "start": start, "end": end})
            touched += len(over)
            whole += sum(1 for c in over if c["start"] >= start - e and c["end"] <= end + e)
        if ripple and any(c["start"] >= end - e for c in clips):
            shifts.append({"type": ref[0], "index": ref[1], "start": start, "end": end})
    if ripple:
        for k in KINDS:
            for t in tl["tracks"][k]:
                ref = (k, t["index"])
                if ref in refs or not any(c["start"] >= end - e for c in t["clips"]):
                    continue
                blocked = t.get("locked") or any(c["start"] < end - e and c["end"] > start + e for c in t["clips"])
                if sync and not blocked:
                    shifts.append({"type": k, "index": t["index"], "start": start, "end": end})
                else:
                    left_alone.append(ref)
        if left_alone:
            notes.append(f"{labels(left_alone)} not moved")
    return {"razors": razors, "removes": removes, "shifts": shifts, "notes": notes,
            "touched": touched, "whole": whole, "start": start, "end": end}


def _merge(spans: list[tuple[float, float]], e: float) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for s, f in sorted(spans):
        if out and s <= out[-1][1] + e:
            out[-1][1] = max(out[-1][1], f)
        else:
            out.append([s, f])
    return [(s, f) for s, f in out]


def linked_partners(tl: dict, clip: dict) -> list[dict]:
    """Clips linked to `clip`: same media and same span on the other kind, or on other audio tracks."""
    e, out = tol(tl), []
    for kind in KINDS:
        for t in tl["tracks"][kind]:
            for c in t["clips"]:
                if kind == clip["type"] and t["index"] == clip["track"]:
                    continue
                if kind == clip["type"] and kind == "video":
                    continue
                same_media = (c.get("mediaPath") and c.get("mediaPath") == clip.get("mediaPath")) or \
                             (not c.get("mediaPath") and c.get("name") == clip.get("name"))
                if same_media and abs(c["start"] - clip["start"]) <= e and abs(c["end"] - clip["end"]) <= e:
                    out.append(_row(c, kind, t["index"]))
    return out


def _row(c: dict, kind: str, track_index: int) -> dict:
    return {"type": kind, "track": track_index, "index": c.get("index"), "name": c.get("name", ""),
            "start": c["start"], "end": c["end"], "mediaPath": c.get("mediaPath", "")}


def plan_delete(tl: dict, clips: list[dict], ripple: bool, sync: bool = False) -> dict:
    """Remove whole clips (dicts with type, track, start, end). ripple closes each gap on the clip's own track
    (sync: also on other free tracks that have nothing in the way)."""
    e = tol(tl)
    spans: dict[tuple[str, int], list[tuple[float, float]]] = {}
    for c in clips:
        spans.setdefault((c["type"], c["track"]), []).append((c["start"], c["end"]))
    removes, shifts, notes, merged_by = [], [], [], {}
    for ref in sorted(spans, key=lambda r: (KINDS.index(r[0]), r[1])):
        merged = _merge(spans[ref], e)
        merged_by[ref] = merged
        for s, f in merged:
            removes.append({"type": ref[0], "index": ref[1], "start": s, "end": f})
        if ripple:
            for s, f in sorted(merged, reverse=True):
                if any(c["start"] >= f - e and not any(a - e <= c["start"] and c["end"] <= b + e for a, b in merged)
                       for c in _clips(tl, ref)):
                    shifts.append({"type": ref[0], "index": ref[1], "start": s, "end": f})
    if ripple:
        every = _merge([sp for m in merged_by.values() for sp in m], e)
        left_alone = []
        for k in KINDS:
            for t in tl["tracks"][k]:
                ref = (k, t["index"])
                if ref in merged_by or not any(c["start"] >= every[0][0] for c in t["clips"]):
                    continue
                blocked = t.get("locked") or any(c["start"] < f - e and c["end"] > s + e for s, f in every for c in t["clips"])
                if sync and not blocked:
                    for s, f in sorted(every, reverse=True):
                        if any(c["start"] >= f - e for c in t["clips"]):
                            shifts.append({"type": k, "index": t["index"], "start": s, "end": f})
                elif any(c["start"] >= every[0][1] - e for c in t["clips"]):
                    left_alone.append(ref)
        if left_alone:
            notes.append(f"{labels(left_alone)} not moved")
    return {"razors": [], "removes": removes, "shifts": shifts, "notes": notes, "count": len(clips),
            "tracks": sorted(spans, key=lambda r: (KINDS.index(r[0]), r[1]))}


# ================================================================ doing it

def report_razor_form(result: dict) -> None:
    """Tell the capability table (P01, editing/capabilities.py) which razor form really worked, when it is importable."""
    form = (result or {}).get("razorForm")
    if not form or form == "none":
        return
    try:
        import importlib
        capabilities = importlib.import_module(".capabilities", __package__)   # sys.modules first, so a stand-in module is honoured
    except ImportError:
        return
    try:
        capabilities.report("razor_form", form, True)
    except Exception:  # noqa: BLE001 - a bookkeeping failure must never fail an edit
        pass


def _apply(ctx: Context, plan: dict) -> dict:
    """The one bridge call. Undo steps are counted from what Premiere really did, even when it stops half way."""
    body = {k: plan[k] for k in ("razors", "removes", "shifts")}
    r = ctx.change("nimbusCutsApply", {"planJson": json.dumps(body)}, undo_steps=0, timeout=60)
    ctx.steps += int(r.get("undoSteps") or 0)
    report_razor_form(r)
    if not r.get("verified"):
        why = "; ".join(r.get("problems") or ["unknown problem"])
        raise SkillError(f"Premiere did not finish the edit ({why}). Check the timeline; Ctrl+Z undoes what was done.")
    return r


def _say_notes(msg: str, notes: list[str]) -> str:
    return msg + (f" ({'; '.join(notes)})" if notes else "")


def do_cut(ctx: Context, time: float | None = None, spec=None) -> str:
    tl = ctx.timeline()
    t = ctx.snap(tl["playhead"] if time is None else time)
    if t < 0 or t > float(tl.get("seconds") or 0) + tol(tl):
        raise SkillError(f"{fmt(t)} is outside the sequence")
    refs, notes = resolve_tracks(tl, spec)
    razors, why = plan_cut(tl, t, refs)
    if not razors:
        return "Nothing to cut: " + "; ".join(why + notes)
    with ctx.group("Cut"):
        r = _apply(ctx, {"razors": razors, "removes": [], "shifts": []})
    done = [(x["type"], x["index"]) for x in r["razors"] if x.get("status") == "cut"]
    if not done:
        return "Nothing to cut: " + "; ".join(why + notes)
    skipped = [x for x in why if "already" in x or "nothing" in x]
    return _say_notes(f"Cut {labels(done)} at {fmt(t)}", notes + skipped)


def _needs_ok(ctx: Context, big: bool, summary: str, details: list[str]) -> None:
    if big and not ctx.approved:
        raise NeedsApproval(summary, details)


def do_range(ctx: Context, start: float | None, end: float | None, spec=None, ripple: bool = True,
             sync: bool = False, what: str = "in to out") -> str:
    tl = ctx.timeline()
    if start is None or end is None:
        rng = inout_range(tl)
        if not rng:
            raise SkillError("no in/out range is marked: set an in and an out point, or give a start and an end")
        start, end = rng
    start, end = ctx.snap(float(start)), ctx.snap(float(end))
    if end < start:
        start, end = end, start
    refs, notes = resolve_tracks(tl, spec)
    plan = plan_range(tl, start, end, refs, ripple, sync)
    if not plan["removes"] and not plan["shifts"]:
        return f"Nothing on {labels(refs)} between {fmt(start)} and {fmt(end)}"
    total = float(tl.get("seconds") or 0)
    verb = "Extract" if ripple else "Lift"
    _needs_ok(ctx, plan["whole"] >= BIG_CLIPS or (total > 0 and (end - start) >= BIG_SHARE * total),
              f"{verb} {fmt(start)} to {fmt(end)} ({end - start:.1f} s) from {labels(refs)}"
              f"{' and close the gap' if ripple else ''}? That is {plan['touched']} clip(s).",
              [f"{label(*r)}: {len(_clips(tl, r))} clips" for r in refs])
    with ctx.group(verb):
        r = _apply(ctx, plan)
    n = sum(x["count"] for x in r["removed"])
    moved = bool(r["shifted"])
    msg = (f"{'Extracted' if ripple else 'Lifted'} {end - start:.2f} s ({fmt(start)} to {fmt(end)}, {what}) from {labels(refs)}: "
           f"{n} clip{'s' if n != 1 else ''} removed" + (", later clips moved up" if moved else ", gap left" if not ripple else ""))
    return _say_notes(msg, notes + plan["notes"])


def _pick_clips(ctx: Context, tl: dict, target: str) -> list[dict]:
    """The clips 'this' means: the selection, else the clip under the playhead (optionally on one track)."""
    word = (target or "selected").strip().lower()
    if word in ("selected", "selection", "this", ""):
        sel = [_row(c, "video", c["track"]) for c in ctx.selected("video")] + \
              [_row(c, "audio", c["track"]) for c in ctx.selected("audio")]
        if sel:
            return sel
        word = "playhead"
    if word == "playhead":
        c = ctx.clip_at(tl["playhead"], "video") or ctx.clip_at(tl["playhead"], "audio")
        if not c:
            raise SkillError("select a clip or put the playhead over one")
        return [_row(c, c["trackType"], c["track"])]
    items = parse_track_list(word)
    if not items or items[0][1] is None:
        raise SkillError(f"I did not understand which clip: {target}")
    kind, idx = items[0]
    c = ctx.clip_at(tl["playhead"], kind, idx)
    if not c:
        raise SkillError(f"no clip on {label(kind, idx)} under the playhead")
    return [_row(c, kind, idx)]


def do_clips(ctx: Context, target: str = "selected", ripple: bool = True, linked: bool = True, sync: bool = False,
             clips: list | None = None) -> str:
    tl = ctx.timeline()
    if clips:
        picked = []
        for item in clips:
            ref = parse_track_list(str(item.get("track", "")))
            if not ref or ref[0][1] is None:
                raise SkillError(f"I did not understand the track in {item}")
            kind, idx = ref[0]
            rows = _clips(tl, (kind, idx)) if idx < len(tl["tracks"][kind]) else []
            n = int(item.get("index", item.get("clip", 0)))
            if n < 0 or n >= len(rows):
                raise SkillError(f"{label(kind, idx)} has no clip number {n}")
            picked.append(_row(rows[n], kind, idx))
    else:
        picked = _pick_clips(ctx, tl, target)
    chosen, notes = list(picked), []
    if linked:
        for c in picked:
            for p in linked_partners(tl, c):
                if all((p["type"], p["track"], p["start"]) != (q["type"], q["track"], q["start"]) for q in chosen):
                    chosen.append(p)
    locked = {(k, t["index"]) for k in KINDS for t in tl["tracks"][k] if t.get("locked")}
    kept = [c for c in chosen if (c["type"], c["track"]) not in locked]
    if len(kept) < len(chosen):
        skipped = sorted({(c["type"], c["track"]) for c in chosen if (c["type"], c["track"]) in locked})
        if not kept:
            raise SkillError(f"{labels(skipped)} {'is' if len(skipped) == 1 else 'are'} locked: unlock {'it' if len(skipped) == 1 else 'them'} first")
        notes.append(f"skipped locked {labels(skipped)}")
    plan = plan_delete(tl, kept, ripple, sync)
    verb = "Ripple delete" if ripple else "Lift"
    names = [f"{label(c['type'], c['track'])} {c['name'] or 'clip'} ({fmt(c['start'])} to {fmt(c['end'])})" for c in kept]
    _needs_ok(ctx, len(kept) >= BIG_CLIPS,
              f"{verb} {len(kept)} clips{' and close the gaps' if ripple else ''}?", names[:20])
    with ctx.group(verb):
        r = _apply(ctx, plan)
    n = sum(x["count"] for x in r["removed"])
    what = f"“{picked[0]['name']}”" if len(picked) == 1 and picked[0]["name"] else f"{len(picked)} clips"
    extra = len(kept) - len(picked)
    msg = (f"{'Ripple deleted' if ripple else 'Lifted'} {what} on {labels(plan['tracks'])}"
           + (f" (with {extra} linked clip{'s' if extra != 1 else ''})" if extra > 0 else "")
           + (", later clips moved up" if r["shifted"] else "" if ripple else ", gap left")
           + ("" if n >= len(kept) else f" [{n} removed]"))
    return _say_notes(msg, notes + plan["notes"])


def do_this(ctx: Context, ripple: bool) -> str:
    """'delete/lift this part': the marked in/out range if there is one, else the selected clips, else the clip under the playhead."""
    rng = inout_range(ctx.timeline())
    if rng:
        return do_range(ctx, rng[0], rng[1], None, ripple)
    return do_clips(ctx, "selected", ripple)


# ================================================================ instant commands

VERB = r"(?:cut|split|razor|slice)"
HERE = r"(?:here|at the playhead|now)"
TRK = (r"(?:{track}(?:(?:, and |, | and | )?{track})*"
       r"|(?:all |the )?(?:video|audio)(?: tracks?| only)?)")
TIME = (r"\d[\d:.]*(?:\s*(?:hours?|minutes?|mins?|seconds?|secs?|h|m|s))?"
        r"(?:\s*(?:and\s+)?\d+(?:\.\d+)?\s*(?:hours?|minutes?|mins?|seconds?|secs?|h|m|s))*")


@command("cuts_targeted",
         VERB + r" (?:(?:here|at the playhead|now) )?(?:on |for |in )?(?:only )?(?:the )?(?:targeted|selected|active|enabled) tracks?(?: " + HERE + ")?",
         examples=["cut here on targeted tracks", "cut the targeted tracks", "split targeted tracks at the playhead", "razor on the active tracks"])
def cuts_targeted(ctx: Context) -> str:
    return do_cut(ctx, None, None)


@command("cuts_named_tracks",
         VERB + r" (?:only )?(?:on |in )?(?P<tracks>" + TRK + r") " + HERE,
         VERB + r" " + HERE + r" (?:on|for|in) (?:the )?(?P<tracks>" + TRK + r")",
         examples=["cut v1 and a1 here", "cut video track 2 here", "split audio only at the playhead", "cut here on v1", "split here on v2"])
def cuts_named_tracks(ctx: Context, tracks: str) -> str:
    return do_cut(ctx, None, tracks)


@command("cuts_at_time",
         VERB + r" at (?P<time>" + TIME + r")(?: (?:on|for|in) (?:the )?(?P<tracks>" + TRK + r"))?",
         examples=["cut at 10 seconds", "split at 1:30 on v1 and a1", "razor at 2 minutes 5 seconds on video"])
def cuts_at_time(ctx: Context, time: str, tracks: str | None = None) -> str:
    return do_cut(ctx, parse_time(time), tracks)


@command("cuts_all_at_time",
         VERB + r" (?:all tracks|everything) at (?P<time>" + TIME + r")",
         examples=["cut everything at 45 seconds", "split all tracks at 1:10"])
def cuts_all_at_time(ctx: Context, time: str) -> str:
    return do_cut(ctx, parse_time(time), "all")


_PART = r"(?:this|the|that) (?:part|section|bit|range|marked (?:part|section|area|range))"
_INOUT = r"(?:the )?(?:in to out|in[ -]out|in and out|in/out)(?: range| section| part)?"


@command("cuts_delete_part",
         r"(?:delete|remove|cut out|take out|extract|ripple delete) " + _PART,
         r"(?:delete|remove|extract|ripple delete|cut out) " + _INOUT,
         examples=["delete this part", "remove the marked section", "extract in to out", "ripple delete the in to out range"])
def cuts_delete_part(ctx: Context) -> str:
    return do_this(ctx, True)


@command("cuts_lift_part",
         r"lift " + _PART,
         r"lift " + _INOUT,
         r"(?:delete|remove) " + _PART + r" (?:and |but )?(?:leave|keep) (?:a |the )?gap",
         r"lift (?:this|that|it|the selection)",
         examples=["lift this part", "lift in to out", "remove this section and leave a gap", "lift this"])
def cuts_lift_part(ctx: Context) -> str:
    return do_this(ctx, False)


@command("cuts_delete_clip",
         r"(?:ripple )?(?:delete|remove) (?:this|the|that) clip(?: and close the gap)?",
         r"ripple delete(?: (?:this|the|that) clip| (?:the )?(?:selection|selected(?: clips?)?)| it)?",
         r"(?:delete|remove) (?:the )?selected clips?(?: and close the gap)?",
         examples=["delete this clip", "ripple delete", "ripple delete the selection", "remove the selected clips", "delete this clip and close the gap"])
def cuts_delete_clip(ctx: Context) -> str:
    return do_clips(ctx, "selected", True)


@command("cuts_lift_clip",
         r"lift (?:this|the|that) clip",
         r"lift (?:the )?selected clips?",
         r"(?:delete|remove) (?:this|the|that|the selected) clips?(?: and| but)? (?:leave|keep|leaving) (?:a |the )?gap",
         r"(?:delete|remove) (?:this|the|that|the selected) clips? without (?:rippling|closing the gap)",
         examples=["lift this clip", "lift the selected clips", "delete this clip and leave the gap", "remove this clip without rippling"])
def cuts_lift_clip(ctx: Context) -> str:
    return do_clips(ctx, "selected", False)


# ================================================================ tools for the AI

@tool("cuts_cut", "Razor-cut at the playhead or a time on the targeted tracks, or on named tracks. Skips locked tracks and places that already have an edit.",
      {"time": "seconds on the timeline, or empty/'playhead' for the playhead", "tracks": "empty = targeted tracks; or 'v1,a1', 'video', 'audio', 'all'"},
      keywords=["cut", "split", "razor", "blade", "edit point"])
def cuts_cut(ctx: Context, time=None, tracks=None) -> str:
    t = None if time in (None, "", "playhead", "here") else parse_time(time)
    return do_cut(ctx, t, tracks)


@tool("cuts_remove_range", "Take a time range out of the timeline on the targeted or named tracks: extract (ripple, closes the gap) or lift (leaves a gap). Defaults to the marked in/out range. Splits clips at the range edges.",
      {"start": "seconds (empty = in point)", "end": "seconds (empty = out point)", "tracks": "empty = targeted tracks; or 'v1,a1', 'video', 'audio', 'all'",
       "ripple": "true = extract and close the gap (default), false = lift and leave a gap", "sync": "true = also move other unlocked tracks up"},
      keywords=["delete", "extract", "lift", "ripple", "remove", "in out", "gap", "section"])
def cuts_remove_range(ctx: Context, start=None, end=None, tracks=None, ripple=True, sync=False) -> str:
    s = None if start in (None, "") else parse_time(start)
    e = None if end in (None, "") else parse_time(end)
    if (s is None) != (e is None):
        raise SkillError("give both a start and an end, or neither to use the in/out points")
    return do_range(ctx, s, e, tracks, as_bool(ripple, True), as_bool(sync, False), "range" if s is not None else "in to out")


@tool("cuts_delete_clips", "Delete or lift whole clips: the selected clips, the clip under the playhead (or on one track), or specific clips. Ripple closes the gap; linked audio/video goes with the clip. Skips locked tracks.",
      {"target": "'selected' (default; falls back to the clip under the playhead), 'playhead', or a track like 'v2' for the clip under the playhead on it",
       "ripple": "true = ripple delete (default), false = lift and leave a gap", "linked": "true = include linked audio/video (default)",
       "sync": "true = also move other unlocked tracks up", "clips": "optional list of {track:'v1', index:3} (clip numbers from the timeline snapshot)"},
      keywords=["delete", "remove", "ripple", "lift", "clip", "gap", "selected"])
def cuts_delete_clips(ctx: Context, target="selected", ripple=True, linked=True, sync=False, clips=None) -> str:
    return do_clips(ctx, str(target or "selected"), as_bool(ripple, True), as_bool(linked, True), as_bool(sync, False), clips)
