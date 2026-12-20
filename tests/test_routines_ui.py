"""Settings > Routines: the daemon side (routines_ui.py) and the page + wiring (RoutinesPage.qml, settings_wiring2/routines.js).
Offscreen Qt only; no window, mic, camera or network. The scheduler is a fake engine.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_routines_ui
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import routines  # noqa: E402
import routines_ui as RU  # noqa: E402
from tests.test_settings_entry import HAVE_QT, Scene, pump, walk  # noqa: E402


class FakeStore:
    def __init__(self):
        self.jobs = {}

    def get(self, jid):
        return self.jobs.get(jid)


class FakeEngine:
    def __init__(self):
        self.store = FakeStore()
        self.n = 0
        self.deleted = []

    def add(self, job):
        self.n += 1
        job.id = f"j{self.n}"
        self.store.jobs[job.id] = job
        return job

    def delete(self, jid):
        self.deleted.append(jid)
        self.store.jobs.pop(jid, None)
        return True


class Daemon(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(routines, "PATH", os.path.join(tmp.name, "routines.json"))
        p.start()
        self.addCleanup(p.stop)
        self.eng = FakeEngine()
        self.events = []

    def op(self, **o):
        o.setdefault("op", "save")
        RU.handle(o, lambda ev, d: self.events.append((ev, d)), resolver=lambda s: ("x", [{"do": "open"}]),
                  run=lambda t: self.events.append(("RUN", t)), engine=self.eng)
        ev, d = [e for e in self.events if e[0] == "routines_state"][-1]
        return d

    def test_save_list_edit_rename(self):
        st = self.op(name="Start Work", phrases="Begin, get to work", steps=["open spotify", "turn on do not disturb"])
        self.assertEqual(st["error"], "")
        r = st["routines"][0]
        self.assertEqual((r["name"], r["phrases"], r["steps"]), ("start work", ["begin", "get to work"], ["open spotify", "turn on do not disturb"]))
        self.assertIn("All steps are instant", st["notice"])
        self.assertIsNotNone(routines.find("begin"))          # the real finder sees it
        st = self.op(old="start work", name="workday", phrases=[], steps=["open slack"])
        self.assertEqual([x["name"] for x in st["routines"]], ["workday"])
        self.assertEqual(st["routines"][0]["steps"], ["open slack"])

    def test_checks(self):
        self.assertIn("name", self.op(name="", steps=["open x"])["error"])
        self.assertIn("at least one", self.op(name="a", steps=["  ", ""])["error"])
        self.assertIn("routine commands", self.op(name="a", steps=["delete the focus routine"])["error"])
        self.op(name="a", steps=["open x"])
        self.assertIn("already a routine", self.op(name="a", steps=["open y"])["error"])
        self.assertIn("already runs", self.op(name="b", phrases=["a"], steps=["open y"])["error"])
        self.assertIn("No routine called", self.op(old="zzz", name="c", steps=["open y"])["error"])
        self.assertIn("20 steps", self.op(name="big", steps=["open x"] * 21)["error"])
        self.assertEqual([r["name"] for r in self.op(op="list")["routines"]], ["a"])

    def test_duplicate(self):
        self.op(name="focus", phrases=["deep work"], steps=["mute the mic"])
        st = self.op(op="duplicate", name="focus")
        self.assertEqual([r["name"] for r in st["routines"]], ["focus", "focus copy"])
        copy = st["routines"][1]
        self.assertEqual((copy["steps"], copy["phrases"], copy["scheduled"]), (["mute the mic"], [], False))
        self.assertEqual(self.op(op="duplicate", name="focus")["routines"][-1]["name"], "focus copy 2")

    def test_delete_needs_confirmation(self):
        self.op(name="focus", steps=["mute the mic"])
        st = self.op(op="delete", name="focus")            # no confirm hook, not confirmed: kept
        self.assertEqual(len(st["routines"]), 1)
        st = self.op(op="delete", name="focus", confirmed=True)
        self.assertEqual(st["routines"], [])
        self.assertEqual(routines.load(), {})

    def test_run_answers_then_starts(self):
        self.op(name="focus", steps=["mute the mic"])
        self.events.clear()
        self.op(op="run", name="focus")
        self.assertEqual([e[0] for e in self.events], ["routines_state", "RUN"])
        self.assertEqual(self.events[-1][1], "run focus routine")
        self.events.clear()
        self.assertIn("No routine", self.op(op="run", name="nope")["error"])
        self.assertNotIn("RUN", [e[0] for e in self.events])

    def test_schedule_makes_and_replaces_a_job(self):
        st = self.op(name="morning", steps=["open slack"], schedule="every weekday at 8am")
        self.assertEqual(st["error"], "")
        job = self.eng.store.jobs["j1"]
        self.assertEqual(job.request, "run morning routine")
        r = st["routines"][0]
        self.assertTrue(r["scheduled"])
        self.assertEqual(r["schedule"], "every weekday at 8am")
        self.assertIn("weekday", r["schedule_text"].lower())
        # same schedule, same name: the job stays
        self.op(old="morning", name="morning", steps=["open slack", "open mail"], schedule="every weekday at 8am")
        self.assertEqual(self.eng.n, 1)
        # a new time: the old job goes, a new one comes
        self.op(old="morning", name="morning", steps=["open slack"], schedule="every day at 7am")
        self.assertEqual((self.eng.n, self.eng.deleted), (2, ["j1"]))
        # schedule cleared
        st = self.op(old="morning", name="morning", steps=["open slack"], schedule="")
        self.assertEqual((self.eng.deleted, st["routines"][0]["scheduled"]), (["j1", "j2"], False))
        # deleting removes the job
        self.op(old="morning", name="morning", steps=["open slack"], schedule="at 9pm")
        self.op(op="delete", name="morning", confirmed=True)
        self.assertEqual(self.eng.deleted[-1], "j3")

    def test_bad_schedule_saves_nothing(self):
        st = self.op(name="x", steps=["open slack"], schedule="whenever the moon is full xyz")
        self.assertTrue(st["error"])
        self.assertEqual(routines.load(), {})
        self.assertEqual(self.eng.n, 0)

    def test_voice_edit_keeps_the_schedule(self):
        self.op(name="morning", steps=["open slack"], schedule="every day at 7am")
        routines.apply({"op": "create", "name": "morning", "steps": ["open mail"]}, [], lambda s: None, lambda s: True)
        rt = routines.load()["morning"]
        self.assertEqual((rt["steps"], rt["schedule"], rt["job"]), (["open mail"], "every day at 7am", "j1"))

    def test_voice_delete_and_rename_drop_the_job(self):
        import scheduler
        self.assertEqual(self.op(name="morning", steps=["open slack"], schedule="every day at 7am")["error"], "")
        with mock.patch.object(scheduler.SCHED, "engine", self.eng):
            routines.apply({"op": "rename", "name": "morning", "new": "dawn"}, [], lambda s: None, lambda s: True)
        rt = routines.load()["dawn"]
        self.assertNotIn("job", rt)
        self.assertNotIn("schedule", rt)
        self.assertEqual(self.eng.deleted, ["j1"])
        self.assertEqual(self.op(name="dawn", old="dawn", steps=["open slack"], schedule="every day at 7am")["error"], "")
        with mock.patch.object(scheduler.SCHED, "engine", self.eng):
            routines.apply({"op": "delete", "name": "dawn"}, [], lambda s: None, lambda s: True)
        self.assertEqual(self.eng.deleted, ["j1", "j2"])
        self.assertEqual(routines.load(), {})

    def test_no_scheduler(self):
        with mock.patch.object(RU, "_engine", return_value=None):
            st = RU.save({"name": "x", "steps": ["open slack"], "schedule": "every day at 7am"})
        self.assertIn("scheduler", st["error"])
        self.assertFalse(st["can_schedule"])


SCENE = """
import QtQuick
import "%(shell_ui)s"
import "%(shell)s/settings_wiring2/routines.js" as W
Item {
    id: top
    width: 900; height: 1400
    property var sent: []
    QtObject {
        id: ui
        objectName: "ui"
        property var obLive: ({})
        function toClient(m) { top.sent = top.sent.concat([JSON.stringify(m)]) }
    }
    RoutinesPage { id: page; objectName: "page"; anchors.fill: parent }
    function setHost(json) { ui.obLive = JSON.parse(json) }
    Component.onCompleted: W.attach(ui, page, Qt)
}
"""

STATE = {"routines_state": {"routines": [
    {"name": "start work", "phrases": ["begin"], "steps": ["open spotify", "open slack"], "schedule": "every weekday at 8am",
     "schedule_text": "Every weekday at 8:00 am", "scheduled": True, "created": 1, "sensitive": False},
    {"name": "wind down", "phrases": [], "steps": ["lock the screen"], "schedule": "", "schedule_text": "", "scheduled": False,
     "created": 2, "sensitive": False}],
    "can_schedule": True, "max_routines": 40, "max_steps": 20, "notice": "", "error": "", "saved": ""}}


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class Page(unittest.TestCase):
    def setUp(self):
        self.s = Scene(SCENE)
        self.page = self.s.find("page")

    def sent(self):
        v = self.s.root.property("sent")
        v = v.toVariant() if hasattr(v, "toVariant") else v
        return [json.loads(x) for x in v]

    def host(self, d):
        from PySide6.QtCore import Q_ARG, QMetaObject, Qt as QtC
        QMetaObject.invokeMethod(self.s.root, "setHost", QtC.DirectConnection, Q_ARG("QVariant", json.dumps(d)))
        pump(0.1)

    def call(self, obj, fn, *args):
        from PySide6.QtCore import Q_ARG, QMetaObject, Qt as QtC
        QMetaObject.invokeMethod(obj, fn, QtC.DirectConnection, *[Q_ARG("QVariant", a) for a in args])
        pump(0.05)

    def click(self, name):
        from PySide6.QtCore import QMetaObject
        it = self.s.find(name)
        self.assertIsNotNone(it, name)
        self.s.root.setProperty("sent", [])
        QMetaObject.invokeMethod(it, "click")
        pump(0.05)
        return self.sent()

    def test_attach_asks_for_the_list_and_shows_rows(self):
        self.assertIn({"cmd": "routines", "op": "list"}, self.sent())
        self.host(STATE)
        self.assertIsNotNone(self.s.find("routineRow_start work"))
        texts = self.s.shown_texts()
        self.assertIn("start work", texts)
        self.assertTrue(any("2 steps" in t and "begin" in t and "Every weekday" in t for t in texts), texts)

    def test_run_duplicate_signals(self):
        self.host(STATE)
        self.assertEqual(self.click("routineRun_wind down"), [{"cmd": "routines", "op": "run", "name": "wind down"}])
        self.assertEqual(self.click("routineCopy_start work"), [{"cmd": "routines", "op": "duplicate", "name": "start work"}])

    def test_delete_goes_through_the_dialog(self):
        from PySide6.QtCore import QMetaObject
        self.host(STATE)
        self.assertEqual(self.click("routineDelete_wind down"), [])      # nothing sent before the dialog is accepted
        dlg = next(i for i in walk(self.s.root) if i.property("confirmText") == "Delete routine")
        self.assertTrue(dlg.property("shown"))
        self.s.root.setProperty("sent", [])
        QMetaObject.invokeMethod(dlg, "accepted")
        pump(0.05)
        self.assertEqual(self.sent(), [{"cmd": "routines", "op": "delete", "name": "wind down", "confirmed": True}])

    def test_new_routine_saves_ordered_steps(self):
        self.host(STATE)
        self.click("routineNew")
        self.assertTrue(self.page.property("editing"))
        self.s.find("routineName").setProperty("text", "Focus")
        self.s.find("routinePhrases").setProperty("text", "deep work, heads down")
        self.s.find("routineSchedule").setProperty("text", "every day at 9am")
        self.call(self.page, "setStep", 0, "turn on do not disturb")
        self.call(self.page, "addStep")
        self.call(self.page, "setStep", 1, "open obsidian")
        self.call(self.page, "addStep")                    # an empty last step is dropped on save
        self.call(self.page, "moveStep", 1, -1)
        self.assertEqual(self.click("routineSave"), [{"cmd": "routines", "op": "save", "old": "", "name": "Focus",
            "phrases": "deep work, heads down", "steps": ["open obsidian", "turn on do not disturb"], "schedule": "every day at 9am"}])
        # an answer without an error closes the editor; with one it stays
        self.host({"routines_state": dict(STATE["routines_state"], error="There is already a routine called focus.")})
        self.assertTrue(self.page.property("editing"))
        self.click("routineSave")
        self.host({"routines_state": dict(STATE["routines_state"], notice="Saved focus.")})
        self.assertFalse(self.page.property("editing"))

    def test_edit_prefills_and_sends_old_name(self):
        self.host(STATE)
        self.click("routineEdit_start work")
        self.assertEqual(self.s.find("routineName").property("text"), "start work")
        self.assertEqual(self.s.find("routinePhrases").property("text"), "begin")
        self.assertEqual(self.s.find("routineSchedule").property("text"), "every weekday at 8am")
        self.assertEqual(self.s.find("routineStep_1").property("text"), "open slack")
        m = self.click("routineSave")[0]
        self.assertEqual((m["op"], m["old"], m["name"], m["steps"]), ("save", "start work", "start work", ["open spotify", "open slack"]))

    def test_empty_form_is_refused_locally(self):
        self.host(STATE)
        self.click("routineNew")
        self.assertEqual(self.click("routineSave"), [])
        self.assertIn("name", self.page.property("localError").lower())


if __name__ == "__main__":
    unittest.main()
