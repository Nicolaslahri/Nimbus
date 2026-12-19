# SPDX-License-Identifier: MIT
"""Fakes for the shop-core tests: a scripted shop (driver), a scripted user (ui), clock and audit. No network, no
browser, no real wallet. Everything here is made-up data."""
import os
import sys
import tempfile
from dataclasses import dataclass, field

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from shop import flow as F  # noqa: E402
from shop.cart import AddressExpectation  # noqa: E402
from shop.confirm import PayGate  # noqa: E402
from shop.history import OrderHistory  # noqa: E402
from shop.intent import ItemSpec, OrderIntent, freeze  # noqa: E402
from shop.policy import Limits, Policy  # noqa: E402

ORIGIN = "https://shop.test"
NOW = 1_780_000_000.0          # fixed wall time
ADDR_TEXT = "Flat 12B, Rose Apartments, MG Road, Pune 411001"
ADDR = AddressExpectation("addr:home", ADDR_TEXT, "Home, Pune 411001")


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class Audit:
    def __init__(self, fail=False):
        self.rows, self.fail = [], fail

    def append(self, action, **f):
        if self.fail:
            raise OSError("disk full")
        self.rows.append((action, f))
        return {}

    def actions(self):
        return [a for a, _ in self.rows]


def catalog():
    return {
        "milk": [
            {"id": "p-milk-500", "title": "Amul Taaza Toned Milk 500 ml", "price": "27", "unit": "500 ml"},
            {"id": "p-milk-1l", "title": "Amul Taaza Toned Milk 1 L", "price": "54", "unit": "1 L"},
            {"id": "p-choc", "title": "Milk Chocolate Bar 40 g", "price": "20"},
        ],
        "bread": [{"id": "p-bread", "title": "Britannia White Bread 400 g", "price": "45"}],
    }


class FakeDriver:
    def __init__(self, origin=ORIGIN):
        self.origin = origin
        self.logged = True
        self.mode = "password"
        self.catalog = catalog()
        self.cart = []                 # raw item dicts
        self.fees = [{"label": "Delivery fee", "amount": 25}, {"label": "Handling fee", "amount": 4}]
        self.extras, self.discounts = [], []
        self.address = ADDR_TEXT
        self.payment = "UPI"
        self.slot = "10-15 min"
        self.total_override = "auto"   # "auto" | None (unreadable) | number
        self.read_hooks = []           # callables(self, n) run before the n-th read_cart (1-based)
        self.reads = 0
        self.calls = []
        self.pay_permits = []
        self.pay_error = None
        self.handoff_kind = "waiting_user_upi"
        self.result = {"status": "placed", "order_id": "ORD123456", "eta": "12 mins"}
        self.on_pay = None
        self.login_ok_after = True

    # navigation and session
    def open(self, origin, ticket):
        self.calls.append(("open", origin, ticket.task_id))

    def current_origin(self):
        return self.origin

    def tab_ref(self):
        return 7, 0

    def logged_in(self):
        return self.logged

    def login_mode(self):
        return self.mode

    def login(self, handle):
        self.calls.append(("login", handle))
        self.logged = self.login_ok_after

    # shopping
    def search(self, query):
        self.calls.append(("search", query))
        for k, v in self.catalog.items():
            if k in query.lower():
                return v
        return []

    def add_to_cart(self, product_id, quantity):
        self.calls.append(("add", product_id, quantity))
        for k, v in self.catalog.items():
            for p in v:
                if p["id"] == product_id:
                    price = float(p["price"])
                    self.cart.append({"name": p["title"], "qty": quantity, "unit_price": price,
                                      "line_total": price * quantity, "id": product_id})
                    return
        raise F.DriverError("no_such_product")

    def set_address(self, handle):
        self.calls.append(("address", handle))

    def choose_slot(self, pref):
        self.calls.append(("slot", pref))
        return self.slot

    def go_to_checkout(self):
        self.calls.append(("checkout",))

    def read_cart(self):
        self.reads += 1
        for h in list(self.read_hooks):
            h(self, self.reads)
        raw = {"items": [dict(i) for i in self.cart], "fees": list(self.fees), "extras": list(self.extras),
               "discounts": list(self.discounts), "address": self.address, "payment": self.payment, "slot": self.slot,
               "eta": "10 mins"}
        comp = (sum(i["line_total"] for i in self.cart) + sum(f["amount"] for f in self.fees)
                + sum(f["amount"] for f in self.extras) - sum(f["amount"] for f in self.discounts))
        raw["total"] = comp if self.total_override == "auto" else self.total_override
        return raw

    def press_pay(self, permit):
        assert isinstance(permit, F.PayPermit), "press_pay needs a PayPermit"
        self.pay_permits.append(permit)
        if self.on_pay:
            self.on_pay(self)
        if self.pay_error:
            raise self.pay_error

    def payment_handoff_kind(self):
        return self.handoff_kind

    def read_result(self):
        return self.result


