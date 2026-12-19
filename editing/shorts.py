"""Shorts skill: cut vertical (9:16) shorts out of a long sequence.

Flow: pick ranges (the AI passes them, or the editor's range markers, or the in/out range, or Nimbus finds the best
moments from the transcript) -> one new sequence per range, named, framed 9:16, every picture scaled to fill ->
optionally queued in Media Encoder. The original sequence is never changed (its in/out points are put back).

Pure logic (transcript mapping, sentence splitting, highlight scoring, range parsing, naming, preset choice) is at the
top and unit-tested without Premiere. ExtendScript is integrations/premiere/panel/src/host/nimbus/shorts.jsx.
"""
from __future__ import annotations

import glob
import json
import math
import os
import re
from dataclasses import dataclass, field

from .core import Context, NeedsApproval, SkillError, command, num, tool

# ================================================================ pure logic

MAX_SHORTS = 12              # one request never makes more than this
MIN_RANGE = 3.0              # seconds: shorter is not a short
MAX_RANGE = 180.0            # seconds: the longest a vertical short may be on the big platforms
TEMP_TAG = "~nimbus-tmp"     # marks the throwaway copy made for Auto Reframe

_CONTINUATION = {"and", "but", "so", "because", "which", "that", "then", "also", "or", "anyway", "plus", "while",
                 "although", "though", "cause", "cuz", "whereas"}
_PRONOUN_START = {"it", "it's", "this", "they", "he", "she", "those", "these", "them", "his", "her", "their"}
_HOOK_START = ("here's", "here is", "the biggest", "the best", "the worst", "the secret", "the truth", "the thing",
               "nobody", "no one", "everyone", "stop", "never", "always", "don't", "do not", "what if", "imagine",
               "let me", "i'll tell you", "i will show", "you need", "you should", "you have to", "you won't",
               "most people", "number one", "the first", "the real", "the reason", "if you", "once you", "why ",
               "how ", "what ", "this is why", "this is how", "i was wrong", "i learned", "i found", "listen")
_STRONG = {"never", "always", "secret", "mistake", "mistakes", "truth", "crazy", "insane", "huge", "biggest", "worst",
           "best", "shocking", "free", "million", "billion", "hate", "love", "lie", "lies", "wrong", "fail", "failed",
           "amazing", "incredible", "terrible", "money", "rich", "broke", "fear", "scared", "regret", "changed"}
_FILLERS = {"um", "uh", "uhm", "umm", "er", "erm", "ah", "hmm", "like", "basically", "literally", "actually", "youknow"}
_SENT_END = re.compile(r"[.?!]['\")\]]*$")


def clean_word(w: str) -> str:
    return re.sub(r"[^\w']", "", str(w).lower())


def parse_time(v) -> float:
    """90, '90', '1:30', '01:02:03', '1m30s', '90s', '1.5 minutes' -> seconds. Raises ValueError when it is not a time."""
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().lower().replace(",", ".")
    if not s:
        raise ValueError("empty time")
    if ":" in s:
        parts = s.split(":")
        if len(parts) > 3 or not all(re.fullmatch(r"\d+(?:\.\d+)?", p) for p in parts):
            raise ValueError(f"bad time {v!r}")
        total = 0.0
        for p in parts:
            total = total * 60 + float(p)
        return total
    m = re.fullmatch(r"(?:(\d+(?:\.\d+)?)\s*h(?:ours?|rs?)?)?\s*(?:(\d+(?:\.\d+)?)\s*m(?:in(?:ute)?s?)?)?\s*(?:(\d+(?:\.\d+)?)\s*s(?:ec(?:ond)?s?)?)?", s)
    if m and any(m.groups()):
        h, mi, se = (float(x) if x else 0.0 for x in m.groups())
        return h * 3600 + mi * 60 + se
    return float(s)


