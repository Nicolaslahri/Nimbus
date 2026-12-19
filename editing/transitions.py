"""Transitions skill: cross dissolve, dip to black/white, film dissolve, constant power/gain, exponential fade.

Put them at the cut under the playhead, between selected clips, on every cut of a track or the whole sequence; remove
them; list what is installed or used; check handles (media past the edit points) and say when a transition cannot fit.

The planning (which cuts, how long a transition can be, what to skip and why) is plain Python below and is unit
tested without Premiere. Premiere work is three ExtendScript functions in host/nimbus/transitions.jsx.
Round trips: one to read (timeline + media handles together), one to change.
"""
from __future__ import annotations

import json
import math
import re

from .core import NUM, TRACK, Context, NeedsApproval, SkillError, command, num, tool
from .core import track as parse_track

DEFAULT_SECONDS = 1.0       # Premiere's own default transition length
MIN_FRAMES = 2              # shorter than this is not a transition
MAX_SECONDS = 30.0
NEAR_PLAYHEAD = 2.0         # "the cut under the playhead": nearest cut within this many seconds
APPROVE_ABOVE = 10          # adding to more cuts than this asks first
APPROVE_REMOVE_ABOVE = 3
UNLIMITED = 1e6

# ================================================================ names

VIDEO_NAMES = {
    "cross dissolve": "Cross Dissolve", "dissolve": "Cross Dissolve", "crossdissolve": "Cross Dissolve",
    "film dissolve": "Film Dissolve", "additive dissolve": "Additive Dissolve",
    "non-additive dissolve": "Non-Additive Dissolve", "non additive dissolve": "Non-Additive Dissolve",
    "dip to black": "Dip to Black", "dip to white": "Dip to White",
    "fade through black": "Dip to Black", "fade through white": "Dip to White",
    "dip through black": "Dip to Black", "dip through white": "Dip to White",
}
AUDIO_NAMES = {
    "constant power": "Constant Power", "constant gain": "Constant Gain", "exponential fade": "Exponential Fade",
    "audio crossfade": "Constant Power", "audio cross fade": "Constant Power", "crossfade": "Constant Power",
    "cross fade": "Constant Power", "audio dissolve": "Constant Power",
}
ALL_NAMES = {**VIDEO_NAMES, **AUDIO_NAMES}


def _key(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "").strip().lower().replace("_", " "))
    return re.sub(r"s? transitions?$", "", t) if t.endswith(("transition", "transitions")) else t


def resolve_name(text: str | None, default: str = "Cross Dissolve") -> tuple[str, str]:
    """'dip to black' -> ('video', 'Dip to Black'); 'constant power' -> ('audio', 'Constant Power')."""
    if not text:
        return "video", default
    k = _key(text)
    k = k[:-1] if k.endswith("s") and k[:-1] in ALL_NAMES else k       # "cross dissolves"
    if k in VIDEO_NAMES:
        return "video", VIDEO_NAMES[k]
    if k in AUDIO_NAMES:
        return "audio", AUDIO_NAMES[k]
    for table, kind in ((VIDEO_NAMES, "video"), (AUDIO_NAMES, "audio")):
        for canon in set(table.values()):
            if canon.lower() == k:
                return kind, canon
    raise SkillError(f"unknown transition {text!r}; try: " + ", ".join(sorted(set(VIDEO_NAMES.values()) | set(AUDIO_NAMES.values()))))


# ================================================================ formatting

def fmt_t(sec: float) -> str:
    """12.5 -> 0:12.5 ; 75 -> 1:15"""
    sec = max(0.0, float(sec))
    m, s = divmod(sec, 60)
    s = round(s, 1)
    if s >= 60:
        m, s = m + 1, 0.0
    return f"{int(m)}:{s:04.1f}".replace(".0", "") if s == int(s) else f"{int(m)}:{s:04.1f}"


def fmt_d(seconds: float) -> str:
    s = round(seconds, 2)
    return (f"{s:g} s")


def fmt_frames(frames: int, fps: float) -> str:
    sec = frames / fps
    return fmt_d(sec) if frames >= fps / 2 or frames % max(1, round(fps)) == 0 else f"{frames} frames ({fmt_d(sec)})"


def track_label(kind: str, index: int) -> str:
    return f"{'V' if kind == 'video' else 'A'}{index + 1}"


# ================================================================ cuts (pure)

def find_junctions(tl_track: dict, ins_track: dict | None, kind: str, fps: float) -> list[dict]:
    """Every pair of neighbouring clips on one track that touch (gap under 1.5 frames) = a cut.
    ins_track: nimbusTransitionsInspect's row for the same track (media handles and existing transitions)."""
    tol = 1.5 / fps
    ins_clips = (ins_track or {}).get("clips") or []
    trans = (ins_track or {}).get("transitions") or []
    clips = tl_track.get("clips") or []
    out = []
    for i in range(len(clips) - 1):
        a, b = clips[i], clips[i + 1]
        gap = b["start"] - a["end"]
        if abs(gap) > tol:
            continue
        ia = ins_clips[i] if i < len(ins_clips) else {}
        ib = ins_clips[i + 1] if i + 1 < len(ins_clips) else {}
        t = a["end"]
        tr = next((x for x in trans if x["start"] - tol <= t <= x["end"] + tol), None)
        out.append({
            "kind": kind, "track": tl_track["index"], "left": i, "right": i + 1, "time": t, "gap": gap,
            "lname": a.get("name", ""), "rname": b.get("name", ""), "lstart": a["start"],
            "llen": a["end"] - a["start"], "rlen": b["end"] - b["start"],
            "tail": ia.get("tail"), "head": ib.get("head"),
            "lsel": bool(a.get("selected")), "rsel": bool(b.get("selected")),
            "targeted": bool(tl_track.get("targeted")), "locked": bool(tl_track.get("locked") or (ins_track or {}).get("locked")),
            "transition": tr})
    return out


