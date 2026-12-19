"""The bar's listening UI: qmllint on the QML that changed, and an offscreen render of the state chip."""
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
QML = ("shell/shell.qml", "shell/ListenChip.qml", "windows/bar.qml", "windows/ListenChip.qml")


def qmllint6():
    for c in (shutil.which("qmllint6"), "/usr/lib/qt6/bin/qmllint", shutil.which("qmllint")):
        if c and os.path.exists(c):
            r = subprocess.run([c, "--version"], capture_output=True, text=True)
            if "qmllint 6" in (r.stdout + r.stderr):
                return c
    return None


class Lint(unittest.TestCase):
    def test_qmllint_no_errors(self):
        """No syntax or type errors. (The big files carry older 'unqualified access' infos; the chip must be spotless.)"""
        c = qmllint6()
        if not c:
            self.skipTest("qmllint 6 not installed")
        for f in QML:
            r = subprocess.run([c, os.path.join(ROOT, f)], capture_output=True, text=True, timeout=90)
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 0, f"{f}\n{out}")
            self.assertNotIn("Error:", out, f)
            if f.endswith("ListenChip.qml"):
                self.assertEqual(out.strip(), "", f)

    def test_chip_copies_identical(self):
        a = open(os.path.join(ROOT, "shell/ListenChip.qml"), encoding="utf-8").read()
        b = open(os.path.join(ROOT, "windows/ListenChip.qml"), encoding="utf-8").read()
        self.assertEqual(a, b, "shell/ListenChip.qml and windows/ListenChip.qml must stay identical")


class Render(unittest.TestCase):
    @unittest.skipUnless(shutil.which("qml6"), "qml6 not installed")
    def test_chip_renders_each_state(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("PIL not installed")
        with tempfile.TemporaryDirectory() as out:
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
            r = subprocess.run(["qml6", os.path.join(ROOT, "tests/qml/chip_harness.qml"), out],
                               capture_output=True, text=True, timeout=90, env=env)
            self.assertNotIn("Error", r.stderr, r.stderr)
            lit = {}
            for name in ("listening", "hover", "muted", "peek", "enrolling", "onlyme", "strict", "call"):
                path = os.path.join(out, f"out_{name}.png")
                self.assertTrue(os.path.exists(path), f"no render for {name}: {r.stderr}")
                im = Image.open(path).convert("RGB")
                bg = im.getpixel((2, 2))
                lit[name] = sum(1 for px in im.getdata() if px != bg)
            self.assertLess(lit["listening"], 20, "an ordinary listening state must stay invisible")
            for name in ("hover", "muted", "peek", "enrolling", "onlyme", "strict", "call"):
                self.assertGreater(lit[name], 300, f"{name} chip did not draw")
            self.assertGreater(lit["onlyme"], lit["hover"], "'your voice only' should make the chip longer")


if __name__ == "__main__":
    unittest.main()
