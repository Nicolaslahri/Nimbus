"""Nimbus listening v2: frame VAD.

Stage ``vad`` (FrameStage). Takes 20 ms frames, publishes per-frame state on
``Vad.last`` (prob, is_speech, rms) and a coalesced (20 Hz) ``level`` bus topic
for the UI. Frames pass through unchanged.

Backends (protocol ``VadBackend.prob(pcm) -> float``):
  * ``SileroOnnx``  silero_vad v5 via onnxruntime (lazy import, optional). Re-frames
    20 ms input into 32 ms windows with a carry buffer.
  * ``EnergyVad``   adaptive RMS, with a steadiness check so a constant hum or TV
    tone is never "speech". This is the automatic fallback.
  * ``FakeVad``     scripted probabilities for tests.

Decision = hysteresis on the backend probability (on/off thresholds raised by a
bias while Nimbus is speaking and in media/game mode), with an energy gate used
as an extra *onset* floor only. The noise floor tracks minima over 30 s, never
adapts while speech is detected and cannot rise more than 10 %/min, so a steady
TV never becomes the floor.

Never blocks: model loading that needs a download runs on a daemon thread and
the stage starts on the energy fallback and hot-swaps; every backend call is
timed (3 ms budget) and a late or failing call reuses the previous probability.
"""
from __future__ import annotations

import array
import collections
import math
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Protocol, Sequence, Union, runtime_checkable

from .core import (FRAME_MS, SR, Config, Ctx, Frame, Health, Mode, StageBase,
                   register)

__all__ = ["VadBackend", "SileroOnnx", "EnergyVad", "FakeVad", "Reframer",
           "NoiseFloor", "VadState", "Vad", "SILERO_URL", "WINDOW_SAMPLES"]

SILERO_URL = ("https://github.com/snakers4/silero-vad/raw/v5.1.2/"
              "src/silero_vad/data/silero_vad.onnx")
WINDOW_SAMPLES = 512            # 32 ms at 16 kHz (silero v5 requirement)
_CONTEXT_SAMPLES = 64
_MODEL_FILE = "silero_vad.onnx"
_BUDGET_S = 0.003
_OVERRUN_FALLBACK = 10          # consecutive overruns before dropping to energy
_ERROR_FALLBACK = 5             # consecutive errors before dropping to energy
_LEVEL_HZ = 20.0
MAX_FROZEN_S = 60.0             # the noise floor keeps tracking through speech longer than this


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _samples(pcm: bytes) -> array.array:
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if array.array("H", [1]).tobytes()[0] != 1:      # big-endian host
        a.byteswap()
    return a


def pcm_rms(pcm: bytes) -> float:
    """RMS normalised to 0..1 (full scale = 1.0)."""
    a = _samples(pcm)
    n = len(a)
    if not n:
        return 0.0
    return math.sqrt(sum(x * x for x in a) / n) / 32768.0


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


@runtime_checkable
class VadBackend(Protocol):
    name: str

    def prob(self, pcm: bytes) -> float: ...


# --------------------------------------------------------------------------
# Reframing 20 ms -> 32 ms
# --------------------------------------------------------------------------
class Reframer:
    """Accumulates bytes and emits fixed windows. Nothing is ever dropped:
    ``fed == emitted * window_bytes + pending``."""

    def __init__(self, window_samples: int = WINDOW_SAMPLES):
        self.wb = window_samples * 2
        self._buf = bytearray()
        self.fed = 0
        self.emitted = 0

    @property
    def pending(self) -> int:
        return len(self._buf)

    def push(self, pcm: bytes) -> list[bytes]:
        self._buf += pcm
        self.fed += len(pcm)
        out = []
        while len(self._buf) >= self.wb:
            out.append(bytes(self._buf[: self.wb]))
            del self._buf[: self.wb]
            self.emitted += 1
        return out

    def reset(self) -> None:
        self._buf.clear()
        self.fed = 0
        self.emitted = 0


