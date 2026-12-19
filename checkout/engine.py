"""Universal checkout engine: the facade that wires every part together (design sections 2 and 5).

    run_order(intent, driver, wallet, metrics, fallback=None, ...) -> EngineResult

One run is: observe (driver) -> classify (semantics) -> page kind + controls (steps/payctl) -> handoff detection
-> product / variant / cart (product-cart) -> Observation -> Machine.step (state machine + safety) -> Actions ->
wallet bridge (fill tickets, never values) -> driver.perform -> settle -> repeat.

It always ends in exactly one of:

* ``stop_confirm``  a confirmation card payload (no token in it); the run remembers the card id (single use);
* ``handoff``       a typed HandoffKind (OTP, CAPTCHA, 3-DS, UPI approval, passkey, ...), resumable;
* ``ask``           a typed question for the user (ambiguity, missing data, loop, form error, blocked cart);
* ``abort``         origin policy refusal (look-alike host, insecure origin) or repeated safety refusal;
* ``result``        the site shows an order result page.

The engine never clicks a final pay control by itself. The only path to that click is
``CheckoutRun.confirm_pay`` which needs the user's yes on the exact card (the wallet mints the pay token only against
a UI-sourced Confirmation), a wallet pay token bound to that cart hash that is consumed exactly once, and a fresh
page re-evaluation that still yields the same card.

Secrets: this module never receives a value. Wallet fills carry a ticket nonce; the extension (or the fixture
driver standing in for it) redeems the ticket and writes into the field itself. Page text reaches no model: the
classifier fallback receives FieldDescription only, and every string the engine hands to the machine for
injection screening is separate from anything model-bound.
"""
from __future__ import annotations

import hashlib
import importlib
import inspect
import itertools
import re
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from . import safety as S
from . import types as T
from .intent_ctx import IntentContext, Prefs
from .machine import (ConfirmReceipt, Candidate as MCandidate, Decision, Machine, Observation, Recurring, State)

__all__ = ["EngineResult", "PageAnalysis", "CheckoutRun", "run_order", "analyse", "parts_report", "get_run", "RUNS",
           "NullMetrics", "PartMissing", "public_card", "SpendBook", "SPEND_BOOK"]

# ============================================================================
# spend book: per-day / per-month totals accumulate across runs (the machine only sees a SpendLedger snapshot)


class SpendBook:
    """In-process record of confirmed pay clicks. ``ledger()`` feeds Machine.ledger so per-day and per-month limits bind."""

    def __init__(self, clock: Optional[Callable[[], float]] = None) -> None:
        self._clock = clock or time.time
        self._rows: list[tuple[float, Decimal]] = []
        self._recurring = Decimal(0)
        self._lock = threading.Lock()

    def record(self, total: Any, recurring_monthly: Any = 0) -> None:
        t = S.D(total, Decimal(0)) or Decimal(0)
        with self._lock:
            self._rows.append((self._clock(), max(t, Decimal(0))))
            self._recurring += max(S.D(recurring_monthly, Decimal(0)) or Decimal(0), Decimal(0))

    def ledger(self) -> "S.SpendLedger":
        import datetime as _dt
        now = _dt.datetime.fromtimestamp(self._clock())
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        month0 = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self._lock:
            today = sum((a for ts, a in self._rows if ts >= day0), Decimal(0))
            month = sum((a for ts, a in self._rows if ts >= month0), Decimal(0))
            rec = self._recurring
        return S.SpendLedger(today, month, rec)


SPEND_BOOK = SpendBook()


# ============================================================================
# late-bound parts (other parts of the engine are built in parallel; bind by documented module + probing)


class PartMissing(RuntimeError):
    pass


_PART_CACHE: dict[str, Any] = {}


def _mod(name: str) -> Any:
    if name in _PART_CACHE:
        return _PART_CACHE[name]
    try:
        m = importlib.import_module("checkout." + name)
    except ImportError:
        m = None
    _PART_CACHE[name] = m
    return m


def _pick(mod: Any, names: Sequence[str]) -> Optional[Callable]:
    if mod is None:
        return None
    for n in names:
        f = getattr(mod, n, None)
        if callable(f):
            return f
    return None


_SYN = {
    "graph": ("graph", "g", "form_graph", "fg"),
    "nodes": ("nodes",),
    "classified": ("classified", "fields", "cls", "items", "semantics"),
    "page": ("page", "guess", "page_guess", "page_kind", "kind"),
    "fallback": ("fallback", "model", "model_fallback"),
    "hints": ("hints", "hint"),
    "intent": ("intent",),
    "lang": ("lang",),
}


def _call(fn: Callable, **avail: Any) -> Any:
    """Call fn passing only what its signature names (with a few synonyms)."""
    sig = inspect.signature(fn)
    kw: dict[str, Any] = {}
    pos: list[Any] = []
    for name, p in sig.parameters.items():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        val = _MISSING
        for canon, syns in _SYN.items():
            if name in syns and canon in avail:
                val = avail[canon]
                break
        if val is _MISSING and name in avail:
            val = avail[name]
        if val is _MISSING:
            if p.default is p.empty:
                raise PartMissing(f"cannot satisfy parameter {name!r} of {getattr(fn, '__qualname__', fn)}")
            continue
        kw[name] = val
    return fn(**kw)


_MISSING = object()


def parts_report() -> dict:
    """Which parts bound and to what (used by nimbusd checkout.status and the corpus harness to report mismatches)."""
    rep: dict[str, Any] = {}
    for name in ("classify", "steps", "payctl", "model_fallback", "machine", "safety", "intent_ctx", "adapters",
                 "product", "variant", "cart", "units", "handoff", "wallet_bridge", "desktop", "metrics", "lexicon"):
        rep[name] = _mod(name) is not None
    rep["bound"] = {
        "classify": getattr(_classify_fn(), "__qualname__", None),
        "page": getattr(_page_fn(), "__qualname__", None),
        "controls": getattr(_controls_fn(), "__qualname__", None),
        "cart_extract": getattr(_cart_fn(), "__qualname__", None),
        "cart_verify": getattr(_cart_verify_fn(), "__qualname__", None),
    }
    return rep


def _classify_fn() -> Optional[Callable]:
    return _pick(_mod("classify"), ("classify_graph", "classify_nodes", "classify_all", "classify"))


def _page_fn() -> Optional[Callable]:
    return _pick(_mod("steps"), ("detect_page", "detect_page_kind", "guess_page", "detect", "page_kind", "classify_page"))


def _controls_fn() -> Optional[Callable]:
    fn = _pick(_mod("payctl"), ("find_controls", "detect_controls", "classify_controls", "controls_for", "find_pay_controls"))
    return fn or _pick(_mod("steps"), ("find_controls", "detect_controls", "controls_for"))


def _cart_fn() -> Optional[Callable]:
    return _pick(_mod("cart"), ("extract_cart", "read_cart", "cart_snapshot", "snapshot", "extract", "parse_cart"))


def _cart_verify_fn() -> Optional[Callable]:
    return _pick(_mod("cart"), ("verify_cart", "diff_cart", "compare_cart", "check_cart", "verify", "diff"))


# ============================================================================
# metrics


class NullMetrics:
    def record(self, event: str, **fields: Any) -> None:  # pragma: no cover - trivial
        pass


class _Tee:
    """Metrics sink that also keeps a bounded in-memory trace (names + non-secret fields only)."""

    def __init__(self, sink: Any) -> None:
        self.sink = sink or NullMetrics()
        self.events: list[tuple[str, dict]] = []

    def record(self, event: str, **fields: Any) -> None:
        safe = {k: v for k, v in fields.items() if isinstance(v, (str, int, float, bool, type(None))) and k not in ("value", "text", "token", "secret")}
        if len(self.events) < 400:
            self.events.append((event, safe))
        try:
            self.sink.record(event, **safe)
        except Exception:  # metrics must never break a run
            pass


