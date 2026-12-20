"""Review pause UI (Linux shell): ReviewPill, ReviewBadge, the settings page and the shell.qml wiring.

Everything renders offscreen from the real QML in shell/ against a mocked `ui` root (same property names as
shell/shell.qml). Nothing starts the real bar, nothing is sent anywhere, and no real cursor moves.
Run:  QT_QPA_PLATFORM=offscreen python3 -m pytest tests/test_review_ui_linux.py
Set NIMBUS_UI_SHOTS=1 to write the PNGs into docs/img/ui/ (otherwise they go to a temp folder).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import unittest
from tests.winpaths import file_url
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.pop("QT_QPA_PLATFORMTHEME", None)
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ["QT_SCALE_FACTOR"] = "1"
os.environ["QT_FONT_DPI"] = "96"

ROOT = Path(__file__).resolve().parent.parent
SHELL = ROOT / "shell"

try:
    from PySide6.QtCore import QMetaObject, QObject, Qt, QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except Exception:  # pragma: no cover - PySide6 missing
    HAVE_QT = False

# The mock root: the properties and functions the shared QML reads from `ui` (shell/shell.qml names), plus the
# review-pause contract. `calls` records everything the QML asks the host to do.
MOCK_UI = r'''
import QtQuick
Item {
    id: ui
    objectName: "mockUi"
    property real fs: 1.0          // text scale and high contrast (accessibility), which NimbusButton reads
    property bool hc: false
    readonly property string sans: "Rubik"
    readonly property color glass: "#f51b1d30"
    readonly property color glassHi: "#1b1d30"
    readonly property color hairline: "#24ffffff"
    readonly property color cyan: "#83e4fa"
    readonly property color violet: "#bdaaff"
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color danger: "#ff899c"
    property bool listening: false
    property bool transcribing: false
    property bool busy: true
    property bool hearing: false
    property string mode: "drive"
    property bool askConsent: false
    property var confirm: null
    property bool expanded: true
    property bool showSettings: false
    property int page: 0
    property bool alwaysOn: true
    property bool askDeletes: false
    property real islandX: -1
    property real islandY: -1
    property string dockPos: "top"
    property var models: [["m", "neurology", "Model"]]
    property string model: "m"
    property var keys: []
    property string keyMsg: ""
    property string connectMsg: ""
    property var card: null
    property var review: null
    property var reviewSuggest: null
    property var reviewSettings: ({ enabled: true, seconds: 5, categories: ({}), hover: true, learn: true })
    property var calls: []
    property string callsJson: "[]"
    function note(c) { const a = calls.slice(); a.push(c); calls = a; callsJson = JSON.stringify(a) }
    function reviewAnswer(what) { note({ answer: what }) }
    function setReviewSettings(patch) { note({ settings: patch }); reviewSettings = Object.assign({}, reviewSettings, patch) }
    function forgetReviewLearning() { note({ forget: true }) }
    function modelLabel() { return "Model" }
    function toClient(o) { note({ client: o }) }
    function saveSettings() {} function setAlwaysOn(on) { alwaysOn = on } function setMode(m) { mode = m }
    function chooseModel(id) { model = id } function send(t) {} function stop() {} function pressEsc() {}
}
'''

PILL_SCENE = r'''
import QtQuick
import QtQuick.Layouts
import "%(shell)s"
Rectangle {
    id: stage
    width: 700; height: 260
    color: "#0d0e16"
    Ui { id: mock }
    ColumnLayout {
        x: 30; y: 30; width: 640
        ReviewPill { id: pill; ui: mock }
    }
    // a fake page with a Send button the badge sits next to
    Rectangle { x: 70; y: 130; width: 90; height: 36; radius: 18; color: "#1a73e8"
        Text { anchors.centerIn: parent; text: "Send"; color: "white"; font.pixelSize: 14 } }
    ReviewBadge { id: badge; ui: mock }
}
'''

PANEL_SCENE = r'''
import QtQuick
import QtQuick.Layouts
import "%(shell)s"
Rectangle {
    id: stage
    width: 700; height: panel.implicitHeight + 60
    color: "#0d0e16"
    Ui { id: mock }
    AssistantPanel { id: panel; x: 30; y: 30; width: 640; ui: mock; field: TextInput {}
        Component.onCompleted: { mock.busy = false; mock.showSettings = true; opacity = 1; scale = 1 } }
}
'''


def walk(item):
    """Every visual item below `item` (Repeater delegates are not QObject children, so findChildren misses them)."""
    out = []
    stack = [item]
    while stack:
        it = stack.pop()
        out.append(it)
        stack.extend(reversed(it.childItems()))
    return out


def _find(obj, name):
    return next((i for i in walk(obj) if i.objectName() == name), None)


class Scene:
    """One QML scene in an offscreen QQuickView."""

    def __init__(self, tmp: Path, qml: str, tag: str):
        (tmp / "Ui.qml").write_text(MOCK_UI, encoding="utf-8")
        (tmp / f"{tag}.qml").write_text(qml % {"shell": file_url(SHELL)}, encoding="utf-8")
        self.view = QQuickView()
        self.view.engine().addImportPath(str(tmp))
        self.view.setSource(QUrl.fromLocalFile(str(tmp / f"{tag}.qml")))
        if self.view.status() != QQuickView.Ready:
            raise AssertionError([e.toString() for e in self.view.errors()])
        self.root = self.view.rootObject()
        self.ui = self.root.findChild(QObject, "mockUi")
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        self.view.resize(int(self.root.width()), int(self.root.height()))
        self.view.show()
        self.settle(0.15)

    def settle(self, secs: float = 0.4):
        end = time.time() + secs
        while time.time() < end:
            QGuiApplication.processEvents()
            time.sleep(0.01)

    def prop(self, obj, name):
        return obj.property(name)

    def set_review(self, **kw):
        base = {"id": "r1", "category": "message", "label": "Sending to Rahul…", "short": "send", "seconds": 5.0,
                "t0": time.time() * 1000, "kind": "web", "canMouseCancel": True, "instantHint": True,
                "rect": None, "pointer": None, "ended": ""}
        base.update(kw)
        self.ui.setProperty("review", base)
        self.settle(0.3)

    def calls(self):
        return json.loads(self.ui.property("callsJson") or "[]")

    def shot(self, path: Path):
        self.root.window().resize(int(self.root.width()), int(self.root.height()))
        self.settle(0.5)
        img = self.view.grabWindow()
        path.parent.mkdir(parents=True, exist_ok=True)
        img.save(str(path))
        return img

    def close(self):
        self.view.close()
        self.view.deleteLater()


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class ReviewUiTests(unittest.TestCase):
    app = None

    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv)
        import tempfile
        cls.tmpdir = Path(tempfile.mkdtemp(prefix="nimbus-review-ui-"))
        shots = os.environ.get("NIMBUS_UI_SHOTS")
        cls.shots = ROOT / "docs" / "img" / "ui" if shots else cls.tmpdir / "shots"
        cls.scenes = []

    def scene(self, qml, tag):
        import tempfile
        d = Path(tempfile.mkdtemp(prefix=f"{tag}-", dir=self.tmpdir))
        s = Scene(d, qml, tag)
        self.scenes.append(s)
        return s

    def tearDown(self):
        for s in self.scenes:
            s.close()
        self.scenes.clear()

    # ------------------------------------------------------------------ the pill
    def test_pill_hidden_without_a_review(self):
        s = self.scene(PILL_SCENE, "pill")
        self.assertFalse(_find(s.root, "reviewCancel") is None)   # the buttons exist...
        pill = s.root.childItems()[1].childItems()[0]
        self.assertFalse(pill.isVisible())                                   # ...but the card is not shown

    def test_countdown_numeral_follows_t0(self):
        s = self.scene(PILL_SCENE, "pill")
        now = time.time() * 1000
        s.set_review(t0=now - 1500, seconds=5.0)
        pill = s.root.childItems()[1].childItems()[0]
        self.assertTrue(pill.isVisible())
        self.assertEqual(pill.property("numeral"), 4)          # 3.5 s left rounds up to 4
        self.assertAlmostEqual(pill.property("remaining"), 3.5, delta=0.8)
        self.assertEqual(pill.property("height"), 72)
        s.set_review(t0=now - 3200, seconds=5.0)
        self.assertEqual(pill.property("numeral"), 2)
        s.set_review(t0=now - 9000, seconds=5.0)               # past the end: stays at 0, never negative
        self.assertEqual(pill.property("numeral"), 0)
        self.assertEqual(pill.property("remaining"), 0)

    def test_ring_drains_as_time_passes(self):
        s = self.scene(PILL_SCENE, "pill")
        s.set_review(t0=time.time() * 1000, seconds=5.0)
        pill = s.root.childItems()[1].childItems()[0]
        a = pill.property("fraction")
        s.settle(0.6)
        b = pill.property("fraction")
        self.assertGreater(a, b)
        self.assertGreater(a, 0.8)

    def test_labels_and_hints(self):
        s = self.scene(PILL_SCENE, "pill")
        pill = s.root.childItems()[1].childItems()[0]
        s.set_review(kind="web", canMouseCancel=True)
        self.assertEqual(pill.property("hint"), "Say “wait”, press Esc, or move the mouse to stop.")
        s.set_review(id="r2", kind="keyboard", canMouseCancel=False)
        self.assertEqual(pill.property("hint"), "Say “wait” or press Esc to stop.")
        s.set_review(id="r3", kind="web", canMouseCancel=False)
        self.assertEqual(pill.property("hint"), "Say “wait” or press Esc to stop.")
        s.set_review(id="r4", kind="command", category="command", short="run", label="Running a command…",
                     detail="git push --force origin main", canMouseCancel=False)
        self.assertEqual(pill.property("hint"), "git push --force origin main")
        self.assertEqual(pill.property("nowText"), "Run now")

    def test_now_button_text_per_category(self):
        s = self.scene(PILL_SCENE, "pill")
        pill = s.root.childItems()[1].childItems()[0]
        cases = [("message", "send", "Send now"), ("email", "send", "Send now"), ("post", "post", "Post now"),
                 ("submit", "submit", "Submit now"), ("calendar", "accept", "Accept now"), ("git", "merge", "Merge now"),
                 ("bulk_delete", "delete", "Delete now"), ("command", "run", "Run now"), ("order_final", "order", "Order now"),
                 ("post", "Send now", "Send now"), ("git", "merge pull request", "Merge now"), ("calendar", "", "Accept now")]
        for i, (cat, short, want) in enumerate(cases):
            s.set_review(id=f"c{i}", category=cat, short=short)
            self.assertEqual(pill.property("nowText"), want, (cat, short))

    def test_buttons_answer_once_and_do_not_take_focus(self):
        s = self.scene(PILL_SCENE, "pill")
        s.set_review()
        cancel, now = _find(s.root, "reviewCancel"), _find(s.root, "reviewNow")
        for b in (cancel, now):
            self.assertEqual(b.property("focusPolicy"), Qt.NoFocus.value if hasattr(Qt.NoFocus, "value") else Qt.NoFocus)
            self.assertFalse(b.property("activeFocusOnTab"))
        self.assertTrue(cancel.property("text").startswith("Cancel"))
        self.assertIn("Esc", cancel.property("text"))
        QMetaObject.invokeMethod(now, "click")
        s.settle(0.2)
        QMetaObject.invokeMethod(cancel, "click")     # a second press while waiting for review_end is ignored
        s.settle(0.2)
        self.assertEqual(s.calls(), [{"answer": "now"}])
        self.assertFalse(now.property("enabled"))
        # a new pause re-arms the buttons
        s.set_review(id="r9")
        self.assertTrue(now.property("enabled"))
        QMetaObject.invokeMethod(cancel, "click")
        s.settle(0.2)
        self.assertEqual(s.calls()[-1], {"answer": "cancel"})

    def test_ended_states(self):
        s = self.scene(PILL_SCENE, "pill")
        pill = s.root.childItems()[1].childItems()[0]
        s.set_review()
        s.set_review(ended="fired")
        self.assertFalse(pill.property("counting"))
        self.assertFalse(_find(s.root, "reviewNow").property("enabled"))
        s.settle(0.6)
        self.assertEqual(pill.property("opacity"), 0)         # faded out after the check
        s.set_review(id="r2")                                   # the next pause shows again
        self.assertGreater(pill.property("opacity"), 0.9)
        s.set_review(id="r2", ended="cancelled")
        s.settle(0.4)
        self.assertEqual(pill.property("opacity"), 0)

    def test_long_label_is_elided_not_overflowing(self):
        s = self.scene(PILL_SCENE, "pill")
        s.set_review(label="Sending the quarterly report to Rahul Venkataraghavan and the whole design team…")
        pill = s.root.childItems()[1].childItems()[0]
        label = [c for c in walk(pill) if c.property("text") and str(c.property("text")).startswith("Sending")][0]
        self.assertLessEqual(label.property("width"), pill.property("width") - 76 - 18 - 100)

    # ------------------------------------------------------------------ the badge
    def test_badge_position_and_flip(self):
        s = self.scene(PILL_SCENE, "pill")
        badge = s.root.childItems()[3] if len(s.root.childItems()) > 3 else None
        badge = [c for c in s.root.childItems() if c.property("size") == 38][0]
        s.set_review(rect=[70, 130, 90, 36], screenWidth=700, screenHeight=260)
        self.assertTrue(badge.property("shown"))
        self.assertEqual(round(badge.property("x")), 70 + 90 + 12)
        self.assertEqual(round(badge.property("y")), 130 + 18 - 19)
        s.set_review(rect=[600, 130, 90, 36], screenWidth=700, screenHeight=260)       # would leave the screen: flips left
        self.assertEqual(round(badge.property("x")), 600 - 12 - 38)
        s.set_review(rect=[70, 2, 90, 10], screenWidth=700, screenHeight=260)           # clamps inside the screen
        self.assertGreaterEqual(badge.property("y"), 4)

    def test_badge_draws_nothing_without_a_rect_or_after_the_end(self):
        s = self.scene(PILL_SCENE, "pill")
        badge = [c for c in s.root.childItems() if c.property("size") == 38][0]
        s.set_review(rect=None, kind="keyboard")
        self.assertFalse(badge.property("shown"))
        self.assertFalse(badge.isVisible())
        s.set_review(rect=[70, 130, 90, 36], screenWidth=700, screenHeight=260)
        self.assertTrue(badge.property("shown"))
        s.set_review(rect=[70, 130, 90, 36], screenWidth=700, screenHeight=260, ended="cancelled")
        self.assertFalse(badge.property("shown"))

    def test_badge_numeral_matches_the_pill(self):
        s = self.scene(PILL_SCENE, "pill")
        badge = [c for c in s.root.childItems() if c.property("size") == 38][0]
        pill = s.root.childItems()[1].childItems()[0]
        s.set_review(t0=time.time() * 1000 - 2200, rect=[70, 130, 90, 36], screenWidth=700, screenHeight=260)
        self.assertAlmostEqual(badge.property("remaining"), pill.property("remaining"), delta=0.3)

    # ------------------------------------------------------------------ settings
    def test_settings_group_on_the_settings_page(self):
        s = self.scene(PANEL_SCENE, "panel")
        texts = {str(c.property("text")) for c in walk(s.root) if c.property("text")}
        self.assertIn("Review pause", texts)
        self.assertIn("A short hold before Nimbus sends, posts or submits.", texts)

    def _review_page(self, s):
        s.ui.setProperty("page", 3)
        s.settle(0.5)

    def test_length_chips_write_seconds(self):
        s = self.scene(PANEL_SCENE, "panel")
        self._review_page(s)
        chips = {str(c.property("text")): c for c in walk(s.root)
                 if c.isVisible() and c.property("selected") is not None and str(c.property("text")) in
                 ("Off", "2 s", "3 s", "5 s", "8 s", "10 s")}
        self.assertEqual(set(chips), {"Off", "2 s", "3 s", "5 s", "8 s", "10 s"})
        self.assertTrue(chips["5 s"].property("selected"))
        QMetaObject.invokeMethod(chips["8 s"], "click")
        s.settle(0.3)
        QMetaObject.invokeMethod(chips["Off"], "click")
        s.settle(0.3)
        self.assertEqual([c["settings"] for c in s.calls() if "settings" in c], [{"seconds": 8}, {"seconds": 0}])
        self.assertTrue(chips["Off"].property("selected"))

    def test_category_chips_toggle_one_category(self):
        s = self.scene(PANEL_SCENE, "panel")
        self._review_page(s)
        labels = ["Messages", "Emails", "Posts", "Forms", "Calendar", "Git", "Bulk deletes", "Commands", "Final order"]
        tapped = []
        for item in walk(s.root):
            if item.objectName().startswith("reviewCat_"):
                tapped.append(item.objectName())
        self.assertEqual(tapped, ["reviewCat_" + k for k in
                                  ("message", "email", "post", "submit", "calendar", "git", "bulk_delete", "command", "order_final")])
        texts = [str(c.property("text")) for c in walk(s.root) if c.property("text")]
        for lab in labels:
            self.assertTrue(any(t.endswith(lab) for t in texts), lab)
        email = _find(s.root, "reviewCat_email")
        QMetaObject.invokeMethod(email, "toggle")
        s.settle(0.3)
        patches = [c["settings"] for c in s.calls() if "settings" in c]
        self.assertEqual(patches, [{"categories": {"message": True, "email": False, "post": True, "submit": True, "calendar": True, "git": True, "bulk_delete": True, "command": True, "order_final": True}}])

    def test_option_toggles_and_forget(self):
        s = self.scene(PANEL_SCENE, "panel")
        self._review_page(s)
        hover = _find(s.root, "reviewHover")
        learn = _find(s.root, "reviewLearn")
        forget = _find(s.root, "reviewForget")
        QMetaObject.invokeMethod(hover, "click")
        QMetaObject.invokeMethod(learn, "click")
        QMetaObject.invokeMethod(forget, "click")
        s.settle(0.3)
        self.assertEqual(s.calls(), [{"settings": {"hover": False}}, {"settings": {"learn": False}}, {"forget": True}])

    def test_master_toggle_on_the_settings_page(self):
        s = self.scene(PANEL_SCENE, "panel")
        toggle = _find(s.root, "reviewMaster")
        QMetaObject.invokeMethod(toggle, "click")
        s.settle(0.3)
        self.assertEqual(s.calls(), [{"settings": {"enabled": False}}])

    def test_disabled_master_dims_the_review_page(self):
        s = self.scene(PANEL_SCENE, "panel")
        s.ui.setProperty("reviewSettings", {"enabled": False, "seconds": 5, "categories": {}, "hover": True, "learn": True})
        self._review_page(s)
        body = _find(s.root, "reviewOptions")
        self.assertFalse(body.property("enabled"))
        self.assertLess(body.property("opacity"), 0.6)

    def test_custom_seconds_selects_no_chip(self):
        s = self.scene(PANEL_SCENE, "panel")
        s.ui.setProperty("reviewSettings", {"enabled": True, "seconds": 4, "categories": {}, "hover": True, "learn": True})
        self._review_page(s)
        picked = [c for c in walk(s.root)
                  if c.isVisible() and c.property("text") in ("Off", "2 s", "3 s", "5 s", "8 s", "10 s") and c.property("selected")]
        self.assertEqual(picked, [])

    # ------------------------------------------------------------------ screenshots
    def test_screenshots(self):
        now = time.time() * 1000
        s = self.scene(PILL_SCENE, "pill")
        s.set_review(t0=now, seconds=5.0, rect=[70, 130, 90, 36], screenWidth=700, screenHeight=260)
        s.shot(self.shots / "review-pill-web.png")
        s.set_review(id="k", kind="keyboard", canMouseCancel=False, label="Sending to Rahul…", t0=time.time() * 1000 - 1200)
        s.shot(self.shots / "review-pill-keyboard.png")
        s.set_review(id="c", kind="command", category="command", short="run", label="Running a command…",
                     detail="git push --force origin main", canMouseCancel=False, t0=time.time() * 1000 - 2600)
        s.shot(self.shots / "review-pill-command.png")
        s.set_review(id="f", ended="fired", rect=None)
        s.settle(0.05)
        p = s.shot(self.shots / "review-pill-fired.png")
        self.assertFalse(p.isNull())
        s2 = self.scene(PANEL_SCENE, "panel")
        s2.ui.setProperty("reviewSettings", {"enabled": True, "seconds": 5, "categories": {"bulk_delete": False}, "hover": True, "learn": True})
        self._review_page(s2)
        s2.shot(self.shots / "review-settings.png")
        s2.ui.setProperty("page", 0)
        s2.settle(0.4)
        s2.shot(self.shots / "review-settings-main.png")
        for n in ("web", "keyboard", "command"):
            self.assertTrue((self.shots / f"review-pill-{n}.png").exists())

    # ------------------------------------------------------------------ shell.qml wiring (text checks)
    def test_shell_wiring(self):
        src = (SHELL / "shell.qml").read_text(encoding="utf-8")
        for needle in ('o.ev === "review"', 'o.ev === "review_end"', 'o.ev === "review_settings"', 'o.ev === "review_suggest"',
                       "ReviewBadge {", "function reviewAnswer(", "function setReviewSettings(",
                       "function forgetReviewLearning(", "function answerReviewSuggest("):
            self.assertIn(needle, src, needle)
        # the pill lives in CardStack (the cards anchor to the orb)
        self.assertIn("ReviewPill {", (SHELL / "CardStack.qml").read_text(encoding="utf-8"))
        # the pill must not request keyboard focus: Exclusive stays tied to the confirm card and the consent card only
        m = re.search(r"keyboardFocus:\s*\(([^)]*)\)\s*\?\s*WlrKeyboardFocus\.Exclusive", src)
        self.assertIsNotNone(m)
        self.assertNotIn("review", m.group(1))
        # the answer message has the exact shape the daemon reads
        self.assertRegex(src, r'cmd: "review", id: root\.review\.id, "do": what')
        self.assertRegex(src, r'cmd: "review_suggest_answer", id: root\.reviewSuggest\.id, accept: accept')
        self.assertRegex(src, r'cmd: "review_settings", settings: patch')


if __name__ == "__main__":
    unittest.main()
