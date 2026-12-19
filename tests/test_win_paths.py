"""Windows path and encoding hygiene: config folders, BOMs, retried replaces, no locale-dependent text I/O."""
import ast
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class ConfigPath(unittest.TestCase):
    def setUp(self):  # winfix-r2: a real NIMBUS_DATA/CONFIG in the environment must not leak in
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        for k in ("NIMBUS_DATA", "NIMBUS_CONFIG", "NIMBUS_STATE", "NIMBUS_CACHE", "NIMBUS_VENV"):
            os.environ.pop(k, None)

    def test_updater_config_path_windows(self):
        import updater
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\x\AppData\Roaming"}):
            p = updater._config_path()
        self.assertEqual(p.name, "config.json")
        self.assertEqual(p.parent.name, "nimbus")
        self.assertIn("Roaming", str(p))

    def test_updater_config_path_linux_honours_xdg(self):
        import updater
        with mock.patch.object(sys, "platform", "linux"), mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/x/cfg"}):
            self.assertEqual(updater._config_path(), Path("/x/cfg/nimbus/config.json"))


class ReplaceRetry(unittest.TestCase):
    def test_retries_then_succeeds(self):
        import updater
        calls = []

        def flaky(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("locked")
        with mock.patch.object(updater, "WIN", True), mock.patch.object(updater.os, "replace", flaky), mock.patch.object(updater.time, "sleep"):
            updater._replace(Path("a"), Path("b"))
        self.assertEqual(len(calls), 3)

    def test_gives_up(self):
        import updater
        with mock.patch.object(updater, "WIN", True), mock.patch.object(updater.os, "replace", side_effect=PermissionError), mock.patch.object(updater.time, "sleep"):
            with self.assertRaises(PermissionError):
                updater._replace(Path("a"), Path("b"), tries=3)


class MailConfig(unittest.TestCase):
    def test_reads_config_next_to_memory_and_strips_bom(self):
        import integrations
        import memory
        with tempfile.TemporaryDirectory() as d:
            pw = os.path.join(d, "pw.txt")
            with open(pw, "wb") as f:
                f.write(b"\xef\xbb\xbfs3cret\r\n")
            with open(os.path.join(d, "config.json"), "w", encoding="utf-8-sig") as f:
                f.write('{"mail": {"user": "me@gmail.com", "password_file": %s}}' % __import__("json").dumps(pw))
            with mock.patch.object(memory, "PATH", os.path.join(d, "memory.json")):
                cfg = integrations._mail_cfg()
        self.assertEqual(cfg["password"], "s3cret")
        self.assertEqual(cfg["user"], "me@gmail.com")


class ProcName(unittest.TestCase):
    def test_windows_gpu_process_path_with_spaces(self):
        import quick
        with mock.patch.object(quick, "WIN", True):
            self.assertEqual(quick._proc_name(1, r"C:\Program Files\Google\Chrome\chrome.exe"), "chrome")


class NoLocaleTextIO(unittest.TestCase):
    """text-mode open()/read_text()/write_text() without an encoding use cp1252 on Windows."""
    FILES = ["nimbusd.py", "quick.py", "desktop.py", "winsys.py", "integrations.py", "memory.py", "updater.py", "video.py",
             "media_jobs.py", "media_tools.py", "premiere.py", "premiere_proxies.py", "premiere_sync.py", "color_grade.py",
             "scene_grade.py", "edit_recipes.py", "voice/listen.py", "windows/bar.py"]

    def test_every_text_open_names_its_encoding(self):
        bad = []
        for rel in self.FILES:
            tree = ast.parse((ROOT / rel).read_text("utf-8"))
            for n in ast.walk(tree):
                if not isinstance(n, ast.Call):
                    continue
                fn = n.func
                is_open = isinstance(fn, ast.Name) and fn.id == "open"
                is_rw = isinstance(fn, ast.Attribute) and fn.attr in ("read_text", "write_text")
                if not (is_open or is_rw):
                    continue
                mode = None
                if is_open and len(n.args) > 1 and isinstance(n.args[1], ast.Constant):
                    mode = n.args[1].value
                for k in n.keywords:
                    if k.arg == "mode" and isinstance(k.value, ast.Constant):
                        mode = k.value.value
                if mode and "b" in mode:
                    continue
                if any(k.arg == "encoding" for k in n.keywords):
                    continue
                if is_rw and len(n.args) >= (1 if fn.attr == "read_text" else 2):
                    continue
                bad.append(f"{rel}:{n.lineno}")
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
