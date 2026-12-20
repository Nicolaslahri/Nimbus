"""Shared pieces for the Windows bloom tests: a mock `bridge`, and a Host that builds windows/bar.qml (the bloom stage in a
work-area-sized window) next to the shared QML and loads it offscreen. Nothing starts nimbusd, the voice process or a real window.

Run a test module on its own (never the whole suite):
    QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_win_bloom
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"          # never open a real window
os.environ.pop("QT_QPA_PLATFORMTHEME", None)
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QT_SCALE_FACTOR", "1")

from PySide6.QtCore import QEvent, QMetaObject, QObject, QPoint, Qt, QUrl, Property, Signal, Slot, Q_ARG   # noqa: E402
from PySide6.QtGui import QFocusEvent, QGuiApplication                                                           # noqa: E402
from PySide6.QtQuick import QQuickItem, QQuickView                                                  # noqa: E402
from PySide6.QtTest import QTest                                                                    # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WORK_W, WORK_H = 1280, 680       # the mock monitor's work area, logical px
_app = None
_mod = None


def app():
    global _app
    if _app is None:
        _app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    return _app


def bar():
    global _mod
    if _mod is None:
        spec = importlib.util.spec_from_file_location("nimbus_windows_bar_bloom", ROOT / "windows" / "bar.py")
        _mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_mod)
    return _mod


def spin(ms=50):
    end = time.time() + ms / 1000
    while time.time() < end:
        app().processEvents()
        QTest.qWait(5)


def plain(v):
    return v.toVariant() if hasattr(v, "toVariant") else v


class MockBridge(QObject):
    """What bar.qml needs of bar.py, with the bloom slots (screenInfo, orbHome, saveOrb, setKeys, pointer, setMask)."""
    client = Signal(str)
    voice = Signal(str)
    toggled = Signal()
    talkPressed = Signal()
    shown = Signal()
    screenChanged = Signal()

    def __init__(self, settings=None, dpr=1.0, home=(-1, -1), work=None):
        super().__init__()
        self.sent, self.masks, self.voice_sent, self.saved = [], [], [], None
        self.orbs, self.keys, self.raised = [], [], 0
        self.dpr, self.home, self.cursor = dpr, list(home), [-1, -1]
        self.work = work or (WORK_W, WORK_H)      # the work area, logical px
        self.settings = settings if settings is not None else {"v": 2, "mode": "dry-run", "driveConsent": True}

    avatarUrl = Property(str, lambda self: "", constant=True)
    voiceEnabled = Property(bool, lambda self: False, constant=True)    # no speech process: the orb rests instead of "starting"

    @Slot(str)
    def send(self, line):
        self.sent.append(json.loads(line))

    @Slot(str)
    def voiceSend(self, line):
        self.voice_sent.append(line)

    @Slot(result=str)
    def loadSettings(self):
        return json.dumps(self.settings)

    @Slot(str)
    def saveSettings(self, text):
        self.saved = json.loads(text)

    @Slot(str)
    def setMask(self, rects_json):
        self.masks.append(json.loads(rects_json))

    @Slot(result=str)
    def screenInfo(self):
        w, h = self.work
        return json.dumps({"screenW": w, "screenH": h, "workArea": [0, 0, w, h], "dpr": self.dpr, "x": 0, "y": 0})

    @Slot(result=str)
    def orbHome(self):
        return json.dumps(self.home)

    @Slot(float, float)
    def saveOrb(self, cx, cy):
        self.orbs.append((cx, cy))
        self.home = [cx, cy]

    @Slot(bool, bool)
    def setKeys(self, on, exclusive):
        self.keys.append((bool(on), bool(exclusive)))

    @Slot(result=str)
    def pointer(self):
        return json.dumps(self.cursor)

    @Slot()
    def resetPosition(self):
        self.home = [-1, -1]

    @Slot()
    def raiseWindow(self):
        self.raised += 1

    @Slot()
    def quit(self):
        pass

    def feed(self, ev, data=None, run=None):
        """One daemon line. run: the run id the daemon stamps on it (feedback.py), at the top and inside a dict payload."""
        o = {"ev": ev, "data": data}
        if run is not None:
            o["run"] = run
            if isinstance(data, dict):
                o["data"] = {**data, "run": run}
        self.client.emit(json.dumps(o))


class Host(unittest.TestCase):
    """bar.qml in a work-area-sized offscreen window, against MockBridge."""
    settings = None
    dpr = 1.0
    home = (-1, -1)
    work = None        # (w, h) logical px; default WORK_W x WORK_H

    @classmethod
    def setUpClass(cls):
        app()
        cls.tmp = Path(tempfile.mkdtemp(prefix="nimbus-bloom-win-"))
        cls.qml = bar().build_qml(cls.tmp / "qml")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def make_bridge(self):
        return MockBridge(self.settings, self.dpr, self.home, self.work)

    def setUp(self):
        self.bridge = self.make_bridge()
        self.view = QQuickView()
        self.view.rootContext().setContextProperty("bridge", self.bridge)
        self.view.setColor(Qt.transparent)
        self.view.setSource(QUrl.fromLocalFile(str(self.qml)))
        self.assertEqual([e.toString() for e in self.view.errors()], [])
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        self.view.resize(*(self.work or (WORK_W, WORK_H)))
        self.view.show()
        self.view.requestActivate()
        # the offscreen platform has no window manager to hand the window the keyboard: do it, or no item gets active focus
        QGuiApplication.sendEvent(self.view, QFocusEvent(QEvent.FocusIn, Qt.ActiveWindowFocusReason))
        self.root = self.view.rootObject()
        spin(200)
        self.bridge.sent.clear()

    def tearDown(self):
        self.view.close()
        self.view.deleteLater()
        spin(10)

    def prop(self, name):
        return plain(self.root.property(name))

    def call(self, name, *args):
        ok = QMetaObject.invokeMethod(self.root, name, Qt.DirectConnection, *[Q_ARG("QVariant", a) for a in args])
        self.assertTrue(ok, name)

    def js(self, code):
        """Run a JavaScript statement in the root's scope (a state to put the bar in, a value to read)."""
        from PySide6.QtQml import QQmlContext, QQmlExpression
        ctx = QQmlContext(self.view.rootContext())
        ctx.setContextProperty("root", self.root)
        self._ctx = ctx
        e = QQmlExpression(ctx, self.root, code)
        v = e.evaluate()
        if e.hasError():
            raise AssertionError(e.error().toString())
        return plain(v)

    def stage(self):
        return self.root.findChild(QQuickItem, "stage")

    def grab(self, path):
        spin(150)
        img = self.view.grabWindow()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        img.save(str(path))
        return img
