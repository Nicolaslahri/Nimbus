# SPDX-License-Identifier: MIT
"""Built-in local vault: crypto layout, binding gate, CVV rule, keychain rules, throttle."""
import base64
import json
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from wallet import redact  # noqa: E402
from wallet.backends.base import Backend, Locked, NotFound, OriginRefused, SecretBuf, check_origin  # noqa: E402
from wallet.backends.local import (AuthFailed, CvvNotAllowed, KdfParams, LocalVault, VaultCorrupt, calibrate,  # noqa: E402
                                   totp_now, luhn_ok)
from wallet.keystore import Keystore, KeystoreUnavailable, is_acceptable_backend  # noqa: E402
from wallet.models import FillRole, Handle, InvalidHandle, OriginBinding  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402

MASTER = "correct horse battery staple"
PW = "CANARY-pw-7f3a9c!x"
CARD = "4242424242424242"
UPI = "canary.user@okhdfc"
FAST = KdfParams.minimum()
B = OriginBinding(["https://www.blinkit.com"], [])


class FakeKeyring:
    """Behaves like Secret Service; the module name is spoofed so the default acceptance rule takes it."""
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


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "vault.json")
        self.kr = FakeKeyring()
        self.clock = [1000.0]
        self.v = LocalVault(self.path, keystore=Keystore(self.kr), kdf=FAST, monotonic=lambda: self.clock[0])
        self.v.create(SecretBuf(MASTER, "master"))

    def put_basics(self):
        self.v.put(Handle("login", "blinkit"), {"username": "nick@example.com", "password": PW}, B, label="Blinkit")
        self.v.put(Handle("card", "hdfc"), {"number": CARD, "exp": "12/30", "name": "Nick L"}, B, label="")
        self.v.put(Handle("upi", "primary"), {"upi_id": UPI}, B)
        self.v.put(Handle("addr", "home"), {"line1": "12 Some Lane", "city": "Pune", "postal": "411001", "phone": "9800000000"},
                   B, label="Home")


class Lifecycle(Base):
    def test_is_a_backend(self):
        self.assertIsInstance(self.v, Backend)

    def test_lock_unlock_roundtrip_and_status(self):
        self.put_basics()
        self.assertEqual(self.v.status()["state"], "unlocked")
        self.v.lock()
        self.assertEqual(self.v.status()["state"], "locked")
        with self.assertRaises(Locked):
            self.v.list_handles()
        with self.assertRaises(Locked):
            self.v.get_fill(Handle("login", "blinkit"), FillRole.PASSWORD, "https://www.blinkit.com")
        self.v.unlock(SecretBuf(MASTER))
        self.assertEqual(len(self.v.list_handles()), 4)
        with self.v.get_fill(Handle("login", "blinkit"), FillRole.PASSWORD, "https://www.blinkit.com") as s:
            self.assertEqual(s.expose_str(), PW)

    def test_wrong_password_and_lockout(self):
        self.v.lock()
        for _ in range(5):
            with self.assertRaises(AuthFailed):
                self.v.unlock(SecretBuf("wrong-password"))
        with self.assertRaises(Locked) as cm:
            self.v.unlock(SecretBuf(MASTER))        # even the right one waits
        self.assertIn("try again", str(cm.exception))
        self.clock[0] += 5
        self.v.unlock(SecretBuf(MASTER))

    def test_dek_wiped_on_lock(self):
        dek = self.v._dek
        inner = dek._b
        self.v.lock()
        self.assertTrue(dek.wiped)
        self.assertEqual(set(inner), {0})

    def test_change_master(self):
        self.put_basics()
        self.v.change_master(SecretBuf("a brand new master pw"), params=FAST)
        self.v.lock()
        with self.assertRaises(AuthFailed):
            self.v.unlock(SecretBuf(MASTER))
        self.clock[0] += 100
        self.v.unlock(SecretBuf("a brand new master pw"))
        self.assertEqual(len(self.v.list_handles()), 4)

    def test_create_refuses_to_overwrite(self):
        with self.assertRaises(Exception):
            self.v.create(SecretBuf("another master"))

    def test_forget_all(self):
        self.put_basics()
        self.v.enable_os_unlock()
        self.v.forget_all()
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(self.kr.d, {})
        self.assertEqual(self.v.status()["state"], "uninitialised")


