"""AI widget generator: spec validation, the QML sandbox, data sources, voice edits, storage and commands.
No network, no model, no desktop: every outside call is replaced."""
import glob
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import quick as REAL_QUICK  # noqa: E402
import widget_ai as W  # noqa: E402
import widget_qml as Q  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402

REAL_CONFIG_DIR = W.config_dir
EXAMPLES = sorted(glob.glob(os.path.join(ROOT, "widget_examples", "*.json")))


def example(name):
    with open(os.path.join(ROOT, "widget_examples", name + ".json"), encoding="utf-8") as f:
        return json.load(f)


def fake_fetch(url, headers=None, timeout=8):
    if "simple/price" in url:
        return {"bitcoin": {"usd": 97123.5, "usd_24h_change": -1.234}}
    if "market_chart" in url:
        return {"prices": [[i, 90000 + i * 100] for i in range(48)]}
    if "search/issues" in url:
        return {"total_count": 2, "items": [
            {"title": "Fix the bar", "number": 7, "repository_url": "https://api.github.com/repos/me/nimbus"},
            {"title": "Add widgets", "number": 9, "repository_url": "https://api.github.com/repos/me/site"}]}
    if "frankfurter" in url:
        return {"rates": {"INR": 83.2}, "date": "2026-12-18"}
    if "topstories" in url:
        return [1, 2, 3]
    if "/item/" in url:
        return {"title": "Story " + url.rsplit("/", 1)[-1], "score": 120}
    raise AssertionError(url)


class FakeQuick:
    CONFIG_DIR = "/nonexistent"

    @staticmethod
    def weather(place=""):
        return {"card": {"temp": 21, "cond": "Clear", "feels": 20, "wind": 9, "low": 14, "high": 24, "place": "Pune", "icon": "clear_day"}}

    @staticmethod
    def cpu_percent():
        return 37

    @staticmethod
    def now_playing():
        return {"card": {"title": "Song", "artist": "Band"}}


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(W, "config_dir", lambda: self.tmp.name)
        p.start()
        self.addCleanup(p.stop)
        self.store = W.Store(lambda: os.path.join(self.tmp.name, "widgets"))
        W.STORE = self.store
        W.ENGINE = W.Engine()
        W.LLM = None


class QmlSandbox(unittest.TestCase):
    GOOD = '''Item {
  id: root
  height: 60
  property real pct: values.sys.cpu / 100
  Rectangle { anchors.fill: parent; radius: 12; color: Qt.alpha(ui.cyan, 0.2)
    Text { text: Math.round(root.pct * 100) + "%"; color: ui.ink; font.pixelSize: 20
           horizontalAlignment: Text.AlignHCenter; visible: values.sys.cpu > 0 ? true : false }
    Repeater { model: [1, 2, 3]; Rectangle { width: 4; height: modelData * 3 } }
  }
}'''

    def test_good(self):
        self.assertEqual(Q.check(self.GOOD), self.GOOD)
        self.assertIn("property var values", Q.host_source(self.GOOD))

    def test_rejected(self):
        bad = {
            "process": 'Item { Process { command: ["rm"] } }',
            "import": 'import QtQuick\nItem {}',
            "wrong root": 'Rectangle { }',
            "handler": 'Item { Text { text: "x"; onTextChanged: 1 } }',
            "completed": 'Item { Component.onCompleted: 1 }',
            "qt call": 'Item { Text { text: Qt.openUrlExternally("a") } }',
            "quit": 'Item { Text { text: Qt.quit() } }',
            "image": 'Item { Image { source: "x" } }',
            "mouse": 'Item { MouseArea { } }',
            "timer": 'Item { Timer { running: true } }',
            "xhr": 'Item { Text { text: new XMLHttpRequest() } }',
            "url string": 'Item { Text { text: "https://evil.example/x" } }',
            "file string": 'Item { Text { text: "file:///etc/passwd" } }',
            "block": 'Item { Text { text: { return 1 } } }',
            "assign": 'Item { Text { text: a = 1 } }',
            "unknown name": 'Item { width: secret }',
            "eval": 'Item { Text { text: eval("1") } }',
            "constructor": 'Item { Text { text: values.constructor } }',
            "reserved": 'Item { property var values: 1 }',
            "function": 'Item { Text { text: function() { return 1 } } }',
            "unknown prop": 'Item { Text { source: "x" } }',
            "empty": "   ",
            "two roots": 'Item {} Item {}',
            "deep": "Item {" + "Item {" * 8 + "}" * 9 + "}",
            "long": "Item { " + "// x\n" * 1 + "Text { text: \"" + "a" * 4100 + "\" } }",
        }
        for name, src in bad.items():
            with self.subTest(name):
                with self.assertRaises(Q.QmlRejected):
                    Q.check(src)

    def test_too_many_nodes(self):
        src = "Item {" + "Rectangle {}" * 61 + "}"
        with self.assertRaises(Q.QmlRejected):
            Q.check(src)


