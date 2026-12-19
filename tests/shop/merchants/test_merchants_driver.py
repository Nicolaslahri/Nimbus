# SPDX-License-Identifier: MIT
"""AdapterDriver (shop.flow.Driver shape) over the mock shop: mappings shop-core parses, errors as reason codes, press_pay gating."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from shop.cart import parse_candidates, parse_snapshot  # noqa: E402
from shop.flow import DriverError, NotClicked  # noqa: E402
from shop.merchants.driver import AdapterDriver  # noqa: E402
from tests.fixtures.mockshop import MiniBrowser, MockShop, adapter_for, openssl_available  # noqa: E402


class FakeHost:
    """Browser host double: navigation by URL, the user's typing for login (the real one is the wallet fill broker)."""

    def __init__(self, shop):
        self.shop, self.b = shop, MiniBrowser(shop)
        self.navigated, self.filled = [], []

    def navigate(self, url, ticket):
        self.navigated.append(url)
        self.b.goto(url)

    def executor(self):
        return self.b

    def payment_frame_executor(self):
        try:
            return self.b.frame()
        except IndexError:
            return None

    def current_origin(self):
        return self.b.page.origin

    def tab_ref(self):
        return (1, 0)

    def fill_login(self, handle):
        self.filled.append(handle)
        self.b.goto(self.shop.url("shop", "/login"))
        self.b.submit_form("main form", {"phone": "9000000000"})

    def address_query(self, handle):
        return {"label": "Work", "pincode": "411057"} if handle == "addr:work" else {"label": "Gym"}


from shop.confirm import PayPermit  # noqa: E402


class Permit(PayPermit):
    """The driver only accepts a real PayPermit (what PayGate.redeem hands out)."""
    def __init__(self, origin):
        super().__init__("card1", "hash1", 100, origin, None, None)


