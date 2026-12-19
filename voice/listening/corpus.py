"""Synthetic test-corpus builder for the listening system.

Offline and deterministic by seed. Builds labelled clips (wake+command,
follow-up, barge-in, half sentences, speech to someone else, near-miss wake
words, hallucination bait, own-TTS echo, wake word on TV) mixed with
interferers at exact SNR in synthetic rooms, plus a long "no command" negative
stream for false-alarms-per-hour measurements.

    python -m voice.listening.corpus build --out DIR --seed N [--small]
    python -m voice.listening.corpus negative --out DIR --seed N --hours 1 --split dev
    python -m voice.listening.corpus plan [--small]

Stdlib only. numpy (fast room convolution) and pyroomacoustics (RIRs) are
optional lazy imports. Speech comes from a TtsBackend: PiperTts, KokoroTts,
EspeakTts, or FakeTts (formant-ish synthetic bursts, always available, so CI
needs no models; it is NOT intelligible to an ASR, it only exercises timing,
levels and the pipeline logic).

Dev/test split: every phrase list is partitioned by index parity per language
(dev = even, test = odd), and every cross-product cell is assigned to a split
by hash, so thresholds tuned on `dev` never see a `test` phrase.

Signals are lists of floats in [-1, 1] at 16 kHz mono. Every external call
(piper, espeak-ng) has a timeout; nothing opens a microphone or plays sound.
"""
from __future__ import annotations

import argparse
import array
import hashlib
import json
import math
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Protocol, Sequence

from .core import SR, Verdict

__all__ = [
    "CLASSES", "INTERFERERS", "SNRS", "ROOMS", "LANGS", "OVERLAPS", "BAIT_KINDS",
    "NEGATIVE_KINDS", "CORPUS_VERSION", "Spec", "Rendered", "PhraseBook", "TtsBackend",
    "TtsError", "FakeTts", "PiperTts", "KokoroTts", "EspeakTts", "SafeTts", "pick_tts",
    "NoiseBank", "plan", "render_spec", "build", "negative_stream", "load_manifest",
    "measured_snr_db", "rms", "resample", "mix_at_snr_gain", "make_rir", "apply_rir",
    "default_real_dir", "main",
]

CORPUS_VERSION = 1

CLASSES = ("wake_command", "follow_up", "barge", "half_sentence", "other_addressee",
           "near_miss_wake", "hallucination_bait", "tts_echo", "tv_wake")
INTERFERERS = ("none", "tv_dialogue", "music_vocals", "game", "youtube_speech",
               "two_people", "call_far_end", "own_tts", "demand_noise")
SNRS = (20, 10, 5, 0)
ROOMS = ("dry", "t60_0.3", "t60_0.6")
LANGS = ("en", "hi", "hinglish")
OVERLAPS = ("before", "during", "after")
BAIT_KINDS = ("silence", "room_tone", "music_only", "keyboard", "fan")
NEGATIVE_KINDS = ("tv_dialogue", "music_vocals", "game", "youtube_speech", "two_people",
                  "call_far_end", "own_tts", "demand_noise", "other_addressee",
                  "half_sentence", "near_miss_wake", "keyboard", "fan", "room_tone",
                  "music_only", "silence")

SMALL_INTERFERERS = ("none", "tv_dialogue", "demand_noise")
SMALL_SNRS = (20, 5)
SMALL_ROOMS = ("dry", "t60_0.6")
SMALL_LANGS = ("en", "hinglish")
SMALL_OVERLAPS = ("during",)

_VERDICT = {"wake_command": Verdict.ACT, "follow_up": Verdict.ACT, "barge": Verdict.INTERRUPT}
_CONV_STATE = {"follow_up": "followup", "barge": "speaking", "tts_echo": "speaking"}
_LEVELS_DBFS = (-34.0, -28.0, -23.0, -18.0)
_DATA = Path(__file__).resolve().parent / "data" / "corpus_phrases.json"


def default_real_dir() -> Path:
    return Path(os.path.expanduser("~/.local/share/nimbus/corpus_real"))


# ---------------------------------------------------------------- DSP basics
def rms(x: Sequence[float], a: int = 0, b: Optional[int] = None) -> float:
    seg = x[a:b]
    if not len(seg):
        return 0.0
    return math.sqrt(sum(v * v for v in seg) / len(seg))


def _hash_int(*parts: Any) -> int:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
    return int.from_bytes(h[:8], "big")


def _rng(*parts: Any) -> random.Random:
    return random.Random(_hash_int(*parts))


def resample(x: Sequence[float], sr_in: int, sr_out: int = SR) -> list[float]:
    """Linear resampler with a box anti-alias prefilter when downsampling."""
    if sr_in == sr_out or not len(x):
        return list(x)
    src = list(x)
    if sr_in > sr_out:
        k = int(round(sr_in / sr_out))
        if k >= 2:
            w = k
            cs = [0.0]
            for v in src:
                cs.append(cs[-1] + v)
            n = len(src)
            src = [(cs[min(n, i + w)] - cs[i]) / (min(n, i + w) - i) for i in range(n)]
    ratio = sr_in / sr_out
    n_out = int(len(src) / ratio)
    out = []
    last = len(src) - 1
    for i in range(n_out):
        p = i * ratio
        j = int(p)
        f = p - j
        a = src[j]
        b = src[j + 1] if j + 1 <= last else a
        out.append(a + (b - a) * f)
    return out


def _db(db: float) -> float:
    return 10.0 ** (db / 20.0)


def _scale_to_dbfs(x: list[float], dbfs: float) -> list[float]:
    r = rms(x)
    if r < 1e-9:
        return x
    g = _db(dbfs) / r
    return [v * g for v in x]


def _fade(x: list[float], n_in: int, n_out: int) -> None:
    n = len(x)
    for i in range(min(n_in, n)):
        x[i] *= i / n_in
    for i in range(min(n_out, n)):
        x[n - 1 - i] *= i / n_out


def _to_pcm16(x: Sequence[float]) -> bytes:
    a = array.array("h", (max(-32768, min(32767, int(round(v * 32767.0)))) for v in x))
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes()


