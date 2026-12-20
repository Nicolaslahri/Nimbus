import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from loops import action
from loops.runtime import LoopError


class FLoop:
    def __init__(self, id, name, kind):
        self.id, self.name, self.kind, self.state = id, name, kind, "running"
        self.label = kind


class FakeReg:
    def __init__(self):
        self.ls, self.started, self.calls, self.n = [], [], [], 0
        self.fail = None

    def list(self):
        return list(self.ls)

    def start(self, spec):
        if self.fail:
            raise self.fail
        self.n += 1
        l = FLoop(f"L{self.n}", spec.get("name") or spec["kind"], spec["kind"])
        self.ls.append(l)
        self.started.append(spec)
        return l

    def _t(self, sel):
        return [l for l in self.ls if sel in (l.id, l.name, l.kind)]

    def stop(self, sel=None, why=""):
        ls = self._t(sel)
        for l in ls:
            self.ls.remove(l)
        self.calls.append(("stop", sel))
        return ls

    def stop_all(self, why=""):
        ls, self.ls = self.ls, []
        self.calls.append(("stop_all",))
        return ls

    def pause(self, sel=None, why=""):
        ls = self._t(sel)
        self.calls.append(("pause", sel))
        return ls

    def pause_all(self, why="", only_input=False):
        self.calls.append(("pause_all", only_input))
        return list(self.ls)

    def resume(self, sel=None):
        self.calls.append(("resume", sel))
        return self._t(sel)

    def resume_all(self):
        self.calls.append(("resume_all",))
        return list(self.ls)

    def adjust(self, sel, op, amount=None):
        self.calls.append(("adjust", sel, op, amount))
        ls = self._t(sel) if sel else self.ls[-1:]
        return ls[0] if ls else None


def v(**a):
    return action.validate({"do": "loop", **a})


