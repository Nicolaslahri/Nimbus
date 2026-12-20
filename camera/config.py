"""Non-consent options from ~/.config/nimbus/camera.json. A missing or broken file means the defaults.

No option here can switch a feature on: that only happens through camera.consent, by the user.
"""
import json
import os

from . import paths

DEFAULTS = {"device": None, "width": 640, "height": 480, "max_fps": 15, "ttl_s": 2.0, "hotkey": None, "ledger_persist": False,
            "device_auto": None,
            "posture_gap_min": 30, "posture_persist_min": 3, "posture_eye_min": 20, "posture_eye_on": True}   # device_auto: the Windows camera that last returned a picture (set by camera.devices, not by the user)


def load() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(paths.config_path(), encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return cfg
    if isinstance(raw, dict):
        for k, default in DEFAULTS.items():
            v = raw.get(k)
            if k in ("width", "height", "max_fps") and isinstance(v, int) and not isinstance(v, bool) and v > 0:
                cfg[k] = v
            elif k == "ttl_s" and isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= 10:
                cfg[k] = float(v)
            elif k in ("posture_gap_min", "posture_persist_min", "posture_eye_min") and isinstance(v, (int, float)) \
                    and not isinstance(v, bool):
                cfg[k] = v   # validated (range, whole minutes) by camera.features.posture_coach.get_settings
            elif k in ("ledger_persist", "posture_eye_on") and isinstance(v, bool):
                cfg[k] = v
            elif k in ("device", "hotkey", "device_auto") and isinstance(v, str) and v:
                cfg[k] = v
    cfg["max_fps"] = min(cfg["max_fps"], 15)
    return cfg


def set_option(key: str, value) -> None:
    """Write one option to camera.json (mode 600), keeping the others. Only options in DEFAULTS are accepted."""
    if key not in DEFAULTS:
        raise KeyError(key)
    p = paths.config_path()
    try:
        with open(p, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    raw[key] = value
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = f"{p}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(raw, f, indent=1)
    os.replace(tmp, p)
