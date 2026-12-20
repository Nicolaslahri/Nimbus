# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""OrderIntent: what the user asked for, as a frozen, hashed value.

The intent is built from the user's own words (or from their order history, shown for approval). Page content can
never edit it: every field is immutable, and `FrozenIntent.assert_intact()` re-hashes it before each use."""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
import unicodedata
from dataclasses import dataclass, field, fields
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Optional, Sequence

from wallet.models import Handle, InvalidHandle

SOURCES = ("user_message", "history")
DEFAULT_FEE_KINDS = ("delivery", "handling", "small_cart", "packaging", "tax", "platform", "surge", "rain")
MAX_ITEMS, MAX_QTY = 20, 99
MAX_PAISE = 10_000_000 * 100  # Rs 1 crore: anything above is a parse error, not an order
_ORIGIN = re.compile(r"^https://[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?(:[0-9]{1,5})?$")


class IntentError(ValueError):
    """The intent is malformed or was altered."""


# ---------------------------------------------------------------- text helpers

_DROP_CATEGORIES = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")


def clean_text(value: Any, limit: int = 120) -> str:
    """Page- or user-supplied text made safe to show: no control or bidi characters, one line, bounded."""
    if value is None:
        return ""
    s = unicodedata.normalize("NFKC", str(value))
    s = "".join(" " if ch in "\t\r\n " else ch for ch in s)
    s = "".join(ch for ch in s if unicodedata.category(ch) not in _DROP_CATEGORIES)
    s = re.sub(r"\s+", " ", s).strip()
    return s[: max(0, int(limit))]


# ---------------------------------------------------------------- money (integer paise everywhere)

_MONEY = re.compile(r"^\s*(?P<sign>[-+−])?\s*(?:₹|rs\.?|inr)?\s*(?P<sign2>[-+−])?\s*(?P<num>\d[\d,]*(?:\.\d{1,2})?)\s*(?:/-|only)?\s*$", re.I)


def to_paise(value: Any) -> Optional[int]:
    """Rupees (number or a price string such as "₹1,299.50") -> integer paise. None when it is not a clear amount."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float, Decimal)):
            if isinstance(value, float) and not math.isfinite(value):
                return None
            d = Decimal(str(value))
        else:
            m = _MONEY.match(str(value))
            if not m:
                return None
            d = Decimal(m.group("num").replace(",", ""))
            if "-" in (m.group("sign") or "") + (m.group("sign2") or "") or "−" in (m.group("sign") or "") + (m.group("sign2") or ""):
                d = -d
    except (InvalidOperation, ValueError):
        return None
    paise = d * 100
    if paise != paise.to_integral_value():
        return None
    p = int(paise)
    return p if abs(p) <= MAX_PAISE else None


parse_money = to_paise


def format_money(paise: Optional[int]) -> str:
    if paise is None:
        return "unknown"
    sign = "-" if paise < 0 else ""
    r, p = divmod(abs(int(paise)), 100)
    s = f"{r:,}"
    return f"{sign}Rs {s}" + (f".{p:02d}" if p else "")


def rupees(paise: Optional[int]) -> Optional[float]:
    return None if paise is None else paise / 100


# ---------------------------------------------------------------- units and quantities

_UNIT_WORDS = {
    "kg": ("g", 1000), "kgs": ("g", 1000), "g": ("g", 1), "gm": ("g", 1), "gms": ("g", 1), "gram": ("g", 1), "grams": ("g", 1),
    "mg": ("g", 0.001), "ml": ("ml", 1), "l": ("ml", 1000), "lt": ("ml", 1000), "ltr": ("ml", 1000), "ltrs": ("ml", 1000),
    "litre": ("ml", 1000), "litres": ("ml", 1000), "liter": ("ml", 1000), "liters": ("ml", 1000),
    "pc": ("pc", 1), "pcs": ("pc", 1), "piece": ("pc", 1), "pieces": ("pc", 1), "unit": ("pc", 1), "units": ("pc", 1),
    "pack": ("pc", 1), "packs": ("pc", 1), "dozen": ("pc", 12),
}
_UNIT_ALT = "|".join(sorted(_UNIT_WORDS, key=len, reverse=True))
UNIT_RE = re.compile(rf"(?<![a-z0-9.])(\d+(?:\.\d+)?)\s*({_UNIT_ALT})(?![a-z0-9])", re.I)
_NUM_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
              "nine": 9, "ten": 10, "couple": 2}


