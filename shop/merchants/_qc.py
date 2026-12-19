# SPDX-License-Identifier: MIT
"""Shared rule builder for quick-commerce apps (Blinkit, Zepto, Swiggy Instamart): phone-OTP login, product cards with
an ADD button and quantity stepper, a cart drawer with a bill, an ETA instead of delivery slots.

The three sites look alike but differ in markup, so each adapter passes its own selector table over these defaults.
The defaults lean on *text and ARIA cues* (an exact "ADD" button, the first rupee amount, "Handling charge"), not on
build-hashed class names that change every release. Every selector here is UNVERIFIED against the live sites; rules
are versioned and the adapters fail closed ("adapter out of date") when an anchor is missing.
"""
from __future__ import annotations

import copy

from .base import F, L

RUPEE = r"(-?\s?₹\s?[0-9][0-9,]*(?:\.[0-9]{1,2})?)"
UNIT = r"([0-9]+(?:\.[0-9]+)?\s?(?:kg|g|gm|gms|ml|l|ltr|litre|pcs|pc|pack)\b(?:\s?[x×]\s?[0-9]+)?)"
ETA = r"([0-9]{1,2}(?:\s?-\s?[0-9]{1,2})?\s?(?:minutes|mins?))"
BILL_SKIP = r"^(items? total|item total|grand total|to pay|total( payable| amount)?|bill total)\b"

DEFAULTS: dict = {
    # login
    "header": "header, nav, [role=banner]",
    "logged_in": L("a, button, div, span", text=r"^(account|my account|profile|hi,? )", innermost=True),
    "login_prompt": L("button, a, div, span", text=r"^(login|log in|sign in|login to proceed)$", innermost=True),
    "login_open": L("button, a, div, span", text=r"^(login|log in|sign in)$", innermost=True),
    "phone_field": L("input[type=tel], input[inputmode=numeric], input[name*=phone i], input[autocomplete=tel]"),
    "otp_field": L("input[autocomplete=one-time-code], input[name*=otp i], input[inputmode=numeric][maxlength]"),
    # search
    "search_anchor": "main, [role=main], body",
    "card": "[data-test-id=plp-product], [data-testid=product-card], [class*=ProductCard], [class*=product-card]",
    "card_not_text": r"(^|\s)ADD(\s.*)?\sADD(\s|$)",
    "title": "[data-test-id=product-name], [class*=product-name], [class*=ProductName], [class*=name], h3, h4, h5",
    "brand": "[data-test-id=brand], [class*=brand]",
    "mrp": "del, s, strike, [class*=mrp], [class*=strike], [style*=line-through]",
    "unavailable": r"out of stock|sold out|currently unavailable|notify me",
    "empty": L("main, div, p, h2, h3", text=r"no results|no products|couldn.t find|nothing found|did not match", innermost=True),
    "add": L("button, [role=button], div, span", text=r"^add$", innermost=True),
    "plus": L("button, [role=button], div, span", text=r"^\+$", innermost=True),
    "minus": L("button, [role=button], div, span", text=r"^(-|−|–)$", innermost=True),
    # cart
    "cart_anchor": "[data-test-id=cart], [data-testid=cart], [class*=CartDrawer], [class*=cart-drawer], [class*=Cart], [aria-label*=cart i]",
    "cart_open": L("button, a, div, [role=button]", text=r"^(my cart|view cart|cart|go to cart|[0-9]+ items?)", not_text=r"pay|place order", innermost=True),
    "cart_line": "[data-test-id=cart-item], [data-testid=cart-item], [class*=CartItem], [class*=cart-item]",
    "cl_title": "[data-test-id=cart-item-name], [data-testid=cart-item-name], [class*=name], [class*=title], h4, h5, p",
    "cl_qty": "[data-test-id=qty], [data-testid=qty], [class*=qty], [class*=quantity], [class*=stepper], [class*=Stepper]",
    "cl_qty_regex": r"([0-9]{1,3})",
    "cl_unit": "[class*=unit], [class*=weight]",
    "bill_rows": "[data-test-id=bill-row], [data-testid=bill-row], [class*=BillRow], [class*=bill-row], [class*=bill] > div",
    "total_css": "div, span, li, p",
    "total_text": r"^(grand total|to pay|total payable|bill total)\b",
    "address_css": "[data-test-id=delivery-address], [data-testid=delivery-address], [class*=address], [class*=Address]",
    "eta_css": "div, span, p",
    "eta_text": r"\b[0-9]{1,2}(\s?-\s?[0-9]{1,2})?\s?(minutes|mins?)\b",
    "payment_css": "[class*=payment-method], [data-test-id=payment-method]",
    # address picker
    "addr_open": L("button, a, div, [role=button]", text=r"^(change( address)?|select address|deliver(ing)? to|delivering to)", innermost=True),
    "addr_item": "[data-test-id=address-item], [data-testid=address-item], [class*=AddressItem], [class*=address-item], [role=radio], li",
    "addr_label": "[class*=label], [class*=tag], strong, b, h4, h5",
    "addr_text": "[class*=address-text], [class*=text], p, span",
    "addr_selected": F(attr="aria-checked", regex=r"^true$", exists=True, any=[F(attr="aria-checked", regex=r"^true$", exists=True), F(css="[class*=selected], [aria-checked=true], [checked]", exists=True)]),
    "addr_select_sub": None,
    # controls
    "pay_text": r"^(pay( now| securely)?\b|proceed to pay|place order|make payment|confirm (and pay|order))",
    "advance_text": r"^(proceed|continue|confirm address|select address|checkout)",
    # result
    "result_status": "h1, h2, [role=heading], [class*=title], [data-test-id=order-status]",
    "result_id_text": r"order\s?(?:id|no\.?|number|#)\s*:?\s*#?([A-Za-z0-9\-]{4,30})",
    "success_re": r"order (placed|confirmed|is confirmed|successful|received)|thank you|placed successfully|your order is on (its|the) way",
    "failure_re": r"payment (failed|unsuccessful|declined)|order (failed|cancelled|canceled)|transaction failed|something went wrong",
}


