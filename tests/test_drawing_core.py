import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import math
import unittest

from drawing import anchors, commands, geometry, layout, pen, schema, tokens
from drawing.anchors import Sources, Unresolved, Word
from drawing.engine import DrawEngine
from drawing.follow import FollowSources, FollowTracker
from drawing.geometry import Box, Monitor, ShotMap
from drawing.store import DrawStore


def shot(x=0, y=0, w=1920, h=1080, iw=1280, ih=720, name="DP-1"):
    return ShotMap.plain(name, x, y, w, h, iw, ih)


def make_engine(sources=None, mons=None, now=None):
    events = []
    sh = shot()
    src = sources or Sources(shot=sh)
    eng = DrawEngine(lambda ev, d: events.append((ev, d)), lambda: src, lambda: mons or [Monitor("DP-1", 0, 0, 1920, 1080)],
                     now=now or (lambda: 1000.0))
    return eng, events, src


class Schema(unittest.TestCase):
    def test_v1_shapes_upgrade(self):
        sp, er = schema.normalize({"do": "draw", "shape": "circle", "x": 100, "y": 50, "r": 30})
        self.assertEqual(er, [])
        self.assertEqual(sp[0]["at"]["px"], [100.0, 50.0])
        self.assertEqual(sp[0]["radius_px"], 30.0)
        sp, _ = schema.normalize({"do": "draw", "shape": "box", "x": 10, "y": 20, "w": 100, "h": 40, "fill": True})
        self.assertEqual(sp[0]["at"]["wh"], [100.0, 40.0])
        self.assertAlmostEqual(sp[0]["fill"], 0.22)
        sp, _ = schema.normalize({"do": "draw", "shape": "arrow", "x": 1, "y": 2, "x2": 30, "y2": 40, "text": "here"})
        self.assertEqual(sp[0]["to"]["px"], [30.0, 40.0])

    def test_batch_keeps_good_shapes(self):
        sp, er = schema.normalize({"do": "draw", "group": "g", "shapes": [
            {"shape": "badge", "at": {"mark": "m1"}, "num": 1, "step": 1}, {"shape": "nope", "at": {"n": 1}}]})
        self.assertEqual(len(sp), 1)
        self.assertEqual(sp[0]["group"], "g")
        self.assertEqual(len(er), 1)

    def test_errors(self):
        for bad in ({"shape": "arrow", "at": {"n": 1}}, {"shape": "callout", "at": {"n": 1}}, {"shape": "circle"},
                    {"shape": "ink", "points": [[1, 2]]}, {"shape": "box", "at": {"n": 1}, "color": "chartreuse"}):
            sp, er = schema.normalize({"do": "draw", **bad})
            self.assertEqual(sp, [], bad)
            self.assertTrue(er, bad)

    def test_patch_scale_compounds_and_keeps_id(self):
        sp, _ = schema.normalize({"do": "draw", "shape": "box", "id": "a1", "at": {"n": 3}})
        p = schema.apply_patch(sp[0], {"scale": 1.4})
        p = schema.apply_patch(p, {"bigger": True})
        self.assertAlmostEqual(p["scale"], 1.96, 2)
        self.assertEqual(p["id"], "a1")


class Tokens(unittest.TestCase):
    def test_read_from_qml(self):
        self.assertEqual(tokens.TOKENS["cyan"], "#83e4fa")
        self.assertEqual(tokens.TOKENS["danger"], "#ff899c")

    def test_pill_contrast(self):
        pill = tokens.over(tokens.TOKENS["glass"], "#000000")
        self.assertGreaterEqual(tokens.contrast(tokens.TOKENS["ink"], pill), 4.5)
        self.assertGreaterEqual(tokens.contrast(tokens.TOKENS["cyan"], pill), 4.5)
        self.assertEqual(tokens.pill_text_color("#ffffff"), "#101322")

    def test_no_hex_colours_in_shape_qml(self):
        import pathlib, re
        for f in pathlib.Path("shell/draw").glob("*.qml"):
            if f.name == "DrawTokens.qml":
                continue
            self.assertFalse(re.search(r'"#[0-9a-fA-F]{6,8}"', f.read_text(encoding="utf-8")), f.name)


