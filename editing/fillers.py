"""Fillers: take the ums, uhs, "like"s and "you know"s out of spoken clips, cleanly.

How it works
  1. The clips to clean are the selected ones, else the clip under the playhead (or every clip on the dialogue track).
  2. Each clip's media is transcribed locally (video.transcribe: word timestamps from faster-whisper, cached).
  3. analyze() finds the fillers. Pure hesitations (um, uh, er, hmm) always count. Words that are also real words
     (like, you know, I mean, basically, sentence-initial "so", and the Hinglish matlab/toh/haan/wo/accha/yaani) are
     scored from their surroundings: a comma after them, pauses on either side, what comes before and after. "I like
     pizza" and "do you know him" stay; "it was, like, huge" goes. Everything has a reason in the report.
  4. plan_clip() turns each filler into a cut: it never cuts into a neighbouring word, keeps a natural pause
     (so nothing sounds rushed), snaps to frames, and drops cuts too short to matter.
  5. Dry run = the report only. Removing works on a DUPLICATE of the sequence by default (the original stays as it was);
     in place needs a yes. One ExtendScript call razors, deletes, closes the holes on every dialogue track together
     (picture and sound stay in sync) and adds a short Constant Power crossfade at each audio join. The result is
     read back from Premiere before we say it worked.

Everything that decides what to cut is plain Python below and is unit tested without Premiere.
Premiere work: host/nimbus/fillers.jsx (nimbusFillersDuplicate, nimbusFillersApply).
Limits: Whisper sometimes drops ums when it transcribes; a filler that is not in the transcript cannot be found.
"""
from __future__ import annotations

import json
import re
import string
from dataclasses import dataclass, field

from .core import Context, NeedsApproval, SkillError, command, tool
from .core import track as parse_track

# ================================================================ tunables

PAUSE = 0.15            # a gap this long next to a word counts as a pause (seconds)
SENTENCE_GAP = 0.45     # a gap this long before a word means a new sentence began
KEEP_PAUSE = 0.12       # natural pause left between the words either side of a cut (at least; see _expand)
MIN_CUT_FRAMES = 2      # a cut shorter than this is not worth making
CROSSFADE_FRAMES = 1    # audio crossfade length at each join
MAX_CLIPS = 40          # one request transcribes at most this many clips
LEVELS = ("light", "normal", "aggressive")


# ================================================================ words

_PUNCT = set(string.punctuation) | set("“”‘’…—–।॥¿¡")
_COMMA_END = tuple(",;:…-–—")
_SENT_END = tuple(".?!।")


def clean(word) -> str:
    """'Um,' -> 'um'; keeps apostrophes inside words and Devanagari letters."""
    w = str(word or "").strip().lower().replace("’", "'")
    while w and w[0] in _PUNCT:
        w = w[1:]
    while w and w[-1] in _PUNCT:
        w = w[:-1]
    return w


def _raw_end(word) -> str:
    return str(word or "").strip()[-1:] if str(word or "").strip() else ""


# Pure hesitations: always fillers (unless the user said to keep them).
_HESITATION = re.compile(r"^(?:u+m+|u+h+|u+h+m+|h+m+|m{2,}|e+r+m*|e+h+m+)$")
_HESITATION_HI = {"उम", "उम्म", "हम्म", "उह"}   # उम उम्म हम्म उह


def is_hesitation(w: str) -> bool:
    return bool(_HESITATION.match(w)) or w in _HESITATION_HI


# Hindi/Hinglish fillers, in Latin and Devanagari spellings -> one name.
_HI_ALIASES = {
    "matlab": "matlab", "matlb": "matlab", "मतलब": "matlab",
    "toh": "toh", "तो": "toh",
    "haan": "haan", "haa": "haan", "han": "haan", "haanji": "haan", "हाँ": "haan", "हां": "haan", "हा": "haan",
    "wo": "wo", "woh": "wo", "vo": "wo", "voh": "wo", "वो": "wo", "वह": "wo",
    "accha": "accha", "acha": "accha", "achha": "accha", "achcha": "accha", "अच्छा": "accha",
    "yaani": "yaani", "yani": "yaani", "yaaani": "yaani", "यानी": "yaani", "यानि": "yaani",
}
# Common Hindi words: enough of them in the transcript means the speaker is mixing Hindi in.
_HI_MARKERS = {"hai", "hain", "kya", "nahi", "nahin", "matlab", "toh", "yaar", "aur", "main", "mein", "hum", "mera", "meri",
               "tum", "aap", "kar", "karo", "bhi", "lekin", "kyunki", "abhi", "bahut", "accha", "theek", "samajh", "ho", "tha", "thi",
               "है", "क्या", "नहीं", "और", "मैं"}


def looks_hinglish(words: list[dict]) -> bool:
    """Devanagari anywhere, or at least 3 common Hindi words, means Hindi/Hinglish fillers apply."""
    hits = 0
    for w in words:
        c = clean(w.get("w"))
        if any("ऀ" <= ch <= "ॿ" for ch in c):
            return True
        if c in _HI_MARKERS:
            hits += 1
            if hits >= 3:
                return True
    return False