# ============================================================================
# analysis


@dataclass(frozen=True)
class PageAnalysis:
    graph: T.FormGraph
    classified: tuple[T.Classified, ...]
    page: T.PageGuess
    controls: tuple[T.Control, ...]
    handoff: Optional[Any]  # handoff.HandoffSignal
    cart: Optional[T.CartSnapshot] = None
    findings: tuple[T.CartFinding, ...] = ()
    texts: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    pay_amount: Optional[float] = None
    recurring: Optional[Recurring] = None
    emi: bool = False
    graph_hash: str = ""
    injection_hits: tuple[str, ...] = ()

    @property
    def kind(self) -> str:
        return self.page.kind.value if hasattr(self.page.kind, "value") else str(self.page.kind)

    def control_for(self, kinds: Iterable[str]) -> Optional[T.Control]:
        ks = set(kinds)
        for c in self.controls:
            if c.kind in ks:
                return c
        return None


_BOUND_TEXT = 160
_MAX_TEXTS = 220
_ERR_CLASS = re.compile(r"error|invalid|alert|danger|warning|err-?msg|field-?error", re.I)
_REC_RE = re.compile(r"(per|/|a|every)\s*(month|year|week|mo\b|yr\b)|billed\s+(monthly|yearly|annually|weekly)|auto-?renew|until you cancel|renews? (every|on|automatically)|recurring|subscription", re.I)
_TRIAL_RE = re.compile(r"free trial|try (it )?free|first (month|week|\d+ days?) free|trial", re.I)
_PERIOD = (("year", re.compile(r"year|annual|yr", re.I)), ("week", re.compile(r"week", re.I)), ("month", re.compile(r"month|\bmo\b|monthly", re.I)))


def _bound(s: str, n: int = _BOUND_TEXT) -> str:
    return re.sub(r"\s+", " ", s or "").strip()[:n]


def _graph_texts(graph: T.FormGraph) -> tuple[str, ...]:
    """Every page string that could carry an injected instruction, bounded. For SCREENING only: nothing here is
    model-bound (the classifier fallback has its own schema guard)."""
    out: list[str] = []
    for n in graph.nodes:
        for s in (n.text, n.label, n.aria, n.title, n.nearby, n.placeholder):
            s = _bound(s)
            if s and s not in out:
                out.append(s)
        if len(out) >= _MAX_TEXTS:
            break
    return tuple(out)


def _graph_errors(graph: T.FormGraph) -> tuple[str, ...]:
    out = []
    for n in graph.nodes:
        if n.kind == "text" and n.visible and n.text and (n.role == "alert" or _ERR_CLASS.search(n.attr("class"))):
            if re.search(r"\d|invalid|error|not|unable|cannot|required|serviceab|unavailable", n.text, re.I):
                out.append(_bound(n.text))
    return tuple(out[:4])


def _money_of(text: str) -> Optional[float]:
    um = _mod("units")
    if um is None:
        return None
    try:
        ms = um.find_money(text)
    except Exception:
        return None
    if not ms:
        return None
    try:
        return float(ms[-1].amount)
    except Exception:
        return None


def _recurring_of(graph: T.FormGraph, total: Optional[float], pay_amount: Optional[float]) -> Optional[Recurring]:
    blob = " ".join(n.text for n in graph.nodes if n.kind in ("text", "total", "button") and n.visible)
    if not _REC_RE.search(blob):
        return None
    period = "month"
    m = _REC_RE.search(blob)
    seg = blob[max(0, m.start() - 20): m.end() + 20] if m else blob
    for name, rx in _PERIOD:
        if rx.search(seg):
            period = name
            break
    trial = bool(_TRIAL_RE.search(blob))
    price = total or pay_amount or 0.0
    if not price:
        for n in graph.nodes:
            if n.kind in ("text", "total", "button"):
                v = _money_of(n.text)
                if v:
                    price = v
                    break
    if not price and not trial:
        return None
    return Recurring(price=float(price or 0.0), period=period, free_trial=trial)


def _fallback_cart(graph: T.FormGraph, origin: str) -> Optional[T.CartSnapshot]:
    """Minimal deterministic cart reader used only when checkout/cart.py (part 4) is unavailable: finds the
    total and the item/fee lines from text nodes. Part 4's reader replaces it when present."""
    um = _mod("units")
    if um is None:
        return None
    total = None
    cur = ""
    lines: list[T.CartLine] = []
    texts = [n for n in graph.nodes if n.kind in ("text", "total") and n.visible and n.text]
    for n in texts:
        low = n.text.lower()
        if n.kind == "total" or re.search(r"\b(grand total|to pay|total payable|order total|amount payable|total)\b", low):
            ms = um.find_money(n.text)
            if ms:
                total = float(ms[-1].amount)
                cur = getattr(ms[-1], "currency", "") or cur
    # label/amount pairs: consecutive nodes "name", "amount"
    for i, n in enumerate(texts[:-1]):
        a = texts[i + 1]
        ma = um.find_money(a.text) if len(a.text) < 24 else []
        if not ma or um.find_money(n.text):
            continue
        name = n.text
        low = name.lower()
        if re.search(r"item total|grand total|to pay|total|subtotal|delivery|shipping", low) and not re.search(r"insurance|protect|donat|tip|convenience|handling", low):
            continue
        kind = "item"
        if re.search(r"fee|charge|convenience|handling|surge|platform", low):
            kind = "fee"
        if re.search(r"donat|charity|round[- ]?up", low):
            kind = "donation"
        if re.search(r"insur|protect", low):
            kind = "insurance"
        if re.search(r"\btip\b", low):
            kind = "tip"
        if re.search(r"discount|coupon|off\b", low):
            kind = "discount"
        lines.append(T.CartLine(name=name[:80], qty=1.0, unit_price=float(ma[-1].amount), amount=float(ma[-1].amount), kind=kind))
    # checked add-on checkboxes in the page are pre-ticked lines
    for n in graph.nodes:
        if n.kind == "choice" and n.checked and n.visible:
            label = n.label or n.text or n.nearby
            if re.search(r"insur|protect|donat|charity|gift|express|tip|add[- ]?on|warranty|subscribe", label, re.I):
                am = _money_of(label) or 0.0
                kind = "insurance" if re.search(r"insur|protect", label, re.I) else ("donation" if re.search(r"donat|charity", label, re.I) else "addon")
                if not any(l.name[:30] == label[:30] for l in lines):
                    lines.append(T.CartLine(name=label[:80], amount=am, kind=kind, pre_checked=True))
    if total is None and not lines:
        return None
    return T.CartSnapshot(lines=tuple(lines), total=float(total or 0.0), currency=cur or "", origin=origin)


_CART_KINDS = {"cart", "review", "payment_method", "payment_card", "payment_upi", "payment_redirect", "subscription_plan",
               "ticket_select", "bill_fetch", "slot", "shipping", "address"}
_LINE_KIND = {"item": "item", "shipping": "shipping", "fee": "fee", "tax": "tax", "discount": "discount", "coupon": "discount",
              "tip": "tip", "donation": "donation", "insurance": "insurance", "addon": "addon", "marketing": "addon", "other": "fee"}


def _f(m: Any) -> float:
    try:
        return float(m.amount) if m is not None else 0.0
    except Exception:
        return 0.0