def extract_units(text: str) -> list[tuple[str, float]]:
    """All (base_unit, amount) pairs found in a product title: "Milk 500ml" -> [("ml", 500.0)]."""
    out = []
    t = re.sub(r"(\d)\s*[x×]\s*(\d)", r"\1 x \2", unicodedata.normalize("NFKC", str(text)).lower())
    for m in UNIT_RE.finditer(t):
        base, mult = _UNIT_WORDS[m.group(2).lower()]
        out.append((base, round(float(m.group(1)) * mult, 6)))
    return out


def canonical_unit(text: Optional[str]) -> Optional[str]:
    """"1 L" -> "1000 ml". None when there is no unit in the text."""
    if not text:
        return None
    u = extract_units(text)
    if not u:
        return None
    base, amt = u[0]
    return f"{amt:g} {base}"


def parse_quantity_unit(text: str) -> tuple[int, str, Optional[str]]:
    """"2 x amul milk 500 ml" -> (2, "amul milk 500 ml", "500 ml"). Quantity defaults to 1.
    A number followed by a unit word ("500 ml milk") is a size, not a count."""
    s = clean_text(text, 200)
    qty = 1
    m = re.match(r"^(\d{1,3})\s*(?:x|×|\*)\s*(?=\S)", s, re.I)
    if m:
        qty, s = int(m.group(1)), s[m.end():]
    else:
        m = re.match(rf"^(\d{{1,3}})\s+(?!({_UNIT_ALT})\b)(?=\S)", s, re.I)
        if m:
            qty, s = int(m.group(1)), s[m.end():]
        else:
            m = re.match(r"^([a-z]+)\s+(?=\S)", s, re.I)
            if m and m.group(1).lower() in _NUM_WORDS:
                qty, s = _NUM_WORDS[m.group(1).lower()], s[m.end():]
    return qty, s.strip(), canonical_unit(s)


@dataclass(frozen=True)
class ParsedRequest:
    merchant_hint: str
    address_hint: str
    items: tuple[tuple[int, str, Optional[str]], ...]


_MERCHANT_RE = re.compile(r"\b(?:from|on|via|at|using)\s+([a-z][a-z0-9 .&'-]{1,30}?)(?=\s+(?:to|and|with|for|by|please|deliver)\b|[,.]|$)", re.I)
_SITE_RE = re.compile(r"\b(?:from|on|via|at|using)\s+((?:https?://)?[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?::[0-9]{1,5})?(?:/[^\s,]*)?)(?=\s|,|$)", re.I)
_ADDRESS_RE = re.compile(r"\b(?:to|at)\s+(?:my\s+|the\s+)?([a-z][a-z0-9 _-]{0,30}?)(?:\s+address|\s+place|\s+flat|\s+house)?(?=\s*(?:[,.]|$|\s+(?:and|with|from|on|using|please|by|pay)\b))", re.I)
_LEAD_RE = re.compile(r"^\s*(?:please\s+)?(?:can you\s+)?(?:order|buy|get me|get|add|reorder)\s+", re.I)


def parse_order_text(text: str) -> ParsedRequest:
    """Deterministic first pass over "order 2 amul milk 500 ml and bread from blinkit to my home address".
    Returns hints only. Resolving a merchant name to an origin and an address word to a handle is the caller's job."""
    s = clean_text(text, 400)
    merchant = ""
    address = ""
    m = _SITE_RE.search(s)       # a site or URL the user named: its host is the merchant hint
    if m and "." in m.group(1):
        merchant = re.sub(r"^https?://", "", m.group(1).lower()).split("/")[0]
        s = (s[: m.start()] + " " + s[m.end():]).strip()
    else:
        m = _MERCHANT_RE.search(s)
        if m:
            merchant = m.group(1).strip().lower()
            s = (s[: m.start()] + " " + s[m.end():]).strip()
    m = _ADDRESS_RE.search(s)
    if m:
        address = re.sub(r"\s+", "-", m.group(1).strip().lower())
        s = (s[: m.start()] + " " + s[m.end():]).strip()
    s = _LEAD_RE.sub("", s)
    parts = [p.strip(" ,.") for p in re.split(r"\s*(?:,|\band\b|&|\+)\s*", s, flags=re.I) if p.strip(" ,.")]
    items = tuple(parse_quantity_unit(p) for p in parts[:MAX_ITEMS] if p)
    return ParsedRequest(merchant, address, items)


