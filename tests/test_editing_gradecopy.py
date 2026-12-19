"""Gradecopy skill: diff/scope/wording are pure Python; handlers run against FakePremiere."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import gradecopy as G  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def P(i, n, v, k=0):
    return {"i": i, "n": n, "v": v, "k": k}


GRADE = [P(0, "Exposure", 1.5), P(1, "Contrast", 25), P(2, "Tint", 0), P(3, "Tint", 4), P(4, "Shadow", [1, .1, .2, .3])]


def timeline(selected=(), playhead=1.0, locked=()):
    v = [("A", 0, 5), ("B", 5, 9), ("C", 9, 12), ("D", 12, 14)]
    tl = make_timeline(video=[v, [("Over", 0, 3)]], playhead=playhead, selected=selected)
    for i in locked:
        tl["tracks"]["video"][i]["locked"] = True
    return tl


def fake(tl, graded=("A",), params=GRADE, fail=None):
    """FakePremiere with a tiny stateful Lumetri model keyed by clip name."""
    f = FakePremiere(tl)
    state = {n: {"params": [dict(p) for p in params], "enabled": True} for n in graded}
    f.state = state

    def read(a):
        rows = []
        for ref in json.loads(a["clipsJson"]):
            s = state.get(ref["name"])
            row = {"t": ref["t"], "c": ref["c"], "ok": True, "name": ref["name"], "hasLumetri": bool(s)}
            if s:
                row.update(enabled=s["enabled"], count=len(s["params"]))
                if not a.get("brief"):
                    row["params"] = s["params"]
            rows.append(row)
        return {"results": rows}

    def apply(a):
        src = json.loads(a["srcJson"])
        out = []
        for ref in json.loads(a["destsJson"]):
            name = ref["name"]
            added = name not in state
            failed = []
            if fail and fail.get(name):
                failed = list(fail[name])
            state[name] = {"params": [dict(p) for p in state[src["name"]]["params"]], "enabled": True}
            out.append({"t": ref["t"], "c": ref["c"], "ok": True, "name": name, "set": len(GRADE) - len(failed),
                        "verified": len(GRADE) - len(failed), "total": len(GRADE), "failed": failed, "added": added, "keyframes": 0})
        return {"source": src["name"], "results": out}

    def reset(a):
        out = []
        for ref in json.loads(a["clipsJson"]):
            state.pop(ref["name"], None)
            out.append({"ok": True, "name": ref["name"], "removed": 1, "verified": True})
        return {"results": out}

    def bypass(a):
        out = []
        for ref in json.loads(a["clipsJson"]):
            s = state.get(ref["name"])
            if not s:
                out.append({"ok": False, "name": ref["name"], "error": "no Lumetri grade on this clip"})
                continue
            s["enabled"] = bool(a["enabled"])
            out.append({"ok": True, "name": ref["name"], "tried": 1, "verified": True})
        return {"results": out}

    f.on("nimbusGradecopyRead", read).on("nimbusGradecopyApply", apply)
    f.on("nimbusGradecopyReset", reset).on("nimbusGradecopyBypass", bypass)
    return f


def say(text, f, **kw):
    m = match(text)
    assert m, f"no command for {text!r}"
    return run_command(*m, ctx=f.context(**kw))


class Pure(unittest.TestCase):
    def test_diff_finds_changed_values_and_duplicate_names(self):
        b = [dict(p) for p in GRADE]
        b[0] = P(0, "Exposure", 1.0)
        b[3] = P(3, "Tint", 9)
        d = G.diff_params(GRADE, b)
        self.assertEqual([x[0] for x in d], ["Exposure", "Tint #2"])
        self.assertEqual(G.diff_params(GRADE, GRADE), [])

    def test_diff_tolerance_and_arrays_and_missing(self):
        b = [P(0, "Exposure", 1.5004), P(1, "Contrast", 25), P(2, "Tint", 0), P(3, "Tint", 4), P(4, "Shadow", [1, .1, .2, .31])]
        self.assertEqual([x[0] for x in G.diff_params(GRADE, b)], ["Shadow"])
        self.assertEqual(G.diff_params(GRADE[:1], []), [("Exposure", 1.5, None)])

    def test_describe_diff_wording(self):
        same = G.describe_diff("A", "B", GRADE, GRADE)
        self.assertIn("same grade", same)
        b = [dict(p) for p in GRADE]
        b[0]["v"] = 0.0
        text = G.describe_diff("A", "B", GRADE, b)
        self.assertIn("1 of 5 parameters differ", text)
        self.assertIn("Exposure 1.5 vs 0", text)

    def test_pick_scope_skips_source_and_locked(self):
        tl = timeline(locked=(1,))
        src = G.clip_number(tl, 1)
        clips, notes = G.pick_scope(tl, "all", src, [], None)
        self.assertEqual([c["name"] for c in clips], ["B", "C", "D"])
        self.assertTrue(any("locked" in n for n in notes))
        t, _ = G.pick_scope(tl, "track", src, [], None, track_index=0)
        self.assertEqual(len(t), 3)

    def test_clip_number_and_names(self):
        tl = timeline()
        self.assertEqual(G.clip_number(tl, "2")["name"], "B")
        self.assertEqual(G.clip_number(tl, 1, "v2")["name"], "Over")
        with self.assertRaises(SkillError):
            G.clip_number(tl, 9)
        with self.assertRaises(SkillError):
            G.clip_number(tl, 1, "a1")
        self.assertEqual([c["name"] for c in G.find_clips_named(tl, "over")], ["Over"])

    def test_summarize_copy_is_honest(self):
        rows = [{"ok": True, "name": "B", "verified": 5, "total": 5, "failed": [], "added": True, "keyframes": 1},
                {"ok": True, "name": "C", "verified": 4, "total": 5, "failed": ["Vibrance"]},
                {"ok": False, "name": "D", "error": "moved"}]
        s = G.summarize_copy("A", 5, rows, ["X is on a locked track"])
        self.assertIn("Copied the grade of A to 1 clip, 5 of 5 values confirmed", s)
        self.assertIn("C: 1 setting did not take (Vibrance)", s)
        self.assertIn("D failed: moved", s)
        self.assertIn("added", s)
        with self.assertRaises(SkillError):
            G.summarize_copy("A", 5, [{"ok": False, "name": "D", "error": "nope"}], [])


class Registry(unittest.TestCase):
    def test_every_example_routes(self):
        mine = [c for c in editing.COMMANDS if c.module.endswith("gradecopy")]
        self.assertGreaterEqual(len(mine), 8)
        for c in mine:
            self.assertTrue(c.examples, c.name)
            for ex in c.examples:
                self.assertIs(match(ex)[0], c, ex)

    def test_tools_registered(self):
        for n in ("gradecopy_copy", "gradecopy_reset", "gradecopy_bypass", "gradecopy_compare", "gradecopy_status"):
            self.assertIn(n, editing.TOOLS)
        self.assertIn("gradecopy_copy", [h["name"] for h in editing.find_tools("copy the lumetri grade to other clips")])


class Handlers(unittest.TestCase):
    def test_copy_to_selected(self):
        f = fake(timeline(selected=("B", "C")), graded=("A",))
        before = len(HISTORY.items)
        text = say("copy grade to selected", f)
        self.assertIn("Copied the grade of A (V1) to 2 clips, 10 of 10 values confirmed", text)
        self.assertEqual({"A", "B", "C"}, set(f.state))
        self.assertEqual(len(f.called("nimbusGradecopyApply")), 1)
        self.assertEqual(HISTORY.items[-1][0], "Copy grade")
        self.assertGreater(len(HISTORY.items), before - 1)
        sent = json.loads(f.called("nimbusGradecopyApply")[0]["destsJson"])
        self.assertEqual([x["name"] for x in sent], ["B", "C"])

    def test_copy_reports_partial_failure(self):
        f = fake(timeline(selected=("B",)), fail={"B": ["Vibrance"]})
        text = say("copy grade to selected", f)
        self.assertIn("did not take (Vibrance)", text)
        self.assertNotIn("Copied the grade", text)

    def test_copy_without_selection_or_grade(self):
        with self.assertRaisesRegex(SkillError, "select the clips"):
            say("copy grade to selected", fake(timeline()))
        with self.assertRaisesRegex(SkillError, "no Lumetri"):
            say("copy grade to selected", fake(timeline(selected=("B",)), graded=()))
        with self.assertRaisesRegex(SkillError, "playhead"):
            say("copy grade to selected", fake(timeline(selected=("B",), playhead=50)))

    def test_copy_skips_locked_track(self):
        f = fake(timeline(selected=("B", "Over"), locked=(1,)))
        text = say("copy grade to selected", f)
        self.assertIn("to 1 clip", text)
        self.assertIn("locked", text)

    def test_copy_from_numbered_clip(self):
        f = fake(timeline(selected=("C",)), graded=("B",))
        text = say("copy grade from clip 2 to selected", f)
        self.assertIn("grade of B (V1) to 1 clip", text)

    def test_copy_all_needs_approval_then_runs(self):
        f = fake(timeline())
        with self.assertRaises(NeedsApproval) as cm:
            say("copy grade to all clips", f)
        self.assertIn("4 clips", cm.exception.summary)
        self.assertEqual(f.called("nimbusGradecopyApply"), [])
        text = say("copy grade to all clips", fake(timeline()), approved=True)
        self.assertIn("to 4 clips", text)   # B, C, D and Over (other track)

    def test_copy_to_track_limits_scope(self):
        f = fake(timeline())
        text = say("apply this grade to every clip on v1", f, approved=True)
        self.assertIn("to 3 clips", text)

    def test_tool_copy_by_names(self):
        f = fake(timeline(), graded=("A",))
        text = run_tool("gradecopy_copy", {"to": "names", "names": ["c", "d"]}, ctx=f.context())
        self.assertIn("to 2 clips", text)
        with self.assertRaises(SkillError):
            run_tool("gradecopy_copy", {"to": "names"}, ctx=f.context())
        text = run_tool("gradecopy_copy", {"source": "B", "to": "selected"}, ctx=fake(timeline(selected=("C",)), graded=("B",)).context())
        self.assertIn("grade of B", text)

    def test_reset_this_clip(self):
        f = fake(timeline())
        self.assertEqual(say("reset grade", f), "Reset the grade on 1 clip")
        self.assertNotIn("A", f.state)

    def test_reset_ungraded_does_nothing(self):
        f = fake(timeline(), graded=())
        self.assertIn("nothing to reset", say("reset grade", f))
        self.assertEqual(f.called("nimbusGradecopyReset"), [])

    def test_reset_all_asks_first(self):
        f = fake(timeline(), graded=("A", "B", "C"))
        with self.assertRaises(NeedsApproval):
            say("reset grade on all clips", f)
        self.assertEqual(f.called("nimbusGradecopyReset"), [])
        text = say("reset grade on all clips", f, approved=True)
        self.assertIn("3 clips", text)
        self.assertEqual(f.state, {})

    def test_reset_selected_few_runs_directly(self):
        f = fake(timeline(selected=("A", "B")), graded=("A", "B"))
        self.assertIn("2 clips", say("remove the grade from selected clips", f))

    def test_bypass_off_and_on(self):
        f = fake(timeline())
        self.assertIn("Turned the grade off on 1 clip", say("bypass the grade", f))
        self.assertFalse(f.state["A"]["enabled"])
        self.assertIn("Turned the grade on on 1 clip", say("turn the grade back on", f))
        self.assertTrue(f.state["A"]["enabled"])

    def test_bypass_ungraded_errors(self):
        with self.assertRaisesRegex(SkillError, "no Lumetri"):
            say("bypass the grade", fake(timeline(), graded=()))

    def test_bypass_unsupported_is_reported(self):
        f = fake(timeline())
        f.on("nimbusGradecopyBypass", lambda a: {"results": [{"ok": False, "name": "A", "error": "this Premiere version does not allow toggling effects"}]})
        with self.assertRaisesRegex(SkillError, "does not allow toggling"):
            say("disable the grade", f)

    def test_compare_two_selected(self):
        f = fake(timeline(selected=("A", "B")), graded=("A", "B"))
        f.state["B"]["params"][0]["v"] = 0.0
        text = say("compare grades", f)
        self.assertIn("A (V1) vs B (V1): 1 of 5 parameters differ", text)
        self.assertEqual(len(f.called("nimbusGradecopyRead")), 1)

    def test_compare_selected_with_playhead_clip(self):
        f = fake(timeline(selected=("B",), playhead=1.0), graded=("A", "B"))
        self.assertIn("same grade", say("compare grades", f))

    def test_compare_with_numbered_clip(self):
        f = fake(timeline(playhead=1.0), graded=("A", "C"))
        f.state["C"]["params"][1]["v"] = 10
        text = say("compare this grade with clip 3", f)
        self.assertIn("Contrast 25 vs 10", text)

    def test_compare_needs_two(self):
        with self.assertRaisesRegex(SkillError, "select two"):
            say("compare grades", fake(timeline()))
        with self.assertRaisesRegex(SkillError, "no Lumetri"):
            say("compare grades", fake(timeline(selected=("A", "B")), graded=("A",)))

    def test_tool_compare_by_name(self):
        f = fake(timeline(), graded=("A", "D"))
        f.state["D"]["params"][0]["v"] = 9
        self.assertIn("1 of 5", run_tool("gradecopy_compare", {"a": "A", "b": "D"}, ctx=f.context()))

    def test_status(self):
        f = fake(timeline(), graded=("A", "C"))
        f.state["C"]["enabled"] = False
        text = say("which clips are graded", f)
        self.assertIn("2 of 5 clips graded", text)
        self.assertIn("C (V1) [off]", text)
        self.assertIn("None of", say("which clips are graded", fake(timeline(), graded=())))


if __name__ == "__main__":
    unittest.main()
