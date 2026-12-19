# SPDX-License-Identifier: MIT
"""Intent: money, parsing, freezing, repeat orders. Page content cannot change a frozen intent."""
import copy
import dataclasses
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import shopcore_fakes as K  # noqa: E402,F401  (sets sys.path)
from shop import intent as I  # noqa: E402
from shop.history import HistItem, OrderRecord  # noqa: E402


class Money(unittest.TestCase):
    def test_parse(self):
        for text, want in [("₹1,299.50", 129950), ("Rs. 49", 4900), ("INR 49", 4900), ("49", 4900), (49.5, 4950),
                           ("-₹20", -2000), ("49/-", 4900), (0, 0)]:
            self.assertEqual(I.to_paise(text), want, text)

    def test_rejects_garbage(self):
        for bad in ["", "free", "49.999", "1e3", None, True, float("nan"), float("inf"), "₹", "12 34", 10 ** 12]:
            self.assertIsNone(I.to_paise(bad), repr(bad))

    def test_format(self):
        self.assertEqual(I.format_money(12950), "Rs 129.50")
        self.assertEqual(I.format_money(4900), "Rs 49")
        self.assertEqual(I.format_money(None), "unknown")

    def test_no_float_drift(self):
        self.assertEqual(I.to_paise(0.1 + 0.2), None)   # 0.30000000000000004 is not a price
        self.assertEqual(I.to_paise(19.99), 1999)


class Text(unittest.TestCase):
    def test_clean_text_strips_controls_and_bidi(self):
        s = "Milk‮ evil\x00\n\tline​ end"
        out = I.clean_text(s)
        self.assertNotIn("‮", out)
        self.assertNotIn("\x00", out)
        self.assertNotIn("\n", out)
        self.assertLessEqual(len(I.clean_text("x" * 500, 50)), 50)

    def test_units(self):
        self.assertEqual(I.canonical_unit("1 L"), "1000 ml")
        self.assertEqual(I.canonical_unit("500ml"), "500 ml")
        self.assertEqual(I.canonical_unit("2 kg"), "2000 g")
        self.assertIsNone(I.canonical_unit("bread"))
        self.assertEqual(I.extract_units("Milk 2x500ml"), [("ml", 500.0)])

    def test_quantity_and_unit(self):
        self.assertEqual(I.parse_quantity_unit("2 x amul milk 500 ml"), (2, "amul milk 500 ml", "500 ml"))
        self.assertEqual(I.parse_quantity_unit("3 bread"), (3, "bread", None))
        self.assertEqual(I.parse_quantity_unit("two eggs")[0], 2)
        self.assertEqual(I.parse_quantity_unit("500 ml milk")[0], 1)    # a size, not a count
        self.assertEqual(I.parse_quantity_unit("milk")[0], 1)

    def test_parse_order_text(self):
        p = I.parse_order_text("order 2 amul milk 500 ml and bread from blinkit to my home address")
        self.assertEqual(p.merchant_hint, "blinkit")
        self.assertEqual(p.address_hint, "home")
        self.assertEqual([(q, n) for q, n, _ in p.items], [(2, "amul milk 500 ml"), (1, "bread")])
        p = I.parse_order_text("get 6 eggs, a dozen bananas")
        self.assertEqual(len(p.items), 2)


class Intent(unittest.TestCase):
    def test_valid(self):
        i = K.make_intent()
        self.assertEqual(i.total_quantity(), 3)
        self.assertEqual(i.source, "user_message")

    def test_rejects_bad_fields(self):
        bad = [dict(merchant_origin="http://shop.test"), dict(merchant_origin="https://Shop.test"),
               dict(merchant_origin="https://shop.test/path"), dict(address_handle="home"),
               dict(address_handle="card:visa"), dict(max_total_paise=0), dict(max_total_paise=-5),
               dict(max_total_paise=True), dict(task_id=""), dict(source="page"),
               dict(payment_pref="login:x"), dict(login_handle="card:x")]
        for kw in bad:
            with self.assertRaises(I.IntentError, msg=str(kw)):
                K.make_intent(**kw)

    def test_no_items(self):
        with self.assertRaises(I.IntentError):
            dataclasses.replace(K.make_intent(), items=())

    def test_item_validation(self):
        for kw in (dict(query=""), dict(query="milk", quantity=0), dict(query="milk", quantity=100),
                   dict(query="milk", quantity=True), dict(query="milk", max_unit_price_paise=0)):
            with self.assertRaises(I.IntentError):
                I.ItemSpec(**kw)

    def test_hash_is_stable_and_sensitive(self):
        a, b = K.make_intent(), K.make_intent()
        self.assertEqual(I.intent_hash(a), I.intent_hash(b))
        self.assertNotEqual(I.intent_hash(a), I.intent_hash(K.make_intent(max_total_paise=99999)))
        self.assertNotEqual(I.intent_hash(a), I.intent_hash(K.make_intent(address_handle="addr:work")))


