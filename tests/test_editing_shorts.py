"""Shorts skill: highlight picking, range parsing and naming without Premiere, then handlers against FakePremiere."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import shorts as S  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def speak(text, start, wps=2.8, gap_after=0.8):
    """Words for one spoken passage starting at `start`. Returns (words, end_time)."""
    out, t = [], start
    for w in text.split():
        d = 1.0 / wps
        out.append({"w": w, "s": round(t, 3), "e": round(t + d * 0.9, 3)})
        t += d
    return out, t + gap_after


def talk(parts, start=0.0):
    """parts: list of sentences. Words laid back to back with a pause between sentences."""
    words, t = [], start
    for p in parts:
        w, t = speak(p, t)
        words += w
    return words, t


FILLER = "We keep going through the details of the project and look at how things are normally organised across the studio floor today."
HOOK = "Here is the biggest mistake that editors make when they start out in this business?"
BODY = ["They cut on every single beat of the music and nothing else matters to them at all.",
        "The result is a video that feels busy and tired by the end of the first minute.",
        "What you should do instead is let the picture breathe and cut on the action.",
        "Once you see it you can never go back to the old way of doing things.",
        "That is the whole secret and it is free!"]


def sample_transcript():
    parts = [FILLER] * 6 + [HOOK] + BODY + [FILLER] * 8
    return talk(parts)


class Pure(unittest.TestCase):
    def test_parse_time(self):
        self.assertEqual(S.parse_time("90"), 90)
        self.assertEqual(S.parse_time("1:30"), 90)
        self.assertEqual(S.parse_time("01:02:03"), 3723)
        self.assertEqual(S.parse_time("1m30s"), 90)
        self.assertEqual(S.parse_time("45s"), 45)
        self.assertEqual(S.parse_time(12.5), 12.5)
        with self.assertRaises(ValueError):
            S.parse_time("soon")

    def test_fmt_time(self):
        self.assertEqual(S.fmt_time(75), "1:15")
        self.assertEqual(S.fmt_time(3725), "1:02:05")

    def test_ratio(self):
        self.assertEqual(S.parse_ratio("9:16")[2:], (1080, 1920))
        self.assertEqual(S.parse_ratio("4:5")[2:], (1080, 1350))
        self.assertEqual(S.parse_ratio("1:1")[2:], (1080, 1080))
        self.assertEqual(S.parse_ratio("16:9")[2:], (1920, 1080))
        with self.assertRaises(SkillError):
            S.parse_ratio("tall")

    def test_snap(self):
        self.assertAlmostEqual(S.snap(1.01, 25, "floor"), 1.0)
        self.assertAlmostEqual(S.snap(1.01, 25, "ceil"), 1.04)
        self.assertAlmostEqual(S.snap(1.04, 25, "ceil"), 1.04)       # already on the grid
        self.assertAlmostEqual(S.snap(10.0, 29.97, "floor") * 29.97, round(10.0 * 29.97 - 0.5), delta=1.01)

    def test_focus_center(self):
        # a picture wider than the frame, speaker on the left third: picture slides right so they are central
        c = S.focus_center(1080, 3413, 0.3)
        self.assertGreater(c, 540)
        self.assertLessEqual(c, 3413 / 2)
        self.assertEqual(S.focus_center(1080, 3413, 0.5), 540)
        self.assertEqual(S.focus_center(1080, 3413, 0.0), 3413 / 2)    # clamped: no black edge
        self.assertEqual(S.focus_center(1080, 3413, 1.0), 1080 - 3413 / 2)
        self.assertEqual(S.focus_center(1080, 900, 0.1), 540)          # smaller than the frame: stays centred

    def test_normalize_ranges(self):
        r = S.normalize_ranges([[10, 40], {"start": "1:00", "end": "1:30", "title": "Two"}, "2:00-2:45"], 300, 30)
        self.assertEqual([(x["start"], x["end"]) for x in r], [(10, 40), (60, 90), (120, 165)])
        self.assertEqual(r[1]["title"], "Two")
        self.assertEqual(S.normalize_ranges("[[5, 25]]", 100, 30)[0]["end"], 25)
        self.assertEqual(S.normalize_ranges([5, 25], 100, 30)[0]["start"], 5)       # one bare pair
        r = S.normalize_ranges([[290, 400]], 300, 30)                                # clipped to the end
        self.assertEqual(r[0]["end"], 300)
        for bad, why in (([[40, 10]], "before it starts"), ([[1, 2]], "under"), ([[0, 250]], "at most"),
                         ([[400, 450]], "after the end"), (["abc"], "not a start and end"), ([], "no ranges")):
            with self.assertRaises(SkillError, msg=str(bad)) as cm:
                S.normalize_ranges(bad, 300, 30)
            self.assertIn(why, str(cm.exception))

    def test_short_name(self):
        self.assertEqual(S.short_name("Interview", 2, "Why editors quit"), "Interview - Short 02 - Why editors quit")
        self.assertEqual(S.short_name("A/B:C", 1), "ABC - Short 01")
        self.assertLessEqual(len(S.short_name("x" * 200, 1, "y" * 50)), 90)

    def test_pick_preset(self):
        paths = ["/p/systempresets/Match Source - High bitrate.epr", "/p/systempresets/Match Source - Medium bitrate.epr",
                 "/p/systempresets/YouTube 1080p Full HD.epr", "/u/Presets/My Shorts.epr"]
        self.assertTrue(S.pick_preset(paths).endswith("High bitrate.epr"))
        self.assertTrue(S.pick_preset(paths, "youtube 1080p").endswith("Full HD.epr"))
        self.assertTrue(S.pick_preset(paths, "my shorts").endswith("My Shorts.epr"))
        self.assertIsNone(S.pick_preset(paths, "prores"))
        self.assertIsNone(S.pick_preset([]))

    def test_resolve_preset(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "x.epr")
            open(f, "w").close()
            self.assertEqual(S.resolve_preset(f), f)
            with self.assertRaises(SkillError):
                S.resolve_preset(os.path.join(d, "missing.epr"))
        orig = S.find_presets
        S.find_presets = lambda: []
        try:
            with self.assertRaises(SkillError):
                S.resolve_preset(None)
        finally:
            S.find_presets = orig

    def test_build_transcript_maps_to_sequence_time(self):
        words = [{"w": "a", "s": 5.0, "e": 5.4}, {"w": "b", "s": 6.0, "e": 6.4}, {"w": "c", "s": 20.0, "e": 20.4}]
        clip = {"name": "A", "start": 100.0, "end": 108.0, "inPoint": 4.0, "outPoint": 12.0, "mediaPath": "/m/a.mp4",
                "speed": 2.0, "enabled": True}
        tl = {"tracks": {"video": [{"clips": [clip]}], "audio": []}}
        out = S.build_transcript(tl, {"/m/a.mp4": words})
        self.assertEqual([w["w"] for w in out], ["a", "b"])            # "c" is outside the trimmed range
        self.assertAlmostEqual(out[0]["s"], 100.5)                       # (5-4)/2 after the clip start
        self.assertAlmostEqual(out[1]["s"], 101.0)

    def test_build_transcript_no_doubled_words_on_overlap(self):
        words = [{"w": "x", "s": 1.0, "e": 1.3}]
        c1 = {"name": "A", "start": 0, "end": 10, "inPoint": 0, "outPoint": 10, "mediaPath": "/m/a.mp4", "index": 0}
        c2 = {"name": "A2", "start": 0, "end": 10, "inPoint": 0, "outPoint": 10, "mediaPath": "/m/a.mp4", "index": 1}
        tl = {"tracks": {"video": [{"clips": [c1]}, {"clips": [c2]}], "audio": []}}
        self.assertEqual(len(S.build_transcript(tl, {"/m/a.mp4": words})), 1)

    def test_split_sentences(self):
        words, _ = talk(["Hello there my friend.", "This is another one", "and it has no full stop"])
        sents = S.split_sentences(words)
        self.assertEqual(len(sents), 3)
        self.assertEqual(sents[0]["text"], "Hello there my friend.")

    def test_split_run_on(self):
        words, _ = speak(" ".join(["word"] * 80), 0, wps=3.0)     # 26 s with no pause at all
        for i in (40,):
            words[i]["s"] += 0.5
            words[i]["e"] += 0.5
        for w in words[41:]:
            w["s"] += 0.5
            w["e"] += 0.5
        sents = S.split_sentences(words)
        self.assertGreaterEqual(len(sents), 2)
        self.assertTrue(all(s["e"] - s["s"] <= 18.0 for s in sents))

    def test_hook_beats_filler(self):
        words, _ = sample_transcript()
        c = S.pick_highlights(words, 1)[0]
        hook_start = next(w["s"] for w in words if w["w"] == "Here")
        self.assertAlmostEqual(c.start, hook_start, delta=0.01)
        self.assertGreaterEqual(c.seconds, 20)
        self.assertLessEqual(c.seconds, 60)
        self.assertIn("strong opening line", c.reasons)
        self.assertTrue(c.title.startswith("Here is the biggest"))

    def test_self_contained_penalty(self):
        sents = S.split_sentences(talk(["But that is why it matters so much to all of us here today.",
                                         "Here is the thing that nobody tells you about editing.",
                                         "Cut on action and the rest follows."])[0])
        mid, _ = S.score_window(sents, 0, 2)
        clean, why = S.score_window(sents, 1, 2)
        self.assertLess(mid, clean + 3.5)       # starting with 'But' is penalised
        self.assertIn("starts mid-thought", S.score_window(sents, 0, 2)[1])
        self.assertNotIn("starts mid-thought", why)

    def test_count_and_no_overlap(self):
        words, _ = talk([HOOK] + BODY + [FILLER] * 6 + [HOOK] + BODY + [FILLER] * 6 + [HOOK] + BODY)
        picks = S.pick_highlights(words, 3, 20, 45)
        self.assertEqual(len(picks), 3)
        for a, b in zip(picks, picks[1:]):
            self.assertLess(a.end, b.start)
            self.assertGreaterEqual(b.start - a.end, 2.0)
        self.assertEqual(picks, sorted(picks, key=lambda c: c.start))

    def test_window_respects_limits_and_region(self):
        words, _ = sample_transcript()
        for c in S.pick_highlights(words, 4, 15, 30):
            self.assertTrue(15 <= c.seconds <= 30, c)
        picks = S.pick_highlights(words, 2, 15, 30, lo=0, hi=20)
        self.assertTrue(all(c.end <= 20.01 for c in picks))
        self.assertEqual(S.pick_highlights([], 3), [])
        with self.assertRaises(SkillError):
            S.pick_highlights(words, 1, 60, 20)

    def test_pad_range_stays_between_neighbours(self):
        words, _ = sample_transcript()
        c = S.pick_highlights(words, 1)[0]
        a, b = S.pad_range(c, words, 1000.0, 25.0)
        self.assertLessEqual(a, c.start)
        self.assertGreaterEqual(b, c.end)
        before = max(w["e"] for w in words if w["e"] <= c.start)
        self.assertGreater(a, before - 1e-6)          # never swallows the previous word
        after = min(w["s"] for w in words if w["s"] >= c.end)
        self.assertLess(b, after + 1e-6)
        self.assertAlmostEqual(a * 25, round(a * 25), places=6)
        self.assertAlmostEqual(b * 25, round(b * 25), places=6)


# ================================================================ handlers against FakePremiere

def make_fake(timeline, record=None):
    """A fake Premiere: shorts get ids, names and the sizes asked for; markers, export and open are recorded."""
    f = FakePremiere(timeline)
    state = {"n": 0, "sequences": {}}

    def make(a):
        spec = json.loads(a["specJson"])
        state["n"] += 1
        sid = f"short-{state['n']}"
        row = {"id": sid, "name": spec["name"], "index": state["n"], "width": spec["width"] or 1920,
               "height": spec["height"] or 1080, "seconds": spec["end"] - spec["start"], "start": spec["start"],
               "end": spec["end"], "scaled": 1 if spec["width"] else 0, "skipped": 0, "pictures": 1, "undoSteps": 3,
               "problems": [], "restoredInOut": True, "verified": True}
        state["sequences"][sid] = row
        return row

    f.on("nimbusShortsMake", make)
    f.on("nimbusShortsOpen", lambda a: {"id": a["id"], "verified": True})
    f.on("nimbusShortsMarkerRanges", {"ranges": [{"start": 30.0, "end": 70.0, "name": "Story", "comment": ""},
                                                 {"start": 100.0, "end": 130.0, "name": "", "comment": ""}]})
    f.on("addSequenceMarker", lambda a: {"verified": True})
    f.on("nimbusShortsQueue", lambda a: {"queued": len(json.loads(a["specJson"])["ids"]), "jobs": [], "started": False,
                                         "problems": [], "verified": True})
    f.state = state
    return f


def long_tl(**kw):
    words, end = sample_transcript()
    tl = make_timeline(video=[[("Talk", 0, end)]], audio=[[("Talk", 0, end)]], fps=25.0, **kw)
    tl["tracks"]["video"][0]["clips"][0]["mediaPath"] = "/media/talk.mp4"
    return tl, words


class Handlers(unittest.TestCase):
    def setUp(self):
        self.orig = S._transcribe
        self.tl, self.words = long_tl()
        S._transcribe = lambda path, ctx: [dict(w) for w in self.words]
        HISTORY.items.clear()

    def tearDown(self):
        S._transcribe = self.orig

    def test_registered(self):
        for t in ("shorts_make", "shorts_find"):
            self.assertIn(t, editing.TOOLS if hasattr(editing, "TOOLS") else __import__("editing.core", fromlist=["TOOLS"]).TOOLS)
        from editing.core import COMMANDS
        for c in COMMANDS:
            if c.module.endswith("shorts"):
                self.assertTrue(len(c.examples) >= 2, c.name)

    def test_examples_match_their_own_command(self):
        from editing.core import COMMANDS
        for c in [c for c in COMMANDS if c.module.endswith("shorts")]:
            for ex in c.examples:
                m = match(ex)
                self.assertTrue(m and m[0].name == c.name, f"{ex!r} -> {m and m[0].name} (wanted {c.name})")

    def test_make_with_ranges_single_needs_no_approval(self):
        f = make_fake(self.tl)
        out = run_tool("shorts_make", {"ranges": [{"start": 10, "end": 40, "title": "Intro talk"}]}, ctx=f.context())
        self.assertTrue(out["verified"])
        self.assertIn("Made 1 vertical short", out["message"])
        spec = json.loads(f.called("nimbusShortsMake")[0]["specJson"])
        self.assertEqual((spec["width"], spec["height"]), (1080, 1920))
        self.assertEqual(spec["name"], "Sequence 01 - Short 01 - Intro talk")
        self.assertEqual(spec["sourceId"], "seq-1")
        self.assertEqual(HISTORY.items[-1][0], "Make vertical shorts")
        self.assertEqual(HISTORY.items[-1][1], 3)

    def test_many_need_approval_then_one_round_trip(self):
        f = make_fake(self.tl)
        with self.assertRaises(NeedsApproval) as cm:
            run_tool("shorts_make", {"ranges": [[10, 40], [50, 80]]}, ctx=f.context())
        self.assertIn("2 vertical shorts", cm.exception.summary)
        self.assertEqual(len(f.called("nimbusShortsMake")), 0)       # nothing happened before the yes
        out = run_tool("shorts_make", {"ranges": [[10, 40], [50, 80]]}, ctx=f.context(approved=True))
        self.assertEqual(len(f.called("nimbusShortsMake")), 2)
        self.assertEqual(len(f.called("nimbusBatch")), 1)           # one trip for both
        self.assertEqual(HISTORY.items[-1][1], 6)
        self.assertIn("Short 02", out["message"])

    def test_auto_pick_from_transcript(self):
        f = make_fake(self.tl)
        out = run_tool("shorts_make", {"count": 1}, ctx=f.context())
        self.assertEqual(len(out["shorts"]), 1)
        self.assertIn("Picked from the transcript", out["message"])
        spec = json.loads(f.called("nimbusShortsMake")[0]["specJson"])
        hook = next(w["s"] for w in self.words if w["w"] == "Here")
        self.assertLessEqual(spec["start"], hook)
        self.assertGreater(spec["start"], hook - 1.0)
        self.assertTrue(spec["name"].startswith("Sequence 01 - Short 01 - Here is the biggest"))

    def test_source_markers(self):
        f = make_fake(self.tl)
        out = run_tool("shorts_make", {"source": "markers"}, ctx=f.context(approved=True))
        specs = [json.loads(a["specJson"]) for a in f.called("nimbusShortsMake")]
        self.assertEqual([(s["start"], s["end"]) for s in specs], [(30, 70), (100, 130)])
        self.assertIn("Short 01 - Story", specs[0]["name"])
        self.assertIn("Made 2", out["message"])

    def test_source_inout(self):
        tl = dict(self.tl, inPoint=20.0, outPoint=55.0)
        f = make_fake(tl)
        run_tool("shorts_make", {"source": "inout"}, ctx=f.context())
        s = json.loads(f.called("nimbusShortsMake")[0]["specJson"])
        self.assertEqual((s["start"], s["end"]), (20.0, 55.0))
        f2 = make_fake(self.tl)                              # no in/out set: says so
        with self.assertRaises(SkillError) as cm:
            run_tool("shorts_make", {"source": "inout"}, ctx=f2.context())
        self.assertIn("in point", str(cm.exception))

    def test_focus_and_ratio_and_name(self):
        f = make_fake(self.tl)
        out = run_tool("shorts_make", {"ranges": [[10, 40]], "focus": 0.3, "ratio": "4:5", "name": "Podcast"}, ctx=f.context())
        s = json.loads(f.called("nimbusShortsMake")[0]["specJson"])
        self.assertEqual((s["width"], s["height"], s["focus"]), (1080, 1350, 0.3))
        self.assertTrue(s["name"].startswith("Podcast - Short 01"))
        self.assertIn("shifted toward the speaker", out["message"])
        with self.assertRaises(SkillError):
            run_tool("shorts_make", {"ranges": [[10, 40]], "focus": 2}, ctx=make_fake(self.tl).context())

    def test_already_vertical_refused(self):
        tl = dict(self.tl, width=1080, height=1920)
        with self.assertRaises(SkillError) as cm:
            run_tool("shorts_make", {"ranges": [[10, 40]]}, ctx=make_fake(tl).context())
        self.assertIn("already", str(cm.exception))

    def test_export_needs_approval_and_queues(self):
        f = make_fake(self.tl)
        with tempfile.TemporaryDirectory() as d:
            preset = os.path.join(d, "Match Source.epr")
            open(preset, "w").close()
            args = {"ranges": [[10, 40]], "export": True, "preset": preset, "output_dir": d + "/out"}
            with self.assertRaises(NeedsApproval) as cm:
                run_tool("shorts_make", args, ctx=f.context())
            self.assertTrue(any("Media Encoder" in x for x in cm.exception.details))
            self.assertEqual(f.called("nimbusShortsMake"), [])
            out = run_tool("shorts_make", args, ctx=f.context(approved=True))
        q = json.loads(f.called("nimbusShortsQueue")[0]["specJson"])
        self.assertEqual(q["ids"], ["short-1"])
        self.assertEqual(q["outputDir"], d + "/out")
        self.assertIn("Queued 1 in Media Encoder", out["message"])
        self.assertIn("not rendering", out["message"])

    def test_export_without_preset_fails_before_making_anything(self):
        f = make_fake(self.tl)
        orig = S.find_presets
        S.find_presets = lambda: []
        try:
            with self.assertRaises(SkillError):
                run_tool("shorts_make", {"ranges": [[10, 40]], "export": True}, ctx=f.context(approved=True))
        finally:
            S.find_presets = orig
        self.assertEqual(f.called("nimbusShortsMake"), [])

    def test_partial_failure_is_reported_not_hidden(self):
        f = make_fake(self.tl)
        good = f.handlers["nimbusShortsMake"]
        calls = {"n": 0}

        def flaky(a):
            calls["n"] += 1
            if calls["n"] == 2:
                raise SkillError("Premiere did not create the copy")
            return good(a)

        f.on("nimbusShortsMake", flaky)
        out = run_tool("shorts_make", {"ranges": [[10, 40], [50, 80], [90, 120]]}, ctx=f.context(approved=True))
        self.assertEqual(len(out["shorts"]), 2)
        self.assertFalse(out["verified"])
        self.assertIn("Failed:", out["message"])
        self.assertIn("did not create the copy", out["message"])

    def test_all_fail_raises(self):
        f = make_fake(self.tl)

        def boom(a):
            raise SkillError("no")
        f.on("nimbusShortsMake", boom)
        with self.assertRaises(SkillError) as cm:
            run_tool("shorts_make", {"ranges": [[10, 40]]}, ctx=f.context())
        self.assertIn("could not make any short", str(cm.exception))

    def test_problems_are_surfaced(self):
        f = make_fake(self.tl)
        base = f.handlers["nimbusShortsMake"]
        f.on("nimbusShortsMake", lambda a: dict(base(a), problems=["V1 Talk: scale is animated, left as it was"], verified=True))
        out = run_tool("shorts_make", {"ranges": [[10, 40]]}, ctx=f.context())
        self.assertIn("Check:", out["message"])
        self.assertFalse(out["verified"])

    def test_auto_reframe_replaces_temp_copy(self):
        f = make_fake(self.tl)
        f.on("autoReframeSequence", lambda a: {"verified": True, "sequenceID": "final-1", "sequenceName": json.loads(a["paramsJson"])["newName"],
                                               "frameSizeHorizontal": 1080, "frameSizeVertical": 1920})
        f.on("nimbusShortsDeleteTemp", lambda a: {"deleted": True, "verified": True})
        out = run_tool("shorts_make", {"ranges": [[10, 40]], "reframe": "auto"}, ctx=f.context())
        spec = json.loads(f.called("nimbusShortsMake")[0]["specJson"])
        self.assertEqual((spec["width"], spec["height"]), (0, 0))          # the temp copy keeps the wide frame
        self.assertIn(S.TEMP_TAG, spec["name"])
        ar = json.loads(f.called("autoReframeSequence")[0]["paramsJson"])
        self.assertEqual((ar["numerator"], ar["denominator"], ar["sourceSequenceID"]), (9, 16, "short-1"))
        self.assertNotIn(S.TEMP_TAG, ar["newName"])
        self.assertEqual(f.called("nimbusShortsDeleteTemp")[0]["id"], "short-1")
        self.assertEqual(out["shorts"][0]["id"], "final-1")
        self.assertTrue(out["verified"])

    def test_auto_reframe_falls_back_to_centre_crop(self):
        f = make_fake(self.tl)
        from editing.core import SkillError as SE

        def nope(a):
            raise SE("autoReframeSequence is not supported in this Premiere Pro version")
        f.on("autoReframeSequence", nope)
        f.on("nimbusShortsRename", lambda a: {"name": a["newName"], "verified": True})
        f.on("nimbusShortsReshape", lambda a: {"id": "short-1", "name": "Sequence 01 - Short 01", "width": 1080, "height": 1920,
                                               "scaled": 2, "skipped": 0, "undoSteps": 5, "problems": [], "verified": True})
        out = run_tool("shorts_make", {"ranges": [[10, 40]], "reframe": "auto"}, ctx=f.context())
        self.assertIn("Auto Reframe was not used", out["message"])
        self.assertEqual(out["shorts"][0]["width"], 1080)
        self.assertFalse(out["verified"])                     # honest: the requested method was not what ran

    def test_find_suggests_and_marks(self):
        f = make_fake(self.tl)
        out = run_tool("shorts_find", {"count": 2}, ctx=f.context())
        self.assertIn("Found", out["message"])
        self.assertEqual(f.called("addSequenceMarker"), [])           # suggestion only changes nothing
        out = run_tool("shorts_find", {"count": 1, "mark": True}, ctx=f.context())
        m = f.called("addSequenceMarker")[0]
        self.assertGreater(m["duration"], 19)
        self.assertEqual(m["color"], 4)
        self.assertIn("Marked 1 of 1", out["message"])
        self.assertEqual(HISTORY.items[-1][0], "Mark highlights")

    def test_no_speech_message(self):
        S._transcribe = lambda path, ctx: [{"w": "hi", "s": 1.0, "e": 1.2}]
        with self.assertRaises(SkillError) as cm:
            run_tool("shorts_make", {"count": 1}, ctx=make_fake(self.tl).context())
        self.assertIn("hardly any speech", str(cm.exception))

    def test_empty_sequence(self):
        with self.assertRaises(SkillError):
            run_tool("shorts_make", {"count": 1}, ctx=make_fake(make_timeline()).context())

    def test_instant_commands(self):
        f = make_fake(self.tl)
        c, slots = match("make 3 shorts")
        self.assertEqual(c.name, "shorts_make")
        with self.assertRaises(NeedsApproval):
            run_command(c, slots, ctx=f.context())
        msg = run_command(c, slots, ctx=f.context(approved=True))
        self.assertIn("Made 3 vertical shorts", msg)
        self.assertEqual(match("make shorts from my markers")[0].name, "shorts_markers")
        self.assertEqual(match("make a short from my in and out")[0].name, "shorts_inout")
        self.assertEqual(match("find the best moments")[0].name, "shorts_find")
        self.assertEqual(match("mark the top 4 highlights")[1], {"n": "4"})
        self.assertEqual(match("find the 5 best moments")[1], {"n0": "5"})
        self.assertIsNone(match("make a sandwich"))

    def test_stops_when_asked(self):
        f = make_fake(self.tl)
        ctx = f.context(stopped=lambda: True)
        with self.assertRaises(SkillError):
            run_tool("shorts_make", {"ranges": [[10, 40]]}, ctx=ctx)


if __name__ == "__main__":
    unittest.main()