def _to_types_cart(cs: Any, origin: str) -> Optional[T.CartSnapshot]:
    """Part 4's CartSnapshot (Money/Decimal) -> the machine's CartSnapshot (floats)."""
    if cs is None:
        return None
    lines = []
    for l in getattr(cs, "lines", ()):
        if l.kind in ("subtotal", "total"):
            continue
        lines.append(T.CartLine(name=str(l.label)[:80], qty=float(l.qty) if l.qty is not None else 1.0,
                                unit_price=_f(l.unit_price), amount=_f(l.amount), unit=str(l.unit or ""), pack=str(l.pack or ""),
                                kind=_LINE_KIND.get(l.kind, "fee"), pre_checked=bool(getattr(l, "prechecked", False))))
    total = _f(cs.total) if getattr(cs, "total", None) is not None else 0.0
    if not lines and not total:
        return None
    return T.CartSnapshot(lines=tuple(lines), total=total, currency=str(cs.currency or ""), address_hash=str(cs.address_hash or ""),
                          slot=str(cs.slot or ""), recurring=bool(cs.recurring), origin=origin)


def _read_cart(graph: T.FormGraph, page: Any, intent: Any) -> tuple:
    kind = page.kind.value if hasattr(page.kind, "value") else str(page.kind)
    if kind not in _CART_KINDS:
        return None, (), None
    cartfn = _cart_fn()
    if cartfn is None:
        return _fallback_cart(graph, graph.url_origin), (), None
    try:
        cs = _call(cartfn, graph=graph, nodes=graph.nodes, origin=graph.url_origin, intent=intent)
    except Exception:
        return _fallback_cart(graph, graph.url_origin), (), None
    cart = _to_types_cart(cs, graph.url_origin)
    findings: tuple = ()
    vfn = _cart_verify_fn()
    if vfn is not None and cs is not None and intent is not None and cart is not None:
        try:
            raw = _call(vfn, intent=intent, snap=cs, snapshot=cs, cart=cs, origin=graph.url_origin)
            findings = tuple(T.CartFinding(kind=f.kind, severity=f.severity, detail=f.detail) for f in (raw or ()))
        except Exception:
            findings = ()
    pay = _f(cs.pay_amount) if cs is not None and getattr(cs, "pay_amount", None) is not None else None
    return cart, findings, pay


# ============================================================================
# built-in page / control detectors: used only while checkout/steps.py and checkout/payctl.py are absent.
# They are deliberately plain (lexicon scores + classified semantics) and the real parts win when they exist.

_HANDOFF_PAGE = {
    "OTP": T.PageKind.handoff_otp, "CAPTCHA": T.PageKind.handoff_captcha, "THREEDS_OTP": T.PageKind.handoff_3ds,
    "THREEDS_APP": T.PageKind.handoff_3ds, "UPI_APPROVAL": T.PageKind.handoff_upi, "UPI_QR": T.PageKind.handoff_upi,
    "PASSKEY": T.PageKind.handoff_passkey, "SOCIAL_LOGIN": T.PageKind.handoff_social,
    "MAGIC_LINK": T.PageKind.handoff_magic_link, "BANK_PAGE": T.PageKind.handoff_bank, "NETBANKING": T.PageKind.handoff_bank,
}


def _sems(classified: Iterable[Any]) -> list[str]:
    return [c.semantic.name for c in classified]


def _basic_page(graph: T.FormGraph, classified: tuple, sig: Any = None) -> T.PageGuess:
    from . import lexicon as LX
    K = T.PageKind
    if sig is not None and sig.kind.value in _HANDOFF_PAGE:
        return T.PageGuess(_HANDOFF_PAGE[sig.kind.value], 0.8, ("handoff:" + sig.kind.value,), handoff=sig.kind)
    sems = _sems(c for c in classified if c.node.visible)
    has = lambda *p: any(x.startswith(p) for x in sems)  # noqa: E731
    text = " ".join(filter(None, [graph.title] + [n.text for n in graph.nodes if n.kind in ("heading", "text", "total")]))
    pm = {m.key for m in LX.match_page(text)}
    btns = [LX.button_scores(n.text or n.label or n.aria) for n in graph.nodes if n.kind == "button" and n.visible]
    pay_btn = any(b.get("pay", 0) >= 0.9 for b in btns)
    path_toks = set(LX.tokenize(graph.url_path.replace("/", " ")))
    url_kinds = {k for k, toks in LX.URL_TOKEN_KINDS.items() if path_toks & set(toks)}
    if "result" in pm and not pay_btn:
        return T.PageGuess(K.result, 0.7, ("text:result",))
    if has("pay.card.number", "pay.card.cvv", "pay.card.expiry"):
        return T.PageGuess(K.payment_card, 0.8, ("sem:card",))
    if has("pay.upi.vpa") and not has("pay.method"):
        return T.PageGuess(K.payment_upi, 0.7, ("sem:upi",))
    if has("auth.password"):
        return T.PageGuess(K.login_password if not has("auth.identifier", "auth.username") else K.login_identifier, 0.75, ("sem:password",))
    if has("auth.otp"):
        return T.PageGuess(K.login_otp, 0.7, ("sem:otp",))
    if has("auth.identifier", "auth.username"):
        return T.PageGuess(K.login_identifier, 0.7, ("sem:identifier",))
    if pay_btn or "review_words" in pm or "review" in url_kinds:
        return T.PageGuess(K.review, 0.65, ("btn:pay" if pay_btn else "text:review",))
    if has("pay.method", "pay.bank") or "payment_words" in pm or "payment" in url_kinds:
        return T.PageGuess(K.payment_method, 0.6, ("sem:method",))
    if has("addr.") or "address_words" in pm:
        return T.PageGuess(K.address, 0.65, ("sem:addr",))
    if has("slot.choice") or "slot_words" in pm:
        return T.PageGuess(K.slot, 0.55, ("sem:slot",))
    if has("shipping.option") or "shipping_words" in pm:
        return T.PageGuess(K.shipping, 0.5, ("sem:shipping",))
    if has("plan.choice") or "subscription_words" in pm:
        return T.PageGuess(K.subscription_plan, 0.5, ("sem:plan",))
    if has("bill."):
        return T.PageGuess(K.bill_fetch, 0.55, ("sem:bill",))
    if has("pax.", "travel.") or "ticket_words" in pm:
        return T.PageGuess(K.ticket_select, 0.5, ("sem:pax",))
    if "cart_words" in pm or "cart" in url_kinds:
        return T.PageGuess(K.cart, 0.55, ("text:cart",))
    if has("variant."):
        return T.PageGuess(K.variant, 0.5, ("sem:variant",))
    if has("search.query") and not any(n.kind == "total" for n in graph.nodes):
        return T.PageGuess(K.search, 0.45, ("sem:search",))
    if "product_words" in pm or "product" in url_kinds:
        return T.PageGuess(K.product, 0.45, ("text:product",))
    if "location_words" in pm:
        return T.PageGuess(K.location_gate, 0.45, ("text:location",))
    return T.PageGuess(K.unknown, 0.1)


_AVOID_MAP = {"skip_cart": "skip_cart", "destructive": "destructive", "account_creation": "account_creation",
              "backward": "backward", "promo_apply": "promo_apply", "upsell": "upsell", "marketing_optin": "marketing_optin"}


