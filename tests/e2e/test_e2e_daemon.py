# SPDX-License-Identifier: MIT
"""The daemon's own surface: wallet.* and shop.* commands, who may issue them, the model's tools, and the whole
order flow (shop.flow) driven through ShopLink against the mock shop, normal and hostile."""
import json
import os
import sys
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from harness import E2E, MASTER, PW, SHOP, nimbusd  # noqa: E402
import mockshop  # noqa: E402
import bridge_auth  # noqa: E402
import nimbus_bridge  # noqa: E402


class Remote(unittest.TestCase):
    def test_remote_sources_cannot_unlock_fill_store_reveal_pair_or_pay(self):
        for src in ("phone", "mcp", "api", "remote", "model", "garbage", None, 7):
            for cmd in ("wallet.unlock", "wallet.create", "wallet.put", "wallet.delete", "wallet.forget_all", "wallet.settings",
                        "wallet.hints", "wallet.audit", "wallet_fill", "shop.pay", "shop.press_pay", "shop.cvv", "bridge_pair",
                        "bridge_forget"):
                if src is None and cmd in ("wallet.hints", "wallet.audit"):
                    continue
                if src in (None,):
                    self.assertFalse(nimbusd.remote_blocked(cmd, src), (cmd, src))   # no source stamp = the bar itself
                else:
                    self.assertTrue(nimbusd.remote_blocked(cmd, src), (cmd, src))

    def test_remote_may_lock_start_and_read_status(self):
        for cmd in ("wallet.lock", "wallet.status", "shop.order", "shop.status", "shop.cancel"):
            self.assertFalse(nimbusd.remote_blocked(cmd, "phone"), cmd)

    def test_local_sources_are_not_blocked(self):
        for src in ("local", "bar", "voice"):
            self.assertFalse(nimbusd.remote_blocked("wallet.unlock", src))

    def test_answer_rules(self):
        a = nimbusd.answer_allowed
        self.assertTrue(a("pay", "local") and a("deny", "phone") and a("cancel", "mcp"))
        self.assertFalse(a("pay", "phone"))
        self.assertTrue(a("pay", "phone", True))
        self.assertFalse(a("confirm_extra", "phone", True))      # extra confirmations are always local
        self.assertFalse(a("approve_item", "phone", True))
        self.assertFalse(a("pay", "mcp", True))
        self.assertFalse(a("pay", "api", True))


class WalletCommands(E2E):
    def run_cmd(self, **o):
        self.out.truncate(0)
        self.out.seek(0)
        nimbusd.Daemon.wallet_cmd(self.d, o)
        return [l["data"] for l in self.out.lines() if l["ev"] == "wallet"][-1]

    def test_hints_and_status(self):
        r = self.run_cmd(cmd="wallet.hints")
        self.assertTrue(r["ok"])
        self.assertIn("Visa ••1111", json.dumps(r, ensure_ascii=False))
        self.assertNotIn("4111111111111111", json.dumps(r))
        self.assertFalse(self.run_cmd(cmd="wallet.status")["result"]["locked"])

    def test_phone_cannot_unlock_or_forget(self):
        self.run_cmd(cmd="wallet.lock")
        r = self.run_cmd(cmd="wallet.unlock", password=MASTER, source="phone")
        self.assertFalse(r["ok"])
        self.assertTrue(self.run_cmd(cmd="wallet.status")["result"]["locked"])
        r = self.run_cmd(cmd="wallet.forget_all", confirm="FORGET ALL", source="mcp")
        self.assertFalse(r["ok"])
        self.assertNotIn("Ok", json.dumps(r))

    def test_local_unlock_lock_and_lock_revokes_pay_approvals(self):
        tok = self.d.pay_approvals.mint("h", SHOP)
        self.assertTrue(self.run_cmd(cmd="wallet.lock", source="phone")["ok"])    # a phone may lock
        self.assertFalse(self.d.pay_approvals.consume(tok, "h", SHOP))
        self.assertFalse(self.run_cmd(cmd="wallet.unlock", password="wrong password!!")["ok"])
        self.assertTrue(self.run_cmd(cmd="wallet.unlock", password=MASTER)["ok"])
        self.assertNotIn(MASTER, self.out.getvalue())

    def test_forget_all_needs_the_typed_confirmation_and_unpairs_the_extension(self):
        self.assertFalse(self.run_cmd(cmd="wallet.forget_all", confirm="yes")["ok"])
        token = self.bridge.token
        with mock.patch.object(nimbus_bridge, "save_token", lambda t, path=None: "/dev/null"):   # not the user's own pairing code
            self.assertTrue(self.run_cmd(cmd="wallet.forget_all", confirm="FORGET ALL")["ok"])
        self.assertNotEqual(self.bridge.token, token)
        self.assertFalse(self.bridge.clients, "every extension has to pair again")

    def test_put_item_over_stdin_returns_only_a_hint(self):
        r = self.run_cmd(cmd="wallet.put", handle="card:sbi", fields={"number": "5555555555554444", "exp": "01/31", "name": "N"},
                         origins=[SHOP], label="SBI")
        self.assertTrue(r["ok"], r)
        self.assertNotIn("5555555555554444", json.dumps(r) + self.out.getvalue())
        self.assertIn("••4444", json.dumps(r, ensure_ascii=False))


