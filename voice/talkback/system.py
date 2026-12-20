"""Talkback's engine for the speech programs a computer already has: Piper, eSpeak NG, Windows SAPI.

Each one is run as a program that hands back audio (never a shell line, the text goes in on stdin), so the same
speech queue, volume, speed, barge-in and echo handling that the neural voices get apply here too. They are the last
choice of the automatic engine (Kokoro and Pocket sound better) and the only choice on a PC without those.

  piper   the `piper` program plus .onnx voice files in the Nimbus voices folder (or the usual Piper folders)
  espeak  espeak-ng or espeak (Linux, also installable on Windows)
  sapi    Windows' built-in voices through PowerShell's System.Speech

Nothing heavy is imported here, and nothing runs until a line is spoken or the voices are listed.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from .core import Audio, Engine, EngineUnavailable, Voice

WIN = sys.platform.startswith("win")
HOME = os.path.expanduser("~")
KINDS = ("piper", "sapi", "espeak")          # the order the automatic choice tries them
LABELS = {"piper": "Piper (local)", "sapi": "Windows voices", "espeak": "eSpeak NG"}
_NOFLASH = {"creationflags": 0x08000000} if WIN else {}


def have(tool: str) -> bool:
    return shutil.which(tool) is not None


def voices_dir() -> str:
    """Where Piper voices (<name>.onnx next to <name>.onnx.json) go: the Nimbus config folder."""
    if WIN:
        base = os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
    return os.path.join(base, "nimbus", "voices")


def _piper_dirs() -> List[str]:
    return [voices_dir(), os.path.join(HOME, ".local", "share", "piper-voices"), os.path.join(HOME, ".local", "share", "piper")]


def piper_binary() -> Optional[str]:
    return "piper" if have("piper") else "piper-tts" if have("piper-tts") else None


def piper_models() -> Dict[str, str]:
    """{voice name: .onnx path} for every Piper voice found."""
    out: Dict[str, str] = {}
    for d in _piper_dirs():
        try:
            for f in sorted(os.listdir(d)):
                if f.endswith(".onnx"):
                    out.setdefault(f[:-5], os.path.join(d, f))
        except OSError:
            pass
    return out


def espeak_binary() -> Optional[str]:
    return "espeak-ng" if have("espeak-ng") else "espeak" if have("espeak") else None


def available_kinds() -> List[str]:
    """Which of piper / sapi / espeak can speak on this computer right now (cheap: only looks for programs and files)."""
    kinds = []
    if piper_binary() and piper_models():
        kinds.append("piper")
    if WIN and (have("powershell") or have("powershell.exe")):
        kinds.append("sapi")
    if espeak_binary():
        kinds.append("espeak")
    return kinds


def _run(argv: List[str], timeout: float = 8.0) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, **_NOFLASH).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def parse_espeak_voices(out: str) -> List[str]:
    """`espeak-ng --voices` rows: Pty Language Age/Gender VoiceName File; the language code is what -v takes."""
    names = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 4:
            names.append(parts[1])
    return names


_SAPI_LIST = ("Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer)"
              ".GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }")
_cache: Dict[str, tuple] = {}


def voice_names(kind: str) -> List[str]:
    """The voices one system engine offers (cached for a minute)."""
    hit = _cache.get(kind)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    out: List[str] = []
    if kind == "piper":
        out = list(piper_models())
    elif kind == "espeak" and (exe := espeak_binary()):
        out = [n for n in parse_espeak_voices(_run([exe, "--voices"])) if n][:80]
    elif kind == "sapi" and WIN:
        out = [ln.strip() for ln in _run(["powershell", "-NoProfile", "-Command", _SAPI_LIST], 15).splitlines() if ln.strip()]
    _cache[kind] = (time.time(), out)
    return out


def pick_kind(preferred: str = "") -> str:
    ks = available_kinds()
    return preferred if preferred in ks else (ks[0] if ks else "")


def default_voice(kind: str) -> str:
    """A sensible voice when none is chosen: an English one for eSpeak, the first found for the others."""
    names = voice_names(kind)
    if kind == "espeak":
        return next((n for n in ("en-gb", "en-us", "en") if n in names), "en")
    return names[0] if names else ""


# ---------------------------------------------------------------------------------------------- the engine

def _wav_audio(blob: bytes) -> Optional[Audio]:
    """A WAV file's bytes as one mono 16-bit Audio, or None when it is empty or not a WAV we can read."""
    try:
        with wave.open(io.BytesIO(blob)) as w:
            frames, rate, ch, width = w.readframes(w.getnframes()), w.getframerate(), w.getnchannels(), w.getsampwidth()
    except (wave.Error, EOFError):
        return None
    if width != 2 or not frames:
        return None
    if ch > 1:                                              # keep the first channel
        frames = b"".join(frames[i:i + 2] for i in range(0, len(frames), 2 * ch))
    return Audio(frames, rate)


