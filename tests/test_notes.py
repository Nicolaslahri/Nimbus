import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import time
import unittest

from unittest import mock

import notes
import quick


class NotesCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        p = mock.patch.object(quick, "_tn_active", lambda: False)  # no task service set up: the local todo list answers
        p.start()
        self.addCleanup(p.stop)
        self.old = os.environ.get("NIMBUS_NOTES_DIR")
        os.environ["NIMBUS_NOTES_DIR"] = os.path.join(self.tmp.name, "vault")
        notes._cache.clear()
        self.emitted = []

    def tearDown(self):
        if self.old is None:
            os.environ.pop("NIMBUS_NOTES_DIR", None)
        else:
            os.environ["NIMBUS_NOTES_DIR"] = self.old
        self.tmp.cleanup()

    def say(self, text):
        m = quick.match(text)
        self.assertIsNotNone(m, text)
        quick.run(m[1], lambda k, v: self.emitted.append((k, v)))
        return m[1], [v for k, v in self.emitted if k == "say"][-1], [v for k, v in self.emitted if k == "card"][-1]

    def test_note_goes_to_daily_markdown(self):
        args, said, card = self.say("note that the gate code is 4471")
        self.assertEqual(args["do"], "note")
        path = notes._daily_path()
        txt = open(path, encoding="utf-8").read()
        self.assertTrue(txt.startswith("# "))
        self.assertRegex(txt, r"- \d\d:\d\d The gate code is 4471")
        self.assertEqual(card["type"], "notes")

    def test_search_finds_notes_and_other_vault_files(self):
        self.say("note that the gate code is 4471")
        self.say("take a note: call the dentist about the crown")
        os.makedirs(os.path.join(notes.notes_dir(), ".obsidian"))
        open(os.path.join(notes.notes_dir(), ".obsidian", "x.md"), "w").write("gate secret hidden\n")
        open(os.path.join(notes.notes_dir(), "House.md"), "w").write("# House\nThe gate opener battery is in the drawer\n")
        _, said, card = self.say("what did I note about the gate?")
        self.assertEqual(len(card["items"]), 2)
        self.assertTrue(any("4471" in i for i in card["items"]))
        self.assertFalse(any("hidden" in i for i in card["items"]))
        _, said, card = self.say("what did I note about the dentist")
        self.assertIn("crown", said)
        _, said, card = self.say("what did I note about boats")
        self.assertEqual(card["items"], [])

    def test_search_sees_edits(self):
        self.say("note that alpha")
        notes.search("alpha")
        with open(notes._daily_path(), "a", encoding="utf-8") as f:
            f.write("- 23:59 alpha beta added later, longer\n")
        self.assertEqual(len(notes.search("alpha")), 2)

    def test_todos(self):
        self.say("add buy oat milk to my todo list")
        self.say("add to my todo: call the plumber")
        a, said, card = self.say("show my todos")
        self.assertEqual(a["do"], "todo_list")
        self.assertEqual(set(card["items"]), {"☐ Buy oat milk", "☐ Call the plumber"})
        a, said, card = self.say("done with the milk")
        self.assertEqual(a["do"], "todo_done")
        txt = open(os.path.join(notes.notes_dir(), "Todos.md"), encoding="utf-8").read()
        self.assertRegex(txt, r"- \[x\] Buy oat milk ➕ \d{4}-\d\d-\d\d ✅ \d{4}-\d\d-\d\d")
        self.assertIn("- [ ] Call the plumber", txt)
        _, _, card = self.say("my todos")
        self.assertEqual(card["items"], ["☐ Call the plumber"])

    def test_done_without_matching_todo_falls_through(self):
        self.say("todo: water the plants")
        self.assertIsNone(quick.match("done with the report"))
        self.assertIsNone(quick.match("finished it"))

    def test_done_tie_asks(self):
        self.say("add email Sam to my todo list")
        self.say("add email Dana to my todo list")
        a, said, card = self.say("done with email")
        self.assertTrue(said.startswith("Which one"))
        txt = open(os.path.join(notes.notes_dir(), "Todos.md"), encoding="utf-8").read()
        self.assertNotIn("[x]", txt)

    def test_notes_dir_setting(self):
        os.environ.pop("NIMBUS_NOTES_DIR")
        cfg = os.path.join(self.tmp.name, "cfg")
        old = (notes.CONFIG_DIR, notes.CONFIG)
        notes.CONFIG_DIR, notes.CONFIG = cfg, os.path.join(cfg, "config.json")
        try:
            os.makedirs(cfg)
            json.dump({"keep": 1}, open(notes.CONFIG, "w"))
            target = os.path.join(self.tmp.name, "My Vault")
            m = quick.match(f"use {target} as my notes folder")
            self.assertEqual(m[1]["do"], "notes_dir")
            quick.run(m[1], lambda k, v: None)
            self.assertEqual(notes.notes_dir(), target)
            self.assertEqual(json.load(open(notes.CONFIG))["keep"], 1)
            self.say("note that it works")
            self.assertTrue(os.path.isdir(os.path.join(target, "Daily")))
        finally:
            notes.CONFIG_DIR, notes.CONFIG = old

    def test_other_commands_untouched(self):
        self.assertEqual(quick.match("what time is it")[1]["do"], "say_time")
        self.assertEqual(quick.match("remind me in 5 minutes to stretch")[1]["do"], "rem_add")

    def test_search_speed(self):
        d = os.path.join(notes.notes_dir(), "big")
        os.makedirs(d)
        for i in range(300):
            open(os.path.join(d, f"n{i}.md"), "w").write("\n".join(f"line {j} about topic{i % 20} and stuff" for j in range(40)))
        notes.search("topic3")
        t = time.perf_counter()
        r = notes.search("topic3 stuff")
        self.assertTrue(r)
        self.assertLess(time.perf_counter() - t, 1.0)


if __name__ == "__main__":
    unittest.main()
