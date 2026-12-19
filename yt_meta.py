"""YouTube metadata from a video's own words: chapters, description, tags, pinned comment, title ideas.

Local only. Words come from faster-whisper on this PC (video.transcribe), or from a transcript file (.json words,
.srt, .vtt, .txt). The result is text for the clipboard or a file. Nothing is uploaded, ever.

Language-model help is optional and injected (`llm(prompt) -> str`): without it every function still works from
plain text statistics, with plainer wording. A small JSON log of which titles you picked (and their click-through
rate) nudges later suggestions toward what has worked for you.

CLI:  python3 yt_meta.py chapters|titles|all FILE [--out DIR] [--no-copy] [--links URL ...]
      python3 yt_meta.py pick "Title text" [--ctr 7.5]
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"

if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config")), "nimbus")
LOG_PATH = os.path.join(CONFIG_DIR, "yt_meta_log.json")
MAX_LOG = 400
_lock = threading.Lock()

MIN_CHAPTER = 10.0       # YouTube ignores chapters shorter than 10 s
MIN_CHAPTERS = 3         # and needs at least three, the first at 0:00

STOP = set("""a about above after again all also am an and any are as at be because been before being below between both
but by can could did do does doing down during each few for from further had has have having he her here hers him his how
i if in into is it its itself just let like me more most my no nor not now of off on once only or other our out over own
really same she should so some such than that the their them then there these they this those through to too under until
up very was we were what when where which while who why will with would you your yours yeah okay ok um uh gonna kinda
sort thing things stuff got get going go know want one two make way well actually basically right see look us""".split())


class MetaError(Exception):
    pass


# ================================================================ transcript in

def load_transcript(path: str, progress=None, stopped=None) -> list[dict]:
    """Word list [{w, s, e}] for a media file (local Whisper) or a transcript file (.json/.srt/.vtt/.txt)."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise MetaError(f"no such file: {path}")
    ext = p.suffix.lower()
    if ext in (".srt", ".vtt"):
        return words_from_cues(p.read_text(encoding="utf-8", errors="replace"))
    if ext == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
        words = data.get("words") if isinstance(data, dict) else data
        if not isinstance(words, list) or not all(isinstance(w, dict) and "w" in w and "s" in w for w in words):
            raise MetaError("that JSON is not a word list [{w, s, e}]")
        return [{"w": str(w["w"]), "s": float(w["s"]), "e": float(w.get("e", w["s"]))} for w in words]
    if ext == ".txt":
        return words_from_text(p.read_text(encoding="utf-8", errors="replace"))
    import video  # heavy, and only needed for real media
    try:
        return video.transcribe(str(p), progress, stopped)
    except video.VideoError as e:
        raise MetaError(str(e)) from e


_TS = re.compile(r"(?:(\d+):)?(\d+):(\d+)[.,](\d+)")


def _secs(m) -> float:
    h, mi, s, ms = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(s) + int(ms.ljust(3, "0")[:3]) / 1000


def words_from_cues(text: str) -> list[dict]:
    """SRT/VTT cues -> words, timed evenly inside each cue."""
    out = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        lines = [l for l in block.strip().split("\n") if l.strip()]
        for i, l in enumerate(lines):
            if "-->" in l:
                a, b = l.split("-->", 1)
                ma, mb = _TS.search(a), _TS.search(b)
                if not (ma and mb):
                    break
                s, e = _secs(ma), _secs(mb)
                toks = re.sub(r"<[^>]+>", "", " ".join(lines[i + 1:])).split()
                for k, t in enumerate(toks):
                    out.append({"w": t, "s": round(s + (e - s) * k / len(toks), 3), "e": round(s + (e - s) * (k + 1) / len(toks), 3)})
                break
    if not out:
        raise MetaError("no timed text found in that subtitle file")
    return out


def words_from_text(text: str, wps: float = 2.6) -> list[dict]:
    """Plain text has no times: spread words at a speaking pace so chapters stay in proportion."""
    toks = text.split()
    if not toks:
        raise MetaError("the transcript is empty")
    return [{"w": t, "s": round(i / wps, 3), "e": round((i + 1) / wps, 3)} for i, t in enumerate(toks)]


