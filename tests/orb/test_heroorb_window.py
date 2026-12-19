"""HeroOrb.qml logic: clicks, drag, long-press stop, stop chip, caption rules, flight to the avatar slot.

Offscreen and software only (QT_QPA_PLATFORM forced here). Run: python3 tests/orb/test_heroorb_window.py
(or python3 -m pytest tests/orb/test_heroorb_window.py -s). The renderer is stepped by hand, no wall-clock animation.
"""
import os, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SHELL = os.path.join(ROOT, "shell").replace("\\", "/")

QML = """
import QtQuick
import "file:%s" as S
Rectangle { id: win; width: 520; height: 360; color: "#161826"
  QtObject { id: ui; objectName: "ui"
    property bool busy: false; property bool listening: false; property string partial: ""; property string errorText: ""
    property bool reducedMotion: false; property color danger: "#ff899c"; property color dim: "#b0b4ce"; property color ink: "#f5f5ff"
    property string sans: "sans"; property bool idleHidden: false; property bool arcOpen: false; property real orbShade: 0.4 }
  QtObject { id: arc; objectName: "arc"
    property string scene: "ready"; property int seq: 0; property real micLevel: 0; property real speakLevel: 0
    property real aimX: 0.5; property real aimY: 0.5; property int scrollDir: 1; property int keyCount: 2
    property real progress: 0; property bool muted: false; property string toolLabel: "" }
  Item { id: slot; objectName: "slot"; x: 54; y: 33; width: 50; height: 50 }
  S.HeroOrb { id: orb; objectName: "orb"; ui: ui; arc: arc; x: 204; y: 150; orbSize: 112; avatarSlot: slot
    forceImage: true; fixedDt: 1/30; paused: true; cardsDown: false }
}
"""
CX, CY = 260, 206          # orb centre in the window


class H:
    def __init__(self, reduced=False):
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQuick import QQuickView
        from PySide6.QtCore import QUrl, QObject
        self.app = QGuiApplication.instance() or QGuiApplication(sys.argv)
        d = tempfile.mkdtemp(prefix="heroorb_")
        open(d + "/W.qml", "w").write(QML % SHELL)
        self.v = QQuickView(); self.v.setSource(QUrl.fromLocalFile(d + "/W.qml"))
        assert not self.v.errors(), self.v.errors()
        self.v.resize(520, 360); self.v.show()
        r = self.v.rootObject()
        self.orb, self.ui, self.arc = (r.findChild(QObject, n) for n in ("orb", "ui", "arc"))
        self.ui.setProperty("reducedMotion", reduced)
        self.log = []
        self.orb.clicked.connect(lambda: self.log.append("click"))
        self.orb.stopRequested.connect(lambda: self.log.append("stop"))
        self.orb.resetRequested.connect(lambda: self.log.append("reset"))
        self.orb.dragReleased.connect(lambda x, y: self.log.append(("drop", round(x), round(y))))
        self.pump(150)

    def pump(self, ms):
        from PySide6.QtCore import QEventLoop, QTimer
        l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()

    def p(self, k): return self.orb.property(k)

    def set(self, o, k, v): getattr(self, o).setProperty(k, v)

    def click(self, x=CX, y=CY, btn=None):
        from PySide6.QtTest import QTest
        from PySide6.QtCore import Qt, QPoint
        QTest.mouseClick(self.v, btn or Qt.LeftButton, Qt.NoModifier, QPoint(x, y)); self.pump(30)

    def move(self, x, y):
        from PySide6.QtTest import QTest
        from PySide6.QtCore import QPoint
        QTest.mouseMove(self.v, QPoint(x, y)); self.pump(30)

    def close(self): self.v.close()


def test_click_inside_ellipse_only():
    from PySide6.QtCore import Qt
    h = H()
    h.click(); assert h.log == ["click"], h.log
    h.log.clear()
    # a corner of the hit square is outside the ellipse: no click
    h.click(CX - 50, CY - 50); assert h.log == [], h.log
    # far outside the beads: nothing at all
    h.click(CX + 100, CY); assert h.log == []
    h.close()