def quick_rules(**over) -> dict:
    t = copy.deepcopy(DEFAULTS)
    t.update(over)
    pay_tiers = [
        L("button, input[type=submit], input[type=button], [role=button]", text=t["pay_text"], innermost=True),
    ]
    advance_tiers = [L("button, [role=button]", text=t["advance_text"], innermost=True)]
    card_fields = {
        "title": F(css=t["title"]),
        "brand": F(css=t["brand"]),
        "price": F(regex=RUPEE),
        "mrp": F(css=t["mrp"], regex=RUPEE),
        "unit": F(regex=UNIT),
        "unavailable": F(css="*", text=t["unavailable"], exists=True),
        "qty": F(css=t["cl_qty"], regex=t["cl_qty_regex"]),
    }
    return {
        "login": {"anchors": [L(t["header"])], "logged_in": t["logged_in"], "login_prompt": t["login_prompt"], "open": t["login_open"],
                  "phone_field": t["phone_field"], "otp_field": t["otp_field"]},
        "search": {"anchors": [L(t["search_anchor"])], "empty": t["empty"], "item": L(t["card"], not_text=t["card_not_text"], cs=True), "fields": card_fields,
                   "add_sub": t["add"], "plus_sub": t["plus"], "minus_sub": t["minus"]},
        "cart": {
            "anchors": [L(t["cart_anchor"])],
            "open": t["cart_open"],
            "line": L(t["cart_line"]),
            "line_fields": {"title": F(css=t["cl_title"]), "qty": F(css=t["cl_qty"], regex=t["cl_qty_regex"]),
                            "line_total": F(regex=RUPEE), "unit": F(css=t["cl_unit"])},
            "plus_sub": t["plus"], "minus_sub": t["minus"],
            "fee": L(t["bill_rows"], text=r"₹", not_text=BILL_SKIP),
            "fee_fields": {"label": F(regex=r"^(.*?)\s*(?:-?\s?₹)"), "amount": F(regex=RUPEE)},
            "scalars": {
                "total": F(css=t["total_css"], text=t["total_text"], regex=RUPEE),
                "address": F(css=t["address_css"]),
                "eta": F(css=t["eta_css"], text=t["eta_text"], regex=ETA),
                "payment": F(css=t["payment_css"]),
            },
        },
        "addresses": {"anchors": [], "open": t["addr_open"], "item": L(t["addr_item"], text=r"[0-9]{6}|,"),
                      "fields": {"label": F(css=t["addr_label"]), "text": F(max=200), "selected": t["addr_selected"]},
                      "select_sub": t["addr_select_sub"]},
        "controls": {"advance": advance_tiers, "pay": pay_tiers},
        "result": {"anchors": [], "scalars": {
            "status_text": F(css=t["result_status"]),
            "order_id": F(css="*", text=t["result_id_text"], regex=t["result_id_text"]),
            "eta": F(css=t["eta_css"], text=t["eta_text"], regex=ETA),
            "total": F(css="div, span, p", text=r"^(total|amount paid|paid)\b", regex=RUPEE),
        }, "success_re": t["success_re"], "failure_re": t["failure_re"]},
    }
