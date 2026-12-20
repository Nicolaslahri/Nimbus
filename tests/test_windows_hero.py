"""The Windows bar in the bloom look: windows/bar.qml hosts shell/bloom's BloomStage through windows/WinBloomHost.qml,
windows/bar.py gives it a see-through window over the monitor's work area and builds the click mask.

Everything renders offscreen (software Qt Quick) against a mock `bridge`; nothing starts nimbusd, the voice process or a
real window. Run: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_windows_hero
(This module also keeps the names other Windows tests import: Host, MockBridge, spin, plain, ROOT, bar.)
"""
import json
import sys as _sys; from pathlib import Path as _P; _sys.path.insert(0, str(_P(__file__).resolve().parent.parent))   # script mode (python tests/x.py) needs the repo root
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.win_bloom_harness import (Host, MockBridge, ROOT, WORK_H, WORK_W, app, bar, plain, spin,   # noqa: F401
                                     Q_ARG, QMetaObject, QObject, QPoint, QQuickItem, QTest, Qt)

REAL_STAGE = (ROOT / "shell" / "bloom" / "BloomState.qml").is_file()   # the shared builder's real stage has landed


# ------------------------------------------------------------------ bar.py: the mask

class MaskRegion(unittest.TestCase):
    def test_rectangles_union(self):
        r = bar().mask_region([[0, 0, 10, 10], [20, 0, 10, 10]])
        self.assertTrue(r.contains(QPoint(5, 5)))
        self.assertTrue(r.contains(QPoint(25, 5)))
        self.assertFalse(r.contains(QPoint(15, 5)))

    def test_ellipse_entry_is_round(self):
        r = bar().mask_region([[0, 0, 100, 100, "e"]])
        self.assertTrue(r.contains(QPoint(50, 50)))
        self.assertFalse(r.contains(QPoint(2, 2)))      # the corner of the box is click-through

    def test_orb_and_pill_together(self):
        r = bar().mask_region([[100, 100, 100, 100, "e"], [220, 120, 300, 60]])
        self.assertTrue(r.contains(QPoint(150, 150)))
        self.assertTrue(r.contains(QPoint(300, 150)))
        self.assertFalse(r.contains(QPoint(210, 150)))

    def test_junk_is_skipped_not_raised(self):
        r = bar().mask_region([[1, 2], "x", [0, 0, -5, 10], [0, 0, 10, 10]])
        self.assertTrue(r.contains(QPoint(3, 3)))

    def test_default_orb_rect_is_bottom_centre_96_up(self):
        m = bar()
        x, y, w, h, shape = m.orb_rect(1280, 680)
        self.assertEqual(shape, "e")
        self.assertAlmostEqual(x + w / 2, 640)
        self.assertAlmostEqual(y + h / 2, 680 - m.ORB_HOME_UP)


# ------------------------------------------------------------------ bar.py: the packaged QML

