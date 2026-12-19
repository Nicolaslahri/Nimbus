"""Navigation extras: jump to gaps and labelled clips, find where something was said, go back to where you were,
remember spots, play / pause with a read-back, and fit the timeline to the window.

What this does not repeat: premiere.py already has instant "next/previous cut|marker|clip|frame", "go to <time>"
and friends, and editing/gaps.py has "next gap" / "previous gap" (all tracks). This module adds the rest:

  gap on one track     "next gap on v2"                 pure frame maths on the timeline snapshot, then one move
  labelled clips       "next blue clip"                 nimbusNavplusLabels (one call) lists clips by label colour
  where I said it      "go to where I say budget"       local whisper transcript of the timeline's audio, mapped from
                                                        source time to timeline time (in point, speed, position)
  back to where I was  "go back to where I was"        every jump made here remembers the spot it left (like a browser's
                                                        back/forward); jumps made by other tools or by hand are only
                                                        known when the next jump here reads the playhead
  spots                "remember this as intro"          named positions, kept while Nimbus runs (not in the project)
  transport            "play from here", "pause"         QE player; the playhead is read back to prove it moved/stopped
  timeline zoom        "zoom the timeline to fit"        QE or menu command; Premiere cannot report zoom, so we say "asked"

Nothing here edits the timeline, so there are no undo groups: moving the playhead is not an undo step.
Limits worth knowing: label colour means the clip's project-item label (what scripts can read); "stop" alone is left
to Nimbus's own cancel, so use "pause" / "stop playback"; transcripts are of the media files, searched where the
timeline uses them (muted tracks and disabled clips are skipped).
"""
from __future__ import annotations

import difflib
import json
import math
import os
import re
import threading

from .core import SkillError, command, num, tool, track as parse_track

MIN_WORD_RATIO = 0.84       # a transcript word this close to the asked word counts (whisper mishears)
DEDUPE_SECONDS = 0.30       # the same words heard twice this close together (linked audio) are one hit
MAX_LISTED = 12             # hits shown when listing
HISTORY_LIMIT = 50

LABEL_COLORS = ["Violet", "Iris", "Caribbean", "Lavender", "Cerulean", "Forest", "Rose", "Mango", "Purple", "Blue",
                "Teal", "Magenta", "Tan", "Green", "Brown", "Yellow"]
LABEL_ALIASES = {"red": "Rose", "pink": "Rose", "orange": "Mango", "cyan": "Caribbean", "aqua": "Caribbean",
                 "turquoise": "Teal", "dark green": "Forest", "light green": "Green", "lime": "Green",
                 "light blue": "Cerulean", "lilac": "Lavender", "beige": "Tan"}


# ================================================================ pure helpers (no Premiere)

def parse_label(text) -> tuple[int, str]:
    """'blue', 'Mango', 'red', 9, '3' -> (index, Premiere's name for it)."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower())
    if re.fullmatch(r"\d+", t):
        i = int(t)
        if 0 <= i < len(LABEL_COLORS):
            return i, LABEL_COLORS[i]
        raise SkillError("label numbers go from 0 to 15")
    name = LABEL_ALIASES.get(t)
    for i, c in enumerate(LABEL_COLORS):
        if c.lower() == t or c == name:
            return i, c
    raise SkillError(f"I don't know the label colour {text!r}. Try: " + ", ".join(LABEL_COLORS) + ", or red, orange, pink")


def tc(seconds: float, fps: float) -> str:
    """Timecode HH:MM:SS:FF (non-drop) for a time on the sequence's frame grid."""
    fps_i = max(1, int(round(fps)))
    total = int(round(max(0.0, seconds) * fps))
    ff = total % fps_i
    ss = total // fps_i
    return f"{ss // 3600:02d}:{ss % 3600 // 60:02d}:{ss % 60:02d}:{ff:02d}"


def floor_frame(seconds: float, fps: float) -> float:
    """The frame at or just before a time (landing on a word's first frame never cuts its start)."""
    return max(0.0, math.floor(seconds * fps + 1e-6) / fps)


def nice_len(seconds: float) -> str:
    return f"{seconds:.1f} s" if seconds >= 1 else f"{seconds * 1000:.0f} ms"


