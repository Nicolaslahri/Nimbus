import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import unittest
from unittest import mock

import actions_menu as am


class FakeEnv(am.Env):
    def __init__(self, primary="", clip="", files=None):
        self._p, self._c, self._f = primary, clip, files or []
        self.opened, self.clipboard, self.pages = [], None, {}

    def primary(self): return self._p
    def clipboard_text(self): return self._c
    def clipboard_files(self): return self._f
    def set_clipboard(self, text): self.clipboard = text
    def open(self, target): self.opened.append(target)
    def fetch(self, url, limit=0): return self.pages.get(url, "")


def sel(text="", files=None):
    return am.classify(text, files, exists=lambda p: True)


class Classifier(unittest.TestCase):
    def kinds(self, text, **kw):
        return am.classify(text, exists=kw.get("exists", lambda p: False))["kinds"]

    def test_plain_text(self):
        self.assertEqual(self.kinds("hello there world"), ["text"])
        self.assertEqual(self.kinds(""), [])

    def test_urls(self):
        self.assertEqual(self.kinds("https://example.com/a?b=1"), ["url", "text"])
        self.assertEqual(self.kinds("www.example.org"), ["url", "text"])
        self.assertEqual(self.kinds("github.com/foo/bar"), ["url", "text"])
        self.assertEqual(am.classify("example.com")["url"], "https://example.com")
        # file names and prose are not links
        self.assertEqual(self.kinds("main.py"), ["text"])
        self.assertEqual(self.kinds("see https://example.com now"), ["text"])
        self.assertEqual(self.kinds("e.g. this"), ["text"])

    def test_json(self):
        self.assertEqual(self.kinds('{"a": [1, 2]}'), ["json", "text"])
        self.assertEqual(self.kinds("[1,2,3]"), ["json", "text"])
        self.assertEqual(self.kinds("{not json}"), ["text"])
        self.assertEqual(self.kinds("42"), ["text"])

    def test_traces(self):
        py = 'Traceback (most recent call last):\n  File "a.py", line 3, in <module>\n    x()\nValueError: bad'
        js = "TypeError: x is not a function\n    at foo (/app/a.js:10:5)\n    at bar (/app/b.js:2:1)"
        self.assertEqual(self.kinds(py)[0], "trace")
        self.assertEqual(self.kinds(js)[0], "trace")
        self.assertEqual(self.kinds("thread 'main' panicked at src/main.rs:4"), ["trace", "text"])
        self.assertEqual(self.kinds("I got an error yesterday"), ["text"])

    def test_measure(self):
        m = am.classify("5 km")
        self.assertEqual(m["kinds"], ["measure", "text"])
        self.assertEqual(m["measure"], {"amount": 5.0, "unit": "km", "to": "mi"})
        self.assertEqual(am.classify("72 F")["measure"]["to"], "c")
        self.assertEqual(am.classify("$1,200")["measure"]["amount"], 1200.0)
        self.assertEqual(am.classify("10 kg")["measure"]["to"], "lb")
        self.assertEqual(self.kinds("5 apples"), ["text"])
        self.assertEqual(self.kinds("5"), ["text"])

    def test_files(self):
        c = am.classify("", ["/tmp/a.txt", "/tmp/b.txt"])
        self.assertEqual(c["kinds"], ["file"])
        self.assertEqual(c["label"], "a.txt +1 more")
        # a pasted path counts only when it exists
        self.assertEqual(self.kinds("/tmp/a.txt", exists=lambda p: True), ["file"])
        self.assertEqual(self.kinds("/tmp/a.txt", exists=lambda p: False), ["text"])
        self.assertEqual(am.classify("file:///tmp/x%20y.txt", exists=lambda p: True)["files"], ["/tmp/x y.txt"])

    def test_uri_list(self):
        self.assertEqual(am.uri_paths("# c\nfile:///a/b%20c.txt\r\nfile:///d\n"), ["/a/b c.txt", "/d"])

    def test_read_selection_order(self):
        e = FakeEnv(primary="highlighted", clip="clip", files=["/x"])
        self.assertEqual(am.read_selection(e)["text"], "highlighted")
        e = FakeEnv(primary="", clip="clip", files=["/x"])
        self.assertEqual(am.read_selection(e, exists=lambda p: True)["kinds"], ["file"])
        e = FakeEnv(primary="", clip="clip")
        self.assertEqual(am.read_selection(e)["text"], "clip")
        self.assertEqual(am.read_selection(FakeEnv())["kinds"], [])


