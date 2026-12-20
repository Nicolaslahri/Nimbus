"""Acoustic echo cancellation stage ("aec").

Removes the PC's own output (TTS, YouTube, music, games) from the mic so the
rest of the pipeline hears the user, not the speakers.

Two strategies, picked automatically:

* NATIVE (Linux): a PipeWire echo-cancel source exists (``pactl list short
  sources`` shows a name containing ``echo-cancel`` or ``Nimbus Mic (AEC)``).
  We tell capture to use it with a ``device.changed`` hint and pass frames
  through tagged ``F_AEC``. ``doctor()`` writes the PipeWire drop-in that
  creates that source; it never restarts PipeWire itself.
* SOFT (everywhere else): a python canceller behind the ``AecBackend``
  protocol (Speex, WebRTC, numpy NLMS, Null, Fake). The reference signal is
  the exact TTS PCM if the bus supplies it (``tts.pcm``) or the system output
  monitor read by its own thread into a ring.

Guarantees: ``process()`` is bounded by a 5 ms budget; on exception or overrun
the raw frame is passed through and counted. Nothing here opens audio at
import, and every optional dependency is a lazy import with a clear
"not installed" report.

Core changes requested: AecCfg.calibrate (bool, default False) and the bus
topics tts.pcm, aec.erle, aec.delay, aec.chirp in BUS_TOPICS (publish and
subscribe already accept any topic string).
"""
from __future__ import annotations

import array
import importlib
import math
import os
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from operator import mul
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, runtime_checkable

from .headset import AutoHeadset, probe as probe_headset
from .core import (F_AEC, FRAME_BYTES, FRAME_SAMPLES, SR, Ctx, Frame, Health, StageBase,
                   register)

__all__ = [
    "AecBackend", "NullBackend", "FakeAec", "SpeexBackend", "WebRtcBackend", "NlmsBackend",
    "TimeRing", "RefRing", "estimate_delay", "parse_pactl_sources", "detect_native",
    "native_conf_text", "doctor", "DoctorReport", "chirp_pcm", "AecStage",
    "AEC_SOURCE_NAME", "CONF_NAME", "PROCESS_BUDGET_S",
]

AEC_SOURCE_NAME = "Nimbus Mic (AEC)"
CONF_NAME = "50-nimbus-aec.conf"
PROCESS_BUDGET_S = 0.005
MIN_LAG_S = -0.03          # reference may lead the mic slightly (clock skew)
MAX_LAG_S = 0.60
_ACTIVE_RMS = 60.0         # int16 rms above which the reference counts as playing
_ERLE_LOW_DB = 6.0
_ERLE_LOW_S = 3.0


# --------------------------------------------------------------------------
# small pcm helpers (stdlib only)
# --------------------------------------------------------------------------
def _to_arr(pcm: bytes) -> array.array:
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if array.array("H", [1]).tobytes()[0] != 1:      # big-endian host
        a.byteswap()
    return a


def _to_bytes(a: array.array) -> bytes:
    if array.array("H", [1]).tobytes()[0] != 1:
        a = array.array("h", a)
        a.byteswap()
    return a.tobytes()


def _energy(a) -> float:
    """Mean square of an int16 sequence."""
    n = len(a)
    return (sum(map(mul, a, a)) / n) if n else 0.0


def _resample_linear(a: array.array, sr: int) -> array.array:
    """Linear-interpolation resample of int16 mono from sr to SR (reference only;
    exactness matters less than having the TTS track at all)."""
    if sr == SR or sr <= 0 or len(a) < 2:
        return a
    n_out = int(len(a) * SR / sr)
    step = sr / SR
    out = array.array("h", bytes(n_out * 2))
    last = len(a) - 1
    for i in range(n_out):
        pos = i * step
        j = int(pos)
        if j >= last:
            out[i] = a[last]
        else:
            fr = pos - j
            out[i] = int(a[j] + (a[j + 1] - a[j]) * fr)
    return out


def _clip16(vals) -> array.array:
    return array.array("h", [32767 if v > 32767 else -32768 if v < -32768 else int(v) for v in vals])


# --------------------------------------------------------------------------
# backends
# --------------------------------------------------------------------------
@runtime_checkable
class AecBackend(Protocol):
    """Soft canceller. ``process`` takes a mic chunk and the time-aligned far
    chunk (same length, int16 LE, multiple of 10 ms) and returns the cleaned
    chunk of the same length. Must not block."""
    name: str

    def available(self) -> bool: ...
    def process(self, near: bytes, far: bytes) -> bytes: ...
    def reset(self) -> None: ...


class NullBackend:
    name = "null"
    real = False
    reason = "no echo canceller installed"

    def available(self) -> bool:
        return True

    def process(self, near: bytes, far: bytes) -> bytes:
        return near

    def reset(self) -> None:
        pass


class FakeAec:
    """Deterministic test canceller: subtracts the least-squares scaled far
    chunk (slowly smoothed gain). Perfect for a pure delayed-gain echo."""
    name = "fake"
    real = True
    reason = ""

    def __init__(self, smooth: float = 0.5, process_s: float = 0.0, timer: Optional[Any] = None):
        self.smooth = smooth
        self.gain = 0.0
        self.calls = 0
        self.process_s = process_s      # simulated cost, advances ``timer`` if it has .advance
        self.timer = timer

    def available(self) -> bool:
        return True

    def reset(self) -> None:
        self.gain = 0.0

    def process(self, near: bytes, far: bytes) -> bytes:
        self.calls += 1
        if self.timer is not None and self.process_s:
            self.timer.advance(self.process_s)
        n, f = _to_arr(near), _to_arr(far)
        ff = sum(map(mul, f, f))
        if ff > 1.0:
            g = sum(map(mul, n, f)) / ff
            self.gain = g if self.calls == 1 else self.smooth * self.gain + (1 - self.smooth) * g
        return _to_bytes(_clip16([a - self.gain * b for a, b in zip(n, f)]))


