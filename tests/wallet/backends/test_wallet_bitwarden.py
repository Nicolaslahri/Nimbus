# SPDX-License-Identifier: MIT
"""Bitwarden/Vaultwarden adapter against a fake `bw`. Nothing contacts a real server."""
import base64
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.dirname(__file__))
from wallet import redact  # noqa: E402
from wallet.backends._cli import BinaryChanged, BinaryPins, CliTimeout  # noqa: E402
from wallet.backends.base import AuthFailed, Backend, BackendUnavailable, Locked, NotFound, OriginRefused, SecretBuf  # noqa: E402
from wallet.backends.bitwarden import BitwardenBackend, BitwardenConfig, create, normalise_server_url  # noqa: E402
from wallet.models import FillRole, Handle, OriginBinding  # noqa: E402
from wallet_cli_fakes import BW, Shim, is_private  # noqa: E402

ORG, COL = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
MASTER = "correct horse battery staple"
SESSION = "sessionKEY" + "A" * 50 + "=="
PW, CARD, CVV, UPI = "CANARY-pw-7f3a9c!x", "4242424242424242", "737", "canary.user@okhdfc"
TOTP_SECRET = "JBSWY3DPEHPK3PXP"
BLINKIT = "https://blinkit.com"
RAZORPAY = "https://checkout.razorpay.com"


def cf(**kw):
    return [{"name": k.replace("_", ":", 1), "value": v, "type": 0} for k, v in kw.items()]


def item(i, typ, name, fields, **kw):
    d = {"id": "%08d-0000-4000-8000-000000000000" % i, "organizationId": ORG, "collectionIds": [COL], "type": typ,
         "name": name, "reprompt": 0, "deletedDate": None, "fields": fields}
    d.update(kw)
    return d


def items():
    return [
        item(1, 1, "Blinkit", cf(nimbus_handle="login:blinkit"),
             login={"username": "user@example.com", "password": PW, "totp": TOTP_SECRET,
                    "uris": [{"uri": "https://blinkit.com/", "match": 1}, {"uri": "http://insecure.test/"}]}),
        item(2, 3, "HDFC Visa", cf(nimbus_handle="card:hdfc-visa", nimbus_origins=BLINKIT,
                                   nimbus_payment_origins=RAZORPAY),
             card={"cardholderName": "Test User", "number": CARD, "expMonth": "3", "expYear": "2030", "code": CVV}),
        item(3, 4, "Home", cf(nimbus_handle="addr:home", nimbus_origins=BLINKIT),
             identity={"firstName": "Test", "lastName": "User", "address1": "12 Test Road", "address2": "Flat 4",
                       "city": "Pune", "state": "MH", "postalCode": "411001", "phone": "+910000000000"}),
        item(4, 2, "UPI", cf(nimbus_handle="upi:primary", nimbus_origins=BLINKIT, nimbus_payment_origins=RAZORPAY)
             + [{"name": "nimbus:upi_id", "value": UPI, "type": 1}], secureNote={"type": 0}),
        # noise that must never be offered
        item(5, 1, "No handle", [], login={"username": "x", "password": "y"}),
        item(6, 1, "Other collection", cf(nimbus_handle="login:elsewhere"), collectionIds=["cccccccc-cccc-4ccc-8ccc-cccccccccccc"],
             login={"username": "x", "password": "y"}),
        item(7, 1, "Reprompt", cf(nimbus_handle="login:guarded"), reprompt=1, login={"username": "x", "password": "y"}),
        item(8, 1, "Trashed", cf(nimbus_handle="login:trashed"), deletedDate="2026-01-01T00:00:00Z",
             login={"username": "x", "password": "y"}),
        item(9, 1, "Dup A", cf(nimbus_handle="login:dup"), login={"username": "a", "password": "p"}),
        item(10, 1, "Dup B", cf(nimbus_handle="login:dup"), login={"username": "b", "password": "q"}),
        item(11, 3, "Bad card", cf(nimbus_handle="card:bad"), card={"number": "4242424242424241"}),
        item(12, 1, "Kind mismatch", cf(nimbus_handle="card:wrongtype"), login={"username": "x", "password": "y"}),
    ]