def fmt_time(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def parse_ratio(text: str | None) -> tuple[int, int, int, int]:
    """'9:16' -> (9, 16, 1080, 1920). Width is 1080 for portrait/square; 1080 high for landscape. Even sizes only."""
    t = (text or "9:16").strip().lower().replace("x", ":").replace("/", ":")
    m = re.fullmatch(r"(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)", t)
    if not m:
        raise SkillError(f"{text!r} is not a ratio like 9:16 or 4:5")
    a, b = float(m.group(1)), float(m.group(2))
    if a <= 0 or b <= 0:
        raise SkillError("the ratio must be positive")
    if a <= b:
        w, h = 1080, int(round(1080 * b / a / 2)) * 2
    else:
        h, w = 1080, int(round(1080 * a / b / 2)) * 2
    return int(a) if a == int(a) else 0, int(b) if b == int(b) else 0, w, h


def focus_center(frame_w: float, shown_w: float, focus: float) -> float:
    """Where a clip's centre must sit (frame pixels) so the point at `focus` (0..1 across the picture) is centred,
    never leaving a black edge. Same maths as _shortsFocusCenter in shorts.jsx."""
    c = frame_w / 2 - (focus - 0.5) * shown_w
    if shown_w > frame_w:
        c = min(max(c, frame_w - shown_w / 2), shown_w / 2)
    else:
        c = frame_w / 2
    return c


# ---- transcript in sequence time

def build_transcript(tl: dict, words_by_path: dict) -> list[dict]:
    """Word list [{w, s, e}] in SEQUENCE time. Each video clip contributes the words inside its trimmed source range,
    moved to where the clip sits and divided by its speed. Where clips overlap, the first one wins (no doubled words).
    A sequence with no video clips uses its audio clips."""
    rows = []
    for kind in ("video", "audio"):
        for t in tl["tracks"][kind]:
            for c in t["clips"]:
                if c.get("enabled", True) and c.get("mediaPath") in words_by_path:
                    rows.append(c)
        if rows:
            break
    rows.sort(key=lambda c: (c["start"], c.get("index", 0)))
    out, covered_to = [], -1.0
    for c in rows:
        speed = float(c.get("speed") or 1.0) or 1.0
        lo, hi = float(c.get("inPoint", 0.0)), float(c.get("outPoint", 0.0))
        for w in words_by_path[c["mediaPath"]]:
            if w["s"] < lo - 0.01 or w["e"] > hi + 0.01:
                continue
            s = c["start"] + (w["s"] - lo) / speed
            e = c["start"] + (w["e"] - lo) / speed
            if s < covered_to - 0.01 or s >= c["end"] + 0.01:
                continue
            out.append({"w": w["w"], "s": s, "e": min(e, c["end"])})
        covered_to = max(covered_to, c["end"])
    out.sort(key=lambda w: w["s"])
    return out


def split_sentences(words: list[dict], gap: float = 0.7, max_len: float = 18.0) -> list[dict]:
    """Sentences {s, e, text, words}: a sentence ends at . ? ! or at a pause. A run-on longer than max_len is split at
    its longest internal pause so every sentence can start or end a short."""
    groups, cur = [], []
    for w in words:
        if cur and (w["s"] - cur[-1]["e"] >= gap or _SENT_END.search(cur[-1]["w"])):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)

    def split(g):
        if len(g) < 4 or g[-1]["e"] - g[0]["s"] <= max_len:
            return [g]
        i = max(range(1, len(g)), key=lambda k: g[k]["s"] - g[k - 1]["e"])
        return split(g[:i]) + split(g[i:])

    out = []
    for g in groups:
        for part in split(g):
            out.append({"s": part[0]["s"], "e": part[-1]["e"], "words": part,
                        "text": " ".join(x["w"] for x in part).strip()})
    return out


@dataclass
class Candidate:
    start: float
    end: float
    score: float
    title: str = ""
    reasons: list = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return self.end - self.start


def score_window(sents: list[dict], i: int, j: int, ideal: float = 38.0, max_len: float = 60.0,
                 last_index: int | None = None) -> tuple[float, list[str]]:
    """How good a short sentences i..j (inclusive) would be. Higher is better; reasons say why in plain words."""
    first, last = sents[i], sents[j]
    dur = last["e"] - first["s"]
    words = [w for k in range(i, j + 1) for w in sents[k]["words"]]
    n = max(1, len(words))
    pts, why = 0.0, []

    # length: closest to the sweet spot wins
    pts += 2.0 * max(0.0, 1 - abs(dur - ideal) / max(ideal, 1.0))

    # hook: how the first sentence opens
    ftext = first["text"].lower()
    fw = clean_word(first["words"][0]["w"]) if first["words"] else ""
    if "?" in first["text"]:
        pts += 2.5
        why.append("opens with a question")
    if ftext.startswith(_HOOK_START):
        pts += 2.5
        why.append("strong opening line")
    if re.search(r"\d", ftext):
        pts += 0.5
    if re.search(r"\byou\b|\byour\b", ftext):
        pts += 0.5

    # self-contained: does it make sense cold?
    if fw in _CONTINUATION:
        pts -= 3.0
        why.append("starts mid-thought")
    elif fw in _PRONOUN_START:
        pts -= 2.0
        why.append("starts with a pronoun that needs context")
    ends_clean = bool(_SENT_END.search(last["words"][-1]["w"])) if last["words"] else False
    if not ends_clean and j != (last_index if last_index is not None else len(sents) - 1):
        # Whisper often drops punctuation; a pause after the last word is the next best sign of a finished thought.
        if j + 1 < len(sents) and sents[j + 1]["s"] - last["e"] >= 0.5:
            ends_clean = True
    if not ends_clean:
        pts -= 1.5
        why.append("may end mid-sentence")

    # punchline: short, finished last line
    lw = len(last["words"])
    if lw <= 12 and _SENT_END.search(last["words"][-1]["w"] if last["words"] else ""):
        pts += 1.0
        why.append("ends on a short, finished line")
    if last["text"].rstrip().endswith("!"):
        pts += 0.5

    # energy: exclamations, strong words, questions asked of the viewer
    bang = sum(1 for k in range(i, j + 1) if sents[k]["text"].rstrip().endswith("!"))
    strong = sum(1 for w in words if clean_word(w["w"]) in _STRONG)
    qs = sum(1 for k in range(i + 1, j + 1) if sents[k]["text"].rstrip().endswith("?"))
    energy = min(2.0, bang * 0.5 + strong * 100.0 / n * 0.25 + min(qs, 2) * 0.5)
    if energy >= 1.0:
        why.append("high energy")
    pts += energy

    # pace and dead air
    wps = n / max(dur, 1.0)
    if wps < 1.6:
        pts -= (1.6 - wps) * 3
        why.append("slow pace")
    elif wps > 2.2:
        pts += 0.5
    gaps = [words[k + 1]["s"] - words[k]["e"] for k in range(len(words) - 1)]
    if gaps and max(gaps) > 2.5:
        pts -= 1.5
        why.append("has a long silence")
    fill = sum(1 for w in words if clean_word(w["w"]) in _FILLERS) / n
    if fill > 0.08:
        pts -= min(2.0, fill * 12)
        why.append("lots of filler words")

    # clean edges: a pause on both sides means it can be cut out without clipping a word
    if i == 0 or first["s"] - sents[i - 1]["e"] >= 0.5:
        pts += 0.5
    if j + 1 >= len(sents) or sents[j + 1]["s"] - last["e"] >= 0.5:
        pts += 0.5
    return pts, why


