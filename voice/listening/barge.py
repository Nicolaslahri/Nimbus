"""Barge-in fast path for Nimbus listening v2.

A tiny, always-cheap detector that lets "stop", "ruko", "wait a second" cut
TTS or a running task off. It cannot be blocked by anything else:

  * it consumes frames after AEC on the capture thread and does O(1) work per
    frame (energy / injected VAD, a ring of frame references);
  * the keyword decode runs on its OWN worker thread against the AsrPool
    "barge" slot (tiny model), never queued behind the main decode; a decode
    that overruns DECODE_TIMEOUT_S is abandoned and a new worker takes over;
  * all failures are counted, never raised; the frame is always passed on.

Two entry points share one matcher:
  BargeDetector.process(frame)   audio fast path
  barge_check(evidence)          text path for normal transcripts (decision)

Modules never import each other: ASR, speaker and VAD are injected
(`detector.asr`, `detector.spk_fn`, `detector.vad_fn`). textnorm.translit is
used when present, with a built-in fallback.
"""
from __future__ import annotations

import array
import collections
import math
import re
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Callable, Optional

from .core import (BYTES_PER_SECOND, FRAME_MS, F_GAP, Clock, Ctx, Decision,
                   Evidence, Frame, Health, Reason, StageBase, Utterance,
                   Verdict, make_decision, register)

__all__ = [
    "BARGE_WORDS", "BargeMatch", "match_barge", "normalize_text", "BargeDetector",
    "barge_check", "EnergyVad", "RATE_LIMIT_S", "MIN_SPEECH_MS", "WAKE_ARM_S",
    "DECODE_TIMEOUT_S", "STOP_SINGLES",
]

RATE_LIMIT_S = 0.7           # at most one barge per 700 ms
MIN_SPEECH_MS = 80           # VAD speech needed before the detector reacts
WAKE_ARM_S = 4.0             # detector stays live this long after a wake hit
DECODE_TIMEOUT_S = 1.0       # a barge decode older than this is abandoned
END_SILENCE_MS = 200         # silence that ends a speech burst
ATTEMPT_MS = (240, 540, 840, 1200)   # speech lengths at which we try a decode
PREROLL_MS = 200
RETRY_MS = 500               # after the fixed attempts, a long unbroken burst is re-decoded this often
RETRY_WINDOW_MS = 1200       # ... over its most recent stretch of this length
STALE_RESULT_S = 3.0         # a transcript this old never interrupts anything
TTS_MAX_S = 180.0            # a lost tts.end never leaves the detector "busy" forever
TASK_MAX_S = 1800.0          # same for a lost task.state(running=False)
MAX_HUNG = 3                 # abandoned decodes still stuck; past this no new worker is spawned

# --------------------------------------------------------------------------
# Vocabulary
# --------------------------------------------------------------------------
_RAW_WORDS = (
    "stop", "cancel", "wait", "hold on", "hold up", "hang on", "one sec", "one second",
    "ek minute", "ek second", "ek sec", "ruko", "ruk jao", "rukko", "ruk", "ruk ja",
    "bas", "bas karo", "enough", "that's enough", "never mind", "nevermind", "chup",
    "shut up", "quiet", "pause", "thehro", "theharo", "no no", "nahi nahi",
    "ठहरो", "रुको", "रुक जाओ", "बस", "बस करो", "चुप", "ठीक नहीं", "स्टॉप", "वेट",
    "nimbus stop", "nimbus wait",
)

WAKE_TOKENS = frozenset({"nimbus", "nimbas", "nimbos", "nimbush", "nimbuss", "निम्बस", "निंबस"})
_POLITE = frozenset({"please", "plz", "pls", "yaar", "bhai", "ji", "hey", "ok", "okay",
                     "bhaiya", "यार", "भाई", "जी", "प्लीज़", "प्लीज"})
# tokens allowed next to a barge phrase without turning it into another command
_EXTRA = frozenset({"it", "that", "this", "a", "an", "second", "sec", "minute", "moment",
                    "bit", "now", "right", "there", "talking", "speaking", "everything",
                    "all", "abhi", "na", "ek", "one", "to", "the", "yeh", "ye", "woh",
                    "वो", "ये", "अभी", "एक", "सेकंड", "मिनट"})
# "the" is only tolerated when followed by nothing else (see _leftover)
STOP_SINGLES = frozenset({"stop", "ruko", "rukko", "ruk", "रुको", "स्टॉप"})

