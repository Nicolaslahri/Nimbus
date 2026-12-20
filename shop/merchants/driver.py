# SPDX-License-Identifier: MIT
"""AdapterDriver: a ``MerchantAdapter`` plus a browser host, shaped like ``shop.flow.Driver``.

The adapter knows *what the page looks like*; the host knows *how to reach the browser* (navigation tickets, the wallet fill
broker, the payment frame). This class glues them and converts the adapter's typed, bounded results to the plain mappings
shop-core parses. It never types, never holds a secret (login goes through the host by handle), and the only way it presses
Pay is ``press_pay(permit)``: the fingerprint captured while the cart was read must still match, the permit's origin must be the
page's origin, and the permit is the caller's single-use proof.
"""
from __future__ import annotations

import hashlib
from typing import Any, Mapping, Optional, Protocol, Sequence

import functools
import re

from .base import (AdapterError, AdapterOutOfDate, Candidate, Executor, MerchantAdapter, NotSupported, OriginMismatch, PayControl, Routine,
                   RoutineFailed, match_address)


class BrowserHost(Protocol):
    def navigate(self, url: str, ticket: Any) -> None: ...
    def executor(self) -> Executor: ...
    def payment_frame_executor(self) -> Optional[Executor]: ...
    def current_origin(self) -> str: ...
    def tab_ref(self) -> "tuple[Optional[int], Optional[int]]": ...
    def fill_login(self, handle: str) -> None: ...  # wallet fill broker: by handle, origin bound; the adapter only opens the form
    def address_query(self, handle: str) -> Mapping[str, str]: ...  # {'label':..,'pincode':..,'line1':..} from the wallet hint (no secrets)


def _reason(e: AdapterError) -> str:
    if isinstance(e, AdapterOutOfDate):
        return "adapter_out_of_date"
    if isinstance(e, OriginMismatch):
        return "origin_refused"
    if isinstance(e, NotSupported):
        return "not_supported"
    if isinstance(e, RoutineFailed):   # the reason can arrive fenced as page text: drop the fence first (engine.clean)
        from .engine import clean as _clean  # noqa: PLC0415
        return "page_" + re.sub(r"[^a-z0-9]+", "_", _clean(e.reason).lower()).strip("_")[:30]
    return "adapter_error"


def _guarded(fn):
    """Adapter failures become ``shop.flow.DriverError`` with a short reason code: no page text, no selector, no exception text."""
    @functools.wraps(fn)
    def wrapper(self, *a, **k):
        try:
            return fn(self, *a, **k)
        except AdapterError as e:
            from ..flow import DriverError  # late import: the adapters work without shop-core
            raise DriverError(_reason(e)) from None
    return wrapper


def candidate_id(c: Candidate) -> str:
    """Stable across navigations and re-renders (refs are not): hash of title and size."""
    return hashlib.sha1("|".join(c.identity).encode()).hexdigest()[:12]


def _rupees(paise: Optional[int]) -> Optional[str]:
    return None if paise is None else f"{paise / 100:.2f}"


