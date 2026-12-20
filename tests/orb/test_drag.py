"""Dragging the hero orb: it follows the pointer live, never moves or maps a window mid-grab, commits on a cancelled grab,
does not count the drop as a click, and the drop is saved. Offscreen and software only (QT_QPA_PLATFORM forced here).

  python3 tests/orb/test_drag.py            (or python3 -m pytest tests/orb/test_drag.py)

Part 1 drives HeroOrb alone with QTest mouse events. The shell-level drag now belongs to the bloom stage: tests/test_bloom_shell.py.
"""
import json, os, sys, tempfile, unittest

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_QUICK_BACKEND"] = "software"
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SHELL = os.path.join(ROOT, "shell").replace("\\", "/")
sys.path.insert(0, os.path.join(ROOT, "tests", "morph"))
try:
    import PySide6.QtQuick  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False

QML = """
import QtQuick
import "file:%s" as S
Rectangle { id: win; width: 700; height: 500; color: "#161826"
  QtObject { id: ui; objectName: "ui"
    property bool busy: false; property bool listening: false; property string partial: ""; property string errorText: ""
    property bool reducedMotion: false; property color danger: "#ff899c"; property color dim: "#b0b4ce"; property color ink: "#f5f5ff"
    property string sans: "sans"; property bool idleHidden: false; property bool arcOpen: false; property real orbShade: 0.4 }
  QtObject { id: arc; objectName: "arc"
    property string scene: "ready"; property int seq: 0; property real micLevel: 0; property real speakLevel: 0
    property real aimX: 0.5; property real aimY: 0.5; property int scrollDir: 1; property int keyCount: 2
    property real progress: 0; property bool muted: false; property string toolLabel: "" }
  Item { id: slot; objectName: "slot"; x: 54; y: 33; width: 50; height: 50 }
  S.HeroOrb { id: orb; objectName: "orb"; ui: ui; arc: arc; x: 294; y: 194; orbSize: 112; avatarSlot: slot
    forceImage: true; fixedDt: 1/30; paused: true; cardsDown: false }
}
"""
CX, CY = 350, 250


def pump(ms):
    from PySide6.QtCore import QEventLoop, QTimer
    l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()


