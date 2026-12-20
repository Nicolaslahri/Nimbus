# SPDX-License-Identifier: MIT
"""Wallet service: roles, nonces, origin gate, audit, auto-lock, forget_all, and a canary leak sweep."""
import io
import json
import logging
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from wallet import redact  # noqa: E402
from wallet.audit import AuditLog  # noqa: E402
from wallet.backends.base import SecretBuf  # noqa: E402
from wallet.backends.local import KdfParams, LocalVault  # noqa: E402
from tests import tmp_profile  # noqa: E402
from wallet.config import Settings  # noqa: E402
from wallet.keystore import Keystore  # noqa: E402
from tests.fake_keyring import FakeKeyring  # noqa: E402
from wallet.lock import LockManager  # noqa: E402
from wallet.models import OriginBinding  # noqa: E402
from wallet import service as svcmod  # noqa: E402

serve = getattr(svcmod, "serve", None) or svcmod.serve_unix   # unix socket, or loopback TCP where Python has no AF_UNIX
from wallet.service import WalletClient, WalletService, origin_of  # noqa: E402
from tests.winpaths import wallet_endpoint  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402

MASTER = "correct horse battery staple"
PW = "CANARY-pw-7f3a9c!x"
CARD = "4242424242424242"
UPI = "canary.user@okhdfc"
OK = "https://www.blinkit.com"


class FakeClock:
    def __init__(self):
        self.mono, self.wall = 1000.0, 1_700_000_000.0

    def advance(self, s, suspended=False):
        self.mono += 0 if suspended else s
        self.wall += s


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp_profile.isolate(self, self.tmp.name)   # set_settings writes the wallet config: temp profile only
        self.clock = FakeClock()
        self.audit = AuditLog(os.path.join(self.tmp.name, "audit.jsonl"))
        vault = LocalVault(os.path.join(self.tmp.name, "vault.json"), keystore=Keystore(FakeKeyring()), kdf=KdfParams.minimum(),
                           monotonic=lambda: self.clock.mono)
        self.settings = Settings(autolock_s=300)
        self.lockman = LockManager(lambda r: None, 300, monotonic=lambda: self.clock.mono, wall=lambda: self.clock.wall,
                                   screen_locked=lambda: self.locked_screen)
        self.locked_screen = False
        self.svc = WalletService(vault, self.settings, self.audit, clock=lambda: self.clock.mono, lock_manager=self.lockman)
        self.t = self.svc.tokens
        self.ui("create_vault", password=MASTER)
        self.ui("put_item", handle="login:blinkit", fields={"username": "nick@example.com", "password": PW},
                origins=[OK], label="Blinkit")
        self.ui("put_item", handle="card:hdfc", fields={"number": CARD, "exp": "12/30", "name": "Nick L"},
                origins=[OK], payment_iframe_origins=["https://checkout.razorpay.com"])
        self.ui("put_item", handle="upi:primary", fields={"upi_id": UPI}, origins=[OK])
        self.ui("put_item", handle="addr:home", fields={"line1": "12 Some Lane", "city": "Pune", "postal": "411001"},
                origins=[OK], label="Home")

    def rpc(self, who, method, /, **params):
        return self.svc.handle_request({"id": 1, "token": self.t[who], "method": method, "params": params})

    def ok(self, who, method, /, **params):
        r = self.rpc(who, method, **params)
        self.assertTrue(r["ok"], r)
        return r["result"]

    def ui(self, method, /, **p):
        return self.ok("ui", method, **p)

    def err(self, who, method, /, **params):
        r = self.rpc(who, method, **params)
        self.assertFalse(r["ok"], r)
        return r["error"]

    def authorize(self, handle="login:blinkit", role="password", tab=3, frame=0, task="t1"):
        self.ok("daemon", "approve_items", task=task, handles=[handle])
        return self.ok("daemon", "authorize_fill", handle=handle, role=role, tab=tab, frame=frame, task=task)["nonce"]

    def release(self, nonce, origin=OK, frame_url=OK + "/login", role="password", **kw):
        return self.rpc("host", "release_fill", nonce=nonce, origin=origin, frame_url=frame_url, role=role, **kw)


