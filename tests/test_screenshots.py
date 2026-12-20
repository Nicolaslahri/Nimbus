"""Screenshot tools: capture adapters (Linux, Windows mocked, macOS), annotation, stitching, sharing and spoken forms.

Nothing here touches the real screen, clipboard, network or the running Nimbus: every tool call is mocked."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import base64
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

import screenshots
import quick


def png_bytes(color="#336699", size=(40, 30)):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, "PNG")
    return b.getvalue()


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        patch = mock.patch.object(screenshots, "shots_folder", lambda: self.dir)  # the one folder pictures may come from
        patch.start()
        self.addCleanup(patch.stop)

    def shot(self, name="a.png", color="#336699", size=(100, 80)):
        p = os.path.join(self.dir, name)
        Image.new("RGB", size, color).save(p)
        return p


class Confinement(TmpCase):
    """A card action carries a path; it must not turn Nimbus into a copier or sender of arbitrary files."""

    def setUp(self):
        super().setUp()
        self.outside = tempfile.TemporaryDirectory()
        self.addCleanup(self.outside.cleanup)

    def secret(self, name="notes.png"):
        p = os.path.join(self.outside.name, name)
        Image.new("RGB", (10, 10), "#ffffff").save(p)
        return p

    def test_outside_files_are_refused_everywhere(self):
        p = self.secret()
        with self.assertRaises(screenshots.ShotError):
            screenshots.annotate_file(p, [])
        self.assertEqual(os.listdir(self.outside.name), ["notes.png"])    # nothing written next to it
        with self.assertRaises(screenshots.ShotError):
            screenshots.share(p, "clipboard", {}, confirm=lambda s: True)
        with mock.patch.object(screenshots, "have", lambda t: True), mock.patch.object(screenshots.subprocess, "Popen") as pop:
            self.assertFalse(screenshots.copy_image(p))
            pop.assert_not_called()

    def test_symlink_and_dotdot_out_of_the_folder_are_refused(self):
        p = self.secret()
        link = os.path.join(self.dir, "link.png")
        os.symlink(p, link)
        with self.assertRaises(screenshots.ShotError):
            screenshots.in_shots_folder(link)
        with self.assertRaises(screenshots.ShotError):
            screenshots.in_shots_folder(os.path.join(self.dir, "..", os.path.basename(self.outside.name), "notes.png"))

    def test_only_pictures_inside_the_folder_pass(self):
        ok = self.shot("fine.png")
        self.assertEqual(screenshots.in_shots_folder(ok), os.path.realpath(ok))
        txt = os.path.join(self.dir, "id_rsa.txt")
        open(txt, "w").close()
        with self.assertRaises(screenshots.ShotError):
            screenshots.in_shots_folder(txt)


class Paths(TmpCase):
    def test_names_never_collide(self):
        a = screenshots.new_path(self.dir)
        open(a, "w").close()
        b = screenshots.new_path(self.dir)
        self.assertNotEqual(a, b)
        self.assertIn("(2)", b)

    def test_last_shot_is_newest_image(self):
        a, b = self.shot("a.png"), self.shot("b.png")
        os.utime(a, (1, 1))
        open(os.path.join(self.dir, "note.txt"), "w").close()
        self.assertEqual(screenshots.last_shot(self.dir), b)
        self.assertIsNone(screenshots.last_shot(os.path.join(self.dir, "nope")))

    def test_parse_region(self):
        self.assertEqual(screenshots.parse_region("10,20 300x200"), (10, 20, 310, 220))
        self.assertEqual(screenshots.parse_region("10,20,5,5"), (10, 20, 15, 25))
        with self.assertRaises(screenshots.ShotError):
            screenshots.parse_region("nonsense")
        with self.assertRaises(screenshots.ShotError):
            screenshots.parse_region("0,0 0x10")


class LinuxCapture(TmpCase):
    def run_capture(self, kind, tools, region=None, runs=None, env=None):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            if cmd[0] in ("grim", "spectacle", "gnome-screenshot", "scrot"):
                with open(cmd[-1], "wb") as f:
                    f.write(png_bytes())
            return mock.Mock(returncode=0)

        with mock.patch.object(screenshots, "WIN", False), mock.patch.object(screenshots, "MAC", False), \
                mock.patch.object(screenshots, "have", lambda t: t in tools), \
                mock.patch.object(screenshots.subprocess, "run", fake_run), \
                mock.patch.object(screenshots, "_run", lambda *c, **k: (runs or {}).get(c[0], "")), \
                mock.patch.dict(os.environ, env or {}, clear=False):
            os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
            if env:
                os.environ.update(env)
            return screenshots.capture(kind, region, self.dir), calls

    def test_full_screen_grim(self):
        got, calls = self.run_capture("screen", {"grim"})
        self.assertTrue(os.path.exists(got["path"]))
        self.assertEqual(calls[0][0], "grim")

    def test_region_passes_geometry(self):
        got, calls = self.run_capture("area", {"grim"}, region="5,6 70x80")
        self.assertEqual(calls[0][:3], ["grim", "-g", "5,6 70x80"])

    def test_area_uses_slurp_and_cancel(self):
        got, calls = self.run_capture("area", {"grim", "slurp"}, runs={"slurp": "1,2 30x40"})
        self.assertEqual(calls[0][:3], ["grim", "-g", "1,2 30x40"])
        got, _ = self.run_capture("area", {"grim", "slurp"}, runs={"slurp": ""})
        self.assertTrue(got.get("cancelled"))

    def test_area_without_slurp_explains(self):
        with self.assertRaises(screenshots.ShotError):
            self.run_capture("area", {"grim"})

    def test_hyprland_window(self):
        win = json.dumps({"at": [10, 20], "size": [300, 200]})
        _, calls = self.run_capture("window", {"grim"}, runs={"hyprctl": win}, env={"HYPRLAND_INSTANCE_SIGNATURE": "x"})
        self.assertEqual(calls[0][:3], ["grim", "-g", "10,20 300x200"])

    def test_fallback_tools_and_none(self):
        got, calls = self.run_capture("window", {"gnome-screenshot"})
        self.assertEqual(calls[0][:2], ["gnome-screenshot", "-w"])
        with self.assertRaises(screenshots.ShotError):
            self.run_capture("screen", set())


class WindowsCapture(TmpCase):
    """The Windows branch runs here with mss, the snipping overlay and the clipboard replaced by fakes."""

    def test_full_screen_and_region_use_mss(self):
        fake = mock.Mock(return_value=Image.new("RGB", (50, 40), "#123456"))
        with mock.patch.object(screenshots, "WIN", True), mock.patch.object(screenshots, "_win_grab", fake):
            got = screenshots.capture("screen", folder=self.dir)
            self.assertTrue(os.path.exists(got["path"]))
            screenshots.capture("area", region="1,2 30x40", folder=self.dir)
        self.assertEqual(fake.call_args_list[1].args, ("area", (1, 2, 31, 42)))

    def test_area_waits_for_snip_then_saves(self):
        with mock.patch.object(screenshots, "WIN", True), \
                mock.patch.object(screenshots, "_win_snip_region", return_value=Image.new("RGB", (20, 10))):
            got = screenshots.capture("area", folder=self.dir)
        self.assertEqual(Image.open(got["path"]).size, (20, 10))

    def test_area_cancelled(self):
        with mock.patch.object(screenshots, "WIN", True), mock.patch.object(screenshots, "_win_snip_region", return_value=None):
            self.assertTrue(screenshots.capture("area", folder=self.dir).get("cancelled"))

    def test_snip_polls_clipboard_sequence(self):
        seq = iter([5, 5, 6, 6, 6])
        grab = mock.Mock(return_value=Image.new("RGB", (8, 8)))
        fake_imagegrab = mock.Mock(grabclipboard=grab)
        start = mock.Mock()
        with mock.patch.object(screenshots, "_win_clip_seq", lambda: next(seq)), \
                mock.patch.object(screenshots.os, "startfile", start, create=True), \
                mock.patch.dict(sys.modules, {"PIL.ImageGrab": fake_imagegrab}), \
                mock.patch("PIL.ImageGrab", fake_imagegrab, create=True), \
                mock.patch.object(screenshots.time, "sleep", lambda s: None):
            img = screenshots._win_snip_region(timeout=5)
        start.assert_called_once_with("ms-screenclip:")
        self.assertEqual(img.size, (8, 8))

    def test_clipboard_uses_winsys(self):
        p = os.path.join(self.dir, "c.png")
        Image.new("RGB", (4, 4)).save(p)
        fake = mock.Mock()
        with mock.patch.object(screenshots, "WIN", True), mock.patch.dict(sys.modules, {"winsys": fake}):
            self.assertTrue(screenshots.copy_image(p))
        fake.clipboard_set_image.assert_called_once()


class Clipboard(TmpCase):
    def test_wl_copy_then_xclip_then_none(self):
        p = self.shot()
        popen = mock.Mock()
        with mock.patch.object(screenshots, "WIN", False), mock.patch.object(screenshots, "MAC", False), \
                mock.patch.object(screenshots.subprocess, "Popen", popen):
            with mock.patch.object(screenshots, "have", lambda t: t == "wl-copy"):
                self.assertTrue(screenshots.copy_image(p))
                self.assertEqual(popen.call_args.args[0][:3], ["wl-copy", "-t", "image/png"])
            with mock.patch.object(screenshots, "have", lambda t: t == "xclip"):
                self.assertTrue(screenshots.copy_image(p))
                self.assertEqual(popen.call_args.args[0][0], "xclip")
            with mock.patch.object(screenshots, "have", lambda t: False):
                self.assertFalse(screenshots.copy_image(p))

    def test_macos(self):
        p = self.shot()
        with mock.patch.object(screenshots, "WIN", False), mock.patch.object(screenshots, "MAC", True), \
                mock.patch.object(screenshots.subprocess, "run", return_value=mock.Mock(returncode=0)) as r:
            self.assertTrue(screenshots.copy_image(p))
        self.assertEqual(r.call_args.args[0][0], "osascript")


class Annotate(TmpCase):
    def test_every_shape_draws_and_stays_in_bounds(self):
        base = Image.new("RGB", (200, 100), "#000000")
        ops = [{"t": "rect", "x1": .1, "y1": .2, "x2": .5, "y2": .5, "color": "#ff0000"},
               {"t": "arrow", "x1": .1, "y1": .9, "x2": .9, "y2": .6, "color": "#00ff00"},
               {"t": "pen", "pts": [[0, 0], [1, 1], [2, 2], [-1, .5]], "color": "#0000ff"},
               {"t": "ellipse", "x1": .6, "y1": .1, "x2": .9, "y2": .4},
               {"t": "text", "x": .1, "y": .7, "text": "look here", "color": "#ffffff"},
               {"t": "highlight", "x1": 0, "y1": 0, "x2": 1, "y2": .1, "color": "#ffff00"}]
        out = screenshots.annotate_image(base, ops)
        self.assertEqual(out.size, (200, 100))
        self.assertEqual(out.getpixel((30, 21)), (255, 0, 0))     # top edge of the box
        self.assertNotEqual(out.getpixel((5, 2)), (0, 0, 0))      # the highlight tinted the top strip

    def test_bad_input_is_skipped_not_fatal(self):
        out = screenshots.annotate_image(Image.new("RGB", (50, 50)), [None, "x", {"t": "nope"}, {"t": "rect", "x1": "a"},
                                                                          {"t": "rect", "color": "javascript:1"}])
        self.assertEqual(out.size, (50, 50))

    def test_redact_destroys_pixels_and_blur_pixelates(self):
        im = Image.new("RGB", (120, 120), "#ffffff")
        for x in range(60):
            im.putpixel((x, 10), (0, 0, 0))
        red = screenshots.annotate_image(im, [{"t": "redact", "x1": 0, "y1": 0, "x2": .5, "y2": 1}])
        self.assertEqual(red.getpixel((10, 10)), (0, 0, 0))
        self.assertEqual(red.getpixel((10, 50)), (0, 0, 0))
        self.assertEqual(red.getpixel((100, 50)), (255, 255, 255))
        pix = screenshots.annotate_image(im, [{"t": "blur", "x1": 0, "y1": 0, "x2": .5, "y2": 1}])
        self.assertNotEqual(pix.getpixel((10, 10)), (0, 0, 0))    # the thin line is averaged away

    def test_crop_applies_first(self):
        out = screenshots.annotate_image(Image.new("RGB", (100, 100)), [{"t": "rect", "x1": 0, "y1": 0, "x2": 1, "y2": 1},
                                                                         {"t": "crop", "x1": .5, "y1": .5, "x2": 1, "y2": 1}])
        self.assertEqual(out.size, (50, 50))

    def test_operation_count_is_capped(self):
        ops = [{"t": "rect", "x1": 0, "y1": 0, "x2": .01, "y2": .01}] * 5000
        screenshots.annotate_image(Image.new("RGB", (50, 50)), ops)   # returns, does not hang

    def test_file_never_overwrites_original(self):
        p = self.shot()
        before = open(p, "rb").read()
        out = screenshots.annotate_file(p, [{"t": "rect", "x1": 0, "y1": 0, "x2": 1, "y2": 1}])
        self.assertNotEqual(out, p)
        self.assertEqual(open(p, "rb").read(), before)
        self.assertTrue(os.path.exists(out))
        with self.assertRaises(screenshots.ShotError):
            screenshots.annotate_file(os.path.join(self.dir, "gone.png"), [])


class Stitch(unittest.TestCase):
    def test_slices_are_placed_by_offset(self):
        a, b, c = (Image.new("RGB", (10, 20), col) for col in ("#ff0000", "#00ff00", "#0000ff"))
        out = screenshots.stitch([(0, a), (20, b), (35, c)], 55)
        self.assertEqual(out.size, (10, 55))
        self.assertEqual(out.getpixel((0, 5)), (255, 0, 0))
        self.assertEqual(out.getpixel((0, 25)), (0, 255, 0))
        self.assertEqual(out.getpixel((0, 40)), (0, 0, 255))   # the later slice wins the overlap
        self.assertEqual(out.getpixel((0, 54)), (0, 0, 255))

    def test_empty_and_huge(self):
        with self.assertRaises(screenshots.ShotError):
            screenshots.stitch([], 10)
        with mock.patch.object(screenshots, "MAX_STITCH_PIXELS", 1000):
            out = screenshots.stitch([(0, Image.new("RGB", (10, 10)))], 5000)
        self.assertEqual(out.size, (10, 100))

    def test_data_url(self):
        url = "data:image/png;base64," + base64.b64encode(png_bytes()).decode()
        self.assertEqual(screenshots.decode_data_url(url).size, (40, 30))
        with self.assertRaises(screenshots.ShotError):
            screenshots.decode_data_url("javascript:alert(1)")

    def test_scroll_capture_through_bridge(self):
        url = "data:image/png;base64," + base64.b64encode(png_bytes(size=(20, 10))).decode()
        bridge = mock.Mock(up=True)
        bridge.call.return_value = {"frames": [{"y": 0, "image": url}, {"y": 10, "image": url}], "height": 20, "dpr": 1,
                                    "title": "T", "truncated": False}
        with tempfile.TemporaryDirectory() as d:
            got = screenshots.scroll_capture(bridge, d)
            self.assertEqual(Image.open(got["path"]).size, (20, 20))
        bridge.call.assert_called_once()
        self.assertEqual(bridge.call.call_args.args[0], "scroll_capture")

    def test_scroll_capture_needs_extension(self):
        with self.assertRaises(screenshots.ShotError):
            screenshots.scroll_capture(mock.Mock(up=False))


class Share(TmpCase):
    def cfg(self, **t):
        return {"screenshots": {"targets": t}}

    def test_confirm_is_required_for_webhook(self):
        p = self.shot()
        cfg = self.cfg(team={"type": "webhook", "url": "https://hooks.example.com/x"})
        with mock.patch.object(screenshots, "_post_file") as post:
            self.assertEqual(screenshots.share(p, "Team", cfg), "Not sent")
            self.assertEqual(screenshots.share(p, "team", cfg, confirm=lambda s: False), "Not sent")
            post.assert_not_called()
            asked = []
            post.return_value = (200, "ok")
            self.assertEqual(screenshots.share(p, "team", cfg, confirm=lambda s: asked.append(s) or True), "Sent to team")
        self.assertIn("hooks.example.com", asked[0])
        self.assertNotIn("/x", asked[0])    # the path of a webhook URL can be a secret

    def test_webhook_needs_https_and_reads_token_file_securely(self):
        p = self.shot()
        cfg = self.cfg(bad={"type": "webhook", "url": "http://evil.example.com/x"})
        with self.assertRaises(screenshots.ShotError):
            screenshots.share(p, "bad", cfg, confirm=lambda s: True)
        key = os.path.join(self.dir, "key")
        open(key, "w").write("sekret\n")
        os.chmod(key, 0o644)
        cfg = self.cfg(ok={"type": "webhook", "url": "https://h.example.com/u", "token_file": key})
        with mock.patch.object(screenshots, "_post_file", return_value=(200, "")) as post:
            screenshots.share(p, "ok", cfg, confirm=lambda s: True)
        self.assertEqual(post.call_args.args[3], "sekret")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(key).st_mode), 0o600)

    def test_webhook_host_is_matched_exactly_and_redirects_are_refused(self):
        self.assertTrue(screenshots._webhook_ok("https://h.example.com/u"))
        self.assertTrue(screenshots._webhook_ok("http://localhost:8080/u"))
        self.assertFalse(screenshots._webhook_ok("http://localhost.evil.com/u"))
        self.assertFalse(screenshots._webhook_ok("http://127.0.0.1.evil.com/u"))
        self.assertFalse(screenshots._webhook_ok("ftp://h.example.com/u"))
        handler = next(h for h in screenshots._no_redirect_opener().handlers if type(h).__name__ == "_NoRedirect")
        self.assertIsNone(handler.redirect_request(None, None, 302, "", {}, "https://elsewhere/"))

    def test_command_target(self):
        p = self.shot()
        cfg = self.cfg(up={"type": "command", "argv": ["uploader", "{file}"]})
        with mock.patch.object(screenshots.subprocess, "run") as run:
            screenshots.share(p, "up", cfg, confirm=lambda s: True)
        self.assertEqual(run.call_args.args[0], ["uploader", p])

    def test_folder_and_clipboard_need_no_confirm(self):
        p = self.shot()
        dest = os.path.join(self.dir, "out")
        self.assertEqual(screenshots.share(p, "drop", self.cfg(drop={"type": "folder", "path": dest})), "Saved a copy in drop")
        self.assertTrue(os.path.exists(os.path.join(dest, "a.png")))
        with mock.patch.object(screenshots, "copy_image", return_value=True):
            self.assertIn("Copied", screenshots.share(p, "clipboard"))

    def test_person_gets_a_prefilled_email_never_a_send(self):
        p = self.shot()
        opened = []
        with mock.patch.object(screenshots, "copy_image", return_value=True):
            say = screenshots.share(p, "Rahul", {}, open_url=opened.append, contact_email=lambda n: "rahul@example.com")
        self.assertIn("press Send", say)
        self.assertIn("rahul%40example.com", opened[0].replace("@", "%40"))

    def test_save_secret_is_owner_only(self):
        with mock.patch.object(screenshots, "config_dir", return_value=self.dir):
            path = screenshots.save_secret("shot-key", "abc")
        self.assertEqual(open(path).read(), "abc")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_post_file_builds_multipart_with_bearer(self):
        p = self.shot()
        seen = {}

        class R:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return b"ok"

        def fake_open(req, timeout=0):
            seen["req"] = req
            return R()

        opener = mock.Mock(open=fake_open)
        with mock.patch.object(screenshots.urllib.request, "build_opener", return_value=opener):
            screenshots._post_file("https://h.example.com/u", p, "file", "tok", {"channel": "c"})
        req = seen["req"]
        self.assertEqual(req.get_header("Authorization"), "Bearer tok")
        self.assertIn(b'name="file"; filename="a.png"', req.data)
        self.assertIn(b'name="channel"', req.data)


class Spoken(unittest.TestCase):
    def test_share_phrases(self):
        m = screenshots.match("screenshot this window and send it to Rahul")
        self.assertEqual((m["do"], m["kind"], m["to"], m["fresh"]), ("shot_share", "window", "Rahul", True))
        m = screenshots.match("take a screenshot and share it with the design team")
        self.assertEqual(m["to"], "the design team")
        m = screenshots.match("send the last screenshot to mum@example.com")
        self.assertEqual((m["to"], m["fresh"]), ("mum@example.com", False))

    def test_annotate_copy_scroll(self):
        self.assertEqual(screenshots.match("annotate the last screenshot")["fresh"], False)
        m = screenshots.match("screenshot this area and annotate it")
        self.assertEqual((m["do"], m["fresh"], m["kind"]), ("shot_annotate", True, "area"))
        self.assertEqual(screenshots.match("copy the last screenshot")["do"], "shot_copy")
        for t in ("scrolling screenshot", "take a full page screenshot", "screenshot the whole page", "capture the full page"):
            self.assertEqual(screenshots.match(t), {"do": "scroll_shot"}, t)

    def test_plain_screenshots_stay_with_the_old_rule(self):
        self.assertIsNone(screenshots.match("take a screenshot"))
        self.assertEqual(quick.match("take a screenshot of the window")[1], {"do": "screenshot", "kind": "window"})
        self.assertEqual(quick.match("screenshot and send it to Sam")[1]["do"], "shot_share")


class QuickRun(TmpCase):
    def test_share_by_voice_asks_then_reports(self):
        p = self.shot()
        said, cards = [], []
        emit = lambda ev, d: (said if ev == "say" else cards).append(d)
        cfg = {"screenshots": {"targets": {"team": {"type": "webhook", "url": "https://h.example.com/u"}}}}
        asked = []
        with mock.patch.object(quick, "_config", return_value=cfg), \
                mock.patch.object(screenshots, "capture", return_value={"path": p}), \
                mock.patch.object(screenshots, "copy_image", return_value=True), \
                mock.patch.object(screenshots, "_post_file", return_value=(200, "")):
            quick.run({"do": "shot_share", "kind": "window", "to": "team", "fresh": True}, emit, lambda s: asked.append(s) or True)
            self.assertEqual(len(asked), 1)
            self.assertEqual(said[-1], "Sent to team")
            quick.run({"do": "shot_share", "kind": "window", "to": "team", "fresh": True}, emit, None)   # no confirm callback
            self.assertEqual(said[-1], "Not sent")

    def test_annotate_card_and_apply(self):
        p = self.shot()
        events = []
        emit = lambda ev, d: events.append((ev, d))
        with mock.patch.object(screenshots, "last_shot", return_value=p):
            quick.run({"do": "shot_annotate", "fresh": False}, emit)
        self.assertEqual(events[0], ("card", {"type": "shot", "path": p, "annotate": True}))
        events.clear()
        arg = json.dumps({"path": p, "ops": [{"t": "rect", "x1": 0, "y1": 0, "x2": 1, "y2": 1}]})
        with mock.patch.object(screenshots, "copy_image", return_value=True):
            quick.card_action("shot_annotate", arg, emit)
        self.assertEqual(events[0][1]["type"], "shot")
        self.assertIn("annotated", events[0][1]["path"])
        os.remove(events[0][1]["path"])

    def test_scroll_without_bridge_explains(self):
        out = quick.run({"do": "scroll_shot"}, lambda *a: None)
        self.assertIn("extension", out)

    def test_nothing_to_share(self):
        with mock.patch.object(screenshots, "last_shot", return_value=None):
            self.assertEqual(quick.run({"do": "shot_copy", "fresh": False}, lambda *a: None), "There is no screenshot yet")


class Daemon(unittest.TestCase):
    def test_fast_path_scroll_needs_the_bridge(self):
        import nimbusd
        up = nimbusd.fast_path("take a full page screenshot", mock.Mock(up=True))
        self.assertEqual(up[1], [{"do": "scroll_shot"}])
        down = nimbusd.fast_path("take a full page screenshot", mock.Mock(up=False))
        self.assertTrue(down is None or down[1] != [{"do": "scroll_shot"}])

    def test_websocket_unmask_matches_the_spec(self):
        # the daemon's Bridge reads frames in nimbus_bridge now (the old Bridge._frame is gone); same spec check on its unmask
        import nimbus_bridge
        data = bytes(range(256)) * 3 + b"xyz"
        mask = b"\x12\x34\x56\x78"
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
        self.assertEqual(nimbus_bridge.unmask(masked, mask), data)


if __name__ == "__main__":
    unittest.main()