_DEVA = re.compile(r"[ऀ-ॿ]")
_PUNCT = re.compile(r"[^\wऀ-ॿ' ]+", re.UNICODE)
_REPEAT = re.compile(r"(.)\1{2,}")

_translit_fn: Optional[Callable[[str], str]] = None
_translit_tried = False


def _get_translit():
    """textnorm.translit when that module exists, else None (lazy, cached)."""
    global _translit_fn, _translit_tried
    if not _translit_tried:
        _translit_tried = True
        try:
            import importlib
            textnorm = importlib.import_module(".textnorm", __package__)
            fn = getattr(textnorm, "translit", None)
            _translit_fn = fn if callable(fn) else None
        except Exception:
            _translit_fn = None
    return _translit_fn


def normalize_text(text: str) -> str:
    """Lowercase, NFKC, strip punctuation, collapse stretched letters, single spaces."""
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = t.replace("’", "'")
    t = _PUNCT.sub(" ", t)
    t = _REPEAT.sub(r"\1", t)
    return " ".join(t.split())


def _norm_variants(text: str) -> list[str]:
    base = normalize_text(text)
    out = [base]
    if _DEVA.search(base):
        fn = _get_translit()
        if fn is not None:
            try:
                alt = normalize_text(fn(base))
                if alt and alt != base:
                    out.append(alt)
            except Exception:
                pass
    return out


def _build_words() -> tuple[str, ...]:
    seen, out = set(), []
    for w in _RAW_WORDS:
        n = normalize_text(w)
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return tuple(out)


BARGE_WORDS: tuple[str, ...] = _build_words()
_PHRASES: list[tuple[tuple[str, ...], str]] = sorted(
    ((tuple(w.split()), w) for w in BARGE_WORDS), key=lambda p: (-len(p[0]), p[1]))
_PHRASE_SET = frozenset(w for w in BARGE_WORDS)


@dataclass(frozen=True)
class BargeMatch:
    word: str
    exact: bool            # nothing but the barge word (plus wake/polite words)
    with_wake: bool        # "nimbus" appeared in the text
    n_words: int = 1       # content words, wake/polite excluded
    text: str = ""         # normalized text that matched

    @property
    def single_stop(self) -> bool:
        return self.exact and self.word in STOP_SINGLES


def _match_tokens(tokens: list[str]) -> Optional[BargeMatch]:
    if not tokens:
        return None
    with_wake = any(t in WAKE_TOKENS for t in tokens)
    core = [t for t in tokens if t not in WAKE_TOKENS and t not in _POLITE]
    # "no no no", "ruko ruko ruko": a run of one word counts as two at most
    dd: list[str] = []
    for t in core:
        if len(dd) >= 2 and dd[-1] == t and dd[-2] == t:
            continue
        dd.append(t)
    core = dd
    if not core or len(core) > 4:
        return None
    # cover the tokens with barge phrases, longest first, left to right
    covered = [False] * len(core)
    best: Optional[str] = None
    for phrase, name in _PHRASES:
        n = len(phrase)
        for i in range(0, len(core) - n + 1):
            if tuple(core[i:i + n]) == phrase and not any(covered[i:i + n]):
                for j in range(i, i + n):
                    covered[j] = True
                if best is None or len(name.split()) > len(best.split()):
                    best = name
    if best is None:
        return None
    rest = [t for t, c in zip(core, covered) if not c]
    # leftovers must be harmless trailers; "the" alone is not enough to stay harmless
    if any(t not in _EXTRA for t in rest) or (rest and all(t == "the" for t in rest)):
        return None
    return BargeMatch(best, exact=not rest, with_wake=with_wake, n_words=len(core),
                      text=" ".join(tokens))


def match_barge(text: str) -> Optional[BargeMatch]:
    """Return a BargeMatch when `text` is a short interruption, else None.

    Short means at most 4 content words (wake and polite words excluded), at
    least one barge word, and nothing left over that looks like another command:
    'stop it' yes, 'stop by the shop' no, 'pause the video' no.
    """
    try:
        for norm in _norm_variants(text):
            m = _match_tokens(norm.split())
            if m is not None:
                return m
    except Exception:
        return None
    return None


