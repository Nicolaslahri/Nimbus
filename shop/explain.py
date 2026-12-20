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
    "no_pick": ("no product was picked", "ask me again and say which one you want"),
    "pick_not_offered": ("the product picked was not one of the options I showed", "ask me again"),
    "total_unreadable": ("I could not read the total on the page", "open the cart in your browser and check it yourself"),
    "history_unreadable": ("the order history could not be read", "try again in a moment"),
    "over_hard_order_limit": ("this is over the highest amount you allow for one order", "raise the limit in the wallet settings or order less"),
    "over_hard_day_limit": ("this would pass the highest amount you allow in a day", "raise the limit in the wallet settings"),
    "snapshot_changed": ("the cart changed while I was checking it", "ask me again"),
    "user_declined": ("you said no", "nothing was charged"),
    "extras_not_removed": ("I could not remove the extra items from the cart", "remove them in your browser, then ask me again"),
    "extras_not_acceptable": ("I could not add the extra items to the order", "check the cart in your browser"),
    "extra_item": ("the cart has an item you did not ask for", "check the cart in your browser"),
    "higher_quantity": ("the cart has more of an item than you asked for", "check the cart in your browser"),
    "lower_quantity": ("the cart has fewer of an item than you asked for", "check the cart in your browser"),
    "missing_item": ("an item you asked for is not in the cart", "ask me again"),
    "substituted_product": ("the shop swapped a product for a different one", "check the cart in your browser"),
    "price_changed": ("a price changed", "ask me again to see the new price"),
    "line_math": ("the cart's numbers did not add up", "check the cart in your browser"),
    "unexpected_fee": ("the cart has a fee I did not expect", "check the cart in your browser"),
    "fees_high": ("the fees are higher than usual", "check the cart in your browser"),
    "tip_added": ("a tip was added to the cart", "remove it in your browser, then ask me again"),
    "donation_added": ("a donation was added to the cart", "remove it in your browser, then ask me again"),
    "addon_added": ("an add-on was added to the cart", "remove it in your browser, then ask me again"),
    "coupon_applied": ("a coupon was applied that you did not ask for", "check the cart in your browser"),
    "total_over_cap": ("the total is over the limit for one order", "order less, or raise the limit in the wallet settings"),
    "total_mismatch": ("the total did not match the items", "check the cart in your browser"),
    "address_mismatch": ("the delivery address is not the one I expected", "check the address in your browser"),
    "address_unverified": ("I could not confirm the delivery address", "check the address in your browser"),
    "empty_cart": ("the cart is empty", "ask me again"),
    "user_cancelled": ("you stopped it", "nothing was charged"),
    "no_answer": ("I did not hear back from you in time", "ask me again"),
    "no_pay_token": ("the payment step was not approved", "ask me again"),
    "no_tab": ("the shop tab is not open any more", "ask me again"),
    "ai_step_limit": ("I went through many steps on the page and did not reach the end", "finish it in your browser"),
    "ai_slow": ("my reading of the page took too long", "try again in a moment"),
    "ai_stuck": ("I got stuck on the same page", "finish that step in your browser, then ask me again"),
    "ai_pay_attempts": ("I kept reaching for the pay button, which only you can press", "nothing was charged; finish it in your browser"),
}


def plain_reason(reason: str, state: str = "") -> tuple[str, str]:
    r = re.sub(r"^driver:", "", str(reason or ""))
    if r.startswith("site_says:"):
        said = r.split(":", 1)[1].strip().rstrip(".")
        return f"the shop says \u201c{said}\u201d", "it is in your cart; try again later or finish it in your browser"
    if r.startswith("ai_stop:"):
        said = r.split(":", 1)[1].strip().rstrip(".")
        return f"I had to stop: {said}", "do that step in your browser, then ask me again"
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
        return "a safety rule stopped it", "have a look at the cart in your browser"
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


TITLE_STOPPED = "Order stopped"
TITLE_PAYMENT = "Payment did not complete"

# Reasons that can only happen once Pay was pressed. Every other failure ends before any payment was attempted.
_PAYMENT_REASONS = frozenset({"payment_failed"})


def title(result: FlowResult) -> str:
    """Card title for an order that did not place. "Payment did not complete" only when a payment was really attempted;
    a failure before payment (page, search, cart, verify) is "Order stopped"."""
    if result.status == "cancelled":
        return "Stopped"
    if result.status == "unconfirmed":
        return "Not sure it went through"
    r = re.sub(r"^driver:", "", str(result.reason or ""))
    if r in _PAYMENT_REASONS or result.state in ("pay", "handoff", "result", "record"):
        return TITLE_PAYMENT
    return TITLE_STOPPED
