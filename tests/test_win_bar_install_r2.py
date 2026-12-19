"""winfix-r2:bar-install: Disabled sign-in task, per-NIMBUS_DATA names, uninstall leftovers, bar robustness (all mocked)."""
import hashlib
import importlib.util
import io
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import win_proc  # noqa: E402

PS1 = (ROOT / "windows" / "install.ps1").read_text(encoding="utf-8")
ISS = (ROOT / "windows" / "nimbus.iss").read_text(encoding="utf-8")

XML = "<Task><Settings><Enabled>%s</Enabled></Settings></Task>"


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 not installed")
class BarInstallR2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("nimbus_bar_install_r2", ROOT / "windows" / "bar.py")
        cls.bar = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.bar)

    # ---- #5 a Disabled task is not autostart
    def test_task_state_reads_the_enabled_flag(self):
        b = self.bar
        self.assertIsNone(b.autostart_task_state(lambda argv: ""))
        self.assertIs(b.autostart_task_state(lambda argv: XML % "true"), True)
        self.assertIs(b.autostart_task_state(lambda argv: XML % "false"), False)
        self.assertIs(b.autostart_task_state(lambda argv: "<Task>\x00</Task>"), True)   # no flag: the default is enabled
        self.assertIs(b.autostart_task_state(lambda argv: True), True)                  # a bool-only runner

    def test_disabled_task_does_not_count_and_enabling_writes_the_shortcut(self):
        b = self.bar
        with tempfile.TemporaryDirectory() as d:
            env = {"APPDATA": d}
            calls = []

            def run(argv):
                calls.append(argv[1])
                if argv[1] == "/Delete":
                    return False       # access denied: the disabled task stays
                return XML % "false"
            self.assertFalse(b.autostart_enabled(env, run))   # Disabled = off
            ps = mock.Mock(side_effect=lambda script: (b.support.startup_lnk(env).parent.mkdir(parents=True, exist_ok=True),
                                                       b.support.startup_lnk(env).write_text("x"), True)[-1])
            self.assertTrue(b.set_autostart(True, Path(d) / "bar.py", [], "python.exe", ps, env, run))
            ps.assert_called_once()                            # the shortcut was written although the task is still there
            self.assertTrue(b.support.autostart_enabled(env))
            self.assertTrue(b.autostart_enabled(env, run))

    def test_enabled_task_that_cannot_be_removed_still_blocks_a_second_mechanism(self):
        b = self.bar
        ps = mock.Mock(return_value=True)
        with tempfile.TemporaryDirectory() as d:
            run = lambda argv: (XML % "true") if argv[1] == "/Query" else False  # noqa: E731
            self.assertTrue(b.set_autostart(True, Path(d) / "bar.py", [], "python.exe", ps, {"APPDATA": d}, run))
        ps.assert_not_called()

    # ---- #6 names per NIMBUS_DATA
    def test_suffix_empty_without_data_and_stable_with_it(self):
        with mock.patch.dict(os.environ, {"NIMBUS_DATA": ""}):
            self.assertEqual(win_proc.instance_suffix(), "")
        a, b2 = win_proc.instance_suffix("/x/one"), win_proc.instance_suffix("/x/two/")
        self.assertRegex(a, r"^-[0-9a-f]{8}$")
        self.assertNotEqual(a, b2)
        self.assertEqual(win_proc.instance_suffix("/x/two"), b2)      # trailing separator ignored
        self.assertEqual(win_proc.instance_suffix("/x/TWO"), b2)      # case ignored, like the PowerShell side
        norm = os.path.abspath("/x/two").replace("/", "\\").rstrip("\\").lower()   # "z:\\x\\two" on Windows/Wine
        want = "-" + hashlib.sha1(norm.encode()).hexdigest()[:8]
        self.assertEqual(b2, want)

    def test_shortcut_name_follows_nimbus_data(self):
        sup = self.bar.support
        self.assertEqual(sup.startup_lnk({"APPDATA": "/a"}).name, "Nimbus.lnk")
        n = sup.startup_lnk({"APPDATA": "/a", "NIMBUS_DATA": "/x/two"}).name
        self.assertEqual(n, "Nimbus%s.lnk" % win_proc.instance_suffix("/x/two"))

    def test_task_and_mutex_names_carry_the_suffix(self):
        src = (ROOT / "windows" / "bar.py").read_text(encoding="utf-8")
        self.assertIn('AUTOSTART_TASK = "Nimbus" + win_proc.instance_suffix()', src)
        self.assertIn('"Local\\\\NimbusBar" + win_proc.instance_suffix()', src)
        self.assertIn("instance_suffix()", (ROOT / "win_proc.py").read_text(encoding="utf-8"))
        k = mock.Mock()
        k.CreateMutexW.return_value = 5
        with mock.patch.object(win_proc, "WIN", True), mock.patch.object(win_proc, "_k32", return_value=k), \
                mock.patch("ctypes.get_last_error", return_value=0, create=True), \
                mock.patch.dict(os.environ, {"NIMBUS_DATA": "/x/two"}):
            self.assertTrue(win_proc.acquire_single_instance())
        self.assertEqual(k.CreateMutexW.call_args.args[2], "Local\\NimbusDaemon" + win_proc.instance_suffix("/x/two"))
        win_proc._MUTEX = None

    def test_install_script_names_and_nostartup(self):
        self.assertIn("$TaskName = \"Nimbus$Sfx\"", PS1)
        self.assertIn("if ($Elevated -and -not $NoStartup)", PS1)
        self.assertNotRegex(PS1, r"-TaskName 'Nimbus'")
        self.assertNotRegex(PS1, r"'Nimbus\.lnk'")
        self.assertIn("-TaskName '$TaskName'", PS1)
        self.assertIn("Select-Object", PS1)   # sanity: file intact

    # ---- #9 uninstall leaves nothing app-owned
    def test_uninstall_removes_leftovers_in_both_uninstallers(self):
        for name in ("cache", "nimbus-agent", "nimbus-last-version", "nimbus-voice.log"):
            self.assertIn("{localappdata}\\nimbus\\%s" % name, ISS)
            self.assertIn("'%s'" % name if name != "nimbus-voice.log" else "nimbus-voice.log*", PS1)

    # ---- kill_tree exit code
    def test_failed_taskkill_falls_back_to_terminate(self):
        calls = []
        p = SimpleNamespace(pid=9, poll=lambda: None, terminate=lambda: calls.append("terminate"))
        win_proc.kill_tree(p, win=True, run=lambda a, **k: SimpleNamespace(returncode=5))
        self.assertEqual(calls, ["terminate"])
        calls.clear()
        win_proc.kill_tree(p, win=True, run=lambda a, **k: SimpleNamespace(returncode=0))
        self.assertEqual(calls, [])

    # ---- #18 robustness
    def test_system_events(self):
        f = self.bar.system_event
        self.assertEqual(f(0x0218, 0x12), "resume")
        self.assertEqual(f(0x0218, 0x07), "resume")
        self.assertIsNone(f(0x0218, 0x04))          # going to sleep
        self.assertEqual(f(0x02B1, 0x8), "unlock")
        self.assertEqual(f(0x02B1, 0x7), "lock")
        self.assertIsNone(f(0x02B1, 0x2))
        self.assertEqual(f(0x007E, 0), "display")
        self.assertEqual(f(0x02E0, 0), "dpi")
        self.assertIsNone(f(0x0001, 0))

    def test_filter_reports_system_events_without_swallowing_them(self):
        b = self.bar
        seen = []
        flt = b.HotkeyFilter({}, seen.append)
        import ctypes
        from ctypes import wintypes
        m = wintypes.MSG()
        m.message, m.wParam = 0x0218, 0x12
        r = flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(m))
        self.assertEqual(seen, ["resume"])
        self.assertEqual(r, (False, 0))

    def test_mask_is_reapplied_after_a_dpi_change(self):
        b = self.bar
        view = mock.Mock()
        fake = SimpleNamespace(view=view, _mask_rects=[], applyMask=None)
        fake.applyMask = lambda: b.Bridge.applyMask(fake)
        b.Bridge.setMask(fake, "[[0, 610, 760, 60]]")
        self.assertEqual(fake._mask_rects, [[0, 610, 760, 60]])
        view.setMask.reset_mock()
        b.Bridge.refreshMask(fake)
        self.assertEqual(view.setMask.call_count, 2)                    # cleared, then set again
        self.assertTrue(view.setMask.call_args_list[0].args[0].isEmpty())
        self.assertFalse(view.setMask.call_args_list[1].args[0].isEmpty())
        view.setMask.reset_mock()
        b.Bridge.refreshMask(SimpleNamespace(view=view, _mask_rects=[]))
        view.setMask.assert_not_called()                                # nothing asked for yet: keep the start-up mask

    def test_pythonw_stderr_goes_to_a_log_file(self):
        b = self.bar
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(b, "DATA", Path(d)), mock.patch.object(sys, "stderr", None), \
                    mock.patch.object(sys, "stdout", None):
                path = b.setup_logging()
                try:
                    print("boom", file=sys.stderr)
                    sys.stderr.flush()
                    self.assertEqual(path, Path(d) / "bar-errors.log")
                    self.assertIn("boom", path.read_text("utf-8"))
                    self.assertIn("-errors.log", path.name)             # the pattern debug reports and uninstall use
                finally:
                    import faulthandler
                    faulthandler.disable()
                    sys.stderr.close()

    def test_terminal_run_keeps_its_stderr(self):
        tty = mock.Mock()
        tty.isatty.return_value = True
        with mock.patch.object(sys, "stderr", tty):
            self.assertIsNone(self.bar.setup_logging())

    def test_background_job_returns_on_the_gui_thread(self):
        from PySide6.QtCore import QThread
        from tests.qtapp import gui_app  # winfix-r3:tests never leave a QCoreApplication behind
        app = gui_app()
        b = self.bar
        hop = b._Hop()
        out = {}
        b.in_background(hop, lambda: (QThread.currentThread() is not app.thread(), 42),
                        lambda r: out.update(r=r, gui=QThread.currentThread() is app.thread()))
        import time
        t0 = time.time()
        while "r" not in out and time.time() - t0 < 5:
            app.processEvents()
            time.sleep(0.01)
        self.assertEqual(out.get("r"), (True, 42))   # work ran off the GUI thread ...
        self.assertTrue(out.get("gui"))              # ... and the result came back on it

    def test_missing_font_is_logged(self):
        src = (ROOT / "windows" / "bar.py").read_text(encoding="utf-8")
        self.assertIn("no icon font in", src)


if __name__ == "__main__":
    unittest.main()
