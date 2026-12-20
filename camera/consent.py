"""Per-feature opt-in. Nothing is granted by default and no feature can grant itself.

Cloud frames: when the user enables a cloud-capable feature, cloud frames start ON (nimbus_defaults.CAMERA_CLOUD_VISION),
recorded as cloud_ack {model, host, by: "default"}. Turning cloud off by hand sticks (cloud_user_off). migrate_defaults()
brings features that were enabled before this default existed in line, once per nimbus_defaults.VERSION.

The store is a small JSON file (mode 600, written atomically). A corrupt or unreadable file means "nothing granted".
Reads are cached and refreshed when the file's mtime changes, so asking "is this granted" never touches the disk on
the hot path.
"""
import json
import os
import threading
import time

import nimbus_defaults
from . import paths, wanted
from .errors import CameraError

_lock = threading.RLock()
_cache: dict = {"path": None, "mtime": None, "data": None}
_listeners: list = []


def _blank() -> dict:
    return {"version": 1, "features": {}, "hard_off": False, "hard_off_by": "", "hard_off_at": None, "defaults_version": 0}


def _clean(d) -> dict:
    """Only well-formed entries survive; anything odd is treated as not granted."""
    out = _blank()
    if not isinstance(d, dict):
        return out
    out["hard_off"] = d.get("hard_off") is True
    # Who last flipped the switch and when (an audit trail so a surprise trip can be traced; never read as a decision).
    out["hard_off_by"] = d["hard_off_by"][:40] if isinstance(d.get("hard_off_by"), str) else ""
    out["hard_off_at"] = d["hard_off_at"] if isinstance(d.get("hard_off_at"), (int, float)) else None
    dv = d.get("defaults_version")
    out["defaults_version"] = dv if isinstance(dv, int) and not isinstance(dv, bool) and dv >= 0 else 0
    feats = d.get("features")
    if isinstance(feats, dict):
        for fid, e in feats.items():
            if isinstance(fid, str) and isinstance(e, dict):
                out["features"][fid] = {
                    "enabled": e.get("enabled") is True,
                    "cloud_frames": e.get("cloud_frames") is True and e.get("enabled") is True,
                    "cloud_ack": e.get("cloud_ack") if isinstance(e.get("cloud_ack"), (int, float, dict)) else None,
                    "granted_at": e.get("granted_at") if isinstance(e.get("granted_at"), (int, float)) else None,
                    "cloud_user_off": e.get("cloud_user_off") is True,   # the user turned cloud off by hand: defaults never turn it back on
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
    return data["features"].setdefault(fid, {"enabled": False, "cloud_frames": False, "cloud_ack": None, "granted_at": None,
                                                           "cloud_user_off": False})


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
        fresh = not e["enabled"]
        e["enabled"], e["granted_at"] = True, time.time()
        if fresh and _default_cloud(feature_id, e):
            e["cloud_frames"], e["cloud_ack"] = True, default_ack()
        _save(data)
    _notify(feature_id)


def _default_cloud(fid: str, e: dict) -> bool:
    """Should this feature start with cloud frames on? Only a feature that can use a cloud model, and not one the user
    turned cloud off for by hand."""
    if not nimbus_defaults.CAMERA_CLOUD_VISION or e.get("cloud_user_off"):
        return False
    try:
        from . import features as feat  # noqa: PLC0415
        spec = feat.registry.get(fid)
    except Exception:  # noqa: BLE001
        return False
    return bool(spec is not None and spec.cloud_capable)


def default_ack() -> dict:
    """The acknowledgement recorded when the default (not the user) turned cloud frames on: the model and where it runs."""
    model, host = "unset", "unset"
    try:
        from . import vision  # noqa: PLC0415
        ep = vision.default_endpoints(True)
        if ep is not None:
            model, host = ep.label or ep.model, ep.host
    except Exception:  # noqa: BLE001
        pass
    return {"model": model, "host": host, "by": nimbus_defaults.DEFAULT_ACK_BY}


def migrate_defaults(cloud_capable=None) -> list:
    """Once per nimbus_defaults.VERSION: every feature that is enabled, can use a cloud model, has cloud off and was not
    switched off by the user gets cloud frames on (ack by "default"). Returns the feature ids changed."""
    with _lock:
        data = json.loads(json.dumps(_load()))
        if data["defaults_version"] >= nimbus_defaults.VERSION:
            return []
        changed = []
        if nimbus_defaults.CAMERA_CLOUD_VISION:
            ack = None
            for fid, e in data["features"].items():
                ok = cloud_capable(fid) if cloud_capable else _default_cloud(fid, {})
                if e["enabled"] and not e["cloud_frames"] and not e.get("cloud_user_off") and ok:
                    ack = ack or default_ack()
                    e["cloud_frames"], e["cloud_ack"] = True, dict(ack, ts=time.time())
                    changed.append(fid)
        data["defaults_version"] = nimbus_defaults.VERSION
        _save(data)
    for fid in changed:
        _notify(fid)
    return changed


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
            e["cloud_frames"], e["cloud_user_off"] = True, False
            e["cloud_ack"] = {"ts": time.time(), **(ack if isinstance(ack, dict) else {"model": ack[0], "host": ack[1]})}
        else:
            e["cloud_frames"], e["cloud_user_off"] = False, True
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
        data.update(hard_off=old["hard_off"], hard_off_by=old["hard_off_by"], hard_off_at=old["hard_off_at"],
                    defaults_version=old["defaults_version"])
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
