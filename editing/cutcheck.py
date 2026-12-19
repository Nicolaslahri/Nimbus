"""Cut check: look at every edit point and say which ones a picky editor would fix.

What it finds (all positions are frame-exact on the sequence's own frame grid):
  clipped_word    a clip starts or ends in the middle of a spoken word (transcript word times vs the edit time).
  tight_word      (strict only) the cut leaves under ~0.1 s of room around a word.
  single_frame    a clip that is one frame long.            flash_frame  a clip of 2-4 frames (a flash on screen).
  sliver_gap      a hole shorter than one frame between clips (a black flash / audio pop).
  tiny_gap        a short hole (default under 0.25 s) between clips that nothing else covers.
  repeated_footage  the next clip starts earlier in the same file than the previous one ended (a stutter).
  jump_cut        (info; a warning in strict) same file, the cut skips ahead in the source.
  through_edit    (info) a cut that changes nothing: the same file carries straight on.

Reading is one bridge call (ctx.timeline()). Words come from video.transcribe (local whisper, cached on disk, so a
second check is fast). Putting red markers on the problems is one batch round trip, verified by reading the
markers back. "Next bad cut" re-runs the check (cheap) and moves the playhead. No ExtendScript of its own: it uses
getSequenceMarkers, addSequenceMarker, deleteSequenceMarker and setPlayheadPosition from premiere.jsx.
"""
from __future__ import annotations

import bisect
import re
import time as _time

from .core import NeedsApproval, SkillError, command, num, track as parse_track, tool

MARKER_PREFIX = "Cut check"
MARKER_COLOR = 1                 # red
BAD = ("error", "warning")       # what counts as a "bad cut"
MAX_MARKERS = 60                 # more than this asks first
MUSIC_HINT = re.compile(r"(music|song|bgm|score|soundtrack|sfx|sound effect|ambien|foley|whoosh|riser|stinger)", re.I)
SPEECH_EXT = {".mp4", ".mov", ".mxf", ".mkv", ".avi", ".m4v", ".mts", ".m2ts", ".wav", ".mp3", ".m4a", ".aac", ".aif",
              ".aiff", ".flac", ".ogg", ".webm", ".wmv", ".mpg", ".mpeg", ".ts", ".mp2", ".wma", ".opus"}

KIND_TITLES = {
    "clipped_word": "clipped word", "tight_word": "tight cut on a word", "single_frame": "single-frame clip",
    "flash_frame": "flash frame", "sliver_gap": "gap under one frame", "tiny_gap": "tiny gap",
    "repeated_footage": "repeated footage", "jump_cut": "jump cut", "through_edit": "through edit",
}

# What the last check found, so "next bad cut" can use the same options. {"seq", "words", "strict", "tracks"}.
LAST: dict = {}


# ================================================================ small helpers

def _flag(v, default=False) -> bool:
    if v is None or v == "":
        return default
    return str(v).strip().lower() in ("true", "1", "yes", "y", "on")


def fmt_time(t: float) -> str:
    """72.4 -> '1:12.4' (hours when needed)."""
    tenths = int(round(max(0.0, float(t)) * 10))
    h, rem = divmod(tenths, 36000)
    m, rem = divmod(rem, 600)
    sec = f"{rem / 10:04.1f}"
    return f"{h}:{m:02d}:{sec}" if h else f"{m}:{sec}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def parse_tracks(spec) -> set | None:
    """'V1, A2' -> {('video', 0), ('audio', 1)}; None/'' -> None (all tracks)."""
    if spec is None or spec == "":
        return None
    parts = spec if isinstance(spec, (list, tuple)) else re.split(r"[,\s]+(?:and\s+)?|\s+and\s+", str(spec).strip())
    out = set()
    for p in parts:
        p = str(p).strip()
        if not p:
            continue
        t = parse_track(p)
        if not t:
            raise SkillError(f"{p!r} is not a track name; use something like V1 or A2")
        out.add(t)
    return out or None


