"""Onboarding part 6: spoken replies (talkback). Voice list, one fixed preview sentence, mode persistence.

Commands (plan section 9):
  tts_voices                         -> event tts_voices {available, engine, output, voices[], mode, voice, default_mode, hint, fix, sentence}
  tts_preview {voice}                -> event tts_playback {state: playing|stopped|refused|unavailable, voice, code?, detail?}
  tts_stop                           -> event tts_playback {state: stopped}
  tts_set {mode: off|short|full, voice}  -> event talkback {mode, voice}
  tts_install                        -> event tts_install {state: running|done|failed, code?}   (only where a voice engine is installable)
CHECKS["talkback"]: {status, detail, fix, mode, engine, output}.

The speech engine is the existing `tts` module (agents/qol-tts-voices); it is imported lazily and never duplicated here.
Nothing speaks on its own: only tts_preview speaks, and only the fixed SENTENCE; text in a payload is refused.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

SENTENCE = "Your timer is set for ten minutes"
MODES = ("off", "short", "full")
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
MAX_VOICES_PER_ENGINE = 40
SHORT_MAX_CHARS = 220

# package manager -> argv that installs one small local voice engine (run through pkexec, so the OS asks for the password)
INSTALLERS = {
    "pacman": ["pacman", "-S", "--noconfirm", "--needed", "espeak-ng"],
    "apt-get": ["apt-get", "install", "-y", "espeak-ng"],
    "dnf": ["dnf", "install", "-y", "espeak-ng"],
    "zypper": ["zypper", "--non-interactive", "install", "espeak-ng"],
}


# ---------------------------------------------------------------- plumbing (patched in tests)

def _tts():
    """The existing voice-output module, or None when this build does not have it."""
    try:
        import tts  # noqa: PLC0415
        return tts
    except Exception:  # noqa: BLE001
        return None


def _spawn(fn) -> None:
    threading.Thread(target=fn, daemon=True).start()


def _code(code: str) -> str:
    """Normalise through the shared classifier (errors.classify); falls back to the code itself if it is not importable."""
    try:
        from nimbus_onboarding.errors import classify  # noqa: PLC0415
        return classify(code, {"code": code, "source": "tts"})
    except Exception:  # noqa: BLE001
        return code


def _config_dir() -> str:
    t = _tts()
    if t is not None and getattr(t, "CONFIG_DIR", None):
        return t.CONFIG_DIR
    home = os.path.expanduser("~")
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")


def _state_path() -> str:
    from nimbus_onboarding import state  # noqa: PLC0415
    return state.path(_config_dir())


def _read_state() -> dict:
    from nimbus_onboarding import state  # noqa: PLC0415
    return state.load(_config_dir()) or {}


def _write_talkback(mode: str, voice: str) -> None:
    """Set only {talkback: {mode, voice}} in onboarding.json; every other field stays as it was."""
    from nimbus_onboarding import state  # noqa: PLC0415
    cur = state.load(_config_dir()) or state.fresh()
    cur["talkback"] = {"mode": mode, "voice": voice}
    state.save(cur, _config_dir())


# ---------------------------------------------------------------- output device

_out_cache: tuple[float, bool] | None = None


def _run(argv: list[str], timeout: float = 1.5) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def output_present() -> bool:
    """True when this PC has a sound output. Cached 5 s so a status check stays fast."""
    global _out_cache
    now = time.time()
    if _out_cache and now - _out_cache[0] < 5:
        return _out_cache[1]
    if WIN or MAC:
        ok = True  # the system always has a default output path; a missing device surfaces as the engine failing
        if WIN:
            try:
                import sounddevice  # noqa: PLC0415
                ok = any(d.get("max_output_channels", 0) > 0 for d in sounddevice.query_devices())
            except Exception:  # noqa: BLE001
                ok = True
    elif shutil.which("pactl") and (out := _run(["pactl", "list", "short", "sinks"])):
        ok = bool(out.strip())
    elif shutil.which("aplay"):
        ok = "card" in _run(["aplay", "-l"])
    else:
        try:
            cards = open("/proc/asound/cards", encoding="utf-8").read()
            ok = bool(cards.strip()) and "no soundcards" not in cards
        except OSError:
            ok = False
    _out_cache = (now, ok)
    return ok


# ---------------------------------------------------------------- voices

_LANG = re.compile(r"^([a-z]{2,3})(?:[-_]([A-Za-z]{2,4}))?(?=[-_]|$)")


def language_of(name: str) -> str:
    """'en-US-AriaNeural' / 'en_GB-alan-medium' -> 'en-US' / 'en-GB'. Empty when the name carries no language."""
    m = _LANG.match(name or "")
    if not m:
        return ""
    return m.group(1) + ("-" + m.group(2).upper() if m.group(2) else "")


def _engines(t) -> list[tuple[str, str, bool]]:
    """(id, label, online) of the engines that exist on this OS and really work here."""
    out = []
    for eid, label, plat, online in getattr(t, "ENGINES", []):
        if plat in ("any", "win" if WIN else "mac" if MAC else "linux"):
            try:
                if t.available(eid):
                    out.append((eid, label, bool(online)))
            except Exception:  # noqa: BLE001
                pass
    return out


def list_voices(t=None) -> list[dict]:
    """Installed voices, local-only first. id is 'engine:name' so the same name on two engines stays distinct."""
    t = t or _tts()
    if t is None:
        return []
    rows: list[dict] = []
    for eid, label, online in _engines(t):
        try:
            names = list(t.voices(eid))[:MAX_VOICES_PER_ENGINE]
        except Exception:  # noqa: BLE001
            names = []
        for n in names:
            rows.append({"id": f"{eid}:{n}", "name": n, "engine": eid, "engine_label": label,
                         "language": language_of(n), "local": not online, "cloud": online})
    rows.sort(key=lambda r: (not r["local"], r["engine"], r["name"].lower()))
    return rows


def _split_id(vid: str) -> tuple[str, str]:
    eng, _, name = (vid or "").partition(":")
    return eng, name


# ---------------------------------------------------------------- modes

def default_mode(mic_passed: bool, output: bool, engine: bool) -> str:
    """Short only when the mic step passed, an output exists and an engine can speak; Off otherwise. Never Full."""
    return "short" if (mic_passed and output and engine) else "off"


def _mic_passed(payload: dict) -> bool:
    if isinstance(payload.get("mic_passed"), bool):
        return payload["mic_passed"]
    st = ((_read_state().get("steps") or {}).get("mic") or {}).get("status")
    return st in ("ok", "done")


def saved_talkback() -> dict:
    tb = _read_state().get("talkback")
    if not isinstance(tb, dict):
        return {"mode": None, "voice": ""}
    return {"mode": tb.get("mode") if tb.get("mode") in MODES else None, "voice": str(tb.get("voice") or "")}


def shape_reply(text: str, mode: str) -> str:
    """What the reply hook should speak for a mode: nothing, the first sentence, or everything."""
    text = (text or "").strip()
    if mode == "off" or not text:
        return ""
    if mode == "full":
        return text
    flat = re.sub(r"\s+", " ", text)
    m = re.search(r"(?<=[.!?])\s", flat)
    first = flat[:m.start()] if m else flat
    return first[:SHORT_MAX_CHARS].rstrip()


# ---------------------------------------------------------------- install (one fix, only when installable)

def installer() -> list[str] | None:
    if WIN or MAC or not shutil.which("pkexec"):
        return None
    for pm, argv in INSTALLERS.items():
        if shutil.which(pm):
            return ["pkexec", *argv]
    return None


def _fix() -> dict | None:
    return {"label": "Install a voice", "do": "talkback"} if installer() else None


# ---------------------------------------------------------------- state

def status() -> dict:
    t = _tts()
    engines = _engines(t) if t is not None else []
    local = [e for e in engines if not e[2]]
    engine = (local or engines)[0][0] if engines else None
    return {"engine": engine, "output": output_present(), "has_engine": bool(engines)}


def talkback_state(payload: dict | None = None) -> dict:
    payload = payload or {}
    st = status()
    voices = list_voices() if st["has_engine"] else []
    saved = saved_talkback()
    available = st["has_engine"] and st["output"]
    out = {"available": available, "engine": st["engine"], "output": st["output"], "voices": voices,
           "mode": saved["mode"], "voice": saved["voice"], "sentence": SENTENCE,
           "default_mode": default_mode(_mic_passed(payload), st["output"], st["has_engine"]),
           "hint": "", "fix": None}
    if not available:
        out.update(code=_code("tts_unavailable"), hint="Spoken replies are not available on this PC yet.",
                   default_mode="off", fix=_fix() if not st["has_engine"] else None)
    return out


# ---------------------------------------------------------------- playback

_play_lock = threading.Lock()
_token = 0
_playing = ""


def _emit_play(d, state: str, voice: str = "", **extra) -> None:
    d.emit("tts_playback", {"state": state, "voice": voice, **extra})


def _stop_engine() -> None:
    t = _tts()
    if t is not None:
        try:
            t.stop()
        except Exception:  # noqa: BLE001
            pass


def cmd_tts_voices(d, payload) -> None:
    d.emit("tts_voices", talkback_state(payload if isinstance(payload, dict) else {}))


def cmd_tts_preview(d, payload) -> None:
    global _token, _playing
    payload = payload if isinstance(payload, dict) else {}
    extra = sorted(set(payload) - {"voice"})
    if extra:  # nothing arbitrary is ever spoken: the sentence is fixed here
        _emit_play(d, "refused", str(payload.get("voice") or ""), detail="Only a voice can be chosen; the sentence is fixed.")
        return
    t = _tts()
    if t is None or not status()["output"]:
        _emit_play(d, "unavailable", code=_code("tts_unavailable"), detail="No voice engine or sound output.")
        return
    vid = str(payload.get("voice") or "")
    row = next((r for r in list_voices(t) if r["id"] == vid), None)
    if row is None:
        _emit_play(d, "refused", vid, detail="That voice is not installed.")
        return
    with _play_lock:
        _token += 1
        mine = _token
        _playing = vid
    _stop_engine()  # one voice at a time
    cfg = {**t.load(), "engine": row["engine"], "voice": row["name"]}
    _emit_play(d, "playing", vid)

    def go() -> None:
        global _playing
        ok = False
        try:
            ok = bool(t.speak(SENTENCE, cfg, wait=True, engine=row["engine"]))
        except Exception:  # noqa: BLE001
            ok = False
        with _play_lock:
            if _token != mine:
                return  # a newer preview or a stop owns the state now
            _playing = ""
        if ok:
            _emit_play(d, "stopped", vid)
        else:
            _emit_play(d, "unavailable", vid, code=_code("tts_unavailable"), detail="The voice did not start.")

    _spawn(go)


def cmd_tts_stop(d, payload=None) -> None:
    global _token, _playing
    with _play_lock:
        _token += 1
        _playing = ""
    _stop_engine()
    _emit_play(d, "stopped")


def cmd_tts_set(d, payload) -> None:
    payload = payload if isinstance(payload, dict) else {}
    mode = payload.get("mode")
    if mode not in MODES:
        d.emit("talkback", {"ok": False, "detail": "mode must be off, short or full"})
        return
    t = _tts()
    voice_id = str(payload.get("voice") or "")
    if mode != "off" and (t is None or not _engines(t)):
        d.emit("talkback", {"ok": False, "mode": "off", "code": _code("tts_unavailable"),
                            "detail": "Spoken replies are not available on this PC yet."})
        return
    row = None
    if voice_id:
        row = next((r for r in list_voices(t) if r["id"] == voice_id), None) if t is not None else None
        if row is None:
            d.emit("talkback", {"ok": False, "detail": "That voice is not installed."})
            return
    cmd_tts_stop(d)
    if t is not None:
        ch = {"replies": mode != "off"}
        if row:
            ch.update(engine=row["engine"], voice=row["name"])
        t.save(**ch)
    _write_talkback(mode, voice_id)
    d.emit("talkback", {"ok": True, "mode": mode, "voice": voice_id})


def cmd_tts_install(d, payload=None) -> None:
    argv = installer()
    if not argv:
        d.emit("tts_install", {"state": "failed", "code": _code("tts_unavailable"), "detail": "No installer available here."})
        return
    d.emit("tts_install", {"state": "running"})

    def go() -> None:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
            ok = r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        t = _tts()
        if ok and t is not None:
            getattr(t, "_voice_cache", {}).clear()
        d.emit("tts_install", {"state": "done" if ok else "failed", **({} if ok else {"code": _code("tts_unavailable")})})
        if ok:
            cmd_tts_voices(d, {})

    _spawn(go)


COMMANDS = {
    "tts_voices": cmd_tts_voices,
    "tts_preview": cmd_tts_preview,
    "tts_stop": cmd_tts_stop,
    "tts_set": cmd_tts_set,
    "tts_install": cmd_tts_install,
    "talkback_fix": cmd_tts_install,
}


def check_talkback() -> dict:
    st = status()
    mode = saved_talkback()["mode"] or "off"
    base = {"mode": mode, "engine": st["engine"], "output": st["output"]}
    if not st["output"]:
        return {"status": "na", "detail": "No sound output found.", "fix": None, **base}
    if not st["has_engine"]:
        return {"status": "warn", "detail": "No voice installed, so replies stay text.", "fix": _fix(), **base}
    return {"status": "ok", "detail": f"Spoken replies: {mode}.", "fix": None, **base}


CHECKS = {"talkback": check_talkback}
