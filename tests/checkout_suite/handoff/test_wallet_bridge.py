"""Wallet bridge: origin binding, PSP allow-list, fill tickets, pay tokens, audit sanitising, real-adapter mapping."""
import unittest

from tests.checkout_suite.handoff.support import FakeClock

from checkout.types import FieldRef
from checkout.wallet_bridge import (PSP_ALLOWLIST, Confirmation, FillRole, RealWalletBridge, Secret, StubItem,
                                    StubWallet, WalletRefusal, WalletUnavailable, get_wallet_bridge, host_matches,
                                    is_psp_origin, money, normalize_role, origin_of, parse_handle, parse_origin,
                                    role_for_semantic)

SHOP = "https://www.blinkit.com"
CART = "ab" * 16


def wallet(**kw):
    kw.setdefault("clock", FakeClock())
    kw.setdefault("task_origins", ["https://shop.example"])
    return StubWallet(**kw)


class OriginTests(unittest.TestCase):
    def test_parse_origin_strict(self):
        self.assertEqual(origin_of("https://Shop.Example:443/"), "https://shop.example")
        self.assertEqual(origin_of("https://shop.example:8443"), "https://shop.example:8443")
        for bad in ("http://shop.example", "https://shop.example/path", "https://u:p@shop.example",
                    "https://shop.example@evil.com", "https://evil.com\\@shop.example", "javascript:alert(1)",
                    "https://xn--rzorpay-n2a.com", "https://127.0.0.1", "https://sh op.example", "", "https://",
                    "https://shop.example?x=1", "https://%73hop.example", "https://rаzorpay.com"):
            self.assertIsNone(parse_origin(bad), bad)
        self.assertIsNotNone(parse_origin("http://localhost:3000", allow_localhost=True))
        self.assertIsNone(parse_origin("http://localhost:3000"))
        self.assertEqual(origin_of("app:Notepad"), "")
        self.assertEqual(origin_of("app:notepad"), "app:notepad")

    def test_host_matching_has_no_lookalikes_or_public_suffixes(self):
        self.assertTrue(host_matches("checkout.razorpay.com", "razorpay.com"))
        self.assertTrue(host_matches("razorpay.com", "razorpay.com"))
        for host in ("evilrazorpay.com", "razorpay.com.evil.io", "razorpay.co", "xrazorpay.com"):
            self.assertFalse(host_matches(host, "razorpay.com"), host)
        for pat in ("com", "co.in", "github.io", "myshopify.com", ""):
            self.assertFalse(host_matches("anything.co.in", pat), pat)

    def test_psp_allowlist(self):
        for o in ("https://checkout.razorpay.com", "https://js.stripe.com", "https://pay.juspay.in",
                  "https://secure.payu.in", "https://api.cashfree.com", "https://securegw.paytm.in",
                  "https://mercury.phonepe.com", "https://pg.billdesk.com"):
            self.assertTrue(is_psp_origin(o), o)
        for o in ("https://razorpay.com.evil.io", "https://notstripe.com", "http://js.stripe.com",
                  "https://stripe.com.attacker.example", "https://example.com"):
            self.assertFalse(is_psp_origin(o), o)
        self.assertEqual(len(PSP_ALLOWLIST), len(set(PSP_ALLOWLIST)))


class RoleTests(unittest.TestCase):
    def test_semantic_mapping(self):
        cases = {"auth.identifier": FillRole.USERNAME, "auth.password": FillRole.PASSWORD,
                 "addr.line1": FillRole.ADDRESS_LINE1, "addr.pincode": FillRole.ADDRESS_POSTAL_CODE,
                 "pay.card.number": FillRole.CC_NUMBER, "pay.upi.vpa": FillRole.UPI_ID,
                 "pay.card.cvv": FillRole.CC_CSC}
        for sem, role in cases.items():
            self.assertEqual(role_for_semantic(sem), role, sem)
        for sem in ("auth.otp", "search.query", "unknown", "captcha", "consent.marketing", ""):
            self.assertIsNone(role_for_semantic(sem), sem)
        self.assertEqual(normalize_role("cc-number"), FillRole.CC_NUMBER)

    def test_handles(self):
        self.assertEqual(parse_handle("card:hdfc-visa")[1], "hdfc-visa")
        for bad in ("card:", "cc:x", "card:A B", "login:../etc", "card:4111111111111111 ", ""):
            self.assertIsNone(parse_handle(bad), bad)


