"""Dragging the hero orb: it follows the pointer live, never moves or maps a window mid-grab, commits on a cancelled grab,
does not count the drop as a click, and the drop is saved. Offscreen and software only (QT_QPA_PLATFORM forced here).

  python3 tests/orb/test_drag.py            (or python3 -m pytest tests/orb/test_drag.py)

Part 1 drives HeroOrb alone with QTest mouse events. Part 2 drives the real shell/shell.qml through tests/morph's
Quickshell stand-ins (the full bar window, the pointer window with the live copy, settings persistence).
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


@unittest.skipUnless(HAVE, "PySide6 not installed")
class ShellDrag(unittest.TestCase):
    """The real shell.qml: bar window and pointer window as the compositor would hold them."""
    def setUp(self):
        import shell_harness as H
        self.H = H
        self.h = H.Harness()
        self.h.pump(300)
        self.orb0 = self.h.orb_centre()

    def tearDown(self):
        self.h.close()

    def mouse(self, kind, x, y):
        from PySide6.QtTest import QTest
        from PySide6.QtCore import Qt, QPoint
        {"press": QTest.mousePress, "release": QTest.mouseRelease}[kind](self.h.view, Qt.LeftButton, Qt.NoModifier, QPoint(int(x), int(y)))
        self.h.pump(30)

    def move(self, x, y):
        from PySide6.QtCore import Qt, QPoint, QEvent
        from PySide6.QtGui import QMouseEvent, QGuiApplication
        e = QMouseEvent(QEvent.MouseMove, QPoint(int(x), int(y)), self.h.view.mapToGlobal(QPoint(int(x), int(y))), Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
        QGuiApplication.sendEvent(self.h.view, e); self.h.pump(20)

    WIN = (580, 364)     # bar window origin on the stub 1920x1080 screen; the stub reports orb coordinates in view space

    def land(self, vx, vy):
        """Where a drop at view point (vx, vy) lands: window origin added, clamped to the screen (HeroLogic.clampOrbCenter)."""
        x, y = vx + self.WIN[0], vy + self.WIN[1]
        return min(max(x, 320), 1920 - 320), min(max(y, 56 + 12), 1080 - 56 - 12)

    def win_geom(self): return self.h.q("barWin", "[o.x, o.y, o.width, o.height]")

    def test_live_drag_then_drop_persists(self):
        h = self.h
        ox, oy = self.orb0
        before = self.win_geom()
        self.mouse("press", ox + 15, oy - 12)
        h.pump(60)
        pos = []
        for i in range(1, 9):
            self.move(ox + 15 - i * 50, oy - 12 - i * 60)
            pos.append((h.run("root.ghostX"), h.run("root.ghostY"), self.win_geom(), h.run("root.dragGhost")))
        self.assertTrue(all(p[3] for p in pos))
        # the live copy follows the pointer, keeping the grab offset
        lx, ly = self.land(ox - 400, oy - 480)
        self.assertAlmostEqual(pos[-1][0], lx, delta=1); self.assertAlmostEqual(pos[-1][1], ly, delta=1)
        # the bar window never moved or resized mid-grab
        self.assertTrue(all(p[2] == before for p in pos), pos)
        # the pointer window is mapped and shows the copy
        self.assertTrue(h.q("pointerWin", "o.visible"))
        self.assertEqual(h.run("root.orbCX"), -1)          # not committed before the drop
        self.mouse("release", ox + 15 - 400, oy - 12 - 480)
        h.pump(300)
        self.assertFalse(h.run("root.dragGhost"))
        self.assertAlmostEqual(h.run("root.orbCX"), lx, delta=1)
        self.assertAlmostEqual(h.run("root.orbCY"), ly, delta=1)
        saved = json.loads(h.q("settingsFile", "o.stored"))
        self.assertAlmostEqual(saved["orbCX"], lx, delta=1)
        self.assertAlmostEqual(saved["orbCY"], ly, delta=1)
        self.assertFalse(h.run("root.expanded"), "the drop must not open the bar")
        c = h.orb_centre()                               # the real orb is now where it was dropped
        self.assertAlmostEqual(c[0], lx, delta=1); self.assertAlmostEqual(c[1], ly, delta=1)

    def test_copy_is_clamped_live_like_the_drop(self):
        h = self.h
        ox, oy = self.orb0
        self.mouse("press", ox, oy)
        self.move(ox - 300, oy); self.move(-570, -360)
        self.assertEqual((h.run("root.ghostX"), h.run("root.ghostY")), (320, 68))
        self.mouse("release", -570, -360); h.pump(100)
        self.assertEqual((h.run("root.orbCX"), h.run("root.orbCY")), (320, 68))

    def test_hovering_maps_the_pointer_window_before_any_press(self):
        h = self.h
        self.assertFalse(h.q("pointerWin", "o.visible"))
        h.set("orbHovered", True); h.pump(50)
        self.assertTrue(h.q("pointerWin", "o.visible"), "must be mapped before the button goes down")

    def test_cancel_mid_drag_commits(self):
        h = self.h
        ox, oy = self.orb0
        self.mouse("press", ox, oy); self.move(ox + 100, oy - 100); self.move(ox + 200, oy - 150)
        h.q("heroOrb", "(function(){ o.visible = false; return 1 })()")   # the grab is lost (see the HeroOrb test for the mechanism)
        h.pump(100)
        self.assertFalse(h.run("root.dragGhost"))
        lx, ly = self.land(ox + 200, oy - 150)
        self.assertAlmostEqual(h.run("root.orbCX"), lx, delta=1)
        self.assertAlmostEqual(h.run("root.orbCY"), ly, delta=1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