class BWBase(unittest.TestCase):
    store_cvv = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.shim = Shim("bw", BW, {
            "status": "unauthenticated", "server": None, "email": "me@example.com", "master": MASTER,
            "session": SESSION, "client_id": "user.cid", "client_secret": "csecret-CANARY",
            "collections": [{"id": COL, "organizationId": ORG, "name": "Nimbus Wallet"},
                            {"id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd", "organizationId": ORG, "name": "Other"}],
            "items": items(), "totp": "246810"})
        self.addCleanup(self.shim.cleanup)
        self.pins = BinaryPins(os.path.join(self.tmp.name, "pins.json"))
        self.appdata = os.path.join(self.tmp.name, "bw-data")
        self.b = self.make()
        self.addCleanup(self.b.lock)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, **cfg):
        c = dict(server_url="https://vault.test:8443", email="me@example.com", bw_path=self.shim.path,
                 appdata_dir=self.appdata)
        c.update(cfg)
        api = c.pop("api_key", None)
        return BitwardenBackend(BitwardenConfig(**c), pins=self.pins, store_cvv=self.store_cvv, api_key=api)

    def unlock(self, b=None, pw=MASTER):
        with SecretBuf(pw, "master") as s:
            (b or self.b).unlock(s)

    def fill(self, handle, role, origin=BLINKIT):
        with self.b.get_fill(Handle.parse(handle), role, origin) as s:
            return s.expose_str()

    def argv_blob(self):
        return "\0".join("\0".join(a) for a in self.shim.commands())


class TestProtocolAndIndex(BWBase):
    def test_is_backend(self):
        self.assertIsInstance(self.b, Backend)

    def test_locked_by_default_and_status_is_cheap(self):
        n = len(self.shim.calls())
        st = self.b.status()
        self.assertEqual(st["state"], "locked")
        self.assertEqual(len(self.shim.calls()), n)          # status() never spawns bw
        with self.assertRaises(Locked):
            self.b.list_handles()
        with self.assertRaises(Locked):
            self.b.get_fill(Handle.parse("login:blinkit"), FillRole.PASSWORD, BLINKIT)

    def test_unlock_lists_only_valid_wallet_items(self):
        self.unlock()
        self.assertEqual([str(h) for h in self.b.list_handles()],
                         ["addr:home", "card:hdfc-visa", "login:blinkit", "upi:primary"])
        st = self.b.status()
        self.assertEqual((st["state"], st["items"], st["ambiguous_handles"], st["reprompt_skipped"]), ("unlocked", 4, 1, 1))

    def test_hints_are_masked(self):
        self.unlock()
        h = {str(x): self.b.hint(x).text for x in self.b.list_handles()}
        self.assertEqual(h["card:hdfc-visa"], "Visa ••4242 (HDFC Visa)")
        self.assertEqual(h["upi:primary"], "UPI ••@okhdfc")
        self.assertEqual(h["addr:home"], "Home, Pune 411001")
        self.assertTrue(h["login:blinkit"].startswith("Blinkit: u"))
        blob = json.dumps(h)
        for secret in (PW, CARD, CVV, "canary.user", "user@example.com", "12 Test Road"):
            self.assertNotIn(secret, blob)

    def test_bindings_from_item(self):
        self.unlock()
        self.assertEqual(self.b.binding(Handle.parse("login:blinkit")).origins, [BLINKIT])     # https URI only, http dropped
        c = self.b.binding(Handle.parse("card:hdfc-visa"))
        self.assertEqual((c.origins, c.payment_iframe_origins), ([BLINKIT], [RAZORPAY]))

    def test_unknown_handle(self):
        self.unlock()
        with self.assertRaises(NotFound):
            self.b.hint(Handle.parse("login:nope"))


