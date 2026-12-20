import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "voice"))
import listen_commands as L  # noqa: E402


class Mute(unittest.TestCase):
    def test_durations(self):
        for text, secs in [("Nimbus, stop listening for 10 minutes", 600),
                           ("stop listening for half an hour", 1800),
                           ("mute yourself for an hour and a half", 5400),
                           ("stop listening for two minutes", 120),
                           ("stop listening for 45 seconds", 45),
                           ("go quiet for 5 minutes", 300),
                           ("10 minute ke liye sunna band karo", 600),
                           ("stop listening for a couple of minutes", 120)]:
            r = L.parse(text)
            self.assertEqual((r or {}).get("cmd"), "mute", text)
            self.assertEqual(r["secs"], secs, text)

    def test_no_time_is_bounded(self):
        r = L.parse("stop listening")
        self.assertEqual(r["secs"], L.DEFAULT_MUTE_S)

    def test_huge_is_capped(self):
        self.assertEqual(L.parse("stop listening for 99 hours")["secs"], L.MAX_MUTE_S)

    def test_long_sentences_are_not_commands(self):
        self.assertIsNone(L.parse("open chrome and stop listening for a bit but also do many other things in the browser please ok"))
        self.assertIsNone(L.parse("the tv is listening to me"))

    def test_unmute(self):
        self.assertEqual(L.parse("start listening")["cmd"], "unmute")


class Why(unittest.TestCase):
    def test_phrases(self):
        for t in ("why did you ignore that", "Nimbus why did you ignore me?", "why didn't you answer",
                  "what did you just ignore", "kyu ignore kiya"):
            self.assertEqual((L.parse(t) or {}).get("cmd"), "why", t)

    def test_unrelated_why(self):
        self.assertIsNone(L.parse("why is the sky blue"))


class ListenOnly(unittest.TestCase):
    def test_on_off(self):
        for t in ("listen to me only", "Nimbus only listen to me", "learn my voice", "sirf meri awaz suno"):
            self.assertTrue(L.parse(t)["on"], t)
        for t in ("listen to everyone", "stop listening to only me"):
            self.assertFalse(L.parse(t)["on"], t)

    def test_plain_listen_to_me_is_not_enrollment(self):
        self.assertIsNone(L.parse("just listen to me"))


if __name__ == "__main__":
    unittest.main()


class ShoppingCommands(unittest.TestCase):
    """Live 2026-12-20: 'order milk from Blinkit' was dropped 4 times (lex.cmd 0.25: 'order' was a weak verb and Blinkit
    unknown), while 'open milk from Blinkit' went through."""

    def test_shopping_commands_score_as_commands(self):
        from voice.listening import lexical as L
        for t in ("order milk from Blinkit", "buy bread on zepto", "order food from swiggy"):
            self.assertGreaterEqual(L.analyze(t)["lex.cmd"], 0.8, t)

    def test_talk_about_shopping_is_not_a_command(self):
        from voice.listening import lexical as L
        for t in ("I ordered it yesterday", "we should order pizza tonight", "did you buy it"):
            self.assertLess(L.analyze(t)["lex.cmd"], 0.3, t)
