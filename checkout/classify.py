"""ML-free field classification.

``classify_graph(graph)`` turns every field/choice/file/captcha node of a FormGraph into a
``Classified`` (semantic + confidence + evidence + sensitivity + fill policy) using only
deterministic signals: input type, WHATWG autocomplete tokens, name/id/formcontrolname suffixes,
label/aria/placeholder/nearby text via the bilingual lexicon, pattern/maxlength/inputmode,
select options, grouping (OTP boxes, split card number, choice groups) and page context.

Nothing here sees field *values*. Low-confidence nodes are flagged ``needs_fallback`` so the
(optional) model fallback can look at their *descriptions* only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Iterable, Mapping, Optional

from . import lexicon as lx
from .types import Classified, FormGraph, Group, Node, Semantic

FALLBACK_THRESHOLD = 0.55
UNKNOWN = "unknown"

# ----------------------------------------------------------------------------
# semantic policy: name -> (sensitivity, fill)

_POLICY: dict[str, tuple[str, str]] = {
    "auth.password": ("secret", "wallet"),
    "auth.password_new": ("secret", "user"),
    "auth.otp": ("secret", "user"),
    "auth.captcha_answer": ("secret", "user"),
    "captcha": ("secret", "user"),
    "auth.identifier": ("pii", "wallet"),
    "auth.username": ("pii", "wallet"),
    "auth.remember_me": ("none", "skip"),
    "contact.email": ("pii", "wallet"),
    "contact.phone": ("pii", "wallet"),
    "contact.phone_country": ("pii", "wallet"),
    "contact.name": ("pii", "wallet"),
    "contact.first_name": ("pii", "wallet"),
    "contact.last_name": ("pii", "wallet"),
    "contact.dob": ("pii", "wallet"),
    "contact.gender": ("pii", "wallet"),
    "contact.email_or_phone": ("pii", "wallet"),
    "pax.name": ("pii", "wallet"),
    "pax.age": ("pii", "intent"),
    "pax.gender": ("pii", "intent"),
    "pax.id": ("pii", "user"),
    "pax.count": ("none", "intent"),
    "pax.seat": ("none", "choice"),
    "addr.line1": ("pii", "wallet"),
    "addr.line2": ("pii", "wallet"),
    "addr.flat": ("pii", "wallet"),
    "addr.society": ("pii", "wallet"),
    "addr.tower": ("pii", "wallet"),
    "addr.landmark": ("pii", "wallet"),
    "addr.city": ("pii", "wallet"),
    "addr.state": ("pii", "wallet"),
    "addr.pincode": ("pii", "wallet"),
    "addr.country": ("pii", "wallet"),
    "addr.company": ("pii", "wallet"),
    "addr.gst": ("pii", "wallet"),
    "addr.label": ("none", "choice"),
    "addr.search": ("none", "intent"),
    "addr.instructions": ("none", "intent"),
    "addr.default": ("none", "skip"),
    "addr.ship_different": ("none", "skip"),
    "addr.same_as_shipping": ("none", "skip"),
    "pay.card.number": ("secret", "wallet"),
    "pay.card.expiry": ("secret", "wallet"),
    "pay.card.expiry_month": ("secret", "wallet"),
    "pay.card.expiry_year": ("secret", "wallet"),
    "pay.card.cvv": ("secret", "user"),
    "pay.card.name": ("pii", "wallet"),
    "pay.upi.vpa": ("pii", "wallet"),
    "pay.method": ("none", "choice"),
    "pay.amount": ("none", "intent"),
    "pay.bank": ("none", "choice"),
    "pay.use_wallet": ("none", "skip"),
    "promo.code": ("none", "skip"),
    "tip.amount": ("none", "skip"),
    "order.note": ("none", "intent"),
    "bill.consumer_no": ("pii", "intent"),
    "bill.biller": ("none", "intent"),
    "bill.region": ("none", "intent"),
    "plan.choice": ("none", "choice"),
    "search.query": ("none", "intent"),
    "qty": ("none", "intent"),
    "variant.size": ("none", "intent"),
    "variant.color": ("none", "intent"),
    "variant.option": ("none", "intent"),
    "slot.choice": ("none", "choice"),
    "shipping.option": ("none", "choice"),
    "consent.terms": ("none", "user"),
    "consent.marketing": ("none", "skip"),
    "consent.save_info": ("none", "skip"),
    "consent.save_card": ("none", "skip"),
    "consent.create_account": ("none", "skip"),
    "consent.recurring": ("none", "user"),
    "upsell.addon": ("none", "skip"),
    "file.prescription": ("pii", "user"),
    "file.upload": ("pii", "user"),
    "gate.age": ("none", "user"),
    "travel.origin": ("none", "intent"),
    "travel.destination": ("none", "intent"),
    "travel.date": ("none", "intent"),
    "travel.class": ("none", "intent"),
    UNKNOWN: ("none", "skip"),
}
ALL_SEMANTICS = frozenset(_POLICY)
SECRET_SEMANTICS = frozenset(k for k, v in _POLICY.items() if v[0] == "secret")
CHOICE_ONLY = frozenset(k for k, v in _POLICY.items() if v[1] == "choice")

# fields that only make sense as checkboxes / toggles
_CHECKBOX_SEMS = frozenset({
    "consent.terms", "consent.marketing", "consent.save_info", "consent.save_card", "consent.create_account",
    "consent.recurring", "auth.remember_me", "addr.default", "addr.same_as_shipping", "addr.ship_different",
    "upsell.addon", "pay.use_wallet", "gate.age", "tip.amount",
})
_TEXT_NEVER = _CHECKBOX_SEMS - {"tip.amount"}

ADDRESS_JOIN_ORDER = ("addr.flat", "addr.society", "addr.tower", "addr.line1", "addr.line2", "addr.landmark")

_FAMILIES = (
    frozenset({"contact.email", "auth.identifier", "auth.username"}),
    frozenset({"contact.phone", "auth.identifier"}),
    frozenset({"addr.line1", "addr.flat", "addr.society", "addr.tower"}),
    frozenset({"addr.line2", "addr.landmark"}),
    frozenset({"auth.password", "auth.password_new"}),
    frozenset({"pay.card.expiry", "pay.card.expiry_month", "pay.card.expiry_year"}),
    frozenset({"file.upload", "file.prescription"}),
    frozenset({"contact.name", "contact.first_name", "contact.last_name", "pax.name"}),
    frozenset({"contact.dob", "travel.date"}),
    frozenset({"pay.method", "pay.bank"}),
)


def semantic_policy(name: str) -> tuple[str, str]:
    return _POLICY.get(name, _POLICY[UNKNOWN])


def compatible(a: str, b: str) -> bool:
    return a == b or any(a in f and b in f for f in _FAMILIES)


def make_semantic(name: str, confidence: float, evidence: Iterable[str] = (), *, fill: Optional[str] = None,
                  force_secret: bool = False) -> Semantic:
    if name not in _POLICY:
        name = UNKNOWN
    sens, f = _POLICY[name]
    if force_secret:
        sens = "secret"
    return Semantic(name=name, confidence=round(max(0.0, min(0.99, confidence)), 3),
                    evidence=tuple(evidence), sensitivity=sens, fill=fill or f)


# ----------------------------------------------------------------------------
# autocomplete

_AC_MAP = {
    "name": "contact.name", "given-name": "contact.first_name", "family-name": "contact.last_name",
    "additional-name": None, "honorific-prefix": "contact.gender", "nickname": None,
    "email": "contact.email", "username": "auth.username", "impp": None,
    "tel": "contact.phone", "tel-national": "contact.phone", "tel-local": "contact.phone",
    "tel-area-code": "contact.phone", "tel-extension": None, "tel-country-code": "contact.phone_country",
    "street-address": "addr.line1", "address-line1": "addr.line1", "address-line2": "addr.line2",
    "address-line3": "addr.line2", "address-level1": "addr.state", "address-level2": "addr.city",
    "address-level3": "addr.line2", "address-level4": "addr.line2", "postal-code": "addr.pincode",
    "country": "addr.country", "country-name": "addr.country", "organization": "addr.company",
    "current-password": "auth.password", "new-password": "auth.password_new", "one-time-code": "auth.otp",
    "cc-number": "pay.card.number", "cc-exp": "pay.card.expiry", "cc-exp-month": "pay.card.expiry_month",
    "cc-exp-year": "pay.card.expiry_year", "cc-csc": "pay.card.cvv", "cc-name": "pay.card.name",
    "cc-given-name": "pay.card.name", "cc-family-name": "pay.card.name", "cc-additional-name": "pay.card.name",
    "cc-type": "pay.method", "bday": "contact.dob", "bday-day": "contact.dob", "bday-month": "contact.dob",
    "bday-year": "contact.dob", "sex": "contact.gender", "transaction-amount": "pay.amount",
    "transaction-currency": None, "organization-title": None, "url": None, "photo": None, "language": None,
}
_AC_IGNORE = frozenset({"on", "off", "none", "nope", "disabled", "false", "no", "new", "chrome-off", "random"})
_AC_CONTACT_HINT = frozenset({"home", "work", "mobile", "fax", "pager"})


@dataclass(frozen=True)
class AutocompleteInfo:
    field: str = ""
    section: str = ""  # "shipping" | "billing" | ""
    webauthn: bool = False
    named_section: str = ""
    valid: bool = False
    semantic: Optional[str] = None


def parse_autocomplete(tokens: Iterable[str]) -> AutocompleteInfo:
    """WHATWG autocomplete grammar: [section-*] [shipping|billing] [home|work|mobile|fax|pager] field [webauthn]."""
    toks = []
    for t in tokens:
        toks.extend(str(t).lower().split())
    if not toks:
        return AutocompleteInfo()
    webauthn = toks[-1] == "webauthn"
    if webauthn:
        toks = toks[:-1]
    section = ""
    named = ""
    field_name = ""
    field_tokens: list[str] = []
    for t in toks:
        if t.startswith("section-"):
            named = t
        elif t in ("shipping", "billing"):
            section = t
        elif t in _AC_CONTACT_HINT:
            continue
        elif t in _AC_IGNORE and not field_name:
            return AutocompleteInfo(valid=False, webauthn=webauthn)
        else:
            field_name = t
            field_tokens.append(t)
    if len(field_tokens) > 1 and "username" in field_tokens:
        others = [t for t in field_tokens if t != "username"]
        field_name = others[0]  # "email username" style: the other token is the real field kind
    if not field_name:
        # bare "webauthn" or "shipping" only
        return AutocompleteInfo(section=section, webauthn=webauthn, named_section=named, valid=False)
    sem = _AC_MAP.get(field_name)
    valid = field_name in _AC_MAP
    return AutocompleteInfo(field=field_name, section=section, webauthn=webauthn, named_section=named,
                            valid=valid, semantic=sem)


# ----------------------------------------------------------------------------
# helpers

_NOISE = frozenset({"optional", "required", "mandatory", "star", "asterisk"})
_NAME_ONLY = {
    ("q",): "search.query", ("query",): "search.query", ("keyword",): "search.query", ("kw",): "search.query",
    ("search",): "search.query", ("s",): "search.query", ("pin",): "addr.pincode", ("zip",): "addr.pincode",
    ("pwd",): "auth.password", ("pass",): "auth.password", ("tel",): "contact.phone", ("otp",): "auth.otp",
    ("cvv",): "pay.card.cvv", ("cvc",): "pay.card.cvv", ("vpa",): "pay.upi.vpa", ("qty",): "qty",
    ("email",): "contact.email", ("mobile",): "contact.phone", ("phone",): "contact.phone",
    ("city",): "addr.city", ("state",): "addr.state", ("country",): "addr.country",
    ("coupon",): "promo.code", ("promo",): "promo.code", ("captcha",): "auth.captcha_answer",
}
_ATTR_NAME_KEYS = ("formcontrolname", "data_field", "data_testid", "data_qa", "ng_reflect_name", "data_name",
                   "field", "data_cy", "data_test", "data_automation_id", "data_id", "data_type", "data_input")
_ATTR_STATE_KEYS = ("aria_pressed", "aria_checked", "aria_selected")

_RE_PIN = re.compile(r"(\\d|\[0-9\]|\[1-9\]\[0-9\])\{?6\}?|\[1-9\]\[0-9\]\{5\}|\{6\}")
_RE_PHONE = re.compile(r"\[6-9\]\\d\{9\}|\\d\{10\}|\[0-9\]\{10\}|\{10\}")
_RE_CARD = re.compile(r"\{1[3-9]\}|\{1[3-9],\s*\d+\}|\{13,19\}|\{16\}")
_RE_EXP = re.compile(r"\b(mm|m m)\s*[/\- ]\s*(yy|yyyy|y y)\b|\bmm\s*/\s*yy", re.I)
_RE_VPA = re.compile(r"@\s*(upi|ybl|oksbi|okaxis|okhdfcbank|okicici|paytm|ibl|axl|apl|fbl|sbi|axis|icici|bank|"
                     r"gpay|phonepe|\w{2,12}bank)\b|\bupi\b.*@|\w+@\w+\b(?!\.)", re.I)
_RE_EMAIL_PH = re.compile(r"\b[\w.\-]+@[\w\-]+\.[a-z]{2,}", re.I)
_RE_PHONE_PH = re.compile(r"(\+?91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}|\b[6-9]\d{9}\b|\b\d{10}\b|\b10[\s\-]?digit\b|"
                          r"\+\d{1,3}[\s\-]\d{3,}", re.I)
_RE_CARD_PH = re.compile(r"(\d{4}|•{4}|\*{4}|x{4})[\s\-](\d{4}|•{4}|\*{4}|x{4})[\s\-](\d{4}|•{4}|\*{4}|x{4})", re.I)
_RE_PIN_PH = re.compile(r"^\s*[1-9]\d{5}\s*$")
_RE_YEARS4 = re.compile(r"^(20[2-5]\d)$")
_RE_YEARS2 = re.compile(r"^(2[5-9]|3\d|4\d)$")


def _clean_tokens(text: str) -> tuple[str, ...]:
    return tuple(t for t in lx.tokenize(text) if t not in _NOISE)


def node_label(n: Node) -> str:
    """Best human label for a node (used for choice options and descriptions)."""
    return n.label or n.text or n.aria or n.title or n.placeholder or n.nearby or n.name or ""


def _truthy(v: str) -> bool:
    return v.lower() in ("true", "1", "yes", "password")


@dataclass
class _Cand:
    name: str
    parts: list = field(default_factory=list)  # (group, score, evidence)

    def add(self, group: str, score: float, evidence: str) -> None:
        if score > 0:
            self.parts.append((group, min(0.99, score), evidence))

    @property
    def score(self) -> float:
        rem = 1.0
        for _, s, _ in self.parts:
            rem *= 1.0 - s
        return 1.0 - rem

    def group_best(self, group: str) -> float:
        return max((s for g, s, _ in self.parts if g == group), default=0.0)


_LEN_MULT = {1: 0.85, 2: 0.95}


def _text_signals(cands: dict[str, _Cand], group: str, weight: float, label: str, text: str,
                  secondary_scale: float = 0.5) -> None:
    toks = _clean_tokens(text)
    if not toks:
        return
    ms = lx.match_fields(toks)
    if not ms:
        return
    per: dict[str, float] = {}
    for m in ms:
        sc = weight * m.strength * _LEN_MULT.get(m.length, 1.0)
        per[m.key] = 1.0 - (1.0 - per.get(m.key, 0.0)) * (1.0 - sc)  # several hits for one semantic reinforce it
    ranked = sorted(per.items(), key=lambda kv: -kv[1])
    for i, (key, sc) in enumerate(ranked):
        if i > 0:
            sc *= secondary_scale
        cands.setdefault(key, _Cand(key)).add(group, sc, f"{label}:{text.strip()[:40]!r}->{key}")


def _options_signals(cands: dict[str, _Cand], options: tuple[str, ...], tokens_ctx: frozenset[str]) -> None:
    opts = [o for o in options if o and o.strip()]
    if len(opts) < 2:
        return
    norm = [" ".join(lx.tokenize(o)) for o in opts]
    n = len(norm)

    def frac(pred) -> float:
        return sum(1 for o in norm if pred(o)) / n

    def add(name: str, score: float, ev: str) -> None:
        cands.setdefault(name, _Cand(name)).add("opts", score, f"opts:{ev}")

    if frac(lambda o: bool(re.match(r"^(plus )?\d{1,3}( |$)", o)) and "plus" in o or o.startswith("91")) >= 0.5 and n >= 3:
        add("contact.phone_country", 0.8, "dial-codes")
    if frac(lambda o: o in lx.INDIAN_STATES) >= 0.4:
        add("addr.state", 0.85, "states")
    if frac(lambda o: o in lx.COUNTRY_WORDS) >= 0.3:
        add("addr.country", 0.85, "countries")
    months = sum(1 for o in norm if o in lx.MONTH_WORDS or re.fullmatch(r"(0?[1-9]|1[0-2])( .*)?", o or ""))
    nums = [o for o in norm if re.fullmatch(r"\d{1,2}", o or "")]
    if n >= 12 and months >= 12 and (tokens_ctx & {"exp", "expiry", "expiration", "card", "mm", "month", "valid"}):
        add("pay.card.expiry_month", 0.75, "months")
    elif n >= 12 and len(nums) >= 12 and tokens_ctx & {"exp", "expiry", "expiration", "mm", "month", "valid"}:
        add("pay.card.expiry_month", 0.7, "months")
    elif months >= 12:
        add("pay.card.expiry_month", 0.35, "months")
    ys4 = sum(1 for o in norm if _RE_YEARS4.match(o))
    ys2 = sum(1 for o in norm if _RE_YEARS2.match(o))
    if (ys4 >= 5 or ys2 >= 5) and tokens_ctx & {"exp", "expiry", "expiration", "yy", "year", "valid", "card"}:
        add("pay.card.expiry_year", 0.7, "years")
    elif ys4 >= 5 or ys2 >= 5:
        add("pay.card.expiry_year", 0.3, "years")
    if frac(lambda o: any(w in o.split() for w in lx.GENDER_WORDS)) >= 0.5:
        add("contact.gender", 0.8, "gender-words")
    cardish = re.compile(r"\b(visa|mastercard|rupay|amex|maestro|ending in|pay balance|gift card|amazon pay|paypal|"
                         r"google pay|apple pay|gpay|phonepe|paytm|cash|cod)\b|x{3,}|\d{4}$")
    pay_hits = sum(1 for o in norm if cardish.search(o) or o in lx.PAYMENT_OPTION_WORDS or
                   any(" ".join(lx.tokenize(w)) in o for w in ("upi", "net banking", "netbanking", "cash on delivery",
                                                               "credit card", "debit card", "wallet")))
    pay_hits += sum(1 for o in norm if not (cardish.search(o) or o in lx.PAYMENT_OPTION_WORDS) and
                    re.search(r"\b(debit|credit)( or| and)? ?(debit|credit)?( card|cards)?\b", o) and "card" in o)
    if pay_hits >= 2:
        add("pay.method", 0.85, "payment-words")
    bank_hits = sum(1 for o in norm if re.search(r"\b(sbi|hdfc|icici|axis|kotak|pnb|bob|idfc|yes bank|indusind|"
                                                  r"canara|union bank|federal|rbl|citi|bank)\b", o))
    real_opts = [o for o in norm if not re.match(r"^(select|choose|pick|please select|please choose)\b", o)]
    if bank_hits >= 3 or (bank_hits >= 2 and real_opts and bank_hits >= 0.8 * len(real_opts)):
        add("pay.bank", 0.85, "banks")
    if frac(lambda o: any(w in lx.ADDRESS_LABEL_WORDS for w in o.split())) >= 0.6 and n <= 6:
        add("addr.label", 0.85, "address-labels")
    if frac(lambda o: any(w in lx.SLOT_WORDS for w in o.split()) or re.search(r"\d\s*(am|pm)|\d{1,2}[:.]\d{2}", o)) >= 0.5:
        add("slot.choice", 0.75, "slot-words")
    if frac(lambda o: any(w in lx.SHIPPING_WORDS for w in o.split())) >= 0.5:
        add("shipping.option", 0.6, "shipping-words")
    if frac(lambda o: o in lx.SIZE_WORDS or re.fullmatch(r"(uk|us|eu)?\s?\d{1,2}(\.5)?", o or "")) >= 0.6 and n >= 3 and months < 12:
        add("variant.size", 0.8, "size-words")
    if frac(lambda o: any(w in lx.COLOR_WORDS for w in o.split()[:3])) >= 0.6 and n >= 2:
        add("variant.color", 0.8, "color-words")
    if n >= 2 and frac(lambda o: any(w in lx.FREQUENCY_WORDS for w in o.split())) >= 0.6 and \
            sum(1 for o in norm if any(w in lx.FREQUENCY_WORDS for w in o.split())) >= 2:
        add("plan.choice", 0.7, "frequency-words")
    # recharge / data / subscription packs: each option states a price with a validity or data allowance
    if n >= 2 and frac(lambda o: bool(re.search(r"\b(\d+ ?(days?|months?|mo|gb|mb|tb|gbps|mbps)|validity|unlimited)\b", o))
                       and bool(re.search(r"\d", o))) >= 0.7:
        add("plan.choice", 0.65, "validity-or-data-options")
    if n >= 2 and frac(lambda o: "prescription" in o.split()) >= 0.5:
        add("file.prescription", 0.7, "prescription-options")
    if sum(1 for o in norm if any(w in lx.PLAN_WORDS for w in o.split())) >= 2 and frac(
            lambda o: any(w in lx.PLAN_WORDS for w in o.split())) >= 0.5:
        add("plan.choice", 0.6, "plan-words")
    if n >= 3 and len(nums) == n and nums[:2] in (["1", "2"], ["0", "1"]) and not tokens_ctx & {"month", "mm", "exp"}:
        add("qty", 0.6, "small-int-range")


def _weak_shape_signals(cands: dict[str, _Cand], n: Node, label_ctx: bool) -> None:
    pat = n.pattern or ""
    ml = n.maxlength
    im = (n.inputmode or "").lower()
    numeric = im in ("numeric", "tel", "decimal") or n.input_type in ("tel", "number")

    def add(name: str, score: float, ev: str) -> None:
        cands.setdefault(name, _Cand(name)).add("pat", score, ev)

    if pat:
        if _RE_PIN.search(pat) and "{10}" not in pat:
            add("addr.pincode", 0.4, "pattern:6-digit")
        if _RE_PHONE.search(pat):
            add("contact.phone", 0.4, "pattern:10-digit")
        if _RE_CARD.search(pat):
            add("pay.card.number", 0.4, "pattern:card-len")
        if re.search(r"\{3,4\}|\{3\}|\{4\}", pat) and ml in (3, 4):
            add("pay.card.cvv", 0.25, "pattern:3-4-digit")
    if ml and numeric:
        if ml == 6:
            add("addr.pincode", 0.2, "maxlength:6")
            add("auth.otp", 0.2, "maxlength:6")
        elif ml == 10:
            add("contact.phone", 0.35, "maxlength:10")
        elif ml == 4:
            add("auth.otp", 0.15, "maxlength:4")
            add("pay.card.cvv", 0.15, "maxlength:4")
        elif ml == 3:
            add("pay.card.cvv", 0.3, "maxlength:3")
        elif ml in (16, 19, 23):
            add("pay.card.number", 0.35, f"maxlength:{ml}")
        elif ml == 2:
            add("pay.card.expiry_month", 0.12, "maxlength:2")
            add("pay.card.expiry_year", 0.12, "maxlength:2")
    if ml == 5 and not numeric and n.input_type == "text":
        pass


def _placeholder_signals(cands: dict[str, _Cand], n: Node) -> None:
    ph = n.placeholder or ""
    if not ph:
        return

    def add(name: str, score: float, ev: str) -> None:
        cands.setdefault(name, _Cand(name)).add("placeholder", score, ev)

    low = ph.strip().lower()
    toks = lx.tokenize(ph)
    if _RE_EXP.search(low) or toks in (("mm", "yy"), ("mm", "yyyy")) or low.replace(" ", "") in ("mm/yy", "mm/yyyy", "mmyy"):
        add("pay.card.expiry", 0.88, "placeholder:MM/YY")
    elif toks == ("mm",):
        add("pay.card.expiry_month", 0.7, "placeholder:MM")
    elif toks in (("yy",), ("yyyy",)):
        add("pay.card.expiry_year", 0.7, "placeholder:YY")
    if _RE_CARD_PH.search(ph):
        add("pay.card.number", 0.85, "placeholder:card-shape")
    if _RE_VPA.search(ph) and "@" in ph and not _RE_EMAIL_PH.search(ph):
        add("pay.upi.vpa", 0.9, "placeholder:vpa-shape")
    elif _RE_EMAIL_PH.search(ph):
        add("contact.email", 0.75, "placeholder:email-shape")
    if _RE_PHONE_PH.search(ph) and not _RE_CARD_PH.search(ph):
        add("contact.phone", 0.7, "placeholder:phone-shape")
    if _RE_PIN_PH.match(ph) and (n.maxlength in (0, 6)):
        add("addr.pincode", 0.65, "placeholder:pin-shape")
    if re.fullmatch(r"(dd|d d)\s*[/\-.]\s*mm\s*[/\-.]\s*yyyy|mm\s*/\s*dd\s*/\s*yyyy|yyyy\s*-\s*mm\s*-\s*dd", low):
        add("travel.date", 0.45, "placeholder:date-shape")
    if re.fullmatch(r"[•*x]{3,4}|\d{3,4}", ph.strip(), re.I) and n.maxlength in (3, 4):
        add("pay.card.cvv", 0.4, "placeholder:cvv-shape")


def _type_signals(cands: dict[str, _Cand], n: Node) -> None:
    t = (n.input_type or "").lower()
    role = (n.role or "").lower()

    def add(name: str, score: float, ev: str) -> None:
        cands.setdefault(name, _Cand(name)).add("type", score, ev)

    if t == "password" or _truthy(n.attr("is_password")) or _truthy(n.attr("ispassword")) or role == "password":
        add("auth.password", 0.82, "type:password")
    elif t == "email":
        add("contact.email", 0.6, "type:email")
    elif t == "tel":
        add("contact.phone", 0.55, "type:tel")
    elif t == "search" or role == "searchbox":
        add("search.query", 0.85, "type:search")
    elif t == "file":
        add("file.upload", 0.8, "type:file")
    elif t == "date":
        add("travel.date", 0.3, "type:date")
    elif t == "number" and (n.name or n.ident).lower() in ("quantity", "qty"):
        add("qty", 0.7, "type:number+name")


def _name_signals(cands: dict[str, _Cand], n: Node) -> None:
    sources = [("name", n.name, 0.8), ("id", n.ident, 0.7)]
    for key in _ATTR_NAME_KEYS:
        v = n.attr(key)
        if v:
            sources.append((key, v, 0.8))
    for label, text, w in sources:
        if not text:
            continue
        segs = [x for x in re.split(r"[\[\]\.\$]+", text) if x]
        if len(segs) > 1 and lx.match_fields(segs[-1]):
            text = segs[-1]  # billing_address[postalCode]: the leaf names the field, the prefix only scopes it
        toks = _clean_tokens(text)
        if toks in _NAME_ONLY:
            nm = _NAME_ONLY[toks]
            cands.setdefault(nm, _Cand(nm)).add("name", 0.7 if label != "id" else 0.55, f"{label}:{text[:30]!r}->{nm}")
        _text_signals(cands, "name", w, label, text)


def _label_signals(cands: dict[str, _Cand], n: Node) -> None:
    for label, text, w in (("label", n.label, 1.0), ("aria", n.aria, 0.95), ("placeholder", n.placeholder, 0.75),
                           ("title", n.title, 0.5)):
        if text:
            _text_signals(cands, "label", w, label, text)
    if n.kind == "choice" and n.text:
        _text_signals(cands, "label", 0.9, "text", n.text)
    if (n.input_type in ("radio", "checkbox") or n.kind == "choice" or n.role in ("radio", "option")) and not cands.get("addr.label"):
        lab = " ".join(lx.tokenize(n.label or n.text or n.aria))
        if lab in lx.ADDRESS_LABEL_WORDS:
            cands.setdefault("addr.label", _Cand("addr.label")).add("label", 0.7, f"option-word:{lab}")
        elif lab in lx.PAYMENT_OPTION_WORDS or any(w in lab.split() for w in ("upi", "wallet", "netbanking")):
            cands.setdefault("pay.method", _Cand("pay.method")).add("label", 0.7, f"option-word:{lab}")
    if n.nearby:
        _text_signals(cands, "near", 0.35, "nearby", n.nearby)


def _ac_signals(cands: dict[str, _Cand], n: Node) -> AutocompleteInfo:
    info = parse_autocomplete(n.autocomplete)
    if info.valid and info.semantic:
        cands.setdefault(info.semantic, _Cand(info.semantic)).add(
            "ac", 0.92, f"ac:{info.field}" + (f"({info.section})" if info.section else ""))
    return info


def _apply_kind_filters(cands: dict[str, _Cand], n: Node) -> None:
    t = (n.input_type or "").lower()
    is_toggle = t in ("checkbox", "radio") and n.kind != "choice" or n.role in ("checkbox", "switch")
    for name, c in list(cands.items()):
        if is_toggle and t == "checkbox" and name not in _CHECKBOX_SEMS:
            c.parts = [(g, s * 0.4, e + "|x-checkbox") for g, s, e in c.parts]
        elif (not is_toggle and n.kind == "field" and name in _TEXT_NEVER
              and n.tag not in ("button", "div", "span", "a") and n.role not in ("checkbox", "switch")):
            c.parts = [(g, s * 0.3, e + "|x-text") for g, s, e in c.parts]


_GROUP_PRIORITY = ("ac", "type", "label", "name", "placeholder", "opts", "pat", "near")


def _decide(cands: dict[str, _Cand], n: Node) -> tuple[str, float, list[str], bool]:
    if not cands:
        return UNKNOWN, 0.0, ["no-signal"], False
    ranked = sorted(cands.values(), key=lambda c: -c.score)
    top = ranked[0]
    evidence: list[str] = []
    # password-typed field masking another secret (CVV, OTP, PIN shown as password)
    pw = cands.get("auth.password")
    if pw and any(g == "type" for g, _, _ in pw.parts):
        for c in ranked:
            if c.name in ("pay.card.cvv", "auth.otp", "pay.card.number", "pay.upi.vpa") and \
               (c.group_best("label") >= 0.6 or c.group_best("name") >= 0.6 or c.group_best("ac") >= 0.6):
                top = c
                evidence.append("password-typed secret field")
                break
        else:
            # a new-password signal beats current password
            np_ = cands.get("auth.password_new")
            if np_ and np_.score >= 0.5:
                top = np_
            else:
                top = pw if pw.score >= 0.5 or top.name in ("contact.name",) else top
    conf = top.score
    # autocomplete is authoritative when it names a field the label does not contradict
    ac_pick = [c for c in ranked if c.group_best("ac") > 0]
    if ac_pick and top.name != ac_pick[0].name and compatible(top.name, ac_pick[0].name):
        top = ac_pick[0]
    if top.name == "file.upload":
        spec = [c for c in ranked if c.name.startswith("file.") and c.name != "file.upload"]
        if spec:
            top = spec[0]
    # disagreement between independent strong signals
    strong: dict[str, str] = {}
    for g in ("ac", "type", "label", "name"):
        if g == "type" and not any(c.name in ("auth.password", "search.query", "file.upload") and
                                   c.group_best("type") >= 0.5 for c in ranked):
            continue  # type=email/tel/date are weak hints, never a veto over label/name evidence
        if g == "type" and top.name in ("pay.card.cvv", "auth.otp", "pay.card.number", "pay.upi.vpa") \
                and "password-typed secret field" in evidence:
            continue  # masked CVV/OTP/PIN fields are type=password by design; not a disagreement
        best = max(ranked, key=lambda c: c.group_best(g))
        if best.group_best(g) >= 0.5:
            strong[g] = best.name
    names = set(strong.values())
    disagree = len(names) > 1 and not all(compatible(a, b) for a in names for b in names)
    if disagree:
        for g in _GROUP_PRIORITY:
            if g in strong:
                top = cands[strong[g]]
                break
        conf = top.score * 0.65
        evidence.append("disagree:" + ",".join(f"{g}={v}" for g, v in strong.items()))
    # ambiguity with a close, incompatible runner-up
    for c in ranked:
        if c is top:
            continue
        if c.score >= top.score * 0.8 and not compatible(c.name, top.name) and not disagree \
                and "password-typed secret field" not in evidence:
            conf = min(conf, top.score * 0.8)
            evidence.append(f"ambiguous:{c.name}")
        break
    evidence = [e for _, _, e in sorted(top.parts, key=lambda p: -p[1])][:4] + evidence
    return top.name, min(conf, 0.98), evidence, disagree


# ----------------------------------------------------------------------------
# page context


@dataclass(frozen=True)
class PageContext:
    tokens: tuple[str, ...] = ()
    url_tokens: tuple[str, ...] = ()
    has_password: bool = False
    has_card: bool = False
    n_addr: int = 0
    has_pax: bool = False
    login_like: bool = False
    page_hits: frozenset = frozenset()  # PAGE_PHRASES keys matched in title/headings/text


def _page_text_tokens(graph: FormGraph) -> tuple[tuple[str, ...], tuple[str, ...]]:
    parts = [graph.title]
    for n in graph.nodes:
        if n.kind == "text" and (n.text or n.label):
            parts.append(n.text or n.label)
    toks = lx.tokenize(" ".join(parts)[:4000])
    url_tokens = lx.tokenize((graph.url_path or "").replace("/", " ").replace("-", " ").replace(".", " "))
    return toks, url_tokens


def build_context(graph: FormGraph, results: Mapping[str, Semantic]) -> PageContext:
    toks, url_toks = _page_text_tokens(graph)
    sems = [(n, results[n.nid]) for n in graph.nodes if n.nid in results and n.visible]
    has_pw = any(s.name in ("auth.password", "auth.password_new") for _, s in sems)
    has_card = any(s.name.startswith("pay.card.") and s.confidence >= 0.5 for _, s in sems)
    n_addr = sum(1 for _, s in sems if s.name.startswith("addr.") and s.name not in (
        "addr.default", "addr.search", "addr.label", "addr.same_as_shipping", "addr.ship_different") and s.confidence >= 0.45)
    has_pax = any(s.name.startswith("pax.") and s.confidence >= 0.5 for _, s in sems)
    hits = frozenset(m.key for m in lx.match_page(toks))
    login_words = "login_words" in hits or any(t in lx.URL_TOKEN_KINDS["login"] for t in url_toks)
    login_like = (has_pw or login_words) and n_addr < 2 and not has_card and "bill_words" not in hits
    return PageContext(tokens=toks, url_tokens=url_toks, has_password=has_pw, has_card=has_card, n_addr=n_addr,
                       has_pax=has_pax or "ticket_words" in hits, login_like=login_like, page_hits=hits)


# ----------------------------------------------------------------------------
# core


def _classify_one(n: Node) -> tuple[Semantic, AutocompleteInfo]:
    cands: dict[str, _Cand] = {}
    info = _ac_signals(cands, n)
    _type_signals(cands, n)
    _label_signals(cands, n)
    _name_signals(cands, n)
    _placeholder_signals(cands, n)
    tokens_ctx = frozenset(lx.tokenize(" ".join((n.name, n.ident, n.label, n.placeholder, n.aria, n.nearby))))
    if n.options:
        _options_signals(cands, n.options, tokens_ctx)
    _weak_shape_signals(cands, n, bool(n.label))
    if info.webauthn:
        pass
    _apply_kind_filters(cands, n)
    name, conf, evidence, disagree = _decide(cands, n)
    if info.webauthn:
        evidence = evidence + ["ac:webauthn"]
    force_secret = (n.input_type == "password" or _truthy(n.attr("is_password")) or n.role == "password")
    sem = make_semantic(name, conf, evidence, force_secret=force_secret)
    return sem, info


def _apply_policy_flags(sem: Semantic, n: Node) -> Semantic:
    """Fill policy never loosens: hidden/readonly/disabled fields are never filled."""
    ev = list(sem.evidence)
    fill = sem.fill
    if not n.visible:
        fill = "skip"
        ev.append("hidden")
    elif n.readonly:
        fill = "skip"
        ev.append("readonly")
    elif n.disabled:
        fill = "skip"
        ev.append("disabled")
    if fill == sem.fill and len(ev) == len(sem.evidence):
        return sem
    return replace(sem, fill=fill, evidence=tuple(ev))


def classify_node(node: Node) -> Semantic:
    """Context-free classification of a single node."""
    if node.kind == "captcha":
        return make_semantic("captcha", 0.95, ["kind:captcha"])
    sem, _ = _classify_one(node)
    return _apply_policy_flags(sem, node)


_FIELD_KINDS = ("field", "choice", "file", "captcha")


def _is_choice_node(n: Node) -> bool:
    if n.kind == "choice":
        return True
    t = (n.input_type or "").lower()
    if t == "radio" or n.role in ("radio", "menuitemradio", "tab", "option"):
        return True
    return False


def _group_nodes(graph: FormGraph, nodes: list[Node]) -> list[tuple[str, str, list[Node]]]:
    """Choice groups: (gid, legend, members). Observer groups first, else name/hint, else contiguous runs."""
    by_nid = {n.nid: n for n in nodes}
    used: set[str] = set()
    out: list[tuple[str, str, list[Node]]] = []
    for g in graph.groups:
        if g.kind not in ("choice", "radio", "form") and g.kind != "":
            continue
        members = [by_nid[x] for x in g.nids if x in by_nid and _is_choice_node(by_nid[x])]
        if len(members) >= 2:
            out.append((g.gid or f"choice:{members[0].nid}", g.legend, members))
            used.update(m.nid for m in members)
    rest = [n for n in nodes if _is_choice_node(n) and n.nid not in used]
    buckets: dict[tuple[str, str], list[Node]] = {}
    order: list[tuple[str, str]] = []
    for n in rest:
        key_name = n.group_hint or (n.name if (n.input_type or "").lower() == "radio" and n.name else "")
        if key_name:
            key = (n.frame_path, key_name)
        else:
            key = None
        if key is None:
            continue
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(n)
    for key in order:
        if len(buckets[key]) >= 2:
            ms = buckets[key]
            out.append((f"choice:{key[1]}:{ms[0].nid}", "", ms))
            used.update(m.nid for m in ms)
    # contiguous runs of un-named choice nodes
    run: list[Node] = []

    def flush() -> None:
        if len(run) >= 2:
            out.append((f"choice:{run[0].nid}", "", list(run)))
            used.update(m.nid for m in run)
        run.clear()

    for n in graph.nodes:
        if n.kind in ("text", "frame", "total"):
            continue
        if _is_choice_node(n) and n.nid not in used:
            if run and run[-1].frame_path != n.frame_path:
                flush()
            run.append(n)
        else:
            flush()
    flush()
    return out


def _classify_choice_group(gid: str, legend: str, members: list[Node], pctx: Optional[PageContext]) -> Semantic:
    cands: dict[str, _Cand] = {}
    leg = legend or next((m.nearby for m in members if m.nearby), "") or next((m.title for m in members if m.title), "")
    if leg:
        _text_signals(cands, "label", 1.0, "legend", leg)
    labels = tuple(node_label(m) for m in members)
    ctx = frozenset(lx.tokenize(leg))
    _options_signals(cands, labels, ctx)
    # group-level name (radio name attribute)
    nm = members[0].name or members[0].group_hint
    if nm:
        _text_signals(cands, "name", 0.8, "name", nm)
    for m in members[:1]:
        for key in _ATTR_NAME_KEYS:
            v = m.attr(key)
            if v:
                _text_signals(cands, "name", 0.8, key, v)
    # drop text-only consent semantics for a multi-option group
    for k in list(cands):
        if k in _TEXT_NEVER:
            del cands[k]
    name, conf, evidence, _ = _decide(cands, members[0])
    if name not in CHOICE_ONLY and name != UNKNOWN:
        # a choice group of a non-choice semantic (e.g. variant.size tiles) is still a choice to the engine
        pass
    sem = make_semantic(name, conf, evidence + [f"group:{len(members)} options"], fill="choice")
    return sem


def _otp_runs(nodes: list[Node]) -> list[list[Node]]:
    runs: list[list[Node]] = []
    cur: list[Node] = []
    for n in nodes:
        one = n.kind == "field" and n.maxlength == 1 and (n.input_type or "text").lower() in (
            "text", "tel", "number", "password", "") and n.visible and n.tag in ("input", "")
        if one and cur and cur[-1].frame_path != n.frame_path:
            if len(cur) >= 1:
                runs.append(cur)
            cur = []
        if one:
            cur.append(n)
        else:
            if n.kind in ("text", "frame"):
                continue
            if cur:
                runs.append(cur)
                cur = []
    if cur:
        runs.append(cur)
    return [r for r in runs if 4 <= len(r) <= 8]


_SEQ_ID = re.compile(r"^(.*?)[\-_\[]?(\d+)\]?$")


def _seq_otp_runs(nodes: list[Node]) -> list[list[Node]]:
    """Inputs named/id'd with one prefix and a running index (otp-0, otp-1, ...): split code boxes."""
    runs: list[list[Node]] = []
    cur: list[Node] = []
    prev = None

    def key(n: Node):
        for src in (n.ident, n.name, n.attr("data_index") and "idx" + n.attr("data_index")):
            if src:
                m = _SEQ_ID.match(src)
                if m and m.group(1) != "":
                    return m.group(1), int(m.group(2))
        return None

    def prefix_tokens(n: Node) -> set:
        k = key(n)
        return set(lx.tokenize(k[0])) if k else set()

    for n in nodes:
        k = key(n) if (n.kind == "field" and n.visible and (n.input_type or "text") in ("text", "tel", "number", "password", "")
                       and n.tag in ("input", "")) else None
        if k and prev and k[0] == prev[0] and k[1] == prev[1] + 1 and cur and cur[-1].frame_path == n.frame_path:
            cur.append(n)
        elif k:
            if len(cur) >= 4:
                runs.append(cur)
            cur = [n]
        else:
            if n.kind in ("text", "frame"):
                continue
            if len(cur) >= 4:
                runs.append(cur)
            cur = []
        prev = k
    if len(cur) >= 4:
        runs.append(cur)
    out = []
    for r in runs:
        toks = set()
        for n in r:
            toks |= prefix_tokens(n)
        labels = {" ".join(lx.tokenize(n.label or n.aria or n.placeholder)) for n in r}
        if 4 <= len(r) <= 8 and toks & {"otp", "code", "digit", "pin", "sms", "verify", "verification", "passcode"} \
                and len(labels) <= 2:
            out.append(r)
    return out