class FillTests(unittest.TestCase):
    def test_login_fill_flow_and_native_host_redeem(self):
        w = wallet()
        self.assertTrue(w.authorise_origin("login:blinkit", SHOP))
        t = w.request_fill("login:blinkit", "password", FieldRef("pw"))
        self.assertTrue(t.ok)
        self.assertNotIn(w.canary_values()[("login:blinkit", "password")], repr(t))
        sec = w.native_host.redeem(t.nonce, SHOP, "", "password")
        self.assertEqual(sec.reveal(), w.canary_values()[("login:blinkit", "password")])
        self.assertNotIn(sec.reveal(), repr(sec) + str(sec) + f"{sec}")
        with self.assertRaises(WalletRefusal):  # single use
            w.native_host.redeem(t.nonce, SHOP, "", "password")

    def test_wrong_origin_never_authorised(self):
        w = wallet()
        for origin in ("https://blinkit.com.evil.io", "https://evilblinkit.com", "https://example.org"):
            self.assertFalse(w.authorise_origin("login:blinkit", origin), origin)
            t = w.request_fill("login:blinkit", "password", FieldRef("pw"))
            self.assertFalse(t.ok)
            self.assertEqual(t.reason, "origin_not_authorised")

    def test_origin_changed_between_authorise_and_redeem(self):
        w = wallet()
        w.authorise_origin("login:blinkit", SHOP)
        t = w.request_fill("login:blinkit", "password", FieldRef("pw"))
        with self.assertRaises(WalletRefusal):
            w.native_host.redeem(t.nonce, "https://evil.example", "", "password")
        with self.assertRaises(WalletRefusal):  # and the nonce is burned
            w.native_host.redeem(t.nonce, SHOP, "", "password")

    def test_post_write_origin_check(self):
        w = wallet()
        w.authorise_origin("login:blinkit", SHOP)
        t = w.request_fill("login:blinkit", "username", FieldRef("u"))
        w.native_host.redeem(t.nonce, SHOP, "", "username")
        self.assertTrue(w.native_host.confirm_write(t.nonce, SHOP))
        self.assertFalse(w.native_host.confirm_write(t.nonce, "https://evil.example"))

    def test_role_mismatch_on_redeem(self):
        w = wallet()
        w.authorise_origin("login:blinkit", SHOP)
        t = w.request_fill("login:blinkit", "username", FieldRef("u"))
        with self.assertRaises(WalletRefusal):
            w.native_host.redeem(t.nonce, SHOP, "", "password")

    def test_ticket_expires(self):
        clock = FakeClock()
        w = wallet(clock=clock, ticket_ttl=30)
        w.authorise_origin("login:blinkit", SHOP)
        t = w.request_fill("login:blinkit", "password", FieldRef("pw"))
        clock.t += 31
        with self.assertRaises(WalletRefusal):
            w.native_host.redeem(t.nonce, SHOP, "", "password")

    def test_login_never_filled_in_a_foreign_frame(self):
        w = wallet()
        self.assertTrue(w.authorise_origin("login:blinkit", SHOP))
        t = w.request_fill("login:blinkit", "password", FieldRef("pw", "f1", "https://evil.example"))
        self.assertFalse(t.ok)
        self.assertEqual(t.reason, "frame_not_bound")
        t = w.request_fill("login:blinkit", "password", FieldRef("pw", "f1", "https://checkout.razorpay.com"))
        self.assertFalse(t.ok)  # a PSP frame is for payment items only

    def test_card_only_in_psp_frames(self):
        w = wallet()
        top = "https://shop.example"
        self.assertTrue(w.authorise_origin("card:hdfc-visa", top))
        t = w.request_fill("card:hdfc-visa", "cc-number", FieldRef("cc"))
        self.assertFalse(t.ok)
        self.assertEqual(t.reason, "card_not_in_psp_frame")
        for frame in ("https://evil.example", "https://razorpay.com.evil.io"):
            self.assertFalse(w.request_fill("card:hdfc-visa", "cc-number", FieldRef("cc", "f", frame)).ok, frame)
        self.assertTrue(w.authorise_origin("card:hdfc-visa", top, "https://checkout.razorpay.com"))
        t = w.request_fill("card:hdfc-visa", "cc-number", FieldRef("cc", "f", "https://checkout.razorpay.com"))
        self.assertTrue(t.ok, t.reason)
        v = w.native_host.redeem(t.nonce, top, "https://checkout.razorpay.com", "cc-number")
        self.assertEqual(v.reveal(), w.canary_values()[("card:hdfc-visa", "cc-number")])

    def test_card_not_filled_when_top_origin_not_in_task(self):
        w = wallet(task_origins=["https://shop.example"])
        self.assertFalse(w.authorise_origin("card:hdfc-visa", "https://evil.example", "https://checkout.razorpay.com"))

    def test_psp_frame_alone_is_not_enough_without_task_origin(self):
        w = wallet(task_origins=[])
        self.assertFalse(w.authorise_origin("card:hdfc-visa", "https://shop.example", "https://js.stripe.com"))

    def test_cvv_refused_on_fill_path(self):
        w = wallet()
        w.authorise_origin("card:hdfc-visa", "https://shop.example", "https://js.stripe.com")
        t = w.request_fill("card:hdfc-visa", "cc-csc", FieldRef("c", "f", "https://js.stripe.com"))
        self.assertEqual((t.ok, t.reason), (False, "cvv_secure_input_only"))
        t = w.request_secure_input("card:hdfc-visa", "cc-csc", FieldRef("c", "f", "https://js.stripe.com"))
        self.assertTrue(t.ok)
        typed = w.native_host.provide_secure_input(t.nonce, "999", "https://shop.example", "https://js.stripe.com")
        self.assertEqual(typed.reveal(), "999")  # what the user typed, not the stored CVV
        self.assertNotEqual(typed.reveal(), w.canary_values()[("card:hdfc-visa", "cc-csc")])

    def test_secure_input_is_cvv_only(self):
        w = wallet()
        w.authorise_origin("card:hdfc-visa", "https://shop.example", "https://js.stripe.com")
        t = w.request_secure_input("card:hdfc-visa", "cc-number", FieldRef("c", "f", "https://js.stripe.com"))
        self.assertFalse(t.ok)

    def test_role_must_fit_handle_kind(self):
        w = wallet()
        w.authorise_origin("upi:primary", "https://shop.example")
        self.assertFalse(w.request_fill("upi:primary", "password", FieldRef("x")).ok)
        self.assertTrue(w.request_fill("upi:primary", "upi-id", FieldRef("x")).ok)
        self.assertFalse(w.request_fill("upi:primary", "otp", FieldRef("x")).ok)
        self.assertFalse(w.request_fill("nope:x", "upi-id", FieldRef("x")).ok)

    def test_locked_wallet_refuses_everything(self):
        w = wallet()
        w.authorise_origin("login:blinkit", SHOP)
        w.lock()
        self.assertEqual(w.list_handles(), [])
        t = w.request_fill("login:blinkit", "password", FieldRef("pw"))
        self.assertEqual((t.ok, t.reason), (False, "wallet_locked"))
        self.assertFalse(w.authorise_origin("login:blinkit", SHOP))

    def test_list_handles_gives_masked_hints_only(self):
        w = wallet()
        hints = w.list_handles("card")
        self.assertEqual([h.handle for h in hints], ["card:hdfc-visa"])
        blob = repr(hints)
        for c in w.all_canaries():
            self.assertNotIn(c, blob)

    def test_app_origin_needs_explicit_app_binding(self):
        w = StubWallet([StubItem("login:notepad", "n", {FillRole.USERNAME: "CANARY-x-1"}, bound_hosts=("app:notepad",)),
                        StubItem("login:web", "w", {FillRole.USERNAME: "CANARY-x-2"}, bound_hosts=("notepad.com",))],
                       clock=FakeClock())
        self.assertTrue(w.authorise_origin("login:notepad", "app:notepad"))
        self.assertFalse(w.authorise_origin("login:web", "app:notepad"))
        self.assertFalse(w.authorise_origin("login:notepad", "https://notepad.com"))


