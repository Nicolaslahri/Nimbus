"""Tracks: target, lock, mute/hide, solo, rename, add/delete tracks, move clips between tracks, sync lock.

Spoken forms (instant, no AI):  "target v2 and a1", "lock v1", "unlock all tracks", "mute a2", "solo a1",
"rename v2 to b-roll", "add a video track", "delete empty tracks", "put this clip on track 2".
Premiere work is done by integrations/premiere/panel/src/host/nimbus/tracks.jsx (set, read back, verified).
Pure planning (which tracks, what is free, what changes) is in plain functions so it is tested without Premiere.
"""
from __future__ import annotations

import json
import re

from .core import TRACK, NeedsApproval, SkillError, command, num, tool

_SEP_RX = r"(?:\s*,\s*(?:and\s+)?|\s+and\s+|\s*&\s*|\s+plus\s+)"
_ONE = TRACK
_LIST = rf"{_ONE}(?:{_SEP_RX}{_ONE})*"
_LIST2 = rf"{_ONE}(?:{_SEP_RX}{_ONE})+"      # two or more tracks (one track alone is gain.py's instant command)
_ALL = r"(?:all|every|everything)(?: the)?(?: (?:video|audio))?(?: tracks?)?"


def P(pattern: str) -> str:
    """Fill the ALL / LIST / TRACK placeholders in a command pattern (one track, a list of tracks, 'all tracks')."""
    return pattern.replace("ALL", _ALL).replace("LIST2", _LIST2).replace("LIST", _LIST).replace("TRACK", _ONE)



# ================================================================ track references

_REF = re.compile(r"^\s*(?:(?P<kind>video|audio)(?: track)?\s*(?P<n1>\d+)|(?P<k2>[va])\s*(?P<n2>\d+)|track\s*(?P<n3>\d+))\s*$", re.I)
_DEFAULT_NAME = re.compile(r"^(?:video|audio|[va])\s*\d+$", re.I)
_SEP = re.compile(r"\s*(?:,|&|\bplus\b|\band\b)\s*(?:and\s+)?", re.I)


def parse_ref(text) -> tuple[str | None, int | None, str | None]:
    """'v2' / 'video track 2' -> ('video', 1, None); 'a1' -> ('audio', 0, None); 'track 2' -> (None, 1, None) (kind
    decided by the caller); anything else is a track name -> (None, None, 'name')."""
    if isinstance(text, dict):
        return text.get("kind"), (int(text["index"]) if text.get("index") is not None else None), text.get("name")
    t = str(text or "").strip()
    m = _REF.match(t)
    if m:
        if m.group("kind"):
            return m.group("kind").lower(), int(m.group("n1")) - 1, None
        if m.group("k2"):
            return ("video" if m.group("k2").lower() == "v" else "audio"), int(m.group("n2")) - 1, None
        return None, int(m.group("n3")) - 1, None
    return None, None, t


def split_list(spec) -> list:
    """'v2 and a1', 'V1, V2', ['v1', 'a1'] -> list of refs (strings or dicts). Track names stay whole."""
    if isinstance(spec, (list, tuple)):
        return list(spec)
    s = str(spec or "").strip()
    if not s:
        return []
    # A name containing 'and' (e.g. 'music and sfx') is kept whole when it matches a track name: the caller resolves it.
    return [p.strip() for p in _SEP.split(s) if p.strip()]


def label(track: dict, kind: str) -> str:
    """'V2' or 'V2 (B-Roll)' when the track has a custom name."""
    short = f"{'V' if kind == 'video' else 'A'}{track['index'] + 1}"
    nm = (track.get("name") or "").strip()
    if nm and not _DEFAULT_NAME.match(nm):
        return f"{short} ({nm})"
    return short


def short_label(kind: str, index: int) -> str:
    return f"{'V' if kind == 'video' else 'A'}{index + 1}"


def join_words(items: list[str]) -> str:
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def fmt_time(sec: float) -> str:
    sec = max(0.0, float(sec))
    m, s = divmod(sec, 60)
    txt = f"{s:04.1f}"
    if txt.endswith(".0"):
        txt = txt[:-2]
    return f"{int(m)}:{txt}"


def resolve(tl: dict, ref, default_kind: str | None = None) -> tuple[str, int]:
    """One reference -> (kind, zero-based index) that exists in this timeline, else a SkillError that says what exists."""
    kind, idx, name = parse_ref(ref)
    tracks = tl["tracks"]
    if name:
        hits = [(k, t["index"]) for k in ("video", "audio") for t in tracks[k] if (t.get("name") or "").strip().lower() == name.lower()]
        if not hits:
            hits = [(k, t["index"]) for k in ("video", "audio") for t in tracks[k] if name.lower() in (t.get("name") or "").lower()]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise SkillError(f"no track called {name!r}")
        raise SkillError(f"more than one track matches {name!r}: " + join_words([short_label(k, i) for k, i in hits]))
    kind = kind or default_kind or "video"
    n = len(tracks[kind])
    if idx is None or idx < 0 or idx >= n:
        have = f"{short_label(kind, 0)}-{short_label(kind, n - 1)}" if n > 1 else (short_label(kind, 0) if n else "none")
        raise SkillError(f"there is no {short_label(kind, idx or 0)}; this sequence has {n} {kind} track{'s' if n != 1 else ''} ({have})")
    return kind, idx


