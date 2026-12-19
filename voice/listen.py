# Push-to-talk daemon for the Nimbus bar (Quickshell). Keeps faster-whisper loaded on the GPU.
# stdin commands, one per line: start | stop | cancel | auto on | auto off | quit
# stdout JSON lines: {"ready":true} {"level":0..1} {"partial":"..."} {"final":"..."} {"error":"..."}
#   always-on mode ("auto on"): the mic stays open, speech is cut into utterances by loudness, and each one is
#   transcribed and sent as {"heard":"...","secs":1.8}; {"speaking":true|false} marks an utterance in progress.
#   Push-to-talk still works and pauses always-on while it runs.
# Onboarding additions (all backward compatible):
#   stdin JSON lines: {"cmd":"meter","on":true|false} {"cmd":"mic","id":"<device>"} {"cmd":"reload"}
#   stdout: {"ev":"voice_status","phase":"loading|downloading|ready|error","pct","device","detail"[,"code","fallback"]}
#           {"ev":"level","level":0..1,"peak":0..1} about 15 a second, only while the meter is on
#           {"ev":"mic_error","code":"mic_busy|mic_none","detail":"..."}
#   The last voice_status is also written to nimbus-voice-status.json beside the log, for the daemon's setup checks.
# Audio: parec from the default PipeWire source on Linux, the sounddevice package on Windows; 16 kHz mono s16le.
import ctypes, glob, json, os, queue, subprocess, sys, threading, time
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # small mel transforms get slower when BLAS spreads over all cores
import numpy as np

WIN = sys.platform == "win32"
if WIN:  # the bar reads our output as UTF-8; the Windows default code page would break Hindi
    for _s in (sys.stdin, sys.stdout):
        _s.reconfigure(encoding="utf-8")

# The venv the installer made (CUDA libraries for faster-whisper live in it); an older location as fallback.
VENVS = (os.environ.get("NIMBUS_VENV", ""),
         os.path.join(os.environ.get("LOCALAPPDATA", ""), "nimbus", "venv") if WIN else "",
         os.path.expanduser("~/.local/share/nimbus/venv"),
         os.path.expanduser("~/AI/caller/.venv"))
if WIN:
    # pip's nvidia-cublas/cudnn wheels put their DLLs in site-packages\nvidia\*\bin; ctranslate2 needs them findable.
    for v in VENVS:
        for d in glob.glob(os.path.join(v, "Lib", "site-packages", "nvidia", "*", "bin")) if v else []:
            try:
                os.add_dll_directory(d)
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            except OSError:
                pass
else:
    base = next((os.path.join(v, "lib") for v in VENVS if v and os.path.isdir(v)), sys.prefix + "/lib")
    for pat in ("*/site-packages/nvidia/cublas/lib/libcublasLt.so.12", "*/site-packages/nvidia/cublas/lib/libcublas.so.12",
                "*/site-packages/nvidia/cudnn/lib/libcudnn*.so.9"):
        for f in sorted(glob.glob(os.path.join(base, pat))):
            try:
                ctypes.CDLL(f, mode=ctypes.RTLD_GLOBAL)
            except OSError:
                pass

out_lock = threading.Lock()
VLOG = os.path.join(os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "nimbus") if WIN
                    else os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "nimbus-voice.log")


