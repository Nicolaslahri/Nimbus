"""Scheduler safety: what a stored request would do, whether the user is at the machine, and the run-time countdown.

classify(text) is a pure function (EN + Hinglish keyword and regex sets, unioned with routines.sensitive and
risk_gate.classify_text when those modules exist). Safety.presence() says present|idle|away|unknown. Countdown is the
run-time gate: a card with Cancel / Run now, resolved by the user, the stop word, Esc, or the timeout.

Rule that never bends: a timeout never approves on its own. It runs the job only when the user is present AND confirmed
the job when it was created; every other case is HELD and reported.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

AWAY_AFTER_S = 300    # no input for this long: away
IDLE_AFTER_S = 120    # no input for this long: idle (at the desk, not touching it)
RECENT_TOUCH_S = 120  # the daemon heard or was asked something this recently: present
COUNTDOWN_S = 30

CATEGORIES = ("send", "delete", "purchase", "power", "bulk")


class HeldForConfirm(PermissionError):
    """Raised inside a scheduled Task when something needs a yes and nobody is there to give it.
    A PermissionError subclass so existing 'the user said no' handling stops the task; the runner reports HELD."""

    def __init__(self, summary: str = "") -> None:
        super().__init__(summary or "needs confirmation")
        self.summary = summary


# ------------------------------------------------------------------ classification

_RX = {
    "send": re.compile(
        r"\b(?:send|forward|tweet|publish|broadcast|e-?mail\s+\w+|mail\s+(?:it|this|that|him|her|them|\w+@)|"
        r"reply\s+to|respond\s+to|post\s+(?:this|it|that|a|an|the|on|to)|share\s+(?:it|this|that|the|my)|"
        r"(?:text|dm|msg|whatsapp|message|ping)\s+(?:him|her|them|mom|dad|my|the|\w+\s+(?:that|saying|about)|\w+$)|"
        r"bhej\w*|bhejna|message\s+kar\w*|msg\s+kar\w*|post\s+kar\w*)\b", re.I),
    "delete": re.compile(
        r"\b(?:delet\w*|remov\w*|trash|uninstall|erase|wipe|discard|destroy|purge|format\s+(?:the\s+)?(?:drive|disk|usb|card)|"
        r"empty\s+(?:the\s+)?(?:trash|bin|recycle\s*bin)|rm\s+-|hata\w*|mita\w*|delete\s+kar\w*|saaf\s+kar\w*)\b", re.I),
    "purchase": re.compile(
        r"\b(?:buy|purchase|order|check\s*out|checkout|pay|paying|payment|subscribe|donate|bid\s+on|book\s+(?:a|an|the|my|tickets?)|"
        r"add\s+to\s+(?:the\s+)?cart|transfer\s+(?:money|funds|\$|\d)|wire|kharid\w*|khareed\w*|paisa|paise\s+bhej\w*)\b", re.I),
    "power": re.compile(
        r"\b(?:shut\s*down|shutdown|power\s*off|power\s+down|turn\s+off\s+(?:the\s+|my\s+)?(?:pc|computer|laptop|machine|system)|"
        r"re-?start|re-?boot|suspend|hibernate|sleep\s+(?:the\s+)?(?:pc|computer|laptop|machine|system)|"
        r"(?:put|send|go)\s+(?:the\s+|my\s+)?(?:pc|computer|laptop|machine|system)?\s*to\s+sleep|"
        r"log\s*out|sign\s*out|(?:pc|computer|laptop|system)\s+band\s+kar\w*|band\s+kar\w*\s+(?:pc|computer|laptop|system)|"
        r"computer\s+off|laptop\s+off)\b", re.I),
}
_BULK = re.compile(r"\b(?:all|every|everything|each|sab|saare|sabhi|saara)\b[^.]{0,30}"
                   r"\b(?:files?|e-?mails?|mails?|photos?|pictures?|messages?|downloads?|folders?|contacts?|chats?|"
                   r"videos?|documents?|projects?|clips?)\b", re.I)


@dataclass
class Risk:
    categories: set = field(default_factory=set)
    matched: list = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.categories)


def _external(text: str) -> tuple[set, list]:
    """Union with routines.sensitive / risk_gate.classify_text when those modules are merged; never raises."""
    cats: set = set()
    hit: list = []
    try:
        import routines  # type: ignore
        s = getattr(routines, "sensitive", None)
        if callable(s):
            r = s(text)
            if r:
                cats.add("sensitive")
                hit.append("routines.sensitive")
        elif s:
            low = text.lower()
            for k in s:
                if isinstance(k, str) and k.lower() in low:
                    cats.add("sensitive")
                    hit.append(k)
    except Exception:  # noqa: BLE001
        pass
    try:
        import risk_gate  # type: ignore
        fn = getattr(risk_gate, "classify_text", None)
        if callable(fn):
            try:
                r = fn(text, None)
            except TypeError:
                r = fn(text)
            names = getattr(r, "categories", r)
            if isinstance(names, str):
                names = [names]
            for n in (names or []):
                n = str(n)
                if n and n not in ("none", "safe", "low"):
                    cats.add({"money": "purchase", "message": "send"}.get(n, n))
                    hit.append("risk_gate:" + n)
    except Exception:  # noqa: BLE001
        pass
    return cats, hit


def classify(text: str, external: bool = True) -> Risk:
    """What would running `text` do that needs a person's yes? Pure; table-tested."""
    r = Risk()
    t = text or ""
    for cat, rx in _RX.items():
        for m in rx.finditer(t):
            r.categories.add(cat)
            r.matched.append(m.group(0).strip())
    if r.categories and _BULK.search(t):
        r.categories.add("bulk")
        r.matched.append(_BULK.search(t).group(0).strip())  # type: ignore[union-attr]
    if external:
        c, h = _external(t)
        r.categories |= c
        r.matched += h
    return r


