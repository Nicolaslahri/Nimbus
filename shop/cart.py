# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Cart snapshot, cart hash, deterministic product matching and the cart-versus-intent diff.

Everything here is plain code. The snapshot comes from extension-side DOM reading (never from the model), page text
is cleaned and bounded, and the diff yields typed findings. A BLOCK finding stops the confirmation card."""
from __future__ import annotations

import enum
import hashlib
import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Iterable, Mapping, Optional, Sequence

from .choice import clean_image_url
from .intent import (FrozenIntent, ItemSpec, OrderIntent, UNIT_RE, clean_text, extract_units, format_money, to_paise)

# ---------------------------------------------------------------- thresholds (explicit, tested)

MATCH_ACCEPT = 0.80        # a candidate at or above this may be picked without asking
MATCH_MAYBE = 0.55         # below this a candidate is not offered at all
PICK_MARGIN = 0.05         # the best must beat the runner-up by this much to be picked without asking
CART_COVERAGE = 0.80       # share of an intent item's words that a cart line must contain to count as that item
TITLE_SAME = 0.85          # two titles with at least this word overlap are the same product
TOKEN_FUZZ = 0.86          # per-word typo tolerance (words of 5+ letters only)
TOTAL_TOLERANCE_PAISE = 100  # listed lines vs the total the page shows (rounding)
PRICE_RISE_RATIO = 1.05    # unit price may not rise by more than 5% (and Rs 1) after the pick
PRICE_RISE_PAISE = 100
FEES_HIGH_RATIO = 0.5      # fees above half the item subtotal are flagged (warn)
MAX_LINES = 50
MAX_ROWS = 30


class Severity(str, enum.Enum):
    BLOCK = "block"
    WARN = "warn"
    INFO = "info"


class FindingKind(str, enum.Enum):
    EXTRA_ITEM = "extra_item"
    HIGHER_QUANTITY = "higher_quantity"
    LOWER_QUANTITY = "lower_quantity"
    MISSING_ITEM = "missing_item"
    SUBSTITUTED_PRODUCT = "substituted_product"
    PRICE_CHANGED = "price_changed"
    LINE_MATH = "line_math"
    UNEXPECTED_FEE = "unexpected_fee"
    FEES_HIGH = "fees_high"
    TIP_ADDED = "tip_added"
    DONATION_ADDED = "donation_added"
    ADDON_ADDED = "addon_added"
    COUPON_APPLIED = "coupon_applied"
    TOTAL_OVER_CAP = "total_over_cap"
    TOTAL_UNREADABLE = "total_unreadable"
    TOTAL_MISMATCH = "total_mismatch"
    ADDRESS_MISMATCH = "address_mismatch"
    ADDRESS_UNVERIFIED = "address_unverified"
    ORIGIN_MISMATCH = "origin_mismatch"
    EMPTY_CART = "empty_cart"


@dataclass(frozen=True)
class Finding:
    kind: FindingKind
    severity: Severity
    detail: str

    def to_dict(self) -> dict:
        return {"kind": self.kind.value, "severity": self.severity.value, "detail": self.detail[:200]}


def _f(kind: FindingKind, sev: Severity, detail: str) -> Finding:
    return Finding(kind, sev, clean_text(detail, 200))


# ---------------------------------------------------------------- snapshot types

class CartParseError(ValueError):
    """The extension's cart read was not in the expected shape."""


FEE_KINDS = ("delivery", "handling", "small_cart", "packaging", "tax", "platform", "surge", "rain", "other")
EXTRA_KINDS = ("tip", "donation", "addon", "coupon")

_RULES: tuple[tuple[str, re.Pattern], ...] = tuple((k, re.compile(p, re.I)) for k, p in (
    ("donation", r"donat|charit|contribut|feeding india|\bngo\b|give back"),
    ("tip", r"\btips?\b|tipping|gratuity"),
    ("addon", r"subscri|member|\bplus\b|\bpass\b|\bprime\b|swiggy one|\btrial\b|add[- ]?on|insur|protect|warrant|extended|gift ?wrap|priority"),
    ("coupon", r"coupon|promo|voucher|\bcode\b"),
    ("small_cart", r"small|minimum|min\.? (cart|order)"),
    ("handling", r"handling"),
    ("packaging", r"packag|carry bag|\bbag\b"),
    ("surge", r"surge|peak|high demand|late night|night"),
    ("rain", r"rain"),
    ("delivery", r"deliver|shipping|freight"),
    ("platform", r"platform|convenience|service"),
    ("tax", r"\bgst\b|tax|cess|\bvat\b"),
))


