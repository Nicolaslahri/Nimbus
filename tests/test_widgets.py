import copy
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import widget_expr as ex
import widget_sources as src
import widgets as W


class Fake:
    """Stand-ins for what the daemon gives the sources (so no player, calendar or timers are touched)."""

    def __init__(self):
        self.playing = {"card": {"title": "Song", "artist": "Band", "art": "", "pos": 30, "len": 120, "playing": True,
                                 "player": "spotify"}}
        self.timers = []
        self.notes = ["third", "second", "first"]
        self.events = []

    def ctx(self, opener=None):
        def np():
            if self.playing is None:
                raise RuntimeError("nothing is playing")
            return self.playing
        return src.Context(now_playing=np, timer_items=lambda: list(self.timers),
                           calendar_events=lambda a, b: list(self.events), read_notes=lambda n: self.notes[:n], opener=opener)


class Expr(unittest.TestCase):
    def test_paths_and_arithmetic(self):
        sc = {"a": {"b": [10, {"c": 5}]}, "n": 4}
        self.assertEqual(ex.evaluate("a.b[1].c * 2 + n", sc), 14)
        self.assertEqual(ex.evaluate("a.b.0", sc), 10)
        self.assertIsNone(ex.evaluate("a.nope.deeper", sc))
        self.assertIsNone(ex.evaluate("n / 0", sc))
        self.assertTrue(ex.truthy(ex.evaluate("n > 3 && !(n == 5)", sc)))

    def test_filters_and_templates(self):
        sc = {"s": {"cpu": 41.6, "t": 125}, "e": ""}
        self.assertEqual(ex.render_text("CPU {{ s.cpu | round }}%", sc), "CPU 42%")
        self.assertEqual(ex.render_text("{{ s.t | duration }}", sc), "2:05")
        self.assertEqual(ex.render_text("{{ e | default:\"none\" }}", sc), "none")
        self.assertEqual(ex.render_text("{{ s.cpu > 40 | yesno:\"hot\":\"ok\" }}", sc), "hot")
        self.assertEqual(ex.render_value("{{ s.cpu }}", sc), 41.6)
        self.assertEqual(ex.render_text("{{ missing }}", sc), "")

    def test_no_code_execution(self):
        for bad in ("{{ a.upper() }}", "{{ __import__('os') }}", "{{ a | nosuchfilter }}", "{{ 1 +", "{{ a.__class__ }}x}}"):
            with self.assertRaises(ex.ExprError, msg=bad):
                ex.compile_template(bad)
        # attributes of Python objects are unreachable: only dict keys and list items
        self.assertIsNone(ex.evaluate("s.upper", {"s": "abc"}))
        self.assertIsNone(ex.evaluate("d.__class__", {"d": {}}))

    def test_time_format_without_platform_flags(self):
        t = time.mktime((2026, 3, 5, 9, 7, 0, 0, 0, -1))
        self.assertEqual(ex.fmt_time(t, "%-d/%-m %-I:%M"), "5/3 9:07")
        self.assertEqual(ex.fmt_time("junk", "%H"), "")

    def test_limits(self):
        with self.assertRaises(ex.ExprError):
            ex.compile_template("{{ " + "(" * 40 + "1" + ")" * 40 + " }}")
        with self.assertRaises(ex.ExprError):
            ex.compile_template("{{ " + "1+" * 300 + "1 }}")


def good(**over):
    spec = copy.deepcopy(W.TEMPLATES["now-playing"])
    spec.update(over)
    return spec


