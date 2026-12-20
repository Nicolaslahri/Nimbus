"""Optional parts: what is missing, the Install button, and the installers' options. Nothing is installed, no network,
no window, no camera or microphone: pip and winget are replaced by a recorder, Qt runs offscreen.

Run:  QT_QPA_PLATFORM=offscreen python3 -m unittest tests.test_optional_parts
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import optional_parts as op  # noqa: E402
from tests.winpaths import file_url  # noqa: E402

try:
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

REQ = {"natural_voice": "requirements-natural-voice.txt", "wake_word": "requirements-wakeword.txt", "translate": "requirements-translate.txt",
       "ocr": "requirements-ocr.txt", "extras": "requirements-extras.txt"}


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def wait_idle(timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if not op._st["installing"]:
            return True
        time.sleep(0.01)
    return False


class Fresh(unittest.TestCase):
    def setUp(self):
        op._st.update(installing="", errors={}, done_at=0.0)
        op._seen.clear()
        op._pair_tried.clear()


class Catalogue(Fresh):
    def test_requirement_files_match_the_catalogue(self):
        for gid, f in REQ.items():
            text = read("windows/" + f)
            names = {re.split(r"[<>=;\s]", ln.strip())[0].lower().replace("_", "-") for ln in text.splitlines() if ln.strip() and not ln.startswith("#")}
            cat = {re.split(r"[<>=;\s]", i.pip)[0].lower() for i in op.BY_ID[gid].items}
            self.assertEqual(names, cat, gid)
            self.assertTrue(text.startswith("# Nimbus"), f)

    def test_every_package_the_code_imports_is_listed(self):
        mods = {i.module for g in op.GROUPS for i in g.items}
        for m in ("kokoro", "torch", "edge_tts", "pocket_tts", "openwakeword", "argostranslate", "pytesseract", "fastembed",
                  "ytmusicapi", "telethon", "dateparser"):
            self.assertIn(m, mods)
        self.assertIn(("gi", "PyGObject"), op.BY_ID["desktop"].system_modules)

    def test_kokoro_and_torch_share_a_venv_and_openwakeword_goes_alone_on_linux(self):
        nat = {i.module: i for i in op.BY_ID["natural_voice"].items}
        self.assertEqual(nat["kokoro"].py_max, nat["torch"].py_max)
        self.assertEqual((nat["kokoro"].where, nat["edge_tts"].where, nat["pocket_tts"].where), ("voice", "daemon", "daemon"))
        self.assertTrue(next(i for i in op.BY_ID["wake_word"].items if i.module == "openwakeword").nodeps_linux)

    def test_no_secrets_anywhere(self):
        src = read("optional_parts.py") + read("nimbus_onboarding/cmd_parts.py")
        self.assertNotRegex(src, r"(?i)api[_-]?key|password|token\s*=")


class Looking(Fresh):
    def test_status_lists_what_is_missing_without_importing(self):
        present = {"edge_tts"}
        with mock.patch.object(op, "has_module", lambda py, m: m in present), mock.patch.object(op, "voice_python", return_value="/v/bin/python"), \
                mock.patch.object(op, "_py_version", return_value=(3, 12)), mock.patch.object(op, "find_tesseract", return_value=""), \
                mock.patch.object(op.sys, "platform", "linux"):
            st = op.status()
        by = {g["id"]: g for g in st["groups"]}
        self.assertEqual(by["natural_voice"]["missing"], ["kokoro", "torch", "pocket-tts"])
        self.assertEqual(by["natural_voice"]["state"], "missing")
        self.assertTrue(by["natural_voice"]["can_install"])
        self.assertIn("tesseract program", by["ocr"]["missing"])
        self.assertIn("PyGObject", by["desktop"]["missing"])
        self.assertIn("python-gobject", by["desktop"]["hint"])
        self.assertGreater(st["missing_count"], 0)

    def test_all_present_is_ok(self):
        with mock.patch.object(op, "has_module", lambda py, m: True), mock.patch.object(op, "voice_python", return_value="/v/bin/python"), \
                mock.patch.object(op, "find_tesseract", return_value="/usr/bin/tesseract"):
            st = op.status()
        self.assertEqual(st["missing_count"], 0)
        self.assertTrue(all(g["state"] == "ok" and not g["can_install"] for g in st["groups"]))

    def test_no_voice_environment_is_explained_not_installed(self):
        with mock.patch.object(op, "has_module", lambda py, m: m != "openwakeword"), mock.patch.object(op, "voice_python", return_value=""):
            g = op.group_state(op.BY_ID["wake_word"])
        self.assertFalse(g["can_install"])
        self.assertIn("installer again", g["hint"])

    def test_windows_has_no_desktop_group(self):
        with mock.patch.object(op, "has_module", lambda py, m: True), mock.patch.object(op, "voice_python", return_value="x"), \
                mock.patch.object(op, "find_tesseract", return_value="x"), mock.patch.object(op.sys, "platform", "win32"):
            ids = [g["id"] for g in op.status()["groups"]]
        self.assertNotIn("desktop", ids)


class Installing(Fresh):
    def _run_install(self, gid, have, **patches):
        """Install a group with pip replaced by a recorder; `have` is the set of modules found after pip ran."""
        calls = []
        state = {"done": False}

        def fake_run(cmd, timeout=0):
            calls.append(list(cmd))
            if "pip" in cmd and "install" in cmd:
                state["done"] = True
            return 0, ""

        def has(py, m):
            return state["done"] or m in have

        pv = patches.pop("voice_py", "/v/bin/python")
        with mock.patch.object(op, "_run", fake_run), mock.patch.object(op, "has_module", has), mock.patch.object(op, "voice_python", return_value=pv), \
                mock.patch.object(op, "_py_version", return_value=patches.pop("pyver", (3, 12))), mock.patch.object(op, "WIN", patches.pop("win", False)), \
                mock.patch.object(op, "_have_nvidia", return_value=patches.pop("nvidia", False)), \
                mock.patch.object(op, "find_tesseract", return_value="/usr/bin/tesseract"), mock.patch.object(op, "_in_venv", return_value=patches.pop("in_venv", True)):
            self.assertEqual(op.install(gid), "")
            self.assertTrue(wait_idle())
        return calls

    def test_extras_go_to_the_daemon_python(self):
        calls = self._run_install("extras", set())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:4], [sys.executable, "-m", "pip", "install"])
        for pkg in ("ytmusicapi>=1.7", "telethon>=1.36", "fastembed>=0.3"):
            self.assertIn(pkg, calls[0])
        self.assertNotIn("--user", calls[0])               # inside a venv
        self.assertEqual(op.group_state(op.BY_ID["extras"])["error"], "")

    def test_system_python_gets_the_user_flag(self):
        calls = self._run_install("ocr", {"x"}, in_venv=False)
        self.assertIn("--user", calls[0])

    def test_natural_voice_uses_cpu_torch_without_nvidia_and_both_pythons(self):
        calls = self._run_install("natural_voice", set(), nvidia=False)
        voice = [c for c in calls if c[0] == "/v/bin/python"][0]
        daemon = [c for c in calls if c[0] == sys.executable][0]
        for c in (voice, daemon):
            self.assertIn(op.TORCH_CPU_INDEX, c)
            self.assertIn(op.PYPI_INDEX, c)
        self.assertIn("kokoro>=0.9.4,<1", voice)
        self.assertIn("torch>=2.5", voice)
        self.assertIn("edge-tts>=7.0", daemon)
        self.assertIn("pocket-tts>=4.0", daemon)
        self.assertNotIn("kokoro>=0.9.4,<1", daemon)

    def test_natural_voice_keeps_default_torch_with_nvidia(self):
        calls = self._run_install("natural_voice", set(), nvidia=True)
        self.assertTrue(all(op.TORCH_CPU_INDEX not in c for c in calls))

    def test_windows_never_uses_the_cpu_index(self):
        calls = self._run_install("natural_voice", set(), win=True, voice_py=sys.executable)
        self.assertTrue(all(op.TORCH_CPU_INDEX not in c for c in calls))
        self.assertEqual({c[0] for c in calls}, {sys.executable})

    def test_openwakeword_is_installed_alone_without_dependencies_on_linux(self):
        calls = self._run_install("wake_word", set())
        alone = [c for c in calls if "--no-deps" in c]
        self.assertEqual(len(alone), 1)
        self.assertIn("openwakeword>=0.6", alone[0])
        deps = [c for c in calls if "--no-deps" not in c][0]
        self.assertIn("onnxruntime>=1.17", deps)
        self.assertNotIn("openwakeword>=0.6", deps)

    def test_openwakeword_on_windows_resolves_normally(self):
        calls = self._run_install("wake_word", set(), win=True, voice_py=sys.executable)
        self.assertTrue(all("--no-deps" not in c for c in calls))

    def test_kokoro_gets_its_own_old_python_when_the_venv_is_too_new(self):
        made = []
        calls = []
        state = {"done": False}

        def fake_run(cmd, timeout=0):
            calls.append(list(cmd))
            if "install" in cmd:
                state["done"] = True
            return 0, ""

        tts = tempfile.mkdtemp(prefix="tts_")
        py = os.path.join(tts, "bin", "python")

        def fake_make():
            made.append(1)
            os.makedirs(os.path.dirname(py), exist_ok=True)
            open(py, "w").close()
            return ""

        with mock.patch.object(op, "_run", fake_run), mock.patch.object(op, "has_module", lambda p, m: state["done"] or m == "edge_tts"), \
                mock.patch.object(op, "voice_python", return_value="/v/bin/python"), mock.patch.object(op, "_py_version", return_value=(3, 14)), \
                mock.patch.object(op, "tts_venv", return_value=tts), mock.patch.object(op, "_make_tts_venv", fake_make), \
                mock.patch.object(op, "WIN", False), mock.patch.object(op, "_have_nvidia", return_value=True), mock.patch.object(op, "_in_venv", return_value=True):
            self.assertEqual(op.install("natural_voice"), "")
            self.assertTrue(wait_idle())
        self.assertEqual(made, [1])
        self.assertTrue(any(c[0] == py and "kokoro>=0.9.4,<1" in c and "torch>=2.5" in c for c in calls), calls)
        self.assertFalse(any(c[0] == "/v/bin/python" for c in calls))

    def test_failure_is_a_short_reason_and_never_raises(self):
        with mock.patch.object(op, "_run", lambda cmd, timeout=0: (1, "x\nERROR: No matching distribution found for fastembed\n")), \
                mock.patch.object(op, "has_module", lambda p, m: False), mock.patch.object(op, "voice_python", return_value="/v/bin/python"):
            self.assertEqual(op.install("extras"), "")
            self.assertTrue(wait_idle())
            g = op.group_state(op.BY_ID["extras"])
        self.assertEqual(g["state"], "failed")
        self.assertIn("No matching distribution", g["error"])
        self.assertTrue(g["can_install"])                  # try again

    def test_externally_managed_python_is_retried_with_the_override(self):
        calls = []

        def fake_run(cmd, timeout=0):
            calls.append(list(cmd))
            return (1, "error: externally-managed-environment") if "--break-system-packages" not in cmd else (0, "")

        with mock.patch.object(op, "_run", fake_run), mock.patch.object(op, "_in_venv", return_value=False):
            self.assertEqual(op._pip(sys.executable, ["x"]), "")
        self.assertEqual(len(calls), 2)
        self.assertIn("--user", calls[1])

    def test_one_install_at_a_time_and_unknown_ids(self):
        self.assertEqual(op.install("nope"), "Unknown option.")
        op._st["installing"] = "extras"
        self.assertIn("running", op.install("ocr"))

    def test_already_installed_starts_nothing(self):
        with mock.patch.object(op, "has_module", lambda p, m: True), mock.patch.object(op, "voice_python", return_value="/v"), \
                mock.patch.object(op, "find_tesseract", return_value="/t"), mock.patch.object(op.threading, "Thread") as th:
            self.assertIn("already installed", op.install("extras"))
        th.assert_not_called()

    def test_windows_tesseract_comes_from_winget(self):
        calls = []
        found = {"t": False}

        def fake_run(cmd, timeout=0):
            calls.append(list(cmd))
            if "winget" in cmd[0]:
                found["t"] = True
            return 0, ""

        with mock.patch.object(op, "_run", fake_run), mock.patch.object(op, "WIN", True), mock.patch.object(op.shutil, "which", lambda n: "winget" if n == "winget" else None), \
                mock.patch.object(op, "find_tesseract", lambda: "C:/t" if found["t"] else ""):
            self.assertEqual(op._install_tesseract(), "")
        self.assertEqual(calls[0][:5], ["winget", "install", "-e", "--id", "UB-Mannheim.TesseractOCR"])
        self.assertIn("--silent", calls[0])


class Daemon:
    def __init__(self):
        self.events = []

    def emit(self, ev, data):
        self.events.append((ev, data))


class Commands(Fresh):
    def setUp(self):
        super().setUp()
        from nimbus_onboarding import cmd_parts
        self.cmd = cmd_parts
        self.d = Daemon()

    def tearDown(self):
        op.set_notifier(None)

    def test_state_event(self):
        with mock.patch.object(op, "status", return_value={"groups": [], "missing_count": 0, "installing": ""}):
            self.cmd.cmd_parts_state(self.d, {"cmd": "parts_state"})
        self.assertEqual(self.d.events[0][0], "parts_state")
        self.assertEqual(self.d.events[0][1]["missing_count"], 0)

    def test_install_unknown_says_why(self):
        with mock.patch.object(op, "status", return_value={"groups": [], "missing_count": 0, "installing": ""}):
            self.cmd.cmd_parts_install(self.d, {"cmd": "parts_install", "id": "../../etc"})
        self.assertEqual(self.d.events[-1][1]["error"], "Unknown option.")

    def test_install_start_and_finish_are_both_announced(self):
        state = {"done": False}

        def fake_run(cmd, timeout=0):
            state["done"] = True
            return 0, ""

        with mock.patch.object(op, "_run", fake_run), mock.patch.object(op, "has_module", lambda p, m: state["done"]), \
                mock.patch.object(op, "voice_python", return_value="/v/bin/python"), mock.patch.object(op, "_in_venv", return_value=True):
            self.cmd.cmd_parts_install(self.d, {"cmd": "parts_install", "id": "extras"})
            self.assertTrue(wait_idle())
            time.sleep(0.05)
        states = [e[1]["groups"][[g["id"] for g in e[1]["groups"]].index("extras")]["state"] for e in self.d.events if e[0] == "parts_state"]
        self.assertEqual(states[0], "installing")
        self.assertEqual(states[-1], "ok")

    def test_commands_are_registered_and_not_reserved(self):
        import nimbus_onboarding as ob
        ob.load_modules()
        self.assertIn("parts_state", ob.COMMANDS)
        self.assertIn("parts_install", ob.COMMANDS)
        self.assertTrue(ob.handles("parts_install"))

    def test_the_router_keeps_the_event(self):
        self.assertIn('"parts_state"', read("shell/ui/OnboardingWizard/Router.qml"))


class FakeLang:
    def __init__(self, code, installed):
        self.code = code
        self._i = installed

    def get_translation(self, other):
        return object() if (self.code, other.code) in self._i else None


class FakeArgos:
    """argostranslate.translate and .package in one object."""
    def __init__(self, available, offline=False):
        self.installed = set()
        self.available = available
        self.offline = offline
        self.downloads = []

    def get_installed_languages(self):
        codes = {c for pair in self.installed for c in pair} | {"en", "xx"}
        return [FakeLang(c, self.installed) for c in codes]

    def update_package_index(self):
        if self.offline:
            raise OSError("offline")

    def get_available_packages(self):
        outer = self

        class P:
            def __init__(self, a, b):
                self.from_code, self.to_code = a, b

            def download(self):
                outer.downloads.append((self.from_code, self.to_code))
                return (self.from_code, self.to_code)
        return [P(a, b) for a, b in self.available]

    def install_from_path(self, path):
        self.installed.add(path)


class ArgosPair(Fresh):
    def test_downloads_the_pair_once_on_first_use(self):
        a = FakeArgos([("hi", "en")])
        self.assertTrue(op.ensure_argos_pair("hi", "en", at=a, pk=a))
        self.assertEqual(a.downloads, [("hi", "en")])
        self.assertTrue(op.ensure_argos_pair("hi", "en", at=a, pk=a))
        self.assertEqual(a.downloads, [("hi", "en")])       # installed now: nothing more is fetched

    def test_goes_through_english_when_there_is_no_direct_pair(self):
        a = FakeArgos([("hi", "en"), ("en", "xx")])
        self.assertTrue(op.ensure_argos_pair("hi", "xx", at=a, pk=a))
        self.assertEqual(sorted(a.downloads), [("en", "xx"), ("hi", "en")])

    def test_offline_fails_quietly_and_does_not_retry_for_a_while(self):
        a = FakeArgos([("hi", "en")], offline=True)
        self.assertFalse(op.ensure_argos_pair("hi", "en", at=a, pk=a))
        a.offline = False
        self.assertFalse(op.ensure_argos_pair("hi", "en", at=a, pk=a))   # tried a moment ago
        self.assertEqual(a.downloads, [])

    def test_not_installed_package_is_just_false(self):
        with mock.patch.object(op.importlib, "import_module", side_effect=ImportError):
            self.assertFalse(op.ensure_argos_pair("hi", "en"))

    def test_translate_asks_for_the_pair_before_translating(self):
        src = read("translate.py")
        self.assertLess(src.index("ensure_argos_pair"), src.index("at.translate(text, src, dst)"))


class Installers(unittest.TestCase):
    def test_install_sh_syntax_and_options(self):
        sh = ROOT / "install.sh"
        self.assertEqual(subprocess.run(["bash", "-n", str(sh)], capture_output=True).returncode, 0)
        text = sh.read_text(encoding="utf-8")
        for flag in ("--no-natural-voice", "--no-wake-word", "--no-translate", "--no-ocr", "--no-extras"):
            self.assertIn(flag + ")", text)
        for fn in ("step_natural", "step_wake", "step_translate", "step_ocr", "step_extras"):
            self.assertRegex(text, r"run_step \"[^\"]+\"\s+%s " % fn)
        total = int(re.search(r"STEP_TOTAL=(\d+)", text).group(1))
        self.assertEqual(total, len(re.findall(r"^run_step ", text, re.M)))

    def test_install_sh_puts_each_package_where_its_code_runs(self):
        text = read("install.sh")
        nat = text[text.index("step_natural() {"):text.index("step_wake() {")]
        self.assertIn('"$tv/bin/pip" install', nat)                       # kokoro and torch: the voice venv
        self.assertIn("pip_daemon", nat)                                  # edge-tts and pocket-tts: the system python3
        wake = text[text.index("step_wake() {"):text.index("step_translate() {")]
        self.assertIn('--no-deps "openwakeword', wake)                    # no tflite-runtime wheel for 3.12+
        self.assertIn('"$VENV/bin/pip"', wake)
        self.assertIn("pip_daemon", text[text.index("step_translate() {"):])
        self.assertIn("python-gobject", text)
        self.assertIn("python3-gi", text)
        self.assertIn("python3-gobject", text)
        self.assertIn("python-dateparser", text)
        self.assertIn("download.pytorch.org/whl/cpu", text)

    def test_optional_steps_never_stop_the_install(self):
        text = read("install.sh")
        for fn in ("step_natural", "step_wake", "step_translate", "step_ocr", "step_extras"):
            body = text[text.index(fn + "() {"):]
            body = body[:body.index("\n}\n")]
            self.assertNotRegex(body, r"return 1")

    def test_install_ps1_options_and_plan(self):
        ps = read("windows/install.ps1")
        head = ps[ps.index("param("):ps.index(")\n", ps.index("param("))]
        for sw in ("NoNaturalVoice", "NoWakeWord", "NoTranslate", "NoOcr", "NoExtras"):
            self.assertIn("[switch]$" + sw, head)
        for env in ("NIMBUS_NO_NATURAL_VOICE", "NIMBUS_NO_WAKE_WORD", "NIMBUS_NO_TRANSLATE", "NIMBUS_NO_OCR", "NIMBUS_NO_EXTRAS"):
            self.assertIn(env, ps)
        for f in REQ.values():
            self.assertIn(f, ps)
            self.assertTrue((ROOT / "windows" / f).is_file())
        self.assertIn("UB-Mannheim.TesseractOCR", ps)
        self.assertRegex(ps, r"if \(\$PartsOn\) \{ \$StepPlan \+= 'parts' \}")
        self.assertIn("Step 'parts'", ps)

    def test_get_ps1_and_setup_pass_the_same_switches(self):
        get, iss, ps = read("windows/get.ps1"), read("windows/nimbus.iss"), read("windows/install.ps1")
        head = ps[ps.index("param("):ps.index(")\n", ps.index("param("))]
        passed = set(re.findall(r"'-(No(?:NaturalVoice|WakeWord|Translate|Ocr|Extras))'", get)) | \
            set(re.findall(r"' -(No(?:NaturalVoice|WakeWord|Translate|Ocr|Extras))'", iss))
        self.assertEqual(passed, {"NoNaturalVoice", "NoWakeWord", "NoTranslate", "NoOcr", "NoExtras"})
        for sw in passed:
            self.assertIn("[switch]$" + sw, head)
        for s in ("/NONATURALVOICE", "/NOWAKEWORD", "/NOTRANSLATE", "/NOOCR", "/NOEXTRAS"):
            self.assertIn(s, iss)
        for k in ("natural", "wake", "translate", "ocr", "extras"):
            self.assertIn("'%s', BoolData" % k, iss)
            self.assertIn("GetPreviousData('%s'" % k, iss)

    def test_updater_keeps_installed_parts_current(self):
        up = read("updater.py")
        for f in REQ.values():
            self.assertIn("windows/" + f, up)
        import updater
        for f, _ in updater.PART_REQS:
            self.assertIn(f, updater.REQ_FILES)

    def test_updater_only_syncs_parts_that_are_installed(self):
        import updater
        fake = mock.Mock(returncode=0, stdout="kokoro pytesseract\n")
        with mock.patch.object(updater.subprocess, "run", return_value=fake):
            got = updater._part_requirements(Path("py"), Path("/r"), 0)
        self.assertEqual([p.name for p in got], ["requirements-natural-voice.txt", "requirements-ocr.txt"])
        with mock.patch.object(updater.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="")):
            self.assertEqual(updater._part_requirements(Path("py"), Path("/r"), 0), [])

    def test_talkback_finds_the_old_python_venv(self):
        from voice.talkback import engines
        with mock.patch.dict(os.environ, {"NIMBUS_VENV": "/x/venv"}):
            dirs = [str(p) for p in engines._venv_dirs()]
        self.assertIn("/x/venv-tts", dirs)


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class Page(unittest.TestCase):
    QML = """