def make_title(text: str, words: int = 6) -> str:
    """A short readable label from the opening line."""
    t = re.sub(r"[^\w' -]", "", text).strip()
    parts = t.split()[:words]
    return " ".join(parts).strip().capitalize() if parts else ""


def pick_highlights(words: list[dict], count: int = 3, min_len: float = 20.0, max_len: float = 60.0,
                    ideal: float | None = None, gap_between: float = 2.0, lo: float | None = None,
                    hi: float | None = None) -> list[Candidate]:
    """The best `count` non-overlapping self-contained stretches, in time order. lo/hi limit where to look."""
    if min_len > max_len:
        raise SkillError("the shortest length is longer than the longest")
    if lo is not None or hi is not None:
        words = [w for w in words if (lo is None or w["s"] >= lo - 0.01) and (hi is None or w["e"] <= hi + 0.01)]
    sents = split_sentences(words)
    if not sents:
        return []
    ideal = ideal or min(max_len, max(min_len, (min_len + max_len) / 2 * 0.85))
    scored: list[Candidate] = []
    for i in range(len(sents)):
        for j in range(i, len(sents)):
            dur = sents[j]["e"] - sents[i]["s"]
            if dur > max_len:
                break
            if dur < min_len:
                continue
            s, why = score_window(sents, i, j, ideal, max_len)
            scored.append(Candidate(sents[i]["s"], sents[j]["e"], s, make_title(sents[i]["text"]), why))
    scored.sort(key=lambda c: (-c.score, c.start))
    chosen: list[Candidate] = []
    for c in scored:
        if len(chosen) >= count:
            break
        if all(c.end + gap_between <= k.start or c.start >= k.end + gap_between for k in chosen):
            chosen.append(c)
    chosen.sort(key=lambda c: c.start)
    return chosen


def pad_range(c: Candidate, words: list[dict], seq_end: float, fps: float, lead: float = 0.12, tail: float = 0.35) -> tuple[float, float]:
    """Frame-snapped range around the spoken words: a breath before the first word, a beat after the last, never
    reaching into the neighbouring words and never leaving the sequence."""
    prev_end = max([w["e"] for w in words if w["e"] <= c.start + 0.01 and w["s"] < c.start - 0.001] or [0.0])
    nxt = min([w["s"] for w in words if w["s"] >= c.end - 0.01] or [seq_end])
    a = max(0.0, c.start - lead, min(c.start, prev_end + (c.start - prev_end) / 2))
    b = min(seq_end, c.end + tail, max(c.end, nxt - (nxt - c.end) / 2))
    return snap(a, fps, "floor"), snap(b, fps, "ceil")


def snap(t: float, fps: float, how: str = "round") -> float:
    """A time on the frame grid; how: round, floor (earlier) or ceil (later). Tolerates float noise."""
    f = t * fps
    if how == "floor":
        n = math.floor(f + 1e-6)
    elif how == "ceil":
        n = math.ceil(f - 1e-6)
    else:
        n = round(f)
    return n / fps


