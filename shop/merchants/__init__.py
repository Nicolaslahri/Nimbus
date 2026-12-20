# SPDX-License-Identifier: MIT
"""Merchant identity: exact origins, look-alike checks and the shop primitives (``base``) the model-driven shopper uses.

There are no per-site adapters. ``sites.SITES`` holds only non-selector hints (name, origins, search URL, login mode)."""
from __future__ import annotations

from urllib.parse import urlsplit

from .base import (AdapterError, AdapterOutOfDate, CartRead, Candidate, MerchantAdapter, NotSupported, OriginMismatch,  # noqa: F401
                   PageContext, PayControl, PickResult, RoutineFailed, WantedItem, match_address, parse_money, pick)
from .sites import BY_ID, SITES, SiteHint  # noqa: F401


class KnownSite(MerchantAdapter):
    """A named shop as pure identity: the origins its name stands for. It has no rules, so it can read nothing."""

    def __init__(self, hint: SiteHint):
        self.hint = hint
        self.id, self.name, self.kind = hint.id, hint.name, hint.kind
        self.origins, self.path_prefixes = hint.origins, hint.path_prefixes
        self.payment_iframe_origins, self.login_mode, self.has_slots = hint.payment_iframe_origins, hint.login_mode, hint.has_slots
        self.search_url_tpl = hint.search_url_tpl
        super().__init__()


def all_adapters() -> list[MerchantAdapter]:
    return [KnownSite(h) for h in SITES]


def get_adapter(merchant_id: str) -> MerchantAdapter | None:
    h = BY_ID.get(merchant_id)
    return KnownSite(h) if h else None


def adapter_for_origin(url_or_origin: str) -> MerchantAdapter | None:
    """Exact origin match only. Look-alikes, punycode hosts, http and unknown hosts get None (shop.generic handles those)."""
    u = urlsplit(url_or_origin)
    origin = f"{u.scheme}://{u.netloc}".lower()
    for a in all_adapters():
        if a.allows_origin(origin, u.path or "/", True):
            return a
    return None
