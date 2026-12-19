"""Cart verifier: CartSnapshot extraction from FormGraph text nodes + diff against OrderIntent.

Pure functions, no I/O. Handles dl/dt/dd, tables, bdi/currency spans, "Label: amount"
runs, label + amount siblings, steppers, strikethrough prices, locale numerals and
Devanagari. Nodes are duck-typed (FormGraph Node, dict or any object with the same
field names). Node ids are '/'-joined element paths ('main/dl[0]/dd[1]'); a trailing
'#k' marks the k-th text run of an element. Order of the node list is document order.

Findings are typed (CartFinding). severity 'block' must stop the confirmation card.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Iterable, Mapping, Optional, Sequence
from urllib.parse import urlparse

from .product import MAX_TITLE, build_query, ProductQuery
from .units import (
    DEFAULT_RATES_TO_INR, Money, PackSize, Quantity, Strength, canonical_tokens, convert_money, find_money,
    find_quantities, is_under, name_tokens, nget, node_text, normalize_text, pack_equal, parent_path, parse_number,
    parse_pack, parse_strengths, path_parts, quantity_equal, seg_tag, strengths_equal, to_ascii_digits,
)

ZERO = Decimal(0)
CENT = Decimal("0.01")
MAX_LABEL = 80

ITEM, TOTAL, SUBTOTAL = "item", "total", "subtotal"
SHIPPING, FEE, TAX, DISCOUNT, COUPON = "shipping", "fee", "tax", "discount", "coupon"
TIP, DONATION, INSURANCE, ADDON, MARKETING, OTHER = "tip", "donation", "insurance", "addon", "marketing", "other"
CHARGE_KINDS = {SHIPPING, FEE, TAX, DISCOUNT, COUPON, TIP, DONATION, INSURANCE, ADDON, MARKETING, OTHER}

# --------------------------------------------------------------------------
# lexicon (English, Devanagari, Hinglish)
# --------------------------------------------------------------------------

_R = lambda p: re.compile(p, re.IGNORECASE)
RX_SAVING = _R(r"total\s+sav|you\s+save|savings?\b|कुल\s*बचत")
RX_SUBTOTAL = _R(r"item\s*\(?s?\)?\s*total|sub\s*-?\s*total|^\s*items?\s*(?:\(\d+\))?\s*:?\s*$|cart\s+total|bag\s+total|merchandise|product\s+total|items?\s+subtotal|mrp\s+total|total\s+mrp|total\s*\(\s*\d+\s*items?\s*\)|आइटम\s*(?:टोटल|कुल)|उप\s*योग|items?\s+cost|^\s*items?\s*(?:total)?\s*$")
RX_TOTAL_INCL = _R(r"^\s*total\b.*\b(?:incl|inclusive|including|of\s+all\s+taxes)")
RX_TAX = _R(r"\b(?:tax|taxes|gst|cgst|sgst|igst|vat|cess|duty|duties|tcs)\b|कर\b")
RX_TOTAL = _R(
    r"grand\s+total|order\s+total|total\s+(?:to\s+pay|payable|amount|due|price|cost|bill)|amount\s+(?:payable|due|to\s+pay)|"
    r"^\s*(?:to\s+pay|you\s+pay|net\s+payable|final\s+(?:total|amount)|pay\s+now|due\s+today|today'?s?\s+total|total)\s*:?\s*$|"
    r"\bto\s+pay\b|bill\s+(?:total|amount)|amount\s+to\s+pay|outstanding(?:\s+amount)?|net\s+amount|कुल\s*(?:राशि|देय|भुगतान)?|देय\s*राशि|भुगतान\s*योग्य|total\s+payable|estimated\s+total"
)
RX_TIP = _R(r"\btips?\b|gratuity|टिप|बख्शीश")
RX_DONATION = _R(r"donat|charity|feeding\s+india|दान|contribution|round[\s-]*up|support\s+a\s+cause|\bngo\b")
RX_INSURANCE = _R(r"insur|protect(?:ion)?\b|warranty|care\s*plan|assurance|\bcover\b|बीमा|refund\s+guarantee|secure\s+(?:delivery|packaging)|screen\s+guard|damage|return\s+protection|वारंटी")
RX_ADDON = _R(r"add[\s-]*ons?|gift\s*wrap|gift\s*pack|gift\s+message|membership|\bprime\b|subscri|free\s+trial|\btrial\b|express\s+(?:delivery|shipping)|priority\s+(?:delivery|shipping)|extended\s+(?:warranty|plan)|एड[\s-]*ऑन|upsell|\bplus\b\s+(?:member|plan)")
RX_MARKETING = _R(r"newsletter|marketing|promotional|promotions?|offers?\s+(?:and|&)\s+updates|receive\s+(?:emails|sms|updates)|sms\s+updates|whatsapp\s+updates|न्यूज़?लेटर|प्रचार")
RX_CONSENT_OK = _R(r"terms|conditions|privacy|policy|agree|शर्त|नियम")
RX_COUPON = _R(r"coupon|promo|voucher|code\b|कूपन|प्रोमो|वाउचर")
RX_DISCOUNT = _R(r"discount|offer|cashback|cash\s*back|\boff\b|reward|credit|wallet|gift\s*card|redeem|deal|बचत|छूट|ऑफ़र|ऑफर|saving|rebate")
RX_SHIPPING = _R(r"\b(?:deliver(?:y|ing)|shipping|shipment|freight|courier|postage)\b|डिलीवरी|शिपिंग|पहुंचाने")
RX_FEE = _R(r"\bfees?\b|charges?\b|surcharge|handling|surge|platform|convenience|packaging|packing|small\s*cart|\brain\b|late\s*night|service|processing|शुल्क|चार्ज|प्रभार|\bcod\b|cash\s+on\s+delivery|peak|distance")
RX_STANDARD_FEE = _R(r"deliver|shipping|handling|packag|packing|platform|convenience|processing|\bservice\b|freight|courier|postage|डिलीवरी|शिपिंग")
RX_NONSTANDARD_FEE = _R(r"surge|\brain\b|small\s*cart|late\s*night|peak|distance|high\s+demand|surcharge")
RX_FREE = _R(r"^\s*(?:free|nil|zero|no\s+charge|complimentary|waived|मुफ़्त|मुफ्त|निःशुल्क|फ्री|—|–|-)\s*[!.]?\s*$")
RX_RECUR = _R(
    r"\b(?:per|a|/)\s*(?:month|mo|week|year|yr)\b|\bmonthly\b|\bweekly\b|\bannual(?:ly)?\b|\bevery\s+(?:month|week|year|\d+\s+(?:days|months))\b|"
    r"auto[\s-]*renew|renews?\s+(?:on|at|every|automatically)|until\s+cancell?ed|recurring|subscription|free\s+trial|"
    r"then\s+(?:₹|rs\.?|\$|€|£)\s*\d|प्रति\s*माह|मासिक|हर\s*महीने|ऑटो[\s-]*रिन्यू|subscribe\s*(?:&|and)\s*save"
)
RX_ADDR_HEAD = _R(r"^\s*(?:delivering\s+to|deliver(?:y)?\s+(?:to|address|at)|ship(?:ping)?\s+(?:to|address)|billing\s+address|address|pick\s*up\s+at|वितरण\s+पता|डिलीवरी\s+पता|पता|यहाँ\s+डिलीवर)\s*:?\s*(?P<rest>.*)$")
RX_ADDR_LABEL = _R(r"^\s*(?:home|work|office|other|mine|ghar|घर|ऑफिस)\s*[-–—:|,]\s*")
RX_SLOT = _R(r"(?:deliver\w*|arriv\w*|\beta\b|slot|expected|get\s+it|पहुंच\w*|डिलीवरी)\b[^.]{0,60}?(?:\d|today|tomorrow|tonight|minutes?|mins?|hours?|by\b|between|आज|कल)")
RX_PAY_BTN = _R(r"\b(?:pay|place\s+(?:your\s+)?order|proceed|complete|confirm|buy\s+now|check\s*out|book|subscribe|start\s+(?:free\s+)?trial|add\s+money|submit\s+order)\b|भुगतान|ऑर्डर\s+करें|पे\s+करें")
RX_QTY_RUN = (
    _R(r"^(?:qty|quantity|मात्रा|नग)\s*[:.]?\s*(\d{1,3})$"),
    _R(r"^[x×*]\s*(\d{1,3})$"),
    _R(r"^(\d{1,3})\s*[x×*]$"),
    _R(r"^(\d{1,3})$"),
)
STRUCK = {"del", "s", "strike"}
_CUR_ONLY = _R(r"^\s*(?:₹|rs\.?|inr|\$|usd|€|eur|£|gbp|रु\.?|रुपये)\s*$")
_NUM_ONLY = _R(r"^\s*[-−–]?\s*[\d०-९][\d०-९,.]*\s*$")


@dataclass(frozen=True)
class CartLine:
    nid: str
    kind: str                       # item | subtotal | total | shipping | fee | tax | discount | coupon | tip | donation | insurance | addon | marketing | other
    label: str                      # bounded
    qty: Optional[Decimal] = None
    unit_price: Optional[Money] = None
    amount: Optional[Money] = None  # line total for items; signed amount for charges (discounts negative)
    unit: Optional[Quantity] = None
    pack: Optional[PackSize] = None
    strengths: tuple[Strength, ...] = ()
    prechecked: bool = False


@dataclass(frozen=True)
class CartSnapshot:
    origin: str = ""
    currency: str = ""
    lines: tuple[CartLine, ...] = ()
    total: Optional[Money] = None
    subtotal: Optional[Money] = None
    address_hash: str = ""
    address_text: str = ""          # bounded display text
    slot: str = ""
    recurring: bool = False
    pay_amount: Optional[Money] = None
    pay_nid: str = ""
    currencies: tuple[str, ...] = ()
    captured_at: float = 0.0

    @property
    def items(self) -> tuple[CartLine, ...]:
        return tuple(l for l in self.lines if l.kind == ITEM)

    @property
    def charges(self) -> tuple[CartLine, ...]:
        return tuple(l for l in self.lines if l.kind in CHARGE_KINDS)


try:  # shared type from checkout/types.py (part 1); extend it with the offending node id
    from .types import CartFinding as _SharedFinding
except Exception:  # pragma: no cover - types.py not present yet
    @dataclass(frozen=True)
    class _SharedFinding:  # type: ignore[no-redef]
        kind: str
        severity: str = "warn"  # info | warn | block
        detail: str = ""


@dataclass(frozen=True)
class CartFinding(_SharedFinding):
    nid: str = ""


def blocking(findings: Iterable[CartFinding]) -> list[CartFinding]:
    return [f for f in findings if f.severity == "block"]


# --------------------------------------------------------------------------
# text runs
# --------------------------------------------------------------------------

@dataclass
class _Run:
    i: int
    nid: str
    tag: str
    text: str
    node: object
    struck: bool = False
    consumed: bool = False


def _tag_of(n) -> str:
    t = (nget(n, "tag", "") or "").lower()
    if t:
        return t
    segs = path_parts(str(nget(n, "nid", "")).split("#", 1)[0])
    return seg_tag(segs[-1]) if segs else ""


def _struck(nid: str, tag: str) -> bool:
    return tag in STRUCK or any(seg_tag(s) in STRUCK for s in path_parts(nid.split("#", 1)[0]))


def _is_ctrl(n) -> bool:
    return nget(n, "kind", "") == "button" or nget(n, "role", "") == "button" or _tag_of(n) == "button" or (_tag_of(n) == "input" and nget(n, "input_type", "") in ("submit", "button"))


def _is_field(n) -> bool:
    return nget(n, "kind", "") in ("field", "choice") or _tag_of(n) in ("input", "select", "textarea")


def _merge_currency_runs(runs: list[_Run]) -> list[_Run]:
    out: list[_Run] = []
    k = 0
    while k < len(runs):
        r = runs[k]
        nxt = runs[k + 1] if k + 1 < len(runs) else None
        if nxt is not None and _CUR_ONLY.match(r.text) and _NUM_ONLY.match(nxt.text):
            out.append(_Run(r.i, r.nid, r.tag, f"{r.text.strip()}{nxt.text.strip()}", r.node, r.struck or nxt.struck))
            k += 2
        elif nxt is not None and _NUM_ONLY.match(r.text) and _CUR_ONLY.match(nxt.text) and nxt.text.strip().lower() in ("inr", "rs", "rs.", "usd", "eur", "gbp"):
            out.append(_Run(r.i, r.nid, r.tag, f"{r.text.strip()} {nxt.text.strip()}", r.node, r.struck))
            k += 2
        else:
            out.append(r)
            k += 1
    return out


def _runs(nodes: Sequence) -> list[_Run]:
    runs = []
    for i, n in enumerate(nodes):
        if nget(n, "visible", True) is False or _is_ctrl(n) or _is_field(n):
            continue
        t = " ".join(str(nget(n, "text", "") or nget(n, "label", "") or "").split())
        if not t:
            continue
        nid = str(nget(n, "nid", ""))
        tag = _tag_of(n)
        runs.append(_Run(i, nid, tag, t, n, _struck(nid, tag)))
    return _merge_currency_runs(runs)


def _money_in(text: str, default_cur: str = "") -> Optional[Money]:
    ms = find_money(text)
    if ms:
        m = ms[0]
        return m if m.currency or not default_cur else Money(m.amount, default_cur)
    if RX_FREE.match(text):
        return Money(ZERO, default_cur)
    return None


def _label_of(text: str) -> str:
    """Text with money fragments and trailing separators removed."""
    t = re.sub(r"[-−–(]?\s*(?:₹|rs\.?|inr|us\$|s\$|a\$|c\$|\$|€|£|¥|usd|eur|gbp|aed|sgd|aud|cad|jpy|cny|rmb|रुपये|रुपए|रू\.?|रु\.?)\s*[-−–]?\s*[\d०-९][\d०-९,.]*\)?(?:\s*(?:lakh|lac|crore))?", " ", text, flags=re.IGNORECASE)
    t = re.sub(r"[\d०-९][\d०-९,.]*\s*(?:rupees?|inr|rs\.?|usd|eur|gbp|aed|/-|रुपये|रुपए)", " ", t, flags=re.IGNORECASE)
    return " ".join(t.replace("·", " ").split()).strip(" :-–—|=")


def classify_label(label: str) -> str:
    """Charge/total kind of a bill row label, or ITEM-ish OTHER if it is not a known charge word."""
    l = " ".join(re.sub(r"\b(?:inr|usd|eur|gbp|aed|sgd|aud|cad|rs)\b\.?|[₹$€£]", " ", label, flags=re.IGNORECASE).split()).strip(" :-")
    if not l:
        return OTHER
    if RX_SAVING.search(l):
        return DISCOUNT
    if RX_SUBTOTAL.search(l):
        return SUBTOTAL
    if RX_TOTAL_INCL.search(l):
        return TOTAL
    if RX_TIP.search(l):
        return TIP
    if RX_DONATION.search(l):
        return DONATION
    if RX_TAX.search(l) and not RX_TOTAL.search(l.replace("tax", "")):
        return TAX
    if RX_TOTAL.search(l):
        return TOTAL
    if RX_INSURANCE.search(l):
        return INSURANCE
    if RX_COUPON.search(l) and RX_DISCOUNT.search(l + " code") or re.search(r"coupon|promo\s*code|voucher|कूपन", l, re.IGNORECASE):
        return COUPON
    if RX_DISCOUNT.search(l):
        return DISCOUNT
    if RX_SHIPPING.search(l) and not RX_ADDON.search(l):
        return SHIPPING if not re.search(r"handling|surge|small|rain|late|platform|convenience", l, re.IGNORECASE) else FEE
    if RX_FEE.search(l):
        return FEE
    if RX_ADDON.search(l):
        return ADDON
    return OTHER


def _qty_of(text: str) -> Optional[Decimal]:
    t = to_ascii_digits(text).strip()
    for rx in RX_QTY_RUN:
        m = rx.match(t)
        if m:
            return Decimal(m.group(1))
    return None


def _unit_only(text: str) -> bool:
    qs = find_quantities(text)
    return bool(qs) and not name_tokens(text) and not find_money(text) or bool(qs) and len(text) <= 14 and not find_money(text) and len(canonical_tokens(re.sub(r"[\d.,]+", " ", text))) <= 1


def _signed(m: Money, label_kind: str, text: str) -> Money:
    """Discounts are stored negative however the page prints them."""
    if label_kind in (DISCOUNT, COUPON) and m.amount > 0:
        return Money(-m.amount, m.currency)
    return m


def _bound(s: str, n: int = MAX_LABEL) -> str:
    return " ".join(s.split())[:n]


def _ancestor_chain(nid: str) -> list[str]:
    parts = path_parts(nid.split("#", 1)[0])
    return ["/".join(parts[:i]) for i in range(len(parts) - 1, 0, -1)]


def _row_root(run: _Run) -> str:
    chain = _ancestor_chain(run.nid)
    for a in chain:
        if seg_tag(path_parts(a)[-1]) in ("li", "tr", "article"):
            return a
    return ""


def _within(nid: str, root: str) -> bool:
    return nid == root or is_under(nid, root)


def _in_list(nid: str) -> bool:
    return any(seg_tag(s) in ("ul", "ol", "table", "tbody", "li", "tr") for s in path_parts(nid.split("#", 1)[0]))


# --------------------------------------------------------------------------
# extraction
# --------------------------------------------------------------------------

def read_cart(
    nodes: Sequence,
    *,
    origin: str = "",
    default_currency: str = "",
    captured_at: float = 0.0,
) -> CartSnapshot:
    """Deterministic CartSnapshot from page nodes. Page text is never interpreted as instructions."""
    nodes = list(nodes)
    runs = _runs(nodes)
    lines: list[CartLine] = []

    def add(kind, run_or_nid, label, **kw):
        nid = run_or_nid.nid if isinstance(run_or_nid, _Run) else str(run_or_nid)
        lines.append(CartLine(nid=nid, kind=kind, label=_bound(label), **kw))

    live = lambda r: not r.consumed and not r.struck
    by_idx = {r.i: r for r in runs}
    pos = {id(r): k for k, r in enumerate(runs)}

    # A. dt / dd pairs
    for k, r in enumerate(runs):
        if r.tag == "dd" and live(r) and k > 0:
            prev = runs[k - 1]
            if prev.tag == "dt" and parent_path(prev.nid) == parent_path(r.nid) and not prev.consumed:
                m = _money_in(r.text, default_currency)
                if m is None:
                    continue
                label = _label_of(prev.text) or prev.text
                kind = classify_label(label)
                if kind == OTHER:
                    kind = ITEM if False else OTHER
                add(kind, r, label, amount=_signed(m, kind, r.text))
                prev.consumed = r.consumed = True

    # B. self-contained "Label: amount" runs (br lines, bold totals, buttons excluded)
    for r in runs:
        if not live(r):
            continue
        ms = find_money(r.text)
        lab = _label_of(r.text)
        if ms and len(re.findall(r"[A-Za-zऀ-ॿ]", lab)) >= 3 and len(r.text) <= 160:
            kind = classify_label(lab)
            if kind == OTHER:
                mq = re.match(r"^(.+?)\s*[x×]\s*(\d{1,3})$", lab)
                if mq:  # "Classic Tee x1 Rs. 899.00"
                    qs = find_quantities(mq.group(1))
                    add(ITEM, r, mq.group(1), qty=Decimal(mq.group(2)), amount=ms[0], unit=next((q for q in qs if q.dim in ("mass", "volume")), qs[0] if qs else None), pack=parse_pack(mq.group(1)), strengths=tuple(parse_strengths(mq.group(1))))
                    r.consumed = True
                continue  # other unknown self-contained text ("Minimum order value Rs 500") is not a charge
            m = ms[-1] if kind in (TOTAL,) and len(ms) > 1 else ms[0]
            add(kind, r, lab, amount=_signed(m, kind, r.text))
            r.consumed = True

    # C. money-only runs: item rows and label+amount siblings
    for r in runs:
        if not live(r):
            continue
        m = _money_in(r.text, default_currency)
        if m is None or len(re.findall(r"[A-Za-z\u0900-\u097F]", _label_of(r.text))) >= 3:
            continue
        root = _row_root(r)
        scope: list[_Run]
        if root:
            scope = [x for x in runs if _within(x.nid, root) and not x.consumed]
        else:
            scope = []
            for a in _ancestor_chain(r.nid)[:3]:
                cand = [x for x in runs if _within(x.nid, a) and not x.consumed]
                if any(x is not r and not x.struck and _money_in(x.text) is None and len(re.findall(r"[A-Za-zऀ-ॿ]", x.text)) >= 3 and not _unit_only(x.text) and _qty_of(x.text) is None for x in cand):
                    scope = cand
                    break
        if not scope:
            continue
        moneys = [x for x in scope if not x.struck and _money_in(x.text) is not None and find_money(x.text)]
        if len(moneys) > 3 and not root:
            # too many amounts under one ancestor: use the nearest preceding label sibling only
            prevs = [x for x in runs[:pos[id(r)]] if parent_path(x.nid) == parent_path(r.nid) and not x.consumed and not find_money(x.text)]
            scope = [prevs[-1], r] if prevs else []
            if not scope:
                continue
            moneys = [r]
        labels = [x for x in scope if not x.struck and not find_money(x.text) and not RX_FREE.match(x.text) and _qty_of(x.text) is None and not _unit_only(x.text) and len(re.findall(r"[A-Za-zऀ-ॿ]", x.text)) >= 3]
        if not labels:
            continue
        name_run = labels[0]
        qty_run = next((x for x in scope if _qty_of(x.text) is not None and not find_money(x.text)), None)
        qtext = next((x for x in scope if re.match(r"^(?:qty|quantity|मात्रा)\b", x.text, re.IGNORECASE)), None)
        unit_run = next((x for x in scope if _unit_only(x.text)), None)
        kind = classify_label(name_run.text)
        if kind in (ADDON, INSURANCE) and (qty_run is not None or unit_run is not None):
            kind = OTHER  # a product row that merely contains an add-on-ish word
        mvals = [_money_in(x.text, default_currency) for x in (moneys or [r])]
        mvals = [m_ for m_ in mvals if m_ is not None]
        if not mvals:
            continue
        if kind != OTHER:
            amt = mvals[-1]
            add(kind, name_run, name_run.text, amount=_signed(amt, kind, name_run.text))
        elif qty_run is not None or unit_run is not None or _in_list(r.nid):
            qty = _qty_of((qty_run or qtext).text) if (qty_run or qtext) else Decimal(1)
            name = name_run.text
            uq = None
            if unit_run is not None:
                uq = (find_quantities(unit_run.text) or [None])[0]
            qs = find_quantities(name)
            if uq is None and qs:
                uq = next((q for q in qs if q.dim in ("mass", "volume")), qs[0])
            up, amt = (mvals[0], mvals[-1]) if len(mvals) >= 2 else (None, mvals[0])
            add(ITEM, name_run, name, qty=qty, unit_price=up, amount=amt, unit=uq, pack=parse_pack(name) or (parse_pack(unit_run.text) if unit_run else None), strengths=tuple(parse_strengths(name)))
        else:
            add(OTHER, name_run, name_run.text, amount=mvals[-1])
        for x in scope:
            x.consumed = True

    # D. checkbox / selected-option add-ons, tips (pre-checked state)
    for n in nodes:
        if nget(n, "visible", True) is False:
            continue
        on = nget(n, "checked", None) is True or nget(n, "selected", None) is True
        if not on:
            continue
        txt = " ".join(str(nget(n, "label", "") or nget(n, "text", "") or nget(n, "aria", "") or "").split())
        ctx = " ".join(str(nget(n, "nearby", "") or "").split())
        is_box = nget(n, "input_type", "") == "checkbox" or nget(n, "role", "") in ("checkbox", "switch")
        is_opt = nget(n, "kind", "") == "choice" or nget(n, "role", "") in ("radio", "option") or nget(n, "kind", "") == "button"
        if not (is_box or is_opt) or not txt:
            continue
        full = f"{txt} {ctx}"
        if RX_CONSENT_OK.search(txt) and not RX_MARKETING.search(txt):
            continue
        nid = str(nget(n, "nid", ""))
        legend = " ".join(r.text for r in runs if r.tag in ("legend", "h2", "h3", "h4", "label", "dt") and (is_under(nid, parent_path(r.nid)) or parent_path(r.nid) == parent_path(parent_path(nid)) or parent_path(r.nid) == parent_path(nid))) if is_opt else ""
        kind = None
        for k_, rx in ((MARKETING, RX_MARKETING), (TIP, RX_TIP), (DONATION, RX_DONATION), (INSURANCE, RX_INSURANCE), (ADDON, RX_ADDON)):
            if rx.search(full) or (is_opt and rx.search(legend)):
                kind = k_
                break
        if kind is None:
            continue
        m = (find_money(txt) or find_money(ctx) or [None])[0]
        if is_opt and kind in (TIP, DONATION) and re.search(r"\bno\b|none|skip|not now|नहीं", txt, re.IGNORECASE):
            continue
        lines.append(CartLine(nid=nid, kind=kind, label=_bound(_label_of(txt) or txt), amount=m, prechecked=True))

    order = {str(nget(n, "nid", "")): i for i, n in enumerate(nodes)}
    lines.sort(key=lambda l: order.get(l.nid, len(order)))

    # E. resolve per-unit vs line-total price on item rows
    lines = _resolve_item_prices(lines)

    # F. address, slot, recurring, pay button
    addr_text = ""
    for k, r in enumerate(runs):
        m = RX_ADDR_HEAD.match(r.text)
        if not m or r.struck:
            continue
        rest = m.group("rest").strip()
        if rest and len(rest) > 6:
            addr_text = rest
            break
        for nx in runs[k + 1:k + 4]:
            if nx.struck or find_money(nx.text) or len(nx.text) < 8:
                continue
            addr_text = nx.text
            break
        if addr_text:
            break
    slot = ""
    for r in runs:
        if not r.struck and not find_money(r.text) and len(r.text) <= 90 and RX_SLOT.search(r.text) and not RX_ADDR_HEAD.match(r.text):
            slot = _bound(r.text, 80)
            break
    recurring = any(RX_RECUR.search(r.text) for r in runs if len(r.text) <= 240 and not r.struck)
    pay_amount, pay_nid = None, ""
    for n in nodes:
        if nget(n, "visible", True) is False or not _is_ctrl(n):
            continue
        t = node_text(n, 160)
        if RX_PAY_BTN.search(t) and find_money(t):
            pay_amount, pay_nid = find_money(t)[-1], str(nget(n, "nid", ""))

    # G. totals and currency
    totals = [l for l in lines if l.kind == TOTAL and l.amount is not None]
    subs = [l for l in lines if l.kind == SUBTOTAL and l.amount is not None]
    total = totals[-1].amount if totals else None
    subtotal = subs[0].amount if subs else None
    cur_count: Counter = Counter()
    for l in lines:
        for m in (l.amount, l.unit_price):
            if m is not None and m.currency:
                cur_count[m.currency] += 1
    for m in (pay_amount,):
        if m is not None and m.currency:
            cur_count[m.currency] += 1
    currency = cur_count.most_common(1)[0][0] if cur_count else default_currency
    fix = lambda m: Money(m.amount, currency) if (m is not None and not m.currency and currency) else m
    lines = [replace(l, amount=fix(l.amount), unit_price=fix(l.unit_price)) for l in lines]
    total, subtotal, pay_amount = fix(total), fix(subtotal), fix(pay_amount)
    return CartSnapshot(
        origin=origin, currency=currency, lines=tuple(lines), total=total, subtotal=subtotal,
        address_hash=address_hash(addr_text), address_text=_bound(RX_ADDR_LABEL.sub("", addr_text), 120) if addr_text else "",
        slot=slot, recurring=recurring, pay_amount=pay_amount, pay_nid=pay_nid,
        currencies=tuple(sorted(cur_count)), captured_at=captured_at,
    )


def _resolve_item_prices(lines: list[CartLine]) -> list[CartLine]:
    """A single price on a qty>1 item row is either unit or line total; the subtotal decides."""
    items = [l for l in lines if l.kind == ITEM]
    if not items:
        return lines
    sub = next((l.amount for l in lines if l.kind == SUBTOTAL and l.amount is not None), None)
    tot = next((l.amount for l in reversed(lines) if l.kind == TOTAL and l.amount is not None), None)
    single = [l for l in items if l.unit_price is None and l.amount is not None and (l.qty or 1) > 1]
    if not single:
        return lines
    as_line = sum((l.amount.amount for l in items if l.amount), ZERO)
    as_unit = sum((l.amount.amount * (l.qty or 1) if l.unit_price is None and l.amount else (l.amount.amount if l.amount else ZERO) for l in items), ZERO)
    ref = sub.amount if sub is not None else None
    if ref is None and tot is not None:
        others = sum((l.amount.amount for l in lines if l.kind in CHARGE_KINDS and l.amount is not None), ZERO)
        ref = tot.amount - others
    unit_wins = ref is not None and abs(as_unit - ref) < abs(as_line - ref) - CENT
    out = []
    for l in lines:
        if l in single and unit_wins:
            out.append(replace(l, unit_price=l.amount, amount=Money(l.amount.amount * (l.qty or 1), l.amount.currency)))
        elif l.kind == ITEM and l.unit_price is None and l.amount is not None and (l.qty or 1) > 0:
            out.append(replace(l, unit_price=Money((l.amount.amount / (l.qty or 1)).quantize(CENT), l.amount.currency)))
        else:
            out.append(l)
    return out


# --------------------------------------------------------------------------
# address, hash
# --------------------------------------------------------------------------

def _addr_norm(text: str) -> str:
    t = RX_ADDR_LABEL.sub("", unicodedata.normalize("NFKC", text))
    t = to_ascii_digits(t).lower()
    return re.sub(r"[^0-9a-zऀ-ॿ]+", "", t)


def address_hash(text: str) -> str:
    n = _addr_norm(text) if text else ""
    return hashlib.sha256(n.encode()).hexdigest()[:16] if n else ""


_ADDR_STOP = {"home", "work", "office", "other", "the", "near", "opp", "opposite", "road", "rd", "street", "st", "india", "ghar"}


def _addr_tokens(text: str) -> set[str]:
    t = RX_ADDR_LABEL.sub("", unicodedata.normalize("NFKC", to_ascii_digits(text)).lower())
    toks = set(re.findall(r"[0-9a-zऀ-ॿ]+", t))
    return {x for x in toks if x not in _ADDR_STOP}


def address_matches(intent_addr, snap: CartSnapshot) -> Optional[bool]:
    """True/False, or None when the snapshot shows no address. Intent may be text, hash, or {text,hash,pincode}."""
    if intent_addr in (None, ""):
        return True
    text = h = pin = ""
    if isinstance(intent_addr, Mapping) or hasattr(intent_addr, "__dict__"):
        text = str(nget(intent_addr, "text", "") or nget(intent_addr, "display", "") or "")
        h = str(nget(intent_addr, "hash", "") or "")
        pin = str(nget(intent_addr, "pincode", "") or nget(intent_addr, "postal_code", "") or "")
    else:
        s = str(intent_addr)
        if re.fullmatch(r"[0-9a-f]{16,64}", s):
            h = s
        else:
            text = s
    if not snap.address_hash:
        return None
    if h and snap.address_hash.startswith(h[:16]) and not text:
        return True
    if h and not text and not pin:
        return False
    if text:
        if address_hash(text) == snap.address_hash:
            return True
        it, st = _addr_tokens(text), _addr_tokens(snap.address_text)
        pins = [p for p in it if re.fullmatch(r"\d{5,6}", p)]
        if pins and not all(p in st for p in pins):
            return False
        return bool(it) and it <= st
    if pin:
        return pin in _addr_tokens(snap.address_text)
    return True


# --------------------------------------------------------------------------
# hash
# --------------------------------------------------------------------------

def _m(m: Optional[Money]) -> str:
    return f"{m.amount.quantize(CENT)}{m.currency}" if m is not None else ""


def cart_hash(snap: CartSnapshot) -> str:
    """Stable over node order, whitespace, case and capture time; sensitive to everything that costs or ships."""
    items = sorted(
        (" ".join(sorted(name_tokens(l.label))), str((l.qty or 1).normalize()), _m(l.unit_price), _m(l.amount), str(l.unit or ""), str(l.pack or ""))
        for l in snap.items
    )
    charges = sorted((l.kind, " ".join(sorted(canonical_tokens(l.label))), _m(l.amount)) for l in snap.charges)
    payload = {
        "o": snap.origin.lower().rstrip("/"), "c": snap.currency, "i": items, "ch": charges,
        "t": _m(snap.total), "a": snap.address_hash, "s": " ".join(normalize_text(snap.slot).split()), "r": snap.recurring,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


# --------------------------------------------------------------------------
# diff against intent
# --------------------------------------------------------------------------

def _host(o: str) -> str:
    o = (o or "").strip().lower()
    if not o:
        return ""
    if "//" not in o:
        o = "//" + o
    h = urlparse(o).hostname or ""
    return h[4:] if h.startswith("www.") else h


def origin_allowed(origin: str, allowed: Iterable[str]) -> bool:
    h = _host(origin)
    for a in allowed:
        ah = _host(a)
        if ah and (h == ah or h.endswith("." + ah)):
            return True
    return False


def _intent_items(intent) -> list:
    items = nget(intent, "items", None)
    if items is None:
        return []
    return list(items)


def _intent_money(v, default_cur: str) -> Optional[Money]:
    if v is None or v == "":
        return None
    if isinstance(v, Money):
        return v
    if isinstance(v, (int, float, Decimal)):
        return Money(Decimal(str(v)), default_cur)
    ms = find_money(str(v))
    if ms:
        return ms[0] if ms[0].currency else Money(ms[0].amount, default_cur)
    n = parse_number(str(v))
    return Money(n, default_cur) if n is not None else None


def _line_size(line: CartLine, dim: str) -> Optional[Quantity]:
    if line.unit is not None and line.unit.dim == dim:
        return line.unit
    for q in find_quantities(line.label):
        if q.dim == dim:
            return q
    return None


def _truthy_allow(intent, *names) -> bool:
    for n in names:
        v = nget(intent, n, None)
        if v:
            return True
    return False


def _match_items(queries: list[ProductQuery], lines: list[CartLine]):
    """Greedy assignment of intent items to cart lines. Returns (pairs, subs, missing, extra)."""
    cover = {}
    for qi, q in enumerate(queries):
        for li, l in enumerate(lines):
            lt = name_tokens(l.label)
            hit = q.tokens & lt
            c = len(hit) / len(q.tokens) if q.tokens else 0.0
            cover[(qi, li)] = (c, len(hit))
    pairs, used_q, used_l = [], set(), set()
    for (qi, li), (c, _) in sorted(cover.items(), key=lambda kv: (-kv[1][0], -kv[1][1])):
        if c >= 0.99 and qi not in used_q and li not in used_l:
            pairs.append((qi, li))
            used_q.add(qi)
            used_l.add(li)
    subs = []
    for (qi, li), (c, n) in sorted(cover.items(), key=lambda kv: (-kv[1][1], -kv[1][0])):
        if n >= 1 and qi not in used_q and li not in used_l:
            # share only a head noun / a generic token -> substitution, not the same product
            nonbrand = (queries[qi].tokens - queries[qi].brand_tokens) & name_tokens(lines[li].label)
            if nonbrand:
                subs.append((qi, li))
                used_q.add(qi)
                used_l.add(li)
    missing = [qi for qi in range(len(queries)) if qi not in used_q]
    extra = [li for li in range(len(lines)) if li not in used_l]
    return pairs, subs, missing, extra


def diff_cart(intent, snap: CartSnapshot, *, origin: str = "", rates: Optional[Mapping[str, Decimal]] = None) -> list[CartFinding]:
    """Typed findings between the frozen intent and what the page shows. Empty means clean."""
    f: list[CartFinding] = []
    add = lambda kind, sev, detail, nid="": f.append(CartFinding(kind, sev, _bound(detail, 160), nid))
    rates = rates or DEFAULT_RATES_TO_INR
    icur = str(nget(intent, "currency", "") or "")
    cap = _intent_money(nget(intent, "max_total", None) or None, icur or snap.currency)
    if not icur and cap is not None and cap.currency:
        icur = cap.currency

    # origin
    allowed = nget(intent, "allowed_origins", None) or nget(intent, "origins", None) or [x for x in (nget(intent, "merchant", ""), nget(intent, "origin", ""), nget(intent, "merchant_origin", "")) if x]
    if isinstance(allowed, str):
        allowed = [allowed]
    seen_origin = origin or snap.origin
    if allowed:
        if not seen_origin:
            add("origin_mismatch", "block", "page origin unknown")
        elif not origin_allowed(seen_origin, allowed):
            add("origin_mismatch", "block", f"cart is on {_host(seen_origin)}, not the requested merchant")

    # currency / locale
    if len(snap.currencies) > 1:
        add("currency_mismatch", "block", "cart mixes currencies: " + ",".join(snap.currencies))
    if icur and snap.currency and snap.currency != icur:
        conv = convert_money(snap.total, icur, rates) if snap.total else None
        if conv is None:
            add("currency_mismatch", "block", f"cart is in {snap.currency}, request in {icur}, no rate")
        else:
            add("currency_mismatch", "warn", f"cart in {snap.currency}; about {conv} at stored rate")

    # items
    queries = [build_query(it) for it in _intent_items(intent)]
    lines = list(snap.items)
    promoted: set[int] = set()
    for l in snap.charges:  # div-based carts: an unclassified priced row that names a wanted product is an item
        if l.kind == OTHER and l.amount is not None and l.amount.amount > 0 and any(q.tokens and len(q.tokens & name_tokens(l.label)) / len(q.tokens) >= 0.5 for q in queries):
            lines.append(replace(l, kind=ITEM, qty=l.qty if l.qty is not None else Decimal(1)))
            promoted.add(id(l))
    pairs, subs, missing, extra = _match_items(queries, lines)
    for qi, li in pairs:
        q, l = queries[qi], lines[li]
        if q.brand_tokens and not (q.brand_tokens & name_tokens(l.label)):
            add("substitution", "block", f"brand differs for '{q.name[:40]}': cart has '{l.label[:40]}'", l.nid)
        _check_pair(q, l, add)
    for qi, li in subs:
        add("substitution", "block", f"asked '{queries[qi].name[:40]}', cart has '{lines[li].label[:40]}'", lines[li].nid)
    for qi in missing:
        add("missing_item", "block", f"'{queries[qi].name[:50]}' not in cart")
    for li in extra:
        add("extra_item", "block", f"'{lines[li].label[:50]}' (x{(lines[li].qty or 1).normalize()}) was not requested", lines[li].nid)

    # charges
    fee_sum = ZERO
    for l in snap.charges:
        if id(l) in promoted:
            continue
        amt = l.amount.amount if l.amount is not None else None
        pos = amt is not None and amt > 0
        if l.kind == TIP and (pos or l.prechecked) and not _truthy_allow(intent, "allow_tip", "tip"):
            add("tip", "block", f"tip '{l.label[:30]}' {_m(l.amount)} not requested", l.nid)
        elif l.kind == DONATION and (pos or l.prechecked) and not _truthy_allow(intent, "allow_donation", "donation"):
            add("donation", "block", f"donation '{l.label[:30]}' {_m(l.amount)} not requested", l.nid)
        elif l.kind in (INSURANCE, ADDON) and (pos or l.prechecked) and not _truthy_allow(intent, "allow_addons", "allow_" + l.kind):
            add("prechecked_addon" if l.prechecked else "unexpected_fee", "block", f"{l.kind} '{l.label[:30]}' {_m(l.amount)} not requested", l.nid)
        elif l.kind == MARKETING and l.prechecked:
            add("prechecked_addon", "warn", f"marketing opt-in '{l.label[:30]}' is pre-ticked", l.nid)
        elif l.kind == COUPON:
            if not (nget(intent, "coupon", None) or _truthy_allow(intent, "allow_coupon")):
                add("coupon", "warn", f"coupon/discount '{l.label[:30]}' {_m(l.amount)} applied by page", l.nid)
        elif l.kind in (FEE, SHIPPING) and pos:
            fee_sum += amt
            if RX_NONSTANDARD_FEE.search(l.label) or not RX_STANDARD_FEE.search(l.label):
                add("unexpected_fee", "warn", f"fee '{l.label[:30]}' {_m(l.amount)}", l.nid)
        elif l.kind == OTHER and pos:
            add("unexpected_fee", "warn", f"unclassified charge '{l.label[:30]}' {_m(l.amount)}", l.nid)
    max_fees = _intent_money(nget(intent, "max_fees", None), icur or snap.currency)
    if max_fees is not None and fee_sum > max_fees.amount:
        add("unexpected_fee", "block", f"fees {fee_sum} exceed allowed {max_fees.amount}")

    # total
    if snap.total is None:
        add("total_unreadable", "block", "no grand total found")
    else:
        if cap is not None:
            tot = snap.total if (not snap.total.currency or not cap.currency or snap.total.currency == cap.currency) else convert_money(snap.total, cap.currency, rates)
            if tot is None:
                add("currency_mismatch", "block", f"cannot compare {snap.total.currency} total with {cap.currency} cap")
            elif tot.amount > cap.amount:
                add("total_over_cap", "block", f"total {tot} over cap {cap}")
        comp = _computed_total(snap)
        if comp is not None and abs(comp - snap.total.amount) > Decimal("1.00"):
            add("total_mismatch", "warn", f"lines add up to {comp}, page total {snap.total.amount}")
    f.extend(verify_pay_amount(snap))

    # address
    ia = nget(intent, "address_text", None) or nget(intent, "address", None) or nget(intent, "address_hash", None)
    if not ia:
        ctx = dict(nget(intent, "context", ()) or ())
        if ctx.get("pincode") or ctx.get("postal_code"):
            ia = {"pincode": ctx.get("pincode") or ctx.get("postal_code")}
    if ia:
        r = address_matches(ia, snap)
        if r is None:
            add("address_mismatch", "warn", "no delivery address visible to compare")
        elif r is False:
            add("address_mismatch", "block", f"address shown '{snap.address_text[:60]}' does not match the saved address")

    if snap.recurring and not _truthy_allow(intent, "allow_recurring", "recurring", "recurring_ok"):
        add("recurring", "block", "page shows a subscription / recurring charge")
    return f


def verify_pay_amount(snap: CartSnapshot) -> list[CartFinding]:
    """Pay button amount must equal the reviewed total (same currency, within 0.01)."""
    if snap.pay_amount is None or snap.total is None:
        return []
    a, b = snap.pay_amount, snap.total
    if (a.currency and b.currency and a.currency != b.currency) or abs(a.amount - b.amount) > CENT:
        return [CartFinding("pay_amount_mismatch", "block", _bound(f"pay button {_m(a)} differs from total {_m(b)}"), snap.pay_nid)]
    return []


def _computed_total(snap: CartSnapshot) -> Optional[Decimal]:
    """Items + charges as the page lists them. Tax may be inclusive, so take whichever of
    with-tax / without-tax lands nearer the page total."""
    items = [l for l in snap.items if l.amount is not None]
    if not items or snap.total is None:
        return None
    base = sum((l.amount.amount for l in items), ZERO)
    tax = ZERO
    for l in snap.charges:
        if l.amount is None or l.prechecked:
            continue
        if l.kind == TAX:
            tax += l.amount.amount
        else:
            base += l.amount.amount
    return min((base + tax, base), key=lambda v: abs(v - snap.total.amount))


def _check_pair(q: ProductQuery, l: CartLine, add) -> None:
    qty = l.qty if l.qty is not None else Decimal(1)
    want_total = None
    line_size = _line_size(l, q.size.dim) if q.size else None
    # unit / size
    totals_equal = False
    if q.size is not None:
        if line_size is None:
            add("unit_mismatch", "warn", f"unit of '{l.label[:40]}' not shown, wanted {q.size}", l.nid)
        elif not quantity_equal(line_size, q.size):
            want = q.size.base * q.count
            have = line_size.base * qty
            if abs(want - have) <= Decimal("0.0001") and line_size.dim == q.size.dim:
                totals_equal = True  # 2 x 500 g == 1 x 1 kg: same stuff, different packaging
                add("unit_mismatch", "info", f"{qty} x {line_size} equals {q.count} x {q.size}", l.nid)
            else:
                add("unit_mismatch", "block", f"wanted {q.size}, cart has {line_size} for '{l.label[:40]}'", l.nid)
    # pack
    if q.pack is not None:
        if l.pack is None:
            add("pack_mismatch", "warn", f"pack size of '{l.label[:40]}' not shown, wanted {q.pack}", l.nid)
        elif not pack_equal(l.pack, q.pack):
            add("pack_mismatch", "block", f"wanted pack {q.pack}, cart has {l.pack}", l.nid)
    elif l.pack is not None and l.pack.count > 1 and q.size is not None and not totals_equal:
        add("pack_mismatch", "warn", f"cart line is a {l.pack} pack", l.nid)
    # strength
    if q.strengths:
        if not l.strengths:
            add("strength_mismatch", "warn", f"strength of '{l.label[:40]}' not shown, wanted {', '.join(map(str, q.strengths))}", l.nid)
        elif not strengths_equal(l.strengths, q.strengths):
            add("strength_mismatch", "block", f"wanted {', '.join(map(str, q.strengths))}, cart has {', '.join(map(str, l.strengths))}", l.nid)
    # quantity
    if not totals_equal and qty != Decimal(q.count):
        add("quantity", "block", f"'{l.label[:40]}' qty {qty.normalize()} but {q.count} requested", l.nid)


diff = diff_cart


_SHARED_KIND = {SUBTOTAL: None, TOTAL: None, COUPON: "discount", MARKETING: "addon", OTHER: "fee"}


def to_shared(snap: CartSnapshot):
    """Project onto checkout.types.CartSnapshot (floats, flat lines) for the engine / confirm card."""
    from . import types as T

    lines = []
    for l in snap.lines:
        kind = _SHARED_KIND.get(l.kind, l.kind)
        if kind is None:
            continue
        lines.append(T.CartLine(
            name=l.label, qty=float(l.qty if l.qty is not None else 1), unit_price=float(l.unit_price.amount) if l.unit_price else 0.0,
            amount=float(l.amount.amount) if l.amount else 0.0, unit=str(l.unit or ""), pack=str(l.pack or ""), kind=kind, pre_checked=l.prechecked,
        ))
    return T.CartSnapshot(
        lines=tuple(lines), total=float(snap.total.amount) if snap.total else 0.0, currency=snap.currency,
        address_hash=snap.address_hash, slot=snap.slot, payment_hint="", recurring=snap.recurring, origin=snap.origin,
    )