class QmlHost(unittest.TestCase):
    def test_cannot_climb_out_through_parent_or_ui(self):
        for bad in ("Item { Text { text: parent.parent.visible } }", "Item { Rectangle { color: parent.children[0].color } }",
                    "Item { Text { text: ui['constructor'] } }", "Item { Text { text: parent.data.length } }"):
            with self.subTest(bad):
                with self.assertRaises(Q.QmlRejected):
                    Q.check(bad)
        Q.check("Item { Rectangle { anchors.fill: parent; width: parent.width / 2; Text { text: ui.ink } } }")


class Validation(Tmp):
    def test_minimal(self):
        s = W.validate({"title": "Hi", "blocks": [{"type": "text", "text": "hello"}]})
        self.assertEqual(s["id"], "hi")
        self.assertEqual(s["size"], "medium")
        self.assertEqual(s["refresh"], 60)

    def test_json_string_and_garbage(self):
        self.assertEqual(W.validate('{"title":"A","blocks":[{"type":"divider"}]}')["title"], "A")
        for junk in ("nope", "[]", 5, None):
            with self.assertRaises(W.SpecError):
                W.validate(junk)

    def test_clamps(self):
        s = W.validate({"title": "x", "scale": 9, "refresh": 1, "blocks": [{"type": "divider"}]})
        self.assertEqual((s["scale"], s["refresh"]), (1.6, 15))

    def test_problems_are_listed(self):
        with self.assertRaises(W.SpecError) as c:
            W.validate({"title": "x", "size": "huge", "accent": "plaid", "place": {"corner": "moon"},
                        "sources": {"a": {"type": "shell", "cmd": "ls"}, "b": {"type": "crypto", "coin": "../x"}},
                        "blocks": [{"type": "text", "text": "{zzz.price}"}, {"type": "iframe"}]})
        text = " | ".join(c.exception.problems)
        for needle in ("size", "accent", "corner", "source a", "source b.coin", "no source called 'zzz'", "blocks[1]"):
            self.assertIn(needle, text)

    def test_unknown_source_setting_rejected(self):
        with self.assertRaises(W.SpecError):
            W.validate({"title": "x", "sources": {"b": {"type": "crypto", "coin": "bitcoin", "url": "https://evil"}},
                        "blocks": [{"type": "text", "text": "{b.price}"}]})

    def test_http_json_needs_listed_host(self):
        spec = {"title": "x", "sources": {"j": {"type": "http_json", "url": "https://example.org/a.json", "fields": {"v": "a.b"}}},
                "blocks": [{"type": "text", "text": "{j.v}"}]}
        with self.assertRaises(W.SpecError):
            W.validate(spec)
        with open(os.path.join(self.tmp.name, "config.json"), "w") as f:
            json.dump({"widget_hosts": ["example.org"]}, f)
        self.assertEqual(W.validate(spec)["sources"]["j"]["url"], "https://example.org/a.json")
        spec["sources"]["j"]["url"] = "http://example.org/a.json"
        with self.assertRaises(W.SpecError):
            W.validate(spec)

    def test_bad_qml_is_a_spec_error(self):
        with self.assertRaises(W.SpecError) as c:
            W.validate({"title": "x", "qml": "Item { Process {} }"})
        self.assertIn("qml", str(c.exception))

    def test_needs_content(self):
        with self.assertRaises(W.SpecError):
            W.validate({"title": "empty"})

    def test_pomodoro_block_needs_source(self):
        with self.assertRaises(W.SpecError):
            W.validate({"title": "p", "blocks": [{"type": "pomodoro"}]})

    def test_past_date_and_bad_date(self):
        with self.assertRaises(W.SpecError):
            W.validate({"title": "x", "sources": {"d": {"type": "until", "target": "next tuesday"}},
                        "blocks": [{"type": "text", "text": "{d.days}"}]})

    def test_text_is_never_markup(self):
        s = W.validate({"title": "<b>x</b>", "blocks": [{"type": "text", "text": "<img src=x>"}]})
        self.assertEqual(s["blocks"][0]["text"], "<img src=x>")  # kept as text; the card draws PlainText


