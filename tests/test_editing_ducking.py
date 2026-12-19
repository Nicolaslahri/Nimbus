"""editing/ducking.py: speech and key planning maths, role detection, and every handler against FakePremiere."""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from editing import HISTORY, NeedsApproval, SkillError, ducking, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

FPS = 30.0
# speech on the dialogue file (source seconds) = inverse of these silences over 0..60
SILENCES = [(0.0, 3.0), (8.0, 9.5), (20.0, 40.0), (55.0, 60.0)]


def approx(a, b, tol=1e-6):
    return abs(a - b) <= tol


class Pure(unittest.TestCase):
    def test_parse_depth(self):
        self.assertEqual(ducking.parse_depth(None), 12.0)
        self.assertEqual(ducking.parse_depth("9"), 9.0)
        self.assertEqual(ducking.parse_depth("minus 6 db"), 6.0)
        self.assertEqual(ducking.parse_depth("-8"), 8.0)
        self.assertEqual(ducking.parse_depth("heavy"), 18.0)
        self.assertEqual(ducking.parse_depth("subtle"), 6.0)
        self.assertEqual(ducking.parse_depth("ten"), 10.0)
        self.assertEqual(ducking.parse_depth(500), 60.0)
        for bad in ("loud", "0", 0):
            with self.assertRaises(SkillError):
                ducking.parse_depth(bad)

    def test_parse_tracks(self):
        self.assertEqual(ducking.parse_tracks("a2", 3), [1])
        self.assertEqual(ducking.parse_tracks("A1, a3", 3), [0, 2])
        self.assertEqual(ducking.parse_tracks("audio 2 and audio 1", 3), [1, 0])
        self.assertEqual(ducking.parse_tracks(2, 3), [1])
        self.assertEqual(ducking.parse_tracks([1, 2], 3), [0, 1])
        self.assertEqual(ducking.parse_tracks(None, 3), [])
        with self.assertRaises(SkillError):
            ducking.parse_tracks("a5", 3)
        with self.assertRaises(SkillError):
            ducking.parse_tracks("v1", 3)
        with self.assertRaises(SkillError):
            ducking.parse_tracks("the music", 3)

    def test_names(self):
        self.assertTrue(ducking.is_music_name("Epic_Music_01.wav"))
        self.assertTrue(ducking.is_music_name("background music bed"))
        self.assertFalse(ducking.is_music_name("Interview A"))
        self.assertTrue(ducking.is_voice_name("VO_take3"))
        self.assertTrue(ducking.is_voice_name("Interview A"))
        self.assertFalse(ducking.is_voice_name("Epic song"))

    def test_speech_from_silences(self):
        self.assertEqual(ducking.speech_from_silences(SILENCES, 0, 60), [(3.0, 8.0), (9.5, 20.0), (40.0, 55.0)])
        # a clip using only 10..50 of the file
        self.assertEqual(ducking.speech_from_silences(SILENCES, 10, 50), [(10.0, 20.0), (40.0, 50.0)])
        self.assertEqual(ducking.speech_from_silences([], 5, 9), [(5, 9)])
        self.assertEqual(ducking.speech_from_silences([(0, 100)], 5, 9), [])
        # overlapping and unsorted silences
        self.assertEqual(ducking.speech_from_silences([(6, 8), (1, 3), (2, 7)], 0, 10), [(0, 1), (8, 10)])

    def test_speech_from_words(self):
        words = [{"w": "hi", "s": 1.0, "e": 1.3}, {"w": "there", "s": 1.4, "e": 1.9}, {"w": "ok", "s": 5.0, "e": 5.4}]
        got = ducking.speech_from_words(words, 0, 10)
        self.assertEqual(len(got), 2)
        self.assertTrue(approx(got[0][0], 0.94) and approx(got[0][1], 1.96))
        self.assertTrue(approx(got[1][0], 4.94))
        self.assertEqual(len(ducking.speech_from_words(words, 4, 10)), 1)
        self.assertEqual(ducking.speech_from_words([], 0, 10), [])

    def test_map_to_timeline_trim_and_speed(self):
        clip = {"start": 100.0, "end": 130.0, "inPoint": 10.0, "outPoint": 40.0}
        self.assertEqual(ducking.map_to_timeline([(5, 12), (20, 25), (38, 50)], clip), [(100.0, 102.0), (110.0, 115.0), (128.0, 130.0)])
        fast = {"start": 0.0, "end": 5.0, "inPoint": 0.0, "outPoint": 10.0}      # 2x speed
        self.assertEqual(ducking.map_to_timeline([(2, 4)], fast), [(1.0, 2.0)])
        self.assertEqual(ducking.map_to_timeline([(50, 60)], clip), [])

    def test_merge_and_drop(self):
        self.assertEqual(ducking.merge_regions([(10, 12), (0, 5), (5.5, 6)], 1.0), [(0, 6), (10, 12)])
        self.assertEqual(ducking.merge_regions([(0, 5), (6, 7)], 1.0), [(0, 5), (6, 7)])     # exactly the gap: stays apart
        self.assertEqual(ducking.merge_regions([], 1.0), [])
        self.assertEqual(ducking.drop_short([(0, 0.1), (1, 2)], 0.2), [(1, 2)])
        self.assertTrue(approx(ducking.effective_gap(0.1, 0.3, 0.25, 0.6), 1.15))
        self.assertTrue(approx(ducking.effective_gap(3.0, 0.3, 0.25, 0.6), 3.0))

    def test_build_keys_shape(self):
        keys = ducking.build_keys([(10.0, 20.0)], 12.0, 0.3, 0.25, 0.6)
        self.assertEqual(keys, [(9.7, 0.0), (10.0, -12.0), (20.25, -12.0), (20.85, 0.0)])

    def test_build_keys_two_sections_ordered(self):
        regions = ducking.merge_regions([(10, 20), (22, 30)], ducking.effective_gap(1.2, 0.3, 0.25, 0.6))
        self.assertEqual(len(regions), 2)
        keys = ducking.build_keys(regions, 12.0, 0.3, 0.25, 0.6)
        times = [t for t, _ in keys]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(set(times)), len(times))
        # the music recovers to normal between the sections
        self.assertEqual(ducking.level_at(keys, 21.5), 0.0)

    def test_build_keys_touching_ramps_share_one_key(self):
        # release of the first meets the attack of the second exactly: one 0 dB key, not two
        keys = ducking.build_keys([(10, 20), (21.15, 30)], 12.0, 0.3, 0.25, 0.6)
        times = [t for t, _ in keys]
        self.assertEqual(len(times), len(set(round(t, 6) for t in times)))

    def test_snap_keys_to_frames(self):
        keys = ducking.snap_keys([(9.7, 0.0), (10.004, -12.0)], FPS)
        for t, _ in keys:
            self.assertTrue(approx(t * FPS, round(t * FPS), 1e-6))
        # two keys on one frame keep the deeper
        k = ducking.snap_keys([(1.0, 0.0), (1.001, -12.0)], FPS)
        self.assertEqual(k, [(1.0, -12.0)])

    def test_level_at(self):
        keys = [(10.0, 0.0), (11.0, -12.0), (20.0, -12.0), (21.0, 0.0)]
        self.assertEqual(ducking.level_at(keys, 5), 0.0)
        self.assertTrue(approx(ducking.level_at(keys, 10.5), -6.0))
        self.assertEqual(ducking.level_at(keys, 15), -12.0)
        self.assertEqual(ducking.level_at(keys, 99), 0.0)
        self.assertEqual(ducking.level_at([], 3), 0.0)

    def test_clip_keys_inside(self):
        keys = [(10.0, 0.0), (11.0, -12.0), (20.0, -12.0), (21.0, 0.0)]
        ck = ducking.clip_keys(keys, 0.0, 60.0, FPS)
        self.assertEqual(ck[0], (0.0, 0.0))                  # start key keeps the music flat until the ramp
        self.assertEqual(ck[1:], keys)
        self.assertEqual(ducking.clip_keys(keys, 30.0, 60.0, FPS), [])    # clip after all speech

    def test_clip_keys_starts_mid_duck(self):
        keys = [(10.0, 0.0), (11.0, -12.0), (20.0, -12.0), (21.0, 0.0)]
        ck = ducking.clip_keys(keys, 15.0, 30.0, FPS)
        self.assertEqual(ck[0], (15.0, -12.0))
        self.assertEqual(ck[-1], (21.0, 0.0))

    def test_clip_keys_ends_mid_duck(self):
        keys = [(10.0, 0.0), (11.0, -12.0), (20.0, -12.0), (21.0, 0.0)]
        ck = ducking.clip_keys(keys, 0.0, 15.0, FPS)
        self.assertEqual(ck[-1][1], -12.0)
        self.assertTrue(ck[-1][0] < 15.0 and ck[-1][0] >= 15.0 - 1.5 / FPS)
        ck = ducking.clip_keys(keys, 0.0, 10.5, FPS)        # ends in the middle of the ramp down
        self.assertTrue(-12.0 < ck[-1][1] < 0.0)

    def test_clip_keys_ramp_starting_at_clip_start(self):
        keys = [(0.0, 0.0), (1.0, -12.0), (5.0, -12.0), (6.0, 0.0)]
        ck = ducking.clip_keys(keys, 0.0, 30.0, FPS)
        self.assertEqual(ck[0], (0.0, 0.0))                  # never "ducked from the first frame"
        self.assertEqual(ck[1], (1.0, -12.0))

    def test_plan_ducking(self):
        music = [{"track": 1, "index": 0, "name": "Bed", "start": 0.0, "end": 60.0, "speed": 1.0}]
        plan = ducking.plan_ducking(music, [(3.0, 8.0), (9.5, 20.0), (40.0, 55.0)], FPS)
        self.assertEqual(len(plan["sections"]), 3)
        item = plan["items"][0]
        self.assertEqual(item["sections"], 3)
        times = [k["t"] for k in item["keys"]]
        self.assertEqual(times, sorted(times))
        self.assertTrue(all(-12.0 <= k["db"] <= 0.0 for k in item["keys"]))
        self.assertTrue(min(k["db"] for k in item["keys"]) == -12.0)
        for t in times:
            self.assertTrue(approx(t * FPS, round(t * FPS), 1e-4))
        self.assertTrue(plan["ducked_seconds"] > 30)

    def test_plan_merges_short_pauses_and_drops_blips(self):
        music = [{"track": 1, "index": 0, "name": "Bed", "start": 0.0, "end": 60.0, "speed": 1.0}]
        plan = ducking.plan_ducking(music, [(3.0, 8.0), (8.8, 12.0), (30.0, 30.1)], FPS)
        self.assertEqual(plan["sections"], [(3.0, 12.0)])        # 0.8 s pause merged, 0.1 s blip dropped

    def test_plan_skips_sped_up_and_untouched_clips(self):
        music = [{"track": 1, "index": 0, "name": "Fast", "start": 0.0, "end": 60.0, "speed": 2.0},
                 {"track": 1, "index": 1, "name": "Later", "start": 100.0, "end": 160.0, "speed": 1.0}]
        plan = ducking.plan_ducking(music, [(3.0, 8.0)], FPS)
        self.assertEqual(plan["items"], [])
        self.assertEqual(sorted(n for n, _ in plan["skipped"]), ["Fast", "Later"])

    def test_clock(self):
        self.assertEqual(ducking.clock(65), "1:05")
        self.assertEqual(ducking.clock(9.5), "0:09.5")