# --------------------------------------------------------------------------
# Noise floor
# --------------------------------------------------------------------------
class NoiseFloor:
    """Slow noise-floor tracker (all values are normalised RMS).

    * value = minimum of per-second minima over ``window_s``, never counting
      speech frames or digital silence;
    * drops immediately, rises at most ``rise_per_min`` (10 %) per minute;
    * frozen while speech is detected.
    """

    def __init__(self, ratio: float = 2.8, floor_min: float = 0.012, *,
                 window_s: float = 30.0, bucket_s: float = 1.0,
                 rise_per_min: float = 0.10):
        self.ratio = ratio
        self.floor_min = floor_min
        self.window_s = window_s
        self.bucket_s = bucket_s
        self.rise = 1.0 + rise_per_min
        self.reset()

    def reset(self) -> None:
        self.value: Optional[float] = None      # None until first calibration
        self._buckets: collections.deque = collections.deque()   # (t_end, min)
        self._cur_min = math.inf
        self._cur_t0: Optional[float] = None
        self._last_t: Optional[float] = None
        self._speech_t0: Optional[float] = None

    @property
    def gate(self) -> float:
        return max(self.ratio * (self.value or 0.0), self.floor_min)

    def update(self, t: float, rms: float, speech: bool) -> float:
        dt = 0.0
        if self._last_t is not None:
            dt = t - self._last_t
            if dt < 0 or dt > 5.0:               # gap or clock jump: do not integrate
                dt = 0.0
                self._cur_t0 = t
        self._last_t = t
        if self._cur_t0 is None:
            self._cur_t0 = t
        if not speech:
            self._speech_t0 = None
        elif self._speech_t0 is None:
            self._speech_t0 = t
        # "speech" freezes the floor, except before the first calibration (steady noise above
        # floor_min would read as speech, freeze the floor and never end) and when it has lasted
        # longer than any sentence (the min over one-second buckets still finds the quiet gaps)
        frozen = speech and self.value is not None and t - (self._speech_t0 or t) < MAX_FROZEN_S
        if frozen or rms < 1e-5:
            return self.value or 0.0
        if rms < self._cur_min:
            self._cur_min = rms
        if t - self._cur_t0 >= self.bucket_s:
            self._buckets.append((t, self._cur_min))
            self._cur_min = math.inf
            self._cur_t0 = t
        while self._buckets and self._buckets[0][0] < t - self.window_s:
            self._buckets.popleft()
        cand = min([b[1] for b in self._buckets] + [self._cur_min])
        if self.value is None:
            if self._buckets:                    # first full bucket calibrates
                self.value = cand
            return self.value or 0.0
        if cand <= self.value:
            self.value = cand
        elif dt > 0:
            self.value = min(cand, max(self.value, 1e-4) * self.rise ** (dt / 60.0))
        return self.value


# --------------------------------------------------------------------------
# Backends
# --------------------------------------------------------------------------
class FakeVad:
    """Scripted probabilities: one value per prob() call. After the script ends
    the last value repeats (or it loops with ``loop=True``). ``script`` may also
    be a callable(call_index) -> float."""
    name = "fake"

    def __init__(self, script: Union[Sequence[float], Callable[[int], float]] = (0.0,),
                 *, loop: bool = False):
        self.script = script
        self.loop = loop
        self.calls = 0
        self.pcm_bytes = 0

    def prob(self, pcm: bytes) -> float:
        i = self.calls
        self.calls += 1
        self.pcm_bytes += len(pcm)
        if callable(self.script):
            return float(self.script(i))
        if not self.script:
            return 0.0
        if i >= len(self.script):
            i = i % len(self.script) if self.loop else len(self.script) - 1
        return float(self.script[i])

    def reset(self) -> None:
        self.calls = 0


class EnergyVad:
    """Adaptive-RMS pseudo-probability. Used as fallback and as test backend.

    prob = logistic(ln(rms / gate)) with its own NoiseFloor; a steadiness check
    (very low envelope variation over ~0.6 s) caps the probability so a constant
    hum / TV tone / fan cannot read as speech."""
    name = "energy"

    def __init__(self, ratio: float = 2.8, floor_min: float = 0.012, *,
                 steady_cv: float = 0.05, steady_frames: int = 30):
        self.floor = NoiseFloor(ratio, floor_min)
        self.steady_cv = steady_cv
        self._hist: collections.deque = collections.deque(maxlen=steady_frames)
        self._t = 0.0
        self._speech = False
        self._last = 0.0

    def reset(self) -> None:
        self._hist.clear()
        self._speech = False
        self._last = 0.0

    def prob(self, pcm: bytes) -> float:
        n = len(pcm) // 2
        if not n:
            return self._last
        rms = pcm_rms(pcm)
        self._t += n / SR
        self.floor.update(self._t, rms, self._speech)
        self._hist.append(rms)
        x = rms / self.floor.gate
        p = _sigmoid(3.5 * (math.log(max(x, 1e-6)) - math.log(1.4)))
        h = self._hist
        if h.maxlen and len(h) == h.maxlen:
            mean = sum(h) / len(h)
            if mean > 1e-6:
                var = sum((v - mean) ** 2 for v in h) / len(h)
                if math.sqrt(var) / mean < self.steady_cv:
                    p = min(p, 0.25)
        self._speech = p > 0.5
        self._last = p
        return p