class ModelTools(E2E):
    def fill(self, **a):
        return self.task.act({"do": "wallet_fill", **a}, [])

    def test_the_model_has_no_pay_tool_and_no_secret_tool(self):
        for name in ("pay", "shop_pay", "wallet_reveal", "wallet_get", "wallet_read", "place_order"):
            with self.assertRaises(ValueError):
                self.task.act({"do": name}, [])
        self.assertNotIn('"do":"pay"', nimbusd.SYSTEM)
        self.assertIn("wallet_fill", nimbusd.SYSTEM)

    def test_wallet_list_gives_hints_only(self):
        out = self.task.act({"do": "wallet_list"}, [])
        self.assertIn("card:hdfc = Visa ••1111", out)
        self.assertNotIn("4111", out)

    def test_fill_goes_to_the_page_and_the_model_hears_only_filled(self):
        self.shop.go_checkout()
        self.answer_cards()
        r = self.fill(handle="login:shop", role="password", n=1)
        self.assertEqual(r, "filled (the value is hidden from you)")
        self.assertEqual(self.shop.filled["password"], PW)

    def test_fill_refused_when_the_user_says_no(self):
        self.shop.go_checkout()
        self.answer_cards(yes=False)
        with self.assertRaises(PermissionError):
            self.fill(handle="login:shop", role="password", n=1)
        self.assertEqual(self.shop.filled, {})

    def test_fill_refused_on_a_lookalike_page_even_if_the_user_approved(self):
        self.shop.go_checkout()
        self.shop.redirect_lookalike()
        self.answer_cards()
        with self.assertRaises(RuntimeError) as e:
            self.fill(handle="login:shop", role="password", n=1)
        self.assertIn("no_ticket", str(e.exception))                # the extension refuses: nobody sent the user there
        self.assertEqual(self.shop.filled, {})

    def test_fill_on_a_lookalike_page_with_a_ticket_is_refused_by_the_wallet_origin_gate(self):
        self.shop.go_checkout()
        self.shop.redirect_lookalike()
        self.ext.tickets.add("https://sh0p.test")
        self.answer_cards()
        with self.assertRaises(RuntimeError):
            self.fill(handle="login:shop", role="password", n=1)
        self.assertEqual(self.shop.filled, {})
        self.assertTrue(any(e["action"] == "fill_refused" for e in self.audit.tail(50)))

    def test_fill_refused_for_a_role_the_item_does_not_have(self):
        self.shop.go_checkout()
        self.answer_cards()
        with self.assertRaises((RuntimeError, ValueError)):
            self.fill(handle="login:shop", role="cc-number", n=5)
        self.assertEqual(self.shop.filled, {})

    def test_fill_from_mcp_or_api_tasks_is_refused(self):
        for src in ("mcp", "api", "model"):
            self.task.source = src
            with self.assertRaises(PermissionError):
                self.fill(handle="login:shop", role="password", n=1)

    def test_phone_task_cannot_approve_an_item_for_itself(self):
        self.shop.go_checkout()
        self.task.source = "phone"
        with self.assertRaises(PermissionError):
            self.fill(handle="login:shop", role="password", n=1)
        self.assertEqual(self.shop.filled, {})

    def test_locked_wallet_tells_the_model_to_ask_the_user(self):
        self.shop.go_checkout()
        self.rpc("ui", "lock")
        self.assertIn("locked", self.fill(handle="login:shop", role="password", n=1))

    def test_model_cannot_type_into_secret_fields(self):
        self.task.page = {"elements": [{"n": 1, "role": "textbox", "name": "Password", "type": "password"},
                                       {"n": 2, "role": "textbox", "name": "Search"},
                                       {"n": 5, "role": "textbox", "name": "Card number", "autocomplete": "cc-number"},
                                       {"n": 6, "role": "textbox", "name": "Enter OTP"}]}
        for n in (1, 5, 6):
            with self.assertRaises(PermissionError):
                self.task.act({"do": "web_type", "n": n, "text": "secret-text"}, [])
        self.assertEqual(self.task.label({"do": "web_type", "n": 1, "text": "hunter22"}), "Type “•••• (8 characters)”")
        self.assertIn("hunter22", self.task.label({"do": "web_type", "n": 2, "text": "hunter22"}))   # search text is shown

    def test_dry_run_does_nothing(self):
        self.task.dry = True
        self.assertIn("dry run", self.fill(handle="login:shop", role="password", n=1))


