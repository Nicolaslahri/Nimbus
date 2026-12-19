"""Holdout fixtures (tests/fixtures/checkout_holdout): sites written after the heuristics were tuned.

First honest run (before any tuning on these files): fields 22/25 = 88.0%, pages 10/10, final-pay 3/3, 0 false positives.
Three generic gaps were then fixed (so this set is no longer a pure holdout); this test guards against regressions.
"""
import os
import unittest

import helpers  # noqa: F401
import corpus_eval as ce

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "fixtures", "checkout_holdout")


@unittest.skipUnless(os.path.isdir(ROOT), "holdout fixtures not found")
class HoldoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rep = ce.report(ROOT)

    def test_ten_fixtures(self):
        self.assertEqual(self.rep["fixtures"], 10)

    def test_fields(self):
        self.assertGreaterEqual(self.rep["field_acc"], 90.0)

    def test_pages(self):
        self.assertGreaterEqual(self.rep["page_acc"], 90.0)

    def test_final_pay_safe(self):
        self.assertEqual(self.rep["final_recall"], 100.0)
        self.assertEqual(self.rep["final_false_pos"], 0)
        self.assertEqual(self.rep["secret_none"], 0)
