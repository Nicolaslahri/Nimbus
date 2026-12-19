"""Hallucination filter: how likely is this transcript Whisper making things up?

FeatureProvider "hallucination". Produces `hall.p` (0..1) plus a cleaned text
(`HallucinationFilter.last_text`, or `analyze(ev).text`). Each layer adds
log-odds to a negative prior, then a sigmoid turns the sum into a probability:

  segment metadata   official no_speech/avg_logprob rule, logprob floor,
                     compression loops, chars-per-second, tiny low-confidence
                     segments, low word probabilities, low VAD overlap
  phrase bag         whole-utterance matches only ("thank you", "subtitles by
                     the amara.org community", ...) weighted by confidence and
                     by whether anyone could be expecting an answer
  hint echo          the hotword prompt ("Nimbus Claude ChatGPT") read back
  repetition loops  "you you you you", "see you see you see you"
  lone fillers       "hmm", "um", "okay uh"

A hard IGNORE only fires when hall.p >= cfg.filters.hall_drop, the wake word is
absent, the utterance is not push-to-talk/barge, and the text is not a plausible
follow-up ("thanks", "ok", "haan", ...) inside an open follow-up window.

Creative extra: a trailing hallucinated segment ("Workspace 1. Thank you.") is
stripped from the cleaned text so the real command survives.

Stdlib only. No threads, no I/O at import. compute() never raises.
"""
from __future__ import annotations

import json
import math
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from .core import (Evidence, FeatureProvider, FeatureSet, Reason, StageBase,
                   Transcript, Verdict, register)

import importlib


def _textnorm_mod():
    """Optional sibling, resolved lazily (siblings never import each other at module level)."""
    try:
        return importlib.import_module(f"{__package__}.textnorm")
    except Exception:                   # noqa: BLE001 - missing or broken: use the local matcher
        return None

__all__ = [
    "HallucinationFilter", "HallAnalysis", "norm", "load_bag", "BAG_PATH", "PLAUSIBLE_FOLLOWUPS",
    "find_loop", "strip_hint_echo", "DEFAULT_HINT", "LEARNED_FILE",
]

BAG_PATH = Path(__file__).resolve().parent / "data" / "halluc_bag.json"
LEARNED_FILE = "halluc_learned.json"          # in Dirs.data, written by adapt.py
DEFAULT_HINT = "Nimbus Claude ChatGPT Discord Spotify"

# Used only if the data file is missing or unreadable.
_FALLBACK_BAG = (
    "thank you", "thanks", "thanks for watching", "thank you for watching", "please subscribe",
    "subtitles by the amara.org community", "bye", "you", "music", "dhanyavad", "धन्यवाद",
    "dekhne ke liye shukriya",
)

PLAUSIBLE_FOLLOWUPS = frozenset({
    "thanks", "thank you", "thank you very much", "thanks a lot", "ok", "okay", "yes", "no",
    "yeah", "yep", "nope", "sure", "please", "cancel", "stop", "haan", "han", "haan ji", "ji",
    "nahi", "nahin", "na", "theek hai", "thik hai", "ठीक है", "हाँ", "हां", "नहीं", "ना",
    "धन्यवाद", "शुक्रिया", "shukriya", "dhanyavad", "dhanyawad",
})

# Said repeatedly on purpose ("stop stop stop stop", "ruko ruko ruko"): never a decoder loop.
_INTERRUPT_WORDS = frozenset({"stop", "wait", "no", "cancel", "pause", "quiet", "enough", "hold", "shh",
                              "ruko", "ruk", "bas", "nahi", "nahin", "chup", "mat", "रुको", "रुक", "बस",
                              "नहीं", "नही", "चुप", "मत", "हाँ", "haan", "yes"})

_PURE_FILLERS = frozenset({"hmm", "hm", "mm", "mmm", "mhm", "um", "umm", "uh", "uhh", "uhm",
                           "er", "erm", "ah", "eh", "huh", "हम्म", "हूं", "अं", "आह"})
_FILLER_FRIENDS = frozenset({"okay", "ok", "so", "well", "yeah", "like", "and", "oh", "right"})

# log-odds weights (spec)
W_OFFICIAL, W_LP_FLOOR, W_COMP, W_CPS, W_TINY, W_WORDP, W_VAD = 3.0, 2.0, 2.0, 1.5, 1.5, 1.0, 2.0
W_BAG_LOW, W_BAG_HIGH, W_ECHO, W_LOOP, W_FILLER = 3.0, 1.0, 4.0, 3.0, 3.0
W_UNADDRESSED = 1.5            # bag phrase while nobody is expecting an answer
W_TAG = 3.0                    # [Music], (applause), ♪♪
BIAS = -2.0                    # prior: a decoded utterance is real speech

