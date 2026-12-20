"""Windows paths of the Premiere integration, exercised with a fake winreg/winsys on any OS."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "windows"))
import premiere  # noqa: E402
import premiere_smoke  # noqa: E402


class FakeReg(types.ModuleType):
    HKEY_CURRENT_USER = "HKCU"
    HKEY_LOCAL_MACHINE = "HKLM"
    REG_SZ = 1

    def __init__(self, fail=()):
        super().__init__("winreg")
        self.keys, self.fail = {}, set(fail)

    def CreateKey(self, hive, path):
        if any(f"CSXS.{v}" in path for v in self.fail):
            raise PermissionError("policy")
        reg = self
        class K:
            def __enter__(s): return path
            def __exit__(s, *a): return False
        reg.keys.setdefault((hive, path), {})
        return K()

    def SetValueEx(self, k, name, _r, _t, val):
        self.keys[("HKCU", k)][name] = val


class Win(unittest.TestCase):
    def setUp(self):  # winfix-r2: an ambient NIMBUS_DATA/NIMBUS_CEP_DIR makes the install "isolated"
        p = patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        for k in ("NIMBUS_DATA", "NIMBUS_CEP_DIR"):
            os.environ.pop(k, None)

    def test_registry_keys_cover_all_versions(self):
        reg = FakeReg()
        with patch.object(premiere, "WIN", True), patch.dict(sys.modules, {"winreg": reg}):
            self.assertEqual(premiere._allow_unsigned_panels(), [])
        for v in range(9, 17):
            self.assertEqual(reg.keys[("HKCU", rf"Software\Adobe\CSXS.{v}")]["PlayerDebugMode"], "1")

    def test_locked_registry_does_not_abort(self):
        reg = FakeReg(fail=[10])
        with patch.object(premiere, "WIN", True), patch.dict(sys.modules, {"winreg": reg}):
            self.assertEqual(premiere._allow_unsigned_panels(), [10])
        self.assertIn(("HKCU", r"Software\Adobe\CSXS.11"), reg.keys)

    def test_ext_dir_uses_appdata(self):
        with patch.object(premiere, "WIN", True), patch.dict(os.environ, {"APPDATA": r"C:\Users\n\AppData\Roaming"}):
            d = premiere.ext_dir()
        self.assertTrue(d.startswith(r"C:\Users\n\AppData\Roaming"))
        self.assertTrue(d.endswith("com.nimbus.premiere"))

    def test_window_is_premiere_checks_executable(self):
        fake = types.ModuleType("winsys")
        fake.window_exe = lambda h: {1: "Adobe Premiere Pro.exe", 2: "explorer.exe"}.get(h, "")
        with patch.object(premiere, "WIN", True), patch.dict(sys.modules, {"winsys": fake}):
            self.assertTrue(premiere.window_is_premiere({"address": "1", "class": "Premiere Pro", "title": "x"}))
            self.assertFalse(premiere.window_is_premiere({"address": "2", "class": "CabinetWClass", "title": "Premiere projects"}))
            # unknown owner: only the window class counts, never the title
            self.assertTrue(premiere.window_is_premiere({"address": "3", "class": "Premiere Pro", "title": ""}))
            self.assertFalse(premiere.window_is_premiere({"address": "3", "class": "MozillaWindowClass", "title": "Premiere Pro tips"}))
            self.assertFalse(premiere.window_is_premiere({"address": "3", "class": "CabinetWClass", "title": "Premiere projects"}))
            self.assertFalse(premiere.window_is_premiere(None))

    def test_window_is_premiere_accepts_screen_windows_entries(self):
        """Brain context passes Screen.windows() entries: 'id'/'app' keys, no 'address'."""
        seen = []
        fake = types.ModuleType("winsys")
        def exe(h):
            seen.append(h)
            return {1: "Adobe Premiere Pro.exe", 2: "explorer.exe"}.get(h, "")
        fake.window_exe = exe
        with patch.object(premiere, "WIN", True), patch.dict(sys.modules, {"winsys": fake}):
            self.assertFalse(premiere.window_is_premiere({"id": "2", "app": "CabinetWClass", "title": "Premiere projects"}))
            self.assertTrue(premiere.window_is_premiere({"id": "1", "app": "SomeClass", "title": "x"}))
            self.assertTrue(premiere.window_is_premiere({"id": "0x1", "app": "SomeClass", "title": "x"}))
        self.assertEqual(seen, [2, 1, 1])

    def test_nimbusd_premiere_front_on_windows(self):
        import nimbusd
        fake = types.ModuleType("winsys")
        fake.window_exe = lambda h: {1: "Adobe Premiere Pro.exe"}.get(h, "")
        with patch.object(nimbusd, "WIN", True), patch.object(premiere, "WIN", True), patch.dict(sys.modules, {"winsys": fake}):
            self.assertTrue(nimbusd.premiere_front({"id": "1", "app": "Premiere Pro", "title": ""}))
            self.assertFalse(nimbusd.premiere_front({"id": "2", "app": "CabinetWClass", "title": "Premiere projects"}))
            # owner unreadable: a Firefox tab titled "Premiere ..." must not count
            self.assertFalse(nimbusd.premiere_front({"id": "9", "app": "MozillaWindowClass", "title": "Premiere Pro - tutorial"}))
            self.assertFalse(nimbusd.premiere_front({"address": "9", "class": "firefox", "title": "Premiere Pro"}))

    def test_linux_window_detection_unchanged(self):
        with patch.object(premiere, "WIN", False):
            self.assertTrue(premiere.window_is_premiere({"class": "x", "title": "Adobe Premiere Pro"}))
            self.assertFalse(premiere.window_is_premiere({"class": "kitty", "title": "vim"}))

    def test_acl_grant_by_sid_then_inheritance_off(self):
        calls = []
        def fake_run(cmd, **kw):
            calls.append(cmd)
            out = '"PC\\nicolas","S-1-5-21-1-2-3-1001"\n' if cmd[0] == "whoami" else ""
            return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
        with patch("subprocess.run", fake_run):
            self.assertTrue(premiere._harden_windows_acl(r"C:\u\.nimbus"))
        icacls = [c for c in calls if c[0] == "icacls"]
        self.assertEqual(len(icacls), 2)
        self.assertIn("/grant:r", icacls[0])
        self.assertIn("*S-1-5-21-1-2-3-1001:(OI)(CI)F", icacls[0])
        self.assertIn("*S-1-5-18:(OI)(CI)F", icacls[0])
        self.assertNotIn("/inheritance:r", icacls[0])
        self.assertEqual(icacls[1][-1], "/inheritance:r")
        self.assertFalse(any("%USERNAME%" in " ".join(c) for c in calls))

    def test_acl_never_strips_inheritance_when_grant_fails(self):
        calls = []
        def fake_run(cmd, **kw):
            calls.append(cmd)
            if cmd[0] == "whoami":
                return types.SimpleNamespace(returncode=0, stdout='"D\\u","S-1-5-21-9"', stderr="")
            return types.SimpleNamespace(returncode=1332, stdout="", stderr="no mapping")
        with patch("subprocess.run", fake_run):
            self.assertFalse(premiere._harden_windows_acl("x"))
        self.assertFalse(any("/inheritance:r" in c for c in calls))

    def test_acl_skipped_when_sid_unknown_or_whoami_missing(self):
        with patch("subprocess.run", side_effect=FileNotFoundError("whoami")):
            self.assertFalse(premiere._harden_windows_acl("x"))
        calls = []
        def fake_run(cmd, **kw):
            calls.append(cmd)
            return types.SimpleNamespace(returncode=1, stdout="", stderr="")
        with patch("subprocess.run", fake_run):
            self.assertFalse(premiere._harden_windows_acl("x"))
        self.assertEqual([c[0] for c in calls], ["whoami"])

    def test_token_folder_locked_down_before_the_secret_is_written(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "sub", "premiere-token")
            order = []
            def acl(folder):
                order.append(("acl", os.path.exists(path)))
                return True
            with patch.object(premiere, "WIN", True), patch.object(premiere, "token_path", lambda: path), \
                 patch.object(premiere, "_harden_windows_acl", acl):
                t = premiere.token()
                self.assertEqual(premiere.token(), t)  # second call reads the file, no new ACL work
            self.assertEqual(order, [("acl", False)])
            self.assertGreaterEqual(len(t), 32)

    @unittest.skipUnless(os.name == "nt", "Windows only: a held-open file blocks the folder rename")
    def test_install_swap_survives_a_locked_folder_on_real_windows(self):
        with tempfile.TemporaryDirectory() as td:
            dest = os.path.join(td, "ext")
            os.makedirs(dest)
            keep = os.path.join(dest, "keep.txt")
            open(keep, "w").write("old")
            with patch.object(premiere, "ext_dir", return_value=dest), patch.object(premiere, "token", return_value="t"), \
                 patch.object(premiere, "_allow_unsigned_panels"), patch.object(premiere, "_retry", lambda f, *a, **k: f()):
                with open(keep):  # a running Premiere holding a file in the folder
                    msg = premiere.install(force=True)
            # Windows refuses the rename (rolled back, old panel intact); Wine on a Unix filesystem allows it.
            if "could not update" in msg:
                self.assertEqual(open(keep).read(), "old")
            else:
                self.assertEqual(msg, "installed")
                self.assertTrue(os.path.isfile(os.path.join(dest, ".nimbus-stamp")))
            self.assertFalse(os.path.exists(dest + ".new"))  # (.old may linger: its file is still held; next install clears it)

    def test_install_swap_rolls_back_when_replace_fails(self):
        with tempfile.TemporaryDirectory() as td:
            dest = os.path.join(td, "ext")
            os.makedirs(dest)
            open(os.path.join(dest, "keep.txt"), "w").write("old")
            real = os.replace
            def flaky(a, b):
                if a.endswith(".new"):
                    raise PermissionError("locked")
                return real(a, b)
            with patch.object(premiere, "WIN", False), patch.object(premiere, "ext_dir", return_value=dest), \
                 patch.object(premiere, "token", return_value="t"), patch.object(premiere, "_allow_unsigned_panels"), \
                 patch.object(premiere.os, "replace", flaky), patch.object(premiere, "MAC", True):
                msg = premiere.install(force=True)
            self.assertIn("could not update", msg)
            self.assertTrue(os.path.isfile(os.path.join(dest, "keep.txt")))

    def test_install_happy_path_bundles_host(self):
        with tempfile.TemporaryDirectory() as td:
            dest = os.path.join(td, "ext")
            with patch.object(premiere, "ext_dir", return_value=dest), patch.object(premiere, "token", return_value="t"), \
                 patch.object(premiere, "_allow_unsigned_panels"), patch.object(premiere, "MAC", True):
                self.assertEqual(premiere.install(), "installed")
                self.assertEqual(premiere.install(), "current")
            self.assertTrue(os.path.isfile(os.path.join(dest, ".nimbus-stamp")))
            self.assertFalse(os.path.exists(dest + ".old"))
            self.assertFalse(os.path.exists(dest + ".new"))


class Isolation(unittest.TestCase):
    def test_cep_dir_and_token_follow_the_environment(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"NIMBUS_DATA": td, "NIMBUS_CEP_DIR": os.path.join(td, "cep")}):
            self.assertEqual(premiere.ext_dir(), os.path.join(td, "cep", premiere.EXT_ID))
            self.assertEqual(premiere.token_path(), os.path.join(td, "premiere", "premiere-token"))
            self.assertEqual(premiere.TOKEN_PATH, premiere.token_path())
            t = premiere.token()
            self.assertEqual(len(t), 64)
            self.assertEqual(premiere.token(), t)
            self.assertTrue(os.path.isfile(os.path.join(td, "premiere", "premiere-token")))

    def test_nimbus_data_alone_redirects_ext_dir(self):  # winfix-r3:isolation
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"NIMBUS_DATA": td}):
            os.environ.pop("NIMBUS_CEP_DIR", None)
            for win in (True, False):
                with patch.object(premiere, "WIN", win):
                    self.assertEqual(premiere.ext_dir(), os.path.join(td, "premiere", "cep", premiere.EXT_ID))

    def test_install_writes_port_config(self):  # winfix-r3:isolation
        import json
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"NIMBUS_DATA": td}), \
             patch.object(premiere, "WIN", True), patch.object(premiere, "PORT", 9955), \
             patch.object(premiere, "_allow_unsigned_panels", return_value=[]), \
             patch.object(premiere, "host_source", return_value="//x"):
            os.environ.pop("NIMBUS_CEP_DIR", None)
            self.assertEqual(premiere.install(), "installed")
            cfg = os.path.join(premiere.ext_dir(), "config.json")
            self.assertEqual(json.load(open(cfg))["port"], 9955)
            os.remove(cfg)
            self.assertEqual(premiere.install(), "current")  # repaired without a reinstall
            self.assertEqual(json.load(open(cfg))["port"], 9955)
            with patch.object(premiere, "PORT", 9811):
                premiere.install()
            self.assertFalse(os.path.exists(cfg))

    def test_isolated_install_never_writes_registry(self):
        reg = FakeReg()
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"NIMBUS_DATA": td}), \
             patch.object(premiere, "WIN", True), patch.dict(sys.modules, {"winreg": reg}):
            self.assertEqual(premiere._allow_unsigned_panels(), [])
        self.assertEqual(reg.keys, {})

    def test_registered_app_path_may_be_quoted(self):
        with tempfile.TemporaryDirectory() as td:
            exe = os.path.join(td, "Adobe Premiere Pro.exe")
            open(exe, "w").close()

            class Reg(FakeReg):
                HKEY_LOCAL_MACHINE = "HKLM"
                def OpenKey(self, hive, path):
                    class K:
                        def __enter__(s): return s
                        def __exit__(s, *a): return False
                    return K()
                def QueryValueEx(self, k, name):
                    return (f'"{exe}"', 1)
            with patch.dict(sys.modules, {"winreg": Reg()}):
                self.assertEqual(premiere._registered_app_path(), exe)


class Smoke(unittest.TestCase):
    def test_offline_run_reports_and_exits(self):
        lines = []
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"NIMBUS_DATA": td, "NIMBUS_CEP_DIR": td}), \
             patch.object(premiere, "WIN", False), patch.object(premiere, "MAC", False):  # winfix-r2: never the real install
            code = premiere_smoke.run(offline=True, out=lines.append)
        self.assertEqual(code, 1)  # not Windows / no Premiere here
        self.assertTrue(any(l.startswith("[FAIL] Windows") for l in lines))  # the Windows-only checks fail on this OS
        self.assertFalse(any(l.startswith("[FAIL] Panel sources") or l.startswith("[FAIL] Host scripts") for l in lines))
        self.assertTrue(all(l.startswith("[SKIP]") for l in lines if "Premiere running" in l or "Panel connection" in l))
        self.assertTrue(any(l.startswith("[PASS] Panel sources") for l in lines))
        self.assertTrue(any(l.startswith("[PASS] Host scripts bundle") for l in lines))
        self.assertTrue(any("offline mode" in l for l in lines))
        self.assertTrue(lines[-1].startswith("RESULT"))

    def test_a_failing_source_check_fails_the_run(self):
        ok = [("a", lambda: (premiere_smoke.PASS, "fine"))]
        bad = [("a", lambda: (premiere_smoke.PASS, "fine")), ("b", lambda: (premiere_smoke.FAIL, "broken"))]
        lines = []
        with patch.object(premiere_smoke, "OFFLINE", ok), patch.object(premiere_smoke, "LIVE", []):
            self.assertEqual(premiere_smoke.run(offline=True, out=lines.append), 0)
        with patch.object(premiere_smoke, "OFFLINE", bad), patch.object(premiere_smoke, "LIVE", []):
            self.assertEqual(premiere_smoke.run(offline=True, out=lines.append), 1)
        self.assertIn("RESULT: 1 check(s) failed", lines[-1])


class RemoteWindows(unittest.TestCase):
    """Nimbus on one machine, Premiere on the Windows laptop: path translation and the skipped local checks."""

    def setUp(self):
        for name, value in (("HOST", "100.64.0.9"), ("PATHS", [("/mnt/DriveD/", "D:\\"), ("C:\\Share\\", "/srv/share/")])):
            p = patch.object(premiere, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_linux_prefix_to_drive_letter(self):
        self.assertEqual(premiere.map_path("/mnt/DriveD/A/b c.mp4"), "D:\\A\\b c.mp4")

    def test_windows_source_prefix_ignores_case_and_slash_direction(self):
        self.assertEqual(premiere.map_path("c:/share/clip.mov"), "/srv/share/clip.mov")
        self.assertEqual(premiere.map_path("C:\\SHARE\\sub\\clip.mov"), "/srv/share/sub/clip.mov")

    def test_unmapped_path_raises_plain_message(self):
        with self.assertRaisesRegex(premiere.PremiereError, "cannot see E:"):
            premiere.map_path("E:\\x.mp4")

    def test_install_and_exe_detection_are_skipped_for_a_remote_host(self):
        with patch.object(premiere, "WIN", True):
            self.assertEqual(premiere.app_path(), "")
            self.assertFalse(premiere.premiere_running())
            self.assertIn("not on this machine", premiere.install())

    def test_local_windows_keeps_exe_detection(self):
        with tempfile.TemporaryDirectory() as root, patch.object(premiere, "HOST", "127.0.0.1"), \
             patch.object(premiere, "WIN", True), patch.dict(os.environ, {"ProgramFiles": root, "ProgramW6432": root}):
            exe = os.path.join(root, "Adobe", "Adobe Premiere Pro 2026", premiere.PREMIERE_EXE)
            os.makedirs(os.path.dirname(exe))
            open(exe, "wb").close()
            self.assertEqual(os.path.normcase(premiere.app_path()), os.path.normcase(exe))


if __name__ == "__main__":
    unittest.main()
