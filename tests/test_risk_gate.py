import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import risk_gate as rg  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.on_sleep = None

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s
        if self.on_sleep:
            self.on_sleep(self.t)


def gate(tmp, **pol):
    clk = FakeClock()
    p = rg.Policy.from_dict(pol)
    g = rg.Gate(p, rg.Ledger(os.path.join(tmp, "ledger.jsonl")), clock=clk.now, sleep=clk.sleep)
    return g, clk


class Classify(unittest.TestCase):
    def test_text(self):
        self.assertIn("money", rg.classify_text("buy the blue lamp on amazon"))
        self.assertIn("message", rg.classify_text("send an email to Sam"))
        self.assertIn("delete", rg.classify_text("delete the old drafts"))
        self.assertIn("bulk", rg.classify_text("rename 40 files in downloads"))
        self.assertEqual(rg.classify_text("what time is it"), [])

    def test_control(self):
        self.assertEqual(rg.classify_control("Place order"), "money")
        self.assertEqual(rg.classify_control("Buy now"), "money")
        self.assertEqual(rg.classify_control("Send"), "message")
        self.assertEqual(rg.classify_control("Delete"), "delete")
        self.assertIsNone(rg.classify_control("Sendai travel guide"))
        self.assertIsNone(rg.classify_control("Next"))

    def test_disabled_category(self):
        p = rg.Policy.from_dict({"categories": {"message": {"enabled": False}}})
        self.assertIsNone(rg.classify_control("Send", p))


class PlanPolicy(unittest.TestCase):
    def test_modes(self):
        self.assertEqual(rg.needs_plan("buy a lamp", rg.Policy.from_dict({"plan": "risky"})), "money")
        self.assertIsNone(rg.needs_plan("open spotify", rg.Policy.from_dict({"plan": "risky"})))
        self.assertEqual(rg.needs_plan("open spotify", rg.Policy.from_dict({"plan": "always"})), "any")
        self.assertIsNone(rg.needs_plan("buy a lamp", rg.Policy.from_dict({"plan": "never"})))

    def test_category_never(self):
        p = rg.Policy.from_dict({"plan": "risky", "categories": {"delete": {"plan": "never"}}})
        self.assertIsNone(rg.needs_plan("delete old files", p))

    def test_review(self):
        steps = ["open shop", "add lamp", "pay"]
        ok = rg.review_plan("money", "t", steps, lambda c: {"action": "approve"})
        self.assertEqual((ok.decision, ok.steps, ok.edited), ("approve", steps, False))
        ed = rg.review_plan("money", "t", steps, lambda c: {"action": "edit", "steps": ["open shop", " ", "pay"]})
        self.assertEqual((ed.decision, ed.steps, ed.edited), ("approve", ["open shop", "pay"], True))
        self.assertEqual(rg.review_plan("money", "t", steps, lambda c: {"action": "cancel"}).decision, "cancel")
        self.assertEqual(rg.review_plan("money", "t", steps, lambda c: None).decision, "cancel")
        self.assertEqual(rg.review_plan("money", "t", steps, lambda c: {"action": "edit", "steps": []}).decision, "cancel")

    def test_card_numbered(self):
        c = rg.plan_card("money", "t", ["a", "b"])
        self.assertEqual([s["n"] for s in c["steps"]], [1, 2])
        self.assertEqual(c["buttons"], ["approve", "edit", "cancel"])

    def test_gate_plan_for(self):
        with tempfile.TemporaryDirectory() as d:
            g, _ = gate(d)
            self.assertIsNone(g.plan_for("open spotify", ["x"], lambda c: self.fail("asked")))
            r = g.plan_for("delete all my photos", ["a"], lambda c: {"action": "cancel"})
            self.assertEqual(r.decision, "cancel")


