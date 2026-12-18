"""Run with python -m unittest discover -s tests. No mic, network, or live desktop."""
import tempfile
import time
import unittest
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

import nimbusd
import quick
from voice import attention
from voice.speaker import Profile
from voice.streaming import FRAME, Turns, SpeakerMismatch


def intent(text, **context):
    return attention.classify(text, quick.match, **context)


class AttentionTests(unittest.TestCase):
    def test_commands(self):
        for line in ("Open Spotify", "Can you open Chrome?", "Volume down", "Scroll up",
                     "Take a screenshot", "What time is it?", "What's the weather?",
                     "Set a 10 minute timer", "Switch to workspace 3", "Show system stats"):
            with self.subTest(line=line):
                self.assertIsNotNone(intent(line))

    def test_voice_requests_during_playback(self):
        self.assertTrue(intent("Open Spotify", playing=True, matched=True))
        self.assertTrue(intent("What time is it?", playing=True, matched=True))
        self.assertIsNone(intent("Open Spotify", playing=True, matched=True, call=True))
        self.assertIsNone(intent("Open the door", playing=True, matched=True))
        self.assertEqual(intent("Hey, Nimbus, what time is it?", call=True)[0], "what time is it?")
        self.assertEqual(intent("निंबस, what time is it?")[0], "what time is it?")
        _, actions = nimbusd.fast_path("What time is it?", SimpleNamespace(up=False))
        self.assertEqual(actions[0]["args"]["do"], "say_time")

    def test_open_website_tab(self):
        url = "https://www.youtube.com"
        for text in ("Open YouTube tab.", "Open a new YouTube tab", "Open YouTube in a new tab",
                     "Open You Tube tab", "Could you please open up a YouTube tab for me?",
                     "Open YouTube", "Open the YouTube tab"):
            with self.subTest(text=text):
                cmd, _ = intent(text, matched=True, playing=True)
                self.assertEqual(attention.hold_ms(text), 160)
                for phrase in (text, cmd):
                    _, actions = nimbusd.fast_path(phrase, SimpleNamespace(up=True))
                    self.assertEqual(actions, [{"do": "web_go", "url": url, "new_tab": True}])
                    _, actions = nimbusd.fast_path(phrase, SimpleNamespace(up=False))
                    self.assertEqual(actions, [{"do": "open", "target": url}])
        self.assertEqual(attention.site_url("open github tab"), "https://github.com")
        self.assertEqual(attention.site_url("open spotify tab"), "https://open.spotify.com")
        self.assertIsNone(attention.site_url("open spotify"))
        for text in ("I said open YouTube tab", "Open YouTube tab on your phone", "Open YouTube tab and send it",
                     "Open a random tab", "Open YouTube tab on his computer"):
            self.assertIsNone(intent(text, matched=True), text)
        self.assertIsNone(intent("Open YouTube tab", call=True, matched=True))

    def test_no_name_needed(self):
        for text in ("Explain this spreadsheet", "Search for jazz on YouTube",
                     "What's the capital of Peru?", "Can you hear me?", "How do I fix this error?"):
            self.assertTrue(intent(text, matched=True, playing=True), text)
        self.assertTrue(intent("Make it shorter", matched=True, recent="Explain this spreadsheet"))
        for text in ("Where are you going?", "What is he saying?", "Can you send me that?",
                     "I said open Spotify", "Did you see that?", "Bro, tell me more"):
            self.assertIsNone(intent(text, matched=True, recent="Explain this spreadsheet"), text)

    def test_no_blanket_followup(self):
        for line in ("No, I said stop", "Can you send me that tomorrow?", "Okay sure",
                     "Bro, open Spotify on your phone", "Mom I am coming",
                     "I was wondering what the weather would be like", "I told her to open Chrome",
                     "Open the door", "Delete that", "Tell him about the video", "Send it",
                     "Run this command", "Are you listening?", "Nimbus is always listening",
                     "Shut down the computer", "Can you help me?", "Go back", "Nice work",
                     "Turn it down a little", "The second one"):
            with self.subTest(line=line):
                self.assertIsNone(intent(line, recent="Take a screenshot"))

    def test_context(self):
        self.assertEqual(intent("Turn it down a little", playing=True)[0], "volume down")
        self.assertEqual(intent("Make it a little louder", recent="Open Spotify")[0], "volume up")
        self.assertTrue(intent("The second one", recent="Show me the options"))
        self.assertIsNone(intent("Open Spotify", call=True))
        self.assertIsNone(intent("Open Spotify", playing=True))
        self.assertIsNone(intent("Open Spotify", busy=True))
        self.assertIsNone(intent("Pause", call=True, playing=True))
        self.assertTrue(intent("Pause", playing=True))
        self.assertEqual(intent("Hey Nimbus, open Spotify", call=True, playing=True)[0], "open Spotify")
        self.assertIsNone(intent("I was talking to my friend", pending={"slot": "weather_place"}))
        self.assertTrue(intent("Yes", pending={"slot": "weather_place", "hint": "Mumbai"}))

    def test_daemon_avoids_remote_and_os_work(self):
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        d.task = None
        d.attention = SimpleNamespace(state=(False, False))
        d.history = [{"request": "Open Spotify"}]
        d.last_task_end = time.time()
        d.armed_until = 0
        d.pending = None
        with patch.object(nimbusd, "emit") as emit, patch.object(nimbusd, "mpris_players") as media, \
                patch.object(nimbusd.desktop, "list_windows") as windows, patch.object(nimbusd, "Brain") as remote:
            d.heard({"text": "What did she say about dinner?"})
            emit.assert_called_once_with("voiceSkip", "intent")
            d.heard({"text": "Nimbus"})
            self.assertEqual(emit.call_args.args[1]["how"], "wake")
            d.heard({"text": "Explain how this spreadsheet works"})
            self.assertEqual(emit.call_args.args[1]["how"], "after wake word")
            self.assertEqual(d.armed_until, 0)
            d.pending = {"slot": "weather_place", "until": time.time() + 10}
            d.heard({"text": "Nimbus, open Chrome"})
            self.assertIsNone(d.pending)
            d.task = Mock(_running=True)
            d.heard({"text": "Open Spotify"})
            d.task.stop.assert_not_called()
            d.heard({"text": "Stop"})
            d.task.stop.assert_called_once()
            media.assert_not_called()
            windows.assert_not_called()
            remote.assert_not_called()


