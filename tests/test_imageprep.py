import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import pathlib
import random
import tempfile
import unittest
import zipfile
from unittest import mock

from PIL import Image

import imageprep
import quick


def noisy(path, size=(600, 400), alpha=False):
    rnd = random.Random(1)
    im = Image.new("RGBA" if alpha else "RGB", size)
    im.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) + ((255,) if alpha else ()) for _ in range(size[0] * size[1])])
    im.save(path)
    return path


class Words(unittest.TestCase):
    def p(self, t):
        return imageprep.parse(t)

    def test_commands(self):
        self.assertEqual(self.p("remove the background")["op"], "rembg")
        self.assertEqual(self.p("remove background from this image")["op"], "rembg")
        self.assertEqual(self.p("upscale this image 2x")["factor"], 2)
        self.assertEqual(self.p("upscale")["op"], "upscale")
        r = self.p("resize to instagram post")
        self.assertEqual((r["op"], r["size"]), ("resize", (1080, 1080)))
        self.assertEqual(self.p("resize this to a youtube thumbnail")["size"], (1280, 720))
        self.assertEqual(self.p("make this an og image")["size"], (1200, 630))
        self.assertEqual(self.p("resize to 800x600")["size"], (800, 600))
        self.assertEqual(self.p("convert to webp")["format"], "webp")
        self.assertEqual(self.p("convert this image to jpeg")["format"], "jpg")
        self.assertEqual(self.p("compress under 200 kb")["limit"], 200 * 1024)
        self.assertEqual(self.p("compress this image to under 1.5 MB")["limit"], int(1.5 * 1024 * 1024))

    def test_export(self):
        r = self.p("export these as @1x @2x @3x webp with png fallbacks named hero-card-hover")
        self.assertEqual((r["op"], r["scales"], r["formats"], r["fallback"], r["name"]),
                         ("export", [1, 2, 3], ["webp"], "png", "hero-card-hover"))

    def test_paths_and_non_matches(self):
        r = self.p('convert "/tmp/a b.png" to webp')
        self.assertEqual(r["paths"], ["/tmp/a b.png"])
        for t in ("convert 5 miles to km", "what time is it", "convert 100 usd to eur", "resize the window", "open the file report.pdf"):
            self.assertIsNone(self.p(t), t)

    def test_quick_match(self):
        self.assertEqual(quick.match("Nimbus, compress under 200 kb")[1]["op"], "compress")
        self.assertEqual(quick.match("convert 5 km to miles")[1]["do"], "convert")


class Pixels(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.src = noisy(os.path.join(self.td.name, "hero.png"), (600, 400))

    def test_resize_preset_crops_to_fill_and_keeps_original(self):
        r = imageprep.run({"op": "resize", "preset": "og image", "size": (1200, 630), "paths": [self.src]})
        out = r["paths"][0]
        self.assertTrue(out.endswith("hero-og-image.png"))
        self.assertEqual(Image.open(out).size, (1200, 630))
        self.assertEqual(Image.open(self.src).size, (600, 400))
        r2 = imageprep.run({"op": "resize", "preset": "og image", "size": (1200, 630), "paths": [self.src]})
        self.assertNotEqual(r2["paths"][0], out)  # never overwrites

    def test_convert(self):
        for fmt in ("webp", "jpg", "avif"):
            r = imageprep.run({"op": "convert", "format": fmt, "paths": [self.src]})
            out = r["paths"][0]
            self.assertTrue(out.endswith("." + fmt), r["say"])
            self.assertEqual(Image.open(out).size, (600, 400))

    def test_compress_under_limit(self):
        for ext in ("png", "jpg", "webp"):
            src = os.path.join(self.td.name, "n." + ext)
            Image.open(self.src).convert("RGB").save(src)
            lim = 20 * 1024
            r = imageprep.run({"op": "compress", "limit": lim, "paths": [src]})
            self.assertEqual(len(r["paths"]), 1, r["say"])
            self.assertLessEqual(os.path.getsize(r["paths"][0]), lim, ext)

    def test_compress_already_small(self):
        r = imageprep.run({"op": "compress", "limit": 10 * 1024 * 1024, "paths": [self.src]})
        self.assertEqual(r["paths"], [])
        self.assertIn("already under", r["say"])

    def test_export_pack(self):
        r = imageprep.run({"op": "export", "scales": [1, 2, 3], "formats": ["webp"], "fallback": "png", "name": "hero-card-hover",
                           "paths": [self.src]})
        zp = r["paths"][0]
        self.assertTrue(zp.endswith("hero-card-hover.zip"))
        names = sorted(os.path.basename(n) for n in zipfile.ZipFile(zp).namelist())
        self.assertEqual(names, sorted(f"hero-card-hover@{s}x.{e}" for s in (1, 2, 3) for e in ("webp", "png")))
        self.assertEqual(Image.open(os.path.join(self.td.name, "hero-card-hover-export", "hero-card-hover@1x.webp")).size, (200, 133))
        self.assertEqual(Image.open(os.path.join(self.td.name, "hero-card-hover-export", "hero-card-hover@3x.png")).size, (600, 400))

    def test_cwebp_and_oxipng_used_when_present(self):
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd[0])
            if cmd[0] == "cwebp":
                open(cmd[-1], "wb").write(b"RIFFwebp")
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")
        with mock.patch.object(imageprep, "have", side_effect=lambda t: t in ("cwebp", "oxipng")), \
                mock.patch.object(imageprep.subprocess, "run", side_effect=fake):
            im = Image.open(self.src)
            imageprep.save(im, os.path.join(self.td.name, "a.webp"))
            imageprep.save(im, os.path.join(self.td.name, "a.png"))
        self.assertEqual(calls, ["cwebp", "oxipng"])