def normalize_ranges(raw, seq_end: float, fps: float = 30.0, min_len: float = MIN_RANGE,
                     max_len: float = MAX_RANGE) -> list[dict]:
    """The AI's ranges -> [{start, end, title}] on the frame grid, in time order. Accepts [[a, b]], [{start, end, title}]
    or strings like '1:20-2:05'. Raises SkillError saying which range is wrong."""
    if isinstance(raw, str) and raw.strip().startswith(("[", "{")):
        try:
            raw = json.loads(raw)
        except ValueError:
            pass
    if isinstance(raw, (str, dict)) or not hasattr(raw, "__iter__"):
        raw = [raw]
    elif isinstance(raw, (list, tuple)) and len(raw) == 2 and all(isinstance(x, (int, float)) for x in raw):
        raw = [raw]                      # a single [start, end] pair
    out = []
    for n, r in enumerate(raw, 1):
        title = ""
        try:
            if isinstance(r, dict):
                a = parse_time(r.get("start", r.get("from", r.get("in"))))
                b = parse_time(r.get("end", r.get("to", r.get("out"))))
                title = str(r.get("title") or r.get("name") or "").strip()
            elif isinstance(r, str):
                m = re.fullmatch(r"\s*(.+?)\s*(?:-|–|—|\bto\b|\buntil\b)\s*(.+?)\s*", r.strip(), re.I)
                if not m:
                    raise ValueError("no range")
                a, b = parse_time(m.group(1)), parse_time(m.group(2))
            else:
                a, b = parse_time(r[0]), parse_time(r[1])
        except (ValueError, TypeError, IndexError, KeyError):
            raise SkillError(f"range {n} ({r!r}) is not a start and end time") from None
        if b <= a:
            raise SkillError(f"range {n} ends ({fmt_time(b)}) before it starts ({fmt_time(a)})")
        if a >= seq_end:
            raise SkillError(f"range {n} starts at {fmt_time(a)}, after the end of the sequence ({fmt_time(seq_end)})")
        b = min(b, seq_end)
        a, b = snap(max(0.0, a), fps, "floor"), snap(b, fps, "ceil")
        b = min(b, seq_end)
        if b - a < min_len:
            raise SkillError(f"range {n} ({fmt_time(a)} to {fmt_time(b)}) is under {min_len:g} seconds")
        if b - a > max_len:
            raise SkillError(f"range {n} ({fmt_time(a)} to {fmt_time(b)}) is {fmt_time(b - a)} long; shorts can be at most {fmt_time(max_len)}")
        out.append({"start": a, "end": b, "title": title})
    if not out:
        raise SkillError("no ranges given")
    out.sort(key=lambda r: r["start"])
    return out


_BAD_NAME = re.compile(r"[\\/:*?\"<>|~\x00-\x1f]")


def short_name(base: str, index: int, title: str = "") -> str:
    """'Interview - Short 02 - Why editors quit': Premiere-safe, at most 90 characters."""
    base = _BAD_NAME.sub("", base).strip() or "Sequence"
    t = _BAD_NAME.sub("", title).strip()
    name = f"{base} - Short {index:02d}" + (f" - {t}" if t else "")
    return name if len(name) <= 90 else name[:90].rstrip()


def pick_preset(paths: list[str], query: str = "") -> str | None:
    """The best .epr for a spoken name ('youtube 1080p', 'match source high bitrate'); default is Match Source."""
    want = [w for w in re.findall(r"[a-z0-9]+", (query or "match source high bitrate").lower()) if w not in ("preset", "the")]
    best, best_score = None, 0.0
    for p in paths:
        stem = re.findall(r"[a-z0-9]+", os.path.splitext(os.path.basename(p))[0].lower())
        hit = sum(1 for w in want if w in stem)
        if not hit:
            continue
        score = hit / len(want) - 0.01 * abs(len(stem) - len(want)) - (0.05 if "/systempresets/" not in p.replace("\\", "/").lower() else 0)
        if score > best_score:
            best, best_score = p, score
    return best


def find_presets() -> list[str]:
    """Every Media Encoder .epr on this machine (user presets and the built-in ones)."""
    pats = []
    home = os.path.expanduser("~")
    appdata = os.environ.get("APPDATA")
    if appdata:
        pats.append(os.path.join(appdata, "Adobe", "Adobe Media Encoder", "*", "Presets", "**", "*.epr"))
    pats.append(os.path.join(home, "Documents", "Adobe", "Adobe Media Encoder", "*", "Presets", "**", "*.epr"))
    for pf in filter(None, [os.environ.get("ProgramFiles"), "/Applications"]):
        pats.append(os.path.join(pf, "Adobe", "Adobe Media Encoder *", "MediaIO", "systempresets", "**", "*.epr"))
        pats.append(os.path.join(pf, "Adobe Media Encoder *", "Adobe Media Encoder *.app", "Contents", "MediaIO", "systempresets", "**", "*.epr"))
    found = []
    for p in pats:
        found += glob.glob(p, recursive=True)
    return sorted(set(found))


def resolve_preset(preset: str | None) -> str:
    """A path to an .epr: the given file, else the best match by name among installed presets."""
    if preset and os.path.isfile(preset):
        return preset
    if preset and re.search(r"\.epr$", preset, re.I):
        raise SkillError(f"the preset file {preset} does not exist")
    hit = pick_preset(find_presets(), preset or "")
    if not hit:
        raise SkillError("I could not find a Media Encoder preset" + (f" called {preset!r}" if preset else "")
                         + "; give the full path of an .epr file")
    return hit


