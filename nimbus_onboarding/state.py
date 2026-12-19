"""onboarding.json: the user's setup progress, kept next to config.json in nimbusd's config folder.

Local only, never a secret: every write is passed through scrub(), which drops keys that look like credentials.
Writes are atomic (temp file in the same folder, then rename)."""
from __future__ import annotations

import copy
import json
import os
import re
import sys
import threading
import time

VERSION = 1  # the flow version this build knows; steps introduced later are flagged "new", never replayed
FILE = "onboarding.json"
_lock = threading.Lock()
_SECRET_KEY = re.compile(r"(api[_-]?key|secret|token|passw|credential|authorization|bearer)", re.I)


def config_dir() -> str:
    """The same folder nimbusd keeps config.json in (quick.CONFIG_DIR): %APPDATA%\\nimbus or $XDG_CONFIG_HOME/nimbus."""
    home = os.path.expanduser("~")
    if sys.platform.startswith("win"):
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")


def path(cfg_dir: str | None = None) -> str:
    return os.path.join(cfg_dir or config_dir(), FILE)


def fresh() -> dict:
    return {"version": VERSION, "phase": "first_run", "current": None, "steps": {}, "nudgeDismissals": 0,
            "welcomeShownAt": None, "firstWinAt": None, "timeToWinMs": None, "winsCount": 0,
            "talkback": {"mode": None, "voice": None},
            "tips": {"seen": [], "dismissed": {}, "lastOfferAt": None, "sessionOffered": False},
            "persona": {"os": None, "desktop": None, "hasClaude": False, "hasPremiere": False, "localServers": []}}


def scrub(obj):
    """A copy without anything that looks like a credential (by key name). Defence in depth: nothing puts one here."""
    if isinstance(obj, dict):
        return {k: scrub(v) for k, v in obj.items() if not _SECRET_KEY.search(str(k))}
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    return obj


def load(cfg_dir: str | None = None) -> dict | None:
    """The saved state with missing fields filled in, or None when there is no (readable) file."""
    try:
        with open(path(cfg_dir), encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    st = fresh()
    for k, v in raw.items():
        if isinstance(v, dict) and isinstance(st.get(k), dict):
            st[k] = {**st[k], **v}
        else:
            st[k] = v
    if not isinstance(st["steps"], dict):
        st["steps"] = {}
    return st


def save(state: dict, cfg_dir: str | None = None) -> bool:
    """Atomic write. False when the folder is not writable (onboarding keeps working from memory)."""
    p = path(cfg_dir)
    tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
    with _lock:
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(scrub(state), f, indent=1, ensure_ascii=False)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            os.replace(tmp, p)
            return True
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False


def has_prior_use(cfg_dir: str | None = None) -> bool:
    """Evidence this is not a fresh install: Nimbus already wrote its config or memory here."""
    d = cfg_dir or config_dir()
    return any(os.path.isfile(os.path.join(d, n)) for n in ("config.json", "memory.json"))


def migrate_existing(brain_ok: bool, prior_use: bool, now_ms: int | None = None) -> dict | None:
    """An existing user (a working brain AND Nimbus already in use) with no file: welcome and brain are marked done
    silently, phase is done, and offerTryCard asks the bar for one quiet card instead of a wizard. None otherwise."""
    if not (brain_ok and prior_use):
        return None
    now = now_ms or int(time.time() * 1000)
    st = fresh()
    st["phase"] = "done"
    st["steps"] = {"welcome": {"status": "ok", "doneAt": now, "migrated": True},
                   "brain": {"status": "ok", "doneAt": now, "migrated": True}}
    st["offerTryCard"] = True
    return st


def upgrade(state: dict, flow: list[dict]) -> bool:
    """Bring an older file to this build's flow version. Steps added since are flagged new (shown in Setup, never
    replayed in the wizard). Returns True if anything changed."""
    old = int(state.get("version") or 0)
    if old >= VERSION:
        return False
    for s in flow:
        if s.get("since", 1) > old:
            ent = state["steps"].setdefault(s["id"], {"status": "todo"})
            if ent.get("status") not in ("ok", "skip"):
                ent["new"] = True
    state["version"] = VERSION
    return True


def record_win(state: dict, now_ms: int | None = None) -> bool:
    """A first successful command. Sets firstWinAt once; always counts. True when it was the first."""
    now = now_ms or int(time.time() * 1000)
    state["winsCount"] = int(state.get("winsCount") or 0) + 1
    if state.get("firstWinAt"):
        return False
    state["firstWinAt"] = now
    started = state.get("welcomeShownAt")
    state["timeToWinMs"] = max(0, now - started) if started else None
    return True


def copy_state(state: dict) -> dict:
    return copy.deepcopy(state)