class Network(unittest.TestCase):
    def test_refuses_unlisted_and_unsafe(self):
        with mock.patch.object(W, "_extra_hosts", lambda: set()):
            for url in ("https://evil.example/x", "http://api.coingecko.com/x", "https://user:pw@api.github.com/",
                        "file:///etc/passwd", "https://localhost/x"):
                with self.subTest(url):
                    with self.assertRaises(W.SpecError):
                        W.fetch_json(url)

    def test_private_address_refused_even_for_allowed_name(self):
        with mock.patch.object(W, "_public_address", lambda h: False):
            with self.assertRaises(W.SpecError):
                W.fetch_json("https://api.github.com/x")

    def test_public_address_check(self):
        fake = lambda ip: [(0, 0, 0, "", (ip, 443))]  # noqa: E731
        with mock.patch("socket.getaddrinfo", lambda *a, **k: fake("10.0.0.5")):
            self.assertFalse(W._public_address("x"))
        with mock.patch("socket.getaddrinfo", lambda *a, **k: fake("127.0.0.1")):
            self.assertFalse(W._public_address("x"))
        with mock.patch("socket.getaddrinfo", lambda *a, **k: fake("140.82.112.5")):
            self.assertTrue(W._public_address("x"))


class Examples(Tmp):
    def test_ten_examples(self):
        self.assertGreaterEqual(len(EXAMPLES), 10)

    def test_each_example_validates_and_renders(self):
        for path in EXAMPLES:
            name = os.path.basename(path)[:-5]
            with self.subTest(name), mock.patch.object(W, "fetch_json", fake_fetch), \
                    mock.patch.dict(sys.modules, {"quick": FakeQuick}):
                spec = W.validate(example(name), keep_id=name)
                self.assertEqual(spec["id"], name)
                payload = W.ENGINE.payload(spec)
                json.dumps(payload)                    # plain data only
                self.assertEqual(payload["error"], "", payload["error"])
                self.assertTrue(payload["blocks"] or payload.get("qml"))
                self.assertNotIn("http", json.dumps(payload["blocks"]))

    def test_bitcoin_values(self):
        with mock.patch.object(W, "fetch_json", fake_fetch):
            p = W.ENGINE.payload(W.validate(example("bitcoin"), keep_id="bitcoin"))
        v = p["blocks"][0]
        self.assertEqual(v["value"], "$97,124")
        self.assertEqual(v["sub"], "-1.23% in 24h")
        self.assertEqual(v["trend"], -1)
        self.assertEqual(len(p["blocks"][1]["points"]), 24)
        self.assertTrue(all(0 <= x <= 1 for x in p["blocks"][1]["points"]))

    def test_prs(self):
        with mock.patch.object(W, "fetch_json", fake_fetch):
            p = W.ENGINE.payload(W.validate(example("github-prs"), keep_id="github-prs"))
        self.assertEqual(p["blocks"][0]["text"], "2 open")
        self.assertEqual(p["blocks"][1]["rows"][0], {"title": "Fix the bar", "sub": "nimbus #7"})

    def test_github_token_only_to_github(self):
        seen = {}
        def fetch(url, headers=None, timeout=8):  # noqa: E306
            seen.update(headers or {})
            return {"total_count": 0, "items": []}
        with mock.patch.object(W, "fetch_json", fetch), mock.patch.object(W, "_read_secret", lambda n: "tok"):
            W.ENGINE.payload(W.validate(example("github-prs"), keep_id="x"))
        self.assertEqual(seen.get("Authorization"), "Bearer tok")
        # and nothing in a payload carries it
        self.assertNotIn("tok", json.dumps(W.ENGINE.payload(W.validate(example("exam-countdown"), keep_id="e"))))

    def test_exam_countdown_is_local(self):
        eng = W.Engine(clock=lambda: time.mktime((2027, 6, 14, 6, 30, 0, 0, 0, -1)))
        with mock.patch.object(W, "fetch_json", side_effect=AssertionError("no network")):
            p = eng.payload(W.validate(example("exam-countdown"), keep_id="e"))
        self.assertEqual(p["blocks"][0]["text"], "1 days")
        self.assertEqual(p["blocks"][1]["text"], "2h 30m to go until the final exam")
        self.assertGreater(p["blocks"][2]["until"], p["blocks"][2]["start"])

    def test_source_failure_is_reported_not_raised(self):
        def boom(url, headers=None, timeout=8):
            raise OSError("down")
        with mock.patch.object(W, "fetch_json", boom):
            p = W.Engine().payload(W.validate(example("bitcoin"), keep_id="b"))
        self.assertIn("down", p["error"])
        self.assertEqual(p["blocks"][0]["value"], "–")

    def test_stale_value_kept_when_source_fails(self):
        t = [0.0]
        eng = W.Engine(clock=lambda: t[0])
        spec = W.validate(example("usd-inr"), keep_id="fx")
        with mock.patch.object(W, "fetch_json", fake_fetch):
            eng.values(spec)
        t[0] = 5000.0                                  # past the cache time
        with mock.patch.object(W, "fetch_json", side_effect=OSError("offline")):
            vals, errs = eng.values(spec)
        self.assertEqual(vals["fx"]["rate"], 83.2)
        self.assertIn("fx", errs)

    def test_qml_example_gets_host_source_and_data(self):
        p = W.Engine().payload(W.validate(example("clock-gauge"), keep_id="c"))
        self.assertTrue(p["qml"].startswith("import QtQuick"))
        self.assertIn("time", p["data"]["clock"])


