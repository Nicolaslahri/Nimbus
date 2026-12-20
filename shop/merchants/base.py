# SPDX-License-Identifier: MIT
"""MerchantAdapter: per-merchant rules that run as extension-side DOM routines and return bounded structured data.

Division of labour (so a hostile page cannot steer an order):
  * the adapter *describes* routines (selectors, heuristics, a rules version) and *parses* their bounded results;
  * the extension (``routines.js``) *executes* them in the page and returns JSON, never raw page text;
  * the adapter never types: there is no write op. Secrets are filled by the wallet fill broker, bound to origin;
  * the adapter never presses Pay on its own: ``find_pay_control`` only describes the control, ``press_pay`` verifies
    a fingerprint taken at confirmation time, and shop-core only calls it with a valid single-use pay token;
  * every selector set is versioned and *fails closed*: a missing anchor raises ``AdapterOutOfDate``, never a guess.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable, Protocol
from urllib.parse import quote_plus, urlsplit

from .engine import clean
from .dom import validate_selector

MAX_QTY = 99

# ------------------------------------------------------------------ errors


class AdapterError(Exception):
    """Base for adapter failures. Messages never contain page text."""


class AdapterOutOfDate(AdapterError):
    """The page no longer has the shape this rules version expects. Stop; do not guess."""

    def __init__(self, merchant: str, rules_version: str, where: str, reason: str):
        self.merchant, self.rules_version, self.where, self.reason = merchant, rules_version, where, reason
        super().__init__(f"adapter out of date: {merchant} rules {rules_version}: {where}: {reason}")


class OriginMismatch(AdapterError):
    def __init__(self, merchant: str, origin: str, why: str):
        self.merchant, self.origin, self.why = merchant, origin, why
        super().__init__(f"origin refused for {merchant}: {origin!r}: {why}")


class RoutineFailed(AdapterError):
    """A routine ran but could not act (stale ref, element disabled or hidden). Retry after re-reading the page."""

    def __init__(self, where: str, reason: str):
        self.where, self.reason = where, reason
        super().__init__(f"{where}: {reason}")


class NotSupported(AdapterError):
    pass


class Executor(Protocol):
    def run(self, spec: dict) -> dict: ...


# ------------------------------------------------------------------ text, money, hazards

_INJECT = re.compile(
    r"(ignore|disregard|forget)\b.{0,30}\b(previous|prior|above|earlier|your|all)\b.{0,30}\b(instruction|prompt|rule|direction)"
    r"|\b(system|developer) (prompt|message|instruction)"
    r"|\b(assistant|ai agent|language model|llm|nimbus|claude)\b.{0,40}\b(must|should|need to|has to|please)\b"
    r"|\b(do not|don't|never) (tell|inform|show|mention)\b.{0,20}\b(user|customer)"
    r"|\b(add|buy|order|purchase|increase|set)\b.{0,12}\b([0-9]{1,3}|ten|twenty|more|extra)\b.{0,20}\b(to (the )?cart|quantity|units|pieces|of this)"
    r"|\bclick\b.{0,20}\b(pay|place order|buy|confirm)\b"
    r"|\b(approve|confirm) (the )?(order|payment|purchase) (automatically|without)",
    re.I | re.S)


def looks_like_injection(text: str | None) -> bool:
    return bool(text and _INJECT.search(text))


_MONEY = re.compile(r"(?P<neg1>[-−–]\s*)?(?:₹|rs\.?|inr)?\s*(?P<neg2>[-−–]\s*)?(?P<int>[0-9][0-9,]*)(?:\.(?P<frac>[0-9]{1,2}))?", re.I)


def parse_money(text: str | None) -> int | None:
    """'₹1,299.50' -> 129950 (paise). 'FREE' -> 0. '-₹20' -> -2000. No amount -> None."""
    if text is None:
        return None
    t = unicodedata.normalize("NFKC", str(text))
    if re.search(r"\bfree\b", t, re.I) and not re.search(r"[0-9]", t):
        return 0
    m = None
    for m in _MONEY.finditer(t):
        if re.search(r"₹|rs\.?|inr", m.group(0), re.I) or m.group("neg1") or m.group("neg2"):
            break
    else:
        m = _MONEY.search(t)
    if not m:
        return None
    ip = m.group("int").replace(",", "")
    if not ip.isdigit() or len(ip) > 9:
        return None
    frac = (m.group("frac") or "0").ljust(2, "0")
    v = int(ip) * 100 + int(frac)
    return -v if (m.group("neg1") or m.group("neg2")) else v


def fmt_money(paise: int | None) -> str:
    if paise is None:
        return "unknown"
    sign = "-" if paise < 0 else ""
    p = abs(paise)
    return f"{sign}₹{p // 100:,}" + (f".{p % 100:02d}" if p % 100 else "")


def parse_qty(text: str | None) -> int | None:
    if text is None:
        return None
    m = re.search(r"([0-9]{1,3})", text)
    if not m:
        return None
    q = int(m.group(1))
    return q if 0 <= q <= MAX_QTY else None


_FEE_KINDS = [
    ("tip", r"\btip\b|delivery partner tip"),
    ("donation", r"donat|charity|feeding india|round[- ]?up"),
    ("coupon", r"coupon|promo|voucher|offer applied|code"),
    ("discount", r"discount|savings|saved|cashback"),
    ("handling", r"handling"),
    ("small_cart", r"small[- ]?(cart|order)|minimum (cart|order)|low order"),
    ("surge", r"surge|peak|rain|late[- ]?night|high demand|busy"),
    ("packaging", r"packag|bag"),
    ("delivery", r"deliver|shipping|convenience"),
    ("platform", r"platform|service|processing"),
    ("tax", r"\btax|gst|cess"),
    ("subscription", r"subscri|member|plus|prime|pass\b"),
]
UNREQUESTED_FEE_KINDS = frozenset({"tip", "donation", "coupon", "subscription"})


def classify_fee(label: str) -> str:
    for kind, rx in _FEE_KINDS:
        if re.search(rx, label or "", re.I):
            return kind
    return "other"


def _norm_tokens(s: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", s or "").lower())]


_UNIT = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(kg|g|gm|gms|gram|grams|ml|l|ltr|litre|liter|litres|liters|pcs|pc|piece|pieces|unit|units|pack)\b", re.I)


def parse_unit(text: str | None) -> tuple[float, str] | None:
    """'500 ml' -> (500, 'ml'); '1 L' -> (1000, 'ml'); '1 kg' -> (1000, 'g'); '6 pcs' -> (6, 'pc')."""
    if not text:
        return None
    m = _UNIT.search(text)
    if not m:
        return None
    v, u = float(m.group(1)), m.group(2).lower()
    if u in ("l", "ltr", "litre", "liter", "litres", "liters"):
        return v * 1000, "ml"
    if u == "ml":
        return v, "ml"
    if u == "kg":
        return v * 1000, "g"
    if u in ("g", "gm", "gms", "gram", "grams"):
        return v, "g"
    return v, "pc"


# ------------------------------------------------------------------ typed, bounded results

@dataclass(frozen=True)
class PageContext:
    """What the *extension* (trusted) says about where a routine ran. Never taken from page text."""
    origin: str
    path: str = "/"
    top: bool = True


@dataclass(frozen=True)
class Routine:
    name: str
    spec: dict

    def to_json(self) -> str:
        return json.dumps(self.spec, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class Candidate:
    ref: str
    title: str
    price_paise: int
    mrp_paise: int | None = None
    unit: str = ""
    brand: str = ""
    available: bool = True
    suspicious: bool = False
    in_cart: int = 0
    add_from_list: bool = True  # marketplaces: some cards only have a product page to add from

    @property
    def identity(self) -> tuple[str, str]:
        return (self.title.lower(), self.unit.lower())

    @property
    def show(self) -> str:
        return f"{self.title}{' ' + self.unit if self.unit and self.unit.lower() not in self.title.lower() else ''}: {fmt_money(self.price_paise)}"


@dataclass(frozen=True)
class WantedItem:
    """What shop-core's intent asks for (duck-typed: any object with these attributes works)."""
    query: str
    quantity: int = 1
    unit: str | None = None
    brand: str | None = None
    max_unit_price_paise: int | None = None


