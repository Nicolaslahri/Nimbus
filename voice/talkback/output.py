"""Talkback audio output: a low-latency Sink with instant stop, volume, device selection and a PCM tap.

SpeakerSink(Sink) writes mono s16le in short blocks to a PcmBackend:
  SoundDeviceBackend  PortAudio through the sounddevice package (WASAPI on Windows, the default on Linux)
  PipeBackend         a pw-play / paplay child process fed on stdin (Linux without PortAudio)
Both are loaded lazily, so importing this module touches no audio library and tests use FakeBackend.

stop() is safe from any thread: it sets a flag the write loop checks every block and aborts the backend, so the
sound cuts within one device buffer. A stopped sink is reusable; the next write() starts clean.
"""
from __future__ import annotations

import array
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

from .core import Audio, Sink

WIN = sys.platform == "win32"
BLOCK_S = 0.04          # write granularity: also the worst-case extra stop latency on top of the device buffer
PIPE_BYTES = 65536


# ---------------------------------------------------------------------------------------------- PCM helpers

def scale_s16(pcm: bytes, gain: float) -> bytes:
    """Multiply s16le samples by gain (clipped). gain 1.0 returns the bytes untouched."""
    if gain >= 0.999 and gain <= 1.001:
        return pcm
    n = len(pcm) // 2
    a = array.array("h")
    a.frombytes(pcm[: n * 2])
    if sys.byteorder == "big":
        a.byteswap()
    if gain <= 0.0:
        a = array.array("h", bytes(n * 2))
    else:
        a = array.array("h", [max(-32768, min(32767, int(s * gain))) for s in a])
    if sys.byteorder == "big":
        a.byteswap()
    return a.tobytes()


def resample_s16(pcm: bytes, src: int, dst: int) -> bytes:
    """Linear-interpolation resample of mono s16le. Good enough for speech sent to a device that insists on a rate."""
    if src == dst or not pcm:
        return pcm
    n = len(pcm) // 2
    a = array.array("h")
    a.frombytes(pcm[: n * 2])
    m = max(1, int(n * dst / src))
    out = array.array("h", bytes(m * 2))
    step = (n - 1) / (m - 1) if m > 1 else 0.0
    for i in range(m):
        p = i * step
        j = int(p)
        f = p - j
        k = j + 1 if j + 1 < n else j
        out[i] = int(a[j] * (1.0 - f) + a[k] * f)
    return out.tobytes()


# ---------------------------------------------------------------------------------------------- devices

@dataclass(frozen=True)
class OutputDevice:
    id: str            # what goes in config.json "output_device": an index (sounddevice) or a node/sink name (pipe)
    name: str          # shown in the picker
    default: bool = False


def _run(cmd: List[str], timeout: float = 3.0) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def list_output_devices(runner: Callable[[List[str]], str] = _run, sd=None) -> List[OutputDevice]:
    """Output devices for the settings picker. Never raises; an empty list means 'use the default'."""
    out: List[OutputDevice] = []
    try:
        if sd is None:
            import sounddevice as sd  # type: ignore
        default_out = sd.default.device[1] if hasattr(sd.default, "device") else None
        hostapis = sd.query_hostapis()
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_output_channels", 0) <= 0:
                continue
            api = hostapis[d["hostapi"]]["name"] if 0 <= d.get("hostapi", -1) < len(hostapis) else ""
            if WIN and "WASAPI" not in api and any("WASAPI" in h["name"] for h in hostapis):
                continue        # one entry per physical device: the WASAPI one
            out.append(OutputDevice(str(i), d["name"], i == default_out))
        if out:
            return out
    except Exception:
        pass
    if not WIN:
        default_sink = runner(["pactl", "get-default-sink"]).strip()
        for line in runner(["pactl", "list", "short", "sinks"]).splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                out.append(OutputDevice(parts[1], parts[1], parts[1] == default_sink))
    return out


def resolve_device(spec: Optional[str], devices: List[OutputDevice]) -> Optional[str]:
    """Map the config value to a backend device id, or None for the system default. Unknown values give None."""
    if spec is None:
        return None
    s = str(spec).strip()
    if not s or s.lower() == "default":
        return None
    for d in devices:
        if s == d.id:
            return d.id
    low = s.lower()
    for d in devices:
        if low == d.name.lower():
            return d.id
    for d in devices:
        if low in d.name.lower():
            return d.id
    return None


# ---------------------------------------------------------------------------------------------- backends

class PcmBackend:
    """Raw mono s16le output. write() blocks until the device accepts the bytes; abort() may be called from any thread."""
    latency = 0.05          # seconds from write to sound, for drain estimates

    def open(self, rate: int, device: Optional[str]) -> int:
        """Open and return the rate actually in use (may differ from `rate`; the sink resamples)."""
        raise NotImplementedError

    def write(self, data: bytes) -> None: ...
    def abort(self) -> None: ...
    def close(self) -> None: ...

    @property
    def pid(self) -> Optional[int]:
        return None


