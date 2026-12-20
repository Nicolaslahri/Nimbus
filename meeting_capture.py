"""Meeting and lecture audio capture for Nimbus.

Two separate tracks are recorded at the same time: the microphone (labelled "You") and what the PC is playing
(labelled "Them"; the PipeWire/PulseAudio monitor on Linux, WASAPI loopback on Windows). Each track is cut into
utterances by loudness, transcribed on this PC with faster-whisper, and saved as transcript.json + transcript.md under
~/Documents/Nimbus meetings/<date-title>/. No bot joins the call and nothing leaves the PC. Audio is not kept unless
the config says so ("meeting_keep_audio": true).

Config keys (all optional, in config.json): meeting_dir, meeting_keep_audio, meeting_model, meeting_mic,
meeting_monitor, meeting_auto_offer.

Run `python meeting_capture.py --worker` to start the transcription worker that the daemon uses when its own Python
has no faster-whisper (it reads {"id","pcm"(base64)} lines and answers {"id","text"} lines).
"""
from __future__ import annotations

import array
import atexit
import base64
import datetime as dt
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import wave

RATE = 16000
BPS = 2  # bytes per sample (s16le, mono)
CHUNK = RATE * BPS // 10  # 100 ms of audio per read
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")

TRACKS = {"mic": "You", "system": "Them"}
KINDS = {"meeting": "Meeting", "lecture": "Lecture", "class": "Lecture", "standup": "Meeting", "call": "Call"}


class CaptureError(Exception):
    """Something the user should hear in plain words."""


def hms(secs: float) -> str:
    secs = max(0, int(secs))
    return f"{secs // 3600:02d}:{secs % 3600 // 60:02d}:{secs % 60:02d}"


def slug(text: str, limit: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:limit].strip("-")


# ================================================================ cutting audio into utterances

