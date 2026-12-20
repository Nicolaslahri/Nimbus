"""Windows path and encoding hygiene: config folders, BOMs, retried replaces, no locale-dependent text I/O."""
import ast
import importlib
import os
import subprocess
import sys
import tempfile
import textwrap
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


def _text_io_calls(tree):
    """Yield (call, kind) for every call that decodes or encodes text with the locale code page unless it names an
    encoding: open()/Path.open()/os.fdopen() in text mode, read_text()/write_text(), and subprocess
    run/Popen/check_output/call/check_call with text=True or universal_newlines=True."""
    SUB = {"run", "Popen", "check_output", "call", "check_call"}
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        fn = n.func
        kw = {k.arg: k.value for k in n.keywords if k.arg}
        name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
        base = fn.value.id if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) else ""
        path_open = (name == "open" and isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Call)
                     and getattr(fn.value.func, "id", getattr(fn.value.func, "attr", "")) == "Path")
        # Image.open, tarfile.open and ZipFile.open are binary: only bare open(), io.open, os.fdopen and Path(...).open
        if (name == "open" and isinstance(fn, ast.Name)) or path_open or (name == "open" and base == "io") \
                or (name == "fdopen" and base == "os"):
            mode_pos = 0 if path_open else 1   # Path.open(mode) vs open(file, mode)
            mode = None
            if len(n.args) > mode_pos and isinstance(n.args[mode_pos], ast.Constant):
                mode = n.args[mode_pos].value
            if isinstance(kw.get("mode"), ast.Constant):
                mode = kw["mode"].value
            if isinstance(mode, str) and "b" in mode:
                continue
            if len(n.args) > mode_pos + 2 or "encoding" in kw:   # encoding given positionally: accept
                continue
            yield n, "open"
        elif name in ("read_text", "write_text"):
            if "encoding" in kw or len(n.args) >= (1 if name == "read_text" else 2):
                continue
            yield n, name
        elif name in SUB and base == "subprocess":
            if any(k.arg is None for k in n.keywords):
                continue   # **kwargs: cannot tell here
            texty = any(isinstance(kw.get(a), ast.Constant) and kw[a].value is True for a in ("text", "universal_newlines"))
            if texty and "encoding" not in kw:
                yield n, "subprocess"


class NoLocaleTextIO(unittest.TestCase):
    """Text-mode file and pipe I/O without an encoding uses cp1252 on Windows (garbles anything non-ASCII)."""

    def _source_files(self):
        try:
            out = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout
        except OSError:   # no git on PATH (Windows)
            out = ""
        files = [f for f in out.split() if not f.startswith("tests/")]
        if not files:   # not a git checkout: walk instead
            files = [str(p.relative_to(ROOT)) for p in ROOT.rglob("*.py") if "tests" not in p.parts and ".git" not in p.parts]
        return files

    def test_every_text_io_names_its_encoding(self):
        bad = []
        for rel in self._source_files():
            tree = ast.parse((ROOT / rel).read_text("utf-8"))
            bad += [f"{rel}:{n.lineno} ({kind})" for n, kind in _text_io_calls(tree)]
        self.assertEqual(bad, [])

    def test_guard_catches_what_it_claims(self):
        src = textwrap.dedent("""
            import subprocess, os
            from pathlib import Path
            subprocess.run(["a"], text=True, errors="replace")
            subprocess.Popen(["a"], universal_newlines=True)
            subprocess.check_output(["a"], text=True)
            os.fdopen(3, "w")
            Path("x").open()
            Path("x").open("r")
            open("f")
            open("f", "w")
            Path("x").read_text()
            Path("x").write_text("t")
            # all fine below
            subprocess.run(["a"], text=True, encoding="utf-8")
            subprocess.run(["a"], capture_output=True)
            os.fdopen(3, "wb")
            Path("x").open("rb")
            Path("x").open(encoding="utf-8")
            open("f", "rb")
            open("f", encoding="utf-8")
            Path("x").read_text("utf-8")
            Image.open("a.png")
            tarfile.open("a.tar", "r:xz")
        """)
        self.assertEqual(len(list(_text_io_calls(ast.parse(src)))), 10)


class OsName(unittest.TestCase):
    def test_single_definition(self):
        tree = ast.parse((ROOT / "nimbusd.py").read_text("utf-8"))
        self.assertEqual(len([n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "os_name"]), 1)

    def test_windows_and_linux(self):
        import nimbusd
        with mock.patch.object(sys, "platform", "win32"):
            self.assertTrue(nimbusd.os_name().startswith("Windows"))
        if os.path.exists("/etc/os-release"):
            with mock.patch.object(sys, "platform", "linux"):
                self.assertTrue(nimbusd.os_name())


