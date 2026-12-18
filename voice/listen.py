# Local speech service. In hands-free mode only completed, speaker-checked turns go to the local intent gate.
# Commands: auto on | auto off | profile enroll/cancel/forget | start | stop | cancel | quit
from concurrent.futures import ThreadPoolExecutor
# Audio: parec from the default PipeWire source on Linux, the sounddevice package on Windows; 16 kHz mono s16le.
import ctypes, glob, json, os, queue, subprocess, sys, threading, time
# Small mel transforms take longer when BLAS schedules every core.
os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from attention import WAKE
from speaker import Profile
from streaming import Decoder, Detector, Turns, FRAME, SpeakerMismatch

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

def say(**kw):
    with out_lock:
        sys.stdout.write(json.dumps(kw, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def _cached(name: str, exact=False) -> bool:
    """Is this faster-whisper model already downloaded (Hugging Face cache)?"""
    hub = os.environ.get("HF_HUB_CACHE") or os.path.join(os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface"), "hub")
    try:
        return any((d.endswith("--" + name) if exact else name in d) for d in os.listdir(hub))
    except OSError:
        return False


def _load(name: str, device: str, compute: str):
    if not _cached(name):  # the first start downloads it: say so, instead of looking deaf for minutes
        say(status=f"Downloading the speech model ({name}, once)…")
    return WhisperModel(name, device=device, compute_type=compute, cpu_threads=4)


try:
    from faster_whisper import WhisperModel
    import ctranslate2
    model = None
    if ctranslate2.get_cuda_device_count() > 0:
        try:
            model = _load(os.environ.get("NIMBUS_WHISPER", "large-v3-turbo"), "cuda", "float16")
        except Exception as e:
            print(f"GPU speech model failed, using CPU: {e}", file=sys.stderr)
    if model is None:
        default = "small.en" if _cached("small.en") and not _cached("faster-whisper-small", exact=True) else "small"
        model = _load(os.environ.get("NIMBUS_WHISPER", default), "cpu", "int8")
except Exception as e:  # noqa: BLE001
    say(error=f"speech model failed to load: {e}")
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
    if not model.model.is_multilingual:
        lang = "en"
    elif len(LANGS) == 1:
        lang = LANGS[0]
    else:
        try:
            _, _, probs = model.detect_language(audio)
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
    if auto["on"]:
        # A tap selects the next turn on the existing stream. Do not open
        # another microphone or suspend the endpoint detector.
        with focus_lock:
            if profile.busy or profile.failed:
                say(listening=False, error="Voice profile unavailable or still being set up")
                return
            if auto["focus"] is not None:
                return
            state["gen"] += 1
            auto["focus"] = state["gen"]
            say(listening=True)
            timer = threading.Timer(10, finish_focus, args=(state["gen"], ""))
            timer.daemon = True
            timer.start()
        return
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


def finish_focus(gen, text):
    with focus_lock:
        if gen is None or auto["focus"] != gen:
            return
        auto["focus"] = None
        state["gen"] += 1
        if text is None:
            say(listening=False)
        else:
            say(listening=False, final=WAKE.sub("", text).strip())


def stop(final=True):
    focused = auto["focus"]
    if focused is not None:
        finish_focus(focused, None)
        return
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
focus_lock = threading.RLock()
auto = {"on": False, "proc": None, "gen": 0, "focus": None}
JUNK = {"", "you", "thank you.", "thanks for watching!", "thank you for watching.", "bye.", ".", "uh", "um", "hmm"}


profile = Profile(say)
profile.load()
decoder = Decoder(model, LANGS, text_of)
worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hands-free")


def decode_turn(audio):
    if not profile.matches(audio):
        raise SpeakerMismatch()
    with model_lock:
        text = decoder(audio)
    return "" if text.strip().lower() in JUNK else text


def auto_loop(gen):
    # Capture stays independent of inference. Retry a disconnected audio source.
    warned = False
    while auto["gen"] == gen:
        proc = None
        try:
            detector = Detector()
            proc = open_mic(20)
            if auto["gen"] != gen:
                return
            auto["proc"] = proc
            version = (state["gen"], profile.generation)

            def completed(text, latency):
                with focus_lock:
                    if auto["gen"] != gen or version != (state["gen"], profile.generation):
                        return
                    if auto["focus"] is None:
                        say(heard=text, latency_ms=latency, matched=profile.vector is not None)
                    elif not WAKE.fullmatch(text):
                        finish_focus(version[0], text)

            def failed(error):
                finish_focus(version[0], None)
                say(error="Local speech recognition failed (" + type(error).__name__ + ")")

            def skipped(reason):
                if auto["gen"] == gen and version == (state["gen"], profile.generation):
                    say(skipped=reason)

            turns = Turns(decode_turn, worker, completed, failed, skipped)
            next_meter = speech_until = peak = 0.0
            speaking = False
            while auto["gen"] == gen:
                data = proc.stdout.read(FRAME * 2)
                if len(data) != FRAME * 2:
                    raise OSError("microphone disconnected")
                if warned:
                    say(status="Microphone reconnected")
                    warned = False
                current = (state["gen"], profile.generation)
                if current != version:
                    turns.reset()
                    detector.reset()
                    version = current
                if state["rec"] is not None:
                    continue
                frame = np.frombuffer(data, np.int16).astype(np.float32) / 32768
                probability = detector(frame)
                # Send a throttled level and speech flag even when the local
                # filters discard the turn. Never include audio or text here.
                now = time.monotonic()
                peak = max(peak, float(np.max(np.abs(frame))))
                if probability >= (0.34 if speaking else 0.58):
                    speech_until = now + 0.16
                if now >= next_meter or speaking != (now < speech_until):
                    speaking = now < speech_until
                    say(speaking=speaking, level=round(min(1.0, peak * 3), 4))
                    next_meter = now + (0.08 if speaking else 0.2)
                    peak = 0.0
                if profile.busy:
                    profile.collect(frame, probability >= 0.6)
                else:
                    turns.feed(frame, probability)
        except Exception as error:
            if auto["gen"] == gen and not warned:
                finish_focus(auto["focus"], None)
                say(error="Voice input unavailable, retrying (" + type(error).__name__ + ")")
                warned = True
        finally:
            if proc is not None:
                if auto["proc"] is proc:
                    auto["proc"] = None
                proc.terminate()
                proc.wait()
        if auto["gen"] == gen:
            time.sleep(1)


def set_auto(on):
    if on == auto["on"]:
        return
    auto["on"] = on
    auto["gen"] += 1
    if on:
        threading.Thread(target=auto_loop, args=(auto["gen"],), daemon=True).start()
    else:
        if auto["focus"] is not None:
            finish_focus(auto["focus"], None)
        profile.command("cancel")
        proc = auto["proc"]
        if proc:
            proc.terminate()
    say(auto=on)


# Warm the short-window inference path once. No microphone input is needed.
try:
    decoder(np.zeros(RATE, dtype=np.float32))
except Exception:
    decoder.fast = False
say(ready=True)
for line in sys.stdin:
    cmd = line.strip()
    if cmd == "auto on":
        set_auto(True)
    elif cmd == "auto off":
        set_auto(False)
    elif cmd in ("profile enroll", "profile forget", "profile cancel"):
        if cmd != "profile enroll" or auto["on"]:
            profile.command(cmd.split()[1])
    elif cmd == "start":
        start()
    elif cmd == "stop":
        threading.Thread(target=stop, daemon=True).start()
    elif cmd == "cancel":
        stop(final=False)
    elif cmd == "quit":
        break
set_auto(False)
stop(final=False)
worker.shutdown(wait=False, cancel_futures=True)