class Tools(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.src = noisy(os.path.join(self.td.name, "a.png"), (50, 40))

    def test_missing_tools_give_install_hint(self):
        with mock.patch.object(imageprep.shutil, "which", return_value=None):
            r = imageprep.run({"op": "rembg", "paths": [self.src]})
            self.assertIn("rembg", r["say"])
            self.assertIn("pipx install", r["say"])
            r = imageprep.run({"op": "upscale", "factor": 2, "paths": [self.src]})
            self.assertIn("realesrgan", r["say"])
        self.assertEqual(sorted(os.listdir(self.td.name)), ["a.png"])

    def test_rembg_writes_new_file(self):
        def fake(cmd, **kw):
            open(cmd[-1], "wb").write(b"png")
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")
        with mock.patch.object(imageprep.shutil, "which", return_value="/usr/bin/rembg"), \
                mock.patch.object(imageprep.subprocess, "run", side_effect=fake) as run:
            r = imageprep.run({"op": "rembg", "paths": [self.src]})
        self.assertEqual(os.path.basename(r["paths"][0]), "a-nobg.png")
        self.assertEqual(run.call_args[0][0][:2], ["/usr/bin/rembg", "i"])

    def test_upscale_2x_from_4x_model(self):
        def fake(cmd, **kw):
            Image.new("RGB", (200, 160), "red").save(cmd[cmd.index("-o") + 1])
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")
        with mock.patch.object(imageprep.shutil, "which", return_value="/x/realesrgan-ncnn-vulkan"), \
                mock.patch.object(imageprep.subprocess, "run", side_effect=fake):
            r = imageprep.run({"op": "upscale", "factor": 2, "paths": [self.src]})
        self.assertEqual(Image.open(r["paths"][0]).size, (100, 80))
        self.assertTrue(r["paths"][0].endswith("a-2x.png"))

    def test_no_image_anywhere(self):
        with mock.patch.object(imageprep, "clipboard_files", return_value=[]), mock.patch.object(imageprep, "clipboard_image", return_value=None):
            r = imageprep.run({"op": "convert", "format": "webp", "paths": []})
        self.assertIn("Copy an image", r["say"])

    def test_missing_file(self):
        r = imageprep.run({"op": "convert", "format": "webp", "paths": ["/nope/x.png"]})
        self.assertIn("can't find", r["say"])


class Clipboard(unittest.TestCase):
    def test_linux_uri_list_and_image(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        f = noisy(os.path.join(td.name, "my pic.png"), (20, 20))
        uri = pathlib.Path(f).as_uri() + "\n"

        def fake_run(cmd, timeout=8, binary=False):
            if cmd[:3] == ["wl-paste", "-t", "text/uri-list"]:
                return uri
            return b"" if binary else ""
        with mock.patch.object(imageprep, "WIN", False), mock.patch.object(imageprep, "LINUX", True), \
                mock.patch.object(imageprep, "have", side_effect=lambda t: t == "wl-paste"), mock.patch.object(imageprep, "_run", side_effect=fake_run):
            self.assertEqual(imageprep.clipboard_files(), [f])

        png = open(f, "rb").read()

        def fake_img(cmd, timeout=8, binary=False):
            if cmd == ["wl-paste", "-l"]:
                return "image/png\ntext/html"
            if cmd[:2] == ["wl-paste", "-t"]:
                return png
            return b"" if binary else ""
        with mock.patch.object(imageprep, "WIN", False), mock.patch.object(imageprep, "LINUX", True), \
                mock.patch.object(imageprep, "have", side_effect=lambda t: t == "wl-paste"), mock.patch.object(imageprep, "_run", side_effect=fake_img), \
                mock.patch.object(imageprep, "clipboard_files", return_value=[]), mock.patch.object(imageprep, "pictures_dir", return_value=td.name):
            r = imageprep.run({"op": "convert", "format": "webp", "paths": []})
        self.assertTrue(r["paths"][0].endswith(".webp"), r["say"])
        self.assertTrue(r["paths"][0].startswith(td.name))

    def test_windows_adapter_uses_powershell(self):
        seen = []

        def fake_run(cmd, timeout=8, binary=False):
            seen.append(cmd[0])
            return r"C:\x\a.png"
        with mock.patch.object(imageprep, "WIN", True), mock.patch.object(imageprep, "_run", side_effect=fake_run), \
                mock.patch.object(imageprep, "_is_image_file", return_value=True):
            self.assertEqual(imageprep.clipboard_files(), [r"C:\x\a.png"])
        self.assertEqual(seen, ["powershell"])


if __name__ == "__main__":
    unittest.main()
