# SPDX-License-Identifier: MIT
"""Non-selector facts about shops Nimbus has met: display name, exact origins, a search URL template, login mode.

These are *hints*, never page knowledge. There is no CSS selector, class name or markup assumption here: every shop,
listed or not, is shopped by the model-driven shopper (``shop.generic`` + ``shop.agent``) from the page's own controls.
A hint only gives (a) the exact origins the origin check accepts for that name ("Blinkit" -> blinkit.com, not a
look-alike), (b) a shortcut to the search page when the shop has a plain search URL, (c) how people usually sign in.
A wrong hint can only make an order stop sooner; it cannot widen what a routine may do.
"""
from __future__ import annotations

from dataclasses import dataclass

_PSP = ("https://api.razorpay.com", "https://checkout.razorpay.com", "https://sdk.juspay.in", "https://api.juspay.in")


@dataclass(frozen=True)
class SiteHint:
    id: str
    name: str
    origins: tuple[str, ...]
    search_url_tpl: str = ""
    login_mode: str = "phone_otp"          # phone_otp | password | password_or_otp
    path_prefixes: tuple[str, ...] = ("/",)
    payment_iframe_origins: tuple[str, ...] = _PSP
    kind: str = "quick_commerce"
    has_slots: bool = False
    aliases: tuple[str, ...] = ()


SITES: tuple[SiteHint, ...] = (
    SiteHint("blinkit", "Blinkit", ("https://blinkit.com", "https://www.blinkit.com"), "https://blinkit.com/s/?q={q}"),
    SiteHint("zepto", "Zepto", ("https://www.zeptonow.com", "https://zeptonow.com", "https://www.zepto.com", "https://zepto.com"),
             "https://www.zeptonow.com/search?query={q}"),
    SiteHint("instamart", "Swiggy Instamart", ("https://www.swiggy.com", "https://swiggy.com"),
             "https://www.swiggy.com/instamart/search?custom_back=true&query={q}", path_prefixes=("/instamart",),
             payment_iframe_origins=_PSP + ("https://secure.payu.in",), aliases=("swiggy instamart", "swiggy")),
    SiteHint("amazon_in", "Amazon.in", ("https://www.amazon.in", "https://amazon.in"), "https://www.amazon.in/s?k={q}",
             login_mode="password_or_otp", kind="marketplace", has_slots=True, aliases=("amazon", "amazon.in"),
             payment_iframe_origins=("https://apx-security.amazon.in", "https://www.amazon.in")),
    SiteHint("flipkart", "Flipkart", ("https://www.flipkart.com", "https://flipkart.com"), "https://www.flipkart.com/search?q={q}",
             login_mode="password_or_otp", kind="marketplace", has_slots=True,
             payment_iframe_origins=("https://www.flipkart.com", "https://api.razorpay.com", "https://sdk.juspay.in", "https://secure.payu.in")),
)

BY_ID = {s.id: s for s in SITES}
