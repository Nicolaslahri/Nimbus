"""converse.py: the follow-up window state machine (fake clock), answer parsing, barge-in, spoken output adapters,
and the hooks in nimbusd.Daemon.heard."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import converse
from converse import Answer, BargeInDetector, Converse, IDLE, LISTENING, SPEAKING


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class FakeSpeaker:
    available = True

    def __init__(self):
        self.spoken, self.stopped, self.done = [], 0, None

    def speak(self, text, done=None):
        self.spoken.append(text)
        self.done = done
        return True

    def stop(self):
        self.stopped += 1
        self.done = None


def make(**cfg):
    clock, events = Clock(), []
    c = Converse({"converse": cfg} if cfg else None, lambda ev, d: events.append((ev, d)), clock)
    return c, clock, events


class Settings(unittest.TestCase):
    def test_defaults_and_overrides(self):
        s = converse.settings(None)
        self.assertTrue(s["enabled"])
        self.assertEqual(s["window_secs"], 8.0)
        s = converse.settings({"converse": {"window_secs": 12, "tts": True, "bogus": 1}})
        self.assertEqual(s["window_secs"], 12.0)
        self.assertTrue(s["tts"])
        self.assertNotIn("bogus", s)

    def test_bad_values_ignored_and_clamped(self):
        s = converse.settings({"converse": {"window_secs": "soon", "enabled": "yes", "grace_secs": -3}})
        self.assertEqual(s["window_secs"], 8.0)
        self.assertTrue(s["enabled"])
        self.assertEqual(s["grace_secs"], 0.0)
        self.assertEqual(converse.settings({"converse": {"window_secs": 9999}})["window_secs"], 60.0)


class Answers(unittest.TestCase):
    def test_yes_no(self):
        for t in ("yes", "Yeah sure", "ok go ahead", "Haan"):
            self.assertIs(converse.parse_yes_no(t), True, t)
        for t in ("no", "nope, cancel that", "Nahi", "never mind"):
            self.assertIs(converse.parse_yes_no(t), False, t)
        for t in ("open youtube", "what's the weather", "nothing much"):
            self.assertIsNone(converse.parse_yes_no(t), t)

    def test_choice_by_position(self):
        o = ["Blue Lagoon", "Red Rocks", "Green Bay"]
        for t, i in (("the second", 1), ("two", 1), ("number 2", 1), ("option 3", 2), ("the last one", 2),
                     ("last", 2), ("the first one", 0), ("one", 0), ("third", 2), ("I want the second one please", 1)):
            self.assertEqual(converse.resolve_choice(t, o), i, t)

    def test_choice_by_name(self):
        o = ["Blue Lagoon", "Red Rocks", "Green Bay"]
        self.assertEqual(converse.resolve_choice("green bay", o), 2)
        self.assertEqual(converse.resolve_choice("the red one", o), 1)
        self.assertEqual(converse.resolve_choice("play Blue Lagoon please", o), 0)

    def test_pronoun_one_is_not_a_number(self):
        self.assertEqual(converse.resolve_choice("the green one", ["Blue Lagoon", "Red Rocks", "Green Bay"]), 2)

    def test_choice_names_that_contain_numbers(self):
        o = ["Studio One", "Studio Two"]
        self.assertEqual(converse.resolve_choice("studio two", o), 1)

    def test_choice_unresolved(self):
        o = ["Blue Lagoon", "Red Rocks", "Green Bay"]
        for t in ("what's the weather", "the fifth", "", "banana"):
            self.assertIsNone(converse.resolve_choice(t, o), t)
        self.assertIsNone(converse.resolve_choice("the first", []))

    def test_dict_options_use_label(self):
        o = [{"label": "Work calendar", "request": "show work"}, {"label": "Home calendar", "request": "show home"}]
        self.assertEqual(converse.resolve_choice("home", o), 1)


class Window(unittest.TestCase):
    def test_idle_until_nimbus_speaks(self):
        c, clock, _ = make()
        self.assertEqual(c.state, IDLE)
        self.assertIsNone(c.route("yes"))

    def test_say_opens_window_that_expires_on_idle(self):
        c, clock, ev = make(window_secs=8)
        c.on_say("It is 14:05")
        self.assertEqual(c.state, LISTENING)
        clock.advance(7.9)
        self.assertEqual(c.state, LISTENING)
        self.assertAlmostEqual(c.remaining(), 0.1, places=1)
        clock.advance(0.2)
        self.assertEqual(c.state, IDLE)
        self.assertEqual(c.stats["expired"], 1)
        self.assertIsNone(c.route("and tomorrow"))
        self.assertEqual([d["state"] for e, d in ev if e == "converse"], ["listening", "idle"])

    def test_tick_emits_expiry_without_other_events(self):
        c, clock, ev = make(window_secs=5)
        c.on_say("Done")
        clock.advance(6)
        self.assertTrue(c.tick())
        self.assertFalse(c.tick())
        self.assertEqual(ev[-1][1]["state"], "idle")

    def test_disabled_never_listens(self):
        c, _, _ = make(enabled=False)
        c.on_say("Hello")
        c.expect("yes_no", skill="x")
        self.assertEqual(c.state, IDLE)

    def test_after_answers_off_needs_a_question(self):
        c, _, _ = make(after_answers=False)
        c.on_say("It is 14:05")
        c.after_answer()
        self.assertEqual(c.state, IDLE)
        c.expect("yes_no", skill="x")
        self.assertEqual(c.state, LISTENING)

    def test_plain_follow_up_is_addressed_to_nimbus(self):
        c, _, _ = make()
        c.on_say("It is sunny, 21 degrees")
        r = c.route("and tomorrow")
        self.assertEqual((r.request, r.plain, r.how), ("and tomorrow", True, "follow-up"))
        self.assertEqual(c.state, IDLE)  # one utterance per window; the reply opens the next

    def test_speaking_while_the_window_runs_out_holds_it_open(self):
        c, clock, _ = make(window_secs=8, grace_secs=4)
        c.on_say("Which one?")
        clock.advance(7)
        c.voice_activity(True)
        clock.advance(30)  # a long sentence
        self.assertEqual(c.state, LISTENING)
        c.voice_activity(False)  # transcription still to come: a grace period
        clock.advance(3)
        self.assertEqual(c.state, LISTENING)
        clock.advance(2)
        self.assertEqual(c.state, IDLE)

    def test_voice_activity_ignored_when_not_listening(self):
        c, clock, _ = make()
        c.voice_activity(True)
        self.assertEqual(c.state, IDLE)
        clock.advance(100)
        self.assertEqual(c.state, IDLE)

    def test_expiry_drops_the_expectation(self):
        c, clock, _ = make(window_secs=3)
        c.on_say("Delete it?")
        c.expect("yes_no", skill="files")
        clock.advance(4)
        self.assertIsNone(c.expects)
        self.assertIsNone(c.route("yes"))

    def test_close(self):
        c, _, _ = make()
        c.on_say("x")
        c.close()
        self.assertEqual(c.state, IDLE)

    def test_snapshot(self):
        c, _, _ = make()
        c.on_say("Which one?")
        c.expect("choice", skill="music", options=["A", {"label": "B"}])
        s = c.snapshot()
        self.assertEqual((s["state"], s["expects"], s["skill"], s["options"]), (LISTENING, "choice", "music", ["A", "B"]))


class Routing(unittest.TestCase):
    OPTS = ["Blue Lagoon", "Red Rocks", "Green Bay"]

    def test_which_one_the_second(self):
        c, _, _ = make()
        picked = []
        c.on_say("Which one? Blue Lagoon, Red Rocks or Green Bay?")
        c.expect("choice", skill="music", options=self.OPTS, on_answer=lambda a: picked.append((a.index, a.value)) or True)
        r = c.route("the second")
        self.assertTrue(r.consumed)
        self.assertEqual(picked, [(1, "Red Rocks")])
        self.assertEqual(r.skill, "music")

    def test_choice_without_handler_becomes_a_request(self):
        c, _, _ = make()
        c.on_say("Which one?")
        c.expect("choice", skill="music", options=[{"label": "Blue Lagoon", "request": "play Blue Lagoon"}, "Red Rocks"])
        self.assertEqual(c.route("the first one").request, "play Blue Lagoon")
        c.on_say("Which one?")
        c.expect("choice", options=["Blue Lagoon", "Red Rocks"])
        self.assertEqual(c.route("two").request, "Red Rocks")

    def test_handler_can_rewrite_into_a_request(self):
        c, _, _ = make()
        c.on_say("Which?")
        c.expect("choice", options=["a", "b"], on_answer=lambda a: f"open {a.value}")
        self.assertEqual(c.route("second").request, "open b")

    def test_handler_may_speak_again_and_open_a_fresh_window(self):
        c, clock, _ = make()
        c.on_say("Which?")
        c.expect("choice", options=["a", "b"], on_answer=lambda a: (c.on_say("Playing b"), True)[1])
        r = c.route("b")
        self.assertTrue(r.consumed)
        self.assertEqual(c.state, LISTENING)  # the reply's own window survived

    def test_broken_handler_does_not_eat_the_answer(self):
        c, _, _ = make()
        c.on_say("Which?")

        def boom(a):
            raise RuntimeError("bug")
        c.expect("choice", options=["a", "b"], on_answer=boom)
        self.assertEqual(c.route("the second").request, "b")

    def test_yes_no(self):
        c, _, _ = make()
        got = []
        c.on_say("Delete the 3 files?")
        c.expect("yes_no", skill="files", on_answer=lambda a: got.append(a.value) or True)
        self.assertTrue(c.route("yeah do it").consumed)
        self.assertEqual(got, [True])

    def test_no_means_no(self):
        c, _, _ = make()
        got = []
        c.on_say("Send it?")
        c.expect("yes_no", on_answer=lambda a: got.append(a.value) or True)
        c.route("nope")
        self.assertEqual(got, [False])

    def test_unusable_answer_falls_back_to_normal_routing(self):
        c, _, _ = make()
        got = []
        c.on_say("Delete the 3 files?")
        c.expect("yes_no", on_answer=lambda a: got.append(a) or True)
        self.assertIsNone(c.route("open youtube"))
        self.assertEqual(got, [])  # the skill was never called with a non-answer: nothing is deleted
        self.assertEqual(c.state, IDLE)
        self.assertIsNone(c.expects)

    def test_unresolved_choice_falls_back(self):
        c, _, _ = make()
        c.on_say("Which one?")
        c.expect("choice", options=self.OPTS)
        self.assertIsNone(c.route("what's the weather"))

    def test_free_text_short_goes_to_skill_long_goes_normal(self):
        c, _, _ = make()
        c.on_say("Which city are you in?")
        c.expect("text", skill="quick")
        r = c.route("Mumbai")
        self.assertEqual((r.request, r.plain), ("Mumbai", False))
        c.on_say("Which city are you in?")
        c.expect("text", skill="quick")
        self.assertIsNone(c.route("actually can you open the browser and search for flights to Paris next week"))

    def test_expectation_used_once(self):
        c, _, _ = make()
        c.on_say("Which?")
        c.expect("choice", options=["a", "b"])
        c.route("a")
        r = c.route("hello")  # window closed after one answer
        self.assertIsNone(r)

    def test_expect_before_anything_was_said_opens_window(self):
        c, _, _ = make()
        c.expect("yes_no", skill="x")
        self.assertEqual(c.state, LISTENING)


class BargeIn(unittest.TestCase):
    def speaking(self, **cfg):
        c, clock, ev = make(tts=True, **cfg)
        sp = FakeSpeaker()
        c.speaker = sp
        c.on_say("Here is a long answer about the weather")
        return c, clock, ev, sp

    def test_tts_speaks_then_window_opens_when_done(self):
        c, clock, ev, sp = self.speaking()
        self.assertEqual(c.state, SPEAKING)
        self.assertEqual(sp.spoken, ["Here is a long answer about the weather"])
        clock.advance(20)  # a long speech does not use up the window
        self.assertEqual(c.state, SPEAKING)
        sp.done()
        self.assertEqual(c.state, LISTENING)
        self.assertAlmostEqual(c.remaining(), 8.0)

    def test_interrupting_stops_speech_and_listens(self):
        c, clock, ev, sp = self.speaking()
        self.assertTrue(c.barge_in())
        self.assertEqual(sp.stopped, 1)
        self.assertEqual(c.state, LISTENING)
        clock.advance(60)  # they are mid-sentence: the window waits
        self.assertEqual(c.state, LISTENING)
        c.voice_activity(False)
        clock.advance(5)
        self.assertEqual(c.state, IDLE)
        self.assertEqual(c.stats["barge_ins"], 1)

    def test_barge_in_routes_the_interruption(self):
        c, _, _, sp = self.speaking()
        c.barge_in()
        r = c.route("stop, play something else")
        self.assertEqual(r.request, "stop, play something else")

    def test_barge_in_keeps_the_open_question(self):
        c, _, _, sp = self.speaking()
        c.expect("choice", skill="music", options=["a", "b"])
        c.barge_in()
        self.assertEqual(c.route("the second").request, "b")

    def test_barge_in_when_not_speaking_does_nothing(self):
        c, _, _ = make(tts=True)
        self.assertFalse(c.barge_in())
        c2, _, _, sp = self.speaking(barge_in=False)
        self.assertFalse(c2.barge_in())
        self.assertEqual(sp.stopped, 0)
        self.assertEqual(c2.state, SPEAKING)

    def test_stale_done_after_barge_in_is_harmless(self):
        c, _, _, sp = self.speaking()
        done = sp.done
        c.barge_in()
        c.close()
        done()  # the old speech callback fires late
        self.assertEqual(c.state, IDLE)

    def test_tts_without_a_voice_installed_stays_text_only(self):
        c, _, _ = make(tts=True)
        c.speaker = SimpleNamespace(available=False)
        c.on_say("Hello")
        self.assertEqual(c.state, LISTENING)

    def test_events_tell_the_bar_when_to_watch_for_barge_in(self):
        c, _, ev, sp = self.speaking()
        states = [d["state"] for e, d in ev]
        self.assertEqual(states, ["speaking"])
        self.assertTrue(ev[0][1]["barge_in"])


class Detector(unittest.TestCase):
    def feed(self, det, levels):
        return [det.feed(x) for x in levels]

    def test_quiet_room_headset_user_talks_over(self):
        d = BargeInDetector()
        out = self.feed(d, [0.002] * 30 + [0.08] * 10)
        self.assertFalse(any(out[:30]))
        self.assertTrue(any(out[30:]))

    def test_echo_of_its_own_speech_is_ignored(self):
        d = BargeInDetector()
        echo = [0.05, 0.06, 0.045, 0.055] * 40  # loud speakers into the mic, steadily
        self.assertFalse(any(self.feed(d, echo)))

    def test_user_clearly_louder_than_the_echo_triggers(self):
        d = BargeInDetector()
        self.feed(d, [0.05] * 40)
        self.assertTrue(any(self.feed(d, [0.25] * 10)))

    def test_short_click_does_not_trigger(self):
        d = BargeInDetector()
        out = self.feed(d, [0.002] * 20 + [0.2] * 3 + [0.002] * 20)
        self.assertFalse(any(out))

    def test_first_moments_count_as_echo_learning(self):
        d = BargeInDetector()
        self.assertFalse(any(self.feed(d, [0.3] * 10)))  # the grace period: speech onset bleed
        self.assertGreaterEqual(d.threshold, 0.3 * d.ratio)

    def test_reset_for_a_new_utterance(self):
        d = BargeInDetector()
        self.feed(d, [0.3] * 40)
        d.reset()
        self.assertEqual(d.echo, 0.0)
        self.assertEqual(d.seen, 0)


class SpeakerAdapters(unittest.TestCase):
    def which(self, *have):
        return lambda t: f"/usr/bin/{t}" if t in have else None

    def test_linux_prefers_speech_dispatcher(self):
        s = converse.Speaker("linux", self.which("spd-say", "espeak-ng"))
        self.assertTrue(s.available)
        argv, env = s.command("It is **14:05**, see https://x.org/a")
        self.assertEqual(argv[0], "spd-say")
        self.assertNotIn("**", argv[-1])
        self.assertNotIn("https", argv[-1])

    def test_linux_falls_back_to_espeak(self):
        s = converse.Speaker("linux", self.which("espeak-ng"))
        self.assertEqual(s.command("hi")[0][0], "espeak-ng")

    def test_windows_text_goes_through_the_environment(self):
        s = converse.Speaker("win32", self.which("powershell"))
        argv, env = s.command("hello'; Remove-Item x")
        self.assertEqual(argv[0], "powershell")
        self.assertNotIn("Remove-Item", " ".join(argv))
        self.assertEqual(env["NIMBUS_SAY"], "hello'; Remove-Item x")

    def test_macos_uses_say(self):
        s = converse.Speaker("darwin", self.which("say"))
        self.assertEqual(s.command("hi")[0][0], "say")

    def test_no_voice_degrades_to_silence(self):
        s = converse.Speaker("linux", self.which())
        self.assertFalse(s.available)
        done = []
        self.assertFalse(s.speak("hello", done=lambda: done.append(1)))
        self.assertEqual(done, [1])
        s.stop()  # harmless

    def test_speak_runs_the_process_and_calls_done(self):
        procs = []

        class P:
            def __init__(self, argv, **kw):
                self.argv, self.ended = argv, threading.Event()
                procs.append(self)
                self.ended.set()

            def wait(self):
                self.ended.wait(2)

            def terminate(self):
                self.ended.set()
        s = converse.Speaker("linux", self.which("espeak"), popen=P)
        done = threading.Event()
        s.speak("one", done=lambda: None)
        s.speak("two", done=done.set)
        self.assertTrue(done.wait(2))
        self.assertEqual([p.argv[-1] for p in procs], ["one", "two"])

    def test_stop_terminates_and_drops_queue_without_done(self):
        started, release = threading.Event(), threading.Event()
        called, terminated = [], []

        class P:
            def __init__(self, argv, **kw):
                started.set()

            def wait(self):
                release.wait(2)

            def terminate(self):
                terminated.append(1)
                release.set()
        s = converse.Speaker("linux", self.which("espeak"), popen=P)
        s.speak("long one", done=lambda: called.append("a"))
        s.speak("second", done=lambda: called.append("b"))
        self.assertTrue(started.wait(2))
        s.stop()
        time.sleep(0.1)
        self.assertEqual(terminated, [1])
        self.assertEqual(called, [])
        self.assertEqual(s._queue, [])

    def test_speech_dispatcher_is_cancelled_too(self):
        calls = []

        class P:
            def __init__(self, argv, **kw):
                calls.append(argv)

            def wait(self):
                pass

            def terminate(self):
                pass
        s = converse.Speaker("linux", self.which("spd-say"), popen=P)
        s.stop()
        self.assertIn(["spd-say", "-S"], calls)


class DaemonHooks(unittest.TestCase):
    """nimbusd.Daemon.heard asks the follow-up window first."""

    def daemon(self, **cfg):
        import nimbusd
        clock = Clock()
        conv = Converse({"converse": cfg} if cfg else None, lambda e, d: None, clock)
        d = SimpleNamespace(task=None, jobs=SimpleNamespace(waiting=lambda: False), converse=conv, armed_until=0.0,
                            pending=None, last_task_end=0.0, bridge=mock.Mock(up=False), dict=None, goals=None, tutor=None, loop_control=lambda t: False,
                            intent=mock.Mock(check=mock.Mock(return_value=(False, "", "not for me"))))
        return nimbusd, d, conv, clock

    def run_heard(self, nimbusd, d, text):
        sent = []
        with mock.patch.object(nimbusd, "emit", lambda ev, data: sent.append((ev, data))), \
                mock.patch.object(nimbusd, "PRESENCE", SimpleNamespace(start=lambda s: None, windows=[], playing=False,
                                                                       headset=False)):
            nimbusd.Daemon.heard(d, {"text": text})
        return [x for x in sent if x[0] == "heard"]

    def test_reply_in_the_window_needs_no_wake_word(self):
        nimbusd, d, conv, _ = self.daemon()
        conv.on_say("Which one?")
        conv.expect("choice", skill="music", options=["Blue Lagoon", {"label": "Red Rocks", "request": "play Red Rocks"}])
        (ev, data), = self.run_heard(nimbusd, d, "the second")
        self.assertTrue(data["addressed"])
        self.assertEqual((data["request"], data["how"]), ("play Red Rocks", "follow-up"))
        d.intent.check.assert_not_called()

    def test_consumed_answer_runs_nothing_more(self):
        nimbusd, d, conv, _ = self.daemon()
        got = []
        conv.on_say("Delete?")
        conv.expect("yes_no", on_answer=lambda a: got.append(a.value) or True)
        (ev, data), = self.run_heard(nimbusd, d, "yes")
        self.assertTrue(data["consumed"])
        self.assertEqual(got, [True])
        self.assertEqual(data["request"], "")

    def test_outside_the_window_normal_routing_applies(self):
        nimbusd, d, conv, clock = self.daemon()
        conv.on_say("Which one?")
        clock.advance(30)
        (ev, data), = self.run_heard(nimbusd, d, "the second")
        self.assertFalse(data["addressed"])
        d.intent.check.assert_called_once()

    def test_non_answer_falls_back_to_normal_routing(self):
        nimbusd, d, conv, _ = self.daemon()
        conv.on_say("Delete?")
        conv.expect("yes_no", on_answer=lambda a: self.fail("not an answer"))
        self.run_heard(nimbusd, d, "what is the weather like")
        d.intent.check.assert_called_once()

    def test_music_playing_distrusts_bare_follow_ups(self):
        import nimbusd
        d = self.daemon()[1]
        conv = d.converse
        conv.on_say("Done")
        sent = []
        with mock.patch.object(nimbusd, "emit", lambda ev, data: sent.append((ev, data))), \
                mock.patch.object(nimbusd, "PRESENCE", SimpleNamespace(start=lambda s: None, windows=[], playing=True,
                                                                       headset=False)):
            nimbusd.Daemon.heard(d, {"text": "baby baby baby oh"})
        d.intent.check.assert_called_once()

    def test_say_events_reach_the_window(self):
        import nimbusd
        c = Converse(None, lambda e, d: None, Clock())
        with mock.patch.object(nimbusd, "SAY_HOOK", c.on_say), mock.patch.object(nimbusd, "log_line"), \
                mock.patch("sys.stdout", new=mock.MagicMock()):
            nimbusd.emit("say", "It is 14:05")
        self.assertEqual(c.state, LISTENING)


if __name__ == "__main__":
    unittest.main()
