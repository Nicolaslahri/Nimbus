# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""The confirmation card and the pay gate.

* `build_card` accepts only a `Verification` (a snapshot that passed the diff) and a policy decision that allows it.
* `PayGate.approve` mints a single-use pay token, and only from a local "yes" that acknowledged every extra confirm.
* `PayGate.redeem` burns the token on first use, then re-checks expiry, binding (cart hash, total, origin, tab, frame)
  and a fresh cart read before it hands out a one-shot `PayPermit`. Nothing here clicks anything.
* Pay is not a model tool; the model has no handle on this module."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional, Union

from .cart import AddressExpectation, CartSnapshot, Finding, PickedProduct, Verification, cart_hash, verify_cart
from .intent import FrozenIntent, clean_text, format_money, rupees
from .policy import PolicyDecision

CARD_TTL_S = 120          # how long a card can be answered
TOKEN_TTL_S = 45          # how long a minted token stays redeemable
LOCAL_SOURCES = ("local_ui", "local", "bar")   # a tap in Nimbus on this machine
REMOTE_SOURCES = ("phone", "mcp", "api", "remote")


def _host(origin: str) -> str:
    return origin.split("://", 1)[-1][:100]


class CardRefused(Exception):
    """No confirmation card can be built from this state."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ApprovalRefused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class AuditFailure(Exception):
    """The audit log could not be written. Money steps fail closed."""


@dataclass(frozen=True)
class CardLine:
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int


@dataclass(frozen=True)
class CardRow:
    label: str
    amount_paise: int


@dataclass(frozen=True)
class ConfirmationCard:
    card_id: str
    task_id: str
    merchant_name: str
    origin: str
    lines: tuple[CardLine, ...]
    fees: tuple[CardRow, ...]
    discounts: tuple[CardRow, ...]
    total_paise: int
    address_hint: str                 # from the wallet, e.g. "Home, Pune 411001"
    address_site: str                 # what the page shows, for comparison by the user's eyes
    payment_hint: str                 # what the page will charge, e.g. "UPI" / "Visa ••4242"
    slot_or_eta: str
    cart_hash: str
    intent_hash: str
    extra_confirms: tuple[str, ...]
    reasons: tuple[str, ...]
    warnings: tuple[Finding, ...]
    first_time_merchant: bool
    expires_at: float                 # wall clock, for display only
    currency: str = "INR"

    @property
    def total_text(self) -> str:
        return format_money(self.total_paise)

    def to_event(self) -> dict:
        """Payload for the `confirm_card` event (fixed keys; see wallet.events.EVENT_SCHEMAS)."""
        addr = self.address_hint or ""
        if self.address_site:
            addr = (addr + " | page: " if addr else "page: ") + self.address_site
        return {
            "id": self.card_id, "task": self.task_id, "merchant": self.merchant_name, "origin": self.origin,
            "lines": [{"name": l.name, "qty": l.quantity, "unit_price": rupees(l.unit_price_paise),
                       "line_total": rupees(l.line_total_paise)} for l in self.lines],
            "fees": [{"label": r.label, "amount": rupees(r.amount_paise)} for r in self.fees],
            "discounts": [{"label": r.label, "amount": rupees(r.amount_paise)} for r in self.discounts],
            "total": rupees(self.total_paise), "currency": self.currency, "address_display": addr[:200],
            "payment_hint": self.payment_hint, "slot_or_eta": self.slot_or_eta, "cart_hash": self.cart_hash,
            "needs_extra_confirm": bool(self.extra_confirms), "reasons": list(self.reasons),
            "findings": [f.to_dict() for f in self.warnings], "expires_at": self.expires_at,
            "first_time_merchant": self.first_time_merchant,
        }


def _payment_key(text: str) -> str:
    return "".join(ch for ch in str(text).lower() if ch.isalnum())


def _payment_text(site: str, want: str) -> str:
    """What the card says will be charged. The page's own payment line wins: it is what will actually happen. A
    saved preference that the page does not show is mentioned, never shown in the page's place."""
    if not site:
        return want
    if not want:
        return site
    a, b = _payment_key(site), _payment_key(want)
    last4 = [w[-4:] for w in want.replace("\u2022", " ").split() if w[-4:].isdigit()]
    if a == b or a in b or b in a or any(d in a for d in last4):
        return site
    return clean_text(f"{site} (you chose {want})", 100)