@dataclass(frozen=True)
class Rule:
    """How to score a word that is only sometimes a filler. Score >= need means filler (need drops by 1 when aggressive)."""
    base: float = 0.0
    comma: float = 0.0            # a comma/dash right after it
    comma_before: float = 0.0     # the word before it ended with a comma
    pause: float = 0.0            # per side that has a pause of PAUSE or more
    pause_after_only: bool = False
    start: float = 0.0            # begins a sentence
    must_start: bool = False      # only counts at a sentence start
    dup: float = 0.0              # the same word right next to it ("wo wo")
    prev_block: frozenset = frozenset()   # these before it mean a real word ("I like", "what I mean")
    prev_penalty: float = 3.0
    next_block: frozenset = frozenset()   # these after it mean a real word ("like this"), unless a comma follows it
    next_penalty: float = 2.0
    prev_boost: frozenset = frozenset()   # these before it point to filler use ("and like", "was like")
    next_boost: frozenset = frozenset()
    boost: float = 1.0
    need: float = 2.0


def _fs(text: str) -> frozenset:
    return frozenset(text.split())


RULES: dict[str, Rule] = {
    "like": Rule(comma=2.5, comma_before=1.5, pause=1.5,
                 prev_block=_fs("i you we they would wouldn't don't didn't do does did to who people kids also might will can could "
                                "should looks look looked looking feel feels felt feeling sounds sound seems seem taste tastes smells "
                                "smell something nothing anything someone somebody much exactly more unlike alike act acts acted acting "
                                "really always never often"),
                 next_block=_fs("this that to these those a an the"), next_penalty=1.5,
                 prev_boost=_fs("and but so or was were is are it's he's she's that's there's i'm they're we're you're then because "
                                "well okay yeah all be been being goes went"),
                 next_boost=_fs("i you we they he she it my what how why oh no yeah okay really so very super totally literally actually")),
    "you know": Rule(base=1.0, comma=2.0, comma_before=1.0, pause=1.0, start=0.5,
                     prev_block=_fs("do did does as if would will can could should don't didn't how who what not never let to might "
                                    "unless when where whether because"), prev_penalty=4.0,
                     next_block=_fs("what how where who why when which whether if that about him her them me us this these those "
                                    "the a an my your his their"), next_penalty=2.0),
    "i mean": Rule(base=1.0, comma=2.0, comma_before=1.0, pause=1.0, start=1.0,
                   prev_block=_fs("what do did does would if you that which they we can could don't didn't should doesn't not as how "
                                  "who when whatever whoever wherever i to"), prev_penalty=4.0,
                   next_block=_fs("it that this what to the for no"), next_penalty=2.0),
    "basically": Rule(base=0.5, comma=2.0, comma_before=1.0, pause=1.0, start=1.0,
                      prev_block=_fs("is are was were be been am it's that's he's she's they're we're i'm you're"), prev_penalty=1.5),
    "so": Rule(base=0.5, comma=2.0, pause=1.5, pause_after_only=True, start=1.0, must_start=True,
               next_block=_fs("much many far that long good bad big little few on"), next_penalty=2.0, need=2.5),
    # Hindi / Hinglish
    "matlab": Rule(base=0.5, comma=2.0, comma_before=1.0, pause=1.0, start=0.5,
                   prev_block=_fs("ka ki ke iska uska iss is kya ye yeh wo woh mera tera inka unka apna iske uske"), prev_penalty=3.0),
    "toh": Rule(comma=2.0, comma_before=1.0, pause=1.0, start=0.5),
    "haan": Rule(comma=1.5, comma_before=1.0, pause=1.0, start=0.5, dup=2.0, need=2.5),
    "wo": Rule(comma=1.5, comma_before=1.0, pause=1.0, dup=2.5, need=2.5),
    "accha": Rule(comma=2.0, comma_before=1.0, pause=1.0, start=0.5, dup=2.0, need=2.5),
    "yaani": Rule(base=1.0, comma=1.5, comma_before=1.0, pause=1.0),
}
HINDI_RULES = {"matlab", "toh", "haan", "wo", "accha", "yaani"}


@dataclass
class Filler:
    i: int                      # first word index
    j: int                      # last word index (a phrase spans several)
    text: str                   # as spoken ("you know")
    canon: str                  # the rule name or "hesitation" or "custom"
    kind: str                   # hesitation | context | hindi | custom
    s: float                    # source seconds
    e: float
    score: float = 99.0
    reason: str = ""


def _features(words, toks, i, j) -> dict:
    n = len(words)
    prev_raw = _raw_end(words[i - 1].get("w")) if i > 0 else ""
    after_raw = _raw_end(words[j].get("w"))
    gb = (words[i]["s"] - words[i - 1]["e"]) if i > 0 else None
    ga = (words[j + 1]["s"] - words[j]["e"]) if j + 1 < n else None
    return {
        "prev": toks[i - 1] if i > 0 else "", "next": toks[j + 1] if j + 1 < n else "",
        "comma_after": after_raw in _COMMA_END, "comma_before": prev_raw in _COMMA_END,
        "start": i == 0 or prev_raw in _SENT_END or (gb is not None and gb >= SENTENCE_GAP),
        "pause_b": gb is not None and gb >= PAUSE, "pause_a": ga is not None and ga >= PAUSE,
        "gb": gb, "ga": ga,
    }


