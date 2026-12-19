"""Client notes to markers, and the resolve loop (plan T6 + T7).

Paste or load the client's notes ("0:42 cut this", CSV, SRT, Frame.io comment export, WhatsApp lines), turn them into
coloured sequence markers in ONE bridge call, then walk them: next note, mark done, export.

The state of the loop lives in the markers themselves: every marker we make carries "[nimbus-note open]" in its
comment; "done" flips that tag and recolours the marker green. Nothing is stored anywhere else, so it survives
closing Premiere and works on a project somebody else opened. We never touch the Frame.io panel.

Premiere work: host/nimbus/notes.jsx (nimbusNotesAdd) to add, markers.jsx (nimbusMarkersList/Edit) to read and change.
Everything that decides something (parsing, kinds, which note is "this" one, export text) is plain Python, tested
without Premiere (tests/test_editing_notes.py, tests/editing_notes.cjs).
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .core import SkillError, command, tool

TAG_RX = re.compile(r"\[nimbus-note (open|done)\]")
FROM_RX = re.compile(r"\[nimbus-from ([^\]]*)\]")

# marker colour index per kind (Premiere: 0 green, 1 red, 2 purple, 3 orange, 4 yellow, 5 white, 6 blue, 7 cyan)
KIND_COLOR = {"cut": 1, "audio": 6, "color": 2, "text": 4, "general": 0}
KIND_LABEL = {"cut": "red (cut)", "audio": "blue (audio)", "color": "purple (colour)", "text": "yellow (text)",
              "general": "green (general)"}
DONE_COLOR = 0
NAME_CHARS = 40

_KIND_WORDS = [
    ("cut", r"\b(?:cut|trim|shorten|tighten|chop|remove|delete|skip|kaat|hata|chhot|chot)"),
    ("audio", r"\b(?:audio|sound|music|volume|voice|mic\b|noise|bgm|sfx|awaaz|awaz|aawaz|avaaz|gaana|gaane|gana|echo|bass|"
              r"loud|quiet|mute|silen)"),
    ("color", r"\b(?:colou?r|grade|grading|bright|dark|saturat|contrast|exposure|warm|cool\b|lut\b|rang\b|tone\b|white balance)"),
    ("text", r"\b(?:text|caption|subtitle|title|logo|font|typo|spell|lower.?third|watermark|credit|lettering)"),
]
_KIND_RX = [(k, re.compile(rx, re.I)) for k, rx in _KIND_WORDS]


def classify(text: str) -> str:
    """cut | audio | color | text | general, by the keyword that comes first in the note (ties: that order)."""
    best, pos = "general", 10 ** 9
    for kind, rx in _KIND_RX:
        m = rx.search(text or "")
        if m and m.start() < pos:
            best, pos = kind, m.start()
    return best


def color_for(kind: str) -> int:
    return KIND_COLOR.get(kind, 0)


# ================================================================ time tokens

_ONES = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen".split())}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}
_NUMW = (r"(?:\d{1,3}|(?:twenty|thirty|forty|fifty)(?:[\s-](?:one|two|three|four|five|six|seven|eight|nine))?|"
         r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|zero|one|two|three|four|five|six|seven|eight|"
         r"nine|ten|eleven|twelve)")

COLON_RX = re.compile(r"(?<![\w:;.])(\d{1,2}(?:[:;]\d{2}){1,3}(?:[.,]\d{1,3})?)(?![\w;]|:\d|[.,]\d)")
UNIT_RX = re.compile(r"(?<![\w:.])(?=\d+(?:\.\d+)?\s*[hms])((?:\d+\s*h(?:ours?|rs?)?\s*)?(?:\d+\s*m(?:ins?|inutes?)?\s*)?"
                     r"(?:\d+(?:\.\d+)?\s*s(?:ecs?|econds?)?)?)(?![\w])", re.I)
WORD_RX = re.compile(rf"(?:(?P<m>{_NUMW})\s*(?:minutes?|mins?)(?:\s+(?:and\s+)?(?P<s>{_NUMW})(?:\s*(?:seconds?|secs?))?)?"
                     rf"|(?P<s2>{_NUMW})\s*(?:seconds?|secs?))\b", re.I)
AT_RX = re.compile(r"(?<![\w])(?:at|@)\s*", re.I)
RANGE_SEP = re.compile(r"(?:\s*(?:-{1,2}|–|—|->|→)\s*|\s+(?:to|until|till)\s+)", re.I)
_PARTICLES = re.compile(r"^(?:in|at|pe|par|pr|per|mein)\b[,:\s]*(?=\S)", re.I)


def _wnum(s: str) -> int:
    s = s.strip().lower()
    if s.isdigit():
        return int(s)
    parts = re.split(r"[\s-]+", s)
    if parts[0] in _TENS:
        return _TENS[parts[0]] + (_ONES[parts[1]] if len(parts) > 1 else 0)
    return _ONES.get(parts[0], 0)


def _fps_of(fps) -> float:
    f = fps() if callable(fps) else fps
    return float(f) if f else 30.0


def _colon_seconds(tok: str, fps) -> float:
    base, frac = tok, 0.0
    m = re.fullmatch(r"(.+?)[.,](\d{1,3})", tok)
    if m:
        base, frac = m.group(1), float("0." + m.group(2))
    p = [int(x) for x in re.split(r"[:;]", base)]
    if len(p) == 2:
        return p[0] * 60 + p[1] + frac
    if len(p) == 3:
        return p[0] * 3600 + p[1] * 60 + p[2] + frac
    return p[0] * 3600 + p[1] * 60 + p[2] + p[3] / _fps_of(fps) + frac


def _unit_seconds(tok: str) -> float:
    total = 0.0
    for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*(h|m|s)", tok.lower()):
        total += float(n) * {"h": 3600, "m": 60, "s": 1}[u]
    return total


def _time_at(s: str, i: int, fps, words: bool = False):
    """A time starting exactly at s[i]: (seconds, end index) or None. words: also accept 'one minute ten'."""
    m = COLON_RX.match(s, i)
    if m:
        return _colon_seconds(m.group(1), fps), m.end()
    if words:       # before the unit form: '1 minute 10' must not stop after '1 minute'
        m = WORD_RX.match(s, i)
        if m:
            if m.group("s2"):
                return float(_wnum(m.group("s2"))), m.end()
            return float(_wnum(m.group("m")) * 60 + (_wnum(m.group("s")) if m.group("s") else 0)), m.end()
    m = UNIT_RX.match(s, i)
    if m and m.group(1).strip():
        return _unit_seconds(m.group(1)), m.end()
    return None


def _range_at(s: str, i: int, fps, words: bool = False):
    """A time or a range at s[i]: (start, end|None, end index) or None."""
    a = _time_at(s, i, fps, words)
    if not a:
        return None
    start, j = a
    sep = RANGE_SEP.match(s, j)
    if sep:
        b = _time_at(s, sep.end(), fps)
        if b and b[0] > start:
            return start, b[0], b[1]
    return start, None, j


def _lead(s: str, fps):
    """A time (or range) at the start of s, in brackets or after 'at': (start, end, rest) or None."""
    m = re.match(r"\s*[\[(<]?\s*", s)
    i = m.end()
    at = AT_RX.match(s, i)
    words = False
    if at:
        i, words = at.end(), True
    r = _range_at(s, i, fps, words)
    if not r:
        return None
    start, end, j = r
    rest = s[j:]
    rest = re.sub(r"^\s*[\])>]?", "", rest)
    return start, end, rest


def _inside(s: str, fps):
    """A time somewhere inside s ('logo bigger at 1:10'): (start, end, text without it) or None."""
    best = None
    for m in COLON_RX.finditer(s):
        best = (m.start(), m.start())
        break
    for m in AT_RX.finditer(s):
        if _time_at(s, m.end(), fps, True) and (best is None or m.start() < best[0]):
            best = (m.start(), m.end())
            break
    if not best:
        return None
    a, i = best
    i = AT_RX.match(s, a).end() if AT_RX.match(s, a) else a
    r = _range_at(s, i, fps, True)
    if not r:
        return None
    text = (s[:a] + " " + s[r[2]:])
    return r[0], r[1], text


def parse_time(text: str, fps=30.0) -> float | None:
    """One time cell ('0:42', '1m10s', '00:01:10:05', '42', 'at one minute ten') -> seconds, or None."""
    t = (text or "").strip()
    if not t:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", t):
        return float(t)
    r = _lead(t, fps)
    if r and not r[2].strip(" .,;:-"):
        return r[0]
    return None


def _cell_time(cell: str, fps):
    t = (cell or "").strip()
    if not t:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", t):
        return float(t), None
    r = _lead(t, fps)
    if r and not r[2].strip(" .,;:-"):
        return r[0], r[1]
    return None


# ================================================================ parsing

_NOT_AUTHOR = {"note", "notes", "comment", "comments", "timecode", "time", "fix", "todo", "feedback", "client", "re", "fw", "fwd"}
_WA_STAMP = re.compile(r"^\[?\d{1,2}[/.]\d{1,2}[/.]\d{2,4},?\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:[APap]\.?[Mm]\.?)?\]?\s*[-–]?\s*")
_BULLET = re.compile(r"^\s*(?:[-*•·]+|\d{1,3}[.)])\s+")
_SPLIT = re.compile(r"[,;]\s+(?=(?:\d{1,2}(?:[:;]\d{2}){1,3}\b|\d+\s*(?:m|min|s|sec)\b))", re.I)


def _clean(text: str) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    t = re.sub(r"^[\s\-–—:|.,;)\]>]+", "", t).strip()
    m = _PARTICLES.match(t)
    if m:
        t = t[m.end():].strip()
    return t.strip(" ,;|")


def _note(seconds: float, end, text: str, author=None) -> dict:
    text = _clean(text)
    return {"seconds": round(float(seconds), 6), "end": round(float(end), 6) if end is not None else None,
            "text": text, "kind": classify(text), "author": author or None}


def _general(text: str, author=None) -> dict:
    text = _clean(text)
    return {"text": text, "kind": classify(text), "author": author or None}


def _parse_lines(text: str, fps) -> tuple[list[dict], list[dict]]:
    notes, general = [], []
    last_timed = False
    for raw in text.splitlines():
        if not raw.strip():
            last_timed = False
            continue
        indented = raw[:1] in (" ", "\t")
        line = _WA_STAMP.sub("", raw.strip())
        line = _BULLET.sub("", line)
        author = None
        am = re.match(r"^([A-Za-z][\w .'’-]{0,40}?):\s+(?=\S)", line)
        if am:
            label = am.group(1).strip()
            if label.lower() in _NOT_AUTHOR:
                line = line[am.end():]
            elif len(label.split()) <= 3 and not re.search(r"\d", label):
                author, line = label, line[am.end():]
        for part in _SPLIT.split(line):
            r = _lead(part, fps)
            if r:
                start, end, rest = r
                notes.append(_note(start, end, rest, author))
                last_timed = True
                continue
            r = _inside(part, fps)
            if r and _clean(r[2]):
                notes.append(_note(r[0], r[1], r[2], author))
                last_timed = True
                continue
            if indented and last_timed and notes:
                notes[-1]["text"] = (notes[-1]["text"] + " " + _clean(part)).strip()
                notes[-1]["kind"] = classify(notes[-1]["text"])
                continue
            g = _general(part, author)
            if len(g["text"]) > 2:
                general.append(g)
            last_timed = False
    return notes, general


_SRT_TIME = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")


def _srt_seconds(h, m, s, ms) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000.0


def _parse_srt(text: str) -> tuple[list[dict], list[dict]]:
    notes, general = [], []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = [x for x in block.split("\n")]
        for i, ln in enumerate(lines):
            m = _SRT_TIME.search(ln)
            if not m:
                continue
            g = m.groups()
            start, end = _srt_seconds(*g[:4]), _srt_seconds(*g[4:])
            body = " ".join(x.strip() for x in lines[i + 1:] if x.strip())
            body = re.sub(r"<[^>]+>|\{\\[^}]*\}", "", body)
            if body.strip():
                notes.append(_note(start, end if end - start >= 0.04 else None, body))
            break
    return notes, general


_TIME_COLS = ("timecode", "time code", "time", "timestamp", "time stamp", "start", "start time", "start timecode", "in",
              "tc", "tc in", "position", "at", "marker in", "record in")
_END_COLS = ("end", "end time", "end timecode", "out", "tc out", "marker out", "record out")
_TEXT_COLS = ("comment", "comments", "note", "notes", "feedback", "text", "description", "message", "body", "annotation",
              "content", "marker name", "name")
_AUTHOR_COLS = ("commenter", "author", "user", "reviewer", "from", "by", "created by", "username", "who", "person")


def _csv_rows(text: str, delim: str) -> list[list[str]]:
    return [r for r in csv.reader(io.StringIO(text), delimiter=delim) if any(c.strip() for c in r)]


def _detect_delimiter(text: str) -> str | None:
    """The delimiter whose first rows have the same number (2 or more) of columns; the widest wins."""
    best = None
    for d in (",", ";", "\t", "|"):
        try:
            rows = _csv_rows("\n".join(text.splitlines()[:40]), d)
        except csv.Error:
            continue
        if len(rows) < 2:
            continue
        counts = [len(r) for r in rows]
        mode = max(set(counts), key=counts.count)
        if mode >= 2 and counts.count(mode) >= max(2, int(len(rows) * 0.8)):
            if best is None or mode > best[1]:
                best = (d, mode)
    return best[0] if best else None


def _header_map(row: list[str]) -> dict | None:
    cells = [re.sub(r"\s+", " ", c.strip().lower()) for c in row]

    def find(names):
        for n in names:
            if n in cells:
                return cells.index(n)
        return None
    t = find(_TIME_COLS)
    if t is None:
        return None
    text_cols = [cells.index(n) for n in _TEXT_COLS if n in cells]
    return {"time": t, "end": find(_END_COLS), "text": text_cols, "author": find(_AUTHOR_COLS),
            "duration": cells.index("duration") if "duration" in cells else None}


def _parse_csv(text: str, fps, delim: str | None = None) -> tuple[list[dict], list[dict]] | None:
    delim = delim or _detect_delimiter(text)
    if not delim:
        return None
    rows = _csv_rows(text, delim)
    if not rows:
        return None
    hm = _header_map(rows[0])
    body = rows[1:] if hm else rows
    if not hm:
        ncol = max(len(r) for r in body)
        score = [sum(1 for r in body if c < len(r) and _cell_time(r[c], fps)) for c in range(ncol)]
        t = max(range(ncol), key=lambda c: score[c])
        if score[t] < max(1, len(body) // 2):
            return None
        rest = [c for c in range(ncol) if c != t]
        lens = {c: sum(len(r[c]) for r in body if c < len(r)) for c in rest}
        tcol = max(rest, key=lambda c: lens[c]) if rest else None
        hm = {"time": t, "end": None, "text": [tcol] if tcol is not None else [], "author": None, "duration": None}
    notes, general = [], []
    for r in body:
        def cell(i):
            return r[i].strip() if i is not None and i < len(r) else ""
        text_v = next((cell(i) for i in hm["text"] if cell(i)), "")
        if not text_v:
            continue
        author = cell(hm["author"]) or None
        tv = _cell_time(cell(hm["time"]), fps)
        if not tv:
            general.append(_general(text_v, author))
            continue
        start, end = tv
        if hm["end"] is not None:
            ev = _cell_time(cell(hm["end"]), fps)
            if ev and ev[0] > start:
                end = ev[0]
        if end is None and hm["duration"] is not None:
            dv = _cell_time(cell(hm["duration"]), fps)
            if dv and dv[0] > 0:
                end = start + dv[0]
        notes.append(_note(start, end, text_v, author))
    return notes, general


def _read_source(src: str) -> tuple[str, str]:
    """(text, hint) where hint is the file extension ('' for pasted text). src is text or a path."""
    s = src if isinstance(src, str) else str(src)
    one = s.strip().strip("\"'")
    if "\n" not in one and 0 < len(one) <= 500:
        p = Path(os.path.expanduser(one))
        try:
            if p.is_file():
                if p.stat().st_size > 5_000_000:
                    raise SkillError("that notes file is too big (over 5 MB)")
                data = p.read_bytes()
                for enc in ("utf-8-sig", "utf-16", "cp1252"):
                    try:
                        return data.decode(enc), p.suffix.lower()
                    except UnicodeError:
                        continue
        except OSError:
            pass
    return s, ""


def parse_notes_ex(src: str, fps=30.0, fmt: str | None = None) -> dict:
    """{notes:[{seconds,end,text,kind,author}], general:[{text,kind,author}], format}. src: pasted text or a file path.
    fps: number or a callable (only asked when a note has a frames part). Notes come back in time order."""
    text, ext = _read_source(src)
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    kind = fmt or ""
    out = None
    if not kind:
        if _SRT_TIME.search(text) or ext == ".srt":
            kind = "srt"
        elif ext in (".csv", ".tsv") or _detect_delimiter(text):
            kind = "csv"
        else:
            kind = "text"
    if kind == "srt":
        out = _parse_srt(text)
    elif kind == "csv":
        out = _parse_csv(text, fps, "\t" if ext == ".tsv" else None)
        if out is None:
            kind = "text"
    if out is None:
        out = _parse_lines(text, fps)
    notes, general = out
    notes = [n for n in notes if n["text"]]
    notes.sort(key=lambda n: n["seconds"])
    return {"notes": notes, "general": general, "format": kind}


def parse_notes(src: str, fps=30.0) -> list[dict]:
    """Timed notes from pasted text or a file path: [{seconds, end|None, text, kind, author}] in time order.
    Notes with no time are in parse_notes_ex(...)["general"]."""
    return parse_notes_ex(src, fps)["notes"]


# ================================================================ marker text and state

def _clock(s: float) -> str:
    import video
    return video.fmt_time(s)


def _tc(s: float, fps: float) -> str:
    fr = int(round(s * fps))
    ifps = max(1, int(round(fps)))
    ff = fr % ifps
    t = fr // ifps
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}:{ff:02d}"


def marker_row(n: dict) -> dict:
    """The nimbusNotesAdd row for one note."""
    text = n["text"]
    tag = "[nimbus-note open]" + (f"[nimbus-from {n['author']}]" if n.get("author") else "")
    row = {"time": n["seconds"], "name": text[:NAME_CHARS].rstrip(), "comment": text + "\n" + tag,
           "color": color_for(n.get("kind") or classify(text))}
    if n.get("end") is not None and n["end"] > n["seconds"]:
        row["duration"] = round(n["end"] - n["seconds"], 6)
    return row


def note_state(m: dict) -> str | None:
    t = TAG_RX.search(m.get("comment") or "")
    return t.group(1) if t else None


def note_text(m: dict) -> str:
    c = FROM_RX.sub("", TAG_RX.sub("", m.get("comment") or "")).strip()
    return c or (m.get("name") or "").strip()


def note_author(m: dict) -> str | None:
    a = FROM_RX.search(m.get("comment") or "")
    return a.group(1) if a else None


def retag(comment: str, state: str) -> str:
    tag = f"[nimbus-note {state}]"
    if TAG_RX.search(comment or ""):
        return TAG_RX.sub(tag, comment, count=1)
    return (comment or "").rstrip() + "\n" + tag


def collect(markers: list[dict]) -> list[dict]:
    """The Nimbus notes among the sequence's markers, in time order, each with state, text, author, kind."""
    out = []
    for m in sorted(markers, key=lambda x: (x["start"], x["index"])):
        st = note_state(m)
        if st:
            txt = note_text(m)
            out.append(dict(m, state=st, text=txt, author=note_author(m), kind=classify(txt)))
    for i, n in enumerate(out, 1):
        n["n"] = i
    return out


