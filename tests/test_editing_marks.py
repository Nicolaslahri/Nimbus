import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import marks  # noqa: E402
from editing.core import SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def rig(playhead=10.0, selected=(), video=None, audio=None, in_=None, out=None, locked=False, fps=30.0):
    video = video if video is not None else [[("A", 0, 5), ("B", 5, 12), ("C", 12, 20)]]
    audio = audio if audio is not None else [[("A", 0, 5), ("B", 5, 12), ("C", 12, 20)]]
    tl = make_timeline(video=video, audio=audio, playhead=playhead, selected=selected, fps=fps)
    if in_ is not None:
        tl["inPoint"] = in_
    if out is not None:
        tl["outPoint"] = out
    if locked:
        tl["tracks"]["video"][0]["locked"] = True
    fake = FakePremiere(timeline=tl)
    st = {"selected_called": None}

    def setpts(a):
        if "inSeconds" in a:
            tl["inPoint"] = a["inSeconds"]
        if "outSeconds" in a:
            tl["outPoint"] = a["outSeconds"]
        return {"before": {}, "after": {"inPoint": tl["inPoint"], "outPoint": tl["outPoint"], "end": tl["seconds"]}, "verified": True}

    def clear(a):
        w = a["which"]
        if w in ("in", "both"):
            tl["inPoint"] = 0.0
        if w in ("out", "both"):
            tl["outPoint"] = tl["seconds"]
        return {"verified": True, "after": {}}

    def select(a):
        hits, locked_n = marks.clips_in_range(tl, a["startSeconds"], a["endSeconds"], a["kind"], a["strict"])
        st["selected_called"] = a
        return {"selected": len(hits), "wanted": len(hits), "skippedLocked": locked_n, "verified": True}

    fake.on("nimbusMarksSet", setpts).on("nimbusMarksClear", clear).on("nimbusMarksSelect", select)
    fake.on("nimbusMarksRender", {"inPoint": tl["inPoint"], "outPoint": tl["outPoint"], "started": True, "method": "renderWorkArea"})
    return fake, tl, st


def say(text, fake):
    got = match(text)
    assert got, f"no command for {text!r}"
    return run_command(got[0], got[1], ctx=fake.context(text=text))