_CONFUSABLE = str.maketrans({
    # Cyrillic and Greek letters that look like Latin ones (the label is lowercased first)
    "а": "a", "в": "b", "с": "c", "е": "e", "о": "o", "р": "p", "х": "x", "у": "y", "і": "i", "ї": "i", "ј": "j", "ѕ": "s",
    "һ": "h", "к": "k", "м": "m", "т": "t", "ԁ": "d", "ɡ": "g", "ɩ": "i", "ӏ": "l",
    "α": "a", "β": "b", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t", "υ": "u", "χ": "x",
})
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i", "|": "l"})
_SPACED = re.compile(r"(?<![^\W_])(?:[^\W_][\s.\-_*·•]+){2,}[^\W_](?![^\W_])")
# words long enough that finding them with the separators removed does not create false hits ("multipack" holds "tip")
_LONG = re.compile(r"donat|charit|subscri|membership|insur|warrant|giftwrap|giftcard|coupon|promo|voucher|crowdfund|tipping|gratuity")
_LONG_KIND = (("donation", re.compile(r"donat|charit|crowdfund")), ("tip", re.compile(r"tipping|gratuity")),
              ("addon", re.compile(r"subscri|membership|insur|warrant|giftwrap|giftcard")), ("coupon", re.compile(r"coupon|promo|voucher")))


def _label_forms(label: str) -> tuple[str, str, str]:
    """The label as shown, with look-alike letters folded and spaced-out words joined, and a squeezed form."""
    base = unicodedata.normalize("NFKC", str(label or "")).lower().translate(_CONFUSABLE)
    joined = _SPACED.sub(lambda m: re.sub(r"[\s.\-_*·•]+", "", m.group(0)), base)
    squeezed = re.sub(r"[^a-z0-9]+", "", joined.translate(_LEET))
    return base, joined, squeezed


def classify_label(label: str, declared: Optional[str] = None) -> str:
    """Kind of a fee/extra row. The label wins over the page's own `kind`: a row labelled "Donation" is a donation
    even if the page filed it under fees. Look-alike letters (Cyrillic o), spaced-out words ("D o n a t i o n"),
    separators and digit swaps ("Coup0n") do not hide a row. Unknown rows are "other" (an unexpected fee)."""
    base, joined, squeezed = _label_forms(label)
    for kind, rx in _RULES:
        if rx.search(base) or (joined != base and rx.search(joined)):
            return kind
    for kind, rx in _LONG_KIND:
        if rx.search(squeezed):
            return kind
    d = (declared or "").lower()
    return d if d in FEE_KINDS + EXTRA_KINDS else "other"


@dataclass(frozen=True)
class LineItem:
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int
    product_id: str = ""
    unit_text: str = ""


@dataclass(frozen=True)
class Row:
    label: str
    amount_paise: int
    kind: str


@dataclass(frozen=True)
class CartSnapshot:
    origin: str
    items: tuple[LineItem, ...]
    fees: tuple[Row, ...]
    discounts: tuple[Row, ...]
    extras: tuple[Row, ...]
    total_paise: Optional[int]
    address_display: str = ""
    payment_hint: str = ""
    slot: str = ""
    eta_text: str = ""                 # shown on the card, not part of the hash (it ticks down)
    captured_at: float = 0.0
    tab: Optional[int] = None
    frame: Optional[int] = None

    def items_sum(self) -> int:
        return sum(i.line_total_paise for i in self.items)

    def computed_total(self) -> int:
        return (self.items_sum() + sum(r.amount_paise for r in self.fees) + sum(r.amount_paise for r in self.extras)
                - sum(r.amount_paise for r in self.discounts))


def _norm_str(s: str) -> str:
    s = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", s))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return s.lower().replace("&", " and ")


_ADDR_STOP = frozenset({"india", "the", "near", "opp", "opposite", "road", "rd", "street", "st"})


def address_tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", _norm_str(text or "")) if t not in _ADDR_STOP]


def address_fingerprint(text: str) -> str:
    return hashlib.sha256(" ".join(sorted(set(address_tokens(text)))).encode()).hexdigest()[:32]


