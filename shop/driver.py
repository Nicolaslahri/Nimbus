# SPDX-License-Identifier: MIT
"""The real browser driver: ``make_driver(adapter, bridge_call, task_id, wallet, decide=...)`` for ``nimbusd.ShopLink``.

It is ``shop.agent.ModelDriver`` (the model-driven shopper, one code path for every site) over a ``BridgeHost``: a ``BrowserHost``
that reaches the browser only through the authenticated extension bridge. What it can do, and what it cannot:

* navigate with a navigation ticket (the extension grants wallet fills only on origins nimbusd named);
* run merchant routines in the page (``shop.run_routine``). Reads and ordinary clicks need only the ticket. The one routine that
  spends money, ``press``, is sent with a pay token that is minted from a ``PayPermit`` and is refused by the extension without it;
* fill a login by handle through the wallet (nonce from the wallet service, value goes service -> host -> page; this module never
  sees it);
* look up the saved address's masked hint (label, pincode) so the adapter can pick the matching saved address on the page.

No method here returns page text beyond what the adapter bounds, takes a secret, or can press Pay without a permit.
"""
from __future__ import annotations

import re
import urllib.parse
from typing import Any, Callable, Mapping, Optional

from .agent import Decide, ModelDriver
from .generic import GenericShopper
from .merchants.base import AdapterError, RoutineFailed

_PIN = re.compile(r"\b[1-9][0-9]{5}\b")


def _origin(url: str) -> str:
    p = urllib.parse.urlsplit(str(url or ""))
    return f"{p.scheme}://{p.netloc}".lower() if p.scheme and p.netloc else ""


class BridgeHost:
    """``BrowserHost`` over ``bridge_call(op, **kw)`` (the extension bridge). One tab per order."""

    def __init__(self, bridge_call: Callable[..., Any], task_id: str, wallet: Any,
                 mint_pay_token: Optional[Callable[..., str]] = None,
                 approve_item: Optional[Callable[[str, str], bool]] = None) -> None:
        self.call, self.task_id, self.wallet = bridge_call, task_id, wallet
        self.mint = mint_pay_token
        self.approve_item = approve_item     # (handle, host) -> the user's local yes; None means never approved here
        self.tab: Optional[int] = None
        self.url = ""
        self._permit: Any = None

    # ---- BrowserHost
    def navigate(self, url: str, ticket: Any) -> None:
        origins = list(getattr(ticket, "origins", ()) or ()) or ([_origin(url)] if self.tab is None else [])
        kw: dict[str, Any] = {"url": url, "timeout": 30}
        if origins:
            kw.update(ticket_origins=origins, ticket_ttl_s=600)
        if self.tab is None:
            kw["newTab"] = True
        else:
            self.call("switch_tab", tab=self.tab)       # the order's own tab, even if the user clicked elsewhere
        r = self.call("navigate", **kw) or {}
        if isinstance(r.get("tab"), int):
            self.tab = r["tab"]
        self.url = str(r.get("url") or url)

    def _need_tab(self) -> int:
        if self.tab is None:
            raise RoutineFailed("bridge", "no_tab")
        return self.tab

    def executor(self, frame: int = 0) -> "_Executor":
        return _Executor(self, frame)

    def payment_frame_executor(self) -> "Optional[_Executor]":
        """A payment iframe, when the page has one the extension would let a routine run in. None otherwise."""
        try:
            r = self.call("wallet.frames", tab=self._need_tab(), role="cc-number") or {}
        except Exception:  # noqa: BLE001 - no frames list means no payment frame, never a guess
            return None
        for f in r.get("frames") or []:
            if not f.get("is_top") and f.get("verdict") == "ok" and isinstance(f.get("frameId"), int):
                return _Executor(self, f["frameId"])
        return None

    def screenshot(self) -> Optional[str]:
        """A small JPEG of the order's tab as base64, for the step loop when the control list is not enough. None when unavailable."""
        if self.tab is None:
            return None
        try:
            r = self.call("screenshot", tab=self.tab, format="jpeg", quality=45, activate=True) or {}
        except Exception:  # noqa: BLE001
            return None
        img = str(r.get("image") or "")
        if img.startswith("data:") and "," in img:
            img = img.split(",", 1)[1]
        return img if img and len(img) < 700_000 else None

    def follow_new_tab(self) -> bool:
        """A click that opened a new tab on the same site (a popup, a cart or checkout page): carry on in that tab. Only a tab whose
        opener is this order's tab and whose address is on the order's own origin is followed; anything else is left alone."""
        if self.tab is None:
            return False
        try:
            r = self.call("tabs", all=True) or {}
        except Exception:  # noqa: BLE001
            return False
        mine = _origin(self.url)
        for t in r.get("tabs") or []:
            if t.get("openerTabId") == self.tab and isinstance(t.get("id"), int) and t["id"] != self.tab and mine and _origin(str(t.get("url") or "")) == mine:
                self.tab = t["id"]
                self.url = str(t.get("url") or self.url)
                try:
                    self.call("switch_tab", tab=self.tab)
                except Exception:  # noqa: BLE001
                    pass
                return True
        return False

    def current_origin(self) -> str:
        try:
            r = self.call("state", max=1) or {}
            if r.get("url"):
                self.url = str(r["url"])
        except Exception:  # noqa: BLE001 - keep the last known origin; the extension re-checks every op
            pass
        return _origin(self.url)

    def tab_ref(self) -> "tuple[Optional[int], Optional[int]]":
        return (self.tab, 0)

    def fill_login(self, handle: str) -> None:
        """Fill username then password by handle. The adapter has opened the form; the extension picks the fields itself."""
        tab, host = self._need_tab(), (urllib.parse.urlsplit(self.url).hostname or "this page")
        for role in ("username", "password"):
            for attempt in (0, 1):
                try:
                    nonce = self.wallet.call("authorize_fill", handle=handle, role=role, tab=tab, frame=0, task=self.task_id)["nonce"]
                    break
                except RuntimeError as e:
                    if attempt == 0 and "not_approved" in str(e) and self.approve_item is not None and self.approve_item(handle, host):
                        self.wallet.call("approve_items", task=self.task_id, handles=[handle])
                        continue
                    raise RoutineFailed("login", "wallet_" + re.sub(r"[^a-z0-9]+", "_", str(e).lower())[:24].strip("_")) from None
            r = self.call("wallet.fill", nonce=nonce, role=role, frame=0, tab=tab, timeout=20) or {}
            if r.get("ok") is not True:
                if role == "password" and str(r.get("reason")) in ("no_field", "no_candidate"):
                    return          # a username-first form: the password field comes on the next page
                raise RoutineFailed("login", "fill_" + re.sub(r"[^a-z0-9]+", "_", str(r.get("reason") or "refused").lower())[:24])

    def address_query(self, handle: str) -> Mapping[str, str]:
        """What the wallet's masked hint says: label and pincode. The street line is not available to the daemon."""
        h = next((x for x in self.wallet.call("list_hints") if x.get("handle") == handle), None)
        text = str((h or {}).get("text", ""))
        pin = _PIN.search(text)
        label = text.split(",")[0].strip() if "," in text else re.sub(_PIN, "", text).strip()
        q: dict[str, str] = {}
        if label:
            q["label"] = label
        if pin:
            q["pincode"] = pin.group(0)
        return q

    # ---- the one place a pay token is made
    def arm(self, permit: Any) -> None:
        self._permit = permit

    def disarm(self) -> None:
        self._permit = None

    def pay_token(self) -> str:
        p, tab = self._permit, self.tab
        if p is None or tab is None or self.mint is None:
            return ""
        return self.mint(cart_hash=p.cart_hash, total_paise=int(p.total_paise), origin=_origin(self.url) or p.origin, tab=tab, frame=0)


