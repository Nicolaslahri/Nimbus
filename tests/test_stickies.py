import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import importlib
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

import quick
import stickies
from tests.winpaths import assert_mode  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        p = mock.patch.object(stickies, "PATH", os.path.join(self.dir.name, "nimbus", "stickies.json"))
        p.start()
        self.addCleanup(p.stop)

    def say(self, text):
        m = quick.match(text)
        self.assertIsNotNone(m, text)
        out = []
        quick.run(m[1], lambda kind, d: out.append((kind, d)))
        return out


class Words(unittest.TestCase):
    def test_create(self):
        a = stickies.match("make a sticky note: buy milk")
        self.assertEqual((a["op"], a["text"], a["color"]), ("create", "buy milk", ""))
        a = stickies.match("Make a red sticky note that says call mum")
        self.assertEqual((a["color"], a["text"]), ("pink", "call mum"))
        a = stickies.match("create a checklist sticky: milk, eggs and bread")
        self.assertEqual(a["items"], ["milk", "eggs", "bread"])
        self.assertEqual(stickies.match("new sticky note")["text"], "")
        self.assertEqual(stickies.match("sticky: buy milk")["text"], "buy milk")
        a = stickies.match("make a blue sticky note called groceries")
        self.assertEqual((a["color"], a["title"]), ("blue", "groceries"))

    def test_add_and_others(self):
        a = stickies.match("add eggs to my sticky")
        self.assertEqual((a["op"], a["text"]), ("add", "eggs"))
        self.assertEqual(stickies.match("add eggs to my groceries sticky")["name"], "groceries")
        self.assertEqual(stickies.match("add eggs to my yellow sticky")["color"], "yellow")
        self.assertEqual(stickies.match("check off milk on my sticky")["op"], "done")
        self.assertTrue(stickies.match("pin my sticky")["pinned"])
        self.assertFalse(stickies.match("unpin my sticky")["pinned"])
        self.assertEqual(stickies.match("delete my sticky note")["op"], "delete")
        self.assertEqual(stickies.match("make my sticky pink")["new_color"], "pink")
        self.assertEqual(stickies.match("show my stickies")["op"], "show")

    def test_not_ours(self):
        self.assertIsNone(stickies.match("what time is it"))
        self.assertIsNone(stickies.match("take a note buy milk"))
        self.assertEqual(quick.match("take a note buy milk")[1]["do"], "note")

    def test_quick_routes(self):
        self.assertEqual(quick.match("hey nimbus please add butter to my sticky")[1]["op"], "add")
        self.assertEqual(quick.match("add a sticky note buy milk")[1]["op"], "create")