# ================================================================ reading Premiere

def _transcribe(path: str, ctx: Context) -> list[dict]:
    """One file's word list [{w, s, e}] (local whisper, cached on disk). Tests replace this."""
    import video
    try:
        return video.transcribe(path, progress=ctx.progress, stopped=ctx.stopped)
    except video.VideoError as e:
        raise SkillError(str(e)) from e


def _read_words(ctx: Context, tl: dict) -> list[dict]:
    paths: list[str] = []
    for kind in ("video", "audio"):
        for t in tl["tracks"][kind]:
            for c in t["clips"]:
                p = c.get("mediaPath")
                if c.get("enabled", True) and p and p not in paths:
                    paths.append(p)
        if paths:
            break
    if not paths:
        raise SkillError("the sequence has no clips to listen to")
    words, notes = {}, []
    for i, p in enumerate(paths, 1):
        ctx.progress(f"Listening to {os.path.basename(p.replace(chr(92), '/'))} ({i} of {len(paths)})")
        try:
            words[p] = _transcribe(p, ctx)
        except SkillError as e:
            if str(e) == "stopped":
                raise
            notes.append(str(e))
    if not words:
        raise SkillError("I could not get a transcript: " + (notes[0] if notes else "no speech found"))
    out = build_transcript(tl, words)
    if len(out) < 20:
        raise SkillError("there is hardly any speech in this sequence, so I cannot pick highlights from it; give me ranges")
    return out


def _inout(tl: dict) -> tuple[float, float] | None:
    """The sequence in/out range when it is narrower than the whole sequence, else None."""
    a, b, end = float(tl.get("inPoint") or 0.0), float(tl.get("outPoint") or 0.0), float(tl.get("seconds") or 0.0)
    if b > a + 0.5 and (a > 0.01 or b < end - 0.5):
        return a, b
    return None


def _first_media_dir(tl: dict) -> str:
    for t in tl["tracks"]["video"] + tl["tracks"]["audio"]:
        for c in t["clips"]:
            p = c.get("mediaPath")
            if p:
                return os.path.dirname(p.replace("\\", "/")) or "."
    return "."


def describe(cands: list[dict]) -> list[str]:
    return [f"{i}. {fmt_time(c['start'])} to {fmt_time(c['end'])} ({fmt_time(c['end'] - c['start'])})"
            + (f" {c['title']}" if c.get("title") else "") for i, c in enumerate(cands, 1)]


# ================================================================ operations

def choose_ranges(ctx: Context, ranges=None, source: str = "auto", count: int = 3, min_seconds: float = 20.0,
                  max_seconds: float = 60.0) -> tuple[list[dict], str]:
    """Which ranges to turn into shorts, and where they came from ('given', 'markers', 'in/out', 'transcript')."""
    tl = ctx.timeline(fresh=True)
    seq_end, fps = float(tl.get("seconds") or 0.0), ctx.fps
    if not any(t["clips"] for t in tl["tracks"]["video"] + tl["tracks"]["audio"]):
        raise SkillError("the open sequence is empty")
    source = (source or "auto").lower()
    if ranges:
        return normalize_ranges(ranges, seq_end, fps), "given"
    if source not in ("auto", "markers", "inout", "transcript"):
        raise SkillError("source must be auto, markers, inout or transcript")
    if source == "markers":
        rows = ctx.pp("nimbusShortsMarkerRanges", {}).get("ranges", [])
        if not rows:
            raise SkillError("there are no range markers (markers with a length) on this sequence")
        return normalize_ranges([{"start": r["start"], "end": r["end"], "title": r.get("name", "")} for r in rows],
                                seq_end, fps), "markers"
    io = _inout(tl)
    if source == "inout" or (source == "auto" and io and (io[1] - io[0]) <= MAX_RANGE and (io[1] - io[0]) >= MIN_RANGE
                             and count == 1):
        if not io:
            raise SkillError("set an in point and an out point around the part you want first")
        return normalize_ranges([io], seq_end, fps), "in/out"
    count = int(max(1, min(MAX_SHORTS, count)))
    words = _read_words(ctx, tl)
    cands = pick_highlights(words, count, min_seconds, max_seconds, lo=io[0] if io else None, hi=io[1] if io else None)
    if not cands:
        raise SkillError(f"I could not find a self-contained stretch of {min_seconds:g} to {max_seconds:g} seconds; "
                         "give me ranges, or allow shorter or longer ones")
    out = []
    for c in cands:
        a, b = pad_range(c, words, seq_end, fps)
        out.append({"start": a, "end": b, "title": c.title, "score": round(c.score, 1), "reasons": c.reasons})
    return out, "transcript"