class TestFill(BWBase):
    def setUp(self):
        super().setUp()
        self.unlock()

    def test_login_fields(self):
        self.assertEqual(self.fill("login:blinkit", FillRole.USERNAME), "user@example.com")
        self.assertEqual(self.fill("login:blinkit", FillRole.PASSWORD), PW)
        self.assertEqual(self.fill("login:blinkit", FillRole.TOTP), "246810")
        self.assertIn(["get", "totp", "00000001-0000-4000-8000-000000000000"], self.shim.commands())

    def test_card_address_upi_fields(self):
        o = BLINKIT
        self.assertEqual(self.fill("card:hdfc-visa", FillRole.CC_NUMBER, o), CARD)
        self.assertEqual(self.fill("card:hdfc-visa", FillRole.CC_EXP, o), "03/30")
        self.assertEqual(self.fill("card:hdfc-visa", FillRole.CC_NAME, o), "Test User")
        self.assertEqual(self.fill("addr:home", FillRole.ADDRESS_LINE1, o), "12 Test Road")
        self.assertEqual(self.fill("addr:home", FillRole.ADDRESS_POSTAL, o), "411001")
        self.assertEqual(self.fill("addr:home", FillRole.PHONE, o), "+910000000000")
        self.assertEqual(self.fill("upi:primary", FillRole.UPI_ID, o), UPI)

    def test_cvv_not_released_by_default_and_not_even_fetched(self):
        n = len(self.shim.calls())
        with self.assertRaises(NotFound) as cm:
            self.b.get_fill(Handle.parse("card:hdfc-visa"), FillRole.CC_CSC, BLINKIT)
        self.assertEqual(str(cm.exception), "cvv_not_stored")
        self.assertEqual(len(self.shim.calls()), n)

    def test_origin_gate_runs_before_any_subprocess(self):
        n = len(self.shim.calls())
        for origin in ("https://evil.test", "https://blinkit.com.evil.test", "http://blinkit.com",
                       "https://xn--blinkt-3ya.com", "https://BLINKIT.com.", "https://blinkit.com/path"):
            with self.subTest(origin=origin), self.assertRaises(OriginRefused):
                self.b.get_fill(Handle.parse("login:blinkit"), FillRole.PASSWORD, origin)
        self.assertEqual(len(self.shim.calls()), n)

    def test_login_never_goes_to_payment_iframe(self):
        self.b._index["login:blinkit"].binding = OriginBinding([BLINKIT], [RAZORPAY])
        with self.assertRaises(OriginRefused):
            self.b.get_fill(Handle.parse("login:blinkit"), FillRole.PASSWORD, RAZORPAY)
        with self.assertRaises(OriginRefused):
            self.b.get_fill(Handle.parse("addr:home"), FillRole.ADDRESS_LINE1, RAZORPAY)
        self.assertEqual(self.fill("card:hdfc-visa", FillRole.CC_NUMBER, RAZORPAY), CARD)   # payment roles may

    def test_role_must_fit_kind(self):
        with self.assertRaises(NotFound):
            self.b.get_fill(Handle.parse("upi:primary"), FillRole.PASSWORD, BLINKIT)

    def test_item_moved_out_of_collection_after_index(self):
        s = self.shim.state()
        s["items"][0]["collectionIds"] = []
        self.shim.set_state(s)
        with self.assertRaises(NotFound):
            self.b.get_fill(Handle.parse("login:blinkit"), FillRole.PASSWORD, BLINKIT)

    def test_item_handle_swapped_after_index(self):
        s = self.shim.state()
        s["items"][0]["fields"] = cf(nimbus_handle="login:other")
        self.shim.set_state(s)
        with self.assertRaises(NotFound):
            self.b.get_fill(Handle.parse("login:blinkit"), FillRole.PASSWORD, BLINKIT)

    def test_reprompt_set_after_index_is_honoured(self):
        s = self.shim.state()
        s["items"][0]["reprompt"] = 1
        self.shim.set_state(s)
        with self.assertRaises(Locked):
            self.b.get_fill(Handle.parse("login:blinkit"), FillRole.PASSWORD, BLINKIT)

    def test_secret_value_is_registered_with_redactor_and_wipes(self):
        buf = self.b.get_fill(Handle.parse("login:blinkit"), FillRole.PASSWORD, BLINKIT)
        self.assertNotIn(PW, repr(buf) + str(buf) + f"{buf}")
        self.assertNotIn(PW, redact.scrub_line(f"x {PW} y"))
        buf.wipe()
        self.assertTrue(buf.wiped)


class TestCvvOption(BWBase):
    store_cvv = True

    def test_cvv_released_only_when_option_on(self):
        self.unlock()
        self.assertEqual(self.fill("card:hdfc-visa", FillRole.CC_CSC), CVV)