class SoundDeviceBackend(PcmBackend):
    latency = 0.06

    def __init__(self, sd=None):
        self._sd = sd
        self._stream = None
        self._rate = 0
        self._dev = None
        self._lock = threading.Lock()

    def _lib(self):
        if self._sd is None:
            import sounddevice as sd  # type: ignore
            self._sd = sd
        return self._sd

    def open(self, rate: int, device: Optional[str]) -> int:
        sd = self._lib()
        self._dev = int(device) if device is not None and str(device).isdigit() else device
        tries = [rate]
        try:
            dflt = int(sd.query_devices(self._dev, "output")["default_samplerate"])
            if dflt != rate:
                tries.append(dflt)
        except Exception:
            pass
        last: Optional[Exception] = None
        for r in tries:
            try:
                self._open_stream(r)
                self._rate = r
                return r
            except Exception as e:
                last = e
        raise RuntimeError(f"cannot open output device: {last}")

    def _open_stream(self, rate: int) -> None:
        sd = self._lib()
        kw = {}
        if WIN and hasattr(sd, "WasapiSettings"):
            try:
                kw["extra_settings"] = sd.WasapiSettings(auto_convert=True)
            except Exception:
                pass
        s = sd.RawOutputStream(samplerate=rate, channels=1, dtype="int16", device=self._dev, latency="low", **kw)
        s.start()
        with self._lock:
            self._stream = s
        try:
            self.latency = float(s.latency) or self.latency
        except Exception:
            pass

    def write(self, data: bytes) -> None:
        s = self._stream
        if s is None:
            raise RuntimeError("output not open")
        if not s.active:
            s.start()
        s.write(data)

    def abort(self) -> None:
        s = self._stream
        if s is not None:
            try:
                s.abort()           # drops buffered audio; a blocked write() returns or raises
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            s, self._stream = self._stream, None
        if s is not None:
            for fn in (s.abort, s.close):
                try:
                    fn()
                except Exception:
                    pass


class PipeBackend(PcmBackend):
    """pw-play (or paplay) reading raw PCM on stdin. Killed on stop, respawned on the next write."""
    latency = 0.12

    def __init__(self, tool: Optional[str] = None, popen=subprocess.Popen, which=shutil.which):
        self._popen, self._which = popen, which
        self.tool = tool or ("pw-play" if which("pw-play") else "paplay" if which("paplay") else None)
        self._rate, self._dev = 24000, None
        self._proc = None
        self._lock = threading.Lock()

    def command(self) -> List[str]:
        if self.tool is None:
            raise RuntimeError("no pw-play or paplay found")
        if self.tool == "paplay":
            cmd = ["paplay", "--raw", f"--rate={self._rate}", "--channels=1", "--format=s16le", "--latency-msec=60"]
            if self._dev:
                cmd.append(f"--device={self._dev}")
            return cmd
        cmd = [self.tool, "--raw", "--rate", str(self._rate), "--channels", "1", "--format", "s16",
               "--latency", "60ms", "--media-role", "Assistant"]
        if self._dev:
            cmd += ["--target", str(self._dev)]
        return cmd + ["-"]

    def open(self, rate: int, device: Optional[str]) -> int:
        self._rate, self._dev = rate, device
        self._spawn()
        return rate

    def _spawn(self):
        p = self._popen(self.command(), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        bufsize=0)
        with self._lock:
            self._proc = p
        return p

    def write(self, data: bytes) -> None:
        p = self._proc
        if p is None or p.poll() is not None:
            p = self._spawn()
        p.stdin.write(data)

    def abort(self) -> None:
        with self._lock:
            p, self._proc = self._proc, None
        if p is not None:
            for fn in (p.kill, lambda: p.stdin.close(), p.wait):
                try:
                    fn()
                except Exception:
                    pass

    def close(self) -> None:
        with self._lock:
            p, self._proc = self._proc, None
        if p is None:
            return
        try:
            p.stdin.close()
            p.wait(timeout=2)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

    @property
    def pid(self) -> Optional[int]:
        p = self._proc
        return getattr(p, "pid", None)


def choose_backend(prefer: Optional[str] = None) -> PcmBackend:
    """prefer / $NIMBUS_TTS_BACKEND: 'sounddevice' | 'pipe'. Default: sounddevice if importable, else a pipe tool."""
    prefer = (prefer or os.environ.get("NIMBUS_TTS_BACKEND") or "").lower()
    if prefer in ("pipe", "pw-play", "paplay") and not WIN:
        return PipeBackend(None if prefer == "pipe" else prefer)
    if prefer != "sounddevice" and not WIN:
        try:
            import sounddevice  # noqa: F401
        except Exception:
            return PipeBackend()
    return SoundDeviceBackend()