class Geometry(unittest.TestCase):
    def test_off_image_rejected(self):
        s = shot()
        with self.assertRaises(ValueError):
            s.point(1280, 10)
        with self.assertRaises(ValueError):
            s.point(-1, 10)
        with self.assertRaises(ValueError):
            s.rect(1200, 10, 100, 10)

    def test_point_maps_with_origin(self):
        s = shot(x=1920, y=0)
        self.assertEqual(s.point(640, 360), (1920 + 960, 540))

    def test_majority_monitor(self):
        mons = [Monitor("A", 0, 0, 1000, 1000), Monitor("B", 1000, 0, 1000, 1000)]
        self.assertEqual(geometry.monitor_for(Box(900, 10, 300, 50), mons).name, "B")
        self.assertEqual(geometry.monitor_for(Box(900, 10, 150, 50), mons).name, "A")

    def test_local_and_dpr(self):
        m = Monitor("B", 1920, 0, 2560, 1440, dpr=1.25)
        self.assertEqual(geometry.to_local([1920 + 125, 250], m), [100.0, 200.0])
        self.assertEqual(geometry.from_local([100, 200], m), [2045.0, 250.0])

    def test_ultrawide_divider_splits(self):
        class Scr:
            name, x, y, w, h = "UW", 0, 0, 5120, 1440
            split, hw, iw, ih, hh, GAP, k = True, 2560, 1280, 726, 360, 6, 0.5
        s = ShotMap.of(Scr)
        parts = s.rect(100, 300, 200, 120)    # crosses y = 360 (the divider)
        self.assertEqual(len(parts), 2)
        self.assertAlmostEqual(parts[0].y2, 720)
        self.assertAlmostEqual(parts[1].x, 2560 + 200)   # the right half, shifted by hw


class Anchors(unittest.TestCase):
    def words(self):
        def w(t, x, y, c=0.95):
            return Word(t, Box(x, y, 50, 14, "DP-1", "ocr"), c)
        return [w("Cancel", 100, 400), w("Save", 300, 400), w("Save", 300, 800), w("Save", 600, 100, 0.3), w("as", 355, 800), w("Draft", 380, 800)]

    def test_ocr_nearest_and_nth_and_confidence(self):
        ws = self.words()
        b = anchors.match_words("Save", ws, near=(310, 790))
        self.assertAlmostEqual(b.y, 800)
        b2 = anchors.match_words("Save", ws, nth=2)
        self.assertEqual(sorted([anchors.match_words("Save", ws, nth=1).y, b2.y]), [400, 800])
        self.assertIsNone(anchors.match_words("Zebra", ws))
        self.assertTrue(all(w.conf >= 0.6 for w in ws if anchors.match_words("Save", [w])))

    def test_ocr_multiword_run(self):
        b = anchors.match_words("Save as Draft", self.words())
        self.assertAlmostEqual(b.x, 300)
        self.assertGreater(b.w, 120)

    def test_fuzzy(self):
        self.assertIsNotNone(anchors.match_words("Cancle", self.words()))

    def test_named_beats_px_and_unresolved_never_zero(self):
        src = Sources(shot=shot(), marks=lambda i: Box(10, 20, 100, 30) if i == "m7" else None)
        r = anchors.resolve({"mark": "m7", "px": [900, 500]}, src)
        self.assertEqual((r.box.x, r.box.y), (10, 20))
        with self.assertRaises(Unresolved) as cm:
            anchors.resolve({"mark": "m99"}, src)
        self.assertIn("not found", cm.exception.why)
        with self.assertRaises(Unresolved):
            anchors.resolve({"text": "Missing"}, src)
        with self.assertRaises(Unresolved):
            anchors.resolve({"px": [5000, 5]}, src)

    def test_px_snaps_within_40(self):
        boxes = [Box(300, 300, 120, 36), Box(900, 100, 50, 20)]
        src = Sources(shot=shot(w=1280, h=720), elements=lambda: boxes)
        r = anchors.resolve({"px": [425, 330]}, src, "circle")      # 5 px right of the button
        self.assertTrue(r.snapped)
        self.assertEqual(r.box.rect(), [300, 300, 120, 36])
        r = anchors.resolve({"px": [425, 330]}, src, "arrow")        # arrows keep their point
        self.assertFalse(r.snapped)
        r = anchors.resolve({"px": [600, 600]}, src, "circle")       # far from everything
        self.assertFalse(r.snapped)

    def test_smallest_containing_wins(self):
        self.assertEqual(anchors.snap((50, 50), [Box(0, 0, 500, 500), Box(40, 40, 30, 30)]).w, 30)


