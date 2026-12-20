"""ae/platforms.py: the table, ratios, safe rectangles, and agreement with the Premiere worktree's table when it is reachable."""
import importlib.util
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ae import platforms as P  # noqa: E402

PREMIERE = "/mnt/DriveD/Projects/Nimbus-wt/premiere2/editing/platforms.py"


class Table(unittest.TestCase):
    def test_sizes(self):
        want = {"youtube": (1920, 1080), "shorts": (1080, 1920), "reels": (1080, 1920), "tiktok": (1080, 1920),
                "story": (1080, 1920), "square": (1080, 1080), "portrait45": (1080, 1350)}
        self.assertEqual({k: (v["width"], v["height"]) for k, v in P.PLATFORMS.items()}, want)
        self.assertTrue(all(v["fps"] == "match" for v in P.PLATFORMS.values()))
        self.assertEqual(P.DEFAULT_FPS, 30.0)

    def test_ratio(self):
        self.assertEqual([P.ratio(k) for k in ("youtube", "shorts", "square", "portrait45")], ["16:9", "9:16", "1:1", "4:5"])

    def test_safe_fractions_sane(self):
        for k, v in P.PLATFORMS.items():
            s = v["safe"]
            self.assertEqual(set(s), {"top", "bottom", "left", "right"})
            self.assertLess(s["top"] + s["bottom"], 0.6, k)
            self.assertLess(s["left"] + s["right"], 0.4, k)

    def test_safe_px_and_rect(self):
        self.assertEqual(P.safe_zone_px("reels"), {"top": 269, "bottom": 480, "left": 65, "right": 130})
        self.assertEqual(P.safe_rect("reels"), {"x": 65, "y": 269, "w": 885, "h": 1171})
        self.assertEqual(P.safe_rect("youtube"), {"x": 96, "y": 54, "w": 1728, "h": 972})
        # the same fractions on another frame size
        self.assertEqual(P.safe_rect("square", 540, 540), {"x": 27, "y": 32, "w": 486, "h": 454})
        self.assertEqual(P.safe_rect({"top": 0.1, "bottom": 0.1, "left": 0.1, "right": 0.1}, 1000, 500), {"x": 100, "y": 50, "w": 800, "h": 400})

    def test_union_is_widest(self):
        u = P.safe_fractions(P.VERTICAL)
        self.assertEqual(u, {"top": 0.14, "bottom": 0.25, "left": 0.06, "right": 0.16})
        self.assertEqual(P.safe_fractions("square"), P.PLATFORMS["square"]["safe"])

    def test_canon_and_lists(self):
        self.assertEqual(P.canon("YouTube Shorts"), "shorts")
        self.assertEqual(P.canon("insta reels"), "reels")
        self.assertEqual(P.canon("4:5"), "portrait45")
        self.assertIsNone(P.canon("nonsense"))
        self.assertEqual(P.parse_list("reels and square"), ["reels", "square"])
        self.assertEqual(P.parse_list("all social sizes"), P.ALL_FORMATS)
        self.assertEqual(P.parse_list("vertical, vertical"), ["shorts"])

    def test_from_size_and_nearest(self):
        self.assertEqual(P.from_size(1080, 1920), "shorts")
        self.assertIsNone(P.from_size(1000, 1000))
        self.assertEqual(P.nearest(1280, 720), "youtube")
        self.assertEqual(P.nearest(1000, 1000), "square")
        self.assertEqual(P.nearest(2160, 3840), "shorts")

    @unittest.skipUnless(os.path.exists(PREMIERE), "Premiere worktree not reachable")
    def test_agrees_with_premiere(self):
        spec = importlib.util.spec_from_file_location("premiere_platforms", PREMIERE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(set(P.PLATFORMS), set(mod.PLATFORMS))
        for k, v in P.PLATFORMS.items():
            m = mod.PLATFORMS[k]
            for f in ("label", "width", "height", "fps", "safe"):
                self.assertEqual(v[f], m[f], f"{k}.{f}")
            self.assertEqual(P.ratio(k), mod.ratio(k))


if __name__ == "__main__":
    unittest.main()