def expand_spec(tl: dict, spec, default_kind: str | None = None, all_kind: str | None = None) -> list[tuple[str, int]]:
    """'all', 'all video', 'all audio tracks', 'v1 and a2', a list -> [(kind, index)] without repeats, in order.
    default_kind decides a bare 'track 2'; all_kind what a bare 'all' means (both kinds when None)."""
    if isinstance(spec, str):
        m = re.fullmatch(r"\s*(?:all|every|everything)(?: the)?(?: (video|audio))?(?: tracks?)?\s*", spec, re.I)
        if m:
            kinds = [m.group(1).lower()] if m.group(1) else (["video", "audio"] if all_kind is None else [all_kind])
            return [(k, t["index"]) for k in kinds for t in tl["tracks"][k]]
    out: list[tuple[str, int]] = []
    for ref in split_list(spec):
        pair = resolve(tl, ref, default_kind)
        if pair not in out:
            out.append(pair)
    if not out:
        raise SkillError("which tracks? say something like V2 or A1")
    return out


def _find(tl: dict, kind: str, index: int) -> dict:
    return tl["tracks"][kind][index]


# ================================================================ planning (pure)

def plan_flag(tl: dict, flag: str, value: bool, refs: list[tuple[str, int]]) -> tuple[list[dict], list[tuple[str, int]]]:
    """Ops that change `flag` (locked, muted, targeted, solo) to value, and the refs that already had it."""
    ops, already = [], []
    for kind, idx in refs:
        if _find(tl, kind, idx).get(flag) is value:
            already.append((kind, idx))
        else:
            ops.append({"kind": kind, "index": idx, flag: value})
    return ops, already


def plan_targets(tl: dict, wanted: list[tuple[str, int]], mode: str = "only") -> tuple[list[dict], list[tuple[str, int]]]:
    """mode only: exactly `wanted` is targeted within each kind named (the other kind is left alone);
    add: also target them; remove: untarget them; clear: untarget everything (wanted ignored)."""
    ops, unchanged = [], []
    if mode == "clear":
        for kind in ("video", "audio"):
            for t in tl["tracks"][kind]:
                if t.get("targeted"):
                    ops.append({"kind": kind, "index": t["index"], "targeted": False})
        return ops, unchanged
    want_set = set(wanted)
    kinds = {k for k, _ in wanted}
    for kind in ("video", "audio"):
        for t in tl["tracks"][kind]:
            key = (kind, t["index"])
            if mode == "remove":
                goal = False if key in want_set else None
            elif mode == "add":
                goal = True if key in want_set else None
            else:
                goal = (key in want_set) if kind in kinds else None
            if goal is None:
                continue
            if bool(t.get("targeted")) == goal:
                if key in want_set:
                    unchanged.append(key)
            else:
                ops.append({"kind": kind, "index": t["index"], "targeted": goal})
    return ops, unchanged


def overlapping(track: dict, start: float, end: float, ignore: set | None = None) -> list[dict]:
    """Clips on a track that overlap [start, end) by more than a thousandth of a second."""
    return [c for c in track["clips"]
            if c["start"] < end - 1e-3 and c["end"] > start + 1e-3 and (c.get("nodeId"), c["start"]) not in (ignore or set())]


def plan_move(tl: dict, clips: list[dict], dest_kind: str, dest_index: int) -> dict:
    """Which of `clips` can move to the destination track at the same time.
    Returns {moves: [...], skipped: [...names already there], blocked: [(clip, reason)]}."""
    dest = _find(tl, dest_kind, dest_index)
    moves, skipped, blocked, taken = [], [], [], []
    for c in sorted(clips, key=lambda c: (c["start"], c["track"])):
        if c["trackType"] != dest_kind:
            continue
        if c["track"] == dest_index:
            skipped.append(c["name"])
            continue
        if abs(float(c.get("speed") or 1.0) - 1.0) > 1e-6:
            blocked.append((c, "has a speed change that would be lost"))
            continue
        hit = overlapping(dest, c["start"], c["end"])
        mine = [m for m in taken if m["start"] < c["end"] - 1e-3 and m["end"] > c["start"] + 1e-3]
        if hit:
            blocked.append((c, f"{label(dest, dest_kind)} is busy at {fmt_time(hit[0]['start'])}-{fmt_time(hit[0]['end'])} ('{hit[0]['name']}')"))
        elif mine:
            blocked.append((c, f"overlaps '{mine[0]['name']}', which is also moving there"))
        else:
            taken.append(c)
            moves.append({"kind": dest_kind, "from": c["track"], "to": dest_index, "start": c["start"], "end": c["end"], "name": c["name"]})
    return {"moves": moves, "skipped": skipped, "blocked": blocked}


