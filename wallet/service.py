# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""The wallet service: the only process that decrypts. JSON-RPC (one JSON object per line) over a unix socket
(Linux) or loopback TCP (Windows: Python has no AF_UNIX there; the port is in <runtime>/wallet.port), with per-session tokens that map to roles.

Roles and what they may call:
  ui      unlock, create_vault, lock, forget_all, put_item, delete_item, set_settings, plus everything daemon may
  daemon  nimbusd: status, lock, list_hints, authorize_fill, approve_items, revoke_task, audit_tail, audit_append,
          events. It never receives a secret value; authorize_fill returns a one-time nonce.
  host    the Native Messaging host: release_fill only. The value goes back over Native Messaging to the extension.

HONEST LIMIT: the tokens are 0600 files, so any process running as the same user can read them. They stop other
users and accidental clients, not same-user malware (threat T7). Requests are never logged: unlock carries the master
password and release_fill returns a secret."""
from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import struct
import sys
import threading
import time
from collections import deque
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from . import events as wevents
from . import redact
from .audit import AuditLog
from .backends.base import BackendUnavailable, Locked, NotFound, OriginRefused, SecretBuf
from .config import Settings, load_settings, runtime_dir, save_settings, wallet_dir
from .lock import LockManager
from .version import code_version
from .models import FillRole, Handle, InvalidHandle, ItemKind, WalletError

_DEFAULT_ROLE = {ItemKind.LOGIN: FillRole.USERNAME, ItemKind.CARD: FillRole.CC_NUMBER, ItemKind.UPI: FillRole.UPI_ID,
                 ItemKind.ADDR: FillRole.ADDRESS_LINE1}

NONCE_TTL_S = 30.0
MAX_LINE = 1 << 20


class NotApproved(WalletError):
    pass


class BadRequest(WalletError):
    pass


# Said once, in plain words, when "Unlock automatically on this computer" is on but the OS keyring cannot be used.
AUTO_UNLOCK_FIX = ("Nimbus could not keep the wallet unlocked on this computer, because the system keyring is not available "
                   "or is locked. You will unlock the wallet yourself for now. To fix it, "
                   + ("sign in to Windows normally and try again" if sys.platform == "win32"
                      else "install and unlock a keyring (GNOME Keyring or KWallet) and log in to it")
                   + ", then unlock the wallet once more. Or turn the switch off in Settings, Wallet.")

CODE_VERSION = code_version()   # frozen when this process starts: what the daemon compares with the code on disk
RELOCK_RETRY_S = 30.0       # after a failed silent re-unlock, do not ask the keyring again for this long
AUTO_LOCK_REASONS = ('idle', 'suspend', 'screen_lock')   # locks the wallet does by itself; a silent re-unlock may follow
AUTO_UNLOCK_WAIT_S = 3.0   # how long start waits for the silent unlock before saying ready
REVEAL_SHOW_S = 20   # how long Settings > Wallet shows a revealed value before it hides it again
_REVEAL_ROLE = {ItemKind.LOGIN: FillRole.PASSWORD, ItemKind.CARD: FillRole.CC_NUMBER, ItemKind.UPI: FillRole.UPI_ID,
                ItemKind.ADDR: FillRole.ADDRESS_LINE1}

ROLE_METHODS = {
    "host": {"release_fill"},
    "daemon": {"status", "lock", "list_hints", "check_origin", "authorize_fill", "approve_items", "revoke_task", "audit_tail",
               "audit_append", "events", "has_cvv"},
    "ui": {"status", "lock", "list_hints", "check_origin", "authorize_fill", "approve_items", "revoke_task", "audit_tail", "events",
           "unlock", "create_vault", "forget_all", "put_item", "delete_item", "set_settings", "set_binding", "reveal",
           "has_cvv", "authorize_typed_cvv", "drop_nonce"},
}
DAEMON_AUDIT_ACTIONS = {"order_started", "confirm_shown", "confirm_yes", "pay_clicked", "order_placed"}
_ERR_CODES = ((Locked, "locked"), (NotFound, "not_found"), (OriginRefused, "origin_refused"), (NotApproved, "not_approved"),
              (BackendUnavailable, "unavailable"), (InvalidHandle, "bad_request"), (BadRequest, "bad_request"), (ValueError, "bad_request"))


def origin_of(url: Any) -> Optional[str]:
    """scheme://host[:port] of a URL, or None for opaque or unusable ones (about:blank, data:, empty)."""
    if not isinstance(url, str) or not url:
        return None
    try:
        u = urlsplit(url)
        if u.scheme not in ("https", "http") or not u.hostname:
            return None
        port = u.port
    except ValueError:
        return None
    default = 443 if u.scheme == "https" else 80
    return f"{u.scheme}://{u.hostname.lower()}" + (f":{port}" if port and port != default else "")


