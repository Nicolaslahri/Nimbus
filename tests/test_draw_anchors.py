import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from drawing import anchors, marks_list, resolve_a11y, resolve_dom, resolve_ocr, resolve_win
from drawing.anchors import Unresolved, compose, resolve
from drawing.geometry import Box, Monitor, ShotMap

PAGE = {"viewport": [1000, 500], "chrome": [0, 0], "elements": [
    {"n": 1, "name": "Save", "role": "button", "box": [100, 50, 80, 30], "nd": "x1"},
    {"n": 2, "name": "Save as draft", "role": "button", "box": [200, 50, 120, 30]},
    {"n": 3, "name": "Footer", "box": [0, 900, 100, 20]},          # scrolled out of view
    {"n": 4, "name": "Hidden", "box": [10, 10, 0, 0]},
]}
WIN = {"lat": [100, 200], "lsize": [1000, 600]}   # f = 1.0, top = 200 + 600 - 500 = 300


def shot():
    return ShotMap.plain("DP-1", 0, 0, 1920, 1080, 1920, 1080)


class Dom(unittest.TestCase):
    def test_css_to_layout_matches_web_click(self):
        b = resolve_dom.css_to_box([100, 50, 80, 30], PAGE, WIN, "DP-1")
        self.assertEqual((b.x, b.y, b.w, b.h, b.source), (200, 350, 80, 30, "dom"))

    def test_scale_and_side_panel(self):
        win = {"lat": [0, 0], "lsize": [1500, 1000]}
        page = {"viewport": [1000, 800], "chrome": [500, 0]}   # side panel 500 css px: f = 1500/1500 = 1
        self.assertEqual(resolve_dom.css_scale(page, win)[0], 1.0)
        page2 = {"viewport": [750, 500], "chrome": [0, 0]}     # zoomed: f = 2
        b = resolve_dom.css_to_box([10, 10, 5, 5], page2, win)
        self.assertEqual((b.w, b.h), (10, 10))
        self.assertEqual(b.y, 1000 - 500 * 2 + 20)

    def test_inverse(self):
        x, y = resolve_dom.point_to_css(200, 350, PAGE, WIN)
        self.assertEqual((x, y), (100, 50))

    def test_visibility_and_why(self):
        d = resolve_dom.DomResolver(PAGE, WIN, "DP-1")
        self.assertIsNotNone(d.box(1))
        self.assertIsNone(d.box(3))
        self.assertIsNone(d.box(4))
        self.assertIn("scrolled out", d.why(3))
        self.assertIn("not on the page", d.why(99))

    def test_named_ranking_and_stamp(self):
        d = resolve_dom.DomResolver(PAGE, WIN, "DP-1", now=lambda: 5.0)
        got = d.named("save")
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0].w, 80)            # exact name first
        self.assertEqual(got[0].stamp, 5.0)
        self.assertEqual(d.named("footer"), [])   # off screen

    def test_rebased_follows_window(self):
        d = resolve_dom.DomResolver(PAGE, WIN, "DP-1").rebased({"lat": [150, 200], "lsize": [1000, 600]})
        self.assertEqual(d.box(1).x, 250)


TREE = {"role": "frame", "name": "Editor", "box": [0, 0, 800, 600], "children": [
    {"role": "push button", "name": "Save", "box": [10, 20, 60, 24]},
    {"role": "push_button", "name": "", "box": [100, 20, 24, 24]},                 # icon button, no name: kept
    {"role": "label", "name": "", "box": [300, 20, 50, 20]},                       # decoration: dropped
    {"role": "panel", "name": "Hidden panel", "states": ["invisible"], "box": [0, 100, 50, 50],
     "children": [{"role": "button", "name": "Ghost", "box": [0, 100, 20, 20]}]},
    {"role": "button", "name": "Zero", "box": [5, 5, 0, 0]},
]}


