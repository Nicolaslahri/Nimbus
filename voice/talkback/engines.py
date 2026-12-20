"""Talkback engine adapters.

Local (default): Kokoro-82M (GPU or CPU) and Pocket TTS (CPU fallback).
Online (opt-in, off unless the user turns them on in settings): edge-tts and OpenAI TTS.

Nothing heavy is imported at module import time. torch, kokoro, pocket_tts, huggingface_hub, edge_tts are all
imported lazily inside methods, so importing this module is cheap and works with none of them installed.
Importing it registers the adapters with voice.talkback.core.register_engine.

Model download happens on first enable: call prepare(engine, progress) off the main thread. `progress` is a
callable progress(stage: str, percent: int); progress_for_job(job) adapts a media_jobs.Job to it.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from array import array
from collections import deque
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Tuple

from .core import Audio, Engine, EngineUnavailable, Voice, get_voice, register_engine
from .system import SystemEngine

Progress = Callable[[str, int], None]

KOKORO_REPO = "hexgrad/Kokoro-82M"
KOKORO_RATE = 24000

# ---------------------------------------------------------------------------------------------- helpers


def models_dir() -> Path:
    """Where talkback weights live: NIMBUS_TALKBACK_DIR, else the per-user data dir (same root as media tools)."""
    env = os.getenv("NIMBUS_TALKBACK_DIR")
    if env:
        return Path(env)
    if sys.platform.startswith("win"):
        base = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local")
    else:
        base = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share")
    return base / "nimbus" / "talkback"


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def pick_device(prefer: Optional[str] = None) -> str:
    """'cuda' when torch sees a GPU, else 'cpu'. `prefer` ('cpu'|'cuda'|'auto'|None) overrides when sensible."""
    if prefer == "cpu":
        return "cpu"
    try:
        import torch  # lazy
        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    return "cpu"


def to_pcm16(samples) -> bytes:
    """float samples in [-1, 1] (torch tensor, numpy array or list) -> mono s16le bytes."""
    if hasattr(samples, "detach"):
        samples = samples.detach().cpu().numpy()
    try:
        import numpy as np
        a = np.asarray(samples, dtype="float32").reshape(-1)
        out = (np.clip(a, -1.0, 1.0) * 32767.0).astype("<i2")
        return out.tobytes()
    except ImportError:
        arr = array("h", (int(max(-1.0, min(1.0, float(x))) * 32767) for x in samples))
        if sys.byteorder == "big":
            arr.byteswap()
        return arr.tobytes()


def progress_for_job(job) -> Progress:
    """Adapt a media_jobs.Job (or anything with update(**kw)) to the progress(stage, percent) callable."""
    def cb(stage: str, percent: int) -> None:
        job.update(stage=stage, percent=int(percent))
    return cb


def _noop(stage: str, percent: int) -> None:
    pass


def hf_fetch(repo: str, filename: str, dest: Path, progress: Progress, stage: str, lo: int, hi: int) -> Path:
    """Download one file from the Hugging Face hub into dest, mapping its byte progress onto lo..hi percent.

    Module-level so tests can replace it. Skips the download when the file is already there."""
    target = dest / filename
    if target.exists() and target.stat().st_size > 0:
        progress(stage, hi)
        return target
    try:
        from huggingface_hub import hf_hub_download  # lazy
    except ImportError as e:
        raise EngineUnavailable("huggingface_hub is not installed") from e

    class _Bar:                                       # minimal tqdm stand-in, reports bytes as percent
        def __init__(self, *a, total=None, **k):
            self.total, self.n = total or 0, 0

        def update(self, n=1):
            self.n += n
            if self.total:
                progress(stage, lo + int((hi - lo) * min(1.0, self.n / self.total)))

        def close(self): ...
        def __enter__(self): return self
        def __exit__(self, *a): self.close()
        def set_description(self, *a, **k): ...
        def refresh(self, *a, **k): ...
        def reset(self, *a, **k): ...
        def clear(self, *a, **k): ...
        def set_postfix(self, *a, **k): ...
        @classmethod
        def get_lock(cls): return threading.Lock()
        @classmethod
        def set_lock(cls, *a): ...

    dest.mkdir(parents=True, exist_ok=True)
    progress(stage, lo)
    try:
        path = hf_hub_download(repo, filename, local_dir=str(dest), tqdm_class=_Bar)
    except TypeError:                                 # older huggingface_hub without tqdm_class
        path = hf_hub_download(repo, filename, local_dir=str(dest))
    except Exception as e:
        raise EngineUnavailable(f"download failed for {filename}: {e}") from e
    progress(stage, hi)
    return Path(path)


# ---------------------------------------------------------------------------------------------- Kokoro

_KOKORO_LANG = {"a": "a", "b": "b", "h": "h"}


def _parse_blend(spec: str) -> List[Tuple[str, float]]:
    """'bm_george:0.6,bm_fable:0.4' -> [('bm_george', .6), ('bm_fable', .4)] with weights normalised to sum 1."""
    parts: List[Tuple[str, float]] = []
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        name, _, w = item.partition(":")
        try:
            parts.append((name.strip(), float(w) if w else 1.0))
        except ValueError:
            parts.append((name.strip(), 1.0))
    total = sum(w for _, w in parts) or 1.0
    return [(n, w / total) for n, w in parts]


def kokoro_lang_code(voice_name: str) -> str:
    """Kokoro voice ids start with a language letter: a (US), b (UK), h (Hindi), ..."""
    return voice_name[:1] if voice_name[:1] in _KOKORO_LANG else "a"


class KokoroEngine(Engine):
    """Kokoro-82M via the `kokoro` package. Apache-2.0 code and weights; phonemiser uses espeak-ng (GPL-3, loaded
    as a library, never vendored). First audio 40-60 ms on a 4090."""
    name = "kokoro"
    FALLBACK_VOICE = "bm_george"

    def __init__(self, device: Optional[str] = None, model_dir: Optional[Path] = None,
                 progress: Optional[Progress] = None):
        self.device_pref = device
        self.device: Optional[str] = None
        self.dir = Path(model_dir) if model_dir else models_dir() / "kokoro"
        self.progress = progress or _noop
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._model = None
        self._pipelines: dict = {}
        self._voices: dict = {}

    # -- availability and files

    def available(self) -> bool:
        return _has_module("kokoro") and _has_module("torch")

    def _voice_names(self, voice: Voice) -> List[Tuple[str, float]]:
        v = voice if voice.engine == "kokoro" else get_voice("atlas")
        return _parse_blend(v.engine_voice) or [(self.FALLBACK_VOICE, 1.0)]

    def files_needed(self, voices: Optional[List[Voice]] = None) -> List[str]:
        names = {self.FALLBACK_VOICE}
        for v in voices or []:
            if v.engine == "kokoro":
                names.update(n for n, _ in _parse_blend(v.engine_voice))
        return ["config.json", "kokoro-v1_0.pth"] + [f"voices/{n}.pt" for n in sorted(names)]

    def is_downloaded(self, voices: Optional[List[Voice]] = None) -> bool:
        return all((self.dir / f).exists() for f in self.files_needed(voices))

    def download(self, voices: Optional[List[Voice]] = None, progress: Optional[Progress] = None) -> None:
        """Fetch weights and the given voices' embeddings (about 330 MB plus 0.5 MB per voice)."""
        progress = progress or self.progress
        files = self.files_needed(voices)
        small = [f for f in files if f.startswith("voices/")]
        step = 5.0 / max(1, len(small))
        plan = {"config.json": (0, 2), "kokoro-v1_0.pth": (2, 95)}      # the weights are nearly all the bytes
        for i, f in enumerate(small):
            plan[f] = (95 + int(i * step), 95 + int((i + 1) * step))
        for f in files:
            lo, hi = plan[f]
            hf_fetch(KOKORO_REPO, f, self.dir, progress, "Downloading voice engine", lo, hi)
        progress("Voice engine ready", 100)

    # -- loading and synthesis

    def warmup(self) -> None:
        if not self.available():
            raise EngineUnavailable("kokoro or torch is not installed")
        with self._lock:
            if self._model is not None:
                return
            if not self.is_downloaded():
                self.download()
            self.device = pick_device(self.device_pref)
            self._model = self._load_model()
            self._prime()     # still under the lock: a first real answer waits for it instead of racing it

    def _prime(self) -> None:
        """One throwaway sentence right after loading, so the first real answer does not pay for CUDA/cuDNN kernel
        setup (about 850 ms on the first synth, 40 ms after). Silent, never raises, never reaches the speaker."""
        if self.device != "cuda" or getattr(self, "_primed", False):   # CPU has no kernel setup to hide
            return
        self._primed = True
        try:
            v = get_voice("atlas")
            if not all((self.dir / "voices" / f"{n}.pt").exists() for n, _ in self._voice_names(v)):
                return
            for _ in self._synth("Okay.", v, 1.0):
                pass
        except Exception:  # noqa: BLE001
            log.debug("kokoro prime skipped", exc_info=True)

    def _load_model(self):
        try:
            from kokoro import KModel  # lazy
            m = KModel(repo_id=KOKORO_REPO, config=str(self.dir / "config.json"),
                       model=str(self.dir / "kokoro-v1_0.pth"))
            return m.to(self.device).eval()
        except Exception as e:
            raise EngineUnavailable(f"could not load Kokoro: {e}") from e

    def _pipeline(self, lang: str):
        p = self._pipelines.get(lang)
        if p is None:
            from kokoro import KPipeline  # lazy
            p = KPipeline(lang_code=lang, repo_id=KOKORO_REPO, model=self._model)
            self._pipelines[lang] = p
        return p

    def _voice_tensor(self, voice: Voice):
        """Load (and weight-blend) the voice embedding; cached per voice id."""
        key = voice.id if voice.engine == "kokoro" else "atlas"
        if key in self._voices:
            return self._voices[key]
        import torch  # lazy
        parts = self._voice_names(voice)
        for n, _ in parts:
            if not (self.dir / "voices" / f"{n}.pt").exists():
                self.download([voice])
                break
        pack = None
        for n, w in parts:
            t = torch.load(self.dir / "voices" / f"{n}.pt", weights_only=True).float().cpu() * w  # CPU: KPipeline only accepts a CPU FloatTensor and moves it itself
            pack = t if pack is None else pack + t
        self._voices[key] = pack
        return pack

    def _synth(self, text: str, voice: Voice, speed: float) -> Iterator:
        """Yield float sample arrays. Separate from stream() so tests can replace just the model call."""
        lang = kokoro_lang_code(self._voice_names(voice)[0][0])
        pipe = self._pipeline(lang)
        for res in pipe(text, voice=self._voice_tensor(voice), speed=speed, split_pattern=None):
            audio = getattr(res, "audio", None)
            if audio is None and isinstance(res, tuple):
                audio = res[2]
            if audio is not None:
                yield audio

    def stream(self, text: str, voice: Voice, speed: float) -> Iterator[Audio]:
        self._cancel.clear()
        if self._model is None:
            self.warmup()
        with self._lock:          # a warm-up that is still priming the GPU finishes first (a few ms when it is not)
            pass
        eff = max(0.5, min(2.0, speed * (voice.speed if voice.engine == "kokoro" else 1.0)))
        for samples in self._synth(text, voice, eff):
            if self._cancel.is_set():
                return
            yield Audio(to_pcm16(samples), KOKORO_RATE)

    def cancel(self) -> None:
        self._cancel.set()

    def close(self) -> None:
        with self._lock:
            self._model, self._pipelines, self._voices = None, {}, {}
        try:
            import torch  # lazy
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass


