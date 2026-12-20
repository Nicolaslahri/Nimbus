"""End-to-end checks of the orb-only look in the real shell/shell.qml (offscreen, Quickshell stubbed, see shell_harness.py):
python3 tests/morph/test_shell_morph.py   (also collected by pytest/unittest discovery)."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    import PySide6.QtQuick  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False
if HAVE:
    import shell_harness as H

ORB = (960.0, 980.0)       # default hero spot on the stub 1920x1080 screen
WIN = (580.0, 364.0)       # window origin there: bottom margin 16, 700 high


def inside(rect, x, y):
    return rect["x"] <= x <= rect["x"] + rect["w"] and rect["y"] <= y <= rect["y"] + rect["h"]


@unittest.skipUnless(HAVE, "PySide6 not installed")
class ShellMorph(unittest.TestCase):
    def setUp(self):
        self.h = H.Harness()
        self.h.pump(300)

    def tearDown(self):
        self.h.close()

    def bar_visible(self):
        return bool(self.h.run("root.barShown"))

    # ---- idle
    def test_boots_as_the_orb_alone(self):
        h = self.h
        self.assertTrue(h.run("root.heroOn"))
        self.assertTrue(h.run("root.heroCollapsed"))
        self.assertFalse(self.bar_visible())
        self.assertEqual(h.q("barWin", "[o.x, o.y, o.width, o.height]"), [WIN[0], WIN[1], 760.0, 700.0])
        self.assertEqual(h.orb_centre(), ORB)
        self.assertTrue(h.hits(*ORB))
        self.assertFalse(h.hits(ORB[0] + 70, ORB[1]), "the glow is not clickable")
        self.assertFalse(h.hits(ORB[0], ORB[1] - 200))
        rects = h.mask_rects()
        self.assertEqual(len(rects), 1)
        self.assertTrue(rects[0]["ellipse"])

    def test_orb_sits_84_from_the_bar_side_edge(self):
        h = self.h
        self.assertEqual(h.run("root.heroInset"), 84)
        # orb centre y = window bottom - 84
        self.assertEqual(ORB[1], WIN[1] + 700 - 84)
        h.set("orbCY", 120.0)
        h.pump(150)
        self.assertTrue(h.q("barWin", "o.isTop"))
        self.assertEqual(h.orb_centre()[1], 120.0)

    def test_big_orb_gets_more_inset(self):
        self.h.set("orbSize", 160)
        self.h.pump(100)
        self.assertEqual(self.h.run("root.heroInset"), 108)
        self.assertEqual(self.h.orb_centre()[1], self.h.q("barWin", "o.y + o.height") - 108)

    # ---- expand and collapse
    def test_click_opens_the_bar_and_the_orb_keeps_its_place(self):
        h = self.h
        home = h.orb_centre()
        h.run("root.toggle()")
        self.assertTrue(h.run("root.expanded"))
        self.assertTrue(h.run("root.flyExpanded"))
        self.assertTrue(self.bar_visible())
        h.pump(700)
        # the orb neither moves nor shrinks: the bar grows out of it, on the side the cards stack
        cx, cy = h.orb_centre()
        self.assertAlmostEqual(cx, home[0], delta=1.0)
        self.assertAlmostEqual(cy, home[1], delta=1.0)
        self.assertAlmostEqual(h.q("heroOrb", "o.hit.width"), 112 * 0.92, delta=1.0)
        bars = [r for r in h.q("barWin", "o.mask.rects()") if r["w"] >= 640]
        self.assertTrue(bars)
        self.assertLessEqual(bars[0]["y"] + bars[0]["h"], cy - 112 / 2)   # wholly above the orb
        # mask: the bar is clickable, a far corner of the window is not
        bar = h.q("barWin", "o.mask.rects()")
        self.assertTrue(any(r["w"] >= 640 for r in bar))
        self.assertFalse(h.hits(WIN[0] + 5, WIN[1] + 5))

    def test_collapse_keeps_the_mask_until_the_flight_is_nearly_done(self):
        h = self.h
        h.run("root.toggle()"); h.pump(700)
        h.set("expanded", False)
        self.assertTrue(h.run("root.barClosing"))
        self.assertTrue(h.run("root.flyExpanded"), "the orb leaves 80 ms after the bar starts to fade")
        h.pump(120)
        self.assertFalse(h.run("root.flyExpanded"))
        h.pump(120)
        self.assertTrue(self.bar_visible(), "bar still in the mask at ~240 ms")
        self.assertTrue(any(r["w"] >= 640 for r in h.mask_rects()))
        h.pump(450)
        self.assertFalse(self.bar_visible())
        self.assertEqual(len(h.mask_rects()), 1)
        cx, cy = h.orb_centre()
        self.assertAlmostEqual(cx, ORB[0], delta=1.0)
        self.assertAlmostEqual(cy, ORB[1], delta=1.0)

    def test_reopen_while_folding_brings_the_bar_back(self):
        h = self.h
        h.run("root.toggle()"); h.pump(600)
        h.set("expanded", False); h.pump(100)
        h.set("expanded", True); h.pump(800)
        self.assertTrue(h.run("root.flyExpanded"))
        self.assertFalse(h.run("root.barClosing"))
        self.assertTrue(any(r["w"] >= 640 for r in h.mask_rects()))

    # ---- things that used to open the bar leave it closed
    def test_cards_and_voice_do_not_open_the_bar(self):
        h = self.h
        h.event("card", {"type": "answer", "title": "Weather", "text": "Sunny"})
        h.pump(300)
        self.assertFalse(h.run("root.expanded"))
        self.assertTrue(h.run("root.card !== null"))
        # the card is clickable and sits above the orb (window bottom-anchored: cards stack upward)
        rects = h.mask_rects()
        card = [r for r in rects if not r["ellipse"]]
        self.assertTrue(card, "a visible card is part of the mask")
        self.assertTrue(all(r["y"] + r["h"] < ORB[1] for r in card), "the card is above the orb")
        h.event("heard", {"how": "wake"})
        self.assertFalse(h.run("root.expanded"))
        h.event("confirm", {"id": "c1", "summary": "Send it?", "countdown_s": 30})
        self.assertFalse(h.run("root.expanded"))
        self.assertEqual(h.q("barWin", "o.kbFocus"), 1, "a confirm card takes the keyboard")

    def test_review_pause_shows_the_countdown_on_the_orb(self):
        h = self.h
        h.exec("root.driveConsent = true"); h.q("client", "(o.running = true)")
        h.exec("root.send('send it')")
        h.pump(200)
        h.event("review", {"id": "r1", "category": "send", "label": "Send the email", "short": "Send", "seconds": 5, "kind": "keyboard"})
        h.pump(300)
        self.assertEqual(h.run("root.arcCtl.scene"), "countdown")
        self.assertFalse(h.run("root.expanded"), "the pause leaves the bar closed")
        total = h.run("root.arcCtl.extra.cdTotal")
        left = h.run("root.arcCtl.extra.cdLeft")
        self.assertEqual(total, 5)
        self.assertTrue(0 < left <= 5, left)
        h.event("review_end", {"id": "r1", "outcome": "sent"})
        h.pump(200)
        self.assertNotEqual(h.run("root.arcCtl.scene"), "countdown")

    def test_always_show_bar_is_the_old_look(self):
        h = self.h
        h.set("alwaysShowBar", True)
        h.pump(300)
        self.assertFalse(h.run("root.heroOn"))
        self.assertEqual(h.q("barWin", "o.height"), 620.0)
        self.assertFalse(h.q("heroOrb", "o.visible"))
        h.event("heard", {"how": "wake"})
        self.assertTrue(h.run("root.expanded"), "the old bar still opens on events")

    # ---- Esc, stop, auto collapse
    def test_esc_collapses_an_idle_bar_and_asks_before_stopping_a_task(self):
        h = self.h
        h.run("root.toggle()"); h.pump(500)
        h.run("root.pressEsc()")
        self.assertFalse(h.run("root.expanded"))
        h.set("busy", True)
        h.run("root.pressEsc()")
        writes = h.q("client", "o.writes")
        self.assertTrue(any('"cmd":"esc"' in w for w in writes))
        self.assertEqual(h.run("root.status"), "Press Esc again to stop")

    def test_stop_chip_request_stops_the_task(self):
        h = self.h
        h.set("busy", True)
        h.exec("root.stop()")
        self.assertTrue(any('"cmd":"stop"' in w for w in h.q("client", "o.writes")))

    def test_bar_folds_four_seconds_after_the_task_ends(self):
        h = self.h
        h.run("root.toggle()"); h.pump(500)
        h.set("busy", True)
        h.exec("root.input.focus = false")   # the field is hidden while a task runs; the user is not typing
        h.pump(100)
        self.assertTrue(h.run("root.expanded"))
        h.set("busy", False)
        h.pump(3200)
        self.assertTrue(h.run("root.expanded"), "still open before 4 s")
        h.pump(1400)
        self.assertFalse(h.run("root.expanded"), "folded after 4 s")

    def test_pinned_result_card_keeps_the_bar_open(self):
        h = self.h
        h.run("root.toggle()"); h.pump(400)
        h.exec("root.card = { type: 'answer', title: 'x', text: 'y' }")
        h.exec("root.armFold(500)")
        h.pump(900)
        self.assertTrue(h.run("root.expanded"))

    def test_click_away_folds_after_the_bar_has_had_focus(self):
        h = self.h
        h.run("root.toggle()"); h.pump(500)
        h.set("barHadFocus", True)         # the bar had the keyboard once...
        h.exec("root.input.focus = false")  # ...and lost it, with the pointer outside
        h.pump(1300)
        self.assertFalse(h.run("root.expanded"))

    def test_click_away_ignores_a_bar_that_never_had_focus(self):
        h = self.h
        h.run("root.toggle()"); h.pump(500)
        h.exec("root.input.focus = false")
        h.set("barHadFocus", False)
        h.pump(1300)
        self.assertTrue(h.run("root.expanded"))

    # ---- keyboard, drag, settings
    def test_hovering_the_orb_lets_it_take_the_keyboard(self):
        h = self.h
        self.assertEqual(h.q("barWin", "o.kbFocus"), 0)
        h.set("orbHovered", True)
        self.assertEqual(h.q("barWin", "o.kbFocus"), 2)

    def test_drag_release_moves_the_orb_and_saves(self):
        h = self.h
        # window coordinates of a new centre (x in the window, y in the window); winX = 580, winY = 364
        h.exec("root.dragGhost = true")
        h.q("heroOrb", "o.dragReleased(380 + 200, 400)")
        self.assertFalse(h.run("root.dragGhost"))
        self.assertEqual(h.run("root.orbCX"), 580 + 580)
        self.assertEqual(h.run("root.orbCY"), 364 + 400)
        saved = json.loads(h.q("settingsFile", "o.stored"))
        self.assertEqual(saved["orbCX"], 1160)
        self.assertEqual(saved["orbCY"], 764)

    def test_drag_is_clamped_to_the_screen(self):
        h = self.h
        h.q("heroOrb", "o.dragReleased(-5000, -5000)")
        self.assertEqual(h.run("root.orbCX"), 320)
        self.assertEqual(h.run("root.orbCY"), 56 + 12)

    def test_right_click_resets_the_position(self):
        h = self.h
        h.set("orbCX", 700.0); h.set("orbCY", 300.0)
        h.q("heroOrb", "o.resetRequested()")
        self.assertEqual(h.run("root.orbCX"), -1)
        self.assertEqual(h.run("root.orbCY"), -1)

    def test_look_settings_round_trip(self):
        h = self.h
        h.set("orbSize", 128); h.set("heroOrb", False); h.set("orbAdaptiveShade", False)
        h.run("root.saveSettings()")
        saved = json.loads(h.q("settingsFile", "o.stored"))
        self.assertEqual((saved["orbSize"], saved["heroOrb"], saved["orbAdaptiveShade"], saved["alwaysShowBar"]), (128, False, False, False))
        # loading it again (a fresh shell) restores it, and bad values fall back
        h2 = H.Harness(settings=None)
        try:
            h2.exec("root.heroOrb = true")
            h2.q("settingsFile", "(o.stored = %s, o.loaded())" % json.dumps(json.dumps({"orbSize": 999, "heroOrb": False, "mode": "dry-run"})))
            h2.pump(50)
            self.assertEqual(h2.run("root.orbSize"), 160)
            self.assertFalse(h2.run("root.heroOrb"))
            self.assertTrue(h2.run("root.orbAdaptiveShade"))
            self.assertEqual(h2.run("root.mode"), "dry-run")
        finally:
            h2.close()

    def test_wallpaper_probe_sets_the_shade(self):
        h = self.h
        self.assertAlmostEqual(h.run("root.orbShade"), 0.40, places=2)
        cmd = h.run("root.probeCmd()")
        self.assertEqual(cmd[0], "sh")
        self.assertIn("grim", cmd[2])
        self.assertIn("850,870 220x210", " ".join(cmd))      # a square around the orb, clipped to the screen
        h.q("shadeProbe", "o.stdout.read('0.95')")            # a bright wallpaper reading
        h.pump(1200)
        self.assertGreater(h.run("root.orbShade"), 0.45)

    def test_report_bar_lists_the_orb_and_not_the_whole_window(self):
        h = self.h
        h.run("root.reportBar()")
        writes = [json.loads(w) for w in h.q("client", "o.writes") if '"cmd":"bar"' in w]
        self.assertTrue(writes)
        rects = writes[-1]["rects"]
        self.assertEqual(len(rects), 1)
        r = rects[0]
        self.assertAlmostEqual(r["w"], 196, delta=1)
        # (the harness maps to scene coordinates, the real window to its own: take the window origin back out)
        self.assertAlmostEqual(r["x"] - WIN[0] + r["w"] / 2, ORB[0], delta=2)
        self.assertAlmostEqual(r["y"] - WIN[1] + r["h"] / 2, ORB[1], delta=2)
        h.run("root.toggle()"); h.pump(500)
        h.run("root.reportBar()")
        writes = [json.loads(w) for w in h.q("client", "o.writes") if '"cmd":"bar"' in w]
        self.assertTrue(any(r["w"] >= 640 for r in writes[-1]["rects"]))


if __name__ == "__main__":
    unittest.main()
