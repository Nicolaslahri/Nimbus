import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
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
    def setUp(self):
        for name in ("_JOB", "_K", "_MUTEX", "_HANDLER"):
            p = mock.patch.object(win_proc, name, None)
            p.start()
            self.addCleanup(p.stop)

    def test_posix_noops(self):
        with mock.patch.object(win_proc, "WIN", False):
            self.assertEqual(win_proc.popen_flags(), {})
            self.assertTrue(win_proc.acquire_single_instance())
            self.assertFalse(win_proc.install_kill_job())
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

    def test_single_instance_waits_for_old_daemon(self):
        k = mock.Mock()
        k.CreateMutexW.return_value = 99
        errs = iter([183, 183, 0])  # held by the old daemon twice, then released
        with mock.patch.object(win_proc, "WIN", True), mock.patch.object(win_proc, "_k32", return_value=k), \
                mock.patch("ctypes.get_last_error", side_effect=lambda: next(errs), create=True), mock.patch("time.sleep"):
            self.assertTrue(win_proc.acquire_single_instance(wait=5))
        self.assertEqual(k.CloseHandle.call_count, 2)  # the two failed attempts do not keep the mutex alive
        win_proc._MUTEX = None

    def test_single_instance_gives_up(self):
        k = mock.Mock()
        k.CreateMutexW.return_value = 7
        with mock.patch.object(win_proc, "WIN", True), mock.patch.object(win_proc, "_k32", return_value=k), \
                mock.patch("ctypes.get_last_error", return_value=183, create=True):
            self.assertFalse(win_proc.acquire_single_instance(wait=0))

    def test_track_child_assigns_via_open_process(self):
        k = mock.Mock()
        k.OpenProcess.return_value = 55
        k.AssignProcessToJobObject.return_value = 1
        with mock.patch.object(win_proc, "WIN", True), mock.patch.object(win_proc, "_JOB", 11), \
                mock.patch.object(win_proc, "_k32", return_value=k):
            self.assertTrue(win_proc.track_child(FakeProc()))
        k.OpenProcess.assert_called_once_with(0x0101, False, 4242)
        k.AssignProcessToJobObject.assert_called_once_with(11, 55)
        k.CloseHandle.assert_called_once_with(55)

    def test_track_child_noop_without_job(self):
        with mock.patch.object(win_proc, "WIN", True), mock.patch.object(win_proc, "_JOB", None):
            self.assertFalse(win_proc.track_child(FakeProc()))
        with mock.patch.object(win_proc, "WIN", False):
            self.assertFalse(win_proc.track_child(FakeProc()))

    def test_powershell_argv_utf8(self):
        a = win_proc.powershell_argv("ls")
        self.assertEqual(a[0], "powershell")
        self.assertTrue(a[-1].endswith("ls"))
        self.assertIn("UTF8", a[-1])


NPM_SHIM = '''@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0
IF EXIST "%dp0%\\node.exe" (
  SET "_prog=%dp0%\\node.exe"
) ELSE (
  SET "_prog=node"
  SET PATHEXT=%PATHEXT:;.JS;=;%
)
endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*
'''


class LauncherTests(unittest.TestCase):
    def shim(self, text, target):
        d = tempfile.mkdtemp()
        if target:
            f = os.path.join(d, *target.split("/"))
            os.makedirs(os.path.dirname(f), exist_ok=True)
            open(f, "w").close()
        s = os.path.join(d, "tool.cmd")
        open(s, "w").write(text)
        return d, s

    def test_npm_shim_resolves_to_node_script(self):
        d, s = self.shim(NPM_SHIM, "node_modules/@anthropic-ai/claude-code/cli.js")
        r = win_proc.launcher(s, win=True)
        self.assertEqual(len(r), 2)
        self.assertTrue(r[1].endswith("cli.js"))
        self.assertTrue(os.path.exists(r[1]))

    def test_unreadable_shim_falls_back_to_cmd(self):
        d, s = self.shim("@echo hi", None)
        self.assertEqual(win_proc.launcher(s, win=True), ["cmd.exe", "/c", s])
        self.assertTrue(win_proc.via_cmd(win_proc.launcher(s, win=True)))

    def test_exe_and_linux_untouched(self):
        self.assertEqual(win_proc.launcher("C:\\x\\claude.exe", win=True), ["C:\\x\\claude.exe"])
        self.assertEqual(win_proc.launcher("/bin/x.cmd", win=False), ["/bin/x.cmd"])

    def test_arg_limit(self):
        self.assertEqual(win_proc.arg_limit(["cmd.exe", "/c"], win=True), win_proc.CMD_LIMIT)
        self.assertEqual(win_proc.arg_limit(["node"], win=True), win_proc.EXEC_LIMIT)
        self.assertGreater(win_proc.arg_limit([], win=False), 10**6)

    def test_kill_tree_runs_taskkill(self):
        calls = []
        p = SimpleNamespace(pid=42, poll=lambda: None, kill=lambda: calls.append("kill"))
        win_proc.kill_tree(p, win=True, run=lambda a, **k: calls.append(a))
        self.assertEqual(calls[0], ["taskkill", "/T", "/F", "/PID", "42"])
        done = SimpleNamespace(pid=1, poll=lambda: 0, kill=lambda: calls.append("x"))
        n = len(calls)
        win_proc.kill_tree(done, win=True, run=lambda a, **k: calls.append(a))
        self.assertEqual(len(calls), n)

    def test_kill_tree_linux_kills(self):
        calls = []
        p = SimpleNamespace(pid=7, poll=lambda: None, kill=lambda: calls.append("kill"))
        win_proc.kill_tree(p, win=False, run=lambda *a, **k: calls.append("tk"))
        self.assertEqual(calls, ["kill"])

    def test_flags(self):
        self.assertEqual(win_proc.popen_flags(win=True), {"creationflags": 0x08000000})
        self.assertEqual(win_proc.popen_flags(win=False), {})


if __name__ == "__main__":
    unittest.main()
