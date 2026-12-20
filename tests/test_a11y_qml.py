"""Renders the Windows bar's QML (which reuses shell/*.qml) offscreen with large text and high contrast."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
ROOT = Path(__file__).resolve().parent.parent
try:
    from PySide6.QtCore import Qt, QObject, QUrl, Signal, Slot, Property, QCoreApplication, QTimer, QEventLoop
    from PySide6.QtQuick import QQuickView
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:  # the Windows bar's dependency; the rest of the tests do not need it
    HAVE_QT = False

OUT = os.environ.get("NIMBUS_A11Y_SHOTS")  # a folder to keep the renders in, for looking at them


if HAVE_QT:
    class StubBridge(QObject):
        client = Signal(str)
        voice = Signal(str)
        toggled = Signal()
        talkPressed = Signal()
        shown = Signal()
        relaunch = Signal()

        def __init__(self):
            super().__init__()
            self.sent = []

        avatarUrl = Property(str, lambda self: "", constant=True)

        @Slot(str)
        def send(self, line): self.sent.append(json.loads(line))

        @Slot(str)
        def voiceSend(self, line): pass

        @Slot(result=str)
        def loadSettings(self): return "{}"

        @Slot(str)
        def saveSettings(self, text): pass

        @Slot(str)
        def setMask(self, rects): pass

        @Slot()
        def startMove(self): pass

        @Slot()
        def resetPosition(self): pass

        @Slot()
        def quit(self): pass


def spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])
        spec = importlib.util.spec_from_file_location("nimbus_win_bar", ROOT / "windows" / "bar.py")
        cls.bar = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.bar)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.qml = cls.bar.build_qml(Path(cls.tmp.name) / "qml")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def open(self, a11y_event=None):
        view = QQuickView()
        view.setColor(Qt.transparent)
        view.setResizeMode(QQuickView.SizeRootObjectToView)
        bridge = StubBridge()
        view.rootContext().setContextProperty("bridge", bridge)
        view.resize(self.bar.WIN_W, 900)
        view.setSource(QUrl.fromLocalFile(str(self.qml)))
        self.assertEqual([e.toString() for e in view.errors()], [])
        view.show()
        spin(150)
        if a11y_event:
            bridge.client.emit(json.dumps({"ev": "a11y", "data": a11y_event}))
        bridge.toggled.emit()
        bridge.client.emit(json.dumps({"ev": "card", "data": {
            "type": "info", "icon": "schedule", "title": "3:40 PM", "text": "Friday, 19 December"}}))
        bridge.client.emit(json.dumps({"ev": "say", "data": "It's 3:40 PM"}))
        spin(700)
        return view, bridge

    def shot(self, view, name):
        img = view.grabWindow()
        if OUT:
            os.makedirs(OUT, exist_ok=True)
            img.save(os.path.join(OUT, name))
        return img

    def test_a11y_event_sets_scale_and_contrast(self):
        view, _ = self.open({"text_scale": 1.5, "high_contrast": True})
        root = view.rootObject()
        self.assertAlmostEqual(root.property("fs"), 1.5)
        self.assertTrue(root.property("hc"))
        self.assertEqual(root.property("ink").name(), "#ffffff")
        self.assertEqual(root.property("glassHi").name(), "#000000")
        view.close()

    def test_defaults_without_event(self):
        view, _ = self.open()
        root = view.rootObject()
        self.assertEqual(root.property("fs"), 1.0)
        self.assertFalse(root.property("hc"))
        view.close()

    def test_large_text_changes_layout_height_but_renders(self):
        small, _ = self.open()
        normal = self.shot(small, "normal.png")
        small.close()
        big, _ = self.open({"text_scale": 2.0, "high_contrast": False})
        large = self.shot(big, "large.png")
        self.assertFalse(large.isNull())
        # the bar's panel is taller, so more of the window is painted
        def painted(img):
            return sum(1 for y in range(0, img.height(), 4) for x in range(0, img.width(), 8)
                       if img.pixelColor(x, y).alpha() > 0)
        self.assertGreater(painted(large), painted(normal))
        big.close()

    def test_high_contrast_is_pure_black_behind_text(self):
        view, _ = self.open({"text_scale": 1.25, "high_contrast": True})
        img = self.shot(view, "contrast.png")
        # no navy glass left: every opaque pixel in the panel is black, white or a bright accent (nothing mid-dark blue)
        navy = 0
        for y in range(0, img.height(), 3):
            for x in range(0, img.width(), 3):
                c = img.pixelColor(x, y)
                if 60 <= x <= 135 and img.height() - 150 <= y <= img.height() - 60: continue  # the hero orb's own art, in the bar's avatar slot (shared with Linux)
                if c.alpha() == 255 and 0x14 < c.blue() < 0x60 and c.blue() > c.red() + 8 and c.value() < 100 and c.green() < c.blue() - 8 and c.name() != "#121929":  # green<blue = navy; the bar's Drive pill is a teal accent tint (g~b), deliberate  # #121929 is the icon on the bright mic button
                    navy += 1
        self.assertLess(navy, 40)  # antialiasing only; the navy glass would be thousands
        view.close()

    def test_keyboard_shortcuts_reach_the_daemon(self):
        from PySide6.QtTest import QTest
        view, bridge = self.open()
        ops = []
        for _ in range(5):  # an offscreen window takes a moment to count as the active one
            view.requestActivate()
            spin(250)
            QTest.keyClick(view, Qt.Key_H, Qt.ControlModifier | Qt.ShiftModifier)
            QTest.keyClick(view, Qt.Key_Equal, Qt.ControlModifier)
            spin(150)
            ops = [m.get("op") for m in bridge.sent if m.get("cmd") == "a11y"]
            if "contrast" in ops and "text_step" in ops:
                break
        self.assertIn("contrast", ops)
        self.assertIn("text_step", ops)
        view.close()


if __name__ == "__main__":
    unittest.main()
