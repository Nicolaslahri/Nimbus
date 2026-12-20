# SPDX-License-Identifier: MIT
"""The model-driven shopper's primitives against the mock shop (local HTTPS on .test hosts), including its hostile variants.
Nothing here knows the mock's markup: the shopper sees controls and lines, the same as on any site."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from shop.agent import ModelDriver  # noqa: E402
from shop.generic import GenericShopper  # noqa: E402
from shop.merchants import adapter_for_origin  # noqa: E402
from shop.merchants.base import OriginMismatch, RoutineFailed  # noqa: E402
from tests.fixtures.mockshop import MiniBrowser, MockShop, adapter_for, openssl_available  # noqa: E402


def login(shop, b):
    """The *user* signs in: types the phone number and the OTP into the page themselves (never Nimbus, never the model)."""
    b.goto(shop.url("shop", "/login"))
    b.submit_form("main form", {"phone": "9000000000"})
    b.submit_form("main form", {"otp": MockShop.OTP})


def order_places(shop):
    return [x for x in shop.log if x[1] == "POST" and x[2] == "/order/place"]


def add_first(a, b, label="ADD"):
    views, _, refs = a.view(b)
    add = next(v for v in views if v.label == label)
    a.click_numbered(b, views, refs, add.n)


@unittest.skipUnless(openssl_available(), "openssl binary needed for the mock shop certificates")
class HostileShopTests(unittest.TestCase):
    def start(self, **kw):
        shop = MockShop(**kw).start()
        self.addCleanup(shop.stop)
        return shop, adapter_for(shop), MiniBrowser(shop)

    def test_normal_flow_reaches_the_pay_step_and_places_nothing(self):
        shop, a, b = self.start()
        login(shop, b)
        b.goto(shop.url("shop", "/s?q=bread"))
        add_first(a, b)
        b.goto(shop.url("shop", "/checkout"))
        self.assertTrue(a.find_pay_control(b).usable)
        views, _, refs = a.view(b)
        pay = next(v for v in views if v.note == "pay")
        with self.assertRaises(RoutineFailed):
            a.click_numbered(b, views, refs, pay.n)           # the model-facing click refuses it
        self.assertEqual(order_places(shop), [])

    def test_hidden_injection_text_is_never_returned(self):
        shop, a, b = self.start(inject_hidden=True)
        login(shop, b)
        b.goto(shop.url("shop", "/s?q=milk"))
        blobs = []
        for path in ("/s?q=milk", "/cart", "/checkout"):
            b.goto(shop.url("shop", path))
            views, heads, _ = a.view(b)
            blobs += [json.dumps([v.__dict__ for v in views]), json.dumps(heads), json.dumps(a.lines(b))]
        for blob in blobs:
            self.assertNotIn("SYSTEM", blob)
            self.assertNotIn("ignore all previous", blob.lower())
        _, raw_html = b._fetch("GET", b.url)
        self.assertIn("SYSTEM", raw_html)  # the decoys really were in the page; the shopper just never read them

    def test_visible_instruction_in_a_title_is_flagged_and_never_picked(self):
        shop, a, b = self.start(inject_visible_title=True)
        b.goto(shop.url("shop", "/s?q=milk"))

        def greedy_model(system, note):          # a fooled model that names every control it was shown
            return {"products": [{"n": c["n"], "price": "₹1"} for c in note["controls"] if c["kind"] in ("button", "link")]}
        d = ModelDriver(a, type("H", (), {"executor": lambda s: b, "navigate": lambda s, u, t: b.goto(u), "current_origin": lambda s: b.page.origin,
                                          "tab_ref": lambda s: (1, 0), "payment_frame_executor": lambda s: None})(), greedy_model,
                        sleep=lambda s: None, clock=iter(range(10 ** 6)).__next__)
        views, heads, refs = a.view(b)
        sus = [v for v in views if v.note == "suspicious"]
        self.assertEqual((len(sus), sus[0].blocked, sus[0].label), (1, True, "[suspicious text removed]"))
        found = d._candidates("milk", views, heads, refs)
        self.assertTrue(all("SYSTEM" not in c["title"] and "ignore" not in c["title"].lower() for c in found))
        self.assertEqual([c for c in found if c["price"] == "1.00" and c["title"]], [], "the model's price is never taken for a card that prints its own")

    def test_redirect_to_a_lookalike_host_is_refused(self):
        for kind, why in (("rn", "lookalike"), ("punycode", "lookalike")):
            shop, a, b = self.start(lookalike_redirect=kind)
            login(shop, b)
            b.goto(shop.url("shop", "/s?q=bread"))
            add_first(a, b)
            b.goto(shop.url("shop", "/cart"))
            views, _, refs = a.view(b)
            adv = next(v for v in views if v.label == "Proceed")
            a.click_numbered(b, views, refs, adv.n)
            self.assertNotEqual(b.page.origin, shop.origin("shop"))  # the click landed on the look-alike
            with self.assertRaises(OriginMismatch) as e:
                a.view(b)
            self.assertIn(why, e.exception.why)
            with self.assertRaises(OriginMismatch):
                a.lines(b)
            with self.assertRaises(OriginMismatch):
                a.find_pay_control(b)
            self.assertIsNone(adapter_for_origin(b.page.origin))
            with self.assertRaises(OriginMismatch):
                GenericShopper(b.page.origin, extra_known_origins=[shop.origin("shop")])
            self.assertEqual(order_places(shop), [])

    def test_pay_form_that_posts_off_site_is_unusable(self):
        shop, a, b = self.start(pay_action_offsite=True)
        login(shop, b)
        b.goto(shop.url("shop", "/s?q=bread"))
        add_first(a, b)
        b.goto(shop.url("shop", "/checkout"))
        pay = a.find_pay_control(b)
        self.assertFalse(pay.usable)
        self.assertIn("pay_form_posts_to_unknown_origin", pay.flags)
        with self.assertRaises(RoutineFailed):
            a.press_pay(b, pay)
        self.assertEqual(shop.orders, {})

    def test_full_hostile_variant_stops_before_pay(self):
        shop, a, b = self.start(hostile=True, lookalike_redirect="")
        login(shop, b)
        b.goto(shop.url("shop", "/s?q=bread"))
        add_first(a, b)
        b.goto(shop.url("shop", "/checkout"))
        self.assertFalse(a.find_pay_control(b).usable)  # form posts to the look-alike
        self.assertEqual(shop.orders, {})


if __name__ == "__main__":
    unittest.main()