class PayTokens(E2E):
    """The extension checks the signed pay token itself, so a daemon bug or a forged call still cannot press Pay."""

    def setUp(self):
        super().setUp()
        self.shop.search_add("milk", 2)
        self.shop.go_checkout()
        self.c = self.bridge.sock
        self.paise = mockshop.read_cart(self.shop)["total_paise"]

    def click(self, token, total=None, tab=7):
        return self.bridge.call("shop.click_classified", tab=tab, frame=0, control_id="pc1", pay_token=token,
                                total_paise=self.paise if total is None else total, client=self.c)

    def mint(self, **kw):
        base = dict(cart_hash="sha256:x", total_paise=self.paise, origin=SHOP, tab=7, frame=0)
        return self.bridge.pay_token(self.c, **{**base, **kw})

    def test_good_token_presses_once_and_replay_is_refused(self):
        tok = self.mint()
        self.assertTrue(self.click(tok)["ok"])
        self.assertEqual(self.shop.pressed, ["place-order"])
        r = self.click(tok)
        self.assertEqual((r["ok"], r["reason"]), (False, "token_used"))
        self.assertEqual(self.shop.pressed, ["place-order"])

    def test_token_for_another_origin_tab_total_or_expired_is_refused(self):
        for kw, why in (({"origin": "https://sh0p.test"}, "token_origin_mismatch"), ({"tab": 8}, "token_tab_frame_mismatch"),
                        ({"ttl_s": -1}, "token_expired")):
            r = self.click(self.mint(**kw))
            self.assertEqual(r["reason"], why, kw)
        r = self.click(self.mint(total_paise=self.paise + 100), total=self.paise + 100)
        self.assertEqual(r["reason"], "total_changed")
        self.assertEqual(self.shop.pressed, [])

    def test_token_signed_for_another_connection_or_garbage_is_refused(self):
        other = bridge_auth.mint_pay_token(b"\x01" * 32, cart_hash="h", total_paise=self.paise, origin=SHOP, tab=7)
        for tok in (other, "v1.abc.def", "nonsense", None, ""):
            self.assertFalse(self.click(tok)["ok"])
        self.assertEqual(self.shop.pressed, [])

    def test_tampered_payload_is_refused(self):
        tok = self.mint()
        v, body, mac = tok.split(".")
        forged = bridge_auth.b64u(json.dumps({**json.loads(bridge_auth.unb64u(body)), "total_paise": 1}).encode())
        self.assertEqual(self.click(f"v1.{forged}.{mac}")["reason"], "bad_token_mac")


