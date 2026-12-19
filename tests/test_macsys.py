import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os, sys, unittest
from unittest import mock
import macsys


class MacSys(unittest.TestCase):
    def test_quote(self):
        self.assertEqual(macsys.applescript_quote('a"b\\c'), '"a\\"b\\\\c"')

    def test_open_argv(self):
        self.assertEqual(macsys.open_argv("example.com"), ["open", "https://example.com"])
        self.assertEqual(macsys.open_argv("Downloads folder")[1], os.path.join(macsys.HOME, "Downloads"))
        self.assertEqual(macsys.open_argv("chrome"), ["open", "-a", "Google Chrome"])
        self.assertEqual(macsys.open_argv("/tmp/x"), ["open", "/tmp/x"])
        with self.assertRaises(ValueError):
            macsys.open_argv("-a evil\n")
        self.assertIn("'", macsys.open_command("my app"))  # shell-quoted

    def test_parse_windows(self):
        raw = "12\tSafari\tHome\t0\t25\t800\t600\ttrue\n12\tSafari\tTwo\t5\t5\t100\t100\ttrue\nbad\n13\tMail\tInbox\t1\t2\t3\t4\tfalse\n"
        w = macsys.parse_windows(raw)
        self.assertEqual([x["address"] for x in w], ["12:0", "12:1", "13:0"])
        self.assertEqual(w[0]["recent"], 0)
        self.assertGreater(w[1]["recent"], 0)
        self.assertEqual(w[0]["size"], [800, 600])

    def test_list_windows_without_permission(self):
        with mock.patch.object(macsys, "osa", side_effect=RuntimeError("not allowed")):
            self.assertEqual(macsys.list_windows(), [])

    def test_focus_rejects_bad_address(self):
        with self.assertRaises(ValueError):
            macsys.focus_window("1; do shell script")

    def test_media_gap(self):
        with self.assertRaises(macsys.Unsupported):
            macsys.media_key("next")

    def test_desktop_routes_on_darwin(self):
        import desktop
        with mock.patch.object(desktop, "SESSION", "macos"), mock.patch.object(macsys, "list_windows", return_value=[1]):
            self.assertEqual(desktop.list_windows(), [1])
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(desktop, "WIN", False):
            self.assertEqual(desktop.open_command("example.com"), "open https://example.com")


if __name__ == "__main__":
    unittest.main()
