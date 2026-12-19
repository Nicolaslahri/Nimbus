"""selfvoice: reject Nimbus's own voice and system playback.

Three cooperating parts, one stage ("selfvoice"):

1. Timeline gate. Listens to bus ``tts.start{text}`` / ``tts.end`` and keeps a
   30 s log of what was spoken and when. ``tts.active`` is 1 from start until
   end + tail (400 ms). A start without an end can never wedge the gate: every
   entry carries a hard expiry derived from its text length.
2. Feature provider ("selfvoice" FeatureProvider):
   * ``tts.overlap``  fuzzy match of the transcript against recent TTS texts
     (difflib ratio, token Jaccard, and a containment score for echoes of part
     of a longer reply; the max wins). Tolerates ASR errors and Hinglish
     spelling differences (Devanagari is romanised, vowels are skeletonised).
   * ``play.corr``    peak normalised cross-correlation (lags 0..300 ms) of the
     utterance envelope against the aligned system-monitor reference, on 8 kHz
     decimated 10 ms envelopes. 0 when there is no reference.
   * hard rules (see ``compute``).
3. Frame-level echo guard: ``get_vad_bias()`` is +0.1 while TTS is active
   (incl. tail); the change is published on bus topic ``vad.bias``.

Reference ring: the aec module owns the monitor ring. Wire it with
``set_reference_provider(fn)`` where ``fn(t0, t1) -> bytes | None`` returns
16 kHz mono s16 PCM covering [t0, t1] on the capture clock (the stage asks for
300 ms of extra history before the utterance). Anything raised or returned
wrongly is treated as "no reference".

Times: TTS events are stamped with ``ctx.clock.now()`` unless the payload has
``t``; utterance times (``Utterance.t0/t1``) are assumed to be on that same
clock (capture Frame.t). No threads, I/O or heavy imports here.
"""
from __future__ import annotations

import array
import difflib
import math
import re
import threading
import unicodedata
from typing import Callable, Optional

from .core import (BYTES_PER_SECOND, Ctx, Evidence, FeatureSet, Frame, Health, Reason,
                   StageBase, Verdict, register)

__all__ = ["SelfVoice", "fuzzy_overlap", "envelope", "peak_xcorr", "romanize", "skeleton",
           "DEFAULT_BARGE_WORDS", "TAIL_S", "VAD_BIAS", "HISTORY_S", "ECHO_GRACE_S"]

TAIL_S = 0.4
HISTORY_S = 30.0
VAD_BIAS = 0.1
OVERLAP_HARD = 0.7
SPEECH_TAIL_S = 0.1        # tail used when deciding whether a finished utterance was spoken over the reply
OVERLAP_FLOOR = 0.4       # below this the text match is coincidence and costs the user nothing
PLAY_CORR_NOTE = 0.75
MAX_LAG_S = 0.30
ENV_HOP_S = 0.010
MIN_ENV_S = 0.30
MAX_CAND = 14
ECHO_GRACE_S = 2.0        # text echo can trail tts.end (playback buffers, reverb, late end event)
STRONG_VOICE = 0.60       # spk.sim at/above which the enrolled user is clearly the one talking

DEFAULT_BARGE_WORDS = frozenset({
    "stop", "wait", "cancel", "quiet", "silence", "pause", "enough", "hold",
    "ruko", "ruk", "rukko", "bas", "chup", "thehro", "theher", "shant",
    "रुको", "रुक", "बस", "चुप", "ठहरो", "शांत",
})
_BARGE_MAX_TOKENS = 6

# -- text helpers (fallbacks live here so we never block on textnorm) ------
_DEV_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j",
    "झ": "jh", "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t",
    "थ": "th", "द": "d", "ध": "dh", "न": "n", "प": "p", "फ": "f", "ब": "b", "भ": "bh",
    "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s",
    "ह": "h", "ळ": "l", "क़": "k", "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "r", "ढ़": "rh",
    "फ़": "f",
}
_DEV_VOW = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri",
            "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ऍ": "e"}
_DEV_MATRA = {"ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "ृ": "ri", "े": "e",
              "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e"}
_VIRAMA = "्"
_NASAL = {"ं": "n", "ँ": "n", "ः": "h"}
_DEV_DIGITS = {ord("०") + i: str(i) for i in range(10)}