class SileroOnnx:
    """silero_vad v5 ONNX. 32 ms windows (512 samples + 64 context) re-framed
    from whatever sizes arrive. ``prob`` returns the max over the windows that
    completed in this call, or the previous value if none did.

    ``infer`` (window_samples:array('h') -> float) replaces the ONNX session;
    tests use it so onnxruntime is not required."""
    name = "silero"

    def __init__(self, session=None, *, infer: Optional[Callable[[array.array], float]] = None):
        self._session = session
        self._infer_override = infer
        self.re = Reframer()
        self._last = 0.0
        self._np = None
        self._state = None
        self._ctx = None
        if infer is None:
            self._init_np()

    @classmethod
    def load(cls, model_path: Union[str, Path]) -> "SileroOnnx":
        """Raises on any problem (missing deps, bad file). Warms the model up."""
        try:
            import onnxruntime as ort          # lazy, optional
        except Exception as e:
            raise RuntimeError(f"onnxruntime not installed ({e})") from e
        so = ort.SessionOptions()
        so.intra_op_num_threads = 1
        so.inter_op_num_threads = 1
        sess = ort.InferenceSession(str(model_path), sess_options=so,
                                    providers=["CPUExecutionProvider"])
        m = cls(sess)
        m.prob(bytes(WINDOW_SAMPLES * 2))      # warm-up
        m.reset()
        return m

    def _init_np(self) -> None:
        import numpy as np                     # lazy
        self._np = np
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._ctx = np.zeros((1, _CONTEXT_SAMPLES), dtype=np.float32)

    def reset(self) -> None:
        self.re.reset()
        self._last = 0.0
        if self._np is not None:
            self._init_np()

    def _infer(self, win: bytes) -> float:
        a = _samples(win)
        if self._infer_override is not None:
            return float(self._infer_override(a))
        np = self._np
        x = np.frombuffer(a, dtype=np.int16).astype(np.float32) / 32768.0
        inp = np.concatenate([self._ctx, x[None, :]], axis=1)
        out, st = self._session.run(None, {"input": inp, "state": self._state,
                                           "sr": np.array(SR, dtype=np.int64)})
        self._state = st
        self._ctx = inp[:, -_CONTEXT_SAMPLES:]
        return float(out.reshape(-1)[0])

    def prob(self, pcm: bytes) -> float:
        best = None
        for w in self.re.push(pcm):
            p = self._infer(w)
            best = p if best is None else max(best, p)
        if best is not None:
            self._last = best
        return self._last


# --------------------------------------------------------------------------
# Model file handling
# --------------------------------------------------------------------------
def download_model(dest: Path, url: str = SILERO_URL, timeout: float = 15.0) -> Path:
    """Download once to ``dest`` (atomic). Raises on failure. Sanity-checks size."""
    import urllib.request
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    with urllib.request.urlopen(url, timeout=timeout) as r:      # nosec - fixed URL
        data = r.read(16 * 1024 * 1024 + 1)
    if not (200_000 < len(data) < 16 * 1024 * 1024):
        raise RuntimeError(f"unexpected model size {len(data)}")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    return dest


@dataclass(slots=True)
class VadState:
    seq: int = -1
    prob: float = 0.0
    is_speech: bool = False
    rms: float = 0.0
    gate: float = 0.0
    bias: float = 0.0


def _parse_mode(v) -> Optional[Mode]:
    if isinstance(v, Mode):
        return v
    if isinstance(v, str):
        for m in Mode:
            if v.lower() in (m.value, m.name.lower()):
                return m
    return None