class FakeUi:
    def __init__(self, yes=True, source="local_ui", ack=None):
        self.yes, self.source, self.ack = yes, source, ack
        self.events = []
        self.cards = []
        self.picks_shown = []
        self.ask_answer = None          # callable(ranked) -> candidate
        self.notice_answer = True
        self.handoff_answer = True
        self.on_confirm = None          # callable(card) run before answering (simulate page changes / delays)
        self.answers = []               # optional queue of UserAnswer

    def show_intent(self, intent):
        self.events.append("intent")

    def merchant_notice(self, origin, name, text):
        self.events.append("notice")
        return self.notice_answer

    def show_pick(self, item, chosen):
        self.picks_shown.append((item.query, chosen.title, chosen.unit_price_paise))

    def ask_pick(self, item, ranked):
        self.events.append("ask_pick")
        return self.ask_answer(ranked) if self.ask_answer else None

    def confirm(self, card):
        self.cards.append(card)
        if self.on_confirm:
            self.on_confirm(card)
        if self.answers:
            return self.answers.pop(0)
        ack = tuple(card.extra_confirms) if self.ack is None else tuple(self.ack)
        return F.UserAnswer(self.yes, self.source, ack)

    def cart_changed(self, findings, reasons):
        self.events.append(("cart_changed", tuple(f.kind.value for f in findings), tuple(reasons)))

    def handoff(self, kind, merchant):
        self.events.append(("handoff", kind))
        return self.handoff_answer

    def show_result(self, result):
        self.events.append(("result", result.status))


def make_intent(items=None, max_total=60000, **kw):
    items = items or (ItemSpec("amul toned milk 500 ml", 2, "500 ml"), ItemSpec("bread", 1))
    d = dict(merchant_name="Test Shop", merchant_origin=ORIGIN, items=tuple(items), address_handle="addr:home",
             max_total_paise=max_total, task_id="t1", login_handle="login:testshop", created_at=NOW)
    d.update(kw)
    return OrderIntent(**d)


class Rig:
    """One order flow wired with fakes. `rig.run()` returns the FlowResult."""

    def __init__(self, tmp=None, intent=None, driver=None, ui=None, limits=None, allowed=(ORIGIN,), history_rows=(),
                 audit=None, address=ADDR, **gate_kw):
        self.tmp = tmp or tempfile.mkdtemp()
        self.clock = Clock()
        self.audit = audit or Audit()
        self.driver = driver or FakeDriver()
        self.ui = ui or FakeUi()
        self.history = OrderHistory(os.path.join(self.tmp, "orders.json"), clock=self.clock)
        for r in history_rows:
            self.history.add(r)
        self.policy = Policy(limits or Limits(), allowed)
        self.gate = PayGate(audit=self.audit, clock=self.clock, wall=self.clock, **gate_kw)
        self.frozen = freeze(intent or make_intent())
        self.events = []
        self.address = address
        self.flow = F.OrderFlow(self.frozen, driver=self.driver, ui=self.ui, policy=self.policy, history=self.history,
                                gate=self.gate, audit=self.audit, address_for=lambda h: self.address,
                                payment_hint=lambda h: "UPI", emit=lambda ev, d: self.events.append((ev, d)),
                                wall=self.clock)

    def run(self):
        return self.flow.run()


def past_order(history, *, total=10000, address="addr:home", status="placed", at=NOW - 86400 * 3, origin=ORIGIN):
    from shop.history import HistItem, OrderRecord
    return OrderRecord(record_id=f"old{int(at)}{total}", merchant_origin=origin, merchant_name="Test Shop",
                       items=(HistItem("Amul Taaza Toned Milk 500 ml", 2, 2700), HistItem("Britannia White Bread 400 g", 1, 4500)),
                       total_paise=total, address_handle=address, status=status, created_at=at, updated_at=at,
                       payment_label="UPI", order_id="OLD1234")