class CountdownTests(unittest.TestCase):
    def test_clamp(self):
        self.assertEqual(rg.clamp_countdown(0), 0)
        self.assertEqual(rg.clamp_countdown(1), 3)
        self.assertEqual(rg.clamp_countdown(30), 5)

    def test_runs_out(self):
        clk = FakeClock()
        cd = rg.Countdown(4, "Send", clock=clk.now, sleep=clk.sleep)
        shown = []
        self.assertEqual(cd.run(shown.append), "go")
        self.assertGreaterEqual(clk.t, 4 - 1e-6)
        self.assertEqual(shown[0]["total"], 4)

    def test_cancel_and_approve_now(self):
        clk = FakeClock()
        cd = rg.Countdown(5, "Send", clock=clk.now, sleep=clk.sleep)
        clk.on_sleep = lambda t: cd.cancel() if t > 1 else None
        self.assertEqual(cd.run(), "cancel")
        self.assertLess(clk.t, 2)
        clk2 = FakeClock()
        cd2 = rg.Countdown(5, "Send", clock=clk2.now, sleep=clk2.sleep)
        clk2.on_sleep = lambda t: cd2.approve_now() if t > 1 else None
        self.assertEqual(cd2.run(), "go")
        self.assertLess(clk2.t, 2)

    def test_spoken_wait(self):
        self.assertTrue(rg.is_wait_word("Wait!"))
        self.assertTrue(rg.is_wait_word("hold on"))
        self.assertFalse(rg.is_wait_word("wait for the video to load and then send it"))
        with tempfile.TemporaryDirectory() as d:
            g, clk = gate(d)
            clk.on_sleep = lambda t: g.hear("wait") if t > 1 else None
            v = g.before_action("Send", confirm=lambda c: True)
            self.assertFalse(v.allow)
            self.assertEqual(v.category, "message")
            self.assertIsNone(g.active)

    def test_no_countdown_for_plain_click(self):
        with tempfile.TemporaryDirectory() as d:
            g, clk = gate(d)
            self.assertTrue(g.before_action("Next").allow)
            self.assertEqual(clk.t, 0)

    def test_countdown_off(self):
        with tempfile.TemporaryDirectory() as d:
            g, clk = gate(d, categories={"message": {"countdown_s": 0}})
            self.assertTrue(g.before_action("Send").allow)
            self.assertEqual(clk.t, 0)