class PayTokenTests(unittest.TestCase):
    def mint(self, w, total="1144.50", origin="https://shop.example", **kw):
        conf = Confirmation.from_ui(CART, total, origin)
        return w.mint_pay_token(CART, total, origin, "tab1", "frame0", confirmation=conf, **kw)

    def test_happy_path_single_use(self):
        w = wallet()
        tok = self.mint(w)
        self.assertTrue(w.consume_pay_token(tok, CART, 1144.5, "https://shop.example", "tab1", "frame0"))
        self.assertFalse(w.consume_pay_token(tok, CART, 1144.5, "https://shop.example", "tab1", "frame0"))
        self.assertEqual(w.last_refusal, "token_replayed")

    def test_each_binding_field_is_checked_and_burns_the_token(self):
        cases = {"cart_changed": (("cd" * 16, "1144.50", "https://shop.example", "tab1", "frame0")),
                 "total_changed": ((CART, "1144.51", "https://shop.example", "tab1", "frame0")),
                 "origin_changed": ((CART, "1144.50", "https://other.example", "tab1", "frame0")),
                 "tab_changed": ((CART, "1144.50", "https://shop.example", "tab2", "frame0")),
                 "frame_changed": ((CART, "1144.50", "https://shop.example", "tab1", "frame9"))}
        for reason, args in cases.items():
            w = wallet()
            tok = self.mint(w)
            self.assertFalse(w.consume_pay_token(tok, *args), reason)
            self.assertEqual(w.last_refusal, reason)
            self.assertFalse(w.consume_pay_token(tok, CART, "1144.50", "https://shop.example", "tab1", "frame0"),
                             "burned after mismatch: " + reason)

    def test_omitting_tab_when_minted_with_tab_is_refused(self):
        w = wallet()
        tok = self.mint(w)
        self.assertFalse(w.consume_pay_token(tok, CART, "1144.50", "https://shop.example"))

    def test_expiry(self):
        clock = FakeClock()
        w = wallet(clock=clock, token_ttl=60)
        tok = self.mint(w)
        clock.t += 61
        self.assertFalse(w.consume_pay_token(tok, CART, "1144.50", "https://shop.example", "tab1", "frame0"))
        self.assertEqual(w.last_refusal, "token_expired")

    def test_mint_requires_ui_confirmation_that_matches(self):
        w = wallet()
        with self.assertRaises(WalletRefusal) as e:
            w.mint_pay_token(CART, "10.00", "https://shop.example")
        self.assertEqual(e.exception.reason, "no_user_confirmation")
        model = Confirmation(CART, "10.00", "https://shop.example", source="model")
        with self.assertRaises(WalletRefusal):
            w.mint_pay_token(CART, "10.00", "https://shop.example", confirmation=model)
        for kw in ({"cart_hash": "ee" * 16}, {"total": "11.00"}, {"origin": "https://other.example"}):
            conf = Confirmation.from_ui(kw.get("cart_hash", CART), kw.get("total", "10.00"),
                                        kw.get("origin", "https://shop.example"))
            with self.assertRaises(WalletRefusal) as e:
                w.mint_pay_token(CART, "10.00", "https://shop.example", confirmation=conf)
            self.assertEqual(e.exception.reason, "confirmation_mismatch")

    def test_limit_and_bad_totals(self):
        w = wallet(per_order_limit="500")
        with self.assertRaises(WalletRefusal) as e:
            self.mint(w, total="500.01")
        self.assertEqual(e.exception.reason, "over_limit")
        self.mint(w, total="500.00")
        for bad in ("nan", "inf", "-5", "abc", None):
            with self.assertRaises((WalletRefusal, ValueError)):
                w.mint_pay_token(CART, bad, "https://shop.example", confirmation=Confirmation(CART, "0", "x", "ui"))

    def test_unknown_token_and_garbage(self):
        w = wallet()
        for t in ("", "pt_nope", None, "x" * 5000):
            self.assertFalse(w.consume_pay_token(t, CART, "1", "https://shop.example"))

    def test_money_rounding_is_decimal(self):
        self.assertEqual(str(money(1144.5)), "1144.50")
        self.assertEqual(str(money("1,299.00")), "1299.00")
        with self.assertRaises(ValueError):
            money(-1)