class Segmenter:
    """Loudness-based voice detector for one track. feed() takes s16le bytes and returns finished utterances
    as (start_s, end_s, pcm); the track clock is the amount of audio seen, so both tracks stay in step."""

    FRAME = RATE * 30 // 1000  # 30 ms

    def __init__(self, silence_s: float = 0.7, min_speech_s: float = 0.3, max_s: float = 25.0,
                 pre_roll_s: float = 0.2, floor: float = 350.0):
        self.silence_frames = max(1, round(silence_s / 0.03))
        self.min_voiced = max(1, round(min_speech_s / 0.03))
        self.max_frames = round(max_s / 0.03)
        self.pre_frames = round(pre_roll_s / 0.03)
        self.floor = floor
        self.noise = 100.0
        self.rest = b""
        self.frames_seen = 0
        self.pre: list[bytes] = []
        self.cur: list[bytes] = []
        self.cur_start = 0
        self.voiced = 0
        self.quiet = 0

    @staticmethod
    def rms(frame: bytes) -> float:
        a = array.array("h")
        a.frombytes(frame[: len(frame) // 2 * 2])
        if sys.byteorder == "big":
            a.byteswap()
        a = a[::3] or a  # a third of the samples is plenty for loudness
        return math.sqrt(sum(x * x for x in a) / len(a)) if a else 0.0

    def feed(self, data: bytes) -> list[tuple[float, float, bytes]]:
        out = []
        buf = self.rest + data
        step = self.FRAME * BPS
        n = len(buf) // step * step
        self.rest = buf[n:]
        for i in range(0, n, step):
            u = self._frame(buf[i:i + step])
            if u:
                out.append(u)
        return out

    def _frame(self, fr: bytes):
        level = self.rms(fr)
        loud = level > max(self.floor, self.noise * 2.5)
        idx = self.frames_seen
        self.frames_seen += 1
        if not self.cur:
            if loud:
                self.cur_start = idx - len(self.pre)
                self.cur = self.pre + [fr]
                self.pre = []
                self.voiced, self.quiet = 1, 0
            else:
                self.noise = 0.95 * self.noise + 0.05 * level
                self.pre = (self.pre + [fr])[-self.pre_frames:] if self.pre_frames else []
            return None
        self.cur.append(fr)
        if loud:
            self.voiced += 1
            self.quiet = 0
        else:
            self.quiet += 1
        if self.quiet >= self.silence_frames or len(self.cur) >= self.max_frames:
            return self._close()
        return None

    def _close(self):
        frames, start, voiced = self.cur, self.cur_start, self.voiced
        self.cur, self.pre, self.voiced, self.quiet = [], [], 0, 0
        if voiced < self.min_voiced:
            return None
        return (start * 0.03, (start + len(frames)) * 0.03, b"".join(frames))

    def flush(self):
        """The track ended: an utterance in progress is finished as it is."""
        return self._close() if self.cur else None


# ================================================================ where the audio comes from

class Source:
    """One audio track: start(), read(n) -> bytes (b"" once it has ended), stop()."""

    name = "source"

    def start(self) -> None: ...
    def read(self, n: int) -> bytes: return b""
    def stop(self) -> None: ...


class ProcSource(Source):
    """parec or pw-record writing s16le 16 kHz mono to a pipe (Linux)."""

    def __init__(self, name: str, cmd: list[str], wav: bool = False):
        self.name, self.cmd, self.wav = name, cmd, wav
        self.proc: subprocess.Popen | None = None
        self.head = wav

    def start(self) -> None:
        try:
            self.proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as e:
            raise CaptureError(f"couldn't start {self.cmd[0]}: {e}") from e

    def read(self, n: int) -> bytes:
        if not self.proc or not self.proc.stdout:
            return b""
        data = self.proc.stdout.read(n)
        if self.head and data:  # pw-record writes a WAV header first: drop it
            self.head = False
            if data[:4] == b"RIFF":
                i = data.find(b"data")
                data = data[i + 8:] if i >= 0 else b""
        return data

    def stop(self) -> None:
        p, self.proc = self.proc, None
        if p:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:  # noqa: BLE001
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    pass


class QueueSource(Source):
    """A source fed by a callback or thread (sounddevice, soundcard): subclasses call push()."""

    def __init__(self, name: str):
        self.name = name
        self.q: queue.Queue[bytes] = queue.Queue()
        self.closed = threading.Event()
        self.buf = bytearray()

    def push(self, data: bytes) -> None:
        self.q.put(bytes(data))

    def read(self, n: int) -> bytes:
        while not self.buf:
            try:
                self.buf.extend(self.q.get(timeout=0.1))
            except queue.Empty:
                if self.closed.is_set():
                    return b""
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def stop(self) -> None:
        self.closed.set()


class SoundDeviceMic(QueueSource):
    """The microphone through the sounddevice package (Windows, macOS)."""

    def __init__(self, device=None):
        super().__init__("mic")
        self.device, self.stream = device, None

    def start(self) -> None:
        try:
            import sounddevice as sd
            dev = self.device
            if isinstance(dev, str) and dev.isdigit():
                dev = int(dev)
            self.stream = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", device=dev or None,
                                            blocksize=CHUNK // BPS, callback=lambda d, f, t, s: self.push(d))
            self.stream.start()
        except Exception as e:  # noqa: BLE001
            raise CaptureError(f"no microphone ({e})") from e

    def stop(self) -> None:
        super().stop()
        try:
            if self.stream:
                self.stream.stop()
                self.stream.close()
        except Exception:  # noqa: BLE001
            pass


class WinLoopback(QueueSource):
    """What the PC is playing, through WASAPI loopback (the soundcard package), resampled to 16 kHz mono."""

    def __init__(self, speaker: str = ""):
        super().__init__("system")
        self.speaker, self.thread, self.rate = speaker, None, 48000

    def start(self) -> None:
        try:
            import soundcard as sc
            spk = next((s for s in sc.all_speakers() if self.speaker and self.speaker.lower() in s.name.lower()),
                       None) if self.speaker else sc.default_speaker()
            mic = sc.get_microphone(spk.name, include_loopback=True)
        except Exception as e:  # noqa: BLE001
            raise CaptureError(f"no system audio loopback ({e})") from e
        self.thread = threading.Thread(target=self._run, args=(mic,), daemon=True)
        self.thread.start()

    def _run(self, mic) -> None:
        import numpy as np
        try:
            with mic.recorder(samplerate=self.rate, channels=1) as rec:
                while not self.closed.is_set():
                    block = rec.record(numframes=self.rate // 10)[:, 0]
                    third = len(block) // 3 * 3
                    mono = block[:third].reshape(-1, 3).mean(axis=1)
                    self.push((np.clip(mono, -1, 1) * 32767).astype("<i2").tobytes())
        except Exception:  # noqa: BLE001
            pass
        self.closed.set()


def _which(tool: str) -> bool:
    return shutil.which(tool) is not None


def _default_sink() -> str:
    try:
        return subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True, timeout=3, encoding="utf-8").stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def build_sources(cfg: dict | None = None) -> tuple[dict[str, Source], list[str]]:
    """The tracks this OS can capture, and plain-language notes about the ones it cannot."""
    cfg = cfg or {}
    notes: list[str] = []
    if WIN:
        return {"mic": SoundDeviceMic(cfg.get("meeting_mic")), "system": WinLoopback(str(cfg.get("meeting_monitor") or ""))}, notes
    if MAC:
        notes.append("System audio isn't captured on macOS (it needs a loopback driver); recording your microphone only.")
        return {"mic": SoundDeviceMic(cfg.get("meeting_mic"))}, notes
    if _which("parec"):
        base = ["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", "--latency-msec=100"]
        mic = base + (["-d", str(cfg["meeting_mic"])] if cfg.get("meeting_mic") else [])
        sink = _default_sink()
        mon = str(cfg.get("meeting_monitor") or (sink + ".monitor" if sink else "@DEFAULT_MONITOR@"))
        return {"mic": ProcSource("mic", mic), "system": ProcSource("system", base + ["-d", mon])}, notes
    if _which("pw-record"):
        base = ["pw-record", "--rate", str(RATE), "--channels", "1", "--format", "s16"]
        mic = base + (["--target", str(cfg["meeting_mic"])] if cfg.get("meeting_mic") else [])
        mon = base + ["-P", "stream.capture.sink=true"] + (["--target", str(cfg["meeting_monitor"])] if cfg.get("meeting_monitor") else [])
        return {"mic": ProcSource("mic", mic + ["-"], wav=True), "system": ProcSource("system", mon + ["-"], wav=True)}, notes
    raise CaptureError("I need parec or pw-record (PipeWire or PulseAudio tools) to capture audio.")


# ================================================================ speech to text

class Transcriber:
    """transcribe(pcm_s16le_16k_mono) -> text."""

    def transcribe(self, pcm: bytes) -> str:
        raise NotImplementedError


class FasterWhisperTranscriber(Transcriber):
    """faster-whisper in this process; the model loads on the first utterance, not at 'start'."""

    def __init__(self, model: str = ""):
        self.model_name = model or os.environ.get("NIMBUS_WHISPER", "") or "small"
        self.model = None
        self.langs = [x.strip() for x in os.environ.get("NIMBUS_LANGS", "").split(",") if x.strip()]

    def transcribe(self, pcm: bytes) -> str:
        import numpy as np
        if self.model is None:
            from faster_whisper import WhisperModel
            self.model = WhisperModel(self.model_name, device="auto", compute_type="auto")
        audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
        segs, _ = self.model.transcribe(audio, language=self.langs[0] if len(self.langs) == 1 else None, beam_size=1,
                                        vad_filter=True, condition_on_previous_text=False, task="transcribe")
        return " ".join(s.text.strip() for s in segs).strip()


class WorkerTranscriber(Transcriber):
    """faster-whisper in Nimbus's speech venv, reached through `meeting_capture.py --worker`."""

    def __init__(self, python: str, model: str = ""):
        env = dict(os.environ, **({"NIMBUS_WHISPER": model} if model else {}))
        self.proc = subprocess.Popen([python, os.path.abspath(__file__), "--worker"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, text=True, bufsize=1, encoding="utf-8")
        self.n = 0

    def transcribe(self, pcm: bytes) -> str:
        self.n += 1
        self.proc.stdin.write(json.dumps({"id": self.n, "pcm": base64.b64encode(pcm).decode()}) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise CaptureError("the speech worker stopped")
        o = json.loads(line)
        if o.get("error"):
            raise CaptureError(o["error"])
        return str(o.get("text", ""))

    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.terminate()
        except Exception:  # noqa: BLE001
            pass


def _venv_pythons() -> list[str]:
    roots = [os.environ.get("NIMBUS_VENV", ""),
             os.path.join(os.environ.get("LOCALAPPDATA", ""), "nimbus", "venv") if WIN else "",
             os.path.expanduser("~/.local/share/nimbus/venv"), os.path.expanduser("~/AI/caller/.venv")]
    sub = ("Scripts", "python.exe") if WIN else ("bin", "python")
    return [p for p in (os.path.join(r, *sub) for r in roots if r) if os.path.isfile(p)]


def make_transcriber(cfg: dict | None = None) -> Transcriber | None:
    """faster-whisper here if this Python has it, else Nimbus's speech venv, else None (audio is kept instead)."""
    model = str((cfg or {}).get("meeting_model") or "")
    try:
        import faster_whisper  # noqa: F401
        import numpy  # noqa: F401
        return FasterWhisperTranscriber(model)
    except ImportError:
        pass
    for py in _venv_pythons():
        try:
            return WorkerTranscriber(py, model)
        except OSError:
            continue
    return None


def _worker_main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    t = FasterWhisperTranscriber(os.environ.get("NIMBUS_WHISPER", ""))
    for line in sys.stdin:
        try:
            o = json.loads(line)
            text = t.transcribe(base64.b64decode(o["pcm"]))
            print(json.dumps({"id": o["id"], "text": text}, ensure_ascii=False), flush=True)
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"id": 0, "error": str(e)}), flush=True)


# ================================================================ one recording

def _private_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)
    if not WIN:
        os.chmod(path, 0o700)


