"""Markers pro: coloured, chapter and comment markers; list, rename, recolour and delete them; chapters from the
transcript; YouTube chapter text.

Premiere work is three ExtendScript functions in host/nimbus/markers.jsx (list, add, edit), each one bridge call.
Everything that decides something (which marker, where the chapters go, how the YouTube text looks) is plain Python
below, so it is tested without Premiere.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess

from .core import COMMANDS, NeedsApproval, SkillError, command, num, tool

# Premiere's marker colour indexes.
COLORS = {"green": 0, "red": 1, "purple": 2, "orange": 3, "yellow": 4, "white": 5, "blue": 6, "cyan": 7,
          "violet": 2, "teal": 7, "light blue": 7}
COLOR_NAMES = ["green", "red", "purple", "orange", "yellow", "white", "blue", "cyan"]
COLOR_RX = r"(?:green|red|purple|orange|yellow|white|blue|cyan)"
KINDS = {"comment": "comment", "comments": "comment", "note": "comment", "notes": "comment",
         "chapter": "chapter", "chapters": "chapter", "segmentation": "segmentation", "segment": "segmentation",
         "weblink": "weblink", "web link": "weblink", "link": "weblink", "cue": "cue"}
CHAPTER_COLOR = 6          # chapters are blue so they stand apart from comments
DEFAULT_COLOR = 0
FALLBACK_NOTE = "Chapter marker"   # comment text we leave when this Premiere cannot set the marker type


# ================================================================ small pure helpers

def parse_color(v) -> int | None:
    """'red', 'Red marker', 1, '1' -> index; None -> None. Raises SkillError for anything else."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)) or re.fullmatch(r"\d+", str(v).strip()):
        i = int(v)
        if 0 <= i <= 7:
            return i
        raise SkillError("marker colours are green, red, purple, orange, yellow, white, blue and cyan")
    t = re.sub(r"\s*markers?$", "", str(v).strip().lower())
    if t in COLORS:
        return COLORS[t]
    raise SkillError(f"{v!r} is not a marker colour; use green, red, purple, orange, yellow, white, blue or cyan")


def color_name(i: int) -> str:
    return COLOR_NAMES[i] if isinstance(i, int) and 0 <= i < len(COLOR_NAMES) else "unknown colour"


def parse_kind(v) -> str | None:
    if v is None or v == "":
        return None
    k = KINDS.get(str(v).strip().lower())
    if not k:
        raise SkillError(f"marker kind {v!r}: use comment, chapter, segmentation or weblink")
    return k


def parse_time(v, default: float | None = None) -> float:
    """Seconds, '1:30', '2m5s'. None -> default (raises when there is none)."""
    if v is None or v == "":
        if default is None:
            raise SkillError("which time?")
        return float(default)
    import video
    try:
        return float(video.seconds(v))
    except video.VideoError as e:
        raise SkillError(str(e)) from e


def fmt(s: float) -> str:
    import video
    return video.fmt_time(s)


def is_chapter(m: dict) -> bool:
    """A chapter marker: Premiere says so, or it carries our fallback note (older Premiere cannot set the type)."""
    return m.get("type") == "chapter" or str(m.get("comment", "")).startswith(FALLBACK_NOTE)


def describe(m: dict) -> str:
    bits = [fmt(m["start"])]
    if m.get("duration", 0) > 0:
        bits[0] += "–" + fmt(m["end"])
    label = m.get("name") or "(no name)"
    extra = [color_name(m.get("color", -1))] if m.get("color", -1) >= 0 else []
    if is_chapter(m):
        extra.append("chapter")
    return f"{bits[0]} {label}" + (f" [{', '.join(extra)}]" if extra else "")


def select_markers(markers: list[dict], which, playhead: float = 0.0, fps: float = 30.0) -> list[dict]:
    """Pick markers from a listing (each has index, name, start, end, color, type, comment).
    which: None/'here' (under or nearest the playhead, within 1 s), 'all', a number or '#3' (3rd by time),
    a colour name, 'chapters'/'comments', or part of a marker's name."""
    ms = sorted(markers, key=lambda m: (m["start"], m["index"]))
    w = "" if which is None else str(which).strip().lower()
    if w in ("", "here", "playhead", "at playhead", "at the playhead", "current", "this", "this one"):
        tol = 0.5 / fps
        under = [m for m in ms if m["start"] - tol <= playhead <= max(m["end"], m["start"]) + tol]
        if under:
            return [min(under, key=lambda m: abs(m["start"] - playhead))]
        near = [m for m in ms if abs(m["start"] - playhead) <= 1.0]
        return [min(near, key=lambda m: abs(m["start"] - playhead))] if near else []
    if w in ("all", "everything", "every marker", "all markers"):
        return ms
    m = re.fullmatch(r"(?:marker\s*)?#?(\d+)", w)
    if m:
        n = int(m.group(1))
        return [ms[n - 1]] if 1 <= n <= len(ms) else []
    cw = re.sub(r"\s*markers?$", "", w)
    if cw in COLORS:
        return [x for x in ms if x.get("color") == COLORS[cw]]
    kind = KINDS.get(cw)
    if kind:
        return [x for x in ms if (is_chapter(x) if kind == "chapter" else x.get("type") == kind)]
    exact = [x for x in ms if x.get("name", "").strip().lower() == w]
    return exact or [x for x in ms if w in x.get("name", "").lower() or w in x.get("comment", "").lower()]


# ================================================================ YouTube chapters

