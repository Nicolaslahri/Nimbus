import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest
from unittest import mock

import nimbusd

def _ctx(host, url):
    return nimbusd.ScreenCtx(focused_class="google-chrome", tab_host=host, tab_url=url)


WATCH = _ctx("www.youtube.com", "https://www.youtube.com/watch?v=abc")
RESULTS = _ctx("www.youtube.com", "https://www.youtube.com/results?search_query=lofi")
REDDIT = _ctx("www.reddit.com", "https://www.reddit.com/r/all")


def fp(text, screen):
    return nimbusd.fast_path(text, mock.Mock(up=True), ctx=screen)


def acts(text, screen):
    r = fp(text, screen)
    return r[1] if r else None


class DeicticPlay(unittest.TestCase):
    def test_this_video_on_watch_page_plays_in_place(self):
        a = acts("play this video on youtube", WATCH)
        self.assertEqual(a, [{"do": "video", "action": "play"}])
        self.assertFalse(any(x["do"] in ("web_go", "open") for x in a))

    def test_ordinal_on_results_clicks_nth(self):
        for phrase, n in (("play the second one", 2), ("play second video", 2), ("play number 3", 3),
                          ("play the 4th one on youtube", 4), ("play second one on youtube", 2)):
            a = acts(phrase, RESULTS)
            click = [x for x in a if x["do"] == "web_click_selector"]
            self.assertEqual(click[0]["nth"], n, phrase)
            self.assertFalse(any(x["do"] == "web_go" for x in a), phrase)

    def test_deictic_off_youtube_goes_to_model(self):
        for phrase in ("play that", "play this one", "play it on youtube", "google this", "play second one"):
            self.assertIsNone(fp(phrase, REDDIT), phrase)

    def test_find_this_on_youtube_is_not_a_search(self):
        self.assertIsNone(fp("find this on youtube and play it", REDDIT))

    def test_next_on_watch_page(self):
        self.assertEqual(acts("play next video", WATCH), [{"do": "video", "action": "next"}])

    def test_named_thing_still_searches_in_same_tab(self):
        a = acts("play lofi", REDDIT)
        go = [x for x in a if x["do"] == "web_go"][0]
        self.assertFalse(go["new_tab"])
        self.assertIn("search_query=lofi", go["url"])

    def test_helpers(self):
        for g in ("this", "that video", "the second one", "number 3", "3rd one", "next", "it", "again"):
            self.assertTrue(nimbusd.is_deictic(g), g)
        for g in ("lofi", "the beatles", "second hand news", "this is america"):
            self.assertFalse(nimbusd.is_deictic(g), g)


if __name__ == "__main__":
    unittest.main()

