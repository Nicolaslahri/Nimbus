"""windows/bar.py: interpreter choice, process-tree stop, parallel shutdown, single autostart mechanism (all mocked)."""
import importlib.util
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 not installed")
class BarFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("nimbus_bar_fixes", os.path.join(ROOT, "windows", "bar.py"))
        cls.bar = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.bar)

    # ---- find_python
    def _venv(self, d, name):
        b = self.bar
        p = Path(d) / name / ("Scripts" if b.WIN else "bin") / ("python.exe" if b.WIN else "python")
        p.parent.mkdir(parents=True)
        p.write_text("", encoding="utf-8")
        return Path(d) / name, p

    def test_running_venv_beats_installed_venv(self):
        b = self.bar
        with tempfile.TemporaryDirectory() as d:
            _, installed = self._venv(d, "venv")
            with mock.patch.object(b, "DATA", Path(d)), mock.patch.dict(os.environ, {}, clear=False), \
                    mock.patch.object(b.sys, "prefix", "/clone/.venv"), mock.patch.object(b.sys, "base_prefix", "/usr"), \
                    mock.patch.object(b.sys, "executable", "/clone/.venv/bin/python"):
                os.environ.pop("NIMBUS_VENV", None)
                self.assertEqual(Path(b.find_python()), Path("/clone/.venv/bin/python"))
                self.assertEqual(Path(b.relaunch_python()), Path("/clone/.venv/bin/python"))

    def test_installed_venv_used_outside_a_venv_and_env_wins(self):
        b = self.bar
        with tempfile.TemporaryDirectory() as d:
            _, installed = self._venv(d, "venv")
            envroot, envpy = self._venv(d, "other")
            with mock.patch.object(b, "DATA", Path(d)), mock.patch.object(b.sys, "prefix", "/usr"), \
                    mock.patch.object(b.sys, "base_prefix", "/usr"), mock.patch.object(b.sys, "executable", "/usr/bin/python3"):
                with mock.patch.dict(os.environ, {}):
                    os.environ.pop("NIMBUS_VENV", None)
                    self.assertEqual(b.find_python(), str(installed))
                with mock.patch.dict(os.environ, {"NIMBUS_VENV": str(envroot)}):
                    self.assertEqual(b.find_python(), str(envpy))

    # ---- stop / shutdown
    def _child(self, proc):
        c = self.bar.Child.__new__(self.bar.Child)
        c.name, c.quit_msg, c.proc, c.stopping = "x", "quit", proc, False
        return c

    def test_stop_kills_the_tree_after_the_deadline(self):
        b = self.bar
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = [b.subprocess.TimeoutExpired("x", 1), 0]
        with mock.patch.object(b.win_proc, "kill_tree") as kt:
            self._child(proc).stop(time.monotonic() + 0.01)
        kt.assert_called_once()
        self.assertIs(kt.call_args.args[0], proc)
        proc.kill.assert_not_called()

    def test_graceful_exit_is_not_killed(self):
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.wait.return_value = 0
        with mock.patch.object(self.bar.win_proc, "kill_tree") as kt:
            self._child(proc).stop()
        kt.assert_not_called()

    def test_shutdown_stops_children_in_parallel(self):
        b = self.bar
        seen = []

        def slow(deadline):
            seen.append(deadline)
            time.sleep(0.5)
        br = b.Bridge.__new__(b.Bridge)
        br.nimbusd = types.SimpleNamespace(stop=slow)
        br.voice_proc = types.SimpleNamespace(stop=slow)
        t0 = time.monotonic()
        br.shutdown()
        self.assertLess(time.monotonic() - t0, 0.9)   # two 0.5 s stops overlapped
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], seen[1])            # one shared deadline

    # ---- autostart
    def _env(self, d):
        return {"APPDATA": d}

    def test_enable_removes_the_task_and_writes_one_shortcut(self):
        b = self.bar
        with tempfile.TemporaryDirectory() as d:
            env, task, calls = self._env(d), {"on": True}, []

            def run(argv):
                calls.append(argv)
                if argv[1] == "/Delete":
                    task["on"] = False
                    return True
                return task["on"]

            from tests.test_win_lnk_r4 import FakeCom   # winfix-r4:lnk  the shortcut goes through COM now
            with mock.patch.object(b.support, "_backend", lambda: FakeCom()):
                self.assertTrue(b.set_autostart(True, Path(d) / "bar.py", [], "python.exe", lambda s: True, env, run))
            self.assertFalse(task["on"])
            self.assertTrue(b.support.autostart_enabled(env))

    def test_task_that_cannot_be_removed_stays_the_only_mechanism(self):
        b = self.bar
        with tempfile.TemporaryDirectory() as d:
            env = self._env(d)
            ps = mock.Mock(return_value=True)
            run = lambda argv: argv[1] == "/Query"  # noqa: E731  (delete refused: access denied)
            self.assertTrue(b.set_autostart(True, Path(d) / "bar.py", [], "python.exe", ps, env, run))
            ps.assert_not_called()
            self.assertFalse(b.support.autostart_enabled(env))

    def test_checkbox_reflects_either_mechanism_and_off_clears_both(self):
        b = self.bar
        with tempfile.TemporaryDirectory() as d:
            env, task = self._env(d), {"on": True}

            def run(argv):
                if argv[1] == "/Delete":
                    task["on"] = False
                    return True
                return task["on"]
            self.assertTrue(b.autostart_enabled(env, run))      # task alone counts
            b.support.startup_lnk(env).parent.mkdir(parents=True)
            b.support.startup_lnk(env).write_text("x", encoding="utf-8")
            self.assertFalse(b.set_autostart(False, Path(d) / "bar.py", [], "python.exe", lambda s: True, env, run))
            self.assertFalse(task["on"])
            self.assertFalse(b.support.autostart_enabled(env))


if __name__ == "__main__":
    unittest.main()