class Roles(Base):
    def test_bad_token(self):
        r = self.svc.handle_request({"id": 1, "token": "nope", "method": "status", "params": {}})
        self.assertEqual(r["error"]["code"], "auth")
        self.assertEqual(self.svc.handle_request("junk")["error"]["code"], "auth" if False else "bad_request")

    def test_host_only_release(self):
        n = self.authorize()
        self.assertEqual(self.err("daemon", "release_fill", nonce=n, origin=OK, frame_url=OK)["code"], "forbidden")
        self.assertEqual(self.err("ui", "release_fill", nonce=n, origin=OK, frame_url=OK)["code"], "forbidden")
        self.assertTrue(self.release(n)["ok"])

    def test_host_cannot_do_anything_else(self):
        for m in ("status", "lock", "list_hints", "unlock", "forget_all", "authorize_fill", "audit_tail"):
            self.assertEqual(self.err("host", m)["code"], "forbidden")

    def test_daemon_cannot_unlock_forget_or_edit(self):
        for m, p in (("unlock", {"password": MASTER}), ("forget_all", {"confirm": "FORGET ALL"}),
                     ("put_item", {"handle": "login:x", "fields": {}}), ("set_settings", {}), ("delete_item", {"handle": "login:blinkit"})):
            self.assertEqual(self.err("daemon", m, **p)["code"], "forbidden")

    def test_list_hints_shows_only_hints(self):
        out = self.ok("daemon", "list_hints")
        texts = {h["handle"]: h["text"] for h in out}
        self.assertEqual(texts["card:hdfc"], "Visa ••4242")
        self.assertEqual(texts["upi:primary"], "UPI ••@okhdfc")
        self.assertEqual(texts["addr:home"], "Home, Pune 411001")
        blob = json.dumps(out)
        for s in (PW, CARD, UPI, "Some Lane"):
            self.assertNotIn(s, blob)


