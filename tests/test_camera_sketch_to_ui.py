import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import glob
import json
import os
import re
import sys
import tempfile
import types
import unittest
from html.parser import HTMLParser
from unittest import mock

from camera import consent, kill, router
from camera import features as feat
from camera.broker import CameraBroker
from camera.fakes import FakeVision, synthetic_frame
from camera.features import sketch_to_ui as s
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

VOID = {"meta", "input", "br", "img", "link", "hr"}


class _Balance(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack, self.bad, self.tags = [], [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag not in VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            self.bad.append(tag)
        else:
            self.stack.pop()


def balanced(code):
    p = _Balance()
    p.feed(code)
    return not p.bad and not p.stack, p


def box(t, x, y, w, h, label=None, **kw):
    d = {"type": t, "x": x, "y": y, "w": w, "h": h, "label": label}
    d.update(kw)
    return d


LANDING = [box("header", 0, 0, 100, 10, "Acme Studio"), box("nav", 0, 10, 100, 5, "Home, Work, Contact"),
           box("hero", 0, 16, 100, 30, "We make films"), box("card-grid", 0, 48, 100, 30, "What we do", columns=3),
           box("footer", 0, 90, 100, 10, "(c) Acme")]
NESTED = [box("header", 0, 0, 100, 8, "Shop"),
          box("card-grid", 0, 10, 100, 70, "Products", children=[
              box("text", 0, 0, 50, 100, "Left card"),
              box("card-grid", 50, 0, 50, 100, "Right card", children=[box("image", 0, 0, 50, 100, "Photo A"),
                                                                       box("image", 50, 0, 50, 100, "Photo B")])]),
          box("footer", 0, 90, 100, 10, "Bye")]
OVERLAP = [box("text", 5, 30, 90, 20, "Second by order", ), box("text", 5, 30, 90, 20, "Third by order"),
           box("header", 0, 0, 100, 10, "Top"), box("button", 5, 31, 30, 10, "Later still")]
SPARSE = [box("hero", 0, 0, 100, 40), box("text", 0, 45, 100, 20), box("button", 0, 70, 40, 10), box("image", 50, 70, 50, 20),
          box("form", 0, 85, 100, 15), box("footer", 0, 95, 100, 5)]
FIXTURES = {"landing": LANDING, "nested": NESTED, "overlap": OVERLAP, "sparse": SPARSE}


def gen(name, style="plain"):
    return s.layout_to_html(s.regions_from_dicts(FIXTURES[name]), style)


class Generator(unittest.TestCase):
    def test_every_fixture_and_style_is_a_balanced_document(self):
        for name in FIXTURES:
            for style in ("plain", "tailwind", "nickflix"):
                code = gen(name, style)
                ok, p = balanced(code)
                self.assertTrue(ok, (name, style, p.bad, p.stack))
                self.assertTrue(code.startswith("<!DOCTYPE html>"))
                self.assertEqual(code, gen(name, style), "deterministic")

    def test_landing_uses_semantic_landmarks(self):
        ok, p = balanced(gen("landing"))
        for tag in ("header", "nav", "main", "section", "footer", "article", "h1", "h3"):
            self.assertIn(tag, p.tags)
        code = gen("landing")
        self.assertLess(code.index("<header"), code.index("<main"))
        self.assertLess(code.index("</main>"), code.index("<footer"))
        self.assertEqual(code.count("<article"), 3)
        self.assertEqual(code.count("<h1"), 1)
        self.assertIn("We make films", code)
        for link in ("Home", "Work", "Contact"):
            self.assertIn(f">{link}</a>", code)

    def test_nested_grid(self):
        code = gen("nested")
        # the outer grid has two cards; the right card holds an inner grid of two image cards
        self.assertEqual(code.count('class="cards"'), 2)
        self.assertEqual(code.count("<article"), 4)
        self.assertIn("Photo A", code)
        self.assertIn("Photo B", code)
        self.assertLess(code.index("Left card"), code.index("Right card"))
        self.assertIn("--cols:2", code)
        self.assertEqual(s.describe_regions(s.regions_from_dicts(NESTED)), ["header", "2-card grid", "footer"])

    def test_overlapping_boxes_are_resolved_by_sort_order(self):
        regs = s.regions_from_dicts(OVERLAP)
        rows = s.group_rows(regs)
        self.assertEqual([[r.label for r in row] for row in rows],
                         [["Top"], ["Second by order"], ["Third by order"], ["Later still"]])
        code = s.layout_to_html(regs)
        self.assertNotIn('class="row"', code)  # nothing is placed side by side
        self.assertLess(code.index("Second by order"), code.index("Third by order"))
        self.assertLess(code.index("Third by order"), code.index("Later still"))

    def test_side_by_side_boxes_share_a_row_with_proportional_columns(self):
        regs = s.regions_from_dicts([box("image", 0, 10, 30, 30, "Pic"), box("text", 30, 10, 70, 30, "Words")])
        code = s.layout_to_html(regs)
        self.assertIn("grid-template-columns:30fr 70fr", code)
        self.assertLess(code.index("Pic"), code.index("Words"))

    def test_unlabeled_regions_are_called_section(self):
        code = gen("sparse")
        self.assertGreaterEqual(code.count("Section"), 5)
        self.assertIn(">Section</h1>", code)  # the unlabeled hero
        self.assertIn(">Section</h2>", code)
        self.assertIn(">Section</a>", code)  # the unlabeled button
        self.assertIn("<p>Section</p>", code)  # the unlabeled footer
        self.assertIn('aria-label="Section"', code)

    def test_form_fields_come_from_the_label(self):
        code = s.layout_to_html(s.regions_from_dicts([box("form", 0, 0, 100, 40, "Name, Email, Your message")]))
        self.assertEqual(code.count("<input"), 2)
        self.assertEqual(code.count("<textarea"), 1)
        self.assertIn('type="email"', code)
        self.assertIn('type="submit"', code)

    def test_labels_are_html_escaped_everywhere(self):
        evil = "<script>alert(1)</script>"
        regs = s.regions_from_dicts([
            box("header", 0, 0, 100, 10, evil), box("nav", 0, 10, 100, 5, evil + ", \"x\""), box("hero", 0, 15, 100, 20, evil),
            box("card-grid", 0, 40, 100, 20, evil, children=[box("text", 0, 0, 100, 100, evil)]),
            box("form", 0, 60, 100, 20, evil + ", b\"onfocus=\"x"), box("image", 0, 80, 50, 10, evil),
            box("button", 50, 80, 50, 10, evil), box("footer", 0, 95, 100, 5, evil)])
        for style in ("plain", "tailwind", "nickflix"):
            code = s.layout_to_html(regs, style)
            self.assertNotIn("<script>alert", code)
            self.assertNotIn('onfocus="x', code)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", code)
            self.assertTrue(balanced(code)[0], style)
            only = [t for t in balanced(code)[1].tags if t == "script"]
            self.assertEqual(len(only), 1 if style == "tailwind" else 0, "only the Tailwind CDN tag is a script")

    def test_styles(self):
        self.assertIn("<style>", gen("landing", "plain"))
        self.assertNotIn("tailwindcss", gen("landing", "plain"))
        tw = gen("landing", "tailwind")
        self.assertIn("cdn.tailwindcss.com", tw)
        self.assertNotIn("<style>", tw)
        self.assertIn("max-w-6xl", tw)
        nf = gen("landing", "nickflix")
        self.assertIn("#b31212", nf)
        self.assertIn("#faf7f6", nf)
        self.assertEqual(s.parse_style("turn this sketch into a page in Tailwind"), "tailwind")
        self.assertEqual(s.parse_style("sketch to html in plain CSS"), "plain")
        self.assertEqual(s.parse_style("make this into a website for the NickFlix theme"), "nickflix")
        self.assertEqual(s.parse_style("build this wireframe"), "plain")

    def test_title_comes_from_the_header(self):
        self.assertIn("<title>Acme Studio</title>", gen("landing"))
        self.assertIn("<title>Sketch page</title>", gen("sparse"))


class Parsing(unittest.TestCase):
    def test_accepts_fences_prose_and_a_bare_list(self):
        body = {"regions": [box("header", 0, 0, 100, 10, "Hi")]}
        for text in (json.dumps(body), "```json\n" + json.dumps(body) + "\n```", "Sure! Here it is:\n" + json.dumps(body) + "\nDone.",
                     json.dumps(body["regions"]), "<think>hmm</think>" + json.dumps(body)):
            regs = s.parse_layout(text)
            self.assertEqual([r.type for r in regs], ["header"], text)

    def test_cleans_types_boxes_and_labels(self):
        regs = s.parse_layout(json.dumps({"regions": [
            {"type": "Navbar", "x": "5%", "y": -3, "w": 200, "h": 4, "label": "  a \n b  "},
            {"type": "weird", "bbox": [10, 10, 20, 20], "label": "null"},
            {"type": "hero", "x": 1, "y": 1, "w": 0, "h": 5}, "junk"]}))
        self.assertEqual([r.type for r in regs], ["nav", "text"])
        self.assertEqual((regs[0].x, regs[0].y, regs[0].w), (5.0, 0.0, 95.0))
        self.assertEqual(regs[0].label, "a b")
        self.assertIsNone(regs[1].label)

    def test_malformed_replies_give_none(self):
        for text in ("", "I cannot see a sketch", "{\"regions\": [", "{\"regions\": []}", "[1, 2, 3]", "{\"regions\": [{\"type\": \"hero\"}]}",
                     "{'regions': 'nope'}"):
            self.assertIsNone(s.parse_layout(text), text)

    def test_region_count_is_capped(self):
        regs = s.parse_layout(json.dumps([box("text", 0, i, 10, 1, f"r{i}") for i in range(90)]))
        self.assertEqual(len(regs), s.MAX_REGIONS)


class Deskew(unittest.TestCase):
    def setUp(self):
        self.img = synthetic_frame("text")

    def test_without_docscan_the_whole_frame_is_used(self):
        with mock.patch.dict(sys.modules, {"camera.docscan_cv": None}):
            self.assertIs(s.deskew(self.img), self.img)

    def test_uses_docscan_when_it_exists(self):
        flat = synthetic_frame("blank", 100, 100)
        fake = types.SimpleNamespace(deskew=lambda im: flat)
        with mock.patch.dict(sys.modules, {"camera.docscan_cv": fake}):
            self.assertIs(s.deskew(self.img), flat)

    def test_a_failing_scan_falls_back_to_the_frame(self):
        def boom(im):
            raise RuntimeError("no page found")
        with mock.patch.dict(sys.modules, {"camera.docscan_cv": types.SimpleNamespace(deskew=boom)}):
            self.assertIs(s.deskew(self.img), self.img)


class Feature(CamCase):
    def setUp(self):
        super().setUp()
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = home.name
        env = mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home})
        env.start()
        self.addCleanup(env.stop)
        saved_reg, saved_env = dict(feat.registry), dict(router._env)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved_reg), router._env.update(saved_env)))
        feat.registry.clear()
        feat.register_feature(s.SPEC)
        s._pending.clear()
        self.addCleanup(s._pending.clear)
        self.out = []
        router._env.update(emit=lambda ev, d: self.out.append((ev, d)), confirm=None, vision=None)
        self.broker = CameraBroker(capture_factory=self.factory, emit=lambda ev, d: self.events.append((ev, d)), threaded=True)
        self.addCleanup(self.broker.shutdown)
        router._env["broker"] = self.broker

    def say(self, text, vision, grant=True):
        if grant:
            consent.grant(s.FEATURE_ID)
        router._env["vision"] = vision
        return router.route(text, sync=True)

    def cards(self):
        return [d for ev, d in self.out if ev == "card"]

    def said(self):
        return [d for ev, d in self.out if ev == "say"]

    def test_phrases(self):
        for text in ("turn this sketch into a page", "Turn this sketch into a page in Tailwind", "build this wireframe", "sketch to html",
                     "make this into a website", "make this into a website for the NickFlix theme", "convert this wireframe to html",
                     "turn that drawing into a website", "hey nimbus build this sketch"):
            hit = feat.match_phrase(text)
            self.assertIsNotNone(hit, text)
            self.assertEqual(hit[0].id, s.FEATURE_ID)
        for text in ("make this louder", "turn this off", "build the project", "what is a wireframe"):
            self.assertIsNone(feat.match_phrase(text), text)

    def test_the_whole_flow_gives_a_card(self):
        vision = FakeVision([json.dumps({"regions": LANDING})])
        self.assertTrue(self.say("turn this sketch into a page in Tailwind", vision))
        (card,) = self.cards()
        self.assertEqual((card["type"], card["icon"], card["style"]), ("sketch", "web", "tailwind"))
        self.assertEqual(card["regions"], ["header", "nav", "hero", "3-card grid", "footer"])
        self.assertEqual(card["footnote"], "Camera used for 2 s, nothing saved")
        self.assertIn("cdn.tailwindcss.com", card["code"])
        self.assertTrue(balanced(card["code"])[0])
        self.assertEqual(len(vision.calls), 1)
        self.assertEqual(vision.calls[0][2], s.FEATURE_ID)
        self.assertEqual(self.factory_calls, 1)
        self.assertFalse(self.camera_events()[-1]["active"], "the camera closes when the job is done")
        self.assertEqual(os.listdir(self.home), [], "nothing is written")

    def test_unreadable_layout_is_a_calm_message(self):
        for reply in ("this is a picture of a cat", "{\"regions\": [{\"type\":", "{}"):
            self.out.clear()
            self.say("sketch to html", FakeVision([reply]))
            self.assertEqual([c["type"] for c in self.cards()], ["info"])
            self.assertIn("I could not read the layout", self.cards()[0]["text"])
            self.assertIn("I could not read the layout", self.said()[0])
            self.assertEqual(s._pending, {})
        self.assertEqual(os.listdir(self.home), [])

    def test_off_by_default_and_the_kill_switch_keeps_the_camera_shut(self):
        vision = FakeVision([json.dumps(LANDING)])
        self.assertTrue(self.say("build this wireframe", vision, grant=False))
        self.assertEqual((self.factory_calls, vision.calls), (0, []))
        self.assertIn("Settings", self.cards()[-1]["text"])
        consent.grant(s.FEATURE_ID)
        kill.trip("test")
        self.out.clear()
        self.say("build this wireframe", vision)
        self.assertEqual((self.factory_calls, vision.calls), (0, []))
        self.assertIn("switched off", self.cards()[-1]["text"])

    def test_no_picture_is_reported(self):
        class Empty:
            def frame(self, timeout_s=0.0):
                return None

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        ctx = types.SimpleNamespace(broker=types.SimpleNamespace(lease=lambda *a, **k: Empty()), vision=FakeVision(["x"]),
                                    say=lambda t: self.out.append(("say", t)), card=lambda c: self.out.append(("card", c)),
                                    status=lambda t: None)
        res = s.run(ctx, "sketch to html")
        self.assertFalse(res.ok)
        self.assertEqual(ctx.vision.calls, [])

    def test_vision_prompt_asks_for_the_nine_region_types(self):
        vision = FakeVision([json.dumps(LANDING)])
        self.say("sketch to html", vision)
        for t in s.TYPES:
            self.assertIn(t, s.LAYOUT_PROMPT)

    # ---- the buttons
    def card_for(self, style_text="sketch to html"):
        self.say(style_text, FakeVision([json.dumps(LANDING)]))
        self.out.clear()
        return next(iter(s._pending))

    @staticmethod
    def read(path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def files(self):
        return sorted(glob.glob(os.path.join(self.home, "**", "*"), recursive=True))

    def act(self, what, sid, **kw):
        self.out.clear()
        return s.handle_card_action(what, sid, lambda ev, d: self.out.append((ev, d)), **kw)

    def test_save_asks_first_and_writes_one_file(self):
        sid = self.card_for()
        self.assertTrue(self.act("sketch_save", sid, now=1_800_000_000))
        (confirm,) = self.cards()
        self.assertTrue(confirm["confirm"]["path"].startswith("~/Projects/sketch-"))
        self.assertTrue(confirm["confirm"]["path"].endswith("/index.html"))
        self.assertEqual(self.files(), [], "asking writes nothing")
        self.act("sketch_save_ok", sid, now=1_800_000_000)
        written = [f for f in self.files() if os.path.isfile(f)]
        self.assertEqual(len(written), 1)
        self.assertTrue(written[0].startswith(os.path.join(self.home, "Projects", "sketch-")))
        self.assertEqual(os.path.basename(written[0]), "index.html")
        self.assertEqual(self.read(written[0]), s._pending[sid]["code"])
        self.assertIn("Saved to ~/Projects/sketch-", self.said()[0])
        self.assertIsNone(self.cards()[-1].get("confirm"))

    def test_cancel_and_unconfirmed_ok_write_nothing(self):
        sid = self.card_for()
        self.act("sketch_save_ok", sid)  # never asked
        self.assertEqual(self.files(), [])
        self.act("sketch_save", sid)
        self.act("sketch_save_cancel", sid)
        self.assertEqual(self.files(), [])
        self.act("sketch_save_ok", sid)  # the ask was cancelled
        self.assertEqual(self.files(), [])
        self.assertEqual(self.said(), ["Press Save as first."])

    def test_card_names_the_folder_and_its_save_is_the_yes(self):          # r31-design-3: one beat, "Save to ~/Projects/sketch-...?"
        self.say("sketch to html", FakeVision([json.dumps(LANDING)]))
        card = self.cards()[-1]
        self.assertTrue(card["save_to"].startswith("~/Projects/sketch-"), card["save_to"])
        sid = next(iter(s._pending))
        self.act("sketch_save_here", sid)                                   # the card's own Save: no second question
        written = [f for f in self.files() if f.endswith("index.html")]
        self.assertEqual(len(written), 1)
        self.assertEqual("~" + written[0][len(self.home):-len("/index.html")], card["save_to"], "it saves where the card said")
        self.assertTrue(self.cards()[-1]["saved"].endswith("/index.html"))
        self.assertNotIn("save_to", self.cards()[-1])

    def test_save_here_for_a_gone_sketch_writes_nothing(self):
        self.act("sketch_save_here", "nope")
        self.assertEqual(self.files(), [])

    def test_saving_twice_never_overwrites(self):
        sid = self.card_for()
        for _ in range(2):
            self.act("sketch_save", sid, now=1_800_000_000)
            self.act("sketch_save_ok", sid, now=1_800_000_000)
        self.assertEqual(len([f for f in self.files() if os.path.isfile(f)]), 2)

    def test_unknown_card_and_foreign_actions(self):
        self.assertTrue(self.act("sketch_save", "nope"))
        self.assertIn("gone", self.said()[0])
        self.assertFalse(s.handle_card_action("copy", "x", lambda *a: None))
        self.assertEqual(self.files(), [])

    def test_preview_opens_a_temp_file_not_the_projects_folder(self):
        sid = self.card_for()
        opened = []
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        timers = []

        class FakeTimer:
            def __init__(self, delay, fn):
                self.delay, self.fn, self.daemon = delay, fn, False
                timers.append(self)

            def start(self):
                pass
        with mock.patch.object(tempfile, "tempdir", other.name), mock.patch.object(s.threading, "Timer", FakeTimer):
            self.act("sketch_preview", sid, opener=opened.append)
        (url,) = opened
        self.assertTrue(url.startswith("file://"))
        path = url[len("file://"):]
        if re.match(r"^/[A-Za-z]:", path):   # file:///C:/x/y.html on Windows
            path = path[1:]
        self.assertTrue(path.startswith(other.name))
        self.assertEqual(self.read(path), s._pending[sid]["code"])
        self.assertEqual(self.files(), [], "nothing lands in the user's home")
        self.assertEqual(timers[0].delay, s.PREVIEW_TTL_S)
        timers[0].fn()  # the clean-up
        self.assertFalse(os.path.exists(path))

    def test_preview_after_save_opens_the_saved_file(self):
        sid = self.card_for()
        self.act("sketch_save", sid)
        self.act("sketch_save_ok", sid)
        opened = []
        self.act("sketch_preview", sid, opener=opened.append)
        self.assertEqual(len(opened), 1)
        self.assertIn("/Projects/sketch-", opened[0])
        self.assertEqual(len([f for f in self.files() if os.path.isfile(f)]), 1)

    def test_pending_store_is_bounded(self):
        ids = [s._remember(f"<p>{i}</p>", [], "plain") for i in range(20)]
        self.assertLessEqual(len(s._pending), 8)
        self.assertIn(ids[-1], s._pending)


if __name__ == "__main__":
    unittest.main()
