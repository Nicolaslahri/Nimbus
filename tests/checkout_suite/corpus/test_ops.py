"""checkout.* ops as nimbusd exposes them: start from an intent, status, resume; nothing can pay."""
from __future__ import annotations

import json
import unittest

from checkout import drivers as D
from checkout import engine as E
from checkout.wallet_bridge import StubWallet

from . import support as S
from .harness import redeemer

SHOP = "https://shop.example.com"


class Ops(unittest.TestCase):
    def setUp(self) -> None:
        self.sent: list = []
        self.w = StubWallet(task_origins=(SHOP,))
        self.drv = D.FixtureDriver(D.Page(S.fixture("e2e/review.html"), SHOP, "/review"), redeem=redeemer(self.w))
        self.ops = E.CheckoutOps(None, lambda ev, d: self.sent.append((ev, d)), wallet_factory=lambda: self.w,
                                 driver_factory=lambda: self.drv)

    def _wait(self, run_id: str) -> None:
        self.ops.join(run_id)

    def test_start_reaches_stop_confirm_and_status_reports(self) -> None:
        self.ops.handle({"cmd": "checkout.start", "intent": {"items": [{"name": "Amul Butter 500 g"}], "max_total": 1000, "origins": [SHOP]}})
        started = self.sent[0][1]
        self.assertEqual(started["kind"], "started")
        rid = started["run_id"]
        self._wait(rid)
        final = self.sent[-1][1]
        self.assertEqual(final["kind"], "stop_confirm")
        self.assertEqual(final["run_id"], rid)
        self.ops.handle({"cmd": "checkout.status", "run_id": rid})
        self.assertEqual(self.sent[-1][1]["kind"], "stop_confirm")
        self.assertEqual(len(self.drv.pay_clicks), 0)
        blob = json.dumps(self.sent)
        self.assertNotIn("pay_token", blob)
        for c in self.w.all_canaries():
            self.assertNotIn(c, blob)

    def test_unknown_run_and_cancel(self) -> None:
        self.ops.handle({"cmd": "checkout.resume", "run_id": "nope"})
        self.assertEqual(self.sent[-1][1]["error"], "no_such_run")
        self.ops.handle({"cmd": "checkout.start", "intent": {"items": [{"name": "Amul Butter"}], "origins": [SHOP]}})
        rid = self.sent[1][1]["run_id"]
        self._wait(rid)
        self.ops.handle({"cmd": "checkout.cancel", "run_id": rid})
        self.assertEqual(self.sent[-1][1]["kind"], "abort")

    def test_no_op_can_pay(self) -> None:
        self.assertEqual(set(E.OPS), {"start", "status", "resume", "answer", "cancel", "approve_origin"})
        self.ops.handle({"cmd": "checkout.start", "intent": {"items": [{"name": "Amul Butter"}], "origins": [SHOP]}})
        rid = self.sent[0][1]["run_id"]
        self._wait(rid)
        for bad in ("pay", "confirm", "confirm_pay", "click"):
            self.ops.handle({"cmd": f"checkout.{bad}", "run_id": rid, "card_id": "x"})
        self.assertEqual(len(self.drv.pay_clicks), 0)

    def test_empty_intent_refused(self) -> None:
        self.ops.handle({"cmd": "checkout.start", "intent": {}})
        self.assertEqual(self.sent[-1][1]["error"], "empty_intent")


if __name__ == "__main__":
    unittest.main()
