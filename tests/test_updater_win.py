"""updater.py: Windows lock handling (retry, move aside, leftovers). The swap/rollback/recovery flow is in test_updater.py."""
import io
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))   # test_updater: the fake GitHub
import updater  # noqa: E402
import test_updater as tu  # noqa: E402


def make_zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in files.items():
            z.writestr("Nimbus-abc/" + k, v)
    return buf.getvalue()


class Resp:
    def __init__(self, data): self.data = data
    def read(self): return self.data
    def __enter__(self): return self
    def __exit__(self, *a): return False


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.root = root
        for name, val in (("ROOT", root), ("VERSION_FILE", root / ".version"), ("MANIFEST", root / ".files")):
            p = mock.patch.object(updater, name, val)
            p.start()
            self.addCleanup(p.stop)
        (root / "a.py").write_text("x = 1\n", encoding="utf-8")
        (root / ".version").write_text("old\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_replace_falls_back_to_moving_aside_on_windows(self):
        dst, src = self.root / "d.dll", self.root / "d.dll.new"
        dst.write_text("old", encoding="utf-8"); src.write_text("new", encoding="utf-8")
        calls = []
        real = os.replace
        def fake(a, b):
            calls.append((Path(a).name, Path(b).name))
            if Path(b).name == "d.dll" and Path(a).name == "d.dll.new" and len(calls) <= 6:
                raise PermissionError("in use")
            return real(a, b)
        with mock.patch.object(updater, "WIN", True), mock.patch("os.replace", fake), mock.patch("time.sleep"):
            updater._replace(src, dst)
        self.assertEqual(dst.read_text(encoding="utf-8"), "new")
        self.assertEqual((self.root / "d.dll.old").read_text(encoding="utf-8"), "old")
        (self.root / ".files").write_text("d.dll", encoding="utf-8")
        updater._cleanup_leftovers()
        self.assertFalse((self.root / "d.dll.old").exists())

    def test_non_windows_permission_error_is_not_retried(self):
        with mock.patch.object(updater, "WIN", False), mock.patch("os.replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                updater._replace(self.root / "x", self.root / "y")


class WinDefer(tu.UpdaterTests):
    """A file that stays locked is parked and swapped in at the next start (winfix-r2:updater), inside the journalled update flow."""

    def _lock(self, name):
        real = updater._replace
        self.locked = True

        def flaky(src, dst, tries=6):
            if self.locked and dst.name == name and dst.parent == self.root:
                raise PermissionError(32, "WinError 32")
            return real(src, dst, tries)
        return mock.patch.object(updater, "_replace", flaky)

    def test_locked_file_is_deferred_on_windows(self):
        v2 = self.fake.commit({"a.py": "A = 2\n", "b.txt": "b2\n"})
        with self._lock("b.txt"), mock.patch.object(updater, "WIN", True):
            self.assertEqual(self.run_update(), v2[:7], updater.LAST)
            self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 2\n")
            self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "b1\n")   # still the old one, not broken
            self.assertEqual(updater.version(), v2)
            self.assertEqual(updater._pending_list(), ["b.txt"])
            self.assertEqual(updater.apply_pending_files(), 0)             # still locked
            self.assertEqual(updater._pending_list(), ["b.txt"])
            self.locked = False
            self.assertEqual(updater.apply_pending_files(), 1)
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "b2\n")
        self.assertEqual(updater._pending_list(), [])
        self.assertFalse((self.root / updater.PENDING).exists())

    def test_rollback_drops_deferred_files(self):
        self.fake.commit({"a.py": "A = 2\n", "b.txt": "b2\n", "n.txt": "n\n"})
        real = updater._write_atomic

        def flaky(p, data, executable=False):
            if p.name == "n.txt" and "current" not in p.parts and "stage" not in p.parts:
                raise RuntimeError("disk full")   # not an OSError: those are deferred on Windows
            return real(p, data, executable)
        with self._lock("b.txt"), mock.patch.object(updater, "WIN", True), mock.patch.object(updater, "_write_atomic", flaky):
            self.assertEqual(self.run_update(), "")
        self.assertEqual(updater._pending_list(), [])
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "b1\n")
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 1\n")
        self.assertEqual(updater.version(), self.v1)


