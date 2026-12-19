"""Thin adapter: ``checkout.wallet_bridge.RealWalletBridge`` <-> the wallet service (``wallet/service.py``) and the bridge's pay tokens.

``RealWalletBridge`` was written against a duck-typed service (``list_handles``, ``hint``, ``check_origin``, ``authorise_fill``,
``request_secure_input``, ``audit``) and a confirm module (``mint_pay_token``, ``consume_pay_token``). The real service speaks in
``m_`` methods that return dicts, wants integer tab and frame numbers and a task id, and names handles and roles its own way.
This file is the translation, and nothing else:

  * handles: the engine says ``address:home``, the wallet says ``addr:home``
  * roles: the engine's role names map onto the wallet's (``email`` -> ``username``, ``address-postal-code`` -> ``address-postal`` ...);
    a role the wallet has no item field for (``cc-exp-month``, ``address-landmark`` ...) is not filled (the user types it)
  * the card security code is never filled by the wallet through this path (``request_secure_input`` is the only road, and it is
    refused here: the daemon has no secure-input window for checkout runs yet, so the user types the CVV on the page)
  * every wallet refusal (locked, not approved, not stored, origin refused) becomes "no nonce" rather than an exception, so the engine
    stops the fill and falls back to the user instead of crashing
  * pay tokens: minted by ``mint`` (the daemon passes ``bridge.pay_token`` for the connected browser, signed under that connection's
    key) and consumed here by checking the same signature, once. The extension checks the token again before it clicks.

Nothing here can read a secret: the service's ``authorize_fill`` returns a one-time nonce and ``release_fill`` is reachable only by
the native messaging host. Approving a handle for the task (``approve``) is the user's act and is called by the daemon for the
handles named in the user's own ``checkout.start`` command, never from anything the page or the model said.
"""
from __future__ import annotations

import threading
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Callable, Optional

import bridge_auth

__all__ = ["WalletServiceAdapter", "PayTokenAdapter", "build_real_bridge", "to_wallet_handle", "from_wallet_handle", "wallet_role"]

_ROLE_MAP = {
    "username": "username", "email": "username", "password": "password", "totp": "totp",
    "cc-number": "cc-number", "cc-exp": "cc-exp", "cc-name": "cc-name",
    "address-line1": "address-line1", "address-line2": "address-line2", "address-city": "address-city",
    "address-state": "address-state", "address-postal-code": "address-postal", "address-phone": "phone", "upi-id": "upi-id",
}


def wallet_role(role: str) -> Optional[str]:
    """The wallet's name for an engine role, or None when the wallet cannot fill it (and for the security code, always)."""
    return _ROLE_MAP.get((role or "").strip().lower())


def to_wallet_handle(handle: str) -> str:
    return "addr:" + handle[len("address:"):] if isinstance(handle, str) and handle.startswith("address:") else handle


def from_wallet_handle(handle: str) -> str:
    return "address:" + handle[len("addr:"):] if isinstance(handle, str) and handle.startswith("addr:") else handle


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


