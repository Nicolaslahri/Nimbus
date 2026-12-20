"""Screen-view consent for the phone gateway: opt-in setting, per-session approval, kill switch, indicator.

Same rules as the camera package (agents/cam-core), kept self-contained so the phone gateway does not depend on it:

* Nothing is allowed by default. The setting ``screen_view_allowed`` is off until the user turns it on in Settings.
* Every viewing session also needs a fresh approval on the PC. The phone can ask, only the PC can approve.
* A corrupt or unreadable consent file means "nothing allowed".
* The indicator fails closed: if the indicator event cannot be emitted, no frame is captured.
* The kill switch trips first (so nothing can start), then tells every listener to let go. It stays tripped across a
  daemon restart (it lives in the consent file) until the user explicitly clears it.

The indicator event is ``phone_indicator``, built by :func:`indicator_payload`. While a session is live the manager
repeats it once a second and the bar hides the dot itself after 3 s of silence, so a crashed daemon cannot leave a
stale "on" light, and a missing light cannot hide a live stream.
"""
import json
import os
import re
import secrets
import sys
import threading
import time


class ConsentError(Exception):
    """Anything that stops screen view from starting: killed, not allowed, no indicator, bad request."""


# ---------------------------------------------------------------------------------------------------------- storage

def config_dir() -> str:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "nimbus")


def consent_path() -> str:
    return os.environ.get("NIMBUS_PHONE_CONSENT") or os.path.join(config_dir(), "phone_consent.json")


_lock = threading.RLock()
_cache: dict = {"path": None, "mtime": None, "data": None}
_listeners: list = []


def _blank() -> dict:
    return {"version": 1, "screen_view_allowed": False, "granted_at": None, "hard_off": False}


def _clean(d) -> dict:
    """Only well-formed values survive; anything odd counts as not allowed."""
    out = _blank()
    if isinstance(d, dict):
        out["screen_view_allowed"] = d.get("screen_view_allowed") is True
        out["hard_off"] = d.get("hard_off") is True
        ga = d.get("granted_at")
        out["granted_at"] = ga if isinstance(ga, (int, float)) and not isinstance(ga, bool) else None
    return out


def _load() -> dict:
    p = consent_path()
    try:
        mt = os.stat(p).st_mtime_ns
    except OSError:
        mt = None
    c = _cache
    if c["data"] is not None and c["path"] == p and c["mtime"] == mt:
        return c["data"]
    data = _blank()
    if mt is not None:
        try:
            with open(p, encoding="utf-8") as f:
                data = _clean(json.load(f))
        except (OSError, ValueError):
            data = _blank()  # corrupt: nothing allowed
    c.update(path=p, mtime=mt, data=data)
    return data


def _save(data: dict) -> None:
    p = consent_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = f"{p}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)
    try:
        mt = os.stat(p).st_mtime_ns
    except OSError:
        mt = None
    _cache.update(path=p, mtime=mt, data=data)


def reset_cache() -> None:
    """Tests point NIMBUS_PHONE_CONSENT somewhere else and call this."""
    with _lock:
        _cache.update(path=None, mtime=None, data=None)


def add_listener(cb) -> None:
    """cb(tripped_or_none) after any change: True/False when the kill switch flips, None for a setting change."""
    with _lock:
        if cb not in _listeners:
            _listeners.append(cb)


def remove_listener(cb) -> None:
    with _lock:
        if cb in _listeners:
            _listeners.remove(cb)


def _notify(arg) -> None:
    for cb in list(_listeners):
        try:
            cb(arg)
        except Exception:  # noqa: BLE001  (one bad listener must not undo a revoke)
            pass


# ----------------------------------------------------------------------------------------------- the opt-in setting

def is_allowed() -> bool:
    """The Settings toggle. Off unless the user turned it on and the kill switch is not tripped."""
    with _lock:
        d = _load()
        return d["screen_view_allowed"] is True and d["hard_off"] is not True


def set_allowed(allowed: bool) -> None:
    with _lock:
        data = dict(_load())
        if allowed and data.get("hard_off") is True:
            return  # the kill switch is tripped: an opt-in cannot be stored behind it and revive when it is cleared
        data["screen_view_allowed"] = bool(allowed)
        data["granted_at"] = time.time() if allowed else None
        _save(data)
    _notify(None)


def hard_off() -> bool:
    with _lock:
        return _load()["hard_off"] is True


def set_hard_off(value: bool) -> None:
    with _lock:
        data = dict(_load())
        data["hard_off"] = bool(value)
        if value:
            data["screen_view_allowed"] = False  # a trip also withdraws the opt-in; clearing never restores it
            data["granted_at"] = None
        _save(data)


# ------------------------------------------------------------------------------------------------------ kill switch