def empty_tracks(tl: dict, kind: str | None = None) -> dict[str, list[int]]:
    """Empty tracks per kind, never all of a kind (a sequence keeps at least one) and keeping the lowest one."""
    out: dict[str, list[int]] = {}
    for k in ("video", "audio"):
        if kind and kind != k:
            continue
        tracks = tl["tracks"][k]
        empties = [t["index"] for t in tracks if not t["clips"] and not t.get("locked")]
        if len(empties) >= len(tracks):
            empties = [i for i in empties if i != 0]
        out[k] = empties
    return out


def _case_from_speech(ctx_text: str, spoken: str) -> str:
    """The user's own capitalisation of a name the matcher lower-cased."""
    m = re.search(re.escape(spoken), ctx_text or "", re.I)
    return m.group(0) if m else spoken


# ================================================================ applying

def _unconfirmed(res: dict) -> list[str]:
    return [f"{short_label(r['kind'], r['index'])}: {', '.join(r['errors'])}" for r in res["results"] if not r.get("verified")]


def _apply_ops(ctx, ops: list[dict], undo_steps: int | None = None) -> dict:
    """One bridge call for a list of track changes; raises unless every change was read back correctly."""
    if not ops:
        return {"results": []}
    if undo_steps is None:
        undo_steps = sum(1 for o in ops if any(k in o for k in ("locked", "muted", "name")))
    res = ctx.change("nimbusTracksSet", {"opsJson": json.dumps(ops)}, undo_steps=undo_steps)
    bad = _unconfirmed(res)
    if bad:
        raise SkillError("Premiere did not confirm: " + "; ".join(bad))
    return res


def _names(tl: dict, pairs) -> str:
    return join_words([label(_find(tl, k, i), k) for k, i in pairs])


def _flag_change(ctx, flag: str, value: bool, refs, done: str, undone: str, default_kind: str | None = None) -> str:
    tl = ctx.timeline()
    pairs = expand_spec(tl, refs, default_kind)
    ops, already = plan_flag(tl, flag, value, pairs)
    verb = done if value else undone
    with ctx.group(f"{verb} tracks"):
        _apply_ops(ctx, ops)
    changed = [(o["kind"], o["index"]) for o in ops]
    if not changed:
        return f"{_names(tl, already)} {'was' if len(already) == 1 else 'were'} already {verb.lower()}"
    msg = f"{verb} {_names(tl, changed)}"
    if already:
        msg += f" ({_names(tl, already)} already {verb.lower()})"
    return msg


# ================================================================ lock / unlock

@command("tracks_cmd_lock", P(r"lock (?P<spec>ALL|LIST)"), examples=["lock v1", "lock all video tracks", "lock v1 and a1"])
def cmd_lock(ctx, spec):
    return tracks_lock(ctx, spec, True)


@command("tracks_cmd_unlock", P(r"unlock (?P<spec>ALL|LIST)"), examples=["unlock v1", "unlock all tracks", "unlock audio track 2"])
def cmd_unlock(ctx, spec):
    return tracks_lock(ctx, spec, False)


@command("tracks_cmd_lock_except", P(r"lock (?:all|everything)(?: else| other)?(?: tracks)? (?:except|but|apart from) (?P<keep>LIST)"),
         examples=["lock everything except v2", "lock all tracks but v1 and a1"])
def cmd_lock_except(ctx, keep):
    return tracks_lock(ctx, "all", True, except_tracks=keep)


@tool("tracks_lock", "Lock or unlock timeline tracks so edits cannot touch them. Verified by reading the lock back.",
      {"tracks": "list or text: 'V1', 'A2', 'v1 and a1', a track name, 'all', 'all video', 'all audio'",
       "locked": "true to lock (default), false to unlock",
       "except_tracks": "optional: tracks to leave out when tracks is 'all'"},
      keywords=["lock", "unlock", "protect", "freeze"])
def tracks_lock(ctx, tracks="all", locked=True, except_tracks=None):
    tl = ctx.timeline()
    pairs = expand_spec(tl, tracks)
    if except_tracks:
        skip = set(expand_spec(tl, except_tracks))
        pairs = [p for p in pairs if p not in skip]
    if not pairs:
        raise SkillError("no tracks left to change")
    return _flag_change(ctx, "locked", bool(locked), [{"kind": k, "index": i} for k, i in pairs], "Locked", "Unlocked")


# ================================================================ mute / hide / solo

@command("tracks_cmd_mute", P(r"mute (?P<spec>ALL|LIST2)|hide (?P<spec2>ALL|LIST)"),
         examples=["mute a1 and a2", "mute all audio tracks", "hide v2"])
def cmd_mute(ctx, spec=None, spec2=None):
    return tracks_mute(ctx, spec or spec2, True)


@command("tracks_cmd_unmute", P(r"unmute (?P<spec>ALL|LIST2)|(?:show|unhide) (?P<spec2>ALL|LIST)"),
         examples=["unmute a1 and a2", "unmute all audio", "show v2"])
