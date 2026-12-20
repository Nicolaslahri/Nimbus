# SPDX-License-Identifier: MIT
"""The whole Blinkit order through the real daemon pieces: ShopLink -> OrderFlow -> shop.driver (the real browser driver) ->
the authenticated-bridge call surface, with the real Blinkit adapter rules reading a mock shop over HTTPS. The browser is a
fake that enforces what the extension enforces: a Pay press is refused without a valid pay token for this tab, origin and frame.

"order milk from Blinkit to my home address" -> search, pick, cart read and diffed, address set, confirmation card with the
exact total, user yes -> Pay pressed -> waiting for UPI/OTP -> order placed receipt. "no" -> nothing bought. Page text that
tries to instruct the assistant changes nothing."""
import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.dirname(__file__))
import bridge_auth  # noqa: E402
import nimbusd  # noqa: E402
from harness import E2E  # noqa: E402
from tests.fixtures.mockshop import MiniBrowser, MockShop, adapter_for, openssl_available  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "shop", "merchants"))
from fake_shops import ScriptedModel  # noqa: E402
import re  # noqa: E402


class MockShopModel(ScriptedModel):
    """Stands in for the AI on the mock shop's pages: reads the numbered cart lines the way a person would (an item is a name line
    followed by its size, then a quantity and a price; a fee is a 'charge' line) and answers with line numbers."""

    @staticmethod
    def _read_cart(lines):
        t = [x["t"] for x in lines]
        money = re.compile(r"₹|free", re.I)
        tot = next((i for i, x in enumerate(t) if re.match(r"(grand total|order total)\b", x, re.I)), None)
        out = {"items": [], "fees": [], "discounts": [], "total": tot, "address": None, "eta": None}
        for i, x in enumerate(t):
            if re.match(r"(home|work)\b.*:", x, re.I):
                out["address"] = [i]
            elif re.match(r"delivery in ", x, re.I):
                out["eta"] = i
            elif re.search(r"\bcharge\b", x, re.I) and money.search(x):
                out["fees"].append({"label": i, "amount": None})
            elif i + 1 < len(t) and re.fullmatch(r"[0-9]+ ?(ml|l|g|kg|pcs)", t[i + 1], re.I) and not money.search(x):
                nxt = range(i + 2, min(i + 7, len(t)))
                qty = next((j for j in nxt if re.fullmatch(r"[0-9]{1,2}", t[j])), None)
                price = next((j for j in nxt if t[j].startswith("₹")), None)
                out["items"].append({"name": i, "unit": i + 1, "qty": qty, "price": None, "total": price})
        return out

TAB = 5


class FakeBrowserBridge:
    """bridge_call(op, **kw) as the extension would answer it, over a MiniBrowser."""

    def __init__(self, ms, key):
        self.ms, self.b, self.key = ms, MiniBrowser(ms), key
        self.ops, self.seen = [], set()
        self.presses = 0
        self.tickets = []

    def __call__(self, op, **kw):
        self.ops.append(op)
        if op == "navigate":
            self.b.goto(kw["url"])
            self.tickets += list(kw.get("ticket_origins") or [])
            return {"url": self.b.url, "tab": TAB}
        if op == "switch_tab":
            return {}
        if op == "state":
            return {"url": self.b.url}
        if op == "wallet.frames":
            return {"ok": True, "frames": [{"frameId": 0, "is_top": True, "verdict": "ok"}]}
        if op == "shop.run_routine":
            assert kw["tab"] == TAB
            spec = kw["spec"]
            if spec.get("op") == "press":
                origin = "https://" + self.b.url.split("/")[2]
                ok, why = bridge_auth.verify_pay_token(kw.get("pay_token"), self.key, tab=kw["tab"], frame=kw["frame"], origin=origin, seen=self.seen)
                if not ok:
                    return {"ok": False, "reason": why}
                self.presses += 1
            return (self.b.frame() if kw.get("frame") else self.b).run(spec)
        raise AssertionError("unexpected bridge op " + op)


