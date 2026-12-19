# SPDX-License-Identifier: MIT
"""Generic model-driven shopper for merchants without an adapter.

Same pipeline and the same rules, with less trust:
  * always a *first-time merchant* (``first_time_merchant`` is True and cannot be turned off here), so shop-core asks
    for the extra confirmation every time;
  * the model sees only a bounded, numbered list of controls (labels up to 80 characters, sanitised, injection-looking
    labels replaced) and ``reveal``/``click`` by number. It never sees page text, field values or sensitive field labels;
  * pay controls are classified *extension-side* (``elements`` routine) and are ``blocked`` for the model: the model
    cannot click them (``click`` refuses them in the routine itself), only ``find_pay_control`` + the confirmation path can;
  * typing is not a routine. A search box can be *planned* (``plan_search_text``) and nimbusd types it through its existing
    path, but never into a sensitive field and never text that looks like a secret;
  * no wallet fill unless the item's origin binding contains exactly this origin (``can_fill``);
  * look-alike, punycode, http and bare-IP origins are refused outright.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urlsplit

from .merchants._qc import RUPEE
from .merchants.base import (ACTION_DENY_RE, ADVANCE_DENY_RE, ADVANCE_RE, FINAL_PAY_RE, AdapterOutOfDate, Executor, F, L, MerchantAdapter, OriginMismatch, Routine,
                             RoutineFailed, looks_like_injection)
from .merchants.engine import clean

RULES_VERSION = "generic-2026-12-19.1"

# Payment frames a generic shop may legitimately embed. Wallet fills into them still need the item's own binding.
KNOWN_PSP_ORIGINS = (
    "https://api.razorpay.com", "https://checkout.razorpay.com", "https://sdk.juspay.in", "https://api.juspay.in", "https://secure.payu.in",
    "https://js.stripe.com", "https://checkout.stripe.com", "https://payments.cashfree.com", "https://sdk.cashfree.com", "https://pg-cdn.paytm.in",
)

_SECRETISH = re.compile(r"[0-9][0-9 \-]{8,}[0-9]|[A-Za-z0-9._-]{2,}@[a-z]{2,}|\b(?:cvv|cvc|otp|pin|password|passwd)\b", re.I)


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return bool(re.fullmatch(r"[0-9.]+", host))


@dataclass(frozen=True)
class ControlView:
    """What the model sees about one control."""
    n: int
    kind: str  # link | button | input | select | choice
    label: str
    blocked: bool  # True: pay-like or sensitive; the model cannot act on it
    note: str = ""  # '' | 'pay' | 'sensitive' | 'search' | 'suspicious' | 'disabled' | 'offsite'


@dataclass(frozen=True)
class TypeRequest:
    ref: str
    text: str


class GenericShopper(MerchantAdapter):
    id = "generic"
    name = "Unknown merchant"
    kind = "generic"
    login_mode = "unknown"
    has_slots = False
    rules_version = RULES_VERSION
    verified = False
    first_time_merchant = True  # always
    payment_iframe_origins = KNOWN_PSP_ORIGINS
    notes = "No adapter: every order from here is a first-time merchant order with the extra confirmation."
    rules = {
        "search": {
            "anchors": [L("body")],
            "empty": L("div, p, h2, h3", text=r"no results|no products|nothing found|couldn.t find", innermost=True),
            "item": L("[data-testid*=product], [class*=product-card], [class*=ProductCard], article[class*=product], li[class*=product]"),
            "fields": {"title": F(css="h2, h3, h4, [class*=title], [class*=name], a"), "price": F(regex=RUPEE), "mrp": F(css="del, s, strike", regex=RUPEE),
                       "unit": F(regex=r"([0-9]+(?:\.[0-9]+)?\s?(?:kg|g|gm|ml|l|ltr|pcs|pack)\b)"),
                       "unavailable": F(css="*", text=r"out of stock|sold out|currently unavailable", exists=True)},
            "add_sub": L("button, [role=button], input[type=submit]", text=r"^(add( to (cart|bag|basket))?)$", innermost=True),
            "open_sub": L("a[href]"),
        },
        "cart": {
            "anchors": [L("[data-testid*=cart], #cart, [class*=cart], [aria-label*=cart i]")],
            "open": L("a, button", text=r"^(cart|view cart|my cart|bag|basket)", not_text=r"pay|place order", innermost=True),
            "line": L("[data-testid*=cart-item], [data-testid*=line-item], [class*=cart-item], [class*=line-item], tr[class*=item]"),
            "line_fields": {"title": F(css="a, h2, h3, h4, [class*=title], [class*=name]"),
                            "qty": F(css="[class*=qty], [class*=quantity], [data-testid*=qty]", regex=r"([0-9]{1,3})",
                                     any=[F(css="input[name*=qty i], input[name*=quantity i]", attr="value", regex=r"([0-9]{1,3})"),
                                          F(css="[class*=qty], [class*=quantity], [data-testid*=qty]", regex=r"([0-9]{1,3})")]),
                            "line_total": F(regex=RUPEE)},
            "plus_sub": L("button", text=r"^\+$", innermost=True),
            "minus_sub": L("button", text=r"^(-|−|–)$", innermost=True),
            "fee": L("[class*=fee], [class*=charge], [class*=summary] tr, [class*=bill] > div, [data-testid*=fee]", text=r"₹",
                     not_text=r"^(items?( total)?|sub ?total|grand total|order total|total|to pay|amount payable)\b"),
            "fee_fields": {"label": F(regex=r"^(.*?)\s*:?\s*(?:-?\s?₹)"), "amount": F(regex=RUPEE)},
            "scalars": {
                "total": F(css="div, span, li, p, td, tr", text=r"^(grand total|order total|total payable|amount payable|to pay|total)\b", regex=RUPEE),
                "address": F(css="[class*=address], [data-testid*=address]"),
                "eta": F(css="div, span, p", text=r"\b(delivery|arriving|delivered by)\b", max=60),
            },
        },
        "controls": {
            "advance": [L("button, a, [role=button], input[type=submit]", text=r"^(proceed|continue|checkout|go to cart|view cart)\b", innermost=True)],
            "pay": [L("button, input[type=submit], input[type=button], [role=button]", text=r"^(pay( now| securely)?\b|place( your)? order|proceed to pay|make payment|confirm (and pay|order|payment)|complete (order|purchase))", innermost=True)],
        },
        "result": {
            "anchors": [],
            "scalars": {"status_text": F(css="h1, h2, [role=heading]", max=100),
                        "order_id": F(css="*", text=r"order\s?(?:id|no\.?|number|#)\s*:?\s*#?[A-Za-z0-9\-]{4,30}", regex=r"order\s?(?:id|no\.?|number|#)\s*:?\s*#?([A-Za-z0-9\-]{4,30})"),
                        "eta": F(css="div, span, p", text=r"\b(arriving|delivery|delivered by)\b", max=60),
                        "total": F(css="div, span, p", text=r"^(total|amount paid)\b", regex=RUPEE)},
            "success_re": r"order (placed|confirmed|successful|received)|thank you for your order",
            "failure_re": r"payment (failed|unsuccessful|declined)|order (failed|cancelled)",
        },
    }

    def __init__(self, origin: str, *, extra_known_origins: Iterable[str] = ()):
        self.origins = (origin.lower().rstrip("/"),)
        self.id = "generic:" + (urlsplit(origin).hostname or "")
        self.name = urlsplit(origin).hostname or "Unknown merchant"
        self.path_prefixes = ("/",)
        self._refuse_if_unsafe(origin, extra_known_origins)
        super().__init__()

    @staticmethod
    def _refuse_if_unsafe(origin: str, known: Iterable[str]) -> None:
        u = urlsplit(origin)
        host = (u.hostname or "").lower()
        why = None
        if u.scheme != "https":
            why = "not https"
        elif not host:
            why = "no host"
        elif _is_ip(host):
            why = "bare IP address"
        elif host == "localhost" or host.endswith(".localhost"):
            why = "local host"
        elif host.startswith("xn--") or ".xn--" in host or any(ord(c) > 127 for c in host):
            why = "internationalised (punycode) host: could be a look-alike"
        elif u.username or u.password:
            why = "credentials in URL"
        if why is None:
            from . import merchants as _m
            probe = MerchantAdapter.__new__(MerchantAdapter)
            for a in list(_m.all_adapters()) + [GenericProbe(o) for o in known]:
                probe.origins = a.origins
                if probe.is_lookalike(f"https://{host}") and f"https://{host}" not in a.origins:
                    why = f"look-alike of {a.id}"
                    break
        if why:
            raise OriginMismatch("generic", origin, why)

    # ---- trust limits
    def can_fill(self, binding_origins: Iterable[str]) -> bool:
        """Wallet fill is allowed only when the vault item is bound to exactly this origin. Never for frames here."""
        return self.origins[0] in {o.lower() for o in binding_origins}

    # ---- the model's view of a page
    def r_elements(self) -> Routine:
        return Routine("elements", self._spec("elements", max=80, pay_re=FINAL_PAY_RE, advance_re=ADVANCE_RE, advance_deny=ADVANCE_DENY_RE))

    def view(self, ex: Executor) -> tuple[list[ControlView], list[str], dict[int, str]]:
        """-> (numbered controls, headings, number->ref map kept by the caller; the model only ever gets numbers)."""
        raw = self.execute(ex, self.r_elements())
        out: list[ControlView] = []
        refs: dict[int, str] = {}
        for i, r in enumerate(raw["elements"][:80], 1):
            label = clean(r.get("label"), 80)
            note = ""
            blocked = False
            if r.get("sensitive"):
                note, blocked, label = "sensitive", True, "[sensitive field]"
            elif r.get("class") == "pay":
                note, blocked = "pay", True
            elif looks_like_injection(label):
                note, blocked, label = "suspicious", True, "[suspicious text removed]"
            elif r.get("search_box"):
                note = "search"
            elif r.get("kind") == "link" and r.get("href_origin") and r["href_origin"] not in self.origins:
                note = "offsite"
            elif r.get("disabled"):
                note = "disabled"
            if r.get("kind") == "input" and not r.get("search_box"):
                blocked = True  # free-text fields other than search are the user's or the wallet's, not the model's
            out.append(ControlView(i, str(r.get("kind", "button")), label, blocked, note))
            refs[i] = str(r["ref"])
        heads = [("[suspicious text removed]" if looks_like_injection(h) else clean(h, 80)) for h in raw.get("headings", [])]
        return out, heads, refs

    def click_numbered(self, ex: Executor, views: list[ControlView], refs: dict[int, str], n: int) -> None:
        v = next((x for x in views if x.n == n), None)
        if v is None or n not in refs:
            raise RoutineFailed("click", "no such control")
        if v.blocked or v.note in ("offsite",):
            raise RoutineFailed("click", f"control {n} is not available to the model ({v.note or 'blocked'})")
        self.execute(ex, Routine("click", self._spec("click", target={"ref": refs[n]}, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE)))

    def plan_search_text(self, views: list[ControlView], refs: dict[int, str], n: int, text: str) -> TypeRequest:
        """Validates a typing request for nimbusd's existing typing path. The routines themselves cannot type."""
        v = next((x for x in views if x.n == n), None)
        if v is None or v.note != "search":
            raise RoutineFailed("type", "only a search box may be typed into by the model")
        t = clean(text, 80)
        if not t or _SECRETISH.search(t) or looks_like_injection(t):
            raise RoutineFailed("type", "text looks like a secret or an instruction")
        return TypeRequest(refs[n], t)

    # ---- generic cart/pay: heuristics that fail closed
    def read_cart(self, ex: Executor):
        try:
            return super().read_cart(ex)
        except AdapterOutOfDate as e:
            raise AdapterOutOfDate(self.id, self.rules_version, e.where, "cart not recognised on an unknown site; ask the user to take over") from e


class GenericProbe:
    """Origins-only stand-in used to compare a host against origins the caller already trusts."""

    def __init__(self, origin: str):
        self.id = "known"
        self.origins = (origin.lower(),)