def score(rule: Rule, f: dict, same_nearby: bool = False) -> tuple[float, list[str]]:
    """Score one candidate against its rule. Returns (score, why) where why lists what moved the score."""
    if rule.must_start and not f["start"]:
        return -9.0, ["not at the start of a sentence"]
    s, why = rule.base, []
    if f["comma_after"] and rule.comma:
        s += rule.comma
        why.append("comma after it")
    if f["comma_before"] and rule.comma_before:
        s += rule.comma_before
        why.append("comma before it")
    for side, key in (("before", "pause_b"), ("after", "pause_a")):
        if f[key] and rule.pause and not (rule.pause_after_only and side == "before"):
            s += rule.pause
            why.append(f"pause {side} it")
    if f["start"] and rule.start:
        s += rule.start
        why.append("starts a sentence")
    if same_nearby and rule.dup:
        s += rule.dup
        why.append("repeated")
    if f["prev"] in rule.prev_block:
        s -= rule.prev_penalty
        why.append(f'"{f["prev"]}" before it makes it a real word')
    if f["next"] in rule.next_block and not f["comma_after"]:
        s -= rule.next_penalty
        why.append(f'"{f["next"]}" after it makes it a real word')
    if f["prev"] in rule.prev_boost:
        s += rule.boost
        why.append(f'follows "{f["prev"]}"')
    if f["next"] in rule.next_boost:
        s += rule.boost
        why.append(f'leads into "{f["next"]}"')
    return s, why


def _phrase_tokens(text: str) -> tuple[str, ...]:
    return tuple(t for t in (clean(x) for x in str(text).split()) if t)


def analyze(words: list[dict], level: str = "normal", hinglish="auto", extra=None, keep=None) -> list[Filler]:
    """Find the fillers in a word list [{w, s, e}] (source seconds). level: light = hesitations only; normal = plus the
    context-checked words; aggressive = the same with a lower bar. extra: more words/phrases that are always fillers.
    keep: words/phrases never to remove."""
    level = level if level in LEVELS else "normal"
    toks = [clean(w.get("w")) for w in words]
    use_hi = (looks_hinglish(words) if hinglish in (None, "", "auto") else str(hinglish).lower() in ("true", "1", "yes", "on")) \
        and level != "light"
    extras = sorted({_phrase_tokens(x) for x in (extra or []) if _phrase_tokens(x)}, key=lambda t: -len(t))
    keeps = {_phrase_tokens(x) for x in (keep or []) if _phrase_tokens(x)}
    keep_single = {t[0] for t in keeps if len(t) == 1}
    drop = 1.0 if level == "aggressive" else 0.0
    out: list[Filler] = []
    n, i = len(words), 0
    while i < n:
        c = toks[i]
        if not c:
            i += 1
            continue
        found = None
        # custom phrases first (always fillers)
        for ph in extras:
            if tuple(toks[i:i + len(ph)]) == ph and ph not in keeps:
                found = Filler(i, i + len(ph) - 1, " ".join(ph), "custom", "custom", words[i]["s"], words[i + len(ph) - 1]["e"],
                               99.0, "on your list")
                break
        if not found and is_hesitation(c) and c not in keep_single:
            found = Filler(i, i, c, "hesitation", "hesitation", words[i]["s"], words[i]["e"], 99.0, "a hesitation sound")
        if not found and level != "light":
            phrase = None
            if c == "you" and i + 1 < n and toks[i + 1] == "know":
                phrase = ("you know", 2)
            elif c == "i" and i + 1 < n and toks[i + 1] == "mean":
                phrase = ("i mean", 2)
            elif c in ("like", "basically", "so"):
                phrase = (c, 1)
            elif use_hi and c in _HI_ALIASES:
                phrase = (_HI_ALIASES[c], 1)
            if phrase and (tuple(phrase[0].split()) not in keeps) and (phrase[0] not in keep_single) and c not in keep_single:
                name, ln = phrase
                j = i + ln - 1
                f = _features(words, toks, i, j)
                same = (i > 0 and toks[i - 1] == c) or (j + 1 < n and toks[j + 1] == c)
                sc, why = score(RULES[name], f, same)
                if sc >= RULES[name].need - drop:
                    found = Filler(i, j, " ".join(toks[i:j + 1]), name, "hindi" if name in HINDI_RULES else "context",
                                   words[i]["s"], words[j]["e"], sc, "; ".join(why) or "looks like a filler here")
        if found:
            out.append(found)
            i = found.j + 1
        else:
            i += 1
    return out


# ================================================================ cuts