def find_edges(tl_track: dict, kind: str, fps: float) -> list[dict]:
    """Clip edges with nothing touching them (head of the track, a gap, the tail): where a one-sided fade goes."""
    tol = 1.5 / fps
    clips = tl_track.get("clips") or []
    out = []
    for i, c in enumerate(clips):
        prev_touch = i > 0 and abs(c["start"] - clips[i - 1]["end"]) <= tol
        next_touch = i + 1 < len(clips) and abs(clips[i + 1]["start"] - c["end"]) <= tol
        base = {"kind": kind, "track": tl_track["index"], "clip": i, "name": c.get("name", ""), "len": c["end"] - c["start"],
                "start": c["start"], "selected": bool(c.get("selected")), "locked": bool(tl_track.get("locked"))}
        if not prev_touch:
            out.append(dict(base, side="start", time=c["start"]))
        if not next_touch:
            out.append(dict(base, side="end", time=c["end"]))
    return out


def _half_len(length: float, neighbour: dict | None, planned: bool) -> float:
    """How much of a clip's own length a centred transition may use on one side, given what sits on its other end."""
    if neighbour is None:
        return length
    if planned:
        return length / 2
    tr = neighbour.get("transition")
    return max(0.0, length - (tr["end"] - tr["start"]) / 2) if tr else length


def cap_frames(j: dict, fps: float, jmap: dict, planned: set) -> tuple[int, str, float]:
    """The longest centred transition (frames) this cut can take, which limit decides it, and that limit in seconds.
    A centred transition of length d uses d/2 of media past the end of the outgoing clip and d/2 before the incoming
    clip's start, and d/2 of each clip's own length (all of it when neighbouring cuts also get one: shared)."""
    key = (j["kind"], j["track"])
    prev = jmap.get(key + (j["left"] - 1,))
    nxt = jmap.get(key + (j["right"],))
    lavail = _half_len(j["llen"], prev, prev is not None and key + (prev["left"],) in planned)
    ravail = _half_len(j["rlen"], nxt, nxt is not None and key + (nxt["left"],) in planned)
    limits = [("tail", UNLIMITED if j["tail"] is None else j["tail"]), ("head", UNLIMITED if j["head"] is None else j["head"]),
              ("llen", lavail), ("rlen", ravail)]
    which, half = min(limits, key=lambda x: x[1])
    return max(0, int(math.floor(2 * half * fps + 1e-6))), which, half


def why_short(j: dict, which: str, half: float, need_frames: int, fps: float) -> str:
    need = need_frames / fps / 2
    if which == "tail":
        return f"'{j['lname']}' has only {half:.2f} s of media after its out point (a {fmt_d(need * 2)} transition needs {need:.2f} s)"
    if which == "head":
        return f"'{j['rname']}' has only {half:.2f} s of media before its in point (a {fmt_d(need * 2)} transition needs {need:.2f} s)"
    name = j["lname"] if which == "llen" else j["rname"]
    return f"'{name}' is too short ({half:.2f} s usable; a {fmt_d(need * 2)} transition needs {need:.2f} s)"


def plan_apply(junctions: list[dict], all_junctions: list[dict], frames: int, fps: float, fit: str = "shrink",
               replace: bool = False, name=None) -> dict:
    """Decide what to add. Returns {'items': [...], 'skipped': [(junction, reason)], 'shrunk': [...], 'unknown': set}.
    fit 'shrink': use the longest transition that fits; 'strict': skip cuts that cannot take the full length.
    name: a transition name, or a function junction -> name (to keep each cut's existing kind when retiming)."""
    jmap = {(j["kind"], j["track"], j["left"]): j for j in all_junctions}
    planned = {(j["kind"], j["track"], j["left"]) for j in junctions}
    items, skipped, shrunk, unknown = [], [], [], set()
    for j in junctions:
        if j["locked"]:
            skipped.append((j, f"track {track_label(j['kind'], j['track'])} is locked"))
            continue
        if j["transition"] and not replace:
            skipped.append((j, f"already has {j['transition']['name'] or 'a transition'}"))
            continue
        cap, which, half = cap_frames(j, fps, jmap, planned)
        if j["tail"] is None:
            unknown.add(j["lname"])
        use = frames
        if cap < frames:
            if fit == "strict" or cap < MIN_FRAMES:
                skipped.append((j, why_short(j, which, half, frames, fps)))
                continue
            use = cap
            shrunk.append((j, cap, why_short(j, which, half, frames, fps)))
        items.append({"kind": j["kind"], "track": j["track"], "time": j["time"], "start": j["lstart"], "side": "end",
                      "name": name(j) if callable(name) else name, "frames": use, "clipName": j["lname"],
                      "replace": bool(replace and j["transition"]), "edge": False, "_j": j})
    return {"items": items, "skipped": skipped, "shrunk": shrunk, "unknown": unknown}


def plan_edges(edges: list[dict], frames: int, fps: float, name: str, fit: str = "shrink") -> dict:
    """One-sided transitions at a clip's start or end (dip from/to black). No handle needed: it lives inside the clip."""
    items, skipped, shrunk = [], [], []
    for e in edges:
        if e["locked"]:
            skipped.append((e, f"track {track_label(e['kind'], e['track'])} is locked"))
            continue
        cap = int(math.floor(e["len"] * fps + 1e-6))
        use = frames
        if cap < frames:
            if fit == "strict" or cap < MIN_FRAMES:
                skipped.append((e, f"'{e['name']}' is only {e['len']:.2f} s long"))
                continue
            use = cap
            shrunk.append((e, cap, f"'{e['name']}' is only {e['len']:.2f} s long"))
        items.append({"kind": e["kind"], "track": e["track"], "time": e["time"], "start": e["start"], "side": e["side"],
                      "name": name, "frames": use, "clipName": e["name"], "replace": False, "edge": True, "_j": e})
    return {"items": items, "skipped": skipped, "shrunk": shrunk, "unknown": set()}


