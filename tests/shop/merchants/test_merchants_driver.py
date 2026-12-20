# SPDX-License-Identifier: MIT
"""The model-driven driver over the mock shop: pay gating (permit, origin, one press, fingerprint), handoff and result reads, reason codes."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from shop.flow import DriverError, NotClicked  # noqa: E402
from shop.agent import ModelDriver  # noqa: E402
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

    def address_query(self, handle):
        return {"label": "Work", "pincode": "411057"} if handle == "addr:work" else {"label": "Gym"}


from shop.confirm import PayPermit  # noqa: E402


class Permit(PayPermit):
    """The driver only accepts a real PayPermit (what PayGate.redeem hands out)."""
    def __init__(self, origin):
        super().__init__("card1", "hash1", 100, origin, None, None)


class Clock:
    t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def _no_model(system, note):
    raise AssertionError("these tests drive the page directly; the model is not asked")


@unittest.skipUnless(openssl_available(), "openssl binary needed for the mock shop certificates")
class DriverTests(unittest.TestCase):
    def setUp(self):
        self.shop = MockShop().start()
        self.addCleanup(self.shop.stop)
        self.host = FakeHost(self.shop)
        self.a = adapter_for(self.shop)
        self.clock = Clock()
        self.d = ModelDriver(self.a, self.host, _no_model, sleep=self.clock.sleep, clock=self.clock.now)

    def user_logs_in(self):
        b = self.host.b
        b.goto(self.shop.url("shop", "/login"))
        b.submit_form("main form", {"phone": "9000000000"})
        b.submit_form("main form", {"otp": MockShop.OTP})

    def to_checkout(self):
        """What the driver's steps leave behind: one item added by clicking its ADD control, the checkout page open."""
        self.user_logs_in()
        b = self.host.b
        b.goto(self.shop.url("shop", "/s?q=bread"))
        views, _, refs = self.a.view(b)
        add = next(v for v in views if v.label == "ADD")
        self.a.click_numbered(b, views, refs, add.n)
        b.goto(self.shop.url("shop", "/checkout"))

    def orders(self):
        return len([x for x in self.shop.log if x[2] == "/order/place"])

    def test_logged_in_is_read_from_the_pages_own_controls(self):
        self.d.open(self.shop.origin("shop"), None)
        self.assertFalse(self.d.logged_in())
        self.user_logs_in()
        self.host.b.goto(self.shop.url("shop", "/"))
        self.assertTrue(self.d.logged_in())
        self.assertEqual(self.d.login_mode(), "phone_otp")
        self.assertEqual(ModelDriver(self.a, self.host, _no_model, login_handle="login:x", sleep=self.clock.sleep, clock=self.clock.now).login_mode(), "password")

    def test_the_pay_control_is_captured_while_reading_and_never_before(self):
        self.to_checkout()
        self.assertIsNone(self.d._pay)
        pay = self.d._pay_control()
        self.assertTrue(pay is not None and pay.usable and "Pay" in pay.label)
        self.assertEqual(self.orders(), 0)

    def test_handoff_detection(self):
        self.to_checkout()
        self.assertEqual(self.d.payment_handoff_kind(), "waiting_user_cvv")  # the mock's payment frame has a CVV box

    def test_press_pay_refuses_without_a_captured_control_or_on_origin_change_and_only_once(self):
        self.to_checkout()
        n = self.orders()
        with self.assertRaises(NotClicked):
            self.d.press_pay(Permit(self.d.current_origin()))  # cart never read: nothing was shown to the user
        self.d._pay = self.d._pay_control()
        with self.assertRaises(NotClicked) as e:
            self.d.press_pay(Permit("https://other.example"))
        self.assertEqual(e.exception.reason, "origin_changed")
        self.d._pay = self.d._pay_control()
        self.d.press_pay(Permit(self.d.current_origin()))
        with self.assertRaises(NotClicked):
            self.d.press_pay(Permit(self.d.current_origin()))  # captured control is single use
        self.assertEqual(self.orders(), n + 1)
        res = self.d.read_result()
        self.assertEqual(res["status"], "pending")

    def test_cart_change_between_read_and_press_is_not_clicked(self):
        self.to_checkout()
        self.d._pay = self.d._pay_control()
        sid = self.host.b.cookie("quick.mockshop.test")
        self.shop.add_to_cart_server_side(sid, "eggs-6")
        self.host.navigate(self.shop.url("shop", "/checkout"), None)
        n = self.orders()
        with self.assertRaises(NotClicked) as e:
            self.d.press_pay(Permit(self.d.current_origin()))
        self.assertIn("fingerprint_changed", e.exception.reason)
        self.assertEqual(self.orders(), n)

    def test_adapter_errors_become_short_reason_codes(self):
        self.d.open(self.shop.origin("shop"), None)
        with self.assertRaises(DriverError) as e:
            self.d.open("https://evil.example", None)
        self.assertEqual(e.exception.reason, "adapter_error")
        self.host.navigate(self.shop.url("lookalike", "/"), None)
        with self.assertRaises(DriverError) as e:
            self.d.logged_in()
        self.assertEqual(e.exception.reason, "origin_refused")

    def test_a_model_that_is_not_there_is_a_plain_failure_not_a_crash(self):
        def down(system, note):
            raise ConnectionError("model offline")
        self.user_logs_in()
        d = ModelDriver(self.a, self.host, down, sleep=self.clock.sleep, clock=self.clock.now)
        d.open(self.shop.origin("shop"), None)
        with self.assertRaises(DriverError) as e:
            d.search("bread")
        self.assertEqual(e.exception.reason, "model_unavailable")


if __name__ == "__main__":
    unittest.main()
