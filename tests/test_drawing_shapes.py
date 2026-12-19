"""Runs tests/qml/draw_shapes.qml (offscreen) so the stroke shapes are part of the normal suite."""
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# /usr/bin/qmltestrunner is a launcher that exits silently on some installs; the Qt6 binary behind it works
RUNNER = next((p for p in ("/usr/lib/qt6/bin/qmltestrunner",) if os.path.exists(p)), None) or shutil.which("qmltestrunner")


@unittest.skipUnless(RUNNER, "qmltestrunner not installed")
class StrokeShapes(unittest.TestCase):
    def test_qml_suite(self):
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
        r = subprocess.run([RUNNER, "-input", str(ROOT / "tests" / "qml" / "draw_shapes.qml"), "-o", "-,txt"],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        out = r.stdout + r.stderr
        self.assertIn("0 failed", out, out[-1500:])
        self.assertEqual(r.returncode, 0, out[-1500:])


if __name__ == "__main__":
    unittest.main()