# ================================================================ chapters

def sentences(words: list[dict], gap: float = 0.9) -> list[dict]:
    """Group words into sentences [{s, e, text}] by end punctuation or a pause."""
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        if nxt is None or re.search(r"[.!?]$", w["w"]) or nxt["s"] - w["e"] > gap or len(cur) >= 45:
            out.append({"s": cur[0]["s"], "e": cur[-1]["e"], "text": " ".join(x["w"] for x in cur)})
            cur = []
    return out


def _terms(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z][a-z'\-]{2,}", text.lower()) if t not in STOP]


def _cos(a: Counter, b: Counter) -> float:
    dot = sum(v * b.get(k, 0) for k, v in a.items())
    na, nb = math.sqrt(sum(v * v for v in a.values())), math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def fmt_ts(sec: float, long: bool | None = None) -> str:
    """YouTube timestamp: M:SS, or H:MM:SS once the video passes an hour."""
    sec = int(sec)
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if (h or long) else f"{m}:{s:02d}"


def target_count(duration: float) -> int:
    """Roughly one chapter per 1.5-4 minutes, never fewer than YouTube's minimum."""
    if duration < 3 * MIN_CHAPTER:
        return 0
    return max(MIN_CHAPTERS, min(20, round(duration / (150 if duration < 1200 else 240))))


def find_chapters(words: list[dict], count: int | None = None, llm=None) -> list[dict]:
    """[{t, title}] starting at 0. Boundaries come from topic shifts and pauses; titles from the model if given."""
    if not words:
        raise MetaError("the transcript is empty")
    sents = sentences(words)
    duration = words[-1]["e"]
    n = count if count is not None else target_count(duration)
    if n < MIN_CHAPTERS or len(sents) < MIN_CHAPTERS * 2:
        raise MetaError("too short for chapters (YouTube needs 3, each at least 10 seconds)")
    # score each gap between sentences: vocabulary change across a window, plus a bonus for a long pause
    win = max(2, min(8, len(sents) // (n * 2) or 2))
    cand = []
    for i in range(win, len(sents) - win + 1):
        a = Counter(t for s in sents[i - win:i] for t in _terms(s["text"]))
        b = Counter(t for s in sents[i:i + win] for t in _terms(s["text"]))
        pause = max(0.0, sents[i]["s"] - sents[i - 1]["e"])
        cand.append((1 - _cos(a, b) + min(pause, 3.0) * 0.15, sents[i]["s"], i))
    chosen: list[float] = [0.0]
    min_gap = max(MIN_CHAPTER, duration / (n * 2.5))
    for score, t, _ in sorted(cand, reverse=True):
        if len(chosen) >= n:
            break
        if all(abs(t - c) >= min_gap for c in chosen) and duration - t >= MIN_CHAPTER:
            chosen.append(t)
    if len(chosen) < MIN_CHAPTERS:  # a very uniform talk: fall back to even splits
        chosen = [duration * k / n for k in range(n)]
        chosen[0] = 0.0
    chosen = sorted(chosen)
    bounds = chosen + [duration + 1]
    chapters = []
    for k, t in enumerate(chosen):
        text = " ".join(s["text"] for s in sents if bounds[k] <= s["s"] < bounds[k + 1])
        chapters.append({"t": round(t, 1), "title": heuristic_title(text, k == 0), "text": text})
    if llm:
        names = _llm_titles(llm, chapters)
        if names:
            for c, name in zip(chapters, names):
                c["title"] = name
    return chapters


def heuristic_title(text: str, first: bool = False) -> str:
    """Top recurring words as a short label; the opening chapter is simply 'Intro'."""
    if first:
        return "Intro"
    top = [w for w, _ in Counter(_terms(text)).most_common(3)]
    return " ".join(w.capitalize() for w in top[:3]) or "Next part"


def _llm_titles(llm, chapters) -> list[str] | None:
    body = "\n".join(f"{i + 1}. {c['text'][:600]}" for i, c in enumerate(chapters))
    raw = _safe_llm(llm, "Give each numbered video section a YouTube chapter title: 2 to 6 words, plain, no emoji, no "
                         f"trailing punctuation, the first one 'Intro' if it is a greeting. Reply with a JSON list of {len(chapters)} strings only.\n\n" + body)
    arr = _json_in(raw)
    if isinstance(arr, list) and len(arr) == len(chapters) and all(isinstance(x, str) and x.strip() for x in arr):
        return [re.sub(r"\s+", " ", x).strip(" .:-")[:60] for x in arr]
    return None


def chapters_block(chapters: list[dict]) -> str:
    """The chapter list as YouTube wants it pasted into a description."""
    if len(chapters) < MIN_CHAPTERS or chapters[0]["t"] != 0:
        raise MetaError("YouTube chapters need at least 3 entries, the first at 0:00")
    long = chapters[-1]["t"] >= 3600
    return "\n".join(f"{fmt_ts(c['t'], long)} {c['title']}" for c in chapters)


# ================================================================ description, tags, comment

URL = re.compile(r"https?://[^\s)>\]]+|\b(?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|app|co|tv|me|in|ai)(?:/[^\s,;)]*)?\b", re.I)


def spoken_links(words: list[dict]) -> list[str]:
    """Links said or captioned in the video (e.g. 'github.com/you/repo'), for the description."""
    text = " ".join(w["w"] for w in words)
    seen, out = set(), []
    for m in URL.findall(text):
        m = m.rstrip(".,!?")
        link = m if m.lower().startswith("http") else "https://" + m
        if link.lower() not in seen:
            seen.add(link.lower())
            out.append(link)
    return out[:10]


def keywords(words_or_text, n: int = 12) -> list[str]:
    text = words_or_text if isinstance(words_or_text, str) else " ".join(w["w"] for w in words_or_text)
    toks = _terms(text)
    uni = Counter(toks)
    bi = Counter(f"{a} {b}" for a, b in zip(toks, toks[1:]))
    scored = [(c * 2.0, p) for p, c in bi.items() if c >= 2] + [(c, w) for w, c in uni.items() if c >= 2]
    out: list[str] = []
    for _, k in sorted(scored, reverse=True):
        if not any(k in o or o in k for o in out):
            out.append(k)
        if len(out) >= n:
            break
    return out or [w for w, _ in uni.most_common(n)]


def make_tags(words: list[dict], limit: int = 480) -> list[str]:
    """Tags within YouTube's 500 character budget (commas count)."""
    tags, used = [], 0
    for k in keywords(words, 20):
        if used + len(k) + 1 > limit:
            break
        tags.append(k)
        used += len(k) + 1
    return tags


def summary_text(words: list[dict], llm=None, max_sents: int = 3) -> str:
    sents = sentences(words)
    if llm:
        raw = _safe_llm(llm, "Write a 2 to 3 sentence YouTube video description opening in plain English from this "
                             "transcript. No hype, no emoji, no hashtags.\n\n" + " ".join(s["text"] for s in sents)[:6000])
        if raw and raw.strip():
            return raw.strip()
    # pick the sentences richest in the video's main keywords, in original order
    top = Counter(_terms(" ".join(s["text"] for s in sents)))
    ranked = sorted(range(len(sents)), key=lambda i: -sum(top[t] for t in set(_terms(sents[i]["text"]))) / (1 + len(sents[i]["text"].split()) ** 0.5))
    pick, seen = [], set()
    for i in ranked:  # skip repeats (a line said twice) and fragments
        key = sents[i]["text"].lower()
        if len(key.split()) >= 5 and key not in seen:
            seen.add(key)
            pick.append(i)
        if len(pick) >= max_sents:
            break
    pick.sort()
    return " ".join(sents[i]["text"] for i in pick) or sents[0]["text"]


def make_description(words: list[dict], chapters: list[dict], links: list[str] | None = None, llm=None) -> str:
    parts = [summary_text(words, llm)]
    all_links = list(dict.fromkeys((links or []) + spoken_links(words)))
    if all_links:
        parts.append("Links:\n" + "\n".join(all_links))
    if len(chapters) >= MIN_CHAPTERS:
        parts.append("Chapters:\n" + chapters_block(chapters))
    tags = ["#" + re.sub(r"\W+", "", k.title()) for k in keywords(words, 3)]
    parts.append(" ".join(t for t in tags if len(t) > 1))
    return "\n\n".join(p for p in parts if p.strip())


def pinned_comment(chapters: list[dict], links: list[str] | None = None) -> str:
    long = bool(chapters) and chapters[-1]["t"] >= 3600
    lines = ["Thanks for watching! Jump to a part:"]
    lines += [f"{fmt_ts(c['t'], long)} {c['title']}" for c in chapters[1:6]]
    if links:
        lines.append(f"Links: {links[0]}")
    lines.append("What should I cover next? Tell me below.")
    return "\n".join(lines)


# ================================================================ title / thumbnail ideas + pick log

def _load_log() -> dict:
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d.setdefault("shown", [])
    d.setdefault("picks", [])
    return d


def _save_log(d: dict) -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    d["shown"], d["picks"] = d["shown"][-MAX_LOG:], d["picks"][-MAX_LOG:]
    tmp = LOG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, LOG_PATH)


def log_shown(video: str, concepts: list[dict]) -> None:
    with _lock:
        d = _load_log()
        d["shown"].append({"at": int(time.time()), "video": os.path.basename(video), "titles": [c["title"] for c in concepts]})
        _save_log(d)


def log_pick(title: str, ctr: float | None = None, video: str = "") -> dict:
    """Record the title you went with, and later its click-through rate (percent) when you know it."""
    title = title.strip()
    if not title:
        raise MetaError("which title?")
    with _lock:
        d = _load_log()
        for p in reversed(d["picks"]):  # same title again: add the CTR to it
            if p["title"].lower() == title.lower():
                if ctr is not None:
                    p["ctr"] = float(ctr)
                _save_log(d)
                return p
        entry = {"at": int(time.time()), "title": title, "video": os.path.basename(video), "ctr": None if ctr is None else float(ctr)}
        d["picks"].append(entry)
        _save_log(d)
        return entry


def style_of(title: str) -> set[str]:
    """Features of a title that can be learned from: number, question, how, brackets, caps word, short/long."""
    f = set()
    if re.search(r"\d", title):
        f.add("number")
    if "?" in title:
        f.add("question")
    if re.match(r"(?i)how\b", title):
        f.add("how")
    if re.search(r"[\[(]", title):
        f.add("brackets")
    if re.search(r"\b[A-Z]{3,}\b", title):
        f.add("caps")
    f.add("short" if len(title) <= 45 else "long")
    return f


def bias_profile() -> dict:
    """What has worked: style features and words weighted by picks, scaled by CTR relative to your average."""
    picks = _load_log()["picks"]
    ctrs = [p["ctr"] for p in picks if p.get("ctr") is not None]
    mean = sum(ctrs) / len(ctrs) if ctrs else None
    style, word = Counter(), Counter()
    for p in picks:
        w = 1.0 if p.get("ctr") is None or not mean else max(0.2, min(3.0, p["ctr"] / mean))
        for f in style_of(p["title"]):
            style[f] += w
        for t in set(_terms(p["title"])):
            word[t] += w
    return {"style": dict(style), "words": dict(word), "picks": len(picks),
            "best": [p["title"] for p in sorted((p for p in picks if p.get("ctr") is not None), key=lambda p: -p["ctr"])[:5]]}


def bias_score(title: str, profile: dict) -> float:
    if not profile.get("picks"):
        return 0.0
    s = sum(profile["style"].get(f, 0) for f in style_of(title)) / profile["picks"]
    s += sum(profile["words"].get(t, 0) for t in set(_terms(title))) / profile["picks"]
    return s


def title_ideas(words: list[dict], n: int = 10, llm=None, video: str = "") -> list[dict]:
    """n concepts [{title, thumbnail}], best guesses first. Past picks (see log_pick) bias the order and the prompt."""
    profile = bias_profile()
    concepts = None
    if llm:
        hint = ""
        if profile["picks"]:
            hint = ("\nThe creator's past winners (higher click-through): " + "; ".join(profile["best"] or ["(no CTR yet)"]) +
                    "\nFavoured styles: " + ", ".join(k for k, _ in Counter(profile["style"]).most_common(3)) + ".")
        raw = _safe_llm(llm, f"Give {n} different YouTube title ideas, each with a thumbnail concept (text overlay of at most 4 "
                             "words plus the visual in one short sentence), from this transcript. Titles under 60 characters, "
                             "honest, no clickbait lies." + hint + " Reply with a JSON list of {\"title\", \"thumbnail\"} only.\n\n"
                             + " ".join(w["w"] for w in words)[:7000])
        arr = _json_in(raw)
        if isinstance(arr, list):
            concepts = [{"title": str(x["title"]).strip(), "thumbnail": str(x.get("thumbnail", "")).strip()}
                        for x in arr if isinstance(x, dict) and str(x.get("title", "")).strip()]
    if not concepts:
        concepts = _template_titles(words, n * 2)
    seen, uniq = set(), []
    for c in concepts:
        if c["title"].lower() not in seen:
            seen.add(c["title"].lower())
            uniq.append(c)
    uniq.sort(key=lambda c: -bias_score(c["title"], profile))  # stable: equal scores keep their order
    out = uniq[:n]
    if video:
        log_shown(video, out)
    return out


def _template_titles(words: list[dict], n: int) -> list[dict]:
    kw = [k.title() for k in keywords(words, 6)] or ["This"]
    a, b = kw[0], kw[1] if len(kw) > 1 else kw[0]
    t = [
        (f"How {a} Actually Works", f"Big text: {a.upper()}. Close-up of the main subject, arrow pointing at the key part"),
        (f"{a} in 10 Minutes", f"Big text: 10 MIN. You on the left, {a} on the right"),
        (f"I Tried {a} So You Don't Have To", "Big text: TRIED IT. Your face reacting, result in the background"),
        (f"The Truth About {a}", f"Big text: THE TRUTH. Dark background, {a} crossed out or highlighted"),
        (f"5 {a} Mistakes to Avoid", "Big text: 5 MISTAKES. Red cross over the common wrong way"),
        (f"{a} vs {b}: Which Is Better?", f"Big text: {a.upper()} VS {b.upper()}. Split screen of both"),
        (f"Why {a} Matters More Than You Think", "Big text: WHY? Single bold object, high contrast"),
        (f"{a}: A Beginner's Guide", "Big text: BEGINNERS. Clean step-by-step screenshot"),
        (f"Stop Doing {a} Wrong", "Big text: STOP. You with a hand up, wrong approach on screen"),
        (f"{a} Explained Simply", f"Big text: EXPLAINED. Diagram of {a} with two labels"),
        (f"What Nobody Tells You About {a}", "Big text: SECRET. Half-hidden object, you looking at it"),
        (f"My {a} Setup in 2026", "Big text: MY SETUP. Wide shot of the finished result"),
        (f"{a} and {b}: The Complete Walkthrough", f"Big text: {b.upper()}. Before and after side by side"),
        (f"Can {a} Really Do This?", "Big text: REALLY? Surprised face, the result in focus"),
        (f"The Fastest Way to Learn {a}", "Big text: FASTEST. Stopwatch icon beside the main subject"),
        (f"{a}: What I Learned After a Month", "Big text: 30 DAYS. Calendar behind the subject"),
        (f"Everything About {a} in One Video", "Big text: EVERYTHING. Collage of the key moments"),
        (f"Is {a} Worth It?", "Big text: WORTH IT? Thumbs up and thumbs down halves"),
        (f"{a} Tips Nobody Shows You", "Big text: HIDDEN TIPS. Spotlight on a small detail"),
        (f"{a}, Step by Step", "Big text: STEP BY STEP. Numbered 1-2-3 over the screen"),
    ]
    return [{"title": x, "thumbnail": y} for x, y in t[:n]]


# ================================================================ model plumbing

def default_llm(prompt: str, timeout: float = 90) -> str | None:
    """Optional help from the Claude CLI if it is installed; None means "work without a model"."""
    exe = shutil.which("claude")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-p", prompt], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _safe_llm(llm, prompt: str) -> str | None:
    try:
        return llm(prompt)
    except Exception:  # noqa: BLE001 - a flaky model must never break the plain output
        return None


def _json_in(raw: str | None):
    if not raw:
        return None
    m = re.search(r"\[.*\]", raw, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


# ================================================================ output

def render(chapters, description, tags, comment, concepts) -> str:
    out = []
    if chapters:
        out.append("CHAPTERS\n" + chapters_block(chapters))
    if description:
        out.append("DESCRIPTION\n" + description)
    if tags:
        out.append("TAGS\n" + ", ".join(tags))
    if comment:
        out.append("PINNED COMMENT (draft)\n" + comment)
    if concepts:
        out.append("TITLE AND THUMBNAIL IDEAS\n" + "\n".join(f"{i}. {c['title']}\n   Thumbnail: {c['thumbnail']}" for i, c in enumerate(concepts, 1)))
    return "\n\n".join(out) + "\n"


def build(words: list[dict], what: str = "all", llm=None, links=None, n_titles: int = 10, video: str = "") -> dict:
    """what: chapters | titles | all. Returns the parts and the rendered text."""
    res = {"chapters": [], "description": "", "tags": [], "comment": "", "concepts": []}
    if what in ("chapters", "all"):
        res["chapters"] = find_chapters(words, llm=llm)
        res["description"] = make_description(words, res["chapters"], links, llm)
        res["tags"] = make_tags(words)
        res["comment"] = pinned_comment(res["chapters"], links)
    if what in ("titles", "all"):
        res["concepts"] = title_ideas(words, n_titles, llm, video)
    res["text"] = render(res["chapters"], res["description"], res["tags"], res["comment"], res["concepts"])
    return res


def copy_text(text: str) -> bool:
    """Put text on the clipboard. False if this machine has no way to."""
    try:
        if WIN:
            import winsys
            winsys.clipboard_set(text)
            return True
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["pbcopy"]):
            if shutil.which(cmd[0]):
                subprocess.run(cmd, input=text, text=True, timeout=5, check=True, encoding="utf-8", errors="replace")
                return True
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def save_text(text: str, video: str, out_dir: str = "") -> str:
    p = Path(out_dir).expanduser() if out_dir else Path(video).expanduser().parent
    p.mkdir(parents=True, exist_ok=True)
    dest = p / (Path(video).stem + ".youtube.txt")
    dest.write_text(text, encoding="utf-8")
    return str(dest)


def run(path: str, what: str = "all", out_dir: str = "", copy: bool = True, llm=None, links=None, progress=None, stopped=None) -> dict:
    """Whole job for one file. Writes <name>.youtube.txt next to it (or in out_dir) and copies the text."""
    words = load_transcript(path, progress, stopped)
    res = build(words, what, llm, links, video=path)
    res["file"] = save_text(res["text"], path, out_dir)
    res["copied"] = copy_text(res["text"]) if copy else False
    return res


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="yt_meta", description="YouTube chapters, description and title ideas from a transcript. Uploads nothing.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("chapters", "titles", "all"):
        p = sub.add_parser(name)
        p.add_argument("file")
        p.add_argument("--out", default="")
        p.add_argument("--no-copy", action="store_true")
        p.add_argument("--no-ai", action="store_true", help="skip the Claude CLI; plain statistics only")
        p.add_argument("--links", nargs="*", default=[])
    pk = sub.add_parser("pick")
    pk.add_argument("title")
    pk.add_argument("--ctr", type=float)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "pick":
            print(json.dumps(log_pick(a.title, a.ctr)))
            return 0
        res = run(a.file, a.cmd, a.out, not a.no_copy, None if a.no_ai else default_llm, a.links,
                  progress=lambda t: print(t, file=sys.stderr))
    except MetaError as e:
        print(f"yt_meta: {e}", file=sys.stderr)
        return 1
    print(res["text"])
    print(f"Saved to {res['file']}" + (" and copied to the clipboard" if res["copied"] else ""), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
