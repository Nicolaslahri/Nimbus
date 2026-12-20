"""Wallet gaps: Show (wallet.reveal) for a saved login or card, and the card security code (CVV) in an order.

The real wallet service, bridge and a fake extension (tests/e2e/harness); no real window, camera, mic or account.
Canary values must appear only where they are meant to: the private wallet_reveal event for Show, and the page for the CVV.

Run:  PYTHONPATH=. python3 -m unittest tests.test_wallet_reveal_cvv
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "e2e"))
from harness import CARD, E2E, MASTER, PW, SHOP, nimbusd  # noqa: E402

CVV = "737"
TYPED = "913"


def flow_stub(handle="card:hdfc", tab=7, frames=None):
    """What ShopLink reads from a running order: the frozen intent's payment preference and the browser host's tab."""
    host = types.SimpleNamespace(tab=tab, url=SHOP + "/checkout", payment_frame_executor=lambda: frames)
    return {"flow": types.SimpleNamespace(frozen=types.SimpleNamespace(intent=types.SimpleNamespace(payment_pref=handle)),
                                          driver=types.SimpleNamespace(host=host)), "result": None}


class Base(E2E):
    def audit_rows(self, action):
        return [e for e in self.audit.tail(500) if e["action"] == action]

    def sweep(self, *canaries):
        """None of these appear in the log, the audit, or the emitted events (stdout capture)."""
        rows = [{k: v for k, v in e.items() if k not in ("hash", "prev")} for e in self.audit.tail(500)]   # hashes are hex: short digits collide
        texts = [self.out.getvalue(), json.dumps(rows)]
        if os.path.exists(self.log):
            with open(self.log, encoding="utf-8") as f:
                texts.append(f.read())
        for c in canaries:
            for t in texts:
                self.assertNotIn(c, t)


class ServiceReveal(Base):
    def test_only_the_ui_role_may_reveal(self):
        for who in ("daemon", "host"):
            r = self.rpc(who, "reveal", handle="card:hdfc", password=MASTER)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error"]["code"], "forbidden")

    def test_wrong_password_shows_nothing_and_is_audited(self):
        r = self.rpc("ui", "reveal", handle="card:hdfc", password="not the master")
        self.assertFalse(r["ok"])
        self.assertNotIn(CARD, json.dumps(r))
        self.assertEqual(len(self.audit_rows("reveal_refused")), 1)
        self.assertEqual(self.audit_rows("revealed"), [])

    def test_no_password_is_refused(self):
        self.assertFalse(self.rpc("ui", "reveal", handle="card:hdfc")["ok"])
        self.assertFalse(self.rpc("ui", "reveal", handle="card:hdfc", password="")["ok"])

    def test_right_password_returns_the_value_for_20_seconds_and_audits_the_handle_only(self):
        r = self.rpc("ui", "reveal", handle="card:hdfc", password=MASTER)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["value"], CARD)
        self.assertEqual(r["result"]["show_s"], 20)
        self.assertEqual(r["result"]["role"], "cc-number")
        rows = self.audit_rows("revealed")
        self.assertEqual([(e["handle"], e["role"]) for e in rows], [("card:hdfc", "cc-number")])
        self.sweep(CARD, MASTER)

    def test_a_login_reveals_its_password_by_default_and_the_username_on_request(self):
        self.assertEqual(self.rpc("ui", "reveal", handle="login:shop", password=MASTER)["result"]["value"], PW)
        self.assertEqual(self.rpc("ui", "reveal", handle="login:shop", role="username", password=MASTER)["result"]["value"], "nick@example.com")
        self.assertFalse(self.rpc("ui", "reveal", handle="login:shop", role="cc-number", password=MASTER)["ok"])

    def test_a_locked_vault_reveals_nothing(self):
        self.ui("lock")
        r = self.rpc("ui", "reveal", handle="card:hdfc", password=MASTER)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"]["code"], "locked")

    def test_os_confirm_is_refused_unless_os_unlock_is_on(self):
        r = self.rpc("ui", "reveal", handle="card:hdfc", mode="os")
        self.assertFalse(r["ok"])
        self.assertNotIn(CARD, json.dumps(r))

    def test_repeated_wrong_passwords_hit_the_same_lockout_as_unlock(self):
        for _ in range(6):
            self.rpc("ui", "reveal", handle="card:hdfc", password="nope")
        r = self.rpc("ui", "reveal", handle="card:hdfc", password=MASTER)
        self.assertFalse(r["ok"], "locked out even with the right password")
        self.assertEqual(r["error"]["code"], "locked")

    def test_an_unknown_handle_is_not_found(self):
        r = self.rpc("ui", "reveal", handle="card:nope", password=MASTER)
        self.assertFalse(r["ok"])


class DaemonReveal(Base):
    def cmd(self, **o):
        self.out.truncate(0)
        self.out.seek(0)
        nimbusd.Daemon.wallet_cmd(self.d, o)
        return self.out.lines()

    def test_the_value_goes_only_to_the_private_event(self):
        taps, hooks = [], []
        nimbusd.add_tap(lambda ev, data: taps.append(ev))
        self.addCleanup(lambda: nimbusd.remove_tap(taps_fn))
        taps_fn = nimbusd._TAPS[-1]
        nimbusd.EMIT_HOOKS.append(lambda ev, data: hooks.append(ev))
        self.addCleanup(nimbusd.EMIT_HOOKS.pop)
        lines = self.cmd(cmd="wallet.reveal", handle="card:hdfc", password=MASTER)
        priv = [l for l in lines if l["ev"] == "wallet_reveal"]
        self.assertEqual(len(priv), 1)
        self.assertEqual((priv[0]["data"]["handle"], priv[0]["data"]["value"], priv[0]["data"]["show_s"]), ("card:hdfc", CARD, 20))
        done = [l["data"] for l in lines if l["ev"] == "wallet"][-1]
        self.assertTrue(done["ok"])
        self.assertNotIn(CARD, json.dumps(done))
        self.assertNotIn(MASTER, self.out.getvalue())
        # not in the log, the taps, the phone / MCP hooks, nor the audit
        self.assertNotIn("wallet_reveal", taps)
        self.assertNotIn("wallet_reveal", hooks)
        if os.path.exists(self.log):
            with open(self.log, encoding="utf-8") as f:
                self.assertNotIn(CARD, f.read())
        self.assertNotIn(CARD, json.dumps(self.audit.tail(500)))
        self.assertEqual([e["handle"] for e in self.audit_rows("revealed")], ["card:hdfc"])

    def test_a_wrong_password_sends_no_private_event(self):
        lines = self.cmd(cmd="wallet.reveal", handle="card:hdfc", password="wrong-one")
        self.assertEqual([l for l in lines if l["ev"] == "wallet_reveal"], [])
        self.assertFalse([l["data"] for l in lines if l["ev"] == "wallet"][-1]["ok"])
        self.assertNotIn(CARD, self.out.getvalue())

    def test_from_a_phone_or_mcp_it_is_refused_outright(self):
        for src in ("phone", "mcp", "api", "remote"):
            lines = self.cmd(cmd="wallet.reveal", handle="card:hdfc", password=MASTER, source=src)
            self.assertEqual([l for l in lines if l["ev"] == "wallet_reveal"], [], src)
            self.assertFalse([l["data"] for l in lines if l["ev"] == "wallet"][-1]["ok"])
        self.assertEqual(self.audit_rows("revealed"), [])

    def test_the_model_tool_surface_has_no_reveal(self):
        self.assertTrue(nimbusd.remote_blocked("wallet.reveal", "mcp"))
        self.assertFalse(hasattr(nimbusd.Task, "wallet_reveal"))


class ServiceTypedCvv(Base):
    def typed(self, **kw):
        p = dict(handle="card:hdfc", tab=7, frame=0, task="o1", value=TYPED)
        p.update(kw)
        return self.rpc("ui", "authorize_typed_cvv", **p)

    def release(self, nonce, **kw):
        p = dict(nonce=nonce, origin=SHOP, frame_url=SHOP + "/checkout", role="cc-csc", tab=7, frame=0)
        p.update(kw)
        return self.rpc("host", "release_fill", **p)

    def test_a_typed_cvv_is_released_once_to_the_host_under_the_cards_origin_binding(self):
        n = self.typed()["result"]["nonce"]
        r = self.release(n)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["value"], TYPED)
        self.assertFalse(self.release(n)["ok"], "a nonce works once")
        fills = self.audit_rows("fill")
        self.assertEqual((fills[-1]["handle"], fills[-1]["role"], fills[-1]["mode"]), ("card:hdfc", "cc-csc", "typed"))
        self.sweep(TYPED)

    def test_a_page_at_another_origin_is_refused_and_the_value_is_gone(self):
        n = self.typed()["result"]["nonce"]
        r = self.release(n, origin="https://evil.test", frame_url="https://evil.test/p")
        self.assertFalse(r["ok"])
        self.assertNotIn(TYPED, json.dumps(r))
        self.assertFalse(self.release(n)["ok"])
        self.sweep(TYPED)

    def test_only_the_ui_role_may_mint_one(self):
        for who in ("daemon", "host"):
            r = self.rpc(who, "authorize_typed_cvv", handle="card:hdfc", tab=7, frame=0, task="o1", value=TYPED)
            self.assertEqual(r["error"]["code"], "forbidden")

    def test_bad_values_and_non_cards_are_refused(self):
        for bad in ("12", "12345", "abc", "١٢٣", "12 3", ""):
            self.assertFalse(self.typed(value=bad)["ok"], bad)
        self.assertFalse(self.typed(handle="login:shop")["ok"])
        self.assertFalse(self.typed(handle="card:nope")["ok"])
        self.assertFalse(self.typed(tab=True)["ok"])

    def test_a_wrong_role_cannot_ride_the_typed_nonce(self):
        n = self.typed()["result"]["nonce"]
        self.assertFalse(self.release(n, role="cc-number")["ok"])

    def test_locking_wipes_an_unused_typed_value(self):
        n = self.typed()["result"]["nonce"]
        self.ui("lock")
        self.assertEqual(self.svc._nonces, {})
        self.ui("unlock", password=MASTER)
        self.assertFalse(self.release(n)["ok"])

    def test_drop_nonce_forgets_it(self):
        n = self.typed()["result"]["nonce"]
        self.ui("drop_nonce", nonce=n)
        self.assertFalse(self.release(n)["ok"])

    def test_has_cvv_follows_the_setting_and_the_stored_value(self):
        self.assertEqual(self.rpc("daemon", "has_cvv", handle="card:hdfc")["result"], {"stored": False})
        self.svc.backend._store_cvv = lambda: True
        self.ui("put_item", handle="card:hdfc", fields={"number": CARD, "exp": "12/30", "name": "Nick L", "cvv": CVV}, origins=[SHOP])
        self.assertEqual(self.rpc("daemon", "has_cvv", handle="card:hdfc")["result"], {"stored": False}, "setting is off")
        self.ui("set_settings", store_cvv=True)
        self.assertEqual(self.rpc("daemon", "has_cvv", handle="card:hdfc")["result"], {"stored": True})
        self.assertNotIn(CVV, json.dumps(self.rpc("daemon", "has_cvv", handle="card:hdfc")))
        self.assertFalse(self.rpc("daemon", "has_cvv", handle="login:shop")["ok"])


class OrderCvv(Base):
    def setUp(self):
        super().setUp()
        self.tid = "o9"
        self.d.shop.flows[self.tid] = flow_stub()
        self.ui_obj = nimbusd._ShopUi(self.d.shop, self.tid, "local")
        self.ui("approve_items", task=self.tid, handles=["card:hdfc"])
        self.res = {}

    def start(self):
        self.out.truncate(0)
        self.out.seek(0)
        th = threading.Thread(target=lambda: self.res.setdefault("go", self.ui_obj.handoff("waiting_user_cvv", "Shop")), daemon=True)
        th.start()
        self.th = th

    def wait(self, pred, what, timeout=6):
        t0 = time.time()
        while time.time() - t0 < timeout:
            hit = pred()
            if hit:
                return hit
            time.sleep(0.02)
        self.fail("timed out: " + what)

    def handoffs(self):
        return [l["data"] for l in self.out.lines() if l["ev"] == "handoff"]

    def waiting(self):
        return ("h" + self.tid) in self.d.shop.waiting

    def press_continue(self):
        self.wait(self.waiting, "continue card waiting")
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.confirm", "id": "h" + self.tid, "ok": True, "action": "continue"})
        self.th.join(5)
        self.assertTrue(self.res.get("go"))

    def shop_cvv(self, value, **kw):
        self.out_len = len(self.out.getvalue())
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.cvv", "task": self.tid, "value": value, **kw})
        return [l["data"] for l in self.out.lines() if l["ev"] == "shop"][-1]

    def test_a_stored_cvv_is_filled_by_the_wallet_and_never_shown(self):
        self.svc.backend._store_cvv = lambda: True
        self.ui("set_settings", store_cvv=True)
        self.ui("put_item", handle="card:hdfc", fields={"number": CARD, "exp": "12/30", "name": "Nick L", "cvv": CVV}, origins=[SHOP])
        self.ui("approve_items", task=self.tid, handles=["card:hdfc"])
        self.start()
        h = self.wait(lambda: self.handoffs(), "handoff card")[-1]
        self.assertEqual(h["state"], "waiting_user_cvv")
        self.assertNotIn("secure_input", h, "nothing to type: the wallet filled it")
        self.assertIn("saved CVV was filled", h["message"])
        self.assertEqual(self.shop.filled.get("cc-csc"), CVV)
        self.press_continue()
        self.assertEqual([e["role"] for e in self.audit_rows("fill") if e.get("role") == "cc-csc"], ["cc-csc"])
        self.sweep(CVV)

    def test_a_not_stored_cvv_asks_for_a_secure_field_and_fills_what_is_typed(self):
        self.start()
        h = self.wait(lambda: self.handoffs(), "handoff card")[-1]
        self.assertTrue(h["secure_input"])
        self.assertEqual(h["task"], self.tid)
        self.assertNotIn("cc-csc", self.shop.filled)
        r = self.shop_cvv(TYPED)
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.shop.filled.get("cc-csc"), TYPED)
        after = self.handoffs()[-1]
        self.assertNotIn("secure_input", after)
        self.assertIn("filled", after["message"])
        self.assertNotIn(TYPED, json.dumps(r))
        self.press_continue()
        self.assertEqual(self.audit_rows("fill")[-1]["mode"], "typed")
        self.sweep(TYPED)

    def test_a_cvv_cannot_be_sent_twice_or_when_nothing_asked(self):
        r = self.shop_cvv(TYPED)
        self.assertFalse(r["ok"])
        self.start()
        self.wait(lambda: self.handoffs(), "handoff card")
        self.assertTrue(self.shop_cvv(TYPED)["ok"])
        self.assertFalse(self.shop_cvv(TYPED)["ok"])
        self.press_continue()

    def test_non_digits_are_refused_before_the_wallet_is_asked(self):
        self.start()
        self.wait(lambda: self.handoffs(), "handoff card")
        self.assertFalse(self.shop_cvv("12a")["ok"])
        self.assertFalse(self.shop_cvv("12")["ok"])
        self.assertNotIn("cc-csc", self.shop.filled)
        self.assertTrue(self.shop_cvv(TYPED)["ok"], "a retry with a good value still works")
        self.press_continue()

    def test_a_page_that_refuses_leaves_the_user_to_type_it_and_drops_the_value(self):
        self.d.shop.flows[self.tid] = flow_stub(tab=99)           # the browser's tab is gone: the extension refuses
        self.start()
        self.wait(lambda: self.handoffs(), "handoff card")
        r = self.shop_cvv(TYPED)
        self.assertFalse(r["ok"])
        self.assertEqual(self.svc._nonces, {}, "the typed value is not kept")
        last = self.handoffs()[-1]
        self.assertNotIn("secure_input", last)
        self.assertIn("Type it on the page", last["message"])
        self.press_continue()
        self.sweep(TYPED)

    def test_no_saved_card_on_the_order_keeps_the_type_it_on_the_page_card(self):
        self.d.shop.flows[self.tid] = flow_stub(handle=None)
        self.start()
        h = self.wait(lambda: self.handoffs(), "handoff card")[-1]
        self.assertNotIn("secure_input", h)
        self.assertEqual(self.d.shop.cvv_wait, {})
        self.assertFalse(self.shop_cvv(TYPED)["ok"])
        self.press_continue()

    def test_cvv_from_a_phone_is_refused(self):
        self.start()
        self.wait(lambda: self.handoffs(), "handoff card")
        r = self.shop_cvv(TYPED, source="phone")
        self.assertFalse(r["ok"])
        self.assertNotIn("cc-csc", self.shop.filled)
        self.press_continue_after_cancel()

    def press_continue_after_cancel(self):
        self.wait(self.waiting, "continue card waiting")
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.confirm", "id": "h" + self.tid, "ok": False})
        self.th.join(5)


if __name__ == "__main__":
    unittest.main()
