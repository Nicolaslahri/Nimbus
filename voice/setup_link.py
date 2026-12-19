"""The setup screen's link to the voice process, shared by the v2 pipeline and the legacy listener.

voice/listen.py is a thin shell over the listening pipeline (voice/listening/), which knows nothing about the first-run
wizard. This module sits between the bar and whichever engine runs, without changing the engine.

stdin (consumed here, never reaches the engine):
  {"cmd":"meter","on":true|false}   level readings of the mic, for the setup meter
  {"cmd":"mic","id":"<device>"}     use another input (the meter reopens on it; the engine picks it up at its next start)
  {"cmd":"reload"}                  try the speech engine again after an error
stdout (added to what the engine says):
  {"ev":"voice_status","phase":"loading|downloading|ready|error","pct","device","detail"[,"code","fallback"]}
  {"ev":"level","level":0..1,"peak":0..1}   about 15 a second, only while the meter is on
  {"ev":"mic_error","code":"mic_busy|mic_none","detail":"..."}
  {"ev":"mic_selected","id":"..."}
The last voice_status is also written to nimbus-voice-status.json beside the log, for the daemon's setup checks. The
status follows the engine's own lines: {"status":"loading"}, {"ready":true} and {"error":...}. When the speech model
is not on this PC yet it is fetched here first, so the wizard can show a real percentage.
"""
import functools
import glob
import json
import os
import subprocess
import sys
import threading
import time

WIN = sys.platform == "win32"
RATE = 16000
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)  # win_mic sits next to this file

CACHE_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "nimbus") if WIN \
    else os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))
STATUS_FILE = os.path.join(CACHE_DIR, "nimbus-voice-status.json")
ENGINE_CACHE_FILES = ("config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*")
METER_HZ = 15

out_lock = threading.RLock()
status_state = {"phase": "loading", "pct": None, "device": None, "detail": None}
meter = {"on": False, "gen": 0, "proc": None}
_real = {"out": None}


class DownloadError(Exception):
    """The speech model could not be fetched (offline, disk full, blocked)."""


# ---------------------------------------------------------------- output
def real_stdout():
    """The process's real stdout (the engines swap sys.stdout for stderr while they run)."""
    return _real["out"] or sys.__stdout__


def protocol_stdout():
    """What sys.stdout should be for an engine that speaks the protocol: the status-watching filter once installed."""
    return _real.get("filter") or sys.__stdout__


def say(**kw) -> None:
    with out_lock:
        out = real_stdout()
        try:
            out.write(json.dumps(kw, ensure_ascii=False) + "\n")
            out.flush()
        except (OSError, ValueError):
            pass


def set_status(phase, pct=None, device=None, detail=None, **extra) -> None:
    """One voice_status line (and the same JSON in the status file the daemon reads)."""
    status_state.update(phase=phase, pct=pct, device=device, detail=detail)
    say(ev="voice_status", phase=phase, pct=pct, device=device, detail=detail, **extra)
    try:
        os.makedirs(os.path.dirname(STATUS_FILE), exist_ok=True)
        with open(STATUS_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"phase": phase, "pct": pct, "device": device, "detail": detail, "pid": os.getpid(),
                       "updated": time.time(), **extra}, f)
        os.replace(STATUS_FILE + ".tmp", STATUS_FILE)
    except OSError:
        pass


class _OutFilter:
    """sys.stdout stand-in: passes every line through unchanged and turns the engine's loading/ready/error lines into
    voice_status. Lines may arrive in pieces, so it buffers until a newline."""

    def __init__(self, real):
        self._real = real
        self._buf = ""

    def write(self, s):
        with out_lock:
            n = self._real.write(s)
            self._buf += s
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                self._seen(line)
        return n if n is not None else len(s)

    def _seen(self, line):
        if not line.startswith("{"):
            return
        try:
            o = json.loads(line)
        except ValueError:
            return
        if not isinstance(o, dict) or "ev" in o:
            return
        try:
            if o.get("ready") is True:
                set_status("ready", device=_device(), detail=model_name())
            elif o.get("status") == "loading" and status_state["phase"] not in ("downloading", "ready"):
                set_status("loading", device=status_state["device"], detail=status_state["detail"])
            elif "error" in o and status_state["phase"] != "ready" and "speech" in str(o["error"]).lower():
                set_status("error", detail=str(o["error"])[:300], code="voice_engine_failed")
        except Exception:  # noqa: BLE001  (never let the status layer break the voice protocol)
            pass

    def flush(self):
        self._real.flush()

    def __getattr__(self, name):
        return getattr(self._real, name)