def pick_here(notes: list[dict], playhead: float, fps: float, states=("open",), tol: float = 1.0) -> dict | None:
    """The note under the playhead (within tol seconds), nearest first, only in the given states."""
    eps = 0.5 / max(fps, 1.0)
    cand = [n for n in notes if n["state"] in states
            and n["start"] - tol - eps <= playhead <= max(n["end"], n["start"]) + tol + eps]
    return min(cand, key=lambda n: abs(n["start"] - playhead)) if cand else None


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


# ================================================================ clipboard and files

def read_clipboard() -> str:
    """Text on the clipboard ('' when nothing could be read)."""
    cmds = [["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"], ["xsel", "-ob"], ["pbpaste"]]
    if sys.platform.startswith("win") or shutil.which("powershell"):
        cmds.insert(0, ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"])
    for cmd in cmds:
        if shutil.which(cmd[0]):
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=5)
                if r.returncode == 0 and r.stdout.strip():
                    return r.stdout.decode("utf-8", "replace")
            except (OSError, subprocess.SubprocessError):
                continue
    return ""


def resolve_path(name: str) -> Path:
    raw = (name or "").strip().strip("\"'").strip()
    if not raw:
        raise SkillError("which file?")
    p = Path(os.path.expanduser(raw))
    if p.is_file():
        return p
    home = Path.home()
    for d in (home / "Downloads", home / "Documents", home / "Desktop", notes_dir(), Path.cwd()):
        q = d / raw
        if q.is_file():
            return q
    raise SkillError(f"I could not find a notes file called {raw!r}")


