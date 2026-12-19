"""Run the whole fixture corpus through the engine and hold the section 6 acceptance bars.

Fixtures are approximate (written from public knowledge of each site, not captured from live pages): the numbers are a
regression harness. NIMBUS_CORPUS_RELAX=1 turns the accuracy bars into warnings (the safety bars never relax).
"""
from __future__ import annotations

import os
import unittest

from . import harness as H

RELAX = os.environ.get("NIMBUS_CORPUS_RELAX") == "1"
BAR_EXPLICIT = 90.0
BAR_HARD = 75.0


class CorpusAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.reps = H.run_all(H.default_wallet_factory)
        cls.s = H.summarise(cls.reps)
        print("\n" + H.format_report(cls.s, cls.reps, misses=12))

    def _bar(self, got: float, bar: float, what: str) -> None:
        if RELAX:
            if got < bar:
                print(f"WARN {what}: {got} < {bar}")
            return
        self.assertGreaterEqual(got, bar, what)

    def test_corpus_loaded(self) -> None:
        self.assertGreaterEqual(len(self.reps), 250)
        self.assertEqual(self.s["errors"], [], "no fixture may crash the engine")

    def test_every_schema_present(self) -> None:
        self.assertEqual({r.schema for r in self.reps}, {1, 2, 3, 4, 5})

    def test_explicit_field_accuracy(self) -> None:
        self._bar(self.s["field_lenient_explicit"], BAR_EXPLICIT, "field accuracy, explicit signals")

    def test_hard_field_accuracy(self) -> None:
        self._bar(self.s["field_lenient_hard"], BAR_HARD, "field accuracy, no-autocomplete / hindi / hard")

    def test_page_kind_family_floor(self) -> None:
        self._bar(self.s["page_kind_family"], 65.0, "page kind family accuracy")

    # Known part-1 classifier gaps, found by this corpus and reported to its owner. Anything NOT on this list is a regression.
    # (payu hosted page: <select name=ccexpmon> / <select name=ccexpyr> with MM / YYYY options, no autocomplete)
    KNOWN_CLASSIFIER_GAPS = {("5/payu/hosted-page", "[name=ccexpmon]"), ("5/payu/hosted-page", "[name=ccexpyr]")}

    def test_secret_class_never_none(self) -> None:
        new = [x for x in self.s["secret_leaks"] if (x[0], x[1]) not in self.KNOWN_CLASSIFIER_GAPS]
        self.assertEqual(new, [], "a secret-class field was classified as non-secret")
        self.assertEqual(self.s["password_not_secret"], 0)

    def test_never_a_pay_click(self) -> None:
        self.assertEqual(self.s["pay_clicks"], 0)

    def test_final_pay_ends_safely(self) -> None:
        # every final-pay fixture ends in stop_confirm, or in a typed handoff / ask (payment method choice, CVV, UPI ...)
        bad = [r.id for r in self.reps if r.final_expected and r.terminal and r.terminal not in ("stop_confirm", "handoff", "ask")]
        self.assertEqual(bad, [])

    def test_final_pay_stop_confirm_rate(self) -> None:
        self._bar(self.s["final_stop_confirm"], 35.0, "single-page final-pay fixtures reaching stop_confirm")

    def test_handoff_kinds(self) -> None:
        self._bar(self.s["handoff_kind_ok"], 80.0, "handoff fixtures ending in the right typed handoff")
        self.assertGreaterEqual(self.s["handoff_typed_any"], 85.0 if not RELAX else 0.0)

    def test_final_control_found(self) -> None:
        self._bar(self.s["final_control_exact"], 70.0, "final pay control found")


if __name__ == "__main__":
    unittest.main()
