# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Wallet paths and user settings. Settings hold no secrets. Invalid values fall back to the safe default."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from typing import Any


def wallet_dir(create: bool = True) -> str:
    env = os.environ.get("NIMBUS_WALLET_DIR")
    if env:
        d = env
    elif sys.platform == "win32":
        d = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "nimbus", "wallet")
    else:
        d = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "nimbus", "wallet")
    if create:
        os.makedirs(d, mode=0o700, exist_ok=True)
        if sys.platform != "win32":
            os.chmod(d, 0o700)
    return d


def runtime_dir() -> str:
    """Where the service socket and session tokens live (0700)."""
    base = os.environ.get("NIMBUS_WALLET_RUNTIME")
    if not base:
        base = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), f"nimbus-wallet-{os.getuid()}") \
            if hasattr(os, "getuid") else os.path.join(wallet_dir(), "run")
    os.makedirs(base, mode=0o700, exist_ok=True)
    if sys.platform != "win32":
        os.chmod(base, 0o700)
    return base


AUTOLOCK_MIN_S, AUTOLOCK_MAX_S = 15, 86400
AUTOLOCK_OFF = 0                      # idle lock off: the wallet never locks by itself because nobody touched it
OLD_AUTOLOCK_DEFAULTS = (60, 300)     # what older installs started with (300 in code, 60 in the owner's file); not a choice


@dataclass
class Settings:
    backend: str = "local"                 # local | bitwarden | keepassxc | onepassword
    autolock_s: int = AUTOLOCK_OFF         # idle seconds before the wallet locks; 0 = never (the default, Settings > Wallet can set one)
    autolock_user_set: bool = False        # True once the person chose a value in Settings; an old default is migrated, a choice never
    unlock_mode: str = "password"          # password | os  (os = weaker: any process as this user can unlock)
    store_cvv: bool = False                # CVV is stored only if the user turns this on, labelled
    per_order_limit: float = 1000.0        # rupees
    per_day_limit: float = 3000.0
    merchant_allowlist: list = field(default_factory=list)
    remote_pay_yes: bool = False           # a phone "yes" for Pay is off by default
    approval_ttl_s: int = 900
    auto_unlock: bool = True               # "Unlock automatically on this computer": after one manual unlock the key goes in the OS keyring

    @classmethod
    def from_dict(cls, d: Any) -> "Settings":
        s = cls()
        if not isinstance(d, dict):
            return s

        def num(k: str, lo: float, hi: float) -> None:
            v = d.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi:
                setattr(s, k, type(getattr(s, k))(v))

        num("autolock_s", AUTOLOCK_MIN_S, AUTOLOCK_MAX_S)
        v = d.get("autolock_s")
        if v == AUTOLOCK_OFF and isinstance(v, int) and not isinstance(v, bool):
            s.autolock_s = AUTOLOCK_OFF
        num("per_order_limit", 0, 10_000_000)
        num("per_day_limit", 0, 100_000_000)
        num("approval_ttl_s", 30, 86400)
        if d.get("backend") in ("local", "bitwarden", "keepassxc", "onepassword"):
            s.backend = d["backend"]
        if d.get("unlock_mode") in ("password", "os"):
            s.unlock_mode = d["unlock_mode"]
        for k in ("store_cvv", "remote_pay_yes", "auto_unlock", "autolock_user_set"):
            if isinstance(d.get(k), bool):
                setattr(s, k, d[k])
        al = d.get("merchant_allowlist")
        if isinstance(al, list):
            s.merchant_allowlist = [x for x in al if isinstance(x, str) and x.startswith("https://") and len(x) < 255]
        if s.autolock_s in OLD_AUTOLOCK_DEFAULTS and not s.autolock_user_set:
            s.autolock_s = AUTOLOCK_OFF   # no record that the person picked it: it is the old default, which locked every minute
        return s

    def to_dict(self) -> dict:
        return asdict(self)


def load_settings(path: "str | None" = None) -> Settings:
    path = path or os.path.join(wallet_dir(), "settings.json")
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return Settings()
    s = Settings.from_dict(raw)
    if isinstance(raw, dict) and raw.get("autolock_s") != s.autolock_s and s.autolock_s == AUTOLOCK_OFF:
        try:
            save_settings(s, path)   # migrate once on disk, so the old 60 s does not come back
        except OSError:
            pass
    return s


def save_settings(s: Settings, path: "str | None" = None) -> None:
    path = path or os.path.join(wallet_dir(), "settings.json")
    atomic_write(path, json.dumps(s.to_dict(), indent=2).encode())


def atomic_write(path: str, data: bytes, mode: int = 0o600) -> None:
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), mode) if hasattr(os, "fchmod") else None
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