# --------------------------------------------------------------------------
# Gating (shared by the audio path and the text path)
# --------------------------------------------------------------------------
def _accept(m: BargeMatch, *, tts_active: bool, task_running: bool, wake_armed: bool,
            spk_sim: Optional[float], soft_thr: float) -> tuple[bool, str]:
    """Decide whether a matched barge word may interrupt. Never when fully idle."""
    busy = tts_active or task_running
    if not busy and not wake_armed:
        return False, "idle"
    if m.with_wake or wake_armed:
        return True, "wake"
    if spk_sim is not None and spk_sim >= soft_thr:
        return True, "speaker"
    if busy and m.single_stop:
        return True, "single_word"
    return False, "unaddressed"


def _decision(m: BargeMatch, text: str, why: str, *, utt_id: int, now: float,
              latency_ms: int, lang: str = "", phase: str = "", mode: str = "",
              extra: Optional[dict] = None) -> Decision:
    feats = {"barge.word": 1.0}
    if extra:
        feats.update(extra)
    return make_decision(
        utt_id, Verdict.INTERRUPT, p=1.0 if m.exact or m.with_wake else 0.9, text=text,
        lang=lang, route="barge",
        reasons=(Reason("barge_word", "barge", 1.0, f"{m.word}|{why}"),),
        feats=feats, phase=phase, mode=mode, latency_ms=latency_ms, t=now)


def barge_check(ev: Evidence, *, soft_thr: float = 0.40, now: float = 0.0,
                phase: str = "", wake_armed: Optional[bool] = None) -> Optional[Decision]:
    """Text path for the decision stage: INTERRUPT Decision or None.

    Uses ev.conv.tts_active / task_running, ev.feats ('wake.hit', 'spk.sim',
    'tts.active') and ev.tr.text. Never fires when idle.
    """
    try:
        tr = ev.tr
        if tr is None or not tr.text:
            return None
        m = match_barge(tr.text)
        if m is None:
            return None
        feats = ev.feats or {}
        armed = bool(feats.get("wake.hit", 0.0) >= 0.5) if wake_armed is None else wake_armed
        tts = bool(ev.conv.tts_active or feats.get("tts.active", 0.0) >= 0.5)
        ok, why = _accept(m, tts_active=tts, task_running=bool(ev.conv.task_running),
                          wake_armed=armed, spk_sim=feats.get("spk.sim"), soft_thr=soft_thr)
        if not ok:
            return None
        return _decision(m, tr.text, why, utt_id=ev.utt.id, now=now, latency_ms=0,
                         lang=tr.lang, phase=phase, mode=getattr(ev.mode, "value", str(ev.mode)))
    except Exception:
        return None


# --------------------------------------------------------------------------
# Energy VAD fallback
# --------------------------------------------------------------------------
def _rms_db(pcm: bytes) -> float:
    n = len(pcm) // 2
    if n <= 0:
        return -90.0
    a = array.array("h")
    a.frombytes(pcm[:n * 2])
    if sys.byteorder == "big":
        a.byteswap()
    s = 0
    for v in a:
        s += v * v
    r = math.sqrt(s / n) / 32768.0
    return 20.0 * math.log10(r) if r > 1e-6 else -120.0


class EnergyVad:
    """Adaptive-floor energy VAD, 0..1 probability. Used when no vad_fn is injected."""

    def __init__(self):
        self.floor = -55.0

    def reset(self) -> None:
        self.floor = -55.0

    def prob(self, pcm: bytes) -> float:
        db = _rms_db(pcm)
        if db < self.floor + 6.0:
            self.floor += 0.05 * (db - self.floor)
        else:
            self.floor += 0.0005 * (db - self.floor)
        self.floor = min(-30.0, max(-75.0, self.floor))
        return min(1.0, max(0.0, (db - self.floor - 6.0) / 14.0))


# --------------------------------------------------------------------------
# Detector
# --------------------------------------------------------------------------
_RUNNING_STATES = frozenset({"running", "busy", "active", "started", "start", "working"})