def parse_when(text) -> float | None:
    """'30 seconds', '1:30', '1:02:03', '2 minutes 10', 'the start', 'ten' -> seconds. None when it is not a time."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower())
    t = re.sub(r"^(?:the |about |around |at )+", "", t)
    if t in ("start", "beginning", "top", "zero"):
        return 0.0
    m = re.fullmatch(r"(\d+):(\d{2})(?::(\d{2}))?(?:\.(\d+))?", t)
    if m:
        a, b, c = int(m.group(1)), int(m.group(2)), m.group(3)
        secs = a * 3600 + b * 60 + int(c) if c is not None else a * 60 + b
        return secs + (float("0." + m.group(4)) if m.group(4) else 0.0)
    m = re.fullmatch(r"(?P<m>[\w.]+) ?(?:m|min|mins|minutes?)(?: (?:and )?(?P<s>[\w.]+)(?: ?(?:s|secs?|seconds?))?)?", t)
    if m and num(m.group("m")) is not None and (m.group("s") is None or num(m.group("s")) is not None):
        return num(m.group("m")) * 60 + (num(m.group("s")) or 0)
    m = re.fullmatch(r"([\w.]+) ?(?:s|secs?|seconds?)?", t)
    if m and num(m.group(1)) is not None:
        return num(m.group(1))
    return None


def _intervals(tl: dict, scope) -> list[tuple[int, int]]:
    """Clip spans in whole frames. scope: 'all' (every track), or (kind, trackIndex)."""
    fps = float(tl.get("fps") or 30)
    out = []
    for kind in ("video", "audio"):
        for t in tl["tracks"].get(kind, []):
            if scope != "all" and scope != (kind, t["index"]):
                continue
            for c in t["clips"]:
                s, e = round(c["start"] * fps), round(c["end"] * fps)
                if e > s:
                    out.append((s, e))
    return sorted(out)


def find_gaps(tl: dict, scope="all") -> list[tuple[int, int]]:
    """Empty stretches (start_frame, end_frame) of at least one frame between clips. scope 'all' = empty on every
    track and includes space before the first clip; a single track ignores space before its first clip."""
    spans = _intervals(tl, scope)
    if not spans:
        return []
    gaps, reach = [], (0 if scope == "all" else spans[0][1])
    for s, e in (spans if scope == "all" else spans[1:]):
        if s > reach:
            gaps.append((reach, s))
        reach = max(reach, e)
    return gaps


def pick_gap(gaps: list, cur_frame: int, direction: str):
    """The gap after (next) or before (previous) the playhead, by where the gap starts. None when there is none."""
    if direction == "next":
        later = [g for g in gaps if g[0] > cur_frame]
        return later[0] if later else None
    earlier = [g for g in gaps if g[0] < cur_frame]
    return earlier[-1] if earlier else None


def pick_time(points: list[float], cur: float, direction: str, tol: float):
    """Next point later than cur (by more than tol) or the previous one earlier; first/last pick the ends."""
    pts = sorted(points)
    if not pts:
        return None
    if direction == "first":
        return pts[0]
    if direction == "last":
        return pts[-1]
    if direction == "next":
        later = [p for p in pts if p > cur + tol]
        return later[0] if later else None
    earlier = [p for p in pts if p < cur - tol]
    return earlier[-1] if earlier else None


def norm_word(w: str) -> str:
    return re.sub(r"[^a-z0-9']", "", str(w).lower().replace("’", "'"))


def tokens(text: str) -> list[str]:
    """Words of a spoken query: lower case, no punctuation, no quotes."""
    t = str(text or "").lower().replace("’", "'")
    t = re.sub(r"[\"“”]", " ", t)
    return [w for w in (norm_word(x) for x in re.split(r"[^\w']+", t)) if w]


def word_score(want: str, heard: str) -> int:
    """2 = same word, 1 = close enough (plural, mishearing), 0 = different."""
    if want == heard:
        return 2
    if len(want) > 3 and (want.rstrip("s") == heard.rstrip("s")):
        return 1
    if len(want) >= 4 and len(heard) >= 4 and difflib.SequenceMatcher(None, want, heard).ratio() >= MIN_WORD_RATIO:
        return 1
    return 0


def map_words(words: list[dict], clip: dict) -> list[dict]:
    """Source-time words [{w, s, e}] -> timeline-time words used by this clip: [{w, t, end}]. Uses the clip's in point,
    speed and position; words outside the part of the media the clip shows are dropped."""
    speed = float(clip.get("speed") or 1.0)
    if speed <= 0:
        return []
    cin, cout = float(clip.get("inPoint", 0.0)), float(clip.get("outPoint", 0.0))
    out = []
    for w in words:
        s, e = float(w["s"]), float(w["e"])
        if s < cin - 0.02 or s >= cout:
            continue
        t = clip["start"] + (s - cin) / speed
        if t >= clip["end"] - 1e-6:
            continue
        out.append({"w": norm_word(w["w"]), "t": t, "end": min(clip["end"], clip["start"] + (e - cin) / speed)})
    return out


def find_phrase(streams: list[list[dict]], want: list[str]) -> list[dict]:
    """Every place the words occur one after another inside one stream. Exact matches win: close ones are only
    returned when nothing matches exactly. -> [{t, end, exact}] sorted by time, linked-audio duplicates merged."""
    n = len(want)
    if n == 0:
        return []
    hits = []
    for words in streams:
        for i in range(len(words) - n + 1):
            scores = [word_score(want[j], words[i + j]["w"]) for j in range(n)]
            if all(scores):
                hits.append({"t": words[i]["t"], "end": words[i + n - 1]["end"], "exact": all(s == 2 for s in scores)})
    if any(h["exact"] for h in hits):
        hits = [h for h in hits if h["exact"]]
    hits.sort(key=lambda h: h["t"])
    merged = []
    for h in hits:
        if merged and h["t"] - merged[-1]["t"] < DEDUPE_SECONDS:
            continue
        merged.append(h)
    return merged


# ================================================================ memory of where the playhead has been

class NavMemory:
    """Back/forward positions per sequence, named spots, the last word search, where playback started."""

    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.back: dict[str, list[float]] = {}
        self.forward: dict[str, list[float]] = {}
        self.spots: dict[str, dict[str, float]] = {}
        self.last_say: dict[str, str] = {}
        self.last_play: tuple[str, float] | None = None     # (sequence, where the last playback began)

    def remember_jump(self, seq: str, left: float, tol: float = 1e-3):
        """A jump leaves `left`; a fresh jump clears the forward list (like a browser)."""
        with self.lock:
            b = self.back.setdefault(seq, [])
            if not b or abs(b[-1] - left) > tol:
                b.append(left)
            del b[:-HISTORY_LIMIT]
            self.forward[seq] = []

    def go_back(self, seq: str, cur: float, tol: float):
        with self.lock:
            b = self.back.setdefault(seq, [])
            while b and abs(b[-1] - cur) <= tol:
                b.pop()                              # already there: not a place to go back to
            if not b:
                return None
            target = b.pop()
            f = self.forward.setdefault(seq, [])
            f.append(cur)
            del f[:-HISTORY_LIMIT]
            return target

    def go_forward(self, seq: str, cur: float, tol: float):
        with self.lock:
            f = self.forward.setdefault(seq, [])
            while f and abs(f[-1] - cur) <= tol:
                f.pop()
            if not f:
                return None
            target = f.pop()
            b = self.back.setdefault(seq, [])
            b.append(cur)
            del b[:-HISTORY_LIMIT]
            return target


MEMORY = NavMemory()


# ================================================================ moving the playhead

def _seq_key(tl: dict) -> str:
    return str(tl.get("id") or tl.get("name") or "sequence")


def _move(ctx, seq: str, cur: float, target: float, fps: float, remember: bool = True) -> float:
    """Move the playhead (one call, read back by Premiere) and remember where it left. Returns the verified position."""
    target = max(0.0, target)
    r = ctx.pp("setPlayheadPosition", {"seconds": target})
    got = float(r.get("seconds", target)) if isinstance(r, dict) else target
    if (isinstance(r, dict) and r.get("verified") is False) or abs(got - target) > max(0.002, 1.5 / fps):
        raise SkillError(f"Premiere did not move the playhead to {tc(target, fps)} (it is at {tc(got, fps)})")
    if remember:
        MEMORY.remember_jump(seq, cur)
    return got


def _timeline_and_head(ctx):
    tl = ctx.timeline()
    return tl, float(tl["playhead"]), float(tl.get("fps") or 30), _seq_key(tl)


# ---------------------------------------------------------------- gaps on one track or all

def go_gap(ctx, direction: str = "next", track: str | None = None, edge: str = "start") -> str:
    direction = _direction(direction, ("next", "previous"))
    tl, cur, fps, seq = _timeline_and_head(ctx)
    scope, where = "all", ""
    if track:
        tr = parse_track(track)
        if not tr:
            raise SkillError(f"I don't know the track {track!r}; say something like V1 or audio 2")
        kind, idx = tr
        if idx >= len(tl["tracks"][kind]):
            raise SkillError(f"there is no {track.upper()} in this sequence")
        scope, where = (kind, idx), f" on {kind[0].upper()}{idx + 1}"
    gaps = find_gaps(tl, scope)
    if not gaps:
        raise SkillError(f"there are no gaps{where} in the timeline")
    g = pick_gap(gaps, int(round(cur * fps)), direction)
    if g is None:
        raise SkillError(f"no {direction} gap{where} (there {'is' if len(gaps) == 1 else 'are'} {len(gaps)} in total)")
    at = g[1] / fps if edge == "end" else g[0] / fps
    pos = _move(ctx, seq, cur, at, fps)
    n = gaps.index(g) + 1
    return f"Went to the {direction} gap{where} at {tc(pos, fps)} ({nice_len((g[1] - g[0]) / fps)} long, gap {n} of {len(gaps)})"


# ---------------------------------------------------------------- label colours

def go_label(ctx, color, direction: str = "next") -> str:
    direction = _direction(direction, ("next", "previous", "first", "last"))
    idx, cname = parse_label(color)
    r = ctx.pp("nimbusNavplusLabels", {"label": idx})
    fps, cur = float(r.get("fps") or 30), float(r["playhead"])
    seq = str(r.get("sequenceId") or "sequence")
    starts = sorted({round(c["start"] * fps) / fps for c in r.get("clips", [])})
    if not starts:
        used = sorted(((int(k), v) for k, v in (r.get("inUse") or {}).items()))
        if used:
            have = ", ".join(f"{LABEL_COLORS[i]} ({n})" for i, n in used if 0 <= i < len(LABEL_COLORS))
            raise SkillError(f"no clips are labelled {cname}. Labels in use: {have}")
        raise SkillError(f"no clips are labelled {cname} (no clip in this sequence has a label colour)")
    t = pick_time(starts, cur, direction, 0.5 / fps)
    if t is None:
        raise SkillError(f"no {direction} {cname} clip ({len(starts)} in the sequence)")
    pos = _move(ctx, seq, cur, t, fps)
    clip = next((c for c in r["clips"] if round(c["start"] * fps) / fps == t), {})
    name = f" ({clip['name']})" if clip.get("name") else ""
    return f"Went to the {direction} {cname} clip{name} at {tc(pos, fps)}, {starts.index(t) + 1} of {len(starts)}"


# ---------------------------------------------------------------- where something was said

def _transcribe(path: str, ctx) -> list[dict]:
    """Word-level transcript [{w, s, e}] of a media file (cached on disk by video.transcribe). Tests replace this."""
    import video
    return video.transcribe(path, ctx.progress, ctx.stopped)


_WORD_CACHE: dict[str, list[dict]] = {}


def _words_of(path: str, ctx) -> list[dict]:
    try:
        st = os.stat(path)
        key = f"{path}|{st.st_size}|{int(st.st_mtime)}"     # a replaced file must not serve old words
    except OSError:
        key = path
    if key not in _WORD_CACHE:
        _WORD_CACHE[key] = _transcribe(path, ctx)
    return _WORD_CACHE[key]


def spoken_streams(ctx, tl: dict) -> tuple[list[list[dict]], list[str]]:
    """Timeline-time word streams, one per audible clip. Audio tracks that are not muted; video clips only when the
    sequence has no audio clips at all. Returns (streams, notes about files that could not be transcribed)."""
    def usable(kind):
        return [(t, c) for t in tl["tracks"].get(kind, []) if not t.get("muted")
                for c in t["clips"] if c.get("enabled", True) and c.get("mediaPath")]
    pairs = usable("audio") or usable("video")
    if not pairs:
        raise SkillError("there is no audio on the timeline to search")
    streams, notes, seen = [], [], set()
    failed: dict[str, str] = {}
    for t, c in pairs:
        if ctx.stopped():
            raise SkillError("stopped")
        key = (c["mediaPath"], round(c["start"], 3), round(c.get("inPoint", 0), 3), round(float(c.get("speed") or 1), 3))
        if key in seen:                       # stereo pair / linked duplicate
            continue
        seen.add(key)
        p = c["mediaPath"]
        if p in failed:
            continue
        try:
            words = _words_of(p, ctx)
        except SkillError:
            raise
        except Exception as e:  # noqa: BLE001 - one unreadable file must not hide the rest
            failed[p] = str(e)
            notes.append(f"could not transcribe {c.get('name') or p}: {e}")
            continue
        streams.append(map_words(words, c))
    if not streams:
        raise SkillError("; ".join(notes) or "nothing on the timeline could be transcribed")
    return streams, notes


def clean_query(words: str) -> list[str]:
    want = tokens(re.sub(r"\b(?:again|please)$", "", str(words or "").strip().lower()).strip())
    if not want:
        raise SkillError("tell me which words to look for, like: go to where I say budget")
    return want


def search_said(ctx, words: str) -> tuple[list[dict], list[str], dict, list[str]]:
    want = clean_query(words)
    tl = ctx.timeline()
    streams, notes = spoken_streams(ctx, tl)
    return find_phrase(streams, want), want, tl, notes


def go_said(ctx, words: str | None = None, which: str = "next", preroll: float = 0.0) -> str:
    """Move to a spot where the words are spoken. which: next (after the playhead, wraps), previous, first, last, or a
    number (the 3rd time). Without words it repeats the last search."""
    seq0 = _seq_key(ctx.timeline())
    if not words:
        words = MEMORY.last_say.get(seq0)
        if not words:
            raise SkillError("search first: say go to where I say, then the words")
    hits, want, tl, notes = search_said(ctx, words)
    fps, cur, seq = float(tl.get("fps") or 30), float(tl["playhead"]), _seq_key(tl)
    spoken = " ".join(want)
    if not hits:
        extra = f" ({'; '.join(notes)})" if notes else ""
        raise SkillError(f"I did not hear \"{spoken}\" anywhere in the audio on the timeline{extra}")
    MEMORY.last_say[seq] = spoken
    which = str(which or "next").strip().lower()
    times = [h["t"] for h in hits]
    wrapped = False
    if re.fullmatch(r"\d+", which):
        n = int(which)
        if not 1 <= n <= len(hits):
            raise SkillError(f"I only found {len(hits)} place{'s' if len(hits) != 1 else ''} with \"{spoken}\"")
        t = times[n - 1]
    else:
        direction = _direction(which, ("next", "previous", "first", "last"))
        t = pick_time(times, cur, direction, 0.5 / fps)
        if t is None:                               # past the last (or before the first): go round
            t, wrapped = (times[0] if direction == "next" else times[-1]), True
    i = times.index(t)
    land = floor_frame(max(0.0, t - max(0.0, float(preroll or 0))), fps)
    pos = _move(ctx, seq, cur, land, fps)
    inexact = "" if hits[i]["exact"] else " (closest match, the transcript differs slightly)"
    tail = f", wrapped round to the {'start' if which == 'next' else 'end'}" if wrapped else ""
    return f"Went to \"{spoken}\" at {tc(pos, fps)}, match {i + 1} of {len(hits)}{tail}{inexact}"


def list_said(ctx, words: str) -> str:
    hits, want, tl, notes = search_said(ctx, words)
    fps, spoken = float(tl.get("fps") or 30), " ".join(want)
    MEMORY.last_say[_seq_key(tl)] = spoken
    if not hits:
        return f"\"{spoken}\" is not said anywhere in the timeline's audio"
    shown = ", ".join(tc(floor_frame(h["t"], fps), fps) for h in hits[:MAX_LISTED])
    more = f" and {len(hits) - MAX_LISTED} more" if len(hits) > MAX_LISTED else ""
    return f"\"{spoken}\" is said {len(hits)} time{'s' if len(hits) != 1 else ''}: {shown}{more}"


# ---------------------------------------------------------------- back / forward / spots

def _head(ctx) -> tuple[float, str, float]:
    """Playhead, sequence key and frame rate in one cheap call (no clip scan)."""
    r = ctx.pp("nimbusNavplusHead")
    return float(r["playhead"]), str(r.get("sequenceId") or "sequence"), float(r.get("fps") or 30)


def go_back(ctx) -> str:
    cur, seq, fps = _head(ctx)
    target = MEMORY.go_back(seq, cur, 0.5 / fps)
    if target is None:
        raise SkillError("I have no earlier spot saved. I remember the places Nimbus jumped from, not hand moves")
    pos = _move(ctx, seq, cur, target, fps, remember=False)
    n = len(MEMORY.back.get(seq, []))
    return f"Went back to {tc(pos, fps)}" + (f" ({n} earlier spot{'s' if n != 1 else ''} saved)" if n else "")


def go_forward(ctx) -> str:
    cur, seq, fps = _head(ctx)
    target = MEMORY.go_forward(seq, cur, 0.5 / fps)
    if target is None:
        raise SkillError("there is nothing to go forward to; that only works right after going back")
    pos = _move(ctx, seq, cur, target, fps, remember=False)
    return f"Went forward again to {tc(pos, fps)}"


def remember_spot(ctx, name: str | None = None) -> str:
    cur, seq, fps = _head(ctx)
    spots = MEMORY.spots.setdefault(seq, {})
    key = re.sub(r"\s+", " ", (name or "").strip().lower())
    if not key:
        n = 1
        while f"spot {n}" in spots:
            n += 1
        key = f"spot {n}"
    replaced = key in spots
    spots[key] = cur
    return f"{'Updated' if replaced else 'Remembered'} \"{key}\" at {tc(cur, fps)}"


def recall_spot(ctx, name: str | None = None) -> str:
    cur, seq, fps = _head(ctx)
    spots = MEMORY.spots.get(seq) or {}
    if not spots:
        raise SkillError("I have no remembered spots in this sequence; say remember this as <name>")
    key = re.sub(r"\s+", " ", (name or "").strip().lower())
    key = re.sub(r"^(?:my|the|spot|bookmark)(?: |$)", "", key)
    if not key and len(spots) == 1:
        key = next(iter(spots))
    if key not in spots:
        close = difflib.get_close_matches(key, list(spots), n=1, cutoff=0.7)
        if not close:
            raise SkillError(f"I don't have a spot called \"{key}\". I remember: " + ", ".join(sorted(spots)))
        key = close[0]
    pos = _move(ctx, seq, cur, spots[key], fps)
    return f"Went to \"{key}\" at {tc(pos, fps)}"


def list_spots(ctx) -> str:
    cur, seq, fps = _head(ctx)
    spots = MEMORY.spots.get(seq) or {}
    if not spots:
        return "No remembered spots in this sequence"
    return "Spots: " + ", ".join(f"{k} {tc(v, fps)}" for k, v in sorted(spots.items(), key=lambda kv: kv[1]))


# ---------------------------------------------------------------- play / pause

def _play_call(ctx, spec: dict) -> dict:
    r = ctx.pp("nimbusNavplusPlay", {"specJson": json.dumps(spec)}, timeout=20)
    if not r.get("playing"):
        raise SkillError("Asked Premiere to play, but the playhead did not move: " + str(r.get("reason") or "unknown reason"))
    seq = str(r.get("sequenceId") or "sequence")
    started, began = float(r.get("startedAt", r.get("from", 0.0))), float(r.get("from", 0.0))
    if abs(started - began) > 1e-3:
        MEMORY.remember_jump(seq, started)            # "go back to where I was" returns to before the playback jump
    MEMORY.last_play = (seq, began)
    return r


def play(ctx, from_seconds: float | None = None, speed: float = 1.0, in_to_out: bool = False) -> str:
    speed = float(speed or 1.0)
    r = _play_call(ctx, {"fromSeconds": from_seconds, "speed": speed, "inToOut": bool(in_to_out)})
    fps = float(r.get("fps") or 30)
    how = "" if speed == 1.0 else (" in reverse" if speed == -1.0 else f" at {abs(speed):g}x" + (" in reverse" if speed < 0 else ""))
    what = f"from the in point at {tc(r['from'], fps)}" if in_to_out else f"from {tc(r['from'], fps)}"
    return f"Playing {what}{how} (the playhead is moving)"


def play_clip(ctx) -> str:
    """Start of the selected clip, else the clip under the playhead, then play. It does not stop at the clip's end."""
    tl = ctx.timeline()
    c = next(iter(ctx.selected("video") or ctx.selected("audio")), None) \
        or ctx.clip_at(float(tl["playhead"]), "video") or ctx.clip_at(float(tl["playhead"]), "audio")
    if not c:
        raise SkillError("select a clip or put the playhead over one")
    r = _play_call(ctx, {"fromSeconds": c["start"], "speed": 1.0, "inToOut": False})
    return (f"Playing from the start of {c.get('name') or 'the clip'} at {tc(r['from'], float(r.get('fps') or 30))} "
            "(it keeps playing past the clip)")


