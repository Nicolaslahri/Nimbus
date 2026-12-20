"""Accessibility for Nimbus: larger text, a high-contrast theme, read-aloud with an adjustable speed, voice commands.

One source of truth: the daemon owns these settings (a11y.json in the Nimbus config folder) and tells the bar about
them with an "a11y" event, so the Linux bar (shell/shell.qml) and the Windows bar (windows/bar.qml) show the same.
Speaking goes through one small adapter per OS (Windows SAPI through PowerShell, Linux espeak-ng or speech-dispatcher,
macOS `say`); with no speech engine installed everything else still works and Nimbus says so once.

Pure Python, standard library only, and nothing here opens a microphone or touches the screen by itself.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading

# ---------------------------------------------------------------- settings

TEXT_MIN, TEXT_MAX, TEXT_STEP = 1.0, 2.0, 0.25
RATE_MIN, RATE_MAX, RATE_STEP = 0.5, 1.5, 0.15
DEFAULTS = {"text_scale": 1.0, "high_contrast": False, "tts_rate": 1.0, "read_answers": False}
MAX_SPOKEN = 1500  # characters; a reply longer than this is cut at a sentence


def config_dir() -> str:
    home = os.path.expanduser("~")
    if sys.platform.startswith("win"):
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")


def settings_path() -> str:
    return os.path.join(config_dir(), "a11y.json")


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def sanitize(raw) -> dict:
    """Whatever was in the file (or sent by the bar), turned into valid settings."""
    out = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return out
    try:
        out["text_scale"] = round(clamp(float(raw.get("text_scale", 1.0)), TEXT_MIN, TEXT_MAX), 2)
    except (TypeError, ValueError):
        pass
    try:
        out["tts_rate"] = round(clamp(float(raw.get("tts_rate", 1.0)), RATE_MIN, RATE_MAX), 2)
    except (TypeError, ValueError):
        pass
    out["high_contrast"] = raw.get("high_contrast") is True
    out["read_answers"] = raw.get("read_answers") is True
    return out


def load(path: str | None = None) -> dict:
    try:
        with open(path or settings_path(), encoding="utf-8") as f:
            return sanitize(json.load(f))
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save(settings: dict, path: str | None = None) -> None:
    path = path or settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sanitize(settings), f, indent=1)
    if os.name != "nt":
        os.chmod(tmp, 0o600)  # the config folder is private; this file lives with the keys
    os.replace(tmp, path)


# ---------------------------------------------------------------- contrast

NORMAL = {"glass": "#f51b1d30", "glassHi": "#1b1d30", "hairline": "#24ffffff", "cyan": "#83e4fa", "violet": "#bdaaff",
          "ink": "#f5f5ff", "dim": "#b0b4ce", "danger": "#ff899c"}
# Pure black glass, white text, and accents bright enough for 7:1 (WCAG AAA) on it; the hairline is a real border.
HIGH_CONTRAST = {"glass": "#ff000000", "glassHi": "#000000", "hairline": "#ffffff", "cyan": "#00e5ff",
                 "violet": "#d9c8ff", "ink": "#ffffff", "dim": "#e6e6e6", "danger": "#ff8a8a"}


def palette(settings: dict) -> dict:
    return dict(HIGH_CONTRAST if settings.get("high_contrast") else NORMAL)


def _lin(c: int) -> float:
    c /= 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    if len(h) == 8:  # Qt writes #AARRGGBB
        h = h[2:]
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast_ratio(a: str, b: str) -> float:
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


# ---------------------------------------------------------------- what is on screen, as words

def describe_card(card: dict | None) -> str:
    """A card as a sentence or two for a screen reader or the speaker."""
    if not isinstance(card, dict):
        return ""
    kind = str(card.get("type") or "")
    parts: list[str] = []
    for key in ("title", "label", "text", "sub", "subtitle", "detail", "question", "answer", "error"):
        v = card.get(key)
        if isinstance(v, (str, int, float)) and str(v).strip() and str(v).strip() not in parts:
            parts.append(str(v).strip())
    items = card.get("items")
    if isinstance(items, list):
        parts += [str(i).strip() for i in items[:8] if isinstance(i, (str, int, float)) and str(i).strip()]
    if kind in ("timer", "reminder") and card.get("ends"):
        parts.insert(0, kind.capitalize())
    return ". ".join(p.rstrip(".") for p in parts)


def clean_for_speech(text: str) -> str:
    t = re.sub(r"```.*?```", " code omitted ", str(text), flags=re.S)
    t = re.sub(r"https?://\S+", " link ", t)
    t = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", t)  # control characters are never spoken
    t = re.sub(r"[*_`#>]+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > MAX_SPOKEN:
        cut = t[:MAX_SPOKEN]
        end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
        t = cut[:end + 1] if end > MAX_SPOKEN // 2 else cut
    return t


# ---------------------------------------------------------------- speaking: one adapter per OS

SAPI_SCRIPT = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
               "$s.Rate = [int]$env:NIMBUS_TTS_RATE; $s.Speak($env:NIMBUS_TTS_TEXT)")


def sapi_rate(factor: float) -> int:
    """SAPI's Rate runs -10..10 around 0; slow half is steeper, so 0.5x lands on -10."""
    f = clamp(factor, RATE_MIN, 2.0)
    return int(round((f - 1) * 20)) if f < 1 else int(round((f - 1) * 10))


