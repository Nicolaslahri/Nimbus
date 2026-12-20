# LEGACY listener (the pre-v2 single-file loop). voice/listen.py runs this only as a fallback: NIMBUS_LISTEN=legacy,
# a v2 import/startup failure, or a v2 crash loop. Kept byte-for-byte compatible with the v2 protocol.
# Push-to-talk daemon for the Nimbus bar (Quickshell). Keeps faster-whisper loaded on the GPU.
# stdin commands, one per line: start | stop | cancel | auto on | auto off | ptt down | ptt up | mic <...> (setup card, see below) | quit
#   (ptt down/up: the push-to-talk hotkey is held; the wake-word listener ignores the mic until a moment after up)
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
import endpoint  # voice/endpoint.py: end-of-speech detection (no model in it, so it is tested on its own)
import micsetup  # voice/micsetup.py: the saved microphone, gain and noise floor
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ptt  # noqa: E402  (pure Python: the hotkey Gate)
gate = ptt.Gate()
# (offline.py lives next to nimbusd.py: the path insert above is what lets `import offline` work)

WIN = sys.platform == "win32"
if WIN:  # the bar reads our output as UTF-8; the Windows default code page would break Hindi
    for _s in (sys.stdin, sys.stdout):
        _s.reconfigure(encoding="utf-8")

# The venv the installer made (CUDA libraries for faster-whisper live in it); an older location as fallback.
NIMBUS_DATA = os.path.abspath(os.path.expanduser(os.environ["NIMBUS_DATA"])) if os.environ.get("NIMBUS_DATA", "").strip() else ""
VENVS = (os.environ.get("NIMBUS_VENV", ""),
         os.path.join(NIMBUS_DATA, "venv") if NIMBUS_DATA else "",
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
if NIMBUS_DATA:
    _VDIR = NIMBUS_DATA
elif WIN:
    _VDIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "nimbus")
else:
    _VDIR = os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))
VLOG = os.path.join(_VDIR, "nimbus-voice.log")


def vlog(msg):
    """What the listener heard or threw away (for debug reports)."""
    try:
        if os.path.exists(VLOG) and os.path.getsize(VLOG) > 2_000_000:
            os.replace(VLOG, VLOG + ".1")
        with open(VLOG, "a", encoding="utf-8") as f:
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


