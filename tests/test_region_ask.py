import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import base64
import io
import json
import unittest
from unittest import mock

from PIL import Image

import region_ask as ra


def fake_screen(w=400, h=300):
    im = Image.new("RGB", (w, h), (10, 10, 10))
    for x in range(100, 200):
        for y in range(50, 120):
            im.putpixel((x, y), (250, 0, 0))
    return im


class Geometry(unittest.TestCase):
    def test_drag_any_direction(self):
        self.assertEqual(ra.Region.from_drag(200, 150, 100, 50), ra.Region(100, 50, 100, 100))

    def test_clamped_to_bounds(self):
        r = ra.Region.from_drag(-50, -20, 5000, 100, bounds=(0, 0, 1920, 1080))
        self.assertEqual(r, ra.Region(0, 0, 1920, 100))

    def test_click_is_not_a_selection(self):
        self.assertIsNone(ra.Region.from_drag(10, 10, 14, 200))

    def test_geo_roundtrip(self):
        r = ra.Region(-1920, 40, 300, 200)
        self.assertEqual(ra.Region.from_geo(r.geo()), r)
        with self.assertRaises(ValueError):
            ra.Region.from_geo("nonsense")


class Crop(unittest.TestCase):
    def test_crop_is_from_full_resolution(self):
        full = fake_screen()
        c = ra.crop_region(full, ra.Region(100, 50, 100, 70))
        self.assertEqual(c.size, (100, 70))
        self.assertEqual(c.getpixel((0, 0)), (250, 0, 0))
        self.assertEqual(c.getpixel((99, 69)), (250, 0, 0))

    def test_scaled_monitor_and_origin(self):
        full = Image.new("RGB", (800, 600))  # a 2x monitor whose layout origin is x=1000
        c = ra.crop_region(full, ra.Region(1100, 50, 100, 70), origin=(1000, 0), scale=2.0)
        self.assertEqual(c.size, (200, 140))

    def test_outside_screen_raises(self):
        with self.assertRaises(ValueError):
            ra.crop_region(fake_screen(), ra.Region(900, 900, 50, 50))

    def test_tiny_crop_enlarged_and_huge_capped(self):
        self.assertEqual(min(ra.prepare_crop(Image.new("RGB", (40, 100))).size), ra.VISION_MIN)
        self.assertEqual(max(ra.prepare_crop(Image.new("RGB", (6000, 1000))).size), ra.VISION_MAX)
        self.assertEqual(ra.prepare_crop(Image.new("RGB", (500, 400))).size, (500, 400))

    def test_encode_is_jpeg_base64(self):
        raw = base64.b64decode(ra.encode_jpeg(fake_screen()))
        self.assertEqual(Image.open(io.BytesIO(raw)).format, "JPEG")


class Router(unittest.TestCase):
    def test_intents(self):
        for text, kind in [("", "identify"), ("what is this", "identify"), ("translate this", "translate"),
                           ("translate this into French", "translate"), ("copy the text", "copy_text"),
                           ("explain this error", "explain_error"), ("what font is this", "font"),
                           ("describe this for me", "describe"), ("search the web for this", "search"),
                           ("is this a good price", "ask"), ("grab the text", "copy_text")]:
            self.assertEqual(ra.route_intent(text).kind, kind, text)

    def test_translate_language(self):
        self.assertEqual(ra.route_intent("translate this to spanish").lang, "Spanish")
        self.assertEqual(ra.route_intent("translate this").lang, "")

    def test_ocr_only_where_it_helps(self):
        self.assertTrue(ra.route_intent("copy the text").ocr)
        self.assertFalse(ra.route_intent("what is this").ocr)

    def test_triggers(self):
        self.assertEqual(ra.match_trigger("circle this"), "")
        self.assertEqual(ra.match_trigger("Nimbus, circle this and translate it"), "translate it")
        self.assertEqual(ra.match_trigger("select an area"), "")
        self.assertIsNone(ra.match_trigger("open Spotify"))
        self.assertIsNone(ra.match_trigger("what is this"))
        self.assertTrue(ra.wants_screen_description("describe my screen"))
        self.assertTrue(ra.wants_screen_description("Nimbus, describe the screen for me"))
        self.assertFalse(ra.wants_screen_description("describe this image"))


