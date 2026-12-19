# SPDX-License-Identifier: MIT
"""1Password adapter against a fake `op`. Nothing contacts 1Password."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.dirname(__file__))
from wallet.backends._cli import BinaryPins  # noqa: E402
from wallet.backends.base import AuthFailed, Backend, BackendUnavailable, Locked, NotFound, OriginRefused, SecretBuf  # noqa: E402
from wallet.backends.onepassword import OnePasswordBackend, OnePasswordConfig, TokenStore, create  # noqa: E402
from wallet.keystore import KeystoreUnavailable  # noqa: E402
from wallet.models import FillRole, Handle, OriginBinding  # noqa: E402
from wallet_cli_fakes import OP, Shim  # noqa: E402

VID = "v" * 26
TOKEN = "ops_" + "A" * 40
PW, CARD, CVV, UPI = "CANARY-op-pw-55", "4242424242424242", "737", "op.canary@oksbi"
BLINKIT = "https://blinkit.com"
RAZORPAY = "https://checkout.razorpay.com"


def fld(label, value, type_="STRING", **kw):
    return {"label": label, "type": type_, "value": value, **kw}


def oid(n):
    return ("i%025d" % n)[:26]


def items():
    vault = {"id": VID}
    H = lambda h: fld("nimbus:handle", h)  # noqa: E731
    return [
        {"id": oid(1), "title": "Blinkit", "category": "LOGIN", "vault": vault, "urls": [{"href": "https://blinkit.com/"}],
         "fields": [H("login:blinkit"), fld("username", "op-user@example.com", id="username", purpose="USERNAME"),
                    fld("password", PW, "CONCEALED", id="password", purpose="PASSWORD"),
                    fld("one-time password", "otpauth://x", "OTP", id="totp")]},
        {"id": oid(2), "title": "HDFC Visa", "category": "CREDIT_CARD", "vault": vault,
         "fields": [H("card:hdfc-visa"), fld("nimbus:origins", BLINKIT), fld("nimbus:payment_origins", RAZORPAY),
                    fld("number", CARD, "CREDIT_CARD_NUMBER", id="ccnum"), fld("expiry date", "203003", "MONTH_YEAR", id="expiry"),
                    fld("cardholder name", "Test User", id="cardholder"), fld("verification number", CVV, "CONCEALED", id="cvv")]},
        {"id": oid(3), "title": "UPI", "category": "SECURE_NOTE", "vault": vault,
         "fields": [H("upi:primary"), fld("nimbus:origins", BLINKIT), fld("nimbus:upi_id", UPI, "CONCEALED")]},
        {"id": oid(4), "title": "Home", "category": "SECURE_NOTE", "vault": vault,
         "fields": [H("addr:home"), fld("nimbus:origins", BLINKIT), fld("nimbus:addr_line1", "12 Test Road"),
                    fld("nimbus:addr_city", "Pune"), fld("nimbus:addr_postal", "411001")]},
        {"id": oid(5), "title": "No handle", "category": "LOGIN", "vault": vault, "fields": []},
        {"id": oid(6), "title": "Elsewhere", "category": "LOGIN", "vault": {"id": "o" * 26},
         "fields": [H("login:elsewhere"), fld("username", "x", id="username", purpose="USERNAME")]},
        {"id": oid(7), "title": "Wrong cat", "category": "SECURE_NOTE", "vault": vault,
         "fields": [H("login:notlogin"), fld("username", "x", id="username", purpose="USERNAME")]},
    ]


class OPBase(unittest.TestCase):
    store_cvv = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.shim = Shim("op", OP, {"vaults": [{"id": VID, "name": "Nimbus Wallet"}, {"id": "o" * 26, "name": "Personal"}],
                                    "items": items(), "token": TOKEN, "desktop_ok": True})
        self.addCleanup(self.shim.cleanup)
        self.pins = BinaryPins(os.path.join(self.tmp.name, "pins.json"))
        self.b = self.make()
        self.addCleanup(self.b.lock)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, tokens=None, **kw):
        c = dict(op_path=self.shim.path)
        c.update(kw)
        return OnePasswordBackend(OnePasswordConfig(**c), pins=self.pins, tokens=tokens or TokenStore(FakeKeyring()),
                                  store_cvv=self.store_cvv)

    def unlock_desktop(self, b=None):
        with SecretBuf(b"", "x") as s:
            (b or self.b).unlock(s)

    def fill(self, h, r, o=BLINKIT):
        with self.b.get_fill(Handle.parse(h), r, o) as s:
            return s.expose_str()


class FakeKeyring:
    __module__ = "keyring.backends.SecretService"

    def __init__(self):
        self.d = {}

    def get_password(self, s, a):
        return self.d.get((s, a))

    def set_password(self, s, a, v):
        self.d[(s, a)] = v

    def delete_password(self, s, a):
        self.d.pop((s, a), None)


class PlainKeyring(FakeKeyring):
    __module__ = "keyrings.alt.file"


class TestIndexAndFill(OPBase):
    def test_is_backend_locked_initially(self):
        self.assertIsInstance(self.b, Backend)
        self.assertEqual(self.b.status()["state"], "locked")
        with self.assertRaises(Locked):
            self.b.list_handles()

    def test_desktop_unlock_scopes_everything_to_one_vault(self):
        self.unlock_desktop()
        self.assertEqual([str(h) for h in self.b.list_handles()],
                         ["addr:home", "card:hdfc-visa", "login:blinkit", "upi:primary"])
        for c in self.shim.commands():
            if c[:2] in (["item", "list"], ["item", "get"]):
                self.assertEqual(c[c.index("--vault") + 1], VID)
        self.assertEqual(self.b.status()["auth"], "desktop")
        self.assertTrue(all("OP_SERVICE_ACCOUNT_TOKEN" not in c["env"] for c in self.shim.calls()))

    def test_hints_masked(self):
        self.unlock_desktop()
        h = {str(x): self.b.hint(x).text for x in self.b.list_handles()}
        self.assertEqual(h["card:hdfc-visa"], "Visa ••4242 (HDFC Visa)")
        self.assertEqual(h["upi:primary"], "UPI ••@oksbi")
        blob = json.dumps(h)
        for s in (PW, CARD, CVV, "op.canary", "op-user", "12 Test Road"):
            self.assertNotIn(s, blob)

    def test_bindings(self):
        self.unlock_desktop()
        self.assertEqual(self.b.binding(Handle.parse("login:blinkit")).origins, [BLINKIT])
        c = self.b.binding(Handle.parse("card:hdfc-visa"))
        self.assertEqual((c.origins, c.payment_iframe_origins), ([BLINKIT], [RAZORPAY]))

    def test_fills(self):
        self.unlock_desktop()
        self.assertEqual(self.fill("login:blinkit", FillRole.USERNAME), "op-user@example.com")
        self.assertEqual(self.fill("login:blinkit", FillRole.PASSWORD), PW)
        self.assertEqual(self.fill("login:blinkit", FillRole.TOTP), "482913")
        self.assertEqual(self.fill("card:hdfc-visa", FillRole.CC_NUMBER), CARD)
        self.assertEqual(self.fill("card:hdfc-visa", FillRole.CC_EXP), "03/30")        # YYYYMM -> MM/YY
        self.assertEqual(self.fill("upi:primary", FillRole.UPI_ID), UPI)
        self.assertEqual(self.fill("addr:home", FillRole.ADDRESS_LINE1), "12 Test Road")
        self.assertIn(["item", "get", oid(1), "--vault", VID, "--otp"], self.shim.commands())

    def test_cvv_rule(self):
        self.unlock_desktop()
        n = len(self.shim.calls())
        with self.assertRaises(NotFound) as cm:
            self.fill("card:hdfc-visa", FillRole.CC_CSC)
        self.assertEqual(str(cm.exception), "cvv_not_stored")
        self.assertEqual(len(self.shim.calls()), n)

    def test_origin_gate_before_subprocess(self):
        self.unlock_desktop()
        n = len(self.shim.calls())
        for o in ("https://evil.test", "https://blinkit.com.evil.test", "http://blinkit.com"):
            with self.subTest(o=o), self.assertRaises(OriginRefused):
                self.b.get_fill(Handle.parse("login:blinkit"), FillRole.PASSWORD, o)
        with self.assertRaises(OriginRefused):
            self.b.get_fill(Handle.parse("upi:primary"), FillRole.UPI_ID, RAZORPAY)     # no payment origin listed
        self.assertEqual(len(self.shim.calls()), n)

    def test_item_moved_to_other_vault_or_handle_changed(self):
        self.unlock_desktop()
        s = self.shim.state()
        s["items"][0]["fields"][0] = fld("nimbus:handle", "login:other")
        self.shim.set_state(s)
        with self.assertRaises(NotFound):
            self.fill("login:blinkit", FillRole.PASSWORD)

    def test_bulk_read_falls_back_to_per_item(self):
        self.shim.update(no_bulk=True)
        self.unlock_desktop()
        self.assertEqual(len(self.b.list_handles()), 4)

    def test_never_op_run_and_no_secrets_in_argv(self):
        self.unlock_desktop()
        self.fill("login:blinkit", FillRole.PASSWORD)
        self.b.put(Handle.parse("login:amazon"), {"username": "amz@example.com", "password": "AMZ-CANARY-pw-1"},
                   OriginBinding(["https://www.amazon.in"], []), label="Amazon")
        self.b.delete(Handle.parse("login:amazon"))
        self.assertFalse(any(c[0] == "run" for c in self.shim.commands()))
        blob = "\0".join("\0".join(c) for c in self.shim.commands())
        for s in (PW, CARD, UPI, "AMZ-CANARY-pw-1", TOKEN):
            self.assertNotIn(s, blob)


class TestAuth(OPBase):
    def test_vault_missing(self):
        s = self.shim.state()
        s["vaults"] = [{"id": "o" * 26, "name": "Personal"}]
        self.shim.set_state(s)
        with self.assertRaises(BackendUnavailable):
            self.unlock_desktop()
        self.assertEqual(self.b.status()["state"], "locked")

    def test_desktop_declined(self):
        self.shim.update(desktop_ok=False)
        with self.assertRaises(Locked) as cm:
            self.unlock_desktop()
        self.assertNotIn("dismissed", str(cm.exception))                  # stderr not echoed

    def test_service_account_token_via_env_only_and_wiped_on_lock(self):
        with SecretBuf(TOKEN, "t") as s:
            self.b.unlock(s)
        self.assertEqual(self.b.status()["auth"], "service-account")
        calls = self.shim.calls()
        self.assertTrue(all(c["env"].get("OP_SERVICE_ACCOUNT_TOKEN") == TOKEN for c in calls))
        self.assertNotIn(TOKEN, "\0".join("\0".join(c["argv"]) for c in calls))
        self.assertTrue(all(c["stdin"].find(TOKEN) < 0 for c in calls))
        tok = self.b._token
        self.b.lock()
        self.assertTrue(tok.wiped)
        self.assertIsNone(self.b._token)

    def test_wrong_token(self):
        with SecretBuf("ops_" + "B" * 40, "t") as s, self.assertRaises(AuthFailed):
            self.b.unlock(s)
        self.assertEqual(self.b.status()["state"], "locked")

    def test_token_from_keychain_for_os_unlock(self):
        ring = FakeKeyring()
        b = self.make(tokens=TokenStore(ring))
        with SecretBuf(TOKEN, "t") as s:
            b.remember_token(s)
        self.assertEqual(list(ring.d.values()), [TOKEN])
        b.unlock_with_os()
        self.assertEqual(b.status()["auth"], "service-account")
        self.assertEqual(b.status()["state"], "unlocked")
        b.forget_all()
        self.assertEqual(ring.d, {})

    def test_os_unlock_without_token_uses_desktop(self):
        self.b.unlock_with_os()
        self.assertEqual(self.b.status()["auth"], "desktop")

    def test_insecure_keyring_refused(self):
        store = TokenStore(PlainKeyring())
        with self.assertRaises(KeystoreUnavailable), SecretBuf(TOKEN, "t") as s:
            store.save(s)
        self.assertIsNone(store.load())

    def test_bad_token_shape_not_saved(self):
        with self.assertRaises(ValueError), SecretBuf("hunter2", "t") as s:
            TokenStore(FakeKeyring()).save(s)

    def test_throttle_applies_to_bad_tokens(self):
        for _ in range(5):
            with SecretBuf("ops_" + "B" * 40, "t") as s, self.assertRaises(AuthFailed):
                self.b.unlock(s)
        n = len(self.shim.calls())
        with SecretBuf(TOKEN, "t") as s, self.assertRaises(Locked):
            self.b.unlock(s)
        self.assertEqual(len(self.shim.calls()), n)

    def test_env_is_scrubbed(self):
        with mock.patch.dict(os.environ, {"CANARY_PARENT_ENV": "x", "OP_DEBUG": "1"}):
            self.unlock_desktop()
        for c in self.shim.calls():
            self.assertNotIn("CANARY_PARENT_ENV", c["env_keys"])
            self.assertNotIn("OP_DEBUG", c["env_keys"])


class TestWrites(OPBase):
    def setUp(self):
        super().setUp()
        self.unlock_desktop()

    def test_put_login_via_stdin_template(self):
        self.b.put(Handle.parse("login:amazon"), {"username": "amz@example.com", "password": "AMZ-CANARY-pw-1"},
                   OriginBinding(["https://www.amazon.in"], []), label="Amazon")
        c = [x for x in self.shim.calls() if x["argv"][:2] == ["item", "create"]][0]
        self.assertNotIn("AMZ-CANARY-pw-1", "\0".join(c["argv"]))
        t = json.loads(c["stdin"])
        self.assertEqual((t["category"], t["title"]), ("LOGIN", "Amazon"))
        self.assertEqual(self.fill("login:amazon", FillRole.PASSWORD, "https://www.amazon.in"), "AMZ-CANARY-pw-1")
        self.assertEqual(self.b.binding(Handle.parse("login:amazon")).origins, ["https://www.amazon.in"])

    def test_put_card_and_cvv_rule(self):
        from wallet.backends.local import CvvNotAllowed
        with self.assertRaises(CvvNotAllowed):
            self.b.put(Handle.parse("card:new"), {"number": CARD, "cvv": "123"}, OriginBinding([BLINKIT], []))
        self.b.put(Handle.parse("card:new"), {"number": "5555555555554444", "exp": "12/31"}, OriginBinding([BLINKIT], []),
                   label="New")
        self.assertEqual(self.b.hint(Handle.parse("card:new")).text, "Mastercard ••4444 (New)")
        self.assertEqual(self.fill("card:new", FillRole.CC_EXP), "12/31")

    def test_overwrite_creates_then_archives_old(self):
        self.b.put(Handle.parse("upi:primary"), {"upi_id": "new.id@okaxis"}, OriginBinding([BLINKIT], []))
        cmds = [c[:2] for c in self.shim.commands() if c[0] == "item" and c[1] in ("create", "delete")]
        self.assertEqual(cmds, [["item", "create"], ["item", "delete"]])
        self.assertIn("--archive", [c for c in self.shim.commands() if c[:2] == ["item", "delete"]][0])
        self.assertEqual(self.fill("upi:primary", FillRole.UPI_ID), "new.id@okaxis")

    def test_delete_is_archive(self):
        self.b.delete(Handle.parse("addr:home"))
        self.assertIn("--archive", [c for c in self.shim.commands() if c[:2] == ["item", "delete"]][0])
        with self.assertRaises(NotFound):
            self.b.hint(Handle.parse("addr:home"))

    def test_set_binding(self):
        self.b.set_binding(Handle.parse("addr:home"), OriginBinding(["https://www.zepto.com"], []))
        self.assertEqual(self.b.binding(Handle.parse("addr:home")).origins, ["https://www.zepto.com"])
        with self.assertRaises(OriginRefused):
            self.fill("addr:home", FillRole.ADDRESS_LINE1, BLINKIT)


class TestMisc(OPBase):
    def test_lock_does_not_sign_out_of_the_app(self):
        self.unlock_desktop()
        self.b.lock()
        self.assertFalse(any(c[0] == "signout" for c in self.shim.commands()))
        self.assertEqual(self.b.status()["state"], "locked")

    def test_binary_swap_refused(self):
        from wallet.backends._cli import BinaryChanged
        self.unlock_desktop()
        self.b.lock()
        with open(self.shim.path, "a") as f:
            f.write("\n# swapped\n")
        with self.assertRaises(BinaryChanged):
            self.unlock_desktop()

    def test_factory_and_service(self):
        from wallet.config import Settings
        from wallet.service import make_backend
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NIMBUS_WALLET_DIR": d}):
            json.dump({"vault": "Mine"}, open(os.path.join(d, "backend-onepassword.json"), "w"))
            self.assertEqual(create(None).cfg.vault, "Mine")
            self.assertEqual(make_backend(Settings(backend="onepassword")).name, "onepassword")

    def test_bad_vault_name(self):
        with self.assertRaises(BackendUnavailable):
            self.make(vault="--all")


if __name__ == "__main__":
    unittest.main()