# ---- choosing the cuts

def pick_cuts(junctions: list[dict], scope: str, playhead: float, track_idx: int | None = None,
              max_distance: float = NEAR_PLAYHEAD) -> list[dict]:
    """junctions: all cuts of ONE kind. scope: playhead | selection | track | sequence."""
    js = [j for j in junctions if track_idx is None or j["track"] == track_idx]
    if scope == "sequence":
        return [j for j in js if not j["locked"]] or js
    if scope == "track":
        if track_idx is None:
            tracks = sorted({j["track"] for j in js if j["targeted"]}) or sorted({j["track"] for j in js})[:1]
            js = [j for j in js if j["track"] in tracks]
        return js
    if scope == "selection":
        both = [j for j in js if j["lsel"] and j["rsel"]]
        return both or [j for j in js if j["lsel"] or j["rsel"]]
    if scope == "playhead":
        if not js:
            return []
        best = min(abs(j["time"] - playhead) for j in js)
        if best > max_distance:
            return []
        here = [j for j in js if abs(j["time"] - playhead) <= best + 1e-3]
        same = [j for j in here if j["lsel"] or j["rsel"]] or [j for j in here if j["targeted"]]
        if track_idx is None and not same:
            same = [max(here, key=lambda j: j["track"]) if here[0]["kind"] == "video" else min(here, key=lambda j: j["track"])]
        return same or here
    raise SkillError(f"scope must be playhead, selection, track or sequence, not {scope!r}")


def nearest_cut_distance(junctions: list[dict], playhead: float) -> tuple[float, float] | None:
    if not junctions:
        return None
    j = min(junctions, key=lambda x: abs(x["time"] - playhead))
    return j["time"], abs(j["time"] - playhead)


def pick_transitions(rows_by_track: dict, scope: str, playhead: float, selected: list[dict], fps: float,
                     track_idx: int | None = None) -> list[dict]:
    """rows_by_track: {(kind, track): {'row': [...], 'targeted': bool}} -> flat list of transitions with kind/track.
    selected: [{kind, track, start, end}] clips that are selected."""
    tol = 1.5 / fps
    allr = []
    for (kind, ti), info in rows_by_track.items():
        if track_idx is not None and ti != track_idx:
            continue
        for r in info["rows"]:
            allr.append(dict(r, kind=kind, track=ti, targeted=info.get("targeted", False)))
    if scope == "sequence":
        return allr
    if scope == "track":
        if track_idx is not None:
            return allr
        t = {(r["kind"], r["track"]) for r in allr if r["targeted"]}
        return [r for r in allr if (r["kind"], r["track"]) in t] if t else allr
    if scope == "selection":
        return [r for r in allr if any(s["kind"] == r["kind"] and s["track"] == r["track"] and r["start"] <= s["end"] + tol
                                       and r["end"] >= s["start"] - tol for s in selected)]
    if scope == "playhead":
        under = [r for r in allr if r["start"] - tol <= playhead <= r["end"] + tol]
        if under:
            return under
        near = [r for r in allr if min(abs(r["start"] - playhead), abs(r["end"] - playhead)) <= NEAR_PLAYHEAD]
        if not near:
            return []
        best = min(min(abs(r["start"] - playhead), abs(r["end"] - playhead)) for r in near)
        return [r for r in near if min(abs(r["start"] - playhead), abs(r["end"] - playhead)) <= best + 1e-3]
    raise SkillError(f"scope must be playhead, selection, track or sequence, not {scope!r}")


# ================================================================ talking to Premiere

def _kinds(kind: str) -> list[str]:
    return ["video", "audio"] if kind == "both" else [kind]


def gather(ctx: Context, kinds: list[str]) -> tuple[dict, dict]:
    """Timeline and media handles in ONE bridge round trip."""
    r = ctx.batch([("nimbusTimeline", {}), ("nimbusTransitionsInspect", {"specJson": json.dumps({"kinds": kinds})})])
    ctx.set_timeline(r[0])
    return r[0], r[1]


def _need_qe(ins: dict) -> None:
    if not ins.get("qe"):
        raise SkillError("this Premiere does not expose its QE scripting interface, so transitions cannot be added or removed by script")


def _track_index(track: str | None, kind: str) -> int | None:
    """'V2' -> 1 when it names a track of this kind (a video track filter does not limit audio)."""
    if not track:
        return None
    p = parse_track(str(track))
    if not p:
        raise SkillError(f"don't know the track {track!r}; say V1, V2, A1 ...")
    return p[1] if p[0] == kind else None


def _tracks_by_kind(tl: dict, ins: dict, kind: str) -> list[tuple[dict, dict | None]]:
    rows = {r["index"]: r for r in ins["tracks"].get(kind, [])}
    return [(t, rows.get(t["index"])) for t in tl["tracks"][kind]]


def all_junctions(tl: dict, ins: dict, kind: str) -> list[dict]:
    fps = float(tl.get("fps") or 30)
    out = []
    for t, row in _tracks_by_kind(tl, ins, kind):
        out += find_junctions(t, row, kind, fps)
    return out


def _frames_for(fps: float, secs=None, frames=None, half=None, default: float = DEFAULT_SECONDS) -> int:
    if frames not in (None, ""):
        f = int(round(float(frames)))
    else:
        s = 0.5 if half else num(secs, None)
        s = default if s is None else s
        f = int(round(s * fps))
    if f < 1:
        raise SkillError("the transition length must be at least one frame")
    if f / fps > MAX_SECONDS:
        raise SkillError(f"{MAX_SECONDS:g} seconds is the longest transition I will add")
    return f


def _clip_tail(clips: list[dict]) -> str:
    return ", ".join(sorted(clips)[:3]) + ("..." if len(clips) > 3 else "")


def _where(j: dict) -> str:
    return f"{fmt_t(j['time'])} on {track_label(j['kind'], j['track'])}"


