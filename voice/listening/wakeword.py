"""Two-path wake detection for Nimbus listening.

(A) Audio wake: a WakeBackend scores every 20 ms frame. WakeWord applies the
    threshold (+media/game bonus, +tts bonus), needs `patience` consecutive
    hits, publishes bus `wake.hit`, attaches wake.hit / wake.score to the next
    utterance (hit time within [utt.t0 - 1 s, utt.t1]) and tracks "bare wake"
    (a hit with no speech after it within 1.2 s) which arms the follow-up
    window for 10 s.
(B) Text wake: FeatureProvider.compute scans the first and last 3 words of the
    transcript with tolerant matching (Latin and Devanagari variants, Hindi
    vocatives) and yields wake.text, the stripped `text_after_wake`, hint-word
    echo rejection and a third-person down-weight (lex.other_addressee).

Never raises into the frame thread, never blocks: backend errors and slow calls
degrade to text-only wake and retry later. Heavy deps (openwakeword, numpy) are
lazy and optional. No threads, I/O or model loads at import.
"""
from __future__ import annotations

import array
import collections
import difflib
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, Sequence, runtime_checkable

from .core import (F_GAP, Ctx, Evidence, FeatureSet, Frame, Health, Mode, Reason,
                   StageBase, register)

__all__ = [
    "WakeBackend", "FakeWake", "OpenWakeWordBackend", "WakeWord", "Armed", "WakeHit",
    "TextWake", "text_wake", "wake_split", "DEFAULT_HINTS",
]

# ----------------------------------------------------------------------
# Tunables (cfg.wake overrides via getattr where the field exists)
# ----------------------------------------------------------------------
BARE_WAIT_S = 1.2        # hit with no speech after this long => bare wake
ARM_S = 10.0             # armed window the followup module consumes
TTS_BONUS = 0.1
HIT_KEEP_S = 6.0
ATTACH_BEFORE_S = 1.0    # hit may precede utt.t0 by this much
FOLLOW_MIN_S = 0.6       # speech after hit that counts as "a command followed"
SPEECH_AFTER_S = 0.25    # speech starting later than hit.t + this follows it
REFRACTORY_S = 0.8
SLOW_CALL_S = 0.5
SLOW_LIMIT = 3
ERROR_LIMIT = 5
RETRY_S = 30.0
TTS_STALE_S = 60.0
TTS_TAIL_S = 0.4

DEFAULT_HINTS = ("nimbus", "claude", "chatgpt", "discord", "spotify")
_HINT_EXTRA = frozenset({"gpt", "youtube", "chrome", "firefox", "whatsapp", "telegram"})


# ----------------------------------------------------------------------
# (A) audio backends
# ----------------------------------------------------------------------
@runtime_checkable
class WakeBackend(Protocol):
    name: str
    available: bool

    def score(self, frame: Frame) -> float: ...
    def reset(self) -> None: ...


class FakeWake:
    """Scripted backend. `script` is a sequence of floats consumed one per frame
    (after it ends: `default`), a dict {frame_index: score}, or a callable(frame)."""
    name = "fake"
    available = True

    def __init__(self, script: Any = (), default: float = 0.0):
        self.script = script
        self.default = default
        self.i = 0
        self.resets = 0

    def score(self, frame: Frame) -> float:
        i = self.i
        self.i += 1
        s = self.script
        if callable(s):
            return float(s(frame))
        if isinstance(s, dict):
            return float(s.get(i, self.default))
        return float(s[i]) if i < len(s) else float(self.default)

    def reset(self) -> None:
        self.resets += 1


