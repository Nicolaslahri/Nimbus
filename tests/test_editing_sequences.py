"""Sequences skill: pure logic and handlers against FakePremiere (no Premiere needed)."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import sequences as S  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def seq(i, name, active=False, w=1920, h=1080, seconds=60.0):
    return {"index": i, "id": f"id{i}", "name": name, "width": w, "height": h, "fps": 29.97, "videoTracks": 3,
            "audioTracks": 2, "videoClips": 4, "audioClips": 4, "seconds": seconds, "active": active}


SEQS = [seq(0, "Sequence 01", True), seq(1, "Interview Main"), seq(2, "B-Roll Pass"), seq(3, "Interview Main v2")]


def fake(seqs=None, **tl):
    f = FakePremiere(make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], audio=[[("A", 0, 5)]], **tl))
    f.on("nimbusSequencesList", {"sequences": seqs if seqs is not None else [dict(s) for s in SEQS], "activeID": "id0"})
    return f


def say(f, text, approved=False):
    got = match(text)
    assert got, f"no command for {text!r}"
    return run_command(got[0], got[1], ctx=f.context(text=text, approved=approved))


class Pure(unittest.TestCase):
    def test_parse_ratio(self):
        self.assertEqual((S.parse_ratio("9:16").width, S.parse_ratio("9:16").height), (1080, 1920))
        self.assertEqual(S.parse_ratio("9 by 16").key, "9x16")
        self.assertEqual(S.parse_ratio("vertical").key, "9x16")
        self.assertEqual(S.parse_ratio("tiktok").key, "9x16")
        self.assertEqual((S.parse_ratio("square").width, S.parse_ratio("square").height), (1080, 1080))
        self.assertEqual(S.parse_ratio("4:5").height, 1350)
        self.assertEqual(S.parse_ratio("18:32").key, "9x16")
        r = S.parse_ratio("21:9")
        self.assertEqual((r.width, r.height), (2520, 1080))
        self.assertEqual(S.parse_ratio("2:3").width, 1080)
        with self.assertRaises(SkillError):
            S.parse_ratio("banana")
        with self.assertRaises(SkillError):
            S.parse_ratio("0:5")

    def test_aspect_label(self):
        self.assertEqual(S.aspect_label(1920, 1080), "16:9")
        self.assertEqual(S.aspect_label(3840, 2160), "16:9")
        self.assertEqual(S.aspect_label(1080, 1920), "9:16")
        self.assertEqual(S.aspect_label(1080, 1350), "4:5")
        self.assertEqual(S.aspect_label(0, 0), "?")

    def test_name_matching(self):
        self.assertEqual(S.resolve_sequence("interview main", SEQS)["id"], "id1")
        self.assertEqual(S.resolve_sequence("interview main v2", SEQS)["id"], "id3")
        self.assertEqual(S.resolve_sequence("b roll", SEQS)["id"], "id2")
        self.assertEqual(S.resolve_sequence("sequence one", SEQS)["id"], "id0")
        self.assertEqual(S.resolve_sequence("sequence 1", SEQS)["id"], "id0")
        self.assertEqual(S.resolve_sequence("interveiw main", SEQS)["id"], "id1")     # misheard spelling
        with self.assertRaises(SkillError) as e:
            S.resolve_sequence("interview", SEQS)                                       # two start with it
        self.assertIn("more than one", str(e.exception))
        with self.assertRaises(SkillError) as e:
            S.resolve_sequence("podcast", SEQS)
        self.assertIn("no sequence called", str(e.exception))

    def test_unique_name(self):
        self.assertEqual(S.unique_name("A copy", ["B"]), "A copy")
        self.assertEqual(S.unique_name("A copy", ["a copy"]), "A copy 2")
        self.assertEqual(S.unique_name("A copy", ["A copy", "A copy 2"]), "A copy 3")

    def test_fill_scale(self):
        # 1920x1080 into 1080x1920: height is the limit, so 177.78 %
        self.assertAlmostEqual(S.fill_scale(1920, 1080, 1080, 1920), 177.78, places=2)
        self.assertAlmostEqual(S.fill_scale(1920, 1080, 1080, 1920, "fit"), 56.25, places=2)
        self.assertAlmostEqual(S.fill_scale(3840, 2160, 1080, 1080), 50.0, places=2)
        self.assertAlmostEqual(S.fill_scale(1440, 1080, 1920, 1080, "fill", par=1.3333), 100.0, places=1)
        with self.assertRaises(ValueError):
            S.fill_scale(0, 0, 1080, 1920)

    def test_plan_scales_skips_unknown(self):
        clips = [{"track": 0, "index": 0, "name": "a", "width": 1920, "height": 1080},
                 {"track": 0, "index": 1, "name": "title", "width": 0, "height": 0},
                 {"track": 1, "index": 0, "name": "c", "width": 1080, "height": 1920}]
        entries, skipped = S.plan_scales(clips, 1080, 1920)
        self.assertEqual([(e["track"], e["index"]) for e in entries], [(0, 0), (1, 0)])
        self.assertEqual(entries[1]["scale"], 100.0)
        self.assertEqual(skipped, ["title"])

    def test_plan_render(self):
        tl = {"seconds": 100.0, "inPoint": 0.0, "outPoint": 100.0}
        self.assertEqual(S.plan_render(tl)[:3], (0.0, 100.0, True))
        tl2 = {"seconds": 100.0, "inPoint": 10.0, "outPoint": 40.0}
        self.assertEqual(S.plan_render(tl2)[:3], (10.0, 40.0, False))
        self.assertEqual(S.plan_render(tl2, "all")[:3], (0.0, 100.0, True))
        self.assertEqual(S.plan_render(tl2, "range", 5, 500)[:2], (5.0, 100.0))
        self.assertEqual(S.plan_render(tl2, "selection", selected=[{"start": 2, "end": 9}, {"start": 7, "end": 12}])[:2], (2, 12))
        with self.assertRaises(SkillError):
            S.plan_render(tl2, "selection", selected=[])
        with self.assertRaises(SkillError):
            S.plan_render(tl2, "range")
        with self.assertRaises(SkillError):
            S.plan_render({"seconds": 0})

    def test_describe(self):
        text = S.describe_sequence({"name": "Main", "width": 1920, "height": 1080, "fps": 29.97, "videoTracks": 3, "audioTracks": 2,
                                    "videoClips": 10, "audioClips": 8, "seconds": 754, "markers": 1, "pixelAspect": 1,
                                    "fieldType": 0, "audioSampleRate": 48000, "inPoint": 10, "outPoint": 80, "maxRenderQuality": False})
        for bit in ("1920x1080 (16:9)", "29.97 fps", "square pixels", "progressive", "48 kHz", "12:34 long", "1 marker.", "In 0:10, out 1:20"):
            self.assertIn(bit, text)

    def test_fmt_time(self):
        self.assertEqual(S.fmt_time(12.4), "0:12")
        self.assertEqual(S.fmt_time(3700), "1:01:40")


class Commands(unittest.TestCase):
    def test_examples_route_here(self):
        mine = [c for c in editing.COMMANDS if c.module.endswith("sequences")]
        self.assertGreaterEqual(len(mine), 12)
        for c in mine:
            self.assertGreaterEqual(len(c.examples), 2, c.name)
            for ex in c.examples:
                got = match(ex)
                self.assertTrue(got and got[0] is c, f"{ex!r} -> {got[0].name if got else None}, wanted {c.name}")

    def test_slots(self):
        self.assertEqual(match("rename sequence interview main to final")[1], {"old": "interview main", "name": "final"})
        self.assertEqual(match("rename this sequence to final cut")[1], {"name": "final cut"})
        self.assertEqual(match("rename sequence to final cut")[1], {"name": "final cut"})
        self.assertEqual(match("switch to sequence b roll")[1], {"name": "b roll"})
        self.assertEqual(match("go to the next sequence")[0].name, "sequences_step")
        self.assertEqual(match("show sequence settings")[0].name, "sequences_info")
        self.assertEqual(match("make a 9 by 16 copy of this sequence")[1], {"ratio": "9 by 16"})

    def test_list_and_info(self):
        f = fake()
        msg = say(f, "list my sequences")
        self.assertIn("4 sequences", msg)
        self.assertIn("Sequence 01 (open)", msg)
        f.on("nimbusSequencesInfo", {"name": "Sequence 01", "width": 1920, "height": 1080, "fps": 29.97, "videoTracks": 3, "audioTracks": 2,
                                     "videoClips": 4, "audioClips": 4, "seconds": 60, "markers": 0})
        self.assertIn("1920x1080 (16:9)", say(f, "sequence settings"))
        self.assertEqual(f.called("nimbusSequencesInfo")[0]["sequenceID"], "id0")

    def test_switch(self):
        f = fake()
        f.on("nimbusSequencesOpen", lambda a: {"id": a["sequenceID"], "name": "B-Roll Pass", "verified": True})
        self.assertEqual(say(f, "switch to sequence b roll"), "Opened B-Roll Pass.")
        self.assertEqual(f.called("nimbusSequencesOpen")[0]["sequenceID"], "id2")
        self.assertEqual(len(f.calls), 2)                                    # list + open
        self.assertIn("already open", say(f, "open sequence 01"))
        f.on("nimbusSequencesOpen", {"id": "id1", "name": "Interview Main", "verified": False})
        with self.assertRaises(SkillError):
            say(f, "open sequence interview main")
        with self.assertRaises(SkillError) as e:
            say(f, "switch to sequence interview")
        self.assertIn("more than one", str(e.exception))

    def test_next_previous_wraps(self):
        f = fake()
        f.on("nimbusSequencesOpen", lambda a: {"id": a["sequenceID"], "name": "x", "verified": True})
        say(f, "next sequence")
        self.assertEqual(f.called("nimbusSequencesOpen")[-1]["sequenceID"], "id1")
        say(f, "previous sequence")
        self.assertEqual(f.called("nimbusSequencesOpen")[-1]["sequenceID"], "id3")        # wraps round from the first

    def test_rename_keeps_case_and_counts_undo(self):
        f = fake()
        f.on("nimbusSequencesRename", lambda a: {"id": "id0", "oldName": "Sequence 01", "newName": a["newName"], "verified": True})
        before = len(HISTORY.items)
        msg = say(f, "Rename this sequence to Final Cut")
        self.assertEqual(f.called("nimbusSequencesRename")[0]["newName"], "Final Cut")
        self.assertEqual(msg, "Renamed Sequence 01 to Final Cut.")
        self.assertEqual(len(HISTORY.items), before + 1)
        self.assertEqual(HISTORY.items[-1][1], 1)

    def test_rename_other_sequence_and_failure(self):
        f = fake()
        f.on("nimbusSequencesRename", lambda a: {"id": a["sequenceID"], "oldName": "x", "newName": "Interview Main", "verified": False})
        with self.assertRaises(SkillError):
            say(f, "rename sequence b roll to Interview Main")
        self.assertEqual(f.called("nimbusSequencesRename")[0]["sequenceID"], "id2")

    def test_duplicate_unique_and_backup(self):
        f = fake()
        f.on("nimbusSequencesDuplicate", lambda a: {"id": "new", "name": a["newName"], "verified": True, "problems": []})
        self.assertIn("Sequence 01 copy", say(f, "duplicate this sequence"))
        self.assertIs(f.called("nimbusSequencesDuplicate")[0]["activate"], False)
        say(f, "back up this sequence")
        self.assertEqual(f.called("nimbusSequencesDuplicate")[1]["newName"], "Sequence 01 backup")
        say(f, "duplicate the sequence as Rough Cut v2")
        self.assertEqual(f.called("nimbusSequencesDuplicate")[2]["newName"], "Rough Cut v2")
        f2 = fake(seqs=[seq(0, "Sequence 01", True), seq(1, "Sequence 01 copy")])
        f2.on("nimbusSequencesDuplicate", lambda a: {"id": "new", "name": a["newName"], "verified": True, "problems": []})
        say(f2, "duplicate this sequence")
        self.assertEqual(f2.called("nimbusSequencesDuplicate")[0]["newName"], "Sequence 01 copy 2")

    def test_duplicate_unverified_is_an_error(self):
        f = fake()
        f.on("nimbusSequencesDuplicate", {"id": "n", "name": "x", "verified": False, "problems": ["name not applied"]})
        with self.assertRaises(SkillError) as e:
            say(f, "duplicate this sequence")
        self.assertIn("name not applied", str(e.exception))

    def test_new_from_clip(self):
        tl = make_timeline(video=[[("Interview A", 0, 5)]], selected=("Interview A",))
        f = FakePremiere(tl)
        f.on("nimbusSequencesFromClips", lambda a: {"id": "n", "name": a["name"], "width": 3840, "height": 2160, "fps": 25.0,
                                                    "items": 1, "from": "timeline", "verified": True, "problems": []})
        msg = say(f, "new sequence from this clip")
        self.assertEqual(f.called("nimbusSequencesFromClips")[0]["name"], "Interview A")
        self.assertIn("3840x2160", msg)
        self.assertIn("1 clip in the timeline", msg)
        say(f, "make a sequence from the selected clips called Rough Cut")
        self.assertEqual(f.called("nimbusSequencesFromClips")[1]["name"], "Rough Cut")

    def test_new_from_clip_without_open_sequence_uses_default_name(self):
        f = FakePremiere()

        def no_seq(a):
            import premiere
            raise premiere.PremiereError("No active sequence")
        f.on("nimbusTimeline", no_seq)
        f.on("nimbusSequencesFromClips", lambda a: {"id": "n", "name": a["name"], "width": 1920, "height": 1080, "fps": 24.0,
                                                    "items": 2, "from": "project", "verified": True, "problems": []})
        say(f, "new sequence from the selection")
        self.assertEqual(f.called("nimbusSequencesFromClips")[0]["name"], "New Sequence")

    def test_new_blank_uses_open_sequence_settings(self):
        f = fake()
        f.on("createSequence", lambda a: {"name": a["name"], "sequenceID": "n", "width": a["width"], "height": a["height"], "fps": a["fps"], "verified": True})
        msg = say(f, "create a vertical sequence called Reel One")
        a = f.called("createSequence")[0]
        self.assertEqual((a["name"], a["width"], a["height"]), ("Reel One", 1080, 1920))
        self.assertEqual(a["fps"], 30.0)
        self.assertIn("Reel One", msg)

    def test_nest_replace_flow(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], audio=[[("A", 0, 5)]], selected=("A",))
        f = FakePremiere(tl)
        f.on("nimbusSequencesNest", {"subId": "s", "subName": "Nested Sequence 01", "selected": 2, "subClips": 2, "replaced": True,
                                     "verified": True, "problems": [], "placedTrack": 0, "placedStart": 0.0, "placedEnd": 5.0, "expectedEnd": 5.0})
        before = len(HISTORY.items)
        msg = say(f, "nest the selected clips as Intro")
        self.assertEqual(f.called("nimbusSequencesNest")[0], {"name": "Intro", "replace": True})
        self.assertIn("Nested 2 clips into Nested Sequence 01 on V1 at 0:00", msg)
        self.assertEqual(HISTORY.items[-1][1], 4)                           # 2 clips + sub-sequence + placement
        self.assertEqual(len(HISTORY.items), before + 1)

    def test_nest_needs_selection_and_approval(self):
        f = FakePremiere(make_timeline(video=[[("A", 0, 5)]]))
        with self.assertRaises(SkillError):
            say(f, "nest this")
        many = [(f"c{i}", i, i + 1) for i in range(8)]
        f = FakePremiere(make_timeline(video=[many], selected=tuple(c[0] for c in many)))
        with self.assertRaises(NeedsApproval) as e:
            say(f, "nest this")
        self.assertIn("8 selected clips", e.exception.summary)
        self.assertFalse(f.called("nimbusSequencesNest"))
        f.on("nimbusSequencesNest", {"subId": "s", "subName": "N", "selected": 8, "subClips": 8, "replaced": True, "verified": True,
                                     "problems": [], "placedTrack": 0, "placedStart": 0.0, "placedEnd": 8.0, "expectedEnd": 8.0})
        self.assertIn("Nested 8 clips", say(f, "nest this", approved=True))

    def test_nest_refuses_to_remove_when_sub_sequence_is_wrong(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], selected=("A", "B"))
        f = FakePremiere(tl)
        f.on("nimbusSequencesNest", {"subId": "s", "subName": "Wrong", "selected": 2, "subClips": 7, "replaced": False,
                                     "verified": False, "problems": ["sub-sequence holds 7 clips, expected 2"]})
        msg = say(f, "nest the selection")
        self.assertIn("left the timeline alone", msg)

    def test_nest_place_failure_is_an_error(self):
        tl = make_timeline(video=[[("A", 0, 5)]], selected=("A",))
        f = FakePremiere(tl)
        f.on("nimbusSequencesNest", {"subId": "s", "subName": "N", "selected": 1, "subClips": 1, "replaced": False, "verified": False,
                                     "problems": ["could not place the nest: boom"]})
        with self.assertRaises(SkillError) as e:
            say(f, "nest this")
        self.assertIn("undo", str(e.exception))

    def test_aspect_auto_reframe(self):
        f = fake()
        f.on("autoReframeSequence", lambda a: {"sequenceName": a["newName"], "sequenceID": "r1", "frameSizeHorizontal": 1215,
                                               "frameSizeVertical": 2160, "verified": True})
        msg = say(f, "make a vertical copy")
        a = f.called("autoReframeSequence")[0]
        self.assertEqual((a["numerator"], a["denominator"], a["sourceSequenceID"]), (9, 16, "seq-1"))
        self.assertEqual(a["newName"], "Sequence 01 - 9x16")
        self.assertIn("Auto Reframe", msg)
        self.assertFalse(f.called("nimbusSequencesDuplicate"))

    def test_aspect_falls_back_to_scale(self):
        f = fake()

        def unsupported(a):
            import premiere
            raise premiere.PremiereError("autoReframeSequence is not supported in this Premiere Pro version")
        f.on("autoReframeSequence", unsupported)
        f.on("nimbusSequencesDuplicate", lambda a: {"id": "d1", "name": a["newName"], "width": a["width"], "height": a["height"], "verified": True, "problems": []})
        f.on("nimbusSequencesClipSizes", {"clips": [
            {"track": 0, "index": 0, "name": "A", "width": 1920, "height": 1080, "par": 1, "mediaPath": ""},
            {"track": 0, "index": 1, "name": "Title", "width": 0, "height": 0, "par": 1, "mediaPath": ""}]})
        f.on("nimbusSequencesApplyScale", lambda a: {"done": len(json.loads(a["entriesJson"])), "total": 1, "failed": [], "verified": True})
        msg = say(f, "make a 9:16 version of this sequence")
        d = f.called("nimbusSequencesDuplicate")[0]
        self.assertEqual((d["width"], d["height"], d["activate"]), (1080, 1920, True))
        entries = json.loads(f.called("nimbusSequencesApplyScale")[0]["entriesJson"])
        self.assertEqual(entries, [{"track": 0, "index": 0, "scale": 177.78}])
        self.assertIn("Auto Reframe was not available", msg)
        self.assertIn("1 clip scaled to fill", msg)
        self.assertIn("Could not read the picture size of 1 clip (Title)", msg)

    def test_aspect_scale_mode_square_fit(self):
        f = fake()
        f.on("nimbusSequencesDuplicate", lambda a: {"id": "d1", "name": a["newName"], "width": 1080, "height": 1080, "verified": True, "problems": []})
        f.on("nimbusSequencesClipSizes", {"clips": [{"track": 0, "index": 0, "name": "A", "width": 1920, "height": 1080, "par": 1, "mediaPath": ""}]})
        f.on("nimbusSequencesApplyScale", {"done": 1, "total": 1, "failed": [], "verified": True})
        out = run_tool("sequences_aspect_copy", {"ratio": "square", "mode": "scale", "fit": "fit"}, ctx=f.context())
        self.assertFalse(f.called("autoReframeSequence"))
        self.assertEqual(json.loads(f.called("nimbusSequencesApplyScale")[0]["entriesJson"])[0]["scale"], 56.25)
        self.assertIn("black bars", out["message"])

    def test_aspect_guards(self):
        f = fake()
        with self.assertRaises(SkillError) as e:
            run_tool("sequences_aspect_copy", {"ratio": "16:9"}, ctx=f.context())
        self.assertIn("already 16:9", str(e.exception))
        with self.assertRaises(SkillError):
            run_tool("sequences_aspect_copy", {"ratio": "9:16", "mode": "magic"}, ctx=f.context())
        empty = FakePremiere(make_timeline())
        with self.assertRaises(SkillError):
            run_tool("sequences_aspect_copy", {"ratio": "9:16"}, ctx=empty.context())

    def test_aspect_scale_failure_is_reported(self):
        f = fake()
        f.on("nimbusSequencesDuplicate", lambda a: {"id": "d1", "name": a["newName"], "width": 1080, "height": 1920, "verified": True, "problems": []})
        f.on("nimbusSequencesClipSizes", {"clips": [{"track": 0, "index": 0, "name": "A", "width": 1920, "height": 1080, "par": 1, "mediaPath": ""}]})
        f.on("nimbusSequencesApplyScale", {"done": 0, "total": 1, "failed": ["0:0 Scale property not found"], "verified": False})
        out = run_tool("sequences_aspect_copy", {"ratio": "9:16", "mode": "scale"}, ctx=f.context())
        self.assertFalse(out["verified"])
        self.assertIn("would not scale 1 clip", out["message"])

    def test_render_range_and_whole(self):
        f = fake(playhead=0.0)
        f.timeline["inPoint"], f.timeline["outPoint"] = 2.0, 6.0
        f.on("nimbusSequencesRender", {"from": 2.0, "to": 6.0, "seconds": 4.0, "restoredInOut": True})
        msg = say(f, "render previews")
        self.assertEqual(f.called("nimbusSequencesRender")[0], {"inSeconds": 2.0, "outSeconds": 6.0, "whole": False})
        self.assertIn("in to out range", msg)
        say(f, "render the whole timeline")
        self.assertTrue(f.called("nimbusSequencesRender")[1]["whole"])
        f.on("nimbusSequencesRender", {"from": 0, "to": 9, "seconds": 9, "restoredInOut": False})
        self.assertIn("check them", say(f, "render everything"))

    def test_tools_registered(self):
        names = {t.name for t in editing.TOOLS.values() if t.module.endswith("sequences")}
        self.assertEqual(names, {"sequences_list", "sequences_info", "sequences_switch", "sequences_rename", "sequences_duplicate",
                                 "sequences_new_from_clips", "sequences_new", "sequences_nest", "sequences_aspect_copy",
                                 "sequences_render_previews"})
        hits = [h["name"] for h in editing.find_tools("make a vertical tiktok version of my sequence")]
        self.assertIn("sequences_aspect_copy", hits)

    def test_tool_switch_needs_target(self):
        with self.assertRaises(SkillError):
            run_tool("sequences_switch", {}, ctx=fake().context())


if __name__ == "__main__":
    unittest.main()
