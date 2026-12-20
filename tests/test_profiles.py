"""Profiles (modes): resolving, auto-switching with hysteresis, effects, action gates, OS adapters, the QML chip."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import profiles  # noqa: E402
import quick  # noqa: E402
from tests import tmp_profile  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402


def _isolate(case):
    root = tmp_profile.isolate(case)
    p = mock.patch.object(quick, "STATE", os.path.join(root, "state"))   # quick.STATE is read once at import
    p.start()
    case.addCleanup(p.stop)


def manager(cfg=None, snaps=None, **kw):
    d = tempfile.mkdtemp()
    m = profiles.Manager(load_cfg=lambda: cfg or {}, state_path=os.path.join(d, "state.json"), **kw)
    m.calls, m.events = [], []
    m.effects = profiles.Effects(
        set_dnd=lambda on: m.calls.append(("dnd", on)),
        set_model=lambda x: (m.calls.append(("model", x)), setattr(m, "_model", x)),
        current_model=lambda: getattr(m, "_model", "sonnet"),
        emit=lambda ev, data: m.events.append((ev, data)),
        on_error=lambda what, e: m.calls.append(("error", what, str(e))))
    return m


class Config(unittest.TestCase):
    def test_builtins_and_aliases(self):
        p = profiles.build_profiles({})
        self.assertEqual(set(p), {"work", "gaming", "streaming", "focus"})
        self.assertEqual(p["gaming"]["voice"], "ptt")
        self.assertTrue(p["gaming"]["low_resource"])
        self.assertEqual(profiles.canonical("game", p), "gaming")
        self.assertEqual(profiles.canonical("the Focus", p), "focus")
        self.assertIsNone(profiles.canonical("dark", p))

    def test_overrides_and_custom_are_sanitized(self):
        cfg = {"profiles": {"overrides": {"gaming": {"model": "haiku", "voice": "always"}},
                            "custom": {"Video Editing": {"name": "Editing", "dnd": "yes", "voice": 5,
                                                         "hotkeys": {"stop": False, "bogus": False},
                                                         "actions": {"allow": ["quick:*"]}}},
                            "interval": "fast"}}
        p = profiles.build_profiles(cfg)
        self.assertEqual(p["gaming"]["model"], "haiku")
        self.assertEqual(p["gaming"]["voice"], "always")
        self.assertTrue(p["gaming"]["low_resource"])  # untouched keys survive the override
        e = p["video_editing"]
        self.assertIsNone(e["dnd"])
        self.assertIsNone(e["voice"])
        self.assertEqual(e["hotkeys_off"], ["stop"])
        self.assertEqual(profiles.canonical("editing", p), "video_editing")
        self.assertEqual(profiles.settings(cfg)["interval"], 5.0)

    def test_garbage_config_does_not_raise(self):
        for cfg in ({"profiles": 3}, {"profiles": {"custom": [1], "rules": "x", "overrides": 4}}, {"profiles": None}):
            profiles.build_profiles(cfg)
            profiles.settings(cfg)
            profiles.build_rules(cfg, profiles.build_profiles(cfg))

    def test_known_names_for_quick(self):
        n = profiles.known_names({"profiles": {"custom": {"podcast": {"name": "Podcast Recording"}}}})
        self.assertEqual(n["gaming"], "gaming")
        self.assertEqual(n["game"], "gaming")
        self.assertEqual(n["podcast recording"], "podcast")


class Detect(unittest.TestCase):
    def rules(self, cfg=None):
        cfg = cfg or {}
        return profiles.build_rules(cfg, profiles.build_profiles(cfg))

    def test_game_by_name_and_streaming_wins(self):
        s = profiles.Snapshot(["Firefox", "EldenRing.exe"])
        self.assertEqual(profiles.detect(s, self.rules()), "gaming")
        s = profiles.Snapshot(["eldenring.exe", "obs64.exe"])
        self.assertEqual(profiles.detect(s, self.rules()), "streaming")
        self.assertIsNone(profiles.detect(profiles.Snapshot(["firefox", "code", "steam", "steamwebhelper"]), self.rules()))

    def test_game_by_command_line(self):
        s = profiles.Snapshot(["reaper"], ["reaper SteamLaunch AppId=1245620 -- SteamLinuxRuntime_sniper/_v2-entry-point"])
        self.assertEqual(profiles.detect(s, self.rules()), "gaming")
        s = profiles.Snapshot(["x"], ["z:\\steam\\steamapps\\common\\SomeGame\\some.exe"])
        self.assertEqual(profiles.detect(s, self.rules()), "gaming")
        idle = profiles.Snapshot(["steam"], ["/home/u/.steam/steamapps/common/SteamLinuxRuntime_sniper/pressure-vessel-launcher"])
        self.assertIsNone(profiles.detect(idle, self.rules()))

    def test_wildcards_user_rules_and_builtin_off(self):
        cfg = {"profiles": {"rules": [{"profile": "focus", "apps": ["obsidian", "anki*"]}]}}
        self.assertEqual(profiles.detect(profiles.Snapshot(["Anki.exe"]), self.rules(cfg)), "focus")
        cfg["profiles"]["builtin_rules"] = False
        self.assertIsNone(profiles.detect(profiles.Snapshot(["eldenring"]), self.rules(cfg)))
        self.assertEqual(profiles.detect(profiles.Snapshot(["obsidian"]), self.rules(cfg)), "focus")

    def test_rule_for_unknown_profile_is_ignored(self):
        cfg = {"profiles": {"rules": [{"profile": "nope", "apps": ["x"]}]}}
        self.assertIsNone(profiles.detect(profiles.Snapshot(["x"]), self.rules(cfg)))


class OsAdapters(unittest.TestCase):
    def test_windows_tasklist_is_parsed(self):
        out = '"System Idle Process","0","Services","0","8 K"\n"EldenRing.exe","123","Console","1","900,000 K"\n"obs64.exe","9","Console","1","1 K"\n'
        run = mock.Mock(return_value=subprocess.CompletedProcess([], 0, out, ""))
        s = profiles._windows_snapshot(run)
        self.assertIn("eldenring", s.names)
        self.assertIn("obs64", s.names)
        self.assertEqual(run.call_args[0][0][0], "tasklist")

    def test_windows_toolhelp_unavailable_falls_back_to_tasklist(self):
        if os.name == "nt":
            self.skipTest("this checks the non-Windows failure path")
        self.assertIsNone(profiles._toolhelp_names())  # no kernel32 here: must not raise
        with mock.patch.object(profiles, "WIN", True), mock.patch.object(profiles, "_windows_snapshot",
                                                                          return_value=profiles.Snapshot(["obs64.exe"])):
            self.assertIn("obs64", profiles.snapshot().names)

    def test_windows_tasklist_missing_is_empty(self):
        s = profiles._windows_snapshot(mock.Mock(side_effect=FileNotFoundError()))
        self.assertEqual(s.names, set())

    def test_macos_ps_is_parsed(self):
        out = "/Applications/OBS.app/Contents/MacOS/OBS --foo\n/usr/sbin/cfprefsd agent\n"
        s = profiles._posix_ps_snapshot(mock.Mock(return_value=subprocess.CompletedProcess([], 0, out, "")))
        self.assertIn("obs", s.names)
        self.assertIn("cfprefsd", s.names)

    def test_linux_proc_scan_finds_wine_exe(self):
        with tempfile.TemporaryDirectory() as d:
            for pid, comm, cmd in (("10", "bash", b"bash\0"), ("11", "wine64-preloader", b"Z:\\games\\Foo\\foo.exe\0-x\0")):
                os.makedirs(os.path.join(d, pid))
                Path(d, pid, "comm").write_text(comm + "\n", encoding="utf-8")
                Path(d, pid, "cmdline").write_bytes(cmd)
            os.makedirs(os.path.join(d, "self"))  # not a pid
            s = profiles._linux_snapshot(d)
        self.assertEqual(s.names, {"bash", "wine64-preloader", "foo"})

    def test_missing_proc_is_empty(self):
        self.assertEqual(profiles._linux_snapshot("/nonexistent/proc").names, set())

    def test_snapshot_picks_adapter_by_platform(self):
        with mock.patch.object(profiles, "WIN", True), mock.patch.object(profiles, "_windows_snapshot", return_value="w"):
            self.assertEqual(profiles.snapshot(), "w")
        with mock.patch.object(profiles, "WIN", False), mock.patch("os.path.isdir", return_value=False), \
                mock.patch.object(profiles, "_posix_ps_snapshot", return_value="p"):
            self.assertEqual(profiles.snapshot(), "p")

    def test_config_dir_per_platform(self):
        with mock.patch.object(profiles, "WIN", True), mock.patch.dict(os.environ, {"APPDATA": "C:\\Users\\a\\AppData\\Roaming"}):
            self.assertTrue(profiles.config_dir().endswith("nimbus"))
            self.assertIn("AppData", profiles.config_dir())


class Switching(unittest.TestCase):
    def setUp(self):
        _isolate(self)  # gamemode/state files go to a temp profile, never the real one

    def test_manual_switch_applies_effects_and_pins(self):
        m = manager()
        m.start_calls = None
        m.switch("gaming")
        self.assertEqual(m.current, "gaming")
        self.assertTrue(m.pinned)
        self.assertIn(("dnd", True), m.calls)
        self.assertEqual(m.events[-1][0], "profile")
        self.assertEqual(m.events[-1][1]["voice"], "ptt")
        self.assertEqual(m.events[-1][1]["hotkeys_off"], ["toggle_bar"])
        with self.assertRaises(ValueError):
            m.switch("nonsense")

    def test_dnd_is_released_when_we_set_it_and_not_otherwise(self):
        m = manager()
        m.switch("work")
        self.assertEqual(m.calls, [])  # work does not touch DND the user set themselves
        m.switch("focus")
        m.switch("work")
        self.assertEqual(m.calls, [("dnd", True), ("dnd", False)])

    def test_model_is_swapped_and_restored(self):
        m = manager({"profiles": {"overrides": {"gaming": {"model": "haiku"}}}})
        m.switch("gaming")
        m.switch("work")
        self.assertEqual([c for c in m.calls if c[0] == "model"], [("model", "haiku"), ("model", "sonnet")])
        m.switch("gaming")
        m.switch("focus")  # focus has no model: back to the user's
        self.assertEqual(m._model, "sonnet")

    def test_a_failing_effect_does_not_break_the_switch(self):
        m = manager()
        m.effects.set_dnd = mock.Mock(side_effect=RuntimeError("no notification daemon"))
        m.switch("focus")
        self.assertEqual(m.current, "focus")
        self.assertFalse(m.dnd_by_us)
        self.assertTrue(any(c[0] == "error" for c in m.calls))

    def test_state_survives_restart(self):
        m = manager()
        m.switch("streaming")
        again = profiles.Manager(load_cfg=lambda: {}, state_path=m.state_path)
        self.assertEqual((again.current, again.pinned, again.dnd_by_us), ("streaming", True, True))
        if os.name == "posix":
            assert_mode(self, m.state_path, 0o600)

    def test_corrupt_state_falls_back(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "s.json")
        Path(p).write_text("{not json", encoding="utf-8")
        self.assertEqual(profiles.Manager(load_cfg=lambda: {}, state_path=p).current, "work")
        Path(p).write_text(json.dumps({"current": "ghost", "pinned": "yes"}), encoding="utf-8")
        m = profiles.Manager(load_cfg=lambda: {}, state_path=p)
        self.assertEqual((m.current, m.pinned), ("work", False))


class Auto(unittest.TestCase):
    def setUp(self):
        _isolate(self)  # gamemode/state files go to a temp profile, never the real one

    game = profiles.Snapshot(["eldenring"])
    idle = profiles.Snapshot(["firefox"])

    def test_enter_needs_two_sightings_leave_needs_three(self):
        m = manager()
        self.assertFalse(m.tick(self.game))
        self.assertTrue(m.tick(self.game))
        self.assertEqual(m.current, "gaming")
        self.assertFalse(m.pinned)
        self.assertTrue(any(ev == "card" and d["text"].startswith("Switched automatically") for ev, d in m.events))
        self.assertFalse(m.tick(self.idle))
        self.assertFalse(m.tick(self.idle))
        self.assertTrue(m.tick(self.idle))
        self.assertEqual(m.current, "work")
        self.assertIn(("dnd", False), m.calls)

    def test_a_flicker_does_not_switch(self):
        m = manager()
        m.tick(self.game)
        m.tick(self.idle)
        m.tick(self.game)
        self.assertEqual(m.current, "work")

    def test_pinned_choice_stops_auto_until_asked(self):
        m = manager()
        m.switch("focus")
        for _ in range(4):
            m.tick(self.game)
        self.assertEqual(m.current, "focus")
        m.set_auto(True)
        m.tick(self.game)
        m.tick(self.game)
        self.assertEqual(m.current, "gaming")
        # the base we return to is what the user chose, not Work
        for _ in range(3):
            m.tick(self.idle)
        self.assertEqual(m.current, "focus")

    def test_auto_off_in_config(self):
        m = manager({"profiles": {"auto": False}})
        for _ in range(4):
            self.assertFalse(m.tick(self.game))

    def test_tick_uses_the_snapshot_adapter(self):
        m = manager(snap=lambda: self.game)
        m.tick()
        m.tick()
        self.assertEqual(m.current, "gaming")


class Gates(unittest.TestCase):
    def setUp(self):
        _isolate(self)  # gamemode/state files go to a temp profile, never the real one

    def test_gaming_blocks_screen_driving_and_heavy_work_but_not_instant_commands(self):
        m = manager()
        m.switch("gaming")
        self.assertIn("Gaming mode", m.blocked({"do": "click"}))
        self.assertIn("Gaming mode", m.blocked({"do": "edit_video"}))
        self.assertIsNone(m.blocked({"do": "quick", "args": {"do": "timer"}}))
        self.assertIsNone(m.blocked({"do": "wait"}))
        self.assertIsNone(m.blocked({"do": "quick", "args": {"do": "profile"}}))

    def test_streaming_blocks_private_and_power(self):
        m = manager()
        m.switch("streaming")
        self.assertTrue(m.blocked({"do": "quick", "args": {"do": "mail"}}))
        self.assertTrue(m.blocked({"do": "quick", "args": {"do": "power"}}))
        self.assertIsNone(m.blocked({"do": "click"}))
        with self.assertRaises(profiles.Blocked):
            m.gate("quick:read_notes")
        self.assertTrue(issubclass(profiles.Blocked, PermissionError))

    def test_allow_list_with_wildcard(self):
        m = manager({"profiles": {"custom": {"kiosk": {"actions": {"allow": ["quick:*"]}}}}})
        m.switch("kiosk")
        self.assertIsNone(m.blocked({"do": "quick", "args": {"do": "timer"}}))
        self.assertTrue(m.blocked({"do": "key"}))

    def test_work_allows_everything(self):
        m = manager()
        for do in ("click", "edit_video", "quick:mail", "key"):
            self.assertIsNone(m.blocked_key(do))

    def test_cards(self):
        m = manager()
        m.switch("streaming")
        self.assertIsNone(m.filter_card({"type": "weather"}))               # blocked even when asked for
        self.assertIsNone(m.filter_card({"type": "media", "quiet": True}))  # proactive widget hidden
        self.assertEqual(m.filter_card({"type": "media"})["type"], "media")  # asked for: shown
        self.assertEqual(m.filter_card({"type": "timer", "quiet": True})["type"], "timer")
        self.assertEqual(m.filter_card("odd"), "odd")


class Voice(unittest.TestCase):
    def setUp(self):
        _isolate(self)  # gamemode/state files go to a temp profile, never the real one

    def test_ptt_and_resource_scale(self):
        m = manager()
        self.assertFalse(m.ptt_only())
        self.assertEqual(m.presence_scale(), 1.0)
        m.switch("gaming")
        self.assertTrue(m.ptt_only())
        self.assertEqual(m.presence_scale(), 4.0)
        self.assertGreater(m.interval(), m.conf["interval"])
        m.switch("focus")
        self.assertFalse(m.ptt_only())

    def test_hotkey_enabled(self):
        m = manager()
        m.switch("gaming")
        self.assertFalse(m.hotkey_enabled("toggle_bar"))
        self.assertTrue(m.hotkey_enabled("push_to_talk"))

    def test_bar_reads_hotkeys_from_the_event(self):
        m = manager()
        m.switch("gaming")
        line = json.dumps({"ev": "profile", "data": m.payload()})
        self.assertEqual(profiles.hotkeys_off_from_line(line), ["toggle_bar"])
        self.assertIsNone(profiles.hotkeys_off_from_line('{"ev": "say", "data": "profile"}'))
        self.assertIsNone(profiles.hotkeys_off_from_line("not json profile"))
        self.assertEqual(profiles.hotkeys_off_from_line('{"ev": "profile", "data": {}}'), [])


class Spoken(unittest.TestCase):
    def setUp(self):
        _isolate(self)  # gamemode/state files go to a temp profile, never the real one

    def match(self, text):
        return quick.match(text)

    def test_phrases(self):
        for text, want in (("gaming mode", ("set", "gaming")), ("switch to focus mode", ("set", "focus")),
                           ("Nimbus, please turn on streaming mode", ("set", "streaming")),
                           ("work mode", ("set", "work")), ("game mode", ("set", "gaming")),
                           ("go to focus mode", ("set", "focus")), ("switch to the gaming profile", ("set", "gaming"))):
            r = self.match(text)
            self.assertIsNotNone(r, text)
            self.assertEqual((r[1]["what"], r[1].get("name")), want, text)

    def test_off_status_auto(self):
        self.assertEqual(self.match("turn off gaming mode")[1]["what"], "off")
        self.assertEqual(self.match("what mode am I in")[1]["what"], "status")
        self.assertEqual(self.match("automatic modes off")[1], {"do": "profile", "what": "auto", "on": False})
        self.assertEqual(self.match("turn on automatic profiles")[1]["on"], True)

    def test_normal_mode_means_off_not_pin(self):
        for t in ("normal mode", "back to normal"):
            self.assertEqual(self.match(t)[1]["what"], "off", t)

    def test_other_commands_are_not_stolen(self):
        self.assertEqual(self.match("turn on night mode")[1]["do"], "night")
        self.assertEqual(self.match("turn on airplane mode")[1]["do"], "radio")
        self.assertIsNone(self.match("dark mode"))
        self.assertIsNone(self.match("turn off the oven mode"))

    def test_run_goes_through_the_hook_and_the_gate(self):
        m = manager()
        seen = []
        with mock.patch.object(quick, "PROFILE_HOOK", m.command), mock.patch.object(quick, "GATE", m.gate):
            quick.run({"do": "profile", "what": "set", "name": "gaming"}, lambda ev, d: seen.append((ev, d)))
            self.assertEqual(m.current, "gaming")
            self.assertEqual(seen[0][0], "card")
            m.switch("streaming")
            with self.assertRaises(profiles.Blocked):  # stopped before anything is shut down
                quick.run({"do": "power", "what": "shutdown"}, lambda *a: None)
        with mock.patch.object(quick, "PROFILE_HOOK", None):
            with self.assertRaises(ValueError):
                quick.run({"do": "profile", "what": "status"}, lambda *a: None)

    def test_command_says(self):
        m = manager()
        self.assertEqual(m.command({"what": "set", "name": "focus"})["say"], "Focus mode")
        self.assertIn("already on", m.command({"what": "set", "name": "focus"})["say"])
        self.assertIn("chosen by you", m.command({"what": "status"})["say"])
        r = m.command({"what": "off"})
        self.assertEqual(m.current, "work")
        self.assertFalse(m.pinned)
        self.assertEqual(m.command({"what": "auto", "on": False})["say"], "Automatic modes off")


class Wiring(unittest.TestCase):
    def setUp(self):
        _isolate(self)  # gamemode/state files go to a temp profile, never the real one

    def test_daemon_hooks_exist(self):
        src = (ROOT / "nimbusd.py").read_text(encoding="utf-8")
        for needle in ("PROFILES.blocked(a)", "PROFILES.filter_card", "PROFILES.ptt_only()", "quick.GATE = PROFILES.gate",
                       'cmd == "profile"', "PROFILES.presence_scale()"):
            self.assertIn(needle, src)

    def test_bar_copies_the_chip(self):
        self.assertIn("ProfileChip.qml", (ROOT / "windows" / "bar.py").read_text(encoding="utf-8"))
        self.assertTrue((ROOT / "shell" / "ProfileChip.qml").exists())


QML_CHECK = r'''
import sys
from PySide6.QtCore import QObject, QUrl, Property, Signal, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView
app = QGuiApplication(sys.argv)
v = QQuickView()
v.setResizeMode(QQuickView.SizeRootObjectToView)
v.resize(640, 120)
v.setSource(QUrl.fromLocalFile(sys.argv[1]))
if v.status() == QQuickView.Error:
    print("\n".join(e.toString() for e in v.errors())); sys.exit(1)
root = v.rootObject()
chip = root.findChild(QObject, "chip")
print("chip", chip is not None, "visible", chip.property("visible"), "h", chip.property("height"))
img = v.grabWindow()
print("image", img.width(), img.height(), "nonblank", any(img.pixel(x, 60) != img.pixel(1, 1) for x in range(0, 600, 7)))
print("calls", root.property("calls"))
'''

HOST_QML = '''
import QtQuick
import QtQuick.Layouts
Item {
    id: host
    width: 640; height: 120
    property var calls: []
    QtObject {
        id: ui
        property bool expanded: true
        property bool busy: false
        property bool askConsent: false
        property var confirm: null
        property bool showSettings: false
        property var profile: ({id: "gaming", auto: true, summary: "Do not disturb, push-to-talk only",
            profiles: [{id: "work", name: "Work", icon: "work", blurb: "b"}, {id: "gaming", name: "Gaming", icon: "sports_esports", blurb: ""},
                       {id: "streaming", name: "Streaming", icon: "videocam", blurb: ""}, {id: "focus", name: "Focus", icon: "center_focus_strong", blurb: ""}]})
        property color glass: "#f51b1d30"
        property color hairline: "#24ffffff"
        property color cyan: "#83e4fa"
        property color ink: "#f5f5ff"
        property color dim: "#b0b4ce"
        property string sans: "Sans"
        property real fs: 1.0
        property bool hc: false
        property bool iconFont: false
        function setProfile(id) { host.calls = host.calls.concat(["set:" + id]) }
        function setAutoProfiles(on) { host.calls = host.calls.concat(["auto:" + on]) }
    }
    Rectangle { anchors.fill: parent; color: "#10121e" }
    ColumnLayout {
        width: 600; x: 20; y: 10
        ProfileChip { objectName: "chip"; ui: ui }
    }
}
'''


@unittest.skipUnless(os.environ.get("NIMBUS_QML_TESTS", "1") == "1", "QML checks disabled")
class ChipRender(unittest.TestCase):
    """Render the shared mode switcher offscreen with a stub of the bar's `ui` (PySide6 needed; skipped without it)."""

    def test_offscreen_render(self):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("PySide6 not installed")
        with tempfile.TemporaryDirectory() as d:
            for name in ("ProfileChip.qml", "NimbusButton.qml"):
                Path(d, name).write_bytes((ROOT / "shell" / name).read_bytes())
            Path(d, "host.qml").write_text(HOST_QML, encoding="utf-8")
            Path(d, "check.py").write_text(QML_CHECK, encoding="utf-8")
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software")
            r = subprocess.run([sys.executable, "-I", os.path.join(d, "check.py"), os.path.join(d, "host.qml")],
                               capture_output=True, text=True, env=env, timeout=60, cwd=d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("chip True visible True", r.stdout)
        self.assertIn("nonblank True", r.stdout)


if __name__ == "__main__":
    unittest.main()
