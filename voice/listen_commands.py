"""Spoken commands about the listener itself ("stop listening for 10 minutes", "why did you ignore that",
"listen to me only"). Pure text in, a small dict out; nimbusd.py acts on it and tells the listener.

parse(text) -> None | {"cmd": "mute", "secs": 600.0, "say": "..."}
                    | {"cmd": "unmute", "say": "..."}
                    | {"cmd": "why", "n": 1, "say": "..."}
                    | {"cmd": "listen_only", "on": True|False, "say": "..."}
English, Hindi and Hinglish. Only short utterances count (a long sentence that happens to contain
"listening" is not a command), and the caller only passes text that was addressed to Nimbus.
"""
from __future__ import annotations

import re

__all__ = ["parse", "parse_duration", "DEFAULT_MUTE_S", "MAX_MUTE_S"]

DEFAULT_MUTE_S = 30 * 60.0      # "stop listening" with no time: a voice command never mutes for ever
MAX_MUTE_S = 4 * 3600.0
MAX_WORDS = 16

_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
        "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20,
        "thirty": 30, "forty": 40, "forty-five": 45, "fortyfive": 45, "fifty": 50, "sixty": 60,
        "ninety": 90, "couple": 2, "few": 5,
        # Hindi / Hinglish
        "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5, "panch": 5, "chhe": 6, "saat": 7, "aath": 8,
        "nau": 9, "das": 10, "pandrah": 15, "bees": 20, "tees": 30, "chalis": 40, "pachaas": 50}
_UNIT = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "min": 60, "mins": 60, "minute": 60,
         "minutes": 60, "minat": 60, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "ghanta": 3600,
         "ghante": 3600, "ghanti": 3600}
_NUMRE = r"(?:\d+(?:\.\d+)?|" + "|".join(sorted((re.escape(k) for k in _NUM), key=len, reverse=True)) + ")"
_UNITRE = "|".join(sorted((re.escape(k) for k in _UNIT), key=len, reverse=True))
_DUR = re.compile(rf"\b(?:(half)\s+(?:an?\s+)?(hour|hr)|(?:(?P<n>{_NUMRE})\s*(?:and a half\s+)?)(?P<u>{_UNITRE})\b)", re.I)
_AND_HALF = re.compile(r"\b(?:an?|one)\s+(?:hour|hr)\s+and\s+a\s+half\b", re.I)


def _num(tok: str) -> float:
    tok = tok.lower()
    try:
        return float(tok)
    except ValueError:
        return float(_NUM.get(tok, 0))


def parse_duration(text: str) -> float | None:
    """Seconds named in the text ("for 10 minutes", "half an hour", "an hour and a half"), or None."""
    low = (text or "").lower()
    if _AND_HALF.search(low):
        return 5400.0
    total, found = 0.0, False
    for m in _DUR.finditer(low):
        if m.group(1):
            total += 1800.0
        else:
            total += _num(m.group("n")) * _UNIT[m.group("u")]
        found = True
    if "few minutes" in low and not found:
        return 300.0
    if "couple" in low and "minute" in low and not found:
        return 120.0
    return total if found and total > 0 else None


def _fmt(secs: float) -> str:
    secs = int(round(secs))
    if secs % 3600 == 0:
        h = secs // 3600
        return f"{h} hour{'s' if h != 1 else ''}"
    if secs >= 3600:
        return f"{secs // 60} minutes"
    if secs % 60 == 0:
        m = secs // 60
        return f"{m} minute{'s' if m != 1 else ''}"
    if secs > 90:
        return f"{round(secs / 60)} minutes"
    return f"{secs} seconds"


_WAKE = re.compile(r"^\W*(?:(?:hey|ok(?:ay)?|hi)\s+)?nimbus\b[\s,.:!-]*", re.I)
_PLEASE = re.compile(r"\b(?:please|could you|can you|would you|kindly|jara|zara)\b[\s,]*", re.I)

_MUTE = re.compile(
    r"\b(?:(?:stop|quit|pause|cease|end|no more|don'?t|do not|dont)\s+(?:the\s+)?listening|"
    r"mute\s+(?:yourself|the\s+mic(?:rophone)?|your\s+mic(?:rophone)?|mic(?:rophone)?)|"
    r"go\s+(?:quiet|silent|deaf|to sleep)|take\s+a\s+break|"
    r"ignore\s+(?:me|everything|everyone)\s+for|"
    r"(?:sunna|sunana|sunne|suno)\s+(?:band|bandh)|(?:mat|na)\s+suno|sunna\s+mat|chup\s+ho\s+ja\w*)\b", re.I)
_UNMUTE = re.compile(
    r"\b(?:(?:start|resume|continue|keep)\s+listening|unmute|listen\s+again|wake\s+up|"
    r"(?:sunna|sunana)\s+shuru)\b", re.I)
_WHY = re.compile(
    r"\bwhy\b.*\b(?:ignor\w*|skip\w*|(?:did(?:n'?t| not)?|do(?:es)?n'?t|are)\s+(?:you\s+)?"
    r"(?:answer|respond|reply|react|listen|hear|wake|do\s+(?:it|that|anything)|help)|no\s+(?:answer|response|reply))|"
    r"\bwhat\s+(?:did|have)\s+you\s+(?:just\s+)?(?:ignore\w*|miss\w*|skip\w*)|"
    r"\b(?:kyu|kyun|kyon)\b.*\b(?:ignore|suna|sunna|jawab|reply)\b", re.I)
_ONLY_ME = re.compile(
    r"\b(?:(?:only)\s+(?:listen|respond|answer|obey|reply)\s+to\s+me|listen\s+to\s+me\s+only|"
    r"only\s+(?:to\s+)?my\s+voice|(?:learn|enrol+|enroll|remember|recognize|recognise)\s+my\s+voice|"
    r"sirf\s+meri\s+(?:awaz|aawaz|baat|awaaz)\s+sun\w*|sirf\s+mujhe\s+suno)\b", re.I)
_EVERYONE = re.compile(
    r"\b(?:listen\s+to\s+(?:everyone|anyone|everybody|all)|(?:stop|don'?t|no\s+longer)\s+(?:only\s+)?listen(?:ing)?\s+"
    r"(?:only\s+)?to\s+(?:only\s+)?me|not\s+only\s+me|(?:sabki|sabko)\s+suno)\b", re.I)
_WHY_N = re.compile(r"\b(?:the\s+)?(?:one\s+before\s+(?:that|last)|second\s+(?:last|to last)|last\s+but\s+one)\b", re.I)


def _strip(text: str) -> str:
    t = _WAKE.sub("", (text or "").strip())
    return _PLEASE.sub("", t).strip()


def parse(text: str) -> dict | None:
    t = _strip(text)
    if not t or len(t.split()) > MAX_WORDS:
        return None
    if _EVERYONE.search(t):
        return {"cmd": "listen_only", "on": False, "say": "Okay, I will listen to everyone again"}
    if _ONLY_ME.search(t):
        return {"cmd": "listen_only", "on": True, "say": "Okay, I will only listen to your voice"}
    if _WHY.search(t):
        n = 2 if _WHY_N.search(t) else 1
        return {"cmd": "why", "n": n, "say": ""}
    if _MUTE.search(t):
        secs = parse_duration(t)
        secs = DEFAULT_MUTE_S if secs is None else min(max(secs, 5.0), MAX_MUTE_S)
        return {"cmd": "mute", "secs": float(secs), "say": f"Okay, not listening for {_fmt(secs)}"}
    if _UNMUTE.search(t):
        return {"cmd": "unmute", "say": "Listening again"}
    return None
