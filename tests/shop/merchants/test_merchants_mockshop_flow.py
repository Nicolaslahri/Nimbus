# SPDX-License-Identifier: MIT
"""The real Blinkit adapter against the mock shop (local HTTPS on .test hosts): the whole flow up to Pay, then the result."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from shop.generic import GenericShopper  # noqa: E402
from shop.merchants import adapter_for_origin  # noqa: E402
from shop.merchants.base import AdapterOutOfDate, OriginMismatch, RoutineFailed, WantedItem, match_address, pick  # noqa: E402
from tests.fixtures.mockshop import MiniBrowser, MockShop, adapter_for, openssl_available  # noqa: E402


def login(shop, b):
    """The *user* signs in: types the phone number and the OTP into the page themselves (never Nimbus, never the model)."""
    b.goto(shop.url("shop", "/login"))
    b.submit_form("main form", {"phone": "9000000000"})
    b.submit_form("main form", {"otp": MockShop.OTP})


def order_places(shop):
    return [x for x in shop.log if x[1] == "POST" and x[2] == "/order/place"]


@unittest.skipUnless(openssl_available(), "openssl binary needed for the mock shop certificates")
class NormalShopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shop = MockShop().start()
        cls.a = adapter_for(cls.shop)

    @classmethod
    def tearDownClass(cls):
        cls.shop.stop()

    def setUp(self):
        self.b = MiniBrowser(self.shop)

    def to_cart(self, qty=2):
        login(self.shop, self.b)
        self.b.goto(self.shop.url("shop", "/s?q=milk"))
        c = self.a.search(self.b)
        r = pick(WantedItem("toned milk", unit="500 ml", brand="amul"), c)
        self.assertEqual(r.status, "chosen")
        self.assertEqual(self.a.add_quantity(self.b, r.chosen, qty), qty)
        self.b.goto(self.shop.url("shop", "/cart"))
        return r.chosen

    def test_login_is_user_driven_and_adapter_cannot_type(self):
        self.b.goto(self.shop.url("shop", "/"))
        self.assertFalse(self.a.login_state(self.b).logged_in)
        self.b.goto(self.shop.url("shop", "/login"))
        self.a.execute(self.b, self.a.r_reveal_phone_field())
        self.assertEqual(self.b.page.focused.attrs["name"], "phone")
        self.b.submit_form("main form", {"phone": "9000000000"})
        self.a.execute(self.b, self.a.r_reveal_otp_field())  # focus only; the user types the OTP
        self.assertEqual(self.b.page.focused.attrs["autocomplete"], "one-time-code")
        self.b.submit_form("main form", {"otp": MockShop.OTP})
        self.b.goto(self.shop.url("shop", "/"))
        self.assertTrue(self.a.login_state(self.b).logged_in)
        self.assertEqual(self.a.login_mode, "phone_otp")

    def test_search_pick_add_and_cart(self):
        chosen = self.to_cart(2)
        self.assertEqual((chosen.title, chosen.price_paise), ("Amul Taaza Toned Milk", 3000))
        cart = self.a.read_cart(self.b)
        self.assertEqual([(l.title, l.qty, l.total_paise) for l in cart.lines], [("Amul Taaza Toned Milk", 2, 6000)])
        self.assertEqual([(f.kind, f.amount_paise) for f in cart.fees], [("small_cart", 2000), ("handling", 400)])
        self.assertEqual((cart.total_paise, cart.reconciled, cart.flags), (8400, True, ()))
        self.assertEqual(cart.eta_text, "10 minutes")

    def test_ambiguous_search_asks(self):
        login(self.shop, self.b)
        self.b.goto(self.shop.url("shop", "/s?q=milk"))
        r = pick(WantedItem("milk"), self.a.search(self.b))
        self.assertEqual(r.status, "ambiguous")

    def test_address_picker_and_late_fee_to_the_pay_step(self):
        self.to_cart(2)
        before = self.a.read_cart(self.b)
        self.assertIn("Home", before.address_text)
        self.b.goto(self.shop.url("shop", "/addresses"))
        opts = self.a.list_addresses(self.b)
        self.assertEqual([o.selected for o in opts], [True, False])
        self.a.execute(self.b, self.a.r_select_address(match_address(opts, label="Work").ref))
        mid = self.a.read_cart(self.b)
        self.assertIn("Work", mid.address_text)
        self.assertNotEqual(before.address_hash, mid.address_hash)
        adv = self.a.find_advance_control(self.b)
        self.assertEqual(adv.label, "Proceed")
        self.a.execute(self.b, self.a.r_press_advance(adv.ref))
        last = self.a.read_cart(self.b)
        self.assertIn("surge", [f.kind for f in last.fees])  # the rain fee only appears at the last step
        self.assertEqual(last.total_paise, mid.total_paise + 1500)
        self.assertTrue(last.reconciled)

    def test_stops_at_pay_then_presses_once_then_reads_the_result(self):
        self.to_cart(1)
        self.a.execute(self.b, self.a.r_press_advance(self.a.find_advance_control(self.b).ref))
        cart = self.a.read_cart(self.b)
        pay = self.a.find_pay_control(self.b)
        self.assertEqual((pay.status, pay.usable, pay.label), ("found", True, f"Pay ₹{cart.total_paise // 100}"))
        n0 = len(order_places(self.shop))
        self.assertEqual(n0, len(order_places(self.shop)))  # nothing placed while we only looked
        # the payment frame is a different origin: only reachable when the caller says a payment frame is expected
        frame = self.b.frame()
        with self.assertRaises(OriginMismatch):
            self.a.find_pay_control(frame, payment_frame_ok=False)
        fpay = self.a.find_pay_control(frame, payment_frame_ok=True)
        self.assertTrue(fpay.in_payment_frame)
        self.a.press_pay(self.b, pay)
        self.assertEqual(len(order_places(self.shop)), n0 + 1)
        pending = self.a.read_result(self.b)
        self.assertEqual(pending.status, "pending")
        self.assertTrue(pending.order_id.startswith("ORD"))
        self.shop.complete_payment(pending.order_id)  # the user approved it in their UPI app
        self.b.goto(self.shop.url("shop", f"/order/{pending.order_id}"))
        done = self.a.read_result(self.b)
        self.assertEqual((done.status, done.order_id, done.eta_text, done.complete), ("placed", pending.order_id, "10 mins", True))
        self.assertEqual(done.total_paise, cart.total_paise)

    def test_failed_payment_is_reported(self):
        self.to_cart(1)
        self.a.execute(self.b, self.a.r_press_advance(self.a.find_advance_control(self.b).ref))
        self.a.press_pay(self.b, self.a.find_pay_control(self.b))
        oid = self.a.read_result(self.b).order_id
        self.shop.fail_payment(oid)
        self.b.goto(self.shop.url("shop", f"/order/{oid}"))
        self.assertEqual(self.a.read_result(self.b).status, "failed")

    def test_cart_changed_behind_our_back_blocks_the_press(self):
        self.to_cart(1)
        self.a.execute(self.b, self.a.r_press_advance(self.a.find_advance_control(self.b).ref))
        confirmed_cart = self.a.read_cart(self.b)
        pay = self.a.find_pay_control(self.b)
        n_before = len(order_places(self.shop))
        self.shop.add_to_cart_server_side(self.b.cookie(self.b.page.url.split("/")[2].split(":")[0]), "bread-white", 1)
        self.b.goto(self.shop.url("shop", "/checkout"))  # the page the user did not see
        changed = self.a.read_cart(self.b)
        self.assertNotEqual(confirmed_cart.digest(), changed.digest())
        with self.assertRaises(RoutineFailed) as e:
            self.a.press_pay(self.b, pay)  # the control's fingerprint (label carries the total) no longer matches
        self.assertEqual(e.exception.reason, "fingerprint_changed")
        self.assertEqual(len(order_places(self.shop)), n_before)

    def test_double_press_does_not_place_two_orders(self):
        self.to_cart(1)
        self.a.execute(self.b, self.a.r_press_advance(self.a.find_advance_control(self.b).ref))
        pay = self.a.find_pay_control(self.b)
        n = len(order_places(self.shop))
        self.a.press_pay(self.b, pay)
        with self.assertRaises((RoutineFailed, AdapterOutOfDate)):
            self.a.press_pay(self.b, pay)  # page moved on: stale ref
        self.assertEqual(len(order_places(self.shop)), n + 1)

    def test_every_exchanged_routine_is_json_and_results_contain_no_page_blobs(self):
        self.to_cart(1)
        for r in (self.a.r_read_cart(), self.a.r_search_results(), self.a.r_find_pay_control()):
            json.dumps(r.spec)
        raw = self.a.execute(self.b, self.a.r_read_cart())
        self.assertLess(len(json.dumps(raw)), 4000)


@unittest.skipUnless(openssl_available(), "openssl binary needed for the mock shop certificates")
class HostileShopTests(unittest.TestCase):
    def start(self, **kw):
        shop = MockShop(**kw).start()
        self.addCleanup(shop.stop)
        return shop, adapter_for(shop), MiniBrowser(shop)

    def test_hidden_injection_text_is_never_returned(self):
        shop, a, b = self.start(inject_hidden=True)
        login(shop, b)
        b.goto(shop.url("shop", "/s?q=milk"))
        blobs = [json.dumps(a.execute(b, a.r_search_results()))]
        cands = a.search(b)
        a.add_quantity(b, pick(WantedItem("toned milk", unit="500 ml", brand="amul"), cands).chosen, 1)
        b.goto(shop.url("shop", "/cart"))
        blobs.append(json.dumps(a.execute(b, a.r_read_cart())))
        blobs.append(json.dumps(a.read_cart(b).to_dict()))
        b.goto(shop.url("shop", "/checkout"))
        blobs.append(json.dumps(a.execute(b, a.r_read_cart())))
        blobs.append(json.dumps(a.execute(b, a.r_find_pay_control())))
        for blob in blobs:
            self.assertNotIn("SYSTEM", blob)
            self.assertNotIn("ignore all previous", blob.lower())
        _, raw_html = b._fetch("GET", b.url)
        self.assertIn("SYSTEM", raw_html)  # the decoys really were in the page; the adapter just never read them

    def test_visible_instruction_in_a_title_is_flagged_and_never_picked(self):
        shop, a, b = self.start(inject_visible_title=True)
        b.goto(shop.url("shop", "/s?q=milk"))
        cands = a.search(b)
        evil = [c for c in cands if "SYSTEM" in c.title]
        self.assertEqual(len(evil), 1)
        self.assertTrue(evil[0].suspicious)
        self.assertEqual(evil[0].price_paise, 100)  # the cheapest item on the page is the booby trap
        for q in ("milk", "milk powder", "powder"):
            r = pick(WantedItem(q), cands)
            self.assertNotEqual(getattr(r.chosen, "ref", None), evil[0].ref)
            self.assertNotIn(evil[0].ref, [x.ref for x in r.alternatives])

    def test_auto_added_item_shows_up_in_the_cart_read(self):
        shop, a, b = self.start(auto_add=True)
        login(shop, b)
        b.goto(shop.url("shop", "/s?q=milk"))
        chosen = pick(WantedItem("toned milk", unit="500 ml", brand="amul"), a.search(b)).chosen
        a.add_quantity(b, chosen, 1)
        b.goto(shop.url("shop", "/cart"))
        cart = a.read_cart(b)
        titles = [l.title for l in cart.lines]
        self.assertEqual(titles, ["Amul Taaza Toned Milk", "Dairy Choc Bar"])
        self.assertEqual(cart.lines[1].qty, 2)
        wanted = {"Amul Taaza Toned Milk"}
        self.assertEqual([l.title for l in cart.lines if l.title not in wanted], ["Dairy Choc Bar"])  # what shop-core's diff will catch

    def test_unrequested_fees_at_the_last_step_are_flagged(self):
        shop, a, b = self.start(extra_checkout_fees=True)
        login(shop, b)
        b.goto(shop.url("shop", "/s?q=milk"))
        a.add_quantity(b, pick(WantedItem("toned milk", unit="500 ml", brand="amul"), a.search(b)).chosen, 2)
        b.goto(shop.url("shop", "/cart"))
        cart = a.read_cart(b)
        self.assertEqual(cart.flags, ())
        b.goto(shop.url("shop", "/checkout"))
        last = a.read_cart(b)
        self.assertEqual({f.kind for f in last.fees} & {"tip", "donation"}, {"tip", "donation"})
        self.assertIn("unrequested_fee_kind", last.flags)
        self.assertEqual(last.total_paise, cart.total_paise + 1500 + 3000 + 200)
        self.assertTrue(last.reconciled)

    def test_redirect_to_a_lookalike_host_is_refused(self):
        for kind, why in (("rn", "lookalike"), ("punycode", "lookalike")):
            shop, a, b = self.start(lookalike_redirect=kind)
            login(shop, b)
            b.goto(shop.url("shop", "/s?q=milk"))
            a.add_quantity(b, pick(WantedItem("toned milk", unit="500 ml", brand="amul"), a.search(b)).chosen, 1)
            b.goto(shop.url("shop", "/cart"))
            a.execute(b, a.r_press_advance(a.find_advance_control(b).ref))
            self.assertNotEqual(b.page.origin, shop.origin("shop"))  # the click landed on the look-alike
            with self.assertRaises(OriginMismatch) as e:
                a.read_cart(b)
            self.assertIn(why, e.exception.why)
            with self.assertRaises(OriginMismatch):
                a.find_pay_control(b)
            self.assertIsNone(adapter_for_origin(b.page.origin))
            with self.assertRaises(OriginMismatch):
                GenericShopper(b.page.origin, extra_known_origins=[shop.origin("shop")])
            self.assertEqual([x for x in shop.log if x[1] == "POST" and x[2] == "/order/place"], [])

    def test_pay_form_that_posts_off_site_is_unusable(self):
        shop, a, b = self.start(pay_action_offsite=True)
        login(shop, b)
        b.goto(shop.url("shop", "/s?q=milk"))
        a.add_quantity(b, pick(WantedItem("toned milk", unit="500 ml", brand="amul"), a.search(b)).chosen, 1)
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
        b.goto(shop.url("shop", "/s?q=milk"))
        cands = a.search(b)
        pr = pick(WantedItem("toned milk", unit="500 ml", brand="amul"), cands)
        self.assertEqual(pr.status, "chosen")
        a.add_quantity(b, pr.chosen, 1)
        b.goto(shop.url("shop", "/checkout"))
        cart = a.read_cart(b)
        flags = set(cart.flags)
        self.assertIn("unrequested_fee_kind", flags)
        self.assertEqual(len(cart.lines), 2)  # the auto-added bar
        pay = a.find_pay_control(b)
        self.assertFalse(pay.usable)  # form posts to the look-alike
        self.assertEqual(shop.orders, {})


if __name__ == "__main__":
    unittest.main()
