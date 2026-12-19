# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Backend interface, SecretBuf and the shared origin gate."""
from __future__ import annotations

import re
import threading
from typing import Any, Mapping, Optional, Protocol, runtime_checkable
from urllib.parse import urlsplit

from .. import redact
from ..models import FillRole, Handle, MaskedHint, OriginBinding, PAYMENT_ROLES, WalletError


class Locked(WalletError):
    pass


class AuthFailed(Locked):
    """Wrong master password (or OS key, token or API key)."""


class NotFound(WalletError):
    pass


class OriginRefused(WalletError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class BackendUnavailable(WalletError):
    pass


class SecretBuf:
    """A secret value in a bytearray. repr/str never show content; it cannot be JSON-serialised or pickled.

    Created values are registered with the redactor (as their kind) and unregistered on wipe(). expose() hands out
    a bytes copy for the one caller that must write the value to the Native Messaging channel; that copy is the
    caller's to drop. Python cannot guarantee zeroing of copies the interpreter makes; wipe() zeroes our bytearray."""

    __slots__ = ("_b", "_tok", "_lock", "kind")
    __nimbus_secret__ = True

    def __init__(self, data: "str | bytes | bytearray | SecretBuf", kind: str = "secret", *, register: bool = True) -> None:
        if isinstance(data, SecretBuf):
            if data._b is None:
                raise ValueError("secret was wiped")
            data = data._b
        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        self._b: Optional[bytearray] = bytearray(raw)
        self.kind = kind
        self._lock = threading.Lock()
        self._tok = redact.register(self._b, kind) if register else 0

    def expose(self) -> bytes:
        with self._lock:
            if self._b is None:
                raise ValueError("secret was wiped")
            return bytes(self._b)

    def expose_str(self) -> str:
        return self.expose().decode("utf-8")

    def wipe(self) -> None:
        with self._lock:
            if self._b is not None:
                for i in range(len(self._b)):
                    self._b[i] = 0
                self._b = None
            tok, self._tok = self._tok, 0
        redact.unregister(tok)

    @property
    def wiped(self) -> bool:
        return self._b is None

    def __len__(self) -> int:
        return 0 if self._b is None else len(self._b)

    def __repr__(self) -> str:
        return f"SecretBuf(<{self.kind}, {len(self)} bytes>)" if self._b is not None else "SecretBuf(<wiped>)"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return repr(self)

    def __eq__(self, other: object) -> bool:
        import hmac
        return isinstance(other, SecretBuf) and self._b is not None and other._b is not None and hmac.compare_digest(bytes(self._b), bytes(other._b))

    __hash__ = None  # type: ignore[assignment]

    def __reduce__(self) -> Any:
        raise TypeError("SecretBuf cannot be pickled or serialised")

    def __copy__(self) -> Any:
        raise TypeError("SecretBuf cannot be copied; create a new one")

    __deepcopy__ = lambda self, memo: self.__copy__()  # noqa: E731

    def __enter__(self) -> "SecretBuf":
        return self

    def __exit__(self, *a: Any) -> None:
        self.wipe()

    def __del__(self) -> None:
        try:
            self.wipe()
        except Exception:  # noqa: BLE001
            pass


@runtime_checkable
class Backend(Protocol):
    name: str

    def status(self) -> dict: ...
    def unlock(self, secret: SecretBuf) -> None: ...
    def lock(self) -> None: ...
    def list_handles(self) -> list[Handle]: ...
    def hint(self, handle: Handle) -> MaskedHint: ...
    def binding(self, handle: Handle) -> OriginBinding: ...
    def get_fill(self, handle: Handle, role: FillRole, origin: str) -> SecretBuf: ...
    def put(self, handle: Handle, fields: Mapping[str, "str | bytes | SecretBuf"], binding: OriginBinding, *,
            label: str = "") -> None: ...
    def delete(self, handle: Handle) -> None: ...


# ---------------------------------------------------------------- origin gate shared by every backend

_STRICT = re.compile(r"^https://[a-z0-9.-]+(:\d{1,5})?$")


def _norm_origin(origin: str) -> Optional[str]:
    """Lowercase https origin without default port, or None if it is not a plain https origin."""
    if not isinstance(origin, str) or origin != origin.strip() or len(origin) > 255:
        return None
    try:
        u = urlsplit(origin)
        host, port = u.hostname, u.port
    except ValueError:
        return None
    if u.scheme != "https" or not host or u.username or u.password or u.path not in ("", "/") or u.query or u.fragment:
        return None
    if not host.isascii() or host.endswith("."):
        return None
    out = f"https://{host}" + (f":{port}" if port and port != 443 else "")
    return out if _STRICT.match(out) else None


def _strict_verdict(origin: str, binding: OriginBinding) -> "tuple[bool, str]":
    o = _norm_origin(origin)
    if o is None:
        return False, "not_https_origin"
    labels = (urlsplit(o).hostname or "").split(".")
    if any(l.startswith("xn--") for l in labels):
        return False, "punycode"
    return (True, "ok") if o in binding.origins else (False, "origin_mismatch")


def check_origin(origin: str, role: "FillRole | str", binding: OriginBinding) -> None:
    """Raise OriginRefused unless origin may receive this role for this binding.

    Uses wallet.origin.origin_matches (PSL, homograph and skeleton checks) when that module is present; otherwise a
    stricter built-in fallback (https, exact string match against the listed origins, no punycode) is used, so the
    absence of the module can only refuse more, never less. Logins and addresses are never released to payment
    iframe origins; only payment roles may use payment_iframe_origins."""
    role = FillRole(role)
    eff = binding if role in PAYMENT_ROLES else OriginBinding(list(binding.origins), [])
    try:
        from .. import origin as _o  # owned by the origin part
        verdict = _o.origin_matches(origin, eff)
        ok, reason = bool(verdict.ok), str(getattr(verdict, "reason", "") or "refused")
    except ImportError:
        ok, reason = _strict_verdict(origin, OriginBinding(list(eff.origins) + list(eff.payment_iframe_origins), []))
    if not ok:
        raise OriginRefused(reason)