class Layout(unittest.TestCase):
    def build(self, shape, box=Box(400, 300, 120, 36), **kw):
        spec = {"shape": shape, **kw}
        mon = Monitor("DP-1", 0, 0, 1920, 1080)
        to = kw.pop("to_res", None)
        return layout.build(spec, anchors.Resolved(box, "n"), to, mon, 1.5)

    def test_ring_surrounds_target_with_padding(self):
        r = self.build("circle")
        d = r.prims[0]
        self.assertEqual(d["role"], "stroke")
        self.assertIn("C", d["d"])
        self.assertNotIn("A ", d["d"])           # no arc commands: DrawMap.js maps every x y pair
        self.assertGreater(r.box.w, 120 + 2 * 8)

    def test_hollow_box_passes_clicks_through(self):
        r = self.build("box", Box(400, 300, 300, 200))
        self.assertEqual(len(r.hits), 4)
        for h in r.hits:                          # none covers the centre
            self.assertFalse(h[0] <= 550 <= h[0] + h[2] and h[1] <= 400 <= h[1] + h[3])

    def test_spotlight_has_no_hits(self):
        r = self.build("spotlight")
        self.assertEqual(r.hits, [])
        self.assertEqual(r.prims[0]["k"], "dim")

    def test_hits_capped(self):
        pts = [(i * 3.0, (i * 7) % 50) for i in range(500)]
        self.assertLessEqual(len(layout.cap_hits(layout.polyline_rects(pts, 8))), layout.MAX_HITS)

    def test_diagonal_arrow_uses_small_rects(self):
        mon = Monitor("DP-1", 0, 0, 1920, 1080)
        spec = {"shape": "arrow"}
        r = layout.build(spec, anchors.Resolved(Box(100, 100, 0, 0), "px"), anchors.Resolved(Box(700, 600, 0, 0), "px"), mon, 1.5)
        self.assertGreaterEqual(len(r.hits), 4)
        area = sum(h[2] * h[3] for h in r.hits)
        self.assertLess(area, 600 * 500 * 0.4)    # far less than the swallowing bounding rect

    def test_callout_avoids_edges_and_target(self):
        mon = Box(0, 0, 1920, 1080)
        t = Box(1800, 500, 100, 40)
        x, y, side = layout.place_card(200, 80, t, mon)
        self.assertGreaterEqual(x, 12)
        self.assertLessEqual(x + 200, 1920 - 12)
        self.assertEqual(Box(x, y, 200, 80).overlap(t), 0)
        t = Box(600, 5, 100, 30)                  # at the top edge: goes below
        x, y, side = layout.place_card(200, 80, t, mon)
        self.assertEqual(side, "below")

    def test_curved_arrow_has_head_and_quadratic(self):
        mon = Monitor("DP-1", 0, 0, 1920, 1080)
        r = layout.build({"shape": "arrow", "curve": 0.5}, anchors.Resolved(Box(100, 100, 0, 0), "px"),
                         anchors.Resolved(Box(500, 300, 80, 30), "n"), mon, 1.5)
        self.assertIn("Q", r.prims[0]["d"])
        self.assertEqual(r.prims[1]["role"], "head")

    def test_text_on_pill_contrast(self):
        mon = Monitor("DP-1", 0, 0, 1920, 1080)
        r = layout.build({"shape": "callout", "text": "Click Save", "color": "danger"}, anchors.Resolved(Box(400, 300, 100, 30), "n"), None, mon, 1.5)
        txt = [p for p in r.prims if p["k"] == "text"][0]
        pill = tokens.over(tokens.TOKENS["glass"], "#000000")
        self.assertGreaterEqual(tokens.contrast(tokens.hex_of(txt["c"]), pill), 4.5)

    def test_ink_path(self):
        mon = Monitor("DP-1", 0, 0, 1920, 1080)
        r = layout.build({"shape": "ink", "_layout_points": [[10, 10], [50, 40], [90, 20], [140, 90]]}, None, None, mon, 1.5)
        self.assertIn("C", r.prims[0]["d"])
        self.assertGreater(r.prims[0]["len"], 100)