# ------------------------------------------------------------------ presence

def _run_out(cmd: list[str], timeout: float = 2.0) -> Optional[str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8")
        return p.stdout if p.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def idle_seconds(run: Callable[..., Optional[str]] = _run_out, platform: str = sys.platform) -> Optional[float]:
    """Seconds since the last keyboard/mouse input, or None when it cannot be told."""
    if platform.startswith("win"):
        try:
            import ctypes

            class LASTINPUTINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
            li = LASTINPUTINFO()
            li.cbSize = ctypes.sizeof(li)
            if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):  # type: ignore[attr-defined]
                return None
            return max(0.0, (ctypes.windll.kernel32.GetTickCount() - li.dwTime) / 1000.0)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            return None
    out = run(["xprintidle"])
    if out and out.strip().isdigit():
        return int(out.strip()) / 1000.0
    sid = os.environ.get("XDG_SESSION_ID")
    if sid:
        out = run(["loginctl", "show-session", sid, "-p", "IdleHint", "-p", "IdleSinceHint"])
        if out:
            kv = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
            if kv.get("IdleHint") == "no":
                return 0.0
            if kv.get("IdleHint") == "yes" and kv.get("IdleSinceHint", "0").isdigit() and int(kv["IdleSinceHint"]):
                return max(0.0, time.time() - int(kv["IdleSinceHint"]) / 1e6)
    return None


def session_locked(run: Callable[..., Optional[str]] = _run_out, platform: str = sys.platform) -> Optional[bool]:
    """True when the screen is locked, None when unknown."""
    if platform.startswith("win"):
        try:
            import ctypes
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            h = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP: fails on the lock screen
            if not h:
                return True
            user32.CloseDesktop(h)
            return False
        except Exception:  # noqa: BLE001
            return None
    sid = os.environ.get("XDG_SESSION_ID")
    if sid:
        out = run(["loginctl", "show-session", sid, "-p", "LockedHint"])
        if out and "LockedHint=" in out:
            return "LockedHint=yes" in out
    return None


