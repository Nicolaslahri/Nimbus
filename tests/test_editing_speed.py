"""editing/speed.py: spoken-phrase math, planning, and handlers against FakePremiere."""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import speed  # noqa: E402
from editing.core import NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def result(name, before, after, speed_=2.0, tt="video", **kw):
    r = {"name": name, "trackType": tt, "trackIndex": 0, "ok": True, "verified": True, "changed": True,
         "before": {"duration": before}, "after": {"duration": after}, "speed": speed_, "reversed": False,
         "mutations": 1, "warnings": []}
    r.update(kw)
    return r


class Math(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(speed.parse_amount("twice"), 2)
        self.assertEqual(speed.parse_amount("half"), 0.5)
        self.assertEqual(speed.parse_amount("2.5"), 2.5)
        self.assertEqual(speed.parse_amount("fifty"), 50)
        self.assertIsNone(speed.parse_amount(""))

    def test_speed_up_is_relative(self):
        self.assertEqual(speed.resolve_speed("up", "twice"), ("multiply", 2))
        self.assertEqual(speed.resolve_speed("up", "50", "%", "by"), ("multiply", 1.5))
        self.assertEqual(speed.resolve_speed("up", "3", "x"), ("multiply", 3))
        self.assertEqual(speed.resolve_speed("up", "200", "%", "to"), ("set", 2.0))
        self.assertEqual(speed.resolve_speed("up", None), ("multiply", 2.0))
        with self.assertRaises(SkillError):
            speed.resolve_speed("up", "0.5", "x")

    def test_slow_down(self):
        self.assertEqual(speed.resolve_speed("down", "50", "%", "to"), ("set", 0.5))
        self.assertEqual(speed.resolve_speed("down", "50", "%"), ("multiply", 0.5))
        self.assertEqual(speed.resolve_speed("down", "half", None, "by"), ("multiply", 0.5))
        self.assertEqual(speed.resolve_speed("down", "twice"), ("multiply", 0.5))
        self.assertEqual(speed.resolve_speed("down", "half", None, "to"), ("set", 0.5))
        self.assertEqual(speed.resolve_speed("down", None), ("multiply", 0.5))
        with self.assertRaises(SkillError):
            speed.resolve_speed("down", "100", "%")

    def test_set_is_absolute(self):
        self.assertEqual(speed.resolve_speed("set", "2", "x"), ("set", 2))
        self.assertEqual(speed.resolve_speed("set", "150", "%"), ("set", 1.5))
        self.assertEqual(speed.resolve_speed("set", "150"), ("set", 1.5))       # bare number above 10 is a percent
        self.assertEqual(speed.resolve_speed("set", "5"), ("set", 5))
        self.assertEqual(speed.resolve_speed("set", "half"), ("set", 0.5))
        with self.assertRaises(SkillError):
            speed.resolve_speed("set", None)

    def test_target_speed_and_range(self):
        self.assertEqual(speed.target_speed(0.5, "multiply", 2), 1.0)
        self.assertEqual(speed.target_speed(-2, "keep", 1), 2)
        self.assertEqual(speed.target_speed(1, "fit", 4, span=10), 2.5)
        speed.check_range(0.01)
        speed.check_range(100)
        with self.assertRaises(SkillError):
            speed.check_range(0.005)
        with self.assertRaises(SkillError):
            speed.check_range(101)

    def test_text(self):
        self.assertEqual(speed.fmt(5), "5 s")
        self.assertEqual(speed.fmt(2.25), "2.25 s")
        self.assertEqual(speed.fmt(75), "1:15")
        self.assertEqual(speed.pct_text(2), "200%")
        self.assertEqual(speed.pct_text(0.125), "12.5%")

    def test_overlap(self):
        a = {"start": 0, "end": 10, "nodeId": "a"}
        b = {"start": 10, "end": 20, "nodeId": "b"}
        self.assertIs(speed.find_overlap([a, b], a, 15), b)
        self.assertIsNone(speed.find_overlap([a, b], a, 5))                 # shorter: a gap, no overwrite
        self.assertIsNone(speed.find_overlap([a], a, 50))                   # nothing after it
        gap = {"start": 30, "end": 40, "nodeId": "c"}
        self.assertIsNone(speed.find_overlap([a, gap], a, 15))              # the gap absorbs it
        self.assertIs(speed.find_overlap([a, gap], a, 35), gap)

    def test_opts(self):
        self.assertEqual(speed.parse_opts(" and keep the pitch"), {"keep_pitch": True, "ripple": True})
        self.assertEqual(speed.parse_opts(" and let the pitch change")["keep_pitch"], False)
        self.assertEqual(speed.parse_opts(" without rippling")["ripple"], False)
        self.assertEqual(speed.parse_opts("")["ripple"], True)


class Phrases(unittest.TestCase):
    def slots(self, text):
        got = match(text)
        self.assertIsNotNone(got, text)
        return got[0].name, got[1]

    def test_routing(self):
        self.assertEqual(self.slots("speed this up twice")[0], "speed_up")
        self.assertEqual(self.slots("Nimbus, slow this to 50%")[0], "speed_slow")
        self.assertEqual(self.slots("make this 2x")[0], "speed_to")
        self.assertEqual(self.slots("make this twice as slow")[1]["dir"], "slow")
        self.assertEqual(self.slots("reverse this")[0], "speed_reverse_cmd")
        self.assertEqual(self.slots("freeze frame for 3 seconds")[1]["secs"], "3")
        self.assertEqual(self.slots("stretch this to 5 seconds")[1]["secs"], "5")

    def test_not_stolen(self):
        # phrases other skills or Premiere commands own must not land here
        for t in ("cut here", "add marker", "go to 5 seconds", "forward 5 seconds", "save project"):
            got = match(t)
            self.assertFalse(got and got[0].module.endswith("speed"), t)


def planner(timeline, **handlers):
    fake = FakePremiere(timeline)
    fake.on("nimbusSpeedApply", handlers.get("apply") or (lambda a: {"results": [], "mutations": 0}))
    for k, v in handlers.items():
        if k != "apply":
            fake.on(k, v)
    return fake


def base():
    return make_timeline(video=[[("Interview", 0, 10), ("Broll", 10, 20)]], audio=[[("Interview", 0, 10), ("Broll", 10, 20)]],
                         playhead=4.0)


class Handlers(unittest.TestCase):
    def test_speed_up_selected(self):
        tl = make_timeline(video=[[("Interview", 0, 10), ("Broll", 10, 20)]], audio=[[("Interview", 0, 10)]], selected=("Interview",))
        seen = {}

        def apply(a):
            seen.update(a)
            return {"mutations": 2, "results": [
                result("Interview", 10, 5, 2.0, "video", trailing=1, rippled=True),
                result("Interview", 10, 5, 2.0, "audio")]}
        fake = planner(tl, apply=apply)
        out = run_command(*match("speed this up twice"), ctx=fake.context())
        self.assertEqual(seen["mode"], "multiply")
        self.assertEqual(seen["speed"], 2)
        self.assertTrue(seen["pitch"] and seen["ripple"] and seen["linked"])
        specs = json.loads(seen["itemsJson"])
        self.assertEqual({(s["trackType"], s["nodeId"]) for s in specs}, {("video", "node-Interview"), ("audio", "node-Interview")})
        self.assertIn("Sped up 'Interview' to 200%: 10 s -> 5 s", out)
        self.assertIn("pitch kept", out)
        self.assertIn("later clips moved left", out)
        # two bridge calls: the timeline and one apply
        self.assertEqual([c[0] for c in fake.calls], ["nimbusTimeline", "nimbusSpeedApply"])

    def test_playhead_clip_when_nothing_selected(self):
        seen = {}
        fake = planner(base(), apply=lambda a: seen.update(a) or {"mutations": 1, "results": [result("Interview", 10, 20, 0.5, "video")]})
        ctx = fake.context()
        out = run_command(*match("slow this to 50%"), ctx=ctx)
        self.assertEqual((seen["mode"], seen["speed"]), ("set", 0.5))
        self.assertEqual([s["nodeId"] for s in json.loads(seen["itemsJson"])], ["node-Interview"])
        self.assertIn("Slowed 'Interview' to 50%: 10 s -> 20 s", out)

    def test_undo_group_counts_changes(self):
        from editing.core import HISTORY
        n0 = len(HISTORY.items)
        fake = planner(base(), apply=lambda a: {"mutations": 3, "results": [result("Interview", 10, 5, 2.0)]})
        run_command(*match("make this 2x"), ctx=fake.context())
        self.assertEqual(len(HISTORY.items), n0 + 1)
        self.assertEqual(HISTORY.items[-1][1], 3)

    def test_no_clip(self):
        fake = FakePremiere(make_timeline(video=[[("A", 0, 5)]], playhead=9))
        with self.assertRaises(SkillError):
            run_command(*match("speed this up"), ctx=fake.context())

    def test_locked_track(self):
        tl = make_timeline(video=[[("A", 0, 10)]], playhead=1)
        tl["tracks"]["video"][0]["locked"] = True
        with self.assertRaises(SkillError) as e:
            run_command(*match("speed this up"), ctx=FakePremiere(tl).context())
        self.assertIn("locked", str(e.exception))

    def test_range_checked_before_touching_premiere(self):
        fake = planner(base())
        with self.assertRaises(SkillError):
            run_command(*match("make this 200x"), ctx=fake.context())
        self.assertEqual(fake.called("nimbusSpeedApply"), [])

    def test_slowing_without_ripple_asks(self):
        fake = planner(base(), apply=lambda a: {"mutations": 1, "results": [result("Interview", 10, 20, 0.5)]})
        with self.assertRaises(NeedsApproval) as e:
            run_command(*match("slow this to 50% without rippling"), ctx=fake.context())
        self.assertIn("run over Broll", e.exception.details[0])
        self.assertEqual(fake.called("nimbusSpeedApply"), [])
        out = run_command(*match("slow this to 50% without rippling"), ctx=fake.context(approved=True))
        self.assertIn("Slowed", out)
        self.assertFalse(fake.called("nimbusSpeedApply")[0]["ripple"])

    def test_slowing_with_ripple_does_not_ask(self):
        fake = planner(base(), apply=lambda a: {"mutations": 1, "results": [result("Interview", 10, 20, 0.5)]})
        run_command(*match("slow this to 50%"), ctx=fake.context())
        self.assertEqual(len(fake.called("nimbusSpeedApply")), 1)

    def test_many_clips_ask_first(self):
        tl = make_timeline(video=[[(f"C{i}", i * 2, i * 2 + 2) for i in range(10)]], selected=tuple(f"C{i}" for i in range(10)))
        fake = planner(tl)
        with self.assertRaises(NeedsApproval):
            run_command(*match("speed this up"), ctx=fake.context())

    def test_unverified_is_never_reported_as_done(self):
        bad = result("Interview", 10, 10, 2.0, ok=False, verified=False, changed=True, error="could not verify the change (speed now 100%)")
        fake = planner(base(), apply=lambda a: {"mutations": 1, "results": [bad]})
        with self.assertRaises(SkillError) as e:
            run_command(*match("make this 2x"), ctx=fake.context())
        self.assertIn("could not verify", str(e.exception))

    def test_partial_failure_is_reported(self):
        ok = result("A", 10, 5)
        bad = {"name": "B", "ok": False, "error": "has a speed ramp (time remapping keyframes); change it with the keyframes tool"}
        fake = planner(base(), apply=lambda a: {"mutations": 1, "results": [ok, bad]})
        out = run_command(*match("make this 2x"), ctx=fake.context())
        self.assertIn("1 could not be changed", out)
        self.assertIn("speed ramp", out)

    def test_already_there(self):
        r = result("A", 10, 10, 2.0, changed=False)
        fake = planner(base(), apply=lambda a: {"mutations": 0, "results": [r]})
        self.assertIn("already 200%", run_command(*match("make this 2x"), ctx=fake.context()))

    def test_reverse(self):
        seen = {}
        r = result("A", 10, 10, 1.0, reversed=True)
        fake = planner(base(), apply=lambda a: seen.update(a) or {"mutations": 1, "results": [r]})
        out = run_command(*match("reverse this"), ctx=fake.context())
        self.assertEqual((seen["mode"], seen["reverse"], seen["ripple"]), ("keep", "toggle", False))
        self.assertIn("now plays backwards", out)
        r2 = result("A", 10, 10, 1.0, reversed=False)
        fake = planner(base(), apply=lambda a: seen.update(a) or {"mutations": 1, "results": [r2]})
        self.assertIn("forwards", run_command(*match("unreverse this"), ctx=fake.context()))
        self.assertEqual(seen["reverse"], "off")

    def test_fit_snaps_to_frames_and_reports(self):
        seen = {}
        fake = planner(base(), apply=lambda a: seen.update(a) or {"mutations": 1, "results": [result("Interview", 10, 5, 2.0)]})
        out = run_command(*match("stretch this to 5 seconds"), ctx=fake.context())
        self.assertEqual((seen["mode"], seen["speed"]), ("fit", 5.0))
        self.assertIn("Fitted 'Interview' to 5 s", out)
        self.assertIn("10 s -> 5 s", out)

    def test_fit_too_extreme(self):
        fake = planner(base())
        with self.assertRaises(SkillError):
            run_tool("speed_fit", {"seconds": 5000}, fake.context())        # 10 s into 5000 s = 0.2%

    def test_reset(self):
        seen = {}
        fake = planner(base(), apply=lambda a: seen.update(a) or {"mutations": 1, "results": [result("A", 5, 10, 1.0)]})
        out = run_command(*match("reset the speed"), ctx=fake.context())
        self.assertEqual((seen["mode"], seen["speed"], seen["reverse"]), ("set", 1.0, "off"))
        self.assertIn("normal speed", out)

    def test_info(self):
        fake = planner(base(), nimbusSpeedRead=lambda a: {"clips": [
            {"found": True, "name": "Interview", "speed": 0.5, "reversed": True, "duration": 20, "ramped": True}]})
        out = run_command(*match("how fast is this clip"), ctx=fake.context())
        self.assertEqual(out, "'Interview': 50% backwards, 20 s on the timeline (has a speed ramp)")

    def test_set_tool_variants(self):
        seen = []
        fake = planner(base(), apply=lambda a: seen.append(a) or {"mutations": 1, "results": [result("A", 10, 5)]})
        run_tool("speed_set", {"speed": 200, "unit": "percent"}, fake.context())
        run_tool("speed_set", {"speed": 2, "relative": True, "keep_pitch": False, "ripple": "false"}, fake.context())
        self.assertEqual((seen[0]["mode"], seen[0]["speed"]), ("set", 2.0))
        self.assertEqual((seen[1]["mode"], seen[1]["speed"], seen[1]["pitch"], seen[1]["ripple"]), ("multiply", 2, False, False))
        with self.assertRaises(SkillError):
            run_tool("speed_set", {"speed": 0}, fake.context())
        with self.assertRaises(SkillError):
            run_tool("speed_reverse", {"direction": "sideways"}, fake.context())

    def test_pitch_and_ripple_phrases(self):
        seen = {}
        fake = planner(base(), apply=lambda a: seen.update(a) or {"mutations": 1, "results": [result("A", 10, 5)]})
        run_command(*match("speed this up twice and let the pitch change"), ctx=fake.context())
        self.assertFalse(seen["pitch"])


class Freeze(unittest.TestCase):
    def freeze(self, secs, **kw):
        seen = {}
        data = {"verified": True, "mutations": 6, "warnings": [], "addedSeconds": secs}
        data.update(kw)
        fake = planner(base(), nimbusSpeedFreeze=lambda a: seen.update(a) or data)
        return fake, seen

    def test_freeze_at_playhead(self):
        fake, seen = self.freeze(3)
        out = run_command(*match("freeze frame for 3 seconds"), ctx=fake.context())
        self.assertEqual((seen["nodeId"], seen["at"], seen["seconds"]), ("node-Interview", 4.0, 3.0))
        self.assertIn("Held the frame at 4 s of 'Interview' for 3 s", out)
        self.assertEqual([c[0] for c in fake.calls], ["nimbusTimeline", "nimbusSpeedFreeze"])

    def test_default_two_seconds(self):
        fake, seen = self.freeze(2)
        run_command(*match("freeze frame"), ctx=fake.context())
        self.assertEqual(seen["seconds"], 2.0)

    def test_unverified_freeze_is_an_error(self):
        fake, _ = self.freeze(2, verified=False, warnings=["the sequence grew by 1 s, expected 2 s"])
        with self.assertRaises(SkillError) as e:
            run_command(*match("freeze frame"), ctx=fake.context())
        self.assertIn("could not verify", str(e.exception))

    def test_needs_a_clip_and_sane_length(self):
        fake = FakePremiere(make_timeline(video=[[("A", 0, 5)]], playhead=9))
        with self.assertRaises(SkillError):
            run_command(*match("freeze frame"), ctx=fake.context())
        fake, _ = self.freeze(2)
        with self.assertRaises(SkillError):
            run_tool("speed_freeze", {"seconds": 9999}, fake.context())


class JsxHost(unittest.TestCase):
    def test_node_host_tests(self):
        import shutil
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = subprocess.run(["node", os.path.join(root, "tests", "editing_speed.cjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


class Registered(unittest.TestCase):
    def test_everything_loads(self):
        self.assertNotIn("speed", editing.LOAD_ERRORS)
        for t in ("speed_set", "speed_fit", "speed_reverse", "speed_reset", "speed_freeze", "speed_info"):
            self.assertIn(t, editing.TOOLS)
        hits = [h["name"] for h in editing.find_tools("slow motion 50% faster speed up")]
        self.assertIn("speed_set", hits)


if __name__ == "__main__":
    unittest.main()
