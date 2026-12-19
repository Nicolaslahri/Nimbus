# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""OS keychain holder for ONE 32-byte wrapping key. Fails closed.

Accepted backends: Secret Service / KWallet / libsecret (Linux), Windows Credential Manager (DPAPI), macOS Keychain.
Refused: keyrings.alt (plaintext or file based), null, fail, and anything unknown. If nothing acceptable exists the
caller must fall back to the master password. HONEST LIMIT: the Secret Service has no per-application access control,
so "OS unlock" means any process running as this user can unlock the vault. It is labelled weaker in the UI."""
from __future__ import annotations

import base64
import os
from typing import Any, Callable, Optional

from .models import WalletError

SERVICE = "nimbus-wallet"
ACCOUNT = "vault-wrapping-key"
_OK_PREFIXES = ("keyring.backends.SecretService", "keyring.backends.libsecret", "keyring.backends.kwallet",
                "keyring.backends.Windows", "keyring.backends.macOS")
_BAD_MARKERS = ("keyrings.alt", "keyring.backends.fail", "keyring.backends.null", "plaintext", "Plaintext", "chainer")


class KeystoreUnavailable(WalletError):
    pass


def is_acceptable_backend(b: Any) -> bool:
    mod = type(b).__module__ or ""
    full = f"{mod}.{type(b).__name__}"
    if any(m in full for m in _BAD_MARKERS):
        return False
    return mod.startswith(_OK_PREFIXES)


def _pick_system_backend() -> Any:
    try:
        import keyring
        import keyring.backend
    except ImportError as e:
        raise KeystoreUnavailable("the keyring package is not installed") from e
    cur = keyring.get_keyring()
    if is_acceptable_backend(cur):
        return cur
    # ChainerBackend: look through the real backends for an acceptable one.
    for b in getattr(cur, "backends", []) or []:
        if is_acceptable_backend(b):
            return b
    raise KeystoreUnavailable("no secure OS keychain (Secret Service/KWallet/Windows Credential Manager) is available")


class Keystore:
    def __init__(self, backend: Any = None, acceptable: Callable[[Any], bool] = is_acceptable_backend) -> None:
        self._backend = backend
        self._acceptable = acceptable

    def _b(self) -> Any:
        if self._backend is None:
            self._backend = _pick_system_backend()
        if not self._acceptable(self._backend):
            raise KeystoreUnavailable("refusing insecure keyring backend: " + type(self._backend).__name__)
        return self._backend

    def available(self) -> bool:
        try:
            self._b()
            return True
        except KeystoreUnavailable:
            return False

    def get(self) -> Optional[bytes]:
        try:
            v = self._b().get_password(SERVICE, ACCOUNT)
        except KeystoreUnavailable:
            raise
        except Exception as e:  # noqa: BLE001
            raise KeystoreUnavailable("keychain read failed: " + type(e).__name__) from None
        if not v:
            return None
        key = base64.b64decode(v)
        if len(key) != 32:
            raise KeystoreUnavailable("stored wrapping key has the wrong size")
        return key

    def create(self) -> bytes:
        key = os.urandom(32)
        try:
            self._b().set_password(SERVICE, ACCOUNT, base64.b64encode(key).decode())
        except KeystoreUnavailable:
            raise
        except Exception as e:  # noqa: BLE001
            raise KeystoreUnavailable("keychain write failed: " + type(e).__name__) from None
        return key

    def delete(self) -> None:
        try:
            self._b().delete_password(SERVICE, ACCOUNT)
        except KeystoreUnavailable:
            raise
        except Exception:  # noqa: BLE001  already gone
            pass