class Pure(unittest.TestCase):
    def test_parse_time(self):
        self.assertEqual(marks.parse_time("1:30"), 90)
        self.assertEqual(marks.parse_time("1:02:03"), 3723)
        self.assertEqual(marks.parse_time("twelve seconds"), 12)
        self.assertEqual(marks.parse_time("2 minutes"), 120)
        self.assertEqual(marks.parse_time("half a minute".replace("a ", "")), 30)
        self.assertEqual(marks.parse_time(2.5), 2.5)
        self.assertIsNone(marks.parse_time("soon"))

    def test_parse_range_borrows_unit(self):
        self.assertEqual(marks.parse_range("1", "2 minutes"), (60, 120))
        self.assertEqual(marks.parse_range("5", "10 seconds"), (5, 10))
        self.assertEqual(marks.parse_range("1:00", "1:30"), (60, 90))

    def test_format(self):
        self.assertEqual(marks.fmt_time(5, 30), "0:05")
        self.assertEqual(marks.fmt_time(65.5, 30), "1:05+15f")
        self.assertEqual(marks.fmt_time(3723, 30), "1:02:03")
        self.assertEqual(marks.fmt_dur(28), "28 s")
        self.assertEqual(marks.fmt_dur(1.5), "1.5 s")
        self.assertEqual(marks.fmt_dur(65), "1 min 5 s")

    def test_plan_in_resets_earlier_out(self):
        a, b, note = marks.plan_in(15, 0, 12, 20, 30)
        self.assertEqual((a, b), (15, 20))
        self.assertTrue(note)
        a, b, note = marks.plan_in(5, 0, 12, 20, 30)
        self.assertEqual((a, b, note), (5, None, ""))
        with self.assertRaises(SkillError):
            marks.plan_in(20, 0, 20, 20, 30)

    def test_plan_out_resets_later_in(self):
        a, b, note = marks.plan_out(3, 8, 20, 20, 30)
        self.assertEqual((a, b), (0.0, 3))
        self.assertTrue(note)
        with self.assertRaises(SkillError):
            marks.plan_out(0, 0, 20, 20, 30)

    def test_clamp_and_bounds(self):
        self.assertEqual(marks.clamp_range(-2, 99, 20, 30), (0.0, 20))
        with self.assertRaises(SkillError):
            marks.clamp_range(10, 10, 20, 30)
        self.assertEqual(marks.bounds_of([{"start": 5, "end": 8}, {"start": 3, "end": 6}], 1), (2, 9))

    def test_is_unset(self):
        self.assertTrue(marks.is_unset(0, 20, 20, 1 / 30))
        self.assertFalse(marks.is_unset(1, 20, 20, 1 / 30))

    def test_clips_in_range_skips_locked_and_touching(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 12)]], audio=[[("A", 0, 5)]])
        hits, _ = marks.clips_in_range(tl, 5, 20)
        self.assertEqual([c["name"] for c in hits], ["B"])  # A ends exactly at 5: not in range
        hits, _ = marks.clips_in_range(tl, 3, 20, "video")
        self.assertEqual([c["name"] for c in hits], ["A", "B"])
        hits, _ = marks.clips_in_range(tl, 3, 20, "video", strict=True)
        self.assertEqual([c["name"] for c in hits], ["B"])
        tl["tracks"]["video"][0]["locked"] = True
        hits, locked = marks.clips_in_range(tl, 3, 20, "video")
        self.assertEqual((hits, locked), ([], 2))