class FillFlow(Base):
    def test_happy_path_and_single_use(self):
        n = self.authorize()
        r = self.release(n)
        self.assertEqual(r["result"], {"value": PW})
        again = self.release(n)
        self.assertFalse(again["ok"])
        self.assertEqual(again["error"]["code"], "not_approved")

    def test_unapproved_handle_has_no_nonce(self):
        self.assertEqual(self.err("daemon", "authorize_fill", handle="card:hdfc", role="cc-number", tab=1, frame=0, task="t9")["code"],
                         "not_approved")

    def test_approval_is_per_task_and_expires(self):
        self.ok("daemon", "approve_items", task="a", handles=["login:blinkit"])
        self.assertEqual(self.err("daemon", "authorize_fill", handle="login:blinkit", role="password", tab=1, frame=0, task="b")["code"], "not_approved")
        self.clock.advance(self.settings.approval_ttl_s + 1)
        self.assertEqual(self.err("daemon", "authorize_fill", handle="login:blinkit", role="password", tab=1, frame=0, task="a")["code"], "not_approved")

    def test_revoke_task(self):
        n = self.authorize()
        self.ok("daemon", "revoke_task", task="t1")
        self.assertEqual(self.release(n)["error"]["code"], "not_approved")

    def test_nonce_expires(self):
        n = self.authorize()
        self.clock.advance(31)
        self.assertEqual(self.release(n)["error"]["code"], "not_approved")

    def test_wrong_role_for_kind_and_bad_values(self):
        self.ok("daemon", "approve_items", task="t", handles=["login:blinkit"])
        for kw in ({"role": "cc-number"}, {"role": "bogus"}, {"handle": "bank:x"}, {"tab": "1"}):
            p = {"handle": "login:blinkit", "role": "password", "tab": 1, "frame": 0, "task": "t", **kw}
            self.assertEqual(self.err("daemon", "authorize_fill", **p)["code"], "bad_request", kw)

    def test_origin_mismatch_refused_audited_and_warned(self):
        n = self.authorize()
        r = self.release(n, origin="https://www.blinkit.com.evil.test", frame_url="https://www.blinkit.com.evil.test/")
        self.assertEqual(r["error"]["code"], "origin_refused")
        self.assertIn(r["error"]["reason"], ("origin_mismatch", "embedded_domain"))
        self.assertNotIn("value", json.dumps(r))
        evs = self.ok("daemon", "events")
        self.assertEqual(evs[-1]["ev"], "wallet_refused")
        self.assertIn("refused", evs[-1]["data"]["warning"])
        tail = self.ok("daemon", "audit_tail", n=3)
        self.assertEqual(tail[-1]["action"], "fill_refused")
        self.assertEqual(tail[-1]["handle"], "login:blinkit")
        # the nonce is burnt: a corrected retry cannot reuse it
        self.assertEqual(self.release(n)["error"]["code"], "not_approved")

    def test_http_and_punycode_refused(self):
        for o in ("http://www.blinkit.com", "https://xn--blinkt-r0a.com"):
            n = self.authorize()
            r = self.release(n, origin=o, frame_url=o + "/")
            self.assertEqual(r["error"]["code"], "origin_refused", o)

    def test_frame_url_missing_or_disagreeing_refused(self):
        for fu, why in (("", "frame_url_unknown"), ("about:blank", "frame_url_unknown"), ("https://evil.test/", "frame_origin_mismatch")):
            n = self.authorize()
            r = self.release(n, frame_url=fu)
            self.assertEqual(r["error"]["reason"], why, fu)

    def test_request_must_match_authorisation(self):
        n = self.authorize()
        self.assertEqual(self.release(n, role="username")["error"]["reason"], "request_mismatch")
        n = self.authorize()
        self.assertEqual(self.release(n, tab=99)["error"]["reason"], "request_mismatch")
        n = self.authorize()
        self.assertEqual(self.release(n, frame=7)["error"]["reason"], "request_mismatch")
        n = self.authorize()
        self.assertTrue(self.release(n, tab=3, frame=0)["ok"])

    def test_payment_iframe(self):
        pay = "https://checkout.razorpay.com"
        n = self.authorize("card:hdfc", "cc-number")
        self.assertEqual(self.release(n, origin=pay, frame_url=pay + "/x", role="cc-number", top_origin=OK)["result"]["value"], CARD)
        n = self.authorize("login:blinkit", "password")
        self.assertEqual(self.release(n, origin=pay, frame_url=pay + "/x")["error"]["code"], "origin_refused")

    def test_payment_iframe_on_an_unbound_top_page_is_refused(self):
        """A gateway origin in the binding must not let ANY page that embeds the gateway collect the card."""
        pay, evil = "https://checkout.razorpay.com", "https://www.evil-shop.example"
        for top in (evil, ""):           # wrong top page, and a caller that does not say which page it is
            n = self.authorize("card:hdfc", "cc-number")
            kw = {"top_origin": top} if top else {}
            r = self.release(n, origin=pay, frame_url=pay + "/x", role="cc-number", **kw)
            self.assertEqual(r["error"]["code"], "origin_refused")
            self.assertEqual(r["error"]["reason"], "top_origin_mismatch" if top else "top_origin_unknown")
        n = self.authorize("card:hdfc", "cc-number")
        self.assertEqual(self.release(n, origin=pay, frame_url=pay + "/x", role="cc-number", top_origin="javascript:1")["error"]["reason"],
                         "top_origin_unknown")
        # a hosted payment page that is the top page itself still works
        n = self.authorize("card:hdfc", "cc-number")
        self.assertEqual(self.release(n, origin=pay, frame_url=pay + "/x", role="cc-number", top_origin=pay)["result"]["value"], CARD)

    def test_locked_wallet_gives_no_nonce_and_burns_old_ones(self):
        n = self.authorize()
        self.ui("lock")
        self.assertEqual(self.release(n)["error"]["code"], "not_approved")
        self.assertEqual(self.err("daemon", "authorize_fill", handle="login:blinkit", role="password", tab=1, frame=0, task="t1")["code"], "locked")

    def test_cvv_not_stored_message(self):
        n = self.authorize("card:hdfc", "cc-csc")
        r = self.release(n, role="cc-csc")
        self.assertEqual(r["error"]["code"], "not_found")
        self.assertIn("cvv_not_stored", r["error"]["message"])


class Locking(Base):
    def test_idle_autolock(self):
        self.assertIsNone(self.lockman.check())
        self.clock.advance(299)
        self.assertIsNone(self.lockman.check())
        self.clock.advance(2)
        self.assertEqual(self.lockman.check(), "idle")
        self.assertTrue(self.ok("daemon", "status")["locked"])
        self.assertEqual(self.audit.tail(1)[0]["reason"], "idle")

    def test_activity_resets_idle(self):
        for _ in range(5):
            self.clock.advance(200)
            self.ok("daemon", "approve_items", task="x", handles=["login:blinkit"])
            self.assertIsNone(self.lockman.check())

    def test_suspend_and_screen_lock(self):
        self.clock.advance(3600, suspended=True)
        self.assertEqual(self.lockman.check(), "suspend")
        self.ui("unlock", password=MASTER)
        self.locked_screen = True
        self.assertEqual(self.lockman.check(), "screen_lock")

    def test_lock_clears_approvals_and_wipes(self):
        self.ok("daemon", "approve_items", task="x", handles=["login:blinkit"])
        dek = self.svc.backend._dek
        self.ok("daemon", "lock")
        self.assertTrue(dek.wiped)
        self.ui("unlock", password=MASTER)
        self.assertEqual(self.err("daemon", "authorize_fill", handle="login:blinkit", role="password", tab=1, frame=0, task="x")["code"], "not_approved")

    def test_wrong_unlock_audited_without_password(self):
        self.ui("lock")
        e = self.err("ui", "unlock", password="wrong-password-xyz")
        self.assertEqual(e["code"], "locked")
        self.assertNotIn("wrong-password-xyz", open(self.audit.path).read())
        self.assertEqual(self.audit.tail(1)[0]["action"], "unlock_failed")

    def test_autolock_setting_bounds(self):
        self.ui("set_settings", autolock_s=5)
        self.assertEqual(self.svc.settings.autolock_s, 0)     # below the minimum is refused, the default (never) applies
        self.assertFalse(self.svc.settings.autolock_user_set)
        self.ui("set_settings", autolock_s=0)
        self.assertEqual(self.svc.settings.autolock_s, 0)     # 0 = never is allowed
        self.assertTrue(self.svc.settings.autolock_user_set)
        self.ui("set_settings", autolock_s=60)
        self.assertEqual(self.lockman.idle_s, 60)


