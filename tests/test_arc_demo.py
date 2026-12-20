"""The orb animation demo: "show me your animations" (quick.py), the ArcDemo proxy (shell/arc/ArcDemo.qml) and the caption.

Offscreen only (software Qt Quick, no window, no daemon). Run: QT_QPA_PLATFORM=offscreen python -m unittest tests.test_arc_demo
"""
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"          # never open a real window
os.environ.pop("QT_QPA_PLATFORMTHEME", None)
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("NIMBUS_LOG", os.path.join(tempfile.gettempdir(), "nimbus-test.log"))

from PySide6.QtCore import QEventLoop, QMetaObject, QObject, QTimer, QUrl, Qt, Q_ARG, Q_RETURN_ARG   # noqa: E402
from PySide6.QtGui import QGuiApplication, QImage                                           # noqa: E402
from PySide6.QtQuick import QQuickItem, QQuickView                                          # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import quick  # noqa: E402

_app = None


def app():
    global _app
    if _app is None:
        _app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    return _app


def plain(v):
    return v.toVariant() if hasattr(v, "toVariant") else v


def spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def until(cond, timeout=8000, step=20):
    end = time.time() + timeout / 1000
    while time.time() < end:
        if cond():
            return True
        spin(step)
    return cond()


SCENE_IDS = ["paired", "thinking", "screenshot", "powershell", "click", "type", "shortcut", "scroll", "applaunch", "speaking",
             "fault", "complete", "wifi", "tunnel", "ready", "waiting", "ignition", "ota", "listening", "userspeaking", "muted",
             "dormant", "desktop", "reconnecting", "waking", "switching", "countdown", "alarm", "notebook", "loop-scroll",
             "lens", "doc-scan", "vault", "pay", "otp", "clone", "learn", "eq", "handoff", "offline"]

QML = """
import QtQuick
import "file:%(shell)s" as Shell
import "file:%(arc)s" as Arc
Item {
    id: host
    width: 360; height: 220
    // the bits of the shell root that HeroOrb and ArcController read
    property bool busy: false
    property bool listening: false
    property bool hearing: false
    property bool transcribing: false
    property real level: 0
    property var confirm: null
    property bool askConsent: false
    property string errorText: ""
    property string sayText: ""
    property string status: ""
    property string partial: ""
    property bool bridgeUp: false
    property bool quiet: false
    property bool idleHidden: false
    property bool reconnecting: false
    property bool reducedMotion: false
    property real orbShade: 0.4
    property alias stepsModel: steps
    ListModel { id: steps }
    Arc.ArcController { id: ctl; ui: host }
    Arc.ArcDemo { id: demo; objectName: "demo"; base: ctl; ui: host; holdMs: 70; singleMs: 400 }
    property int finishedCount: 0
    property var seen: []
    Connections { target: demo; function onFinished() { host.finishedCount++ } }
    Connections { target: demo; function onSceneChanged() { if (demo.running) host.seen = host.seen.concat([demo.scene]) } }
    Item {
        x: 124; y: 40; width: 112; height: 112
        Shell.HeroOrb { id: orb; objectName: "orb"; ui: host; arc: demo; orbSize: 112; forceImage: true }
    }
    function say(text) { host.sayText = text }
}
"""


class Phrases(unittest.TestCase):
    def test_phrases_start_the_demo(self):
        for text in ["show me your animations", "Nimbus, show me all your animations", "play your animations",
                     "show me the orb animations", "animation demo", "cycle through your animations",
                     "show me what the orb can do", "please show me your animations."]:
            m = quick.match(text)
            self.assertIsNotNone(m, text)
            self.assertEqual(m[1], {"do": "demo"}, text)

    def test_other_phrases_are_untouched(self):
        for text in ["show me your photos", "demo", "what is the time", "show me the weather", "play some music"]:
            m = quick.match(text)
            self.assertFalse(m and m[1]["do"] == "demo", text)

    def test_run_emits_the_demo_event_and_one_short_line(self):
        events = []
        out = quick.run({"do": "demo"}, lambda ev, data: events.append((ev, data)))
        self.assertIn(("demo", {"scene": "all"}), events)
        self.assertEqual([e for e in events if e[0] == "say"], [("say", out)])
        self.assertLess(len(out), 60)

    def test_daemon_routes_it_without_a_model(self):
        from unittest import mock
        import nimbusd
        r = nimbusd.fast_path("show me your animations", mock.Mock(up=False), overlay=False)
        self.assertEqual(r[1], [{"do": "quick", "args": {"do": "demo"}}])