def test_right_and_middle_click():
    from PySide6.QtCore import Qt
    h = H()
    h.click(btn=Qt.RightButton); assert h.log == ["reset"], h.log
    h.click(btn=Qt.MiddleButton); assert h.ui.property("arcOpen") is True and h.log == ["reset"]
    h.click(btn=Qt.MiddleButton); assert h.ui.property("arcOpen") is False
    h.close()


def test_drag_reports_the_new_centre_and_does_not_click():
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt, QPoint
    h = H()
    QTest.mousePress(h.v, Qt.LeftButton, Qt.NoModifier, QPoint(CX, CY)); h.pump(20)
    for i in range(1, 6):
        QTest.mouseMove(h.v, QPoint(CX + i * 10, CY + i * 4)); h.pump(15)
    assert h.p("dragging") is True
    QTest.mouseRelease(h.v, Qt.LeftButton, Qt.NoModifier, QPoint(CX + 50, CY + 20)); h.pump(30)
    assert "click" not in h.log, h.log
    drops = [e for e in h.log if isinstance(e, tuple)]
    assert len(drops) == 1
    _, x, y = drops[0]
    assert abs(x - (CX + 50)) <= 2 and abs(y - (CY + 20)) <= 2, drops
    assert h.p("dragging") is False
    h.close()


def test_small_wobble_is_a_click_not_a_drag():
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt, QPoint
    h = H()
    QTest.mousePress(h.v, Qt.LeftButton, Qt.NoModifier, QPoint(CX, CY)); h.pump(10)
    QTest.mouseMove(h.v, QPoint(CX + 2, CY + 1)); h.pump(10)
    QTest.mouseRelease(h.v, Qt.LeftButton, Qt.NoModifier, QPoint(CX + 2, CY + 1)); h.pump(30)
    assert h.log == ["click"], h.log
    h.close()


def test_stop_chip_only_while_working_and_hovered():
    h = H()
    h.move(CX, CY); h.pump(300)
    assert h.p("hovered") is True
    chip = h.p("stopChip"); assert chip.property("width") == 0          # idle: no chip, nothing in the mask
    h.set("ui", "busy", True); h.pump(50)
    assert chip.property("width") == 34
    # the chip sits outside the hit ellipse, lower right
    assert chip.property("x") > h.p("hit").property("x") + h.p("hit").property("width") * 0.7
    cx = int(204 + chip.property("x") + 17 - 204 + 204)               # chip centre, window x
    cx = int(h.orb.property("x") + chip.property("x") + 17); cy = int(h.orb.property("y") + chip.property("y") + 17)
    h.move(cx, cy); h.pump(300)
    assert chip.property("width") == 34, "moving onto the chip must keep it"
    h.click(cx, cy); assert h.log == ["stop"], h.log
    h.set("ui", "busy", False); h.pump(50)
    assert chip.property("width") == 0
    h.close()


def test_long_press_stops_when_working():
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt, QPoint
    h = H()
    QTest.mousePress(h.v, Qt.LeftButton, Qt.NoModifier, QPoint(CX, CY)); h.pump(650)
    QTest.mouseRelease(h.v, Qt.LeftButton, Qt.NoModifier, QPoint(CX, CY)); h.pump(30)
    assert h.log == ["click"], "idle long press is just a click: %s" % h.log
    h.log.clear(); h.set("ui", "busy", True)
    QTest.mousePress(h.v, Qt.LeftButton, Qt.NoModifier, QPoint(CX, CY)); h.pump(650)
    QTest.mouseRelease(h.v, Qt.LeftButton, Qt.NoModifier, QPoint(CX, CY)); h.pump(30)
    assert h.log == ["stop"], h.log
    h.close()


def test_escape_stops_only_when_working():
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt
    h = H()
    h.move(CX, CY); h.pump(50)
    QTest.keyClick(h.v, Qt.Key_Escape); h.pump(20); assert h.log == []
    h.set("ui", "listening", True); h.pump(20)
    QTest.keyClick(h.v, Qt.Key_Escape); h.pump(20); assert h.log == ["stop"], h.log
    h.close()