def cmd_unmute(ctx, spec=None, spec2=None):
    return tracks_mute(ctx, spec or spec2, False)


@tool("tracks_mute", "Mute audio tracks or hide video tracks (the M / eye toggle in the track header). Verified.",
      {"tracks": "list or text: 'A2', 'V2', 'a1 and a2', a track name, 'all audio', 'all video'. 'all' alone means audio",
       "muted": "true to mute/hide (default), false to unmute/show"},
      keywords=["mute", "unmute", "hide", "show", "silence", "visibility", "eye"])
def tracks_mute(ctx, tracks="all audio", muted=True):
    tl = ctx.timeline()
    pairs = expand_spec(tl, tracks, all_kind="audio")
    kinds = {k for k, _ in pairs}
    done, undone = ("Muted", "Unmuted") if kinds == {"audio"} else (("Hid", "Showed") if kinds == {"video"} else ("Muted/hid", "Unmuted/showed"))
    return _flag_change(ctx, "muted", bool(muted), [{"kind": k, "index": i} for k, i in pairs], done, undone)


@command("tracks_cmd_solo", P(r"solo (?P<spec>LIST2)"), examples=["solo a1 and a2", "solo audio 1 and audio 2"])
def cmd_solo(ctx, spec):
    return tracks_solo(ctx, spec, True)


@command("tracks_cmd_unsolo", P(r"(?:unsolo|un-solo|stop soloing) (?P<spec>LIST2|all audio(?: tracks)?)"), examples=["unsolo a1 and a2", "unsolo all audio tracks"])
def cmd_unsolo(ctx, spec):
    return tracks_solo(ctx, spec, False)


@tool("tracks_solo", "Solo or unsolo audio tracks: only soloed tracks are heard. Needs Premiere's QE interface; says so if unavailable.",
      {"tracks": "list or text: 'A1', 'a1 and a2', a track name, 'all audio'", "solo": "true (default) or false"},
      keywords=["solo", "isolate", "unsolo", "listen"])
def tracks_solo(ctx, tracks="all audio", solo=True):
    tl = ctx.timeline()
    pairs = expand_spec(tl, tracks, default_kind="audio", all_kind="audio")
    if any(k != "audio" for k, _ in pairs):
        raise SkillError("only audio tracks can be soloed")
    # solo state is not in the timeline snapshot, so always send it (setting the same value is harmless)
    ops = [{"kind": k, "index": i, "solo": bool(solo)} for k, i in pairs]
    with ctx.group("Solo tracks"):
        _apply_ops(ctx, ops, undo_steps=0)
    return f"{'Soloed' if solo else 'Unsoloed'} {_names(tl, pairs)}"


# ================================================================ targeting

@command("tracks_cmd_target", P(r"(?:set )?target (?P<only>only )?(?P<tracks>LIST)"), examples=["target v2 and a1", "target only a2", "target v1"])
def cmd_target(ctx, tracks, only=None):
    return tracks_target(ctx, tracks, "only")


@command("tracks_cmd_target_add", P(r"(?:also|additionally) target (?P<tracks>LIST)|add (?P<tracks2>LIST) to (?:the )?targets?"),
         examples=["also target a2", "add v3 to the targets"])
def cmd_target_add(ctx, tracks=None, tracks2=None):
    return tracks_target(ctx, tracks or tracks2, "add")


@command("tracks_cmd_untarget", P(r"(?:untarget|un-target|detarget|stop targeting) (?P<tracks>LIST)"),
         examples=["untarget v1", "untarget a1 and a2"])
def cmd_untarget(ctx, tracks):
    return tracks_target(ctx, tracks, "remove")


@command("tracks_cmd_target_clear", r"(?:untarget|clear|remove) (?:all |every )?(?:the )?(?:track )?targets?|untarget (?:all|everything)",
         examples=["untarget everything", "clear all targets", "clear track targets"])
def cmd_target_clear(ctx):
    return tracks_target(ctx, "", "clear")


@tool("tracks_target", "Set which tracks receive new clips and edits (the V1/A1 target buttons). Verified by reading back.",
      {"tracks": "list or text: 'V2', 'v2 and a1', a track name (ignored for mode clear)",
       "mode": "only (default: exactly these, per video/audio kind) | add | remove | clear (untarget everything)"},
      keywords=["target", "untarget", "targeting", "destination", "patch", "source track"])
def tracks_target(ctx, tracks="", mode="only"):
    tl = ctx.timeline()
    mode = (mode or "only").lower()
    wanted = [] if mode == "clear" else expand_spec(tl, tracks)
    ops, unchanged = plan_targets(tl, wanted, mode)
    with ctx.group("Track targets"):
        _apply_ops(ctx, ops, undo_steps=0)
    if mode == "clear":
        return "Cleared all track targets" if ops else "No tracks were targeted"
    if mode == "remove":
        return f"Untargeted {_names(tl, wanted)}"
    if not ops:
        return f"{_names(tl, wanted)} {'was' if len(wanted) == 1 else 'were'} already targeted" + (" and nothing else" if mode == "only" else "")
    on = [(o["kind"], o["index"]) for o in ops if o["targeted"]]
    off = [(o["kind"], o["index"]) for o in ops if not o["targeted"]]
    msg = f"Targeted {_names(tl, wanted)}"
    if off:
        msg += f" (untargeted {_names(tl, off)})"
    return msg