def pause(ctx, return_to_start: bool = False) -> str:
    r = ctx.pp("nimbusNavplusStop", {}, timeout=20)
    fps, pos, seq = float(r.get("fps") or 30), float(r["position"]), str(r.get("sequenceId") or "sequence")
    if not r.get("wasPlaying"):
        return f"Playback was not running; the playhead is at {tc(pos, fps)}"
    if not r.get("stopped"):
        raise SkillError("Asked Premiere to stop, but the playhead is still moving")
    if not return_to_start:
        return f"Stopped at {tc(pos, fps)}"
    if not MEMORY.last_play or MEMORY.last_play[0] != seq:
        return f"Stopped at {tc(pos, fps)}. I did not start this playback, so I left the playhead here"
    back = MEMORY.last_play[1]
    got = _move(ctx, seq, pos, back, fps, remember=False)
    return f"Stopped and went back to {tc(got, fps)} where playback started"


# ---------------------------------------------------------------- zoom

def zoom_timeline(ctx, mode: str = "fit", times: int = 1) -> str:
    mode = str(mode or "fit").lower()
    if mode not in ("fit", "selection", "in", "out"):
        raise SkillError("timeline zoom can be fit, selection, in or out")
    r = ctx.pp("nimbusNavplusZoom", {"mode": mode, "times": int(times or 1)})
    what = {"fit": "fit the whole sequence in the timeline", "selection": "zoom the timeline to the selection",
            "in": "zoom the timeline in", "out": "zoom the timeline out"}[mode]
    return (f"Asked Premiere to {what} (via {r.get('method')}). Premiere cannot report the zoom back, "
            "so I can't confirm it, look at the timeline")


