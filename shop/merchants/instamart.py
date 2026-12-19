# SPDX-License-Identifier: MIT
"""Swiggy Instamart (swiggy.com/instamart): phone-OTP login, saved address picker, ETA instead of slots.

Instamart lives on swiggy.com next to Swiggy food, so routines only run under ``/instamart`` and under the search path.
Fees (handling, delivery, small-cart, surge) are read at the last step. UNVERIFIED against the live site.
"""
from __future__ import annotations

from ._qc import quick_rules
from .base import MerchantAdapter

RULES_VERSION = "instamart-2026-12-19.1"


class Instamart(MerchantAdapter):
    id = "instamart"
    name = "Swiggy Instamart"
    kind = "quick_commerce"
    origins = ("https://www.swiggy.com", "https://swiggy.com")
    path_prefixes = ("/instamart",)
    payment_iframe_origins = ("https://api.razorpay.com", "https://checkout.razorpay.com", "https://sdk.juspay.in", "https://api.juspay.in", "https://secure.payu.in")
    login_mode = "phone_otp"
    has_slots = False
    search_url_tpl = "https://www.swiggy.com/instamart/search?custom_back=true&query={q}"
    rules_version = RULES_VERSION
    verified = False
    notes = ("Checkout is on /checkout (not under /instamart) in the shared Swiggy app: UNVERIFIED. Until checked, routines on other "
             "paths are refused (fail closed) and the flow reports 'adapter out of date' rather than guessing.")
    rules = quick_rules(
        card="[data-testid=default_container], [data-testid=item-card], [class*=ItemCard]",
        title="[data-testid=item-name], [data-testid=product-name], [class*=name], h3, h4, h5",
        cart_anchor="[data-testid=cart], [class*=CartContainer], [aria-label*=cart i]",
        cart_line="[data-testid=cart-item], [class*=CartItem], [class*=cart-item]",
        bill_rows="[data-testid=bill-row], [class*=BillRow], [class*=bill] > div",
        pay_text=r"^(pay ₹|pay now|pay\b|proceed to pay|place order|make payment)",
        advance_text=r"^(proceed|continue|select address|confirm address|add address)\b",
    )


MANUAL_CHECKLIST = (
    "path prefix: which paths checkout and order pages use (swiggy.com/instamart only, or also /checkout)",
    "search result card and ADD control",
    "cart lines and bill rows including handling/delivery/small-cart/surge fees",
    "saved address picker and selected marker",
    "ETA text on cart",
    "phone-OTP login modal",
    "final pay control and payment frame origin",
    "order result: headline, order id, ETA",
)
