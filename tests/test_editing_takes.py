"""editing/takes.py: sentence/grouping/scoring/range planning (no Premiere) and handlers against a FakePremiere."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import NeedsApproval, SkillError, match, run_command, run_tool, takes  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def say(text, t0, step=0.35, pauses=None):
    """Words [{w,s,e}] for a text: each word 0.3 s long, step apart; pauses {word_index: extra_seconds} before a word."""
    out, t = [], t0
    for i, w in enumerate(text.split()):
        t += (pauses or {}).get(i, 0.0)
        out.append({"w": w, "s": round(t, 3), "e": round(t + 0.3, 3)})
        t += step
    return out


LINE = "So today we are going to talk about how to edit faster"
# Take 1: filler + stumble + hesitation; take 2: clean; take 3: cut off. Then an unrelated line.
T1 = say("So today we are going to um um talk about how to edit faster.", 1.0, pauses={9: 0.6})
T2 = say(LINE + ".", 9.0)
T3 = say("So today we are going to talk", 17.0)
OTHER = say("Next you need a decent microphone and a quiet room.", 24.0)
WORDS = T1 + T2 + T3 + OTHER


def sents(words=WORDS):
    return takes.build_sentences(words, 0)


class Pure(unittest.TestCase):
    def test_sentences_split_on_pause_and_punctuation(self):
        s = sents()
        self.assertEqual(len(s), 4)
        self.assertEqual([x["start"] for x in s], [1.0, 9.0, 17.0, 24.0])
        self.assertEqual((s[1]["first"], s[1]["last"]), (len(T1), len(T1) + len(T2) - 1))

    def test_restart_without_a_pause_is_split(self):
        ws = say("So today we are going to so today we are going to talk about it", 0.0)
        s = takes.build_sentences(ws)
        self.assertEqual(len(s), 2)
        self.assertEqual(s[1]["text"], "so today we are going to talk about it")

    def test_restart_split_keeps_the_filler_with_the_new_take(self):
        ws = say("So today we are um so today we are going", 0.0)
        parts = takes.split_restarts(ws)
        self.assertEqual([len(p) for p in parts], [4, 6])
        self.assertEqual(parts[1][0]["w"], "um")

    def test_grouping_finds_the_three_takes_not_the_other_line(self):
        g = takes.group_sentences(sents())
        self.assertEqual(len(g), 1)
        self.assertEqual([s["start"] for s in g[0]], [1.0, 9.0, 17.0])

    def test_short_or_different_lines_do_not_group(self):
        a = takes.build_sentences(say("Yes of course.", 0) + say("Yes of course.", 10))
        self.assertEqual(takes.group_sentences(a), [])       # fewer than 4 words: too easy to be a coincidence
        b = takes.build_sentences(say("We shoot at dawn every single day.", 0) + say("The weather forecast looks terrible tomorrow.", 10))
        self.assertEqual(takes.group_sentences(b), [])

    def test_strict_sensitivity_rejects_a_loose_match(self):
        a = takes.build_sentences(say("We shoot at dawn every single day.", 0) + say("We shoot at dawn every day of the week.", 10))
        self.assertEqual(len(takes.group_sentences(a, *takes.SENSITIVITY["normal"])), 1)
        self.assertEqual(takes.group_sentences(a, *takes.SENSITIVITY["strict"]), [])

    def test_scores_prefer_the_clean_complete_take(self):
        g = takes.group_sentences(sents())[0]
        ts = takes.score_group(g)
        s1, s2, s3 = (t["score"] for t in ts)
        self.assertGreater(s2, s1)
        self.assertGreater(s2, s3)
        self.assertEqual(takes.choose(ts), 1)
        self.assertEqual(takes.choose(ts, "last"), 2)
        self.assertEqual(takes.choose(ts, "first"), 0)
        self.assertTrue(any("filler" in w for w in ts[0]["why"]))
        self.assertTrue(any("does not finish" in w for w in ts[2]["why"]))
        self.assertTrue(any("of the line" in w for w in ts[2]["why"]))
        self.assertEqual(ts[1]["why"], [])

    def test_ties_go_to_the_later_take(self):
        a = takes.build_sentences(say(LINE + ".", 0) + say(LINE + ".", 10))
        ts = takes.score_group(takes.group_sentences(a)[0])
        self.assertEqual(ts[0]["score"], ts[1]["score"])
        self.assertEqual(takes.choose(ts), 1)

    def test_stats(self):
        st = takes.delivery_stats(T1)
        self.assertEqual(st["fillers"], ["um", "um"])
        self.assertEqual(st["stumbles"], 0)        # "um um" is filler, not a stumble
        self.assertEqual(st["minor_pauses"], 1)
        self.assertTrue(st["finished"])
        st2 = takes.delivery_stats(say("I I think the-", 0))
        self.assertEqual(st2["stumbles"], 2)       # repeated word + cut-off word
        self.assertEqual(takes.delivery_stats(say("you know it is fine", 0))["fillers"], ["you know"])

    def test_pace(self):
        self.assertEqual(takes.pace_score(2.8), 1.0)
        self.assertLess(takes.pace_score(1.0), 0.5)
        self.assertLess(takes.pace_score(5.0), 0.5)

    def test_to_timeline_respects_in_out_and_speed(self):
        words = [{"w": "a", "s": 9.0, "e": 9.4}, {"w": "b", "s": 10.0, "e": 10.4}, {"w": "c", "s": 14.0, "e": 14.4}, {"w": "d", "s": 21.0, "e": 21.4}]
        clip = {"start": 100.0, "inPoint": 10.0, "outPoint": 20.0, "speed": 2.0}
        out = takes.to_timeline(words, clip)
        self.assertEqual([w["w"] for w in out], ["b", "c"])
        self.assertEqual(out[0]["s"], 100.0)
        self.assertEqual(out[1]["s"], 102.0)       # 4 s of file at double speed = 2 s of timeline

    def test_plan_ranges_cuts_in_the_pauses_and_never_through_a_word(self):
        clips = [{"start": 0.0, "end": 40.0, "words": WORDS}]
        s = sents()
        ranges = takes.plan_ranges(clips, [s[0], s[2]], 30.0)
        self.assertEqual(len(ranges), 2)
        for a, b in ranges:
            for w in WORDS:
                inside = a < w["s"] and w["e"] < b
                straddle = (w["s"] < a < w["e"]) or (w["s"] < b < w["e"])
                self.assertFalse(straddle, (a, b, w))
                if inside:
                    self.assertIn(w, T1 + T3)
        self.assertEqual(ranges[0][0], 0.0)        # take 1 is first in the clip: lead-in goes too
        self.assertAlmostEqual(ranges[0][1], 8.65 - 0.0, delta=0.9)
        # all of take 1 and 3 is covered
        self.assertTrue(ranges[0][0] <= T1[0]["s"] and ranges[0][1] >= T1[-1]["e"])
        self.assertTrue(ranges[1][0] <= T3[0]["s"] and ranges[1][1] >= T3[-1]["e"])

    def test_adjacent_losers_merge_into_one_range(self):
        clips = [{"start": 0.0, "end": 40.0, "words": WORDS}]
        s = sents()
        r = takes.plan_ranges(clips, [s[2], s[3]], 30.0)
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0][1], 40.0)

    def test_losers_with_only_silence_between_merge(self):
        ws = say("alpha beta gamma delta epsilon.", 0) + say("zeta eta theta iota kappa.", 9) + say("lambda mu nu xi omicron.", 20)
        clips = [{"start": 0.0, "end": 30.0, "words": ws}]
        s = takes.build_sentences(ws)
        r = takes.plan_ranges(clips, [s[0], s[1]], 30.0)
        self.assertEqual(len(r), 1)
        r2 = takes.plan_ranges(clips, [s[0], s[2]], 30.0)      # kept words between: two ranges
        self.assertEqual(len(r2), 2)

    def test_ranges_across_two_clips_stay_separate_and_map_to_each_clip(self):
        w1 = say("one two three four five.", 0)
        w2 = say("six seven eight nine ten.", 12)
        clips = [{"start": 0.0, "end": 5.0, "words": w1}, {"start": 12.0 - 0.5, "end": 17.0, "words": w2}]
        s = takes.build_sentences(w1, 0) + takes.build_sentences(w2, 1)
        r = takes.plan_ranges(clips, [s[1]], 30.0)
        self.assertEqual(r, [(11.5, 17.0)])

    def test_tiny_ranges_are_dropped(self):
        ws = say("alpha beta gamma delta epsilon.", 0.0)
        clips = [{"start": 0.0, "end": 1.7, "words": ws}]
        s = takes.build_sentences(ws)
        one_word = dict(s[0], first=2, last=2)
        r = takes.plan_ranges(clips, [one_word], 30.0)
        self.assertEqual(len(r), 1)                       # a single word is still longer than 2 frames

    def test_report_names_times_and_reasons(self):
        g = takes.group_sentences(sents())[0]
        ts = takes.score_group(g)
        k = takes.choose(ts)
        for i, t in enumerate(ts):
            t["keep"] = i == k
        text = takes.describe_group({"text": g[0]["text"], "takes": ts, "kept": k}, 1)
        self.assertIn("kept take 2 at 0:09.0", text)
        self.assertIn("0:01.0", text)
        self.assertIn("0:17.0", text)
        self.assertIn("filler", text)

    def test_fmt(self):
        self.assertEqual(takes.fmt_t(75.3), "1:15.3")
        self.assertEqual(takes.fmt_t(59.99), "1:00.0")


# ---------------------------------------------------------------- handlers with a fake Premiere

class Rig:
    """One 40 s clip on V1/A1 (file talking.mp4) and a transcript; fake duplicate + apply that shorten the timeline."""

    def __init__(self, locked=False, apply_ok=True, short=False):
        tl = make_timeline(video=[[("talk", 0, 40)]], audio=[[("talk", 0, 40)], [("music", 0, 40)]])
        tl["tracks"]["audio"][1]["clips"][0]["mediaPath"] = "/media/music.mp3"
        tl["tracks"]["audio"][1]["muted"] = True
        tl["tracks"]["video"][0]["clips"][0]["mediaPath"] = "/media/talk.mp4"
        tl["tracks"]["audio"][0]["clips"][0]["mediaPath"] = "/media/talk.mp4"
        self.fake = FakePremiere(tl)
        self.plan = None

        def dup(args):
            self.name = args["newName"]
            return {"id": "seq-2", "name": args["newName"], "source": tl["name"], "verified": True, "problems": []}

        def apply(args):
            self.plan = json.loads(args["planJson"])
            if not apply_ok:
                return {"done": 1, "total": len(self.plan["ranges"]), "problems": ["A1 is locked: unlock it first"], "verified": False, "undoSteps": 0}
            gone = sum(r["end"] - r["start"] for r in self.plan["ranges"])
            tl["seconds"] = tl["seconds"] - gone + (5 if short else 0)
            return {"done": len(self.plan["ranges"]), "total": len(self.plan["ranges"]), "removedSeconds": gone,
                    "problems": [], "verified": True, "undoSteps": 7, "lengthBefore": 40, "lengthAfter": 40 - gone}

        self.fake.on("nimbusTakesDuplicate", dup).on("nimbusTakesApply", apply)
        self.fake.on("addSequenceMarker", lambda a: {"verified": True, "time": json.loads(a["paramsJson"])["time"]})
        self.calls_transcribe = []
        self._orig = takes.transcribe_words
        takes.transcribe_words = self._transcribe

    def _transcribe(self, ctx, path):
        self.calls_transcribe.append(path)
        return WORDS

    def close(self):
        takes.transcribe_words = self._orig

    def ctx(self, **kw):
        return self.fake.context(**kw)


class Handlers(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()
        self.addCleanup(self.rig.close)

    def test_find_reports_and_changes_nothing(self):
        msg = run_tool("takes_find", {}, self.rig.ctx())
        self.assertIn("1 line said more than once", msg)
        self.assertIn("kept take 2 at 0:09.0", msg)
        self.assertEqual(self.rig.calls_transcribe, ["/media/talk.mp4"])      # the muted music track is not transcribed
        self.assertFalse(self.rig.fake.called("nimbusTakesApply"))
        self.assertFalse(self.rig.fake.called("addSequenceMarker"))

    def test_find_with_mark_adds_one_marker_per_take_green_best_red_weaker(self):
        ctx = self.rig.ctx()
        msg = run_tool("takes_find", {"mark": "true"}, ctx)
        marks = [json.loads(a["paramsJson"]) for a in self.rig.fake.called("addSequenceMarker")]
        self.assertEqual(len(marks), 3)
        self.assertEqual([m["color"] for m in marks], [1, 0, 1])
        self.assertEqual(marks[1]["name"], "Best take 2/3")
        self.assertIn("Marked 3 takes", msg)
        self.assertEqual(editing.core.HISTORY.items[-1][0], "Mark takes")

    def test_keep_best_asks_first_and_touches_nothing(self):
        with self.assertRaises(NeedsApproval) as cm:
            run_tool("takes_keep_best", {}, self.rig.ctx())
        self.assertIn("COPY", cm.exception.summary)
        self.assertIn("original stays untouched", cm.exception.summary)
        self.assertEqual(len(cm.exception.details), 1)
        self.assertFalse(self.rig.fake.called("nimbusTakesDuplicate"))
        self.assertFalse(self.rig.fake.called("nimbusTakesApply"))

    def test_keep_best_when_approved_duplicates_then_cuts_the_losers(self):
        before = len(editing.core.HISTORY.items)
        msg = run_tool("takes_keep_best", {"name": "Cut 2"}, self.rig.ctx(approved=True))
        order = [f for f, _ in self.rig.fake.calls if f.startswith("nimbusTakes")]
        self.assertEqual(order, ["nimbusTakesDuplicate", "nimbusTakesApply"])
        self.assertEqual(self.rig.fake.called("nimbusTakesDuplicate")[0]["newName"], "Cut 2")
        ranges = self.rig.plan["ranges"]
        self.assertEqual(len(ranges), 2)
        self.assertLess(ranges[0]["end"], T2[0]["s"])                  # take 1 goes, take 2 stays
        self.assertGreater(ranges[1]["start"], T2[-1]["e"])
        self.assertTrue(all(ranges[i]["end"] <= ranges[i + 1]["start"] for i in range(len(ranges) - 1)))
        self.assertIn("Original Sequence 01 untouched", msg)
        self.assertIn("Cut 2", msg)
        self.assertEqual(len(editing.core.HISTORY.items), before + 1)
        self.assertEqual(editing.core.HISTORY.items[-1][0], "Keep best takes")

    def test_keep_last_overrides_the_score(self):
        run_tool("takes_keep_best", {"keep": "last"}, self.rig.ctx(approved=True))
        r = self.rig.plan["ranges"]
        self.assertEqual(len(r), 1)                       # takes 1 and 2 are side by side: one range
        self.assertLessEqual(r[0][("start")], T1[0]["s"])
        self.assertGreaterEqual(r[0]["end"], T2[-1]["e"])
        self.assertLessEqual(r[0]["end"], T3[0]["s"])      # take 3 (the last) stays

    def test_default_name_and_default_instant_command(self):
        msg = run_command(*match("keep the best takes"), ctx=self.rig.ctx(approved=True))
        self.assertEqual(self.rig.fake.called("nimbusTakesDuplicate")[0]["newName"], "Sequence 01 - best takes")
        self.assertIn("Sequence 01 - best takes", msg)

    def test_premiere_failure_is_reported_and_original_untouched(self):
        rig = Rig(apply_ok=False)
        self.addCleanup(rig.close)
        with self.assertRaises(SkillError) as cm:
            run_tool("takes_keep_best", {}, rig.ctx(approved=True))
        self.assertIn("unlock it first", str(cm.exception))
        self.assertIn("untouched", str(cm.exception))

    def test_a_wrong_length_after_the_cut_is_not_claimed_as_success(self):
        rig = Rig(short=True)
        self.addCleanup(rig.close)
        with self.assertRaises(SkillError) as cm:
            run_tool("takes_keep_best", {}, rig.ctx(approved=True))
        self.assertIn("expected", str(cm.exception))

    def test_unverified_duplicate_stops_before_any_cut(self):
        self.rig.fake.on("nimbusTakesDuplicate", {"id": "x", "name": "n", "verified": False, "problems": ["Premiere did not switch to it"]})
        with self.assertRaises(SkillError):
            run_tool("takes_keep_best", {}, self.rig.ctx(approved=True))
        self.assertFalse(self.rig.fake.called("nimbusTakesApply"))

    def test_no_repeats_is_a_plain_answer(self):
        takes.transcribe_words = lambda ctx, p: OTHER
        msg = run_tool("takes_keep_best", {}, self.rig.ctx())
        self.assertIn("No line is said more than once", msg)

    def test_bad_arguments(self):
        with self.assertRaises(SkillError):
            run_tool("takes_find", {"sensitivity": "wild"}, self.rig.ctx())
        with self.assertRaises(SkillError):
            run_tool("takes_keep_best", {"keep": "second"}, self.rig.ctx())
        with self.assertRaises(SkillError):
            run_tool("takes_find", {"track": "a9"}, self.rig.ctx())
        with self.assertRaises(SkillError):
            run_tool("takes_find", {"track": "banana"}, self.rig.ctx())

    def test_untranscribable_clip_is_skipped_with_a_note(self):
        def boom(ctx, path):
            raise SkillError("this file has no sound to transcribe")
        takes.transcribe_words = boom
        with self.assertRaises(SkillError) as cm:
            run_tool("takes_find", {}, self.rig.ctx())
        self.assertIn("could not hear any speech", str(cm.exception))

    def test_empty_timeline(self):
        fake = FakePremiere(make_timeline(video=[[]], audio=[[]]))
        with self.assertRaises(SkillError):
            run_tool("takes_find", {}, fake.context())


class Selection(unittest.TestCase):
    def test_speech_clips_prefer_unmuted_audio_and_skip_duplicates_and_disabled(self):
        tl = make_timeline(video=[[("v", 0, 5)]], audio=[[("a", 0, 5), {"name": "off", "start": 5.0, "end": 8.0, "inPoint": 0.0, "outPoint": 3.0, "enabled": False}]])
        got = takes.speech_clips(tl)
        self.assertEqual([c["name"] for c in got], ["a"])
        self.assertEqual(got[0]["trackType"], "audio")

    def test_music_and_effects_tracks_are_not_listened_to_for_retakes(self):
        tl = make_timeline(audio=[[("voice", 0, 5)], [("song", 0, 5)], [("boom", 0, 5)]])
        tl["tracks"]["audio"][1]["name"] = "Music"
        tl["tracks"]["audio"][2]["name"] = "SFX 2"
        self.assertEqual([c["name"] for c in takes.speech_clips(tl)], ["voice"])
        # when every track looks like music there is nothing else to listen to, so they are kept
        tl["tracks"]["audio"][0]["name"] = "BGM"
        self.assertEqual(len(takes.speech_clips(tl)), 3)
        # naming a track always wins
        self.assertEqual([c["name"] for c in takes.speech_clips(tl, "a2")], ["song"])

    def test_falls_back_to_video_and_honours_a_named_track(self):
        tl = make_timeline(video=[[("v", 0, 5)], [("w", 0, 5)]], audio=[])
        self.assertEqual([c["name"] for c in takes.speech_clips(tl)], ["v", "w"])
        self.assertEqual([c["name"] for c in takes.speech_clips(tl, "v2")], ["w"])


class Routing(unittest.TestCase):
    def test_every_example_reaches_its_own_command(self):
        mine = [c for c in editing.core.COMMANDS if c.name.startswith("takes_")]
        self.assertGreaterEqual(len(mine), 5)
        for c in mine:
            self.assertGreaterEqual(len(c.examples), 2, c.name)
            for ex in c.examples:
                m = match(ex)
                self.assertIsNotNone(m, ex)
                self.assertEqual(m[0].name, c.name, ex)

    def test_not_stolen_from_existing_instant_commands(self):
        import premiere
        for c in [c for c in editing.core.COMMANDS if c.name.startswith("takes_")]:
            for ex in c.examples:
                self.assertIsNone(premiere.match_quick(ex) if hasattr(premiere, "match_quick") else None, ex)

    def test_tools_registered_with_descriptions(self):
        for n in ("takes_find", "takes_keep_best"):
            t = editing.core.TOOLS[n]
            self.assertTrue(t.description and t.params)


if __name__ == "__main__":
    unittest.main()
