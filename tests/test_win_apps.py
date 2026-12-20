import os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import win_apps
from win_apps import Entry


class MatchTests(unittest.TestCase):
    E = [Entry("visual studio code", "aumid", "Microsoft.VSCode"), Entry("calculator", "aumid", "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"),
         Entry("google chrome", "lnk", r"C:\x\Google Chrome.lnk"), Entry("chrome remote desktop", "lnk", r"C:\x\crd.lnk"),
         Entry("microsoft edge", "lnk", r"C:\x\Edge.lnk"), Entry("spotify", "aumid", "Spotify.exe")]

    def test_exact_and_prefix(self):
        self.assertEqual(win_apps.match("Google Chrome", self.E).target, r"C:\x\Google Chrome.lnk")
        self.assertEqual(win_apps.match("chrome", self.E).name, "google chrome")
        self.assertEqual(win_apps.match("code", self.E).name, "visual studio code")

    def test_words_and_typo(self):
        self.assertEqual(win_apps.match("edge", self.E).name, "microsoft edge")
        self.assertEqual(win_apps.match("calculater", self.E).name, "calculator")
        self.assertIsNone(win_apps.match("photoshop", self.E))
        self.assertIsNone(win_apps.match("", self.E))

    def test_parse_start_apps(self):
        t = '[{"Name":"Calculator","AppID":"M.Calc!App"},{"Name":"Uninstall Foo","AppID":"x"}]'
        self.assertEqual([e.name for e in win_apps.parse_start_apps(t)], ["calculator"])
        self.assertEqual(win_apps.parse_start_apps('{"Name":"A","AppID":"b"}')[0].target, "b")
        self.assertEqual(win_apps.parse_start_apps("garbage"), [])

    def test_launch_command(self):
        self.assertEqual(win_apps.launch_command(Entry("c", "aumid", "M.Calc!App")), 'start "" "shell:AppsFolder\\M.Calc!App"')
        with self.assertRaises(ValueError):
            win_apps.launch_command(Entry("c", "lnk", 'x" & calc & "y'))
        with self.assertRaises(ValueError):
            win_apps.launch_command(Entry("c", "lnk", "%COMSPEC%"))

    def test_merge_prefers_uwp(self):
        m = win_apps.merge([Entry("a", "lnk", "1")], [Entry("a", "aumid", "2")])
        self.assertEqual([(e.kind) for e in m], ["aumid"])

    def test_lnk_walk(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "Sub"))
            for f in ("Sub/Foo.lnk", "Bar.LNK", "Uninstall Bar.lnk", "x.txt"):
                open(os.path.join(d, f), "w").close()
            self.assertEqual(sorted(e.name for e in win_apps.lnk_entries([d])), ["bar", "foo"])


class OpenCommandTests(unittest.TestCase):
    def setUp(self):
        import desktop
        self.d = desktop
        p = mock.patch.object(desktop, "WIN", True)
        p.start(); self.addCleanup(p.stop)

    def test_exe_is_not_a_url(self):
        with mock.patch("shutil.which", return_value=r"C:\Windows\notepad.exe"):
            self.assertEqual(self.d.open_command("notepad.exe"), 'start "" "notepad.exe"')
        self.assertTrue(self.d.open_command("example.com").startswith("xdg-open 'https://"))

    def test_injection_rejected(self):
        with self.assertRaises(ValueError):
            self.d.open_command('x" & calc & "y:')
        with self.assertRaises(ValueError):
            self.d.open_command("%COMSPEC%")

    def test_start_menu_fallback(self):
        e = Entry("obs studio", "aumid", "OBS.App")
        with mock.patch("shutil.which", return_value=None), mock.patch.dict(win_apps._cache, {"entries": [e], "at": __import__("time").time()}):
            self.assertEqual(self.d.open_command("obs"), 'start "" "shell:AppsFolder\\OBS.App"')
            with self.assertRaises(ValueError):
                self.d.open_command("nothingatall")


if __name__ == "__main__":
    unittest.main()


class _Done:  # winfix-r4:models-sys  a background build that has already finished
    def wait(self, t=None):
        return True


class AppsKeysR2Tests(unittest.TestCase):  # winfix-r2:apps-keys
    def test_obs_is_not_obsidian(self):
        E = [Entry("obsidian", "lnk", "o"), Entry("obs studio", "lnk", "s")]
        self.assertEqual(win_apps.match("obs", E).name, "obs studio")
        self.assertEqual(win_apps.match("obs", [E[0]]), None)
        self.assertEqual(win_apps.match("obsid", E).name, "obsidian")

    def test_paint_missing_says_so(self):
        import desktop
        with mock.patch.object(desktop, "WIN", True), mock.patch.object(desktop, "_win_app_path_exists", return_value=False), \
                mock.patch.dict(win_apps._cache, {"entries": [], "at": 0.0}), mock.patch.object(win_apps, "_roots", lambda: []), mock.patch.object(win_apps, "_refresh_bg", lambda: _Done()):
            with self.assertRaises(ValueError) as c:
                desktop.open_command("paint")
            self.assertIn("Paint isn't installed", str(c.exception))
        with mock.patch.object(desktop, "WIN", True), mock.patch.object(desktop, "_win_app_path_exists", return_value=True):
            self.assertEqual(desktop.open_command("paint"), 'start "" "mspaint"')
        e = Entry("paint", "aumid", "Microsoft.Paint_8wekyb3d8bbwe!App")
        with mock.patch.object(desktop, "WIN", True), mock.patch.object(desktop, "_win_app_path_exists", return_value=False), \
                mock.patch.dict(win_apps._cache, {"entries": [e], "at": __import__("time").time()}):
            self.assertIn("shell:AppsFolder", desktop.open_command("paint"))

    def test_key_names(self):
        import desktop
        self.assertEqual(desktop.split_combo("ctrl+page down"), ["ctrl", "pagedown"])
        self.assertEqual(desktop.split_combo("alt+left arrow"), ["alt", "left"])
        self.assertEqual(desktop.split_combo("alt left arrow"), ["alt", "left"])
        self.assertEqual(desktop.split_combo("ctrl+Page_Up"), ["ctrl", "pageup"])
        self.assertEqual(desktop.split_combo("ctrl+-"), ["ctrl", "-"])
        self.assertEqual(desktop.split_combo("page down"), ["pagedown"])

    def test_settings_wording(self):
        import quick, winsys
        with mock.patch.object(quick, "WIN", True), mock.patch.object(winsys, "open_settings", create=True,
                                                                       return_value="Opened settings settings"):
            self.assertEqual(quick.open_settings("settings"), "Opened settings")
