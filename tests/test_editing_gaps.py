"""Gaps skill: planning is pure Python; handlers run against FakePremiere."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import gaps as G  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def clip(name, s, e, media=None):
    return {"name": name, "start": float(s), "end": float(e), "inPoint": 0.0, "outPoint": float(e - s),
            "mediaPath": media if media is not None else f"/m/{name}.mp4"}


def fake_with_apply(tl, drift_bug=False):
    """FakePremiere whose nimbusGapsApply really moves the clips in the timeline dict."""
    f = FakePremiere(tl)

    def apply(a):
        for m in json.loads(a["movesJson"]):
            row = f.timeline["tracks"][m["t"]][m["k"]]
            c = row["clips"][m["i"]]
            assert c["name"] == m["name"]
            d = c["end"] - c["start"]
            c["start"] = m["ns"] + (0.5 if drift_bug else 0)
            c["end"] = c["start"] + d
        return {"moved": len(json.loads(a["movesJson"])), "verified": True}
    f.on("nimbusGapsApply", apply)
    return f


def two_gap_timeline(**kw):
    # V1: A 0-5, gap 5-7, B 7-10, gap 10-11, C 11-15 ; A1 mirrors the same clips (linked audio)
    v = [clip("A", 0, 5), clip("B", 7, 10), clip("C", 11, 15)]
    a = [clip("A", 0, 5), clip("B", 7, 10), clip("C", 11, 15)]
    return make_timeline(video=[v], audio=[a], fps=30, **kw)


class Planning(unittest.TestCase):
    def test_global_gaps(self):
        m = G.build_model(two_gap_timeline())
        gs = G.global_gaps(m)
        self.assertEqual([(g.start, g.end) for g in gs], [(150, 210), (300, 330)])

    def test_leading_gap(self):
        tl = make_timeline(video=[[clip("A", 2, 5)]], audio=[[clip("A", 2, 5)]])
        m = G.build_model(tl)
        self.assertEqual([(g.start, g.end) for g in G.global_gaps(m)], [(0, 60)])
        self.assertEqual(G.global_gaps(m, include_leading=False), [])

    def test_sync_plan_shifts_cumulatively_on_all_tracks(self):
        plan = G.plan_sync(G.build_model(two_gap_timeline()))
        by = {(m.kind, m.name): m for m in plan.moves}
        self.assertEqual(by[("video", "B")].ns, 150)      # 7s -> 5s
        self.assertEqual(by[("video", "C")].ns, 150 + 90) # 11s - 2s - 1s = 8s
        self.assertEqual(by[("audio", "C")].ns, by[("video", "C")].ns)   # linked audio stays in sync
        self.assertNotIn(("video", "A"), by)
        self.assertEqual(plan.frames_closed, 90)

    def test_other_track_content_keeps_the_gap_open(self):
        # music on A2 plays through the V1 gap: not a gap on all tracks
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 7, 10)]], audio=[[], [clip("Music", 0, 10)]])
        m = G.build_model(tl)
        self.assertEqual(G.global_gaps(m), [])
        self.assertEqual([(g.scope, g.start, g.end) for g in G.partial_gaps(m)], [("V1", 150, 210)])

    def test_locked_track_blocks_gap_before_its_clips(self):
        tl = two_gap_timeline()
        tl["tracks"]["audio"][0]["locked"] = True
        plan = G.plan_sync(G.build_model(tl))
        self.assertEqual(plan.moves, [])
        self.assertEqual(len(plan.skipped), 2)
        self.assertIn("A1 is locked", plan.skipped[0][1])

    def test_locked_track_only_blocks_gaps_it_has_content_after(self):
        # locked V2 only has a clip at 0-2; gaps later are fine and V2 is never moved
        v = [clip("A", 0, 5), clip("B", 7, 10)]
        tl = make_timeline(video=[v, [clip("Logo", 0, 2)]], audio=[[]])
        tl["tracks"]["video"][1]["locked"] = True
        plan = G.plan_sync(G.build_model(tl))
        self.assertEqual([(m.name, m.ns) for m in plan.moves], [("B", 150)])

    def test_min_and_max_range(self):
        m = G.build_model(two_gap_timeline())
        small = G.plan_sync(m, max_f=40)       # only the 1 s gap
        self.assertEqual(small.frames_closed, 30)
        big = G.plan_sync(m, min_f=45)         # only the 2 s gap
        self.assertEqual(big.frames_closed, 60)

    def test_track_plan_moves_linked_partner_only(self):
        tl = two_gap_timeline()
        tl["tracks"]["audio"][0]["clips"][1]["mediaPath"] = "/m/B.mp4"
        m = G.build_model(tl)
        plan = G.plan_track(m, [("video", 0)])
        moved = {(x.kind, x.name): x.ns for x in plan.moves}
        self.assertEqual(moved[("video", "B")], 150)
        self.assertEqual(moved[("audio", "B")], 150)    # linked partner follows
        self.assertEqual(moved[("video", "C")], 240)
        self.assertEqual(plan.drift, set())

    def test_track_plan_flags_drift_for_unlinked_tracks(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 7, 10)]], audio=[[clip("VO", 0, 5), clip("VO2", 8, 12)]])
        plan = G.plan_track(G.build_model(tl), [("video", 0)])
        self.assertEqual(plan.drift, {"A1"})
        self.assertEqual([m.name for m in plan.moves], ["B"])

    def test_track_plan_refuses_collision(self):
        # partner track has an unlinked clip that the shifted partner would land on
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 7, 10, "/m/x")]],
                           audio=[[clip("Mx", 4, 8), clip("B", 7, 10, "/m/x")]])
        plan = G.plan_track(G.build_model(tl), [("video", 0)])
        self.assertEqual(plan.moves, [])
        self.assertIn("overlap", plan.skipped[0][1])

    def test_track_plan_locked_partner(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 7, 10, "/m/x")]], audio=[[clip("B", 7, 10, "/m/x")]])
        tl["tracks"]["audio"][0]["locked"] = True
        plan = G.plan_track(G.build_model(tl), [("video", 0)])
        self.assertEqual(plan.moves, [])
        self.assertIn("locked", plan.skipped[0][1])

    def test_frame_exactness(self):
        tl = make_timeline(video=[[clip("A", 0, 1 / 24 * 50), clip("B", 1 / 24 * 53, 1 / 24 * 80)]], fps=24)
        plan = G.plan_sync(G.build_model(tl))
        self.assertEqual([(m.s, m.ns) for m in plan.moves], [(53, 50)])

    def test_ties_below_one_frame_are_not_gaps(self):
        tl = make_timeline(video=[[clip("A", 0, 5.0), clip("B", 5.001, 8)]], fps=30)
        self.assertEqual(G.global_gaps(G.build_model(tl)), [])

    def test_words(self):
        self.assertEqual(G.fmt_time(75.25), "1:15.2" if round(15.25, 1) == 15.2 else "1:15.3")
        self.assertEqual(G.fmt_len(5, 30), "5 frames")
        self.assertEqual(G.fmt_len(45, 30), "1.5 s")


class Routing(unittest.TestCase):
    def test_commands_route(self):
        for text, name in [("remove all gaps", "gaps_close_all"), ("close the gaps on v1", "gaps_close_track"),
                           ("close this gap", "gaps_close_here"), ("go to the next gap", "gaps_next"),
                           ("previous gap", "gaps_previous"), ("list the gaps", "gaps_list"),
                           ("remove gaps shorter than half a second", "gaps_close_small")]:
            got = match(text)
            self.assertTrue(got and got[0].name == name, (text, got and got[0].name))

    def test_small_gap_slots(self):
        c, slots = match("remove gaps shorter than half a second")
        self.assertEqual(slots, {"secs": "half"})

    def test_tools_registered(self):
        for n in ("gaps_list", "gaps_goto", "gaps_close"):
            self.assertIn(n, editing.TOOLS)


class Handlers(unittest.TestCase):
    def setUp(self):
        HISTORY.items = []

    def test_close_all(self):
        f = fake_with_apply(two_gap_timeline())
        ctx = f.context()
        out = run_command(*match("remove all gaps"), ctx=ctx)
        self.assertIn("Closed 2 gaps", out)
        self.assertIn("sync is kept", out)
        self.assertEqual(len(f.called("nimbusGapsApply")), 1)
        self.assertEqual(f.timeline["tracks"]["video"][0]["clips"][2]["start"], 8.0)
        self.assertEqual(f.timeline["tracks"]["audio"][0]["clips"][2]["start"], 8.0)
        self.assertEqual(HISTORY.items[-1][0], "Close gaps")
        self.assertEqual(HISTORY.items[-1][1], 8)     # 4 moved clips x 2 writes
        # a second pass finds nothing
        self.assertIn("No gaps to close", run_command(*match("remove all gaps"), ctx=f.context()))

    def test_round_trips(self):
        f = fake_with_apply(two_gap_timeline())
        run_command(*match("close all gaps"), ctx=f.context())
        # timeline, apply, timeline read-back (the group's own snapshot call, when present, is not ours)
        self.assertLessEqual(len([c for c in f.calls if not c[0].startswith('nimbusSnapshot')]), 3)

    def test_readback_mismatch_is_reported(self):
        f = fake_with_apply(two_gap_timeline(), drift_bug=True)
        with self.assertRaises(SkillError) as e:
            run_command(*match("remove all gaps"), ctx=f.context())
        self.assertIn("does not match", str(e.exception))

    def test_unconfirmed_apply_is_an_error(self):
        f = FakePremiere(two_gap_timeline()).on("nimbusGapsApply", {"moved": 0, "verified": False})
        with self.assertRaises(SkillError):
            run_command(*match("remove all gaps"), ctx=f.context())

    def test_nothing_to_close_makes_no_change(self):
        f = fake_with_apply(make_timeline(video=[[clip("A", 0, 5), clip("B", 5, 9)]]))
        out = run_command(*match("remove all gaps"), ctx=f.context())
        self.assertIn("No gaps to close", out)
        self.assertEqual(f.called("nimbusGapsApply"), [])

    def test_hints_about_single_track_gaps(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 7, 10)]], audio=[[], [clip("Music", 0, 10)]])
        out = run_command(*match("remove all gaps"), ctx=fake_with_apply(tl).context())
        self.assertIn("single tracks only", out)

    def test_locked_reported(self):
        tl = two_gap_timeline()
        tl["tracks"]["audio"][0]["locked"] = True
        f = fake_with_apply(tl)
        out = run_command(*match("remove all gaps"), ctx=f.context())
        self.assertIn("locked", out)
        self.assertEqual(f.called("nimbusGapsApply"), [])

    def test_big_change_needs_approval(self):
        clips = [clip(f"c{i}", i * 3, i * 3 + 2) for i in range(40)]
        f = fake_with_apply(make_timeline(video=[clips]))
        with self.assertRaises(NeedsApproval) as e:
            run_command(*match("remove all gaps"), ctx=f.context())
        self.assertIn("39 gaps", e.exception.summary)
        self.assertEqual(f.called("nimbusGapsApply"), [])
        out = run_command(*match("remove all gaps"), ctx=f.context(approved=True))
        self.assertIn("Closed 39 gaps", out)
        self.assertEqual(f.timeline["tracks"]["video"][0]["clips"][39]["start"], 39 * 2.0)

    def test_track_close_with_drift_needs_approval(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 7, 10)]], audio=[[clip("VO", 0, 5), clip("VO2", 8, 12)]])
        f = fake_with_apply(tl)
        with self.assertRaises(NeedsApproval) as e:
            run_command(*match("close the gaps on v1"), ctx=f.context())
        self.assertIn("A1", e.exception.summary)
        out = run_command(*match("close the gaps on v1"), ctx=f.context(approved=True))
        self.assertIn("A1 did not move", out)

    def test_track_close_missing_track(self):
        f = fake_with_apply(two_gap_timeline())
        with self.assertRaises(SkillError):
            run_command(*match("close the gaps on v5"), ctx=f.context())

    def test_close_small_only(self):
        f = fake_with_apply(two_gap_timeline())
        out = run_command(*match("close the tiny gaps"), ctx=f.context())    # <= 1 s: the 1 s gap
        self.assertIn("Closed 1 gap ", out)
        self.assertEqual(f.timeline["tracks"]["video"][0]["clips"][1]["start"], 7.0)
        self.assertEqual(f.timeline["tracks"]["video"][0]["clips"][2]["start"], 10.0)

    def test_close_here_global(self):
        f = fake_with_apply(two_gap_timeline(playhead=6.0))
        out = run_command(*match("close this gap"), ctx=f.context())
        self.assertIn("Closed 1 gap ", out)
        self.assertEqual(f.timeline["tracks"]["video"][0]["clips"][1]["start"], 5.0)
        self.assertEqual(f.timeline["tracks"]["video"][0]["clips"][2]["start"], 9.0)   # later gap stays

    def test_close_here_outside_gap(self):
        f = fake_with_apply(two_gap_timeline(playhead=2.0))
        with self.assertRaises(SkillError):
            run_command(*match("close this gap"), ctx=f.context())

    def test_close_here_single_track_gap(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 7, 10, "/m/x")]],
                           audio=[[clip("Music", 0, 10)], [clip("B", 7, 10, "/m/x")]], playhead=6.0)
        f = fake_with_apply(tl)
        out = run_command(*match("close this gap"), ctx=f.context(approved=True))
        self.assertIn("Closed 1 gap", out)

    def test_list(self):
        f = fake_with_apply(two_gap_timeline())
        out = run_command(*match("list the gaps"), ctx=f.context())
        self.assertIn("2 gaps on all tracks", out)
        self.assertIn("2.0 s", out)
        self.assertEqual(run_command(*match("list gaps on v1"), ctx=f.context()).count("on V1"), 3)

    def test_list_none(self):
        f = FakePremiere(make_timeline(video=[[clip("A", 0, 5)]]))
        self.assertEqual(run_command(*match("list the gaps"), ctx=f.context()), "No gaps in the sequence.")

    def test_next_and_previous(self):
        f = fake_with_apply(two_gap_timeline(playhead=0.0))
        out = run_command(*match("go to the next gap"), ctx=f.context())
        self.assertIn("5.0 s", out)
        self.assertEqual(f.timeline["playhead"], 5.0)
        run_command(*match("next gap"), ctx=f.context())
        self.assertEqual(f.timeline["playhead"], 10.0)
        self.assertIn("No next gap", run_command(*match("next gap"), ctx=f.context()))
        out = run_command(*match("previous gap"), ctx=f.context())
        self.assertEqual(f.timeline["playhead"], 5.0)

    def test_tools(self):
        f = fake_with_apply(two_gap_timeline())
        out = run_tool("gaps_close", {"mode": "sync", "max_seconds": 1.5}, ctx=f.context())
        self.assertIn("Closed 1 gap ", out)
        with self.assertRaises(SkillError):
            run_tool("gaps_close", {"mode": "track"}, ctx=fake_with_apply(two_gap_timeline()).context())
        self.assertIn("gap", run_tool("gaps_list", {}, ctx=fake_with_apply(two_gap_timeline()).context()))


if __name__ == "__main__":
    unittest.main()