def _basic_controls(graph: T.FormGraph, classified: tuple, page: T.PageGuess) -> tuple[T.Control, ...]:
    from . import lexicon as LX
    out: list[T.Control] = []
    review_like = page.kind in (T.PageKind.review, T.PageKind.payment_card, T.PageKind.payment_method, T.PageKind.payment_upi,
                                T.PageKind.payment_redirect, T.PageKind.cart)
    for n in graph.nodes:
        if n.kind not in ("button", "link") or not n.visible or n.disabled:
            continue
        label = (n.text or n.label or n.aria or n.title or "").strip()
        if not label:
            continue
        sc = LX.button_scores(label)
        if not sc:
            continue
        ev = tuple(f"{k}:{v}" for k, v in sorted(sc.items()))
        for k, avoid in _AVOID_MAP.items():
            if sc.get(k, 0) >= 0.8:
                out.append(T.Control(n.nid, "avoid", avoid, label[:60], sc[k], ev))
                break
        else:
            if sc.get("handoff_social", 0) >= 0.8 or sc.get("handoff_passkey", 0) >= 0.8 or sc.get("handoff_magic", 0) >= 0.8:
                out.append(T.Control(n.nid, "handoff", "", label[:60], 0.8, ev))
            elif sc.get("pay", 0) >= 0.9 and review_like and n.kind == "button":
                out.append(T.Control(n.nid, "final_pay", "", label[:60], sc["pay"], ev))
            elif sc.get("dispatch", 0) >= 0.9:
                out.append(T.Control(n.nid, "dispatch", "", label[:60], sc["dispatch"], ev))
            elif sc.get("advance", 0) >= 0.7 or sc.get("pay", 0) >= 0.9:
                out.append(T.Control(n.nid, "advance", "", label[:60], max(sc.get("advance", 0), sc.get("pay", 0) * 0.6), ev))
    return tuple(out)


def analyse(graph: T.FormGraph, *, intent: Any = None, hints: Any = None, fallback: Any = None, metrics: Any = None,
            ctx: Optional[IntentContext] = None) -> PageAnalysis:
    """Everything the engine can know about one page without acting. Pure (no driver, no wallet)."""
    cfn, pfn, kfn = _classify_fn(), _page_fn(), _controls_fn()
    if cfn is None:
        raise PartMissing("checkout.classify is not available: " + str(parts_report()["bound"]))
    lang = graph.lang or ""
    res = _call(cfn, graph=graph, nodes=graph.nodes, lang=lang, intent=intent)  # site Hints never reach the classifier
    classified = tuple(getattr(res, "classified", res))
    hm = _mod("handoff")
    sig = None
    if hm is not None:
        try:
            sig = hm.primary_handoff(graph)
        except Exception:
            sig = None
    if pfn is not None:
        page = _call(pfn, graph=graph, classified=classified, hints=hints, lang=lang, intent=intent)
        if isinstance(page, (tuple, list)):
            page = page[0]
        if isinstance(page, T.PageKind):
            page = T.PageGuess(kind=page, confidence=0.5)
    else:
        page = _basic_page(graph, classified, sig)
    controls: tuple[T.Control, ...] = ()
    if kfn is not None:
        c = _call(kfn, graph=graph, classified=classified, page=page, hints=hints, lang=lang, intent=intent)
        c = getattr(c, "controls", c)
        controls = tuple(c or ())
    else:
        controls = _basic_controls(graph, classified, page)
    texts = _graph_texts(graph)
    hits: list[str] = []
    for t in texts:
        r = S.screen_text(t)
        if r.flagged:
            hits.extend(r.hits)
    cart, findings, cart_pay = _read_cart(graph, page, intent)
    final = next((c for c in controls if c.kind in ("final_pay", "dispatch")), None)
    pay_amount = _money_of(final.label) if final is not None else cart_pay
    gh = hashlib.sha256((hm.page_fingerprint(graph) if hm is not None else graph.url_path).encode()).hexdigest()[:16]
    rec = _recurring_of(graph, cart.total if cart else None, pay_amount) if page.kind in (
        T.PageKind.review, T.PageKind.payment_method, T.PageKind.payment_card, T.PageKind.subscription_plan,
        T.PageKind.payment_upi) else None
    emi = any(n.selected and re.search(r"\bemi\b", n.text or n.label or "", re.I) for n in graph.nodes)
    return PageAnalysis(graph=graph, classified=classified, page=page, controls=controls, handoff=sig, cart=cart,
                        findings=findings, texts=texts, errors=_graph_errors(graph), pay_amount=pay_amount,
                        recurring=rec, emi=emi, graph_hash=gh, injection_hits=tuple(dict.fromkeys(hits)))


# ============================================================================
# results and cards


def public_card(card: Any) -> dict:
    """JSON-safe card for the UI: strings and numbers only, no token, no page body."""
    if card is None:
        return {}
    return {"origin": card.origin, "host": S.host_of(card.origin), "total": card.total, "currency": card.currency,
            "pay_label": card.pay_label, "card_id": card.cart_hash, "lines": list(card.lines), "fees": list(card.fees),
            "recurring": card.recurring, "extra_confirms": list(card.extra_confirms), "warnings": list(card.warnings),
            "blockers": list(card.blockers), "terms_pending": card.terms_pending, "dispatch": card.dispatch,
            "blocked": card.blocked, "summary": card.summary()}


@dataclass(frozen=True)
class EngineResult:
    kind: str  # stop_confirm | handoff | ask | abort | result
    reason: str = ""
    handoff: str = ""  # HandoffKind value, or ASK_USER / ABORT
    card: Optional[dict] = None
    question: str = ""
    options: tuple = ()
    missing: tuple = ()
    steps: int = 0
    run_id: str = ""
    state: str = ""
    flags: tuple = ()
    page_kind: str = ""
    trace: tuple = ()
    pay_clicked: bool = False

    def to_public(self) -> dict:
        d = {"kind": self.kind, "reason": self.reason, "handoff": self.handoff, "card": self.card,
             "question": self.question, "options": list(self.options), "missing": list(self.missing),
             "steps": self.steps, "run_id": self.run_id, "state": self.state, "flags": list(self.flags),
             "page_kind": self.page_kind, "pay_clicked": self.pay_clicked}
        return d


# ============================================================================
# the run


RUNS: "OrderedDict[str, CheckoutRun]" = OrderedDict()
_RUNS_LOCK = threading.Lock()
_MAX_RUNS = 12


def get_run(run_id: str) -> Optional["CheckoutRun"]:
    with _RUNS_LOCK:
        return RUNS.get(run_id)


def _register(run: "CheckoutRun") -> None:
    with _RUNS_LOCK:
        RUNS[run.run_id] = run
        while len(RUNS) > _MAX_RUNS:
            RUNS.popitem(last=False)


