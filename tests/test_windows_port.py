"""The Windows port, tested on Linux: Windows APIs are replaced by fakes, the installer scripts are checked as text.

Nothing here needs Windows. What a real Windows machine adds (the real Win32 calls) is covered by the CI job in
.github/workflows/windows.yml.
"""
import asyncio
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import types
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "windows"))

import desktop  # noqa: E402
import updater  # noqa: E402
import winsys  # noqa: E402


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------- installer scripts (text checks)

class InstallScripts(unittest.TestCase):
    def test_get_ps1_bypasses_execution_policy_and_never_exits(self):
        s = read("windows/get.ps1")
        # a default Windows account refuses to run .ps1 files; `exit` under `irm | iex` closes the user's window
        self.assertIn("-ExecutionPolicy Bypass", s)
        self.assertNotRegex(s, r"(?m)^\s*exit\b")
        self.assertIn("UTF8Encoding($false)", s)

    def test_install_ps1_sets_script_scope_flag_from_inside_do_it(self):
        s = read("windows/install.ps1")
        self.assertIn("$script:ClaudeNew = $true", s)
        self.assertNotRegex(s, r"(?m)^\s*\$ClaudeNew = \$true")

    def test_install_ps1_quotes_paths_in_the_generated_task_script(self):
        s = read("windows/install.ps1")
        self.assertIn("-Execute '$PywQ'", s)
        self.assertIn("-WorkingDirectory '$RepoQ'", s)

    def test_powershell_scripts_have_balanced_brackets(self):
        for rel in ("windows/install.ps1", "windows/get.ps1"):
            s = re.sub(r"(?s)<#.*?#>", "", read(rel))
            s = re.sub(r"(?m)#.*$", "", s)  # comments (a rough strip: good enough for bracket counting)
            for a, b in ("{}", "()"):
                # the elevated-task here-string holds generated text with `$(...)`, which is balanced too
                self.assertEqual(s.count(a), s.count(b), f"{rel}: {a}{b}")

    def test_iss_uninstall_command_has_balanced_braces(self):
        iss = read("windows/nimbus.iss")
        line = next(x for x in iss.splitlines() if "RunOnceId: \"StopNimbus\"" in x)
        params = re.search(r'Parameters: "(.*)"; Flags', line).group(1)
        params = params.replace("{app}", "APP").replace("{{", "{")  # Inno: `{{` is a literal `{`, `}` needs no escape
        self.assertEqual(params.count("{"), params.count("}"), params)
        self.assertIn("python*", params)          # only Nimbus's Python processes ...
        self.assertIn("$PID", params)             # ... and never this PowerShell itself (its command line names {app})

    def test_iss_excludes_nested_pycache(self):
        iss = read("windows/nimbus.iss")
        self.assertIn("*\\__pycache__\\*", iss)

    def test_iss_files_exist(self):
        iss = read("windows/nimbus.iss")
        self.assertTrue((ROOT / "windows" / "nimbus.ico").exists())
        self.assertIn("SetupIconFile=nimbus.ico", iss)
        self.assertIn("install.ps1", iss)
        self.assertTrue((ROOT / "windows" / "install.ps1").exists())

    def test_requirements_cover_winsys_imports(self):
        reqs = read("windows/requirements.txt").lower()
        for pkg in ("pycaw", "comtypes", "psutil", "pyvda", "monitorcontrol", "winrt-windows.media.control",
                    "winrt-windows.devices.radios", "pillow"):
            self.assertIn(pkg, reqs)


# ---------------------------------------------------------------- updater

class FakeOs:
    """Just enough of `os` for updater.config_path / _sync_packages to believe it runs on Windows."""

    def __init__(self, name, environ):
        self.name, self.environ = name, environ


