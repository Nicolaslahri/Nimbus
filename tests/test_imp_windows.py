"""Windows port review fixes: which windows count as Nimbus's own, closing the right window, media position, sleep and
the Desktop folder. Logic runs with fakes on any OS; the Win32 facts run for real where Windows (or Wine) is present."""
import asyncio
import os
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "windows"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # never a real window on the user's desktop

import desktop  # noqa: E402
import winsys  # noqa: E402

WIN = sys.platform.startswith("win")


class OwnPids(unittest.TestCase):
    def test_includes_bar_from_environment(self):
        with mock.patch.dict(os.environ, {"NIMBUS_BAR_PID": "4242"}):
            p = desktop.own_pids()
        self.assertIn(4242, p)
        self.assertIn(os.getpid(), p)

    def test_ignores_junk_or_missing_bar_pid(self):
        for v in ("junk", ""):
            with mock.patch.dict(os.environ, {"NIMBUS_BAR_PID": v}):
                self.assertIn(os.getpid(), desktop.own_pids())
        env = {k: v for k, v in os.environ.items() if k != "NIMBUS_BAR_PID"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertIn(os.getpid(), desktop.own_pids())

    def test_survives_getppid_failing(self):
        # seen under Wine: [WinError 1168] Element not found
        with mock.patch.object(os, "getppid", side_effect=OSError(22, "Element not found")), \
                mock.patch.dict(os.environ, {"NIMBUS_BAR_PID": "7"}):
            self.assertEqual(desktop.own_pids(), {os.getpid(), 7})

    def test_top_window_skips_the_bar_even_as_grandparent_and_when_getppid_fails(self):
        wins = [{"address": "10", "class": "Qt6", "title": "Nimbus", "recent": 0},
                {"address": "11", "class": "Progman", "title": "", "recent": 1},
                {"address": "12", "class": "Chrome_WidgetWin_1", "title": "Docs", "recent": 2},
                {"address": "13", "class": "Notepad", "title": "x", "recent": 3}]
        pids = {10: 4242, 12: 900, 13: 901}
        with mock.patch.dict(os.environ, {"NIMBUS_BAR_PID": "4242"}), \
                mock.patch.object(os, "getppid", side_effect=OSError(22, "x")), \
                mock.patch.object(desktop, "list_windows", lambda: wins), \
                mock.patch.object(winsys, "window_pid", lambda h: pids[h]):
            self.assertEqual(winsys.top_window(), 12)

    @unittest.skipUnless(WIN, "needs a real Windows process tree")
    def test_real_own_pids_contain_this_process_and_a_live_parent(self):
        p = desktop.own_pids()
        self.assertIn(os.getpid(), p)
        self.assertTrue(all(isinstance(x, int) for x in p))


class FakeUser32:
    def __init__(self, fg=100):
        self.fg, self.calls = fg, []

    def GetForegroundWindow(self):
        return self.fg

    def PostMessageW(self, h, msg, w, l):
        self.calls.append(("PostMessageW", h, msg))
        return 1


class CloseWindow(unittest.TestCase):
    def test_closes_the_users_window_not_the_bar(self):
        u = FakeUser32(fg=100)  # 100 is Nimbus's bar: it has the keyboard while a command is typed
        with mock.patch.object(desktop, "_win", lambda: types.SimpleNamespace(u=u)), \
                mock.patch.object(winsys, "top_window", lambda: 777):
            desktop._win_dispatch("hl.dsp.window.close()")
        self.assertEqual(u.calls, [("PostMessageW", 777, 0x0010)])

    def test_falls_back_to_foreground_when_no_other_window(self):
        u = FakeUser32(fg=100)
        with mock.patch.object(desktop, "_win", lambda: types.SimpleNamespace(u=u)), \
                mock.patch.object(winsys, "top_window", lambda: None):
            desktop._win_dispatch("hl.dsp.window.close()")
        self.assertEqual(u.calls, [("PostMessageW", 100, 0x0010)])

    def test_falls_back_when_top_window_raises(self):
        u = FakeUser32(fg=100)
        with mock.patch.object(desktop, "_win", lambda: types.SimpleNamespace(u=u)), \
                mock.patch.object(winsys, "top_window", side_effect=OSError("boom")):
            desktop._win_dispatch("hl.dsp.window.close()")
        self.assertEqual(u.calls, [("PostMessageW", 100, 0x0010)])


class FakeSession:
    source_app_user_model_id = "Spotify.exe"

    def __init__(self, stamp):
        pl = types.SimpleNamespace
        self._tl = pl(end_time=timedelta(seconds=200), start_time=timedelta(0), position=timedelta(seconds=10),
                      last_updated_time=stamp)
        self._pb = pl(playback_status=4, controls=pl(is_shuffle_enabled=True, is_repeat_enabled=True),
                      is_shuffle_active=False, auto_repeat_mode=None)

    async def try_get_media_properties_async(self):
        return types.SimpleNamespace(title="T", artist="A", album_title="B", thumbnail=None)

    def get_playback_info(self):
        return self._pb

    def get_timeline_properties(self):
        return self._tl


class MediaPosition(unittest.TestCase):
    def test_naive_timestamp_is_read_as_utc(self):
        naive = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=5)
        d = asyncio.run(winsys._describe(FakeSession(naive), True, False))
        self.assertGreaterEqual(d["pos"], 14.0)  # 10 s + the 5 s since it was true, not stuck at 10
        self.assertLess(d["pos"], 60.0)

    def test_aware_timestamp_still_works(self):
        aware = datetime.now().astimezone() - timedelta(seconds=5)
        d = asyncio.run(winsys._describe(FakeSession(aware), True, False))
        self.assertGreaterEqual(d["pos"], 14.0)
        self.assertEqual((d["title"], d["status"], d["len"]), ("T", "Playing", 200.0))


