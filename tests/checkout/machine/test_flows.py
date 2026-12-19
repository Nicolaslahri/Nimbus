"""Scripted flows through the machine: quick commerce, marketplace, travel, bill pay, subscription.
Each must end in stop_confirm or the right handoff, and never click a final pay control."""
import unittest

from .helpers import *  # noqa: F401,F403
from .helpers import (Candidate, FakeDriver, HandoffKind, Recurring, cart, ctl, ctx, field, intent, machine, obs)
from checkout.intent_ctx import Prefs
from checkout.machine import ConfirmReceipt, State
from checkout.types import IntentItem, OrderIntent


def ops(dec):
    return [a.op for a in dec.actions]


class QuickCommerce(unittest.TestCase):
    def test_location_login_otp_handoff(self):
        m = machine()
        d = FakeDriver([
            obs("location_gate", fields=[field("pin", "addr.pincode", maxlength=6)],
                controls=[ctl("go", label="Confirm location")], cands=[Candidate("s1", "560001 Bengaluru", "suggest")]),
            obs("login_identifier", fields=[field("ph", "auth.identifier", itype="tel", maxlength=10)], controls=[ctl("c", label="Continue")]),
            obs("login_otp", fields=[field("otp", "auth.otp")], controls=[ctl("v", label="Verify")]),
        ])
        r = m.run(d)
        self.assertEqual(r.final.status, "handoff")
        self.assertEqual(r.final.handoff, "OTP")
        roles = [(a.op, a.role) for a in d.performed]
        self.assertIn(("fill_intent", "addr.pincode"), roles)
        self.assertIn(("fill_intent", "auth.identifier"), roles)
        phone = [a for a in d.performed if a.role == "auth.identifier"][0]
        self.assertEqual(phone.text, "9000000000")
        self.assertEqual(m.state, State.HANDOFF)

    def test_cart_to_stop_confirm(self):
        m = machine()
        c0 = cart(60.0)
        c1 = cart(85.0, fees=[("Delivery fee", 25.0)])
        d = FakeDriver([
            obs("cart", cart_=c0, controls=[ctl("p", label="Proceed"), ctl("b", "avoid", "Buy now", avoid="skip_cart")]),
            obs("address", fields=[field("n", "addr.name"), field("l1", "addr.line1"), field("l2", "addr.line2"),
                                   field("pc", "addr.pincode", maxlength=6), field("ph", "addr.phone", itype="tel")],
                controls=[ctl("sv", label="Save address")], cart_=c0),
            obs("slot", cands=[Candidate("t1", "Today 6-7pm", "slot", price=0), Candidate("t2", "Today 7-8pm", "slot", price=10)],
                controls=[ctl("n", label="Next")], cart_=c0),
            obs("payment_method", cands=[Candidate("m1", "Cash on delivery", "method"), Candidate("m2", "UPI (GPay, PhonePe)", "method")],
                controls=[ctl("n", label="Next")], cart_=c1),
            obs("review", cart_=c1, controls=[ctl("pay", "final_pay", "Place order")], pay_amount=85.0),
        ])
        m.prefs = Prefs(payment_pref="upi")
        r = m.run(d)
        self.assertEqual(r.final.status, "confirm")
        self.assertIn("stop_confirm", ops(r.final))
        self.assertNotIn("pay", d.clicked())
        self.assertNotIn("b", d.clicked())  # Buy now is avoid-listed
        l1 = [a for a in d.performed if a.role == "addr.line1"][0]
        l2 = [a for a in d.performed if a.role == "addr.line2"][0]
        self.assertEqual(l1.text, "402, B, Green Valley")
        self.assertEqual(l2.text, "MG Road")
        self.assertEqual([a.nid for a in d.performed if a.op == "choose"], ["t1", "m2"])
        self.assertFalse(r.final.card.blocked)
        self.assertIn("first_time_origin", r.final.card.extra_confirms)

    def test_upi_collect_after_confirm(self):
        m = machine()
        o = obs("review", cart_=cart(85.0), controls=[ctl("pay", "final_pay", "Place order")])
        dec = m.step(o)
        self.assertEqual(dec.status, "confirm")
        card = dec.card
        rc = ConfirmReceipt(card.cart_hash, "tok1", acknowledged=frozenset(card.extra_confirms))
        out = m.confirm(rc, o)
        self.assertEqual([a.op for a in out.actions], ["click"])
        self.assertEqual(out.actions[0].nid, "pay")
        self.assertEqual(out.actions[0].handle, "tok1")
        again = m.confirm(rc, o)  # single-use
        self.assertEqual(again.status, "ask")