KILL_RE = re.compile(
    r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?(?:"
    r"(?:stop|end|kill|disable|cut)\s+(?:the\s+|my\s+)?(?:screen|phone)\s*(?:view|sharing|share|stream|streaming|mirror)?"
    r"|(?:turn|switch|shut)\s+(?:the\s+|my\s+)?(?:screen|phone)\s*(?:view|sharing)?\s+off"
    r"|(?:turn|switch|shut)\s+off\s+(?:the\s+|my\s+)?(?:screen|phone)\s*(?:view|sharing)?"
    r"|screen\s*(?:view|sharing)\s+off"
    r")\W*$", re.I)


def is_kill_phrase(text: str) -> bool:
    return bool(KILL_RE.match(text or ""))


def is_tripped() -> bool:
    return hard_off()


def trip(reason: str = "user") -> None:
    """Hard off. Sets the flag first (so nothing can start), then tells every listener to stop."""
    set_hard_off(True)
    _notify(True)


def clear(confirmed: bool = False) -> None:
    """Back on. Needs the user's explicit confirmation. This does not turn the opt-in back on."""
    if confirmed is not True:
        raise ConsentError("confirmation needed")
    set_hard_off(False)
    _notify(False)


# ------------------------------------------------------------------------------------------------------- indicator

def indicator_payload(session: dict | None, killed: bool = False) -> dict:
    """Payload of the ``phone_indicator`` event. ``session`` is None when nothing is streaming.

    {"active", "level": "off"|"screen", "kind": "screen", "device", "name", "fps", "since_ms", "max_s", "killed"}
    """
    live = bool(session) and not killed
    s = session or {}
    return {
        "active": live, "level": "screen" if live else "off", "kind": "screen",
        "device": s.get("device") if live else None, "name": s.get("name") if live else None,
        "fps": s.get("fps", 0) if live else 0, "since_ms": s.get("since_ms") if live else None,
        "max_s": s.get("max_s") if live else None, "killed": bool(killed),
    }


def default_emit():
    """nimbusd.emit, found without importing (the daemon may be running as __main__). None when not available."""
    for name in ("nimbusd", "__main__"):
        fn = getattr(sys.modules.get(name), "emit", None)
        if callable(fn):
            return lambda ev, data, fn=fn: fn(ev, data)
    return None


class Indicator:
    """Emits ``phone_indicator``. Strict pushes raise ConsentError when the event cannot go out (fail closed)."""

    def __init__(self, emit=None, use_default: bool = False) -> None:
        self._emit = emit
        self._use_default = use_default
        self.last: dict | None = None

    def set_emit(self, emit) -> None:
        self._emit = emit

    def _fn(self):
        if callable(self._emit):
            return self._emit
        return default_emit() if self._use_default else None

    def available(self) -> bool:
        return self._fn() is not None

    def push(self, payload: dict, *, strict: bool = True) -> bool:
        fn = self._fn()
        if fn is None:
            if strict:
                raise ConsentError("indicator unavailable")
            return False
        try:
            fn("phone_indicator", payload)
        except Exception as e:  # noqa: BLE001
            if strict:
                raise ConsentError("indicator failed") from e
            return False
        self.last = payload
        return True


# ------------------------------------------------------------------------------------------- per-session approvals

class Approvals:
    """Pending "this phone wants to see your screen" requests. The phone creates one, only the PC can answer it.

    Limits: one pending request per device, at most ``max_pending`` overall, a denied or timed-out device must wait
    ``cooldown_s`` before asking again, and a request lapses after ``ttl_s``.
    """

    def __init__(self, ttl_s: float = 60.0, cooldown_s: float = 30.0, max_pending: int = 3, clock=time.monotonic):
        self.ttl_s, self.cooldown_s, self.max_pending, self._clock = ttl_s, cooldown_s, max_pending, clock
        self._pending: dict = {}
        self._blocked: dict = {}
        self._lock = threading.RLock()

    def _expire(self) -> list:
        now = self._clock()
        gone = [r for r in self._pending.values() if r["deadline"] <= now]
        for r in gone:
            del self._pending[r["id"]]
            self._blocked[r["device"]] = now + self.cooldown_s
        return gone

    def expire(self) -> list:
        """Drops lapsed requests and returns them (the caller tells the phone and the bar)."""
        with self._lock:
            return self._expire()

    def create(self, device: str, name: str) -> dict:
        with self._lock:
            self._expire()
            now = self._clock()
            if self._blocked.get(device, 0) > now:
                raise ConsentError("cooldown")
            if any(r["device"] == device for r in self._pending.values()):
                raise ConsentError("already pending")
            if len(self._pending) >= self.max_pending:
                raise ConsentError("too many requests")
            rid = secrets.token_urlsafe(8)
            req = {"id": rid, "device": device, "name": str(name)[:48], "deadline": now + self.ttl_s,
                   "expires_s": int(self.ttl_s), "t0_ms": int(time.time() * 1000)}
            self._pending[rid] = req
            return dict(req)

    def get(self, rid: str) -> dict | None:
        with self._lock:
            self._expire()
            r = self._pending.get(rid)
            return dict(r) if r else None

    def answer(self, rid: str, ok: bool, by: str) -> dict:
        """Only by == "pc" can answer; a phone answering its own request is refused."""
        if by != "pc":
            raise ConsentError("only the PC can answer")
        with self._lock:
            self._expire()
            r = self._pending.pop(rid, None)
            if r is None:
                raise ConsentError("no such request")
            if not ok:
                self._blocked[r["device"]] = self._clock() + self.cooldown_s
            return dict(r)

    def cancel_device(self, device: str) -> list:
        with self._lock:
            ids = [i for i, r in self._pending.items() if r["device"] == device]
            return [dict(self._pending.pop(i)) for i in ids]

    def cancel_all(self) -> list:
        with self._lock:
            out = [dict(r) for r in self._pending.values()]
            self._pending.clear()
            return out

    def pending(self) -> list:
        with self._lock:
            self._expire()
            return [dict(r) for r in self._pending.values()]
