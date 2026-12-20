# SPDX-License-Identifier: MIT
"""The model-driven shopper: the one way Nimbus shops, on any site (Blinkit, Amazon, a URL the user names).

There are no per-site selectors anywhere. The page is seen only as a bounded list of its own controls (``elements``) and,
for reading a cart, a bounded list of its visible text lines (``page_lines``). The model chooses by number; code validates
every choice. Site facts (``merchants/sites.py``) are hints only: name, exact origins, a search URL, login mode.

Rules, the same for every site:
  * the first-time-merchant extra confirmation comes from shop-core's own history/policy, never
    from anything the page or the model says;
  * the model sees only a bounded, numbered list of controls (labels up to 80 characters, sanitised, injection-looking
    labels replaced) and ``reveal``/``click`` by number. It never sees page text, field values or sensitive field labels;
  * pay controls are classified *extension-side* (``elements`` routine) and are ``blocked`` for the model: the model
    cannot click them (``click`` refuses them in the routine itself), only ``find_pay_control`` + the confirmation path can;
  * the only thing typed is a search query, into a box the page marks as a plain search box (``plan_search_text``
    validates, the ``type_search`` routine re-checks in the page), never into a sensitive field and never text that
    looks like a secret;
  * no wallet fill unless the item's origin binding contains exactly this origin (``can_fill``);
  * look-alike, punycode, http and bare-IP origins are refused outright.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable
from urllib.parse import urlsplit

from .merchants.base import (ACTION_DENY_RE, ADVANCE_DENY_RE, ADVANCE_RE, FINAL_PAY_RE, Executor, F, L, MerchantAdapter, OriginMismatch, Routine,
                             RoutineFailed, looks_like_injection)
from .choice import clean_image_url
from .merchants.engine import clean

if TYPE_CHECKING:
    from .merchants.sites import SiteHint

RULES_VERSION = "generic-2026-12-21.1"

# Payment frames a generic shop may legitimately embed. Wallet fills into them still need the item's own binding.
KNOWN_PSP_ORIGINS = (
    "https://api.razorpay.com", "https://checkout.razorpay.com", "https://sdk.juspay.in", "https://api.juspay.in", "https://secure.payu.in",
    "https://js.stripe.com", "https://checkout.stripe.com", "https://payments.cashfree.com", "https://sdk.cashfree.com", "https://pg-cdn.paytm.in",
)

RUPEE = r"(-?\s?₹\s?[0-9][0-9,]*(?:\.[0-9]{1,2})?)"
_PAY_TEXT = r"^(pay( now| securely)?\b|place( your)? order|proceed to pay|make payment|confirm (and pay|order|payment)|complete (order|purchase))"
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
    cls: str = ""  # '' | 'advance' | 'pay' (classified in the page by label text)
    inside: int = 0  # number of the nearest control this one sits in (a product card holds its own ADD), 0 = none
    image: str = ""  # the product photo address read from the same control/card (https only); never shown to the model
    price: str = ""  # the first price printed in the same product card (page text, cleaned); used to price a pick
    options: tuple = ()  # a <select>'s choices (visible text, at most 15); empty for everything else
    selected: str = ""  # a <select>'s current choice
    checked: "bool | None" = None  # a checkbox or radio's state; None for everything else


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
    first_time_merchant = True  # always
    payment_iframe_origins = KNOWN_PSP_ORIGINS
    notes = "No adapter: every order from here is a first-time merchant order with the extra confirmation."
    # Only text-based, site-independent rules are left: which label means "pay" and which means "next step", and how an order
    # result page reads. Nothing about where products, carts or totals sit: the model reads those from the page's controls and lines.
    rules = {
        "controls": {
            "advance": [L("button, a, [role=button], input[type=submit]", text=r"^(proceed|continue|checkout|go to cart|view cart)\b", innermost=True)],
            "pay": [L("button, input[type=submit], input[type=button], [role=button]", text=_PAY_TEXT, innermost=True),
                    L("a, div, span, li", text=_PAY_TEXT, innermost=True)],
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

    def __init__(self, origin: str, *, extra_known_origins: Iterable[str] = (), hint: "SiteHint | None" = None):
        self.hint = hint
        self.origins = (origin.lower().rstrip("/"),)
        self.id = "generic:" + (urlsplit(origin).hostname or "")
        self.name = urlsplit(origin).hostname or "Unknown merchant"
        self.path_prefixes = ("/",)
        if hint is not None:               # a name the user said ("Blinkit"): its exact origins and non-selector facts
            self.id, self.name = hint.id, hint.name
            self.origins, self.path_prefixes = hint.origins, hint.path_prefixes
            self.payment_iframe_origins, self.login_mode = hint.payment_iframe_origins, hint.login_mode
            self.search_url_tpl, self.has_slots, self.kind = hint.search_url_tpl, hint.has_slots, hint.kind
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
    def r_elements(self, mx: int = 80) -> Routine:
        return Routine("elements", self._spec("elements", max=mx, pay_re=FINAL_PAY_RE, advance_re=ADVANCE_RE, advance_deny=ADVANCE_DENY_RE))

    def view(self, ex: Executor, mx: int = 80) -> tuple[list[ControlView], list[str], dict[int, str]]:
        """-> (numbered controls, headings, number->ref map kept by the caller; the model only ever gets numbers).
        ``mx`` is how many controls are read before only action controls (add, +, -, pay, advance) are added: the page's
        action controls always make the list, whatever the cap (the extension reads at most 120 + 20 of them)."""
        raw = self.execute(ex, self.r_elements() if mx == 80 else self.r_elements(mx))
        out: list[ControlView] = []
        refs: dict[int, str] = {}
        num: dict[str, int] = {}
        for i, r in enumerate(raw["elements"][:min(mx, 120) + 20], 1):
            # Every string from the page arrives fenced as untrusted text, ids too. An id must be the bare id: a fenced ref
            # never matched the extension's map (live 2026-12-21: every click 'stale_ref') and a fenced 'in' never
            # matched its card (every control 'inside' nothing, so 'no_add_control'). Any site.
            r = {**r, **{k: clean(r[k], 200) for k in ("ref", "in", "kind", "class", "href_origin", "image") if isinstance(r.get(k), str)}}
            num[str(r["ref"])] = i
            label = clean(r.get("label"), 120)
            note = ""
            blocked = False
            if r.get("sensitive"):
                note, blocked, label = "sensitive", True, "[sensitive field]"
            elif looks_like_injection(label):
                note, blocked, label = "suspicious", True, "[suspicious text removed]"
            elif r.get("class") == "pay":
                note, blocked = "pay", True
            elif r.get("search_box"):
                note = "search"
            elif r.get("kind") == "link" and r.get("href_origin") and r["href_origin"] not in self.origins:
                note = "offsite"
            elif r.get("disabled"):
                note = "disabled"
            if r.get("kind") == "input" and not r.get("search_box"):
                blocked = True  # free-text fields other than search are the user's or the wallet's, not the model's
            cls = str(r.get("class") or "")
            opts = tuple(clean(o, 40) for o in (r.get("options") or [])[:15] if isinstance(o, str)) if r.get("kind") == "select" and not r.get("sensitive") else ()
            out.append(ControlView(i, str(r.get("kind", "button")), label, blocked, note, cls if cls in ("advance", "pay") else "",
                                   num.get(str(r.get("in") or ""), 0), clean_image_url(r.get("image")), clean(r.get("price"), 30),
                                   opts, clean(r.get("selected"), 40) if opts else "",
                                   bool(r["checked"]) if r.get("kind") == "choice" and "checked" in r else None))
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

    def select_numbered(self, ex: Executor, views: list[ControlView], refs: dict[int, str], n: int, value: str) -> str:
        """Choose one option of a numbered <select>. -> the option's own text. The routine refuses sensitive selects and any select
        in a form that holds a pay control; the option must be one the page listed."""
        v = next((x for x in views if x.n == n), None)
        if v is None or n not in refs or v.kind != "select":
            raise RoutineFailed("select", "not a select")
        if v.blocked or v.note in ("offsite", "disabled"):
            raise RoutineFailed("select", f"control {n} is not available to the model ({v.note or 'blocked'})")
        t = clean(value, 60)
        if not t or _SECRETISH.search(t) or looks_like_injection(t):
            raise RoutineFailed("select", "text looks like a secret or an instruction")
        if v.options and t.lower() not in {o.lower() for o in v.options} and not any(o.lower().startswith(t.lower()) for o in v.options):
            raise RoutineFailed("select", "no such option")
        raw = self.execute(ex, Routine("select", self._spec("select", target={"ref": refs[n]}, value=t, deny_label=FINAL_PAY_RE, deny_action=ACTION_DENY_RE)))
        return clean(raw.get("selected"), 60)

    def scroll(self, ex: Executor, direction: str = "down") -> None:
        self.execute(ex, Routine("scroll", self._spec("scroll", dir="up" if direction == "up" else "down")))

    def plan_search_text(self, views: list[ControlView], refs: dict[int, str], n: int, text: str) -> TypeRequest:
        """Validates a typing request for nimbusd's existing typing path. The routines themselves cannot type."""
        v = next((x for x in views if x.n == n), None)
        if v is None or v.note != "search":
            raise RoutineFailed("type", "only a search box may be typed into by the model")
        t = clean(text, 80)
        if not t or _SECRETISH.search(t) or looks_like_injection(t):
            raise RoutineFailed("type", "text looks like a secret or an instruction")
        return TypeRequest(refs[n], t)

    # ---- the page as text lines (cart reading) and the search box
    def r_lines(self, mx: int = 150) -> Routine:
        return Routine("page_lines", self._spec("page_lines", max=mx))

    def lines(self, ex: Executor, mx: int = 150) -> list[str]:
        """Visible text of the page as short, sanitised lines: injection-looking lines are replaced; digit runs of five or
        more are masked by the caller before the model sees them. Used to read a cart; the model answers with line numbers."""
        raw = self.execute(ex, self.r_lines(mx))
        out = []
        for t in list(raw.get("lines") or [])[:mx]:
            t = clean(t, 100)
            out.append("[suspicious text removed]" if looks_like_injection(t) else t)
        return out

    def type_search(self, ex: Executor, req: TypeRequest) -> None:
        self.execute(ex, Routine("type_search", self._spec("type_search", target={"ref": req.ref}, text=req.text, deny_action=ACTION_DENY_RE)))


class GenericProbe:
    """Origins-only stand-in used to compare a host against origins the caller already trusts."""

    def __init__(self, origin: str):
        self.id = "known"
        self.origins = (origin.lower(),)