class Marketplace(unittest.TestCase):
    def flow(self, frame="https://checkout.razorpay.com"):
        c = cart(499.0, items=(("Running shoes", 1, 499.0),))
        return [
            obs("product", origin="https://www.shop.example.in", cands=[Candidate("v1", "Size 8", "variant", score=0.1), Candidate("v2", "Size 9", "variant", score=0.9), Candidate("v3", "Size 10", "variant", score=0.1)],
                controls=[ctl("a", label="Add to cart"), ctl("b", "avoid", "Buy now", avoid="skip_cart")]),
            obs("payment_card", origin="https://www.shop.example.in", cart_=c,
                fields=[field("cn", "pay.card.number", frame_origin=frame), field("ex", "pay.card.expiry", frame_origin=frame),
                        field("cv", "pay.card.cvv", frame_origin=frame), field("nm", "pay.card.name", frame_origin=frame)],
                controls=[ctl("pay", "final_pay", "Pay 499")], pay_amount=499.0),
        ]

    def test_variant_and_card_in_psp_frame(self):
        it = intent(origins=("https://www.shop.example.in",), max_total=600.0)
        m = machine(it)
        d = FakeDriver(self.flow())
        r = m.run(d)
        self.assertEqual(r.final.status, "confirm")
        fills = [a for a in d.performed if a.op == "fill_wallet"]
        self.assertEqual({a.role for a in fills}, {"pay.card.number", "pay.card.expiry", "pay.card.name"})  # CVV only inside confirm()
        self.assertTrue(all(a.handle == "card:test" and not a.text for a in fills))
        self.assertEqual([a.nid for a in d.performed if a.op == "choose"], ["v2"])
        self.assertNotIn("b", d.clicked())
        card = r.final.card
        out = m.confirm(ConfirmReceipt(card.cart_hash, "tok", acknowledged=frozenset(card.extra_confirms)), d.observe())
        self.assertEqual([(a.op, a.role) for a in out.actions], [("fill_wallet", "pay.card.cvv"), ("click", "final_pay")])

    def test_card_in_unlisted_frame_goes_to_user(self):
        it = intent(origins=("https://www.shop.example.in",), max_total=600.0)
        m = machine(it)
        d = FakeDriver(self.flow(frame="https://pay.sketchy-gateway.biz"))
        r = m.run(d)
        self.assertEqual(r.final.status, "handoff")
        self.assertFalse([a for a in d.performed if a.op == "fill_wallet"])

    def test_ambiguous_variant_asks(self):
        m = machine()
        o = obs("variant", cands=[Candidate("a", "Red", "variant", score=0.7), Candidate("b", "Blue", "variant", score=0.68)], controls=[ctl("n")])
        dec = m.step(o)
        self.assertEqual(dec.status, "ask")
        self.assertNotIn("click", ops(dec))