# ================================================================ small shared bits

def _direction(v, allowed) -> str:
    d = str(v or allowed[0]).strip().lower()
    if d == "prior" or (d == "last" and "last" not in allowed) or d in ("before", "earlier", "back"):
        d = "previous"
    elif d in ("after", "later", "forward"):
        d = "next"
    if d not in allowed:
        raise SkillError(f"direction must be one of: {', '.join(allowed)}")
    return d



_COLORS = "|".join(sorted([c.lower() for c in LABEL_COLORS] + list(LABEL_ALIASES), key=len, reverse=True))
_GO = r"(?:go to |jump to |skip to |find |take me to )?(?:the )?"
_DIR = r"(?P<dir>next|previous|prior|last)"
_SPEAKER = r"(?:i|he|she|they|we|you|someone|somebody)"


# ================================================================ instant commands

@command("navplus_gap_track",
         _GO + _DIR + r" gap (?:on|in) (?P<track>{track})",
         _GO + _DIR + r" (?:gap|empty space|hole) on (?:the )?(?P<track>{track})",
         examples=["next gap on v2", "go to the previous gap on a1", "jump to the next gap in audio 2"])
def _gap_track(ctx, dir, track):
    return go_gap(ctx, dir, track)


@command("navplus_hole",
         _GO + _DIR + r" (?:hole|blank spot|blank space|empty space|dead space|dead air)",
         examples=["next empty space", "go to the previous hole", "jump to the next dead air"])
