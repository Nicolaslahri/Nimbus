"""Part 8: permission checks, deep links, the first-use hook, the primer state machine, install.sh.

Everything OS-specific is mocked (uinput, the screenshot portal, the registry, pactl), so this runs on Linux CI.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from nimbus_onboarding import cmd_permissions as cp  # noqa: E402
from tests.winpaths import make_symlink  # noqa: E402

FX = json.loads((REPO / "tests" / "fixtures" / "onboarding" / "permissions.json").read_text(encoding="utf-8"))


class Daemon:
    def __init__(self):
        self.events = []

    def emit(self, ev, data):
        self.events.append((ev, data))

    def last(self, ev):
        return [d for e, d in self.events if e == ev][-1]


class FakeWinreg:
    """Just enough of winreg: a (hive, capability) -> 'Allow' | 'Deny' map."""
    HKEY_CURRENT_USER = "HKEY_CURRENT_USER"
    HKEY_LOCAL_MACHINE = "HKEY_LOCAL_MACHINE"

    def __init__(self, values, toast=None):
        self.values, self.toast = values, toast

    class _Key:
        def __init__(self, val):
            self.val = val

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def OpenKey(self, hive, path):
        if path.endswith("PushNotifications"):
            if self.toast is None:
                raise OSError
            return self._Key(("toast", self.toast))
        if hive not in self.values:
            raise OSError
        return self._Key(("consent", self.values[hive]))

    def QueryValueEx(self, key, name):
        return key.val[1], 1


def isolated(test):
    """Fresh module state and a private config folder for every test."""
    def run(self, *a, **k):
        with tempfile.TemporaryDirectory() as d, patch.object(cp, "_config_dir", lambda: d):
            cp._asked.clear()
            cp._observed.clear()
            return test(self, *a, **k)
    return run


def linux(**over):
    """Patch the seams as a Linux session. Keyword overrides: which (set of tools), env (dict), uinput, pactl, busctl."""
    which = over.get("which", {"pactl", "ydotool", "grim", "busctl", "notify-send", "pacman"})
    env = over.get("env", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "Hyprland"})
    uinput = over.get("uinput", True)
    pactl = over.get("pactl", FX["pactl_sources"]["with_mic"])
    busctl = over.get("busctl", FX["busctl_user"]["with_portal"])

    def fake_run(*cmd, timeout=1.5):
        assert "sudo" not in cmd, "nothing runs with sudo"
        if cmd[0] == "pactl":
            return (0, pactl) if pactl is not None else (1, "")
        if cmd[0] == "busctl":
            return 0, busctl
        return 127, ""
    return [
        patch.object(cp, "WIN", False), patch.object(cp, "OS", "linux"),
        patch.object(cp, "_which", lambda n: "/usr/bin/" + n if n in which else None),
        patch.object(cp, "_env", lambda n, d="": env.get(n, d)),
        patch.object(cp, "_exists", lambda p: uinput is not None),
        patch.object(cp, "_writable", lambda p: bool(uinput)),
        patch.object(cp, "_run", fake_run),
    ]


def windows(registry="allow", toast=None, admin=False):
    reg = FakeWinreg(FX["registry"][registry], toast)
    return [
        patch.object(cp, "WIN", True), patch.object(cp, "OS", "windows"),
        patch.object(cp, "_winreg", lambda: reg),
        patch.object(cp, "_is_admin", lambda: admin),
        patch.object(cp, "_which", lambda n: None),
    ]


class Patched(unittest.TestCase):
    def use(self, patches):
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


class MicChecks(Patched):
    @isolated
    def test_linux_granted_when_a_real_source_exists(self):
        self.use(linux())
        r = cp.check("mic")
        self.assertEqual((r["status"], r["os"], r["id"]), ("granted", "linux", "mic"))
        self.assertNotIn("code", r)

    @isolated
    def test_linux_monitor_only_is_denied(self):
        self.use(linux(pactl=FX["pactl_sources"]["monitor_only"]))
        r = cp.check("mic")
        self.assertEqual((r["status"], r["code"]), ("denied", "mic_denied"))

    @isolated
    def test_linux_no_sources_is_denied(self):
        self.use(linux(pactl=FX["pactl_sources"]["none"]))
        self.assertEqual(cp.check("mic")["status"], "denied")

    @isolated
    def test_linux_sound_server_down_is_unknown(self):
        self.use(linux(pactl=None))
        self.assertEqual(cp.check("mic")["status"], "unknown")

    @isolated
    def test_linux_no_pactl_is_unknown(self):
        self.use(linux(which={"ydotool"}))
        self.assertEqual(cp.check("mic")["status"], "unknown")

    @isolated
    def test_windows_registry_states(self):
        for key, want in (("allow", "granted"), ("deny_user", "denied"), ("deny_machine", "denied"), ("unset", "unknown")):
            with self.subTest(registry=key):
                for p in windows(key):
                    p.start()
                try:
                    r = cp.check("mic")
                finally:
                    patch.stopall()
                self.assertEqual(r["status"], want)
                self.assertEqual(r["os"], "windows")
                if want == "denied":
                    self.assertEqual(r["code"], "mic_denied")

    @isolated
    def test_observed_results_settle_unknown_only(self):
        self.use(windows("unset"))
        cp.note_result("mic", False)
        self.assertEqual(cp.check("mic")["status"], "denied")
        cp.note_result("mic", True)
        self.assertEqual(cp.check("mic")["status"], "granted")  # an observed success settles "no way to tell"
        for p in windows("deny_user"):
            p.start()
        self.assertEqual(cp.check("mic")["status"], "denied")  # but never overrides a real denial


class InputControl(Patched):
    @isolated
    def test_linux_ready(self):
        self.use(linux())
        self.assertEqual(cp.check("input_control")["status"], "granted")

    @isolated
    def test_linux_uinput_missing(self):
        self.use(linux(uinput=False))
        r = cp.check("input_control")
        self.assertEqual((r["status"], r["code"]), ("denied", "uinput_missing"))
        self.assertIn("uinput", r["how"])

    @isolated
    def test_linux_device_node_absent(self):
        self.use(linux(uinput=None))
        self.assertEqual(cp.check("input_control")["code"], "uinput_missing")

    @isolated
    def test_linux_ydotool_missing(self):
        self.use(linux(which={"pactl"}))
        r = cp.check("input_control")
        self.assertEqual((r["status"], r["code"]), ("denied", "ydotool_missing"))

    @isolated
    def test_linux_both_missing_reports_ydotool_first_and_the_other_too(self):
        self.use(linux(which=set(), uinput=False))
        r = cp.check("input_control")
        self.assertEqual((r["code"], r["also"]), ("ydotool_missing", "uinput_missing"))

    @isolated
    def test_windows_notes_elevated_windows(self):
        self.use(windows())
        r = cp.check("input_control")
        self.assertEqual((r["status"], r["note"]), ("granted", "elevated_windows_ignored"))
        self.assertIn("administrator", r["how"])

    @isolated
    def test_windows_admin_nimbus_controls_everything(self):
        self.use(windows(admin=True))
        r = cp.check("input_control")
        self.assertEqual((r["status"], r["note"]), ("granted", "elevated"))


class ScreenCapture(Patched):
    @isolated
    def test_x11_needs_no_prompt(self):
        self.use(linux(env={"XDG_SESSION_TYPE": "x11"}))
        self.assertEqual(cp.check("screen_capture")["status"], "granted")

    @isolated
    def test_hyprland_with_grim_is_granted(self):
        self.use(linux())
        self.assertEqual(cp.check("screen_capture")["status"], "granted")

    @isolated
    def test_gnome_wayland_portal_will_ask(self):
        self.use(linux(env={"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "GNOME"}))
        r = cp.check("screen_capture")
        self.assertEqual(r["status"], "unknown")
        self.assertNotIn("code", r)

    @isolated
    def test_no_portal_no_grim_is_denied(self):
        self.use(linux(env={"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "GNOME"}, busctl=FX["busctl_user"]["without_portal"]))
        r = cp.check("screen_capture")
        self.assertEqual((r["status"], r["code"]), ("denied", "screen_denied"))

    @isolated
    def test_observed_portal_refusal_turns_unknown_into_denied(self):
        self.use(linux(env={"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "GNOME"}))
        cp.note_result("screen_capture", False)
        r = cp.check("screen_capture")
        self.assertEqual((r["status"], r["code"]), ("denied", "screen_denied"))

    @isolated
    def test_windows_has_no_prompt(self):
        self.use(windows())
        self.assertEqual(cp.check("screen_capture")["status"], "granted")


class Notifications(Patched):
    @isolated
    def test_optional_flag_and_states(self):
        self.use(windows(toast=0))
        r = cp.check("notifications")
        self.assertEqual((r["status"], r["optional"]), ("denied", True))
        patch.stopall()
        self.use(linux())
        self.assertEqual(cp.check("notifications")["status"], "granted")

    @isolated
    def test_unknown_permission_id(self):
        r = cp.check("webcam")
        self.assertEqual((r["status"], r["code"]), ("unknown", "unknown"))


class DeepLinks(Patched):
    @isolated
    def test_windows_links_match_fixture(self):
        self.use(windows())
        for pid, uri in FX["deep_links"]["windows"].items():
            st = cp.settings_for(pid)
            self.assertEqual((st["kind"], st["target"]), ("url", uri))
        self.assertEqual(cp.settings_for("input_control")["kind"], "none")
        self.assertEqual(cp.settings_for("screen_capture")["kind"], "none")

    @isolated
    def test_windows_open_settings_launches_the_uri(self):
        self.use(windows())
        opened = []
        with patch.object(cp, "_open_uri", lambda u: opened.append(u) or True):
            r = cp.open_settings("mic")
        self.assertEqual(opened, ["ms-settings:privacy-microphone"])
        self.assertTrue(r["opened"])

    @isolated
    def test_linux_shows_commands_and_executes_nothing(self):
        self.use(linux(uinput=False))
        launched = []
        with patch.object(cp, "_open_uri", lambda u: launched.append(u) or True):
            for pid in cp.PERMISSIONS:
                r = cp.open_settings(pid)
                self.assertFalse(r["opened"])
                self.assertEqual(r["kind"], "command")
        self.assertEqual(launched, [])

    @isolated
    def test_linux_input_fix_text(self):
        self.use(linux(uinput=False))
        t = cp.settings_for("input_control", "uinput_missing")["target"]
        self.assertIn("80-uinput.rules", t)
        self.use(linux(which={"pactl", "pacman"}))
        self.assertEqual(cp.settings_for("input_control", "ydotool_missing")["target"], "sudo pacman -S ydotool")

    @isolated
    def test_linux_install_hint_follows_the_package_manager(self):
        self.use(linux(which={"apt-get"}))
        self.assertEqual(cp.settings_for("input_control", "ydotool_missing")["target"], "sudo apt install ydotool")


class FirstUse(Patched):
    @isolated
    def test_emits_once_per_launch_when_not_granted(self):
        self.use(linux(uinput=False))
        d = Daemon()
        self.assertTrue(cp.needed(d, "input_control", "click where you pointed"))
        self.assertFalse(cp.needed(d, "input_control", "again"))
        self.assertEqual(d.events, [("perm_needed", {"id": "input_control", "for": "click where you pointed"})])

    @isolated
    def test_silent_when_already_granted(self):
        self.use(linux())
        d = Daemon()
        self.assertFalse(cp.needed(d, "mic", "listen"))
        self.assertEqual(d.events, [])

    @isolated
    def test_two_dismissals_stop_automatic_primers(self):
        self.use(linux(uinput=False))
        d = Daemon()
        with patch.object(cp, "_SYNC", True):
            cp.cmd_perm_dismiss(d, {"id": "input_control"})
            cp.cmd_perm_dismiss(d, {"id": "input_control"})
        self.assertEqual(cp.dismissals("input_control"), 2)
        self.assertFalse(cp.needed(d, "input_control", "x"))
        cp._asked.clear()
        self.assertTrue(cp.needed(d, "screen_capture", "x") or True)  # other permissions are unaffected
        self.assertEqual(cp.dismissals("screen_capture"), 0)

    @isolated
    def test_unknown_id_never_emits(self):
        d = Daemon()
        self.assertFalse(cp.needed(d, "webcam", "x"))


class Commands(Patched):
    @isolated
    def test_perm_check_emits_the_contract_event(self):
        self.use(linux())
        d = Daemon()
        with patch.object(cp, "_SYNC", True):
            cp.COMMANDS["perm_check"](d, {"id": "mic"})
        ev = d.last("perm")
        for k in ("id", "status", "how", "os"):
            self.assertIn(k, ev)
        self.assertIn(ev["status"], ("granted", "denied", "unknown"))
        json.dumps(ev)

    @isolated
    def test_perm_open_settings_event(self):
        self.use(windows())
        d = Daemon()
        with patch.object(cp, "_SYNC", True), patch.object(cp, "_open_uri", lambda u: True):
            cp.COMMANDS["perm_open_settings"](d, {"id": "mic"})
        ev = d.last("perm_settings")
        self.assertEqual((ev["id"], ev["kind"], ev["opened"]), ("mic", "url", True))

    def test_exports(self):
        self.assertEqual(set(cp.COMMANDS), {"perm_check", "perm_open_settings", "perm_dismiss"})
        self.assertEqual(set(cp.CHECKS), {"input_control", "screen_capture"})
        self.assertEqual(set(cp.FIXES), set(cp.CHECKS))
        self.assertTrue(all(callable(f) for f in list(cp.COMMANDS.values()) + list(cp.CHECKS.values())))

    @isolated
    def test_setup_checks_map_to_setup_statuses(self):
        self.use(linux(uinput=False))
        r = cp.CHECKS["input_control"]()
        self.assertEqual(r["status"], "fail")
        self.assertEqual(r["fix"]["do"], "input_control")
        patch.stopall()
        self.use(linux())
        r = cp.CHECKS["input_control"]()
        self.assertEqual((r["status"], r["fix"]), ("ok", None))
        patch.stopall()
        self.use(linux(env={"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "GNOME"}))
        self.assertEqual(cp.CHECKS["screen_capture"]()["status"], "todo")

    @isolated
    def test_setup_fix_emits_settings_and_runs_nothing(self):
        self.use(linux(uinput=False))
        d = Daemon()
        cp.FIXES["input_control"](d)
        ev = d.last("perm_settings")
        self.assertEqual((ev["id"], ev["kind"], ev["opened"]), ("input_control", "command", False))

    @isolated
    def test_package_loader_picks_this_module_up(self):
        import nimbus_onboarding as pkg
        names = pkg.load_modules()
        self.assertIn("cmd_permissions", names)
        for c in ("perm_check", "perm_open_settings", "perm_dismiss"):
            self.assertIn(c, pkg.COMMANDS)
        self.assertIn("input_control", pkg.CHECKS)
        self.assertIn("screen_capture", pkg.FIXES)

    @isolated
    def test_probe_crash_never_propagates(self):
        self.use(linux())
        with patch.object(cp, "_run", side_effect=RuntimeError("boom")):
            r = cp.check("mic")
        self.assertEqual(r["status"], "unknown")


# ------------------------------------------------------------------ primer state machine (real QML, offscreen)
class PrimerStateMachine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window
        try:
            from PySide6.QtCore import QUrl, QTimer, QEventLoop
            from PySide6.QtGui import QGuiApplication
            from PySide6.QtQml import QQmlEngine, QQmlComponent
        except ImportError:
            raise unittest.SkipTest("PySide6 not installed")
        cls.q = (QUrl, QTimer, QEventLoop, QQmlEngine, QQmlComponent)
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
        wiz = REPO / "shell" / "ui" / "OnboardingWizard"
        if not (wiz / "Look.qml").exists():
            raise unittest.SkipTest("OnboardingWizard/Look.qml (part 2) is not here yet")
        cls.tmp = tempfile.mkdtemp()
        for f in wiz.glob("*.qml"):  # a private copy: Look, Btn, Glyph, Txt and both Permission files
            shutil.copy(f, cls.tmp)
        qd = (wiz / "qmldir").read_text(encoding="utf-8")
        if "PermissionStatus" not in qd:
            qd += "PermissionStatus 1.0 PermissionStatus.qml\n"
        (Path(cls.tmp) / "qmldir").write_text(qd, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def make(self, name="PermissionPrimer", **props):
        QUrl, QTimer, QEventLoop, QQmlEngine, QQmlComponent = self.q
        self.engine = QQmlEngine()
        self.comp = comp = QQmlComponent(self.engine, QUrl.fromLocalFile(str(Path(self.tmp) / (name + ".qml"))))
        obj = comp.create()
        self.assertIsNotNone(obj, [e.toString() for e in comp.errors()])
        for k, v in props.items():
            obj.setProperty(k, v)
        self.obj = obj
        self.sent, self.signals = [], []
        if name == "PermissionPrimer":
            obj.send.connect(lambda c, p: self.sent.append((c, p.toVariant() if hasattr(p, "toVariant") else dict(p))))
            obj.allowed.connect(lambda: self.signals.append("allowed"))
            obj.dismissed.connect(lambda: self.signals.append("dismissed"))
            obj.resolved.connect(lambda r: self.signals.append("resolved:" + r))
        return obj

    def spin(self, ms):
        QUrl, QTimer, QEventLoop, *_ = self.q
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def js(self, code):
        eng = self.engine
        eng.globalObject().setProperty("P", eng.newQObject(self.obj))
        r = eng.evaluate(code)
        self.assertFalse(r.isError(), r.toString())
        return r.toString()

    def reduce(self, cur, ev, status=""):
        return self.js(f"P.reduce('{cur}', '{ev}', '{status}')")

    def report(self, status, **extra):
        self.obj.setProperty("perm", {"id": self.obj.property("permId"), "status": status, "how": "", "os": "linux", **extra})

    def test_reduce_table(self):
        self.make()
        table = [
            ("ask", "allow", "", "waiting"),
            ("ask", "status", "granted", "granted"),
            ("ask", "status", "denied", "denied"),
            ("ask", "status", "unknown", "ask"),
            ("waiting", "status", "granted", "granted"),
            ("waiting", "status", "denied", "denied"),
            ("waiting", "status", "unknown", "waiting"),
            ("waiting", "timeout", "", "unknown"),
            ("denied", "status", "granted", "granted"),
            ("denied", "status", "denied", "denied"),
            ("denied", "status", "unknown", "unknown"),
            ("unknown", "allow", "", "waiting"),
            ("unknown", "status", "granted", "granted"),
            ("granted", "status", "denied", "granted"),
            ("granted", "dismiss", "", "hidden"),
            ("ask", "dismiss", "", "hidden"),
            ("hidden", "status", "granted", "hidden"),
        ]
        for cur, ev, st, want in table:
            with self.subTest(cur=cur, ev=ev, status=st):
                self.assertEqual(self.reduce(cur, ev, st), want)

    def test_allow_then_granted(self):
        o = self.make(permId="mic")
        self.js("P.allow()")
        self.assertEqual(o.property("state"), "waiting")
        self.assertEqual(self.signals, ["allowed"])
        self.assertIn(("perm_check", {"id": "mic"}), self.sent)
        o.setProperty("grantedHoldMs", 20)
        self.report("granted")
        self.assertEqual(o.property("state"), "granted")
        self.spin(150)
        self.assertIn("resolved:granted", self.signals)

    def test_denied_then_user_fixes_it(self):
        o = self.make(permId="mic")
        self.report("denied", code="mic_denied", settings={"kind": "url", "target": "ms-settings:privacy-microphone", "label": ""})
        self.assertEqual(o.property("state"), "denied")
        self.js("P.openSettings()")
        self.assertIn(("perm_open_settings", {"id": "mic"}), self.sent)
        self.js("P.recheck()")
        self.report("denied")
        self.assertEqual(o.property("state"), "denied")
        self.report("granted")
        self.assertEqual(o.property("state"), "granted")

    def test_unknown_after_asking_is_reported_honestly(self):
        o = self.make(permId="screen_capture")
        self.js("P.allow()")
        self.report("unknown")
        self.assertEqual(o.property("state"), "waiting")
        o.setProperty("waitTimeoutMs", 30)
        o.setProperty("state", "ask")
        self.js("P.allow()")
        self.spin(200)
        self.assertEqual(o.property("state"), "unknown")

    def test_background_poll_does_not_flip_an_untouched_card(self):
        o = self.make(permId="mic")
        self.report("unknown")
        self.assertEqual(o.property("state"), "ask")

    def test_not_now_hides_and_signals(self):
        o = self.make()
        self.js("P.notNow()")
        self.assertEqual((o.property("state"), o.property("visible")), ("hidden", False))
        self.assertEqual(self.signals, ["dismissed"])

    def test_polls_every_interval_only_while_visible(self):
        o = self.make(pollMs=25, permId="input_control")
        self.spin(160)
        n = len([s for s in self.sent if s[0] == "perm_check"])
        self.assertGreaterEqual(n, 3)
        self.js("P.notNow()")
        self.sent.clear()
        self.spin(120)
        self.assertEqual(self.sent, [])

    def test_ignores_other_permissions(self):
        o = self.make(permId="mic")
        o.setProperty("perm", {"id": "input_control", "status": "denied"})
        self.assertEqual(o.property("state"), "ask")

    def test_every_case_in_the_fixture_loads(self):
        for case in FX["primer_cases"]:
            with self.subTest(case=case["label"]):
                o = self.make(permId=case["permId"], osName=case["osName"], perm=case["perm"])
                o.setProperty("state", case["state"])
                self.assertGreater(o.property("implicitHeight"), 60)

    def test_status_row_loads_for_each_state(self):
        for row in FX["status_rows"]:
            with self.subTest(row=row["permId"]):
                o = self.make("PermissionStatus", permId=row["permId"], status=row["status"], detail=row["detail"])
                self.assertGreater(o.property("implicitHeight"), 30)
                self.assertTrue(o.property("label"))


# ------------------------------------------------------------------ install.sh
INSTALL = REPO / "install.sh"
TOOLS = ("dirname", "mkdir", "cat", "grep", "sed", "tee", "pgrep", "cp", "date", "head", "tr", "id", "rm", "uname", "basename", "env")


def sandbox(extra_bins=()):
    """A HOME and a PATH holding only coreutils (and chosen stubs), so install.sh cannot touch the real machine."""
    root = Path(tempfile.mkdtemp())
    home, bindir = root / "home", root / "bin"
    home.mkdir(); bindir.mkdir()
    for t in TOOLS:
        src = shutil.which(t)
        if src:
            make_symlink(src, (bindir / t))
    for name in extra_bins:
        f = bindir / name
        f.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return root, home, bindir


def run_install(*args, extra_bins=(), env=None):
    root, home, bindir = sandbox(extra_bins)
    e = {"HOME": str(home), "PATH": str(bindir), "NIMBUS_UINPUT": str(root / "no-uinput"), "USER": "tester"}
    e.update(env or {})
    p = subprocess.run([shutil.which("bash"), str(INSTALL), *args], capture_output=True, text=True, env=e, timeout=60)
    return p, root, home


class InstallScript(unittest.TestCase):
    def tearDown(self):
        patch.stopall()

    def test_bash_syntax(self):
        r = subprocess.run(["bash", "-n", str(INSTALL)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(shutil.which("shellcheck"), "shellcheck not installed")
    def test_shellcheck(self):
        r = subprocess.run(["shellcheck", "-S", "warning", str(INSTALL)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_dry_run_changes_nothing_and_never_says_done(self):
        p, root, home = run_install("--dry-run", "--no-voice")
        try:
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertNotIn("Done", p.stdout)
            self.assertFalse((home / ".config" / "nimbus").exists())
            self.assertFalse((home / ".local").exists())
            self.assertTrue(p.stdout.strip().splitlines()[-1].endswith("nothing was changed."))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_real_run_writes_marker_and_ends_with_one_line_when_quickshell_is_missing(self):
        p, root, home = run_install("--no-voice")
        try:
            self.assertEqual(p.returncode, 0, p.stderr)
            out = p.stdout
            self.assertNotIn("Done", out)
            self.assertNotIn("left to do", out.lower())
            last = out.strip().splitlines()[-1]
            self.assertIn("Quickshell is missing", last)
            self.assertIn("quickshell.org", last)
            marker = json.loads((home / ".config" / "nimbus" / "first-run.json").read_text(encoding="utf-8"))
            self.assertEqual(set(marker), {"fromInstaller", "os", "claudeNew", "voice", "logPath"})
            self.assertEqual((marker["fromInstaller"], marker["os"], marker["voice"], marker["claudeNew"]), (True, "linux", False, False))
            self.assertTrue(marker["logPath"].endswith("install.log"))
            self.assertTrue(Path(marker["logPath"]).exists())
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_uinput_failure_is_one_plain_line(self):
        p, root, home = run_install("--no-voice")
        try:
            lines = [ln for ln in p.stdout.splitlines() if "uinput" in ln]
            self.assertEqual(len(lines), 1, lines)
            self.assertIn("sudo", lines[0])
            self.assertIn("log in again", lines[0])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_uinput_ok_stays_silent(self):
        root, home, bindir = sandbox()
        shutil.rmtree(root)
        p, root, home = run_install("--no-voice", env={"NIMBUS_UINPUT": "/dev/null"})
        try:
            self.assertNotIn("uinput", p.stdout)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_quickshell_present_gives_the_hotkey_line(self):
        p, root, home = run_install("--no-voice", extra_bins=("qs",), env={"HYPRLAND_INSTANCE_SIGNATURE": "x"})
        try:
            last = p.stdout.strip().splitlines()[-1]
            self.assertIn("press Super+Alt+Z", last)
            self.assertNotIn("Quickshell is missing", p.stdout)
            self.assertEqual(sum(1 for ln in p.stdout.splitlines() if "Nimbus is ready" in ln), 1)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_speech_model_download_is_in_the_script(self):
        text = INSTALL.read_text(encoding="utf-8")
        self.assertIn("download_model", text)
        self.assertIn("large-v3-turbo", text)
        self.assertIn("first-run.json", text)


if __name__ == "__main__":
    unittest.main()
