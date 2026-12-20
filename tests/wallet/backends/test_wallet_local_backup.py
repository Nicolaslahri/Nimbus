# SPDX-License-Identifier: MIT
"""Local vault age-format backup and restore."""
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
try:
    import pyrage  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False
from wallet.backends.base import AuthFailed, BackendUnavailable, Locked, SecretBuf  # noqa: E402
from wallet.backends.local import CvvNotAllowed, KdfParams, LocalVault  # noqa: E402
from wallet.models import FillRole, Handle, OriginBinding  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402

B = OriginBinding(["https://www.blinkit.com"], [])
CARD, PW, UPI = "4242424242424242", "CANARY-backup-pw-3", "backup.canary@okhdfc"
PASS = "a long backup passphrase"


def vault(d, name="v.json", **kw):
    v = LocalVault(os.path.join(d, name), kdf=KdfParams.minimum(), **kw)
    with SecretBuf("master password 123", "m") as m:
        v.create(m)
    return v


@unittest.skipUnless(HAVE, "pyrage not installed")
class TestBackup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.v = vault(self.d, store_cvv=True)
        self.v.put(Handle.parse("login:blinkit"), {"username": "u@example.com", "password": PW}, B, label="Blinkit")
        self.v.put(Handle.parse("card:visa"), {"number": CARD, "exp": "03/30", "cvv": "737", "name": "T U"}, B, label="Visa")
        self.v.put(Handle.parse("upi:primary"), {"upi_id": UPI}, B)
        self.path = os.path.join(self.d, "backup.age")

    def tearDown(self):
        self.v.lock()
        self.tmp.cleanup()

    def test_file_is_age_encrypted_private_and_has_no_plaintext(self):
        with SecretBuf(PASS, "p") as p:
            self.assertEqual(self.v.export_backup(self.path, p), 3)
        raw = open(self.path, "rb").read()
        self.assertTrue(raw.startswith(b"age-encryption.org/v1"))
        for s in (PW, CARD, UPI, b"blinkit", b"login:"):
            self.assertNotIn(s if isinstance(s, bytes) else s.encode(), raw)
        assert_mode(self, self.path, 0o600)

    def test_roundtrip_into_fresh_vault(self):
        with SecretBuf(PASS, "p") as p:
            self.v.export_backup(self.path, p)
            w = vault(self.d, "w.json", store_cvv=True)
            self.assertEqual(w.import_backup(self.path, p), 3)
        self.assertEqual([str(h) for h in w.list_handles()], ["card:visa", "login:blinkit", "upi:primary"])
        with w.get_fill(Handle.parse("login:blinkit"), FillRole.PASSWORD, "https://www.blinkit.com") as s:
            self.assertEqual(s.expose_str(), PW)
        self.assertEqual(w.hint(Handle.parse("card:visa")).text, "Visa ••4242 (Visa)")
        with w.get_fill(Handle.parse("card:visa"), FillRole.CC_CSC, "https://www.blinkit.com") as s:
            self.assertEqual(s.expose_str(), "737")
        w.lock()

    def test_import_obeys_cvv_rule_of_target(self):
        with SecretBuf(PASS, "p") as p:
            self.v.export_backup(self.path, p)
            w = vault(self.d, "w2.json", store_cvv=False)
            with self.assertRaises(CvvNotAllowed):
                w.import_backup(self.path, p)
        w.lock()

    def test_wrong_passphrase_and_tamper(self):
        with SecretBuf(PASS, "p") as p:
            self.v.export_backup(self.path, p)
        w = vault(self.d, "w3.json", store_cvv=True)
        with SecretBuf("another long passphrase", "p") as bad, self.assertRaises(AuthFailed):
            w.import_backup(self.path, bad)
        raw = bytearray(open(self.path, "rb").read())
        raw[-5] ^= 1
        open(self.path, "wb").write(bytes(raw))
        with SecretBuf(PASS, "p") as p, self.assertRaises(AuthFailed):
            w.import_backup(self.path, p)
        self.assertEqual(w.list_handles(), [])
        w.lock()

    def test_short_passphrase_and_locked(self):
        with SecretBuf("short", "p") as p, self.assertRaises(ValueError):
            self.v.export_backup(self.path, p)
        self.assertFalse(os.path.exists(self.path))
        self.v.lock()
        with SecretBuf(PASS, "p") as p, self.assertRaises(Locked):
            self.v.export_backup(self.path, p)

    def test_not_a_backup(self):
        import pyrage
        open(self.path, "wb").write(pyrage.passphrase.encrypt(b'{"hello": 1}', PASS))
        with SecretBuf(PASS, "p") as p, self.assertRaises(ValueError):
            self.v.import_backup(self.path, p)
        with SecretBuf(PASS, "p") as p, self.assertRaises(BackendUnavailable):
            self.v.import_backup(os.path.join(self.d, "missing.age"), p)


if __name__ == "__main__":
    unittest.main()