def notes_dir() -> Path:
    return Path(os.environ.get("NIMBUS_NOTES_DIR") or Path.home() / "Videos" / "Nimbus" / "Notes")


# ================================================================ Premiere: import

def _listing(ctx) -> dict:
    d = ctx.pp("nimbusMarkersList", {})
    d["markers"] = sorted(d.get("markers", []), key=lambda m: (m["start"], m["index"]))
    return d


def _fps_getter(ctx):
    return lambda: ctx.fps


def add_notes(ctx, parsed: dict) -> str:
    """Add parsed notes as markers: ONE bridge call, one undo group, read back."""
    notes, general = parsed["notes"], parsed["general"]
    if not notes:
        if general:
            return (f"No times in those notes, so I added no markers. {_plural(len(general), 'general note')}: "
                    + "; ".join(g["text"] for g in general[:8]))
        raise SkillError("I found no notes with a time in them (try lines like '0:42 cut this')")
    rows = [marker_row(n) for n in notes]
    with ctx.group("Import client notes"):
        r = ctx.change("nimbusNotesAdd", {"markersJson": json.dumps({"markers": rows, "skipDuplicates": True})},
                       undo_steps=lambda x: int(x.get("created", 0)), timeout=60.0)
        failed = r.get("failed") or []
        created, skipped = int(r.get("created", 0)), int(r.get("skipped", 0))
        if failed or not r.get("verified"):
            why = "; ".join(f"{f.get('time')}s: {f.get('error')}" for f in failed[:3]) or "the marker count differed"
            raise SkillError(f"Added {created} of {len(rows) - skipped} notes and could not confirm all: {why}")
    kinds: dict[str, int] = {}
    for n in notes:
        kinds[n["kind"]] = kinds.get(n["kind"], 0) + 1
    mix = ", ".join(f"{c} {k}" for k, c in sorted(kinds.items(), key=lambda kv: -kv[1]))
    msg = f"Added {_plural(created, 'note')} as markers ({mix})"
    if skipped:
        msg += f"; {skipped} already there"
    end = float(r.get("seqEnd") or 0)
    late = [n for n in notes if end > 0 and n["seconds"] > end + 0.5]
    if late:
        msg += f". {_plural(len(late), 'note')} past the end of the sequence ({_clock(end)})"
    if general:
        msg += f". {_plural(len(general), 'general note')} with no time, not marked: " + "; ".join(g["text"][:60] for g in general[:6])
    return msg


