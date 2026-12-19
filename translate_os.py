"""OS adapters for live translation: the few things that differ between Linux, Windows and macOS.

  config_dir()        where Nimbus keeps its config (same folders quick.py uses, without importing it)
  write_private()     write a file only the current user can read (chmod 600; on Windows the user profile is private)
  selection()         the text the user has highlighted, and where it came from
  clipboard_text()    the clipboard
  voice_python()      the python that has faster-whisper (the voice venv), for the subtitles process
  open_loopback()     the sound that is playing on this PC, as 16 kHz mono s16le, for the subtitles

Nothing here runs at import time. Every function degrades to "" / None / a clear LoopbackUnavailable instead of
raising on a platform that lacks the tool, so tests mock only the single call they care about.
"""
from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import time

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
RATE = 16000


class LoopbackUnavailable(RuntimeError):
    """This PC cannot hand us its own sound (no tool / package / device). The message says what to do."""


def config_dir() -> str:
    home = os.path.expanduser("~")
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    if MAC:
        return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")


def write_private(path: str, text: str) -> None:
    """Create/replace `path` readable by the owner only. The mode is set when the file is created, so the secret is
    never briefly world-readable. On Windows, files under the user's profile are already private to the user and
    os.chmod only toggles read-only, so the mode is a no-op there."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    if not WIN:
        os.chmod(path, 0o600)  # also fixes a file that already existed with wider rights


def _run(*cmd: str, timeout: float = 2.0, text: str | None = None) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=text, encoding="utf-8").stdout
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------- selection and clipboard

def clipboard_text() -> str:
    if WIN:
        import winsys
        return winsys.clipboard_get()
    if MAC:
        return _run("pbpaste") if shutil.which("pbpaste") else ""
    if shutil.which("wl-paste"):
        return _run("wl-paste", "--no-newline")
    if shutil.which("xclip"):
        return _run("xclip", "-selection", "clipboard", "-o")
    return ""


def _press_ctrl_c() -> None:  # Windows only: the one place that sends a keystroke, and only on request
    import ctypes
    u = ctypes.windll.user32  # type: ignore[attr-defined]
    VK_CONTROL, VK_C, UP = 0x11, 0x43, 0x0002
    u.keybd_event(VK_CONTROL, 0, 0, 0)
    u.keybd_event(VK_C, 0, 0, 0)
    u.keybd_event(VK_C, 0, UP, 0)
    u.keybd_event(VK_CONTROL, 0, UP, 0)


def _clipboard_has_non_text() -> bool:
    import ctypes
    u = ctypes.windll.user32  # type: ignore[attr-defined]
    return u.CountClipboardFormats() > 0 and not u.IsClipboardFormatAvailable(13)  # 13 = CF_UNICODETEXT


def selection() -> tuple[str, str]:
    """(text, source) where source is "selection", "clipboard" (nothing selected, used the clipboard) or "".

    Linux has a PRIMARY selection that holds the highlighted text without any keystroke. Windows has no such thing,
    so the adapter copies with Ctrl+C and puts the previous clipboard back. macOS has neither: it uses the clipboard."""
    if WIN:
        import winsys
        if _clipboard_has_non_text():  # an image or files on the clipboard would be wiped by the copy trick: leave them
            return "", ""
        before = winsys.clipboard_get()
        sentinel = f"​{time.time_ns()}​"
        try:
            winsys.clipboard_set(sentinel)
            _press_ctrl_c()
            got = ""
            for _ in range(12):  # up to ~0.6 s for the app to answer
                time.sleep(0.05)
                got = winsys.clipboard_get()
                if got and got != sentinel:
                    break
        finally:
            winsys.clipboard_set(before or "")
        if got and got != sentinel:
            return got, "selection"
        return (before, "clipboard") if before else ("", "")
    if MAC:
        text = clipboard_text()
        return (text, "clipboard") if text.strip() else ("", "")
    text = ""
    if shutil.which("wl-paste"):
        text = _run("wl-paste", "--primary", "--no-newline")
    elif shutil.which("xclip"):
        text = _run("xclip", "-selection", "primary", "-o")
    if text.strip():
        return text, "selection"
    text = clipboard_text()
    return (text, "clipboard") if text.strip() else ("", "")


# ---------------------------------------------------------------- the voice python

def voice_python() -> str:
    """The interpreter that has faster-whisper: NIMBUS_PYTHON, then the voice venv, then the one we run in."""
    if os.environ.get("NIMBUS_PYTHON"):
        return os.environ["NIMBUS_PYTHON"]
    home = os.path.expanduser("~")
    roots = [os.environ.get("NIMBUS_VENV", "")]
    if WIN:
        local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        roots.append(os.path.join(local, "nimbus", "venv"))
        rel = ("Scripts", "python.exe")
    else:
        roots.append(os.path.join(home, ".local", "share", "nimbus", "venv"))
        rel = ("bin", "python")
    for r in roots:
        if r and os.path.isfile(os.path.join(r, *rel)):
            return os.path.join(r, *rel)
    return sys.executable


# ---------------------------------------------------------------- loopback (system sound) capture

class _PipeSource:
    """parec reading a PipeWire/PulseAudio monitor."""

    def __init__(self, device: str) -> None:
        self.p = subprocess.Popen(
            ["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", "--latency-msec=100", "-d", device],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def read(self, n: int) -> bytes:
        return self.p.stdout.read(n) or b""

    def close(self) -> None:
        try:
            self.p.terminate()
            self.p.wait(timeout=2)
        except Exception:  # noqa: BLE001
            pass


class _SoundcardSource:
    """Windows WASAPI loopback through the `soundcard` package: the sound the default speakers are playing."""

    def __init__(self, sc, mic) -> None:
        import numpy as np
        self.np = np
        self.mic = mic
        self.rec = mic.recorder(samplerate=48000, channels=2, blocksize=4800)
        self.rec.__enter__()
        self.buf = bytearray()
        self.closed = False

    def read(self, n: int) -> bytes:
        np = self.np
        while len(self.buf) < n and not self.closed:
            block = self.rec.record(numframes=4800)  # float32, frames x 2, 100 ms
            mono = block.mean(axis=1)
            down = mono[::3]  # 48 kHz -> 16 kHz (the sound is only ever listened to by a speech model)
            self.buf.extend((np.clip(down, -1, 1) * 32767).astype("<i2").tobytes())
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def close(self) -> None:
        self.closed = True
        try:
            self.rec.__exit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass


class _SDSource:
    """sounddevice on a named device (macOS BlackHole, or Windows "Stereo Mix") through NIMBUS_LOOPBACK_DEVICE."""

    def __init__(self, device) -> None:
        import sounddevice as sd
        self.q: queue.Queue = queue.Queue()
        self.buf = bytearray()
        self.closed = False
        self.stream = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", device=device,
                                        blocksize=RATE // 10, callback=lambda d, f, t, s: self.q.put(bytes(d)))
        self.stream.start()

    def read(self, n: int) -> bytes:
        while len(self.buf) < n and not self.closed:
            try:
                self.buf.extend(self.q.get(timeout=0.2))
            except queue.Empty:
                pass
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def close(self) -> None:
        self.closed = True
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:  # noqa: BLE001
            pass


def _monitor_name() -> str:
    sink = _run("pactl", "get-default-sink").strip()
    return f"{sink}.monitor" if sink else "@DEFAULT_MONITOR@"


def open_loopback():
    """A source with .read(nbytes) -> bytes (16 kHz mono s16le) and .close(), fed by the sound this PC is playing.
    Raises LoopbackUnavailable with a plain-English reason when it cannot."""
    dev = os.environ.get("NIMBUS_LOOPBACK_DEVICE")
    if dev:  # explicit choice wins on every platform
        try:
            return _SDSource(int(dev) if dev.isdigit() else dev)
        except Exception as e:  # noqa: BLE001
            raise LoopbackUnavailable(f"The loopback device {dev!r} could not be opened: {e}") from e
    if WIN:
        try:
            import soundcard as sc
            spk = sc.default_speaker()
            mic = sc.get_microphone(spk.name, include_loopback=True)
            return _SoundcardSource(sc, mic)
        except ImportError as e:
            raise LoopbackUnavailable("Subtitles need the soundcard package: pip install soundcard (in the Nimbus venv).") from e
        except Exception as e:  # noqa: BLE001
            raise LoopbackUnavailable(f"Could not listen to the speakers: {e}") from e
    if MAC:
        raise LoopbackUnavailable("macOS cannot capture system sound by itself. Install BlackHole, then set "
                                  "NIMBUS_LOOPBACK_DEVICE to its name.")
    if not shutil.which("parec"):
        raise LoopbackUnavailable("Subtitles need parec (pulseaudio-utils) to listen to the system sound.")
    return _PipeSource(_monitor_name())


def loopback_supported() -> tuple[bool, str]:
    """(ok, why not): a cheap check that does not open any audio device."""
    if os.environ.get("NIMBUS_LOOPBACK_DEVICE"):
        return True, ""
    if WIN:
        try:
            import importlib.util
            if importlib.util.find_spec("soundcard") is None:
                return False, "Install the soundcard package to get subtitles on Windows."
        except Exception:  # noqa: BLE001
            return False, "Install the soundcard package to get subtitles on Windows."
        return True, ""
    if MAC:
        return False, "macOS needs BlackHole and NIMBUS_LOOPBACK_DEVICE for subtitles."
    if not shutil.which("parec"):
        return False, "Subtitles need parec (pulseaudio-utils)."
    return True, ""


__all__ = ["LoopbackUnavailable", "config_dir", "write_private", "clipboard_text", "selection", "voice_python",
           "open_loopback", "loopback_supported"]
