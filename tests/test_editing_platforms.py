"""Platform table: sizes, ratios, aliases, safe zones. Pure data."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from editing import platforms as pf  # noqa: E402


class Table(unittest.TestCase):
    def test_contract_keys_and_fields(self):
        for key in ("youtube", "shorts", "reels", "tiktok", "story", "square", "portrait45"):
            p = pf.PLATFORMS[key]
            for field in ("label", "width", "height", "fps", "max_seconds", "lufs", "safe", "preset_hints"):
                self.assertIn(field, p, f"{key}.{field}")
            self.assertEqual(p["fps"], "match")
            self.assertEqual(p["lufs"], -14.0)
            self.assertEqual(set(p["safe"]), {"top", "bottom", "left", "right"})
            self.assertTrue(all(0 <= v < 0.5 for v in p["safe"].values()))

    def test_sizes(self):
        sizes = {k: (v["width"], v["height"]) for k, v in pf.PLATFORMS.items()}
        self.assertEqual(sizes["youtube"], (1920, 1080))
        for k in ("shorts", "reels", "tiktok", "story"):
            self.assertEqual(sizes[k], (1080, 1920))
        self.assertEqual(sizes["square"], (1080, 1080))
        self.assertEqual(sizes["portrait45"], (1080, 1350))

    def test_ratio(self):
        self.assertEqual(pf.ratio("shorts"), "9:16")
        self.assertEqual(pf.ratio("youtube"), "16:9")
        self.assertEqual(pf.ratio("square"), "1:1")
        self.assertEqual(pf.ratio("portrait45"), "4:5")
        self.assertEqual(pf.ratio_label("shorts"), "9x16")

    def test_shape_matches(self):
        self.assertTrue(pf.shape_matches(3840, 2160, "youtube"))
        self.assertTrue(pf.shape_matches(1080, 1920, "reels"))
        self.assertFalse(pf.shape_matches(1920, 1080, "shorts"))
        self.assertFalse(pf.shape_matches(0, 0, "youtube"))

    def test_safe_zone_px(self):
        z = pf.safe_zone_px("shorts")
        self.assertEqual(z["bottom"], round(0.22 * 1920))
        self.assertGreater(z["bottom"], z["top"])        # captions and buttons sit low

    def test_shorts_limit_is_conservative(self):
        self.assertLessEqual(pf.PLATFORMS["shorts"]["max_seconds"], 180)


class Words(unittest.TestCase):
    def test_canon(self):
        c = pf.canon
        self.assertEqual(c("YouTube Shorts"), "shorts")
        self.assertEqual(c("insta reels"), "reels")
        self.assertEqual(c("TikTok"), "tiktok")
        self.assertEqual(c("4:5"), "portrait45")
        self.assertEqual(c("1:1"), "square")
        self.assertEqual(c("16:9"), "youtube")
        self.assertEqual(c("9:16"), "shorts")
        self.assertEqual(c("story"), "story")
        self.assertIsNone(c("bananas"))

    def test_parse_list(self):
        p = pf.parse_list
        self.assertEqual(p("youtube, reels and shorts"), ["youtube", "reels", "shorts"])
        self.assertEqual(p("16:9, 9:16, 1:1 and 4:5"), ["youtube", "shorts", "square", "portrait45"])
        self.assertEqual(p("youtube and also an audio only version"), ["youtube", "audio"])
        self.assertEqual(p("youtube shorts and youtube"), ["shorts", "youtube"])
        self.assertEqual(p("shorts shorts"), ["shorts"])
        self.assertEqual(p("all formats"), pf.ALL_FORMATS)
        self.assertEqual(p(""), [])
        self.assertEqual(p("tik tok and instagram story"), ["tiktok", "story"])

    def test_all_formats_are_distinct_sizes(self):
        sizes = {(pf.PLATFORMS[k]["width"], pf.PLATFORMS[k]["height"]) for k in pf.ALL_FORMATS}
        self.assertEqual(len(sizes), len(pf.ALL_FORMATS))


if __name__ == "__main__":
    unittest.main()
