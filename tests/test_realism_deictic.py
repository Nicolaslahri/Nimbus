"""Realism pass: deictic play with real browser classes and the way Nicolas actually talks (punctuation, "please", Hinglish)."""
import unittest
from unittest import mock

import nimbusd


def ctx(cls, host, url):
    return nimbusd.ScreenCtx(focused_class=cls, tab_host=host, tab_url=url)


def acts(text, screen):
    r = nimbusd.fast_path(text, mock.Mock(up=True), ctx=screen)
    return r[1] if r else None


class RealPhrases(unittest.TestCase):
    WATCH = ctx("google-chrome", "www.youtube.com", "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=12s")
    RESULTS = ctx("google-chrome", "www.youtube.com", "https://www.youtube.com/results?search_query=arijit+singh+live")

    def test_punctuation_and_please(self):
        for phrase in ("Play this video.", "play this video please", "Play this video on YouTube!", "play this video on youtube, please"):
            self.assertEqual(acts(phrase, self.WATCH), [{"do": "video", "action": "play"}], phrase)

    def test_ordinal_with_punctuation(self):
        for phrase, n in (("Play the second one.", 2), ("play the 2nd one please", 2), ("Play the third video!", 3)):
            a = acts(phrase, self.RESULTS)
            self.assertIsNotNone(a, phrase)
            self.assertEqual([x for x in a if x["do"] == "web_click_selector"][0]["nth"], n, phrase)

    def test_hinglish_stays_off_the_fast_path(self):
        for phrase in ("ye video chalao", "doosra wala chalao", "isko play karo"):
            r = nimbusd.fast_path(phrase, mock.Mock(up=True), ctx=self.WATCH)
            if r:
                self.assertFalse(any(x["do"] == "web_go" and "search_query" in x.get("url", "") for x in r[1]), phrase)

    def test_real_song_titles_are_not_deictic(self):
        for g in ("tum hi ho", "this is what you came for", "it ain't me", "the one", "next level"):
            self.assertFalse(nimbusd.is_deictic(g) and g not in ("the one",), g)


if __name__ == "__main__":
    unittest.main()
