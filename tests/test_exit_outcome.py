"""Every exit event a run can end with carries outcome and verified, like Task.finish sends (log 12-21 run be3c8cf5)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = re.compile(r'\b(?:emit|feed)\("exit",\s*\{[^\n]*')


class ExitCarriesOutcome(unittest.TestCase):
    def test_no_raw_exit_emit_without_outcome(self):
        bad = []
        for f in ROOT.rglob("*.py"):
            if "tests" in f.relative_to(ROOT).parts or ".git" in f.parts:
                continue
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                if RAW.search(line) and '"outcome"' not in line:
                    bad.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()}")
        self.assertEqual(bad, [])

    def test_vision_answer_exit(self):
        text = (ROOT / "vision_answer.py").read_text(encoding="utf-8")
        self.assertRegex(text, r'emit\("exit", \{"outcome": "done", "verified": None, "ok": True')


if __name__ == "__main__":
    unittest.main()
