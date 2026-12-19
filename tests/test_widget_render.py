"""Draw every shipped widget offscreen with the shared QML (shell/WidgetView.qml) and check it really paints.

Needs PySide6; skipped without it. Set NIMBUS_RENDER_OUT=/some/dir to keep the PNGs for a look.
"""
import os
import sys
import time
import unittest

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

import widgets as W
from tests.test_widgets import QML_OK

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.environ.get("NIMBUS_RENDER_OUT")

SAMPLE = {
    "np": {"ok": True, "active": True, "playing": True, "title": "Midnight City", "artist": "M83", "progress": 0.4},
    "sys": {"ok": True, "cpu": 37, "ram": 62, "ram_used_gb": 9.9, "ram_total_gb": 16, "disk": 71, "disk_free_gb": 220},
    "clock": {"ok": True, "time": "14:07", "date": "Sat 19 Dec"},
    "tm": {"ok": True, "items": [{"label": "Tea", "remaining": 95, "progress": 0.4}, {"label": "Laundry", "remaining": 1500, "progress": 0.1}]},
    "nt": {"ok": True, "items": ["buy milk", "call the dentist on monday about the crown", "rename the render folder"]},
    "cal": {"ok": True, "items": [{"when": "9:30 AM", "title": "Stand-up"}, {"when": "2:00 PM", "title": "Review the grade"}]},
}


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def view(self):
        v = QQuickView()
        v.setResizeMode(QQuickView.SizeRootObjectToView)
        v.setSource(QUrl.fromLocalFile(os.path.join(HERE, "qml", "WidgetHarness.qml")))
        self.assertEqual([e.toString() for e in v.errors()], [])
        v.resize(360, 220)
        v.show()
        return v

    def grab(self, v, name):
        end = time.time() + 0.8          # let the bars finish their 220 ms grow animation
        while time.time() < end:
            self.app.processEvents()
            time.sleep(0.01)
        img = v.grabWindow()
        if OUT:
            os.makedirs(OUT, exist_ok=True)
            img.save(os.path.join(OUT, name + ".png"))
        return img

    def distinct_colors(self, img):
        seen = set()
        for x in range(0, img.width(), 3):
            for y in range(0, img.height(), 3):
                seen.add(img.pixel(x, y))
        return len(seen)

    def test_every_template_paints_text_and_bars(self):
        for name, tpl in W.TEMPLATES.items():
            spec, errs = W.validate_spec(tpl)
            self.assertEqual(errs, [])
            frame = W.render_frame(spec, SAMPLE, {})
            v = self.view()
            root = v.rootObject()
            view = root.findChild(QObject, "view")
            view.setProperty("frame", frame)
            view.setProperty("widgetId", name)
            img = self.grab(v, name)
            self.assertGreater(self.distinct_colors(img), 12, f"{name} looks blank")
            self.assertEqual([e for e in (v.errors() or [])], [])
            v.close()

    def test_a_qml_widget_runs_and_a_broken_one_shows_the_error(self):
        self.assertEqual(W.check_qml(QML_OK), [])
        v = self.view()
        view = v.rootObject().findChild(QObject, "view")
        view.setProperty("qmlData", {"data": {"sys": {"cpu": 42}}, "vars": {}})
        view.setProperty("qmlSource", QML_OK)
        self.grab(v, "qml-widget")
        self.assertEqual(view.property("errorText"), "")
        view.setProperty("qmlSource", "import QtQuick\nItem { Rectangle { colour: 1 } }\n")
        self.grab(v, "qml-broken")
        self.assertNotEqual(view.property("errorText"), "")
        v.close()

    def test_confirm_overlay_shows_the_question(self):
        spec, _ = W.validate_spec(W.TEMPLATES["now-playing"])
        v = self.view()
        view = v.rootObject().findChild(QObject, "view")
        view.setProperty("widgetId", "now-playing")
        view.setProperty("frame", W.render_frame(spec, SAMPLE, {}))
        before = self.grab(v, "confirm-before")
        view.setProperty("confirm", {"token": "t", "id": "now-playing", "kind": "action", "prompt": "Run: “send an email to bob”?"})
        after = self.grab(v, "confirm-after")
        self.assertTrue(view.property("asking"))
        self.assertNotEqual(before, after)
        view.setProperty("confirm", {"token": "t", "id": "other", "kind": "action", "prompt": "x"})
        self.app.processEvents()
        self.assertFalse(view.property("asking"))        # a question for another widget is not shown here
        v.close()


if __name__ == "__main__":
    unittest.main()