class OpenWakeWordBackend:
    """openWakeWord (ONNX) with a custom 'nimbus' model, built-in VAD gate 0.5 and
    an optional custom verifier. Lazy import; `available` / `reason` say why not."""
    name = "oww"
    CHUNK = 1280                      # samples (80 ms) per predict call

    def __init__(self, model_path: str = "", verifier_path: str = "",
                 vad_threshold: float = 0.5, model_factory: Optional[Callable[..., Any]] = None):
        self.model_path = model_path or ""
        self.verifier_path = verifier_path or ""
        self.vad_threshold = vad_threshold
        self._factory = model_factory
        self._model: Any = None
        self._np: Any = None
        self._buf = bytearray()
        self._last = 0.0
        self.available = False
        self.reason = "not loaded"

    def load(self) -> bool:
        if self._model is not None:
            return True
        try:
            if self._factory is None:
                try:
                    from openwakeword.model import Model          # type: ignore
                except Exception as e:
                    self.reason = f"openwakeword not installed ({type(e).__name__})"
                    return False
                self._factory = Model
            if not self.model_path:
                self.reason = "no wake model path configured"
                return False
            if not os.path.exists(self.model_path) and not getattr(self._factory, "_fake", False):
                self.reason = f"wake model not found: {self.model_path}"
                return False
            try:
                import numpy                                      # type: ignore
                self._np = numpy
            except Exception:
                self._np = None
            self._model = self._build()
            self.available = True
            self.reason = "ok"
            return True
        except Exception as e:                                    # never fatal
            self._model = None
            self.available = False
            self.reason = f"load failed: {type(e).__name__}: {e}"
            return False

    def _build(self) -> Any:
        kw: dict[str, Any] = dict(wakeword_models=[self.model_path], inference_framework="onnx",
                                  vad_threshold=self.vad_threshold)
        if self.verifier_path:
            name = os.path.splitext(os.path.basename(self.model_path))[0]
            kw["custom_verifier_models"] = {name: self.verifier_path}
            kw["custom_verifier_threshold"] = 0.1
        for drop in ((), ("custom_verifier_models", "custom_verifier_threshold"),
                     ("custom_verifier_models", "custom_verifier_threshold", "vad_threshold")):
            k = {a: b for a, b in kw.items() if a not in drop}
            try:
                return self._factory(**k)                         # type: ignore[misc]
            except TypeError:
                continue
        raise RuntimeError("Model() rejected all argument sets")

    def score(self, frame: Frame) -> float:
        if self._model is None:
            return 0.0
        self._buf += frame.pcm
        n = self.CHUNK * 2
        while len(self._buf) >= n:
            chunk = bytes(self._buf[:n])
            del self._buf[:n]
            if self._np is not None:
                x = self._np.frombuffer(chunk, dtype=self._np.int16)
            else:
                x = array.array("h")
                x.frombytes(chunk)
            out = self._model.predict(x)
            if isinstance(out, dict) and out:
                self._last = max(float(v) for v in out.values())
            elif isinstance(out, (int, float)):
                self._last = float(out)
        return self._last

    def reset(self) -> None:
        self._buf.clear()
        self._last = 0.0
        m = self._model
        if m is not None and hasattr(m, "reset"):
            try:
                m.reset()
            except Exception:
                pass


# ----------------------------------------------------------------------
# (B) text wake
# ----------------------------------------------------------------------
_TOKEN_RE = re.compile(r"[A-Za-z0-9À-ɏऀ-ॣ०-ॿ‌‍]+"
                       r"(?:['’][A-Za-z]+)?")
_DEV_RE = re.compile(r"[ऀ-ॿ]")
_KNOWN_LAT = frozenset({"nimbus", "nimbas", "nimbuss", "nimbos", "nimbis", "nimbuz", "nimbush",
                        "nembus", "nimbass", "nimbusss", "nimbuus", "mimbus",
                        # how Whisper wrote "Nimbus" live (2026-12-21: "members", "Limber scroll up") and close ones;
                        # "number" stays out ("number 2" answers a question)
                        "members", "member", "limber", "limbus", "lumbus", "nimbuses", "nimbo", "limbos",
                        # the spoken wake word since 2026-12-21 (asr_worker.SPOKEN_WAKE)
                        "sonic", "sonik"})