def _sapi_script() -> str:
    # Voice, speed, output file and text arrive by environment and stdin: nothing the user said is part of the script.
    return ("[Console]::InputEncoding = New-Object System.Text.UTF8Encoding $false; Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "if ($env:NIMBUS_TTS_VOICE) { try { $s.SelectVoice($env:NIMBUS_TTS_VOICE) } catch {} }; "
            "$s.Rate = [int]$env:NIMBUS_TTS_RATE; $s.SetOutputToWaveFile($env:NIMBUS_TTS_FILE); "
            "$s.Speak([Console]::In.ReadToEnd()); $s.Dispose()")


def sapi_rate(speed: float) -> int:
    """Nimbus speed (0.5 to 2, 1 = normal) onto SAPI's -10..10 scale."""
    return max(-10, min(10, round((speed - 1.0) * (10 if speed >= 1 else 20))))


class SystemEngine(Engine):
    """Speaks with Piper, eSpeak NG or Windows SAPI. `kind` = "" picks the first that works; `voice` = the engine's own
    voice name ("" = its default). Both can be changed while it is loaded (the next line uses them)."""
    name = "system"

    def __init__(self, kind: str = "", voice: str = "") -> None:
        self.kind = pick_kind(kind)
        self.voice = voice or ""
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._cancelled = False

    def available(self) -> bool:
        return bool(pick_kind(self.kind))

    def warmup(self) -> None:
        self.kind = pick_kind(self.kind)
        if not self.kind:
            raise EngineUnavailable("no system speech engine found (install espeak-ng, or Piper with a voice in "
                                    + voices_dir() + ")")

    @property
    def label(self) -> str:
        return LABELS.get(self.kind, "System voice")

    # -- one line of speech

    def _voice_for_kind(self) -> str:
        names = voice_names(self.kind)
        if self.voice and (self.voice in names or self.kind == "piper" and self.voice in piper_models()):
            return self.voice
        return default_voice(self.kind)

    def _start(self, argv: List[str], text: str, env: Optional[dict] = None, stdout=subprocess.PIPE) -> subprocess.Popen:
        with self._lock:
            if self._cancelled:
                raise _Cancelled()
            self._proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=stdout, stderr=subprocess.DEVNULL,
                                          env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", **(env or {})},
                                          **_NOFLASH)
            p = self._proc
        try:
            p.stdin.write(text.encode("utf-8"))
            p.stdin.close()
        except OSError:
            pass
        return p

    def stream(self, text: str, voice: Voice, speed: float) -> Iterator[Audio]:
        self.warmup()
        with self._lock:
            self._cancelled = False
        speed = max(0.5, min(2.0, speed or 1.0))
        try:
            yield from {"piper": self._piper, "espeak": self._espeak, "sapi": self._sapi}[self.kind](text, speed)
        except _Cancelled:
            return
        except (OSError, subprocess.SubprocessError) as e:
            raise EngineUnavailable(f"{self.label} failed: {e}") from e
        finally:
            with self._lock:
                self._proc = None

    def _piper(self, text: str, speed: float) -> Iterator[Audio]:
        model = piper_models().get(self._voice_for_kind())
        if not model:
            raise EngineUnavailable("no Piper voice found in " + voices_dir())
        rate = 22050
        try:
            rate = int(json.loads(Path(model + ".json").read_text(encoding="utf-8"))["audio"]["sample_rate"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        p = self._start([piper_binary() or "piper", "--model", model, "--output_raw", "--length_scale", str(round(1 / speed, 3))], text)
        while True:
            block = p.stdout.read(rate)                       # half a second of 16-bit mono
            if not block:
                break
            yield Audio(block[:len(block) - len(block) % 2], rate)
        p.wait(timeout=5)

    def _espeak(self, text: str, speed: float) -> Iterator[Audio]:
        argv = [espeak_binary() or "espeak-ng", "--stdout", "-s", str(round(170 * speed)), "-v", self._voice_for_kind() or "en", "--stdin"]
        p = self._start(argv, text)
        blob = p.stdout.read()
        p.wait(timeout=5)
        a = _wav_audio(blob)
        if a:
            yield a

    def _sapi(self, text: str, speed: float) -> Iterator[Audio]:
        fd, path = tempfile.mkstemp(prefix="nimbus-sapi-", suffix=".wav")
        os.close(fd)
        try:
            p = self._start(["powershell", "-NoProfile", "-Command", _sapi_script()], text,
                            {"NIMBUS_TTS_VOICE": self._voice_for_kind(), "NIMBUS_TTS_RATE": str(sapi_rate(speed)),
                             "NIMBUS_TTS_FILE": path}, stdout=subprocess.DEVNULL)
            p.wait(timeout=60)
            a = _wav_audio(Path(path).read_bytes())
            if a and not self._cancelled:
                yield a
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            p = self._proc
        if p is not None:
            try:
                p.terminate()
            except OSError:
                pass

    def close(self) -> None:
        self.cancel()


class _Cancelled(Exception):
    pass