# --------------------------------------------------------------------------
# The stage
# --------------------------------------------------------------------------
@register("vad")
class Vad(StageBase):
    name = "vad"

    def __init__(self, ctx: Optional[Ctx] = None, *, backend: Optional[VadBackend] = None,
                 silero_factory: Optional[Callable[[Optional[Path]], VadBackend]] = None,
                 allow_download: bool = True, gate: bool = True,
                 perf: Optional[Callable[[], float]] = None, budget_s: float = _BUDGET_S):
        super().__init__(ctx)
        self._injected = backend
        self._factory = silero_factory
        self.allow_download = allow_download
        self.use_gate = gate
        self._perf = perf or time.perf_counter
        self.budget_s = budget_s
        self.backend: Optional[VadBackend] = backend
        self._pending: Optional[VadBackend] = None
        self.status = "vad: starting"
        self.error = ""
        self.last = VadState()
        self.floor = NoiseFloor()
        self.speech = False
        self.tts = False
        self.mode = Mode.ACTIVE
        self._prev_prob = 0.0
        self._overruns = 0
        self._errors = 0
        self._next_pub = -1e9
        self._unsubs: list[Callable[[], None]] = []
        self._dl_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    # -- config / bias ------------------------------------------------
    @property
    def cfg(self):
        return (self.ctx.cfg if self.ctx else Config()).vad

    @property
    def bias(self) -> float:
        b = 0.1 if self.tts else 0.0
        if self.mode in (Mode.MEDIA, Mode.GAME):
            b += 0.1
        return b

    def thresholds(self) -> tuple[float, float]:
        c = self.cfg
        b = self.bias
        on = min(0.95, c.on + b)
        off = min(on - 0.05, c.off + b)
        return on, off

    def set_tts(self, active: bool) -> None:
        self.tts = bool(active)

    def set_mode(self, mode) -> None:
        m = _parse_mode(mode)
        if m is not None:
            self.mode = m

    # -- lifecycle ----------------------------------------------------
    def start(self, ctx: Ctx) -> None:
        super().start(ctx)
        c = self.cfg
        self.floor = NoiseFloor(c.floor_ratio, c.floor_min)
        self._unsub_all()
        try:
            self._unsubs = [
                ctx.bus.subscribe("tts.start", lambda p: self.set_tts(True)),
                ctx.bus.subscribe("tts.end", lambda p: self.set_tts(False)),
                ctx.bus.subscribe("mode.changed", lambda p: self.set_mode(
                    p.get("mode") if isinstance(p, dict) else p)),
            ]
        except Exception:
            self.counters["sub_error"] += 1
        if "vad" not in ctx.beats.names():
            ctx.beats.register("vad", 3.0, self.restart)
        self._select_backend()
        self.reset()

    def stop(self) -> None:
        self._unsub_all()
        super().stop()

    def _unsub_all(self) -> None:
        for u in self._unsubs:
            try:
                u()
            except Exception:
                pass
        self._unsubs = []

    def reset(self) -> None:
        self.speech = False
        self._prev_prob = 0.0
        self._overruns = self._errors = 0
        self.last = VadState(seq=self.last.seq)
        for b in (self.backend,):
            r = getattr(b, "reset", None)
            if r:
                try:
                    r()
                except Exception:
                    self.counters["reset_error"] += 1

    def restart(self, level: int = 0) -> None:
        """Supervisor hook. 0 = reset; >=1 = re-select backend, forget the floor."""
        self.reset()
        if level >= 1:
            self.floor.reset()
            self._pending = None
            self._select_backend()

    # -- backend selection --------------------------------------------
    def model_path(self) -> Optional[Path]:
        p = getattr(self.cfg, "model_path", "") or os.environ.get("NIMBUS_VAD_MODEL", "")
        if p:
            return Path(p).expanduser()
        if self.ctx is None:
            return None
        d = self.ctx.dirs.cache
        if "nimbus" not in d.parts:
            d = d / "nimbus"
        return d / _MODEL_FILE

    def _energy(self, fallback: bool) -> VadBackend:
        c = self.cfg
        self.status = "vad: energy fallback" if fallback else "vad: energy"
        return EnergyVad(c.floor_ratio, c.floor_min)

    def _select_backend(self) -> None:
        if self._injected is not None:
            self.backend = self._injected
            self.status = f"vad: {getattr(self._injected, 'name', 'custom')}"
            return
        if str(self.cfg.engine).lower() == "energy":
            self.backend = self._energy(False)
            return
        path = self.model_path()
        try:
            if self._factory is not None:
                self.backend = self._factory(path)
            elif path is not None and path.is_file():
                self.backend = SileroOnnx.load(path)
            else:
                raise FileNotFoundError(f"silero model not found at {path}")
            self.status = "vad: silero"
            self.error = ""
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            self.backend = self._energy(True)
            self.counters["load_failed"] += 1
            if (self._factory is None and self.allow_download and path is not None
                    and not path.is_file() and self._onnx_available()):
                self._start_download(path)

    @staticmethod
    def _onnx_available() -> bool:
        import importlib.util
        try:
            return (importlib.util.find_spec("onnxruntime") is not None
                    and importlib.util.find_spec("numpy") is not None)
        except Exception:
            return False

    def _start_download(self, path: Path) -> None:
        if self._dl_thread is not None and self._dl_thread.is_alive():
            return

        def run():
            try:
                download_model(path)
                self._pending = SileroOnnx.load(path)
            except Exception as e:
                self.error = f"download failed: {type(e).__name__}: {e}"
                self.counters["download_failed"] += 1
        self._dl_thread = threading.Thread(target=run, name="vad-model-dl", daemon=True)
        self._dl_thread.start()

    def _to_energy_fallback(self, why: str) -> None:
        self.error = why
        self.counters["fallback"] += 1
        self.backend = self._energy(True)
        self._overruns = self._errors = 0

    # -- per frame ----------------------------------------------------
    def process(self, f: Frame) -> Optional[Frame]:
        ctx = self.ctx
        if ctx is None:
            return f
        try:
            self._process(f, ctx)
        except Exception as e:                       # a frame stage never raises
            self.counters["process_error"] += 1
            self.error = f"{type(e).__name__}: {e}"
        try:
            ctx.beats.beat("vad")
            self._last_beat = ctx.clock.now()
        except Exception:
            pass
        return f

    def _process(self, f: Frame, ctx: Ctx) -> None:
        if self._pending is not None:                # hot-swap a freshly loaded model
            self.backend, self._pending = self._pending, None
            self.status, self.error = "vad: silero", ""
            self.reset()
        pcm = f.pcm
        rms = pcm_rms(pcm)
        prob = self._prev_prob
        b = self.backend
        if b is not None:
            t0 = self._perf()
            try:
                ctx.fault.hit("vad.process")
                p = float(b.prob(pcm))
                if p != p:                           # NaN
                    raise ValueError("nan prob")
                ok = True
            except Exception as e:
                ok = False
                prob = self._prev_prob * 0.5     # never freeze a stale "speech" on errors
                self._errors += 1
                self.counters["backend_error"] += 1
                if self._errors >= _ERROR_FALLBACK and getattr(b, "name", "") != "energy":
                    self._to_energy_fallback(f"{type(e).__name__}: {e}")
            if ok:
                self._errors = 0
                prob = min(1.0, max(0.0, p))      # a late answer is still a valid one
                if self._perf() - t0 > self.budget_s:
                    self.counters["overrun"] += 1
                    self._overruns += 1
                    if (self._overruns >= _OVERRUN_FALLBACK
                            and getattr(b, "name", "") not in ("energy", "fake")):
                        self._to_energy_fallback("backend too slow")
                else:
                    self._overruns = 0
        self._prev_prob = prob

        on, off = self.thresholds()
        gate = self.floor.gate
        if not self.speech:
            if prob >= on and (not self.use_gate or rms > gate):
                self.speech = True
        elif prob < off:
            self.speech = False
        self.floor.update(f.t, rms, self.speech)
        self.last = VadState(f.seq, prob, self.speech, rms, gate, self.bias)
        self._publish_level(f, ctx)

    def _publish_level(self, f: Frame, ctx: Ctx) -> None:
        step = 1.0 / _LEVEL_HZ
        if self._next_pub - step - 1e-9 <= f.t < self._next_pub - 1e-9:
            return
        # fixed 50 ms grid (a clock jump re-anchors it)
        self._next_pub = (self._next_pub + step) if f.t < self._next_pub + step else f.t + step
        s = self.last
        db = 20.0 * math.log10(max(s.rms, 1e-6))
        try:
            ctx.bus.publish("level", {"rms": s.rms, "level": min(1.0, max(0.0, (db + 60.0) / 60.0)),
                                      "prob": s.prob, "speech": s.is_speech, "t": f.t})
        except Exception:
            self.counters["publish_error"] += 1

    def state_for(self, seq: int) -> Optional[VadState]:
        """Side-channel lookup: the state computed for frame ``seq`` (only the
        latest frame is kept, so call right after process())."""
        return self.last if self.last.seq == seq else None

    def health(self) -> Health:
        ok = self._started and self.backend is not None
        st = self.status + (f" ({self.error})" if self.error and "fallback" in self.status else "")
        return Health(ok, st if self._started else "stopped", self._last_beat, dict(self.counters))
