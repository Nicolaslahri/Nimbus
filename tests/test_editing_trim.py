"""Trim skill: pure planning (Plan), handlers against FakePremiere, commands and tools. No Premiere needed."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import trim  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

FPS = 30.0
F = 1 / FPS


def fake_premiere(tl):
    """FakePremiere whose nimbusTrimApply writes the plan into the timeline, refusing any moment where two
    clips on one track overlap (so the write ORDER is tested too)."""
    fake = FakePremiere(tl)

    def no_overlap():
        for kind in ("video", "audio"):
            for t in fake.timeline["tracks"][kind]:
                cl = t["clips"]
                for a, b in zip(cl, cl[1:]):
                    assert a["end"] <= b["start"] + 1e-6, f"overlap on {t['name']}: {a['name']} {a['end']} > {b['name']} {b['start']}"

    def apply(a):
        plan = json.loads(a["planJson"])
        for ch in plan["changes"]:
            row = fake.timeline["tracks"][ch["kind"]][ch["track"]]["clips"][ch["index"]]
            if ch["fresh"]:
                for f in ("start", "end", "inPoint", "outPoint"):
                    assert abs(row[f] - ch["was"][f]) < 1e-6, (ch["name"], f)
            row.update(ch["to"])
            no_overlap()
        return {"verified": True, "applied": len(plan["changes"]), "writes": 0}
    fake.on("nimbusTrimApply", apply)
    return fake


def tl2(**kw):
    """V1: A 0-5, B 5-9, C 9-12 with matching audio A1; media starts at source 10 s so there is handle to spare."""
    video = [[("A", 0, 5), ("B", 5, 9), ("C", 9, 12)]]
    audio = [[("A", 0, 5), ("B", 5, 9), ("C", 9, 12)]]
    t = make_timeline(video=video, audio=audio, fps=FPS, **kw)
    for kind in ("video", "audio"):
        for tr in t["tracks"][kind]:
            for c in tr["clips"]:
                c["inPoint"] += 10.0
                c["outPoint"] += 10.0
    return t


def clip(tl, kind, track, name):
    return next(c for c in tl["tracks"][kind][track]["clips"] if c["name"] == name)


class Maths(unittest.TestCase):
    def test_helpers(self):
        self.assertEqual(trim.fr(30, 0.5), 15)
        self.assertEqual(trim.to_frames(30, "half", "seconds"), 15)
        self.assertEqual(trim.to_frames(30, "10", "frames"), 10)
        self.assertEqual(trim.to_frames(25, "1.5", "secs"), 38)
        with self.assertRaises(SkillError):
            trim.to_frames(30, "2.5", "frames")
        with self.assertRaises(SkillError):
            trim.to_frames(30, None, "frames")
        self.assertEqual(trim.rate_of({"speed": 200}), 2.0)
        self.assertEqual(trim.timecode(95, 30), "00:00:03:05")
        self.assertEqual(trim.amount_text(45, 30), "45 frames (1.5 s)")
        self.assertEqual(trim.sign_of("earlier"), -1)
        with self.assertRaises(SkillError):
            trim.sign_of("left", allow_sides=False)

    def test_ripple_tail_trim_moves_later_clips_and_linked_audio(self):
        p = trim.Plan(tl2())
        info = p.trim_edge(("video", 0, 0), "end", -10, ripple=True)
        self.assertEqual(info["shifted"], 4)            # B, C on video and audio
        self.assertEqual(info["partners"], 1)
        a = p.row(("video", 0, 0))
        self.assertAlmostEqual(a["end"], 5 - 10 * F)
        self.assertAlmostEqual(a["outPoint"], 15 - 10 * F)
        self.assertAlmostEqual(a["inPoint"], 10)
        self.assertAlmostEqual(p.row(("video", 0, 1))["start"], 5 - 10 * F)
        self.assertAlmostEqual(p.row(("audio", 0, 2))["end"], 12 - 10 * F)
        self.assertAlmostEqual(p.row(("audio", 0, 0))["end"], 5 - 10 * F)

    def test_non_ripple_tail_leaves_gap(self):
        p = trim.Plan(tl2())
        p.trim_edge(("video", 0, 0), "end", -10, ripple=False, linked=False)
        self.assertAlmostEqual(p.row(("video", 0, 1))["start"], 5)
        self.assertAlmostEqual(p.row(("audio", 0, 0))["end"], 5)          # linked off: audio untouched
        self.assertEqual(len(p.changes), 1)

    def test_head_trim_ripple_keeps_start_non_ripple_moves_it(self):
        with self.assertRaisesRegex(SkillError, "runs across the edit"):     # unlinked audio B would be cut
            trim.Plan(tl2()).trim_edge(("video", 0, 1), "start", -6, ripple=True, linked=False)
        p = trim.Plan(tl2())
        p.trim_edge(("video", 0, 1), "start", -6, ripple=True, linked=False, sync="track")
        b = p.row(("video", 0, 1))
        self.assertAlmostEqual(b["start"], 5)
        self.assertAlmostEqual(b["end"], 9 - 6 * F)
        self.assertAlmostEqual(b["inPoint"], 10 + 6 * F)
        self.assertAlmostEqual(p.row(("video", 0, 2))["start"], 9 - 6 * F)
        q = trim.Plan(tl2())
        q.trim_edge(("video", 0, 1), "start", -6, ripple=False, linked=False)
        b = q.row(("video", 0, 1))
        self.assertAlmostEqual(b["start"], 5 + 6 * F)
        self.assertAlmostEqual(b["end"], 9)
        self.assertAlmostEqual(b["inPoint"], 10 + 6 * F)

    def test_speed_scales_source_movement(self):
        t = tl2()
        clip(t, "video", 0, "A")["speed"] = 2.0
        p = trim.Plan(t)
        p.trim_edge(("video", 0, 0), "end", -10, ripple=False, linked=False)
        self.assertAlmostEqual(p.row(("video", 0, 0))["outPoint"], 15 - 20 * F)

    def test_cannot_trim_whole_clip(self):
        with self.assertRaisesRegex(SkillError, "only 150 frames"):
            trim.Plan(tl2()).trim_edge(("video", 0, 0), "end", -150)

    def test_extend_without_room_explains(self):
        with self.assertRaisesRegex(SkillError, "0 frames of room"):
            trim.Plan(tl2()).trim_edge(("video", 0, 0), "end", 5, ripple=False)

    def test_extend_head_needs_source(self):
        t = tl2()
        clip(t, "video", 0, "B")["inPoint"] = 3 * F        # only 3 frames before
        with self.assertRaisesRegex(SkillError, "only 3 frames of source"):
            trim.Plan(t).trim_edge(("video", 0, 1), "start", 5, ripple=True, linked=False)

    def test_ripple_extend_opens_room_far_end_first(self):
        p = trim.Plan(tl2())
        p.trim_edge(("video", 0, 0), "end", 15, ripple=True, linked=False)
        names = [(c["name"], c["kind"]) for c in p.changes]
        self.assertEqual(names[0], ("C", "video"))      # farthest clip moves first
        self.assertEqual(names[-1], ("A", "video"))
        self.assertAlmostEqual(p.row(("video", 0, 2))["end"], 12.5)

    def test_ripple_refuses_clip_running_across_the_edit(self):
        t = make_timeline(video=[[("A", 0, 5), ("B", 5, 9)], [("Over", 3, 7)]], fps=FPS)
        with self.assertRaisesRegex(SkillError, "runs across the edit"):
            trim.Plan(t).trim_edge(("video", 0, 0), "end", -10, ripple=True)
        p = trim.Plan(t)                                  # one track only is fine
        p.trim_edge(("video", 0, 0), "end", -10, ripple=True, sync="track")
        self.assertAlmostEqual(p.row(("video", 1, 0))["start"], 3)
        p = trim.Plan(t)                                  # a clip fully before the removed part does not block
        p.trim_edge(("video", 0, 0), "end", -10, ripple=False)

    def test_locked_track_is_left_alone_and_reported(self):
        t = tl2()
        t["tracks"]["audio"][0]["locked"] = True
        p = trim.Plan(t)
        info = p.trim_edge(("video", 0, 0), "end", -10, ripple=True)
        self.assertIn("A1", info["skipped"])
        self.assertAlmostEqual(p.row(("audio", 0, 1))["start"], 5)
        t["tracks"]["video"][0]["locked"] = True
        with self.assertRaisesRegex(SkillError, "locked"):
            trim.Plan(t).trim_edge(("video", 0, 0), "end", -10)

    def test_roll(self):
        p = trim.Plan(tl2())
        info = p.roll(("video", 0, 0), ("video", 0, 1), 3)
        a, b = p.row(("video", 0, 0)), p.row(("video", 0, 1))
        self.assertAlmostEqual(a["end"], 5 + 3 * F)
        self.assertAlmostEqual(a["outPoint"], 15 + 3 * F)
        self.assertAlmostEqual(b["start"], 5 + 3 * F)
        self.assertAlmostEqual(b["inPoint"], 10 + 3 * F)
        self.assertEqual(info["partners"], 1)                          # audio rolled as well
        self.assertAlmostEqual(p.row(("audio", 0, 1))["start"], 5 + 3 * F)
        q = trim.Plan(tl2())
        q.roll(("video", 0, 0), ("video", 0, 1), -4)
        self.assertAlmostEqual(q.row(("video", 0, 1))["inPoint"], 10 - 4 * F)

    def test_roll_errors(self):
        t = make_timeline(video=[[("A", 0, 5), ("B", 6, 9)]], fps=FPS)
        with self.assertRaisesRegex(SkillError, "do not touch"):
            trim.Plan(t).roll(("video", 0, 0), ("video", 0, 1), 3)
        with self.assertRaisesRegex(SkillError, "swallow"):
            trim.Plan(tl2()).roll(("video", 0, 0), ("video", 0, 1), 120)
        t2 = tl2()
        clip(t2, "video", 0, "B")["inPoint"] = 2 * F
        with self.assertRaisesRegex(SkillError, "only 2 frames of source"):
            trim.Plan(t2).roll(("video", 0, 0), ("video", 0, 1), -5, linked=False)

    def test_slip(self):
        p = trim.Plan(tl2())
        p.slip(("video", 0, 1), 12)
        b = p.row(("video", 0, 1))
        self.assertAlmostEqual(b["inPoint"], 10 + 12 * F)
        self.assertAlmostEqual(b["outPoint"], 14 + 12 * F)
        self.assertAlmostEqual(b["start"], 5)
        self.assertAlmostEqual(p.row(("audio", 0, 1))["inPoint"], 10 + 12 * F)
        with self.assertRaisesRegex(SkillError, "of source before"):
            trim.Plan(tl2()).slip(("video", 0, 1), -400)

    def test_slide(self):
        p = trim.Plan(tl2())
        info = p.slide(("video", 0, 1), 6)
        a, b, c = (p.row(("video", 0, i)) for i in range(3))
        self.assertAlmostEqual(a["end"], 5 + 6 * F)
        self.assertAlmostEqual(a["outPoint"], 15 + 6 * F)
        self.assertAlmostEqual(b["start"], 5 + 6 * F)
        self.assertAlmostEqual(b["end"], 9 + 6 * F)
        self.assertAlmostEqual(b["inPoint"], 10)                       # same source
        self.assertAlmostEqual(c["start"], 9 + 6 * F)
        self.assertAlmostEqual(c["inPoint"], 10 + 6 * F)
        self.assertEqual((info["before"], info["after"]), ("A", "C"))
        with self.assertRaisesRegex(SkillError, "touching both sides"):
            trim.Plan(tl2()).slide(("video", 0, 0), 3)
        with self.assertRaisesRegex(SkillError, "swallow"):
            trim.Plan(tl2()).slide(("video", 0, 1), 200)


class Handlers(unittest.TestCase):
    def setUp(self):
        HISTORY.items.clear()

    def run_cmd(self, text, fake):
        got = match(text)
        self.assertIsNotNone(got, text)
        return run_command(*got, ctx=fake.context())

    def test_trim_to_playhead_picks_the_nearer_edge_and_ripples(self):
        fake = fake_premiere(tl2(playhead=4.0))          # 1 s from A's end, 4 s from its start
        msg = self.run_cmd("trim to the playhead", fake)
        t = fake.timeline
        self.assertAlmostEqual(clip(t, "video", 0, "A")["end"], 4.0)
        self.assertAlmostEqual(clip(t, "video", 0, "B")["start"], 4.0)
        self.assertAlmostEqual(clip(t, "audio", 0, "C")["end"], 11.0)
        self.assertIn("Trimmed 30 frames (1 s) off the end of 'A'", msg)
        self.assertIn("to the playhead", msg)
        self.assertEqual(len(fake.called("nimbusTrimApply")), 1)
        self.assertEqual(len(fake.called("nimbusTimeline")), 1)        # one read, one write
        self.assertEqual(HISTORY.items[-1][0], "Trim to playhead")
        self.assertGreater(HISTORY.items[-1][1], 0)

    def test_trim_start_to_playhead_without_ripple(self):
        fake = fake_premiere(tl2(playhead=1.0))
        msg = self.run_cmd("trim the start to the playhead without ripple", fake)
        a = clip(fake.timeline, "video", 0, "A")
        self.assertAlmostEqual(a["start"], 1.0)
        self.assertAlmostEqual(a["inPoint"], 11.0)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["start"], 5.0)
        self.assertIn("no ripple", msg)

    def test_trim_to_playhead_errors(self):
        with self.assertRaisesRegex(SkillError, "on the edge"):      # at a cut the clip starting there is "under" the playhead
            self.run_cmd("trim to the playhead", fake_premiere(tl2(playhead=5.0)))
        fake = fake_premiere(tl2(playhead=2.0, selected=("C",)))
        with self.assertRaisesRegex(SkillError, "not inside the selected clip"):
            self.run_cmd("trim to the playhead", fake)
        with self.assertRaisesRegex(SkillError, "select a clip"):
            self.run_cmd("trim to the playhead", fake_premiere(make_timeline(fps=FPS)))
        self.assertEqual(fake.called("nimbusTrimApply"), [])

    def test_trim_frames_commands(self):
        fake = fake_premiere(tl2(selected=("B",)))
        msg = self.run_cmd("trim 10 frames off the start", fake)
        b = clip(fake.timeline, "video", 0, "B")
        self.assertAlmostEqual(b["start"], 5.0)
        self.assertAlmostEqual(b["end"], 9 - 10 * F)
        self.assertIn("Trimmed 10 frames off the start of 'B'", msg)
        self.assertIn("rippled, 2 later clips moved", msg)
        fake = fake_premiere(tl2(selected=("B",)))
        self.run_cmd("trim a second off the end without ripple", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["end"], 8.0)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "C")["start"], 9.0)
        fake = fake_premiere(tl2(selected=("B",)))
        self.run_cmd("trim the last half a second", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["end"], 8.5)

    def test_extend_commands(self):
        fake = fake_premiere(tl2(selected=("B",)))
        with self.assertRaisesRegex(SkillError, "room"):
            self.run_cmd("extend the end by 10 frames", fake)
        self.run_cmd("ripple extend the end by 10 frames", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["end"], 9 + 10 * F)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "C")["start"], 9 + 10 * F)
        self.assertAlmostEqual(clip(fake.timeline, "audio", 0, "B")["end"], 9 + 10 * F)

    def test_extend_to_playhead_into_a_gap_and_by_rolling(self):
        t = make_timeline(video=[[("A", 0, 5), ("B", 8, 12)]], fps=FPS, playhead=7.0, selected=("A",))
        fake = fake_premiere(t)
        msg = self.run_cmd("extend this to the playhead", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "A")["end"], 7.0)
        self.assertIn("Extended the end of 'A' by 60 frames (2 s) to the playhead", msg)
        self.assertIn("no ripple", msg)
        # touching neighbour: the cut rolls
        fake = fake_premiere(tl2(playhead=6.0, selected=("A",)))
        msg = self.run_cmd("extend this to the playhead", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "A")["end"], 6.0)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["start"], 6.0)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "C")["start"], 9.0)
        self.assertIn("by rolling", msg)
        # head: playhead before the clip, previous clip touching
        fake = fake_premiere(tl2(playhead=4.0, selected=("B",)))
        self.run_cmd("extend the start to the playhead", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["start"], 4.0)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "A")["end"], 4.0)
        # inside the clip: refused
        with self.assertRaisesRegex(SkillError, "inside"):
            self.run_cmd("extend this to the playhead", fake_premiere(tl2(playhead=2.0, selected=("A",))))

    def test_roll_command_uses_cut_nearest_playhead(self):
        fake = fake_premiere(tl2(playhead=8.5, selected=("B",)))      # closer to B|C at 9 than A|B at 5
        msg = self.run_cmd("roll the edit 3 frames left", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["end"], 9 - 3 * F)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "C")["start"], 9 - 3 * F)
        self.assertIn("Rolled the cut between 'B' and 'C' 3 frames earlier", msg)
        fake = fake_premiere(tl2(playhead=5.0))                        # clip under playhead is B; its start cut
        self.run_cmd("roll this cut 5 frames later", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "A")["end"], 5 + 5 * F)
        with self.assertRaisesRegex(SkillError, "no cut"):
            self.run_cmd("roll the edit 3 frames left", fake_premiere(make_timeline(video=[[("A", 0, 5)]], fps=FPS, playhead=1)))

    def test_slip_and_slide_commands(self):
        fake = fake_premiere(tl2(selected=("B",)))
        msg = self.run_cmd("slip this 10 frames later", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["inPoint"], 10 + 10 * F)
        self.assertIn("Slipped 'B' 10 frames", msg)
        self.run_cmd("slip the clip back 4 frames", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["inPoint"], 10 + 6 * F)
        fake = fake_premiere(tl2(selected=("B",)))
        msg = self.run_cmd("slide this 5 frames left", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["start"], 5 - 5 * F)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "A")["end"], 5 - 5 * F)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "C")["start"], 9 - 5 * F)
        self.assertAlmostEqual(clip(fake.timeline, "audio", 0, "B")["start"], 5 - 5 * F)
        self.assertIn("total length unchanged", msg)

    def test_stacked_tracks_ripple_once(self):
        t = make_timeline(video=[[("A", 0, 5), ("B", 5, 9)], [("X", 0, 5), ("Y", 5, 9)]], fps=FPS, playhead=4.0, selected=("A", "X"))
        fake = fake_premiere(t)
        self.run_cmd("trim to the playhead", fake)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "A")["end"], 4.0)
        self.assertAlmostEqual(clip(fake.timeline, "video", 1, "X")["end"], 4.0)
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["start"], 4.0)
        self.assertAlmostEqual(clip(fake.timeline, "video", 1, "Y")["start"], 4.0)

    def test_asks_before_trimming_many_clips(self):
        video = [[(f"c{i}", i * 2, i * 2 + 2) for i in range(12)]]
        names = tuple(f"c{i}" for i in range(12))
        fake = fake_premiere(make_timeline(video=video, fps=FPS, selected=names))
        with self.assertRaises(NeedsApproval) as cm:
            self.run_cmd("trim 5 frames off the end", fake)
        self.assertIn("12 clips", cm.exception.summary)
        self.assertEqual(fake.called("nimbusTrimApply"), [])
        got = match("trim 5 frames off the end")
        run_command(*got, ctx=fake.context(approved=True))
        self.assertEqual(len(fake.called("nimbusTrimApply")), 1)
        self.assertAlmostEqual(fake.timeline["tracks"]["video"][0]["clips"][11]["end"], 24 - 12 * 5 * F)

    def test_unconfirmed_apply_is_not_claimed(self):
        fake = fake_premiere(tl2(playhead=4.0))
        fake.on("nimbusTrimApply", {"verified": False, "applied": 0})
        with self.assertRaisesRegex(SkillError, "did not confirm"):
            self.run_cmd("trim to the playhead", fake)

    def test_host_error_text_reaches_the_user(self):
        import premiere
        fake = fake_premiere(tl2(playhead=4.0))

        def boom(a):
            raise premiere.PremiereError("A has only 3 frames of source left after its end")
        fake.on("nimbusTrimApply", boom)
        with self.assertRaisesRegex(SkillError, "only 3 frames of source"):
            self.run_cmd("trim to the playhead", fake)
        self.assertEqual(HISTORY.items, [])

    def test_handles(self):
        fake = fake_premiere(tl2(selected=("B",)))
        fake.on("nimbusTrimHandles", {"fps": 30, "handles": [{"ref": {}, "head": 300, "tail": None}]})
        msg = self.run_cmd("how much handle do i have", fake)
        self.assertIn("300 frames before the start", msg)
        self.assertIn("unknown", msg)
        self.assertEqual(fake.called("nimbusTrimApply"), [])


class Tools(unittest.TestCase):
    def test_registered_and_unique(self):
        names = {n for n in editing.TOOLS if n.startswith("trim_")}
        self.assertEqual(names, {"trim_edge", "trim_to_playhead", "trim_extend_to_playhead", "trim_roll", "trim_slip",
                                 "trim_slide", "trim_handles"})
        self.assertTrue(any(h["name"] == "trim_roll" for h in editing.find_tools("roll edit move the cut")))

    def test_trim_edge_tool(self):
        fake = fake_premiere(tl2(selected=("B",)))
        msg = run_tool("trim_edge", {"edge": "end", "action": "trim", "seconds": 0.5, "ripple": False, "bogus": 1}, ctx=fake.context())
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["end"], 8.5)
        self.assertIn("no ripple", msg)
        with self.assertRaisesRegex(SkillError, "give frames or seconds"):
            run_tool("trim_edge", {"edge": "end"}, ctx=fake.context())
        with self.assertRaisesRegex(SkillError, "start or end"):
            run_tool("trim_edge", {"edge": "middle", "frames": 3}, ctx=fake.context())
        with self.assertRaisesRegex(SkillError, "sync is"):
            run_tool("trim_edge", {"edge": "end", "frames": 3, "sync": "x"}, ctx=fake.context())

    def test_tools_roll_slip_slide_playhead(self):
        fake = fake_premiere(tl2(selected=("B",), playhead=8.0))
        run_tool("trim_roll", {"frames": 6, "direction": "later", "edge": "end"}, ctx=fake.context())
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["end"], 9 + 6 * F)
        run_tool("trim_slip", {"frames": 3, "direction": "earlier"}, ctx=fake.context())
        with self.assertRaisesRegex(SkillError, "earlier or later"):
            run_tool("trim_slip", {"frames": 3, "direction": "left"}, ctx=fake.context())
        run_tool("trim_to_playhead", {"edge": "end", "ripple": "false"}, ctx=fake.context())
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["end"], 8.0)
        fake = fake_premiere(tl2(selected=("B",)))
        run_tool("trim_slide", {"seconds": 0.2, "direction": "right"}, ctx=fake.context())
        self.assertAlmostEqual(clip(fake.timeline, "video", 0, "B")["start"], 5 + 6 * F)


if __name__ == "__main__":
    unittest.main()