_SKELETON_DEV = frozenset({"नमबस", "नमबश"})
_FILLERS = frozenset({"hey", "hi", "hello", "hallo", "ok", "okay", "oi", "oye", "arre", "arey",
                      "are", "ae", "abe", "suno", "sun", "listen", "yo", "hay", "he",
                      "ए", "ऐ", "अरे", "ओए", "सुनो", "सुन", "हे", "हेलो", "ओके", "हाय", "अबे", "ओ"})
_VOCATIVES = frozenset({"bhai", "bhaiya", "bhaiyya", "yaar", "yar", "ji", "bro", "bruh", "dude",
                        "buddy", "dost", "sir", "boss", "भाई", "भैया", "यार", "जी", "दोस्त", "बॉस"})
_COPULA_STRONG = frozenset({"is", "was", "has", "had", "seems", "looks", "uses", "works"})
_COPULA_OK_NEXT = frozenset({"it", "there", "anything", "my", "that"})   # "nimbus is it raining?"
_HI_COP = frozenset({"hai", "tha", "thi", "hain", "ek", "bahut", "kaafi", "है", "था", "थी", "एक",
                     "बहुत", "काफी"})
_PREV_CUES = frozenset({"the", "this", "that", "called", "named", "using", "about", "with", "of",
                        "from", "by", "project", "like"})
_NEXT_NOUNS = frozenset({"project", "repo", "repository", "github", "codebase", "logo", "feature"})


@dataclass
class _Tok:
    raw: str
    start: int
    end: int
    low: str            # lowercase, possessive removed
    lat: str            # a-z only, accents stripped ("" if not latin)
    skel: str           # devanagari skeleton ("" if none)
    poss: bool = False

    @property
    def filler(self) -> bool:
        return self.low in _FILLERS

    @property
    def voc(self) -> bool:
        return self.low in _VOCATIVES


def _skeleton(s: str) -> str:
    out = []
    for ch in s:
        o = ord(ch)
        if ch in "ँंः":
            out.append("म")
        elif 0x093C <= o <= 0x094D or o in (0x0962, 0x0963, 0x200C, 0x200D):
            continue
        elif ch == "व":
            out.append("ब")
        elif "ऀ" <= ch <= "ॿ":
            out.append(ch)
    return "".join(out)


def _tokenize(text: str) -> list[_Tok]:
    toks = []
    for m in _TOKEN_RE.finditer(text or ""):
        raw = m.group(0)
        poss = raw.lower().endswith(("'s", "’s"))
        base = raw[:-2] if poss else raw
        low = unicodedata.normalize("NFC", base.lower())
        if _DEV_RE.search(base):
            lat, skel = "", _skeleton(base)
        else:
            nk = unicodedata.normalize("NFKD", base.lower())
            lat = re.sub(r"[^a-z]", "", "".join(c for c in nk if not unicodedata.combining(c)))
            skel = ""
        toks.append(_Tok(raw, m.start(), m.end(), low, lat, skel, poss))
    return toks


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


# The spoken names that wake it. None = every known form of "Nimbus" plus "Sonic" (tests, older setups). The app sets
# {"sonic", "sonik"} (owner 2026-12-21: Sonic only; "Nimbus" and its mishearings - members, limber - woke it by mistake).
SPOKEN_NAMES: Optional[frozenset] = None


def _name_q(lat: str, skel: str) -> float:
    """Quality 0..1 that this latin/devanagari string is the name."""
    if SPOKEN_NAMES is not None:
        return 1.0 if lat and lat in SPOKEN_NAMES else 0.0
    if lat:
        if lat in _KNOWN_LAT:
            return 1.0
        # the final sibilant is required: "nimbu"/"nimboo" is the Hindi word for lemon
        if (lat[0] in "nm" and 4 <= len(lat) <= 9 and lat.endswith(("s", "z", "sh"))
                and _ratio(lat, "nimbus") >= 0.8):
            return 0.95
    elif skel:
        if skel in _SKELETON_DEV:
            return 1.0
        # "निंबू" (lemon) has no final sibilant, so it never counts as the name
        if (len(skel) >= 3 and skel[0] == "न" and skel[-1] in "सशज"
                and _ratio(skel, "नमबस") >= 0.85):
            return 0.95
    return 0.0


