"""Wallet bridge: how the checkout engine talks to the wallet without ever holding a secret.

The engine passes ``(handle, role, target)`` and gets back a ``FillTicket`` whose ``nonce`` is an opaque one-time
token. The extension (in the target frame, reporting the frame's real origin) redeems the nonce against the wallet's
native host, which re-checks the origin and returns the payload only over that channel. Nothing on the engine side of
this module can obtain a value: there is no method that returns one.

Contents
  * origin helpers and the PSP allow-list (razorpay, juspay, payu, cashfree, stripe, paytm, phonepe, billdesk)
  * ``FillRole`` and the semantic -> role mapping
  * ``WalletBridge`` Protocol (re-exported from ``checkout.types``, extended with secure input)
  * pay tokens: single use, expiring, bound to (cart_hash, total, origin, tab, frame)
  * ``StubWallet``: in-memory fake with canary secrets, for tests (never for production)
  * ``RealWalletBridge``: adapter onto the ``wallet`` package (agents/wallet) once it exists
  * ``get_wallet_bridge``: picks the real bridge; refuses to fall back to the stub unless asked
"""
from __future__ import annotations

import hashlib
import hmac
import importlib
import importlib.util
import re
import secrets
import threading
import time
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import Enum
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence
from urllib.parse import urlsplit

from checkout.types import FieldRef, FillTicket, HandleHint, WalletBridge  # noqa: F401  (re-exported)

__all__ = [
    "PSP_ALLOWLIST", "FillRole", "HandleKind", "WalletRefusal", "WalletUnavailable", "Confirmation",
    "StubWallet", "StubItem", "StubNativeHost", "RealWalletBridge", "get_wallet_bridge", "parse_origin",
    "origin_of", "host_matches", "is_psp_origin", "role_for_semantic", "normalize_role", "parse_handle",
    "sanitize_audit", "WalletBridge", "FieldRef", "FillTicket", "HandleHint", "Secret", "money",
]

# --------------------------------------------------------------------------------------------------------------
# origins

PSP_ALLOWLIST: tuple[str, ...] = (
    "razorpay.com", "juspay.in", "juspay.io", "payu.in", "payu.com", "payubiz.in", "cashfree.com", "stripe.com",
    "paytm.com", "paytm.in", "phonepe.com", "billdesk.com",
)

# Registrable suffixes a binding must never be: a binding of "co.in" would match every .co.in site.
_PUBLIC_SUFFIXES = frozenset({
    "com", "in", "net", "org", "io", "co", "app", "dev", "co.in", "org.in", "net.in", "gov.in", "ac.in", "edu.in",
    "nic.in", "res.in", "firm.in", "gen.in", "ind.in", "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au",
    "org.au", "co.nz", "co.jp", "com.br", "com.sg", "com.hk", "co.za", "com.mx", "github.io", "herokuapp.com",
    "vercel.app", "netlify.app", "pages.dev", "web.app", "firebaseapp.com", "blogspot.com", "myshopify.com",
    "cloudfront.net", "amazonaws.com", "azurewebsites.net", "workers.dev", "onrender.com", "fly.dev",
})
_HOST_RX = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")
_BAD_ORIGIN_CHARS = re.compile(r"[\s\\\x00-\x1f%@]")


def parse_origin(origin: str, allow_localhost: bool = False) -> Optional[tuple[str, str, int]]:
    """-> (scheme, host, port) or None. https only (http only for localhost when allowed; ``app:`` for desktop
    apps). Rejects userinfo, whitespace, backslashes, percent escapes, IDN and punycode hosts, bare IPs."""
    if not isinstance(origin, str) or not origin or len(origin) > 300:
        return None
    if origin.startswith("app:"):
        name = origin[4:]
        return ("app", name, 0) if re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,80}", name) else None
    if _BAD_ORIGIN_CHARS.search(origin):
        return None
    try:
        u = urlsplit(origin)
        port = u.port
    except ValueError:
        return None
    scheme = (u.scheme or "").lower()
    host = (u.hostname or "").lower().rstrip(".")
    if u.username or u.password or u.query or u.fragment or u.path not in ("", "/"):
        return None
    if not host or not host.isascii() or not _HOST_RX.match(host) or any(l.startswith("xn--") for l in host.split(".")):
        return None
    if re.fullmatch(r"[0-9.]+", host):
        return None
    local = host == "localhost" or host.endswith(".localhost")
    if scheme == "https":
        return ("https", host, port or 443)
    if scheme == "http" and local and allow_localhost:
        return ("http", host, port or 80)
    return None


def origin_of(origin: str, allow_localhost: bool = False) -> str:
    p = parse_origin(origin, allow_localhost)
    if not p:
        return ""
    s, h, port = p
    if s == "app":
        return f"app:{h}"
    default = 443 if s == "https" else 80
    return f"{s}://{h}" + ("" if port == default else f":{port}")


def host_matches(host: str, pattern: str) -> bool:
    """Exact host, or a subdomain of ``pattern``. Never matches a look-alike (``evilrazorpay.com``,
    ``razorpay.com.evil.io``). A pattern that is a public suffix matches nothing."""
    host, pattern = (host or "").lower().rstrip("."), (pattern or "").lower().strip(".")
    if not host or not pattern or pattern in _PUBLIC_SUFFIXES or "." not in pattern:
        return False
    return host == pattern or host.endswith("." + pattern)


