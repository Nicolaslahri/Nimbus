"""Selection skill: choose which clips are selected on the timeline, and report what is selected.

Instant commands ("select all on v2", "select everything after the playhead", "deselect all", "what is selected")
and one AI tool (selection_select / selection_info). Every change is read back from Premiere and reported as it is.
Planning is pure Python on the timeline snapshot (unit-tested); Premiere work is one call (nimbusSelectionApply).
"""
from __future__ import annotations

import json
import os
import re

from .core import SkillError, command, num, tool, track as parse_track

# Premiere's 16 label colours, in index order (matches nimbusSelLabels in selection.jsx).
LABELS = ["violet", "iris", "caribbean", "lavender", "cerulean", "forest", "rose", "mango",
          "purple", "blue", "teal", "magenta", "tan", "green", "brown", "yellow"]
_LABEL_ALIASES = {"red": "rose", "orange": "mango", "pink": "magenta", "cyan": "caribbean", "aqua": "caribbean",
                  "turquoise": "teal", "light blue": "cerulean", "sky blue": "cerulean", "dark blue": "iris",
                  "grey": "tan", "gray": "tan", "lime": "green", "violet": "violet", "indigo": "iris"}
NAME_LIMIT = 4          # clip names listed in a summary


# ================================================================ pure planning (no Premiere)

def ref(kind: str, track_i: int, clip: dict) -> dict:
    """A clip reference row: the identity plus what the summary needs."""
    return {"kind": kind, "track": track_i, "index": clip["index"], "name": clip.get("name", ""),
            "start": float(clip["start"]), "end": float(clip["end"])}


def _tracks(tl: dict, kind: str | None):
    kinds = [kind] if kind in ("video", "audio") else ["video", "audio"]
    for k in kinds:
        for t in tl["tracks"][k]:
            yield k, t


def _scope_tracks(tl: dict, kind: str | None, track_i: int | None):
    """(rows kept, locked clips skipped) for the tracks in scope. Locked tracks cannot be selected."""
    keep, skipped = [], 0
    for k, t in _tracks(tl, kind):
        if track_i is not None and t["index"] != track_i:
            continue
        if t.get("locked"):
            skipped += len(t["clips"])
            continue
        keep.extend(ref(k, t["index"], c) for c in t["clips"])
    return keep, skipped


def plan_all(tl, kind=None, track_i=None):
    return _scope_tracks(tl, kind, track_i)


def plan_after(tl, t, kind=None, track_i=None, eps=1e-4):
    """Track select forward: every clip that is under the playhead or starts after it."""
    rows, skipped = _scope_tracks(tl, kind, track_i)
    return [r for r in rows if r["end"] > t + eps], skipped


def plan_before(tl, t, kind=None, track_i=None, eps=1e-4):
    rows, skipped = _scope_tracks(tl, kind, track_i)
    return [r for r in rows if r["start"] < t - eps], skipped


def plan_range(tl, start, end, kind=None, track_i=None, eps=1e-4):
    """Clips that overlap [start, end]."""
    rows, skipped = _scope_tracks(tl, kind, track_i)
    return [r for r in rows if r["end"] > start + eps and r["start"] < end - eps], skipped


def plan_under(tl, t, kind=None, track_i=None, every_track=False, eps=1e-6):
    """The clip under time t. On one track: that clip. Otherwise the topmost video clip (else the lowest-numbered
    audio clip); every_track=True takes one clip from every unlocked track instead."""
    rows, skipped = _scope_tracks(tl, kind, track_i)
    hit = [r for r in rows if r["start"] - eps <= t < r["end"] - eps]
    if every_track or track_i is not None:
        return hit, skipped
    video = sorted((r for r in hit if r["kind"] == "video"), key=lambda r: -r["track"])
    if video and kind != "audio":
        return video[:1], skipped
    audio = sorted((r for r in hit if r["kind"] == "audio"), key=lambda r: r["track"])
    return audio[:1], skipped