class _Executor:
    def __init__(self, host: BridgeHost, frame: int) -> None:
        self.host, self.frame = host, frame

    def run(self, spec: dict) -> dict:
        h = self.host
        kw: dict[str, Any] = {"tab": h._need_tab(), "frame": self.frame, "spec": spec, "timeout": 20}
        if isinstance(spec, dict) and spec.get("op") == "press":
            tok = h.pay_token()
            if not tok:
                raise RoutineFailed("press", "no_pay_token")
            kw["pay_token"] = tok
        r = h.call("shop.run_routine", **kw)
        if not isinstance(r, dict):
            raise RoutineFailed("bridge", "no_answer")
        if not r.get("ok") and "origin" not in r:        # the extension refused before running anything
            raise RoutineFailed("bridge", str(r.get("reason") or "refused"))
        return r


class ShopDriver(ModelDriver):
    _was_pending = False

    def read_result(self) -> Mapping:
        """After a "waiting for payment" read, the next read first reloads the merchant's own page (the user has approved by
        now). Only a page that passes the adapter's origin check is reloaded: a bank or UPI page elsewhere is left alone."""
        if self._was_pending:
            self._was_pending = False
            if _origin(self.host.url) in self.adapter.origins and self.host.current_origin() in self.adapter.origins:
                self.host.navigate(self.host.url, None)
        r = super().read_result()
        self._was_pending = str(r.get("status", "")).lower() == "pending"
        return r

    def press_pay(self, permit: Any) -> None:
        self.host.arm(permit)
        try:
            super().press_pay(permit)
        finally:
            self.host.disarm()


def _no_model(system: str, note: dict) -> dict:
    raise RuntimeError("no model is connected to shop with")


def make_driver(adapter: GenericShopper, bridge_call: Callable[..., Any], task_id: str, wallet: Any, *,
                mint_pay_token: Optional[Callable[..., str]] = None, approve_item: Optional[Callable[[str, str], bool]] = None,
                decide: Optional[Decide] = None, login_handle: str = "",
                progress: Optional[Callable[[int, int, str], None]] = None) -> ShopDriver:
    return ShopDriver(adapter, BridgeHost(bridge_call, task_id, wallet, mint_pay_token, approve_item), decide or _no_model,
                      login_handle=login_handle or "", progress=progress)


__all__ = ["BridgeHost", "ShopDriver", "make_driver", "AdapterError"]
