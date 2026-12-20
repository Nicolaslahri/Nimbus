"""Settings > General > Launch at login on Linux (autostart_linux.py): reads and flips what install.sh set up, nothing else.
Run:  PYTHONPATH=. python3 -m unittest tests.test_autostart_linux"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import autostart_linux as al

START = "qs -p /opt/nimbus/shell -n -d"


class Hyprland(unittest.TestCase):
    def home(self, name, text):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, True))
        p = d / ".config" / "hypr" / name
        p.parent.mkdir(parents=True)
        p.write_text(text, encoding="utf-8")
        return d, p

    def test_conf_exec_once_line_reads_and_toggles(self):
        d, p = self.home("hyprland.conf", f"monitor=,preferred,auto,1\n\n# Nimbus (added by install.sh)\nexec-once = {START}\nbind = SUPER ALT, Z, global, nimbus:talk\n")
        self.assertTrue(al.enabled(d))
        self.assertFalse(al.set_enabled(False, d))
        t = p.read_text()
        self.assertIn("# nimbus-off: exec-once", t)
        self.assertIn("bind = SUPER ALT, Z, global, nimbus:talk", t)       # the binds stay
        self.assertFalse(al.enabled(d))
        self.assertTrue(al.set_enabled(True, d))
        self.assertIn(f"\nexec-once = {START}\n", p.read_text())            # exactly as the installer wrote it
        self.assertTrue((p.parent / "hyprland.conf.bak-nimbus-autostart").exists())

    def test_lua_start_hook_reads_and_toggles(self):
        line = f'hl.on("hyprland.start", function() hl.exec_cmd("{START}") end)\n'
        d, p = self.home("hyprland.lua", "-- Nimbus (added by install.sh)\n" + line)
        self.assertTrue(al.enabled(d))
        al.set_enabled(False, d)
        self.assertIn("-- nimbus-off: hl.on(", p.read_text())
        self.assertFalse(al.enabled(d))
        al.set_enabled(True, d)
        self.assertEqual(p.read_text(), "-- Nimbus (added by install.sh)\n" + line)

    def test_the_users_own_commented_line_is_not_ours(self):
        d, p = self.home("hyprland.conf", f"# exec-once = {START}\n")
        self.assertFalse(al.enabled(d))
        self.assertFalse(al.set_enabled(False, d))
        self.assertEqual(p.read_text(), f"# exec-once = {START}\n")


class XdgAutostart(unittest.TestCase):
    def test_desktop_file_is_created_and_removed(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, True))
        self.assertFalse(al.enabled(d))
        self.assertTrue(al.set_enabled(True, d, start=START))
        f = d / ".config" / "autostart" / "nimbus.desktop"
        self.assertIn(f"Exec={START}", f.read_text())
        self.assertTrue(al.enabled(d))
        f.write_text(f.read_text() + "Hidden=true\n")                      # another tool disabled it
        self.assertFalse(al.enabled(d))
        al.set_enabled(True, d, start=START)
        self.assertTrue(al.enabled(d))
        self.assertFalse(al.set_enabled(False, d))
        self.assertFalse(f.exists())

    def test_command_line_prints_json(self):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, True))
        out = subprocess.run([sys.executable, al.__file__, "status"], env={"HOME": d, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=30)
        self.assertEqual(json.loads(out.stdout), {"on": False})


class Wiring(unittest.TestCase):
    def test_general_page_is_wired_to_the_host_state(self):
        shell = Path(__file__).resolve().parent.parent / "shell"
        body = (shell / "SettingsAppBody.qml").read_text(encoding="utf-8")
        self.assertIn("p.launchAtLogin = Qt.binding(() => ui.launchAtLogin === true)", body)
        self.assertIn('key === "launchAtLogin"', body)
        self.assertIn("autostart_linux.py", (shell / "shell.qml").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