def romanize(text: str) -> str:
    """Devanagari -> rough Latin; everything else passes through. Pure, fast."""
    if not any("ऀ" <= ch <= "ॿ" for ch in text):
        return text
    text = unicodedata.normalize("NFC", text).translate(_DEV_DIGITS)
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        # nukta combos arrive precomposed after NFC for most; handle explicit nukta
        if i + 1 < n and text[i + 1] == "़" and (ch + "़") in _DEV_CONS:
            ch = ch + "़"
            i += 1
        if ch in _DEV_CONS:
            out.append(_DEV_CONS[ch])
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt in _DEV_MATRA:
                out.append(_DEV_MATRA[nxt])
                i += 1
            elif nxt == _VIRAMA:
                i += 1
            else:
                out.append("a")          # inherent vowel (skeleton drops it anyway)
        elif ch in _DEV_VOW:
            out.append(_DEV_VOW[ch])
        elif ch in _NASAL:
            out.append(_NASAL[ch])
        elif "ऀ" <= ch <= "ॿ":
            pass                         # danda, stray marks
        else:
            out.append(ch)
        i += 1
    return "".join(out)


_PUNCT = re.compile(r"[^\w\s]|_", re.UNICODE)
_SPACE = re.compile(r"\s+")


def _norm_tokens(text: str) -> list[str]:
    if not text:
        return []
    t = romanize(unicodedata.normalize("NFKC", text)).lower()
    t = t.replace("’", "'")
    t = re.sub(r"(?<=\w)'(?=\w)", "", t)          # don't -> dont
    t = _PUNCT.sub(" ", t)
    return [w for w in _SPACE.split(t) if w]


_SKEL_SUBS = (("ph", "f"), ("kh", "k"), ("gh", "g"), ("bh", "b"), ("dh", "d"), ("th", "t"),
              ("chh", "c"), ("ch", "c"), ("sh", "s"), ("ck", "k"), ("q", "k"), ("w", "v"),
              ("z", "j"), ("x", "ks"), ("c", "k"))


def skeleton(tok: str) -> str:
    """Phonetic-ish key: collapses spelling variants (kya/kyaa/क्या, aapka/apka)."""
    s = tok
    for a, b in _SKEL_SUBS:
        s = s.replace(a, b)
    if not s:
        return s
    head, rest = s[0], re.sub(r"[aeiouyh]", "", s[1:])
    out = head + rest
    return re.sub(r"(.)\1+", r"\1", out)


def _tok_match(a: str, b: str) -> bool:
    if a == b:
        return True
    la, lb = len(a), len(b)
    if la < 3 or lb < 3:
        return False
    sa, sb = skeleton(a), skeleton(b)
    if len(sa) >= 2 and sa == sb:
        return True
    if min(la, lb) >= 4 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8:
        return True
    return len(sa) >= 3 and len(sb) >= 3 and difflib.SequenceMatcher(None, sa, sb).ratio() >= 0.85


def _map_to(tokens: list[str], ref: list[str]) -> list[str]:
    """Replace each token by the matching reference token so difflib sees ASR
    spelling noise as equality."""
    out = []
    vocab = list(dict.fromkeys(ref))
    for t in tokens:
        hit = t
        if t not in vocab:
            for r in vocab:
                if _tok_match(t, r):
                    hit = r
                    break
        out.append(hit)
    return out


def fuzzy_overlap(heard: str, spoken: str) -> float:
    """0..1 similarity of what ASR heard against one spoken text. max(ratio,
    jaccard, containment); containment is damped for fewer than 3 tokens so a
    lone common word never counts as an echo."""
    a, b = _norm_tokens(heard), _norm_tokens(spoken)
    if not a or not b:
        return 0.0
    m = _map_to(a, b)
    sm = difflib.SequenceMatcher(None, m, b, autojunk=False)
    ratio = sm.ratio()
    sa, sb = set(m), set(b)
    jac = len(sa & sb) / len(sa | sb)
    matched = sum(bl.size for bl in sm.get_matching_blocks())
    cont = (matched / len(m)) * min(1.0, len(m) / 3.0)
    return float(max(ratio, jac, cont))


# -- audio helpers ----------------------------------------------------------
def _to_i16(pcm: bytes) -> array.array:
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if array.array("H", [1]).tobytes()[0] != 1:      # big-endian host
        a.byteswap()
    return a


