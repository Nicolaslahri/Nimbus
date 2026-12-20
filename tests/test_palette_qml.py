"""Offscreen check of the palette UI in the Windows bar (the same QML files the Linux bar uses): feed it results
from a mock daemon, press keys, and look at what the bar sent. Skipped when PySide6 is missing."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
try:
    from PySide6.QtCore import QObject, Qt, QUrl, Signal, Slot, Property, QEvent
    from PySide6.QtGui import QGuiApplication, QKeyEvent
    from PySide6.QtQuick import QQuickView
    HAVE = True
except ImportError:
    HAVE = False

ITEMS = [
    {"id": "cmd:take a screenshot", "kind": "command", "title": "Screenshot", "sub": "take a screenshot", "icon": "screenshot_monitor",
     "text": "take a screenshot", "label": "Command"},
    {"id": "app:firefox", "kind": "app", "title": "Firefox", "sub": "Open app", "icon": "apps", "text": "", "label": "App"},
    {"id": "cmd:set a timer for ", "kind": "fill", "title": "Set a timer…", "sub": "set a timer for", "icon": "timer",
     "text": "set a timer for ", "label": "Command"},
    {"id": "ask:x", "kind": "ask", "title": "Ask Nimbus", "sub": "x", "icon": "auto_awesome", "text": "x", "label": "Ask"},
]


if HAVE:
    class Bridge(QObject):
        client = Signal(str)
        voice = Signal(str)
        toggled = Signal()
        talkPressed = Signal()
        shown = Signal()

        def __init__(self):
            super().__init__()
            self.sent, self.masks = [], []

        @Slot(str)
        def send(self, line): self.sent.append(json.loads(line))

        @Slot(str)
        def voiceSend(self, line): pass

        @Slot(result=str)
        def loadSettings(self): return json.dumps({"driveConsent": True, "mode": "drive"})

        @Slot(str)
        def saveSettings(self, t): pass

        @Slot(str)
        def setMask(self, t): self.masks.append(t)

        @Slot()
        def startMove(self): pass

        @Slot()
        def resetPosition(self): pass

        @Slot()
        def quit(self): pass

        @Property(str, constant=True)
        def avatarUrl(self): return ""


@unittest.skipUnless(HAVE, "PySide6 not installed")
class PaletteQml(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "windows"))
        import bar
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.tmp = tempfile.TemporaryDirectory()
        qml = bar.build_qml(Path(cls.tmp.name))
        cls.view = QQuickView()
        cls.bridge = Bridge()
        cls.view.rootContext().setContextProperty("bridge", cls.bridge)
        cls.view.setResizeMode(QQuickView.SizeRootObjectToView)
        cls.view.resize(760, 700)
        cls.view.setSource(QUrl.fromLocalFile(str(qml)))
        errs = [e.toString() for e in cls.view.errors()]
        assert not errs, errs
        cls.view.show()
        cls.root = cls.view.rootObject()
        cls.root.setProperty("expanded", True)
        cls.pump()

    @classmethod
    def tearDownClass(cls):
        cls.view.destroy()
        cls.tmp.cleanup()

    @classmethod
    def pump(cls, n=6):
        for _ in range(n):
            cls.app.processEvents()

    def setUp(self):
        self.root.setProperty("busy", False)          # an earlier test may have started a task
        self.root.setProperty("status", "")
        self.root.property("input").setProperty("text", "")
        self.pal().setProperty("open", False)
        self.pump(10)

    def key(self, key, mods=Qt.NoModifier, text=""):
        for t in (QEvent.KeyPress, QEvent.KeyRelease):
            self.app.sendEvent(self.view, QKeyEvent(t, key, mods, text))
        self.pump()

    def pal(self):
        return self.root.property("quickPalette")

    def last(self, cmd):
        return [m for m in self.bridge.sent if m.get("cmd") == cmd][-1]

    def results(self, items=ITEMS):
        self.bridge.client.emit(json.dumps({"ev": "palette", "data": {"seq": self.pal().property("seq"), "items": items}}))
        self.pump()

    def test_flow(self):
        pal = self.pal()
        self.root.property("input").forceActiveFocus()
        self.pump()
        self.key(Qt.Key_K, Qt.ControlModifier, "\x0b")
        self.assertTrue(pal.property("open"))
        self.assertEqual(self.last("palette")["q"], "")
        self.results()
        self.assertEqual(pal.property("index"), 0)
        self.key(Qt.Key_Down)
        self.key(Qt.Key_Down)
        self.assertEqual(pal.property("index"), 2)
        self.key(Qt.Key_Up)
        self.assertEqual(pal.property("index"), 1)
        self.key(Qt.Key_Tab)
        self.key(Qt.Key_Tab)
        self.key(Qt.Key_Tab)
        self.assertEqual(pal.property("index"), 0)  # wraps around
        # Enter runs the highlighted command through the normal send path
        self.bridge.sent.clear()
        self.key(Qt.Key_Return)
        self.assertFalse(pal.property("open"))
        run = self.last("palette_run")
        self.assertEqual(run["id"], "cmd:take a screenshot")
        self.assertEqual(self.last("run")["text"], "take a screenshot")

    def test_stale_results_ignored(self):
        pal = self.pal()
        self.root.property("input").forceActiveFocus()
        self.key(Qt.Key_K, Qt.ControlModifier, "\x0b")
        seq = pal.property("seq")
        self.bridge.client.emit(json.dumps({"ev": "palette", "data": {"seq": seq - 1, "items": ITEMS}}))
        self.pump()
        self.assertFalse(pal.property("hasItems"))
        self.key(Qt.Key_Escape)
        self.assertFalse(pal.property("open"))

    def test_app_and_fill(self):
        pal = self.pal()
        field = self.root.property("input")
        field.forceActiveFocus()
        self.key(Qt.Key_K, Qt.ControlModifier, "\x0b")
        self.results()
        self.bridge.sent.clear()
        pal.setProperty("index", 1)
        self.key(Qt.Key_Return)
        self.assertEqual(self.last("palette_run")["id"], "app:firefox")
        self.assertFalse([m for m in self.bridge.sent if m.get("cmd") == "run"])  # the daemon opens apps itself
        self.key(Qt.Key_K, Qt.ControlModifier, "\x0b")
        self.results()
        pal.setProperty("index", 2)
        self.key(Qt.Key_Return)
        self.assertEqual(field.property("text"), "set a timer for ")
        self.assertFalse(pal.property("open"))
        field.setProperty("text", "")

    def test_mask_covers_palette_and_render(self):
        self.root.property("input").forceActiveFocus()
        self.key(Qt.Key_K, Qt.ControlModifier, "\x0b")
        self.results()
        self.bridge.masks.clear()
        import time
        end = time.time() + 4
        rects = []
        while time.time() < end and not any(r[3] >= 200 for r in rects):
            self.pump(); time.sleep(0.05)
            if self.bridge.masks:
                rects = json.loads(self.bridge.masks[-1])
        self.assertTrue(any(r[3] >= 200 for r in rects), rects)  # the palette (4 rows) is inside the click area
        img = self.view.grabWindow()
        self.assertFalse(img.isNull())
        out = os.environ.get("NIMBUS_PALETTE_SHOT")
        if out:
            img.save(out)
        self.key(Qt.Key_Escape)


if __name__ == "__main__":
    unittest.main()