def _hole(ctx, dir):
    return go_gap(ctx, dir)


@command("navplus_label",
         _GO + r"(?P<dir>next|previous|prior|last|first) (?P<color>" + _COLORS + r") (?:labell?ed )?clip",
         _GO + r"(?P<dir>next|previous|prior|last|first) clip (?:labell?ed|colou?red|marked)(?: as| with)? (?:the )?(?P<color>" + _COLORS + r")(?: label)?",
         examples=["go to the next blue clip", "previous green clip", "jump to the first mango clip", "next clip labelled red",
                   "go to the last green clip"])
def _label(ctx, dir, color):
    return go_label(ctx, color, dir)


@command("navplus_say",
         r"(?:go|jump|skip|take me|move|scrub) to (?:the (?:part|moment|spot|place|point) )?where " + _SPEAKER + r" (?:say|says|said|mention|mentions|mentioned|talk about|talks about|talked about) (?P<words>.+)",
         r"(?:find|search for|look for) where " + _SPEAKER + r" (?:say|says|said|mention|mentions|mentioned) (?P<words>.+)",
         r"(?:go|jump|skip) to (?:the )?(?:word|words|phrase|line) (?P<words>.+)",
         examples=["go to where I say budget", "jump to where he says thank you", "find where she mentions the launch",
                   "go to the word welcome"])