class SpeexBackend:
    """speexdsp EchoCanceller, 10 ms frames."""
    name = "speex"
    real = True

    def __init__(self, filter_ms: int = 250):
        self.filter_ms = max(250, int(filter_ms))
        self.reason = ""
        self._ec = None
        try:
            from speexdsp import EchoCanceller        # type: ignore
            self._cls = EchoCanceller
            self._build()
        except Exception as e:                        # not installed or broken
            self._cls = None
            self.reason = f"speexdsp not installed ({type(e).__name__})"

    def _build(self) -> None:
        self._ec = self._cls.create(160, self.filter_ms * SR // 1000, SR)

    def available(self) -> bool:
        return self._ec is not None

    def reset(self) -> None:
        if self._cls is not None:
            try:
                self._build()
            except Exception:
                self._ec = None

    def process(self, near: bytes, far: bytes) -> bytes:
        out = []
        for i in range(0, len(near) - 319, 320):
            out.append(bytes(self._ec.process(near[i:i + 320], far[i:i + 320])))
        out.append(near[len(near) // 320 * 320:])
        return b"".join(out)


class WebRtcBackend:
    """webrtc-audio-processing (python binding), 10 ms frames."""
    name = "webrtc"
    real = True

    def __init__(self, gain_control: bool = False):
        self.reason = ""
        self._ap = None
        self._gc = gain_control
        try:
            from webrtc_audio_processing import AudioProcessingModule as AP   # type: ignore
            self._cls = AP
            self._build()
        except Exception as e:
            self._cls = None
            self.reason = f"webrtc-audio-processing not installed ({type(e).__name__})"

    def _build(self) -> None:
        ap = self._cls(enable_aec=True, enable_ns=True, enable_agc=self._gc, enable_vad=False)
        ap.set_stream_format(SR, 1)
        ap.set_reverse_stream_format(SR, 1)
        self._ap = ap

    def available(self) -> bool:
        return self._ap is not None

    def reset(self) -> None:
        if self._cls is not None:
            try:
                self._build()
            except Exception:
                self._ap = None

    def process(self, near: bytes, far: bytes) -> bytes:
        out = []
        for i in range(0, len(near) - 319, 320):
            self._ap.process_reverse_stream(far[i:i + 320])
            out.append(bytes(self._ap.process_stream(near[i:i + 320])))
        out.append(near[len(near) // 320 * 320:])
        return b"".join(out)


def _fast_len(n: int) -> int:
    """Smallest 2^a 3^b 5^c >= n (FFT sizes with only small prime factors are fast)."""
    best = 1 << max(0, (n - 1).bit_length())
    p5 = 1
    while p5 < best:
        p3 = p5
        while p3 < best:
            v = p3
            while v < n:
                v *= 2
            best = min(best, v)
            p3 *= 3
        p5 *= 5
    return best


class NlmsBackend:
    """Block NLMS (numpy) with a Geigel double-talk freeze and a divergence
    guard. A fallback when neither speexdsp nor webrtc is installed. The far
    signal is expected to be pre-aligned by the stage, so the filter only has
    to cover room reverb."""
    name = "nlms"
    real = True

    def __init__(self, filter_ms: int = 250, mu: float = 0.6):
        self.reason = ""
        self.mu = mu
        self.L = max(64, filter_ms * SR // 1000)
        try:
            import numpy as np                        # type: ignore
            from numpy.lib.stride_tricks import sliding_window_view   # type: ignore
            self._np, self._swv = np, sliding_window_view
        except Exception as e:
            self._np = None
            self.reason = f"numpy not installed ({type(e).__name__})"
            return
        self.reset()

    def available(self) -> bool:
        return self._np is not None

    def reset(self) -> None:
        if self._np is None:
            return
        np = self._np
        self.w = np.zeros(self.L, dtype=np.float64)
        self.hist = np.zeros(self.L - 1, dtype=np.float64)

    def process(self, near: bytes, far: bytes) -> bytes:
        np = self._np
        x_in = np.frombuffer(far, dtype="<i2").astype(np.float64)
        d = np.frombuffer(near, dtype="<i2").astype(np.float64)
        n = len(d)
        xbuf = np.concatenate([self.hist, x_in])
        self.hist = xbuf[-(self.L - 1):].copy()
        # y[i] = sum_k w[k] * x[i-k]: a plain convolution, no (n x L) matrix is built
        # (done with FFTs: direct convolution costs ~10 ms per 20 ms frame in numpy)
        M = _fast_len(self.L + n - 1)
        fx = np.fft.rfft(xbuf, M)
        y = np.fft.irfft(fx * np.fft.rfft(self.w, M), M)[self.L - 1:self.L - 1 + n]
        e = d - y
        far_peak = float(np.max(np.abs(xbuf[-(n + 400):]))) if n else 0.0
        # Geigel double-talk detector: while the mic is louder than the far signal
        # (the user is talking over it) the filter must not adapt.
        if far_peak > 100.0 and float(np.max(np.abs(d))) < far_peak * 0.7:
            pw = float(np.mean(xbuf[-n:] ** 2)) * self.L + 1e3
            # g[k] = sum_i e[i] * x[i-k]; the block gradient is a SUM over the n
            # samples (per-sample NLMS moves n times per block), so no 1/n here.
            g = np.fft.irfft(fx * np.conj(np.fft.rfft(e, M)), M)[:self.L][::-1]
            # stable only while mu * n / L <= ~1, so cap the effective block gain
            self.w += (self.mu / (max(1.0, pw) * max(1.0, n / self.L))) * g
            if not np.all(np.isfinite(self.w)):          # divergence guard
                self.reset()
                return near
        out = np.clip(e, -32768, 32767).astype("<i2")
        return out.tobytes()


# --------------------------------------------------------------------------
# reference ring (time indexed)
# --------------------------------------------------------------------------
class TimeRing:
    """Circular int16 store addressed by absolute sample index (= round(t*SR))."""

    def __init__(self, secs: float = 4.0):
        self.N = int(secs * SR)
        self.buf = array.array("h", bytes(self.N * 2))
        self.hw: Optional[int] = None       # exclusive high-water index
        self._lock = threading.Lock()

    def _put(self, idx: int, a) -> None:
        n = len(a)
        if n >= self.N:
            a, idx, n = a[n - self.N:], idx + n - self.N, self.N
        p = idx % self.N
        k = min(n, self.N - p)
        self.buf[p:p + k] = a[:k]
        if k < n:
            self.buf[0:n - k] = a[k:]

    def write(self, a, idx: Optional[int] = None) -> int:
        """Write samples at idx (default: continue at the high-water mark)."""
        with self._lock:
            if self.hw is None:
                self.hw = idx if idx is not None else 0
            if idx is None:
                idx = self.hw
            floor = self.hw - self.N
            if idx < floor:                                      # older than the ring holds
                skip = floor - idx
                if skip >= len(a):
                    return idx                  # wholly stale: writing it would wrap onto newer audio
                a, idx = a[skip:], floor
            if idx > self.hw:                                    # gap: zero fill
                gap = min(idx - self.hw, self.N)
                self._put(idx - gap, array.array("h", bytes(gap * 2)))
            self._put(idx, a)
            self.hw = max(self.hw, idx + len(a))
            return idx

    def read(self, idx: int, n: int) -> tuple[array.array, float]:
        """Return (samples, coverage 0..1). Unavailable parts read as zero."""
        out = array.array("h", bytes(n * 2))
        with self._lock:
            if self.hw is None:
                return out, 0.0
            lo, hi = max(idx, self.hw - self.N), min(idx + n, self.hw)
            if hi <= lo:
                return out, 0.0
            p = lo % self.N
            m = hi - lo
            k = min(m, self.N - p)
            seg = self.buf[p:p + k]
            if k < m:
                seg = seg + self.buf[0:m - k]
            out[lo - idx: hi - idx] = seg
        return out, (hi - lo) / n


class RefRing:
    """What selfvoice and the AEC read: exact TTS tracks overlay the system
    monitor ring. All indices are absolute sample numbers (round(t*SR))."""

    def __init__(self, secs: float = 4.0):
        self.mon = TimeRing(secs)
        self.tracks: list[tuple[int, array.array]] = []
        self._lock = threading.Lock()
        self.last_write_t = -1e9

    def add_track(self, pcm: bytes, t0: float) -> None:
        a = _to_arr(pcm)
        with self._lock:
            self.tracks.append((int(round(t0 * SR)), a))
            self.tracks = self.tracks[-3:]

    def clear_tracks(self) -> None:
        with self._lock:
            self.tracks = []

    def read(self, idx: int, n: int) -> tuple[array.array, float]:
        out, cov = self.mon.read(idx, n)
        with self._lock:
            tracks = list(self.tracks)
        if not tracks:
            return out, cov
        covered = int(round(cov * n))
        for s, a in tracks:
            lo, hi = max(idx, s), min(idx + n, s + len(a))
            if hi > lo:
                out[lo - idx: hi - idx] = a[lo - s: hi - s]
                covered = min(n, max(covered, hi - lo))
        return out, covered / n if n else 0.0

    def read_pcm(self, t0: float, t1: float) -> bytes:
        i0 = int(round(t0 * SR))
        a, _ = self.read(i0, max(0, int(round(t1 * SR)) - i0))
        return _to_bytes(a)

    def rms_at(self, t: float, dur: float = 0.1) -> float:
        a, cov = self.read(int(round(t * SR)), max(1, int(dur * SR)))
        return math.sqrt(_energy(a)) if cov > 0 else 0.0

    def active(self, t: float, dur: float = 0.1, thr: float = _ACTIVE_RMS) -> bool:
        return self.rms_at(t, dur) > thr


# --------------------------------------------------------------------------
# delay estimation
# --------------------------------------------------------------------------
def _decimate(a: array.array, d: int) -> list[float]:
    return [sum(a[i:i + d]) / d for i in range(0, len(a) - d + 1, d)]


def estimate_delay(mic: bytes, ref: bytes, min_lag: int, max_lag: int) -> tuple[Optional[int], float]:
    """Find lag (samples) with mic[n] ~ ref[n - lag].

    ``ref`` must start at (mic_start - max_lag) and hold at least
    ``len(mic) + max_lag - min_lag`` samples. Coarse normalised cross-correlation
    at SR/8, then refinement at full rate. Returns (lag, confidence 0..1) or
    (None, 0.0). Pure python, tens of ms, runs off the audio thread."""
    m, r = _to_arr(mic), _to_arr(ref)
    D = 8
    nm = len(m)
    if nm < 2400 or len(r) < nm + (max_lag - min_lag):
        return None, 0.0
    ms = _decimate(m, D)
    rs = _decimate(r, D)
    K = len(ms)
    e_m = math.sqrt(sum(map(mul, ms, ms))) + 1e-9
    if e_m < 1e-3:
        return None, 0.0
    # prefix sums of ref^2 for window energy
    pre = [0.0]
    for v in rs:
        pre.append(pre[-1] + v * v)
    lo_c, hi_c = int(math.floor(min_lag / D)), int(math.ceil(max_lag / D))
    best, best_lag, vals = -1.0, None, []
    for lag in range(lo_c, hi_c + 1):
        s = (max_lag // D) - lag              # index of ref window start (in decimated units)
        if s < 0 or s + K > len(rs):
            continue
        e_r = math.sqrt(pre[s + K] - pre[s]) + 1e-9
        c = sum(map(mul, ms, rs[s:s + K])) / (e_m * e_r)
        vals.append(abs(c))
        if c > best:
            best, best_lag = c, lag
    if best_lag is None or best <= 0:
        return None, 0.0
    mean_abs = sum(vals) / len(vals)
    # refine at full rate
    mm = m[: min(nm, 8000)]
    e_mm = math.sqrt(sum(map(mul, mm, mm))) + 1e-9
    best_f, lag_f = -1.0, best_lag * D
    for lag in range(best_lag * D - D, best_lag * D + D + 1):
        s = max_lag - lag
        if s < 0 or s + len(mm) > len(r):
            continue
        w = r[s:s + len(mm)]
        c = sum(map(mul, mm, w)) / (e_mm * (math.sqrt(sum(map(mul, w, w))) + 1e-9))
        if c > best_f:
            best_f, lag_f = c, lag
    conf = max(0.0, min(1.0, best_f))
    if best_f < 0.15 or best < 3.0 * mean_abs:
        return None, conf
    return lag_f, conf


def chirp_pcm(secs: float = 0.4, f0: float = 300.0, f1: float = 3500.0, amp: float = 0.25) -> bytes:
    """Linear chirp for startup calibration (cfg.aec.calibrate). Generation only;
    playing it is the TTS/player module's job (bus topic ``aec.chirp``)."""
    n = int(secs * SR)
    k = (f1 - f0) / secs
    return _to_bytes(_clip16(amp * 32767 * math.sin(2 * math.pi * (f0 * (i / SR) + 0.5 * k * (i / SR) ** 2))
                             for i in range(n)))


# --------------------------------------------------------------------------
# native PipeWire echo-cancel
# --------------------------------------------------------------------------
def _default_runner(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=2.0, encoding="utf-8", errors="replace")
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def parse_pactl_sources(text: str) -> list[str]:
    """Names from ``pactl list short sources`` (tab separated; id, name, ...)."""
    names = []
    for line in (text or "").splitlines():
        parts = line.split("\t") if "\t" in line else line.split(None, 2)
        if len(parts) >= 2 and parts[1].strip():
            names.append(parts[1].strip())
    return names


def detect_native(runner: Optional[Callable[[list], str]] = None) -> Optional[str]:
    """Name of a usable PipeWire echo-cancel source, or None. Monitors excluded;
    our own 'Nimbus Mic (AEC)' wins over a generic echo-cancel source."""
    out = (runner or _default_runner)(["pactl", "list", "short", "sources"])
    found = [n for n in parse_pactl_sources(out)
             if not n.endswith(".monitor") and ("echo-cancel" in n.lower() or AEC_SOURCE_NAME.lower() in n.lower())]
    found.sort(key=lambda n: AEC_SOURCE_NAME.lower() not in n.lower())
    return found[0] if found else None


def native_conf_text() -> str:
    return f"""# Written by Nimbus (voice/listening/aec.py doctor). Safe to delete.
# Creates a virtual microphone with WebRTC echo cancellation. The reference is the
# default sink monitor, so TTS, YouTube, music and games are removed from the mic.
context.modules = [
  {{ name = libpipewire-module-echo-cancel
    args = {{
      library.name = aec/libspa-aec-webrtc
      monitor.mode = true
      aec.args = {{
        webrtc.gain_control = false
        webrtc.noise_suppression = true
        webrtc.extended_filter = true
        webrtc.delay_agnostic = true
        webrtc.voice_detection = false
      }}
      capture.props = {{
        node.name = "echo-cancel-capture-nimbus"
        node.passive = true
      }}
      source.props = {{
        node.name = "{AEC_SOURCE_NAME}"
        node.description = "{AEC_SOURCE_NAME}"
      }}
      sink.props = {{
        node.name = "echo-cancel-sink-nimbus"
      }}
      playback.props = {{
        node.name = "echo-cancel-playback-nimbus"
        node.passive = true
      }}
    }}
  }}
]
"""


@dataclass
class DoctorReport:
    platform: str
    ok: bool
    native_source: Optional[str] = None
    conf_path: Optional[str] = None
    written: bool = False
    changed: bool = False
    instructions: list = field(default_factory=list)
    notes: list = field(default_factory=list)


def doctor(conf_dir: Optional[Path] = None, *, platform: Optional[str] = None,
           runner: Optional[Callable[[list], str]] = None, write: bool = True) -> DoctorReport:
    """Set up native AEC on Linux. Writes the PipeWire drop-in and returns the
    restart instructions; it never restarts PipeWire (that would cut the user's audio)."""
    platform = platform or ("win" if os.name == "nt" else "linux")
    if platform == "win":
        return DoctorReport("win", True, notes=[
            "Windows uses the soft canceller with WASAPI loopback as reference; nothing to install.",
            "Optional: pip install webrtc-audio-processing (better) or speexdsp."])
    rep = DoctorReport("linux", False)
    rep.native_source = detect_native(runner)
    cdir = Path(conf_dir) if conf_dir is not None else Path(os.path.expanduser("~")) / ".config" / "pipewire" / "pipewire.conf.d"
    path = cdir / CONF_NAME
    rep.conf_path = str(path)
    text = native_conf_text()
    try:
        old = path.read_text(encoding="utf-8") if path.exists() else None
    except OSError:
        old = None
    if write:
        if old != text:
            try:
                cdir.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, path)
                rep.written = rep.changed = True
            except OSError as e:
                rep.notes.append(f"could not write {path}: {e}")
                return rep
        else:
            rep.written = True
            rep.notes.append("config already up to date")
    if rep.native_source:
        rep.ok = True
        rep.notes.append(f"echo-cancel source already present: {rep.native_source}")
        if rep.changed:
            rep.instructions.append("Config changed: restart PipeWire to apply it (command below).")
    else:
        rep.ok = rep.written
        rep.instructions.append(
            "Apply it yourself (Nimbus never restarts PipeWire; audio will drop for a second): "
            "systemctl --user restart pipewire pipewire-pulse wireplumber")
        rep.instructions.append("Then check: pactl list short sources | grep -i -e echo-cancel -e 'Nimbus Mic'")
        rep.instructions.append("Then restart Nimbus; it will pick 'Nimbus Mic (AEC)' by itself.")
        rep.notes.append("needs the webrtc plugin: package libspa-0.2-modules / pipewire-audio (pipewire-echo-cancel)")
    return rep


# --------------------------------------------------------------------------
# the stage
# --------------------------------------------------------------------------
_DEFAULT = object()


@register("aec")
class AecStage(StageBase):
    """FrameStage 'aec'. See module docstring."""

    name = "aec"

    def __init__(self, ctx: Optional[Ctx] = None, *, runner: Optional[Callable] = None,
                 monitor_factory: Any = _DEFAULT, backend: Optional[AecBackend] = None,
                 timer: Optional[Callable[[], float]] = None, auto_monitor: bool = True,
                 budget_s: float = PROCESS_BUDGET_S, headset_runner: Optional[Callable] = None,
                 headset_poll_s: float = 5.0):
        super().__init__(ctx)
        self._runner = runner
        self._hs_runner = headset_runner
        self._hs_poll_s = headset_poll_s
        self.headset_auto: Optional[AutoHeadset] = None
        self._hs_stop = threading.Event()
        self._hs_thread: Optional[threading.Thread] = None
        self._monitor_factory = monitor_factory
        self._forced_backend = backend
        self._timer = timer or time.perf_counter
        self._auto_monitor = auto_monitor
        self.budget_s = budget_s
        self.backend: AecBackend = backend or NullBackend()
        self.ref_ring = RefRing()
        self.mode = "soft"                  # native | soft | off
        self.native_source: Optional[str] = None
        self.bypass = False
        self.delay_samples: Optional[int] = None
        self.delay_conf = 0.0
        self.erle_db = 0.0
        self.last_error = ""
        self._p_in = 0.0
        self._p_out = 0.0
        self._hist: deque = deque(maxlen=50)
        self._active_run = 0
        self._quiet_run = 0
        self._low_since: Optional[float] = None
        self._last_est_t = -1e9
        self._est_busy = False
        self._est_lock = threading.Lock()
        self._over_run = 0
        self._cool_until = -1.0
        self._frames_since_pub = 0
        self._unsubs: list = []
        self._mon_thread: Optional[threading.Thread] = None
        self._mon_stop = threading.Event()
        self._mon_src: Any = None
        self._mon_lock = threading.Lock()
        self._sel_lock = threading.Lock()
        self._guard_run = 0
        self._tts_active = False
        self.monitor_state = "off"

    # -- configuration ---------------------------------------------------
    @property
    def cfg(self):
        return self.ctx.cfg.aec

    def _clock_now(self) -> float:
        return self.ctx.clock.now()

    def select_mode(self) -> str:
        """Decide native / soft / off from cfg.aec.mode, platform and pactl."""
        self._auto_headset()
        want = (self.cfg.mode or "auto").lower()
        self.native_source = None
        if want == "off":
            self.mode = "off"
        elif want in ("auto", "native") and self.ctx.platform == "linux":
            self.native_source = detect_native(self._runner)
            self.mode = "native" if self.native_source else ("soft" if want == "auto" else "off")
        else:
            self.mode = "soft" if want != "native" else "off"
        if self.mode == "native":
            self._publish_device_hint(self.native_source)
        return self.mode

    def _auto_headset(self) -> None:
        """Headset as default device: apply the 'headset' profile values (aec off, no media bonus) unless the
        user chose a profile or aec.mode; undo them when the default device is no headset any more."""
        if self.ctx.cfg.test.sync and not (self._hs_runner or self._runner):
            return                    # test context without a fake runner: never ask the real sound server
        try:
            if self.headset_auto is None:
                self.headset_auto = AutoHeadset(self.ctx.cfg, self.ctx.bus.publish)
            if self.headset_auto.update(probe_headset(self.ctx.platform, self._hs_runner or self._runner)):
                self.counters["headset_changes"] += 1
        except Exception as e:  # noqa: BLE001
            self.counters["headset_errors"] += 1
            self.last_error = f"headset: {type(e).__name__}: {e}"

    def _hs_loop(self) -> None:
        """The default output can change without any source event (plug in a headset, switch output):
        look again every few seconds and re-select when the headset verdict flipped."""
        while not self._hs_stop.wait(self._hs_poll_s):
            try:
                ha = self.headset_auto
                before = ha.last.key if ha is not None and ha.last is not None else None
                info = probe_headset(self.ctx.platform, self._hs_runner or self._runner)
                if before is None or info.key != before:
                    self._reselect()
            except Exception:  # noqa: BLE001
                self.counters["headset_errors"] += 1

    def _publish_device_hint(self, source: Optional[str]) -> None:
        self.ctx.bus.publish("device.changed", {"origin": "aec", "hint": "aec_source",
                                                "source": source, "kind": "source"})

    def _build_backend(self) -> AecBackend:
        if self._forced_backend is not None:
            return self._forced_backend
        want = (self.cfg.mode or "auto").lower()
        fms = self.cfg.filter_ms
        order = {"speex": ["speex"], "webrtc": ["webrtc"], "nlms": ["nlms"], "null": ["null"],
                 "fake": ["fake"]}.get(want, ["speex", "webrtc", "nlms"])
        missing = []
        for nm in order:
            b: Any = {"speex": lambda: SpeexBackend(fms), "webrtc": lambda: WebRtcBackend(self.cfg.gain_control),
                      "nlms": lambda: NlmsBackend(fms), "null": NullBackend, "fake": FakeAec}[nm]()
            if b.available():
                return b
            missing.append(b.reason)
        nb = NullBackend()
        nb.reason = "no echo canceller installed: " + "; ".join(missing)
        return nb

    # -- lifecycle ---------------------------------------------------------
    def start(self, ctx: Ctx) -> None:
        super().start(ctx)
        ctx.beats.register(self.name, stale_after=5.0, restart=lambda level: self.reset())
        self.select_mode()
        if self.mode == "soft":
            self.backend = self._build_backend()
        if (self.headset_auto is not None and self.headset_auto.allowed() and not ctx.cfg.test.sync
                and self._hs_poll_s > 0):
            self._hs_stop.clear()
            self._hs_thread = threading.Thread(target=self._hs_loop, name="nimbus-aec-headset", daemon=True)
            self._hs_thread.start()
        for topic, fn in (("tts.pcm", self._on_tts_pcm), ("tts.start", self._on_tts_start),
                          ("tts.end", self._on_tts_end), ("device.changed", self._on_device)):
            self._unsubs.append(ctx.bus.subscribe(topic, fn))
        if self.mode == "soft" and self._auto_monitor:
            self._start_monitor()
        if self.mode == "soft" and getattr(self.cfg, "calibrate", False):
            self.request_chirp()

    def stop(self) -> None:
        for u in self._unsubs:
            try:
                u()
            except Exception:
                pass
        self._unsubs = []
        self._hs_stop.set()
        self._stop_monitor()
        if self.ctx is not None:
            try:
                self.ctx.beats.unregister(self.name)
            except Exception:
                pass
        super().stop()

    def reset(self) -> None:
        """Idempotent, fast, no I/O: drop adaptive state and re-learn the delay."""
        try:
            self.backend.reset()
        except Exception:
            self.counters["reset_errors"] += 1
        self.delay_samples = None
        self.delay_conf = 0.0
        self._p_in = self._p_out = 0.0
        self._hist.clear()
        self._active_run = self._quiet_run = 0
        self._low_since = None
        self._over_run = 0
        self._cool_until = -1.0

    def set_bypass(self, on: bool) -> None:
        self.bypass = bool(on)

    # -- bus -------------------------------------------------------------------
    def _on_tts_pcm(self, p: dict) -> None:
        pcm = p.get("pcm")
        if not pcm:
            return
        try:
            sr = int(p.get("sr", SR))
            ch = int(p.get("channels", 1))
        except (TypeError, ValueError):
            return
        if ch != 1 or not (8000 <= sr <= 96000):
            self.counters["tts_pcm_rejected"] += 1   # multichannel / odd rate: not trusted
            return
        t0 = p.get("t0")
        a = _to_arr(bytes(pcm))
        if sr != SR:
            if len(a) > sr * 60:                     # a minute of speech is plenty; bound the work
                return
            a = _resample_linear(a, sr)
            self.counters["tts_pcm_resampled"] += 1
        self.ref_ring.add_track(_to_bytes(a), float(t0) if t0 is not None else self._clock_now())
        self.counters["tts_pcm"] += 1

    def _on_tts_start(self, p: dict) -> None:
        self._tts_active = True

    def _on_tts_end(self, p: dict) -> None:
        self._tts_active = False

    def _on_device(self, p: dict) -> None:
        if p.get("origin") == "aec":
            return
        if p.get("kind") in ("sink", "output", "source", "sources", None):
            self.counters["device_changes"] += 1
            self.delay_samples = None                # route changed: latency is stale
            self._low_since = None
            if self.headset_auto is not None and self.headset_auto.allowed() or (
                    (self.cfg.mode or "auto").lower() in ("auto", "native") and self.ctx.platform == "linux"):
                if self.ctx.cfg.test.sync:
                    self._reselect()
                else:
                    # pactl can take seconds; a bus handler must stay under its 200 ms budget
                    threading.Thread(target=self._reselect, name="nimbus-aec-reselect",
                                     daemon=True).start()

    def _reselect(self) -> None:
        try:
            with self._sel_lock:
                prev = self.mode
                self.select_mode()
                if self.mode == "off" and prev != "off":
                    self._stop_monitor()
                if self.mode == "soft" and prev != "soft":
                    self.backend = self._build_backend()
                if self.mode == "soft" and self._auto_monitor:
                    self._start_monitor()            # no-op if already running
        except Exception as e:
            self.counters["reselect_errors"] += 1
            self.last_error = f"reselect: {type(e).__name__}: {e}"

    def request_chirp(self) -> None:
        """Ask the player (bus ``aec.chirp``) to play a calibration chirp. The chirp
        PCM is also registered as the exact reference."""
        pcm = chirp_pcm()
        t0 = self._clock_now()
        self.ref_ring.add_track(pcm, t0)
        self.ctx.bus.publish("aec.chirp", {"pcm": pcm, "t0": t0, "sr": SR})

    # -- reference feed ------------------------------------------------------------
    def feed_ref(self, pcm: bytes, t: Optional[float] = None) -> None:
        """Append system-output audio to the monitor ring. ``t`` is the clock time of
        the first sample; omitted, the write continues the previous one."""
        idx = None if t is None else int(round(t * SR))
        hw = self.ref_ring.mon.hw
        if idx is not None and hw is not None and abs(idx - hw) < SR // 20:
            idx = None                               # jitter: stay contiguous
        self.ref_ring.mon.write(_to_arr(pcm), idx)

    def _start_monitor(self) -> None:
        fac = self._monitor_factory
        if fac is _DEFAULT:
            fac = self._default_monitor_factory
        if fac is None:
            return
        if self._mon_thread is not None and self._mon_thread.is_alive():
            return
        self._mon_stop.clear()
        self.monitor_state = "starting"
        self._mon_thread = threading.Thread(target=self._monitor_supervisor, args=(fac,),
                                            name="nimbus-aec-monitor", daemon=True)
        self._mon_thread.start()

    def _default_monitor_factory(self):
        """A frames() source of what the speakers play (system output monitor)."""
        try:
            if self.ctx.platform == "win":
                mod = importlib.import_module(f"{__package__}.capture_win")
                return mod.SoundDeviceSource(self.ctx).loopback_source()
            mod = importlib.import_module(f"{__package__}.capture_linux")
            name = mod.monitor_of_default_sink()      # follows the default sink at each (re)open
            if not name:
                return None
            return mod.ParecSource(self.ctx, device=name, monitor=True, subscribe=False)
        except Exception as e:
            raise RuntimeError(f"system output monitor not available ({type(e).__name__}: {e})") from e

    def _monitor_supervisor(self, fac) -> None:
        """Keep a reference tap alive for as long as the stage runs. The tap dies
        when the user changes output device, sleeps the machine or restarts
        PipeWire; without this the AEC would silently lose its reference forever
        and TV / YouTube audio would leak through. Opening can block (pactl,
        PortAudio), which is why this is its own thread; stop() never waits on it
        for more than half a second."""
        delay = 0.5
        while not self._mon_stop.is_set():
            src = None
            try:
                src = fac()
            except Exception as e:
                self.monitor_state = f"unavailable: {type(e).__name__}: {e}"
                self.counters["monitor_errors"] += 1
            else:
                if src is None:
                    self.monitor_state = "unavailable"
            if src is not None:
                with self._mon_lock:
                    if self._mon_stop.is_set():
                        self._close_src(src)
                        return
                    self._mon_src = src
                self.monitor_state = "running"
                t0 = time.monotonic()
                self._monitor_loop(src)
                with self._mon_lock:
                    if self._mon_src is src:
                        self._mon_src = None
                self._close_src(src)
                if time.monotonic() - t0 > 30.0:
                    delay = 0.5                       # it was healthy for a while
                if self._mon_stop.is_set():
                    return
                self.counters["monitor_restarts"] += 1
            if self._mon_stop.wait(delay):
                return
            delay = min(delay * 2.0, 10.0)

    @staticmethod
    def _close_src(src) -> None:
        def c():
            try:
                src.close()
            except Exception:
                pass
        t = threading.Thread(target=c, name="nimbus-aec-monclose", daemon=True)
        t.start()
        t.join(1.5)                                   # a hung close must not wedge the supervisor

    def _monitor_loop(self, src) -> None:
        try:
            for fr in src.frames():
                if self._mon_stop.is_set():
                    break
                pcm = getattr(fr, "pcm", fr)
                t = getattr(fr, "t", None)
                self.feed_ref(pcm, t if (t and t > 0) else None)
                self.ref_ring.last_write_t = self._clock_now()
                self.counters["monitor_frames"] += 1
        except Exception as e:
            self.monitor_state = f"died: {type(e).__name__}"
            self.counters["monitor_errors"] += 1
        else:
            if not self._mon_stop.is_set():
                self.monitor_state = "ended"

    def _stop_monitor(self) -> None:
        self._mon_stop.set()
        with self._mon_lock:
            src, th = self._mon_src, self._mon_thread
            self._mon_src = self._mon_thread = None
        if src is not None:
            self._close_src(src)                      # wakes frames() so the thread can exit
        if th is not None:
            th.join(timeout=0.5)                      # daemon: never block shutdown
        self.monitor_state = "off"

    # -- delay -------------------------------------------------------------------------
    def estimate_now(self, snap: Optional[tuple[int, bytes]] = None) -> Optional[int]:
        """Cross-correlate recent mic against the reference ring. Returns the
        accepted delay (samples) or None. Safe to call from any thread."""
        if snap is None:
            snap = self._snapshot()
        if snap is None:
            return None
        start, mic = snap
        lo, hi = int(MIN_LAG_S * SR), int(MAX_LAG_S * SR)
        n = len(mic) // 2
        ref, cov = self.ref_ring.read(start - hi, n + hi - lo)
        if cov < 0.5:
            return None
        lag, conf = estimate_delay(mic, _to_bytes(ref), lo, hi)
        self.counters["estimates"] += 1
        if lag is None:
            self.counters["estimate_rejected"] += 1
            return None
        old = self.delay_samples
        if old is None:
            self.delay_samples = lag
        elif abs(lag - old) < SR // 100:
            self.delay_samples = int(round(0.7 * old + 0.3 * lag))    # EMA on small moves
        elif conf >= 0.5:
            self.delay_samples = lag                                  # confident jump
        self.delay_conf = conf
        self.ctx.bus.publish("aec.delay", {"delay_ms": self.delay_ms, "conf": conf})
        return self.delay_samples

    @property
    def delay_ms(self) -> Optional[float]:
        return None if self.delay_samples is None else self.delay_samples * 1000.0 / SR

    def _snapshot(self) -> Optional[tuple[int, bytes]]:
        h = list(self._hist)
        if len(h) < 20:                              # need >= 0.4 s
            return None
        h = h[-38:]                                  # <= 0.76 s, contiguous only
        run = [h[-1]]
        for item in reversed(h[:-1]):
            if item[0] + FRAME_SAMPLES == run[0][0]:
                run.insert(0, item)
            else:
                break
        if len(run) < 20:
            return None
        return run[0][0], b"".join(x[1] for x in run)

    def _trigger_estimate(self, now: float) -> None:
        if now - self._last_est_t < 1.0:
            return
        snap = self._snapshot()
        if snap is None:
            return
        self._last_est_t = now
        if self.ctx.cfg.test.sync:
            self.estimate_now(snap)
            return
        with self._est_lock:
            if self._est_busy:
                return
            self._est_busy = True

        def work():
            try:
                self.estimate_now(snap)
            except Exception:
                self.counters["estimate_errors"] += 1
            finally:
                self._est_busy = False
        threading.Thread(target=work, name="nimbus-aec-delay", daemon=True).start()

    # -- the hot path ----------------------------------------------------------------------
    def process(self, f: Frame) -> Optional[Frame]:
        if f is None:
            return None
        t_start = self._timer()
        try:
            out = self._process(f)
        except Exception as e:                       # never let AEC hurt the audio path
            self.counters["errors"] += 1
            self.last_error = f"{type(e).__name__}: {e}"
            return f
        if self._timer() - t_start > self.budget_s:
            self.counters["overruns"] += 1
            self._over_run += 1
            if self._over_run >= 8:                  # persistent: bypass for 2 s, then retry
                self._cool_until = f.t + 2.0
                self._over_run = 0
                self.counters["cooldowns"] += 1
                try:
                    self.backend.reset()
                except Exception:
                    pass
            return f
        self._over_run = 0
        return out

    def _process(self, f: Frame) -> Frame:
        c = self.counters
        c["frames"] += 1
        self.beat()
        if self.mode == "native":
            f.flags |= F_AEC
            return f
        if self.mode == "off" or self.bypass or f.t < self._cool_until or len(f.pcm) != FRAME_BYTES:
            c["bypassed"] += 1
            return f
        self.ctx.fault.hit("aec.process")
        idx = int(round(f.t * SR))
        self._hist.append((idx, f.pcm))
        self._frames_since_pub += 1
        d = self.delay_samples or 0
        far_a, cov = self.ref_ring.read(idx - d, FRAME_SAMPLES)
        out = f
        far_e = _energy(far_a) if cov >= 0.5 else 0.0
        active = far_e > _ACTIVE_RMS * _ACTIVE_RMS
        self._active_run = self._active_run + 1 if active else 0
        self._quiet_run = 0 if active else self._quiet_run + 1
        real = getattr(self.backend, "real", False)
        if real and (active or self._quiet_run < 20):
            near_a = _to_arr(f.pcm)
            res = self.backend.process(f.pcm, _to_bytes(far_a))
            res_a = _to_arr(res)
            e_in, e_out = _energy(near_a), _energy(res_a)
            if active and e_out > e_in * 1.2 + 1.0:  # diverged: keep the raw frame
                c["guard"] += 1
                self._guard_run += 1
                if self._guard_run >= 5:             # the filter is lost: restart it, do not keep feeding it
                    self._guard_run = 0
                    c["guard_resets"] += 1
                    self.backend.reset()
                    self.delay_samples = None
            elif len(res) == FRAME_BYTES:
                self._guard_run = 0
                out = Frame(f.seq, f.t, res, f.flags | F_AEC)
                if active:
                    self._p_in += 0.05 * (e_in - self._p_in)
                    self._p_out += 0.05 * (e_out - self._p_out)
                    self.erle_db = max(0.0, min(60.0, 10 * math.log10((self._p_in + 1.0) / (self._p_out + 1.0))))
        elif real:
            out = Frame(f.seq, f.t, f.pcm, f.flags | F_AEC)         # nothing playing: clean
        self._after(f, active)
        return out

    def _after(self, f: Frame, active: bool) -> None:
        """Delay (re)estimation and ERLE publishing; outside the audio math."""
        if self.delay_samples is None:
            if self._active_run >= 25:
                self._trigger_estimate(f.t)
        elif active and self._active_run >= 10 and self.counters["frames"] > 0 and \
                getattr(self.backend, "real", False):
            if self.erle_db < _ERLE_LOW_DB:
                if self._low_since is None:
                    self._low_since = f.t
                elif f.t - self._low_since >= _ERLE_LOW_S:
                    self._low_since = f.t
                    self.counters["reestimates"] += 1
                    self._trigger_estimate(f.t)
            else:
                self._low_since = None
        if self._frames_since_pub >= 25:
            self._frames_since_pub = 0
            self.ctx.bus.publish("aec.erle", {"erle_db": round(self.erle_db, 2), "delay_ms": self.delay_ms,
                                              "backend": self.backend.name, "mode": self.mode,
                                              "active": active, "overruns": self.counters["overruns"]})

    # -- health ----------------------------------------------------------------------------------
    def health(self) -> Health:
        if self.mode == "native":
            state = f"native:{self.native_source}"
        elif self.mode == "off" or self.bypass:
            state = "bypass"
        elif not getattr(self.backend, "real", False):
            state = "passthrough:" + (getattr(self.backend, "reason", "") or "no backend")
        else:
            state = f"soft:{self.backend.name}"
        ok = self._started and self.counters["errors"] < 50
        return Health(ok, state if self._started else "stopped", self._last_beat, dict(self.counters))