# ================================================================ rename

@command("tracks_cmd_rename", P(r"(?:rename|name|call) (?P<ref>TRACK)(?: to| as)? (?P<name>.+)"),
         examples=["rename v2 to b-roll", "rename a1 to dialogue", "call audio track 3 music"])
def cmd_rename(ctx, ref, name):
    return tracks_rename(ctx, ref, _case_from_speech(getattr(ctx, "text", ""), name))


@tool("tracks_rename", "Rename a timeline track (e.g. V2 -> 'B-Roll'). Verified by reading the name back.",
      {"track": "'V2', 'A1' or the current track name", "name": "the new name"},
      keywords=["rename", "name", "label", "track name"])
def tracks_rename(ctx, track, name):
    name = str(name or "").strip()
    if not name:
        raise SkillError("what should the track be called?")
    tl = ctx.timeline()
    kind, idx = resolve(tl, track)
    old = label(_find(tl, kind, idx), kind)
    with ctx.group("Rename track"):
        _apply_ops(ctx, [{"kind": kind, "index": idx, "name": name}])
    return f"Renamed {old} to '{name}'"


# ================================================================ add / delete

@command("tracks_cmd_add", r"(?:add|new|create|insert) (?:(?P<n>{num}) |another )?(?P<kind>video|audio) tracks?(?: (?:called|named) (?P<name>.+))?",
         examples=["add a video track", "add 2 audio tracks", "new audio track called music"])
def cmd_add(ctx, kind, n=None, name=None):
    count = int(num(n, 1) or 1)
    return tracks_add(ctx, kind, count, name=_case_from_speech(getattr(ctx, "text", ""), name) if name else None)


@tool("tracks_add", "Add video or audio tracks to the active sequence (above the existing ones by default). Verified by counting.",
      {"kind": "video | audio", "count": "how many (1-20, default 1)", "position": "above (the only option Premiere supports)",
       "name": "optional name for the new track(s)", "channel_type": "audio only: mono | stereo (default) | 5.1 | adaptive"},
      keywords=["add track", "new track", "create track", "more tracks", "layer"])
def tracks_add(ctx, kind="video", count=1, position="above", name=None, channel_type="stereo"):
    kind = (kind or "video").lower()
    if kind not in ("video", "audio"):
        raise SkillError("add a video track or an audio track?")
    count = int(count or 1)
    if not 1 <= count <= 20:
        raise SkillError("I can add 1 to 20 tracks at a time")
    with ctx.group("Add tracks"):
        r = ctx.change("nimbusTracksAdd", {"kind": kind, "count": count, "position": position or "above",
                                           "name": name or "", "channelType": channel_type or "stereo"}, undo_steps=1)
    if not r.get("verified"):
        raise SkillError(f"Premiere added {r.get('added', 0)} of {count} {kind} tracks")
    first = r["firstIndex"]
    where = join_words([short_label(kind, first + k) for k in range(r["added"])])
    msg = f"Added {count} {kind} track{'s' if count != 1 else ''} ({where})"
    if name and len(r.get("named", [])) != r["added"]:
        msg += ", but could not name them"
    elif name:
        msg += " named " + join_words([f"'{x}'" for x in r["named"]])
    return msg


def _delete(ctx, kind: str, indexes: list[int], tl: dict, force: bool) -> str:
    names = [label(_find(tl, kind, i), kind) for i in sorted(indexes)]
    with ctx.group("Delete tracks"):
        r = ctx.change("nimbusTracksDelete", {"kind": kind, "indexesJson": json.dumps(indexes), "force": bool(force)},
                       undo_steps=len(indexes))
    if not r.get("verified"):
        raise SkillError(f"Premiere removed {r.get('removed', 0)} of {len(indexes)} tracks")
    return f"Deleted {join_words(names)}"


@command("tracks_cmd_delete", P(r"(?:delete|remove) (?:the )?(?P<ref>TRACK)"), examples=["delete v3", "remove audio track 4"])
def cmd_delete(ctx, ref):
    return tracks_delete(ctx, ref)


@tool("tracks_delete", "Delete tracks. Asks first when a track still has clips (they are deleted with it).",
      {"tracks": "list or text: 'V3', 'a2 and a3', a track name"},
      keywords=["delete track", "remove track", "get rid of track"])