def _say(ctx, words):
    return go_said(ctx, words)


@command("navplus_say_next",
         r"(?:go to |jump to |skip to |find )?(?:the )?next (?:match|mention|occurrence|result|time (?:i|he|she|they|we) say it)",
         r"(?:go to |jump to )?(?:the )?next one where (?:i|he|she|they|we) say it",
         examples=["next match", "go to the next mention", "find the next occurrence"])
def _say_next(ctx):
    return go_said(ctx, None, "next")


@command("navplus_say_previous",
         r"(?:go to |jump to |find )?(?:the )?(?:previous|prior|last) (?:match|mention|occurrence|result)",
         examples=["previous match", "go to the last mention"])
def _say_previous(ctx):
    return go_said(ctx, None, "previous")


@command("navplus_say_count",
         r"how many times (?:do|did|does|have) " + _SPEAKER + r" (?:say|said|says|mention|mentioned|mention) (?P<words>.+)",
         r"(?:list|show) (?:me )?(?:all )?(?:the )?(?:times|places) (?:where )?" + _SPEAKER + r" (?:say|says|said|mention|mentions) (?P<words>.+)",
         examples=["how many times do I say um", "list the places where I say budget"])
def _say_count(ctx, words):
    return list_said(ctx, words)


@command("navplus_back",
         r"(?:go |jump |take me |get me )?back to (?:where i was|where i came from|where i started|my (?:last|previous) (?:position|spot|place)|the (?:last|previous) (?:position|spot|place))",
         r"(?:go to |return to )?(?:my |the )?(?:last|previous) (?:position|spot|place)",
         r"return to where i was",
         r"(?:go )?back where i was",
         examples=["go back to where I was", "take me back to where i came from", "return to where i was", "back to my last position"])
def _back(ctx):
    return go_back(ctx)


@command("navplus_forward",
         r"(?:go |jump )?(?:back )?forward again",
         r"(?:go |jump |return )(?:back )?to where i was before (?:that|i went back)",
         r"swap (?:back )?(?:positions?|spots?)",
         examples=["go forward again", "swap positions", "return to where i was before that"])