class _InFilter:
    """sys.stdin stand-in: the setup commands are handled here, every other line goes on to the engine."""

    def __init__(self, real):
        self._real = real

    def _mine(self, line) -> bool:
        s = line.strip()
        if not s.startswith("{"):
            return False
        try:
            o = json.loads(s)
        except ValueError:
            return False
        c = o.get("cmd") if isinstance(o, dict) else None
        if c == "meter":
            set_meter(o.get("on"))
        elif c == "mic":
            set_mic(o.get("id"))
        elif c == "reload":
            reload_engine()
        else:
            return False
        return True

    def __iter__(self):
        return self

    def __next__(self):
        while True:
            line = self._real.readline()
            if not line:
                raise StopIteration
            if not self._mine(line):
                return line

    def readline(self, *a):
        while True:
            line = self._real.readline(*a)
            if not line or not self._mine(line):
                return line

    def __getattr__(self, name):
        return getattr(self._real, name)


# ---------------------------------------------------------------- the speech model download
def _hub() -> str:
    return os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface"), "hub")


def _repo(name: str):
    """The Hugging Face repo a faster-whisper model name stands for (None: not something we can fetch ourselves)."""
    if os.path.isdir(name):
        return None
    if "/" in name:
        return name
    try:
        from faster_whisper.utils import _MODELS
        return _MODELS.get(name)
    except Exception:  # noqa: BLE001
        return None


def cached(name: str) -> bool:
    """Is this faster-whisper model already downloaded (Hugging Face cache)?"""
    if os.path.isdir(name):
        return True
    repo = _repo(name)
    hub = _hub()
    if repo:
        return bool(glob.glob(os.path.join(hub, "models--" + repo.replace("/", "--"), "snapshots", "*", "model.bin")))
    try:
        return any(name in d for d in os.listdir(hub))
    except OSError:
        return False


def human_size(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(1, round(n / 1e6))} MB"


class _Progress:
    """Bytes downloaded over bytes expected, across the model's files, as whole percents."""

    def __init__(self):
        self.lock = threading.Lock()
        self.total = 0
        self.done = 0
        self.last = -1

    def add_total(self, n):
        with self.lock:
            self.total += int(n or 0)
        self.report()

    def add(self, n):
        with self.lock:
            self.done += int(n or 0)
        self.report()

    def report(self):
        with self.lock:
            if self.total <= 0:
                return
            pct = min(100, int(self.done * 100 / self.total))
            if pct == self.last:
                return
            self.last, size = pct, human_size(self.total)
        set_status("downloading", pct=pct, detail=size, size=self.total)


def download(name: str):
    """Fetch the model ourselves so the progress can be reported; returns a local path (or the name when huggingface_hub
    is not importable). Raises DownloadError."""
    repo = _repo(name)
    if repo is None:
        return name
    try:
        from huggingface_hub import snapshot_download
        from huggingface_hub.utils import tqdm as hf_tqdm
        try:
            from huggingface_hub.utils import enable_progress_bars
            enable_progress_bars()  # a disabled bar never calls update
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        return name
    prog = _Progress()
    set_status("downloading", pct=None, detail=None)  # size and percent follow once the files are listed
    say(status=f"Downloading the speech model ({name}, once)…")
    sink = open(os.devnull, "w", encoding="utf-8")

    class Bar(hf_tqdm):
        def __init__(self, *a, **kw):
            kw["file"] = sink
            super().__init__(*a, **kw)
            if getattr(self, "unit", "") == "B" and getattr(self, "total", None):
                prog.add_total(self.total)

        def update(self, n=1):
            r = super().update(n)
            if getattr(self, "unit", "") == "B":
                prog.add(n)
            return r

    try:
        return snapshot_download(repo, allow_patterns=list(ENGINE_CACHE_FILES), tqdm_class=Bar)
    except Exception as e:  # noqa: BLE001
        raise DownloadError(str(e)[:300]) from e
    finally:
        sink.close()


@functools.lru_cache(maxsize=1)
def _device() -> str:
    try:
        import ctranslate2
        return "cuda" if int(ctranslate2.get_cuda_device_count()) > 0 else "cpu"
    except Exception:  # noqa: BLE001
        return "cpu"


def model_name() -> str:
    return os.environ.get("NIMBUS_WHISPER") or ("large-v3-turbo" if _device() == "cuda" else "small")


def predownload() -> None:
    """When the speech model is not on this PC yet, fetch it with progress before the engine starts (the engine would
    download it silently otherwise, and the wizard would look stuck). Failure is reported; the engine still starts and
    reports its own state."""
    try:
        name = model_name()
        if not cached(name):
            download(name)
    except DownloadError as e:
        set_status("error", detail=str(e)[:300], code="model_download_failed")
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- microphone choice and level meter
def _config_mic() -> str:
    """The input device picked in setup (config.json key "mic"), used when NIMBUS_MIC is not set."""
    base = (os.environ.get("APPDATA") or os.path.expanduser("~")) if WIN \
        else os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    try:
        with open(os.path.join(base, "nimbus", "config.json"), encoding="utf-8") as f:
            return str(json.load(f).get("mic") or "")
    except (OSError, ValueError, AttributeError):
        return ""