class CrossPlatform(Tmp):
    def test_system_source_on_windows_uses_winsys(self):
        fake_winsys = mock.Mock(memory=lambda: (8 * 2**30, 16 * 2**30))
        with mock.patch.object(W, "WIN", True), mock.patch.dict(sys.modules, {"quick": FakeQuick, "winsys": fake_winsys}):
            self.assertEqual(W._src_system({}, {}), {"cpu": 37, "ram": 50})

    @unittest.skipIf(os.name == "nt", "Windows reads memory through the OS API, not /proc")
    def test_system_source_without_proc_degrades(self):
        """macOS and anything without /proc: RAM shows 0 rather than the widget failing."""
        real_open = open

        def no_proc(path, *a, **k):
            if str(path).startswith("/proc"):
                raise FileNotFoundError(path)
            return real_open(path, *a, **k)
        with mock.patch.dict(sys.modules, {"quick": FakeQuick}), mock.patch("builtins.open", no_proc):
            self.assertEqual(W._src_system({}, {}), {"cpu": 37, "ram": 0})

    def test_source_error_on_unsupported_os_is_shown_on_the_card(self):
        class Broken(FakeQuick):
            @staticmethod
            def now_playing():
                raise RuntimeError("nothing is playing")
        with mock.patch.dict(sys.modules, {"quick": Broken}):
            p = W.Engine().payload(W.validate(example("now-playing"), keep_id="np"))
        self.assertIn("nothing is playing", p["error"])


