"""Text-based cuts: edit the timeline by what is SAID ("cut from pricing to the end of the demo", "delete the sentence about
shipping", "remove everything before hello", "keep only the part about the camera").

How it works
  1. The words come from the cached whisper transcript of the speech clips (editing/analysis.py, read only). Every word is
     mapped from file time to SEQUENCE time per clip (in point, out point, start and speed; analysis.map_to_timeline), so
     trimmed clips, 2x clips and several clips on a track all line up. Clips with no transcript yet are never transcribed
     inline: analysis is started in the background and the reply says roughly how long it will take.
  2. A phrase is normalised (case, punctuation, apostrophes, numbers as words, plural endings, Hinglish spellings such as
     nahi / nahin) and searched fuzzily, word by word; every hit has a start and end in sequence time.
  3. Each command is turned into time ranges to remove. Sentences come from punctuation and pauses. Every cut edge sits in the
     silence between two words (40 ms of pad beside the word that STAYS), on the frame grid, and never inside a word.
  4. The ranges go through the existing cut machinery in editing/cuts.py (one nimbusCutsApply call: razors, removes, shifts), in
     ONE undo group (which snapshots). Ripple closes the holes unless you said "and leave a gap". The timeline is read back and
     the reply says how many seconds went and what the sequence looks like now. "Keep only" removes most of the timeline, so
     it works on a duplicate sequence; single cuts never ask and never copy.
  5. A phrase heard several times: the hit nearest the playhead is used, the reply names it and lists the others; "next
     mention" moves the playhead to the next one.

Everything that decides what to cut is plain Python (Transcript, plan_action, build_cut_plan) and is unit tested without
Premiere. Premiere work: none of its own (cuts.py's nimbusCutsApply, sequences' nimbusSequencesDuplicate, setPlayheadPosition).
Limits: whisper mishears words, so a phrase can be missing or spelled differently; try fewer words.
"""
from __future__ import annotations

import math
import os
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from . import cuts
from .core import Context, SkillError, command, tool
from .cutcheck import MUSIC_HINT, fmt_time
from .fillers import _SENT_END, _same_place

# ================================================================ tunables

PAD = 0.04              # silence kept beside a word that stays (seconds)
SENT_GAP = 0.6          # a pause this long ends a sentence
MAX_PLAYHEAD_REACH = 3.0  # "this sentence" needs speech within this many seconds of the playhead
FUZZY = 0.9             # similarity (0..1) for a misheard word of 5+ letters (shipping / shopping must stay apart)
WHISPER_SPEEDUP = 8.0   # rough speed of the local transcriber: seconds of speech per second of work (only for the estimate)
MAX_LISTED = 6          # hits named in a reply

# What the last phrase search found, for "next mention". {"phrase", "tl"}.
LAST: dict = {}

# Tests replace this: fn(path) -> [{w, s, e}] or None (not transcribed yet). None = analysis.transcript(compute=False).
_LOOKUP = None


# ================================================================ normalising words

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
         "eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_ORD = {"1st": "first", "2nd": "second", "3rd": "third", "4th": "fourth", "5th": "fifth", "6th": "sixth", "7th": "seventh",
        "8th": "eighth", "9th": "ninth", "10th": "tenth", "11th": "eleventh", "12th": "twelfth"}


