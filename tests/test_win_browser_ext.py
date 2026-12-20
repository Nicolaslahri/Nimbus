import os, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import win_browser_ext as w


class T(unittest.TestCase):
    def test_installed_and_pick(self):
        with tempfile.TemporaryDirectory() as d:
            for sub, exe in ((r"Microsoft\Edge\Application", "msedge.exe"), (r"BraveSoftware\Brave-Browser\Application", "brave.exe")):
                p = os.path.join(d, sub); os.makedirs(p); open(os.path.join(p, exe), "w").close()
            bs = w.installed({"PROGRAMFILES": d}, reg=lambda *a: None)
            self.assertEqual([b["key"] for b in bs], ["edge", "brave"])
            self.assertEqual(w.pick(bs, "brave")["key"], "brave")
            self.assertEqual(w.pick(bs, None)["key"], "edge")
            self.assertEqual(w.pick(bs, "chrome")["key"], "edge")
            self.assertEqual(w.pick(bs, "edge")["page"], "edge://extensions")
            self.assertIsNone(w.pick([], None))

    def test_installed_app_paths_injected(self):
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "vivaldi.exe"); open(exe, "w").close()
            seen = []
            def reg(hive, path, name=""):
                seen.append(hive)
                return '"%s"' % exe if path.endswith("vivaldi.exe") and hive == "HKLM" else None
            bs = w.installed({}, reg=reg)
            self.assertEqual([b["key"] for b in bs], ["vivaldi"])
            self.assertEqual(bs[0]["exe"], exe)
            self.assertIn("HKCU", seen)
            self.assertEqual(w.pick(env={}, reg=reg)["key"], "vivaldi")

    def test_default_key_injected(self):
        self.assertEqual(w.default_key(lambda *a: "BraveHTML.xyz"), "brave")
        self.assertIsNone(w.default_key(lambda *a: None))

    def test_default_key_without_winreg(self):
        with mock.patch.dict(sys.modules, {"winreg": None}):
            self.assertIsNone(w.default_key())

    def test_hint(self):
        self.assertIn("left column", w.picker_hint({"key": "edge"}))
        self.assertIn("top right", w.picker_hint({"key": "chrome"}))

    def test_default_key_progid(self):
        fake = mock.MagicMock()
        with mock.patch.dict(sys.modules, {"winreg": fake}), mock.patch.object(w, "_reg_value", return_value="MSEdgeHTM"):
            self.assertEqual(w.default_key(), "edge")


if __name__ == "__main__":
    unittest.main()
