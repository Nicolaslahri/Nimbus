"""Which continuous camera features the user wants running (gestures, presence pause, posture coach).

A feature the user started (voice phrase, Settings switch, grant, Resume) is recorded here; one the user stopped (stop
phrase, Settings off, revoke, camera off) is removed. After a daemon restart, router.boot() starts exactly this set again:
a switch the user flipped on stays on. Only the user's intent is recorded: a feature that stopped by itself (posture coach
after 2 hours, a crash, a lost camera) is removed too, and a daemon shutdown never touches the file (the leases closing
at shutdown are not the user stopping anything; see live.py's lease observer).

The file sits next to the consent file (atomic write, mode 600). Unreadable or corrupt means nothing is wanted.
"""
import json
import os
import threading

from . import paths

_lock = threading.RLock()


def path() -> str:
    env = os.environ.get("NIMBUS_CAMERA_WANTED")
    if env:
        return env
    return os.path.join(os.path.dirname(paths.consent_path()), "camera_wanted.json")


def _read() -> list:
    try:
        with open(path(), encoding="utf-8") as f:
            d = json.load(f)
        ids = d.get("on") if isinstance(d, dict) else None
        return [x for x in ids if isinstance(x, str) and x] if isinstance(ids, list) else []
    except (OSError, ValueError):
        return []


def _write(ids: list) -> None:
    p = path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "on": ids}, f)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, p)


def ids() -> list:
    with _lock:
        return _read()


def is_wanted(fid: str) -> bool:
    return fid in ids()


def add(fid: str) -> None:
    with _lock:
        cur = _read()
        if fid not in cur:
            _write(cur + [fid])


def remove(fid: str) -> None:
    with _lock:
        cur = _read()
        if fid in cur:
            _write([x for x in cur if x != fid])


def clear() -> None:
    with _lock:
        if _read():
            _write([])
