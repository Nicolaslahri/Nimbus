"""First-run tour ("What Nimbus can do"): the StepTour screen, its place after setup, the Discover entry, and that an
unknown Settings section is ignored. Offscreen Qt only; commands are logged, nothing is sent to a daemon.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_onboarding_tour
"""
import json
import re
import unittest
from pathlib import Path

from tests.test_onboarding_wizard import HAVE_QT, run_qml, steps
from tests.test_ui_models_meetings_onboarding import Base

ROOT = Path(__file__).resolve().parent.parent
WIZ = ROOT / "shell" / "ui" / "OnboardingWizard"
CARD_IDS = ["camera", "wallet", "phone", "meetings", "widgets", "routines", "gamemode", "selection", "accounts"]

# The real step screens (no stubs): the tour is the screen under test, the others only have to load.
BODY = """
    property var opened: []
    UI.OnboardingWizard {
        id: wiz
        width: 640
        osName: "linux"
        onSend: function (cmd, payload) { host.note(cmd, payload) }
        onOpenSettings: function (s) { host.opened = host.opened.concat([s]) }
    }
    Component.onCompleted: wiz.ob = %s
"""
FIND = """
        function find(n, name) {
            if (n.objectName === name) return n
            var k = n.children
            for (var i = 0; i < k.length; ++i) { var r = find(k[i], name); if (r) return r }
            return null
        }
        function cards() {
            var out = []
            function walk(n) { if (n.card !== undefined && n.card.id) out.push(n); for (var i = 0; i < n.children.length; ++i) walk(n.children[i]) }
            walk(wiz.stepItem)
            return out
        }
"""


def ob(**status):
    base = {k: "ok" for k in ("welcome", "brain", "mic", "hotkey", "voicereply", "connect")}
    base["try"] = "todo"
    base.update(status)
    return {"phase": "incomplete", "current": "try", "welcomeShownAt": 0,
            "steps": [{"id": k, "status": v} for k, v in base.items()]}


