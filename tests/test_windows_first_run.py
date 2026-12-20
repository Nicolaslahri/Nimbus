"""Windows first-run hand-off: first-run.json, bar.py arguments and hotkey handling, and the install scripts.

Pure Python: the Windows APIs are mocked, and bar.py is imported offscreen (it needs PySide6, not Windows).
Run from the repo root:  python -m unittest tests.test_windows_first_run
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"   # never a real window
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "windows"))
FIX = json.loads((ROOT / "tests" / "fixtures" / "onboarding" / "windows.json").read_text("utf-8"))

try:
    import bar
except ImportError as e:   # PySide6 missing: the script checks below still run
    bar = None
    BAR_ERR = str(e)


def script(name: str) -> str:
    return (ROOT / "windows" / name).read_text("utf-8")


class FakeUser32:
    """RegisterHotKey/UnregisterHotKey with a set of combos 'another program' already owns."""

    def __init__(self, taken=()):
        self.taken = {bar.parse_combo(c) for c in taken}
        self.mine = {}          # id -> (mods, vk)
        self.calls = []

    def RegisterHotKey(self, hwnd, hid, mods, vk):
        self.calls.append(("reg", hid, mods & ~bar.MOD_NOREPEAT, vk))
        key = (mods & ~bar.MOD_NOREPEAT, vk)
        if key in self.taken or key in self.mine.values():
            return 0
        self.mine[hid] = key
        return 1

    def UnregisterHotKey(self, hwnd, hid):
        self.mine.pop(hid, None)
        return 1


@unittest.skipIf(bar is None, "PySide6 not installed")
class FirstRunFile(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = self.tmp / "first-run.json"

    def write(self, obj, bom=False):
        text = json.dumps(obj)
        self.path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))

    def test_schema_fields_are_exactly_what_install_ps1_writes(self):
        ps = script("install.ps1")
        block = ps[ps.index("$marker = [ordered]@{"):]
        block = block[:block.index("}")]
        written = set(re.findall(r"^\s*(\w+)\s*=", block, re.M))
        known = set(bar.FIRST_RUN_FIELDS) - {"consumedAt"}   # consumedAt is added by the bar, not the installer
        self.assertEqual(written, known)

    def test_reads_a_fresh_install(self):
        self.write(FIX["first_run"]["fresh_install"])
        fr = bar.read_first_run(self.path)
        self.assertTrue(fr["fromInstaller"])
        self.assertEqual(fr["os"], "windows")
        self.assertTrue(fr["claudeNew"] and fr["voice"] and not fr["elevated"])
        self.assertTrue(fr["logPath"].endswith("install.log"))
        self.assertFalse(fr["consumed"])

    def test_powershell_utf8_bom_is_accepted(self):
        self.write(FIX["first_run"]["fresh_install"], bom=True)
        self.assertEqual(bar.read_first_run(self.path)["os"], "windows")

    def test_wrong_types_and_unknown_fields_are_dropped(self):
        self.write(FIX["first_run"]["wrong_types"])
        fr = bar.read_first_run(self.path)
        self.assertNotIn("extra", fr)
        self.assertNotIn("fromInstaller", fr)    # "yes" is not a bool
        self.assertNotIn("claudeNew", fr)        # 1 is not a bool either: bool is a subclass of int, not the reverse
        self.assertEqual(fr["os"], "windows")    # 7 is not a str: the default stays
        self.assertTrue(fr["voice"])

    def test_missing_or_broken_file_is_none(self):
        self.assertIsNone(bar.read_first_run(self.path))
        self.path.write_text("{not json", "utf-8")
        self.assertIsNone(bar.read_first_run(self.path))
        self.path.write_text("[1, 2]", "utf-8")
        self.assertIsNone(bar.read_first_run(self.path))

    def test_consume_marks_it_once(self):
        self.write(FIX["first_run"]["fresh_install"])
        bar.consume_first_run(self.path, now="2026-12-19T10:00:00Z")
        fr = bar.read_first_run(self.path)
        self.assertTrue(fr["consumed"])
        self.assertEqual(fr["consumedAt"], "2026-12-19T10:00:00Z")
        bar.consume_first_run(self.path, now="2027-01-01T00:00:00Z")      # a second open does not move the stamp
        self.assertEqual(bar.read_first_run(self.path)["consumedAt"], "2026-12-19T10:00:00Z")

    def test_consume_without_a_file_does_nothing(self):
        bar.consume_first_run(self.path)
        self.assertFalse(self.path.exists())

    def test_secrets_never_live_in_the_file(self):
        self.assertFalse({"key", "token", "password", "apikey"} & set(bar.FIRST_RUN_FIELDS))


@unittest.skipIf(bar is None, "PySide6 not installed")
class Arguments(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(os.environ, {}, clear=False)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("NIMBUS_NO_VOICE", None)

    def test_defaults(self):
        a = bar.parse_args([])
        self.assertTrue(a.voice)
        self.assertFalse(a.first_run or a.setup)
        self.assertIsNone(a.settings)

    def test_no_voice_flag_and_env(self):
        self.assertFalse(bar.parse_args(["--no-voice"]).voice)
        os.environ["NIMBUS_NO_VOICE"] = "1"
        self.assertFalse(bar.parse_args([]).voice)

    def test_first_run_flag(self):
        self.assertTrue(bar.parse_args(["--no-voice", "--first-run"]).first_run)

    def test_settings_section_is_optional(self):
        self.assertEqual(bar.parse_args(["--settings"]).settings, "setup")
        self.assertEqual(bar.parse_args(["--settings", "discover"]).settings, "discover")

    def test_qt_flags_pass_through(self):
        a = bar.parse_args(["--first-run", "-platform", "offscreen", "--style=fusion"])
        self.assertTrue(a.first_run)
        self.assertEqual(a.rest, ["-platform", "offscreen", "--style=fusion"])

    def test_the_installer_launch_line_parses(self):
        # install.ps1: "<bar.py>" [--no-voice] --first-run, quoted path first
        a = bar.parse_args(["--no-voice", "--first-run"])
        self.assertTrue(a.first_run and not a.voice)

    def test_wizard_wanted(self):
        fresh, used = dict(FIX["first_run"]["fresh_install"], consumed=False), dict(FIX["first_run"]["used_already"], consumed=True)
        self.assertTrue(bar.wizard_wanted(bar.parse_args([]), fresh))             # file not used yet
        self.assertFalse(bar.wizard_wanted(bar.parse_args([]), used))             # a plain restart after setup
        self.assertFalse(bar.wizard_wanted(bar.parse_args([]), None))             # an old install
        self.assertTrue(bar.wizard_wanted(bar.parse_args(["--first-run"]), None))
        self.assertTrue(bar.wizard_wanted(bar.parse_args(["--setup"]), used))


@unittest.skipIf(bar is None, "PySide6 not installed")
class Hotkeys(unittest.TestCase):
    def test_parse_valid_combos(self):
        for combo, (mods, vk) in FIX["combos"]["valid"].items():
            self.assertEqual(bar.parse_combo(combo), (mods, vk), combo)

    def test_parse_rejects(self):
        for combo in FIX["combos"]["invalid"]:
            self.assertIsNone(bar.parse_combo(combo), combo)

    def test_both_default_keys_bind(self):
        u = FakeUser32()
        self.assertEqual(bar.register_hotkeys(dict(bar.DEFAULT_HOTKEYS), u), [])
        self.assertEqual(set(u.mine), {1, 2})

    def test_a_taken_key_becomes_a_persistent_result_with_an_alternative(self):
        u = FakeUser32(FIX["registered_hotkeys"]["toggle_taken"])
        failed = bar.register_hotkeys(dict(bar.DEFAULT_HOTKEYS), u)
        self.assertEqual(len(failed), 1)
        r = failed[0]
        self.assertEqual((r["combo"], r["ok"], r["action"]), ("Ctrl+Space", False, "toggle"))
        self.assertEqual(r["conflict_with"], "another program")
        self.assertEqual(r["alternative"], "Ctrl+Shift+Space")
        self.assertNotIn(2, [x for x in u.mine if x == 1])     # the talk key still bound
        self.assertIn(2, u.mine)
        self.assertNotIn(0x5F01, u.mine)                       # the probe let go of its alternative

    def test_both_taken(self):
        u = FakeUser32(FIX["registered_hotkeys"]["both_taken"])
        self.assertEqual([r["action"] for r in bar.register_hotkeys(dict(bar.DEFAULT_HOTKEYS), u)], ["toggle", "talk"])

    def test_no_free_alternative_says_so_instead_of_inventing_one(self):
        u = FakeUser32(FIX["registered_hotkeys"]["everything_taken"])
        for r in bar.register_hotkeys(dict(bar.DEFAULT_HOTKEYS), u):
            self.assertNotIn("alternative", r)

    def test_result_shape_matches_the_plan_contract(self):
        ok = bar.hotkey_result("Ctrl+Space", True)
        self.assertEqual(ok, {"combo": "Ctrl+Space", "ok": True})
        bad = bar.hotkey_result("Ctrl+Space", False, alternative="Ctrl+Shift+Space")
        self.assertEqual(set(bad), {"combo", "ok", "conflict_with", "alternative"})

    def test_rebind_keeps_the_old_key_when_the_new_one_is_taken(self):
        u = FakeUser32(["Ctrl+Alt+B"])
        cur = dict(bar.DEFAULT_HOTKEYS)
        bar.register_hotkeys(cur, u)
        with mock.patch.object(bar, "save_hotkeys") as save:
            res = bar.rebind_hotkey(u, "toggle", "Ctrl+Alt+B", cur)
            self.assertFalse(res["ok"])
            self.assertEqual(cur["toggle"], "Ctrl+Space")
            self.assertIn(1, u.mine)                           # re-bound to the old combo
            save.assert_not_called()
            res = bar.rebind_hotkey(u, "toggle", "Ctrl+Alt+J", cur)
            self.assertTrue(res["ok"])
            self.assertEqual(cur["toggle"], "Ctrl+Alt+J")
            save.assert_called_once()

    def test_rebind_rejects_nonsense(self):
        u = FakeUser32()
        self.assertFalse(bar.rebind_hotkey(u, "toggle", "Space", dict(bar.DEFAULT_HOTKEYS))["ok"])
        self.assertFalse(bar.rebind_hotkey(u, "bogus", "Ctrl+Alt+J", dict(bar.DEFAULT_HOTKEYS))["ok"])

    def test_saved_choices_load_and_bad_ones_are_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "hotkeys.json"
            p.write_text(json.dumps({"toggle": "Ctrl+Alt+J", "talk": "nonsense"}), "utf-8")
            hk = bar.load_hotkeys(p)
            self.assertEqual(hk["toggle"], "Ctrl+Alt+J")
            self.assertEqual(hk["talk"], "Ctrl+Alt+Space")
            self.assertEqual(bar.load_hotkeys(Path(d) / "none.json"), bar.DEFAULT_HOTKEYS)


@unittest.skipIf(bar is None, "PySide6 not installed")
class BridgeCommands(unittest.TestCase):
    """The Bridge answers hotkey commands itself and forwards everything else untouched."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtGui import QGuiApplication
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def make(self, taken=()):
        with mock.patch.object(bar, "Child"), mock.patch.object(bar, "read_first_run", return_value=None), \
                mock.patch.object(bar, "load_hotkeys", return_value=dict(bar.DEFAULT_HOTKEYS)):
            b = bar.Bridge(mock.Mock(), "", False, bar.parse_args([]))
        b.user32 = FakeUser32(taken)
        bar.register_hotkeys(b.hotkeys, b.user32)
        self.lines = []
        b.client.connect(self.lines.append)
        return b

    def test_probe_answers_without_touching_the_daemon(self):
        b = self.make(["Ctrl+Alt+B"])
        b.send(json.dumps({"cmd": "hotkey_probe", "combo": "Ctrl+Alt+B"}))
        b.nimbusd.write.assert_not_called()
        ev = json.loads(self.lines[-1])
        self.assertEqual(ev["ev"], "hotkey_result")
        self.assertFalse(ev["data"]["ok"])
        self.assertIn("alternative", ev["data"])

    def test_probe_of_a_key_we_own_is_ok(self):
        b = self.make()
        b.send(json.dumps({"cmd": "hotkey_probe", "combo": "Ctrl+Space"}))
        self.assertTrue(json.loads(self.lines[-1])["data"]["ok"])

    def test_hotkeys_set_rebinds_and_still_reaches_the_daemon(self):
        b = self.make()
        with mock.patch.object(bar, "save_hotkeys"):
            b.send(json.dumps({"cmd": "hotkeys_set", "id": "toggle", "combo": "Ctrl+Alt+J"}))
        self.assertEqual(b.hotkeys["toggle"], "Ctrl+Alt+J")
        b.nimbusd.write.assert_called_once()

    def test_a_failed_default_is_kept_until_it_is_fixed(self):
        b = self.make(["Ctrl+Space"])
        b.hotkey_failures = bar.register_hotkeys(dict(bar.DEFAULT_HOTKEYS), FakeUser32(["Ctrl+Space"]))
        self.assertEqual(json.loads(b.hotkeyState())["failed"][0]["combo"], "Ctrl+Space")
        with mock.patch.object(bar, "save_hotkeys"):
            b.send(json.dumps({"cmd": "hotkeys_set", "id": "toggle", "combo": "Ctrl+Shift+Space"}))
        self.assertEqual(json.loads(b.hotkeyState())["failed"], [])

    def test_page_commands_are_forwarded_as_one_line(self):
        b = self.make()
        b.sendCommand("tips_off", json.dumps({"id": "browser", "off": True}))
        self.assertEqual(json.loads(b.nimbusd.write.call_args.args[0]), {"id": "browser", "off": True, "cmd": "tips_off"})
        b.sendCommand("tips_list", "not json")
        self.assertEqual(json.loads(b.nimbusd.write.call_args.args[0]), {"cmd": "tips_list"})

    def test_fix_commands_open_only_web_links(self):
        b = self.make()
        with mock.patch("PySide6.QtGui.QDesktopServices.openUrl") as opener:
            b.runFixCommand("open_url:file:///c:/windows/system32/calc.exe")
            opener.assert_not_called()
            b.runFixCommand("open_url:https://claude.com/product/claude-code")
            opener.assert_called_once()
        b.runFixCommand("setup_fix:voice_engine")
        self.assertEqual(json.loads(b.nimbusd.write.call_args.args[0]), {"cmd": "setup_fix", "id": "voice_engine"})

    def test_other_commands_pass_through(self):
        b = self.make()
        line = json.dumps({"cmd": "run", "text": "hi"})
        b.send(line)
        b.nimbusd.write.assert_called_once_with(line)

    def test_a_secret_in_a_command_is_not_echoed_to_the_ui(self):
        b = self.make()
        b.send(json.dumps({"cmd": "brain_test", "kind": "key", "provider": "x", "key": "sk-SECRET-VALUE-1234"}))
        self.assertFalse([l for l in self.lines if "SECRET" in l])

    def test_start_mode(self):
        with mock.patch.object(bar, "Child"), mock.patch.object(bar, "load_hotkeys", return_value={}):
            fresh = dict(FIX["first_run"]["fresh_install"], consumed=False)
            with mock.patch.object(bar, "read_first_run", return_value=fresh):
                self.assertEqual(bar.Bridge(mock.Mock(), "", False, bar.parse_args([])).startMode(), "auto")
                self.assertEqual(bar.Bridge(mock.Mock(), "", False, bar.parse_args(["--setup"])).startMode(), "force")
            with mock.patch.object(bar, "read_first_run", return_value=None):
                self.assertEqual(bar.Bridge(mock.Mock(), "", False, bar.parse_args([])).startMode(), "no")

    def test_log_path_prefers_the_installers(self):
        with mock.patch.object(bar, "Child"), mock.patch.object(bar, "load_hotkeys", return_value={}), \
                mock.patch.object(bar, "read_first_run", return_value=dict(FIX["first_run"]["fresh_install"])):
            b = bar.Bridge(mock.Mock(), "", False, bar.parse_args([]))
        self.assertTrue(b.logPath().endswith("install.log"))