class WalletService:
    def __init__(self, backend: Any, settings: Optional[Settings] = None, audit: Optional[AuditLog] = None, *,
                 clock: Callable[[], float] = time.monotonic, lock_manager: Optional[LockManager] = None,
                 tokens: Optional[dict[str, str]] = None) -> None:
        self.backend = backend
        self.settings = settings or Settings()
        self.audit = audit or AuditLog()
        self._clock = clock
        self._mu = threading.RLock()
        self._nonces: dict[str, dict] = {}
        self._approved: dict[str, dict[str, float]] = {}   # task -> handle -> expires
        self._events: deque = deque(maxlen=200)
        self._seq = 0
        self.tokens = tokens or {r: secrets.token_urlsafe(32) for r in ROLE_METHODS}
        self.lockman = lock_manager or LockManager(self._auto_lock, self.settings.autolock_s)
        self.lockman.on_lock = self._auto_lock
        self._auto_note: str = ""            # the one-time keyring note, handed out by the first m_status after it is set
        self._auto_note_said = False
        self._manual_lock = False            # the person locked it on purpose: no silent re-unlock until they unlock again
        self._relock_mu = threading.Lock()
        self._relock_after = 0.0
        self.code_version = CODE_VERSION
        wevents.set_failure_audit(lambda ev, why: self.audit.append("event_dropped", reason=f"{ev}.{why}"[:60].lower()))

    # ------------------------------------------------------------ plumbing
    def _event(self, ev: str, data: dict) -> None:
        try:
            clean = wevents.sanitize(ev, {**data, "at": round(time.time(), 1)})
        except Exception as e:  # noqa: BLE001
            self.audit.append("event_dropped", reason=type(e).__name__.lower()[:40])
            return
        with self._mu:
            self._seq += 1
            self._events.append({"seq": self._seq, "ev": ev, "data": clean})

    def role_for(self, token: Any) -> Optional[str]:
        if not isinstance(token, str):
            return None
        found = None
        for role, t in self.tokens.items():   # compare all, no early exit
            if hmac.compare_digest(t.encode(), token.encode()):
                found = role
        return found

    def handle_request(self, req: Any) -> dict:
        """One request in, one response out. Never raises; error text is scrubbed and carries no internals."""
        rid = req.get("id") if isinstance(req, dict) else None
        try:
            if not isinstance(req, dict):
                raise BadRequest("request must be an object")
            role = self.role_for(req.get("token"))
            if role is None:
                return {"id": rid, "ok": False, "error": {"code": "auth", "message": "bad token"}}
            method, params = req.get("method"), req.get("params") or {}
            if method not in ROLE_METHODS[role] or not isinstance(params, dict):
                return {"id": rid, "ok": False, "error": {"code": "forbidden", "message": f"{role} may not call {str(method)[:40]}"}}
            return {"id": rid, "ok": True, "result": getattr(self, "m_" + method)(**params)}
        except TypeError as e:
            return {"id": rid, "ok": False, "error": {"code": "bad_request", "message": "bad parameters"}}
        except Exception as e:  # noqa: BLE001
            code = next((c for cls, c in _ERR_CODES if isinstance(e, cls)), "error")
            msg = redact.scrub_line(str(e))[:200] if code != "error" else "internal error"
            err = {"code": code, "message": msg}
            if isinstance(e, OriginRefused):
                err["reason"] = e.reason
            return {"id": rid, "ok": False, "error": err}

    def _need_unlocked(self) -> None:
        if self.backend.status().get("state") != "unlocked" and not self._silent_reunlock():
            raise Locked("wallet is locked")

    def _silent_reunlock(self) -> bool:
        """A request needs the vault and it is locked (idle lock, suspend, or a keyring that was not ready at start): open it
        from the OS keyring without asking anything, when "Unlock automatically on this computer" is on. Not after a Lock the
        person pressed. The keyring is asked outside the service lock, one request at a time, and not again for a while
        after it said no."""
        if not self.settings.auto_unlock or self._manual_lock:
            return False
        with self._relock_mu:
            if self.backend.status().get("state") == "unlocked":
                return True   # another request got there first
            if self._clock() < self._relock_after:
                return False
            ok = self._try_os_unlock()
            if not ok:
                self._relock_after = self._clock() + RELOCK_RETRY_S
            return ok

    def _auto_lock(self, reason: str) -> None:
        self._lock(reason)

    def _lock(self, reason: str) -> None:
        with self._mu:
            self._manual_lock = reason not in AUTO_LOCK_REASONS
            self.backend.lock()
            self._drop_nonces()
            self._approved.clear()
            self.lockman.disarm()
        self.audit.append("lock", reason=reason)

    def _drop_nonces(self, keep=lambda n: False) -> None:
        """Forget nonces (all, or all but those `keep` says to keep) and wipe any typed value one of them still holds."""
        for k in [k for k, v in self._nonces.items() if not keep(v)]:
            t = self._nonces.pop(k).get("typed")
            if t is not None:
                t.wipe()

    # ------------------------------------------------------------ methods (m_*)
    def m_status(self) -> dict:
        st = self.backend.status()
        return {"backend": st, "locked": st.get("state") != "unlocked", "autolock_s": self.settings.autolock_s,
                "store_cvv": self.settings.store_cvv, "audit_ok": self.audit.verify()[0],
                "auto_unlock_note": self._take_auto_note(), "code_version": self.code_version, "busy": self.busy(),
                "settings": self.settings.to_dict()}   # limits, allow-list and switches for Settings > Wallet (no secrets in here)

    def busy(self) -> bool:
        """A fill or an order is under way (an authorised fill not yet released, or an approved task still live): do not restart."""
        with self._mu:
            now = self._clock()
            return bool(self._nonces) or any(exp > now for t in self._approved.values() for exp in t.values())

    def m_unlock(self, password: Optional[str] = None, mode: str = "password") -> dict:
        try:
            if mode == "os":
                if self.settings.unlock_mode != "os":
                    raise Locked("OS unlock is not enabled in settings")
                self.backend.unlock_with_os()
            else:
                if not isinstance(password, str) or not password:
                    raise BadRequest("password required")
                with SecretBuf(password, "master") as pw:
                    self.backend.unlock(pw)
        except Locked as e:
            self.audit.append("unlock_failed", reason="locked" if "attempts" in str(e) else "auth", mode=mode)
            raise
        self._manual_lock = False
        self.lockman.arm()
        self.audit.append("unlock", mode=mode, outcome="ok")
        if mode != "os":
            self._auto_unlock_enroll()   # first manual unlock: remember the key in the OS keyring
        return {"state": "unlocked"}

    # ------------------------------------------------------------ unlock automatically on this computer
    def _take_auto_note(self) -> str:
        """The keyring note, once: the first status after it is set returns it, later ones return an empty string."""
        with self._mu:
            if self._auto_note and not self._auto_note_said:
                self._auto_note_said = True
                return self._auto_note
            return ""

    def _auto_note_set(self, why: str) -> None:
        with self._mu:
            first = not self._auto_note
            if first:
                self._auto_note = AUTO_UNLOCK_FIX
        if first:
            self.audit.append("auto_unlock", outcome="unavailable", reason=why[:40])

    def _auto_unlock_enroll(self) -> None:
        """Right after an unlocked vault: put the unlock key in the OS keyring (no plain file). Never raises, never logs the key.
        Backends without OS unlock (Bitwarden, 1Password...) are left as they are."""
        if not self.settings.auto_unlock:
            return
        enable = getattr(self.backend, "enable_os_unlock", None)
        if enable is None:
            return
        try:
            if self.backend.status().get("unlock_mode") == "password+os":
                return   # already stored
            enable()
        except Exception as e:  # noqa: BLE001  (keyring missing, locked, refused: fall back to the master password)
            self._auto_note_set(type(e).__name__.lower())
            return
        with self._mu:
            self._auto_note, self._auto_note_said = "", False   # it works again: a later failure may say it again
        self.audit.append("auto_unlock", outcome="stored")

    def auto_unlock_at_start(self) -> bool:
        """Called when the service starts: unlock silently from the keyring. If it cannot, stay locked and say how to fix it
        once. Returns True when the wallet is now unlocked."""
        if not self.settings.auto_unlock:
            return False
        return self._try_os_unlock()

    def _try_os_unlock(self) -> bool:
        try:
            st = self.backend.status()
            if st.get("state") != "locked" or st.get("unlock_mode") != "password+os":
                return False   # nothing stored yet (first run), or not a local vault
            self.backend.unlock_with_os()
        except Exception as e:  # noqa: BLE001
            self._auto_note_set(type(e).__name__.lower())
            return False
        self.lockman.arm()
        self.audit.append("unlock", mode="auto", outcome="ok")
        return True

    def m_create_vault(self, password: str) -> dict:
        if not isinstance(password, str) or len(password) < 10:
            raise BadRequest("master password must be at least 10 characters")
        with SecretBuf(password, "master") as pw:
            self.backend.create(pw)
        self.lockman.arm()
        self.audit.append("unlock", mode="create", outcome="ok")
        self._auto_unlock_enroll()
        return {"state": "unlocked"}

    def m_lock(self) -> dict:
        self._lock("manual")
        return {"state": "locked"}

    def m_forget_all(self, confirm: str = "") -> dict:
        if confirm != "FORGET ALL":
            raise BadRequest('forget_all needs confirm="FORGET ALL"')
        with self._mu:
            self._manual_lock = True
            fa = getattr(self.backend, "forget_all", None)
            fa() if fa else self.backend.lock()
            self._drop_nonces()
            self._approved.clear()
            self.lockman.disarm()
            redact.clear_registry()
        self.audit.append("forget_all", outcome="ok")   # the audit log itself is kept
        return {"state": "uninitialised"}

    def m_list_hints(self) -> list[dict]:
        self._need_unlocked()
        return [self.backend.hint(h).to_dict() for h in self.backend.list_handles()]

    def m_check_origin(self, handle: str, origin: str, frame_origin: str = "", role: str = "") -> dict:
        """Would this item be filled on this page (and, when given, in this frame)? Answers yes or no and a short reason from the
        item's own origin binding; never a value. The release at fill time checks again, this lets the checkout engine stop early."""
        from .backends.base import check_origin as _check
        self._need_unlocked()
        h = Handle.parse(handle)
        binding = self.backend.binding(h)
        probe = FillRole(role) if role else _DEFAULT_ROLE[h.kind]
        for o in (origin, frame_origin):
            if not o:
                continue
            try:
                _check(o, probe, binding)
            except OriginRefused as e:
                return {"ok": False, "reason": e.reason}
        return {"ok": True, "reason": ""}

    def m_approve_items(self, task: str, handles: list) -> dict:
        self._need_unlocked()
        if not isinstance(task, str) or not task or len(task) > 64 or not isinstance(handles, list) or len(handles) > 20:
            raise BadRequest("task and a short list of handles required")
        hs = [Handle.parse(h) for h in handles]
        for h in hs:
            self.backend.hint(h)   # NotFound if it does not exist
        exp = self._clock() + self.settings.approval_ttl_s
        with self._mu:
            self._approved.setdefault(task, {}).update({str(h): exp for h in hs})
        for h in hs:
            self.audit.append("approve", handle=str(h), task=task)
        self.lockman.touch()
        return {"approved": [str(h) for h in hs], "expires_in_s": self.settings.approval_ttl_s}

    def m_revoke_task(self, task: str) -> dict:
        with self._mu:
            self._approved.pop(task, None)
            self._drop_nonces(keep=lambda v: v["task"] != task)
        return {"ok": True}

    def _is_approved(self, task: str, handle: Handle) -> bool:
        exp = self._approved.get(task, {}).get(str(handle))
        return exp is not None and self._clock() < exp

    def m_authorize_fill(self, handle: str, role: str, tab: int, frame: int, task: str) -> dict:
        self._need_unlocked()
        h, r = Handle.parse(handle), FillRole(role)
        if not h.allows(r):
            raise BadRequest(f"{r.value} does not apply to {h}")
        if not isinstance(tab, int) or not isinstance(frame, int) or isinstance(tab, bool) or isinstance(frame, bool):
            raise BadRequest("tab and frame must be integers")
        with self._mu:
            if not self._is_approved(task, h):
                raise NotApproved(f"{h} is not approved for this task")
            self.backend.hint(h)
            now = self._clock()
            self._drop_nonces(keep=lambda v: v["exp"] > now)
            nonce = secrets.token_urlsafe(24)
            self._nonces[nonce] = {"handle": h, "role": r, "tab": tab, "frame": frame, "task": task, "exp": now + NONCE_TTL_S}
        self.lockman.touch()
        return {"nonce": nonce, "expires_in_s": NONCE_TTL_S}

    def m_release_fill(self, nonce: str, origin: str, frame_url: str = "", role: str = "", tab: Optional[int] = None,
                       frame: Optional[int] = None, top_origin: str = "") -> dict:
        """Native host only. The nonce is consumed whatever happens. The reply is the only place a secret leaves.

        top_origin is the origin of the tab's top page. When the filled frame is a different origin (a payment iframe) the
        top page must itself be one of the item's own origins: a payment iframe origin in the binding says "this gateway
        may receive the card", not "any page that embeds this gateway may". Missing top_origin counts as "unknown" and a
        cross-origin fill is then refused."""
        with self._mu:
            n = self._nonces.pop(nonce, None) if isinstance(nonce, str) else None
        if n is None or self._clock() >= n["exp"]:
            if n is not None and n.get("typed") is not None:
                n["typed"].wipe()
            raise NotApproved("unknown, used or expired nonce")
        h, r = n["handle"], n["role"]
        meta = {"handle": str(h), "role": r.value, "origin": origin if isinstance(origin, str) else "", "tab": n["tab"],
                "frame": n["frame"], "task": n["task"]}

        def refuse(reason: str) -> OriginRefused:
            if n.get("typed") is not None:
                n["typed"].wipe()
            self.audit.append("fill_refused", reason=reason, **meta)
            self._event("wallet_refused", {**meta, "reason": reason,
                                           "warning": f"Nimbus refused to fill {h} on {meta['origin'][:60]}: {reason}"})
            return OriginRefused(reason)

        if r.value != role or (tab is not None and tab != n["tab"]) or (frame is not None and frame != n["frame"]):
            raise refuse("request_mismatch")
        if origin_of(frame_url) is None:
            raise refuse("frame_url_unknown")
        if origin_of(frame_url) != origin or not isinstance(origin, str):
            raise refuse("frame_origin_mismatch")
        try:
            self._need_unlocked()
        except Locked:
            raise refuse("locked") from None
        typed = n.get("typed")
        if typed is None and not self._is_approved(n["task"], h):   # a typed value is the user's own act: no approval needed
            raise refuse("not_approved")
        top = top_origin if isinstance(top_origin, str) and top_origin else None
        if top is not None and origin_of(top) != top:
            raise refuse("top_origin_unknown")
        if top is None or top != origin:   # a cross-origin (payment) frame, or a caller that did not say: the top page must be bound
            from .backends.base import check_origin as _check
            try:
                binding = self.backend.binding(h)
            except NotFound:
                self.audit.append("fill_refused", reason="not_stored", **meta)
                raise
            try:
                _check(origin, r, binding)                      # the frame itself first, so its own refusal reason wins
            except OriginRefused as e:
                raise refuse(e.reason) from None
            try:
                _check(top or origin, FillRole.USERNAME, binding)   # non-payment role: payment iframe origins do not count
            except OriginRefused:
                raise refuse("top_origin_mismatch" if top else "top_origin_unknown") from None
        if typed is not None:
            buf = typed
        else:
            try:
                buf = self.backend.get_fill(h, r, origin)
            except OriginRefused as e:
                raise refuse(e.reason) from None
            except NotFound:
                self.audit.append("fill_refused", reason="not_stored", **meta)
                raise
        try:
            value = buf.expose_str()
        finally:
            buf.wipe()
        self.audit.append("fill", outcome="ok", **({"mode": "typed"} if typed is not None else {}), **meta)
        self._event("wallet_fill", {**meta, "outcome": "ok"})
        self.lockman.touch()
        return {"value": value}

    # ------------------------------------------------------------ show a stored value / the card security code
    def _fresh_confirm(self, password: Optional[str], mode: str) -> None:
        """The owner proves it is them again (master password, or the OS keychain when OS unlock is on) before a value is shown.
        Wrong attempts count against the same lockout as unlock."""
        if mode == "os":
            if self.settings.unlock_mode != "os" or not hasattr(self.backend, "verify_os"):
                raise Locked("OS unlock is not enabled in settings")
            self.backend.verify_os()
            return
        verify = getattr(self.backend, "verify_master", None)
        if verify is None:
            raise BackendUnavailable("this wallet backend cannot show values")
        if not isinstance(password, str) or not password:
            raise BadRequest("password required")
        with SecretBuf(password, "master") as pw:
            verify(pw)

    def m_reveal(self, handle: str, role: str = "", password: Optional[str] = None, mode: str = "password") -> dict:
        """Settings > Wallet > Show. UI role only. Needs an unlocked vault AND a fresh master password (or OS confirm). The value
        goes back to the one caller (the daemon relays it to the settings window over a private event, never the log or the
        model) and the audit records only `revealed <handle>`. The window shows it for `show_s` seconds, then hides it."""
        self._need_unlocked()
        h = Handle.parse(handle)
        r = FillRole(role) if role else _REVEAL_ROLE[h.kind]
        if not h.allows(r):
            raise BadRequest(f"{r.value} does not apply to {h}")
        try:
            self._fresh_confirm(password, mode if mode in ("password", "os") else "password")
        except (Locked, BackendUnavailable, BadRequest) as e:
            self.audit.append("reveal_refused", handle=str(h), role=r.value,
                              reason="locked" if isinstance(e, Locked) and "attempts" in str(e) else "auth")
            raise
        reveal = getattr(self.backend, "reveal", None)
        if reveal is None:
            raise BackendUnavailable("this wallet backend cannot show values")
        buf = reveal(h, r)
        try:
            value = buf.expose_str()
        finally:
            buf.wipe()
        self.audit.append("revealed", handle=str(h), role=r.value)
        self.lockman.touch()
        return {"value": value, "handle": str(h), "role": r.value, "show_s": REVEAL_SHOW_S}

    def m_has_cvv(self, handle: str) -> dict:
        """Is a security code stored for this card AND is storing it on? Yes/no only, never the value."""
        self._need_unlocked()
        h = Handle.parse(handle)
        if not h.allows(FillRole.CC_CSC):
            raise BadRequest("only a card has a security code")
        has = getattr(self.backend, "has_field", None)
        return {"stored": bool(self.settings.store_cvv and has is not None and has(h, FillRole.CC_CSC))}

    def m_authorize_typed_cvv(self, handle: str, tab: int, frame: int, task: str, value: str) -> dict:
        """The user typed the card security code into Nimbus' secure field. It is held here (never logged, 30 s at most) as a
        one-time nonce for that tab and frame, and released only to the native host through release_fill, which applies the same
        origin binding as any stored field. Nothing else is accepted: the role is always cc-csc."""
        self._need_unlocked()
        h = Handle.parse(handle)
        if not h.allows(FillRole.CC_CSC):
            raise BadRequest("only a card has a security code")
        if not isinstance(tab, int) or not isinstance(frame, int) or isinstance(tab, bool) or isinstance(frame, bool):
            raise BadRequest("tab and frame must be integers")
        if not isinstance(task, str) or not task or len(task) > 64:
            raise BadRequest("task required")
        if not isinstance(value, str) or not (value.isascii() and value.isdigit() and 3 <= len(value) <= 4):
            raise BadRequest("a CVV is 3 or 4 digits")
        self.backend.hint(h)   # NotFound if the card does not exist
        buf = SecretBuf(value, "cvv")
        with self._mu:
            now = self._clock()
            self._drop_nonces(keep=lambda v: v["exp"] > now)
            nonce = secrets.token_urlsafe(24)
            self._nonces[nonce] = {"handle": h, "role": FillRole.CC_CSC, "tab": tab, "frame": frame, "task": task,
                                   "exp": now + NONCE_TTL_S, "typed": buf}
        self.lockman.touch()
        return {"nonce": nonce, "expires_in_s": NONCE_TTL_S}

    def m_drop_nonce(self, nonce: str) -> dict:
        """The caller will not use this nonce (the page refused the field): forget it and wipe any typed value it holds."""
        with self._mu:
            n = self._nonces.pop(nonce, None) if isinstance(nonce, str) else None
        if n is not None and n.get("typed") is not None:
            n["typed"].wipe()
        return {"ok": True}

    def m_audit_tail(self, n: int = 50) -> list[dict]:
        return self.audit.tail(n)

    def m_audit_append(self, action: str, **fields: Any) -> dict:
        if action not in DAEMON_AUDIT_ACTIONS:
            raise BadRequest("not an auditable shop action")
        e = self.audit.append(action, **{k: v for k, v in fields.items() if k in ("handle", "origin", "outcome", "reason", "task", "cart_hash", "total", "merchant", "order_id", "tab", "frame")})
        return {"seq": e["seq"]}

    def m_events(self, since: int = 0) -> list[dict]:
        with self._mu:
            return [e for e in self._events if e["seq"] > since]

    def m_put_item(self, handle: str, fields: dict, origins: Optional[list] = None, payment_iframe_origins: Optional[list] = None,
                   label: str = "") -> dict:
        from .models import OriginBinding
        self._need_unlocked()
        self.backend.put(Handle.parse(handle), fields, OriginBinding(list(origins or []), list(payment_iframe_origins or [])), label=label)
        self.lockman.touch()
        return {"hint": self.backend.hint(Handle.parse(handle)).text}

    def m_delete_item(self, handle: str) -> dict:
        self._need_unlocked()
        self.backend.delete(Handle.parse(handle))
        return {"ok": True}

    def m_set_binding(self, handle: str, origins: list, payment_iframe_origins: Optional[list] = None) -> dict:
        from .models import OriginBinding
        self._need_unlocked()
        self.backend.set_binding(Handle.parse(handle), OriginBinding(list(origins), list(payment_iframe_origins or [])))
        return {"ok": True}

    def _auto_unlock_forget(self) -> None:
        """The switch was turned off: delete the stored key (and the vault's OS wrap) so nothing can unlock it silently."""
        disable = getattr(self.backend, "disable_os_unlock", None)
        with self._mu:
            self._auto_note, self._auto_note_said = "", False
        if disable is None:
            return
        try:
            disable()
        except Exception as e:  # noqa: BLE001
            self.audit.append("auto_unlock", outcome="forget_failed", reason=type(e).__name__.lower()[:40])
            return
        if self.settings.unlock_mode == "os":
            self.settings.unlock_mode = "password"
            save_settings(self.settings)
        self.audit.append("auto_unlock", outcome="removed")

    def m_set_settings(self, **changes: Any) -> dict:
        merged = {**self.settings.to_dict(), **changes}
        if "autolock_s" in changes:
            merged["autolock_user_set"] = True   # the person chose it: the old-default migration leaves it alone
        new = Settings.from_dict(merged)
        if "autolock_s" in changes and new.autolock_s != changes["autolock_s"]:
            new.autolock_user_set = self.settings.autolock_user_set   # refused value: not a choice
        was_on = self.settings.auto_unlock
        self.settings = new
        self.lockman.set_idle(new.autolock_s)
        save_settings(new)
        if was_on and not new.auto_unlock:
            self._auto_unlock_forget()
        elif new.auto_unlock and not was_on and self.backend.status().get("state") == "unlocked":
            self._auto_unlock_enroll()
        return {"autolock_s": new.autolock_s, "settings": new.to_dict()}


