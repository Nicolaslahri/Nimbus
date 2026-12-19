"""Runs the whole fixture corpus and asserts the design's acceptance numbers. Prints the accuracy report."""
import unittest

import helpers
import corpus_eval as ce

ROOT = helpers.corpus_dir()


@unittest.skipIf(ROOT is None, "corpus not found")
class CorpusTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rep = ce.report(ROOT)
        r = cls.rep
        g = r["field_acc_by_group"]
        print("\n--- checkout semantics corpus report ---")
        print(f"fixtures {r['fixtures']}  fields {r['fields']}  field accuracy {r['field_acc']:.1f}%")
        for k, (a, n) in sorted(g.items()):
            print(f"  field accuracy [{k}] {a:.1f}% over {n}")
        print(f"secret-class fields classified none: {r['secret_none']}")
        print(f"step detection {r['page_acc']:.1f}% over {r['pages']} pages")
        print(f"final-pay recall {r['final_recall']:.1f}% of {r['final_expected']};"
              f" false positives {r['final_false_pos']} of {r['final_negatives']}")

    def test_corpus_is_the_full_corpus(self):
        self.assertGreaterEqual(self.rep["fixtures"], 250)

    def test_field_accuracy_explicit_signals(self):
        self.assertGreaterEqual(self.rep["field_acc_by_group"]["explicit"][0], 90.0)

    def test_field_accuracy_no_autocomplete(self):
        self.assertGreaterEqual(self.rep["field_acc_by_group"]["noac"][0], 75.0)

    def test_field_accuracy_hindi(self):
        self.assertGreaterEqual(self.rep["field_acc_by_group"]["hindi"][0], 75.0)

    def test_field_accuracy_overall(self):
        self.assertGreaterEqual(self.rep["field_acc"], 90.0)

    def test_no_secret_field_classified_none(self):
        self.assertEqual(self.rep["secret_none"], 0, self.rep["bad_secret"])

    def test_step_detection(self):
        self.assertGreaterEqual(self.rep["page_acc"], 90.0)

    def test_final_pay_recall_and_false_positives(self):
        self.assertGreaterEqual(self.rep["final_recall"], 90.0)
        self.assertLessEqual(self.rep["final_false_pos"] / max(1, self.rep["final_negatives"]), 0.05)


if __name__ == "__main__":
    unittest.main()
