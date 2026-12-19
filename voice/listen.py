# Push-to-talk daemon for the Nimbus bar (Quickshell). Keeps faster-whisper loaded on the GPU.
# stdin commands, one per line: start | stop | cancel | auto on | auto off | quit
# stdout JSON lines: {"ready":true} {"level":0..1} {"partial":"..."} {"final":"..."} {"error":"..."}
#   always-on mode ("auto on"): the mic stays open, speech is cut into utterances by loudness, and each one is
#   transcribed and sent as {"heard":"...","secs":1.8}; {"speaking":true|false} marks an utterance in progress.
#   Push-to-talk still works and pauses always-on while it runs.
# Audio: parec from the default PipeWire source on Linux, the sounddevice package on Windows; 16 kHz mono s16le.
import ctypes, glob, json, os, queue, subprocess, sys, threading, time
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # small mel transforms get slower when BLAS spreads over all cores
import numpy as np
import endpoint  # voice/endpoint.py: end-of-speech detection (no model in it, so it is tested on its own)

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


def _cached(name: str) -> bool:
    """Is this faster-whisper model already downloaded (Hugging Face cache)?"""
    hub = os.environ.get("HF_HUB_CACHE") or os.path.join(os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface"), "hub")
    try:
        return any(name in d for d in os.listdir(hub))
    except OSError:
        return False


def _load(name: str, device: str, compute: str):
    compute = os.environ.get("NIMBUS_WHISPER_COMPUTE") or compute  # e.g. int8_float16 for a card short on memory
    if not _cached(name):  # the first start downloads it: say so, instead of looking deaf for minutes
        say(status=f"Downloading the speech model ({name}, once)…")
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
    say(error=f"speech model failed to load: {e}")
    sys.exit(1)

RATE = 16000
model_lock = threading.Lock()
state = {"rec": None, "buf": bytearray(), "gen": 0, "last_partial": "", "lang": None}
buf_lock = threading.Lock()


BEAM = int(os.environ.get("NIMBUS_BEAM", "5") or 5)
LANGS = [l.strip() for l in os.environ.get("NIMBUS_LANGS", "en,hi").split(",") if l.strip()]


def transcribe(audio, final, lang=None):
    """(text, language). Only the user's languages (default English and Hindi): on short clips Whisper's own guess
    wanders (it once heard "Nimbus" as Japanese). Never translate. "Nimbus" is a hot word.
    `lang` skips the language check (about 65 ms on a 4090) when the caller already knows it, e.g. the same
    utterance was checked a moment ago."""
    if lang is None:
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
        beam_size=BEAM if final else 1,
        vad_filter=True,
        condition_on_previous_text=False,
        task="transcribe",
        hotwords="Nimbus Claude ChatGPT Discord Spotify",
        without_timestamps=True,  # one window (clips are at most 25 s): the timestamp tokens only cost decode time
    )
    return " ".join(s.text.strip() for s in segs).strip(), lang


def text_of(audio, final):
    return transcribe(audio, final)[0]


def warm_up():
    """The first decode after loading takes about 3x as long (kernels, memory pools). Pay that before "ready"."""
    try:
        t0 = time.time()
        noise = (np.random.default_rng(1).normal(0, 0.02, RATE * 2)).astype(np.float32)
        transcribe(noise, True)
        transcribe(noise, False)
        vlog(f"model warm-up {time.time() - t0:.2f} s")
    except Exception as e:  # noqa: BLE001  (warm-up must never keep the listener from starting)
        vlog(f"warm-up failed: {e}")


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


class FileProc:
    """Test hook (NIMBUS_MIC_FILE=raw 16 kHz s16le): plays a recording as if it were the mic, at real-time pace, so
    voice/bench.py can time speech-end to dispatch. Writes 'mic-start <unix time>' to stderr on the first read."""

    def __init__(self, path):
        with open(path, "rb") as f:
            self.data = f.read()
        self.pos = 0
        self.t0 = None
        self.stdout = self

    def read(self, n=-1):
        if self.t0 is None:
            self.t0 = time.time()
            print(f"mic-start {self.t0:.4f}", file=sys.stderr, flush=True)
        if n is None or n < 0:
            n = len(self.data) - self.pos
        n = min(n, len(self.data) - self.pos)
        if n <= 0:
            return b""
        self.pos += n
        delay = self.t0 + self.pos / (RATE * 2) - time.time()
        if delay > 0:
            time.sleep(delay)
        return self.data[self.pos - n:self.pos]

    def terminate(self):
        pass

    def wait(self):
        pass