def _write_private(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    if not WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class Session:
    """Captures the given tracks, transcribes them as they arrive, and writes the transcript on stop()."""

    def __init__(self, root: str, title: str = "", kind: str = "meeting", sources: dict[str, Source] | None = None,
                 transcriber: Transcriber | None = None, keep_audio: bool = False, clock=time.time,
                 segmenter=Segmenter, notes: list[str] | None = None):
        self.kind = kind if kind in KINDS else "meeting"
        self.title = title.strip() or KINDS[self.kind]
        self.sources = sources or {}
        self.transcriber = transcriber
        self.keep_audio = keep_audio or transcriber is None  # no speech model: the audio is all there is
        self.clock = clock
        self.notes = list(notes or [])
        self.segs = {t: segmenter() for t in self.sources}
        self.entries: list[dict] = []
        self.bookmarks: list[dict] = []
        self.errors: dict[str, str] = {}
        self.lock = threading.Lock()
        self.q: queue.Queue = queue.Queue()
        self.stop_ev = threading.Event()
        self.threads: list[threading.Thread] = []
        self.worker: threading.Thread | None = None
        self.wavs: dict[str, wave.Wave_write] = {}
        self.live: list[str] = []
        self.started = 0.0
        self.ended = 0.0
        self.result: dict | None = None
        self.date = dt.datetime.now()
        self.folder = self._pick_folder(root)

    def _pick_folder(self, root: str) -> str:
        base = os.path.join(root, f"{self.date:%Y-%m-%d}-{slug(self.title) or self.kind}")
        path, n = base, 1
        while os.path.exists(path):
            n += 1
            path = f"{base}-{n}"
        return path

    # ---- running
    def start(self) -> None:
        _private_dir(os.path.dirname(self.folder))
        _private_dir(self.folder)
        for name, src in self.sources.items():
            try:
                src.start()
                self.live.append(name)
            except CaptureError as e:
                self.errors[name] = str(e)
        if not self.live:
            raise CaptureError("; ".join(self.errors.values()) or "no audio source to record")
        self.started = self.clock()
        for name in self.live:
            if self.keep_audio:
                w = wave.open(os.path.join(self.folder, f"{name}.wav"), "wb")
                w.setnchannels(1)
                w.setsampwidth(BPS)
                w.setframerate(RATE)
                self.wavs[name] = w
            t = threading.Thread(target=self._reader, args=(name,), daemon=True)
            t.start()
            self.threads.append(t)
        self.worker = threading.Thread(target=self._transcribe_loop, daemon=True)
        self.worker.start()

    def _reader(self, name: str) -> None:
        src, seg = self.sources[name], self.segs[name]
        try:
            while True:
                data = src.read(CHUNK)
                if not data:
                    break
                if name in self.wavs:
                    self.wavs[name].writeframes(data)
                for u in seg.feed(data):
                    self.q.put((name, *u))
        except Exception as e:  # noqa: BLE001
            self.errors[name] = f"stopped: {e}"
        last = seg.flush()
        if last:
            self.q.put((name, *last))

    def _transcribe_loop(self) -> None:
        done = 0
        while True:
            item = self.q.get()
            if item is None:
                return
            name, start, end, pcm = item
            if not self.transcriber:
                continue
            try:
                text = self.transcriber.transcribe(pcm).strip()
            except Exception as e:  # noqa: BLE001
                self.errors["speech"] = str(e)
                text = ""
            if not text:
                continue
            with self.lock:
                self.entries.append({"start": round(start, 2), "end": round(end, 2), "track": name,
                                     "speaker": TRACKS[name], "text": text})
            done += 1
            if done % 8 == 0:
                self._save(final=False)

    # ---- the user's marks
    def elapsed(self) -> float:
        return (self.ended or self.clock()) - self.started if self.started else 0.0

    def bookmark(self, note: str = "") -> dict:
        with self.lock:
            b = {"at": round(self.elapsed(), 2), "note": note.strip(), "n": len(self.bookmarks) + 1}
            self.bookmarks.append(b)
            return b

    def status(self) -> dict:
        with self.lock:
            return {"title": self.title, "kind": self.kind, "elapsed": self.elapsed(), "tracks": list(self.live),
                    "bookmarks": len(self.bookmarks), "lines": len(self.entries), "folder": self.folder,
                    "errors": dict(self.errors), "recording": not self.stop_ev.is_set()}

    # ---- finishing
    def stop(self, wait: float = 120.0) -> dict:
        if self.result is not None:
            return self.result
        self.ended = self.clock()
        self.stop_ev.set()
        for name in self.live:
            self.sources[name].stop()
        for t in self.threads:
            t.join(timeout=5)
        self.q.put(None)
        if self.worker:
            self.worker.join(timeout=wait)
        complete = not (self.worker and self.worker.is_alive())
        for w in self.wavs.values():
            try:
                w.close()
            except Exception:  # noqa: BLE001
                pass
        close = getattr(self.transcriber, "close", None)
        if close:
            close()
        self._save(final=True, complete=complete)
        self.result = {"folder": self.folder, "json": os.path.join(self.folder, "transcript.json"),
                       "md": os.path.join(self.folder, "transcript.md"), "lines": len(self.entries),
                       "bookmarks": len(self.bookmarks), "seconds": self.ended - self.started, "complete": complete,
                       "audio": sorted(self.wavs)}
        return self.result

    def document(self, final: bool, complete: bool = True) -> dict:
        with self.lock:
            entries = sorted(self.entries, key=lambda e: (e["start"], e["track"]))
            return {"title": self.title, "kind": self.kind, "date": self.date.strftime("%Y-%m-%d"),
                    "started": self.date.isoformat(timespec="seconds"),
                    "duration": round(self.elapsed(), 1), "recording": not final, "complete": complete,
                    "speakers": {t: TRACKS[t] for t in self.live},
                    "unavailable": {t: r for t, r in self.errors.items() if t in self.sources and t not in self.live},
                    "notes": self.notes + ([] if self.transcriber else ["No speech model was available: audio was saved instead."]),
                    "bookmarks": list(self.bookmarks), "entries": entries}

    def _save(self, final: bool, complete: bool = True) -> None:
        doc = self.document(final, complete)
        try:
            _write_private(os.path.join(self.folder, "transcript.json"), json.dumps(doc, ensure_ascii=False, indent=2))
            _write_private(os.path.join(self.folder, "transcript.md"), to_markdown(doc))
        except OSError as e:
            self.errors["save"] = str(e)


def to_markdown(doc: dict) -> str:
    lines = [f"# {doc['title']}", "", f"{doc['date']} · {hms(doc['duration'])} · "
             + ", ".join(f"{t} = {s}" for t, s in doc["speakers"].items()), ""]
    if doc.get("recording"):
        lines += ["_Still recording: this is a checkpoint._", ""]
    elif not doc.get("complete", True):
        lines += ["_Some audio was not transcribed before saving._", ""]
    for n in doc.get("notes", []):
        lines += [f"_{n}_", ""]
    for t, r in doc.get("unavailable", {}).items():
        lines += [f"_The {t} track was not recorded: {r}_", ""]
    marks = sorted(doc["bookmarks"], key=lambda b: b["at"])
    if marks:
        lines += ["## Bookmarks", ""]
        lines += [f"- [{hms(b['at'])}] {b['note'] or 'Marked'}" for b in marks]
        lines.append("")
    lines += ["## Transcript", ""]
    items = [(e["start"], 1, e) for e in doc["entries"]] + [(b["at"], 0, b) for b in marks]
    for _, kind, x in sorted(items, key=lambda i: (i[0], i[1])):
        if kind:
            lines.append(f"**[{hms(x['start'])}] {x['speaker']}:** {x['text']}")
        else:
            lines.append(f"> Bookmark {x['n']}" + (f": {x['note']}" if x["note"] else ""))
        lines.append("")
    if not doc["entries"]:
        lines.append("_Nothing was transcribed._")
    return "\n".join(lines).rstrip() + "\n"


# ================================================================ spotting a call

CALL_APPS = {  # app -> (window title/class that means a call is on, name of an app using the mic)
    "Zoom": (r"zoom meeting|zoom workplace|^zoom$", r"zoom"),
    "Google Meet": (r"^meet\b|meet\.google|meet [-–] ", r"meet"),
    "Teams": (r"\| microsoft teams|teams meeting", r"teams"),
    "Discord": (r"$^", r"discord"),  # the Discord window is always open: only the mic tells a call
}


def mic_users() -> list[str]:
    """Names of the apps recording from the microphone right now (Linux, pactl)."""
    if WIN or MAC or not _which("pactl"):
        return []
    try:
        out = subprocess.run(["pactl", "list", "source-outputs"], capture_output=True, text=True, timeout=3, encoding="utf-8").stdout
    except (OSError, subprocess.SubprocessError):
        return []
    names = re.findall(r'(?:application\.name|application\.process\.binary) = "([^"]*)"', out)
    return [n for n in names if n.lower() not in ("parec", "pw-record", "nimbus", "python", "python3")]


def detect_call(windows: list[dict], mics: list[str]) -> str | None:
    """The call app that looks active: a call window title, or the app holding the microphone."""
    for app, (title_rx, mic_rx) in CALL_APPS.items():
        for w in windows:
            if re.search(title_rx, str(w.get("title", "")).strip(), re.I) and app != "Discord" \
                    and (app != "Google Meet" or re.search(r"chrom|firefox|brave|edge|vivaldi|zen", str(w.get("class", "")), re.I)):
                return app
        if any(re.search(mic_rx, m, re.I) for m in mics):
            return app
    return None


def current_call() -> str | None:
    try:
        import desktop
        windows = desktop.list_windows()
    except Exception:  # noqa: BLE001
        windows = []
    try:
        return detect_call(windows, mic_users())
    except Exception:  # noqa: BLE001
        return None


# ================================================================ the daemon's side

class Manager:
    """One recording at a time, driven by voice (quick.py), the hotkey, and the card's buttons."""

    def __init__(self):
        self.cfg: dict = {}
        self.session: Session | None = None
        self.lock = threading.RLock()
        self.declined: dict[str, float] = {}
        self.make_sources = build_sources
        self.make_transcriber = make_transcriber

    def configure(self, cfg: dict) -> None:
        self.cfg = cfg or {}

    @property
    def root(self) -> str:
        return os.path.expanduser(str(self.cfg.get("meeting_dir") or os.path.join(HOME, "Documents", "Nimbus meetings")))

    def active(self) -> bool:
        s = self.session
        return bool(s and not s.stop_ev.is_set())

    def card(self, final: dict | None = None) -> dict:
        s = self.session
        if final:
            text = f"{final['lines']} lines · {final['bookmarks']} bookmark{'s' * (final['bookmarks'] != 1)} · {hms(final['seconds'])}\n{final['folder']}"
            if not final["complete"]:
                text += "\nSome audio was not transcribed in time."
            return {"type": "info", "icon": "description", "title": f"{KINDS[s.kind] if s else 'Meeting'} saved", "text": text,
                    "id": "meeting", "seconds": int(final["seconds"]), "lines": final["lines"], "bookmarks": final["bookmarks"],
                    "actions": [{"label": "Open", "symbol": "folder_open", "what": "open", "arg": final["folder"]}]}
        st = s.status()
        who = " + ".join(TRACKS[t] for t in st["tracks"])
        extra = f" · {st['bookmarks']} bookmark{'s' * (st['bookmarks'] != 1)}" if st["bookmarks"] else ""
        note = "".join(f"\n{r}" for r in list(st["errors"].values())[:2])
        return {"type": "info", "icon": "fiber_manual_record", "title": f"Recording {st['kind']}", "id": "meeting",
                "text": f"{who}{extra} · stays on this PC{note}", "recording": True,
                "started": s.started, "actions": [{"label": "Mark", "symbol": "bookmark", "what": "meeting_mark"},
                                                  {"label": "Stop", "symbol": "stop", "what": "meeting_stop"}]}

    def start(self, kind: str = "meeting", title: str = "") -> dict:
        with self.lock:
            if self.active():
                return {"say": "Already recording", "card": self.card()}
            sources, notes = self.make_sources(self.cfg)
            s = Session(self.root, title, kind, sources, self.make_transcriber(self.cfg),
                        bool(self.cfg.get("meeting_keep_audio")), notes=notes)
            try:
                s.start()
            except CaptureError:
                getattr(s.transcriber, "close", lambda: None)()
                raise
            self.session = s
        say = f"Recording the {s.kind}"
        if len(s.live) == 1:
            say += f", {TRACKS[s.live[0]]} track only"
        return {"say": say, "card": self.card()}

    def stop(self, emit=None) -> dict:
        with self.lock:
            s = self.session
            if not s or s.stop_ev.is_set():
                return {"say": "I'm not recording"}
            if emit:
                emit("status", "Finishing the transcript…")
            res = s.stop()
            self.session = s
        say = f"Saved {res['lines']} lines" + (f" and {res['bookmarks']} bookmarks" if res["bookmarks"] else "")
        return {"say": say, "card": self.card(res)}

    def mark(self, note: str = "") -> dict:
        if not self.active():
            return {"say": "I'm not recording"}
        b = self.session.bookmark(note)
        return {"say": f"Marked {hms(b['at'])}", "card": self.card()}

    def status(self) -> dict:
        if not self.active():
            return {"say": "I'm not recording"}
        return {"say": f"Recording for {hms(self.session.elapsed())}", "card": self.card()}

    def offer(self, app: str) -> dict:
        return {"type": "info", "icon": "mic", "title": f"{app} call detected",
                "text": "Record it? Your mic and the call audio are transcribed here, nothing is uploaded.",
                "id": "meeting-offer", "actions": [{"label": "Not now", "symbol": "close", "what": "meeting_offer_no", "arg": app},
                                                   {"label": "Record", "symbol": "fiber_manual_record", "what": "meeting_start", "arg": "meeting"}]}

    def handle(self, a: dict) -> dict:
        """quick.py's {"do": "meeting", ...} actions."""
        what = a.get("what")
        try:
            if what == "start":
                return self.start(a.get("kind") or "meeting", a.get("title") or "")
            if what == "stop":
                return self.stop(a.get("emit"))
            if what == "toggle":
                return self.stop(a.get("emit")) if self.active() else self.start(a.get("kind") or "meeting", a.get("title") or "")
            if what == "mark":
                return self.mark(a.get("note") or "")
            if what == "status":
                return self.status()
        except CaptureError as e:
            return {"say": f"Couldn't record: {e}"}
        raise ValueError(f"unknown meeting action {what}")

    def shutdown(self) -> None:
        if self.active():
            try:
                self.session.stop(wait=20)
            except Exception:  # noqa: BLE001
                pass


MANAGER = Manager()
atexit.register(lambda: MANAGER.shutdown())


def active() -> bool:
    return MANAGER.active()


def run(a: dict, emit) -> dict:
    return MANAGER.handle(dict(a, emit=emit))


def card_action(what: str, arg, emit) -> None:
    """The card's buttons, and the hotkey ('meeting' command from the bar)."""
    if what == "meeting_offer_no":
        MANAGER.declined[str(arg)] = time.time()
        emit("card", {"type": "cancelled", "id": "meeting-offer"})
        return
    if what == "meeting_start":
        emit("card", {"type": "cancelled", "id": "meeting-offer"})
    r = MANAGER.handle({"what": {"meeting_start": "start", "meeting_stop": "stop", "meeting_mark": "mark",
                                 "meeting_toggle": "toggle", "meeting_status": "status"}[what],
                        "kind": arg if what == "meeting_start" else None, "emit": emit})
    if r.get("card"):
        emit("card", r["card"])
    if r.get("say"):
        emit("say", r["say"])
    try:
        emit("meeting_state", page_state(MANAGER))  # an open Settings > Meetings page follows the hotkey and the card
    except Exception:  # noqa: BLE001
        pass


class Offerer(threading.Thread):
    """Optional: offer to record when a call app looks active. Never starts recording by itself."""

    def __init__(self, emit, manager: Manager = MANAGER, detect=current_call, interval: float = 15.0,
                 cooldown: float = 1800.0, clock=time.time):
        super().__init__(daemon=True)
        self.emit, self.m, self.detect, self.interval, self.cooldown, self.clock = emit, manager, detect, interval, cooldown, clock
        self.offered: dict[str, float] = {}
        self.gone = 0
        self.follow_config = False  # the daemon's offerer stops offering when the setting is switched off

    def step(self) -> str | None:
        """One look: returns the app offered, if any."""
        if self.follow_config and not self.m.cfg.get("meeting_auto_offer"):
            return None
        app = self.detect()
        if not app:
            self.gone += 1
            if self.gone >= 2:  # the call ended: the next one may be offered again
                self.offered.clear()
            return None
        self.gone = 0
        now = self.clock()
        if self.m.active() or app in self.offered or now - self.m.declined.get(app, -1e9) < self.cooldown:
            return None
        self.offered[app] = now
        self.emit("card", self.m.offer(app))
        return app

    def run(self) -> None:
        while True:
            time.sleep(self.interval)
            try:
                self.step()
            except Exception:  # noqa: BLE001
                pass


_OFFERER: Offerer | None = None


def start_offers(cfg: dict, emit) -> Offerer | None:
    """Start the call-offer watcher once (no-op when it is off in config or already running)."""
    global _OFFERER
    if not cfg.get("meeting_auto_offer"):
        return None
    if _OFFERER is not None:
        return _OFFERER
    o = Offerer(emit)
    o.follow_config = True
    o.start()
    _OFFERER = o
    return o


# ================================================================ the Settings > Meetings page

def default_dir() -> str:
    return os.path.join(HOME, "Documents", "Nimbus meetings")


def clean_settings(o: dict) -> dict:
    """The page's options as config values. Raises ValueError with a sentence the page shows as is."""
    out: dict = {}
    if "dir" in o:
        d = str(o.get("dir") or "").strip()
        if len(d) > 400 or "\n" in d or "\x00" in d:
            raise ValueError("That is not a usable folder name.")
        if d:
            p = os.path.expanduser(d)
            if not os.path.isabs(p):
                raise ValueError("Use a full folder path, for example ~/Documents/Meetings.")
            if os.path.exists(p) and not os.path.isdir(p):
                raise ValueError("That path is a file, not a folder.")
        out["meeting_dir"] = d
    if "mic" in o:
        m = str(o.get("mic") or "").strip()
        if len(m) > 200 or "\n" in m or "\x00" in m:
            raise ValueError("That is not a usable microphone name.")
        out["meeting_mic"] = m
    if "keep_audio" in o:
        out["meeting_keep_audio"] = o.get("keep_audio") is True
    if "auto_offer" in o:
        out["meeting_auto_offer"] = o.get("auto_offer") is True
    return out


def page_state(m: Manager | None = None, error: str = "", note: str = "") -> dict:
    """What Settings > Meetings shows. No transcript text: only counts, times and folders."""
    m = m or MANAGER
    cfg = m.cfg or {}
    s = m.session
    out: dict = {"recording": m.active(), "error": error, "note": note,
                 "settings": {"dir": str(cfg.get("meeting_dir") or ""), "default_dir": default_dir(), "mic": str(cfg.get("meeting_mic") or ""),
                              "keep_audio": bool(cfg.get("meeting_keep_audio")), "auto_offer": bool(cfg.get("meeting_auto_offer"))},
                 "folder_root": m.root, "current": None, "last": None}
    if s is not None:
        st = s.status()
        if st["recording"]:
            out["current"] = {"title": st["title"], "kind": st["kind"], "started": s.started, "tracks": st["tracks"],
                              "bookmarks": st["bookmarks"], "lines": st["lines"], "folder": st["folder"], "errors": st["errors"]}
        elif s.result:
            out["last"] = {"folder": s.result["folder"], "lines": s.result["lines"], "bookmarks": s.result["bookmarks"],
                           "seconds": round(s.result["seconds"]), "complete": s.result["complete"]}
    return out


def page_command(o: dict, cfg: dict, save, emit, manager: Manager | None = None) -> None:
    """{"cmd":"meeting_page","op": state|start|stop|mark|set|open, ...}. Always answers with a meeting_state event.
    set: dir, mic, keep_audio, auto_offer (new options apply from the next recording)."""
    m = manager or MANAGER
    if m.cfg is not cfg:
        m.configure(cfg)
    op = str(o.get("op") or "state")
    err = note = ""
    try:
        if op == "set":
            vals = clean_settings(o)
            for k, v in vals.items():
                save(k, v)
                cfg[k] = v
            if vals.get("meeting_auto_offer"):
                start_offers(cfg, emit)
            note = "Saved. New options apply from the next recording." if m.active() else "Saved."
        elif op in ("start", "stop", "mark"):
            kind = str(o.get("kind") or "meeting")
            r = m.handle({"what": op, "kind": kind if kind in KINDS else "meeting", "title": str(o.get("title") or "")[:80],
                          "note": str(o.get("note") or "")[:200], "emit": emit})
            if r.get("card"):
                emit("card", r["card"])
            if r.get("say"):
                emit("say", r["say"])
                if str(r["say"]).startswith("Couldn't record"):
                    err = str(r["say"])
        elif op == "open":
            target = m.session.folder if m.session is not None and m.session.result else m.root
            if not os.path.isdir(target):
                target = m.root
            if os.path.isdir(target):
                import quick  # noqa: PLC0415
                quick.open_path(target)
            else:
                err = "There is no meetings folder yet. It is created with the first recording."
        elif op != "state":
            err = "Unknown meeting action."
    except ValueError as e:
        err = str(e)
    except Exception as e:  # noqa: BLE001
        err = f"Meetings: {e}"
    emit("meeting_state", page_state(m, err, note))


if __name__ == "__main__" and "--worker" in sys.argv:
    _worker_main()
