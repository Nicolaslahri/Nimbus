"""Synthetic audio and fakes for listening tests. Stdlib only, fully
deterministic (seeded), no real time, no mic, no playback, no models."""
from __future__ import annotations

import array
import collections
import math
import random
import struct
import wave
from typing import Callable, Iterator, Optional, Sequence, Union

from .core import (BYTES_PER_SECOND, FRAME_BYTES, FRAME_MS, FRAME_SAMPLES, SR, ConvState,
                   Ctx, Config, Decision, Evidence, FakeClock, FaultHook, Frame, Mode, RingSink,
                   Segment, Transcript, Utterance, Word)

__all__ = [
    "FakeClock", "FaultHook", "silence", "tone", "noise", "speech_like", "mix", "gain",
    "concat", "rms", "dbfs", "peak", "scale_to_dbfs", "mix_at_snr", "to_frames",
    "frames_to_pcm", "write_wav", "read_wav", "ScriptedSource", "RecordingSink",
    "make_transcript", "FakeAsr", "make_utterance", "make_evidence", "make_ctx",
    "ms_to_bytes", "secs_to_bytes", "model_tests_enabled", "requires_models",
]

_MAXI = 32767


def secs_to_bytes(s: float) -> int:
    return int(round(s * SR)) * 2


def ms_to_bytes(ms: float) -> int:
    return secs_to_bytes(ms / 1000.0)


def _pack(samples) -> bytes:
    a = array.array("h", (max(-32768, min(_MAXI, int(round(x)))) for x in samples))
    return a.tobytes() if _little() else _swap(a)


def _little() -> bool:
    return array.array("H", [1]).tobytes()[0] == 1


def _swap(a):
    a.byteswap()
    return a.tobytes()


def _unpack(pcm: bytes) -> array.array:
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if not _little():
        a.byteswap()
    return a


# -- generators --------------------------------------------------------
def silence(secs: float) -> bytes:
    return bytes(secs_to_bytes(secs))


def tone(freq: float, secs: float, amp: float = 0.3, phase: float = 0.0) -> bytes:
    n = int(round(secs * SR))
    w = 2 * math.pi * freq / SR
    return _pack(amp * _MAXI * math.sin(w * i + phase) for i in range(n))


def noise(secs: float, amp: float = 0.05, seed: int = 0, color: str = "white") -> bytes:
    """White or pink-ish ('pink' = one-pole lowpass) noise at peak ~amp."""
    rng = random.Random(seed)
    n = int(round(secs * SR))
    if color == "white":
        return _pack(amp * _MAXI * rng.uniform(-1, 1) for _ in range(n))
    y, out = 0.0, []
    for _ in range(n):
        y = 0.97 * y + 0.03 * rng.uniform(-1, 1)
        out.append(y * 5.0 * amp * _MAXI)
    return _pack(out)


def speech_like(secs: float, amp: float = 0.25, seed: int = 0, f0: float = 120.0,
                syl_hz: float = 4.0) -> bytes:
    """Voiced-speech stand-in: harmonic stack with formant-ish weights, gently
    wandering pitch and a syllable-rate amplitude envelope with short gaps.
    Not intelligible; just has speech-like energy, modulation and spectrum, so
    energy VADs and envelope checks behave plausibly."""
    rng = random.Random(seed)
    n = int(round(secs * SR))
    harms = 10
    # crude formants near 600 / 1500 Hz
    wts = [math.exp(-((h * f0 - 600) / 500) ** 2) + 0.6 * math.exp(-((h * f0 - 1500) / 700) ** 2)
           + 0.05 for h in range(1, harms + 1)]
    norm = sum(wts)
    ph = [rng.uniform(0, 2 * math.pi) for _ in range(harms)]
    syl_phase = rng.uniform(0, 1)
    pitch_drift = rng.uniform(-0.1, 0.1)
    out = []
    t_phase = 0.0
    for i in range(n):
        t = i / SR
        f = f0 * (1 + 0.08 * math.sin(2 * math.pi * 0.7 * t + pitch_drift))
        t_phase += 2 * math.pi * f / SR
        s = 0.0
        for h in range(harms):
            s += wts[h] * math.sin((h + 1) * t_phase + ph[h])
        c = (t * syl_hz + syl_phase) % 1.0
        env = 0.5 - 0.5 * math.cos(2 * math.pi * c) if c < 0.85 else 0.0
        edge = min(1.0, t / 0.02, (secs - t) / 0.02)   # click-free edges
        out.append(amp * _MAXI * env * edge * s / norm * 1.8)
    return _pack(out)


def concat(*parts: bytes) -> bytes:
    return b"".join(parts)


def gain(pcm: bytes, g: float) -> bytes:
    return _pack(x * g for x in _unpack(pcm))


