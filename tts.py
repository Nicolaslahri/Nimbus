"""Read-aloud helpers and the last-resort speech programs, behind Talkback.

ONE speak path: when the daemon has Talkback (voice/talkback), everything here that makes sound goes through it
(its Kokoro and Pocket voices, and its own Piper, eSpeak and Windows-voice engines), so there is a single queue, volume,
speed, barge-in and echo handling. `BACKEND` is that Talkback, set by nimbusd. The speech programs below are only the
fallback for a process that has no Talkback (or a build where it failed to load):
  piper   local neural voices (the `piper` program plus .onnx voice files in the Nimbus config folder)
  espeak  espeak-ng / espeak (Linux)
  spd     speech-dispatcher's spd-say (Linux)
  sapi    Windows' built-in voices through PowerShell's System.Speech
  edge    Microsoft Edge online voices through the `edge-tts` program (sends the spoken text to Microsoft)
  say     macOS `say`
"auto" picks the first one that works here; "edge" is never picked automatically because it leaves the PC.

The settings are Talkback's own "tts" block of config.json (enabled, speed, ...). load() and save() here only translate
`replies` <-> `enabled` and `rate` <-> `speed`; the fallback engine and voice live in `fallback_engine` / `fallback_voice`.
Reading selected text always speaks, whether or not replies are switched on.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
VOICES_DIR = os.path.join(CONFIG_DIR, "voices")  # Piper voices: <name>.onnx next to <name>.onnx.json

DEFAULTS = {"engine": "auto", "voice": "", "rate": 1.0, "replies": False}
RATE_MIN, RATE_MAX = 0.5, 2.0
MAX_CHARS = 1200  # one spoken reply; longer text is cut at a sentence end
EDGE_FALLBACK_VOICES = ["en-US-AriaNeural", "en-US-GuyNeural", "en-GB-SoniaNeural", "en-GB-RyanNeural", "en-AU-NatashaNeural"]

ENGINES = [  # id, label, runs on, text leaves the PC
    ("piper", "Piper (local)", "any", False),
    ("espeak", "eSpeak", "linux", False),
    ("spd", "Speech Dispatcher", "linux", False),
    ("sapi", "Windows voices", "win", False),
    ("say", "macOS voices", "mac", False),
    ("edge", "Edge voices (online)", "any", True),
]
_AUTO_ORDER = ["piper", "sapi", "say", "espeak", "spd"]


def _os_name() -> str:
    return "win" if WIN else "mac" if MAC else "linux"


def have(tool: str) -> bool:
    return shutil.which(tool) is not None


# ---------------------------------------------------------------- settings

def clamp_rate(v) -> float:
    try:
        return round(min(RATE_MAX, max(RATE_MIN, float(v))), 2)
    except (TypeError, ValueError):
        return 1.0


ACK = ""      # the status line for the read-aloud in progress (see read_selected)
BACKEND = None  # the daemon's voice.talkback.wiring.Talkback; set by nimbusd so there is one speak path


def load() -> dict:
    """The voice settings as this module uses them, read from Talkback's "tts" block (defaults filled in, bad values repaired)."""
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            raw = json.load(f).get("tts")
    except (OSError, ValueError, AttributeError):
        raw = None
    raw = raw if isinstance(raw, dict) else {}
    cfg = dict(DEFAULTS)
    cfg["rate"] = clamp_rate(raw.get("speed", 1.0))
    cfg["replies"] = raw.get("enabled") is True
    eng, voice = str(raw.get("fallback_engine") or "auto"), str(raw.get("fallback_voice") or "")
    cfg["engine"] = eng if eng in ["auto"] + [e[0] for e in ENGINES] else "auto"
    cfg["voice"] = voice
    return cfg


