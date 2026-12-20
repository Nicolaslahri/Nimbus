import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nimbusd  # noqa: E402


class YouTubeSelectors(unittest.TestCase):
    def test_new_lockup_cards_are_matched(self):
        self.assertIn("yt-lockup-view-model", nimbusd.YT_RESULT_LINKS)
        self.assertIn("ytd-video-renderer", nimbusd.YT_RESULT_LINKS)

    def test_first_video_click_uses_both_layouts(self):
        a = nimbusd.yt_first("lofi beats")
        self.assertIn("yt-lockup-view-model", a["selector"])
        self.assertIn("ytd-video-renderer", a["selector"])


if __name__ == "__main__":
    unittest.main()