# ---------------------------------------------------------------------------------------------- Kokoro worker

log = logging.getLogger("nimbus.talkback")
WORKER_SCRIPT = Path(__file__).with_name("kokoro_worker.py")


def _venv_dirs() -> List[Path]:
    """The same search order the listener uses (shell.qml): $NIMBUS_VENV, the installer's venv, the older one."""
    win = sys.platform == "win32"
    c = [os.environ.get("NIMBUS_VENV", ""),
         str(Path(os.environ.get("LOCALAPPDATA", "")) / "nimbus" / "venv") if win and os.environ.get("LOCALAPPDATA") else "",
         str(Path.home() / ".local/share/nimbus/venv"), str(Path.home() / "AI/caller/.venv")]
    # Kokoro supports Python 3.12 and older: a Linux whose python3 is newer gets it in "<venv>-tts" (optional_parts.py, install.sh).
    c += [x + "-tts" for x in c[:1] + c[2:3] if x]
    return [Path(x) for x in c if x]


def _venv_python(venv: Path) -> Optional[Path]:
    py = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    return py if py.exists() else None


def _venv_has(venv: Path, *mods: str) -> bool:
    roots = [venv / "Lib/site-packages"] if sys.platform == "win32" else sorted(venv.glob("lib/python*/site-packages"))
    return any(all((r / m).exists() for m in mods) for r in roots)


