import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import subprocess
import unittest
from unittest import mock

import numpy as np
from PIL import Image

import colorpick as palette
import quick


class ColourMaths(unittest.TestCase):
    def test_hex_roundtrip_and_short_form(self):
        self.assertEqual(palette.rgb_of("#f80"), (255, 136, 0))
        self.assertEqual(palette.hex_of((255, 136, 0)), "#ff8800")
        with self.assertRaises(ValueError):
            palette.rgb_of("#12345")

    def test_hsl_known_values(self):
        self.assertEqual(palette.rgb_to_hsl((255, 0, 0)), (0.0, 100.0, 50.0))
        h, s, l = palette.rgb_to_hsl((0, 128, 128))
        self.assertAlmostEqual(h, 180, 0)
        self.assertEqual(palette.rgb_to_hsl((128, 128, 128))[1], 0.0)
        self.assertEqual(palette.hsl_to_rgb(120, 100, 50), (0, 255, 0))

    def test_hsl_roundtrip(self):
        for rgb in [(12, 200, 90), (250, 3, 77), (90, 90, 200), (255, 255, 255)]:
            self.assertEqual(palette.hsl_to_rgb(*palette.rgb_to_hsl(rgb)), rgb)

    def test_oklch_reference_values(self):
        L, c, h = palette.rgb_to_oklch((255, 255, 255))
        self.assertAlmostEqual(L, 1.0, 3)
        self.assertLess(c, 0.001)
        L, c, h = palette.rgb_to_oklch((255, 0, 0))  # CSS Color 4: oklch(62.8% 0.2577 29.23)
        self.assertAlmostEqual(L, 0.628, 3)
        self.assertAlmostEqual(c, 0.2577, 3)
        self.assertAlmostEqual(h, 29.23, 1)
        self.assertAlmostEqual(palette.rgb_to_oklch((0, 0, 0))[0], 0.0, 3)

    def test_oklab_roundtrip(self):
        for rgb in [(10, 20, 30), (200, 100, 50), (255, 0, 255)]:
            back = palette.oklab_to_rgb(palette.rgb_to_oklab(np.array(rgb, float)))
            self.assertTrue(np.allclose(back, rgb, atol=0.01))

    def test_describe_formats(self):
        d = palette.describe((255, 0, 0))
        self.assertEqual((d["hex"], d["rgb"], d["hsl"]), ("#ff0000", "rgb(255, 0, 0)", "hsl(0, 100%, 50%)"))
        self.assertTrue(d["oklch"].startswith("oklch(63% 0.258 29"))
        self.assertEqual(d["name"], "red")

    def test_parse_color_variants(self):
        self.assertEqual(palette.parse_color("#FF8800"), (255, 136, 0))
        self.assertEqual(palette.parse_color("ff8800"), (255, 136, 0))
        self.assertEqual(palette.parse_color("rgb(1, 2, 3)"), (1, 2, 3))
        self.assertEqual(palette.parse_color("hsl(120, 100%, 50%)"), (0, 255, 0))
        self.assertEqual(palette.parse_color("White"), (255, 255, 255))
        with self.assertRaises(ValueError):
            palette.parse_color("rgb(300, 0, 0)")
        with self.assertRaises(ValueError):
            palette.parse_color("notacolour")