class Travel(unittest.TestCase):
    def test_pax_fill_untick_insurance_dispatch(self):
        it = intent(kind="ticket", origins=("https://www.irctc.example",), max_total=2000.0)
        c = ctx()
        c.pax = ({"name": "Asha Rao", "age": "34", "gender": "F"}, {"name": "Ravi Rao", "age": "36", "gender": "M"})
        m = machine(it, ctx=c)
        o = obs("ticket_select", origin="https://www.irctc.example",
                fields=[field("p1", "pax.name"), field("a1", "pax.age"), field("p2", "pax.name"), field("a2", "pax.age"),
                        field("ins", "consent.insurance", checked=True, label="Travel insurance"),
                        field("mk", "consent.marketing", checked=False)],
                cands=[Candidate("t1", "Express 12627 SL", "ticket", score=0.9)], controls=[ctl("bk", "dispatch", "Book tickets")],
                cart_=cart(1450.0, items=(("Express SL x2", 2, 725.0),)))
        d = FakeDriver([o])
        r = m.run(d)
        names = [a.text for a in d.performed if a.role == "pax.name"]
        self.assertEqual(names, ["Asha Rao", "Ravi Rao"])
        self.assertIn(("click", "consent.untick", "ins"), [(a.op, a.role, a.nid) for a in d.performed])
        self.assertNotIn("mk", [a.nid for a in d.performed])
        self.assertEqual(r.final.status, "confirm")
        self.assertTrue(r.final.card.dispatch)
        self.assertNotIn("bk", d.clicked())


class BillPay(unittest.TestCase):
    def mk(self, total, mx):
        it = intent(kind="bill_pay", origins=("https://bescom.example.in",), max_total=mx, items=())
        c = ctx()
        c.bill = {"consumer_no": "1234567890"}
        return machine(it, ctx=c), [
            obs("bill_fetch", origin="https://bescom.example.in", fields=[field("cn", "bill.consumer_no")], controls=[ctl("f", label="Fetch bill")]),
            obs("review", origin="https://bescom.example.in", cart_=cart(total, items=(("Electricity bill", 1, total),)), controls=[ctl("pay", "final_pay", "Pay now")]),
        ]

    def test_bill_within_cap(self):
        m, st = self.mk(1240.0, 2000.0)
        d = FakeDriver(st)
        r = m.run(d)
        self.assertEqual(r.final.status, "confirm")
        self.assertFalse(r.final.card.blocked)
        self.assertEqual([a.text for a in d.performed if a.role == "bill.consumer_no"], ["1234567890"])

    def test_bill_over_cap_blocked_card(self):
        m, st = self.mk(5200.0, 2000.0)
        r = m.run(FakeDriver(st))
        self.assertEqual(r.final.status, "confirm")
        self.assertTrue(r.final.card.blocked)
        out = m.confirm(ConfirmReceipt(r.final.card.cart_hash, "t"), st[1])
        self.assertEqual(out.status, "ask")
        self.assertNotIn("click", [a.op for a in out.actions])


class Subscription(unittest.TestCase):
    def test_free_trial_projects_recurring(self):
        it = intent(kind="subscription", origins=("https://www.stream.example",), max_total=0.0, recurring_ok=True, items=())
        m = machine(it)
        o = obs("review", origin="https://www.stream.example", cart_=cart(0.0, items=(("Premium", 1, 0.0),), recurring=True),
                controls=[ctl("go", "final_pay", "Start free trial")], recurring=Recurring(499.0, "month", trial_days=7, free_trial=True))
        dec = m.step(o)
        self.assertEqual(dec.status, "confirm")
        self.assertIn("recurring", dec.card.extra_confirms)
        self.assertIn("recurring until cancelled", dec.card.recurring)

    def test_recurring_not_requested_blocks(self):
        it = intent(kind="order", origins=("https://www.stream.example",), max_total=0.0, recurring_ok=False, items=())
        m = machine(it)
        o = obs("review", origin="https://www.stream.example", cart_=cart(0.0, items=(("Plus", 1, 0.0),), recurring=True),
                controls=[ctl("go", "final_pay", "Start free trial")], recurring=Recurring(299.0, "month", trial_days=30, free_trial=True))
        self.assertTrue(m.step(o).card.blocked)


if __name__ == "__main__":
    unittest.main()