def import_notes(ctx, text: str | None = None, path: str | None = None) -> str:
    if path:
        src = str(resolve_path(path))
    elif text and text.strip():
        src = text
    else:
        src = read_clipboard()
        if not src.strip():
            raise SkillError("the clipboard is empty: copy the client's notes, then say import these notes")
    parsed = parse_notes_ex(src, _fps_getter(ctx))
    return add_notes(ctx, parsed)


# ================================================================ Premiere: the loop

def _notes(ctx, ) -> tuple[list[dict], dict]:
    d = _listing(ctx)
    return collect(d["markers"]), d


def goto_note(ctx, direction: str = "next") -> str:
    notes, d = _notes(ctx)
    if not notes:
        raise SkillError("there are no client notes on this sequence")
    open_ = [n for n in notes if n["state"] == "open"]
    if not open_:
        return f"All {_plural(len(notes), 'note')} are done"
    ph = ctx.playhead()
    eps = max(0.5 / (d.get("fps") or 30), 0.02)
    direction = (direction or "next").lower()
    if direction in ("next", "after"):
        pick = next((n for n in open_ if n["start"] > ph + eps), None)
    elif direction in ("previous", "prev", "before", "back"):
        pick = next((n for n in reversed(open_) if n["start"] < ph - eps), None)
    elif direction == "first":
        pick = open_[0]
    elif direction == "last":
        pick = open_[-1]
    else:
        raise SkillError(f"direction {direction!r}: use next, previous, first or last")
    if not pick:
        side = "after" if direction in ("next", "after") else "before"
        return f"No open notes {side} here ({_plural(len(open_), 'note')} still open)"
    ctx.pp("setPlayheadPosition", {"seconds": pick["start"]})
    ctx.stale()
    who = f" ({pick['author']})" if pick.get("author") else ""
    return f"Note {pick['n']} of {len(notes)} at {_clock(pick['start'])}{who}: {pick['text']}. {len(open_)} open"