def _label(kind: str, index: int) -> str:
    return ("V" if kind == "video" else "A") + str(index + 1)


# ================================================================ model

def build_clips(tl: dict, tracks: set | None = None) -> list[dict]:
    """Every enabled clip with real length, as plain dicts, sorted by track then start."""
    out = []
    for kind in ("video", "audio"):
        for t in tl["tracks"].get(kind, []):
            if tracks is not None and (kind, t["index"]) not in tracks:
                continue
            for c in t["clips"]:
                s, e = float(c["start"]), float(c["end"])
                if e <= s or c.get("enabled") is False:
                    continue
                out.append({"kind": kind, "track": t["index"], "label": _label(kind, t["index"]),
                            "muted": bool(t.get("muted")), "name": c.get("name", ""), "s": s, "e": e,
                            "in": float(c.get("inPoint") or 0.0), "out": float(c.get("outPoint") or 0.0),
                            "speed": float(c.get("speed") or 1.0), "media": c.get("mediaPath") or ""})
    out.sort(key=lambda c: (c["kind"], c["track"], c["s"]))
    return out


def _by_track(clips: list[dict]) -> dict:
    d: dict = {}
    for c in clips:
        d.setdefault((c["kind"], c["track"]), []).append(c)
    return d


def _covered(clips: list[dict], kind: str, skip_track: int, a: float, b: float) -> bool:
    """Is [a, b] fully under clips of the same kind on OTHER tracks (so a hole on this track is not seen/heard)?"""
    spans = sorted((c["s"], c["e"]) for c in clips if c["kind"] == kind and c["track"] != skip_track)
    reach = a
    for s, e in spans:
        if e <= reach:
            continue
        if s > reach + 1e-6:
            return False
        reach = e
        if reach >= b - 1e-6:
            return True
    return reach >= b - 1e-6


def count_cuts(clips: list[dict], fps: float) -> int:
    """Distinct frames where something starts or ends inside the cut (the first start and last end do not count)."""
    if not clips:
        return 0
    first = min(c["s"] for c in clips)
    last = max(c["e"] for c in clips)
    frames = set()
    for c in clips:
        for t in (c["s"], c["e"]):
            if first + 0.5 / fps < t < last - 0.5 / fps:
                frames.add(round(t * fps))
    return len(frames)


# ================================================================ structural checks (no transcript needed)

def structural_findings(clips: list[dict], fps: float, tiny_gap: float = 0.25, flash_frames: int = 4,
                        strict: bool = False, jump_max: float = 15.0) -> list[dict]:
    """Single frames, flashes, gaps, repeats, jump cuts and through edits."""
    out = []
    fr = 1.0 / fps
    for (kind, ti), row in _by_track(clips).items():
        label = _label(kind, ti)
        for c in row:
            n = (c["e"] - c["s"]) * fps
            if n <= 1.5:
                out.append(_f("single_frame", "error" if kind == "video" else "warning", c["s"], label, fps,
                              f'"{c["name"]}" is one frame long', clip=c["name"]))
            elif n <= flash_frames + 0.5:
                out.append(_f("flash_frame", "warning", c["s"], label, fps,
                              f'"{c["name"]}" is only {round(n)} frames long', clip=c["name"]))
        for a, b in zip(row, row[1:]):
            gap = (b["s"] - a["e"]) * fps              # frames; fractional on purpose
            if gap > 0.01:
                _gap_finding(out, clips, a, b, gap, label, kind, ti, fps, tiny_gap)
            elif gap > -0.5 and a["media"] and a["media"] == b["media"]:
                _source_finding(out, a, b, label, fps, strict, jump_max, kind)
    return out


