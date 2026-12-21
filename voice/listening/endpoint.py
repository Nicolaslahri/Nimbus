"""Endpoint: turns VAD-labelled frames into Utterances and decides end-of-turn.

Design rules
  * feed() never blocks and never raises. The turn-completion estimate (and the
    optional partial transcript) runs on a side thread, once per silence
    episode; if it is late or hangs, the default silence window is used.
  * Time is taken from Frame.t (so a FakeClock-free replay is deterministic).
    The wall clock is only used by tick() to spot a dead frame source.
  * Every state can be flushed: flush(reason) always hands back the pending
    audio as an Utterance (watchdog, PTT, shutdown, PhaseMachine 'cap').
  * Heavy deps (numpy, onnxruntime) are optional lazy imports. Without them the
    heuristic turn detector still works.

Timeline of one turn
  idle -> candidate (first speech frame) -> active (>= min_speech_ms of speech;
  fires speech_start) -> silence. At silence >= eval_after_ms one evaluation
  starts (turn model + optional partial text). The silence needed to close the
  turn is then:
      barge word, or short complete command with p > 0.85  -> min(400, silence_ms)
      p < 0.5                                              -> stretched toward silence_max_ms
      otherwise                                            -> silence_ms
  15 s of turn -> forced finalize with truncated=True (never dropped).
"""
from __future__ import annotations

import re

import collections
import math
import os
import threading
import time
from array import array
from typing import Callable, Optional, Protocol, runtime_checkable

from .core import (BYTES_PER_SECOND, FRAME_BYTES, FRAME_MS, SR, Config, Ctx, Event, F_GAP,
                   Frame, Health, Phase, Reason, StageBase, Utterance, Verdict, make_decision,
                   register)

__all__ = [
    "Endpoint", "TurnDetector", "SmartTurnOnnx", "HeuristicTurn", "CompositeTurn", "FakeTurn",
    "DEFAULT_BARGE_WORDS", "normalize_words",
]

_FRAME_S = FRAME_MS / 1000.0

# --------------------------------------------------------------------------
# Words
# --------------------------------------------------------------------------
DEFAULT_BARGE_WORDS = (
    "stop", "wait", "hold on", "hold up", "cancel", "pause", "quiet", "silence", "enough",
    "shut up", "never mind", "nevermind", "be quiet", "stop it", "no stop",
    "ruko", "ruk", "ruk jao", "ruko zara", "bas", "bas karo", "chup", "chup ho ja",
    "chup karo", "band karo", "rehne do", "ek minute",
    "रुको", "रुक", "रुक जाओ", "बस", "बस करो", "चुप", "चुप करो", "बंद करो", "रहने दो",
)

_WAKE = ("hey nimbus", "ok nimbus", "okay nimbus", "nimbus", "नींबस", "निंबस")

_FILLERS = frozenset({
    "um", "umm", "uh", "uhh", "er", "erm", "hmm", "hm", "mmm", "ah", "like", "so", "well",
    "matlab", "मतलब", "अम", "उम", "हम्म", "अरे", "यानी", "mtlb",
})
_CONJ = frozenset({
    "and", "but", "or", "because", "then", "that", "which", "if", "when", "while", "plus",
    "aur", "lekin", "par", "magar", "toh", "to", "ya", "ki", "kyunki", "phir", "fir", "jab",
    "agar", "aurr", "और", "लेकिन", "पर", "मगर", "तो", "या", "कि", "क्योंकि", "फिर", "जब", "अगर",
})
_DANGLING = frozenset({
    "the", "a", "an", "of", "for", "with", "my", "your", "his", "her", "our", "their", "from",
    "into", "about", "between", "than", "as", "is", "are", "was", "be", "can", "could", "would",
    "should", "will", "also",
    "mera", "meri", "mere", "ka", "ki", "ke", "ko", "se", "mein", "ek", "yeh", "woh", "kuch",
    "का", "की", "के", "को", "से", "में", "मेरा", "मेरी", "मेरे", "एक", "ये", "वो", "कुछ",
})
# these can legitimately end a sentence ("not so", "very well", "I like"), so they
# are fillers only when we are unsure; keep them out of the hard rules
_ONE_WORD_OK = frozenset({"so", "well", "like"})

_EDGE = " \t\n\r.,!?;:\"'()[]{}-_*…।॥“”‘’"
_TRAIL_OPEN = (",", "…", "...", "-", "—", ":", ";")
_TRAIL_DONE = (".", "?", "!", "।", "॥")


def normalize_words(text: str) -> list[str]:
    out = []
    for w in (text or "").lower().split():
        w = w.strip(_EDGE)
        if w:
            out.append(w)
    return out


def _strip_wake(words: list[str]) -> list[str]:
    s = " ".join(words)
    for w in sorted(_WAKE, key=len, reverse=True):
        if s.startswith(w + " ") or s == w:
            return s[len(w):].split()
    return words