class AuditTests(unittest.TestCase):
    def test_sanitiser_drops_everything_unexpected(self):
        w = wallet()
        w.audit({"action": "fill", "handle": "login:blinkit", "origin": "https://www.blinkit.com/path?q=secret",
                 "password": "hunter2", "reason": "Has Spaces And Secret!", "value": "4111111111111111",
                 "cart_hash": "zz-not-hex", "role": "password", "outcome": "ok", "extra": {"a": 1}})
        e = w.audit_log[-1]
        self.assertNotIn("password", e)
        self.assertNotIn("value", e)
        self.assertNotIn("reason", e)  # spaces and capitals: not a token
        self.assertNotIn("cart_hash", e)
        self.assertNotIn("origin", e)  # origin with a path is not an origin
        self.assertEqual(e["handle"], "login:blinkit")
        self.assertEqual(e["role"], "password")
        self.assertNotIn("hunter2", repr(w.audit_log))

    def test_audit_log_of_a_whole_session_has_no_secret(self):
        w = wallet()
        w.authorise_origin("login:blinkit", SHOP)
        t = w.request_fill("login:blinkit", "password", FieldRef("pw"))
        w.native_host.redeem(t.nonce, SHOP, "", "password")
        blob = repr(w.audit_log)
        for c in w.all_canaries():
            self.assertNotIn(c, blob)
        self.assertNotIn(t.nonce, blob)


