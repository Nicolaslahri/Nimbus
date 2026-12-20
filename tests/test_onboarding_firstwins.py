"""Part 9: first-wins chips and win detection (nimbus_onboarding/cmd_firstwins.py) and the Try step (StepTry.qml).
No OS calls; runs anywhere:  python3 -m unittest tests.test_onboarding_firstwins"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIX = json.loads((ROOT / "tests/fixtures/onboarding/firstwins.json").read_text(encoding="utf-8"))
WIZ = ROOT / "shell/ui/OnboardingWizard"

# Load by path so the logic tests do not depend on the package service (it is not running here).
_spec = importlib.util.spec_from_file_location("cmd_firstwins", ROOT / "nimbus_onboarding/cmd_firstwins.py")
fw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fw)


class FakeDaemon:
    def __init__(self):
        self.events = []

    def emit(self, ev, data):
        self.events.append((ev, data))

    def of(self, ev):
        return [d for e, d in self.events if e == ev]


class FakeStore:
    """The two calls the module makes on the onboarding state; mirrors state.record_win."""

    def __init__(self, **init):
        self.data = {"phase": "first_run", "winsCount": 0, "firstWinAt": None, "welcomeShownAt": None}
        self.data.update(init)
        self.calls = []

    def snapshot(self):
        return dict(self.data)

    def count_win(self, first, now_ms):
        self.calls.append((first, now_ms))
        self.data["winsCount"] += 1
        if first:
            self.data["firstWinAt"] = now_ms
            self.data["timeToWinMs"] = now_ms - self.data["welcomeShownAt"] if self.data["welcomeShownAt"] else None


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def always(_b):
    return True


T0 = 1_700_000_000.0


class ChipTests(unittest.TestCase):
    def test_instant_offline_chip_is_first(self):
        cat = fw.load_catalog()
        self.assertEqual(cat[0]["id"], "timer")
        self.assertEqual(cat[0]["label"], "Set a timer for ten seconds")
        self.assertEqual(cat[0]["needs"], [])

    def test_catalog_is_reversible_and_nothing_destructive(self):
        cat = fw.load_catalog()
        self.assertTrue(cat)
        bad = ("volume", "delete", "remove", "move", "rename", "shut", "restart", "lock", "send", "buy", "pay", "install")
        for c in cat:
            self.assertIs(c["reversible"], True)
            self.assertFalse(any(w in c["run"].lower() for w in bad), c["run"])

    def test_irreversible_entries_are_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text(json.dumps({"chips": [
                {"id": "a", "label": "A", "run": "a", "needs": [], "reversible": True},
                {"id": "b", "label": "B", "run": "b", "needs": []},
                {"id": "c", "label": "C", "run": "c", "needs": [], "reversible": False}]}), encoding="utf-8")
            self.assertEqual([c["id"] for c in fw.load_catalog(p)], ["a"])

    def test_chips_per_persona(self):
        for name, p in FIX["personas"].items():
            with self.subTest(name):
                got = [c["id"] for c in fw.chips_for(p["checks"], exists=always)]
                self.assertEqual(got, p["expect"])

    def test_instant_chip_survives_with_no_checks(self):
        self.assertEqual([c["id"] for c in fw.chips_for({}, exists=always)], ["timer"])

    def test_chip_shape(self):
        for c in fw.chips_for(FIX["personas"]["linux_power"]["checks"], exists=always):
            self.assertEqual(set(c), {"id", "label", "needs", "run"})
            self.assertIsInstance(c["needs"], list)

    def test_checks_as_list(self):
        checks = [{"id": "brain", "status": "ok"}, {"id": "browser", "status": "ok"}]
        self.assertEqual([c["id"] for c in fw.chips_for(checks, exists=always)], ["timer", "newtab"])

    def test_chip_with_missing_command_is_dropped(self):
        checks = FIX["personas"]["premiere_editor"]["checks"]
        missing = lambda b: b.get("attr") != "NEW_TAB_ASKED" and "addSequenceMarker" not in b.get("text", "")  # noqa: E731
        ids = [c["id"] for c in fw.chips_for(checks, exists=missing)]
        self.assertNotIn("newtab", ids)
        self.assertNotIn("marker", ids)
        self.assertIn("timer", ids)

    def test_chip_without_any_backing_is_dropped(self):
        cat = [{"id": "x", "label": "X", "run": "x", "needs": [], "reversible": True}]
        self.assertEqual(fw.chips_for({}, catalog=cat), [])

    def test_backing_lookups(self):
        fake = types.ModuleType("fakemod")
        fake.Thing = object
        with mock.patch.dict(sys.modules, {"fakemod": fake}):
            self.assertTrue(fw.backing_exists({"kind": "attr", "module": "fakemod", "attr": "Thing"}))
            self.assertFalse(fw.backing_exists({"kind": "attr", "module": "fakemod", "attr": "Nope"}))
        self.assertFalse(fw.backing_exists({"kind": "attr", "module": "no_such_module_xyz", "attr": "x"}))
        self.assertFalse(fw.backing_exists({"kind": "source", "file": "no/such/file.jsx", "text": "x"}))
        self.assertFalse(fw.backing_exists({"kind": "source", "file": "../../etc/passwd", "text": "root"}))
        self.assertFalse(fw.backing_exists(None))

    def test_source_backing(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.jsx").write_text("function addSequenceMarker(x) {}", encoding="utf-8")
            with mock.patch.object(fw, "REPO", Path(d).resolve()):
                self.assertTrue(fw.backing_exists({"kind": "source", "file": "a.jsx", "text": "function addSequenceMarker"}))
                self.assertFalse(fw.backing_exists({"kind": "source", "file": "a.jsx", "text": "function other"}))

    def test_every_catalog_backing_is_a_known_kind(self):
        for c in fw.load_catalog():
            self.assertIn(c["backing"]["kind"], ("attr", "source"), c["id"])

    def test_command_emits_tryit(self):
        d = FakeDaemon()
        with mock.patch.object(fw, "backing_exists", always):
            fw.COMMANDS["tryit_chips"](d, {"checks": FIX["personas"]["premiere_editor"]["checks"]})
        (ev,) = d.of("tryit")
        self.assertEqual([c["id"] for c in ev["chips"]], ["timer", "screen", "newtab", "marker"])

    def test_command_only_offers_chips_whose_code_exists(self):
        d = FakeDaemon()
        fw.COMMANDS["tryit_chips"](d, {"checks": FIX["personas"]["linux_power"]["checks"]})
        by_id = {c["id"]: c for c in fw.load_catalog()}
        for c in d.of("tryit")[0]["chips"]:
            self.assertTrue(fw.backing_exists(by_id[c["id"]]["backing"]))

    def test_checks_come_from_detect_when_the_payload_has_none(self):
        fake = types.ModuleType("nimbus_onboarding.detect")
        fake.run_all = lambda: {"brain": {"status": "ok"}, "browser": {"status": "ok"}}
        d = FakeDaemon()
        with mock.patch.dict(sys.modules, {"nimbus_onboarding.detect": fake}), mock.patch.object(fw, "backing_exists", always):
            fw.COMMANDS["tryit_chips"](d, {})
        self.assertEqual([c["id"] for c in d.of("tryit")[0]["chips"]], ["timer", "newtab"])


class WinTests(unittest.TestCase):
    def setUp(self):
        fw.reset_for_tests()
        self.clock = Clock(T0)
        self.store = FakeStore(welcomeShownAt=int(T0 * 1000))
        self.daemon = FakeDaemon()
        for p in (mock.patch.object(fw, "_store", lambda: self.store), mock.patch.object(fw, "_clock", self.clock)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(fw.reset_for_tests)

    def run_cmd(self, text="Set a timer for ten seconds", secs=0.0, ok=True):
        fw.observe_command(self.daemon, "run", {"text": text})
        self.clock.t += secs
        fw.observe_event(self.daemon, "exit", {"ok": ok, "ms": 10} if ok else {"ok": False, "error": "gave up"})

    def test_first_win_fires_once_with_time(self):
        self.run_cmd(secs=47.5)
        self.assertEqual(self.daemon.of("first_win"), [{"id": "timer", "ms": 47500}])
        self.assertEqual(self.store.data["timeToWinMs"], 47500)
        self.assertEqual(self.store.data["winsCount"], 1)
        self.run_cmd("Open a new tab", secs=5)
        self.assertEqual(len(self.daemon.of("first_win")), 1)
        self.assertEqual(self.store.data["winsCount"], 2)
        self.assertEqual(self.store.data["timeToWinMs"], 47500)

    def test_first_flag_is_what_the_service_hook_relies_on(self):
        self.run_cmd()
        self.run_cmd()
        self.assertEqual([f for f, _ in self.store.calls], [True, False])

    def test_no_win_without_a_run(self):
        fw.observe_event(self.daemon, "exit", {"ok": True})
        self.assertEqual(self.daemon.events, [])
        self.assertEqual(self.store.data["winsCount"], 0)

    def test_failed_run_is_not_a_win(self):
        self.run_cmd(ok=False)
        fw.observe_event(self.daemon, "exit", {"ok": True})  # nothing armed any more
        self.assertEqual(self.daemon.of("first_win"), [])
        self.assertEqual(self.store.data["winsCount"], 0)

    def test_result_events_are_not_run_outcomes(self):
        fw.observe_command(self.daemon, "run", {"text": "x"})
        fw.observe_event(self.daemon, "result", {"id": "learn", "ok": True})
        self.assertEqual(self.store.data["winsCount"], 0)

    def test_same_run_counted_once(self):
        fw.observe_command(self.daemon, "run", {"text": "hi"})
        fw.observe_event(self.daemon, "exit", {"ok": True})
        fw.observe_event(self.daemon, "exit", {"ok": True})
        self.assertEqual(self.store.data["winsCount"], 1)

    def test_chip_ids(self):
        self.run_cmd("what time is it")
        self.assertEqual(self.daemon.of("first_win")[0]["id"], "custom")
        self.run_cmd("  open a NEW tab ")
        self.assertEqual(self.daemon.of("tryit")[-1]["last"]["id"], "newtab")

    def test_try_step_hears_every_outcome_in_tryit_last(self):
        fw.cmd_tryit_chips(self.daemon, {"checks": {}})
        self.daemon.events.clear()
        self.run_cmd(ok=False)
        self.run_cmd()
        lasts = [d["last"] for d in self.daemon.of("tryit")]
        self.assertEqual([(l["n"], l["ok"], l["wins"]) for l in lasts], [(1, False, 0), (2, True, 1)])
        self.assertIn("chips", self.daemon.of("tryit")[0])   # the chips stay in the payload so the step keeps them

    def test_not_watching_and_not_in_window_emits_nothing(self):
        self.store.data["phase"] = "done"
        self.run_cmd()
        self.assertEqual(self.daemon.events, [])
        self.assertEqual(self.store.data["winsCount"], 0)

    def test_watching_a_finished_onboarding_reports_but_does_not_count(self):
        self.store.data["phase"] = "done"
        fw.cmd_tryit_chips(self.daemon, {"checks": {}})
        self.daemon.events.clear()
        self.run_cmd()
        self.assertEqual(self.daemon.of("first_win"), [])
        self.assertEqual(self.daemon.of("tryit")[0]["last"]["ok"], True)
        self.assertEqual(self.store.data["winsCount"], 0)

    def test_tryit_stop_stops_reporting(self):
        fw.cmd_tryit_chips(self.daemon, {"checks": {}})
        fw.COMMANDS["tryit_stop"](self.daemon, {})
        self.store.data["phase"] = "done"
        self.daemon.events.clear()
        self.run_cmd()
        self.assertEqual(self.daemon.events, [])

    def test_window_after_finish(self):
        fw.observe_event(self.daemon, "onboarding", {"phase": "incomplete"})
        self.store.data["phase"] = "done"
        fw.observe_event(self.daemon, "onboarding", {"phase": "done"})
        self.clock.t += 599
        self.run_cmd()
        self.assertEqual(len(self.daemon.of("first_win")), 1)

    def test_no_win_after_ten_minutes(self):
        fw.observe_event(self.daemon, "onboarding", {"phase": "incomplete"})
        self.store.data["phase"] = "done"
        fw.observe_event(self.daemon, "onboarding", {"phase": "done"})
        self.clock.t += 601
        self.run_cmd()
        self.assertEqual(self.daemon.of("first_win"), [])
        self.assertEqual(self.store.data["winsCount"], 0)

    def test_already_done_at_start_is_not_a_fresh_finish(self):
        fw.observe_event(self.daemon, "onboarding", {"phase": "done"})   # first event seen is already done
        self.store.data["phase"] = "done"
        self.run_cmd()
        self.assertEqual(self.daemon.of("first_win"), [])

    def test_stale_arm_expires(self):
        fw.observe_command(self.daemon, "run", {"text": "x"})
        self.clock.t += fw.ARM_TTL_S + 1
        fw.observe_event(self.daemon, "exit", {"ok": True})
        self.assertEqual(self.daemon.of("first_win"), [])

    def test_time_to_win(self):
        t0 = int(T0)
        cases = [(t0 * 1000, t0 + 90, 90_000),                   # milliseconds
                 (t0, t0 + 90.4, 90_400),                        # seconds
                 ("2023-11-14T22:13:20+00:00", t0 + 3.2, 3_200),  # ISO
                 (None, 5.0, 0),
                 (t0 * 1000, t0 - 5, 0)]                         # never negative
        for welcome, now, ms in cases:
            with self.subTest(welcome=welcome):
                self.assertEqual(fw.time_to_win_ms({"welcomeShownAt": welcome}, now), ms)

    def test_only_tryit_and_first_win_are_ever_emitted(self):
        fw.COMMANDS["tryit_chips"](self.daemon, {"checks": FIX["personas"]["linux_power"]["checks"]})
        self.run_cmd()
        self.assertLessEqual({e for e, _ in self.daemon.events}, {"tryit", "first_win"})

    def test_memory_store_when_there_is_no_service(self):
        fw.reset_for_tests()
        with mock.patch.object(fw, "_store", lambda: fw._memory):
            fw._memory.data["welcomeShownAt"] = int(T0 * 1000)
            self.run_cmd(secs=3)
        self.assertEqual(self.daemon.of("first_win"), [{"id": "timer", "ms": 3000}])
        self.assertEqual(fw._memory.data["winsCount"], 1)


class HookTests(unittest.TestCase):
    """install_hooks sees runs and exits without touching nimbusd.py."""

    def setUp(self):
        fw.reset_for_tests()
        self.clock = Clock(T0)
        self.store = FakeStore(welcomeShownAt=int(T0 * 1000))
        self.out = []
        self.mod = types.ModuleType("nimbusd")
        self.mod.emit = lambda ev, data: self.out.append((ev, data))
        self.mod.Daemon = object

        class D:
            def __init__(s):
                s.started = []

            def start(s, o):
                s.started.append(o)

            def emit(s, ev, data):
                self.mod.emit(ev, data)
        self.daemon = D()
        for p in (mock.patch.object(fw, "_store", lambda: self.store), mock.patch.object(fw, "_clock", self.clock),
                  mock.patch.dict(sys.modules, {"nimbusd": self.mod})):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(fw.reset_for_tests)

    def test_run_then_exit_through_the_daemon_is_a_win(self):
        self.assertTrue(fw.install_hooks(self.daemon))
        self.daemon.start({"cmd": "run", "text": "Set a timer for ten seconds"})
        self.assertEqual(self.daemon.started[0]["text"], "Set a timer for ten seconds")   # the real start still ran
        self.clock.t += 20
        self.mod.emit("exit", {"ok": True, "ms": 5})
        evs = [e for e, _ in self.out]
        self.assertEqual(evs.count("first_win"), 1)
        self.assertIn(("first_win", {"id": "timer", "ms": 20000}), self.out)
        self.assertEqual(self.store.data["winsCount"], 1)

    def test_install_is_idempotent(self):
        fw.install_hooks(self.daemon)
        fw.install_hooks(self.daemon)
        self.daemon.start({"cmd": "run", "text": "x"})
        self.mod.emit("exit", {"ok": True})
        self.assertEqual(self.store.data["winsCount"], 1)
        self.assertEqual(len(self.out), 3)   # exit, first_win, tryit: once each

    def test_a_broken_observer_never_breaks_the_daemon(self):
        fw.install_hooks(self.daemon)
        with mock.patch.object(fw, "observe_event", side_effect=RuntimeError("boom")):
            self.mod.emit("exit", {"ok": True})
        self.assertEqual(self.out, [("exit", {"ok": True})])


# ---------------------------------------------------------------- StepTry.qml (offscreen, skipped without PySide6)

try:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window
    from PySide6.QtCore import QMetaObject, Qt, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    HAVE_QT = True
except Exception:  # noqa: BLE001
    HAVE_QT = False


def _js(v):
    return v.toVariant() if hasattr(v, "toVariant") else v


@unittest.skipUnless(HAVE_QT and (WIZ / "Look.qml").exists() and (WIZ / "StepFrame.qml").exists(), "PySide6 or the wizard kit missing")
class StepTryQmlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        for f in WIZ.glob("*.qml"):
            shutil.copy(f, d / f.name)
        q = (WIZ / "qmldir").read_text(encoding="utf-8")
        for n in ("SampleChip", "WinBanner"):
            if f"{n} 1.0" not in q:
                q += f"{n} 1.0 {n}.qml\n"
        (d / "qmldir").write_text(q, encoding="utf-8")
        (d / "Probe.qml").write_text(
            "import QtQuick\nStepTry {\n  property var log: []\n"
            "  onSend: function(c, p) { log = log.concat([{cmd: c, payload: p}]) }\n"
            "  onAdvance: log = log.concat([{cmd: 'advance', payload: {}}])\n}\n", encoding="utf-8")
        cls.dir = d
        cls.keep = []

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def make(self):
        eng = QQmlEngine()
        comp = QQmlComponent(eng, QUrl.fromLocalFile(str(self.dir / "Probe.qml")))
        obj = comp.create()
        self.assertIsNotNone(obj, comp.errorString())
        self.keep.append((eng, comp, obj))   # the engine must outlive the object
        return obj

    def sent(self, obj):
        return [(i["cmd"], i["payload"]) for i in (_js(obj.property("log")) or [])]

    def call(self, obj, name, *args):
        from PySide6.QtCore import Q_ARG
        QMetaObject.invokeMethod(obj, name, Qt.DirectConnection, *[Q_ARG("QVariant", a) for a in args])

    CHIPS = [{"id": "timer", "label": "Set a timer for ten seconds", "needs": [], "run": "Set a timer for ten seconds"}]

    def test_a_chip_runs_the_normal_run_command_for_real(self):
        obj = self.make()
        obj.setProperty("live", {"tryit": {"chips": self.CHIPS}})
        self.call(obj, "run", "timer", "Set a timer for ten seconds")
        (cmd, payload), = self.sent(obj)
        self.assertEqual(cmd, "run")
        self.assertEqual(payload["text"], "Set a timer for ten seconds")
        self.assertNotIn("mode", payload)   # no mode concept any more
        self.assertEqual(obj.property("runningId"), "timer")

    def test_only_one_run_at_a_time_and_blank_text_never_runs(self):
        obj = self.make()
        self.call(obj, "run", "custom", "   ")
        self.assertEqual(self.sent(obj), [])
        self.call(obj, "run", "timer", "Set a timer for ten seconds")
        self.call(obj, "run", "newtab", "Open a new tab")
        self.assertEqual(len(self.sent(obj)), 1)

    def test_success_comes_only_from_the_daemons_report(self):
        obj = self.make()
        self.call(obj, "run", "timer", "Set a timer for ten seconds")
        self.assertFalse(obj.property("won"))   # clicking is not winning
        obj.setProperty("live", {"tryit": {"chips": self.CHIPS, "last": {"n": 1, "id": "timer", "ok": True, "wins": 1}}})
        self.assertTrue(obj.property("won"))
        self.assertEqual(obj.property("runningId"), "")
        self.assertEqual(obj.property("doneId"), "timer")

    def test_failure_is_not_a_win(self):
        obj = self.make()
        self.call(obj, "run", "custom", "do a thing")
        obj.setProperty("live", {"tryit": {"chips": [], "last": {"n": 1, "id": "custom", "ok": False, "wins": 0}}})
        self.assertFalse(obj.property("won"))
        self.assertTrue(obj.property("failed"))
        self.assertEqual(obj.property("runningId"), "")

    def test_a_report_seen_before_the_step_opened_is_ignored(self):
        obj = self.make()
        obj.setProperty("live", {"tryit": {"chips": self.CHIPS, "last": {"n": 4, "id": "timer", "ok": True, "wins": 4}}})
        obj.setProperty("won", False)
        self.call(obj, "onShown")
        obj.setProperty("live", {"tryit": {"chips": self.CHIPS, "last": {"n": 4, "id": "timer", "ok": True, "wins": 4}}})
        self.assertFalse(obj.property("won"))
        self.assertEqual([c for c, _ in self.sent(obj)], ["tryit_chips"])
        obj.setProperty("live", {"tryit": {"chips": self.CHIPS, "last": {"n": 5, "id": "custom", "ok": True, "wins": 5}}})
        self.assertTrue(obj.property("won"))

    def test_hiding_stops_the_watch(self):
        obj = self.make()
        self.call(obj, "onHidden")
        self.assertEqual(self.sent(obj), [("tryit_stop", {})])

    def test_done_leaves_a_talk_hint_and_advances(self):
        obj = self.make()
        obj.setProperty("osName", "windows")
        self.call(obj, "finish")
        self.assertEqual(self.sent(obj), [("ui_set", {"key": "sessionHint", "value": "Press Ctrl+Alt+Space to talk"}), ("advance", {})])

    def test_wake_word_card_only_after_the_third_success(self):
        obj = self.make()
        obj.setProperty("won", True)
        obj.setProperty("localWins", 2)
        self.assertFalse(obj.property("offerWake"))
        obj.setProperty("localWins", 3)
        self.assertTrue(obj.property("offerWake"))
        self.call(obj, "answerWake", True)
        self.assertFalse(obj.property("offerWake"))
        self.assertEqual(self.sent(obj)[-1], ("ui_set", {"key": "alwaysOn", "value": True}))

    def test_wins_count_from_onboarding_state_too(self):
        obj = self.make()
        obj.setProperty("won", True)
        obj.setProperty("ob", {"winsCount": 3})
        self.assertTrue(obj.property("offerWake"))


class NoFakesTests(unittest.TestCase):
    def test_python_never_produces_a_result(self):
        src = (ROOT / "nimbus_onboarding/cmd_firstwins.py").read_text(encoding="utf-8")
        for banned in ('"card"', '"say"', '"result"', "dry-run", "dry_run"):
            self.assertNotIn(f"_emit(daemon, {banned}", src)
        for line in src.splitlines():
            if "_emit(" in line and "def _emit" not in line:
                self.assertTrue(any(f'"{ev}"' in line for ev in ("tryit", "first_win")), line)

    def test_qml_has_no_scripted_demo(self):
        s = (WIZ / "StepTry.qml").read_text(encoding="utf-8")
        self.assertIn('send("run"', s)
        self.assertNotIn("dry-run", s)
        self.assertNotIn("setTimeout", s)

    def test_qml_has_no_hex_literals_outside_look(self):
        import re
        for n in ("StepTry", "SampleChip", "WinBanner"):
            self.assertIsNone(re.search(r'"#[0-9a-fA-F]{3,8}"', (WIZ / f"{n}.qml").read_text(encoding="utf-8")), n)

    def test_qml_never_shows_the_time_to_win(self):
        for n in ("StepTry", "WinBanner"):
            s = (WIZ / f"{n}.qml").read_text(encoding="utf-8")
            self.assertNotIn("timeToWin", s)
            self.assertNotIn(".ms", s)


if __name__ == "__main__":
    unittest.main()