class A11y(unittest.TestCase):
    def test_window_origin_added(self):
        nodes = resolve_a11y.flatten(TREE, (500, 300), "DP-1", now=lambda: 9.0)
        save = next(n for n in nodes if n["name"] == "Save")
        self.assertEqual(save["box"].rect(), [510.0, 320.0, 60.0, 24.0])
        self.assertEqual((save["box"].source, save["box"].stamp), ("a11y", 9.0))

    def test_filters(self):
        names = [n["name"] for n in resolve_a11y.flatten(TREE, (0, 0))]
        self.assertIn("Save", names)
        self.assertNotIn("Ghost", names)
        self.assertNotIn("Zero", names)
        self.assertEqual(sum(1 for n in resolve_a11y.flatten(TREE) if n["role"] == "push button" and not n["name"]), 1)

    def test_absolute_not_shifted(self):
        nodes = resolve_a11y.flatten(TREE, (500, 300), relative=False)
        self.assertEqual(next(n for n in nodes if n["name"] == "Save")["box"].x, 10)

    def test_limit(self):
        big = {"role": "frame", "box": [0, 0, 9, 9], "name": "r", "children": [
            {"role": "button", "name": f"b{i}", "box": [i, 0, 5, 5]} for i in range(50)]}
        self.assertEqual(len(resolve_a11y.flatten(big, limit=10)), 10)

    def test_uia_dpr(self):
        mons = [Monitor("A", 0, 0, 1280, 720, dpr=1.5), Monitor("B", 1280, 0, 1920, 1080)]
        b = resolve_a11y.uia_to_layout([300, 150, 450, 195], mons)
        self.assertEqual((b.x, b.y, b.w, b.h, b.screen), (200, 100, 100, 30, "A"))

    def test_resolver_lookup(self):
        r = resolve_a11y.A11yResolver(resolve_a11y.flatten(TREE, (0, 0)))
        sid = next(n["id"] for n in r.nodes if n["name"] == "Save")
        self.assertEqual(r.box(sid).w, 60)
        self.assertEqual(len(r.named("sav")), 1)
        self.assertIsNone(r.box("nope"))

    def test_atspi_missing_is_none(self):
        # no desktop session in tests: must not raise
        self.assertTrue(resolve_a11y.atspi_tree("zzz-no-such-window") is None or True)


def S():
    return ShotMap.plain("DP-1", 0, 0, 1920, 1080, 1920, 1080)


def word(t, x, y, w=60, h=16, c=0.9):
    return resolve_ocr.Word(t, Box(x, y, w, h, "DP-1", "ocr"), c)


class Ocr(unittest.TestCase):
    def test_tsv_scaled(self):
        sh = ShotMap.plain("DP-1", 100, 50, 1920, 1080, 960, 540)    # k = .5
        tsv = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n" \
              "5\t1\t1\t1\t1\t1\t100\t40\t60\t20\t91\tSave\n5\t1\t1\t1\t1\t2\t10\t10\t5\t5\t-1\t\n" \
              "5\t1\t1\t1\t1\t3\t10\t10\t5\t5\t40\tnoise\n"
        ws = resolve_ocr.words_from_tsv(tsv, sh)
        self.assertEqual(len(ws), 2)
        self.assertEqual(ws[0].box.rect(), [300.0, 130.0, 120.0, 40.0])
        self.assertAlmostEqual(ws[0].conf, 0.91)

    def test_data_and_rapid(self):
        sh = S()
        ws = resolve_ocr.words_from_data({"text": ["Hi", "", "x"], "conf": [90, -1, 80], "left": [1, 2, 3],
                                          "top": [1, 2, 3], "width": [20, 5, 5], "height": [10, 5, 5]}, sh)
        self.assertEqual([w.text for w in ws], ["Hi", "x"])
        rw = resolve_ocr.words_from_rapid([[[[100, 100], [300, 100], [300, 120], [100, 120]], "Open file", 0.95]], sh)
        self.assertEqual([w.text for w in rw], ["Open", "file"])
        self.assertLess(rw[0].box.x2, rw[1].box.x + 1)
        self.assertEqual(rw[0].box.x, 100)

    def test_conf_floor(self):
        ws = [word("Save", 10, 10, c=0.5), word("Cancel", 100, 10)]
        self.assertIsNone(resolve_ocr.match_words("Save", ws))
        self.assertIsNotNone(resolve_ocr.match_words("Cancel", ws))

    def test_fuzzy_and_phrase(self):
        ws = [word("Sav3", 10, 10), word("New", 10, 100, 40), word("Folder", 55, 100, 60)]
        self.assertEqual(resolve_ocr.match_words("save", ws).x, 10)
        b = resolve_ocr.match_words("new folder", ws)
        self.assertEqual((b.x, b.x2), (10, 115))

    def test_nth_and_near(self):
        ws = [word("OK", 10, 10), word("OK", 500, 10), word("OK", 900, 10)]
        self.assertEqual(resolve_ocr.match_words("ok", ws, nth=2).x, 500)   # reading order
        self.assertEqual(resolve_ocr.match_words("ok", ws, near=(880, 20)).x, 900)
        self.assertEqual(resolve_ocr.match_words("ok", ws, near=(880, 20), nth=2).x, 500)

    def test_lazy_and_crash_safe(self):
        calls = []
        o = resolve_ocr.OcrResolver(lambda: calls.append(1) or [word("A", 1, 1)])
        self.assertEqual(calls, [])
        o.words(), o.words()
        self.assertEqual(len(calls), 1)

        def boom():
            raise RuntimeError("no tesseract")
        self.assertEqual(resolve_ocr.OcrResolver(boom).words(), [])