def save(**changes) -> dict:
    """Change the voice settings: `replies` and `rate` go to Talkback (live, when there is one), the fallback engine and
    voice are kept next to them. Everything else in the tts block and in config.json is left alone."""
    cur = load()
    for k, v in changes.items():
        if k in DEFAULTS and v is not None:
            cur[k] = v
    cur["rate"] = clamp_rate(cur["rate"])
    cur["replies"] = bool(cur["replies"])
    if BACKEND is not None:
        BACKEND._apply(enabled=cur["replies"], speed=cur["rate"])
        if cur["replies"]:
            BACKEND.warm()
        return cur
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            whole = json.load(f)
        if not isinstance(whole, dict):
            whole = {}
    except (OSError, ValueError):
        whole = {}
    if os.path.exists(CONFIG_PATH):
        try:
            shutil.copy2(CONFIG_PATH, CONFIG_PATH + ".bak")
        except OSError:
            pass
    block = whole.get("tts") if isinstance(whole.get("tts"), dict) else {}
    block.update({"enabled": cur["replies"], "speed": cur["rate"], "fallback_engine": cur["engine"], "fallback_voice": cur["voice"]})
    whole["tts"] = block
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(whole, f, indent=2)
    if not WIN:
        os.chmod(tmp, 0o600)  # the same file holds API keys
    os.replace(tmp, CONFIG_PATH)
    return cur


def set_replies(on: bool) -> None:
    """Turn spoken replies on or off (Talkback's `enabled`)."""
    if not on:
        stop()
    save(replies=bool(on))


def adjust_speed(up: bool) -> float:
    """Speak 0.15x faster or slower; returns the new rate."""
    rate = clamp_rate(load()["rate"] + (0.15 if up else -0.15))
    save(rate=rate)
    return rate


# ---------------------------------------------------------------- text

_CODE = re.compile(r"```.*?```", re.S)
_URL = re.compile(r"https?://\S+")
_MD = re.compile(r"[*_`#>|~]+")
_BULLET = re.compile(r"^\s*(?:[-+•]|\d+[.)])\s+", re.M)


def clean_text(text: str, limit: int = MAX_CHARS) -> str:
    """Text as it should be spoken: no code blocks, links or markdown marks, one line, cut at a sentence end."""
    t = _CODE.sub(" code omitted. ", text or "")
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = _URL.sub("link", t)
    t = _BULLET.sub("", t)
    t = _MD.sub("", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        t = cut[:end + 1] if end > limit // 2 else cut.rsplit(" ", 1)[0]
    return t


# ---------------------------------------------------------------- voices

def piper_binary() -> list[str] | None:
    if have("piper"):
        return ["piper"]
    if have("piper-tts"):
        return ["piper-tts"]
    return None


def piper_voices() -> list[str]:
    """Voice names (file stems) of the .onnx files in the Nimbus voices folder and the usual Piper folders."""
    dirs = [VOICES_DIR, os.path.join(HOME, ".local", "share", "piper-voices"), os.path.join(HOME, ".local", "share", "piper")]
    seen: dict[str, str] = {}
    for d in dirs:
        try:
            for f in sorted(os.listdir(d)):
                if f.endswith(".onnx"):
                    seen.setdefault(f[:-5], os.path.join(d, f))
        except OSError:
            pass
    return list(seen)


def piper_model_path(name: str) -> str | None:
    for d in (VOICES_DIR, os.path.join(HOME, ".local", "share", "piper-voices"), os.path.join(HOME, ".local", "share", "piper")):
        p = os.path.join(d, name + ".onnx")
        if name and os.path.isfile(p):
            return p
    return None


def _run(argv: list[str], timeout: float = 8, text_in: str | None = None) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, input=text_in).stdout
    except Exception:  # noqa: BLE001
        return ""


def parse_espeak_voices(out: str) -> list[str]:
    """`espeak-ng --voices` rows: Pty Language Age/Gender VoiceName File Other; the language code is what -v takes."""
    names = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 4:
            names.append(parts[1])
    return names


def parse_edge_voices(out: str) -> list[str]:
    """`edge-tts --list-voices` is a table whose first column is the voice name (ShortName)."""
    names = []
    for line in out.splitlines():
        first = line.split(None, 1)[0] if line.strip() else ""
        if re.match(r"^[a-z]{2,3}-[A-Z]{2}-\w+Neural$", first):
            names.append(first)
    return names


_SAPI_LIST = ("Add-Type -AssemblyName System.Speech; "
              "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() | "
              "ForEach-Object { $_.VoiceInfo.Name }")
_voice_cache: dict[str, tuple[float, list[str]]] = {}