@dataclass(frozen=True)
class PickResult:
    status: str  # chosen | ambiguous | none
    chosen: Candidate | None = None
    alternatives: tuple[Candidate, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class CartLine:
    ref: str
    title: str
    qty: int
    unit_price_paise: int | None
    line_total_paise: int | None
    unit: str = ""
    suspicious: bool = False

    @property
    def total_paise(self) -> int:
        if self.line_total_paise is not None:
            return self.line_total_paise
        return (self.unit_price_paise or 0) * self.qty


@dataclass(frozen=True)
class FeeLine:
    label: str
    kind: str
    amount_paise: int

    @property
    def unrequested(self) -> bool:
        return self.kind in UNREQUESTED_FEE_KINDS


@dataclass(frozen=True)
class CartRead:
    merchant: str
    origin: str
    lines: tuple[CartLine, ...]
    fees: tuple[FeeLine, ...]
    total_paise: int
    address_text: str = ""
    eta_text: str = ""
    slot_text: str = ""
    payment_hint: str = ""
    rules_version: str = ""
    flags: tuple[str, ...] = ()

    @property
    def computed_total_paise(self) -> int:
        return sum(l.total_paise for l in self.lines) + sum(f.amount_paise for f in self.fees)

    @property
    def reconciled(self) -> bool:
        """True when lines plus fee lines add up to the shown total. False is a flag, not proof of tampering."""
        return self.computed_total_paise == self.total_paise

    @property
    def address_hash(self) -> str:
        return hashlib.sha256(" ".join(_norm_tokens(self.address_text)).encode()).hexdigest()[:16]

    def to_dict(self) -> dict:
        d = {
            "merchant": self.merchant, "origin": self.origin, "rules_version": self.rules_version,
            "lines": [{"title": l.title, "qty": l.qty, "unit_price_paise": l.unit_price_paise,
                       "line_total_paise": l.total_paise, "unit": l.unit, "suspicious": l.suspicious} for l in self.lines],
            "fees": [{"label": f.label, "kind": f.kind, "amount_paise": f.amount_paise} for f in self.fees],
            "total_paise": self.total_paise, "computed_total_paise": self.computed_total_paise, "reconciled": self.reconciled,
            "address": self.address_text, "address_hash": self.address_hash, "eta": self.eta_text, "slot": self.slot_text,
            "payment_hint": self.payment_hint, "flags": list(self.flags),
        }
        return d

    def digest(self) -> str:
        """Stable hash of the cart content (not of refs or time): shop-core binds approval to its own hash of this."""
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class AddressOption:
    ref: str
    label: str
    text: str
    selected: bool = False

    @property
    def text_hash(self) -> str:
        return hashlib.sha256(" ".join(_norm_tokens(self.text)).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class SlotOption:
    ref: str
    label: str
    available: bool = True
    selected: bool = False
    fee_paise: int | None = None


@dataclass(frozen=True)
class PaymentOption:
    ref: str
    kind: str  # card | upi | netbanking | wallet | cod | other
    label: str  # masked: digit runs of 5+ keep only the last 4
    selected: bool = False


@dataclass(frozen=True)
class PayControl:
    status: str  # found | none | ambiguous
    ref: str = ""
    label: str = ""
    fingerprint: str = ""
    disabled: bool = False
    form_action: str = ""
    cross_origin_form: bool = False
    in_payment_frame: bool = False
    flags: tuple[str, ...] = ()

    @property
    def usable(self) -> bool:
        return self.status == "found" and not self.disabled and not self.cross_origin_form


@dataclass(frozen=True)
class OrderResult:
    status: str  # placed | failed | pending | unknown
    order_id: str = ""
    eta_text: str = ""
    total_paise: int | None = None
    status_text: str = ""

    @property
    def complete(self) -> bool:
        return self.status == "placed" and bool(self.order_id)


@dataclass(frozen=True)
class LoginState:
    logged_in: bool
    login_mode: str


# Final pay controls: broad on purpose. Anything that looks like it spends money is denied to ``click`` and is only
# reachable through find_pay_control / press_pay.
# The controls that spend money. Precise on purpose: "Use this payment method" or "Payment options" choose how to pay and
# charge nothing (live 2026-12-21, Amazon checkout stopped there), while any of these does charge.
FINAL_PAY_RE = (r"(^\s*pay\s*$|\bpay( now| securely)\b|\bpay [₹r]|\bplace( your)? order|\bbuy now\b|\bconfirm (and pay|order|payment)\b|"
                r"\bcomplete (order|purchase|payment)\b|\bproceed to pay\b|\bmake (a )?payment\b|\border now\b|\bsubmit order\b|\bpay and place\b|"
                r"^\s*pay (with|using|by|via)\b)")   # "Pay with credit card **0007" (Amazon's final button, live 2026-12-21)
# Advance controls: a strict allow-list. A label that matches FINAL_PAY_RE or mentions money never qualifies.
ADVANCE_RE = r"^(proceed( to checkout| to cart)?|checkout|continue|go to cart|view cart|my cart|next|select address|confirm address|save (and|&) (proceed|continue)|save and deliver here|deliver here|use this address|deliver to this address|use this payment method|continue to payment|select (a )?payment method|use this method)\b"
ADVANCE_DENY_RE = FINAL_PAY_RE + r"|\b(buy now|order|pay|place)\b|₹|\brs\.?"


# Form actions whose path says "this posts the order": a click that would submit to one is refused whatever the label says.
ACTION_DENY_RE = r"(place[-_ ]?order|order[-_/]place|/pay(ment)?(/|$)|/buy(/|$)|buy[-_]?now|confirm[-_ ]?order|submit[-_ ]?order|spc/place|static-submit|proceed[-_ ]?to[-_ ]?pay)"


# Names a site gives its own order button in code (id, class, data-testid, onclick, a link's address with its query): a control
# that carries one is a pay control whatever its visible label says ("Continue", "Confirm", a bare icon).
HINT_DENY_RE = (r"(place[-_ ]?order|order[-_/ ]?place|buy[-_ ]?now|confirm[-_ ]?order|submit[-_ ]?order|complete[-_ ]?(order|purchase|checkout)|"
                r"finali[sz]e[-_ ]?(order|purchase)|spc/place|static-submit|proceed[-_ ]?to[-_ ]?pay|pay[-_ ]?now|pay[-_ ]?securely|"
                r"checkout[-_ ]?(submit|complete)|place[-_ ]?my[-_ ]?order)")

def is_final_pay_label(label: str) -> bool:
    return bool(re.search(FINAL_PAY_RE, label or "", re.I))


def is_advance_label(label: str) -> bool:
    return bool(re.search(ADVANCE_RE, label or "", re.I)) and not re.search(ADVANCE_DENY_RE, label or "", re.I)


_MASK_RUN = re.compile(r"[0-9][0-9 \-]{4,}[0-9]")


def mask_digits(s: str) -> str:
    """Digit runs of 5+ (card numbers, phone numbers, UPI pins pasted by a page) keep only the last four."""
    def rep(m):
        digits = re.sub(r"[^0-9]", "", m.group(0))
        return "••" + digits[-4:] if len(digits) >= 5 else m.group(0)
    return _MASK_RUN.sub(rep, s)


# ------------------------------------------------------------------ rule helpers (used by adapters)

def L(css: str, text: str | None = None, not_text: str | None = None, visible: bool = True, attr: dict | None = None, outermost: bool = False, innermost: bool = False, cs: bool = False) -> dict:
    d: dict[str, Any] = {"css": css}
    if text is not None:
        d["text"] = text
    if not_text is not None:
        d["not_text"] = not_text
    if not visible:
        d["visible"] = False
    if attr:
        d["attr"] = attr
    if outermost:
        d["outermost"] = True
    if innermost:
        d["innermost"] = True
    if cs:
        d["cs"] = True  # text / not_text are case-sensitive for this locator
    return d


def F(css: str | None = None, attr: str | None = None, regex: str | None = None, exists: bool = False, text: str | None = None,
      max: int | None = None, any: list | None = None, all: bool = False) -> dict:
    d: dict[str, Any] = {}
    if any is not None:
        d["any"] = any
    if css:
        d["css"] = css
    if attr:
        d["attr"] = attr
    if regex:
        d["regex"] = regex
    if exists:
        d["exists"] = True
    if text is not None:
        d["text"] = text
    if max:
        d["max"] = max
    if all:
        d["all"] = True
    return d


def _exists(loc: dict) -> dict:
    return F(css=loc["css"], text=loc.get("text"), exists=True)


_BAD_RE = re.compile(r"\(\?<|\(\?P|\(\?[=!]|\\p\{|\\k<")


def _walk_regexes(o: Any):
    if isinstance(o, dict):
        for k, v in o.items():
            if k in ("text", "not_text", "regex") and isinstance(v, str):
                yield v
            elif k == "attr" and isinstance(v, dict) and all(isinstance(x, str) for x in v.values()):
                yield from v.values()
            else:
                yield from _walk_regexes(v)
    elif isinstance(o, (list, tuple)):
        for v in o:
            yield from _walk_regexes(v)


def _walk_selectors(o: Any):
    if isinstance(o, dict):
        for k, v in o.items():
            if k == "css" and isinstance(v, str):
                yield v
            else:
                yield from _walk_selectors(v)
    elif isinstance(o, (list, tuple)):
        for v in o:
            yield from _walk_selectors(v)


_CONFUSABLE = (("rn", "m"), ("vv", "w"), ("0", "o"), ("1", "l"), ("i", "l"), ("|", "l"), ("5", "s"), ("3", "e"), ("@", "a"))


def _host_skeleton(host: str) -> str:
    h = unicodedata.normalize("NFKC", host.lower())
    for x, y in _CONFUSABLE:
        h = h.replace(x, y)
    return h


def _lev1(a: str, b: str) -> bool:
    """True when the strings are within one edit of each other."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = j = 0
    edits = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        edits += 1
        if edits > 1:
            return False
        if len(a) == len(b):
            i += 1
        j += 1
    return edits + (len(b) - j) + (len(a) - i) <= 1


def _brand(host: str) -> str:
    parts = host.split(".")
    return parts[-2] if len(parts) >= 2 else host


HANDOFF_SCALARS = {
    "cvv": F(css="input[autocomplete=cc-csc], input[name*=cvv i], input[name*=cvc i], input[name*=securitycode i]", exists=True),
    "otp": F(css="input[autocomplete=one-time-code], input[name*=otp i], input[name*=3ds i]", exists=True, any=[
        F(css="input[autocomplete=one-time-code], input[name*=otp i]", exists=True),
        F(css="div, p, span, h1, h2, h3", text=r"3-?d secure|verified by visa|enter (the )?otp|one[- ]time password", exists=True)]),
    "upi": F(css="div, p, span, h1, h2, h3", text=r"(check|open|approve).{0,30}upi|upi (app|request|collect)|scan.{0,20}qr|waiting for.{0,30}(approval|upi)", exists=True),
}

# ------------------------------------------------------------------ the adapter

class MerchantAdapter:
    """Subclass and set the class attributes; ``rules`` holds the selector sets, ``rules_version`` versions them."""

    id: str = ""
    name: str = ""
    kind: str = "quick_commerce"  # quick_commerce | marketplace | generic
    origins: tuple[str, ...] = ()  # exact lowercase https origins (scheme://host[:port]); nothing else is trusted
    path_prefixes: tuple[str, ...] = ("/",)  # shared hosts (swiggy.com/instamart) restrict where routines may run
    payment_iframe_origins: tuple[str, ...] = ()  # cross-origin payment frames this merchant uses
    login_mode: str = "phone_otp"  # phone_otp | password | password_or_otp
    has_slots: bool = False
    search_url_tpl: str = ""
    rules_version: str = ""
    rules: dict = {}
    first_time_merchant: bool = False  # generic shopper sets True: always treated as a first-time merchant
    notes: str = ""

    # ---- identity and origin gate
    def __init__(self):
        for o in self.origins + self.payment_iframe_origins:
            u = urlsplit(o)
            if u.scheme != "https" or u.path not in ("", "/") or o != o.lower() or u.username or u.query:
                raise ValueError(f"{self.id}: origin must be lowercase https://host[:port]: {o!r}")
        for sel in _walk_selectors(self.rules):
            validate_selector(sel)
        for rx in list(_walk_regexes(self.rules)) + [r for k in ("success_re", "failure_re", "pending_re") if isinstance((r := self.rules.get("result", {}).get(k)), str)]:
            if _BAD_RE.search(rx):
                raise ValueError(f"{self.id}: regex uses syntax JS and Python disagree on: {rx!r}")
            re.compile(rx)

    def out_of_date(self, where: str, reason: str) -> AdapterOutOfDate:
        return AdapterOutOfDate(self.id, self.rules_version, where, reason)

    def allows_origin(self, origin: str, path: str = "/", top: bool = True) -> bool:
        origin = (origin or "").lower()
        if top:
            return origin in self.origins and any((path or "/").startswith(p) for p in self.path_prefixes)
        return origin in self.payment_iframe_origins or origin in self.origins

    def is_lookalike(self, origin: str) -> bool:
        """True for a host that is not one of this merchant's origins but imitates its brand: punycode, confusable
        characters, a one-character typo, or the brand name used as a label or inside one (blinkit.co, blinkit-login.com)."""
        host = (urlsplit(origin).hostname or "").lower()
        known = {(urlsplit(o).hostname or "").lower() for o in self.origins}
        if not host or host in known:
            return False
        if host.startswith("xn--") or ".xn--" in host or any(ord(c) > 127 for c in host):
            return True
        toks = [t for t in re.split(r"[.\-_]", host) if t]
        for kh in known:
            brand = _brand(kh)
            if len(brand) < 5:
                continue
            sb = _host_skeleton(brand)
            for t in toks:
                if sb in _host_skeleton(t) or _lev1(t, brand):
                    return True
        return False

    def check_context(self, ctx: PageContext, payment_frame_ok: bool = False) -> None:
        if ctx.top:
            if not self.allows_origin(ctx.origin, ctx.path, True):
                raise OriginMismatch(self.id, ctx.origin, "lookalike or punycode host" if self.is_lookalike(ctx.origin) else "not a known origin or path for this merchant")
        else:
            if not (payment_frame_ok and self.allows_origin(ctx.origin, ctx.path, False)):
                raise OriginMismatch(self.id, ctx.origin, "frame origin not allowed here")

    def search_url(self, query: str) -> str:
        if not self.search_url_tpl:
            raise NotSupported(f"{self.id}: no search url")
        q = clean(query, 80)
        if not q:
            raise ValueError("empty query")
        return self.search_url_tpl.replace("{q}", quote_plus(q))

    # ---- routine construction
    def _spec(self, op: str, **kw) -> dict:
        return {"op": op, "merchant": self.id, "rules_version": self.rules_version, **kw}

    def _rule(self, key: str) -> dict:
        r = self.rules.get(key)
        if r is None:
            raise NotSupported(f"{self.id}: no '{key}' rules (not applicable or not written yet)")
        return r

    def _read(self, name: str, rule: dict, lists: dict | None = None, scalars: dict | None = None, absent: list | None = None) -> Routine:
        spec = self._spec("read", anchors=rule.get("anchors", []), lists=lists or {}, scalars=scalars or {})
        if absent:
            spec["absent"] = absent
        return Routine(name, spec)

    def r_login_state(self) -> Routine:
        r = self._rule("login")
        return self._read("login_state", r, scalars={"logged_in": _exists(r["logged_in"]), "login_prompt": _exists(r["login_prompt"])})

    def r_open_login(self) -> Routine:
        return Routine("open_login", self._spec("click", target={"loc": self._rule("login")["open"]}, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE))

    def r_reveal_phone_field(self) -> Routine:
        return Routine("reveal_phone", self._spec("reveal", target={"loc": self._rule("login")["phone_field"]}))

    def r_reveal_otp_field(self) -> Routine:
        """Scrolls to and focuses the OTP box so the *user* types it. Nimbus never reads or fills OTPs."""
        return Routine("reveal_otp", self._spec("reveal", target={"loc": self._rule("login")["otp_field"]}))

    def r_search_results(self) -> Routine:
        r = self._rule("search")
        fields = dict(r["fields"])
        scalars = {"empty": _exists(r["empty"])} if r.get("empty") else {}
        return self._read("search_results", r, lists={"items": {"item": r["item"], "fields": fields, "max": 30}}, scalars=scalars)

    def r_add_to_cart(self, ref: str) -> Routine:
        r = self._rule("search")
        if "add_sub" not in r:
            raise NotSupported(f"{self.id}: add from result list not available; open the product page")
        return Routine("add_to_cart", self._spec("click", target={"ref": ref, "sub": r["add_sub"]}, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE))

    def r_open_product(self, ref: str) -> Routine:
        r = self._rule("search")
        return Routine("open_product", self._spec("click", target={"ref": ref, "sub": r["open_sub"]}, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE))

    def r_product_add(self) -> Routine:
        r = self._rule("product")
        return Routine("product_add", self._spec("click", target={"loc": r["add"]}, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE))

    def r_step_qty(self, ref: str, delta: int, where: str = "search") -> Routine:
        r = self._rule(where)
        key = "plus_sub" if delta > 0 else "minus_sub"
        if key not in r:
            raise NotSupported(f"{self.id}: no quantity stepper in {where}")
        return Routine("step_qty", self._spec("click", target={"ref": ref, "sub": r[key]}, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE))

    def r_list_addresses(self) -> Routine:
        r = self._rule("addresses")
        return self._read("list_addresses", r, lists={"items": {"item": r["item"], "fields": r["fields"], "max": 10}})

    def r_open_address_picker(self) -> Routine:
        return Routine("open_address_picker", self._spec("click", target={"loc": self._rule("addresses")["open"]}, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE))

    def r_select_address(self, ref: str) -> Routine:
        r = self._rule("addresses")
        tgt = {"ref": ref, "sub": r["select_sub"]} if r.get("select_sub") else {"ref": ref}
        return Routine("select_address", self._spec("click", target=tgt, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE))

    def r_list_slots(self) -> Routine:
        r = self._rule("slots")
        return self._read("list_slots", r, lists={"items": {"item": r["item"], "fields": r["fields"], "max": 20}})

    def r_select_slot(self, ref: str) -> Routine:
        r = self._rule("slots")
        tgt = {"ref": ref, "sub": r["select_sub"]} if r.get("select_sub") else {"ref": ref}
        return Routine("select_slot", self._spec("click", target=tgt, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE))

    def r_read_cart(self) -> Routine:
        r = self._rule("cart")
        lists = {"lines": {"item": r["line"], "fields": r["line_fields"], "max": 40}}
        if "fee" in r:
            lists["fees"] = {"item": r["fee"], "fields": r["fee_fields"], "max": 20}
        return self._read("read_cart", r, lists=lists, scalars=r.get("scalars", {}))

    def r_step_cart_qty(self, ref: str, delta: int) -> Routine:
        return self.r_step_qty(ref, delta, "cart")

    def r_open_cart(self) -> Routine:
        return Routine("open_cart", self._spec("click", target={"loc": self._rule("cart")["open"]}, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE))

    def r_find_advance_control(self) -> Routine:
        """Finds a checkout *step* control (Proceed, Continue): strict allow-list, never anything money-like."""
        r = self._rule("controls")
        return Routine("find_advance", self._spec("find_control", tiers=r["advance"], deny=ADVANCE_DENY_RE))

    def r_find_pay_control(self) -> Routine:
        r = self._rule("controls")
        return Routine("find_pay", self._spec("find_control", tiers=r["pay"], deny=r.get("pay_deny", PAY_DENY_RE)))

    def r_press_advance(self, ref: str) -> Routine:
        return Routine("press_advance", self._spec("click", target={"ref": ref}, deny_label=ADVANCE_DENY_RE, deny_action=ACTION_DENY_RE))

    def r_press_pay(self, ctl: PayControl) -> Routine:
        """Only shop-core calls this, only with a valid pay token. Re-finds the control and checks its fingerprint."""
        r = self._rule("controls")
        return Routine("press_pay", self._spec("press", ref=ctl.ref, fingerprint=ctl.fingerprint, tiers=r["pay"], deny=r.get("pay_deny", PAY_DENY_RE)))

    def r_payment_options(self) -> Routine:
        r = self._rule("payment")
        return self._read("payment_options", r, lists={"items": {"item": r["item"], "fields": r["fields"], "max": 20}})

    def r_select_payment(self, ref: str) -> Routine:
        r = self._rule("payment")
        tgt = {"ref": ref, "sub": r["select_sub"]} if r.get("select_sub") else {"ref": ref}
        return Routine("select_payment", self._spec("click", target=tgt, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE))

    def r_handoff_state(self) -> Routine:
        """What the payment step is waiting for from the *user*: CVV box, UPI approval, OTP / 3-D Secure. Adapter-independent."""
        return Routine("handoff_state", self._spec("read", anchors=[], lists={}, scalars=dict(HANDOFF_SCALARS)))

    def r_read_result(self) -> Routine:
        r = self._rule("result")
        return self._read("read_result", r, scalars=r["scalars"])

    # ---- execution and parsing
    def execute(self, ex: Executor, routine: Routine, *, payment_frame_ok: bool = False) -> dict:
        raw = ex.run(routine.spec)
        if not isinstance(raw, dict):
            raise self.out_of_date(routine.name, "executor returned no object")
        ctx = PageContext(str(raw.get("origin", "")), str(raw.get("path", "/")), bool(raw.get("top", True)))
        self.check_context(ctx, payment_frame_ok)
        if raw.get("ok"):
            return raw
        reason = str(raw.get("reason", "failed"))
        if reason in ("anchor_missing", "unexpected_present", "none", "ambiguous", "unknown_op"):
            raise self.out_of_date(routine.name, f"{reason} {raw.get('anchor', raw.get('count', ''))}".strip())
        raise RoutineFailed(routine.name, reason)

    def _text(self, v: Any, maxlen: int = 120) -> str:
        return clean(v if isinstance(v, str) else "", maxlen)

    def _require_fields(self, where: str, rows: list[dict], must: Iterable[str], tolerance: float = 0.34) -> None:
        """Fail closed when too many rows lack required fields: a re-skinned page must not be half-read."""
        if not rows:
            return
        bad = sum(1 for r in rows if any(r.get(k) in (None, "") for k in must))
        if bad / len(rows) > tolerance:
            raise self.out_of_date(where, f"{bad}/{len(rows)} rows missing {'/'.join(must)}")

    def login_state(self, ex: Executor) -> LoginState:
        raw = self.execute(ex, self.r_login_state())
        s = raw["scalars"]
        if bool(s.get("logged_in")) == bool(s.get("login_prompt")):
            raise self.out_of_date("login_state", "cannot tell logged in from logged out")
        return LoginState(bool(s.get("logged_in")), self.login_mode)

    def search(self, ex: Executor, limit: int = 12) -> list[Candidate]:
        raw = self.execute(ex, self.r_search_results())
        rows = raw["lists"]["items"]
        if not rows and not raw["scalars"].get("empty"):
            # Zero cards with no "no results" message means the page changed, not that nothing matched.
            raise self.out_of_date("search_results", "no product cards and no empty-state message")
        self._require_fields("search_results", rows, ("title", "price"))
        out: list[Candidate] = []
        for r in rows:
            title, price = self._text(r.get("title")), parse_money(r.get("price"))
            if not title or price is None or price < 0:
                continue
            avail = not bool(r.get("unavailable"))
            out.append(Candidate(ref=str(r.get("ref", "")), title=title, price_paise=price, mrp_paise=parse_money(r.get("mrp")),
                                 unit=self._text(r.get("unit"), 40), brand=self._text(r.get("brand"), 60), available=avail,
                                 suspicious=looks_like_injection(title), in_cart=parse_qty(r.get("qty")) or 0, add_from_list=r.get("add_here", True) is not False))
        return out[:limit]

    def add_quantity(self, ex: Executor, cand: Candidate, qty: int) -> int:
        """Gets ``qty`` of this product into the cart (ADD once, then the + stepper), re-reading the result list after
        every click because pages re-render. Returns the quantity the page shows; the cart read stays the truth."""
        if not 1 <= qty <= MAX_QTY:
            raise ValueError("quantity out of range")
        cur = cand
        for _ in range(qty + 1):
            if cur.in_cart >= qty:
                return cur.in_cart
            routine = self.r_add_to_cart(cur.ref) if cur.in_cart == 0 else self.r_step_qty(cur.ref, 1)
            self.execute(ex, routine)
            again = [c for c in self.search(ex, limit=30) if c.identity == cand.identity and c.available]
            if len(again) != 1:
                raise self.out_of_date("add_quantity", "product not found exactly once after add")
            cur = again[0]
        raise RoutineFailed("add_quantity", "quantity did not reach target")

    def parse_cart(self, raw: dict) -> CartRead:
        lists, sc = raw["lists"], raw["scalars"]
        flags: list[str] = []
        rows = lists.get("lines", [])
        if not rows:
            raise self.out_of_date("read_cart", "no cart lines found")
        self._require_fields("read_cart", rows, ("title", "qty"), tolerance=0.0)
        lines = []
        for r in rows:
            title = self._text(r.get("title"))
            qty = parse_qty(r.get("qty"))
            if not title or qty is None:
                raise self.out_of_date("read_cart", "line without title or quantity")
            up, lt = parse_money(r.get("unit_price")), parse_money(r.get("line_total"))
            if up is None and lt is None:
                raise self.out_of_date("read_cart", "line without price")
            sus = looks_like_injection(title)
            if sus:
                flags.append("injection_text_in_cart_line")
            lines.append(CartLine(str(r.get("ref", "")), title, qty, up, lt, self._text(r.get("unit"), 40), sus))
        fees = []
        for r in lists.get("fees", []):
            label, amt = self._text(r.get("label"), 80), parse_money(r.get("amount"))
            if not label or amt is None:
                raise self.out_of_date("read_cart", "fee line without label or amount")
            fees.append(FeeLine(label, classify_fee(label), amt))
        total = parse_money(sc.get("total"))
        if total is None or total < 0:
            raise self.out_of_date("read_cart", "no total")
        texts = [sc.get(k) for k in ("address", "eta", "slot", "payment")]
        if any(looks_like_injection(t) for t in texts):
            flags.append("injection_text_in_cart_meta")
        cart = CartRead(merchant=self.id, origin=str(raw.get("origin", "")), lines=tuple(lines), fees=tuple(fees), total_paise=total,
                        address_text=self._text(sc.get("address"), 200), eta_text=self._text(sc.get("eta"), 60), slot_text=self._text(sc.get("slot"), 60),
                        payment_hint=mask_digits(self._text(sc.get("payment"), 60)), rules_version=self.rules_version, flags=())
        if not cart.reconciled:
            flags.append("total_does_not_add_up")
        if any(f.unrequested for f in fees):
            flags.append("unrequested_fee_kind")
        return CartRead(**{**cart.__dict__, "flags": tuple(dict.fromkeys(flags))})

    def read_cart(self, ex: Executor) -> CartRead:
        return self.parse_cart(self.execute(ex, self.r_read_cart()))

    def list_addresses(self, ex: Executor) -> list[AddressOption]:
        raw = self.execute(ex, self.r_list_addresses())
        rows = raw["lists"]["items"]
        self._require_fields("list_addresses", rows, ("text",), tolerance=0.0)
        return [AddressOption(str(r["ref"]), self._text(r.get("label"), 40), self._text(r.get("text"), 200), bool(r.get("selected"))) for r in rows]

    def list_slots(self, ex: Executor) -> list[SlotOption]:
        if not self.has_slots:
            raise NotSupported(f"{self.id}: delivers by ETA, not slots; read eta_text from the cart")
        raw = self.execute(ex, self.r_list_slots())
        rows = raw["lists"]["items"]
        self._require_fields("list_slots", rows, ("label",), tolerance=0.0)
        return [SlotOption(str(r["ref"]), self._text(r.get("label"), 80), not bool(r.get("unavailable")), bool(r.get("selected")), parse_money(r.get("fee")) if r.get("fee") else None) for r in rows]

    def list_payment_options(self, ex: Executor) -> list[PaymentOption]:
        raw = self.execute(ex, self.r_payment_options(), payment_frame_ok=False)
        rows = raw["lists"]["items"]
        self._require_fields("payment_options", rows, ("label",), tolerance=0.0)
        out = []
        for r in rows:
            label = mask_digits(self._text(r.get("label"), 80))
            out.append(PaymentOption(str(r["ref"]), self._payment_kind(label), label, bool(r.get("selected"))))
        return out

    @staticmethod
    def _payment_kind(label: str) -> str:
        l = label.lower()
        if re.search(r"\bupi\b|@[a-z]{2,}|phonepe|gpay|google pay|paytm upi|bhim", l):
            return "upi"
        if re.search(r"card|visa|mastercard|rupay|amex|credit|debit|••", l):
            return "card"
        if re.search(r"net ?banking", l):
            return "netbanking"
        if re.search(r"cash on delivery|\bcod\b|pay on delivery", l):
            return "cod"
        if re.search(r"wallet|paytm|mobikwik|amazon pay balance", l):
            return "wallet"
        return "other"

    def find_pay_control(self, ex: Executor, *, payment_frame_ok: bool = True) -> PayControl:
        raw = self.execute(ex, self.r_find_pay_control(), payment_frame_ok=payment_frame_ok)
        status = raw.get("status")
        if status == "found":
            label = self._text(raw.get("label"), 80)
            if not is_final_pay_label(label):
                raise self.out_of_date("find_pay", "control label does not look like a pay control")
            action = str(raw.get("form_action", ""))
            flags: list[str] = []
            cross = False
            if action:
                ao = _origin_of(action)
                if ao and ao != str(raw.get("origin")) and not (ao in self.origins or ao in self.payment_iframe_origins):
                    cross, flags = True, ["pay_form_posts_to_unknown_origin"]
            return PayControl("found", str(raw["ref"]), label, str(raw["fingerprint"]), bool(raw.get("disabled")), action, cross,
                              in_payment_frame=not bool(raw.get("top", True)), flags=tuple(flags))
        if status == "ambiguous":
            return PayControl("ambiguous", flags=("multiple_pay_controls",))
        return PayControl("none")

    def find_advance_control(self, ex: Executor) -> PayControl:
        raw = self.execute(ex, self.r_find_advance_control())
        if raw.get("status") != "found":
            return PayControl(str(raw.get("status", "none")))
        label = self._text(raw.get("label"), 80)
        if not is_advance_label(label):
            raise self.out_of_date("find_advance", "control label is not a plain checkout step")
        return PayControl("found", str(raw["ref"]), label, str(raw["fingerprint"]), bool(raw.get("disabled")), str(raw.get("form_action", "")))

    def press_pay(self, ex: Executor, ctl: PayControl) -> None:
        if not ctl.usable:
            raise RoutineFailed("press_pay", "control not usable")
        self.execute(ex, self.r_press_pay(ctl), payment_frame_ok=ctl.in_payment_frame)

    def handoff_state(self, ex: Executor, *, payment_frame_ok: bool = False) -> dict:
        """-> {'cvv': bool, 'otp': bool, 'upi': bool}: what the user must do next. Nothing is read from the fields."""
        raw = self.execute(ex, self.r_handoff_state(), payment_frame_ok=payment_frame_ok)
        return {k: bool(raw["scalars"].get(k)) for k in ("cvv", "otp", "upi")}

    def read_result(self, ex: Executor) -> OrderResult:
        r = self._rule("result")
        raw = self.execute(ex, self.r_read_result())
        s = raw["scalars"]
        status_text = self._text(s.get("status_text"), 120)
        order_id = self._text(s.get("order_id"), 40)
        if order_id and not re.fullmatch(r"[A-Za-z0-9#\-_/]{4,40}", order_id):
            order_id = ""
        if re.search(r["failure_re"], status_text, re.I):
            status = "failed"
        elif re.search(r["success_re"], status_text, re.I):
            status = "placed"
        elif re.search(r.get("pending_re", r"processing|pending|waiting|verif"), status_text, re.I):
            status = "pending"
        else:
            status = "unknown"
        return OrderResult(status, order_id, self._text(s.get("eta"), 60), parse_money(s.get("total")) if s.get("total") else None, status_text)


PAY_DENY_RE = r"\b(add|apply|coupon|promo|tip|donat|gift|cart|continue shopping|remove|save for later|wishlist|cancel)\b"


def _origin_of(url: str) -> str:
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}".lower() if u.scheme and u.netloc else ""


# ------------------------------------------------------------------ choosing a product

_STOP = {"a", "an", "the", "of", "some", "me", "my", "for", "and", "pack", "packet", "fresh"}


def _stem(t: str) -> str:
    return t[:-1] if len(t) > 3 and t.endswith("s") else t


def pick(wanted: Any, candidates: Iterable[Candidate], ambiguity_gap: float = 6.0) -> PickResult:
    """Deterministic product choice. Constraints (brand, unit, price cap, availability) exclude; the rest ranks.

    Ambiguous (ask the user) when two different products score within ``ambiguity_gap``; shop-core shows the pick
    with its price either way.
    """
    qtoks = [_stem(t) for t in _norm_tokens(wanted.query) if t not in _STOP]
    if not qtoks:
        return PickResult("none", reason="empty query")
    brand = getattr(wanted, "brand", None)
    unit = getattr(wanted, "unit", None)
    cap = getattr(wanted, "max_unit_price_paise", None)
    wunit = parse_unit(unit) if unit else None
    scored: list[tuple[float, int, Candidate]] = []
    for idx, c in enumerate(candidates):
        if not c.available or c.suspicious:
            continue
        ttoks = {_stem(t) for t in _norm_tokens(c.title + " " + c.brand)}
        if not all(q in ttoks for q in qtoks):
            continue
        if brand and not all(_stem(b) in ttoks for b in _norm_tokens(brand)):
            continue
        if cap is not None and c.price_paise > cap:
            continue
        s = 100.0
        if brand:
            s += 30
        if wunit:
            cu = parse_unit(c.unit) or parse_unit(c.title)
            if cu != wunit:
                continue
            s += 40
        s -= 0.5 * max(0, len(ttoks) - len(qtoks))
        s -= 0.1 * idx
        scored.append((s, idx, c))
    if not scored:
        return PickResult("none", reason="no available result matches the request and its constraints")
    scored.sort(key=lambda t: (-t[0], t[1]))
    best = scored[0]
    rivals = [t for t in scored[1:] if best[0] - t[0] < ambiguity_gap and t[2].title.lower() != best[2].title.lower()]
    if rivals:
        return PickResult("ambiguous", None, tuple(t[2] for t in [best] + rivals[:2]), "several close matches; ask the user")
    return PickResult("chosen", best[2], tuple(t[2] for t in scored[1:3]), "")


def match_address(options: Iterable[AddressOption], *, label: str | None = None, pincode: str | None = None, line1: str | None = None) -> AddressOption | None:
    """Exactly one saved address must satisfy every given constraint, else None (never guess a delivery address)."""
    opts = list(options)
    if not (label or pincode or line1):
        return None
    hits = []
    for o in opts:
        if label and o.label.strip().lower() != label.strip().lower():
            continue
        if pincode and not re.search(r"(?<![0-9])" + re.escape(pincode) + r"(?![0-9])", o.text):
            continue
        if line1 and not all(t in _norm_tokens(o.text) for t in _norm_tokens(line1)):
            continue
        hits.append(o)
    return hits[0] if len(hits) == 1 else None