class TestSecretsNeverInArgv(BWBase):
    def test_full_session_argv_clean_and_secret_channels(self):
        self.unlock()
        for h, r in (("login:blinkit", FillRole.PASSWORD), ("login:blinkit", FillRole.TOTP),
                     ("card:hdfc-visa", FillRole.CC_NUMBER), ("upi:primary", FillRole.UPI_ID)):
            self.fill(h, r)
        self.b.put(Handle.parse("login:amazon"), {"username": "amz@example.com", "password": "AMZ-CANARY-pw-1"},
                   OriginBinding(["https://www.amazon.in"], []), label="Amazon")
        self.b.delete(Handle.parse("login:amazon"))
        self.b.lock()
        blob = self.argv_blob()
        for secret in (MASTER, SESSION, PW, CARD, CVV, UPI, "AMZ-CANARY-pw-1", "csecret-CANARY", TOTP_SECRET):
            self.assertNotIn(secret, blob)
        calls = self.shim.calls()
        # master password only ever in the private env var of unlock/login calls
        for c in calls:
            if "NIMBUS_BW_PW" in c["env"]:
                self.assertTrue(c["argv"][0] in ("login", "unlock"))
                self.assertIn("--passwordenv", c["argv"])
                self.assertEqual(c["env"]["NIMBUS_BW_PW"], MASTER)
            self.assertNotIn(MASTER, c["stdin"])
        # the session reaches children by environment only, and only for calls that need it
        self.assertTrue(any(c["env"].get("BW_SESSION") == SESSION for c in calls))
        self.assertFalse(any(c["argv"][0] in ("status", "unlock", "login", "lock") and "BW_SESSION" in c["env"] for c in calls))

    def test_writes_use_stdin_not_argv(self):
        self.unlock()
        self.b.put(Handle.parse("login:amazon"), {"username": "amz@example.com", "password": "AMZ-CANARY-pw-1"},
                   OriginBinding(["https://www.amazon.in"], []), label="Amazon")
        create_calls = [c for c in self.shim.calls() if c["argv"][:2] == ["create", "item"]]
        self.assertEqual(len(create_calls), 1)
        self.assertEqual(create_calls[0]["argv"], ["create", "item", "--nointeraction"])
        body = json.loads(base64.b64decode(create_calls[0]["stdin"]))
        self.assertEqual((body["organizationId"], body["collectionIds"]), (ORG, [COL]))
        self.assertEqual(body["login"]["password"], "AMZ-CANARY-pw-1")
        self.assertIn(Handle.parse("login:amazon"), self.b.list_handles())
        self.assertEqual(self.fill("login:amazon", FillRole.PASSWORD, "https://www.amazon.in"), "AMZ-CANARY-pw-1")

    def test_put_rejects_cvv_unless_option(self):
        self.unlock()
        from wallet.backends.local import CvvNotAllowed
        with self.assertRaises(CvvNotAllowed):
            self.b.put(Handle.parse("card:new"), {"number": CARD, "cvv": "123"}, OriginBinding([BLINKIT], []))

    def test_put_card_roundtrip_and_overwrite_edits(self):
        self.unlock()
        self.b.put(Handle.parse("card:new"), {"number": "5555 5555 5555 4444", "exp_month": "12", "exp_year": "2031",
                                              "name": "N U"}, OriginBinding([BLINKIT], [RAZORPAY]), label="New")
        self.assertEqual(self.b.hint(Handle.parse("card:new")).text, "Mastercard ••4444 (New)")
        self.assertEqual(self.fill("card:new", FillRole.CC_EXP), "12/31")
        self.b.put(Handle.parse("card:new"), {"number": "5555555555554444", "exp": "01/32"}, OriginBinding([BLINKIT], []))
        self.assertTrue(any(c[:2] == ["edit", "item"] for c in self.shim.commands()))
        self.assertEqual(self.fill("card:new", FillRole.CC_EXP), "01/32")

    def test_set_binding_edits_fields(self):
        self.unlock()
        self.b.set_binding(Handle.parse("addr:home"), OriginBinding(["https://www.zepto.com"], []))
        self.assertEqual(self.b.binding(Handle.parse("addr:home")).origins, ["https://www.zepto.com"])
        with self.assertRaises(OriginRefused):
            self.b.get_fill(Handle.parse("addr:home"), FillRole.ADDRESS_LINE1, BLINKIT)

    def test_delete_goes_to_trash_by_default_and_checks_membership(self):
        self.unlock()
        self.b.delete(Handle.parse("upi:primary"))
        dels = [c for c in self.shim.commands() if c[0] == "delete"]
        self.assertEqual(len(dels), 1)
        self.assertNotIn("--permanent", dels[0])
        with self.assertRaises(NotFound):
            self.b.hint(Handle.parse("upi:primary"))