def envelope(pcm: bytes, hop_s: float = ENV_HOP_S) -> list[float]:
    """16 kHz s16 -> 8 kHz (pair average) -> mean |x| per hop. Pure python."""
    a = _to_i16(pcm)
    n = len(a) // 2
    if n == 0:
        return []
    dec = [(a[2 * i] + a[2 * i + 1]) * 0.5 for i in range(n)]
    h = max(1, int(round(8000 * hop_s)))
    return [sum(abs(x) for x in dec[i:i + h]) / h for i in range(0, n - h + 1, h)]


def _pearson(x: list[float], y: list[float]) -> float:
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    sxx = sum((v - mx) ** 2 for v in x)
    syy = sum((v - my) ** 2 for v in y)
    if sxx <= 1e-9 or syy <= 1e-9:
        return 0.0
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    return sxy / math.sqrt(sxx * syy)


def peak_xcorr(mic: list[float], ref: list[float], pad: int, max_lag: int) -> float:
    """mic envelope vs ref envelope that starts `pad` hops before the mic start.
    mic[i] ~ ref[pad + i - lag] for lag in 0..max_lag. Returns peak in 0..1."""
    n = len(mic)
    if n < int(MIN_ENV_S / ENV_HOP_S):
        return 0.0
    best = 0.0
    for lag in range(0, max_lag + 1):
        s = pad - lag
        if s < 0 or s + n > len(ref):
            continue
        c = _pearson(mic, ref[s:s + n])
        if c > best:
            best = c
    # short clips correlate by luck: shrink below 0.6 s
    return max(0.0, min(1.0, best * min(1.0, n / 60.0)))


# -- the stage ----------------------------------------------------------------
class _Seg:
    __slots__ = ("start", "end", "text", "expiry")

    def __init__(self, start: float, text: str, expiry: float):
        self.start = start
        self.end: Optional[float] = None
        self.text = text
        self.expiry = expiry