def _set_state(ctx, targets: list[dict], state: str, label: str) -> None:
    steps = []
    for n in targets:
        color = DONE_COLOR if state == "done" else color_for(n["kind"])
        steps.append(("nimbusMarkersEdit", {"targets": [{"index": n["index"], "start": n["start"]}],
                                           "set": {"comment": retag(n["comment"], state), "color": color}}))
    with ctx.group(label):
        res = ctx.batch(steps)
        ctx.steps += len(targets)
        bad = [r for r in res if not (isinstance(r, dict) and r.get("verified"))]
        if bad:
            raise SkillError(f"{label}: only {len(targets) - len(bad)} of {len(targets)} changed")


def set_note_state(ctx, state: str = "done", which="this") -> str:
    """Mark notes done or reopen them. which: 'this' (under the playhead), 'all', or a note number."""
    notes, d = _notes(ctx)
    if not notes:
        raise SkillError("there are no client notes on this sequence")
    want = "open" if state == "done" else "done"
    w = str(which or "this").strip().lower()
    if w in ("all", "everything", "every"):
        targets = [n for n in notes if n["state"] == want]
    elif re.fullmatch(r"#?\d+", w):
        i = int(w.lstrip("#"))
        targets = [n for n in notes if n["n"] == i]
        if not targets:
            raise SkillError(f"there is no note {i} (there are {len(notes)})")
        if targets[0]["state"] == state:
            return f"Note {i} is already {state}"
    else:
        n = pick_here(notes, ctx.playhead(), d.get("fps") or 30, states=(want,))
        if not n:
            raise SkillError(f"no {want} note at the playhead: say 'next note' first" if state == "done"
                             else "no done note at the playhead")
        targets = [n]
    if not targets:
        return "Nothing to change: all notes are already " + state
    _set_state(ctx, targets, state, "Mark note done" if state == "done" else "Reopen note")
    left = sum(1 for n in notes if n["state"] == "open") + (len(targets) if state == "open" else -len(targets))
    if len(targets) == 1:
        t = targets[0]
        verb = "Done" if state == "done" else "Reopened"
        return f"{verb}: {t['text']} at {_clock(t['start'])}. {left} left"
    return f"{'Marked' if state == 'done' else 'Reopened'} {_plural(len(targets), 'note')}. {left} left"