def _canon(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def cart_hash(snap: CartSnapshot) -> str:
    """Stable digest of everything the user is about to pay for. `captured_at`, tab, frame and the ticking ETA are
    left out; the origin, every line, fee, discount, extra, the total, address, payment hint and slot are in."""
    body = {
        "o": snap.origin,
        "i": sorted([i.name, i.quantity, i.unit_price_paise, i.line_total_paise, i.product_id] for i in snap.items),
        "f": sorted([r.kind, r.label, r.amount_paise] for r in snap.fees),
        "d": sorted([r.kind, r.label, r.amount_paise] for r in snap.discounts),
        "x": sorted([r.kind, r.label, r.amount_paise] for r in snap.extras),
        "t": snap.total_paise,
        "a": address_fingerprint(snap.address_display),
        "p": snap.payment_hint,
        "s": snap.slot,
    }
    return hashlib.sha256(_canon(body)).hexdigest()


# ---------------------------------------------------------------- parsing the extension's cart read

def _int_qty(v: Any) -> int:
    if isinstance(v, bool):
        raise CartParseError("bad quantity")
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, str) and v.strip().isdigit():
        v = int(v.strip())
    if not isinstance(v, int) or not 0 <= v <= 999:
        raise CartParseError("bad quantity")
    return v


def _rows(raw: Any, *, extras: bool, discounts: bool = False) -> tuple[Row, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)) or len(raw) > MAX_ROWS:
        raise CartParseError("bad rows")
    out = []
    for r in raw:
        if not isinstance(r, Mapping):
            raise CartParseError("bad row")
        label = clean_text(r.get("label"), 80)
        amt = to_paise(r.get("amount"))
        if amt is None:
            raise CartParseError("bad amount")
        if discounts:
            amt = abs(amt)
            kind = classify_label(label, r.get("kind"))
            kind = "coupon" if kind == "coupon" else "offer"
        elif extras:
            if amt < 0:
                raise CartParseError("negative charge")
            kind = classify_label(label, r.get("kind"))
            kind = kind if kind in EXTRA_KINDS else "addon"
        else:
            if amt < 0:
                raise CartParseError("negative fee")
            kind = classify_label(label, r.get("kind"))
        out.append(Row(label, amt, kind))
    return tuple(out)


def parse_snapshot(raw: Any, *, origin: str, tab: Optional[int] = None, frame: Optional[int] = None,
                   now: Optional[float] = None) -> CartSnapshot:
    """Extension cart read -> CartSnapshot. `origin` is the real origin of the frame the extension read, not a value
    taken from the page's own data. Fees the page files under the wrong kind are re-classified by label; fee rows
    that turn out to be tips, donations, add-ons or coupons move to `extras`. An unreadable total is kept as None."""
    if not isinstance(raw, Mapping):
        raise CartParseError("cart read is not a mapping")
    items_raw = raw.get("items")
    if not isinstance(items_raw, (list, tuple)) or len(items_raw) > MAX_LINES:
        raise CartParseError("bad items")
    items = []
    for it in items_raw:
        if not isinstance(it, Mapping):
            raise CartParseError("bad item")
        name = clean_text(it.get("name"), 120)
        if not name:
            raise CartParseError("item without a name")
        qty = _int_qty(it.get("qty", it.get("quantity", 1)))
        unit = to_paise(it.get("unit_price"))
        total = to_paise(it.get("line_total"))
        if unit is None and total is None:
            raise CartParseError("item without a price")
        if unit is None:
            unit = total // qty if qty else 0
        if total is None:
            total = unit * qty
        if unit < 0 or total < 0:
            raise CartParseError("negative price")
        items.append(LineItem(name, qty, unit, total, clean_text(it.get("id"), 64), clean_text(it.get("unit"), 30)))
    fees_all = _rows(raw.get("fees"), extras=False)
    fees = tuple(r for r in fees_all if r.kind not in EXTRA_KINDS)
    moved = tuple(r for r in fees_all if r.kind in EXTRA_KINDS)
    extras = _rows(raw.get("extras"), extras=True) + moved
    discounts = _rows(raw.get("discounts"), extras=False, discounts=True)
    total = to_paise(raw.get("total"))
    if total is not None and total < 0:
        total = None
    return CartSnapshot(
        origin=str(origin), items=tuple(items), fees=fees, discounts=discounts, extras=extras, total_paise=total,
        address_display=clean_text(raw.get("address"), 200), payment_hint=clean_text(raw.get("payment"), 60),
        slot=clean_text(raw.get("slot"), 60), eta_text=clean_text(raw.get("eta"), 60),
        captured_at=now if now is not None else time.time(), tab=tab, frame=frame)