def _find_names(toks: Sequence[_Tok]) -> list[tuple[int, int, float, bool]]:
    """(i, j, quality, possessive) spans, j exclusive."""
    out = []
    n = len(toks)
    i = 0
    while i < n:
        t = toks[i]
        q = _name_q(t.lat, t.skel)
        if q:
            out.append((i, i + 1, q, t.poss))
            i += 1
            continue
        if i + 1 < n:
            u = toks[i + 1]
            q = 0.0
            if t.lat and u.lat and len(t.lat) <= 5 and len(u.lat) <= 5:
                q = _name_q(t.lat + u.lat, "")
            elif t.skel and u.skel:
                q = _name_q("", t.skel + u.skel)
            if q:
                out.append((i, i + 2, min(q, 0.97), u.poss))
                i += 2
                continue
        i += 1
    return out


@dataclass
class TextWake:
    score: float = 0.0            # wake.text
    kind: str = "none"            # start | mid | end | none | hint_echo
    other_addressee: float = 0.0
    third_person: bool = False
    hint_echo: bool = False
    matched: str = ""
    after: str = ""               # transcript with the wake phrase stripped


def _is_hint_echo(toks: Sequence[_Tok], names, hints: Sequence[str]) -> bool:
    """Transcript made only of hint words (the ASR hotword prompt echoed back)."""
    hset = {h.lower() for h in hints} | _HINT_EXTRA
    starts = {i: j for i, j, _q, _p in names}
    seq: list[str] = []
    k = 0
    while k < len(toks):
        if k in starts:
            seq.append("nimbus")
            k = starts[k]
        elif toks[k].lat in hset:
            seq.append(toks[k].lat)
            k += 1
        else:
            return False
    if len(seq) < 2:
        return False
    if len(set(seq)) == 1:
        return len(seq) >= 3                         # "Nimbus Nimbus Nimbus" loop
    if len(set(seq)) >= 3:
        return True
    prompt = [h.lower() for h in hints]
    return any(prompt[a:a + len(seq)] == seq for a in range(len(prompt)))


def _strip_wake(text: str, toks: Sequence[_Tok], i: int, j: int, kind: str) -> str:
    drop = set(range(i, j))
    k = j
    while k < len(toks) and k < j + 2 and toks[k].voc:
        drop.add(k)
        k += 1
    k = i - 1
    while k >= 0 and (toks[k].voc or toks[k].filler):
        drop.add(k)
        k -= 1
    if kind == "start":
        drop.update(range(0, i))
    keep, pos = [], 0
    for idx, t in enumerate(toks):
        if idx in drop:
            keep.append(text[pos:t.start])
            pos = t.end
    keep.append(text[pos:])
    s = "".join(keep)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    s = re.sub(r"^[\s,;:.!\-–—]+", "", s)
    s = re.sub(r"[,;:\-–—]+([.!?]*)$", r"\1", s)
    s = re.sub(r"[\s,;:\-–—]+$", "", s)
    return s.strip()


