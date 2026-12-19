"""editing/fillers.py: filler detection, cut planning, command routing and handlers against a FakePremiere
that really applies the plan (cut, close the holes, shorten the sequence)."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import NeedsApproval, SkillError, fillers, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def speech(text, start=0.0, word=0.3, gap=0.1):
    """'so, um, I was like, huge.' -> [{w, s, e}] with even timing. A token '|0.5' before a word adds a pause."""
    out, t = [], start
    for tok in text.split():
        extra = 0.0
        if tok.startswith("|"):
            pause, tok = tok[1:].split("|", 1) if tok.count("|") > 1 else (tok[1:], "")
            extra = float(pause)
            if not tok:
                t += extra
                continue
        t += extra
        out.append({"w": tok, "s": round(t, 3), "e": round(t + word, 3)})
        t += word + gap
    return out


def found(words, **kw):
    return [f.text for f in fillers.analyze(words, **kw)]


class Hesitations(unittest.TestCase):
    def test_um_uh_er_hmm_variants(self):
        w = speech("well um I think uh we Um, should erm go hmm now Uhh okay")
        self.assertEqual(found(w), ["um", "uh", "um", "erm", "hmm", "uhh"])

    def test_real_words_are_not_hesitations(self):
        w = speech("the hum of the summer umbrella her ermine mum")
        self.assertEqual(found(w), [])

    def test_light_level_only_hesitations(self):
        w = speech("um it was like, you know, huge")
        self.assertEqual(found(w, level="light"), ["um"])

    def test_keep_list_wins(self):
        w = speech("um I think uh yes")
        self.assertEqual(found(w, keep=["um"]), ["uh"])

    def test_custom_words_and_phrases(self):
        w = speech("it is kind of big right and sort of red")
        self.assertEqual(found(w, extra=["kind of", "sort of"]), ["kind of", "sort of"])


class ContextWords(unittest.TestCase):
    def test_like_as_verb_or_comparison_stays(self):
        for s in ["I like pizza", "it looks like rain", "we would like to go", "people like him", "he acts like a child",
                  "do you like it", "it was like a movie"]:
            self.assertEqual(found(speech(s)), [], s)

    def test_like_as_filler_goes(self):
        self.assertEqual(found(speech("it was like really cool")), ["like"])
        self.assertEqual(found(speech("and like, we went home")), ["like"])
        self.assertEqual(found(speech("and |0.3|like we went there")), ["like"])

    def test_you_know(self):
        self.assertEqual(found(speech("it was, you know, fine")), ["you know"])
        self.assertEqual(found(speech("we went home you know, and slept")), ["you know"])
        for s in ["do you know him", "as you know the plan", "you know what I mean", "if you know how"]:
            self.assertEqual([x for x in found(speech(s)) if x == "you know"], [], s)

    def test_i_mean(self):
        self.assertEqual(found(speech("it was bad. I mean, really bad")), ["i mean"])
        self.assertEqual(found(speech("that is what I mean")), [])
        self.assertEqual(found(speech("I mean it")), [])

    def test_basically_needs_evidence(self):
        self.assertEqual(found(speech("Basically, we won")), ["basically"])
        self.assertEqual(found(speech("it is basically a car")), [])

    def test_sentence_initial_so_only(self):
        self.assertEqual(found(speech("we left. So, we drove")), ["so"])
        self.assertEqual(found(speech("it is so good")), [])
        self.assertEqual(found(speech("so |0.4|we drove home")), ["so"])
        self.assertEqual(found(speech("so we drove home")), [])                  # plain connective stays
        self.assertEqual(found(speech("so we drove home"), level="aggressive"), ["so"])

    def test_aggressive_lowers_the_bar(self):
        w = speech("it was you know really cool")
        self.assertEqual(found(w), [])
        self.assertEqual(found(w, level="aggressive"), ["you know"])

    def test_every_context_filler_explains_itself(self):
        f = fillers.analyze(speech("and like, we went home"))[0]
        self.assertIn("comma after it", f.reason)
        self.assertEqual(f.kind, "context")


class Hinglish(unittest.TestCase):
    def test_off_for_plain_english(self):
        self.assertEqual(found(speech("wo went to the store, haan, okay")), [])      # no Hindi context: not auto-detected

    def test_auto_detects_hindi(self):
        w = speech("main kal market gaya tha, matlab, wahan bahut bheed thi aur mera kaam nahi hua")
        self.assertEqual(found(w), ["matlab"])

    def test_real_uses_stay(self):
        w = speech("iska matlab kya hai aur mera kaam nahi hua kyunki main busy tha", )
        self.assertEqual(found(w), [])
        w2 = speech("agar tum aaoge toh main aaunga kyunki mera kaam nahi hai")
        self.assertEqual(found(w2), [])

    def test_forced_on(self):
        w = speech("then toh, we left")
        self.assertEqual(found(w, hinglish="true"), ["toh"])
        self.assertEqual(found(w, hinglish="false"), [])

    def test_repeated_wo_and_devanagari(self):
        self.assertEqual(found(speech("wo wo log the"), hinglish="true"), ["wo", "wo"])
        w = speech("मैं कल गया था, मतलब, बहुत भीड़")
        self.assertEqual(found(w), ["मतलब"])
        self.assertEqual(found(speech("उम मैं गया")), ["उम"])

    def test_haan_answer_stays_but_mid_sentence_filler_goes(self):
        self.assertEqual(found(speech("haan, theek hai"), hinglish="true"), [])
        self.assertEqual(found(speech("kal, haan, main gaya"), hinglish="true"), ["haan"])

    def test_yaani_and_accha(self):
        self.assertEqual(found(speech("woh bahut yaani, acha, bada tha"), hinglish="true"), ["yaani", "acha"])


CLIP = {"start": 10.0, "end": 40.0, "inPoint": 0.0, "outPoint": 30.0, "speed": 1.0}


class Planning(unittest.TestCase):
    def cuts(self, words, clip=CLIP, fps=30.0, **kw):
        fl = fillers.analyze(words)
        return fillers.plan_clip(fl, words, clip, fps, **kw)

    def test_cut_lands_on_the_frame_grid_inside_the_neighbours(self):
        w = [{"w": "well", "s": 1.0, "e": 1.3}, {"w": "um", "s": 1.45, "e": 1.85}, {"w": "yes", "s": 2.0, "e": 2.3}]
        cuts, _ = self.cuts(w)
        self.assertEqual(len(cuts), 1)
        c = cuts[0]
        self.assertGreaterEqual(c.start, 10 + 1.3 - 1e-9)
        self.assertLessEqual(c.end, 10 + 2.0 + 1e-9)
        self.assertAlmostEqual(c.start * 30, round(c.start * 30), 6)
        self.assertAlmostEqual(c.end * 30, round(c.end * 30), 6)
        self.assertLess(c.start, 11.45 + 1e-9)       # takes the whole filler
        self.assertGreater(c.end, 11.85 - 1e-9)

    def test_a_natural_pause_is_kept(self):
        w = [{"w": "well", "s": 1.0, "e": 1.3}, {"w": "um", "s": 1.6, "e": 2.0}, {"w": "yes", "s": 2.3, "e": 2.6}]
        c = self.cuts(w)[0][0]
        left_over = (2.3 - 1.3) - (c.end - c.start)        # silence + filler removed, what remains between the words
        self.assertAlmostEqual(left_over, 0.3, delta=0.07)     # half of the 0.6 s of silence stays

    def test_no_pause_means_none_to_keep(self):
        w = [{"w": "well", "s": 1.0, "e": 1.3}, {"w": "um", "s": 1.3, "e": 1.7}, {"w": "yes", "s": 1.7, "e": 2.0}]
        c = self.cuts(w)[0][0]
        self.assertAlmostEqual(c.start, 11.3, delta=1 / 30 + 1e-6)
        self.assertAlmostEqual(c.end, 11.7, delta=1 / 30 + 1e-6)

    def test_adjacent_fillers_are_one_cut(self):
        w = [{"w": "well", "s": 1.0, "e": 1.3}, {"w": "um", "s": 1.4, "e": 1.7}, {"w": "uh", "s": 1.75, "e": 2.0}, {"w": "yes", "s": 2.2, "e": 2.5}]
        cuts, _ = self.cuts(w)
        self.assertEqual(len(cuts), 1)
        self.assertEqual([f.text for f in cuts[0].fillers], ["um", "uh"])

    def test_fillers_split_by_a_real_word_are_two_cuts(self):
        w = [{"w": "um", "s": 1.0, "e": 1.3}, {"w": "I", "s": 1.5, "e": 1.6}, {"w": "uh", "s": 1.8, "e": 2.1}, {"w": "go", "s": 2.3, "e": 2.6}]
        self.assertEqual(len(self.cuts(w)[0]), 2)

    def test_tiny_cuts_are_skipped_with_a_note(self):
        w = [{"w": "well", "s": 1.0, "e": 1.3}, {"w": "um", "s": 1.3, "e": 1.33}, {"w": "yes", "s": 1.33, "e": 1.6}]
        cuts, notes = self.cuts(w)
        self.assertEqual(cuts, [])
        self.assertTrue(notes and "too short" in notes[0])

    def test_speed_and_in_point_map_source_to_timeline(self):
        w = [{"w": "well", "s": 5.0, "e": 5.3}, {"w": "um", "s": 6.0, "e": 6.5}, {"w": "yes", "s": 7.2, "e": 7.5}]
        clip = {"start": 100.0, "end": 110.0, "inPoint": 4.0, "outPoint": 14.0, "speed": 1.0}
        c = self.cuts(w, clip)[0][0]
        self.assertAlmostEqual(c.start, 101.0 + 0.3, delta=0.7)
        self.assertTrue(101.0 <= c.start < c.end <= 103.2 + 1e-6)
        fast = {"start": 100.0, "end": 105.0, "inPoint": 4.0, "outPoint": 14.0, "speed": 2.0}
        f = self.cuts(w, fast)[0][0]
        self.assertTrue(100.65 - 1e-6 <= f.start < f.end <= 101.6 + 1e-6, (f.start, f.end))

    def test_filler_outside_the_clip_is_left_alone(self):
        w = [{"w": "um", "s": 1.0, "e": 1.3}, {"w": "yes", "s": 1.5, "e": 1.8}, {"w": "um", "s": 20.0, "e": 20.3}, {"w": "no", "s": 20.5, "e": 20.8}]
        clip = {"start": 0.0, "end": 10.0, "inPoint": 10.0, "outPoint": 20.0, "speed": 1.0}
        cuts, _ = self.cuts(w, clip)
        self.assertEqual(cuts, [])

    def test_union_merges_overlaps_from_two_clips(self):
        a, b, c = fillers.Cut(1.0, 2.0), fillers.Cut(1.9, 3.0), fillers.Cut(5.0, 5.5)
        u = fillers.union_cuts([c, b, a], 30)
        self.assertEqual([(x.start, x.end) for x in u], [(1.0, 3.0), (5.0, 5.5)])


class Routing(unittest.TestCase):
    def test_phrases(self):
        cases = {
            "remove the filler words": "fillers_remove", "cut all the filler words from this clip": "fillers_remove",
            "please clean up the filler words": "fillers_remove", "get rid of the fillers": "fillers_remove",
            "remove the ums and uhs": "fillers_remove_ums", "take out the ums, uhs and ers": "fillers_remove_ums",
            "cut the ums": "fillers_remove_ums",
            "remove the hinglish filler words": "fillers_remove_hinglish", "cut the hindi fillers from this clip": "fillers_remove_hinglish",
            "how many filler words are there": "fillers_report", "count the filler words": "fillers_report",
            "find the ums": "fillers_report", "filler words report": "fillers_report",
            "mark the filler words": "fillers_mark", "flag the ums and uhs": "fillers_mark",
        }
        for text, name in cases.items():
            m = match(text)
            self.assertIsNotNone(m, text)
            self.assertEqual(m[0].name, name, text)

    def test_does_not_steal_other_commands(self):
        for text in ["add marker", "cut here", "remove silence", "undo", "save project"]:
            m = match(text)
            self.assertFalse(m and m[0].name.startswith("fillers_"), text)

    def test_every_example_routes_to_its_own_command(self):
        for c in editing.COMMANDS:
            if c.module.endswith("fillers"):
                self.assertGreaterEqual(len(c.examples), 2)
                for ex in c.examples:
                    m = match(ex)
                    self.assertTrue(m and m[0].name == c.name, ex)

    def test_tools_registered(self):
        for n in ("fillers_report", "fillers_remove", "fillers_mark"):
            self.assertIn(n, editing.TOOLS)


# ---------------------------------------------------------------- handlers against a fake Premiere

FPS = 30.0
SPOKEN = ("hello everyone um welcome to the show |0.3|uh today we will talk about "
          "it was like, really good and you know, we learned a lot").split(" ")


def words_for():
    return speech(" ".join(SPOKEN), start=0.5)


def rig(video=None, audio=None, selected=("Talk",), locked_audio=(), transcript=None):
    video = video if video is not None else [[("Talk", 0, 20)]]
    audio = audio if audio is not None else [[("Talk", 0, 20)]]
    tl = make_timeline(video=video, audio=audio, fps=FPS, selected=selected)
    for i in locked_audio:
        tl["tracks"]["audio"][i]["locked"] = True
    fake = FakePremiere(tl)
    state = {"active": "seq-1", "copy_made": False}
    seqs = {"seq-1": json.loads(json.dumps(tl))}

    def duplicate(args):
        state["copy_made"] = True
        cp = json.loads(json.dumps(fake.timeline))
        cp["id"], cp["name"] = "seq-2", fake.timeline["name"] + args["suffix"]
        seqs["seq-1"] = json.loads(json.dumps(fake.timeline))
        fake.timeline.clear()
        fake.timeline.update(cp)
        return {"sourceName": seqs["seq-1"]["name"], "name": cp["name"], "id": "seq-2", "index": 1, "active": True}

    def apply(args):
        plan = json.loads(args["planJson"])
        rs = plan["ranges"]
        out = {"problems": [], "undoSteps": 0, "removedClips": 0, "movedClips": 0, "verified": True,
               "removedSeconds": sum(r["end"] - r["start"] for r in rs),
               "fades": {"applied": 0, "skipped": 0, "failed": 0, "tracks": [], "note": ""}}
        for t in plan["tracks"]:
            tr = fake.timeline["tracks"][t["type"]][t["index"]]
            if tr["locked"]:
                out.update(problems=[f"{t['type'][0].upper()}{t['index'] + 1} is locked"], verified=False)
                return out
        for t in plan["tracks"]:
            tr = fake.timeline["tracks"][t["type"]][t["index"]]
            pieces = []
            for c in tr["clips"]:
                cur = [(c["start"], c["end"], c["inPoint"])]
                for r in rs:
                    nxt = []
                    for s, e, ip in cur:
                        if r["end"] <= s or r["start"] >= e:
                            nxt.append((s, e, ip))
                            continue
                        if r["start"] > s:
                            nxt.append((s, r["start"], ip))
                        if r["end"] < e:
                            nxt.append((r["end"], e, ip + (r["end"] - s)))
                    cur = nxt
                for s, e, ip in cur:
                    d = sum(r["end"] - r["start"] for r in rs if r["end"] <= s + 1e-9)
                    pieces.append(dict(c, start=s - d, end=e - d, inPoint=ip, outPoint=ip + (e - s)))
            for i, p in enumerate(pieces):
                p["index"] = i
            tr["clips"] = pieces
            out["undoSteps"] += len(pieces)
            if t["type"] == "audio" and plan["fadeFrames"]:
                out["fades"]["applied"] += len(rs)
                out["fades"]["tracks"].append("A" + str(t["index"] + 1))
        fake.timeline["seconds"] = max([c["end"] for k in ("video", "audio") for tr in fake.timeline["tracks"][k] for c in tr["clips"]] or [0])
        return out

    fake.on("nimbusFillersDuplicate", duplicate).on("nimbusFillersApply", apply)
    fake.on("addSequenceMarker", {"marked": True})
    ws = transcript if transcript is not None else words_for()
    fillers._TRANSCRIBE = lambda path, progress, stopped, language: ws
    return fake, fake.context(), state


class Handlers(unittest.TestCase):
    def tearDown(self):
        fillers._TRANSCRIBE = None

    def test_dry_run_reports_and_changes_nothing(self):
        fake, ctx, st = rig()
        out = run_tool("fillers_report", {}, ctx)
        self.assertIn("filler", out)
        self.assertIn("um x1", out)
        self.assertIn("uh x1", out)
        self.assertIn("like x1", out)
        self.assertIn("you know x1", out)
        self.assertFalse(fake.called("nimbusFillersApply"))
        self.assertFalse(fake.called("nimbusFillersDuplicate"))

    def test_command_reports(self):
        fake, ctx, _ = rig()
        out = run_command(*match("how many filler words are there"), ctx=ctx)
        self.assertIn("4 fillers", out)

    def test_remove_works_on_a_copy_and_verifies(self):
        fake, ctx, st = rig()
        before = fake.timeline["seconds"]
        out = run_command(*match("remove the filler words"), ctx=ctx)
        self.assertTrue(st["copy_made"])
        self.assertIn("4 fillers", out)
        self.assertIn('on a copy named "Sequence 01 - no fillers"', out)
        self.assertIn("original is untouched", out)
        self.assertIn("Crossfaded", out)
        self.assertNotIn("Check it", out)
        self.assertLess(fake.timeline["seconds"], before)
        plan = json.loads(fake.called("nimbusFillersApply")[0]["planJson"])
        self.assertEqual(plan["fadeFrames"], 1)
        self.assertEqual(sorted((t["type"], t["index"]) for t in plan["tracks"]), [("audio", 0), ("video", 0)])
        self.assertEqual(len(plan["ranges"]), 4)
        # video and audio were cut identically (linked, one pair of tracks), and nothing overlaps
        v, a = fake.timeline["tracks"]["video"][0]["clips"], fake.timeline["tracks"]["audio"][0]["clips"]
        self.assertEqual([(round(c["start"], 3), round(c["end"], 3)) for c in v], [(round(c["start"], 3), round(c["end"], 3)) for c in a])

    def test_undo_group_is_pushed(self):
        from editing.core import HISTORY
        fake, ctx, _ = rig()
        HISTORY.items = []
        run_tool("fillers_remove", {}, ctx)
        label, steps, _t = HISTORY.pop()
        self.assertEqual(label, "Remove filler words")
        self.assertGreaterEqual(steps, 2)

    def test_ums_command_uses_light_level(self):
        fake, ctx, _ = rig()
        out = run_command(*match("remove the ums and uhs"), ctx=ctx)
        self.assertIn("2 fillers", out)
        self.assertNotIn("like", out)

    def test_in_place_asks_first_then_cuts_the_original(self):
        fake, ctx, st = rig()
        with self.assertRaises(NeedsApproval) as cm:
            run_tool("fillers_remove", {"duplicate": False}, ctx)
        self.assertIn("4 fillers", cm.exception.summary)
        self.assertTrue(cm.exception.details)
        self.assertFalse(fake.called("nimbusFillersApply"))
        fake2, ctx2, st2 = rig()
        ctx2.approved = True
        out = run_tool("fillers_remove", {"duplicate": False}, ctx2)
        self.assertFalse(st2["copy_made"])
        self.assertNotIn("copy", out)
        self.assertTrue(fake2.called("nimbusFillersApply"))

    def test_nothing_found_says_so(self):
        fake, ctx, _ = rig(transcript=speech("hello there and welcome"))
        out = run_tool("fillers_remove", {}, ctx)
        self.assertIn("No filler words found", out)
        self.assertFalse(fake.called("nimbusFillersApply"))

    def test_locked_dialogue_track_refuses(self):
        fake, ctx, _ = rig(locked_audio=(0,))
        with self.assertRaises(SkillError) as cm:
            run_tool("fillers_remove", {}, ctx)
        self.assertIn("A1 is locked", str(cm.exception))
        self.assertFalse(fake.called("nimbusFillersDuplicate"))

    def test_other_tracks_are_cut_along_and_named(self):
        fake, ctx, _ = rig(video=[[("Talk", 0, 20)], [("Title", 2, 6)]], audio=[[("Talk", 0, 20)], [("Music", 0, 20)]])
        out = run_tool("fillers_remove", {}, ctx)
        plan = json.loads(fake.called("nimbusFillersApply")[0]["planJson"])
        self.assertEqual(len(plan["tracks"]), 4)
        self.assertIn("4 fillers", out)

    def test_locked_other_track_with_content_refuses(self):
        fake, ctx, _ = rig(audio=[[("Talk", 0, 20)], [("Music", 0, 20)]], locked_audio=(1,))
        with self.assertRaises(SkillError) as cm:
            run_tool("fillers_remove", {}, ctx)
        self.assertIn("A2 is locked", str(cm.exception))

    def test_no_selection_uses_clip_under_playhead_or_asks(self):
        fake, ctx, _ = rig(selected=())
        fake.timeline["playhead"] = 5.0
        self.assertIn("filler", run_tool("fillers_report", {}, ctx))
        fake2, ctx2, _ = rig(selected=(), video=[[("Talk", 0, 20)]], audio=[[]])
        fake2.timeline["playhead"] = 30.0
        with self.assertRaises(SkillError):
            run_tool("fillers_report", {}, ctx2)

    def test_scope_sequence_takes_every_clip_on_the_busiest_audio_track(self):
        fake, ctx, _ = rig(selected=(), video=[[("A", 0, 10), ("B", 10, 20)]], audio=[[("A", 0, 10), ("B", 10, 20)], [("Music", 0, 3)]])
        calls = []
        fillers._TRANSCRIBE = lambda p, pr, st, lang: calls.append(p) or words_for()
        run_tool("fillers_report", {"scope": "sequence"}, ctx)
        self.assertEqual(len(calls), 2)

    def test_crossfade_can_be_turned_off_and_custom_words_work(self):
        fake, ctx, _ = rig(transcript=speech("it is kind of big right"))
        run_tool("fillers_remove", {"words": "kind of", "crossfade_frames": 0}, ctx)
        plan = json.loads(fake.called("nimbusFillersApply")[0]["planJson"])
        self.assertEqual(plan["fadeFrames"], 0)
        self.assertEqual(len(plan["ranges"]), 1)

    def test_apply_problems_are_reported_not_hidden(self):
        fake, ctx, _ = rig()
        fake.on("nimbusFillersApply", {"problems": ["V1: a clip would not delete"], "undoSteps": 3, "verified": False})
        with self.assertRaises(SkillError) as cm:
            run_tool("fillers_remove", {}, ctx)
        self.assertIn("a clip would not delete", str(cm.exception))
        self.assertIn("undo", str(cm.exception).lower())

    def test_wrong_copy_stops_before_cutting(self):
        fake, ctx, _ = rig()
        fake.on("nimbusFillersDuplicate", {"name": "X", "id": "nope", "active": True})
        with self.assertRaises(SkillError):
            run_tool("fillers_remove", {}, ctx)
        self.assertFalse(fake.called("nimbusFillersApply"))

    def test_unverified_length_is_flagged(self):
        fake, ctx, _ = rig()
        good = fake.handlers["nimbusFillersApply"]

        def lie(args):
            r = good(args)
            fake.timeline["seconds"] += 3.0           # sequence did not shrink as planned
            return r
        fake.on("nimbusFillersApply", lie)
        out = run_tool("fillers_remove", {}, ctx)
        self.assertIn("Check it", out)

    def test_mark_adds_one_marker_per_cut_in_one_round_trip(self):
        fake, ctx, _ = rig()
        out = run_command(*match("mark the filler words"), ctx=ctx)
        self.assertEqual(len(fake.called("addSequenceMarker")), 4)
        self.assertEqual(len(fake.called("nimbusBatch")), 1)
        self.assertIn("Marked 4 fillers", out)
        m = fake.called("addSequenceMarker")[0]
        self.assertTrue(m["name"].startswith("filler: "))
        self.assertGreater(m["duration"], 0)

    def test_bad_level_is_refused(self):
        fake, ctx, _ = rig()
        with self.assertRaises(SkillError):
            run_tool("fillers_remove", {"level": "extreme"}, ctx)


class Targets(unittest.TestCase):
    def test_linked_audio_and_video_are_one_target_with_partners(self):
        tl = make_timeline(video=[[("Talk", 0, 20)]], audio=[[("Talk", 0, 20)]], selected=("Talk",))
        sel = [c for k in ("audio", "video") for t in tl["tracks"][k] for c in t["clips"]]
        ts = fillers.pick_targets(tl, sel, 0.0)
        self.assertEqual(len(ts), 1)
        self.assertEqual(ts[0].partners, [("video", 0)])

    def test_disabled_and_medialess_clips_are_skipped(self):
        tl = make_timeline(video=[[{"name": "T", "start": 0, "end": 5, "inPoint": 0, "outPoint": 5, "mediaPath": ""}]], audio=[[]], selected=("T",))
        sel = [c for t in tl["tracks"]["video"] for c in t["clips"]]
        with self.assertRaises(SkillError):
            fillers.pick_targets(tl, sel, 0.0)


if __name__ == "__main__":
    unittest.main()