def num_words(n: int) -> list[str]:
    """25 -> ['twenty', 'five'];  2024 -> ['two', 'thousand', 'twenty', 'four']."""
    if n < 20:
        return [_ONES[n]]
    if n < 100:
        return [_TENS[n // 10]] + ([_ONES[n % 10]] if n % 10 else [])
    if n < 1000:
        return [_ONES[n // 100], "hundred"] + (num_words(n % 100) if n % 100 else [])
    for size, name in ((10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand")):
        if n >= size:
            return num_words(n // size) + [name] + (num_words(n % size) if n % size else [])
    return [_ONES[0]]


# Hinglish and Hindi spellings that all mean one thing (Latin and Devanagari). Variant -> canonical.
_GROUPS = [
    ("nahi", "nahin", "nahee", "nahiin", "nhi", "nai", "nahi", "नहीं", "नही"),
    ("hai", "hain", "है", "हैं"),
    ("kya", "kia", "क्या"),
    ("haan", "han", "haa", "haanji", "हाँ", "हां"),
    ("theek", "thik", "theekh", "thek", "ठीक"),
    ("accha", "acha", "achha", "achcha", "अच्छा"),
    ("bahut", "bohot", "bahot", "bohut", "बहुत"),
    ("kyun", "kyu", "kyon", "kyo", "क्यों"),
    ("kyunki", "kyuki", "kyonki", "क्योंकि"),
    ("matlab", "matlb", "मतलब"),
    ("abhi", "abi", "अभी"),
    ("samajh", "samaj", "samjh", "समझ"),
    ("mujhe", "mujhey", "mjhe", "मुझे"),
    ("yaar", "yar", "यार"),
    ("bilkul", "bilkool", "बिल्कुल"),
    ("paisa", "paise", "paisay", "पैसा", "पैसे"),
    ("kitna", "kitne", "kitni", "कितना", "कितने", "कितनी"),
    ("lekin", "lekn", "लेकिन"),
    ("karna", "karne", "karni", "करना", "करने"),
    ("dekho", "dekhiye", "dekhiyega", "देखो", "देखिए"),
]
_ALIAS = {v: g[0] for g in _GROUPS for v in g}

_PRE_SUBS = [(re.compile(r"(?<=\d),(?=\d{3}(?!\d))"), ""), (re.compile(r"(?<=\d)\.(?=\d)"), " point "),
             (re.compile(r"%"), " percent "), (re.compile(r"&"), " and ")]
_SEP = re.compile(r"[\s\-–—_/\\.,;:!?\"“”()\[\]{}…।॥|*+=<>~^`#@$]+")


def _stem(t: str) -> str:
    """'plans' and 'plan' are the same word; 'this', 'class' and 'bus' are left alone."""
    if len(t) > 3 and t.endswith("s") and not t.endswith(("ss", "us", "is")):
        return t[:-1]
    return t


_TOK_CACHE: dict[str, tuple] = {}


def norm_tokens(text) -> list[str]:
    key = str(text or "")
    got = _TOK_CACHE.get(key)
    if got is None:
        if len(_TOK_CACHE) > 50000:
            _TOK_CACHE.clear()
        got = _TOK_CACHE[key] = tuple(_norm_tokens(key))
    return list(got)


def _norm_tokens(text) -> list[str]:
    """'Check out the 25% OFF, it\\'s big' -> ['check', 'out', 'the', 'twenty', 'five', 'percent', 'off', 'its', 'big']."""
    t = unicodedata.normalize("NFKC", str(text or "")).lower().replace("’", "'").replace("‘", "'").replace("'", "")
    for rx, sub in _PRE_SUBS:
        t = rx.sub(sub, t)
    out: list[str] = []
    for piece in _SEP.split(t):
        if not piece:
            continue
        if piece in _ORD:
            out.append(_ORD[piece])
        elif piece.isdigit():
            n = int(piece)
            out.extend(num_words(n) if len(piece) <= 9 else [_ONES[int(d)] for d in piece])
        elif re.fullmatch(r"\d+(?:st|nd|rd|th)", piece):
            out.extend(num_words(int(re.match(r"\d+", piece).group())))
        else:
            out.append(_ALIAS.get(piece) or _stem(piece))
    return out


_VOWELS = [(re.compile(r"aa+"), "a"), (re.compile(r"ee+"), "i"), (re.compile(r"oo+"), "u"), (re.compile(r"ii+"), "i"),
           (re.compile(r"uu+"), "u")]


def _skeleton(t: str) -> str:
    for rx, sub in _VOWELS:
        t = rx.sub(sub, t)
    return t


def similarity(a: str, b: str) -> float:
    """1.0 same word, 0.95 same sound (doubled vowels), a ratio for a close misspelling of a long word, else 0."""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    sa, sb = _skeleton(a), _skeleton(b)
    if sa == sb:
        return 0.95
    if min(len(a), len(b)) < 5 or a[0] != b[0] or abs(len(a) - len(b)) > 2:
        return 0.0
    r = SequenceMatcher(None, sa, sb).ratio()
    return r if r >= FUZZY else 0.0


STOP = set("the a an of to and or in on at for with about is are was were it this that these those i you we my your our be "
           "been so but if then there here as by from not no yes do does did have has had can will just really very".split())


# ================================================================ the transcript on the timeline

@dataclass
class W:
    w: str           # as transcribed
    s: float         # sequence seconds
    e: float
    cs: float        # timeline start/end of the clip it came from (a cut edge never leaves this clip)
    ce: float


@dataclass
class Hit:
    i: int           # first word index
    j: int           # last word index
    s: float         # sequence seconds (first word start, last word end)
    e: float
    score: float = 1.0


class TranscriptNotReady(Exception):
    """Not an error: the reply is the message (analysis was started)."""


def fmt_len(sec: float) -> str:
    return f"{sec:.1f} s" if sec >= 1 else f"{round(sec * 1000)} ms"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def snap_edge(t: float, lo: float, hi: float, fps: float) -> tuple[float, bool]:
    """The frame time nearest t that lies in the silence [lo, hi]. ok is False when no frame fits (then the nearest frame
    to the middle of the gap is used and the caller says the cut is tight)."""
    a, b = math.ceil(lo * fps - 1e-6), math.floor(hi * fps + 1e-6)
    if a <= b:
        return min(max(round(t * fps), a), b) / fps, True
    return round(((lo + hi) / 2) * fps) / fps, False


class Transcript:
    """The spoken words of a sequence in sequence time, with phrase search, sentences and safe cut edges."""

    def __init__(self, words: list[W], fps: float, seq0: float, seq_end: float):
        self.words, self.fps, self.seq0, self.seq_end = words, float(fps), float(seq0), float(seq_end)
        self.toks: list[str] = []
        self.owner: list[int] = []
        for i, w in enumerate(words):
            for t in norm_tokens(w.w):
                self.toks.append(t)
                self.owner.append(i)
        self.pos: dict[str, list[int]] = {}        # token -> positions in self.toks
        for p, t in enumerate(self.toks):
            self.pos.setdefault(t, []).append(p)
        self.tight: list[str] = []         # edges that had no frame inside the gap
        self._sent: list[tuple[int, int]] | None = None
        self.missing = 0                   # clips on the speech tracks that still have no transcript

    # ---- search
    def hits(self, query: str) -> list[Hit]:
        q = norm_tokens(query)
        if not q:
            raise SkillError("say what to look for, like: find where I say free shipping")
        out: list[Hit] = []
        n, m = len(self.toks), len(q)
        # how well each distinct transcript token matches each query token (the vocabulary is small; scanning is then dict lookups)
        score = [{t: sc for t in self.pos if (sc := similarity(x, t)) > 0} for x in q]
        starts = sorted(p for t in score[0] for p in self.pos[t])
        nxt = 0
        for p in starts:
            if p < nxt or p + m > n:
                continue
            total = 0.0
            for k in range(m):
                sc = score[k].get(self.toks[p + k], 0.0)
                if sc <= 0:
                    break
                total += sc
            else:
                i, j = self.owner[p], self.owner[p + m - 1]
                out.append(Hit(i, j, self.words[i].s, self.words[j].e, total / m))
                nxt = p + m
        # two windows landing on the same word (a number split in tokens) count once
        dedup: list[Hit] = []
        for h in out:
            if dedup and h.i <= dedup[-1].j:
                continue
            dedup.append(h)
        return dedup

    def topic_hits(self, topic: str) -> list[Hit]:
        """The phrase itself; else sentences that contain every content word of it (in any order)."""
        found = self.hits(topic) or self.hits(_no_article(topic))
        if found:
            return found
        q = [t for t in norm_tokens(topic) if t not in STOP]
        if len(q) < 2:
            return []
        out = []
        for a, b in self.sentences():
            have = {t for t, o in zip(self.toks, self.owner) if a <= o <= b}
            if all(any(similarity(x, t) > 0 for t in have) for x in q):
                out.append(Hit(a, b, self.words[a].s, self.words[b].e, 0.7))
        return out

    # ---- sentences
    def sentences(self) -> list[tuple[int, int]]:
        if self._sent is None:
            out, a, w = [], 0, self.words
            for k in range(len(w)):
                raw = re.sub(r"[\"'”’)\]]+$", "", w[k].w.strip())
                end = k == len(w) - 1 or raw[-1:] in _SENT_END or w[k + 1].s - w[k].e >= SENT_GAP
                if end:
                    out.append((a, k))
                    a = k + 1
            self._sent = out
        return self._sent

    def sentence_of(self, i: int) -> tuple[int, int]:
        for a, b in self.sentences():
            if a <= i <= b:
                return a, b
        return self.sentences()[-1]

    # ---- edges: a cut edge always lies in the silence next to a word that STAYS
    def edge_after(self, k: int) -> float:
        """Where a cut that starts right after kept word k begins."""
        w = self.words[k]
        nxt = self.words[k + 1] if k + 1 < len(self.words) else None
        lo = w.e
        hi = max(lo, min(nxt.s, w.ce) if nxt else w.ce)
        return self._edge(lo + min(PAD, (hi - lo) / 2), lo, hi, w.w)

    def edge_before(self, k: int) -> float:
        """Where a cut that ends right before kept word k ends."""
        w = self.words[k]
        prev = self.words[k - 1] if k > 0 else None
        hi = w.s
        lo = min(hi, max(prev.e, w.cs) if prev else w.cs)
        return self._edge(hi - min(PAD, (hi - lo) / 2), lo, hi, w.w)

    def _edge(self, t, lo, hi, word):
        f, ok = snap_edge(t, lo, hi, self.fps)
        if not ok:
            self.tight.append(f'next to "{word}" at {fmt_time(lo)}')
        return f

    def span_of(self, a: int, b: int) -> tuple[float, float]:
        """Remove words a..b: from just after the word before them to just before the word after them (or the clip edge)."""
        w = self.words
        s = self.edge_after(a - 1) if a > 0 else w[a].cs
        e = self.edge_before(b + 1) if b + 1 < len(w) else w[b].ce
        return s, e


def _lookup(path: str):
    if _LOOKUP is not None:
        return _LOOKUP(path)
    try:
        from . import analysis
        return analysis.transcript(path, compute=False)
    except SkillError:
        return None
    except Exception:  # noqa: BLE001 - an analysis hiccup must not fail an edit; treated as "not ready"
        return None


def _estimate(seconds: float) -> str:
    s = max(10.0, seconds / WHISPER_SPEEDUP)
    if s < 90:
        return f"about {int(round(s / 10.0) * 10)} seconds"
    return f"about {int(s / 60.0 + 0.5)} minutes"


def _start_analysis(clips: list[dict]) -> float:
    paths = sorted({c["mediaPath"] for c in clips})
    secs = sum(float(c["end"]) - float(c["start"]) for c in clips)
    if _LOOKUP is None:
        try:
            from . import analysis
            analysis.prepare(paths, ["transcript"])
        except Exception:  # noqa: BLE001
            pass
    return secs


def load_transcript(ctx: Context) -> Transcript:
    """The words on this sequence in sequence time. Raises TranscriptNotReady (after starting the analysis) when the speech
    clips have not been transcribed yet."""
    from . import analysis
    tl = ctx.timeline()
    fps = ctx.fps
    cands: list[tuple[str, int, dict]] = []
    for kind in ("audio", "video"):
        for t in tl["tracks"].get(kind, []):
            for c in t["clips"]:
                p = c.get("mediaPath") or ""
                if not p or c.get("enabled") is False or float(c["end"]) <= float(c["start"]):
                    continue
                if MUSIC_HINT.search(str(c.get("name") or "") + " " + os.path.basename(p)):
                    continue
                if any(_same_place(x[2], c, fps) and x[2].get("mediaPath") == p for x in cands):
                    continue        # linked picture and sound: one source
                cands.append((kind, t["index"], c))
    if not cands:
        raise SkillError("there are no clips with sound on this timeline to read")
    cache: dict[str, list | None] = {}
    got: list[tuple[str, int, dict]] = []
    for kind, ti, c in cands:
        p = c["mediaPath"]
        if p not in cache:
            cache[p] = _lookup(p)
        if cache[p]:
            got.append((kind, ti, c))
    if not got:
        # the main speech track only: audio when there is any, the track with the most material
        by_track: dict = {}
        for k, ti, c in cands:
            by_track.setdefault((k, ti), []).append(c)
        audio = {key: v for key, v in by_track.items() if key[0] == "audio"} or by_track
        main = max(audio.values(), key=lambda cs: sum(float(c["end"]) - float(c["start"]) for c in cs))
        secs = _start_analysis(main)
        raise TranscriptNotReady(f"The transcript is not ready yet, so I started listening to {_plural(len({c['mediaPath'] for c in main}), 'file')} "
                                 f"in the background: {_estimate(secs)} for {fmt_time(secs)} of speech. You can keep editing; say "
                                 f"'analysis status' to check, then ask again.")
    tracks = {(k, ti) for k, ti, _c in got}
    missing = [c for k, ti, c in cands if (k, ti) in tracks and not cache.get(c["mediaPath"])]
    if missing:
        _start_analysis(missing)
    words: list[W] = []
    for _k, _ti, c in got:
        cs, ce = float(c["start"]), float(c["end"])
        for w in cache[c["mediaPath"]]:
            try:
                s, e = float(w["s"]), float(w["e"])
            except (KeyError, TypeError, ValueError):
                continue
            text = str(w.get("w") or "").strip()
            if not text:
                continue
            m = analysis.map_to_timeline(c, [(s, e)])
            if not m:
                continue
            ts, te = m[0]
            if (te - ts) < 0.5 * abs(e - s) / (abs(float(c.get("speed") or 1.0)) or 1.0):
                continue            # mostly outside the part of the file this clip shows
            words.append(W(text, ts, te, cs, ce))
    if not words:
        raise SkillError("the transcript has no words inside the clips on the timeline (no speech found)")
    words.sort(key=lambda x: (x.s, x.e))
    starts = [float(c["start"]) for t in tl["tracks"]["video"] + tl["tracks"]["audio"] for c in t["clips"]]
    ends = [float(c["end"]) for t in tl["tracks"]["video"] + tl["tracks"]["audio"] for c in t["clips"]]
    tr = Transcript(words, fps, min(starts) if starts else 0.0, max(ends) if ends else float(tl.get("seconds") or 0))
    tr.missing = len(missing)
    return tr


# ================================================================ plans

@dataclass
class Plan:
    action: str
    ranges: list = field(default_factory=list)      # [(start, end)] timeline seconds, sorted, on the frame grid
    said: str = ""                                  # what is being removed, for the reply
    note: str = ""                                  # ambiguity: which hit was used and the others
    notes: list = field(default_factory=list)
    kept: int = 0                                   # keep-only: how many regions stay
    duplicate: bool = False
    jump: float | None = None                       # find/next: where the playhead goes


def _no_article(text: str) -> str:
    return re.sub(r"^(?:the|a|an)\s+", "", text.strip(), flags=re.I) if len(text.split()) > 1 else text


def _phrase(text) -> str:
    t = str(text or "").strip().strip("\"“”'").strip()
    if not norm_tokens(t):
        raise SkillError("say what to look for, like: cut the part where I say free shipping")
    return t


def _dist(h: Hit, ph: float) -> float:
    return 0.0 if h.s <= ph <= h.e else min(abs(ph - h.s), abs(ph - h.e))


def choose(hits: list[Hit], ph: float) -> tuple[Hit, list[Hit]]:
    """The hit nearest the playhead (earlier on a tie) and the rest in time order."""
    best = min(hits, key=lambda h: (round(_dist(h, ph), 3), h.s))
    return best, [h for h in hits if h is not best]


def _remember(phrase: str, ctx_tl: dict) -> None:
    LAST.clear()
    LAST.update({"phrase": phrase, "tl": ctx_tl.get("id")})
    try:                    # so the spoken "next mention" (editing/navplus.py) continues from this phrase
        from . import navplus
        navplus.MEMORY.last_say[navplus._seq_key(ctx_tl)] = phrase.lower()
    except Exception:  # noqa: BLE001 - navplus may not be there; the tool's own next/previous still work
        pass


def _ambiguity(phrase: str, best: Hit, others: list[Hit]) -> str:
    if not others:
        return ""
    names = ", ".join(fmt_time(h.s) for h in others[:MAX_LISTED]) + (f" and {len(others) - MAX_LISTED} more" if len(others) > MAX_LISTED else "")
    return (f'I heard "{phrase}" {len(others) + 1} times and used the one at {fmt_time(best.s)}, nearest the playhead. '
            f'Others: {names}. Say "next mention" to move the playhead to the next one.')


def _not_heard(tr: Transcript, phrase: str) -> SkillError:
    last = tr.words[-1].e
    return SkillError(f'I did not hear "{phrase}" in the transcript ({_plural(len(tr.words), "word")}, up to {fmt_time(last)}). '
                      "Whisper may have spelled it differently: try fewer words or another word from that part.")


def _need(tr: Transcript, phrase: str) -> list[Hit]:
    hits = tr.hits(phrase) or tr.hits(_no_article(phrase))     # "the intro" also finds "intro" said without the article
    if not hits:
        raise _not_heard(tr, phrase)
    return hits


def _finish(tr: Transcript, plan: Plan, ranges: list[tuple[float, float]]) -> Plan:
    fr = 1.0 / tr.fps
    rs = sorted((a, b) for a, b in ranges if b - a >= fr - 1e-6)
    merged: list[list[float]] = []
    for a, b in rs:
        if merged and a <= merged[-1][1] + 0.5 * fr:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    plan.ranges = [(a, b) for a, b in merged]
    plan.notes = ["tight cut " + t for t in dict.fromkeys(tr.tight)]
    if not plan.ranges:
        raise SkillError("there is nothing to cut there: " + (plan.said or "that part is already empty"))
    return plan


def plan_part(tr, phrase, ph):
    phrase = _phrase(phrase)
    best, others = choose(_need(tr, phrase), ph)
    s, e = tr.span_of(best.i, best.j)
    return _finish(tr, Plan("part", said=f'"{phrase}" at {fmt_time(best.s)}', note=_ambiguity(phrase, best, others)), [(s, e)]), phrase


def plan_sentence(tr, phrase, ph):
    phrase = _phrase(phrase)
    hits = tr.topic_hits(phrase)
    if not hits:
        raise _not_heard(tr, phrase)
    best, others = choose(hits, ph)
    a, _ = tr.sentence_of(best.i)
    _, b = tr.sentence_of(best.j)
    s, e = tr.span_of(a, b)
    return _finish(tr, Plan("sentence", said=f'the sentence about "{phrase}" at {fmt_time(tr.words[a].s)}',
                            note=_ambiguity(phrase, best, others)), [(s, e)]), phrase


def plan_between(tr, x, y, ph):
    x, y = _phrase(x), _phrase(y)
    xs, ys = _need(tr, x), tr.hits(y) or tr.hits(_no_article(y))
    if not ys:
        raise _not_heard(tr, y)
    pairs = []
    for h in xs:
        nxt = next((g for g in ys if g.i > h.j), None)
        if nxt is not None:
            pairs.append((h, nxt))
    if not pairs:
        raise SkillError(f'I heard "{x}" but never "{y}" after it, so there is no range to cut.')
    best_x, _ = choose([p[0] for p in pairs], ph)
    end = next(p[1] for p in pairs if p[0] is best_x)
    others = [p[0] for p in pairs if p[0] is not best_x]
    s, e = tr.span_of(best_x.i, end.j)
    note = _ambiguity(x, best_x, others) if others else ""
    return _finish(tr, Plan("range", said=f'from "{x}" at {fmt_time(best_x.s)} to "{y}" at {fmt_time(end.e)}', note=note),
                   [(s, e)]), x


def plan_before(tr, x, ph):
    x = _phrase(x)
    best, others = choose(_need(tr, x), ph)
    e = tr.edge_before(best.i)
    return _finish(tr, Plan("before", said=f'everything before "{x}" at {fmt_time(best.s)}', note=_ambiguity(x, best, others)),
                   [(tr.seq0, e)]), x


def plan_after(tr, x, ph):
    x = _phrase(x)
    best, others = choose(_need(tr, x), ph)
    s = tr.edge_after(best.j)
    return _finish(tr, Plan("after", said=f'everything after "{x}" at {fmt_time(best.e)}', note=_ambiguity(x, best, others)),
                   [(s, tr.seq_end)]), x


def plan_keep(tr, topic, ph):
    topic = _phrase(topic)
    hits = tr.topic_hits(topic)
    if not hits:
        raise _not_heard(tr, topic)
    regions: list[list[int]] = []
    for h in hits:
        a, _ = tr.sentence_of(h.i)
        _, b = tr.sentence_of(h.j)
        if regions and a <= regions[-1][1] + 1:
            regions[-1][1] = max(regions[-1][1], b)
        else:
            regions.append([a, b])
    merged = regions                       # sentences that touch were merged above: one region
    cuts_: list[tuple[float, float]] = []
    prev_end = tr.seq0
    for a, b in merged:
        cuts_.append((prev_end, tr.edge_before(a)))
        prev_end = tr.edge_after(b)
    cuts_.append((prev_end, tr.seq_end))
    kept = sum(tr.words[b].e - tr.words[a].s for a, b in merged)
    note = (f'"{topic}" is spoken in {len(merged)} separate places, so I kept all {len(merged)}: '
            + ", ".join(f"{fmt_time(tr.words[a].s)}-{fmt_time(tr.words[b].e)}" for a, b in merged[:MAX_LISTED]) + ".") if len(merged) > 1 else ""
    p = Plan("keep", said=f'everything except the part about "{topic}" ({fmt_len(kept)} kept)', note=note, kept=len(merged), duplicate=True)
    return _finish(tr, p, cuts_), topic


def plan_last_sentence(tr, ph):
    a, b = tr.sentences()[-1]
    s, e = tr.span_of(a, b)
    return _finish(tr, Plan("last_sentence", said=f"the last sentence ({fmt_time(tr.words[a].s)} to {fmt_time(tr.words[b].e)})"),
                   [(s, e)]), ""


def sentence_at(tr: Transcript, ph: float) -> tuple[int, int]:
    best, bd = None, None
    for a, b in tr.sentences():
        s, e = tr.words[a].s, tr.words[b].e
        d = 0.0 if s <= ph <= e else min(abs(ph - s), abs(ph - e))
        if bd is None or d < bd - 1e-9:
            best, bd = (a, b), d
    if best is None or bd > MAX_PLAYHEAD_REACH:
        raise SkillError("there is no speech at the playhead: move it onto the sentence to remove")
    return best


def plan_this_sentence(tr, ph):
    a, b = sentence_at(tr, ph)
    s, e = tr.span_of(a, b)
    return _finish(tr, Plan("this_sentence", said=f"the sentence at {fmt_time(tr.words[a].s)} ({_plural(b - a + 1, 'word')})"),
                   [(s, e)]), ""


def plan_here_to(tr, x, ph):
    """'yahan se X tak kaat do': from the playhead to the end of the next X."""
    x = _phrase(x)
    hits = [h for h in _need(tr, x) if h.e > ph]
    if not hits:
        raise SkillError(f'I did not hear "{x}" after the playhead ({fmt_time(ph)}).')
    end = hits[0]
    a = next((k for k, w in enumerate(tr.words) if w.e > ph), None)
    if a is None or a > end.j:
        raise SkillError("there are no words between the playhead and that phrase")
    s, e = tr.span_of(a, end.j)
    if a > 0 and tr.words[a - 1].e <= ph <= tr.words[a].s:       # the playhead is in the silence: start exactly there
        s = max(s, snap_edge(ph, tr.words[a - 1].e, tr.words[a].s, tr.fps)[0])
    note = _ambiguity(x, end, [h for h in hits[1:]]) if len(hits) > 1 else ""
    return _finish(tr, Plan("here_to", said=f'from the playhead to "{x}" at {fmt_time(end.e)}', note=note), [(s, e)]), x


ACTIONS = ("find", "next", "previous", "range", "part", "sentence", "before", "after", "keep", "last_sentence", "this_sentence",
           "here_to")


def plan_action(ctx: Context, action: str, from_text=None, to_text=None, topic=None):
    """The plan for one text cut, without touching Premiere. Returns (Transcript, Plan, phrase)."""
    action = str(action or "").strip().lower().replace("-", "_").replace(" ", "_")
    action = {"cut_range": "range", "between": "range", "from_to": "range", "cut_part": "part", "phrase": "part",
              "delete_sentence": "sentence", "remove_before": "before", "remove_after": "after", "keep_only": "keep",
              "last": "last_sentence", "this": "this_sentence", "here": "here_to"}.get(action, action)
    if action not in ACTIONS or action in ("find", "next", "previous"):
        raise SkillError("action must be one of: " + ", ".join(a for a in ACTIONS if a not in ("find", "next", "previous")))
    tr = load_transcript(ctx)
    ph = float(ctx.timeline().get("playhead") or 0.0)
    one = from_text or topic
    if action == "range":
        plan, phrase = plan_between(tr, from_text, to_text, ph)
    elif action == "part":
        plan, phrase = plan_part(tr, one, ph)
    elif action == "sentence":
        plan, phrase = plan_sentence(tr, topic or from_text, ph)
    elif action == "before":
        plan, phrase = plan_before(tr, one, ph)
    elif action == "after":
        plan, phrase = plan_after(tr, one, ph)
    elif action == "keep":
        plan, phrase = plan_keep(tr, topic or from_text, ph)
    elif action == "last_sentence":
        plan, phrase = plan_last_sentence(tr, ph)
    elif action == "this_sentence":
        plan, phrase = plan_this_sentence(tr, ph)
    else:
        plan, phrase = plan_here_to(tr, one, ph)
    if phrase:
        _remember(phrase, ctx.timeline())
    if tr.missing:
        plan.notes.append(f"{_plural(tr.missing, 'clip')} on the speech tracks still ha{'s' if tr.missing == 1 else 've'} no transcript "
                          "(analysis started), so words there were not searched")
    return tr, plan, phrase


# ================================================================ the Premiere plan (cuts.py machinery)

def build_cut_plan(tl: dict, ranges: list[tuple[float, float]], ripple: bool) -> dict:
    """One nimbusCutsApply plan for several ranges (all unlocked tracks). Razors and removes use the timeline as it is now;
    shifts run last-range-first so every earlier range keeps its coordinates."""
    refs, notes = cuts.resolve_tracks(tl, "all")
    razors: list[dict] = []
    removes: list[dict] = []
    shifts: list[dict] = []
    plan_notes: list[str] = list(notes)
    touched = 0
    e = cuts.tol(tl)
    for s, f in ranges:
        # razors and removes come from cuts.plan_range; the shifts are worked out here: plan_range only moves clips that START
        # after the range, and a clip the razor splits at the range end starts later only once it is split.
        p = cuts.plan_range(tl, s, f, refs, False)
        for r in p["razors"]:
            if not any(x["type"] == r["type"] and x["index"] == r["index"] and abs(x["time"] - r["time"]) <= e for x in razors):
                razors.append(r)
        removes += p["removes"]
        touched += p["touched"]
        if ripple:
            for kind, idx in refs:
                if any(c["end"] > f + e for c in cuts._clips(tl, (kind, idx))):
                    shifts.append({"type": kind, "index": idx, "start": s, "end": f})
    if ripple:
        drift = [(k, t["index"]) for k in cuts.KINDS for t in tl["tracks"][k]
                 if t.get("locked") and any(c["end"] > ranges[0][0] + e for c in t["clips"])]
        if drift:
            plan_notes.append(f"{cuts.labels(drift)} {'is' if len(drift) == 1 else 'are'} locked, so {'it' if len(drift) == 1 else 'they'} did not move and may now be out of sync")
    shifts.sort(key=lambda r: -r["start"])
    return {"razors": razors, "removes": removes, "shifts": shifts, "notes": plan_notes, "touched": touched}


def _totals(tl: dict) -> tuple[float, int]:
    n = sum(len(t["clips"]) for k in ("video", "audio") for t in tl["tracks"][k])
    return float(tl.get("seconds") or 0.0), n


def apply_plan(ctx: Context, tr: Transcript, plan: Plan, ripple: bool = True, label: str = "Cut by text") -> str:
    tl = ctx.timeline()
    cp = build_cut_plan(tl, plan.ranges, ripple)
    if not cp["removes"] and not cp["shifts"]:
        raise SkillError("there is nothing on the unlocked tracks there to cut: " + plan.said)
    before_sec, before_n = _totals(tl)
    total = sum(b - a for a, b in plan.ranges)
    copy_name = ""
    with ctx.group(label):
        if plan.duplicate:
            try:
                taken = [x.get("name") for x in (ctx.pp("nimbusSequencesList", {}).get("sequences") or [])]
            except Exception:  # noqa: BLE001 - only used to pick a free name
                taken = []
            name = f"{tl.get('name', 'Sequence')} - kept"
            n = 2
            base = name
            while name in taken:
                name, n = f"{base} {n}", n + 1
            d = ctx.change("nimbusSequencesDuplicate", {"sequenceID": tl.get("id", ""), "newName": name, "activate": True})

            def _back_to_original():
                try:
                    ctx.pp("nimbusSequencesOpen", {"sequenceID": tl.get("id", "")})
                except Exception:  # noqa: BLE001 - best effort; the reply says the original is untouched
                    pass
            if not d.get("verified"):
                _back_to_original()
                raise SkillError("the copy was made but " + "; ".join(d.get("problems") or ["it could not be checked"]) + "; nothing was cut")
            copy_name = d.get("name") or name
            fresh = ctx.timeline(fresh=True)
            from .fillers import _layout_same
            if fresh.get("name") != copy_name or not _layout_same(tl, fresh, ctx.fps):
                _back_to_original()
                raise SkillError("the copy of the sequence did not open the same as the original; nothing was cut")
        cuts._apply(ctx, cp)
        after = ctx.timeline(fresh=True)
    after_sec, after_n = _totals(after)
    pieces = _plural(len(plan.ranges), "cut")
    msg = f"Removed {fmt_len(total)} ({plan.said}; {pieces})"
    if plan.duplicate:
        msg += f', on a copy named "{copy_name}"; the original is untouched'
    msg += f". The sequence is now {fmt_time(after_sec)} (was {fmt_time(before_sec)}) with {_plural(after_n, 'clip')} (was {before_n})"
    if ripple:
        shrank = before_sec - after_sec
        if abs(shrank - total) > 1.5 / tr.fps + 0.002 * len(plan.ranges):
            msg += f". Check it: it is {fmt_len(shrank)} shorter, I expected {fmt_len(total)}"
    else:
        msg += ", gap left"
    if cp["notes"]:
        msg += " (" + "; ".join(cp["notes"][:3]) + ")"
    if plan.notes:
        msg += ". " + "; ".join(plan.notes[:3])
    msg += "."
    if plan.note:
        msg += " " + plan.note
    return msg


# ================================================================ finding

def do_find(ctx: Context, phrase: str) -> str:
    tr = load_transcript(ctx)
    tl = ctx.timeline()
    ph = float(tl.get("playhead") or 0.0)
    phrase = _phrase(phrase)
    hits = tr.hits(phrase)
    if not hits:
        raise _not_heard(tr, phrase)
    _remember(phrase, tl)
    return _jump(ctx, tr, phrase, hits, ph, "next")


def _jump(ctx, tr, phrase, hits, ph, direction) -> str:
    eps = 0.5 / tr.fps
    wrapped = False
    if direction == "previous":
        before = [h for h in hits if h.s < ph - eps]
        target = before[-1] if before else hits[-1]
        wrapped = not before
    else:
        after = [h for h in hits if h.s > ph + eps]
        target = after[0] if after else hits[0]
        wrapped = not after
    want = round(target.s, 4)
    r = ctx.pp("setPlayheadPosition", {"seconds": want})
    got = float(r.get("seconds", want)) if isinstance(r, dict) else want
    if (isinstance(r, dict) and r.get("verified") is False) or abs(got - want) > max(0.002, 1.5 / tr.fps):
        raise SkillError(f"Premiere did not move the playhead to {fmt_time(want)} (it is at {fmt_time(got)})")
    times = ", ".join(fmt_time(h.s) for h in hits[:MAX_LISTED]) + (f" and {len(hits) - MAX_LISTED} more" if len(hits) > MAX_LISTED else "")
    msg = f'Heard "{phrase}" {_plural(len(hits), "time")}: {times}. Playhead is at {fmt_time(target.s)}'
    if wrapped and len(hits) > 1:
        msg += f" (no more {'before' if direction == 'previous' else 'after'} where you were, so it wrapped round)"
    if len(hits) > 1:
        msg += '. Say "next mention" for the next one'
    return msg + "."


def do_next(ctx: Context, direction: str = "next") -> str:
    if not LAST.get("phrase"):
        raise SkillError('no phrase to go to yet: say "find where I say ..." first')
    tr = load_transcript(ctx)
    ph = float(ctx.timeline().get("playhead") or 0.0)
    phrase = LAST["phrase"]
    hits = tr.hits(phrase)
    if not hits:
        raise _not_heard(tr, phrase)
    return _jump(ctx, tr, phrase, hits, ph, "previous" if str(direction).startswith("prev") else "next")


# ================================================================ running

def _flag(v, default=True) -> bool:
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("false", "no", "0", "off", "gap")


def run(ctx: Context, action: str, from_text=None, to_text=None, topic=None, ripple=True) -> str:
    """One text command end to end: transcript, plan, one undo group, read back."""
    try:
        act = str(action or "").strip().lower().replace("-", "_").replace(" ", "_")
        if act == "find":
            return do_find(ctx, from_text or topic or "")
        if act in ("next", "previous"):
            return do_next(ctx, act)
        tr, plan, _phrase_ = plan_action(ctx, act, from_text, to_text, topic)
        label = {"keep": "Keep only part", "range": "Cut range by text"}.get(plan.action, "Cut by text")
        return apply_plan(ctx, tr, plan, _flag(ripple), label)
    except TranscriptNotReady as e:
        return str(e)


# ================================================================ instant commands

_Q = "[\"“”]?"
_X = r"(?P<x>[^\"“”]+?)"
_Y = r"(?P<y>[^\"“”]+?)"
_GAP = (r"(?P<gap> and (?:leave|keep) (?:a|the) (?:gap|hole)|,? leaving (?:a|the) gap|,? without (?:closing|rippling)(?: the gap)?"
        r"|,? (?:and )?(?:don't|do not|no) ripple)?")
_CUT = r"(?:cut|remove|delete|take out|trim|chop)(?: out)?"
_SAY = r"(?:say|said|mention|mentioned|talk about|talked about|speak about|spoke about)"


def _r(gap) -> bool:
    return not gap


# "find where i say X", "go to where i say X" and "next mention" belong to editing/navplus.py (it registers first, so those
# phrases never reach here); these two forms are free, and _remember() hands the phrase to navplus so "next mention" works
# after any text cut. The tool text_cut has find / next / previous too (same transcript, same memory).
@command("textcut_find",
         rf"where (?:do|did) (?:i|we) {_SAY} {_Q}{_X}{_Q}",
         rf"find (?:the )?(?:mentions?|spoken) (?:of )?{_Q}{_X}{_Q}",
         examples=["where did i say the camera is great", "find the mentions of discount code"])
def textcut_find(ctx, x):
    return run(ctx, "find", from_text=x)


@command("textcut_range",
         rf"{_CUT} (?:everything )?from {_Q}{_X}{_Q} (?:to|until|till|up to) {_Q}{_Y}{_Q}{_GAP}",
         examples=["cut from the intro to the pricing", "remove everything from free shipping to the end of the demo"])
def textcut_range(ctx, x, y, gap=None):
    return run(ctx, "range", from_text=x, to_text=y, ripple=_r(gap))


@command("textcut_part",
         rf"{_CUT} (?:the |that )?(?:part|bit|section|line|words?) (?:where|when) (?:i|we) {_SAY} {_Q}{_X}{_Q}{_GAP}",
         examples=["cut the part where i say um let me start over", "remove the bit where i say sorry about that and leave a gap"])
def textcut_part(ctx, x, gap=None):
    return run(ctx, "part", from_text=x, ripple=_r(gap))


@command("textcut_sentence",
         rf"{_CUT} the sentence (?:about|with|containing|where (?:i|we) {_SAY}|that (?:says|mentions)) {_Q}{_X}{_Q}{_GAP}",
         examples=["delete the sentence about shipping", "remove the sentence where i say the old logo"])
def textcut_sentence(ctx, x, gap=None):
    return run(ctx, "sentence", topic=x, ripple=_r(gap))


@command("textcut_before",
         rf"{_CUT} everything (?:before|up to|until) {_Q}{_X}{_Q}{_GAP}",
         examples=["remove everything before hello everyone", "cut everything up to the intro"])
def textcut_before(ctx, x, gap=None):
    return run(ctx, "before", from_text=x, ripple=_r(gap))


@command("textcut_after",
         rf"{_CUT} everything (?:after|past) {_Q}{_X}{_Q}{_GAP}",
         examples=["remove everything after thanks for watching", "delete everything after the call to action"])
def textcut_after(ctx, x, gap=None):
    return run(ctx, "after", from_text=x, ripple=_r(gap))


@command("textcut_keep",
         rf"keep (?:only|just) (?:the )?(?:(?:part|parts|bit|bits|section|sections) )?(?:about|on|where (?:i|we) {_SAY}) {_Q}{_X}{_Q}",
         examples=["keep only the part about pricing", "keep just the section about the camera"])
def textcut_keep(ctx, x):
    return run(ctx, "keep", topic=x)


@command("textcut_last_sentence", rf"{_CUT} the last sentence{_GAP}",
         examples=["cut the last sentence", "delete the last sentence and leave a gap"])
def textcut_last(ctx, gap=None):
    return run(ctx, "last_sentence", ripple=_r(gap))


@command("textcut_this_sentence", rf"{_CUT} this sentence{_GAP}",
         examples=["remove this sentence", "delete this sentence and leave a gap"])
def textcut_this(ctx, gap=None):
    return run(ctx, "this_sentence", ripple=_r(gap))


@command("textcut_here_to",
         rf"yahan se {_Q}{_X}{_Q} tak (?:kaat|kat|kaato|hata|delete|remove)(?: kar)? (?:do|de|dena|dijiye|den)",
         examples=["yahan se free shipping tak kaat do", "yahan se thank you tak hata do"])
def textcut_here_to(ctx, x):
    return run(ctx, "here_to", from_text=x)


# ================================================================ tool

@tool("text_cut", "Edit the timeline by what is said, using the transcript of the speech: find a phrase and jump to it, cut a phrase, "
      "cut from one phrase to another, delete a sentence about something, remove everything before or after a phrase, keep only the "
      "part about a topic, cut the last sentence or the sentence under the playhead. Phrases match loosely (case, punctuation, "
      "numbers as words, Hinglish spellings). When a phrase is said several times the one nearest the playhead is used and the "
      "others are listed. Ripples (closes the gap) by default; one undo group; keep-only works on a duplicate sequence.",
      {"action": "find | next | previous | part (cut the words) | range (from_text to to_text) | sentence (the sentence about topic) | "
                 "before | after | keep (only the part about topic) | last_sentence | this_sentence | here_to (playhead to from_text)",
       "from_text": "the phrase (part, before, after, find, here_to) or the start phrase (range)",
       "to_text": "the end phrase for range",
       "topic": "the topic for sentence and keep (a phrase)",
       "ripple": "true (default: close the gap) | false: leave the gap"},
      keywords=["transcript", "text based editing", "cut where i say", "delete the sentence", "remove everything before",
                "remove everything after", "keep only the part", "find where i say", "next mention", "words", "speech", "kaat do"])
def text_cut(ctx, action="part", from_text=None, to_text=None, topic=None, ripple=True):
    return run(ctx, action, from_text, to_text, topic, ripple)
