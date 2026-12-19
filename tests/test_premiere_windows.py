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
        self.assertTrue(any(l.startswith("[PASS] Panel sources") for l in lines))
        self.assertTrue(any(l.startswith("[PASS] Host scripts bundle") for l in lines))
        self.assertTrue(any("offline mode" in l for l in lines))
        self.assertTrue(lines[-1].startswith("RESULT"))


if __name__ == "__main__":
    unittest.main()
