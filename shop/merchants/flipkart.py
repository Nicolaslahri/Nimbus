# SPDX-License-Identifier: MIT
"""Flipkart: mobile/email + password or OTP login, search cards, product-page add, cart, address, delivery slots (grocery),
saved payment selection (no filling).

UNVERIFIED against the live site. Flipkart's class names are build-hashed, so rules lean on text, links and ARIA.
'PLACE ORDER' on /viewcart starts checkout rather than paying; it is still treated as the final control (conservative),
so the confirmation card may appear at the cart. Never relax that without verifying by hand.
"""
from __future__ import annotations

from ._qc import RUPEE
from .base import F, L, MerchantAdapter

RULES_VERSION = "flipkart-2026-12-19.1"


class Flipkart(MerchantAdapter):
    id = "flipkart"
    name = "Flipkart"
    kind = "marketplace"
    origins = ("https://www.flipkart.com", "https://flipkart.com")
    payment_iframe_origins = ("https://www.flipkart.com", "https://api.razorpay.com", "https://sdk.juspay.in", "https://secure.payu.in")
    login_mode = "password_or_otp"
    has_slots = True
    search_url_tpl = "https://www.flipkart.com/search?q={q}"
    rules_version = RULES_VERSION
    verified = False
    notes = "Delivery slots exist mainly for Flipkart Grocery; for other items delivery is a date, read from the cart."
    rules = {
        "login": {
            "anchors": [L("header, [role=banner], nav")],
            "logged_in": L("a, div, span", text=r"^(my account|account|hi,? )", innermost=True),
            "login_prompt": L("a, button, span", text=r"^login( & signup)?$", innermost=True),
            "open": L("a, button, span", text=r"^login( & signup)?$", innermost=True),
            "phone_field": L("input[type=text][autocomplete=username], input[type=tel], input[class*=r4vIwl]"),
            "otp_field": L("input[autocomplete=one-time-code], input[maxlength='6'][type=text], input[type=password]"),
        },
        "search": {
            "anchors": [L("#container, main, body")],
            "empty": L("div, span, h1, h2", text=r"sorry, no results|no results found|did not match", innermost=True),
            "item": L("div[data-id]"),
            "fields": {
                "title": F(css="a[title], a[class*=wjcEIp], a[class*=IRpwTa], a"),
                "brand": F(css="[class*=syl9yP], [class*=brand]"),
                "price": F(regex=RUPEE),
                "mrp": F(css="del, s, strike, [class*=yRaY8j], [style*=line-through]", regex=RUPEE),
                "unit": F(regex=r"([0-9]+(?:\.[0-9]+)?\s?(?:kg|g|gm|ml|l|ltr|pcs|pack)\b)"),
                "unavailable": F(css="*", text=r"sold out|out of stock|currently unavailable|coming soon", exists=True),
                "add_here": F(css="button, span", text=r"^add to cart$", exists=True),
            },
            "open_sub": L("a[href*=\"/p/\"]", outermost=True),
        },
        "product": {
            "anchors": [L("#container, main")],
            "add": L("button, form button, span", text=r"^add to cart$", innermost=True),
        },
        "cart": {
            "anchors": [L("[data-testid=cart], #container, main")],
            "open": L("a[href*=viewcart], a, span", text=r"^cart$", innermost=True),
            "line": L("[data-testid=cart-item], div[class*=cart-item], div[class*=_2Ky4mM]"),
            "line_fields": {
                "title": F(css="a[href*=\"/p/\"], a[title], a"),
                "qty": F(css="input[type=text], [class*=qty], [data-testid=qty]", regex=r"([0-9]{1,3})", any=[F(css="input[type=text]", attr="value", regex=r"([0-9]{1,3})"), F(css="[class*=qty], [data-testid=qty]", regex=r"([0-9]{1,3})")]),
                "line_total": F(regex=RUPEE),
            },
            "plus_sub": L("button", text=r"^\+$", innermost=True),
            "minus_sub": L("button", text=r"^(-|−|–)$", innermost=True),
            "fee": L("[data-testid=price-row], div[class*=price-details] > div, [class*=_3vKy1E], [class*=bill] > div", text=r"₹|free", not_text=r"^(price \(|total amount|total payable|you will save)"),
            "fee_fields": {"label": F(regex=r"^(.*?)\s*(?:-?\s?₹|free)"), "amount": F(regex=r"(-?\s?₹\s?[0-9][0-9,]*(?:\.[0-9]{1,2})?|free)")},
            "scalars": {
                "total": F(css="div, span, p", text=r"^(total amount|total payable)\b", regex=RUPEE),
                "address": F(css="[data-testid=delivery-address], [class*=address]"),
                "eta": F(css="div, span", text=r"^(delivery by|delivered by|get it by)", max=60),
                "slot": F(css="[data-testid=selected-slot]", max=60),
                "payment": F(css="[data-testid=selected-payment]", max=60),
            },
        },
        "addresses": {
            "anchors": [],
            "open": L("button, a, span", text=r"^change$", innermost=True),
            "item": L("[data-testid=address-option], label[class*=address], [role=radio]", text=r"[0-9]{6}"),
            "fields": {"label": F(css="[class*=tag], strong, b"), "text": F(max=200),
                       "selected": F(exists=True, any=[F(css="input[type=radio]:checked, [aria-checked=true]", exists=True), F(attr="aria-checked", regex=r"^true$", exists=True)])},
            "select_sub": L("input[type=radio], button"),
        },
        "slots": {
            "anchors": [],
            "item": L("[data-testid=slot-option], [role=radio][class*=slot]"),
            "fields": {"label": F(max=80), "selected": F(exists=True, any=[F(css="input[type=radio]:checked, [aria-checked=true]", exists=True), F(attr="aria-checked", regex=r"^true$", exists=True)]),
                       "unavailable": F(css="*", text=r"unavailable|full|sold out", exists=True), "fee": F(regex=RUPEE)},
            "select_sub": L("input[type=radio], button"),
        },
        "payment": {
            "anchors": [],
            "item": L("[data-testid=payment-option], label[class*=payment], [role=radio][class*=payment]"),
            "fields": {"label": F(max=80), "selected": F(exists=True, any=[F(css="input[type=radio]:checked, [aria-checked=true]", exists=True), F(attr="aria-checked", regex=r"^true$", exists=True)])},
            "select_sub": L("input[type=radio], button"),
        },
        "controls": {
            "advance": [L("button, [role=button]", text=r"^(continue|deliver here|save and deliver here|proceed)\b", innermost=True)],
            "pay": [L("button, input[type=submit], [role=button]", text=r"^(place order|pay ₹|pay now|pay\b|continue to pay)", innermost=True)],
        },
        "result": {
            "anchors": [],
            "scalars": {
                "status_text": F(css="h1, h2, h3, [data-testid=order-status], span, div", text=r"^(order placed|order confirmed|payment failed|payment unsuccessful|thank you)", max=100),
                "order_id": F(css="*", text=r"order\s?id\s*:?\s*od[0-9]{10,}", regex=r"(OD[0-9]{10,})"),
                "eta": F(css="div, span, p", text=r"^(delivery by|delivered by|arriving)", max=60),
                "total": F(css="div, span, p", text=r"^(total|amount paid)\b", regex=RUPEE),
            },
            "success_re": r"order placed|order confirmed|thank you",
            "failure_re": r"payment (failed|unsuccessful|declined)|order (failed|cancelled)",
        },
    }


MANUAL_CHECKLIST = (
    "data-id result cards and price/MRP spots",
    "Add to cart on the product page",
    "cart lines, quantity input, price details rows, total payable",
    "address step radios and slot options (grocery)",
    "final control text across steps (Place Order on cart vs Pay at payment)",
    "order placed page: headline, OD id, delivery text",
    "login: user types OTP; password handled by the wallet fill broker",
)