def tracks_delete(ctx, tracks):
    tl = ctx.timeline()
    pairs = expand_spec(tl, tracks)
    out = []
    for kind in ("video", "audio"):
        idxs = [i for k, i in pairs if k == kind]
        if not idxs:
            continue
        if len(idxs) >= len(tl["tracks"][kind]):
            raise SkillError(f"a sequence needs at least one {kind} track")
        locked = [label(_find(tl, kind, i), kind) for i in idxs if _find(tl, kind, i).get("locked")]
        if locked:
            raise SkillError(f"{join_words(locked)} {'is' if len(locked) == 1 else 'are'} locked; unlock first")
        full = [(i, len(_find(tl, kind, i)["clips"])) for i in idxs if _find(tl, kind, i)["clips"]]
        if full and not ctx.approved:
            raise NeedsApproval(f"Delete {join_words([label(_find(tl, kind, i), kind) for i, _ in full])} and the clips on "
                                f"{'it' if len(full) == 1 else 'them'}?",
                                [f"{label(_find(tl, kind, i), kind)}: {n} clip{'s' if n != 1 else ''}" for i, n in full])
    for kind in ("video", "audio"):
        idxs = [i for k, i in pairs if k == kind]
        if idxs:
            out.append(_delete(ctx, kind, idxs, tl, force=True))
    return "; ".join(out)


@command("tracks_cmd_delete_empty", r"(?:delete|remove|clean up|get rid of) (?:all |the )?(?:(?P<kind>video|audio) )?empty (?:(?:video|audio) )?tracks",
         examples=["delete empty tracks", "remove empty audio tracks", "get rid of the empty video tracks"])
def cmd_delete_empty(ctx, kind=None):
    return tracks_delete_empty(ctx, kind or "both")


@tool("tracks_delete_empty", "Delete tracks that have no clips and are not locked (keeps at least one of each kind).",
      {"kind": "video | audio | both (default)"}, keywords=["empty tracks", "clean up tracks", "unused tracks", "tidy"])
def tracks_delete_empty(ctx, kind="both"):
    tl = ctx.timeline()
    found = empty_tracks(tl, None if kind in (None, "both", "") else kind)
    if not any(found.values()):
        return "No empty tracks to delete"
    out = []
    for k in ("video", "audio"):
        if found.get(k):
            out.append(_delete(ctx, k, found[k], tl, force=False))
    return "; ".join(out)


# ================================================================ move clips between tracks

_SELECTION = r"(?:this|it|this clip|that clip|the clip|the selected clips?|selected clips?|the selection|selection|these)"


@command("tracks_cmd_move", r"(?:put|move|send|drop|place|shift) (?:" + _SELECTION + P(r" )?(?:on|to|onto|up to|down to|over to) (?:the )?(?P<dest>TRACK)"),
         examples=["put this clip on track 2", "move this to v3", "send the selected clips to audio track 2"])
def cmd_move(ctx, dest):
    return tracks_move_clips(ctx, dest)


@command("tracks_cmd_move_step", r"(?:put|move|send|shift|bump|nudge) (?:" + _SELECTION + r" )?(?P<dir>up|down)(?: (?:a|one|1) tracks?)?",
         examples=["move this up a track", "send this down one track", "move the selected clips up"])
def cmd_move_step(ctx, dir):
    return tracks_move_clips(ctx, direction=dir)


def _moving_clips(ctx, kind: str | None) -> list[dict]:
    """The selected clips (video and audio), else the topmost video clip under the playhead."""
    sel = ctx.selected("video") + ctx.selected("audio")
    if kind:
        sel = [c for c in sel if c["trackType"] == kind]
    if sel:
        return sel
    c = ctx.clip_at(ctx.playhead(), kind or "video")
    if not c:
        raise SkillError("select a clip or put the playhead over one")
    return [c]


@tool("tracks_move_clips", "Move the selected clips (or the clip under the playhead) to another track at the same time, "
      "checking the destination is free and unlocked. Effects and speed changes do not travel (asks first).",
      {"to_track": "destination, e.g. 'V2', 'A3', 'track 2' (video unless the clips are audio)",
       "direction": "instead of to_track: up | down one track",
       "unlock": "true to unlock a locked source/destination for the move and lock it again (default false)",
       "create": "true to add the destination track first when it does not exist (default false)"},
      keywords=["move clip", "put on track", "send to track", "change track", "layer", "raise", "lower"])