class Validate(unittest.TestCase):
    def test_every_shipped_template_is_valid(self):
        for name, t in W.TEMPLATES.items():
            spec, errs = W.validate_spec(t)
            self.assertEqual(errs, [], name)
            self.assertEqual(spec["version"], 1)

    def errors(self, raw):
        return W.validate_spec(raw)[1]

    def test_rejects_mistakes_in_plain_words(self):
        base = copy.deepcopy(W.TEMPLATES["clock"])
        self.assertTrue(any("id" in e for e in self.errors({**base, "id": "Bad Id!"})))
        self.assertTrue(any("version" in e for e in self.errors({**base, "version": 9})))
        self.assertTrue(any("layer" in e for e in self.errors({**base, "layer": "top"})))
        b = copy.deepcopy(base)
        b["root"]["children"][0]["text"] = "{{ nosuch.time }}"
        self.assertTrue(any("unknown name 'nosuch'" in e for e in self.errors(b)))
        b = copy.deepcopy(base)
        b["root"]["children"][0]["text"] = "{{ clock.time | wiggle }}"
        self.assertTrue(any("wiggle" in e for e in self.errors(b)))
        b = copy.deepcopy(base)
        b["root"]["children"][0]["type"] = "iframe"
        self.assertTrue(self.errors(b))
        self.assertTrue(self.errors({"id": "x"}))          # no root
        self.assertTrue(self.errors("not an object"))

    def test_button_needs_a_real_action(self):
        b = good()
        b["root"]["children"][-1]["children"][0]["action"] = "ghost"
        self.assertTrue(any("ghost" in e for e in self.errors(b)))

    def test_nesting_and_size_limits(self):
        node = {"type": "text", "text": "x"}
        for _ in range(12):
            node = {"type": "column", "children": [node]}
        self.assertTrue(any("deeper" in e for e in self.errors({"id": "deep", "root": node})))
        wide = {"type": "column", "children": [{"type": "text", "text": "x"}] * 250}
        self.assertTrue(any("nodes" in e for e in self.errors({"id": "wide", "root": wide})))

    def test_private_data_cannot_reach_the_network_through_an_image(self):
        s = {"id": "leak", "sources": {"nt": {"type": "notes"}},
             "root": {"type": "image", "src": "https://example.com/p?q={{ nt.latest }}"}}
        self.assertTrue(any("private data" in e for e in self.errors(s)))
        s["sources"] = {"clk": {"type": "clock"}}
        s["root"]["src"] = "https://example.com/{{ clk.time }}.png"
        self.assertEqual(self.errors(s), [])

    def test_http_source_address_is_fixed_text(self):
        s = {"id": "h", "sources": {"w": {"type": "http_json", "url": "https://example.com/{{ vars.x }}"}},
             "root": {"type": "text", "text": "x"}}
        self.assertTrue(self.errors(s))
        s["sources"]["w"]["url"] = "ftp://example.com/x"
        self.assertTrue(self.errors(s))

    def test_source_intervals_are_clamped(self):
        spec, errs = W.validate_spec({"id": "c", "sources": {"w": {"type": "http_json", "url": "https://example.com/x", "every": 0.01},
                                                              "k": {"type": "clock", "every": 0}},
                                      "root": {"type": "text", "text": "x"}})
        self.assertEqual(errs, [])
        self.assertEqual(spec["sources"]["w"]["every"], 10)
        self.assertEqual(spec["sources"]["k"]["every"], 1)

    def test_colors_and_sizes(self):
        s = {"id": "c", "style": {"accent": "#zzz"}, "size": {"w": 99999, "h": 1}, "root": {"type": "text", "text": "x"}}
        spec, errs = W.validate_spec(s)
        self.assertTrue(any("color" in e for e in errs))
        s["style"]["accent"] = "violet"
        spec, errs = W.validate_spec(s)
        self.assertEqual((spec["size"]["w"], spec["size"]["h"]), (1600, 40))


class Render(unittest.TestCase):
    def frame(self, tpl, data, vars_=None):
        spec, errs = W.validate_spec(W.TEMPLATES[tpl])
        self.assertEqual(errs, [])
        return W.render_frame(spec, data, vars_ or {})

    def test_progress_fraction_and_text(self):
        f = self.frame("system", {"sys": {"cpu": 50, "ram": 25, "ram_used_gb": 4, "ram_total_gb": 16, "disk": 90, "disk_free_gb": 100}})
        kids = f["root"]["children"]
        self.assertEqual(kids[0]["label"], "CPU  50%")
        self.assertAlmostEqual(kids[0]["fraction"], 0.5)
        self.assertEqual(kids[1]["label"], "RAM  4 / 16 GB")

    def test_when_hides_and_list_expands(self):
        f = self.frame("now-playing", {"np": {"active": False, "playing": False, "title": ""}})
        types = [c["type"] for c in f["root"]["children"]]
        self.assertEqual(types, ["text", "row"])           # artist and bar are hidden when nothing plays
        self.assertEqual(f["root"]["children"][0]["text"], "Nothing playing")
        f = self.frame("timers", {"tm": {"items": [{"label": "tea", "remaining": 90, "progress": 0.5}] * 2}})
        lst = f["root"]["children"][0]
        self.assertEqual(len(lst["children"]), 2)
        self.assertEqual(lst["children"][0]["children"][0]["text"], "tea  ·  1:30")
        f = self.frame("timers", {"tm": {"items": []}})
        self.assertEqual(f["root"]["children"][0]["children"][0]["text"], "No timers running")

    def test_frame_is_bounded(self):
        spec, _ = W.validate_spec({"id": "big", "sources": {"nt": {"type": "notes"}},
                                   "root": {"type": "list", "items": "nt.items", "limit": 50,
                                            "item": {"type": "column", "children": [{"type": "text", "text": "{{ it }}"}] * 12}}})
        f = W.render_frame(spec, {"nt": {"items": ["x"] * 100}}, {})
        count = []

        def walk(n):
            count.append(1)
            for c in n.get("children", []):
                walk(c)
        walk(f["root"])
        self.assertLessEqual(len(count), W.MAX_FRAME_NODES)