@dataclass
class Cut:
    start: float                # timeline seconds, on the frame grid
    end: float
    fillers: list = field(default_factory=list)

    @property
    def length(self) -> float:
        return self.end - self.start


def _runs(fillers: list[Filler]) -> list[list[Filler]]:
    """Fillers that sit next to each other ('um uh') are cut as one."""
    runs: list[list[Filler]] = []
    for f in fillers:
        if runs and f.i == runs[-1][-1].j + 1:
            runs[-1].append(f)
        else:
            runs.append([f])
    return runs


def _expand(s: float, e: float, left: float, right: float, keep_pause: float) -> tuple[float, float]:
    """Grow a cut [s, e] into the silence around it, leaving a natural pause between the words either side.
    left/right: the nearest edges of the neighbouring words (or the clip). The pause left is at least keep_pause, or
    half of whatever silence there was if that is longer, and never more than there was."""
    gb, ga = max(0.0, s - left), max(0.0, right - e)
    total = gb + ga
    if total <= 0:
        return s, e
    residual = min(total, max(keep_pause, 0.5 * total))
    remove = total - residual
    return s - remove * gb / total, e + remove * ga / total


def plan_clip(fillers: list[Filler], words: list[dict], clip: dict, fps: float, keep_pause: float = KEEP_PAUSE,
              min_frames: int = MIN_CUT_FRAMES) -> tuple[list[Cut], list[str]]:
    """Cuts (timeline seconds) for one clip. clip: {start, end, inPoint, outPoint, speed}. Fillers outside the clip's
    visible part, or cut by its edge, are skipped. Returns (cuts, notes)."""
    speed = abs(float(clip.get("speed") or 1.0)) or 1.0
    ws, we = float(clip["inPoint"]), float(clip["outPoint"])
    cs, ce = float(clip["start"]), float(clip["end"])
    notes: list[str] = []

    def to_tl(t: float) -> float:
        return cs + (t - ws) / speed

    inside = [f for f in fillers if f.s >= ws - 1e-6 and f.e <= we + 1e-6]
    if len(inside) < len(fillers):
        notes.append(f"{len(fillers) - len(inside)} filler(s) at the edge of the clip left alone")
    cuts: list[Cut] = []
    for run in _runs(inside):
        a, b = run[0], run[-1]
        left = words[a.i - 1]["e"] if a.i > 0 else a.s - 0.3
        right = words[b.j + 1]["s"] if b.j + 1 < len(words) else b.e + 0.3
        left, right = max(left, ws), min(right, we)
        s, e = _expand(a.s, b.e, min(left, a.s), max(right, b.e), keep_pause)
        ts, te = to_tl(s), to_tl(e)
        lo, hi = to_tl(min(left, a.s)), to_tl(max(right, b.e))
        # Snap to frames, never past the neighbouring words and never outside the clip.
        fs, fe = round(ts * fps), round(te * fps)
        if fs / fps < lo - 1e-9:
            fs += 1
        if fe / fps > hi + 1e-9:
            fe -= 1
        fs, fe = max(fs, round(cs * fps)), min(fe, round(ce * fps))
        if fe - fs < min_frames:
            notes.append(f'"{a.text}" at {fmt_t(to_tl(a.s))} is too short to cut')
            continue
        cuts.append(Cut(fs / fps, fe / fps, run))
    return cuts, notes


def union_cuts(cuts: list[Cut], fps: float) -> list[Cut]:
    """Overlapping or touching cuts from different clips become one."""
    out: list[Cut] = []
    for c in sorted(cuts, key=lambda c: (c.start, c.end)):
        if out and c.start <= out[-1].end + 0.5 / fps:
            out[-1].end = max(out[-1].end, c.end)
            out[-1].fillers = out[-1].fillers + c.fillers
        else:
            out.append(Cut(c.start, c.end, list(c.fillers)))
    return out


# ================================================================ formatting

def fmt_t(sec: float) -> str:
    sec = max(0.0, float(sec))
    m, s = divmod(sec, 60)
    return f"{int(m)}:{s:04.1f}"