class TestLifecycle(BWBase):
    def test_wrong_password_and_throttle(self):
        for _ in range(5):
            with self.assertRaises(AuthFailed):
                self.unlock(pw="wrong password here")
            self.assertEqual(self.b.status()["state"], "locked")
        n = len(self.shim.calls())
        with self.assertRaises(Locked) as cm:
            self.unlock(pw=MASTER)                         # correct password is refused while throttled
        self.assertIn("too many wrong attempts", str(cm.exception))
        self.assertEqual(len(self.shim.calls()), n)

    def test_throttle_clears_with_time_and_success(self):
        clock = [1000.0]
        b = self.make()
        b._throttle._mono = lambda: clock[0]
        for _ in range(5):
            with self.assertRaises(AuthFailed):
                self.unlock(b, "wrong password here")
        clock[0] += 5
        self.unlock(b)
        self.assertEqual(b.status()["state"], "unlocked")

    def test_error_text_never_echoes_stderr(self):
        self.shim.update(status="locked", server="https://vault.test:8443")
        with self.assertRaises(AuthFailed) as cm:
            self.unlock(pw="wrong password here")
        self.assertNotIn("wrong password here", str(cm.exception))
        self.assertNotIn("Invalid master password", str(cm.exception))

    def test_lock_wipes_session_calls_bw_lock_and_forgets_index(self):
        self.unlock()
        sess = self.b._session
        self.b.lock()
        self.assertTrue(sess.wiped)
        self.assertIsNone(self.b._session)
        self.assertIn(["lock"], self.shim.commands())
        with self.assertRaises(Locked):
            self.b.get_fill(Handle.parse("login:blinkit"), FillRole.PASSWORD, BLINKIT)
        self.assertEqual(self.b.status()["state"], "locked")

    def test_lock_still_wipes_when_bw_is_gone(self):
        self.unlock()
        os.unlink(self.shim.path)
        self.b.lock()
        self.assertIsNone(self.b._session)

    def test_session_registered_with_redactor_until_lock(self):
        self.unlock()
        self.assertIn("REDACT", redact.scrub_line(f"leak {SESSION}").upper())
        self.b.lock()
        self.assertNotIn("REDACT", redact.scrub_line(f"leak {SESSION}").upper())

    def test_failed_unlock_leaves_no_session(self):
        with self.assertRaises(AuthFailed):
            self.unlock(pw="wrong password here")
        self.assertIsNone(self.b._session)

    def test_no_bw_serve_ever(self):
        self.unlock()
        self.fill("login:blinkit", FillRole.PASSWORD)
        self.assertFalse(any(c[0] == "serve" for c in self.shim.commands()))

    def test_create_and_os_unlock_unsupported(self):
        with SecretBuf("x" * 12, "m") as s, self.assertRaises(BackendUnavailable):
            self.b.create(s)
        with self.assertRaises(Locked):
            self.b.unlock_with_os()

    def test_forget_all_logs_out_and_removes_private_dir(self):
        self.unlock()
        self.assertTrue(os.path.isdir(self.appdata))
        self.b.forget_all()
        self.assertIn(["logout"], self.shim.commands())
        self.assertFalse(os.path.exists(self.appdata))
        self.assertEqual(self.b.status()["state"], "locked")