class Fixture:
    """A fake Premiere: A1 interview (speech), A2 music; the keyframe call is simulated and recorded."""

    def __init__(self, audio=None, selected=(), existing=0, verify=True, silences=SILENCES):
        audio = audio or [[("Interview", 0, 60)], [("Music Bed", 0, 60)]]
        self.fake = FakePremiere(make_timeline(video=[], audio=audio, fps=FPS, selected=selected))
        for t in self.fake.timeline["tracks"]["audio"]:
            for c in t["clips"]:
                c["outPoint"] = c["end"] - c["start"]
        self.existing, self.verify, self.silences = existing, verify, silences
        self.applied = []
        self.fake.on("nimbusDuckingApply", self.apply).on("nimbusDuckingClear", self.clear)
        self.p = mock.patch.object(ducking, "source_silences", self.silences_for)
        self.p.start()
        ducking._cache.clear()
        HISTORY.items = []

    def close(self):
        self.p.stop()

    def silences_for(self, path, noise_db, min_pause, stopped=None):
        if callable(self.silences):
            return self.silences(path)
        return self.silences

    def apply(self, a):
        spec = json.loads(a["specJson"])
        self.applied.append(spec)
        if spec["replace"] != "replace" and self.existing:
            return {"needsReplace": [{"t": i["t"], "c": i["c"], "name": i["name"], "keys": self.existing} for i in spec["items"]],
                    "results": [], "done": 0, "total": len(spec["items"]), "verified": False}
        rows = [{"t": i["t"], "c": i["c"], "ok": True, "changed": True, "verified": self.verify, "keys": len(i["keys"]),
                 "name": i["name"], **({} if self.verify else {"error": "2 of 8 keyframes did not read back (found 6)"})}
                for i in spec["items"]]
        return {"results": rows, "done": len(rows), "total": len(rows), "verified": self.verify}

    def clear(self, a):
        spec = json.loads(a["specJson"])
        self.applied.append(("clear", spec))
        return {"results": [{"t": i["t"], "c": i["c"], "ok": True, "changed": True, "verified": True, "removed": 8, "name": i["name"]}
                            for i in spec["items"]], "total": len(spec["items"]), "verified": True}


