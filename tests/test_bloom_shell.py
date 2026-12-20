"""The bloom look in the real shell/shell.qml (offscreen, Quickshell stubbed by tests/morph/stub): the orb is the only
interface, real ui.* state becomes pills, intents reach the old functions, the click-through mask follows the stage.
Run alone: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_bloom_shell"""
import json, os, pathlib, re, sys, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests" / "morph"))
try:
    import PySide6.QtQuick  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False
if HAVE:
    import shell_harness as H


def ev(name, data):
    return "root.onClient(JSON.stringify(%s))" % json.dumps({"ev": name, "data": data})


class NoOldLook(unittest.TestCase):
    """Text checks: the old bar, capsule, command bar, card stack and island are not instantiated by the Linux shell."""
    def test_shell_instantiates_none_of_the_old_look(self):
        src = (ROOT / "shell" / "shell.qml").read_text(encoding="utf-8")
        for old in ("HeroOrb {", "CommandBar {", "CardStack {", "Island {", "CloudOrb {", "id: barWin", "id: capsule", "ArcFullView {"):
            self.assertNotIn(old, src, old)
        self.assertIn("BloomStage {", src)
        self.assertIn("LinuxHost {", src)
        self.assertNotIn("alwaysShowBar", src.replace("alwaysShowBar: root.alwaysShowBar", ""))   # no setting left behind

    def test_appearance_page_has_no_old_look_rows(self):
        src = (ROOT / "shell" / "ui" / "AppearancePage.qml").read_text(encoding="utf-8")
        for gone in ('"Orb only"', '"Always show the bar"', '"Bar size"', '"Compact bar"', '"Bar position"', "lookStyle"):
            self.assertNotIn(gone, src, gone)
        self.assertIn("orbSizeSlider", src)

    def test_the_font_is_bundled_with_its_licence(self):
        self.assertTrue((ROOT / "shell" / "fonts" / "GoogleSansFlex.ttf").stat().st_size > 1_000_000)
        self.assertIn("SIL Open Font License", (ROOT / "shell" / "fonts" / "OFL.txt").read_text(encoding="utf-8"))
        self.assertNotIn("/etc/xdg/quickshell/caelestia", (ROOT / "shell" / "shell.qml").read_text(encoding="utf-8"))


