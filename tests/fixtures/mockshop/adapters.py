# SPDX-License-Identifier: MIT
"""Real merchant adapters pointed at a running mock shop (origins swapped for the mock's ``https://*.test:PORT`` origins)."""
from __future__ import annotations

from shop.merchants.blinkit import Blinkit


def adapter_for(shop):
    """The real Blinkit rules (login, search, cart, bill, address picker, pay control) against the mock shop's markup."""
    return type("MockBlinkit", (Blinkit,), {"origins": (shop.origin("shop"),), "payment_iframe_origins": (shop.origin("pay"),),
                                                  "search_url_tpl": shop.origin("shop") + "/s?q={q}"})()
