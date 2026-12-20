"""Push-to-talk audio from the phone: collect chunks, decode with ffmpeg, transcribe locally, start a task.

The phone streams `audio_start`, `audio_chunk` (many) and `audio_end` over the authenticated socket (or posts the
whole clip to `/api/audio`). Nothing here talks to the network: the gateway hands frames in and gets frames back.

    ingest = AudioIngest(start_task=daemon_start, send=gateway_send_to_device)
    ingest.handle(device_id, frame)          # frame: dict from the socket (b64 chunks) or {"t": ..., "data": bytes}
    ingest.transcribe_clip(device_id, mime, bytes)   # the /api/audio fallback

Privacy: the clip lives only in a private temp folder (mode 700) and is deleted as soon as the text exists, or on
error, cancel, timeout or shutdown. Speech is recognised by faster-whisper on this PC.
"""
from __future__ import annotations

import base64
import binascii
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

MAX_BYTES = 12 * 1024 * 1024       # a minute of opus is ~0.5 MB; this is generous and still bounded
MAX_CHUNK = 1024 * 1024
MAX_SECONDS = 120                  # recording length cap
IDLE_SECONDS = 20                  # a session with no new chunk for this long is dropped
MAX_SESSIONS = 4                   # across all devices
MIN_BYTES = 800                    # below this there is no speech worth sending to the model
DECODE_TIMEOUT = 60

# MediaRecorder gives "audio/webm;codecs=opus" (Chrome, Firefox), "audio/mp4" (Safari/iOS), sometimes ogg or wav.
MIME_EXT = {"audio/webm": ".webm", "audio/mp4": ".mp4", "audio/ogg": ".ogg", "audio/x-m4a": ".m4a", "audio/aac": ".aac",
            "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/mpeg": ".mp3"}


class AudioError(Exception):
    """Carries a short, calm message that is safe to show on the phone."""


def clean_mime(mime) -> str:
    base = str(mime or "").split(";")[0].strip().lower()
    if base not in MIME_EXT:
        raise AudioError("This audio format is not supported")
    return base


# ----------------------------------------------------------------------------------------- decode + transcribe

