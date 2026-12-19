import os, sys, tempfile, unittest
from types import SimpleNamespace
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import win_proc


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


class T(unittest.TestCase):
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
