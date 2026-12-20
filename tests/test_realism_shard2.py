"""Real-looking inputs: what speech-to-text actually hands the fast path (capital letters, full stops, a trailing
"please", Hinglish) and what the review pause hears.  No windows, no cursor, no sends."""
import re
import unittest
from unittest import mock

import nimbusd
import review_cancel
import review_pause
from nimbusd import ScreenCtx, fast_path


def ctx(host="", cls="google-chrome"):
    return ScreenCtx(focused_class=cls, tab_host=host, tab_url=f"https://{host}/" if host else "", tab_title="")


def dos(r):
    return [a["do"] for a in r[1]] if r else None


class SttPhrases(unittest.TestCase):
    def setUp(self):
        for name, val in (("spotify_installed", True), ("spotify_running", False)):
            p = mock.patch.object(nimbusd, name, return_value=val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(nimbusd, "hypr_exec")
        p.start()
        self.addCleanup(p.stop)

    def test_trailing_please_keeps_the_fast_path(self):
        for base in ("new tab", "change the wallpaper", "go to workspace 2", "close this tab", "skip"):
            want = dos(fast_path(base, mock.Mock(up=True)))
            self.assertTrue(want, base)
            for suffix in (" please", ", please.", " please."):
                self.assertEqual(dos(fast_path(base + suffix, mock.Mock(up=True))), want, base + suffix)

    def test_please_inside_a_request_is_not_dropped(self):
        got = fast_path("search for please and thank you on youtube", mock.Mock(up=True))
        self.assertIn("please and thank you", got[0])

    def test_grade_with_please(self):
        with mock.patch.object(nimbusd.desktop, "active_window", return_value={"app": "Adobe Premiere Pro"}):
            r = fast_path("Color correct all the clips, please.", mock.Mock(up=False))
        self.assertEqual(r[1][0]["op"], "sequence_grade")

    def test_hinglish_open_is_not_a_youtube_search(self):
        for phrase in ("youtube kholo", "Youtube kholo.", "youtube open karo", "youtube pe lofi chalao",
                       "youtube par arijit singh lagao"):
            for c in (ctx("github.com"), ctx("www.youtube.com"), ctx(cls="kitty")):
                r = fast_path(phrase, mock.Mock(up=True), ctx=c)   # the Hinglish step may open or play it; it is never a search for the Hindi words
                self.assertTrue(r is None or not re.search(r"search_query=[^'\"]*(kholo|chalao|lagao|karo|\+pe\+|\+par\+)", str(r)), (phrase, r))

    def test_english_youtube_search_still_works(self):
        r = fast_path("youtube lofi hip hop radio", mock.Mock(up=True))
        self.assertIn("lofi+hip+hop+radio", r[1][0]["target"])

    def test_capitalised_stt_open_on_the_page_already(self):
        self.assertEqual(fast_path("Open YouTube.", mock.Mock(up=True), ctx=ctx("www.youtube.com"))[1], [])
        r = fast_path("Hey Nimbus, open YouTube", mock.Mock(up=True), ctx=ctx("github.com"))
        self.assertEqual(dos(r), ["web_go"])


class RealParsersInThePause(unittest.TestCase):
    """The pause fed with the real word lists, not stand-ins, and with the punctuation STT puts in."""

    def watch(self):
        return review_cancel.Watchers(parse_cancel=review_pause.parse_cancel, parse_instant=review_pause.parse_instant)

    def test_cancel_phrases(self):
        for s in ("Wait!", "Wait, wait.", "Ruko zara!", "Arre ruko ruko", "Nahi, mat bhejo", "Mat bhejo",
                  "Hold on a second...", "Ek minute ruko", "Don't send it", "Nimbus, wait."):
            self.assertEqual(self.watch().feed_voice(s), "cancel", s)

    def test_send_now_phrases(self):
        for s in ("Haan, bhej do.", "Send it.", "Yes, send it now.", "Bhej do yaar", "Abhi bhej do",
                  "Don't wait, send it"):
            self.assertEqual(self.watch().feed_voice(s), "now", s)

    def test_chatter_is_not_a_signal(self):
        for s in ("What's the weather.", "Stop by the shop", "Rahul ko message karo ki main late hoon"):
            self.assertIsNone(self.watch().feed_voice(s), s)

    def test_real_key_names(self):
        for k, want in (("Escape", "cancel"), ("KP_Enter", "now"), ("Return", "now"), ("ESC", "cancel")):
            w = self.watch()
            w.feed_key(k)
            self.assertEqual(w.poll()[0], want, k)

    def test_request_wording(self):
        for s in ("Send an email to Rahul saying hi, just send it.", "bina pooche bhej do",
                  "Rahul ko email bhej do, jaldi se", "email Rahul no need to ask, just send"):
            self.assertTrue(review_pause.parse_instant(s, "request").instant, s)
        for s in ("don't just send it, show me first", "send mail to rahul but don't send it yet",
                  "Rahul ko message karo ki main late hoon"):
            self.assertFalse(review_pause.parse_instant(s, "request").instant, s)


if __name__ == "__main__":
    unittest.main()