def text_wake(text: str, hints: Sequence[str] = DEFAULT_HINTS) -> TextWake:
    """Pure text-wake analysis. wake.text: 1.0 name at start (after fillers),
    0.7 within first 3 / last 3 words, 0 otherwise; down-weighted for
    third-person mentions; 0 for hint-word echoes."""
    text = text or ""
    toks = _tokenize(text)
    res = TextWake(after=text.strip())
    if not toks:
        return res
    names = _find_names(toks)
    if not names:
        return res
    if _is_hint_echo(toks, names, hints):
        res.hint_echo, res.kind = True, "hint_echo"
        return res
    n = len(toks)
    best: Optional[tuple[float, str, int, int, bool]] = None
    for i, j, q, poss in names:
        if i < 3 and all(t.filler for t in toks[:i]):
            kind, base = "start", 1.0
        elif i < 3:
            kind, base = "mid", 0.7
        elif j > n - 3:
            kind, base = "end", 0.7
        else:
            continue
        cand = (base * q, kind, i, j, poss)
        if best is None or cand[0] > best[0]:
            best = cand
    if best is None:
        return res
    score, kind, i, j, poss = best
    nxt = toks[j].low if j < n else ""
    nxt2 = toks[j + 1].low if j + 1 < n else ""
    prv = toks[i - 1].low if i > 0 else ""
    third = False
    if poss:
        third = True
    elif nxt in _COPULA_STRONG and n >= 4 and nxt2 not in _COPULA_OK_NEXT:
        third = True
    elif nxt in _HI_COP and n >= 5:
        third = True
    elif kind != "start" and (prv in _PREV_CUES or (nxt in _NEXT_NOUNS and n >= 4)):
        third = True
    other = 0.0
    if third:
        score *= 0.4
        other = 0.8
    elif kind == "mid" and n > 7:
        score *= 0.6
        other = 0.5
    res.score = round(score, 4)
    res.kind = kind
    res.other_addressee = other
    res.third_person = third
    res.matched = " ".join(t.raw for t in toks[i:j])
    res.after = _strip_wake(text, toks, i, j, kind)
    return res


def wake_split(text: str, hints: Sequence[str] = DEFAULT_HINTS) -> tuple[float, str]:
    """(wake.text score, text with the wake phrase removed)."""
    r = text_wake(text, hints)
    return r.score, r.after


# ----------------------------------------------------------------------
# Wake events
# ----------------------------------------------------------------------
@dataclass
class WakeHit:
    t: float
    score: float
    followed: bool = False        # speech followed (not bare)
    consumed: bool = False        # attached to an utterance with speech after the hit
    bare_emitted: bool = False
    utt_ids: set = field(default_factory=set)


@dataclass
class Armed:
    """Bare wake: Nimbus was called but nothing was said. Followup consumes it."""
    t: float
    score: float
    expires: float
    utt_id: Optional[int] = None


def _mode_of(v: Any) -> Optional[Mode]:
    if isinstance(v, Mode):
        return v
    if isinstance(v, str):
        for m in Mode:
            if v.lower() in (m.value, m.name.lower()):
                return m
    return None