@unittest.skipIf(bar is None, "PySide6 not installed")
class QmlFiles(unittest.TestCase):
    def test_build_qml_copies_the_ui_tree_recursively_and_not_the_linux_host(self):
        with tempfile.TemporaryDirectory() as d:
            out = bar.build_qml(Path(d) / "qml")
            self.assertEqual(out.name, "bar.qml")
            self.assertFalse((Path(d) / "qml" / "shell.qml").exists())
            for f in (ROOT / "shell" / "ui").rglob("*.qml"):
                self.assertTrue((Path(d) / "qml" / "ui" / f.relative_to(ROOT / "shell" / "ui")).is_file(), f)
            for name in ("NimbusButton.qml", "WinBloomHost.qml", "bloom/BloomStage.qml", "bloom/BloomHost.qml", "fonts/GoogleSansFlex.ttf"):
                self.assertTrue((Path(d) / "qml" / name).is_file())

    def test_settings_sections_only_list_pages_that_exist(self):
        with tempfile.TemporaryDirectory() as d:
            ui = Path(d)
            self.assertEqual(bar.settings_sections(ui), [])
            (ui / "SetupPage.qml").write_text("import QtQuick\nItem {}\n", encoding="utf-8")
            self.assertEqual([s["id"] for s in bar.settings_sections(ui)], ["setup"])
            (ui / "DiscoverPage.qml").write_text("import QtQuick\nItem {}\n", encoding="utf-8")
            secs = bar.settings_sections(ui)
            self.assertEqual([s["id"] for s in secs], ["setup", "discover"])
            self.assertEqual([s["source"] for s in secs], ["WinSetupPage.qml", "WinDiscoverPage.qml"])

    def test_page_wrappers_are_written_next_to_the_pages(self):
        with tempfile.TemporaryDirectory() as d:
            bar.build_qml(Path(d) / "qml")
            for name in bar.WRAPPERS:
                self.assertTrue((Path(d) / "qml" / "ui" / name).is_file(), name)

    def test_fix_commands_map_to_daemon_commands(self):
        self.assertEqual(bar.fix_command("setup_fix:voice_engine"), {"cmd": "setup_fix", "id": "voice_engine"})
        self.assertEqual(bar.fix_command("perm_open_settings:mic"), {"cmd": "perm_open_settings", "id": "mic"})
        self.assertEqual(bar.fix_command("rescan:premiere"), {"cmd": "rescan", "ids": ["premiere"]})
        self.assertEqual(bar.fix_command("tts_set:off"), {"cmd": "tts_set", "mode": "off"})
        self.assertEqual(bar.fix_command("signin"), {"cmd": "signin"})
        self.assertEqual(bar.fix_command("restart_daemon"), {"cmd": "quit"})
        for nothing in ("retry", "dismiss", "wizard:brain", "open_url:https://x.test", "setup_fix:", "bogus"):
            self.assertIsNone(bar.fix_command(nothing), nothing)

    def test_the_old_setup_card_is_gone_from_the_host(self):
        qml = script("bar.qml")
        self.assertNotRegex(qml, r"\bSetupCard\b")
        self.assertIn("ui/OnboardingWizard.qml", qml)
        self.assertNotIn("SetupCard.qml", script("bar.py"))

    def test_mic_stays_off_without_consent(self):
        qml = script("bar.qml")
        self.assertNotIn('if (root.alwaysOn) toVoice("auto on")', qml)
        self.assertIn("root.alwaysOn && root.micConsent", qml)

    def test_tray_has_setup_and_settings(self):
        py = script("bar.py")
        self.assertIn('"Set up Nimbus"', py)
        self.assertIn('"Settings"', py)

    def test_hotkey_failure_is_not_a_transient_status_line(self):
        py = script("bar.py")
        self.assertNotIn("Hotkey taken by another program", py)
        self.assertIn('"hotkey_result"', py)