def is_psp_origin(origin: str, allow_localhost: bool = False) -> bool:
    p = parse_origin(origin, allow_localhost)
    if not p or p[0] != "https":
        return False
    return any(host_matches(p[1], d) for d in PSP_ALLOWLIST)


# --------------------------------------------------------------------------------------------------------------
# handles, roles


class HandleKind(str, Enum):
    LOGIN = "login"
    CARD = "card"
    UPI = "upi"
    ADDRESS = "address"


_HANDLE_RX = re.compile(r"^(login|card|upi|address):(?!.*\d{8})([a-z0-9][a-z0-9._-]{0,63})$")


def parse_handle(handle: str) -> Optional[tuple[HandleKind, str]]:
    m = _HANDLE_RX.match(handle or "")
    return (HandleKind(m.group(1)), m.group(2)) if m else None


class FillRole(str, Enum):
    USERNAME = "username"
    EMAIL = "email"
    PASSWORD = "password"
    TOTP = "totp"
    CC_NUMBER = "cc-number"
    CC_EXP = "cc-exp"
    CC_EXP_MONTH = "cc-exp-month"
    CC_EXP_YEAR = "cc-exp-year"
    CC_NAME = "cc-name"
    CC_CSC = "cc-csc"
    ADDRESS_NAME = "address-name"
    ADDRESS_PHONE = "address-phone"
    ADDRESS_LINE1 = "address-line1"
    ADDRESS_LINE2 = "address-line2"
    ADDRESS_LINE3 = "address-line3"
    ADDRESS_LANDMARK = "address-landmark"
    ADDRESS_CITY = "address-city"
    ADDRESS_STATE = "address-state"
    ADDRESS_POSTAL_CODE = "address-postal-code"
    ADDRESS_COUNTRY = "address-country"
    UPI_ID = "upi-id"


_R = FillRole
ROLES_BY_KIND: dict[HandleKind, frozenset[FillRole]] = {
    HandleKind.LOGIN: frozenset({_R.USERNAME, _R.EMAIL, _R.PASSWORD, _R.TOTP}),
    HandleKind.CARD: frozenset({_R.CC_NUMBER, _R.CC_EXP, _R.CC_EXP_MONTH, _R.CC_EXP_YEAR, _R.CC_NAME, _R.CC_CSC}),
    HandleKind.UPI: frozenset({_R.UPI_ID}),
    HandleKind.ADDRESS: frozenset({_R.ADDRESS_NAME, _R.ADDRESS_PHONE, _R.ADDRESS_LINE1, _R.ADDRESS_LINE2,
                                   _R.ADDRESS_LINE3, _R.ADDRESS_LANDMARK, _R.ADDRESS_CITY, _R.ADDRESS_STATE,
                                   _R.ADDRESS_POSTAL_CODE, _R.ADDRESS_COUNTRY, _R.EMAIL}),
}
_CARD_ROLES = ROLES_BY_KIND[HandleKind.CARD]

_SEMANTIC_ROLES: tuple[tuple[str, FillRole], ...] = (
    (r"^(auth|login)\.(identifier|username|user|phone|mobile|id)$", _R.USERNAME),
    (r"^(auth|login|contact)\.email$", _R.EMAIL),
    (r"^(auth|login)\.password$", _R.PASSWORD),
    (r"^(auth|login)\.(totp|2fa_code|authenticator)$", _R.TOTP),
    (r"^pay(ment)?\.card[._]?(number|no|num)$", _R.CC_NUMBER),
    (r"^pay(ment)?\.card[._]?(exp|expiry|expiration)$", _R.CC_EXP),
    (r"^pay(ment)?\.card[._]?(exp|expiry)[._]?month$", _R.CC_EXP_MONTH),
    (r"^pay(ment)?\.card[._]?(exp|expiry)[._]?year$", _R.CC_EXP_YEAR),
    (r"^pay(ment)?\.card[._]?(name|holder)$", _R.CC_NAME),
    (r"^pay(ment)?\.card[._]?(cvv|cvc|csc|cid|security_code)$", _R.CC_CSC),
    (r"^pay(ment)?\.upi[._]?(vpa|id|address)$", _R.UPI_ID),
    (r"^(addr|address)\.(name|full_name|recipient)$", _R.ADDRESS_NAME),
    (r"^(addr|address)\.(phone|mobile|tel)$", _R.ADDRESS_PHONE),
    (r"^(addr|address)\.line1$", _R.ADDRESS_LINE1),
    (r"^(addr|address)\.line2$", _R.ADDRESS_LINE2),
    (r"^(addr|address)\.(line3|area|locality|society)$", _R.ADDRESS_LINE3),
    (r"^(addr|address)\.landmark$", _R.ADDRESS_LANDMARK),
    (r"^(addr|address)\.(city|town)$", _R.ADDRESS_CITY),
    (r"^(addr|address)\.state$", _R.ADDRESS_STATE),
    (r"^(addr|address)\.(pincode|postal_code|zip|postcode)$", _R.ADDRESS_POSTAL_CODE),
    (r"^(addr|address)\.country$", _R.ADDRESS_COUNTRY),
)
_SEM_COMPILED = tuple((re.compile(p), r) for p, r in _SEMANTIC_ROLES)