# ---------------------------------------------------------------- transports

def use_tcp() -> bool:
    """Windows has no usable AF_UNIX in Python: the service listens on 127.0.0.1 there (every request still has to carry a
    role token from a 0600-style file in the user's own profile). NIMBUS_WALLET_TCP=1 forces it elsewhere, for tests."""
    return sys.platform == "win32" or not hasattr(socket, "AF_UNIX") or os.environ.get("NIMBUS_WALLET_TCP") == "1"


def _peer_ok(conn: socket.socket) -> bool:
    if conn.family == socket.AF_INET:   # loopback TCP: only this machine can reach it (bound to 127.0.0.1), check anyway
        try:
            return conn.getpeername()[0] == "127.0.0.1"
        except OSError:
            return False
    if not hasattr(socket, "SO_PEERCRED"):
        return True
    try:
        pid, uid, gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        return uid == os.getuid()
    except OSError:
        return False


def _serve_conn(svc: WalletService, conn: socket.socket) -> None:
    with conn:
        if not _peer_ok(conn):
            return
        buf = b""
        conn.settimeout(30)
        try:
            while True:
                while b"\n" not in buf:
                    chunk = conn.recv(65536)
                    if not chunk:
                        return
                    buf += chunk
                    if len(buf) > MAX_LINE:
                        return
                line, buf = buf.split(b"\n", 1)
                try:
                    req = json.loads(line)
                except ValueError:
                    req = None
                resp = svc.handle_request(req)
                conn.sendall(json.dumps(resp).encode() + b"\n")
        except (OSError, socket.timeout):
            return