class RunAction(unittest.TestCase):
    """The daemon's `run` action: UTF-8 decoding and, on Windows, the shared PowerShell wrapper."""

    def _task(self):
        import nimbusd
        t = object.__new__(nimbusd.Task)
        t.d, t.hands, t.ask_deletes, t.dry = mock.MagicMock(), mock.MagicMock(), False, False
        t.text, t.cfg, t.ask_before = "", {"ask_before": "extreme"}, "extreme"   # what the safety gate reads
        return nimbusd, t

    @unittest.skipIf(sys.platform.startswith("win"), "bash")
    def test_linux_runs_bash_and_decodes_utf8(self):
        nimbusd, t = self._task()
        with mock.patch.object(nimbusd, "WIN", False):
            out = t.act({"do": "run", "cmd": "printf 'caf\\303\\251 \\342\\202\\254'"}, [])
        self.assertEqual(out, "exit 0: caf\u00e9 \u20ac")

    def test_windows_uses_shared_powershell_argv_and_hidden_console(self):
        nimbusd, t = self._task()
        import win_proc
        seen = {}

        def fake_run(argv, **kw):
            seen["argv"], seen["kw"] = argv, kw
            return mock.Mock(stdout="ok", stderr="", returncode=0)
        with mock.patch.object(nimbusd, "WIN", True), mock.patch.object(win_proc, "WIN", True), \
                mock.patch.object(nimbusd.subprocess, "run", fake_run):
            out = t.act({"do": "run", "cmd": "Get-Date"}, [])
        self.assertEqual(out, "exit 0: ok")
        self.assertEqual(seen["argv"], win_proc.powershell_argv("Get-Date"))
        self.assertEqual(seen["argv"][0], "powershell")
        self.assertIn("OutputEncoding", seen["argv"][-1])
        self.assertTrue(seen["argv"][-1].endswith("Get-Date"))
        self.assertEqual(seen["kw"]["encoding"], "utf-8")
        self.assertEqual(seen["kw"]["creationflags"], win_proc.NO_WINDOW)


class SubprocessDecoding(unittest.TestCase):
    """quick.py helpers decode child output as UTF-8 however the daemon was started (no PYTHONUTF8, cp1252 locale)."""

    def test_sh_is_utf8_even_under_a_cp1252_locale(self):
        import quick
        real_run = subprocess.run
        seen = {}

        def spy(cmd, **kw):
            seen.update(kw)
            return real_run(cmd, **kw)
        with mock.patch.object(quick.subprocess, "run", spy):
            emit = "import sys; sys.stdout.buffer.write(b'caf\\xc3\\xa9')"
            self.assertEqual(quick.sh(sys.executable, "-c", emit), "caf\u00e9")
        self.assertEqual(seen.get("encoding"), "utf-8")

    def test_gpu_helpers_pass_encoding(self):
        import quick
        calls = []

        def fake_run(argv, **kw):
            calls.append(kw)
            return mock.Mock(stdout="NVIDIA GeForce RTX 4090, 12, 3000, 24000\n")
        with mock.patch.object(quick.shutil, "which", return_value="nvidia-smi"), mock.patch.object(quick.subprocess, "run", fake_run):
            info = quick.gpu_info()
            quick.top_users("gpu")
        self.assertEqual(info, {"name": "RTX 4090", "util": 12, "used": 3000, "total": 24000})
        self.assertTrue(calls)
        self.assertTrue(all(c.get("encoding") == "utf-8" for c in calls), calls)

    def test_top_users_parses_real_windows_nvidia_smi_output(self):
        import quick
        out = ("1234, C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe, 2048\n"
               "5678, C:\\Users\\Zo\u00eb\\AppData\\Local\\Programs\\Nimbus\\nimbus.exe, 512\n"
               "4321, [Not Found], 100\n")
        with mock.patch.object(quick, "WIN", True), mock.patch.object(quick.shutil, "which", return_value="nvidia-smi"), \
                mock.patch.object(quick.subprocess, "run", return_value=mock.Mock(stdout=out)):
            self.assertEqual(quick.top_users("gpu"), [("chrome", "2.0 GB"), ("nimbus", "512 MB"), ("[Not Found]", "100 MB")])

    def test_proc_name_without_a_backslash_and_with_forward_slashes(self):
        import quick
        with mock.patch.object(quick, "WIN", True):
            self.assertEqual(quick._proc_name(1, "chrome.exe"), "chrome")
            self.assertEqual(quick._proc_name(1, "C:/Apps/My App/tool.exe"), "tool")
            self.assertEqual(quick._proc_name(1, "[Not Found]"), "[Not Found]")
            self.assertEqual(quick._proc_name(1, ""), "")


if __name__ == "__main__":
    unittest.main()