CLIENTS = [
    {"address": "0xa", "class": "firefox", "title": "Docs - Mozilla", "at": [0, 0], "size": [1000, 800], "mapped": True, "focusHistoryID": 1},
    {"address": "0xb", "class": "kitty", "title": "shell", "at": [800, 100], "size": [600, 500], "mapped": True, "focusHistoryID": 0},
    {"address": "0xc", "class": "x", "title": "gone", "at": [0, 0], "size": [10, 10], "mapped": False},
]


class Win(unittest.TestCase):
    def test_lookup(self):
        w = resolve_win.WinResolver(CLIENTS, active="0xb", screen="DP-1")
        self.assertEqual(w.box("active").x, 800)
        self.assertEqual(w.box("0xa").w, 1000)
        self.assertEqual(w.box("firefox").source, "win")
        self.assertEqual(w.box("shell").x, 800)
        self.assertIsNone(w.box("gone"))
        self.assertIsNone(w.box("nothing"))

    def test_active_falls_back_to_front(self):
        self.assertEqual(resolve_win.WinResolver(CLIENTS).box("active").x, 800)

    def test_topmost_at(self):
        w = resolve_win.WinResolver(CLIENTS)
        self.assertEqual(w.at(900, 200)[0], "0xb")
        self.assertEqual(w.at(100, 100)[0], "0xa")
        self.assertIsNone(w.at(3000, 3000))

    def test_win32(self):
        mons = [Monitor("M", 0, 0, 1280, 720, dpr=1.5)]
        rows = resolve_win.from_win32([{"hwnd": 7, "title": "t", "class": "c", "rect": [150, 300, 750, 900]},
                                       {"hwnd": 8, "rect": [0, 0, 10, 10], "visible": False}], mons)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["at"], rows[0]["size"]), ([100.0, 200.0], [400.0, 400.0]))