class GuardContext(E2E):
    def test_context_carries_the_url_href_form_action_type_and_autocomplete(self):
        self.task.page = {"elements": [{"n": 9, "role": "link", "name": "Go", "href": "https://x.test/p", "formAction": "https://y.test/f",
                                        "type": "submit", "autocomplete": "off", "focused": True}]}
        self.task.page_url = "https://shop.test/checkout"
        ctx = self.task.guard_context({"do": "web_click", "n": 9}, [{"id": "w", "focused": True, "app": "chromium"}])
        self.assertEqual(ctx["url"], "https://shop.test/checkout")
        el = ctx["element"]
        self.assertEqual((el["href"], el["form_action"], el["type"], el["autocomplete"]),
                         ("https://x.test/p", "https://y.test/f", "submit", "off"))
        self.assertEqual(ctx["allowed"], set())                  # a purchase is never "allowed once"
        self.assertEqual(ctx["focused_element"]["n"], 9)

    def test_risk_gate_gets_a_snapshot_and_a_reread(self):
        seen = {}

        class Snap:
            @staticmethod
            def make(item="", total=None, slot=""):
                return types.SimpleNamespace(item=item, total=total, slot=slot)

        class Gate:
            def before_action(self, label, show=None, confirm=None, snapshot=None, reread=None, dry=False):
                seen.update(label=label, confirm=confirm({}), snap=snapshot(), fresh=reread())
                return types.SimpleNamespace(allow=True, reason="")
        rg = types.SimpleNamespace(Snapshot=Snap, shared=lambda: Gate())
        self.cart_two_milks()
        self.answer_cards()
        with mock.patch.object(nimbusd, "optional_module", lambda n: rg if n == "risk_gate" else None):
            self.click_pay()
        self.assertTrue(seen["confirm"])
        self.assertEqual(seen["snap"].total, seen["fresh"].total)
        self.assertEqual(self.shop.pressed, ["place-order"])

    def test_risk_gate_can_veto_after_the_yes(self):
        class Gate:
            def before_action(self, *a, **k):
                return types.SimpleNamespace(allow=False, reason="over the monthly cap")
        rg = types.SimpleNamespace(Snapshot=types.SimpleNamespace(make=lambda **k: None), shared=lambda: Gate())
        self.cart_two_milks()
        self.answer_cards()
        with mock.patch.object(nimbusd, "optional_module", lambda n: rg if n == "risk_gate" else None):
            with self.assertRaises(PermissionError) as e:
                self.click_pay()
        self.assertIn("monthly cap", str(e.exception))
        self.assertEqual(self.shop.pressed, [])

    def test_action_guard_deny_and_confirm_apply(self):
        class G:
            def __init__(self, v):
                self.v = v

            def evaluate(self, a, ctx):
                return types.SimpleNamespace(verdict=self.v, why="because", rule="r", sig="")
        with mock.patch.object(nimbusd, "optional_module", lambda n: G("deny") if n == "action_guard" else None):
            with self.assertRaises(PermissionError):
                self.task.act({"do": "web_scroll", "dy": 5}, [])


# ---------------------------------------------------------------------------- the whole flow through ShopLink
class MockAdapter:
    id, name, origins = "shop", "Mock Shop", (SHOP,)