class Safety:
    """classify + presence. Injectable probes so tests never touch loginctl or the real desktop."""

    def __init__(self, idle_fn: Optional[Callable[[], Optional[float]]] = None,
                 locked_fn: Optional[Callable[[], Optional[bool]]] = None, clock: Callable[[], float] = time.time,
                 away_after_s: float = AWAY_AFTER_S, idle_after_s: float = IDLE_AFTER_S) -> None:
        self.idle_fn = idle_fn or idle_seconds
        self.locked_fn = locked_fn or session_locked
        self.clock = clock
        self.away_after_s, self.idle_after_s = away_after_s, idle_after_s
        self.last_touch = 0.0

    def classify(self, text: str) -> Risk:
        return classify(text)

    def touch(self) -> None:
        """The user just spoke to or clicked Nimbus: proof of presence even where the OS cannot tell."""
        self.last_touch = self.clock()

    def presence(self) -> str:
        try:
            if self.locked_fn():
                return "away"
        except Exception:  # noqa: BLE001
            pass
        if self.clock() - self.last_touch < RECENT_TOUCH_S:
            return "present"
        try:
            idle = self.idle_fn()
        except Exception:  # noqa: BLE001
            idle = None
        if idle is None:
            return "unknown"
        if idle >= self.away_after_s:
            return "away"
        if idle >= self.idle_after_s:
            return "idle"
        return "present"


SAFETY = Safety()


# ------------------------------------------------------------------ the thread-local confirmer

_tls = threading.local()


def set_confirmer(fn: Optional[Callable[[str], bool]]) -> None:
    """The daemon's Task registers its confirm() here while it acts, so scheduler.commands.run_action (called from a
    model action) can ask the user 'Schedule it anyway?' through the normal confirm card. None clears it."""
    _tls.confirm = fn


def current_confirmer() -> Optional[Callable[[str], bool]]:
    return getattr(_tls, "confirm", None)


def set_scheduled(flag: bool) -> None:
    """Marks the current thread as running a scheduled job's request. scheduler.commands.match must return None while
    this is set, so a stored request can never schedule itself again (no loops)."""
    _tls.scheduled = bool(flag)


def in_scheduled_run() -> bool:
    return bool(getattr(_tls, "scheduled", False))


def set_user_text(text: Optional[str]) -> None:
    """The words the user actually said to start the current task. The scheduler only creates a model-made job when its
    request is made of these words, so text read from a web page or a file can never schedule anything."""
    _tls.user_text = text


def current_user_text() -> str:
    return getattr(_tls, "user_text", None) or ""


# ------------------------------------------------------------------ countdown gate

class Countdown:
    """One run-time confirmation. start() emits the card; wait() blocks until answered, cancelled or timed out.

    answer(choice) with choice in cancel | run_now | skip_once. wait() returns 'cancel' | 'run_now' | 'skip' |
    'timeout' | 'stopped'. Thread-safe; an answer given before wait() is kept.
    """

    def __init__(self, job: Any, summary: str, risk: list, seconds: float, emit: Callable[[dict], Any],
                 clock: Callable[[], float] = time.time) -> None:
        self.job, self.summary, self.risk, self.seconds = job, summary, sorted(risk), float(seconds)
        self.emit, self.clock = emit, clock
        self._cv = threading.Condition()
        self._choice: Optional[str] = None

    def card(self) -> dict:
        return {"ev": "card", "type": "job_countdown", "id": self.job.id, "name": self.job.name,
                "summary": self.summary, "risk": self.risk, "countdown_s": int(self.seconds),
                "ends": self.clock() + self.seconds, "scheduled": self.job.id}

    def answer(self, choice: str) -> bool:
        choice = {"cancel": "cancel", "run_now": "run_now", "run": "run_now", "skip_once": "skip", "skip": "skip",
                  "stop": "cancel"}.get(str(choice))
        if not choice:
            return False
        with self._cv:
            if self._choice is None:
                self._choice = choice
            self._cv.notify_all()
        return True

    def wait(self) -> str:
        self.emit(self.card())
        with self._cv:
            self._cv.wait_for(lambda: self._choice is not None, timeout=self.seconds)
            out = self._choice or "timeout"
        self.emit({"ev": "card", "type": "cancelled", "id": self.job.id})
        return out


def decide_on_timeout(presence: str, confirmed_at: Optional[float]) -> str:
    """'run' or 'hold'. Never defaults to approving: needs a present user AND creation-time consent."""
    return "run" if presence == "present" and confirmed_at else "hold"


def describe_risk(categories: set) -> str:
    names = {"send": "send a message or post", "delete": "delete something", "purchase": "spend money or buy",
             "power": "shut down, restart or sleep the computer", "bulk": "act on many items at once",
             "sensitive": "do something sensitive"}
    return ", ".join(names.get(c, c) for c in sorted(categories)) or "something sensitive"