class TestProcessHygiene(BWBase):
    def test_private_appdata_and_env(self):
        with mock.patch.dict(os.environ, {"NODE_TLS_REJECT_UNAUTHORIZED": "0", "CANARY_PARENT_ENV": "leak-me",
                                          "BITWARDENCLI_DEBUG": "true", "NODE_OPTIONS": "--inspect"}):
            b = self.make(ca_cert=self.ca())
            self.unlock(b)
            self.fill_b(b)
        self.assertTrue(is_private(self.appdata))
        for c in self.shim.calls():
            self.assertEqual(c["env"]["BITWARDENCLI_APPDATA_DIR"], self.appdata)
            self.assertNotIn("NODE_TLS_REJECT_UNAUTHORIZED", c["env_keys"])
            self.assertNotIn("CANARY_PARENT_ENV", c["env_keys"])
            self.assertNotIn("BITWARDENCLI_DEBUG", c["env_keys"])
            self.assertNotIn("NODE_OPTIONS", c["env_keys"])
            self.assertEqual(c["env"]["NODE_EXTRA_CA_CERTS"], self.ca())

    def ca(self):
        p = os.path.join(self.tmp.name, "ca.pem")
        open(p, "w").write("-----BEGIN CERTIFICATE-----\n-----END CERTIFICATE-----\n")
        return p

    def fill_b(self, b):
        with b.get_fill(Handle.parse("login:blinkit"), FillRole.USERNAME, BLINKIT) as s:
            self.assertEqual(s.expose_str(), "user@example.com")

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_permissive_appdata_dir_is_tightened(self):
        os.makedirs(self.appdata, mode=0o755)
        os.chmod(self.appdata, 0o755)
        self.unlock()
        self.assertTrue(is_private(self.appdata))

    def test_ca_cert_must_exist(self):
        with self.assertRaises(BackendUnavailable):
            self.make(ca_cert="/nonexistent/ca.pem")
        with self.assertRaises(BackendUnavailable):
            self.make(ca_cert="relative.pem")

    def test_timeout(self):
        self.shim.update(sleep=3)
        b = self.make(timeout=0.5)
        t = time.monotonic()
        with self.assertRaises(CliTimeout):
            self.unlock(b)
        self.assertLess(time.monotonic() - t, 2.5)

    def test_stderr_never_in_messages(self):
        self.shim.update(status="locked", server="https://vault.test:8443", session="short-bad")
        # bw prints a session that fails our own format check -> fixed message, no echo of what it printed
        with self.assertRaises(BackendUnavailable) as cm:
            self.unlock()
        self.assertNotIn("short-bad", str(cm.exception))


class TestBinaryPinning(BWBase):
    def test_first_use_pins_then_swap_is_refused(self):
        self.unlock()
        pins = json.load(open(self.pins.path))
        self.assertEqual(pins["bw"]["path"], os.path.realpath(self.shim.path))
        self.assertEqual(len(pins["bw"]["sha256"]), 64)
        self.b.lock()
        with open(self.shim.path, "a") as f:
            f.write("\n# trojan\n")
        b2 = self.make()
        with self.assertRaises(BinaryChanged):
            self.unlock(b2)
        self.assertEqual(b2.status()["state"], "locked")
        self.pins.approve("bw", self.shim.path)             # explicit user action
        self.unlock(b2)
        self.assertEqual(b2.status()["state"], "unlocked")

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_world_writable_binary_refused(self):
        os.chmod(self.shim.path, 0o777)
        with self.assertRaises(BackendUnavailable):
            self.unlock()

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_world_writable_directory_refused(self):
        os.chmod(self.shim.dir, 0o777)
        with self.assertRaises(BackendUnavailable):
            self.unlock()

    def test_missing_binary(self):
        b = self.make(bw_path="/nonexistent/bw")
        with self.assertRaises(BackendUnavailable):
            self.unlock(b)

    def test_relative_path_refused(self):
        b = self.make(bw_path="bw")
        with mock.patch("shutil.which", return_value=None), self.assertRaises(BackendUnavailable):
            self.unlock(b)


