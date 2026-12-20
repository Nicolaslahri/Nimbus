"""Offscreen render of the goal pill (shell/GoalPill.qml) with a mocked bar root.

Run: QT_QPA_PLATFORM=offscreen python3 -m unittest tests.test_goal_pill
Set GOAL_PILL_PNG_DIR to keep the renders. Skipped when PySide6 is missing.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
ROOT = Path(__file__).resolve().parent.parent
try:
    from PySide6.QtCore import QObject, QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except Exception:  # noqa: BLE001
    HAVE_QT = False

HOST = """
import QtQuick
import QtQuick.Layouts
Item {
    id: root
    width: 640; height: 320
    property bool expanded: false
    property bool showResults: true
    property bool busy: false
    property var card: null
    property string status: ""
    property string errorText: ""
    property string sayText: ""
    readonly property color glassHi: "#1b1d30"
    readonly property color hairline: "#24ffffff"
    readonly property color cyan: "#83e4fa"
    readonly property color violet: "#bdaaff"
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color danger: "#ff899c"
    readonly property string sans: "Sans"
    property string sent: ""
    function toClient(m) { sent += JSON.stringify(m) + "\n" }
    Rectangle { anchors.fill: parent; color: "#0f1120" }
    ColumnLayout {
        width: 640; x: 0; y: 10; spacing: 10
        GoalPill { id: goalPill; objectName: "goalPill"; ui: root }
    }
}
"""


def sample(state="running", pill="Chess #7: played Nf3", cycle=7, **kw):
    return {"id": "g1", "state": state, "cycle": cycle, "pill": pill, "cost": 0.0, "elapsed": 125, "history": [], **kw}


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class GoalPillRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.tmp = tempfile.mkdtemp()
        cls.out = Path(os.environ.get("GOAL_PILL_PNG_DIR", cls.tmp))
        cls.out.mkdir(parents=True, exist_ok=True)
        d = Path(cls.tmp) / "qml"
        d.mkdir()
        (d / "GoalPill.qml").write_bytes((ROOT / "shell" / "GoalPill.qml").read_bytes())
        (d / "NimbusButton.qml").write_bytes((ROOT / "shell" / "NimbusButton.qml").read_bytes())
        (d / "Host.qml").write_text(HOST, encoding="utf-8")
        cls.view = QQuickView()
        cls.view.setSource(QUrl.fromLocalFile(str(d / "Host.qml")))
        assert cls.view.status() == QQuickView.Ready, cls.view.errors()
        cls.view.show()
        cls.root = cls.view.rootObject()
        cls.pill = cls.root.findChild(QObject, "goalPill")

    def spin(self, ms=450):
        from PySide6.QtCore import QEventLoop
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def feed(self, ev, data):
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt
        QMetaObject.invokeMethod(self.pill, "feed", Qt.DirectConnection, Q_ARG("QVariant", ev), Q_ARG("QVariant", data))
        self.spin()

    def shot(self, name):
        self.view.grabWindow().save(str(self.out / f"goal-{name}.png"))

    def sent(self):
        return [json.loads(l) for l in str(self.root.property("sent")).splitlines() if l]

    def reset(self):
        self.pill.setProperty("goal", None)
        self.pill.setProperty("ask", "")
        self.root.setProperty("sent", "")
        self.root.setProperty("expanded", True)
        self.spin(50)

    def test_running_chess_shows_decision_and_strength(self):
        self.reset()
        self.feed("goal", sample(pill="Chess #7: played Nf3  $0.02/1.00", cost=0.02))
        self.assertTrue(self.pill.property("visible"))
        self.assertEqual(self.pill.property("name"), "Chess")
        self.assertTrue(self.pill.property("chess"))
        self.assertEqual(self.pill.property("decision"), "played Nf3")
        self.shot("running")
        self.assertFalse(self.view.grabWindow().isNull())

    def test_bar_expands_when_a_goal_starts(self):
        self.reset()
        self.root.setProperty("expanded", False)
        self.feed("goal", sample())
        self.assertTrue(self.root.property("expanded"))

    def test_generic_goal_has_no_strength_slider(self):
        self.reset()
        self.feed("goal", sample(pill="Replies: drafted an answer to Sam", cycle=0))
        self.assertEqual(self.pill.property("name"), "Replies")
        self.assertFalse(self.pill.property("chess"))
        self.shot("generic")

    def test_pause_state_and_ctl_messages(self):
        self.reset()
        self.feed("goal", sample(state="paused", pill="Chess #7: Paused"))
        self.assertTrue(self.pill.property("paused"))
        self.shot("paused")
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt
        QMetaObject.invokeMethod(self.pill, "ctl", Qt.DirectConnection, Q_ARG("QVariant", "resume"), Q_ARG("QVariant", {}))
        QMetaObject.invokeMethod(self.pill, "ctl", Qt.DirectConnection, Q_ARG("QVariant", "set"), Q_ARG("QVariant", {"elo": 1800}))
        got = self.sent()
        self.assertEqual(got[0], {"cmd": "ctl", "op": "resume", "params": {}})
        self.assertEqual(got[1]["params"], {"elo": 1800})

    def test_ask_then_answer_sends_heard(self):
        self.reset()
        self.feed("goal", sample(pill="Replies #2: draft ready"))
        self.feed("goal_ask", {"id": "g1", "text": "Send this reply to Sam?"})
        self.assertEqual(self.pill.property("ask"), "Send this reply to Sam?")
        self.assertEqual(self.pill.property("decision"), "Send this reply to Sam?")
        self.shot("ask")
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt
        QMetaObject.invokeMethod(self.pill, "answer", Qt.DirectConnection, Q_ARG("QVariant", True))
        self.assertEqual(self.sent()[-1], {"cmd": "heard", "text": "yes"})
        self.assertEqual(self.pill.property("ask"), "")

    def test_end_shows_reason_then_hides(self):
        self.reset()
        self.feed("goal", sample())
        self.feed("goal_end", {"id": "g1", "why": "cycle limit reached"})
        self.assertTrue(self.pill.property("ended"))
        self.assertEqual(self.pill.property("decision"), "cycle limit reached")
        self.shot("ended")

    def test_hidden_without_goal_and_when_collapsed(self):
        self.reset()
        self.assertFalse(self.pill.property("visible"))
        self.feed("goal", sample())
        self.root.setProperty("expanded", False)
        self.spin(50)
        self.assertFalse(self.pill.property("visible"))


class QmlLint(unittest.TestCase):
    def test_qmllint_clean(self):
        from shutil import which
        exe = next((c for c in ("/usr/lib/qt6/bin/qmllint", which("qmllint6"), which("pyside6-qmllint")) if c and os.path.exists(c)), None)
        if not exe:
            self.skipTest("Qt 6 qmllint not installed")
        r = subprocess.run([exe, "-I", str(ROOT / "shell"), str(ROOT / "shell" / "GoalPill.qml")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.strip() + r.stderr.strip(), "")


if __name__ == "__main__":
    unittest.main()
