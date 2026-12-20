# SPDX-License-Identifier: MIT
"""One plain sentence for why an order did not go through: which step, and what the user can do. Never a reason code, never
page text, never silent. Used by the daemon's result handler (``say``) and the order card."""
from __future__ import annotations

import re

from .flow import FlowResult

_STEP = {
    "intent": "starting the order", "merchant_check": "checking the shop", "navigate": "opening the shop", "login": "signing in",
    "search": "finding the product", "add_to_cart": "adding it to the cart", "address": "choosing the delivery address",
    "slot": "choosing a delivery time", "checkout": "opening the cart", "verify": "checking the cart", "confirm": "asking you to confirm",
    "reread": "re-checking the cart", "pay": "paying", "handoff": "waiting for you", "result": "reading the result", "record": "saving the order",
}

# reason (exact or prefix before ':') -> (what happened, what to do)
_WHAT = {
    "page_not_ready": ("the page did not finish loading", "check the shop is open in your browser and try again"),
    "no_search_box": ("I could not find the shop's search box", "search for the item on the page yourself, then ask me again"),
    "model_unavailable": ("my reading of the page is not available right now", "try again in a moment"),
    "model_unclear": ("I could not make sense of the page", "open the shop in your browser and order it there"),
    "product_not_found": ("the product I chose is no longer on the page", "ask me again"),
    "product_moved": ("the product moved on the page while I was adding it", "ask me again"),
    "no_add_control": ("I could not find the button that adds it to the cart", "add it yourself in the browser"),
    "add_had_no_effect": ("I pressed add but the page did not react (it may want a delivery location or a sign-in first)",
                          "set your location or sign in on the page, then ask me again"),
    "quantity_not_reached": ("I could not raise the quantity to what you asked", "set the quantity in the cart yourself"),
    "cart_unreadable": ("I could not read the cart and its total", "open the cart in your browser and check it yourself"),
    "no_pay_control": ("I could not find the pay button", "finish the order in your browser"),
    "no_login_control": ("I could not find how to sign in", "sign in on the page, then ask me again"),
    "origin_refused": ("the shop sent me to a different website, so I stopped", "check the address bar, then ask me again"),
    "origin_mismatch": ("the page moved to a different website, so I stopped", "check the address bar, then ask me again"),
    "login_required": ("you are not signed in to the shop", "sign in on the page, then ask me again"),
    "login_failed": ("the sign-in did not work", "sign in on the page, then ask me again"),
    "login_cancelled": ("the sign-in was not finished", "sign in on the page, then ask me again"),
    "items_over_cap": ("the items cost more than your limit", "raise the limit in the wallet settings or order less"),
    "cart_changed": ("the cart changed or broke a rule", "have a look at the cart in your browser"),
    "over_day_limit": ("this would pass your daily spending limit", "raise the limit in the wallet settings"),
    "pay_not_pressed": ("the pay button was not pressed", "nothing was charged; finish it in your browser"),
    "permit_used": ("the approval had already been used", "nothing was charged; ask me again"),
    "history_unavailable": ("the order history is not available", "try again in a moment"),
    "audit_unavailable": ("the audit log is not available", "check the wallet is running and try again"),
    "internal_error": ("something went wrong inside Nimbus", "try again"),
    "intent_changed": ("the order changed while I was working", "ask me again"),
    "payment_failed": ("the payment did not go through", "try again, or pay in the shop yourself"),
    "too_many_cards": ("the cart kept changing", "have a look at the cart in your browser"),
}


def plain_reason(reason: str, state: str = "") -> tuple[str, str]:
    r = re.sub(r"^driver:", "", str(reason or ""))
    if r.startswith("not_found"):
        return "I could not find that on the shop's page", "check the spelling, or name the brand and size"
    if r.startswith("approval_refused"):
        return "the approval was refused", "nothing was charged; ask me again"
    if r in _WHAT:
        return _WHAT[r]
    if r.startswith("page_"):
        return "the page would not let me do that step", "do it in your browser, then ask me again"
    if r in ("adapter_out_of_date", "adapter_error", "not_supported"):
        return "the page looked different from what I expected", "open the shop in your browser and order it there"
    if r in _WHAT:
        return _WHAT[r]
    if re.fullmatch(r"[a-z_,]{3,80}", r):
        return f"a safety rule stopped it ({r.replace('_', ' ').replace(',', ', ')})", "have a look at the cart in your browser"
    return "something unexpected stopped the order", "check the shop in your browser"


def sentence(result: FlowResult, merchant: str = "") -> str:
    """The one sentence to say for a result that did not place an order ('' when nothing needs saying)."""
    if result.status in ("placed", "cancelled"):
        return ""
    what, todo = plain_reason(result.reason, result.state)
    step = _STEP.get(result.state or "", "")
    shop = f" on {merchant}" if merchant else ""
    if result.status == "unconfirmed":
        return f"I could not confirm the order{shop}: {what}. Check the shop's own orders before trying again."
    at = f" while {step}" if step and step not in ("waiting for you",) else ""
    tail = "Nothing was bought" if result.status in ("failed", "blocked") else ""
    return f"I stopped{shop}{at}: {what}. {tail + '; ' if tail else ''}{todo}.".replace("; .", ".")