class AtRest(Base):
    def test_no_plaintext_or_hint_in_file(self):
        self.put_basics()
        raw = open(self.path, "rb").read()
        text = raw.decode()
        for needle in (PW, CARD, UPI, "nick@example.com", "Nick L", "Pune", "411001", "12 Some Lane", "Visa", "blinkit", "••"):
            self.assertNotIn(needle, text)
        for b64 in (base64.b64encode(PW.encode()).decode(), base64.b64encode(CARD.encode()).decode()):
            self.assertNotIn(b64, text)

    def test_file_is_0600(self):
        self.put_basics()
        assert_mode(self, self.path, 0o600)

    def test_header_records_kdf_and_default_floor(self):
        self.assertEqual(json.load(open(self.path))["kdf"]["alg"], "argon2id")
        v2 = LocalVault(os.path.join(self.tmp.name, "v2.json"), keystore=Keystore(self.kr))
        v2.create(SecretBuf(MASTER))          # default: calibrated
        k = json.load(open(v2.path))["kdf"]
        self.assertGreaterEqual((k["m"], k["t"], k["p"]), (65536, 3, 4))

    def test_calibrate_respects_floor(self):
        p = calibrate()
        self.assertGreaterEqual((p.t, p.p), (3, 4))

    def test_record_swap_between_handles_fails(self):
        self.put_basics()
        doc = json.load(open(self.path))
        r = doc["records"]
        a, b = self.v._rid("login:blinkit"), self.v._rid("upi:primary")
        r[a], r[b] = r[b], r[a]
        json.dump(doc, open(self.path, "w"))
        with self.assertRaises(AuthFailed):
            self.v.get_fill(Handle("login", "blinkit"), FillRole.PASSWORD, "https://www.blinkit.com")

    def test_bitflip_in_record_detected(self):
        self.put_basics()
        doc = json.load(open(self.path))
        c = bytearray(base64.b64decode(doc["records"][self.v._rid("card:hdfc")]["c"]))
        c[3] ^= 1
        doc["records"][self.v._rid("card:hdfc")]["c"] = base64.b64encode(bytes(c)).decode()
        json.dump(doc, open(self.path, "w"))
        with self.assertRaises(AuthFailed):
            self.v.get_fill(Handle("card", "hdfc"), FillRole.CC_NUMBER, "https://www.blinkit.com")

    def test_tampered_kdf_params_refused(self):
        self.v.lock()
        for m, t, p in ((2 ** 30 + 1, 3, 4), (1024, 3, 4), (65536, 1, 4), (65536, 3, 99)):
            doc = json.load(open(self.path))
            doc["kdf"].update(m=m, t=t, p=p)
            json.dump(doc, open(self.path, "w"))
            with self.assertRaises(VaultCorrupt):
                self.v.unlock(SecretBuf(MASTER))