class AdapterDriver:
    def __init__(self, adapter: MerchantAdapter, host: BrowserHost):
        self.adapter, self.host = adapter, host
        self._pay: Optional[PayControl] = None

    # ---- shop.flow.Driver
    @_guarded
    def open(self, origin: str, ticket: Any) -> None:
        if origin.lower() not in self.adapter.origins:
            raise AdapterError(f"origin {origin!r} is not a {self.adapter.id} origin")
        self.host.navigate(origin, ticket)
        self._pay = None

    def _cart_executor(self) -> Executor:
        """The executor for a page that shows the cart; opens the cart first when the current page does not."""
        a = self.adapter
        ex = self.host.executor()
        probe = Routine("cart_probe", a._spec("read", anchors=a._rule("cart")["anchors"], lists={}, scalars={}))
        try:
            a.execute(ex, probe)
        except AdapterOutOfDate:
            a.execute(ex, a.r_open_cart())
            ex = self.host.executor()
            a.execute(ex, probe)  # still no cart: out of date, never guess
        return ex

    def current_origin(self) -> str:
        return self.host.current_origin()

    def tab_ref(self) -> "tuple[Optional[int], Optional[int]]":
        return self.host.tab_ref()

    @_guarded
    def logged_in(self) -> bool:
        return self.adapter.login_state(self.host.executor()).logged_in

    def login_mode(self) -> str:
        return "phone_otp" if self.adapter.login_mode == "phone_otp" else "password"

    @_guarded
    def login(self, handle: str) -> None:
        ex = self.host.executor()
        self.adapter.execute(ex, self.adapter.r_open_login())
        self.host.fill_login(handle)
        if self.adapter.login_mode == "phone_otp":
            self.adapter.execute(ex, self.adapter.r_reveal_otp_field())  # the user types the OTP; nothing here reads it

    @_guarded
    def search(self, query: str) -> Sequence[Mapping]:
        self.host.navigate(self.adapter.search_url(query), None)
        return [{"id": candidate_id(c), "title": c.title, "price": _rupees(c.price_paise), "unit": c.unit, "in_stock": c.available}
                for c in self.adapter.search(self.host.executor()) if not c.suspicious]

    @_guarded
    def add_to_cart(self, product_id: str, quantity: int) -> None:
        ex = self.host.executor()
        found = [c for c in self.adapter.search(ex, limit=30) if candidate_id(c) == product_id and c.available and not c.suspicious]
        if len(found) != 1:
            raise RoutineFailed("add_to_cart", "product not found exactly once on this page")
        c = found[0]
        if c.add_from_list or c.in_cart:
            if self.adapter.add_quantity(ex, c, quantity) < quantity:
                raise RoutineFailed("add_to_cart", "quantity not reached")
            return
        # marketplace card without an add button: product page, add once, then the cart is the truth
        self.adapter.execute(ex, self.adapter.r_open_product(c.ref))
        ex = self.host.executor()
        self.adapter.execute(ex, self.adapter.r_product_add())
        if quantity != 1:
            raise RoutineFailed("add_to_cart", "quantity above 1 from a product page is set in the cart")

    @_guarded
    def set_address(self, handle: str) -> None:
        a, ex = self.adapter, self._cart_executor()
        q = dict(self.host.address_query(handle))
        opts = a.list_addresses(ex)
        want = match_address(opts, label=q.get("label"), pincode=q.get("pincode"), line1=q.get("line1"))
        if want is None:
            try:
                a.execute(ex, a.r_open_address_picker())
                ex = self.host.executor()
                opts = a.list_addresses(ex)
                want = match_address(opts, label=q.get("label"), pincode=q.get("pincode"), line1=q.get("line1"))
            except AdapterError:
                want = None
        if want is None:
            raise RoutineFailed("set_address", "no single saved address matches the wallet address")
        if not want.selected:
            a.execute(ex, a.r_select_address(want.ref))

    @_guarded
    def choose_slot(self, preference: Optional[str]) -> Optional[str]:
        if not self.adapter.has_slots:
            return None  # quick commerce: an ETA, read from the cart
        ex = self.host.executor()
        slots = [s for s in self.adapter.list_slots(ex) if s.available]
        if not slots:
            raise RoutineFailed("choose_slot", "no slot available")
        pick = next((s for s in slots if preference and preference.lower() in s.label.lower()), None) or next((s for s in slots if s.selected), slots[0])
        if not pick.selected:
            self.adapter.execute(ex, self.adapter.r_select_slot(pick.ref))
        return pick.label

    @_guarded
    def go_to_checkout(self) -> None:
        ex = self._cart_executor()
        ctl = self.adapter.find_advance_control(ex)
        if ctl.status != "found" or ctl.disabled:
            return  # already past the cart: the pay control is next
        self.adapter.execute(ex, self.adapter.r_press_advance(ctl.ref))

    @_guarded
    def read_cart(self) -> Mapping:
        ex = self._cart_executor()
        cart = self.adapter.read_cart(ex)
        try:  # remember the pay control the user is about to approve
            self._pay = self.adapter.find_pay_control(ex)
        except AdapterError:
            self._pay = None
        discounts = [{"label": f.label, "amount": _rupees(-f.amount_paise), "kind": f.kind} for f in cart.fees if f.amount_paise < 0]
        return {
            "items": [{"name": l.title, "qty": l.qty, "unit_price": _rupees(l.unit_price_paise), "line_total": _rupees(l.line_total_paise),
                       "id": "", "unit": l.unit} for l in cart.lines],
            "fees": [{"label": f.label, "amount": _rupees(f.amount_paise), "kind": f.kind} for f in cart.fees if f.amount_paise >= 0],
            "discounts": discounts, "total": _rupees(cart.total_paise), "address": cart.address_text, "payment": cart.payment_hint,
            "slot": cart.slot_text, "eta": cart.eta_text,
        }

    def press_pay(self, permit: Any) -> None:
        from ..flow import NotClicked  # imported late: shop.flow is optional for the adapters themselves
        from ..confirm import PayPermit
        if not isinstance(permit, PayPermit):                    # only what PayGate.redeem hands out can press Pay
            raise NotClicked("bad_permit")
        ctl = self._pay
        if ctl is None or not ctl.usable:
            raise NotClicked("no_usable_pay_control")
        if permit.origin and permit.origin.lower() != self.host.current_origin().lower():
            raise NotClicked("origin_changed")
        try:
            self.adapter.press_pay(self.host.executor(), ctl)
        except RoutineFailed as e:
            raise NotClicked("pay_refused_" + re.sub(r"[^a-z0-9]+", "_", e.reason.lower())[:30]) from None
        except AdapterError as e:
            raise NotClicked("pay_refused_" + _reason(e)) from None
        finally:
            self._pay = None  # a captured control is good for one press

    @_guarded
    def payment_handoff_kind(self) -> Optional[str]:
        states = []
        frame = self.host.payment_frame_executor()
        for ex, ok in ((self.host.executor(), False), (frame, True)):
            if ex is None:
                continue
            try:
                states.append(self.adapter.handoff_state(ex, payment_frame_ok=ok))
            except AdapterError:
                continue
        for kind, key in (("waiting_user_cvv", "cvv"), ("waiting_user_otp", "otp"), ("waiting_user_upi", "upi")):
            if any(s[key] for s in states):
                return kind
        return None

    @_guarded
    def read_result(self) -> Mapping:
        r = self.adapter.read_result(self.host.executor())
        return {"status": r.status, "order_id": r.order_id, "eta": r.eta_text, "total": None if r.total_paise is None else r.total_paise / 100}
