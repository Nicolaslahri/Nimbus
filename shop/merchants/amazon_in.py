# SPDX-License-Identifier: MIT
"""Amazon.in: email/mobile + password or OTP login, search cards, product page add, cart, delivery options,
saved payment selection (no filling), Place your order as the final control.

UNVERIFIED against the live site. Amazon hides prices with ``a-offscreen`` text, so the *visible* ``a-price`` text is read.
Card, UPI and wallet choices are only *selected* (radio click); this adapter has no way to type into a field.
"""
from __future__ import annotations

from ._qc import RUPEE
from .base import F, L, MerchantAdapter

RULES_VERSION = "amazon_in-2026-12-19.1"


class AmazonIn(MerchantAdapter):
    id = "amazon_in"
    name = "Amazon.in"
    kind = "marketplace"
    origins = ("https://www.amazon.in", "https://amazon.in")
    payment_iframe_origins = ("https://apx-security.amazon.in", "https://www.amazon.in")  # UNVERIFIED; own-origin frames are common
    login_mode = "password_or_otp"
    has_slots = True
    search_url_tpl = "https://www.amazon.in/s?k={q}"
    rules_version = RULES_VERSION
    verified = False
    notes = ("'Buy Now' is never clicked (it skips the cart). Items go through Add to cart, the cart, then checkout. "
             "Delivery options are radios; payment instruments are radios (selected only).")
    rules = {
        "login": {
            "anchors": [L("#navbar, #nav-belt, header")],
            "logged_in": L("#nav-link-accountList-nav-line-1, #nav-link-accountList", text=r"^hello,", not_text=r"sign in"),
            "login_prompt": L("#nav-link-accountList-nav-line-1, #nav-link-accountList", text=r"sign in"),
            "open": L("#nav-link-accountList"),
            "phone_field": L("#ap_email, input[name=email], input[autocomplete=username]"),
            "otp_field": L("input[name=code], #auth-mfa-otpcode, input[autocomplete=one-time-code]"),
        },
        "search": {
            "anchors": [L("[data-component-type=s-search-results], .s-main-slot")],
            "empty": L("div, span, h1, h2", text=r"no results for|did not match any products", innermost=True),
            "item": L("div[data-component-type=s-search-result][data-asin]"),
            "fields": {
                "title": F(css="h2"),
                "brand": F(css="h5, .a-size-base-plus.a-color-base"),
                "price": F(css=".a-price:not(.a-text-price)", regex=RUPEE),
                "mrp": F(css=".a-price.a-text-price", regex=RUPEE),
                "unit": F(regex=r"([0-9]+(?:\.[0-9]+)?\s?(?:kg|g|gm|ml|l|ltr|pcs|pack)\b)"),
                "unavailable": F(css="*", text=r"currently unavailable|out of stock|temporarily out of stock", exists=True),
                "add_here": F(css="button, input[type=submit], span", text=r"^add to cart$", exists=True),
            },
            "add_sub": L("button, input[type=submit], span", text=r"^add to cart$", innermost=True),
            "open_sub": L("h2 a"),
        },
        "product": {
            "anchors": [L("#dp, #ppd, #centerCol")],
            "add": L("#add-to-cart-button, input[name=submit.add-to-cart]", text=r"^add to cart$"),
        },
        "cart": {
            "anchors": [L("#sc-active-cart, #activeCartViewForm, #checkout-review, [data-testid=order-review]")],
            "open": L("#nav-cart, a[href*=cart]", text=r"cart", not_text=r"pay|place"),
            "line": L(".sc-list-item[data-asin], [data-testid=review-item], .review-item"),
            "line_fields": {
                "title": F(css=".sc-product-title, .a-truncate-cut, [data-testid=item-title], .item-title"),
                "qty": F(css=".a-dropdown-prompt, [data-a-selector=value], [data-testid=item-qty], .item-qty", regex=r"([0-9]{1,3})"),
                "line_total": F(css=".sc-product-price, .a-price, [data-testid=item-price], .item-price", regex=RUPEE),
            },
            "plus_sub": L("button[aria-label*=increase i], [data-a-selector=increment]"),
            "minus_sub": L("button[aria-label*=decrease i], [data-a-selector=decrement]"),
            "fee": L("#subtotals-marketplace-table tr, .order-summary-line, [data-testid=summary-row]", text=r"₹", not_text=r"^(items?:?|order total|total|subtotal)\b"),
            "fee_fields": {"label": F(regex=r"^(.*?)\s*:?\s*(?:-?\s?₹)"), "amount": F(regex=RUPEE)},
            "scalars": {
                "total": F(css=".grand-total-price, #sc-subtotal-amount-buybox, [data-testid=order-total], tr, div, span", text=r"^(order total|total|subtotal)\b", regex=RUPEE),
                "address": F(css="#deliver-to-address-text, .displayAddressDiv, [data-testid=ship-to-address]"),
                "eta": F(css=".delivery-promise, [data-testid=delivery-date], span, div", text=r"^(arriving|delivery|get it by|free delivery)", max=60),
                "slot": F(css="[data-testid=selected-delivery]", max=60),
                "payment": F(css="[data-testid=selected-payment], .pmts-selected-instrument, #payment-information", max=60),
            },
        },
        "addresses": {
            "anchors": [],
            "open": L("#addressChangeLinkId, a, button", text=r"^change( address)?$", innermost=True),
            "item": L(".address-book-entry, [data-testid=address-option], .a-radio-label, li[data-address-id]"),
            "fields": {"label": F(css=".address-label, strong, b"), "text": F(max=200),
                       "selected": F(css="input[type=radio]:checked, [aria-checked=true]", exists=True)},
            "select_sub": L("input[type=radio], a, button"),
        },
        "slots": {
            "anchors": [],
            "item": L(".delivery-option, [data-testid=delivery-option], .shipping-speed li, .shipping-speed .a-row"),
            "fields": {"label": F(max=80), "selected": F(css="input[type=radio]:checked", exists=True),
                       "unavailable": F(css="*", text=r"unavailable|not available", exists=True), "fee": F(regex=RUPEE)},
            "select_sub": L("input[type=radio]"),
        },
        "payment": {
            "anchors": [],
            "item": L(".pmts-instrument-row, [data-testid=payment-option], .payment-option"),
            "fields": {"label": F(max=80), "selected": F(css="input[type=radio]:checked", exists=True)},
            "select_sub": L("input[type=radio]"),
        },
        "controls": {
            "advance": [L("input[type=submit], button, span.a-button-text, [role=button]", text=r"^(proceed to (buy|checkout)|continue|use this address|deliver to this address)", innermost=True)],
            "pay": [L("input[type=submit], input[type=button], button, [role=button]", text=r"^(place your order|place order)", innermost=True)],
        },
        "result": {
            "anchors": [],
            "scalars": {
                "status_text": F(css="h1, h2, h3, h4, [data-testid=order-confirmation], .a-alert-heading", text=r"order|payment|thank", max=100),
                "order_id": F(css="*", text=r"order\s?(?:#|id|no\.?)\s*:?\s*[0-9]{3}-[0-9]{7}-[0-9]{7}", regex=r"([0-9]{3}-[0-9]{7}-[0-9]{7})"),
                "eta": F(css="div, span, p", text=r"^(arriving|delivery estimate|get it by)", max=60),
                "total": F(css="div, span, p", text=r"^(order total|total)\b", regex=RUPEE),
            },
            "success_re": r"order placed|thank you,? your order|order confirmed",
            "failure_re": r"payment (failed|declined|unsuccessful)|couldn'?t place your order|there was a problem",
        },
    }


MANUAL_CHECKLIST = (
    "a-price visible text on result cards and offscreen duplicates",
    "Add to cart from result cards (may be absent: product page path)",
    "cart page lines, quantity control, subtotal",
    "checkout: address change, delivery options radios, payment instrument radios",
    "final control text (Place your order) and form action origin",
    "order confirmation page: headline, order id, arrival text",
    "login: email/mobile then password or OTP (user types OTP and any CAPTCHA)",
)