def voices(engine: str) -> list[str]:
    """Voice names for one engine (cached a minute; empty when the engine is missing)."""
    hit = _voice_cache.get(engine)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    out: list[str] = []
    if engine == "piper":
        out = piper_voices()
    elif engine == "espeak" and (exe := _espeak()):
        out = parse_espeak_voices(_run([exe, "--voices"]))
    elif engine == "sapi" and WIN:
        out = [l.strip() for l in _run(["powershell", "-NoProfile", "-Command", _SAPI_LIST], 15).splitlines() if l.strip()]
    elif engine == "say" and MAC:
        out = [l.split()[0] for l in _run(["say", "-v", "?"]).splitlines() if l.strip()]
    elif engine == "edge" and have("edge-tts"):
        out = parse_edge_voices(_run(["edge-tts", "--list-voices"], 15)) or list(EDGE_FALLBACK_VOICES)
    elif engine == "spd" and have("spd-say"):
        out = [l.split()[0] for l in _run(["spd-say", "-L"]).splitlines()[1:] if l.strip()]
    _voice_cache[engine] = (time.time(), out)
    return out


def _espeak() -> str | None:
    return "espeak-ng" if have("espeak-ng") else "espeak" if have("espeak") else None


def available(engine: str) -> bool:
    if engine == "piper":
        return piper_binary() is not None and bool(piper_voices())
    if engine == "espeak":
        return _espeak() is not None
    if engine == "spd":
        return have("spd-say")
    if engine == "sapi":
        return WIN and have("powershell")
    if engine == "say":
        return MAC and have("say")
    if engine == "edge":
        return have("edge-tts") and _audio_player() is not None
    return False


def resolve(engine: str) -> str | None:
    """The engine that will really speak: the chosen one if it works, else (for auto, or a missing one) the first that does."""
    if engine not in ("", "auto") and available(engine):
        return engine
    for e in _AUTO_ORDER:
        if available(e):
            return e
    return None


# ---------------------------------------------------------------- playback commands

def _audio_player(path: str | None = None) -> list[str] | None:
    """argv that plays an audio file (path filled in) with whatever this machine has."""
    p = path or "{file}"
    if WIN:
        script = ("Add-Type -AssemblyName PresentationCore; $m = New-Object System.Windows.Media.MediaPlayer; "
                  "$m.Open([Uri]$env:NIMBUS_TTS_FILE); $m.Play(); Start-Sleep -Milliseconds 400; "
                  "while (-not $m.NaturalDuration.HasTimeSpan) { Start-Sleep -Milliseconds 100 }; "
                  "Start-Sleep -Milliseconds ([int]$m.NaturalDuration.TimeSpan.TotalMilliseconds + 200)")
        return ["powershell", "-NoProfile", "-Command", script]
    if MAC and have("afplay"):
        return ["afplay", p]
    for tool, args in (("pw-play", [p]), ("paplay", [p]), ("ffplay", ["-nodisp", "-autoexit", "-loglevel", "quiet", p]),
                       ("mpv", ["--no-video", "--really-quiet", p]), ("aplay", ["-q", p])):
        if have(tool):
            return [tool, *args]
    return None


def _wav_player(path: str) -> list[str] | None:
    if WIN:
        return ["powershell", "-NoProfile", "-Command",
                "(New-Object System.Media.SoundPlayer $env:NIMBUS_TTS_FILE).PlaySync()"]
    return _audio_player(path)


def _sapi_script() -> str:
    # Voice, speed and text arrive by environment and stdin, so nothing the user said is ever part of the script.
    return ("[Console]::InputEncoding = New-Object System.Text.UTF8Encoding $false; "  # stdin arrives as UTF-8, not the OEM code page
            "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "if ($env:NIMBUS_TTS_VOICE) { try { $s.SelectVoice($env:NIMBUS_TTS_VOICE) } catch {} }; "
            "$s.Rate = [int]$env:NIMBUS_TTS_RATE; $s.Speak([Console]::In.ReadToEnd())")


def sapi_rate(rate: float) -> int:
    """Nimbus speed (0.5-2.0, 1 = normal) onto SAPI's -10..10 scale."""
    return max(-10, min(10, round((clamp_rate(rate) - 1.0) * (10 if rate >= 1 else 20))))


