"""navplus skill: pure logic (gaps, words, history, times) and handlers against FakePremiere."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import navplus as N  # noqa: E402
from editing.core import SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def clip(name, s, e, **kw):
    d = {"name": name, "start": float(s), "end": float(e), "inPoint": 0.0, "outPoint": float(e - s)}
    d.update(kw)
    return d


def timeline(**kw):
    # V1: A 0-5, gap 5-7, B 7-10, gap 10-11, C 11-15.   V2: D 6-8 (fills part of the first V1 gap).   A1 mirrors V1.
    v1 = [clip("A", 0, 5), clip("B", 7, 10), clip("C", 11, 15)]
    v2 = [clip("D", 6, 8)]
    a1 = [clip("A", 0, 5), clip("B", 7, 10), clip("C", 11, 15)]
    return make_timeline(video=[v1, v2], audio=[a1], fps=30, **kw)


def fake(tl=None):
    f = FakePremiere(tl or timeline())
    f.on("nimbusNavplusHead", lambda a: {"playhead": f.timeline["playhead"], "fps": f.timeline["fps"], "sequenceId": "seq-1"})
    return f


def say(fake_pp, text):
    got = match(text)
    assert got, f"no command for {text!r}"
    return run_command(got[0], got[1], ctx=fake_pp.context())


class Pure(unittest.TestCase):
    def setUp(self):
        N.MEMORY.reset()

    def test_timecode(self):
        self.assertEqual(N.tc(3725.5, 30), "01:02:05:15")
        self.assertEqual(N.tc(0, 24), "00:00:00:00")

    def test_floor_frame_never_passes_the_word(self):
        self.assertAlmostEqual(N.floor_frame(1.0166, 30), 1.0)
        self.assertAlmostEqual(N.floor_frame(1.0334, 30), 31 / 30)

    def test_parse_when(self):
        for text, want in [("30 seconds", 30), ("1:30", 90), ("1:02:03", 3723), ("2 minutes 10", 130), ("the start", 0),
                           ("two minutes", 120), ("12.5 seconds", 12.5), ("1:30.5", 90.5)]:
            self.assertEqual(N.parse_when(text), want, text)
        self.assertIsNone(N.parse_when("banana"))

    def test_parse_label(self):
        self.assertEqual(N.parse_label("Blue"), (9, "Blue"))
        self.assertEqual(N.parse_label("red"), (6, "Rose"))
        self.assertEqual(N.parse_label("15"), (15, "Yellow"))
        with self.assertRaises(SkillError):
            N.parse_label("chartreuse")
        with self.assertRaises(SkillError):
            N.parse_label("16")

    def test_pick_time(self):
        pts = [1.0, 3.0, 5.0]
        self.assertEqual(N.pick_time(pts, 3.0, "next", 0.01), 5.0)       # standing on one: skip it
        self.assertEqual(N.pick_time(pts, 3.0, "previous", 0.01), 1.0)
        self.assertIsNone(N.pick_time(pts, 5.0, "next", 0.01))
        self.assertEqual(N.pick_time(pts, 2.0, "first", 0.01), 1.0)
        self.assertEqual(N.pick_time(pts, 2.0, "last", 0.01), 5.0)

    def test_tokens(self):
        self.assertEqual(N.tokens("“Hello,  World!” it's"), ["hello", "world", "it's"])

    def test_word_score(self):
        self.assertEqual(N.word_score("budget", "budget"), 2)
        self.assertEqual(N.word_score("budgets", "budget"), 1)
        self.assertEqual(N.word_score("quarterly", "quarterley"), 1)
        self.assertEqual(N.word_score("cat", "bat"), 0)            # short words must be exact
        self.assertEqual(N.word_score("budget", "bucket"), 0)

    def test_map_words_uses_in_point_and_speed(self):
        words = [{"w": "Hello,", "s": 10.0, "e": 10.4}, {"w": "world", "s": 10.5, "e": 11.0}, {"w": "late", "s": 30.0, "e": 30.5}]
        c = clip("x", 100, 104, inPoint=10.0, outPoint=14.0, speed=1.0)
        m = N.map_words(words, c)
        self.assertEqual([(w["w"], w["t"]) for w in m], [("hello", 100.0), ("world", 100.5)])    # "late" is outside the clip
        fast = clip("x", 100, 102, inPoint=10.0, outPoint=14.0, speed=2.0)
        self.assertEqual(N.map_words(words, fast)[1]["t"], 100.25)                                # twice as fast: half the time
        self.assertEqual(N.map_words(words, dict(c, speed=-1.0)), [])

    def test_find_phrase_exact_beats_close_and_merges_duplicates(self):
        def stream(*ws, dt=1.0, t0=0.0):
            return [{"w": w, "t": t0 + i * dt, "end": t0 + i * dt + 0.5} for i, w in enumerate(ws)]
        a = stream("so", "the", "budget", "is", "big", "the", "budget")
        b = stream("so", "the", "budget", "is", "big", "the", "budget")      # linked audio on another track
        hits = N.find_phrase([a, b], ["the", "budget"])
        self.assertEqual([h["t"] for h in hits], [1.0, 5.0])
        self.assertEqual(N.find_phrase([stream("a", "bucket")], ["budget"]), [])
        close = N.find_phrase([stream("my", "budgets", "grow")], ["budget"])
        self.assertEqual(len(close), 1)
        self.assertFalse(close[0]["exact"])
        mixed = N.find_phrase([stream("budgets", "x", "budget")], ["budget"])
        self.assertEqual([h["exact"] for h in mixed], [True])
        # a phrase never spans two streams
        self.assertEqual(N.find_phrase([stream("the"), stream("budget")], ["the", "budget"]), [])

    def test_history_back_forward(self):
        m = N.NavMemory()
        m.remember_jump("s", 1.0)
        m.remember_jump("s", 5.0)
        self.assertEqual(m.go_back("s", 9.0, 0.01), 5.0)
        self.assertEqual(m.go_back("s", 5.0, 0.01), 1.0)
        self.assertIsNone(m.go_back("s", 1.0, 0.01))
        self.assertEqual(m.go_forward("s", 1.0, 0.01), 5.0)           # most recent "from" first
        m.remember_jump("s", 2.0)                                      # a new jump clears forward
        self.assertIsNone(m.go_forward("s", 2.0, 0.01))

    def test_history_skips_where_you_already_are_and_is_per_sequence(self):
        m = N.NavMemory()
        m.remember_jump("s", 4.0)
        m.remember_jump("other", 8.0)
        self.assertIsNone(m.go_back("s", 4.0, 0.01))
        self.assertEqual(m.go_back("other", 0.0, 0.01), 8.0)
        for i in range(80):
            m.remember_jump("s", float(i))
        self.assertLessEqual(len(m.back["s"]), N.HISTORY_LIMIT)


class Gaps(unittest.TestCase):
    def setUp(self):
        N.MEMORY.reset()

    def test_find_gaps_scopes(self):
        tl = timeline()
        # every track: V2's D (6-8) covers part of V1's first hole, so only 5-6 is empty everywhere; 10-11 is empty too
        self.assertEqual(N.find_gaps(tl), [(150, 180), (300, 330)])
        self.assertEqual(N.find_gaps(tl, ("video", 0)), [(150, 210), (300, 330)])
        self.assertEqual(N.find_gaps(tl, ("video", 1)), [])                       # one clip: nothing between
        lead = make_timeline(video=[[clip("A", 2, 5)]], fps=30)
        self.assertEqual(N.find_gaps(lead), [(0, 60)])                            # space before the first clip counts for all tracks
        self.assertEqual(N.find_gaps(lead, ("video", 0)), [])

    def test_sub_frame_slivers_are_not_gaps(self):
        tl = make_timeline(video=[[clip("A", 0, 1.0), clip("B", 1.0 + 0.001, 2)]], fps=30)
        self.assertEqual(N.find_gaps(tl), [])

    def test_go_next_gap_and_back(self):
        f = fake()
        f.timeline["playhead"] = 1.0
        out = say(f, "next gap on v1")
        self.assertIn("gap on V1 at 00:00:05:00", out)
        self.assertEqual(f.timeline["playhead"], 5.0)
        self.assertEqual(len(f.calls), 2 + 0, f.calls)                          # one timeline read, one move
        out = say(f, "next gap on v1")
        self.assertEqual(f.timeline["playhead"], 10.0)
        self.assertIn("gap 2 of 2", out)
        with self.assertRaises(SkillError) as e:
            say(f, "next gap on v1")
        self.assertIn("no next gap on V1", str(e.exception))
        say(f, "previous gap on v1")
        self.assertEqual(f.timeline["playhead"], 5.0)

    def test_gap_all_tracks_and_edge(self):
        f = fake()
        out = run_tool("navplus_go", {"to": "gap", "direction": "next", "edge": "end"}, f.context())
        self.assertEqual(f.timeline["playhead"], 6.0)
        self.assertIn("1 of 2", out)

    def test_playhead_inside_a_gap_goes_to_the_following_gap(self):
        f = fake()
        f.timeline["playhead"] = 5.5          # inside the first global gap
        say(f, "next empty space")
        self.assertEqual(f.timeline["playhead"], 10.0)

    def test_errors(self):
        f = fake(make_timeline(video=[[clip("A", 0, 5)]]))
        with self.assertRaises(SkillError):
            say(f, "next gap on v1")
        f = fake()
        with self.assertRaises(SkillError) as e:
            say(f, "next gap on v9")
        self.assertIn("no V9", str(e.exception))

    def test_premiere_refusing_the_move_is_reported(self):
        f = fake()
        f.on("setPlayheadPosition", lambda a: {"seconds": 0.0, "verified": False})
        with self.assertRaises(SkillError):
            say(f, "next gap on v1")
        self.assertEqual(N.MEMORY.back, {})                                     # nothing remembered for a failed move


class Labels(unittest.TestCase):
    def setUp(self):
        N.MEMORY.reset()

    def labels_fake(self, playhead=0.0, clips=None, in_use=None):
        f = fake()
        rows = clips if clips is not None else [
            {"kind": "video", "track": 0, "index": 1, "name": "B", "start": 7.0, "end": 10.0, "label": 9},
            {"kind": "audio", "track": 0, "index": 1, "name": "B", "start": 7.0, "end": 10.0, "label": 9},
            {"kind": "video", "track": 0, "index": 2, "name": "C", "start": 11.0, "end": 15.0, "label": 9}]
        f.on("nimbusNavplusLabels", lambda a: {"playhead": f.timeline["playhead"], "fps": 30.0, "sequenceId": "seq-1",
                                                 "clips": rows, "inUse": in_use or {"9": 3, "7": 1}})
        f.timeline["playhead"] = playhead
        return f

    def test_next_and_previous(self):
        f = self.labels_fake(0.0)
        out = say(f, "go to the next blue clip")
        self.assertEqual(f.timeline["playhead"], 7.0)
        self.assertIn("1 of 2", out)                                              # linked audio start counted once
        say(f, "next blue clip")
        self.assertEqual(f.timeline["playhead"], 11.0)
        with self.assertRaises(SkillError):
            say(f, "next blue clip")
        say(f, "previous blue clip")
        self.assertEqual(f.timeline["playhead"], 7.0)
        say(f, "go to the last blue clip")
        self.assertEqual(f.timeline["playhead"], 11.0)
        say(f, "jump to the first blue clip")
        self.assertEqual(f.timeline["playhead"], 7.0)
        self.assertEqual(f.called("nimbusNavplusLabels")[0], {"label": 9})

    def test_alias_and_clip_labelled_form(self):
        f = self.labels_fake(0.0)
        say(f, "next clip labelled red")
        self.assertEqual(f.called("nimbusNavplusLabels")[0], {"label": 6})

    def test_no_such_label_lists_what_exists(self):
        f = self.labels_fake(0.0, clips=[])
        with self.assertRaises(SkillError) as e:
            say(f, "next mango clip")
        self.assertIn("Blue (3)", str(e.exception))
        self.assertIn("Mango (1)", str(e.exception))

    def test_two_round_trips(self):
        f = self.labels_fake(0.0)
        say(f, "next blue clip")
        self.assertEqual(len(f.calls), 2)


def words_fake(tl=None):
    """Timeline with one dialogue clip A1: media 'talk.wav' used from source 10 s, placed at timeline 20 s."""
    clips = [clip("talk", 20, 30, inPoint=10.0, outPoint=20.0, mediaPath="/m/talk.wav")]
    f = fake(tl or make_timeline(video=[[clip("talk", 20, 30, inPoint=10.0, outPoint=20.0, mediaPath="/m/talk.wav")]],
                                 audio=[clips], fps=30))
    return f


WORDS = [{"w": "Welcome", "s": 9.0, "e": 9.5},                      # before the clip's in point: not on the timeline
         {"w": "the", "s": 11.0, "e": 11.2}, {"w": "budget", "s": 11.3, "e": 11.9},
         {"w": "is", "s": 12.0, "e": 12.2}, {"w": "tight.", "s": 12.3, "e": 12.8},
         {"w": "the", "s": 15.0, "e": 15.2}, {"w": "budget", "s": 15.3, "e": 15.9},
         {"w": "budget", "s": 18.0, "e": 18.4}, {"w": "end", "s": 25.0, "e": 25.5}]   # 25 s is past the out point


class Said(unittest.TestCase):
    def setUp(self):
        N.MEMORY.reset()
        N._WORD_CACHE.clear()
        self.calls = []

        def fake_transcribe(path, ctx):
            self.calls.append(path)
            return WORDS
        self.old = N._transcribe
        N._transcribe = fake_transcribe

    def tearDown(self):
        N._transcribe = self.old

    def test_go_to_where_i_say(self):
        f = words_fake()
        out = say(f, "go to where I say the budget")
        self.assertAlmostEqual(f.timeline["playhead"], 21.0)                       # 20 + (11.0 - 10)
        self.assertIn('"the budget"', out)
        self.assertIn("match 1 of 2", out)
        say(f, "next match")                                                         # repeats the last search
        self.assertAlmostEqual(f.timeline["playhead"], 25.0)
        self.assertEqual(self.calls, ["/m/talk.wav"])                                # transcribed once, then cached

    def test_wraps_and_previous(self):
        f = words_fake()
        f.timeline["playhead"] = 29.0
        out = say(f, "go to where i say budget")                                     # 3 matches: 21.3, 25.3, 28.0 -> wraps
        self.assertIn("wrapped", out)
        self.assertLess(f.timeline["playhead"], 22)
        f.timeline["playhead"] = 28.5
        say(f, "previous match")
        self.assertAlmostEqual(f.timeline["playhead"], 28.0)

    def test_lands_on_a_frame_not_after_the_word(self):
        f = words_fake()
        say(f, "go to where i say is tight")
        self.assertAlmostEqual(f.timeline["playhead"] * 30, round(f.timeline["playhead"] * 30), places=6)
        self.assertLessEqual(f.timeline["playhead"], 22.0 + 1e-9)                    # the word starts at 22.0

    def test_not_found(self):
        f = words_fake()
        with self.assertRaises(SkillError) as e:
            say(f, "go to where i say elephant")
        self.assertIn("did not hear", str(e.exception))
        self.assertEqual(f.timeline["playhead"], 0.0)

    def test_count_and_list(self):
        f = words_fake()
        out = say(f, "how many times do i say budget")
        self.assertIn("3 times", out)
        self.assertIn("00:00:21:09", out)
        self.assertEqual(f.timeline["playhead"], 0.0)                                # does not move

    def test_nth_and_preroll_via_tool(self):
        f = words_fake()
        run_tool("navplus_go", {"to": "said", "words": "budget", "direction": "2", "preroll": 0.5}, f.context())
        self.assertAlmostEqual(f.timeline["playhead"], 24.8, places=1)
        with self.assertRaises(SkillError):
            run_tool("navplus_go", {"to": "said", "words": "budget", "direction": "9"}, f.context())

    def test_no_repeat_without_a_previous_search(self):
        with self.assertRaises(SkillError):
            say(words_fake(), "next match")

    def test_muted_and_disabled_audio_is_skipped(self):
        tl = words_fake().timeline
        tl["tracks"]["audio"][0]["muted"] = True
        tl["tracks"]["video"][0]["clips"][0]["enabled"] = False
        # audio muted -> falls to video clips, which are disabled -> nothing to search
        with self.assertRaises(SkillError):
            say(FakePremiere(tl), "go to where i say budget")

    def test_unreadable_media_is_reported_not_hidden(self):
        def boom(path, ctx):
            raise OSError("no such file")
        N._transcribe = boom
        with self.assertRaises(SkillError) as e:
            say(words_fake(), "go to where i say budget")
        self.assertIn("could not transcribe", str(e.exception))

    def test_empty_query(self):
        with self.assertRaises(SkillError):
            N.clean_query("   ")


class BackAndSpots(unittest.TestCase):
    def setUp(self):
        N.MEMORY.reset()

    def test_back_returns_to_before_the_jump_and_forward_undoes_it(self):
        f = fake()
        f.timeline["playhead"] = 2.0
        say(f, "next gap on v1")                        # leaves 2.0, lands 5.0
        out = say(f, "go back to where I was")
        self.assertEqual(f.timeline["playhead"], 2.0)
        self.assertIn("00:00:02:00", out)
        say(f, "go forward again")
        self.assertEqual(f.timeline["playhead"], 5.0)

    def test_back_with_no_history(self):
        with self.assertRaises(SkillError) as e:
            say(fake(), "go back to where i was")
        self.assertIn("no earlier spot", str(e.exception))

    def test_back_chain(self):
        f = fake()
        f.timeline["playhead"] = 1.0
        say(f, "next gap on v1")
        say(f, "next gap on v1")
        say(f, "go back to where i was")
        self.assertEqual(f.timeline["playhead"], 5.0)
        say(f, "go back to where i was")
        self.assertEqual(f.timeline["playhead"], 1.0)

    def test_spots(self):
        f = fake()
        f.timeline["playhead"] = 12.0
        self.assertIn('"intro"', say(f, "remember this as intro"))
        f.timeline["playhead"] = 3.0
        say(f, "remember this spot")
        self.assertIn("spot 1", say(f, "list my spots"))
        say(f, "jump to my intro spot")
        self.assertEqual(f.timeline["playhead"], 12.0)
        say(f, "go to spot intr")                       # a near miss resolves
        self.assertEqual(f.timeline["playhead"], 12.0)
        with self.assertRaises(SkillError) as e:
            say(f, "go to spot zebra")
        self.assertIn("intro", str(e.exception))
        say(f, "go back to where i was")
        self.assertEqual(f.timeline["playhead"], 3.0)   # the no-op jump from intro to intro is skipped; back is where it began
        self.assertIn("Forgot 2", run_tool("navplus_spots", {"action": "clear"}, f.context()))

    def test_go_to_my_spot_with_a_single_spot(self):
        f = fake()
        f.timeline["playhead"] = 7.0
        say(f, "remember here")
        f.timeline["playhead"] = 0.0
        say(f, "go to my spot")
        self.assertEqual(f.timeline["playhead"], 7.0)


class Transport(unittest.TestCase):
    def setUp(self):
        N.MEMORY.reset()

    def transport_fake(self, playing=True, stopped=True):
        f = fake()
        f.on("nimbusNavplusPlay", lambda a: self._play(f, a, playing))
        f.on("nimbusNavplusStop", lambda a: {"wasPlaying": playing, "stopped": stopped, "verified": stopped,
                                              "method": "stop", "position": 9.0, "fps": 30.0, "sequenceId": "seq-1"})
        return f

    def _play(self, f, a, playing):
        import json
        spec = json.loads(a["specJson"])
        started = f.timeline["playhead"]
        frm = spec["fromSeconds"] if spec.get("fromSeconds") is not None else started
        return {"playing": playing, "startedAt": started, "from": frm, "now": frm + 0.4, "speed": spec["speed"],
                "sequenceId": "seq-1", "fps": 30.0, "reason": "end of the sequence"}

    def test_play_variants(self):
        f = self.transport_fake()
        f.timeline["playhead"] = 4.0
        self.assertIn("Playing from 00:00:04:00", say(f, "play from here"))
        say(f, "play from the start")
        self.assertEqual(f.called("nimbusNavplusPlay")[-1]["specJson"].count("0.0"), 1)
        self.assertIn("1:30".replace("1:30", "00:01:30:00"), say(f, "play from 1:30"))
        say(f, "play at half speed")
        self.assertIn('"speed": 0.5', f.called("nimbusNavplusPlay")[-1]["specJson"])
        self.assertIn("reverse", say(f, "play in reverse"))
        self.assertIn('"inToOut": true', (say(f, "play in to out") and f.called("nimbusNavplusPlay")[-1]["specJson"]))

    def test_play_that_does_not_move_is_an_error(self):
        f = self.transport_fake(playing=False)
        with self.assertRaises(SkillError) as e:
            say(f, "play")
        self.assertIn("did not move", str(e.exception))

    def test_play_clip_uses_selected_clip_start(self):
        f = self.transport_fake()
        f.timeline["tracks"]["video"][0]["clips"][1]["selected"] = True        # clip B starts at 7 s
        out = say(f, "play this clip")
        self.assertIn("B", out)
        self.assertIn("7.0", f.called("nimbusNavplusPlay")[0]["specJson"])

    def test_play_clip_needs_a_clip(self):
        f = self.transport_fake()
        f.timeline["playhead"] = 5.5          # video: gap on V1 but V2's D covers 6-8; audio gap at 5.5
        with self.assertRaises(SkillError):
            say(f, "play this clip")

    def test_pause(self):
        f = self.transport_fake()
        self.assertIn("Stopped at 00:00:09:00", say(f, "pause"))
        self.assertIn("Stopped", say(f, "stop playback"))
        self.assertIn("not running", say(self.transport_fake(playing=False), "pause"))
        with self.assertRaises(SkillError):
            say(self.transport_fake(stopped=False), "pause")

    def test_stop_and_go_back_returns_to_where_playback_started(self):
        f = self.transport_fake()
        f.timeline["playhead"] = 4.0
        say(f, "play from here")                        # playback began at 4.0
        out = say(f, "stop and go back")
        self.assertIn("went back to 00:00:04:00", out.replace("Stopped and w", "w"))
        self.assertEqual(f.timeline["playhead"], 4.0)

    def test_stop_and_go_back_without_known_start(self):
        f = self.transport_fake()
        out = say(f, "stop and go back")
        self.assertIn("did not start this playback", out)

    def test_bare_stop_is_not_taken(self):
        self.assertIsNone(match("stop"))
        self.assertIsNone(match("play from banana"))

    def test_tool(self):
        f = self.transport_fake()
        self.assertIn("Playing", run_tool("navplus_transport", {"action": "play", "from_seconds": 3}, f.context()))
        self.assertIn("Stopped", run_tool("navplus_transport", {"action": "pause"}, f.context()))
        with self.assertRaises(SkillError):
            run_tool("navplus_transport", {"action": "dance"}, f.context())


class Zoom(unittest.TestCase):
    def test_fit_says_asked_not_done(self):
        f = fake()
        f.on("nimbusNavplusZoom", {"requested": True, "verified": False, "method": "qe.zoomToFit", "mode": "fit"})
        out = say(f, "zoom the timeline to fit")
        self.assertIn("Asked Premiere", out)
        self.assertIn("can't confirm", out)
        self.assertEqual(f.called("nimbusNavplusZoom")[0], {"mode": "fit", "times": 1})

    def test_steps_and_selection(self):
        f = fake()
        f.on("nimbusNavplusZoom", {"requested": True, "verified": False, "method": "menu:Zoom In"})
        say(f, "zoom in on the timeline two times")
        self.assertEqual(f.called("nimbusNavplusZoom")[0], {"mode": "in", "times": 2})
        say(f, "zoom to selection")
        self.assertEqual(f.called("nimbusNavplusZoom")[1]["mode"], "selection")

    def test_bad_mode(self):
        with self.assertRaises(SkillError):
            run_tool("navplus_timeline_zoom", {"mode": "sideways"}, fake().context())


class Registered(unittest.TestCase):
    def test_commands_have_examples_that_route_to_them(self):
        mine = [c for c in editing.COMMANDS if c.module.endswith("navplus")]
        self.assertGreaterEqual(len(mine), 15)
        for c in mine:
            self.assertGreaterEqual(len(c.examples), 2, c.name)
            for ex in c.examples:
                got = match(ex)
                self.assertTrue(got and got[0] is c, f"{ex!r} -> {got[0].name if got else None}, wanted {c.name}")

    def test_names_prefixed_and_tools_found(self):
        for c in editing.COMMANDS:
            if c.module.endswith("navplus"):
                self.assertTrue(c.name.startswith("navplus_"))
        names = [t["name"] for t in editing.find_tools("go to where I say a word in the transcript")]
        self.assertIn("navplus_go", names)
        self.assertIn("navplus_transport", [t["name"] for t in editing.find_tools("pause playback")])


if __name__ == "__main__":
    unittest.main()