def build_card(verification: Verification, frozen: FrozenIntent, decision: PolicyDecision, *, address_hint: str = "",
               payment_hint: str = "", wall: Callable[[], float] = time.time, ttl_s: int = CARD_TTL_S) -> ConfirmationCard:
    """Card from a verified snapshot only. Refuses when the snapshot has blocking findings, no readable total, does
    not belong to this intent, or policy says no."""
    intent = frozen.assert_intact()
    if not isinstance(verification, Verification) or not verification.ok:
        raise CardRefused("cart_not_verified")
    snap = verification.snapshot
    if verification.intent_hash != frozen.hash:
        raise CardRefused("intent_mismatch")
    if snap.total_paise is None:
        raise CardRefused("total_unreadable")
    if snap.origin != intent.merchant_origin:
        raise CardRefused("origin_mismatch")
    if cart_hash(snap) != verification.cart_hash:
        raise CardRefused("snapshot_changed")
    if not decision.allowed:
        raise CardRefused("policy_blocked:" + ",".join(decision.blocks)[:80])
    shown_payment = _payment_text(snap.payment_hint, clean_text(payment_hint, 60))
    return ConfirmationCard(
        card_id=secrets.token_hex(8), task_id=intent.task_id, merchant_name=intent.merchant_name, origin=snap.origin,
        lines=tuple(CardLine(i.name, i.quantity, i.unit_price_paise, i.line_total_paise) for i in snap.items),
        fees=tuple(CardRow(r.label, r.amount_paise) for r in snap.fees + snap.extras),
        discounts=tuple(CardRow(r.label, r.amount_paise) for r in snap.discounts),
        total_paise=snap.total_paise, address_hint=clean_text(address_hint, 80), address_site=snap.address_display,
        payment_hint=shown_payment, slot_or_eta=snap.slot or snap.eta_text,
        cart_hash=verification.cart_hash, intent_hash=frozen.hash, extra_confirms=decision.extra_confirms,
        reasons=decision.reasons, warnings=verification.warnings, first_time_merchant=decision.first_time_merchant,
        expires_at=wall() + ttl_s)


# ---------------------------------------------------------------- mandate (signed local record, AP2-style)

