"""Intent context: profile slots, preferences and carried context for a checkout run.

Non-secret only. Secrets (passwords, card numbers, CVV, UPI PIN) live in the wallet and are
referenced by handle; nothing here ever holds one. Values are produced for `fill_intent` actions,
which the extension writes into the field the engine named.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Iterable, Mapping, Optional, Sequence

_DEVANAGARI = str.maketrans("०१२३४५६७८९", "0123456789")
PINCODE_RE = re.compile(r"^[1-9]\d{5}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def norm_digits(s: str) -> str:
    return (s or "").translate(_DEVANAGARI)


def digits(s: str) -> str:
    return re.sub(r"\D", "", norm_digits(s))


def is_email(s: str) -> bool:
    return bool(EMAIL_RE.match((s or "").strip()))


def normalize_phone(s: str, default_cc: str = "91") -> Optional[str]:
    """Return the national 10-digit number, or None if it does not look like a phone number."""
    d = digits(s)
    if d.startswith("00"):
        d = d[2:]
    if d.startswith(default_cc) and len(d) == len(default_cc) + 10:
        d = d[len(default_cc):]
    elif d.startswith("0") and len(d) == 11:
        d = d[1:]
    return d if len(d) == 10 else None


def phone_for_field(national: str, *, cc: str = "91", maxlength: int = 0, prefix_outside: bool = False,
                    hint_text: str = "") -> str:
    """Format a national number for the field: bare digits when a +cc prefix sits outside the input."""
    if prefix_outside or not maxlength or maxlength == 10:
        return national
    if maxlength >= 13:
        return f"+{cc}{national}"
    if maxlength == 12:
        return f"{cc}{national}"
    if maxlength == 11:
        return f"0{national}"
    return national


_EMAIL_WORDS = re.compile(r"(e-?mail|ईमेल|मेल|mail id)", re.I)
_PHONE_WORDS = re.compile(r"(mobile|phone|\bmob\b|contact no|number|फोन|मोबाइल|नंबर|नम्बर|whatsapp)", re.I)
_USER_WORDS = re.compile(r"(user ?name|user ?id|login id|member|customer id|यूज़र)", re.I)


def identifier_kind(*, input_type: str = "", autocomplete: Sequence[str] = (), hints: Iterable[str] = (),
                    pattern: str = "") -> str:
    """email | phone | either | username, from field evidence only (never from a value)."""
    ac = {a.lower() for a in autocomplete}
    it = (input_type or "").lower()
    if it == "email" or "email" in ac:
        return "email"
    if it == "tel" or "tel" in ac or "tel-national" in ac:
        return "phone"
    text = " ".join(hints)
    has_email, has_phone = bool(_EMAIL_WORDS.search(text)), bool(_PHONE_WORDS.search(text))
    if has_email and has_phone:
        return "either"
    if has_email:
        return "email"
    if has_phone:
        return "phone"
    if "username" in ac or _USER_WORDS.search(text):
        return "username"
    if pattern and re.search(r"\\d\{10\}|\[6-9\]", pattern):
        return "phone"
    return "either"


# ----------------------------------------------------------------------------
# address joiner

ADDRESS_JOIN_ORDER = ("flat", "tower", "society", "street", "landmark", "area")
_LINE1_PARTS = ("flat", "tower", "society")
_LINE2_PARTS = ("street", "landmark", "area")


def join_address(parts: Mapping[str, str], page_semantics: Iterable[str]) -> dict[str, str]:
    """Distribute address parts over the address fields present on the page.

    Dedicated fields (addr.flat, addr.tower, addr.society, ...) get their own part. Everything else
    is joined in the fixed order flat, tower, society, street, landmark, area: flat/tower/society go
    to line1 and street/landmark/area to line2 when both exist; otherwise everything goes to the
    single line (line1, or a lone textarea `addr.full`).
    """
    sems = set(page_semantics)
    buckets: dict[str, list[tuple[int, str]]] = {}
    for idx, part in enumerate(ADDRESS_JOIN_ORDER):
        val = (parts.get(part) or "").strip()
        if not val:
            continue
        dest = None
        if f"addr.{part}" in sems:
            dest = f"addr.{part}"
        elif part in _LINE1_PARTS:
            dest = next((d for d in ("addr.line1", "addr.full", "addr.line2") if d in sems), None)
        else:
            dest = next((d for d in ("addr.line2", "addr.line1", "addr.full") if d in sems), None)
        if part == "area" and dest is None and "addr.area" in sems:
            dest = "addr.area"
        if dest is None:
            continue
        buckets.setdefault(dest, []).append((idx, val))
    out: dict[str, str] = {}
    for dest, items in buckets.items():
        vals = [v for _, v in sorted(items)]
        seen = [v for i, v in enumerate(vals)
                if not any(j != i and (v.lower() in w.lower()) and (len(w) > len(v) or (len(w) == len(v) and j < i))
                           for j, w in enumerate(vals))]
        out[dest] = ", ".join(seen)
    return out


# ----------------------------------------------------------------------------
# context


@dataclass
class IntentContext:
    """Mutable, non-secret context for one run. Page text never flows in here."""

    slots: dict[str, str] = field(default_factory=dict)  # name,email,phone,flat,tower,society,street,landmark,area,city,state,pincode,country
    pax: tuple[Mapping[str, str], ...] = ()  # one mapping per traveller / attendee
    bill: dict[str, str] = field(default_factory=dict)  # consumer_no, operator, circle, amount
    query: str = ""
    qty: Optional[int] = None
    login_pref: str = ""  # "email" | "phone" | ""
    phone_cc: str = "91"
    carried: dict[str, str] = field(default_factory=dict)
    carried_from: dict[str, str] = field(default_factory=dict)
    extras: dict[str, str] = field(default_factory=dict)  # travel.from, travel.to, travel.date, ...

    # -- carried context (pincode/city from an earlier step) -----------------
    def carry(self, key: str, value: str, source: str = "") -> bool:
        v = (value or "").strip()
        if key == "pincode":
            v = digits(v)
            if not PINCODE_RE.match(v):
                return False
        elif not v or len(v) > 60 or re.search(r"[<>{}]", v):
            return False
        self.carried[key] = v
        self.carried_from[key] = source
        return True

    @classmethod
    def from_intent(cls, intent: Any, **kw: Any) -> "IntentContext":
        ctx = cls(**kw)
        for k, v in getattr(intent, "context", ()) or ():
            ctx.carry(k, v, "intent")
        items = getattr(intent, "items", ()) or ()
        if items and not ctx.query:
            first = items[0]
            ctx.query = " ".join(x for x in (getattr(first, "brand", ""), getattr(first, "name", "")) if x)
            if ctx.qty is None:
                try:
                    ctx.qty = int(getattr(first, "qty", 1) or 1)
                except (TypeError, ValueError):
                    ctx.qty = 1
        return ctx

    def slot(self, key: str) -> str:
        return (self.slots.get(key) or self.carried.get(key) or "").strip()

    # -- identifier choice -----------------------------------------------------
    def identifier_value(self, kind: str, *, maxlength: int = 0, prefix_outside: bool = False) -> tuple[str, str]:
        """(value, chosen_kind) by value type, never by field position."""
        email = self.slot("email")
        phone = normalize_phone(self.slot("phone"), self.phone_cc) or ""
        pick = kind
        if kind == "either":
            pick = self.login_pref if self.login_pref in ("email", "phone") else ("phone" if phone else "email")
            if pick == "phone" and not phone:
                pick = "email"
            if pick == "email" and not email:
                pick = "phone"
        if kind == "username":
            pick = "email"
        if pick == "email":
            return email, "email"
        if pick == "phone" and phone:
            return phone_for_field(phone, cc=self.phone_cc, maxlength=maxlength, prefix_outside=prefix_outside), "phone"
        return "", pick

    # -- slot lookup ---------------------------------------------------------
    def value_for(self, semantic: str, *, page_semantics: Iterable[str] = (), identifier: str = "either",
                  maxlength: int = 0, prefix_outside: bool = False, occurrence: int = 0) -> Optional[str]:
        sem = semantic.lower()
        if sem in ("auth.identifier", "auth.username", "login.identifier"):
            v, _ = self.identifier_value(identifier, maxlength=maxlength, prefix_outside=prefix_outside)
            return v or None
        if sem in ("auth.email", "contact.email", "email", "addr.email"):
            return self.slot("email") or None
        if sem in ("auth.phone", "contact.phone", "phone", "addr.phone", "contact.mobile", "addr.mobile"):
            p = normalize_phone(self.slot("phone"), self.phone_cc)
            if not p:
                return None
            return phone_for_field(p, cc=self.phone_cc, maxlength=maxlength, prefix_outside=prefix_outside)
        if sem in ("addr.name", "name", "name.full", "contact.name", "addr.fullname"):
            return self.slot("name") or None
        if sem in ("name.first", "addr.first_name", "contact.first_name"):
            return self.slot("first_name") or (self.slot("name").split(" ")[0] if self.slot("name") else "") or None
        if sem in ("name.last", "addr.last_name", "contact.last_name"):
            if self.slot("last_name"):
                return self.slot("last_name")
            parts = self.slot("name").split(" ")
            return " ".join(parts[1:]) if len(parts) > 1 else None
        if sem.startswith("addr."):
            key = sem[5:]
            if key in ("pincode", "postal", "zip", "postcode"):
                return self.slot("pincode") or None
            if key in ("city", "state", "country"):
                return self.slot(key) or None
            if key in ADDRESS_JOIN_ORDER or key in ("line1", "line2", "full", "address"):
                sems = set(page_semantics) | {sem}
                if key == "address":
                    sems.add("addr.full")
                    sem2 = "addr.full"
                else:
                    sem2 = sem
                parts = {p: self.slot(p) for p in ADDRESS_JOIN_ORDER}
                return join_address(parts, sems).get(sem2) or None
            return None
        if sem == "search.query":
            return self.query or None
        if sem == "qty":
            return str(self.qty) if self.qty else None
        if sem.startswith("bill."):
            return self.bill.get(sem[5:]) or None
        if sem.startswith("pax."):
            if occurrence < len(self.pax):
                key = sem[4:]
                v = self.pax[occurrence].get(key) or (self.pax[occurrence].get("name") if key == "full_name" else None)
                return str(v) if v else None
            return None
        if sem.startswith(("travel.", "topup.", "recharge.", "ticket.")):
            return self.extras.get(sem) or None
        if sem == "pay.amount":
            return self.extras.get("pay.amount") or self.bill.get("amount") or None
        return None

    def missing(self, semantics: Iterable[str]) -> list[str]:
        sems = list(semantics)
        return [s for s in sems if not self.value_for(s, page_semantics=sems)]

    def observe_pincode_mismatch(self, page_pincodes: Iterable[str]) -> Optional[str]:
        """Compare pincodes seen in page text with the intent's. Returns a detail string on mismatch."""
        want = self.slot("pincode")
        if not want:
            return None
        for p in page_pincodes:
            p = digits(p)
            if PINCODE_RE.match(p) and p != want:
                return f"page shows delivery pincode {p}, intent is {want}"
        return None


def pincodes_in(text: str) -> list[str]:
    return re.findall(r"(?<!\d)[1-9]\d{5}(?!\d)", norm_digits(text or ""))


# ----------------------------------------------------------------------------
# preferences (user choices for this order)


@dataclass(frozen=True)
class Prefs:
    payment_pref: str = ""  # upi | card | cod | wallet | netbanking | ""
    stored_instrument: str = ""  # label fragment of the saved instrument the user wants (e.g. "4242")
    slot_pref: str = "earliest"  # earliest | cheapest | <label text>
    terms_ok: frozenset = frozenset()  # registrable hosts where the user explicitly accepted terms
    allow_fee_kinds: frozenset = frozenset()  # e.g. frozenset({"tip"}) if the user asked for a tip
    pwyw_amount: Optional[Decimal] = None
    allow_cod: bool = True
    emi_ok: bool = False
    pick_threshold: float = 0.6
    pick_margin: float = 0.1
    min_fill_confidence: float = 0.7
    plan_pref: str = ""  # subscription plan label fragment
    recurring_period: str = ""
    trial_ok: bool = False
