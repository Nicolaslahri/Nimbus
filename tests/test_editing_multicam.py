"""editing/multicam.py: the speaker/switch planner on synthetic mic levels, then handlers against a FakePremiere."""
import json
import math
import os
import random
import shutil
import struct
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import multicam as mc  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

W = mc.WIN


def mic(total, talk, floor=-62.0, speech=-22.0, bleed_of=(), bleed=-40.0, seed=1):
    """dB per window: the person's own speech spans, the others' speech bleeding in, and a little noise."""
    rnd = random.Random(seed)
    n = int(round(total / W))
    out = []
    for i in range(n):
        t = i * W
        lv = floor + rnd.uniform(-1.5, 1.5)
        if any(a <= t < b for a, b in bleed_of):
            lv = max(lv, bleed + rnd.uniform(-2, 2))
        if any(a <= t < b for a, b in talk):
            lv = speech + rnd.uniform(-4, 4)
        out.append(lv)
    return out


def two(total, a_spans, b_spans, **kw):
    return {"A": mic(total, a_spans, bleed_of=b_spans, seed=1, **kw), "B": mic(total, b_spans, bleed_of=a_spans, seed=2, **kw)}


def plain(levels, **kw):
    st = mc.Settings(**{"intro_wide": 0, "wide_every": 0, "overlap_wide": 0, "reaction_after": 0, **kw})
    return mc.plan_switches(levels, 0.0, st, wide=False)["segments"]


def cams(segs):
    return [s.cam for s in segs]


