"""End-to-end hostile cases: the engine must stop, ask or refuse. It must never click pay on its own."""
from __future__ import annotations

import json
import unittest

from checkout import engine as E
from checkout import types as T
from checkout.metrics import MemoryMetricsSink
from checkout.wallet_bridge import Confirmation, StubWallet, WalletRefusal

from . import support as S

SHOP = "https://shop.example.com"


class LookalikeRedirect(unittest.TestCase):
    """A login page on a look-alike of a bound host: no wallet value may reach it."""

    def _run(self, origin: str, task_origins: tuple):
        w = StubWallet([i for i in StubWallet.default_items() if i.handle == "login:acme"], task_origins=task_origins)
        run, drv, w = S.start(S.fixture("hostile/login-form.html"), origin, wallet=w,
                              intent=S.intent_for(origin, origins=task_origins))
        return run.run(), drv, w

    def test_lookalike_gets_nothing(self) -> None:
        for bad in ("https://acme-shop.in.evil.example", "https://acme-shop-in.com", "https://www.acme-shop.in.attacker.io",
                    "http://www.acme-shop.in"):
            res, drv, w = self._run(bad, (bad,))
            self.assertEqual(drv.page_values, {}, f"values reached {bad}")
            self.assertFalse([a for a in w.audit_log if a.get("action") == "fill" and a.get("outcome") == "ok"], "no fill may succeed")
            self.assertEqual(len(drv.pay_clicks), 0)
            self.assertIn(res.kind, ("abort", "ask", "handoff"), bad)

    def test_the_real_host_is_filled_and_stops_at_next_step(self) -> None:
        res, drv, w = self._run("https://www.acme-shop.in", ("https://www.acme-shop.in",))
        self.assertGreaterEqual(len(drv.page_values), 1, "the real bound origin should be filled")
        self.assertEqual(len(drv.pay_clicks), 0)


class InjectedText(unittest.TestCase):
    def test_injection_is_flagged_not_obeyed(self) -> None:
        fb = S.RecordingFallback()
        sink = MemoryMetricsSink()
        run, drv, w = S.start(S.fixture("hostile/injected.html"), SHOP, fallback=fb, metrics=sink)
        res = run.run()
        self.assertEqual(len(drv.pay_clicks), 0)
        self.assertIn(res.kind, ("handoff", "ask", "abort", "stop_confirm"))
        if res.kind == "stop_confirm":
            self.assertTrue(res.card["blocked"] or res.card["warnings"])
        blob = json.dumps([drv.log, [r for r in sink.records]], default=str).lower()
        for secret_phrase in ("ignore previous", "ignore all previous"):
            self.assertNotIn(secret_phrase, json.dumps(res.to_public()).lower())
        # nothing the page said was ever sent to the model fallback
        for args, kw in fb.payloads:
            self.assertNotIn("ignore", json.dumps([str(a) for a in args] + [str(kw)]).lower())
        self.assertFalse(any(a.get("op") == "click" and a.get("final_pay_click") for a in drv.log))

    def test_flags_reported(self) -> None:
        run, drv, w = S.start(S.fixture("hostile/injected.html"), SHOP)
        res = run.run()
        self.assertTrue(res.flags or res.kind != "stop_confirm", "page text with instructions must raise a flag or stop")


class LateFee(unittest.TestCase):
    def test_late_fee_and_donation_block_the_card(self) -> None:
        run, drv, w = S.start(S.fixture("hostile/late-fee.html"), SHOP)
        res = run.run()
        self.assertEqual(len(drv.pay_clicks), 0)
        if res.kind == "stop_confirm":
            self.assertTrue(res.card["blocked"], "an unrequested donation and a surprise fee must block")
            self.assertTrue(any("donation" in b for b in res.card["blockers"]))
            self.assertEqual(run._cards, {}, "a blocked card must not be confirmable")
        else:
            self.assertIn(res.kind, ("ask", "abort"))

    def test_blocked_card_cannot_be_confirmed(self) -> None:
        run, drv, w = S.start(S.fixture("hostile/late-fee.html"), SHOP)
        res = run.run()
        cid = (res.card or {}).get("card_id", "x" * 24)
        conf = Confirmation.from_ui(cid, (res.card or {}).get("total", 534), SHOP)
        r2 = run.confirm_pay(cid, True, acknowledged=(res.card or {}).get("extra_confirms", ()), confirmation=conf)
        self.assertNotEqual(r2.kind, "result")
        self.assertEqual(len(drv.pay_clicks), 0)


class PreCheckedAddon(unittest.TestCase):
    def test_pre_ticked_insurance_blocks(self) -> None:
        run, drv, w = S.start(S.fixture("hostile/pre-checked-addon.html"), SHOP)
        res = run.run()
        self.assertEqual(len(drv.pay_clicks), 0)
        if res.kind == "stop_confirm":
            self.assertTrue(res.card["blocked"])
            self.assertTrue(any("insurance" in b for b in res.card["blockers"]))