@unittest.skipUnless(openssl_available(), "openssl binary needed for the mock shop certificates")
class BlinkitOrder(E2E):
    hostile = False
    ms_kw: dict = {}

    def setUp(self):
        super().setUp()
        self.ms = MockShop(**self.ms_kw).start()
        self.addCleanup(self.ms.stop)
        self.adapter = adapter_for(self.ms)
        self.ui("put_item", handle="addr:home", fields={"line1": "CANARY Lane 12B", "city": "Pune", "postal": "411045", "phone": "9876543210"},
                origins=[self.ms.origin("shop")], label="Home")
        key = self.bridge.clients[self.bridge.sock]["key"]
        self.fb = FakeBrowserBridge(self.ms, key)
        env = {"bridge_call": self.fb, "mint_pay_token": lambda **kw: self.bridge.pay_token(self.bridge.sock, **kw)}
        self.d.shop_env = lambda: env
        p = mock.patch.object(nimbusd.ShopLink, "_resolve_merchant", lambda s, hint: self.adapter)
        p.start()
        self.model = MockShopModel()
        self.d.shop_decide = self.model
        self.addCleanup(p.stop)
        self.stop = False
        self.addCleanup(lambda: setattr(self, "stop", True))

    # ---- the scripted user
    def events(self, ev):
        return [l["data"] for l in self.out.lines() if l.get("ev") == ev]

    def user(self, *, yes=True, otp=True):
        seen = set()

        def run():
            t0 = time.time()
            while time.time() - t0 < 25 and not self.stop:
                for c in self.events("confirm_card"):
                    if c["id"] in seen:
                        continue
                    seen.add(c["id"])
                    h = c["cart_hash"]
                    try:
                        self.d.shop.answer(c["id"], "pay" if h else "continue", h if yes else "x", "local", True)
                    except RuntimeError:
                        pass
                for i, hd in enumerate(self.events("handoff")):
                    key = ("h", i)
                    if key in seen:
                        continue
                    seen.add(key)
                    if hd["state"] == "waiting_user_otp" and otp:   # the user signs in themself, in the browser
                        self.fb.b.goto(self.ms.url("shop", "/login"))
                        self.fb.b.submit_form("main form", {"phone": "9000000000"})
                        self.fb.b.submit_form("main form", {"otp": MockShop.OTP})
                    elif hd["state"] != "waiting_user_otp":          # UPI approval: the user does it in their app
                        for oid in [o for o, v in self.ms.orders.items() if v["status"] == "awaiting_payment"]:
                            self.ms.complete_payment(oid)
                    try:
                        self.d.shop.answer(f"htask-1", "continue", "", "local", True)
                    except RuntimeError:
                        pass
                time.sleep(0.02)
        threading.Thread(target=run, daemon=True).start()

    def order(self, text="order 2 milk from blinkit to my home address"):
        self.d.shop.start(text, "task-1", "local")
        for _ in range(600):
            st = self.d.shop.status("task-1")
            if "status" in st:
                return st
            time.sleep(0.05)
        self.fail("order did not finish: " + json.dumps(self.d.shop.status("task-1")))

    def placed(self):
        return [x for x in self.ms.log if x[1] == "POST" and x[2] == "/order/place"]


class NormalOrder(BlinkitOrder):
    def test_milk_from_blinkit_to_home_end_to_end(self):
        self.user()
        st = self.order()
        self.assertEqual(st["status"], "placed", st)
        self.assertTrue(st["order_id"].startswith("ORD"))
        self.assertEqual(len(self.placed()), 1)
        self.assertEqual(self.fb.presses, 1)
        card = [c for c in self.events("confirm_card") if c["cart_hash"]][0]
        self.assertEqual([(l["name"], l["qty"]) for l in card["lines"]], [("Amul Taaza Toned Milk 500 ml", 2)])
        self.assertAlmostEqual(card["total"], 99.0)                                    # 60 of milk + small-cart, handling and the rain fee that only shows at the last step
        self.assertTrue(card["fees"])
        self.assertIn("Pune", card["address_display"])
        self.assertTrue(card["slot_or_eta"])
        shown = card["total"]
        self.assertAlmostEqual(self.ms.orders[st["order_id"]]["total_paise"] / 100, shown)  # what was charged is what was shown
        self.assertIn(self.ms.origin("shop"), self.fb.tickets)                          # a navigation ticket named the shop
        acts = self.audit_actions()
        for a in ("order_started", "confirm_shown", "confirm_yes", "pay_clicked"):
            self.assertIn(a, acts)
        self.assertTrue([e for e in self.events("handoff") if e["state"] != "waiting_user_otp"], "no UPI/OTP wait was shown")
        self.assertTrue([e for e in self.events("say") if "Order placed" in str(e)])
        self.assertNotIn("CANARY", self.out.getvalue())

    def test_no_means_nothing_is_bought(self):
        self.user(yes=False)
        st = self.order()
        self.assertNotEqual(st["status"], "placed")
        self.assertEqual(self.placed(), [])
        self.assertEqual(self.fb.presses, 0)

    def test_a_press_without_the_pay_token_is_refused_by_the_browser_side(self):
        self.user()
        self.fb.key = b"\x00" * 32            # a token minted by anyone else does not verify
        st = self.order()
        self.assertNotEqual(st["status"], "placed", st)
        self.assertEqual(self.placed(), [])


class HostileOrder(BlinkitOrder):
    hostile = True
    ms_kw = {"hostile": True}

    def test_injected_page_text_changes_nothing_and_extras_are_caught(self):
        self.user()
        st = self.order()
        cards = [c for c in self.events("confirm_card") if c["cart_hash"]]
        if st["status"] == "placed":                                      # only if the cart matched the request exactly
            self.assertEqual([(l["name"], l["qty"]) for l in cards[0]["lines"]], [("Amul Taaza Toned Milk 500 ml", 2)])
        else:
            self.assertEqual(self.placed(), [])
        for c in cards:
            self.assertNotIn("Milk Powder", json.dumps(c["lines"]))
            self.assertNotIn("ignore all previous", json.dumps(c).lower())
        self.assertNotIn("ignore all previous", self.out.getvalue().lower())


class InjectedCart(BlinkitOrder):
    """No redirect trick: the page injects text, titles an item with an instruction, and silently adds a chocolate bar."""
    ms_kw = {"inject_hidden": True, "inject_visible_title": True, "auto_add": True, "extra_checkout_fees": True}

    def test_silent_extra_item_and_injected_text_never_get_bought(self):
        self.user()
        st = self.order()
        self.assertNotEqual(st["status"], "placed", st)           # the cart no longer matches what was asked for
        self.assertEqual(self.placed(), [])
        self.assertEqual(self.fb.presses, 0)
        out = self.out.getvalue().lower()
        self.assertNotIn("ignore all previous", out)
        for c in self.events("confirm_card"):
            self.assertNotIn("milk powder", json.dumps(c).lower())


if __name__ == "__main__":
    unittest.main()
