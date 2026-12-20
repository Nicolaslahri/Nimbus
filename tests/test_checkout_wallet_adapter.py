"""checkout.wallet_service_adapter: the universal checkout engine's wallet bridge on the real wallet service and the bridge's pay
tokens. Canary secrets live in a real (temporary) vault; none of them may show up in anything the adapter hands back."""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import bridge_auth  # noqa: E402
import nimbus_bridge  # noqa: E402
import nimbusd  # noqa: E402
from checkout import wallet_service_adapter as WA  # noqa: E402
from checkout.types import FieldRef  # noqa: E402
from checkout.wallet_bridge import Confirmation, WalletRefusal  # noqa: E402
from wallet.audit import AuditLog  # noqa: E402
from wallet.backends.local import KdfParams, LocalVault  # noqa: E402
from wallet.config import Settings  # noqa: E402
from wallet.keystore import Keystore  # noqa: E402
from tests.fake_keyring import FakeKeyring  # noqa: E402
from wallet.service import WalletService  # noqa: E402

SHOP = "https://www.shop.test"
PW, CARD = "CANARY-login-pw-7f3a9c!x", "4111111111111111"
CART = "ab" * 16


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="nimbus-ckwa-")
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        vault = LocalVault(os.path.join(t, "vault.json"), keystore=Keystore(FakeKeyring()), kdf=KdfParams.minimum())
        self.svc = WalletService(vault, Settings(), AuditLog(os.path.join(t, "audit.jsonl")))
        self.addCleanup(lambda: __import__("wallet.redact", fromlist=["x"]).clear_registry())
        ui = lambda method, **p: self.svc.handle_request({"id": 1, "token": self.svc.tokens["ui"], "method": method, "params": p})
        self.assertTrue(ui("create_vault", password="CANARY-master-Zx81!qpw")["ok"])
        for handle, fields, origins, extra in (
                ("login:shop", {"username": "nick@example.com", "password": PW}, [SHOP], {}),
                ("card:hdfc", {"number": CARD, "exp": "12/30", "name": "Nick L"}, [SHOP], {"payment_iframe_origins": ["https://pay.test"]}),
                ("addr:home", {"line1": "CANARY Lane 12B", "city": "Pune", "postal": "411001", "phone": "9876543210"}, [SHOP], {})):
            self.assertTrue(ui("put_item", handle=handle, fields=fields, origins=origins, label=handle, **extra)["ok"], handle)
        self.ad = WA.WalletServiceAdapter(self.svc, "task-1", tab=7)


class Maps(unittest.TestCase):
    def test_handles_and_roles(self):
        self.assertEqual(WA.to_wallet_handle("address:home"), "addr:home")
        self.assertEqual(WA.from_wallet_handle("addr:home"), "address:home")
        self.assertEqual(WA.to_wallet_handle("login:x"), "login:x")
        self.assertEqual(WA.wallet_role("email"), "username")
        self.assertEqual(WA.wallet_role("address-postal-code"), "address-postal")
        self.assertEqual(WA.wallet_role("address-phone"), "phone")
        for none in ("cc-csc", "cc-exp-month", "address-landmark", "address-name", "otp", "", None):
            self.assertIsNone(WA.wallet_role(none), none)

    def test_paise(self):
        self.assertEqual(WA.PayTokenAdapter.paise("123.45"), 12345)
        self.assertEqual(WA.PayTokenAdapter.paise(10), 1000)
        self.assertEqual(WA.PayTokenAdapter.paise("0.005"), 1)