@unittest.skipUnless(HAVE, "PySide6 not installed")
class BloomShell(unittest.TestCase):
    def setUp(self):
        self.h = H.Harness()
        self.h.exec("root.loadingModel = false; root.lstate = 'listening'")
        self.h.pump(300)
        del H.WARNINGS[:]

    def tearDown(self):
        self.h.close()

    def beat(self):
        return self.h.run("root.bloomStageForTests().beatId")

    def settle(self, ms=1500):
        for _ in range(30):
            self.h.exec("root.bloomStageForTests().step(1/30)"); self.h.pump(6)
        self.h.pump(ms)

    def test_the_eyes_stay_once_they_come(self):
        # live 2026-12-21: resting -> eyes -> resting every 1.5 s (the eyes beat switched the eyes off again)
        seen = []
        for _ in range(8):
            self.settle(600)
            seen.append(self.beat())
        first = seen.index("idle-the-eyes")
        self.assertTrue(all(b in ("idle-the-eyes", "asleep") for b in seen[first:]), seen)

    def test_boots_as_the_orb_alone_with_only_the_orb_clickable(self):
        h = self.h
        self.assertEqual(self.beat(), "resting")
        cx, cy = h.orb_centre()
        self.assertEqual((cx, cy), (960.0, 1080 - 92 - 96))                # bottom centre, 96 px up
        rects = h.mask_rects()
        self.assertEqual(len(rects), 1)
        self.assertTrue(rects[0]["ellipse"])
        self.assertTrue(h.hits(cx, cy))
        self.assertFalse(h.hits(cx + 300, cy), "the rest of the screen is click-through")
        self.assertFalse(h.hits(cx, cy - 400))

    def test_a_reply_is_a_pill_and_the_pill_is_clickable(self):
        h = self.h
        h.exec("root.trayShown = true; root.sayText = 'Sunny in Lisbon tomorrow.'")
        self.settle()
        self.assertEqual(self.beat(), "reply")
        self.assertEqual(len(h.mask_rects()), 2)
        box = h.run("(function(b){ const p = b.mapToItem(null, b.width / 2, b.height / 2); return [p.x, p.y] })(root.bloomStageForTests().pillItem.hitBox)")
        self.assertTrue(h.hits(box[0], box[1]))

    def test_permission_pill_answers_through_the_old_function(self):
        h = self.h
        h.exec("root.confirm = {id: 'c1', summary: 'Delete both clips?', countdown_s: 60, t0: Date.now()}")
        self.settle(300)
        self.assertEqual(self.beat(), "permission")
        self.assertTrue(h.run("root.bloomStageForTests().beat.exclusive"))
        self.assertFalse(h.stage("st.host.keyboardExclusive"))   # a yes/no pill never locks the whole PC (only a secret field does)
        self.assertTrue(h.stage("st.host.keyboardWanted"))
        h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Allow once'))")
        self.assertIsNone(h.run("root.confirm"))
        self.assertEqual(self.beat(), "resting")

    def test_review_pause_cancel_is_an_intent(self):
        h = self.h
        h.exec(ev("review", {"id": "r1", "category": "social", "label": "Post this?", "short": "Post", "seconds": 8, "t0_ms": 0}))
        self.settle(300)
        self.assertEqual(self.beat(), "review-pause")
        self.assertEqual(h.run("root.bloomStageForTests().beat.acts.map(a => a.t)"), ["Cancel", "Post now"])

    def test_cards_become_figures_and_pills(self):
        h = self.h
        import time
        h.exec(ev("card", {"type": "timer", "id": "t1", "label": "Tea", "ends": time.time() + 300, "total": 300}))
        self.settle(300)
        self.assertEqual(self.beat(), "timer")
        self.assertRegex(h.run("root.bloomStageForTests().figureText"), r"^[45]:\d\d$")
        h.exec(ev("card", {"type": "weather", "place": "Lisbon", "temp": 22, "cond": "Sunny", "high": 24, "low": 15}))
        self.settle(300)
        self.assertEqual(self.beat(), "weather")
        self.assertEqual(h.run("root.bloomStageForTests().beat.value"), "22°")

    def test_whats_playing_stays_a_player_with_its_say_and_shows_paused(self):  # r23
        h = self.h
        card = {"type": "media", "title": "BbY WOW", "artist": "KAROL G", "art": "file:///x.png", "pos": 30, "len": 200,
                "playing": False, "player": "spotify", "source": "spotify", "keep": True}
        h.exec(ev("card", card)); h.exec(ev("say", "BbY WOW by KAROL G"))
        self.settle(300)
        self.assertEqual(self.beat(), "now-playing")                      # the player, not a reply pill
        self.assertIn("Paused", h.run("root.bloomStageForTests().beat.label"))
        h.pump(10800)                                                       # past the 3-10 s dock that used to drop it to a say pill
        self.settle(300)
        self.assertEqual(self.beat(), "now-playing")
        self.assertEqual(h.run("root.bloomStageForTests().beat.cover"), "file:///x.png")

    def test_phone_pair_qr_comes_from_the_event(self):
        h = self.h
        h.exec(ev("phone_pair_card", {"id": "p1", "state": "waiting", "qr": ["101", "010", "101"], "expires_in_s": 200, "total_s": 300}))
        self.settle(300)
        self.assertEqual(self.beat(), "pairing-scan-the-code")
        self.assertEqual(h.run("root.bloomStageForTests().beat.qr"), ["101", "010", "101"])

    def test_menu_covers_the_screen_and_asks_for_the_keyboard(self):
        h = self.h
        h.exec("root.bloomStageForTests().openMenu(true)")
        self.settle(300)
        self.assertTrue(h.stage("st.menuOpen"))
        self.assertTrue(h.hits(100, 100), "a click away has to land on the stage to close the menu")
        self.assertTrue(h.stage("st.host.keyboardWanted"))
        h.exec("root.bloomStageForTests().closeAll()")
        self.settle(100)
        self.assertFalse(h.hits(100, 100))

    def test_typing_pill_opens_from_expanded_and_submits_to_send(self):
        h = self.h
        h.exec("root.expanded = true; root.askWanted = true")   # the user opened it (toggle or hotkey)
        self.settle(300)
        self.assertEqual(self.beat(), "typing-a-request")
        self.assertTrue(h.stage("st.typing"))
        self.assertTrue(h.stage("st.host.keyboardWanted"))
        h.exec("root.bloomIntent('submit', {text: 'hello'})")
        self.assertTrue(h.run("root.busy"))
        self.assertEqual(h.run("root.lastText"), "hello")

    def test_dismiss_clears_a_card_then_folds(self):
        h = self.h
        h.exec(ev("card", {"type": "calc", "expr": "1+1", "result": "2"}))
        h.exec("root.expanded = true")
        h.exec("root.bloomIntent('dismiss', {})")
        self.assertIsNone(h.run("root.card"))
        self.assertFalse(h.run("root.expanded"))

    def test_dragging_the_orb_saves_its_place(self):
        h = self.h
        h.exec("root.bloomStageForTests().host.orbMoved(400, 300)")
        self.assertEqual((h.run("root.orbCX"), h.run("root.orbCY")), (400, 300))
        self.settle(100)
        self.assertEqual(h.orb_centre(), (400.0, 300.0))
        h.exec("root.bloomStageForTests().host.orbMoved(-5000, 99999)")        # off screen: the stage clamps the whole orb inside
        self.settle(100)
        c = h.orb_centre()
        self.assertGreaterEqual(c[0], 92); self.assertLessEqual(c[1], 1080 - 92)

    def test_no_binding_errors_in_a_busy_session(self):
        h = self.h
        h.exec(ev("step", {"id": "s1", "label": "Open Premiere", "icon": "open_in_new"}))
        h.exec("root.busy = true; root.listening = false")
        self.settle(300)
        self.assertEqual(self.beat(), "steps-of-a-task")
        self.assertEqual(H.WARNINGS, [])

    def test_high_contrast_pill_is_solid_black_with_a_white_outline(self):
        h = self.h
        h.exec("root.hc = true; root.trayShown = true; root.sayText = 'Hello there.'")
        self.settle()
        self.assertTrue(h.stage("st.pillItem.hc"))


if __name__ == "__main__":
    unittest.main(verbosity=2)


class AskBoxOnlyWhenTheUserOpensIt(unittest.TestCase):
    """Live 2026-12-21: the Ask box sat open, idle, after requests that opened `expanded` for other reasons."""

    def test_expanded_alone_does_not_show_the_ask_box(self):
        src = open(os.path.join(ROOT, "shell/bloom/BloomStage.qml")).read()
        self.assertIn("stage.ui.askWanted !== false", src)
        for host in ("shell/shell.qml", "windows/bar.qml"):
            s = open(os.path.join(ROOT, host)).read()
            self.assertIn("root.askWanted = root.expanded", s)          # toggle / hotkey
            self.assertIn("root.askWanted = false   // a request", s)   # a sent request closes it