def _no_cut_message(ctx: Context, tl: dict, js: list[dict], scope: str, kind: str, track: str | None) -> str:
    if scope == "playhead":
        n = nearest_cut_distance(js, tl["playhead"])
        if n:
            return f"no {kind} cut within {NEAR_PLAYHEAD:g} s of the playhead; the nearest is at {fmt_t(n[0])}"
        return f"no cuts on the {kind} tracks" + (f" ({track})" if track else "")
    if scope == "selection":
        return "no cuts next to the selected clips; select two clips that touch, or put the playhead on a cut"
    return f"no cuts found on the {kind} tracks"


def select_targets(ctx: Context, tl: dict, ins: dict, kind: str, scope: str, track: str | None, at: str) -> tuple[list[dict], list[dict]]:
    """(cuts, edges) for one kind. at 'cut': cuts. at 'start'/'end': one-sided edges of the target clips."""
    fps = float(tl.get("fps") or 30)
    tidx = _track_index(track, kind)
    if at == "cut":
        js = all_junctions(tl, ins, kind)
        picked = pick_cuts(js, scope, tl["playhead"], tidx)
        if not picked:
            raise SkillError(_no_cut_message(ctx, tl, [j for j in js if tidx is None or j["track"] == tidx], scope, kind, track))
        return picked, []
    # one-sided: the selected clips, else the clip under the playhead, else the targeted track
    edges = []
    for t, _row in _tracks_by_kind(tl, ins, kind):
        if tidx is not None and t["index"] != tidx:
            continue
        edges += [e for e in find_edges(t, kind, fps) if e["side"] == at]
    if scope == "playhead":
        ph = tl["playhead"]
        under = [e for e in edges if e["start"] - 1e-6 <= ph < e["start"] + e["len"]]
        edges = [e for e in under if e["selected"]] or ([max(under, key=lambda e: e["track"])] if under else [])
    elif scope == "selection":
        edges = [e for e in edges if e["selected"]]
    elif scope == "track" and tidx is None:
        targeted = {t["index"] for t in tl["tracks"][kind] if t.get("targeted")} or {0}
        edges = [e for e in edges if e["track"] in targeted]
    if not edges:
        raise SkillError(f"no clip {at} without a neighbour found for that; a transition at a clip {at} needs a free edge")
    return [], edges


# ================================================================ apply

def _check_args(scope: str, fit: str) -> None:
    if scope not in ("playhead", "selection", "track", "sequence"):
        raise SkillError("scope must be playhead, selection, track or sequence")
    if fit not in ("shrink", "strict"):
        raise SkillError("fit must be shrink or strict")


def apply_transitions(ctx: Context, name: str | None = "Cross Dissolve", scope: str = "playhead",
                      track: str | None = None, kind: str = "auto", at: str = "cut", fit: str = "shrink",
                      replace: bool = False, audio_name: str | None = None, secs=None, frames=None, half=None) -> str:
    _check_args(scope, fit)
    if at not in ("cut", "start", "end"):
        raise SkillError("at must be cut, start or end")
    nkind, rname = resolve_name(name)
    if kind in ("auto", None, ""):
        kind = nkind
    if kind not in ("video", "audio", "both"):
        raise SkillError("kind must be video, audio or both")
    if kind == "audio" and nkind == "video":
        raise SkillError(f"{rname} is a video transition; for audio use Constant Power, Constant Gain or Exponential Fade")
    if kind == "video" and nkind == "audio":
        raise SkillError(f"{rname} is an audio transition; for video use Cross Dissolve, Dip to Black, Dip to White or Film Dissolve")
    names = {"video": rname if nkind == "video" else "Cross Dissolve",
             "audio": rname if nkind == "audio" else (resolve_name(audio_name or "Constant Power")[1])}
    if audio_name and resolve_name(audio_name)[0] != "audio":
        raise SkillError(f"{audio_name} is not an audio transition")
    tl, ins = gather(ctx, _kinds(kind))
    _need_qe(ins)
    fps = float(tl.get("fps") or 30)
    n_frames = _frames_for(fps, secs, frames, half)

    items, skipped, shrunk, unknown, per_kind_name = [], [], [], set(), {}
    errors = []
    for k in _kinds(kind):
        try:
            cuts, edges = select_targets(ctx, tl, ins, k, scope, track, at)
        except SkillError as e:
            errors.append(str(e))
            continue
        if cuts:
            p = plan_apply(cuts, all_junctions(tl, ins, k), n_frames, fps, fit, replace, names[k])
        else:
            p = plan_edges(edges, n_frames, fps, names[k], fit)
        items += p["items"]
        skipped += p["skipped"]
        shrunk += p["shrunk"]
        unknown |= p["unknown"]
        per_kind_name[k] = names[k]
    if not items and errors and not skipped:
        raise SkillError("; ".join(errors))
    if not items:
        raise SkillError("nothing added: " + _skip_text(skipped, fps))
    count = len(items)
    if count > APPROVE_ABOVE and not ctx.approved:
        raise NeedsApproval(f"Add {', '.join(sorted(set(per_kind_name.values())))} to {count} cuts?",
                            [f"{track_label(i['kind'], i['track'])} at {fmt_t(i['time'])}: {i['frames']} frames" for i in items[:12]]
                            + ([f"... and {count - 12} more"] if count > 12 else []))
    label = " + ".join(sorted(set(per_kind_name.values())))
    with ctx.group(label):
        wire = [{k: v for k, v in i.items() if k != "_j"} for i in items]
        r = ctx.change("nimbusTransitionsApply", {"specJson": json.dumps({"items": wire})}, undo_steps=0, timeout=60 + count * 3)
        results = r.get("results", [])
        done = [x for x in results if x.get("ok")]
        ctx.steps += len(done) + sum(1 for x in done if x.get("replaced"))
    return report_apply(items, results, skipped, shrunk, errors, unknown, fps, n_frames)