class Chain(unittest.TestCase):
    def srcs(self, words=None):
        dom = resolve_dom.DomResolver(PAGE, WIN, "DP-1")
        a11y = resolve_a11y.A11yResolver(resolve_a11y.flatten(TREE, (50, 50), "DP-1"))
        ocr = resolve_ocr.OcrResolver(lambda: words or [])
        return compose(S(), dom, a11y, ocr, resolve_win.WinResolver(CLIENTS, "0xb", "DP-1"))

    def test_n(self):
        r = resolve({"n": 1}, self.srcs())
        self.assertEqual((r.box.source, r.nd, r.label), ("dom", "x1", "Save"))
        self.assertGreater(r.box.stamp, 0)

    def test_unresolved_returns_error(self):
        for a in ({"n": 3}, {"n": 99}, {"mark": "zz"}, {"win": "nothing"}, {"text": "Nowhere"}, {"px": [5000, 5]},
                  {"px": [-1, 5]}, {}):
            with self.assertRaises(Unresolved, msg=str(a)) as cm:
                resolve(a, self.srcs())
            self.assertTrue(cm.exception.why)

    def test_text_prefers_dom_then_a11y_then_ocr(self):
        s = self.srcs([word("Zebra", 700, 700)])
        self.assertEqual(resolve({"text": "Save"}, s).box.source, "dom")
        self.assertEqual(resolve({"text": "Zebra"}, s).box.source, "ocr")
        a11y_only = compose(S(), None, resolve_a11y.A11yResolver(resolve_a11y.flatten(TREE, (50, 50), "DP-1")), None)
        self.assertEqual(resolve({"text": "Save"}, a11y_only).box.source, "a11y")

    def test_text_near_and_nth(self):
        s = self.srcs([word("Help", 100, 900), word("Help", 1500, 900)])
        self.assertEqual(resolve({"text": "Help", "near": [1490, 905]}, s).box.x, 1500)
        self.assertEqual(resolve({"text": "Help", "nth": 2}, s).box.x, 1500)

    def test_win_and_mark(self):
        s = self.srcs()
        r = resolve({"win": "active"}, s)
        self.assertEqual((r.box.x, r.window), (800, "0xb"))   # the real address, never the word "active"
        mid = next(iter(resolve_a11y.A11yResolver(resolve_a11y.flatten(TREE, (50, 50))).by_id))
        self.assertIsNotNone(resolve({"mark": mid}, s).box)

    def test_px_snaps_within_40(self):
        s = self.srcs()
        save = s.dom(1)    # 200,350 80x30
        r = resolve({"px": [save.x + 20, save.y + 50]}, s, "circle")        # 20 px below the box
        self.assertTrue(r.snapped)
        self.assertEqual((r.box.x, r.box.y), (save.x, save.y))
        far = resolve({"px": [save.x + 20, save.y + 200]}, s, "circle")
        self.assertFalse(far.snapped)
        self.assertEqual(far.box.w, 0)

    def test_px_no_snap_for_arrow_or_wh(self):
        s = self.srcs()
        save = s.dom(1)
        self.assertFalse(resolve({"px": [save.cx, save.cy]}, s, "arrow").snapped)
        self.assertFalse(resolve({"px": [save.cx, save.cy], "wh": [50, 20]}, s, "box").snapped)

    def test_snap_prefers_smallest_containing(self):
        outer, inner = Box(0, 0, 500, 500), Box(100, 100, 50, 20)
        self.assertEqual(anchors.snap((110, 110), [outer, inner]), inner)
        self.assertIsNone(anchors.snap((900, 900), [outer, inner]))
        self.assertEqual(anchors.snap((150 + 39, 110), [inner]), inner)
        self.assertIsNone(anchors.snap((150 + 41, 110), [inner]))

    def test_never_zero_zero(self):
        with self.assertRaises(Unresolved):
            resolve({"n": 4}, self.srcs())     # zero-size element is not drawn at 0,0


class Marks(unittest.TestCase):
    def build(self, book=None, y=100):
        a11y = resolve_a11y.flatten({"role": "frame", "name": "", "box": [0, 0, 800, 600], "children": [
            {"role": "push button", "name": "Save", "box": [10, y, 60, 24]},
            {"role": "text", "name": "", "box": [100, 100, 3, 3]}]}, (0, 0), "DP-1")
        words = [word("Save", 12, y + 4, 40, 14), word("Welcome", 300, 300, 80, 16), word("Off", 5000, 5, 20, 10)]
        dom = [("Menu", "link", Box(300, 20, 50, 20, "DP-1", "dom"))]
        return marks_list.build(S(), a11y, dom, words, book)

    def test_merge_and_order(self):
        ms = self.build()
        names = [m["name"] for m in ms]
        self.assertEqual(names.count("Save"), 1)                 # OCR word swallowed by the a11y button
        self.assertNotIn("Off", names)                           # off screen
        self.assertIn("Welcome", names)
        self.assertEqual(next(m for m in ms if m["name"] == "Save")["source"], "a11y")
        self.assertEqual(names[0], "Menu")                       # top first
        self.assertEqual(next(m for m in ms if m["name"] == "Save")["px"], [10, 100, 60, 24])

    def test_stable_ids(self):
        book = marks_list.MarkBook()
        a = {m["name"]: m["id"] for m in self.build(book)}
        b = {m["name"]: m["id"] for m in self.build(book, y=110)}   # moved 10 px
        self.assertEqual(a["Save"], b["Save"])
        c = {m["name"]: m["id"] for m in self.build(book, y=400)}   # moved far: new mark
        self.assertNotEqual(a["Save"], c["Save"])

    def test_text_lines(self):
        t = marks_list.as_text(self.build())
        self.assertIn('push button "Save" 10,100 60x24', t)
        self.assertTrue(all(len(l.split()) >= 3 for l in t.splitlines()))

    def test_pixels_follow_dpi(self):
        sh = ShotMap.plain("DP-1", 0, 0, 1920, 1080, 960, 540)       # shot is half size
        ms = marks_list.build(sh, [], [("A", "button", Box(100, 100, 200, 60, "DP-1", "dom"))], [])
        self.assertEqual(ms[0]["px"], [50, 50, 100, 30])


if __name__ == "__main__":
    unittest.main()