class Store(Base):
    def test_voice_flow(self):
        out = self.say("make a sticky note: buy milk")
        card = [d for k, d in out if k == "card"][0]
        self.assertEqual(card["type"], "sticky")
        self.assertEqual(card["notes"][0]["text"], "buy milk")
        self.assertEqual(card["notes"][0]["color"], "yellow")
        self.say("add eggs, bread to my sticky")
        n = stickies.load()[0]
        self.assertEqual([i["t"] for i in n["items"]], ["eggs", "bread"])
        self.say("check off eggs on my sticky")
        self.assertTrue(stickies.load()[0]["items"][0]["done"])
        self.say("pin my sticky")
        self.assertTrue(stickies.load()[0]["pinned"])
        self.assertTrue(stickies.pinned_card()["pinned"])
        self.say("make my sticky green")
        self.assertEqual(stickies.load()[0]["color"], "green")

    def test_add_with_no_sticky_makes_one(self):
        self.say("add milk to my sticky")
        self.assertEqual(stickies.load()[0]["items"][0]["t"], "milk")

    def test_add_picks_by_name_and_colour(self):
        self.say("make a blue sticky note called groceries")
        self.say("make a pink sticky note called work")
        self.say("add eggs to my groceries sticky")
        self.say("add report to my pink sticky")
        by = {n["title"]: n for n in stickies.load()}
        self.assertEqual(by["groceries"]["items"][0]["t"], "eggs")
        self.assertEqual(by["work"]["items"][0]["t"], "report")

    def test_persisted_private_and_atomic(self):
        stickies.create("hello", "pink")
        self.assertEqual(stickies.load()[0]["text"], "hello")
        if os.name == "posix":
            assert_mode(self, stickies.PATH, 0o600)
        self.assertEqual([f for f in os.listdir(os.path.dirname(stickies.PATH)) if f.endswith(".tmp")], [])

    def test_corrupt_file_is_kept_and_replaced(self):
        os.makedirs(os.path.dirname(stickies.PATH))
        with open(stickies.PATH, "w") as f:
            f.write("{not json")
        self.assertEqual(stickies.load(), [])
        self.assertTrue(os.path.exists(stickies.PATH + ".bad"))
        stickies.create("ok")
        self.assertEqual(len(stickies.load()), 1)

    def test_load_sanitises(self):
        os.makedirs(os.path.dirname(stickies.PATH))
        with open(stickies.PATH, "w") as f:
            json.dump({"notes": [{"id": "a", "color": "nonsense", "items": ["x", {"t": ""}, 5]}, "junk"]}, f)
        n = stickies.load()
        self.assertEqual(len(n), 1)
        self.assertEqual((n[0]["color"], [i["t"] for i in n[0]["items"]]), ("yellow", ["x"]))

    def test_delete_always_asks(self):
        n = stickies.create("bye")
        out = self.say("delete my sticky")
        card = [d for k, d in out if k == "card"][0]
        self.assertEqual(card["confirm"], n["id"])
        self.assertEqual(len(stickies.load()), 1)  # voice never deletes
        self.assertFalse(stickies.delete(n["id"]))
        emitted = []
        stickies.action({"op": "delete", "id": n["id"]}, lambda *a: emitted.append(a))
        self.assertEqual(len(stickies.load()), 1)  # no confirm flag, still there
        stickies.action({"op": "delete", "id": n["id"], "confirm": True}, lambda *a: emitted.append(a))
        self.assertEqual(stickies.load(), [])

    def test_card_actions(self):
        emitted = []
        emit = lambda k, d: emitted.append((k, d))  # noqa: E731
        stickies.action({"op": "new", "color": "blue"}, emit)
        nid = stickies.load()[0]["id"]
        stickies.action({"op": "text", "id": nid, "text": "edited"}, emit)
        stickies.action({"op": "add_item", "id": nid, "text": "one"}, emit)
        stickies.action({"op": "add_item", "id": nid, "text": "two"}, emit)
        stickies.action({"op": "toggle", "id": nid, "item": 0, "done": True}, emit)
        stickies.action({"op": "item", "id": nid, "item": 1, "text": "second"}, emit)
        n = stickies.load()[0]
        self.assertEqual((n["text"], n["color"], [(i["t"], i["done"]) for i in n["items"]]),
                         ("edited", "blue", [("one", True), ("second", False)]))
        stickies.action({"op": "clear_done", "id": nid}, emit)
        self.assertEqual([i["t"] for i in stickies.load()[0]["items"]], ["second"])
        stickies.action({"op": "remove_item", "id": nid, "item": 0}, emit)
        self.assertEqual(stickies.load()[0]["items"], [])
        stickies.action({"op": "pin", "id": nid, "pinned": True}, emit)
        self.assertTrue(emitted[-1][1]["pinned"])
        stickies.action({"op": "ask_delete", "id": nid}, emit)
        self.assertEqual(emitted[-1][1]["confirm"], nid)
        stickies.action({"op": "text", "id": "nope", "text": "x"}, emit)
        self.assertEqual(emitted[-1][0], "say")
        stickies.action("garbage", emit)

    def test_pinned_sort_and_cap(self):
        a = stickies.create("a")
        stickies.create("b")
        stickies.update(a["id"], pinned=True)
        self.assertEqual(stickies.card()["notes"][0]["id"], a["id"])
        for _ in range(stickies.MAX_NOTES):
            try:
                stickies.create("x")
            except ValueError:
                break
        with self.assertRaises(ValueError):
            stickies.create("one more")
        self.assertLessEqual(len(stickies.card()["notes"]), stickies.CARD_NOTES)


class Windows(unittest.TestCase):
    def test_config_dir_on_windows(self):
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\n\AppData\Roaming"}):
            try:
                m = importlib.reload(stickies)
                self.assertTrue(m.CONFIG_DIR.startswith(r"C:\Users\n\AppData\Roaming"))
                self.assertTrue(m.CONFIG_DIR.endswith("nimbus"))
            finally:
                pass
        importlib.reload(stickies)

    def test_chmod_failure_is_harmless(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(stickies, "PATH", os.path.join(d, "s.json")), \
                mock.patch("os.chmod", side_effect=OSError("windows")):
            stickies.create("still works")
            self.assertEqual(stickies.load()[0]["text"], "still works")


if __name__ == "__main__":
    unittest.main()