def test_caption_rules():
    h = H()
    cap = h.p("caption")
    assert cap.property("width") == 0
    # tool step: label from the controller
    h.set("arc", "toolLabel", "Click Save"); h.set("arc", "scene", "click"); h.pump(60)
    assert h.p("capText") == "Click Save" and h.p("capOn") is True
    # a different message inside 900 ms is held back
    h.set("arc", "toolLabel", "Click Cancel"); h.pump(100)
    assert h.p("capText") == "Click Save"
    h.pump(900); assert h.p("capText") == "Click Cancel"
    # scene without a step: caption fades off
    h.set("arc", "scene", "thinking"); h.pump(1000); assert h.p("capOn") is False
    # default label when the daemon sent none
    h.set("arc", "toolLabel", ""); h.set("arc", "scene", "screenshot"); h.pump(60)
    assert h.p("capText") == "Taking a screenshot"
    # long text is clipped to 36 chars
    h.set("arc", "toolLabel", "Click the very long button name that never ends here"); h.set("arc", "scene", "click"); h.pump(1000)
    assert len(h.p("capText")) <= 36
    # errors are dangerous-coloured and last about 4 s, then the caption goes
    h.set("arc", "scene", "fault"); h.set("ui", "errorText", "Model unreachable"); h.pump(1000)
    assert h.p("capText") == "Model unreachable" and h.p("capDanger") is True
    h.pump(3500); assert h.p("capOn") is False
    # done: shown 1.2 s
    h.set("arc", "scene", "complete"); h.pump(100); assert h.p("capText") == "Done"
    h.pump(1500); assert h.p("capOn") is False
    # live transcript, tail of a long line, updates straight through
    h.set("arc", "scene", "listening"); h.set("ui", "listening", True); h.set("ui", "partial", "open the"); h.pump(60)
    h.set("ui", "partial", "open the settings and turn on dark mode right now please"); h.pump(60)
    assert h.p("capText").startswith("…") and h.p("capText").endswith("now please") and len(h.p("capText")) <= 36
    h.close()


def test_caption_sits_away_from_the_cards_and_hides_when_expanded():
    h = H()
    cap = h.p("caption")
    h.set("arc", "scene", "click"); h.set("arc", "toolLabel", "Click Save"); h.pump(60)
    assert cap.property("y") > 112                          # cards above: caption below the orb
    h.set("orb", "cardsDown", True); h.pump(30)
    assert cap.property("y") < 0                            # cards below: caption above the orb
    h.set("orb", "expanded", True); h.pump(50)
    assert h.p("capOn") is False
    h.close()


def test_flight_lands_on_the_avatar_slot():
    h = H()
    hit = h.p("hit")
    assert abs(hit.property("width") - 112 * 0.92) < 0.5
    h.set("orb", "expanded", True); h.pump(700)
    assert abs(h.p("fly") - 1) < 0.01
    # hit centre == slot centre (slot is at 54,33, 50 px, in window coordinates; the orb is at 204,150)
    cx = h.p("x") + hit.property("x") + hit.property("width") / 2
    cy = h.p("y") + hit.property("y") + hit.property("height") / 2
    assert abs(cx - 79) < 1.0 and abs(cy - 58) < 1.0, (cx, cy)
    assert abs(hit.property("width") - 112 * 0.92 * 50 / 112) < 0.5
    h.set("orb", "expanded", False); h.pump(700)
    assert h.p("fly") < 0.01 and abs(hit.property("width") - 112 * 0.92) < 0.5
    h.close()


def test_reduced_motion_swaps_without_flight():
    h = H(reduced=True)
    h.set("orb", "expanded", True); h.pump(30)
    assert h.p("fly") == 1
    h.close()


def test_ghost_is_inert():
    h = H()
    h.set("orb", "ghost", True); h.set("ui", "busy", True); h.pump(30)
    h.move(CX, CY); h.pump(300)
    h.click(); assert h.log == []
    assert h.p("stopChip").property("width") == 0
    h.close()


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print("ok   ", name)
            except Exception as e:
                import traceback; traceback.print_exc(); print("FAIL ", name, e); fails += 1
    sys.exit(1 if fails else 0)