class CheckoutRun:
    def __init__(self, intent: Any, driver: Any, wallet: Any, metrics: Any = None, fallback: Any = None, *,
                 ctx: Optional[IntentContext] = None, prefs: Optional[Prefs] = None, limits: Optional[S.SpendLimits] = None,
                 ledger: Optional[S.SpendLedger] = None, wallet_handles: Optional[Mapping[str, str]] = None,
                 hints_loader: Any = None, known_origins: Iterable[str] = (), capture: Any = None,
                 clock: Any = None, tab: str = "", max_steps: int = 60, rates: Optional[Mapping[str, Decimal]] = None,
                 run_id: str = "", spend_book: Optional["SpendBook"] = None) -> None:
        self.spend_book = spend_book
        if spend_book is not None and ledger is None:
            ledger = spend_book.ledger()
        self.intent = intent if intent is not None else T.OrderIntent()
        self.driver = driver
        self.wallet = wallet
        self.metrics = _Tee(metrics)
        self.fallback = fallback
        self.capture = capture
        self.clock = clock
        self.tab = tab
        self.max_steps = max_steps
        self.run_id = run_id or uuid.uuid4().hex[:12]
        self.ctx = ctx if ctx is not None else IntentContext.from_intent(self.intent)
        handles = dict(wallet_handles or {})
        if not handles and wallet is not None:
            handles = _handles_from_wallet(wallet)
        self.machine = Machine(self.intent, ctx=self.ctx, prefs=prefs, limits=limits, ledger=ledger, wallet_handles=handles,
                               hints_loader=hints_loader, known_origins=known_origins, rates=rates)
        self.steps = 0
        self.trace: list[str] = []
        self._cards: dict[str, tuple[float, str]] = {}  # card hash -> (total, origin) of cards this run showed; popped on first confirm
        self._last: Optional[PageAnalysis] = None
        self._last_result: Optional[EngineResult] = None
        self._items_done: set[str] = set()
        self._added_pending: Optional[str] = None
        self._paid = False
        self._refused: Optional[T.Action] = None
        self._pay_clicks = 0
        self._lock = threading.RLock()
        self._cancelled = False
        _register(self)

    # ------------------------------------------------------------------ public
    def run(self) -> EngineResult:
        with self._lock:
            self.metrics.record("run_start", run=self.run_id, kind=getattr(self.intent, "kind", "order"))
            return self._loop()

    def resume(self) -> EngineResult:
        """After a handoff or an ask: the user did their part (or answered); look again and continue."""
        with self._lock:
            if self._cancelled:
                return self._finish("abort", reason="cancelled", handoff="ABORT")
            if self.capture is not None:
                _try(self.capture.resume_capture)
                _try(self.capture.set_screenshots_disabled, False)
            self.metrics.record("resume", run=self.run_id)
            return self._loop()

    def cancel(self) -> EngineResult:
        with self._lock:
            self._cancelled = True
            self._cards.clear()
            if self.capture is not None:
                _try(self.capture.resume_capture)
                _try(self.capture.set_screenshots_disabled, False)
            return self._finish("abort", reason="cancelled", handoff="ABORT")

    def approve_origin(self, origin: str) -> None:
        self.machine.approve_origin(origin)

    def answer(self, **slots: str) -> None:
        """User answered a 'missing details' ask: put non-secret slots into the intent context."""
        for k, v in slots.items():
            v = str(v)
            if k in ("pincode", "city", "state", "country", "flat", "tower", "society", "street", "landmark", "area",
                     "name", "email", "phone", "first_name", "last_name"):
                self.ctx.slots[k] = v[:120]

    def confirm_pay(self, card_id: str, user_confirmed: bool = True, acknowledged: Iterable[str] = (),
                    terms_accepted: bool = False, confirmation: Any = None) -> EngineResult:
        """The ONLY path to a pay click. Needs: a card this run issued (single use), the user's yes on that exact card
        (``confirmation`` is the wallet's UI-sourced Confirmation), a wallet pay token bound to the cart hash that the
        wallet consumes exactly once, and a fresh page evaluation that still produces the same card."""
        with self._lock:
            card = self._cards.pop(card_id, None)  # single use at the engine level, before anything else can fail
            if card is None or self._paid:
                self.metrics.record("pay_refused", run=self.run_id, reason="no_card")
                return self._finish("ask", reason="no valid card to confirm (already used, expired or never shown)",
                                    handoff="ASK_USER", question="This confirmation can no longer be used. Start the order again?")
            total, origin = card
            if not user_confirmed:
                self.metrics.record("pay_refused", run=self.run_id, reason="not_confirmed")
                return self._finish("ask", reason="user did not confirm", handoff="ASK_USER", question="Not paying. Anything else?")
            try:
                if confirmation is not None:
                    token = self.wallet.mint_pay_token(card_id, total, origin, self.tab, "", confirmation=confirmation)
                else:
                    token = self.wallet.mint_pay_token(card_id, total, origin, self.tab, "")
            except Exception as e:  # WalletRefusal etc.: no token, no click
                self.metrics.record("pay_refused", run=self.run_id, reason="mint:" + type(e).__name__)
                return self._finish("ask", reason="wallet refused to mint a pay token: " + str(e)[:80], handoff="ASK_USER",
                                    question="The wallet did not approve this payment. Confirm again from the card?")
            if self.spend_book is not None:
                self.machine.ledger = self.spend_book.ledger()  # a parallel run may have spent the day's budget since the card was shown
            graph = self.driver.observe()
            an = self._analyse(graph)
            obs = self._observation(an)
            receipt = ConfirmReceipt(card_hash=card_id, pay_token=token, user_confirmed=True,
                                     acknowledged=frozenset(acknowledged), terms_accepted=terms_accepted)
            dec = self.machine.confirm(receipt, obs)
            clicks = [a for a in dec.actions if a.op == "click" and a.role == "final_pay"]
            if not clicks or dec.status != "continue":
                self.metrics.record("pay_refused", run=self.run_id, reason=dec.reason[:60])
                return self._from_decision(dec, an)
            try:
                ok = bool(self.wallet.consume_pay_token(token, card_id, total, origin, self.tab, ""))
            except TypeError:
                ok = bool(self.wallet.consume_pay_token(token, card_id, total, origin))
            except Exception:
                ok = False
            if not ok:
                self.metrics.record("pay_refused", run=self.run_id, reason="wallet_token")
                return self._finish("ask", reason="wallet refused the pay token", handoff="ASK_USER",
                                    question="The wallet did not accept this payment approval. Confirm again?")
            self._paid = True
            if self.spend_book is not None:
                self.spend_book.record(total)
            _try(getattr(self.driver, "set_pay_context", lambda *a: None), card_id, total)
            self.metrics.record("pay_clicked", run=self.run_id)
            for a in dec.actions:
                if a.op == "click" and a.role == "final_pay":
                    self._pay_clicks += 1
                if not self._perform(a, graph):
                    return self._finish("abort", reason="origin refused a fill during payment", handoff="ABORT")
            _try(self.driver.settle)
            res = self._loop()
            return replace(res, pay_clicked=True)

    # ------------------------------------------------------------------ loop
    def _loop(self, first_pay: bool = False) -> EngineResult:
        for _ in range(self.max_steps):
            if self.spend_book is not None:
                self.machine.ledger = self.spend_book.ledger()  # other runs may have paid since this one started
            if self._cancelled:
                return self._finish("abort", reason="cancelled", handoff="ABORT")
            graph = self.driver.observe()
            an = self._analyse(graph)
            self._last = an
            ask = self._pre_ask(an)
            if ask is not None:
                return ask
            obs = self._observation(an)
            dec = self.machine.step(obs)
            self.steps += 1
            self._note(dec, an)
            st = dec.status
            if st == "continue":
                refused = False
                for a in dec.actions:
                    if not self._perform(a, graph, an):
                        refused = True
                        break
                if refused and self._refused is not None and (self._refused.role.startswith("cc-") or self._refused.handle.startswith("card:")):
                    # the wallet only fills card fields inside a payment provider's frame. On any other page the user types
                    # the card themselves (secure input), the wallet never types it into a page that might be a skimmer.
                    return self._finish("handoff", reason="card fields are not inside a payment provider frame; enter the card yourself",
                                        handoff="ASK_USER", question="This page asks for card details outside a payment provider frame, so Nimbus will not type them. Enter the card yourself, then say continue.",
                                        flags=dec.flags, an=an)
                if refused:
                    return self._finish("abort", reason="a wallet fill was refused on this origin", handoff="ABORT",
                                        flags=dec.flags, an=an)
                if dec.settles or any(a.op == "wait" for a in dec.actions):
                    _try(self.driver.settle)
                if first_pay:
                    first_pay = False
                continue
            return self._from_decision(dec, an)
        return self._finish("ask", reason="max_steps", handoff="ASK_USER", question="This is taking too many steps. Please take over.")

    def _from_decision(self, dec: Decision, an: Optional[PageAnalysis]) -> EngineResult:
        if dec.status == "confirm" and self._paid:
            # the pay click already went out and the page still shows a pay step: never offer a second card for the
            # same order; a paid order that did not move on is for the user to look at.
            return self._finish("result", reason="payment submitted; the site has not shown a confirmation yet", an=an)
        if dec.status == "confirm":
            card = dec.card
            for a in dec.actions:
                if a.op == "stop_confirm":
                    _try(self.driver.perform, a)
            if card is not None and not card.blocked:
                self._remember_card(card)
            return self._finish("stop_confirm", reason=dec.reason, card=public_card(card), flags=dec.flags, an=an,
                                handoff="")
        if dec.status == "handoff":
            hk = dec.handoff or next((a.role for a in dec.actions if a.op == "handoff"), "ASK_USER")
            if self.capture is not None and hk in ("OTP", "THREEDS_OTP", "THREEDS_APP", "CVV", "UPI_APPROVAL", "UPI_QR",
                                                    "PASSKEY", "SOCIAL_LOGIN", "BANK_PAGE", "NETBANKING"):
                _try(self.capture.pause_capture)
                _try(self.capture.set_screenshots_disabled, True)
            for a in dec.actions:
                if a.op == "handoff":
                    _try(self.driver.perform, a)
            return self._finish("handoff", reason=dec.reason, handoff=hk, flags=dec.flags, an=an)
        if dec.status == "ask":
            return self._finish("ask", reason=dec.reason, handoff="ASK_USER", question=dec.question, missing=dec.missing,
                                flags=dec.flags, an=an)
        if dec.status == "abort":
            return self._finish("abort", reason=dec.reason, handoff="ABORT", flags=dec.flags, an=an)
        return self._finish("result", reason=dec.reason, flags=dec.flags, an=an)

    def _finish(self, kind: str, *, reason: str = "", handoff: str = "", card: Optional[dict] = None, question: str = "",
                options: tuple = (), missing: tuple = (), flags: tuple = (), an: Optional[PageAnalysis] = None) -> EngineResult:
        an = an or self._last
        res = EngineResult(kind=kind, reason=str(reason)[:200], handoff=handoff, card=card, question=question[:300],
                           options=tuple(options), missing=tuple(missing), steps=self.steps, run_id=self.run_id,
                           state=self.machine.state.value, flags=tuple(flags), page_kind=an.kind if an else "",
                           trace=tuple(self.trace[-30:]), pay_clicked=self._pay_clicks > 0)
        self._last_result = res
        self.metrics.record("run_end", run=self.run_id, kind=kind, handoff=handoff, steps=self.steps, reason=str(reason)[:60])
        return res

    # ------------------------------------------------------------------ pieces
    def _analyse(self, graph: T.FormGraph) -> PageAnalysis:
        an = analyse(graph, intent=self.intent, hints=getattr(self.machine, "hints", None), fallback=self.fallback,
                     metrics=self.metrics, ctx=self.ctx)
        self.metrics.record("page", run=self.run_id, kind=an.kind, conf=round(an.page.confidence, 2),
                            nodes=len(graph.nodes), fields=len(an.classified),
                            unknown=sum(1 for c in an.classified if c.semantic.name in ("unknown", "")),
                            fallback=sum(1 for c in an.classified if c.source == "model"),
                            injection=len(an.injection_hits))
        return an

    def _pre_ask(self, an: PageAnalysis) -> Optional[EngineResult]:
        """Product and variant selection happen before the machine: they decide candidates or ask the user."""
        return None

    def _observation(self, an: PageAnalysis) -> Observation:
        cands, ask = self._candidates(an)
        h = an.handoff.kind if an.handoff is not None else None
        bank = h is not None and getattr(h, "name", "") in ("BANK_PAGE", "NETBANKING")
        self._pending_ask = ask
        return Observation(kind=an.page.kind, origin=an.graph.url_origin, graph_hash=an.graph_hash,
                           classified=an.classified, controls=an.controls, candidates=tuple(cands), cart=an.cart,
                           findings=an.findings, texts=an.texts, handoff=h, bank_page=bank, pay_amount=an.pay_amount,
                           emi=an.emi, recurring=an.recurring, errors=an.errors)

    def _candidates(self, an: PageAnalysis) -> tuple[list[MCandidate], Optional[Any]]:
        """Machine candidates from product search results, variant tiles, slots, payment methods and plans."""
        out: list[MCandidate] = []
        kind = an.kind
        nodes = an.graph.nodes
        pm = _mod("product")
        vm = _mod("variant")
        items = tuple(getattr(self.intent, "items", ()) or ())
        item = next((i for i in items if i.name not in self._items_done), None)
        if kind in ("search", "product") and item is not None and pm is not None:
            try:
                choice = pm.find_product(item, nodes)
            except Exception:
                choice = None
            if choice is not None and choice.status == "chosen" and choice.chosen is not None:
                c = choice.chosen
                nid = c.add_nid or c.nid
                out.append(MCandidate(nid=nid, label=c.title, kind="result", score=1.0, group="product"))
                self._added_pending = item.name
            elif choice is not None and choice.ask is not None:
                # the machine cannot express product ambiguity; surface the typed question as candidates with equal scores
                for o in choice.ask.options[:4]:
                    out.append(MCandidate(nid=o.nid, label=o.label, kind="result", score=0.5, group="product"))
        if kind in ("variant", "product") and item is not None and vm is not None:
            try:
                groups = vm.find_option_groups(nodes)
                wanted = {k: v for k, v in (("size", getattr(item, "size", "")), ("colour", getattr(item, "color", "")),
                                            ("strength", getattr(item, "strength", "")), ("weight", getattr(item, "pack_size", ""))) if v}
                for k, v in getattr(item, "options", ()) or ():
                    wanted[k] = v
                if groups:
                    plan = vm.choose_variants(groups, wanted)
                    if plan.status == "ready":
                        for st in plan.steps:
                            if not st.already_selected:
                                out.append(MCandidate(nid=st.option_nid, label=st.option_label, kind="variant", score=1.0,
                                                      group=st.dimension))
                    elif plan.ask is not None:
                        for o in plan.ask.options[:6]:
                            out.append(MCandidate(nid=o.nid, label=o.label, kind="variant", score=0.3, group=plan.ask.reason))
            except Exception:
                pass
        # slots, shipping options, payment methods and stored instruments: choice nodes classified by part 1
        for c in an.classified:
            n, s = c.node, c.semantic
            if not n.visible or n.kind not in ("choice", "field"):
                continue
            nm = s.name
            if nm in ("delivery.slot", "delivery.option", "shipping.option"):
                out.append(MCandidate(nid=n.nid, label=_bound(n.label or n.text or n.nearby, 60), kind="slot",
                                      selected=n.checked or n.selected, enabled=not n.disabled, price=_money_of(n.label or n.text or "")))
            elif nm in ("pay.method", "payment.method"):
                out.append(MCandidate(nid=n.nid, label=_bound(n.label or n.text or n.nearby, 60), kind="method",
                                      selected=n.checked or n.selected, enabled=not n.disabled))
            elif nm in ("pay.saved", "payment.saved"):
                out.append(MCandidate(nid=n.nid, label=_bound(n.label or n.text or n.nearby, 60), kind="stored",
                                      selected=n.checked or n.selected, enabled=not n.disabled))
            elif nm in ("subscription.plan",):
                out.append(MCandidate(nid=n.nid, label=_bound(n.label or n.text or n.nearby, 60), kind="plan",
                                      selected=n.checked or n.selected, enabled=not n.disabled))
        return out, None

    # ------------------------------------------------------------------ performing actions
    def _perform(self, a: T.Action, graph: T.FormGraph, an: Optional[PageAnalysis] = None) -> bool:
        """Translate one machine Action into driver calls. Returns False when a fill was refused."""
        op = a.op
        if op == "fill_wallet":
            node = graph.node(a.nid)
            self._refused = a
            if node is None:
                return False
            fo = node.frame_origin or graph.url_origin
            verdict = self.machine.policy.classify(fo)
            if not verdict.fill_ok:
                self.metrics.record("fill_refused", run=self.run_id, role=a.role, why="frame_" + verdict.kind)
                _audit(self.wallet, {"event": "fill_refused", "role": a.role, "origin": graph.url_origin, "frame_origin": fo, "why": verdict.kind})
                return False
            try:
                allowed = self.wallet.authorise_origin(a.handle, graph.url_origin, node.frame_origin or "")
            except Exception:
                allowed = False
            if not allowed:
                self.metrics.record("fill_refused", run=self.run_id, role=a.role, why="wallet_origin")
                _audit(self.wallet, {"event": "fill_refused", "role": a.role, "origin": graph.url_origin, "frame_origin": fo, "why": "wallet_origin"})
                return False
            try:
                t = self.wallet.request_fill(a.handle, a.role, T.FieldRef(nid=a.nid, frame_path=node.frame_path, frame_origin=node.frame_origin))
            except Exception:
                t = None
            if t is None or not getattr(t, "ok", False):
                self.metrics.record("fill_refused", run=self.run_id, role=a.role, why="ticket")
                return False
            try:
                self.driver.perform(T.Action("fill_wallet", nid=a.nid, role=a.role, handle=a.handle, text=t.nonce))
            except Exception:
                self.metrics.record("fill_refused", run=self.run_id, role=a.role, why="driver")
                self._refused = a
                return False
            _audit(self.wallet, {"event": "fill", "role": a.role, "handle": a.handle, "origin": graph.url_origin, "frame_origin": fo})
            self.metrics.record("action", run=self.run_id, op="fill_wallet", role=a.role)
            self.trace.append(f"fill_wallet:{a.role}")
            self._refused = None
            return True
        if op == "click" and a.role == "final_pay":
            self.driver.perform(a)
            self.trace.append("click:final_pay")
            return True
        if op in ("fill_intent", "click", "choose", "wait", "scroll_into_view"):
            self.driver.perform(a)
            self.metrics.record("action", run=self.run_id, op=op, role=a.role)
            self.trace.append(f"{op}:{a.role or a.nid}"[:60])
            return True
        if op in ("stop_confirm", "handoff"):
            return True
        return True

    def _note(self, dec: Decision, an: PageAnalysis) -> None:
        self.metrics.record("step", run=self.run_id, state=dec.state.value, status=dec.status, kind=an.kind,
                            n_actions=len(dec.actions), flags=len(dec.flags))
        for f in dec.flags:
            if f.startswith("injection:"):
                self.metrics.record("injection_flag", run=self.run_id, hits=f[10:60])
        if dec.status == "handoff":
            self.metrics.record("handoff", run=self.run_id, kind=dec.handoff)
        if dec.status in ("ask", "abort"):
            self.metrics.record("refusal", run=self.run_id, why=dec.reason[:60])
        if self._added_pending and any(a.op == "choose" and a.nid for a in dec.actions):
            self._items_done.add(self._added_pending)
            self._added_pending = None

    def _remember_card(self, card: Any) -> None:
        try:
            total = float(Decimal(str(card.total)))
        except Exception:
            total = 0.0
        self._cards[card.cart_hash] = (total, card.origin)
        self.metrics.record("card", run=self.run_id, blocked=bool(card.blocked), lines=len(card.lines), fees=len(card.fees))

    def card_terms(self, card_id: str) -> Optional[tuple]:
        """(total, origin) of a confirmation card this run showed and has not used yet, for building the user's Confirmation."""
        v = self._cards.get(card_id)
        return (v[0], v[1]) if v else None

    # test hooks
    def has_card(self, card_id: str) -> bool:
        return card_id in self._cards


