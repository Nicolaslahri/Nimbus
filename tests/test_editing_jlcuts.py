"""J-cut / L-cut skill: planning is pure Python; handlers run against FakePremiere."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import jlcuts as J  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

FPS = 30.0


def clip(name, s, e, i=0.0, media=None, **kw):
    d = {"name": name, "start": float(s), "end": float(e), "inPoint": float(i), "outPoint": float(i) + float(e - s),
         "mediaPath": media if media is not None else f"/m/{name}.mp4", "nodeId": f"n-{name}"}
    d.update(kw)
    return d


def dialogue(**kw):
    """V1: A 0-5, B 5-10 ; A1: A 0-5 (source 0-5), B 5-10 (source starts at 2 s = 60 frames of head)."""
    v = [clip("A", 0, 5), clip("B", 5, 10, 2.0)]
    a = [clip("A", 0, 5), clip("B", 5, 10, 2.0)]
    return make_timeline(video=[v], audio=[a], fps=FPS, playhead=5.0, **kw)


def fake_for(tl, tails=None, apply_bug=False):
    """FakePremiere whose nimbusJlcutsApply really changes the timeline dict."""
    f = FakePremiere(tl)

    def apply(a):
        plan = json.loads(a["planJson"])
        for ch in plan["changes"]:
            c = f.timeline["tracks"]["audio"][ch["track"]]["clips"][ch["index"]]
            assert c["name"] == ch["name"]
            c.update(ch["to"])
            if apply_bug:
                c["start"] += 0.5
        return {"verified": not apply_bug, "applied": len({(c["track"], c["index"]) for c in plan["changes"]}), "writes": 1}

    def handles(a):
        out = []
        for ref in json.loads(a["refsJson"]):
            t = (tails or {}).get((ref["track"], ref["index"]), 1000)
            out.append({"ref": ref, "head": 0, "tail": t} if not isinstance(t, str) else {"ref": ref, "error": t})
        return {"fps": FPS, "handles": out}

    f.on("nimbusJlcutsApply", apply)
    f.on("nimbusJlcutsHandles", handles)
    return f


class Pure(unittest.TestCase):
    def test_find_cuts(self):
        cuts = J.find_cuts(dialogue())
        self.assertEqual([c.frame for c in cuts], [150])
        self.assertEqual(cuts[0].vin[0]["name"], "B")
        self.assertEqual(cuts[0].vout[0]["name"], "A")

    def test_gap_is_not_a_cut(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 6, 10)]], audio=[[]])
        self.assertEqual(J.find_cuts(tl), [])

    def test_nearest_cut(self):
        cuts = J.find_cuts(dialogue())
        self.assertIsNotNone(J.nearest_cut(cuts, 160, FPS))
        self.assertIsNone(J.nearest_cut(cuts, 150 + 70, FPS))

    def test_to_frames(self):
        self.assertEqual(J.to_frames(30, "10", "frames"), 10)
        self.assertEqual(J.to_frames(30, "half", "second"), 15)
        self.assertEqual(J.to_frames(25, "250", "ms"), 6)           # 6.25 -> 6
        self.assertEqual(J.to_frames(30), 15)                      # default half a second
        self.assertEqual(J.to_frames(30, frames=8), 8)
        self.assertEqual(J.to_frames(30, seconds=1.5), 45)
        with self.assertRaises(SkillError):
            J.to_frames(30, "2.5", "frames")
        with self.assertRaises(SkillError):
            J.to_frames(30, "100", "seconds")
        with self.assertRaises(SkillError):
            J.to_frames(30, "0", "frames")

    def test_parse_tracks(self):
        self.assertEqual(J.parse_tracks("a1 and a2"), {0, 1})
        self.assertEqual(J.parse_tracks("1, 3"), {0, 2})
        self.assertEqual(J.parse_tracks("audio 2"), {1})
        self.assertEqual(J.parse_tracks(None), set())
        with self.assertRaises(SkillError):
            J.parse_tracks("v1")

    def test_j_on_one_track_rolls_neighbour(self):
        tl = dialogue()
        res = J.make_plan(tl, J.find_cuts(tl), "j", 10, set())
        self.assertEqual(len(res.done), 1)
        ch = res.plan.changes
        self.assertEqual([c["name"] for c in ch], ["A", "B"])          # neighbour shrinks first
        a, b = ch
        self.assertAlmostEqual(a["to"]["end"], 140 / FPS)
        self.assertAlmostEqual(a["to"]["outPoint"], 140 / FPS)
        self.assertAlmostEqual(b["to"]["start"], 140 / FPS)
        self.assertAlmostEqual(b["to"]["inPoint"], 2.0 - 10 / FPS)     # sound stays in sync
        self.assertAlmostEqual(b["to"]["outPoint"], 7.0)
        self.assertTrue(a["fresh"] and b["fresh"])

    def test_j_no_handle(self):
        v = [clip("A", 0, 5), clip("B", 5, 10, 0.2)]                    # only 6 frames of head
        tl = make_timeline(video=[v], audio=[[clip("A", 0, 5), clip("B", 5, 10, 0.2)]], fps=FPS)
        res = J.make_plan(tl, J.find_cuts(tl), "j", 10, set())
        self.assertEqual(res.done, [])
        self.assertIn("only 6 frames of source before", res.skipped[0]["why"])
        self.assertEqual(res.plan.changes, [])

    def test_j_would_swallow_neighbour(self):
        a = [clip("S", 4.9, 5.0, media="/m/sfx.wav"), clip("B", 5, 10, 2.0)]
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 5, 10, 2.0)]], audio=[a], fps=FPS)
        # explicit track so the sfx clip is not the question; 10 frames would run over the 3-frame sfx clip
        res = J.make_plan(tl, J.find_cuts(tl), "j", 10, {0})
        self.assertEqual(res.done, [])
        self.assertIn("run over all of 'S'", res.skipped[0]["why"])

    def test_j_free_gap_needs_no_roll(self):
        a = [clip("A", 0, 4), clip("B", 5, 10, 2.0)]                    # 1 s gap before B
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 5, 10, 2.0)]], audio=[a], fps=FPS)
        res = J.make_plan(tl, J.find_cuts(tl), "j", 15, set())
        self.assertEqual([c["name"] for c in res.plan.changes], ["B"])
        self.assertEqual(res.done[0]["shrunk"], [])

    def test_j_partial_overlap_trims_neighbour(self):
        a = [clip("A", 0, 4.8), clip("B", 5, 10, 2.0)]                  # A ends 6 frames before the cut
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 5, 10, 2.0)]], audio=[a], fps=FPS)
        res = J.make_plan(tl, J.find_cuts(tl), "j", 15, set())
        self.assertEqual([c["name"] for c in res.plan.changes], ["A", "B"])
        self.assertAlmostEqual(res.plan.changes[0]["to"]["end"], 135 / FPS)

    def test_l_rolls_next_clip(self):
        tl = dialogue()
        res = J.make_plan(tl, J.find_cuts(tl), "l", 12, set(), {(0, 0): 500})
        self.assertEqual(len(res.done), 1)
        nxt, cur = res.plan.changes
        self.assertEqual((nxt["name"], cur["name"]), ("B", "A"))
        self.assertAlmostEqual(nxt["to"]["start"], 162 / FPS)
        self.assertAlmostEqual(nxt["to"]["inPoint"], 2.0 + 12 / FPS)
        self.assertAlmostEqual(cur["to"]["end"], 162 / FPS)
        self.assertAlmostEqual(cur["to"]["outPoint"], 5.0 + 12 / FPS)

    def test_l_short_tail(self):
        tl = dialogue()
        res = J.make_plan(tl, J.find_cuts(tl), "l", 12, set(), {(0, 0): 5})
        self.assertEqual(res.done, [])
        self.assertIn("only 5 frames of source after", res.skipped[0]["why"])

    def test_l_unknown_tail_goes_ahead_and_error_tail_skips(self):
        tl = dialogue()
        self.assertEqual(len(J.make_plan(tl, J.find_cuts(tl), "l", 12, set(), {(0, 0): None}).done), 1)
        res = J.make_plan(tl, J.find_cuts(tl), "l", 12, set(), {(0, 0): "clip not found"})
        self.assertEqual(res.done, [])

    def test_speed_scales_source(self):
        v = [clip("A", 0, 5), clip("B", 5, 10, 2.0)]
        a = [clip("A", 0, 5), clip("B", 5, 10, 2.0, speed=2.0)]          # 2x: 10 frames = 20 source frames
        tl = make_timeline(video=[v], audio=[a], fps=FPS)
        res = J.make_plan(tl, J.find_cuts(tl), "j", 10, set())
        self.assertAlmostEqual(res.plan.changes[1]["to"]["inPoint"], 2.0 - 20 / FPS)
        # head is 60 source frames; at 2x that is 30 timeline frames of room
        tl2 = make_timeline(video=[v], audio=[[clip("A", 0, 5), clip("B", 5, 10, 2.0, speed=2.0)]], fps=FPS)
        self.assertEqual(J.make_plan(tl2, J.find_cuts(tl2), "j", 31, set()).done, [])
        self.assertEqual(len(J.make_plan(tl2, J.find_cuts(tl2), "j", 30, set()).done), 1)

    def test_other_track_audio_not_touched_and_no_roll(self):
        # speakers alternate: A on A1, B on A2. J on B: A2 has room, A1 keeps playing (a true overlap)
        v = [clip("A", 0, 5), clip("B", 5, 10, 2.0)]
        tl = make_timeline(video=[v], audio=[[clip("A", 0, 5)], [clip("B", 5, 10, 2.0)]], fps=FPS)
        res = J.make_plan(tl, J.find_cuts(tl), "j", 10, set())
        self.assertEqual([(c["track"], c["name"]) for c in res.plan.changes], [(1, "B")])

    def test_unlinked_audio_ignored_unless_track_named(self):
        v = [clip("A", 0, 5), clip("B", 5, 10)]
        music = [clip("Song", 0, 20, 3.0, media="/m/song.wav")]
        tl = make_timeline(video=[v], audio=[music], fps=FPS)
        res = J.make_plan(tl, J.find_cuts(tl), "j", 10, set())
        self.assertEqual(res.done, [])
        self.assertIn("no dialogue audio starts at the cut", res.skipped[0]["why"])

    def test_locked_and_muted_tracks(self):
        tl = dialogue()
        tl["tracks"]["audio"][0]["locked"] = True
        res = J.make_plan(tl, J.find_cuts(tl), "j", 10, set())
        self.assertEqual(res.done, [])
        self.assertIn("A1 is locked", res.skipped[0]["why"])
        tl = dialogue()
        tl["tracks"]["audio"][0]["muted"] = True
        self.assertEqual(J.make_plan(tl, J.find_cuts(tl), "j", 10, set()).done, [])
        self.assertEqual(len(J.make_plan(tl, J.find_cuts(tl), "j", 10, {0}).done), 1)   # named on purpose

    def test_batch_cascades_without_overlap(self):
        # three shots in a row on one track, each audio clip 1 s; J of 10 frames at both cuts
        v = [clip("A", 0, 1), clip("B", 1, 2, 1.0), clip("C", 2, 3, 1.0)]
        a = [clip("A", 0, 1), clip("B", 1, 2, 1.0), clip("C", 2, 3, 1.0)]
        tl = make_timeline(video=[v], audio=[a], fps=FPS)
        res = J.make_plan(tl, J.find_cuts(tl), "j", 10, set())
        self.assertEqual(len(res.done), 2)
        rows = res.plan.tracks[0]["clips"]
        for p, q in zip(rows, rows[1:]):
            self.assertLessEqual(p["end"], q["start"] + 1e-9)
        # B was shrunk by the second cut after being moved by the first: its second change is not "fresh"
        b_changes = [c for c in res.plan.changes if c["name"] == "B"]
        self.assertEqual([c["fresh"] for c in b_changes], [True, False])
        self.assertAlmostEqual(b_changes[-1]["to"]["start"], 20 / FPS)
        self.assertAlmostEqual(b_changes[-1]["to"]["end"], 50 / FPS)

    def test_scope_selected_and_range(self):
        v = [clip("A", 0, 1), clip("B", 1, 2, 1.0), clip("C", 2, 3, 1.0)]
        tl = make_timeline(video=[v], audio=[[]], fps=FPS, selected=("B",))
        cuts = J.find_cuts(tl)
        self.assertEqual([c.frame for c in J.pick_cuts(tl, cuts, "selected")], [30, 60])
        tl["inPoint"], tl["outPoint"] = 0.5, 1.5
        self.assertEqual([c.frame for c in J.pick_cuts(tl, cuts, "range")], [30])
        tl["inPoint"], tl["outPoint"] = 0.0, tl["seconds"]
        with self.assertRaises(SkillError):
            J.pick_cuts(tl, cuts, "range")
        tl2 = make_timeline(video=[v], audio=[[]], fps=FPS)
        with self.assertRaises(SkillError):
            J.pick_cuts(tl2, J.find_cuts(tl2), "selected")


class Handlers(unittest.TestCase):
    def test_j_command_end_to_end(self):
        f = fake_for(dialogue())
        before = len(HISTORY.items)
        out = run_command(*match("j cut 10 frames"), ctx=f.context())
        self.assertIn("J-cut at 00:00:05:00", out)
        self.assertIn("10 frames before the picture", out)
        self.assertIn("Verified", out)
        self.assertEqual(len(f.called("nimbusJlcutsApply")), 1)
        self.assertEqual(f.called("nimbusJlcutsHandles"), [])      # J needs no source-tail check
        row = f.timeline["tracks"]["audio"][0]["clips"]
        self.assertAlmostEqual(row[1]["start"], 140 / FPS)
        self.assertAlmostEqual(row[0]["end"], 140 / FPS)
        self.assertEqual(len(HISTORY.items), before + 1)
        self.assertEqual(HISTORY.items[-1][0], "J-cut")

    def test_round_trips(self):
        f = fake_for(dialogue())
        run_command(*match("l cut"), ctx=f.context())
        names = [fn for fn, _ in f.calls]
        self.assertEqual(names.count("nimbusTimeline"), 1)
        self.assertLessEqual(len(names), 3)

    def test_l_command_default_half_second(self):
        f = fake_for(dialogue())
        out = run_command(*match("make this an l cut"), ctx=f.context())
        self.assertIn("L-cut at 00:00:05:00", out)
        self.assertIn("15 frames", out)
        row = f.timeline["tracks"]["audio"][0]["clips"]
        self.assertAlmostEqual(row[0]["end"], 165 / FPS)
        self.assertAlmostEqual(row[1]["start"], 165 / FPS)

    def test_l_short_tail_error(self):
        f = fake_for(dialogue(), tails={(0, 0): 3})
        with self.assertRaises(SkillError) as cm:
            run_command(*match("l cut 10 frames"), ctx=f.context())
        self.assertIn("only 3 frames of source after", str(cm.exception))
        self.assertEqual(f.called("nimbusJlcutsApply"), [])

    def test_no_cut_near_playhead(self):
        tl = dialogue()
        tl["playhead"] = 9.0
        with self.assertRaises(SkillError) as cm:
            run_command(*match("j cut"), ctx=fake_for(tl).context())
        self.assertIn("no cut within two seconds", str(cm.exception))

    def test_nearest_cut_used(self):
        tl = dialogue()
        tl["playhead"] = 5.4
        out = run_command(*match("j cut 5 frames"), ctx=fake_for(tl).context())
        self.assertIn("00:00:05:00", out)

    def test_explicit_track(self):
        v = [clip("A", 0, 5), clip("B", 5, 10, 2.0)]
        tl = make_timeline(video=[v], audio=[[clip("A", 0, 5), clip("B", 5, 10, 2.0)],
                                              [clip("Room", 0, 10, 3.0, media="/m/room.wav")]], fps=FPS, playhead=5.0)
        tl["tracks"]["audio"][1]["clips"] = [clip("R1", 0, 5, 3.0, media="/m/r.wav"), clip("R2", 5, 10, 3.0, media="/m/r2.wav")]
        for i, c in enumerate(tl["tracks"]["audio"][1]["clips"]):
            c["index"] = i
        f = fake_for(tl)
        out = run_command(*match("j cut 10 frames on a2"), ctx=f.context())
        self.assertIn("A2 'R2'", out)
        self.assertNotIn("A1 'B'", out)

    def test_verify_failure_reported(self):
        f = fake_for(dialogue(), apply_bug=True)
        with self.assertRaises(SkillError) as cm:
            run_command(*match("j cut 10 frames"), ctx=f.context())
        self.assertIn("did not confirm", str(cm.exception))

    def test_batch_needs_approval_then_runs(self):
        v = [clip("A", 0, 1), clip("B", 1, 2, 1.0), clip("C", 2, 3, 1.0)]
        a = [clip("A", 0, 1), clip("B", 1, 2, 1.0), clip("C", 2, 3, 1.0)]
        tl = make_timeline(video=[v], audio=[a], fps=FPS)
        f = fake_for(tl)
        with self.assertRaises(NeedsApproval) as cm:
            run_command(*match("make every cut a j cut 10 frames"), ctx=f.context())
        self.assertIn("2 J-cuts of 10 frames", cm.exception.summary)
        self.assertEqual(f.called("nimbusJlcutsApply"), [])
        out = run_command(*match("make every cut a j cut 10 frames"), ctx=f.context(approved=True))
        self.assertIn("Made 2 J-cuts of 10 frames", out)
        self.assertEqual(len(f.called("nimbusJlcutsApply")), 1)

    def test_batch_l_checks_every_tail_in_one_call(self):
        v = [clip("A", 0, 1), clip("B", 1, 2, 1.0), clip("C", 2, 3, 1.0)]
        a = [clip("A", 0, 1), clip("B", 1, 2, 1.0), clip("C", 2, 3, 1.0)]
        tl = make_timeline(video=[v], audio=[a], fps=FPS)
        f = fake_for(tl, tails={(0, 1): 2})            # B has only 2 frames of source after it
        out = run_command(*match("l cut every cut 10 frames"), ctx=f.context(approved=True))
        self.assertEqual(len(f.called("nimbusJlcutsHandles")), 1)
        self.assertIn("L-cut at 00:00:01:00", out)
        self.assertIn("Skipped", out)
        self.assertIn("only 2 frames of source after", out)

    def test_selected_scope_with_one_cut_runs_after_approval_only_if_many(self):
        v = [clip("A", 0, 1), clip("B", 1, 2, 1.0)]
        a = [clip("A", 0, 1), clip("B", 1, 2, 1.0)]
        tl = make_timeline(video=[v], audio=[a], fps=FPS, selected=("B",))
        f = fake_for(tl)
        out = run_command(*match("j cut the selected cuts 5 frames"), ctx=f.context())   # one cut: no ask
        self.assertIn("J-cut at", out)

    def test_nothing_possible_says_why(self):
        tl = dialogue()
        tl["tracks"]["audio"][0]["clips"][1]["inPoint"] = 0.0
        tl["tracks"]["audio"][0]["clips"][1]["outPoint"] = 5.0
        with self.assertRaises(SkillError) as cm:
            run_command(*match("j cut 10 frames"), ctx=fake_for(tl).context())
        self.assertIn("No J-cut made", str(cm.exception))
        self.assertIn("only 0 frames of source before", str(cm.exception))

    def test_tool_and_preview(self):
        f = fake_for(dialogue())
        txt = run_tool("jlcuts_preview", {"kind": "j", "frames": 10}, ctx=f.context())
        self.assertIn("would move 1 audio clip", txt)
        self.assertEqual(f.called("nimbusJlcutsApply"), [])
        out = run_tool("jlcuts_apply", {"kind": "l", "seconds": 1, "tracks": "a1"}, ctx=f.context())
        self.assertIn("30 frames (1 s)", out)
        with self.assertRaises(SkillError):
            run_tool("jlcuts_apply", {"kind": "x"}, ctx=f.context())

    def test_registered(self):
        self.assertIn("jlcuts_apply", editing.TOOLS)
        self.assertIn("jlcuts_preview", editing.TOOLS)
        self.assertEqual(editing.LOAD_ERRORS.get("jlcuts"), None)
        names = {c.name for c in editing.COMMANDS if c.module.endswith("jlcuts")}
        self.assertEqual(names, {"jlcuts_j", "jlcuts_l", "jlcuts_all"})


if __name__ == "__main__":
    unittest.main()