def vlog(msg):
    """What the listener heard or threw away (for debug reports)."""
    try:
        if os.path.exists(VLOG) and os.path.getsize(VLOG) > 2_000_000:
            os.replace(VLOG, VLOG + ".1")
        with open(VLOG, "a") as f:
            f.write(time.strftime("%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def say(**kw):
    with out_lock:
        sys.stdout.write(json.dumps(kw, ensure_ascii=False) + "\n")
        sys.stdout.flush()


ENGINE_CACHE_FILES = ("config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*")
STATUS_FILE = os.path.join(os.path.dirname(VLOG), "nimbus-voice-status.json")
status_state = {"phase": "loading", "pct": None, "device": None, "detail": None}


class DownloadError(Exception):
    """The speech model could not be fetched (offline, disk full, blocked)."""


def human_size(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(1, round(n / 1e6))} MB"


def set_status(phase, pct=None, device=None, detail=None, **extra):
    """One voice_status line (and the same JSON in the status file the daemon reads)."""
    status_state.update(phase=phase, pct=pct, device=device, detail=detail)
    say(ev="voice_status", phase=phase, pct=pct, device=device, detail=detail, **extra)
    try:
        with open(STATUS_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"phase": phase, "pct": pct, "device": device, "detail": detail, "pid": os.getpid(),
                       "updated": time.time(), **extra}, f)
        os.replace(STATUS_FILE + ".tmp", STATUS_FILE)
    except OSError:
        pass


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


def _hub() -> str:
    return os.environ.get("HF_HUB_CACHE") or os.path.join(os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface"), "hub")


def _cached(name: str) -> bool:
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


def _download(name: str):
    """Fetch the model ourselves so the progress can be reported; returns a local path (or the name to let
    faster-whisper do it quietly when huggingface_hub is not importable)."""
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
    say(status=f"Downloading the speech model ({name}, once)\u2026")

    sink = open(os.devnull, "w")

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


def _load(name: str, device: str, compute: str):
    path = name if _cached(name) else _download(name)  # the first start downloads it: say so, not look deaf for minutes
    set_status("loading", device=device, detail=name)
    return WhisperModel(path, device=device, compute_type=compute, cpu_threads=4 if device == "cpu" else 0)


def probe_gpu() -> int:
    """CUDA devices ctranslate2 can see (0 on any failure: never crash the voice process over this)."""
    try:
        import ctranslate2
        return int(ctranslate2.get_cuda_device_count())
    except Exception:  # noqa: BLE001
        return 0


model = None
WhisperModel = None


def load_engine() -> bool:
    """Load the speech model: the GPU when ctranslate2 sees one and its libraries load, otherwise a smaller model
    on the CPU (the same on Windows and Linux). Reports every phase as voice_status. Never raises."""
    global model, WhisperModel
    set_status("loading", detail="Checking the speech engine")
    try:
        from faster_whisper import WhisperModel as _W
        WhisperModel = _W
    except Exception as e:  # noqa: BLE001
        set_status("error", detail=f"faster-whisper is not installed: {e}"[:300], code="voice_engine_failed")
        say(error=f"speech model failed to load: {e}")
        return False
    forced = os.environ.get("NIMBUS_WHISPER")
    tries, fallback = [], None
    if probe_gpu() > 0:
        tries.append((forced or "large-v3-turbo", "cuda", "float16"))
    else:
        fallback = "no_gpu"
    tries.append((forced or "small", "cpu", "int8"))
    err = None
    for name, device, compute in tries:
        try:
            model = _load(name, device, compute)
        except Exception as e:  # noqa: BLE001  (no cuBLAS/cuDNN, no VRAM, offline: try the next one rather than stay deaf)
            err = e
            print(f"speech model {name} on {device} failed: {e}", file=sys.stderr)
            if device == "cuda":
                fallback = "gpu_failed"
            continue
        set_status("ready", device=device, detail=name, **({"fallback": fallback} if device == "cpu" and fallback else {}))
        return True
    code = "model_download_failed" if isinstance(err, DownloadError) else "voice_engine_failed"
    set_status("error", detail=str(err)[:300], code=code)
    say(error=f"speech model failed to load: {err}")
    return False


RATE = 16000
model_lock = threading.Lock()
state = {"rec": None, "buf": bytearray(), "gen": 0, "last_partial": ""}
buf_lock = threading.Lock()


LANGS = [l.strip() for l in os.environ.get("NIMBUS_LANGS", "en,hi").split(",") if l.strip()]


def text_of(audio, final):
    # Only the user's languages (default English and Hindi): on short clips Whisper's own guess wanders
    # (it once heard "Nimbus" as Japanese). Never translate. "Nimbus" is a hot word.
    lang = None
    if len(LANGS) == 1:
        lang = LANGS[0]
    else:
        try:
            probs = model.detect_language(audio)[-1]  # (language, probability, all probabilities) in 1.x
            probs = dict(probs) if not isinstance(probs, dict) else probs
            lang = max(LANGS, key=lambda l: probs.get(l, 0.0))
        except Exception:  # noqa: BLE001
            lang = LANGS[0]
    segs, _ = model.transcribe(
        audio,
        language=lang,
        beam_size=5 if final else 1,
        vad_filter=True,
        condition_on_previous_text=False,
        task="transcribe",
        hotwords="Nimbus Claude ChatGPT Discord Spotify",
    )
    return " ".join(s.text.strip() for s in segs).strip()


class SDProc:
    """The bits of a parec Popen the code below uses (stdout.read, terminate, wait), fed by sounddevice on Windows."""

    def __init__(self, latency_ms):
        import sounddevice as sd
        self.q = queue.Queue()
        self.buf = bytearray()
        self.closed = False
        self.stdout = self
        dev = MIC["id"] or None  # a device index or name from sounddevice.query_devices()
        self.stream = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", device=int(dev) if dev and dev.isdigit() else dev,
                                        blocksize=RATE * latency_ms // 1000, callback=self._cb)
        self.stream.start()

    def _cb(self, indata, frames, t, status):
        self.q.put(bytes(indata))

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
                pass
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


def _config_mic() -> str:
    """The input device picked in setup (config.json key "mic"), used when NIMBUS_MIC is not set."""
    base = (os.environ.get("APPDATA") or os.path.expanduser("~")) if WIN else os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    try:
        with open(os.path.join(base, "nimbus", "config.json"), encoding="utf-8") as f:
            return str(json.load(f).get("mic") or "")
    except (OSError, ValueError, AttributeError):
        return ""


MIC = {"id": os.environ.get("NIMBUS_MIC") or _config_mic()}


def open_mic(latency_ms):
    if WIN:
        return SDProc(latency_ms)
    cmd = ["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", f"--latency-msec={latency_ms}"]
    if MIC["id"]:
        cmd.append(f"--device={MIC['id']}")  # a PipeWire source name from `pactl list sources short`
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def samples():
    with buf_lock:
        data = bytes(state["buf"])
    return np.frombuffer(data, np.int16).astype(np.float32) / 32768


def reader(proc, gen):
    chunk = RATE // 20 * 2  # 50 ms of s16
    while state["gen"] == gen:
        data = proc.stdout.read(chunk)
        if not data:
            break
        with buf_lock:
            state["buf"].extend(data)
        a = np.frombuffer(data, np.int16).astype(np.float32) / 32768
        rms = float(np.sqrt(np.mean(a * a))) if a.size else 0.0
        say(level=round(min(1.0, rms * 6), 3))


def partials(gen):
    while state["gen"] == gen and state["rec"] is not None:
        time.sleep(0.9)
        a = samples()
        if a.size < RATE * 0.6 or state["gen"] != gen:
            continue
        if not model_lock.acquire(blocking=False):
            continue
        try:
            t = text_of(a[-RATE * 25:], final=False)
        finally:
            model_lock.release()
        if state["gen"] == gen and state["rec"] is not None and t and t != state["last_partial"]:
            state["last_partial"] = t
            say(partial=t)


def start():
    if state["rec"] is not None:
        return
    state["gen"] += 1
    gen = state["gen"]
    with buf_lock:
        state["buf"] = bytearray()
    state["last_partial"] = ""
    try:
        proc = open_mic(50)
    except Exception as e:  # noqa: BLE001
        say(error=f"microphone failed: {e}")
        return
    state["rec"] = proc
    threading.Thread(target=reader, args=(proc, gen), daemon=True).start()
    threading.Thread(target=partials, args=(gen,), daemon=True).start()
    say(listening=True)


def stop(final=True):
    proc = state["rec"]
    if proc is None:
        return
    state["rec"] = None
    state["gen"] += 1
    time.sleep(0.15)  # the last words still in the pipe
    proc.terminate()
    try:
        rest = proc.stdout.read()
        with buf_lock:
            state["buf"].extend(rest or b"")
    except Exception:  # noqa: BLE001
        pass
    proc.wait()
    say(listening=False)
    if not final:
        return
    a = samples()
    if a.size < RATE * 0.3:
        say(final="")
        return
    with model_lock:
        t = text_of(a, final=True)
    say(final=t)


# ---------------------------------------------------------------- always-on
auto = {"on": False, "proc": None, "gen": 0}
JUNK = {"", "you", "thank you.", "thanks for watching!", "thank you for watching.", "bye.", ".", "uh", "um", "hmm"}


def auto_loop(gen):
    frame = RATE // 50  # 20 ms
    try:
        proc = open_mic(40)
    except Exception as e:  # noqa: BLE001
        say(error=f"microphone failed: {e}")
        return
    auto["proc"] = proc
    floor = 0.004          # running noise floor (rms)
    pre = []               # 300 ms kept before speech starts
    seg = bytearray()
    voiced = 0
    quiet = 0
    talking = False
    while auto["gen"] == gen:
        data = proc.stdout.read(frame * 2)
        if not data:
            break
        if state["rec"] is not None:  # push-to-talk owns the mic for now
            pre, seg, talking, voiced, quiet = [], bytearray(), False, 0, 0
            continue
        a = np.frombuffer(data, np.int16).astype(np.float32) / 32768
        rms = float(np.sqrt(np.mean(a * a))) if a.size else 0.0
        loud = rms > max(floor * 2.8, 0.012)
        # The floor follows the room: quickly down, and slowly up even while "loud", so steady background sound
        # (music from speakers, a fan) stops counting as speech within a few seconds and a voice on top still does.
        if rms < floor:
            floor = floor * 0.9 + rms * 0.1
        else:
            floor = floor * (0.9985 if loud else 0.995) + rms * (0.0015 if loud else 0.005)
        if not talking:
            pre.append(data)
            pre = pre[-15:]
            voiced = voiced + 1 if loud else 0
            if voiced >= 4:  # 80 ms of voice
                talking, quiet = True, 0
                seg = bytearray(b"".join(pre))
                say(speaking=True)
        else:
            seg.extend(data)
            if len(seg) % (RATE // 10 * 2) < len(data):  # every ~50 ms of audio, not every 20 ms chunk
                say(level=round(min(1.0, rms * 6), 3))
            quiet = quiet + 1 if not loud else 0
            if quiet >= 55 or len(seg) > RATE * 2 * 12:  # 1.1 s of quiet (people pause mid-sentence), or 12 s
                talking = False
                say(speaking=False, level=0)
                audio = np.frombuffer(bytes(seg), np.int16).astype(np.float32) / 32768
                pre, seg, voiced = [], bytearray(), 0
                secs = audio.size / RATE
                if secs < 0.5:
                    vlog(f"dropped: too short ({secs:.2f} s)")
                    continue
                threading.Thread(target=hear, args=(audio, secs), daemon=True).start()
    proc.terminate()


def hear(audio, secs):
    with model_lock:
        t = text_of(audio, final=True)
    if t.strip().lower() in JUNK:
        vlog(f"dropped: {t!r} ({secs:.1f} s) looks like noise")
        return
    vlog(f"heard {secs:.1f} s: {t!r}")
    say(heard=t, secs=round(secs, 1))


def set_auto(on):
    if on and not auto["on"]:
        auto["on"] = True
        auto["gen"] += 1
        threading.Thread(target=auto_loop, args=(auto["gen"],), daemon=True).start()
        say(auto=True)
    elif not on and auto["on"]:
        auto["on"] = False
        auto["gen"] += 1
        if auto["proc"]:
            auto["proc"].terminate()
        say(auto=False)


# ---------------------------------------------------------------- level meter (setup screen)
meter = {"on": False, "gen": 0, "proc": None}
METER_HZ = 15


def mic_problem(e) -> str:
    """mic_none when there is no such device, mic_busy for anything else that stopped the stream opening."""
    t = str(e).lower()
    return "mic_none" if isinstance(e, (FileNotFoundError,)) or "no device" in t or "invalid device" in t or "not found" in t else "mic_busy"


def meter_loop(gen):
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
        a = np.frombuffer(data, np.int16).astype(np.float32) / 32768
        if a.size:
            rms = float(np.sqrt(np.mean(a * a)))
            peak = float(np.max(np.abs(a)))
        else:
            rms = peak = 0.0
        say(ev="level", level=round(min(1.0, rms * 6), 3), peak=round(min(1.0, peak), 3))
    proc.terminate()


def set_meter(on):
    on = bool(on)
    if meter["on"] == on:
        return
    meter["on"] = on
    meter["gen"] += 1
    proc = meter["proc"]
    meter["proc"] = None
    if proc is not None:
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass
    if on:
        threading.Thread(target=meter_loop, args=(meter["gen"],), daemon=True).start()


def set_mic(dev):
    """Use another input from now on: the meter and always-on listening reopen on it (push-to-talk picks it up next press)."""
    dev = "" if dev is None else str(dev)
    if dev == MIC["id"]:
        return
    MIC["id"] = dev
    if meter["on"]:
        set_meter(False)
        set_meter(True)
    if auto["on"]:
        set_auto(False)
        set_auto(True)
    say(ev="mic_selected", id=dev)


def reload_engine():
    def run():
        if load_engine():
            say(ready=True)
    if model is None and status_state["phase"] in ("error", "ready"):
        threading.Thread(target=run, daemon=True).start()


def handle(line):
    """One stdin line: the plain commands (start, stop, ...) or a JSON object {"cmd": ...}. Returns False to quit."""
    cmd = line.strip()
    if cmd.startswith("{"):
        try:
            o = json.loads(cmd)
        except ValueError:
            return True
        c = o.get("cmd") if isinstance(o, dict) else None
        if c == "meter":
            set_meter(o.get("on"))
        elif c == "mic":
            set_mic(o.get("id"))
        elif c == "reload":
            reload_engine()
        elif c == "quit":
            return False
        return True
    if cmd in ("start", "auto on") and model is None:
        say(error="speech model is not loaded yet")
    elif cmd == "auto on":
        set_auto(True)
    elif cmd == "auto off":
        set_auto(False)
    elif cmd == "start":
        start()
    elif cmd == "stop":
        threading.Thread(target=stop, daemon=True).start()
    elif cmd == "cancel":
        stop(final=False)
    elif cmd == "quit":
        return False
    return True


def main():
    if load_engine():
        say(ready=True)
    for line in sys.stdin:
        if not handle(line):
            break
    set_meter(False)
    stop(final=False)


if __name__ == "__main__":
    main()
