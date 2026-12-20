# SPDX-License-Identifier: MIT
"""Policy (limits, allow-list, extra confirms) and history (day accounting, repeat orders, fail-closed storage)."""
import dataclasses
import json
import os
import stat
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import shopcore_fakes as K  # noqa: E402
from shop import cart as C  # noqa: E402
from shop import history as H  # noqa: E402
from shop import policy as P  # noqa: E402
from shop.history import HistItem, OrderHistory  # noqa: E402
from test_shop_core_cart import BREAD, MILK, PICKS, snap  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402

IST = H.IST_OFFSET_S


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = K.Clock()
        self.hist = OrderHistory(os.path.join(self.tmp.name, "orders.json"), clock=self.clock)

    def rec(self, total=10000, status="placed", at=None, origin=K.ORIGIN, address="addr:home", rid=None):
        at = self.clock() if at is None else at
        r = K.past_order(self.hist, total=total, address=address, status=status, at=at, origin=origin)
        return dataclasses.replace(r, record_id=rid or r.record_id)


class DayAccounting(Base):
    def test_sums_placed_and_pending_only(self):
        self.hist.add(self.rec(10000, "placed", rid="a"))
        self.hist.add(self.rec(20000, "pending", rid="b"))
        self.hist.add(self.rec(40000, "failed", rid="c"))
        self.hist.add(self.rec(80000, "cancelled", rid="d"))
        self.assertEqual(self.hist.spent_today(), 30000)

    def test_day_boundary_is_india_midnight(self):
        midnight = H.day_start(K.NOW, IST)
        self.assertEqual((midnight + IST) % 86400, 0)
        self.hist.add(self.rec(10000, at=midnight - 1, rid="yesterday"))
        self.hist.add(self.rec(20000, at=midnight, rid="today"))
        self.clock.t = midnight + 3600
        self.assertEqual(self.hist.spent_today(), 20000)
        self.clock.t = midnight - 60
        self.assertEqual(self.hist.spent_today(), 10000)

    def test_timezone_is_configurable(self):
        h = OrderHistory(os.path.join(self.tmp.name, "o2.json"), clock=self.clock, tz_offset_s=0)
        self.assertEqual(H.day_start(K.NOW, 0) % 86400, 0)
        self.assertIsInstance(h.spent_today(), int)

    def test_old_orders_do_not_count(self):
        self.hist.add(self.rec(99999, at=K.NOW - 2 * 86400, rid="old"))
        self.assertEqual(self.hist.spent_today(), 0)

    def test_reserve_checks_budget_atomically(self):
        self.hist.add(self.rec(25000, rid="a"))
        r = self.rec(10000, rid="b")
        with self.assertRaises(H.LimitExceeded):
            self.hist.reserve(r, per_day_paise=30000)
        self.assertIsNone(self.hist.get("b"))
        ok = self.hist.reserve(self.rec(5000, rid="c"), per_day_paise=30000)
        self.assertEqual(ok.status, "pending")
        self.assertEqual(self.hist.spent_today(), 30000)

    def test_reserve_race_only_one_wins(self):
        results = []

        def go(i):
            try:
                self.hist.reserve(self.rec(20000, rid=f"r{i}"), per_day_paise=30000)
                results.append("ok")
            except H.LimitExceeded:
                results.append("limit")
        ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(self.hist.spent_today(), 20000)

    def test_none_limit_means_no_check(self):
        self.hist.reserve(self.rec(10 ** 7, rid="x"), per_day_paise=None)

    def test_update_status_changes_accounting(self):
        self.hist.reserve(self.rec(10000, rid="p"), per_day_paise=None)
        self.assertEqual(self.hist.spent_today(), 10000)
        self.hist.update("p", status="failed")
        self.assertEqual(self.hist.spent_today(), 0)
        self.hist.update("p", status="placed", order_id="ORD99887", eta_text="10 mins")
        self.assertEqual(self.hist.get("p").order_id, "ORD99887")
        with self.assertRaises(H.HistoryError):
            self.hist.update("nope", status="placed")
        with self.assertRaises(H.HistoryError):
            self.hist.update("p", status="weird")