def _hub() -> str:
    return os.environ.get("HF_HUB_CACHE") or os.path.join(os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface"), "hub")


def _load(name: str, device: str, compute: str):
    compute = os.environ.get("NIMBUS_WHISPER_COMPUTE") or compute  # e.g. int8_float16 for a card short on memory
    # Speech recognition always runs on this PC. With no internet a model that is not downloaded yet cannot be
    # fetched, so the best one that is cached is used instead (see offline.choose_whisper); a cached model is
    # loaded without any network check, which also makes it start quicker.
    import offline
    hub = _hub()
    online = True if name in offline.cached_whisper_models(hub) else offline.tcp_probe(1.5)
    use, note = offline.choose_whisper(name, hub, online)
    if not use:
        raise RuntimeError(note)
    if note == "download":  # the first start downloads it: say so, instead of looking deaf for minutes
        msg = f"Downloading the speech model ({use}, once)…"
        say(status=msg, ev="status", kind="model_download", text=msg)
    elif note:
        say(status=note)
    cached = use in offline.cached_whisper_models(hub)
    kw = dict(device=device, compute_type=compute, cpu_threads=4 if device == "cpu" else 0)
    try:
        return WhisperModel(use, local_files_only=cached, **kw)
    except Exception:
        if cached and online:  # a half-finished download left a folder behind: fetch the rest, as before
            return WhisperModel(use, **kw)
        raise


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
            print(win_mic.stt_banner("cpu", os.environ.get("NIMBUS_WHISPER", "small"), "int8"), file=sys.stderr, flush=True)
        else:
            print(win_mic.stt_banner("cuda", os.environ.get("NIMBUS_WHISPER", "large-v3-turbo"), "float16", win_mic.gpu_name()),
                  file=sys.stderr, flush=True)
    else:
        model = _load(os.environ.get("NIMBUS_WHISPER", "large-v3-turbo"), "cuda", "float16")
        print(f"Speech-to-text on GPU (CUDA): model {os.environ.get('NIMBUS_WHISPER', 'large-v3-turbo')}, compute type float16",
              file=sys.stderr, flush=True)
except Exception as e:  # noqa: BLE001
    say(error=f"speech model failed to load: {e}", ev="status", kind="model_download",
        text="The speech model could not start.")
    sys.exit(1)

RATE = 16000
model_lock = threading.Lock()
state = {"rec": None, "buf": bytearray(), "gen": 0, "last_partial": "", "lang": None}
buf_lock = threading.Lock()


BEAM = int(os.environ.get("NIMBUS_BEAM", "5") or 5)
LANGS = [l.strip() for l in os.environ.get("NIMBUS_LANGS", "en,hi").split(",") if l.strip()]


_hot = {"at": 0.0, "mtime": 0.0, "words": "Nimbus Claude ChatGPT Discord Spotify"}


def _hotwords():
    """Names from nimbusd's vocab module (vocab-hotwords.txt in the config folder), re-read at most every 30 s."""
    now = time.time()
    if now - _hot["at"] > 30:
        _hot["at"] = now
        base = (os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")) if WIN else \
            os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
        try:
            p = os.path.join(base, "nimbus", "vocab-hotwords.txt")
            m = os.path.getmtime(p)
            if m != _hot["mtime"]:
                with open(p, encoding="utf-8") as f:
                    w = f.read().strip()
                if w:
                    _hot["words"], _hot["mtime"] = w[:600], m
        except OSError:
            pass
    return _hot["words"]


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
        hotwords=_hotwords(),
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

    def __init__(self, latency_ms, device=None):
        import sounddevice as sd
        self.q = queue.Queue()
        self.buf = bytearray()
        self.closed = False
        self.stdout = self
        dev = device or micsetup.configured_device() or None  # a device index or name from sounddevice.query_devices()
        if dev and not dev.isdigit():  # a saved device name -> its index (the same mic is listed once per host API)
            i = micsetup.sd_index(dev, list(sd.query_devices()), list(sd.query_hostapis()))
            dev = str(i) if i is not None else None  # unplugged: fall back to the system default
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


def open_mic(latency_ms, device=None, gain=None):
    """The microphone to record from, scaled by the saved gain. One path for everything: an explicit device (setup card
    tests), else the monitor's target (the pinned mic, or the followed system default), else the saved choice / default."""
    if os.environ.get("NIMBUS_MIC_FILE"):  # test hook: a recording plays as if it were the mic
        return FileProc(os.environ["NIMBUS_MIC_FILE"])
    cfg = micsetup.load()
    g = cfg["gain"] if gain is None else gain
    dev = device or mic_mon.target or micsetup.configured_device() or None
    if WIN or sys.platform == "darwin":
        proc = SDProc(latency_ms, dev)
    else:
        proc = subprocess.Popen(micsetup.parec_cmd(dev, latency_ms), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return micsetup.GainProc(proc, g) if abs(g - 1.0) >= 0.01 else proc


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
        known = state["lang"]
        t, _ = transcribe(a, final=True, lang=known[0] if known and known[1] >= a.size * 0.7 and a.size <= RATE * 25 else None)
    say(final=t)


# ---------------------------------------------------------------- always-on
auto = {"on": False, "proc": None, "gen": 0}
wiz = {"on": False, "gen": 0}  # the microphone setup card is measuring: always-on must not hear it as commands
tts = {"on": False, "resume": 0.0, "det": BargeInDetector() if BargeInDetector else None}  # Nimbus is speaking aloud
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
        say(error=f"microphone failed: {e}", ev="status", kind="mic", text="Nimbus can't reach the microphone.")
        return
    auto["proc"] = proc
    ep = endpoint.Endpointer()
    ep.floor = max(0.004, micsetup.load()["floor"])  # running noise floor (rms); starts at what the setup card measured
    while auto["gen"] == gen:
        data = proc.stdout.read(frame * 2)
        if not data:
            break
        if state["rec"] is not None or wiz["on"] or gate.blocked():  # push-to-talk (hotkey or setup card) owns the mic for now
            ep.reset()
            continue
        if tts["on"] and tts["det"] and not ep.talking:
            # Nimbus's own voice reaches the mic: not speech to transcribe. Only a clear voice over it counts.
            a = np.frombuffer(data, np.int16).astype(np.float32) / 32768
            if not tts["det"].feed(float(np.sqrt(np.mean(a * a))) if a.size else 0.0):
                continue
            tts["on"] = False
            say(bargein=True)
            vlog("barge-in")
        if time.time() < tts["resume"]:  # the tail of Nimbus's speech is still in the room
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
                    say(ev="ignored", reason="too_short", reason_text="Too short", text="")
                    continue
                threading.Thread(target=hear, args=(val,), daemon=True).start()
    proc.terminate()
    if auto["gen"] == gen:  # the stream ended by itself (device unplugged): the mic watcher reopens it
        auto["proc"] = None


def hear(info):
    if gate.blocked():  # the hotkey went down while this was queued: it belongs to push-to-talk
        vlog("dropped: push-to-talk held")
        return
    say(ev="transcribing")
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
        say(ev="ignored", reason="noise", reason_text="Background noise", text=t.strip())
        return
    vlog(f"heard {secs:.1f} s ({info['reason']}, {via}, {(time.time() - t0) * 1000:.0f} ms after the end): {t!r}")
    say(heard=t, secs=round(secs, 1), early=info["reason"] == "early")


def set_auto(on):
    if on and not auto["on"]:
        auto["on"] = True
        auto["gen"] += 1
        auto["last"] = time.time()
        threading.Thread(target=auto_loop, args=(auto["gen"],), daemon=True).start()
        say(auto=True)
    elif not on and auto["on"]:
        auto["on"] = False
        auto["gen"] += 1
        if auto["proc"]:
            auto["proc"].terminate()
        say(auto=False)


warm_up()


# ---------------------------------------------------------------- microphone setup card
# stdin: mic list | mic use <id> | mic gain <x> | mic meter on|off | mic floor | mic speech | mic test
# stdout: {"mic": {"kind": "devices"|"level"|"floor"|"speech"|"test"|"saved"|"error", ...}}
def mic(**kw):
    say(mic=kw)


def mic_list():
    cfg = micsetup.load()
    mic_tick()  # refresh the one device list (hot-plug aware) the card and the bar both use
    devs = [{"id": d["id"], "name": d["name"], "default": d["id"] == mic_mon.default} for d in mic_mon.devices]
    sel = micsetup.configured_device() or mic_mon.default
    mic(**micsetup.device_info(devs, sel, cfg))


def mic_capture(secs, gen, live=True):
    """Record `secs` from the chosen mic (no gain, so levels are honest), calling out the level as it goes."""
    proc = open_mic(50, gain=1.0)
    chunk = RATE // 20 * 2
    pcm = bytearray()
    try:
        while len(pcm) < RATE * 2 * secs and wiz["gen"] == gen:
            data = proc.stdout.read(chunk)
            if not data:
                break
            pcm.extend(data)
            if live:
                lv = micsetup.frame_levels(data)
                if lv:
                    mic(kind="level", level=round(min(1.0, lv[-1] * 6), 3), db=micsetup.to_db(lv[-1]))
    finally:
        proc.terminate()
        try:
            proc.wait()
        except Exception:  # noqa: BLE001
            pass
    return bytes(pcm)


def mic_job(fn):
    """Run a setup-card measurement on its own thread, with always-on kept from hearing it."""
    wiz["gen"] += 1
    gen = wiz["gen"]
    wiz["on"] = True

    def run():
        try:
            fn(gen)
        except Exception as e:  # noqa: BLE001
            mic(kind="error", error=f"microphone test failed: {e}")
        finally:
            if wiz["gen"] == gen:
                wiz["on"] = False
    threading.Thread(target=run, daemon=True).start()


def mic_meter(on):
    if not on:
        wiz["gen"] += 1
        wiz["on"] = False
        mic(kind="level", level=0, db=-100.0)
        return
    mic_job(lambda gen: mic_capture(300, gen))


def mic_floor():
    def go(gen):
        mic(kind="measuring", what="floor", secs=2)
        rep = micsetup.floor_report(micsetup.frame_levels(mic_capture(2, gen)))
        micsetup.update(floor=rep["floor"])
        mic(kind="floor", **rep)
    mic_job(go)


def mic_speech():
    def go(gen):
        mic(kind="measuring", what="speech", secs=3)
        floor = micsetup.load()["floor"]
        rep = micsetup.speech_report(micsetup.frame_levels(mic_capture(3, gen)), floor)
        gain, advice = micsetup.suggest_gain(rep, floor)
        mic(kind="speech", gain=gain, advice=advice, **rep)
    mic_job(go)


def mic_test():
    def go(gen):
        mic(kind="measuring", what="test", secs=4)
        pcm = micsetup.apply_gain(mic_capture(4, gen), micsetup.load()["gain"])
        a = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
        with model_lock:
            t = text_of(a, final=True) if a.size > RATE * 0.3 else ""
        mic(kind="test", text=t)
    mic_job(go)


# ---------------------------------------------------------------- which microphone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mic_routing  # noqa: E402

def _unified_config():
    """Follow or pin, read from the same saved setting as the setup card (NIMBUS_MIC still wins), so there is one choice."""
    dev = micsetup.configured_device()
    return {"mode": "pin", "device": dev} if dev else {"mode": "follow", "device": ""}


mic_mon = mic_routing.MicMonitor(get_config=_unified_config)


def say_mics():
    say(mics=mic_mon.snapshot())


mic_lock = threading.Lock()


def mic_tick():
    with mic_lock:
        _mic_tick()


def _mic_tick():
    """Look at the device list; on a change tell the bar and, if the open stream is on the wrong device, reopen it."""
    try:
        events = mic_mon.poll()
    except Exception as e:  # noqa: BLE001
        vlog(f"mic poll failed: {e}")
        return
    for ev in events:
        if ev["message"]:
            vlog("mic: " + ev["message"])
            say(mic_notice=ev["message"])
            if ev["kind"] in ("lost", "none"):
                mic_routing.notify("Nimbus microphone", ev["message"])
    if events:
        say_mics()
    moved = any(ev["kind"] in ("changed", "available") for ev in events)
    dead = auto["proc"] is None and time.time() - auto.get("last", 0) > 10  # not a retry storm if the open itself fails
    if auto["on"] and mic_mon.target and (moved or dead):
        auto["last"] = time.time()
        auto["on"] = False  # restart the always-on stream on the new device
        auto["gen"] += 1
        if auto["proc"]:
            auto["proc"].terminate()
        set_auto(True)


def mic_watch():
    while True:
        mic_tick()
        time.sleep(5 if (WIN or sys.platform == "darwin") else 2)  # there each look starts a short-lived process


def mic_command(arg):
    """Setup card: mic list | use <id> | gain <x> | meter on|off | floor | speech | test
    Routing: mic follow | mic pin [id]  (follow = system default; pin = that device; both save to the setup card's choice)"""
    word, _, rest = arg.partition(" ")
    if word == "list":
        mic_list()
        say_mics()
    elif word in ("use", "pin"):
        dev = rest.strip() or (mic_mon.target or "")
        if not dev:
            say(error="no microphone to pin")
            return
        micsetup.update(device=dev, floor=0.0)  # a different mic has a different noise floor
        mic_tick()
        mic_list()
        say_mics()
    elif word == "follow":
        micsetup.update(device="", floor=0.0)
        mic_tick()
        mic_list()
        say_mics()
    elif word == "gain":
        try:
            micsetup.update(gain=float(rest))
        except ValueError:
            return
        mic_list()
    elif word == "meter":
        mic_meter(rest.strip() == "on")
    elif word == "floor":
        mic_floor()
    elif word == "speech":
        mic_speech()
    elif word == "test":
        mic_test()
    elif not word:
        mic_tick()
        say_mics()


mic_tick()  # the first look: sets mic_mon.target before any stream opens
threading.Thread(target=mic_watch, daemon=True).start()
say(ready=True, ev="status", kind="ready", text="Listening is ready")
for line in sys.stdin:
    cmd = line.strip()
    if cmd == "auto on":
        set_auto(True)
    elif cmd == "auto off":
        set_auto(False)
    elif cmd == "ptt down":
        gate.press()
    elif cmd == "ptt up":
        gate.release()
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
        gate.release()
        stop(final=False)
    elif cmd == "mic" or cmd.startswith("mic "):  # off the main loop: a measurement or a device look can take a moment
        threading.Thread(target=mic_command, args=(cmd[3:].strip(),), daemon=True).start()
    elif cmd == "quit":
        break
stop(final=False)