def spd_rate(rate: float) -> int:
    return max(-100, min(100, round((clamp_rate(rate) - 1.0) * (100 if rate >= 1 else 200))))


def edge_rate(rate: float) -> str:
    return f"{round((clamp_rate(rate) - 1.0) * 100):+d}%"


def plan(engine: str, voice: str, rate: float, text: str, workdir: str | None = None) -> dict:
    """What to run to speak text: {"steps": [{"argv", "stdin", "env"}, ...]}. Steps run in order; no shell is used.
    Engines that make a sound file (piper, edge) get two steps: synthesize, then play the file."""
    rate = clamp_rate(rate)
    d = workdir or tempfile.gettempdir()
    if engine == "espeak":
        argv = [_espeak() or "espeak-ng", "-s", str(round(175 * rate))]
        if voice:
            argv += ["-v", voice]
        return {"steps": [{"argv": argv + ["--stdin"], "stdin": text}]}
    if engine == "spd":
        argv = ["spd-say", "-w", "-r", str(spd_rate(rate))]
        if voice:
            argv += ["-y", voice]
        return {"steps": [{"argv": argv + ["--", text]}]}
    if engine == "sapi":
        return {"steps": [{"argv": ["powershell", "-NoProfile", "-Command", _sapi_script()], "stdin": text,
                           "env": {"NIMBUS_TTS_VOICE": voice, "NIMBUS_TTS_RATE": str(sapi_rate(rate))}}]}
    if engine == "say":
        argv = ["say", "-r", str(round(175 * rate))]
        if voice:
            argv += ["-v", voice]
        return {"steps": [{"argv": argv, "stdin": text}]}
    if engine == "piper":
        model = piper_model_path(voice) or (piper_model_path(piper_voices()[0]) if piper_voices() else None)
        out = os.path.join(d, "nimbus-tts.wav")
        argv = [*(piper_binary() or ["piper"]), "--model", model or "", "--output_file", out, "--length_scale", str(round(1 / rate, 3))]
        play = _wav_player(out)
        steps = [{"argv": argv, "stdin": text}]
        if play:
            steps.append({"argv": play, "env": {"NIMBUS_TTS_FILE": out}})
        return {"steps": steps, "cleanup": out}
    if engine == "edge":
        out = os.path.join(d, "nimbus-tts.mp3")
        argv = ["edge-tts", "--voice", voice or EDGE_FALLBACK_VOICES[0], f"--rate={edge_rate(rate)}", "--file", "-", "--write-media", out]
        play = _audio_player(out)
        steps = [{"argv": argv, "stdin": text}]
        if play:
            steps.append({"argv": play, "env": {"NIMBUS_TTS_FILE": out}})
        return {"steps": steps, "cleanup": out}
    raise ValueError(f"unknown voice engine {engine!r}")


# ---------------------------------------------------------------- speaking

ON_SPEAK = None  # set by nimbusd: ON_SPEAK(text) tells the listener Nimbus is making sound (nimbusd.SPEAKING.begin)

_lock = threading.Lock()
_current: list[subprocess.Popen] = []
_gen = 0  # bumped by stop() and every new utterance; a running one that sees a newer value quits


def stop() -> None:
    """Silence whatever is being spoken."""
    global _gen
    if BACKEND is not None:
        try:
            BACKEND.stop("stop")
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        _gen += 1
        procs, _current[:] = list(_current), []
    for p in procs:
        try:
            p.terminate()
        except OSError:
            pass


def _speak_now(pl: dict, my_gen: int) -> bool:
    ok = True
    try:
        for step in pl["steps"]:
            with _lock:
                if _gen != my_gen:
                    return False
                # Python-based engines (edge-tts, piper-tts) read stdin in the locale's code page on Windows unless told UTF-8.
                env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", **step.get("env", {})}
                p = subprocess.Popen(step["argv"], stdin=subprocess.PIPE if step.get("stdin") is not None else subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                                     **({"creationflags": 0x08000000} if WIN else {}))
                _current.append(p)
            try:
                p.communicate(step["stdin"].encode("utf-8") if step.get("stdin") is not None else None, timeout=180)
            except subprocess.TimeoutExpired:
                p.kill()
                ok = False
            with _lock:
                if p in _current:
                    _current.remove(p)
            if p.returncode not in (0, None) and _gen == my_gen:
                ok = False
                break
    except OSError:
        ok = False
    return ok


