"""Fast-path requests are read against what is on screen: act in the page in front, never open or launch."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest
from unittest import mock

import nimbusd
from nimbusd import ScreenCtx, fast_path


def bridge(up=True):
    return mock.Mock(up=up)


def ctx(host="", cls="google-chrome", url=None, title=""):
    return ScreenCtx(focused_class=cls, tab_host=host, tab_url=url or (f"https://{host}/" if host else ""), tab_title=title)


def dos(r):
    return [a["do"] for a in r[1]] if r else None


class ScreenAware(unittest.TestCase):
    def setUp(self):
        for name, val in (("spotify_installed", True), ("spotify_running", False)):
            p = mock.patch.object(nimbusd, name, return_value=val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(nimbusd, "hypr_exec")
        self.hypr = p.start()
        self.addCleanup(p.stop)

    def test_open_site_already_on_it_is_a_no_op(self):
        r = fast_path("open youtube", bridge(), ctx=ctx("www.youtube.com"))
        self.assertEqual(r[1], [])

    def test_open_other_site_stays_in_same_tab(self):
        r = fast_path("open youtube", bridge(), ctx=ctx("github.com"))
        self.assertEqual(r[1][0]["do"], "web_go")
        self.assertFalse(r[1][0]["new_tab"])

    def test_open_new_tab_asked(self):
        r = fast_path("open youtube in a new tab", bridge(), ctx=ctx("github.com"))
        self.assertTrue(r[1][0]["new_tab"])

    def test_search_on_github_types_in_its_box(self):
        r = fast_path("search for foo", bridge(), ctx=ctx("github.com"))
        self.assertEqual(dos(r), ["web_type"])
        self.assertEqual(r[1][0]["text"], "foo")
        self.assertTrue(r[1][0]["enter"])

    def test_search_on_amazon(self):
        r = fast_path("search for usb cable", bridge(), ctx=ctx("www.amazon.in"))
        self.assertEqual(dos(r), ["web_type"])
        self.assertIn("twotabsearchtextbox", r[1][0]["selector"])

    def test_search_unknown_site_stays_in_same_tab_on_google(self):
        r = fast_path("search for foo", bridge(), ctx=ctx("example.com"))
        self.assertEqual(r[1][0]["do"], "open")
        self.assertFalse(r[1][0]["new_tab"])

    def test_search_youtube_on_youtube_types(self):
        r = fast_path("search youtube for lofi", bridge(), ctx=ctx("www.youtube.com"))
        self.assertEqual(dos(r), ["web_type"])
        self.assertEqual(r[1][0]["text"], "lofi")
        r = fast_path("search for lofi on youtube", bridge(), ctx=ctx("www.youtube.com"))
        self.assertEqual(dos(r), ["web_type"])

    def test_search_youtube_from_github_goes_to_youtube(self):
        r = fast_path("search youtube for lofi", bridge(), ctx=ctx("github.com"))
        self.assertEqual(dos(r), ["open"])

    def test_play_on_youtube_searches_in_page(self):
        r = fast_path("play blinding lights by the weeknd", bridge(), ctx=ctx("www.youtube.com"))
        self.assertEqual(dos(r), ["quiet", "web_type", "web_click_selector"])
        self.assertNotIn("spotify", dos(r))
        self.hypr.assert_not_called()

    def test_play_lofi_on_youtube_does_not_navigate(self):
        r = fast_path("play lofi", bridge(), ctx=ctx("www.youtube.com", url="https://www.youtube.com/results?search_query=x"))
        self.assertNotIn("web_go", dos(r))

    def test_play_on_youtube_music(self):
        r = fast_path("play numb by linkin park", bridge(), ctx=ctx("music.youtube.com"))
        self.assertEqual(dos(r), ["quiet", "web_type", "web_click_selector"])

    def test_play_from_terminal_uses_spotify_when_open(self):
        with mock.patch.object(nimbusd, "spotify_running", return_value=True):
            r = fast_path("play blinding lights by the weeknd", bridge(), ctx=ctx(cls="kitty"))
        self.assertEqual(dos(r), ["spotify"])
        self.assertFalse(r[1][0]["launch"])

    def test_play_by_does_not_launch_spotify(self):
        r = fast_path("play blinding lights by the weeknd", bridge(), ctx=ctx(cls="kitty"))
        self.assertNotIn("spotify", dos(r))

    def test_play_on_spotify_named_launches_it(self):
        r = fast_path("play x on spotify", bridge(), ctx=ctx(cls="kitty"))
        self.assertEqual(dos(r), ["spotify"])
        self.assertTrue(r[1][0]["launch"])
        r = fast_path("play x on spotify", bridge(), ctx=ctx("www.youtube.com"))
        self.assertEqual(dos(r), ["spotify"])

    def test_spotify_front_window(self):
        r = fast_path("play blinding lights by the weeknd", bridge(), ctx=ctx(cls="Spotify"))
        self.assertEqual(dos(r), ["spotify"])

    def test_no_ctx_keeps_old_behaviour(self):
        r = fast_path("search for foo", bridge())
        self.assertEqual(r[1][0]["do"], "open")


class SpotifyNoLaunch(unittest.TestCase):
    def test_no_launch_raises(self):
        with mock.patch.object(nimbusd, "WIN", False), mock.patch.object(nimbusd, "mpris_players", return_value=[]), \
                mock.patch.object(nimbusd, "spotify_find", return_value=None), \
                mock.patch.object(nimbusd, "hypr_exec") as ex:
            with self.assertRaises(RuntimeError):
                nimbusd.spotify_play("x", launch=False)
            ex.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class ReviewFixes(unittest.TestCase):
    def test_subdomain_is_not_the_same_page(self):
        fp = fast_path("open google", bridge(), ctx=ctx("mail.google.com"))
        self.assertTrue(fp and fp[1])

    def test_bare_find_is_not_an_in_page_search(self):
        fp = fast_path("find out why this fails", bridge(), ctx=ctx("github.com"))
        self.assertFalse(fp and any(a.get("do") == "web_type" for a in fp[1]))
