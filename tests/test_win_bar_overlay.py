"""windows/bar.py OverlayScreen: the hit windows that let a click dismiss a drawing (Qt offscreen, no real windows)."""
import os
import sys
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "windows"))
try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtTest import QTest
    import bar
except ImportError:  # no PySide6
    bar = None


@unittest.skipIf(bar is None, "PySide6 missing")
class Hits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv)

    def make(self):
        sc = self.app.primaryScreen()
        g = sc.geometry()
        o = bar.OverlayScreen(sc, (g.x(), g.y(), g.x() + g.width(), g.y() + g.height()))
        self.addCleanup(lambda: o.setHits([]))
        return o

    def test_one_window_per_drawing_placed_and_clipped(self):
        o = self.make()
        g = o.screen.geometry()
        o.setHits([{"id": "a", "x": 10, "y": 20, "w": 50, "h": 40}, {"id": "b", "x": -30, "y": 5, "w": 60, "h": 10}])
        vis = [w for w in o._hits if w.isVisible()]
        self.assertEqual([w.did for w in vis], ["a", "b"])
        a, b = vis
        self.assertEqual((a.x(), a.y(), a.width(), a.height()), (g.x() + 10, g.y() + 20, 50, 40))
        self.assertEqual((b.x(), b.width()), (g.x(), 30))   # clipped at the left edge of this monitor

    def test_fewer_drawings_hides_the_extra_windows_and_clears_ids(self):
        o = self.make()
        o.setHits([{"id": "a", "x": 0, "y": 0, "w": 9, "h": 9}, {"id": "b", "x": 20, "y": 0, "w": 9, "h": 9}])
        o.setHits([{"id": "b", "x": 20, "y": 0, "w": 9, "h": 9}])
        self.assertEqual([w.did for w in o._hits], ["b", ""])
        self.assertFalse(o._hits[1].isVisible())
        o.setHits([])
        self.assertFalse(any(w.isVisible() for w in o._hits))

    def test_left_release_on_a_hit_window_dismisses_that_drawing(self):
        o = self.make()
        got = []
        o.dismissed.connect(got.append)
        o.setHits([{"id": "a", "x": 0, "y": 0, "w": 30, "h": 30}])
        w = o._hits[0]
        QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, QPoint(5, 5))
        self.assertEqual(got, ["a"])
        QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, QPoint(5, 5))
        self.assertEqual(got, ["a"])   # only the primary button; Qt already maps swapped buttons to logical ones

    def test_no_polling_left(self):
        o = self.make()
        self.assertFalse(hasattr(o, "_check_click"))


if __name__ == "__main__":
    unittest.main()
