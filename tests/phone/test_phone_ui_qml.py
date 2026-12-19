"""Runs tests/phone/qml/tst_phone_ui.qml (pairing card, Phone access card, screen banner) through PySide6's
QtQuickTest, offscreen: nothing opens a real window and nothing touches the network."""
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
sys.exit(QUICK_TEST_MAIN("phoneui", ["x", "-input", sys.argv[1]], sys.argv[2]))
"""


@unittest.skipUnless(HAVE, "PySide6.QtQuickTest not installed")
class PhoneUiQml(unittest.TestCase):
    def test_components(self):
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
        r = subprocess.run([sys.executable, "-I", "-c", RUNNER, str(HERE / "qml" / "tst_phone_ui.qml"), str(HERE / "qml")],
                           env=env, capture_output=True, text=True, timeout=240)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])
        self.assertIn("0 failed", r.stdout)


if __name__ == "__main__":
    unittest.main()
