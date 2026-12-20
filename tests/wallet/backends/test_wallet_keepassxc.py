# SPDX-License-Identifier: MIT
"""KeePassXC adapter against a fake keepassxc-cli. Nothing opens a real database."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.dirname(__file__))
from wallet.backends._cli import BinaryPins  # noqa: E402
from wallet.backends.base import AuthFailed, Backend, BackendUnavailable, Locked, NotFound, OriginRefused, SecretBuf  # noqa: E402
from wallet.backends.keepassxc import KeePassXCBackend, KeePassXCConfig, create  # noqa: E402
from wallet.models import FillRole, Handle, OriginBinding  # noqa: E402
from wallet_cli_fakes import KPX, Shim  # noqa: E402

MASTER = "kp master pass phrase"
PW, CARD, CVV, UPI = "CANARY-kp-pw-91", "4242424242424242", "737", "kp.canary@okicici"
BLINKIT = "https://blinkit.com"
RAZORPAY = "https://checkout.razorpay.com"


def entries():
    return [
        {"Title": "Blinkit", "UserName": "kp-user@example.com", "Password": PW, "URL": "https://blinkit.com/login",
         "nimbus:handle": "login:blinkit", "otp": "otpauth://totp/x?secret=JBSWY3DPEHPK3PXP"},
        {"Title": "HDFC Visa", "nimbus:handle": "card:hdfc-visa", "nimbus:origins": BLINKIT,
         "nimbus:payment_origins": RAZORPAY, "nimbus:card_number": CARD, "nimbus:card_exp": "03/30",
         "nimbus:card_name": "Test User", "nimbus:card_cvv": CVV},
        {"KPH: nimbus:handle": "upi:primary", "Title": "UPI", "KPH: nimbus:origins": BLINKIT, "KPH: nimbus:upi_id": UPI},
        {"Title": "Home", "nimbus:handle": "addr:home", "nimbus:origins": BLINKIT, "nimbus:addr_line1": "12 Test Road",
         "nimbus:addr_city": "Pune", "nimbus:addr_postal": "411001", "nimbus:addr_phone": "+910000000000"},
        {"Title": "Dup", "nimbus:handle": "login:dup", "UserName": "a", "Password": "p", "URL": BLINKIT},
        {"Title": "Dup", "nimbus:handle": "login:dup2", "UserName": "b", "Password": "q", "URL": BLINKIT},
        {"Title": "NoHandle", "UserName": "x", "Password": "y"},
    ]


def tree():
    return {"name": "Passwords", "entries": [{"Title": "Personal", "UserName": "me", "Password": "PERSONAL-CANARY",
                                              "nimbus:handle": "login:personal"}],
            "groups": [{"name": "Nimbus Wallet", "entries": entries(), "groups": [
                {"name": "Sub", "entries": [{"Title": "Deep", "UserName": "d", "Password": "dp",
                                             "nimbus:handle": "login:deep", "URL": BLINKIT}]}]},
                       {"name": "Recycle Bin", "entries": [{"Title": "Old", "UserName": "o", "Password": "op",
                                                            "nimbus:handle": "login:old", "URL": BLINKIT}]}]}


class KPBase(unittest.TestCase):
    store_cvv = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.shim = Shim("keepassxc-cli", KPX, {"password": MASTER, "root": tree(), "totp": "135790"})
        self.addCleanup(self.shim.cleanup)
        self.db = os.path.join(self.tmp.name, "wallet.kdbx")
        open(self.db, "wb").write(b"fake")
        self.pins = BinaryPins(os.path.join(self.tmp.name, "pins.json"))
        self.b = self.make()
        self.addCleanup(self.b.lock)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, **kw):
        c = dict(db_path=self.db, cli_path=self.shim.path)
        c.update(kw)
        return KeePassXCBackend(KeePassXCConfig(**c), pins=self.pins, store_cvv=self.store_cvv)

    def unlock(self, pw=MASTER, b=None):
        with SecretBuf(pw, "master") as s:
            (b or self.b).unlock(s)

    def fill(self, h, r, o=BLINKIT):
        with self.b.get_fill(Handle.parse(h), r, o) as s:
            return s.expose_str()


class TestKeePassXC(KPBase):
    def test_is_backend_and_starts_locked(self):
        self.assertIsInstance(self.b, Backend)
        self.assertEqual(self.b.status()["state"], "locked")
        with self.assertRaises(Locked):
            self.b.list_handles()

    def test_only_wallet_group_entries_are_offered(self):
        self.unlock()
        got = [str(h) for h in self.b.list_handles()]
        self.assertEqual(got, ["addr:home", "card:hdfc-visa", "login:blinkit", "login:deep", "upi:primary"])
        for never in ("login:personal", "login:old", "login:dup", "login:dup2"):
            self.assertNotIn(never, got)          # other groups, recycle bin, and two entries with one path

    def test_hints_and_bindings(self):
        self.unlock()
        self.assertEqual(self.b.hint(Handle.parse("card:hdfc-visa")).text, "Visa ••4242 (HDFC Visa)")
        self.assertEqual(self.b.hint(Handle.parse("upi:primary")).text, "UPI ••@okicici")
        self.assertEqual(self.b.binding(Handle.parse("login:blinkit")).origins, [BLINKIT])   # from URL
        c = self.b.binding(Handle.parse("card:hdfc-visa"))
        self.assertEqual((c.origins, c.payment_iframe_origins), ([BLINKIT], [RAZORPAY]))
        blob = json.dumps([self.b.hint(h).text for h in self.b.list_handles()])
        for s in (PW, CARD, CVV, "kp.canary", "kp-user", "12 Test Road"):
            self.assertNotIn(s, blob)

    def test_fills(self):
        self.unlock()
        self.assertEqual(self.fill("login:blinkit", FillRole.USERNAME), "kp-user@example.com")
        self.assertEqual(self.fill("login:blinkit", FillRole.PASSWORD), PW)
        self.assertEqual(self.fill("login:blinkit", FillRole.TOTP), "135790")
        self.assertEqual(self.fill("login:deep", FillRole.PASSWORD), "dp")
        self.assertEqual(self.fill("card:hdfc-visa", FillRole.CC_NUMBER), CARD)
        self.assertEqual(self.fill("card:hdfc-visa", FillRole.CC_EXP), "03/30")
        self.assertEqual(self.fill("upi:primary", FillRole.UPI_ID), UPI)          # KPH: prefixed attribute
        self.assertEqual(self.fill("addr:home", FillRole.ADDRESS_CITY), "Pune")

    def test_totp_not_offered_without_otp_attribute(self):
        self.unlock()
        with self.assertRaises(NotFound):
            self.fill("login:deep", FillRole.TOTP)

    def test_cvv_rule(self):
        self.unlock()
        n = len(self.shim.calls())
        with self.assertRaises(NotFound) as cm:
            self.fill("card:hdfc-visa", FillRole.CC_CSC)
        self.assertEqual(str(cm.exception), "cvv_not_stored")
        self.assertEqual(len(self.shim.calls()), n)
        b = KeePassXCBackend(KeePassXCConfig(db_path=self.db, cli_path=self.shim.path), pins=self.pins, store_cvv=True)
        self.unlock(b=b)
        with b.get_fill(Handle.parse("card:hdfc-visa"), FillRole.CC_CSC, BLINKIT) as s:
            self.assertEqual(s.expose_str(), CVV)
        b.lock()

    def test_origin_gate_before_subprocess(self):
        self.unlock()
        n = len(self.shim.calls())
        for o in ("https://evil.test", "https://blinkit.com.evil.test", "http://blinkit.com", "https://xn--blinkt-3ya.com"):
            with self.subTest(o=o), self.assertRaises(OriginRefused):
                self.b.get_fill(Handle.parse("login:blinkit"), FillRole.PASSWORD, o)
        with self.assertRaises(OriginRefused):
            self.b.get_fill(Handle.parse("addr:home"), FillRole.ADDRESS_LINE1, RAZORPAY)
        self.assertEqual(len(self.shim.calls()), n)

    def test_password_on_stdin_only(self):
        self.unlock()
        self.fill("login:blinkit", FillRole.PASSWORD)
        self.b.lock()
        for c in self.shim.calls():
            blob = "\0".join(c["argv"])
            for s in (MASTER, PW, CARD):
                self.assertNotIn(s, blob)
            self.assertEqual(c["stdin"], MASTER + "\n")
            self.assertNotIn(MASTER, json.dumps(c["env"]))
            self.assertNotIn(MASTER, "".join(c["env_keys"]))
            self.assertIn("-q", c["argv"])

    def test_wrong_password(self):
        with self.assertRaises(AuthFailed):
            self.unlock("wrong")
        self.assertEqual(self.b.status()["state"], "locked")
        self.assertIsNone(self.b._master)

    def test_throttle(self):
        for _ in range(5):
            with self.assertRaises(AuthFailed):
                self.unlock("wrong")
        n = len(self.shim.calls())
        with self.assertRaises(Locked):
            self.unlock()
        self.assertEqual(len(self.shim.calls()), n)

    def test_lock_wipes_master(self):
        self.unlock()
        m = self.b._master
        self.b.lock()
        self.assertTrue(m.wiped)
        self.assertEqual(self.b.status()["state"], "locked")
        with self.assertRaises(Locked):
            self.fill("login:blinkit", FillRole.PASSWORD)

    def test_read_only(self):
        self.unlock()
        for fn in (lambda: self.b.put(Handle.parse("login:x"), {"username": "a", "password": "b"}, OriginBinding([BLINKIT], [])),
                   lambda: self.b.delete(Handle.parse("login:blinkit")),
                   lambda: self.b.set_binding(Handle.parse("login:blinkit"), OriginBinding([BLINKIT], []))):
            with self.assertRaises(BackendUnavailable):
                fn()
        self.assertFalse(any(c[0] in ("add", "edit", "rm") for c in self.shim.commands()))

    def test_missing_group_or_db(self):
        with self.assertRaises(BackendUnavailable):
            self.unlock(b=self.make(group="Nope"))
        with self.assertRaises(BackendUnavailable):
            self.unlock(b=self.make(db_path=os.path.join(self.tmp.name, "absent.kdbx")))

    def test_relative_db_path_refused(self):
        with self.assertRaises(BackendUnavailable):
            self.make(db_path="wallet.kdbx")

    def test_xml_with_entities_refused(self):
        s = self.shim.state()
        s["root"]["name"] = "x"
        self.shim.set_state(s)
        src = open(self.shim.script_path).read().replace("<KeePassFile>", "<!DOCTYPE x [<!ENTITY a 'b'>]><KeePassFile>")
        open(self.shim.script_path, "w").write(src)
        self.pins.forget("keepassxc-cli")
        with self.assertRaises(BackendUnavailable):
            self.unlock()

    def test_key_file_option_passes_path_not_content(self):
        kf = os.path.join(self.tmp.name, "k.key")
        open(kf, "w").write("KEYFILE-CANARY")
        b = self.make(key_file=kf)
        self.unlock(b=b)
        exp = [c for c in self.shim.calls() if c["argv"][0] == "export"][0]
        self.assertEqual(exp["argv"][exp["argv"].index("-k") + 1], kf)
        self.assertNotIn("KEYFILE-CANARY", json.dumps(exp))
        b.lock()

    def test_factory(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NIMBUS_WALLET_DIR": d}):
            b = create(None)
            self.assertEqual(b.cfg.db_path, os.path.join(d, "wallet.kdbx"))
            self.assertEqual(b.cfg.group, "Nimbus Wallet")


if __name__ == "__main__":
    unittest.main()