def _canon(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def build_mandate(card: ConfirmationCard, *, source: str, acknowledged: Iterable[str], at: float, key: Optional[bytes]) -> dict:
    """Intent hash + cart hash + the user's decision, optionally HMAC-signed with a local key. Contains no secrets."""
    rec: dict = {
        "v": 1, "task": card.task_id, "merchant": card.merchant_name, "origin": card.origin,
        "intent_hash": card.intent_hash, "cart_hash": card.cart_hash, "total_paise": card.total_paise,
        "decision": {"yes": True, "source": source, "acknowledged": sorted(set(acknowledged)), "at": round(at, 3)},
        "nonce": secrets.token_hex(8),
    }
    if key:
        rec["alg"] = "HMAC-SHA256"
        rec["sig"] = hmac.new(key, _canon(rec), hashlib.sha256).hexdigest()
    return rec


def verify_mandate(rec: Mapping, key: bytes) -> bool:
    body = {k: v for k, v in rec.items() if k != "sig"}
    sig = rec.get("sig")
    if not isinstance(sig, str) or rec.get("alg") != "HMAC-SHA256":
        return False
    return hmac.compare_digest(sig, hmac.new(key, _canon(body), hashlib.sha256).hexdigest())


# ---------------------------------------------------------------- tokens and the gate

class PayToken:
    """Opaque, single-use. The value never appears in repr, str or logs."""
    __slots__ = ("_value", "card_id", "expires_in_s")

    def __init__(self, value: str, card_id: str, expires_in_s: float) -> None:
        self._value, self.card_id, self.expires_in_s = value, card_id, expires_in_s

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"PayToken(card={self.card_id})"

    __str__ = __repr__


class PayPermit:
    """Proof, handed out once by `redeem`, that this exact cart was approved. The flow passes it to the driver's
    press_pay; it can be consumed a single time."""
    __slots__ = ("card_id", "cart_hash", "total_paise", "origin", "tab", "frame", "_used", "_lock")

    def __init__(self, card_id: str, cart_hash: str, total_paise: int, origin: str, tab: Optional[int], frame: Optional[int]) -> None:
        self.card_id, self.cart_hash, self.total_paise = card_id, cart_hash, total_paise
        self.origin, self.tab, self.frame = origin, tab, frame
        self._used = False
        self._lock = threading.Lock()

    def consume(self) -> bool:
        with self._lock:
            if self._used:
                return False
            self._used = True
            return True

    def __repr__(self) -> str:
        return f"PayPermit(card={self.card_id}, used={self._used})"


@dataclass(frozen=True)
class RedeemResult:
    ok: bool
    reason: str = ""
    permit: Optional[PayPermit] = None
    findings: tuple[Finding, ...] = ()
    reverify: Optional[Verification] = None

    @property
    def retryable(self) -> bool:
        """A changed cart or a late answer can be shown again as a fresh card; the rest ends the order."""
        return self.reason in ("cart_changed", "total_changed", "token_expired", "cart_findings", "card_superseded")


@dataclass
class _Entry:
    card: ConfirmationCard
    frozen: FrozenIntent
    picks: Optional[Mapping[int, PickedProduct]]
    address: Optional[AddressExpectation]
    fee_baseline: Optional[Mapping[str, int]]
    tab: Optional[int]
    frame: Optional[int]
    deadline: float
    superseded: bool = False
    approved: bool = False


@dataclass
class _Tok:
    card_id: str
    cart_hash: str
    total_paise: int
    origin: str
    tab: Optional[int]
    frame: Optional[int]
    deadline: float
    used: bool = False


class PayGate:
    def __init__(self, *, audit: Any, clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 token_ttl_s: float = TOKEN_TTL_S, allow_remote_yes: bool = False, mandate_key: Optional[bytes] = None,
                 mandate_sink: Optional[Callable[[dict], None]] = None) -> None:
        self._audit, self._clock, self._wall = audit, clock, wall
        self._ttl, self._remote = token_ttl_s, allow_remote_yes
        self._key, self._sink = mandate_key, mandate_sink
        self._cards: dict[str, _Entry] = {}
        self._tokens: dict[str, _Tok] = {}
        self._lock = threading.RLock()

    # ---- audit (fails closed)
    def _log(self, action: str, **fields: Any) -> None:
        try:
            self._audit.append(action, **fields)
        except Exception as e:  # noqa: BLE001 - any audit failure stops the money step
            raise AuditFailure("audit log unavailable") from e

    @staticmethod
    def _digest(value: str) -> str:
        return hashlib.sha256(value.encode()).hexdigest()

    # ---- card shown
    def present(self, card: ConfirmationCard, frozen: FrozenIntent, *, tab: Optional[int], frame: Optional[int],
                picks: Optional[Mapping[int, PickedProduct]] = None, address: Optional[AddressExpectation] = None,
                fee_baseline: Optional[Mapping[str, int]] = None) -> None:
        """Register a shown card. An older card of the same task is superseded and its tokens die."""
        frozen.assert_intact()
        with self._lock:
            for e in self._cards.values():
                if e.card.task_id == card.task_id and not e.superseded:
                    e.superseded = True
                    for t in self._tokens.values():
                        if t.card_id == e.card.card_id:
                            t.used = True
            ttl = max(0.0, card.expires_at - self._wall())
            self._cards[card.card_id] = _Entry(card, frozen, picks, address, fee_baseline, tab, frame, self._clock() + ttl)
            self._log("confirm_shown", task=card.task_id, merchant=_host(card.origin), origin=card.origin,
                      cart_hash=card.cart_hash, total=card.total_paise / 100)

    # ---- the user said yes
    def approve(self, card_id: str, *, source: str, acknowledged: Iterable[str] = ()) -> PayToken:
        with self._lock:
            e = self._cards.get(card_id)
            if e is None:
                raise ApprovalRefused("unknown_card")
            if e.superseded:
                raise ApprovalRefused("card_superseded")
            if self._clock() > e.deadline:
                raise ApprovalRefused("card_expired")
            if source not in LOCAL_SOURCES and not (self._remote and source in REMOTE_SOURCES):
                raise ApprovalRefused("local_yes_required")
            if e.approved:
                raise ApprovalRefused("already_approved")
            ack = set(acknowledged)
            missing = [c for c in e.card.extra_confirms if c not in ack]
            if missing:
                raise ApprovalRefused("extra_confirm_missing:" + ",".join(missing))
            mandate = build_mandate(e.card, source=source, acknowledged=ack, at=self._wall(), key=self._key)
            self._log("confirm_yes", task=e.card.task_id, merchant=_host(e.card.origin), origin=e.card.origin,
                      cart_hash=e.card.cart_hash, total=e.card.total_paise / 100, mode=source,
                      reason=("mandate:" + mandate["sig"][:24]) if "sig" in mandate else None)
            if self._sink is not None:
                try:
                    self._sink(mandate)
                except Exception:  # noqa: BLE001 - a broken sink must not mint or block; the audit entry exists
                    pass
            e.approved = True
            value = secrets.token_urlsafe(32)
            self._tokens[self._digest(value)] = _Tok(e.card.card_id, e.card.cart_hash, e.card.total_paise, e.card.origin,
                                                     e.tab, e.frame, self._clock() + self._ttl)
            return PayToken(value, e.card.card_id, self._ttl)

    # ---- just before the click
    def redeem(self, token: Union[PayToken, str], *, reread: Optional[CartSnapshot], origin: str, tab: Optional[int],
               frame: Optional[int]) -> RedeemResult:
        """Burn the token, then verify everything against a fresh cart read. Any failure leaves the token spent."""
        value = token.reveal() if isinstance(token, PayToken) else str(token)
        with self._lock:
            t = self._tokens.get(self._digest(value))
            if t is None:
                return RedeemResult(False, "unknown_token")
            if t.used:
                return RedeemResult(False, "token_used")
            t.used = True                                    # single use, whatever happens next
            e = self._cards.get(t.card_id)
            if e is None or e.superseded:
                return RedeemResult(False, "card_superseded")
            if self._clock() > t.deadline:
                return RedeemResult(False, "token_expired")
            if (origin, tab, frame) != (t.origin, t.tab, t.frame):
                return RedeemResult(False, "binding_mismatch")
            if reread is None or reread.total_paise is None:
                return RedeemResult(False, "total_unreadable")
            if reread.origin != t.origin:
                return RedeemResult(False, "origin_changed")
            v = verify_cart(e.frozen, reread, picks=e.picks, address=e.address, fee_baseline=e.fee_baseline)
            if v.blocking:
                return RedeemResult(False, "cart_findings", findings=v.findings, reverify=v)
            if v.cart_hash != t.cart_hash:
                return RedeemResult(False, "cart_changed", findings=v.findings, reverify=v)
            if reread.total_paise != t.total_paise:
                return RedeemResult(False, "total_changed", findings=v.findings, reverify=v)
            try:
                self._log("pay_clicked", task=e.card.task_id, merchant=_host(e.card.origin), origin=t.origin,
                          cart_hash=t.cart_hash, total=t.total_paise / 100, tab=tab, frame=frame)
            except AuditFailure:
                return RedeemResult(False, "audit_unavailable")
            return RedeemResult(True, "", PayPermit(t.card_id, t.cart_hash, t.total_paise, t.origin, tab, frame))

    def revoke_all(self) -> None:
        """Wallet locked or forgotten: every open card and token dies."""
        with self._lock:
            for e in self._cards.values():
                e.superseded = True
            for t in self._tokens.values():
                t.used = True


def mint_pay_token(gate: PayGate, card_id: str, *, source: str, acknowledged: Iterable[str] = ()) -> PayToken:
    return gate.approve(card_id, source=source, acknowledged=acknowledged)


def redeem_pay_token(gate: PayGate, token: Union[PayToken, str], *, reread: Optional[CartSnapshot], origin: str,
                     tab: Optional[int], frame: Optional[int]) -> RedeemResult:
    return gate.redeem(token, reread=reread, origin=origin, tab=tab, frame=frame)