class Handlers(unittest.TestCase):
    def setUp(self):
        self.fx = None

    def tearDown(self):
        if self.fx:
            self.fx.close()

    def fixture(self, **kw):
        self.fx = Fixture(**kw)
        return self.fx

    def test_duck_default_music_by_name(self):
        fx = self.fixture()
        r = ducking.duck(fx.fake.context())
        self.assertIn("Ducked 1 music clip 12 dB under speech on A1", r["say"])
        self.assertIn("verified", r["say"])
        self.assertIn("3 speech sections", r["say"])
        self.assertEqual(len(fx.fake.called("nimbusDuckingApply")), 1)
        spec = fx.applied[0]
        self.assertEqual(spec["replace"], "refuse")
        self.assertEqual(spec["timeBase"], "source")
        item = spec["items"][0]
        self.assertEqual((item["t"], item["c"], item["name"]), (1, 0, "Music Bed"))
        keys = item["keys"]
        self.assertEqual(keys[0], {"t": 0.0, "db": 0.0})
        self.assertEqual(min(k["db"] for k in keys), -12.0)
        # speech 3..8 begins at 3.0: the ramp down finishes on that frame, 0.3 s earlier it is still at 0 dB
        down = [k for k in keys if k["db"] == -12.0][0]
        self.assertTrue(approx(down["t"], 3.0, 1e-3))
        self.assertTrue(any(approx(k["t"], 2.7, 1e-3) and k["db"] == 0.0 for k in keys))
        # one bridge call to read the timeline plus one to write: two round trips
        self.assertEqual([f for f, _ in fx.fake.calls], ["nimbusTimeline", "nimbusDuckingApply"])

    def test_duck_is_one_undo_group(self):
        fx = self.fixture()
        ducking.duck(fx.fake.context())
        label, steps, _ = HISTORY.pop()
        self.assertEqual(label, "Duck music")
        self.assertEqual(steps, 1)

    def test_dry_run_changes_nothing(self):
        fx = self.fixture()
        r = ducking.duck(fx.fake.context(), dry_run=True)
        self.assertIn("Would duck 1 music clip 12 dB", r["say"])
        self.assertIn("Nothing changed", r["say"])
        self.assertEqual(r["changed"], 0)
        self.assertEqual(fx.fake.called("nimbusDuckingApply"), [])
        self.assertEqual(HISTORY.items, [])

    def test_named_tracks_and_depth_and_timings(self):
        fx = self.fixture(audio=[[("Interview", 0, 60)], [("Song", 0, 60)], [("Other", 0, 60)]])
        r = ducking.duck(fx.fake.context(), music="a2", dialogue="a1", depth="9", attack="0.5", release="1", hold="0")
        self.assertIn("9 dB under speech on A1", r["say"])
        keys = fx.applied[0]["items"][0]["keys"]
        self.assertEqual(min(k["db"] for k in keys), -9.0)
        first = [k for k in keys if k["db"] == -9.0][0]
        before = [k for k in keys if k["t"] < first["t"]][-1]
        self.assertTrue(approx(first["t"] - before["t"], 0.5, 1 / FPS))

    def test_selected_music_clip_and_other_track_is_dialogue(self):
        fx = self.fixture(audio=[[("Talk", 0, 60)], [("Track 7", 0, 60)]], selected=("Track 7",))
        r = ducking.duck(fx.fake.context())
        self.assertIn("on A1", r["say"])
        self.assertEqual(fx.applied[0]["items"][0]["name"], "Track 7")

    def test_cannot_tell_music(self):
        fx = self.fixture(audio=[[("Talk", 0, 60)], [("Clip B", 0, 60)]])
        with self.assertRaises(SkillError) as cm:
            ducking.duck(fx.fake.context())
        self.assertIn("which audio is the music", str(cm.exception))
        self.assertEqual(fx.fake.called("nimbusDuckingApply"), [])

    def test_dialogue_by_voice_track_name(self):
        fx = self.fixture(audio=[[("Music", 0, 60)], [("Rain", 0, 60)], [("VO take", 0, 60)]])
        r = ducking.duck(fx.fake.context())
        self.assertIn("speech on A3", r["say"])

    def test_no_dialogue_found(self):
        fx = self.fixture(audio=[[("Music", 0, 60)]])
        with self.assertRaises(SkillError) as cm:
            ducking.duck(fx.fake.context())
        self.assertIn("no dialogue", str(cm.exception))

    def test_no_speech_found(self):
        fx = self.fixture(silences=[(0.0, 60.0)])
        with self.assertRaises(SkillError) as cm:
            ducking.duck(fx.fake.context())
        self.assertIn("no speech", str(cm.exception))
        self.assertEqual(fx.fake.called("nimbusDuckingApply"), [])

    def test_trimmed_dialogue_maps_to_timeline(self):
        # dialogue clip placed at 100..130 using source 10..40: its speech 10..20 lands at 100..110
        tl = make_timeline(video=[], audio=[[{"name": "Interview", "start": 100.0, "end": 130.0, "inPoint": 10.0, "outPoint": 40.0}],
                                            [("Music", 90, 150)]], fps=FPS)
        fx = Fixture()
        fx.fake.timeline = tl
        music = tl["tracks"]["audio"][1]["clips"][0]
        music["inPoint"], music["outPoint"] = 0.0, 60.0
        r = ducking.duck(fx.fake.context())
        keys = fx.applied[0]["items"][0]["keys"]
        down = [k for k in keys if k["db"] == -12.0]
        self.assertTrue(approx(down[0]["t"], 100.0, 1e-3), keys)
        fx.close(); self.fx = None

    def test_existing_keyframes_need_approval_then_replace(self):
        fx = self.fixture(existing=4)
        with self.assertRaises(NeedsApproval) as cm:
            ducking.duck(fx.fake.context())
        self.assertIn("volume keyframes", cm.exception.summary)
        self.assertEqual(HISTORY.items, [])
        r = ducking.duck(fx.fake.context(approved=True))
        self.assertEqual(fx.applied[-1]["replace"], "replace")
        self.assertIn("verified", r["say"])

    def test_many_music_clips_ask_first(self):
        clips = [(f"Music {i}", i * 5, i * 5 + 5) for i in range(8)]
        fx = self.fixture(audio=[[("Talk", 0, 60)], clips], silences=[])
        with self.assertRaises(NeedsApproval) as cm:
            ducking.duck(fx.fake.context())
        # a yes to this question is also what lets existing keyframes be replaced, so it has to say so
        self.assertIn("replaced", cm.exception.summary)
        self.assertEqual(fx.fake.called("nimbusDuckingApply"), [])
        r = ducking.duck(fx.fake.context(approved=True))
        self.assertIn("Ducked 8 music clips", r["say"])

    def test_unverified_is_said_plainly(self):
        fx = self.fixture(verify=False)
        r = ducking.duck(fx.fake.context())
        self.assertNotIn("verified)", r["say"])
        self.assertIn("could not confirm", r["say"])
        self.assertIn("did not read back", r["say"])
        self.assertFalse(r["verified"])

    def test_locked_music_track_is_left_alone(self):
        fx = self.fixture()
        fx.fake.timeline["tracks"]["audio"][1]["locked"] = True
        with self.assertRaises(SkillError) as cm:
            ducking.duck(fx.fake.context())
        self.assertIn("locked", str(cm.exception))

    def test_muted_dialogue_track_not_used(self):
        fx = self.fixture(audio=[[("Interview", 0, 60)], [("Music", 0, 60)]])
        fx.fake.timeline["tracks"]["audio"][0]["muted"] = True
        with self.assertRaises(SkillError):
            ducking.duck(fx.fake.context())

    def test_words_method_uses_transcript(self):
        fx = self.fixture()
        words = [{"w": "hello", "s": 5.0, "e": 5.5}, {"w": "world", "s": 5.6, "e": 6.2}, {"w": "again", "s": 30.0, "e": 31.0}]
        with mock.patch.object(ducking, "source_words", return_value=words):
            r = ducking.duck(fx.fake.context(), method="words", merge_gap=0.5)
        self.assertIn("2 speech sections", r["say"])

    def test_words_method_falls_back_to_silence(self):
        fx = self.fixture()
        with mock.patch.object(ducking, "source_words", side_effect=SkillError("no whisper")):
            r = ducking.duck(fx.fake.context(), method="words")
        self.assertIn("3 speech sections", r["say"])
        self.assertTrue(any("silence detection" in n for n in r["notes"]))

    def test_bad_method_and_numbers(self):
        fx = self.fixture()
        with self.assertRaises(SkillError):
            ducking.duck(fx.fake.context(), method="vibes")
        with self.assertRaises(SkillError):
            ducking.duck(fx.fake.context(), attack="soon")

    def test_failed_apply_raises(self):
        fx = self.fixture()
        fx.fake.on("nimbusDuckingApply", lambda a: {"results": [{"ok": False, "changed": False, "error": "Volume is not keyframeable"}]})
        with self.assertRaises(SkillError) as cm:
            ducking.duck(fx.fake.context())
        self.assertIn("not keyframeable", str(cm.exception))

    def test_clear_asks_then_removes(self):
        fx = self.fixture()
        with self.assertRaises(NeedsApproval):
            ducking.clear(fx.fake.context())
        r = ducking.clear(fx.fake.context(approved=True))
        self.assertIn("Removed the ducking from 1 music clip", r["say"])
        self.assertEqual(HISTORY.pop()[0], "Remove ducking")

    def test_clear_nothing_to_remove(self):
        fx = self.fixture()
        fx.fake.on("nimbusDuckingClear", lambda a: {"results": [{"ok": True, "verified": True, "changed": False, "skipped": "no keyframes"}]})
        r = ducking.clear(fx.fake.context(approved=True))
        self.assertEqual(r["changed"], 0)
        self.assertEqual(HISTORY.items, [])

    def test_commands_and_tool(self):
        fx = self.fixture()
        cmd, slots = match("duck the music by 8 db")
        self.assertEqual(cmd.name, "ducking_apply")
        say = run_command(cmd, slots, ctx=fx.fake.context())
        self.assertIn("8 dB", say)
        cmd, slots = match("preview the ducking")
        self.assertIn("Would duck", run_command(cmd, slots, ctx=fx.fake.context()))
        r = run_tool("ducking_apply", {"music": "A2", "depth_db": "heavy", "dry_run": "true", "bogus": 1}, ctx=fx.fake.context())
        self.assertIn("18 dB", r["say"])
        cmd, slots = match("remove the ducking from a2")
        self.assertEqual(slots, {"music": "a2"})

    def test_instant_phrases_route(self):
        for text, name in [("duck the music", "ducking_apply"), ("duck music on a2 under a1", "ducking_apply"),
                           ("lower the music while someone is talking", "ducking_apply"), ("auto duck", "ducking_apply"),
                           ("unduck the music", "ducking_clear"), ("stop ducking the music", "ducking_clear"),
                           ("where would the music duck", "ducking_preview")]:
            got = match(text)
            self.assertTrue(got and got[0].name == name, text)
        self.assertEqual(match("duck music on a2 under a1")[1], {"music": "a2", "dialogue": "a1"})


if __name__ == "__main__":
    unittest.main()