# ============================================================================
# public entry point


def run_order(intent: Any, driver: Any, wallet: Any, metrics: Any = None, fallback: Any = None, **kw: Any) -> EngineResult:
    """Run one order to its first terminal state and return it. Keep ``get_run(result.run_id)`` to resume, answer or
    confirm. The result is a stop_confirm card, a typed handoff, a typed ask or an abort; never a pay click."""
    run = CheckoutRun(intent, driver, wallet, metrics, fallback, **kw)
    return run.run()


# ============================================================================
# small helpers


def _try(fn: Callable, *a: Any) -> None:
    try:
        fn(*a)
    except Exception:
        pass


def _audit(wallet: Any, event: Mapping[str, Any]) -> None:
    try:
        wallet.audit(dict(event))
    except Exception:
        pass


def _handles_from_wallet(wallet: Any) -> dict[str, str]:
    """Map the machine's handle slots (login, card, upi, addr) to the wallet's first handle of each kind."""
    out: dict[str, str] = {}
    kinds = {"login": ("login", "credential", "password"), "card": ("card", "payment"), "upi": ("upi", "vpa"),
             "addr": ("address", "addr", "profile")}
    for slot, ks in kinds.items():
        for k in ks:
            try:
                hs = list(wallet.list_handles(k))
            except Exception:
                hs = []
            if hs:
                out[slot] = hs[0].handle
                break
    return out