# ---------------------------------------------------------------- product matching

_STOP = frozenset({"the", "of", "and", "with", "in", "a", "an", "for", "to", "or"})


def _stem(t: str) -> str:
    if len(t) > 4 and t.endswith("ies"):
        return t[:-3] + "y"
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def tokens(text: str) -> list[str]:
    """Searchable words of a product title or query: lowercased, accents and sizes removed, plurals folded."""
    s = re.sub(r"(\d)\s*[x×]\s*(\d)", r"\1 x \2", _norm_str(str(text)))
    s = UNIT_RE.sub(" ", s).replace("'", "")
    return [_stem(t) for t in re.findall(r"[a-z0-9]+", s) if t not in _STOP]


def normalized_title(text: str) -> str:
    return " ".join(tokens(text)) + "|" + ",".join(f"{b}{a:g}" for b, a in sorted(extract_units(text)))


def _tok_eq(a: str, b: str) -> bool:
    if a == b:
        return True
    return min(len(a), len(b)) >= 5 and SequenceMatcher(None, a, b).ratio() >= TOKEN_FUZZ


def _covered(needles: Sequence[str], hay: Sequence[str]) -> int:
    return sum(1 for n in needles if any(_tok_eq(n, h) for h in hay))


@dataclass(frozen=True)
class MatchScore:
    score: float
    coverage: float
    precision: float
    unit: str       # "none" (query has no size) | "match" | "absent" (title has none) | "mismatch"
    brand_ok: bool


def _unit_state(want: Optional[Iterable[tuple[str, float]]], title: str) -> str:
    want = list(want or [])
    if not want:
        return "none"
    have = extract_units(title)
    if not have:
        return "absent"
    for wb, wa in want:
        for hb, ha in have:
            if wb == hb and abs(wa - ha) <= 1e-6 * max(1.0, wa):
                return "match"
    return "mismatch"


def match_score(item: ItemSpec, title: str) -> MatchScore:
    """How well a shop's product title fits an intent item. Deterministic: coverage of the query's words (75%) and
    precision of the title (25%), then caps for a wrong size or brand and a small cut for an unstated size."""
    q = tokens(item.query)
    t = tokens(title)
    if not q or not t:
        return MatchScore(0.0, 0.0, 0.0, "none", True)
    cov_n = _covered(q, t)
    coverage = cov_n / len(q)
    matched_title = sum(1 for h in t if any(_tok_eq(n, h) for n in q))
    precision = matched_title / len(t)
    want = extract_units(item.unit or "") or extract_units(item.query)
    unit = _unit_state(want, title)
    brand_ok = True
    if item.brand:
        b = tokens(item.brand)
        brand_ok = bool(b) and _covered(b, t) == len(b)
    score = 0.75 * coverage + 0.25 * precision
    if unit == "mismatch":
        score = min(score, 0.40)
    elif unit == "absent":
        score *= 0.9
    if not brand_ok:
        score = min(score, 0.50)
    return MatchScore(round(score, 4), round(coverage, 4), round(precision, 4), unit, brand_ok)


def line_matches_item(item: ItemSpec, title: str) -> bool:
    m = match_score(item, title)
    return m.coverage >= CART_COVERAGE and m.unit in ("none", "match", "absent") and m.brand_ok


def titles_equivalent(a: str, b: str) -> bool:
    ta, tb = set(tokens(a)), set(tokens(b))
    if not ta or not tb:
        return False
    jac = len(ta & tb) / len(ta | tb)
    return jac >= TITLE_SAME and sorted(extract_units(a)) == sorted(extract_units(b))


@dataclass(frozen=True)
class Candidate:
    product_id: str
    title: str
    unit_price_paise: int
    unit_text: str = ""
    in_stock: bool = True
    image: str = ""                          # the product's own photo address from the page (https only), for the orb's cover


def parse_candidates(raw: Any, limit: int = 30) -> tuple[Candidate, ...]:
    """Search results from the extension, bounded: id, title, price, size, stock. Anything else is dropped."""
    if not isinstance(raw, (list, tuple)):
        return ()
    out = []
    for r in list(raw)[:limit]:
        if not isinstance(r, Mapping):
            continue
        title = clean_text(r.get("title"), 120)
        price = to_paise(r.get("price"))
        if not title or price is None or price < 0:
            continue
        out.append(Candidate(clean_text(r.get("id"), 64), title, price, clean_text(r.get("unit"), 30), bool(r.get("in_stock", True)),
                             clean_image_url(r.get("image"))))
    return tuple(out)


