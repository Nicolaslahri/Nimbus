"""Browser-bridge authentication: a per-install shared secret plus the pinned extension ID.

The secret lives in the config dir (bridge-secret, owner-only) and is copied into the extension folder as
nimbus-secret.json, which the extension reads at start-up. It is never logged or sent over the wire except in the
extension's first websocket message to 127.0.0.1."""
from __future__ import annotations

import hmac
import json
import os
import secrets

import win_store

# The ID the manifest "key" gives the extension in Chrome, Edge and Brave (same on every install).
EXTENSION_IDS = ("bhjlghlkobpfejpldpkjjmafgkfhnejn",)
SECRET_FILE = "nimbus-secret.json"
EXT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "extension")


def secret_path() -> str:
    return os.path.join(win_store.config_dir(), "bridge-secret")


def load_secret() -> str:
    """The install's secret, created on first use."""
    p = secret_path()
    try:
        with open(p, encoding="utf-8") as f:
            s = f.read().strip()
        if len(s) >= 32:
            return s
    except OSError:
        pass
    s = secrets.token_urlsafe(32)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(s)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return s


def provision(ext_dir: str | None = None, secret: str | None = None) -> bool:
    """Hand the secret to the extension (a file in its folder). True when the file is now current."""
    d = ext_dir or EXT_DIR
    secret = secret or load_secret()
    p = os.path.join(d, SECRET_FILE)
    body = json.dumps({"token": secret})
    try:
        with open(p, encoding="utf-8") as f:
            if f.read() == body:
                return True
    except OSError:
        pass
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        return True
    except OSError:
        return False


def origin_ok(origin: str) -> bool:
    return origin.startswith("chrome-extension://") and origin[len("chrome-extension://"):] in EXTENSION_IDS


def token_ok(msg, secret: str) -> bool:
    """Is msg the extension's hello with the right secret? (constant-time compare)"""
    if not isinstance(msg, dict) or msg.get("hello") != "nimbus-hands":
        return False
    t = msg.get("token")
    return isinstance(t, str) and hmac.compare_digest(t.encode(), secret.encode())