def _gap_finding(out, clips, a, b, gap, label, kind, ti, fps, tiny_gap):
    if gap > tiny_gap * fps + 1e-6:
        return
    same_media = bool(a["media"]) and a["media"] == b["media"]
    if gap < 0.99:
        if not _covered(clips, kind, ti, a["e"], b["s"]):
            out.append(_f("sliver_gap", "error", a["e"], label, fps,
                          f"a hole of {gap:.2f} of a frame between \"{a['name']}\" and \"{b['name']}\""
                          + (" (a black flash)" if kind == "video" else " (can pop)"), frames=gap))
        return
    if kind == "audio" and not same_media:
        return                                         # separate sound clips with a pause are normal
    if _covered(clips, kind, ti, a["e"], b["s"]):
        return
    out.append(_f("tiny_gap", "warning", a["e"], label, fps,
                  f"a {round(gap)}-frame hole ({gap / fps:.2f} s) between \"{a['name']}\" and \"{b['name']}\"",
                  frames=round(gap)))


def _source_finding(out, a, b, label, fps, strict, jump_max, kind="video"):
    """Two clips touching on one track from the same file: compare where in the file they come from."""
    delta = (b["in"] - a["out"])                       # seconds in the file
    t = b["s"]
    if kind == "audio" and delta >= -1.5 / fps:
        return                                         # jump cuts and through edits are a picture matter
    if abs(delta) <= 0.5 / fps:
        out.append(_f("through_edit", "info", t, label, fps, f'"{a["name"]}" carries straight on (nothing is cut here)'))
    elif delta < -1.5 / fps:
        out.append(_f("repeated_footage", "warning", t, label, fps,
                      f"{-delta:.2f} s of the same footage plays twice across this cut", seconds=-delta))
    elif delta <= jump_max:
        out.append(_f("jump_cut", "warning" if strict else "info", t, label, fps,
                      f"jump cut: skips {delta:.2f} s of the same file", seconds=delta))


def _f(kind, severity, t, label, fps, text, **extra) -> dict:
    return {"kind": kind, "severity": severity, "t": round(round(t * fps) / fps, 4), "frame": int(round(t * fps)),
            "track": label, "text": text, **extra}


# ================================================================ clipped words (needs a transcript)

def speech_clips(clips: list[dict]) -> list[dict]:
    """Clips whose spoken words matter: dialogue on unmuted audio tracks; video clips only when no audio track
    carries the same file (otherwise a J or L cut, where picture changes but the voice goes on, would be flagged)."""
    audio = [c for c in clips if c["kind"] == "audio" and not c["muted"] and _speechy(c)]
    audio_media = {c["media"] for c in clips if c["kind"] == "audio" and c["media"]}
    video = [c for c in clips if c["kind"] == "video" and c["media"] and c["media"] not in audio_media and _speechy(c)]
    return audio + video


def _speechy(c: dict) -> bool:
    m = c["media"]
    if not m or c["speed"] <= 0:
        return False
    ext = "." + m.rsplit(".", 1)[-1].lower() if "." in m else ""
    base = m.replace("\\", "/").rsplit("/", 1)[-1]
    return ext in SPEECH_EXT and not MUSIC_HINT.search(base) and not MUSIC_HINT.search(c["name"] or "")


def _near_words(words, starts, cut):
    """The few words whose time is near the cut (words sorted by start)."""
    i = bisect.bisect_right(starts, cut + 1.0)
    out = []
    while i > 0 and len(out) < 8:
        i -= 1
        w = words[i]
        if w["e"] < cut - 1.0:
            break
        out.append(w)
    return out[::-1]