class Storage(Base):
    def test_file_is_private_and_atomic(self):
        self.hist.add(self.rec(rid="a"))
        assert_mode(self, self.hist.path, 0, mask=0o077)
        self.assertEqual([f for f in os.listdir(self.tmp.name) if f.startswith(".orders-")], [])

    def test_corrupt_file_fails_closed(self):
        for content in (b"{not json", b'{"orders": "x"}', b"[]", b'{"orders":[{"record_id":"a"}]}'):
            with open(self.hist.path, "wb") as f:
                f.write(content)
            with self.assertRaises(H.HistoryCorrupt):
                self.hist.spent_today()
            with self.assertRaises(H.HistoryCorrupt):
                self.hist.add(self.rec(rid="z"))              # never overwrite what it cannot read
        self.assertEqual(open(self.hist.path, "rb").read(), b'{"orders":[{"record_id":"a"}]}')

    def test_missing_and_empty_file_are_empty(self):
        self.assertEqual(self.hist.spent_today(), 0)
        open(self.hist.path, "w").close()
        self.assertEqual(self.hist.all(), [])

    def test_no_secrets_stored(self):
        r = dataclasses.replace(self.rec(rid="s"), items=(HistItem("Milk 4242424242424242 card", 1, 100),),
                                payment_label="Visa 4111111111111111", order_id="not an id!!", merchant_name="Shop‮\n")
        self.hist.add(r)
        text = open(self.hist.path).read()
        self.assertNotIn("4242424242424242", text)
        self.assertNotIn("4111111111111111", text)
        got = self.hist.get("s")
        self.assertEqual(got.order_id, "")
        self.assertNotIn("‮", got.merchant_name)
        self.assertNotIn("password", text.lower())

    def test_duplicate_id_and_cap(self):
        self.hist.add(self.rec(rid="a"))
        with self.assertRaises(H.HistoryError):
            self.hist.add(self.rec(rid="a"))
        for i in range(H.MAX_RECORDS + 5):
            self.hist.add(self.rec(rid=f"n{i}", at=K.NOW - 1000 + i * 0.001))
        self.assertLessEqual(len(self.hist.all()), H.MAX_RECORDS)

    def test_forget_all(self):
        self.hist.add(self.rec(rid="a"))
        self.hist.forget_all()
        self.assertFalse(os.path.exists(self.hist.path))
        self.hist.forget_all()

    def test_last_order_and_first_time(self):
        self.assertFalse(self.hist.has_ordered_from(K.ORIGIN))
        self.hist.add(self.rec(rid="f", status="failed", at=K.NOW - 500))
        self.assertFalse(self.hist.has_ordered_from(K.ORIGIN))            # a failed try does not make it familiar
        self.hist.add(self.rec(rid="a", at=K.NOW - 400))
        self.hist.add(self.rec(rid="b", at=K.NOW - 300))
        self.hist.add(self.rec(rid="c", at=K.NOW - 200, origin="https://other.test"))
        self.assertEqual(self.hist.last_order(K.ORIGIN).record_id, "b")
        self.assertEqual(self.hist.last_order().record_id, "c")
        self.assertTrue(self.hist.has_ordered_from(K.ORIGIN))


