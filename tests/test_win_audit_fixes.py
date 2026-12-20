"""Fixes from the Windows-port audit: launcher-pid, close-window target, naive media time, sleep, folders, CUDA dirs,
DPI refusal reasons and the bar's raw user32 calls. Pure logic with fakes: runs on Linux and under Wine."""
import asyncio
import datetime as dt
import importlib.util
import os
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the desktop
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "voice"))

import desktop  # noqa: E402
import win_dpi  # noqa: E402
import winsys  # noqa: E402
import win_mic  # noqa: E402


def _base():
    out = {os.getpid()}
    try:
        out.add(os.getppid())
    except OSError:  # Windows with the parent gone
        pass
    return out


class OwnPids(unittest.TestCase):
    def test_survives_a_parent_that_is_gone(self):
        with mock.patch.object(desktop.os, "getppid", side_effect=OSError(1168, "Element not found")), \
                mock.patch.dict(os.environ, {"NIMBUS_BAR_PID": "4242"}):
            self.assertEqual(desktop.own_pids(), {os.getpid(), 4242})

    def test_includes_self_parent_and_bar(self):
        with mock.patch.dict(os.environ, {"NIMBUS_BAR_PID": "4242"}):
            self.assertEqual(desktop.own_pids(), _base() | {4242})

    def test_bad_or_missing_bar_pid_is_ignored(self):
        for v in ("", "abc"):
            with mock.patch.dict(os.environ, {"NIMBUS_BAR_PID": v}):
                self.assertEqual(desktop.own_pids(), _base())
        env = {k: v for k, v in os.environ.items() if k != "NIMBUS_BAR_PID"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(desktop.own_pids(), _base())

    def test_top_window_skips_the_bar_when_it_is_the_grandparent(self):
        wins = [{"address": "10", "class": "Nimbus", "recent": 0}, {"address": "20", "class": "Chrome", "recent": 1},
                {"address": "30", "class": "Progman", "recent": 2}]
        pids = {10: 4242, 20: 7, 30: 8}
        with mock.patch.dict(os.environ, {"NIMBUS_BAR_PID": "4242"}), \
                mock.patch.object(desktop, "list_windows", return_value=wins), \
                mock.patch.object(winsys, "window_pid", side_effect=lambda h: pids[h]):
            self.assertEqual(winsys.top_window(), 20)

    def test_top_window_would_pick_the_bar_without_the_env_var(self):
        wins = [{"address": "10", "class": "Nimbus", "recent": 0}, {"address": "20", "class": "Chrome", "recent": 1}]
        env = {k: v for k, v in os.environ.items() if k != "NIMBUS_BAR_PID"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(desktop, "list_windows", return_value=wins), \
                mock.patch.object(winsys, "window_pid", side_effect=lambda h: {10: 4242, 20: 7}[h]):
            self.assertEqual(winsys.top_window(), 10)  # the launcher case the env var exists to fix


class CloseWindow(unittest.TestCase):
    def _fake_win(self, fg):
        posted = []
        u = types.SimpleNamespace(GetForegroundWindow=lambda: fg, PostMessageW=lambda *a: posted.append(a))
        return types.SimpleNamespace(u=u), posted

    def test_closes_the_users_window_not_the_bar(self):
        W, posted = self._fake_win(fg=111)  # 111: the bar has the focus
        with mock.patch.object(desktop, "_win", return_value=W), mock.patch.object(winsys, "top_window", return_value=222):
            desktop._win_dispatch("hl.dsp.window.close()")
        self.assertEqual(posted, [(222, 0x0010, 0, 0)])

    def test_falls_back_to_the_foreground_window(self):
        for top in (lambda: None, mock.Mock(side_effect=OSError)):
            W, posted = self._fake_win(fg=111)
            with mock.patch.object(desktop, "_win", return_value=W), mock.patch.object(winsys, "top_window", top):
                desktop._win_dispatch("hl.dsp.window.close()")
            self.assertEqual(posted, [(111, 0x0010, 0, 0)])


class FakeSession:
    source_app_user_model_id = "Spotify.exe"

    def __init__(self, stamp, status=4):
        self.stamp, self.status = stamp, status

    async def try_get_media_properties_async(self):
        return types.SimpleNamespace(title="T", artist="A", album_title="B")

    def get_playback_info(self):
        c = types.SimpleNamespace(is_shuffle_enabled=True, is_repeat_enabled=True)
        return types.SimpleNamespace(playback_status=self.status, controls=c, is_shuffle_active=False,
                                     auto_repeat_mode=None)

    def get_timeline_properties(self):
        return types.SimpleNamespace(end_time=dt.timedelta(seconds=300), start_time=dt.timedelta(0),
                                     position=dt.timedelta(seconds=100), last_updated_time=self.stamp)


class MediaProgress(unittest.TestCase):
    def _pos(self, stamp):
        d = asyncio.run(winsys._describe(FakeSession(stamp), True, False))
        self.assertEqual(d["len"], 300.0)
        return d["pos"]

    def test_naive_time_is_utc_and_keeps_progress(self):
        naive = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(seconds=20)
        self.assertAlmostEqual(self._pos(naive), 120.0, delta=3)

    def test_aware_time_still_works(self):
        aware = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=20)
        self.assertAlmostEqual(self._pos(aware), 120.0, delta=3)

    def test_paused_position_is_not_moved_on(self):
        d = asyncio.run(winsys._describe(FakeSession(dt.datetime(2020, 1, 1), status=5), True, False))
        self.assertEqual(d["pos"], 100.0)


class Power(unittest.TestCase):
    def test_sleep_does_not_go_through_rundll32(self):
        for k in ("sleep", "suspend"):
            cmd = " ".join(winsys.POWER[k])
            self.assertNotIn("rundll32", cmd)
            self.assertIn("'Suspend'", cmd)  # PowerState.Suspend, not Hibernate
            self.assertIn("$false, $false", cmd)
        self.assertEqual(winsys.POWER["hibernate"], ["shutdown", "/h"])


class Folders(unittest.TestCase):
    def test_desktop_csidl_is_the_real_folder_not_the_virtual_root(self):
        self.assertEqual(desktop._WIN_CSIDL["DESKTOP"], 0x10)

    def test_known_folders_win_and_downloads_is_covered(self):
        with tempfile.TemporaryDirectory() as t:
            asked = []
            with mock.patch.object(winsys, "known_folder", side_effect=lambda n: asked.append(n) or t):
                self.assertEqual(desktop._win_folder("DOWNLOAD"), t)
                self.assertEqual(desktop._win_folder("DESKTOP"), t)
            self.assertEqual(asked, ["downloads", "desktop"])

    def test_falls_back_when_the_known_folder_is_missing(self):
        with mock.patch.object(winsys, "known_folder", return_value=os.path.join(tempfile.gettempdir(), "no-such-dir-x")), \
                mock.patch.object(desktop, "_win", side_effect=OSError):
            self.assertEqual(desktop._win_folder("DOWNLOAD"), os.path.join(desktop.HOME, "Downloads"))


class CudaDirs(unittest.TestCase):
    def test_same_folder_spelled_twice_is_listed_once(self):
        def fake_glob(pattern):  # NTFS matches 'Lib' and 'lib' to the one folder
            return [os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(pattern)))),
                                 "Lib", "site-packages", "nvidia", "cublas", "bin")] \
                if "site-packages" in pattern else []
        with mock.patch.object(win_mic.glob, "glob", fake_glob), mock.patch.object(win_mic.os.path, "normcase", str.lower):
            out = win_mic.cuda_dll_dirs(["/v"], "/V")
        self.assertEqual(len(out), 1)

    def test_distinct_folders_are_kept_in_order(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            da = os.path.join(a, "Lib", "site-packages", "nvidia", "x", "bin")
            db = os.path.join(b, "Lib", "site-packages", "nvidia", "y", "bin")
            os.makedirs(da)
            os.makedirs(db)
            self.assertEqual(win_mic.cuda_dll_dirs([a], b), [da, db])


class Fn:
    def __init__(self, ret=0, exc=None):
        self.ret, self.exc, self.calls = ret, exc, 0

    def __call__(self, *a):
        self.calls += 1
        if self.exc:
            raise self.exc
        return self.ret


class DpiRefusals(unittest.TestCase):
    def tearDown(self):
        win_dpi._state = None

    def _u(self):
        return types.SimpleNamespace(SetProcessDpiAwarenessContext=Fn(0), SetProcessDPIAware=Fn(1))

    def test_access_denied_means_already(self):
        self.assertEqual(win_dpi.ensure_process_dpi_aware(self._u(), types.SimpleNamespace(SetProcessDpiAwareness=Fn(0)),
                                                          force=True, last_error=lambda: 5), "already")

    def test_other_refusal_is_not_reported_as_already(self):
        sh = types.SimpleNamespace(SetProcessDpiAwareness=Fn(0))
        self.assertEqual(win_dpi.ensure_process_dpi_aware(self._u(), sh, force=True, last_error=lambda: 87), "v1")
        self.assertEqual(sh.SetProcessDpiAwareness.calls, 1)

    def test_everything_refused_reaches_the_legacy_call(self):
        u = self._u()
        sh = types.SimpleNamespace(SetProcessDpiAwareness=Fn(0x80070057))  # E_INVALIDARG
        self.assertEqual(win_dpi.ensure_process_dpi_aware(u, sh, force=True, last_error=lambda: 87), "system")
        self.assertEqual(u.SetProcessDPIAware.calls, 1)


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 not installed")
class BarWin32(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("nimbus_bar_under_test", os.path.join(ROOT, "windows", "bar.py"))
        cls.bar = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.bar)

    def test_daemon_gets_the_bar_pid(self):
        seen = {}

        class P:
            stdout = types.SimpleNamespace(readline=lambda: b"")
            stdin = None

        def popen(argv, **kw):
            seen.update(kw["env"])
            return P()
        with tempfile.TemporaryDirectory() as t, mock.patch.object(self.bar, "DATA", self.bar.Path(t)), \
                mock.patch.object(self.bar.subprocess, "Popen", popen):
            before = set(threading.enumerate())   # only join what this test started, not threads other tests leaked
            self.bar.Child("probe", ["x"], lambda line: None, retries=1)
            for th in threading.enumerate():
                if th is not threading.current_thread() and th.daemon and th not in before:
                    th.join(5)
        self.assertEqual(seen.get("NIMBUS_BAR_PID"), str(os.getpid()))

    def _view(self):
        return types.SimpleNamespace(winId=lambda: 0x1234567890)  # a handle above 32 bits

    def test_capture_exclusion_uses_modern_flag_first(self):
        u = types.SimpleNamespace(SetWindowDisplayAffinity=mock.Mock(return_value=1))
        with mock.patch.object(self.bar, "user32", return_value=u):
            self.assertTrue(self.bar.exclude_from_capture(self._view()))
        u.SetWindowDisplayAffinity.assert_called_once_with(0x1234567890, 0x11)

    def test_capture_exclusion_falls_back_to_monitor_affinity(self):
        u = types.SimpleNamespace(SetWindowDisplayAffinity=mock.Mock(side_effect=[0, 1]))  # pre-2004: 0x11 refused
        with mock.patch.object(self.bar, "user32", return_value=u):
            self.assertTrue(self.bar.exclude_from_capture(self._view()))
        self.assertEqual([c.args[1] for c in u.SetWindowDisplayAffinity.call_args_list], [0x11, 0x01])

    def test_capture_exclusion_reports_failure(self):
        u = types.SimpleNamespace(SetWindowDisplayAffinity=mock.Mock(return_value=0))
        with mock.patch.object(self.bar, "user32", return_value=u), mock.patch("sys.stderr") as err:
            self.assertFalse(self.bar.exclude_from_capture(self._view()))
        self.assertTrue(err.write.called)

    @unittest.skipUnless(sys.platform == "win32", "needs the real user32")
    def test_user32_types_are_declared(self):
        import ctypes
        from ctypes import wintypes
        u = self.bar.user32()
        self.assertIs(u.SetWindowDisplayAffinity.restype, wintypes.BOOL)
        self.assertEqual(u.SetForegroundWindow.argtypes[0], wintypes.HWND)
        self.assertEqual(ctypes.sizeof(wintypes.HWND), ctypes.sizeof(ctypes.c_void_p))


if __name__ == "__main__":
    unittest.main()