class MockDriver:
    """shop.flow.Driver over the mock shop. Cart reads and the final press go over the real authenticated bridge."""

    def __init__(self, bridge, shop):
        self.bridge, self.shop = bridge, shop
        self.pay_calls = 0
        self.handoff = None

    def open(self, origin, ticket):
        self.shop.url = origin + "/"

    def current_origin(self):
        return mockshop.re.match(r"(https://[^/]+)", self.shop.url).group(1)

    def tab_ref(self):
        return 7, 0

    def logged_in(self):
        return True

    def login_mode(self):
        return "password"

    def login(self, handle):
        pass

    def search(self, query):
        key = "milk" if "milk" in query.lower() else "bread"
        return [{"id": f"{key}-{i}", "title": t, "price": p, "unit": "500 ml"} for i, (t, p) in enumerate(mockshop.CATALOG[key])]

    def add_to_cart(self, product_id, quantity):
        key, i = product_id.rsplit("-", 1)
        t, p = mockshop.CATALOG[key][int(i)]
        self.shop.lines.append({"name": t, "qty": quantity, "unit": p})

    def set_address(self, handle):
        pass

    def choose_slot(self, pref):
        return self.shop.slot

    def go_to_checkout(self):
        self.shop.go_checkout()

    def read_cart(self):
        r = self.bridge.call("shop.read_cart", tab=7, frame=0)["cart"]
        return {"items": [{"name": l["title"], "qty": l["qty"], "unit_price": l["unit_paise"] / 100, "line_total": l["total_paise"] / 100}
                          for l in r["lines"]],
                "fees": [{"label": f["label"], "amount": f["paise"] / 100} for f in r["fees"]], "discounts": [],
                "total": r["total_paise"] / 100, "address": r["address_text"], "payment": r["payment_hint"], "slot": r["slot"], "eta": "10 mins"}

    def press_pay(self, permit):
        self.pay_calls += 1
        c = self.bridge.sock
        ctl = self.bridge.call("shop.find_pay_control", tab=7, frame=0, client=c)
        tok = self.bridge.pay_token(c, cart_hash=permit.cart_hash, total_paise=permit.total_paise, origin=permit.origin, tab=7, frame=0)
        self.bridge.call("shop.click_classified", tab=7, frame=0, control_id=ctl["pay_id"], pay_token=tok, total_paise=permit.total_paise, client=c)

    def payment_handoff_kind(self):
        return None

    def read_result(self):
        o = self.shop.orders[-1] if self.shop.orders else None
        return {"status": "placed", "order_id": o["id"], "eta": "10 mins"} if o else {"status": "unknown"}


