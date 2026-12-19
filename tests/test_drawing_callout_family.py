"""Callout family QML (Callout, Label, Badge, DrawText, Spotlight, BlurPatch, HoverLabel) + drawing/blur_capture.py."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import PySide6  # noqa: F401
    from PIL import Image, ImageChops
    HAVE = True
except ImportError:
    HAVE = False

from drawing import blur_capture, tokens  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nimbus-callout-test-"))
MON = {"x": 0, "y": 0, "w": 800, "h": 500, "dpr": 1}
N = [0]


def run(type_, spec, mon=None, target=None, props=("hits",), **kw):
    N[0] += 1
    job = {"type": type_, "spec": spec, "mon": mon or MON, "w": (mon or MON)["w"], "h": (mon or MON)["h"],
           "props": list(props), "png": str(TMP / f"{N[0]}.png"), "tgt": target, **kw}
    if not job["tgt"]:
        job.pop("tgt")
    r = subprocess.run([sys.executable, str(ROOT / "tests" / "qml_callout" / "run.py"), json.dumps(job)],
                       env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stdout[-600:] + r.stderr[-600:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert "error" not in out, out
    out["_img"] = Image.open(job["png"]).convert("RGB")
    return out


def inside(rect, mon=MON, tol=0.5):
    x, y, w, h = rect
    return x >= mon["x"] - tol and y >= mon["y"] - tol and x + w <= mon["x"] + mon["w"] + tol and y + h <= mon["y"] + mon["h"] + tol


def hit(rects, px, py):
    return any(x <= px <= x + w and y <= py <= y + h for x, y, w, h in rects)


def diff(a, b, box, thr=30):
    return ImageChops.difference(a.crop(box), b.crop(box)).convert("L").point(lambda v: 255 if v > thr else 0).histogram()[255]


@unittest.skipUnless(HAVE, "PySide6 / Pillow not installed")
class CalloutFamily(unittest.TestCase):
    def test_callout_picks_right_side_when_there_is_room(self):
        r = run("Callout", {"text": "Click Save", "target": [200, 200, 150, 50]}, props=("hits", "side", "textContrast", "box"))
        self.assertEqual(r["side"], "right")
        self.assertGreaterEqual(r["textContrast"], 4.5)

    def test_callout_avoids_screen_edge_and_target(self):
        t = [660, 200, 120, 50]     # flush to the right edge: the card cannot go right
        r = run("Callout", {"text": "Click Save to keep your work safe", "target": t}, props=("hits", "side", "box"))
        self.assertNotEqual(r["side"], "right")
        x, y, w, h = r["box"]
        self.assertTrue(inside(r["box"]))
        self.assertFalse(x < t[0] + t[2] and x + w > t[0] and y < t[1] + t[3] and y + h > t[1], "card covers the target")

    def test_callout_avoids_other_rects(self):
        t = [200, 200, 150, 50]
        free = run("Callout", {"text": "Hello there", "target": t}, props=("box", "side"))
        blocked = run("Callout", {"text": "Hello there", "target": t, "avoid": [[370, 150, 300, 150]]}, props=("box", "side"))
        self.assertEqual(free["side"], "right")
        self.assertNotEqual(blocked["side"], "right")

    def test_callout_hits_are_card_and_leader_only(self):
        r = run("Callout", {"text": "Click Save", "target": [200, 200, 150, 50]}, props=("hits", "box"))
        self.assertLessEqual(len(r["hits"]), 12)
        self.assertTrue(all(inside(h) for h in r["hits"]))
        self.assertTrue(hit(r["hits"], r["box"][0] + 5, r["box"][1] + 5))
        self.assertFalse(hit(r["hits"], 0, 0))
        self.assertFalse(hit(r["hits"], 400, 450))   # empty screen reaches the app below

    def test_callout_renders_ink_text_on_glass(self):
        r = run("Callout", {"text": "Click Save", "target": [200, 200, 150, 50]}, props=("box",), target=[200, 200, 150, 50])
        x, y, w, h = [int(v) for v in r["box"]]
        px = r["_img"].getpixel((x + 6, y + h // 2))
        self.assertLess(sum(px), 200)               # dark glass, not a white page

    def test_dpr2_hits_are_absolute_layout_points(self):
        mon = {"x": 1920, "y": 0, "w": 3840, "h": 2160, "dpr": 2}     # physical px space, window is 1920x1080 points
        r = run("Callout", {"text": "Click Save", "target": [2320, 400, 300, 100]}, mon=mon, props=("hits", "box"))
        self.assertTrue(all(inside(h, mon) for h in r["hits"]))
        self.assertTrue(r["box"][0] > 2320)          # card is right of the target, in the same absolute space

    def test_label_and_badge_text_reads_on_every_token_colour(self):
        for name in ("cyan", "violet", "amber", "danger", "ink", "dim"):
            for typ, spec in (("Label", {"text": "Save", "target": [200, 200, 150, 50], "color": name}),
                              ("Badge", {"num": 2, "target": [200, 200, 150, 50], "color": name})):
                with self.subTest(typ=typ, color=name):
                    r = run(typ, spec, props=("textContrast",))
                    self.assertGreaterEqual(r["textContrast"], 4.5)

    def test_label_has_pill_and_leader_hits(self):
        r = run("Label", {"text": "Save", "target": [200, 200, 150, 50]}, props=("hits", "box"))
        self.assertTrue(all(inside(h) for h in r["hits"]))
        self.assertGreaterEqual(len(r["hits"]), 1)
        self.assertFalse(hit(r["hits"], 5, 5))

    def test_badge_stays_on_screen_in_a_corner(self):
        r = run("Badge", {"num": 1, "target": [0, 0, 100, 40]}, props=("hits", "box"))
        self.assertTrue(inside(r["box"]))
        self.assertTrue(inside(r["hits"][0]))
        self.assertEqual(len(r["hits"]), 1)

    def test_badge_draws_its_number(self):
        bg = run("Badge", {"num": 7, "target": [200, 200, 150, 50]}, props=("box",))
        x, y, w, h = [int(v) for v in bg["box"]]
        center = bg["_img"].crop((x + 2, y + 2, x + w - 2, y + h - 2))
        self.assertGreater(len(set(center.getdata())), 6)    # disc fill + digit + antialiasing

    def test_drawtext_shrinks_instead_of_overflowing(self):
        text = "This is a very long headline that must never run off the edge of the screen " * 3
        r = run("DrawText", {"text": text, "size": 90, "font": "ui"}, props=("hits", "box", "shrunk", "fitPx"))
        self.assertTrue(r["shrunk"])
        self.assertLess(r["fitPx"], 90)
        self.assertTrue(inside(r["box"]))
        short = run("DrawText", {"text": "Hi", "size": 40}, props=("shrunk",))
        self.assertFalse(short["shrunk"])

    def test_drawtext_fonts_and_pill_contrast(self):
        for font in ("ui", "mono", "serif", "hand"):
            with self.subTest(font=font):
                r = run("DrawText", {"text": "Almost done", "size": 40, "font": font, "box": True, "color": "danger"},
                        props=("box", "textContrast"))
                self.assertGreaterEqual(r["textContrast"], 4.5)
                self.assertTrue(inside(r["box"]))
        out = run("DrawText", {"text": "Headline", "size": 40, "color": "violet"}, props=("textContrast", "hits"))
        self.assertGreater(len(out["hits"]), 0)

    def test_spotlight_has_no_hit_region_and_dims_outside_only(self):
        t = [200, 200, 150, 50]
        r = run("Spotlight", {"target": t}, props=("hits", "box"), target=t)
        self.assertEqual(r["hits"], [])
        bare = run("Callout", {"text": "", "target": [0, 0, 0, 0]}, props=("hits",), target=t)["_img"]
        im = r["_img"]
        self.assertGreater(diff(bare, im, (500, 300, 760, 460)), 1000)       # dimmed
        self.assertLess(diff(bare, im, (212, 212, 338, 238)), 50)            # hole is clear
        px = im.getpixel((600, 400))                                          # 60% scrim: page still readable, not black
        self.assertGreater(sum(px), 150)

    def test_spotlight_pad_follows_target_and_never_covers_it(self):
        r = run("Spotlight", {"target": [100, 100, 40, 40], "pad": 20}, props=("box",))
        self.assertEqual([round(v) for v in r["box"]], [80, 80, 80, 80])

    def test_blurpatch_shows_the_pixelated_capture(self):
        old = blur_capture.CACHE
        blur_capture.CACHE = TMP / "blur"
        try:
            frame = Image.new("RGB", (800, 500), "white")
            for i in range(40):                       # black "text" strokes
                for j in range(6):
                    frame.putpixel((212 + i * 5, 216 + j * 2), (0, 0, 0))
            url = blur_capture.capture(frame, (200, 200, 260, 40), (0, 0), 1.0, "t", ttl=None)
            r = run("BlurPatch", {"target": [200, 200, 260, 40], "src": url}, props=("hits", "imageReady"))
            self.assertTrue(r["imageReady"])
            self.assertEqual(len(r["hits"]), 1)
            raw = frame.copy()
            self.assertGreater(diff(raw, r["_img"], (200, 200, 460, 240), 20), 100)   # not the original pixels
        finally:
            blur_capture.CACHE = old

    def test_blurpatch_without_image_is_opaque(self):
        r = run("BlurPatch", {"target": [200, 200, 260, 40]}, props=("hits", "imageReady"))
        self.assertFalse(r["imageReady"])
        px = r["_img"].getpixel((300, 220))
        self.assertLess(sum(px), 200)              # opaque dark card: the page behind cannot show

    def test_hover_label_waits_250ms_and_only_inside_region(self):
        spec = {"text": "Save your document", "region": [200, 200, 150, 50]}
        inside_ = run("HoverLabel", spec, props=("shown", "hovering", "hits"), hover=[250, 225], wait_ms=900)
        self.assertTrue(inside_["hovering"] and inside_["shown"])
        self.assertEqual(inside_["hits"], [[200, 200, 150, 50]])
        outside = run("HoverLabel", spec, props=("shown", "hovering"), hover=[600, 400], wait_ms=900)
        self.assertFalse(outside["hovering"] or outside["shown"])
        early = run("HoverLabel", spec, props=("shown", "hovering"), hover=[250, 225], wait_ms=300)   # move at 200ms, read at 300
        self.assertTrue(early["hovering"])
        self.assertFalse(early["shown"])

    def test_hover_label_stays_on_screen_near_the_top(self):
        r = run("HoverLabel", {"text": "Menu", "region": [10, 5, 60, 30]}, props=("box",), hover=[30, 20], wait_ms=700)
        self.assertTrue(inside(r["box"]))

    def test_reduced_motion_has_no_delay(self):
        r = run("Callout", {"text": "Now", "target": [200, 200, 150, 50]}, props=("box",), extra="reduced: true", wait_ms=60,
                target=[200, 200, 150, 50])
        x, y, w, h = [int(v) for v in r["box"]]
        self.assertLess(sum(r["_img"].getpixel((x + 6, y + h // 2))), 200)


class BlurCapture(unittest.TestCase):
    def setUp(self):
        self.old = blur_capture.CACHE
        blur_capture.CACHE = Path(tempfile.mkdtemp(prefix="nimbus-blur-test-")) / "nimbus-blur"
        if not HAVE:
            self.skipTest("Pillow not installed")
        self.frame = Image.new("RGB", (400, 300), "white")
        for x in range(60, 200, 3):                      # high-frequency "text"
            for y in range(50, 70):
                if (x // 3 + y) % 2:
                    self.frame.putpixel((x, y), (0, 0, 0))

    def tearDown(self):
        blur_capture.CACHE = self.old

    def test_pixelate_is_a_real_mosaic(self):
        img = blur_capture.pixelate(self.frame, (48, 40, 144, 36), block=12)
        self.assertEqual(img.size, (144, 36))
        for bx in range(0, 144, 12):                      # every block is one flat colour
            blk = img.crop((bx, 0, bx + 12, 12))
            self.assertEqual(len(set(blk.getdata())), 1)
        self.assertLess(max(img.getchannel(0).getdata()) - min(img.getchannel(0).getdata()), 255)  # text contrast flattened
        orig = self.frame.crop((48, 40, 192, 76))
        self.assertGreater(ImageChops.difference(orig, img).convert("L").getbbox() is not None, 0)

    def test_pixelate_clamps_and_rejects_outside(self):
        self.assertEqual(blur_capture.pixelate(self.frame, (-20, -20, 60, 60)).size, (40, 40))
        with self.assertRaises(ValueError):
            blur_capture.pixelate(self.frame, (500, 500, 20, 20))

    def test_capture_scales_by_dpr_and_origin(self):
        big = Image.new("RGB", (800, 600), "white")
        url = blur_capture.capture(big, (10, 10, 100, 50), (0, 0), 2.0, "x", ttl=None)
        p = blur_capture._path_of(url)
        with Image.open(p) as im:
            self.assertEqual(im.size, (200, 100))
        blur_capture.release(url)

    def test_file_is_private_and_released(self):
        url = blur_capture.capture(self.frame, (50, 40, 160, 40), (0, 0), 1.0, "priv", ttl=None)
        p = blur_capture._path_of(url)
        self.assertTrue(p.exists())
        if os.name != "nt":                       # POSIX modes do not exist on Windows (the cache sits in the user's own temp dir)
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            self.assertEqual(blur_capture.CACHE.stat().st_mode & 0o777, 0o700)
        self.assertTrue(blur_capture.release(url))
        self.assertFalse(p.exists())
        self.assertFalse(blur_capture.release(url))

    def test_deleted_after_expiry(self):
        url = blur_capture.capture(self.frame, (50, 40, 160, 40), (0, 0), 1.0, "ttl", ttl=0.15)
        p = blur_capture._path_of(url)
        self.assertTrue(p.exists())
        for _ in range(40):
            if not p.exists():
                break
            time.sleep(0.05)
        self.assertFalse(p.exists())

    def test_sweep_removes_expired_and_stale_only(self):
        a = blur_capture.capture(self.frame, (50, 40, 160, 40), (0, 0), 1.0, "a", ttl=None)
        b = blur_capture.capture(self.frame, (50, 40, 160, 40), (0, 0), 1.0, "b", ttl=None)
        pa, pb = blur_capture._path_of(a), blur_capture._path_of(b)
        old = time.time() - 5000
        os.utime(pa, (old, old))
        self.assertEqual(blur_capture.sweep(600), 1)
        self.assertFalse(pa.exists())
        self.assertTrue(pb.exists())
        blur_capture.release(b)

    def test_release_never_touches_foreign_files(self):
        other = Path(tempfile.mkdtemp()) / "keep.png"
        other.write_bytes(b"x")
        self.assertFalse(blur_capture.release(other.as_uri()))
        self.assertFalse(blur_capture.release("https://example.com/x.png"))
        self.assertTrue(other.exists())

    def test_name_cannot_escape_the_cache(self):
        url = blur_capture.capture(self.frame, (50, 40, 160, 40), (0, 0), 1.0, "../../evil", ttl=None)
        self.assertEqual(blur_capture._path_of(url).parent, blur_capture.CACHE)
        blur_capture.release(url)


class Contrast(unittest.TestCase):
    def test_tokens_used_by_the_family_pass_contrast(self):
        glass = tokens.over(tokens.TOKENS["glass"], "#000000")
        self.assertGreaterEqual(tokens.contrast(tokens.TOKENS["ink"], glass), 4.5)


if __name__ == "__main__":
    unittest.main()