def speak_command(text: str, rate: float = 1.0, platform: str | None = None, which=shutil.which):
    """(argv, extra_env) to speak `text` here, or None when no speech engine exists. The text is never put in a
    shell string: it goes in an argument after `--`, or in an environment variable the PowerShell script reads."""
    platform = platform or sys.platform
    wpm = int(clamp(175 * rate, 80, 400))
    if platform.startswith("win"):
        ps = which("powershell") or which("pwsh") or "powershell"
        return ([ps, "-NoProfile", "-NonInteractive", "-Command", SAPI_SCRIPT],
                {"NIMBUS_TTS_TEXT": text, "NIMBUS_TTS_RATE": str(sapi_rate(rate))})
    if platform == "darwin":
        return (["say", "-r", str(wpm), "--", text], {}) if which("say") else None
    for exe in ("espeak-ng", "espeak"):
        if which(exe):
            return ([exe, "-s", str(wpm), "--", text], {})
    if which("spd-say"):
        return (["spd-say", "-w", "-r", str(int(clamp(round((rate - 1) * 100), -100, 100))), "--", text], {})
    return None


class Speaker:
    """Speaks one thing at a time; a new one replaces the old. Never blocks the caller."""

    def __init__(self, settings_get=load, popen=subprocess.Popen, platform: str | None = None, which=shutil.which):
        self._settings_get, self._popen, self._platform, self._which = settings_get, popen, platform, which
        self._proc = None
        self._lock = threading.Lock()
        self.warned = False

    def available(self) -> bool:
        return speak_command("x", 1.0, self._platform, self._which) is not None

    def speak(self, text: str, rate: float | None = None) -> bool:
        text = clean_for_speech(text)
        if not text:
            return False
        if rate is None:
            rate = self._settings_get().get("tts_rate", 1.0)
        cmd = speak_command(text, rate, self._platform, self._which)
        if not cmd:
            return False
        argv, extra = cmd
        self.stop()
        with self._lock:
            try:
                kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                      "env": {**os.environ, **extra}}
                if (self._platform or sys.platform).startswith("win"):
                    kw["creationflags"] = 0x08000000  # no console window
                self._proc = self._popen(argv, **kw)
            except OSError:
                self._proc = None
                return False
        return True

    def stop(self) -> bool:
        with self._lock:
            p, self._proc = self._proc, None
        if p is None:
            return False
        try:
            if p.poll() is None:
                p.terminate()
                return True
        except OSError:
            pass
        return False


SPEAKER = Speaker()
SUPERSEDED = None  # set by the daemon: a callable that is true while Talkback speaks the answers itself
LAST = {"say": "", "card": ""}  # what the bar is showing, for "read that"
_lock = threading.Lock()