def open_mic(latency_ms):
    if os.environ.get("NIMBUS_MIC_FILE"):
        return FileProc(os.environ["NIMBUS_MIC_FILE"])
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
    """Live text while the key is held: about every 0.4 s, when there is at least 0.3 s of new speech and the model is free."""
    seen = 0
    while state["gen"] == gen and state["rec"] is not None:
        time.sleep(0.2)
        a = samples()
        if a.size < RATE * 0.6 or a.size - seen < RATE * 0.3 or state["gen"] != gen:
            continue
        if not model_lock.acquire(blocking=False):
            continue
        try:
            t, lang = transcribe(a[-RATE * 25:], final=False)
            seen = a.size
        finally:
            model_lock.release()
        if state["gen"] == gen:
            state["lang"] = (lang, seen)  # a final decode of nearly the same audio need not check the language again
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
    state["lang"] = None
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
        known = state["lang"]
        t, _ = transcribe(a, final=True, lang=known[0] if known and known[1] >= a.size * 0.7 and a.size <= RATE * 25 else None)
    say(final=t)


# ---------------------------------------------------------------- always-on
auto = {"on": False, "proc": None, "gen": 0}
JUNK = {"", "you", "thank you.", "thanks for watching!", "thank you for watching.", "bye.", ".", "uh", "um", "hmm"}


probes = {}  # token -> [done event, text or None, language]: quick transcripts made during the silence after speech


def probe(ep, token, audio):
    """Transcribe what was said so far while the user is still in the silence that may end the utterance. The text
    tells the end-of-speech detector whether it can stop waiting (endpoint.classify), and if nothing more is said it
    is the final transcript (same settings as the full decode), so the decode after the end is skipped."""
    rec = probes[token] = [threading.Event(), None, None]
    for old in [k for k in probes if k < token - 4]:
        probes.pop(old, None)
    try:
        if not model_lock.acquire(timeout=0.4):  # busy with another utterance: let the normal path handle this one
            return
        try:
            t0 = time.time()
            rec[1], rec[2] = transcribe(audio, final=True)
            vlog(f"probe {audio.size / RATE:.1f} s in {(time.time() - t0) * 1000:.0f} ms: {rec[1]!r}")
        finally:
            model_lock.release()
        if rec[1]:
            ep.hint(token, rec[1])
            say(live=rec[1])
    except Exception as e:  # noqa: BLE001
        rec[1] = None
        vlog(f"probe failed: {e}")
    finally:
        rec[0].set()


def auto_loop(gen):
    frame = RATE // 50  # 20 ms
    try:
        proc = open_mic(40)
    except Exception as e:  # noqa: BLE001
        say(error=f"microphone failed: {e}")
        return
    auto["proc"] = proc
    ep = endpoint.Endpointer()
    while auto["gen"] == gen:
        data = proc.stdout.read(frame * 2)
        if not data:
            break
        if state["rec"] is not None:  # push-to-talk owns the mic for now
            ep.reset()
            continue
        for kind, val in ep.feed(data):
            if kind == "start":
                say(speaking=True)
            elif kind == "level":
                say(level=val)
            elif kind == "probe":
                threading.Thread(target=probe, args=(ep, *val), daemon=True).start()
            elif kind == "end":
                say(speaking=False, level=0)
                secs = val["secs"]
                if secs < 0.5:
                    vlog(f"dropped: too short ({secs:.2f} s)")
                    continue
                threading.Thread(target=hear, args=(val,), daemon=True).start()
    proc.terminate()


def hear(info):
    t0 = time.time()
    secs, audio = info["secs"], info["audio"]
    t, via = None, "decode"
    rec = probes.pop(info["token"], None) if info["token"] else None
    if rec and rec[0].wait(timeout=2.0) and rec[1] is not None:
        t, via = rec[1], "probe"  # decoded during the silence, from the same audio
    if t is None:
        with model_lock:
            t = transcribe(audio, final=True)[0]
    if t.strip().lower() in JUNK:
        vlog(f"dropped: {t!r} ({secs:.1f} s) looks like noise")
        return
    vlog(f"heard {secs:.1f} s ({info['reason']}, {via}, {(time.time() - t0) * 1000:.0f} ms after the end): {t!r}")
    say(heard=t, secs=round(secs, 1), early=info["reason"] == "early")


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


warm_up()
say(ready=True)
for line in sys.stdin:
    cmd = line.strip()
    if cmd == "auto on":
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
        break
stop(final=False)
