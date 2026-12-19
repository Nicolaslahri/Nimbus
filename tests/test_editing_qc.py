"""QC skill: checks are pure functions; handlers run against FakePremiere; ffmpeg parsing is tested on real output."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import qc as Q  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def clip(name, s, e, **kw):
    d = {"name": name, "start": float(s), "end": float(e), "inPoint": kw.pop("inp", 0.0),
         "outPoint": kw.pop("out", float(e) - float(s)), "mediaPath": kw.pop("media", f"/m/{name}.mp4")}
    d.update(kw)
    return d


def tl_basic(**kw):
    v = [clip("A", 0, 5), clip("B", 5, 10)]
    a = [clip("A", 0, 5), clip("B", 5, 10)]
    return make_timeline(video=[v], audio=[a], fps=30, **kw)


def scan_for(tl, offline=(), captions=None, fades=None):
    rows = []
    for kind in ("video", "audio"):
        for t in tl["tracks"][kind]:
            for c in t["clips"]:
                rows.append({"kind": kind, "t": t["index"], "i": c["index"], "offline": c["name"] in offline,
                             "nested": False, "noMedia": False, "path": c["mediaPath"], "fade": (fades or {}).get(c["name"])})
    return {"sequence": "S", "clips": rows, "captions": captions or {"supported": True, "tracks": []}, "markers": []}


def flat(tl, scan=None):
    return Q.flatten(tl, scan or scan_for(tl))


def fake(tl, scan=None):
    f = FakePremiere(tl)
    f.on("nimbusQcScan", scan or scan_for(tl))
    return f


class Helpers(unittest.TestCase):
    def test_tc(self):
        self.assertEqual(Q.tc(12.4), "0:12.4")
        self.assertEqual(Q.tc(65.25), "1:05.2")
        self.assertEqual(Q.tc(3725), "1:02:05")

    def test_parse_target(self):
        self.assertEqual((Q.parse_target("youtube")["w"], Q.parse_target("youtube")["h"]), (1920, 1080))
        t = Q.parse_target("tiktok")
        self.assertEqual((t["w"], t["h"]), (1080, 1920))
        self.assertEqual(Q.parse_target("4k 30fps")["fps"], [30.0])
        self.assertEqual((Q.parse_target("1280x720")["w"], Q.parse_target("1280x720")["h"]), (1280, 720))
        self.assertIsNone(Q.parse_target(""))
        with self.assertRaises(SkillError):
            Q.parse_target("banana")

    def test_parse_checks(self):
        self.assertEqual(Q.parse_checks(None), Q.ALL_CHECKS)
        self.assertEqual(Q.parse_checks("audio, black"), ["clipping", "ending", "black"])
        with self.assertRaises(SkillError):
            Q.parse_checks("nonsense")

    def test_fps_rules(self):
        self.assertTrue(Q.fps_ok(23.976, 24))
        self.assertTrue(Q.fps_ok(59.94, 29.97))
        self.assertTrue(Q.fps_ok(120, 30))
        self.assertFalse(Q.fps_ok(24, 30))
        self.assertFalse(Q.fps_ok(25, 29.97))

    def test_source_range_and_mapping(self):
        c = flat(make_timeline(video=[[clip("A", 10, 14, inp=100, out=108, speed=2.0)]]))[0]
        self.assertEqual(Q.source_range(c), (100, 108))
        self.assertEqual(Q.to_timeline(c, 102, 104), (11.0, 12.0))          # 2x speed: 2 source s = 1 timeline s
        self.assertEqual(Q.to_timeline(c, 90, 101), (10.0, 10.5))           # clipped to what the clip shows
        self.assertIsNone(Q.to_timeline(c, 120, 130))

    def test_merge_ranges(self):
        self.assertEqual(Q.merge_ranges([(5, 6), (0, 2), (1, 3)]), [(0, 3), (5, 6)])

    def test_signature_ignores_playhead(self):
        a, b = tl_basic(playhead=1.0), tl_basic(playhead=7.0)
        self.assertEqual(Q.timeline_signature(a), Q.timeline_signature(b))
        c = tl_basic()
        c["tracks"]["video"][0]["clips"][1]["start"] = 5.5
        self.assertNotEqual(Q.timeline_signature(a), Q.timeline_signature(c))


class StructureChecks(unittest.TestCase):
    def test_clean_timeline_has_no_issues(self):
        tl = tl_basic()
        c = flat(tl)
        self.assertEqual(Q.check_gaps(c, 30), [])
        self.assertEqual(Q.check_short(c, 30), [])
        self.assertEqual(Q.check_offline(c), [])
        self.assertEqual(Q.check_disabled(c), [])
        self.assertEqual(Q.check_duplicates(c), [])

    def test_offline(self):
        tl = tl_basic()
        iss = Q.check_offline(flat(tl, scan_for(tl, offline=("B",))))
        self.assertEqual(len(iss), 2)                           # picture and sound of B
        self.assertTrue(all(i.severity == "error" and i.kind == "offline" for i in iss))
        self.assertIn("'B'", iss[0].message)

    def test_disabled_and_linked_merge(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 5, 10, enabled=False)]],
                           audio=[[clip("A", 0, 5), clip("B", 5, 10, enabled=False)]])
        iss = Q.merge_linked(Q.check_disabled(flat(tl)), 30)
        self.assertEqual(len(iss), 1)
        self.assertEqual(iss[0].track, "V1+A1")
        self.assertIn("V1+A1", iss[0].message)

    def test_short_clips(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("flash", 5, 5 + 1 / 30), clip("two", 5.04, 5.04 + 2 / 30), clip("C", 5.2, 9)]])
        iss = Q.check_short(flat(tl), 30)
        by = {i.clip: i for i in iss}
        self.assertEqual(by["flash"].severity, "error")
        self.assertEqual(by["two"].severity, "warning")
        self.assertNotIn("C", by)

    def test_gap_in_video_is_error_and_audio_alone_is_not_black(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 7, 10)]], audio=[[clip("M", 0, 10, media="/m/music.mp3")]])
        iss = Q.check_gaps(flat(tl), 30)
        self.assertEqual([(i.severity, i.start, i.end) for i in iss], [("error", 5.0, 7.0)])

    def test_gap_covered_by_other_track_is_no_gap(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("B", 7, 10)], [clip("O", 4, 8)]])
        self.assertEqual([i for i in Q.check_gaps(flat(tl), 30) if i.track == "V"], [])

    def test_leading_and_trailing_black(self):
        tl = make_timeline(video=[[clip("A", 2, 8)]], audio=[[clip("M", 0, 12, media="/m/m.mp3")]])
        iss = Q.check_gaps(flat(tl), 30)
        kinds = [(i.severity, i.start, i.end) for i in iss]
        self.assertIn(("warning", 0, 2.0), kinds)
        self.assertIn(("warning", 8.0, 12.0), kinds)

    def test_disabled_clip_explains_the_gap(self):
        tl = make_timeline(video=[[clip("A", 0, 5), clip("X", 5, 7, enabled=False), clip("B", 7, 10)]])
        iss = Q.check_gaps(flat(tl), 30)
        self.assertEqual(len(iss), 1)
        self.assertIn("disabled clip 'X'", iss[0].message)

    def test_dead_air(self):
        tl = make_timeline(video=[[clip("A", 0, 10)]], audio=[[clip("S", 0, 3, media="/m/s.wav"), clip("T", 5, 10, media="/m/t.wav")]])
        iss = [i for i in Q.check_gaps(flat(tl), 30) if i.track == "A"]
        self.assertEqual([(i.start, i.end) for i in iss], [(3.0, 5.0)])
        tl2 = make_timeline(video=[[clip("A", 0, 10)]], audio=[[clip("S", 0, 3, media="/m/s.wav"), clip("T", 3.2, 10, media="/m/t.wav")]])
        self.assertEqual([i for i in Q.check_gaps(flat(tl2), 30) if i.track == "A"], [])   # 0.2 s is not dead air

    def test_muted_track(self):
        tl = tl_basic()
        tl["tracks"]["audio"][0]["muted"] = True
        iss = Q.check_muted(flat(tl))
        self.assertEqual(len(iss), 1)
        self.assertIn("A1 is muted", iss[0].message)

    def test_duplicates_same_footage_twice(self):
        tl = make_timeline(video=[[clip("A", 0, 5, media="/m/x.mp4", inp=10, out=15), clip("B", 5, 10, media="/m/y.mp4"),
                                   clip("A2", 10, 14, media="/m/x.mp4", inp=11, out=15)]])
        iss = Q.check_duplicates(flat(tl))
        self.assertEqual(len(iss), 1)
        self.assertIn("already used at 0:00.0", iss[0].message)

    def test_same_media_different_parts_is_not_a_duplicate(self):
        tl = make_timeline(video=[[clip("A", 0, 5, media="/m/x.mp4", inp=0, out=5), clip("A2", 5, 10, media="/m/x.mp4", inp=5, out=10)]])
        self.assertEqual(Q.check_duplicates(flat(tl)), [])

    def test_stacked_copy(self):
        tl = make_timeline(video=[[clip("A", 0, 5, media="/m/x.mp4")], [clip("A", 0, 5, media="/m/x.mp4")]])
        iss = Q.check_duplicates(flat(tl))
        self.assertIn("stacked", iss[0].message)

    def test_linked_audio_of_a_video_is_not_a_duplicate_pair(self):
        tl = make_timeline(video=[[clip("A", 0, 5, media="/m/x.mp4")]], audio=[[clip("A", 0, 5, media="/m/x.mp4")]])
        self.assertEqual(Q.check_duplicates(flat(tl)), [])

    def test_stills_are_not_duplicates(self):
        tl = make_timeline(video=[[clip("L", 0, 3, media="/m/logo.png"), clip("L", 5, 8, media="/m/logo.png")]])
        self.assertEqual(Q.check_duplicates(flat(tl)), [])


class Captions(unittest.TestCase):
    def test_not_supported_is_a_note_not_a_pass(self):
        iss, note = Q.check_captions(tl_basic(), {"captions": {"supported": False, "tracks": []}}, True, 10)
        self.assertEqual(iss, [])
        self.assertIn("not checked", note)

    def test_no_track_only_matters_when_expected(self):
        sc = {"captions": {"supported": True, "tracks": []}}
        self.assertEqual(Q.check_captions(tl_basic(), sc, None, 10)[0], [])
        iss = Q.check_captions(tl_basic(), sc, True, 10)[0]
        self.assertEqual(iss[0].severity, "error")

    def test_empty_track_is_reported_even_on_auto(self):
        sc = {"captions": {"supported": True, "tracks": [{"index": 0, "count": 0, "emptyText": 0, "firstStart": -1, "lastEnd": -1}]}}
        iss = Q.check_captions(tl_basic(), sc, None, 10)[0]
        self.assertEqual((iss[0].kind, iss[0].severity), ("captions", "error"))

    def test_captions_that_stop_early(self):
        sc = {"captions": {"supported": True, "tracks": [{"index": 0, "count": 5, "emptyText": 1, "firstStart": 1, "lastEnd": 20}]}}
        iss = Q.check_captions(tl_basic(), sc, True, 60)[0]
        msgs = " | ".join(i.message for i in iss)
        self.assertIn("no text", msgs)
        self.assertIn("Captions stop at 0:20.0", msgs)


class Targets(unittest.TestCase):
    def test_wrong_shape(self):
        iss = Q.check_target(tl_basic(), Q.parse_target("tiktok"), 10)
        self.assertEqual(iss[0].severity, "error")
        self.assertIn("1080x1920", iss[0].message)

    def test_small_sequence_and_fps(self):
        tl = tl_basic()
        tl["width"], tl["height"] = 1280, 720
        iss = Q.check_target(tl, Q.parse_target("youtube 24fps"), 10)
        self.assertEqual(sorted(i.severity for i in iss), ["warning", "warning"])

    def test_big_sequence_is_only_info(self):
        tl = tl_basic()
        tl["width"], tl["height"] = 3840, 2160
        self.assertEqual([i.severity for i in Q.check_target(tl, Q.parse_target("1080p"), 10)], ["info"])

    def test_no_target_no_issues(self):
        self.assertEqual(Q.check_target(tl_basic(), None, 10), [])


class Formats(unittest.TestCase):
    def test_fps_and_resolution(self):
        tl = make_timeline(video=[[clip("A", 0, 5, media="/m/a.mp4"), clip("B", 5, 10, media="/m/b.mp4"), clip("C", 10, 15, media="/m/c.mp4"),
                                   clip("D", 15, 20, media="/m/d.mp4")]], fps=29.97)
        probes = {"/m/a.mp4": {"has_video": True, "fps": 24.0, "width": 1920, "height": 1080},
                  "/m/b.mp4": {"has_video": True, "fps": 29.97, "width": 1280, "height": 720},
                  "/m/c.mp4": {"has_video": True, "fps": 59.94, "width": 1920, "height": 1080},
                  "/m/d.mp4": {"has_video": True, "fps": 29.97, "width": 1080, "height": 1920}}
        iss = Q.check_formats(tl, flat(tl), probes, None)
        by = {i.clip: i for i in iss}
        self.assertEqual(set(by), {"A", "B", "D"})
        self.assertIn("24 fps in a 29.97", by["A"].message)
        self.assertIn("upscaled", by["B"].message)
        self.assertEqual(by["D"].severity, "info")

    def test_interpretation_override_wins(self):
        tl = make_timeline(video=[[clip("A", 0, 5, media="/m/a.mp4")]], fps=30)
        sc = scan_for(tl)
        sc["clips"][0]["interpFps"] = 30.0
        probes = {"/m/a.mp4": {"has_video": True, "fps": 24.0, "width": 1920, "height": 1080}}
        self.assertEqual(Q.check_formats(tl, flat(tl, sc), probes, None), [])

    def test_target_height_is_the_bar(self):
        tl = make_timeline(video=[[clip("A", 0, 5, media="/m/a.mp4")]], fps=30, width=3840, height=2160)
        probes = {"/m/a.mp4": {"has_video": True, "fps": 30.0, "width": 1920, "height": 1080}}
        self.assertEqual(Q.check_formats(tl, flat(tl), probes, None)[0].kind, "format")      # 1080 in a 4K sequence
        self.assertEqual(Q.check_formats(tl, flat(tl), probes, Q.parse_target("1080p")), [])  # fine for a 1080p export


class MediaJudging(unittest.TestCase):
    def one(self, **kw):
        tl = make_timeline(video=[[clip("A", 10, 20, media="/m/a.mp4", inp=100, out=110, **kw)]])
        return flat(tl)[0]

    def test_parse_blackdetect(self):
        txt = "[blackdetect @ 0x1] black_start:0 black_end:1 black_duration:1\n[blackdetect @ 0x1] black_start:3.5 black_end:4 black_duration:0.5"
        self.assertEqual(Q.parse_blackdetect(txt, 100), [(100.0, 101.0), (103.5, 104.0)])

    def test_black_inside_is_warning_or_error(self):
        c = self.one()
        short = Q.judge_black(c, [(103, 103.2)], 30)
        self.assertEqual((short[0].severity, round(short[0].start, 2)), ("warning", 13.0))
        long = Q.judge_black(c, [(103, 104)], 30)
        self.assertEqual(long[0].severity, "error")

    def test_black_at_the_edge_is_info(self):
        c = self.one()
        self.assertEqual(Q.judge_black(c, [(100, 100.6)], 30)[0].severity, "info")

    def test_whole_clip_black(self):
        c = self.one()
        iss = Q.judge_black(c, [(100, 110)], 30)
        self.assertEqual(iss[0].severity, "error")
        self.assertIn("whole length", iss[0].message)

    def test_hidden_black_is_skipped(self):
        c = self.one()
        self.assertEqual(Q.judge_black(c, [(103, 104)], 30, covered=lambda ts, te, cl: True), [])

    def test_outside_range_black_is_ignored(self):
        self.assertEqual(Q.judge_black(self.one(), [(50, 60)], 30), [])

    def windows(self, n, peak=-6.0, rms=-20.0, count=1.0, start=0.0):
        return [{"t": start + k * 0.1, "peak": peak, "rms": rms, "count": count} for k in range(n)]

    def audio_clip(self, length=20):
        return flat(make_timeline(audio=[[clip("M", 0, length, media="/m/music.mp3")]]))[0]

    def test_parse_audio_windows(self):
        txt = ("frame:0    pts:0       pts_time:0\nlavfi.astats.Overall.Peak_level=-3.1\nlavfi.astats.Overall.RMS_level=-inf\n"
               "lavfi.astats.Overall.Peak_count=1.000000\nframe:1    pts:4410    pts_time:0.1\nlavfi.astats.Overall.Peak_level=0.000000\n"
               "lavfi.astats.Overall.RMS_level=-12.5\nlavfi.astats.Overall.Peak_count=7.000000\n")
        rows = Q.parse_audio_windows(txt, 10)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["rms"], float("-inf"))
        self.assertEqual((rows[1]["t"], rows[1]["peak"], rows[1]["count"]), (10.1, 0.0, 7.0))

    def test_clipping_found_and_grouped(self):
        c = self.audio_clip(5)
        ws = self.windows(50)
        for k in (10, 11, 12, 30):
            ws[k]["peak"], ws[k]["count"] = 0.0, 9.0
        iss = Q.judge_audio(c, ws, 30, music=False, next_adjacent=False)
        self.assertEqual(len(iss), 1)
        self.assertEqual(iss[0].kind, "clipping")
        self.assertEqual(iss[0].severity, "warning")           # 0.4 s in two moments
        self.assertEqual(round(iss[0].start, 2), 1.0)
        self.assertIn("2 times", iss[0].message)

    def test_a_single_full_scale_sample_is_not_clipping(self):
        c = self.audio_clip(5)
        ws = self.windows(50)
        ws[5]["peak"], ws[5]["count"] = 0.0, 1.0
        self.assertEqual(Q.judge_audio(c, ws, 30, False, False), [])

    def test_loud_music_ending_is_abrupt(self):
        c = self.audio_clip(20)
        iss = Q.judge_audio(c, self.windows(200, rms=-14), 30, music=True, next_adjacent=False)
        self.assertEqual([i.kind for i in iss], ["ending"])

    def test_faded_or_decaying_music_is_fine(self):
        c = self.audio_clip(20)
        ws = self.windows(200, rms=-14)
        for k in (197, 198, 199):
            ws[k]["rms"] = -45
        self.assertEqual(Q.judge_audio(c, ws, 30, True, False), [])
        c["fade"] = {"keys": 4, "first": 1.0, "last": 0.0, "max": 1.0}
        self.assertEqual(Q.judge_audio(c, self.windows(200, rms=-14), 30, True, False), [])

    def test_music_that_continues_into_the_next_clip_or_dialogue_is_skipped(self):
        c = self.audio_clip(20)
        self.assertEqual(Q.judge_audio(c, self.windows(200, rms=-14), 30, True, True), [])
        self.assertEqual(Q.judge_audio(c, self.windows(200, rms=-14), 30, False, False), [])
        short = self.audio_clip(4)
        self.assertEqual(Q.judge_audio(short, self.windows(40, rms=-14), 30, True, False), [])


class Handlers(unittest.TestCase):
    def setUp(self):
        Q._REPORTS.clear()

    def run_scan(self, tl=None, scan=None, **kw):
        tl = tl or tl_basic()
        f = fake(tl, scan)
        ctx = f.context()
        with mock.patch.object(Q, "probe_media", lambda p, s=None: {"has_video": True, "fps": 30.0, "width": 1920, "height": 1080}):
            rep = Q.scan(ctx, **kw)
        return f, ctx, rep

    def test_clean_report(self):
        with mock.patch.object(Q, "run_blackdetect", lambda *a, **k: []), mock.patch.object(Q, "run_audio_windows", lambda *a, **k: []):
            f, ctx, rep = self.run_scan()
        self.assertEqual(rep["counts"], {"error": 0, "warning": 0, "info": 0})
        self.assertIn("no problems found", Q.summarize(rep))
        self.assertEqual(len([c for c in f.calls if c[0] in ("nimbusTimeline", "nimbusQcScan")]), 2)    # two round trips

    def test_quick_skips_ffmpeg(self):
        with mock.patch.object(Q, "run_blackdetect", side_effect=AssertionError("no ffmpeg in quick")):
            _, _, rep = self.run_scan(quick=True)
        self.assertTrue(rep["quick"])
        self.assertNotIn("black frames", rep["checked"])

    def test_full_scan_finds_black_clipping_and_offline(self):
        tl = make_timeline(video=[[clip("A", 0, 10, media="/m/a.mp4"), clip("B", 10, 20, media="/m/b.mp4")]],
                           audio=[[clip("M", 0, 20, media="/m/music.mp3")]], fps=30)
        sc = scan_for(tl, offline=("B",))
        wins = [{"t": k * 0.1, "peak": -6.0, "rms": -20.0, "count": 1.0} for k in range(200)]
        for k in range(50, 60):
            wins[k].update(peak=0.0, count=12.0)
        blacks = {"/m/a.mp4": [(2.0, 3.0)]}
        with mock.patch.object(Q, "run_blackdetect", lambda p, a, b, s=None: blacks.get(p, [])), \
                mock.patch.object(Q, "run_audio_windows", lambda p, a, b, s=None: wins):
            _, _, rep = self.run_scan(tl, sc)
        kinds = [(i["kind"], i["severity"]) for i in rep["issues"]]
        self.assertIn(("black", "error"), kinds)
        self.assertIn(("clipping", "error"), kinds)          # 1 s of clipping
        self.assertIn(("offline", "error"), kinds)
        self.assertEqual(rep["issues"], sorted(rep["issues"], key=lambda i: (i["start"], -Q.SEV[i["severity"]], i["kind"])))
        self.assertGreaterEqual(rep["counts"]["error"], 3)
        text = Q.summarize(rep)
        self.assertIn("errors", text)
        self.assertIn("next issue", text)

    def test_unreadable_file_is_reported_not_hidden(self):
        def boom(*a, **k):
            raise RuntimeError("could not read a.mp4")
        with mock.patch.object(Q, "run_blackdetect", boom), mock.patch.object(Q, "run_audio_windows", lambda *a, **k: []):
            _, _, rep = self.run_scan()
        self.assertTrue(any("could not check" in n for n in rep["notes"]))
        self.assertIn("Not checked", Q.summarize(rep))

    def test_empty_sequence(self):
        f = FakePremiere(make_timeline())
        f.on("nimbusQcScan", {"clips": [], "captions": {"supported": True, "tracks": []}})
        with self.assertRaises(SkillError):
            Q.scan(f.context())

    def issues_timeline(self):
        # gap 5-7 (error), flash frame at 10 (error), then a disabled clip at 14-16: a gap (error) and a warning
        return make_timeline(video=[[clip("A", 0, 5), clip("B", 7, 10), clip("F", 10, 10 + 1 / 30), clip("C", 10 + 1 / 30, 14),
                                     clip("D", 14, 16, enabled=False), clip("E", 16, 18)]], playhead=0.0)

    def test_next_previous_first_last(self):
        tl = self.issues_timeline()
        f = fake(tl)
        ctx = f.context()
        Q.scan(ctx, quick=True, checks="gaps, short, disabled")
        msg = Q.go_to_issue(f.context(), "next")
        self.assertIn("Issue 1 of", msg)
        self.assertEqual(f.timeline["playhead"], 5.0)
        f.timeline["playhead"] = 5.0
        self.assertEqual(f.timeline["playhead"], 5.0)
        msg2 = Q.go_to_issue(f.context(), "next")
        self.assertIn("flash frame", msg2.lower())
        self.assertAlmostEqual(f.timeline["playhead"], 10.0, places=2)
        self.assertIn("Issue 4 of 4", Q.go_to_issue(f.context(), "last"))
        self.assertIn("No issue after here", Q.go_to_issue(f.context(), "next"))
        self.assertIn("Issue 2 of 4", Q.go_to_issue(f.context(), "previous"))
        self.assertIn("Issue 1 of", Q.go_to_issue(f.context(), "first"))
        f.timeline["playhead"] = 0.0
        self.assertIn("No issue before here", Q.go_to_issue(f.context(), "previous"))

    def test_goto_rescans_when_timeline_changed(self):
        tl = self.issues_timeline()
        f = fake(tl)
        Q.scan(f.context(), quick=True)
        f.timeline["tracks"]["video"][0]["clips"][1]["start"] = 6.0          # the user edited meanwhile
        msg = Q.go_to_issue(f.context(), "next")
        self.assertIn("re-checked", msg)

    def test_goto_with_no_issues(self):
        f = fake(tl_basic())
        self.assertIn("No issues to go to", Q.go_to_issue(f.context(), "next"))

    def test_goto_fails_loudly_when_premiere_ignores_the_move(self):
        f = fake(self.issues_timeline())
        f.on("setPlayheadPosition", lambda a: {"seconds": 0.0})
        with self.assertRaises(SkillError):
            Q.go_to_issue(f.context(), "next")

    def test_mark_issues_sends_one_call_and_counts_undo(self):
        tl = self.issues_timeline()
        f = fake(tl)
        f.on("nimbusQcMark", lambda a: {"before": 0, "removed": 0, "added": len(a["markers"]), "failed": 0, "after": len(a["markers"]), "verified": True})
        ctx = f.context()
        Q.scan(ctx, quick=True)
        before = len(HISTORY.items)
        msg = Q.mark_issues(ctx)
        sent = f.called("nimbusQcMark")[0]
        self.assertTrue(sent["replace"])
        self.assertEqual(sent["markers"][0]["name"], "QC: gap")
        self.assertEqual(sent["markers"][0]["color"], 1)
        self.assertEqual(sent["markers"][0]["duration"], 2.0)
        self.assertIn("Marked 4 issues", msg)
        self.assertEqual(len(HISTORY.items), before + 1)
        self.assertEqual(HISTORY.items[-1][1], 5)           # 4 markers + the cleanup of old ones

    def test_mark_failure_is_not_claimed(self):
        f = fake(self.issues_timeline())
        f.on("nimbusQcMark", {"added": 1, "removed": 0, "verified": False})
        ctx = f.context()
        Q.scan(ctx, quick=True)
        with self.assertRaises(SkillError):
            Q.mark_issues(ctx)

    def test_many_markers_need_approval(self):
        clips = [clip(f"c{k}", k * 2, k * 2 + 1) for k in range(60)]          # 59 one-second gaps
        f = fake(make_timeline(video=[clips]))
        f.on("nimbusQcMark", lambda a: {"added": len(a["markers"]), "removed": 0, "verified": True})
        ctx = f.context()
        Q.scan(ctx, quick=True)
        with self.assertRaises(NeedsApproval):
            Q.mark_issues(ctx)
        self.assertEqual(f.called("nimbusQcMark"), [])
        self.assertIn("Marked", Q.mark_issues(f.context(approved=True)))

    def test_clear_markers(self):
        f = fake(tl_basic())
        f.on("nimbusQcMark", {"removed": 4, "added": 0, "verified": True})
        self.assertEqual(Q.clear_markers(f.context()), "Removed 4 QC markers.")
        f.on("nimbusQcMark", {"removed": 0, "added": 0, "verified": True})
        self.assertEqual(Q.clear_markers(f.context()), "There were no QC markers.")

    def test_target_runs_through_the_tool(self):
        f = fake(tl_basic())
        with mock.patch.object(Q, "probe_media", lambda p, s=None: {"has_video": True, "fps": 30.0, "width": 1920, "height": 1080}):
            out = run_tool("qc_run", {"target": "tiktok", "quick": True}, ctx=f.context())
        self.assertEqual(out["counts"]["error"], 1)
        self.assertEqual(out["issues"][0]["kind"], "target")
        self.assertIn("export target (tiktok)", out["checked"])

    def test_list_tool_and_filters(self):
        f = fake(self.issues_timeline())
        ctx = f.context()
        Q.scan(ctx, quick=True)
        out = run_tool("qc_issues", {"severity": "error", "limit": 1}, ctx=f.context())
        self.assertEqual(len(out["issues"]), 1)
        self.assertEqual(out["count"], 3)
        self.assertEqual(run_tool("qc_issues", {"kind": "disabled"}, ctx=f.context())["count"], 1)

    def test_expected_captions_tool_arg(self):
        f = fake(tl_basic())
        out = run_tool("qc_run", {"checks": "captions", "captions": "expected"}, ctx=f.context())
        self.assertEqual(out["counts"]["error"], 1)
        out2 = run_tool("qc_run", {"checks": "captions"}, ctx=FakePremiere(tl_basic()).on("nimbusQcScan", scan_for(tl_basic())).context())
        self.assertEqual(out2["counts"]["error"], 0)


class Commands(unittest.TestCase):
    def test_every_example_routes_here(self):
        for c in editing.COMMANDS:
            if c.module != "editing.qc":
                continue
            for ex in c.examples:
                got = match(ex)
                self.assertIsNotNone(got, ex)
                self.assertIs(got[0], c, f"{ex!r} went to {got[0].name}")

    def test_target_slot(self):
        c, slots = match("run qc for tiktok")
        self.assertEqual((c.name, slots["target"]), ("qc_target", "tiktok"))
        c2, _ = match("check the timeline for problems")
        self.assertEqual(c2.name, "qc_run")

    def test_command_runs(self):
        Q._REPORTS.clear()
        f = fake(tl_basic())
        cmd, slots = match("quick qc")
        with mock.patch.object(Q, "probe_media", lambda p, s=None: {"has_video": True, "fps": 30.0, "width": 1920, "height": 1080}):
            out = run_command(cmd, slots, ctx=f.context())
        self.assertIn("no problems found", out)

    def test_tools_registered(self):
        for n in ("qc_run", "qc_issues", "qc_goto", "qc_markers"):
            self.assertIn(n, editing.TOOLS)
        self.assertIn("qc_run", [h["name"] for h in editing.find_tools("check the timeline for black frames before export")])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class RealFfmpeg(unittest.TestCase):
    """The parsers against what this machine's ffmpeg really prints."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="qc-test-")
        d = cls.dir
        ff = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        subprocess.run(ff + ["-f", "lavfi", "-i", "testsrc=s=320x240:d=2:r=30", "-f", "lavfi", "-i", "color=black:s=320x240:d=1:r=30",
                             "-f", "lavfi", "-i", "testsrc=s=320x240:d=2:r=30", "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0",
                             os.path.join(d, "b.mp4")], check=True)
        # 2 s of a quiet sine, then 1 s hard-clipped square-ish tone
        subprocess.run(ff + ["-f", "lavfi", "-i", "sine=f=440:d=2,volume=-20dB", "-f", "lavfi", "-i", "sine=f=440:d=1,volume=30dB,alimiter=limit=1:level=0,volume=1.0",
                             "-filter_complex", "[0][1]concat=n=2:v=0:a=1", os.path.join(d, "a.wav")], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_blackdetect_finds_the_middle_second(self):
        found = Q.run_blackdetect(os.path.join(self.dir, "b.mp4"), 0, 5)
        self.assertEqual(len(found), 1)
        self.assertAlmostEqual(found[0][0], 2.0, delta=0.1)
        self.assertAlmostEqual(found[0][1], 3.0, delta=0.1)

    def test_blackdetect_offset_range(self):
        found = Q.run_blackdetect(os.path.join(self.dir, "b.mp4"), 1.0, 4.0)
        self.assertAlmostEqual(found[0][0], 2.0, delta=0.1)           # reported in source time, not range time

    def test_audio_windows_see_the_loud_part(self):
        ws = Q.run_audio_windows(os.path.join(self.dir, "a.wav"), 0, 3)
        self.assertGreaterEqual(len(ws), 25)
        quiet = [w for w in ws if w["t"] < 1.9]
        loud = [w for w in ws if w["t"] >= 2.1]
        self.assertTrue(all(w["peak"] < -15 for w in quiet))
        self.assertTrue(all(w["peak"] > -1 for w in loud))
        c = flat(make_timeline(audio=[[clip("A", 0, 3, media="/m/a.wav")]]))[0]
        iss = Q.judge_audio(c, ws, 30, False, False)
        self.assertEqual([i.kind for i in iss], ["clipping"])
        self.assertAlmostEqual(iss[0].start, 2.0, delta=0.15)


if __name__ == "__main__":
    unittest.main()