@register("barge")
class BargeDetector(StageBase):
    name = "barge"
    _uid_base = 1_000_000_000

    def __init__(self, ctx: Optional[Ctx] = None, *, asr=None,
                 vad_fn: Optional[Callable[[bytes], float]] = None,
                 spk_fn: Optional[Callable[[bytes], Optional[float]]] = None):
        super().__init__(ctx)
        self.asr = asr                    # object with decode_barge/barge/transcribe
        self.vad_fn = vad_fn
        self.spk_fn = spk_fn
        self._evad = EnergyVad()
        self.on_decision: list[Callable[[Decision], None]] = []
        self._lock = threading.Lock()
        self._tts_active = False
        self._tts_t = -1e9
        self._task_running = False
        self._task_t = -1e9
        self._hung: list[threading.Thread] = []   # abandoned workers that may still be stuck
        self._wake_t = -1e9
        self._last_fire = -1e9
        self._uid = 0
        self._unsubs: list[Callable[[], None]] = []
        self._ring: collections.deque = collections.deque(maxlen=128)
        self._speech = 0                  # consecutive speech frames
        self._silence = 0
        self._next_attempt = 0            # index into ATTEMPT_MS
        self._burst_submitted = 0         # speech_frames at last submit
        self._last_attempt_ms = 0
        self._cur_vad_floor_reset = False
        # worker state
        self._job: Optional[tuple] = None
        self._job_ev = threading.Event()
        self._gen = 0
        self._thread: Optional[threading.Thread] = None
        self._busy_since: Optional[float] = None
        self._closed = False
        if ctx is not None:
            self._configure(ctx)

    # -- wiring ---------------------------------------------------------
    def _configure(self, ctx: Ctx) -> None:
        cfg = ctx.cfg.barge
        self.vad_on = float(cfg.vad_on)
        self.grace_s = cfg.grace_ms / 1000.0
        self.window_frames = max(5, int(cfg.window_ms / FRAME_MS))
        self.soft_thr = float(ctx.cfg.speaker.soft_thr)
        self.sync = bool(getattr(ctx.cfg.test, "sync", False))
        keep = self.window_frames + PREROLL_MS // FRAME_MS + 4
        self._ring = collections.deque(self._ring, maxlen=keep)

    def start(self, ctx: Ctx) -> None:
        super().start(ctx)
        self._configure(ctx)
        self._closed = False
        self._unsubs = [
            ctx.bus.subscribe("tts.start", self._on_tts_start),
            ctx.bus.subscribe("tts.end", self._on_tts_end),
            ctx.bus.subscribe("task.state", self._on_task),
            ctx.bus.subscribe("wake.hit", self._on_wake),
        ]

    def stop(self) -> None:
        super().stop()
        self._closed = True
        for u in self._unsubs:
            try:
                u()
            except Exception:
                pass
        self._unsubs = []
        with self._lock:
            self._gen += 1
            self._job = None
        self._job_ev.set()

    def reset(self) -> None:
        """Drop all transient state. Idempotent and instant."""
        self._reset_burst()
        self._ring.clear()
        with self._lock:
            self._job = None
        self._evad.reset()
        self._tts_active = False
        self._task_running = False
        self._wake_t = -1e9

    # -- bus handlers (cheap flag flips only) -----------------------------
    def _now(self) -> float:
        return self.ctx.clock.now() if self.ctx is not None else time.monotonic()

    def _on_tts_start(self, p: dict) -> None:
        self.note_tts(True)

    def _on_tts_end(self, p: dict) -> None:
        self.note_tts(False)

    def _on_task(self, p: dict) -> None:
        run = p.get("running")
        if run is None:
            run = str(p.get("state", "")).lower() in _RUNNING_STATES
        self.note_task(bool(run))

    def _on_wake(self, p: dict) -> None:
        self.note_wake()

    # direct (non-bus) hooks, used by tests and by a pipeline that wants zero latency
    def note_tts(self, active: bool) -> None:
        if active and not self._tts_active:
            self._tts_t = self._now()
        self._tts_active = bool(active)

    def note_task(self, running: bool) -> None:
        if running and not self._task_running:
            self._task_t = self._now()
        self._task_running = bool(running)

    def _expire_flags(self, now: float) -> None:
        """A producer that dies mid-reply must not leave us busy for ever."""
        if self._tts_active and now - self._tts_t > TTS_MAX_S:
            self._tts_active = False
            self.counters["tts_expired"] += 1
        if self._task_running and now - self._task_t > TASK_MAX_S:
            self._task_running = False
            self.counters["task_expired"] += 1

    def note_wake(self) -> None:
        self._wake_t = self._now()

    # -- state helpers ----------------------------------------------------
    def _wake_armed(self, now: float) -> bool:
        return now - self._wake_t < WAKE_ARM_S

    def active(self, now: Optional[float] = None) -> bool:
        now = self._now() if now is None else now
        return self._tts_active or self._task_running or self._wake_armed(now)

    def recently_fired(self, within_s: float = 2.0) -> bool:
        return self._now() - self._last_fire < within_s

    def fired_since(self, t: float) -> bool:
        """A fast-path barge already fired at or after time t (an utterance that started then)."""
        return self._last_fire >= t - 0.25

    def _reset_burst(self) -> None:
        self._speech = 0
        self._silence = 0
        self._next_attempt = 0
        self._burst_submitted = 0
        self._last_attempt_ms = 0

    # -- audio fast path ---------------------------------------------------
    def process(self, f: Frame) -> Optional[Frame]:
        try:
            self._process(f)
        except Exception:
            self.counters["errors"] += 1
        return f

    def _vad(self, pcm: bytes) -> float:
        fn = self.vad_fn
        if fn is not None:
            try:
                return float(fn(pcm))
            except Exception:
                self.counters["vad_errors"] += 1
        return self._evad.prob(pcm)

    def _process(self, f: Frame) -> None:
        if self.ctx is None:
            return
        self._ring.append(f)
        self.beat()
        self.counters["frames"] += 1
        now = self.ctx.clock.now()
        self._expire_flags(now)
        if not self.active(now):
            if self._speech:
                self._reset_burst()
            return
        p = 0.0 if (f.flags & F_GAP) else self._vad(f.pcm)
        # TTS onset and its AEC residue are not the user
        in_grace = (self._tts_active and not self._task_running and not self._wake_armed(now)
                    and now - self._tts_t < self.grace_s)
        if in_grace:
            p = 0.0
        if p >= self.vad_on:
            self._speech += 1
            self._silence = 0
            self._burst_try(now, final=False)
        elif self._speech:
            self._silence += 1
            if self._silence * FRAME_MS >= END_SILENCE_MS:
                self._burst_try(now, final=True)
                self._reset_burst()

    def _burst_try(self, now: float, *, final: bool) -> None:
        speech_ms = self._speech * FRAME_MS
        if speech_ms < MIN_SPEECH_MS:
            return
        if now - self._last_fire < RATE_LIMIT_S:
            self.counters["rate_limited"] += 1
            return
        due = False
        if final:
            due = self._speech > self._burst_submitted
        elif self._next_attempt < len(ATTEMPT_MS) and speech_ms >= ATTEMPT_MS[self._next_attempt]:
            self._next_attempt += 1
            self._last_attempt_ms = speech_ms
            due = True
        elif self._next_attempt >= len(ATTEMPT_MS) and speech_ms - self._last_attempt_ms >= RETRY_MS:
            # one unbroken stretch of "speech" (TTS residue the echo canceller let through, a long
            # monologue): keep listening to its most recent second, or a word said over it is lost
            self._last_attempt_ms = speech_ms
            due = True
        if not due:
            return
        self._burst_submitted = self._speech
        n = min(self.window_frames, self._speech + self._silence + PREROLL_MS // FRAME_MS)
        if self._next_attempt >= len(ATTEMPT_MS):
            n = min(n, RETRY_WINDOW_MS // FRAME_MS)
        frames = list(self._ring)[-n:]
        pcm = b"".join(fr.pcm for fr in frames)
        self.counters["submits"] += 1
        self._submit(pcm, frames[0].t if frames else now, now)

    # -- decode worker -----------------------------------------------------
    def _submit(self, pcm: bytes, t0: float, now: float) -> None:
        job = (pcm, t0, now)
        if self.sync:
            self._run_job(job)
            return
        with self._lock:
            self._job = job                    # latest wins; a stale window is useless
            busy = self._busy_since
            alive = self._thread is not None and self._thread.is_alive()
            if busy is not None and time.monotonic() - busy > DECODE_TIMEOUT_S:
                self._gen += 1                 # abandon the hung decode, its result is dropped
                self.counters["abandoned"] += 1
                self._busy_since = None
                if self._thread is not None:
                    self._hung.append(self._thread)
                alive = False
            self._hung = [t for t in self._hung if t.is_alive()]
            if not alive and not self._closed:
                if len(self._hung) >= MAX_HUNG:
                    # the ASR is wedged: stop feeding it threads; barge degrades to the text path
                    self.counters["skip_hung"] += 1
                    self._job = None
                else:
                    self._spawn_locked()
        self._job_ev.set()

    def _spawn_locked(self) -> None:
        self._thread = threading.Thread(target=self._loop, args=(self._gen,),
                                        name=f"nimbus-barge-{self._gen}", daemon=True)
        self._thread.start()

    def _loop(self, gen: int) -> None:
        while gen == self._gen and not self._closed:
            self._job_ev.wait(0.25)
            if gen != self._gen:
                return
            with self._lock:
                job, self._job = self._job, None
                self._job_ev.clear()
                if job is not None:
                    self._busy_since = time.monotonic()
            if job is None:
                continue
            try:
                self._run_job(job, gen)
            except Exception:
                self.counters["errors"] += 1
            finally:
                with self._lock:
                    if gen == self._gen:
                        self._busy_since = None

    def _decode(self, pcm: bytes, t0: float) -> str:
        asr = self.asr
        if asr is None:
            self.counters["no_asr"] += 1
            return ""
        for meth in ("decode_barge", "barge"):
            fn = getattr(asr, meth, None)
            if callable(fn):
                tr = fn(pcm, timeout_s=DECODE_TIMEOUT_S)
                break
        else:
            utt = Utterance(self._next_uid(), t0, t0 + len(pcm) / BYTES_PER_SECOND, pcm, 0,
                            "barge", {}, {})
            tr = asr.transcribe(utt)
        if tr is None:
            return ""
        if getattr(tr, "ok", True) is False:
            self.counters["decode_errors"] += 1
            return ""
        return str(getattr(tr, "text", tr) or "")

    def _next_uid(self) -> int:
        self._uid += 1
        return self._uid_base + self._uid

    def _run_job(self, job: tuple, gen: Optional[int] = None) -> None:
        pcm, t0, t_sub = job
        text = self._decode(pcm, t0)
        if gen is not None and gen != self._gen:
            return                              # abandoned while decoding
        self._handle_text(text, pcm, t_sub)

    # -- result ------------------------------------------------------------
    def _handle_text(self, text: str, pcm: bytes, t_sub: float) -> None:
        ctx = self.ctx
        if ctx is None or not text:
            return
        m = match_barge(text)
        if m is None:
            self.counters["no_match"] += 1
            return
        now = ctx.clock.now()
        self._expire_flags(now)
        if now - t_sub > STALE_RESULT_S:
            self.counters["stale"] += 1
            return
        if now - self._last_fire < RATE_LIMIT_S:
            self.counters["rate_limited"] += 1
            return
        sim = None
        if self.spk_fn is not None:
            try:
                sim = self.spk_fn(pcm)
            except Exception:
                self.counters["spk_errors"] += 1
        ok, why = _accept(m, tts_active=self._tts_active, task_running=self._task_running,
                          wake_armed=self._wake_armed(now), spk_sim=sim, soft_thr=self.soft_thr)
        if not ok:
            self.counters["rejected_" + why] += 1
            return
        self._fire(m, text, why, now, t_sub, len(pcm) / BYTES_PER_SECOND, sim)

    def _fire(self, m: BargeMatch, text: str, why: str, now: float, t_sub: float,
              secs: float, sim: Optional[float]) -> Decision:
        ctx = self.ctx
        assert ctx is not None
        self._last_fire = now
        self.counters["fired"] += 1
        extra = {"tts.active": 1.0 if self._tts_active else 0.0}
        if sim is not None:
            extra["spk.sim"] = sim
        d = _decision(m, text, why, utt_id=self._next_uid(), now=now,
                      latency_ms=int(max(0.0, now - t_sub) * 1000), extra=extra)
        for call in (
            lambda: ctx.bus.publish("tts.interrupt", {"source": "barge", "word": m.word, "text": text}),
            lambda: ctx.bus.publish("protocol.event", {"type": "heard", "text": text,
                                                       "secs": round(secs, 2), "barge": True}),
            lambda: ctx.bus.publish("barge.decision", {"decision": d}),
            lambda: ctx.log.emit(d),
        ):
            try:
                call()
            except Exception:
                self.counters["emit_errors"] += 1
        for cb in list(self.on_decision):
            try:
                cb(d)
            except Exception:
                self.counters["emit_errors"] += 1
        self._reset_burst()
        self._ring.clear()                      # the word just fired must not be decoded (and fire) again
        return d

    # -- health --------------------------------------------------------------
    def health(self) -> Health:
        h = super().health()
        if self._started and self.asr is None:
            return Health(True, "degraded:no_asr", h.last_beat, h.counters)
        if self._started and len([t for t in self._hung if t.is_alive()]) >= MAX_HUNG:
            return Health(True, "degraded:asr_hung", h.last_beat, h.counters)
        return h