@dataclass(frozen=True)
class PickedProduct:
    item_index: int
    product_id: str
    title: str
    unit_price_paise: int
    quantity: int
    image: str = ""


@dataclass(frozen=True)
class PickDecision:
    kind: str                                # "auto" | "ask" | "none"
    chosen: Optional[Candidate]
    ranked: tuple[tuple[Candidate, MatchScore], ...]


def pick_best(item: ItemSpec, candidates: Iterable[Candidate]) -> PickDecision:
    """Rank candidates. `auto` only when clearly the best; otherwise `ask` the user (at most five options); `none`
    when nothing is close enough. Ties break by price, then title, then id, so the order never depends on the page."""
    scored = []
    for c in candidates:
        if not c.in_stock:
            continue
        if item.max_unit_price_paise is not None and c.unit_price_paise > item.max_unit_price_paise:
            continue
        s = match_score(item, c.title + (" " + c.unit_text if c.unit_text else ""))
        if s.score >= MATCH_MAYBE:
            scored.append((c, s))
    scored.sort(key=lambda cs: (-cs[1].score, cs[0].unit_price_paise, cs[0].title, cs[0].product_id))
    ranked = tuple(scored[:5])
    if not ranked:
        return PickDecision("none", None, ())
    top = ranked[0]
    if top[1].score >= MATCH_ACCEPT:
        if len(ranked) == 1:
            return PickDecision("auto", top[0], ranked)
        second = ranked[1]
        same = normalized_title(top[0].title) == normalized_title(second[0].title)
        if same or top[1].score - second[1].score >= PICK_MARGIN:
            return PickDecision("auto", top[0], ranked)
    return PickDecision("ask", None, ranked)


# ---------------------------------------------------------------- address expectation

@dataclass(frozen=True)
class AddressExpectation:
    """What the saved address should look like on the page. `text` is personal data: it is compared in code and
    never logged, emitted or shown to the model (repr hides it)."""
    handle: str
    text: str = field(repr=False)
    hint: str = ""                      # masked hint for the card, e.g. "Home, Pune 411001"

    def matches(self, displayed: str) -> bool:
        want = address_tokens(self.text)
        have = set(address_tokens(displayed))
        if len(want) < 2 or not have:
            return False
        numeric = [t for t in want if any(ch.isdigit() for ch in t)]
        if any(t not in have for t in numeric):
            return False
        words = [t for t in want if t not in numeric]
        return not words or sum(1 for w in words if w in have) / len(words) >= 0.75


# ---------------------------------------------------------------- the diff

def _assign_lines(intent: OrderIntent, snap: CartSnapshot, picks: Mapping[int, PickedProduct]
                  ) -> "list[tuple[LineItem, Optional[int], str]]":
    """Which intent item each cart line belongs to: (line, item index or None, "ok" | "substituted" | "extra")."""
    by_id = {p.product_id: i for i, p in picks.items() if p.product_id}
    out: list[tuple[LineItem, Optional[int], str]] = []
    # Picks that are in the cart as themselves. A similar line beside the exact product is something else already in the
    # cart (left from before), not a swap (live 2026-12-21: Charcoal picked, Taupe from an earlier run -> 'substituted').
    present = set()
    for line in snap.items:
        for i, p in picks.items():
            if (line.product_id and p.product_id and line.product_id == p.product_id) or titles_equivalent(line.name, p.title):
                present.add(i)
    for line in snap.items:
        idx: Optional[int] = None
        if line.product_id and line.product_id in by_id:
            idx = by_id[line.product_id]
        else:
            for i, p in picks.items():
                if titles_equivalent(line.name, p.title):
                    idx = i
                    break
        if idx is None:
            fuzzy = [i for i, it in enumerate(intent.items) if line_matches_item(it, line.name)]
            if fuzzy and picks and fuzzy[0] in picks and fuzzy[0] not in present:
                out.append((line, None, "substituted"))
                continue
            if fuzzy and not picks:
                idx = fuzzy[0]
            else:
                out.append((line, None, "extra"))
                continue
        out.append((line, idx, "ok"))
    return out