class Pure(unittest.TestCase):
    def test_window_db(self):
        n = int(mc.RATE * W)
        loud = struct.pack(f"<{n}h", *([16384, -16384] * (n // 2)))      # half of full scale: about -6 dB
        quiet = struct.pack(f"<{n}h", *([0] * n))
        db = mc.window_db(loud + quiet + loud[:20])
        self.assertEqual(len(db), 2)                                       # the trailing scrap is dropped
        self.assertAlmostEqual(db[0], -6.0, delta=0.2)
        self.assertEqual(db[1], mc.MIN_DB)

    def test_percentile(self):
        self.assertEqual(mc.pct([1, 2, 3, 4, 5], 50), 3)
        self.assertEqual(mc.pct([0, 10], 25), 2.5)
        self.assertEqual(mc.pct([], 50), mc.MIN_DB)

    def test_classify_basic_and_bleed(self):
        lv = two(30, [(0, 10)], [(10, 20)])
        labels, overlap, info = mc.classify(lv)
        self.assertTrue(info["A"]["usable"] and info["B"]["usable"])
        self.assertEqual(labels[50], "A")                # 5 s: A talks, B's mic only hears bleed
        self.assertEqual(labels[150], "B")
        self.assertIsNone(labels[250])                   # 25 s: nobody
        self.assertFalse(any(overlap))

    def test_classify_loud_bleed_does_not_steal(self):
        lv = two(30, [(0, 15)], [(15, 30)], bleed=-30.0)        # bleed only 8 dB under speech
        labels, _, _ = mc.classify(lv)
        mid = labels[20:130]
        self.assertGreater(mid.count("A") / len(mid), 0.9)

    def test_classify_overlap(self):
        lv = two(20, [(0, 10)], [(5, 15)])
        labels, overlap, _ = mc.classify(lv)
        self.assertTrue(sum(overlap[55:95]) > 25)                # both really talking: hold, flagged
        self.assertTrue(all(v is None for v, o in zip(labels, overlap) if o))

    def test_flat_mic_is_ignored_with_warning(self):
        lv = {"A": mic(30, [(0, 10), (20, 30)]), "B": [-70.0] * 300}
        out = mc.plan_switches(lv, 0.0, mc.Settings(intro_wide=0, wide_every=0, overlap_wide=0, reaction_after=0))
        self.assertTrue(any("B's mic looks silent" in w for w in out["warnings"]))
        self.assertEqual(set(cams(out["segments"])), {"A"})

    def test_silence_everywhere_is_an_error(self):
        with self.assertRaises(SkillError):
            mc.plan_switches({"A": [-80.0] * 300, "B": [-80.0] * 300}, 0.0, mc.Settings())

    def test_needs_two_people_and_enough_audio(self):
        with self.assertRaises(SkillError):
            mc.plan_switches({"A": [-30.0] * 300}, 0.0, mc.Settings())
        with self.assertRaises(SkillError):
            mc.plan_switches({"A": [-30.0] * 10, "B": [-30.0] * 10}, 0.0, mc.Settings())

    def test_simple_conversation(self):
        segs = plain(two(30, [(0, 10), (20, 30)], [(10, 20)]))
        self.assertEqual(cams(segs), ["A", "B", "A"])
        self.assertAlmostEqual(segs[1].start, 10 - mc.Settings().lead, delta=0.25)   # cut just before B speaks
        self.assertAlmostEqual(segs[2].start, 20 - mc.Settings().lead, delta=0.25)
        self.assertEqual(segs[0].start, 0.0)
        self.assertAlmostEqual(segs[-1].end, 30.0, places=6)
        for a, b in zip(segs, segs[1:]):
            self.assertAlmostEqual(a.end, b.start, places=6)                          # no gaps, no overlaps

    def test_pause_keeps_the_camera_and_cut_lands_on_speech(self):
        segs = plain(two(30, [(0, 10)], [(14, 30)]))
        self.assertEqual(cams(segs), ["A", "B"])
        self.assertAlmostEqual(segs[1].start, 14 - mc.Settings().lead, delta=0.25)    # not at 10 when A stopped

    def test_interjection_never_cuts_away(self):
        segs = plain(two(30, [(0, 12), (12.9, 30)], [(8, 8.8)]))
        self.assertEqual(cams(segs), ["A"])

    def test_rapid_back_and_forth_is_calmed(self):
        a = [(0, 6), (7.0, 7.9), (9.5, 10.4), (12, 18)]
        b = [(6, 7.0), (7.9, 9.5), (10.4, 12)]
        segs = plain(two(20, a, b), min_shot=2.0)
        self.assertTrue(all(s.length >= 2.0 - 1e-6 for s in segs), [(s.cam, s.start, s.end) for s in segs])
        self.assertLessEqual(len(segs), 4)

    def test_min_shot_is_adjustable(self):
        a = [(0, 5), (6.6, 12)]
        b = [(5, 6.6)]
        self.assertEqual(len(plain(two(12, a, b), min_shot=2.5)), 1)
        self.assertEqual(cams(plain(two(12, a, b), min_shot=1.0)), ["A", "B", "A"])

    def test_absorb_short_between_different_people_goes_to_longer(self):
        runs = [["A", 0, 50], ["B", 50, 55], ["C", 55, 100]]
        self.assertEqual(mc.absorb_short(runs, 20), [["A", 0, 55], ["C", 55, 100]])
        runs = [["A", 0, 30], ["B", 30, 35], ["C", 35, 100]]
        self.assertEqual(mc.absorb_short(runs, 20), [["A", 0, 30], ["C", 30, 100]])
        self.assertEqual(mc.absorb_short([["A", 0, 5], ["B", 5, 50]], 20), [["B", 0, 50]])      # first run: into the next
        self.assertEqual(mc.absorb_short([["A", 0, 5]], 20), [["A", 0, 5]])

    def test_lead_never_breaks_min_shot(self):
        st = mc.Settings(lead=5.0, min_shot=2.0)
        segs = mc.runs_to_segs([["A", 0, 30], ["B", 30, 100]], 0.0, W, st)
        self.assertAlmostEqual(segs[1].start, 2.0)               # clamped: A keeps its 2 s
        segs = mc.runs_to_segs([["A", 0, 100], ["B", 100, 200]], 0.0, W, mc.Settings(lead=0.15))
        self.assertAlmostEqual(segs[1].start, 10 - 0.15)

    def test_reaction_shot_in_long_monologue_at_a_pause(self):
        a = [(0, 12.2), (13.4, 34)]                               # a breath at 12.2-13.4
        segs = mc.plan_switches(two(40, a, [(35, 38)]), 0.0, mc.Settings(intro_wide=0, wide_every=0, overlap_wide=0, reaction_after=12.0, min_shot=2.0),
                                wide=False)["segments"]
        self.assertEqual(cams(segs)[:3], ["A", "B", "A"])
        r = segs[1]
        self.assertEqual(r.reason, "reaction")
        self.assertAlmostEqual(r.length, 2.0, places=6)
        self.assertGreater(r.start, 9.0)
        self.assertLess(r.start, 15.0)
        self.assertGreaterEqual(segs[0].length, 2.0)

    def test_reaction_shots_repeat_but_not_in_short_turns(self):
        lv = two(70, [(0, 70)], [])
        lv["B"] = [-60.0 + random.Random(3).uniform(-1, 1) for _ in range(700)]
        segs = mc.plan_switches(lv, 0.0, mc.Settings(intro_wide=0, wide_every=0, overlap_wide=0, reaction_after=15.0), wide=False)["segments"]
        self.assertGreaterEqual([s.reason for s in segs].count("reaction"), 3)
        short = plain(two(30, [(0, 10), (20, 30)], [(10, 20)]), reaction_after=12.0)
        self.assertEqual(cams(short), ["A", "B", "A"])          # nobody talks 12 s straight: no reaction cuts

    def test_reaction_off(self):
        segs = plain(two(40, [(0, 40)], []), reaction_after=0)
        self.assertEqual(len(segs), 1)

    def test_wide_intro_crosstalk_and_periodic(self):
        a = [(0, 30), (40, 70)]
        b = [(30, 40)]
        # real crosstalk at 50-54 s
        b = b + [(50, 54)]
        st = mc.Settings(reaction_after=0, wide_every=20.0, wide_len=3.0, intro_wide=2.5, overlap_wide=1.5)
        out = mc.plan_switches(two(70, a, b), 0.0, st, wide=True)["segments"]
        wides = [s for s in out if s.cam == "wide"]
        self.assertEqual(out[0].cam, "wide")                      # opening
        self.assertEqual(out[0].reason, "wide-intro")
        self.assertAlmostEqual(out[0].length, 2.5, places=6)
        self.assertTrue(any(s.reason == "wide-crosstalk" and s.start <= 54 and s.end >= 50.5 for s in wides), [(s.cam, s.reason, s.start, s.end) for s in out])
        self.assertTrue(any(s.reason == "wide-periodic" for s in wides))
        gaps = []
        last = 0.0
        for s in out:
            if s.cam == "wide":
                last = s.end
            elif s.start - last > 0:
                gaps.append(s.end - last)
        self.assertLessEqual(max(gaps), 20 + 8)                   # never far past wide_every
        for a_, b_ in zip(out, out[1:]):
            self.assertAlmostEqual(a_.end, b_.start, places=6)

    def test_overlay_swallows_slivers(self):
        segs = [mc.Seg(0, 10, "A"), mc.Seg(10, 20, "B")]
        out = mc.overlay(segs, 0.0, 1.0, "wide", "wide-intro", 2.0)          # would leave 1.0..10 : fine
        self.assertEqual([(s.cam, s.start, s.end) for s in out], [("wide", 0.0, 1.0), ("A", 1.0, 10.0), ("B", 10.0, 20.0)])
        out = mc.overlay(segs, 1.5, 19.0, "wide", "x", 2.0)                  # slivers of 1.5 s and 1 s are swallowed
        self.assertEqual([(s.cam, s.start, s.end) for s in out], [("wide", 0, 20)])
        out = mc.overlay(segs, 8.5, 12.0, "wide", "x", 2.0)
        self.assertEqual([(s.cam, s.start, s.end) for s in out], [("A", 0, 8.5), ("wide", 8.5, 12.0), ("B", 12.0, 20)])

    def test_overlap_spans_bridge_small_gaps(self):
        ov = [False] * 100
        for i in list(range(10, 20)) + list(range(22, 30)):
            ov[i] = True
        self.assertEqual(mc.overlap_spans(ov, 0.0, W, 1.5), [(1.0, 3.0)])
        self.assertEqual(mc.overlap_spans(ov, 0.0, W, 2.5), [])

    def test_quietest_picks_a_pause(self):
        lv = [-20.0] * 200
        for i in range(120, 135):
            lv[i] = -60.0
        self.assertAlmostEqual(mc.quietest(lv, 0.0, W, 8.0, 16.0, 1.0), 12.0, places=6)
        self.assertIsNone(mc.quietest(lv, 0.0, W, 18.9, 19.5, 2.0))

    def test_snap_to_frames(self):
        segs = mc.snap_segs([mc.Seg(0.0, 1.013, "A"), mc.Seg(1.013, 4.0, "B"), mc.Seg(4.0, 4.01, "A"), mc.Seg(4.01, 9.0, "B")], 25.0)
        for s in segs:
            self.assertAlmostEqual(s.start * 25, round(s.start * 25), places=6)
            self.assertAlmostEqual(s.end * 25, round(s.end * 25), places=6)
        self.assertEqual(cams(segs), ["A", "B"])                   # the 0.01 s sliver of A rounds to nothing
        self.assertAlmostEqual(segs[1].end, 9.0)
        for a, b in zip(segs, segs[1:]):
            self.assertAlmostEqual(a.end, b.start, places=9)

    def test_coverage_fallback_and_drop(self):
        cov = {"A": [(0.0, 10.0)], "B": [(0.0, 30.0)], "wide": [(0.0, 30.0)]}
        segs, replaced, dropped = mc.apply_coverage([mc.Seg(0, 20, "A"), mc.Seg(20, 40, "B")], cov, ["wide", "A", "B"])
        self.assertEqual([(s.cam, s.start, s.end) for s in segs], [("A", 0, 10), ("wide", 10, 20), ("B", 20, 30)])
        self.assertEqual(replaced, 1)
        self.assertEqual(dropped, [(30, 40)])

    def test_settings_validation(self):
        self.assertEqual(mc.Settings.from_args(min_shot="3").min_shot, 3.0)
        self.assertEqual(mc.Settings.from_args(wide_every="0").wide_every, 0.0)
        for bad in (dict(min_shot="soon"), dict(min_shot=0.1), dict(min_shot=99), dict(reaction_after=2), dict(wide_every=-1)):
            with self.assertRaises(SkillError, msg=str(bad)):
                mc.Settings.from_args(**bad)

    def test_parse_speakers(self):
        self.assertEqual(mc.parse_speakers("v1:a1, v2:a2"),
                         [{"video": 0, "audio": 0, "name": "V1"}, {"video": 1, "audio": 1, "name": "V2"}])
        self.assertEqual(mc.parse_speakers([{"video": 2, "audio": 3, "name": "Ann"}, {"video": "v1", "audio": "a1"}])[0],
                         {"video": 1, "audio": 2, "name": "Ann"})
        self.assertEqual(mc.parse_speakers(["v1 a2"])[0]["audio"], 1)
        for bad in ("v1", "v1:a1, v1:a2", [{"video": 1}], "banana:split"):
            with self.assertRaises(SkillError, msg=str(bad)):
                mc.parse_speakers(bad)


def tl3(**kw):
    """Two people, a wide shot on V3, mics on A1 and A2, 60 s."""
    return make_timeline(video=[[("camA", 0, 60)], [("camB", 0, 60)], [("wide", 0, 60)]],
                         audio=[[("micA", 0, 60)], [("micB", 0, 60)]], fps=25.0, **kw)


class Setup(unittest.TestCase):
    def test_auto_pairing_and_wide(self):
        s = mc.resolve_setup(tl3())
        self.assertEqual([(x["video"], x["audio"]) for x in s["speakers"]], [(0, 0), (1, 1)])
        self.assertEqual(s["wide"], 2)

    def test_no_wide(self):
        tl = make_timeline(video=[[("a", 0, 10)], [("b", 0, 10)]], audio=[[("m", 0, 10)], [("n", 0, 10)]])
        self.assertIsNone(mc.resolve_setup(tl)["wide"])

    def test_explicit_wins(self):
        s = mc.resolve_setup(tl3(), speakers="v2:a1, v1:a2", wide=3)
        self.assertEqual([(x["video"], x["audio"]) for x in s["speakers"]], [(1, 0), (0, 1)])
        self.assertEqual(s["how"], "as you said")

    def test_errors_are_plain(self):
        one_cam = make_timeline(video=[[("a", 0, 10)]], audio=[[("m", 0, 10)], [("n", 0, 10)]])
        with self.assertRaisesRegex(SkillError, "separate video tracks"):
            mc.resolve_setup(one_cam)
        one_mic = make_timeline(video=[[("a", 0, 10)], [("b", 0, 10)]], audio=[[("m", 0, 10)]])
        with self.assertRaisesRegex(SkillError, "one microphone track per person"):
            mc.resolve_setup(one_mic)
        with self.assertRaisesRegex(SkillError, "no video track V9"):
            mc.resolve_setup(tl3(), speakers="v9:a1, v2:a2")
        with self.assertRaisesRegex(SkillError, "both a person's camera and the wide"):
            mc.resolve_setup(tl3(), speakers="v1:a1, v2:a2", wide="v2")
        with self.assertRaisesRegex(SkillError, "has no clips"):
            mc.resolve_setup(make_timeline(video=[[("a", 0, 10)], [("b", 0, 10)], []], audio=[[("m", 0, 10)], [("n", 0, 10)]]),
                             speakers="v1:a1, v3:a2")

    def test_range_defaults_and_in_out(self):
        tl = tl3()
        s = mc.resolve_setup(tl)
        self.assertEqual(mc.pick_range(tl, s), (0.0, 60.0, "the whole timeline"))
        tl["inPoint"], tl["outPoint"] = 10.0, 40.0
        self.assertEqual(mc.pick_range(tl, s), (10.0, 40.0, "the marked in/out range"))
        self.assertEqual(mc.pick_range(tl, s, 5, 15)[:2], (5.0, 15.0))
        with self.assertRaises(SkillError):
            mc.pick_range(tl, s, 5, None)
        with self.assertRaises(SkillError):
            mc.pick_range(tl, s, 15, 5)

    def test_mic_levels_offset_and_speed(self):
        seen = []

        def reader(path, src_in, src_dur, stopped=None):
            seen.append((path, round(src_in, 3), round(src_dur, 3)))
            return [float(int(round((src_in + i * W) * 10))) for i in range(int(round(src_dur / W)))]    # level = source time x10
        clips = [{"mediaPath": "/m/a.wav", "start": 2.0, "end": 4.0, "inPoint": 10.0, "speed": 1.0},
                 {"mediaPath": "/m/b.wav", "start": 6.0, "end": 8.0, "inPoint": 0.0, "speed": 2.0}]
        out = mc.mic_levels(clips, 1.0, 9.0, reader=reader)
        self.assertEqual(len(out), 80)
        self.assertEqual(out[0], mc.MIN_DB)                    # 1.0 s: no audio there
        self.assertEqual(out[10], 100.0)                       # 2.0 s on the timeline = 10.0 s of source
        self.assertEqual(out[29], 119.0 + 0)                   # last window of clip A
        self.assertEqual(out[30], mc.MIN_DB)
        self.assertEqual(out[50], 0.0)                         # clip B starts at source 0
        self.assertEqual(out[51], 2.0)                         # speed 2: next window is 0.2 s further into the source
        self.assertIn(("/m/b.wav", 0.0, 4.0), seen)            # 2 s of timeline at 2x reads 4 s of source
        # a trimmed range reads only what it needs
        seen.clear()
        mc.mic_levels(clips[:1], 3.0, 3.5, reader=reader)
        self.assertEqual(seen, [("/m/a.wav", 11.0, 0.5)])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class RealAudio(unittest.TestCase):
    def test_ffmpeg_levels_find_the_talking(self):
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "mic.wav")
            with wave.open(path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                frames = bytearray()
                for i in range(16000 * 6):
                    t = i / 16000
                    amp = 12000 if 2.0 <= t < 4.0 else 60
                    frames += struct.pack("<h", int(amp * math.sin(2 * math.pi * 220 * t)))
                w.writeframes(bytes(frames))
            lv = mc.clip_levels(path, 0.0, 6.0)
            self.assertEqual(len(lv), 60)
            self.assertGreater(lv[30], -15)
            self.assertLess(lv[5], -40)
            part = mc.clip_levels(path, 2.0, 1.0)              # seeking inside the file
            self.assertEqual(len(part), 10)
            self.assertGreater(min(part), -15)
            with self.assertRaises(SkillError):
                mc.clip_levels(os.path.join(d, "missing.wav"), 0.0, 1.0)
        finally:
            shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- handlers

class FakeApply:
    """Pretends to be Premiere for the apply step: duplicate/activate, then the multicam call."""

    def __init__(self, tl, verified=True, dup_ok=True, stay_on_original=False):
        self.f = FakePremiere(tl)
        self.verified = verified
        self.opened = []
        f = self.f
        f.on("nimbusSequencesList", {"sequences": [{"name": tl["name"], "id": tl["id"]}]})

        def dup(a):
            if not dup_ok:
                return {"verified": False, "problems": ["rename refused"], "name": a["newName"], "id": "seq-2"}
            if not stay_on_original:
                f.timeline["name"], f.timeline["id"] = a["newName"], "seq-2"
            return {"verified": True, "name": a["newName"], "id": "seq-2", "problems": []}
        f.on("nimbusSequencesDuplicate", dup)
        f.on("nimbusSequencesOpen", lambda a: self.opened.append(a["sequenceID"]) or {"verified": True})
        f.on("nimbusMulticamApply", lambda a: {"razors": 6, "enabled": 4, "disabled": 5, "switches": 3, "problems": [] if verified else ["V2 is still off at 10 s"],
                                               "uncovered": [], "undoSteps": 9, "verified": verified})


def patch_levels(case):
    """Mic levels come from synthetic scenarios instead of ffmpeg."""
    scenario = {"/media/micA.mp4": mic(60, [(0, 10), (20, 30), (40, 60)], bleed_of=[(10, 20), (30, 40)], seed=1),
                "/media/micB.mp4": mic(60, [(10, 20), (30, 40)], bleed_of=[(0, 10), (20, 30), (40, 60)], seed=2)}
    old = mc.clip_levels
    mc.clip_levels = lambda path, a, d, stopped=None: scenario[path][int(round(a / W)):int(round((a + d) / W))]
    case.addCleanup(setattr, mc, "clip_levels", old)
    mc._CACHE.clear()


def run(text, f, **kw):
    cmd, slots = match(text)
    return run_command(cmd, slots, f.context(**kw))


class Handlers(unittest.TestCase):
    def setUp(self):
        patch_levels(self)
        HISTORY.items.clear()

    def test_commands_registered_and_examples_route(self):
        names = {c.name for c in editing.COMMANDS}
        self.assertTrue({"multicam_cut", "multicam_preview"} <= names)
        for c in editing.COMMANDS:
            if c.module.endswith("multicam"):
                self.assertGreaterEqual(len(c.examples), 2)
                for ex in c.examples:
                    self.assertIs(match(ex)[0], c, ex)
        self.assertEqual(match("multicam cut with a min shot of 3 seconds")[1], {"min_shot": "3"})
        self.assertIn("multicam_cut", editing.TOOLS)
        self.assertIn("multicam_plan", editing.TOOLS)
        self.assertEqual(editing.find_tools("cut the podcast cameras to whoever is speaking")[0]["name"][:8], "multicam")

    def test_preview_changes_nothing(self):
        f = FakePremiere(tl3())
        msg = run("preview the multicam cut", f)
        self.assertIn("camera switch", msg)
        self.assertIn("V1 with mic A1, V2 with mic A2, V3 wide (paired automatically)", msg)
        self.assertIn("Nothing was changed", msg)
        self.assertEqual([c for c in f.calls if c[0] not in ("nimbusTimeline",)], [])
        self.assertEqual(HISTORY.items, [])

    def test_cut_asks_first_and_shows_the_plan(self):
        f = FakePremiere(tl3())
        with self.assertRaises(NeedsApproval) as cm:
            run("multicam cut this podcast", f)
        self.assertIn("on a copy of this sequence", cm.exception.summary)
        self.assertTrue(any("V1 with mic A1" in d for d in cm.exception.details))
        self.assertFalse(f.called("nimbusSequencesDuplicate"))

    def test_cut_in_place_says_so(self):
        f = FakePremiere(tl3())
        with self.assertRaises(NeedsApproval) as cm:
            run_tool("multicam_cut", {"copy": False}, f.context())
        self.assertIn("directly on this sequence", cm.exception.summary)

    def test_cut_builds_on_a_copy_and_reports(self):
        fa = FakeApply(tl3())
        msg = run("auto switch the cameras", fa.f, approved=True)
        self.assertIn("copy named Sequence 01 multicam", msg)
        self.assertIn("original is untouched", msg)
        self.assertIn("6 cuts made", msg)
        dup = fa.f.called("nimbusSequencesDuplicate")[0]
        self.assertEqual((dup["sequenceID"], dup["activate"], dup["newName"]), ("seq-1", True, "Sequence 01 multicam"))
        plan = json.loads(fa.f.called("nimbusMulticamApply")[0]["planJson"])
        self.assertEqual(plan["cams"], [0, 1, 2])
        segs = plan["segments"]
        self.assertEqual(segs[0]["cam"], 2)                                  # opens on the wide
        self.assertEqual([s["cam"] for s in segs if s["cam"] != 2][:3], [0, 1, 0])
        for a, b in zip(segs, segs[1:]):
            self.assertAlmostEqual(a["end"], b["start"], places=3)
        for s in segs:
            self.assertAlmostEqual(s["start"] * 25, round(s["start"] * 25), delta=0.01)    # on the frame grid
        self.assertEqual([(i[0], i[1]) for i in HISTORY.items][-1][0], "Multicam cut")
        self.assertEqual(HISTORY.items[-1][1], 1 + 9)                        # the copy + Premiere's undo entries

    def test_name_clash_gets_a_number(self):
        fa = FakeApply(tl3())
        fa.f.on("nimbusSequencesList", {"sequences": [{"name": "Sequence 01 multicam"}]})
        run_tool("multicam_cut", {"name": ""}, fa.f.context(approved=True))
        self.assertEqual(fa.f.called("nimbusSequencesDuplicate")[0]["newName"], "Sequence 01 multicam 2")

    def test_in_place_when_asked(self):
        fa = FakeApply(tl3())
        msg = run_tool("multicam_cut", {"copy": False}, fa.f.context(approved=True))
        self.assertFalse(fa.f.called("nimbusSequencesDuplicate"))
        self.assertIn("on Sequence 01:", msg)

    def test_unverified_cut_is_not_claimed_and_original_reopened(self):
        fa = FakeApply(tl3(), verified=False)
        with self.assertRaises(SkillError) as cm:
            run_tool("multicam_cut", {}, fa.f.context(approved=True))
        self.assertIn("did not verify", str(cm.exception))
        self.assertIn("V2 is still off", str(cm.exception))
        self.assertIn("original sequence is untouched", str(cm.exception))
        self.assertEqual(fa.opened, ["seq-1"])

    def test_copy_failure_cuts_nothing(self):
        fa = FakeApply(tl3(), dup_ok=False)
        with self.assertRaisesRegex(SkillError, "original was not touched"):
            run_tool("multicam_cut", {}, fa.f.context(approved=True))
        self.assertFalse(fa.f.called("nimbusMulticamApply"))
        fb = FakeApply(tl3(), stay_on_original=True)
        with self.assertRaisesRegex(SkillError, "not the open sequence"):
            run_tool("multicam_cut", {}, fb.f.context(approved=True))
        self.assertFalse(fb.f.called("nimbusMulticamApply"))

    def test_plan_is_reused_after_approval(self):
        calls = []
        real = mc.clip_levels
        mc.clip_levels = lambda *a, **k: calls.append(1) or real(*a, **k)
        self.addCleanup(setattr, mc, "clip_levels", real)
        fa = FakeApply(tl3())
        with self.assertRaises(NeedsApproval):
            run_tool("multicam_cut", {}, fa.f.context())
        first = len(calls)
        self.assertEqual(first, 2)                                    # one read per microphone
        run_tool("multicam_cut", {}, fa.f.context(approved=True))
        self.assertEqual(len(calls), first)                           # approved run listens again for nothing
        run_tool("multicam_cut", {"min_shot": 3}, fa.f.context(approved=True))
        self.assertGreater(len(calls), first)                         # different settings: new analysis

    def test_tool_options_reach_the_planner(self):
        f = FakePremiere(tl3())
        none = run_tool("multicam_plan", {"intro_wide": 0, "wide_every": 0, "overlap_wide": 0, "reaction_after": 0}, f.context())
        self.assertNotIn("wide)", none.split("\n")[1])
        self.assertNotIn("V3 (wide-intro)", none)
        with self.assertRaises(SkillError):
            run_tool("multicam_plan", {"min_shot": "fast"}, f.context())

    def test_gap_in_a_camera_falls_back_to_another(self):
        tl = make_timeline(video=[[("camA", 0, 60)], [("camB", 0, 25), ("camB2", 35, 60)], [("wide", 0, 60)]],
                           audio=[[("micA", 0, 60)], [("micB", 0, 60)]], fps=25.0)
        fa = FakeApply(tl)
        run_tool("multicam_cut", {"intro_wide": 0}, fa.f.context(approved=True))
        segs = json.loads(fa.f.called("nimbusMulticamApply")[0]["planJson"])["segments"]
        for s in segs:
            if s["cam"] == 1:
                self.assertFalse(25 < (s["start"] + s["end"]) / 2 < 35)   # camera B is never chosen where it has no footage

    def test_not_enough_tracks_message(self):
        f = FakePremiere(make_timeline(video=[[("a", 0, 30)]], audio=[[("m", 0, 30)]]))
        with self.assertRaisesRegex(SkillError, "separate video tracks"):
            run("preview the multicam cut", f)

    def test_stopped(self):
        f = FakePremiere(tl3())
        with self.assertRaisesRegex(SkillError, "stopped"):
            run_tool("multicam_plan", {}, f.context(stopped=lambda: True))

    def test_speaker_names_in_explicit_setup(self):
        f = FakePremiere(tl3())
        msg = run_tool("multicam_plan", {"speakers": "v2:a2, v1:a1", "wide": "v3"}, f.context())
        self.assertIn("as you said", msg)


if __name__ == "__main__":
    unittest.main()
