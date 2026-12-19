"""The Windows branches, run with a faked platform (see winmock.py). Real Windows behaviour is tested by CI only."""
import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # winfix-r2: works as `python -m unittest tests.test_windows_paths` too
import winmock  # noqa: E402


class WindowsBranches(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cm = winmock.as_windows()
        cls.home = cls._cm.__enter__()
        import desktop, quick, nimbusd, memory  # noqa: E401
        cls.desktop, cls.quick, cls.nimbusd, cls.memory = desktop, quick, nimbusd, memory

    @classmethod
    def tearDownClass(cls):
        cls._cm.__exit__(None, None, None)

    def test_modules_take_the_windows_branch(self):
        for m in (self.desktop, self.quick, self.nimbusd):
            self.assertTrue(m.WIN, m.__name__)

    def test_config_and_state_live_under_appdata(self):
        self.assertEqual(self.quick.CONFIG_DIR, os.path.join(self.home, "AppData", "Roaming", "nimbus"))
        self.assertTrue(self.quick.STATE.startswith(os.path.join(self.home, "AppData", "Local")))
        self.assertIn("Local", self.nimbusd.LOG)
        self.assertNotIn(".cache", self.nimbusd.LOG)

    def test_tf_uses_windows_no_zero_padding(self):
        self.assertEqual(self.quick.tf("%-d %-I:%M"), "%#d %#I:%M")

    def test_open_command_keeps_xdg_shape_for_urls(self):
        # nimbusd sniffs this exact shape to route links through the browser; _win_exec turns it into startfile
        self.assertEqual(self.desktop.open_command("example.com"), "xdg-open 'https://example.com'")

    def test_hypr_shim_answers_without_hyprctl(self):
        win = {"address": "1", "class": "Notepad", "title": "t", "at": [0, 0], "size": [10, 10],
               "workspace": "1", "recent": 0}
        with mock.patch.object(self.desktop, "list_windows", return_value=[win]):
            clients = self.desktop.hypr("clients")
        self.assertEqual(clients[0]["class"], "Notepad")

    def test_claude_cmd_shim_runs_its_node_script_directly(self):
        """cmd.exe mangles our quoted arguments, so an npm claude.cmd must be replaced by node + cli.js."""
        pkg = os.path.join(self.home, "npm", "node_modules", "@anthropic-ai", "claude-code")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "cli.js"), "w") as f:
            f.write("")
        shim = os.path.join(self.home, "npm", "claude.cmd")
        with mock.patch.object(self.nimbusd.shutil, "which", side_effect=lambda n, *a, **k: shim if n == "claude" else "node"):
            cmd = self.nimbusd.claude_command()
        self.assertEqual(cmd, ["node", os.path.join(pkg, "cli.js")])

    def test_claude_exe_is_used_as_is(self):
        exe = os.path.join(self.home, "claude.exe")
        with mock.patch.object(self.nimbusd.shutil, "which", return_value=exe):
            self.assertEqual(self.nimbusd.claude_command(), [exe])

    def test_quick_commands_parse_on_windows(self):
        self.assertIsNotNone(self.quick.match("what is 12*7"))
        self.assertIsNotNone(self.quick.match("set a 5 minute timer for tea"))

    def test_fast_path_does_not_spawn_linux_tools(self):
        """Parsing a phrase must not launch hyprctl/dbus-send/pactl on Windows (they do not exist there)."""
        with mock.patch("subprocess.run", side_effect=AssertionError("subprocess.run")), \
             mock.patch("subprocess.Popen", side_effect=AssertionError("Popen")):
            self.quick.match("what time is it")


class RestoresLinux(unittest.TestCase):
    def test_platform_restored_after_context(self):
        before = sys.platform
        with winmock.as_windows():
            self.assertEqual(sys.platform, "win32")
        self.assertEqual(sys.platform, before)
        import quick
        self.assertEqual(quick.WIN, before.startswith("win"))


class NoPosixOnlyApisAtImport(unittest.TestCase):
    """Importing the daemon's modules on Windows must not touch fcntl, os.getuid or other POSIX-only names."""

    def test_posix_only_names_not_used_at_module_level(self):
        import ast
        bad = {"fcntl", "pwd", "grp", "termios"}
        for fn in ("nimbusd.py", "quick.py", "desktop.py", "winsys.py", "memory.py", "integrations.py", "updater.py"):
            with open(os.path.join(winmock.ROOT, fn), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for node in tree.body:  # top level only: function-level imports are guarded by WIN checks
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module.split(".")[0]]
                self.assertFalse(bad & set(names), f"{fn} imports {bad & set(names)} at module level")


class StrftimeNoDash(unittest.TestCase):
    def test_integrations_when_formats_on_windows(self):
        import datetime as dt
        with winmock.as_windows():
            import integrations
            self.assertEqual(integrations._tf("%a %-d %-I"), "%a %#d %#I")
        import integrations
        self.assertEqual(integrations._tf("%-d"), "%-d" if not sys.platform.startswith("win") else "%#d")

    def test_no_raw_dash_strftime_outside_tf(self):
        """%-d / %-I raise ValueError on Windows. Every use has to go through quick.tf()."""
        import re
        pat = re.compile(r"strftime\(\s*[\"'][^\"']*%-")
        for fn in ("nimbusd.py", "quick.py", "desktop.py", "winsys.py", "memory.py", "integrations.py", "updater.py"):
            with open(os.path.join(winmock.ROOT, fn), encoding="utf-8") as f:
                lines = f.readlines()
            for i, line in enumerate(lines, 1):
                if pat.search(line):
                    self.fail(f"{fn}:{i} uses a raw %- strftime format: wrap it in quick.tf()")


if __name__ == "__main__":
    unittest.main()