def op_find(ctx: Context, count: int = 5, min_seconds: float = 20.0, max_seconds: float = 60.0, mark: bool = False) -> dict:
    """Suggest the best moments; with mark=True, drop a yellow range marker on each (change: one undo group)."""
    ranges, src = choose_ranges(ctx, None, "transcript", count, min_seconds, max_seconds)
    lines = describe(ranges)
    marked = 0
    if mark:
        with ctx.group("Mark highlights"):
            for r in ranges:
                m = ctx.change("addSequenceMarker", {"time": r["start"], "name": r.get("title") or "Highlight",
                                                     "comment": "; ".join(r.get("reasons") or []), "color": 4,
                                                     "duration": r["end"] - r["start"]})
                if m.get("verified", True):
                    marked += 1
    msg = f"Found {plural(len(ranges), 'highlight')}: " + "; ".join(lines)
    if mark:
        msg += f". Marked {marked} of {len(ranges)} in yellow; adjust them, then say 'make shorts from my markers'."
    return {"message": msg, "ranges": ranges, "marked": marked}


def op_make(ctx: Context, ranges=None, source: str = "auto", count: int = 3, min_seconds: float = 20.0,
            max_seconds: float = 60.0, ratio: str = "9:16", reframe: str = "center", focus: float = 0.5,
            name: str | None = None, export: bool = False, preset: str | None = None,
            output_dir: str | None = None, start_queue: bool = False, open_first: bool = False) -> dict:
    """The whole job: choose ranges, make one vertical sequence per range, verify each, optionally queue exports."""
    rn, rd, W, H = parse_ratio(ratio)
    reframe = (reframe or "center").lower()
    if reframe not in ("center", "auto"):
        raise SkillError("reframe must be center or auto")
    focus = num(focus, 0.5)
    if focus is None or not 0.0 <= focus <= 1.0:
        raise SkillError("focus is where the speaker stands across the picture: 0 is left, 0.5 centre, 1 right")
    tl = ctx.timeline(fresh=True)
    sw, sh = int(tl.get("width") or 0), int(tl.get("height") or 0)
    if sw and sh and abs(sw / sh - W / H) < 0.01:
        raise SkillError(f"{tl['name']} is already {ratio}; use sequences or cut it by hand")
    chosen, how = choose_ranges(ctx, ranges, source, count if not ranges else 3, min_seconds, max_seconds)
    if len(chosen) > MAX_SHORTS:
        raise SkillError(f"that is {len(chosen)} shorts; I make at most {MAX_SHORTS} at a time")
    base = (name or "").strip() or tl["name"]
    preset_path = out_dir = None
    if export:
        preset_path = resolve_preset(preset)          # fail now, before any sequence is made
        out_dir = (output_dir or "").strip() or _first_media_dir(tl).rstrip("/") + "/Shorts"
    if (len(chosen) > 1 or export) and not ctx.approved:
        details = describe(chosen) + [f"Each becomes its own {W}x{H} sequence; {tl['name']} is not changed."]
        if export:
            details.append(f"Then queued in Media Encoder with {os.path.basename(preset_path)} into {out_dir}.")
        raise NeedsApproval(f"Make {plural(len(chosen), 'vertical short')} from {tl['name']}", details)

    steps, plan = [], []
    for i, r in enumerate(chosen, 1):
        nm = short_name(base, i, r.get("title", ""))
        auto = reframe == "auto"
        steps.append(("nimbusShortsMake", {"specJson": _json({
            "sourceId": tl["id"], "start": r["start"], "end": r["end"],
            "name": (nm + " " + TEMP_TAG) if auto else nm,
            "width": 0 if auto else W, "height": 0 if auto else H, "focus": focus,
            "activate": False})}))
        plan.append((nm, r))
    ctx.progress(f"Making {plural(len(steps), 'short')}")
    made, failures = [], []
    with ctx.group("Make vertical shorts"):
        if reframe == "auto":
            # Auto Reframe works on the open sequence, so each short is made and reframed one after the other.
            rows = []
            for step in steps:
                try:
                    rows.append(ctx.pp(*step, timeout=300))
                except SkillError as e:
                    if str(e) == "stopped":
                        raise
                    rows.append({"ok": False, "error": str(e)})
        else:
            rows = ctx.batch(steps, stop_on_error=False, timeout=60 + 90 * len(steps))
        for (nm, r), row in zip(plan, rows):
            if not isinstance(row, dict) or row.get("ok") is False or "id" not in row:
                failures.append(f"{nm}: {(row or {}).get('error', 'no answer')}")
                continue
            ctx.steps += int(row.get("undoSteps", 1))
            if reframe == "auto":
                row = _auto_reframe(ctx, row, nm, tl, W, H, rn, rd, focus)
            made.append(dict(row, planned=r))
        ctx.stale()

    # the ones Premiere says are not fully right
    soft = [f"{m['name']}: {p}" for m in made for p in (m.get("problems") or [])]
    queued = None
    if export and made:
        queued = ctx.pp("nimbusShortsQueue", {"specJson": _json({"ids": [m["id"] for m in made], "presetPath": preset_path,
                                                               "outputDir": out_dir, "start": bool(start_queue)})}, timeout=120)
    if open_first and made:
        ctx.pp("nimbusShortsOpen", {"id": made[0]["id"]})

    if not made:
        raise SkillError("could not make any short: " + "; ".join(failures))
    total = sum(m["seconds"] for m in made)
    msg = f"Made {plural(len(made), 'vertical short')} ({W}x{H}, {fmt_time(total)} in all) from {tl['name']}: "
    msg += "; ".join(f"{m['name']} ({fmt_time(m['planned']['start'])} to {fmt_time(m['planned']['end'])})" for m in made) + "."
    pics = sum(m.get("scaled", 0) for m in made)
    if reframe != "auto":
        msg += f" Scaled {plural(pics, 'clip')} to fill the frame" + (", shifted toward the speaker" if abs(focus - 0.5) > 0.01 else ", centred") + "."
    if how == "transcript":
        msg += " Picked from the transcript (hooks, questions and finished thoughts)."
    if queued:
        msg += (f" Queued {queued['queued']} in Media Encoder into {out_dir}" + (" and started it." if queued.get("started") else
                " (it is not rendering until you press Start Queue)."))
        soft += queued.get("problems") or []
    if failures:
        msg += " Failed: " + "; ".join(failures) + "."
    if soft:
        msg += " Check: " + "; ".join(soft[:3]) + "."
    return {"message": msg, "shorts": [{k: m.get(k) for k in ("id", "name", "width", "height", "seconds", "scaled", "verified")}
                                       for m in made], "failures": failures, "queued": (queued or {}).get("queued", 0),
            "verified": not failures and not soft and all(m.get("verified") for m in made)}