@register("selfvoice")
class SelfVoice(StageBase):
    name = "selfvoice"

    def __init__(self, ctx: Optional[Ctx] = None, *, tail_s: float = TAIL_S,
                 history_s: float = HISTORY_S, vad_bias: float = VAD_BIAS,
                 overlap_hard: float = OVERLAP_HARD):
        super().__init__(ctx)
        self.tail_s = tail_s
        self.history_s = history_s
        self.bias_amount = vad_bias
        self.overlap_hard = overlap_hard
        self._lock = threading.Lock()
        self._segs: list[_Seg] = []
        self._unsubs: list[Callable[[], None]] = []
        self._ref: Optional[Callable[[float, float], Optional[bytes]]] = None
        self._last_bias = 0.0
        self._barge = DEFAULT_BARGE_WORDS
        if ctx is not None:
            self._adopt(ctx)

    # -- lifecycle ---------------------------------------------------------
    def _adopt(self, ctx: Ctx) -> None:
        self.ctx = ctx
        words = getattr(getattr(ctx.cfg, "barge", None), "words", ()) or ()
        self._barge = frozenset(DEFAULT_BARGE_WORDS) | {w.lower() for w in words if " " not in w}

    def start(self, ctx: Ctx) -> None:
        self.stop()
        super().start(ctx)
        self._adopt(ctx)
        self._unsubs = [ctx.bus.subscribe("tts.start", self._on_start),
                        ctx.bus.subscribe("tts.end", self._on_end)]
        ctx.beats.register(self.name, 30.0)

    def stop(self) -> None:
        for u in self._unsubs:
            try:
                u()
            except Exception:
                pass
        self._unsubs = []
        super().stop()

    def reset(self) -> None:
        """Forget all active TTS (never leaves tts.active stuck)."""
        with self._lock:
            now = self._now()
            for s in self._segs:
                if s.end is None:
                    s.end = now
        self._publish_bias()

    def set_reference_provider(self, fn: Optional[Callable[[float, float], Optional[bytes]]]) -> None:
        self._ref = fn

    # -- clock -------------------------------------------------------------
    def _now(self) -> float:
        return self.ctx.clock.now() if self.ctx is not None else 0.0

    # -- bus handlers ---------------------------------------------------------
    def _on_start(self, p: dict) -> None:
        self.tts_start(str(p.get("text", "") or ""), p.get("t"))

    def _on_end(self, p: dict) -> None:
        self.tts_end(p.get("t"))

    def tts_start(self, text: str = "", t: Optional[float] = None) -> None:
        now = self._now() if t is None else float(t)
        nwords = len(text.split())
        expiry = now + min(120.0, 6.0 + 0.7 * nwords)      # never stuck on a lost tts.end
        with self._lock:
            self._segs.append(_Seg(now, text, expiry))
            self._prune_locked(now)
        self.counters["tts_start"] += 1
        self._publish_bias()

    def tts_end(self, t: Optional[float] = None) -> None:
        now = self._now() if t is None else float(t)
        with self._lock:
            for s in self._segs:
                if s.end is None:
                    s.end = max(now, s.start)
        self.counters["tts_end"] += 1
        self._publish_bias()

    def _prune_locked(self, now: float) -> None:
        keep = []
        for s in self._segs:
            end = s.end if s.end is not None else s.expiry
            if end + self.tail_s >= now - self.history_s:
                keep.append(s)
        self._segs = keep

    def _eff_end(self, s: _Seg, tail: Optional[float] = None) -> float:
        """End of the gated window of a segment, incl. tail; capped by expiry."""
        e = s.end if s.end is not None else s.expiry
        return min(e, s.expiry) + (self.tail_s if tail is None else tail)

    # -- timeline queries --------------------------------------------------------
    def active_at(self, t0: float, t1: Optional[float] = None, tail: Optional[float] = None) -> bool:
        t1 = t0 if t1 is None else t1
        with self._lock:
            return any(s.start <= t1 and self._eff_end(s, tail) >= t0 for s in self._segs)

    def tts_active(self) -> bool:
        now = self._now()
        return self.active_at(now, now)

    def recent_texts(self, now: Optional[float] = None, *, t0: Optional[float] = None,
                     t1: Optional[float] = None, grace: float = ECHO_GRACE_S
                     ) -> list[tuple[float, str]]:
        """Recent TTS texts. With t0/t1 only those whose playback window (plus
        ``grace``) is close in time to [t0, t1]: a user repeating Nimbus's words
        10 s later is a real command, not an echo."""
        now = self._now() if now is None else now
        with self._lock:
            self._prune_locked(now)
            segs = self._segs
            if t0 is not None:
                t1 = t0 if t1 is None else t1
                segs = [s for s in segs if s.start - 0.3 <= t1 and self._eff_end(s) + grace >= t0]
            return [(s.start, s.text) for s in segs if s.text]

    def get_vad_bias(self) -> float:
        """+0.1 on the VAD on-threshold while TTS is active (incl. tail)."""
        return self.bias_amount if self.tts_active() else 0.0

    def _publish_bias(self) -> None:
        b = self.get_vad_bias()
        if b != self._last_bias:
            self._last_bias = b
            if self.ctx is not None:
                self.ctx.bus.publish("vad.bias", {"bias": b})

    # -- frame stage ---------------------------------------------------------------
    def process(self, f: Frame) -> Optional[Frame]:
        """Pass-through; just keeps the bias edge-published and the heartbeat fresh."""
        self._publish_bias()
        self.beat()
        return f

    def annotate(self, utt) -> bool:
        """Set utt.ctx['tts_active'] / ['tts_text']. Returns tts_active."""
        t1 = utt.t1 if utt.t1 > utt.t0 else utt.t0 + utt.audio_s
        act = self.active_at(utt.t0, t1)
        utt.ctx["tts_active"] = act
        texts = self.recent_texts()
        utt.ctx["tts_text"] = texts[-1][1] if texts else ""
        return act

    # -- features ---------------------------------------------------------------------
    def overlap(self, text: str, now: Optional[float] = None, *, t0: Optional[float] = None,
                t1: Optional[float] = None) -> float:
        texts = [t for _, t in self.recent_texts(now, t0=t0, t1=t1)]
        if not text or not texts:
            return 0.0
        cands = texts[-MAX_CAND:]
        if len(cands) > 1:      # an utterance can span chunks of one reply
            cands = cands + [" ".join(cands), " ".join(cands[-2:])]
        return max(fuzzy_overlap(text, c) for c in cands)

    def _is_barge(self, ev: Evidence) -> bool:
        if ev.utt.source == "barge" or float(ev.feats.get("barge.word", 0) or 0) > 0:
            return True
        if ev.tr is None:
            return False
        toks = _norm_tokens(ev.tr.text)
        raw = ev.tr.text.lower().split()
        if not toks or len(toks) > _BARGE_MAX_TOKENS:
            return False
        return any(t in self._barge for t in toks) or any(t.strip(".,!?") in self._barge for t in raw)

    def play_corr(self, utt) -> float:
        fn = self._ref
        if fn is None or not utt.pcm:
            return 0.0
        try:
            t0 = utt.t0
            t1 = utt.t0 + len(utt.pcm) / BYTES_PER_SECOND
            ref = fn(t0 - MAX_LAG_S, t1)
            if not ref or len(ref) < 2000:
                return 0.0
            mic_env = envelope(utt.pcm)
            ref_env = envelope(ref)
            if not mic_env or not ref_env:
                return 0.0
            # ref starts MAX_LAG_S before the utterance, unless provider returned less
            pad = int(round(MAX_LAG_S / ENV_HOP_S))
            extra = len(ref_env) - len(mic_env) - pad
            if extra < 0:
                pad = max(0, len(ref_env) - len(mic_env))
            return peak_xcorr(mic_env, ref_env, pad, int(round(MAX_LAG_S / ENV_HOP_S)))
        except Exception:
            self.counters["ref_err"] += 1
            return 0.0

    def compute(self, ev: Evidence) -> FeatureSet:
        utt = ev.utt
        self.beat()
        act = self.annotate(utt)
        values: dict[str, float] = {"tts.active": 1.0 if act else 0.0}
        reasons: list[Reason] = []
        hard = None
        text = ev.tr.text.strip() if ev.tr is not None and ev.tr.ok else ""
        t1 = utt.t1 if utt.t1 > utt.t0 else utt.t0 + utt.audio_s
        # the speech itself starts after the pre-roll; the pre-roll must not make a
        # quick answer right after TTS look like speech during TTS
        sp0 = min(utt.t0 + max(0, getattr(utt, "preroll_ms", 0)) / 1000.0, t1)
        # speech that begins right after the reply ends (an eager "another one") is not "speech during
        # tts": the full tail is for gating the VAD and the barge detector, not for dropping the user
        act_speech = self.active_at(sp0, t1, tail=min(self.tail_s, SPEECH_TAIL_S))
        if text:
            ov = self.overlap(text, t0=sp0, t1=t1)
            if ov < OVERLAP_FLOOR:
                ov = 0.0            # a couple of shared small words ("and", "one") is not an echo
            values["tts.overlap"] = round(ov, 4)
        corr = self.play_corr(utt)
        values["play.corr"] = round(corr, 4)
        if corr >= PLAY_CORR_NOTE:
            reasons.append(Reason("play_corr", self.name, corr, "matches system playback"))

        if utt.source != "ptt" and text:
            ov = values.get("tts.overlap", 0.0)
            if ov >= self.overlap_hard:
                reasons.append(Reason("tts_echo", self.name, ov, f"overlap={ov:.2f}"))
                hard = (Verdict.IGNORE, "tts_echo")
            elif act_speech and not self._is_barge(ev):
                sim = ev.feats.get("spk.sim")
                enrolled = float(ev.feats.get("spk.enrolled", 0) or 0) > 0.5
                thr = self.ctx.cfg.speaker.soft_thr if self.ctx is not None else 0.4
                wake_ok = float(ev.feats.get("wake.text", 0) or 0) > 0
                if sim is None:
                    voice_ok = not enrolled
                else:
                    voice_ok = float(sim) >= thr
                # an open conversation + the enrolled user clearly talking + no textual
                # echo: a spoken-over answer / correction, not leakage
                convo = bool(getattr(ev.conv, "followup_open", False)
                             or getattr(ev.conv, "pending_q", False))
                strong = (convo and sim is not None and float(sim) >= STRONG_VOICE and ov < 0.5)
                if not ((wake_ok and voice_ok) or strong):
                    reasons.append(Reason("tts_echo", self.name, 1.0, "speech during tts"))
                    hard = (Verdict.IGNORE, "tts_echo")
        return FeatureSet(values, tuple(reasons), hard)

    def health(self) -> Health:
        h = super().health()
        h.counters["tts_texts"] = len(self._segs)
        h.counters["has_reference"] = 1 if self._ref else 0
        return h