def on_event(ev: str, data, settings: dict | None = None, speaker: Speaker | None = None) -> None:
    """Called for every event the daemon sends the bar. Remembers the latest answer and card, and reads answers
    aloud when that is switched on. Errors here must never break the daemon."""
    try:
        if ev == "say" and isinstance(data, str):
            with _lock:
                LAST["say"] = data
            s = settings if settings is not None else load()
            if s.get("read_answers") and not (SUPERSEDED and SUPERSEDED()):
                (speaker or SPEAKER).speak(data, s.get("tts_rate"))
        elif ev == "card" and isinstance(data, dict) and not data.get("quiet"):
            if data.get("type") == "cancelled":
                with _lock:
                    LAST["card"] = ""
            else:
                with _lock:
                    LAST["card"] = describe_card(data)
    except Exception:  # noqa: BLE001
        pass


def screen_text() -> str:
    """What the bar shows right now, as one string: the answer, then the card."""
    with _lock:
        say, card = LAST["say"], LAST["card"]
    if card and say and card.startswith(say.rstrip(".")):
        return card
    return ". ".join(x.rstrip(".") for x in (say, card) if x)


# ---------------------------------------------------------------- words: "larger text", "speak slower", "read that"

_PCT = r"(\d{2,3})\s*(?:%|percent)"
_RULES: list[tuple[re.Pattern, dict | callable]] = [
    (re.compile(r"^(?:make )?(?:the )?(?:text|font|letters|writing)(?: size)?\s*(?:bigger|larger)$|^(?:bigger|larger|increase) (?:text|font)(?: size)?$|^zoom (?:in )?(?:the )?text$", re.I),
     {"op": "text_step", "dir": 1}),
    (re.compile(r"^(?:make )?(?:the )?(?:text|font|letters|writing)(?: size)?\s*(?:smaller|less)$|^(?:smaller|decrease|reduce) (?:text|font)(?: size)?$", re.I),
     {"op": "text_step", "dir": -1}),
    (re.compile(r"^(?:normal|default|reset|regular) (?:text|font)(?: size)?$|^reset (?:the )?text size$", re.I),
     {"op": "text_set", "value": 1.0}),
    (re.compile(r"^(?:set )?(?:the )?(?:text|font)(?: size)?\s*(?:to|at)\s*" + _PCT + r"$", re.I),
     lambda m: {"op": "text_set", "value": int(m.group(1)) / 100}),
    (re.compile(r"^(?:speak|talk|read|speech)\s*(?:more )?slower$|^(?:slow(?:er)?|slow down) (?:the )?(?:speech|voice|reading)$|^speak slowly$", re.I),
     {"op": "rate_step", "dir": -1}),
    (re.compile(r"^(?:speak|talk|read|speech)\s*(?:more )?faster$|^(?:speed up|faster) (?:the )?(?:speech|voice|reading)$", re.I),
     {"op": "rate_step", "dir": 1}),
    (re.compile(r"^(?:normal|default|reset) (?:speech|voice|speaking|reading)(?: speed| rate)?$", re.I),
     {"op": "rate_set", "value": 1.0}),
    (re.compile(r"^(?:set )?(?:the )?(?:speech|voice|speaking|reading)(?: speed| rate)?\s*(?:to|at)\s*" + _PCT + r"$", re.I),
     lambda m: {"op": "rate_set", "value": int(m.group(1)) / 100}),
    (re.compile(r"^read (?:that|the answer|the card|the reply|the result|the bar)(?: (?:out )?(?:aloud|loud|to me|out loud))?$|^read (?:me )?(?:what(?:'s| is) on (?:the )?bar)$|^say (?:that|it) again$|^repeat (?:that|the answer)$", re.I),
     {"op": "read"}),
    (re.compile(r"^(?:stop|quiet|cancel)\s+(?:reading|speaking|talking|the (?:voice|speech|reading))$|^be quiet$|^stop reading$", re.I),
     {"op": "stop"}),
]