def _json(o) -> str:
    return json.dumps(o)


def _auto_reframe(ctx: Context, row: dict, final_name: str, tl: dict, W: int, H: int, rn: int, rd: int, focus: float) -> dict:
    """Premiere's Auto Reframe on the temporary 16:9 copy (it follows the subject). If it is unavailable or fails, the
    copy is resized and centre-cropped instead. The temporary copy is removed once the real one exists."""
    tmp_id = row["id"]
    ctx.progress("Auto Reframe is following the subject")
    try:
        if not (rn and rd):
            raise SkillError("Auto Reframe needs a whole-number ratio")
        ctx.pp("nimbusShortsOpen", {"id": tmp_id})
        a = ctx.pp("autoReframeSequence", {"paramsJson": _json({"numerator": rn, "denominator": rd, "motionPreset": "default",
                                                              "sourceSequenceID": tmp_id, "newName": final_name,
                                                              "useNestedSequences": False})}, timeout=1800)
        if not a.get("verified"):
            raise SkillError("Auto Reframe could not be verified")
        ctx.steps += 1
        ctx.pp("nimbusShortsDeleteTemp", {"id": tmp_id, "tag": TEMP_TAG})
        ctx.pp("nimbusShortsOpen", {"id": tl["id"]})
        return dict(row, id=a["sequenceID"], name=a["sequenceName"], width=a["frameSizeHorizontal"],
                    height=a["frameSizeVertical"], scaled=0, verified=True, problems=[])
    except SkillError as e:
        try:
            ctx.pp("nimbusShortsRename", {"id": tmp_id, "newName": final_name})
            r = ctx.pp("nimbusShortsReshape", {"specJson": _json({"id": tmp_id, "sourceId": tl["id"], "width": W, "height": H,
                                                                  "focus": focus})})
            ctx.steps += int(r.get("undoSteps", 1))
            ctx.pp("nimbusShortsOpen", {"id": tl["id"]})
            return dict(row, name=r["name"], width=r["width"], height=r["height"], scaled=r["scaled"],
                        verified=r.get("verified", False), problems=[f"Auto Reframe was not used ({e}); centre crop instead"]
                        + list(r.get("problems") or []))
        except SkillError as e2:
            return dict(row, verified=False, problems=[f"Auto Reframe failed ({e}) and so did the centre crop ({e2})"])


# ================================================================ instant commands

@command("shorts_make",
         r"(?:make|create|cut|generate|pull|get)(?: me)?(?: (?P<n>{num}))? (?:vertical |9:16 )?shorts?(?: from (?:this|it|the (?:sequence|timeline|video)|my (?:sequence|timeline|video)))?",
         r"(?:cut|turn|chop) (?:this|it|the (?:sequence|timeline|video)) into (?:(?P<n2>{num}) )?(?:vertical )?shorts?",
         r"(?:make|create) (?:a )?(?:vertical )?(?:short|reel|tiktok)s? from (?:this|it|the (?:sequence|timeline|video))",
         examples=["make 3 shorts", "make shorts from this", "cut this into five vertical shorts",
                   "create a vertical short from the video"])
def shorts_make_cmd(ctx, n=None, n2=None):
    k = num(n or n2)
    return op_make(ctx, count=int(k) if k else 3)["message"]


