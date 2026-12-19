"""Nimbus listening v2: test harness and metrics.

Importable by every other module's tests; also a CLI:

    python -m voice.listening.harness run manifest.json [--report out.json]
    python -m voice.listening.harness chaos [--seed N] [--n 200]
    python -m voice.listening.harness soak [--hours 2]

Pure python + numpy. No real audio devices, no models, no real time: everything
runs on a FakeClock, so two hours of synthetic listening take seconds.

Contents
  audio       synth_speech / synth_noise / synth_music, level helpers
  Scenario    DSL: silence().say().tv().tts().at().fault().expect() ...
  sources     ScriptedSource (stall/eof/device-change), WavReplay
  fixtures    HarnessFaultHook (raise|sleep|hang|crash_process), RecordingSink, make_ctx
  StubPipeline  small deterministic reference pipeline (oracle ASR) used for the
              harness self-tests and chaos smoke; real pipelines plug in the same way
  run_scenario -> Result;  aggregate -> Report;  check_gates -> [str]
  chaos / soak runners with invariants
"""
from __future__ import annotations

import argparse
import bisect
import collections
import importlib
import json
import math
import random
import re
import sys
import threading
import time
import wave
import zlib
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Optional, Sequence

import numpy as np

from . import core as C
from . import testing as _T
from .core import (BYTES_PER_SECOND, F_GAP, FRAME_BYTES, FRAME_MS, FRAME_SAMPLES, SR, Config,
                   Ctx, Decision, Event, FakeClock, FaultHook, Frame, InjectedFault, JobState,
                   JobTracker, Mode, Phase, PhaseMachine, Reason, Utterance, Verdict)

__all__ = [
    "synth_speech", "synth_noise", "synth_music", "to_np", "to_pcm", "rms_db", "set_rms_db",
    "Scenario", "AudioEv", "CtlEv", "Expect", "ScriptedSource", "WavReplay", "RecordingSink",
    "HarnessFaultHook", "ProcessCrash", "make_ctx", "StubPipeline", "stub_pipeline",
    "Result", "Outcome", "FaultRecord", "run_scenario", "clopper_pearson", "poisson_interval",
    "percentile", "Report", "aggregate", "DEFAULT_GATES", "check_gates", "ChaosReport", "chaos",
    "chaos_base_scenario", "INJECTIONS", "SoakReport", "soak", "soak_scenario", "load_manifest",
    "run_manifest", "main",
]

FRAME_S = FRAME_MS / 1000.0
POSITIVE = (Verdict.ACT, Verdict.INTERRUPT, Verdict.ASK, Verdict.WAKE_ONLY)
ACCEPTING = (Verdict.ACT, Verdict.INTERRUPT, Verdict.WAKE_ONLY)
NOMINAL_USER_DB = -20.0          # reference speech level for snr= beds