def _heur_p(text: str) -> Optional[float]:
    """Text-only completeness guess: None when there is no text."""
    t = (text or "").strip()
    if not t:
        return None
    words = normalize_words(t)
    if not words:
        return None
    if not _strip_wake(words):
        return 0.35                       # wake phrase only: user is probably still deciding
    last = words[-1]
    two = " ".join(words[-2:])
    if t.endswith(_TRAIL_OPEN):
        return 0.25
    if last in _FILLERS and not (last in _ONE_WORD_OK and len(words) > 1):
        return 0.1
    if two in ("and then", "so that", "aur phir", "but then", "or maybe", "और फिर"):
        return 0.1
    if last in _CONJ:
        return 0.2
    if last in _DANGLING:
        return 0.3
    if t.endswith(_TRAIL_DONE):
        return 0.95
    return 0.8


# --------------------------------------------------------------------------
# Turn detectors
# --------------------------------------------------------------------------
@runtime_checkable
class TurnDetector(Protocol):
    name: str

    def complete_p(self, pcm: bytes, text: str = "", lang: str = "") -> Optional[float]:
        """P(the speaker has finished the turn), or None when unknown. May be slow
        (the endpoint calls it off the frame thread)."""

    def status(self) -> str: ...


class HeuristicTurn:
    """Trailing filler / conjunction / dangling-word rules, en + hi + Hinglish +
    Devanagari. Needs text; returns None without it."""
    name = "heuristic"

    def complete_p(self, pcm: bytes = b"", text: str = "", lang: str = "") -> Optional[float]:
        return _heur_p(text)

    def status(self) -> str:
        return "ready"


class FakeTurn:
    """Scripted detector. `values`: float, list (consumed, last repeats), or
    callable(pcm, text, lang). `block` (threading.Event) makes it hang until set;
    `exc` raises."""
    name = "fake"

    def __init__(self, values=0.9, *, block: Optional[threading.Event] = None,
                 exc: Optional[BaseException] = None):
        self.values = values
        self.block = block
        self.exc = exc
        self.calls: list[tuple[int, str, str]] = []
        self._i = 0

    def complete_p(self, pcm: bytes = b"", text: str = "", lang: str = "") -> Optional[float]:
        self.calls.append((len(pcm), text, lang))
        if self.block is not None:
            self.block.wait(30.0)
        if self.exc is not None:
            raise self.exc
        v = self.values
        if callable(v):
            return v(pcm, text, lang)
        if isinstance(v, (list, tuple)):
            if not v:
                return None
            x = v[min(self._i, len(v) - 1)]
            self._i += 1
            return x
        return v

    def status(self) -> str:
        return "ready"


_N_MELS, _N_FFT, _HOP = 80, 400, 160
_MODEL_SECS = 8
_MODEL_NAMES = ("smart-turn-v3.2-cpu.onnx", "smart-turn-v3.2.onnx", "smart-turn-v3.2-gpu.onnx")


class SmartTurnOnnx:
    """pipecat Smart Turn v3.2 (int8 ONNX). Whole turn, last <= 8 s, Whisper-style
    log-mel. Everything is lazy: with no numpy / onnxruntime / model file, status()
    says why and complete_p returns None. Never raises.

    Model lookup: model_path arg, $NIMBUS_SMART_TURN, then <dirs.data>/models and
    <dirs.cache>/models."""
    name = "smart_turn"

    def __init__(self, model_path: Optional[str] = None, dirs=None, threads: int = 1):
        self.model_path = model_path
        self.dirs = dirs
        self.threads = threads
        self._sess = None
        self._input = ""
        self._status = "unloaded"
        self._lock = threading.Lock()
        self._filters = None

    def find_model(self) -> Optional[str]:
        cands = []
        if self.model_path:
            cands.append(self.model_path)
        env = os.environ.get("NIMBUS_SMART_TURN")
        if env:
            cands.append(env)
        if self.dirs is not None:
            for base in (getattr(self.dirs, "data", None), getattr(self.dirs, "cache", None)):
                if base is not None:
                    cands += [os.path.join(str(base), "models", n) for n in _MODEL_NAMES]
        for c in cands:
            if c and os.path.isfile(c):
                return c
        return None

    def status(self) -> str:
        return self._status

    def available(self) -> bool:
        return self._load()

    def _load(self) -> bool:
        if self._sess is not None:
            return True
        if self._status.startswith("missing") or self._status.startswith("error"):
            return False
        with self._lock:
            if self._sess is not None:
                return True
            try:
                import numpy  # noqa: F401
            except Exception:
                self._status = "missing numpy"
                return False
            try:
                import onnxruntime as ort
            except Exception:
                self._status = "missing onnxruntime"
                return False
            path = self.find_model()
            if not path:
                self._status = "missing model file"
                return False
            try:
                so = ort.SessionOptions()
                so.intra_op_num_threads = self.threads
                so.inter_op_num_threads = 1
                sess = ort.InferenceSession(path, so, providers=["CPUExecutionProvider"])
                self._input = sess.get_inputs()[0].name
                self._sess = sess
                self._status = "ready"
                return True
            except Exception as e:
                self._status = f"error: {type(e).__name__}"
                return False

    # -- features (Whisper log-mel, 80 x 800 for 8 s) ---------------------
    def _mel_filters(self):
        if self._filters is None:
            self._filters = _slaney_mel_filters()
        return self._filters

    def log_mel(self, pcm: bytes):
        import numpy as np
        a = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
        n = _MODEL_SECS * SR
        a = a[-n:]
        if a.size > 1:                                   # zero-mean / unit-variance (do_normalize)
            a = (a - a.mean()) / np.sqrt(a.var() + 1e-7)
        if a.size < n:
            a = np.concatenate([np.zeros(n - a.size, np.float32), a])
        pad = _N_FFT // 2
        x = np.pad(a, (pad, pad), mode="reflect")
        win = np.hanning(_N_FFT + 1)[:-1].astype(np.float32)
        nfr = 1 + (x.size - _N_FFT) // _HOP
        idx = np.arange(_N_FFT)[None, :] + _HOP * np.arange(nfr)[:, None]
        spec = np.abs(np.fft.rfft(x[idx] * win, axis=1)) ** 2          # (frames, 201)
        mel = self._mel_filters() @ spec[:-1].T                           # (80, 800)
        log = np.log10(np.maximum(mel, 1e-10))
        log = np.maximum(log, log.max() - 8.0)
        return ((log + 4.0) / 4.0).astype(np.float32)

    def complete_p(self, pcm: bytes, text: str = "", lang: str = "") -> Optional[float]:
        if len(pcm) < FRAME_BYTES * 5 or not self._load():
            return None
        try:
            feats = self.log_mel(pcm)[None]
            out = self._sess.run(None, {self._input: feats})
            v = float(out[0].reshape(-1)[0])
            if not 0.0 <= v <= 1.0:
                v = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, v))))
            return v
        except Exception:
            self._status = "error: inference"
            self._sess = None
            return None