@unittest.skipIf(bar is None, "PySide6 not installed")
class HostInQml(unittest.TestCase):
    """bar.qml loaded offscreen with the real Bridge (no child processes): the onboarding wiring, end to end."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtGui import QGuiApplication
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def pump(self, ms=60):
        from PySide6.QtCore import QEventLoop, QTimer
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def start(self, argv=("--first-run",), settings=None, first_run="fresh_install", consumed=False):
        from PySide6.QtCore import QUrl
        from PySide6.QtQuick import QQuickView
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        fr = dict(FIX["first_run"][first_run], consumed=consumed) if first_run else None
        view = QQuickView()
        with mock.patch.object(bar, "Child"), mock.patch.object(bar, "read_first_run", return_value=fr), \
                mock.patch.object(bar, "load_hotkeys", return_value=dict(bar.DEFAULT_HOTKEYS)):
            self.bridge = bar.Bridge(view, "", False, bar.parse_args(list(argv)))
        self.bridge.settings_path = tmp / "settings.json"
        if settings is not None:
            self.bridge.settings_path.write_text(json.dumps(settings), "utf-8")
        self.bridge.nimbusd = mock.Mock()
        self.bridge.voice_proc = mock.Mock()
        self.consume = mock.patch.object(bar, "consume_first_run").start()
        self.addCleanup(mock.patch.stopall)
        view.rootContext().setContextProperty("bridge", self.bridge)
        view.setResizeMode(QQuickView.SizeRootObjectToView)
        view.resize(1280, 680)   # the bloom window is the monitor's work area
        view.setSource(QUrl.fromLocalFile(str(bar.build_qml(tmp / "qml"))))
        self.assertEqual([e.toString() for e in view.errors()], [])
        view.show()
        self.addCleanup(view.close)
        self.view, self.root = view, view.rootObject()
        self.pump()

    def ev(self, name, data):
        self.bridge.client.emit(json.dumps({"ev": name, "data": data}))
        self.pump(20)

    def prop(self, name):
        v = self.root.property(name)
        return v.toVariant() if hasattr(v, "toVariant") else v

    def voice_lines(self):
        return [c.args[0] for c in self.bridge.voice_proc.write.call_args_list]

    def sent(self):
        return [json.loads(c.args[0]) for c in self.bridge.nimbusd.write.call_args_list]

    def test_first_run_opens_the_wizard_once_the_daemon_reports_onboarding(self):
        self.start()
        self.assertFalse(self.root.property("wizardOpen"))      # nothing to show before the daemon has said anything
        self.ev("onboarding", FIX["onboarding"]["first_run"])
        self.assertTrue(self.root.property("wizardOpen"))
        self.consume.assert_called()                             # first-run.json is stamped, a restart will not reopen it

    def test_a_finished_onboarding_is_not_replayed_by_a_repair_install(self):
        self.start()                                              # --first-run is passed by every install.ps1 launch
        self.ev("onboarding", FIX["onboarding"]["done"])
        self.assertFalse(self.root.property("wizardOpen"))

    def test_plain_start_does_not_open_it(self):
        self.start(argv=(), first_run="used_already", consumed=True)
        self.ev("onboarding", FIX["onboarding"]["first_run"])
        self.assertFalse(self.root.property("wizardOpen"))

    def test_setup_flag_forces_it(self):
        self.start(argv=("--setup",), first_run=None)
        self.ev("onboarding", FIX["onboarding"]["done"])
        self.assertTrue(self.root.property("wizardOpen"))

    def test_the_microphone_stays_closed_until_the_mic_step_passes(self):
        self.start(settings={})
        self.assertFalse(self.root.property("micConsent"))
        self.bridge.voice.emit(json.dumps({"ready": True}))
        self.pump()
        self.assertNotIn("auto on", self.voice_lines())
        self.ev("onboarding", dict(FIX["onboarding"]["first_run"], steps=[{"id": "mic", "status": "skip"}]))
        self.assertNotIn("auto on", self.voice_lines())          # "Use typing only" is not consent
        self.ev("onboarding", dict(FIX["onboarding"]["first_run"], steps=[{"id": "mic", "status": "ok"}]))
        self.assertTrue(self.root.property("micConsent"))
        self.assertIn("auto on", self.voice_lines())             # and it is remembered
        self.assertTrue(json.loads(self.bridge.settings_path.read_text("utf-8"))["micConsent"])

    def test_an_existing_user_keeps_always_listening(self):
        self.start(argv=(), first_run=None, settings={"v": 2, "alwaysOn": True})
        self.assertTrue(self.root.property("micConsent"))
        self.bridge.voice.emit(json.dumps({"ready": True}))
        self.pump()
        self.assertIn("auto on", self.voice_lines())

    def test_a_fresh_install_whose_settings_file_predates_the_mic_step_is_not_grandfathered(self):
        self.start(settings={"v": 2, "alwaysOn": True})          # first-run.json exists: this is a new install
        self.assertFalse(self.root.property("micConsent"))

    def test_an_explicit_no_is_kept(self):
        self.start(argv=(), first_run=None, settings={"v": 2, "alwaysOn": True, "micConsent": False})
        self.assertFalse(self.root.property("micConsent"))

    def test_voice_lines_reach_the_router(self):
        self.start()
        self.bridge.voice.emit(json.dumps({"ev": "level", "level": 0.4, "peak": 0.6}))
        self.bridge.voice.emit(json.dumps({"ev": "voice_status", "phase": "downloading", "pct": 42, "device": "cpu"}))
        self.pump()
        live = self.prop("obLive")  # renamed from "live" when the live-pill ListModel (id: live) was merged in
        self.assertAlmostEqual(live["mic_level"]["level"], 0.4)
        self.assertEqual(live["voice_status"]["phase"], "downloading")
        self.assertEqual(live["voice_status"]["pct"], 42)

    def test_a_hotkey_conflict_stays_in_live_state(self):
        self.start()
        res = bar.hotkey_result("Ctrl+Space", False, alternative="Ctrl+Shift+Space")
        self.ev("hotkey_result", dict(res, action="toggle"))
        self.assertEqual(len(self.prop("hotkeyFailures")), 1)
        self.ev("hotkey_result", bar.hotkey_result("Ctrl+Shift+Space", True) | {"action": "toggle"})
        self.assertEqual(len(self.prop("hotkeyFailures")), 0)

    def test_mic_commands_from_the_wizard_also_go_to_the_voice_process(self):
        self.start()
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt
        QMetaObject.invokeMethod(self.root, "fromWizard", Qt.DirectConnection, Q_ARG("QVariant", "mic_meter"), Q_ARG("QVariant", {"on": True}))
        QMetaObject.invokeMethod(self.root, "fromWizard", Qt.DirectConnection, Q_ARG("QVariant", "mic_select"), Q_ARG("QVariant", {"id": "usb-1"}))
        self.assertIn({"cmd": "meter", "on": True}, [json.loads(l) for l in self.voice_lines() if l.startswith("{")])   # MicCard also sends plain "mic meter off"
        self.assertIn({"cmd": "mic", "id": "usb-1"}, [json.loads(l) for l in self.voice_lines() if l.startswith("{")])   # MicCard also sends plain "mic meter off"
        self.assertIn("mic_meter", [m["cmd"] for m in self.sent()])

    def test_tray_signals_open_the_wizard_and_settings(self):
        self.start(argv=(), first_run=None)
        self.ev("onboarding", FIX["onboarding"]["done"])
        self.bridge.openSettings.emit("setup")
        self.pump()
        self.assertTrue(self.root.property("fullSettingsOpen"))     # one settings window: Setup is a page of it
        self.assertEqual(self.root.property("settingsStart"), "setup")
        self.bridge.openWizard.emit("")
        self.pump()
        self.assertTrue(self.root.property("wizardOpen"))
        self.assertFalse(self.root.property("fullSettingsOpen"))

    def test_open_discover_event_shows_the_discover_page(self):
        self.start(argv=(), first_run=None)
        self.ev("open_discover", {})
        # the full settings window (same as Linux), not the older card: it opens on the Discover section
        self.assertTrue(self.root.property("fullSettingsOpen"))
        self.assertEqual(self.root.property("settingsStart"), "discover")

    def test_launch_at_login_shows_and_sets_the_real_autostart(self):
        import time
        from PySide6.QtCore import Q_ARG, QMetaObject, Qt
        with mock.patch.object(bar, "autostart_enabled", return_value=True), \
                mock.patch.object(bar, "set_autostart", return_value=False) as sa:
            self.start(argv=(), first_run=None)
            self.assertFalse(self.prop("launchAtLogin"))
            QMetaObject.invokeMethod(self.root, "refreshLaunchAtLogin", Qt.DirectConnection)
            for _ in range(100):
                self.pump(5)
                if self.prop("launchAtLogin"):
                    break
                time.sleep(0.01)
            self.assertTrue(self.prop("launchAtLogin"))            # read from the Start-up shortcut / task, not assumed
            QMetaObject.invokeMethod(self.root, "setLaunchAtLogin", Qt.DirectConnection, Q_ARG("QVariant", False))
            for _ in range(100):
                self.pump(5)
                if sa.called and not self.prop("launchAtLogin"):
                    break
                time.sleep(0.01)
            self.assertTrue(sa.called)
            self.assertIs(sa.call_args.args[0], False)             # the toggle reached set_autostart
            self.assertFalse(self.prop("launchAtLogin"))

    def test_the_widget_layer_switch_reaches_the_widget_windows_and_is_kept(self):
        self.start(argv=(), first_run=None)
        seen = []
        self.bridge.widgetLayerChanged.connect(seen.append)
        self.root.setProperty("widgetLayerVisible", False)
        self.pump()
        self.assertEqual(seen, [False])
        from PySide6.QtCore import QMetaObject, Qt
        QMetaObject.invokeMethod(self.root, "saveSettings", Qt.DirectConnection)
        self.assertIs(json.loads(self.bridge.loadSettings()).get("widgetLayerVisible"), False)

    def test_the_new_hotkey_actions_do_their_job(self):
        self.start(argv=(), first_run=None)
        self.bridge.hotkeyAction.emit("rewrite")
        self.bridge.hotkeyAction.emit("read_selection")
        self.pump()
        cmds = self.sent()
        self.assertIn({"cmd": "rewrite", "preset": "proofread"}, cmds)
        self.assertIn({"cmd": "tts_read"}, cmds)
        self.bridge.hotkeyAction.emit("mute")
        self.bridge.hotkeyAction.emit("listen_only")
        self.bridge.hotkeyAction.emit("listen_only")
        self.pump()
        lines = self.voice_lines()
        self.assertIn("mute", lines)
        self.assertEqual([l for l in lines if l.startswith("listen_only")], ["listen_only on", "listen_only off"])

    def test_pages_see_the_published_state(self):
        self.start()
        self.ev("onboarding", FIX["onboarding"]["done"])
        self.assertEqual(json.loads(self.bridge.onboardingState)["ob"]["phase"], "done")


class InstallScripts(unittest.TestCase):
    def test_the_to_do_wall_and_the_sign_in_window_are_gone(self):
        ps = script("install.ps1")
        for phrase in FIX["script_removed_phrases"]:
            self.assertNotIn(phrase, ps, phrase)
        # the one place cmd.exe may still appear is behind the opt-in switch
        for m in re.finditer(r"cmd\.exe", ps):
            if "rmdir" in ps[m.start():ps.index("\n", m.start())]:
                continue   # -Uninstall: the detached command that deletes the folder this script runs from
            before = ps[:m.start()]
            self.assertIn("$OpenClaudeSignin", before[before.rindex("if ("):], "cmd.exe outside the opt-in switch")

    def test_required_phrases(self):
        for name, phrases in FIX["script_required_phrases"].items():
            text = script(name)
            for p in phrases:
                self.assertIn(p, text, f"{name}: {p}")

    def test_the_installer_ends_with_one_calm_line(self):
        ps = script("install.ps1")
        tail = ps[ps.index("# ---------------------------------------------------------------- done"):]
        self.assertEqual(len(re.findall(r"Say '", tail)), 2)    # the launched wording, or the not-launched wording
        self.assertNotIn("!", re.sub(r"-not|-ne|!=", "", tail))

    def test_first_run_json_is_written_before_the_launch(self):
        ps = script("install.ps1")
        self.assertLess(ps.index("first-run.json"), ps.index("Start-Process -FilePath $Pyw"))
        self.assertLess(ps.index("$marker = [ordered]@{"), ps.index("Start-Process -FilePath $Pyw"))

    def test_launch_passes_first_run_but_shortcuts_do_not(self):
        ps = script("install.ps1")
        self.assertIn("($BarArgs + ' --first-run')", ps)
        self.assertNotIn("--first-run'", ps[ps.index("$BarArgs ="):ps.index("function Shortcut")])

    def test_failure_names_the_log(self):
        ps = script("install.ps1")
        trap = ps[ps.index("trap {"):ps.index("# A running Nimbus")]
        self.assertIn("$Log", trap)
        self.assertIn("exit 1", trap)

    def test_a_repair_does_not_replay_the_wizard(self):
        ps = script("install.ps1")
        self.assertIn("onboarding.json", ps)
        self.assertRegex(ps, r"-not \(Test-Path \$ObState\)")

    def test_claude_new_is_set_in_script_scope(self):
        self.assertIn("$script:ClaudeNew = $true", script("install.ps1"))

    def test_finish_page_has_no_terminal_checkbox(self):
        iss = script("nimbus.iss")
        self.assertNotRegex(iss, r"(?im)^\[Run\]")
        self.assertNotIn("postinstall", iss)
        self.assertNotIn("cmd", iss.replace("MsgBox", "").lower().replace("cmd /", "x"))

    def test_get_ps1_fails_loudly(self):
        ps = script("get.ps1")
        self.assertIn("-NoPause", ps)
        catch = ps[ps.rindex("} catch {"):]
        self.assertIn("exit 1", catch)
        self.assertIn("Write-Host", catch)

    def test_balanced_braces_in_every_script(self):
        for name in ("install.ps1", "get.ps1"):
            text = re.sub(r'@"\r?\n.*?\r?\n"@|<#.*?#>|"(?:[^"`]|`.)*"|\'(?:[^\']|\'\')*\'|#[^\n]*', "", script(name), flags=re.S)   # here-strings, comments, strings
            self.assertEqual(text.count("{"), text.count("}"), name)
            self.assertEqual(text.count("("), text.count(")"), name)

    @unittest.skipUnless(shutil.which("pwsh"), "pwsh not installed: the static checks above stand in for a parse")
    def test_powershell_parses(self):
        for name in ("install.ps1", "get.ps1"):
            code = ("$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("
                    f"'{ROOT / 'windows' / name}',[ref]$null,[ref]$e);if($e){{$e|ForEach-Object{{$_.Message}};exit 1}}")
            r = subprocess.run(["pwsh", "-NoProfile", "-Command", code], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class Docs(unittest.TestCase):
    def test_windows_doc_covers_first_run(self):
        doc = (ROOT / "docs" / "WINDOWS.md").read_text("utf-8")
        for term in ("first-run.json", "SmartScreen", "install.log", "Set up Nimbus", "Ctrl+Alt+Space", "More info", "Run anyway"):
            self.assertIn(term, doc, term)


if __name__ == "__main__":
    unittest.main()