class Validate(unittest.TestCase):
    def test_scroll(self):
        ok, s = v(kind="scroll", params={"speed": "slowly", "dir": "up", "junk": 1})
        self.assertTrue(ok)
        self.assertEqual(s, {"kind": "scroll", "params": {"speed": 0.5, "dir": -1}, "limits": {}})

    def test_kinds_all_valid(self):
        for k in ("scroll", "skip_ads", "keep_awake", "refresh"):
            self.assertTrue(v(kind=k)[0], k)

    def test_unknown_kind_lists(self):
        ok, e = v(kind="juggle")
        self.assertFalse(ok)
        self.assertIn("scroll", e)
        self.assertIn("keep_awake", e)
        self.assertFalse(v()[0])

    def test_alias(self):
        self.assertEqual(v(kind="Reload")[1]["kind"], "refresh")

    def test_clamps(self):
        s = v(kind="scroll", params={"speed": 99}, limits={"max_s": 10**9})[1]
        self.assertEqual(s["params"]["speed"], 8.0)
        self.assertEqual(s["limits"]["max_s"], 28800)
        self.assertEqual(v(kind="scroll", params={"speed": 0})[1]["params"]["speed"], 0.1)
        self.assertEqual(v(kind="scroll", limits={"max_s": -5})[1]["limits"]["max_s"], 1)
        self.assertEqual(v(kind="refresh", params={"every_s": 0.01})[1]["params"]["every_s"], 1.0)
        self.assertEqual(v(kind="hold_volume", params={"level": 500})[1]["params"]["level"], 100)
        self.assertEqual(v(kind="scroll", limits={"max_minutes": 5000})[1]["limits"]["max_s"], 28800)

    def test_defaults(self):
        self.assertEqual(v(kind="refresh")[1]["params"]["every_s"], 60.0)
        self.assertEqual(v(kind="click")[1]["params"]["text"], "next")
        self.assertEqual(v(kind="hold_volume")[1]["params"]["level"], 25)

    def test_watch_needs_target(self):
        self.assertFalse(v(kind="watch")[0])
        ok, s = v(kind="watch", params={"text": "build passed", "notify": True})
        self.assertTrue(ok)
        self.assertTrue(s["params"]["notify"])

    def test_until(self):
        s = v(kind="refresh", params={"every": 30, "until": {"change": "price"}})[1]
        self.assertEqual(s["params"], {"every_s": 30.0, "until": {"change": "price"}})
        self.assertFalse(v(kind="refresh", params={"until": {}})[0])

    def test_bad_values_never_raise(self):
        for bad in (None, 5, "x", [], {"kind": []}, {"kind": "scroll", "params": 3},
                    {"kind": "scroll", "params": {"speed": "abc"}}, {"kind": "scroll", "limits": "x"},
                    {"kind": "scroll", "params": {"speed": float("nan")}}):
            ok, r = action.validate(bad)
            self.assertFalse(ok)
            self.assertIsInstance(r, str)

    def test_name_and_stop_on(self):
        s = v(kind="scroll", name="  My Feed!! ", limits={"stop_on": ["Blur", "bogus", "takeover", "blur"]})[1]
        self.assertEqual(s["name"], "my-feed")
        self.assertEqual(s["limits"]["stop_on"], ["blur", "takeover"])

    def test_ops(self):
        self.assertEqual(v(op="Cancel", id="feed")[1], {"op": "stop", "id": "feed"})
        self.assertEqual(v(op="set", amount="fast")[1]["amount"], 2.0)
        self.assertEqual(v(op="set", amount=50)[1]["amount"], 8.0)
        self.assertFalse(v(op="set")[0])
        ok, e = v(op="explode")
        self.assertFalse(ok)
        self.assertIn("stop_all", e)
        self.assertEqual(v(op="faster", amount="half")[1]["amount"], "half")

    def test_exports(self):
        self.assertLessEqual(len(action.PROMPT_SNIPPET), 900)
        for k in action.KINDS:
            self.assertIn(k, action.PROMPT_SNIPPET)
        self.assertEqual(action.SCHEMA["type"], "object")
        self.assertEqual(action.SCHEMA["properties"]["kind"]["enum"], list(action.KINDS))


class Run(unittest.TestCase):
    def setUp(self):
        self.r = FakeReg()

    def test_start(self):
        said = []
        o = action.run({"do": "loop", "kind": "scroll", "params": {"speed": "slow"}, "name": "feed"}, self.r, said.append)
        self.assertTrue(o["ok"])
        self.assertEqual(o["id"], "L1")
        self.assertEqual(said, [o["say"]])
        self.assertEqual(self.r.started[0]["params"]["speed"], 0.5)

    def test_daemon_like_owner_and_str(self):
        class D:
            loops = self.r
        o = action.run({"kind": "keep_awake"}, D())
        self.assertTrue(o["ok"])
        self.assertEqual(str(o), o["say"])

    def test_invalid_and_errors(self):
        o = action.run({"kind": "nope"}, self.r)
        self.assertEqual((o["ok"], o["id"]), (False, None))
        self.assertIn("scroll", o["say"])
        self.r.fail = LoopError("6 loops are already running")
        o = action.run({"kind": "scroll"}, self.r)
        self.assertFalse(o["ok"])
        self.assertIn("6 loops", o["say"])
        self.r.fail = RuntimeError("boom")
        self.assertFalse(action.run({"kind": "scroll"}, self.r)["ok"])
        self.assertFalse(action.run({"kind": "scroll"}, None)["ok"])

    def test_say_failure_is_swallowed(self):
        def bad(_):
            raise ValueError
        self.assertTrue(action.run({"kind": "scroll"}, self.r, bad)["ok"])

    def test_control_by_name(self):
        action.run({"kind": "scroll", "name": "feed"}, self.r)
        action.run({"kind": "refresh", "name": "price"}, self.r)
        o = action.run({"op": "stop", "name": "price"}, self.r)
        self.assertTrue(o["ok"])
        self.assertEqual(o["id"], "L2")
        self.assertEqual([l.name for l in self.r.ls], ["feed"])
        self.assertFalse(action.run({"op": "stop", "id": "ghost"}, self.r)["ok"])

    def test_stop_variants(self):
        action.run({"kind": "scroll"}, self.r)
        action.run({"kind": "skip_ads"}, self.r)
        self.assertTrue(action.run({"op": "stop_all"}, self.r)["ok"])
        self.assertEqual(self.r.ls, [])
        o = action.run({"op": "stop"}, self.r)
        self.assertEqual(o["say"], "Nothing to stop.")

    def test_pause_resume(self):
        action.run({"kind": "scroll", "name": "feed"}, self.r)
        action.run({"op": "pause"}, self.r)
        action.run({"op": "pause", "id": "feed"}, self.r)
        action.run({"op": "resume"}, self.r)
        action.run({"op": "resume", "id": "feed"}, self.r)
        self.assertEqual([c[0] for c in self.r.calls], ["pause_all", "pause", "resume_all", "resume"])

    def test_adjust_ops(self):
        action.run({"kind": "scroll", "name": "feed"}, self.r)
        for op in ("faster", "slower", "reverse", "more", "less"):
            self.assertTrue(action.run({"op": op}, self.r)["ok"], op)
        o = action.run({"op": "set", "amount": "slow", "id": "feed"}, self.r)
        self.assertEqual(self.r.calls[-1], ("adjust", "feed", "set", 0.5))
        self.assertTrue(o["ok"])
        self.r.ls.clear()
        self.assertFalse(action.run({"op": "faster"}, self.r)["ok"])

    def test_list(self):
        self.assertTrue(action.run({"op": "list"}, self.r)["ok"])


