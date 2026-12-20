"""Scheduler UI: payload builders (pure) and the QML views rendered offscreen with PySide6 (skipped without it)."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scheduler import ui as sui  # noqa: E402

NOW = 1_800_000_000.0  # fixed clock; zones are explicit so the tests do not depend on the machine's


def job(**kw):
    d = {"id": "j1", "name": "Pause the music", "request": "pause the music and lock the screen", "tz": "UTC",
         "kind": "task", "state": "active", "next_run": NOW + 3600, "trigger": {"at": NOW + 3600},
         "needs_confirm": False, "risk": [], "history": [], "run_count": 0}
    d.update(kw)
    return d


class Describe(unittest.TestCase):
    def test_once_and_rules(self):
        d = sui.describe_trigger
        self.assertEqual(d({"at": 1}), "once")
        self.assertEqual(d({"rrule": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0"}), "every weekday at 9:00 AM")
        self.assertEqual(d({"rrule": "FREQ=DAILY;BYHOUR=18;BYMINUTE=30"}), "every day at 6:30 PM")
        self.assertEqual(d({"rrule": "FREQ=WEEKLY;BYDAY=TU;BYHOUR=0;BYMINUTE=5"}), "every Tuesday at 12:05 AM")
        self.assertEqual(d({"rrule": "FREQ=DAILY;INTERVAL=2;BYHOUR=12"}), "every 2 days at 12:00 PM")
        self.assertEqual(d({"interval_s": 300}), "every 5 min")
        self.assertEqual(d({"interval_s": 3600}), "every hour")
        self.assertEqual(d({"event": {"type": "render_finished"}}), "when render finished")

    def test_when_and_in(self):
        self.assertEqual(sui.format_in(0), "now")
        self.assertEqual(sui.format_in(45), "in 45 s")
        self.assertEqual(sui.format_in(20 * 60), "in 20 min")
        self.assertEqual(sui.format_in(3600 + 600), "in 1 h 10 min")
        self.assertEqual(sui.format_in(3 * 86400), "in 3 days")
        today = sui.format_when(NOW + 60, "UTC", NOW)
        self.assertTrue(today.startswith("today "), today)
        self.assertTrue(sui.format_when(NOW + 86400, "UTC", NOW).startswith("tomorrow "))
        self.assertTrue(sui.format_when(NOW + 20 * 86400, "UTC", NOW).split()[0].isalpha())
        self.assertEqual(sui.format_when(None), "")


class Rows(unittest.TestCase):
    def test_row_fields(self):
        r = sui.job_row(job(), NOW)
        self.assertEqual((r["id"], r["state"], r["human"], r["in"]), ("j1", "active", "once", "in 1 h"))
        self.assertTrue(r["when"].startswith("today"))
        self.assertFalse(r["recurring"])
        json.dumps(r)

    def test_history_newest_first_and_last_result(self):
        h = [{"ts": 1, "outcome": "created"}, {"ts": 2, "outcome": "ok", "result_text": "Music paused"},
             {"ts": 3, "outcome": "failed", "result_text": "Screen lock failed"}]
        r = sui.job_row(job(history=h, run_count=2), NOW)
        self.assertEqual([x["outcome"] for x in r["history"]], ["failed", "ok", "created"])
        self.assertEqual(r["last_result"], "Screen lock failed")
        self.assertFalse(r["last_ok"])

    def test_accepts_job_objects(self):
        from scheduler.model import Job, Trigger
        j = Job(id="a", name="x", request="do x", trigger=Trigger(at=NOW + 90), tz="UTC", next_run=NOW + 90)
        r = sui.job_row(j, NOW)
        self.assertEqual((r["state"], r["kind"], r["in"]), ("active", "task", "in 2 min"))

    def test_sorting_and_counts(self):
        jobs = [job(id="late", name="Late", next_run=NOW + 9000),
                job(id="soon", name="Soon", next_run=NOW + 60),
                job(id="paused", name="P", state="paused", next_run=None),
                job(id="done", name="D", state="done", next_run=None, last_run=NOW - 10),
                job(id="held", name="H", state="held", next_run=NOW + 5)]
        snap = sui.jobs_snapshot(jobs, NOW)
        self.assertEqual([r["id"] for r in snap["jobs"]], ["held", "soon", "late", "paused", "done"])
        self.assertEqual((snap["count"], snap["active"], snap["paused"], snap["held"]), (4, 2, 1, 1))
        self.assertEqual(sui.ev_jobs(jobs, NOW, open_panel=True)[1]["open"], True)

    def test_island_pill(self):
        near = sui.island_pill(job(next_run=NOW + 600), NOW)
        self.assertEqual((near["type"], near["id"], near["ends"], near["quiet"]), ("timer", "job:j1", NOW + 600, True))
        self.assertIsNone(sui.island_pill(job(next_run=NOW + 2 * 86400), NOW))
        self.assertIsNone(sui.island_pill(job(state="paused"), NOW))
        self.assertIsNone(sui.island_pill(job(next_run=NOW - 5), NOW))
        pill = sui.nearest_pill([job(id="a", next_run=NOW + 900), job(id="b", next_run=NOW + 100)], NOW)
        self.assertEqual(pill["id"], "job:b")
        self.assertIsNone(sui.nearest_pill([], NOW))
        self.assertEqual(sui.pill_removed("b"), {"type": "cancelled", "id": "job:b"})


class Cards(unittest.TestCase):
    def test_countdown_shapes(self):
        c = sui.card_countdown(job(risk=["delete"]), countdown_s=30, will_hold=True)
        self.assertEqual((c["type"], c["countdown_s"], c["risk"], c["will_hold"]), ("job_countdown", 30, ["delete"], True))
        self.assertEqual(sui.card_countdown(job(), countdown_s=0)["countdown_s"], 1)

    def test_result_truncates(self):
        c = sui.card_result(job(), True, "x " * 500)
        self.assertLessEqual(len(c["text"]), sui.RESULT_CHARS)
        self.assertTrue(c["ok"])

    def test_scheduled_held_missed(self):
        self.assertEqual(sui.card_scheduled(job(needs_confirm=True), now=NOW)["needs_confirm"], True)
        self.assertIn("confirmation", sui.card_held(job())["text"])
        m = sui.card_missed(job(), 3, 7200)
        self.assertEqual((m["count"], m["late"]), (3, "2 h"))

    def test_engine_events(self):
        f = sui.from_engine_event
        self.assertEqual(f({"kind": "finished", "id": "j1", "name": "n", "text": "ok"})[1]["type"], "job_result")
        self.assertFalse(f({"kind": "failed", "id": "j1", "name": "n"})[1]["ok"])
        self.assertEqual(f({"kind": "held", "id": "j1", "name": "n", "reason": "away"})[1]["text"], "away")
        self.assertEqual(f({"kind": "missed", "id": "j1", "name": "n", "count": 2})[1]["count"], 2)
        self.assertEqual(f({"kind": "cancelled", "id": "j1"})[1], {"type": "cancelled", "id": "j1"})
        self.assertIsNone(f({"kind": "added", "id": "j1"}))


class Commands(unittest.TestCase):
    def test_job_cmd(self):
        p = sui.parse_job_cmd
        self.assertEqual(p({"cmd": "job", "op": "list"}), {"op": "list", "id": None})
        self.assertEqual(p({"cmd": "job", "op": "cancel", "id": " a "}), {"op": "cancel", "id": "a"})
        self.assertEqual(p({"cmd": "job", "op": "move", "id": "a", "when": "10 am"})["when"], "10 am")
        self.assertIsNone(p({"cmd": "job", "op": "move", "id": "a"}))
        self.assertIsNone(p({"cmd": "job", "op": "cancel"}))
        self.assertIsNone(p({"cmd": "job", "op": "rm -rf", "id": "a"}))
        self.assertIsNone(p({"cmd": "job", "op": "cancel", "id": 5}))
        self.assertIsNone(p("nope"))

    def test_card_action(self):
        p = sui.parse_card_action
        self.assertEqual(p("job_cancel", "a"), {"op": "cancel", "id": "a"})
        self.assertEqual(p("job_run_now", "job:a"), {"op": "run_now", "id": "a"})
        self.assertEqual(p("job_skip_once", "a")["op"], "skip")
        self.assertIsNone(p("job_dismiss", "a"))
        self.assertIsNone(p("job_cancel", None))
        self.assertIsNone(p("copy", "a"))


# --------------------------------------------------------------------------- offscreen QML
try:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
    os.environ.setdefault("QT_QUICK_BACKEND", "software")
    from PySide6.QtCore import QObject, QUrl, QMetaObject, Qt, Q_ARG  # noqa: F401
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except Exception:  # pragma: no cover
    HAVE_QT = False

SHELL = (ROOT / "shell").as_uri()
HARNESS = """
import QtQuick
import QtQuick.Layouts
import "%s"

