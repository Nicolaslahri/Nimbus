"""The big orb on the Windows host: windows/bar.qml mounts shell/HeroOrb.qml + CardStack.qml, windows/bar.py builds the mask.

Everything renders offscreen (software Qt Quick) against a mock `bridge`; nothing starts nimbusd, the voice process or a
real window. Run: QT_QPA_PLATFORM=offscreen python -m unittest tests.test_windows_hero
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
os.environ["QT_SCALE_FACTOR"] = "1"

from PySide6.QtCore import QEvent, QMetaObject, QObject, QPoint, QPointF, Qt, QUrl, Property, Signal, Slot, Q_ARG   # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QMouseEvent                                         # noqa: E402
from PySide6.QtQuick import QQuickItem, QQuickView                                                 # noqa: E402
from PySide6.QtTest import QTest                                                                   # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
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
        spec = importlib.util.spec_from_file_location("nimbus_windows_bar_hero", ROOT / "windows" / "bar.py")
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
    client = Signal(str)
    voice = Signal(str)
    toggled = Signal()
    talkPressed = Signal()
    shown = Signal()

    def __init__(self, settings=None):
        super().__init__()
        self.sent, self.masks, self.voice_sent, self.saved = [], [], [], None
        self.moves = 0
        self.settings = settings if settings is not None else {"v": 2, "mode": "dry-run", "driveConsent": True}

    avatarUrl = Property(str, lambda self: "", constant=True)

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

    @Slot()
    def startMove(self):
        self.moves += 1

    @Slot()
    def resetPosition(self):
        pass

    @Slot()
    def quit(self):
        pass

    def feed(self, ev, data=None):
        self.client.emit(json.dumps({"ev": ev, "data": data}))


# ------------------------------------------------------------------ bar.py: the mask and the wallpaper probe

class MaskRegion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app()

    def test_rectangles_union(self):
        reg = bar().mask_region([[0, 0, 100, 50], [200, 200, 40, 40]])
        self.assertTrue(reg.contains(QPoint(50, 25)))
        self.assertTrue(reg.contains(QPoint(220, 220)))
        self.assertFalse(reg.contains(QPoint(150, 100)))

    def test_ellipse_entry_is_round(self):
        reg = bar().mask_region([[100, 100, 100, 100, "e"]])
        self.assertTrue(reg.contains(QPoint(150, 150)))
        self.assertFalse(reg.contains(QPoint(101, 101)))      # the corner of the square is click-through
        self.assertFalse(reg.contains(QPoint(199, 101)))
        self.assertTrue(reg.contains(QPoint(150, 102)))

    def test_orb_and_card_together(self):
        reg = bar().mask_region([[328, 564, 103, 103, "e"], [60, 404, 640, 142]])
        self.assertTrue(reg.contains(QPoint(380, 615)))       # the orb
        self.assertTrue(reg.contains(QPoint(100, 450)))       # a card
        self.assertFalse(reg.contains(QPoint(100, 640)))      # empty window beside the orb: click-through

    def test_junk_is_skipped_not_raised(self):
        reg = bar().mask_region([[1, 2], "x", None, [0, 0, 0, 10], [0, 0, 10, -1], ["a", 0, 1, 1], [5, 5, 10, 10]])
        self.assertTrue(reg.contains(QPoint(8, 8)))
        self.assertEqual(bar().mask_region("nope").isEmpty(), True)

    def test_default_orb_rect_is_centred_in_the_window(self):
        m = bar()
        x, y, w, h, shape = m.orb_rect()
        self.assertEqual(shape, "e")
        self.assertAlmostEqual(x + w / 2, m.WIN_W / 2)
        self.assertAlmostEqual(y + h / 2, m.WIN_H - m.ORB_CY_FROM_BOTTOM)
        self.assertAlmostEqual(w, 112 * 0.92)


class WallpaperProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app()

    def test_fill_maps_the_screen_rectangle_into_the_image(self):
        m = bar()
        # a 2000x1000 wallpaper on a 1000x1000 screen is scaled by 1 and cropped 500 px each side
        x, y, w, h = m.fill_to_image(1000, 1000, 2000, 1000, 100, 200, 300, 300)
        self.assertEqual((round(x), round(y), round(w), round(h)), (600, 200, 300, 300))
        # a screen rectangle that hangs off the edge is clipped to the image
        x, y, w, h = m.fill_to_image(1000, 1000, 1000, 1000, -50, -50, 200, 200)
        self.assertEqual((x, y, round(w), round(h)), (0.0, 0.0, 150, 150))
        self.assertIsNone(m.fill_to_image(1000, 1000, 1000, 1000, 2000, 2000, 10, 10))
        self.assertIsNone(m.fill_to_image(0, 1000, 1000, 1000, 0, 0, 10, 10))

    def test_mean_luma(self):
        m = bar()
        for colour, lo, hi in (("#000000", 0, 0.01), ("#ffffff", 0.99, 1.0), ("#e9edf5", 0.9, 0.97), ("#0e0f1a", 0.0, 0.08)):
            img = QImage(8, 8, QImage.Format_RGB32)
            img.fill(QColor(colour))
            self.assertTrue(lo <= m.mean_luma(img) <= hi, colour)
        self.assertEqual(m.mean_luma(None), -1.0)
        self.assertEqual(m.mean_luma(QImage()), -1.0)

    def test_the_probe_is_off_outside_windows(self):
        if sys.platform == "win32":
            self.skipTest("Windows")
        b = bar().Bridge.__new__(bar().Bridge)
        self.assertEqual(bar().Bridge.orbLuma(b, 100, 100, 112), -1.0)


class Packaging(unittest.TestCase):
    def test_copy_list_has_the_orb_files(self):
        m = bar()
        for name in ("HeroOrb.qml", "CardStack.qml", "HeroLogic.js", "ResultCard.qml"):
            self.assertIn(name, m.QML_FILES)
            self.assertTrue((ROOT / "shell" / name).exists(), name)

    def test_build_rewrites_the_imports(self):
        tmp = Path(tempfile.mkdtemp(prefix="nimbus-hero-pkg-"))
        try:
            qml = bar().build_qml(tmp / "qml")
            text = qml.read_text(encoding="utf-8")
            self.assertIn('import "arc"', text)
            self.assertIn('import "HeroLogic.js" as HL', text)
            self.assertNotIn('"../shell', text)
            self.assertTrue((tmp / "qml" / "HeroOrb.qml").exists())
            self.assertTrue((tmp / "qml" / "arc" / "ArcView.qml").exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ bar.qml with the orb

class Host(unittest.TestCase):
    settings = None   # None: the defaults (orb only)

    @classmethod
    def setUpClass(cls):
        app()
        cls.tmp = Path(tempfile.mkdtemp(prefix="nimbus-hero-win-"))
        cls.qml = bar().build_qml(cls.tmp / "qml")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.bridge = MockBridge(self.settings)
        self.view = QQuickView()
        self.view.rootContext().setContextProperty("bridge", self.bridge)
        self.view.setColor(Qt.transparent)
        self.view.setSource(QUrl.fromLocalFile(str(self.qml)))
        self.assertEqual([e.toString() for e in self.view.errors()], [])
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        self.view.resize(760, 700)
        self.view.show()
        self.root = self.view.rootObject()
        spin(120)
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

    def orb(self):
        return self.root.findChild(QQuickItem, "heroView").parentItem().parentItem()   # HeroOrb > body > ArcView

    def centre(self):
        return QPoint(380, 700 - self.prop("orbInset"))

    def last_mask(self, wait=250):
        spin(wait)
        return self.bridge.masks[-1]


class OrbOnly(Host):
    def test_short_results_use_only_the_dial_and_copy_exact_values(self):
        for data, value in [
            ({"type":"calc", "expr":"2 + 2", "result":"4"}, "4"),
            ({"type":"convert", "from":"1 USD", "to":"84.20 INR"}, "84.20 INR"),
            ({"type":"convert", "from":"20 mi", "to":"32.19 km"}, "32.19 km"),
        ]:
            self.bridge.feed("say", value)
            self.bridge.feed("card", data)
            self.bridge.feed("exit", {"ok":True})
            self.assertEqual(len(self.last_mask(350)), 1)
            self.assertFalse(self.prop("expanded"))
            face = self.root.findChild(QQuickItem, "heroResult")
            self.assertEqual(face.property("value"), value)
            self.assertTrue(face.isVisible())
            QTest.mouseClick(self.view, Qt.LeftButton, Qt.NoModifier, self.centre()+QPoint(0,21))
            spin(30)
            self.assertFalse(self.prop("expanded"))
            self.assertEqual(self.bridge.sent[-1], {"cmd":"card", "what":"copy", "arg":value})

    def test_media_dial_controls_and_quiet_refresh(self):
        data = {"type":"media", "title":"Afterglow", "artist":"Nova", "pos":42, "len":200, "playing":True}
        self.bridge.feed("card", data)
        self.assertEqual(len(self.last_mask(350)), 1)
        for offset, action in [(-24,"previous"),(0,"toggle"),(24,"next")]:
            QTest.mouseClick(self.view, Qt.LeftButton, Qt.NoModifier, self.centre()+QPoint(offset,21))
            spin(30)
            self.assertEqual(self.bridge.sent[-1], {"cmd":"card", "what":"media", "arg":action})
        self.bridge.feed("card", dict(data, quiet=True, playing=False))
        spin(30)
        self.assertFalse(self.root.findChild(QQuickItem,"heroResult").property("playing"))
        self.assertFalse(self.prop("expanded"))
        self.bridge.feed("card", {"type":"cancelled","id":"media"})
        self.bridge.feed("card", dict(data, quiet=True))
        self.assertIsNone(self.prop("card"))

    def test_large_results_keep_every_digit_in_detail_and_copy(self):
        for data, preview in [
            ({"type":"calc", "expr":"123456 × 9876", "result":"1,219,251,456"}, "1,219,251,456"),
            ({"type":"calc", "expr":"12345678901234567890 + 1", "result":"12345678901234567891"}, "≈1.23e19"),
            ({"type":"convert","from":"1,000,000 USD","to":"84,200,000.00 INR"}, "84,200,000.00"),
            ({"type":"convert","from":"1,000,000,000 USD","to":"84,200,000,000.00 INR"}, "8.42e10"),
        ]:
            self.bridge.feed("card",data)
            self.assertEqual(len(self.last_mask(350)), 2)
            face = self.root.findChild(QQuickItem,"heroResult")
            self.assertEqual(face.property("shownValue"), preview)
            exact = data.get("result", data.get("to"))
            QTest.mouseClick(self.view, Qt.LeftButton, Qt.NoModifier, self.centre()+QPoint(0,21))
            spin(30)
            self.assertEqual(self.bridge.sent[-1], {"cmd":"card", "what":"copy", "arg":exact})

    def test_dial_falls_back_for_long_values_and_yields_to_input(self):
        self.bridge.feed("card", {"type":"convert","from":"1000000 USD","to":"84,200,000.00 INR"})
        self.assertEqual(len(self.last_mask(350)), 2)
        self.root.setProperty("listening", True)
        spin(300)
        self.assertFalse(self.root.findChild(QQuickItem,"heroResult").isVisible())
        self.assertTrue(self.root.findChild(QQuickItem,"heroView").isVisible())

    def test_starts_as_one_orb_with_no_bar(self):
        self.assertTrue(self.prop("heroActive"))
        self.assertTrue(self.prop("heroCollapsed"))
        self.assertFalse(self.prop("expanded"))
        self.assertEqual(self.prop("orbSize"), 112)
        self.assertEqual(self.prop("orbInset"), 84)
        self.assertFalse(self.root.findChild(QQuickItem, "composer").isVisible())

    def test_mask_is_the_orb_ellipse_only(self):
        m = self.last_mask()
        self.assertEqual(len(m), 1)
        x, y, w, h, shape = m[0]
        self.assertEqual(shape, "e")
        self.assertAlmostEqual(x + w / 2, 380, delta=1)
        self.assertAlmostEqual(y + h / 2, 616, delta=1)
        self.assertAlmostEqual(w, 112 * 0.92, delta=1)

    def test_orb_is_centred_at_its_home(self):
        o = self.orb()
        c = o.mapToItem(self.root, o.width() / 2, o.height() / 2) if hasattr(o, "mapToItem") else None
        self.assertIsNotNone(c)
        self.assertAlmostEqual(c.x(), 380, delta=1)
        self.assertAlmostEqual(c.y(), 616, delta=1)

    def test_click_opens_the_bar_and_the_mask_follows(self):
        QTest.mouseClick(self.view, Qt.LeftButton, Qt.NoModifier, self.centre())
        spin(450)
        self.assertTrue(self.prop("expanded"))
        self.assertFalse(self.prop("heroCollapsed"))
        m = self.last_mask(150)
        self.assertTrue(any(len(r) == 4 and r[2] >= 600 for r in m))            # the bar
        orbs = [r for r in m if len(r) == 5]
        self.assertEqual(len(orbs), 1)                                          # the orb, now in the avatar slot
        self.assertLess(orbs[0][0], 150)

    def test_esc_folds_an_idle_bar(self):
        self.call("toggle")
        spin(100)
        self.assertTrue(self.prop("expanded"))
        self.call("pressEsc")
        self.assertFalse(self.prop("expanded"))

    def test_hotkey_style_toggle(self):
        self.bridge.toggled.emit()
        spin(50)
        self.assertTrue(self.prop("expanded"))
        self.bridge.toggled.emit()
        spin(50)
        self.assertFalse(self.prop("expanded"))

    def test_voice_request_runs_from_the_orb_without_opening_the_bar(self):
        self.root.setProperty("voiceReady", True)
        self.bridge.talkPressed.emit()
        spin(50)
        self.assertFalse(self.prop("expanded"))
        self.assertEqual(self.bridge.voice_sent, ["start"])
        self.bridge.feed("heard", {"how": "wake"})
        spin(30)
        self.assertFalse(self.prop("expanded"))

    def test_cards_show_beside_the_orb_without_opening_the_bar(self):
        self.bridge.feed("card", {"type": "timer", "title": "Pasta", "remaining": 300, "total": 600, "label": "Pasta"})
        spin(300)
        self.assertFalse(self.prop("expanded"))
        m = self.last_mask(200)
        self.assertEqual(len(m), 2)
        card = [r for r in m if len(r) == 4][0]
        self.assertLess(card[1] + card[3], 616 - 56)                            # above the orb, not over it
        self.bridge.feed("confirm", {"id": "c1", "summary": "Delete 3 files?", "countdown_s": 60})
        spin(200)
        self.assertFalse(self.prop("expanded"))
        self.assertIsNotNone(self.prop("confirm"))

    def test_review_pause_stays_collapsed_and_is_clickable(self):
        self.bridge.feed("review", {"id": "r1", "category": "email", "label": "Sending", "short": "Send now",
                                    "seconds": 5, "t0_ms": int(time.time() * 1000), "kind": "keyboard"})
        spin(300)
        self.assertFalse(self.prop("expanded"))
        pill = self.root.findChild(QQuickItem, "reviewPill")
        self.assertTrue(pill.isVisible())
        self.assertEqual(len([r for r in self.last_mask(200) if len(r) == 4]), 1)

    def test_a_reply_opens_the_bar_so_it_can_be_read(self):
        self.root.setProperty("busy", True)
        self.bridge.feed("say", "It is 21 degrees in Pune.")
        self.bridge.feed("exit", {"ok": True, "ms": 1200})
        spin(100)
        self.assertTrue(self.prop("expanded"))

    def test_a_silent_task_leaves_the_orb_alone(self):
        self.root.setProperty("busy", True)
        self.bridge.feed("exit", {"ok": True, "outcome": "done", "verified": True, "ms": 1200})
        spin(100)
        self.assertFalse(self.prop("expanded"))
        self.assertEqual(self.prop("status").split(" ")[0], "Done")

    def test_fold_comes_4_s_after_a_task_when_nothing_holds_it(self):
        self.call("toggle")
        self.root.setProperty("busy", True)
        self.root.setProperty("busy", False)
        spin(60)
        fold = self.root.findChild(QObject, "foldTimer")
        self.assertEqual(fold.property("interval"), 4000)
        self.assertTrue(self.prop("taskEnded"))
        self.assertTrue(self.prop("expanded"))
        self.assertTrue(fold.property("running"))

    def test_stop_goes_to_the_daemon(self):
        self.root.setProperty("busy", True)
        self.call("stop")
        self.assertEqual(self.bridge.sent, [{"cmd": "stop"}])

    def test_dragging_the_orb_moves_the_window(self):
        c = self.centre()
        QTest.mousePress(self.view, Qt.LeftButton, Qt.NoModifier, c)
        for d in (QPoint(20, 6), QPoint(40, 12)):   # QTest.mouseMove drops the pressed button, so send real move events
            QGuiApplication.sendEvent(self.view, QMouseEvent(QEvent.MouseMove, QPointF(c + d), QPointF(self.view.mapToGlobal(c + d)),
                                                             Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
            spin(20)
        QTest.mouseRelease(self.view, Qt.LeftButton, Qt.NoModifier, c + QPoint(40, 12))
        spin(30)
        self.assertEqual(self.bridge.moves, 1)
        self.assertFalse(self.prop("expanded"))     # a drag is not a click

    def test_a_click_in_the_bloom_but_outside_the_orb_is_not_a_click(self):
        QTest.mouseClick(self.view, Qt.LeftButton, Qt.NoModifier, self.centre() + QPoint(54, 54))  # the disc's corner
        spin(80)
        self.assertFalse(self.prop("expanded"))

    def test_look_settings_round_trip(self):
        self.root.setProperty("orbSize", 128)
        self.call("saveSettings")
        s = self.bridge.saved
        self.assertEqual((s["heroOrb"], s["alwaysShowBar"], s["orbSize"], s["orbAdaptiveShade"]), (True, False, 128, True))
        self.assertEqual(self.prop("orbInset"), 92)

    def test_shade_follows_the_wallpaper_luminance(self):
        self.assertAlmostEqual(self.prop("orbShade"), 0.40)                     # nothing sampled yet
        self.root.setProperty("orbLuma", 0.95)
        self.assertGreaterEqual(self.prop("orbShade"), 0.49)
        self.root.setProperty("orbLuma", 0.02)
        self.assertLessEqual(self.prop("orbShade"), 0.31)
        self.root.setProperty("orbAdaptiveShade", False)
        self.assertAlmostEqual(self.prop("orbShade"), 0.40)


class SettingsLoad(Host):
    settings = {"v": 2, "mode": "dry-run", "driveConsent": True, "orbSize": 200, "orbAdaptiveShade": False}

    def test_size_is_snapped_and_shade_off_is_kept(self):
        self.assertEqual(self.prop("orbSize"), 160)
        self.assertFalse(self.prop("orbAdaptiveShade"))
        self.assertEqual(self.prop("orbInset"), 108)


class OldLook(Host):
    settings = {"v": 2, "mode": "dry-run", "driveConsent": True, "alwaysShowBar": True}

    def test_no_hero_orb_the_small_orb_and_rectangles_only(self):
        self.assertFalse(self.prop("heroActive"))
        self.assertFalse(self.orb().isVisible())
        m = self.last_mask()
        self.assertTrue(m and all(len(r) == 4 for r in m))
        self.bridge.feed("card", {"type": "timer", "title": "x", "remaining": 3, "total": 6, "label": "x"})
        spin(100)
        self.assertTrue(self.prop("expanded"))              # the old rule: a card opens the bar

    def test_hero_off_is_the_same(self):
        self.root.setProperty("alwaysShowBar", False)
        self.root.setProperty("heroOrb", False)
        self.assertFalse(self.prop("heroActive"))


if __name__ == "__main__":
    unittest.main()
