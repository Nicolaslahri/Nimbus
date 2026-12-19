"""Windows paths of the Premiere integration, exercised with a fake winreg/winsys on any OS."""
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
            # unknown owner falls back to the class/title heuristic
            self.assertTrue(premiere.window_is_premiere({"address": "3", "class": "Premiere Pro", "title": ""}))
            self.assertFalse(premiere.window_is_premiere(None))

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


class Smoke(unittest.TestCase):
    def test_offline_run_reports_and_exits(self):
        lines = []
        code = premiere_smoke.run(offline=True, out=lines.append)
        self.assertEqual(code, 1)  # not Windows / no Premiere here
        self.assertTrue(any(l.startswith("[PASS] Panel sources") for l in lines))
        self.assertTrue(any(l.startswith("[PASS] Host scripts bundle") for l in lines))
        self.assertTrue(any("offline mode" in l for l in lines))
        self.assertTrue(lines[-1].startswith("RESULT"))


if __name__ == "__main__":
    unittest.main()
