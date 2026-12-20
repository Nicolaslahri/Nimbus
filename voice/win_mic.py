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


class Resampler:
    """Streaming mono s16le resampler (device rate to 16 kHz). Downsampling goes through a Kaiser-windowed-sinc low-pass
    first, so energy above the new Nyquist (8 kHz) is removed instead of aliasing into the speech band. The filter
    history and the fractional read position carry over between chunks, so chunk edges neither click nor stretch."""

    TAPS = 63

    def __init__(self, src_rate, dst_rate=RATE):
        import numpy as np
        self.np, self.src, self.dst = np, src_rate, dst_rate
        self.step = src_rate / dst_rate
        self.h = None
        if dst_rate < src_rate:
            fc = 0.45 * dst_rate / src_rate  # cycles per source sample; 0.45 of the output rate leaves a transition band
            n = np.arange(self.TAPS) - (self.TAPS - 1) / 2
            h = 2 * fc * np.sinc(2 * fc * n) * np.kaiser(self.TAPS, 8.0)
            self.h = (h / h.sum()).astype(np.float32)
        self.hist = np.zeros(self.TAPS - 1, np.float32)
        self.carry = np.empty(0, np.float32)
        self.pos = 0.0

    def process(self, data: bytes) -> bytes:
        np = self.np
        if self.src == self.dst or not data:
            return data
        x = np.frombuffer(data[:len(data) // 2 * 2], np.int16).astype(np.float32)
        if x.size == 0:
            return b""
        if self.h is not None:
            both = np.concatenate([self.hist, x])
            y = np.convolve(both, self.h, "valid")  # same length as x
            self.hist = both[-(self.TAPS - 1):]
        else:
            y = x
        yy = np.concatenate([self.carry, y])
        last = yy.size - 1
        if last < 0 or self.pos > last:
            self.carry = yy[-1:]
            self.pos -= max(last, 0)
            return b""
        k = int((last - self.pos) // self.step) + 1
        idx = self.pos + self.step * np.arange(k)
        out = np.interp(idx, np.arange(yy.size), yy)
        self.pos = float(idx[-1] + self.step - last)
        self.carry = yy[-1:]
        return np.clip(np.rint(out), -32768, 32767).astype(np.int16).tobytes()


def resample_s16(data: bytes, src_rate: int, dst_rate: int = RATE) -> bytes:
    """One-shot resample of a whole mono s16le buffer (use Resampler for a live stream)."""
    return Resampler(src_rate, dst_rate).process(data)


def pick_whisper(ct2, load, np, env, log):
    """Windows model choice: the GPU when ctranslate2 sees one and its CUDA libraries really work, else a CPU model.
    load(name, device, compute) builds the model. A missing cuBLAS/cuDNN often fails only at the first transcription, not
    at load, so a one-second silent transcription runs before the GPU model is accepted."""
    model = None
    if ct2.get_cuda_device_count() > 0:
        try:
            types = ct2.get_supported_compute_types("cuda")
            model = load(env.get("NIMBUS_WHISPER", "large-v3-turbo"), "cuda",
                         "float16" if "float16" in types else "int8_float16" if "int8_float16" in types else "int8")
            list(model.transcribe(np.zeros(RATE, np.float32), language="en", beam_size=1)[0])
        except Exception as e:  # noqa: BLE001
            model = None
            log(f"GPU speech model failed, using the CPU: {e}")
    if model is None:
        model = load(env.get("NIMBUS_WHISPER", "small"), "cpu", "int8")
    return model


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
        self.resampler = None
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
                self.resampler = Resampler(rate)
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
        if self.resampler:
            data = self.resampler.process(data)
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