class Contrast(unittest.TestCase):
    def test_wcag_extremes(self):
        self.assertAlmostEqual(palette.wcag_ratio((0, 0, 0), (255, 255, 255)), 21.0, 6)
        self.assertAlmostEqual(palette.wcag_ratio((255, 255, 255), (255, 255, 255)), 1.0, 6)

    def test_wcag_known_grey(self):
        # #777 on white is the classic "just fails AA" pair: 4.48:1. #767676 is the lightest grey that passes.
        self.assertAlmostEqual(palette.wcag_ratio((0x77,) * 3, (255,) * 3), 4.48, 2)
        self.assertGreaterEqual(palette.wcag_ratio((0x76,) * 3, (255,) * 3), 4.5)

    def test_wcag_is_symmetric_and_levels_use_unrounded_ratio(self):
        a, b = (10, 90, 200), (240, 240, 100)
        self.assertEqual(palette.wcag_ratio(a, b), palette.wcag_ratio(b, a))
        lv = palette.wcag_levels(4.499)
        self.assertFalse(lv["aa_normal"])
        self.assertTrue(lv["aa_large"] and lv["aaa_large"] is False and lv["ui"])
        self.assertTrue(palette.wcag_levels(7.0)["aaa_normal"])

    def test_apca_reference_values(self):
        self.assertAlmostEqual(palette.apca((0, 0, 0), (255, 255, 255)), 106.0, 0)    # published: 106.04
        self.assertAlmostEqual(palette.apca((255, 255, 255), (0, 0, 0)), -107.9, 0)   # published: -107.88
        self.assertEqual(palette.apca((120, 120, 120), (120, 120, 120)), 0.0)
        self.assertEqual(palette.apca((250, 250, 250), (255, 255, 255)), 0.0)  # below the clip: unreadable

    def test_apca_polarity(self):
        self.assertGreater(palette.apca((20, 20, 20), (240, 240, 240)), 0)
        self.assertLess(palette.apca((240, 240, 240), (20, 20, 20)), 0)

    def test_report_shape(self):
        r = palette.contrast_report((0x77,) * 3, (255,) * 3)
        self.assertEqual((r["fg"], r["bg"], r["ratio"]), ("#777777", "#ffffff", 4.48))
        self.assertFalse(r["wcag"]["aa_normal"])
        self.assertTrue(r["wcag"]["aa_large"])
        self.assertIn("apca_note", r)


class ColourBlind(unittest.TestCase):
    def test_neutrals_are_unchanged(self):
        for kind in ("protanopia", "deuteranopia", "tritanopia"):
            for g in (0, 128, 255):
                self.assertTrue(np.allclose(palette.simulate((g, g, g), kind), g, atol=1.0), (kind, g))

    def test_red_green_collapse_for_deuteranopia(self):
        red = palette.simulate((255, 0, 0), "deuteranopia")
        green = palette.simulate((0, 160, 0), "deuteranopia")
        normal = np.linalg.norm(palette.rgb_to_oklab(np.array([255, 0, 0.])) - palette.rgb_to_oklab(np.array([0, 160, 0.])))
        seen = np.linalg.norm(palette.rgb_to_oklab(red) - palette.rgb_to_oklab(green))
        self.assertLess(seen, normal)
        self.assertGreater(red[1], 100)  # the red gains a green component, as in the Machado matrix

    def test_achromatopsia_is_grey_and_array_shape_kept(self):
        img = np.random.default_rng(1).integers(0, 255, (4, 5, 3)).astype(float)
        out = palette.simulate(img, "achromatopsia")
        self.assertEqual(out.shape, img.shape)
        self.assertTrue(np.allclose(out[..., 0], out[..., 1]) and np.allclose(out[..., 1], out[..., 2]))
        with self.assertRaises(ValueError):
            palette.simulate((1, 2, 3), "nope")


class Kmeans(unittest.TestCase):
    def stripes(self):
        im = Image.new("RGB", (60, 30))
        for x in range(60):
            c = (255, 0, 0) if x < 30 else (0, 0, 255) if x < 50 else (255, 255, 0)
            for y in range(30):
                im.putpixel((x, y), c)
        return im

    def test_finds_exact_colours_ordered_by_share(self):
        pal = palette.kmeans_palette(self.stripes(), 3)
        self.assertEqual([palette.hex_of(c) for c, _ in pal], ["#ff0000", "#0000ff", "#ffff00"])
        self.assertAlmostEqual(pal[0][1], 0.5, 2)
        self.assertAlmostEqual(sum(s for _, s in pal), 1.0, 6)

    def test_deterministic(self):
        a = palette.kmeans_palette(self.stripes(), 3)
        self.assertEqual(a, palette.kmeans_palette(self.stripes(), 3))

    def test_k_capped_by_distinct_colours(self):
        pal = palette.kmeans_palette(Image.new("RGB", (8, 8), (10, 20, 30)), 6)
        self.assertEqual(len(pal), 1)
        self.assertEqual(pal[0][0], (10, 20, 30))

    def test_noisy_photo_like_input(self):
        rng = np.random.default_rng(3)
        arr = np.concatenate([rng.normal(c, 6, (400, 3)) for c in ((20, 40, 200), (230, 200, 30))]).clip(0, 255).astype("uint8")
        pal = palette.kmeans_palette(Image.fromarray(arr.reshape(-1, 40, 3)), 2)
        self.assertEqual(len(pal), 2)
        got = sorted(c[0] for c, _ in pal)
        self.assertLess(abs(got[0] - 20), 12)
        self.assertLess(abs(got[1] - 230), 12)


