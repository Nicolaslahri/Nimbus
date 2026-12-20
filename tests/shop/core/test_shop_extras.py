"""r65: the cart already holds things the order did not ask for (left from before, or added by the shop). Only extra lines or
higher quantities, nothing else wrong: one numbered question (remove / keep and order everything / stop). Any other finding
still stops. Nothing is paid without the final card's Pay, and that card lists every item and the full total."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.dirname(__file__))
import shopcore_fakes as K  # noqa: E402
from shop import flow as F  # noqa: E402
from shop.cart import ExtraLine, FindingKind, extras_only, find_extras, parse_snapshot  # noqa: E402

BISCUIT = {"name": "Parle-G Biscuits 200 g", "qty": 2, "unit_price": 10.0, "line_total": 20.0, "id": "p-biscuit"}


class Driver(K.FakeDriver):
    def __init__(self, extra=BISCUIT, fail_remove=False):
        super().__init__()
        self.extra, self.fail_remove, self.removed = dict(extra) if extra else None, fail_remove, []
        self.read_hooks.append(lambda d, n: d.cart.append(dict(d.extra)) if n == 1 and d.extra else None)

    def remove_from_cart(self, name, quantity, whole_line):
        self.removed.append((name, quantity, whole_line))
        if self.fail_remove:
            raise F.DriverError("no_remove_control")
        for ln in list(self.cart):
            if ln["name"] == name:
                if whole_line or ln["qty"] <= quantity:
                    self.cart.remove(ln)
                else:
                    ln["qty"] -= quantity
                    ln["line_total"] = ln["qty"] * ln["unit_price"]


class Ui(K.FakeUi):
    def __init__(self, answers=("keep",), **kw):
        super().__init__(**kw)
        self.extra_answers, self.asked = list(answers), []

    def ask_extras(self, extras):
        self.asked.append(tuple(extras))
        self.events.append("ask_extras")
        return self.extra_answers.pop(0) if self.extra_answers else None


def rig(answers=("keep",), driver=None, ui=None, **kw):
    return K.Rig(driver=driver or Driver(), ui=ui or Ui(answers), **kw)


def lines(card):
    return {l.name: l.quantity for l in card.lines}


class AskTests(unittest.TestCase):
    def test_extra_line_asks_one_question_with_name_quantity_and_price(self):
        r = rig(("stop",))
        res = r.run()
        self.assertEqual(len(r.ui.asked), 1)
        ex = r.ui.asked[0]
        self.assertEqual([(e.name, e.quantity, e.price_paise, e.whole_line) for e in ex], [("Parle-G Biscuits 200 g", 2, 2000, True)])
        self.assertEqual((res.status, res.reason), ("blocked", "cart_changed"))
        self.assertEqual(r.ui.cards, [])
        self.assertEqual(r.driver.pay_permits, [])

    def test_higher_quantity_of_an_asked_item_is_a_surplus_extra(self):
        d = Driver(extra=None)
        d.read_hooks.append(lambda drv, n: [ln.update(qty=3, line_total=135.0) for ln in drv.cart if ln["id"] == "p-bread"] if n == 1 else None)
        r = rig(("stop",), driver=d)
        r.run()
        ex = r.ui.asked[0]
        self.assertEqual([(e.name, e.quantity, e.cart_quantity, e.whole_line) for e in ex], [("Britannia White Bread 400 g", 2, 3, False)])

    def test_stop_and_no_answer_stop_as_before(self):
        for ans in (("stop",), ()):
            r = rig(ans)
            res = r.run()
            self.assertEqual((res.status, res.reason), ("blocked", "cart_changed"))
            self.assertIn("extra_item", {f.kind.value for f in res.findings})
            self.assertEqual(r.driver.removed, [])

    def test_ui_without_the_question_keeps_todays_stop(self):
        r = K.Rig(driver=Driver(), ui=K.FakeUi())
        res = r.run()
        self.assertEqual((res.status, res.reason), ("blocked", "cart_changed"))

    def test_another_blocking_finding_alongside_an_extra_still_stops_without_asking(self):
        d = Driver()
        d.fees.append({"label": "Surprise surcharge xyz", "amount": 40})
        r = rig(driver=d)
        res = r.run()
        self.assertEqual(res.status, "blocked")
        self.assertEqual(r.ui.asked, [])
        self.assertTrue({"extra_item", "unexpected_fee"} <= {f.kind.value for f in res.findings})

    def test_price_change_with_an_extra_still_stops_without_asking(self):
        d = Driver()
        d.read_hooks.append(lambda drv, n: [ln.update(unit_price=99.0, line_total=198.0) for ln in drv.cart if ln["id"] == "p-bread"] if n == 1 else None)
        r = rig(driver=d)
        res = r.run()
        self.assertEqual(res.status, "blocked")
        self.assertEqual(r.ui.asked, [])

    def test_find_extras_helpers(self):
        d = Driver()
        d.cart.append(dict(BISCUIT))
        snap = parse_snapshot(d.read_cart(), origin=K.ORIGIN)
        intent = K.make_intent()
        ex = find_extras(intent, snap, {})
        self.assertTrue(ex and all(isinstance(e, ExtraLine) for e in ex))
        self.assertFalse(extras_only(()))


class RemoveTests(unittest.TestCase):
    def test_remove_takes_the_extra_out_reverifies_and_card_has_only_the_asked_items(self):
        r = rig(("remove",))
        res = r.run()
        self.assertEqual(res.status, "placed", res)
        self.assertEqual(r.driver.removed, [("Parle-G Biscuits 200 g", 2, True)])
        self.assertEqual(len(r.ui.cards), 1)
        self.assertNotIn("Parle-G Biscuits 200 g", lines(r.ui.cards[0]))
        self.assertEqual(len(r.driver.pay_permits), 1)
        self.assertEqual(r.ui.asked.__len__(), 1)

    def test_remove_of_surplus_units_uses_the_surplus_count(self):
        d = Driver(extra=None)
        d.read_hooks.append(lambda drv, n: [ln.update(qty=3, line_total=135.0) for ln in drv.cart if ln["id"] == "p-bread"] if n == 1 else None)
        r = rig(("remove",), driver=d)
        res = r.run()
        self.assertEqual(res.status, "placed", res)
        self.assertEqual(d.removed, [("Britannia White Bread 400 g", 2, False)])
        self.assertEqual(lines(r.ui.cards[0])["Britannia White Bread 400 g"], 1)

    def test_removal_that_fails_says_so_and_stops(self):
        r = rig(("remove",), driver=Driver(fail_remove=True))
        res = r.run()
        self.assertEqual((res.status, res.reason), ("blocked", "extras_not_removed"))
        self.assertIn(("cart_changed", ("extra_item",), ("extras_not_removed",)), r.ui.events)
        self.assertEqual((r.ui.cards, r.driver.pay_permits), ([], []))

    def test_driver_without_a_remove_call_stops(self):
        r = rig(("remove",), driver=type("D", (K.FakeDriver,), {"__init__": lambda s: (K.FakeDriver.__init__(s), s.read_hooks.append(
            lambda d, n: d.cart.append(dict(BISCUIT)) if n == 1 else None))[0]})())
        res = r.run()
        self.assertEqual((res.status, res.reason), ("blocked", "extras_not_removed"))

    def test_removal_that_did_nothing_does_not_reach_a_card(self):
        d = Driver()
        d.remove_from_cart = lambda name, q, whole: None            # clicked, but the cart did not change
        r = rig(("remove", "remove"), driver=d)
        res = r.run()
        self.assertEqual(res.status, "blocked")
        self.assertEqual((r.ui.cards, d.pay_permits), ([], []))
        self.assertLessEqual(len(r.ui.asked), F.MAX_EXTRA_ASKS)


class KeepTests(unittest.TestCase):
    def test_keep_puts_every_item_and_the_full_total_on_the_card(self):
        r = rig(("keep",))
        res = r.run()
        self.assertEqual(res.status, "placed", res)
        card = r.ui.cards[0]
        self.assertEqual(lines(card), {"Amul Taaza Toned Milk 500 ml": 2, "Britannia White Bread 400 g": 1, "Parle-G Biscuits 200 g": 2})
        self.assertEqual(card.total_paise, (2 * 2700 + 4500 + 2000 + 25 * 100 + 4 * 100))
        self.assertEqual(r.driver.removed, [])
        self.assertEqual(r.flow.approved_extras, ["Parle-G Biscuits 200 g x2 (Rs 20)"])

    def test_kept_extras_are_part_of_the_frozen_intent_and_the_card_binds_to_it(self):
        r = rig(("keep",))
        r.run()
        intent = r.flow.frozen.intent
        self.assertEqual([(i.query, i.quantity) for i in intent.items][-1], ("Parle-G Biscuits 200 g", 2))
        self.assertEqual(r.ui.cards[0].intent_hash, r.flow.frozen.hash)
        self.assertNotEqual(r.flow.frozen.hash, r.frozen.hash)

    def test_pay_token_is_bound_to_the_final_cart_hash(self):
        r = rig(("keep",))
        res = r.run()
        self.assertEqual(res.status, "placed")
        card = r.ui.cards[0]
        self.assertEqual([p.cart_hash for p in r.driver.pay_permits], [card.cart_hash])
        self.assertEqual(r.driver.pay_permits[0].total_paise, card.total_paise)

    def test_cart_changing_after_the_card_is_not_paid(self):
        r = rig(("keep",))
        r.ui.on_confirm = lambda card: r.driver.cart.append({"name": "Surprise Gift 1 pc", "qty": 1, "unit_price": 5.0, "line_total": 5.0, "id": "p-gift"})
        res = r.run()
        self.assertNotEqual(res.status, "placed")
        self.assertEqual(r.driver.pay_permits, [])

    def test_higher_quantity_kept_raises_that_items_quantity(self):
        d = Driver(extra=None)
        d.read_hooks.append(lambda drv, n: [ln.update(qty=3, line_total=135.0) for ln in drv.cart if ln["id"] == "p-bread"] if n == 1 else None)
        r = rig(("keep",), driver=d)
        res = r.run()
        self.assertEqual(res.status, "placed", res)
        self.assertEqual(lines(r.ui.cards[0])["Britannia White Bread 400 g"], 3)
        self.assertEqual(r.flow.frozen.intent.items[1].quantity, 3)

    def test_keeping_pushes_the_total_over_the_cap_stops(self):
        r = K.Rig(driver=Driver(), ui=Ui(("keep",)), intent=K.make_intent(max_total=10500))
        res = r.run()
        self.assertEqual(res.status, "blocked")
        self.assertIn("total_over_cap", ",".join(f.kind.value for f in res.findings))
        self.assertEqual(r.driver.pay_permits, [])


class ChangedAfterAnswerTests(unittest.TestCase):
    def test_extra_that_grows_after_keep_is_asked_again(self):
        d = Driver()
        d.read_hooks.append(lambda drv, n: [ln.update(qty=5, line_total=50.0) for ln in drv.cart if ln["id"] == "p-biscuit"] if n == 2 else None)
        r = rig(("keep", "stop"), driver=d)
        res = r.run()
        self.assertEqual(len(r.ui.asked), 2)
        self.assertEqual((r.ui.asked[1][0].quantity, r.ui.asked[1][0].cart_quantity), (3, 5))   # 5 in the cart, 2 already kept
        self.assertEqual((res.status, res.reason), ("blocked", "cart_changed"))
        self.assertEqual(d.pay_permits, [])

    def test_new_extra_appearing_after_remove_is_reverified_and_asked(self):
        d = Driver()
        d.read_hooks.append(lambda drv, n: drv.cart.append({"name": "Surprise Gift 1 pc", "qty": 1, "unit_price": 5.0, "line_total": 5.0, "id": "p-gift"}) if n == 2 else None)
        r = rig(("remove", "keep"), driver=d)
        res = r.run()
        self.assertEqual(res.status, "placed", res)
        self.assertEqual(len(r.ui.asked), 2)
        self.assertEqual(lines(r.ui.cards[0]).get("Surprise Gift 1 pc"), 1)
        self.assertNotIn("Parle-G Biscuits 200 g", lines(r.ui.cards[0]))

    def test_questions_per_order_are_capped(self):
        d = Driver()
        for k in (2, 3, 4):
            d.read_hooks.append(lambda drv, n, k=k: drv.cart.append({"name": f"Extra {k} 1 pc", "qty": 1, "unit_price": 5.0, "line_total": 5.0, "id": f"x{k}"}) if n == k else None)
        r = rig(("keep", "keep", "keep"), driver=d)
        res = r.run()
        self.assertEqual(res.status, "blocked")
        self.assertEqual(len(r.ui.asked), F.MAX_EXTRA_ASKS)
        self.assertEqual(d.pay_permits, [])


if __name__ == "__main__":
    unittest.main()