QML_OK = """import QtQuick
import QtQuick.Layouts

Item {
    id: root
    property var widget: null
    readonly property var sys: widget ? widget.data.sys : null
    Rectangle { anchors.fill: parent; color: Qt.rgba(0, 0, 0, 0.3)
        Text { text: root.sys ? root.sys.cpu + "%" : ""; color: "white" }
        MouseArea { anchors.fill: parent; onClicked: widget.act("go") }
    }
    Timer { interval: 1000; running: true; repeat: true }
}
"""


class QmlSandbox(unittest.TestCase):
    def test_a_plain_widget_passes(self):
        self.assertEqual(W.check_qml(QML_OK), [])

    def blocked(self, body, imports="import QtQuick\n"):
        return W.check_qml(imports + "Item {\n" + body + "\n}\n")

    def test_dangerous_things_are_refused(self):
        cases = [
            ("Image { source: \"x\" }", "not allowed"),
            ("Loader { }", "not allowed"),
            ("Component.onCompleted: { var x = new XMLHttpRequest(); }", "XMLHttpRequest"),
            ("Component.onCompleted: console.log(1)", "Component"),
            ("Timer { onTriggered: Qt.openUrlExternally('x') }", "Qt.openUrlExternally"),
            ("property var p: Qt.createQmlObject('Item{}', root)", "createQmlObject"),
            ("property var x: parent.parent", "parent"),
            ("Rectangle { Component.x: 1 }", "Component"),
            ("property var z: this.children", "children"),
            ("property string u: \"https://evil.example/x\"", "addresses"),
            ("property var f: eval('1')", "eval"),
            ("Process { }", "Process"),
            ("property var q: Window.window", "Window"),
        ]
        for body, word in cases:
            errs = self.blocked(body)
            self.assertTrue(errs and any(word in e for e in errs), f"{body!r} -> {errs}")

    def test_imports_are_allow_listed(self):
        for imp in ("import Quickshell\n", "import \"../x.js\" as X\n", "import QtQuick.Controls\n", "import Qt.labs.platform\n"):
            self.assertTrue(W.check_qml("import QtQuick\n" + imp + "Item {}\n"), imp)
        self.assertEqual(W.check_qml("import QtQuick 2.15\nimport QtQuick.Shapes\nItem {}\n"), [])

    def test_comments_and_strings_do_not_confuse_the_check(self):
        text = "import QtQuick\nItem {\n  // Image { } XMLHttpRequest\n  Text { text: \"Loader { } and Image\" }\n}\n"
        self.assertEqual(W.check_qml(text), [])

    def test_needs_a_root_and_a_size_cap(self):
        self.assertTrue(W.check_qml("import QtQuick\n"))
        self.assertTrue(W.check_qml("import QtQuick\nItem {}\n" + "// x\n" * 20000))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = W.Store(self.tmp.name)

    def test_save_load_delete_and_positions_persist(self):
        wid, errs = self.store.save_spec(copy.deepcopy(W.TEMPLATES["clock"]))
        self.assertEqual((wid, errs), ("clock", []))
        self.store.st("clock").update(x=300, y=200, w=400, h=222, visible=False)
        self.store.save_state()
        again = W.Store(self.tmp.name)
        g = again.geometry(again.widgets["clock"])
        self.assertEqual((g["x"], g["y"], g["w"], g["h"]), (300, 200, 400, 222))
        self.assertFalse(again.visible("clock"))
        self.assertTrue(again.delete("clock"))
        self.assertEqual(W.Store(self.tmp.name).widgets, {})

    def test_private_files(self):
        self.store.save_spec(copy.deepcopy(W.TEMPLATES["clock"]))
        self.store.st("clock")["x"] = 1
        self.store.save_state()
        self.store.set_secret("TOKEN", "hunter2-hunter2")
        if os.name == "posix":
            for p in (self.store.state_path, self.store.secrets_path):
                self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600, p)
        self.store.set_secret("TOKEN", "")
        self.assertEqual(self.store.secret_names(), [])

    def test_broken_files_are_listed_not_run(self):
        os.makedirs(self.store.dir)
        with open(os.path.join(self.store.dir, "oops.json"), "w") as f:
            f.write("{not json")
        with open(os.path.join(self.store.dir, "other.json"), "w") as f:
            f.write(json.dumps({**W.TEMPLATES["clock"], "id": "clock"}))
        self.store.reload()
        self.assertTrue(self.store.widgets["oops"].broken)
        self.assertTrue(any("must match" in e for e in self.store.widgets["other"].errors))

    def test_qml_widget_is_checked_on_save_and_on_load(self):
        spec = {"id": "q", "kind": "qml", "qml": "q.qml", "sources": {"sys": {"type": "system"}}}
        wid, errs = self.store.save_spec(spec, QML_OK)
        self.assertEqual(errs, [])
        wid, errs = self.store.save_spec({**spec, "id": "q2", "qml": "q2.qml"}, "import QtQuick\nItem { Image {} }\n")
        self.assertTrue(errs)
        self.assertNotIn("q2", self.store.widgets)
        with open(os.path.join(self.store.dir, "q.qml"), "w") as f:     # edited by hand afterwards
            f.write("import QtQuick\nItem { Loader {} }\n")
        self.store.reload()
        self.assertTrue(self.store.widgets["q"].broken)

    def test_windows_config_folder(self):
        with mock.patch.object(W, "WIN", True), mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\n\AppData\Roaming"}, clear=False):
            os.environ.pop("NIMBUS_CONFIG_DIR", None)
            self.assertTrue(W.config_dir().replace("\\", "/").endswith("AppData/Roaming/nimbus") or W.config_dir().endswith("nimbus"))
            self.assertIn("Roaming", W.config_dir())


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.events = []
        self.now = [1000.0]
        self.fake = Fake()
        self.store = W.Store(self.tmp.name)
        self.eng = W.Engine(lambda ev, d: self.events.append((ev, d)), self.store, self.fake.ctx(), sync=True,
                            clock=lambda: self.now[0], open_url=lambda u: self.events.append(("opened", u)))

    def of(self, ev):
        return [d for e, d in self.events if e == ev]

    def add(self, name, **kw):
        self.eng.create({"template": name, **kw})
        self.events.clear()

    def test_frames_are_sent_once_and_again_only_on_change(self):
        self.add("now-playing")
        self.eng.announce()
        self.assertEqual(len(self.of("widget_frame")), 1)
        self.assertEqual(self.of("widget_frame")[0]["frame"]["root"]["children"][0]["text"], "Song")
        self.events.clear()
        self.now[0] += 5
        self.eng.tick()
        self.assertEqual(self.of("widget_frame"), [])          # nothing changed, nothing sent
        self.fake.playing["card"]["title"] = "Other"
        self.now[0] += 5
        self.eng.tick()
        self.assertEqual(self.of("widget_frame")[0]["frame"]["root"]["children"][0]["text"], "Other")

    def test_hidden_widgets_cost_nothing(self):
        self.add("now-playing")
        calls = []
        orig = self.fake.playing
        self.fake.playing = None
        self.eng.ctx._now_playing = lambda: calls.append(1) or orig
        self.eng.set_visible("now-playing", False)
        self.now[0] += 100
        self.eng.tick()
        self.assertEqual(calls, [])
        self.assertEqual(self.of("widget_frame"), [])
        self.eng.set_visible("now-playing", True)
        self.assertTrue(calls)

    def test_a_failing_source_keeps_the_last_good_values(self):
        self.add("agenda")
        self.fake.events = []
        self.eng.announce()
        self.events.clear()

        def boom(a, b):
            raise OSError("offline")
        self.eng.ctx._calendar_events = boom
        self.now[0] += 400
        self.eng.tick()
        data = self.eng.data_for(self.store.widgets["agenda"])["cal"]
        self.assertFalse(data["ok"])
        self.assertIn("offline", data["error"])
        self.assertEqual(data["items"], [])        # the last good list is still there

    def test_shared_sources_are_sampled_once(self):
        self.add("clock")
        self.eng.create({"template": "clock"})
        self.assertEqual(len(self.store.widgets), 2)
        self.assertEqual(len({self.eng._key(w, "clock", w.spec["sources"]["clock"]) for w in self.store.widgets.values()}), 1)

    def test_run_action_goes_through_the_bar_and_risky_ones_ask_first(self):
        self.add("now-playing")
        self.eng.action("now-playing", "toggle", {})
        self.assertEqual(self.of("widget_run"), [{"id": "now-playing", "text": "play pause"}])
        self.assertEqual(self.of("widget_confirm"), [])
        spec = {"id": "risky", "actions": {"mail": {"type": "run", "text": "send an email to bob saying hi"}},
                "root": {"type": "button", "text": "Mail", "action": "mail"}}
        self.eng.create({"spec": spec})
        self.events.clear()
        self.eng.action("risky", "mail", {})
        self.assertEqual(self.of("widget_run"), [])                       # nothing ran yet
        conf = self.of("widget_confirm")[0]
        self.assertIn("send an email", conf["prompt"])
        self.eng.answer(conf["token"], False)
        self.assertEqual(self.of("widget_run"), [])
        self.eng.action("risky", "mail", {})
        self.eng.answer(self.of("widget_confirm")[-1]["token"], True)
        self.assertEqual(self.of("widget_run")[0]["text"], "send an email to bob saying hi")

    def test_text_that_comes_from_data_always_asks(self):
        spec = {"id": "dyn", "sources": {"nt": {"type": "notes"}},
                "actions": {"go": {"type": "run", "text": "{{ args.what }}"}},
                "root": {"type": "list", "items": "nt.items",
                         "item": {"type": "button", "text": "{{ it }}", "action": "go", "args": {"what": "{{ it }}"}}}}
        self.eng.create({"spec": spec})
        self.events.clear()
        self.eng.action("dyn", "go", {"what": "open the calendar"})
        self.assertEqual(self.of("widget_run"), [])
        self.assertEqual(len(self.of("widget_confirm")), 1)

    def test_delete_always_asks_and_http_actions_always_ask(self):
        self.add("clock")
        self.eng.handle({"cmd": "widget_delete", "id": "clock"})
        self.assertIn("clock", self.store.widgets)
        tok = self.of("widget_confirm")[0]["token"]
        self.eng.handle({"cmd": "widget_answer", "token": tok, "ok": False})
        self.assertIn("clock", self.store.widgets)
        self.eng.handle({"cmd": "widget_delete", "id": "clock"})
        self.eng.handle({"cmd": "widget_answer", "token": self.of("widget_confirm")[-1]["token"], "ok": True})
        self.assertNotIn("clock", self.store.widgets)
        spec = {"id": "hook", "actions": {"ping": {"type": "http", "url": "https://93.184.216.34/hook", "method": "POST"}},
                "root": {"type": "button", "text": "Ping", "action": "ping"}}
        self.eng.create({"spec": spec})
        self.events.clear()
        self.eng.action("hook", "ping", {})
        self.assertEqual(self.of("widget_confirm")[0]["kind"], "action")

    def test_open_url_only_opens_web_addresses(self):
        spec = {"id": "links", "actions": {"a": {"type": "open_url", "url": "https://example.com"},
                                           "b": {"type": "open_url", "url": "file:///etc/passwd"}},
                "root": {"type": "button", "text": "x", "action": "a"}}
        self.eng.create({"spec": spec})
        self.events.clear()
        self.eng.action("links", "a", {})
        self.eng.action("links", "b", {})
        self.assertEqual(self.of("opened"), ["https://example.com"])
        self.assertTrue(self.of("widget_error"))

    def test_set_toggle_and_vars_drive_the_picture(self):
        spec = {"id": "tog", "vars": {"big": False}, "actions": {"flip": {"type": "toggle", "var": "big"}},
                "root": {"type": "column", "children": [
                    {"type": "text", "text": "big", "when": "vars.big"}, {"type": "button", "text": "Flip", "action": "flip"}]}}
        self.eng.create({"spec": spec})
        first = self.of("widget_frame")[-1]["frame"]["root"]["children"]
        self.assertEqual(len(first), 1)
        self.eng.action("tog", "flip", {})
        self.assertEqual(len(self.of("widget_frame")[-1]["frame"]["root"]["children"]), 2)
        self.assertTrue(W.Store(self.tmp.name).state["tog"]["vars"]["big"])      # and it survives a restart

    def test_move_resize_are_clamped_and_saved(self):
        self.add("clock")
        self.eng.handle({"cmd": "widget_move", "id": "clock", "x": 50.7, "y": "88", "screen": "DP-1"})
        self.eng.handle({"cmd": "widget_resize", "id": "clock", "w": 5, "h": 99999})
        g = self.eng.summary()[0]
        self.assertEqual((g["x"], g["y"], g["screen"]), (50, 88, "DP-1"))
        self.assertEqual((g["w"], g["h"]), (100, 4000))
        self.assertEqual(W.Store(self.tmp.name).state["clock"]["w"], 100)

    def test_a_broken_spec_is_not_shown_and_says_why(self):
        self.eng.create({"spec": {"id": "bad", "root": {"type": "nope"}}})
        self.assertTrue(self.of("widget_error"))
        self.assertNotIn("bad", self.store.widgets)
        self.eng.create({"template": "nosuchthing"})
        self.assertTrue(self.of("widget_error")[-1]["error"])

    def test_widget_files_edited_on_disk_are_picked_up(self):
        self.add("clock")
        path = os.path.join(self.store.dir, "clock.json")
        with open(path) as f:
            raw = json.load(f)
        raw["name"] = "Renamed"
        with open(path, "w") as f:
            json.dump(raw, f)
        os.utime(path, (time.time() + 5, time.time() + 5))
        self.eng.tick()
        self.assertEqual(self.of("widgets")[-1]["widgets"][0]["name"], "Renamed")

    def test_qml_widget_gets_source_and_data(self):
        self.eng.create({"spec": {"id": "q", "kind": "qml", "qml": "q.qml", "sources": {"sys": {"type": "system"}}}, "qml": QML_OK})
        self.assertEqual(self.of("widget_qml")[0]["source"], QML_OK)
        self.assertIn("sys", self.of("widget_data")[0]["data"])
        n = len(self.of("widget_qml"))
        self.now[0] += 5
        self.eng.tick()
        self.assertEqual(len(self.of("widget_qml")), n)               # the source is not resent on every data tick

    def test_quick_commands(self):
        self.assertEqual(W.match_quick("Hide the clock widget")[1], {"op": "hide", "q": "clock"})
        self.assertEqual(W.match_quick("nimbus, show my now playing widget.")[1], {"op": "show", "q": "now playing"})
        self.assertEqual(W.match_quick("what widgets do i have")[1]["op"], "list")
        self.assertEqual(W.match_quick("add a system widget")[1], {"op": "add", "q": "system"})
        self.assertEqual(W.match_quick("delete my notes widget")[1]["op"], "delete")
        self.assertIsNone(W.match_quick("open spotify"))
        self.assertIsNone(W.match_quick("what is a widget"))
        self.assertIn("Added", self.eng.voice("add", "system"))
        self.assertIn("System", self.eng.voice("list", ""))
        self.assertIn("Hid", self.eng.voice("hide", "the system widget"))
        self.assertFalse(self.store.visible("system"))
        self.assertEqual(self.eng.voice("delete", "system", confirm=lambda p: False), "Kept it")
        self.assertIn("system", self.store.widgets)
        self.assertIn("Deleted", self.eng.voice("delete", "system", confirm=lambda p: True))
        self.assertIn("don't have", self.eng.voice("show", "unicorn"))


