# SPDX-License-Identifier: MIT
"""Mock shop for Nimbus ordering tests. See ``server.py`` for the hosts, variants and hostile flags.

Usage from another part's tests (repo root must be on sys.path, as the other tests already do):

    from tests.fixtures.mockshop import MockShop, MiniBrowser, openssl_available
    with MockShop() as shop:
        b = MiniBrowser(shop)
        b.goto(shop.url("shop", "/s?q=milk"))
"""
from .adapters import adapter_for  # noqa: F401
from .certs import openssl_available  # noqa: F401
from .minibrowser import FrameExecutor, MiniBrowser  # noqa: F401
from .server import (ADDRESSES, CATALOG, HOST_PAY, HOST_PUNY, HOST_RN, HOST_SHOP, INJECTION, MockShop, money)  # noqa: F401