class Commands(unittest.TestCase):
    def test_mark_in_at_playhead(self):
        fake, tl, _ = rig(playhead=4.0)
        msg = say("mark in", fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 4.0}])
        self.assertIn("In point set at 0:04", msg)
        self.assertEqual(tl["inPoint"], 4.0)
        self.assertEqual(len(fake.calls), 2)  # timeline read + one change

    def test_mark_in_at_time_and_past_out_moves_out(self):
        fake, tl, _ = rig(playhead=0, in_=2, out=8)
        msg = say("mark in at 1:00".replace("1:00", "0:15"), fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 15.0, "outSeconds": 20.0}])
        self.assertIn("moved the out to the end", msg)
        self.assertIn("Before: 0:02 to 0:08", msg)

    def test_mark_out_before_in_moves_in(self):
        fake, tl, _ = rig(playhead=3, in_=8, out=20)
        say("set out point here", fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 0.0, "outSeconds": 3.0}])

    def test_mark_in_at_end_is_refused(self):
        fake, _, _ = rig(playhead=20)
        with self.assertRaises(SkillError):
            say("mark in", fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [])

    def test_mark_clip_uses_clip_under_playhead(self):
        fake, tl, _ = rig(playhead=8)
        msg = say("mark clip", fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 5.0, "outSeconds": 12.0}])
        self.assertIn("around B", msg)

    def test_mark_selection_spans_selected_clips_on_all_tracks(self):
        fake, _, _ = rig(playhead=0, selected=("A", "C"))
        msg = say("mark the selection", fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 0.0, "outSeconds": 20.0}])
        self.assertIn("4 clips", msg)

    def test_mark_clip_with_padding_is_clamped(self):
        fake, _, _ = rig(playhead=8)
        say("mark the clip with 1 second of padding", fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 4.0, "outSeconds": 13.0}])
        fake, _, _ = rig(playhead=2)
        say("mark the clip with 3 seconds of padding", fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 0.0, "outSeconds": 8.0}])

    def test_mark_clip_needs_a_clip(self):
        fake, _, _ = rig(playhead=30, video=[[("A", 0, 5)]], audio=[])
        with self.assertRaises(SkillError):
            say("mark clip", fake)

    def test_mark_range(self):
        fake, _, _ = rig()
        say("mark from 5 to 10 seconds", fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 5.0, "outSeconds": 10.0}])
        fake, _, _ = rig()
        say("set in at 5 seconds and out at 9 seconds", fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 5.0, "outSeconds": 9.0}])

    def test_mark_to_end_and_from_start(self):
        fake, _, _ = rig(playhead=7)
        say("mark from the playhead to the end", fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 7.0, "outSeconds": 20.0}])
        fake, _, _ = rig(playhead=7)
        say("mark everything before the playhead", fake)
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 0.0, "outSeconds": 7.0}])

    def test_unverified_change_is_not_claimed(self):
        fake, _, _ = rig(playhead=4)
        fake.on("nimbusMarksSet", {"before": {}, "after": {"inPoint": 0, "outPoint": 20, "end": 20}, "verified": False})
        with self.assertRaises(SkillError) as cm:
            say("mark in", fake)
        self.assertIn("Premiere reads them", str(cm.exception))

    def test_clear_and_noop(self):
        fake, tl, _ = rig(in_=3, out=9)
        msg = say("clear in and out", fake)
        self.assertEqual(fake.called("nimbusMarksClear"), [{"which": "both"}])
        self.assertIn("Cleared the in and out points", msg)
        self.assertEqual((tl["inPoint"], tl["outPoint"]), (0.0, 20))
        fake, _, _ = rig()
        self.assertIn("no in or out points", say("clear in and out", fake))
        self.assertEqual(fake.called("nimbusMarksClear"), [])
        fake, _, _ = rig(in_=3, out=9)
        say("clear the out point", fake)
        self.assertEqual(fake.called("nimbusMarksClear"), [{"which": "out"}])
        fake, _, _ = rig(in_=3)
        self.assertIn("out point was not set", say("clear out", fake))

    def test_restore_swaps_back(self):
        marks._PREVIOUS.clear()
        fake, tl, _ = rig(playhead=0, in_=2, out=8)
        say("mark from 5 to 10 seconds", fake)
        self.assertEqual((tl["inPoint"], tl["outPoint"]), (5.0, 10.0))
        say("put the in and out points back", fake)
        self.assertEqual((tl["inPoint"], tl["outPoint"]), (2.0, 8.0))
        say("restore the previous in and out", fake)
        self.assertEqual((tl["inPoint"], tl["outPoint"]), (5.0, 10.0))

    def test_restore_to_unset_clears(self):
        marks._PREVIOUS.clear()
        fake, tl, _ = rig(playhead=0)
        say("mark from 5 to 10 seconds", fake)
        say("undo the last mark", fake)
        self.assertEqual(fake.called("nimbusMarksClear"), [{"which": "both"}])

    def test_restore_without_history(self):
        marks._PREVIOUS.clear()
        fake, _, _ = rig()
        with self.assertRaises(SkillError):
            say("put the in and out back", fake)

    def test_render(self):
        fake, _, _ = rig(in_=3, out=9)
        msg = say("render in to out", fake)
        self.assertEqual(fake.called("nimbusMarksRender"), [{}])
        self.assertIn("0:03 to 0:09 (6 s)", msg)
        self.assertEqual(fake.called("nimbusMarksSet"), [])
        fake, _, _ = rig()
        self.assertIn("whole sequence", say("render the work area", fake))

    def test_render_not_started_is_reported(self):
        fake, _, _ = rig()
        fake.on("nimbusMarksRender", {"started": False})
        with self.assertRaises(SkillError):
            say("render in to out", fake)

    def test_select_after_playhead(self):
        fake, _, st = rig(playhead=10)
        msg = say("select from the playhead to the end", fake)
        self.assertEqual(st["selected_called"], {"startSeconds": 10.0, "endSeconds": 20.0, "kind": "both", "add": False, "strict": False})
        self.assertIn("Selected 4 clips from 0:10 to the end", msg)

    def test_select_before_and_in_out(self):
        fake, _, st = rig(playhead=6)
        say("select everything before the playhead", fake)
        self.assertEqual((st["selected_called"]["startSeconds"], st["selected_called"]["endSeconds"]), (0.0, 6.0))
        fake, _, st = rig(in_=5, out=12)
        say("select everything between in and out", fake)
        self.assertEqual((st["selected_called"]["startSeconds"], st["selected_called"]["endSeconds"]), (5, 12))
        fake, _, _ = rig()
        with self.assertRaises(SkillError):
            say("select everything between in and out", fake)

    def test_select_nothing_does_not_call_premiere(self):
        fake, _, _ = rig(playhead=20)
        with self.assertRaises(SkillError):
            say("select everything after the playhead", fake)
        self.assertEqual(fake.called("nimbusMarksSelect"), [])

    def test_select_reports_locked_tracks(self):
        fake, _, _ = rig(playhead=10, locked=True)
        msg = say("select from the playhead to the end", fake)
        self.assertIn("2 clips on locked tracks", msg)

    def test_select_unverified_is_refused(self):
        fake, _, _ = rig(playhead=10)
        fake.on("nimbusMarksSelect", {"selected": 1, "wanted": 3, "skippedLocked": 0, "verified": False})
        with self.assertRaises(SkillError):
            say("select from the playhead to the end", fake)

    def test_status(self):
        fake, _, _ = rig(in_=3, out=9, playhead=4)
        msg = say("what are my in and out points", fake)
        self.assertIn("0:03 to 0:09 (6 s)", msg)
        fake, _, _ = rig()
        self.assertIn("not set", say("how long is in to out", fake))