_TAG_RE = re.compile(r"^\s*(?:[\[\(\*♪♫]+[^\]\)]*[\]\)\*♪♫]*|[♪♫\s\.\-]+)\s*$")
_SYMBOL_ONLY_RE = re.compile(r"^[\W_]+$", re.UNICODE)


def norm(text: str) -> str:
    """Lowercase, NFKC, punctuation to spaces, whitespace collapsed. Keeps Devanagari."""
    t = unicodedata.normalize("NFKC", text or "").casefold()
    out = []
    for ch in t:
        cat = unicodedata.category(ch)
        out.append(ch if cat[0] in "LMN" else " ")
    return " ".join("".join(out).split())


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-min(x, 50.0)))
    e = math.exp(max(x, -50.0))
    return e / (1.0 + e)


def _logit(p: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


# ---------------------------------------------------------------- bag ----
def load_bag(path: Optional[Path] = None) -> frozenset:
    """Normalised phrase set from the data file; the built-in list on any failure."""
    try:
        with open(path or BAG_PATH, encoding="utf-8") as fh:
            d = json.load(fh)
        items = d.get("phrases", []) if isinstance(d, dict) else d
        out = {norm(str(x)) for x in items if isinstance(x, str)}
        out.discard("")
        if out:
            return frozenset(out)
    except Exception:                   # noqa: BLE001
        pass
    return frozenset(norm(x) for x in _FALLBACK_BAG)


def _load_learned(path: Path) -> frozenset:
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        items = d.get("phrases", []) if isinstance(d, dict) else d
        return frozenset(n for n in (norm(str(x)) for x in items if isinstance(x, str)) if n)
    except Exception:                   # noqa: BLE001
        return frozenset()


# --------------------------------------------------------------- loops ----
def find_loop(tokens: list) -> Optional[tuple]:
    """Detect a repeated n-gram run. Returns (n, repeats, start) or None.

    A single word needs 4 repeats ("you you you you"); longer n-grams 3, so
    "stop stop stop" and "no no no" survive as real speech.
    """
    n_tok = len(tokens)
    for n in range(1, 5):
        need = 4 if n == 1 else 3
        i = 0
        while i + n * need <= n_tok:
            gram = tokens[i:i + n]
            reps = 1
            j = i + n
            while j + n <= n_tok and tokens[j:j + n] == gram:
                reps += 1
                j += n
            if reps >= need:
                return n, reps, i
            i += 1
    return None


def _collapse_loop(tokens: list) -> list:
    for _ in range(6):
        hit = find_loop(tokens)
        if not hit:
            break
        n, reps, i = hit
        tokens = tokens[:i + n] + tokens[i + n * reps:]
    return tokens


# ---------------------------------------------------------- hint echo ----
def _tok_match(tok: str, hint: str) -> bool:
    if tok == hint:
        return True
    if len(tok) >= 3 and (hint.startswith(tok) or tok.startswith(hint[:max(3, len(hint) - 2)])
                          and abs(len(tok) - len(hint)) <= 2):
        return True
    return False


def _hint_tokens(hint) -> list:
    if not hint:
        return []
    if not isinstance(hint, str):
        hint = " ".join(str(x) for x in hint)
    return norm(hint).split()


def _echo_run(tokens: list, hints: list):
    """Longest run of tokens that follow the hint order (skip <=1 hint word).

    Returns (start, end, run_len) of the best run, or None.
    """
    best = None
    for s in range(len(tokens)):
        hi = -1
        e = s
        for k in range(s, len(tokens)):
            found = None
            for h in range(hi + 1, min(len(hints), hi + 3)):
                if _tok_match(tokens[k], hints[h]):
                    found = h
                    break
            if found is None:
                break
            hi = found
            e = k + 1
        if e > s and (best is None or e - s > best[2]):
            best = (s, e, e - s)
    return best


def strip_hint_echo(text: str, hint, *, min_run: int = 2) -> tuple:
    """Remove a read-back of the hotword prompt. Returns (cleaned_text, n_removed).

    Uses textnorm.strip_hint_echo when that module provides it, with the local
    matcher as fallback. A single hint word ("Nimbus") is never an echo.
    """
    hints = _hint_tokens(hint)
    if not text or not hints:
        return text, 0
    tn = _textnorm_mod()
    if tn is not None and hasattr(tn, "strip_hint_echo"):
        try:
            res = tn.strip_hint_echo(text, tuple(hints))
            if isinstance(res, tuple):
                res = res[0]
            if isinstance(res, str):
                before, after = len(norm(text).split()), len(norm(res).split())
                if after < before:
                    return res, before - after
        except Exception:               # noqa: BLE001 - signature drift: use fallback
            pass
    words = text.split()
    ntoks = [norm(w) for w in words]
    flat = [(i, t) for i, nt in enumerate(ntoks) for t in nt.split()]
    toks = [t for _, t in flat]
    run = _echo_run(toks, hints)
    if not run or run[2] < min_run:
        return text, 0
    s, e, _ = run
    drop = {flat[k][0] for k in range(s, e)}
    kept = [w for i, w in enumerate(words) if i not in drop]
    return " ".join(kept), e - s


# ------------------------------------------------------------ analysis ----
@dataclass
class HallAnalysis:
    p: float = 0.0
    text: str = ""                       # cleaned text ("" when the whole thing is hallucinated)
    logit: float = BIAS
    layers: list = field(default_factory=list)   # [(name, weight)]
    echo: bool = False
    empty: bool = False
    values: dict = field(default_factory=dict)
    hard: Optional[tuple] = None
    dropped_segments: int = 0

    def has(self, layer: str) -> bool:
        return any(n == layer for n, _ in self.layers)


class HallucinationFilter(StageBase):
    name = "hallucination"

    def __init__(self, ctx=None, *, bag: Optional[Iterable[str]] = None,
                 bag_path: Optional[Path] = None, hint: Optional[str] = None):
        super().__init__(ctx)
        self._lock = threading.Lock()
        self._bag = frozenset(norm(x) for x in bag) if bag is not None else load_bag(bag_path)
        self._learned: set = set()
        self._learned_file: Optional[Path] = None
        self._learned_mtime = -1.0
        self._learned_checked = -1e9
        self._hint = hint
        self.last_text = ""
        self.last: Optional[HallAnalysis] = None

    # -- bag management (adapt.py calls these) ----------------------------
    def add_phrase(self, text: str) -> bool:
        n = norm(text)
        if not n:
            return False
        with self._lock:
            self._learned.add(n)
        return True

    def remove_phrase(self, text: str) -> bool:
        n = norm(text)
        with self._lock:
            had = n in self._learned
            self._learned.discard(n)
        return had

    def in_bag(self, text: str) -> bool:
        n = norm(text)
        return bool(n) and (n in self._bag or n in self._learned)

    def _refresh_learned(self) -> None:
        """Pick up phrases adapt.py wrote to Dirs.data; checked at most every 10 s."""
        ctx = self.ctx
        if ctx is None:
            return
        now = ctx.clock.now()
        if now - self._learned_checked < 10.0:
            return
        self._learned_checked = now
        try:
            p = Path(ctx.dirs.data) / LEARNED_FILE
            mt = p.stat().st_mtime if p.exists() else -2.0
        except Exception:               # noqa: BLE001
            return
        if mt == self._learned_mtime:
            return
        self._learned_mtime = mt
        if mt >= 0:
            fresh = _load_learned(p)
            with self._lock:
                self._learned |= fresh

    # -- core -------------------------------------------------------------
    def _cfg(self):
        if self.ctx is not None:
            return self.ctx.cfg.filters
        from .core import FilterCfg
        return FilterCfg()

    def _hint_for(self, ev: Evidence):
        h = ev.utt.ctx.get("hint") if ev.utt is not None and ev.utt.ctx else None
        return h or self._hint or DEFAULT_HINT

    @staticmethod
    def _vad_overlap(seg, spans, global_ov) -> Optional[float]:
        if spans:
            dur = max(1e-6, seg.end - seg.start)
            inside = 0.0
            for a, b in spans:
                inside += max(0.0, min(b, seg.end) - max(a, seg.start))
            return min(1.0, inside / dur)
        return global_ov

    def _seg_logit(self, seg, cfg, spans, global_ov, layers: dict) -> float:
        lp, ns, cr = seg.avg_logprob, seg.no_speech_prob, seg.compression_ratio
        dur = max(0.0, seg.end - seg.start)
        n = norm(seg.text)
        chars = len(n.replace(" ", ""))
        w = 0.0

        def add(name, v):
            nonlocal w
            w += v
            layers[name] = max(layers.get(name, 0.0), v)

        if ns > 0.6 and lp < -1.0:
            add("no_speech", W_OFFICIAL)
        if lp < cfg.lp_floor:
            add("lp_floor", W_LP_FLOOR)
        if cr > cfg.comp_max:
            add("compression", W_COMP)
        if dur > 0.2 and chars:
            cps = chars / dur
            if cps > cfg.cps_max:
                add("cps_high", W_CPS)
            elif cps < cfg.cps_min and dur >= 1.5 and lp < -0.4:
                add("cps_low", W_CPS)
        if dur < 0.4 and lp < -0.8:
            add("tiny", W_TINY)
        if seg.words:
            low = sum(1 for x in seg.words if x.p < 0.3)
            if low * 2 > len(seg.words):
                add("word_p", W_WORDP)
        ov = self._vad_overlap(seg, spans, global_ov)
        if ov is not None and ov < 0.5:
            add("vad_overlap", W_VAD)
        return w

    def analyze(self, ev: Evidence) -> HallAnalysis:
        tr = ev.tr
        a = HallAnalysis()
        raw = (tr.text or "").strip() if tr is not None else ""
        if tr is None or not raw:
            a.empty = True
            a.values = {"hall.p": 0.0, "asr.nwords": 0.0}
            a.p = 0.0
            if tr is not None and tr.ok:
                a.hard = (Verdict.IGNORE, "empty")
            return a

        cfg = self._cfg()
        self._refresh_learned()
        followup = bool(ev.conv.followup_open) or ev.feats.get("conv.followup_open", 0.0) >= 0.5
        source = getattr(ev.utt, "source", "auto")
        spans = ev.utt.ctx.get("vad_spans") if ev.utt.ctx else None
        global_ov = ev.feats.get("asr.vad_overlap", ev.utt.feats.get("asr.vad_overlap"))
        layers: dict = {}

        segs = list(tr.segments)
        if not segs:                    # transcript without metadata: synthesize neutral segment
            from .core import Segment
            segs = [Segment(0.0, max(tr.audio_s, 0.01), raw, 0.0, 0.0, 1.0)]

        # per-segment metadata, char-weighted into the utterance
        seg_logits, weights = [], []
        for s in segs:
            local: dict = {}
            seg_logits.append(self._seg_logit(s, cfg, spans, global_ov, local))
            weights.append(max(1, len(norm(s.text).replace(" ", ""))))
            for k, v in local.items():
                layers[k] = max(layers.get(k, 0.0), v)
        wsum = float(sum(weights))
        meta = sum(l * w for l, w in zip(seg_logits, weights)) / wsum

        # utterance-level numbers (also exported as asr.* features)
        dur = sum(max(0.0, s.end - s.start) for s in segs) or tr.audio_s
        lp = sum(s.avg_logprob * w for s, w in zip(segs, weights)) / wsum
        nsp = max(s.no_speech_prob for s in segs)
        comp = max(s.compression_ratio for s in segs)
        n_all = norm(raw)
        toks = n_all.split()
        chars = len(n_all.replace(" ", ""))
        a.values = {
            "asr.avg_logprob": lp, "asr.no_speech": nsp, "asr.compress": comp,
            "asr.cps": (chars / dur) if dur > 0 else 0.0, "asr.dur": dur,
            "asr.nwords": float(len(toks)),
        }
        if tr.lang_p:
            a.values["asr.lang_p"] = float(tr.lang_p)
        ovs = [self._vad_overlap(s, spans, global_ov) for s in segs]
        if all(o is not None for o in ovs):
            a.values["asr.vad_overlap"] = sum(o * w for o, w in zip(ovs, weights)) / wsum

        extra = 0.0
        text_out = raw
        phrase_ok = n_all in PLAUSIBLE_FOLLOWUPS
        plausible = followup and phrase_ok
        short_or_unsure = (lp < -0.5) or (dur < 1.5)

        # -- bag (whole utterance only)
        in_bag = n_all in self._bag or n_all in self._learned
        tag = (not n_all) or bool(_TAG_RE.match(raw) and not toks) or \
            bool(re.match(r"^\s*[\[\(\*♪♫].*[\]\)\*♪♫]\s*$", raw) and len(toks) <= 3)
        if tag:
            extra += W_TAG
            layers["tag"] = W_TAG
        elif in_bag:
            wb = W_BAG_LOW if short_or_unsure else W_BAG_HIGH
            if plausible:
                wb = min(wb, W_BAG_HIGH)
            elif not phrase_ok or not followup:
                wb += W_UNADDRESSED
            extra += wb
            layers["bag"] = wb

        # -- hint echo
        cleaned, removed = strip_hint_echo(raw, self._hint_for(ev))
        if removed:
            whole = not norm(cleaned)
            # a short confident read-back of two hint words may be a real request
            unsure = lp < -0.4 or nsp > 0.3 or removed >= 3 or whole and len(toks) >= 3
            if unsure:
                we = W_ECHO + (W_UNADDRESSED if whole and not followup else 0.0)
                extra += we
                layers["hint_echo"] = we
                a.echo = True
                text_out = cleaned
                toks = norm(cleaned).split()

        # -- repetition loops
        loop = find_loop(n_all.split())
        if loop and set(n_all.split()[loop[2]:loop[2] + loop[0]]) <= _INTERRUPT_WORDS:
            loop = None            # a user hammering "stop stop stop stop" is the opposite of a hallucination
        if loop:
            extra += W_LOOP
            layers["loop"] = W_LOOP
            text_out = " ".join(_collapse_loop(text_out.split())) if find_loop(
                [norm(w) for w in text_out.split()]) else text_out

        # -- lone fillers
        if toks and all(t in _PURE_FILLERS or t in _FILLER_FRIENDS for t in toks) \
                and any(t in _PURE_FILLERS for t in toks):
            wf = W_FILLER if followup else W_FILLER + W_UNADDRESSED
            extra += wf
            layers["filler"] = wf

        logit = BIAS + meta + extra
        a.logit = logit
        a.p = _sigmoid(logit)
        a.layers = [(k, v) for k, v in layers.items() if v]

        # -- trailing/leading hallucinated segments are stripped from the text
        if len(segs) > 1 and not (in_bag or tag):
            thr = _logit(cfg.hall_drop)
            keep = []
            for s, sl in zip(segs, seg_logits):
                sn = norm(s.text)
                bad_bag = (sn in self._bag or sn in self._learned) and \
                    (s.avg_logprob < -0.5 or (s.end - s.start) < 1.5)
                if BIAS + sl >= thr or (bad_bag and not (followup and sn in PLAUSIBLE_FOLLOWUPS)):
                    a.dropped_segments += 1
                else:
                    keep.append(s.text.strip())
            if keep and a.dropped_segments:
                text_out = " ".join(keep)

        # A bare hotword-prompt read-back ("Nimbus Claude ChatGPT") must not count as the wake word
        # (the wake matcher sees "nimbus" in it); only a command that survives echo stripping does.
        bare_echo = a.echo and not norm(cleaned)
        wake = (not bare_echo) and (ev.feats.get("wake.text", 0.0) > 0.0 or ev.feats.get("wake.hit", 0.0) >= 0.5)
        will_drop = a.p >= cfg.hall_drop and not wake and not plausible and source not in ("ptt", "barge")
        # Text is blanked only when the utterance is really dropped. With a wake word, push-to-talk or a
        # barge-in the pipeline still gets the (cleaned) words: losing "Nimbus open chrome" because the
        # decoder was unsure of one segment is the worse error.
        a.text = "" if will_drop else text_out.strip()

        # -- hard rule
        if will_drop:
            a.hard = (Verdict.IGNORE, "hallucination")
        a.values["hall.p"] = a.p
        return a

    # -- FeatureProvider --------------------------------------------------
    def compute(self, ev: Evidence) -> FeatureSet:
        self.counters["n"] += 1
        try:
            a = self.analyze(ev)
        except Exception as e:          # noqa: BLE001 - a provider must never break the decision
            self.counters["errors"] += 1
            return FeatureSet({})
        self.beat()
        self.last, self.last_text = a, a.text
        if a.empty:
            self.counters["empty"] += 1
            reasons = (Reason("empty", self.name, 0.0, "no text"),) if a.hard else ()
            return FeatureSet(a.values, reasons, a.hard)
        reasons = []
        if a.p >= 0.5:
            detail = ",".join(f"{k}:{v:g}" for k, v in a.layers)
            reasons.append(Reason("hallucination", self.name, a.logit, f"p={a.p:.2f} {detail}"))
        if a.echo:
            reasons.append(Reason("hint_echo", self.name, W_ECHO, "hotword prompt read back"))
        if a.hard:
            self.counters["dropped"] += 1
        return FeatureSet(a.values, tuple(reasons), a.hard)


register("hallucination")(HallucinationFilter)
