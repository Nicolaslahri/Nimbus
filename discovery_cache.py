"""discovery_cache: remember what Nimbus found last time (CLI tools on disk, model servers that answered), so the
next start can say "ready" without walking folders or probing servers first. The answer is checked in the
background right after "ready" and the bar is told if anything changed.

  get(kind, key) / put(kind, key, value)   a small JSON file next to the config, never holding secrets
  defer(fn)                                 run fn after "ready" (immediately once "ready" has been sent)
  release(then=None)                        "ready" was sent: run what was deferred, then `then`
"""
from __future__ import annotations

import json
import os
import tempfile
import threading

_lock = threading.Lock()
_data: dict | None = None
_path = ""
_deferred: list = []
_released = False


def configure(path: str) -> None:
    """Where the file lives (the config folder); called once at start-up."""
    global _path, _data
    _path = path
    _data = None


def _load() -> dict:
    global _data
    if _data is None:
        try:
            with open(_path, encoding="utf-8") as f:
                d = json.load(f)
            _data = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            _data = {}
    return _data


def get(kind: str, key: str):
    if not _path:
        return None
    with _lock:
        return (_load().get(kind) or {}).get(key)


def put(kind: str, key: str, value) -> None:
    if not _path:
        return
    with _lock:
        d = _load()
        if (d.get(kind) or {}).get(key) == value:
            return
        d.setdefault(kind, {})[key] = value
        try:
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(_path), prefix=".discovery-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(d, f)
            os.replace(tmp, _path)
        except OSError:
            pass


def defer(fn) -> None:
    with _lock:
        if not _released:
            _deferred.append(fn)
            return
    threading.Thread(target=_safe, args=(fn,), daemon=True).start()


def _safe(fn) -> None:
    try:
        fn()
    except Exception:  # noqa: BLE001
        pass


def release(then=None) -> None:
    global _released
    with _lock:
        _released = True
        todo = list(_deferred)
        _deferred.clear()

    def run() -> None:
        for fn in todo:
            _safe(fn)
        if then:
            _safe(then)
    threading.Thread(target=run, name="discovery-refresh", daemon=True).start()
