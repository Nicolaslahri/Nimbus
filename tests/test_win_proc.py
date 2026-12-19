import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.dirname(__import__("os").path.abspath(__file__))))
import win_proc  # noqa: E402


class FakeProc:
    pid = 4242

    def __init__(self, running=True):
        self.running, self.terminated = running, False

    def poll(self):
        return None if self.running else 0

    def terminate(self):
        self.terminated = True


class WinProcTests(unittest.TestCase):
    def test_posix_noops(self):
        with mock.patch.object(win_proc, "WIN", False):
            self.assertEqual(win_proc.popen_flags(), {})
            self.assertTrue(win_proc.acquire_single_instance())
            self.assertFalse(win_proc.adopt_kill_on_close_job())
            self.assertFalse(win_proc.install_console_handler(lambda: None))
            p = FakeProc()
            win_proc.kill_tree(p)
            self.assertTrue(p.terminated)

    def test_windows_flags_and_taskkill(self):
        with mock.patch.object(win_proc, "WIN", True):
            self.assertEqual(win_proc.popen_flags(), {"creationflags": 0x08000000})
            p = FakeProc()
            with mock.patch.object(subprocess, "run") as run:
                win_proc.kill_tree(p)
            argv = run.call_args[0][0]
            self.assertEqual(argv, ["taskkill", "/T", "/F", "/PID", "4242"])
            self.assertFalse(p.terminated)

    def test_taskkill_failure_falls_back(self):
        with mock.patch.object(win_proc, "WIN", True), mock.patch.object(subprocess, "run", side_effect=OSError):
            p = FakeProc()
            win_proc.kill_tree(p)
            self.assertTrue(p.terminated)

    def test_finished_process_untouched(self):
        with mock.patch.object(win_proc, "WIN", True), mock.patch.object(subprocess, "run") as run:
            win_proc.kill_tree(FakeProc(running=False))
            win_proc.kill_tree(None)
            run.assert_not_called()

    def test_single_instance_fake_kernel(self):
        calls = {"n": 0}

        class K:
            def __init__(self):
                self.CreateMutexW = mock.Mock(side_effect=lambda *a: 99)
                self.CloseHandle = mock.Mock()

            def GetLastError(self):
                calls["n"] += 1
                return 183 if calls["n"] < 3 else 0  # held by the old daemon twice, then released

        fake = mock.Mock()
        fake.windll.kernel32 = K()
        with mock.patch.object(win_proc, "WIN", True), mock.patch.dict(sys.modules, {}), \
                mock.patch("ctypes.windll", fake.windll, create=True), mock.patch("time.sleep"):
            self.assertTrue(win_proc.acquire_single_instance(wait=5))
        self.assertEqual(fake.windll.kernel32.CloseHandle.call_count, 2)

    def test_single_instance_gives_up(self):
        k = mock.Mock()
        k.CreateMutexW.return_value = 7
        k.GetLastError.return_value = 183
        fake = mock.Mock()
        fake.windll.kernel32 = k
        with mock.patch.object(win_proc, "WIN", True), mock.patch("ctypes.windll", fake.windll, create=True):
            self.assertFalse(win_proc.acquire_single_instance(wait=0))

    def test_powershell_argv_utf8(self):
        a = win_proc.powershell_argv("ls")
        self.assertEqual(a[0], "powershell")
        self.assertTrue(a[-1].endswith("ls"))
        self.assertIn("UTF8", a[-1])


if __name__ == "__main__":
    unittest.main()
