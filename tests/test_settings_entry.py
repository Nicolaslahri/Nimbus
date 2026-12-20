"""The sliders button opens the full settings window; the quick popup keeps only a few toggles; "open settings" opens the
window. Offscreen Qt only: nothing opens a real window and no compositor is started.

Run:  QT_QPA_PLATFORM=offscreen python3 -m unittest tests.test_settings_entry
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import time
import unittest
from tests.winpaths import file_url
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SHELL = ROOT / "shell"

try:
    from PySide6.QtCore import QMetaObject, QUrl, Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

BAR = """
import QtQuick
import "%(shell)s"
import "%(tests_qml)s"
Item {
    width: 660; height: 140
    MockUi {
        id: mock
        objectName: "mock"
        property bool hasSettingsApp: %(has)s
        property int opened: 0
        property int page: 5
        property bool showSettings: false
        function openFullSettings() { opened++ }
    }
    CommandBar { ui: mock; width: 640 }
}
"""

PANEL = """
import QtQuick
import "%(shell)s"
Rectangle {
    width: 700; height: 900; color: "#0e1018"
    QtObject {
        id: ui
        objectName: "ui"
        %(has)s
        property int opened: 0
        property int page: %(page)d
        property bool showSettings: true
        property bool expanded: true
        property bool busy: false
        property bool confirm: false
        property bool listening: false
        property bool transcribing: false
        property bool showMic: false
        property bool alwaysOn: false
        property bool quiet: false
        property string askBefore: "extreme"
        property string feedbackLevel: "normal"
        property string dockPos: "top"
        property real islandX: -1
        property real islandY: -1
        property real fs: 1
        property string sans: "sans-serif"
        property color hairline: "#24ffffff"
        property color cyan: "#83e4fa"
        property color violet: "#bdaaff"
        property color ink: "#f5f5ff"
        property color dim: "#b0b4ce"
        property color danger: "#ff899c"
        property color onAccent: "#121929"
        property color toggleOff: "#46495d"
        property var models: []
        property var reviewSettings: ({})
        property var appearance: ({ settings: {}, presets: [] })
        property string appearanceError: ""
        property var ptt: ({ supported: true, enabled: true, key: "Super+Space", mode: "hold", platform: "hyprland", hypr: ["bind = SUPER, space, exec, x"] })
        function saveSettings() {}
        function setReviewSettings(o) {}
        function setFeedback(l) {}
        function setAlwaysOn(v) {}
        function setPtt(o) {}
        function toClient(o) {}
        function openFullSettings() { opened++ }
    }
    AssistantPanel { objectName: "panel"; x: 10; y: 10; width: 680; ui: ui; field: TextInput {} }
}
"""


def walk(item):
    out, stack = [], [item]
    while stack:
        it = stack.pop()
        out.append(it)
        stack.extend(it.childItems())
    return out


def pump(secs=0.25):
    end = time.time() + secs
    while time.time() < end:
        QGuiApplication.processEvents()
        time.sleep(0.01)


class Scene:
    def __init__(self, qml, **fmt):
        self.app = QGuiApplication.instance() or QGuiApplication(sys.argv)
        self.dir = tempfile.mkdtemp(prefix="settings_entry_")
        path = os.path.join(self.dir, "S.qml")
        with open(path, "w") as f:
            f.write(qml % dict(fmt, shell=file_url(SHELL), tests_qml=file_url(SHELL / ".." / "tests" / "qml"), shell_ui=file_url(SHELL / "ui")))
        self.view = QQuickView()
        self.view.setSource(QUrl.fromLocalFile(path))
        assert not self.view.errors(), [e.toString() for e in self.view.errors()]
        self.root = self.view.rootObject()
        self.view.resize(int(self.root.width()), int(self.root.height()))
        self.view.show()
        pump()

    def shown_texts(self):
        """Texts of every item that is really on screen (it and all its parents visible)."""
        out = set()
        for it in walk(self.root):
            t = it.property("text")
            if isinstance(t, str) and t and it.isVisible():
                out.add(t)
        return out

    def find(self, name):
        from PySide6.QtCore import QObject
        return next((i for i in walk(self.root) if i.objectName() == name), None) or self.root.findChild(QObject, name)


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class SlidersButton(unittest.TestCase):
    def _button(self, s):
        return next(i for i in walk(s.root) if i.property("hint") == "Settings")

    def test_calls_settings_app_open_on_linux(self):
        s = Scene(BAR, has="true")
        mock = s.find("mock")
        QMetaObject.invokeMethod(self._button(s), "click")
        pump(0.05)
        self.assertEqual(mock.property("opened"), 1)
        self.assertFalse(mock.property("showSettings"), "the popup must stay closed")

    def test_windows_keeps_the_popup(self):
        s = Scene(BAR, has="false")
        mock = s.find("mock")
        QMetaObject.invokeMethod(self._button(s), "click")
        pump(0.05)
        self.assertEqual(mock.property("opened"), 0)
        self.assertTrue(mock.property("showSettings"))
        self.assertEqual(mock.property("page"), 0)

    def test_shell_wires_the_button_to_settings_app_open(self):
        src = (SHELL / "shell.qml").read_text(encoding="utf-8")
        self.assertRegex(src, r"function openFullSettings\(section\)\s*\{\s*settingsApp\.open\(section \|\| \"\"\)\s*\}")
        self.assertIn("readonly property bool hasSettingsApp: true", src)
        self.assertIn("ui.hasSettingsApp === true ? ui.openFullSettings()", (SHELL / "CommandBar.qml").read_text(encoding="utf-8"))
        win = (ROOT / "windows" / "bar.qml").read_text(encoding="utf-8")
        self.assertIn("readonly property bool hasSettingsApp: true", win)   # Windows opens the same full window (bar.qml settingsWin)


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class QuickPopup(unittest.TestCase):
    KEPT = ("Microphone", "Quiet", "Feedback", "Review pause")
    MOVED = ("Always listening", "Push-to-talk hotkey", "Ask before", "Timers and music", "Test my setup", "Save debug report")

    def test_linux_keeps_four_toggles_and_all_settings(self):
        s = Scene(PANEL, has="property bool hasSettingsApp: true", page=0)
        shown = s.shown_texts()
        for t in self.KEPT:
            self.assertIn(t, shown)
        for t in self.MOVED:
            self.assertNotIn(t, shown)
        self.assertIn("All settings", shown)
        self.assertNotIn("Look", shown, "the Look tab moved into the settings window")

    def test_all_settings_button_opens_the_window(self):
        s = Scene(PANEL, has="property bool hasSettingsApp: true", page=0)
        QMetaObject.invokeMethod(s.find("allSettings"), "click")
        pump(0.05)
        self.assertEqual(self._opened(s), 1)

    def _opened(self, s):
        from PySide6.QtCore import QObject
        return s.find("ui").property("opened")

    def test_look_page_hidden_on_linux(self):
        s = Scene(PANEL, has="property bool hasSettingsApp: true", page=6)
        self.assertNotIn("Orb only", s.shown_texts())
        self.assertFalse(s.find("lookPage").isVisible())

    def test_windows_keeps_every_row_and_the_look_page(self):
        s = Scene(PANEL, has="", page=0)
        shown = s.shown_texts()
        for t in self.KEPT + ("Always listening", "Push-to-talk hotkey", "Ask before", "Test my setup"):
            self.assertIn(t, shown)
        self.assertNotIn("All settings", shown)
        self.assertIn("Look", shown)
        look = Scene(PANEL, has="", page=6)
        self.assertTrue(look.find("lookPage").isVisible())


PAGE = """
import QtQuick
import "%(shell_ui)s"
Item {
    width: 900; height: 1400
    property var got: []
    %(page)s {
        id: page
        objectName: "page"
        anchors.fill: parent
        %(props)s
        %(conn)s
    }
}
"""


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class MovedIntoTheWindow(unittest.TestCase):
    """Every row the popup lost has a control in the settings window that reports the change."""

    def got(self, s):
        v = s.root.property("got")
        return v.toVariant() if hasattr(v, "toVariant") else v

    def test_push_to_talk_copy_button(self):
        s = Scene(PAGE, page="HotkeysPage", props='backend: "hyprland"; supported: true; actions: [{id: "toggle", label: "Open", chord: "Super+Alt+X", "default": "Super+Alt+X"}]; '
                  'ptt: ({mode: "hold", state: "up", enabled: true, key: "Super+Space", hypr: ["bind = SUPER, space, exec, a", "bindr = SUPER, space, exec, b"]})',
                  conn='onCopyText: function (t) { parent.got = parent.got.concat([t]) }')
        QMetaObject.invokeMethod(s.find("pttCopy"), "click")
        pump(0.05)
        self.assertEqual(self.got(s), ["bind = SUPER, space, exec, a\nbindr = SUPER, space, exec, b"])
        self.assertTrue(s.find("pttCopyRow").isVisible())

    def test_push_to_talk_copy_hidden_without_lines(self):
        s = Scene(PAGE, page="HotkeysPage", props='backend: "hyprland"; supported: true; ptt: ({mode: "hold", state: "up", enabled: true, key: "Super+Space"})', conn="")
        self.assertFalse(s.find("pttCopyRow").isVisible())

    def test_ask_before_reports_the_choice(self):
        s = Scene(PAGE, page="PrivacyPage", props='askBefore: "deletes"', conn='onPrivacy: function (p) { parent.got = parent.got.concat([p]) }')
        chips = s.find("askBefore")
        self.assertIsNotNone(chips)
        self.assertEqual(chips.property("current"), "deletes")

    def test_camera_page_lists_features_and_reports(self):
        s = Scene(PAGE, page="CameraPage",
                  props='st: ({killed: false, error: "", cloud_target: null, ledger: {persist: false}, '
                        'features: [{id: "air-draw", title: "Air draw", description: "Draw in the air", enabled: false}]})',
                  conn='onCamera: function (m) { parent.got = parent.got.concat([m]) }')
        pump(0.05)
        self.assertEqual(self.got(s)[0], {"op": "state"})     # asks the daemon for the live state when it opens
        sw = s.find("camSwitch_air-draw")
        self.assertIsNotNone(sw)
        QMetaObject.invokeMethod(sw, "toggle")
        QMetaObject.invokeMethod(sw, "toggled")
        pump(0.05)
        self.assertIn({"op": "grant", "feature": "air-draw"}, self.got(s))
        pump(0.8)   # the Camera off button ignores clicks for its first 0.7 s on screen
        QMetaObject.invokeMethod(s.find("cameraOff"), "click")
        pump(0.05)
        self.assertIn({"op": "kill", "source": "camera-page"}, self.got(s))

    def test_camera_page_posture_coach_timing(self):
        s = Scene(PAGE, page="CameraPage",
                  props='st: ({killed: false, error: "", cloud_target: null, ledger: {persist: false}, '
                        'features: [{id: "posture-coach", title: "Posture coach", description: "d", enabled: true}], '
                        'posture: {values: {posture_gap_min: 45, posture_persist_min: 3, posture_eye_min: 20, posture_eye_on: true}, '
                        'recommended: {posture_gap_min: 30, posture_persist_min: 3, posture_eye_min: 20, posture_eye_on: true}, '
                        'choices: {posture_gap_min: [15, 20, 30, 45, 60, 90, 120], posture_persist_min: [1, 2, 3, 5, 10, 15], '
                        'posture_eye_min: [15, 20, 30, 45, 60, 90, 120]}}})',
                  conn='onCamera: function (m) { parent.got = parent.got.concat([m]) }')
        pump(0.05)
        gap = s.find("postureGap")
        self.assertIsNotNone(gap)
        self.assertEqual(gap.property("currentIndex"), 3)                 # 45 min is shown
        self.assertIn("recommended", gap.property("model")[2]["label"])    # the 30 min entry says so
        QMetaObject.invokeMethod(s.find("postureEyeOn"), "toggle")
        QMetaObject.invokeMethod(s.find("postureEyeOn"), "toggled")
        QMetaObject.invokeMethod(s.find("postureReset"), "click")
        pump(0.05)
        self.assertIn({"op": "posture_set", "key": "posture_eye_on", "value": False}, self.got(s))
        self.assertIn({"op": "posture_reset"}, self.got(s))

    def test_camera_off_ignores_a_click_right_after_it_appears_and_the_enter_key(self):
        from PySide6.QtTest import QTest
        s = Scene(PAGE, page="CameraPage",
                  props='st: ({killed: false, error: "", cloud_target: null, ledger: {persist: false}, features: []})',
                  conn='onCamera: function (m) { parent.got = parent.got.concat([m]) }')
        pump(0.05)
        btn = s.find("cameraOff")
        QMetaObject.invokeMethod(btn, "click")   # the second click of a double click on "Turn camera back on"
        pump(0.05)
        self.assertNotIn("kill", [m.get("op") for m in self.got(s)])
        pump(0.8)
        QMetaObject.invokeMethod(btn, "forceActiveFocus")
        pump(0.05)
        QTest.keyClick(s.view, Qt.Key_Return)    # Enter belongs to the card that is waiting for an answer
        QTest.keyClick(s.view, Qt.Key_Enter)
        pump(0.05)
        self.assertNotIn("kill", [m.get("op") for m in self.got(s)])
        self.assertFalse(btn.property("focusPolicy") == Qt.StrongFocus)   # a mouse press elsewhere never leaves it focused

    def test_camera_page_live_banner_hint_and_start_stop(self):
        s = Scene(PAGE, page="CameraPage",
                  props='st: ({killed: false, error: "", cloud_target: null, ledger: {persist: false}, '
                        'deps: {cv2: false, mediapipe: false, cameras: 0, missing: ["opencv-python", "mediapipe"], install_hint: "pip install opencv-python mediapipe", installing: false, error: ""}, '
                        'features: [{id: "gesture-keys", title: "Gestures", description: "Keys from hand signs.", enabled: true, how: "say: turn on gestures", running: false, can_start: true}, '
                        '{id: "posture-coach", title: "Posture", description: "", enabled: true, how: "", running: true, can_start: true}]})',
                  conn='onCamera: function (m) { parent.got = parent.got.concat([m]) }')
        pump(0.05)
        self.assertTrue(s.find("depsBanner").isVisible())
        self.assertFalse(s.find("noCameraBanner").isVisible())
        self.assertIn("Camera support is not installed", s.shown_texts())
        self.assertTrue(any("say: turn on gestures" in t for t in s.shown_texts()))
        self.assertTrue(s.find("camRunning_posture-coach").isVisible())
        self.assertFalse(s.find("camRunning_gesture-keys").isVisible())
        QMetaObject.invokeMethod(s.find("depsBanner"), "action")
        QMetaObject.invokeMethod(s.find("camStart_gesture-keys"), "click")
        QMetaObject.invokeMethod(s.find("camStop_posture-coach"), "click")
        pump(0.05)
        got = self.got(s)
        self.assertIn({"op": "install_deps"}, got)
        self.assertIn({"op": "start", "feature": "gesture-keys"}, got)
        self.assertIn({"op": "stop", "feature": "posture-coach"}, got)

    def test_camera_page_installing_and_no_camera(self):
        s = Scene(PAGE, page="CameraPage",
                  props='st: ({killed: false, error: "", cloud_target: null, ledger: {persist: false}, features: [], '
                        'deps: {cv2: false, mediapipe: false, cameras: 0, missing: ["opencv-python"], install_hint: "", installing: true, error: "pip failed"}})',
                  conn='onCamera: function (m) { parent.got = parent.got.concat([m]) }')
        pump(0.05)
        self.assertTrue(s.find("depsBusy").isVisible())
        self.assertTrue(s.find("depsError").isVisible())
        self.assertIn("Installing camera support...", s.shown_texts())
        QMetaObject.invokeMethod(s.find("depsBanner"), "action")
        pump(0.05)
        self.assertNotIn({"op": "install_deps"}, self.got(s))
        s2 = Scene(PAGE, page="CameraPage",
                   props='st: ({killed: false, error: "", cloud_target: null, ledger: {persist: false}, features: [], '
                         'deps: {cv2: true, mediapipe: true, cameras: 0, missing: [], install_hint: "", installing: false, error: ""}})',
                   conn='')
        pump(0.05)
        self.assertTrue(s2.find("noCameraBanner").isVisible())
        self.assertIn("No camera found", s2.shown_texts())

    def test_camera_page_offers_download_model_when_a_model_is_missing(self):
        s = Scene(PAGE, page="CameraPage",
                  props='st: ({killed: false, error: "", cloud_target: null, ledger: {persist: false}, features: [], '
                        'deps: {cv2: true, mediapipe: true, cameras: 1, missing: [], install_hint: "", installing: false, error: "", '
                        'models_missing: ["gesture_recognizer.task"], models_hint: "x"}})',
                  conn='onCamera: function (m) { parent.got = parent.got.concat([m]) }')
        pump(0.05)
        self.assertTrue(s.find("modelsBanner").isVisible())
        self.assertIn("Download model", s.shown_texts())
        QMetaObject.invokeMethod(s.find("modelsBanner"), "action")
        pump(0.05)
        self.assertIn({"op": "download_models"}, self.got(s))
        s2 = Scene(PAGE, page="CameraPage",
                   props='st: ({killed: false, error: "", cloud_target: null, ledger: {persist: false}, features: [], '
                         'deps: {cv2: true, mediapipe: true, cameras: 1, missing: [], install_hint: "", installing: false, error: "", models_missing: []}})',
                   conn='')
        pump(0.05)
        self.assertFalse(s2.find("modelsBanner").isVisible())

    def test_settings_window_has_a_camera_section(self):
        body = (ROOT / "shell" / "SettingsAppBody.qml").read_text(encoding="utf-8")
        self.assertIn('source: "CameraPage.qml"', body)
        self.assertIn('if (id === "camera")', body)

    def test_orb_controls_exist_and_the_old_look_rows_are_gone(self):
        s = Scene(PAGE, page="AppearancePage", props='orbSize: 120', conn='onLook: function (k, v) { parent.got = parent.got.concat([[k, v]]) }')
        for name in ("orbSizeSlider", "orbSizeLabel"):
            self.assertIsNotNone(s.find(name), name)
        for name in ("lookHero", "lookBar", "lookShade", "barSize", "barCompact", "barPosition"):
            self.assertIsNone(s.find(name), name)
        self.assertEqual(s.find("orbSizeLabel").property("text"), "120 px")

    def test_settings_body_is_shareable(self):
        body = (SHELL / "SettingsAppBody.qml").read_text()
        self.assertNotIn("import Quickshell", body)
        self.assertIn("signal chooseAvatarRequested()", body)
        self.assertNotIn("zenity", body)
        host = (SHELL / "SettingsApp.qml").read_text()
        self.assertIn("SettingsAppBody", host)
        self.assertIn("zenity", host)

    def test_command_bar_tolerates_a_host_without_mentions(self):
        cb = (SHELL / "CommandBar.qml").read_text()
        self.assertNotIn("bar.ui.mentionItems.length", cb)
        self.assertIn("(bar.ui.mentionItems || [])", cb)

    def test_system_page_has_the_debug_report(self):
        s = Scene(PAGE, page="SystemHealthPage", props="", conn='onDebugReport: parent.got = parent.got.concat(["debug"])')
        QMetaObject.invokeMethod(s.find("debugReport"), "click")
        pump(0.05)
        self.assertEqual(self.got(s), ["debug"])

    def test_settings_app_wires_them_to_the_daemon(self):
        src = (SHELL / "SettingsAppBody.qml").read_text(encoding="utf-8")
        for needle in ('id === "hotkeys"', 'id === "privacy"', 'id === "system"', 'id === "appearance"', "ui.copyText(text)",
                       "ui.askBefore = patch.askBefore", 'cmd: "debug"', "ui.appearanceSend"):
            self.assertIn(needle, src)
        self.assertIn('exec(["wl-copy"', (SHELL / "shell.qml").read_text(encoding="utf-8"))


class OpenSettingsRule(unittest.TestCase):
    def setUp(self):
        import quick
        self.quick = quick

    def test_phrases_open_the_nimbus_window(self):
        for text in ("open settings", "settings", "nimbus settings", "open nimbus settings", "Open Settings"):
            m = self.quick.match(text)
            self.assertEqual(m[1], {"do": "settings", "page": "nimbus"}, text)

    def test_system_pages_still_go_to_the_system(self):
        self.assertEqual(self.quick.match("open wifi settings")[1], {"do": "settings", "page": "wifi"})
        self.assertEqual(self.quick.match("bluetooth settings")[1], {"do": "settings", "page": "bluetooth"})

    def test_run_tells_the_shell_to_open_the_window(self):
        events = []
        if getattr(self.quick, "WIN", False):
            self.skipTest("Windows opens the system settings")
        self.quick.run({"do": "settings", "page": "nimbus"}, lambda *a: events.append(a))
        self.assertIn(("settings_app", {"section": ""}), events)

    def test_windows_has_no_window_so_it_opens_the_system_settings(self):
        from unittest import mock
        calls = []
        with mock.patch.object(self.quick, "WIN", True), mock.patch.object(self.quick, "open_settings", lambda p: calls.append(p) or "ok"):
            self.quick.run({"do": "settings", "page": "nimbus"}, lambda *a: None)
        self.assertEqual(calls, ["settings"])

    def test_both_hosts_handle_the_event_shape(self):
        self.assertIn('o.ev === "settings_app"', (SHELL / "shell.qml").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