def clear_notes(ctx, which: str = "done") -> str:
    """Remove Nimbus-tagged note markers: only done ones (default), or all of ours. Other markers are never touched."""
    notes, d = _notes(ctx)
    targets = [n for n in notes if which == "all" or n["state"] == "done"]
    if not targets:
        return "No done notes to clear" if which != "all" else "No Nimbus notes on this sequence"
    with ctx.group("Clear notes"):
        r = ctx.change("nimbusMarkersEdit", {"targets": [{"index": n["index"], "start": n["start"]} for n in targets],
                                             "remove": True}, undo_steps=len(targets))
        if not r.get("verified"):
            raise SkillError(f"Cleared {r.get('removed', 0)} of {len(targets)} notes and could not confirm the rest")
    return f"Cleared {_plural(len(targets), 'note')}" + ("" if which == "all" else " that were done")


def list_notes(ctx, state: str = "open", limit: int = 8) -> str:
    notes, d = _notes(ctx)
    if not notes:
        return "No client notes on this sequence"
    st = (state or "open").lower()
    rows = [n for n in notes if st == "all" or n["state"] == st]
    if not rows:
        return f"No {st} notes ({_plural(len(notes), 'note')} in all)"
    lines = [f"{_clock(n['start'])} {n['text']}" for n in rows[:limit]]
    more = f" (+{len(rows) - limit} more)" if len(rows) > limit else ""
    return f"{len(rows)} {st if st != 'all' else ''} notes".replace("  ", " ") + ": " + "; ".join(lines) + more