class Immediate:
    def submit(self, fn, audio):
        f = Future()
        try:
            f.set_result(fn(audio))
        except Exception as error:
            f.set_exception(error)
        return f


class StreamingTests(unittest.TestCase):
    def setUp(self):
        self.emitted = []
        self.decode = Mock(return_value="Open Spotify")
        self.turns = Turns(self.decode, Immediate(), lambda t, ms: self.emitted.append(t), self.fail)

    def feed(self, count, speaking=True):
        for _ in range(count):
            self.turns.feed(np.zeros(FRAME, np.float32), float(speaking))

    def test_voice_mismatch_feedback(self):
        skipped = []
        self.turns.on_skip = skipped.append
        self.decode.side_effect = SpeakerMismatch
        self.feed(20)
        self.feed(25, False)
        self.assertEqual(skipped, ["speaker"])
        self.assertFalse(self.emitted)

    def test_short_command(self):
        self.feed(25)
        self.feed(4, False)
        self.assertFalse(self.emitted)
        self.feed(1, False)
        self.assertEqual(self.emitted, ["Open Spotify"])
        self.feed(50, False)
        self.assertEqual(self.decode.call_count, 1)

    def test_resume_invalidates_guess(self):
        self.feed(16)
        self.feed(3, False)
        self.feed(9)
        self.decode.return_value = "Open Spotify on your phone"
        self.feed(24, False)
        self.assertEqual(self.emitted, ["Open Spotify on your phone"])
        self.assertIsNone(intent(self.emitted[0]))

    def test_no_speculative_execution(self):
        self.feed(65)
        self.assertTrue(self.decode.called)
        self.assertFalse(self.emitted)
        self.turns.reset()
        self.feed(30, False)
        self.assertFalse(self.emitted)

    def test_incomplete_waits(self):
        self.decode.return_value = "Set a timer for"
        self.feed(32)
        self.feed(19, False)
        self.assertFalse(self.emitted)
        self.feed(18)
        self.decode.return_value = "Set a timer for five minutes"
        self.feed(20, False)
        self.assertEqual(self.emitted, [self.decode.return_value])

    def test_long_background_speech(self):
        self.decode.return_value = "Bro, can you hear me"
        self.feed(60)
        self.feed(30, False)
        self.assertFalse(self.emitted)
        self.assertEqual(self.decode.call_count, 1)

    def test_enrollment_suspends_commands(self):
        with tempfile.TemporaryDirectory() as root, patch("voice.speaker.threading.Thread"):
            profile = Profile(Mock(), Path(root) / "profile.npy")
            profile.command("enroll")
            self.assertFalse(profile.matches(None))
            profile.command("cancel")
            self.assertTrue(profile.matches(None))

    def test_speaker_filter(self):
        with tempfile.TemporaryDirectory() as root:
            profile = Profile(Mock(), Path(root) / "profile.npy")
            profile.encoder = Mock(return_value=np.eye(256, dtype=np.float32)[0])
            profile._save(np.zeros(FRAME), profile.generation)
            self.assertTrue(profile.matches(None))
            profile.encoder.return_value = np.eye(256, dtype=np.float32)[1]
            self.assertFalse(profile.matches(None))
            profile.command("forget")
            self.assertFalse(profile.path.exists())
            self.assertTrue(profile.matches(None))


if __name__ == "__main__":
    unittest.main()