Item {
    id: root
    width: 700; height: 760
    property var log: []
    property var jobs: []
    property var card: null
    property string mode: "panel"
    readonly property string sans: "Sans"
    readonly property color glass: "#f51b1d30"
    readonly property color hairline: "#24ffffff"
    readonly property color cyan: "#83e4fa"
    readonly property color violet: "#bdaaff"
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color danger: "#ff899c"
    function toClient(m) { log = log.concat([m]) }
    Rectangle { anchors.fill: parent; color: "#0d0e18" }
    ColumnLayout {
        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 30
        JobsPanel {
            id: panel; objectName: "panel"; ui: root; open: root.mode === "panel"; jobs: root.jobs
            onJob: (op, id, when) => root.toClient({ cmd: "job", op: op, id: id, when: when })
        }
        ResultCard {
            id: rc; objectName: "rc"; ui: root; d: root.card; visible: root.mode === "card" && root.card !== null
            onAction: (what, arg) => root.toClient({ cmd: "card", what: what, arg: arg })
        }
    }
}
""" % SHELL


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class QmlRender(unittest.TestCase):
    app = None

    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.tmp = tempfile.TemporaryDirectory()
        cls.qml = Path(cls.tmp.name) / "harness.qml"
        cls.qml.write_text(HARNESS, encoding="utf-8")
        cls.shots = os.environ.get("NIMBUS_UI_SHOTS")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def load(self, mode, jobs=None, card=None):
        v = QQuickView()
        v.setResizeMode(QQuickView.SizeRootObjectToView)
        v.setSource(QUrl.fromLocalFile(str(self.qml)))
        self.assertEqual(v.status(), QQuickView.Ready, [e.toString() for e in v.errors()])
        root = v.rootObject()
        root.setProperty("mode", mode)
        if jobs is not None:
            root.setProperty("jobs", jobs)
        if card is not None:
            card = dict(card, t0=time.time())
            root.setProperty("card", card)
        v.resize(700, 760)
        v.show()
        self.pump()
        self.addCleanup(v.close)
        return v, root

    def pump(self, n=6):
        for _ in range(n):
            self.app.processEvents()
            time.sleep(0.02)

    def child(self, root, name):
        """Find by objectName through the visual tree (delegates are not QObject children of the list)."""
        stack = [root]
        while stack:
            it = stack.pop()
            if it.objectName() == name:
                return it
            stack.extend(it.childItems())
        return None

    def click(self, root, name):
        it = self.child(root, name)
        self.assertIsNotNone(it, name)
        QMetaObject.invokeMethod(it, "clicked")
        self.pump(2)

    def log(self, root):
        v = root.property("log")
        v = v.toVariant() if hasattr(v, "toVariant") else v
        return [dict(m) for m in (v or [])]

    def shot(self, v, name):
        img = v.grabWindow()
        self.assertFalse(img.isNull())
        if self.shots:
            Path(self.shots).mkdir(parents=True, exist_ok=True)
            img.save(str(Path(self.shots) / name))
        # not a blank frame: more than one colour present
        colours = {img.pixel(x, y) for x in range(0, img.width(), 37) for y in range(0, img.height(), 29)}
        self.assertGreater(len(colours), 3)
        return img

    def rows(self):
        jobs = [
            job(id="a", name="Pause the music and lock the screen", next_run=NOW + 1200, human="once"),
            job(id="b", name="Open my work layout", next_run=NOW + 5000,
                trigger={"rrule": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9"}, request="open my work layout",
                history=[{"ts": NOW - 86400, "outcome": "ok", "result_text": "Layout opened"},
                         {"ts": NOW - 2 * 86400, "outcome": "failed", "result_text": "Window not found"}]),
            job(id="c", name="Export the Premiere sequence", state="paused", next_run=None, needs_confirm=True),
            job(id="d", name="Shut down", state="held", next_run=NOW + 5, risk=["shutdown"]),
            job(id="e", name="Old reminder", state="cancelled", next_run=None, finished_at=NOW - 30),
        ]
        return sui.jobs_snapshot(jobs, NOW)["jobs"]

    # ---- panel
    def test_panel_lists_rows_and_renders(self):
        v, root = self.load("panel", self.rows())
        lst = self.child(root, "jobList")
        self.assertEqual(lst.property("count"), 5)
        self.shot(v, "jobs_panel.png")

    def test_panel_empty_state(self):
        v, root = self.load("panel", [])
        self.assertEqual(self.child(root, "jobList").property("count"), 0)
        self.assertFalse(self.child(root, "jobList").property("visible"))
        self.shot(v, "jobs_empty.png")

    def test_panel_actions_send_job_cmds(self):
        v, root = self.load("panel", self.rows())
        self.click(root, "toggle_a")      # active -> pause
        self.click(root, "toggle_c")      # paused -> resume
        self.click(root, "run_b")
        self.click(root, "cancel_a")
        self.click(root, "restore_e")
        self.click(root, "delete_e")
        got = [(m["op"], m["id"]) for m in self.log(root)]
        self.assertEqual(got, [("pause", "a"), ("resume", "c"), ("run_now", "b"), ("cancel", "a"),
                               ("restore", "e"), ("delete", "e")])
        self.assertTrue(all(m["cmd"] == "job" for m in self.log(root)))

    def test_panel_edit_time_moves(self):
        v, root = self.load("panel", self.rows())
        self.click(root, "edit_a")
        field = self.child(root, "whenField")
        self.assertIsNotNone(field)
        field.setProperty("text", "10 am")
        self.pump(2)
        self.click(root, "applyWhen")
        last = self.log(root)[-1]
        self.assertEqual((last["op"], last["id"], last["when"]), ("move", "a", "10 am"))
        self.assertIsNone(self.child(root, "whenField"))   # editor closed

    def test_panel_pause_all_pauses_only_active(self):
        v, root = self.load("panel", self.rows())
        self.click(root, "pauseAll")
        ops = sorted((m["op"], m["id"]) for m in self.log(root))
        self.assertEqual(ops, [("pause", "a"), ("pause", "b")])

    def test_panel_resume_all_when_everything_paused(self):
        rows = [dict(r, state="paused") for r in self.rows()[:2]]
        v, root = self.load("panel", rows)
        self.assertIsNone(self.child(root, "pauseAll") if self.child(root, "pauseAll") and
                          self.child(root, "pauseAll").property("visible") else None)
        self.click(root, "resumeAll")
        self.assertEqual(sorted(m["id"] for m in self.log(root) if m["op"] == "resume"), sorted(r["id"] for r in rows))

    # ---- cards
    def card_ok(self, v, root, kind, shot):
        rc = self.child(root, "rc")
        self.assertTrue(rc.property("visible"))
        self.assertEqual(rc.property("kind"), kind)
        self.assertGreater(rc.property("height"), 40)
        self.shot(v, shot)

    def test_countdown_card_ticks_and_buttons(self):
        c = sui.card_countdown(job(recurring=True, trigger={"rrule": "FREQ=DAILY;BYHOUR=9"}), 30)
        v, root = self.load("card", card=c)
        self.card_ok(v, root, "job_countdown", "job_countdown.png")
        secs = self.child(root, "secs")
        first = int(secs.property("text"))
        self.assertIn(first, (29, 30))
        # age the card by 12 s: the ring and number follow
        card = dict(root.property("card")); card["t0"] = time.time() - 12
        root.setProperty("card", card)
        time.sleep(0.4); self.pump(8)
        self.assertLessEqual(int(self.child(root, "secs").property("text")), 18)
        self.click(root, "cancelBtn"); self.click(root, "runNowBtn"); self.click(root, "skipBtn")
        self.assertEqual([(m["what"], m["arg"]) for m in self.log(root)],
                         [("job_cancel", "j1"), ("job_run_now", "j1"), ("job_skip_once", "j1")])

    def test_countdown_risky_hides_run_now(self):
        c = sui.card_countdown(job(risk=["delete files"]), 20, will_hold=True)
        v, root = self.load("card", card=c)
        self.assertFalse(self.child(root, "runNowBtn").property("visible"))
        self.assertTrue(self.child(root, "cancelBtn").property("visible"))
        self.shot(v, "job_countdown_risky.png")

    def test_countdown_card_not_dismissed_by_click_target(self):
        # a click on the card body must not dismiss a countdown (only its buttons act)
        c = sui.card_countdown(job(), 30)
        v, root = self.load("card", card=c)
        from PySide6.QtTest import QTest
        QTest.mouseClick(v, Qt.LeftButton, Qt.NoModifier, v.mapFromGlobal(v.mapToGlobal(__import__("PySide6.QtCore").QtCore.QPoint(350, 50))))
        self.pump(3)
        self.assertEqual([m for m in self.log(root) if m.get("what") == "dismiss"], [])

    def test_notice_cards(self):
        cases = [
            (sui.card_scheduled(job(needs_confirm=True), "tomorrow at 6 PM", NOW), "job_scheduled", ["undoBtn", "editBtn"]),
            (sui.card_result(job(), True, "Music paused, screen locked"), "job_result", ["dismissBtn"]),
            (sui.card_result(job(), False, "Premiere is not open"), "job_result", ["dismissBtn"]),
            (sui.card_held(job(), "Needs confirmation: shut down"), "job_held", ["primaryBtn", "dismissBtn"]),
            (sui.card_missed(job(), 2, 3000), "job_missed", ["primaryBtn", "dismissBtn"]),
        ]
        for i, (c, kind, buttons) in enumerate(cases):
            with self.subTest(kind=kind, i=i):
                v, root = self.load("card", card=c)
                self.card_ok(v, root, kind, f"job_{kind[4:]}_{i}.png")
                for b in buttons:
                    self.assertTrue(self.child(root, b).property("visible"), b)

    def test_notice_buttons_emit_actions(self):
        v, root = self.load("card", card=sui.card_held(job(), "Needs you"))
        self.click(root, "primaryBtn"); self.click(root, "dismissBtn")
        self.assertEqual([(m["what"], m["arg"]) for m in self.log(root)], [("job_run_now", "j1"), ("job_dismiss", "j1")])
        v, root = self.load("card", card=sui.card_scheduled(job(), now=NOW))
        self.click(root, "undoBtn"); self.click(root, "editBtn")
        self.assertEqual([m["what"] for m in self.log(root)], ["job_undo", "job_edit"])


class WiringStatic(unittest.TestCase):
    """The hosts must keep the pieces connected (cheap guard against a refactor dropping a hook)."""

    def read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_hosts_handle_jobs_event_and_panel(self):
        for rel in ("shell/shell.qml", "windows/bar.qml"):
            s = self.read(rel)
            self.assertIn('o.ev === "jobs"', s, rel)
            self.assertIn("JobsPanel {", s, rel)
            self.assertIn('cmd: "job"', s, rel)
            self.assertIn("job_countdown", s, rel)
            self.assertIn("job_edit", s, rel)

    def test_windows_copies_new_components(self):
        s = self.read("windows/bar.py")
        self.assertIn("shared_components()", s)   # every shell/*.qml that does not need Quickshell is copied
        for name in ("JobsPanel.qml", "JobCountdownCard.qml", "JobNoticeCard.qml"):
            self.assertTrue((ROOT / "shell" / name).exists())
            self.assertNotIn("import Quickshell", (ROOT / "shell" / name).read_text(encoding="utf-8"))

    def test_commandbar_button(self):
        self.assertIn("Scheduled jobs", self.read("shell/CommandBar.qml"))

    def test_resultcard_routes_kinds(self):
        s = self.read("shell/ResultCard.qml")
        for k in ("job_countdown", "job_scheduled", "job_result", "job_held", "job_missed"):
            self.assertIn(k + ":", s)


if __name__ == "__main__":
    unittest.main()