def decode_to_pcm(path: str) -> bytes:
    """Mono 16 kHz float32 little-endian samples, decoded with ffmpeg (as video.py does)."""
    try:
        import video
        ff, flags = video.ffmpeg_path(), video.NO_WINDOW
    except Exception:  # noqa: BLE001
        ff, flags = shutil.which("ffmpeg") or "ffmpeg", 0
    try:
        r = subprocess.run([ff, "-nostdin", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                           capture_output=True, timeout=DECODE_TIMEOUT, creationflags=flags)
    except (OSError, subprocess.SubprocessError) as e:
        raise AudioError("Could not read the recording") from e
    if r.returncode != 0 or not r.stdout:
        raise AudioError("Could not read the recording")
    return r.stdout


_model = None
_model_lock = threading.Lock()


def _load_model():
    """Lazy, once. Same choice as video.py: large-v3-turbo on CUDA if present, else whisper-small on the CPU."""
    global _model
    with _model_lock:
        if _model is not None:
            return _model
        import video
        video._cuda_libs()
        from faster_whisper import WhisperModel  # type: ignore
        from media_tools import installed
        small = installed("whisper-small")
        model = None
        try:
            import ctranslate2  # type: ignore
            if ctranslate2.get_cuda_device_count() > 0:
                model = WhisperModel(os.environ.get("NIMBUS_WHISPER", "large-v3-turbo"), device="cuda",
                                     compute_type="float16", local_files_only=True)
        except Exception as e:  # noqa: BLE001
            print(f"phone audio: GPU failed, using the CPU: {e}", file=sys.stderr)
        if model is None:
            path = os.environ.get("NIMBUS_WHISPER_CPU", str(small.parent) if small else "small")
            try:
                model = WhisperModel(path, device="cpu", compute_type="int8", local_files_only=True)
            except Exception as e:  # noqa: BLE001
                raise AudioError("Install whisper-small in Nimbus to use the phone microphone") from e
        _model = model
        return model


def voice_python() -> str | None:
    """The python of the voice environment (same search as the bar uses for voice/listen.py), when it is not this one."""
    for d in (os.environ.get("NIMBUS_VENV", ""), os.path.expanduser("~/.local/share/nimbus/venv"),
              os.path.expanduser("~/AI/caller/.venv")):
        exe = os.path.join(d, "Scripts" if os.name == "nt" else "bin", "python.exe" if os.name == "nt" else "python")
        if d and os.path.isfile(exe) and os.path.realpath(exe) != os.path.realpath(sys.executable):
            return exe
    return None


class _VenvASR:
    """One long-lived phone/asr_worker.py in the voice venv: the model loads once, each clip is one line each way."""

    def __init__(self, exe: str) -> None:
        self.exe, self.p = exe, None
        self.lock = threading.Lock()

    def _start(self) -> None:
        worker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "asr_worker.py")
        self.p = subprocess.Popen([self.exe, worker], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                  cwd=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

    def transcribe(self, path: str, language: str = "", timeout: float = 90.0) -> str:
        import json  # noqa: PLC0415
        with self.lock:
            for attempt in (1, 2):   # a worker that died (crash, CUDA reset) is started again once
                if self.p is None or self.p.poll() is not None:
                    self._start()
                try:
                    self.p.stdin.write(json.dumps({"path": path, "language": language}) + "\n")
                    self.p.stdin.flush()
                    box: dict = {}
                    t = threading.Thread(target=lambda: box.__setitem__("line", self.p.stdout.readline()), daemon=True)
                    t.start()
                    t.join(timeout)
                    line = box.get("line") or ""
                    if not line:
                        raise OSError("no answer")
                    ans = json.loads(line)
                except (OSError, ValueError):
                    try:
                        self.p.kill()
                    except Exception:  # noqa: BLE001
                        pass
                    self.p = None
                    if attempt == 2:
                        raise AudioError("Speech model failed, try again") from None
                    continue
                if "error" in ans:
                    raise AudioError(str(ans["error"]))
                return str(ans.get("text") or "")
        return ""


_venv_asr: _VenvASR | None = None


def whisper_transcribe(path: str, language: str = "", local: bool = False) -> str:
    """Default transcriber: file path in, plain text out. Where this interpreter has no faster-whisper (the Linux
    daemon on the system python), the clip goes to the voice venv's worker instead of failing every time."""
    global _venv_asr
    if not local:
        try:
            import faster_whisper  # noqa: F401, PLC0415
        except ImportError:
            exe = voice_python()
            if not exe:
                raise AudioError("The speech engine is not installed: run the Nimbus installer with voice on") from None
            if _venv_asr is None or _venv_asr.exe != exe:
                _venv_asr = _VenvASR(exe)
            return _venv_asr.transcribe(path, language)
    import numpy as np
    audio = np.frombuffer(decode_to_pcm(path), dtype=np.float32)
    if audio.size < 1600:  # under 0.1 s
        return ""
    global _model
    model = _load_model()
    segs, _ = model.transcribe(audio, vad_filter=True, language=language or None, condition_on_previous_text=False)
    try:
        return " ".join(s.text.strip() for s in segs).strip()
    except RuntimeError as e:  # CUDA libraries load lazily on the first segment: drop the model so the next try reloads
        with _model_lock:
            _model = None
        raise AudioError("Speech model failed, try again") from e


# ----------------------------------------------------------------------------------------- sessions

class _Session:
    def __init__(self, sid: str, device: str, mime: str, folder: str, language: str):
        self.sid, self.device, self.mime, self.language = sid, device, mime, language
        self.folder = folder
        self.path = os.path.join(folder, "clip" + MIME_EXT[mime])
        self.fh = open(self.path, "wb")
        self.bytes = 0
        self.next_n = 0
        self.t0 = self.last = time.monotonic()

    def close(self):
        try:
            self.fh.close()
        except OSError:
            pass
        shutil.rmtree(self.folder, ignore_errors=True)


class AudioIngest:
    """Per-gateway audio intake. All callbacks are injected, so tests need no daemon, socket or model.

    start_task(text, source="phone", device=<id>) -> any   starts a normal Nimbus task
    send(device_id, frame_dict)                            sends a frame to that phone only
    transcriber(path, language) -> str                     defaults to local faster-whisper
    """

    def __init__(self, start_task, send, transcriber=None, language: str = "", root: str | None = None,
                 max_bytes: int = MAX_BYTES, max_seconds: float = MAX_SECONDS, idle_seconds: float = IDLE_SECONDS,
                 on_state=None):
        self.start_task, self.send = start_task, send
        self.transcriber = transcriber or whisper_transcribe
        self.language = language
        self.max_bytes, self.max_seconds, self.idle_seconds = max_bytes, max_seconds, idle_seconds
        self.on_state = on_state  # (device, "listening"|"idle") so the PC bar can mirror the phone's mic state
        self.root = root
        self._lock = threading.Lock()
        self._sessions: dict[str, _Session] = {}  # device id -> session (one recording per device)
        self._busy: set[str] = set()              # devices with a transcription running

    # -- frames ---------------------------------------------------------------------------------------------
    def handle(self, device: str, frame: dict) -> None:
        """Dispatch one audio_* frame. Never raises: problems go back to the phone as `audio_error`."""
        t = frame.get("t")
        sid = str(frame.get("id", ""))[:40]
        try:
            if t == "audio_start":
                self.start(device, sid, frame.get("mime"), frame.get("lang") or self.language)
            elif t == "audio_chunk":
                self.chunk(device, sid, frame.get("n"), frame.get("b64") if "b64" in frame else frame.get("data"))
            elif t == "audio_end":
                self.end(device, sid)
            elif t == "audio_cancel":
                self.cancel(device, sid)
        except AudioError as e:
            self._drop(device, sid)
            self._state(device, "idle")
            self.send(device, {"t": "audio_error", "id": sid, "message": str(e)})

    def start(self, device: str, sid: str, mime, language: str = "") -> None:
        mime = clean_mime(mime)
        self.reap()
        if not sid:
            raise AudioError("Missing recording id")
        with self._lock:
            if device in self._busy:
                raise AudioError("Still listening to your last message")
            if device in self._sessions:  # a new press replaces a stuck one
                self._sessions.pop(device).close()
            if len(self._sessions) >= MAX_SESSIONS:
                raise AudioError("Nimbus is busy listening, try again in a moment")
            folder = tempfile.mkdtemp(prefix="nimbus-ptt-", dir=self.root)
            os.chmod(folder, 0o700)
            self._sessions[device] = _Session(sid, device, mime, folder, str(language or "")[:8])
        self._state(device, "listening")
        self.send(device, {"t": "audio_state", "id": sid, "state": "recording"})

    def chunk(self, device: str, sid: str, n, data) -> None:
        raw = self._bytes(data)
        with self._lock:
            s = self._sessions.get(device)
            if not s or s.sid != sid:
                raise AudioError("That recording is no longer open")
            if n is not None and n != s.next_n:  # the socket is ordered; a gap means a lost frame
                raise AudioError("The recording was interrupted")
            if s.bytes + len(raw) > self.max_bytes or time.monotonic() - s.t0 > self.max_seconds + 2:
                raise AudioError("That recording is too long")
            s.fh.write(raw)
            s.bytes += len(raw)
            s.next_n += 1
            s.last = time.monotonic()

    def end(self, device: str, sid: str) -> None:
        with self._lock:
            s = self._sessions.get(device)
            if not s or s.sid != sid:
                raise AudioError("That recording is no longer open")
            del self._sessions[device]
            self._busy.add(device)
        self._state(device, "idle")
        self.send(device, {"t": "audio_state", "id": sid, "state": "transcribing"})
        threading.Thread(target=self._finish, args=(s,), daemon=True, name="phone-audio").start()

    def cancel(self, device: str, sid: str = "") -> None:
        self._drop(device, sid)
        self._state(device, "idle")
        self.send(device, {"t": "audio_state", "id": sid, "state": "cancelled"})

    # -- whole clip (the /api/audio fallback, same pipeline) --------------------------------------------------
    def transcribe_clip(self, device: str, mime, data: bytes, sid: str = "clip", language: str = "") -> str:
        """Blocking. Returns the text it started the task with; raises AudioError."""
        mime = clean_mime(mime)
        if len(data) > self.max_bytes:
            raise AudioError("That recording is too long")
        with self._lock:
            if device in self._busy:
                raise AudioError("Still listening to your last message")
            self._busy.add(device)
        folder = tempfile.mkdtemp(prefix="nimbus-ptt-", dir=self.root)
        try:
            os.chmod(folder, 0o700)
            path = os.path.join(folder, "clip" + MIME_EXT[mime])
            with open(path, "wb") as f:
                f.write(data)
            return self._run(device, sid, path, len(data), language or self.language)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            with self._lock:
                self._busy.discard(device)

    # -- internals ------------------------------------------------------------------------------------------
    def _finish(self, s: _Session) -> None:
        try:
            s.fh.close()
            self._run(s.device, s.sid, s.path, s.bytes, s.language)
        except AudioError as e:
            self.send(s.device, {"t": "audio_error", "id": s.sid, "message": str(e)})
        except Exception as e:  # noqa: BLE001 - a model crash must not kill the gateway thread
            print(f"phone audio: {type(e).__name__}: {e}", file=sys.stderr)
            self.send(s.device, {"t": "audio_error", "id": s.sid, "message": "Could not understand that, try again"})
        finally:
            s.close()  # the audio is gone whatever happened
            with self._lock:
                self._busy.discard(s.device)

    def _run(self, device: str, sid: str, path: str, size: int, language: str) -> str:
        if size < MIN_BYTES:
            raise AudioError("That was too short, hold the button while you speak")
        text = " ".join((self.transcriber(path, language) or "").split())
        if not text:
            raise AudioError("I did not catch that, try again")
        self.send(device, {"t": "audio_state", "id": sid, "state": "done", "text": text})
        self.start_task(text, source="phone", device=device)
        return text

    @staticmethod
    def _bytes(data) -> bytes:
        if isinstance(data, (bytes, bytearray)):
            raw = bytes(data)
        elif isinstance(data, str):
            if len(data) > MAX_CHUNK * 4 // 3 + 8:
                raise AudioError("Audio chunk too large")
            try:
                raw = base64.b64decode(data, validate=True)
            except (binascii.Error, ValueError) as e:
                raise AudioError("Bad audio data") from e
        else:
            raise AudioError("Bad audio data")
        if len(raw) > MAX_CHUNK:
            raise AudioError("Audio chunk too large")
        return raw

    def _drop(self, device: str, sid: str = "") -> None:
        with self._lock:
            s = self._sessions.get(device)
            if s and (not sid or s.sid == sid):
                del self._sessions[device]
                s.close()

    def _state(self, device: str, state: str) -> None:
        if self.on_state:
            try:
                self.on_state(device, state)
            except Exception:  # noqa: BLE001
                pass

    def reap(self) -> None:
        """Drop recordings that went quiet (phone locked, signal lost). Called on each start and from the gateway tick."""
        now = time.monotonic()
        with self._lock:
            dead = [d for d, s in self._sessions.items() if now - s.last > self.idle_seconds]
            for d in dead:
                self._sessions.pop(d).close()
        for d in dead:
            self._state(d, "idle")

    def drop_device(self, device: str) -> None:
        """Socket closed or device revoked: forget its recording."""
        self._drop(device)
        self._state(device, "idle")

    def close(self) -> None:
        with self._lock:
            sessions, self._sessions = list(self._sessions.values()), {}
        for s in sessions:
            s.close()
