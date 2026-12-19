# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Common behaviour of the adapters that sit on an external password manager.

Everything that decides WHETHER a secret may leave (lock state, handle lookup, role-vs-kind check, origin gate, CVV
rule, throttle) lives here once, so the three adapters cannot drift. A subclass only knows how to talk to its CLI:

    _do_unlock(secret), _do_lock(), _load_index() -> list[Entry], _fetch(entry, role) -> str|bytes|None,
    _put(...), _delete(...), _set_binding(...)

The model never sees anything but Handle and MaskedHint; those come from the Entry list."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlsplit

from ..models import FillRole, Handle, MaskedHint, OriginBinding, ROLES_BY_KIND
from ._cli import Throttle, split_origins
from .base import (AuthFailed, BackendUnavailable, Locked, NotFound, SecretBuf, _norm_origin, check_origin)
from .local import _ALLOWED, _ROLE_FIELD, LocalVault, _clean_label, _make_hint

HANDLE_FIELD = "nimbus:handle"
ORIGINS_FIELD = "nimbus:origins"
PAYMENT_ORIGINS_FIELD = "nimbus:payment_origins"
UPI_FIELD = "nimbus:upi_id"
# Address and card extras for managers whose native item types do not carry them (KeePassXC, 1Password notes).
ADDR_FIELDS = {"line1": "nimbus:addr_line1", "line2": "nimbus:addr_line2", "city": "nimbus:addr_city",
               "state": "nimbus:addr_state", "postal": "nimbus:addr_postal", "phone": "nimbus:addr_phone",
               "name": "nimbus:addr_name"}
CARD_FIELDS = {"number": "nimbus:card_number", "exp": "nimbus:card_exp", "name": "nimbus:card_name",
               "cvv": "nimbus:card_cvv"}


@dataclass
class Entry:
    handle: Handle
    ref: str                       # backend-specific item id or path (not secret)
    label: str
    hint: str
    binding: OriginBinding
    extra: dict = field(default_factory=dict)


def origins_from_urls(urls: "list[str]") -> list:
    """Exact https origins of a list of URLs (login item URIs). No subdomain wildcards, no http."""
    out: list = []
    for u in urls:
        try:
            p = urlsplit(u.strip())
            host, port = (p.hostname or ""), p.port
        except ValueError:
            continue
        if p.scheme != "https" or not host or not host.isascii():
            continue
        o = _norm_origin(f"https://{host}" + (f":{port}" if port and port != 443 else ""))
        if o and o not in out:
            out.append(o)
    return out


def build_binding(origins_text: Optional[str], payment_text: Optional[str], urls: "list[str]") -> OriginBinding:
    """Binding from explicit nimbus:origins when present, else (logins only, caller's choice) from the item's URLs.
    Invalid entries are dropped, so a typo can only make an item less usable, never more."""
    explicit = [o for o in (_norm_origin(x) for x in split_origins(origins_text or "")) if o]
    origins = explicit if origins_text and origins_text.strip() else origins_from_urls(urls)
    pay = [o for o in (_norm_origin(x) for x in split_origins(payment_text or "")) if o]
    return OriginBinding(origins, pay)


def make_entry(handle: Handle, ref: str, label: str, fields: Mapping[str, str], binding: OriginBinding,
               extra: Optional[dict] = None) -> Optional[Entry]:
    """Entry with its masked hint, or None if the item lacks what a hint needs (it is then not offered)."""
    try:
        label = _clean_label(label)
        return Entry(handle, ref, label, _make_hint(handle, dict(fields), label), binding, extra or {})
    except (KeyError, IndexError, ValueError):
        return None


