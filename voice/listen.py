# Push-to-talk daemon for the Nimbus bar (Quickshell). Keeps faster-whisper loaded on the GPU.
# stdin commands, one per line: start | stop | cancel | auto on | auto off | quit
# stdout JSON lines: {"ready":true} {"level":0..1} {"partial":"..."} {"final":"..."} {"error":"..."}
#   feedback lines (the bar shows what the listener is doing): {"ev":"status","kind":"model_download|mic|ready","text":..}
#   {"ev":"transcribing"} when speech ended and the words are being worked out, and
#   {"ev":"ignored","reason":"too_short|noise","text":..,"reason_text":..} when an utterance was thrown away.
#   always-on mode ("auto on"): the mic stays open, speech is cut into utterances by loudness, and each one is
#   transcribed and sent as {"heard":"...","secs":1.8}; {"speaking":true|false} marks an utterance in progress.
#   Push-to-talk still works and pauses always-on while it runs.
#   stdin "tts on" / "tts off": Nimbus is speaking aloud. While on, the mic only watches for the user talking over it
#   (barge-in, see converse.BargeInDetector, echo-aware) and says {"bargein":true}; the words then go on as usual.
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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    from converse import BargeInDetector
except ImportError:  # an old install without converse.py: no barge-in, everything else works
    BargeInDetector = None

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


def _cached(name: str) -> bool:
    """Is this faster-whisper model already downloaded (Hugging Face cache)?"""
    hub = os.environ.get("HF_HUB_CACHE") or os.path.join(os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface"), "hub")
    try:
        return any(name in d for d in os.listdir(hub))
    except OSError:
        return False


def _load(name: str, device: str, compute: str):
    if not _cached(name):  # the first start downloads it: say so, instead of looking deaf for minutes
        msg = f"Downloading the speech model ({name}, once)…"
        say(status=msg, ev="status", kind="model_download", text=msg)
    return WhisperModel(name, device=device, compute_type=compute, cpu_threads=4 if device == "cpu" else 0)


try:
    from faster_whisper import WhisperModel
    if WIN:
        # Use the GPU when ctranslate2 sees one and its CUDA libraries load; otherwise a smaller model on the CPU.
        import ctranslate2
        model = None
        if ctranslate2.get_cuda_device_count() > 0:
            try:
                model = _load(os.environ.get("NIMBUS_WHISPER", "large-v3-turbo"), "cuda", "float16")
            except Exception as e:  # noqa: BLE001  (no cuBLAS/cuDNN: fall back rather than stay deaf)
                print(f"GPU speech model failed, using the CPU: {e}", file=sys.stderr)
        if model is None:
            model = _load(os.environ.get("NIMBUS_WHISPER", "small"), "cpu", "int8")
    else:
        model = _load(os.environ.get("NIMBUS_WHISPER", "large-v3-turbo"), "cuda", "float16")
except Exception as e:  # noqa: BLE001
    say(error=f"speech model failed to load: {e}", ev="status", kind="model_download",
        text="The speech model could not start.")
    sys.exit(1)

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
        dev = os.environ.get("NIMBUS_MIC") or None  # a device index or name from sounddevice.query_devices()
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


def open_mic(latency_ms):
    if WIN:
        return SDProc(latency_ms)
    return subprocess.Popen(
        ["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", f"--latency-msec={latency_ms}"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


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
        say(error=f"microphone failed: {e}", ev="status", kind="mic", text="Nimbus can't reach the microphone.")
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
        say(ev="ignored", reason="too_short", reason_text="Too short", text="")
        say(final="")
        return
    say(ev="transcribing")
    with model_lock:
        t = text_of(a, final=True)
    say(final=t)


# ---------------------------------------------------------------- always-on
auto = {"on": False, "proc": None, "gen": 0}
tts = {"on": False, "resume": 0.0, "det": BargeInDetector() if BargeInDetector else None}  # Nimbus is speaking aloud
JUNK = {"", "you", "thank you.", "thanks for watching!", "thank you for watching.", "bye.", ".", "uh", "um", "hmm"}


def auto_loop(gen):
    frame = RATE // 50  # 20 ms
    try:
        proc = open_mic(40)
    except Exception as e:  # noqa: BLE001
        say(error=f"microphone failed: {e}", ev="status", kind="mic", text="Nimbus can't reach the microphone.")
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
        if tts["on"] and tts["det"] and not talking:
            # Nimbus's own voice reaches the mic: not speech to transcribe. Only a clear voice over it counts.
            if not tts["det"].feed(rms):
                pre.append(data)
                pre = pre[-8:]
                continue
            tts["on"] = False
            say(bargein=True)
            vlog("barge-in")
            talking, quiet, voiced = True, 0, 0
            seg = bytearray(b"".join(pre) + data)
            say(speaking=True)
            continue
        if time.time() < tts["resume"]:  # the tail of Nimbus's speech is still in the room
            pre, voiced = [], 0
            continue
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
                    say(ev="ignored", reason="too_short", reason_text="Too short", text="")
                    continue
                threading.Thread(target=hear, args=(audio, secs), daemon=True).start()
    proc.terminate()


def hear(audio, secs):
    say(ev="transcribing")
    with model_lock:
        t = text_of(audio, final=True)
    if t.strip().lower() in JUNK:
        vlog(f"dropped: {t!r} ({secs:.1f} s) looks like noise")
        say(ev="ignored", reason="noise", reason_text="Background noise", text=t.strip())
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


say(ready=True, ev="status", kind="ready", text="Listening is ready")
for line in sys.stdin:
    cmd = line.strip()
    if cmd == "auto on":
        set_auto(True)
    elif cmd == "auto off":
        set_auto(False)
    elif cmd in ("tts on", "tts off"):
        if cmd == "tts on" and tts["det"]:
            tts["det"].reset()
            tts["on"] = True
        else:
            if tts["on"]:
                tts["resume"] = time.time() + 0.3
            tts["on"] = False
    elif cmd == "start":
        start()
    elif cmd == "stop":
        threading.Thread(target=stop, daemon=True).start()
    elif cmd == "cancel":
        stop(final=False)
    elif cmd == "quit":
        break
stop(final=False)
