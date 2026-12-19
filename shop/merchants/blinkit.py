# SPDX-License-Identifier: MIT
"""Blinkit (blinkit.com): phone-OTP login, ADD/stepper cards, cart drawer with bill details, ETA not slots.

UNVERIFIED against the live site. Written from public knowledge of the web app, with text and ARIA cues in
preference to build-hashed class names. Check by hand (``MANUAL_CHECKLIST``) before trusting any selector.
Terms of service on automation are unverified too: show the per-merchant notice and keep per-merchant opt-in.
"""
from __future__ import annotations

from ._qc import quick_rules
from .base import MerchantAdapter

RULES_VERSION = "blinkit-2026-12-19.1"


class Blinkit(MerchantAdapter):
    id = "blinkit"
    name = "Blinkit"
    kind = "quick_commerce"
    origins = ("https://blinkit.com", "https://www.blinkit.com")
    # Payment widget frames seen on Indian checkouts. UNVERIFIED for Blinkit specifically; wrong entries only refuse more.
    payment_iframe_origins = ("https://api.razorpay.com", "https://checkout.razorpay.com", "https://sdk.juspay.in", "https://api.juspay.in")
    login_mode = "phone_otp"
    has_slots = False
    search_url_tpl = "https://blinkit.com/s/?q={q}"
    rules_version = RULES_VERSION
    verified = False
    notes = ("Cart is a right-hand drawer. 'Proceed To Pay' is treated as the final pay control (conservative): the confirmation card "
             "appears before the payment widget opens. Handling, small-cart, surge and rain fees show in the bill; read them at the last step.")
    rules = quick_rules(
        card="[data-test-id=plp-product], div[role=button][id]",
        title="[data-test-id=product-name], [class*=Product__UpdatedTitle], [class*=product-name], h3, h4, h5",
        cart_anchor="[data-test-id=cart], [class*=CartDrawer], [class*=CartWrapper], [aria-label*=cart i]",
        cart_line="[data-test-id=cart-item], [class*=CartProduct__Container], [class*=CartItem]",
        bill_rows="[data-test-id=bill-row], [class*=BillCard] > div, [class*=bill-details] > div",
        pay_text=r"^(proceed to pay|pay now|pay ₹|pay\b|place order|make payment)",
        advance_text=r"^(proceed|continue|confirm address|select address)\b",
    )


MANUAL_CHECKLIST = (
    "search results card selector and ADD button on blinkit.com/s/?q=milk",
    "quantity stepper after ADD",
    "cart drawer: lines, quantities, bill rows, total",
    "login modal: phone field, OTP field (user types the OTP)",
    "address picker: saved addresses, selected marker",
    "label of the final control (Proceed To Pay vs Pay Now) and whether a payment iframe opens",
    "order placed page: status headline, order id, ETA",
)