def tracks_move_clips(ctx, to_track=None, direction=None, unlock=False, create=False):
    tl = ctx.timeline()
    if direction:
        if direction not in ("up", "down"):
            raise SkillError("up or down?")
        clips = _moving_clips(ctx, None)
        kinds = {c["trackType"] for c in clips}
        if len(kinds) != 1:
            raise SkillError("those clips are on both video and audio; say which track to move to")
        dest_kind = kinds.pop()
        tracks_used = {c["track"] for c in clips}
        if len(tracks_used) != 1:
            raise SkillError("the clips are on different tracks; say which track to move them to")
        dest_idx = tracks_used.pop() + (1 if direction == "up" else -1)
        if dest_idx < 0:
            raise SkillError(f"they are already on the lowest {dest_kind} track")
    else:
        if not to_track:
            raise SkillError("which track? say something like V2")
        kind0, idx0, name0 = parse_ref(to_track)
        if name0:                       # a track name: it knows its own kind
            dest_kind, dest_idx = resolve(tl, to_track)
            clips = _moving_clips(ctx, dest_kind)
        else:
            clips = _moving_clips(ctx, kind0)
            # a bare 'track 2' means the kind the clips are on (video when mixed)
            kinds = {c["trackType"] for c in clips}
            dest_kind = kind0 or (kinds.pop() if len(kinds) == 1 else "video")
            dest_idx = idx0
    clips = [c for c in clips if c["trackType"] == dest_kind]
    if not clips:
        raise SkillError(f"no selected {dest_kind} clips to move")

    # Create the destination first when it does not exist yet.
    n_have = len(tl["tracks"][dest_kind])
    if dest_idx >= n_have:
        if not create:
            raise SkillError(f"there is no {short_label(dest_kind, dest_idx)}; the sequence has {n_have} {dest_kind} track{'s' if n_have != 1 else ''}. "
                             "Add one first, or ask me to create it")
        if dest_idx - n_have >= 20:
            raise SkillError("that track number is too far above the existing ones")
        tracks_add(ctx, dest_kind, dest_idx - n_have + 1)
        tl = ctx.timeline(fresh=True)

    plan = plan_move(tl, clips, dest_kind, dest_idx)
    dest_label = label(_find(tl, dest_kind, dest_idx), dest_kind)
    if not plan["moves"]:
        if plan["blocked"]:
            c, why = plan["blocked"][0]
            raise SkillError(f"can't move '{c['name']}' to {dest_label}: {why}")
        return f"Already on {dest_label}"

    # Locked tracks: refuse, or unlock for the duration of the move when asked to.
    involved = {dest_idx} | {m["from"] for m in plan["moves"]}
    locked = [i for i in sorted(involved) if _find(tl, dest_kind, i).get("locked")]
    if locked and not unlock:
        names = join_words([label(_find(tl, dest_kind, i), dest_kind) for i in locked])
        raise SkillError(f"{names} {'is' if len(locked) == 1 else 'are'} locked; unlock {'it' if len(locked) == 1 else 'them'} first")

    moves_json = json.dumps(plan["moves"])
    with ctx.group(f"Move clips to {dest_label}"):
        if locked:
            _apply_ops(ctx, [{"kind": dest_kind, "index": i, "locked": False} for i in locked])
        try:
            r = ctx.change("nimbusTracksMove", {"movesJson": moves_json, "allowLoss": bool(ctx.approved)},
                           undo_steps=2 * len(plan["moves"]), timeout=60)
        except SkillError as e:
            if "EFFECTS:" in str(e):
                raise NeedsApproval(f"Moving to {dest_label} drops effects Premiere cannot carry across tracks. Move anyway?",
                                    [str(e).split("EFFECTS:", 1)[1].strip()]) from e
            m = re.search(r"(OCCUPIED|LOCKED): (.+)", str(e))
            raise SkillError(m.group(2) if m else str(e)) from e
        finally:
            if locked:
                try:
                    ctx.change("nimbusTracksSet", {"opsJson": json.dumps([{"kind": dest_kind, "index": i, "locked": True} for i in locked])},
                               undo_steps=len(locked))
                except SkillError:
                    pass
    done = [x for x in r["results"] if x["ok"]]
    failed = [x for x in r["results"] if not x["ok"]]
    if not done:
        raise SkillError("; ".join(f"'{x['name']}': {x['error']}" for x in failed) or "nothing moved")
    what = f"'{done[0]['name']}'" if len(done) == 1 else f"{len(done)} clips"
    msg = f"Moved {what} to {dest_label}"
    if locked:
        msg += " (unlocked for the move, then locked again)"
    notes = []
    if failed:
        notes.append("not moved: " + "; ".join(f"'{x['name']}' ({x['error']})" for x in failed))
    if plan["blocked"]:
        notes.append("left alone: " + "; ".join(f"'{c['name']}' ({why})" for c, why in plan["blocked"]))
    if r.get("sideEffects"):
        notes.append(f"Premiere also changed {r['sideEffects']} clip(s) on other tracks (likely linked audio); check the timeline or undo")
    return msg + ("; " + "; ".join(notes) if notes else "")


# ================================================================ state and sync lock

def describe_state(tl: dict) -> str:
    """A spoken-style summary: which tracks are locked, muted, targeted."""
    parts = []
    for flag, word in (("locked", "locked"), ("muted", "muted/hidden"), ("targeted", "targeted")):
        on = [label(t, k) for k in ("video", "audio") for t in tl["tracks"][k] if t.get(flag)]
        parts.append(f"{word}: {join_words(on) if on else 'none'}")
    return "; ".join(parts)


@command("tracks_cmd_status", r"(?:which|what) tracks are (?P<what>locked|muted|targeted|hidden)|(?:track|tracks) (?:status|state|info)|list (?:the )?tracks|show (?:me )?(?:the )?tracks",
         examples=["which tracks are locked", "what tracks are targeted", "track status"])