class RealBridgeTests(unittest.TestCase):
    """Written against the design: a fake wallet service stands in until agents/wallet lands."""

    class FakeService:
        def __init__(self):
            self.calls = []

        def list_handles(self, kind=None):
            return ["login:blinkit", "card:hdfc-visa", "weird handle", "address:home"]

        def hint(self, handle):
            return "Visa ••4242" if handle.startswith("card") else "masked"

        def check_origin(self, handle, origin, frame_origin=""):
            self.calls.append(("check_origin", handle, origin, frame_origin))
            return origin == "https://www.blinkit.com" or "stripe" in frame_origin

        def authorise_fill(self, handle, role, tab, frame):
            self.calls.append(("authorise_fill", handle, role, tab, frame))
            return "nonce-123"

        def request_secure_input(self, handle, role, tab, frame):
            return "nonce-sec"

        def audit(self, event):
            self.calls.append(("audit", dict(event)))

    class FakeConfirm:
        def mint_pay_token(self, **kw):
            self.kw = kw
            return "tok"

        def consume_pay_token(self, token, **kw):
            return token == "tok"

    def test_maps_onto_service_without_values(self):
        svc = self.FakeService()
        b = RealWalletBridge(svc, self.FakeConfirm(), tab="t1", frame="f0")
        hints = b.list_handles("card")
        self.assertEqual([h.handle for h in hints], ["card:hdfc-visa"])
        self.assertTrue(b.authorise_origin("login:blinkit", "https://www.blinkit.com"))
        t = b.request_fill("login:blinkit", "password", FieldRef("pw"))
        self.assertTrue(t.ok)
        self.assertEqual(t.nonce, "nonce-123")
        self.assertIn(("authorise_fill", "login:blinkit", "password", "t1", "f0"), svc.calls)
        self.assertFalse(b.request_fill("login:blinkit", "cc-csc", FieldRef("c")).ok)

    def test_refuses_without_origin_authorisation_and_bad_frames(self):
        b = RealWalletBridge(self.FakeService(), self.FakeConfirm())
        self.assertEqual(b.request_fill("login:blinkit", "password", FieldRef("p")).reason, "origin_not_authorised")
        b.authorise_origin("login:blinkit", "https://www.blinkit.com")
        self.assertEqual(b.request_fill("login:blinkit", "password", FieldRef("p", "f", "https://evil.example")).reason,
                         "frame_not_authorised")
        self.assertFalse(b.authorise_origin("login:blinkit", "https://evil.example"))

    def test_card_outside_psp_asks_service_binding(self):
        b = RealWalletBridge(self.FakeService(), self.FakeConfirm())
        self.assertTrue(b.authorise_origin("card:hdfc-visa", "https://www.blinkit.com"))
        t = b.request_fill("card:hdfc-visa", "cc-number", FieldRef("n"))
        self.assertTrue(t.ok)  # service says origin is bound explicitly
        b2 = RealWalletBridge(self.FakeService(), self.FakeConfirm())
        b2._auth["card:x"] = ("https://shop.example", "")
        self.assertEqual(b2.request_fill("card:x", "cc-number", FieldRef("n")).reason, "card_not_in_psp_frame")

    def test_pay_token_delegates_and_needs_ui_confirmation(self):
        b = RealWalletBridge(self.FakeService(), self.FakeConfirm())
        with self.assertRaises(WalletRefusal):
            b.mint_pay_token(CART, "10", "https://shop.example")
        tok = b.mint_pay_token(CART, "10", "https://shop.example", confirmation=Confirmation.from_ui(CART, "10",
                                                                                                    "https://shop.example"))
        self.assertEqual(tok, "tok")
        self.assertTrue(b.consume_pay_token("tok", CART, "10", "https://shop.example"))

    def test_audit_is_sanitised_before_reaching_the_service(self):
        svc = self.FakeService()
        RealWalletBridge(svc, self.FakeConfirm()).audit({"action": "fill", "password": "hunter2",
                                                         "handle": "login:blinkit"})
        sent = [c for c in svc.calls if c[0] == "audit"][0][1]
        self.assertNotIn("password", sent)

    def test_missing_wallet_package_is_explicit(self):
        if RealWalletBridge.available():
            self.skipTest("wallet package present")
        with self.assertRaises(WalletUnavailable):
            RealWalletBridge()
        with self.assertRaises(WalletUnavailable):
            get_wallet_bridge(env={})
        self.assertIsInstance(get_wallet_bridge(allow_stub=True), StubWallet)
        self.assertIsInstance(get_wallet_bridge(env={"NIMBUS_ALLOW_STUB_WALLET": "1"}), StubWallet)

    def test_service_without_operation_raises_unavailable(self):
        class Empty:
            pass
        b = RealWalletBridge(Empty(), self.FakeConfirm())
        with self.assertRaises(WalletUnavailable):
            b.list_handles()


