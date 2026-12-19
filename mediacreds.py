"""Where the media integrations keep their secrets (Spotify tokens, Jellyfin and Plex keys).

One JSON file in the Nimbus config folder (~/.config/nimbus on Linux, %APPDATA%\\nimbus on Windows, ~/Library/... is not
used: macOS follows the Linux layout). It is created with mode 600 and rewritten atomically, so a crash never leaves a
half-written or world-readable file. Nothing here is ever printed or logged; `describe()` gives a redacted view.
Environment variables (NIMBUS_<SERVICE>_<FIELD>) override the file, for people who keep secrets elsewhere.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading

WIN = sys.platform.startswith("win")
HOME = os.path.expanduser("~")
_lock = threading.Lock()


def config_dir() -> str:
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")


def path() -> str:
    return os.path.join(config_dir(), "media-credentials.json")


def _read() -> dict:
    try:
        with open(path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def get(service: str) -> dict:
    """The saved fields for one service, with NIMBUS_<SERVICE>_<FIELD> environment overrides on top."""
    out = dict(_read().get(service) or {})
    prefix = f"NIMBUS_{service.upper()}_"
    for k, v in os.environ.items():
        if k.startswith(prefix) and v:
            out[k[len(prefix):].lower()] = v
    return out


def _write(data: dict) -> None:
    d = config_dir()
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".media-", dir=d)  # mkstemp creates the file with mode 600 already
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        if not WIN:
            os.chmod(tmp, 0o600)
        os.replace(tmp, path())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save(service: str, fields: dict) -> None:
    """Merge fields into a service's entry (None removes a field)."""
    with _lock:
        data = _read()
        cur = dict(data.get(service) or {})
        for k, v in fields.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        data[service] = cur
        _write(data)


def forget(service: str) -> None:
    with _lock:
        data = _read()
        if data.pop(service, None) is not None:
            _write(data)


SECRET_WORDS = ("token", "secret", "key", "password")


def describe(service: str) -> dict:
    """The entry with secrets replaced by 'set', safe to show or log."""
    return {k: ("set" if any(w in k for w in SECRET_WORDS) else v) for k, v in get(service).items()}


def app_config() -> dict:
    """Nimbus's own config.json (read-only; holds the Spotify client id and optional service URLs)."""
    try:
        with open(os.path.join(config_dir(), "config.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}