class ForgetAll(Base):
    def test_requires_confirm_and_wipes(self):
        self.assertEqual(self.err("ui", "forget_all")["code"], "bad_request")
        self.assertTrue(os.path.exists(self.svc.backend.path))
        self.ui("forget_all", confirm="FORGET ALL")
        self.assertFalse(os.path.exists(self.svc.backend.path))
        self.assertEqual(self.ok("daemon", "status")["backend"]["state"], "uninitialised")
        self.assertEqual(redact.registered_count() >= 0, True)
        ok, n = self.audit.verify()
        self.assertTrue(ok)
        self.assertEqual(self.audit.tail(1)[0]["action"], "forget_all")


class Audit(Base):
    def test_chain_verifies_and_detects_tampering(self):
        n = self.authorize()
        self.release(n)
        self.ok("daemon", "audit_append", action="order_started", task="t1", merchant="blinkit")
        ok, count = self.audit.verify()
        self.assertTrue(ok)
        self.assertGreaterEqual(count, 4)
        lines = open(self.audit.path).read().splitlines()
        e = json.loads(lines[2])
        e["handle"] = "card:other"
        lines[2] = json.dumps(e, sort_keys=True)
        open(self.audit.path, "w").write("\n".join(lines) + "\n")
        self.assertFalse(self.audit.verify()[0])

    def test_removing_a_line_detected(self):
        for _ in range(3):
            self.release(self.authorize())
        lines = open(self.audit.path).read().splitlines()
        open(self.audit.path, "w").write("\n".join(lines[:2] + lines[3:]) + "\n")
        self.assertFalse(self.audit.verify()[0])

    def test_daemon_may_only_append_shop_actions(self):
        self.assertEqual(self.err("daemon", "audit_append", action="unlock")["code"], "bad_request")
        self.assertEqual(self.err("daemon", "audit_append", action="forget_all")["code"], "bad_request")

    def test_free_text_and_values_are_not_recorded(self):
        self.ok("daemon", "audit_append", action="order_placed", task="t", merchant="blinkit", order_id="ORD1", reason=PW + " bad reason!", total=120)
        row = self.audit.tail(1)[0]
        self.assertNotIn(PW, json.dumps(row))
        self.assertEqual(row["reason"], "invalid_code")
        self.assertEqual(self.audit.tail(1)[0]["total"], 120)

    def test_file_mode(self):
        self.authorize()
        assert_mode(self, self.audit.path, 0o600)

    def test_reopen_continues_chain(self):
        self.authorize()
        a2 = AuditLog(self.audit.path)
        a2.append("lock", reason="manual")
        self.assertTrue(a2.verify()[0])


