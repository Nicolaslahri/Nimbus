import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import stabilize  # noqa: E402
from editing.core import NeedsApproval, SkillError, match, run_command, run_tool, HISTORY  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def rig(video=None, selected=("A",), playhead=1.0, analyze_polls=2, locked=False, **kw):
    """A fake Premiere with a stateful Warp Stabilizer: clips get it on apply and 'analyze' for a few polls."""
    video = video if video is not None else [[("A", 0, 5), ("B", 5, 9)]]
    tl = make_timeline(video=video, audio=[[("A", 0, 5)]], selected=selected, playhead=playhead)
    if locked:
        tl["tracks"]["video"][0]["locked"] = True
    fake = FakePremiere(timeline=tl)
    st = {}                                   # (track, index) -> state dict
    polls = {}

    def refs(a):
        return [(r["track"], r["index"]) for r in json.loads(a["clipsJson"])]

    def apply(a):
        rows = []
        for k in refs(a):
            clip = tl["tracks"]["video"][k[0]]["clips"][k[1]]
            row = {"track": k[0], "index": k[1], "name": clip["name"], "problems": []}
            if clip.get("nested"):
                row.update(applied=False, verified=False, error="it is a nested sequence")
            elif a.get("onlyExisting") and k not in st:
                row.update(applied=False, verified=False, error="no Warp Stabilizer on this clip")
            else:
                new = k not in st
                s = st.setdefault(k, {"smoothness": 50, "method": 4, "framing": 2, "result": 1, "analysis": "running" if new else "idle"})
                for key in ("smoothness", "result", "method", "framing"):
                    if a.get(key) is not None:
                        s[key] = a[key]
                polls[k] = analyze_polls if new else 0
                row.update(applied=True, verified=True, added=new, state=dict(s))
            rows.append(row)
        return {"clips": rows}

    def status(a):
        rows = []
        for k in refs(a):
            clip = tl["tracks"]["video"][k[0]]["clips"][k[1]]
            row = {"track": k[0], "index": k[1], "name": clip["name"], "hasEffect": k in st}
            if k in st:
                if polls.get(k, 0) > 0:
                    polls[k] -= 1
                    st[k]["analysis"] = "running"
                else:
                    st[k]["analysis"] = "idle"
                row["state"] = dict(st[k])
            rows.append(row)
        return {"clips": rows}

    def remove(a):
        rows = []
        for k in refs(a):
            had = k in st
            st.pop(k, None)
            rows.append({"track": k[0], "index": k[1], "name": "x", "hadEffect": had, "removed": had})
        return {"clips": rows}

    fake.on("nimbusStabilizeApply", apply).on("nimbusStabilizeStatus", status).on("nimbusStabilizeRemove", remove)
    return fake, tl, st


def say(text, fake, **kw):
    m = match(text)
    assert m, text
    return run_command(*m, ctx=fake.context(**kw))


class Pure(unittest.TestCase):
    def test_smoothness_clamped(self):
        self.assertEqual(stabilize.clamp_smoothness(150), 100)
        self.assertEqual(stabilize.clamp_smoothness("-5"), 0)
        self.assertEqual(stabilize.clamp_smoothness("forty"), 50)
        self.assertEqual(stabilize.clamp_smoothness("40"), 40)

    def test_parsers(self):
        self.assertEqual(stabilize.parse_method("Subspace Warp"), 4)
        self.assertEqual(stabilize.parse_method("position, scale, rotation"), 2)
        self.assertEqual(stabilize.parse_method("position"), 1)
        self.assertIsNone(stabilize.parse_method(None))
        self.assertEqual(stabilize.parse_framing("synthesize edges"), 4)
        self.assertEqual(stabilize.parse_framing("crop"), 2)
        self.assertEqual(stabilize.parse_framing("crop, auto-scale"), 3)
        self.assertEqual(stabilize.parse_framing("stabilize only"), 1)
        self.assertEqual(stabilize.parse_result("no motion"), 2)
        self.assertEqual(stabilize.parse_result("Smooth Motion"), 1)
        with self.assertRaises(SkillError):
            stabilize.parse_method("wobble")

    def test_blockers(self):
        base = {"name": "A", "start": 0, "end": 5, "mediaPath": "/m/a.mp4", "speed": 1.0, "enabled": True}
        self.assertIsNone(stabilize.blocker(base))
        self.assertIn("speed", stabilize.blocker(dict(base, speed=2.0)))
        self.assertIn("nested", stabilize.blocker(dict(base, mediaPath="")))
        self.assertIn("still", stabilize.blocker(dict(base, mediaPath="/m/a.PNG")))
        self.assertIn("short", stabilize.blocker(dict(base, end=0.2)))
        self.assertIn("disabled", stabilize.blocker(dict(base, enabled=False)))
        self.assertIn("locked", stabilize.blocker(base, track_locked=True))

    def test_adjust(self):
        self.assertEqual(stabilize.adjust(50, 1), 65)
        self.assertEqual(stabilize.adjust(95, 1), 100)
        self.assertEqual(stabilize.adjust(10, -1), 0)
        self.assertEqual(stabilize.adjust(None, 1), 65)