def plan_invert(tl):
    rows, skipped = _scope_tracks(tl, None, None)
    chosen = {(r["kind"], r["track"], r["index"]) for k, t in _tracks(tl, None) for r in
              (ref(k, t["index"], c) for c in t["clips"] if c.get("selected"))}
    return [r for r in rows if (r["kind"], r["track"], r["index"]) not in chosen], skipped


def _base(path: str) -> str:
    return os.path.splitext(os.path.basename(path or ""))[0].lower()


def plan_name(tl, text, kind=None, track_i=None):
    """Clips whose name matches text. An exact (case-insensitive) match beats a partial one.
    Returns (rows, skipped, how) with how = "exactly" or "containing"."""
    want = re.sub(r"\s+", " ", text.strip().strip("\"'").lower())
    if not want:
        raise SkillError("say part of the clip name to look for")
    media = {(k, t["index"], c["index"]): c.get("mediaPath", "") for k, t in _tracks(tl, kind) for c in t["clips"]}
    rows, skipped = _scope_tracks(tl, kind, track_i)

    def names(r):
        return [r["name"].lower(), _base(media.get((r["kind"], r["track"], r["index"]), ""))]
    exact = [r for r in rows if want in names(r)]
    if exact:
        return exact, skipped, "exactly"
    return [r for r in rows if any(want in n for n in names(r) if n)], skipped, "containing"


def label_index(text: str) -> int | None:
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    t = _LABEL_ALIASES.get(t, t)
    if t in LABELS:
        return LABELS.index(t)
    if t.isdigit() and int(t) < len(LABELS):
        return int(t)
    return None