def word_findings(clips: list[dict], words_by_media: dict, fps: float, strict: bool = False,
                  tight: float = 0.1) -> list[dict]:
    """Compare each real cut of a speech clip with its file's word times. Through edits are skipped."""
    margin = max(0.04, 0.75 / fps)
    out, seen = [], set()
    rows = _by_track(clips)
    for c in speech_clips(clips):
        words = words_by_media.get(c["media"])
        if not words:
            continue
        words = sorted(words, key=lambda w: w["s"])
        starts = [w["s"] for w in words]
        row = rows[(c["kind"], c["track"])]
        pos = row.index(c)
        prev_ = row[pos - 1] if pos > 0 else None
        next_ = row[pos + 1] if pos + 1 < len(row) else None
        for edge, cut, t in (("start", c["in"], c["s"]), ("end", c["out"], c["e"])):
            if _continues(c, prev_ if edge == "start" else next_, edge, fps):
                continue
            hit = _word_at_cut(_near_words(words, starts, cut), cut, edge, margin, tight, strict)
            if not hit:
                continue
            kind, w, lost = hit
            key = (round(t * fps), kind, w["w"].strip().lower(), edge)
            if key in seen:
                continue
            seen.add(key)
            word = w["w"].strip()
            where = "starts" if edge == "start" else "ends"
            if kind == "clipped_word":
                dur = max(w["e"] - w["s"], 1e-3)
                sev = "error" if lost >= 0.1 or lost / dur >= 0.3 else "warning"
                out.append(_f(kind, sev, t, c["label"], fps,
                              f'"{c["name"]}" {where} in the middle of "{word}" ({lost:.2f} s of the word is cut off)',
                              word=word, lost=round(lost, 3), edge=edge))
            else:
                out.append(_f(kind, "warning", t, c["label"], fps,
                              f'"{c["name"]}" {where} with only {max(lost, 0):.2f} s of room next to "{word}"',
                              word=word, room=round(lost, 3), edge=edge))
    return out


def _continues(c: dict, other, edge: str, fps: float) -> bool:
    """True when the neighbour on this side is the same file carrying straight on (no real cut)."""
    if not other or not c["media"] or other["media"] != c["media"]:
        return False
    if edge == "start":
        return abs((c["s"] - other["e"]) * fps) <= 0.5 and abs(c["in"] - other["out"]) <= 0.5 / fps
    return abs((other["s"] - c["e"]) * fps) <= 0.5 and abs(other["in"] - c["out"]) <= 0.5 / fps


def _word_at_cut(near, cut, edge, margin, tight, strict):
    """('clipped_word'|'tight_word', word, seconds) or None for the words around one cut."""
    for w in near:                                     # a word the cut lands inside
        if w["s"] < cut - margin and w["e"] > cut + margin:
            return "clipped_word", w, (w["e"] - cut) if edge == "end" else (cut - w["s"])
    if not strict:
        return None
    if edge == "end":                                  # last word before the cut: how much room after it
        before = [w for w in near if w["e"] <= cut + margin]
        if before:
            w = before[-1]
            room = cut - w["e"]
            if room < tight and cut - w["s"] < 2.0:
                return "tight_word", w, room
    else:                                              # first word after the cut: how much room before it
        after = [w for w in near if w["s"] >= cut - margin]
        if after:
            w = after[0]
            room = w["s"] - cut
            if room < tight and w["s"] - cut < 2.0:
                return "tight_word", w, room
    return None


# ================================================================ the whole check (pure)

def analyze(tl: dict, words_by_media: dict | None = None, strict: bool = False, tracks: set | None = None,
            tiny_gap: float = 0.25, flash_frames: int = 4, in_out: bool = False, jump_max: float = 15.0) -> dict:
    """Everything wrong with the cuts of this timeline snapshot, sorted by time. Pure: no Premiere, no files."""
    fps = float(tl.get("fps") or 30)
    clips = build_clips(tl, tracks)
    found = structural_findings(clips, fps, tiny_gap, flash_frames, strict)
    if words_by_media:
        found += word_findings(clips, words_by_media, fps, strict)
    lo, hi = 0.0, float("inf")
    if in_out:
        lo, hi = float(tl.get("inPoint") or 0.0), float(tl.get("outPoint") or 0.0)
        if hi <= lo:
            lo, hi = 0.0, float("inf")
    found = [f for f in _dedupe(found) if lo - 0.5 / fps <= f["t"] <= hi + 0.5 / fps]
    order = {"error": 0, "warning": 1, "info": 2}
    found.sort(key=lambda f: (f["t"], order[f["severity"]], f["kind"]))
    visible = [c for c in clips if lo - 1e-6 <= c["e"] and c["s"] <= hi + 1e-6]
    return {"fps": fps, "cuts": count_cuts(visible, fps), "findings": found, "words": bool(words_by_media),
            "seq": tl.get("name", ""), "strict": strict}


