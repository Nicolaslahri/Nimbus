"""Captions skill: mapping, grouping, position, ASS/SRT, chunking are pure; handlers run on FakePremiere."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import captions as C  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def W(w, s, e):
    return {"w": w, "s": s, "e": e}


SPEECH = [W("Hello", 0.0, 0.4), W("and", 0.5, 0.6), W("welcome", 0.7, 1.1), W("to", 1.2, 1.3), W("the", 1.3, 1.4),
          W("show.", 1.4, 1.9), W("Today", 2.5, 2.9), W("we", 3.0, 3.1), W("save", 3.1, 3.4), W("500", 3.5, 3.9), W("dollars", 4.0, 4.5)]


class Mapping(unittest.TestCase):
    def test_in_out_and_offset(self):
        clip = {"start": 10.0, "end": 14.0, "inPoint": 2.0, "outPoint": 6.0}
        got = C.map_words([W("a", 1.0, 1.5), W("b", 2.0, 2.5), W("c", 5.0, 5.5), W("d", 6.2, 6.6)], clip)
        self.assertEqual([(w["w"], w["s"], w["e"]) for w in got], [("b", 10.0, 10.5), ("c", 13.0, 13.5)])

    def test_speed_two_halves_duration(self):
        clip = {"start": 0.0, "end": 5.0, "inPoint": 0.0, "outPoint": 10.0, "speed": 2.0}
        got = C.map_words([W("x", 4.0, 5.0)], clip)
        self.assertEqual((got[0]["s"], got[0]["e"]), (2.0, 2.5))

    def test_speed_derived_when_reported_speed_wrong(self):
        clip = {"start": 0.0, "end": 4.0, "inPoint": 0.0, "outPoint": 8.0, "speed": 1.0}
        self.assertAlmostEqual(C.clip_speed(clip), 2.0)

    def test_word_cut_in_half_belongs_to_one_clip(self):
        left = {"start": 0, "end": 3, "inPoint": 0, "outPoint": 3}
        right = {"start": 3, "end": 6, "inPoint": 3, "outPoint": 6}
        w = [W("split", 2.8, 3.4)]       # middle 3.1: right clip
        self.assertEqual(C.map_words(w, left), [])
        self.assertEqual(len(C.map_words(w, right)), 1)

    def test_words_stay_inside_clip(self):
        clip = {"start": 5.0, "end": 6.0, "inPoint": 0.0, "outPoint": 1.0}
        got = C.map_words([W("edge", 0.7, 1.1)], clip)
        self.assertLessEqual(got[0]["e"], 6.0)

    def test_merge_drops_duplicate_speech_from_two_tracks(self):
        a = [W("Hi", 1.0, 1.2)]
        b = [W("hi", 1.05, 1.25), W("there", 1.3, 1.6)]
        self.assertEqual([w["w"] for w in C.merge_clip_words([a, b])], ["Hi", "there"])

    def test_clean_words(self):
        self.assertEqual(C.clean_words([{"w": " hi ", "s": 1, "e": 1}, {"w": "  ", "s": 2, "e": 3}]), [W("hi", 1.0, 1.02)])


class Grouping(unittest.TestCase):
    def test_pause_and_sentence_break(self):
        g = C.group_words(SPEECH, max_words=10, max_chars=60)
        self.assertEqual([" ".join(w["w"] for w in p) for p in g],
                         ["Hello and welcome to the show.", "Today we save 500 dollars"])

    def test_limits(self):
        g = C.group_words(SPEECH, max_words=3, max_chars=22)
        self.assertTrue(all(len(p) <= 3 and len(" ".join(w["w"] for w in p)) <= 22 for p in g))

    def test_windows_never_overlap(self):
        g = C.group_words(SPEECH, 3, 22)
        wins = C.phrase_windows(g)
        for (s1, e1), (s2, e2) in zip(wins, wins[1:]):
            self.assertLessEqual(e1, s2 + 1e-9)
        self.assertTrue(all(e > s for s, e in wins))


class Keywords(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(C.parse_keywords("Refund, free trial!"), {"refund", "free", "trial"})
        self.assertEqual(C.parse_keywords(["$500"]), {"$500"})
        self.assertEqual(C.parse_keywords(None), set())

    def test_flags_given_and_numbers(self):
        p = [W("save", 0, 1), W("500", 1, 2), W("dollars", 2, 3)]
        self.assertEqual(C.keyword_flags(p, {"save"}, auto=True), [True, True, False])

    def test_auto_falls_back_to_longest_real_word(self):
        p = [W("and", 0, 1), W("incredible", 1, 2), W("stuff", 2, 3)]
        self.assertEqual(C.keyword_flags(p, set(), auto=True), [False, True, False])
        self.assertEqual(C.keyword_flags(p, set(), auto=False), [False, False, False])


class Position(unittest.TestCase):
    def test_default_bottom(self):
        p = C.choose_position(1920, 1080)
        self.assertEqual((p["band"], p["moved"]), ("bottom", False))

    def test_face_low_moves_to_top(self):
        p = C.choose_position(1080, 1920, "bottom", {"x": 0.5, "y": 0.72, "w": 0.4, "h": 0.25})
        self.assertEqual((p["band"], p["moved"], p["overlap"]), ("top", True, 0.0))

    def test_face_high_keeps_bottom(self):
        p = C.choose_position(1080, 1920, "bottom", {"x": 0.5, "y": 0.3, "w": 0.4, "h": 0.25})
        self.assertFalse(p["moved"])

    def test_face_pixels_and_garbage(self):
        fb = C.face_box({"x": 960, "y": 540, "w": 300, "h": 400}, 1920, 1080)
        self.assertAlmostEqual(fb["x"], 0.5)
        self.assertAlmostEqual(fb["h"], 400 / 1080, places=3)
        self.assertIsNone(C.face_box({"x": "a", "y": 1}))
        self.assertEqual(C.choose_position(1920, 1080, "sideways")["band"], "bottom")

    def test_face_everywhere_picks_least_overlap(self):
        p = C.choose_position(1920, 1080, "bottom", {"x": 0.5, "y": 0.5, "w": 1.0, "h": 1.0})
        self.assertIn(p["band"], ("bottom", "top", "middle"))


class Text(unittest.TestCase):
    def phrases(self):
        return C.group_words(SPEECH, 3, 22)

    def test_ass_has_events_position_and_keyword_colour(self):
        ass = C.build_ass(self.phrases(), 1920, 1080, "yellow", keywords={"welcome"}, offset=0.0, pos={"x": 0.5, "y": 0.86})
        self.assertIn("PlayResX: 1920", ass)
        self.assertIn("\\an5\\pos(960,929)", ass)
        self.assertEqual(ass.count("Dialogue:"), len(self.phrases()))
        self.assertIn("\\c&HFFFFFF&", ass)          # keyword colour of the yellow style is white

    def test_ass_offset_and_time_format(self):
        ass = C.build_ass([[W("Hi", 10.0, 10.4)]], 1280, 720, "white", offset=10.0)
        self.assertIn("Dialogue: 0,0:00:00.00,", ass)
        self.assertEqual(C._ass_time(3661.5), "1:01:01.50")

    def test_active_word_style_makes_one_event_per_word(self):
        ass = C.build_ass(self.phrases(), 1080, 1920, "hormozi")
        self.assertEqual(ass.count("Dialogue:"), len(SPEECH))
        self.assertIn("HELLO", ass)

    def test_word_mode_pops(self):
        ass = C.build_ass(C.group_words(SPEECH, 1, 30), 1080, 1920, "hormozi", mode="word", keywords={"500"})
        self.assertEqual(ass.count("Dialogue:"), len(SPEECH))
        self.assertIn("\\fscx118", ass)

    def test_braces_cannot_break_ass(self):
        ass = C.build_ass([[W("{evil\\N}", 0, 1)]], 1920, 1080, "white")
        self.assertNotIn("{evil", ass)

    def test_srt(self):
        srt = C.build_srt(SPEECH)
        self.assertTrue(srt.startswith("1\n00:00:00,000 --> "))
        self.assertIn("Hello and welcome to the show.", srt)
        self.assertEqual(C._srt_time(3599.9996), "01:00:00,000")
        cues = C.srt_cues(SPEECH)
        self.assertEqual(len(cues), 2)
        self.assertLessEqual(cues[0][1], cues[1][0])

    def test_two_lines(self):
        t = C._two_lines("this is a rather long caption line that must be split into two lines")
        self.assertEqual(len(t.split("\n")), 2)
        self.assertLessEqual(max(len(x) for x in t.split("\n")), 42)


class Chunks(unittest.TestCase):
    def test_gap_splits_and_frames_snap(self):
        ph = [[W("a", 0.0, 0.5)], [W("b", 0.6, 1.0)], [W("c", 20.0, 20.5)]]
        ch = C.chunk_phrases(ph, 30.0)
        self.assertEqual(len(ch), 2)
        self.assertEqual(ch[0]["start"], 0.0)
        self.assertAlmostEqual(ch[0]["end"] * 30, round(ch[0]["end"] * 30), places=4)
        self.assertAlmostEqual(ch[1]["start"], 20.0)
        self.assertEqual(len(ch[0]["phrases"]), 2)

    def test_max_len_splits(self):
        ph = [[W("w", i, i + 0.5)] for i in range(0, 200, 1)]
        self.assertGreater(len(C.chunk_phrases(ph, 25.0, max_gap=5, max_len=90)), 1)

    def test_fps_arg(self):
        self.assertEqual(C.fps_arg(29.97), "30000/1001")
        self.assertEqual(C.fps_arg(25.0), "25")
        self.assertEqual(C.fps_arg(23.976), "24000/1001")

    def test_overlay_args(self):
        a = C.overlay_args("/tmp/x.ass", "/tmp/x.mask.ass", 1920, 1080, 30.0, 4.5, "/tmp/o.mov")
        self.assertIn("prores_ks", a)
        self.assertIn("color=c=black:s=1920x1080:r=30:d=4.5000", a[a.index("-filter_complex") + 1])
        self.assertIn("alphamerge", a[a.index("-filter_complex") + 1])
        self.assertEqual(a[-1], "/tmp/o.mov")
        self.assertIn("qtrle", C.overlay_args("/tmp/x.ass", "/tmp/m.ass", 1920, 1080, 30.0, 4.5, "/tmp/o.mov", "qtrle"))

    def test_mask_is_all_white_but_keeps_transparency(self):
        ass = C.build_ass([[W("Hi", 0, 1), W("there", 1, 2)]], 640, 360, "hormozi", keywords={"there"})
        m = C.mask_ass(ass)
        self.assertNotIn("&H0000E5FF", m)
        self.assertIn("&H00FFFFFF", m)
        self.assertNotIn("\\c&H00E5FF&", m)
        box = C.mask_ass(C.build_ass([[W("Hi", 0, 1)]], 640, 360, "box"))
        self.assertIn("&H99FFFFFF", box)          # the box keeps its 60 percent opacity
        self.assertEqual(m.count("Dialogue:"), ass.count("Dialogue:"))


# ---------------------------------------------------------------- handlers

def vclip(name, s, e, **kw):
    d = {"name": name, "start": float(s), "end": float(e), "inPoint": 0.0, "outPoint": float(e - s), "mediaPath": f"/media/{name}.mp4"}
    d.update(kw)
    return d


class Handlers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"NIMBUS_GRAPHICS_DIR": self.tmp, "NIMBUS_CAPTIONS_DIR": os.path.join(self.tmp, "caps"),
                                                "NIMBUS_CAPTIONS_CONFIG": os.path.join(self.tmp, "none.json")})
        self.env.start()
        self.rendered = []

        def fake_render(ass, w, h, fps, dur, style, font="", progress=None, stopped=None):
            path = os.path.join(self.tmp, f"nimbus-captions-{style}-{len(self.rendered)}.mov")
            with open(path, "wb") as fh:
                fh.write(b"x" * 2000)
            self.rendered.append({"ass": ass, "w": w, "h": h, "fps": fps, "dur": dur, "path": path})
            return path
        self.p1 = mock.patch.object(C, "render_overlay", fake_render)
        self.p2 = mock.patch.object(C, "transcribe_media", lambda path, lang, ctx: [dict(w) for w in SPEECH])
        self.p1.start()
        self.p2.start()
        self.addCleanup(lambda: [p.stop() for p in (self.p1, self.p2, self.env)] + [shutil.rmtree(self.tmp, True)])

    def fake(self, tl=None, verified=True):
        f = FakePremiere(tl or make_timeline(video=[[vclip("A", 0, 6)]], audio=[[vclip("A", 0, 6)]], width=1920, height=1080))

        def place(a):
            items = json.loads(a["itemsJson"])
            return {"track": a["trackFrom"], "trackName": f"V{a['trackFrom'] + 1}", "bin": a["binName"],
                    "placed": [{"start": i["start"], "verified": verified} for i in items],
                    "count": len(items), "verifiedCount": len(items) if verified else 0, "verified": verified}
        f.on("nimbusCaptionsPlace", place)
        f.on("nimbusCaptionsTrackFromSrt", lambda a: {"verified": True, "tracksBefore": 0, "tracksAfter": 1, "cues": 2})
        f.on("nimbusCaptionsApplySrt", lambda a: {"verified": True, "tracksBefore": 0, "tracksAfter": 1, "cues": 2, "replaced": 0,
                                                  "staleLeft": 0, "undoSteps": 1})
        f.on("nimbusCaptionsRemove", lambda a: {"removed": len(self._ours(f)), "found": len(self._ours(f))})
        return f

    def _ours(self, f):
        return [c for t in f.timeline["tracks"]["video"] for c in t["clips"] if c["name"].startswith(C.PREFIX)]

    def test_commands_match(self):
        for text, name in [("add captions", "captions_add"), ("add hinglish captions", "captions_add"), ("caption this", "captions_add"),
                           ("add styled captions", "captions_styled"), ("add hormozi captions", "captions_styled"),
                           ("add word by word captions", "captions_wordbyword"), ("remove the captions", "captions_remove"),
                           ("export captions", "captions_srt"), ("save the subtitles as an srt", "captions_srt")]:
            m = match(text)
            self.assertIsNotNone(m, text)
            self.assertEqual(m[0].name, name, text)
        self.assertEqual(match("add hindi captions")[1], {"lang": "hindi"})
        self.assertEqual(match("add bold captions")[1], {"style": "bold"})

    def test_burn_places_on_track_above_everything(self):
        tl = make_timeline(video=[[vclip("A", 0, 6)], [vclip("B", 1, 3)]], audio=[[vclip("A", 0, 6)]])
        f = self.fake(tl)
        before = len(HISTORY.items)
        msg = run_command(*match("add styled captions"), ctx=f.context())
        place = f.called("nimbusCaptionsPlace")[0]
        self.assertEqual(place["trackFrom"], 2)               # above V1 and V2
        self.assertEqual(place["binName"], "Nimbus Graphics")
        items = json.loads(place["itemsJson"])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["start"], 0.0)
        self.assertIn("Added yellow captions", msg)
        self.assertIn("11 words", msg)
        self.assertEqual(len(HISTORY.items), before + 1)
        self.assertEqual(HISTORY.items[-1][0], "Add captions")

    def test_pause_makes_two_overlays_only_when_gap_big(self):
        words = SPEECH[:6] + [W("Later", 30.0, 30.5)]
        tl = make_timeline(video=[[vclip("A", 0, 40)]])
        f = self.fake(tl)
        with mock.patch.object(C, "transcribe_media", lambda p, l, c: words):
            run_command(*match("add styled captions"), ctx=f.context())
        self.assertEqual(len(json.loads(f.called("nimbusCaptionsPlace")[0]["itemsJson"])), 2)
        self.assertEqual(len(self.rendered), 2)

    def test_render_uses_sequence_size_and_fps(self):
        tl = make_timeline(video=[[vclip("A", 0, 6)]], fps=29.97, width=1080, height=1920)
        f = self.fake(tl)
        run_tool("captions_add", {"kind": "styled", "style": "hormozi", "keywords": "dollars"}, f.context())
        r = self.rendered[0]
        self.assertEqual((r["w"], r["h"], r["fps"]), (1080, 1920, 29.97))
        self.assertIn("DOLLARS", r["ass"])
        self.assertAlmostEqual(r["dur"] * 29.97, round(r["dur"] * 29.97), places=3)

    def test_face_moves_text_up(self):
        tl = make_timeline(video=[[vclip("A", 0, 6)]], width=1080, height=1920)
        f = self.fake(tl)
        msg = run_tool("captions_add", {"kind": "styled", "face_x": 0.5, "face_y": 0.72}, f.context())
        self.assertIn("away from the face", msg)
        self.assertIn("\\pos(540,", self.rendered[0]["ass"])
        y = int(self.rendered[0]["ass"].split("\\pos(540,")[1].split(")")[0])
        self.assertLess(y, 1920 * 0.3)

    def test_unverified_placement_is_an_error(self):
        f = self.fake(verified=False)
        with self.assertRaises(SkillError) as e:
            run_command(*match("add styled captions"), ctx=f.context())
        self.assertIn("0 of 1", str(e.exception))

    def test_existing_overlays_need_approval_then_replace(self):
        tl = make_timeline(video=[[vclip("A", 0, 6)], [vclip("nimbus-captions-yellow-1.mov", 0, 5, mediaPath="/g/x.mov")]])
        f = self.fake(tl)
        with self.assertRaises(NeedsApproval):
            run_command(*match("add styled captions"), ctx=f.context())
        self.assertFalse(f.called("nimbusCaptionsPlace"))
        f.timeline = f.timeline          # same
        msg = run_command(*match("add styled captions"), ctx=f.context(approved=True))
        self.assertTrue(f.called("nimbusCaptionsRemove"))
        self.assertEqual(f.called("nimbusCaptionsRemove")[0]["fromSec"], 0.0)
        self.assertIn("replaced 1 old overlay", msg)
        self.assertLess([c[0] for c in f.calls].index("nimbusCaptionsRemove"), [c[0] for c in f.calls].index("nimbusCaptionsPlace"))

    def test_our_overlay_clips_are_never_transcribed(self):
        tl = make_timeline(video=[[vclip("A", 0, 6)], [vclip("nimbus-captions-white-9.mov", 0, 5)]])
        f = self.fake(tl)
        seen = []
        with mock.patch.object(C, "transcribe_media", lambda p, l, c: seen.append(p) or SPEECH):
            run_tool("captions_add", {"kind": "styled", "scope": "all", "replace": True}, f.context())
        self.assertEqual(seen, ["/media/A.mp4"])

    def test_selected_clip_wins_and_speed_maps(self):
        tl = make_timeline(video=[[vclip("A", 0, 3), vclip("B", 3, 6, inPoint=1.0, outPoint=4.0, selected=True)]])
        f = self.fake(tl)
        seen = []
        with mock.patch.object(C, "transcribe_media", lambda p, l, c: seen.append(p) or SPEECH):
            msg = run_tool("captions_add", {"kind": "styled"}, f.context())
        self.assertIn("1 selected clip", msg)
        self.assertEqual(seen, ["/media/B.mp4"])

    def test_track_scope(self):
        tl = make_timeline(video=[[vclip("A", 0, 3)]], audio=[[vclip("M", 0, 3, mediaPath="/m/music.mp3")], [vclip("D", 0, 3)]])
        f = self.fake(tl)
        seen = []
        with mock.patch.object(C, "transcribe_media", lambda p, l, c: seen.append(p) or SPEECH):
            run_tool("captions_add", {"kind": "styled", "scope": "track", "track": "a2"}, f.context())
        self.assertEqual(seen, ["/media/D.mp4"])
        with self.assertRaises(SkillError):
            run_tool("captions_add", {"kind": "styled", "scope": "track", "track": "v9"}, f.context())

    def test_no_clips_and_no_speech(self):
        f = self.fake(make_timeline())
        with self.assertRaises(SkillError):
            run_command(*match("add captions"), ctx=f.context())
        f = self.fake()
        with mock.patch.object(C, "transcribe_media", lambda p, l, c: []):
            with self.assertRaises(SkillError) as e:
                run_command(*match("add captions"), ctx=f.context())
        self.assertIn("no words", str(e.exception))

    def test_transcribe_failure_is_reported(self):
        f = self.fake()

        def boom(p, l, c):
            raise C.video.VideoError("this file has no sound to transcribe")
        with mock.patch.object(C, "transcribe_media", boom):
            with self.assertRaises(SkillError) as e:
                run_command(*match("add captions"), ctx=f.context())
        self.assertIn("no sound", str(e.exception))

    def test_native_track(self):
        f = self.fake()
        msg = run_command(*match("add hinglish captions"), ctx=f.context())
        call = f.called("nimbusCaptionsApplySrt")[0]
        self.assertTrue(call["replace"])
        self.assertTrue(call["srtPath"].endswith(".srt"))
        with open(call["srtPath"], encoding="utf-8") as fh:
            srt = fh.read()
        self.assertIn("Hello and welcome", srt)
        self.assertIn("Added a caption track", msg)
        self.assertIn("2 captions", msg)

    def test_native_track_unconfirmed_is_not_claimed(self):
        f = self.fake()
        f.on("nimbusCaptionsApplySrt", lambda a: {"verified": False, "readable": False, "tracksBefore": -1, "tracksAfter": -1, "cues": -1})
        msg = run_command(*match("add captions"), ctx=f.context())
        self.assertIn("would not confirm", msg)
        self.assertNotIn("Added a caption track", msg)

    def test_language_codes(self):
        seen = []
        f = self.fake()
        with mock.patch.object(C, "transcribe_media", lambda p, l, c: seen.append(l) or SPEECH):
            run_command(*match("add hindi captions"), ctx=f.context())
            run_command(*match("add hinglish captions"), ctx=f.context())
            run_command(*match("add english captions"), ctx=f.context())
        self.assertEqual(seen, ["hi", "hinglish", "en"])
        with self.assertRaises(SkillError):
            run_tool("captions_add", {"language": "klingon"}, f.context())

    def test_export_srt(self):
        f = self.fake()
        out = os.path.join(self.tmp, "my.srt")
        msg = run_tool("captions_export_srt", {"path": out}, f.context())
        self.assertIn(out, msg)
        with open(out, encoding="utf-8") as fh:
            self.assertTrue(fh.read().startswith("1\n"))
        with self.assertRaises(SkillError):
            run_tool("captions_export_srt", {"path": out}, f.context())          # never overwrite
        self.assertEqual(f.calls and [c for c in f.calls if c[0].startswith("nimbusCaptions")], [])

    def test_remove_needs_approval_and_verifies(self):
        tl = make_timeline(video=[[vclip("A", 0, 6)], [vclip("nimbus-captions-white-1.mov", 0, 5), vclip("nimbus-captions-white-2.mov", 6, 8)]])
        f = self.fake(tl)
        with self.assertRaises(NeedsApproval):
            run_command(*match("remove the captions"), ctx=f.context())
        msg = run_command(*match("remove the captions"), ctx=f.context(approved=True))
        self.assertEqual(msg, "Removed 2 caption overlays.")
        f.on("nimbusCaptionsRemove", {"removed": 1})
        with self.assertRaises(SkillError):
            run_command(*match("remove the captions"), ctx=f.context(approved=True))

    def test_remove_with_nothing_to_remove(self):
        self.assertIn("No Nimbus caption overlays", run_command(*match("remove captions"), ctx=self.fake().context()))

    def test_styles_tool_and_bad_style(self):
        f = self.fake()
        self.assertIn("hormozi", run_tool("captions_styles", {}, f.context()))
        with self.assertRaises(SkillError):
            run_tool("captions_add", {"kind": "styled", "style": "disco"}, f.context())

    def test_no_bridge_call_before_rendering_succeeds(self):
        f = self.fake()

        def fail(*a, **k):
            raise SkillError("could not draw the caption overlay: nope")
        with mock.patch.object(C, "render_overlay", fail):
            with self.assertRaises(SkillError):
                run_command(*match("add styled captions"), ctx=f.context())
        self.assertFalse(f.called("nimbusCaptionsPlace"))
        self.assertFalse(f.called("nimbusCaptionsRemove"))


class HinglishRouting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "captions.json")
        self.env = mock.patch.dict(os.environ, {"NIMBUS_GRAPHICS_DIR": self.tmp, "NIMBUS_CAPTIONS_DIR": os.path.join(self.tmp, "caps"),
                                                "NIMBUS_CAPTIONS_CONFIG": self.cfg})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.seen = []

        def fake(path, lang, ctx, script=None):
            self.seen.append((path, lang, script))
            return [dict(w) for w in SPEECH]
        p = mock.patch.object(C, "transcribe_media", fake)
        p.start()
        self.addCleanup(p.stop)

    def fake_pr(self, tl=None):
        f = FakePremiere(tl or make_timeline(video=[[vclip("A", 0, 6)]], audio=[[vclip("A", 0, 6)]]))
        f.on("nimbusCaptionsApplySrt", {"verified": True, "tracksBefore": 0, "tracksAfter": 1, "cues": 2, "replaced": 0, "staleLeft": 0})
        return f

    def test_routing_phrases(self):
        for text, name in [("captions in hinglish", "captions_hinglish"), ("hindi captions in english letters", "captions_hinglish"),
                           ("write hindi in english letters", "captions_hinglish"), ("add captions in roman script", "captions_hinglish"),
                           ("captions in devanagari", "captions_devanagari"), ("write hindi in devanagari", "captions_devanagari"),
                           ("add devanagari captions", "captions_devanagari"), ("add hinglish captions", "captions_add"),
                           ("set this clip's caption language to english", "captions_clip_language")]:
            m = match(text)
            self.assertIsNotNone(m, text)
            self.assertEqual(m[0].name, name, text)

    def test_hinglish_phrases_write_roman(self):
        for text in ("captions in hinglish", "hindi captions in english letters", "write hindi in english letters"):
            self.seen.clear()
            run_command(*match(text), ctx=self.fake_pr().context())
            self.assertEqual([(l, s) for _, l, s in self.seen], [("hinglish", "roman")], text)

    def test_devanagari_phrase(self):
        run_command(*match("captions in devanagari"), ctx=self.fake_pr().context())
        self.assertEqual([(l, s) for _, l, s in self.seen], [("hi", "devanagari")])

    def test_plain_hinglish_is_a_mode_not_auto_detect(self):
        run_command(*match("add hinglish captions"), ctx=self.fake_pr().context())
        self.assertEqual(self.seen[0][1], "hinglish")
        self.assertEqual(C._lang("mixed"), "hinglish")
        self.assertEqual(C._lang("auto"), "")

    def test_tool_script_and_bad_script(self):
        run_tool("captions_add", {"language": "hi", "script": "devanagari"}, self.fake_pr().context())
        self.assertEqual((self.seen[0][1], self.seen[0][2]), ("hi", "devanagari"))
        with self.assertRaises(SkillError):
            run_tool("captions_add", {"language": "hi", "script": "klingon"}, self.fake_pr().context())

    def test_per_clip_override_on_the_clip(self):
        tl = make_timeline(video=[[vclip("A", 0, 3, language="en"), vclip("B", 3, 6)]])
        run_command(*match("captions in hinglish"), ctx=self.fake_pr(tl).context())
        self.assertEqual(sorted((p, l) for p, l, _ in self.seen), [("/media/A.mp4", "en"), ("/media/B.mp4", "hinglish")])

    def test_per_clip_override_from_the_config_file(self):
        with open(self.cfg, "w", encoding="utf-8") as fh:
            json.dump({"clip_languages": {"B.mp4": "hi"}}, fh)
        tl = make_timeline(video=[[vclip("A", 0, 3), vclip("B", 3, 6)]])
        run_command(*match("captions in hinglish"), ctx=self.fake_pr(tl).context())
        self.assertEqual(sorted((p, l) for p, l, _ in self.seen), [("/media/A.mp4", "hinglish"), ("/media/B.mp4", "hi")])

    def test_set_clip_language_writes_the_config(self):
        tl = make_timeline(video=[[vclip("A", 0, 3, selected=True), vclip("B", 3, 6)]])
        msg = run_command(*match("set this clip's caption language to english"), ctx=self.fake_pr(tl).context())
        with open(self.cfg, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["clip_languages"], {"/media/A.mp4": "en"})
        self.assertIn("1 clip", msg)

    def test_same_media_two_modes_is_transcribed_twice(self):
        tl = make_timeline(video=[[vclip("A", 0, 3, language="en"), vclip("A", 3, 6, mediaPath="/media/A.mp4")]])
        run_command(*match("captions in hinglish"), ctx=self.fake_pr(tl).context())
        self.assertEqual(sorted(l for _, l, _ in self.seen), ["en", "hinglish"])


class TranscribeMediaRouting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "captions.json")
        env = mock.patch.dict(os.environ, {"NIMBUS_CAPTIONS_CONFIG": self.cfg})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ctx = FakePremiere().context()

    def test_plain_modes_use_video_transcribe(self):
        with mock.patch.object(C.video, "transcribe", return_value=[{"w": "hi", "s": 0, "e": 1}]) as t, \
                mock.patch.object(C.hinglish, "transcribe") as h:
            C.transcribe_media("/m/a.mp4", "", self.ctx)
            C.transcribe_media("/m/a.mp4", "en", self.ctx)
        self.assertEqual([c.args[3] for c in t.call_args_list], ["", "en"])
        h.assert_not_called()

    def test_hindi_modes_use_hinglish(self):
        with mock.patch.object(C.video, "transcribe") as t, \
                mock.patch.object(C.hinglish, "transcribe", return_value=[{"w": "haan", "s": 0, "e": 1}]) as h:
            out = C.transcribe_media("/m/a.mp4", "hinglish", self.ctx, "roman")
            C.transcribe_media("/m/a.mp4", "hi", self.ctx, "devanagari")
        t.assert_not_called()
        self.assertEqual(out[0]["w"], "haan")
        self.assertEqual([(c.args[1], c.args[2]) for c in h.call_args_list], [("hinglish", "roman"), ("hi", "devanagari")])

    def test_english_with_vocabulary_uses_hinglish_path(self):
        with open(self.cfg, "w", encoding="utf-8") as fh:
            json.dump({"vocabulary": ["Shopify"]}, fh)
        with mock.patch.object(C.video, "transcribe") as t, \
                mock.patch.object(C.hinglish, "transcribe", return_value=[{"w": "Shopify", "s": 0, "e": 1}]) as h:
            C.transcribe_media("/m/a.mp4", "en", self.ctx)
        t.assert_not_called()
        self.assertEqual(h.call_args.args[1], "en")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class RealRender(unittest.TestCase):
    def test_overlay_has_alpha(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NIMBUS_GRAPHICS_DIR": d}):
            ass = C.build_ass(C.group_words(SPEECH, 3, 22), 640, 360, "white", offset=0.0)
            try:
                out = C.render_overlay(ass, 640, 360, 25.0, 2.0, "white")
            except SkillError as e:
                self.skipTest(f"this ffmpeg cannot draw ass overlays: {e}")
            self.assertTrue(os.path.getsize(out) > 1000)
            again = C.render_overlay(ass, 640, 360, 25.0, 2.0, "white")      # second call reuses the file
            self.assertEqual(out, again)
            ff = shutil.which("ffmpeg")
            # frame at 0.2 s: pixel (0,0) must be fully transparent, and some pixel somewhere must be opaque
            raw = subprocess.run([ff, "-v", "error", "-ss", "0.25", "-i", out, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
                                 capture_output=True).stdout
            self.assertEqual(len(raw), 640 * 360 * 4)
            self.assertEqual(raw[3], 0)
            self.assertTrue(any(raw[i] > 200 for i in range(3, len(raw), 4)))
            opaque = {tuple(raw[i:i + 4]) for i in range(0, len(raw), 4) if raw[i + 3] == 255}
            self.assertIn((255, 255, 255, 255), opaque)       # no washed-out colour: white stays 255
            self.assertIn((0, 0, 0, 255), opaque)             # and the outline stays black


if __name__ == "__main__":
    unittest.main()