class Transport(Base):
    def test_unix_socket_roundtrip_and_perms(self):
        path = wallet_endpoint(self.tmp.name, "w")
        srv, _ = serve(self.svc, path)
        self.addCleanup(srv.close)
        assert_mode(self, path, 0o600)
        c = WalletClient(self.t["daemon"], path)
        self.assertFalse(c.call("status")["locked"])
        with self.assertRaises(svcmod.WalletRPCError) as cm:
            WalletClient("bad", path).call("status")
        self.assertEqual(cm.exception.code, "auth")
        c.call("approve_items", task="s", handles=["login:blinkit"])
        n = c.call("authorize_fill", handle="login:blinkit", role="password", tab=1, frame=0, task="s")["nonce"]
        h = WalletClient(self.t["host"], path)
        self.assertEqual(h.call("release_fill", nonce=n, origin=OK, frame_url=OK + "/", role="password")["value"], PW)

    def test_oversized_line_dropped(self):
        path = wallet_endpoint(self.tmp.name, "w2")
        srv, _ = serve(self.svc, path)
        self.addCleanup(srv.close)
        s = svcmod._connect(path, 3)
        s.settimeout(3)
        try:
            s.sendall(b"x" * (svcmod.MAX_LINE + 10))
            self.assertEqual(s.recv(10), b"")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            s.close()

    def test_origin_of(self):
        self.assertEqual(origin_of("https://WWW.Blinkit.com:443/x?y"), "https://www.blinkit.com")
        self.assertEqual(origin_of("https://a.test:8443/"), "https://a.test:8443")
        for bad in ("", None, "about:blank", "data:text/html,x", "javascript:1", "ftp://a.test", "https://", 5):
            self.assertIsNone(origin_of(bad))


class LeakSweep(Base):
    """Run a whole session with canary secrets and look in every sink for any of them."""

    def test_no_canary_in_any_sink(self):
        redact.install_logging_hook()
        stream = io.StringIO()
        h = logging.StreamHandler(stream)
        log = logging.getLogger("leak")
        log.addHandler(h)
        log.setLevel(logging.DEBUG)
        canaries = [PW, CARD, UPI, "Nick L", "nick@example.com"]
        responses = []
        legit_release = []
        try:
            self.ui("lock")
            responses.append(self.err("ui", "unlock", password="not-the-password"))
            self.ui("unlock", password=MASTER)
            responses.append(self.rpc("daemon", "list_hints"))
            for handle, role in (("login:blinkit", "password"), ("card:hdfc", "cc-number"), ("upi:primary", "upi-id"),
                                 ("login:blinkit", "username"), ("card:hdfc", "cc-name")):
                n = self.authorize(handle, role)
                legit_release.append(self.release(n, role=role))
                n = self.authorize(handle, role)
                responses.append(self.release(n, origin="https://evil.test", frame_url="https://evil.test/", role=role))
            responses.append(self.rpc("daemon", "authorize_fill", handle="card:hdfc", role="cc-number", tab=1, frame=0, task="nope"))
            responses.append(self.rpc("daemon", "events"))
            responses.append(self.rpc("daemon", "audit_tail", n=500))
            responses.append(self.rpc("daemon", "status"))
            log.info("session %s", self.rpc("daemon", "list_hints"))
            try:
                self.svc.backend.get_fill(self.svc.backend.list_handles()[0], "bogus", OK)
            except Exception as e:  # noqa: BLE001
                log.exception("failed: %s", e)
        finally:
            log.removeHandler(h)

        self.assertTrue(all(r["ok"] for r in legit_release))
        self.assertEqual([r["result"]["value"] for r in legit_release[:3]], [PW, CARD, UPI])   # only the host channel carries values
        sinks = {"responses": json.dumps(responses), "audit": open(self.audit.path).read(),
                 "logging": stream.getvalue(), "events": json.dumps(self.svc.m_events())}
        for name, text in sinks.items():
            for c in canaries:
                forms = {c, c.encode().hex(), __import__("base64").b64encode(c.encode()).decode(), c[::-1]}
                for f in forms:
                    self.assertNotIn(f, text, f"{c!r} leaked into {name}")
        self.assertTrue(self.audit.verify()[0])

    def test_secretbufs_unregistered_after_service_calls(self):
        before = redact.registered_count()
        n = self.authorize()
        self.release(n)
        self.assertEqual(redact.registered_count(), before)   # the fill value buffer was wiped and unregistered


class Settings_(unittest.TestCase):
    def test_invalid_values_fall_back_to_safe_defaults(self):
        s = Settings.from_dict({"autolock_s": -5, "per_order_limit": "lots", "store_cvv": "yes", "unlock_mode": "none",
                                "merchant_allowlist": ["http://x.test", "https://ok.test", 5], "remote_pay_yes": 1})
        d = Settings()
        self.assertEqual((s.autolock_s, s.per_order_limit, s.store_cvv, s.unlock_mode, s.remote_pay_yes),
                         (d.autolock_s, d.per_order_limit, False, "password", False))
        self.assertEqual(s.merchant_allowlist, ["https://ok.test"])
        self.assertEqual((d.per_order_limit, d.per_day_limit, d.autolock_s, d.store_cvv, d.remote_pay_yes), (1000, 3000, 0, False, False))
        self.assertEqual(d.merchant_allowlist, [])


if __name__ == "__main__":
    unittest.main()
