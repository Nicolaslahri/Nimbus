"""editing/cuts.py: pure planners, command routing, and handlers against a FakePremiere that really applies the plan."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import NeedsApproval, SkillError, cuts, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def simulate(timeline):
    """A fake nimbusCutsApply: razor, remove and shift the timeline dict like the real host function should."""
    def apply(args):
        plan = json.loads(args["planJson"])
        out = {"razors": [], "removed": [], "shifted": [], "problems": [], "undoSteps": 0, "verified": True}
        tracks = timeline["tracks"]
        for r in plan["razors"] + plan["removes"] + plan["shifts"]:
            if tracks[r["type"]][r["index"]]["locked"]:
                out.update(problems=[f"{cuts.label(r['type'], r['index'])} is locked"], verified=False)
                return out
        for r in plan["razors"]:
            clips = tracks[r["type"]][r["index"]]["clips"]
            hit = [c for c in clips if c["start"] + 0.01 < r["time"] < c["end"] - 0.01]
            if hit:
                c = hit[0]
                clips.insert(clips.index(c) + 1, dict(c, start=r["time"], inPoint=c["inPoint"] + r["time"] - c["start"]))
                c["end"] = r["time"]
                out["undoSteps"] += 1
            out["razors"].append({"type": r["type"], "index": r["index"], "time": r["time"], "status": "cut" if hit else "none"})
        for r in plan["removes"]:
            clips = tracks[r["type"]][r["index"]]["clips"]
            gone = [c for c in clips if c["start"] >= r["start"] - 0.01 and c["end"] <= r["end"] + 0.01]
            clips[:] = [c for c in clips if c not in gone]
            out["removed"].append({"type": r["type"], "index": r["index"], "count": len(gone)})
            out["undoSteps"] += len(gone)
        for r in plan["shifts"]:
            d = r["end"] - r["start"]
            moved = [c for c in tracks[r["type"]][r["index"]]["clips"] if c["start"] >= r["end"] - 0.01]
            for c in moved:
                c["start"] -= d
                c["end"] -= d
            out["shifted"].append({"type": r["type"], "index": r["index"], "count": len(moved), "delta": d})
            out["undoSteps"] += len(moved)
        return out
    return apply


def rig(video, audio=None, **kw):
    tl = make_timeline(video=video, audio=audio or [], **kw)
    fake = FakePremiere(tl)
    fake.on("nimbusCutsApply", simulate(fake.timeline))
    return fake, fake.context()


def spans(fake, kind, i):
    return [(c["name"], round(c["start"], 3), round(c["end"], 3)) for c in fake.timeline["tracks"][kind][i]["clips"]]


class Parsing(unittest.TestCase):
    def test_track_lists(self):
        self.assertEqual(cuts.parse_track_list("v1 and a1"), [("video", 0), ("audio", 0)])
        self.assertEqual(cuts.parse_track_list("video track 2, audio track 3"), [("video", 1), ("audio", 2)])
        self.assertEqual(cuts.parse_track_list("audio only"), [("audio", None)])
        self.assertEqual(cuts.parse_track_list("everything"), [("video", None), ("audio", None)])
        self.assertEqual(cuts.parse_track_list("V2 A2"), [("video", 1), ("audio", 1)])

    def test_time_and_format(self):
        self.assertEqual(cuts.parse_time("1:30"), 90)
        self.assertEqual(cuts.parse_time("2 minutes 5 seconds"), 125)
        self.assertEqual(cuts.parse_time(12), 12.0)
        self.assertEqual(cuts.fmt(12.5), "12.50 s")
        self.assertEqual(cuts.fmt(95.5), "1:35.50")
        with self.assertRaises(SkillError):
            cuts.parse_time("soon")

    def test_resolve_tracks(self):
        tl = make_timeline(video=[[], [], []], audio=[[], []])
        tl["tracks"]["video"][1]["targeted"] = False
        tl["tracks"]["video"][2]["locked"] = True
        refs, notes = cuts.resolve_tracks(tl, None)
        self.assertEqual(refs, [("video", 0), ("audio", 0), ("audio", 1)])
        self.assertIn("V3", notes[0])
        refs, notes = cuts.resolve_tracks(tl, "v2")
        self.assertEqual(refs, [("video", 1)])
        with self.assertRaises(SkillError):
            cuts.resolve_tracks(tl, "v3")          # locked
        with self.assertRaises(SkillError):
            cuts.resolve_tracks(tl, "v9")          # missing
        with self.assertRaises(SkillError):
            cuts.resolve_tracks(tl, "banana")
        for t in tl["tracks"]["video"] + tl["tracks"]["audio"]:
            t["targeted"] = False
        with self.assertRaises(SkillError):
            cuts.resolve_tracks(tl, None)

    def test_inout(self):
        tl = make_timeline(video=[[("A", 0, 10)]])
        self.assertIsNone(cuts.inout_range(tl))                      # whole sequence = unset
        tl["inPoint"], tl["outPoint"] = 2.0, 6.0
        self.assertEqual(cuts.inout_range(tl), (2.0, 6.0))
        tl["inPoint"], tl["outPoint"] = 6.0, 2.0
        self.assertIsNone(cuts.inout_range(tl))


class Planning(unittest.TestCase):
    def test_plan_cut(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], audio=[[("A", 0, 5)]])
        razors, notes = cuts.plan_cut(tl, 2.0, [("video", 0), ("audio", 0)])
        self.assertEqual([(r["type"], r["time"]) for r in razors], [("video", 2.0), ("audio", 2.0)])
        razors, notes = cuts.plan_cut(tl, 5.0, [("video", 0), ("audio", 0)])
        self.assertEqual(razors, [])
        self.assertIn("already has an edit", notes[0])
        self.assertEqual(len(notes), 2)

    def test_plan_range_extract(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9), ("C", 9, 12)], [("T", 4, 6)]], audio=[[("A", 0, 12)]])
        p = cuts.plan_range(tl, 3, 7, [("video", 0), ("audio", 0)], ripple=True)
        self.assertEqual([(r["type"], r["time"]) for r in p["razors"]],
                         [("video", 3), ("video", 7), ("audio", 3), ("audio", 7)])
        self.assertEqual(len(p["removes"]), 2)
        self.assertEqual({(s["type"], s["index"]) for s in p["shifts"]}, {("video", 0)})   # A1 is one clip: nothing after 7
        self.assertEqual(p["touched"], 3)          # A, B on V1 + the one A1 clip
        self.assertEqual(p["whole"], 0)

    def test_plan_range_lift_and_sync(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9)], [("T", 10, 12)]])
        p = cuts.plan_range(tl, 5, 9, [("video", 0)], ripple=False)
        self.assertEqual((p["razors"], p["shifts"]), ([], []))
        self.assertEqual(p["whole"], 1)
        p = cuts.plan_range(tl, 2, 5, [("video", 0)], ripple=True)
        self.assertEqual(p["notes"], ["V2 not moved"])
        p = cuts.plan_range(tl, 2, 5, [("video", 0)], ripple=True, sync=True)
        self.assertEqual(sorted((s["type"], s["index"]) for s in p["shifts"]), [("video", 0), ("video", 1)])
        tl["tracks"]["video"][1]["clips"][0].update(start=3.0, end=11.0)       # crosses the span: blocked
        p = cuts.plan_range(tl, 2, 5, [("video", 0)], ripple=True, sync=True)
        self.assertEqual([(s["type"], s["index"]) for s in p["shifts"]], [("video", 0)])

    def test_empty_range(self):
        tl = make_timeline(video=[[("A", 0, 5)]])
        with self.assertRaises(SkillError):
            cuts.plan_range(tl, 3, 3, [("video", 0)], True)

    def test_plan_delete_merges_and_orders(self):
        tl = make_timeline(video=[[("A", 0, 2), ("B", 2, 4), ("C", 4, 6), ("D", 6, 8), ("E", 8, 10)]])
        rows = [cuts._row(c, "video", 0) for c in tl["tracks"]["video"][0]["clips"]]
        p = cuts.plan_delete(tl, [rows[1], rows[2], rows[4]], ripple=True)
        self.assertEqual([(r["start"], r["end"]) for r in p["removes"]], [(2, 6), (8, 10)])
        self.assertEqual([(s["start"], s["end"]) for s in p["shifts"]], [(2, 6)])   # nothing after the last span
        p = cuts.plan_delete(tl, [rows[0]], ripple=False)
        self.assertEqual(p["shifts"], [])

    def test_linked_partners(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], audio=[[("A", 0, 5), ("B", 5, 9)], [("Music", 0, 9)]])
        a = cuts._row(tl["tracks"]["video"][0]["clips"][0], "video", 0)
        got = cuts.linked_partners(tl, a)
        self.assertEqual([(g["type"], g["track"], g["name"]) for g in got], [("audio", 0, "A")])


class Routing(unittest.TestCase):
    def test_not_taken_by_instant_commands(self):
        import premiere
        for c in editing.COMMANDS:
            if c.module.endswith("cuts"):
                for ex in c.examples:
                    self.assertIsNone(premiere.match_quick(ex), ex)
                    self.assertIs(match(ex)[0], c, ex)

    def test_slots(self):
        c, slots = match("cut v1 and a1 here")
        self.assertEqual((c.name, slots), ("cuts_named_tracks", {"tracks": "v1 and a1"}))
        c, slots = match("cut at 1:30 on video")
        self.assertEqual((c.name, slots["time"], slots["tracks"]), ("cuts_at_time", "1:30", "video"))
        self.assertEqual(match("ripple delete the selection")[0].name, "cuts_delete_clip")
        self.assertIsNone(match("cut the bread here"))


class Handlers(unittest.TestCase):
    def test_cut_targeted_only(self):
        fake, ctx = rig([[("A", 0, 10)], [("B", 0, 10)]], [[("A", 0, 10)]], playhead=4.0)
        fake.timeline["tracks"]["video"][1]["targeted"] = False
        out = run_command(*match("cut here on targeted tracks"), ctx=ctx)
        self.assertEqual(out, "Cut V1, A1 at 4.00 s")
        self.assertEqual(spans(fake, "video", 0), [("A", 0, 4), ("A", 4, 10)])
        self.assertEqual(spans(fake, "video", 1), [("B", 0, 10)])
        self.assertEqual(len(fake.called("nimbusCutsApply")), 1)
        self.assertEqual(len(fake.calls), 2)                       # one read, one change
        self.assertEqual(editing.HISTORY.items[-1][1], 2)

    def test_cut_named_and_locked(self):
        fake, ctx = rig([[("A", 0, 10)]], [[("A", 0, 10)]], playhead=4.0)
        fake.timeline["tracks"]["audio"][0]["locked"] = True
        out = run_command(*match("cut v1 and a1 here"), ctx=ctx)
        self.assertIn("Cut V1 at 4.00 s", out)
        self.assertIn("skipped locked A1", out)
        self.assertEqual(spans(fake, "audio", 0), [("A", 0, 10)])
        fake2, ctx2 = rig([[("A", 0, 10)]], [[("A", 0, 10)]], playhead=4.0)
        fake2.timeline["tracks"]["audio"][0]["locked"] = True
        with self.assertRaises(SkillError):
            run_command(*match("cut audio only here"), ctx=ctx2)
        self.assertEqual(fake2.called("nimbusCutsApply"), [])

    def test_cut_at_time_frame_snapped(self):
        fake, ctx = rig([[("A", 0, 10)]], [[("A", 0, 10)]], playhead=0.0)
        out = run_command(*match("cut at 2.51 seconds on v1"), ctx=ctx)
        self.assertEqual(out, "Cut V1 at 2.50 s".replace("2.50", f"{ctx.snap(2.51):.2f}"))
        plan = json.loads(fake.called("nimbusCutsApply")[0]["planJson"])
        self.assertAlmostEqual(plan["razors"][0]["time"], ctx.snap(2.51))
        self.assertEqual(len(plan["razors"]), 1)

    def test_cut_on_existing_edit_changes_nothing(self):
        fake, ctx = rig([[("A", 0, 5), ("B", 5, 9)]], playhead=5.0)
        out = run_command(*match("cut here on targeted tracks"), ctx=ctx)
        self.assertTrue(out.startswith("Nothing to cut"))
        self.assertEqual(fake.called("nimbusCutsApply"), [])

    def test_cut_outside_sequence(self):
        fake, ctx = rig([[("A", 0, 10)]])
        with self.assertRaises(SkillError):
            run_tool("cuts_cut", {"time": 99}, ctx=ctx)

    def test_extract_in_out(self):
        fake, ctx = rig([[("A", 0, 5), ("B", 5, 9), ("C", 9, 12)]], [[("A", 0, 5), ("B", 5, 9), ("C", 9, 12)]])
        fake.timeline["inPoint"], fake.timeline["outPoint"] = 3.0, 7.0
        out = run_command(*match("delete this part"), ctx=ctx)
        self.assertIn("Extracted 4.00 s", out)
        self.assertIn("later clips moved up", out)
        self.assertEqual(spans(fake, "video", 0), [("A", 0, 3), ("B", 3, 5), ("C", 5, 8)])
        self.assertEqual(spans(fake, "audio", 0), [("A", 0, 3), ("B", 3, 5), ("C", 5, 8)])
        self.assertEqual(len(fake.called("nimbusCutsApply")), 1)

    def test_lift_in_out_leaves_gap(self):
        fake, ctx = rig([[("A", 0, 5), ("B", 5, 9), ("C", 9, 12)]])
        fake.timeline["inPoint"], fake.timeline["outPoint"] = 5.0, 9.0
        out = run_command(*match("lift this part"), ctx=ctx)
        self.assertIn("Lifted 4.00 s", out)
        self.assertIn("gap left", out)
        self.assertEqual(spans(fake, "video", 0), [("A", 0, 5), ("C", 9, 12)])

    def test_range_tool_with_tracks_and_numbers(self):
        fake, ctx = rig([[("A", 0, 10)], [("T", 0, 10)]])
        out = run_tool("cuts_remove_range", {"start": 2, "end": 4, "tracks": "v1", "ripple": "false"}, ctx=ctx)
        self.assertIn("Lifted 2.00 s", out)
        self.assertEqual(spans(fake, "video", 0), [("A", 0, 2), ("A", 4, 10)])
        self.assertEqual(spans(fake, "video", 1), [("T", 0, 10)])
        with self.assertRaises(SkillError):
            run_tool("cuts_remove_range", {"start": 2}, ctx=ctx)

    def test_no_marked_range_needs_clip_or_error(self):
        fake, ctx = rig([[("A", 0, 10)]])
        with self.assertRaises(SkillError):
            run_tool("cuts_remove_range", {}, ctx=ctx)

    def test_delete_this_clip_ripples_with_linked_audio(self):
        fake, ctx = rig([[("A", 0, 5), ("B", 5, 9), ("C", 9, 12)]], [[("A", 0, 5), ("B", 5, 9), ("C", 9, 12)], [("Music", 0, 12)]],
                        playhead=6.0)
        out = run_command(*match("delete this clip"), ctx=ctx)
        self.assertIn("Ripple deleted “B” on V1, A1", out)
        self.assertIn("with 1 linked clip", out)
        self.assertEqual(spans(fake, "video", 0), [("A", 0, 5), ("C", 5, 8)])
        self.assertEqual(spans(fake, "audio", 0), [("A", 0, 5), ("C", 5, 8)])
        self.assertEqual(spans(fake, "audio", 1), [("Music", 0, 12)])
        self.assertEqual(len(fake.calls), 2)

    def test_delete_selected_unlinked_and_lift(self):
        fake, ctx = rig([[("A", 0, 5), ("B", 5, 9), ("C", 9, 12)]], [[("AA", 0, 5), ("BB", 5, 9), ("CC", 9, 12)]], selected=("A",))
        out = run_tool("cuts_delete_clips", {"ripple": False, "linked": False}, ctx=ctx)
        self.assertIn("Lifted “A” on V1", out)
        self.assertEqual(spans(fake, "video", 0), [("B", 5, 9), ("C", 9, 12)])
        self.assertEqual(len(spans(fake, "audio", 0)), 3)

    def test_delete_skips_locked_linked_track(self):
        fake, ctx = rig([[("A", 0, 5), ("B", 5, 9)]], [[("A", 0, 5), ("B", 5, 9)]], playhead=1.0)
        fake.timeline["tracks"]["audio"][0]["locked"] = True
        out = run_command(*match("ripple delete"), ctx=ctx)
        self.assertIn("skipped locked A1", out)
        self.assertEqual(spans(fake, "video", 0), [("B", 0, 4)])
        self.assertEqual(len(spans(fake, "audio", 0)), 2)

    def test_delete_all_locked_fails(self):
        fake, ctx = rig([[("A", 0, 5)]], playhead=1.0)
        fake.timeline["tracks"]["video"][0]["locked"] = True
        with self.assertRaises(SkillError):
            run_command(*match("delete this clip"), ctx=ctx)
        self.assertEqual(fake.called("nimbusCutsApply"), [])

    def test_nothing_under_playhead(self):
        fake, ctx = rig([[("A", 0, 5)]], playhead=8.0)
        with self.assertRaises(SkillError):
            run_command(*match("delete this clip"), ctx=ctx)

    def test_big_delete_asks_first(self):
        clips = [(f"C{i}", i, i + 1) for i in range(8)]
        names = tuple(n for n, _, _ in clips)
        fake, ctx = rig([clips], selected=names)
        with self.assertRaises(NeedsApproval) as cm:
            run_command(*match("ripple delete the selection"), ctx=ctx)
        self.assertIn("8 clips", cm.exception.summary)
        self.assertEqual(fake.called("nimbusCutsApply"), [])
        fake2, ctx2 = rig([clips], selected=names)
        ctx2.approved = True
        run_command(*match("ripple delete the selection"), ctx=ctx2)
        self.assertEqual(fake2.timeline["tracks"]["video"][0]["clips"], [])

    def test_big_range_asks_first(self):
        fake, ctx = rig([[("A", 0, 10)]])
        fake.timeline["inPoint"], fake.timeline["outPoint"] = 1.0, 9.0
        with self.assertRaises(NeedsApproval):
            run_command(*match("extract in to out"), ctx=ctx)
        ctx.approved = True
        self.assertIn("Extracted", run_command(*match("extract in to out"), ctx=ctx))

    def test_unverified_result_is_an_error_not_a_claim(self):
        fake, ctx = rig([[("A", 0, 10)]], playhead=4.0)
        fake.on("nimbusCutsApply", {"razors": [], "removed": [], "shifted": [], "problems": ["V1: the cut at 4.0 s could not be verified"],
                                    "undoSteps": 0, "verified": False})
        with self.assertRaises(SkillError) as cm:
            run_command(*match("cut here on targeted tracks"), ctx=ctx)
        self.assertIn("could not be verified", str(cm.exception))
        self.assertIn("Ctrl+Z", str(cm.exception))

    def test_partial_failure_still_counts_undo_steps(self):
        fake, ctx = rig([[("A", 0, 10)]], playhead=4.0)
        fake.on("nimbusCutsApply", {"razors": [], "removed": [], "shifted": [], "problems": ["V1: a clip would not delete"],
                                    "undoSteps": 3, "verified": False})
        before = sum(s for _, s, _ in editing.HISTORY.items)
        with self.assertRaises(SkillError):
            run_command(*match("cut here on targeted tracks"), ctx=ctx)
        self.assertEqual(sum(s for _, s, _ in editing.HISTORY.items) - before, 3)

    def test_tools_registered(self):
        for name in ("cuts_cut", "cuts_remove_range", "cuts_delete_clips"):
            self.assertIn(name, editing.TOOLS)
        self.assertIn("cuts_remove_range", [h["name"] for h in editing.find_tools("extract the in to out range and close the gap")])


if __name__ == "__main__":
    unittest.main()