@unittest.skipUnless(HAVE, "PySide6 not installed")
class OrbDrag(unittest.TestCase):
    def setUp(self):
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQuick import QQuickView
        from PySide6.QtCore import QUrl, QObject
        self.app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
        d = tempfile.mkdtemp(prefix="orbdrag_")
        with open(d + "/W.qml", "w") as f: f.write(QML % SHELL)
        self.v = QQuickView(); self.v.setSource(QUrl.fromLocalFile(d + "/W.qml"))
        assert not self.v.errors(), self.v.errors()
        self.v.resize(700, 500); self.v.show()
        r = self.v.rootObject()
        self.orb = r.findChild(QObject, "orb")
        self.log = []
        o = self.orb
        o.clicked.connect(lambda: self.log.append(("click",)))
        o.dragStarted.connect(lambda: self.log.append(("start",)))
        o.dragMoved.connect(lambda x, y: self.log.append(("move", round(x), round(y))))
        o.dragReleased.connect(lambda x, y: self.log.append(("drop", round(x), round(y))))
        pump(150)

    def tearDown(self):
        self.v.close()

    def mouse(self, kind, x, y):
        from PySide6.QtTest import QTest
        from PySide6.QtCore import Qt, QPoint
        fn = {"press": QTest.mousePress, "release": QTest.mouseRelease}[kind]
        fn(self.v, Qt.LeftButton, Qt.NoModifier, QPoint(x, y)); pump(20)

    def move(self, x, y):
        from PySide6.QtTest import QTest
        from PySide6.QtCore import Qt, QPoint, QEvent
        from PySide6.QtGui import QMouseEvent, QGuiApplication
        # QTest.mouseMove drops the held button; send a real move with the left button down
        e = QMouseEvent(QEvent.MouseMove, QPoint(x, y), self.v.mapToGlobal(QPoint(x, y)), Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
        QGuiApplication.sendEvent(self.v, e); pump(15)

    def kinds(self, k): return [e for e in self.log if e[0] == k]

    def test_orb_centre_follows_with_the_grab_offset(self):
        self.mouse("press", CX + 20, CY - 10)        # grabbed off-centre
        for i in range(1, 11):
            self.move(CX + 20 + i * 12, CY - 10 + i * 5)
        self.assertEqual(len(self.kinds("start")), 1)
        moves = self.kinds("move")
        self.assertGreaterEqual(len(moves), 9)
        # centre = press-time centre + pointer travel: the offset between pointer and centre never changes
        self.assertEqual(moves[-1][1:], (CX + 120, CY + 50))
        for m in moves:
            self.assertEqual((m[1] - CX) % 12, 0)
        self.assertTrue(self.orb.property("dragging"))
        self.mouse("release", CX + 20 + 120, CY - 10 + 50)
        self.assertEqual(self.kinds("drop"), [("drop", CX + 120, CY + 50)])
        self.assertFalse(self.orb.property("dragging"))

    def test_the_real_orb_fades_while_dragged_and_returns(self):
        body = self.orb.findChild(__import__("PySide6.QtCore", fromlist=["QObject"]).QObject, "heroView").parent()
        self.mouse("press", CX, CY); self.move(CX + 60, CY + 10); pump(250)
        self.assertEqual(body.property("opacity"), 0)
        self.mouse("release", CX + 60, CY + 10); pump(250)
        self.assertEqual(body.property("opacity"), 1)

    def test_a_drop_is_not_a_click(self):
        self.mouse("press", CX, CY); self.move(CX + 40, CY); self.mouse("release", CX + 40, CY)
        self.assertEqual(self.kinds("click"), [])
        self.assertEqual(len(self.kinds("drop")), 1)

    def test_a_plain_click_still_clicks_and_never_drops(self):
        self.mouse("press", CX, CY); self.move(CX + 2, CY + 1); self.mouse("release", CX + 2, CY + 1)
        self.assertEqual(self.kinds("click"), [("click",)])
        self.assertEqual(self.kinds("drop"), [])

    def test_press_outside_the_ellipse_does_nothing(self):
        self.mouse("press", CX + 70, CY); self.move(CX + 130, CY); self.mouse("release", CX + 130, CY)
        self.assertEqual(self.log, [])

    def test_a_cancelled_grab_commits_the_last_position_once(self):
        self.mouse("press", CX, CY)
        self.move(CX + 30, CY + 30); self.move(CX + 90, CY + 40)
        # the compositor takes the grab (here: the orb is hidden under it, which ungrabs the mouse area exactly like a cancel)
        self.orb.setProperty("visible", False); pump(30)
        self.assertEqual(self.kinds("drop"), [("drop", CX + 90, CY + 40)], self.log)
        self.assertFalse(self.orb.property("dragging"))
        self.mouse("release", CX + 90, CY + 40)
        self.assertEqual(len(self.kinds("drop")), 1)

    def test_no_drag_while_the_bar_is_open(self):
        self.orb.setProperty("expanded", True); pump(500)
        c = self.orb.property("slotPt")
        x, y = int(self.orb.property("x") + c.x()), int(self.orb.property("y") + c.y())
        self.mouse("press", x, y); self.move(x + 80, y + 80); self.mouse("release", x + 80, y + 80)
        self.assertEqual(self.kinds("move"), [])
        self.assertEqual(self.kinds("drop"), [])

    def test_a_second_drag_starts_clean(self):
        self.mouse("press", CX, CY); self.move(CX + 50, CY); self.mouse("release", CX + 50, CY)
        self.log.clear()
        self.mouse("press", CX, CY); self.move(CX, CY + 50); self.mouse("release", CX, CY + 50)
        self.assertEqual(self.kinds("drop"), [("drop", CX, CY + 50)])
        self.assertEqual(self.kinds("click"), [])


class Logic(unittest.TestCase):
    def test_drag_landing_clamps_like_the_drop(self):
        import subprocess
        js = ("const HL=require('fs').readFileSync(%r,'utf8').replace('.pragma library','');"
              "eval(HL+';globalThis.HLx={dragLanding}');"
              "console.log(JSON.stringify([HLx.dragLanding(580,364,400,300,1920,1080,112),"
              "HLx.dragLanding(580,364,-5000,-5000,1920,1080,112),HLx.dragLanding(0,0,NaN,5,1920,1080,112)]))") % (SHELL + "/HeroLogic.js")
        try:
            out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        except FileNotFoundError:
            self.skipTest("node missing")
        r = json.loads(out.stdout)
        self.assertEqual(r[0], {"x": 980, "y": 664})
        self.assertEqual(r[1], {"x": 320, "y": 68})
        self.assertEqual(r[2]["x"], 380 if 380 >= 320 else 320)


if __name__ == "__main__":
    unittest.main(verbosity=2)