def _split_card_runs(nodes: list[Node]) -> list[list[Node]]:
    runs: list[list[Node]] = []
    cur: list[Node] = []
    for n in nodes:
        four = n.kind == "field" and n.maxlength == 4 and (n.input_type or "text").lower() in ("text", "tel", "number", "")
        if four:
            cur.append(n)
        else:
            if n.kind in ("text", "frame"):
                continue
            if cur:
                runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return [r for r in runs if len(r) in (4, 5)]


def classify_graph(graph: FormGraph, hints: Optional[Mapping[str, str]] = None) -> tuple[Classified, ...]:
    """Classify every field/choice/file/captcha node. Returns Classified in document order."""
    fields_ = [n for n in graph.nodes if n.kind in _FIELD_KINDS]
    sems: dict[str, Semantic] = {}
    infos: dict[str, AutocompleteInfo] = {}
    group_of: dict[str, tuple[str, tuple[str, ...], bool]] = {}  # nid -> (gid, member nids, lead)

    # pass 1: per-node
    for n in fields_:
        if n.kind == "captcha":
            sems[n.nid] = make_semantic("captcha", 0.95, ["kind:captcha"])
            infos[n.nid] = AutocompleteInfo()
            continue
        sem, info = _classify_one(n)
        sems[n.nid] = sem
        infos[n.nid] = info

    # choice groups
    for gid, legend, members in _group_nodes(graph, fields_):
        gsem = _classify_choice_group(gid, legend, members, None)
        mids = tuple(m.nid for m in members)
        for i, m in enumerate(members):
            sems[m.nid] = gsem
            group_of[m.nid] = (gid, mids, i == 0)

    # runs of adjacent buttons that are really option tiles (payment method tabs, size chips, ...)
    run: list[Node] = []
    runs: list[list[Node]] = []
    for n in graph.nodes:
        if n.kind == "button" and n.visible and not n.disabled and (not run or run[-1].frame_path == n.frame_path):
            run.append(n)
        else:
            if len(run) >= 2:
                runs.append(run)
            run = [n] if (n.kind == "button" and n.visible and not n.disabled) else []
    if len(run) >= 2:
        runs.append(run)
    for r in runs:
        if len(r) > 12 or any(m.nid in group_of for m in r):
            continue
        if any(max(lx.button_scores(node_label(m)).values(), default=0.0) >= 0.9 and
               max(lx.button_scores(node_label(m)), key=lx.button_scores(node_label(m)).get) in
               ("pay", "advance", "dispatch", "destructive", "backward", "account_creation", "otp_send", "promo_apply")
               for m in r):
            continue
        cands: dict[str, _Cand] = {}
        _options_signals(cands, tuple(node_label(m) for m in r), frozenset())
        best = max(cands.values(), key=lambda c: c.score, default=None)
        if best is None or best.score < 0.7 or best.name not in CHOICE_ONLY | {"variant.size", "variant.color"}:
            continue
        gsem = make_semantic(best.name, best.score, [f"button-run:{len(r)} options"] + [e for _, _, e in best.parts][:1],
                             fill="choice")
        mids = tuple(m.nid for m in r)
        gid = f"btnrun:{r[0].nid}"
        for i, m in enumerate(r):
            sems[m.nid] = gsem
            group_of[m.nid] = (gid, mids, i == 0)

    # OTP box groups (observer-declared + maxlength=1 runs)
    declared = [g for g in graph.groups if g.kind == "otp" and len(g.nids) >= 2]
    otp_runs = [[n for n in fields_ if n.nid in set(g.nids)] for g in declared]
    otp_runs += _otp_runs(list(graph.nodes))
    otp_runs += [r for r in _seq_otp_runs(list(graph.nodes)) if not any(r[0].nid == q[0].nid for q in otp_runs if q)]
    for run in otp_runs:
        if not run or any(n.nid in group_of for n in run):
            continue
        mids = tuple(n.nid for n in run)
        ev = [f"group:{len(run)} one-char boxes"]
        secret = any(n.input_type == "password" for n in run)
        sem = make_semantic("auth.otp", 0.92, ev, force_secret=True)
        gid = f"otp:{run[0].nid}"
        for i, n in enumerate(run):
            sems[n.nid] = sem
            group_of[n.nid] = (gid, mids, i == 0)
    # single OTP field by autocomplete is handled by pass 1

    # pass 2: context
    pctx = build_context(graph, sems)
    ordered = list(graph.nodes)
    index_of = {n.nid: i for i, n in enumerate(ordered)}

    # split card number (4 x maxlength 4) when card context exists
    if pctx.has_card or any(s.name == "pay.card.number" for s in sems.values()):
        for run in _split_card_runs(ordered):
            if any(n.nid in group_of for n in run):
                continue
            mids = tuple(n.nid for n in run)
            sem = make_semantic("pay.card.number", 0.85, [f"group:{len(run)} card segments"])
            gid = f"card:{run[0].nid}"
            for i, n in enumerate(run):
                sems[n.nid] = sem
                group_of[n.nid] = (gid, mids, i == 0)

    shop_buttons = any(
        m.kind in ("button", "text") and re.search(r"\b(add to (cart|bag|basket|trolley)|buy( it)? now|add to order)\b",
                                          (node_label(m) or "").lower()) for m in graph.nodes)
    for n in fields_:
        sem = sems[n.nid]
        if n.nid in group_of or n.kind == "captcha":
            continue
        name, conf, ev = sem.name, sem.confidence, list(sem.evidence)
        # a labelled dropdown with a "select" placeholder on a product page with an add-to-cart control: a variant
        if name == UNKNOWN and n.tag == "select" and shop_buttons and not pctx.has_card and pctx.n_addr < 2 \
                and not pctx.has_password and len([o for o in n.options if o and o.strip()]) >= 3 \
                and re.match(r"^\W*(select|choose|pick|please select)\b", " ".join(lx.tokenize(n.options[0]))):
            name, conf = "variant.option", 0.5
            ev.append("ctx:product-dropdown-with-placeholder")
        bare_name_only = name == "contact.name" and all("name" in e.split("->")[0].lower() or True for e in ev) and \
            sem.confidence < 0.6
        # login context remaps
        if pctx.login_like and name in ("contact.email", "contact.phone", "contact.email_or_phone"):
            kind = "email" if name == "contact.email" else "phone" if name == "contact.phone" else "any"
            name = "auth.identifier"
            ev.append(f"ctx:login identifier_kind={kind}")
            conf = max(conf, 0.7)
        elif name == "auth.identifier":
            ev.append("identifier_kind=any")
        # bill / recharge pages: the phone or account field is the consumer number
        if ("bill_words" in pctx.page_hits and not pctx.has_password and pctx.n_addr < 2 and not pctx.has_card
                and name in ("contact.phone", "auth.identifier", "contact.email_or_phone")):
            name = "bill.consumer_no"
            ev.append("ctx:bill-page")
            conf = max(conf, 0.7)
        # pax context
        if pctx.has_pax and name in ("contact.name", "contact.first_name", "contact.last_name") and \
                name == "contact.name":
            name = "pax.name"
            ev.append("ctx:passenger-page")
            conf = max(conf, 0.65)
        if pctx.has_pax and name == "contact.gender":
            name = "pax.gender"
            ev.append("ctx:passenger-page")
        if name == "pax.age" and not pctx.has_pax and conf < 0.6:
            conf *= 0.8
        # lone bare name field on a form with address/card context
        if name == "contact.name" and bare_name_only and (pctx.n_addr >= 2 or pctx.has_card):
            i = index_of[n.nid]
            prev_card = any(
                (sems.get(m.nid) and sems[m.nid].name.startswith("pay.card.") and m.frame_path == n.frame_path)
                for m in ordered[max(0, i - 4):i] if m.nid in sems)
            if prev_card and pctx.has_card:
                name, conf = "pay.card.name", max(conf, 0.7)
                ev.append("ctx:follows-card-fields")
            else:
                conf = max(conf, 0.7)
                ev.append("ctx:checkout-form")
        # weak month/year only count inside card context
        if name in ("pay.card.expiry_month", "pay.card.expiry_year") and not pctx.has_card and conf < 0.5:
            conf *= 0.7
        if name == "pay.card.cvv" and not pctx.has_card and conf < 0.5:
            conf *= 0.7
        # lone "name" autocomplete section hints
        info = infos.get(n.nid)
        if info and info.section == "billing" and name.startswith("addr."):
            ev.append("section:billing")
        elif info and info.section == "shipping" and name.startswith("addr."):
            ev.append("section:shipping")
        if (name, round(conf, 3)) != (sem.name, sem.confidence) or len(ev) != len(sem.evidence):
            sem = make_semantic(name, conf, ev, force_secret=sem.sensitivity == "secret" and
                                name not in ("auth.identifier",) and sem.name in SECRET_SEMANTICS)
            sems[n.nid] = sem

    # adapter hints (optional speed-ups): accepted only if they do not weaken secret handling
    hinted: set[str] = set()
    if hints:
        for n in fields_:
            h = hints.get(n.nid)
            if not h or h not in ALL_SEMANTICS:
                continue
            cur = sems[n.nid]
            if (cur.name in SECRET_SEMANTICS and h not in SECRET_SEMANTICS) or n.input_type == "password" \
                    and h not in ("auth.password", "auth.password_new", "auth.otp", "pay.card.cvv"):
                continue
            sems[n.nid] = make_semantic(h, max(cur.confidence, 0.85), ["hint:adapter"] + list(cur.evidence))
            hinted.add(n.nid)

    out: list[Classified] = []
    for n in graph.nodes:
        if n.nid not in sems:
            continue
        sem = _apply_policy_flags(sems[n.nid], n)
        gid, mids, lead = group_of.get(n.nid, ("", (), True))
        if gid and not lead and sem.fill in ("wallet", "intent"):
            pass
        out.append(Classified(node=n, semantic=sem, group_id=gid, group_lead=lead, group_nids=mids,
                              needs_fallback=(sem.confidence < FALLBACK_THRESHOLD or sem.name == UNKNOWN)
                              and n.nid not in hinted and n.kind != "captcha",
                              source="hint" if n.nid in hinted else "heuristic"))
    return tuple(out)


def address_fill_order(classified: Iterable[Classified]) -> tuple[Classified, ...]:
    """Split-address fields in the fixed joiner order (flat, society, tower, line1, line2, landmark)."""
    items = [c for c in classified if c.semantic.name in ADDRESS_JOIN_ORDER]
    return tuple(sorted(items, key=lambda c: ADDRESS_JOIN_ORDER.index(c.semantic.name)))


def identifier_kind(c: Classified) -> str:
    """For auth.identifier: 'email' | 'phone' | 'any' (from evidence, never from a value)."""
    for e in c.semantic.evidence:
        m = re.search(r"identifier_kind=(\w+)", e)
        if m:
            return m.group(1)
    return "any"


def summarize(classified: Iterable[Classified]) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in classified:
        out[c.semantic.name] = out.get(c.semantic.name, 0) + 1
    return out
