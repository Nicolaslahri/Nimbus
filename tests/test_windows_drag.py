"""Moving the orb on the Windows bar, bloom look: the window covers a monitor's work area, the orb moves inside it.

The stage drags the orb itself (BloomStage: orbDragged live, orbDropped / host.orbMoved on release); windows/bar.py keeps the
spot (position.json, desktop pixels), keeps it on the monitor the cursor is on, and re-fits the window to that monitor's
work area. Offscreen, no real window shown, no mouse: the cursor and the screens are injected.
Run: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_windows_drag
"""
import json
import sys as _sys; from pathlib import Path as _P; _sys.path.insert(0, str(_P(__file__).resolve().parent.parent))   # script mode (python tests/x.py) needs the repo root
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QObject, QMetaObject, Q_ARG, Qt          # noqa: E402
from PySide6.QtQuick import QQuickView                              # noqa: E402

from tests.test_windows_hero import Host, bar, app, plain, spin     # noqa: E402

import sys                                                          # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "windows"))
import win_bar_support as support                                   # noqa: E402

LAPTOP = (0, 0, 1536, 816)         # a 1920x1080 panel at 125 %, minus the taskbar
EXTERNAL = (1536, -144, 2560, 1400)  # a 2560x1440 monitor to the right, a little higher
MONITORS = [LAPTOP, EXTERNAL]
RADIUS = 184 * 0.9 / 2


class PlanBloom(unittest.TestCase):
    def test_no_saved_spot_is_the_main_screen_with_the_default_orb(self):
        plan = support.plan_bloom(MONITORS)
        self.assertEqual(plan["area"], LAPTOP)
        self.assertIsNone(plan["home"])

    def test_the_orb_stays_whole_inside_the_work_area(self):
        plan = support.plan_bloom(MONITORS, (5, 5), RADIUS)
        self.assertGreaterEqual(plan["orb"][0], RADIUS)
        self.assertGreaterEqual(plan["orb"][1], RADIUS)

    def test_the_orb_reaches_every_corner(self):
        ax, ay, aw, ah = LAPTOP
        m = RADIUS + 12
        for tx, ty, want in ((0, 0, (ax + m, ay + m)), (aw, 0, (ax + aw - m, ay + m)), (0, ah, (ax + m, ay + ah - m)),
                             (aw, ah, (ax + aw - m, ay + ah - m))):
            plan = support.plan_bloom([LAPTOP], (tx, ty), RADIUS)
            self.assertEqual(plan["area"], LAPTOP)
            self.assertAlmostEqual(plan["orb"][0], want[0])
            self.assertAlmostEqual(plan["orb"][1], want[1])
            self.assertAlmostEqual(plan["home"][0], want[0] - ax)

    def test_the_monitor_under_the_cursor_wins(self):
        plan = support.plan_bloom(MONITORS, (1500, 400), RADIUS, cursor=(2000, 500))
        self.assertEqual(plan["area"], EXTERNAL)
        self.assertGreaterEqual(plan["orb"][0], EXTERNAL[0] + RADIUS)

    def test_a_drop_off_every_screen_goes_to_the_nearest_one(self):
        plan = support.plan_bloom(MONITORS, (-300, 400), RADIUS)
        self.assertEqual(plan["area"], LAPTOP)
        self.assertGreaterEqual(plan["orb"][0], RADIUS)

    def test_a_work_area_smaller_than_the_orb_centres_it(self):
        plan = support.plan_bloom([(0, 0, 100, 100)], (10, 10), RADIUS)
        self.assertEqual(plan["orb"], (50.0, 50.0))

    def test_an_old_position_file_is_read(self):
        self.assertEqual(support.orb_from_position({"cx": 10.5, "cy": 20}), (10.5, 20.0))
        self.assertEqual(support.orb_from_position({"x": 100, "y": 50}), (100 + 380, 50 + 700 - 84))      # centred, default spot
        self.assertEqual(support.orb_from_position({"x": 100, "y": 50, "ox": 30, "oy": 40}), (130.0, 90.0))   # dropped near an edge
        self.assertIsNone(support.orb_from_position({"x": "a"}))
        self.assertIsNone(support.orb_from_position(None))


class NoActivate(unittest.TestCase):
    class U:
        def __init__(self, style):
            self.style = style
            self.sets = []

        def GetWindowLongPtrW(self, hwnd, idx):
            return self.style

        def SetWindowLongPtrW(self, hwnd, idx, v):
            self.style = v
            self.sets.append(v)

    def test_adds_and_removes_the_flag(self):
        u = self.U(0x00000080)                      # WS_EX_TOOLWINDOW
        self.assertTrue(support.set_no_activate(u, 1, True))
        self.assertTrue(u.style & support.WS_EX_NOACTIVATE)
        self.assertTrue(u.style & 0x80)             # the other styles stay
        self.assertTrue(support.set_no_activate(u, 1, False))
        self.assertFalse(u.style & support.WS_EX_NOACTIVATE)

    def test_no_change_is_not_written(self):
        u = self.U(support.WS_EX_NOACTIVATE)
        self.assertFalse(support.set_no_activate(u, 1, True))
        self.assertEqual(u.sets, [])

    def test_no_window_does_nothing(self):
        self.assertFalse(support.set_no_activate(self.U(0), 0, True))


