"""UsagePage wired to the daemon: the "usage" summary binds as-is, budgets and refresh become commands, and the
daemon's alert sentence becomes the page's {level, kind, text}.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_settings_wiring_usage
"""
import tempfile
import unittest
from pathlib import Path

from tests.wiring_scene import HAVE_QT, WiredPage

PROPS = 'property var usage: null; property var usageAlert: null'
SUMMARY = {"today": {"tokens": 1200, "cost": 1.5, "calls": 3, "unpriced": 0}, "month": {"tokens": 90000, "cost": 12.25, "calls": 40, "unpriced": 0},
           "providers": [{"name": "anthropic", "tokens": 90000, "cost": 12.25, "calls": 40, "unpriced": 0}], "days": [],
           "budget": {"daily": 2.0, "monthly": 20.0}, "label": "$1.50"}


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class Wiring(unittest.TestCase):
    def scene(self):
        return WiredPage("UsagePage", "usage.js", PROPS)

    def test_attach_requests_usage_and_shows_loading_until_it_lands(self):
        s = self.scene()
        self.assertEqual(s.sent(), [{"cmd": "usage"}])
        self.assertTrue(s.get("loading"))
        s.set("usage", SUMMARY)
        self.assertFalse(s.get("loading"))

    def test_summary_binds_as_the_daemon_sends_it(self):
        s = self.scene()
        s.set("usage", SUMMARY)
        self.assertEqual(s.get("todayCost"), 1.5)
        self.assertEqual(s.get("monthCost"), 12.25)
        self.assertEqual(s.get("limitDay"), 2.0)
        self.assertEqual(s.get("limitMonth"), 20.0)
        self.assertEqual([m["name"] for m in s.get("models")], ["anthropic"])
        self.assertTrue(s.get("hasUsage"))

    def test_budget_and_refresh_become_commands(self):
        s = self.scene()
        s.fire("usageBudget", {"daily": 5})
        s.fire("usageBudget", {"monthly": 0})
        s.fire("usageBudget", {"daily": 3.5, "monthly": 40})
        s.fire("usageBudget", {"daily": -4})        # clamped: 0 turns the limit off
        s.fire("usageBudget", {})                    # nothing to say: nothing sent
        s.fire("refresh")
        self.assertEqual(s.sent()[1:], [{"cmd": "usage_budget", "daily": 5}, {"cmd": "usage_budget", "monthly": 0},
                                        {"cmd": "usage_budget", "daily": 3.5, "monthly": 40}, {"cmd": "usage_budget", "daily": 0},
                                        {"cmd": "usage"}])

    def test_alert_sentence_becomes_level_and_kind(self):
        s = self.scene()
        s.set("usageAlert", "Nimbus usage: monthly spend $16.00 is at 80% of the $20.00 budget")
        self.assertEqual((s.get("alert")["level"], s.get("alert")["kind"]), (80, "monthly"))
        s.set("usageAlert", "Nimbus usage: daily spend $2.10 is over the $2.00 budget")
        self.assertEqual((s.get("alert")["level"], s.get("alert")["kind"]), (100, "daily"))
        self.assertIn("over the $2.00", s.get("alert")["text"])

    def test_dismiss_clears_the_error(self):
        s = self.scene()
        s.page.setProperty("error", "Enter an amount")
        s.fire("dismissError")
        self.assertEqual(s.get("error"), "")


if __name__ == "__main__":
    unittest.main()