class SecretTests(unittest.TestCase):
    def test_secret_never_prints_or_pickles(self):
        import pickle
        s = Secret("hunter2")
        for out in (repr(s), str(s), f"{s}", "%s" % s, format(s, ">20")):
            self.assertNotIn("hunter2", out)
        with self.assertRaises(TypeError):
            pickle.dumps(s)
        with self.assertRaises(TypeError):
            hash(s)


if __name__ == "__main__":
    unittest.main()


class EngineCompatTests(unittest.TestCase):
    """The engine audits with {"event", "why"} and mints with positional (cart_hash, total, origin, tab, frame)."""

    def test_engine_style_audit_event(self):
        w = wallet()
        w.audit({"event": "fill_refused", "role": "auth.password", "origin": "https://shop.example", "frame_origin": "",
                 "why": "wallet_origin"})
        e = w.audit_log[-1]
        self.assertEqual((e["action"], e["role"], e["reason"]), ("fill_refused", "password", "wallet_origin"))

    def test_engine_style_pay_flow(self):
        w = wallet()
        h = "ab" * 32
        conf = Confirmation.from_ui(h, 1144.5, "https://shop.example")
        tok = w.mint_pay_token(h, 1144.5, "https://shop.example", "tab-1", "", confirmation=conf)
        self.assertTrue(w.consume_pay_token(tok, h, 1144.5, "https://shop.example", "tab-1", ""))

    def test_pay_protocol_shape(self):
        from checkout.types import WalletBridge
        self.assertIsInstance(wallet(), WalletBridge)