# ----------------------------------------------------------------------
# The stage
# ----------------------------------------------------------------------
@register("wakeword")
class WakeWord(StageBase):
    """FrameStage tap (process) + FeatureProvider (compute) + bare-wake tracker."""
    name = "wakeword"

    def __init__(self, ctx: Optional[Ctx] = None, backend: Optional[WakeBackend] = None):
        super().__init__(ctx)
        self._lock = threading.RLock()
        self._explicit = backend
        self.backend: Optional[WakeBackend] = backend
        self.mode = Mode.ACTIVE
        self._tts = False
        self._tts_since = 0.0
        self._tts_tail_until = -1e9
        self._unsubs: list[Callable[[], None]] = []
        self._hits: collections.deque[WakeHit] = collections.deque(maxlen=16)
        self._scores: collections.deque[tuple[float, float]] = collections.deque(maxlen=2000)
        self._streak = 0
        self._above = False
        self._last_hit_t = -1e9
        self._last_t = 0.0
        self._armed: Optional[Armed] = None
        self._bare: list[Armed] = []
        self._callbacks: list[Callable[[Armed], None]] = []
        self._degraded_until: Optional[float] = None
        self._slow = 0
        self._errs = 0
        self._frames = 0
        self.last_text: Optional[TextWake] = None
        self.backend_note = ""

    # -- config -------------------------------------------------------
    def _c(self, name: str, default: Any) -> Any:
        if self.ctx is None:
            return default
        return getattr(self.ctx.cfg.wake, name, default)

    def _now(self) -> float:
        return self.ctx.clock.now() if self.ctx is not None else time.monotonic()

    def _hints(self) -> tuple[str, ...]:
        h = getattr(self.ctx.cfg.asr, "hint_words", None) if self.ctx is not None else None
        return tuple(h) if h else DEFAULT_HINTS

    # -- lifecycle ----------------------------------------------------
    def start(self, ctx: Ctx) -> None:
        super().start(ctx)
        self._unsubs = [ctx.bus.subscribe("tts.start", self._on_tts_start),
                        ctx.bus.subscribe("tts.end", self._on_tts_end),
                        ctx.bus.subscribe("mode.changed", self._on_mode)]
        self._setup_backend()

    def stop(self) -> None:
        for u in self._unsubs:
            try:
                u()
            except Exception:
                pass
        self._unsubs = []
        super().stop()

    def _setup_backend(self) -> None:
        if self._explicit is not None:
            self.backend = self._explicit
            self.backend_note = f"explicit:{getattr(self._explicit, 'name', '?')}"
            return
        engine = str(self._c("engine", "oww"))
        self.backend = None
        if engine in ("text", "off", "none", ""):
            self.backend_note = f"engine={engine}: audio wake off"
            return
        if engine == "oww":
            b = OpenWakeWordBackend(
                model_path=str(self._c("model_path", "") or os.environ.get("NIMBUS_WAKE_MODEL", "")),
                verifier_path=str(self._c("verifier_path", "") or ""),
                vad_threshold=float(self._c("vad_threshold", 0.5)))
            if b.load():
                self.backend = b
                self.backend_note = "oww ok"
            else:
                self.backend_note = f"oww not available: {b.reason}; text wake is primary"
                self.counters["backend_unavailable"] += 1
            return
        self.backend_note = f"unknown wake engine {engine!r}; text wake is primary"

    def reset(self) -> None:
        with self._lock:
            self._streak = 0
            self._above = False
            self._hits.clear()
            self._scores.clear()
            self._armed = None
            self._bare.clear()
            self._slow = self._errs = 0
        if self.backend is not None:
            try:
                self.backend.reset()
            except Exception:
                self.counters["errors"] += 1

    def restart(self, level: int = 0) -> None:
        """Supervisable: 0 reset, >=1 rebuild the backend and clear degradation."""
        self.reset()
        if level >= 1:
            self._degraded_until = None
            if self.ctx is not None:
                self._setup_backend()

    def health(self) -> Health:
        if not self._started:
            state = "stopped"
        elif self.backend is None:
            state = "text_only"
        elif self._degraded_until is not None:
            state = "degraded"
        else:
            state = "running"
        return Health(self._started, state, self._last_beat, dict(self.counters))

    # -- context events -----------------------------------------------
    def set_mode(self, mode: Any) -> None:
        m = _mode_of(mode)
        if m is not None:
            self.mode = m

    def set_tts_active(self, on: bool) -> None:
        on = bool(on)
        now = self._now()
        if self._tts and not on:
            self._tts_tail_until = now + TTS_TAIL_S      # speaker/room echo outlives tts.end
        self._tts = on
        self._tts_since = now

    def _tts_active(self, now: float) -> bool:
        if self._tts and now - self._tts_since > TTS_STALE_S:     # never stuck on a lost tts.end
            self._tts = False
        return self._tts or now < self._tts_tail_until

    def _on_tts_start(self, p: dict) -> None:
        self.set_tts_active(True)

    def _on_tts_end(self, p: dict) -> None:
        self.set_tts_active(False)

    def _on_mode(self, p: dict) -> None:
        self.set_mode(p.get("mode") if isinstance(p, dict) else p)

    def threshold(self, mode: Optional[Mode] = None, tts: Optional[bool] = None) -> float:
        thr = float(self._c("threshold", 0.5))
        m = mode or self.mode
        if m in (Mode.MEDIA, Mode.GAME):
            thr += float(self._c("media_bonus", 0.12))
        if self._tts_active(self._now()) if tts is None else tts:
            thr += float(self._c("tts_bonus", TTS_BONUS))
        return thr

    # -- (A) frame path -----------------------------------------------
    def process(self, f: Frame) -> Optional[Frame]:
        """Tap. Always returns the frame; never raises."""
        try:
            self._process(f)
        except Exception:
            self.counters["errors"] += 1
            self._streak = 0
            self._note_error()
        return f

    def _audio_ok(self, now: float) -> bool:
        if self.backend is None:
            return False
        if self._degraded_until is not None:
            if now < self._degraded_until:
                return False
            self._degraded_until = None               # retry the backend
            self._slow = self._errs = 0
            self.counters["retries"] += 1
        return True

    def _note_error(self) -> None:
        self._errs += 1
        if self._errs >= int(self._c("error_limit", ERROR_LIMIT)):
            self._degrade("errors")

    def _degrade(self, why: str) -> None:
        self._degraded_until = self._last_t + float(self._c("retry_s", RETRY_S))
        self._streak = 0
        self.counters["degraded"] += 1
        self.counters[f"degraded_{why}"] += 1

    def _process(self, f: Frame) -> None:
        self._last_t = f.t
        self._frames += 1
        if self._frames % 50 == 1:
            self.beat()
        self.poll(f.t)
        if self.ctx is not None:
            self.ctx.fault.hit("wake.process")
        if not self._audio_ok(f.t):
            return
        if f.flags & F_GAP:                           # dropped audio: stale model context
            self._streak = 0
            self.backend.reset()                      # type: ignore[union-attr]
        t0 = time.monotonic()
        s = float(self.backend.score(f))              # type: ignore[union-attr]
        if time.monotonic() - t0 > float(self._c("slow_s", SLOW_CALL_S)):
            self.counters["slow"] += 1
            self._slow += 1
            if self._slow >= SLOW_LIMIT:
                self._degrade("slow")
        else:
            self._slow = 0
        self._errs = 0
        if s != s:                                    # NaN guard
            s = 0.0
        s = max(0.0, min(1.0, s))
        if s > 0.05:
            with self._lock:
                self._scores.append((f.t, s))
        if s >= self.threshold():
            self._streak += 1
        else:
            self._streak = 0
            self._above = False
        if (self._streak >= int(self._c("patience", 2)) and not self._above
                and f.t - self._last_hit_t >= float(self._c("refractory_s", REFRACTORY_S))):
            self._above = True
            self._register_hit(f.t, s)

    def _register_hit(self, t: float, score: float) -> None:
        self._last_hit_t = t
        with self._lock:
            self._hits.append(WakeHit(t, score))
        self.counters["hits"] += 1
        if self.ctx is not None:
            self.ctx.bus.publish("wake.hit", {"score": score, "t": t})

    # -- bare wake ----------------------------------------------------
    def note_speech(self, t: float) -> None:
        """Pipeline/VAD tells us speech is present at time t."""
        with self._lock:
            for h in self._hits:
                if t > h.t + SPEECH_AFTER_S:
                    h.followed = True

    def on_bare(self, fn: Callable[[Armed], None]) -> None:
        self._callbacks.append(fn)

    def poll(self, now: Optional[float] = None) -> list[Armed]:
        """Emit bare-wake conditions (hit, nothing said within 1.2 s) and expire
        old state. Safe to call from any thread, any rate."""
        now = self._now() if now is None else now
        wait = float(self._c("bare_wait_s", BARE_WAIT_S))
        arm_s = float(self._c("arm_s", ARM_S))
        fresh: list[Armed] = []
        with self._lock:
            for h in self._hits:
                if not h.followed and not h.consumed and not h.bare_emitted and now - h.t >= wait:
                    h.bare_emitted = True
                    uid = min(h.utt_ids) if h.utt_ids else None
                    a = Armed(h.t, h.score, now + arm_s, uid)
                    self._armed = a
                    self._bare.append(a)
                    fresh.append(a)
                    self.counters["bare"] += 1
            while self._hits and now - self._hits[0].t > HIT_KEEP_S:
                self._hits.popleft()
            if self._armed is not None and now >= self._armed.expires:
                self._armed = None
            if len(self._bare) > 8:
                del self._bare[:-8]
        for a in fresh:
            for cb in list(self._callbacks):
                try:
                    cb(a)
                except Exception:
                    self.counters["cb_errors"] += 1
        return fresh

    def pop_bare(self) -> list[Armed]:
        """Drain WAKE_ONLY events (each bare wake appears once)."""
        with self._lock:
            out, self._bare = self._bare, []
        return out

    def armed(self, now: Optional[float] = None) -> Optional[Armed]:
        now = self._now() if now is None else now
        with self._lock:
            a = self._armed
            if a is not None and now >= a.expires:
                self._armed = None
                return None
            return a

    def consume(self, now: Optional[float] = None) -> Optional[Armed]:
        """The follow-up module takes the armed condition (once)."""
        a = self.armed(now)
        with self._lock:
            if a is not None and self._armed is a:
                self._armed = None
        return a

    # -- FeatureProvider ----------------------------------------------
    def compute(self, ev: Evidence) -> FeatureSet:
        try:
            return self._compute(ev)
        except Exception:
            self.counters["errors"] += 1
            return FeatureSet({})

    def _compute(self, ev: Evidence) -> FeatureSet:
        utt = ev.utt
        values: dict[str, float] = {}
        reasons: list[Reason] = []
        if self.backend is not None:
            hit, peak = self._attach(utt)
            values["wake.hit"] = 1.0 if hit is not None else 0.0
            values["wake.score"] = round(hit.score if hit is not None else peak, 4)
            if hit is not None:
                reasons.append(Reason("wake_hit", "wakeword", values["wake.score"]))
        tr = ev.tr
        if tr is not None and tr.text is not None:
            r = text_wake(tr.text, self._hints())
            self.last_text = r
            ev.feats["text_after_wake"] = r.after      # type: ignore[assignment]  (str, per spec)
            try:
                utt.ctx["text_after_wake"] = r.after
            except Exception:
                pass
            text_on = (bool(self._c("text_fallback", True)) or self.backend is None
                       or self._degraded_until is not None)
            if text_on:
                values["wake.text"] = r.score
                if r.hint_echo:
                    reasons.append(Reason("hint_echo", "wakeword", 1.0, tr.text[:60]))
                elif r.score > 0:
                    reasons.append(Reason("wake_text", "wakeword", r.score,
                                          f"{r.kind}:{r.matched}"))
                if r.other_addressee > 0:
                    values["lex.other_addressee"] = r.other_addressee
                    reasons.append(Reason("other_addressee", "wakeword", r.other_addressee,
                                          "third-person mention"))
            else:
                values["wake.text"] = 0.0
        return FeatureSet(values, tuple(reasons))

    def _attach(self, utt) -> tuple[Optional[WakeHit], float]:
        """Best unconsumed hit in [t0-1, t1]; also max raw score in the window."""
        lo, hi = utt.t0 - ATTACH_BEFORE_S, utt.t1
        with self._lock:
            best: Optional[WakeHit] = None
            for h in self._hits:
                if lo <= h.t <= hi and (not h.consumed or utt.id in h.utt_ids):
                    if best is None or h.score > best.score:
                        best = h
            peak = max((s for t, s in self._scores if lo <= t <= hi), default=0.0)
            if best is not None:
                best.utt_ids.add(utt.id)
                if utt.t1 - best.t >= FOLLOW_MIN_S:
                    best.consumed = best.followed = True
        return best, peak