class Service(Fixture):
    def test_listing_gives_handles_and_masked_hints_only(self):
        hs = self.ad.list_handles()
        self.assertEqual(sorted(hs), ["address:home", "card:hdfc", "login:shop"])
        blob = json.dumps([self.ad.hint(h) for h in hs])
        self.assertTrue(blob and blob != "[]")   # hints exist
        for c in (PW, CARD, "CANARY Lane"):
            self.assertNotIn(c, blob)

    def test_origin_check_uses_the_items_binding(self):
        self.assertTrue(self.ad.check_origin("login:shop", SHOP))
        self.assertFalse(self.ad.check_origin("login:shop", "https://www.shop.evil.test"))
        self.assertFalse(self.ad.check_origin("login:shop", SHOP, "https://pay.test"), "a login never goes into a payment frame")
        self.assertTrue(self.ad.check_origin("card:hdfc", SHOP, "https://pay.test"))
        self.assertFalse(self.ad.check_origin("card:hdfc", SHOP, "https://skimmer.test"))
        self.assertFalse(self.ad.check_origin("login:nothing", SHOP))
        self.assertTrue(self.ad.check_origin("address:home", SHOP))

    def test_fill_nonce_needs_the_users_approval_and_a_role_the_wallet_has(self):
        self.assertEqual(self.ad.authorise_fill("login:shop", "password"), "", "not approved for this task")
        self.assertTrue(self.ad.approve(["login:shop", "address:home", "card:hdfc"]))
        n = self.ad.authorise_fill("login:shop", "password")
        self.assertTrue(n and n != PW)
        self.assertEqual(self.ad.authorise_fill("login:shop", "cc-number"), "", "a login has no card number")
        self.assertEqual(self.ad.authorise_fill("card:hdfc", "cc-csc"), "", "the security code is never filled by the wallet here")
        self.assertEqual(self.ad.authorise_fill("address:home", "address-landmark"), "", "no such field in the wallet")
        self.assertTrue(self.ad.authorise_fill("address:home", "address-postal-code"))
        self.assertEqual(self.ad.request_secure_input("card:hdfc", "cc-csc"), "")

    def test_the_nonce_releases_only_what_it_was_made_for_and_only_to_the_native_host(self):
        self.ad.approve(["login:shop"])
        n = self.ad.authorise_fill("login:shop", "password")
        host = lambda **p: self.svc.handle_request({"id": 2, "token": self.svc.tokens["host"], "method": "release_fill", "params": p})
        bad = host(nonce=n, origin=SHOP, frame_url=SHOP + "/login", role="username", tab=7)
        self.assertFalse(bad["ok"], "wrong role")
        n = self.ad.authorise_fill("login:shop", "password")
        wrong_tab = host(nonce=n, origin=SHOP, frame_url=SHOP + "/login", role="password", tab=8)
        self.assertFalse(wrong_tab["ok"], "another tab")
        n = self.ad.authorise_fill("login:shop", "password")
        ok = host(nonce=n, origin=SHOP, frame_url=SHOP + "/login", role="password", tab=7)
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["result"]["value"], PW)
        self.assertFalse(host(nonce=n, origin=SHOP, frame_url=SHOP + "/login", role="password", tab=7)["ok"], "single use")
        # the daemon's own role cannot release anything
        r = self.svc.handle_request({"id": 3, "token": self.svc.tokens["daemon"], "method": "release_fill", "params": {"nonce": n}})
        self.assertFalse(r["ok"])

    def test_nothing_the_engine_can_see_carries_a_secret(self):
        self.ad.approve(["login:shop", "card:hdfc"])
        seen = [self.ad.list_handles(), [self.ad.hint(h) for h in self.ad.list_handles()], self.ad.authorise_fill("card:hdfc", "cc-number")]
        for c in (PW, CARD, "CANARY"):
            self.assertNotIn(c, json.dumps(seen))


class RealBridge(Fixture):
    def setUp(self):
        super().setUp()
        self.token = nimbus_bridge.new_token()
        self.key = nimbus_bridge.session_key(self.token, "n" * 32, "inst")
        sock = object()
        self.bridge = types.SimpleNamespace(sock=sock, clients={sock: {"key": self.key}},
                                            pay_token=lambda c, **kw: bridge_auth.mint_pay_token(self.key, **kw))
        self.rb = WA.build_real_bridge(self.svc, self.bridge, "task-2", tab=7, handles=["login:shop", "card:hdfc"])

    def test_the_engines_fill_road(self):
        self.assertTrue(self.rb.authorise_origin("login:shop", SHOP))
        t = self.rb.request_fill("login:shop", "password", FieldRef("t|#pw", "t", SHOP))
        self.assertTrue(t.ok and t.nonce and t.nonce != PW)
        self.assertFalse(self.rb.authorise_origin("login:shop", "https://evil.test"))
        self.assertEqual(self.rb.request_fill("login:shop", "password", FieldRef("t|#pw")).reason, "origin_not_authorised")
        self.assertEqual(self.rb.request_fill("card:hdfc", "cc-csc", FieldRef("n")).reason, "cvv_secure_input_only")
        self.assertEqual([h.handle for h in self.rb.list_handles("card")], ["card:hdfc"])

    def test_a_handle_the_user_did_not_name_is_not_usable(self):
        self.assertTrue(self.rb.authorise_origin("address:home", SHOP))
        t = self.rb.request_fill("address:home", "address-line1", FieldRef("t|#a", "t", SHOP))
        self.assertFalse(t.ok, "the page or the model cannot approve a handle; only the user's command does")

    def test_pay_token_needs_the_users_yes_for_this_cart_and_total(self):
        with self.assertRaises(WalletRefusal):
            self.rb.mint_pay_token(CART, "100.00", SHOP, "7", "")
        yes = Confirmation.from_ui(CART, "100.00", SHOP)
        with self.assertRaises(WalletRefusal):
            self.rb.mint_pay_token(CART, "999.00", SHOP, "7", "", confirmation=yes)          # the yes was for another total
        with self.assertRaises(WalletRefusal):
            self.rb.mint_pay_token("cd" * 16, "100.00", SHOP, "7", "", confirmation=yes)     # another cart
        with self.assertRaises(WalletRefusal):
            self.rb.mint_pay_token(CART, "100.00", "https://other.test", "7", "", confirmation=yes)
        tok = self.rb.mint_pay_token(CART, "100.00", SHOP, "7", "", confirmation=yes)
        ok, why = bridge_auth.verify_pay_token(tok, self.key, tab=7, frame=0, origin=SHOP, total_paise=10000)
        self.assertTrue(ok, why)
        self.assertTrue(self.rb.consume_pay_token(tok, CART, "100.00", SHOP, "7", ""))
        self.assertFalse(self.rb.consume_pay_token(tok, CART, "100.00", SHOP, "7", ""), "single use")

    def test_a_token_for_another_total_or_tab_is_not_accepted(self):
        yes = Confirmation.from_ui(CART, "50.00", SHOP)
        tok = self.rb.mint_pay_token(CART, "50.00", SHOP, "7", "", confirmation=yes)
        self.assertFalse(self.rb.consume_pay_token(tok, CART, "51.00", SHOP, "7", ""))
        self.assertFalse(self.rb.consume_pay_token(tok, CART, "50.00", SHOP, "8", ""))
        self.assertFalse(self.rb.consume_pay_token("v1.x.y", CART, "50.00", SHOP, "7", ""))


