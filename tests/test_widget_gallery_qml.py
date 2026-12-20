"""Offscreen render of the Widgets settings page with the real host data (skipped without PySide6)."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import unittest
from unittest import mock

try:
    from PySide6.QtCore import QObject, QUrl, Slot, Property, Signal
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtQuick import QQuickItem, QQuickWindow
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

from widget_gallery import bridge, providers
from widget_gallery.host import Host
from widget_gallery.store import Store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HARNESS = """
import QtQuick
Item {
    id: root
    width: 640; height: 360
    property var sent: []
    QtObject {
        id: ui
        property var galleryCatalog: []
        property var galleryModels: []
        property var galleryConfirm: null
        property string galleryMsg: ""
        readonly property string sans: "Sans"
        readonly property color ink: "#eef2ff"
        readonly property color dim: "#9aa3c0"
        readonly property color cyan: "#83e4fa"
        readonly property color violet: "#bdaaff"
        readonly property color hairline: "#24ffffff"
        function toClient(o) { root.sent.push(JSON.stringify(o)) }
    }
    function setData(cat, models) { ui.galleryCatalog = JSON.parse(cat); ui.galleryModels = JSON.parse(models) }
    function setConfirm(c) { ui.galleryConfirm = JSON.parse(c) }
    WidgetGallery { anchors.fill: parent; ui: ui }
}
"""


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class Render(unittest.TestCase):
    def test_page_renders_catalog_and_added_widgets(self):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
        app = QGuiApplication.instance() or QGuiApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            host = Host(store)
            card = {"place": "Pune", "temp": 28, "cond": "Clear", "icon": "x", "feels": 30, "wind": 9, "low": 20, "high": 31}
            with mock.patch("widget_gallery.adapters.weather", return_value=card):
                for t in ("clock", "weather", "todo", "launch", "countdown"):
                    host.add(t, {})
                uid = next(i["uid"] for i in store.instances() if i["type"] == "todo")
                host.act(uid, "add", {"text": "Buy milk"})
                _, data = bridge.snapshot(host)
            with open(os.path.join(tmp, "WidgetGallery.qml"), "w") as f:
                f.write(open(os.path.join(ROOT, "shell", "WidgetGallery.qml")).read())
            with open(os.path.join(tmp, "NimbusButton.qml"), "w") as f:
                f.write(open(os.path.join(ROOT, "shell", "NimbusButton.qml")).read())
            with open(os.path.join(tmp, "Harness.qml"), "w") as f:
                f.write(HARNESS)
            engine = QQmlEngine()
            comp = QQmlComponent(engine, QUrl.fromLocalFile(os.path.join(tmp, "Harness.qml")))
            item = comp.create()
            self.assertIsNotNone(item, [e.toString() for e in comp.errors()])
            item.setData(json.dumps(data["catalog"]), json.dumps(data["models"]))
            item.setConfirm(json.dumps({"cmd": "gallery_remove", "uid": uid, "message": "Remove the To-do list widget?"}))
            win = QQuickWindow()
            win.resize(640, 360)
            item.setParentItem(win.contentItem())
            win.show()
            for _ in range(5):
                app.processEvents()
            img = win.grabWindow()
            self.assertFalse(img.isNull())
            self.assertGreater(len({img.pixel(x, y) for x in range(0, 640, 7) for y in range(0, 360, 7)}), 8)
            out = os.environ.get("NIMBUS_RENDER_OUT")
            if out:
                img.save(out)
            self.assertEqual(len(data["catalog"]), 10)
            self.assertEqual(len(data["models"]), 5)
            win.close()


if __name__ == "__main__":
    unittest.main()
