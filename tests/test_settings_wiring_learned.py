"""Settings > Learned and > Widgets wiring (shell/settings_wiring/learned.js, widgets.js): inputs bind to the host's
properties, every output signal becomes the right daemon command. Plus the small daemon pieces added for them.
Offscreen Qt only.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_settings_wiring_learned
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.test_settings_entry import HAVE_QT, Scene, pump  # noqa: E402

SCENE = """
import QtQuick
import "%(shell_ui)s"
import "%(shell)s/settings_wiring/%(wiring)s.js" as W
Item {
    id: top
    width: 900; height: 1400
    property var sent: []
    property var said: []
    QtObject {
        id: ui
        objectName: "ui"
        property var learnedItems: []
        property var learnedStats: ({})
        property string learnedMsg: ""
        property var learnedReview: []
        property var learnedMacros: []
        property var widgetList: []
        property var widgetConfirm: null
        property var stickyNotes: []
        property string errorText: ""
        property bool widgetLayerVisible: true
        property bool saved: false
        function saveSettings() { saved = true }
        function toClient(m) { top.sent = top.sent.concat([JSON.stringify(m)]) }
        function send(t) { top.said = top.said.concat([t]) }
    }
    %(page)s { id: page; objectName: "page"; anchors.fill: parent }
    function fire(sig, json) { var a = JSON.parse(json); page[sig].apply(page, a) }
    function setHost(name, json) { ui[name] = JSON.parse(json) }
    Component.onCompleted: W.attach(ui, page, Qt)
}
"""


class Base(unittest.TestCase):
    wiring = page_name = ""

    def setUp(self):
        self.s = Scene(SCENE, wiring=self.wiring, page=self.page_name)
        self.page = self.s.find("page")
        self.ui = self.s.find("ui")

    def _list(self, name):
        v = self.s.root.property(name)
        v = v.toVariant() if hasattr(v, "toVariant") else v
        return v

    def sent(self):
        return [json.loads(x) for x in self._list("sent")]

    def fire(self, sig, *args):
        from PySide6.QtCore import Q_ARG, QMetaObject, Qt as QtC
        self.s.root.setProperty("sent", [])
        QMetaObject.invokeMethod(self.s.root, "fire", QtC.DirectConnection, Q_ARG("QVariant", sig), Q_ARG("QVariant", json.dumps(list(args))))
        pump(0.05)
        return self.sent()

    def host(self, **kw):
        from PySide6.QtCore import Q_ARG, QMetaObject, Qt as QtC
        for k, v in kw.items():
            QMetaObject.invokeMethod(self.s.root, "setHost", QtC.DirectConnection, Q_ARG("QVariant", k), Q_ARG("QVariant", json.dumps(v)))
        pump(0.1)

    def prop(self, name):
        v = self.page.property(name)
        return v.toVariant() if hasattr(v, "toVariant") else v


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class LearnedWiring(Base):
    wiring, page_name = "learned", "LearnedPage"

    def test_attach_requests_data(self):
        sent = self.sent()
        self.assertIn({"cmd": "learn", "op": "list", "limit": 200}, sent)
        self.assertIn({"cmd": "learn", "op": "stats"}, sent)
        self.assertIn({"cmd": "learn", "op": "review"}, sent)
        self.assertIn({"cmd": "macro", "op": "list"}, sent)

    def test_inputs_bind(self):
        self.host(learnedItems=[{"id": "a", "kind": "fact", "status": "active", "trust": 4, "conf": 0.8, "text": "dog is Rex", "source": "voice"}],
                  learnedReview=[{"id": "q1", "draft": {"kind": "rule", "text": "never mute", "scope": "global"}, "state": "pending",
                                  "reason": "seen twice", "provenance": {"trust": 1}},
                                 {"id": "a", "draft": {"kind": "fact", "text": "dup"}, "state": "x"}],
                  learnedStats={"mode": "observe", "undo_depth": 3, "redo_depth": 1},
                  learnedMacros=[{"id": "invoice", "name": "invoice", "steps": 4}])
        items = self.prop("items")
        self.assertEqual([i["id"] for i in items], ["a", "q1"])
        self.assertAlmostEqual(items[0]["trust"], 1.0)
        self.assertAlmostEqual(items[0]["confidence"], 0.8)
        self.assertEqual(items[1]["status"], "quarantine")
        self.assertEqual(self.prop("mode"), "observe")
        self.assertEqual((self.prop("undoDepth"), self.prop("redoDepth")), (3, 1))
        self.assertEqual(self.prop("macros")[0]["name"], "invoice")
        self.assertEqual(self.prop("error"), "")
        self.host(learnedMsg="Undone.")
        self.assertEqual(self.prop("error"), "")
        self.host(learnedMsg="learning is off")
        self.assertEqual(self.prop("error"), "learning is off")

    def test_learn_signals(self):
        self.assertIn({"cmd": "learn", "op": "edit", "id": "a", "text": "new"}, self.fire("learn", "edit", {"id": "a", "text": "new"}))
        self.assertIn({"cmd": "learn", "op": "forget", "id": "a"}, self.fire("learn", "forget", {"id": "a"}))
        self.assertIn({"cmd": "learn", "op": "undo", "n": 1}, self.fire("learn", "undo", {}))
        self.assertIn({"cmd": "learn", "op": "redo"}, self.fire("learn", "redo", {}))
        sent = self.fire("learn", "review", {"id": "q", "decision": "approve"})
        self.assertIn({"cmd": "learn", "op": "accept", "id": "q"}, sent)
        self.assertIn({"cmd": "learn", "op": "review"}, sent)    # the queue is refreshed after a decision
        self.assertIn({"cmd": "learn", "op": "reject", "id": "q"}, self.fire("learn", "review", {"id": "q", "decision": "reject"}))
        self.assertIn({"cmd": "learn", "op": "purge_all", "confirmed": True}, self.fire("learn", "purge", {"scope": "all"}))

    def test_mode_macro_retry(self):
        self.assertIn({"cmd": "learn", "op": "mode", "mode": "off"}, self.fire("setMode", "off"))
        self.assertIn({"cmd": "macro", "op": "rename", "id": "x", "name": "y"}, self.fire("macro", "rename", {"id": "x", "name": "y"}))
        self.assertIn({"cmd": "macro", "op": "delete", "id": "x"}, self.fire("macro", "delete", {"id": "x"}))
        self.fire("macro", "run", {"id": "invoice"})
        self.assertEqual(self._list("said"), ["run macro invoice"])
        self.assertIn({"cmd": "learn", "op": "list", "limit": 200}, self.fire("retry"))


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class WidgetsWiring(Base):
    wiring, page_name = "widgets", "WidgetsPage"

    def test_attach_requests_data(self):
        sent = self.sent()
        self.assertIn({"cmd": "widget_list"}, sent)
        self.assertIn({"cmd": "sticky", "op": "list"}, sent)

    def test_inputs_bind(self):
        self.host(widgetList=[{"id": "clock", "name": "Clock", "visible": True, "broken": False, "x": 10, "y": 20, "w": 240, "h": 120},
                              {"id": "sys", "name": "System", "visible": False, "broken": False, "x": 0, "y": 0, "w": 200, "h": 100}],
                  stickyNotes=[{"id": "n1", "text": "milk", "color": "blue", "pinned": True, "items": [{"t": "eggs", "done": False}], "pos": {"x": 5, "y": 6}}],
                  widgetLayerVisible=False, errorText="oops")
        w = self.prop("widgets")
        self.assertEqual([(x["id"], x["enabled"]) for x in w], [("clock", True), ("sys", False)])
        self.assertEqual(w[0]["pos"], {"x": 10, "y": 20})
        self.assertEqual(w[0]["size"], {"w": 240, "h": 120})
        n = self.prop("stickies")[0]
        self.assertEqual((n["tint"], n["pinned"], n["checklist"][0]["t"]), ("blue", True, "eggs"))
        self.assertFalse(self.prop("layerVisible"))
        self.assertEqual(self.prop("error"), "oops")

    def test_all_seven_colours_and_titles_come_through(self):
        cols = ["yellow", "orange", "pink", "purple", "blue", "green", "grey"]
        self.host(stickyNotes=[{"id": "n%d" % i, "title": "T%d" % i, "text": "", "color": c, "pinned": False, "items": []} for i, c in enumerate(cols)])
        got = self.prop("stickies")
        self.assertEqual([n["tint"] for n in got], cols)
        self.assertEqual([n["title"] for n in got], ["T%d" % i for i in range(7)])

    def test_confirm_shows_and_answers(self):
        ask = {"token": "c1", "id": "clock", "kind": "delete", "prompt": "Delete the widget?"}
        self.host(widgetConfirm=ask)
        self.assertEqual(self.prop("confirmAsk")["token"], "c1")
        self.assertIn("Delete the widget?", self.s.shown_texts())
        self.assertIn({"cmd": "widget_answer", "token": "c1", "ok": True}, self.fire("answer", "c1", True))
        self.assertIn({"cmd": "widget_answer", "token": "c1", "ok": False}, self.fire("answer", "c1", False))
        self.host(widgetConfirm={"token": "c2", "id": "x", "kind": "action", "prompt": "run?"})
        self.assertIsNone(self.prop("confirmAsk"))     # action confirmations are not this page's

    def test_signals(self):
        self.assertIn({"cmd": "widget_show", "id": "clock"}, self.fire("widgetSet", "clock", True))
        self.assertIn({"cmd": "widget_hide", "id": "clock"}, self.fire("widgetSet", "clock", False))
        self.assertIn({"cmd": "widget_move", "id": "clock", "x": 30, "y": 40}, self.fire("move", "clock", {"x": 30, "y": 40}))
        self.assertIn({"cmd": "widget_resize", "id": "clock", "w": 300, "h": 150}, self.fire("resize", "clock", {"w": 300, "h": 150}))
        self.assertIn({"cmd": "sticky", "op": "new"}, [{k: v for k, v in m.items() if v is not None} for m in self.fire("sticky", {"op": "new"})])
        s = self.fire("sticky", {"op": "tint", "id": "n1", "tint": "neutral3"})     # the page's older tint names still map
        self.assertIn({"cmd": "sticky", "op": "tint", "id": "n1", "color": "purple"}, s)
        for c in ("yellow", "orange", "pink", "purple", "blue", "green", "grey"):   # all seven daemon colours round-trip
            self.assertIn({"cmd": "sticky", "op": "tint", "id": "n1", "color": c}, self.fire("sticky", {"op": "tint", "id": "n1", "tint": c}))
        self.assertIn({"cmd": "sticky", "op": "title", "id": "n1", "title": "Shopping"},
                      self.fire("sticky", {"op": "title", "id": "n1", "title": "Shopping"}))
        self.assertIn({"cmd": "sticky", "op": "item", "id": "n1", "index": 0, "done": True}, self.fire("sticky", {"op": "item", "id": "n1", "index": 0, "done": True}))
        self.assertIn({"cmd": "sticky", "op": "add_item", "id": "n1", "text": "jam"}, self.fire("sticky", {"op": "add_item", "id": "n1", "text": "jam"}))
        self.assertIn({"cmd": "sticky", "op": "delete", "id": "n1"}, self.fire("sticky", {"op": "delete", "id": "n1"}))
        self.host(errorText="bad")
        self.fire("dismissError")
        self.assertEqual(self.ui.property("errorText"), "")
        self.fire("layerToggled", False)
        self.assertFalse(self.ui.property("widgetLayerVisible"))
        self.assertTrue(self.ui.property("saved"))      # the switch is kept in the host's settings


class DaemonSide(unittest.TestCase):
    def test_sticky_ui_command(self):
        import stickies
        old = stickies.PATH
        stickies.PATH = os.path.join(tempfile.mkdtemp(), "stickies.json")
        out = []
        emit = lambda ev, d: out.append((ev, d))  # noqa: E731
        try:
            stickies.ui_command({"op": "new", "color": "blue"}, emit)
            nid = out[-1][1]["notes"][0]["id"]
            stickies.ui_command({"op": "text", "id": nid, "text": "milk"}, emit)
            stickies.ui_command({"op": "add_item", "id": nid, "text": "eggs"}, emit)
            stickies.ui_command({"op": "item", "id": nid, "index": 0, "done": True}, emit)
            stickies.ui_command({"op": "pin", "id": nid, "pinned": True}, emit)
            stickies.ui_command({"op": "move", "id": nid, "pos": {"x": 12, "y": 34}}, emit)
            stickies.ui_command({"op": "title", "id": nid, "title": "  Groceries "}, emit)
            ev, d = out[-1]
            self.assertEqual(ev, "stickies")
            n = d["notes"][0]
            self.assertEqual((n["text"], n["color"], n["pinned"], n["pos"]), ("milk", "blue", True, {"x": 12, "y": 34}))
            self.assertEqual(n["title"], "Groceries")
            self.assertEqual(n["items"], [{"t": "eggs", "done": True}])
            stickies.ui_command({"op": "delete", "id": nid}, emit)
            self.assertEqual(out[-1][1]["notes"], [])
        finally:
            stickies.PATH = old

    def test_macro_ui_command(self):
        import macros
        old = macros.PATH
        macros.PATH = os.path.join(tempfile.mkdtemp(), "macros.json")
        out = []
        emit = lambda ev, d: out.append((ev, d))  # noqa: E731
        try:
            macros._save({"macros": {"invoice": {"steps": [{"do": "click"}], "request": "r", "at": "2026-01-01"}}})
            macros.ui_command({"op": "list"}, emit)
            self.assertEqual(out[-1][1]["macros"][0]["steps"], 1)
            macros.ui_command({"op": "rename", "id": "invoice", "name": "Bill Run"}, emit)
            self.assertEqual([m["id"] for m in out[-1][1]["macros"]], ["bill run"])
            macros.ui_command({"op": "delete", "id": "bill run"}, emit)
            self.assertEqual(out[-1][1]["macros"], [])
        finally:
            macros.PATH = old

    def test_learn_stats_depth_and_purge_all(self):
        from learning.core import Draft, Kind
        from learning.testing import temp_learner, user_ctx
        with temp_learner() as L:
            v = L.propose(user_ctx(L, "my dog is called Rex"), Draft(Kind.fact, "my dog is called Rex", "", {"value": "Rex"}, "global", "test"))
            self.assertTrue(v.item_id)
            self.assertGreaterEqual(L.command("stats")["undo_depth"], 1)
            with self.assertRaises(PermissionError):
                L.command("purge_all")
            self.assertGreaterEqual(L.command("purge_all", confirmed=True), 1)
            self.assertEqual(L.command("list"), [])


if __name__ == "__main__":
    unittest.main()
