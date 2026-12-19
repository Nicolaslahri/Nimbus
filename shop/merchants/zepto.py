# SPDX-License-Identifier: MIT
"""Zepto (zeptonow.com / zepto.com): phone-OTP login, ADD cards, cart with bill, ETA.

UNVERIFIED against the live site; both known domains are listed (wrong entries only refuse more). See ``MANUAL_CHECKLIST``.
"""
from __future__ import annotations

from ._qc import quick_rules
from .base import MerchantAdapter

RULES_VERSION = "zepto-2026-12-19.1"


class Zepto(MerchantAdapter):
    id = "zepto"
    name = "Zepto"
    kind = "quick_commerce"
    origins = ("https://www.zeptonow.com", "https://zeptonow.com", "https://www.zepto.com", "https://zepto.com")
    payment_iframe_origins = ("https://api.razorpay.com", "https://checkout.razorpay.com", "https://sdk.juspay.in", "https://api.juspay.in")
    login_mode = "phone_otp"
    has_slots = False
    search_url_tpl = "https://www.zeptonow.com/search?query={q}"
    rules_version = RULES_VERSION
    verified = False
    notes = "Bill shows item total, handling, delivery, small-cart and rain fees; the final total can change at the pay step."
    rules = quick_rules(
        card="[data-testid=product-card], a[href*=\"/pn/\"], [class*=ProductCard]",
        title="[data-testid=product-card-name], [class*=name], h5, h4, h3",
        cart_anchor="[data-testid=cart], [class*=CartDrawer], [aria-label*=cart i]",
        cart_line="[data-testid=cart-item], [class*=CartItem], [class*=cart-item]",
        bill_rows="[data-testid=bill-row], [class*=BillRow], [class*=bill] > div",
        pay_text=r"^(click to pay|pay ₹|pay now|pay\b|proceed to pay|place order)",
        advance_text=r"^(proceed|continue|select address|confirm address)\b",
    )


MANUAL_CHECKLIST = (
    "search url and result card selector",
    "ADD button and stepper",
    "cart drawer lines and bill rows",
    "login modal phone and OTP fields",
    "address picker and selected marker",
    "final pay control label",
    "order result page headline, order id, ETA",
)
