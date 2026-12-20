"""Per-feature opt-in. Nothing is granted by default and no feature can grant itself.

The store is a small JSON file (mode 600, written atomically). A corrupt or unreadable file means "nothing granted".
Reads are cached and refreshed when the file's mtime changes, so asking "is this granted" never touches the disk on
the hot path.
"""
import json
import os
import threading
import time

from . import paths, wanted
from .errors import CameraError

_lock = threading.RLock()
_cache: dict = {"path": None, "mtime": None, "data": None}
_listeners: list = []


def _blank() -> dict:
    return {"version": 1, "features": {}, "hard_off": False, "hard_off_by": "", "hard_off_at": None}


def _clean(d) -> dict:
    """Only well-formed entries survive; anything odd is treated as not granted."""
    out = _blank()
    if not isinstance(d, dict):
        return out
    out["hard_off"] = d.get("hard_off") is True
    # Who last flipped the switch and when (an audit trail so a surprise trip can be traced; never read as a decision).
    out["hard_off_by"] = d["hard_off_by"][:40] if isinstance(d.get("hard_off_by"), str) else ""
    out["hard_off_at"] = d["hard_off_at"] if isinstance(d.get("hard_off_at"), (int, float)) else None
    feats = d.get("features")
    if isinstance(feats, dict):
        for fid, e in feats.items():
            if isinstance(fid, str) and isinstance(e, dict):
                out["features"][fid] = {
                    "enabled": e.get("enabled") is True,
                    "cloud_frames": e.get("cloud_frames") is True and e.get("enabled") is True,
                    "cloud_ack": e.get("cloud_ack") if isinstance(e.get("cloud_ack"), (int, float, dict)) else None,
                    "granted_at": e.get("granted_at") if isinstance(e.get("granted_at"), (int, float)) else None,
                }
    return out


def _load() -> dict:
    p = paths.consent_path()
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
            data = _blank()  # corrupt: nothing granted
    c.update(path=p, mtime=mt, data=data)
    return data


def _save(data: dict) -> None:
    p = paths.consent_path()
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


def add_listener(cb) -> None:
    """cb(feature_id_or_None) after any consent change (None = everything changed)."""
    with _lock:
        if cb not in _listeners:
            _listeners.append(cb)


def remove_listener(cb) -> None:
    with _lock:
        if cb in _listeners:
            _listeners.remove(cb)


def _notify(fid) -> None:
    for cb in list(_listeners):
        try:
            cb(fid)
        except Exception:  # noqa: BLE001  (one bad listener must not undo a revoke)
            pass


def _entry(data: dict, fid: str) -> dict:
    return data["features"].setdefault(fid, {"enabled": False, "cloud_frames": False, "cloud_ack": None, "granted_at": None})


def is_granted(feature_id: str) -> bool:
    with _lock:
        return _load()["features"].get(feature_id, {}).get("enabled") is True


def grant(feature_id: str) -> None:
    """The user turned this feature's camera access on (settings toggle or "turn on camera for X")."""
    if not isinstance(feature_id, str) or not feature_id:
        raise CameraError("bad feature id")
    with _lock:
        data = json.loads(json.dumps(_load()))
        e = _entry(data, feature_id)
        e["enabled"], e["granted_at"] = True, time.time()
        _save(data)
    _notify(feature_id)


def revoke(feature_id: str) -> None:
    with _lock:
        data = json.loads(json.dumps(_load()))
        e = _entry(data, feature_id)
        e["enabled"], e["cloud_frames"] = False, False
        _save(data)
    _forget_wanted(feature_id)
    _notify(feature_id)


def _forget_wanted(fid) -> None:
    """A revoked feature must not come back on its own after a restart."""
    try:
        wanted.clear() if fid is None else wanted.remove(fid)
    except OSError:
        pass


def _ack_ok(ack) -> bool:
    if isinstance(ack, dict):
        return bool(str(ack.get("model", "")).strip()) and bool(str(ack.get("host", "")).strip())
    if isinstance(ack, (tuple, list)) and len(ack) == 2:
        return all(str(x).strip() for x in ack)
    return False


def set_cloud(feature_id: str, allowed: bool, ack=None) -> None:
    """Let this feature's frames go to a cloud model. Turning it on needs the notice acknowledged, naming the model
    and the host: ack={"model": ..., "host": ...} or (model, host). Turning it off needs nothing."""
    with _lock:
        data = json.loads(json.dumps(_load()))
        e = _entry(data, feature_id)
        if allowed:
            if not e["enabled"]:
                raise CameraError("no consent")
            if not _ack_ok(ack):
                raise CameraError("cloud notice not acknowledged")
            e["cloud_frames"] = True
            e["cloud_ack"] = {"ts": time.time(), **(ack if isinstance(ack, dict) else {"model": ack[0], "host": ack[1]})}
        else:
            e["cloud_frames"] = False
        _save(data)
    _notify(feature_id)


def cloud_allowed(feature_id: str) -> bool:
    with _lock:
        e = _load()["features"].get(feature_id, {})
        return e.get("enabled") is True and e.get("cloud_frames") is True


def all_features() -> dict:
    """{feature_id: {"enabled", "cloud_frames", "granted_at"}} (a copy; no acknowledgement text)."""
    with _lock:
        return {k: {"enabled": v["enabled"], "cloud_frames": v["cloud_frames"], "granted_at": v["granted_at"]}
                for k, v in _load()["features"].items()}


def forget_all() -> None:
    """Revoke everything and drop every record (the hard-off flag is kept: only the kill switch's clear() resets it)."""
    with _lock:
        data = _blank()
        old = _load()
        data.update(hard_off=old["hard_off"], hard_off_by=old["hard_off_by"], hard_off_at=old["hard_off_at"])
        _save(data)
    _forget_wanted(None)
    _notify(None)


def hard_off() -> bool:
    with _lock:
        return _load()["hard_off"]


def hard_off_info() -> dict:
    with _lock:
        d = _load()
        return {"hard_off": d["hard_off"], "by": d["hard_off_by"], "at": d["hard_off_at"]}


def set_hard_off(flag: bool, by: str = "") -> None:
    """Only camera.kill calls this (a test enforces it), and only for an explicit user action. `by` is kept in the file."""
    with _lock:
        data = json.loads(json.dumps(_load()))
        data["hard_off"] = bool(flag)
        data["hard_off_by"] = str(by or "")[:40]
        data["hard_off_at"] = time.time()
        _save(data)
    _notify(None)


def _reset_cache() -> None:
    with _lock:
        _cache.update(path=None, mtime=None, data=None)