def _slaney_mel_filters():
    import numpy as np
    n_freqs = _N_FFT // 2 + 1
    fftfreqs = np.linspace(0, SR / 2, n_freqs)

    def hz2mel(f):
        f = np.asarray(f, dtype=np.float64)
        lin = f / (200.0 / 3)
        logt = 1000.0 / (200.0 / 3)
        step = math.log(6.4) / 27.0
        return np.where(f >= 1000.0, logt + np.log(np.maximum(f, 1e-9) / 1000.0) / step, lin)

    def mel2hz(m):
        m = np.asarray(m, dtype=np.float64)
        lin = (200.0 / 3) * m
        logt = 1000.0 / (200.0 / 3)
        step = math.log(6.4) / 27.0
        return np.where(m >= logt, 1000.0 * np.exp(step * (m - logt)), lin)

    pts = mel2hz(np.linspace(float(hz2mel(0.0)), float(hz2mel(SR / 2)), _N_MELS + 2))
    fdiff = np.diff(pts)
    ramps = pts[:, None] - fftfreqs[None, :]
    w = np.zeros((_N_MELS, n_freqs))
    for i in range(_N_MELS):
        lower = -ramps[i] / fdiff[i]
        upper = ramps[i + 2] / fdiff[i + 1]
        w[i] = np.maximum(0, np.minimum(lower, upper))
    w *= (2.0 / (pts[2:_N_MELS + 2] - pts[:_N_MELS]))[:, None]
    return w.astype(np.float32)


class CompositeTurn:
    """Audio model first, text heuristic as a veto: a trailing 'and'/'um' keeps the
    turn open even if the audio model is confident; with no audio model the text
    heuristic stands alone."""
    name = "composite"

    def __init__(self, audio: Optional[TurnDetector] = None,
                 text: Optional[TurnDetector] = None):
        self.audio = audio
        self.text = text if text is not None else HeuristicTurn()

    def complete_p(self, pcm: bytes, text: str = "", lang: str = "") -> Optional[float]:
        a = self.audio.complete_p(pcm, text, lang) if self.audio is not None else None
        h = self.text.complete_p(pcm, text, lang) if self.text is not None else None
        if a is None:
            return h
        if h is not None and h < 0.3:
            return min(a, h + 0.15)
        return a

    def status(self) -> str:
        a = self.audio.status() if self.audio is not None else "off"
        return f"audio={a} text={self.text.status() if self.text is not None else 'off'}"


# --------------------------------------------------------------------------
# Endpoint
# --------------------------------------------------------------------------
_IDLE, _CAND, _ACTIVE = 0, 1, 2
_STATE_NAME = {_IDLE: "idle", _CAND: "candidate", _ACTIVE: "active"}
_TRUNC_REASONS = frozenset({"cap", "watchdog", "stall", "fault", "gap", "device", "forced_idle"})


class _Eval:
    __slots__ = ("episode", "started", "done", "p", "text", "t_real")

    def __init__(self, episode: int = 0):
        self.episode = episode
        self.started = False
        self.done = False
        self.p: Optional[float] = None
        self.text = ""
        self.t_real = 0.0