def fmt_len(sec: float) -> str:
    return f"{sec:.1f} s" if sec >= 1 else f"{round(sec * 1000)} ms"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def tally(fillers: list[Filler]) -> str:
    """'um x6, uh x3, like x2'"""
    counts: dict[str, int] = {}
    for f in fillers:
        counts[f.text] = counts.get(f.text, 0) + 1
    return ", ".join(f"{k} x{v}" for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


# ================================================================ finding the clips

@dataclass
class Target:
    kind: str
    track: int
    clip: dict
    media: str
    partners: list = field(default_factory=list)      # [(kind, track)] holding the same media at the same place


def _same_place(a: dict, b: dict, fps: float) -> bool:
    tol = 1.5 / fps
    return abs(a["start"] - b["start"]) <= tol and abs(a["end"] - b["end"]) <= tol and abs(a["inPoint"] - b["inPoint"]) <= tol


def pick_targets(tl: dict, selected: list[dict], playhead: float, scope: str = "auto", track: str | None = None) -> list[Target]:
    """The speech clips to clean. scope: auto (selected clips, else the clip under the playhead) or sequence (every clip on
    the dialogue track: `track` like A1, else the audio track with the most material). Linked picture/sound is one target."""
    fps = float(tl.get("fps") or 30)
    cands: list[tuple[str, int, dict]] = []
    if scope == "sequence":
        tr = parse_track(track) if track else None
        if tr and tr[0] == "video":
            tracks = [("video", t) for t in tl["tracks"]["video"] if t["index"] == tr[1]]
        elif tr:
            tracks = [("audio", t) for t in tl["tracks"]["audio"] if t["index"] == tr[1]]
        else:
            audio = [("audio", t) for t in tl["tracks"]["audio"] if t["clips"]]
            tracks = [max(audio, key=lambda kt: sum(c["end"] - c["start"] for c in kt[1]["clips"]))] if audio else \
                [("video", t) for t in tl["tracks"]["video"] if t["clips"]][:1]
        if not tracks:
            raise SkillError(f"there is no track {track.upper()}" if track else "the sequence has no clips")
        for kind, t in tracks:
            cands += [(kind, t["index"], c) for c in t["clips"]]
    else:
        for kind in ("audio", "video"):
            cands += [(kind, t["index"], c) for t in tl["tracks"][kind] for c in t["clips"] if c.get("selected")]
        if not cands:
            for kind in ("audio", "video"):
                for t in reversed(tl["tracks"][kind]) if kind == "video" else tl["tracks"][kind]:
                    for c in t["clips"]:
                        if c["start"] - 1e-6 <= playhead < c["end"] - 1e-6 and not cands:
                            cands.append((kind, t["index"], c))
        if not cands:
            raise SkillError("select the clip to clean, or put the playhead over it")
    targets: list[Target] = []
    for kind, ti, c in cands:
        if not c.get("enabled", True):
            continue
        media = c.get("mediaPath") or ""
        if not media:
            continue
        if any(_same_place(t.clip, c, fps) and t.media == media for t in targets):
            continue
        targets.append(Target(kind, ti, c, media))
    if not targets:
        raise SkillError("those clips have no media file to listen to (titles, nested sequences and gaps cannot be transcribed)")
    for t in targets:
        for kind in ("audio", "video"):
            for tr in tl["tracks"][kind]:
                for c in tr["clips"]:
                    if (kind, tr["index"]) != (t.kind, t.track) and (c.get("mediaPath") or "") == t.media and _same_place(t.clip, c, fps):
                        t.partners.append((kind, tr["index"]))
    return targets


def track_label(kind: str, index: int) -> str:
    return ("V" if kind == "video" else "A") + str(index + 1)


def ripple_tracks(tl: dict, targets: list[Target], first_cut: float, fps: float) -> dict:
    """Which tracks the cuts must go through. dialogue: the speech clips' own tracks and their linked partners.
    others: unlocked tracks with later content that has to be cut along to stay in sync. locked: tracks that cannot be
    cut but have content after the first cut (they would drift)."""
    dialogue = {(t.kind, t.track) for t in targets} | {p for t in targets for p in t.partners}
    others, locked, blocked_dialogue = [], [], []
    for kind in ("video", "audio"):
        for tr in tl["tracks"][kind]:
            key = (kind, tr["index"])
            later = any(c["end"] > first_cut + 0.5 / fps for c in tr["clips"])
            if key in dialogue:
                if tr.get("locked"):
                    blocked_dialogue.append(key)
            elif later:
                (locked if tr.get("locked") else others).append(key)
    return {"dialogue": sorted(dialogue, key=lambda k: (k[0] != "video", k[1])), "others": others,
            "locked": locked + blocked_dialogue}


# ================================================================ transcripts

_TRANSCRIBE = None      # tests replace this: fn(path, progress, stopped, language) -> [{w, s, e}]


def transcript(ctx: Context, path: str, language: str = "") -> list[dict]:
    if _TRANSCRIBE is not None:
        return _TRANSCRIBE(path, ctx.progress, ctx.stopped, language)
    import video
    try:
        return video.transcribe(path, progress=ctx.progress, stopped=ctx.stopped, language=language or "")
    except video.VideoError as e:
        raise SkillError(str(e)) from e


# ================================================================ analysis of the timeline

@dataclass
class Analysis:
    targets: list
    fillers: list                  # Filler, in source time, per clip flattened (for counts and the report)
    cuts: list                     # Cut, timeline, merged
    notes: list
    tracks: dict
    fps: float
    names: str = ""

    @property
    def seconds(self) -> float:
        return sum(c.length for c in self.cuts)

    @property
    def found(self) -> list:
        return [f for c in self.cuts for f in c.fillers]


def _bool(v, default=False) -> bool:
    if v is None or v == "":
        return default
    return str(v).strip().lower() in ("true", "1", "yes", "on", "y")


def _list(v) -> list[str]:
    if not v:
        return []
    if isinstance(v, str):
        return [x.strip() for x in re.split(r"[,;/]| and ", v) if x.strip()]
    return [str(x).strip() for x in v if str(x).strip()]


def analyze_timeline(ctx: Context, scope="auto", track=None, level="normal", hinglish="auto", words=None, keep=None,
                     language="", keep_pause=KEEP_PAUSE) -> Analysis:
    tl = ctx.timeline()
    fps = ctx.fps
    targets = pick_targets(tl, ctx.selected("audio") + ctx.selected("video"), float(tl.get("playhead") or 0), scope, track)
    if len(targets) > MAX_CLIPS:
        raise SkillError(f"{len(targets)} clips is a lot to listen to at once; select fewer than {MAX_CLIPS}")
    cache: dict[str, list[dict]] = {}
    all_cuts: list[Cut] = []
    notes: list[str] = []
    for n, t in enumerate(targets, 1):
        ctx.progress(f"Listening to clip {n} of {len(targets)}")
        if t.media not in cache:
            cache[t.media] = transcript(ctx, t.media, language)
        w = cache[t.media]
        fl = analyze(w, level, hinglish, _list(words), _list(keep))
        cuts, nn = plan_clip(fl, w, t.clip, fps, keep_pause)
        all_cuts += cuts
        notes += nn
    cuts = union_cuts(all_cuts, fps)
    first = cuts[0].start if cuts else 0.0
    tracks = ripple_tracks(tl, targets, first, fps)
    names = ", ".join(sorted({t.clip.get("name", "") for t in targets if t.clip.get("name")})[:3])
    return Analysis(targets, [f for c in cuts for f in c.fillers], cuts, notes, tracks, fps, names)


def report_text(a: Analysis, limit: int = 12) -> str:
    where = f' in "{a.names}"' if a.names else ""
    if not a.cuts:
        extra = " Short, soft ums are sometimes missing from the transcript, so a clean result is not a guarantee." if not a.notes else ""
        return f"No filler words found{where}." + (" " + "; ".join(a.notes) + "." if a.notes else "") + extra
    found = a.found
    lines = [f"{_plural(len(found), 'filler')}{where}: {tally(found)}. Cutting them removes {fmt_len(a.seconds)}."]
    shown = []
    for c in a.cuts[:limit]:
        for f in c.fillers[:1]:
            why = f" ({f.reason})" if f.kind != "hesitation" else ""
            shown.append(f'{fmt_t(c.start)} "{f.text}"{why}')
    lines.append("First ones: " + "; ".join(shown) + (f"; +{len(a.cuts) - limit} more." if len(a.cuts) > limit else "."))
    if a.notes:
        lines.append("Skipped: " + "; ".join(a.notes[:4]) + ".")
    return " ".join(lines)


# ================================================================ doing it

def _layout_same(a: dict, b: dict, fps: float) -> bool:
    """Is the copy laid out like the original (same tracks, clips and positions)?"""
    tol = 1.5 / fps
    for kind in ("video", "audio"):
        ta, tb = a["tracks"][kind], b["tracks"][kind]
        if len(ta) != len(tb):
            return False
        for x, y in zip(ta, tb):
            if len(x["clips"]) != len(y["clips"]):
                return False
            for c, d in zip(x["clips"], y["clips"]):
                if abs(c["start"] - d["start"]) > tol or abs(c["end"] - d["end"]) > tol:
                    return False
    return True


def _plan_json(a: Analysis, tracks: list, fade_frames: int) -> str:
    return json.dumps({"ranges": [{"start": round(c.start, 6), "end": round(c.end, 6)} for c in a.cuts],
                       "tracks": [{"type": k, "index": i} for k, i in tracks], "fadeFrames": int(fade_frames)})


def _approval(a: Analysis, ctx_name: str) -> NeedsApproval:
    tr = ", ".join(track_label(*k) for k in a.tracks["dialogue"] + a.tracks["others"])
    why = [f"Remove {_plural(len(a.found), 'filler')} ({tally(a.found)}) from the sequence \"{ctx_name}\" itself, "
           f"{fmt_len(a.seconds)} shorter, rippling {tr}. Undo takes it back."]
    if a.tracks["others"]:
        why.append("Other tracks have content after the first cut, so they are cut along to stay in sync: " +
                   ", ".join(track_label(*k) for k in a.tracks["others"]))
    details = [f'{fmt_t(c.start)}  {fmt_len(c.length)}  "{c.fillers[0].text}"' for c in a.cuts[:12]]
    if len(a.cuts) > 12:
        details.append(f"... and {len(a.cuts) - 12} more")
    return NeedsApproval(" ".join(why) + " To keep the original, ask for a copy instead.", details)


def remove_fillers(ctx: Context, scope="auto", track=None, level="normal", hinglish="auto", words=None, keep=None,
                   language="", duplicate=True, crossfade_frames=CROSSFADE_FRAMES, keep_pause=KEEP_PAUSE, dry_run=False) -> str:
    level = str(level or "normal").lower()
    if level not in LEVELS:
        raise SkillError("level must be light, normal or aggressive")
    a = analyze_timeline(ctx, str(scope or "auto").lower(), track, level, hinglish, words, keep, language, float(keep_pause))
    if dry_run or not a.cuts:
        return report_text(a) + (" Nothing was changed (dry run)." if dry_run and a.cuts else "")
    if a.tracks["locked"]:
        raise SkillError(", ".join(track_label(*k) for k in a.tracks["locked"]) +
                         " is locked and would drift out of sync; unlock it (or lock nothing) and ask again")
    tl = ctx.timeline()
    fps = a.fps
    duplicate = _bool(duplicate, True)
    if not duplicate and not ctx.approved:
        raise _approval(a, tl.get("name", ""))
    before_len, total = float(tl.get("seconds") or 0), a.seconds
    tracks = a.tracks["dialogue"] + a.tracks["others"]
    fade = max(0, int(float(crossfade_frames or 0)))
    copy_name = ""
    with ctx.group("Remove filler words"):
        if duplicate:
            d = ctx.change("nimbusFillersDuplicate", {"suffix": " - no fillers"}, undo_steps=1, timeout=60)
            copy_name = d.get("name", "")
            fresh = ctx.timeline(fresh=True)
            if fresh.get("id") != d.get("id") or not _layout_same(tl, fresh, fps):
                raise SkillError("the copy of the sequence did not open the same as the original; nothing was cut")
        r = ctx.pp("nimbusFillersApply", {"planJson": _plan_json(a, tracks, fade)}, timeout=300)
        ctx.steps += int(r.get("undoSteps") or 0)
        ctx.stale()
        problems = r.get("problems") or []
        if problems:
            where = f' on the copy "{copy_name}"' if duplicate else ""
            raise SkillError("stopped part way" + where + ": " + "; ".join(problems[:3]) +
                             ". Say 'undo everything you just did' to put it back.")
        after = ctx.timeline(fresh=True)
    shrank = before_len - float(after.get("seconds") or 0)
    verified = bool(r.get("verified")) and abs(shrank - total) <= 1.5 / fps + 0.001 * len(a.cuts)
    found = a.found
    msg = f"Removed {_plural(len(found), 'filler')} ({tally(found)}), {fmt_len(total)} shorter"
    msg += f', on a copy named "{copy_name}"; the original is untouched' if duplicate else ""
    f = r.get("fades") or {}
    if fade and f.get("tracks"):
        msg += f". Crossfaded {f.get('applied', 0)} of {len(a.cuts)} joins"
        if f.get("failed"):
            msg += f" ({f['failed']} failed" + (": " + f["note"] if f.get("note") else "") + ")"
    elif fade and not f.get("tracks"):
        msg += ". No audio track to crossfade"
    if not verified:
        msg += f". Check it: the sequence is {fmt_len(shrank)} shorter, expected {fmt_len(total)}"
    return msg + "."


def mark_fillers(ctx: Context, scope="auto", track=None, level="normal", hinglish="auto", words=None, keep=None, language="") -> str:
    """Drop a sequence marker on every filler so the user can review them in the timeline before cutting."""
    a = analyze_timeline(ctx, str(scope or "auto").lower(), track, str(level or "normal").lower(), hinglish, words, keep, language)
    if not a.cuts:
        return report_text(a)
    steps = []
    for c in a.cuts:
        f = c.fillers[0]
        steps.append(("addSequenceMarker", {
            "time": round(c.start, 4), "name": "filler: " + f.text, "comment": f.reason, "duration": round(c.length, 4)}))
    with ctx.group("Mark filler words"):
        res = ctx.batch(steps, stop_on_error=False)
        ctx.steps += len(steps)
    bad = [r for r in res if isinstance(r, dict) and r.get("ok") is False]
    msg = f"Marked {_plural(len(steps) - len(bad), 'filler')} ({tally(a.found)})"
    return msg + (f"; {len(bad)} markers failed" if bad else "") + ". Remove them or ask me to cut the fillers."


# ================================================================ instant commands

_FILLER_WORDS = r"(?:filler words?|fillers?|filler sounds?)"
_UMS = r"(?:ums?|uhs?|erms?|ers?|ahs?|hmms?)(?:(?:,| and|,? and) (?:the )?(?:ums?|uhs?|erms?|ers?|ahs?|hmms?))*"
_WHERE = r"(?: (?:from|in|on|out of) (?:this|the|that|my) (?:selected )?(?:clip|clips|selection|video|interview|recording|take|sequence))?"
_VERB = r"(?:remove|cut|delete|take out|get rid of|clean up|strip|kill|clear)"


@command("fillers_remove", rf"{_VERB} (?:all )?(?:of )?(?:the )?{_FILLER_WORDS}{_WHERE}",
         rf"{_VERB} (?:all )?(?:of )?(?:the )?{_FILLER_WORDS} (?:like|including) .+",
         rf"(?:de-?um|clean up) (?:this|the|that) (?:clip|video|interview|recording|take){_WHERE}",
         examples=["remove the filler words", "cut all the filler words from this clip", "clean up the filler words",
                   "get rid of the fillers"])
def fillers_remove_cmd(ctx):
    return remove_fillers(ctx)


@command("fillers_remove_ums", rf"{_VERB} (?:all )?(?:of )?(?:the )?{_UMS}{_WHERE}",
         examples=["remove the ums and uhs", "cut the ums", "take out the ums, uhs and ers", "get rid of the ums from this clip"])
def fillers_remove_ums_cmd(ctx):
    return remove_fillers(ctx, level="light")


@command("fillers_remove_hinglish",
         rf"{_VERB} (?:all )?(?:of )?(?:the )?(?:hindi|hinglish) (?:{_FILLER_WORDS}|words like matlab|matlab and toh){_WHERE}",
         examples=["remove the hinglish filler words", "cut the hindi fillers from this clip", "remove hindi filler words"])
def fillers_remove_hinglish_cmd(ctx):
    return remove_fillers(ctx, hinglish="true")


@command("fillers_report", r"(?:how many|count|find|show(?: me)?|list|check for|check (?:the|this) (?:clip|video) for|are there any) (?:the )?"
         rf"(?:{_FILLER_WORDS}|ums?(?: and uhs?)?|uhs?)(?: (?:are there|in (?:this|the) (?:clip|video|interview|recording)))?",
         rf"{_FILLER_WORDS} (?:report|count|check)", r"(?:scan|check) (?:this|the) (?:clip|video|interview) for (?:fillers?|filler words?|ums?)",
         examples=["how many filler words are there", "count the filler words", "find the ums", "filler words report",
                   "check this clip for filler words"])
def fillers_report_cmd(ctx):
    return remove_fillers(ctx, dry_run=True)


@command("fillers_mark", rf"(?:mark|flag|highlight|tag) (?:all )?(?:the )?(?:{_FILLER_WORDS}|ums?(?: and uhs?)?){_WHERE}",
         examples=["mark the filler words", "flag the ums and uhs", "mark all the filler words in this clip"])
def fillers_mark_cmd(ctx):
    return mark_fillers(ctx)


# ================================================================ tools

_COMMON = {
    "scope": "auto (default: selected clips, else the clip under the playhead) | sequence (every clip on the dialogue track)",
    "track": "optional, with scope=sequence: the dialogue track, like A1",
    "level": "light (um/uh/er/hmm only) | normal (default: plus context-checked like, you know, I mean, basically, sentence-initial so) | aggressive",
    "hinglish": "auto (default: detects Hindi/Hinglish) | true | false: matlab, toh, haan, wo, accha, yaani",
    "words": "optional: extra words or phrases to always treat as fillers, like 'kind of, right'",
    "keep": "optional: words or phrases never to remove",
    "language": "optional spoken language code for the transcript, like en or hi",
}


@tool("fillers_report", "Dry run: listen to the clip and report the filler words (ums, uhs, like, you know, I mean, basically, "
      "Hindi/Hinglish fillers) with times and why each counts, and how much time cutting them saves. Changes nothing.",
      dict(_COMMON), keywords=["filler", "um", "uh", "like", "you know", "disfluency", "hesitation", "clean up speech",
                               "count", "matlab", "hinglish"])
def fillers_report_tool(ctx, scope="auto", track=None, level="normal", hinglish="auto", words=None, keep=None, language=""):
    return remove_fillers(ctx, scope, track, level, hinglish, words, keep, language, dry_run=True)


@tool("fillers_remove", "Remove filler words (ums, uhs, context-checked like/you know/I mean/basically/so, Hindi and Hinglish "
      "fillers) from the speech clips: cuts them out of picture and sound together, closes the holes, keeps a natural pause, adds "
      "a short audio crossfade at each join. Works on a duplicate of the sequence unless duplicate=false (then asks first).",
      {**_COMMON, "duplicate": "true (default): work on a copy and leave the original | false: cut the sequence itself (asks first)",
       "crossfade_frames": "audio crossfade length in frames at each join (default 1, 0 for none)",
       "keep_pause": "seconds of natural pause to keep around each cut (default 0.12)",
       "dry_run": "true: only report"},
      keywords=["filler", "um", "uh", "like", "you know", "remove ums", "clean up speech", "tighten", "interview", "matlab",
                "hinglish", "disfluency", "de-um"])
def fillers_remove_tool(ctx, scope="auto", track=None, level="normal", hinglish="auto", words=None, keep=None, language="",
                        duplicate=True, crossfade_frames=CROSSFADE_FRAMES, keep_pause=KEEP_PAUSE, dry_run=False):
    return remove_fillers(ctx, scope, track, level, hinglish, words, keep, language, _bool(duplicate, True),
                          crossfade_frames, keep_pause, _bool(dry_run))


@tool("fillers_mark", "Put a marker on every filler word in the speech clips so they can be reviewed in the timeline before "
      "anything is cut.", dict(_COMMON), keywords=["filler", "um", "uh", "mark", "review", "flag"])
def fillers_mark_tool(ctx, scope="auto", track=None, level="normal", hinglish="auto", words=None, keep=None, language=""):
    return mark_fillers(ctx, scope, track, level, hinglish, words, keep, language)