# ============================================================================
# nimbusd ops (checkout.*): no op accepts or returns a secret, and none can click pay


_SECRETISH_KEY = re.compile(r"(?<![a-z])(password|passcode|passwd|otp|cvv|cvc|pin|card_?(no|num|number)|secret|token|cookie|api_?key|"
                            r"vpa|upi_?id|credential)s?(?![a-z])", re.I)
_SLOT_KEYS = ("pincode", "city", "state", "country", "flat", "tower", "society", "street", "landmark", "area", "name",
              "email", "phone", "first_name", "last_name")
OPS = ("start", "status", "resume", "answer", "cancel", "approve_origin")


def intent_from_json(d: Mapping[str, Any]) -> T.OrderIntent:
    """Build the frozen OrderIntent from a plain JSON request. Bounded and non-secret."""
    items = []
    for it in (d.get("items") or ())[:12]:
        if not isinstance(it, Mapping) or not str(it.get("name", "")).strip():
            continue
        veg = it.get("veg")
        items.append(T.IntentItem(
            name=str(it["name"])[:120], qty=float(it.get("qty", 1) or 1), unit=str(it.get("unit", ""))[:12],
            pack_size=str(it.get("pack_size", ""))[:40], brand=str(it.get("brand", ""))[:60], strength=str(it.get("strength", ""))[:30],
            size=str(it.get("size", ""))[:20], color=str(it.get("color", ""))[:30], veg=veg if isinstance(veg, bool) else None,
            options=tuple((str(k)[:30], str(v)[:60]) for k, v in (it.get("options") or {}).items())[:8] if isinstance(it.get("options"), Mapping) else ()))
    ctx = d.get("context") or {}
    if isinstance(ctx, Mapping):
        ctx_t = tuple((str(k)[:30], str(v)[:60]) for k, v in ctx.items() if k in _SLOT_KEYS and not _SECRETISH_KEY.search(str(k)))
    else:
        ctx_t = ()
    return T.OrderIntent(
        kind=str(d.get("kind", "order"))[:20], items=tuple(items), max_total=float(d.get("max_total", 0) or 0),
        currency=str(d.get("currency", "INR"))[:3].upper() or "INR",
        origins=tuple(str(o)[:200] for o in (d.get("origins") or ())[:6]),
        address_handle=str(d.get("address_handle", ""))[:80], payment_handle=str(d.get("payment_handle", ""))[:80],
        recurring_ok=bool(d.get("recurring_ok", False)), notes=str(d.get("notes", ""))[:200], context=ctx_t)