# ---------------------------------------------------------------- the intent

@dataclass(frozen=True)
class ItemSpec:
    query: str
    quantity: int = 1
    unit: Optional[str] = None            # canonical, e.g. "500 ml"
    brand: Optional[str] = None
    max_unit_price_paise: Optional[int] = None

    def __post_init__(self) -> None:
        q = clean_text(self.query, 120)
        if not q:
            raise IntentError("an item needs a product query")
        object.__setattr__(self, "query", q)
        if isinstance(self.quantity, bool) or not isinstance(self.quantity, int) or not 1 <= self.quantity <= MAX_QTY:
            raise IntentError(f"quantity must be 1..{MAX_QTY}")
        if self.unit is not None:
            object.__setattr__(self, "unit", canonical_unit(self.unit) or clean_text(self.unit, 20))
        if self.brand is not None:
            object.__setattr__(self, "brand", clean_text(self.brand, 40) or None)
        mp = self.max_unit_price_paise
        if mp is not None and (isinstance(mp, bool) or not isinstance(mp, int) or not 0 < mp <= MAX_PAISE):
            raise IntentError("max_unit_price_paise must be a positive integer")


def _check_handle(h: Optional[str], kinds: Sequence[str], what: str) -> Optional[str]:
    if h is None:
        return None
    try:
        hd = Handle.parse(h)
    except InvalidHandle as e:
        raise IntentError(f"bad {what} handle") from e
    if hd.kind.value not in kinds:
        raise IntentError(f"{what} must be a {'/'.join(kinds)} handle")
    return str(hd)


@dataclass(frozen=True)
class OrderIntent:
    merchant_name: str
    merchant_origin: str                   # exact "https://host[:port]"
    items: tuple[ItemSpec, ...]
    address_handle: str                    # "addr:home"
    max_total_paise: int
    task_id: str
    payment_pref: Optional[str] = None     # "card:..." | "upi:..." | "site_saved" | "upi_app" | None
    login_handle: Optional[str] = None     # "login:blinkit"
    source: str = "user_message"
    created_at: float = field(default_factory=time.time)
    allowed_fee_kinds: tuple[str, ...] = DEFAULT_FEE_KINDS
    derived_from: Optional[str] = None     # history record id for repeat orders
    slot_pref: Optional[str] = None

    def __post_init__(self) -> None:
        sset = object.__setattr__
        sset(self, "merchant_name", clean_text(self.merchant_name, 60))
        if not self.merchant_name:
            raise IntentError("merchant name required")
        if not isinstance(self.merchant_origin, str) or not _ORIGIN.match(self.merchant_origin):
            raise IntentError("merchant origin must be an exact lowercase https origin")
        items = tuple(self.items)
        if not 1 <= len(items) <= MAX_ITEMS or not all(isinstance(i, ItemSpec) for i in items):
            raise IntentError(f"1..{MAX_ITEMS} items required")
        sset(self, "items", items)
        sset(self, "address_handle", _check_handle(self.address_handle, ("addr",), "address"))
        if self.address_handle is None:
            raise IntentError("an address handle is required")
        pp = self.payment_pref
        if pp is not None and pp not in ("site_saved", "upi_app"):
            _check_handle(pp, ("card", "upi"), "payment")
        sset(self, "login_handle", _check_handle(self.login_handle, ("login",), "login"))
        mt = self.max_total_paise
        if isinstance(mt, bool) or not isinstance(mt, int) or not 0 < mt <= MAX_PAISE:
            raise IntentError("a positive max total (paise) is required")
        sset(self, "task_id", clean_text(self.task_id, 64))
        if not self.task_id:
            raise IntentError("task id required")
        if self.source not in SOURCES:
            raise IntentError("unknown intent source")
        sset(self, "allowed_fee_kinds", tuple(sorted(set(str(k) for k in self.allowed_fee_kinds))))
        sset(self, "slot_pref", clean_text(self.slot_pref, 40) or None if self.slot_pref else None)

    def to_dict(self) -> dict:
        d: dict = {}
        for f in fields(self):
            v = getattr(self, f.name)
            if f.name == "items":
                v = [{k.name: getattr(i, k.name) for k in fields(i)} for i in v]
            elif isinstance(v, tuple):
                v = list(v)
            d[f.name] = v
        return d

    def total_quantity(self) -> int:
        return sum(i.quantity for i in self.items)


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def intent_hash(intent: OrderIntent) -> str:
    return hashlib.sha256(_canonical(intent.to_dict())).hexdigest()


