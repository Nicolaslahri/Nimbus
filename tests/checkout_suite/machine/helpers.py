"""Builders and a scripted fake driver for machine tests. No I/O, no real sites, no real values."""
from __future__ import annotations

import os
import sys
from dataclasses import replace
from decimal import Decimal

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from checkout.intent_ctx import IntentContext, Prefs  # noqa: E402
from checkout.machine import Candidate, Machine, Observation, Recurring  # noqa: E402
from checkout.types import (CartFinding, CartLine, CartSnapshot, Classified, Control, HandoffKind,  # noqa: E402
                            Node, OrderIntent, IntentItem, Semantic)

SECRETS = {"auth.password", "auth.otp", "pay.card.number", "pay.card.cvv", "pay.card.expiry", "pay.card.name"}
FILL = {"auth.password": "wallet", "pay.card.number": "wallet", "pay.card.expiry": "wallet", "pay.card.name": "wallet",
        "pay.card.cvv": "wallet", "pay.upi.vpa": "wallet", "auth.otp": "user", "captcha": "user", "file.prescription": "user"}


def field(nid, sem, *, conf=0.95, itype="text", visible=True, has_value=False, frame_origin="", checked=False,
          label="", nearby="", maxlength=0, readonly=False, kind="field", fill=None, ac=()):
    f = fill or FILL.get(sem) or ("skip" if sem == "unknown" else "intent")
    if sem.startswith("consent."):
        f = "skip"
        itype = "checkbox"
    n = Node(nid=nid, kind=kind, input_type=itype, visible=visible, has_value=has_value, frame_origin=frame_origin,
             checked=checked, label=label or sem, nearby=nearby, maxlength=maxlength, readonly=readonly, autocomplete=tuple(ac))
    sens = "secret" if sem in SECRETS or sem in ("pay.upi.vpa",) else ("pii" if sem.startswith(("addr.", "auth.id")) else "none")
    return Classified(n, Semantic(sem, conf, ("test",), sens, f))


def ctl(nid, kind="advance", label="Continue", conf=0.9, avoid=""):
    return Control(nid=nid, kind=kind, label=label, confidence=conf, avoid_kind=avoid)


def cart(total, *, fees=(), items=(("Milk 500 ml", 2, 30.0),), currency="INR", recurring=False):
    lines = [CartLine(n, q, p, q * p, kind="item") for n, q, p in items]
    for lab, amt, *rest in fees:
        lines.append(CartLine(lab, 1, amt, amt, kind=(rest[0] if rest else "fee"), pre_checked=bool(len(rest) > 1 and rest[1])))
    return CartSnapshot(lines=tuple(lines), total=total, currency=currency, recurring=recurring)


def obs(kind, origin="https://www.blinkit.com", gh="", fields=(), controls=(), cands=(), cart_=None, **kw):
    return Observation(kind=kind, origin=origin, graph_hash=gh or f"{kind}-{len(fields)}-{len(controls)}", classified=tuple(fields),
                       controls=tuple(controls), candidates=tuple(cands), cart=cart_, **kw)


def intent(**kw):
    kw.setdefault("items", (IntentItem("milk", 2, "ml", brand="Amul"),))
    kw.setdefault("max_total", 500.0)
    kw.setdefault("origins", ("https://www.blinkit.com",))
    return OrderIntent(**kw)


def ctx(**kw):
    c = IntentContext(slots={"name": "Test User", "email": "test@example.com", "phone": "9000000000", "flat": "402",
                             "tower": "B", "society": "Green Valley", "street": "MG Road", "city": "Bengaluru",
                             "state": "Karnataka", "pincode": "560001"}, query="amul milk", qty=2)
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def machine(it=None, **kw):
    it = it or intent()
    kw.setdefault("ctx", ctx())
    kw.setdefault("wallet_handles", {"login": "login:blinkit", "card": "card:test"})
    return Machine(it, **kw)


class FakeDriver:
    """Serves scripted stages. A click on a non-avoid control advances the stage; fills mark nodes as having a value."""

    def __init__(self, stages):
        self.stages = list(stages)
        self.i = 0
        self.filled = set()
        self.chosen = set()
        self.unticked = set()
        self.performed = []
        self.settles = 0

    def observe(self):
        o = self.stages[min(self.i, len(self.stages) - 1)]
        cl = tuple(replace(c, node=replace(c.node, has_value=c.node.has_value or c.node.nid in self.filled, checked=c.node.checked and c.node.nid not in self.unticked)) for c in o.classified)
        cd = tuple(replace(c, selected=True) if c.nid in self.chosen else c for c in o.candidates)
        return replace(o, classified=cl, candidates=cd)

    def perform(self, a):
        self.performed.append(a)
        if a.op in ("fill_intent", "fill_wallet"):
            self.filled.add(a.nid)
        if a.op == "click" and a.role == "consent.untick":
            self.unticked.add(a.nid)
        if a.op == "choose":
            self.chosen.add(a.nid)
        if a.op == "click" and a.role == "":
            self.i += 1
            self.filled = set()
            self.chosen = set()
            self.unticked = set()

    def settle(self):
        self.settles += 1

    def clicked(self):
        return [a.nid for a in self.performed if a.op == "click"]