class Binding(Base):
    def setUp(self):
        super().setUp()
        self.put_basics()
        self.v.set_binding(Handle("card", "hdfc"), OriginBinding(["https://www.blinkit.com"], ["https://checkout.razorpay.com"]))

    def fill(self, h, role, origin):
        return self.v.get_fill(Handle.parse(h), FillRole(role), origin)

    def test_exact_origin_only(self):
        self.fill("login:blinkit", "password", "https://www.blinkit.com").wipe()
        for o in ("http://www.blinkit.com", "https://blinkit.com", "https://www.blinkit.com.evil.test", "https://evil.test",
                  "https://xn--blinkt-r0a.com", "https://www.blinkit.com:8443", "https://user@www.blinkit.com",
                  "https://www.blinkit.com/path", "", "javascript:alert(1)", "https://WWW.blinkit.com.", "null"):
            with self.assertRaises(OriginRefused, msg=o):
                self.fill("login:blinkit", "password", o)

    def test_payment_iframe_only_for_payment_roles(self):
        self.fill("card:hdfc", "cc-number", "https://checkout.razorpay.com").wipe()
        with self.assertRaises(OriginRefused):
            self.fill("login:blinkit", "password", "https://checkout.razorpay.com")
        with self.assertRaises(OriginRefused):
            self.fill("addr:home", "address-line1", "https://checkout.razorpay.com")

    def test_default_binding_is_empty_so_refused_everywhere(self):
        self.v.put(Handle("login", "new"), {"username": "a", "password": "b"}, OriginBinding([], []))
        with self.assertRaises(OriginRefused):
            self.fill("login:new", "password", "https://www.blinkit.com")

    def test_refusal_does_not_decrypt(self):
        from wallet.backends import local
        calls = []
        real = local._aead_decrypt
        local._aead_decrypt = lambda *a, **k: (calls.append(1), real(*a, **k))[1]
        try:
            with self.assertRaises(OriginRefused):
                self.fill("login:blinkit", "password", "https://evil.test")
        finally:
            local._aead_decrypt = real
        self.assertEqual(calls, [])

    def test_role_must_fit_kind_and_exist(self):
        with self.assertRaises(NotFound):
            self.fill("login:blinkit", "cc-number", "https://www.blinkit.com")
        with self.assertRaises(NotFound):
            self.fill("login:nope", "password", "https://www.blinkit.com")

    def test_fallback_check_is_strict_when_origin_module_absent(self):
        check_origin("https://www.blinkit.com", "password", B)
        with self.assertRaises(OriginRefused):
            check_origin("https://sub.www.blinkit.com", "password", B)


class Items(Base):
    def test_hints_masked(self):
        self.put_basics()
        self.assertEqual(self.v.hint(Handle("card", "hdfc")).text, "Visa ••4242")
        self.assertEqual(self.v.hint(Handle("upi", "primary")).text, "UPI ••@okhdfc")
        self.assertEqual(self.v.hint(Handle("addr", "home")).text, "Home, Pune 411001")
        h = self.v.hint(Handle("login", "blinkit")).text
        self.assertEqual(h, "Blinkit: n•••@example.com")
        for hint in (self.v.hint(x).text for x in self.v.list_handles()):
            self.assertNotIn(PW, hint)
            self.assertNotIn(CARD, hint)
            self.assertNotIn(UPI, hint)

    def test_cvv_refused_by_default_and_stored_only_when_enabled(self):
        with self.assertRaises(CvvNotAllowed):
            self.v.put(Handle("card", "c"), {"number": CARD, "exp": "01/31", "cvv": "737"}, B)
        self.v.put(Handle("card", "c"), {"number": CARD, "exp": "01/31"}, B)
        with self.assertRaises(NotFound) as cm:
            self.v.get_fill(Handle("card", "c"), FillRole.CC_CSC, "https://www.blinkit.com")
        self.assertIn("cvv_not_stored", str(cm.exception))
        on = LocalVault(os.path.join(self.tmp.name, "on.json"), keystore=Keystore(self.kr), kdf=FAST, store_cvv=True)
        on.create(SecretBuf(MASTER))
        on.put(Handle("card", "c"), {"number": CARD, "exp": "01/31", "cvv": "737"}, B)
        self.assertEqual(on.get_fill(Handle("card", "c"), FillRole.CC_CSC, "https://www.blinkit.com").expose_str(), "737")

    def test_validation(self):
        with self.assertRaises(ValueError):
            self.v.put(Handle("card", "bad"), {"number": "4242424242424241", "exp": "12/30"}, B)
        with self.assertRaises(ValueError):
            self.v.put(Handle("card", "bad"), {"number": CARD, "exp": "13/30"}, B)
        with self.assertRaises(ValueError):
            self.v.put(Handle("upi", "bad"), {"upi_id": "not-a-upi"}, B)
        with self.assertRaises(ValueError):
            self.v.put(Handle("login", "bad"), {"username": "x"}, B)
        with self.assertRaises(ValueError):
            self.v.put(Handle("login", "bad"), {"username": "x", "password": "y", "bogus": "z"}, B)
        self.assertTrue(luhn_ok(CARD))

    def test_exp_forms_and_totp(self):
        self.v.put(Handle("card", "c2"), {"number": "5555 5555 5555 4444", "exp_month": "3", "exp_year": "2031"}, B)
        self.assertEqual(self.v.get_fill(Handle("card", "c2"), FillRole.CC_EXP, "https://www.blinkit.com").expose_str(), "03/31")
        self.v.put(Handle("login", "t"), {"username": "u", "password": "p", "totp_secret": "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"}, B)
        code = self.v.get_fill(Handle("login", "t"), FillRole.TOTP, "https://www.blinkit.com").expose_str()
        self.assertRegex(code, r"^\d{6}$")

    def test_totp_rfc6238_vector(self):
        self.assertEqual(totp_now("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", at=59, digits=8), "94287082")

    def test_delete_and_overwrite(self):
        self.put_basics()
        self.v.delete(Handle("upi", "primary"))
        with self.assertRaises(NotFound):
            self.v.hint(Handle("upi", "primary"))
        self.v.put(Handle("login", "blinkit"), {"username": "n", "password": "new-pass-1234"}, B)
        self.assertEqual(self.v.get_fill(Handle("login", "blinkit"), FillRole.PASSWORD, "https://www.blinkit.com").expose_str(), "new-pass-1234")

    def test_put_leaves_nothing_registered(self):
        before = redact.registered_count()
        self.put_basics()
        self.assertEqual(redact.registered_count(), before)

    def test_handle_validation(self):
        for bad in ("card", "card:", "card:UP", "bank:x", "card:a:b", "card:../x", ""):
            with self.assertRaises(InvalidHandle):
                Handle.parse(bad)
        self.assertEqual(str(Handle.parse("card:hdfc-visa")), "card:hdfc-visa")

    def test_binding_origin_validation(self):
        for bad in ("http://x.com", "https://X.com", "https://x.com/p", "*.x.com", "https://"):
            with self.assertRaises(ValueError):
                OriginBinding([bad])