class EngineTests(unittest.TestCase):
    def src(self, **kw):
        s = Sources(shot=shot(), **kw)
        return s

    def test_draw_unresolved_returns_why_and_emits_nothing(self):
        eng, ev, _ = make_engine(self.src(marks=lambda i: None))
        r = eng.draw({"do": "draw", "shape": "circle", "at": {"mark": "m1"}})
        self.assertFalse(r["ok"])
        self.assertIn("not found", r["why"])
        self.assertEqual(ev, [])

    def test_draw_assigns_ids_and_emits_absolute_points(self):
        sh = shot(x=1920, y=0, w=1920, h=1080)
        src = Sources(shot=sh, marks=lambda i: Box(2000, 100, 120, 36))
        mons = [Monitor("DP-1", 0, 0, 1920, 1080), Monitor("DP-2", 1920, 0, 1920, 1080)]
        eng, ev, _ = make_engine(src, mons)
        r = eng.draw({"do": "draw", "shape": "circle", "at": {"mark": "m7"}})
        self.assertEqual(r["ids"], ["d1"])
        d = ev[0][1]["d"]
        self.assertEqual(d["screen"], "DP-2")                 # not homeScreen: the monitor holding the box
        self.assertTrue(all(h[0] > 1900 for h in d["hits"]))   # absolute layout points
        r2 = eng.draw({"do": "draw", "shape": "underline", "at": {"mark": "m7"}})
        self.assertEqual(r2["ids"], ["d2"])

    def test_context_line(self):
        src = self.src(marks=lambda i: Box(300, 90, 180, 54), labels={"m7": "Save"})
        eng, _, _ = make_engine(src)
        eng.draw({"do": "draw", "shape": "circle", "at": {"mark": "m7"}})
        line = eng.context()[0]
        self.assertRegex(line, r'^d1 circle on mark m7 "Save" @ \(\d+,\d+\) \d+x\d+ px')

    def test_edit_bigger_keeps_id(self):
        src = self.src(marks=lambda i: Box(300, 90, 180, 54))
        eng, ev, _ = make_engine(src)
        eng.draw({"do": "draw", "shape": "circle", "at": {"mark": "m7"}})
        w0 = ev[-1][1]["d"]["box"][2]
        r = eng.voice("draw that again bigger")
        self.assertTrue(r["ok"])
        w1 = ev[-1][1]["d"]["box"][2]
        self.assertGreater(w1, w0)
        self.assertEqual(len(eng.store.items), 1)

    def test_clear_group_and_id(self):
        src = self.src(marks=lambda i: Box(300, 90, 180, 54))
        eng, ev, _ = make_engine(src)
        eng.draw({"do": "draw", "shapes": [{"shape": "box", "at": {"mark": "m1"}, "id": "x"}, {"shape": "box", "at": {"mark": "m2"}, "group": "t", "step": 1}]})
        eng.clear({"group": "t"})
        self.assertEqual(list(eng.store.items), ["x"])
        eng.clear({})
        self.assertEqual(eng.store.items, {})

    def test_expiry(self):
        t = [1000.0]
        src = self.src(marks=lambda i: Box(300, 90, 180, 54))
        eng, ev, _ = make_engine(src, now=lambda: t[0])
        eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}, "seconds": 5})
        eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m2"}, "seconds": 0})
        t[0] += 6
        self.assertEqual(eng.tick(), ["d1"])
        self.assertEqual(list(eng.store.items), ["d2"])

    def test_off_image_px_rejected(self):
        eng, ev, _ = make_engine()
        r = eng.draw({"do": "draw", "shape": "arrow", "x": 10, "y": 10, "x2": 5000, "y2": 20})
        self.assertFalse(r["ok"])
        self.assertEqual(ev, [])

    def test_v1_text_centred_when_no_xy(self):
        eng, ev, _ = make_engine()
        r = eng.draw({"do": "draw", "shape": "text", "text": "YES I CAN", "size": 140})
        self.assertTrue(r["ok"])
        pr = [p for p in ev[0][1]["d"]["prims"] if p["k"] == "text"][0]
        self.assertAlmostEqual(pr["x"] + pr["w"] / 2, 960, delta=2)

    def test_blur_without_frame_is_opaque_never_translucent(self):
        src = self.src(marks=lambda i: Box(300, 90, 180, 54))
        eng, ev, _ = make_engine(src)
        eng.draw({"do": "draw", "shape": "blur", "at": {"mark": "m1"}})
        p = ev[0][1]["d"]["prims"][0]
        self.assertEqual(p["k"], "rect")
        self.assertEqual(p["alpha"], 1.0)