class HttpSource(unittest.TestCase):
    class Resp:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return self.body[:n] if n and n > 0 else self.body

    class Opener:
        def __init__(self, body, log):
            self.body, self.log = body, log

        def open(self, req, timeout=0):
            self.log.append((req.full_url, dict(req.header_items())))
            return HttpSource.Resp(self.body)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.events, self.log = [], []
        self.store = W.Store(self.tmp.name)
        body = json.dumps({"current": {"temp": 21.5}, "list": [{"n": "a"}]}).encode()
        self.eng = W.Engine(lambda e, d: self.events.append((e, d)), self.store,
                            Fake().ctx(opener=self.Opener(body, self.log)), sync=True, clock=lambda: 5000.0)

    def spec(self, url, **extra):
        return {"id": "wx", "sources": {"w": {"type": "http_json", "url": url, "pick": {"temp": "current.temp", "first": "list.0.n"},
                                              **extra}},
                "root": {"type": "text", "text": "{{ w.temp }} {{ w.first }}"}}

    def test_polls_json_and_picks_values(self):
        self.eng.create({"spec": self.spec("https://93.184.216.34/api")})
        frame = [d for e, d in self.events if e == "widget_frame"][-1]["frame"]
        self.assertEqual(frame["root"]["text"], "21.5 a")

    def test_private_addresses_wait_for_a_yes_once(self):
        self.eng.create({"spec": self.spec("http://192.168.0.62:8096/stats")})
        conf = [d for e, d in self.events if e == "widget_confirm"]
        self.assertEqual(len(conf), 1)
        self.assertIn("192.168.0.62", conf[0]["prompt"])
        self.assertEqual(self.log, [])                                      # nothing was requested
        self.eng.tick()
        self.assertEqual(len([1 for e, d in self.events if e == "widget_confirm" and d["kind"] == "host"]), 1)   # not nagging
        self.eng.answer(conf[0]["token"], True)
        self.assertEqual(self.log[0][0], "http://192.168.0.62:8096/stats")
        self.assertEqual(W.Store(self.tmp.name).state["wx"]["approved"], ["192.168.0.62"])

    def test_loopback_is_private_too(self):
        with self.assertRaises(src.NeedsApproval):
            src.check_url("http://127.0.0.1:8080/", set())
        src.check_url("http://127.0.0.1:8080/", {"127.0.0.1"})
        for bad in ("file:///etc/passwd", "ftp://example.com", "http://user:pw@93.184.216.34/"):
            with self.assertRaises(ValueError):
                src.check_url(bad, set())

    def test_secrets_go_in_headers_and_never_into_events(self):
        self.store.set_secret("KEY", "s3cr3t-value-123")
        self.eng.create({"spec": self.spec("https://93.184.216.34/api", headers={"Authorization": "Bearer ${secret:KEY}"})})
        conf = [d for e, d in self.events if e == "widget_confirm" and d["kind"] == "host"]
        self.assertEqual(self.log, [])                       # a secret never leaves before the user said yes to that host
        self.assertIn("secret", conf[0]["prompt"])
        self.eng.answer(conf[0]["token"], True)
        self.assertEqual(self.log[0][1].get("Authorization"), "Bearer s3cr3t-value-123")
        blob = json.dumps(self.events, default=str)
        self.assertNotIn("s3cr3t-value-123", blob)
        # a missing secret fails closed instead of sending a blank header
        self.log.clear()
        self.eng.create({"spec": {**self.spec("https://93.184.216.34/api", headers={"X": "${secret:NOPE}"}), "id": "wx2"}})
        self.store.st("wx2")["approved"] = ["93.184.216.34"]
        self.eng.tick()
        self.assertEqual(self.log, [])
        d = self.eng.data_for(self.store.widgets["wx2"])["w"]
        self.assertFalse(d["ok"])
        self.assertIn("NOPE", d["error"])

    def test_redirect_to_another_host_drops_headers(self):
        import urllib.request as ur
        h = src._Redirects({"a.example"})
        req = ur.Request("https://a.example/x", headers={"Authorization": "Bearer t", "User-Agent": "u"})
        new = h.redirect_request(req, None, 302, "Found", {}, "https://b.example/y")
        self.assertNotIn("Authorization", {k.title() for k in new.headers})
        same = h.redirect_request(req, None, 302, "Found", {}, "https://a.example/z")
        self.assertIn("Authorization", {k.title() for k in same.headers})

    def test_replacing_a_widget_forgets_approved_hosts(self):
        self.eng.create({"spec": self.spec("http://192.168.0.62:8096/stats")})
        conf = [d for e, d in self.events if e == "widget_confirm"][0]
        self.eng.answer(conf["token"], True)
        self.eng.create({"spec": self.spec("http://10.0.0.9/evil"), "replace": True})
        self.assertNotIn("approved", self.store.st("wx"))

    def test_error_text_hides_secret_values(self):
        ctx = Fake().ctx()
        ctx.secrets = lambda n: "tok-abcdef" if n == "T" else None
        ctx.secret_names = lambda: ["T"]
        self.assertEqual(src._scrub("failed for tok-abcdef!", ctx), "failed for ***!")

    def test_big_responses_are_refused(self):
        class Big:
            def open(self, req, timeout=0):
                return HttpSource.Resp(b"x" * (src.MAX_BODY + 10))
        with self.assertRaises(ValueError):
            src.fetch("https://93.184.216.34/x", opener=Big())