def chapter_entries(markers: list[dict]) -> tuple[list[dict], list[str]]:
    """The markers that become chapters: chapter-type ones, else every named marker (said in the notes)."""
    ms = sorted(markers, key=lambda m: m["start"])
    chosen = [m for m in ms if is_chapter(m)]
    notes = []
    if not chosen:
        chosen = [m for m in ms if m.get("name", "").strip()] or ms
        if chosen:
            notes.append("There are no chapter markers, so I used all %d markers." % len(chosen))
    return chosen, notes


def youtube_chapters(markers: list[dict], min_gap: float = 10.0, first_title: str = "Intro") -> tuple[str, list[str]]:
    """YouTube chapter text ('00:00 Intro' first, one line per chapter) and warnings about YouTube's rules:
    the list must start at 0:00, have 3 or more chapters, and each must be at least 10 s long."""
    chosen, notes = chapter_entries(markers)
    entries: list[tuple[float, str]] = []
    for i, m in enumerate(chosen):
        title = re.sub(r"\s+", " ", m.get("name", "") or "").strip() or f"Chapter {i + 1}"
        entries.append((max(0.0, m["start"]), title))
    if not entries:
        raise SkillError("there are no markers to make chapters from")
    if entries[0][0] > 0.5:
        entries.insert(0, (0.0, first_title))
        notes.append(f"YouTube needs a chapter at 00:00, so I added “{first_title}”.")
    else:
        entries[0] = (0.0, entries[0][1])
    kept: list[tuple[float, str]] = []
    for t, title in entries:
        if kept and int(t) - int(kept[-1][0]) < min_gap:
            notes.append(f"Left out “{title}” at {fmt(t)}: it is under {int(min_gap)} s after the previous chapter.")
            continue
        kept.append((t, title))
    if len(kept) < 3:
        notes.append("YouTube only shows chapters when there are at least 3.")
    hours = kept[-1][0] >= 3600
    lines = []
    for t, title in kept:
        s = int(t + 1e-6)
        h, rem = divmod(s, 3600)
        mm, ss = divmod(rem, 60)
        lines.append((f"{h}:{mm:02d}:{ss:02d}" if hours else f"{mm + h * 60:02d}:{ss:02d}") + " " + title)
    return "\n".join(lines), notes


def _clipboard(text: str) -> bool:
    """Best effort copy to the clipboard; True only when a tool ran and succeeded."""
    if os.name == "nt":  # clip.exe would garble anything non-ASCII: use the Unicode clipboard
        try:
            import winsys
            winsys.clipboard_set(text)
            return True
        except Exception:  # noqa: BLE001
            pass
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-ib"], ["pbcopy"], ["clip"]):
        if shutil.which(cmd[0]):
            try:
                return subprocess.run(cmd, input=text.encode("utf-8"), timeout=5, capture_output=True).returncode == 0
            except (OSError, subprocess.SubprocessError):
                continue
    return False


# ================================================================ chapters from speech

STOP = set("""the and for are but not you all can had her was one our out has his how its may new now old see two way who did
get let put say she too use that this with have from they will would there their what about which when your said each
them then than into just like some very really yeah okay well also here been were more only over such even much many
because could should going gonna want thing things kind lot got dont doesnt didnt cant its thats youre ive im ill weve
theyre then now um uh oh yes actually basically right""".split())
STRONG_CUES = ("next", "moving on", "finally", "lastly", "chapter", "part", "step", "first", "second", "third", "let's",
               "lets", "so let's", "now let's", "in this video", "welcome", "today we", "the next", "number")
WEAK_CUES = ("so", "now", "okay", "alright", "all right", "anyway", "okay so", "right so", "and now")


def _tokens(text: str) -> list[str]:
    out = []
    for t in re.findall(r"[a-z][a-z']+", text.lower()):
        t = t.replace("'", "")
        if len(t) > 2 and t not in STOP:
            out.append(t[:-1] if t.endswith("s") and len(t) > 4 else t)
    return out


def sentences(words: list[dict], gap: float = 0.8, max_words: int = 40) -> list[dict]:
    """Group words into sentences at pauses, sentence-ending punctuation, or after max_words."""
    out, cur = [], []

    def flush():
        if cur:
            txt = " ".join(w["w"] for w in cur)
            out.append({"s": cur[0]["s"], "e": cur[-1]["e"], "text": txt, "tok": _tokens(txt)})
            cur.clear()

    for w in words:
        if cur and (w["s"] - cur[-1]["e"] > gap or re.search(r"[.?!]$", cur[-1]["w"]) or len(cur) >= max_words):
            flush()
        cur.append(w)
    flush()
    for i, s in enumerate(out):
        s["gap"] = s["s"] - out[i - 1]["e"] if i else 0.0
    return out


def _cosine_distance(a: list[str], b: list[str]) -> float:
    if not a or not b:
        return 0.0
    ca: dict[str, int] = {}
    cb: dict[str, int] = {}
    for t in a:
        ca[t] = ca.get(t, 0) + 1
    for t in b:
        cb[t] = cb.get(t, 0) + 1
    dot = sum(v * cb.get(k, 0) for k, v in ca.items())
    na = math.sqrt(sum(v * v for v in ca.values()))
    nb = math.sqrt(sum(v * v for v in cb.values()))
    return 1.0 - dot / (na * nb) if na and nb else 0.0


def _cue_weight(text: str) -> float:
    t = text.lower().strip()
    head = " ".join(re.findall(r"[a-z']+", t)[:3])
    for c in sorted(STRONG_CUES, key=len, reverse=True):
        if head == c or head.startswith(c + " "):
            return 1.0
    for c in sorted(WEAK_CUES, key=len, reverse=True):
        if head == c or head.startswith(c + " "):
            return 0.5
    return 0.0