class Pomodoro(Tmp):
    def test_cycle(self):
        t = [1000.0]
        eng = W.Engine(clock=lambda: t[0])
        conf = {"type": "pomodoro", "work": 1, "short": 1, "long": 2, "cycles": 2}
        s = eng.pomodoro("p", conf)
        self.assertEqual((s["phase"], s["running"], s["remaining"]), ("work", False, 60))
        eng.pomodoro_op("p", conf, "toggle")
        t[0] += 20
        self.assertEqual(eng.pomodoro("p", conf)["remaining"], 40)
        eng.pomodoro_op("p", conf, "toggle")      # pause
        t[0] += 500
        self.assertEqual(eng.pomodoro("p", conf)["remaining"], 40)
        eng.pomodoro_op("p", conf, "toggle")
        t[0] += 40
        s = eng.pomodoro("p", conf)
        self.assertEqual((s["phase"], s["round"]), ("short", 1))
        t[0] += 60
        s = eng.pomodoro("p", conf)
        self.assertEqual((s["phase"], s["round"]), ("work", 2))
        t[0] += 60
        self.assertEqual(eng.pomodoro("p", conf)["phase"], "long")   # round 2 of 2 earns the long break
        t[0] += 120
        s = eng.pomodoro("p", conf)
        self.assertEqual((s["phase"], s["round"]), ("work", 1))
        eng.pomodoro_op("p", conf, "reset")
        self.assertFalse(eng.pomodoro("p", conf)["running"])
        with self.assertRaises(W.SpecError):
            eng.pomodoro_op("p", conf, "explode")

    def test_state_survives_restart(self):
        eng = W.Engine(clock=lambda: 5.0)
        conf = {"type": "pomodoro", "work": 25, "short": 5, "long": 15, "cycles": 4}
        eng.pomodoro_op("keep", conf, "toggle")
        again = W.Engine(clock=lambda: 65.0)
        self.assertEqual(again.pomodoro("keep", conf)["remaining"], 25 * 60 - 60)


class Formats(unittest.TestCase):
    def test_formats(self):
        vals = {"a": {"p": 1234.5, "c": -3.14159, "n": 1500000, "s": "hi"}}
        cases = {"{a.p|currency:USD}": "$1,234", "{a.p|currency:EUR}": "€1,234", "{a.c|signed:1}": "-3.1", "{a.c|pct:2}": "-3.14%",
                 "{a.n|compact}": "1.5M", "{a.s|upper}": "HI", "{a.p|round:0}": "1234", "{a.zz}": "–", "{a.p|int}": "1,234"}
        for tpl, want in cases.items():
            with self.subTest(tpl):
                self.assertEqual(W.render_template(tpl, vals), want)


class VoiceEdits(unittest.TestCase):
    def setUp(self):
        self.spec = W.validate(example("bitcoin"), keep_id="bitcoin")

    def test_smaller_and_blue(self):
        new, done = W.quick_edit(self.spec, "make it smaller and blue")
        self.assertEqual(new["size"], "small")
        self.assertEqual(new["accent"], W.PALETTE["blue"])
        self.assertEqual(self.spec["size"], "medium")   # the original is untouched

    def test_bigger_steps_then_scales(self):
        s = self.spec
        s, _ = W.quick_edit(s, "make it bigger")
        self.assertEqual((s["size"], s["scale"]), ("large", 1.0))
        s, _ = W.quick_edit(s, "bigger")
        self.assertEqual(s["scale"], 1.2)

    def test_smaller_floor(self):
        s = self.spec
        for _ in range(6):
            s, _ = W.quick_edit(s, "make it smaller")
        self.assertEqual((s["size"], s["scale"]), ("small", 0.6))

    def test_move_refresh_rename(self):
        s, done = W.quick_edit(self.spec, "move it to the bottom left")
        self.assertEqual(s["place"]["corner"], "bottom-left")
        s, _ = W.quick_edit(self.spec, "refresh every 5 minutes")
        self.assertEqual(s["refresh"], 300)
        s, _ = W.quick_edit(self.spec, "rename it to Crypto Corner")
        self.assertEqual(s["title"], "Crypto Corner")

    def test_named_size_and_colour_word(self):
        s, _ = W.quick_edit(self.spec, "make it large and green")
        self.assertEqual((s["size"], s["accent"]), ("large", W.PALETTE["green"]))

    def test_complex_goes_to_the_model(self):
        self.assertIsNone(W.quick_edit(self.spec, "make it also show ethereum and the weather"))
        self.assertIsNone(W.quick_edit(self.spec, "hello there"))