class Cards(unittest.TestCase):
    def test_chips(self):
        c = ra.build_card(ra.route_intent("what is this"), "A red box", "", "", "")
        self.assertEqual([x["what"] for x in c["chips"]],
                         ["region_copy", "region_translate", "region_search", "region_followup"])
        c = ra.build_card(ra.route_intent("copy"), "", "", "", "")
        self.assertEqual([x["what"] for x in c["chips"]], ["region_followup"])

    def test_copy_prefers_extracted_text(self):
        c = ra.build_card(ra.route_intent("translate"), "Hello", "Hola", "", "")
        self.assertEqual(c["copy"], "Hola")

    def test_description_text(self):
        spoken, items = ra.screen_description_text({"summary": "A browser.", "sections": [{"title": "Tab", "detail": "Mail."}],
                                                    "attention": ["An error dialog"]})
        self.assertIn("A browser.", spoken)
        self.assertIn("Needs your attention: An error dialog.", spoken)
        self.assertEqual(items, [{"title": "Tab", "detail": "Mail."}])

    def test_search_url_quotes(self):
        self.assertEqual(ra.search_url("a b&c"), "https://www.google.com/search?q=a+b%26c")


class EngineFlow(unittest.TestCase):
    def make(self, reply):
        self.events, self.calls, self.copied, self.opened = [], [], [], []

        def ask(system, content):
            self.calls.append((system, content))
            return reply

        eng = ra.Engine(lambda ev, d: self.events.append((ev, d)), ask, lambda: ra.encode_jpeg(fake_screen()),
                        self.opened.append, self.copied.append, "/tmp/nimbus-region-test",
                        grab=lambda r: ra.crop_region(fake_screen(), r), settle=0)
        return eng

    def ev(self, name):
        return [d for e, d in self.events if e == name]

    def test_only_the_crop_is_sent(self):
        eng = self.make({"answer": "A red rectangle", "query": "red rectangle"})
        with mock.patch.object(ra, "pick_region", return_value=ra.Region(100, 50, 100, 70)):
            eng.select_then_ask("what is this")
        system, content = self.calls[0]
        self.assertIs(system, ra.REGION_PROMPT)
        img = Image.open(io.BytesIO(base64.b64decode(content[0]["source"]["data"])))
        self.assertGreaterEqual(min(img.size), ra.VISION_MIN)   # the 100x70 crop, enlarged: never the 400x300 screen
        self.assertLess(img.size[0] * img.size[1], 400 * 300 * 4)
        self.assertEqual(self.ev("card")[0]["type"], "region")
        self.assertEqual(self.ev("say"), ["A red rectangle"])

    def test_no_question_waits_then_next_text_answers(self):
        eng = self.make({"answer": "ok"})
        with mock.patch.object(ra, "pick_region", return_value=ra.Region(100, 50, 100, 70)):
            eng.select_then_ask("")
        self.assertEqual(self.calls, [])
        self.assertTrue(self.ev("region_waiting"))
        self.assertTrue(eng.handle_text("what is this"))
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(eng.handle_text("what is this"))   # consumed

    def test_a_command_after_a_selection_is_not_its_question(self):
        eng = self.make({"answer": "ok"})
        with mock.patch.object(ra, "pick_region", return_value=ra.Region(100, 50, 100, 70)):
            eng.select_then_ask("")
        self.assertFalse(eng.handle_text("open Spotify"))
        self.assertEqual(self.calls, [])

    def test_cancelled_selection_does_nothing(self):
        eng = self.make({"answer": "x"})
        with mock.patch.object(ra, "pick_region", return_value=None):
            eng.select_then_ask("what is this")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.ev("exit")[0]["ok"], True)

    def test_copy_text_uses_ocr_without_a_model(self):
        eng = self.make({"answer": "unused"})
        with mock.patch.object(ra, "ocr_available", return_value=True), \
                mock.patch.object(ra, "ocr_text", return_value="line one\nline two"), \
                mock.patch.object(ra, "pick_region", return_value=ra.Region(100, 50, 100, 70)):
            eng.select_then_ask("copy the text")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.copied, ["line one\nline two"])

    def test_copy_text_falls_back_to_the_vision_model(self):
        eng = self.make({"answer": "Copied", "text": "from the model"})
        with mock.patch.object(ra, "ocr_available", return_value=False), \
                mock.patch.object(ra, "pick_region", return_value=ra.Region(100, 50, 100, 70)):
            eng.select_then_ask("copy the text")
        self.assertEqual(self.copied, ["from the model"])

    def test_chips(self):
        eng = self.make({"answer": "Bonjour", "text": "Hello", "query": "hello"})
        with mock.patch.object(ra, "pick_region", return_value=ra.Region(100, 50, 100, 70)):
            eng.select_then_ask("what is this")
        eng.card_action("region_search", None)
        self.assertEqual(self.opened, ["https://www.google.com/search?q=hello"])
        eng.card_action("region_copy", "Hello")
        self.assertEqual(self.copied, ["Hello"])
        eng.card_action("region_followup", None)
        self.assertTrue(eng.s.waiting())
        self.assertTrue(eng.handle_text("and the colour?"))   # same crop, no new capture

    def test_model_failure_is_reported(self):
        eng = self.make({})
        eng.ask = mock.Mock(side_effect=RuntimeError("down"))
        with mock.patch.object(ra, "pick_region", return_value=ra.Region(100, 50, 100, 70)):
            eng.select_then_ask("what is this")
        self.assertEqual(self.ev("exit")[-1]["ok"], False)

    def test_describe_screen_is_spoken(self):
        eng = self.make({"summary": "A terminal.", "sections": [], "attention": ["Build failed"]})
        self.assertTrue(eng.handle_text("describe my screen"))
        self.assertIs(self.calls[0][0], ra.DESCRIBE_PROMPT)
        self.assertIn("Build failed", self.ev("say")[0])
        self.assertEqual(self.ev("card")[0]["type"], "notes")

    def test_shell_picker_protocol(self):
        evs = []
        pk = ra.ShellPicker(lambda ev, d: evs.append((ev, d)))
        pk.start()
        pk.feed({"cmd": "region_shown"})
        pk.feed({"cmd": "region", "x": 10, "y": 20, "w": 300, "h": 200})
        self.assertEqual(pk.wait(), ra.Region(10, 20, 300, 200))
        self.assertEqual(evs[0][0], "region_select")

    def test_shell_picker_falls_back_to_slurp(self):
        pk = ra.ShellPicker(lambda *_: None)
        pk.start()
        with mock.patch.object(ra, "SHELL_ACK_SECONDS", 0.01), \
                mock.patch.object(ra, "select_with_slurp", return_value=ra.Region(1, 2, 30, 40)):
            self.assertEqual(pk.wait(), ra.Region(1, 2, 30, 40))


class Hooks(unittest.TestCase):
    def test_daemon_is_wired(self):
        import nimbusd
        d = mock.Mock()
        self.assertTrue(hasattr(nimbusd.Daemon, "region_engine"))
        self.assertIs(nimbusd.region_ask, ra)


if __name__ == "__main__":
    unittest.main()


class NamedTargetIsNotADrag(unittest.TestCase):
    """Owner report 2026-12-20: "Highlight freefall chat in Claude" opened the drag-a-region picker."""

    def test_named_target(self):
        import region_ask as R
        for t in ("Highlight free fall for Linux in Cloud Chat.", "Highlight freefall chat in Claude", "circle the send button"):
            self.assertIsNone(R.match_trigger(t), t)
        for t in ("circle this", "select an area", "highlight", "circle this and translate it"):
            self.assertIsNotNone(R.match_trigger(t), t)
