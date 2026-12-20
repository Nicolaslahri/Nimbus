"""Round 20 Windows host: cross-monitor orb drops on a mixed-DPI desktop, and a second `bar.py --settings x` reaching the
running bar. Run: QT_QPA_PLATFORM=offscreen python -m unittest tests.test_r20_winhost"""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows")) if _p not in _sys.path]  # noqa: E402
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtQuick import QQuickView  # noqa: E402

import win_bar_support as support  # noqa: E402
import win_dpi  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
_app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
_mod = None


def bar():
    global _mod
    if _mod is None:
        spec = importlib.util.spec_from_file_location("nimbus_bar_r20", ROOT / "windows" / "bar.py")
        _mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_mod)
    return _mod


# The laptop: primary 2560x1400 at 100%, the panel right of it 2560x1208 physical at 150% (1707x805 in Qt's DIPs).
PRIMARY_RECT, PRIMARY_GEO = (0, 0, 2560, 1400), (0, 0, 2560, 1400)
PANEL_RECT, PANEL_GEO = (2560, 0, 5120, 1208), (2560, 0, 1707, 805)
SCREENS = [(PRIMARY_RECT, PRIMARY_GEO), (PANEL_RECT, PANEL_GEO)]
AREAS = [(0, 0, 2560, 1360), (2560, 0, 1707, 765)]   # work areas in Qt coordinates (taskbars out)


class PhysToQt(unittest.TestCase):
    def test_primary_point_is_unchanged(self):
        self.assertEqual(win_dpi.phys_to_qt(1280, 700, SCREENS), (1280, 700))

    def test_panel_point_uses_the_panels_own_scale(self):
        x, y = win_dpi.phys_to_qt(3840, 604, SCREENS)
        self.assertAlmostEqual(x, 2560 + 1280 / (2560 / 1707), places=3)   # ~3413, not 3840 / 1.5 = 2560
        self.assertAlmostEqual(y, 604 / (2560 / 1707), places=3)


class FakeView:
    def __init__(self, x, y):
        self._x, self._y = x, y

    def x(self): return self._x
    def y(self): return self._y
    def setPosition(self, x, y): self._x, self._y = int(x), int(y)


class Drop(unittest.TestCase):
    def setUp(self):
        self.b = bar()
        self.b.HERO_ON = True
        self.b.ORB.update(ox=self.b.WIN_W / 2, oy=self.b.WIN_H - self.b.ORB_CY_FROM_BOTTOM, dx=0.0, dy=0.0, top=False)

    def drop(self, phys_cursor, drifted_window):
        """The orb is grabbed at its centre on the primary (cursor 1280,700) and dropped with the cursor at phys_cursor;
        Qt left the window at `drifted_window` (it moves and rescales a window that crossed to the 150% panel)."""
        b = self.b
        view = FakeView(1280 - b.WIN_W // 2, 700 - (b.WIN_H - b.ORB_CY_FROM_BOTTOM))
        cur = {"p": (1280, 700)}
        conv = lambda: tuple(round(v) for v in win_dpi.phys_to_qt(*cur["p"], SCREENS))
        m = b.WindowMover(view, cursor=conv, button_down=lambda: True, areas=lambda: AREAS)
        m.begin()
        cur["p"] = phys_cursor
        view.setPosition(*drifted_window)
        orig = b.save_position
        b.save_position = lambda v: None
        try:
            m.end()
        finally:
            b.save_position = orig
        return view, (view.x() + b.ORB["ox"], view.y() + b.ORB["oy"])

    def test_drop_at_primary_centre_stays_on_primary(self):
        view, (cx, cy) = self.drop((1280, 700), drifted_window=(2493, 63))
        self.assertAlmostEqual(cx, 1280, delta=2)
        self.assertAlmostEqual(cy, 700, delta=2)
        self.assertTrue(0 <= view.x() and view.x() + self.b.WIN_W <= 2560, view.x())

    def test_drop_on_panel_lands_under_cursor(self):
        view, (cx, cy) = self.drop((3840, 604), drifted_window=(2651, 177))
        qx, qy = win_dpi.phys_to_qt(3840, 604, SCREENS)
        self.assertAlmostEqual(cx, qx, delta=2)
        self.assertAlmostEqual(cy, qy, delta=2)
        self.assertGreaterEqual(view.x(), 2560)

    def test_cursor_on_the_panel_is_not_read_as_primary(self):
        # a raw physical x of 3840 against the primary-sized work area would be off the panel; converted it is inside it
        qx, _ = win_dpi.phys_to_qt(3840, 604, SCREENS)
        self.assertTrue(2560 <= qx < 2560 + 1707)


class Requests(unittest.TestCase):
    def test_args_to_requests(self):
        self.assertEqual(support.request_for_args("camera", False), {"cmd": "settings", "section": "camera"})
        self.assertEqual(support.request_for_args("", False), {"cmd": "settings", "section": "setup"})
        self.assertEqual(support.request_for_args(None, True), {"cmd": "wizard"})
        self.assertIsNone(support.request_for_args(None, False))

    def test_roundtrip_and_garbage(self):
        d = support.decode_request(support.encode_request({"cmd": "settings", "section": "camera"}))
        self.assertEqual(d, {"cmd": "settings", "section": "camera"})
        self.assertIsNone(support.decode_request(b"not json\n"))
        self.assertIsNone(support.decode_request(b'{"cmd":"rm"}\n'))

    def test_forward_retries_until_first_bar_listens(self):
        t = {"n": 0, "now": 0.0}
        sent = []

        def send(data):
            t["n"] += 1
            if t["n"] < 3:
                return False
            sent.append(data)
            return True
        ok = support.forward_request(send, {"cmd": "settings", "section": "camera"}, 10,
                                     sleep=lambda s: t.__setitem__("now", t["now"] + s), clock=lambda: t["now"])
        self.assertTrue(ok)
        self.assertEqual(len(sent), 1)

    def test_forward_gives_up(self):
        t = {"now": 0.0}
        self.assertFalse(support.forward_request(lambda d: False, {"cmd": "wizard"}, 1,
                                                 sleep=lambda s: t.__setitem__("now", t["now"] + s), clock=lambda: t["now"]))

    def test_real_local_socket_reaches_running_bar(self):
        from PySide6.QtCore import QTimer
        b = bar()

        class FakeBridge(QObject):
            openSettings = Signal(str)
            openWizard = Signal(str)
            shown = Signal()
            view = None
        fb = FakeBridge()
        got = []
        fb.openSettings.connect(got.append)
        name = "NimbusBarTest%d" % os.getpid()
        srv = b.BarRequests(fb, name=name)
        self.assertTrue(srv.listening)
        b.pipe_name = lambda: name
        # the client side blocks (waitFor*); the server must run meanwhile, so pump events from a timer
        pump = QTimer()
        pump.timeout.connect(_app.processEvents)
        pump.start(5)
        import threading
        res = []
        th = threading.Thread(target=lambda: res.append(b.forward_to_running_bar({"cmd": "settings", "section": "camera"}, 5)))
        th.start()
        import time
        end = time.time() + 6
        while th.is_alive() and time.time() < end:
            _app.processEvents()
            time.sleep(0.005)
        th.join(1)
        for _ in range(50):
            _app.processEvents()
            time.sleep(0.005)
        pump.stop()
        self.assertEqual(res, [True])
        self.assertEqual(got, ["camera"])


if __name__ == "__main__":
    unittest.main()