def _skip_text(skipped: list[tuple[dict, str]], fps: float, limit: int = 3) -> str:
    parts = [f"{_where_any(j)}: {why}" for j, why in skipped[:limit]]
    if len(skipped) > limit:
        parts.append(f"and {len(skipped) - limit} more")
    return "; ".join(parts)


def _where_any(j: dict) -> str:
    return f"{fmt_t(j['time'])} on {track_label(j['kind'], j['track'])}"


def report_apply(items: list[dict], results: list[dict], skipped: list, shrunk: list, errors: list[str], unknown: set,
                 fps: float, requested: int) -> str:
    """Say exactly what happened: only verified results count as added."""
    ok = [x for x in results if x.get("ok") and x.get("verified")]
    bad = [x for x in results if not x.get("ok")]
    unverified = [x for x in results if x.get("ok") and not x.get("verified")]
    if not ok:
        why = "; ".join(sorted({str(x.get("error")) for x in bad})[:2]) or "Premiere returned no result"
        raise SkillError(f"could not add the transition: {why}")
    names = sorted({x["name"] for x in ok})
    lens = sorted({x["frames"] for x in ok})
    tracks = sorted({f"{track_label(x['kind'], x['track'])}" for x in ok})
    length = fmt_frames(lens[0], fps) if len(lens) == 1 else f"{fmt_d(lens[0] / fps)} to {fmt_d(lens[-1] / fps)}"
    if len(ok) == 1:
        x = ok[0]
        msg = f"Added {x['name']} ({fmt_frames(x['frames'], fps)}) at {fmt_t(x['time'])} on {track_label(x['kind'], x['track'])}"
    else:
        msg = f"Added {len(ok)} transitions ({', '.join(names)}; {length}) on {', '.join(tracks)}"
    off = [x for x in ok if not x.get("edge") and x.get("alignment") not in (None, "center")]
    if off:
        msg += f". Note: {len(off)} not centred ({off[0]['alignment']}): media past the edit was uneven"
    resized = [x for x in ok if x.get("frames") != requested]
    if shrunk:
        j, cap, why = shrunk[0]
        msg += f". Shortened {len(shrunk)} to fit, e.g. {fmt_frames(cap, fps)} at {_where_any(j)}: {why}"
    elif resized:
        msg += f". Premiere set {fmt_frames(resized[0]['frames'], fps)} instead of the {fmt_frames(requested, fps)} asked for"
    replaced = [x for x in ok if x.get("replaced")]
    if replaced:
        msg += f". Replaced {len(replaced)} existing"
    if skipped:
        msg += f". Skipped {len(skipped)}: {_skip_text(skipped, fps)}"
    if bad:
        msg += f". {len(bad)} failed: {sorted({str(x.get('error')) for x in bad})[0]}"
    if unverified:
        msg += f". {len(unverified)} could not be verified"
    if unknown:
        msg += f". Could not read the media length of {_clip_tail(list(unknown))}, so its handles were not checked"
    for e in errors:
        msg += f". {e[:1].upper() + e[1:]}"
    return msg


# ================================================================ remove / list / check / retime

def _rows_by_track(tl: dict, ins: dict, kinds: list[str]) -> dict:
    out = {}
    for k in kinds:
        tr = {t["index"]: t for t in tl["tracks"][k]}
        for row in ins["tracks"].get(k, []):
            t = tr.get(row["index"], {})
            out[(k, row["index"])] = {"rows": row.get("transitions", []), "targeted": bool(t.get("targeted")),
                                      "locked": bool(t.get("locked") or row.get("locked"))}
    return out


def _selected_clips(tl: dict, kinds: list[str]) -> list[dict]:
    return [{"kind": k, "track": t["index"], "start": c["start"], "end": c["end"]}
            for k in kinds for t in tl["tracks"][k] for c in t["clips"] if c.get("selected")]


def remove_transitions(ctx: Context, scope: str = "playhead", track: str | None = None, kind: str = "both") -> str:
    _check_args(scope, "shrink")
    if kind not in ("video", "audio", "both"):
        raise SkillError("kind must be video, audio or both")
    kinds = _kinds(kind)
    tl, ins = gather(ctx, kinds)
    _need_qe(ins)
    fps = float(tl.get("fps") or 30)
    rows = _rows_by_track(tl, ins, kinds)
    tidx = None
    if track:
        p = parse_track(track)
        if not p:
            raise SkillError(f"don't know the track {track!r}; say V1, V2, A1 ...")
        rows = {k: v for k, v in rows.items() if k[0] == p[0]}
        tidx = p[1]
    picked = pick_transitions(rows, scope, tl["playhead"], _selected_clips(tl, kinds), fps, tidx)
    locked = [r for r in picked if rows[(r["kind"], r["track"])]["locked"]]
    picked = [r for r in picked if r not in locked]
    if not picked:
        if locked:
            raise SkillError("those transitions are on a locked track")
        raise SkillError("no transitions " + {"playhead": f"within {NEAR_PLAYHEAD:g} s of the playhead", "selection": "on the selected clips",
                                              "track": "on that track", "sequence": "in this sequence"}[scope])
    if len(picked) > APPROVE_REMOVE_ABOVE and not ctx.approved:
        raise NeedsApproval(f"Remove {len(picked)} transitions?", [
            f"{r['name'] or 'transition'} at {fmt_t(r['start'])} on {track_label(r['kind'], r['track'])}" for r in picked[:12]]
            + ([f"... and {len(picked) - 12} more"] if len(picked) > 12 else []))
    with ctx.group("Remove transitions"):
        r = ctx.change("nimbusTransitionsRemove", {"specJson": json.dumps({"items": [
            {"kind": x["kind"], "track": x["track"], "start": x["start"], "end": x["end"]} for x in picked]})},
            undo_steps=0, timeout=30 + 3 * len(picked))
        results = r.get("results", [])
        ctx.steps += sum(1 for x in results if x.get("ok"))
    ok = [x for x in results if x.get("ok") and x.get("verified")]
    bad = [x for x in results if not x.get("ok")]
    if not ok:
        raise SkillError("could not remove: " + (str(bad[0].get("error")) if bad else "no answer from Premiere"))
    if len(ok) == 1:
        src = picked[0]
        msg = f"Removed {ok[0].get('name') or 'the transition'} at {fmt_t(src['start'])} on {track_label(src['kind'], src['track'])}; the cut is hard again"
    else:
        msg = f"Removed {len(ok)} transitions"
    if bad:
        msg += f". {len(bad)} failed: {bad[0].get('error')}"
    return msg