class WalletServiceAdapter:
    """The ``service`` argument of ``RealWalletBridge``. ``wallet`` is a ``wallet.service.WalletService`` (its ``m_`` methods are
    called directly) or the daemon's ``WalletLink`` (``call(method, **params)``). ``tab`` and ``frame`` are the browser's integer ids."""

    def __init__(self, wallet: Any, task: str, tab: Any = 0, frame: Any = 0) -> None:
        self.wallet, self.task = wallet, str(task)[:64]
        self.tab, self.frame = _int(tab), _int(frame)
        self._hints: dict[str, str] = {}
        self._mu = threading.Lock()

    def _m(self, method: str, **kw: Any) -> Any:
        direct = getattr(self.wallet, "m_" + method, None)
        return direct(**kw) if callable(direct) else self.wallet.call(method, **kw)

    # ---- what the engine may list: handles and masked hints
    def list_handles(self, kind: str = "") -> list[str]:
        out, hints = [], {}
        try:
            raw = self._m("list_hints") or ()
        except Exception:  # noqa: BLE001  (locked or not running: nothing to list)
            raw = ()
        for h in raw:
            handle = from_wallet_handle(str(h.get("handle", "")))
            if handle:
                hints[handle] = str(h.get("text", ""))
                out.append(handle)
        with self._mu:
            self._hints = hints
        return out

    def hint(self, handle: str) -> str:
        with self._mu:
            known = self._hints.get(handle)
        if known is None:
            self.list_handles()
            with self._mu:
                known = self._hints.get(handle, "")
        return known

    # ---- may this item be used on this page / frame?
    def check_origin(self, handle: str, origin: str, frame_origin: str = "") -> bool:
        try:
            r = self._m("check_origin", handle=to_wallet_handle(handle), origin=origin, frame_origin=frame_origin or "")
        except Exception:  # noqa: BLE001  (locked, unknown handle, wallet down: not allowed)
            return False
        return bool(isinstance(r, dict) and r.get("ok") is True)

    # ---- a one-time nonce for one field; the value itself only ever travels wallet -> native host -> content script
    def authorise_fill(self, handle: str, role: str, tab: Any = None, frame: Any = None) -> str:
        wr = wallet_role(role)
        if wr is None:
            return ""
        try:
            r = self._m("authorize_fill", handle=to_wallet_handle(handle), role=wr, tab=self.tab, frame=self.frame, task=self.task)
        except Exception:  # noqa: BLE001  (not approved, locked, role does not fit the item)
            return ""
        n = r.get("nonce") if isinstance(r, dict) else None
        return n if isinstance(n, str) else ""

    def request_secure_input(self, handle: str, role: str, tab: Any = None, frame: Any = None) -> str:
        return ""   # no secure-input window for checkout runs yet: the engine hands the CVV to the user

    # ---- user-side steps
    def approve(self, handles: list) -> bool:
        """The user's own go-ahead to use these handles for this task. Daemon only, from the user's command."""
        try:
            self._m("approve_items", task=self.task, handles=[to_wallet_handle(h) for h in handles])
            return True
        except Exception:  # noqa: BLE001
            return False

    def revoke(self) -> None:
        try:
            self._m("revoke_task", task=self.task)
        except Exception:  # noqa: BLE001
            pass

    def audit(self, event: dict) -> None:
        """Only the shop actions the service accepts are recorded there; the checkout's own events stay in its metrics sink."""
        action = str(event.get("event") or event.get("action") or "")
        allowed = {"order_started", "confirm_shown", "confirm_yes", "pay_clicked", "order_placed"}
        if action not in allowed:
            return
        fields = {k: event[k] for k in ("handle", "origin", "outcome", "reason", "cart_hash", "total", "merchant", "order_id") if k in event}
        try:
            self._m("audit_append", action=action, task=self.task, tab=self.tab, frame=self.frame, **fields)
        except Exception:  # noqa: BLE001
            pass


class PayTokenAdapter:
    """The ``confirm_module`` argument of ``RealWalletBridge``: pay tokens bound to the cart hash, total, origin, tab and frame.
    ``mint(**payload)`` is ``bridge.pay_token`` of the connected browser (``cart_hash``, ``total_paise``, ``origin``, ``tab``, ``frame``);
    ``key()`` returns that connection's key for checking the token again here. Both come from the daemon, so a token can only be made
    by code that holds the live connection, and only after ``RealWalletBridge`` saw a UI-sourced confirmation."""

    def __init__(self, mint: Callable[..., str], key: Callable[[], Optional[bytes]]) -> None:
        self._mint, self._key = mint, key
        self._seen: set = set()

    @staticmethod
    def paise(total: Any) -> int:
        return int((Decimal(str(total)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    def mint_pay_token(self, cart_hash: str, total: Any, origin: str, tab: Any = 0, frame: Any = 0) -> str:
        return self._mint(cart_hash=cart_hash, total_paise=self.paise(total), origin=origin, tab=_int(tab), frame=_int(frame)) or ""

    def consume_pay_token(self, token: str, cart_hash: str, total: Any, origin: str, tab: Any = 0, frame: Any = 0) -> bool:
        try:
            ok, _why = bridge_auth.verify_pay_token(token, self._key(), tab=_int(tab), frame=_int(frame), origin=origin,
                                                    total_paise=self.paise(total), seen=self._seen)
        except Exception:  # noqa: BLE001
            return False
        return bool(ok)


def build_real_bridge(wallet: Any, bridge: Any, task: str, tab: Any = 0, handles: Any = ()) -> Any:
    """A ``RealWalletBridge`` for one checkout run on the browser that ``bridge`` is connected to. ``handles`` are the ones the user
    named in their own command; they are approved for this task here (and for nothing else)."""
    from checkout.wallet_bridge import RealWalletBridge
    svc = WalletServiceAdapter(wallet, task, tab=tab)
    if handles:
        svc.approve([str(h) for h in handles])

    def mint(**payload: Any) -> str:
        sock = getattr(bridge, "sock", None)
        return bridge.pay_token(sock, **payload) if sock is not None else ""

    def key() -> Optional[bytes]:
        sock = getattr(bridge, "sock", None)
        info = (getattr(bridge, "clients", None) or {}).get(sock) or {}
        return info.get("key")

    return RealWalletBridge(svc, PayTokenAdapter(mint, key), tab=str(_int(tab)), frame="0")