class TutorialTests(unittest.TestCase):
    def setUp(self):
        marks = {"m1": Box(100, 100, 80, 30), "m2": Box(300, 200, 80, 30), "m3": Box(500, 300, 80, 30)}
        self.src = Sources(shot=shot(), marks=lambda i: marks.get(i))
        self.eng, self.ev, _ = make_engine(self.src)
        self.steps = []
        self.eng.on_step = lambda g, s: self.steps.append((g, s))
        self.eng.draw({"do": "draw", "group": "tour", "shapes": [
            {"shape": "badge", "num": 1, "at": {"mark": "m1"}, "step": 1}, {"shape": "callout", "text": "Click here", "at": {"mark": "m1"}, "step": 1},
            {"shape": "badge", "num": 2, "at": {"mark": "m2"}, "step": 2}, {"shape": "badge", "num": 3, "at": {"mark": "m3"}, "step": 3}]})

    def shown(self):
        return {e[1]["id"] for e in self.ev if e[1].get("op") == "upsert" for e in [(e[0], e[1]["d"])]} if False else \
            {d.id for d in self.eng.store.visible()}

    def test_only_current_step_visible(self):
        self.assertEqual(self.shown(), {"d1", "d2"})
        ups = [e[1]["d"]["id"] for e in self.ev if e[1]["op"] == "upsert"]
        self.assertEqual(sorted(ups), ["d1", "d2"])

    def test_chip_on_current_step(self):
        chip = [e[1]["d"] for e in self.ev if e[1]["op"] == "upsert" and e[1]["d"].get("chip")][0]["chip"]
        self.assertEqual((chip["n"], chip["total"], chip["prev"]), (1, 3, False))

    def test_next_back_and_finish(self):
        self.assertTrue(self.eng.voice("next")["ok"])
        self.assertEqual(self.shown(), {"d3"})
        self.eng.voice("back")
        self.assertEqual(self.shown(), {"d1", "d2"})
        self.eng.voice("next"); self.eng.voice("next")
        r = self.eng.voice("next")                       # past the last step: tutorial ends
        self.assertTrue(r["done"])
        self.assertEqual(self.eng.store.items, {})

    def test_click_target_advances_and_right_click_dismisses_group(self):
        self.eng.cmd({"cmd": "draw_click", "id": "d1"})
        self.assertEqual(self.shown(), {"d3"})
        self.eng.cmd({"cmd": "draw_click", "id": "d3", "button": "right"})
        self.assertEqual(self.eng.store.items, {})

    def test_future_step_reresolved_when_it_becomes_current(self):
        marks = {"m1": Box(100, 100, 80, 30), "m2": Box(900, 500, 80, 30), "m3": Box(1, 1, 5, 5)}
        self.src.marks = lambda i: marks.get(i)
        self.eng.voice("next")
        d = self.eng.store.get("d3")
        self.assertEqual(d.at.box.x, 900)
        self.assertEqual(self.steps[-1], ("tour", 2))


