"""Runs tests/qml/cardstack.qml (CardStack: orb-only visibility, hit list, anchoring) through PySide6's QtQuickTest, offscreen."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
try:
    import PySide6.QtQuickTest  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False

RUNNER = """
import sys
from PySide6.QtQuickTest import QUICK_TEST_MAIN
sys.exit(QUICK_TEST_MAIN("cards", ["x", "-input", sys.argv[1], "-import", sys.argv[2]], sys.argv[3]))
"""


@unittest.skipUnless(HAVE, "PySide6.QtQuickTest not installed")
class CardStackQml(unittest.TestCase):
    def test_card_stack(self):
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": "software"}
        r = subprocess.run([sys.executable, "-I", "-c", RUNNER, str(HERE / "qml" / "cardstack.qml"),
                            str(HERE / "qml" / "stub"), str(HERE / "qml")],
                           env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-2500:] + r.stderr[-1200:])
        self.assertIn("0 failed", r.stdout)


if __name__ == "__main__":
    unittest.main()
