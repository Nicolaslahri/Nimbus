"""What the wallet and shop flow need from the rewritten bridge: a per-connection key that the extension derives too,
pay tokens signed under it, calls aimed at one client, and the pairing helpers."""
import os
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import bridge_auth  # noqa: E402
import nimbus_bridge  # noqa: E402

NODE = subprocess.run(["which", "node"], capture_output=True).returncode == 0


def bare(token="ABCD-EFGH-JKLM"):
    b = nimbus_bridge.Bridge.__new__(nimbus_bridge.Bridge)
    b.token, b.clients = token, {}
    return b


class SessionKey(unittest.TestCase):
    def test_normalised_and_stable(self):
        a = nimbus_bridge.session_key("ABCD-EFGH-JKLM", "00112233445566778899aabbccddeeff", "inst-1234")
        b = nimbus_bridge.session_key("abcd efgh jklm", "00112233445566778899aabbccddeeff", "inst-1234")
        self.assertEqual(a, b)
        self.assertEqual(len(a), 32)
        self.assertNotEqual(a, nimbus_bridge.session_key("ABCD-EFGH-JKLM", "00112233445566778899aabbccddeeff", "other"))
        self.assertIsNone(nimbus_bridge.session_key("", "n", "i"))
        self.assertIsNone(nimbus_bridge.session_key("ABCD-EFGH-JKLM", "", "i"))

    @unittest.skipUnless(NODE and os.path.isdir(os.path.join(ROOT, "extension", "node_modules")), "node or jsdom missing")
    def test_extension_derives_the_same_key(self):
        want = nimbus_bridge.session_key("ABCD-EFGH-JKLM", "00112233445566778899aabbccddeeff", "inst-1234").hex()
        env = dict(os.environ, NIMBUS_SESSION_KEY_VECTOR=want)
        r = subprocess.run(["node", "--test", os.path.join(ROOT, "extension", "test", "bridge", "session-key.test.mjs")],
                           capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-1500:] + r.stderr[-500:])


class PayToken(unittest.TestCase):
    def test_token_is_made_under_the_connections_key_and_verifies(self):
        b = bare()
        sock = object()
        key = nimbus_bridge.session_key(b.token, "n" * 32, "inst")
        b.clients[sock] = {"key": key}
        tok = b.pay_token(sock, cart_hash="h", total_paise=1234, origin="https://shop.example", tab=3, frame=0)
        self.assertTrue(tok.startswith("v1."))
        ok, why = bridge_auth.verify_pay_token(tok, key, tab=3, frame=0, origin="https://shop.example", total_paise=1234)
        self.assertTrue(ok, why)
        other = nimbus_bridge.session_key(b.token, "m" * 32, "inst")      # another connection: its key differs
        ok, why = bridge_auth.verify_pay_token(tok, other, tab=3, frame=0, origin="https://shop.example", total_paise=1234)
        self.assertFalse(ok)

    def test_no_key_no_token(self):
        b = bare()
        sock = object()
        b.clients[sock] = {"key": None}
        self.assertEqual(b.pay_token(sock, cart_hash="h", total_paise=1, origin="https://a", tab=1), "")
        self.assertEqual(b.pay_token(object(), cart_hash="h", total_paise=1, origin="https://a", tab=1), "")


class Pairing(unittest.TestCase):
    def test_start_and_forget(self):
        with mock.patch.dict(os.environ, {"NIMBUS_BRIDGE_TOKEN_FILE": os.path.join(os.environ.get("TMPDIR", "/tmp"), "nb-test-token-%d" % os.getpid())}):
            path = os.environ["NIMBUS_BRIDGE_TOKEN_FILE"]
            try:
                b = bare(None)
                b._drop = lambda *a, **k: None
                code = b.start_pairing()
                self.assertRegex(code, r"^[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$")
                self.assertEqual(b.start_pairing(), code)
                b.clients[object()] = {}
                dropped = []
                b._drop = lambda c, why="", code="": dropped.append(why)
                b.forget_pairing()
                self.assertNotEqual(b.token, code)
                self.assertEqual(dropped, ["pairing forgotten"])
            finally:
                if os.path.exists(path):
                    os.remove(path)


if __name__ == "__main__":
    unittest.main()