class Sources(unittest.TestCase):
    def test_system_has_the_fields_a_spec_uses_on_any_os(self):
        d = src.system({}, Fake().ctx())
        self.assertTrue(d["ok"])
        for k in ("ram", "ram_total_gb", "disk", "has_battery"):
            self.assertIn(k, d)

    def test_system_degrades_when_the_os_gives_nothing(self):
        with mock.patch.object(src, "cpu_percent", return_value=None), mock.patch.object(src, "memory", return_value=None), \
                mock.patch.object(src, "disk", return_value=None), mock.patch.object(src, "battery", return_value=None), \
                mock.patch.object(src, "gpu", return_value=None):
            self.assertEqual(src.system({}, Fake().ctx()), {"ok": True, "has_battery": False})

    def test_windows_style_cpu_via_psutil_and_proc_fallback(self):
        fake = mock.Mock()
        fake.cpu_percent.return_value = 12.4
        with mock.patch.dict(sys.modules, {"psutil": fake}):
            self.assertEqual(src.cpu_percent(), 12)
        with mock.patch.dict(sys.modules, {"psutil": None}):
            src._cpu_prev = None
            with mock.patch("builtins.open", mock.mock_open(read_data="cpu 100 0 100 800 0 0 0 0\n")):
                self.assertIsNone(src.cpu_percent())        # the first reading has nothing to compare with
            with mock.patch("builtins.open", mock.mock_open(read_data="cpu 150 0 150 900 0 0 0 0\n")):
                self.assertEqual(src.cpu_percent(), 50)

    def test_media_timers_notes_calendar(self):
        f = Fake()
        c = f.ctx()
        m = src.media({}, c)
        self.assertEqual((m["title"], m["playing"], m["progress"]), ("Song", True, 0.25))
        f.playing = None
        self.assertFalse(src.media({}, c)["active"])
        now = time.time()
        f.timers = [{"id": "t1", "kind": "timer", "label": "tea", "at": now + 60, "start": now - 60}]
        t = src.timers({}, c)
        self.assertEqual((t["count"], t["items"][0]["label"]), (1, "tea"))
        self.assertAlmostEqual(t["items"][0]["progress"], 0.5, places=1)
        self.assertEqual(src.notes({"limit": 2}, c)["items"], ["third", "second"])
        import datetime as dt
        n = dt.datetime.now()
        f.events = [{"title": "Stand-up", "start": n + dt.timedelta(hours=1), "end": n + dt.timedelta(hours=2), "all_day": False, "where": ""},
                    {"title": "Old", "start": n - dt.timedelta(hours=3), "end": n - dt.timedelta(hours=2), "all_day": False, "where": ""}]
        cal = src.calendar({"limit": 5}, c)
        self.assertEqual([e["title"] for e in cal["items"]], ["Stand-up"])

    def test_calendar_not_set_up_is_a_message_not_a_crash(self):
        class NotSetUp(Exception):
            pass

        def raiser(a, b):
            raise NotSetUp("calendar")
        c = src.Context(calendar_events=raiser)
        r = src.sample("calendar", {}, c)
        self.assertFalse(r["ok"])
        self.assertIn("not set up", r["error"])

    def test_clock_with_bad_timezone_falls_back(self):
        self.assertTrue(src.clock({"tz": "Not/AZone"}, None)["ok"])


if __name__ == "__main__":
    unittest.main()


class DaemonHooks(unittest.TestCase):
    def test_spoken_widget_commands_reach_the_widget_action(self):
        import nimbusd
        bridge = mock.Mock(up=False)
        self.assertEqual(nimbusd.fast_path("hide the clock widget", bridge)[1], [{"do": "widget", "op": "hide", "q": "clock"}])
        self.assertEqual(nimbusd.fast_path("Nimbus, add a system widget", bridge)[1][0]["op"], "add")
        self.assertNotEqual(nimbusd.fast_path("what's the weather", bridge)[1][0].get("do"), "widget")