def run(script, observed=None):
    return run_qml(BODY % json.dumps(observed or ob()), FIND + script, warnings_ok=True)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class TourScreen(unittest.TestCase):
    def test_single_mode_lists_the_cards_and_asks_nothing_of_the_daemon(self):
        res, log, _ = run("""
            wiz.openWizard({mode: "single", step: "tour"})
            result = {at: wiz.currentId, ids: cards().map(function (c) { return c.card.id }), open: wiz.open}
        """)
        self.assertEqual((res["at"], res["open"]), ("tour", True))
        self.assertEqual(res["ids"], CARD_IDS)
        self.assertEqual([l for l in log if l["cmd"] == "onboarding_set"], [])     # single mode and the tour save nothing

    def test_set_up_opens_the_section_and_closes_the_wizard(self):
        res, _, _ = run("""
            var closed = []
            wiz.closed.connect(function (r) { closed.push(r) })
            wiz.openWizard({mode: "single", step: "tour"})
            var c = cards().filter(function (x) { return x.card.id === "wallet" })[0]
            find(c, "tourSetUp").clicked()
            result = {opened: host.opened, closed: closed, open: wiz.open}
        """)
        self.assertEqual(res, {"opened": ["wallet"], "closed": ["single"], "open": False})

    def test_every_card_points_at_its_section(self):
        res, _, _ = run("""
            wiz.openWizard({mode: "single", step: "tour"})
            result = cards().map(function (c) { return c.card.section })
        """)
        self.assertEqual(res, ["camera", "wallet", "phone", "meetings", "widgets", "routines", "behaviour", "behaviour", "accounts"])

    def test_try_it_runs_the_phrase_the_card_shows(self):
        res, log, _ = run("""
            wiz.openWizard({mode: "single", step: "tour"})
            var c = cards().filter(function (x) { return x.card.id === "meetings" })[0]
            find(c, "tourTry").clicked()
            result = {say: find(c, "tourSay").text, open: wiz.open}
        """)
        self.assertEqual(log[-1], {"cmd": "run", "payload": {"text": "Do I have any meetings today?"}})
        self.assertIn("Do I have any meetings today?", res["say"])
        self.assertTrue(res["open"])           # the tour stays up so the result card shows beside it

    def test_skip_and_esc_close_it_without_the_finish_later_question(self):
        res, _, _ = run("""
            wiz.openWizard({mode: "single", step: "tour"})
            wiz.handleEsc()
            result = {open: wiz.open, confirming: wiz.confirming}
        """)
        self.assertEqual(res, {"open": False, "confirming": False})


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class TourAfterSetup(unittest.TestCase):
    def test_last_step_marks_setup_done_then_shows_the_tour(self):
        res, log, _ = run("""
            var fin = 0, closed = []
            wiz.finished.connect(function () { fin++ })
            wiz.closed.connect(function (r) { closed.push(r) })
            wiz.openWizard({mode: "full"})
            var at = wiz.currentId
            wiz.advance()
            result = {at: at, now: wiz.currentId, fin: fin, closed: closed, open: wiz.open}
        """)
        self.assertEqual(res, {"at": "try", "now": "tour", "fin": 1, "closed": [], "open": True})
        sets = [l["payload"] for l in log if l["cmd"] == "onboarding_set"]
        self.assertIn({"op": "complete"}, sets)
        self.assertNotIn({"op": "shown", "id": "tour"}, sets)             # "tour" is not a daemon step

    def test_done_on_the_tour_closes_it_as_finished(self):
        res, _, _ = run("""
            var closed = []
            wiz.closed.connect(function (r) { closed.push(r) })
            wiz.openWizard({mode: "full"})
            wiz.advance()
            wiz.advance()
            result = {closed: closed, open: wiz.open}
        """)
        self.assertEqual(res, {"closed": ["finished"], "open": False})

    def test_skipping_the_try_screen_still_goes_straight_out(self):
        res, _, _ = run("""
            var closed = []
            wiz.closed.connect(function (r) { closed.push(r) })
            wiz.openWizard({mode: "full"})
            wiz.skip()
            result = {closed: closed, open: wiz.open}
        """)
        self.assertEqual(res, {"closed": ["finished"], "open": False})

    def test_it_can_be_turned_off(self):
        res, _, _ = run("""
            wiz.tourAfterSetup = false
            wiz.openWizard({mode: "full"})
            wiz.advance()
            result = {open: wiz.open}
        """)
        self.assertEqual(res, {"open": False})

    def test_back_from_the_tour_returns_to_try(self):
        res, _, _ = run("""
            wiz.openWizard({mode: "full"})
            wiz.advance()
            wiz.back()
            result = wiz.currentId
        """)
        self.assertEqual(res, "try")


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class DiscoverEntry(Base):
    PAGE = "DiscoverPage"
    JS = "discover"
    READOUT = "{}"

    def test_take_the_tour_opens_the_tour_screen(self):
        self.fire("openTour")
        self.assertEqual(self.opened(), ["tour"])


class Sources(unittest.TestCase):
    def test_no_exclamation_marks_or_hex_in_the_new_files(self):
        for f in ("StepTour.qml", "TourCard.qml", "../DiscoverPage/TourRow.qml"):
            text = (WIZ / f).read_text(encoding="utf-8")
            code = "\n".join(l.split("//")[0] for l in text.splitlines())
            self.assertNotRegex(code, r'qsTr\("[^"]*!"\)', f)
            self.assertNotRegex(code, r'"#[0-9a-fA-F]{3,8}"', f)

    def test_unknown_section_ids_are_ignored_by_both_hosts(self):
        body = (ROOT / "shell" / "SettingsAppBody.qml").read_text(encoding="utf-8")
        app = (ROOT / "shell" / "SettingsApp.qml").read_text(encoding="utf-8")
        self.assertTrue(re.search(r"function open\(id\) \{ if \(id && hasSection\(id\)\)", body))
        self.assertIn("body.hasSection(id)", app)


if __name__ == "__main__":
    unittest.main()