class Freeze(unittest.TestCase):
    def test_frozen_cannot_be_rebound(self):
        f = I.freeze(K.make_intent())
        for attr in ("_intent", "_hash", "intent", "extra"):
            with self.assertRaises(AttributeError):
                setattr(f, attr, 1)
        with self.assertRaises(AttributeError):
            del f._intent

    def test_dataclass_fields_are_immutable(self):
        f = I.freeze(K.make_intent())
        with self.assertRaises(dataclasses.FrozenInstanceError):
            f.intent.max_total_paise = 10 ** 9
        with self.assertRaises(dataclasses.FrozenInstanceError):
            f.intent.items[0].quantity = 50
        with self.assertRaises(TypeError):
            f.intent.items[0] = I.ItemSpec("anything")   # tuple

    def test_tamper_through_object_setattr_is_detected(self):
        f = I.freeze(K.make_intent())
        object.__setattr__(f.intent, "max_total_paise", 10 ** 8)
        with self.assertRaises(I.IntentError):
            f.assert_intact()
        g = I.freeze(K.make_intent())
        object.__setattr__(g.intent.items[0], "quantity", 99)
        with self.assertRaises(I.IntentError):
            g.assert_intact()

    def test_copies_do_not_fork(self):
        f = I.freeze(K.make_intent())
        self.assertIs(copy.copy(f), f)
        self.assertIs(copy.deepcopy(f), f)

    def test_intact_roundtrip(self):
        f = I.freeze(K.make_intent())
        self.assertIs(f.assert_intact(), f.intent)
        self.assertEqual(f.hash, I.intent_hash(f.intent))


class Repeat(unittest.TestCase):
    def record(self):
        return OrderRecord("r1", K.ORIGIN, "Test Shop", (HistItem("Amul Taaza Toned Milk 500 ml", 2, 2700),
                                                         HistItem("Britannia White Bread 400 g", 1, 4500)),
                           9900, "addr:home", status="placed", payment_label="upi:primary")

    def test_derived_from_history_needs_approval(self):
        i = I.intent_from_history(self.record(), task_id="t2", now=K.NOW)
        self.assertEqual(i.source, "history")
        self.assertEqual(i.derived_from, "r1")
        self.assertEqual([x.quantity for x in i.items], [2, 1])
        self.assertEqual(i.max_total_paise, 11400)          # 9900 + 15%, rounded up to the rupee
        self.assertEqual(i.items[0].unit, "500 ml")
        with self.assertRaises(I.IntentError):
            I.freeze(i)
        f = I.freeze(i, approved=True)
        self.assertEqual(f.intent.payment_pref, "upi:primary")

    def test_user_message_needs_no_flag(self):
        I.freeze(K.make_intent())

    def test_explicit_cap_and_no_price(self):
        i = I.intent_from_history(self.record(), task_id="t2", max_total_paise=20000)
        self.assertEqual(i.max_total_paise, 20000)
        r = dataclasses.replace(self.record(), total_paise=0)
        with self.assertRaises(I.IntentError):
            I.intent_from_history(r, task_id="t2")

    def test_describe_has_fixed_keys(self):
        d = I.describe_intent(K.make_intent())
        self.assertEqual(set(d), {"merchant", "origin", "source", "items", "address", "payment", "max_total", "derived_from"})
        self.assertEqual(d["address"], "addr:home")


if __name__ == "__main__":
    unittest.main()