class Commands(unittest.TestCase):
    def test_stabilize_this_adds_and_waits(self):
        fake, tl, st = rig()
        stabilize._sleep = lambda s: None
        out = say("stabilize this", fake)
        self.assertEqual(st[(0, 0)]["smoothness"], 50)
        self.assertIn("Added Warp Stabilizer to 1 clip", out)
        self.assertIn("Analysis finished on 1 clip", out)
        self.assertEqual(len(fake.called("nimbusStabilizeApply")), 1)

    def test_percent_and_progress(self):
        fake, tl, st = rig(analyze_polls=3)
        seen = []
        stabilize._sleep = lambda s: None
        out = say("stabilize this clip at 40%", fake, progress=seen.append)
        self.assertEqual(st[(0, 0)]["smoothness"], 40)
        self.assertIn("smoothness 40%", out)
        self.assertTrue(any("Analyzing" in s for s in seen), seen)

    def test_progress_never_seen_is_not_claimed_finished(self):
        fake, tl, st = rig(analyze_polls=0)
        stabilize._sleep = lambda s: None
        out = say("stabilize this", fake)
        self.assertNotIn("finished", out)
        self.assertIn("does not report", out)

    def test_nocrop_and_tripod(self):
        fake, tl, st = rig()
        stabilize._sleep = lambda s: None
        say("stabilize this without cropping", fake)
        self.assertEqual(st[(0, 0)]["framing"], 4)
        fake, tl, st = rig()
        say("stabilize this like a tripod", fake)
        self.assertEqual(st[(0, 0)]["result"], 2)

    def test_smoother_uses_current_value(self):
        fake, tl, st = rig()
        stabilize._sleep = lambda s: None
        say("stabilize this at 40", fake)
        out = say("make the stabilization smoother", fake)
        self.assertEqual(st[(0, 0)]["smoothness"], 55)
        self.assertIn("Updated stabilization", out)
        say("make the stabilization less smooth", fake)
        self.assertEqual(st[(0, 0)]["smoothness"], 40)

    def test_smoother_without_effect_errors(self):
        fake, tl, st = rig()
        with self.assertRaises(SkillError):
            say("make the stabilization smoother", fake)

    def test_set_smoothness(self):
        fake, tl, st = rig()
        stabilize._sleep = lambda s: None
        say("stabilize this", fake)
        say("set stabilization smoothness to 80", fake)
        self.assertEqual(st[(0, 0)]["smoothness"], 80)

    def test_remove(self):
        fake, tl, st = rig()
        stabilize._sleep = lambda s: None
        say("stabilize this", fake)
        out = say("remove stabilization", fake)
        self.assertEqual(st, {})
        self.assertIn("Removed stabilization from 1 clip", out)
        with self.assertRaises(SkillError):
            say("unstabilize this", fake)

    def test_check(self):
        fake, tl, st = rig(analyze_polls=5)
        stabilize._sleep = lambda s: None
        run_tool("stabilize_apply", {"wait": 0}, ctx=fake.context())
        out = say("is the stabilization done", fake)
        self.assertIn("1 clip of 1 stabilized", out)
        self.assertIn("still analyzing", out)

    def test_undo_group_recorded(self):
        fake, tl, st = rig()
        stabilize._sleep = lambda s: None
        before = len(HISTORY.items)
        say("stabilize this", fake)
        self.assertEqual(len(HISTORY.items), before + 1)
        self.assertEqual(HISTORY.items[-1][0], "Stabilize")
        HISTORY.pop()

    def test_examples_route(self):
        for c in editing.COMMANDS:
            if c.module.endswith("stabilize"):
                for ex in c.examples:
                    self.assertIs(match(ex)[0], c, ex)