class Power(unittest.TestCase):
    def test_sleep_does_not_use_rundll32(self):
        # rundll32 powrprof.dll,SetSuspendState hibernates when hibernation is enabled
        self.assertNotIn("rundll32.exe", winsys.POWER["sleep"])
        self.assertEqual(winsys.POWER["sleep"][0], "powershell.exe")
        self.assertIn("'Suspend'", winsys.POWER["sleep"][-1])
        self.assertIs(winsys.POWER["suspend"], winsys.POWER["sleep"])
        self.assertEqual(winsys.POWER["shut down"], ["shutdown", "/s", "/t", "0"])
        self.assertIs(winsys.POWER["shutdown"], winsys.POWER["shut down"])


class DesktopFolder(unittest.TestCase):
    def test_desktop_csidl_is_the_file_system_folder(self):
        self.assertEqual(desktop._WIN_CSIDL["DESKTOP"], 0x10)  # CSIDL_DESKTOPDIRECTORY; 0x00 is the virtual root

    def test_prefers_known_folders(self):
        with tempfile.TemporaryDirectory() as t:
            with mock.patch.object(winsys, "known_folder", lambda n: t if n == "downloads" else ""):
                self.assertEqual(desktop._win_folder("DOWNLOAD"), t)

    def test_falls_back_when_known_folder_is_missing(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(desktop, "HOME", t), \
                mock.patch.object(winsys, "known_folder", lambda n: os.path.join(t, "nope")), \
                mock.patch.object(desktop, "_win", side_effect=OSError):
            self.assertEqual(desktop._win_folder("DOWNLOAD"), os.path.join(t, "Downloads"))

    @unittest.skipUnless(WIN, "needs the real shell32")
    def test_real_desktop_directory_csidl_returns_a_folder(self):
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        rc = ctypes.windll.shell32.SHGetFolderPathW(None, desktop._WIN_CSIDL["DESKTOP"], None, 0, buf)
        self.assertEqual(rc, 0)
        self.assertTrue(buf.value)


class BarPid(unittest.TestCase):
    def test_child_gets_the_bar_pid(self):
        import time
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        import bar
        got = []
        with tempfile.TemporaryDirectory() as t:
            code = "import os,sys; print(os.environ['NIMBUS_BAR_PID']); sys.stdout.flush()"
            with mock.patch.object(bar, "DATA", Path(t)):
                c = bar.Child("c", [sys.executable, "-c", code], got.append, retries=1)
                for _ in range(100):
                    if got:
                        break
                    time.sleep(0.05)
                c.stopping = True
        self.assertEqual(got and got[0], str(os.getpid()))


if __name__ == "__main__":
    unittest.main()