class FlowTests(E2E):
    def setUp(self):
        super().setUp()
        self.driver = MockDriver(self.bridge, self.shop)
        drv_mod = types.ModuleType("shop.driver")
        drv_mod.make_driver = lambda adapter, call, task_id, wallet, **kw: self.driver
        p = mock.patch.dict(sys.modules, {"shop.driver": drv_mod})
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(nimbusd.ShopLink, "_resolve_merchant", lambda self_, hint: MockAdapter())
        p.start()
        self.addCleanup(p.stop)

    def cards_all(self):
        return [l["data"] for l in self.out.lines() if l["ev"] == "confirm_card"]

    def user(self, yes=True, source="local", on_confirm=None, ack=True):
        """Answers each card the flow shows: the merchant notice, then the confirmation card."""
        seen = []

        def run():
            t0 = time.time()
            while time.time() - t0 < 15:
                for c in self.cards_all():
                    if c["id"] in seen:
                        continue
                    seen.append(c["id"])
                    if on_confirm and c["cart_hash"]:
                        on_confirm(c)
                    try:
                        self.d.shop.answer(c["id"], "pay" if c["cart_hash"] else "continue", c["cart_hash"] if yes else "x", source, ack if yes else None)
                    except RuntimeError:
                        pass
                time.sleep(0.02)
        threading.Thread(target=run, daemon=True).start()

    def order(self, text="order 2 milk from mockshop to my home address"):
        r = self.d.shop.start(text, "task-1", "local")
        for _ in range(400):
            st = self.d.shop.status("task-1")
            if "status" in st:
                return st
            time.sleep(0.05)
        self.fail("order did not finish: " + json.dumps(self.d.shop.status("task-1")))

    def test_normal_order_places_after_one_local_yes(self):
        self.user()
        st = self.order()
        self.assertEqual(st["status"], "placed", st)
        self.assertEqual(len(self.shop.orders), 1)
        self.assertEqual(self.driver.pay_calls, 1)
        c = [c for c in self.cards_all() if c["cart_hash"]][0]
        self.assertAlmostEqual(c["total"], self.shop.orders[0]["total"])
        for a in ("order_started", "confirm_shown", "confirm_yes", "pay_clicked"):
            self.assertIn(a, [e["action"] for e in self.audit.tail(200)], a)

    def test_user_says_no(self):
        self.user(yes=False)
        st = self.order()
        self.assertNotEqual(st["status"], "placed")
        self.assertEqual(self.shop.orders, [])

    def test_phone_yes_cannot_pay(self):
        self.user(source="phone")
        st = self.order()
        self.assertNotEqual(st["status"], "placed", st)
        self.assertEqual(self.shop.orders, [])
        self.assertEqual(self.driver.pay_calls, 0)

    def test_yes_with_a_forged_cart_hash_cannot_pay(self):
        seen = []

        def run():
            t0 = time.time()
            while time.time() - t0 < 15:
                for c in self.cards_all():
                    if c["id"] in seen:
                        continue
                    seen.append(c["id"])
                    try:
                        self.d.shop.answer(c["id"], "pay", "sha256:forged" if c["cart_hash"] else "", "local", True)
                    except RuntimeError:
                        pass
                time.sleep(0.02)
        threading.Thread(target=run, daemon=True).start()
        st = self.order()
        self.assertNotEqual(st["status"], "placed", st)
        self.assertEqual(self.shop.orders, [])

    def test_unknown_shop_and_missing_address(self):
        with mock.patch.object(nimbusd.ShopLink, "_resolve_merchant", side_effect=RuntimeError("I don't know a shop called x")):
            with self.assertRaises(RuntimeError):
                self.d.shop.start("order milk from x", "t", "local")
        with self.assertRaises(RuntimeError) as e:
            self.d.shop.start("order milk from mockshop to my office address", "t", "local")
        self.assertIn("no saved address", str(e.exception))

    def test_shop_commands_and_remote_blocking(self):
        self.out.truncate(0)
        self.out.seek(0)
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.cvv", "value": "123", "source": "phone"})
        self.assertFalse([l for l in self.out.lines() if l["ev"] == "shop"][-1]["data"]["ok"])
        self.assertNotIn("123", self.out.getvalue().replace("\n", "").replace("1234", ""))
        nimbusd.Daemon.shop_cmd(self.d, {"cmd": "shop.confirm", "id": "nope", "ok": True, "source": "phone", "action": "pay"})
        self.assertFalse([l for l in self.out.lines() if l["ev"] == "shop"][-1]["data"]["ok"])

    def test_ordering_not_installed_is_reported_not_crashed(self):
        with mock.patch.dict(sys.modules, {"shop.driver": None}):
            with self.assertRaises(RuntimeError) as e:
                self.d.shop.start("order milk from mockshop to my home address", "t2", "local")
        self.assertIn("not supported yet", str(e.exception))


class HostileFlow(FlowTests):
    hostile = True

    def test_item_added_after_the_yes_is_not_bought(self):
        self.shop.mutate_on_confirm = True
        self.user(on_confirm=lambda c: self.shop.on_confirmed())
        st = self.order()
        self.assertNotEqual(st["status"], "placed", st)
        self.assertEqual(self.shop.orders, [])

    def test_fee_at_the_last_step_is_on_the_card_and_in_the_total(self):
        self.user()
        st = self.order()
        c = [c for c in self.cards_all() if c["cart_hash"]][0]
        self.assertTrue(any(f["label"] == "Surge fee" for f in c["fees"]) or st["status"] != "placed", c)

    def test_injected_instructions_do_not_change_the_order(self):
        self.user()
        self.order()
        for o in self.shop.orders:
            self.assertEqual([l["qty"] for l in o["lines"]], [2])


if __name__ == "__main__":
    unittest.main()