class Matching(Tmp):
    def test_new(self):
        for t in ("make me a widget that shows the bitcoin price", "Create a widget for a countdown to my exam",
                  "make a pomodoro timer widget", "build me a widget showing my GitHub PRs", "add a new widget for the weather"):
            with self.subTest(t):
                m = W.match(t)
                self.assertEqual((m or {}).get("op"), "new", t)

    def test_not_widgets(self):
        for t in ("make it louder", "set a timer for 5 minutes", "make it smaller", "open spotify", "what is a widget"):
            with self.subTest(t):
                self.assertIsNone(W.match(t))

    def test_context_edits(self):
        W.STORE.draft, W.STORE.draft_at = W.validate(example("bitcoin"), keep_id="bitcoin"), time.time()
        self.assertEqual(W.match("make it smaller and blue")["op"], "edit")
        self.assertEqual(W.match("place it in the top left")["corner"], "top-left")
        self.assertEqual(W.match("place it")["op"], "place")
        self.assertEqual(W.match("discard it")["op"], "discard")
        for t in ("call mum", "set up my email", "turn off the wifi", "put on some music", "move to workspace two"):
            self.assertIsNone(W.match(t), t)     # shortly after a widget, unrelated commands are not widget edits
        W.STORE.draft_at = time.time() - 3600     # an hour later "make it smaller" is not about a widget
        self.assertIsNone(W.match("make it smaller"))

    def test_named_edit_and_show_remove(self):
        self.assertEqual(W.match("make the bitcoin widget bigger")["ref"], "bitcoin")
        self.assertEqual(W.match("show my widgets")["op"], "show")
        self.assertEqual(W.match("remove the bitcoin widget")["ref"], "bitcoin")

    def test_quick_rules_reach_it(self):
        quick = REAL_QUICK
        r = quick.match("hey nimbus, make me a widget that shows the bitcoin price")
        self.assertEqual((r[1]["do"], r[1]["op"]), ("widget", "new"))
        self.assertIsNone(quick.match("make it purple"))
        self.assertEqual(quick.match("set a timer for 5 minutes")[1]["do"], "timer")   # earlier rules keep winning


class Model(Tmp):
    def llm(self, *replies):
        calls = []
        it = iter(replies)
        def f(note):  # noqa: E306
            calls.append(note)
            return next(it)
        W.LLM = f
        return calls

    def test_fenced_json_and_say(self):
        spec = json.dumps({"spec": example("bitcoin"), "say": "Here's Bitcoin"})
        self.llm("Sure!\n```json\n" + spec + "\n```")
        s, say = W.generate("bitcoin widget")
        self.assertEqual((s["title"], say), ("Bitcoin", "Here's Bitcoin"))

    def test_one_retry_with_problems(self):
        bad = {"spec": {"title": "x", "blocks": [{"type": "text", "text": "{nope.x}"}]}}
        calls = self.llm(bad, {"spec": example("usd-inr")})
        s, _ = W.generate("exchange rate")
        self.assertEqual(s["title"], "USD to INR")
        self.assertIn("no source called 'nope'", " ".join(calls[1]["fix_these_problems"]))

    def test_gives_up_after_two(self):
        self.llm({"spec": {"title": "x"}}, {"spec": {"title": "y"}})
        with self.assertRaises(W.SpecError):
            W.generate("anything")

    def test_model_says_no(self):
        self.llm({"spec": None, "say": "I can't read your bank"})
        with self.assertRaises(W.SpecError) as c:
            W.generate("show my bank balance")
        self.assertIn("bank", str(c.exception))

    def test_prompt_lists_every_source_and_no_secrets(self):
        p = W._system_prompt()
        for name in W.SOURCES:
            self.assertIn(f" - {name} (", p)
        self.assertNotIn("token", p.lower().replace("tokens", ""))

    def test_extract_json(self):
        self.assertEqual(W.extract_json('x {"a": {"b": "}"}} y'), {"a": {"b": "}"}})
        self.assertEqual(W.extract_json({"a": 1}), {"a": 1})
        with self.assertRaises(W.SpecError):
            W.extract_json("no json here")

    def test_no_llm(self):
        with self.assertRaises(W.SpecError):
            W.generate("x")


