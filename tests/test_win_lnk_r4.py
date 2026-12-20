"""winfix-r4:lnk  Start-up shortcut through IShellLinkW (UTF-16), verified on read-back. COM is mocked."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "windows"))
import win_bar_support as sup  # noqa: E402


class FakeCom:
    """Stores what write() got, like a Unicode-clean shell would; `mangle` models the old ANSI WScript.Shell."""

    def __init__(self, mangle=None, fail_write=None, fail_read=None, drop_file=False):
        self.mangle, self.fail_write, self.fail_read, self.drop_file = mangle, fail_write, fail_read, drop_file
        self.saved = None
        self.writes = []

    def write(self, lnk, target, args, workdir, icon, description=""):
        self.writes.append((lnk, target, args, workdir, icon, description))
        if self.fail_write:
            raise self.fail_write
        if not self.drop_file:
            Path(lnk).write_bytes(b"lnk")
        self.saved = (target, args, workdir)

    def read(self, lnk):
        if self.fail_read:
            raise self.fail_read
        t = self.saved
        return tuple(self.mangle(x) for x in t) if self.mangle else t


def ansi(s):   # what WScript.Shell did: unmappable -> "?", U+201B -> "'"
    return s.replace("\u201b", "'").encode("cp1252", "replace").decode("cp1252")


class Lnk(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.env = {"APPDATA": self.d.name}
        self.bar = Path(self.d.name) / "Nimbus \U0001f600 O\u201bB" / "windows" / "bar.py"
        self.bar.parent.mkdir(parents=True)
        self.py = str(Path(self.d.name) / "python.exe")

    def go(self, com, on=True):
        return sup.set_autostart(on, self.bar, ["--no-voice"], self.py, None, self.env, com)

    def test_emoji_and_u201b_round_trip_exactly(self):
        com = FakeCom()
        self.assertTrue(self.go(com))
        lnk, target, args, workdir, icon, desc = com.writes[0]
        self.assertIn("\U0001f600", args)
        self.assertIn("\u201b", workdir)
        self.assertEqual(args, '"%s" --no-voice' % self.bar)
        self.assertTrue(sup.autostart_enabled(self.env))

    def test_emoji_in_appdata_saves(self):
        env = {"APPDATA": os.path.join(self.d.name, "\U0001f600 Roaming")}
        com = FakeCom()
        self.assertTrue(sup.set_autostart(True, self.bar, [], self.py, None, env, com))
        self.assertTrue(sup.startup_lnk(env).exists())
        self.assertIn("\U0001f600", com.writes[0][0])

    def test_ansi_mangled_arguments_fail_and_remove_file(self):
        self.assertFalse(self.go(FakeCom(mangle=ansi)))
        self.assertFalse(sup.autostart_enabled(self.env))

    def test_only_arguments_wrong_fails(self):
        com = FakeCom()
        orig = com.read
        com.read = lambda p: (lambda t: (t[0], t[1].replace("\U0001f600", "?"), t[2]))(orig(p))
        self.assertFalse(self.go(com))
        self.assertFalse(sup.autostart_enabled(self.env))

    def test_only_working_dir_wrong_fails(self):
        com = FakeCom()
        orig = com.read
        com.read = lambda p: (lambda t: (t[0], t[1], t[2].replace("\u201b", "'")))(orig(p))
        self.assertFalse(self.go(com))
        self.assertFalse(sup.autostart_enabled(self.env))

    def test_target_case_and_slash_differences_are_fine(self):
        com = FakeCom()
        orig = com.read
        com.read = lambda p: (lambda t: (t[0].upper(), t[1], t[2]))(orig(p))
        self.assertTrue(self.go(com))

    def test_com_failures_are_honest(self):
        for kw in ({"fail_write": OSError("Save failed (HRESULT 0x80070003)")}, {"fail_read": OSError("Load failed")}):
            self.assertFalse(self.go(FakeCom(**kw)), kw)
            self.assertFalse(sup.autostart_enabled(self.env), kw)

    def test_save_that_leaves_no_file_is_a_failure(self):
        self.assertFalse(self.go(FakeCom(drop_file=True)))

    def test_backend_missing_fails_without_raising(self):
        with mock.patch.object(sup, "_backend", side_effect=OSError("no COM")):
            self.assertFalse(self.go(None))

    def test_off_removes(self):
        self.assertTrue(self.go(FakeCom()))
        self.assertFalse(self.go(None, on=False))
        self.assertFalse(sup.autostart_enabled(self.env))

    @unittest.skipUnless(os.name == "nt", "real COM needs Windows (or Wine)")
    def test_real_com_round_trip(self):
        com = sup.ComShellLink()
        lnk = os.path.join(self.d.name, "x \U0001f600.lnk")
        com.write(lnk, r"C:\Windows\notepad.exe", '"C:\\a \U0001f600\\b.py" \u201bq', "C:\\O\u201bB", None, "d")
        self.assertEqual(com.read(lnk), (r"C:\Windows\notepad.exe", '"C:\\a \U0001f600\\b.py" \u201bq', "C:\\O\u201bB"))


if __name__ == "__main__":
    unittest.main()
