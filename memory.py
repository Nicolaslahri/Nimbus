"""What Nimbus has learned about its user, kept between runs in ~/.config/nimbus/memory.json.

- facts: short lines ("Prefers Celsius", "Their Claude chats are about Clinic OS"), from "remember that ...", or saved
  by the model when the user corrects it or states a preference. All facts go into every request.
- slots: named answers the instant commands need ("weather_place"), asked for once and then reused.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time

if sys.platform.startswith("win"):  # next to config.json: %APPDATA%\\nimbus
    PATH = os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"),
                        "nimbus", "memory.json")
else:
    PATH = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config")),
                        "nimbus", "memory.json")
MAX_FACTS = 80
_lock = threading.Lock()


def _load() -> dict:
    try:
        d = json.load(open(PATH, encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d.setdefault("facts", [])
    d.setdefault("slots", {})
    return d


def _save(d: dict) -> None:
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, PATH)


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 2}


def facts() -> list[str]:
    return [f["text"] for f in _load()["facts"]]


def _has_secret(text: str) -> bool:
    """True when the wallet's redactor would change this text (a card number, password, code, UPI id or token in
    it). Such a text is never stored. Without the wallet package nothing is checked; if the check itself fails the
    text counts as secret."""
    try:
        from wallet import redact
    except ImportError:
        return False
    try:
        return redact.scrub_line(text) != text
    except Exception:  # noqa: BLE001
        return True


def remember(text: str, source: str = "user") -> str:
    """Save a fact; a fact that mostly repeats an old one replaces it (newer wins). Returns the saved text.
    A fact that contains a secret is not saved (and "" is returned)."""
    text = re.sub(r"\s+", " ", text).strip().rstrip(".")
    if not text or _has_secret(text):
        return ""
    text = text[0].upper() + text[1:]
    new = _words(text)
    with _lock:
        d = _load()
        keep = []
        for f in d["facts"]:
            old = _words(f["text"])
            overlap = len(new & old) / max(1, min(len(new), len(old)))
            if not (overlap >= 0.7 and len(old) and len(new)):
                keep.append(f)
        keep.append({"text": text, "at": time.strftime("%Y-%m-%d"), "source": source})
        d["facts"] = keep[-MAX_FACTS:]
        _save(d)
    return text


def forget(what: str) -> list[str]:
    """Remove the facts (and slots) that best match `what`; returns what was removed."""
    want = _words(what)
    gone: list[str] = []
    with _lock:
        d = _load()
        if re.search(r"\b(everything|all of it|all)\b", what.lower()):
            gone = [f["text"] for f in d["facts"]] + [f"{k}: {v}" for k, v in d["slots"].items()]
            d["facts"], d["slots"] = [], {}
        else:
            scored = [(len(want & _words(f["text"])), f) for f in d["facts"]]
            best = max((s for s, _ in scored), default=0)
            if best:
                gone = [f["text"] for s, f in scored if s == best]
                d["facts"] = [f for s, f in scored if s != best]
            for k, v in list(d["slots"].items()):
                if want & (_words(k.replace("_", " ")) | _words(str(v))):
                    gone.append(f"{k}: {v}")
                    d["slots"].pop(k)
        _save(d)
    return gone


def slot(name: str) -> str:
    return str(_load()["slots"].get(name, "") or "")


def set_slot(name: str, value: str) -> None:
    if _has_secret(str(value)) and not str(value).startswith(("http", "webcal")):
        return
    with _lock:
        d = _load()
        d["slots"][name] = value
        _save(d)


SLOT_NAMES = {"weather_place": "Home city", "calendar_url": "Calendar"}


def summary() -> list[str]:
    d = _load()
    out = [f"{SLOT_NAMES.get(k, k.replace('_', ' ').capitalize())}: " + ("connected" if str(v).startswith(("http", "webcal")) else str(v))
           for k, v in d["slots"].items()]
    return out + [f["text"] for f in d["facts"]]


def for_model() -> dict:
    """What goes into a request so the model can use it."""
    d = _load()
    out: dict = {}
    if d["facts"]:
        out["facts"] = [("The user said: " + f["text"]) if f.get("source") == "user" else f["text"] for f in d["facts"]]
    slots = {k: v for k, v in d["slots"].items() if not str(v).startswith(("http", "webcal"))}  # secret addresses stay out
    if slots:
        out["settings"] = slots
    return out
