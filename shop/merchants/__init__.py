# SPDX-License-Identifier: MIT
"""Merchant adapters: selectors and heuristics that run as extension-side DOM routines."""
from __future__ import annotations

from urllib.parse import urlsplit

from .base import (AdapterError, AdapterOutOfDate, CartRead, Candidate, MerchantAdapter, NotSupported, OriginMismatch,  # noqa: F401
                   PageContext, PayControl, PickResult, RoutineFailed, WantedItem, match_address, parse_money, pick)

_REGISTRY: dict[str, type[MerchantAdapter]] = {}


def _load() -> None:
    from .amazon_in import AmazonIn
    from .blinkit import Blinkit
    from .flipkart import Flipkart
    from .instamart import Instamart
    from .zepto import Zepto
    for cls in (Blinkit, Zepto, Instamart, AmazonIn, Flipkart):
        _REGISTRY[cls.id] = cls


def all_adapters() -> list[MerchantAdapter]:
    if not _REGISTRY:
        _load()
    return [c() for c in _REGISTRY.values()]


def get_adapter(merchant_id: str) -> MerchantAdapter | None:
    if not _REGISTRY:
        _load()
    c = _REGISTRY.get(merchant_id)
    return c() if c else None


def adapter_for_origin(url_or_origin: str) -> MerchantAdapter | None:
    """Exact origin match only. Look-alikes, punycode hosts, http and unknown hosts get None (shop.generic handles those)."""
    u = urlsplit(url_or_origin)
    origin = f"{u.scheme}://{u.netloc}".lower()
    for a in all_adapters():
        if a.allows_origin(origin, u.path or "/", True):
            return a
    return None