class Phrases(unittest.TestCase):
    def m(self, t):
        r = quick.match(t)
        return r[1] if r else None

    def test_pick_under_cursor(self):
        self.assertEqual(self.m("pick the colour under the cursor"), {"do": "palette", "op": "pick", "cursor": True})
        self.assertEqual(self.m("what color is under my mouse")["op"], "pick")
        self.assertFalse(self.m("eyedropper")["cursor"])

    def test_palette(self):
        a = self.m("palette from this region")
        self.assertEqual((a["op"], a["source"], a["count"]), ("palette", "area", 5))
        self.assertEqual(self.m("give me a 7 colour palette of the screen")["count"], 7)
        a = self.m("palette from ~/Pictures/Holiday Photo.png")
        self.assertEqual((a["source"], a["path"]), ("file", "~/Pictures/Holiday Photo.png"))

    def test_contrast(self):
        a = self.m("contrast between #777 and white")
        self.assertEqual((a["op"], a["fg"], a["bg"]), ("contrast", "#777", "white"))
        self.assertEqual(self.m("check contrast #333333 on #ffeeaa")["bg"], "#ffeeaa")

    def test_colourblind_and_show(self):
        self.assertEqual(self.m("how does #ff0000 look with colour blindness")["op"], "sim")
        self.assertTrue(self.m("colour blind palette from this region")["sim"])
        self.assertEqual(self.m("convert #ff8800 to hsl"), {"do": "palette", "op": "show", "color": "#ff8800"})

    def test_does_not_steal_other_commands(self):
        for t in ("take a screenshot", "set a timer for 5 minutes", "play colour me badd", "what time is it", "volume up"):
            r = quick.match(t)
            self.assertTrue(r is None or r[1]["do"] != "palette", t)