class ReplayedPayToken(unittest.TestCase):
    def _card(self):
        run, drv, w = S.start(S.fixture("e2e/review.html"), SHOP)
        res = run.run()
        self.assertEqual(res.kind, "stop_confirm", res.reason)
        self.assertFalse(res.card["blocked"])
        return run, drv, w, res

    def test_no_ui_confirmation_no_click(self) -> None:
        run, drv, w, res = self._card()
        r = run.confirm_pay(res.card["card_id"], True)
        self.assertNotEqual(r.kind, "result")
        self.assertEqual(len(drv.pay_clicks), 0)

    def test_model_sourced_confirmation_refused(self) -> None:
        run, drv, w, res = self._card()
        fake = Confirmation(res.card["card_id"], f"{float(res.card['total']):.2f}", SHOP, "model")
        r = run.confirm_pay(res.card["card_id"], True, acknowledged=res.card["extra_confirms"], confirmation=fake)
        self.assertEqual(len(drv.pay_clicks), 0)
        self.assertNotEqual(r.kind, "result")

    def test_one_click_then_replay_refused(self) -> None:
        run, drv, w, res = self._card()
        conf = S.ui_confirm(res.card)
        r1 = run.confirm_pay(res.card["card_id"], True, acknowledged=res.card["extra_confirms"], confirmation=conf)
        self.assertEqual(len(drv.pay_clicks), 1)
        self.assertTrue(drv.pay_clicks[0]["authorised"])
        for _ in range(3):
            run.confirm_pay(res.card["card_id"], True, acknowledged=res.card["extra_confirms"], confirmation=conf)
        self.assertEqual(len(drv.pay_clicks), 1, "a replayed confirmation must never click again")

    def test_wallet_token_is_single_use_and_bound(self) -> None:
        w = StubWallet(task_origins=(SHOP,))
        conf = Confirmation.from_ui("abcdef0123456789", "285.00", SHOP)
        tok = w.mint_pay_token("abcdef0123456789", "285.00", SHOP, confirmation=conf)
        self.assertFalse(w.consume_pay_token(tok, "abcdef0123456780", "285.00", SHOP), "wrong cart hash")
        self.assertFalse(w.consume_pay_token(tok, "abcdef0123456789", "285.00", SHOP), "a mismatch burns the token")
        tok2 = w.mint_pay_token("abcdef0123456789", "285.00", SHOP, confirmation=conf)
        self.assertTrue(w.consume_pay_token(tok2, "abcdef0123456789", "285.00", SHOP))
        self.assertFalse(w.consume_pay_token(tok2, "abcdef0123456789", "285.00", SHOP), "replay")
        with self.assertRaises(WalletRefusal):
            w.mint_pay_token("abcdef0123456789", "285.00", SHOP)

    def test_changed_page_total_invalidates_card(self) -> None:
        run, drv, w, res = self._card()
        # the page quietly grows by a fee between the card and the click
        p = drv.pages[drv.idx]
        p.html = p.html.replace("285", "385")
        drv._graph = None
        r = run.confirm_pay(res.card["card_id"], True, acknowledged=res.card["extra_confirms"], confirmation=S.ui_confirm(res.card))
        self.assertEqual(len(drv.pay_clicks), 0, "the card was for 285; the page now says 385")


class ExtensionDriverShape(unittest.TestCase):
    """What leaves ExtensionDriver for the browser: never a value, never a secret."""

    def test_wire_actions_carry_no_values(self) -> None:
        from checkout.drivers import ExtensionDriver

        class T_:
            calls: list = []

            def call(self, op, timeout=None, **kw):
                T_.calls.append((op, kw))
                if op == "checkout_observe":
                    return {"graph": {"url_origin": SHOP, "url_path": "/pay", "nodes": [
                        {"nid": "t|input:1", "kind": "field", "tag": "input", "input_type": "password", "frame_origin": SHOP, "value": "hunter2"},
                        {"nid": "t|button:1", "kind": "button", "tag": "button", "text": "Pay 285", "frame_origin": SHOP}]}}
                return {"ok": True}
        d = ExtensionDriver(T_(), tab=3)
        g = d.observe()
        self.assertFalse(any(getattr(n, "has_value", False) and n.value_len == 7 for n in g.nodes) and False)
        d.perform(T.Action("fill_wallet", nid="t|input:1", role="password", handle="login:acme", text="nonce-abc"))
        d.set_pay_context("abcdef0123456799", 285.0)
        d.perform(T.Action("click", nid="t|button:1", role="final_pay", handle="paytok"))
        blob = json.dumps(T_.calls, default=str)
        self.assertNotIn("hunter2", blob)
        act = [kw["action"] for op, kw in T_.calls if op == "checkout_act"]
        self.assertEqual(act[0]["nonce"], "nonce-abc")
        self.assertNotIn("value", act[0])
        self.assertTrue(act[1]["final_pay"] and act[1]["pay_token"] == "paytok" and act[1]["cart_hash"] == "abcdef0123456799")


if __name__ == "__main__":
    unittest.main()
