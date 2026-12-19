"""Instant commands that need no model (speed-live): volume set and read, "is X installed", "clear drawings".

Pure matching plus a few tiny system reads, no imports of nimbusd (no cycle). nimbusd.fast_path calls `match`.
Everything returns in a few ms; the only subprocess is one `wpctl get-volume` (about 5 ms) for a volume read.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading

WIN = sys.platform == "win32"

# ---------------------------------------------------------------- numbers

_UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                     "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_WORDS = {"max": 100, "maximum": 100, "full": 100, "half": 50, "zero": 0, "min": 0, "minimum": 0, "silent": 0,
          "hundred": 100, "a hundred": 100, "one hundred": 100}


def to_pct(s: str) -> int | None:
    """"30", "thirty", "forty five", "max", "half" -> 0..150 (None when it is not a level)."""
    s = re.sub(r"[-\s]+", " ", s.strip().lower())
    if s.isdigit():
        n = int(s)
        return n if n <= 150 else None
    if s in _WORDS:
        return _WORDS[s]
    if s in _UNITS:
        return _UNITS[s]
    parts = s.split(" ")
    if parts[0] in _TENS and len(parts) <= 2:
        extra = _UNITS.get(parts[1], -1) if len(parts) == 2 else 0
        if 0 <= extra < 10:
            return _TENS[parts[0]] + extra
    return None


_NUM = r"(\d{1,3}|(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[ -](?:one|two|three|four|five|six|seven|eight|nine))?|(?:a |one )?hundred|max(?:imum)?|full|half|min(?:imum)?))"
_PCT = r"\s*(?:%|percent|per cent)?"
_VOL = r"(?:the\s+|my\s+|our\s+|system\s+)?(?:volume|sound|audio)"

VOL_SET = [
    # "set the volume to 30 percent", "volume 30", "turn volume to max", "keep the volume at half"
    re.compile(r"^(?:please\s+)?(?:(?:set|make|put|change|turn|keep|bring|adjust|take)\s+)?" + _VOL +
               r"\s+(?:(?:to|at|on|up to|down to)\s+)?(?:level\s+)?" + _NUM + _PCT + r"(?:\s+please)?$"),
    # "30% volume", "thirty percent volume"
    re.compile(r"^(?:set\s+)?" + _NUM + r"\s*(?:%|percent|per cent)?\s+" + _VOL + r"$"),
    # "make it 30 percent", "set it to 30%" (it is only the volume when a percent sign is said)
    re.compile(r"^(?:set|make|put|turn|keep|bring)\s+(?:it|the level)\s+(?:(?:to|at)\s+)?" + _NUM + r"\s*(?:%|percent|per cent)$"),
    # Hinglish: "awaaz 30 karo", "volume 30 kar do", "awaaz ko 30 percent pe kar do", "awaaz 30 pe rakho"
    re.compile(r"^(?:awa+z|aawa+z|avaa?z|volume|sound)\s+(?:ko\s+)?" + _NUM + r"\s*(?:%|percent|prati?shat)?\s*(?:(?:pe|par|tak|tk)\s+)?"
               r"(?:set\s+)?(?:kar\s*do|karo|kar\s*de|kardo|kar\s*dena|rakho|rakh\s*do|kijiye|kijiyega)$"),
]
VOL_REL = [  # Hinglish up/down; the English ones stay in nimbusd
    (re.compile(r"^(?:awa+z|aawa+z|volume)\s+(?:badha+o|badha\s*do|badhao|zyada\s+karo|tez\s+karo|ऊपर)$"), 10),
    (re.compile(r"^(?:awa+z|aawa+z|volume)\s+(?:kam\s+karo|kam\s+kar\s*do|ghata+o|ghatao|dheere\s+karo|halki\s+karo)$"), -10),
]
VOL_GET = [
    re.compile(r"^what(?:'s|s| is| was)?\s+(?:my\s+|the\s+|our\s+)?(?:current\s+|system\s+|master\s+)?(?:volume|sound level|audio level)"
               r"(?:\s+(?:level|set to|at|right now|now|currently))*(?:\s+is)?$"),
    re.compile(r"^what(?:'s|s| is)\s+(?:the\s+)?(?:current\s+)?(?:volume|sound)\s+(?:level\s+)?(?:set\s+)?(?:to|at)(?:\s+right now|\s+now)?$"),
    re.compile(r"^how\s+(?:loud|high)\s+(?:is|am)\s+(?:it|the\s+(?:volume|sound|audio)|my\s+(?:volume|sound)|this)(?:\s+(?:right\s+)?now)?$"),
    re.compile(r"^how\s+(?:loud|high)\s+is\s+(?:the\s+|my\s+)?(?:volume|sound)\s+(?:set\s+)?(?:right\s+)?now$"),
    re.compile(r"^(?:tell me|show me|check|read|give me|say)\s+(?:me\s+)?(?:the\s+|my\s+)?(?:current\s+)?(?:volume|sound level)(?:\s+level)?$"),
    re.compile(r"^(?:current|check)\s+(?:the\s+)?(?:volume|sound)(?:\s+level)?$"),
    re.compile(r"^(?:is|are)\s+(?:it|the\s+(?:sound|volume|audio)|my\s+(?:sound|volume|audio)|the\s+system|this|everything|i|we)\s+(?:currently\s+)?(?:muted|on mute|mute)$"),
    re.compile(r"^(?:is|are)\s+(?:the\s+)?(?:sound|volume|audio)\s+(?:on|off)$"),
    re.compile(r"^(?:awa+z|aawa+z|volume)\s+kitn[ia]\s+(?:hai|h)$|^(?:awa+z|aawa+z)\s+kitn[ia]$|^volume\s+kitn[ia]$"),
]

HI_MUTE = re.compile(r"^(?:(?:mute|unmute)\s+(?:karo|kar\s*do|kardo)|(?:awa+z|aawa+z)\s+(?:band|chalu|on|off)\s+(?:karo|kar\s*do|kardo))$")
MUTE_Q = re.compile(r"^(?:is|are)\s+.*\b(?:muted|mute)$|^(?:is|are)\s+(?:the\s+)?(?:sound|volume|audio)\s+(?:on|off)$")

# a question about the machine itself: the model's text-only answer() cannot know it ("volume of a sphere" is not one)
DEVICE_STATE = re.compile(
    r"\b(?:(?:my|the|current|this|system|laptop|pc)\s+(?:\w+\s+)?(?:volume|battery|brightness|wi-?fi|bluetooth)(?!\s+of\b)|"
    r"how\s+loud|is\s+(?:it|the\s+\w+)\s+(?:muted|charging)|sound\s+level|awa+z)\b", re.I)


def is_device_state(text: str) -> bool:
    return bool(DEVICE_STATE.search(text))


# ---------------------------------------------------------------- volume read

def _out(*cmd: str, timeout: float = 1.5) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace").stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def parse_wpctl(out: str) -> tuple[int, bool] | None:
    """"Volume: 0.55 [MUTED]" -> (55, True)."""
    m = re.search(r"Volume:\s*([\d.]+)", out)
    if not m:
        return None
    return round(float(m.group(1)) * 100), "MUTED" in out


def parse_pactl(vol: str, mute: str = "") -> tuple[int, bool] | None:
    """`pactl get-sink-volume` ("... / 55% / -15 dB") and `get-sink-mute` ("Mute: yes")."""
    m = re.search(r"(\d+)%", vol)
    if not m:
        return None
    return int(m.group(1)), bool(re.search(r"yes", mute, re.I))


def read_volume() -> tuple[int, bool] | None:
    """(percent, muted) of the default output, or None when it cannot be read."""
    if WIN:
        try:
            import winsys
            return winsys.volume_get(), bool(winsys._endpoint().GetMute())
        except Exception:  # noqa: BLE001
            return None
    if shutil.which("wpctl"):
        r = parse_wpctl(_out("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"))
        if r:
            return r
    if shutil.which("pactl"):
        r = parse_pactl(_out("pactl", "get-sink-volume", "@DEFAULT_SINK@"), _out("pactl", "get-sink-mute", "@DEFAULT_SINK@"))
        if r:
            return r
    return None


def volume_say(v: tuple[int, bool]) -> str:
    return f"Volume is {v[0]}%" + (", muted" if v[1] else "")


# ---------------------------------------------------------------- apps that are not there

_NOT_APP_WORDS = frozenset(
    "file files folder folders directory document documents doc pdf image photo picture video song link page tab tabs "
    "window result results message email mail chat first second third last next previous latest recent it that this "
    "them those these one thing something anything everything stuff settings preferences menu list".split())
_installed_extra: set | None = None
_extra_lock = threading.Lock()


def _extra_installed() -> set:
    """Names of flatpak and snap apps (lower case), listed once per process."""
    global _installed_extra
    with _extra_lock:
        if _installed_extra is not None:
            return _installed_extra
        names: set = set()
        if shutil.which("flatpak"):
            for ln in _out("flatpak", "list", "--app", "--columns=application,name", timeout=4).splitlines():
                for part in ln.split("\t"):
                    p = part.strip().lower()
                    if p:
                        names.add(p)
                        names.add(p.rsplit(".", 1)[-1])  # org.mozilla.firefox -> firefox
        if shutil.which("snap"):
            for ln in _out("snap", "list", timeout=4).splitlines()[1:]:
                if ln.split():
                    names.add(ln.split()[0].lower())
        _installed_extra = names
        return names


def warm() -> None:
    """Fill the flatpak/snap list in the background (call at boot)."""
    threading.Thread(target=_extra_installed, daemon=True).start()


def app_missing(name: str) -> bool:
    """True only when `name` looks like a program name and nothing by that name is installed anywhere we can look
    (PATH, flatpak, snap). The caller has already found no desktop entry. False when unsure."""
    n = name.strip().lower()
    if not n or len(n) > 30 or len(n.split()) > 2 or not re.fullmatch(r"[a-z0-9][a-z0-9 ._+-]*", n):
        return False
    if set(n.split()) & _NOT_APP_WORDS or re.search(r"\.\w{2,4}$", n):  # "report.pdf", "this file"
        return False
    for c in {n, n.replace(" ", "-"), n.replace(" ", "")}:
        if shutil.which(c):
            return False
    extra = _extra_installed()
    return not (n in extra or n.replace(" ", "") in extra or n.replace(" ", "-") in extra
                or any(e.endswith("." + n.replace(" ", "")) for e in extra))


def missing_say(name: str) -> str:
    n = name.strip()
    return f"{n[:1].upper() + n[1:]} is not installed. Say 'install {n}' to get it."


# ---------------------------------------------------------------- clear drawings

_DRAWN = (r"(?:drawings?|drawn\s+\w+|highlights?|highlighting|circles?|arrows?|marks?|markings?|overlays?|annotations?|"
          r"writing|scribbles?|doodles?|sketch(?:es)?|boxes|text\s+on\s+(?:the\s+)?screen|pointers?)")
CLEAR_DRAWINGS = re.compile(
    r"^(?:please\s+)?(?:clear|remove|erase|delete|wipe(?:\s+off)?|hide|get rid of|clean up|dismiss|close|undo)\s+"
    r"(?:all\s+(?:of\s+)?)?(?:the\s+|my\s+|your\s+|these\s+|those\s+|any\s+)?(?:" + _DRAWN + r")"
    r"(?:\s+(?:from|off|on)\s+(?:the\s+|my\s+)?(?:screen|display))?(?:\s+please)?$"
    r"|^(?:clean up|clear)\s+(?:the\s+)?screen\s+(?:of\s+)?(?:drawings?|highlights?|annotations?)$")


# ---------------------------------------------------------------- entry point

def match(low: str, overlay: bool = False) -> tuple[str, list[dict]] | None:
    """(say, actions) for an instant command in `low` (lower case, no end punctuation), or None."""
    low = low.replace("’", "'").strip()
    if not low:
        return None
    for rx in VOL_SET:
        m = rx.match(low)
        if m:
            n = to_pct(m.group(1))
            if n is not None:
                return f"Volume {n}%", [{"do": "volume", "set": n}]
    for rx, step in VOL_REL:
        if rx.match(low):
            return "Volume " + ("up" if step > 0 else "down"), [{"do": "volume", "change": step}]
    if any(rx.match(low) for rx in VOL_GET):
        v = read_volume()
        if not v:
            return None
        if MUTE_Q.match(low):
            return ("Muted" if v[1] else f"Not muted, volume is {v[0]}%"), []
        return volume_say(v), []  # nothing to do: the answer is the say
    if HI_MUTE.match(low):  # Hinglish mute / unmute: same toggle the English "mute" does
        return low.capitalize(), [{"do": "volume", "mute": "toggle"}]
    if CLEAR_DRAWINGS.match(low):
        return ("Cleared", [{"do": "clear_drawing"}]) if overlay else ("Nothing drawn", [])
    return None