@dataclass(frozen=True)
class ExtraLine:
    """Something in the cart the order did not ask for: a whole extra line (item_index None) or the surplus units of an
    asked-for item (item_index set; quantity is the surplus, cart_quantity what the cart holds)."""
    name: str
    quantity: int
    cart_quantity: int
    unit_price_paise: int
    product_id: str = ""
    item_index: Optional[int] = None

    @property
    def whole_line(self) -> bool:
        return self.item_index is None

    @property
    def price_paise(self) -> int:
        return self.unit_price_paise * self.quantity


EXTRAS_ONLY_KINDS = frozenset({FindingKind.EXTRA_ITEM, FindingKind.HIGHER_QUANTITY})


def extras_only(findings: Sequence[Finding]) -> bool:
    """True when something blocks and every blocking finding is an extra item or a higher quantity."""
    blocking = [f for f in findings if f.severity == Severity.BLOCK]
    return bool(blocking) and all(f.kind in EXTRAS_ONLY_KINDS for f in blocking)


def find_extras(intent: OrderIntent, snap: CartSnapshot, picks: Optional[Mapping[int, PickedProduct]] = None) -> tuple[ExtraLine, ...]:
    """The extra lines and surplus units in the cart, found with the same matching `diff` uses."""
    picks = dict(picks or {})
    out: list[ExtraLine] = []
    held = [0] * len(intent.items)
    first: dict[int, LineItem] = {}
    for line, idx, how in _assign_lines(intent, snap, picks):
        if how == "extra":
            out.append(ExtraLine(line.name, line.quantity, line.quantity, line.unit_price_paise, line.product_id))
        elif how == "ok" and idx is not None:
            held[idx] += line.quantity
            first.setdefault(idx, line)
    for i, it in enumerate(intent.items):
        if held[i] > it.quantity and i in first:
            ln = first[i]
            out.append(ExtraLine(ln.name, held[i] - it.quantity, held[i], ln.unit_price_paise, ln.product_id, i))
    return tuple(out)