def fmt_time(s: float) -> str:
    s = max(0.0, float(s))
    m, sec = divmod(s, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{sec:04.1f}" if h else (f"{m}:{sec:04.1f}" if m else f"{sec:.1f}s")


def track_label(kind: str, i: int) -> str:
    return f"{'V' if kind == 'video' else 'A'}{i + 1}"


def summarize(rows: list[dict]) -> str:
    """'3 clips selected: 2 on V1, 1 on A1, 0:04.0 to 0:19.5 (Intro, Wide, ...)'."""
    if not rows:
        return "Nothing is selected"
    n = len(rows)
    per: dict[str, int] = {}
    for r in sorted(rows, key=lambda r: (r["kind"] != "video", r["track"])):
        per[track_label(r["kind"], r["track"])] = per.get(track_label(r["kind"], r["track"]), 0) + 1
    where = ", ".join(f"{c} on {k}" for k, c in per.items())
    names = [r["name"] for r in sorted(rows, key=lambda r: (r["start"], r["track"])) if r["name"]]
    seen: list[str] = []
    for nm in names:
        if nm not in seen:
            seen.append(nm)
    shown = ", ".join(seen[:NAME_LIMIT]) + (f" and {len(seen) - NAME_LIMIT} more" if len(seen) > NAME_LIMIT else "")
    start, end = min(r["start"] for r in rows), max(r["end"] for r in rows)
    span = f", {fmt_time(start)} to {fmt_time(end)} ({fmt_time(end - start)} long)" if n > 1 else f", {fmt_time(start)} to {fmt_time(end)}"
    return f"{n} clip{'s' if n != 1 else ''} selected: {where}{span}" + (f" ({shown})" if shown else "")


def _plural(n: int, word: str = "clip") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# ================================================================ talking to Premiere

def _scope_words(kind, track_i) -> str:
    if track_i is not None:
        return f" on {track_label(kind or 'video', track_i)}"
    return {"video": " on the video tracks", "audio": " on the audio tracks"}.get(kind or "", "")


def _check_track(tl, kind, track_i):
    """Resolve a track request against the sequence; returns (kind, index) or raises a clear error."""
    if track_i is None:
        return kind, None
    kind = kind or "video"
    n = len(tl["tracks"][kind])
    if track_i >= n:
        raise SkillError(f"there is no {track_label(kind, track_i)}: this sequence has {n} {kind} track{'s' if n != 1 else ''}")
    return kind, track_i


def _apply(ctx, rows, label_spec=None, add=False):
    """Select rows (and/or label matches) in Premiere in one call; returns the verified read-back."""
    spec = {"clear": not add,
            "clips": [{"kind": r["kind"], "track": r["track"], "index": r["index"]} for r in rows]}
    if label_spec:
        spec["label"] = label_spec
    with ctx.group("Select clips"):
        res = ctx.change("nimbusSelectionApply", {"specJson": json.dumps(spec)}, undo_steps=0)
    return res


def _report(res: dict, what: str, skipped: int = 0, add: bool = False) -> str:
    """Say what Premiere's read-back shows, never what we hoped for."""
    sel = res.get("selected", [])
    got = res.get("matched", 0)
    asked = res.get("requested", 0)
    extra = len(sel) - got
    parts = [f"Selected {_plural(got)} {what}".rstrip()]
    if not res.get("verified"):
        parts = [f"Only {got} of {asked} clips {what} ended up selected".replace("  ", " ")]
    if extra > 0 and not add:
        parts.append(f"plus {extra} linked clip{'s' if extra != 1 else ''} Premiere selected with them")
    elif add:
        parts.append(f"{_plural(len(sel))} selected in total")
    if skipped:
        parts.append(f"skipped {_plural(skipped)} on locked tracks")
    return ", ".join(parts)


def _select(ctx, rows, skipped, what, empty_msg, add=False):
    if not rows:
        extra = f" ({_plural(skipped)} on locked tracks were skipped)" if skipped else ""
        raise SkillError(empty_msg + extra)
    res = _apply(ctx, rows, add=add)
    return _report(res, what, skipped, add)


# ================================================================ operations (shared by commands and the tool)

def select_under(ctx, kind=None, track_i=None, every_track=False):
    tl = ctx.timeline()
    kind, track_i = _check_track(tl, kind, track_i)
    t = float(tl["playhead"])
    rows, skipped = plan_under(tl, t, kind, track_i, every_track)
    where = _scope_words(kind, track_i)
    if not rows:
        raise SkillError(f"no clip under the playhead{where} at {fmt_time(t)}" + (" (that track is locked)" if skipped else ""))
    res = _apply(ctx, rows)
    name = rows[0]["name"] or "clip"
    if res.get("verified") and len(rows) == 1:
        extra = len(res["selected"]) - 1
        link = f" (plus {extra} linked)" if extra > 0 else ""
        return f"Selected {name} on {track_label(rows[0]['kind'], rows[0]['track'])}{link}"
    return _report(res, f"under the playhead{where}", skipped)


def select_all(ctx, kind=None, track_i=None):
    tl = ctx.timeline()
    kind, track_i = _check_track(tl, kind, track_i)
    rows, skipped = plan_all(tl, kind, track_i)
    return _select(ctx, rows, skipped, _scope_words(kind, track_i).strip() or "in the sequence",
                   "no clips to select" + _scope_words(kind, track_i))


def select_after(ctx, kind=None, track_i=None):
    tl = ctx.timeline()
    kind, track_i = _check_track(tl, kind, track_i)
    t = float(tl["playhead"])
    rows, skipped = plan_after(tl, t, kind, track_i)
    return _select(ctx, rows, skipped, f"from the playhead ({fmt_time(t)}) onward{_scope_words(kind, track_i)}",
                   f"no clips after the playhead{_scope_words(kind, track_i)}")


def select_before(ctx, kind=None, track_i=None):
    tl = ctx.timeline()
    kind, track_i = _check_track(tl, kind, track_i)
    t = float(tl["playhead"])
    rows, skipped = plan_before(tl, t, kind, track_i)
    return _select(ctx, rows, skipped, f"before the playhead ({fmt_time(t)}){_scope_words(kind, track_i)}",
                   f"no clips before the playhead{_scope_words(kind, track_i)}")


def select_range(ctx, start=None, end=None, kind=None, track_i=None):
    tl = ctx.timeline()
    kind, track_i = _check_track(tl, kind, track_i)
    s = float(tl.get("inPoint", 0)) if start is None else float(start)
    e = float(tl.get("outPoint", tl.get("seconds", 0))) if end is None else float(end)
    if e <= s:
        raise SkillError("the range is empty: set in and out points, or give a start and end")
    rows, skipped = plan_range(tl, s, e, kind, track_i)
    return _select(ctx, rows, skipped, f"between {fmt_time(s)} and {fmt_time(e)}{_scope_words(kind, track_i)}",
                   f"no clips between {fmt_time(s)} and {fmt_time(e)}")


def select_name(ctx, name, kind=None, track_i=None, add=False):
    tl = ctx.timeline()
    kind, track_i = _check_track(tl, kind, track_i)
    rows, skipped, how = plan_name(tl, name, kind, track_i)
    return _select(ctx, rows, skipped, f"named {how} \"{name.strip()}\"{_scope_words(kind, track_i)}",
                   f"no clip is named like \"{name.strip()}\"", add=add)


def select_label(ctx, color, kind=None, track_i=None, add=False):
    idx = label_index(color)
    if idx is None:
        raise SkillError(f"{color!r} is not a Premiere label colour; they are {', '.join(LABELS)}")
    tl = ctx.timeline()
    kind, track_i = _check_track(tl, kind, track_i)
    spec = {"indices": [idx], "kind": kind or "", "track": -1 if track_i is None else track_i}
    res = _apply(ctx, [], label_spec=spec, add=add)
    if not res.get("labelsSupported", True):
        raise SkillError("this Premiere version does not tell me clip label colours; use names instead")
    if res.get("requested", 0) == 0:
        raise SkillError(f"no clips on the timeline have the {LABELS[idx].title()} label" + _scope_words(kind, track_i))
    return _report(res, f"with the {LABELS[idx].title()} label{_scope_words(kind, track_i)}", 0, add)


def select_invert(ctx):
    tl = ctx.timeline()
    rows, skipped = plan_invert(tl)
    before = sum(1 for k, t in _tracks(tl, None) for c in t["clips"] if c.get("selected"))
    if not rows:
        res = _apply(ctx, [])
        return f"Everything was already selected, so the selection is now empty ({_plural(res.get('count', 0))} selected)"
    res = _apply(ctx, rows)
    return _report(res, f"(was {before} selected, now the opposite)", skipped)


def select_none(ctx):
    tl = ctx.timeline()
    before = sum(1 for k, t in _tracks(tl, None) for c in t["clips"] if c.get("selected"))
    res = _apply(ctx, [])
    left = res.get("count", 0)
    if left:
        return f"Tried to deselect, but {_plural(left)} still show as selected"
    return f"Deselected {_plural(before)}" if before else "Nothing was selected"


def selection_info(ctx) -> str:
    res = ctx.pp("nimbusSelectionState", {})
    rows = res.get("selected", [])
    out = summarize(rows)
    labelled = [r for r in rows if r.get("label", -1) >= 0]
    if labelled:
        counts: dict[str, int] = {}
        for r in labelled:
            counts[LABELS[r["label"]].title()] = counts.get(LABELS[r["label"]].title(), 0) + 1
        out += ". Labels: " + ", ".join(f"{c} {n}" for n, c in counts.items())
    return out


# ================================================================ commands (instant, no AI)

def _tr(track_text):
    t = parse_track(track_text) if track_text else None
    return t if t else (None, None)


def _kind(word):
    w = (word or "").lower()
    return "video" if w.startswith("video") else "audio" if w.startswith("audio") else None


_ON = r"(?: (?:on|in|from) (?:the )?(?P<trk>{track}))?"
_COLOR = "|".join(sorted(LABELS + list(_LABEL_ALIASES), key=len, reverse=True))
_KIND = r"(?: (?:on|in|from) (?:the )?(?P<kind>video|audio)(?: tracks?)?)?"


@command("selection_under_playhead",
         r"select (?:the )?(?:clip|shot)(?: (?:under|at|on|beneath) (?:the )?(?:playhead|cursor)| here| under me)" + _ON,
         r"select (?:the )?clip (?:on|in) (?P<trk2>{track})(?: (?:under|at) (?:the )?playhead)?",
         r"select (?:the )?(?:current|this) clip",
         examples=["select the clip under the playhead", "select the clip under the playhead on v2",
                   "select the clip on a1", "select this clip"])
def _cmd_under(ctx, trk=None, trk2=None):
    kind, i = _tr(trk or trk2)
    return select_under(ctx, kind, i)


@command("selection_under_all_tracks",
         r"select (?:every|all) (?:clips?|layers?) (?:under|at) (?:the )?playhead",
         examples=["select all clips under the playhead", "select every clip at the playhead"])
def _cmd_under_all(ctx):
    return select_under(ctx, every_track=True)


@command("selection_all",
         r"select (?:all|everything)(?: clips)?" + _ON + _KIND,
         r"select all (?P<kind2>video|audio)(?: clips)?",
         r"select (?:the )?whole (?:timeline|sequence)",
         examples=["select all", "select everything", "select all on v2", "select all video clips",
                   "select all clips on audio tracks"])
def _cmd_all(ctx, trk=None, kind=None, kind2=None):
    k, i = _tr(trk)
    return select_all(ctx, k or _kind(kind or kind2), i)


@command("selection_after_playhead",
         r"select (?:everything|all|all clips|clips|the rest)" + r" (?:after|past|from|forward from|to the right of) (?:the )?(?:playhead|cursor)(?: onward| forward)?" + _ON + _KIND,
         r"track select forward" + _ON + _KIND,
         r"select forward" + _ON + _KIND,
         r"select (?:everything|all) to the right" + _ON,
         examples=["select all after the playhead on v1", "track select forward", "select forward on a2",
                   "select everything to the right", "select everything after the playhead on video"])
def _cmd_after(ctx, trk=None, kind=None):
    k, i = _tr(trk)
    return select_after(ctx, k or _kind(kind), i)


@command("selection_before_playhead",
         r"select (?:everything|all|all clips|clips) (?:before|up to|to the left of) (?:the )?(?:playhead|cursor)" + _ON + _KIND,
         r"track select backward" + _ON + _KIND,
         r"select backward" + _ON + _KIND,
         examples=["select all before the playhead on v1", "track select backward",
                   "select everything to the left of the playhead", "select everything before the playhead on audio"])
def _cmd_before(ctx, trk=None, kind=None):
    k, i = _tr(trk)
    return select_before(ctx, k or _kind(kind), i)


@command("selection_clear",
         r"(?:deselect|unselect)(?: (?:all|everything|all clips|the clips))?",
         r"clear (?:the |my )?selection",
         r"select nothing",
         r"drop (?:the |my )?selection",
         examples=["deselect all", "deselect everything", "clear the selection", "select nothing"])
def _cmd_clear(ctx):
    return select_none(ctx)


@command("selection_invert",
         r"invert (?:the |my )?selection", r"select the (?:opposite|inverse)",
         examples=["invert the selection", "invert selection"])
def _cmd_invert(ctx):
    return select_invert(ctx)


_NOT_A_NAME = r"(?!(?:all|every|each|video|audio|the|these|those|my|selected|everything)\b)"


@command("selection_named",
         r"select (?:all )?(?:the )?clips? (?:named|called|with (?:the )?name|matching|containing) (?P<name>.+?)" + _ON,
         r"select (?:all )?clips? with (?P<name3>(?!(?:the )?" + _COLOR + r"(?: label| colou?r)?\b).+?)" + _ON,
         r"select (?:all )?" + _NOT_A_NAME + r"(?P<name2>.+?) clips" + _ON,
         examples=["select clips named interview", "select all clips called b-roll", "select clips matching drone",
                   "select the clip named intro on v1", "select drone clips"])
def _cmd_named(ctx, name=None, name2=None, name3=None, trk=None):
    k, i = _tr(trk)
    return select_name(ctx, (name or name2 or name3 or "").strip(), k, i)


@command("selection_by_label",
         r"select (?:all )?(?:the )?(?P<color>" + _COLOR + r") (?:label(?:l?ed)? )?clips?(?: with (?:that |the )?label)?" + _ON,
         r"select (?:all )?clips? (?:with|labell?ed|coloured|colored) (?:the )?(?P<color2>" + _COLOR + r")(?: label| colou?r)?" + _ON,
         priority=1,
         examples=["select all green label clips", "select clips with the blue label", "select clips labeled rose",
                   "select all mango labelled clips on v1"])
def _cmd_label(ctx, color=None, color2=None, trk=None):
    k, i = _tr(trk)
    return select_label(ctx, color or color2, k, i)


@command("selection_between_in_out",
         r"select (?:all )?(?:the )?clips? (?:between|from|within|in) (?:the )?in(?: point)?(?: and| to) (?:the )?out(?: point)?" + _ON + _KIND,
         r"select (?:the )?(?:in to out|in/out|marked) range",
         examples=["select clips between in and out", "select all clips between the in point and out point",
                   "select the in to out range"])
def _cmd_range(ctx, trk=None, kind=None):
    k, i = _tr(trk)
    return select_range(ctx, kind=k or _kind(kind), track_i=i)


@command("selection_info",
         r"what(?:'s| is| do i have| have i got) (?:currently )?selected",
         r"what (?:clips? )?(?:is|are) (?:currently )?selected",
         r"how many clips (?:are|is) selected",
         r"(?:show|tell me|read) (?:me )?(?:the |my )?selection",
         r"selection (?:info|status|summary)",
         examples=["what is selected", "what's selected", "how many clips are selected", "tell me the selection"])
def _cmd_info(ctx):
    return selection_info(ctx)


# ================================================================ the AI tool

@tool("selection_select",
      "Select clips on the timeline (replaces the current selection unless add is true) and report what Premiere "
      "now has selected. mode: under_playhead | all | after_playhead | before_playhead | name | label | range | "
      "invert | none. Optional track like 'v2' or 'a1', or kind video|audio.",
      {"mode": "under_playhead|all|after_playhead|before_playhead|name|label|range|invert|none",
       "track": "optional, e.g. v2 or a1 (limits the selection to that track)",
       "kind": "optional video|audio (limits the selection to those tracks)",
       "name": "mode name: part of the clip or file name",
       "label": "mode label: Premiere label colour, e.g. green, rose, mango",
       "start": "mode range: start seconds (default the in point)", "end": "mode range: end seconds (default the out point)",
       "add": "true to add to the current selection (name and label modes)",
       "every_track": "mode under_playhead: true selects the clip on every track"},
      keywords=["select", "selection", "deselect", "track select forward", "label colour", "highlight clips", "pick clips"])
def selection_select(ctx, mode="under_playhead", track=None, kind=None, name=None, label=None, start=None,
                     end=None, add=False, every_track=False):
    mode = (mode or "").lower().replace("-", "_").replace(" ", "_")
    k, i = _tr(track)
    k = k or _kind(kind)
    add = str(add).lower() in ("true", "1", "yes")
    if mode in ("under_playhead", "under", "playhead", "current"):
        return select_under(ctx, k, i, str(every_track).lower() in ("true", "1", "yes"))
    if mode == "all":
        return select_all(ctx, k, i)
    if mode in ("after_playhead", "after", "forward"):
        return select_after(ctx, k, i)
    if mode in ("before_playhead", "before", "backward"):
        return select_before(ctx, k, i)
    if mode == "name":
        if not name:
            raise SkillError("give a name to look for")
        return select_name(ctx, str(name), k, i, add)
    if mode == "label":
        if not label:
            raise SkillError("give a label colour")
        return select_label(ctx, str(label), k, i, add)
    if mode == "range":
        return select_range(ctx, num(start), num(end), k, i)
    if mode == "invert":
        return select_invert(ctx)
    if mode in ("none", "clear", "deselect"):
        return select_none(ctx)
    raise SkillError(f"unknown selection mode {mode!r}")


@tool("selection_info", "Say which clips are selected on the timeline: count, tracks, time span, names and label colours.", {},
      keywords=["what is selected", "selected clips", "selection summary"])
def selection_info_tool(ctx):
    return selection_info(ctx)
