"""open_command builds a line that hypr_exec hands to sh (Linux) or cmd.exe (Windows). Text that came from a web
page, an email or a mis-heard sentence must never be able to end the quoting and add a command of its own."""
import os
import re
import shlex
import subprocess
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import desktop  # noqa: E402

EVIL = [
    "https://example.com/'; touch PWNED; echo '",
    "https://example.com/a' && touch PWNED && echo 'b",
    "example.com/x'$(touch PWNED)'",
    "/tmp/a'; touch PWNED; echo '",
    "~/a'; touch PWNED; echo '",
]


class LinuxLine(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(desktop, "WIN", False)
        p.start()
        self.addCleanup(p.stop)

    def test_quotes_cannot_break_out(self):
        for target in EVIL:
            with self.subTest(target=target), tempfile.TemporaryDirectory() as d:
                try:
                    cmd = desktop.open_command(target)
                except ValueError:
                    continue  # refusing it is also safe
                words = shlex.split(cmd)  # what sh sees
                self.assertEqual((words[0], len(words)), ("xdg-open", 2), words)
                # run the line for real, with xdg-open swapped for a stub that only prints
                out = subprocess.run(["sh", "-c", cmd.replace("xdg-open", "printf '%s\\n' ARGS", 1)],
                                     capture_output=True, text=True, cwd=d)
                self.assertFalse(os.path.exists(os.path.join(d, "PWNED")), cmd)
                self.assertIn("ARGS", out.stdout)

    def test_shape_callers_parse_is_kept(self):
        self.assertEqual(desktop.open_command("https://a.com/x y"), "xdg-open 'https://a.com/x%20y'")
        self.assertEqual(desktop.open_command("example.com"), "xdg-open 'https://example.com'")
        m = re.search(r"'(.+)'", desktop.open_command("https://a.com/it's"))
        self.assertEqual(m.group(1), "https://a.com/it%27s")

    def test_control_characters_refused(self):
        for bad in ("https://a.com/\nrm -rf x", "/tmp/a\x00b", "https://a.com/\rx"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                desktop.open_command(bad)


class WindowsLine(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(desktop, "WIN", True)
        p.start()
        self.addCleanup(p.stop)

    def test_cmd_syntax_refused(self):
        for target in ('x" & calc & "y:', 'a:" | del x | "', "foo%PATH%:", "a^&b:", 'q"&calc&"z'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                desktop._win_open_command(target)

    def test_normal_targets_still_work(self):
        self.assertEqual(desktop._win_open_command("settings"), 'start "" "ms-settings:"')
        self.assertTrue(desktop._win_open_command("https://a.com/it's").startswith("xdg-open 'https://a.com/it%27s"))
        self.assertEqual(desktop._win_open_command("spotify"), 'start "" "spotify:"')


if __name__ == "__main__":
    unittest.main()