def list_used(ctx: Context, track: str | None = None, kind: str = "both") -> str:
    kinds = _kinds(kind)
    tl, ins = gather(ctx, kinds)
    fps = float(tl.get("fps") or 30)
    lines, total, counts = [], 0, {}
    for (k, ti), info in sorted(_rows_by_track(tl, ins, kinds).items(), key=lambda x: (x[0][0] != "video", x[0][1])):
        if track:
            p = parse_track(track)
            if p and (p[0] != k or p[1] != ti):
                continue
        for r in info["rows"]:
            total += 1
            counts[r["name"] or "?"] = counts.get(r["name"] or "?", 0) + 1
            if len(lines) < 10:
                lines.append(f"{track_label(k, ti)} {fmt_t(r['start'])}: {r['name'] or 'transition'} {fmt_d(r['end'] - r['start'])}")
    if not total:
        return "No transitions in " + (f"track {track}" if track else "this sequence")
    summary = ", ".join(f"{n} {name}" for name, n in sorted(counts.items(), key=lambda x: -x[1]))
    more = f" (+{total - len(lines)} more)" if total > len(lines) else ""
    return f"{total} transition{'s' if total != 1 else ''}: {summary}. " + "; ".join(lines) + more


def list_installed(ctx: Context) -> str:
    r = ctx.pp("nimbusTransitionsInstalled", {})
    v, a = r.get("video", []), r.get("audio", [])
    if not v and not a:
        raise SkillError("Premiere returned no transition list" + (f" ({r.get('videoError') or r.get('audioError')})" if r.get("videoError") or r.get("audioError") else ""))
    common = [n for n in ("Cross Dissolve", "Dip to Black", "Dip to White", "Film Dissolve", "Additive Dissolve") if n in v]
    acommon = [n for n in ("Constant Power", "Constant Gain", "Exponential Fade") if n in a]
    msg = f"{len(v)} video and {len(a)} audio transitions installed."
    if common:
        msg += " Video: " + ", ".join(common) + f" and {len(v) - len(common)} more."
    if acommon:
        msg += " Audio: " + ", ".join(acommon) + "."
    missing = [n for n in ("Cross Dissolve", "Dip to Black", "Constant Power") if n not in v and n not in a]
    if missing:
        msg += " Missing: " + ", ".join(missing) + "."
    return msg


def check_handles(ctx: Context, scope: str = "playhead", track: str | None = None, kind: str = "video",
                  seconds=None, frames=None, half=None) -> str:
    """Read-only: can a transition of this length fit at these cuts, how long could it be, and what limits it?"""
    _check_args(scope, "shrink")
    if kind not in ("video", "audio", "both"):
        raise SkillError("kind must be video, audio or both")
    tl, ins = gather(ctx, _kinds(kind))
    fps = float(tl.get("fps") or 30)
    want = _frames_for(fps, seconds, frames, half)
    lines, fit_n, bad_n, unknown = [], 0, 0, set()
    for k in _kinds(kind):
        js = all_junctions(tl, ins, k)
        try:
            cuts = pick_cuts(js, scope, tl["playhead"], _track_index(track, k))
        except SkillError:
            raise
        if not cuts:
            lines.append(_no_cut_message(ctx, tl, js, scope, k, track))
            continue
        jmap = {(j["kind"], j["track"], j["left"]): j for j in js}
        planned = {(j["kind"], j["track"], j["left"]) for j in cuts}
        for j in cuts:
            cap, which, half_s = cap_frames(j, fps, jmap, planned)
            if j["tail"] is None:
                unknown.add(j["lname"])
            existing = f"; already has {j['transition']['name']}" if j["transition"] else ""
            if cap >= want:
                fit_n += 1
                if len(lines) < 8:
                    lines.append(f"{_where(j)} ('{j['lname']}' to '{j['rname']}'): fits, room for up to {fmt_frames(cap, fps)}{existing}")
            else:
                bad_n += 1
                if len(lines) < 8:
                    room = f"only {fmt_frames(cap, fps)} fits" if cap >= MIN_FRAMES else "no room"
                    lines.append(f"{_where(j)}: {room}: {why_short(j, which, half_s, want, fps)}{existing}")
    head = f"{fmt_frames(want, fps)} transition: {fit_n} cut{'s' if fit_n != 1 else ''} fit, {bad_n} cannot" if (fit_n or bad_n) else ""
    msg = (head + ". " if head else "") + "; ".join(lines)
    if unknown:
        msg += f". Media length unreadable for {_clip_tail(list(unknown))}; handles unverified there"
    return msg