class ExternalBackend:
    """Base for bitwarden / keepassxc / onepassword."""

    name = "external"
    read_only = False

    def __init__(self, *, store_cvv: "bool | Callable[[], bool]" = False,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self._store_cvv = store_cvv if callable(store_cvv) else (lambda: store_cvv)
        self._mono = monotonic
        self._mu = threading.RLock()
        self._throttle = Throttle(monotonic)
        self._unlocked = False
        self._index: dict[str, Entry] = {}
        self._ambiguous = 0

    # --- subclass hooks
    def _do_unlock(self, secret: SecretBuf) -> None:
        raise NotImplementedError

    def _do_lock(self) -> None:
        pass

    def _load_index(self) -> "list[Entry]":
        raise NotImplementedError

    def _fetch(self, entry: Entry, role: FillRole) -> "str | bytes | None":
        raise NotImplementedError

    def _put(self, handle: Handle, fields: dict, binding: OriginBinding, label: str,
             existing: Optional[Entry]) -> None:
        raise BackendUnavailable("this backend is read-only; add the item in the password manager itself")

    def _delete(self, entry: Entry) -> None:
        raise BackendUnavailable("this backend is read-only; delete the item in the password manager itself")

    def _set_binding(self, entry: Entry, binding: OriginBinding) -> None:
        raise BackendUnavailable("this backend is read-only; edit the item in the password manager itself")

    def _extra_status(self) -> dict:
        return {}

    # --- lifecycle
    def status(self) -> dict:
        with self._mu:
            st = {"name": self.name, "state": "unlocked" if self._unlocked else "locked",
                  "unlock_mode": "password", "items": len(self._index) if self._unlocked else None, "note": ""}
            if self._unlocked and self._ambiguous:
                st["ambiguous_handles"] = self._ambiguous
            st.update(self._extra_status())
            return st

    def create(self, master: SecretBuf, **kw: Any) -> None:
        raise BackendUnavailable(f"create the vault in {self.name} itself; Nimbus only uses an existing one")

    def unlock(self, secret: SecretBuf) -> None:
        with self._mu:
            self._throttle.check()
            try:
                self._do_unlock(secret)
                self._refresh()
            except AuthFailed:
                self._throttle.failed()
                self._reset()
                raise
            except BaseException:
                self._reset()
                raise
            self._throttle.ok()

    def unlock_with_os(self) -> None:
        raise Locked(f"OS unlock is not available for {self.name}")

    def lock(self) -> None:
        with self._mu:
            try:
                self._do_lock()
            finally:
                self._reset()

    def forget_all(self) -> None:
        """Forget everything Nimbus holds for this backend. Never touches the user's password manager data."""
        self.lock()

    def _reset(self) -> None:
        self._unlocked = False
        self._index = {}
        self._ambiguous = 0

    def _refresh(self) -> None:
        entries = self._load_index()
        seen: dict[str, Optional[Entry]] = {}
        amb: set = set()
        for e in entries:
            k = str(e.handle)
            if k in seen:
                amb.add(k)
                seen[k] = None            # two items claim one handle: neither is offered (fail closed)
            else:
                seen[k] = e
        self._index = {k: e for k, e in seen.items() if e is not None}
        self._ambiguous = len(amb)
        self._unlocked = True

    # --- reads
    def _need(self) -> None:
        if not self._unlocked:
            raise Locked("wallet is locked")

    def list_handles(self) -> "list[Handle]":
        with self._mu:
            self._need()
            return sorted((e.handle for e in self._index.values()), key=str)

    def _entry(self, handle: "Handle | str") -> Entry:
        h = Handle.parse(handle)
        self._need()
        try:
            return self._index[str(h)]
        except KeyError:
            raise NotFound("no such item: " + str(h)) from None

    def hint(self, handle: Handle) -> MaskedHint:
        with self._mu:
            e = self._entry(handle)
            return MaskedHint(e.handle, e.hint)

    def binding(self, handle: Handle) -> OriginBinding:
        with self._mu:
            return self._entry(handle).binding

    def get_fill(self, handle: Handle, role: FillRole, origin: str) -> SecretBuf:
        with self._mu:
            e = self._entry(handle)                              # Locked / NotFound first
            role = FillRole(role)
            if role not in ROLES_BY_KIND[e.handle.kind]:
                raise NotFound(f"{role.value} does not apply to {e.handle}")
            check_origin(origin, role, e.binding)               # OriginRefused; nothing fetched yet
            if role is FillRole.CC_CSC and not self._store_cvv():
                raise NotFound("cvv_not_stored")                  # the rule holds even if the manager has a CVV
            v = self._fetch(e, role)
            if v is None or len(v) == 0:
                raise NotFound("cvv_not_stored" if role is FillRole.CC_CSC else f"{role.value} is not stored for {e.handle}")
            return SecretBuf(v, f"{e.handle.kind.value}.{_ROLE_FIELD[role]}")

    # --- writes
    def put(self, handle: Handle, fields: Mapping[str, "str | bytes | SecretBuf"], binding: OriginBinding, *,
            label: str = "") -> None:
        h = Handle.parse(handle)
        bufs: list = []
        try:
            clean: dict = {}
            for k, v in fields.items():
                if k not in _ALLOWED[h.kind]:
                    raise ValueError(f"field {k!r} is not valid for {h.kind.value} items")
                if k == "cvv" and not self._store_cvv():
                    from .local import CvvNotAllowed
                    raise CvvNotAllowed("storing CVV is off; enable the labelled option to store it (not recommended)")
                b = SecretBuf(v, f"{h.kind.value}.{k}")
                bufs.append(b)
                clean[k] = b.expose_str().strip()
            LocalVault._validate(h, clean)
            with self._mu:
                self._need()
                existing = self._index.get(str(h))
                self._put(h, clean, binding, _clean_label(label), existing)
                self._refresh()
        finally:
            for b in bufs:
                b.wipe()

    def delete(self, handle: Handle) -> None:
        with self._mu:
            e = self._entry(handle)
            self._delete(e)
            self._refresh()

    def set_binding(self, handle: Handle, binding: OriginBinding) -> None:
        with self._mu:
            e = self._entry(handle)
            self._set_binding(e, binding)
            self._refresh()