@unittest.skipUnless(openssl_available(), "openssl binary needed for the mock shop certificates")
class DriverTests(unittest.TestCase):
    def setUp(self):
        self.shop = MockShop().start()
        self.addCleanup(self.shop.stop)
        self.host = FakeHost(self.shop)
        self.d = AdapterDriver(adapter_for(self.shop), self.host)

    def login(self):
        self.d.open(self.shop.origin("shop"), None)
        self.assertFalse(self.d.logged_in())
        self.d.login("login:blinkit")
        self.assertEqual(self.host.filled, ["login:blinkit"])  # by handle only
        self.assertEqual(self.host.b.page.focused.attrs["autocomplete"], "one-time-code")  # now the user types the OTP
        self.host.b.submit_form("main form", {"otp": MockShop.OTP})
        self.d.open(self.shop.origin("shop"), None)
        self.assertTrue(self.d.logged_in())

    def test_search_mapping_is_what_shop_core_parses(self):
        self.d.open(self.shop.origin("shop"), None)
        raw = self.d.search("milk")
        cands = parse_candidates(raw)
        self.assertEqual([(c.title, c.unit_price_paise, c.unit_text, c.in_stock) for c in cands][:2], [("Amul Taaza Toned Milk", 3000, "500 ml", True), ("Amul Gold Full Cream Milk", 3600, "500 ml", True)])
        self.assertEqual(len({c.product_id for c in cands}), len(cands))
        self.assertIn("/s?q=milk", self.host.navigated[-1])

    def test_whole_flow_to_the_pay_step(self):
        self.login()
        pid = self.d.search("milk")[0]["id"]
        self.d.add_to_cart(pid, 2)
        self.d.set_address("addr:work")
        self.assertIsNone(self.d.choose_slot(None))  # quick commerce: ETA, not slots
        self.d.go_to_checkout()
        self.assertEqual(self.d.current_origin(), self.shop.origin("shop"))
        snap = parse_snapshot(self.d.read_cart(), origin=self.d.current_origin(), tab=1, frame=0)
        self.assertEqual([(i.name, i.quantity, i.line_total_paise) for i in snap.items], [("Amul Taaza Toned Milk", 2, 6000)])
        self.assertEqual(snap.total_paise, 6000 + 2000 + 400 + 1500)
        self.assertIn("Work", snap.address_display)
        self.assertEqual(snap.eta_text, "10 minutes")
        self.assertEqual(self.d.payment_handoff_kind(), "waiting_user_cvv")  # the mock's payment frame has a CVV box: the user types it there
        before = len([x for x in self.shop.log if x[2] == "/order/place"])
        self.d.press_pay(Permit(self.d.current_origin()))
        self.assertEqual(len([x for x in self.shop.log if x[2] == "/order/place"]), before + 1)
        res = self.d.read_result()
        self.assertEqual(res["status"], "pending")
        self.shop.complete_payment(res["order_id"])
        self.host.navigate(self.shop.url("shop", f"/order/{res['order_id']}"), None)
        done = self.d.read_result()
        self.assertEqual((done["status"], done["eta"], done["total"]), ("placed", "10 mins", snap.total_paise / 100))
        self.assertIsNone(self.d.payment_handoff_kind())

    def test_handoff_detection(self):
        self.login()
        self.d.add_to_cart(self.d.search("milk")[0]["id"], 1)
        self.d.go_to_checkout()
        self.d.read_cart()
        self.assertEqual(self.d.payment_handoff_kind(), "waiting_user_cvv")  # the mock's payment frame has a CVV box

    def test_press_pay_refuses_without_a_captured_control_or_on_origin_change_and_only_once(self):
        self.login()
        self.d.add_to_cart(self.d.search("milk")[0]["id"], 1)
        self.d.go_to_checkout()
        n = len([x for x in self.shop.log if x[2] == "/order/place"])
        with self.assertRaises(NotClicked):
            self.d.press_pay(Permit(self.d.current_origin()))  # cart never read: nothing was shown to the user
        self.d.read_cart()
        with self.assertRaises(NotClicked) as e:
            self.d.press_pay(Permit("https://other.example"))
        self.assertEqual(e.exception.reason, "origin_changed")
        self.d.read_cart()
        self.d.press_pay(Permit(self.d.current_origin()))
        with self.assertRaises(NotClicked):
            self.d.press_pay(Permit(self.d.current_origin()))  # captured control is single use
        self.assertEqual(len([x for x in self.shop.log if x[2] == "/order/place"]), n + 1)

    def test_cart_change_between_read_and_press_is_not_clicked(self):
        self.login()
        self.d.add_to_cart(self.d.search("milk")[0]["id"], 1)
        self.d.go_to_checkout()
        self.d.read_cart()
        sid = self.host.b.cookie("quick.mockshop.test")
        self.shop.add_to_cart_server_side(sid, "bread-white")
        self.host.navigate(self.shop.url("shop", "/checkout"), None)
        n = len([x for x in self.shop.log if x[2] == "/order/place"])
        with self.assertRaises(NotClicked) as e:
            self.d.press_pay(Permit(self.d.current_origin()))
        self.assertIn("fingerprint_changed", e.exception.reason)
        self.assertEqual(len([x for x in self.shop.log if x[2] == "/order/place"]), n)

    def test_adapter_errors_become_short_reason_codes(self):
        self.d.open(self.shop.origin("shop"), None)
        self.host.navigate(self.shop.url("shop", "/account"), None)
        with self.assertRaises(DriverError) as e:
            self.d.read_cart()
        self.assertEqual(e.exception.reason, "adapter_out_of_date")
        with self.assertRaises(DriverError) as e:
            self.d.open("https://evil.example", None)
        self.assertEqual(e.exception.reason, "adapter_error")
        self.host.navigate(self.shop.url("lookalike", "/"), None)
        with self.assertRaises(DriverError) as e:
            self.d.logged_in()
        self.assertEqual(e.exception.reason, "origin_refused")

    def test_ambiguous_address_is_never_guessed(self):
        self.login()
        self.d.add_to_cart(self.d.search("milk")[0]["id"], 1)
        self.host.b.goto(self.shop.url("shop", "/cart"))
        with self.assertRaises(DriverError):
            self.d.set_address("addr:nowhere")  # no label/pincode match -> refuse, do not pick the first saved address


if __name__ == "__main__":
    unittest.main()