class BridgeOrb(unittest.TestCase):
    """The Bridge's orb slots against a real (hidden) QQuickView on the offscreen screen."""

    def setUp(self):
        app()
        self.b = bar()
        self.view = QQuickView()
        self.view.setGeometry(0, 0, 1280, 720)
        self.bridge = self.b.Bridge.__new__(self.b.Bridge)          # no child processes
        self.b.QObject.__init__(self.bridge)
        self.bridge.view = self.view
        self.bridge.keys_on = False
        self.tmp = Path(tempfile.mkdtemp()) / "position.json"
        self.patches = [mock.patch.object(self.b, "POSITION", self.tmp),
                        mock.patch.object(self.b, "screen_areas", lambda: [(0, 0, 1280, 720)]),
                        mock.patch.object(self.b, "_cursor", lambda: (900, 400)),
                        mock.patch.dict(self.b.ORB, {"cx": None, "cy": None})]
        for p in self.patches:
            p.start()
        self.addCleanup(mock.patch.stopall)

    def test_screen_info_is_the_window(self):
        info = json.loads(self.bridge.screenInfo())
        self.assertEqual((info["screenW"], info["screenH"]), (1280, 720))
        self.assertEqual(info["workArea"], [0, 0, 1280, 720])
        self.assertGreater(info["dpr"], 0)

    def test_the_default_home_is_unknown(self):
        self.assertEqual(json.loads(self.bridge.orbHome()), [-1, -1])

    def test_a_drop_is_saved_and_comes_back_as_home(self):
        got = []
        self.bridge.screenChanged.connect(lambda: got.append(1))
        self.bridge.saveOrb(300.0, 250.0)
        self.assertEqual(json.loads(self.tmp.read_text("utf-8")), {"cx": 300.0, "cy": 250.0})
        self.assertEqual(json.loads(self.bridge.orbHome()), [300.0, 250.0])
        self.assertEqual(got, [1])

    def test_a_drop_past_the_edge_is_pulled_back_on(self):
        self.bridge.saveOrb(-50.0, 9000.0)
        x, y = json.loads(self.bridge.orbHome())
        self.assertGreaterEqual(x, 80)
        self.assertLessEqual(y, 720 - 80)

    def test_reset_goes_back_to_the_default_spot(self):
        self.bridge.saveOrb(300.0, 250.0)
        self.bridge.resetPosition()
        self.assertEqual(json.loads(self.bridge.orbHome()), [-1, -1])
        self.assertFalse(self.tmp.exists())

    def test_the_pointer_is_in_window_coordinates_or_unknown(self):
        self.assertEqual(json.loads(self.bridge.pointer()), [900, 400])
        with mock.patch.object(self.b, "_cursor", lambda: (3000, 40)):
            self.assertEqual(json.loads(self.bridge.pointer()), [-1, -1])

    def test_keys_are_remembered(self):
        self.bridge.setKeys(True, False)
        self.assertTrue(self.bridge.keys_on)
        self.bridge.setKeys(False, False)
        self.assertFalse(self.bridge.keys_on)


class FitBloom(unittest.TestCase):
    def test_the_window_becomes_the_work_area(self):
        app()
        b = bar()
        view = QQuickView()
        areas = [(0, 0, 1280, 700)]
        with mock.patch.object(b, "screen_areas", lambda: areas):
            plan = b.fit_bloom(view, None)
        self.assertEqual(plan["area"], areas[0])
        self.assertEqual((view.x(), view.y(), view.width()), (0, 0, 1280))
        self.assertIn(view.height(), (700, 699))       # one pixel short when the area is a whole monitor (auto-hide taskbar)


class OrbDropReachesTheBridge(Host):
    """bar.qml: the stage reports a drop through host.orbMoved, and WinBloomHost hands it to bridge.saveOrb."""

    def test_the_drop_is_saved_in_window_coordinates(self):
        host = self.root.findChild(QObject, "winHost")
        QMetaObject.invokeMethod(host, "orbMoved", Qt.DirectConnection, Q_ARG("QVariant", 1100), Q_ARG("QVariant", 600))
        self.assertEqual(self.bridge.orbs[-1], (1100.0, 600.0))

    def test_a_saved_spot_is_where_the_stage_puts_the_orb(self):
        self.bridge.home = [200, 150]
        self.bridge.screenChanged.emit()
        spin(80)
        c = self.stage().property("orbCenter")
        self.assertAlmostEqual(c.x(), 200, delta=1)
        self.assertAlmostEqual(c.y(), 150, delta=1)


if __name__ == "__main__":
    unittest.main()
