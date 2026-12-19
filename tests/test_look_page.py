"""The Look page of the settings window (shell/ui/LookPage.qml), offscreen: defaults, what each control sends,
the size snap, the dim state of the orb options, and the wiring in SettingsApp.qml and SettingsWindow.qml."""
import json
import os
import sys
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "shell" / "ui"
try:
    from PySide6.QtCore import QMetaObject, QObject, Qt, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE = True
except ImportError:
    HAVE = False

HOST = """
import QtQuick
Item {
    id: host
    width: 700; height: 700
    property string log: "[]"
    property alias page: loader.item
    Loader { id: loader; anchors.fill: parent; source: "%s" }
    Connections {
        target: loader.item
        function onSetValue(key, value) { const a = JSON.parse(host.log); a.push([key, value]); host.log = JSON.stringify(a) }
    }
}
""" % (UI / "LookPage.qml").as_uri()


@unittest.skipUnless(HAVE, "PySide6 not installed")
class LookPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])

    def make(self):
        v = QQuickView()
        hostfile = Path(os.environ.get("TMPDIR", "/tmp")) / f"look-host-{os.getpid()}.qml"
        hostfile.write_text(HOST)
        self.addCleanup(hostfile.unlink)
        v.setSource(QUrl.fromLocalFile(str(hostfile)))
        self.assertEqual(v.status(), QQuickView.Status.Ready, [e.toString() for e in v.errors()])
        v.show()
        self.addCleanup(v.close)
        self.app.processEvents()
        return v

    def click(self, v, name):
        from PySide6.QtCore import QPointF
        from PySide6.QtTest import QTest
        it = self.child(v, name)
        c = it.mapToScene(QPointF(it.width() / 2, it.height() / 2)).toPoint()
        QTest.mouseClick(v, Qt.LeftButton, Qt.NoModifier, c)
        self.app.processEvents()

    def calls(self, v):
        return json.loads(v.rootObject().property("log"))

    def page(self, v):
        return v.rootObject().property("page")

    def child(self, v, name):
        self._page = self.page(v)       # keep the wrapper alive: its children's wrappers die with it
        return self._page.findChild(QObject, name)

    def test_defaults_are_orb_only_112_shade_on(self):
        v = self.make()
        p = self.page(v)
        self.assertTrue(p.property("heroOrb"))
        self.assertFalse(p.property("alwaysShowBar"))
        self.assertEqual(p.property("orbPx"), 112)
        self.assertTrue(p.property("orbAdaptiveShade"))
        self.assertTrue(p.property("orbLook"))
        self.assertTrue(self.child(v, "lookHero").property("checked"))
        self.assertFalse(self.child(v, "lookBar").property("checked"))
        self.assertTrue(self.child(v, "lookShade").property("checked"))
        self.assertEqual(self.child(v, "orbSizeSlider").property("value"), 112)

    def test_toggles_send_their_key(self):
        v = self.make()
        self.click(v, "lookBar")
        self.click(v, "lookShade")
        self.click(v, "lookHero")
        self.assertEqual(self.calls(v), [["alwaysShowBar", True], ["orbAdaptiveShade", False], ["heroOrb", False]])

    def test_size_snaps_and_clamps(self):
        v = self.make()
        p = self.page(v)
        from PySide6.QtCore import Q_ARG, Q_RETURN_ARG
        def s(x):
            return QMetaObject.invokeMethod(p, "snapOrbSize", Qt.DirectConnection, Q_RETURN_ARG("QVariant"), Q_ARG("QVariant", x))
        self.assertEqual(s(113), 112)
        self.assertEqual(s(117), 120)
        self.assertEqual(s(10), 80)
        self.assertEqual(s(999), 160)
        self.assertEqual(s(None), 112)
        self.assertEqual(s("abc"), 112)

    def test_options_dim_unless_the_orb_is_what_shows(self):
        v = self.make()
        p = self.page(v)
        opts = self.child(v, "lookOptions")
        self.assertTrue(opts.property("enabled"))
        p.setProperty("alwaysShowBar", True)
        self.app.processEvents()
        self.assertFalse(p.property("orbLook"))
        self.assertFalse(opts.property("enabled"))
        p.setProperty("alwaysShowBar", False)
        p.setProperty("heroOrb", False)
        self.app.processEvents()
        self.assertFalse(opts.property("enabled"))

    def test_host_echo_moves_the_controls(self):
        v = self.make()
        p = self.page(v)
        p.setProperty("orbSize", 140)
        p.setProperty("orbAdaptiveShade", False)
        self.app.processEvents()
        self.assertEqual(self.child(v, "orbSizeSlider").property("value"), 144)   # 140 snaps to 144
        self.assertEqual(self.child(v, "orbSizeLabel").property("text"), "144 px")
        self.assertFalse(self.child(v, "lookShade").property("checked"))
        self.assertEqual(self.calls(v), [])                                       # an echo never sends

    def test_window_and_app_list_the_page(self):
        qmldir = (UI / "qmldir").read_text()
        self.assertIn("LookPage 1.0 LookPage.qml", qmldir)
        self.assertIn('id: "look"', (UI / "SettingsWindow.qml").read_text())
        app = (ROOT / "shell" / "SettingsApp.qml").read_text()
        self.assertIn('source: "LookPage.qml"', app)
        for key in ("heroOrb", "alwaysShowBar", "orbSize", "orbAdaptiveShade"):
            self.assertIn(key, app)


if __name__ == "__main__":
    unittest.main()
