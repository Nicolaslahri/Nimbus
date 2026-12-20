"""editing/textcuts.py: phrase matching (case, punctuation, numbers, Hinglish), word times mapped through trimmed / sped-up /
multi-clip timelines, safe cut edges, the plan for each phrase, ambiguity, ripple, one undo group, read-back, routing."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import SkillError, match, run_command, run_tool, textcuts  # noqa: E402
from editing.core import HISTORY  # noqa: E402
from editing.testing import FakePremiere as _FakePremiere, make_timeline  # noqa: E402


class FakePremiere(_FakePremiere):
    safety = True       # this module tests the group safety net (snapshots, fingerprints, repeat memory), so keep it on

FPS = 30.0
SCRIPT = ["Hello everyone welcome back.",            # words 0-3
          "Today we talk about free shipping.",      # 4-9
          "The camera is great.",                    # 10-13
          "Free shipping is available on orders over 25 dollars.",   # 14-22
          "Thanks for watching."]                    # 23-25


def speech(sentences, start=1.0, word=0.35, gap=0.12, pause=0.8):
    """Even timing: words 0.35 s long, 0.12 s apart, 0.8 s between sentences. Returns [{w, s, e}] in file seconds."""
    out, t = [], start
    for sent in sentences:
        for tok in sent.split():
            out.append({"w": tok, "s": round(t, 3), "e": round(t + word, 3)})
            t += word + gap
        t += pause - gap
    return out


def simulate(timeline):
    """A fake nimbusCutsApply that razors, removes and ripples the timeline dict like the host function should."""
    def apply(args):
        plan = json.loads(args["planJson"])
        out = {"razors": [], "removed": [], "shifted": [], "problems": [], "undoSteps": 0, "verified": True}
        tracks = timeline["tracks"]
        for r in plan["razors"] + plan["removes"] + plan["shifts"]:
            if tracks[r["type"]][r["index"]]["locked"]:
                out.update(problems=[f"{r['type']} {r['index']} is locked"], verified=False)
                return out
        for r in plan["razors"]:
            clips = tracks[r["type"]][r["index"]]["clips"]
            hit = [c for c in clips if c["start"] + 0.01 < r["time"] < c["end"] - 0.01]
            if hit:
                c = hit[0]
                sp = c.get("speed") or 1.0
                clips.insert(clips.index(c) + 1, dict(c, start=r["time"], inPoint=c["inPoint"] + (r["time"] - c["start"]) * sp))
                c["end"] = r["time"]
                c["outPoint"] = c["inPoint"] + (c["end"] - c["start"]) * sp
                out["undoSteps"] += 1
            out["razors"].append({"type": r["type"], "index": r["index"], "time": r["time"], "status": "cut" if hit else "none"})
        for r in plan["removes"]:
            clips = tracks[r["type"]][r["index"]]["clips"]
            gone = [c for c in clips if c["start"] >= r["start"] - 0.01 and c["end"] <= r["end"] + 0.01]
            clips[:] = [c for c in clips if c not in gone]
            out["removed"].append({"type": r["type"], "index": r["index"], "count": len(gone)})
            out["undoSteps"] += len(gone)
        for r in plan["shifts"]:
            d = r["end"] - r["start"]
            moved = [c for c in tracks[r["type"]][r["index"]]["clips"] if c["start"] >= r["end"] - 0.01]
            for c in moved:
                c["start"] -= d
                c["end"] -= d
            out["shifted"].append({"type": r["type"], "index": r["index"], "count": len(moved), "delta": d})
            out["undoSteps"] += len(moved)
        timeline["seconds"] = max([c["end"] for k in ("video", "audio") for t in tracks[k] for c in t["clips"]] or [0])
        return out
    return apply


def rig(words=None, video=None, audio=None, playhead=0.0, lookup=None, **kw):
    """A sequence with the speech on V1 and A1 (linked, the same file) unless video/audio are given."""
    words = words if words is not None else speech(SCRIPT)
    tl = make_timeline(video=video if video is not None else [[("A", 0, 20)]], audio=audio if audio is not None else [[("A", 0, 20)]],
                       fps=FPS, playhead=playhead, **kw)
    fake = FakePremiere(tl)
    fake.on("nimbusCutsApply", simulate(fake.timeline))

    def dup(a):
        fake.timeline["id"] = "seq-2"
        fake.timeline["name"] = a["newName"]
        return {"verified": True, "id": "seq-2", "name": a["newName"], "problems": []}
    fake.on("nimbusSequencesDuplicate", dup)
    by_path = lookup if lookup is not None else {"/media/A.mp4": words}
    textcuts._LOOKUP = lambda p: by_path.get(p)
    textcuts.LAST.clear()
    return fake, fake.context()


def plan_of(fake):
    calls = fake.called("nimbusCutsApply")
    assert len(calls) == 1, f"{len(calls)} nimbusCutsApply calls"
    return json.loads(calls[0]["planJson"])


def removed(fake, kind="video", index=0):
    """The ranges the plan removes on one track."""
    return sorted((round(r["start"], 6), round(r["end"], 6)) for r in plan_of(fake)["removes"] if r["type"] == kind and r["index"] == index)


def say(ctx, text):
    m = match(text)
    assert m, f"no command matches {text!r}"
    return run_command(m[0], m[1], ctx=ctx)


def inside_word(words, t):
    return [w for w in words if w["s"] + 1e-6 < t < w["e"] - 1e-6]


class Base(unittest.TestCase):
    def tearDown(self):
        textcuts._LOOKUP = None
        textcuts.LAST.clear()

    def assertSafe(self, ranges, words=None):
        """Every edge is on the frame grid and never inside a word."""
        words = words or speech(SCRIPT)
        for a, b in ranges:
            for t in (a, b):
                self.assertAlmostEqual(t * FPS, round(t * FPS), places=3, msg=f"{t} is off the frame grid")
                self.assertEqual(inside_word(words, t), [], f"edge {t} is inside a word")

    def assertGap(self, rng, before, after):
        """The range starts in the silence after word `before` and ends in the silence before word `after` (indexes into SCRIPT words)."""
        w = speech(SCRIPT)
        a, b = rng
        self.assertGreaterEqual(a, w[before]["e"] - 1e-6)
        self.assertLessEqual(a, w[before + 1]["s"] + 1e-6)
        self.assertGreaterEqual(b, w[after - 1]["e"] - 1e-6)
        self.assertLessEqual(b, w[after]["s"] + 1e-6)


# ================================================================ matching

def tr_of(sentences, **kw):
    ws = [textcuts.W(w["w"], w["s"], w["e"], 0.0, 100.0) for w in speech(sentences, **kw)]
    return textcuts.Transcript(ws, FPS, 0.0, 100.0)


class Matching(unittest.TestCase):
    def setUp(self):
        self.tr = tr_of(SCRIPT)

    def spans(self, q, tr=None):
        return [(h.i, h.j) for h in (tr or self.tr).hits(q)]

    def test_case_and_punctuation(self):
        for q in ("free shipping", "FREE SHIPPING", "Free, shipping!", "  free   shipping  ", '"free shipping"'):
            self.assertEqual(self.spans(q), [(8, 9), (14, 15)], q)

    def test_all_hits_in_order_with_times(self):
        hits = self.tr.hits("free shipping")
        self.assertEqual([h.i for h in hits], [8, 14])
        self.assertLess(hits[0].s, hits[1].s)
        self.assertAlmostEqual(hits[0].s, self.tr.words[8].s)
        self.assertAlmostEqual(hits[0].e, self.tr.words[9].e)

    def test_plural_and_small_misspellings(self):
        self.assertEqual(self.spans("free shippings"), [(8, 9), (14, 15)])
        self.assertEqual(self.spans("cameras"), [(11, 11)])
        self.assertEqual(self.spans("camra"), [(11, 11)])           # one letter dropped
        self.assertEqual(self.spans("welcom"), [(2, 2)])

    def test_wrong_words_do_not_match(self):
        self.assertEqual(self.spans("free shopping"), [])
        self.assertEqual(self.spans("shipping free"), [])
        self.assertEqual(self.spans("cat"), [])
        self.assertEqual(self.spans("the cat is great"), [])

    def test_numbers_as_words_both_ways(self):
        self.assertEqual(self.spans("twenty five dollars"), [(21, 22)])      # transcript says 25
        self.assertEqual(self.spans("25 dollars"), [(21, 22)])
        t2 = tr_of(["it costs twenty five dollars", "page 2 of 3", "in the 1990s", "that is 2.5 percent"])
        self.assertEqual([(h.i, h.j) for h in t2.hits("25 dollars")], [(2, 4)])
        self.assertEqual([(h.i, h.j) for h in t2.hits("page two")], [(5, 6)])
        self.assertEqual([(h.i, h.j) for h in t2.hits("two of three")], [(6, 8)])
        self.assertEqual([(h.i, h.j) for h in t2.hits("2.5 percent")], [(14, 15)])

    def test_apostrophes_and_hyphens(self):
        t = tr_of(["it's twenty-five dollars, don't miss it"])
        self.assertEqual([(h.i, h.j) for h in t.hits("its 25 dollars")], [(0, 2)])
        self.assertEqual([(h.i, h.j) for h in t.hits("dont miss")], [(3, 4)])

    def test_hinglish_spellings(self):
        t = tr_of(["mujhe nahi pata", "kya aap theek hain", "bahut accha hai", "kyun nahin aaya"])
        for q, want in (("nahin pata", [(1, 2)]), ("nahi pata", [(1, 2)]), ("kya aap thik hai", [(3, 6)]),
                        ("bohot acha", [(7, 8)]), ("kyu nahi", [(10, 11)]), ("nahee", [(1, 1), (11, 11)])):
            self.assertEqual([(h.i, h.j) for h in t.hits(q)], want, q)

    def test_devanagari_alias(self):
        t = tr_of(["मुझे नहीं पता", "क्या है"])
        self.assertEqual([(h.i, h.j) for h in t.hits("mujhe nahi")], [(0, 1)])
        self.assertEqual([(h.i, h.j) for h in t.hits("kya hai")], [(3, 4)])

    def test_empty_query_is_an_error(self):
        with self.assertRaises(SkillError):
            self.tr.hits("  !! ")

    def test_non_overlapping(self):
        t = tr_of(["very very very good"])
        self.assertEqual([(h.i, h.j) for h in t.hits("very very")], [(0, 1)])

    def test_topic_falls_back_to_sentences_with_all_the_words(self):
        hits = self.tr.topic_hits("shipping that is free")
        self.assertEqual([(h.i, h.j) for h in hits], [(4, 9), (14, 22)])


class Sentences(unittest.TestCase):
    def test_from_punctuation(self):
        self.assertEqual(tr_of(SCRIPT).sentences(), [(0, 3), (4, 9), (10, 13), (14, 22), (23, 25)])

    def test_from_gaps_without_punctuation(self):
        plain = [s.rstrip(".") for s in SCRIPT]
        self.assertEqual(tr_of(plain).sentences(), [(0, 3), (4, 9), (10, 13), (14, 22), (23, 25)])

    def test_short_pauses_do_not_split(self):
        t = tr_of(["one two three four"], pause=0.8)
        self.assertEqual(t.sentences(), [(0, 3)])

    def test_question_and_hindi_danda(self):
        t = tr_of(["is it good?", "haan bahut accha।", "yes"], pause=0.2)
        self.assertEqual(t.sentences(), [(0, 2), (3, 5), (6, 6)])


class Edges(unittest.TestCase):
    def test_pad_beside_the_kept_word(self):
        t = tr_of(SCRIPT)
        w = t.words
        s, e = t.span_of(10, 13)               # the camera sentence
        self.assertAlmostEqual(s, round((w[9].e + 0.04) * FPS) / FPS, places=6)
        self.assertAlmostEqual(e, round((w[14].s - 0.04) * FPS) / FPS, places=6)

    def test_never_inside_a_word_even_with_tiny_gaps(self):
        words = [{"w": f"w{i}", "s": round(1 + i * 0.35, 3), "e": round(1 + i * 0.35 + 0.33, 3)} for i in range(12)]   # 20 ms gaps
        ws = [textcuts.W(w["w"], w["s"], w["e"], 0.0, 100.0) for w in words]
        t = textcuts.Transcript(ws, FPS, 0.0, 100.0)
        for a in range(1, 8):
            s, e = t.span_of(a, a + 2)
            self.assertEqual(inside_word(words, s), [], (a, s))
            self.assertEqual(inside_word(words, e), [], (a, e))

    def test_snap_edge_frames(self):
        self.assertEqual(textcuts.snap_edge(1.04, 1.0, 1.1, 30.0), (1.0333333333333334, True))
        t, ok = textcuts.snap_edge(1.01, 1.01, 1.02, 30.0)     # no frame between
        self.assertFalse(ok)

    def test_first_and_last_word_use_the_clip_edges(self):
        t = tr_of(SCRIPT)
        self.assertEqual(t.span_of(0, 3)[0], 0.0)
        self.assertEqual(t.span_of(23, 25)[1], 100.0)


# ================================================================ mapping words onto the timeline

class Mapping(Base):
    def test_trimmed_clips_in_order(self):
        # clip A shows file seconds 10..20 at 0..10; clip B shows 0..10 at 10..20 (another file)
        a = [{"w": "alpha", "s": 12.0, "e": 12.4}, {"w": "early", "s": 3.0, "e": 3.3}]        # "early" is outside the trim
        b = [{"w": "beta", "s": 3.0, "e": 3.4}]
        video = [[{"name": "A", "start": 0.0, "end": 10.0, "inPoint": 10.0, "outPoint": 20.0, "mediaPath": "/m/A.mp4"},
                  {"name": "B", "start": 10.0, "end": 20.0, "inPoint": 0.0, "outPoint": 10.0, "mediaPath": "/m/B.mp4"}]]
        fake, ctx = rig(video=video, audio=[], lookup={"/m/A.mp4": a, "/m/B.mp4": b})
        tr = textcuts.load_transcript(ctx)
        self.assertEqual([(w.w, w.s, w.e) for w in tr.words], [("alpha", 2.0, 2.4), ("beta", 13.0, 13.4)])
        self.assertEqual((tr.words[0].cs, tr.words[0].ce, tr.words[1].cs), (0.0, 10.0, 10.0))

    def test_speed_2x_clip(self):
        w = [{"w": "fast", "s": 4.0, "e": 4.6}]
        video = [[{"name": "S", "start": 20.0, "end": 25.0, "inPoint": 0.0, "outPoint": 10.0, "speed": 2.0, "mediaPath": "/m/S.mp4"}]]
        fake, ctx = rig(video=video, audio=[], lookup={"/m/S.mp4": w})
        tr = textcuts.load_transcript(ctx)
        self.assertEqual([(x.w, x.s, x.e) for x in tr.words], [("fast", 22.0, 22.3)])

    def test_two_tracks_linked_av_counts_once_and_music_is_ignored(self):
        video = [[("A", 0, 20)]]
        audio = [[("A", 0, 20)], [("music bed", 0, 20)]]
        fake, ctx = rig(video=video, audio=audio,
                        lookup={"/media/A.mp4": speech(SCRIPT), "/media/music bed.mp4": [{"w": "la", "s": 1, "e": 2}]})
        tr = textcuts.load_transcript(ctx)
        self.assertEqual(len(tr.words), 26)
        self.assertNotIn("la", [w.w for w in tr.words])

    def test_second_speaker_on_another_track_is_merged_in_time(self):
        audio = [[("A", 0, 10)], [("B", 0, 10)]]
        fake, ctx = rig(video=[], audio=audio, lookup={"/media/A.mp4": [{"w": "one", "s": 1, "e": 1.4}, {"w": "three", "s": 5, "e": 5.4}],
                                                         "/media/B.mp4": [{"w": "two", "s": 3, "e": 3.4}]})
        self.assertEqual([w.w for w in textcuts.load_transcript(ctx).words], ["one", "two", "three"])

    def test_disabled_clip_is_skipped(self):
        video = [[{"name": "A", "start": 0.0, "end": 20.0, "inPoint": 0.0, "outPoint": 20.0, "enabled": False}]]
        fake, ctx = rig(video=video, audio=[])
        with self.assertRaises(SkillError):
            textcuts.load_transcript(ctx)

    def test_not_ready_starts_analysis_and_says_how_long(self):
        fake, ctx = rig(lookup={})
        out = say(ctx, "cut the part where i say free shipping")
        self.assertIn("not ready", out)
        self.assertRegex(out, r"about \d+ (seconds|minutes)")
        self.assertEqual(fake.called("nimbusCutsApply"), [])
        self.assertEqual(fake.called("nimbusSequencesDuplicate"), [])

    def test_not_ready_estimate_scales(self):
        self.assertEqual(textcuts._estimate(40), "about 10 seconds")
        self.assertEqual(textcuts._estimate(1200), "about 3 minutes")


# ================================================================ the plan for each phrase

class Plans(Base):
    def test_cut_the_part_where_i_say_nearest_hit(self):
        fake, ctx = rig(playhead=9.0)                       # the second "free shipping" is at about 8.2 s
        out = say(ctx, "cut the part where i say free shipping")
        w = speech(SCRIPT)
        (a, b), = removed(fake)
        self.assertGap((a, b), 13, 16)                      # word 14-15 are the second hit, 13 and 16 their neighbours
        self.assertSafe([(a, b)])
        self.assertIn("Removed", out)

    def test_cut_from_x_to_y(self):
        fake, ctx = rig()
        say(ctx, "cut from today we talk to the camera")
        (a, b), = removed(fake)
        self.assertGap((a, b), 3, 12)                       # from word 4 (today) to the end of word 11 (camera)
        self.assertSafe([(a, b)])

    def test_cut_range_is_start_of_x_to_end_of_next_y(self):
        words = speech(["alpha one two", "beta alpha three", "four beta five", "six seven"])
        fake, ctx = rig(words=words)
        say(ctx, "cut from alpha to beta")                  # both alphas; the nearest to playhead 0 is the first; its next beta is word 3
        (a, b), = removed(fake)
        self.assertLessEqual(a, words[0]["s"] + 1e-6)
        self.assertGreaterEqual(b, words[3]["e"] - 1e-6)
        self.assertLessEqual(b, words[4]["s"] + 1e-6)

    def test_range_needs_y_after_x(self):
        fake, ctx = rig()
        with self.assertRaisesRegex(SkillError, "never"):
            say(ctx, "cut from the camera to hello")

    def test_delete_the_sentence_about(self):
        fake, ctx = rig()
        out = say(ctx, "delete the sentence about the camera")
        (a, b), = removed(fake)
        self.assertGap((a, b), 9, 14)                       # whole sentence 10-13
        self.assertSafe([(a, b)])
        self.assertIn("sentence about", out)

    def test_delete_the_sentence_where_i_say(self):
        fake, ctx = rig()
        say(ctx, "delete the sentence where i say thanks")
        (a, b), = removed(fake)
        self.assertLessEqual(a, speech(SCRIPT)[23]["s"])
        self.assertGreaterEqual(b, speech(SCRIPT)[25]["e"])

    def test_remove_everything_before(self):
        fake, ctx = rig()
        say(ctx, "remove everything before today we talk")
        (a, b), = removed(fake)
        self.assertEqual(a, 0.0)
        w = speech(SCRIPT)
        self.assertLessEqual(b, w[4]["s"] + 1e-6)
        self.assertGreaterEqual(b, w[3]["e"] - 1e-6)
        self.assertSafe([(a, b)])

    def test_remove_everything_after(self):
        fake, ctx = rig()
        say(ctx, "remove everything after the camera is great")
        (a, b), = removed(fake)
        w = speech(SCRIPT)
        self.assertGreaterEqual(a, w[13]["e"] - 1e-6)
        self.assertLessEqual(a, w[14]["s"] + 1e-6)
        self.assertEqual(b, 20.0)
        self.assertSafe([(a, b)])

    def test_remove_everything_after_has_no_ripple_shift_to_do_but_still_one_call(self):
        fake, ctx = rig()
        say(ctx, "remove everything after the camera is great")
        self.assertEqual(len(fake.called("nimbusCutsApply")), 1)

    def test_cut_the_last_sentence(self):
        fake, ctx = rig()
        out = say(ctx, "cut the last sentence")
        (a, b), = removed(fake)
        w = speech(SCRIPT)
        self.assertGreaterEqual(a, w[22]["e"] - 1e-6)
        self.assertLessEqual(a, w[23]["s"] + 1e-6)
        self.assertEqual(b, 20.0)
        self.assertIn("last sentence", out)

    def test_remove_this_sentence_under_the_playhead(self):
        w = speech(SCRIPT)
        fake, ctx = rig(playhead=w[11]["s"] + 0.1)          # inside "camera"
        say(ctx, "remove this sentence")
        (a, b), = removed(fake)
        self.assertGap((a, b), 9, 14)

    def test_this_sentence_playhead_in_a_pause_picks_the_nearest(self):
        w = speech(SCRIPT)
        fake, ctx = rig(playhead=w[13]["e"] + 0.1)          # a hair after "great."
        say(ctx, "delete this sentence")
        (a, b), = removed(fake)
        self.assertGap((a, b), 9, 14)

    def test_this_sentence_needs_speech_near_the_playhead(self):
        fake, ctx = rig(playhead=19.5)
        with self.assertRaisesRegex(SkillError, "no speech at the playhead"):
            say(ctx, "remove this sentence")

    def test_yahan_se_x_tak_kaat_do(self):
        w = speech(SCRIPT)
        fake, ctx = rig(playhead=w[10]["s"] - 0.3)         # in the pause before "the camera is great"
        out = say(ctx, "yahan se free shipping tak kaat do")
        (a, b), = removed(fake)
        self.assertGreaterEqual(a, w[9]["e"] - 1e-6)
        self.assertLessEqual(a, w[10]["s"])
        self.assertAlmostEqual(a, round((w[10]["s"] - 0.3) * FPS) / FPS, places=3)
        self.assertGreaterEqual(b, w[15]["e"] - 1e-6)
        self.assertLessEqual(b, w[16]["s"] + 1e-6)

    def test_yahan_se_playhead_inside_a_word_takes_the_whole_word(self):
        w = speech(SCRIPT)
        fake, ctx = rig(playhead=w[10]["s"] + 0.1)
        say(ctx, "yahan se camera tak kaat do")
        (a, b), = removed(fake)
        self.assertLessEqual(a, w[10]["s"] + 1e-6)

    def test_keep_only_the_part_about(self):
        fake, ctx = rig(playhead=0.0)
        out = say(ctx, "keep only the part about the camera")
        self.assertEqual(len(fake.called("nimbusSequencesDuplicate")), 1)
        rs = removed(fake)
        self.assertEqual(len(rs), 2)
        w = speech(SCRIPT)
        self.assertEqual(rs[0][0], 0.0)
        self.assertGreaterEqual(rs[0][1], w[9]["e"] - 1e-6)
        self.assertLessEqual(rs[0][1], w[10]["s"] + 1e-6)
        self.assertGreaterEqual(rs[1][0], w[13]["e"] - 1e-6)
        self.assertLessEqual(rs[1][0], w[14]["s"] + 1e-6)
        self.assertEqual(rs[1][1], 20.0)
        self.assertIn("copy", out)
        self.assertIn("original is untouched", out)
        self.assertNotIn("separate places", out)

    def test_keep_only_several_regions_keeps_all_and_says_so(self):
        fake, ctx = rig()
        out = say(ctx, "keep only the part about free shipping")      # two sentences: 4-9 and 14-22
        self.assertEqual(len(removed(fake)), 3)
        self.assertIn("2 separate places", out)
        self.assertIn("kept all 2", out)

    def test_keep_only_adjacent_sentences_are_one_region(self):
        words = speech(["camera one is good.", "the camera two is better.", "other stuff here."])
        fake, ctx = rig(words=words)
        out = say(ctx, "keep only the part about the camera")
        rs = removed(fake)
        self.assertEqual(len(rs), 2)                                  # the lead-in silence and the tail; the two camera sentences stay as one
        self.assertNotIn("separate places", out)

    def test_keep_only_works_on_the_duplicate(self):
        fake, ctx = rig()
        say(ctx, "keep only the part about the camera")
        self.assertEqual(fake.timeline["id"], "seq-2")
        order = [f for f, _ in fake.calls if f in ("nimbusSequencesDuplicate", "nimbusCutsApply")]
        self.assertEqual(order, ["nimbusSequencesDuplicate", "nimbusCutsApply"])

    def test_single_cuts_make_no_copy_and_never_ask(self):
        for text in ("cut the part where i say the camera", "delete the sentence about the camera", "remove everything before welcome",
                     "cut the last sentence", "cut from hello to welcome"):
            fake, ctx = rig()
            out = say(ctx, text)                                      # NeedsApproval would raise
            self.assertEqual(fake.called("nimbusSequencesDuplicate"), [], text)
            self.assertEqual(len(fake.called("nimbusCutsApply")), 1, text)
            self.assertIn("Removed", out)

    def test_every_edge_in_every_plan_is_safe(self):
        w = speech(SCRIPT)
        for text in ("cut the part where i say today we talk", "cut the part where i say the", "delete the sentence about shipping",
                     "cut from welcome to great", "remove everything before the camera", "remove everything after is available",
                     "cut the last sentence", "keep only the part about thanks"):
            fake, ctx = rig(playhead=5.0)
            say(ctx, text)
            rs = [(r["start"], r["end"]) for r in plan_of(fake)["removes"] if r["type"] == "video"]
            self.assertTrue(rs, text)
            self.assertSafe(rs, w)

    def test_phrase_not_heard_is_a_plain_reason(self):
        fake, ctx = rig()
        with self.assertRaisesRegex(SkillError, 'I did not hear "unicorns"'):
            say(ctx, "cut the part where i say unicorns")
        self.assertEqual(fake.called("nimbusCutsApply"), [])

    def test_no_clips_there_says_so(self):
        fake, ctx = rig(video=[[("A", 0, 20)]], audio=[[("A", 0, 20)]])
        tl = fake.timeline
        tl["tracks"]["video"][0]["locked"] = True
        tl["tracks"]["audio"][0]["locked"] = True
        with self.assertRaises(SkillError):
            say(ctx, "cut the part where i say camera")


# ================================================================ ambiguity

class Ambiguity(Base):
    def test_nearest_to_the_playhead_wins_and_others_are_listed(self):
        w = speech(SCRIPT)
        fake, ctx = rig(playhead=w[14]["s"] + 0.2)          # on the second "free shipping"
        out = say(ctx, "cut the part where i say free shipping")
        (a, b), = removed(fake)
        self.assertGap((a, b), 13, 16)
        self.assertIn("heard \"free shipping\" 2 times", out)
        self.assertIn(f"used the one at {textcuts.fmt_time(w[14]['s'])}", out)
        self.assertIn(textcuts.fmt_time(w[8]["s"]), out)
        self.assertIn('"next mention"', out)

    def test_playhead_before_picks_the_first(self):
        w = speech(SCRIPT)
        fake, ctx = rig(playhead=0.0)
        say(ctx, "cut the part where i say free shipping")
        (a, b), = removed(fake)
        self.assertGap((a, b), 7, 10)

    def test_tie_goes_to_the_earlier_hit(self):
        hits = [textcuts.Hit(0, 0, 1.0, 2.0), textcuts.Hit(1, 1, 5.0, 6.0)]
        best, others = textcuts.choose(hits, 3.5)
        self.assertEqual(best.s, 1.0)
        self.assertEqual([h.s for h in others], [5.0])

    def test_one_hit_has_no_note(self):
        fake, ctx = rig()
        out = say(ctx, "cut the part where i say camera")
        self.assertNotIn("nearest the playhead", out)

    def test_range_with_two_starts_uses_the_nearest(self):
        words = speech(["alpha one", "beta two", "alpha three", "beta four"])
        w = words
        fake, ctx = rig(words=words, playhead=w[4]["s"])
        out = say(ctx, "cut from alpha to beta")
        (a, b), = removed(fake)
        self.assertGreaterEqual(a, w[3]["e"] - 1e-6)
        self.assertLessEqual(a, w[4]["s"] + 1e-6)
        self.assertGreaterEqual(b, w[5]["e"] - 1e-6)
        self.assertIn("nearest the playhead", out)

    def test_next_mention_after_a_cut_moves_the_playhead(self):
        fake, ctx = rig(playhead=0.0)
        say(ctx, "cut the part where i say free shipping")
        self.assertEqual(textcuts.LAST["phrase"], "free shipping")


# ================================================================ ripple, group, read-back

class Applying(Base):
    def test_ripple_is_the_default_and_closes_the_gap(self):
        fake, ctx = rig()
        before = fake.timeline["seconds"]
        out = say(ctx, "cut the part where i say the camera is great")
        plan = plan_of(fake)
        self.assertTrue(plan["shifts"])
        self.assertLess(fake.timeline["seconds"], before)
        self.assertNotIn("Check it", out)
        self.assertIn("sequence is now", out)
        self.assertIn("(was 0:20.0)", out)

    def test_and_leave_a_gap_keeps_the_hole(self):
        fake, ctx = rig()
        out = say(ctx, "cut the part where i say the camera is great and leave a gap")
        plan = plan_of(fake)
        self.assertEqual(plan["shifts"], [])
        self.assertTrue(plan["removes"])
        self.assertEqual(fake.timeline["seconds"], 20.0)
        self.assertIn("gap left", out)

    def test_all_phrases_accept_leave_a_gap(self):
        for text in ("delete the sentence about the camera and leave a gap", "cut from hello to welcome and leave a gap",
                     "remove everything before the camera and leave a gap", "cut the last sentence and leave a gap",
                     "remove this sentence and leave a gap"):
            fake, ctx = rig(playhead=5.3)
            say(ctx, text)
            self.assertEqual(plan_of(fake)["shifts"], [], text)

    def test_ripple_flag_on_the_tool(self):
        fake, ctx = rig()
        run_tool("text_cut", {"action": "part", "from_text": "camera", "ripple": False}, ctx)
        self.assertEqual(plan_of(fake)["shifts"], [])

    def test_both_linked_tracks_are_cut_together(self):
        fake, ctx = rig()
        say(ctx, "delete the sentence about the camera")
        self.assertEqual(removed(fake, "video"), removed(fake, "audio"))
        v = fake.timeline["tracks"]["video"][0]["clips"]
        a = fake.timeline["tracks"]["audio"][0]["clips"]
        self.assertEqual([(round(c["start"], 3), round(c["end"], 3)) for c in v], [(round(c["start"], 3), round(c["end"], 3)) for c in a])

    def test_leading_article_is_part_of_the_cut_but_not_required_to_find(self):
        w = speech(SCRIPT)
        fake, ctx = rig(playhead=w[10]["s"])
        say(ctx, "cut the part where i say the camera")             # "the camera": words 10-11, both go
        (a, b), = removed(fake)
        self.assertLessEqual(a, w[10]["s"])
        self.assertGreaterEqual(b, w[11]["e"] - 1e-6)
        fake, ctx = rig(words=speech(["welcome back everyone", "intro starts now"]))
        say(ctx, "remove everything before the intro")              # transcript has "intro" with no article before it? it does not matter
        self.assertTrue(removed(fake))
        fake, ctx = rig(words=speech(["welcome back everyone", "pricing starts now"]))
        say(ctx, "remove everything before the pricing")           # "the pricing" is not in the transcript: falls back to "pricing"
        self.assertTrue(removed(fake))

    def test_snapshot_is_attempted_once_per_command(self):
        for text in ("cut the last sentence", "keep only the part about the camera"):
            fake, ctx = rig()
            say(ctx, text)
            self.assertEqual(len(fake.called("nimbusSnapshotTake")), 1, text)

    def test_one_undo_group_per_command(self):
        for text in ("cut the part where i say the camera", "keep only the part about the camera", "cut the last sentence"):
            HISTORY.items = []
            fake, ctx = rig()
            say(ctx, text)
            self.assertEqual(len(HISTORY.items), 1, text)
        label, steps, _t = HISTORY.pop()[:3]
        self.assertGreater(steps, 0)

    def test_group_label(self):
        HISTORY.items = []
        fake, ctx = rig()
        say(ctx, "cut the last sentence")
        self.assertEqual(HISTORY.items[-1][0], "Cut by text")

    def test_readback_reports_seconds_clips_and_duration(self):
        fake, ctx = rig()
        n0 = sum(len(t["clips"]) for k in ("video", "audio") for t in fake.timeline["tracks"][k])
        out = say(ctx, "delete the sentence about the camera")
        n1 = sum(len(t["clips"]) for k in ("video", "audio") for t in fake.timeline["tracks"][k])
        (a, b), = removed(fake)
        self.assertIn(f"Removed {textcuts.fmt_len(b - a)}", out)
        self.assertIn(f"with {n1} clips (was {n0})", out)
        self.assertIn(f"is now {textcuts.fmt_time(fake.timeline['seconds'])}", out)

    def test_a_short_sequence_that_did_not_shrink_is_flagged(self):
        fake, ctx = rig()
        real = simulate(fake.timeline)

        def broken(args):
            r = real(args)
            for t in fake.timeline["tracks"]["video"] + fake.timeline["tracks"]["audio"]:
                for c in t["clips"]:
                    pass
            fake.timeline["seconds"] = 20.0                # the host said it moved but the sequence kept its length
            return r
        fake.on("nimbusCutsApply", broken)
        out = say(ctx, "delete the sentence about the camera")
        self.assertIn("Check it", out)

    def test_host_failure_is_a_skill_error(self):
        fake, ctx = rig()
        fake.on("nimbusCutsApply", {"verified": False, "problems": ["V1 is locked"], "undoSteps": 0, "razors": [], "removed": [], "shifted": []})
        with self.assertRaisesRegex(SkillError, "did not finish"):
            say(ctx, "cut the last sentence")

    def test_duplicate_that_opens_differently_stops_before_cutting(self):
        fake, ctx = rig()
        fake.on("nimbusSequencesDuplicate", {"verified": False, "problems": ["no copy"], "id": "x", "name": "x"})
        with self.assertRaisesRegex(SkillError, "nothing was cut"):
            say(ctx, "keep only the part about the camera")
        self.assertEqual(fake.called("nimbusCutsApply"), [])

    def test_failed_duplicate_reopens_the_original(self):
        fake, ctx = rig()
        fake.on("nimbusSequencesDuplicate", {"verified": False, "problems": ["no copy"], "id": "x", "name": "x"})
        fake.on("nimbusSequencesOpen", {"verified": True})
        with self.assertRaisesRegex(SkillError, "nothing was cut"):
            say(ctx, "keep only the part about the camera")
        self.assertEqual(len(fake.called("nimbusSequencesOpen")), 1)

    def test_copy_name_is_made_unique(self):
        fake, ctx = rig()
        fake.on("nimbusSequencesList", {"sequences": [{"name": "Sequence 01 - kept"}]})
        say(ctx, "keep only the part about the camera")
        self.assertEqual(fake.called("nimbusSequencesDuplicate")[0]["newName"], "Sequence 01 - kept 2")

    def test_find_fails_when_premiere_reads_back_another_playhead(self):
        fake, ctx = rig()
        fake.on("setPlayheadPosition", {"seconds": 99.0})
        with self.assertRaisesRegex(SkillError, "did not move the playhead"):
            say(ctx, "where did i say free shipping")

    def test_locked_track_is_reported_not_moved(self):
        video = [[("A", 0, 20)], [("B-roll", 0, 20)]]
        fake, ctx = rig(video=video, lookup={"/media/A.mp4": speech(SCRIPT)})
        fake.timeline["tracks"]["video"][1]["locked"] = True
        out = say(ctx, "delete the sentence about the camera")
        self.assertIn("locked", out)
        self.assertEqual([r for r in plan_of(fake)["removes"] if r["index"] == 1], [])

    def test_other_tracks_ripple_along(self):
        video = [[("A", 0, 20)], [("B-roll", 0, 20)]]
        fake, ctx = rig(video=video, lookup={"/media/A.mp4": speech(SCRIPT)})
        say(ctx, "delete the sentence about the camera")
        self.assertEqual(removed(fake, "video", 0), removed(fake, "video", 1))

    def test_multi_region_plan_shifts_last_range_first(self):
        fake, ctx = rig()
        say(ctx, "keep only the part about free shipping")
        starts = [r["start"] for r in plan_of(fake)["shifts"] if r["type"] == "video"]
        self.assertEqual(starts, sorted(starts, reverse=True))
        self.assertEqual(len(starts), 2)           # the last range reaches the end of the clip: nothing after it to move

    def test_keep_only_leaves_one_contiguous_timeline_of_the_kept_length(self):
        fake, ctx = rig()
        say(ctx, "keep only the part about free shipping")
        for kind in ("video", "audio"):
            clips = fake.timeline["tracks"][kind][0]["clips"]
            self.assertEqual(len(clips), 2)
            self.assertAlmostEqual(clips[0]["start"], 0.0, places=6)
            self.assertAlmostEqual(clips[0]["end"], clips[1]["start"], places=6)
        gone = sum(b - a for a, b in removed(fake))
        self.assertAlmostEqual(fake.timeline["seconds"], 20.0 - gone, places=5)

    def test_trimmed_multi_clip_cut_removes_the_right_clip_parts(self):
        a = [{"w": w["w"], "s": w["s"] + 10, "e": w["e"] + 10} for w in speech(SCRIPT[:3])]
        video = [[{"name": "A", "start": 0.0, "end": 10.0, "inPoint": 10.0, "outPoint": 20.0, "mediaPath": "/m/A.mp4"},
                  {"name": "B", "start": 10.0, "end": 20.0, "inPoint": 0.0, "outPoint": 10.0, "mediaPath": "/m/B.mp4"}]]
        b = speech(SCRIPT[3:], start=0.5)
        fake, ctx = rig(video=video, audio=[], lookup={"/m/A.mp4": a, "/m/B.mp4": b})
        out = say(ctx, "cut the part where i say the camera is great")
        (s, e), = removed(fake)
        self.assertGreater(s, 0.0)
        self.assertLess(e, 10.5)                 # ends in the pause before the first word of clip B
        self.assertGreater(e, 10.0)
        self.assertIn("Removed", out)

    def test_speed_2x_cut_uses_timeline_time(self):
        w = speech(["alpha beta gamma delta epsilon zeta"], start=2.0, word=0.5, gap=0.2)
        video = [[{"name": "S", "start": 0.0, "end": 10.0, "inPoint": 0.0, "outPoint": 20.0, "speed": 2.0, "mediaPath": "/m/S.mp4"}]]
        fake, ctx = rig(video=video, audio=[], lookup={"/m/S.mp4": w})
        say(ctx, "cut the part where i say gamma")
        (s, e), = removed(fake)
        gamma = w[2]
        self.assertGreaterEqual(s, w[1]["e"] / 2 - 1e-6)
        self.assertLessEqual(s, gamma["s"] / 2 + 1e-6)
        self.assertGreaterEqual(e, gamma["e"] / 2 - 1e-6)
        self.assertLessEqual(e, w[3]["s"] / 2 + 1e-6)


# ================================================================ tool, find, next

class Tool(Base):
    def test_tool_registered_with_documented_params(self):
        t = editing.TOOLS["text_cut"]
        for k in ("action", "from_text", "to_text", "topic", "ripple"):
            self.assertIn(k, t.params)

    def test_tool_range(self):
        fake, ctx = rig()
        run_tool("text_cut", {"action": "range", "from_text": "today", "to_text": "camera"}, ctx)
        (a, b), = removed(fake)
        self.assertGap((a, b), 3, 12)

    def test_tool_actions(self):
        for args in ({"action": "part", "from_text": "camera"}, {"action": "sentence", "topic": "camera"},
                     {"action": "before", "from_text": "camera"}, {"action": "after", "from_text": "camera"},
                     {"action": "keep", "topic": "camera"}, {"action": "last_sentence"}):
            fake, ctx = rig()
            out = run_tool("text_cut", args, ctx)
            self.assertIn("Removed", out, args)

    def test_bad_action(self):
        fake, ctx = rig()
        with self.assertRaises(SkillError):
            run_tool("text_cut", {"action": "explode"}, ctx)

    def test_find_jumps_and_lists_hits(self):
        w = speech(SCRIPT)
        fake, ctx = rig(playhead=0.0)
        out = run_tool("text_cut", {"action": "find", "from_text": "free shipping"}, ctx)
        self.assertEqual(fake.timeline["playhead"], round(w[8]["s"], 4))
        self.assertIn("2 times", out)
        self.assertIn(textcuts.fmt_time(w[14]["s"]), out)
        self.assertIn("next mention", out)

    def test_next_and_previous(self):
        w = speech(SCRIPT)
        fake, ctx = rig(playhead=0.0)
        run_tool("text_cut", {"action": "find", "from_text": "free shipping"}, ctx)
        run_tool("text_cut", {"action": "next"}, fake.context())            # a new request each time, like the bar does
        self.assertEqual(fake.timeline["playhead"], round(w[14]["s"], 4))
        out = run_tool("text_cut", {"action": "next"}, fake.context())      # wraps
        self.assertEqual(fake.timeline["playhead"], round(w[8]["s"], 4))
        self.assertIn("wrapped", out)
        run_tool("text_cut", {"action": "previous"}, fake.context())
        self.assertEqual(fake.timeline["playhead"], round(w[14]["s"], 4))

    def test_next_without_a_search(self):
        fake, ctx = rig()
        with self.assertRaisesRegex(SkillError, "find where"):
            run_tool("text_cut", {"action": "next"}, ctx)

    def test_find_command_where_did_i_say(self):
        fake, ctx = rig()
        out = say(ctx, "where did i say the camera")
        self.assertIn("Heard", out)
        self.assertEqual(fake.called("nimbusCutsApply"), [])

    def test_find_not_heard(self):
        fake, ctx = rig()
        with self.assertRaises(SkillError):
            run_tool("text_cut", {"action": "find", "from_text": "unicorn"}, ctx)


# ================================================================ routing

class Routing(unittest.TestCase):
    def route(self, text):
        m = match(text)
        return m[0].name if m else None

    def test_phrases(self):
        table = {
            "cut from hello to welcome": "textcut_range",
            "remove everything from today to camera": "textcut_range",
            'delete from "free shipping" to "thanks"': "textcut_range",
            "cut the part where i say free shipping": "textcut_part",
            "remove the bit where i said sorry": "textcut_part",
            "delete the sentence about shipping": "textcut_sentence",
            "cut the sentence where i mention the camera": "textcut_sentence",
            "remove everything before hello": "textcut_before",
            "cut everything up to the intro": "textcut_before",
            "remove everything after thanks for watching": "textcut_after",
            "keep only the part about pricing": "textcut_keep",
            "keep just the bit about the camera": "textcut_keep",
            "cut the last sentence": "textcut_last_sentence",
            "remove this sentence": "textcut_this_sentence",
            "yahan se free shipping tak kaat do": "textcut_here_to",
            "yahan se thanks tak hata do": "textcut_here_to",
            "please remove everything before hello": "textcut_before",
            "where did i say pricing": "textcut_find",
        }
        for text, name in table.items():
            self.assertEqual(self.route(text), name, text)

    def test_gap_slot(self):
        m = match("cut from hello to welcome and leave a gap")
        self.assertEqual(m[1]["y"], "welcome")
        self.assertTrue(m[1]["gap"])
        self.assertEqual(match("cut from hello to welcome")[1].get("gap"), None)

    def test_quotes_are_dropped(self):
        m = match('cut the part where i say "free shipping"')
        self.assertEqual(m[1]["x"], "free shipping")


if __name__ == "__main__":
    unittest.main()