class StoreTests(unittest.TestCase):
    def test_window_hide_and_grace(self):
        eng, ev, src = make_engine(Sources(shot=shot(), marks=lambda i: Box(10, 10, 50, 20),
                                           window_at=lambda x, y: ("0xa", Box(0, 0, 800, 600))))
        eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        st = eng.store
        self.assertEqual(len(st.hide_window("0xa", "window", 100.0)), 1)
        self.assertEqual(st.visible(), [])
        self.assertEqual(len(st.restore_window("0xa", 105.0)), 1)
        st.hide_window("0xa", "window", 100.0)
        self.assertEqual(st.restore_window("0xa", 120.0), [])
        self.assertEqual(st.drop_stale_hidden(120.0), ["d1"])


class FollowTests(unittest.TestCase):
    def setUp(self):
        self.wb = {"0xa": Box(100, 100, 800, 600)}
        self.dom = {"nd7": Box(300, 300, 100, 30)}
        sh = shot()
        src = Sources(shot=sh, dom=lambda n: Box(300, 300, 100, 30), dom_id=lambda n: "nd7",
                      marks=lambda i: Box(150, 150, 60, 20),
                      window_at=lambda x, y: ("0xa", self.wb["0xa"]))
        self.eng, self.ev, _ = make_engine(src)
        self.ft = FollowTracker(self.eng, FollowSources(window_box=lambda a: self.wb.get(a),
                                                        dom_boxes=lambda ids: {i: self.dom.get(i) for i in ids}),
                                now=lambda: 2000.0)

    def test_window_move_shifts_drawing(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        before = self.eng.store.get("d1").rendered.box.x
        self.wb["0xa"] = Box(160, 130, 800, 600)
        self.ft.window_event("movewindowv2>>0xa,1,web")
        d = self.eng.store.get("d1")
        self.assertAlmostEqual(d.rendered.box.x - before, 60)
        self.assertAlmostEqual(d.rendered.box.y - self.eng.store.get("d1").at.box.y + d.at.box.y, d.rendered.box.y)

    def test_scroll_event_moves_dom_anchored_and_drops_vanished(self):
        self.eng.draw({"do": "draw", "shape": "circle", "at": {"n": 12}})
        self.dom["nd7"] = Box(300, 200, 100, 30)
        n = self.ft.dom_event({"ev": "scroll"})
        self.assertEqual(n, 1)
        self.assertEqual(self.eng.store.get("d1").at.box.y, 200)
        self.dom["nd7"] = None                      # scrolled out of the viewport
        self.ft._last_emit.clear()
        self.ft.dom_event({"ev": "scroll"})
        self.assertEqual(self.eng.store.items, {})
        self.assertEqual(self.ev[-1][1]["op"], "remove")

    def test_focus_change_hides_then_restores(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        self.ft.window_event("activewindowv2>>0xa")
        self.ft.window_event("activewindowv2>>0xb")
        self.assertEqual(self.eng.store.visible(), [])
        self.ft.window_event("activewindowv2>>0xa")
        self.assertEqual(len(self.eng.store.visible()), 1)

    def test_closed_window_drops(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        self.ft.window_event("closewindow>>0xa")
        self.assertEqual(self.eng.store.items, {})


class CommandTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(commands.parse("clear drawings")["do"], "clear_drawing")
        self.assertEqual(commands.parse("Clear the annotations.")["do"], "clear_drawing")
        self.assertIsNone(commands.parse("next", drawing_open=False))
        self.assertEqual(commands.parse("next", True)["dir"], 1)
        self.assertEqual(commands.parse("go back", True)["dir"], -1)
        self.assertEqual(commands.parse("let me draw")["do"], "pen_start")
        self.assertIsNone(commands.parse("open youtube"))
        self.assertEqual(commands.parse("make that smaller", True)["patch"]["scale"], 0.7)


class PenTests(unittest.TestCase):
    def test_pause_finish_and_payload(self):
        s = pen.PenSession("DP-1")
        s.add_stroke([[100 + 40 * math.cos(t / 6), 200 + 40 * math.sin(t / 6), 0.6] for t in range(40)], now=10.0)
        self.assertFalse(s.idle_done(10.5))
        self.assertTrue(s.idle_done(11.3))
        self.assertTrue(s.finish())
        bb = s.bbox()
        self.assertGreaterEqual(bb[2], 80 + 2 * 24 - 2)
        self.assertEqual(s.shape_hint(), "circle or loop")
        out = pen.payload(s, None, (0, 0), 1.0)
        self.assertTrue(out["ok"])
        self.assertEqual(out["ask"], "explain what I circled")
        self.assertLessEqual(sum(len(p) for p in out["polyline"]), pen.MAX_POINTS + 2)

    def test_tiny_scribble_cancelled(self):
        s = pen.PenSession("DP-1")
        s.add_stroke([[1, 1, 0.5]])
        self.assertFalse(s.finish())

    def test_engine_ink_done_keeps_ink_shapes(self):
        eng, ev, _ = make_engine()
        eng.pen_start()
        stroke = [[300 + 50 * math.cos(t / 5), 300 + 50 * math.sin(t / 5), 0.5] for t in range(30)]
        out = eng.ink_done({"strokes": [stroke], "screen": "DP-1"})
        self.assertTrue(out["ok"])
        self.assertEqual([d.shape for d in eng.store.all()], ["ink"])
        self.assertIn(("draw2", {"op": "pen", "on": False}), ev)


class ProvidersTests(unittest.TestCase):
    def test_css_box_matches_web_click_maths(self):
        from drawing import providers
        page = {"viewport": [1000, 700], "chrome": [0, 100]}
        win = {"lat": [100, 50], "lsize": [1100, 800]}
        b = providers.css_to_box([200, 100, 50, 20], page, win)
        f = 1100 / 1000
        top = 50 + 800 - 700 * f
        self.assertAlmostEqual(b.x, 100 + 200 * f)
        self.assertAlmostEqual(b.y, top + 100 * f)

    def test_tsv_words(self):
        from drawing import providers
        tsv = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n" \
              "5\t1\t1\t1\t1\t1\t100\t200\t60\t20\t91\tSave\n5\t1\t1\t1\t1\t2\t200\t200\t60\t20\t-1\t\n"
        w = providers.words_from_tsv(tsv, shot())
        self.assertEqual(len(w), 1)
        self.assertAlmostEqual(w[0].conf, 0.91)


if __name__ == "__main__":
    unittest.main()


class HostTests(unittest.TestCase):
    def test_act_runs_actions_and_returns_json(self):
        import json
        from unittest import mock
        from drawing import host
        eng, ev, _ = make_engine(Sources(shot=shot(), marks=lambda i: Box(300, 90, 180, 54) if i == "m1" else None))
        task = mock.Mock()
        task.d = mock.Mock(draw=eng, overlay_until=0.0, overlay=[])
        r = json.loads(host.act(task, {"do": "draw", "shape": "box", "at": {"mark": "m1"}}))
        self.assertTrue(r["ok"])
        self.assertGreater(task.d.overlay_until, 0)
        r = json.loads(host.act(task, {"do": "draw_edit", "id": "d1", "patch": {"color": "danger"}}))
        self.assertTrue(r["ok"])
        with self.assertRaises(host.DrawFailed):    # a draw that did not happen fails the step (was: a green tick)
            host.act(task, {"do": "draw", "shape": "box", "at": {"mark": "nope"}})
        host.act(task, {"do": "clear_drawing"})
        self.assertEqual(task.d.overlay_until, 0.0)

    def test_prompt_mentions_the_whole_vocabulary(self):
        from drawing.prompt import DRAW_PROMPT
        for w in schema.SHAPES:
            self.assertIn(w, DRAW_PROMPT)
        for w in ("draw_edit", "clear_drawing", "your_drawings", "group", "step"):
            self.assertIn(w, DRAW_PROMPT)

    def test_nimbusd_system_prompt_carries_it(self):
        import nimbusd
        t = nimbusd.SYSTEM.format(os="Linux", iw=1, ih=1, layout="x")
        self.assertIn('"do":"draw_edit"', t)
        self.assertNotIn('"do":"draw","shape":"circle","x":X,"y":Y,"r":R', t)