class Registry(unittest.TestCase):
    def ids(self, s):
        return [a["id"] for a in am.chips_for(s, am.BUILTIN)]

    def test_chips_by_type(self):
        self.assertIn("translate", self.ids(sel("hola amigo")))
        self.assertNotIn("define", self.ids(sel("this is a long phrase for sure")))
        self.assertIn("define", self.ids(sel("ephemeral")))
        self.assertNotIn("summarise", self.ids(sel("short")))
        self.assertIn("summarise", self.ids(sel("word " * 80)))
        u = self.ids(sel("https://example.com"))
        self.assertEqual(u[0], "open_url")  # the URL's own actions come before generic text ones
        self.assertIn("shorten", u)
        self.assertIn("qr", u)
        self.assertEqual(self.ids(sel("", ["/a"]))[:2], ["open_file", "copy_path"])
        self.assertIn("compress", self.ids(sel("", ["/a"])))
        self.assertEqual(self.ids(sel('{"a":1}'))[0], "pretty_json")
        self.assertEqual(self.ids(sel("5 km"))[0], "convert")
        self.assertEqual(self.ids(sel("Traceback (most recent call last):\n  File \"a\", line 1\nKeyError: 'x'"))[0], "explain")

    def test_user_registry(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "actions.json")
            json.dump({"actions": [
                {"id": "wiki", "label": "Wikipedia", "for": ["text"], "run": "url", "url": "https://en.wikipedia.org/w/?search={q}"},
                {"id": "bad1", "label": "x", "run": "shell", "argv": "rm -rf"},           # argv must be a list
                {"id": "bad2", "label": "x", "run": "url", "url": "javascript:alert(1)"},
                {"id": "bad3", "label": "x", "run": "builtin", "name": "nope"},
                {"id": "bad id!", "label": "x", "run": "ask", "prompt": "p"},
                {"id": "search", "label": "Brave", "for": ["text"], "run": "url", "url": "https://search.brave.com/search?q={q}"},
            ], "disable": ["shorten"]}, open(path, "w"))
            reg = {a["id"]: a for a in am.registry(path)}
            self.assertIn("wiki", reg)
            self.assertEqual(reg["search"]["label"], "Brave")  # overrides the built-in
            self.assertNotIn("shorten", reg)
            for bad in ("bad1", "bad2", "bad3", "bad id!"):
                self.assertNotIn(bad, reg)
        self.assertEqual(am.load_user_registry("/nonexistent/x.json"), ([], set()))