def retime(ctx: Context, scope: str = "playhead", track: str | None = None, seconds=None, frames=None, half=None) -> str:
    """Change an existing transition's length (it is replaced by the same transition at the new length)."""
    _check_args(scope, "shrink")
    tl, ins = gather(ctx, ["video"])
    _need_qe(ins)
    fps = float(tl.get("fps") or 30)
    want = _frames_for(fps, seconds, frames, half)
    js = all_junctions(tl, ins, "video")
    cuts = [j for j in pick_cuts([j for j in js if j["transition"]], scope, tl["playhead"], _track_index(track, "video"))]
    if not cuts:
        raise SkillError("no video transition there to change")
    p = plan_apply(cuts, js, want, fps, "shrink", True, lambda j: resolve_name(j["transition"]["name"] or "Cross Dissolve")[1])
    if not p["items"]:
        raise SkillError("cannot change it: " + _skip_text(p["skipped"], fps))
    if len(p["items"]) > APPROVE_ABOVE and not ctx.approved:
        raise NeedsApproval(f"Change {len(p['items'])} transitions to {fmt_frames(want, fps)}?")
    with ctx.group("Change transition length"):
        wire = [{k: v for k, v in i.items() if k != "_j"} for i in p["items"]]
        r = ctx.change("nimbusTransitionsApply", {"specJson": json.dumps({"items": wire})}, undo_steps=0, timeout=60 + 3 * len(wire))
        res = r.get("results", [])
        done = [x for x in res if x.get("ok")]
        ctx.steps += 2 * len(done)
    msg = report_apply(p["items"], res, p["skipped"], p["shrunk"], [], p["unknown"], fps, want)
    return msg.replace("Added", "Changed to", 1) if len(done) == 1 else msg.replace("Added", "Re-timed", 1)


# ================================================================ tools (the AI)

@tool("transitions_apply",
      "Add a video or audio transition (Cross Dissolve, Dip to Black, Dip to White, Film Dissolve, Additive Dissolve, "
      "Constant Power, Constant Gain, Exponential Fade) at cuts. Checks media handles, shortens to fit, verifies.",
      {"name": "transition name, e.g. 'Cross Dissolve', 'Dip to Black', 'Constant Power'",
       "seconds": "number, length (default 1)", "frames": "integer, length in frames (instead of seconds)",
       "scope": "playhead (cut nearest the playhead) | selection (cuts at the selected clips) | track | sequence",
       "track": "optional 'V1' or 'A1' to limit to one track", "kind": "auto | video | audio | both (video + audio crossfade)",
       "at": "cut (default) | start | end: one-sided fade at a free clip start/end",
       "fit": "shrink (default: use the longest that fits) | strict (skip cuts that cannot take the full length)",
       "replace": "true to replace a transition already on the cut", "audio_name": "audio transition when kind is both"},
      keywords=["dissolve", "crossfade", "dip to black", "dip to white", "fade", "transition", "film dissolve", "constant power"])
def transitions_apply(ctx, name="Cross Dissolve", seconds=None, frames=None, scope="playhead", track=None, kind="auto",
                      at="cut", fit="shrink", replace=False, audio_name=None):
    return apply_transitions(ctx, name, scope, track, kind, at, fit, bool(replace), audio_name, seconds, frames)


@tool("transitions_remove", "Remove transitions (cut goes back to a hard cut), verified.",
      {"scope": "playhead | selection | track | sequence", "track": "optional 'V1' or 'A1'", "kind": "video | audio | both (default)"},
      keywords=["remove transition", "delete dissolve", "hard cut"])
def transitions_remove(ctx, scope="playhead", track=None, kind="both"):
    return remove_transitions(ctx, scope, track, kind)


@tool("transitions_list", "List the transitions used in the sequence, or the ones installed in Premiere.",
      {"what": "used (default) | installed", "track": "optional 'V1' or 'A1'", "kind": "video | audio | both (default)"},
      keywords=["list transitions", "installed transitions", "which transitions"])
def transitions_list(ctx, what="used", track=None, kind="both"):
    return list_installed(ctx) if what == "installed" else list_used(ctx, track, kind)


@tool("transitions_check",
      "Check handles (media beyond the edit points): can a transition of this length fit at these cuts, how long can it be, "
      "and what limits it. Changes nothing.",
      {"seconds": "number, wanted length (default 1)", "frames": "integer, length in frames",
       "scope": "playhead | selection | track | sequence", "track": "optional 'V1' or 'A1'", "kind": "video (default) | audio | both"},
      keywords=["handles", "enough footage", "room for transition", "fit dissolve"])
def transitions_check(ctx, seconds=None, frames=None, scope="playhead", track=None, kind="video"):
    return check_handles(ctx, scope, track, kind, seconds, frames)


@tool("transitions_set_length", "Change the length of existing transitions (same transition, new length; checked against handles).",
      {"seconds": "number", "frames": "integer (instead of seconds)", "scope": "playhead | selection | track | sequence", "track": "optional 'V1'"},
      keywords=["longer transition", "shorter dissolve", "change transition duration"])
def transitions_set_length(ctx, seconds=None, frames=None, scope="playhead", track=None):
    return retime(ctx, scope, track, seconds, frames)


# ================================================================ instant commands

def _alt(table: dict) -> str:
    return "|".join(re.escape(k).replace(r"\ ", "[ -]").replace(r"\-", "[ -]") for k in sorted(table, key=len, reverse=True))


N = _alt(ALL_NAMES)
VERB = r"(?:(?:add|put|apply|drop|insert|use) )?(?:an? |the )?"
NAME = rf"(?P<name>{N})s?(?: transitions?)?"
DUR = (rf"(?: (?:for |over |of |at |lasting |with an? )?(?:(?P<secs>{NUM})[ -]?(?:seconds?|secs?)|(?P<frames>\d+)[ -]?frames?|(?P<half>half a second)))?")
HERE = (r"(?: (?:here|at (?:the|this) (?:cut|edit|playhead)|on (?:the|this) (?:cut|edit|playhead)|under the playhead|"
        r"where the playhead is|between (?:these|the) (?:two )?clips))?")
WHOLE = r"(?P<whole>(?:the )?(?:whole )?(?:timeline|sequence))"
TRK = rf"(?:(?P<trk>{TRACK})|(?:this|the) (?:video |audio )?track|{WHOLE})"


def _scope(trk, whole, default="track"):
    return ("sequence" if whole else default), trk


def _do_apply(ctx, name, scope, trk=None, secs=None, frames=None, half=None):
    kind, canon = resolve_name(name)
    return apply_transitions(ctx, canon, scope, trk, kind, "cut", "shrink", False, None, secs, frames, half)


