"""Hero orb paint pacing (ArcView `pace` timer): rates, dt source, stop conditions, no look change from adaptive quality.

Offscreen + software only (QT_QPA_PLATFORM forced). Run: python3 -m unittest tests.orb.test_pacing  (a loaded box needs the loose bounds below).
"""
import os, sys, tempfile, time, unittest

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_QUICK_BACKEND"] = "software"
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ARC = os.path.join(ROOT, "shell", "arc").replace("\\", "/")

QML = """
import QtQuick
import "file:%s" as Arc
Item { width: 200; height: 200
  Arc.ArcView { objectName: "arc"; anchors.centerIn: parent; width: 112; height: 112; hero: true; orbD: 112; forceImage: true }
}
"""


class Pacing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQuick import QQuickView
        from PySide6.QtCore import QUrl, QObject
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv)
        d = tempfile.mkdtemp(prefix="pacing_")
        open(d + "/W.qml", "w").write(QML % ARC)
        cls.v = QQuickView(); cls.v.setSource(QUrl.fromLocalFile(d + "/W.qml"))
        assert not cls.v.errors(), cls.v.errors()
        cls.v.resize(200, 200); cls.v.show()
        cls.arc = cls.v.rootObject().findChild(QObject, "arc")
        cls.pump(300)

    @classmethod
    def tearDownClass(cls): cls.v.close()

    @staticmethod
    def pump(ms):
        from PySide6.QtCore import QEventLoop, QTimer
        l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()

    def rate(self, scene, secs=1.5, **props):
        for k, val in {**dict(animate=True, reducedMotion=False, hover=0.0), **props}.items(): self.arc.setProperty(k, val)
        self.arc.setProperty("scene", scene); self.pump(300)
        n0, t0 = self.arc.property("paintCount"), time.perf_counter()
        self.pump(int(secs * 1000))
        return (self.arc.property("paintCount") - n0) / (time.perf_counter() - t0)

    def test_idle_default_is_30_not_12(self):
        self.assertEqual(self.arc.property("idleFps"), 30)
        r = self.rate("ready")
        self.assertGreater(r, 22); self.assertLess(r, 36)

    def test_idle_fps_is_honoured(self):
        self.arc.setProperty("idleFps", 15)
        try:
            r = self.rate("ready")
            self.assertGreater(r, 10); self.assertLess(r, 19)
        finally: self.arc.setProperty("idleFps", 30)

    def test_active_scene_runs_near_60(self):
        r = self.rate("thinking")
        self.assertGreater(r, 40); self.assertLess(r, 66)

    def test_hover_lifts_idle_scene_to_60(self):
        r = self.rate("ready", hover=1.0)
        self.assertGreater(r, 40); self.assertLess(r, 66)

    def test_no_paints_when_paused_or_reduced(self):
        self.assertLess(self.rate("thinking", animate=False), 2)
        self.assertLess(self.rate("thinking", reducedMotion=True), 2)
        self.assertGreater(self.rate("thinking"), 40)         # and it comes back

    def test_hero_quality_never_degrades(self):
        self.rate("thinking", secs=0.5)
        self.assertEqual(self.arc.property("quality"), 0)       # adaptive detail loss would change the look under load

    def test_dt_comes_from_pacing_ticks(self):
        # a stalled event loop must not hand the simulation a giant or negative dt: the engine time stays monotonic and bounded
        self.rate("thinking", secs=0.3)
        t0 = self.arc.property("_t")
        time.sleep(0.4); self.pump(150)
        d = self.arc.property("_t") - t0
        self.assertGreaterEqual(d, 0)
        self.assertLess(d, 0.16 * 6)                             # each paint is clamped to 0.16 s of simulated time


if __name__ == "__main__":
    unittest.main()