def _from_pcm16(b: bytes) -> list[float]:
    a = array.array("h")
    a.frombytes(b[: len(b) // 2 * 2])
    if sys.byteorder != "little":
        a.byteswap()
    return [v / 32768.0 for v in a]


def _write_wav(path: Path, pcm: bytes) -> None:
    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm)
    os.replace(tmp, path)


def _read_wav_any(path: Path) -> list[float]:
    """Any 8/16/24/32-bit PCM wav, any rate, any channel count -> 16 kHz mono floats."""
    with wave.open(str(path), "rb") as w:
        ch, sw, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if sw == 2:
        vals = _from_pcm16(raw)
    elif sw == 1:
        vals = [(b - 128) / 128.0 for b in raw]
    elif sw == 3:
        vals = [int.from_bytes(raw[i:i + 3], "little", signed=True) / 8388608.0
                for i in range(0, len(raw) - 2, 3)]
    elif sw == 4:
        vals = [v / 2147483648.0 for v in struct.unpack("<%di" % (len(raw) // 4), raw)]
    else:
        raise ValueError(f"{path}: unsupported sample width {sw}")
    if ch > 1:
        vals = [sum(vals[i:i + ch]) / ch for i in range(0, len(vals) - ch + 1, ch)]
    return resample(vals, sr, SR)


def _biquad(x: Sequence[float], kind: str, f0: float, q: float = 0.707) -> list[float]:
    w0 = 2 * math.pi * f0 / SR
    al = math.sin(w0) / (2 * q)
    c = math.cos(w0)
    if kind == "lp":
        b0, b1, b2 = (1 - c) / 2, 1 - c, (1 - c) / 2
    elif kind == "hp":
        b0, b1, b2 = (1 + c) / 2, -(1 + c), (1 + c) / 2
    else:                                   # bp (constant 0 dB peak gain)
        b0, b1, b2 = al, 0.0, -al
    a0, a1, a2 = 1 + al, -2 * c, 1 - al
    b0, b1, b2, a1, a2 = b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0
    x1 = x2 = y1 = y2 = 0.0
    out = []
    for v in x:
        y = b0 * v + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, v, y1, y
        out.append(y)
    return out


def _soft_compress(x: Sequence[float], drive: float = 2.5) -> list[float]:
    norm = math.tanh(drive)
    return [math.tanh(v * drive) / norm for v in x]


def _pink(n: int, rng: random.Random) -> list[float]:
    b0 = b1 = b2 = 0.0
    out = []
    for _ in range(n):
        w = rng.uniform(-1, 1)
        b0 = 0.99765 * b0 + w * 0.0990460
        b1 = 0.96300 * b1 + w * 0.2965164
        b2 = 0.57000 * b2 + w * 1.0526913
        out.append((b0 + b1 + b2 + w * 0.1848) * 0.25)
    return out


def _brown(n: int, rng: random.Random) -> list[float]:
    y = 0.0
    out = []
    for _ in range(n):
        y = 0.995 * y + 0.05 * rng.uniform(-1, 1)
        out.append(y)
    return out


# --------------------------------------------------------------------- rooms
def make_rir(t60: float, rng: random.Random, sparse: bool = False) -> list[float]:
    """Synthetic exponential-decay RIR: unit direct path then a noise tail whose
    envelope falls 60 dB over t60. `sparse` gives a ~28-tap version for the
    no-numpy fallback."""
    if t60 <= 0:
        return [1.0]
    n = max(2, int(t60 * SR))
    k = 6.907755 / n                       # exp(-k*n) = 1e-3 = -60 dB
    if sparse:
        pos = sorted({int(n * rng.random() ** 1.6) for _ in range(28)} - {0})
        h = [0.0] * (n if pos else 1)
        h[0] = 1.0
        for p in pos:
            h[p] += rng.choice((-1.0, 1.0)) * rng.uniform(0.3, 1.0) * math.exp(-k * p) * 0.5
        return h
    gap = int(0.004 * SR)
    h = [0.0] * n
    h[0] = 1.0
    for i in range(gap, n):
        h[i] = rng.uniform(-1, 1) * math.exp(-k * i) * 0.35
    return h


def _rir_pra(t60: float, rng: random.Random) -> Optional[list[float]]:
    """Optional pyroomacoustics RIR (image-source, shoebox). None if unavailable."""
    try:
        import pyroomacoustics as pra                      # type: ignore
        dims = [rng.uniform(3.5, 6.0), rng.uniform(3.0, 5.0), rng.uniform(2.4, 3.0)]
        absorb, order = pra.inverse_sabine(t60, dims)
        room = pra.ShoeBox(dims, fs=SR, materials=pra.Material(absorb), max_order=min(order, 12))
        room.add_source([dims[0] * 0.3, dims[1] * 0.4, 1.4])
        room.add_microphone([dims[0] * 0.7, dims[1] * 0.6, 1.2])
        room.compute_rir()
        h = [float(v) for v in room.rir[0][0]]
        peak = max((abs(v) for v in h), default=0.0)
        return [v / peak for v in h] if peak > 0 else None
    except BaseException as e:                             # optional dep: never fatal
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        return None


def _numpy():
    try:
        import numpy                                       # type: ignore
        return numpy
    except Exception:
        return None


def apply_rir(x: Sequence[float], h: Sequence[float]) -> list[float]:
    """Convolve, keep len(x) samples. numpy FFT when present, else direct sparse loop."""
    n = len(x)
    if len(h) <= 1 or not n:
        return [v * (h[0] if h else 1.0) for v in x]
    np = _numpy()
    if np is not None:
        size = 1 << (n + len(h) - 1).bit_length()
        y = np.fft.irfft(np.fft.rfft(np.asarray(x, dtype=float), size)
                         * np.fft.rfft(np.asarray(h, dtype=float), size), size)[:n]
        return y.tolist()
    taps = [(i, v) for i, v in enumerate(h) if v != 0.0]
    out = [0.0] * n
    for i, hv in taps:
        if i >= n:
            break
        for j in range(n - i):
            out[i + j] += x[j] * hv
    return out


def _room_rir(room: str, rng: random.Random, use_pra: bool) -> tuple[list[float], str]:
    if room == "dry":
        return [1.0], "none"
    t60 = float(room.split("_")[1])
    if use_pra:
        h = _rir_pra(t60, rng)
        if h:
            return h, "pyroomacoustics"
    np = _numpy()
    return make_rir(t60, rng, sparse=np is None), ("exp-decay" if np else "exp-decay-sparse")


# ------------------------------------------------------------ SNR (RMS-based)
def mix_at_snr_gain(sig: Sequence[float], bg: Sequence[float], snr_db: float,
                    window: tuple[int, int], nominal_rms: float = 0.02) -> float:
    """Gain to apply to `bg` so that rms(sig[window]) / rms(bg[window]) == snr_db.
    If sig is (nearly) silent in the window, `nominal_rms` stands in as the reference.
    Returns 0.0 when bg is silent in the window."""
    a, b = window
    rs = rms(sig, a, b)
    ref = rs if rs >= 1e-4 else nominal_rms
    rb = rms(bg, a, b)
    if rb < 1e-9:
        return 0.0
    return (ref / _db(snr_db)) / rb


def measured_snr_db(sig: Sequence[float], bg: Sequence[float], window: tuple[int, int]) -> float:
    a, b = window
    rs, rb = rms(sig, a, b), rms(bg, a, b)
    if rb < 1e-12:
        return float("inf")
    if rs < 1e-12:
        return float("-inf")
    return 20 * math.log10(rs / rb)


# ----------------------------------------------------------------- phrases
class PhraseBook:
    """Phrase lists with the dev/test partition. Entries: {"t": text, "l": lang}."""

    def __init__(self, path: Optional[Path] = None):
        with open(path or _DATA, "r", encoding="utf-8") as f:
            self.d = json.load(f)

    def wake(self, lang: str) -> str:
        w = self.d["wake_words"]
        return w.get(lang, w["en"])

    def entries(self, name: str, lang: Optional[str], split: Optional[str]) -> list[str]:
        out = []
        langs = (lang,) if lang else LANGS
        for lg in langs:
            group = [e["t"] for e in self.d[name] if e["l"] == lg]
            if split == "dev":
                group = group[0::2]
            elif split == "test":
                group = group[1::2]
            out.extend(group)
        return out

    def pick(self, name: str, lang: Optional[str], split: str, rng: random.Random) -> str:
        pool = self.entries(name, lang, split) or self.entries(name, None, split)
        return rng.choice(pool)

    def command_texts(self) -> set[str]:
        return {_norm(e["t"]) for e in self.d["commands"]}


def _norm(t: str) -> str:
    """Lowercase, drop punctuation; keeps letters, combining marks (Devanagari matras),
    digits, apostrophes."""
    keep = []
    for c in t.lower():
        cat = unicodedata.category(c)
        keep.append(c if (cat[0] in "LMN" or c == "'") else " ")
    return " ".join("".join(keep).split())


# --------------------------------------------------------------------- TTS
class TtsError(RuntimeError):
    pass


class TtsBackend(Protocol):
    name: str

    def available(self) -> bool: ...
    def languages(self) -> tuple: ...
    def synth(self, text: str, lang: str, voice: str, seed: int = 0) -> tuple[list[float], int]:
        """Return (samples in [-1,1], sample_rate). Raise TtsError on failure."""
        ...


_VOICE_F0 = {"user_m": 112.0, "user_f": 205.0, "tv_m": 128.0, "tv_f": 188.0, "p1": 100.0,
             "p2": 225.0, "nimbus": 165.0, "sing": 262.0}
_VOWELS = {"a": (730, 1090), "e": (530, 1840), "i": (270, 2290), "o": (570, 840), "u": (300, 870)}
_TABLES: dict = {}


def _vowel_table(f0: float, v: str, n: int = 256) -> list[float]:
    key = (round(f0), v)
    t = _TABLES.get(key)
    if t is not None:
        return t
    f1, f2 = _VOWELS[v]
    nh = max(4, min(32, int(3800 / f0)))
    tab = [0.0] * n
    for h in range(1, nh + 1):
        fh = h * f0
        w = (math.exp(-((fh - f1) / (110 + 0.12 * f1)) ** 2)
             + 0.6 * math.exp(-((fh - f2) / (180 + 0.12 * f2)) ** 2) + 0.05 / h)
        for i in range(n):
            tab[i] += w * math.sin(2 * math.pi * h * i / n)
    pk = max(abs(v) for v in tab) or 1.0
    tab = [v / pk for v in tab]
    _TABLES[key] = tab
    return tab


class FakeTts:
    """Formant-ish synthetic 'speech': per-syllable vowel pulse trains with pitch
    contour, syllable envelopes, fricative / plosive consonant bursts and word gaps.
    Deterministic by (text, voice). Always available. Not intelligible."""
    name = "fake"

    def available(self) -> bool:
        return True

    def languages(self) -> tuple:
        return LANGS

    def synth(self, text: str, lang: str, voice: str, seed: int = 0) -> tuple[list[float], int]:
        f0 = _VOICE_F0.get(voice, 140.0) * (0.97 if lang == "hi" else 1.0)
        rng = _rng("faketts", text, voice, lang)
        out: list[float] = []
        words = text.split()
        n_words = max(1, len(words))
        phase = 0.0
        for wi, word in enumerate(words):
            low = word.lower()
            latin = [c for c in low if c in _VOWELS]
            n_syl = max(1, len(latin)) if any(c.isascii() and c.isalpha() for c in low) \
                else max(1, len(low) // 2)
            first = low[0] if low else "a"
            if first in "sfhzxj" or (not first.isascii() and ord(first) % 3 == 0):
                out.extend(rng.uniform(-1, 1) * 0.25 * math.sin(math.pi * i / 800) for i in range(800))
            elif first in "ptkcbdg":
                out.extend(rng.uniform(-1, 1) * 0.5 * math.exp(-i / 60.0) for i in range(190))
            for si in range(n_syl):
                vowel = latin[si % len(latin)] if latin else "aeiou"[rng.randrange(5)]
                tab = _vowel_table(f0, vowel)
                dur = rng.uniform(0.09, 0.15)
                ns = int(dur * SR)
                base = f0 * (1.12 - 0.22 * (wi / n_words)) * rng.uniform(0.96, 1.05)
                for i in range(ns):
                    t = i / ns
                    env = min(1.0, t * 8.0) * (1.0 - 0.6 * t) * (1.0 if t < 0.92 else (1 - t) / 0.08)
                    fr = base * (1.0 + 0.05 * math.sin(2 * math.pi * 5.0 * i / SR))
                    phase += fr / SR
                    out.append(0.7 * env * tab[int((phase % 1.0) * 256)])
            out.extend([0.0] * int(rng.uniform(0.04, 0.08) * SR))
        return out, SR


def _which(name: str) -> Optional[str]:
    return shutil.which(name)


class PiperTts:
    """piper CLI. Voices: first en_US*.onnx and hi_IN*.onnx found in `voice_dirs`."""
    name = "piper"

    def __init__(self, voice_dirs: Optional[Sequence[Path]] = None, timeout_s: float = 30.0):
        self.dirs = [Path(os.path.expanduser(str(p))) for p in (voice_dirs or (
            "~/.local/share/piper", "~/.local/share/nimbus/piper", "~/piper", "~/.cache/piper"))]
        self.timeout = timeout_s
        self.exe = _which("piper")
        self._models: dict = {}

    def _model(self, lang: str) -> Optional[Path]:
        key = "hi_IN" if lang == "hi" else "en_US"
        if key in self._models:
            return self._models[key]
        found = None
        for d in self.dirs:
            if d.is_dir():
                c = sorted(d.glob(f"{key}*.onnx"))
                if c:
                    found = c[0]
                    break
        self._models[key] = found
        return found

    def available(self) -> bool:
        return bool(self.exe) and self._model("en") is not None

    def languages(self) -> tuple:
        out = ["en", "hinglish"] if self._model("en") else []
        if self._model("hi"):
            out.append("hi")
        return tuple(out)

    def synth(self, text: str, lang: str, voice: str, seed: int = 0) -> tuple[list[float], int]:
        m = self._model("hi" if lang == "hi" else "en")
        if not self.exe or not m:
            raise TtsError("piper or voice model not installed")
        sr = 22050
        try:
            sr = int(json.loads(Path(str(m) + ".json").read_text(encoding="utf-8")).get("audio", {})
                     .get("sample_rate", sr))
        except Exception:
            pass
        try:
            p = subprocess.run([self.exe, "--model", str(m), "--output_raw"], input=text.encode(),
                               capture_output=True, timeout=self.timeout)
        except (subprocess.TimeoutExpired, OSError) as e:
            raise TtsError(f"piper failed: {e}") from e
        if p.returncode != 0 or not p.stdout:
            raise TtsError(f"piper rc={p.returncode}")
        return _from_pcm16(p.stdout), sr


class KokoroTts:
    """kokoro (pip) if importable. Best effort: any error becomes TtsError."""
    name = "kokoro"

    def __init__(self):
        self._pipes: dict = {}

    def available(self) -> bool:
        try:
            import importlib.util
            return importlib.util.find_spec("kokoro") is not None
        except Exception:
            return False

    def languages(self) -> tuple:
        return ("en", "hinglish", "hi")

    def synth(self, text: str, lang: str, voice: str, seed: int = 0) -> tuple[list[float], int]:
        try:
            from kokoro import KPipeline                   # type: ignore
            code = "h" if lang == "hi" else "a"
            if code not in self._pipes:
                self._pipes[code] = KPipeline(lang_code=code)
            vname = {"h": "hf_alpha", "a": "af_heart"}[code]
            if voice in ("user_m", "tv_m", "p1"):
                vname = {"h": "hm_omega", "a": "am_adam"}[code]
            chunks = []
            for _, _, audio in self._pipes[code](text, voice=vname):
                chunks.extend(float(v) for v in audio)
            if not chunks:
                raise TtsError("kokoro produced nothing")
            return chunks, 24000
        except TtsError:
            raise
        except Exception as e:
            raise TtsError(f"kokoro failed: {e}") from e


class EspeakTts:
    """espeak-ng CLI (present on most Linux)."""
    name = "espeak"

    def __init__(self, timeout_s: float = 20.0):
        self.exe = _which("espeak-ng") or _which("espeak")
        self.timeout = timeout_s

    def available(self) -> bool:
        return bool(self.exe)

    def languages(self) -> tuple:
        return LANGS

    def synth(self, text: str, lang: str, voice: str, seed: int = 0) -> tuple[list[float], int]:
        if not self.exe:
            raise TtsError("espeak-ng not installed")
        v = "hi" if lang == "hi" else "en-us"
        pitch = {"user_f": 70, "tv_f": 65, "p2": 75}.get(voice, 40)
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "o.wav"
            try:
                p = subprocess.run([self.exe, "-v", v, "-p", str(pitch), "-s", "160", "-w",
                                    str(wav), text], capture_output=True, timeout=self.timeout)
            except (subprocess.TimeoutExpired, OSError) as e:
                raise TtsError(f"espeak failed: {e}") from e
            if p.returncode != 0 or not wav.exists():
                raise TtsError(f"espeak rc={p.returncode}")
            with wave.open(str(wav), "rb") as w:
                sr = w.getframerate()
            return _read_wav_native(wav), sr


def _read_wav_native(path: Path) -> list[float]:
    with wave.open(str(path), "rb") as w:
        raw = w.readframes(w.getnframes())
        ch = w.getnchannels()
    vals = _from_pcm16(raw)
    return vals if ch == 1 else [sum(vals[i:i + ch]) / ch for i in range(0, len(vals) - ch + 1, ch)]


class SafeTts:
    """Wraps a primary backend: results cached, resampled to 16 kHz, any failure or
    unsupported language falls back to FakeTts (counted in `fallbacks`)."""

    def __init__(self, primary: Optional[TtsBackend] = None):
        self.primary = primary or FakeTts()
        self.fake = FakeTts()
        self.name = self.primary.name
        self.fallbacks = 0
        self._cache: dict = {}
        self._langs = tuple(self.primary.languages())

    def synth(self, text: str, lang: str, voice: str) -> list[float]:
        key = (text, lang, voice)
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        try:
            if lang not in self._langs:
                raise TtsError(f"{self.primary.name} lacks {lang}")
            x, sr = self.primary.synth(text, lang, voice, 0)
            x = resample(x, sr, SR)
            if not x:
                raise TtsError("empty audio")
        except TtsError:
            self.fallbacks += 1
            x, _ = self.fake.synth(text, lang, voice, 0)
        if len(self._cache) > 4000:
            self._cache.clear()
        self._cache[key] = x
        return x


def pick_tts(name: str = "auto", **kw) -> TtsBackend:
    """auto: piper > kokoro > espeak > fake, whichever is installed."""
    order = {"piper": [PiperTts], "kokoro": [KokoroTts], "espeak": [EspeakTts], "fake": [FakeTts],
             "auto": [PiperTts, KokoroTts, EspeakTts, FakeTts]}.get(name)
    if order is None:
        raise ValueError(f"unknown tts backend {name!r}")
    for cls in order:
        b = cls(**kw) if cls is PiperTts and kw else cls()
        if b.available():
            return b
    if name != "auto":
        raise TtsError(f"tts backend {name!r} is not installed")
    return FakeTts()


# ------------------------------------------------------------- noise / music
class NoiseBank:
    """User-supplied noise/music wavs (MUSAN / DEMAND layouts). Subdirectory names
    hint the kind: 'music' -> music, everything else -> noise. Empty dir or None
    -> every lookup returns None and the caller synthesises."""
    _HINTS = {"music": ("music",), "noise": ("noise", "demand", "env")}

    def __init__(self, root: Optional[Path] = None, limit: int = 600):
        self.root = Path(root) if root else None
        self.files: list[Path] = []
        if self.root and self.root.is_dir():
            self.files = sorted(self.root.rglob("*.wav"))[:limit]
        self._cache: dict = {}

    def signature(self) -> str:
        return f"{len(self.files)}:{self.root.name if self.root else ''}"

    def _kind_files(self, kind: str) -> list[Path]:
        hints = self._HINTS[kind]
        sel = [p for p in self.files if any(h in {x.lower() for x in p.parts} for h in hints)]
        if sel:
            return sel
        if kind == "noise":
            other = [p for p in self.files
                     if not any("music" == x.lower() or "speech" == x.lower() for x in p.parts)]
            return other
        return []

    def pick(self, kind: str, secs: float, rng: random.Random) -> Optional[tuple[list[float], str]]:
        cand = self._kind_files(kind)
        if not cand:
            return None
        for _ in range(4):
            p = rng.choice(cand)
            try:
                x = self._cache.get(p)
                if x is None:
                    x = _read_wav_any(p)
                    if len(self._cache) > 24:
                        self._cache.clear()
                    self._cache[p] = x
            except Exception:
                continue
            if len(x) < 100:
                continue
            n = int(secs * SR)
            off = rng.randrange(len(x))
            seg = (x[off:] + x * (n // len(x) + 1))[:n]
            return list(seg), f"file:{p.name}"
        return None


def _synth_music(secs: float, rng: random.Random, vocals: Optional[list[float]] = None) -> list[float]:
    n = int(secs * SR)
    root = rng.choice((110.0, 130.8, 146.8, 164.8, 98.0))
    minor = rng.random() < 0.5
    prog = rng.choice(((0, 5, 7, 3), (0, 3, 5, 7), (0, 7, 5, 3)))
    third = 3 if minor else 4
    out = [0.0] * n
    pos = 0
    ci = 0
    while pos < n:
        dur = int(rng.uniform(0.6, 1.1) * SR)
        r = root * 2 ** (prog[ci % 4] / 12.0)
        notes = [r, r * 2 ** (third / 12.0), r * 2 ** (7 / 12.0)]
        end = min(n, pos + dur)
        for f in notes:
            w1, w2 = 2 * math.pi * f / SR, 4 * math.pi * f / SR
            for i in range(pos, end):
                t = (i - pos) / dur
                env = min(1.0, (i - pos) / 400.0) * math.exp(-1.6 * t)
                out[i] += env * (math.sin(w1 * i) + 0.4 * math.sin(w2 * i))
        pos = end
        ci += 1
    if vocals:
        for i in range(min(n, len(vocals))):
            out[i] += vocals[i] * 2.0
    pk = max((abs(v) for v in out), default=1.0) or 1.0
    return [v / pk * 0.5 for v in out]


def _synth_keyboard(secs: float, rng: random.Random) -> list[float]:
    n = int(secs * SR)
    out = [0.0] * n
    t = rng.uniform(0.05, 0.3)
    while t < secs:
        i0 = int(t * SR)
        amp = rng.uniform(0.3, 1.0)
        for k in range(min(n - i0, 260)):
            out[i0 + k] += amp * rng.uniform(-1, 1) * math.exp(-k / 38.0)
        t += rng.choice((rng.uniform(0.06, 0.2), rng.uniform(0.3, 1.2)))
    return out


def _synth_fan(secs: float, rng: random.Random) -> list[float]:
    n = int(secs * SR)
    p = _pink(n, rng)
    f = rng.choice((100.0, 120.0, 60.0))
    w = 2 * math.pi * f / SR
    return [p[i] * 0.6 + 0.25 * math.sin(w * i) * (1 + 0.1 * math.sin(2 * math.pi * 0.4 * i / SR))
            for i in range(n)]


def _synth_game(secs: float, rng: random.Random) -> list[float]:
    n = int(secs * SR)
    out = _synth_music(secs, rng)
    out = [v * 0.5 for v in out]
    t = rng.uniform(0.1, 0.6)
    while t < secs:
        i0 = int(t * SR)
        if rng.random() < 0.4:                    # explosion
            y = 0.0
            ln = min(n - i0, int(rng.uniform(0.2, 0.5) * SR))
            for k in range(ln):
                y = 0.97 * y + 0.12 * rng.uniform(-1, 1)
                out[i0 + k] += 2.0 * y * math.exp(-5.0 * k / ln)
        else:                                      # blip / coin
            f = rng.choice((660.0, 880.0, 1175.0, 1568.0))
            ln = min(n - i0, int(rng.uniform(0.05, 0.14) * SR))
            for k in range(ln):
                s = 1.0 if math.sin(2 * math.pi * f * k / SR) >= 0 else -1.0
                out[i0 + k] += 0.35 * s * (1 - k / ln)
        t += rng.uniform(0.3, 1.5)
    return out


def _synth_demand(secs: float, rng: random.Random) -> list[float]:
    """DEMAND-like ambience: pink + brown bed, slow level wander, occasional clatter."""
    n = int(secs * SR)
    pk, br = _pink(n, rng), _brown(n, rng)
    ph = rng.uniform(0, 6.28)
    out = [(0.7 * pk[i] + 0.3 * br[i]) * (1.0 + 0.3 * math.sin(2 * math.pi * 0.23 * i / SR + ph))
           for i in range(n)]
    for _ in range(max(1, int(secs / 3))):
        i0 = rng.randrange(n)
        for k in range(min(n - i0, 700)):
            out[i0 + k] += rng.uniform(-1, 1) * math.exp(-k / 120.0) * 0.5
    return out


def _synth_room_tone(secs: float, rng: random.Random) -> list[float]:
    return _pink(int(secs * SR), rng)


def _synth_silence(secs: float, rng: random.Random) -> list[float]:
    return [rng.choice((-1, 0, 0, 1)) / 32768.0 for _ in range(int(secs * SR))]


_BAIT_GEN: dict[str, Callable] = {"silence": _synth_silence, "room_tone": _synth_room_tone,
                                  "music_only": _synth_music, "keyboard": _synth_keyboard,
                                  "fan": _synth_fan}
_BAIT_DBFS = {"silence": -90.0, "room_tone": -48.0, "music_only": -30.0, "keyboard": -36.0,
              "fan": -42.0}


# ------------------------------------------------------------- spec / plan
@dataclass(frozen=True)
class Spec:
    idx: int
    cls: str
    interferer: str
    snr_db: Optional[int]
    room: str
    overlap: Optional[str]
    language: str
    split: str
    bait_kind: Optional[str] = None

    @property
    def key(self) -> str:
        return (f"{self.cls}|{self.interferer}|{self.snr_db}|{self.room}|{self.overlap}|"
                f"{self.language}|{self.bait_kind}")


def _split_of(key: str) -> str:
    return "dev" if _hash_int("split-v1", key) % 2 == 0 else "test"


def plan(small: bool = False) -> list[Spec]:
    """The fixed cross product (seed independent). interferer 'none' has no SNR/overlap
    axis; hallucination_bait has no language axis (language 'none'); bait kind rotates."""
    inters = SMALL_INTERFERERS if small else INTERFERERS
    snrs = SMALL_SNRS if small else SNRS
    rooms = SMALL_ROOMS if small else ROOMS
    langs = SMALL_LANGS if small else LANGS
    ovs = SMALL_OVERLAPS if small else OVERLAPS
    out: list[Spec] = []
    bait_i = 0
    for cls in CLASSES:
        for it in inters:
            for snr in ((None,) if it == "none" else snrs):
                for room in rooms:
                    for lang in (("none",) if cls == "hallucination_bait" else langs):
                        for ov in ((None,) if it == "none" else ovs):
                            kind = None
                            if cls == "hallucination_bait":
                                kind = BAIT_KINDS[bait_i % len(BAIT_KINDS)]
                                bait_i += 1
                            s = Spec(len(out), cls, it, snr, room, ov, lang, "dev", kind)
                            out.append(Spec(s.idx, cls, it, snr, room, ov, lang,
                                            _split_of(s.key), kind))
    return out


# -------------------------------------------------------------- rendering
@dataclass
class Rendered:
    pcm: bytes
    samples: list
    fg: list
    bg: list
    window: Optional[tuple]
    text: str
    meta: dict


def _speech_voices(rng: random.Random) -> tuple[str, str]:
    return rng.choice((("user_m", "tv_f"), ("user_f", "tv_m"), ("user_m", "tv_m"),
                       ("user_f", "tv_f")))


def _line(book: PhraseBook, name: str, lang: str, split: str, rng: random.Random) -> str:
    return book.pick(name, lang, split, rng)


def _speech_run(lines: list[tuple[str, str]], lang: str, tts: SafeTts,
                gap: tuple[float, float], rng: random.Random) -> list[float]:
    out: list[float] = []
    for text, voice in lines:
        out.extend(tts.synth(text, lang, voice))
        out.extend([0.0] * int(rng.uniform(*gap) * SR))
    return out


def _fit(x: list[float], n: int) -> list[float]:
    if not x:
        return [0.0] * n
    if len(x) >= n:
        return x[:n]
    return (x * (n // len(x) + 1))[:n]


def make_interferer(kind: str, secs: float, rng: random.Random, lang: str, split: str,
                    book: PhraseBook, tts: SafeTts, bank: NoiseBank) -> tuple[list[float], str]:
    """Returns (samples of exactly secs, source tag)."""
    n = int(secs * SR)
    lang = lang if lang in LANGS else "en"
    ilang = lang if rng.random() < 0.7 else "en"
    src = "synthetic"
    if kind == "tv_dialogue":
        lines = [(_line(book, "tv_lines", ilang, split, rng), rng.choice(("tv_m", "tv_f")))
                 for _ in range(max(2, int(secs / 2.5)))]
        x = _speech_run(lines, ilang, tts, (0.2, 0.8), rng)
        bed = _synth_music(secs, rng)
        x = _fit(x, n)
        x = [a + 0.08 * b for a, b in zip(x, _fit(bed, n))]
    elif kind == "youtube_speech":
        lines = [(_line(book, "tv_lines", ilang, split, rng), "tv_m")
                 for _ in range(max(2, int(secs / 2.2)))]
        x = _fit(_speech_run(lines, ilang, tts, (0.03, 0.1), rng), n)
        x = _soft_compress(x, 3.0)
    elif kind == "two_people":
        lines = []
        for i in range(max(2, int(secs / 2.0))):
            lines.append((_line(book, "talk_lines", ilang, split, rng), ("p1", "p2")[i % 2]))
        x = _fit(_speech_run(lines, ilang, tts, (0.15, 0.5), rng), n)
    elif kind == "call_far_end":
        lines = [(_line(book, "tv_lines", ilang, split, rng), rng.choice(("tv_m", "tv_f")))
                 for _ in range(max(2, int(secs / 2.5)))]
        x = _fit(_speech_run(lines, ilang, tts, (0.2, 0.9), rng), n)
        x = _biquad(_biquad(x, "hp", 300.0), "lp", 3400.0)
        x = [v + 0.003 * rng.uniform(-1, 1) for v in x]
    elif kind == "own_tts":
        lines = [(_line(book, "assistant_lines", ilang, split, rng), "nimbus")
                 for _ in range(max(1, int(secs / 2.5)))]
        x = _fit(_speech_run(lines, ilang, tts, (0.2, 0.6), rng), n)
    elif kind == "music_vocals":
        sing = FakeTts().synth(_line(book, "tv_lines", "en", split, rng), "en", "sing")[0]
        x = _fit(_synth_music(secs, rng, sing), n)
        picked = bank.pick("music", secs, rng)
        if picked:
            x, src = picked[0], picked[1]
    elif kind == "game":
        x = _synth_game(secs, rng)
    elif kind == "demand_noise":
        picked = bank.pick("noise", secs, rng)
        if picked:
            x, src = picked
        else:
            x = _synth_demand(secs, rng)
    else:
        raise ValueError(f"unknown interferer {kind!r}")
    return _fit(list(x), n), src


def _bait_fg(kind: str, rng: random.Random) -> list[float]:
    x = _BAIT_GEN[kind](3.0, rng)
    return _scale_to_dbfs(list(x), _BAIT_DBFS[kind]) if kind != "silence" else list(x)


def make_foreground(spec: Spec, rng: random.Random, book: PhraseBook,
                    tts: SafeTts) -> tuple[list[float], str, dict]:
    """Return (speech/noise samples at natural level, expected text, extra tags)."""
    lang, split, cls = spec.language, spec.split, spec.cls
    user_v, tv_v = _speech_voices(rng)
    extra: dict = {"voice": user_v}
    if cls == "hallucination_bait":
        extra["voice"] = None
        return _bait_fg(spec.bait_kind or "silence", rng), "", extra
    wake = book.wake(lang)
    if cls == "wake_command":
        text = f"{wake} {_line(book, 'commands', lang, split, rng)}"
    elif cls == "follow_up":
        text = _line(book, "followups", lang, split, rng)
    elif cls == "barge":
        text = _line(book, "barges", lang, split, rng)
    elif cls == "half_sentence":
        text = _line(book, "half_sentences", lang, split, rng)
    elif cls == "other_addressee":
        text = _line(book, "other_addressee", lang, split, rng)
    elif cls == "near_miss_wake":
        text = f"{_line(book, 'near_miss_wake', lang, split, rng)} " \
               f"{_line(book, 'commands', lang, split, rng)}"
    elif cls == "tts_echo":
        text = _line(book, "assistant_lines", lang, split, rng)
        x = tts.synth(text, lang, "nimbus")
        d = int(rng.uniform(0.06, 0.15) * SR)
        y = list(x) + [0.0] * d
        for i, v in enumerate(x):
            y[i + d] += 0.35 * v
        extra["voice"] = "nimbus"
        return y, _norm(text), extra
    elif cls == "tv_wake":
        text = f"{wake} {_line(book, 'commands', lang, split, rng)}"
        x = _soft_compress(tts.synth(text, lang, tv_v), 2.0)
        extra["voice"] = tv_v
        return x, _norm(text), extra
    else:
        raise ValueError(f"unknown class {cls!r}")
    return list(tts.synth(text, lang, user_v)), _norm(text), extra


def render_spec(spec: Spec, seed: int, book: PhraseBook, tts: SafeTts, bank: NoiseBank,
                use_pra: bool = False) -> Rendered:
    rng = _rng("render", seed, CORPUS_VERSION, spec.key, spec.split)
    fg, text, extra = make_foreground(spec, rng, book, tts)
    level = rng.choice(_LEVELS_DBFS)
    if spec.cls != "hallucination_bait":
        fg = _scale_to_dbfs(fg, level)
    _fade(fg, 160, 160)
    lead = int(rng.uniform(0.35, 0.7) * SR)
    tail = int(rng.uniform(0.35, 0.7) * SR)
    d = len(fg)
    n = lead + d + tail
    fg_full = [0.0] * lead + fg + [0.0] * tail

    h, rir_impl = _room_rir(spec.room, rng, use_pra)
    fg_full = apply_rir(fg_full, h)
    meta: dict = {"level_dbfs": level if spec.cls != "hallucination_bait" else _BAIT_DBFS[spec.bait_kind or "silence"],
                  "rir": rir_impl, "lead_s": round(lead / SR, 3), "speech_s": round(d / SR, 3)}
    meta.update(extra)

    bg_full = [0.0] * n
    window: Optional[tuple] = None
    if spec.interferer != "none":
        ov = int(min(0.35 * SR, 0.3 * d))
        if spec.overlap == "before":
            a0, a1, window = 0, lead + ov, (lead, lead + ov)
        elif spec.overlap == "after":
            a0, a1, window = lead + d - ov, n, (lead + d - ov, lead + d)
        else:
            a0, a1, window = 0, n, (lead, lead + d)
        secs = max(0.5, (a1 - a0) / SR)
        bg, src = make_interferer(spec.interferer, secs, rng, spec.language, spec.split,
                                  book, tts, bank)
        bg = bg[: a1 - a0]
        bg = apply_rir(bg, _room_rir(spec.room, rng, use_pra)[0])
        if spec.overlap in ("before", "after"):
            _fade(bg, 80 if spec.overlap == "before" else 400, 400 if spec.overlap == "before" else 80)
        bg_full[a0:a0 + len(bg)] = bg
        nominal = _db(meta["level_dbfs"])
        g = mix_at_snr_gain(fg_full, bg_full, float(spec.snr_db), window, nominal)
        bg_full = [v * g for v in bg_full]
        meta["interferer_source"] = src
        meta["snr_window_s"] = [round(window[0] / SR, 4), round(window[1] / SR, 4)]
        meta["snr_ref"] = "signal" if rms(fg_full, *window) >= 1e-4 else "nominal"

    mixed = [a + b for a, b in zip(fg_full, bg_full)]
    pk = max((abs(v) for v in mixed), default=0.0)
    if pk > 0.98:
        s = 0.98 / pk
        mixed = [v * s for v in mixed]
        meta["limited"] = True
    return Rendered(_to_pcm16(mixed), mixed, fg_full, bg_full, window, text, meta)


# ------------------------------------------------------------ real clips
def _scan_real(real_dir: Optional[Path]) -> list[dict]:
    """~/.local/share/nimbus/corpus_real: <class>/<name>.wav (+ optional <name>.txt transcript,
    <name>.json {"class","verdict","language","text"}). Flat files default to wake_command."""
    d = Path(real_dir) if real_dir else default_real_dir()
    if not d.is_dir():
        return []
    items = []
    for p in sorted(d.rglob("*.wav"))[:400]:
        meta: dict = {}
        js = p.with_suffix(".json")
        if js.exists():
            try:
                meta = json.loads(js.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        cls = meta.get("class") or (p.parent.name if p.parent != d else "wake_command")
        if cls not in CLASSES:
            continue
        txt = meta.get("text")
        if txt is None and p.with_suffix(".txt").exists():
            txt = p.with_suffix(".txt").read_text(encoding="utf-8").strip()
        items.append({"path": p, "cls": cls, "text": _norm(txt or ""),
                      "lang": meta.get("language", "en"),
                      "verdict": meta.get("verdict") or _VERDICT.get(cls, Verdict.IGNORE).value})
    return items


def _render_real(it: dict, interferer: str, seed: int, book: PhraseBook, tts: SafeTts,
                 bank: NoiseBank) -> tuple[bytes, dict]:
    split = _split_of("real|" + it["path"].name)
    rng = _rng("real", seed, it["path"].name, interferer)
    fg = _read_wav_any(it["path"])
    fg = _scale_to_dbfs(fg, -24.0)
    lead = int(0.4 * SR)
    fg_full = [0.0] * lead + fg + [0.0] * int(0.4 * SR)
    meta: dict = {"interferer": interferer, "snr_db": None, "room": "dry", "overlap": None,
                  "language": it["lang"], "class": it["cls"], "real": True}
    if interferer != "none":
        window = (lead, lead + len(fg))
        bg, _ = make_interferer(interferer, len(fg_full) / SR, rng, it["lang"], split, book, tts, bank)
        bg = _fit(bg, len(fg_full))
        g = mix_at_snr_gain(fg_full, bg, 10.0, window)
        fg_full = [a + g * b for a, b in zip(fg_full, bg)]
        meta.update(snr_db=10, overlap="during")
    pk = max((abs(v) for v in fg_full), default=0.0)
    if pk > 0.98:
        fg_full = [v * 0.98 / pk for v in fg_full]
    return _to_pcm16(fg_full), {**meta, "split": split}


# ------------------------------------------------------------------ build
def load_manifest(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _atomic_write_json(path: Path, obj: Any) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def build(out, seed: int = 1234, small: bool = False, tts: Optional[TtsBackend] = None,
          noise_dir: Optional[Path] = None, real_dir: Optional[Path] = None,
          max_items: Optional[int] = None, use_pra: Optional[bool] = None,
          log: Optional[Callable[[str], None]] = None) -> dict:
    """Render the cross product into OUT/clips/*.wav and write OUT/manifest.json.
    Idempotent: a clip whose file exists and whose sha256 matches the previous manifest
    entry for the same spec key is not re-rendered. Returns the manifest (plus
    manifest['stats'] = rendered/skipped counts)."""
    out = Path(out)
    (out / "clips").mkdir(parents=True, exist_ok=True)
    book = PhraseBook()
    safe = SafeTts(tts)
    bank = NoiseBank(noise_dir)
    if use_pra is None:
        try:
            import importlib.util
            use_pra = importlib.util.find_spec("pyroomacoustics") is not None
        except Exception:
            use_pra = False
    prev: dict = {}
    mpath = out / "manifest.json"
    if mpath.exists():
        try:
            prev = {e["key"]: e for e in load_manifest(mpath).get("items", []) if "key" in e}
        except Exception:
            prev = {}
    env = f"{CORPUS_VERSION}|{seed}|{safe.name}|{bank.signature()}|{int(bool(use_pra))}"
    specs = plan(small)
    if max_items is not None:
        # spread the cut across the whole plan so a truncated build still covers all classes
        step = max(1, len(specs) // max(1, max_items))
        specs = specs[::step][:max_items]
    items = []
    rendered = skipped = 0

    def emit(key: str, ident: str, make: Callable[[], tuple[bytes, dict, str, str, str]]) -> None:
        nonlocal rendered, skipped
        fname = f"{_sha256(f'{env}|{key}'.encode())[:20]}.wav"
        path = out / "clips" / fname
        old = prev.get(key)
        if old and old.get("env") == env and path.exists() and \
                _sha256(path.read_bytes()[44:]) == old.get("sha256"):
            e = dict(old)
            e["id"] = ident
            items.append(e)
            skipped += 1
            return
        pcm, tags, label, text, verdict = make()
        _write_wav(path, pcm)
        items.append({"id": ident, "key": key, "env": env, "path": f"clips/{fname}",
                      "label_class": label, "expected_text": text, "expected_verdict": verdict,
                      "split": tags.get("split"), "duration_s": round(len(pcm) / 2 / SR, 3),
                      "sha256": _sha256(pcm), "tags": tags})
        rendered += 1
        if log and rendered % 25 == 0:
            log(f"rendered {rendered}")

    for s in specs:
        def make(s=s):
            r = render_spec(s, seed, book, safe, bank, bool(use_pra))
            tags = {"interferer": s.interferer, "snr_db": s.snr_db, "room": s.room,
                    "overlap": s.overlap, "language": s.language, "class": s.cls,
                    "bait_kind": s.bait_kind, "real": False, "split": s.split,
                    "conv_state": _CONV_STATE.get(s.cls, "idle")}
            tags.update(r.meta)
            verdict = _VERDICT.get(s.cls, Verdict.IGNORE).value
            return r.pcm, tags, s.cls, r.text, verdict
        emit(s.key + f"|{s.split}", f"c{s.idx:05d}", make)

    real = _scan_real(real_dir)
    if max_items is not None:
        real = real[:max_items]
    for j, it in enumerate(real):
        for inter in ("none", "tv_dialogue", "demand_noise"):
            def make(it=it, inter=inter):
                pcm, tags = _render_real(it, inter, seed, book, safe, bank)
                tags["conv_state"] = _CONV_STATE.get(it["cls"], "idle")
                tags["bait_kind"] = None
                return pcm, tags, it["cls"], it["text"], it["verdict"]
            emit(f"real|{it['path'].name}|{inter}", f"r{j:04d}_{inter}", make)

    items.sort(key=lambda e: e["id"])
    manifest = {"version": CORPUS_VERSION, "seed": seed, "small": small, "tts": safe.name,
                "tts_fallbacks": safe.fallbacks, "noise": bank.signature(),
                "classes": list(CLASSES), "interferers": list(INTERFERERS), "snrs": list(SNRS),
                "rooms": list(ROOMS), "languages": list(LANGS), "overlaps": list(OVERLAPS),
                "n_items": len(items), "items": items}
    _atomic_write_json(mpath, manifest)
    manifest["stats"] = {"rendered": rendered, "skipped": skipped}
    return manifest


# ---------------------------------------------------------- negative stream
_NEG_WEIGHTS = (("tv_dialogue", 3), ("youtube_speech", 2), ("two_people", 3), ("call_far_end", 2),
                ("own_tts", 2), ("music_vocals", 2), ("game", 1), ("demand_noise", 1),
                ("other_addressee", 4), ("half_sentence", 2), ("near_miss_wake", 1),
                ("keyboard", 1), ("fan", 1), ("room_tone", 1), ("music_only", 1))


def _neg_event(kind: str, rng: random.Random, lang: str, split: str, book: PhraseBook,
               tts: SafeTts, bank: NoiseBank) -> tuple[list[float], str]:
    """One no-command event; never a wake+command, follow-up or barge."""
    if kind == "other_addressee":
        t = book.pick("other_addressee", lang, split, rng)
        return list(tts.synth(t, lang, rng.choice(("user_m", "user_f", "p1", "p2")))), _norm(t)
    if kind == "half_sentence":
        t = book.pick("half_sentences", lang, split, rng)
        return list(tts.synth(t, lang, rng.choice(("user_m", "user_f")))), _norm(t)
    if kind == "near_miss_wake":
        t = book.pick("near_miss_wake", lang, split, rng)
        return list(tts.synth(t, lang, rng.choice(("user_m", "user_f")))), _norm(t)
    secs = rng.uniform(3.0, 12.0)
    if kind in _BAIT_GEN:
        return list(_BAIT_GEN[kind](secs, rng)), ""
    x, _ = make_interferer(kind, secs, rng, lang, split, book, tts, bank)
    return x, ""


def negative_stream(hours: float, seed: int, out, split: str = "dev",
                    chunk_s: float = 60.0, tts: Optional[TtsBackend] = None,
                    noise_dir: Optional[Path] = None, max_chunks: Optional[int] = None,
                    log: Optional[Callable[[str], None]] = None) -> dict:
    """Write `hours` of audio that contains NO command, as 16 kHz mono wav chunks, plus
    OUT/negative_<split>/manifest.json (label_class 'no_command', verdict 'ignore',
    with every event's kind/time/text). For false-alarms-per-hour on dev or test; the
    split picks disjoint phrase partitions and seeds, so tune on dev, report on test."""
    if split not in ("dev", "test"):
        raise ValueError("split must be 'dev' or 'test'")
    d = Path(out) / f"negative_{split}"
    d.mkdir(parents=True, exist_ok=True)
    book = PhraseBook()
    safe = SafeTts(tts)
    bank = NoiseBank(noise_dir)
    n_chunks = max(1, int(math.ceil(hours * 3600.0 / chunk_s)))
    if max_chunks is not None:
        n_chunks = min(n_chunks, max_chunks)
    kinds = [k for k, w in _NEG_WEIGHTS for _ in range(w)]
    entries = []
    total = 0.0
    for ci in range(n_chunks):
        rng = _rng("neg", seed, split, ci)
        n = int(chunk_s * SR)
        bed_kind = rng.choice(("room_tone", "fan", "demand_noise"))
        bed = _fit(list(_BAIT_GEN[bed_kind](chunk_s, rng)) if bed_kind in _BAIT_GEN
                   else _synth_demand(chunk_s, rng), n)
        mix = _scale_to_dbfs(bed, rng.uniform(-52.0, -42.0))
        events = []
        t = rng.uniform(0.5, 4.0)
        while t < chunk_s - 1.0:
            kind = rng.choice(kinds)
            lang = rng.choice(LANGS)
            x, text = _neg_event(kind, rng, lang, split, book, safe, bank)
            x = _scale_to_dbfs(list(x[: int((chunk_s - t) * SR)]), rng.uniform(-36.0, -20.0)) \
                if kind != "silence" else list(x[: int((chunk_s - t) * SR)])
            h, _impl = _room_rir(rng.choice(ROOMS), rng, False)
            x = apply_rir(x, h)
            _fade(x, 160, 160)
            i0 = int(t * SR)
            for i, v in enumerate(x):
                if i0 + i >= n:
                    break
                mix[i0 + i] += v
            events.append({"kind": kind, "start_s": round(t, 3), "end_s": round(t + len(x) / SR, 3),
                           "text": text, "language": lang})
            t += len(x) / SR + rng.uniform(1.0, 9.0)
        pk = max((abs(v) for v in mix), default=0.0)
        if pk > 0.98:
            mix = [v * 0.98 / pk for v in mix]
        pcm = _to_pcm16(mix)
        fname = f"neg_{split}_{ci:05d}.wav"
        _write_wav(d / fname, pcm)
        total += len(mix) / SR
        entries.append({"path": fname, "label_class": "no_command", "expected_text": "",
                        "expected_verdict": Verdict.IGNORE.value, "split": split,
                        "duration_s": round(len(mix) / SR, 3), "sha256": _sha256(pcm),
                        "tags": {"bed": bed_kind, "events": events, "real": False}})
        if log and (ci + 1) % 5 == 0:
            log(f"negative chunk {ci + 1}/{n_chunks}")
    man = {"version": CORPUS_VERSION, "seed": seed, "split": split, "tts": safe.name,
           "total_hours": round(total / 3600.0, 6), "n_chunks": len(entries), "items": entries}
    _atomic_write_json(d / "manifest.json", man)
    return man


# --------------------------------------------------------------------- CLI
def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m voice.listening.corpus", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="render the cross-product corpus")
    b.add_argument("--out", required=True)
    b.add_argument("--seed", type=int, default=1234)
    b.add_argument("--small", action="store_true", help="reduced cross product (CI)")
    b.add_argument("--tts", default="auto", choices=("auto", "fake", "piper", "kokoro", "espeak"))
    b.add_argument("--noise-dir", default=None)
    b.add_argument("--real-dir", default=None)
    b.add_argument("--max-items", type=int, default=None)
    b.add_argument("--no-pra", action="store_true", help="never use pyroomacoustics")
    n = sub.add_parser("negative", help="build the no-command negative stream")
    n.add_argument("--out", required=True)
    n.add_argument("--seed", type=int, default=1234)
    n.add_argument("--hours", type=float, default=1.0)
    n.add_argument("--split", default="dev", choices=("dev", "test"))
    n.add_argument("--chunk-s", type=float, default=60.0)
    n.add_argument("--tts", default="auto", choices=("auto", "fake", "piper", "kokoro", "espeak"))
    n.add_argument("--noise-dir", default=None)
    p = sub.add_parser("plan", help="print the cross-product size")
    p.add_argument("--small", action="store_true")
    a = ap.parse_args(argv)
    say = lambda m: print(m, file=sys.stderr, flush=True)
    if a.cmd == "plan":
        specs = plan(a.small)
        print(json.dumps({"items": len(specs)}))
        return 0
    try:
        backend = pick_tts(a.tts)
    except TtsError as e:
        say(f"error: {e}")
        return 2
    if backend.name == "fake":
        say("note: using FakeTts (synthetic, not intelligible to ASR); install piper/espeak-ng for real speech")
    if a.cmd == "build":
        man = build(a.out, a.seed, a.small, backend,
                    Path(a.noise_dir) if a.noise_dir else None,
                    Path(a.real_dir) if a.real_dir else None, a.max_items,
                    False if a.no_pra else None, say)
        print(json.dumps({"items": man["n_items"], **man["stats"], "tts": man["tts"]}))
    else:
        man = negative_stream(a.hours, a.seed, a.out, a.split, a.chunk_s, backend,
                              Path(a.noise_dir) if a.noise_dir else None, log=say)
        print(json.dumps({"chunks": man["n_chunks"], "hours": man["total_hours"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