def _safe_slots(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(raw, Mapping):
        return out
    for k, v in raw.items():
        if k not in _SLOT_KEYS or _SECRETISH_KEY.search(str(k)):
            continue
        sv = str(v).strip()
        if not sv or len(sv) > 120 or re.search(r"\b(?:\d[ -]?){13,19}\b", sv):  # card-number-like values are refused
            continue
        out[k] = sv
    return out


class CheckoutOps:
    """The checkout.* surface of nimbusd. Everything returned goes through EngineResult.to_public (no tokens, no
    values, no page text); requests that carry secret-looking keys are refused outright. There is deliberately no
    confirm/pay op: the pay click is reachable only through CheckoutRun.confirm_pay from the wallet's own confirm path."""

    def __init__(self, bridge: Any, emit: Callable[[str, Any], None], wallet_factory: Optional[Callable[[], Any]] = None,
                 driver_factory: Optional[Callable[[], Any]] = None, metrics: Any = None, log: Optional[Callable[[str], None]] = None) -> None:
        self.bridge = bridge
        self.emit = emit
        self.wallet_factory = wallet_factory
        self.driver_factory = driver_factory
        self.metrics = metrics
        self.log = log or (lambda s: None)
        self._threads: dict[str, threading.Thread] = {}

    # ---- entry point (called on a worker thread by nimbusd)
    def handle(self, o: Mapping[str, Any]) -> None:
        cmd = str(o.get("cmd", ""))
        op = cmd.split(".", 1)[1] if "." in cmd else ""
        try:
            if op not in OPS:
                return self._err(op, "unknown_op")
            bad = _find_secretish(o)
            if bad:
                self.log(f"checkout: refused request with key {bad!r}")
                return self._err(op, "secret_in_request")
            getattr(self, "op_" + op)(o)
        except Exception as e:  # never let a checkout error take the daemon down
            self.log(f"checkout.{op} failed: {type(e).__name__}")
            self._err(op, "internal:" + type(e).__name__)

    def _err(self, op: str, code: str, run_id: str = "") -> None:
        self.emit("checkout", {"op": op, "ok": False, "error": code, "run_id": run_id})

    def _publish(self, op: str, res: EngineResult) -> None:
        self.emit("checkout", {"op": op, "ok": True, **res.to_public()})

    def _run_of(self, o: Mapping[str, Any], op: str) -> Optional[CheckoutRun]:
        rid = str(o.get("run_id", ""))
        run = get_run(rid)
        if run is None:
            self._err(op, "no_such_run", rid)
        return run

    # ---- ops
    def op_start(self, o: Mapping[str, Any]) -> None:
        intent = intent_from_json(o.get("intent") or {})
        if not intent.items and intent.kind == "order":
            return self._err("start", "empty_intent")
        wallet = self.wallet_factory() if self.wallet_factory else None
        if wallet is None:
            from . import wallet_bridge as WB
            try:
                wallet = WB.get_wallet_bridge()
            except Exception:
                return self._err("start", "wallet_unavailable")
        driver = self.driver_factory() if self.driver_factory else _default_driver(self.bridge, o)
        if driver is None:
            return self._err("start", "browser_unavailable")
        ctx = IntentContext.from_intent(intent)
        ctx.slots.update(_safe_slots(o.get("slots")))
        start_url = str(o.get("start_url", ""))
        if start_url and intent.origins:
            host = S.registrable(S.host_of(start_url))
            if host and any(S.registrable(S.host_of(x)) == host for x in intent.origins):
                try:
                    self.bridge.call("navigate", url=start_url, newTab=bool(o.get("new_tab", False)))
                except Exception:
                    return self._err("start", "navigate_failed")
        run = CheckoutRun(intent, driver, wallet, self.metrics, None, ctx=ctx, tab=str(o.get("tab", "")),
                          known_origins=tuple(o.get("known_origins") or ()), spend_book=SPEND_BOOK)
        self.emit("checkout", {"op": "start", "ok": True, "kind": "started", "run_id": run.run_id})
        self._spawn(run, run.run, "start")

    def op_status(self, o: Mapping[str, Any]) -> None:
        run = get_run(str(o.get("run_id", ""))) if o.get("run_id") else None
        if run is None:
            with _RUNS_LOCK:
                ids = list(RUNS)
            return self.emit("checkout", {"op": "status", "ok": True, "runs": ids, "parts": parts_report()})
        res = run._last_result
        self.emit("checkout", {"op": "status", "ok": True, "run_id": run.run_id,
                               **(res.to_public() if res else {"kind": "running", "steps": run.steps})})

    def op_resume(self, o: Mapping[str, Any]) -> None:
        run = self._run_of(o, "resume")
        if run:
            self._spawn(run, run.resume, "resume")

    def op_answer(self, o: Mapping[str, Any]) -> None:
        run = self._run_of(o, "answer")
        if run:
            run.answer(**_safe_slots(o.get("slots")))
            self._spawn(run, run.resume, "answer")

    def op_cancel(self, o: Mapping[str, Any]) -> None:
        run = self._run_of(o, "cancel")
        if run:
            self._publish("cancel", run.cancel())

    def op_approve_origin(self, o: Mapping[str, Any]) -> None:
        run = self._run_of(o, "approve_origin")
        if run:
            run.approve_origin(str(o.get("origin", ""))[:200])  # look-alike and insecure origins stay refused in the policy
            self._spawn(run, run.resume, "approve_origin")

    def _spawn(self, run: CheckoutRun, fn: Callable[[], EngineResult], op: str) -> None:
        def go() -> None:
            try:
                self._publish(op, fn())
            except Exception as e:
                self.log(f"checkout.{op} run failed: {type(e).__name__}")
                self._err(op, "run_failed:" + type(e).__name__, run.run_id)
        t = threading.Thread(target=go, daemon=True)
        self._threads[run.run_id] = t
        t.start()

    def join(self, run_id: str, timeout: float = 30.0) -> None:  # tests
        t = self._threads.get(run_id)
        if t:
            t.join(timeout)


def _find_secretish(o: Any, depth: int = 0) -> str:
    if depth > 4:
        return ""
    if isinstance(o, Mapping):
        for k, v in o.items():
            if _SECRETISH_KEY.search(str(k)) and k not in ("payment_handle", "address_handle"):
                return str(k)
            r = _find_secretish(v, depth + 1)
            if r:
                return r
    elif isinstance(o, (list, tuple)):
        for v in o[:50]:
            r = _find_secretish(v, depth + 1)
            if r:
                return r
    return ""


def _default_driver(bridge: Any, o: Mapping[str, Any]) -> Any:
    if bridge is None or not getattr(bridge, "up", False):
        return None
    from .drivers import ExtensionDriver
    tab = o.get("tab_id")
    return ExtensionDriver(bridge, tab=int(tab) if isinstance(tab, (int, str)) and str(tab).isdigit() else None)