class Evaluate(Base):
    def decide(self, snapshot=None, intent=None, policy=None, now=None):
        snapshot = snapshot or snap()
        intent = intent or K.make_intent()
        findings = C.diff(intent, snapshot, picks=PICKS, address=K.ADDR)
        pol = policy or P.Policy(P.Limits(), [K.ORIGIN])
        return pol.evaluate(intent, snapshot, findings, self.hist, now=now or K.NOW)

    def test_merchant_allowlist_empty_by_default(self):
        self.assertFalse(P.Policy().merchant_allowed(K.ORIGIN))
        d = self.decide(policy=P.Policy())
        self.assertFalse(d.allowed)
        self.assertIn("merchant_not_allowed", d.blocks)

    def test_allowlist_forms(self):
        p = P.Policy(allowed_merchants=["Shop.test", "https://other.test/"])
        self.assertTrue(p.merchant_allowed("https://shop.test"))
        self.assertTrue(p.merchant_allowed("https://other.test"))
        self.assertFalse(p.merchant_allowed("http://shop.test"))
        self.assertFalse(p.merchant_allowed("https://shop.test.evil.com"))
        p.allow_merchant("https://new.test")
        self.assertIn("https://new.test", p.allowed_merchants)

    def test_first_time_merchant_needs_extra_confirm(self):
        d = self.decide()
        self.assertTrue(d.allowed)
        self.assertIn(P.FIRST_TIME_MERCHANT, d.extra_confirms)
        self.assertTrue(d.first_time_merchant)

    def test_known_merchant_has_no_extra_confirm(self):
        self.hist.add(self.rec(rid="a", at=K.NOW - 86400 * 2))
        d = self.decide()
        self.assertEqual((d.allowed, d.extra_confirms), (True, ()))

    def test_over_order_limit(self):
        self.hist.add(self.rec(rid="a", at=K.NOW - 86400 * 2))
        d = self.decide(policy=P.Policy(P.Limits(per_order_paise=10000), [K.ORIGIN]))
        self.assertEqual(d.extra_confirms, (P.OVER_ORDER_LIMIT,))
        self.assertTrue(d.allowed)

    def test_over_day_limit_counts_today(self):
        self.hist.add(self.rec(rid="a", at=K.NOW - 86400 * 2))
        self.hist.add(self.rec(250000, rid="today", at=K.NOW - 10))
        d = self.decide()                       # 128 today + 2500 > 3000? 2500 + 128 = 2628: under
        self.assertNotIn(P.OVER_DAY_LIMIT, d.extra_confirms)
        self.hist.add(self.rec(60000, rid="today2", at=K.NOW - 5))
        d = self.decide()
        self.assertIn(P.OVER_DAY_LIMIT, d.extra_confirms)
        self.assertEqual(d.day_spent_paise, 310000)

    def test_hard_limits_block(self):
        self.hist.add(self.rec(rid="a", at=K.NOW - 86400 * 2))
        d = self.decide(policy=P.Policy(P.Limits(per_order_paise=5000, hard_per_order_paise=12000), [K.ORIGIN]))
        self.assertFalse(d.allowed)
        self.assertIn("over_hard_order_limit", d.blocks)

    def test_address_change_needs_extra_confirm(self):
        self.hist.add(self.rec(rid="a", address="addr:work", at=K.NOW - 86400 * 2))
        d = self.decide()
        self.assertIn(P.ADDRESS_CHANGED, d.extra_confirms)

    def test_block_findings_block(self):
        d = self.decide(snapshot=snap(extras=(("Tip", 10),)))
        self.assertFalse(d.allowed)
        self.assertIn("tip_added", d.blocks)

    def test_warnings_need_extra_confirm(self):
        self.hist.add(self.rec(rid="a", at=K.NOW - 86400 * 2))
        d = self.decide(snapshot=snap(items=(dict(MILK, qty=1, line_total=27), BREAD)))
        self.assertTrue(d.allowed)
        self.assertIn(P.WARNINGS_PRESENT, d.extra_confirms)

    def test_unreadable_total_blocks(self):
        d = self.decide(snapshot=snap(total=None))
        self.assertFalse(d.allowed)
        self.assertIn("total_unreadable", d.blocks)

    def test_corrupt_history_blocks(self):
        with open(self.hist.path, "w") as f:
            f.write("garbage")
        d = self.decide()
        self.assertFalse(d.allowed)
        self.assertIn("history_unreadable", d.blocks)

    def test_forbidden_actions(self):
        for a in ("apply_coupon", "add_tip", "donate", "subscribe", "add_addon"):
            with self.assertRaises(P.ForbiddenAction):
                P.assert_action_allowed(a)
        P.assert_action_allowed("add_to_cart")

    def test_limits_validation(self):
        for bad in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                P.Limits(per_order_paise=bad)

    def test_from_settings(self):
        from wallet.config import Settings
        s = Settings()
        s.per_order_limit, s.per_day_limit, s.merchant_allowlist = 500.0, 1500.5, ["shop.test"]
        p = P.Policy.from_settings(s)
        self.assertEqual((p.limits.per_order_paise, p.limits.per_day_paise), (50000, 150050))
        self.assertTrue(p.merchant_allowed(K.ORIGIN))


class RepeatFromHistory(Base):
    def test_last_order_to_intent(self):
        from shop import intent as I
        self.hist.add(self.rec(9900, rid="a", at=K.NOW - 86400))
        last = self.hist.last_order(K.ORIGIN)
        intent = I.intent_from_history(last, task_id="t9", now=K.NOW)
        self.assertEqual(intent.source, "history")
        with self.assertRaises(I.IntentError):
            I.freeze(intent)
        I.freeze(intent, approved=True)


if __name__ == "__main__":
    unittest.main()
