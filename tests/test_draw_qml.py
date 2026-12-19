"""Runs tests/qml/draw_hits.qml (hit geometry + click mask) through PySide6's QtQuickTest, offscreen, Quickshell stubbed."""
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
sys.exit(QUICK_TEST_MAIN("draw", ["x", "-input", sys.argv[1], "-import", sys.argv[2]], sys.argv[3]))
"""


@unittest.skipUnless(HAVE, "PySide6.QtQuickTest not installed")
class DrawQml(unittest.TestCase):
    def test_hit_geometry_and_mask(self):
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
        r = subprocess.run([sys.executable, "-I", "-c", RUNNER, str(HERE / "qml" / "draw_hits.qml"),
                            str(HERE / "qml" / "stub"), str(HERE / "qml")],
                           env=env, capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stdout[-1500:] + r.stderr[-800:])
        self.assertIn("0 failed", r.stdout)


if __name__ == "__main__":
    unittest.main()
