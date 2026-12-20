"""The camera kill switch. trip() stops everything now; only an explicit user action clears it.

The tripped state lives in the consent file (hard_off), so it survives a daemon restart.
"""
import re
import threading

from . import consent, wanted
from .errors import CameraError

KILL_RE = re.compile(
    r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?(?:camera\s+off|(?:turn|switch|shut)\s+(?:the\s+|my\s+)?camera\s+off"
    r"|(?:turn|switch|shut)\s+off\s+(?:the\s+|my\s+)?camera|stop\s+(?:the\s+|my\s+)?camera|kill\s+(?:the\s+|my\s+)?camera"
    r"|disable\s+(?:the\s+|my\s+)?camera)\W*$", re.I)

_lock = threading.RLock()
_listeners: list = []
_hotkey = {"register": None}


def is_kill_phrase(text: str) -> bool:
    return bool(KILL_RE.match(text or ""))


def is_tripped() -> bool:
    return consent.hard_off()


def add_listener(cb) -> None:
    """cb(tripped: bool) when the switch trips or clears (brokers and features use this)."""
    with _lock:
        if cb not in _listeners:
            _listeners.append(cb)


def remove_listener(cb) -> None:
    with _lock:
        if cb in _listeners:
            _listeners.remove(cb)


def _call(tripped: bool) -> None:
    for cb in list(_listeners):
        try:
            cb(tripped)
        except Exception:  # noqa: BLE001  (a failing listener must not keep the camera on)
            pass


# The switch changes only on an explicit user action: the 'camera off' phrase (router), the Camera off / Turn camera back
# on buttons (settings_api, from the Settings page and the cards), or a hotkey the user bound. No installer, updater,
# boot, onboarding, default or migration touches it: it stays exactly as the user left it. A test checks the callers.
def trip(reason: str = "user") -> None:
    """Hard off: sets the flag first (so nothing can lease), then tells every listener to let go of the device."""
    consent.set_hard_off(True, by=str(reason or "user"))
    try:
        wanted.clear()   # camera off keeps every continuous feature off across restarts, until the user turns each back on
    except OSError:
        pass
    _call(True)


def clear(confirmed: bool = False, reason: str = "user") -> None:
    """Back on. Needs the user's explicit confirmation ("camera on" typed and confirmed, or the settings toggle).
    This does not grant any feature: each one still needs its own consent."""
    if confirmed is not True:
        raise CameraError("confirmation needed")
    consent.set_hard_off(False, by=str(reason or "user"))
    _call(False)


def bind_hotkey(register=None) -> None:
    """Placeholder the daemon fills in: register(name, callback) is the daemon's hotkey registrar. Linux compositors
    bind a key to `nimbus camera-off`; Windows registers a global hotkey. Both end up calling trip()."""
    _hotkey["register"] = register
    if callable(register):
        register("camera-off", trip)