def parse_command(text: str) -> dict | None:
    """The accessibility action a phrase asks for, or None. The text arrives already stripped of 'hey nimbus' and 'please'."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!").strip())
    if not t:
        return None
    low = t.lower()
    m = re.match(r"^(?:turn |switch |set )?(on |off )?(?:the )?high[- ]?contrast(?: (?:mode|theme))?(?: (on|off))?$", low)
    if m:
        state = (m.group(1) or m.group(2) or "on").strip()
        return {"op": "contrast", "on": state != "off"}
    m = re.match(r"^(?:turn |switch |set )?(on |off )?(?:the )?(?:read[- ]?aloud|read answers(?: aloud)?|auto[- ]?read|speak answers|screen reader(?: mode)?)(?: (on|off))?$", low)
    if m:
        state = (m.group(1) or m.group(2) or "on").strip()
        return {"op": "autoread", "on": state != "off"}
    if re.match(r"^(?:turn |switch )?(?:off )?(?:the )?(?:normal|default) (?:contrast|theme|colors?|colours?)$", low):
        return {"op": "contrast", "on": False}
    for rx, spec in _RULES:
        m = rx.match(t)
        if m:
            return spec(m) if callable(spec) else dict(spec)
    return None


def _pct(x: float) -> str:
    return f"{round(x * 100)} percent"


def apply(action: dict, emit, speaker: Speaker | None = None, path: str | None = None) -> dict:
    """Carry out one accessibility action. Returns {"say": ..., "card": ...} like the other quick commands and sends
    the new settings to the bar. Raises RuntimeError when it cannot do what was asked (no speech engine)."""
    speaker = speaker or SPEAKER
    s = load(path)
    op = action.get("op")
    say = ""
    if op == "text_step":
        s["text_scale"] = clamp(round(s["text_scale"] + TEXT_STEP * action.get("dir", 1), 2), TEXT_MIN, TEXT_MAX)
        say = "Text is at the largest size" if s["text_scale"] >= TEXT_MAX and action.get("dir", 1) > 0 else (
            "Text is at the normal size" if s["text_scale"] <= TEXT_MIN else f"Text size {_pct(s['text_scale'])}")
    elif op == "text_set":
        s["text_scale"] = clamp(float(action["value"]), TEXT_MIN, TEXT_MAX)
        say = f"Text size {_pct(s['text_scale'])}"
    elif op in ("contrast", "contrast_toggle"):
        s["high_contrast"] = (not s["high_contrast"]) if op == "contrast_toggle" else bool(action.get("on"))
        say = "High contrast on" if s["high_contrast"] else "High contrast off"
    elif op in ("autoread", "autoread_toggle"):
        s["read_answers"] = (not s["read_answers"]) if op == "autoread_toggle" else bool(action.get("on"))
        say = "I will read my answers aloud" if s["read_answers"] else "I will stay quiet"
        if s["read_answers"] and not speaker.available():
            raise RuntimeError(NO_ENGINE)
    elif op in ("rate_step", "rate_set"):
        s["tts_rate"] = clamp(round(s["tts_rate"] + RATE_STEP * action.get("dir", 1), 2), RATE_MIN, RATE_MAX) \
            if op == "rate_step" else clamp(float(action["value"]), RATE_MIN, RATE_MAX)
        say = f"Speaking at {_pct(s['tts_rate'])}"
    elif op == "read":
        text = screen_text()
        if not text:
            return {"say": "There is nothing on screen to read"}
        if not speaker.speak(text, s["tts_rate"]):
            raise RuntimeError(NO_ENGINE)
        return {"say": ""}  # the voice is the answer; repeating it as text would read it twice
    elif op == "stop":
        speaker.stop()
        try:  # voice output (tts.py) may be the one talking: "stop talking" cuts that too
            import tts
            tts.stop()
        except Exception:  # noqa: BLE001
            pass
        return {"say": ""}
    else:
        raise ValueError(f"unknown accessibility action {op}")
    s = sanitize(s)
    save(s, path)
    emit("a11y", {**s, "palette": palette(s)})
    if op.startswith("rate") and speaker.available():
        speaker.speak("This is how fast I speak now", s["tts_rate"])
    return {"say": say, "card": {"type": "info", "icon": "accessibility_new", "title": say, "text": summary(s)}}


NO_ENGINE = ("No speech engine found. Install espeak-ng (Linux), or use Windows or macOS, which have one built in")


def summary(s: dict) -> str:
    return (f"Text {_pct(s['text_scale'])} · contrast {'high' if s['high_contrast'] else 'normal'} · "
            f"voice {_pct(s['tts_rate'])} · answers read aloud {'on' if s['read_answers'] else 'off'}")