def socket_path() -> str:
    """The endpoint file: the unix socket, or on Windows the wallet.port file holding the loopback port."""
    return os.path.join(runtime_dir(), "wallet.port" if use_tcp() else "wallet.sock")


def _is_port_file(path: str) -> bool:
    return str(path).endswith(".port")


def serve_unix(svc: WalletService, path: Optional[str] = None) -> "tuple[socket.socket, threading.Thread]":
    path = path or socket_path()
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        srv.bind(path)
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    srv.listen(8)

    def loop() -> None:
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=_serve_conn, args=(svc, c), daemon=True).start()
    t = threading.Thread(target=loop, name="wallet-rpc", daemon=True)
    t.start()
    return srv, t


def serve_tcp(svc: WalletService, path: Optional[str] = None) -> "tuple[socket.socket, threading.Thread]":
    """Loopback TCP transport (Windows). Binds 127.0.0.1 on a free port and writes the port to `path` (wallet.port)."""
    path = path or socket_path()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(str(srv.getsockname()[1]))
    os.replace(tmp, path)

    def loop() -> None:
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=_serve_conn, args=(svc, c), daemon=True).start()
    t = threading.Thread(target=loop, name="wallet-rpc", daemon=True)
    t.start()
    return srv, t


def serve(svc: WalletService, path: Optional[str] = None) -> "tuple[socket.socket, threading.Thread]":
    """The transport for this platform: unix socket, or loopback TCP where there is none."""
    return serve_tcp(svc, path) if use_tcp() or (path and _is_port_file(path)) else serve_unix(svc, path)