class Packaging(unittest.TestCase):
    def test_copy_list_names_files_that_exist_or_are_skipped(self):
        m = bar()
        self.assertIn("NimbusButton.qml", m.QML_FILES)
        self.assertNotIn("HeroOrb.qml", m.QML_FILES)      # the old orb and its card stack are gone
        self.assertNotIn("CardStack.qml", m.QML_FILES)
        self.assertNotIn("CommandBar.qml", m.QML_FILES)

    def test_build_ships_the_stage_the_host_and_the_font(self):
        tmp = Path(tempfile.mkdtemp(prefix="nimbus-bloom-pkg-"))
        try:
            qml = bar().build_qml(tmp / "qml")
            text = qml.read_text(encoding="utf-8")
            self.assertIn('import "arc"', text)
            self.assertIn('import "bloom"', text)
            self.assertNotIn('"../shell', text)
            self.assertIn('import "HeroLogic.js" as HL', text)
            for rel in ("WinBloomHost.qml", "bloom/BloomStage.qml", "bloom/BloomHost.qml", "bloom/BloomFont.qml",
                        "fonts/GoogleSansFlex.ttf", "arc/ArcView.qml"):
                self.assertTrue((tmp / "qml" / rel).exists(), rel)
            self.assertFalse((tmp / "qml" / "LiveStrip.qml").exists())
            self.assertFalse((tmp / "qml" / "bloom" / "LinuxHost.qml").exists())   # the Linux adapter: Windows has WinBloomHost
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_a_file_that_left_shell_bloom_does_not_linger(self):
        tmp = Path(tempfile.mkdtemp(prefix="nimbus-bloom-pkg-"))
        try:
            bar().build_qml(tmp / "qml")
            (tmp / "qml" / "bloom" / "Old.qml").write_text("// stale", encoding="utf-8")
            bar().build_qml(tmp / "qml")
            self.assertFalse((tmp / "qml" / "bloom" / "Old.qml").exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ bar.qml with the stage

class BloomHostTests(Host):
    def winhost(self):
        return self.root.findChild(QObject, "winHost")

    def hp(self, name):
        return plain(self.winhost().property(name))

    def test_the_stage_fills_the_work_area_window(self):
        st = self.stage()
        self.assertIsNotNone(st)
        self.assertEqual((st.width(), st.height()), (WORK_W, WORK_H))
        self.assertEqual((self.hp("screenW"), self.hp("screenH")), (WORK_W, WORK_H))

    def test_geometry_and_scaling_come_from_the_bridge(self):
        wa = self.winhost().property("workArea")
        self.assertEqual((wa.width(), wa.height()), (WORK_W, WORK_H))
        self.assertAlmostEqual(self.hp("dpr"), 1.0)

    def test_the_orb_starts_at_the_default_spot(self):
        c = self.stage().property("orbCenter")
        d = plain(self.stage().property("orbD"))
        self.assertAlmostEqual(c.x(), WORK_W / 2, delta=1)
        self.assertAlmostEqual(c.y(), WORK_H - 96 - d / 2, delta=1)

    def test_the_orb_diameter_follows_the_size_setting(self):
        self.assertEqual(plain(self.stage().property("orbD")), round(self.prop("orbSize") * 184 / 112))
        self.root.setProperty("orbSize", 160)
        spin(60)
        self.assertEqual(plain(self.stage().property("orbD")), round(160 * 184 / 112))

    def test_a_dropped_orb_is_saved_by_the_bridge(self):
        QMetaObject.invokeMethod(self.winhost(), "orbMoved", Qt.DirectConnection, Q_ARG("QVariant", 300), Q_ARG("QVariant", 200))
        self.assertEqual(self.bridge.orbs, [(300.0, 200.0)])

    def test_the_mask_is_what_the_stage_reports(self):
        spin(30)
        want = json.loads(plain(self.stage().property("hitRects")))
        self.assertTrue(want and want[0][-1] == "e")          # the orb, as an ellipse
        self.assertEqual(self.bridge.masks[-1], want)

    def test_the_keyboard_is_asked_for_only_while_wanted(self):
        self.winhost().setProperty("keyboardWanted", True)
        self.winhost().setProperty("keyboardExclusive", True)
        spin(30)
        self.assertEqual(self.bridge.keys[0], (True, False))
        self.assertEqual(self.bridge.keys[-1], (True, True))
        self.winhost().setProperty("keyboardExclusive", False)
        self.winhost().setProperty("keyboardWanted", False)
        spin(30)
        self.assertEqual(self.bridge.keys[-1], (False, False))

    def test_the_hotkey_opens_the_typing_pill_and_again_closes_it(self):
        self.call("toggle")
        spin(450)
        self.assertTrue(plain(self.stage().property("typing")))
        self.assertTrue(plain(self.bridge.keys[-1][0]))          # the window takes the keyboard while the pill is open
        self.call("toggle")
        spin(450)
        self.assertFalse(plain(self.stage().property("typing")))
        self.assertEqual(self.bridge.keys[-1], (False, False))

    def test_the_tray_settings_signal_opens_the_one_settings_window(self):
        QMetaObject.invokeMethod(self.winhost(), "openSettings", Qt.DirectConnection, Q_ARG("QVariant", "voice"))
        spin(60)
        self.assertTrue(self.prop("fullSettingsOpen"))
        self.assertEqual(self.prop("settingsStart"), "voice")

    def test_a_screen_change_is_read_again(self):
        self.bridge.dpr = 1.5
        self.bridge.home = [400, 300]
        self.bridge.screenChanged.emit()
        spin(60)
        self.assertAlmostEqual(self.hp("dpr"), 1.5)
        h = self.winhost().property("orbHome")
        self.assertEqual((h.x(), h.y()), (400.0, 300.0))

    def test_stop_goes_to_the_daemon(self):
        self.root.setProperty("busy", True)
        self.call("onStageIntent", "stop", {})
        self.assertIn({"cmd": "stop"}, self.bridge.sent)

    def test_the_old_look_is_gone(self):
        src = (ROOT / "windows" / "bar.qml").read_text(encoding="utf-8")
        for dead in ("HeroOrb", "CardStack", "CommandBar", "heroActive", "alwaysShowBar", "flyExpanded", "startMove"):
            self.assertNotIn(dead, src, dead)
        self.assertFalse((ROOT / "windows" / "LiveStrip.qml").exists())

    def test_settings_round_trip_keeps_the_orb_size_and_drops_the_old_look(self):
        self.root.setProperty("orbSize", 136)
        self.call("saveSettings")
        self.assertEqual(self.bridge.saved["orbSize"], 136)
        for gone in ("heroOrb", "alwaysShowBar", "orbAdaptiveShade"):
            self.assertNotIn(gone, self.bridge.saved)


class SettingsLoad(Host):
    settings = {"v": 2, "orbSize": 150, "heroOrb": False, "alwaysShowBar": True}

    def test_size_is_snapped_and_the_old_look_switches_are_ignored(self):
        self.assertEqual(self.prop("orbSize"), 152)


class SavedSpot(Host):
    home = (300, 220)

    def test_the_orb_is_where_it_was_left(self):
        c = self.stage().property("orbCenter")
        self.assertAlmostEqual(c.x(), 300, delta=1)
        self.assertAlmostEqual(c.y(), 220, delta=1)


class Scale125(Host):
    dpr = 1.25

    def test_dpr_reaches_the_stage(self):
        self.assertAlmostEqual(plain(self.winhost().property("dpr")), 1.25)

    def winhost(self):
        return self.root.findChild(QObject, "winHost")


class Scale150(Scale125):
    dpr = 1.5

    def test_dpr_reaches_the_stage(self):
        self.assertAlmostEqual(plain(self.winhost().property("dpr")), 1.5)


@unittest.skipUnless(REAL_STAGE, "the shared builder's BloomState has not landed")
class WithTheRealStage(Host):
    def test_cards_and_replies_reach_the_stage(self):
        self.bridge.feed("card", {"type": "calc", "d": {"result": "42"}, "title": "6 x 7"})
        spin(200)
        self.assertNotEqual(plain(self.stage().property("beatId")), "resting")

    def test_hit_rects_cover_the_orb_and_nothing_else_at_rest(self):
        spin(300)
        rects = self.bridge.masks[-1]
        self.assertEqual(len(rects), 1, rects)
        self.assertEqual(rects[0][4], "e")


if __name__ == "__main__":
    unittest.main()