# ---------------------------------------------------------------------------------------------- the sink

class SpeakerSink(Sink):
    """Sink for SpeechQueue. `pcm_tap(pcm, rate, t_play)` gets every block (echo reference for the listener)."""

    def __init__(self, backend: Optional[PcmBackend] = None, backend_factory: Callable[[], PcmBackend] = choose_backend,
                 devices: Optional[Callable[[], List[OutputDevice]]] = None,
                 pcm_tap: Optional[Callable[[bytes, int, float], None]] = None,
                 clock: Callable[[], float] = time.monotonic):
        self._backend = backend
        self._factory = backend_factory
        self._devices = devices or list_output_devices
        self.pcm_tap = pcm_tap
        self._clock = clock
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._device_spec: Optional[str] = None
        self._rate = 24000
        self._opened = False
        self._play_end = 0.0
        self._volume = 1.0

    # -- Sink API
    def open(self, device: Optional[str] = None) -> None:
        """Record the device; the stream itself opens on the first write so a disabled talkback costs nothing."""
        with self._lock:
            if self._opened and device != self._device_spec:
                self._close_backend()
            self._device_spec = device

    def _ensure_open(self, rate: int) -> None:
        with self._lock:
            if self._opened:
                return
            if self._backend is None:
                self._backend = self._factory()
            dev = resolve_device(self._device_spec, self._devices()) if self._device_spec else None
            self._rate = self._backend.open(rate, dev)
            self._opened = True

    def write(self, audio: Audio) -> None:
        self._stop.clear()
        self._ensure_open(audio.rate)
        pcm = audio.pcm
        if audio.rate != self._rate:
            pcm = resample_s16(pcm, audio.rate, self._rate)
        step = max(2, int(self._rate * BLOCK_S) * 2)
        for i in range(0, len(pcm), step):
            if self._stop.is_set():
                return
            block = pcm[i:i + step]
            t_play = max(self._clock(), self._play_end)
            tap = self.pcm_tap
            if tap is not None:
                try:
                    tap(block, self._rate, t_play + self._backend.latency)
                except Exception:
                    pass
            self._play_end = t_play + len(block) / 2 / self._rate
            try:
                self._backend.write(scale_s16(block, self._volume))
            except Exception:
                if self._stop.is_set():
                    return              # stop() aborted the device under us: expected
                self._reset_after_error()
                raise

    def stop(self) -> None:
        self._stop.set()
        b = self._backend
        if b is not None and self._opened:
            b.abort()
        self._play_end = 0.0
        if isinstance(b, PipeBackend):
            with self._lock:
                self._opened = False    # the child was killed; reopen on the next write

    def set_volume(self, volume: float) -> None:
        self._volume = max(0.0, min(1.0, float(volume)))

    def drain(self) -> None:
        b = self._backend
        lat = b.latency if b is not None else 0.0
        while not self._stop.is_set():
            left = self._play_end + lat - self._clock()
            if left <= 0:
                return
            self._stop.wait(min(left, 0.05))

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            self._close_backend()

    # -- internals
    def _close_backend(self) -> None:
        if self._backend is not None:
            try:
                self._backend.close()
            except Exception:
                pass
        self._opened = False

    def _reset_after_error(self) -> None:
        with self._lock:
            self._close_backend()       # a dead device or killed child: reopen from scratch on the next write

    @property
    def backend_pid(self) -> Optional[int]:
        return self._backend.pid if self._backend is not None else None


# ---------------------------------------------------------------------------------------------- test double

class FakeBackend(PcmBackend):
    """Records what would be played. Nothing here touches a sound card. block_s makes write() take real time."""

    def __init__(self, rate: Optional[int] = None, block_s: float = 0.0, fail_open: int = 0):
        self.rate_override, self.block_s, self.fail_open = rate, block_s, fail_open
        self.writes: List[bytes] = []
        self.opened: List[tuple] = []
        self.aborts = 0
        self.closed = 0
        self._abort = threading.Event()
        self._lock = threading.Lock()

    def open(self, rate: int, device: Optional[str]) -> int:
        self.opened.append((rate, device))
        if self.fail_open > 0:
            self.fail_open -= 1
            raise RuntimeError("no device")
        self._abort.clear()
        return self.rate_override or rate

    def write(self, data: bytes) -> None:
        self._abort.clear()             # like a real stream, a write after abort() starts it again
        if self.block_s and self._abort.wait(self.block_s):
            raise RuntimeError("aborted")
        with self._lock:
            self.writes.append(data)

    def abort(self) -> None:
        self.aborts += 1
        self._abort.set()

    def close(self) -> None:
        self.closed += 1

    @property
    def bytes_written(self) -> int:
        with self._lock:
            return sum(len(w) for w in self.writes)