def boundary_scores(sents: list[dict]) -> list[float]:
    """For each sentence i (0 is the start): how likely a new topic begins there, 0..~2.1.
    Vocabulary change between the sentences before and after, plus the pause before it, plus phrases like 'next'."""
    k = max(3, min(8, len(sents) // 20 + 3))
    scores = [0.0]
    for i in range(1, len(sents)):
        left = [t for s in sents[max(0, i - k):i] for t in s["tok"]]
        right = [t for s in sents[i:i + k] for t in s["tok"]]
        lex = _cosine_distance(left, right)
        pause = min(sents[i]["gap"] / 2.0, 1.0)
        scores.append(lex + 0.6 * pause + 0.5 * _cue_weight(sents[i]["text"]))
    return scores


def pick_boundaries(sents: list[dict], scores: list[float], total: float, count: int | None, min_len: float,
                    threshold: float = 0.45) -> list[int]:
    """Sentence indexes where chapters 2..n start. count None: as many clear topic changes as fit; else exactly
    count-1 where room allows. Chapters are never closer than min_len to each other, the start or the end."""
    cand = sorted((i for i in range(1, len(sents)) if min_len <= sents[i]["s"] <= total - min_len),
                  key=lambda i: -scores[i])
    chosen: list[int] = []
    want = (count - 1) if count else 999
    for i in cand:
        if len(chosen) >= want:
            break
        if count is None and scores[i] < threshold:
            break
        if all(abs(sents[i]["s"] - sents[j]["s"]) >= min_len for j in chosen):
            chosen.append(i)
    return sorted(chosen)


def _split_longest(sents: list[dict], chosen: list[int], total: float, min_len: float) -> int | None:
    """One more boundary: the sentence start nearest the middle of the longest chapter that can still be split."""
    marks = [0.0] + [sents[i]["s"] for i in chosen] + [total]
    for a, b in sorted(zip(marks, marks[1:]), key=lambda p: p[0] - p[1]):
        if b - a < 2 * min_len:
            break
        mid = (a + b) / 2
        c = [i for i in range(1, len(sents)) if a + min_len <= sents[i]["s"] <= b - min_len and i not in chosen]
        if c:
            return min(c, key=lambda i: abs(sents[i]["s"] - mid))
    return None


def keyword_title(sents: list[dict], chosen: list[int], idx: int, used: set[str]) -> str:
    """A short title for chapter idx: the 2-3 words most special to that stretch of speech."""
    bounds = [0] + chosen + [len(sents)]
    segs = [[t for s in sents[a:b] for t in s["tok"]] for a, b in zip(bounds, bounds[1:])]
    seg = segs[idx]
    if not seg:
        return f"Part {idx + 1}"
    n = len(segs)
    scored = {}
    for t in set(seg):
        df = sum(1 for g in segs if t in g)
        scored[t] = seg.count(t) * math.log(1 + n / df) + (0.01 if t not in used else -0.5)
    top = sorted(scored, key=lambda t: (-scored[t], seg.index(t)))[:3]
    top = sorted(top, key=seg.index)
    used.update(top)
    return " ".join(w.capitalize() for w in top) or f"Part {idx + 1}"


def plan_chapters(words: list[dict], total: float, count: int | None = None, titles: list[str] | None = None,
                  lead: float = 0.3) -> tuple[list[dict], list[str]]:
    """Chapters [{time, title}] (first at 0) from timeline-time words. titles: the AI's names, in order; then the
    number of chapters is len(titles) and only the times are found here. Returns (chapters, notes)."""
    if total < 30:
        raise SkillError("the sequence is under 30 seconds: too short for chapters")
    sents = sentences(words)
    if len(sents) < 3:
        raise SkillError("I could not find enough speech to place chapters; give me the times and titles instead")
    titles = [t.strip() for t in (titles or []) if str(t).strip()]
    if titles:
        count = len(titles)
    if count is None:
        count = max(3, min(10, round(total / 150)))
        auto = True
    else:
        auto = False
        count = max(2, min(count, 30))
    min_len = max(8.0, total / (3 * count)) if titles else max(15.0 if not auto else 20.0, total / (2 * count))
    chosen = pick_boundaries(sents, boundary_scores(sents), total, None if auto and not titles else count, min_len)
    notes = []
    while titles and len(chosen) < count - 1:
        extra = _split_longest(sents, chosen, total, min_len / 2)
        if extra is None:
            break
        chosen = sorted(chosen + [extra])
    if titles and len(chosen) < count - 1:
        notes.append(f"Only found room for {len(chosen) + 1} of the {count} chapters.")
        titles = titles[:len(chosen) + 1]
    out = [{"time": 0.0, "title": ""}]
    prev = 0.0
    for i in chosen:
        t = max(prev + 1.0, sents[i]["s"] - lead)
        out.append({"time": t, "title": ""})
        prev = t
    used: set[str] = set()
    for n, ch in enumerate(out):
        if titles:
            ch["title"] = titles[n]
        elif n == 0:
            ch["title"] = "Intro"
        else:
            ch["title"] = keyword_title(sents, chosen, n, used)
    if auto and len(out) < 3:
        notes.append("The talk has few clear topic changes, so there are only %d chapters." % len(out))
    return out, notes


def map_words(tl: dict, words_by_path: dict[str, list[dict]]) -> list[dict]:
    """Source-time transcripts -> timeline-time words, using each clip's in/out, position and speed.
    Audio tracks go first, then video; a stretch already covered by an earlier clip is not counted twice
    (the video half of a linked clip, or the same source on two tracks)."""
    rows: list[dict] = []
    covered: list[tuple[float, float]] = []
    for kind in ("audio", "video"):
        for tr in tl["tracks"].get(kind, []):
            if tr.get("muted"):
                continue
            mine: list[tuple[float, float]] = []
            for c in tr["clips"]:
                ws = words_by_path.get(c.get("mediaPath") or "")
                if not ws or not c.get("enabled", True):
                    continue
                start, end = float(c["start"]), float(c["end"])
                mine.append((start, end))
                speed = abs(float(c.get("speed") or 1.0)) or 1.0
                i0, i1 = float(c.get("inPoint", 0.0)), float(c.get("outPoint", 0.0))
                for w in ws:
                    if w["e"] <= i0 or w["s"] >= i1:
                        continue
                    s = start + (max(w["s"], i0) - i0) / speed
                    e = min(end, start + (min(w["e"], i1) - i0) / speed)
                    mid = (s + e) / 2
                    if any(a <= mid < b for a, b in covered):
                        continue
                    rows.append({"w": w["w"], "s": s, "e": e})
            covered.extend(mine)
    rows.sort(key=lambda w: w["s"])
    return rows


# ================================================================ talking to Premiere

def _listing(ctx) -> dict:
    d = ctx.pp("nimbusMarkersList", {})
    d["markers"] = sorted(d.get("markers", []), key=lambda m: (m["start"], m["index"]))
    return d


def _chapter_note(ctx, where: list[tuple[int, float]]) -> None:
    """This Premiere would not switch the marker type: tag the markers with a note so we still know they are chapters."""
    ctx.change("nimbusMarkersEdit", {"targets": [{"index": i, "start": s} for i, s in where], "set": {"comment": FALLBACK_NOTE}},
        undo_steps=len(where))


def _add(ctx, items: list[dict], label: str) -> dict:
    """Add markers in one call and verify them. items: {time, name, comment, color, kind, duration}."""
    rows = []
    for it in items:
        kind = it.get("kind") or "comment"
        color = it.get("color")
        rows.append({"time": ctx.snap(max(0.0, float(it["time"]))), "name": it.get("name") or "",
                     "comment": it.get("comment") or "", "kind": kind,
                     "color": color if color is not None else (CHAPTER_COLOR if kind == "chapter" else DEFAULT_COLOR),
                     "duration": ctx.snap(float(it.get("duration") or 0))})
    with ctx.group(label):
        r = ctx.change("nimbusMarkersAdd", {"markers": rows}, undo_steps=len(rows))
        results = r.get("results", [])
        bad = [x for x in results if not x.get("ok")]
        if bad or not r.get("verified"):
            why = "; ".join(x.get("error") or "Premiere's readback differed" for x in bad) or "the marker count differed"
            raise SkillError(f"Added {r.get('created', 0)} of {len(rows)} markers and could not confirm all: {why}")
        loose = [row for row, x in zip(rows, results) if x.get("kindOk") is False and row["kind"] == "chapter"]
        if loose:
            listing = _listing(ctx)
            where = [(m["index"], m["start"]) for m in listing["markers"]
                     if any(abs(m["start"] - row["time"]) < 0.05 and m["name"] == row["name"] and not m.get("comment") for row in loose)]
            if where:
                _chapter_note(ctx, where)
            r["typeFallback"] = True
        elif any(x.get("kindOk") is False for x in results):
            raise SkillError("This version of Premiere would not set that marker kind; the markers were added as comments")
        if getattr(ctx, "_depth", 0) == 1 and ctx.inverse is None:     # this group is only the markers: they undo themselves (no Ctrl+Z, which may hit an older edit)
            ctx.inverse = {"kind": "markers", "items": [{"time": row["time"], "name": row["name"]} for row in rows]}
    r["rows"] = rows
    return r


def _edit(ctx, targets: list[dict], label: str, set_: dict | None = None, remove: bool = False) -> dict:
    payload = {"targets": [{"index": m["index"], "start": m["start"]} for m in targets], "remove": remove}
    if set_:
        payload["set"] = set_
    with ctx.group(label):
        r = ctx.change("nimbusMarkersEdit", payload, undo_steps=len(targets))
        if not r.get("verified"):
            errs = "; ".join(x.get("error") for x in r.get("results", []) if x.get("error"))
            done = r.get("removed") if remove else sum(1 for x in r.get("results", []) if x.get("ok"))
            raise SkillError(f"{label}: only {done or 0} of {len(targets)} changed" + (f" ({errs})" if errs else ""))
        stuck = [(t["index"], t["start"]) for t, x in zip(targets, r.get("results", [])) if x.get("kindOk") is False]
        if stuck and (set_ or {}).get("kind") == "chapter":
            _chapter_note(ctx, stuck)
            r["typeFallback"] = True
        elif stuck:
            raise SkillError("This version of Premiere would not change that marker kind")
    return r


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _words_for_timeline(ctx, tl: dict) -> tuple[list[dict], list[str]]:
    """Transcribe every source on the timeline once (cached by video.py) and map the words onto timeline time."""
    import video
    paths: list[str] = []
    for kind in ("audio", "video"):
        for tr in tl["tracks"].get(kind, []):
            if tr.get("muted"):
                continue
            for c in tr["clips"]:
                p = c.get("mediaPath")
                if p and c.get("enabled", True) and p not in paths and os.path.isfile(p):
                    paths.append(p)
    if not paths:
        raise SkillError("the timeline has no media files I can listen to")
    by_path: dict[str, list[dict]] = {}
    skipped: list[str] = []
    for n, p in enumerate(paths, 1):
        ctx.progress(f"Listening to {os.path.basename(p)} ({n}/{len(paths)})…")
        try:
            by_path[p] = _transcribe(p, progress=ctx.progress, stopped=ctx.stopped)
        except video.VideoError as e:
            if str(e) == "stopped":
                raise SkillError("stopped") from e
            skipped.append(f"{os.path.basename(p)}: {e}")
    return map_words(tl, by_path), skipped


def _transcribe(path: str, progress=None, stopped=None) -> list[dict]:
    import video
    return video.transcribe(path, progress=progress, stopped=stopped)


# ================================================================ operations (shared by commands and tools)

def _when(ctx, time) -> float:
    return ctx.playhead() if time in (None, "", "here", "playhead", "now") else parse_time(time)


def add_marker(ctx, time=None, name: str = "", comment: str = "", color=None, kind=None, duration=None) -> str:
    k = parse_kind(kind) or "comment"
    d = parse_time(duration, 0.0) if duration not in (None, "") else 0.0
    r = _add(ctx, [{"time": _when(ctx, time), "name": name, "comment": comment, "color": parse_color(color),
                    "kind": k, "duration": d}], f"Add {k} marker")
    row = r["rows"][0]
    span = f" for {row['duration']:g} s" if row["duration"] > 0 else ""
    what = f"{color_name(row['color'])} {'chapter marker' if k == 'chapter' else 'marker'}"
    return f"Added {what}{' “' + name + '”' if name else ''} at {fmt(row['time'])}{span}"


def add_many(ctx, markers: list[dict]) -> str:
    if not markers:
        raise SkillError("no markers given")
    items = []
    for m in markers:
        items.append({"time": _when(ctx, m.get("time")),
                      "name": m.get("name", ""), "comment": m.get("comment", ""), "color": parse_color(m.get("color")),
                      "kind": parse_kind(m.get("kind")) or "comment",
                      "duration": parse_time(m.get("duration"), 0.0) if m.get("duration") not in (None, "") else 0.0})
    items.sort(key=lambda i: i["time"])
    r = _add(ctx, items, f"Add {len(items)} markers")
    return f"Added {_plural(len(r['rows']), 'marker')} from {fmt(r['rows'][0]['time'])} to {fmt(r['rows'][-1]['time'])}"


def list_markers(ctx, which=None, limit: int = 40) -> dict:
    d = _listing(ctx)
    ms = d["markers"]
    if which not in (None, "", "all"):
        ms = select_markers(ms, which, ctx.playhead(), d.get("fps", 30))
    lines = [f"{i}. {describe(m)}" for i, m in enumerate(ms[:limit], 1)]
    return {"count": len(ms), "total": len(d["markers"]), "markers": lines + ([f"… {len(ms) - limit} more"] if len(ms) > limit else [])}


def _list_text(ctx, which=None) -> str:
    r = list_markers(ctx, which, limit=12)
    if not r["total"]:
        return "No markers on this sequence"
    if not r["count"]:
        return f"No markers match; the sequence has {_plural(r['total'], 'marker')}"
    return f"{_plural(r['count'], 'marker')}: " + "; ".join(r["markers"])


def delete_markers(ctx, which=None) -> str:
    d = _listing(ctx)
    picked = select_markers(d["markers"], which, ctx.playhead(), d.get("fps", 30))
    if not picked:
        raise SkillError("no marker matches that" if which not in (None, "", "here") else "no marker at the playhead")
    if len(picked) > 3 and not ctx.approved:
        raise NeedsApproval(f"Delete {len(picked)} markers?", [describe(m) for m in picked[:15]])
    _edit(ctx, picked, "Delete markers", remove=True)
    if len(picked) == 1:
        return f"Deleted marker {describe(picked[0])}"
    return f"Deleted {len(picked)} markers"


def update_markers(ctx, which=None, name=None, comment=None, color=None, kind=None) -> str:
    c, k = parse_color(color), parse_kind(kind)
    if name is None and comment is None and c is None and k is None:
        raise SkillError("nothing to change: give a new name, comment, colour or kind")
    d = _listing(ctx)
    picked = select_markers(d["markers"], which, ctx.playhead(), d.get("fps", 30))
    if not picked:
        raise SkillError("no marker matches that" if which not in (None, "", "here") else "no marker at the playhead")
    if len(picked) > 1 and name is not None:
        raise SkillError(f"{len(picked)} markers match; a name can only go on one marker. Say which one")
    if len(picked) > 10 and not ctx.approved:
        raise NeedsApproval(f"Change {len(picked)} markers?", [describe(m) for m in picked[:15]])
    s = {}
    if name is not None:
        s["name"] = name
    if comment is not None:
        s["comment"] = comment
    if c is not None:
        s["color"] = c
    if k is not None:
        s["kind"] = k
    _edit(ctx, picked, "Edit markers", set_=s)
    bits = ([f"renamed to “{name}”"] if name is not None else []) + ([f"now {color_name(c)}"] if c is not None else []) \
        + ([f"now a {k} marker"] if k else []) + (["comment updated"] if comment is not None else [])
    who = f"marker {describe(picked[0])}" if len(picked) == 1 else _plural(len(picked), "marker")
    return f"{who}: {', '.join(bits)}".replace("marker marker", "marker")


def goto_marker(ctx, direction: str, color=None) -> str:
    d = _listing(ctx)
    c = parse_color(color)
    ms = [m for m in d["markers"] if c is None or m["color"] == c]
    if not ms:
        raise SkillError(f"no {color_name(c) + ' ' if c is not None else ''}markers")
    ph = ctx.playhead()
    eps = 0.5 / d.get("fps", 30)
    if direction in ("next", "after"):
        cand = [m for m in ms if m["start"] > ph + eps]
        pick = cand[0] if cand else None
    elif direction in ("previous", "prev", "before"):
        cand = [m for m in ms if m["start"] < ph - eps]
        pick = cand[-1] if cand else None
    else:
        pick = ms[0] if direction == "first" else ms[-1]
    if not pick:
        raise SkillError(f"no {direction} {color_name(c) + ' ' if c is not None else ''}marker")
    ctx.pp("setPlayheadPosition", {"seconds": pick["start"]})
    ctx.stale()
    return f"Went to {describe(pick)}"


def chapters_from_markers(ctx, color=None) -> str:
    """Turn existing markers (all, or one colour) into chapter markers."""
    d = _listing(ctx)
    c = parse_color(color)
    picked = [m for m in d["markers"] if (c is None or m["color"] == c) and not is_chapter(m)]
    if not picked:
        raise SkillError("those markers are already chapters" if d["markers"] else "there are no markers")
    if len(picked) > 10 and not ctx.approved:
        raise NeedsApproval(f"Turn {len(picked)} markers into chapter markers?", [describe(m) for m in picked[:15]])
    _edit(ctx, picked, "Markers to chapters", set_={"kind": "chapter"})
    return f"Turned {_plural(len(picked), 'marker')} into chapter markers"


def markers_at_cuts(ctx, color=None) -> str:
    tl = ctx.timeline()
    cuts = sorted({round(c["start"], 4) for t in tl["tracks"]["video"] for c in t["clips"] if c["start"] > 0.01})
    if not cuts:
        raise SkillError("there are no cuts on the video tracks")
    d = _listing(ctx)
    eps = 1.0 / ctx.fps
    have = [m["start"] for m in d["markers"]]
    cuts = [t for t in cuts if not any(abs(t - h) < eps for h in have)]
    if not cuts:
        raise SkillError("every cut already has a marker")
    if len(cuts) > 40 and not ctx.approved:
        raise NeedsApproval(f"Add {len(cuts)} markers, one at every cut?", [f"first at {fmt(cuts[0])}, last at {fmt(cuts[-1])}"])
    c = parse_color(color)
    items = [{"time": t, "name": f"Cut {i}", "color": 4 if c is None else c, "kind": "comment"} for i, t in enumerate(cuts, 1)]
    _add(ctx, items, "Markers at cuts")
    return f"Added {_plural(len(items), 'marker')}, one at every cut"


def chapters_auto(ctx, count=None, titles=None, chapters=None) -> str:
    """Chapter markers: exact times and titles if given, else from the speech on the timeline."""
    notes: list[str] = []
    if chapters:
        plan = []
        for i, c in enumerate(chapters):
            plan.append({"time": parse_time(c.get("time")), "title": str(c.get("title") or f"Chapter {i + 1}")})
        plan.sort(key=lambda c: c["time"])
    else:
        tl = ctx.timeline()
        words, skipped = _words_for_timeline(ctx, tl)
        if not words:
            raise SkillError("nobody speaks on this timeline, so I have nothing to base chapters on")
        n = int(num(count)) if count not in (None, "") else None
        plan, notes = plan_chapters(words, float(tl["seconds"]), n, list(titles) if titles else None)
        if skipped:
            notes.append("Skipped " + "; ".join(skipped))
    old = [m for m in _listing(ctx)["markers"] if is_chapter(m)]
    if old and not ctx.approved:
        raise NeedsApproval(f"Replace {_plural(len(old), 'existing chapter marker')} with {len(plan)} new ones?",
                            [describe(m) for m in old[:12]])
    with ctx.group("Chapter markers"):
        if old:
            _edit(ctx, old, "Remove old chapters", remove=True)
        _add(ctx, [{"time": c["time"], "name": c["title"], "color": CHAPTER_COLOR, "kind": "chapter"} for c in plan],
             "Add chapters")
    shown = "; ".join(f"{fmt(c['time'])} {c['title']}" for c in plan[:10]) + ("…" if len(plan) > 10 else "")
    return f"Added {_plural(len(plan), 'chapter marker')}: {shown}" + (" " + " ".join(notes) if notes else "")


def export_youtube(ctx, path: str | None = None) -> str:
    d = _listing(ctx)
    if not d["markers"]:
        raise SkillError("there are no markers on this sequence")
    text, notes = youtube_chapters(d["markers"])
    tl = ctx.timeline()
    if not path:
        folder = next((os.path.dirname(c["mediaPath"]) for t in tl["tracks"]["video"] + tl["tracks"]["audio"]
                       for c in t["clips"] if c.get("mediaPath") and os.path.isdir(os.path.dirname(c["mediaPath"]))),
                      os.path.expanduser("~"))
        path = os.path.join(folder, re.sub(r'[\\/:*?"<>|]+', "_", str(tl.get("name") or "sequence")) + " chapters.txt")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        saved = f"Saved to {path}."
    except OSError as e:
        saved = f"Could not save the file ({e.strerror or e})."
    copied = " Copied to the clipboard." if _clipboard(text) else ""
    lines = text.splitlines()
    return f"YouTube chapters ({len(lines)}):\n{text}\n{saved}{copied}" + ("\n" + " ".join(notes) if notes else "")


# ================================================================ instant commands

_C = COLOR_RX
_NAME = r"(?:called|named|saying|labeled|labelled|titled)"
_ADD = r"(?:add|drop|put|place|set|make)"


@command("markers_add_colored",
         rf"{_ADD} (?:a |an )?(?P<color>{_C}) marker(?: here)?(?: for (?P<dur>{{num}}) seconds?)?(?: {_NAME} (?P<name>.+))?",
         examples=["add a red marker here", "drop a blue marker called fix audio", "put a yellow marker for ten seconds"])
def _cmd_add_colored(ctx, color, dur=None, name=""):
    return add_marker(ctx, None, name or "", color=color, duration=num(dur, 0.0) if dur else None)


@command("markers_add_chapter",
         rf"{_ADD} (?:a |an )?chapter(?: marker)?(?: here)?(?: {_NAME} (?P<name>.+))?",
         rf"mark (?:this|here) as (?:a )?chapter(?: {_NAME} (?P<name2>.+))?",
         examples=["add a chapter marker here called intro", "add a chapter called the setup", "mark this as a chapter called pricing"])
def _cmd_add_chapter(ctx, name="", name2=""):
    return add_marker(ctx, None, name or name2 or "", kind="chapter")


@command("markers_add_comment",
         r"(?:leave|add|drop|put) (?:a )?(?:comment|note)(?: marker)?(?: here)? (?:saying|that says|reading|about) (?P<text>.+)",
         examples=["leave a note here saying fix the audio", "add a comment marker saying check the logo", "drop a note about the color grade"])
def _cmd_add_comment(ctx, text):
    return add_marker(ctx, None, text[:60], comment=text)


@command("markers_list",
         rf"(?:list|show|read out|read)(?: me)?(?: all)?(?: of)?(?: the| my)?(?: (?P<color>{_C}))? markers",
         rf"what markers (?:do i have|are there)(?: on (?:the|this) (?:timeline|sequence))?",
         rf"how many (?:(?P<color2>{_C}) )?markers(?: do i have| are there| are in this (?:sequence|timeline))?",
         examples=["list my markers", "show me the red markers", "what markers do i have", "how many markers are there"])
def _cmd_list(ctx, color=None, color2=None):
    return _list_text(ctx, color or color2)


@command("markers_delete_one",
         r"(?:delete|remove|clear)(?: the| this)? marker(?: (?P<n>\d+))?(?: here| at the playhead| at playhead| under the playhead)?",
         examples=["delete the marker here", "remove marker 3", "delete this marker"])
def _cmd_delete_one(ctx, n=None):
    return delete_markers(ctx, f"#{n}" if n else "here")


@command("markers_delete_color",
         rf"(?:delete|remove|clear)(?: all)?(?: the| of the| my)? (?P<color>{_C}) markers",
         examples=["delete all the red markers", "remove the green markers"])
def _cmd_delete_color(ctx, color):
    return delete_markers(ctx, color)


@command("markers_delete_all",
         r"(?:delete|remove|clear)(?: all| every)(?: of)?(?: the| my)? markers?",
         r"clear (?:the |my )?markers",
         examples=["delete all markers", "clear all the markers", "remove every marker"])
def _cmd_delete_all(ctx):
    return delete_markers(ctx, "all")


@command("markers_rename",
         r"rename(?: the| this)? marker(?: (?P<n>\d+))?(?: here| at the playhead)? to (?P<name>.+)",
         examples=["rename this marker to intro", "rename marker 2 to the big reveal"])
def _cmd_rename(ctx, name, n=None):
    return update_markers(ctx, f"#{n}" if n else "here", name=name)


@command("markers_recolor",
         rf"(?:make|change|turn|set|color|colour)(?: the| this)? marker(?: (?P<n>\d+))?(?: here)?(?: colou?r)?(?: to| into)? (?P<color>{_C})",
         examples=["make this marker red", "change marker 2 to blue", "set the marker here green"])
def _cmd_recolor(ctx, color, n=None):
    return update_markers(ctx, f"#{n}" if n else "here", color=color)


@command("markers_goto_color",
         rf"(?:go|jump|skip) to(?: the)? (?P<dir>next|previous|first|last) (?P<color>{_C}) marker",
         examples=["go to the next red marker", "jump to the previous blue marker", "go to the first green marker"])
def _cmd_goto(ctx, dir, color):
    return goto_marker(ctx, dir, color)


@command("markers_chapters_from_transcript",
         r"(?:add|make|create|generate|build)(?: me)?(?: some)? (?:chapters|chapter markers)"
         r"(?: (?:from|using|out of|based on)(?: the| my)? (?:transcript|speech|words|dialogue|audio|voiceover))?",
         r"(?:add|make|create|generate|build) chapter(?: marker)? (?:from|using|out of|based on)(?: the| my)? "
         r"(?:transcript|speech|words|dialogue|audio|voiceover)",
         r"auto[- ]?chapter(?: this| the| my)?(?: video| sequence| timeline| edit)?",
         r"chapter (?:this|the|my) (?:video|sequence|timeline|edit)",
         examples=["add chapter markers from the transcript", "generate chapters", "auto chapter this video", "create chapters from the speech"])
def _cmd_chapters(ctx):
    return chapters_auto(ctx)


@command("markers_markers_to_chapters",
         rf"(?:turn|convert|make)(?: all)?(?: of)?(?: the| my)? (?:(?P<color>{_C}) )?markers (?:into|to|as) chapters",
         examples=["turn my markers into chapters", "convert the blue markers to chapters"])
def _cmd_to_chapters(ctx, color=None):
    return chapters_from_markers(ctx, color)


@command("markers_youtube",
         r"(?:export|copy|show|give me|write)(?: me)?(?: the| my)?(?: youtube)? chapters(?: for youtube| as text| as a list| list| text)?",
         r"(?:export|copy) (?:the |my )?markers (?:as|into|to) (?:youtube )?chapters(?: text)?",
         r"youtube chapters",
         examples=["export youtube chapters", "copy the chapters for youtube", "export markers as youtube chapters", "youtube chapters"])
def _cmd_youtube(ctx):
    return export_youtube(ctx)


@command("markers_at_cuts",
         rf"{_ADD} (?:a )?markers?(?: at| on)(?: every| each| all)(?: the)? (?:cuts?|edits?|clips?)(?: points?)?",
         examples=["add markers at every cut", "put a marker on each cut", "drop markers at all the edit points"])
def _cmd_at_cuts(ctx):
    return markers_at_cuts(ctx)


# ================================================================ AI tools

@tool("markers_add",
      "Add one or many sequence markers: colour, chapter, comment, weblink or range markers, in one call (verified).",
      {"time": "seconds or 1:30; default the playhead", "name": "marker title", "comment": "longer note",
       "color": "green|red|purple|orange|yellow|white|blue|cyan", "kind": "comment|chapter|segmentation|weblink",
       "duration": "seconds for a range marker (0 = a point)",
       "markers": "optional list of {time,name,comment,color,kind,duration} to add many at once"},
      keywords=["marker", "chapter", "note", "flag", "bookmark", "label"])
def markers_add_tool(ctx, time=None, name="", comment="", color=None, kind=None, duration=None, markers=None):
    if markers:
        return add_many(ctx, markers)
    return add_marker(ctx, time, name or "", comment or "", color, kind, duration)


@tool("markers_list", "List the sequence's markers (time, name, colour, chapter or not), optionally only one colour or kind.",
      {"which": "optional: a colour, 'chapters', 'comments', part of a name, or 'all'", "limit": "max rows, default 40"},
      keywords=["markers", "chapters", "show", "find"])
def markers_list_tool(ctx, which=None, limit=40):
    return list_markers(ctx, which, int(num(limit, 40)))


@tool("markers_edit",
      "Rename, recolour, change the kind or comment of markers, or delete them. Say which: 'here' (at the playhead), "
      "'#3' (the third by time), a colour, 'chapters', 'all', or part of the name. Deleting many markers asks first.",
      {"which": "here | #N | colour | chapters | all | name text", "name": "new name (one marker)", "comment": "new comment",
       "color": "new colour", "kind": "comment|chapter|segmentation|weblink", "delete": "true to delete the markers"},
      keywords=["rename", "delete", "remove", "recolor", "clear", "marker"])
def markers_edit_tool(ctx, which="here", name=None, comment=None, color=None, kind=None, delete=False):
    if str(delete).lower() in ("true", "1", "yes"):
        return delete_markers(ctx, which)
    return update_markers(ctx, which, name, comment, color, kind)


@tool("markers_chapters",
      "Add chapter markers. With 'chapters' ([{time,title}]) they go exactly there. Otherwise Nimbus transcribes the "
      "timeline's speech and finds the topic changes; pass 'titles' to name them in order, or 'count' for how many. "
      "Existing chapter markers are replaced after the user approves.",
      {"chapters": "optional list of {time, title} for exact placement", "titles": "optional chapter names in order (first at 0:00)",
       "count": "optional number of chapters (default: automatic)"},
      keywords=["chapter", "youtube", "topics", "transcript", "sections", "outline"])
def markers_chapters_tool(ctx, chapters=None, titles=None, count=None):
    return chapters_auto(ctx, count, titles, chapters)


@tool("markers_from_markers",
      "Turn existing markers (all or one colour) into chapter markers.",
      {"color": "optional colour to limit it"}, keywords=["convert", "chapters", "markers"])
def markers_from_markers_tool(ctx, color=None):
    return chapters_from_markers(ctx, color)


@tool("markers_youtube", "Write the markers as YouTube chapter text (00:00 first), save it next to the media and copy it.",
      {"path": "optional text file to write"}, keywords=["youtube", "chapters", "description", "timestamps", "export"])
def markers_youtube_tool(ctx, path=None):
    return export_youtube(ctx, path)


@tool("markers_at_cuts", "Put a marker at every cut of the video tracks.",
      {"color": "optional colour, default yellow"}, keywords=["cuts", "edit points", "markers"])
def markers_at_cuts_tool(ctx, color=None):
    return markers_at_cuts(ctx, color)


@tool("markers_goto", "Move the playhead to the next, previous, first or last marker, optionally of one colour.",
      {"direction": "next|previous|first|last", "color": "optional colour"}, keywords=["jump", "navigate", "marker"])
def markers_goto_tool(ctx, direction="next", color=None):
    return goto_marker(ctx, str(direction).lower(), color)


# Every markers command names "marker(s)" explicitly, so it outranks broad verb patterns elsewhere (for example the
# colour grading "make the ... <colour>" matcher, which would otherwise swallow "make this marker red").
for _c in COMMANDS:
    if _c.module == __name__ and _c.priority < 1:
        _c.priority = 1
COMMANDS.sort(key=lambda c: -c.priority)
