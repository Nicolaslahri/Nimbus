import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

import macros
from tests.winpaths import assert_mode  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        p = patch.object(macros, "PATH", os.path.join(self.dir.name, "nimbus", "macros.json"))
        p.start()
        self.addCleanup(p.stop)
        macros.set_last("", [])

    steps = [{"do": "web_go", "url": "https://example.com/new"},
             {"do": "web_click", "el": {"role": "button", "name": "New invoice", "nth": 0}},
             {"do": "web_type", "el": {"role": "textbox", "name": "Client", "nth": 0}, "text": "Acme"},
             {"do": "key", "keys": "ctrl+s"}]


class Storage(Base):
    def test_round_trip(self):
        ok, msg = macros.save("Invoice", self.steps, "make an invoice")
        self.assertTrue(ok, msg)
        self.assertEqual(macros.names(), ["invoice"])
        self.assertEqual(len(macros.get("invoice")["steps"]), 4)
        assert_mode(self, macros.PATH, 0o600)
        self.assertFalse(os.path.exists(macros.PATH + ".tmp"))
        self.assertTrue(macros.forget("invoice"))
        self.assertFalse(macros.forget("invoice"))
        self.assertEqual(macros.names(), [])

    def test_corrupt_json_recovers(self):
        os.makedirs(os.path.dirname(macros.PATH))
        open(macros.PATH, "w").write("{not json")
        self.assertEqual(macros.names(), [])
        self.assertTrue(macros.save("a", self.steps)[0])
        open(macros.PATH, "w").write('{"macros": [1]}')
        self.assertEqual(macros.names(), [])

    def test_caps(self):
        for i in range(macros.MAX_MACROS):
            self.assertTrue(macros.save(f"m{i}", self.steps)[0])
        self.assertFalse(macros.save("extra", self.steps)[0])
        self.assertTrue(macros.save("m3", self.steps)[0])   # replacing is fine
        self.assertFalse(macros.save("long", [{"do": "key", "keys": "a"}] * 61)[0])
        self.assertTrue(macros.save("m4", [{"do": "key", "keys": "a"}] * 60)[0])


class Recorder(Base):
    def test_strips_coordinates_when_named(self):
        el = {"n": 7, "role": "button", "name": "Save"}
        s = macros.snapshot({"do": "web_click", "n": 7}, el, 0, [])
        self.assertNotIn("n", s)
        self.assertEqual(s["el"], {"role": "button", "name": "Save", "nth": 0})
        win = [{"focused": True, "app": "kitty", "lat": [0, 0], "lsize": [800, 600]}]
        s = macros.snapshot({"do": "click", "x": 10, "y": 20, "label": "OK"}, None, 0, win)
        self.assertNotIn("x", s)
        self.assertEqual(s["fallback"]["x"], 10)
        s = macros.snapshot({"do": "click", "x": 10, "y": 20}, None, 0, win)   # no name: keeps pixels
        self.assertEqual((s["x"], s["y"]), (10, 20))

    def test_skips_meta_actions(self):
        self.assertIsNone(macros.snapshot({"do": "macro_say", "text": "x"}, None, 0, []))

    def test_secrets_not_recorded_or_saved(self):
        pw = {"n": 3, "role": "textbox", "name": "Password"}
        self.assertEqual(macros.snapshot({"do": "web_type", "n": 3, "text": "hunter2"}, pw, 0, []), {"secret": True})
        key = {"do": "type", "text": "sk-abcdefghijklmnopqrstuvwx"}
        self.assertEqual(macros.snapshot(key, None, 0, []), {"secret": True})
        self.assertEqual(macros.snapshot({"do": "type", "text": "hello", "secret": True}, None, 0, []), {"secret": True})
        task = Mock(recorded=[], rec_secret=False, page={"elements": [pw]})
        macros.record(task, {"do": "web_type", "n": 3, "text": "hunter2"}, [], pw)
        self.assertEqual(task.recorded, [])
        self.assertTrue(task.rec_secret)
        macros.set_last("log in", [], True)
        self.assertFalse(macros.save("login", self.steps)[0])
        ok, msg = macros.save("login", self.steps + [{"do": "type", "text": "token: abcdef123456"}])
        self.assertFalse(ok)
        self.assertEqual(macros.names(), [])

    def test_nth_among_equals(self):
        els = [{"n": 1, "role": "button", "name": "Add"}, {"n": 2, "role": "button", "name": "Add"}]
        self.assertEqual(macros.element_nth(els, els[1]), 1)


class Replay(Base):
    def test_reground_by_role_and_name_after_reorder(self):
        el = {"role": "button", "name": "New invoice", "nth": 0}
        page = [{"n": 1, "role": "link", "name": "New invoice"}, {"n": 2, "role": "button", "name": "Help"},
                {"n": 3, "role": "button", "name": "New  Invoice"}]
        self.assertEqual(macros.reground(el, page)["n"], 3)
        page.reverse()
        self.assertEqual(macros.reground(el, page)["n"], 3)
        self.assertIsNone(macros.reground({"role": "button", "name": "Gone"}, page))
        two = [{"n": 5, "role": "button", "name": "Add"}, {"n": 9, "role": "button", "name": "Add"}]
        self.assertEqual(macros.reground({"role": "button", "name": "Add", "nth": 1}, two)["n"], 9)

    def test_desktop_fallback_needs_same_window(self):
        win = [{"focused": True, "app": "app", "lat": [0, 0], "lsize": [800, 600]}]
        s = macros.snapshot({"do": "click", "x": 10, "y": 20, "label": "OK"}, None, 0, win)
        self.assertEqual(macros.resolve_desktop(s, win)["x"], 10)
        moved = [{"focused": True, "app": "app", "lat": [5, 0], "lsize": [800, 600]}]
        with self.assertRaises(macros.MacroError):
            macros.resolve_desktop(s, moved)

    def test_prepare_sets_n_or_fails(self):
        task = Mock(page=None)
        task.d.bridge.up = True
        task.windows.return_value = []
        task.page_note.side_effect = lambda w: setattr(task, "page", {"elements": [{"n": 4, "role": "button", "name": "Go"}]})
        a = {"do": "web_click", "macro": "m", "step": 2, "el": {"role": "button", "name": "Go", "nth": 0}}
        self.assertEqual(macros.prepare(task, a, [])["n"], 4)
        a["el"]["name"] = "Nope"
        with patch.object(macros.time, "sleep"), self.assertRaises(macros.MacroError):
            macros.prepare(task, a, [])