MIC = {"id": ""}


def open_mic(latency_ms):
    if WIN:
        import win_mic
        return win_mic.SDProc(latency_ms, device=win_mic.parse_device(MIC["id"]))
    cmd = ["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", f"--latency-msec={latency_ms}"]
    if MIC["id"]:
        cmd.append(f"--device={MIC['id']}")  # a PipeWire source name from `pactl list sources short`
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def mic_problem(e) -> str:
    """mic_none when there is no such device, mic_busy for anything else that stopped the stream opening."""
    t = str(e).lower()
    return "mic_none" if isinstance(e, FileNotFoundError) or "no device" in t or "invalid device" in t or "not found" in t \
        else "mic_busy"


def meter_loop(gen):
    import numpy as np
    try:
        proc = open_mic(50)
    except Exception as e:  # noqa: BLE001
        if meter["gen"] == gen:
            meter["on"] = False
            say(ev="mic_error", code=mic_problem(e), detail=str(e)[:200])
        return
    meter["proc"] = proc
    chunk = RATE // METER_HZ * 2  # one reading per ~67 ms
    while meter["gen"] == gen:
        data = proc.stdout.read(chunk)
        if meter["gen"] != gen:
            break
        if not data:
            meter["on"] = False
            say(ev="mic_error", code="mic_none", detail="the microphone stream ended")
            break
        a = np.frombuffer(data[:len(data) // 2 * 2], np.int16).astype(np.float32) / 32768
        if a.size:
            rms = float(np.sqrt(np.mean(a * a)))
            peak = float(np.max(np.abs(a)))
        else:
            rms = peak = 0.0
        say(ev="level", level=round(min(1.0, rms * 6), 3), peak=round(min(1.0, peak), 3))
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001
        pass


def set_meter(on) -> None:
    on = bool(on)
    if meter["on"] == on:
        return
    meter["on"] = on
    meter["gen"] += 1
    proc, meter["proc"] = meter["proc"], None
    if proc is not None:
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass
    if on:
        threading.Thread(target=meter_loop, args=(meter["gen"],), daemon=True, name="nimbus-meter").start()


def set_mic(dev) -> None:
    """Use another input from now on. The meter reopens on it; the engine reads NIMBUS_MIC when it (re)starts."""
    dev = "" if dev is None else str(dev)
    if dev == MIC["id"]:
        return
    MIC["id"] = dev
    if dev:
        os.environ["NIMBUS_MIC"] = dev
    else:
        os.environ.pop("NIMBUS_MIC", None)
    if meter["on"]:
        set_meter(False)
        set_meter(True)
    say(ev="mic_selected", id=dev)


def reload_engine() -> None:
    """Retry after an error: fetch the model again when it never arrived, then report the state. A dead speech worker
    is restarted by the pipeline's own supervisor."""
    if status_state["phase"] != "error":
        return

    def run():
        predownload()
        if status_state["phase"] != "error":
            set_status("loading", device=_device(), detail=model_name())
    threading.Thread(target=run, daemon=True, name="nimbus-reload").start()


# ---------------------------------------------------------------- install
def _cuda_paths() -> None:
    """pip's nvidia-cublas/cudnn wheels put their DLLs in site-packages\\nvidia\\*\\bin; ctranslate2 needs them findable
    (this process and the speech workers it starts inherit PATH)."""
    if not WIN:
        return
    try:
        import win_mic
        venvs = (os.environ.get("NIMBUS_VENV", ""), os.path.join(os.environ.get("LOCALAPPDATA", ""), "nimbus", "venv"),
                 os.path.expanduser("~/.local/share/nimbus/venv"), os.path.expanduser("~/AI/caller/.venv"))
        for d in win_mic.cuda_dll_dirs(venvs, sys.prefix):
            try:
                os.add_dll_directory(d)
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            except OSError:
                pass
    except Exception:  # noqa: BLE001
        pass


def install(download_model: bool = True) -> None:
    """Call once, first thing in listen.py. Idempotent."""
    if _real["out"] is not None:
        return
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")  # Windows without developer mode cannot symlink the cache
    MIC["id"] = os.environ.get("NIMBUS_MIC") or _config_mic()
    if MIC["id"]:
        os.environ.setdefault("NIMBUS_MIC", MIC["id"])
    _real["out"] = sys.stdout
    _real["filter"] = sys.stdout = _OutFilter(sys.stdout)
    sys.stdin = _InFilter(sys.stdin)
    _cuda_paths()
    set_status("loading", detail="Checking the speech engine")
    if download_model and not os.environ.get("NIMBUS_NO_PREDOWNLOAD"):
        predownload()