def _forward(ctx):
    return go_forward(ctx)


@command("navplus_remember",
         r"(?:remember|bookmark) (?:this|here|this spot|this position|this place|the playhead|my place)(?: (?:as|called|named) (?P<name>.+))?",
         r"(?:save|mark) (?:this|my) (?:spot|position|place)(?: (?:as|called|named) (?P<name>.+))?",
         r"remember (?:this )?(?:spot|position|place) (?:as |called |named )?(?P<name>.+)",
         examples=["remember this spot", "remember this as intro", "bookmark here as the good take", "save this position as chorus"])
def _remember(ctx, name=None):
    return remember_spot(ctx, name)


@command("navplus_recall",
         r"(?:go|jump|take me|move) to (?:my |the )?(?:spot|bookmark|saved spot|remembered spot) (?P<name>.+)",
         r"(?:go|jump|take me|move) to (?:my )?(?P<name>[a-z0-9' ]+?) (?:spot|bookmark)",
         r"(?:go|jump|take me|move) to (?:my |the )?(?:spot|bookmark|saved spot)",
         examples=["go to spot intro", "jump to my chorus spot", "go to bookmark the good take", "go to my spot"])
def _recall(ctx, name=None):
    return recall_spot(ctx, name)


@command("navplus_spots",
         r"(?:list|show|what are) (?:me )?(?:all )?(?:my |the )?(?:remembered |saved )?(?:spots|bookmarks)",
         examples=["list my spots", "show my bookmarks"])
def _spots(ctx):
    return list_spots(ctx)


@command("navplus_play",
         r"(?:play|start playing|start playback|press play|hit play|resume|play it|play from here|play from the playhead|play from the cursor|play from where i am)",
         examples=["play", "play from here", "start playback", "hit play"])
def _play(ctx):
    return play(ctx)


@command("navplus_play_start",
         r"play (?:it )?from (?:the )?(?:start|beginning|top)",
         r"(?:go to the start and play|start from the top)",
         examples=["play from the start", "play from the beginning"])
def _play_start(ctx):
    return play(ctx, from_seconds=0.0)


@command("navplus_play_from",
         r"play (?:it )?from (?P<when>(?:\d+:\d{2}(?::\d{2})?(?:\.\d+)?)|(?:{num} ?(?:m|min|mins|minutes?)(?: (?:and )?{num}(?: ?(?:s|secs?|seconds?))?)?)|(?:{num} ?(?:s|secs?|seconds?)))",
         examples=["play from 1:30", "play from 30 seconds", "play from two minutes 10"])
def _play_from(ctx, when):
    secs = parse_when(when)
    if secs is None:
        raise SkillError(f"I did not understand the time {when!r}")
    return play(ctx, from_seconds=secs)


@command("navplus_play_in_out",
         r"play (?:the )?(?:in to out|in out|in-out|in and out|marked (?:range|section|part)|range between (?:my )?in and out)",
         r"play (?:from )?(?:the )?in point(?: to (?:the )?out point)?",
         examples=["play in to out", "play the marked range", "play from the in point"])
def _play_in_out(ctx):
    return play(ctx, in_to_out=True)


@command("navplus_play_clip",
         r"play (?:this|the selected|the current|the) clip",
         r"play from the start of (?:this|the selected|the current) clip",
         examples=["play this clip", "play the selected clip"])
def _play_clip(ctx):
    return play_clip(ctx)


@command("navplus_play_speed",
         r"play (?:the (?:sequence|timeline) )?at (?P<speed>{num}) ?(?:x|times)(?: speed)?",
         r"play (?:the (?:sequence|timeline) )?at (?P<word>half|double|quarter) speed",
         r"play (?:the (?:sequence|timeline|playback) )?(?P<rev>in reverse|backwards?)",
         examples=["play at 2x", "play at half speed", "play the sequence backwards", "play in reverse"])
def _play_speed(ctx, speed=None, word=None, rev=None):
    s = -1.0 if rev else {"half": 0.5, "double": 2.0, "quarter": 0.25}.get(word) or num(speed, 1.0)
    return play(ctx, speed=s)


@command("navplus_pause",
         r"(?:pause|pause playback|pause it|pause the (?:video|timeline|playback)|stop (?:the )?(?:playback|playing|video|timeline)|stop it playing|stop playing)",
         examples=["pause", "stop playback", "stop playing", "pause the video"])
def _pause(ctx):
    return pause(ctx)


@command("navplus_stop_return",
         r"(?:stop|pause)(?: playing| playback)? and (?:go |jump )?back(?: to (?:where i (?:started|was)|the start|where it started))?",
         r"(?:stop|pause)(?: playing| playback)? and return(?: to (?:where i (?:started|was)|the start))?",
         examples=["stop and go back", "pause and return to where I started", "stop playback and go back to where i was"])
def _stop_return(ctx):
    return pause(ctx, return_to_start=True)


@command("navplus_zoom_fit",
         r"zoom (?:the )?(?:timeline|sequence) (?:to )?fit",
         r"(?:zoom to fit|fit) (?:the )?(?:whole |entire |full )?(?:timeline|sequence)(?: (?:to|in) (?:the )?(?:window|panel|screen))?",
         r"(?:show|see) (?:me )?(?:the )?(?:whole|entire|full) (?:timeline|sequence|edit)",
         r"zoom out to (?:see|show) (?:everything|the whole (?:timeline|sequence|edit))",
         examples=["zoom the timeline to fit", "fit the timeline", "show me the whole timeline", "zoom out to see everything"])