class OsUnlock(Base):
    def test_enable_and_unlock_with_os_key(self):
        self.put_basics()
        self.v.enable_os_unlock()
        self.assertEqual(self.v.status()["unlock_mode"], "password+os")
        self.v.lock()
        self.v.unlock_with_os()
        self.assertEqual(len(self.v.list_handles()), 4)

    def test_os_unlock_not_enabled(self):
        self.v.lock()
        with self.assertRaises(Locked):
            self.v.unlock_with_os()

    def test_insecure_keyring_refused_fail_closed(self):
        v = LocalVault(os.path.join(self.tmp.name, "x.json"), keystore=Keystore(PlainKeyring()), kdf=FAST)
        v.create(SecretBuf(MASTER))
        with self.assertRaises(KeystoreUnavailable):
            v.enable_os_unlock()

    def test_acceptance_rules(self):
        class Fail:
            __module__ = "keyring.backends.fail"

        class Null:
            __module__ = "keyring.backends.null"

        class Win:
            __module__ = "keyring.backends.Windows"

        class Chainer:
            __module__ = "keyring.backends.chainer"
        self.assertTrue(is_acceptable_backend(FakeKeyring()))
        self.assertTrue(is_acceptable_backend(Win()))
        for bad in (PlainKeyring(), Fail(), Null(), Chainer(), object()):
            self.assertFalse(is_acceptable_backend(bad))

    def test_wrapping_key_is_32_bytes_and_only_thing_in_keychain(self):
        self.put_basics()
        self.v.enable_os_unlock()
        (k, val), = self.kr.d.items()
        self.assertEqual(len(base64.b64decode(val)), 32)
        for blob in self.kr.d.values():
            self.assertNotIn(PW, blob)


if __name__ == "__main__":
    unittest.main()