def role_for_semantic(semantic: str) -> Optional[FillRole]:
    """Engine semantic name -> wallet role. None for anything the wallet must not fill (OTP, unknown, search)."""
    s = (semantic or "").strip().lower()
    for rx, role in _SEM_COMPILED:
        if rx.match(s):
            return role
    return None


def normalize_role(role: str) -> Optional[FillRole]:
    r = (role or "").strip().lower()
    try:
        return FillRole(r)
    except ValueError:
        return role_for_semantic(r)


# --------------------------------------------------------------------------------------------------------------
# secrets never print; money is Decimal


class Secret:
    """Wrapper for a value that exists only on the wallet / native-host side. Never printable or hashable."""

    __slots__ = ("_v",)

    def __init__(self, value: str) -> None:
        self._v = value

    def reveal(self) -> str:  # only the simulated extension side calls this in tests
        return self._v

    def wipe(self) -> None:
        self._v = ""

    def __repr__(self) -> str:
        return "Secret(<hidden>)"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return "<hidden>"

    def __reduce__(self):
        raise TypeError("Secret is not serialisable")

    def __eq__(self, other: object) -> bool:
        return False

    __hash__ = None  # type: ignore[assignment]


def money(x: Any) -> Decimal:
    """Total as a Decimal with 2 places. Floats are accepted via their shortest repr; NaN/inf/negatives refused."""
    try:
        d = Decimal(str(x).replace(",", "")) if not isinstance(x, Decimal) else x
    except (InvalidOperation, ValueError) as e:
        raise ValueError("bad amount") from e
    if not d.is_finite() or d < 0:
        raise ValueError("bad amount")
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class WalletRefusal(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class WalletUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Confirmation:
    """Proof that the user pressed Yes on the confirmation card. Only the UI confirmation handler builds one with
    source == 'ui'; the model has no tool that can. The wallet re-checks the fields against the mint request."""

    cart_hash: str
    total: str  # canonical 2-decimal string
    origin: str
    source: str = "ui"

    @classmethod
    def from_ui(cls, cart_hash: str, total: Any, origin: str) -> "Confirmation":
        return cls(cart_hash, str(money(total)), origin_of(origin), "ui")


# --------------------------------------------------------------------------------------------------------------
# audit sanitiser: whitelisted keys, strict charsets. Anything else is dropped, never logged.

_AUDIT_KEYS = ("ts", "action", "handle", "role", "origin", "frame_origin", "outcome", "reason", "cart_hash", "kind",
               "tab", "frame", "run")
_HEX = re.compile(r"[0-9a-f]{8,64}")
_ID = re.compile(r"(?:[a-z]{1,6}-?\d{1,8}|\d{1,8})")  # tab / frame / run ids: t1, frame0, 12
_REASON = re.compile(r"[a-z][a-z_]{0,39}")  # letters and underscores only
# Closed vocabularies: an audit line can only say things from this list, so it cannot carry a secret.
AUDIT_ACTIONS = frozenset({
    "unlock", "lock", "fill", "fill_refused", "fill_authorised", "fill_requested", "fill_origin_changed",
    "origin_authorised", "origin_refused", "secure_input", "secure_input_requested", "pay_token_minted",
    "pay_token_refused", "pay_token_consumed", "order_started", "confirm_shown", "confirm_yes", "pay_clicked",
    "order_placed", "forget_all", "handoff_started", "handoff_resumed", "handoff_cancelled", "handoff_abandoned",
    "handoff_superseded", "stop_confirm",
})
AUDIT_OUTCOMES = frozenset({"ok", "refused", "error", "cancelled", "abandoned", "resumed"})
AUDIT_KINDS = frozenset({"login", "card", "upi", "address", "otp", "passkey", "social_login", "magic_link",
                         "captcha", "upi_approval", "upi_qr", "threeds_otp", "threeds_app", "cvv", "file_upload",
                         "geolocation", "age_gate", "netbanking", "bank_page", "terms"})


_AUDIT_ALIASES = {"event": "action", "why": "reason", "status": "outcome"}


def sanitize_audit(event: Mapping[str, Any], clock: Callable[[], float] = time.time) -> dict[str, Any]:
    out: dict[str, Any] = {"ts": round(float(clock()), 3)}
    ev: dict[str, Any] = {}
    for k, v in event.items():  # the engine says {"event": ..., "why": ...}; the log says action / reason
        ev.setdefault(_AUDIT_ALIASES.get(k, k) if isinstance(k, str) else k, v)
    event = ev
    for k in _AUDIT_KEYS:
        if k not in event or k == "ts":
            continue
        v = event[k]
        if not isinstance(v, str):
            continue
        if k in ("action", "outcome", "reason", "kind"):
            allowed = {"action": AUDIT_ACTIONS, "outcome": AUDIT_OUTCOMES, "kind": AUDIT_KINDS}.get(k)
            if (allowed is not None and v in allowed) or (allowed is None and _REASON.fullmatch(v)):
                out[k] = v
        elif k == "role":
            r = normalize_role(v)
            if r:
                out[k] = r.value
        elif k == "handle":
            if parse_handle(v):
                out[k] = v
        elif k in ("origin", "frame_origin"):
            o = origin_of(v, allow_localhost=True)
            if o:
                out[k] = o
        elif k == "cart_hash":
            if _HEX.fullmatch(v.lower()):
                out[k] = v.lower()
        elif k in ("tab", "frame", "run"):
            if _ID.fullmatch(v):
                out[k] = v
    return out


# --------------------------------------------------------------------------------------------------------------
# StubWallet: in-memory fake for tests


@dataclass
class StubItem:
    handle: str
    label: str  # masked hint, e.g. "Visa ending 4242"
    secrets: dict[FillRole, str]
    bound_hosts: tuple[str, ...] = ()  # exact host or parent domain (not a public suffix)
    frame_hosts: tuple[str, ...] = ()  # extra frame origins the user allowed for this item

    @property
    def kind(self) -> HandleKind:
        parsed = parse_handle(self.handle)
        assert parsed, "bad handle"
        return parsed[0]


@dataclass
class _Ticket:
    handle: str
    role: FillRole
    nid: str
    origin: str
    frame_origin: str
    expires: float
    used: bool = False
    secure_input: bool = False


@dataclass
class _Token:
    cart_hash: str
    total: Decimal
    origin: str
    tab: str
    frame: str
    expires: float
    used: bool = False


class StubNativeHost:
    """Simulates the other end: extension -> wallet native host. Only tests call this; the engine never gets a
    reference to it. It is the only place a value leaves the wallet, and it re-checks origin like the real host."""

    def __init__(self, wallet: "StubWallet") -> None:
        self._w = wallet
        self.redeemed: list[str] = []

    def redeem(self, nonce: str, observed_origin: str, observed_frame_origin: str, role: str) -> Secret:
        w = self._w
        with w._lock:
            t = w._tickets.get(nonce)
            if t is None or t.used or w._now() > t.expires or w.locked:
                w._audit_internal("fill_refused", reason="ticket_invalid")
                raise WalletRefusal("ticket_invalid")
            t.used = True  # single use even if the checks below fail
            r = normalize_role(role)
            top = origin_of(observed_origin, w.allow_localhost)
            frame = origin_of(observed_frame_origin, w.allow_localhost) if observed_frame_origin else ""
            if r != t.role or top != t.origin or frame != t.frame_origin:
                w._audit_internal("fill_refused", handle=t.handle, reason="origin_or_role_changed", origin=top)
                raise WalletRefusal("origin_or_role_changed")
            item = w._items[t.handle]
            val = item.secrets.get(t.role)
            if val is None or t.secure_input:
                raise WalletRefusal("no_value")
            w._audit_internal("fill", handle=t.handle, role=t.role.value, origin=top, outcome="ok")
            self.redeemed.append(nonce)
            return Secret(val)

    def provide_secure_input(self, nonce: str, user_typed: str, observed_origin: str,
                             observed_frame_origin: str = "") -> Secret:
        """The user typed the CVV into the native secure box; it goes straight to the extension for this nonce."""
        w = self._w
        with w._lock:
            t = w._tickets.get(nonce)
            if t is None or t.used or not t.secure_input or w._now() > t.expires:
                raise WalletRefusal("ticket_invalid")
            t.used = True
            top = origin_of(observed_origin, w.allow_localhost)
            frame = origin_of(observed_frame_origin, w.allow_localhost) if observed_frame_origin else ""
            if top != t.origin or frame != t.frame_origin:
                w._audit_internal("fill_refused", handle=t.handle, reason="origin_or_role_changed")
                raise WalletRefusal("origin_or_role_changed")
            w._audit_internal("secure_input", handle=t.handle, role=t.role.value, origin=top, outcome="ok")
            return Secret(user_typed)

    def confirm_write(self, nonce: str, origin_after: str) -> bool:
        """The extension re-reads the frame origin after the write; a changed origin voids the fill."""
        w = self._w
        t = w._tickets.get(nonce)
        ok = bool(t) and origin_of(origin_after, w.allow_localhost) == t.origin
        if not ok:
            w._audit_internal("fill_origin_changed", reason="post_write_mismatch")
        return ok


class StubWallet:
    """In-memory wallet with canary secrets. Implements the WalletBridge Protocol. For tests only."""

    def __init__(self, items: Optional[Iterable[StubItem]] = None, *, task_origins: Iterable[str] = (),
                 clock: Optional[Callable[[], float]] = None, ticket_ttl: float = 30.0, token_ttl: float = 120.0,
                 per_order_limit: Any = None, allow_localhost: bool = False, locked: bool = False,
                 require_confirmation: bool = True) -> None:
        self._now = clock or time.monotonic
        self._items: dict[str, StubItem] = {}
        self._tickets: dict[str, _Ticket] = {}
        self._tokens: dict[str, _Token] = {}
        self._auth: dict[str, tuple[str, str]] = {}
        self._lock = threading.RLock()
        self.audit_log: list[dict[str, Any]] = []
        self.task_origins = tuple(task_origins)
        self.ticket_ttl, self.token_ttl = ticket_ttl, token_ttl
        self.per_order_limit = money(per_order_limit) if per_order_limit is not None else None
        self.allow_localhost = allow_localhost
        self.locked = locked
        self.require_confirmation = require_confirmation
        self.native_host = StubNativeHost(self)
        self.last_refusal = ""
        for it in (items if items is not None else self.default_items()):
            self._items[it.handle] = it

    # ------------------------------------------------------------------ fixtures
    @staticmethod
    def default_items() -> list[StubItem]:
        def c(tag: str) -> str:
            return f"CANARY-{tag}-{secrets.token_hex(6)}"
        return [
            StubItem("login:blinkit", "blinkit login (n***@example.com)",
                     {_R.USERNAME: c("user") + "@example.com", _R.PASSWORD: c("pw"), _R.TOTP: c("totp")},
                     bound_hosts=("blinkit.com",)),
            StubItem("login:acme", "acme login", {_R.USERNAME: c("user2"), _R.PASSWORD: c("pw2")},
                     bound_hosts=("acme-shop.in",)),
            StubItem("card:hdfc-visa", "Visa ending 4242",
                     {_R.CC_NUMBER: "4" + "".join(str(secrets.randbelow(10)) for _ in range(15)),
                      _R.CC_EXP: c("exp"), _R.CC_EXP_MONTH: c("expm"), _R.CC_EXP_YEAR: c("expy"),
                      _R.CC_NAME: c("holder"), _R.CC_CSC: c("csc")}),
            StubItem("upi:primary", "upi ***@okbank", {_R.UPI_ID: c("vpa").lower() + "@okbank"}),
            StubItem("address:home", "Home (saved address)",
                     {_R.ADDRESS_NAME: c("name"), _R.ADDRESS_PHONE: "98" + "".join(
                         str(secrets.randbelow(10)) for _ in range(8)), _R.ADDRESS_LINE1: c("line1"),
                      _R.ADDRESS_POSTAL_CODE: c("pin"), _R.ADDRESS_CITY: c("city")}),
        ]

    def canary_values(self) -> dict[tuple[str, str], str]:
        return {(h, r.value): v for h, it in self._items.items() for r, v in it.secrets.items()}

    def all_canaries(self) -> list[str]:
        return [v for v in self.canary_values().values() if len(v) >= 3]

    def lock(self) -> None:
        self.locked = True

    def unlock(self) -> None:
        self.locked = False

    # ------------------------------------------------------------------ WalletBridge
    def list_handles(self, kind: str = "") -> list[HandleHint]:
        if self.locked:
            return []
        return [HandleHint(handle=h, kind=it.kind.value, label=it.label) for h, it in self._items.items()
                if not kind or it.kind.value == kind]

    def authorise_origin(self, handle: str, origin: str, frame_origin: str = "") -> bool:
        with self._lock:
            ok, reason, top, frame = self._check_origin(handle, origin, frame_origin)
            if ok:
                self._auth[handle] = (top, frame)
            else:
                self._auth.pop(handle, None)
            self._audit_internal("origin_authorised" if ok else "origin_refused", handle=handle, origin=top or "",
                                 frame_origin=frame or "", outcome="ok" if ok else "refused",
                                 reason=reason or "ok")
            return ok

    def request_fill(self, handle: str, role: str, target: FieldRef) -> FillTicket:
        return self._issue(handle, role, target, secure=False)

    def request_secure_input(self, handle: str, role: str, target: FieldRef, hint: str = "") -> FillTicket:
        """CVV path: the wallet shows its own native input; the user types; the engine only gets a ticket."""
        return self._issue(handle, role, target, secure=True)

    def _refuse(self, handle: str, role: str, reason: str, **kw: Any) -> FillTicket:
        self.last_refusal = reason
        self._audit_internal("fill_refused", handle=handle, role=role, reason=reason, outcome="refused", **kw)
        return FillTicket(nonce="", handle=handle, role=role, ok=False, reason=reason)

    def _issue(self, handle: str, role: str, target: FieldRef, secure: bool) -> FillTicket:
        with self._lock:
            if self.locked:
                return self._refuse(handle, role, "wallet_locked")
            item = self._items.get(handle)
            if item is None or not parse_handle(handle):
                return self._refuse(handle, role, "unknown_handle")
            r = normalize_role(role)
            if r is None:
                return self._refuse(handle, role, "unknown_role")
            if r not in ROLES_BY_KIND[item.kind]:
                return self._refuse(handle, r.value, "role_not_for_kind")
            if r == _R.CC_CSC and not secure:
                return self._refuse(handle, r.value, "cvv_secure_input_only")
            if secure and r != _R.CC_CSC:
                return self._refuse(handle, r.value, "secure_input_is_cvv_only")
            auth = self._auth.get(handle)
            if auth is None:
                return self._refuse(handle, r.value, "origin_not_authorised")
            top, auth_frame = auth
            frame = origin_of(target.frame_origin, self.allow_localhost) if target.frame_origin else ""
            if target.frame_origin and not frame:
                return self._refuse(handle, r.value, "bad_frame_origin")
            if frame == top:
                frame = ""
            if frame != auth_frame:
                # the frame the field sits in is not the one that was authorised: re-run the checks for it
                ok, reason, _t, _f = self._check_origin(handle, top, frame, role=r)
                if not ok:
                    return self._refuse(handle, r.value, reason or "frame_not_authorised", origin=top,
                                        frame_origin=frame)
            if r in _CARD_ROLES:
                eff = frame or top
                psp = is_psp_origin(eff, self.allow_localhost)
                bound = self._host_in(eff, item.bound_hosts)
                if not (psp or bound):
                    return self._refuse(handle, r.value, "card_not_in_psp_frame", origin=top, frame_origin=frame)
            nonce = secrets.token_urlsafe(24)
            self._tickets[nonce] = _Ticket(handle, r, target.nid, top, frame, self._now() + self.ticket_ttl,
                                           secure_input=secure)
            self._audit_internal("fill_authorised" if not secure else "secure_input_requested", handle=handle,
                                 role=r.value, origin=top, frame_origin=frame, outcome="ok")
            return FillTicket(nonce=nonce, handle=handle, role=r.value, ok=True)

    def _host_in(self, origin: str, hosts: Sequence[str]) -> bool:
        p = parse_origin(origin, self.allow_localhost)
        if not p:
            return False
        if p[0] == "app":  # desktop apps match only an exact 'app:<id>' binding, never a web host pattern
            return any(h == f"app:{p[1]}" for h in hosts)
        return any(host_matches(p[1], h) for h in hosts)

    def _check_origin(self, handle: str, origin: str, frame_origin: str,
                      role: Optional[FillRole] = None) -> tuple[bool, str, str, str]:
        item = self._items.get(handle)
        top = origin_of(origin, self.allow_localhost)
        frame = origin_of(frame_origin, self.allow_localhost) if frame_origin else ""
        if frame_origin and not frame:
            return False, "bad_frame_origin", top, ""
        if frame == top:
            frame = ""
        if item is None:
            return False, "unknown_handle", top, frame
        if not top:
            return False, "bad_origin", top, frame
        if self.locked:
            return False, "wallet_locked", top, frame
        p = parse_origin(top, self.allow_localhost)
        assert p
        if item.kind == HandleKind.LOGIN:
            if not self._host_in(top, item.bound_hosts):
                return False, "origin_not_bound", top, frame
        else:
            allowed = tuple(item.bound_hosts) + tuple(urlsplit(o).hostname or "" for o in self.task_origins)
            if not self._host_in(top, allowed):
                return False, "origin_not_in_task", top, frame
        if frame:
            fp = parse_origin(frame, self.allow_localhost)
            assert fp
            if item.kind == HandleKind.LOGIN:
                # a login is only ever filled in a frame bound to the same login
                if not (self._host_in(frame, item.bound_hosts) or self._host_in(frame, item.frame_hosts)):
                    return False, "frame_not_bound", top, frame
            else:
                if not (is_psp_origin(frame, self.allow_localhost) or self._host_in(frame, item.frame_hosts) or
                        self._host_in(frame, item.bound_hosts)):
                    return False, "frame_not_allowed", top, frame
        return True, "", top, frame

    # ------------------------------------------------------------------ pay tokens
    def mint_pay_token(self, cart_hash: str, total: Any, origin: str, tab: str = "", frame: str = "", *,
                       confirmation: Optional[Confirmation] = None) -> str:
        with self._lock:
            try:
                t = money(total)
            except ValueError:
                raise WalletRefusal("bad_total")
            o = origin_of(origin, self.allow_localhost)
            if not o:
                self._audit_internal("pay_token_refused", reason="bad_origin")
                raise WalletRefusal("bad_origin")
            if not _HEX.fullmatch((cart_hash or "").lower()):
                raise WalletRefusal("bad_cart_hash")
            if self.require_confirmation:
                c = confirmation
                if c is None or c.source != "ui":
                    self._audit_internal("pay_token_refused", reason="no_user_confirmation")
                    raise WalletRefusal("no_user_confirmation")
                if not (hmac.compare_digest(c.cart_hash.lower(), cart_hash.lower()) and c.total == str(t)
                        and c.origin == o):
                    self._audit_internal("pay_token_refused", reason="confirmation_mismatch")
                    raise WalletRefusal("confirmation_mismatch")
            if self.per_order_limit is not None and t > self.per_order_limit:
                self._audit_internal("pay_token_refused", reason="over_limit", cart_hash=cart_hash)
                raise WalletRefusal("over_limit")
            token = "pt_" + secrets.token_urlsafe(24)
            self._tokens[self._tok_key(token)] = _Token(cart_hash.lower(), t, o, tab or "", frame or "",
                                                        self._now() + self.token_ttl)
            self._audit_internal("pay_token_minted", cart_hash=cart_hash, origin=o, tab=tab or "x", outcome="ok")
            return token

    @staticmethod
    def _tok_key(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def consume_pay_token(self, token: str, cart_hash: str, total: Any, origin: str, tab: str = "",
                          frame: str = "") -> bool:
        """True once, for exactly the (cart, total, origin, tab, frame) the token was minted for. Any mismatch
        or expiry burns the token: the engine must go back to the confirmation card."""
        with self._lock:
            rec = self._tokens.get(self._tok_key(token or ""))
            if rec is None:
                self.last_refusal = "unknown_token"
                self._audit_internal("pay_token_refused", reason="unknown_token")
                return False
            if rec.used:
                self.last_refusal = "token_replayed"
                self._audit_internal("pay_token_refused", reason="token_replayed")
                return False
            rec.used = True  # burn first: every outcome below spends it
            try:
                t = money(total)
            except ValueError:
                t = Decimal(-1)
            reason = ""
            if self._now() > rec.expires:
                reason = "token_expired"
            elif not hmac.compare_digest(rec.cart_hash, (cart_hash or "").lower()):
                reason = "cart_changed"
            elif rec.total != t:
                reason = "total_changed"
            elif rec.origin != origin_of(origin, self.allow_localhost):
                reason = "origin_changed"
            elif rec.tab and rec.tab != (tab or ""):
                reason = "tab_changed"
            elif rec.frame and rec.frame != (frame or ""):
                reason = "frame_changed"
            if reason:
                self.last_refusal = reason
                self._audit_internal("pay_token_refused", reason=reason, cart_hash=rec.cart_hash)
                return False
            self._audit_internal("pay_token_consumed", cart_hash=rec.cart_hash, origin=rec.origin, outcome="ok")
            return True

    # ------------------------------------------------------------------ audit
    def audit(self, event: Mapping[str, Any]) -> None:
        self.audit_log.append(sanitize_audit(event))

    def _audit_internal(self, action: str, **kw: Any) -> None:
        self.audit_log.append(sanitize_audit({"action": action, **kw}))


# --------------------------------------------------------------------------------------------------------------
# real wallet adapter


class RealWalletBridge:
    """Adapter onto the ``wallet`` package (agents/wallet): ``wallet.service`` (handle index, fill authorisation,
    lock), ``wallet.audit`` and ``shop.confirm`` (pay tokens).

    The service and confirm objects are duck-typed; ``checkout/wallet_service_adapter.py`` (``build_real_bridge``) is the real
    pair: the wallet service's ``m_`` methods and the browser bridge's pay tokens. No code path here ever asks the service
    for a value: only for a nonce (authorise_fill) which the extension redeems over Native Messaging.
    """

    _SERVICE_NAMES = {
        "list": ("list_handles", "list"),
        "hint": ("hint", "get_hint"),
        "authorise_fill": ("authorise_fill", "authorize_fill", "request_fill_nonce"),
        "check_origin": ("check_origin", "authorise_origin", "authorize_origin"),
        "secure_input": ("request_secure_input", "secure_input"),
        "mint": ("mint_pay_token",),
        "consume": ("consume_pay_token",),
        "audit": ("audit", "log"),
    }

    def __init__(self, service: Any = None, confirm_module: Any = None, tab: str = "", frame: str = "") -> None:
        self.service = service if service is not None else self._load_service()
        self.confirm = confirm_module if confirm_module is not None else self._load_confirm()
        self._tab, self._frame = tab, frame
        self._auth: dict[str, tuple[str, str]] = {}
        if self.service is None:
            raise WalletUnavailable("wallet package not found (agents/wallet has no wallet/ files yet)")

    @staticmethod
    def available() -> bool:
        try:
            return importlib.util.find_spec("wallet.service") is not None
        except (ImportError, ValueError):
            return False

    @staticmethod
    def _load_service() -> Any:
        if not RealWalletBridge.available():
            return None
        mod = importlib.import_module("wallet.service")
        for name in ("get_service", "service", "WalletService"):
            obj = getattr(mod, name, None)
            if obj is not None:
                return obj() if callable(obj) else obj
        return None

    @staticmethod
    def _load_confirm() -> Any:
        try:
            if importlib.util.find_spec("shop.confirm") is not None:
                return importlib.import_module("shop.confirm")
        except (ImportError, ValueError):
            pass
        return None

    def _call(self, target: Any, key: str, *a: Any, **kw: Any) -> Any:
        for name in self._SERVICE_NAMES[key]:
            fn = getattr(target, name, None)
            if callable(fn):
                return fn(*a, **kw)
        raise WalletUnavailable(f"wallet service has no {key} operation")

    # -- WalletBridge ---------------------------------------------------------------------------
    def list_handles(self, kind: str = "") -> list[HandleHint]:
        raw = self._call(self.service, "list", kind) if kind else self._call(self.service, "list")
        out: list[HandleHint] = []
        for h in raw or ():
            handle = h if isinstance(h, str) else getattr(h, "handle", None) or (h.get("handle") if isinstance(
                h, Mapping) else None)
            if not handle or not parse_handle(str(handle)):
                continue
            k = parse_handle(str(handle))[0].value  # type: ignore[index]
            if kind and k != kind:
                continue
            label = ""
            try:
                hint = self._call(self.service, "hint", handle)
                label = hint if isinstance(hint, str) else getattr(hint, "text", "") or getattr(hint, "masked", "")
            except WalletUnavailable:
                label = getattr(h, "label", "") if not isinstance(h, str) else ""
            out.append(HandleHint(handle=str(handle), kind=k, label=_mask_label(str(label))))
        return out

    def authorise_origin(self, handle: str, origin: str, frame_origin: str = "") -> bool:
        top = origin_of(origin)
        frame = origin_of(frame_origin) if frame_origin else ""
        if not top or (frame_origin and not frame):
            return False
        try:
            ok = bool(self._call(self.service, "check_origin", handle, top, frame))
        except WalletUnavailable:
            raise
        if ok:
            self._auth[handle] = (top, frame if frame != top else "")
        else:
            self._auth.pop(handle, None)
        return ok

    def request_fill(self, handle: str, role: str, target: FieldRef) -> FillTicket:
        r = normalize_role(role)
        if r is None or not parse_handle(handle):
            return FillTicket("", handle, role, False, "unknown_role" if r is None else "unknown_handle")
        if r == _R.CC_CSC:
            return FillTicket("", handle, r.value, False, "cvv_secure_input_only")
        auth = self._auth.get(handle)
        if auth is None:
            return FillTicket("", handle, r.value, False, "origin_not_authorised")
        frame = origin_of(target.frame_origin) if target.frame_origin else ""
        if frame and frame != auth[0] and frame != auth[1]:
            return FillTicket("", handle, r.value, False, "frame_not_authorised")
        if r in _CARD_ROLES and not is_psp_origin(frame or auth[0]):
            # card numbers go only into allow-listed PSP frames unless the wallet item binds the origin itself
            if not self._call(self.service, "check_origin", handle, auth[0], frame):
                return FillTicket("", handle, r.value, False, "card_not_in_psp_frame")
        nonce = self._call(self.service, "authorise_fill", handle, r.value, self._tab, self._frame)
        if not isinstance(nonce, str) or not nonce:
            return FillTicket("", handle, r.value, False, "wallet_refused")
        return FillTicket(nonce, handle, r.value, True, "")

    def request_secure_input(self, handle: str, role: str, target: FieldRef, hint: str = "") -> FillTicket:
        r = normalize_role(role)
        if r != _R.CC_CSC:
            return FillTicket("", handle, role, False, "secure_input_is_cvv_only")
        nonce = self._call(self.service, "secure_input", handle, r.value, self._tab, self._frame)
        return FillTicket(nonce, handle, r.value, True, "") if isinstance(nonce, str) and nonce else \
            FillTicket("", handle, r.value, False, "wallet_refused")

    def mint_pay_token(self, cart_hash: str, total: Any, origin: str, tab: str = "", frame: str = "", *,
                       confirmation: Optional[Confirmation] = None) -> str:
        if confirmation is None or confirmation.source != "ui":
            raise WalletRefusal("no_user_confirmation")
        try:
            same = (hmac.compare_digest(str(confirmation.cart_hash).lower(), str(cart_hash).lower())
                    and confirmation.total == str(money(total)) and confirmation.origin == origin_of(origin))
        except ValueError:
            same = False
        if not same:   # the yes was for another cart, total or shop than the one the token would be made for
            raise WalletRefusal("confirmation_mismatch")
        target = self.confirm if self.confirm is not None else self.service
        tok = self._call(target, "mint", cart_hash=cart_hash, total=str(money(total)), origin=origin_of(origin),
                         tab=tab, frame=frame)
        if not isinstance(tok, str) or not tok:
            raise WalletRefusal("wallet_refused")
        return tok

    def consume_pay_token(self, token: str, cart_hash: str, total: Any, origin: str, tab: str = "",
                          frame: str = "") -> bool:
        target = self.confirm if self.confirm is not None else self.service
        return bool(self._call(target, "consume", token, cart_hash=cart_hash, total=str(money(total)),
                               origin=origin_of(origin), tab=tab, frame=frame))

    def audit(self, event: Mapping[str, Any]) -> None:
        clean = sanitize_audit(event)
        try:
            self._call(self.service, "audit", clean)
        except WalletUnavailable:
            pass


def _mask_label(label: str) -> str:
    """Hints must already be masked by the wallet; as a last line of defence, blank any 12+ digit run."""
    return re.sub(r"\d{9,}", "••••", label)[:80]


def get_wallet_bridge(*, allow_stub: bool = False, env: Optional[Mapping[str, str]] = None, **kw: Any) -> Any:
    """The real bridge when the wallet package exists. If it does not, the StubWallet is returned ONLY when the
    caller says ``allow_stub=True`` (tests, demos). A stub holding fake secrets must never be reached in production
    by accident, so the default is to raise."""
    import os
    e = env if env is not None else os.environ
    if RealWalletBridge.available():
        return RealWalletBridge(**kw)
    if allow_stub or e.get("NIMBUS_ALLOW_STUB_WALLET") == "1":
        return StubWallet(**kw)
    raise WalletUnavailable("wallet package missing; pass allow_stub=True for tests")