def _zoom_fit(ctx):
    return zoom_timeline(ctx, "fit")


@command("navplus_zoom_selection",
         r"zoom (?:the )?timeline (?:to|on|in on) (?:the )?(?:selection|selected clips?)",
         r"zoom to (?:the )?selection",
         examples=["zoom the timeline to the selection", "zoom to selection"])
def _zoom_sel(ctx):
    return zoom_timeline(ctx, "selection")


@command("navplus_zoom_step",
         r"zoom (?P<way>in|out) (?:on )?(?:the )?timeline(?: (?P<n>{num}) times?)?",
         examples=["zoom in the timeline", "zoom out on the timeline two times"])
def _zoom_step(ctx, way, n=None):
    return zoom_timeline(ctx, way, int(num(n, 1)))


# ================================================================ tools the AI can call

@tool("navplus_go",
      "Move the playhead somewhere that is not a plain cut/marker: the next/previous gap (optionally on one track), the "
      "next/previous clip with a label colour, a spot where something is said (transcript search), back to where it was "
      "before the last jump, forward again, or a remembered spot. Verified by Premiere's read-back.",
      {"to": "gap|label|said|back|forward|spot",
       "direction": "next|previous|first|last (gap: next|previous; said also accepts a number like 3 for the 3rd match)",
       "track": "gap only, optional: like V1 or A2",
       "edge": "gap only: start (default) or end of the gap",
       "label": "label only: colour like blue, mango, red, or 0-15",
       "words": "said only: the words to find (omit to repeat the last search)",
       "preroll": "said only, optional seconds to land before the words",
       "name": "spot only: the remembered spot's name"},
      keywords=["go to", "jump", "next gap", "label colour", "where I say", "transcript", "back to where I was", "navigate", "bookmark"])
def navplus_go(ctx, to="gap", direction="next", track=None, edge="start", label=None, words=None, preroll=0.0, name=None):
    to = str(to or "gap").lower()
    if to == "gap":
        return go_gap(ctx, direction, track, str(edge or "start").lower())
    if to == "label":
        if not label:
            raise SkillError("which label colour? (blue, green, mango, ...)")
        return go_label(ctx, label, direction)
    if to in ("said", "word", "words", "transcript"):
        return go_said(ctx, words, str(direction or "next"), float(preroll or 0))
    if to == "back":
        return go_back(ctx)
    if to == "forward":
        return go_forward(ctx)
    if to in ("spot", "bookmark"):
        return recall_spot(ctx, name)
    raise SkillError("to must be gap, label, said, back, forward or spot")


@tool("navplus_find_said",
      "List where words are spoken in the timeline's audio (local transcript, mapped to timeline time) without moving "
      "the playhead: how many times and at which timecodes.",
      {"words": "the words or phrase to look for"},
      keywords=["how many times", "where do I say", "search transcript", "find word", "mentions"])
def navplus_find_said(ctx, words):
    return list_said(ctx, words)


@tool("navplus_spots",
      "Remember the playhead position under a name, list the remembered spots, or forget them (kept while Nimbus runs).",
      {"action": "remember|list|clear", "name": "remember only: optional name like intro"},
      keywords=["bookmark", "remember", "spot", "save position"])
def navplus_spots(ctx, action="list", name=None):
    action = str(action or "list").lower()
    if action == "remember":
        return remember_spot(ctx, name)
    if action == "clear":
        _, seq, _ = _head(ctx)
        n = len(MEMORY.spots.pop(seq, {}))
        return f"Forgot {n} spot{'s' if n != 1 else ''}"
    return list_spots(ctx)


@tool("navplus_transport",
      "Play or pause the sequence in Premiere and check that the playhead really moved or stopped. Does not change the "
      "timeline.",
      {"action": "play|pause|play_from_start|play_in_out|play_clip|stop_and_return",
       "from_seconds": "play only, optional: start playing from this time",
       "speed": "play only, optional: 1 normal, 0.5 half, 2 double, -1 reverse"},
      keywords=["play", "pause", "stop playback", "preview", "playback", "reverse"])
def navplus_transport(ctx, action="play", from_seconds=None, speed=1.0):
    action = str(action or "play").lower()
    if action == "play":
        fs = None if from_seconds in (None, "") else float(from_seconds)
        return play(ctx, from_seconds=fs, speed=float(speed or 1.0))
    if action == "play_from_start":
        return play(ctx, from_seconds=0.0, speed=float(speed or 1.0))
    if action == "play_in_out":
        return play(ctx, in_to_out=True)
    if action == "play_clip":
        return play_clip(ctx)
    if action in ("pause", "stop"):
        return pause(ctx)
    if action == "stop_and_return":
        return pause(ctx, return_to_start=True)
    raise SkillError("action must be play, pause, play_from_start, play_in_out, play_clip or stop_and_return")


@tool("navplus_timeline_zoom",
      "Zoom the timeline view (not clip scale): fit the whole sequence in the window, zoom to the selection, or zoom in/out. "
      "Premiere cannot report the zoom back, so the result says the request was sent.",
      {"mode": "fit|selection|in|out", "times": "in/out only: how many steps (default 1, max 8)"},
      keywords=["zoom timeline", "fit timeline", "show whole sequence", "zoom out timeline"])
def navplus_timeline_zoom(ctx, mode="fit", times=1):
    return zoom_timeline(ctx, mode, int(num(times, 1) or 1))
