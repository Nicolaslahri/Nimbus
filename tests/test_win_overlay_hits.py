import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "windows"))
import overlay_hits  # noqa: E402


class PlanHits(unittest.TestCase):
    def test_clip_to_window(self):
        out = overlay_hits.plan_hits([{"id": "a", "x": -20, "y": 10, "w": 100, "h": 50}], 1920, 1080)
        self.assertEqual(out, [("a", 0, 10, 80, 50)])
        out = overlay_hits.plan_hits([{"id": "b", "x": 1900, "y": 1070, "w": 100, "h": 100}], 1920, 1080)
        self.assertEqual(out, [("b", 1900, 1070, 20, 10)])

    def test_drops_bad_and_offscreen(self):
        rects = [{"id": "off", "x": 2000, "y": 0, "w": 50, "h": 50}, {"id": "z", "x": 5, "y": 5, "w": 0, "h": 9},
                 {"id": "nan", "x": float("nan"), "y": 0, "w": 5, "h": 5}, {"x": 1, "y": 1, "w": 5, "h": 5},
                 {"id": "ok", "x": 10.6, "y": 10.2, "w": 40.4, "h": 20}]
        out = overlay_hits.plan_hits(rects, 1920, 1080)
        self.assertEqual([o[0] for o in out], ["ok"])
        self.assertTrue(all(v >= 1 for o in out for v in o[3:]))

    def test_keeps_newest_eight(self):
        rects = [{"id": f"d{i}", "x": i, "y": 0, "w": 10, "h": 10} for i in range(12)]
        out = overlay_hits.plan_hits(rects, 500, 500)
        self.assertEqual([o[0] for o in out], [f"d{i}" for i in range(4, 12)])
        self.assertEqual(overlay_hits.plan_hits(None, 5, 5), [])


class HitWindowQt(unittest.TestCase):
    def test_click_dismisses(self):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
        try:
            from PySide6.QtCore import QEvent, QPointF, Qt
            from PySide6.QtGui import QMouseEvent, QPointingDevice
            from tests.qtapp import gui_app  # winfix-r3:tests
        except ImportError:
            self.skipTest("PySide6 not installed")
        app = gui_app()
        got = []
        w = overlay_hits.make_hit_window_class()(got.append)
        w.did = "d1"
        w.setGeometry(10, 10, 40, 30)
        w.show()
        ev = QMouseEvent(QEvent.MouseButtonRelease, QPointF(5, 5), QPointF(15, 15), Qt.LeftButton, Qt.NoButton,
                         Qt.NoModifier, QPointingDevice.primaryPointingDevice())
        app.sendEvent(w, ev)
        self.assertEqual(got, ["d1"])
        w.did = ""
        app.sendEvent(w, ev)
        self.assertEqual(got, ["d1"])
        w.close()


if __name__ == "__main__":
    unittest.main()