for _n in dir(tu.UpdaterTests):   # only the two tests above: the rest of the flow is test_updater.py's job
    if _n.startswith("test_") and _n not in WinDefer.__dict__:
        setattr(WinDefer, _n, None)


class VenvTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "data"
        self.src = Path(self.tmp.name) / "src"
        (self.src / "windows").mkdir(parents=True)
        (self.src / "windows" / "requirements.txt").write_text("a\n", encoding="utf-8")
        env = mock.patch.dict(os.environ, {"NIMBUS_DATA": str(self.data), "NIMBUS_VENV": "", "LOCALAPPDATA": str(self.data)})
        env.start(); self.addCleanup(env.stop)
        w = mock.patch.object(updater, "WIN", True)
        w.start(); self.addCleanup(w.stop)
        (self.data / "uv").mkdir(parents=True)
        (self.data / "uv" / "uv.exe").write_text("", encoding="utf-8")
        self.venv = self.data / "venv"
        (self.venv / "Scripts").mkdir(parents=True)
        (self.venv / "Scripts" / "python.exe").write_text("live", encoding="utf-8")
        self.calls = []
        vv = mock.patch.object(updater, "_verify_venv", return_value=True)
        self.verify = vv.start(); self.addCleanup(vv.stop)

    def run_fake(self, argv, **kw):
        self.calls.append([str(a) for a in argv])
        if "venv" in argv:  # uv venv ... <side>
            side = Path(argv[-1])
            (side / "Scripts").mkdir(parents=True)
            (side / "Scripts" / "python.exe").write_text("side", encoding="utf-8")
        return mock.Mock(returncode=self.rc if "pip" in argv else 1 if "faster_whisper" in " ".join(map(str, argv)) else 0)

    rc = 0

    def test_installs_into_side_venv_not_live(self):
        with mock.patch("subprocess.run", self.run_fake), mock.patch.object(updater, "apply_pending_venv"):
            self.assertTrue(updater._sync_packages(self.src))
        pip = [c for c in self.calls if "pip" in c][0]
        build_py = Path(pip[pip.index("--python") + 1])   # r23: a unique build dir, renamed to venv.new once complete
        self.assertTrue(build_py.parent.parent.name.startswith("venv.build-"))
        self.assertTrue((self.data / "venv.new" / "Scripts" / "python.exe").exists())
        self.assertFalse(build_py.parent.parent.exists())
        self.assertNotIn(str(self.venv / "Scripts" / "python.exe"), pip)
        self.assertEqual((self.venv / "Scripts" / "python.exe").read_text(encoding="utf-8"), "live")

    def test_honours_nimbus_venv(self):
        other = Path(self.tmp.name) / "elsewhere" / "myvenv"
        (other / "Scripts").mkdir(parents=True)
        (other / "Scripts" / "python.exe").write_text("live", encoding="utf-8")
        with mock.patch.dict(os.environ, {"NIMBUS_VENV": str(other)}), mock.patch("subprocess.run", self.run_fake), \
                mock.patch.object(updater, "apply_pending_venv"):
            self.assertTrue(updater._sync_packages(self.src))
        self.assertTrue(other.with_name("myvenv.new").exists() or other.with_name("myvenv.pending").exists())
        self.assertFalse((self.data / "venv.new").exists())

    def test_pip_failure_leaves_live_venv_and_no_side(self):
        self.rc = 1
        with mock.patch("subprocess.run", self.run_fake):
            self.assertFalse(updater._sync_packages(self.src))
        self.assertFalse((self.data / "venv.new").exists())
        self.assertFalse((self.data / "venv.pending").exists())
        self.assertEqual((self.venv / "Scripts" / "python.exe").read_text(encoding="utf-8"), "live")

    def test_swap_pending_on_next_start(self):
        real = os.replace
        busy = {"on": True}
        def fake(a, b):
            if busy["on"] and Path(a) == self.venv:
                raise PermissionError(32, "in use")  # python.exe / PySide6 DLLs loaded
            return real(a, b)
        with mock.patch("subprocess.run", self.run_fake), mock.patch("os.replace", fake):
            self.assertTrue(updater._sync_packages(self.src))
            self.assertTrue((self.data / "venv.pending").exists())       # could not swap yet
            self.assertEqual((self.venv / "Scripts" / "python.exe").read_text(encoding="utf-8"), "live")
            busy["on"] = False
            with mock.patch.object(updater, "_venv_in_use", return_value=False):
                self.assertTrue(updater.apply_pending_venv())
        self.assertEqual((self.venv / "Scripts" / "python.exe").read_text(encoding="utf-8"), "side")
        self.assertFalse((self.data / "venv.pending").exists())
        self.assertFalse((self.data / "venv.new").exists())
        self.assertFalse((self.data / "venv.old").exists())

    def test_failed_swap_restores_live_venv(self):
        real = os.replace
        def fake(a, b):
            if Path(a) == self.data / "venv.new":
                raise PermissionError("denied")
            return real(a, b)
        with mock.patch("subprocess.run", self.run_fake), mock.patch.object(updater, "apply_pending_venv"):
            updater._sync_packages(self.src)
        with mock.patch("os.replace", fake), mock.patch.object(updater, "_venv_in_use", return_value=False):
            self.assertFalse(updater.apply_pending_venv())
        self.assertEqual((self.venv / "Scripts" / "python.exe").read_text(encoding="utf-8"), "live")

    def _pending(self):  # winfix-r2:updater
        with mock.patch("subprocess.run", self.run_fake), mock.patch.object(updater, "apply_pending_venv"):
            updater._sync_packages(self.src)

    def test_no_swap_while_running_from_venv(self):  # winfix-r2:updater
        self._pending()
        fake_exe = str(self.venv / "Scripts" / "pythonw.exe")
        with mock.patch.object(updater.sys, "executable", fake_exe), mock.patch.object(updater.sys, "prefix", str(self.venv)):
            self.assertFalse(updater.apply_pending_venv())
        self.assertEqual((self.venv / "Scripts" / "python.exe").read_text(encoding="utf-8"), "live")
        self.assertTrue((self.data / "venv.pending").exists())
        self.assertFalse((self.data / "venv.old").exists())

    # ---- r23:updater  side venv held only the camera list: stage lacks the unchanged core list, concurrent builders
    def _pips(self):
        return [c[c.index("-r") + 1] for c in self.calls if "pip" in c]

    def test_stage_without_core_list_uses_installed_one(self):
        (self.src / "windows" / "requirements.txt").unlink()   # the stage holds only the lists the update changed
        (self.src / "windows" / "requirements-camera.txt").write_text("cv\n", encoding="utf-8")
        def run(argv, **kw):
            if "cv2" in " ".join(map(str, argv)):
                self.calls.append([str(a) for a in argv]); return mock.Mock(returncode=0)
            return self.run_fake(argv, **kw)
        with mock.patch("subprocess.run", run), mock.patch.object(updater, "apply_pending_venv"):
            self.assertTrue(updater._sync_packages(self.src))
        pips = self._pips()
        self.assertEqual(pips[0], str(updater.ROOT / "windows" / "requirements.txt"))   # core first, from the live copy
        self.assertIn(str(self.src / "windows" / "requirements-camera.txt"), pips)

    def test_no_core_list_anywhere_builds_nothing(self):
        (self.src / "windows" / "requirements.txt").unlink()
        with mock.patch("subprocess.run", self.run_fake), mock.patch.object(updater, "ROOT", Path(self.tmp.name) / "none"):
            self.assertFalse(updater._sync_packages(self.src))
        self.assertEqual(self.calls, [])
        self.assertFalse((self.data / "venv.pending").exists())

    def test_failed_import_check_never_goes_pending(self):
        self.verify.return_value = False
        with mock.patch("subprocess.run", self.run_fake):
            self.assertFalse(updater._sync_packages(self.src))
        self.assertEqual(list(self.data.glob("venv.*")), [])
        self.assertEqual((self.venv / "Scripts" / "python.exe").read_text(encoding="utf-8"), "live")

    def test_swap_refused_when_side_venv_fails_check(self):
        self._pending()
        self.verify.return_value = False
        with mock.patch.object(updater, "_venv_in_use", return_value=False):
            self.assertFalse(updater.apply_pending_venv())
        self.assertEqual((self.venv / "Scripts" / "python.exe").read_text(encoding="utf-8"), "live")
        self.assertFalse((self.data / "venv.new").exists())
        self.assertFalse((self.data / "venv.pending").exists())

    def test_lock_held_by_live_process_blocks_sync_and_swap(self):
        self._pending()
        lock = self.data / "venv.lock"
        lock.write_text(str(os.getppid()), encoding="utf-8")   # a live other process
        with mock.patch.object(updater, "LOCK_WAIT", 0), mock.patch("subprocess.run", self.run_fake), \
                mock.patch.object(updater, "_venv_in_use", return_value=False):
            self.assertFalse(updater._sync_packages(self.src))
            self.assertFalse(updater.apply_pending_venv())
        self.assertTrue((self.data / "venv.new").exists())           # the other builder's work is untouched
        self.assertEqual((self.venv / "Scripts" / "python.exe").read_text(encoding="utf-8"), "live")

    def test_lock_of_dead_process_is_taken_over_and_released(self):
        lock = self.data / "venv.lock"
        lock.write_text("2147483000", encoding="utf-8")
        with mock.patch("subprocess.run", self.run_fake), mock.patch.object(updater, "apply_pending_venv"):
            self.assertTrue(updater._sync_packages(self.src))
        self.assertFalse(lock.exists())

    def test_no_swap_while_other_process_uses_venv(self):  # winfix-r2:updater
        self._pending()
        proc = mock.Mock(info={"pid": -5, "exe": str(self.venv / "Scripts" / "python.exe"), "cmdline": []})
        fake_psutil = mock.Mock(process_iter=lambda attrs: [proc], Error=Exception)
        with mock.patch.dict(sys.modules, {"psutil": fake_psutil}):
            self.assertFalse(updater.apply_pending_venv())
            proc.info["exe"] = r"C:\\other\\python.exe"
            self.assertTrue(updater.apply_pending_venv())
        self.assertEqual((self.venv / "Scripts" / "python.exe").read_text(encoding="utf-8"), "side")

    def test_unknown_process_state_does_not_swap(self):  # winfix-r2:updater
        self._pending()
        with mock.patch.dict(sys.modules, {"psutil": None}), mock.patch("subprocess.run", side_effect=OSError):
            self.assertFalse(updater.apply_pending_venv())
        self.assertEqual((self.venv / "Scripts" / "python.exe").read_text(encoding="utf-8"), "live")

    def test_stale_venv_old_cleaned(self):  # winfix-r2:updater
        (self.data / "venv.old" / "Scripts").mkdir(parents=True)
        with mock.patch.object(updater, "_venv_in_use", return_value=False):
            updater.apply_pending_venv()
        self.assertFalse((self.data / "venv.old").exists())

    def test_prelaunch_runs_swap_from_base_python(self):  # winfix-r2:updater
        self._pending()
        base = self.data / "base"
        base.mkdir()
        (base / "python.exe").write_text("", encoding="utf-8")
        (self.venv / "pyvenv.cfg").write_text(f"home = {base}\n", encoding="utf-8")
        seen = []
        def run(argv, **kw):
            seen.append(argv)
            return mock.Mock(stdout="venv: True | files: 0\n")
        self.assertTrue(updater.prelaunch(run))
        self.assertEqual(seen[0][0], str(base / "python.exe"))
        self.assertIn("--apply-pending", seen[0])

    def test_apply_pending_runs_isolated_for_real(self):  # winfix-r3:updater
        """The real `python -I updater.py --apply-pending` (what prelaunch runs): -I drops the script dir from sys.path."""
        import subprocess
        out = Path(self.tmp.name) / "relaunched.txt"
        marker = Path(self.tmp.name) / "m.py"
        marker.write_text(f"open({str(out)!r}, 'w').write('ok')\n", encoding="utf-8")
        env = dict(os.environ, NIMBUS_DATA=str(self.data), PYTHONPATH="")
        r = subprocess.run([sys.executable, "-I", str(Path(updater.__file__).resolve()), "--apply-pending",
                            "--wait-pid", "999999", "--", sys.executable, str(marker)],
                           capture_output=True, text=True, timeout=60, cwd=self.tmp.name, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("ModuleNotFoundError", r.stderr)
        self.assertIn("venv:", r.stdout)
        import time
        for _ in range(50):
            if out.exists():
                break
            time.sleep(0.1)
        self.assertEqual(out.read_text(encoding="utf-8"), "ok")

    def test_venv_in_use_ignores_own_commandline(self):  # winfix-r4:updater
        """The detached swapper's own argv holds the venv python path (relaunch argv); that must not count as 'in use'."""
        import subprocess
        try:
            import psutil  # noqa: F401
        except ImportError:
            self.skipTest("psutil missing")
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import updater; from pathlib import Path; "
                "print('INUSE', updater._venv_in_use(Path(sys.argv[2])))")
        v = Path(self.tmp.name) / "vv"
        v.mkdir()
        relaunch = str(v / "Scripts" / "pythonw.exe")
        env = dict(os.environ, NIMBUS_DATA=str(self.data))
        r = subprocess.run([sys.executable, "-I", "-c", code, str(Path(updater.__file__).resolve().parent), str(v), "--", relaunch],
                           capture_output=True, text=True, timeout=60, env=env)
        self.assertIn("INUSE False", r.stdout, r.stderr)

    def test_powershell_fallback_matches_exe_only(self):  # winfix-r4:updater
        v = self.venv
        mine = "".join(f"{pid}|{v / 'Scripts' / 'python.exe'}\n" for pid in updater._own_pids())
        self.assertFalse(updater._paths_use_venv(mine, v))          # own + parent pid skipped
        self.assertFalse(updater._paths_use_venv("4242|C:\\Python312\\python.exe\n4243|\n", v))
        self.assertTrue(updater._paths_use_venv(f"4242|{v / 'Scripts' / 'pythonw.exe'}\n", v))

    def test_no_prelaunch_and_deferred_swap_are_logged(self):  # winfix-r4:updater
        self._pending()
        log = Path(self.tmp.name) / "r4.log"
        with mock.patch.object(updater.win_store, "log_path", return_value=str(log)):
            with mock.patch.dict(os.environ, {"NIMBUS_NO_PRELAUNCH": "1"}):
                self.assertFalse(updater.prelaunch(lambda *a, **k: 1 / 0, relaunch=["x"]))
            with mock.patch.object(updater, "_venv_in_use", return_value=True):
                self.assertFalse(updater.apply_pending_venv())
        txt = log.read_text(encoding="utf-8")
        self.assertIn("NIMBUS_NO_PRELAUNCH", txt)
        self.assertIn("still in use", txt)

    def test_prelaunch_handoff_for_bar_in_venv(self):  # winfix-r3:updater
        self._pending()
        base = self.data / "base"
        base.mkdir()
        (base / "python.exe").write_text("", encoding="utf-8")
        (self.venv / "pyvenv.cfg").write_text(f"home = {base}\n", encoding="utf-8")
        seen = []
        self.assertTrue(updater.prelaunch(lambda argv, **kw: seen.append((argv, kw)), relaunch=["pythonw", "bar.py"]))
        argv, kw = seen[0]
        self.assertEqual(argv[-3:], ["--", "pythonw", "bar.py"])
        self.assertIn("--wait-pid", argv)
        self.assertEqual(kw["env"]["NIMBUS_NO_PRELAUNCH"], "1")
        with mock.patch.dict(os.environ, {"NIMBUS_NO_PRELAUNCH": "1"}):
            self.assertFalse(updater.prelaunch(lambda *a, **k: seen.append(1), relaunch=["x"]))
        self.assertEqual(len(seen), 1)

    def test_uninstall_removes_side_venv_files(self):  # winfix-r3:updater
        root = Path(updater.__file__).resolve().parent / "windows"
        iss = (root / "nimbus.iss").read_text(encoding="utf-8")
        ps = (root / "install.ps1").read_text(encoding="utf-8")
        for suffix in ("venv.new", "venv.old", "venv.pending"):
            self.assertIn("nimbus\\" + suffix, iss)
            self.assertIn(suffix.replace("venv", "$Venv"), ps)
        bar = (root / "bar.py").read_text(encoding="utf-8")
        self.assertLess(bar.index("prelaunch("), bar.index("from PySide6"))


if __name__ == "__main__":
    unittest.main()