def _connect(path: str, timeout: float) -> socket.socket:
    if _is_port_file(path):
        with open(path, "r", encoding="ascii") as f:
            port = int(f.read().strip())
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(("127.0.0.1", port))
        return s
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(path)
    return s


class WalletClient:
    """For nimbusd (role daemon), the UI (ui) and the native host (host)."""

    def __init__(self, token: str, path: Optional[str] = None, timeout: float = 10.0) -> None:
        self.token, self.path, self.timeout = token, path or socket_path(), timeout
        self._n = 0

    def call(self, method: str, **params: Any) -> Any:
        self._n += 1
        req = {"id": self._n, "token": self.token, "method": method, "params": params}
        s = None
        try:
            s = _connect(self.path, self.timeout)
            s.sendall(json.dumps(req).encode() + b"\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        except (OSError, ValueError) as e:   # ValueError: a half-written or stale wallet.port
            raise BackendUnavailable("wallet service unreachable") from e
        finally:
            if s is not None:
                s.close()
        resp = json.loads(data)
        if not resp.get("ok"):
            err = resp.get("error", {})
            raise WalletRPCError(err.get("code", "error"), err.get("message", ""), err.get("reason"))
        return resp["result"]


class WalletRPCError(WalletError):
    def __init__(self, code: str, message: str, reason: Optional[str] = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.reason = code, reason


def write_tokens(svc: WalletService, directory: Optional[str] = None) -> dict[str, str]:
    """Per-session token files (0600), one per role. Returns role -> path."""
    d = directory or runtime_dir()
    out = {}
    for role, tok in svc.tokens.items():
        p = os.path.join(d, f"{role}.token")
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(tok)
        out[role] = p
    return out


def write_pid(directory: Optional[str] = None) -> str:
    p = os.path.join(directory or runtime_dir(), "service.pid")
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(str(os.getpid()))
    return p


def make_backend(settings: Settings) -> Any:
    if settings.backend == "local":
        from .backends.local import LocalVault
        return LocalVault(store_cvv=lambda: load_settings().store_cvv)
    import importlib
    try:
        return importlib.import_module(f"wallet.backends.{settings.backend}").create(settings)
    except (ImportError, AttributeError) as e:
        raise BackendUnavailable(f"backend {settings.backend!r} is not installed") from e


def main(argv: Optional[list] = None) -> int:
    redact.harden_process()
    redact.install_logging_hook()
    redact.install_crash_hooks()
    redact.install_stream_hook()
    settings = load_settings()
    svc = WalletService(make_backend(settings), settings)
    write_tokens(svc)
    write_pid()
    srv, t = serve(svc)
    svc.lockman.start()
    # A locked keyring can pop an unlock prompt and wait for the person; never hold up "ready" (or the status calls) on it.
    au = threading.Thread(target=svc.auto_unlock_at_start, name="wallet-auto-unlock", daemon=True)
    au.start()
    au.join(AUTO_UNLOCK_WAIT_S)
    sys.stdout.write(json.dumps({"ready": True, "socket": socket_path()}) + "\n")
    sys.stdout.flush()
    try:
        t.join()
    except KeyboardInterrupt:
        pass
    svc._lock("shutdown")
    return 0


if __name__ == "__main__":
    sys.exit(main())