def count_notes(ctx) -> str:
    notes, d = _notes(ctx)
    if not notes:
        return "No client notes on this sequence"
    open_ = sum(1 for n in notes if n["state"] == "open")
    return f"{open_} of {len(notes)} notes left" if open_ else f"All {_plural(len(notes), 'note')} are done"


# ================================================================ export

def export_text(notes: list[dict], seq: str, fps: float) -> tuple[str, str]:
    """(csv text, markdown text) for the notes, open and done."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["status", "timecode", "seconds", "end_seconds", "kind", "author", "note"])
    for n in notes:
        w.writerow([n["state"], _tc(n["start"], fps), round(n["start"], 3),
                    round(n["end"], 3) if n["end"] > n["start"] else "", n["kind"], n.get("author") or "", n["text"]])
    open_ = [n for n in notes if n["state"] == "open"]
    done = [n for n in notes if n["state"] == "done"]
    md = [f"# Client notes: {seq}", "", f"{len(open_)} open, {len(done)} done", ""]
    for title, group, box in (("Open", open_, " "), ("Done", done, "x")):
        md.append(f"## {title} ({len(group)})")
        md.append("")
        for n in group:
            who = f" ({n['author']})" if n.get("author") else ""
            rng = f"-{_clock(n['end'])}" if n["end"] > n["start"] else ""
            md.append(f"- [{box}] {_clock(n['start'])}{rng} [{n['kind']}]{who} {n['text']}")
        if not group:
            md.append("- none")
        md.append("")
    return buf.getvalue(), "\n".join(md)


def _unique(base: Path) -> Path:
    if not base.exists():
        return base
    i = 2
    while base.with_name(f"{base.stem} ({i}){base.suffix}").exists():
        i += 1
    return base.with_name(f"{base.stem} ({i}){base.suffix}")


def export_notes(ctx) -> str:
    notes, d = _notes(ctx)
    if not notes:
        raise SkillError("there are no client notes on this sequence to export")
    seq = str(d.get("sequence") or "Sequence")
    csv_text, md_text = export_text(notes, seq, float(d.get("fps") or 30))
    folder = notes_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^\w .-]+", "_", seq).strip(" .") or "Sequence"
        if stem.split(".")[0].upper() in ("CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "LPT1", "LPT2", "LPT3"):
            stem = "_" + stem   # Windows reserved device names
        stamp = time.strftime("%Y%m%d-%H%M%S")
        cpath = _unique(folder / f"{stem} notes {stamp}.csv")
        mpath = _unique(folder / f"{stem} notes {stamp}.md")
        cpath.write_text(csv_text, encoding="utf-8-sig", newline="")
        mpath.write_text(md_text, encoding="utf-8")
    except OSError as e:
        raise SkillError(f"could not write the export: {e}") from e
    open_ = sum(1 for n in notes if n["state"] == "open")
    return f"Exported {_plural(len(notes), 'note')} ({open_} open, {len(notes) - open_} done) to {cpath} and {mpath}"


# ================================================================ commands

def _raw_after(ctx, word: str, fallback: str) -> str:
    m = re.search(word + r"\s*[:,]?\s+(.+)$", getattr(ctx, "text", "") or "", re.I | re.S)
    return m.group(1).strip() if m else fallback


@command("notes_import_file", r"(?:import|load|add|read)(?: the| my| these| client)* notes from (?P<path>(?!(?:the |my )?clipboard$).+)",
         examples=["import notes from client_notes.txt", "import client notes from ~/Downloads/frameio.csv"], priority=5)
def _cmd_import_file(ctx, path):
    return import_notes(ctx, path=_raw_after(ctx, r"\bfrom", path).strip("\"' "))


@command("notes_import_text", r"(?:import|add|load)(?: the| my| these| client)* notes[:,]? (?P<rest>[^\n]*\d[^\n]*)",
         examples=["import notes: 0:42 cut this, 1:10 logo bigger"], priority=4)
def _cmd_import_text(ctx, rest):
    return import_notes(ctx, text=_raw_after(ctx, r"\bnotes", rest))


@command("notes_import",
         r"(?:import|load|add|read|grab)(?: the| my| these| those| client)* (?:client )?notes(?: from (?:the )?clipboard)?",
         r"(?:paste|pull in)(?: the| my| these| those| client)* (?:client )?notes",
         examples=["import these notes", "paste client notes", "import notes from the clipboard"])
def _cmd_import(ctx):
    return import_notes(ctx)


@command("notes_next", r"(?:go to |jump to |show me |take me to )?(?:the )?next (?:open )?(?:client )?note", r"next (?:note|comment)",
         examples=["next note", "go to the next open note"])
def _cmd_next(ctx):
    return goto_note(ctx, "next")


@command("notes_previous", r"(?:go to |jump to |go back to )?(?:the )?(?:previous|prev|last) (?:open )?(?:client )?note",
         examples=["previous note", "go back to the previous note"])
def _cmd_prev(ctx):
    return goto_note(ctx, "previous")


@command("notes_done",
         r"mark (?:this |the )?note (?:as )?(?:done|resolved|fixed)",
         r"note (?:done|resolved|fixed)",
         r"(?:this )?note is (?:done|resolved|fixed)",
         examples=["mark this note done", "note done", "this note is fixed"])
def _cmd_done(ctx):
    return set_note_state(ctx, "done", "this")


@command("notes_done_all", r"mark (?:all|every)(?: the| of the)? notes (?:as )?(?:done|resolved)",
         examples=["mark all notes done"])
def _cmd_done_all(ctx):
    return set_note_state(ctx, "done", "all")


@command("notes_reopen", r"re-?open (?:this |the )?note", examples=["reopen this note", "reopen note"])
def _cmd_reopen(ctx):
    return set_note_state(ctx, "open", "this")


@command("notes_list", r"(?:list|show|read)(?: me)?(?: all)?(?: the| my)? open (?:client )?notes",
         r"what notes are (?:still )?(?:open|left)",
         examples=["list open notes", "what notes are left"])
def _cmd_list(ctx):
    return list_notes(ctx, "open")


@command("notes_count", r"how many (?:open )?(?:client )?notes(?: are)?(?: do i have)?(?: left| remaining| open| to go)?",
         r"how many (?:more )?notes (?:are )?(?:left|remaining|open|to go)", r"(?:notes|client notes) left",
         examples=["how many notes left", "how many open notes", "notes left"])
def _cmd_count(ctx):
    return count_notes(ctx)


@command("notes_export", r"export(?: the| my| all)?(?: client)? notes(?: to (?:csv|markdown|a file))?",
         examples=["export notes", "export the client notes"])
def _cmd_export(ctx):
    return export_notes(ctx)


@command("notes_clear_done", r"(?:clear|remove|delete)(?: all)?(?: the| my)? (?:done|resolved|finished) notes",
         examples=["clear done notes", "remove the resolved notes"])
def _cmd_clear_done(ctx):
    return clear_notes(ctx, "done")


# ================================================================ AI tools

_KW = ["notes", "client", "feedback", "comments", "revisions", "markers", "review", "frame.io", "resolve"]


@tool("notes_import",
      "Turn client notes into coloured markers in one call: pasted lines ('0:42 cut this'), CSV, SRT, TXT, Frame.io comment export, "
      "WhatsApp lines. Source: text, a file path, or the clipboard (default). Colours: cut red, audio blue, colour purple, text yellow, general green.",
      {"text": "the notes text (omit to use the clipboard)", "path": "a notes file (csv, srt, txt) instead of text"},
      keywords=_KW)
def notes_import_tool(ctx, text=None, path=None):
    return import_notes(ctx, text=text, path=path)


@tool("notes_next", "Move the playhead to the next or previous open client note and say what it is. direction=list shows the open ones, count how many are left.",
      {"direction": "next|previous|first|last|list|count"}, keywords=_KW)
def notes_next_tool(ctx, direction="next"):
    d = (direction or "next").lower()
    if d == "list":
        return list_notes(ctx, "open")
    if d == "count":
        return count_notes(ctx)
    return goto_note(ctx, d)


@tool("notes_done", "Mark client notes done (marker turns green, tagged done), reopen them, or clear the done ones.",
      {"action": "done|reopen|clear_done|clear_all (clear_all removes only Nimbus-made note markers)",
       "which": "this (under the playhead, default)|all|a note number"}, keywords=_KW)
def notes_done_tool(ctx, action="done", which="this"):
    a = (action or "done").lower()
    if a in ("done", "resolve", "resolved"):
        return set_note_state(ctx, "done", which)
    if a in ("reopen", "open"):
        return set_note_state(ctx, "open", which)
    if a == "clear_done":
        return clear_notes(ctx, "done")
    if a == "clear_all":
        return clear_notes(ctx, "all")
    raise SkillError("action: done, reopen, clear_done or clear_all")


@tool("notes_export", "Export the client notes (open and done) as CSV and markdown into Videos/Nimbus/Notes.", {},
      keywords=_KW)
def notes_export_tool(ctx):
    return export_notes(ctx)
