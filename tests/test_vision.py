"""The screenshot pipeline: encoding, frame reuse, the focus mask, and the model-sized picture."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import base64
import io
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from tests import tmp_profile
tmp_profile.install()   # usage.jsonl must not land in the real profile
import desktop
import vision


def ppm(w, h, seed=0, fill=None):
    arr = (np.full((h, w, 3), fill, np.uint8) if fill is not None
           else np.random.default_rng(seed).integers(0, 255, (h, w, 3), dtype=np.uint8))
    return b"P6\n%d %d\n255\n" % (w, h) + arr.tobytes(), arr


def fake_screen(w=1920, h=1080, scale=1.0, edge=None):
    mon = [{"name": "DP-1", "x": 0, "y": 0, "width": int(w * scale), "height": int(h * scale), "scale": scale, "focused": True}]
    with patch.object(desktop, "hypr", return_value=mon):
        return desktop.Screen(edge)


class Encoding(unittest.TestCase):
    def test_ppm_image_matches_pillow(self):
        raw, arr = ppm(64, 32)
        im = vision.ppm_image(raw)
        self.assertEqual(im.size, (64, 32))
        self.assertTrue((np.asarray(im) == arr).all())

    def test_ppm_image_truncated_falls_back(self):
        raw, _ = ppm(8, 8)
        with self.assertRaises(Exception):
            vision.ppm_image(raw[:-50])  # a cut-off capture must not become a half-black picture silently

    def test_resize_parallel_matches_single_call(self):
        im = Image.fromarray(ppm(900, 500, 3)[1])
        a = np.asarray(im.resize((500, 300), Image.BILINEAR), int)
        for parts in (2, 4):
            b = np.asarray(vision.resize_parallel(im, (500, 300), parts), int)
            self.assertLessEqual(np.abs(a - b).max(), 1)

    def test_resize_same_size_is_untouched(self):
        im = Image.new("RGB", (100, 100))
        self.assertIs(vision.resize_parallel(im, (100, 100)), im)

    def test_jpeg_is_smaller_than_old_setting_and_reads_back(self):
        # a screen-like picture: flat areas, edges, some noise
        arr = np.full((400, 600, 3), 245, np.uint8)
        arr[50:350:12, 40:560] = 20
        arr += np.random.default_rng(1).integers(0, 6, arr.shape, dtype=np.uint8)
        im = Image.fromarray(arr)
        new = vision.encode_jpeg(im)
        old = io.BytesIO()
        im.save(old, "JPEG", quality=82)
        self.assertLess(len(new), len(old.getvalue()))
        back = np.asarray(Image.open(io.BytesIO(new)).convert("RGB"), float)
        mse = ((back - arr) ** 2).mean()
        self.assertGreater(10 * np.log10(255 ** 2 / mse), 30)

    def test_signature(self):
        a, _ = ppm(50, 50, 1)
        b, _ = ppm(50, 50, 2)
        self.assertEqual(vision.signature(a, (1,)), vision.signature(a, (1,)))
        self.assertNotEqual(vision.signature(a, (1,)), vision.signature(b, (1,)))
        self.assertNotEqual(vision.signature(a, (1,)), vision.signature(a, (2,)))  # a different mask is a different picture


class Decisions(unittest.TestCase):
    def test_focus_only(self):
        for t in ("summarize this page", "Nimbus, explain this email", "read this document", "what does this error say",
                  "translate this article", "proofread this message"):
            self.assertTrue(vision.focus_only(t), t)
        for t in ("summarize this page and send it to Sam", "open this page in another tab", "click the red button",
                  "summarize what's on my screen", "read this then paste it in discord", "play some music"):
            self.assertFalse(vision.focus_only(t), t)

    def test_clipboard_task(self):
        self.assertTrue(vision.clipboard_task("translate what I copied to Spanish"))
        self.assertTrue(vision.clipboard_task("summarize my clipboard"))
        self.assertFalse(vision.clipboard_task("translate this page"))

    def test_edge_for(self):
        self.assertEqual(vision.edge_for({}, None, 1568), 1568)
        self.assertEqual(vision.edge_for({"vision": {"image_edge": 1120}}, None, 1568), 1120)
        self.assertEqual(vision.edge_for({"vision": {"image_edge": 1120}}, {"image_edge": 896}, 1568), 896)
        for bad in (10, 99999, "x", None):
            self.assertEqual(vision.edge_for({"vision": {"image_edge": bad}}, None, 1568), 1568)

    def test_pad_box(self):
        self.assertEqual(vision.pad_box((0, 0, 100, 100), 120, 120), (0, 0, 112, 112))


class ScreenShot(unittest.TestCase):
    def setUp(self):
        # these cases drive the grim/PPM capture path (signature cache, own-layer masks); Windows captures through win_capture
        p = patch.object(desktop, "WIN", False)
        p.start()
        self.addCleanup(p.stop)

    def grab(self, screen, raw):
        return patch.object(desktop.subprocess, "run", return_value=Mock(stdout=raw))

    def test_edge_sets_picture_size(self):
        big, small = fake_screen(edge=1568), fake_screen(edge=1120)
        self.assertEqual((big.iw, big.ih), (1568, 882))
        self.assertEqual(max(small.iw, small.ih), 1120)
        self.assertLess(small.iw * small.ih, big.iw * big.ih * 0.6)
        # coordinates still map back to the screen
        x, y = small.to_layout(small.iw / 2, small.ih / 2)
        self.assertLessEqual(max(abs(x - 960), abs(y - 540)), 2)

    def test_unchanged_screen_is_not_encoded_twice(self):
        s = fake_screen(320, 200)
        raw, _ = ppm(320, 200, 5)
        with self.grab(s, raw), patch.object(desktop, "own_layers", return_value=[]):
            a, st1 = s.shot_ex()
            with patch.object(vision, "encode_jpeg", side_effect=AssertionError("encoded again")):
                b, st2 = s.shot_ex()
        self.assertFalse(st1["same"])
        self.assertTrue(st2["same"])
        self.assertEqual(a, b)
        self.assertEqual(st2["encode_ms"], 0)
        jpg = Image.open(io.BytesIO(base64.b64decode(a)))
        self.assertEqual(jpg.size, (s.iw, s.ih))

    def test_changed_screen_is_new_frame(self):
        s = fake_screen(320, 200)
        with patch.object(desktop, "own_layers", return_value=[]):
            with self.grab(s, ppm(320, 200, 1)[0]):
                a, _ = s.shot_ex()
            with self.grab(s, ppm(320, 200, 2)[0]):
                b, st = s.shot_ex()
        self.assertNotEqual(a, b)
        self.assertFalse(st["same"])

    def test_bar_moving_changes_the_frame(self):
        s = fake_screen(320, 200)
        raw, _ = ppm(320, 200, 5, fill=200)
        with self.grab(s, raw):
            with patch.object(desktop, "own_layers", return_value=[]):
                a, _ = s.shot_ex()
            with patch.object(desktop, "own_layers", return_value=[{"x": 0, "y": 0, "w": 100, "h": 50}]):
                b, st = s.shot_ex()
        self.assertFalse(st["same"])
        self.assertNotEqual(a, b)

    def test_focus_mask_keeps_window_and_shrinks_the_picture(self):
        s = fake_screen(640, 400)
        raw, _ = ppm(640, 400, 9)  # noise: the worst case for JPEG
        with self.grab(s, raw), patch.object(desktop, "own_layers", return_value=[]):
            full, _ = s.shot_ex()
            masked, st = s.shot_ex([[0, 0, 320, 200]])
        self.assertFalse(st["same"])
        self.assertLess(len(masked), len(full) * 0.5)
        im = np.asarray(Image.open(io.BytesIO(base64.b64decode(masked))).convert("RGB"), int)
        self.assertLess(abs(im[-5:, -5:].mean() - 58), 3)  # outside: flat grey
        ref = np.asarray(Image.open(io.BytesIO(base64.b64decode(full))).convert("RGB"), int)
        self.assertLess(np.abs(im[10:100, 10:100] - ref[10:100, 10:100]).mean(), 6)  # inside: the same picture

    def test_stats_report_stages(self):
        s = fake_screen(320, 200)
        with self.grab(s, ppm(320, 200, 4)[0]), patch.object(desktop, "own_layers", return_value=[]):
            _, st = s.shot_ex()
        for k in ("capture_ms", "shrink_ms", "encode_ms", "bytes", "same", "size"):
            self.assertIn(k, st)
        self.assertGreater(st["bytes"], 0)


class Brains(unittest.TestCase):
    def test_api_brain_keeps_screenshot_when_turn_has_none(self):
        import nimbusd
        prov = {"id": "t", "model": "m", "url": "http://x"}
        b = nimbusd.ApiBrain(prov, fake_screen(320, 200))
        self.assertTrue(b.keeps_images)
        self.assertTrue(nimbusd.Brain.keeps_images)
        self.assertFalse(getattr(nimbusd.CliBrain, "keeps_images", False))
        sent = []

        class R:
            def __enter__(s): return iter([b'data: {"choices":[{"delta":{"content":"{\\"done\\": true}"}}]}\n', b"data: [DONE]\n"])
            def __exit__(s, *a): return False

        def fake_open(url, body, *a, **k):
            import json
            sent.append(json.loads(body)["messages"])
            return R()
        shot = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}},
                {"type": "text", "text": "turn 0"}]
        with patch("apihttp.post", fake_open):
            b.ask(shot)
            b.ask([{"type": "text", "text": "{\"screen\": \"unchanged\"}"}])
            b.ask(shot)
        has_img = lambda msgs: sum(1 for m in msgs if isinstance(m["content"], list) for c in m["content"] if c["type"] == "image_url")
        self.assertEqual(has_img(sent[0]), 1)
        self.assertEqual(has_img(sent[1]), 1)  # still there: the unchanged turn had no new picture
        self.assertEqual(has_img(sent[2]), 1)  # replaced by the new one, not piled up

    def test_make_brain_remembers_picture_size(self):
        import nimbusd
        s = fake_screen(320, 200)
        b = nimbusd.make_brain({"providers": [{"id": "t", "model": "m", "url": "http://x"}]}, "t", s)
        self.assertEqual(b.img_size, (s.iw, s.ih))

    def test_screen_for_uses_provider_edge(self):
        import nimbusd
        cfg = {"providers": [{"id": "local", "model": "m", "url": "http://x", "image_edge": 1000}]}
        mon = [{"name": "DP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0, "focused": True}]
        with patch.object(desktop, "hypr", return_value=mon):
            self.assertEqual(max(nimbusd.screen_for(cfg, "local").iw, nimbusd.screen_for(cfg, "local").ih), 1000)
            self.assertEqual(nimbusd.screen_for(cfg, "claude-sonnet-5-5").iw, 1568)


if __name__ == "__main__":
    unittest.main()