def mix(*parts: bytes) -> bytes:
    """Sum signals sample by sample (shorter ones are zero-padded), with clipping."""
    arrs = [_unpack(p) for p in parts]
    n = max((len(a) for a in arrs), default=0)
    return _pack(sum(a[i] for a in arrs if i < len(a)) for i in range(n))


def rms(pcm: bytes) -> float:
    a = _unpack(pcm)
    if not a:
        return 0.0
    return math.sqrt(sum(x * x for x in a) / len(a)) / _MAXI


def peak(pcm: bytes) -> float:
    a = _unpack(pcm)
    return max((abs(x) for x in a), default=0) / _MAXI


def dbfs(pcm: bytes) -> float:
    r = rms(pcm)
    return -120.0 if r <= 1e-6 else 20 * math.log10(r)


def scale_to_dbfs(pcm: bytes, target_db: float) -> bytes:
    cur = dbfs(pcm)
    return pcm if cur <= -119 else gain(pcm, 10 ** ((target_db - cur) / 20))


def mix_at_snr(sig: bytes, bg: bytes, snr_db: float) -> bytes:
    """Mix sig over bg (looped/trimmed to sig length) so that rms(sig)/rms(bg) = snr_db."""
    n = len(sig)
    if not bg:
        return sig
    bg = (bg * (n // len(bg) + 1))[:n]
    r_s, r_b = rms(sig), rms(bg)
    if r_b < 1e-9:
        return sig
    g = (r_s / (10 ** (snr_db / 20))) / r_b
    return mix(sig, gain(bg, g))


# -- framing -----------------------------------------------------------
def to_frames(pcm: bytes, t0: float = 0.0, seq0: int = 0, flags: int = 0) -> list[Frame]:
    """Cut pcm into 20 ms frames (the last one is zero-padded)."""
    if len(pcm) % FRAME_BYTES:
        pcm = pcm + bytes(FRAME_BYTES - len(pcm) % FRAME_BYTES)
    out = []
    for i in range(len(pcm) // FRAME_BYTES):
        out.append(Frame(seq0 + i, t0 + i * FRAME_MS / 1000.0,
                         pcm[i * FRAME_BYTES:(i + 1) * FRAME_BYTES], flags))
    return out


def frames_to_pcm(frames: Sequence[Frame]) -> bytes:
    return b"".join(f.pcm for f in frames)


def write_wav(path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm)


def read_wav(path) -> bytes:
    """16 kHz mono s16 only; anything else raises so a bad fixture is loud."""
    with wave.open(str(path), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, SR):
            raise ValueError(f"{path}: need 16 kHz mono s16, got "
                             f"{w.getframerate()} Hz x{w.getnchannels()} {8 * w.getsampwidth()}-bit")
        return w.readframes(w.getnframes())


# -- sources and sinks -------------------------------------------------
class ScriptedSource:
    """Source (test hook) that replays frames, a pcm blob or a wav file.
    `gaps` = {frame_index: n_frames_dropped} simulates capture drops (F_GAP)."""

    def __init__(self, frames: Union[Sequence[Frame], bytes, str, None] = None, *,
                 t0: float = 0.0, gaps: Optional[dict[int, int]] = None, flags: int = 0):
        if isinstance(frames, (bytes, bytearray)):
            frames = to_frames(bytes(frames), t0, 0, flags)
        elif isinstance(frames, str):
            frames = to_frames(read_wav(frames), t0, 0, flags)
        self._frames: list[Frame] = list(frames or [])
        self.gaps = gaps or {}
        self.closed = False
        self.pos = 0

    def append(self, pcm: bytes) -> None:
        last = self._frames[-1] if self._frames else None
        t = last.t + FRAME_MS / 1000.0 if last else 0.0
        self._frames += to_frames(pcm, t, last.seq + 1 if last else 0)

    def frames(self) -> Iterator[Frame]:
        skipped = 0
        while self.pos < len(self._frames) and not self.closed:
            f = self._frames[self.pos]
            self.pos += 1
            g = self.gaps.get(self.pos - 1, 0)
            if g:
                skipped += g
                f = Frame(f.seq + skipped, f.t + skipped * FRAME_MS / 1000.0, f.pcm, f.flags | 1)
            elif skipped:
                f = Frame(f.seq + skipped, f.t + skipped * FRAME_MS / 1000.0, f.pcm, f.flags)
            yield f

    def close(self) -> None:
        self.closed = True


class RecordingSink(RingSink):
    """Unbounded decision recorder for assertions."""

    def __init__(self):
        super().__init__(1)
        self.items: list[Decision] = []

    def emit(self, d: Decision) -> None:
        self.items.append(d)
        self.total += 1

    def recent(self, n: int = 10):
        return self.items[-n:]

    def find(self, utt_id: int):
        return [d for d in self.items if d.utt_id == utt_id]

    def last_ignored(self):
        for d in reversed(self.items):
            if d.verdict.value == "ignore":
                return d
        return None

    def verdicts(self) -> list[str]:
        return [d.verdict.value for d in self.items]

    def codes(self) -> list[tuple[str, ...]]:
        return [d.codes() for d in self.items]

    def clear(self) -> None:
        self.items.clear()


# -- fake ASR ----------------------------------------------------------
def make_transcript(text: str, lang: str = "en", *, avg_logprob: float = -0.3,
                    no_speech: float = 0.02, compression: float = 1.2, audio_s: float = 1.5,
                    lang_p: float = 0.97, decode_ms: int = 120, word_p: float = 0.9,
                    partial: bool = False, ok: bool = True, err: str = "") -> Transcript:
    words_txt = text.split()
    dur = max(0.05, audio_s)
    step = dur / max(1, len(words_txt))
    words = tuple(Word(i * step, (i + 1) * step, w, word_p) for i, w in enumerate(words_txt))
    segs = (Segment(0.0, dur, text, avg_logprob, no_speech, compression, words),) if text else ()
    return Transcript(text, lang, lang_p, segs, decode_ms, audio_s, partial, ok, err)


class FakeAsr:
    """Scripted recogniser. `script` is a list consumed in order, a dict keyed by
    utterance id, or a callable(utt)->str|Transcript. Items may be str,
    Transcript or Exception (raised). Unscripted utterances return empty text."""

    def __init__(self, script=None, *, audio_s_from_pcm: bool = True):
        self.script = script if script is not None else []
        self.calls: list[int] = []
        self._i = 0
        self._from_pcm = audio_s_from_pcm

    def _item(self, utt: Utterance):
        s = self.script
        if callable(s):
            return s(utt)
        if isinstance(s, dict):
            return s.get(utt.id, "")
        if self._i < len(s):
            self._i += 1
            return s[self._i - 1]
        return ""

    def transcribe(self, utt: Utterance) -> Transcript:
        self.calls.append(utt.id)
        it = self._item(utt)
        if isinstance(it, BaseException):
            raise it
        if isinstance(it, Transcript):
            return it
        return make_transcript(str(it), audio_s=utt.audio_s if self._from_pcm and utt.pcm else 1.5)


# -- builders ----------------------------------------------------------
def make_utterance(uid: int = 1, pcm: Optional[bytes] = None, *, t0: float = 0.0,
                   source: str = "auto", preroll_ms: int = 300, ctx: Optional[dict] = None,
                   feats: Optional[dict] = None, secs: float = 1.5, seed: int = 0,
                   truncated: bool = False, complete_p: Optional[float] = None) -> Utterance:
    if pcm is None:
        pcm = speech_like(secs, seed=seed)
    return Utterance(uid, t0, t0 + len(pcm) / BYTES_PER_SECOND, pcm, preroll_ms,
                     source, dict(ctx or {}), dict(feats or {}), truncated, complete_p)  # type: ignore[arg-type]


def make_evidence(utt: Optional[Utterance] = None, text: Optional[str] = None, *,
                  mode: Mode = Mode.ACTIVE, conv: Optional[ConvState] = None,
                  feats: Optional[dict] = None, lang: str = "en", **tr_kw) -> Evidence:
    utt = utt or make_utterance()
    tr = make_transcript(text, lang, audio_s=utt.audio_s, **tr_kw) if text is not None else None
    return Evidence(utt, tr, conv or ConvState(), mode, dict(feats or {}))


def make_ctx(cfg: Optional[Config] = None, clock: Optional[FakeClock] = None, **kw) -> Ctx:
    """Test context: FakeClock, RecordingSink, platform linux, no disk or threads."""
    from .core import Dirs
    cfg = cfg or Config()
    clock = clock or FakeClock()
    kw.setdefault("log", RecordingSink())
    kw.setdefault("platform", "linux")
    kw.setdefault("dirs", Dirs.under(__import__("pathlib").Path("/nonexistent/nimbus-test")))
    return Ctx.make(cfg, clock, **kw)


# -- real-model gating -------------------------------------------------
def model_tests_enabled() -> bool:
    import os
    return os.environ.get("NIMBUS_MODEL_TESTS") == "1"


def requires_models(fn):
    """unittest decorator for tests that need real models (the `model` marker)."""
    import unittest
    fn.model = True        # pytest-style marker attribute, harmless under unittest
    return unittest.skipUnless(model_tests_enabled(), "set NIMBUS_MODEL_TESTS=1")(fn)