def speak(text: str, cfg: dict | None = None, wait: bool = False, engine: str | None = None) -> bool:
    """Speak text with the saved settings (or cfg); a new utterance cuts off the one still playing.
    Returns False at once when there is nothing to say or no voice engine here; True when speech was started."""
    global _gen
    if BACKEND is not None and engine is None and cfg is None:  # the one speak path: Talkback's queue and voices
        try:
            if BACKEND.read_aloud(clean_text(text), ack=ACK):
                return True
        except Exception:  # noqa: BLE001  (fall through to the system programs)
            pass
    cfg = cfg or load()
    t = clean_text(text)
    eng = resolve(engine or cfg["engine"])
    if not t or not eng:
        return False
    known = cfg["voice"] in voices(eng) or (eng == "piper" and piper_model_path(cfg["voice"]) is not None)
    voice = cfg["voice"] if known else ""
    work = tempfile.mkdtemp(prefix="nimbus-tts-")
    pl = plan(eng, voice, cfg["rate"], t, work)
    stop()
    with _lock:
        _gen += 1
        my_gen = _gen

    def go() -> None:
        try:
            _speak_now(pl, my_gen)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    if ON_SPEAK is not None:
        try:
            ON_SPEAK(t)
        except Exception:  # noqa: BLE001
            pass
    th = threading.Thread(target=go, daemon=True)
    th.start()
    if wait:
        th.join()
    return True


def no_engine_hint() -> str:
    if WIN:
        return "No voice available. Windows voices need PowerShell; Piper needs piper.exe and a voice in " + VOICES_DIR
    if MAC:
        return "No voice available: the macOS `say` command is missing."
    return "No voice installed. Install espeak-ng, or Piper with a voice in " + VOICES_DIR


# ---------------------------------------------------------------- selected text

def _win_copy_selection() -> str:
    """Windows has no selection buffer: press Ctrl+C in the focused app, read the clipboard, then put the old one back."""
    import ctypes
    import winsys
    old = winsys.clipboard_get()
    marker = f"​nimbus-{time.time_ns()}"
    winsys.clipboard_set(marker)
    k = ctypes.windll.user32.keybd_event
    for vk, up in ((0x11, 0), (0x43, 0), (0x43, 2), (0x11, 2)):  # Ctrl down, C down, C up, Ctrl up
        k(vk, 0, up, 0)
    got = marker
    for _ in range(12):
        time.sleep(0.04)
        got = winsys.clipboard_get()
        if got != marker:
            break
    winsys.clipboard_set(old)
    return "" if got == marker else got


def selected_text() -> tuple[str, str]:
    """(text, where it came from): the highlighted text in the focused app, else the clipboard, else ("", "")."""
    if WIN:
        try:
            t = _win_copy_selection()
        except Exception:  # noqa: BLE001
            t = ""
        if t.strip():
            return t, "selection"
        import winsys
        return winsys.clipboard_get(), "clipboard"
    if MAC:
        return _run(["pbpaste"]).strip(), "clipboard"
    sel = clip = ""
    if os.environ.get("WAYLAND_DISPLAY") and have("wl-paste"):
        sel, clip = _run(["wl-paste", "-p", "-n"], 3), _run(["wl-paste", "-n"], 3)
    elif have("xclip"):
        sel, clip = _run(["xclip", "-selection", "primary", "-o"], 3), _run(["xclip", "-selection", "clipboard", "-o"], 3)
    if sel.strip():
        return sel, "selection"
    return (clip, "clipboard") if clip.strip() else ("", "")


def read_selected() -> str:
    """Read the highlighted text aloud; returns the line to show."""
    text, src = selected_text()
    if not text.strip():
        return "Nothing selected to read"
    ack = "Reading the " + ("selected text" if src == "selection" else "clipboard")
    global ACK
    ACK = ack  # Talkback must not read this status line out after the text it announces
    try:
        if not speak(text):
            return no_engine_hint()
    finally:
        ACK = ""
    return ack