class Running(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(palette, "copy_text", return_value=True)
        self.copy = p.start()
        self.addCleanup(p.stop)

    def test_pick_card_and_clipboard(self):
        with mock.patch.object(palette, "grab_pixel", return_value=(255, 136, 0)) as g:
            r = palette.run({"do": "palette", "op": "pick", "cursor": True})
        g.assert_called_once_with(True)
        self.copy.assert_called_once_with("#ff8800")
        c = r["card"]
        self.assertEqual(c["type"], "palette")
        self.assertEqual(c["colors"][0]["hex"], "#ff8800")
        self.assertIn("#ff8800", r["say"])

    def test_contrast_card(self):
        r = palette.run({"do": "palette", "op": "contrast", "fg": "#777", "bg": "white"})
        self.assertEqual(r["card"]["contrast"]["ratio"], 4.48)
        self.assertIn("AA for large text only", r["say"])
        r = palette.run({"do": "palette", "op": "contrast", "fg": "black", "bg": "white"})
        self.assertIn("AAA", r["say"])

    def test_palette_from_region_with_simulation(self):
        im = Image.new("RGB", (20, 20), (200, 30, 30))
        with mock.patch.object(palette, "grab_region", return_value=im) as g:
            r = palette.run({"do": "palette", "op": "palette", "source": "area", "count": 3, "sim": True})
        g.assert_called_once_with("area")
        self.assertEqual(r["card"]["colors"][0]["hex"], "#c81e1e")
        self.assertEqual(set(r["card"]["sims"]), set(palette.CVD_NAMES))
        self.copy.assert_called_once_with("#c81e1e")

    def test_palette_from_file_and_missing_file(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.png")
            Image.new("RGB", (4, 4), (0, 128, 0)).save(p)
            r = palette.run({"do": "palette", "op": "palette", "source": "file", "path": p})
            self.assertEqual(r["card"]["colors"][0]["hex"], "#008000")
        with self.assertRaises(ValueError):
            palette.run({"do": "palette", "op": "palette", "source": "file", "path": "/nonexistent/x.png"})

    def test_quick_run_dispatch(self):
        out = []
        quick.run({"do": "palette", "op": "show", "color": "#00f"}, lambda k, v=None: out.append((k, v)))
        self.assertTrue(any(k == "card" and v["type"] == "palette" for k, v in out))


class Adapters(unittest.TestCase):
    PNG = None

    @classmethod
    def setUpClass(cls):
        b = io.BytesIO()
        Image.new("RGB", (1, 1), (12, 34, 56)).save(b, "PNG")
        cls.PNG = b.getvalue()

    def fake_run(self, calls):
        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=self.PNG, stderr=b"")
        return run

    def test_wayland_hyprland_pixel_uses_pointer_position(self):
        calls = []
        with mock.patch.object(palette, "WIN", False), mock.patch.object(palette.sys, "platform", "linux"), \
             mock.patch.object(palette, "_have", return_value=True), \
             mock.patch.dict(palette.os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "x"}), \
             mock.patch.object(palette, "_out", return_value='{"x": 100, "y": 250}'), \
             mock.patch.object(palette.subprocess, "run", self.fake_run(calls)):
            self.assertEqual(palette.grab_pixel(True), (12, 34, 56))
        self.assertEqual(calls[0][:3], ["grim", "-g", "100,250 1x1"])

    def test_wayland_without_hyprland_asks_slurp_for_a_point(self):
        calls = []
        with mock.patch.object(palette, "WIN", False), mock.patch.object(palette.sys, "platform", "linux"), \
             mock.patch.object(palette, "_have", return_value=True), \
             mock.patch.dict(palette.os.environ, {}, clear=True), \
             mock.patch.object(palette, "_out", return_value="7,9 1x1") as o, \
             mock.patch.object(palette.subprocess, "run", self.fake_run(calls)):
            palette.grab_pixel(True)
        o.assert_called_once_with("slurp", "-p", timeout=60)
        self.assertEqual(calls[0][2], "7,9 1x1")

    def test_region_cancel_and_missing_tools(self):
        with mock.patch.object(palette, "WIN", False), mock.patch.object(palette.sys, "platform", "linux"), \
             mock.patch.object(palette, "_have", return_value=True), mock.patch.object(palette, "_out", return_value=""):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                palette.grab_region("area")
        with mock.patch.object(palette, "WIN", False), mock.patch.object(palette.sys, "platform", "linux"), \
             mock.patch.object(palette, "_have", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "grim"):
                palette.grab_region("screen")

    def test_macos_degrades_with_a_sentence(self):
        with mock.patch.object(palette, "WIN", False), mock.patch.object(palette.sys, "platform", "darwin"):
            with self.assertRaisesRegex(RuntimeError, "macOS"):
                palette.grab_pixel(True)

    def test_windows_paths_delegate_to_helper(self):
        from PIL import Image as I
        with mock.patch.object(palette, "WIN", True), \
             mock.patch.object(palette, "_win_cursor_image", return_value=I.new("RGB", (1, 1), (1, 2, 3))) as w:
            self.assertEqual(palette.grab_pixel(False), (1, 2, 3))
            w.assert_called_with(True, False)  # not "under the cursor": wait for a click
            palette.grab_region("area")
            w.assert_called_with(False, True)  # the Snipping Tool overlay


if __name__ == "__main__":
    unittest.main()