class DemoProxy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app()
        cls.tmp = tempfile.mkdtemp(prefix="arc_demo_")
        Path(cls.tmp, "M.qml").write_text(QML % {"shell": str(ROOT / "shell"), "arc": str(ROOT / "shell" / "arc")}, encoding="utf-8")

    def setUp(self):
        self.view = QQuickView()
        self.view.setSource(QUrl.fromLocalFile(os.path.join(self.tmp, "M.qml")))
        self.assertEqual([e.toString() for e in self.view.errors()], [])
        self.view.resize(360, 220)
        self.view.show()
        self.root = self.view.rootObject()
        self.demo = self.root.findChild(QObject, "demo")
        self.assertIsNotNone(self.demo)
        spin(60)

    def tearDown(self):
        self.view.close()
        self.view.deleteLater()
        spin(10)

    def show(self, arg):
        return QMetaObject.invokeMethod(self.demo, "show", Qt.DirectConnection, Q_RETURN_ARG("QVariant"), Q_ARG("QVariant", arg))

    def stop(self):
        QMetaObject.invokeMethod(self.demo, "stop", Qt.DirectConnection)

    def test_registry_has_every_scene(self):
        self.assertEqual(list(plain(self.demo.property("ids"))), SCENE_IDS)

    def test_idle_is_a_transparent_proxy(self):
        self.assertFalse(self.demo.property("running"))
        self.assertEqual(self.demo.property("scene"), "ready")
        self.assertEqual(self.demo.property("demoCaption"), "")
        self.root.setProperty("quiet", True)
        self.assertEqual(self.demo.property("scene"), "muted")           # follows the real controller
        self.assertTrue(self.demo.property("muted"))
        self.root.setProperty("quiet", False)

    def test_single_scene_shows_name_and_returns_afterwards(self):
        self.assertEqual(self.show("Loop-Scroll"), "showing loop-scroll")
        self.assertEqual(self.demo.property("scene"), "loop-scroll")
        self.assertEqual(self.demo.property("demoCaption"), "loop-scroll · Running on repeat")
        self.assertTrue(until(lambda: not self.demo.property("running")))   # singleMs 400
        self.assertEqual(self.demo.property("scene"), "ready")
        self.assertEqual(self.demo.property("demoCaption"), "")
        self.assertEqual(self.root.property("finishedCount"), 1)

    def test_unknown_scene_is_refused_and_lists_the_names(self):
        msg = self.show("sparkle")
        self.assertIn("unknown scene", msg)
        self.assertIn("eq", msg)
        self.assertFalse(self.demo.property("running"))

    def test_every_scene_in_order_then_back_to_normal(self):
        self.assertTrue(self.show("all").startswith("tour of 40"))
        self.assertTrue(self.demo.property("running"))
        self.assertTrue(until(lambda: not self.demo.property("running"), timeout=20000))
        seen = list(plain(self.root.property("seen")))
        self.assertEqual(seen, SCENE_IDS)
        self.assertEqual(self.root.property("finishedCount"), 1)
        self.assertEqual(self.demo.property("scene"), "ready")

    def test_stop_ends_it_and_seq_restarts_each_scene(self):
        self.show("thinking")
        s1 = self.demo.property("seq")
        self.show("thinking")
        self.assertNotEqual(self.demo.property("seq"), s1)               # same scene again still restarts the animation
        self.assertEqual(self.show("stop"), "stopped")
        self.assertFalse(self.demo.property("running"))
        self.assertEqual(self.demo.property("scene"), "ready")

    def test_real_work_ends_the_demo(self):
        for prop in ("busy", "listening"):
            self.show("thinking")
            self.assertTrue(self.demo.property("running"))
            self.root.setProperty(prop, True)
            self.assertFalse(self.demo.property("running"), prop)
            self.root.setProperty(prop, False)

    def test_scenes_get_their_inputs(self):
        self.show("countdown")
        spin(60)
        ex = plain(self.demo.property("extra"))
        self.assertEqual(ex["cdTotal"], 12)
        self.assertTrue(0 <= ex["cdLeft"] <= 12)
        self.show("otp")
        spin(120)
        ex = plain(self.demo.property("extra"))
        self.assertTrue(0 <= ex["filled"] <= 6)
        self.show("speaking")
        spin(120)
        self.assertGreaterEqual(self.demo.property("speakLevel"), 0.0)
        self.show("userspeaking")
        spin(120)
        self.assertGreater(self.demo.property("micLevel"), 0.0)
        self.stop()

    def test_orb_caption_is_the_scene_name(self):
        orb = self.root.findChild(QQuickItem, "orb")
        self.show("doc-scan")
        spin(300)
        self.assertTrue(until(lambda: orb.property("capOn") is True and orb.property("capText") == "doc-scan · Capturing the page", 4000))
        self.show("stop")
        self.assertTrue(until(lambda: orb.property("capOn") is False, 4000))

    def test_every_scene_paints_in_the_orb(self):
        orb = self.root.findChild(QQuickItem, "orb")
        for sid in ("thinking", "eq", "otp", "countdown", "clone"):
            self.show(sid)
            spin(150)
            img = self.view.grabWindow()
            self.assertFalse(img.isNull(), sid)
            bg = img.pixelColor(2, 2)
            lit = 0
            for y in range(40, 152, 4):
                for x in range(124, 236, 4):
                    c = img.pixelColor(x, y)
                    lit += abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 40
            self.assertGreater(lit, 8, sid)
        self.stop()


class ShellWiring(unittest.TestCase):
    """shell.qml and the READMEs mention the pieces (the live shell is never started by tests)."""

    def test_shell_has_the_ipc_function_and_the_event(self):
        src = (ROOT / "shell" / "shell.qml").read_text(encoding="utf-8")
        self.assertIn("ArcDemo { id: arcDemo; base: arc; ui: root }", src)
        self.assertRegex(src, r"function demo\(scene: string\): string \{ return arcDemo\.show\(scene\) \}")
        self.assertIn('o.ev === "demo"', src)
        self.assertIn("readonly property var arcCtl: arcDemo", src)      # the bloom stage reads the demo proxy through ui.arcCtl

    def test_readmes_document_the_states_and_the_demo(self):
        top = (ROOT / "README.md").read_text(encoding="utf-8")
        arc = (ROOT / "shell" / "arc" / "README.md").read_text(encoding="utf-8")
        for text in (top, arc):
            self.assertIn("show me your animations", text.lower())
        for sid in SCENE_IDS:
            self.assertIn("`" + sid + "`", arc, sid)                     # every scene is in the state table
        self.assertIn("qs ipc call nimbus demo", arc)


if __name__ == "__main__":
    unittest.main()