class FrozenIntent:
    """An approved intent plus its hash. Attributes cannot be rebound; a tampered inner value is caught by
    `assert_intact()`, which every flow step calls."""
    __slots__ = ("_intent", "_hash")

    def __init__(self, intent: OrderIntent, digest: str) -> None:
        object.__setattr__(self, "_intent", intent)
        object.__setattr__(self, "_hash", digest)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("a frozen intent cannot be changed")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("a frozen intent cannot be changed")

    @property
    def intent(self) -> OrderIntent:
        return self._intent

    @property
    def hash(self) -> str:
        return self._hash

    def assert_intact(self) -> OrderIntent:
        if intent_hash(self._intent) != self._hash:
            raise IntentError("intent changed after it was frozen")
        return self._intent

    def __repr__(self) -> str:
        return f"FrozenIntent({self._hash[:12]})"

    def __copy__(self) -> "FrozenIntent":
        return self

    def __deepcopy__(self, memo: Any) -> "FrozenIntent":
        return self


def freeze(intent: OrderIntent, *, approved: bool = False) -> FrozenIntent:
    """Freeze an intent for the flow. An intent derived from order history must have been approved by the user
    (the UI showed it and the user said yes)."""
    if not isinstance(intent, OrderIntent):
        raise IntentError("not an OrderIntent")
    if intent.source == "history" and not approved:
        raise IntentError("a repeat order must be shown to the user and approved before it is frozen")
    return FrozenIntent(intent, intent_hash(intent))


# ---------------------------------------------------------------- repeat orders

def intent_from_history(record: Any, *, task_id: str, now: Optional[float] = None, slack: float = 0.15,
                        login_handle: Optional[str] = None, max_total_paise: Optional[int] = None) -> OrderIntent:
    """"Same as last time": an intent copied from a past order (`shop.history.OrderRecord`). The cap defaults to the
    old total plus `slack`, rounded up to the rupee. The result has source "history", so `freeze` demands approval."""
    items = tuple(ItemSpec(query=i.name, quantity=i.quantity, unit=canonical_unit(i.name),
                           max_unit_price_paise=_cap(i.unit_price_paise, slack)) for i in record.items)
    cap = max_total_paise if max_total_paise is not None else _cap(record.total_paise, slack)
    pp = record.payment_label if str(record.payment_label or "").split(":")[0] in ("card", "upi") else None
    return OrderIntent(merchant_name=record.merchant_name, merchant_origin=record.merchant_origin, items=items,
                       address_handle=record.address_handle, max_total_paise=cap, task_id=task_id,
                       payment_pref=pp, login_handle=login_handle, source="history",
                       created_at=now if now is not None else time.time(), derived_from=record.record_id)


def _cap(paise: Optional[int], slack: float) -> int:
    if not paise or paise <= 0:
        raise IntentError("cannot repeat an order without a recorded price")
    return int(math.ceil(paise * (1 + slack) / 100.0)) * 100


def describe_intent(intent: OrderIntent) -> dict:
    """What the UI shows when asking the user to approve the intent. Fixed keys, no secrets."""
    return {
        "merchant": intent.merchant_name, "origin": intent.merchant_origin, "source": intent.source,
        "items": [{"query": i.query, "quantity": i.quantity, "unit": i.unit, "brand": i.brand} for i in intent.items],
        "address": intent.address_handle, "payment": intent.payment_pref,
        "max_total": format_money(intent.max_total_paise), "derived_from": intent.derived_from,
    }


def build_intent(parsed: ParsedRequest, *, merchant_name: str, merchant_origin: str, address_handle: str,
                 max_total_paise: int, task_id: str, payment_pref: Optional[str] = None,
                 login_handle: Optional[str] = None, now: Optional[float] = None) -> OrderIntent:
    """Parsed words + caller-resolved merchant, address and cap -> intent. Everything the page could influence is
    absent here: the origin and handles come from the user's settings, never from page content."""
    items = tuple(ItemSpec(query=name, quantity=q, unit=unit) for q, name, unit in parsed.items)
    return OrderIntent(merchant_name=merchant_name, merchant_origin=merchant_origin, items=items,
                       address_handle=address_handle, max_total_paise=max_total_paise, task_id=task_id,
                       payment_pref=payment_pref, login_handle=login_handle,
                       created_at=now if now is not None else time.time())
