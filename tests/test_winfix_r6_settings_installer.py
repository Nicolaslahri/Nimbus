"""winfix-r6: settings saves merge, and the installer scripts stamp the branch, detach the bar, clean qml-phone."""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import win_settings  # noqa: E402


class SettingsMerge(unittest.TestCase):
    def setUp(self):
        self.p = Path(tempfile.mkdtemp()) / "d" / "settings.json"

    def read(self):
        return json.loads(self.p.read_text(encoding="utf-8"))

    def test_unknown_keys_survive_a_save(self):
        self.p.parent.mkdir(parents=True)
        self.p.write_text(json.dumps({"v": 1, "mode": "drive", "driveConsent": True, "model": "a"}), encoding="utf-8")
        self.assertTrue(win_settings.save_settings(self.p, json.dumps({"v": 2, "model": "b"})))
        self.assertEqual(self.read(), {"v": 2, "model": "b", "mode": "drive", "driveConsent": True})

    def test_creates_file_and_dirs(self):
        self.assertTrue(win_settings.save_settings(self.p, '{"v": 2}'))
        self.assertEqual(self.read(), {"v": 2})
        self.assertFalse(self.p.with_name("settings.json.tmp").exists())

    def test_nested_objects_merge(self):
        self.p.parent.mkdir(parents=True)
        self.p.write_text('{"a": {"x": 1, "y": 2}}', encoding="utf-8")
        win_settings.save_settings(self.p, '{"a": {"y": 3}}')
        self.assertEqual(self.read(), {"a": {"x": 1, "y": 3}})

    def test_bad_input_changes_nothing(self):
        self.p.parent.mkdir(parents=True)
        self.p.write_text('{"mode": "drive"}', encoding="utf-8")
        for bad in ("", "nope", "[1]", "3"):
            self.assertFalse(win_settings.save_settings(self.p, bad))
        self.assertEqual(self.read(), {"mode": "drive"})

    def test_corrupt_file_is_kept_aside(self):
        self.p.parent.mkdir(parents=True)
        self.p.write_text("{broken", encoding="utf-8")
        self.assertTrue(win_settings.save_settings(self.p, '{"v": 2}'))
        self.assertEqual(self.read(), {"v": 2})
        self.assertEqual(self.p.with_name("settings.json.bad").read_text(encoding="utf-8"), "{broken")

    def test_bar_uses_it(self):
        src = (ROOT / "windows" / "bar.py").read_text(encoding="utf-8")
        body = src.split("def saveSettings", 1)[1].split("@Slot", 1)[0]
        self.assertIn("win_settings.save_settings", body)
        self.assertNotIn("write_text(text", body)


class InstallerScripts(unittest.TestCase):
    def setUp(self):
        self.iss = (ROOT / "windows" / "nimbus.iss").read_text(encoding="utf-8")
        self.inst = (ROOT / "windows" / "install.ps1").read_text(encoding="utf-8")
        self.build = (ROOT / "windows" / "build-setup.ps1").read_text(encoding="utf-8")
        self.get = (ROOT / "windows" / "get.ps1").read_text(encoding="utf-8")

    def test_branch_is_stamped_everywhere(self):
        self.assertIn("{#NimbusBranch}", self.iss)
        self.assertIn(".branch", self.iss.split("[Files]")[1].split("[Tasks]")[0])   # never shipped from the build tree
        self.assertIn("/DNimbusBranch=$Branch", self.build)
        self.assertIn("'.branch'", self.get)

    def test_uninstall_removes_phone_qml_but_not_settings(self):
        self.assertIn('{localappdata}\\nimbus\\qml-phone', self.iss)
        self.assertIn("'qml-phone'", self.inst)
        self.assertNotIn('Name: "{localappdata}\\nimbus\\settings.json"', self.iss)

    def test_bar_launch_is_detached(self):
        launch = self.inst.split("if ($Launch -and -not $DryRun) {", 1)[1].split("# ----", 1)[0]
        self.assertIn("Win32_Process", launch)
        self.assertNotIn("-Wait", launch)
        self.assertTrue(re.search(r"catch\s*\{[^}]*Start-Process", launch, re.S))   # fallback is still there


if __name__ == "__main__":
    unittest.main()