class UpdaterTests(unittest.TestCase):
    def test_config_path_follows_appdata_on_windows(self):
        with mock.patch.object(updater, "os", FakeOs("nt", {"APPDATA": "/appdata"})):
            self.assertEqual(updater.config_path(), Path("/appdata/nimbus/config.json"))
        with mock.patch.object(updater, "os", FakeOs("posix", {"XDG_CONFIG_HOME": "/xdg"})):
            self.assertEqual(updater.config_path(), Path("/xdg/nimbus/config.json"))

    def test_version_ignores_utf8_bom_from_powershell(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / ".version"
            f.write_bytes(b"\xef\xbb\xbfabc123\r\n")
            with mock.patch.object(updater, "VERSION_FILE", f):
                self.assertEqual(updater.version(), "abc123")
            with mock.patch.object(updater, "VERSION_FILE", Path(t) / "missing"):
                self.assertEqual(updater.version(), "")

    def _zip(self, files: dict) -> bytes:
        bio = io.BytesIO()
        with zipfile.ZipFile(bio, "w") as z:
            for name, data in files.items():
                z.writestr("Nimbus-abc/" + name, data)
        return bio.getvalue()

    def _apply(self, root: Path, blob: bytes, sha="deadbeef"):
        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with mock.patch.object(updater, "ROOT", root), mock.patch.object(updater, "VERSION_FILE", root / ".version"), \
                mock.patch.object(updater, "MANIFEST", root / ".files"), \
                mock.patch.object(updater.urllib.request, "urlopen", lambda *a, **k: Resp(blob)), \
                mock.patch.object(updater, "_sync_packages") as sync:
            updater._apply_copy(sha, "x/y")
            return sync

    def test_apply_copy_writes_files_manifest_and_removes_deleted(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / "old.py").write_text("x")
            (root / "windows" / "fonts").mkdir(parents=True)
            (root / "windows" / "fonts" / "keep.ttf").write_text("font")
            (root / ".files").write_text("old.py\nwindows/fonts/keep.ttf\n", encoding="utf-8")
            blob = self._zip({"a.py": "print(1)", "windows/requirements.txt": "pillow",
                              "docs/skip.png": "x", "unicode-é.txt": "é"})
            sync = self._apply(root, blob)
            self.assertEqual((root / "a.py").read_text(), "print(1)")
            self.assertFalse((root / "old.py").exists())            # deleted upstream
            self.assertTrue((root / "windows/fonts/keep.ttf").exists())  # installer-made files stay
            self.assertFalse((root / "docs").exists())              # web images are not installed
            self.assertFalse(list(root.rglob("*.new")))             # no temp files left
            self.assertEqual((root / ".version").read_text().strip(), "deadbeef")
            names = (root / ".files").read_text(encoding="utf-8").split("\n")
            self.assertIn("unicode-é.txt", names)
            sync.assert_called_once()  # requirements.txt appeared: packages are synced

    def test_apply_copy_cleans_up_when_a_file_is_in_use(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            blob = self._zip({"a.py": "1"})
            real = os.replace

            def locked(src, dst):
                raise PermissionError(13, "in use")
            with mock.patch.object(updater.os, "replace", locked):
                with self.assertRaises(PermissionError):
                    self._apply(root, blob)
            self.assertFalse(list(root.rglob("*.new")))
            self.assertFalse((root / ".version").exists())  # not marked as updated: the next check retries
            self.assertIs(os.replace, real)

    def test_sync_packages_hides_windows_and_survives_failures(self):
        with tempfile.TemporaryDirectory() as t:
            data = Path(t) / "nimbus"
            (data / "uv").mkdir(parents=True)
            (data / "venv" / "Scripts").mkdir(parents=True)
            (data / "uv" / "uv.exe").write_text("")
            (data / "venv" / "Scripts" / "python.exe").write_text("")
            root = Path(t) / "app"
            (root / "windows").mkdir(parents=True)
            (root / "windows" / "requirements.txt").write_text("pillow")
            calls = []

            def run(cmd, **kw):
                calls.append((cmd, kw))
                if "-c" in cmd:
                    raise subprocess.TimeoutExpired(cmd, 1)  # the voice probe hangs: treated as "no voice"
                return types.SimpleNamespace(returncode=0)
            with mock.patch.object(updater, "os", FakeOs("nt", {"LOCALAPPDATA": t})), \
                    mock.patch.object(updater, "ROOT", root), mock.patch.object(updater, "NO_WINDOW", 0x08000000), \
                    mock.patch.object(updater.subprocess, "run", run):
                updater._sync_packages()
            self.assertEqual(len(calls), 2)
            for _cmd, kw in calls:
                self.assertEqual(kw.get("creationflags"), 0x08000000)  # pythonw has no console: no window may flash up
            self.assertIn("pip", calls[1][0])


# ---------------------------------------------------------------- desktop.py, Windows branches

class FakeUser32:
    def __init__(self, fg=100, iconic=False):
        self.fg, self.iconic, self.calls = fg, iconic, []

    def GetForegroundWindow(self):
        return self.fg

    def IsIconic(self, h):
        return self.iconic

    def ShowWindow(self, h, how):
        self.calls.append(("ShowWindow", h, how))
        return 1

    def SetForegroundWindow(self, h):
        self.calls.append(("SetForegroundWindow", h))
        return 0  # refused: the caller is not the foreground program

    def SwitchToThisWindow(self, h, alt):
        self.calls.append(("SwitchToThisWindow", h, alt))
        self.fg = h

    def PostMessageW(self, h, msg, w, l):
        self.calls.append(("PostMessageW", h, msg))
        return 1


class DesktopWindows(unittest.TestCase):
    def test_own_pids_include_the_bar_from_the_environment(self):
        with mock.patch.dict(os.environ, {"NIMBUS_BAR_PID": "4242"}):
            p = desktop.own_pids()
        self.assertTrue({os.getpid(), os.getppid(), 4242} <= p)
        with mock.patch.dict(os.environ, {"NIMBUS_BAR_PID": "junk"}):
            self.assertEqual(desktop.own_pids(), {os.getpid(), os.getppid()})

    def test_focus_window_does_not_unmaximise_and_forces_the_switch(self):
        u = FakeUser32()
        with mock.patch.object(desktop, "SESSION", "windows"), \
                mock.patch.object(desktop, "_win", lambda: types.SimpleNamespace(u=u)):
            desktop.focus_window("555")
        names = [c[0] for c in u.calls]
        self.assertNotIn("ShowWindow", names)            # SW_RESTORE would un-maximise a maximised window
        self.assertIn("SwitchToThisWindow", names)       # SetForegroundWindow was refused: the fallback ran
        u2 = FakeUser32(iconic=True)
        with mock.patch.object(desktop, "SESSION", "windows"), \
                mock.patch.object(desktop, "_win", lambda: types.SimpleNamespace(u=u2)):
            desktop.focus_window("555")
        self.assertIn(("ShowWindow", 555, 9), u2.calls)  # a minimised window is restored

    def test_close_targets_the_users_window_not_the_bar(self):
        u = FakeUser32(fg=100)  # 100 is Nimbus's own bar (it has the keyboard)
        with mock.patch.object(desktop, "_win", lambda: types.SimpleNamespace(u=u)), \
                mock.patch.object(winsys, "top_window", lambda: 777):
            desktop._win_dispatch("hl.dsp.window.close()")
        self.assertEqual(u.calls, [("PostMessageW", 777, 0x0010)])

    def test_win_vk_names(self):
        self.assertEqual(desktop._win_vk("ctrl"), (0x11, False))
        self.assertEqual(desktop._win_vk("Page_Down"), (0x22, False))
        self.assertEqual(desktop._win_vk("F5"), (0x74, False))
        self.assertEqual(desktop._win_vk("a"), (0x41, False))
        self.assertEqual(desktop._win_vk("7"), (0x37, False))
        with self.assertRaises(ValueError):
            desktop._win_vk("nonsense")

    def test_open_command_shapes(self):
        with mock.patch.object(desktop.shutil, "which", lambda n: None), \
                mock.patch.object(desktop, "_win_start_menu", lambda: [("visual studio code", r"C:\sm\Visual Studio Code.lnk")]), \
                mock.patch.object(desktop, "_win_folder", lambda k: r"C:\Users\me\Downloads"):
            oc = desktop._win_open_command
            self.assertEqual(oc("example.com/x"), "xdg-open 'https://example.com/x'")
            self.assertEqual(oc("downloads"), r"xdg-open 'C:\Users\me\Downloads'")
            self.assertEqual(oc("spotify"), 'start "" "spotify:"')
            self.assertEqual(oc("code"), 'start "" "C:\\sm\\Visual Studio Code.lnk"')
            self.assertEqual(oc("edge"), 'start "" "msedge"')
            with self.assertRaises(ValueError):
                oc('calc" & del x')  # nothing the user said ends up unquoted in a shell command

    def test_win_exec_routes_links_through_startfile(self):
        opened = []
        with mock.patch.object(os, "startfile", opened.append, create=True):
            desktop._win_exec(r"xdg-open 'C:\Users\O'Brien\a b.txt'")
        self.assertEqual(opened, [r"C:\Users\O'Brien\a b.txt"])

    def test_folder_prefers_known_folders_and_desktop_csidl_is_a_real_folder(self):
        self.assertEqual(desktop._WIN_CSIDL["DESKTOP"], 0x10)  # CSIDL_DESKTOPDIRECTORY; 0 is the virtual root
        with tempfile.TemporaryDirectory() as t:
            with mock.patch.object(winsys, "known_folder", lambda n: t if n == "downloads" else ""):
                self.assertEqual(desktop._win_folder("DOWNLOAD"), t)


# ---------------------------------------------------------------- winsys.py

class FakeSession:
    source_app_user_model_id = "Spotify.exe"

    def __init__(self, stamp):
        pl = types.SimpleNamespace
        self._tl = pl(end_time=timedelta(seconds=200), start_time=timedelta(0), position=timedelta(seconds=10),
                      last_updated_time=stamp)
        self._pb = pl(playback_status=4, controls=pl(is_shuffle_enabled=True, is_repeat_enabled=True),
                      is_shuffle_active=False, auto_repeat_mode=None)

    async def try_get_media_properties_async(self):
        return types.SimpleNamespace(title="T", artist="A", album_title="B", thumbnail=None)

    def get_playback_info(self):
        return self._pb

    def get_timeline_properties(self):
        return self._tl


class WinsysTests(unittest.TestCase):
    def test_ps_encodes_script_and_hides_the_window(self):
        seen = {}

        def run(cmd, **kw):
            seen.update(cmd=cmd, kw=kw)
            return subprocess.CompletedProcess(cmd, 0, b"  hi \r\n", b"")
        with mock.patch.object(winsys.subprocess, "run", run), mock.patch.object(winsys.shutil, "which", lambda n: None):
            r = winsys.ps("Write-Output 1")
        self.assertEqual(r.stdout, "hi")
        self.assertEqual(seen["kw"]["creationflags"], winsys.NO_WINDOW)
        enc = seen["cmd"][seen["cmd"].index("-EncodedCommand") + 1]
        import base64
        self.assertIn("Write-Output 1", base64.b64decode(enc).decode("utf-16-le"))

    def test_known_folder_falls_back_to_home(self):
        # No Windows API on this machine: the call fails and the plain ~/Name path is used
        self.assertEqual(winsys.known_folder("downloads"), os.path.join(winsys.HOME, "Downloads"))

    def test_app_name(self):
        self.assertEqual(winsys._app_name("SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify")[0], "spotify")
        self.assertEqual(winsys._app_name("Chrome")[1], "Chrome")
        self.assertEqual(winsys._app_name("")[0], "player")

    def test_media_position_survives_a_naive_timestamp(self):
        naive = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=5)
        d = asyncio.run(winsys._describe(FakeSession(naive), True, False))
        self.assertGreaterEqual(d["pos"], 14.0)  # 10 s + the 5 s since it was true, not stuck at 0
        aware = datetime.now().astimezone() - timedelta(seconds=5)
        d = asyncio.run(winsys._describe(FakeSession(aware), True, False))
        self.assertGreaterEqual(d["pos"], 14.0)
        self.assertEqual((d["title"], d["status"], d["len"]), ("T", "Playing", 200.0))

    def test_sleep_really_sleeps(self):
        self.assertNotIn("rundll32.exe", winsys.POWER["sleep"])  # rundll32 SetSuspendState hibernates when it can
        self.assertIs(winsys.POWER["suspend"], winsys.POWER["sleep"])
        self.assertEqual(winsys.POWER["shut down"], ["shutdown", "/s", "/t", "0"])
        self.assertIs(winsys.POWER["shutdown"], winsys.POWER["shut down"])

    def test_top_window_skips_nimbus_even_when_the_bar_is_a_grandparent(self):
        wins = [{"address": "10", "class": "Qt6", "title": "Nimbus", "recent": 0},
                {"address": "11", "class": "Progman", "title": "", "recent": 1},
                {"address": "12", "class": "Chrome_WidgetWin_1", "title": "Docs", "recent": 2},
                {"address": "13", "class": "Notepad", "title": "x", "recent": 3}]
        pids = {10: 4242, 12: 900, 13: 901}  # 4242 is the bar's pid, passed down by the bar
        with mock.patch.dict(os.environ, {"NIMBUS_BAR_PID": "4242"}), \
                mock.patch.object(desktop, "list_windows", lambda: wins), \
                mock.patch.object(winsys, "window_pid", lambda h: pids[h]):
            self.assertEqual(winsys.top_window(), 12)

    def test_window_exe_is_lower_case(self):
        class K:
            def OpenProcess(self, *a):
                return 1

            def QueryFullProcessImageNameW(self, h, flags, buf, size):
                buf.value = r"C:\Users\me\AppData\Roaming\Spotify\Spotify.exe"
                return 1

            def CloseHandle(self, h):
                return 1
        fake = types.SimpleNamespace(k=K(), w=types.SimpleNamespace(DWORD=lambda n: types.SimpleNamespace(value=n)))
        with mock.patch.object(winsys, "api", lambda: fake), mock.patch.object(winsys, "window_pid", lambda h: 5), \
                mock.patch.object(winsys.ctypes, "byref", lambda x: x), \
                mock.patch.object(winsys.os.path, "basename", lambda p: p.split("\\")[-1]):
            self.assertEqual(winsys.window_exe(1), "spotify.exe")

    def test_set_brightness_laptop_panel(self):
        scripts = []

        def ps(script, **kw):
            scripts.append(script)
            return types.SimpleNamespace(returncode=0, stdout="50", stderr="")
        with mock.patch.object(winsys, "ps", ps):
            self.assertEqual(winsys.set_brightness("up"), "Brightness 60%")
            self.assertEqual(winsys.set_brightness("max"), "Brightness 100%")
            self.assertEqual(winsys.set_brightness("20%"), "Brightness 20%")
        self.assertIn("Brightness=[byte]60", scripts[1])

    def test_dnd_toggles_the_toast_switch(self):
        store = {}

        class Key:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        fake = types.SimpleNamespace(HKEY_CURRENT_USER=1, REG_DWORD=4, CreateKey=lambda *a: Key(),
                                     QueryValueEx=lambda k, n: (store[n], 4) if n in store else (_ for _ in ()).throw(OSError()),
                                     SetValueEx=lambda k, n, r, t, v: store.__setitem__(n, v))
        with mock.patch.dict(sys.modules, {"winreg": fake}):
            self.assertIn("Do not disturb on", winsys.dnd(None))
            self.assertEqual(store["ToastEnabled"], 0)
            self.assertIn("off", winsys.dnd(None))
            self.assertEqual(store["ToastEnabled"], 1)

    def test_audio_outputs_reads_active_devices(self):
        FN, IF = winsys._FN, winsys._IF

        class Cm:
            def __init__(self, v=None):
                self.v = v

            def __enter__(self):
                return self.v

            def __exit__(self, *a):
                return False
        tree = {"{aaa}": {"state": 1, "props": [(f"{FN},2".upper(), "Speakers", 1), (f"{IF},6", "Realtek", 1)]},
                "{bbb}": {"state": 8, "props": []}}

        def open_key(parent, path):
            if isinstance(parent, int):
                return Cm("root")
            if path.endswith("\\Properties"):
                return Cm(path.split("\\")[0])
            return Cm(path)
        fake = types.SimpleNamespace(
            HKEY_LOCAL_MACHINE=0, REG_SZ=1, OpenKey=open_key,
            QueryInfoKey=lambda k: (len(tree), len(tree.get(k, {}).get("props", [])) if k in tree else 0),
            EnumKey=lambda k, i: list(tree)[i],
            QueryValueEx=lambda k, n: (tree[k.v if hasattr(k, "v") else k]["state"], 4))
        # open_key hands out context managers whose value is the key name; adapt QueryValueEx/EnumValue to that
        fake.QueryValueEx = lambda k, n: (tree[k]["state"], 4)
        fake.EnumValue = lambda k, j: (tree[k]["props"][j][0], tree[k]["props"][j][1], tree[k]["props"][j][2])
        with mock.patch.dict(sys.modules, {"winreg": fake}):
            out = winsys.audio_outputs()
        self.assertEqual(out, [("{0.0.0.00000000}.{aaa}", "Speakers (Realtek)")])

    def test_search_files_finds_by_name(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "sub").mkdir()
            (Path(t) / "sub" / "Budget 2026.xlsx").write_text("x")
            (Path(t) / "node_modules").mkdir()
            (Path(t) / "node_modules" / "budget.js").write_text("x")
            with mock.patch.object(winsys, "known_folder", lambda n: t if n == "documents" else os.path.join(t, "none")):
                hits = winsys.search_files("budget")
            self.assertEqual([os.path.basename(h) for h in hits], ["Budget 2026.xlsx"])

    def test_toast_passes_text_through_the_environment_not_the_script(self):
        seen = {}

        def popen(cmd, **kw):
            seen.update(cmd=cmd, env=kw["env"])
        with mock.patch.object(winsys.subprocess, "Popen", popen), mock.patch.object(winsys.shutil, "which", lambda n: None):
            winsys.toast("it's \"quoted\"", "<b>&</b>")
        import base64
        script = base64.b64decode(seen["cmd"][-1]).decode("utf-16-le")
        self.assertNotIn("quoted", script)
        self.assertEqual(seen["env"]["NIMBUS_TITLE"], "it's \"quoted\"")

    def test_local_ip_never_raises(self):
        with mock.patch.object(winsys.socket, "socket", side_effect=OSError("no network")):
            with self.assertRaises(OSError):  # socket() itself failing is the caller's problem ...
                winsys.local_ip()

        class S:
            def settimeout(self, t):
                pass

            def connect(self, a):
                raise OSError("unreachable")

            def close(self):
                pass
        with mock.patch.object(winsys.socket, "socket", lambda *a: S()):
            self.assertEqual(winsys.local_ip(), "?")  # ... but an unreachable network just gives "?"


# ---------------------------------------------------------------- windows/bar.py

try:
    import PySide6  # noqa: F401
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class BarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
        import bar
        cls.bar = bar

    def test_build_qml_copies_every_component_the_bar_uses(self):
        bar = self.bar
        with tempfile.TemporaryDirectory() as t:
            qml = bar.build_qml(Path(t))
            self.assertTrue(qml.exists())
            have = {p.stem for p in Path(t).glob("*.qml")}
        used = set(re.findall(r"\b([A-Z][A-Za-z]+)\s*\{", (ROOT / "windows/bar.qml").read_text(encoding="utf-8")))
        shell = {p.stem for p in (ROOT / "shell").glob("*.qml")}
        # every shell component bar.qml names, and the ones those components name in turn, must have been copied
        need = set()
        todo = [n for n in used if n in shell]
        while todo:
            n = todo.pop()
            if n in need:
                continue
            need.add(n)
            src = (ROOT / "shell" / f"{n}.qml").read_text(encoding="utf-8")
            todo += [m for m in re.findall(r"\b([A-Z][A-Za-z]+)\s*\{", src) if m in shell]
        self.assertEqual(sorted(need - have), [])

    def test_child_gets_the_bar_pid_and_survives_a_locked_log(self):
        bar = self.bar
        got = []
        with tempfile.TemporaryDirectory() as t:
            data = Path(t)
            (data / "c-errors.log").write_bytes(b"x" * 1_100_000)  # big enough to be rotated
            real_replace = os.replace

            def locked(src, dst):  # Windows refuses to rename a log that another handle still has open
                raise PermissionError(13, "sharing violation")
            code = "import os,sys,json; print(json.dumps({'pid': os.environ['NIMBUS_BAR_PID'], 'utf8': os.environ['PYTHONUTF8']})); sys.stdout.flush()"
            with mock.patch.object(bar, "DATA", data), mock.patch.object(bar.os, "replace", locked):
                c = bar.Child("c", [sys.executable, "-c", code], got.append, retries=1)
                for _ in range(100):
                    if got:
                        break
                    time.sleep(0.05)
                c.stopping = True
            self.assertTrue(got, "the child never started: a log that cannot be rotated blocked it")
            info = json.loads(got[0])
            self.assertEqual(info["pid"], str(os.getpid()))
            self.assertEqual(info["utf8"], "1")
            self.assertIs(os.replace, real_replace)

    def test_hotkey_filter_dispatches_wm_hotkey(self):
        from ctypes import wintypes
        bar = self.bar
        hits = []
        f = bar.HotkeyFilter({1: lambda: hits.append("toggle"), 2: lambda: hits.append("talk")})
        msg = wintypes.MSG()
        msg.message, msg.wParam = 0x0312, 2
        import ctypes
        self.assertEqual(f.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg)), (True, 0))
        msg.message = 0x0100  # WM_KEYDOWN: not ours
        self.assertEqual(f.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg)), (False, 0))
        msg.message, msg.wParam = 0x0312, 9  # a hotkey id that is not ours
        self.assertEqual(f.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg)), (False, 0))
        self.assertEqual(hits, ["talk"])

    def test_single_instance_waits_for_the_old_bar_after_an_update(self):
        import ctypes
        bar = self.bar
        state = {"n": 0, "err": 0, "closed": 0}

        class K:
            def __init__(self):
                self.CreateMutexW = types.SimpleNamespace()
                self.CloseHandle = lambda h: state.__setitem__("closed", state["closed"] + 1)

            def __getattribute__(self, n):
                if n == "CreateMutexW":
                    return create
                return object.__getattribute__(self, n)

        def create(*a):
            state["n"] += 1
            state["err"] = 183 if state["n"] < 3 else 0  # the old bar lets go on the third look
            return 1000 + state["n"]
        k = K()
        with mock.patch.object(ctypes, "WinDLL", lambda *a, **kw: types.SimpleNamespace(
                CreateMutexW=create, CloseHandle=k.CloseHandle), create=True), \
                mock.patch.object(ctypes, "get_last_error", lambda: state["err"], create=True), \
                mock.patch.object(bar.time, "sleep", lambda s: None):
            self.assertFalse(bar.take_single_instance(0))     # a normal start: refused at once
            state.update(n=0)
            self.assertTrue(bar.take_single_instance(5))      # a relaunch: waits, then takes it
        self.assertEqual(bar._mutex, 1003)

    def test_overlay_local_converts_physical_to_window_pixels(self):
        stub = types.SimpleNamespace(rect=(1920, 0, 3840, 1080), _dpr=1.5)
        r = self.bar.OverlayScreen.local(stub, 1920 + 300, 150)
        self.assertEqual((r["x"], r["y"], r["on"]), (200.0, 100.0, True))
        self.assertFalse(self.bar.OverlayScreen.local(stub, 100, 100)["on"])


if __name__ == "__main__":
    unittest.main()