def find_worker_python() -> Optional[Path]:
    """The python of the first venv in the search order that has both torch and kokoro (a venv without them, such
    as one made only for speech recognition, is skipped). None when there is none."""
    for v in _venv_dirs():
        py = _venv_python(v)
        if py and _venv_has(v, "torch", "kokoro"):
            return py
    return None


class KokoroWorkerEngine(Engine):
    """Kokoro through a child process running a venv python that has torch (see kokoro_worker.py), for a daemon
    whose own Python has none. The worker starts on first use, stays alive, and is started again if it dies."""
    name = "kokoro"
    START_TIMEOUT = 60.0         # the worker prints "ready" after its imports
    LOAD_TIMEOUT = 300.0         # model load, plus the download on a first run
    CHUNK_TIMEOUT = 60.0         # silence in the middle of a line

    def __init__(self, device: Optional[str] = None, model_dir: Optional[Path] = None,
                 progress: Optional[Progress] = None, python: Optional[Path] = None,
                 script: Optional[Path] = None, env: Optional[dict] = None):
        self.device_pref = device
        self.dir = Path(model_dir) if model_dir else models_dir() / "kokoro"
        self.progress = progress or _noop
        self._python, self._script, self._env = python, Path(script) if script else WORKER_SCRIPT, env or {}
        self._local = KokoroEngine(device, model_dir, progress)       # the files on disk, which need no torch
        self._proc: Optional[subprocess.Popen] = None
        self._events: "queue.Queue[dict]" = queue.Queue()
        self._stderr: deque = deque(maxlen=20)
        self._spawn = threading.RLock()
        self._wlock = threading.Lock()
        self._cancel = threading.Event()
        self._id = 0
        self._loaded = False
        self.starts = 0

    # -- availability and files (the same files as the in-process engine)

    def _py(self) -> Optional[Path]:
        return self._python or find_worker_python()

    def available(self) -> bool:
        return self._script.exists() and self._py() is not None

    def files_needed(self, voices: Optional[List[Voice]] = None) -> List[str]:
        return self._local.files_needed(voices)

    def is_downloaded(self, voices: Optional[List[Voice]] = None) -> bool:
        return self._local.is_downloaded(voices)

    def download(self, voices: Optional[List[Voice]] = None, progress: Optional[Progress] = None) -> None:
        self._local.download(voices, progress or self.progress)

    # -- the child process

    def _tail(self) -> str:
        return " | ".join(list(self._stderr)[-3:])

    def _reader(self, proc: subprocess.Popen) -> None:
        try:
            for line in proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict):
                    ev["_p"] = proc.pid
                    self._events.put(ev)
        except (OSError, ValueError):
            pass
        self._events.put({"ev": "exit", "_p": proc.pid})

    def _drain_stderr(self, proc: subprocess.Popen) -> None:
        try:
            for line in proc.stderr:
                line = line.rstrip()
                if line:
                    self._stderr.append(line)
                    log.debug("kokoro worker: %s", line)
        except (OSError, ValueError):
            pass

    def _ensure(self) -> subprocess.Popen:
        """The running worker; starts it (again) when there is none or it died. Raises EngineUnavailable."""
        with self._spawn:
            p = self._proc
            if p is not None and p.poll() is None:
                return p
            if p is not None:
                log.warning("kokoro worker died (exit %s): %s", p.returncode, self._tail())
                self._kill(p)
            py = self._py()
            if py is None or not self._script.exists():
                raise EngineUnavailable("no Python with torch and kokoro found (looked in $NIMBUS_VENV, "
                                        "~/.local/share/nimbus/venv, ~/AI/caller/.venv)")
            env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", **self._env}
            if self.device_pref:
                env["NIMBUS_KOKORO_DEVICE"] = self.device_pref
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            self._events = queue.Queue()
            self._stderr.clear()
            self._loaded = False
            try:
                proc = subprocess.Popen([str(py), str(self._script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1, env=env,
                                        creationflags=flags)
            except OSError as e:
                raise EngineUnavailable(f"could not start the voice worker: {e}") from e
            self._proc = proc
            self.starts += 1
            threading.Thread(target=self._reader, args=(proc,), name="kokoro-worker-out", daemon=True).start()
            threading.Thread(target=self._drain_stderr, args=(proc,), name="kokoro-worker-err", daemon=True).start()
            log.info("kokoro worker started: %s (pid %s)", py, proc.pid)
            try:
                self._wait(lambda ev: ev.get("ev") == "ready", self.START_TIMEOUT, proc, "start")
            except EngineUnavailable:
                self._kill(proc)
                raise
            return proc

    def _kill(self, proc: Optional[subprocess.Popen] = None) -> None:
        with self._spawn:
            proc = proc or self._proc
            if proc is None:
                return
            if proc is self._proc:
                self._proc = None
            try:
                proc.kill()
            except OSError:
                pass
            for f in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    f.close()
                except Exception:  # noqa: BLE001
                    pass

    def _send(self, **cmd) -> bool:
        p = self._proc
        if p is None or p.poll() is not None:
            return False
        try:
            with self._wlock:
                p.stdin.write(json.dumps(cmd, separators=(",", ":")) + "\n")
                p.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def _wait(self, want: Callable[[dict], bool], timeout: float, proc: subprocess.Popen, what: str) -> dict:
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise EngineUnavailable(f"the voice worker did not {what} in {int(timeout)} s")
            try:
                ev = self._events.get(timeout=min(left, 0.5))
            except queue.Empty:
                continue
            if ev.get("_p") != proc.pid:
                continue
            if ev.get("ev") == "exit":
                raise EngineUnavailable(f"the voice worker stopped while it tried to {what}: " + (self._tail() or "no output"))
            if ev.get("ev") == "error" and not ev.get("id"):
                raise EngineUnavailable(str(ev.get("error") or "voice worker error"))
            if want(ev):
                return ev

    # -- Engine API

    def warmup(self) -> None:
        proc = self._ensure()
        if self._loaded:
            return
        self._send(cmd="warm")
        self._wait(lambda ev: ev.get("ev") == "loaded", self.LOAD_TIMEOUT, proc, "load Kokoro")
        self._loaded = True
        log.info("kokoro worker loaded")

    def stream(self, text: str, voice: Voice, speed: float) -> Iterator[Audio]:
        self._cancel.clear()
        for attempt in (0, 1):
            proc = self._ensure()
            self._id += 1
            jid = self._id
            self._send(cmd="synth", id=jid, text=text, voice=voice.id, speed=speed)
            got = False
            last = time.monotonic()
            limit = self.CHUNK_TIMEOUT if (self._loaded or got) else self.LOAD_TIMEOUT
            while True:
                if self._cancel.is_set():
                    return
                try:
                    ev = self._events.get(timeout=0.05)
                except queue.Empty:
                    if time.monotonic() - last > limit:
                        self._kill(proc)
                        raise RuntimeError(f"the voice worker went silent for {int(limit)} s")
                    continue
                if ev.get("_p") != proc.pid:
                    continue
                kind = ev.get("ev")
                if kind == "exit":
                    if got or attempt:
                        raise RuntimeError("the voice worker stopped: " + (self._tail() or "no output"))
                    log.warning("kokoro worker died before speaking; starting it again: %s", self._tail())
                    break
                if ev.get("id") != jid:
                    continue
                last, limit = time.monotonic(), self.CHUNK_TIMEOUT
                if kind == "chunk":
                    got = self._loaded = True
                    yield Audio(base64.b64decode(ev.get("pcm", "")), int(ev.get("rate") or KOKORO_RATE))
                elif kind == "error":
                    raise RuntimeError(str(ev.get("error") or "voice worker error"))
                elif kind == "done":
                    return
            # fell out of the loop: the worker died before any audio; the next pass starts a new one

    def cancel(self) -> None:
        self._cancel.set()
        self._send(cmd="stop", upto=self._id)

    def close(self) -> None:
        with self._spawn:
            p = self._proc
            if p is None:
                return
            self._send(cmd="quit")
            try:
                p.wait(timeout=3)
            except Exception:  # noqa: BLE001
                pass
            self._kill(p)
            self._loaded = False


def make_kokoro(device: Optional[str] = None, progress: Optional[Progress] = None) -> Engine:
    """The Kokoro engine for this Python: in-process when torch and kokoro import here; otherwise the worker that
    runs them in a venv python; otherwise the in-process one (which then reports itself unavailable)."""
    local = KokoroEngine(device=device, progress=progress)
    if local.available():
        return local
    w = KokoroWorkerEngine(device=device, progress=progress)
    return w if w.available() else local


# ---------------------------------------------------------------------------------------------- Pocket TTS


class PocketEngine(Engine):
    """Kyutai Pocket TTS, 100M, CPU-friendly (RTF about 0.2). Code MIT, weights CC-BY-4.0 (attribution needed).
    English only; any non-Pocket voice is spoken as the default Pocket voice."""
    name = "pocket"
    DEFAULT_VOICE = "alba"
    SHIPPED = ("alba", "fantine", "javert", "marius")      # CC0 / CC-BY only; jean and cosette are NC, never used

    def __init__(self, progress: Optional[Progress] = None):
        self.progress = progress or _noop
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._model = None
        self._states: dict = {}
        self.rate = 24000

    def available(self) -> bool:
        return _has_module("pocket_tts")

    def _voice_name(self, voice: Voice) -> str:
        name = voice.engine_voice if voice.engine == "pocket" else self.DEFAULT_VOICE
        return name if name in self.SHIPPED else self.DEFAULT_VOICE

    def warmup(self) -> None:
        if not self.available():
            raise EngineUnavailable("pocket_tts is not installed")
        with self._lock:
            if self._model is not None:
                return
            self.progress("Loading voice engine", 10)    # pocket_tts fetches its own weights on first load
            self._model = self._load_model()
            self.rate = int(getattr(self._model, "sample_rate", 24000) or 24000)
            self.progress("Voice engine ready", 100)

    def _load_model(self):
        try:
            from pocket_tts import TTSModel  # lazy
            return TTSModel.load_model()
        except Exception as e:
            raise EngineUnavailable(f"could not load Pocket TTS: {e}") from e

    def _synth(self, text: str, voice_name: str) -> Iterator:
        state = self._states.get(voice_name)
        if state is None:
            state = self._model.get_state_for_audio_prompt(voice_name)
            self._states[voice_name] = state
        yield from self._model.generate_audio_stream(state, text)

    def stream(self, text: str, voice: Voice, speed: float) -> Iterator[Audio]:
        self._cancel.clear()
        if self._model is None:
            self.warmup()
        gen = self._synth(text, self._voice_name(voice))
        try:
            for samples in gen:
                if self._cancel.is_set():
                    return
                yield Audio(to_pcm16(samples), self.rate)
        finally:
            close = getattr(gen, "close", None)
            if close:
                close()

    def cancel(self) -> None:
        self._cancel.set()

    def close(self) -> None:
        with self._lock:
            self._model, self._states = None, {}


# ---------------------------------------------------------------------------------------------- online

EDGE_VOICES = {"atlas": "en-GB-RyanNeural", "sterling": "en-GB-ThomasNeural", "isla": "en-GB-SoniaNeural",
               "aria": "en-US-AriaNeural", "meera": "hi-IN-SwaraNeural", "arjun": "hi-IN-MadhurNeural",
               "alba": "en-GB-LibbyNeural"}
OPENAI_VOICES = {"atlas": "onyx", "sterling": "echo", "isla": "shimmer", "aria": "nova", "meera": "shimmer",
                 "arjun": "onyx", "alba": "alloy"}
OPENAI_STYLE = {"atlas": "Speak as a calm, dry-witted British butler. Natural pace, understated.",
                "sterling": "Speak as a calm, dry-witted British butler. Natural pace, understated.",
                "isla": "Speak in a warm, calm British accent.",
                "meera": "Speak Hindi naturally, warm and calm.", "arjun": "Speak Hindi naturally, calm."}


def _find_ffmpeg() -> Optional[str]:
    return shutil.which("ffmpeg")


class EdgeTTSEngine(Engine):
    """Microsoft Edge online voices via the optional `edge-tts` package. ONLINE, unofficial API, GPL-3 library that
    the user installs themselves (never bundled). Text leaves the machine. Needs ffmpeg to decode the mp3."""
    name = "edge"

    def __init__(self, timeout: float = 20.0):
        self.timeout = timeout
        self._cancel = threading.Event()

    def available(self) -> bool:
        return _has_module("edge_tts") and bool(_find_ffmpeg())

    def warmup(self) -> None:
        if not _has_module("edge_tts"):
            raise EngineUnavailable("edge-tts is not installed")
        if not _find_ffmpeg():
            raise EngineUnavailable("ffmpeg is needed to decode edge-tts audio")

    def _fetch_mp3(self, text: str, edge_voice: str, rate: str) -> bytes:
        import asyncio
        import edge_tts  # lazy

        async def run() -> bytes:
            buf = bytearray()
            comm = edge_tts.Communicate(text, edge_voice, rate=rate)
            async for ev in comm.stream():
                if self._cancel.is_set():
                    break
                if ev.get("type") == "audio":
                    buf += ev["data"]
            return bytes(buf)
        return asyncio.run(asyncio.wait_for(run(), self.timeout))

    def _decode(self, mp3: bytes) -> bytes:
        ff = _find_ffmpeg()
        if not ff:
            raise EngineUnavailable("ffmpeg not found")
        p = subprocess.run([ff, "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ar", "24000", "-ac", "1", "pipe:1"],
                           input=mp3, capture_output=True, timeout=self.timeout)
        if p.returncode != 0:
            raise RuntimeError("ffmpeg could not decode the audio")
        return p.stdout

    def stream(self, text: str, voice: Voice, speed: float) -> Iterator[Audio]:
        self._cancel.clear()
        self.warmup()
        pct = int(round((max(0.5, min(2.0, speed)) - 1.0) * 100))
        try:
            mp3 = self._fetch_mp3(text, EDGE_VOICES.get(voice.id, EDGE_VOICES["atlas"]), f"{pct:+d}%")
        except Exception as e:
            raise EngineUnavailable(f"edge-tts failed: {e}") from e
        if self._cancel.is_set() or not mp3:
            return
        pcm = self._decode(mp3)
        if pcm and not self._cancel.is_set():
            yield Audio(pcm, 24000)

    def cancel(self) -> None:
        self._cancel.set()


class OpenAITTSEngine(Engine):
    """OpenAI /v1/audio/speech, streamed as raw 24 kHz s16le PCM. ONLINE, needs the user's own API key; text leaves
    the machine. base_url is configurable for compatible servers."""
    name = "openai"
    CHUNK = 4800                                       # 100 ms of audio per read

    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-4o-mini-tts",
                 base_url: str = "https://api.openai.com/v1", timeout: float = 20.0):
        self.api_key = api_key or os.getenv("NIMBUS_OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
        self.model, self.base_url, self.timeout = model, base_url.rstrip("/"), timeout
        self._cancel = threading.Event()
        self._resp = None
        self._lock = threading.Lock()

    def available(self) -> bool:
        return bool(self.api_key)

    def warmup(self) -> None:
        if not self.api_key:
            raise EngineUnavailable("no OpenAI API key set")

    def _request(self, text: str, voice: Voice, speed: float) -> urllib.request.Request:
        body = {"model": self.model, "input": text, "voice": OPENAI_VOICES.get(voice.id, "onyx"),
                "response_format": "pcm", "speed": max(0.5, min(2.0, speed))}
        style = OPENAI_STYLE.get(voice.id)
        if style and "mini-tts" in self.model:           # only gpt-4o-mini-tts accepts instructions
            body["instructions"] = style
        return urllib.request.Request(
            self.base_url + "/audio/speech", data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"})

    def stream(self, text: str, voice: Voice, speed: float) -> Iterator[Audio]:
        self._cancel.clear()
        self.warmup()
        try:
            resp = urllib.request.urlopen(self._request(text, voice, speed), timeout=self.timeout)
        except urllib.error.HTTPError as e:
            e.close()
            raise EngineUnavailable(f"OpenAI TTS error {e.code}") from e
        except (urllib.error.URLError, OSError) as e:
            raise EngineUnavailable(f"OpenAI TTS unreachable: {e}") from e
        with self._lock:
            self._resp = resp
        carry = b""
        try:
            while not self._cancel.is_set():
                try:
                    data = resp.read(self.CHUNK * 2)
                except (OSError, ValueError):            # cancel() closed the socket under us
                    return
                if not data:
                    break
                data = carry + data
                keep = len(data) % 2                       # never split a 16-bit sample
                carry = data[len(data) - keep:] if keep else b""
                data = data[:len(data) - keep]
                if data and not self._cancel.is_set():
                    yield Audio(data, 24000)
        finally:
            with self._lock:
                self._resp = None
            try:
                resp.close()
            except Exception:
                pass

    def cancel(self) -> None:
        self._cancel.set()
        with self._lock:
            resp = self._resp
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------------------------- selection

LOCAL_ENGINES = ("kokoro", "pocket", "system")
ONLINE_ENGINES = ("edge", "openai")
ENGINE_NAMES = ("auto",) + LOCAL_ENGINES + ONLINE_ENGINES

register_engine("kokoro", make_kokoro)
register_engine("pocket", PocketEngine)
register_engine("system", SystemEngine)
register_engine("edge", EdgeTTSEngine)
register_engine("openai", OpenAITTSEngine)


def resolve_engine(preference: str = "auto", online: Optional[dict] = None, device: Optional[str] = None,
                   progress: Optional[Progress] = None, system_kind: str = "", system_voice: str = "") -> Engine:
    """Build the engine to use.

    preference: 'auto' | 'kokoro' | 'pocket' | 'system' | 'edge' | 'openai'.
    auto: Kokoro when it is installed and a GPU is there (or no Pocket); otherwise Pocket on CPU; never online.
    online: the user's opt-in block, e.g. {"edge": true} or {"openai": {"api_key": "...", "model": "..."}}.
            edge/openai are only built when named explicitly AND enabled here; otherwise this raises.
    Raises EngineUnavailable when nothing usable is installed (talkback then stays silent)."""
    online = online or {}
    if preference in ONLINE_ENGINES:
        cfg = online.get(preference)
        if not cfg:
            raise EngineUnavailable(f"online engine {preference!r} is not enabled in settings")
        if preference == "edge":
            return EdgeTTSEngine()
        kw = cfg if isinstance(cfg, dict) else {}
        return OpenAITTSEngine(**{k: kw[k] for k in ("api_key", "model", "base_url") if kw.get(k)})
    k = make_kokoro(device=device, progress=progress)
    p = PocketEngine(progress=progress)
    s = SystemEngine(system_kind, system_voice)
    if preference == "kokoro":
        order = [k]
    elif preference == "pocket":
        order = [p]
    elif preference == "system":
        order = [s]
    else:
        # Automatic never starts a 330 MB download on its own: Kokoro counts once its voices are on disk (Settings >
        # Voice has the download button). A program the computer already has is the last resort.
        kk = [k] if k.available() and k.is_downloaded() else []
        gpu = pick_device(device) == "cuda" if kk else False
        order = (kk + [p] if gpu else ([p] + kk if p.available() else kk)) + [s]
    for e in order:
        if e.available():
            return e
    if preference == "auto" and k.available():
        raise EngineUnavailable("the voices are not downloaded yet: open Settings > Voice and choose Download voices")
    raise EngineUnavailable("no speech engine installed (pip install kokoro, or pocket-tts, or install espeak-ng)")


def prepare(engine: Engine, progress: Optional[Progress] = None) -> None:
    """First-enable setup: download weights (with progress) then load the model. Blocking; call off the main
    thread, e.g. from a media_jobs job. Raises EngineUnavailable on failure."""
    if progress is not None and hasattr(engine, "progress"):
        engine.progress = progress
    engine.warmup()