class Phrases(Base):
    def setUp(self):
        super().setUp()
        macros.set_last("make invoice", self.steps)

    def test_table(self):
        h = macros.handle
        self.assertIn("Saved", h("save that as invoice")[0])
        self.assertEqual(macros.names(), ["invoice"])
        self.assertIn("Saved", h("remember how to do that as monthly report")[0])
        self.assertIn("Saved", h("Nimbus, save this as quick one.")[0])
        self.assertIn("invoice", h("list my macros")[0])
        self.assertIn("invoice", h("what macros do i have")[0])
        self.assertIn("1.", h("show macro invoice")[0])
        for p in ("run invoice", "do invoice", "run macro invoice", "Nimbus run the invoice", "play invoice"):
            r = h(p)
            self.assertIsNotNone(r, p)
            self.assertEqual([a["do"] for a in r[1]], ["web_go", "web_click", "web_type", "key"], p)
            self.assertEqual(r[1][1]["step"], 2)
        self.assertEqual(len(h("do that again")[1]), 4)
        self.assertEqual(len(h("repeat that")[1]), 4)
        self.assertIn("Forgot", h("forget macro invoice")[0])
        self.assertIn("No macro", h("forget macro invoice")[0])
        self.assertIn("No macro", h("run macro invoice")[0])
        self.assertIsNone(h("run the tests"))        # not a macro: the model handles it
        self.assertIsNone(h("do my homework"))
        self.assertIsNone(h("what's the weather"))

    def test_again_without_history_goes_to_model(self):
        macros.set_last("", [])
        self.assertIsNone(macros.handle("do that again"))
        self.assertIn("nothing", macros.handle("save that as x")[0].lower())

    def test_parameters(self):
        macros.handle("save that as client form, with Acme as the text")
        self.assertTrue(macros.get("client form")["param"])
        self.assertIn("needs a value", macros.handle("run client form")[0])
        acts = macros.handle("run client form with Globex")[1]
        self.assertEqual(acts[2]["text"], "Globex")
        self.assertEqual(macros.get("client form")["steps"][2]["text"], "{text}")   # stored form is unchanged
        self.assertIn("secret", macros.handle("run client form with sk-abcdefghijklmnopqrstuvwx")[0])
        self.assertIn("did not type", macros.handle("save that as bad, with Zed as the text")[0])

    def test_secret_run_refused(self):
        macros.set_last("login", [], True)
        self.assertIn("secret", macros.handle("save that as login")[0])
        self.assertEqual(macros.names(), [])


class WithDaemon(unittest.TestCase):
    def test_fast_path_hit(self):
        import nimbusd
        macros.set_last("x", [])
        with tempfile.TemporaryDirectory() as d, patch.object(macros, "PATH", os.path.join(d, "m.json")):
            macros.save("invoice", Base.steps)
            r = nimbusd.fast_path("run invoice", Mock(up=True))
            self.assertEqual(r[1][0]["macro"], "invoice")
            self.assertEqual(nimbusd.fast_path("list my macros", Mock(up=True))[1][0]["do"], "macro_say")

    def test_run_actions_records_and_replays(self):
        import nimbusd
        t = object.__new__(nimbusd.Task)
        t.stopped, t.n, t.dry, t.recorded, t.rec_secret = False, 0, False, [], False
        t.page = {"elements": [{"n": 1, "role": "button", "name": "Go"}, {"n": 2, "role": "textbox", "name": "Password"}]}
        t.d = Mock()
        t.d.bridge.up = True
        import takeover, verify
        t.gate, t.budget, t.observer = takeover.Gate(False, lambda *a: None), verify.Budget(40, 3), None  # what Task.__init__ makes
        t.point = lambda a: None
        t.act = Mock(return_value="ok")
        with patch.object(nimbusd, "emit"):
            res = t.run_actions([{"do": "web_click", "n": 1}, {"do": "web_type", "n": 2, "text": "pw"},
                                 {"do": "key", "keys": "ctrl+s"}], [])
        self.assertEqual(len(res), 3)
        self.assertEqual([s["do"] for s in t.recorded], ["web_click", "key"])
        self.assertNotIn("n", t.recorded[0])
        self.assertTrue(t.rec_secret)
        # replay: element numbers changed, the click still lands on "Go"
        t.recorded, t.page = [], None
        t.windows = lambda: []
        t.page_note = lambda w: setattr(t, "page", {"elements": [{"n": 9, "role": "button", "name": "Go"}]})
        step = macros.steps_to_actions({"steps": [{"do": "web_click", "el": {"role": "button", "name": "Go", "nth": 0}}]}, "m")
        with patch.object(nimbusd, "emit"):
            t.run_actions(step, [])
        self.assertEqual(t.act.call_args[0][0]["n"], 9)
        self.assertEqual(t.recorded[0]["el"]["name"], "Go")


if __name__ == "__main__":
    unittest.main()
