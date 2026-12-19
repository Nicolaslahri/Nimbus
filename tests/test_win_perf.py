"""Windows start-up and polling costs (win_perf.py, winsys.py, nimbusd.find_cli, windows/bar.py), checked on Linux
with a pretend Windows: sys.platform patched, a fake PATH with 40 real folders, fake ctypes handles."""
import asyncio
import importlib.util
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import win_perf  # noqa: E402
import winsys  # noqa: E402

PATHEXT = ".com;.exe;.bat;.cmd;.vbs;.vbe;.js;.jse;.wsf;.wsh;.msc;.py"  # lower case: these folders are on Linux
TOOLS = ["winget", "choco", "scoop", "npm", "pip", "git", "ffmpeg", "yt-dlp", "pwsh", "wt", "code"]


class FakeWindowsPath:
    """40 empty PATH folders and Windows' own PATHEXT; counts the file checks shutil.which makes."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dirs = [os.path.join(self.tmp.name, f"d{i}") for i in range(40)]
        for d in self.dirs:
            os.makedirs(d)
        self.checks = 0
        real = shutil._access_check

        def counting(fn, mode):
            self.checks += 1
            return real(fn, mode)
        self.patches = [mock.patch.object(shutil, "_access_check", counting),
                        mock.patch.object(shutil, "_winapi", types.SimpleNamespace(NeedCurrentDirectoryForExePath=lambda e: False), create=True),
                        mock.patch.object(sys, "platform", "win32"),
                        mock.patch.dict(os.environ, {"PATH": os.pathsep.join(self.dirs), "PATHEXT": os.pathsep.join(PATHEXT.split(";"))})]
        for p in self.patches:
            p.start()
        win_perf.forget()
        return self

    def __exit__(self, *a):
        for p in reversed(self.patches):
            p.stop()
        win_perf.uninstall()
        self.tmp.cleanup()


class WhichTests(unittest.TestCase):
    def test_second_round_costs_no_path_scan(self):
        with FakeWindowsPath() as w:
            win_perf.install(force=True)
            for t in TOOLS:
                self.assertIsNone(shutil.which(t))
            first = w.checks
            for t in TOOLS:
                shutil.which(t)
            second = w.checks - first
        print(f"\n  which x{len(TOOLS)} on a 40-folder PATH: first round {first} file checks, second round {second}")
        self.assertGreater(first, 400)
        self.assertEqual(second, 0)

    def test_found_tool_is_revalidated_and_dropped_when_gone(self):
        with FakeWindowsPath() as w:
            win_perf.install(force=True)
            exe = os.path.join(w.dirs[7], "winget.exe")
            open(exe, "w").close()
            os.chmod(exe, 0o755)
            self.assertEqual(shutil.which("winget"), exe)
            n = w.checks
            self.assertEqual(shutil.which("winget"), exe)
            self.assertEqual(w.checks, n)
            os.remove(exe)
            self.assertIsNone(shutil.which("winget"))

    def test_missing_tool_is_looked_for_again_after_the_ttl(self):
        with FakeWindowsPath() as w:
            win_perf.install(force=True)
            self.assertIsNone(shutil.which("late"))
            exe = os.path.join(w.dirs[3], "late.exe")
            open(exe, "w").close()
            os.chmod(exe, 0o755)
            self.assertIsNone(shutil.which("late"))  # still inside the memory
            with mock.patch.object(win_perf, "MISSING_TTL", 0):
                self.assertIsNotNone(shutil.which("late"))

    def test_explicit_path_or_mode_goes_straight_to_the_real_which(self):
        with FakeWindowsPath() as w:
            win_perf.install(force=True)
            other = os.path.join(w.tmp.name, "elsewhere")
            os.makedirs(other)
            exe = os.path.join(other, "x.exe")
            open(exe, "w").close()
            os.chmod(exe, 0o755)
            self.assertIsNone(shutil.which("x"))
            self.assertEqual(shutil.which("x", path=other), exe)

    def test_install_is_windows_only(self):
        self.addCleanup(win_perf.uninstall)  # shutil.which must not stay patched whatever the assertions do
        with mock.patch.object(sys, "platform", "linux"):
            self.assertFalse(win_perf.install())
            self.assertIsNot(shutil.which, win_perf.which)
        with mock.patch.object(sys, "platform", "win32"):
            self.assertTrue(win_perf.install())
            self.assertIs(shutil.which, win_perf.which)
        win_perf.uninstall()
        self.assertIsNot(shutil.which, win_perf.which)


class LoopTests(unittest.TestCase):
    def test_calls_share_one_thread_and_loop(self):
        async def who():
            return threading.get_ident(), id(asyncio.get_running_loop())
        a, b = win_perf.run_coro(who), win_perf.run_coro(who)
        self.assertEqual(a, b)
        self.assertNotEqual(a[0], threading.get_ident())

    def test_errors_and_timeouts_reach_the_caller(self):
        async def boom():
            raise ValueError("no")

        async def slow():
            await asyncio.sleep(5)
        with self.assertRaises(ValueError):
            win_perf.run_coro(boom)
        with self.assertRaises(TimeoutError):
            win_perf.run_coro(slow, timeout=0.1)
        self.assertEqual(win_perf.run_coro(lambda: asyncio.sleep(0, "ok")), "ok")  # the loop survived

    def test_winsys_run_async_uses_it_and_survives_a_call_from_a_running_loop(self):
        async def n(x):
            return x + 1
        self.assertEqual(winsys.run_async(n, 1), 2)

        async def outer():
            return winsys.run_async(n, 5)  # the old code handled "called with a loop running": still must
        self.assertEqual(asyncio.run(outer()), 6)

        async def inner_from_loop_thread():
            return winsys.run_async(n, 9)  # from the shared loop's own thread: cannot wait for itself
        self.assertEqual(win_perf.run_coro(inner_from_loop_thread), 10)

    def test_poll_cost(self):
        async def noop():
            return 1
        t = time.perf_counter()
        for _ in range(200):
            win_perf.run_coro(noop)
        shared = (time.perf_counter() - t) / 200
        t = time.perf_counter()
        for _ in range(200):
            asyncio.run(noop())
        fresh = (time.perf_counter() - t) / 200
        print(f"\n  one winrt poll round trip: shared loop {shared * 1e6:.0f} us, asyncio.run each time {fresh * 1e6:.0f} us")
        self.assertLess(shared, fresh * 3)  # a loop is cheap on Linux; on Windows each one also sets up COM


class WinsysTests(unittest.TestCase):
    def test_window_exe_is_remembered_per_process(self):
        calls = []

        class K:
            def OpenProcess(self, *a):
                calls.append(a)
                return 1

            def QueryFullProcessImageNameW(self, h, f, buf, size):
                buf.value = r"C:\Apps\Spotify.exe"
                return True

            def CloseHandle(self, h):
                pass
        api = types.SimpleNamespace(k=K(), w=types.SimpleNamespace(DWORD=lambda v: __import__("ctypes").c_ulong(v)))
        winsys._EXE_CACHE.clear()
        with mock.patch.object(winsys, "api", lambda: api), mock.patch.object(winsys, "window_pid", lambda h: 100):
            winsys.window_exe(5)
            winsys.window_exe(5)
            self.assertEqual(len(calls), 1)
            winsys.window_exe(6)  # another window of the same process: still cached
            self.assertEqual(len(calls), 1)
        with mock.patch.object(winsys, "api", lambda: api), mock.patch.object(winsys, "window_pid", lambda h: 101):
            winsys.window_exe(5)  # same handle, a new process behind it
            self.assertEqual(len(calls), 2)

    def test_a_desktop_pc_is_asked_about_its_laptop_panel_once(self):
        spawned = []

        def fake_ps(script, **kw):
            spawned.append(script)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        winsys._NO_WMI_UNTIL = 0.0
        with mock.patch.object(winsys, "ps", fake_ps):
            for _ in range(4):
                self.assertIsNone(winsys._wmi_brightness())
        self.assertEqual(len(spawned), 1)
        winsys._NO_WMI_UNTIL = 0.0
        with mock.patch.object(winsys, "ps", lambda s, **kw: types.SimpleNamespace(returncode=0, stdout="70\n", stderr="")):
            self.assertEqual(winsys._wmi_brightness(), 70)

    def test_powershell_path_is_looked_up_once(self):
        winsys._PS_EXE.clear()
        with mock.patch.object(shutil, "which", return_value="C:\\ps.exe") as w:
            winsys.ps_exe()
            winsys.ps_exe()
        self.assertEqual(w.call_count, 1)
        winsys._PS_EXE.clear()


class FindCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import nimbusd
        cls.d = nimbusd

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.d._FIND_CACHE.clear()
        self.patches = [mock.patch.dict(os.environ, {"HOME": self.home.name, "USERPROFILE": self.home.name,
                                                      "LOCALAPPDATA": os.path.join(self.home.name, "Local"),
                                                      "APPDATA": os.path.join(self.home.name, "Roaming"),
                                                      "PROGRAMFILES": os.path.join(self.home.name, "PF")}),
                        mock.patch.object(shutil, "which", return_value=None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.d._FIND_CACHE.clear()
        self.home.cleanup()

    def touch(self, *parts):
        p = os.path.join(self.home.name, *parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").close()
        return p

    def test_a_hit_is_not_searched_for_again(self):
        exe = self.touch("Local", "Programs", "Tool", "bin", "codex" + (".exe" if self.d.WIN else ""))
        self.assertEqual(self.d.find_cli("codex"), exe)
        with mock.patch.object(os, "walk", side_effect=AssertionError("walked again")):
            self.d._FIND_CACHE["codex"] = (time.time() - 99999, exe)  # however old
            self.assertEqual(self.d.find_cli("codex"), exe)

    def test_a_miss_is_searched_once_per_five_minutes_but_the_usual_folders_are_always_checked(self):
        self.touch("Local", "Programs", "x", "readme.txt")
        self.assertIsNone(self.d.find_cli("nothing"))
        with mock.patch.object(os, "walk", side_effect=AssertionError("walked again")):
            self.assertIsNone(self.d.find_cli("nothing"))
            exe = self.touch(".local", "bin", "nothing" + (".exe" if self.d.WIN else ""))
            self.assertEqual(self.d.find_cli("nothing"), exe)  # installed a moment ago: seen at once

    def test_the_big_folders_are_searched_within_a_time_limit(self):
        for i in range(300):
            self.touch("Local", "Programs", f"app{i}", "a", "b", "f.txt")
        self.touch("PF", "MiniMax", "x", "f.txt")
        tick = [0.0]

        def clock():  # every look at the clock costs 0.1 s: no dependence on the real clock's resolution
            tick[0] += 0.1
            return tick[0]
        n = [0]
        real = os.walk

        def counting(*a, **k):
            for x in real(*a, **k):
                n[0] += 1
                yield x
        with mock.patch.object(self.d, "_DEEP_BUDGET", 0.5), mock.patch.object(self.d, "_DEEP_FOLDER_BUDGET", 0.3), \
                mock.patch.object(self.d, "_deep_clock", clock), mock.patch.object(os, "walk", counting):
            self.assertIsNone(self.d.find_cli("nothing"))
        self.assertLess(n[0], 10)  # ~0.5 s of 0.1 s looks, not the 600+ directories there are
        self.assertLess(tick[0], 1.5)

    def test_a_spent_budget_walks_nothing(self):
        self.touch("Local", "Programs", "app", "f.txt")
        with mock.patch.object(self.d, "_DEEP_BUDGET", 0.0), mock.patch.object(self.d, "_deep_clock", lambda: 5.0), \
                mock.patch.object(os, "walk", side_effect=AssertionError("walked")):
            self.assertIsNone(self.d.find_cli("nothing"))

    def test_python_libraries_are_not_walked(self):
        ext = ".exe" if self.d.WIN else ""
        self.touch("Local", "Programs", "Python", "Lib", "site-packages", "x", "codex" + ext)
        self.assertIsNone(self.d.find_cli("codex"))
        self.d._FIND_CACHE.clear()
        self.touch("Local", "Programs", "Python", "bin", "codex" + ext)  # control: outside Lib it is found
        self.assertIsNotNone(self.d.find_cli("codex"))


class BarTests(unittest.TestCase):
    def test_qml_files_keep_their_modified_time_across_starts(self):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
        spec = importlib.util.spec_from_file_location("nimbus_bar", os.path.join(ROOT, "windows", "bar.py"))
        try:
            bar = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(bar)
        except ImportError as e:
            self.skipTest(f"Qt is not installed: {e}")
        with tempfile.TemporaryDirectory() as t:
            dest = bar.Path(t) / "qml"
            bar.build_qml(dest)
            before = {p.name: p.stat().st_mtime_ns for p in dest.iterdir()}
            self.assertEqual(len(before), 10)
            time.sleep(0.02)
            bar.build_qml(dest)
            self.assertEqual(before, {p.name: p.stat().st_mtime_ns for p in dest.iterdir()})
            (dest / "TaskTray.qml").write_text("old")  # a file changed by an update is replaced
            bar.build_qml(dest)
            self.assertEqual((dest / "TaskTray.qml").read_bytes(), (bar.ROOT / "shell" / "TaskTray.qml").read_bytes())


if __name__ == "__main__":
    unittest.main()