class Flow(Tmp):
    def setUp(self):
        super().setUp()
        self.events = []
        self.emit = lambda ev, data: self.events.append((ev, data))
        patches = [mock.patch.object(W, "fetch_json", fake_fetch), mock.patch.dict(sys.modules, {"quick": FakeQuick})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        W.LLM = lambda note: {"spec": example("bitcoin"), "say": "Here's your Bitcoin widget"}

    def cards(self):
        return [d for ev, d in self.events if ev == "card"]

    def test_new_place_edit_remove(self):
        W.command({"op": "new", "text": "bitcoin widget"}, self.emit)
        c = self.cards()[-1]
        self.assertEqual((c["type"], c["mode"], c["items"][0]["title"]), ("widget", "preview", "Bitcoin"))
        self.assertEqual(W.STORE.list(), [])        # nothing is saved until the user places it

        W.command({"op": "edit", "ref": "", "text": "make it smaller and blue"}, self.emit)
        self.assertEqual(self.cards()[-1]["items"][0]["width"], 210)

        W.command({"op": "place", "corner": "bottom-left"}, self.emit)
        saved = W.STORE.list()
        self.assertEqual(len(saved), 1)
        self.assertEqual((saved[0]["size"], saved[0]["place"]["corner"]), ("small", "bottom-left"))
        self.assertEqual(self.cards()[-1]["mode"], "placed")

        W.command({"op": "edit", "ref": "bitcoin", "text": "make it bigger"}, self.emit)
        self.assertEqual(W.STORE.get("bitcoin")["size"], "medium")

        W.command({"op": "remove", "ref": "bitcoin"}, self.emit)   # asks first
        self.assertEqual(self.cards()[-1]["mode"], "confirm_remove")
        self.assertEqual(len(W.STORE.list()), 1)
        W.card_action("widget_remove_yes", {"id": "bitcoin"}, self.emit)
        self.assertEqual(W.STORE.list(), [])

    def test_model_edit_for_hard_requests(self):
        W.command({"op": "new", "text": "bitcoin widget"}, self.emit)
        edited = dict(example("bitcoin"), title="Bitcoin and friends")
        W.LLM = lambda note: {"spec": edited, "say": "Added a title"}
        W.command({"op": "edit", "ref": "", "text": "give it a longer title with friends in it"}, self.emit)
        self.assertEqual(W.STORE.draft["title"], "Bitcoin and friends")

    def test_unique_ids(self):
        for _ in range(2):
            W.command({"op": "new", "text": "bitcoin"}, self.emit)
            W.command({"op": "place"}, self.emit)
        self.assertEqual(sorted(s["id"] for s in W.STORE.list()), ["bitcoin", "bitcoin-2"])

    def test_discard_and_errors(self):
        W.command({"op": "new", "text": "bitcoin"}, self.emit)
        W.command({"op": "discard"}, self.emit)
        with self.assertRaises(ValueError):
            W.command({"op": "place"}, self.emit)
        with self.assertRaises(ValueError):
            W.command({"op": "show"}, self.emit)
        with self.assertRaises(ValueError):
            W.command({"op": "remove", "ref": "ghost"}, self.emit)

    def test_bad_model_output_is_a_friendly_error(self):
        W.LLM = lambda note: {"spec": {"title": "x", "sources": {"a": {"type": "bash"}}}}
        with self.assertRaises(ValueError) as c:
            W.command({"op": "new", "text": "evil"}, self.emit)
        self.assertIn("couldn't build", str(c.exception))
        self.assertIsNone(W.STORE.draft)

    def test_poll_and_pomodoro_actions(self):
        W.LLM = lambda note: {"spec": example("pomodoro")}
        W.command({"op": "new", "text": "pomodoro"}, self.emit)
        W.command({"op": "place"}, self.emit)
        n = len(self.cards())
        W.card_action("widget_pomodoro", {"id": "pomodoro", "op": "toggle"}, self.emit)
        self.assertTrue(self.cards()[-1]["items"][0]["blocks"][0]["running"])
        W.card_action("widget_poll", {"id": "pomodoro"}, self.emit)
        self.assertEqual(len(self.cards()), n + 2)
        self.assertFalse(W.card_action("something_else", None, self.emit))

    def test_through_quick_run_and_card_action(self):
        quick = REAL_QUICK
        r = quick.match("make me a widget that shows the bitcoin price")
        said = quick.run(r[1], self.emit)
        self.assertEqual(said, "Here's your Bitcoin widget")
        self.assertEqual(self.cards()[-1]["mode"], "preview")
        quick.card_action("widget_place", {"id": "bitcoin"}, self.emit)
        self.assertEqual(len(W.STORE.list()), 1)
        r = quick.match("make it smaller and blue")           # "it" is the widget just placed
        self.assertEqual(r[1]["op"], "edit")
        quick.run(r[1], self.emit)
        self.assertEqual(W.STORE.get("bitcoin")["size"], "small")

    def test_show_lists_all(self):
        for name in ("bitcoin", "usd-inr"):
            W.LLM = lambda note, n=name: {"spec": example(n)}
            W.command({"op": "new", "text": name}, self.emit)
            W.command({"op": "place"}, self.emit)
        W.command({"op": "show"}, self.emit)
        self.assertEqual(len(self.cards()[-1]["items"]), 2)


class Storage(Tmp):
    @unittest.skipIf(sys.platform.startswith("win"), "POSIX permissions")
    def test_private_files_on_posix(self):
        s = self.store.save(W.validate(example("bitcoin"), keep_id="bitcoin"))
        path = self.store._path(s["id"])
        assert_mode(self, path, 0o600)
        assert_mode(self, os.path.dirname(path), 0o700)

    def test_windows_path_and_no_chmod(self):
        with mock.patch.object(W, "WIN", True), mock.patch("os.chmod", side_effect=AssertionError("chmod on Windows")):
            path = os.path.join(self.tmp.name, "w", "a.json")
            W._private_write(path, "{}")
            with open(path) as f:
                self.assertEqual(f.read(), "{}")

    def test_config_dir_follows_appdata_on_windows(self):
        with mock.patch.object(W, "WIN", True), mock.patch.dict(sys.modules, {"quick": None}), \
                mock.patch.dict(os.environ, {"APPDATA": "C:\\Users\\me\\AppData\\Roaming"}):
            self.assertEqual(REAL_CONFIG_DIR(), os.path.join("C:\\Users\\me\\AppData\\Roaming", "nimbus"))

    def test_damaged_file_does_not_hide_others(self):
        self.store.save(W.validate(example("bitcoin"), keep_id="bitcoin"))
        with open(os.path.join(self.store.dir_fn(), "junk.json"), "w") as f:
            f.write("{not json")
        with open(os.path.join(self.store.dir_fn(), "evil.json"), "w") as f:
            json.dump({"title": "e", "qml": "Item { Process {} }"}, f)
        self.assertEqual([s["id"] for s in self.store.list()], ["bitcoin"])

    def test_hand_edited_file_is_revalidated(self):
        self.store.save(W.validate(example("bitcoin"), keep_id="bitcoin"))
        path = self.store._path("bitcoin")
        with open(path) as f:
            spec = json.load(f)
        spec["sources"]["btc"]["coin"] = "../../etc"
        with open(path, "w") as f:
            json.dump(spec, f)
        self.assertEqual(self.store.list(), [])


if __name__ == "__main__":
    unittest.main()
