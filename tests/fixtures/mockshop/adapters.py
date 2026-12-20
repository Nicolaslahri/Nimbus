# SPDX-License-Identifier: MIT
"""The model-driven shopper's identity (``GenericShopper``) pointed at a running mock shop (origins are ``https://*.test:PORT``)."""
from __future__ import annotations

from shop.generic import GenericShopper


def adapter_for(shop):
    """A GenericShopper for the mock shop's origin; its payment frame is the mock's cross-origin pay host."""
    return type("MockShopper", (GenericShopper,), {"payment_iframe_origins": (shop.origin("pay"),)})(shop.origin("shop"))