def cmd_status(ctx, what=None):
    tl = ctx.timeline()
    if what:
        flag = {"hidden": "muted"}.get(what, what)
        on = [label(t, k) for k in ("video", "audio") for t in tl["tracks"][k] if t.get(flag)]
        return f"{what.capitalize()}: {join_words(on)}" if on else f"No tracks are {what}"
    return describe_state(tl)


@tool("tracks_info", "Read the track layout: every track's name, lock, mute/hide and target state and clip count. Read-only.",
      {}, keywords=["tracks", "layout", "which tracks", "state", "status", "locked tracks", "targeted"])
def tracks_info(ctx):
    tl = ctx.timeline(fresh=True)
    return {"summary": describe_state(tl),
            "video": [{"track": label(t, "video"), "locked": t.get("locked"), "hidden": t.get("muted"), "targeted": t.get("targeted"),
                       "clips": len(t["clips"])} for t in tl["tracks"]["video"]],
            "audio": [{"track": label(t, "audio"), "locked": t.get("locked"), "muted": t.get("muted"), "targeted": t.get("targeted"),
                       "clips": len(t["clips"])} for t in tl["tracks"]["audio"]]}


@command("tracks_cmd_sync_status", r"(?:what(?:'s| is) )?(?:the )?sync lock(?: status| state)?|(?:which|what) tracks (?:are|have) sync[- ]locked|is sync lock on",
         examples=["sync lock status", "which tracks are sync locked", "is sync lock on"])
def cmd_sync_status(ctx):
    return tracks_sync_lock(ctx, "status")


@command("tracks_cmd_sync_set", P(r"turn sync lock (?P<state>on|off)(?: (?:for|on) (?P<spec>ALL|LIST))?|sync lock (?P<spec2>ALL|LIST) (?P<state2>on|off)"),
         examples=["turn sync lock on", "turn sync lock off for v1 and a1", "sync lock all tracks off"])
def cmd_sync_set(ctx, state=None, spec=None, spec2=None, state2=None):
    return tracks_sync_lock(ctx, state or state2, spec or spec2 or "all")


def sync_summary(rows: list[dict]) -> str:
    on = [short_label(r["kind"], r["index"]) for r in rows if r["syncLocked"] is True]
    off = [short_label(r["kind"], r["index"]) for r in rows if r["syncLocked"] is False]
    if not on and not off:
        return "Premiere does not report sync lock to scripts on this version"
    return f"Sync lock on: {join_words(on) if on else 'none'}; off: {join_words(off) if off else 'none'}"


@tool("tracks_sync_lock", "Read or set sync lock (tracks that ripple together). Locked tracks are never rippled; sync-locked ones shift "
      "with a ripple edit. Premiere does not always expose this to scripts: it says so instead of guessing.",
      {"action": "status (default) | on | off", "tracks": "for on/off: tracks or 'all' (default all)"},
      keywords=["sync lock", "ripple", "sync", "ripple edit", "shift tracks"])
def tracks_sync_lock(ctx, action="status", tracks="all"):
    action = (action or "status").lower()
    if action == "status":
        r = ctx.pp("nimbusTracksSync", {})
        return sync_summary(r["tracks"])
    if action not in ("on", "off"):
        raise SkillError("sync lock on, off or status?")
    tl = ctx.timeline()
    pairs = expand_spec(tl, tracks)
    want = action == "on"
    with ctx.group("Sync lock"):
        r = ctx.change("nimbusTracksSync", {"setJson": json.dumps([{"kind": k, "index": i, "syncLocked": want} for k, i in pairs])}, undo_steps=0)
    if not r.get("available"):
        raise SkillError("Premiere does not let scripts read or set sync lock on this version; toggle it in the track headers")
    if r.get("errors"):
        raise SkillError("Premiere did not confirm: " + "; ".join(r["errors"]))
    return f"Sync lock {action} for {_names(tl, pairs)}"


@tool("tracks_ripple_report", "Before a ripple edit: which tracks will move (not locked), which are protected (locked), "
      "and which have clips after a time. Read-only.",
      {"after": "seconds on the timeline (default: playhead)"}, keywords=["ripple", "will shift", "affected tracks", "protected tracks"])
def tracks_ripple_report(ctx, after=None):
    tl = ctx.timeline()
    at = float(after) if after is not None else float(tl.get("playhead") or 0)
    moves, safe, empty = [], [], []
    for k in ("video", "audio"):
        for t in tl["tracks"][k]:
            later = [c for c in t["clips"] if c["end"] > at + 1e-3]
            if t.get("locked"):
                safe.append(label(t, k))
            elif later:
                moves.append(f"{label(t, k)} ({len(later)} clip{'s' if len(later) != 1 else ''})")
            else:
                empty.append(label(t, k))
    return (f"After {fmt_time(at)}, a ripple would shift: {join_words(moves) if moves else 'nothing'}. "
            f"Protected by lock: {join_words(safe) if safe else 'none'}. "
            f"Sync lock decides the rest; read it with tracks_sync_lock.")