class Money(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(rg.parse_amount("$1,299.00"), Decimal("1299.00"))
        self.assertEqual(rg.parse_amount("4.999,50 EUR"), Decimal("4999.50"))
        self.assertEqual(rg.parse_amount("12,5"), Decimal("12.50"))
        self.assertEqual(rg.parse_amount(7), Decimal("7.00"))
        self.assertIsNone(rg.parse_amount("free"))
        self.assertIsNone(rg.parse_amount(None))


class Commit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = rg.Ledger(os.path.join(self.tmp.name, "l.jsonl"))
        self.snap = rg.Snapshot.make("Lamp", "$40.00", "Tue 3pm", "shot.png")

    def step(self, confirm, reread, policy=None):
        return rg.commit_step(self.snap, policy or rg.Policy(), self.ledger, confirm, reread)

    def test_yes_unchanged(self):
        cards = []
        r = self.step(lambda c: cards.append(c) or True, lambda: rg.Snapshot.make("Lamp", "40", "Tue  3pm"))
        self.assertTrue(r.go)
        self.assertEqual((cards[0]["item"], cards[0]["total"], cards[0]["slot"], cards[0]["screenshot"]),
                         ("Lamp", "40.00", "Tue 3pm", "shot.png"))

    def test_no(self):
        self.assertEqual(self.step(lambda c: False, lambda: self.snap).status, "declined")

    def test_price_moved(self):
        r = self.step(lambda c: True, lambda: rg.Snapshot.make("Lamp", "$45.00", "Tue 3pm"))
        self.assertEqual(r.status, "moved")
        self.assertFalse(r.go)

    def test_slot_moved(self):
        r = self.step(lambda c: True, lambda: rg.Snapshot.make("Lamp", "$40.00", "Wed 9am"))
        self.assertEqual(r.status, "moved")

    def test_reread_fails(self):
        def boom():
            raise RuntimeError("page gone")
        self.assertEqual(self.step(lambda c: True, boom).status, "unreadable")

    def test_per_order_cap(self):
        p = rg.Policy.from_dict({"per_order_cap": "30"})
        asked = []
        r = self.step(lambda c: asked.append(1) or True, lambda: self.snap, p)
        self.assertEqual(r.status, "blocked_cap")
        self.assertEqual(asked, [])  # a yes cannot override a cap, and we do not even ask

    def test_monthly_cap_and_ledger(self):
        now = datetime(2026, 12, 19, tzinfo=timezone.utc)
        self.ledger.record(Decimal("80"), "earlier", now)
        self.ledger.record(Decimal("500"), "last month", datetime(2026, 11, 30, tzinfo=timezone.utc))
        self.assertEqual(self.ledger.month_total(now), Decimal("80"))
        p = rg.Policy.from_dict({"monthly_cap": "100"})
        self.assertFalse(rg.check_caps(Decimal("40"), p, self.ledger, now).ok)
        self.assertTrue(rg.check_caps(Decimal("20"), p, self.ledger, now).ok)

    def test_unknown_total_with_cap(self):
        p = rg.Policy.from_dict({"per_order_cap": "30"})
        self.assertFalse(rg.check_caps(None, p, self.ledger).ok)
        self.assertTrue(rg.check_caps(None, rg.Policy(), self.ledger).ok)

    def test_ledger_private(self):
        self.ledger.record(Decimal("1"), "x")
        if os.name != "nt":
            assert_mode(self, self.ledger.path, 0o600)


class GateBuy(unittest.TestCase):
    def test_never_auto_completes(self):
        with tempfile.TemporaryDirectory() as d:
            g, _ = gate(d)
            self.assertFalse(g.before_action("Place order").allow)  # no way to ask
            self.assertFalse(g.before_action("Place order", confirm=lambda c: False).allow)
            self.assertEqual(g.ledger.entries(), [])

    def test_buy_records(self):
        with tempfile.TemporaryDirectory() as d:
            g, _ = gate(d)
            snap = rg.Snapshot.make("Lamp", "$40", "Tue 3pm")
            v = g.before_action("Place order", confirm=lambda c: True, snapshot=lambda: snap, reread=lambda: snap)
            self.assertTrue(v.allow)
            self.assertEqual(g.ledger.entries()[0]["amount"], "40.00")

    def test_buy_aborts_when_moved(self):
        with tempfile.TemporaryDirectory() as d:
            g, _ = gate(d)
            snap = rg.Snapshot.make("Lamp", "$40", "Tue 3pm")
            moved = rg.Snapshot.make("Lamp", "$50", "Tue 3pm")
            v = g.before_action("Buy now", confirm=lambda c: True, snapshot=lambda: snap, reread=lambda: moved)
            self.assertFalse(v.allow)
            self.assertIn("changed", v.reason)
            self.assertEqual(g.ledger.entries(), [])

    def test_dry_run_presses_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            g, clk = gate(d)
            self.assertTrue(g.before_action("Delete", dry=True).allow)
            self.assertEqual(clk.t, 0)


class Config(unittest.TestCase):
    def test_roundtrip_and_bad_input(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "risk_gate.json")
            p = rg.Policy.from_dict({"plan": "always", "per_order_cap": "50", "categories": {"money": {"countdown_s": 99}}})
            rg.save_policy(p, path)
            if os.name != "nt":
                assert_mode(self, path, 0o600)
            q = rg.load_policy(path)
            self.assertEqual((q.plan, q.per_order_cap, q.cat("money").countdown_s), ("always", Decimal("50.00"), 5.0))
            with open(path, "w") as f:
                f.write("{nope")
            self.assertEqual(rg.load_policy(path).plan, "risky")

    def test_card_summary(self):
        s = rg.card_summary(rg.commit_card(rg.Snapshot.make("Lamp", "40", "Tue")))
        self.assertIn("Total: 40.00", s)


if __name__ == "__main__":
    unittest.main()