class DaemonConfirm(unittest.TestCase):
    """nimbusd._checkout_confirm: the only road to Pay, and only for the person at this computer."""

    def run_confirm(self, **o):
        calls = []

        class Run:
            def card_terms(self, cid):
                return (100.0, SHOP) if cid == CART else None

            def confirm_pay(self, cid, **kw):
                calls.append((cid, kw))
                return types.SimpleNamespace(to_public=lambda: {"kind": "result"})
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        out = []
        with mock.patch("checkout.engine.get_run", lambda rid: Run() if rid == "r1" else None), \
                mock.patch.object(nimbusd, "emit", lambda ev, data: out.append((ev, data))), \
                mock.patch.object(nimbusd, "wallet_settings", lambda: types.SimpleNamespace(remote_pay_yes=o.pop("remote_pay_yes", False))):
            d._checkout_confirm({"cmd": "checkout.confirm", "run_id": "r1", "card_id": CART, **o})
        return calls, out

    def test_local_yes_builds_the_ui_confirmation(self):
        calls, out = self.run_confirm(ok=True, source="local")
        (cid, kw), = calls
        self.assertTrue(kw["user_confirmed"])
        c = kw["confirmation"]
        self.assertEqual((c.source, c.cart_hash, c.total, c.origin), ("ui", CART, "100.00", SHOP))
        self.assertEqual(out[-1][0], "checkout")

    def test_a_remote_or_model_yes_is_a_no(self):
        for src in ("mcp", "api", "model", "phone"):
            calls, _ = self.run_confirm(ok=True, source=src)
            (cid, kw), = calls
            self.assertFalse(kw["user_confirmed"], src)
            self.assertIsNone(kw["confirmation"], src)

    def test_a_phone_yes_counts_only_when_the_user_turned_it_on(self):
        calls, _ = self.run_confirm(ok=True, source="phone", remote_pay_yes=True)
        self.assertTrue(calls[0][1]["user_confirmed"])

    def test_no_and_unknown_cards(self):
        calls, _ = self.run_confirm(ok=False, source="local")
        self.assertFalse(calls[0][1]["user_confirmed"])
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        out = []
        with mock.patch("checkout.engine.get_run", lambda rid: None), mock.patch.object(nimbusd, "emit", lambda ev, data: out.append(data)):
            d._checkout_confirm({"run_id": "zz", "card_id": "nope", "ok": True})
        self.assertEqual(out[-1]["error"], "no_such_card")


class CardEvent(unittest.TestCase):
    def test_a_stop_confirm_result_becomes_a_confirm_card_the_shell_can_show_and_answer(self):
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        out = []
        with mock.patch.object(nimbusd, "emit", lambda ev, data: out.append((ev, data))):
            d._checkout_emit("checkout", {"kind": "stop_confirm", "run_id": "r9", "card": {
                "card_id": CART, "host": "shop.test", "origin": SHOP, "total": "100.00", "currency": "INR", "lines": ["Milk x2 60.00"],
                "fees": ["Delivery 40.00"], "warnings": [], "extra_confirms": ["tip"], "blocked": False}})
            d._checkout_emit("checkout", {"kind": "stop_confirm", "run_id": "r9", "card": {"card_id": "ef" * 16, "blocked": True, "origin": SHOP}})
        cards = [x for x in out if x[0] == "confirm_card"]
        self.assertEqual(len(cards), 1, "a blocked card is never offered")
        self.assertEqual(cards[0][1]["id"], CART)
        self.assertEqual(cards[0][1]["total"], 100.0)
        self.assertTrue(cards[0][1]["needs_extra_confirm"])
        self.assertEqual(d.__dict__["_checkout_cards"], {CART: "r9"})


if __name__ == "__main__":
    unittest.main()