@command("shorts_inout",
         r"(?:make|create|cut) (?:a )?(?:vertical )?(?:short|reel) (?:from|of|between) (?:my |the )?(?:in and out(?: points?)?|in/out(?: points?)?|marked (?:range|part|section)|selected range)",
         r"(?:turn|make) (?:the )?(?:marked|selected) (?:range|part|section) into a (?:vertical )?short",
         examples=["make a short from my in and out", "make a vertical short from the marked range",
                   "turn the marked section into a short"])
def shorts_inout_cmd(ctx):
    return op_make(ctx, source="inout")["message"]


@command("shorts_markers",
         r"(?:make|create|cut) (?:vertical )?shorts? from (?:my |the )?(?:range )?markers",
         r"(?:turn|make) (?:my |the )?(?:range )?markers into (?:vertical )?shorts?",
         examples=["make shorts from my markers", "turn my markers into shorts", "create shorts from the range markers"])
def shorts_markers_cmd(ctx):
    return op_make(ctx, source="markers")["message"]


@command("shorts_find",
         r"(?:find|suggest|show|pick|what are)(?: me)?(?: the)?(?: (?P<n0>{num}))?(?: (?:best|top))?(?: (?P<n>{num}))? (?:moments|highlights|clips)(?: for shorts)?(?: in this| from this)?",
         r"(?:find|suggest|pick) (?:(?P<n2>{num}) )?(?:good )?(?:shorts|short ideas|clips for shorts)",
         examples=["find the best moments", "suggest 5 shorts", "find highlights for shorts"])
def shorts_find_cmd(ctx, n=None, n0=None, n2=None):
    k = num(n or n0 or n2)
    return op_find(ctx, count=int(k) if k else 5)["message"]


@command("shorts_mark",
         r"(?:mark|flag|tag|highlight)(?: the)?(?: (?P<n0>{num}))?(?: (?:best|top))?(?: (?P<n>{num}))? (?:moments|highlights|clips)(?: for shorts)?",
         examples=["mark the best moments", "mark the top 5 highlights", "flag highlights for shorts"])
def shorts_mark_cmd(ctx, n=None, n0=None):
    k = num(n or n0)
    return op_find(ctx, count=int(k) if k else 5, mark=True)["message"]


# ================================================================ AI tools

@tool("shorts_make",
      "Turn parts of the open sequence into separate vertical (9:16) shorts: one new sequence per short, named, filled to the "
      "frame, original untouched. Give exact ranges, or let it use the range markers, the in/out range, or pick the best "
      "moments from the transcript (hooks, questions, finished thoughts, 20-60 s). Can queue them in Media Encoder.",
      {"ranges": "list of {start, end, title} in seconds or 'm:ss' (or ['1:20-2:05']); omit to choose automatically",
       "source": "auto|markers|inout|transcript - where ranges come from when none are given",
       "count": "number of shorts to pick from the transcript (default 3, max 12)",
       "min_seconds": "shortest short when picking (default 20)", "max_seconds": "longest short when picking (default 60)",
       "ratio": "9:16 (default), 4:5 or 1:1", "reframe": "center (fast crop) | auto (Premiere Auto Reframe follows the subject, slow)",
       "focus": "0..1 where the speaker is across the picture for center crops: 0.5 centre (default), 0.3 left third",
       "name": "base name for the sequences (default: the source sequence name)",
       "export": "true to queue each short in Media Encoder", "preset": "export preset name or .epr path (default Match Source - High bitrate)",
       "output_dir": "folder for the exports (default: a Shorts folder beside the source media)",
       "start_queue": "true to start the Media Encoder queue now"},
      keywords=["shorts", "reels", "tiktok", "vertical", "9:16", "highlights", "clips", "social", "reframe", "export"])
def shorts_make_tool(ctx, ranges=None, source="auto", count=3, min_seconds=20, max_seconds=60, ratio="9:16",
                     reframe="center", focus=0.5, name=None, export=False, preset=None, output_dir=None, start_queue=False):
    return op_make(ctx, ranges, source, int(num(count, 3)), num(min_seconds, 20.0), num(max_seconds, 60.0), ratio,
                   reframe, focus, name, bool(export), preset, output_dir, bool(start_queue))


@tool("shorts_find",
      "Suggest the best moments of the open sequence for shorts, from the transcript (hooks, questions, punchlines, "
      "self-contained 20-60 s). Changes nothing unless mark=true, which adds yellow range markers the editor can adjust.",
      {"count": "how many (default 5)", "min_seconds": "shortest (default 20)", "max_seconds": "longest (default 60)",
       "mark": "true to add a range marker on each"},
      keywords=["highlights", "best moments", "shorts", "hooks", "viral", "clips"])
def shorts_find_tool(ctx, count=5, min_seconds=20, max_seconds=60, mark=False):
    return op_find(ctx, int(num(count, 5)), num(min_seconds, 20.0), num(max_seconds, 60.0), bool(mark))