class Skips(unittest.TestCase):
    def test_speed_changed_and_nested_reported(self):
        video = [[("A", 0, 5), {"name": "Fast", "start": 5.0, "end": 8.0, "inPoint": 0, "outPoint": 3, "speed": 2.0},
                  {"name": "Nest", "start": 8.0, "end": 12.0, "inPoint": 0, "outPoint": 4, "mediaPath": ""}]]
        fake, tl, st = rig(video=video, selected=("A", "Fast", "Nest"))
        stabilize._sleep = lambda s: None
        out = say("stabilize this", fake)
        self.assertEqual(list(st), [(0, 0)])
        self.assertIn("Skipped 2", out)
        self.assertIn("'Fast' (its speed is changed (200%)", out)
        self.assertIn("'Nest'", out)
        sent = json.loads(fake.called("nimbusStabilizeApply")[0]["clipsJson"])
        self.assertEqual(sent, [{"track": 0, "index": 0}])

    def test_nothing_stabilizable_raises(self):
        video = [[{"name": "Fast", "start": 0.0, "end": 3.0, "inPoint": 0, "outPoint": 3, "speed": 0.5}]]
        fake, tl, st = rig(video=video, selected=("Fast",))
        with self.assertRaises(SkillError) as e:
            say("stabilize this", fake)
        self.assertIn("Nothing to stabilize", str(e.exception))
        self.assertEqual(fake.called("nimbusStabilizeApply"), [])

    def test_premiere_side_refusal_is_reported(self):
        video = [[("A", 0, 5), ("N", 5, 9)]]
        fake, tl, st = rig(video=video, selected=("A", "N"))
        tl["tracks"]["video"][0]["clips"][1]["nested"] = True       # only Premiere knows it is a nest
        stabilize._sleep = lambda s: None
        out = say("stabilize this", fake)
        self.assertIn("Skipped 1: 'N' (it is a nested sequence)", out)

    def test_locked_track(self):
        fake, tl, st = rig(locked=True)
        with self.assertRaises(SkillError) as e:
            say("stabilize this", fake)
        self.assertIn("locked", str(e.exception))


class Bulk(unittest.TestCase):
    def test_many_clips_need_approval(self):
        video = [[(f"C{i}", i * 2, i * 2 + 2) for i in range(8)]]
        names = tuple(f"C{i}" for i in range(8))
        fake, tl, st = rig(video=video, selected=names)
        with self.assertRaises(NeedsApproval):
            say("stabilize this", fake)
        self.assertEqual(fake.called("nimbusStabilizeApply"), [])
        stabilize._sleep = lambda s: None
        out = run_tool("stabilize_apply", {"wait": 0}, ctx=fake.context(approved=True))
        self.assertIn("8 clips", out)
        self.assertEqual(len(st), 8)

    def test_stabilize_all_command_asks(self):
        fake, tl, st = rig(video=[[(f"C{i}", i * 2, i * 2 + 2) for i in range(7)]], selected=())
        with self.assertRaises(NeedsApproval):
            say("stabilize all clips", fake)


class Tools(unittest.TestCase):
    def test_tool_options(self):
        fake, tl, st = rig()
        stabilize._sleep = lambda s: None
        out = run_tool("stabilize_apply", {"smoothness": 70, "method": "perspective", "framing": "synthesize edges",
                                          "result": "no motion", "wait": 0}, ctx=fake.context())
        s = st[(0, 0)]
        self.assertEqual((s["smoothness"], s["method"], s["framing"], s["result"]), (70, 3, 4, 2))
        self.assertIn("Perspective", out)
        self.assertIn("Synthesize Edges", out)

    def test_set_needs_something(self):
        fake, tl, st = rig()
        with self.assertRaises(SkillError):
            run_tool("stabilize_set", {}, ctx=fake.context())

    def test_unverified_setting_is_admitted(self):
        fake, tl, st = rig()
        stabilize._sleep = lambda s: None
        fake.on("nimbusStabilizeApply", lambda a: {"clips": [{"track": 0, "index": 0, "name": "A", "applied": True,
                                                              "verified": False, "problems": ["Method did not stick"]}]})
        out = run_tool("stabilize_apply", {"wait": 0, "method": "perspective"}, ctx=fake.context())
        self.assertIn("Could not confirm", out)
        self.assertNotIn("Perspective", out)

    def test_status_lists_blockers(self):
        video = [[("A", 0, 5), {"name": "Fast", "start": 5.0, "end": 8.0, "inPoint": 0, "outPoint": 3, "speed": 2.0}]]
        fake, tl, st = rig(video=video)
        out = run_tool("stabilize_status", {"scope": "all"}, ctx=fake.context())
        self.assertIn("0 clips of 2 stabilized", out)
        self.assertIn("'Fast'", out)


if __name__ == "__main__":
    unittest.main()
