"""Dragging the orb on the Windows bar: windows/bar.py WindowMover follows the cursor live and saves the drop spot.

Offscreen, no real window shown, no mouse: the cursor and the button are injected. Run:
QT_QPA_PLATFORM=offscreen python -m unittest tests.test_windows_drag
"""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.pop("QT_QPA_PLATFORMTHEME", None)

from PySide6.QtGui import QGuiApplication   # noqa: E402
from PySide6.QtQuick import QQuickView      # noqa: E402
from PySide6.QtTest import QTest            # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
_app = None
_mod = None


def app():
    global _app
    if _app is None:
        _app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    return _app


def bar():
    global _mod
    if _mod is None:
        spec = importlib.util.spec_from_file_location("nimbus_windows_bar_drag", ROOT / "windows" / "bar.py")
        _mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_mod)
    return _mod


def spin(ms=30):
    end = time.time() + ms / 1000
    while time.time() < end:
        app().processEvents()
        QTest.qWait(2)


class Pointer:
    def __init__(self):
        self.pos, self.down = (500, 500), True

    def cursor(self):
        return self.pos

    def button(self):
        return self.down


class MoverTest(unittest.TestCase):
    def setUp(self):
        app()
        self.b = bar()
        self.tmp = tempfile.mkdtemp()
        self.old = self.b.POSITION
        self.b.POSITION = Path(self.tmp) / "position.json"
        self.view = QQuickView()
        self.view.resize(self.b.WIN_W, self.b.WIN_H)
        self.view.setPosition(100, 50)
        self.ptr = Pointer()
        self.mover = self.b.WindowMover(self.view, cursor=self.ptr.cursor, button_down=self.ptr.button)
        self.done = []
        self.mover.finished.connect(lambda x, y: self.done.append((x, y)))

    def tearDown(self):
        self.b.POSITION = self.old

    def test_window_follows_the_cursor_live(self):
        self.assertTrue(self.mover.begin())
        for dx, dy in ((10, 4), (60, 20), (120, -30)):
            self.ptr.pos = (500 + dx, 500 + dy)
            self.mover.step()
            self.assertEqual((self.view.x(), self.view.y()), (100 + dx, 50 + dy))   # follows on every tick, not at the drop
        self.assertEqual(self.done, [])

    def test_timer_drives_it_and_drop_saves_the_spot(self):
        self.mover.begin()
        self.ptr.pos = (540, 520)
        spin(40)
        self.assertEqual((self.view.x(), self.view.y()), (140, 70))
        self.ptr.down = False
        spin(40)
        self.assertEqual(self.done, [(140, 70)])
        self.assertFalse(self.mover.active)
        self.assertFalse(self.mover.timer.isActive())
        self.assertEqual(json.loads(self.b.POSITION.read_text(encoding="utf-8")), {"x": 140, "y": 70})

    def test_released_before_the_first_tick_ends_at_once(self):
        self.mover.begin()
        self.ptr.down = False
        self.mover.step()
        self.assertEqual(len(self.done), 1)
        self.assertFalse(self.mover.active)

    def test_second_begin_while_moving_is_ignored(self):
        self.assertTrue(self.mover.begin())
        self.ptr.pos = (520, 500)
        self.mover.step()
        self.assertFalse(self.mover.begin())          # origin must not be re-taken mid-drag (the orb would jump)
        self.ptr.pos = (530, 500)
        self.mover.step()
        self.assertEqual(self.view.x(), 130)

    def test_window_is_only_touched_when_the_cursor_moved(self):
        moves = []
        self.view.xChanged.connect(lambda v: moves.append(v))
        self.mover.begin()
        for _ in range(5):
            self.mover.step()
        self.assertEqual(moves, [])
        self.ptr.pos = (505, 500)
        self.mover.step()
        self.mover.step()
        self.assertEqual(moves, [105])

    def test_dropped_off_every_screen_is_pulled_back(self):
        self.mover.begin()
        self.ptr.pos = (500 + 90000, 500)
        self.mover.step()
        self.ptr.down = False
        self.mover.step()
        sc = QGuiApplication.primaryScreen().availableGeometry()
        self.assertTrue(sc.contains(self.view.x() + self.b.WIN_W // 2, self.view.y() + self.b.WIN_H - self.b.ORB_CY_FROM_BOTTOM))
        self.assertEqual(self.done[-1], (self.view.x(), self.view.y()))

    def test_can_drag_again_after_a_drop(self):
        self.mover.begin()
        self.ptr.down = False
        self.mover.step()
        self.ptr.down = True
        self.ptr.pos = (500, 500)
        self.assertTrue(self.mover.begin())
        self.ptr.pos = (510, 500)
        self.mover.step()
        self.assertEqual(self.view.x(), self.done[0][0] + 10)


class BridgeTest(unittest.TestCase):
    def test_bridge_start_move_reports_moving_and_finished(self):
        app()
        b = bar()
        view = QQuickView()
        view.resize(b.WIN_W, b.WIN_H)
        bridge = b.Bridge.__new__(b.Bridge)          # no child processes: only the drag part of the bridge
        b.QObject.__init__(bridge)
        bridge.view, bridge.mover = view, None
        ptr = Pointer()
        bridge.mover = b.WindowMover(view, cursor=ptr.cursor, button_down=ptr.button, parent=bridge)
        bridge.mover.finished.connect(bridge._moved)
        events = []
        bridge.movingChanged.connect(lambda: events.append(("moving", bridge.moving)))
        bridge.moveFinished.connect(lambda: events.append("finished"))
        old = b.POSITION
        b.POSITION = Path(tempfile.mkdtemp()) / "p.json"
        try:
            bridge.startMove()
            self.assertTrue(bridge.moving)
            ptr.down = False
            bridge.mover.step()
            self.assertFalse(bridge.moving)
        finally:
            b.POSITION = old
        self.assertEqual(events, [("moving", True), ("moving", False), "finished"])


from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, Signal   # noqa: E402
from PySide6.QtGui import QMouseEvent                              # noqa: E402
from tests import test_windows_hero as H                           # noqa: E402


class DragBridge(H.MockBridge):
    moveFinished = Signal()


class QmlDrag(H.Host):
    def setUp(self):
        self._orig = H.MockBridge
        H.MockBridge = DragBridge          # Host.setUp builds its bridge from this name
        try:
            super().setUp()
        finally:
            H.MockBridge = self._orig

    def _drag(self, finish_first):
        c = self.centre()
        QTest.mousePress(self.view, Qt.LeftButton, Qt.NoModifier, c)
        for d in (QPoint(20, 6), QPoint(40, 12)):
            QGuiApplication.sendEvent(self.view, QMouseEvent(QEvent.MouseMove, QPointF(c + d), QPointF(self.view.mapToGlobal(c + d)),
                                                             Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
            spin(20)
        if finish_first:
            self.bridge.moveFinished.emit()   # python saw the button come up before Qt delivered the release
            spin(20)
        QTest.mouseRelease(self.view, Qt.LeftButton, Qt.NoModifier, c + QPoint(40, 12))
        spin(30)

    def test_drag_starts_the_window_move_once_and_is_not_a_click(self):
        self._drag(False)
        self.assertEqual(self.bridge.moves, 1)
        self.assertFalse(self.prop("expanded"))

    def test_drop_reported_before_the_release_is_still_not_a_click(self):
        self._drag(True)
        self.assertFalse(self.prop("expanded"))

    def test_a_click_after_a_drag_works_again(self):
        self._drag(False)
        spin(300)                      # the drag flag clears a moment after the drop
        QTest.mouseClick(self.view, Qt.LeftButton, Qt.NoModifier, self.centre())
        spin(80)
        self.assertTrue(self.prop("expanded"))


if __name__ == "__main__":
    unittest.main()