class TestServerAndLogin(BWBase):
    def test_server_url_rules(self):
        self.assertEqual(normalise_server_url("https://vault.test:8443/"), "https://vault.test:8443")
        self.assertEqual(normalise_server_url("http://localhost:8080"), "http://localhost:8080")
        for bad in ("http://vault.test", "ftp://x", "https://u:p@vault.test", "https://", "https://v.test/?a=b", "x"):
            with self.subTest(bad=bad), self.assertRaises(BackendUnavailable):
                normalise_server_url(bad)

    def test_config_server_runs_while_logged_out_then_login_by_email(self):
        self.unlock()
        cmds = self.shim.commands()
        self.assertEqual(cmds[0][:1], ["status"])
        self.assertIn(["config", "server", "https://vault.test:8443"], cmds)
        self.assertTrue(any(c[0] == "login" and c[1] == "me@example.com" for c in cmds))
        self.assertEqual(self.shim.state()["server"], "https://vault.test:8443")

    def test_logged_in_to_other_server_is_refused(self):
        self.shim.update(status="locked", server="https://evil.test")
        with self.assertRaises(BackendUnavailable) as cm:
            self.unlock()
        self.assertIn("different server", str(cm.exception))
        self.assertIsNone(self.b._session)

    def test_logged_in_as_other_account_is_refused(self):
        self.shim.update(status="locked", server="https://vault.test:8443", email="someone@else.test")
        with self.assertRaises(BackendUnavailable):
            self.unlock()

    def test_already_logged_in_just_unlocks(self):
        self.shim.update(status="locked", server="https://vault.test:8443")
        self.unlock()
        cmds = self.shim.commands()
        self.assertFalse(any(c[0] in ("login", "config") for c in cmds))

    def test_api_key_login_uses_env_and_wipes(self):
        cid, csec = SecretBuf("user.cid", "k"), SecretBuf("csecret-CANARY", "k")
        b = self.make(email=None, api_key=lambda: (cid, csec))
        self.unlock(b)
        c = [x for x in self.shim.calls() if x["argv"][:2] == ["login", "--apikey"]][0]
        self.assertEqual((c["env"]["BW_CLIENTID"], c["env"]["BW_CLIENTSECRET"]), ("user.cid", "csecret-CANARY"))
        self.assertTrue(cid.wiped and csec.wiped)
        self.assertNotIn("csecret-CANARY", self.argv_blob())
        self.assertEqual(b.status()["state"], "unlocked")

    def test_bad_api_key(self):
        b = self.make(email=None, api_key=lambda: (SecretBuf("x.y", "k"), SecretBuf("nope", "k")))
        with self.assertRaises(AuthFailed):
            self.unlock(b)

    def test_not_logged_in_and_no_credentials(self):
        b = self.make(email=None)
        with self.assertRaises(BackendUnavailable):
            self.unlock(b)

    def test_two_factor_account_gets_clear_message_not_a_code_in_argv(self):
        self.shim.update(twofactor=True)
        with self.assertRaises(BackendUnavailable) as cm:
            self.unlock()
        self.assertIn("API key", str(cm.exception))


class TestCollectionScoping(BWBase):
    def test_collection_missing(self):
        s = self.shim.state()
        s["collections"] = []
        self.shim.set_state(s)
        with self.assertRaises(BackendUnavailable):
            self.unlock()
        self.assertEqual(self.b.status()["state"], "locked")

    def test_two_orgs_same_name_needs_org_id(self):
        s = self.shim.state()
        s["collections"].append({"id": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
                                 "organizationId": "ffffffff-ffff-4fff-8fff-ffffffffffff", "name": "Nimbus Wallet"})
        self.shim.set_state(s)
        with self.assertRaises(BackendUnavailable):
            self.unlock()
        self.unlock(self.make(org_id=ORG))

    def test_list_call_is_scoped(self):
        self.unlock()
        lst = [c for c in self.shim.commands() if c[:2] == ["list", "items"]][0]
        self.assertEqual((lst[lst.index("--collectionid") + 1], lst[lst.index("--organizationid") + 1]), (COL, ORG))

    def test_item_claiming_wrong_org_is_ignored_even_if_listed(self):
        s = self.shim.state()
        s["items"][0]["organizationId"] = "ffffffff-ffff-4fff-8fff-ffffffffffff"
        self.shim.set_state(s)
        self.unlock()                                       # fake returns it only if org matches; now it does not
        self.assertNotIn("login:blinkit", [str(h) for h in self.b.list_handles()])

    def test_honour_reprompt_can_be_turned_off(self):
        b = self.make(honour_reprompt=False)
        self.unlock(b)
        self.assertIn("login:guarded", [str(h) for h in b.list_handles()])


class TestFactory(unittest.TestCase):
    def test_create_reads_options_and_settings(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NIMBUS_WALLET_DIR": d}):
            json.dump({"server_url": "https://vault.home:8443", "email": "a@b.test", "collection": "Mine",
                       "honour_reprompt": False}, open(os.path.join(d, "backend-bitwarden.json"), "w"))
            b = create(None)
            self.assertEqual((b.cfg.server_url, b.cfg.collection, b.cfg.honour_reprompt),
                             ("https://vault.home:8443", "Mine", False))
            self.assertEqual(b.status()["state"], "locked")

    def test_create_with_bad_options_fails_closed(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NIMBUS_WALLET_DIR": d}):
            json.dump({"server_url": "http://vault.home"}, open(os.path.join(d, "backend-bitwarden.json"), "w"))
            with self.assertRaises(BackendUnavailable):
                create(None)

    def test_service_make_backend_finds_it(self):
        from wallet.config import Settings
        from wallet.service import make_backend
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NIMBUS_WALLET_DIR": d}):
            self.assertEqual(make_backend(Settings(backend="bitwarden")).name, "bitwarden")


if __name__ == "__main__":
    unittest.main()