def diff(intent: OrderIntent, snap: CartSnapshot, *, picks: Optional[Mapping[int, PickedProduct]] = None,
         address: Optional[AddressExpectation] = None,
         fee_baseline: Optional[Mapping[str, int]] = None) -> tuple[Finding, ...]:
    """Typed findings for everything in the cart that the user's intent does not explain."""
    out: list[Finding] = []
    B, W = Severity.BLOCK, Severity.WARN

    if snap.origin != intent.merchant_origin:
        out.append(_f(FindingKind.ORIGIN_MISMATCH, B, f"cart is on {snap.origin}, order is for {intent.merchant_origin}"))
    if not snap.items:
        out.append(_f(FindingKind.EMPTY_CART, B, "the cart is empty"))

    picks = dict(picks or {})
    got = [0] * len(intent.items)
    for line, idx, how in _assign_lines(intent, snap, picks):
        if how == "substituted":
            fuzzy = [i for i, it in enumerate(intent.items) if line_matches_item(it, line.name)]
            out.append(_f(FindingKind.SUBSTITUTED_PRODUCT, B,
                          f"'{line.name[:60]}' is in the cart instead of '{picks[fuzzy[0]].title[:60]}'"))
            continue
        if idx is None:
            out.append(_f(FindingKind.EXTRA_ITEM, B, f"'{line.name[:60]}' x{line.quantity} is not part of the order"))
            continue
        got[idx] += line.quantity
        ref = picks[idx].unit_price_paise if idx in picks else None
        if ref is not None and line.unit_price_paise > ref * PRICE_RISE_RATIO and line.unit_price_paise - ref > PRICE_RISE_PAISE:
            out.append(_f(FindingKind.PRICE_CHANGED, B,
                          f"'{line.name[:60]}' now {format_money(line.unit_price_paise)}, was {format_money(ref)}"))
        cap = intent.items[idx].max_unit_price_paise
        if cap is not None and line.unit_price_paise > cap:
            out.append(_f(FindingKind.PRICE_CHANGED, B, f"'{line.name[:60]}' costs more than your limit of {format_money(cap)}"))
        if abs(line.quantity * line.unit_price_paise - line.line_total_paise) > TOTAL_TOLERANCE_PAISE:
            out.append(_f(FindingKind.LINE_MATH, B, f"'{line.name[:60]}' line total does not equal quantity times price"))
    for i, it in enumerate(intent.items):
        if got[i] > it.quantity:
            out.append(_f(FindingKind.HIGHER_QUANTITY, B, f"'{it.query[:60]}': {got[i]} in cart, you asked for {it.quantity}"))
        elif got[i] == 0:
            out.append(_f(FindingKind.MISSING_ITEM, W, f"'{it.query[:60]}' is not in the cart"))
        elif got[i] < it.quantity:
            out.append(_f(FindingKind.LOWER_QUANTITY, W, f"'{it.query[:60]}': {got[i]} in cart, you asked for {it.quantity}"))

    allowed = set(intent.allowed_fee_kinds)
    for r in snap.fees:
        if r.kind not in allowed:
            out.append(_f(FindingKind.UNEXPECTED_FEE, B, f"unexpected fee '{r.label[:60]}' {format_money(r.amount_paise)}"))
        elif fee_baseline is not None and r.amount_paise > fee_baseline.get(r.kind, 0) + TOTAL_TOLERANCE_PAISE:
            out.append(_f(FindingKind.UNEXPECTED_FEE, W, f"'{r.label[:60]}' rose to {format_money(r.amount_paise)}"))
    subtotal = snap.items_sum()
    fee_total = sum(r.amount_paise for r in snap.fees)
    if subtotal and fee_total > subtotal * FEES_HIGH_RATIO:
        out.append(_f(FindingKind.FEES_HIGH, W, f"fees {format_money(fee_total)} are over half of the items {format_money(subtotal)}"))

    _extra = {"tip": FindingKind.TIP_ADDED, "donation": FindingKind.DONATION_ADDED, "addon": FindingKind.ADDON_ADDED,
              "coupon": FindingKind.COUPON_APPLIED}
    for r in snap.extras:
        out.append(_f(_extra.get(r.kind, FindingKind.ADDON_ADDED), B, f"'{r.label[:60]}' {format_money(r.amount_paise)} was added"))
    for r in snap.discounts:
        if r.kind == "coupon":
            out.append(_f(FindingKind.COUPON_APPLIED, B, f"coupon '{r.label[:60]}' is applied; Nimbus never applies coupons"))

    if snap.total_paise is None:
        out.append(_f(FindingKind.TOTAL_UNREADABLE, B, "the order total could not be read"))
    else:
        if snap.total_paise > intent.max_total_paise:
            out.append(_f(FindingKind.TOTAL_OVER_CAP, B,
                          f"total {format_money(snap.total_paise)} is over your cap {format_money(intent.max_total_paise)}"))
        if abs(snap.computed_total() - snap.total_paise) > TOTAL_TOLERANCE_PAISE:
            out.append(_f(FindingKind.TOTAL_MISMATCH, B,
                          f"lines add up to {format_money(snap.computed_total())} but the page charges {format_money(snap.total_paise)}"))

    if address is None or address.handle != intent.address_handle:
        out.append(_f(FindingKind.ADDRESS_UNVERIFIED, B, "the saved address could not be checked"))
    elif not snap.address_display:
        out.append(_f(FindingKind.ADDRESS_UNVERIFIED, B, "the page shows no delivery address"))
    elif not address.matches(snap.address_display):
        out.append(_f(FindingKind.ADDRESS_MISMATCH, B, "the delivery address on the page is not your saved address"))
    return tuple(out)


# ---------------------------------------------------------------- verification result

_SEAL = object()


@dataclass(frozen=True)
class Verification:
    """A snapshot that went through `verify_cart`. Only this type can build a confirmation card; it cannot be
    constructed elsewhere (the seal is module-private)."""
    snapshot: CartSnapshot
    findings: tuple[Finding, ...]
    cart_hash: str
    intent_hash: str
    _seal: object = field(default=None, repr=False, compare=False)

    @property
    def blocking(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == Severity.BLOCK)

    @property
    def ok(self) -> bool:
        return self._seal is _SEAL and not self.blocking and self.snapshot.total_paise is not None

    @property
    def warnings(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity != Severity.BLOCK)


def verify_cart(frozen: FrozenIntent, snap: CartSnapshot, *, picks: Optional[Mapping[int, PickedProduct]] = None,
                address: Optional[AddressExpectation] = None,
                fee_baseline: Optional[Mapping[str, int]] = None) -> Verification:
    intent = frozen.assert_intact()
    findings = diff(intent, snap, picks=picks, address=address, fee_baseline=fee_baseline)
    return Verification(snap, findings, cart_hash(snap), frozen.hash, _SEAL)
