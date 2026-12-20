import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import tempfile
import time
import unittest
from unittest import mock

import routines


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(routines, "PATH", os.path.join(self.tmp.name, "routines.json"))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def run_op(self, text, history=None, resolver=None, confirm=lambda s: True):
        a = routines.parse_manage(text)
        self.assertIsNotNone(a, text)
        return routines.apply(a, history or [], resolver or (lambda s: ("x", [{"do": "open"}])), confirm)


class Parse(Base):
    def test_create_phrases(self):
        a = routines.parse_manage("When I say start work, open spotify and turn on do not disturb")
        self.assertEqual((a["op"], a["name"]), ("create", "start work"))
        self.assertEqual(a["steps"], ["open spotify", "turn on do not disturb"])
        a = routines.parse_manage("when I say wind down do pause the music, then lock the screen")
        self.assertEqual((a["name"], a["steps"]), ("wind down", ["pause the music", "lock the screen"]))
        a = routines.parse_manage("create a routine called focus that turns on dnd and mutes the mic")
        self.assertEqual(a["name"], "focus")
        self.assertEqual(len(a["steps"]), 2)

    def test_history_phrases(self):
        a = routines.parse_manage("save what you just did as morning")
        self.assertEqual((a["op"], a["name"], a["count"]), ("save_history", "morning", 1))
        a = routines.parse_manage("save the last three things as standup")
        self.assertEqual((a["name"], a["count"]), ("standup", 3))
        a = routines.parse_manage("Nimbus, save that as a routine called evening.")
        self.assertEqual((a["name"], a["count"]), ("evening", 1))

    def test_not_routines(self):
        for t in ("what time is it", "open spotify", "delete the file", "what's the weather", "play lofi", "turn on dnd"):
            self.assertIsNone(routines.parse_manage(t), t)

    def test_list_and_delete(self):
        self.assertEqual(routines.parse_manage("list my routines")["op"], "list")
        self.assertEqual(routines.parse_manage("what routines do I have")["op"], "list")
        a = routines.parse_manage("delete the start work routine")
        self.assertEqual((a["op"], a["name"]), ("delete", "start work"))


class Lifecycle(Base):
    def test_create_find_edit_delete(self):
        msg = self.run_op("when I say start work, open spotify and turn on dnd")
        self.assertIn("Saved routine start work", msg)
        self.assertIn("all instant", msg)
        name, rt = routines.find("Nimbus, run my start work routine.")
        self.assertEqual(name, "start work")
        self.assertEqual(routines.find("start work")[0], "start work")
        self.assertIsNone(routines.find("start working"))
        self.assertIn("open spotify", self.run_op("what does start work do"))
        self.run_op("add open slack to start work routine")
        self.assertEqual(len(routines.load()["start work"]["steps"]), 3)
        self.run_op("remove step 2 from start work routine")
        self.assertEqual(routines.load()["start work"]["steps"], ["open spotify", "open slack"])
        self.run_op("remove slack from start work routine")
        self.assertEqual(routines.load()["start work"]["steps"], ["open spotify"])
        self.run_op("rename start work routine to workday")
        self.assertIn("workday", routines.load())
        self.assertNotIn("start work", routines.load())
        self.assertIn("workday", self.run_op("list my routines"))
        self.assertIn("kept", self.run_op("delete workday routine", confirm=lambda s: False))
        self.assertIn("workday", routines.load())
        self.assertIn("Deleted", self.run_op("delete workday routine"))
        self.assertEqual(routines.load(), {})

    def test_slow_steps_reported(self):
        res = lambda s: ("x", []) if "spotify" in s else None
        msg = self.run_op("when I say start work, open spotify, then summarise my inbox", resolver=res)
        self.assertIn("1 will use the model", msg)

    def test_save_history_skips_failures_and_routines(self):
        now = time.time()
        hist = [{"at": now - 10, "request": "open spotify", "result": "done"},
                {"at": now - 8, "request": "do something odd", "result": "stopped"},
                {"at": now - 6, "request": "turn on dnd", "result": "done"},
                {"at": now - 4, "request": "save that as x", "result": "done"},
                {"at": now - 9999, "request": "ancient", "result": "done"}]
        msg = self.run_op("save the last two things as morning", history=hist)
        self.assertEqual(routines.load()["morning"]["steps"], ["open spotify", "turn on dnd"])
        self.assertIn("Saved routine morning", msg)
        self.assertIn("nothing recent", self.run_op("save that as y", history=[]))

    def test_alias(self):
        self.run_op("when I say start work, open spotify")
        self.run_op("when I say begin, run the start work routine")
        self.assertEqual(routines.find("begin")[0], "start work")

    def test_refuses_nesting_and_junk(self):
        self.assertIn("cannot contain", self.run_op("when I say foo, list my routines"))
        self.assertEqual(routines.load(), {})

    def test_no_nesting_while_resolving(self):
        self.run_op("when I say a, open spotify")
        seen = []
        rs = routines.load()
        routines.expand("b", {"steps": ["a"]}, lambda s: seen.append(routines.find(s)) or None)
        self.assertEqual(seen, [None])
        self.assertIsNotNone(routines.find("a", rs))


class Expand(Base):
    def test_sensitive_gets_confirm(self):
        table = {"open spotify": ("o", [{"do": "open", "target": "spotify"}]),
                 "message mom on whatsapp hi": ("w", [{"do": "whatsapp", "to": "mom", "text": "hi"}]),
                 "shut down": ("p", [{"do": "quick", "args": {"do": "power", "what": "shutdown"}}])}
        rt = {"steps": list(table)}
        say, acts, slow = routines.expand("x", rt, table.get)
        self.assertEqual(slow, [])
        self.assertEqual([a["do"] for a in acts], ["open", "confirm_step", "whatsapp", "confirm_step", "quick"])
        self.assertIn("3 steps", say)

    def test_model_request(self):
        r = routines.model_request("x", {"steps": ["a", "b"]})
        self.assertIn("1) a.", r)
        self.assertIn("2) b.", r)


class DaemonHook(Base):
    def test_fast_path_runs_routine_without_model(self):
        import nimbusd
        self.run_op("when I say start work, pause and open spotify")
        bridge = mock.Mock(up=False)
        got = nimbusd.fast_path("start work", bridge)
        self.assertIsNotNone(got)
        self.assertIn("Running start work", got[0])
        self.assertGreaterEqual(len(got[1]), 2)
        got = nimbusd.fast_path("when I say go home, pause", bridge)
        self.assertEqual(got[1][0]["op"], "create")

    def test_unknown_step_falls_through(self):
        import nimbusd
        self.run_op("when I say weird, open spotify, then write a poem about owls")
        self.assertIsNone(nimbusd.fast_path("weird", mock.Mock(up=False)))
        self.assertIsNotNone(routines.find("weird"))


if __name__ == "__main__":
    unittest.main()
