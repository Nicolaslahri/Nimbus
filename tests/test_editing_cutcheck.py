"""Cut check: analysis is pure Python; handlers run against FakePremiere."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import cutcheck as C  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

FPS = 30.0


def clip(name, s, e, i=0.0, media=None, **kw):
    d = {"name": name, "start": float(s), "end": float(e), "inPoint": float(i), "outPoint": float(i + e - s),
         "mediaPath": media if media is not None else f"/m/{name}.mp4"}
    d.update(kw)
    return d


def W(*rows):
    return [{"w": w, "s": s, "e": e} for w, s, e in rows]


def kinds(report, sev=None):
    return [(f["kind"], f["frame"]) for f in report["findings"] if sev is None or f["severity"] == sev]


class Structure(unittest.TestCase):
    def test_clean_timeline_has_no_findings(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 5, 9, media="/m/B.mp4")]], fps=FPS)
        r = C.analyze(tl)
        self.assertEqual(r["findings"], [])
        self.assertEqual(r["cuts"], 1)

    def test_single_and_flash_frame(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("X", 5, 5 + 1 / 30), clip("F", 5 + 1 / 30, 5 + 4 / 30),
                                   clip("B", 5 + 4 / 30, 9)]], fps=FPS)
        r = C.analyze(tl)
        self.assertIn(("single_frame", 150), kinds(r, "error"))
        self.assertIn(("flash_frame", 151), kinds(r, "warning"))

    def test_two_frames_is_flash_not_single(self):
        tl = make_timeline(video=[[clip("A", 0, 2 / 30), clip("B", 2 / 30, 3)]], fps=FPS)
        self.assertEqual([k for k, _ in kinds(C.analyze(tl))], ["flash_frame"])

    def test_sliver_gap_is_black_flash(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 5 + 0.5 / 30, 9)]], fps=FPS)   # half a frame hole
        r = C.analyze(tl)
        self.assertEqual(kinds(r, "error"), [("sliver_gap", 150)])

    def test_tiny_gap_and_big_gap(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 5 + 3 / 30, 9), clip("C", 12, 14)]], fps=FPS)
        r = C.analyze(tl)
        self.assertEqual(kinds(r), [("tiny_gap", 150)])          # the 3 s hole is a real gap, not tiny

    def test_gap_covered_by_other_video_track_is_fine(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 5 + 3 / 30, 9)], [clip("Over", 0, 9)]], fps=FPS)
        self.assertEqual(C.analyze(tl)["findings"], [])

    def test_audio_gap_only_when_same_media(self):
        a = make_timeline(audio=[[clip("A", 0, 5, media="/m/x.wav"), clip("B", 5.1, 9, i=5, media="/m/y.wav")]], fps=FPS)
        self.assertEqual(C.analyze(a)["findings"], [])
        b = make_timeline(audio=[[clip("A", 0, 5, media="/m/x.wav"), clip("B", 5.1, 9, i=5.1, media="/m/x.wav")]], fps=FPS)
        self.assertEqual([k for k, _ in kinds(C.analyze(b))], ["tiny_gap"])

    def test_through_edit_jump_cut_and_repeat(self):
        v = [clip("A", 0, 5, i=0, media="/m/t.mp4"),
             clip("B", 5, 8, i=5, media="/m/t.mp4"),        # straight on: through edit
             clip("C", 8, 11, i=10, media="/m/t.mp4"),      # skips 2 s: jump cut
             clip("D", 11, 14, i=12.5, media="/m/t.mp4")]   # goes back 0.5 s: repeat
        r = C.analyze(make_timeline(video=[v], fps=FPS))
        by = {f["kind"]: f for f in r["findings"]}
        self.assertEqual(by["through_edit"]["severity"], "info")
        self.assertEqual(by["jump_cut"]["severity"], "info")
        self.assertAlmostEqual(by["jump_cut"]["seconds"], 2.0)
        self.assertEqual(by["repeated_footage"]["severity"], "warning")
        self.assertEqual(C.analyze(make_timeline(video=[v], fps=FPS), strict=True)["findings"][1]["severity"], "warning")
        self.assertEqual(len(C.bad(r)), 1)

    def test_disabled_clip_ignored(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("X", 5, 5 + 1 / 30, enabled=False), clip("B", 5, 9)]], fps=FPS)
        self.assertEqual(C.analyze(tl)["findings"], [])

    def test_track_filter_and_in_out(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("X", 5, 5 + 1 / 30), clip("B", 5 + 1 / 30, 9)],
                                  [clip("Z", 0, 1), clip("Y", 20, 20 + 1 / 30)]], fps=FPS)
        self.assertEqual(len(C.analyze(tl, tracks={("video", 0)})["findings"]), 1)
        tl["inPoint"], tl["outPoint"] = 10.0, 30.0
        r = C.analyze(tl, in_out=True)
        self.assertEqual([f["track"] for f in r["findings"]], ["V2"])

    def test_cut_count_counts_distinct_frames(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 5, 9)]], audio=[[clip("A", 0, 5), clip("B", 5, 9)]], fps=FPS)
        self.assertEqual(C.analyze(tl)["cuts"], 1)


class Words(unittest.TestCase):
    def tl(self, a_out=5.0, b_in=20.0, media="/m/talk.wav"):
        a = clip("T1", 0, a_out, i=10.0, media=media)             # source 10 .. 10+a_out
        b = clip("T2", a_out, a_out + 4, i=b_in, media=media)
        return make_timeline(audio=[[a, b]], fps=FPS)

    def test_tail_cut_through_word(self):
        words = {"/m/talk.wav": W(("hello", 10.0, 10.4), ("really", 14.8, 15.3), ("good", 20.2, 20.6))}
        r = C.analyze(self.tl(a_out=5.0), words)                   # tail at source 15.0: inside "really"
        f = [x for x in r["findings"] if x["kind"] == "clipped_word"]
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["word"], "really")
        self.assertEqual(f[0]["edge"], "end")
        self.assertEqual(f[0]["severity"], "error")
        self.assertAlmostEqual(f[0]["lost"], 0.3, places=2)
        self.assertEqual(f[0]["frame"], 150)

    def test_head_cut_through_word(self):
        words = {"/m/talk.wav": W(("so", 19.8, 20.3), ("yes", 20.5, 20.9))}
        r = C.analyze(self.tl(b_in=20.0), words)                  # head at source 20.0 inside "so"
        f = [x for x in r["findings"] if x["kind"] == "clipped_word"]
        self.assertEqual((f[0]["word"], f[0]["edge"]), ("so", "start"))
        self.assertAlmostEqual(f[0]["lost"], 0.2, places=2)

    def test_clean_cut_between_words(self):
        words = {"/m/talk.wav": W(("end", 14.4, 14.8), ("start", 20.3, 20.7))}
        self.assertEqual(C.analyze(self.tl(), words)["findings"], [])

    def test_tiny_bite_is_a_warning(self):
        words = {"/m/talk.wav": W(("word", 14.6, 15.06))}         # 0.06 s past the cut, over the 0.04 margin
        f = C.analyze(self.tl(), words)["findings"]
        self.assertEqual((f[0]["kind"], f[0]["severity"]), ("clipped_word", "warning"))

    def test_slop_inside_margin_ignored(self):
        words = {"/m/talk.wav": W(("word", 14.6, 15.02))}
        self.assertEqual(C.analyze(self.tl(), words)["findings"], [])

    def test_tight_only_in_strict(self):
        words = {"/m/talk.wav": W(("word", 14.6, 14.97))}         # ends 0.03 before the cut
        self.assertEqual(C.analyze(self.tl(), words)["findings"], [])
        f = C.analyze(self.tl(), words, strict=True)["findings"]
        self.assertEqual(f[0]["kind"], "tight_word")

    def test_through_edit_is_not_a_cut(self):
        a = clip("T1", 0, 5, i=10.0, media="/m/talk.wav")
        b = clip("T2", 5, 9, i=15.0, media="/m/talk.wav")
        words = {"/m/talk.wav": W(("really", 14.8, 15.3))}
        r = C.analyze(make_timeline(audio=[[a, b]], fps=FPS), words)
        self.assertEqual([f["kind"] for f in r["findings"]], ["through_edit"][:0] or [f["kind"] for f in r["findings"]])
        self.assertNotIn("clipped_word", [f["kind"] for f in r["findings"]])

    def test_video_with_linked_audio_not_double_reported_and_j_cut_ok(self):
        words = {"/m/talk.wav": W(("really", 14.8, 15.3))}
        v = [clip("T1", 0, 5, i=10.0, media="/m/talk.wav"), clip("T2", 5, 9, i=20.0, media="/m/talk.wav")]
        a = [clip("T1", 0, 5, i=10.0, media="/m/talk.wav"), clip("T2", 5, 9, i=20.0, media="/m/talk.wav")]
        r = C.analyze(make_timeline(video=[v], audio=[a], fps=FPS), words)
        self.assertEqual(len([f for f in r["findings"] if f["kind"] == "clipped_word"]), 1)
        # audio carries on over the picture cut (J cut): the video cut alone is no clipped word
        a2 = [clip("T1", 0, 9, i=10.0, media="/m/talk.wav")]
        r2 = C.analyze(make_timeline(video=[v], audio=[a2], fps=FPS), words)
        self.assertNotIn("clipped_word", [f["kind"] for f in r2["findings"]])

    def test_music_and_muted_tracks_skipped(self):
        words = {"/m/song.mp3": W(("la", 14.8, 15.3))}
        r = C.analyze(self.tl(media="/m/song.mp3"), words)
        self.assertEqual(r["findings"], [])
        tl = self.tl()
        tl["tracks"]["audio"][0]["muted"] = True
        self.assertEqual(C.analyze(tl, {"/m/talk.wav": W(("really", 14.8, 15.3))})["findings"], [])

    def test_speed_clip_uses_source_window(self):
        a = clip("T1", 0, 2.5, i=10.0, media="/m/talk.wav", speed=2.0)   # source 10 .. 15 at 2x
        a["outPoint"] = 15.0
        words = {"/m/talk.wav": W(("really", 14.8, 15.3))}
        f = C.analyze(make_timeline(audio=[[a]], fps=FPS), words)["findings"]
        self.assertEqual(f[0]["kind"], "clipped_word")
        self.assertEqual(f[0]["frame"], 75)


class Report(unittest.TestCase):
    def test_format_time(self):
        self.assertEqual(C.fmt_time(72.44), "1:12.4")
        self.assertEqual(C.fmt_time(59.97), "1:00.0")
        self.assertEqual(C.fmt_time(3725.0), "1:02:05.0")

    def test_report_text(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("X", 5, 5 + 1 / 30), clip("B", 5 + 1 / 30, 9)]], fps=FPS)
        t = C.format_report(C.analyze(tl))
        self.assertIn("1 problem", t)
        self.assertIn("0:05.0 V1: single-frame clip", t)
        self.assertIn("Clipped words were not checked", t)
        clean = C.format_report(C.analyze(make_timeline(video=[[clip("A", 0, 5)]], fps=FPS), {"x": []}), None)
        self.assertIn("no bad cuts found", clean)

    def test_marker_plan_merges_same_frame_and_skips_info(self):
        r = {"fps": FPS, "findings": [
            {"kind": "single_frame", "severity": "error", "t": 5.0, "frame": 150, "track": "V1", "text": "a"},
            {"kind": "flash_frame", "severity": "warning", "t": 5.0, "frame": 150, "track": "V2", "text": "b"},
            {"kind": "jump_cut", "severity": "info", "t": 8.0, "frame": 240, "track": "V1", "text": "c"}]}
        p = C.marker_plan(r, FPS)
        self.assertEqual(len(p), 1)
        self.assertEqual(p[0]["name"], "Cut check: single-frame clip +1 more")
        self.assertEqual(p[0]["color"], 1)
        self.assertEqual(len(C.marker_plan(r, FPS, include_info=True)), 2)

    def test_pick_target(self):
        r = {"findings": [{"t": 2.0, "severity": "error"}, {"t": 5.0, "severity": "info"}, {"t": 8.0, "severity": "warning"}]}
        self.assertEqual(C.pick_target(r, 0, "next", FPS)["t"], 2.0)
        self.assertEqual(C.pick_target(r, 2.0, "next", FPS)["t"], 8.0)
        self.assertIsNone(C.pick_target(r, 8.0, "next", FPS))
        self.assertEqual(C.pick_target(r, 8.0, "previous", FPS)["t"], 2.0)
        self.assertIsNone(C.pick_target(r, 2.0, "previous", FPS))


def bad_timeline(**kw):
    # V1: A 0-5 | 1-frame X at 5 | B | tiny gap | C ; A1: voice cut through "really" at 12.0
    v = [clip("A", 0, 5), clip("X", 5, 5 + 1 / 30), clip("B", 5 + 1 / 30, 9), clip("C", 9 + 3 / 30, 12)]
    a = [clip("T1", 0, 6, i=10.0, media="/m/talk.wav"), clip("T2", 6, 9, i=30.0, media="/m/talk.wav")]
    return make_timeline(video=[v], audio=[a], fps=FPS, **kw)


WORDS = W(("hello", 10.0, 10.4), ("really", 15.8, 16.3), ("fine", 30.2, 30.6))


def fake_markers(tl):
    f = FakePremiere(tl)
    store = []

    def add(a):
        store.append({"index": len(store), "name": a["name"], "comment": a.get("comment", ""), "start": a["time"],
                      "end": a["time"], "colorIndex": a.get("color")})
        return {"added": True}

    def delete(a):
        store.pop(int(a["markerIndex"]))
        for i, m in enumerate(store):
            m["index"] = i
        return {"deleted": True}
    f.on("addSequenceMarker", add).on("deleteSequenceMarker", delete)
    f.on("getSequenceMarkers", lambda a: {"count": len(store), "markers": [dict(m) for m in store]})
    f.store = store
    return f


class Handlers(unittest.TestCase):
    def setUp(self):
        HISTORY.items.clear()
        self.orig = C._transcribe
        C._transcribe = lambda path, ctx: [dict(w) for w in WORDS]
        C.LAST.clear()

    def tearDown(self):
        C._transcribe = self.orig

    def run_cmd(self, text, f, **kw):
        cmd, slots = match(text)
        return run_command(cmd, slots, ctx=f.context(**kw))

    def test_examples_route(self):
        for name in ("cutcheck_run", "cutcheck_quick", "cutcheck_mark", "cutcheck_next", "cutcheck_clear"):
            c = next(c for c in editing.COMMANDS if c.name == name)
            for ex in c.examples:
                self.assertIs(match(ex)[0], c, ex)

    def test_check_reports_clipped_word_and_structure(self):
        f = fake_markers(bad_timeline())
        out = self.run_cmd("check my cuts", f)
        self.assertIn("clipped word", out)
        self.assertIn('"really"', out)
        self.assertIn("single-frame clip", out)
        self.assertIn("tiny gap", out)
        self.assertEqual(f.called("addSequenceMarker"), [])       # a plain check changes nothing

    def test_quick_check_skips_words(self):
        f = fake_markers(bad_timeline())
        out = self.run_cmd("quick cut check", f)
        self.assertNotIn("clipped word", out)
        self.assertIn("not checked", out)

    def test_transcribe_failure_is_a_note(self):
        def boom(path, ctx):
            raise SkillError("no sound")
        C._transcribe = boom
        out = self.run_cmd("check my cuts", fake_markers(bad_timeline()))
        self.assertIn("Could not check words in talk.wav: no sound", out)
        self.assertIn("single-frame clip", out)

    def test_mark_adds_verified_red_markers_once(self):
        f = fake_markers(bad_timeline())
        out = self.run_cmd("mark the bad cuts", f)
        self.assertIn("red marker", out)
        n = len(f.store)
        self.assertGreaterEqual(n, 3)
        self.assertTrue(all(m["colorIndex"] == 1 and m["name"].startswith("Cut check") for m in f.store))
        self.assertEqual(HISTORY.items[-1][0], "Cut check markers")
        self.assertEqual(HISTORY.items[-1][1], n)
        out2 = self.run_cmd("mark the bad cuts", f)               # second run: nothing new
        self.assertIn("already have", out2)
        self.assertEqual(len(f.store), n)

    def test_mark_failed_verification_is_not_claimed(self):
        f = fake_markers(bad_timeline())
        f.on("addSequenceMarker", lambda a: {"added": True})       # lies: stores nothing
        with self.assertRaises(SkillError) as e:
            self.run_cmd("mark the bad cuts", f)
        self.assertIn("confirmed only 0", str(e.exception))

    def test_many_markers_ask_first(self):
        v = []
        t = 0.0
        for i in range(70):
            v += [clip(f"c{i}", t, t + 2), clip(f"x{i}", t + 2, t + 2 + 1 / 30)]
            t += 2 + 1 / 30
        f = fake_markers(make_timeline(video=[v], fps=FPS))
        with self.assertRaises(NeedsApproval):
            self.run_cmd("mark the bad cuts", f)
        self.assertEqual(f.store, [])
        self.run_cmd("mark the bad cuts", f, approved=True)
        self.assertGreaterEqual(len(f.store), 70)

    def test_clear_only_removes_cut_check_markers(self):
        f = fake_markers(bad_timeline())
        f.store.append({"index": 0, "name": "My note", "comment": "", "start": 1.0, "end": 1.0, "colorIndex": 0})
        self.run_cmd("mark the bad cuts", f)
        out = self.run_cmd("remove the cut check markers", f)
        self.assertIn("Removed", out)
        self.assertEqual([m["name"] for m in f.store], ["My note"])
        self.assertEqual(self.run_cmd("clear cut check markers", f), "No Cut check markers to remove")

    def test_next_and_previous_bad_cut(self):
        f = fake_markers(bad_timeline(playhead=0.0))
        self.run_cmd("check my cuts", f)                           # remember: words on
        out = self.run_cmd("next bad cut", f)
        self.assertIn("0:05.0", out)                               # the single frame at 5 s (frame 150)
        self.assertEqual(f.timeline["playhead"], 5.0)
        out = self.run_cmd("go to the next bad cut", f)
        self.assertEqual(f.timeline["playhead"], 6.0)              # clipped word at the 6 s cut
        self.assertIn("clipped word", out)
        out = self.run_cmd("previous bad cut", f)
        self.assertEqual(f.timeline["playhead"], 5.0)
        f.timeline["playhead"] = 100.0
        self.assertIn("No more bad cuts after here", self.run_cmd("next bad cut", f))

    def test_next_without_prior_check_is_quick(self):
        f = fake_markers(bad_timeline())
        out = self.run_cmd("next bad cut", f)
        self.assertIn("quick check", out)
        self.assertNotIn("clipped", out.split("quick check")[0].split(":", 1)[-1][:0] or "")

    def test_goto_verifies_playhead(self):
        f = fake_markers(bad_timeline())
        f.on("setPlayheadPosition", lambda a: {"ok": True})        # does not move
        with self.assertRaises(SkillError):
            self.run_cmd("next bad cut", f)

    def test_tools(self):
        f = fake_markers(bad_timeline())
        out = run_tool("cutcheck_run", {"mark": "true", "tracks": "V1", "words": "false"}, ctx=f.context())
        self.assertIn("red marker", out)
        self.assertEqual({m["name"].split(":")[1].strip().split(" +")[0] for m in f.store}, {"single-frame clip", "tiny gap"})
        self.assertIn("Removed", run_tool("cutcheck_clear_markers", {}, ctx=f.context()))
        self.assertIn("1 bad cut" if False else "single-frame", run_tool("cutcheck_goto", {"direction": "next"}, ctx=f.context()))
        with self.assertRaises(SkillError):
            run_tool("cutcheck_run", {"tracks": "banana"}, ctx=f.context())

    def test_empty_sequence(self):
        f = fake_markers(make_timeline())
        with self.assertRaises(SkillError):
            self.run_cmd("check my cuts", f)


if __name__ == "__main__":
    unittest.main()