import QtQuick
import "%(shell_ui)s"
import "%(wiring)s" as W
Item {
    id: root
    width: 900; height: 1700
    property var sent: []
    QtObject {
        id: ui
        objectName: "ui"
        property var obLive: ({})
        function toClient(o) { root.sent = root.sent.concat([o]) }
    }
    SystemHealthPage { id: page; objectName: "page"; anchors.fill: parent }
    Component.onCompleted: W.attach(ui, page, Qt)
}
"""

    def setUp(self):
        self.app = QGuiApplication.instance() or QGuiApplication(sys.argv)
        d = tempfile.mkdtemp(prefix="parts_")
        path = os.path.join(d, "S.qml")
        with open(path, "w") as f:
            f.write(self.QML % dict(shell_ui=file_url(ROOT / "shell" / "ui"), wiring=file_url(ROOT / "shell" / "settings_wiring3" / "parts.js")))
        self.view = QQuickView()
        self.view.setSource(QUrl.fromLocalFile(path))
        self.assertFalse(self.view.errors(), [e.toString() for e in self.view.errors()])
        self.root = self.view.rootObject()
        self.view.resize(900, 1700)
        self.view.show()
        self.pump()
        self.ui = self.root.findChild(QObject, "ui")

    def tearDown(self):
        self.view.hide()

    def pump(self, secs=0.2):
        end = time.time() + secs
        while time.time() < end:
            QGuiApplication.processEvents()
            time.sleep(0.01)

    def sent(self):
        v = self.root.property("sent")
        return v.toVariant() if hasattr(v, "toVariant") else v

    def walk(self):
        out, stack = [], [self.root]
        while stack:
            it = stack.pop()
            out.append(it)
            stack.extend(it.childItems())
        return out

    def find(self, name):
        return next((i for i in self.walk() if i.objectName() == name), None)

    def texts(self):
        return {i.property("text") for i in self.walk() if isinstance(i.property("text"), str) and i.property("text") and i.isVisible()}

    STATE = {"groups": [
        {"id": "natural_voice", "title": "Natural voice", "detail": "A natural talk-back voice.", "state": "missing", "missing": ["kokoro", "torch"],
         "can_install": True, "hint": "", "error": ""},
        {"id": "wake_word", "title": "Wake word", "detail": "Say the wake word.", "state": "installing", "missing": ["openwakeword"],
         "can_install": False, "hint": "", "error": ""},
        {"id": "ocr", "title": "Screen text reading", "detail": "Read text.", "state": "failed", "missing": ["tesseract program"],
         "can_install": True, "hint": "Also needs the tesseract program.", "error": "winget failed"},
        {"id": "extras", "title": "Extra integrations", "detail": "Music.", "state": "ok", "missing": [], "can_install": False, "hint": "", "error": ""}],
        "missing_count": 3, "installing": "wake_word"}

    def test_attach_asks_for_the_state_and_nothing_else(self):
        self.assertEqual(self.sent(), [{"cmd": "parts_state"}])

    def test_rows_show_state_and_what_is_missing(self):
        self.ui.setProperty("obLive", {"parts_state": self.STATE})
        self.pump()
        t = self.texts()
        for s in ("Install missing parts", "Natural voice", "Wake word", "Screen text reading", "Extra integrations", "Installed", "Missing: kokoro, torch",
                  "Missing: tesseract program", "Also needs the tesseract program.", "winget failed"):
            self.assertIn(s, t)
        self.assertIsNotNone(self.find("partInstall_natural_voice"))
        self.assertFalse(self.find("partInstall_extras").isVisible() if self.find("partInstall_extras") else False)

    def test_install_button_sends_the_command_for_that_option_only(self):
        idle = dict(self.STATE, installing="")
        idle["groups"] = [dict(g, state="missing") if g["id"] == "wake_word" else g for g in idle["groups"]]
        self.ui.setProperty("obLive", {"parts_state": idle})
        self.pump()
        before = len(self.sent())
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(self.find("partInstall_natural_voice"), "click")
        self.pump(0.1)
        self.assertEqual(self.sent()[before:], [{"cmd": "parts_install", "id": "natural_voice"}])

    def test_buttons_are_off_while_something_installs(self):
        self.ui.setProperty("obLive", {"parts_state": self.STATE})
        self.pump()
        self.assertFalse(self.find("partInstall_natural_voice").property("enabled"))       # wake_word is installing
        self.assertFalse(self.find("partInstall_ocr").property("enabled"))
        self.assertTrue(self.find("partInstall_wake_word").property("busy"))

    def test_check_again_asks_again(self):
        self.ui.setProperty("obLive", {"parts_state": {"groups": [], "missing_count": 0, "installing": ""}})
        self.pump()
        before = len(self.sent())
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(self.find("partsRefresh"), "click")
        self.pump(0.1)
        self.assertEqual(self.sent()[before:], [{"cmd": "parts_state"}])

    def test_refusal_is_shown(self):
        st = dict(self.STATE, error="Unknown option.", installing="")
        self.ui.setProperty("obLive", {"parts_state": st})
        self.pump()
        self.assertIn("Unknown option.", self.texts())

    def test_settings_body_wires_the_system_page(self):
        body = read("shell/SettingsAppBody.qml")
        self.assertIn('import "settings_wiring3/parts.js" as WParts', body)
        sysbranch = body[body.index('id === "system"'):body.index('id === "appearance"')]
        self.assertIn("WParts.attach(ui, p, Qt)", sysbranch)


if __name__ == "__main__":
    unittest.main()