class Tools(unittest.TestCase):
    def test_registered(self):
        for n in ("marks_set", "marks_around", "marks_clear", "marks_restore", "marks_select", "marks_render", "marks_info"):
            self.assertIn(n, editing.TOOLS)

    def test_marks_set_tool(self):
        fake, _, _ = rig(in_=None)
        run_tool("marks_set", {"in_seconds": "0:05", "out_seconds": 12}, ctx=fake.context())
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 5.0, "outSeconds": 12.0}])
        with self.assertRaises(SkillError):
            run_tool("marks_set", {}, ctx=fake.context())

    def test_marks_set_tool_single_end(self):
        fake, _, _ = rig(playhead=0)
        run_tool("marks_set", {"out_seconds": 12}, ctx=fake.context())
        self.assertEqual(fake.called("nimbusMarksSet"), [{"outSeconds": 12.0}])

    def test_marks_around_and_select_range(self):
        fake, _, st = rig(playhead=8)
        run_tool("marks_around", {"target": "clip", "padding_seconds": 1}, ctx=fake.context())
        self.assertEqual(fake.called("nimbusMarksSet"), [{"inSeconds": 4.0, "outSeconds": 13.0}])
        run_tool("marks_select", {"scope": "range", "start_seconds": 0, "end_seconds": 6, "kind": "video", "add": True}, ctx=fake.context())
        self.assertEqual(st["selected_called"]["kind"], "video")
        self.assertTrue(st["selected_called"]["add"])
        with self.assertRaises(SkillError):
            run_tool("marks_select", {"scope": "nope"}, ctx=fake.context())

    def test_marks_render_with_range_marks_first(self):
        fake, tl, _ = rig()
        msg = run_tool("marks_render", {"in_seconds": 2, "out_seconds": 6}, ctx=fake.context())
        self.assertEqual((tl["inPoint"], tl["outPoint"]), (2.0, 6.0))
        self.assertIn("Started rendering", msg)

    def test_find_tools(self):
        names = [h["name"] for h in editing.find_tools("mark in and out around the clip")]
        self.assertIn("marks_around", names)


if __name__ == "__main__":
    unittest.main()