class PhrasesFeedAction(unittest.TestCase):
    """Every loop the model-free phrases start must pass validate(), or the fast path says 'unknown loop kind'."""
    SAMPLES = ["keep scrolling slowly", "keep skipping ads", "keep refreshing this page every 30 seconds until the price drops",
               "keep refreshing until in stock appears", "read this article aloud and scroll along",
               "keep clicking next every 10 seconds", "tell me when the download finishes",
               "watch this page and tell me when the build finishes", "tell me when the price drops on this page",
               "tell me when this page changes", "tell me when sold out appears on this page", "tell me when ffmpeg finishes",
               "let me know when pid 4242 exits", "keep my pc awake for 2 hours", "keep the volume low while I'm on a call",
               "keep the volume at 30%", "sleep timer 30 minutes"]

    def test_every_phrase_validates(self):
        from loops import phrases
        for t in self.SAMPLES:
            m = phrases.match(t)
            self.assertIsNotNone(m, t)
            for a in m["actions"]:
                ok, spec = action.validate(a)
                self.assertTrue(ok, f"{t}: {spec}")

    def test_params_survive_validation(self):
        from loops import phrases
        ok, spec = action.validate(phrases.match("sleep timer 30 minutes")["actions"][0])
        self.assertEqual(spec["params"]["for_s"], 1800)
        ok, spec = action.validate(phrases.match("tell me when the price drops on this page")["actions"][0])
        self.assertEqual(spec["params"]["change"], "price")
        ok, spec = action.validate(phrases.match("let me know when pid 4242 exits")["actions"][0])
        self.assertEqual(spec["params"]["pid"], 4242)

    def test_new_kinds_reject_bad_input(self):
        self.assertFalse(action.validate({"do": "loop", "kind": "watch_process"})[0])
        self.assertFalse(action.validate({"do": "loop", "kind": "sleep_timer"})[0])
        self.assertFalse(action.validate({"do": "loop", "kind": "watch_page", "params": {"regex": "("}})[0])
        self.assertFalse(action.validate({"do": "loop", "kind": "watch_page"})[0])


if __name__ == "__main__":
    unittest.main()
