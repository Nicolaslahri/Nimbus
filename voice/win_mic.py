"""Windows microphone capture for voice/listen.py (sounddevice / PortAudio), kept free of heavy imports so it can be tested.

SDProc imitates the parts of a `parec` Popen that listen.py uses (stdout.read, terminate, wait) and delivers 16 kHz mono
s16le bytes whatever the device does natively. It also lists the DLL folders that pip's CUDA wheels use.
"""
import glob
import os
import queue
import subprocess
import sys

RATE = 16000


def resample_s16(data: bytes, src_rate: int, dst_rate: int = RATE) -> bytes:
    """Linear-interpolating resample of mono s16le bytes (device rate to 16 kHz). Good enough for speech recognition."""
    import numpy as np
    if src_rate == dst_rate or not data:
        return data
    a = np.frombuffer(data[:len(data) // 2 * 2], np.int16).astype(np.float32)
    n = int(round(a.size * dst_rate / src_rate))
    if n <= 1:
        return b""
    x = np.linspace(0, a.size - 1, n)
    return np.interp(x, np.arange(a.size), a).astype(np.int16).tobytes()


def downmix_s16(data: bytes, channels: int) -> bytes:
    """Average interleaved s16le channels to mono."""
    import numpy as np
    if channels <= 1:
        return data
    a = np.frombuffer(data[:len(data) // (2 * channels) * 2 * channels], np.int16).reshape(-1, channels)
    return a.astype(np.int32).mean(axis=1).astype(np.int16).tobytes()


def parse_device(value):
    """NIMBUS_MIC: empty means the default, digits mean a device index, anything else a name (sounddevice matches substrings)."""
    value = (value or "").strip()
    if not value:
        return None
    return int(value) if value.isdigit() else value


def cuda_dll_dirs(venvs, prefix=None):
    """Folders holding the cuBLAS/cuDNN DLLs from pip's nvidia-* wheels (site-packages\\nvidia\\*\\bin)."""
    roots = [v for v in venvs if v]
    if prefix:
        roots.append(prefix)
    found = []
    seen = set()
    for v in roots:
        for pat in (("Lib", "site-packages", "nvidia", "*", "bin"), ("lib", "site-packages", "nvidia", "*", "bin")):
            for d in sorted(glob.glob(os.path.join(v, *pat))):
                key = os.path.normcase(os.path.normpath(d))  # NTFS: 'Lib' and 'lib' are the same folder
                if key not in seen:
                    seen.add(key)
                    found.append(d)
    return found


class SDProc:
    """A sounddevice input stream that looks like parec's stdout. Opens at 16 kHz mono when the device allows it
    (MME/WASAPI shared mode often resamples for us); otherwise at the device's own rate and channels, converted here."""

    MAX_QUEUE = 400  # chunks; a stalled reader loses the oldest audio instead of eating memory

    def __init__(self, latency_ms, sd=None, device=None):
        if sd is None:
            import sounddevice as sd
        self.sd = sd
        self.q = queue.Queue(self.MAX_QUEUE)
        self.buf = bytearray()
        self.closed = False
        self.dead = False
        self.stdout = self
        self.src_rate, self.channels = RATE, 1
        if device is None:
            device = parse_device(os.environ.get("NIMBUS_MIC"))
        self.stream = None
        try:
            self.stream = self._open(device, RATE, 1, latency_ms)
        except Exception as first:  # noqa: BLE001  (PortAudioError: invalid sample rate / channel count)
            try:
                info = sd.query_devices(device, "input")
                rate = int(info["default_samplerate"]) or 48000
                ch = max(1, min(int(info["max_input_channels"]) or 1, 2))
                self.stream = self._open(device, rate, ch, latency_ms)
                self.src_rate, self.channels = rate, ch
            except Exception:  # noqa: BLE001
                raise first
        self.stream.start()

    def _open(self, device, rate, channels, latency_ms):
        return self.sd.RawInputStream(samplerate=rate, channels=channels, dtype="int16", device=device,
                                      blocksize=max(1, rate * latency_ms // 1000), callback=self._cb)

    def _cb(self, indata, frames, t, status):
        data = bytes(indata)
        if self.channels > 1:
            data = downmix_s16(data, self.channels)
        if self.src_rate != RATE:
            data = resample_s16(data, self.src_rate)
        try:
            self.q.put_nowait(data)
        except queue.Full:
            try:
                self.q.get_nowait()  # drop the oldest
                self.q.put_nowait(data)
            except (queue.Empty, queue.Full):
                pass

    def _alive(self):
        try:
            return bool(self.stream.active)
        except Exception:  # noqa: BLE001
            return False

    def read(self, n=-1):
        if n is None or n < 0:  # whatever is left
            while not self.q.empty():
                self.buf.extend(self.q.get_nowait())
            out = bytes(self.buf)
            self.buf.clear()
            return out
        while len(self.buf) < n:
            if self.closed and self.q.empty():
                break
            try:
                self.buf.extend(self.q.get(timeout=0.1))
            except queue.Empty:
                # the device went away (headset unplugged, driver reset): end the stream rather than block forever
                if not self.closed and not self._alive():
                    self.dead = True
                    break
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def terminate(self):
        self.closed = True
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:  # noqa: BLE001
            pass

    def wait(self):
        pass


def gpu_name(run=subprocess.run) -> str:
    """Name of the first NVIDIA GPU (nvidia-smi), or "" when it cannot be read."""
    try:
        # winfix-r2:sys-com  no console window flash, and bytes decoded as UTF-8 (not the locale code page)
        out = run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, timeout=5,
                  creationflags=0x08000000 if sys.platform == "win32" else 0).stdout
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return (out.strip().splitlines() or [""])[0].strip()
    except Exception:  # noqa: BLE001
        return ""


def stt_banner(device: str, model: str, compute: str, gpu: str = "") -> str:
    """The one startup log line saying where speech-to-text runs (WINDOWS.md checklist step 11)."""
    if device == "cuda":
        return f"Speech-to-text on GPU ({gpu or 'CUDA device'}, CUDA): model {model}, compute type {compute}"
    return f"Speech-to-text on CPU: model {model}, compute type {compute}"