def _dedupe(found: list[dict]) -> list[dict]:
    """Linked video and audio clips report the same flaw twice: keep one per (frame, kind, word)."""
    seen, out = set(), []
    for f in found:
        key = (f["frame"], f["kind"], f.get("word", ""), f.get("edge", ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(f)
    return out


def bad(report: dict) -> list[dict]:
    return [f for f in report["findings"] if f["severity"] in BAD]


def format_report(report: dict, notes: list[str] | None = None, limit: int = 8) -> str:
    """The answer for the user: counts, then the worst problems in time order."""
    probs = bad(report)
    infos = [f for f in report["findings"] if f["severity"] == "info"]
    head = f"Cut check: {_plural(report['cuts'], 'cut')} looked at"
    if not probs:
        head += ", no bad cuts found"
    else:
        e = sum(1 for f in probs if f["severity"] == "error")
        w = len(probs) - e
        parts = ([_plural(e, "error")] if e else []) + ([_plural(w, "warning")] if w else [])
        head += f", {_plural(len(probs), 'problem')} ({', '.join(parts)})"
    lines = [head]
    for i, f in enumerate(probs[:limit], 1):
        lines.append(f"{i}. {fmt_time(f['t'])} {f['track']}: {KIND_TITLES[f['kind']]}, {f['text']}")
    if len(probs) > limit:
        lines.append(f"...and {len(probs) - limit} more (put markers on them to see all)")
    if infos:
        jumps = sum(1 for f in infos if f["kind"] == "jump_cut")
        thru = sum(1 for f in infos if f["kind"] == "through_edit")
        bits = ([_plural(jumps, "jump cut")] if jumps else []) + ([_plural(thru, "through edit")] if thru else [])
        lines.append("Also noticed: " + ", ".join(bits) + " (not counted as problems)")
    if not report["words"]:
        lines.append("Clipped words were not checked" + (" (quick check)" if not notes else ""))
    lines += list(notes or [])
    return "\n".join(lines)


# ================================================================ transcripts

def _transcribe(path: str, ctx):
    """One file's word list [{w, s, e}]; cached on disk by video.transcribe. Tests replace this."""
    import video
    try:
        return video.transcribe(path, progress=ctx.progress, stopped=ctx.stopped)
    except video.VideoError as e:
        if str(e) == "stopped":
            raise SkillError("stopped") from e
        raise SkillError(str(e)) from e


def gather_words(ctx, tl: dict, tracks: set | None = None) -> tuple[dict, list[str]]:
    """Transcripts for every speech file in use. A file that cannot be transcribed becomes a note, not a failure."""
    clips = build_clips(tl, tracks)
    paths = []
    for c in speech_clips(clips):
        if c["media"] not in paths:
            paths.append(c["media"])
    words, notes = {}, []
    for i, p in enumerate(paths, 1):
        name = p.replace("\\", "/").rsplit("/", 1)[-1]
        ctx.progress(f"Listening to {name} ({i} of {len(paths)})")
        try:
            words[p] = _transcribe(p, ctx)
        except SkillError as e:
            if str(e) == "stopped":
                raise
            notes.append(f"Could not check words in {name}: {e}")
    return words, notes


def run_check(ctx, words: bool = True, strict: bool = False, in_out: bool = False, tracks=None,
              tiny_gap: float = 0.25) -> tuple[dict, list[str]]:
    """Read the timeline, get transcripts when asked, analyse, remember the options. Returns (report, notes)."""
    tl = ctx.timeline(fresh=True)
    trk = parse_tracks(tracks)
    if not any(t["clips"] for k in ("video", "audio") for t in tl["tracks"][k]):
        raise SkillError("the sequence has no clips to check")
    wb, notes = ({}, [])
    if words:
        wb, notes = gather_words(ctx, tl, trk)
    report = analyze(tl, wb, strict=strict, tracks=trk, tiny_gap=tiny_gap, in_out=in_out)
    LAST.clear()
    LAST.update({"seq": tl.get("name", ""), "words": bool(wb), "strict": strict, "tracks": trk,
                 "at": _time.time(), "report": report})
    return report, notes


# ================================================================ markers

def marker_plan(report: dict, fps: float, include_info: bool = False) -> list[dict]:
    """One marker per frame that has problems; several findings on one frame share a marker."""
    rows: dict = {}
    for f in report["findings"]:
        if f["severity"] in BAD or include_info:
            rows.setdefault(f["frame"], []).append(f)
    plan = []
    for frame in sorted(rows):
        fs = rows[frame]
        title = KIND_TITLES[fs[0]["kind"]] + (f" +{len(fs) - 1} more" if len(fs) > 1 else "")
        plan.append({"time": frame / fps, "frame": frame, "name": f"{MARKER_PREFIX}: {title}",
                     "comment": " | ".join(f"{f['track']}: {f['text']}" for f in fs), "color": MARKER_COLOR})
    return plan


def _cc_markers(rows: list[dict]) -> list[dict]:
    return [m for m in rows if str(m.get("name", "")).startswith(MARKER_PREFIX)]


def place_markers(ctx, report: dict, include_info: bool = False) -> str:
    """Red markers on the problems, skipping frames that already carry a Cut check marker. Verified."""
    fps = report["fps"]
    plan = marker_plan(report, fps, include_info)
    if not plan:
        return "No markers needed"
    before = ctx.pp("getSequenceMarkers").get("markers", [])
    have = {round(float(m["start"]) * fps) for m in _cc_markers(before)}
    new = [p for p in plan if p["frame"] not in have]
    if not new:
        return f"All {_plural(len(plan), 'problem')} already have Cut check markers"
    if len(new) > MAX_MARKERS and not ctx.approved:
        raise NeedsApproval(f"Add {len(new)} red markers for the bad cuts?",
                            [f"{fmt_time(p['time'])}: {p['name']}" for p in new[:10]])
    with ctx.group("Cut check markers"):
        steps = [("addSequenceMarker", {"time": p["time"], "name": p["name"], "comment": p["comment"],
                                        "color": p["color"]}) for p in new]
        res = ctx.batch(steps + [("getSequenceMarkers", {})])
        ctx.steps += len(new)
    after = res[-1].get("markers", []) if isinstance(res[-1], dict) else []
    frames_after = {round(float(m["start"]) * fps) for m in _cc_markers(after)}
    ok = sum(1 for p in new if p["frame"] in frames_after)
    kept = len(have)
    if ok != len(new):
        raise SkillError(f"Premiere confirmed only {ok} of {len(new)} markers (it had {kept} Cut check markers before); "
                         "undo and try again if it looks wrong")
    skipped = f", {len(plan) - len(new)} already marked" if len(new) < len(plan) else ""
    return f"Added {_plural(len(new), 'red marker')}{skipped}, confirmed in the sequence"


def clear_markers(ctx) -> str:
    """Delete only the markers this skill made (names start with 'Cut check'), highest index first."""
    rows = ctx.pp("getSequenceMarkers").get("markers", [])
    mine = sorted((m for m in _cc_markers(rows)), key=lambda m: -int(m["index"]))
    if not mine:
        return "No Cut check markers to remove"
    with ctx.group("Remove cut check markers"):
        res = ctx.batch([("deleteSequenceMarker", {"markerIndex": int(m["index"])}) for m in mine]
                        + [("getSequenceMarkers", {})])
        ctx.steps += len(mine)
    left = _cc_markers(res[-1].get("markers", []) if isinstance(res[-1], dict) else [])
    if left:
        raise SkillError(f"{len(left)} Cut check markers are still there after deleting")
    return f"Removed {_plural(len(mine), 'Cut check marker')}"


# ================================================================ moving the playhead

def pick_target(report: dict, playhead: float, direction: str, fps: float, strict_all: bool = False) -> dict | None:
    """The next (or previous) bad cut after (before) the playhead, ignoring the one the playhead already sits on."""
    pool = [f for f in report["findings"] if strict_all or f["severity"] in BAD]
    eps = 0.5 / fps
    if direction == "previous":
        cand = [f for f in pool if f["t"] < playhead - eps]
        return cand[-1] if cand else None
    cand = [f for f in pool if f["t"] > playhead + eps]
    return cand[0] if cand else None


def go_to_bad_cut(ctx, direction: str = "next") -> str:
    direction = "previous" if str(direction).lower().startswith(("prev", "back", "last")) else "next"
    tl = ctx.timeline(fresh=True)
    # reuse the options of the last full check when it was for this sequence; otherwise a quick structural check
    again = LAST.get("seq") == tl.get("name")
    words = bool(again and LAST.get("words"))
    strict = bool(again and LAST.get("strict"))
    trk = LAST.get("tracks") if again else None
    wb, notes = ({}, [])
    if words:
        wb, notes = gather_words(ctx, tl, trk)
    report = analyze(tl, wb, strict=strict, tracks=trk)
    fps = report["fps"]
    head = float(tl.get("playhead") or 0.0)
    f = pick_target(report, head, direction, fps)
    quick = "" if words else " (quick check: say \"check my cuts\" to include clipped words)"
    if not f:
        n = len(bad(report))
        if n:
            way = "after" if direction == "next" else "before"
            first = bad(report)[0 if direction == "previous" else -1]
            return f"No more bad cuts {way} here; the {'last' if direction == 'next' else 'first'} one was at " \
                   f"{fmt_time(first['t'])}{quick}"
        return "No bad cuts found" + quick
    res = ctx.batch([("setPlayheadPosition", {"seconds": f["t"]}), ("getPlayheadPosition", {})])
    got = float(res[-1]["seconds"]) if isinstance(res[-1], dict) and "seconds" in res[-1] else None
    if got is None or abs(got - f["t"]) > 1.0 / fps:
        raise SkillError(f"Premiere did not move to {fmt_time(f['t'])}")
    ctx.stale()
    remaining = [x for x in bad(report) if (x["t"] > f["t"] if direction == "next" else x["t"] < f["t"])]
    more = f", {_plural(len(remaining), 'more')} {'after' if direction == 'next' else 'before'} it" if remaining else ""
    return f"{fmt_time(f['t'])} {f['track']}: {KIND_TITLES[f['kind']]}, {f['text']}{more}{quick}"


# ================================================================ commands (instant) and tools (AI)

@command("cutcheck_run",
         r"(?:run (?:a |the )?)?cut check",
         r"check (?:all )?(?:my |the |our )?(?:cuts|edit points|edits)",
         r"(?:find|look for|show me) (?:any |all )?(?:the )?(?:bad|clipped|rough) cuts",
         r"check (?:my |the )?(?:edit|timeline|sequence) for (?:bad|clipped|rough) cuts",
         examples=["check my cuts", "run a cut check", "find bad cuts", "check the edit for clipped cuts"])
def cutcheck_run_cmd(ctx):
    report, notes = run_check(ctx)
    return format_report(report, notes)


@command("cutcheck_quick",
         r"quick cut check",
         r"check (?:my |the )?cuts quickly",
         r"check (?:my |the )?cuts without (?:the )?(?:transcript|words)",
         examples=["quick cut check", "check my cuts quickly"])
def cutcheck_quick_cmd(ctx):
    report, notes = run_check(ctx, words=False)
    return format_report(report, notes)


@command("cutcheck_strict",
         r"(?:run (?:a )?)?strict cut check",
         r"check (?:my |the )?cuts (?:strictly|carefully)",
         examples=["strict cut check", "check my cuts carefully"])
def cutcheck_strict_cmd(ctx):
    report, notes = run_check(ctx, strict=True)
    return format_report(report, notes)


@command("cutcheck_mark",
         r"mark (?:all |any )?(?:the )?(?:bad|clipped|rough|problem) cuts(?: (?:in|with) red)?",
         r"(?:add |put )?red markers (?:on|at|to) (?:all |the )?(?:bad|clipped|rough|problem) cuts",
         r"check (?:my |the )?cuts and mark (?:them|the problems|the bad ones|the bad cuts)",
         examples=["mark the bad cuts", "add red markers to the bad cuts", "check my cuts and mark the problems"])
def cutcheck_mark_cmd(ctx):
    report, notes = run_check(ctx)
    text = format_report(report, notes)
    if not bad(report):
        return text
    return text + "\n" + place_markers(ctx, report)


@command("cutcheck_next",
         r"(?:go to |jump to |take me to |find )?(?:the )?next (?:bad|problem|clipped|rough) cut",
         r"(?:go to |jump to |take me to |find )?(?:the )?next cut problem",
         examples=["next bad cut", "go to the next bad cut", "jump to the next problem cut"])
def cutcheck_next_cmd(ctx):
    return go_to_bad_cut(ctx, "next")


@command("cutcheck_previous",
         r"(?:go to |jump to |take me to |find )?(?:the )?(?:previous|last) (?:bad|problem|clipped|rough) cut",
         r"(?:go back to |back to )(?:the )?(?:previous|last) (?:bad|problem) cut",
         examples=["previous bad cut", "go to the previous bad cut"])
def cutcheck_previous_cmd(ctx):
    return go_to_bad_cut(ctx, "previous")


@command("cutcheck_clear",
         r"(?:remove|clear|delete|get rid of) (?:all |the )?cut check markers",
         examples=["remove the cut check markers", "clear cut check markers"])
def cutcheck_clear_cmd(ctx):
    return clear_markers(ctx)


@tool("cutcheck_run",
      "Inspect every edit point: clipped or tight words (transcript vs cut), single-frame and flash-frame clips, "
      "sub-frame and tiny gaps, repeated footage, jump cuts. Returns times and tracks. mark=true also puts red "
      "markers on the problems. words=false skips the transcript (fast, structure only).",
      {"words": "true/false: check clipped words with a transcript (default true; first run on new footage is slow)",
       "strict": "true/false: also report tight cuts around words and promote jump cuts to warnings",
       "mark": "true/false: add red markers on the bad cuts",
       "tracks": "optional, like 'V1,A1': only these tracks",
       "in_out": "true/false: only between the sequence in and out points",
       "tiny_gap_seconds": "optional number: holes up to this long are 'tiny' (default 0.25)"},
      keywords=["cut check", "bad cuts", "clipped word", "flash frame", "single frame", "jump cut", "tiny gap",
                "qc", "quality check", "review edit", "check cuts", "mark problems"])
def cutcheck_run_tool(ctx, words=True, strict=False, mark=False, tracks=None, in_out=False, tiny_gap_seconds=0.25):
    report, notes = run_check(ctx, words=_flag(words, True), strict=_flag(strict), in_out=_flag(in_out), tracks=tracks,
                              tiny_gap=num(tiny_gap_seconds, 0.25))
    text = format_report(report, notes, limit=15)
    if _flag(mark) and bad(report):
        text += "\n" + place_markers(ctx, report)
    return text


@tool("cutcheck_goto", "Move the playhead to the next or previous bad cut (clipped word, flash frame, tiny gap, "
      "repeated footage...) and say what is wrong there.", {"direction": "next|previous"},
      keywords=["next bad cut", "previous bad cut", "jump to problem", "navigate", "cut check"])
def cutcheck_goto_tool(ctx, direction="next"):
    return go_to_bad_cut(ctx, direction)


@tool("cutcheck_clear_markers", "Remove the red markers the cut check added (only markers named 'Cut check...').", {},
      keywords=["remove markers", "clear markers", "cut check markers"])
def cutcheck_clear_markers_tool(ctx):
    return clear_markers(ctx)