_COMPLETE_CMD = re.compile(
    r"(?:volume (?:up|down|max|\d+(?: percent)?)|(?:un)?mute|pause|play|resume|stop|next(?: song| track| video)?|"
    r"previous(?: song| track)?|skip(?: this| song| track)?|louder|quieter|what time is it|what s the time|what day is it|"
    r"cancel|never mind|go back|close (?:this )?tab|full ?screen|exit full ?screen|"
    # scrolling and its follow-ons (owner 2026-12-21: "more, up, back to top, stop ... should be instant")
    r"(?:a (?:bit|little) |some )?more|up|down|again|faster|slower|(?:much |way )?(?:faster|slower)|"
    r"(?:keep )?(?:going|scrolling)(?: up| down)?|scroll(?: up| down)?(?: a (?:bit|little|lot))?|stop scrolling|"
    r"(?:go |scroll |jump )?(?:back )?(?:up )?to (?:the )?(?:top|bottom|start|end)|top|bottom)")


@register("endpoint")
class Endpoint(StageBase):
    """Segmenter. feed(frame, vad) -> [Utterance]; flush(reason) -> [Utterance].

    `vad` is the VAD verdict for this frame: bool, probability (0..1, hysteresis
    from cfg.vad.on/off), 'speech'/'silence' string, a dict, or an object with
    .speech/.is_speech/.active (+ optional .p/.prob). None falls back to a small
    energy gate, so the endpoint still works if the VAD stage is down."""

    name = "endpoint"

    def __init__(self, ctx: Optional[Ctx] = None, *, turn: Optional[TurnDetector] = None,
                 partial_fn: Optional[Callable[[bytes], str]] = None, phase=None,
                 id_fn: Optional[Callable[[], int]] = None, sync: Optional[bool] = None,
                 barge_enabled: bool = True, barge_burst_ms: int = 80,
                 eval_after_ms: int = 250, eval_wait_ms: int = 150, short_ms: int = 400,
                 cand_gap_ms: int = 300, resume_frames: int = 2, gap_max_s: float = 2.0,
                 stall_s: float = 1.5, turn_hang_s: float = 2.0, turn_disable_s: float = 30.0):
        super().__init__(ctx)
        self.cfg: Config = ctx.cfg if ctx is not None else Config()
        self.turn: Optional[TurnDetector] = turn
        self._turn_given = turn is not None
        self.partial_fn = partial_fn
        self.phase = phase
        self._id_fn = id_fn
        self._next = 0
        self._sync = sync
        self.barge_enabled = barge_enabled
        self.barge_burst_ms = barge_burst_ms
        self.eval_after_ms = eval_after_ms
        self.eval_wait_ms = eval_wait_ms
        self.short_ms = short_ms
        self.cand_gap_ms = cand_gap_ms
        self.resume_frames = max(1, resume_frames)
        self.gap_max_s = gap_max_s
        self.stall_s = stall_s
        self.turn_hang_s = turn_hang_s
        self.turn_disable_s = turn_disable_s
        self.tts_active = False
        self.last_turn_p: Optional[float] = None
        self._lock = threading.RLock()
        self._unsubs: list[Callable[[], None]] = []
        self._pending_flush: Optional[str] = None
        self._last_feed_clock: Optional[float] = None
        self._thread: Optional[threading.Thread] = None
        self._thread_t0 = 0.0
        self._turn_disabled_until = 0.0
        self._floor = 0.0
        self._hyst = False
        self._vad_p: Optional[float] = None
        self._barge_words = frozenset()
        self._setup()
        self._clear()

    # -- configuration -------------------------------------------------
    def _setup(self) -> None:
        cfg = self.cfg
        e = cfg.endpoint
        self._pre_n = max(0, int(round(e.preroll_ms / FRAME_MS)))
        self._pad_n = max(0, int(round(e.pad_ms / FRAME_MS)))
        self._base = float(e.silence_ms)
        self._max = float(max(e.silence_max_ms, e.silence_ms))
        self._max_utt_ms = e.max_utt_s * 1000.0
        self._min_utt_ms = float(e.min_utt_ms)
        self._min_speech_ms = float(max(cfg.vad.min_speech_ms, FRAME_MS))
        words = tuple(cfg.barge.words) or DEFAULT_BARGE_WORDS
        self._barge_words = frozenset(" ".join(normalize_words(w)) for w in words)
        if self._sync is None:
            self._sync = bool(cfg.test.sync)
        if not self._turn_given:
            audio = SmartTurnOnnx(dirs=self.ctx.dirs if self.ctx is not None else None) \
                if e.smart_turn else None
            self.turn = CompositeTurn(audio, HeuristicTurn())

    def start(self, ctx: Ctx) -> None:
        super().start(ctx)
        self.cfg = ctx.cfg
        self._setup()
        try:
            if self.name not in ctx.beats.names():
                ctx.beats.register(self.name, 5.0, restart=lambda level: self.reset())
        except Exception:
            pass
        try:
            self._unsubs = [
                ctx.bus.subscribe("tts.start", lambda p: self.set_tts_active(True)),
                ctx.bus.subscribe("tts.end", lambda p: self.set_tts_active(False)),
                ctx.bus.subscribe("device.changed", lambda p: self._request_flush("device")),
            ]
        except Exception:
            self._unsubs = []

    def stop(self) -> None:
        for u in self._unsubs:
            try:
                u()
            except Exception:
                pass
        self._unsubs = []
        super().stop()

    def attach_phase(self, phase) -> None:
        self.phase = phase

    def set_tts_active(self, on: bool) -> None:
        was, self.tts_active = self.tts_active, bool(on)
        if was and not on and self._state != _IDLE:
            # our own voice just stopped: whatever is open ends here, so an answer given right
            # after it is its own utterance and not glued to the tail of the reply (which would
            # make the whole thing read as "speech during TTS")
            self._request_flush("tts_end")

    def _request_flush(self, reason: str) -> None:
        self._pending_flush = reason

    # -- state ----------------------------------------------------------
    def _clear(self) -> None:
        self._state = _IDLE
        self._ring: collections.deque = collections.deque(maxlen=max(1, self._pre_n))
        self._pre: list[Frame] = []
        self._cand: list[Frame] = []
        self._cand_speech = 0
        self._cand_quiet = 0
        self._burst_sent = False
        self._act: list[Frame] = []
        self._act_pre_n = 0
        self._last_sp_idx = -1
        self._last_sp_end = 0.0
        self._sp_run = 0
        self._ev = _Eval(0)
        self._episode = 0
        self._last_t: Optional[float] = None
        self._cont_of: Optional[int] = None
        self._active_id = 0

    def reset(self) -> None:
        """Idempotent and fast. Drops pending audio (flush first to keep it)."""
        with self._lock:
            self._clear()
            self._pending_flush = None
            self._hyst = False

    def _new_id(self) -> int:
        if self._id_fn is not None:
            try:
                return int(self._id_fn())
            except Exception:
                pass
        self._next += 1
        return self._next

    def health(self) -> Health:
        h = super().health()
        h.state = ("running:" + _STATE_NAME[self._state]) if self._started else "stopped"
        return h

    def snapshot(self) -> dict:
        return {"state": _STATE_NAME[self._state], "tts_active": self.tts_active,
                "turn": self.turn.status() if self.turn is not None else "off",
                "last_turn_p": self.last_turn_p, "counters": dict(self.counters)}

    # -- phase helpers --------------------------------------------------
    def _fire(self, ev: Event, why: str) -> None:
        pm = self.phase
        if pm is None:
            return
        try:
            ph = pm.phase
            if ev is Event.speech_start and ph not in (Phase.IDLE, Phase.FOLLOWUP):
                return
            if ev in (Event.speech_end, Event.utt_cap) and ph is not Phase.SPEECH:
                return
            pm.fire(ev, why)
        except Exception:
            self.counters["phase_errors"] += 1

    def _log_too_short(self, speech_ms: float, detail: str = "") -> None:
        self.counters["too_short"] += 1
        if speech_ms < 60:
            return
        ctx = self.ctx
        if ctx is None:
            return
        try:
            d = make_decision(
                self._new_id(), Verdict.IGNORE, route="none",
                reasons=(Reason("too_short", "endpoint", 1.0,
                                (detail + " " if detail else "") + f"{int(speech_ms)}ms"),),
                phase=self.phase.phase.value if self.phase is not None else "",
                t=ctx.clock.now())
            ctx.log.emit(d)
        except Exception:
            self.counters["log_errors"] += 1

    # -- vad ------------------------------------------------------------
    def _speech(self, f: Frame, vad) -> bool:
        self._vad_p = None
        if vad is None:
            return self._energy(f)
        if isinstance(vad, bool):
            return vad
        if isinstance(vad, (int, float)):
            return self._hysteresis(float(vad))
        if isinstance(vad, str):
            return vad.strip().lower() in ("speech", "on", "voice", "voiced", "active", "true")
        get = vad.get if isinstance(vad, dict) else (lambda k, d=None: getattr(vad, k, d))
        p = None
        for k in ("p", "prob", "score"):
            v = get(k, None)
            if isinstance(v, (int, float)):
                p = float(v)
                break
        self._vad_p = p
        for k in ("speech", "is_speech", "active", "voiced"):
            v = get(k, None)
            if v is not None:
                return bool(v)
        st = get("state", None)
        if isinstance(st, str):
            return st.strip().lower() in ("speech", "on", "voice", "voiced", "active")
        if p is not None:
            return self._hysteresis(p)
        return self._energy(f)

    def _hysteresis(self, p: float) -> bool:
        self._vad_p = p
        v = self.cfg.vad
        self._hyst = p >= v.on or (self._hyst and p > v.off)
        return self._hyst

    def _energy(self, f: Frame) -> bool:
        a = array("h")
        a.frombytes(f.pcm[: len(f.pcm) // 2 * 2])
        if not a:
            return False
        r = math.sqrt(sum(x * x for x in a) / len(a)) / 32768.0
        v = self.cfg.vad
        thr = max(v.floor_min, self._floor * v.floor_ratio)
        sp = r > thr
        if not sp:
            self._floor = r if self._floor == 0.0 else 0.95 * self._floor + 0.05 * r
        elif self._floor > 0.0:
            # constant loud noise must not read as endless speech: absorb it slowly
            # (about a minute of "speech" moves the floor most of the way)
            self._floor += 0.0005 * (r / max(v.floor_ratio, 1.0) - self._floor)
        return sp

    # -- main entry ------------------------------------------------------
    def feed(self, f: Frame, vad=None) -> list[Utterance]:
        out: list[Utterance] = []
        try:
            if self.ctx is not None:
                self._last_feed_clock = self.ctx.clock.now()
                self.ctx.fault.hit("endpoint.feed")
        except Exception as e:
            self.counters["faults"] += 1
            with self._lock:
                self._salvage(out, e)
            self.beat()
            return out
        if not self._lock.acquire(timeout=1.0):
            self.counters["lock_timeouts"] += 1
            return out
        try:
            if self._pending_flush is not None:
                why, self._pending_flush = self._pending_flush, None
                out += self._flush_locked(why)
            self._step(f, vad, out)
            self.counters["frames"] += 1
        except Exception as e:
            self.counters["errors"] += 1
            self._salvage(out, e)
        finally:
            self._lock.release()
        self.beat()
        return out

    def _salvage(self, out: list, err: BaseException) -> None:
        """Any internal error: keep the audio, go idle, tell the supervisor."""
        try:
            out += self._flush_locked("fault")
        except Exception:
            self._clear()
        self._fire(Event.speech_end, "endpoint_error")
        try:
            if self.ctx is not None:
                self.ctx.bus.publish("fault", {"stage": "endpoint", "err": repr(err)[:200]})
        except Exception:
            pass

    def tick(self) -> list[Utterance]:
        """Call from the supervisor/watchdog. If frames stopped arriving mid-turn
        (dead capture), flush what we have instead of waiting forever."""
        self.beat()
        ctx = self.ctx
        out: list[Utterance] = []
        if ctx is None:
            return out
        if self._pending_flush is not None and self._state == _IDLE:
            self._pending_flush = None
        if self._state != _IDLE and self._last_feed_clock is not None \
                and ctx.clock.now() - self._last_feed_clock > self.stall_s:
            self.counters["stalls"] += 1
            out += self.flush("stall")
            self._fire(Event.speech_end, "stall")
        return out

    def flush(self, reason: str = "flush") -> list[Utterance]:
        """Always returns the pending audio (if any) as Utterances, from any state.
        If the frame thread is wedged and holds the lock, the flush is queued for
        its next frame and [] is returned (counted)."""
        if not self._lock.acquire(timeout=0.5):
            self._pending_flush = reason
            self.counters["flush_deferred"] += 1
            return []
        try:
            return self._flush_locked(reason)
        except Exception:
            self.counters["errors"] += 1
            self._clear()
            return []
        finally:
            self._lock.release()

    # -- stepping -----------------------------------------------------------
    def _step(self, f: Frame, vad, out: list) -> None:
        if self._last_t is not None:
            dt = f.t - self._last_t
            if dt > self.gap_max_s or dt < -1.0:
                self.counters["discontinuity"] += 1
                if self._state != _IDLE:
                    out += self._flush_locked("gap")
                    self._fire(Event.speech_end, "gap")
                self._ring.clear()
        self._last_t = f.t
        sp = self._speech(f, vad)
        if self._state == _IDLE:
            if not sp:
                self._ring.append(f)
                return
            self._pre = list(self._ring)
            self._ring.clear()
            self._cand = [f]
            self._cand_speech = 1
            self._cand_quiet = 0
            self._burst_sent = False
            self._state = _CAND
            self._check_barge(out)
            return
        if self._state == _CAND:
            self._step_cand(f, sp, out)
            return
        self._step_active(f, sp, out)

    def _check_barge(self, out: list) -> None:
        if self._burst_sent or not (self.barge_enabled and self.tts_active):
            return
        if self._cand_speech * FRAME_MS < self.barge_burst_ms:
            return
        if self._vad_p is not None and self._vad_p < self.cfg.barge.vad_on:
            return
        self._burst_sent = True
        frames = self._pre + self._cand
        out.append(Utterance(
            self._new_id(), frames[0].t, frames[-1].t + _FRAME_S,
            b"".join(x.pcm for x in frames), len(self._pre) * FRAME_MS, "barge",
            {"reason": "burst", "burst_ms": self._cand_speech * FRAME_MS}, {}))
        self.counters["barge_candidates"] += 1

    def _step_cand(self, f: Frame, sp: bool, out: list) -> None:
        self._cand.append(f)
        if sp:
            self._cand_speech += 1
            self._cand_quiet = 0
            self._check_barge(out)
            if self._cand_speech * FRAME_MS >= self._min_speech():
                self._promote(f)
            return
        self._cand_quiet += 1
        span = len(self._cand) * FRAME_MS
        # A word spoken over loud media reaches the endpoint as speech bursts of 60-160 ms with
        # 100-250 ms holes (VAD flapping under the soft AEC). Bridge holes up to cand_gap_ms and keep
        # collecting; only give up when a hole is longer than that, or the burst density stays too
        # low (< min_speech of speech inside 4x min_speech of span).
        if self._cand_quiet * FRAME_MS >= self.cand_gap_ms or span >= 4 * self._min_speech():
            self._log_too_short(self._cand_speech * FRAME_MS,
                                "barge_routed" if self._burst_sent else "")
            for fr in self._pre + self._cand:
                self._ring.append(fr)
            self._pre, self._cand, self._cand_speech = [], [], 0
            self._burst_sent = False
            self._state = _IDLE

    def _lenient(self) -> bool:
        """A conversation is open (follow-up window): short answers like 'yes' /
        'haan' / 'stop' must survive, so the minimum speech length is relaxed."""
        pm = self.phase
        try:
            return pm is not None and pm.phase is Phase.FOLLOWUP
        except Exception:
            return False

    def _min_speech(self) -> float:
        return min(self._min_speech_ms, 120.0) if self._lenient() else self._min_speech_ms

    def _min_utt(self) -> float:
        return min(self._min_utt_ms, 120.0) if self._lenient() else self._min_utt_ms

    def _promote(self, f: Frame) -> None:
        self._act = self._pre + self._cand
        self._act_pre_n = len(self._pre)
        self._pre, self._cand = [], []
        self._last_sp_idx = len(self._act) - 1
        self._last_sp_end = f.t + _FRAME_S
        self._sp_run = 1
        self._state = _ACTIVE
        self._active_id = self._new_id()
        self._episode += 1
        self._ev = _Eval(self._episode)
        self.counters["speech_starts"] += 1
        self._fire(Event.speech_start, "endpoint")

    def trim_to_recent(self, keep_s: float) -> None:
        """Drop the speech in progress that is older than keep_s: the wake word was just heard in it, and what came before
        was a video or a room (live 2026-12-21: commands buried in 15 s chunks of a talking video)."""
        act = self._act
        k = len(act) - int(keep_s * 1000 / FRAME_MS)
        if k <= 0 or not act:
            return
        self._act = act[k:]
        self._act_pre_n = max(0, self._act_pre_n - k)
        self._last_sp_idx = max(-1, self._last_sp_idx - k)
        self.counters["wake_trims"] += 1

    def _step_active(self, f: Frame, sp: bool, out: list) -> None:
        self._act.append(f)
        if sp:
            self._sp_run += 1
            if self._sp_run >= self.resume_frames:
                if self._ev.started or self._ev.done:
                    self._episode += 1
                    self._ev = _Eval(self._episode)
                self._last_sp_idx = len(self._act) - 1
                self._last_sp_end = f.t + _FRAME_S
        else:
            self._sp_run = 0
        speech_ms = (len(self._act) - self._act_pre_n) * FRAME_MS
        if speech_ms >= self._max_utt_ms:
            self.counters["caps"] += 1
            cont = sp
            u = self._finalize("cap", truncated=True, trim=False)
            if u is not None:
                out.append(u)
            self._fire(Event.utt_cap, "endpoint")
            self._cont_of = u.id if (u is not None and cont) else None
            return
        if self._sp_run > 0:
            return
        sil = (f.t + _FRAME_S - self._last_sp_end) * 1000.0
        if sil >= self.eval_after_ms and not self._ev.started:
            self._start_eval()
        if sil >= self._target(sil):
            u = self._finalize("silence", truncated=False, trim=True)
            if u is not None:
                out.append(u)
            self._fire(Event.speech_end, "endpoint")

    # -- turn evaluation -----------------------------------------------------
    def _start_eval(self) -> None:
        ev = self._ev
        ev.started = True
        if self.turn is None and self.partial_fn is None:
            ev.done = True
            return
        mono = time.monotonic()
        if mono < self._turn_disabled_until:
            ev.done = True
            self.counters["eval_skipped"] += 1
            return
        th = self._thread
        if th is not None and th.is_alive():
            if mono - self._thread_t0 > self.turn_hang_s:
                self._turn_disabled_until = mono + self.turn_disable_s
                self.counters["turn_hung"] += 1
            else:
                self.counters["eval_busy"] += 1
            ev.done = True
            return
        keep = (_MODEL_SECS * BYTES_PER_SECOND) // FRAME_BYTES
        frames = self._act[max(0, self._last_sp_idx + 1 - keep): self._last_sp_idx + 1]
        pcm = b"".join(x.pcm for x in frames)
        ev.t_real = mono
        if self._sync:
            self._run_eval(ev, pcm)
            return
        self._thread_t0 = mono
        t = threading.Thread(target=self._run_eval, args=(ev, pcm), name="endpoint-turn",
                             daemon=True)
        self._thread = t
        try:
            t.start()
        except Exception:
            ev.done = True
            self.counters["eval_errors"] += 1

    def _run_eval(self, ev: _Eval, pcm: bytes) -> None:
        text, p = "", None
        try:
            if self.partial_fn is not None:
                text = str(self.partial_fn(pcm) or "")
        except Exception:
            self.counters["partial_errors"] += 1
        try:
            if self.turn is not None:
                p = self.turn.complete_p(pcm, text, "")
        except Exception:
            self.counters["turn_errors"] += 1
        if p is not None:
            try:
                p = min(1.0, max(0.0, float(p)))
            except Exception:
                p = None
        ev.p, ev.text = p, text
        ev.done = True                       # plain attribute writes: visible to the frame thread

    def wait_eval(self, timeout: float = 2.0) -> bool:
        """Test/support hook: join the side thread. True if none is running."""
        th = self._thread
        if th is not None:
            th.join(timeout)
            return not th.is_alive()
        return True

    def _is_barge(self, text: str) -> bool:
        words = _strip_wake(normalize_words(text))
        if not words or len(words) > 3:
            return False
        if " ".join(words) in self._barge_words:
            return True
        return len(words) == 1 and words[0] in self._barge_words

    def _short_cmd(self, text: str) -> bool:
        """A command that is always complete on its own, so the pause can close early. Only these: a sentence that merely
        starts like a command ("open youtube ... and play x") must keep the full silence, or it is cut in two (live
        2026-12-21: 'up on YouTube.' was all that was heard)."""
        words = _strip_wake(normalize_words(text))
        if not 1 <= len(words) <= 4:
            return False
        return bool(_COMPLETE_CMD.fullmatch(" ".join(words)))

    def _target(self, sil: float) -> float:
        base, mx = self._base, self._max
        short = float(min(self.short_ms, base))
        ev = self._ev
        if ev.done:
            p, text = ev.p, ev.text
            if text and self._is_barge(text):
                return float(min(short, 250))
            if text and self._short_cmd(text):   # a complete short command needs no turn model to close
                return float(min(short, 250))
            if p is not None:
                if p < 0.5:
                    return min(mx, base + (mx - base) * (1.0 - p / 0.5))
            return base
        if ev.started:
            return min(mx, base + self.eval_wait_ms)       # a late answer must not stall us
        return base

    # -- finalize ----------------------------------------------------------------
    def _finalize(self, reason: str, *, truncated: bool, trim: bool,
                  force: bool = False, source: str = "auto") -> Optional[Utterance]:
        act = self._act
        pre_n = self._act_pre_n
        uid = self._active_id
        ev = self._ev
        end = min(len(act), self._last_sp_idx + 1 + self._pad_n) if trim else len(act)
        end = max(end, 1)
        wait_ms = max(0, len(act) - 1 - self._last_sp_idx) * FRAME_MS   # silence waited after the last speech (timing)
        frames = act[:end]
        speech_ms = (self._last_sp_idx + 1 - pre_n) * FRAME_MS if trim else (end - pre_n) * FRAME_MS
        tail = act[end:]
        cont = self._cont_of
        self._act, self._act_pre_n = [], 0
        self._state = _IDLE
        self._ring.clear()
        for fr in tail[-self._pre_n:] if self._pre_n else ():
            self._ring.append(fr)
        self._last_sp_idx, self._sp_run = -1, 0
        self._cont_of = None
        if not force and speech_ms < self._min_utt():
            self._log_too_short(speech_ms)
            return None
        p = ev.p if ev.done else None
        feats = {}
        if p is not None:
            feats["turn.complete_p"] = float(p)
            self.last_turn_p = p
        if ev.done and ev.text and self._is_barge(ev.text):
            feats["barge.word"] = 1.0
        ctxd = {"reason": reason, "speech_ms": int(speech_ms), "seq0": frames[0].seq,
                "frames": len(frames), "wait_ms": int(wait_ms)}
        if cont is not None:
            ctxd["continuation_of"] = cont
        if ev.done and ev.text:
            ctxd["partial_text"] = ev.text
        self._ev = _Eval(self._episode)
        self.counters["utterances"] += 1
        return Utterance(
            uid, frames[0].t, frames[-1].t + _FRAME_S, b"".join(x.pcm for x in frames),
            pre_n * FRAME_MS, source, ctxd, feats, truncated, p)   # type: ignore[arg-type]

    def _flush_locked(self, reason: str) -> list[Utterance]:
        source = "ptt" if reason == "ptt" else "auto"
        force = reason == "ptt"
        out: list[Utterance] = []
        if self._state == _ACTIVE:
            speaking = self._sp_run > 0
            trunc = speaking or reason in _TRUNC_REASONS
            u = self._finalize(reason, truncated=trunc, trim=not trunc, force=force, source=source)
            if u is not None:
                out.append(u)
        elif self._state == _CAND:
            ms = self._cand_speech * FRAME_MS
            frames = self._pre + self._cand
            pre_ms = len(self._pre) * FRAME_MS
            self._pre, self._cand, self._cand_speech = [], [], 0
            self._state = _IDLE
            self._ring.clear()
            if force or ms >= self._min_utt():
                self.counters["utterances"] += 1
                out.append(Utterance(
                    self._new_id(), frames[0].t, frames[-1].t + _FRAME_S,
                    b"".join(x.pcm for x in frames), pre_ms, source,    # type: ignore[arg-type]
                    {"reason": reason, "speech_ms": int(ms)}, {}, True))
            else:
                self._log_too_short(ms, "flush")
        self._burst_sent = False
        self.counters["flushes"] += 1
        return out