# =========================================================================
# audio: numpy synthesis and level helpers
# =========================================================================
def to_np(pcm) -> np.ndarray:
    """bytes (s16le) | int16 array | float array -> float32 in [-1, 1]."""
    if isinstance(pcm, (bytes, bytearray, memoryview)):
        b = bytes(pcm)
        return np.frombuffer(b[: len(b) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
    a = np.asarray(pcm)
    if a.dtype.kind in "iu":
        return a.astype(np.float32) / 32768.0
    return a.astype(np.float32, copy=False)


def to_pcm(x) -> bytes:
    a = np.asarray(x, dtype=np.float32)
    return np.clip(np.rint(a * 32768.0), -32768, 32767).astype("<i2").tobytes()


def rms_db(x) -> float:
    a = to_np(x) if isinstance(x, (bytes, bytearray)) else np.asarray(x, dtype=np.float32)
    if a.size == 0:
        return -120.0
    r = float(np.sqrt(np.mean(a.astype(np.float64) ** 2)))
    return -120.0 if r < 1e-6 else 20.0 * math.log10(r)


def set_rms_db(x: np.ndarray, db: float) -> np.ndarray:
    cur = rms_db(x)
    if cur <= -119.0:
        return x
    return (x * (10.0 ** ((db - cur) / 20.0))).astype(np.float32)


VOICES = {   # f0 in Hz; purely synthetic, but distinct enough for energy/pitch checks
    "user": 118.0, "other": 205.0, "tv": 150.0, "tts": 95.0, "child": 270.0,
    "announcer": 135.0, "caller": 175.0,
}
_CACHE: "collections.OrderedDict[tuple, np.ndarray]" = collections.OrderedDict()
_CACHE_MAX = 96


def _cached(key: tuple, fn: Callable[[], np.ndarray]) -> np.ndarray:
    hit = _CACHE.get(key)
    if hit is not None:
        _CACHE.move_to_end(key)
        return hit
    v = fn()
    _CACHE[key] = v
    while len(_CACHE) > _CACHE_MAX:
        _CACHE.popitem(last=False)
    return v


def speech_duration(text: str) -> float:
    return 0.15 + 0.32 * max(1, len(text.split()))


def synth_speech(text: str, voice: str = "user", seed: Optional[int] = None,
                 dur: Optional[float] = None) -> np.ndarray:
    """Unit-RMS speech stand-in: harmonic stack with formant weights, wandering
    pitch, two syllable bursts per word and short gaps between words. Not
    intelligible; deterministic for (text, voice, seed). Do not modify in place."""
    d = float(dur) if dur else speech_duration(text)
    n = max(1, int(round(d * SR)))
    sd = seed if seed is not None else zlib.crc32(f"{voice}|{text}".encode())

    def build() -> np.ndarray:
        rng = np.random.default_rng(sd)
        f0 = VOICES.get(voice, 118.0)
        t = np.arange(n, dtype=np.float64) / SR
        ph0 = rng.uniform(0, 2 * np.pi)
        f = f0 * (1 + 0.06 * np.sin(2 * np.pi * 0.6 * t + ph0) + 0.03 * np.sin(2 * np.pi * 2.3 * t))
        phase = 2 * np.pi * np.cumsum(f) / SR
        nh = int(max(3, min(14, 3600 // f0)))
        shift = (f0 / 118.0) ** 0.3
        sig = np.zeros(n)
        for h in range(1, nh + 1):
            fh = h * f0
            w = (math.exp(-((fh - 600 * shift) / 450) ** 2) + 0.6 * math.exp(-((fh - 1500 * shift) / 650) ** 2)
                 + 0.05)
            sig += w * np.sin(h * phase + rng.uniform(0, 2 * np.pi))
        env = np.zeros(n)
        words = max(1, len(text.split()))
        wlen = max(0.12, (d - 0.15) / words)
        for i in range(words):
            for s in range(2):
                a = 0.075 + i * wlen + s * wlen * 0.5
                b = a + wlen * 0.45
                ia, ib = int(a * SR), min(n, int(b * SR))
                if ib - ia > 4:
                    env[ia:ib] = np.maximum(env[ia:ib], np.sin(np.linspace(0, np.pi, ib - ia)) ** 2)
        sig = sig * env + 0.01 * rng.standard_normal(n) * (env > 0.05)
        fade = min(160, n // 4)
        if fade > 1:
            ramp = np.linspace(0, 1, fade)
            sig[:fade] *= ramp
            sig[-fade:] *= ramp[::-1]
        return set_rms_db(sig.astype(np.float32), 0.0)

    return _cached(("speech", text, voice, sd, n), build)


def synth_noise(n: int, color: str = "white", seed: int = 0) -> np.ndarray:
    """Unit-RMS noise block. colors: white, pink, brown, hum (50 Hz mains),
    babble (many overlapping 'voices', for cafes / TV crowds)."""
    rng = np.random.default_rng(seed)
    if color == "white":
        x = rng.standard_normal(n)
    elif color in ("pink", "brown"):
        spec = np.fft.rfft(rng.standard_normal(n))
        fr = np.maximum(np.arange(len(spec)), 1).astype(np.float64)
        spec /= fr ** (0.5 if color == "pink" else 1.0)
        spec[0] = 0
        x = np.fft.irfft(spec, n)
    elif color == "hum":
        t = np.arange(n) / SR
        x = sum(np.sin(2 * np.pi * 50 * k * t + rng.uniform(0, 6.28)) / k for k in (1, 2, 3, 5))
        x = x + 0.05 * rng.standard_normal(n)
    elif color == "babble":
        x = np.zeros(n)
        for k in range(6):
            x += synth_speech("babble voice talking quietly " * 3, "other" if k % 2 else "tv",
                              seed=int(rng.integers(1 << 30)), dur=n / SR)[:n] * rng.uniform(0.5, 1)
    else:
        raise ValueError(f"unknown noise color {color!r}")
    return set_rms_db(np.asarray(x, dtype=np.float32), 0.0)


def synth_music(n: int, seed: int = 0) -> np.ndarray:
    """Unit-RMS chord progression with a beat envelope: tonal and continuous,
    the thing speech VADs often confuse for a voice."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / SR
    out = np.zeros(n)
    root = 110.0 * 2 ** (rng.integers(0, 12) / 12)
    seg = int(0.5 * SR)
    for i in range(0, n, seg):
        chord = root * 2 ** (rng.choice([0, 3, 5, 7, 10]) / 12)
        for k, mult in enumerate((1.0, 1.26, 1.5, 2.0)):
            sl = slice(i, min(n, i + seg))
            out[sl] += np.sin(2 * np.pi * chord * mult * t[sl] + k) / (k + 1)
    out *= 0.6 + 0.4 * np.abs(np.sin(2 * np.pi * 2.0 * t))
    return set_rms_db(out.astype(np.float32), 0.0)


def load_wav_np(path: str, *, target_sr: int = SR) -> np.ndarray:
    """Any PCM wav (8/16/32-bit, any rate, any channels) -> mono float32 at 16 kHz."""
    with wave.open(str(path), "rb") as w:
        ch, sw, sr, nf = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(nf)
    if sw == 2:
        a = np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0
    elif sw == 1:
        a = (np.frombuffer(raw, "u1").astype(np.float32) - 128.0) / 128.0
    elif sw == 4:
        a = np.frombuffer(raw, "<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"{path}: unsupported sample width {sw}")
    if ch > 1:
        a = a[: len(a) // ch * ch].reshape(-1, ch).mean(axis=1)
    if sr != target_sr and len(a):
        x_new = np.linspace(0, len(a) - 1, int(round(len(a) * target_sr / sr)))
        a = np.interp(x_new, np.arange(len(a)), a).astype(np.float32)
    return a


# =========================================================================
# Scenario DSL
# =========================================================================
@dataclass
class AudioEv:
    idx: int
    kind: str                    # say | tv | tts | music | halluc | wav
    t0: float
    t1: float
    voice: str = "user"
    text: str = ""
    lang: str = "en"
    db: float = -20.0
    seed: int = 0
    path: str = ""
    offset: float = 0.0
    half: bool = False
    tags: tuple = ()

    @property
    def dur(self) -> float:
        return self.t1 - self.t0


@dataclass
class CtlEv:
    t: float
    kind: str                    # fault bus flood ptt_start ptt_stop ptt_cancel stall eof device
    args: dict = field(default_factory=dict)
    inject: str = ""             # non-empty: counts as a fault injection (stuck / recovery metrics)


@dataclass
class Expect:
    ev: Optional[int]
    verdict: Any = None          # Verdict | tuple of Verdict | None (= must not act)
    text_has: str = ""
    text_re: str = ""
    reason: str = ""
    route: str = ""
    within_s: float = 10.0
    tags: tuple = ()

    def verdicts(self) -> tuple:
        if self.verdict is None:
            return ()
        v = self.verdict if isinstance(self.verdict, (tuple, list, set, frozenset)) else (self.verdict,)
        return tuple(x if isinstance(x, Verdict) else Verdict(str(x).lower()) for x in v)

    def positive(self) -> bool:
        return any(v in POSITIVE for v in self.verdicts())


@dataclass
class _Bed:
    t0: float
    t1: Optional[float]
    color: str
    db: float
    snr: Optional[float]
    seed: int


def _jsonable(v):
    if isinstance(v, (Verdict, Mode)):
        return v.value
    if isinstance(v, (tuple, list)):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    return v


def _op(fn):
    """Record top-level DSL calls so a Scenario can be saved, cloned and replayed."""
    def wrapper(self, *a, **kw):
        top = self._depth == 0
        if top:
            self.ops.append([fn.__name__, [_jsonable(x) for x in a], {k: _jsonable(x) for k, x in kw.items()}])
        self._hw = max(self._hw, self.t)
        self._depth += 1
        try:
            return fn(self, *a, **kw) or self
        finally:
            self._depth -= 1
            self._hw = max(self._hw, self.t)
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


class Scenario:
    """Timeline DSL. A cursor advances through the scenario; `at(t)` moves it.

        scn = (Scenario().silence(2)
               .say('nimbus open chrome', voice='user').expect(verdict=Verdict.ACT,
                    text_has='open chrome', reason='wake_text')
               .silence(1).tv('news.wav', db=-6)
               .tts('Done', wake_gap=0.4)
               .at(5.0).fault('asr.decode', 'hang'))

    Audio methods advance the cursor by the clip length (pass advance=False to
    overlap the next thing). expect() binds to the most recent audio event.
    Everything is lazy: audio is generated one second at a time when frames()
    or render() is consumed, so hour-long scenarios cost little memory.
    """
    BLOCK = SR

    def __init__(self, name: str = "scenario", seed: int = 1234):
        self.name, self.seed = name, seed
        self.t = 0.0
        self._hw = 0.0                 # furthest the cursor has ever been (at() may move it back)
        self.audio: list[AudioEv] = []
        self.ctl: list[CtlEv] = []
        self.expects: list[Expect] = []
        self.beds: list[_Bed] = []
        self.tags: list[str] = []
        self.ops: list = []
        self._depth = 0
        self._last: Optional[int] = None
        self._starts: Optional[list] = None
        self._maxdur = 0.0

    # -- timeline ------------------------------------------------------
    @_op
    def silence(self, s: float):
        self.t += float(s)

    @_op
    def at(self, t: float):
        self.t = float(t)

    @_op
    def tag(self, *tags: str):
        self.tags.extend(tags)

    def _add(self, kind: str, dur: float, *, advance: bool = True, seed: Optional[int] = None, **kw) -> AudioEv:
        if seed is None:
            seed = self.seed * 7919 + len(self.audio)
        ev = AudioEv(len(self.audio), kind, self.t, self.t + float(dur), seed=seed, **kw)
        self.audio.append(ev)
        self._last = ev.idx
        self._starts = None
        self._maxdur = max(self._maxdur, ev.dur)
        if advance:
            self.t = ev.t1
        return ev

    @_op
    def say(self, text: str, voice: str = "user", db: float = NOMINAL_USER_DB, lang: str = "en",
            dur: Optional[float] = None, advance: bool = True, half: bool = False,
            tags: Sequence[str] = (), seed: Optional[int] = None):
        """Speech from `voice` (user | other | tv | child | caller ...). half=True marks a
        cut-off sentence (adds the half_sentence tag)."""
        tg = tuple(tags) + (("half_sentence",) if half else ())
        self._add("say", dur or speech_duration(text), advance=advance, seed=seed, voice=voice,
                  text=text, lang=lang, db=db, half=half, tags=tg)

    @_op
    def tv(self, src: str = "", db: float = -6.0, dur: Optional[float] = None,
           text: Optional[str] = None, advance: bool = True, lang: str = "en"):
        """TV / YouTube / podcast audio. `src` is a wav path (used if it exists) or
        spoken text; `text` is the transcript label for oracle recognisers."""
        import os
        if src and os.path.isfile(src):
            n = len(load_wav_np(src)) / SR
            self._add("tv", dur or n, advance=advance, voice="tv", text=text or "", path=src, db=db, lang=lang)
        else:
            tx = text if text is not None else (src or "and now the weather for the weekend")
            self._add("tv", dur or speech_duration(tx), advance=advance, voice="tv", text=tx, db=db, lang=lang)

    @_op
    def music(self, dur: float = 5.0, db: float = -14.0, advance: bool = True):
        self._add("music", dur, advance=advance, voice="music", db=db)

    @_op
    def halluc(self, text: str = "Thank you for watching", dur: float = 1.5, db: float = -30.0,
               advance: bool = True):
        """Low-level noise burst that a whisper-class recogniser would turn into
        `text`. Oracle recognisers return it; filters must drop it."""
        self._add("halluc", dur, advance=advance, voice="noise", text=text, db=db)

    @_op
    def wav(self, path: str, db: Optional[float] = None, offset: float = 0.0,
            dur: Optional[float] = None, text: str = "", voice: str = "user", lang: str = "en",
            advance: bool = True, tags: Sequence[str] = ()):
        """A recorded clip (logged utterance or fixture). db=None keeps its own level."""
        n = len(load_wav_np(path)) / SR - offset
        self._add("wav", dur or max(0.02, n), advance=advance, voice=voice, text=text, path=path,
                  offset=offset, db=(db if db is not None else 999.0), lang=lang, tags=tuple(tags))

    @_op
    def tts(self, text: str, db: float = -18.0, wake_gap: float = 0.4):
        """Nimbus's own voice. Publishes tts.start/tts.end on the bus. `wake_gap` is
        the silence left after it ends (the tight spot where the user answers or the
        echo tail lands)."""
        ev = self._add("tts", speech_duration(text), voice="tts", text=text, db=db)
        self.ctl.append(CtlEv(ev.t0, "bus", {"topic": "tts.start", "payload": {"text": text}}))
        self.ctl.append(CtlEv(ev.t1, "bus", {"topic": "tts.end", "payload": {}}))
        self.t = ev.t1 + float(wake_gap)

    @_op
    def noise(self, db: Optional[float] = None, snr: Optional[float] = None, color: str = "white",
              dur: Optional[float] = None):
        """Background bed from the cursor for `dur` (default: to the end). `snr` sets the
        level relative to nominal speech (-20 dBFS): snr=10 -> bed at -30 dBFS."""
        if db is None and snr is None:
            db = -45.0
        self.beds.append(_Bed(self.t, None if dur is None else self.t + dur, color,
                              db if db is not None else NOMINAL_USER_DB - snr, snr,
                              self.seed * 31 + len(self.beds)))

    @_op
    def ptt(self, dur: float, text: Optional[str] = None, voice: str = "user", cancel: bool = False):
        """Push-to-talk held for `dur`; optional speech inside it."""
        self.ctl.append(CtlEv(self.t, "ptt_start"))
        if text:
            keep = self.t
            self.t = keep + 0.2
            self._add("say", speech_duration(text), advance=False, voice=voice, text=text, tags=("ptt",))
            self.t = keep
        self.t += float(dur)
        self.ctl.append(CtlEv(self.t, "ptt_cancel" if cancel else "ptt_stop"))

    @_op
    def task(self, state: str = "running", dur: Optional[float] = None):
        """Publish task.state (running ... done after `dur`; dur=None leaves it running forever)."""
        self.ctl.append(CtlEv(self.t, "bus", {"topic": "task.state", "payload": {"state": state}}))
        if dur is not None:
            self.ctl.append(CtlEv(self.t + dur, "bus", {"topic": "task.state", "payload": {"state": "done"}}))

    @_op
    def publish(self, topic: str, payload: Optional[dict] = None, inject: str = ""):
        self.ctl.append(CtlEv(self.t, "bus", {"topic": topic, "payload": payload or {}}, inject))

    @_op
    def flood(self, topic: str = "feedback", n: int = 3000, inject: str = "bus_overload"):
        self.ctl.append(CtlEv(self.t, "flood", {"topic": topic, "n": int(n)}, inject))

    @_op
    def fault(self, point: str, kind: str = "raise", n: int = 1, secs: float = 0.0):
        """Arm a FaultHook point at the cursor time."""
        self.ctl.append(CtlEv(self.t, "fault", {"point": point, "kind": kind, "n": n, "secs": secs}, point))

    @_op
    def stall(self, dur: float = 3.0):
        """Capture stops delivering frames for `dur` seconds."""
        self.ctl.append(CtlEv(self.t, "stall", {"dur": float(dur)}, "capture_stall"))

    @_op
    def eof(self):
        """Capture stream ends; the runner reopens it after a short backoff."""
        self.ctl.append(CtlEv(self.t, "eof", {}, "capture_eof"))

    @_op
    def device_change(self, gap: float = 0.3):
        self.ctl.append(CtlEv(self.t, "device", {"gap": gap}, "device_change"))

    # -- expectations ----------------------------------------------------
    @_op
    def expect(self, verdict=None, text_has: str = "", text_re: str = "", reason: str = "",
               route: str = "", within_s: float = 10.0, tags: Sequence[str] = (),
               ev: Optional[int] = None):
        """What must happen for the latest audio event. verdict=None/IGNORE means the
        pipeline must not act; ACT/INTERRUPT/ASK/WAKE_ONLY (or a tuple) are positives
        and feed FRR + latency. `tags` feed the FRR split (snr:10, lang:hi, followup...)."""
        v = verdict
        if isinstance(v, str):
            v = Verdict(v.lower())
        elif isinstance(v, (list, tuple)):
            v = tuple(Verdict(x.lower()) if isinstance(x, str) else x for x in v)
        self.expects.append(Expect(self._last if ev is None else ev, v, text_has, text_re, reason,
                                   route, within_s, tuple(tags)))

    @_op
    def expect_ignore(self, reason: str = "", ev: Optional[int] = None):
        self.expects.append(Expect(self._last if ev is None else ev, Verdict.IGNORE, reason=reason))

    # -- queries ----------------------------------------------------------
    @property
    def duration(self) -> float:
        d = max(self.t, self._hw)
        for e in self.audio:
            d = max(d, e.t1)
        for c in self.ctl:
            d = max(d, c.t)
        return d

    def _sorted_starts(self) -> list:
        if self._starts is None:
            self.audio.sort(key=lambda e: (e.t0, e.idx))
            self._starts = [e.t0 for e in self.audio]
        return self._starts

    def events_in(self, t0: float, t1: float) -> list[AudioEv]:
        st = self._sorted_starts()
        lo = bisect.bisect_left(st, t0 - self._maxdur - 1.0)
        hi = bisect.bisect_left(st, t1)
        return [e for e in self.audio[lo:hi] if e.t1 > t0 and e.t0 < t1]

    def truth(self, t0: float, t1: float) -> list[AudioEv]:
        """Audio events overlapping [t0, t1], largest overlap first."""
        evs = self.events_in(t0, t1)
        return sorted(evs, key=lambda e: -(min(e.t1, t1) - max(e.t0, t0)))

    def event(self, idx: int) -> AudioEv:
        for e in self.audio:
            if e.idx == idx:
                return e
        raise KeyError(idx)

    def snr_at(self, t: float) -> Optional[float]:
        for b in self.beds:
            if b.snr is not None and b.t0 <= t and (b.t1 is None or t < b.t1):
                return b.snr
        return None

    # -- rendering ----------------------------------------------------------
    def _signal(self, ev: AudioEv) -> np.ndarray:
        n = max(1, int(round(ev.dur * SR)))
        if ev.kind in ("say", "tts"):
            x = synth_speech(ev.text, ev.voice, seed=ev.seed, dur=ev.dur)
        elif ev.kind == "tv":
            if ev.path:
                x = set_rms_db(np.resize(load_wav_np(ev.path), n), 0.0)
            else:
                x = synth_speech(ev.text, "tv", seed=ev.seed, dur=ev.dur)
                x = set_rms_db(x + 0.25 * synth_music(len(x), ev.seed), 0.0)
        elif ev.kind == "music":
            x = synth_music(n, ev.seed)
        elif ev.kind == "halluc":
            x = synth_noise(n, "pink", ev.seed)
        elif ev.kind == "wav":
            w = load_wav_np(ev.path)[int(ev.offset * SR):]
            x = np.resize(w, n) if len(w) else np.zeros(n, np.float32)
            if ev.db > 900:
                return x.astype(np.float32)
        else:
            raise ValueError(ev.kind)
        if len(x) != n:
            x = np.resize(x, n)
        return set_rms_db(x, ev.db)

    def block(self, k: int, total: Optional[float] = None, _sig: Optional[dict] = None) -> np.ndarray:
        """Float mix for second k (deterministic regardless of how it is consumed)."""
        b0 = k * self.BLOCK
        out = np.zeros(self.BLOCK, np.float32)
        s0, s1 = b0 / SR, (b0 + self.BLOCK) / SR
        for ev in self.events_in(s0, s1):
            sig = _sig.get(ev.idx) if _sig is not None else None
            if sig is None:
                sig = self._signal(ev)
                if _sig is not None:
                    _sig[ev.idx] = sig
            a = max(0, int(round((s0 - ev.t0) * SR)))
            lo = max(0, int(round((ev.t0 - s0) * SR)))
            take = min(len(sig) - a, self.BLOCK - lo)
            if take > 0:
                out[lo:lo + take] += sig[a:a + take]
        end = total if total is not None else self.duration
        for bd in self.beds:
            t1 = bd.t1 if bd.t1 is not None else end
            if bd.t0 < s1 and t1 > s0:
                x = synth_noise(self.BLOCK, bd.color, bd.seed * 100003 + k) * (10.0 ** (bd.db / 20.0))
                lo = max(0, int(round((bd.t0 - s0) * SR)))
                hi = min(self.BLOCK, int(round((t1 - s0) * SR)))
                if hi > lo:
                    out[lo:hi] += x[lo:hi]
        return out

    def frames(self, total: Optional[float] = None, t_start: float = 0.0) -> Iterator[Frame]:
        """Lazily yield 20 ms Frames over [t_start, total or duration)."""
        total = self.duration if total is None else total
        n_frames = int(math.ceil(total / FRAME_S - 1e-9))
        per = self.BLOCK // FRAME_SAMPLES
        sigs: dict = {}
        k_prev = -1
        pcm_block = b""
        zero = bytes(FRAME_BYTES)
        for i in range(int(round(t_start / FRAME_S)), n_frames):
            k, j = divmod(i, per)
            if k != k_prev:
                k_prev = k
                for idx in [i2 for i2 in sigs if self.event(i2).t1 < k - 0.5]:
                    sigs.pop(idx, None)
                pcm_block = to_pcm(self.block(k, total, sigs))
            seg = pcm_block[j * FRAME_BYTES:(j + 1) * FRAME_BYTES]
            yield Frame(i, i * FRAME_S, seg if len(seg) == FRAME_BYTES else zero)

    def render(self, total: Optional[float] = None) -> bytes:
        """Whole scenario as s16le pcm (use only for short scenarios)."""
        return b"".join(f.pcm for f in self.frames(total))

    # -- save / clone -----------------------------------------------------
    def to_spec(self) -> dict:
        return {"name": self.name, "seed": self.seed, "tags": list(self.tags),
                "ops": json.loads(json.dumps(self.ops))}

    @classmethod
    def from_spec(cls, spec) -> "Scenario":
        """Rebuild from {"name","seed","tags","ops"} (or a bare ops list). An op is either
        [name, [args], {kwargs}] (what to_spec writes) or the shorthand [name, arg, ..., {kwargs}]."""
        if isinstance(spec, list):
            spec = {"ops": spec}
        s = cls(spec.get("name", "scenario"), spec.get("seed", 1234))
        for op in spec.get("ops", ()):
            if isinstance(op, dict):
                name, args, kw = op["op"], list(op.get("args", [])), dict(op.get("kw", {}))
            elif len(op) == 3 and isinstance(op[1], list) and isinstance(op[2], dict):
                name, args, kw = op[0], op[1], op[2]
            else:
                name, rest = op[0], list(op[1:])
                kw = rest.pop() if rest and isinstance(rest[-1], dict) else {}
                args = rest
            if name.startswith("_") or not callable(getattr(s, name, None)):
                raise ValueError(f"unknown scenario op {name!r}")
            getattr(s, name)(*args, **kw)
        s.tags.extend(spec.get("tags", ()))
        return s

    def clone(self) -> "Scenario":
        return Scenario.from_spec(self.to_spec())


# =========================================================================
# Sources
# =========================================================================
def _frames_of(data, t0: float = 0.0) -> tuple[Iterator[Frame], float]:
    """-> (frame iterator, total seconds)"""
    if isinstance(data, Scenario):
        return data.frames(), data.duration
    if isinstance(data, str):
        return _frames_of(to_pcm(load_wav_np(data)), t0)
    if isinstance(data, np.ndarray):
        return _frames_of(to_pcm(data) if data.dtype.kind == "f" else data.astype("<i2").tobytes(), t0)
    if isinstance(data, (bytes, bytearray)):
        return iter(_T.to_frames(bytes(data), t0)), len(data) / BYTES_PER_SECOND
    fr = list(data)
    return iter(fr), (fr[-1].t + FRAME_S if fr else 0.0)


class ScriptedSource:
    """Source (core protocol) that replays a Scenario, wav path, bytes, int16/float
    ndarray or a frame list.

      realtime=False  as fast as possible; if a FakeClock is given it is advanced to
                      each frame's time (idle gaps in FRAME_S steps, calling on_idle so
                      watchdogs run during stalls)
      realtime=True   sleeps on the clock (RealClock by default) between frames
      stall_at        float | (t, dur) | list of those: frames stop arriving for dur seconds
      eof_at          float | list: frames() ends; reopen() resumes (frames in the
                      downtime are lost and the next one carries F_GAP)
      device_change_at float | list: on_event('device.changed') then device_gap_s of lost audio
    """

    def __init__(self, data, *, clock=None, realtime: bool = False, stall_at=None, stall_s: float = 2.0,
                 eof_at=None, device_change_at=None, device_gap_s: float = 0.3,
                 on_idle: Optional[Callable[[], None]] = None,
                 on_event: Optional[Callable[[str, dict], None]] = None, t0: float = 0.0):
        self._it, self.total_s = _frames_of(data, t0)
        self.clock = clock if clock is not None or not realtime else C.RealClock()
        self.realtime = realtime
        self.on_idle, self.on_event = on_idle, on_event
        self.stalls = sorted(self._norm_stalls(stall_at, stall_s))
        self.eofs = sorted(self._as_list(eof_at))
        self.devices = sorted(self._as_list(device_change_at))
        self.device_gap_s = device_gap_s
        self.closed = False
        self.exhausted = False
        self.ended = False           # True after an eof_at cut (call reopen())
        self.delivered = 0
        self.dropped = 0
        self.reopens = 0
        self._pending_gap = False
        self._skip_until = -1.0

    @staticmethod
    def _as_list(v) -> list:
        if v is None:
            return []
        return [float(x) for x in v] if isinstance(v, (list, tuple)) else [float(v)]

    @staticmethod
    def _norm_stalls(v, default_s: float) -> list:
        if v is None:
            return []
        items = v if isinstance(v, list) else [v]
        return [(float(x[0]), float(x[1])) if isinstance(x, (tuple, list)) else (float(x), default_s)
                for x in items]

    def _pace(self, t: float) -> None:
        clk = self.clock
        if clk is None:
            return
        if self.realtime:
            dt = t - clk.now()
            if dt > 0:
                clk.sleep(dt)
            return
        while t - clk.now() > 1e-9:
            clk.advance(min(FRAME_S, t - clk.now()))
            if self.on_idle and t - clk.now() > 1e-9:
                self.on_idle()

    def reopen(self) -> None:
        """Resume after an EOF; audio that 'happened' while closed is lost."""
        self.ended = False
        self.reopens += 1
        if self.clock is not None:
            self._skip_until = max(self._skip_until, self.clock.now())
        self._pending_gap = True

    def close(self) -> None:
        self.closed = True

    def frames(self) -> Iterator[Frame]:
        for f in self._it:
            if self.closed:
                return
            if self.eofs and f.t >= self.eofs[0] - 1e-9:
                self.eofs.pop(0)
                self.ended = True
                self._it = self._chain(f, self._it)
                return
            if self.devices and f.t >= self.devices[0] - 1e-9:
                self.devices.pop(0)
                if self.on_event:
                    self.on_event("device.changed", {"gap": self.device_gap_s})
                self._skip_until = max(self._skip_until, f.t + self.device_gap_s)
                self._pending_gap = True
            if self.stalls and f.t >= self.stalls[0][0] - 1e-9:
                _, dur = self.stalls.pop(0)
                self._skip_until = max(self._skip_until, f.t + dur)
                self._pending_gap = True
            if f.t < self._skip_until - 1e-9:
                self.dropped += 1
                continue
            self._pace(f.t)
            if self._pending_gap:
                f = Frame(f.seq, f.t, f.pcm, f.flags | F_GAP)
                self._pending_gap = False
            self.delivered += 1
            yield f
        self.exhausted = True

    @staticmethod
    def _chain(first: Frame, rest: Iterator[Frame]) -> Iterator[Frame]:
        yield first
        yield from rest


class WavReplay(ScriptedSource):
    """Replay a logged clip from `offset` seconds (optionally `length` seconds).
    Any PCM wav is converted to 16 kHz mono."""

    def __init__(self, path: str, offset: float = 0.0, length: Optional[float] = None, **kw):
        a = load_wav_np(path)[int(offset * SR):]
        if length is not None:
            a = a[: int(length * SR)]
        self.path, self.offset = path, offset
        super().__init__(to_pcm(a), **kw)


# =========================================================================
# Fixtures: fault hook, sink, context
# =========================================================================
class ProcessCrash(InjectedFault):
    """Simulated hard death of a worker process (kill -9 / segfault). Real code
    sees the child vanish; here it surfaces as an exception."""
    exit_code = -9


class HarnessFaultHook(FaultHook):
    """core FaultHook plus kind 'crash_process' and a non-blocking take(point) for
    single-threaded fakes that must not really sleep or hang.

        hook.arm('asr.decode', 'crash_process')
        hook.hit('asr.decode')          # raises ProcessCrash
        hook.take('asr.decode')         # -> ('crash_process', 0.0), never blocks
    """

    KINDS = ("raise", "sleep", "hang", "crash_process")

    def arm(self, point: str, kind: str = "raise", n: int = 1, secs: float = 0.0) -> None:
        if kind not in self.KINDS:
            raise ValueError(f"unknown fault kind {kind!r}")
        with self._lock:
            self._armed.setdefault(point, []).append({"kind": kind, "n": n, "secs": secs})
            self._release.clear()

    def _consume(self, point: str) -> Optional[tuple]:
        with self._lock:
            self.hits[point] += 1
            lst = self._armed.get(point)
            if not lst:
                return None
            spec = lst[0]
            if spec["n"] > 0:
                spec["n"] -= 1
                if spec["n"] == 0:
                    lst.pop(0)
            if not lst:
                self._armed.pop(point, None)
            self.fired[point] += 1
            return spec["kind"], spec["secs"]

    def take(self, point: str) -> Optional[tuple]:
        """Consume one firing without acting on it. -> (kind, secs) or None."""
        if not self._armed:
            return None
        return self._consume(point)

    def hit(self, point: str) -> None:
        if not self._armed:
            return
        got = self._consume(point)
        if got is None:
            return
        kind, secs = got
        if kind == "raise":
            raise InjectedFault(point)
        if kind == "crash_process":
            raise ProcessCrash(point)
        if kind == "sleep":
            (self._clock or C.RealClock()).sleep(secs)
        else:
            self._release.wait(secs if secs > 0 else 30.0)   # never block forever, even in tests


class RecordingSink(_T.RecordingSink):
    """Thread-safe unbounded Decision recorder with a few assertion helpers."""

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()

    def emit(self, d: Decision) -> None:
        with self._lock:
            super().emit(d)

    def by_utt(self) -> dict[int, list[Decision]]:
        out: dict[int, list[Decision]] = collections.defaultdict(list)
        for d in list(self.items):
            out[d.utt_id].append(d)
        return dict(out)

    def duplicates(self) -> list[int]:
        return [u for u, ds in self.by_utt().items() if len(ds) > 1]

    def acted(self) -> list[Decision]:
        return [d for d in self.items if d.verdict in ACCEPTING]

    def ids(self) -> list[int]:
        return [d.utt_id for d in self.items]


def make_ctx(seed: int = 1234, clock=None, cfg=None, fault: Optional[FaultHook] = None, *,
             overrides: Optional[dict] = None, log=None, platform: str = "linux") -> Ctx:
    """Test context: FakeClock, HarnessFaultHook, RecordingSink, seeded rng, sync mode,
    no threads started and no disk touched. cfg may be a Config or a nested dict overlay.

      make_ctx(overrides={"timeouts": {"speech_s": 5}})
    """
    from pathlib import Path
    base = Config.from_dict(cfg.to_dict()) if isinstance(cfg, Config) else Config()
    if isinstance(cfg, dict):
        base = base.overlay(cfg)
    if overrides:
        base = base.overlay(overrides)
    base.test.seed, base.test.sync = seed, True
    clock = clock or FakeClock()
    ctx = Ctx.make(base, clock, platform=platform, log=log if log is not None else RecordingSink(),
                   dirs=C.Dirs.under(Path("/nonexistent/nimbus-harness")))
    ctx.fault = fault if fault is not None else HarnessFaultHook(clock)
    if getattr(ctx.fault, "_clock", None) is None:
        ctx.fault._clock = clock
    ctx.rng = random.Random(seed)
    return ctx


# =========================================================================
# Reference stub pipeline
# =========================================================================
_HALL_EXACT = ("you", "bye", "thanks", "thank you", "okay", "hmm")
_HALL_PREFIX = ("thank you for watching", "thanks for watching", "subtitles by", "please subscribe",
                "like and subscribe", "www.", "amara.org")
_WAKE_RE = re.compile(r"^\s*(?:hey |ok |okay |hi )?nimbus\b[\s,.!:-]*(.*)$", re.I | re.S)
_BARGE_WORDS = ("stop", "wait", "cancel", "ruko", "ek minute", "band karo", "quiet")


def _is_hallucination(low: str) -> bool:
    s = low.strip(" .!?,")
    return s in _HALL_EXACT or any(s.startswith(p) for p in _HALL_PREFIX)


class StubPipeline:
    """Deterministic reference pipeline: energy VAD, endpointing, oracle ASR (reads
    the scenario's ground truth), hallucination/addressee/echo filters, follow-up
    window, PTT, job deadlines and the watchdogs that make it unstickable. Single
    threaded: faults are consumed with take() so nothing ever really blocks.

    It exists so the harness, metrics and chaos runner can be tested end to end, and
    so other modules' tests have a realistic neighbour. Real pipelines implement the
    same small surface:  start() stop() feed(frame) tick() phase ptt_start() ptt_stop()
    ptt_cancel() on_reopen() submitted_ids() active_jobs().
    """

    def __init__(self, ctx: Ctx, scn: Optional[Scenario] = None, *, hall_filter: bool = True,
                 decode_s: float = 0.15, followup: bool = True, floor_ratio: float = 2.0):
        self.ctx, self.scn = ctx, scn
        self.hall_filter, self.decode_s, self.use_followup = hall_filter, decode_s, followup
        self.floor_ratio = floor_ratio
        cfg = ctx.cfg
        self.pm = PhaseMachine(ctx.clock, cfg, ctx.bus)
        self.jobs = JobTracker(ctx.clock, cfg, ctx.bus)
        self._uid = 0
        self._decided: set[int] = set()
        self._ptt_ids: set[int] = set()
        self._submitted: list[int] = []
        self.utt_events: dict[int, int] = {}
        self.pending: list[tuple] = []        # (due, uid, utt, ev)
        self._buf: collections.deque = collections.deque(maxlen=int(15 * 1000 / FRAME_MS))
        self._preroll: collections.deque = collections.deque(maxlen=max(1, cfg.endpoint.preroll_ms // FRAME_MS))
        self._in_utt = False
        self._ptt_open = False
        self._ptt_buf: list[Frame] = []
        self._onset = 0
        self._sil = 0
        self._voiced = 0
        self._floor: Optional[float] = None
        self._utt_followup = False
        self._fu_deadline = -1.0
        self.last_frame_t: Optional[float] = None
        self._healthy_since: Optional[float] = None
        self.tts_active = False
        self._tts_since = 0.0
        self._tts_t0, self._tts_t1 = -1.0, -1.0       # last TTS span (t1 = -1 while still speaking)
        self.task_running = False
        self._task_since = 0.0
        self.proto: collections.deque = collections.deque(maxlen=16)
        self._proto_blocked_at: Optional[float] = None
        self.stats: collections.Counter = collections.Counter()
        self.dup_attempts = 0
        self._unsubs = [ctx.bus.subscribe(t, self._on_bus) for t in
                        ("tts.start", "tts.end", "task.state", "device.changed", "feedback")]

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        self.pm.fire(Event.boot_ok)
        self.last_frame_t = self.ctx.clock.now()

    def stop(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs = []

    @property
    def phase(self) -> Phase:
        return self.pm.phase

    def submitted_ids(self) -> list[int]:
        return list(self._submitted)

    def active_jobs(self) -> int:
        return len(self.jobs.active()) + len(self.pending)

    def on_reopen(self) -> None:
        self.stats["reopen"] += 1

    def _take(self, point: str) -> Optional[tuple]:
        f = self.ctx.fault
        return f.take(point) if isinstance(f, HarnessFaultHook) else None

    # -- bus -----------------------------------------------------------------
    def _on_bus(self, p: dict) -> None:
        t, now = p.get("_topic"), self.ctx.clock.now()
        if t == "tts.start":
            self.tts_active, self._tts_since = True, now
            self._tts_t0, self._tts_t1 = now, -1.0
        elif t == "tts.end":
            self.tts_active = False
            self._tts_t1 = now
        elif t == "task.state":
            self.task_running = p.get("state") == "running"
            self._task_since = now
        elif t == "device.changed":
            self._floor, self._onset = None, 0
            self.stats["device_change"] += 1

    # -- frames --------------------------------------------------------------
    @staticmethod
    def _energy(pcm: bytes) -> float:
        a = np.frombuffer(pcm, "<i2")
        if not a.any():
            return 0.0
        return float(np.sqrt(np.mean(a.astype(np.float32) ** 2))) / 32768.0

    def feed(self, f: Frame) -> None:
        now = self.ctx.clock.now()
        self.last_frame_t = now
        if self._take("capture.read") is not None:
            self.stats["capture_fault"] += 1
            self.pm.fire(Event.fault, "capture.read")
            self._healthy_since = None
            return
        if f.flags & F_GAP:
            self._onset, self._sil = 0, 0
            if self._in_utt:
                self._end_utt(truncated=True)
        if self.pm.phase is Phase.RECOVER:
            if self._healthy_since is None:
                self._healthy_since = now
            elif now - self._healthy_since >= 0.5:
                self.pm.fire(Event.recovered)
                self._healthy_since = None
        if self._ptt_open:
            if len(self._ptt_buf) < int(self.ctx.cfg.timeouts.ptt_s * 1000 / FRAME_MS):
                self._ptt_buf.append(f)
            return
        e = self._energy(f.pcm)
        if self._floor is None:
            self._floor = max(e, 1e-4)
        thr = max(self._floor * self.floor_ratio, self.ctx.cfg.vad.floor_min)
        loud = e > thr
        if not self._in_utt:
            self._preroll.append(f)
            if not loud:
                self._floor = 0.98 * self._floor + 0.02 * e
            self._onset = self._onset + 1 if loud else max(0, self._onset - 1)
            if self._onset >= 5 and self.pm.phase in (Phase.IDLE, Phase.FOLLOWUP):
                self._begin_utt(now)
            return
        self._buf.append(f)
        self._voiced += 1 if loud else 0
        self._sil = 0 if loud else self._sil + 1
        if self._sil * FRAME_MS >= self.ctx.cfg.endpoint.silence_ms:
            self._end_utt()
        elif len(self._buf) >= (self._buf.maxlen or 10 ** 9):
            self._end_utt(truncated=True)

    def _begin_utt(self, now: float) -> None:
        self._utt_followup = now < self._fu_deadline
        self.pm.fire(Event.speech_start)
        self._in_utt = True
        self._buf.clear()
        self._buf.extend(self._preroll)
        self._voiced, self._sil, self._onset = len(self._buf), 0, 0
        self._preroll.clear()

    def _end_utt(self, truncated: bool = False) -> None:
        frames = list(self._buf)
        self._buf.clear()
        self._in_utt = False
        self._sil = 0
        self.pm.fire(Event.utt_cap if truncated else Event.speech_end)
        now = self.ctx.clock.now()
        if self.use_followup and now < self._fu_deadline - 0.05 and self.pm.phase is Phase.IDLE:
            self.pm.fire(Event.followup_open, "followup_resume", deadline_s=self._fu_deadline - now)
        if self._voiced * FRAME_MS < self.ctx.cfg.endpoint.min_utt_ms or not frames:
            self.stats["too_short"] += 1
            return
        self._submit(frames, "auto", truncated)

    # -- jobs and decisions --------------------------------------------------------------
    def _submit(self, frames: list[Frame], source: str, truncated: bool = False) -> None:
        now = self.ctx.clock.now()
        self._uid += 1
        uid = self._uid
        if source == "ptt":
            self._ptt_ids.add(uid)
        t0 = frames[0].t
        t1 = frames[-1].t + FRAME_S
        utt = Utterance(uid, t0, t1, b"".join(f.pcm for f in frames), self.ctx.cfg.endpoint.preroll_ms,
                        source, {"followup": self._utt_followup}, {}, truncated)  # type: ignore[arg-type]
        self._submitted.append(uid)
        ev = self._oracle(utt)
        if ev is not None:
            self.utt_events[uid] = ev.idx
        job = self.jobs.submit(utt)
        for jid in job.dropped_ids:
            self.pending = [p for p in self.pending if p[1] != jid]
            self._emit(jid, Verdict.IGNORE, "queue_drop")
        if job.state is JobState.DROPPED:
            return
        self.jobs.advance(uid, JobState.DECODING)
        spec = self._take("asr.decode")
        if spec is None:
            due = now + self.decode_s
        elif spec[0] in ("raise", "crash_process"):
            self.stats["decode_crash"] += 1
            self.jobs.advance(uid, JobState.DONE)
            self._emit(uid, Verdict.IGNORE, "decode_timeout", utt=utt)
            return
        elif spec[0] == "sleep":
            due = now + spec[1]
        else:
            due = float("inf")                   # hang: the job deadline reaps it
        self.pending.append((due, uid, utt, ev))

    def _oracle(self, utt: Utterance) -> Optional[AudioEv]:
        if self.scn is None:
            return None
        evs = self.scn.truth(utt.t0, utt.t1)
        users = [e for e in evs if e.voice == "user" and e.kind in ("say", "wav")
                 and min(e.t1, utt.t1) - max(e.t0, utt.t0) >= 0.15]
        return users[0] if users else (evs[0] if evs else None)

    def _complete(self, uid: int, utt: Utterance, ev: Optional[AudioEv]) -> None:
        self.jobs.advance(uid, JobState.DECIDING)
        if self._take("decide.run") is not None:
            self.jobs.advance(uid, JobState.DONE)
            self._emit(uid, Verdict.IGNORE, "forced_idle", utt=utt)
            return
        self._decide(uid, utt, ev)
        self.jobs.advance(uid, JobState.DONE)

    def _decide(self, uid: int, utt: Utterance, ev: Optional[AudioEv]) -> None:
        text = (ev.text if ev is not None and ev.kind != "music" else "") or ""
        lang = ev.lang if ev is not None else "en"
        low = text.strip().lower()
        if not low:
            self._emit(uid, Verdict.IGNORE, "empty", utt=utt)
            return
        if self.hall_filter and _is_hallucination(low) and (ev is None or ev.kind != "say"):
            self._emit(uid, Verdict.IGNORE, "hallucination", text=text, utt=utt)
            return
        if utt.source == "ptt":
            self._emit(uid, Verdict.ACT, "ptt", text=text, lang=lang, route="ptt", utt=utt, p=1.0)
            return
        if ev is not None and ev.voice == "noise":      # hallucination that slipped past the filter
            self._emit(uid, Verdict.ACT, "cmd_like", text=text, lang=lang, route="command", utt=utt, p=0.7)
            return
        if ev is not None and ev.voice == "tts":
            self._emit(uid, Verdict.IGNORE, "tts_echo", text=text, lang=lang, utt=utt)
            return
        if ev is not None and ev.voice != "user":
            self._maybe_wake_hit(low)
            code = "media_mode" if ev.voice in ("tv", "music", "announcer") else "other_addressee"
            self._emit(uid, Verdict.IGNORE, code, text=text, lang=lang, utt=utt)
            return
        m = _WAKE_RE.match(text)
        body = (m.group(1) if m else text).strip()
        over_tts = self._tts_t0 >= 0 and utt.t0 <= (self._tts_t1 if self._tts_t1 >= 0 else 1e18) \
            and utt.t1 >= self._tts_t0
        if (self.tts_active or self.task_running or over_tts) and len(body.split()) <= 3 and \
                any(re.search(rf"\b{re.escape(w)}\b", body.lower()) for w in _BARGE_WORDS):
            self._emit(uid, Verdict.INTERRUPT, "barge_word", text=body, lang=lang, route="barge", utt=utt, p=0.95)
            return
        if ev is not None and ev.half:
            self._emit(uid, Verdict.IGNORE, "incomplete", text=text, lang=lang, utt=utt)
            return
        if m:
            self._maybe_wake_hit(low)
            if not body:
                self._emit(uid, Verdict.WAKE_ONLY, "wake_text", lang=lang, route="wake", utt=utt, p=0.9)
            else:
                self._emit(uid, Verdict.ACT, "wake_text", text=body, lang=lang, route="wake", utt=utt, p=0.95)
            return
        if self.use_followup and utt.ctx.get("followup"):
            self._emit(uid, Verdict.ACT, "followup_open", text=text, lang=lang, route="followup", utt=utt, p=0.8)
            return
        self._emit(uid, Verdict.IGNORE, "other_addressee", text=text, lang=lang, utt=utt)

    def _maybe_wake_hit(self, low: str) -> None:
        if _WAKE_RE.match(low):
            self.ctx.bus.publish("wake.hit", {"t": self.ctx.clock.now()})

    def _emit(self, uid: int, verdict: Verdict, code: str, *, text: str = "", lang: str = "en",
              route: str = "none", utt: Optional[Utterance] = None, p: float = 0.0) -> None:
        if uid in self._decided:
            self.dup_attempts += 1
            return
        self._decided.add(uid)
        if uid in self._ptt_ids and route == "none":
            route = "ptt"
        now = self.ctx.clock.now()
        lat = int(max(0.0, now - utt.t1) * 1000) if utt is not None else 0
        d = C.make_decision(uid, verdict, p=p, text=text, lang=lang, route=route,
                            reasons=(Reason(code, "stub", p),), phase=self.pm.phase.value,
                            mode=Mode.ACTIVE.value, latency_ms=lat, t=now)
        try:
            self.ctx.log.emit(d)
        except Exception:
            self.stats["sink_error"] += 1
        if verdict in ACCEPTING and self.use_followup:
            self._fu_deadline = now + self.ctx.cfg.followup.base_s
            if self.pm.phase is Phase.FOLLOWUP:
                self.pm.fire(Event.followup_close, "refresh")
            if self.pm.phase is Phase.IDLE:
                self.pm.fire(Event.followup_open, deadline_s=self.ctx.cfg.followup.base_s)
            self._write_proto(d)

    def _write_proto(self, d: Decision) -> None:
        """Hand a decision to the shell. A blocked stdout never blocks listening: the
        write is queued and a stuck writer is abandoned and restarted after 2 s."""
        self.proto.append(d)
        spec = self._take("protocol.write")
        if spec is not None and spec[0] in ("hang", "sleep") and self._proto_blocked_at is None:
            self._proto_blocked_at = self.ctx.clock.now()
            self.stats["protocol_blocked"] += 1

    # -- PTT -----------------------------------------------------------------
    def ptt_start(self) -> None:
        if self._ptt_open:
            return
        if self._in_utt:
            self._buf.clear()
            self._in_utt = False
        self._ptt_open, self._ptt_buf = True, []
        self.pm.fire(Event.ptt_start)

    def ptt_stop(self) -> None:
        if not self._ptt_open:
            return
        self._ptt_open = False
        if self.pm.phase is Phase.PTT:
            self.pm.fire(Event.ptt_stop)
        frames, self._ptt_buf = self._ptt_buf, []
        if not frames:
            self._uid += 1
            self._ptt_ids.add(self._uid)
            self._submitted.append(self._uid)
            self._emit(self._uid, Verdict.IGNORE, "empty")
            return
        self._submit(frames, "ptt")

    def ptt_cancel(self) -> None:
        if self._ptt_open:
            self._ptt_open, self._ptt_buf = False, []
            if self.pm.phase is Phase.PTT:
                self.pm.fire(Event.ptt_cancel)

    # -- watchdogs -----------------------------------------------------------------------------
    def tick(self) -> None:
        now = self.ctx.clock.now()
        ph = self.pm.phase
        # 1. capture stall
        if self.last_frame_t is not None and now - self.last_frame_t > self.ctx.cfg.audio.stall_s \
                and ph not in (Phase.RECOVER, Phase.BOOT):
            self.stats["stall"] += 1
            self._in_utt, self._onset = False, 0
            self._buf.clear()
            self.pm.fire(Event.fault, "capture_stall")
            self._healthy_since = None
        # 2. phase deadlines
        for ph, _ in self.pm.check_deadlines():
            self.stats["timeout_" + ph.value] += 1
            if ph is Phase.SPEECH and self._in_utt:
                frames = list(self._buf)
                self._buf.clear()
                self._in_utt = False
                if frames:
                    self._submit(frames, "auto", True)
            elif ph is Phase.PTT and self._ptt_open:
                self.ptt_stop()
            elif ph is Phase.RECOVER:
                self.stats["escalate"] += 1
                self._in_utt, self._onset = False, 0
                self._buf.clear()
                self.pm.force_idle("recover_escalate")
        if self.pm.phase is Phase.IDLE and self._in_utt:       # VAD and phase disagree: trust the phase
            self._buf.clear()
            self._in_utt = False
        # 3. decodes that finished
        if self.pending:
            ready = sorted((p for p in self.pending if p[0] <= now), key=lambda p: p[0])
            self.pending = [p for p in self.pending if p[0] > now]
            for _, uid, utt, ev in ready:
                if uid not in self._decided:
                    self._complete(uid, utt, ev)
        # 4. job deadlines (hung decode, stale queue)
        for job in self.jobs.expired():
            self.stats["job_expired"] += 1
            self.pending = [p for p in self.pending if p[1] != job.id]
            self._emit(job.id, Verdict.IGNORE, "decode_timeout", utt=job.utt)
        # 5. external state that never ended
        if self.tts_active and now - self._tts_since > 30.0:
            self.tts_active = False
            self.stats["tts_watchdog"] += 1
        if self.task_running and now - self._task_since > 120.0:
            self.task_running = False
            self.stats["task_watchdog"] += 1
        if self._proto_blocked_at is not None and now - self._proto_blocked_at > 2.0:
            self._proto_blocked_at = None
            self.stats["protocol_restart"] += 1
            self.proto.clear()


def stub_pipeline(**kw) -> Callable[..., StubPipeline]:
    """Factory for run_scenario(backends=...): stub_pipeline(hall_filter=False)."""
    return lambda ctx, scn=None: StubPipeline(ctx, scn, **kw)


# =========================================================================
# Running a scenario
# =========================================================================
@dataclass
class Outcome:
    scenario: str
    ev: Optional[int]
    positive: bool
    ok: bool
    verdict: str                 # what we saw ("" = nothing)
    tags: list
    latency_ms: Optional[float]
    why: str = ""
    barge: bool = False


@dataclass
class FaultRecord:
    point: str
    t: float
    t_check: float
    phase_at_check: str = ""
    stuck: bool = False
    recovered_s: Optional[float] = None
    jobs_left: int = 0


@dataclass
class Result:
    name: str
    tags: list
    decisions: list
    phase_trace: list            # [(t, phase)]
    timings: dict
    outcomes: list
    faults: list
    violations: list
    duration_s: float
    neg_s: float
    false_accepts: list          # Decisions that acted on something not meant for Nimbus
    wake_fa: int
    silence_clip: bool
    hall_pass: int
    final_phase: str = ""

    @property
    def failures(self) -> list[str]:
        return [f"{o.scenario}[{o.ev}]: {o.why}" for o in self.outcomes if not o.ok] + list(self.violations)

    @property
    def passed(self) -> bool:
        return not self.failures

    def verdicts(self) -> list[str]:
        return [d.verdict.value for d in self.decisions]

    def phases(self) -> list[str]:
        return [p for _, p in self.phase_trace]


def _resolve_factory(backends) -> Callable:
    if backends is None:
        return stub_pipeline()
    if isinstance(backends, dict):
        backends = backends.get("pipeline", stub_pipeline())
    elif not callable(backends) and hasattr(backends, "pipeline"):
        backends = backends.pipeline
    if not callable(backends):
        raise TypeError("backends must be a pipeline factory (ctx, scenario) -> pipeline")
    return backends


def default_settle_s(cfg: Config) -> float:
    t = cfg.timeouts
    return max(t.speech_s, t.recover_s, t.queued_s + t.decode_min_s) + t.followup_s + 0.25


def _plan_check(scn: Scenario, t_inj: float, cfg: Config) -> float:
    """When must the system be idle again after a fault at t_inj? The deadline is
    settle_s later, pushed back past any scripted audio still playing (plus the time
    it needs to be decoded and its follow-up window to lapse)."""
    t = t_inj + default_settle_s(cfg)
    quiet = cfg.timeouts.followup_s + cfg.timeouts.queued_s + cfg.timeouts.decode_min_s + 1.0
    for _ in range(64):
        busy = scn.events_in(t - quiet, t + 0.001)
        if not busy:
            break
        t = max(e.t1 for e in busy) + quiet
    return t


def run_scenario(scn: Scenario, cfg=None, backends=None, *, seed: Optional[int] = None,
                 tail_s: Optional[float] = None, evaluate: bool = True, fault: Optional[FaultHook] = None,
                 clock=None, max_reopens: int = 40) -> Result:
    """Drive `scn` through a pipeline on a FakeClock and collect everything.

    backends: pipeline factory (ctx, scenario) -> pipeline, or {"pipeline": factory};
    default is the StubPipeline. The pipeline needs feed(frame); tick(), phase,
    start(), stop(), ptt_*(), on_reopen(), submitted_ids(), active_jobs() are used
    when present. A pipeline that raises is reported as a violation; it can never
    take the harness down. Invariants checked on every run: phase back to idle,
    one decision per utterance, no thread died, one final per PTT stop.
    """
    wall0 = time.perf_counter()
    factory = _resolve_factory(backends)
    clk = clock or FakeClock()
    ctx = make_ctx(seed if seed is not None else scn.seed, clk, cfg, fault)
    sink = ctx.log if isinstance(ctx.log, RecordingSink) else RecordingSink()
    violations: list[str] = []
    thread_errors: list[str] = []
    old_hook = threading.excepthook
    threading.excepthook = lambda a: thread_errors.append(
        f"{a.thread.name if a.thread else '?'}: {a.exc_type.__name__}: {a.exc_value}")
    base_threads = {t.ident for t in threading.enumerate()}
    try:
        pipe = factory(ctx, scn)
        wake_hits: list[float] = []
        ctx.bus.subscribe("wake.hit", lambda p: wake_hits.append(float(p.get("t", clk.now()))))
        trace: list = []
        last_ph: list = [None]
        ctl = sorted(scn.ctl, key=lambda c: c.t)
        cursor = [0]
        recs = [FaultRecord(c.inject, c.t, _plan_check(scn, c.t, ctx.cfg)) for c in ctl if c.inject]
        if tail_s is None:
            end_t = max([scn.duration + default_settle_s(ctx.cfg)] + [r.t_check + 0.5 for r in recs])
        else:
            end_t = scn.duration + tail_s
        ptt_open = [False]
        ptt_pairs = [0]

        def safe(fn, *a):
            try:
                return fn(*a)
            except Exception as e:                      # a pipeline bug must not stop the harness
                msg = f"pipeline {getattr(fn, '__name__', 'call')} raised {type(e).__name__}: {e}"
                if msg not in violations and len(violations) < 20:
                    violations.append(msg)
                return None

        def fire_ctl(c: CtlEv) -> None:
            k, a = c.kind, c.args
            if k == "fault":
                ctx.fault.arm(a["point"], a["kind"], a["n"], a["secs"])
            elif k == "bus":
                ctx.bus.publish(a["topic"], dict(a.get("payload", {})))
            elif k == "flood":
                for i in range(a["n"]):
                    ctx.bus.publish(a["topic"], {"i": i})
            elif k == "ptt_start":
                ptt_open[0] = True
                safe(getattr(pipe, "ptt_start", lambda: None))
            elif k == "ptt_stop":
                if ptt_open[0]:
                    ptt_pairs[0] += 1
                ptt_open[0] = False
                safe(getattr(pipe, "ptt_stop", lambda: None))
            elif k == "ptt_cancel":
                ptt_open[0] = False
                safe(getattr(pipe, "ptt_cancel", lambda: None))
            # stall / eof / device are executed by the source; their FaultRecord exists for the metrics

        def record_phase() -> None:
            ph = getattr(pipe, "phase", None)
            ph = ph.value if hasattr(ph, "value") else ph
            if ph is not None and ph != last_ph[0]:
                last_ph[0] = ph
                trace.append((clk.now(), ph))

        def check_faults(now: float) -> None:
            for r in recs:
                if not r.phase_at_check and now >= r.t_check - 1e-9:
                    r.phase_at_check = last_ph[0] or "idle"
                    r.jobs_left = int(safe(getattr(pipe, "active_jobs", lambda: 0)) or 0)
                    r.stuck = r.phase_at_check != "idle" or r.jobs_left > 0

        def step() -> None:
            now = clk.now()
            while cursor[0] < len(ctl) and ctl[cursor[0]].t <= now + 1e-9:
                c = ctl[cursor[0]]
                cursor[0] += 1
                fire_ctl(c)
            safe(getattr(pipe, "tick", lambda: None))
            ctx.bus.drain()
            record_phase()
            check_faults(now)

        src = ScriptedSource(scn, clock=clk,
                             stall_at=[(c.t, c.args["dur"]) for c in ctl if c.kind == "stall"] or None,
                             eof_at=[c.t for c in ctl if c.kind == "eof"] or None,
                             device_change_at=[c.t for c in ctl if c.kind == "device"] or None,
                             on_idle=step, on_event=lambda t, p: ctx.bus.publish(t, p))
        safe(getattr(pipe, "start", lambda: None))
        record_phase()
        n_frames = reopens = 0
        while True:
            for f in src.frames():
                step()
                safe(pipe.feed, f)
                n_frames += 1
            if src.ended and reopens < max_reopens:
                reopens += 1
                t_end = clk.now() + C.BACKOFF_S[0]
                while clk.now() < t_end - 1e-9:
                    clk.advance(FRAME_S)
                    step()
                src.reopen()
                safe(getattr(pipe, "on_reopen", lambda: None))
                continue
            break
        silent = bytes(FRAME_BYTES)
        seq = n_frames
        while clk.now() < end_t - 1e-9:                      # tail: silence keeps flowing while deadlines expire
            clk.advance(min(FRAME_S, end_t - clk.now()))
            step()
            seq += 1
            safe(pipe.feed, Frame(seq, clk.now(), silent))
        step()
        decisions = list(sink.items)
        final_phase = last_ph[0] or ""
        # ---- invariants -----------------------------------------------------
        if last_ph[0] is not None and final_phase not in ("idle", "followup"):
            violations.append(f"phase stuck at {final_phase!r} after tail")
        counts = collections.Counter(d.utt_id for d in decisions)
        dup = sorted(i for i, n in counts.items() if n > 1)
        if dup:
            violations.append(f"more than one decision for utterance(s) {dup[:5]}")
        sub = safe(getattr(pipe, "submitted_ids", lambda: None))
        if sub is not None:
            missing = sorted(set(sub) - set(counts))
            if missing:
                violations.append(f"utterance(s) {missing[:5]} never got a decision")
        n_ptt = sum(1 for d in decisions if d.route == "ptt")
        if not (n_ptt == ptt_pairs[0] or (ptt_open[0] and n_ptt == ptt_pairs[0] + 1)):
            violations.append(f"{n_ptt} final decision(s) for {ptt_pairs[0]} PTT stop(s)")
        ctx.fault.release()
        safe(getattr(pipe, "stop", lambda: None))
        if thread_errors:
            violations.append("thread died: " + thread_errors[0])
        alive = [t for t in threading.enumerate() if t.ident not in base_threads and not t.daemon and t.is_alive()]
        if alive:
            violations.append(f"non-daemon thread left running: {alive[0].name}")
        # ---- recovery time: injection -> first idle after the RECOVER it caused ---------------
        for r in recs:
            rec_t = next((t for t, p in trace if t >= r.t and p == "recover"), None)
            if rec_t is None:
                r.recovered_s = 0.0
            else:
                back = next((t for t, p in trace if t > rec_t and p == "idle"), None)
                r.recovered_s = (back - r.t) if back is not None else None
        return _score(scn, decisions, trace, recs, violations, wake_hits, pipe, evaluate, final_phase,
                      time.perf_counter() - wall0, n_frames, clk.now())
    finally:
        threading.excepthook = old_hook
        ctx.fault.release()


def _assign(scn: Scenario, decisions: list, pipe) -> dict[int, list]:
    """Map audio event idx -> its decisions (-1: decisions with no event). Uses the
    pipeline's own utt_events map when it has one, else text match, else FIFO over
    events that have expectations."""
    out: dict[int, list] = collections.defaultdict(list)
    umap = getattr(pipe, "utt_events", None) or {}
    expects = {e.ev for e in scn.expects}
    used: set[int] = set()
    for d in decisions:
        if d.utt_id in umap:
            out[umap[d.utt_id]].append(d)
            continue
        cands = [e for e in scn.audio if e.t0 - 0.05 <= d.t <= e.t1 + 10.0 and e.kind != "music"]
        pick = None
        for pool in ([e for e in cands if d.text and e.text and d.text.lower() in e.text.lower()
                      and e.idx not in used],          # the same word said five times: one event each
                     [e for e in cands if d.text and e.text and d.text.lower() in e.text.lower()],
                     [e for e in cands if e.idx in expects and e.idx not in used],
                     [e for e in cands if e.idx not in used]):
            if pool:
                pick = min(pool, key=lambda e: e.t0)
                break
        if pick is None and cands:
            pick = max(cands, key=lambda e: e.t0)
        if pick is not None:
            used.add(pick.idx)
            out[pick.idx].append(d)
        else:
            out[-1].append(d)
    return out


def _score(scn, decisions, trace, recs, violations, wake_hits, pipe, evaluate, final_phase,
           wall, n_frames, synth_s) -> Result:
    by_ev = _assign(scn, decisions, pipe)
    exp_by_ev: dict[Optional[int], list[Expect]] = collections.defaultdict(list)
    for e in scn.expects:
        exp_by_ev[e.ev].append(e)
    outcomes: list[Outcome] = []
    if evaluate:
        for e in scn.expects:
            ds = by_ev.get(e.ev, []) if e.ev is not None else []
            outcomes.append(_judge(scn, e, scn.event(e.ev) if e.ev is not None else None, ds))
    fa: list[Decision] = []
    for idx, ds in by_ev.items():
        ev = scn.event(idx) if idx >= 0 else None
        exps = exp_by_ev.get(idx, [])
        unlabelled_user = ev is not None and ev.voice == "user" and ev.kind in ("say", "wav") and not exps
        if any(x.positive() for x in exps) or unlabelled_user:
            continue
        fa.extend(d for d in ds if d.verdict in ACCEPTING)
    pos_windows = []
    for ev in scn.audio:
        exps = exp_by_ev.get(ev.idx, [])
        if any(x.positive() for x in exps) or (ev.voice == "user" and ev.kind in ("say", "wav") and not exps):
            pos_windows.append((ev.t0 - 0.5, ev.t1 + 1.5))
    wake_fa = sum(1 for t in wake_hits if not any(a <= t <= b for a, b in pos_windows))
    audible = [e for e in scn.audio if e.kind in ("say", "tv", "tts", "wav")]
    silence_clip = not audible and not any(c.kind == "ptt_start" for c in scn.ctl)
    hall_pass = sum(1 for d in decisions if d.verdict is not Verdict.IGNORE) if silence_clip else 0
    return Result(
        name=scn.name, tags=list(scn.tags), decisions=decisions, phase_trace=trace,
        timings={"wall_s": wall, "synthetic_s": synth_s, "frames": n_frames,
                 "speedup": synth_s / wall if wall > 0 else float("inf"),
                 "latency_ms": [o.latency_ms for o in outcomes if o.latency_ms is not None]},
        outcomes=outcomes, faults=recs, violations=violations, duration_s=scn.duration,
        neg_s=max(0.0, scn.duration - sum(b - a for a, b in pos_windows)), false_accepts=fa,
        wake_fa=wake_fa, silence_clip=silence_clip, hall_pass=hall_pass, final_phase=final_phase)


def _judge(scn: Scenario, e: Expect, ev: Optional[AudioEv], ds: list) -> Outcome:
    want = e.verdicts()
    pos = e.positive()
    tags = list(e.tags) + (list(ev.tags) if ev is not None else [])
    if ev is not None:
        if ev.lang != "en":
            tags.append(f"lang:{ev.lang}")
        snr = scn.snr_at(ev.t0)
        if snr is not None:
            tags.append(f"snr:{int(snr) if float(snr).is_integer() else snr}")
        if any(x.idx != ev.idx and x.kind in ("tv", "music", "say", "wav", "tts") and x.voice != ev.voice
               for x in scn.events_in(ev.t0, ev.t1)):
            tags.append("interferer")
    if e.route == "followup":
        tags.append("followup")
    if e.route == "barge" or Verdict.INTERRUPT in want:
        tags.append("barge")
    tags = sorted(set(tags) | set(scn.tags))
    barge = "barge" in tags
    name = scn.name
    if not pos:
        acting = [d for d in ds if d.verdict in ACCEPTING]
        if acting:
            return Outcome(name, e.ev, False, False, acting[0].verdict.value, tags, None,
                           f"acted ({acting[0].verdict.value}, {acting[0].codes()}) but should have ignored")
        if e.reason and ds and not any(e.reason in d.codes() for d in ds):
            return Outcome(name, e.ev, False, False, ds[0].verdict.value, tags, None,
                           f"ignored for {ds[0].codes()}, wanted reason {e.reason}")
        return Outcome(name, e.ev, False, True, ds[0].verdict.value if ds else "", tags, None)
    t_end = ev.t1 if ev is not None else 0.0
    seen = ds[0].verdict.value if ds else ""
    for d in ds:
        if d.verdict not in want:
            continue
        if e.text_has and e.text_has.lower() not in d.text.lower():
            continue
        if e.text_re and not re.search(e.text_re, d.text, re.I):
            continue
        if e.reason and e.reason not in d.codes():
            continue
        if e.route and d.route != e.route:
            continue
        lat = (d.t - t_end) * 1000.0
        if lat > e.within_s * 1000.0:
            return Outcome(name, e.ev, True, False, d.verdict.value, tags, lat, f"too slow ({lat:.0f} ms)", barge)
        return Outcome(name, e.ev, True, True, d.verdict.value, tags, lat, "", barge)
    why = "no decision" if not ds else f"got {[(d.verdict.value, d.text, d.codes()) for d in ds][:3]}"
    return Outcome(name, e.ev, True, False, seen, tags, None,
                   f"wanted {[v.value for v in want]} text~{e.text_has or e.text_re!r} reason={e.reason!r}: {why}",
                   barge)


# =========================================================================
# Metrics
# =========================================================================
def _betacf(a: float, b: float, x: float) -> float:
    tiny, qab, qap, qam = 1e-300, a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 400):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-14:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_bt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(ln_bt) * _betacf(a, b, x) / a
    return 1.0 - math.exp(ln_bt) * _betacf(b, a, 1.0 - x) / b


def _solve(f: Callable[[float], float], lo: float, hi: float, target: float, it: int = 120) -> float:
    """x with f(x) = target, f increasing on [lo, hi]."""
    for _ in range(it):
        mid = (lo + hi) / 2
        if f(mid) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def clopper_pearson(k: int, n: int, alpha: float = 0.05) -> tuple[float, float]:
    """Exact two-sided binomial confidence interval (default 95%). n=0 -> (0, 1)."""
    if n <= 0:
        return 0.0, 1.0
    k = max(0, min(k, n))
    lo = 0.0 if k == 0 else _solve(lambda x: _betainc(k, n - k + 1, x), 0.0, 1.0, alpha / 2)
    hi = 1.0 if k == n else _solve(lambda x: _betainc(k + 1, n - k, x), 0.0, 1.0, 1 - alpha / 2)
    return lo, hi


def _pois_cdf(k: int, lam: float) -> float:
    if lam <= 0:
        return 1.0
    term = math.exp(-lam)
    s = term
    for i in range(1, k + 1):
        term *= lam / i
        s += term
    return min(1.0, s)


def poisson_interval(k: int, alpha: float = 0.05) -> tuple[float, float]:
    """Exact (Garwood) interval for an expected count given k observed events;
    divide by exposure hours for a rate."""
    cap = max(30.0, k * 4.0 + 30.0)
    hi = _solve(lambda lam: -_pois_cdf(k, lam), 0.0, cap, -alpha / 2)
    lo = 0.0 if k == 0 else _solve(lambda lam: -_pois_cdf(k - 1, lam), 0.0, cap, -(1 - alpha / 2))
    return lo, hi


def percentile(xs: Sequence[float], p: float) -> Optional[float]:
    v = sorted(float(x) for x in xs)
    if not v:
        return None
    k = (len(v) - 1) * p / 100.0
    lo, hi = int(math.floor(k)), int(math.ceil(k))
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def _rate_block(k: int, hours: float) -> dict:
    if hours <= 0:
        return {"events": k, "hours": 0.0, "per_h": None, "ci95": None, "note": "no negative audio"}
    lo, hi = poisson_interval(k)
    d = {"events": k, "hours": round(hours, 4), "per_h": k / hours, "ci95": [lo / hours, hi / hours]}
    if k == 0:
        d["note"] = (f"0 events in {hours:.2f} h: rule of three, true rate <= {3.0 / hours:.3g}/h "
                     f"(95%); exact upper {hi / hours:.3g}/h")
    return d


def _prop_block(k: int, n: int) -> dict:
    lo, hi = clopper_pearson(k, n)
    d = {"n": n, "miss": k, "rate": (k / n) if n else None, "ci95": [lo, hi]}
    if n and k == 0:
        d["note"] = f"0/{n} misses: rule of three, true FRR <= {min(1.0, 3.0 / n):.3g}"
    return d


def _fmt(v) -> str:
    return "n/a" if v is None else f"{v:.4g}"


def _fmt_ci(ci) -> str:
    return "n/a" if not ci else f"[{ci[0]:.3g}, {ci[1]:.3g}]"


@dataclass
class Report:
    data: dict

    def to_dict(self) -> dict:
        return self.data

    def __getitem__(self, k):
        return self.data[k]

    def get(self, k, d=None):
        return self.data.get(k, d)

    def to_json(self) -> str:
        return json.dumps(self.data, indent=2, sort_keys=True)

    def summary(self) -> str:
        d = self.data
        fa, o = d["fa"]["e2e"], d["frr"]["overall"]
        L = [f"scenarios {d['scenarios']}  positives {o['n']}  negative audio {d['hours_negative']:.3f} h",
             f"FA e2e   {fa['events']} events -> {_fmt(fa['per_h'])}/h  ci95 {_fmt_ci(fa['ci95'])}",
             f"FA wake  {d['fa']['wake']['events']} events -> {_fmt(d['fa']['wake']['per_h'])}/h",
             f"FRR      {o['miss']}/{o['n']} = {_fmt(o['rate'])}  ci95 {_fmt_ci(o['ci95'])}"]
        for k, v in sorted(d["frr"]["by_tag"].items()):
            L.append(f"  frr[{k}] {v['miss']}/{v['n']} = {_fmt(v['rate'])}")
        h = d["hallucination"]
        L.append(f"hall pass-through {h['passed']}/{h['silence_clips']} clips ({_fmt(h['per_1000'])} per 1000)")
        L.append(f"latency ms p50 {_fmt(d['latency_ms']['p50'])} p95 {_fmt(d['latency_ms']['p95'])}  "
                 f"barge p50 {_fmt(d['barge_ms']['p50'])} p95 {_fmt(d['barge_ms']['p95'])}")
        s = d["stuck"]
        L.append(f"stuck {s['stuck']}/{s['faults']} faults ({_fmt(s['per_10k'])} per 10k)  "
                 f"recovery p50 {_fmt(d['recovery_s']['p50'])} s max {_fmt(d['recovery_s']['max'])} s")
        L.extend("note: " + n for n in d["notes"])
        if d["violations"]:
            L.append(f"{len(d['violations'])} invariant violation(s): {d['violations'][:3]}")
        return "\n".join(L)


_GROUPS = ("snr", "lang", "followup", "barge", "half_sentence", "interferer", "ptt")


def aggregate(results: Sequence[Result], *, extra_hours: float = 0.0) -> Report:
    """Fold per-scenario Results (a manifest run) into one Report: FA/h (wake and
    end-to-end, exact intervals), FRR overall and by tag (snr:N, lang:xx, followup,
    barge, half_sentence, interferer), hallucination pass-through per 1000 silence
    clips, latency p50/p95 (end of speech to decision), barge latency, stuck rate,
    recovery time. extra_hours adds negative-only audio that was not simulated."""
    results = list(results)
    notes: list[str] = []
    neg_h = sum(r.neg_s for r in results) / 3600.0 + extra_hours
    fa_b = {"e2e": _rate_block(sum(len(r.false_accepts) for r in results), neg_h),
            "wake": _rate_block(sum(r.wake_fa for r in results), neg_h)}
    for k in ("e2e", "wake"):
        if "note" in fa_b[k]:
            notes.append(f"FA {k}: " + fa_b[k]["note"])
    pos = [o for r in results for o in r.outcomes if o.positive]
    by_tag: dict[str, list[Outcome]] = collections.defaultdict(list)
    for o in pos:
        for t in o.tags:
            by_tag[t].append(o)
        for g in _GROUPS:
            if any(t == g or t.startswith(g + ":") for t in o.tags):
                by_tag["group:" + g].append(o)
    frr_tag = {t: _prop_block(sum(1 for o in os_ if not o.ok), len(os_)) for t, os_ in sorted(by_tag.items())}
    frr_all = _prop_block(sum(1 for o in pos if not o.ok), len(pos))
    sil = [r for r in results if r.silence_clip]
    hp = sum(1 for r in sil if r.hall_pass > 0)
    hall = {"silence_clips": len(sil), "passed": hp, "per_1000": (1000.0 * hp / len(sil)) if sil else None,
            "ci95_per_1000": [1000 * x for x in clopper_pearson(hp, len(sil))] if sil else None}
    if sil and hp == 0:
        notes.append(f"hallucination: 0/{len(sil)} silence clips passed; rule of three <= {3000.0 / len(sil):.3g} per 1000")
    lat = [o.latency_ms for o in pos if o.ok and o.latency_ms is not None and not o.barge]
    blat = [o.latency_ms for o in pos if o.ok and o.latency_ms is not None and o.barge]
    faults = [f for r in results for f in r.faults]
    stuck = sum(1 for f in faults if f.stuck)
    slo, shi = clopper_pearson(stuck, len(faults))
    rec = [f.recovered_s for f in faults if f.recovered_s is not None]
    stuck_d = {"faults": len(faults), "stuck": stuck, "rate": (stuck / len(faults)) if faults else None,
               "per_10k": (10000.0 * stuck / len(faults)) if faults else None,
               "ci95_per_10k": [10000 * slo, 10000 * shi] if faults else None,
               "unrecovered": sum(1 for f in faults if f.recovered_s is None)}
    if faults and stuck == 0:
        notes.append(f"stuck: 0/{len(faults)} injections stuck; rule of three <= {30000.0 / len(faults):.3g} per 10k")
    viol = [f"{r.name}: {v}" for r in results for v in r.violations]
    return Report({
        "version": 1, "scenarios": len(results), "hours_negative": neg_h, "fa": fa_b,
        "frr": {"overall": frr_all, "by_tag": frr_tag}, "hallucination": hall,
        "latency_ms": {"n": len(lat), "p50": percentile(lat, 50), "p95": percentile(lat, 95)},
        "barge_ms": {"n": len(blat), "p50": percentile(blat, 50), "p95": percentile(blat, 95),
                     "max": max(blat) if blat else None},
        "stuck": stuck_d,
        "recovery_s": {"n": len(rec), "p50": percentile(rec, 50), "p95": percentile(rec, 95),
                       "max": max(rec) if rec else None},
        "violations": viol, "notes": notes,
        "failed_expectations": [f for r in results for f in r.failures if f not in viol][:50],
    })


DEFAULT_GATES = {
    "fa_e2e_per_h": 0.1, "frr_snr10": 0.05, "hall_pass_per_1000": 0.0,
    "stuck_per_10k": 0.0, "barge_ms": 300.0, "violations": 0,
}


def check_gates(report, gates: Optional[dict] = None, *, strict: bool = False) -> list[str]:
    """Return human-readable gate failures ([] = pass). Defaults: FA_e2e <= 0.1/h,
    FRR at 10 dB SNR <= 5%, hallucination pass-through = 0, stuck = 0 per 10,000
    injected faults (and none left unrecovered), barge latency p95 <= 300 ms, no
    invariant violations. A gate with no data is skipped unless strict=True."""
    d = report.to_dict() if isinstance(report, Report) else report
    g = dict(DEFAULT_GATES)
    g.update(gates or {})
    fails: list[str] = []

    def nodata(name: str) -> None:
        if strict:
            fails.append(f"{name}: no data")

    v = d["fa"]["e2e"]["per_h"]
    if v is None:
        nodata("fa_e2e")
    elif v > g["fa_e2e_per_h"]:
        fails.append(f"FA_e2e {v:.3g}/h > {g['fa_e2e_per_h']}/h")
    blk = d["frr"]["by_tag"].get("snr:10")
    if not blk or not blk["n"]:
        nodata("frr@10dB")
    elif blk["rate"] > g["frr_snr10"]:
        fails.append(f"FRR@10dB {blk['rate']:.3g} ({blk['miss']}/{blk['n']}) > {g['frr_snr10']}")
    h = d["hallucination"]["per_1000"]
    if h is None:
        nodata("hallucination")
    elif h > g["hall_pass_per_1000"]:
        fails.append(f"hallucination pass-through {h:.3g} per 1000 > {g['hall_pass_per_1000']}")
    s = d["stuck"]["per_10k"]
    if s is None:
        nodata("stuck")
    elif s > g["stuck_per_10k"]:
        fails.append(f"stuck {d['stuck']['stuck']}/{d['stuck']['faults']} ({s:.3g} per 10k) > {g['stuck_per_10k']}")
    if d["stuck"].get("unrecovered"):
        fails.append(f"{d['stuck']['unrecovered']} fault(s) never recovered to idle")
    b = d["barge_ms"]
    if not b["n"]:
        nodata("barge")
    elif (b["p95"] or 0) > g["barge_ms"]:
        fails.append(f"barge latency p95 {b['p95']:.0f} ms > {g['barge_ms']:.0f} ms")
    if len(d["violations"]) > g["violations"]:
        fails.append(f"{len(d['violations'])} invariant violation(s): {d['violations'][0]}")
    return fails


# =========================================================================
# Chaos
# =========================================================================
INJECTIONS: dict[str, Callable] = {
    "capture_stall": lambda s, rng: s.stall(rng.uniform(1.5, 6.0)),
    "capture_eof": lambda s, rng: s.eof(),
    "device_change": lambda s, rng: s.device_change(rng.uniform(0.1, 1.0)),
    "asr_hang": lambda s, rng: s.fault("asr.decode", "hang"),
    "asr_crash": lambda s, rng: s.fault("asr.decode", "crash_process"),
    "protocol_blocked": lambda s, rng: s.fault("protocol.write", "hang"),
    "bus_overload": lambda s, rng: s.flood("feedback", rng.choice([500, 3000])),
    "tts_no_end": lambda s, rng: s.publish("tts.start", {"text": "never ends"}, inject="tts_no_end"),
    "task_forever": lambda s, rng: s.publish("task.state", {"state": "running"}, inject="task_forever"),
    "capture_raise": lambda s, rng: s.fault("capture.read", "raise", n=rng.randint(1, 30)),
}


def chaos_base_scenario(seed: int = 1234) -> Scenario:
    """A busy 40 s scene: wake command, TV saying the wake word, own TTS then a follow-up,
    other people, a barge-in during a task, PTT, hallucination bait, pink noise bed."""
    s = Scenario("chaos-base", seed)
    s.noise(snr=20, color="pink")
    s.silence(1.0).say("nimbus open chrome").expect(Verdict.ACT, text_has="open chrome")
    s.silence(2.5).tv("nimbus play the next episode of the news tonight", db=-12).expect_ignore()
    s.silence(1.5).tts("opening chrome now", wake_gap=0.3)
    s.say("and then search for cats").expect(Verdict.ACT, route="followup")
    s.silence(3.0).say("hello how are you doing today", voice="other").expect_ignore()
    s.silence(2.0).task("running", dur=6.0)
    s.silence(1.0).say("nimbus stop").expect((Verdict.INTERRUPT, Verdict.ACT))
    s.silence(4.0).ptt(2.0, "write a note about milk")
    s.silence(3.0).halluc("Thank you for watching").expect_ignore()
    s.silence(2.0).say("nimbus what time is it").expect(Verdict.ACT)
    s.silence(6.0)
    return s


@dataclass
class ChaosReport:
    runs: int
    seed: int
    violations: list            # (run_seed, [messages], [injections])
    results: list
    injections: collections.Counter
    wall_s: float

    @property
    def ok(self) -> bool:
        return not self.violations

    def aggregate(self) -> Report:
        return aggregate(self.results)

    def summary(self) -> str:
        mix = ", ".join(f"{k}={v}" for k, v in sorted(self.injections.items()))
        head = (f"chaos seed={self.seed}: {self.runs} runs, {sum(self.injections.values())} injections "
                f"({mix}), {self.wall_s:.1f} s")
        if self.ok:
            return head + " -> all invariants held"
        bad = "\n".join(f"  run seed {s}: {m[:2]} via {inj}" for s, m, inj in self.violations[:5])
        return head + f" -> {len(self.violations)} run(s) violated invariants\n" + bad


def chaos(scn: Optional[Scenario] = None, seed: int = 1234, n: int = 200, *, backends=None, cfg=None,
          kinds: Optional[Sequence[str]] = None, max_injections: int = 3, keep_results: bool = True) -> ChaosReport:
    """Run `scn` n times, each with 1..max_injections random faults from INJECTIONS (capture
    stall/EOF/raise, device change, ASR hang/crash, blocked protocol stdout, bus overload,
    TTS start without end, task running forever) at random moments. Per run, invariants:
    phase back to idle within deadline, exactly one decision per utterance, no thread died,
    exactly one final per PTT stop, nothing non-idle after any fault's deadline.
    Reproduce one failing run with the seed printed in the report: chaos(scn, seed, n=1)
    uses run seed seed*100003+0, so pass the base seed whose run index you want."""
    scn = scn or chaos_base_scenario(seed)
    names = list(kinds or INJECTIONS)
    t0 = time.perf_counter()
    viol: list = []
    results: list[Result] = []
    mix: collections.Counter = collections.Counter()
    for i in range(n):
        rs = seed * 100003 + i
        rng = random.Random(rs)
        c = scn.clone()
        picked = []
        for _ in range(rng.randint(1, max_injections)):
            name = rng.choice(names)
            picked.append(name)
            mix[name] += 1
            c.at(rng.uniform(0.5, max(1.0, scn.duration - 1.0)))
            INJECTIONS[name](c, rng)
        r = run_scenario(c, cfg, backends, seed=rs, evaluate=False)
        msgs = list(r.violations) + [
            f"stuck after {f.point} at {f.t:.1f}s (phase {f.phase_at_check}, jobs {f.jobs_left})"
            for f in r.faults if f.stuck]
        if msgs:
            viol.append((rs, msgs, picked))
        if keep_results:
            results.append(r)
    return ChaosReport(n, seed, viol, results, mix, time.perf_counter() - t0)


# =========================================================================
# Soak
# =========================================================================
@dataclass
class SoakReport:
    synthetic_s: float
    wall_s: float
    frames: int
    decisions: int
    violations: list
    result: Result
    report: Report

    @property
    def ok(self) -> bool:
        return not self.violations

    @property
    def speedup(self) -> float:
        return self.synthetic_s / self.wall_s if self.wall_s else float("inf")

    def summary(self) -> str:
        return (f"soak {self.synthetic_s / 3600:.2f} h synthetic in {self.wall_s:.1f} s "
                f"({self.speedup:.0f}x), {self.frames} frames, {self.decisions} decisions, "
                f"{len(self.violations)} violation(s)")


def soak_scenario(hours: float = 2.0, seed: int = 1234, fault_every_s: float = 600.0) -> Scenario:
    """Hours of mixed life: commands (some Hindi), TV, music, other people, own TTS +
    follow-up, hallucination bait, PTT, with a fault injected every `fault_every_s`."""
    rng = random.Random(seed)
    s = Scenario(f"soak-{hours}h", seed)
    total = hours * 3600.0
    s.noise(snr=25, color="pink")
    cmds = ["open chrome", "what time is it", "play some jazz", "set a timer for ten minutes",
            "kholo youtube", "volume up"]
    next_fault = fault_every_s
    while s.t < total - 60:
        s.silence(rng.uniform(4.0, 30.0))
        if s.t > next_fault:
            next_fault += fault_every_s
            name = rng.choice(["asr_hang", "asr_crash", "capture_stall", "capture_eof", "device_change",
                               "protocol_blocked", "tts_no_end", "task_forever"])
            INJECTIONS[name](s, rng)
            s.silence(35.0)
            continue
        kind = rng.random()
        if kind < 0.30:
            s.say("nimbus " + rng.choice(cmds), lang="hi" if rng.random() < 0.2 else "en").expect(Verdict.ACT)
        elif kind < 0.50:
            s.tv(rng.choice(["breaking news from the capital tonight", "subscribe and hit the bell icon",
                             "nimbus is the name of the new product"]), db=rng.uniform(-14, -6)).expect_ignore()
        elif kind < 0.60:
            s.music(rng.uniform(3, 12), db=-14)
        elif kind < 0.72:
            s.say("did you see the game last night", voice="other").expect_ignore()
        elif kind < 0.82:
            s.halluc(rng.choice(["Thank you for watching", "Subtitles by the Amara.org community"])).expect_ignore()
        elif kind < 0.92:
            s.say("nimbus tell me a joke").expect(Verdict.ACT)
            s.tts("here is one about a router", wake_gap=0.3)
            s.say("and another one please").expect(Verdict.ACT, route="followup")
        else:
            s.ptt(rng.uniform(1.0, 3.0), "remember to buy milk")
    s.silence(40.0)
    return s


def soak(hours: float = 2.0, seed: int = 1234, *, backends=None, cfg=None, fault_every_s: float = 600.0) -> SoakReport:
    """`hours` of synthetic time in seconds (FakeClock, lazy audio). Mixed events plus
    periodic faults; expectations, invariants and the stuck metric evaluated at the end."""
    scn = soak_scenario(hours, seed, fault_every_s)
    r = run_scenario(scn, cfg, backends, seed=seed)
    viol = list(r.violations) + [f"stuck after {f.point} at {f.t:.0f}s" for f in r.faults if f.stuck]
    return SoakReport(r.timings["synthetic_s"], r.timings["wall_s"], r.timings["frames"], len(r.decisions),
                      viol, r, aggregate([r]))


# =========================================================================
# Manifest + CLI
# =========================================================================
def load_manifest(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        m = json.load(fh)
    if not isinstance(m, dict) or not ("scenarios" in m or "wavs" in m):
        raise ValueError(f"{path}: manifest needs a 'scenarios' and/or 'wavs' list")
    return m


def _wav_scenario(w: dict, base: str, seed: int) -> Scenario:
    import os
    p = w["path"] if os.path.isabs(w["path"]) else os.path.join(base, w["path"])
    s = Scenario(w.get("id", os.path.basename(p)), seed)
    s.tags.extend(w.get("tags", ()))
    s.silence(w.get("lead_s", 1.0))
    s.wav(p, db=w.get("db"), offset=w.get("offset", 0.0), text=w.get("text", ""),
          voice=w.get("voice", "user"), lang=w.get("lang", "en"))
    s.expect(**w.get("expect", {"verdict": None}))
    s.silence(w.get("tail_s", 2.0))
    return s


def run_manifest(manifest: dict, base_dir: str = ".", backends=None,
                 seed: Optional[int] = None) -> tuple[list[Result], Report]:
    """Manifest: {"seed", "config": {overlay}, "pipeline": "stub"|"pkg.mod:factory",
    "gates": {...}, "extra_negative_hours": h,
    "scenarios": [{"id", "tags": [...], "ops": [["say", "nimbus open chrome", {"voice": "user"}],
                   ["expect", {"verdict": "act", "text_has": "chrome"}]]}],
    "wavs": [{"id", "path", "offset", "db", "text", "lang", "tags", "expect": {...}}]}"""
    cfg = manifest.get("config")
    sd = seed if seed is not None else manifest.get("seed", 1234)
    if backends is None and manifest.get("pipeline") not in (None, "stub"):
        mod, _, attr = manifest["pipeline"].partition(":")
        backends = getattr(importlib.import_module(mod), attr or "pipeline")
    results: list[Result] = []
    for i, spec in enumerate(manifest.get("scenarios", ())):
        sc = Scenario.from_spec({"name": spec.get("id", f"s{i}"), "seed": sd + i,
                                 "tags": spec.get("tags", ()), "ops": spec["ops"]})
        results.append(run_scenario(sc, cfg, backends, seed=sd + i))
    for j, w in enumerate(manifest.get("wavs", ())):
        results.append(run_scenario(_wav_scenario(w, base_dir, sd + 1000 + j), cfg, backends, seed=sd + 1000 + j))
    return results, aggregate(results, extra_hours=float(manifest.get("extra_negative_hours", 0.0)))


def main(argv: Optional[Sequence[str]] = None) -> int:
    import os
    ap = argparse.ArgumentParser(prog="python -m voice.listening.harness",
                                 description="Nimbus listening test harness (no audio devices, no models)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a manifest, print metrics and the gate result")
    r.add_argument("manifest")
    r.add_argument("--report", help="write the full JSON report here")
    r.add_argument("--seed", type=int)
    r.add_argument("--strict", action="store_true", help="gates with no data count as failures")
    c = sub.add_parser("chaos", help="random fault injection against the stub pipeline")
    c.add_argument("--seed", type=int, default=1234)
    c.add_argument("--n", type=int, default=200)
    s = sub.add_parser("soak", help="hours of synthetic time in seconds")
    s.add_argument("--hours", type=float, default=2.0)
    s.add_argument("--seed", type=int, default=1234)
    a = ap.parse_args(argv)
    if a.cmd == "run":
        m = load_manifest(a.manifest)
        _, rep = run_manifest(m, os.path.dirname(os.path.abspath(a.manifest)), seed=a.seed)
        fails = check_gates(rep, m.get("gates"), strict=a.strict)
        print(rep.summary())
        for f in rep["failed_expectations"][:10]:
            print("  FAIL", f)
        if a.report:
            out = rep.to_dict()
            out["gate_failures"] = fails
            with open(a.report, "w", encoding="utf-8") as fh:
                json.dump(out, fh, indent=2, sort_keys=True)
        print("GATES: " + ("PASS" if not fails else "FAIL\n  " + "\n  ".join(fails)))
        return 0 if not fails and not rep["failed_expectations"] else 1
    if a.cmd == "chaos":
        cr = chaos(seed=a.seed, n=a.n)
        print(cr.summary())
        return 0 if cr.ok else 1
    sr = soak(a.hours, a.seed)
    print(sr.summary())
    for v in sr.violations[:10]:
        print("  VIOLATION", v)
    return 0 if sr.ok else 1


if __name__ == "__main__":
    sys.exit(main())