class Running(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.asked = []
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(am, "_data_dir", return_value=self.tmp.name)
        p.start(); self.addCleanup(p.stop)

    def emit(self, ev, data): self.events.append((ev, data))
    def ask(self, prompt, title=""): self.asked.append((prompt, title))

    def run_chip(self, text, action, env=None, files=None, confirmed=False):
        env = env or FakeEnv()
        am.remember(am.classify(text, files, exists=lambda p: True))
        return am.run_action(action, self.emit, env, self.ask, confirmed=confirmed, reg=am.BUILTIN), env

    def test_eight_actions_run(self):
        done = []
        # 1 search, 2 translate: open a link built from the text
        _, env = self.run_chip("hello world", "search")
        self.assertIn("duckduckgo.com/?q=hello+world", env.opened[0]); done.append("search")
        _, env = self.run_chip("bonjour", "translate")
        self.assertIn("translate.google.com", env.opened[0]); done.append("translate")
        # 3 todo, 4 note
        self.run_chip("buy milk", "todo")
        self.assertIn("- [ ] buy milk", open(os.path.join(self.tmp.name, "Nimbus todo.md")).read()); done.append("todo")
        with mock.patch("quick.add_note", return_value={"say": "Noted"}) as n:
            self.run_chip("remember this", "note")
            n.assert_called_once_with("remember this"); done.append("note")
        # 5 ask the AI (summarise)
        self.run_chip("long text " * 60, "summarise")
        self.assertTrue(self.asked[-1][0].startswith("Summarise")); done.append("summarise")
        # 6 explain error
        self.run_chip("Traceback (most recent call last):\n  File \"a.py\", line 2\nKeyError: 'x'", "explain")
        self.assertIn("KeyError", self.asked[-1][0]); done.append("explain")
        # 7 open url, 8 summarise page
        _, env = self.run_chip("https://example.com", "open_url")
        self.assertEqual(env.opened, ["https://example.com"]); done.append("open_url")
        env = FakeEnv(); env.pages["https://example.com"] = "<html><body><p>" + "Real page text. " * 20 + "</p></body></html>"
        self.run_chip("https://example.com", "summarise_page", env)
        self.assertIn("Real page text", self.asked[-1][0]); done.append("summarise_page")
        # 9 pretty json, 10 minify
        _, env = self.run_chip('{"a":[1,2]}', "pretty_json")
        self.assertEqual(json.loads(env.clipboard), {"a": [1, 2]}); self.assertIn("\n", env.clipboard); done.append("pretty_json")
        _, env = self.run_chip('{ "a" : [1, 2] }', "minify_json")
        self.assertEqual(env.clipboard, '{"a":[1,2]}'); done.append("minify_json")
        # 11 convert
        r, _ = self.run_chip("10 km", "convert")
        self.assertIn("6.21 mi", r); done.append("convert")
        # 12 copy path
        _, env = self.run_chip("", "copy_path", files=["/x/y.txt"])
        self.assertEqual(env.clipboard, "/x/y.txt"); done.append("copy_path")
        # 13 compress
        f = os.path.join(self.tmp.name, "a.txt"); open(f, "w").write("data")
        self.run_chip("", "compress", files=[f])
        self.assertTrue(os.path.exists(f + ".zip")); done.append("compress")
        # 14 search error
        _, env = self.run_chip("Traceback (most recent call last):\n  File \"a.py\", line 2\nKeyError: 'x'", "search_error")
        self.assertIn("KeyError", env.opened[0]); done.append("search_error")
        self.assertGreaterEqual(len(done), 8)

    def test_confirm_first(self):
        f = os.path.join(self.tmp.name, "m.txt"); open(f, "w").write("x")
        dest = os.path.join(self.tmp.name, "dest")
        reg = [{**a, "arg": dest} if a["id"] == "move_documents" else a for a in am.BUILTIN]
        am.remember(am.classify("", [f], exists=lambda p: True))
        r = am.run_action("move_documents", self.emit, FakeEnv(), reg=reg)
        self.assertEqual(r, "waiting for confirmation")
        self.assertTrue(os.path.exists(f))  # nothing moved yet
        card = self.events[-1][1]
        self.assertEqual(card["confirm"]["id"], "move_documents")
        am.run_action("move_documents", self.emit, FakeEnv(), confirmed=True, reg=reg)
        self.assertFalse(os.path.exists(f))
        self.assertTrue(os.path.exists(os.path.join(dest, "m.txt")))

    def test_shorten_and_send_need_confirmation(self):
        env = FakeEnv(); env.pages = {}
        am.remember(am.classify("https://example.com"))
        for a in ("shorten", "send_phone"):
            self.assertEqual(am.run_action(a, self.emit, env, reg=am.BUILTIN), "waiting for confirmation")
        self.assertIsNone(env.clipboard)

    def test_move_never_overwrites(self):
        dest = os.path.join(self.tmp.name, "d"); os.makedirs(dest)
        open(os.path.join(dest, "m.txt"), "w").write("old")
        f = os.path.join(self.tmp.name, "m.txt"); open(f, "w").write("new")
        reg = [{**a, "arg": dest} if a["id"] == "move_documents" else a for a in am.BUILTIN]
        am.remember(am.classify("", [f], exists=lambda p: True))
        am.run_action("move_documents", self.emit, FakeEnv(), confirmed=True, reg=reg)
        self.assertEqual(open(os.path.join(dest, "m.txt")).read(), "old")
        self.assertEqual(open(os.path.join(dest, "m (2).txt")).read(), "new")

    def test_wrong_kind_and_no_selection(self):
        am.remember(am.classify("plain words"))
        self.assertEqual(am.run_action("compress", self.emit, FakeEnv(), reg=am.BUILTIN), "does not apply")
        self.assertEqual(am.run_action("nope", self.emit, FakeEnv(), reg=am.BUILTIN), "unknown action")
        am.LAST["sel"] = None
        self.assertEqual(am.run_action("search", self.emit, FakeEnv(), reg=am.BUILTIN), "no selection")

    def test_shell_action_uses_argv_not_a_shell(self):
        spec = {"id": "x", "label": "Echo", "icon": "bolt", "for": ["text"], "run": "shell", "argv": ["echo", "{text}"]}
        am.remember(am.classify("hi; rm -rf /"))
        with mock.patch("subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="ok", stderr="")
            am.run_action("x", self.emit, FakeEnv(), reg=[spec])
        self.assertEqual(run.call_args[0][0], ["echo", "hi; rm -rf /"])
        self.assertNotIn("shell", run.call_args[1])

    def test_menu_card_and_hotkey(self):
        ok = am.show_menu(self.emit, FakeEnv(primary="https://example.com"))
        self.assertTrue(ok)
        card = self.events[-1][1]
        self.assertEqual((card["type"], card["kind"]), ("actions", "url"))
        self.assertEqual(card["chips"][0]["id"], "open_url")
        self.assertTrue(next(c for c in card["chips"] if c["id"] == "shorten")["confirm"])
        self.events.clear()
        self.assertFalse(am.show_menu(self.emit, FakeEnv()))
        self.assertEqual(self.events[-1][1]["title"], "Nothing selected")

    def test_card_action_dispatch(self):
        am.remember(am.classify("some text"))
        with mock.patch.object(am, "registry", return_value=am.BUILTIN):
            am.card_action({"id": "search"}, self.emit, FakeEnv())
            am.card_action({"id": "cancel"}, self.emit, FakeEnv())
        self.assertEqual(self.events[-1][1]["type"], "cancelled")


class Voice(unittest.TestCase):
    def test_match(self):
        m = lambda t: am.voice_match(t, am.BUILTIN)
        self.assertEqual(m("do translate on this"), ("Translate", "translate"))
        self.assertEqual(m("Nimbus, run summarise on the selection"), ("Summarise", "summarise"))
        self.assertEqual(m("apply pretty print to this"), ("Pretty-print", "pretty_json"))
        self.assertEqual(m("use qr code on that"), ("QR code", "qr"))
        self.assertEqual(m("summarize this selection"), ("Summarise", "summarise"))
        self.assertEqual(m("what can I do with this"), ("Actions", "menu"))
        self.assertIsNone(m("do the dishes on this"))
        self.assertIsNone(m("what time is it"))
        self.assertIsNone(m("open spotify"))

    def test_voice_run_reads_fresh_selection(self):
        events = []
        env = FakeEnv(primary="guten tag")
        am.voice_run("translate", lambda e, d: events.append((e, d)), env=env)
        self.assertIn("guten+tag", env.opened[0])


class Wiring(unittest.TestCase):
    def test_fast_path_routes_voice(self):
        import nimbusd
        label, actions = nimbusd.fast_path("do translate on this", mock.Mock(up=False))
        self.assertEqual(label, "Translate")
        self.assertEqual(actions, [{"do": "universal", "name": "translate"}])


if __name__ == "__main__":
    unittest.main()
