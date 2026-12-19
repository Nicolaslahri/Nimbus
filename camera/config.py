"""Non-consent options from ~/.config/nimbus/camera.json. A missing or broken file means the defaults.

No option here can switch a feature on: that only happens through camera.consent, by the user.
"""
import json

from . import paths

DEFAULTS = {"device": None, "width": 640, "height": 480, "max_fps": 15, "ttl_s": 2.0, "hotkey": None}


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
            elif k in ("device", "hotkey") and isinstance(v, str) and v:
                cfg[k] = v
    cfg["max_fps"] = min(cfg["max_fps"], 15)
    return cfg