# editing/fades.py already takes the bare phrases "cross dissolve", "dissolve", "dip to black" and "audio crossfade"
# (default length, no handle check). Here those names need the word "transition" or a leading length
# ("a 2 second cross dissolve"); every other name works bare.
OTHER = {k: v for k, v in ALL_NAMES.items() if k not in ("cross dissolve", "dissolve", "crossdissolve", "dip to black",
                                                        "audio crossfade", "audio cross fade", "crossfade", "cross fade",
                                                        "audio dissolve")}
NO = _alt(OTHER)


@command("transitions_here",
         rf"{VERB}(?P<name>{NO})s?(?: transitions?)?{HERE}{DUR}",
         rf"{VERB}(?P<name>{N})s? transitions?{HERE}{DUR}",
         rf"{VERB}(?P<secs>{NUM})[ -]seconds? (?P<name>{N})(?: transitions?)?{HERE}",
         examples=["add a film dissolve here for 12 frames", "add a dip to white here over half a second",
                   "put a cross dissolve transition at the cut", "add a 2 second cross dissolve", "constant power at the cut",
                   "add an exponential fade transition", "add a dip to black transition here for 1 second"])
def cmd_here(ctx, name, secs=None, frames=None, half=None):
    return _do_apply(ctx, name, "playhead", None, secs, frames, half)


@command("transitions_all",
         rf"{VERB}{NAME}(?: (?:to|on|at|across|between|in))? (?:all|every|each)(?: of)?(?: the)? (?:cuts?|edits?|clips?)(?: (?:on|in) {TRK})?{DUR}",
         examples=["add a cross dissolve to every cut", "dissolve all cuts on v1", "add dip to black to all the cuts in the sequence for 12 frames",
                   "add constant power to all cuts on a1"])
def cmd_all(ctx, name, trk=None, whole=None, secs=None, frames=None, half=None):
    scope, t = _scope(trk, whole)
    return _do_apply(ctx, name, scope, t, secs, frames, half)


@command("transitions_selected",
         rf"{VERB}{NAME}(?: (?:to|on|between|across|for))? (?:the )?(?:selected|highlighted) (?:clips?|cuts?|edits?)(?: cuts?)?{DUR}",
         examples=["add a cross dissolve between the selected clips", "dip to white on the selected cuts for 1 second"])
def cmd_selected(ctx, name, secs=None, frames=None, half=None):
    return _do_apply(ctx, name, "selection", None, secs, frames, half)


@command("transitions_remove_here",
         rf"(?:remove|delete|clear|kill) (?:the |this )?(?:transition|{N})s?(?: here| at (?:the|this) (?:cut|edit|playhead)| under the playhead| on this cut)?",
         examples=["remove the transition", "delete this dissolve here", "remove the transition at the playhead"])
def cmd_remove_here(ctx, **_):
    return remove_transitions(ctx, "playhead", None, "both")


@command("transitions_remove_all",
         rf"(?:remove|delete|clear) (?:all|every|each)(?: of)?(?: the)? (?:transitions?|dissolves|crossfades)(?: (?:on|in|from) {TRK})?",
         examples=["remove all transitions", "delete every transition on v1", "clear all transitions in the sequence"])
def cmd_remove_all(ctx, trk=None, whole=None):
    return remove_transitions(ctx, "sequence" if (whole or not trk) else "track", trk, "both")


@command("transitions_remove_selected",
         r"(?:remove|delete|clear) (?:the )?(?:transitions?|dissolves) (?:on|from|between|in) (?:the )?selected (?:clips?|cuts?|edits?)",
         r"(?:remove|delete|clear) (?:the )?selected transitions?",
         examples=["remove the transitions on the selected clips", "delete selected transitions"])
def cmd_remove_selected(ctx):
    return remove_transitions(ctx, "selection", None, "both")


@command("transitions_list_installed",
         r"(?:list|show)(?: me)? (?:all )?(?:the )?(?:installed|available) transitions",
         r"what transitions (?:do i have|are installed|are available|can i use)",
         examples=["list installed transitions", "what transitions are available"])
def cmd_list_installed(ctx):
    return list_installed(ctx)


@command("transitions_list_used",
         r"(?:list|show)(?: me)? (?:all )?(?:the )?transitions(?: (?:in|on) (?:this|the) (?:sequence|timeline))?",
         r"what transitions (?:are|do i have) (?:in|on) (?:this|the) (?:sequence|timeline)",
         examples=["list the transitions", "what transitions are in this sequence"])
def cmd_list_used(ctx):
    return list_used(ctx)


@command("transitions_check_handles",
         rf"(?:check|test|verify) (?:the |my )?handles{HERE}{DUR}",
         rf"(?:do i have|is there|are there) (?:enough |any )?(?:handles|room|footage|media)(?: for (?:an? )?(?:(?:{N})|transition))?{HERE}{DUR}",
         rf"can i (?:fit|add|put) (?:an? )?(?:{N}|transition){HERE}{DUR}",
         examples=["check the handles", "check handles at the cut", "do i have enough handles for a dissolve",
                   "can i fit a cross dissolve here for 2 seconds"])
def cmd_check(ctx, secs=None, frames=None, half=None):
    return check_handles(ctx, "playhead", None, "video", secs, frames, half)


@command("transitions_set_length",
         rf"(?:make|change|set|extend|shorten|lengthen) (?:the )?(?:transition|{N})s?{HERE}(?: (?:to|duration to|length to))?(?: (?:(?P<secs>{NUM}) (?:seconds?|secs?)|(?P<frames>\d+) frames?|(?P<half>half a second)))",
         examples=["make the transition 2 seconds", "change the dissolve here to 12 frames", "set the transition to half a second"])
def cmd_set_length(ctx, secs=None, frames=None, half=None):
    return retime(ctx, "playhead", None, secs, frames, half)
