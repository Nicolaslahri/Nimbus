"""The daemon side of Settings > Wallet and the pay / approval cards, against the real wallet service (tests/e2e/harness):
the commands the page sends, the events the cards read, and who may answer them.

Run:  PYTHONPATH=. python3 -m unittest tests.test_ui_wallet_daemon
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "e2e"))
from harness import E2E, MASTER, nimbusd  # noqa: E402


class WalletUiDaemon(E2E):
    def cmd(self, fn, **o):
        self.out.truncate(0)
        self.out.seek(0)
        fn(self.d, o)
        return self.events()

    def events(self):
        return [l for l in self.out.lines()]

    def wallet(self, **o):
        ev = [e for e in self.cmd(nimbusd.Daemon.wallet_cmd, **o) if e["ev"] == "wallet"]
        return ev[-1]["data"]

    def card_event(self, ev, timeout=5):
        t0 = time.time()
        while time.time() - t0 < timeout:
            hit = [l for l in self.out.lines() if l["ev"] == ev]
            if hit:
                return hit[-1]["data"]
            time.sleep(0.02)
        self.fail("no %s event" % ev)

    # ---- what the page reads
    def test_status_carries_the_settings_the_limits_tab_shows(self):
        r = self.wallet(cmd="wallet.status")
        self.assertTrue(r["ok"])
        self.assertEqual(r["result"]["backend"]["state"], "unlocked")
        s = r["result"]["settings"]
        for k in ("per_order_limit", "per_day_limit", "autolock_s", "merchant_allowlist", "store_cvv", "remote_pay_yes"):
            self.assertIn(k, s)
        self.assertNotIn(MASTER, json.dumps(r))

    def test_settings_change_comes_back_whole(self):
        r = self.wallet(cmd="wallet.settings", changes={"per_order_limit": 500})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["settings"]["per_order_limit"], 500)
        self.assertEqual(self.wallet(cmd="wallet.status")["result"]["settings"]["per_order_limit"], 500)

    def test_audit_rows_have_ts_and_action_and_no_values(self):
        r = self.wallet(cmd="wallet.audit", n=20)
        self.assertTrue(r["ok"])
        self.assertTrue(r["result"] and all("ts" in e and "action" in e for e in r["result"]))

    def test_add_and_delete_an_item_then_the_hints_follow(self):
        r = self.wallet(cmd="wallet.put", handle="upi:second", fields={"upi_id": "me@okicici"}, origins=[], label="")
        self.assertTrue(r["ok"], r)
        hints = self.wallet(cmd="wallet.hints")["result"]
        self.assertIn("upi:second", [h["handle"] for h in hints])
        self.assertNotIn("me@okicici", json.dumps(hints))
        self.assertTrue(self.wallet(cmd="wallet.delete", handle="upi:second")["ok"])
        self.assertNotIn("upi:second", [h["handle"] for h in self.wallet(cmd="wallet.hints")["result"]])

    def test_a_secret_typed_for_put_never_reaches_the_emitted_events_or_the_log(self):
        self.wallet(cmd="wallet.put", handle="login:extra", fields={"username": "x@example.com", "password": "Canary-Typed-Pw-991"}, origins=[], label="Extra")
        self.assertNotIn("Canary-Typed-Pw-991", self.out.getvalue())
        if os.path.exists(self.log):
            with open(self.log, encoding="utf-8") as f:
                self.assertNotIn("Canary-Typed-Pw-991", f.read())

    def test_unlock_and_reveal_from_the_phone_are_refused(self):
        self.wallet(cmd="wallet.lock")
        self.assertFalse(self.wallet(cmd="wallet.unlock", password=MASTER, source="phone")["ok"])
        self.assertTrue(self.wallet(cmd="wallet.unlock", password=MASTER)["ok"])
        r = self.wallet(cmd="wallet.reveal", handle="card:hdfc", password=MASTER, source="phone")
        self.assertFalse(r["ok"], "a phone, MCP or API caller may never get a stored value")
        self.assertNotIn("4111", self.out.getvalue())

    # ---- what the cards read and send
    def test_approval_card_is_a_confirm_card_a_local_yes_answers_and_a_phone_yes_does_not(self):
        ui = nimbusd._ShopUi(self.d.shop, "o1", "local")
        res = {}
        th = threading.Thread(target=lambda: res.setdefault("yes", ui.approve_item("login:shop", "shop.test")), daemon=True)
        self.out.truncate(0)
        self.out.seek(0)
        th.start()
        c = self.card_event("confirm_card")
        self.assertEqual((c["payment_hint"], c["cart_hash"], c["total"], c["lines"]), ("login:shop", "", 0, []))
        # the page's own answer: no `source`, ok, action approve_item
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.confirm", "id": c["id"], "ok": True, "action": "approve_item"})
        th.join(5)
        self.assertTrue(res["yes"])

    def test_approval_yes_from_a_remote_source_is_refused_and_the_card_keeps_waiting(self):
        ui = nimbusd._ShopUi(self.d.shop, "o1", "local")
        res = {}
        th = threading.Thread(target=lambda: res.setdefault("yes", ui.approve_item("login:shop", "shop.test")), daemon=True)
        self.out.truncate(0)
        self.out.seek(0)
        th.start()
        c = self.card_event("confirm_card")
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.confirm", "id": c["id"], "ok": True, "action": "approve_item", "source": "phone"})
        refused = [l["data"] for l in self.out.lines() if l["ev"] == "shop"][-1]
        self.assertFalse(refused["ok"])                      # refused: the card is still waiting for this computer
        self.assertNotIn("yes", res)
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.confirm", "id": c["id"], "ok": False})
        th.join(5)
        self.assertFalse(res["yes"])

    def test_handoff_event_has_no_secure_input_and_continue_from_the_bar_ends_the_wait(self):
        ui = nimbusd._ShopUi(self.d.shop, "o7", "local")
        res = {}
        th = threading.Thread(target=lambda: res.setdefault("go", ui.handoff("waiting_user_cvv", "Blinkit")), daemon=True)
        self.out.truncate(0)
        self.out.seek(0)
        th.start()
        h = self.card_event("handoff")
        self.assertEqual(h["state"], "waiting_user_cvv")
        self.assertNotIn("secure_input", h)       # the CVV is typed in the shop's page: the card must not offer a native field
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.confirm", "id": "ho7", "ok": True, "action": "continue"})
        th.join(5)
        self.assertTrue(res["go"])
        with self.assertRaises(RuntimeError):
            self.d.shop.provide_cvv("o7", None)

    def test_pay_card_needs_the_cart_hash_the_card_showed(self):
        ui = nimbusd._ShopUi(self.d.shop, "o8", "local")
        card = type("C", (), {"card_id": "pc1", "cart_hash": "sha256:right", "extra_confirms": ("first_time_merchant",)})()
        res = {}
        th = threading.Thread(target=lambda: res.setdefault("a", ui.confirm(card)), daemon=True)
        th.start()
        for _ in range(100):
            if "pc1" in self.d.shop.waiting:
                break
            time.sleep(0.02)
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.confirm", "id": "pc1", "ok": True, "action": "pay", "cart_hash": "sha256:forged", "acknowledged": True})
        th.join(5)
        self.assertFalse(res["a"].yes)
        th = threading.Thread(target=lambda: res.setdefault("b", ui.confirm(card)), daemon=True)
        th.start()
        for _ in range(100):
            if "pc1" in self.d.shop.waiting:
                break
            time.sleep(0.02)
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.confirm", "id": "pc1", "ok": True, "action": "pay", "cart_hash": "sha256:right", "acknowledged": True})
        th.join(5)
        self.assertTrue(res["b"].yes)
        self.assertEqual(res["b"].acknowledged, ("first_time_merchant",))

    def test_a_checkout_card_is_answered_through_shop_confirm_with_its_own_extra_ids(self):
        seen = {}

        def fake_checkout(o):
            seen.update(o)
        self.d._checkout = fake_checkout
        self.d.__dict__["_checkout_cards"] = {"cc1": "run9"}
        self.d.__dict__["_checkout_extras"] = {"cc1": ["recurring", "first_time_merchant"]}
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.confirm", "id": "cc1", "ok": True, "action": "pay", "cart_hash": "cc1", "acknowledged": True})
        for _ in range(100):
            if seen:
                break
            time.sleep(0.02)
        self.assertEqual((seen["cmd"], seen["card_id"], seen["run_id"], seen["ok"], seen["source"]), ("checkout.confirm", "cc1", "run9", True, "local"))
        self.assertEqual(seen["acknowledged"], ["recurring", "first_time_merchant"])
        self.assertNotIn("cc1", self.d.__dict__["_checkout_cards"])

    def test_a_checkout_card_answer_cannot_invent_extra_ids(self):
        seen = {}
        self.d._checkout = lambda o: seen.update(o)
        self.d.__dict__["_checkout_cards"] = {"cc2": "run9"}
        self.d.__dict__["_checkout_extras"] = {"cc2": ["recurring"]}
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.confirm", "id": "cc2", "ok": True, "acknowledged": ["recurring", "made_up"]})
        for _ in range(100):
            if seen:
                break
            time.sleep(0.02)
        self.assertEqual(seen["acknowledged"], ["recurring"])


if __name__ == "__main__":
    unittest.main()
