"""Tutorial state machine, voice intents, and the commands that map onto the DrawEngine."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from drawing import commands, intents
from drawing.anchors import Sources
from drawing.engine import DrawEngine
from drawing.geometry import Box, Monitor, ShotMap
from drawing.store import DrawStore, Drawing
from drawing.tutorial import Tutorial


def engine(marks=None):
    marks = marks or {"m1": Box(100, 100, 80, 30), "m2": Box(300, 200, 80, 30), "m3": Box(500, 300, 80, 30)}
    src = Sources(shot=ShotMap.plain("DP-1", 0, 0, 1920, 1080, 1280, 720), marks=lambda i: marks.get(i))
    ev = []
    eng = DrawEngine(lambda e, d: ev.append((e, d)), lambda: src, lambda: [Monitor("DP-1", 0, 0, 1920, 1080)], now=lambda: 1000.0)
    return eng, ev, marks, src


def store_with(steps, group="g", extra=None):
    st = DrawStore()
    for n, s in enumerate(steps):
        spec = {"shape": "badge", "group": group, "step": s, **(extra or {}).get(n, {})}
        st.add(Drawing(f"d{n + 1}", spec, created=float(n)))
    return st


class TutorialMachine(unittest.TestCase):
    def test_walk_forward_back_and_finish_clears_group(self):
        st = store_with([1, 1, 2, 3])
        t = Tutorial(st)
        self.assertEqual((t.current("g"), t.progress("g")), (1, (1, 3)))
        r = t.next()
        self.assertEqual((r["changed"], sorted(r["hidden"])), (["d3"], ["d1", "d2"]))
        t.next()
        self.assertTrue(t.is_last("g"))
        r = t.next()
        self.assertTrue(r["done"])
        self.assertEqual(st.items, {})
        self.assertEqual(t.active_group(), "")

    def test_back_stops_at_first_step(self):
        t = Tutorial(store_with([1, 2]))
        r = t.back()
        self.assertEqual((r["changed"], r["done"]), ([], False))
        t.next()
        self.assertEqual(t.back()["changed"], ["d1"])

    def test_goto_clamps_and_restart(self):
        st = store_with([1, 2, 3])
        t = Tutorial(st)
        t.goto("g", 3)
        self.assertEqual(t.current("g"), 3)
        t.goto("g", 0)
        self.assertEqual(t.current("g"), 1)
        t.goto("g", 2)
        r = t.restart()
        self.assertEqual((t.current("g"), r["changed"]), (1, ["d1"]))
        self.assertTrue(t.restart("nope")["none"])

    def test_noncontiguous_steps(self):
        t = Tutorial(store_with([2, 5, 9]))
        self.assertEqual(t.progress("g"), (1, 3))
        t.next()
        self.assertEqual(t.current("g"), 5)
        self.assertEqual(t.progress("g"), (2, 3))

    def test_bare_next_picks_newest_group(self):
        st = store_with([1, 2], "old")
        for n, s in enumerate([1, 2]):
            st.add(Drawing(f"n{n}", {"shape": "badge", "group": "new", "step": s}, created=100.0 + n))
        t = Tutorial(st)
        self.assertEqual(t.next()["group"], "new")
        self.assertEqual(t.current("old"), 1)

    def test_no_tutorial_next_is_none(self):
        st = DrawStore()
        st.add(Drawing("d1", {"shape": "circle"}))
        t = Tutorial(st)
        self.assertTrue(t.next().get("none"))
        self.assertTrue(t.back().get("none"))

    def test_settle_after_out_of_order_batch(self):
        st = DrawStore()
        for i, s in ((1, 3), (2, 1), (3, 2)):
            st.add(Drawing(f"d{i}", {"shape": "badge", "group": "g", "step": s}, created=float(i)))
        t = Tutorial(st)
        self.assertEqual(t.current("g"), 3)       # first arrival wins in the store
        self.assertEqual(t.settle("g"), 3)       # a user who is already on a step stays there
        st.current.pop("g")
        self.assertEqual(t.settle("g"), 1)

    def test_step_start_hook_runs_for_new_current_only(self):
        seen = []
        t = Tutorial(store_with([1, 2, 2]), on_step_start=seen.append)
        t.next()
        self.assertEqual(seen, ["d2", "d3"])
        t.goto("g", 2)
        self.assertEqual(seen, ["d2", "d3"])      # same step: no restart

    def test_await_click_and_chip_labels(self):
        st = store_with([1, 2], extra={0: {"await": "click"}})
        t = Tutorial(st)
        d1, d2 = st.get("d1"), st.get("d2")
        self.assertTrue(t.awaiting(d1))
        self.assertFalse(t.awaiting(d2))
        c = t.chip(d1)
        self.assertEqual((c["next_label"], c["await"], c["prev"], c["n"], c["total"]), ("Skip", "click", False, 1, 2))
        t.next()
        c = t.chip(d2)
        self.assertEqual((c["next_label"], c["prev"], c["await"]), ("Done", True, ""))
        self.assertIsNone(t.chip(d1))              # not current

    def test_chip_only_on_first_drawing_of_step(self):
        st = store_with([1, 1])
        t = Tutorial(st)
        self.assertIsNotNone(t.chip(st.get("d1")))
        self.assertIsNone(t.chip(st.get("d2")))

    def test_click_semantics(self):
        st = store_with([1, 2])
        t = Tutorial(st)
        self.assertEqual(t.click(st.get("d1"))["act"], "next")
        self.assertEqual(t.click(st.get("d2"))["act"], "none")        # a step that is not on screen
        self.assertEqual(t.click(st.get("d1"), "right")["act"], "clear_group")
        st.add(Drawing("x", {"shape": "circle"}))
        self.assertEqual(t.click(st.get("x"))["act"], "clear")


class Phrases(unittest.TestCase):
    def kind(self, text, open_=True, tut=None, pen=False):
        i = intents.match(text, open_, tut, pen)
        return i.kind if i else None

    def test_clear_variants(self):
        for t in ("clear drawings", "Clear the annotations.", "please remove the drawings from the screen", "erase my annotations",
                  "hey nimbus, clear all the drawings", "wipe the drawings off the screen"):
            self.assertEqual(self.kind(t, False), "clear_all", t)
        for t in ("wipe everything", "clear the screen", "clear everything"):
            self.assertEqual(self.kind(t), "clear_all", t)

    def test_old_pronoun_wipe_is_gone(self):
        for t in ("clear it", "clear that", "get rid of this", "remove it"):
            self.assertEqual(self.kind(t, True), "clear_last", t)
            self.assertIsNone(self.kind(t, False), t)       # nothing drawn: not ours

    def test_generic_words_need_a_drawing_on_screen(self):
        for t in ("delete the line", "close the box", "remove the text", "wipe everything", "hide the label"):
            self.assertIsNone(self.kind(t, False), t)
        self.assertEqual(intents.match("remove the arrows", True).word, "arrow")

    def test_not_ours(self):
        for t in ("open youtube", "next page", "open the next tab", "clear my calendar", "play the next song", "red",
                  "make it a good one", "go back to the website", "what time is it", "let me know", ""):
            self.assertIsNone(self.kind(t, True), t)

    def test_next_back_need_a_tutorial(self):
        self.assertEqual(self.kind("next"), "next")
        self.assertEqual(self.kind("OK, next step!"), "next")
        self.assertEqual(self.kind("go back"), "back")
        self.assertEqual(self.kind("previous step"), "back")
        self.assertIsNone(self.kind("next", False))
        self.assertIsNone(self.kind("next", True, tut=False))     # a lone circle is not a tutorial

    def test_goto_and_restart(self):
        i = intents.match("go to step three", True, True)
        self.assertEqual((i.kind, i.value), ("goto", 3))
        self.assertEqual(intents.match("step 2", True, True).value, 2)
        self.assertEqual(self.kind("start over"), "restart")
        self.assertEqual(self.kind("back to the first step"), "restart")
        self.assertEqual(self.kind("first step"), "restart")

    def test_scale(self):
        for t, v in (("draw that again bigger", 1.4), ("make it bigger", 1.4), ("a bit bigger", 1.2), ("much larger", 1.8),
                     ("make that smaller", 0.7), ("a little smaller", 0.85), ("make it way smaller", 0.55),
                     ("that's too small", 1.4), ("it is too big", 0.7), ("draw it again, bigger", 1.4)):
            i = intents.match(t, True)
            self.assertIsNotNone(i, t)
            self.assertEqual((i.kind, i.value), ("scale", v), t)

    def test_move(self):
        for t, dx, dy in (("move it left", -60, 0), ("move that a bit to the right", 25, 0), ("nudge it up", 0, -60),
                          ("move it down a lot", 0, 160), ("shift that lower", 0, 60)):
            i = intents.match(t, True)
            self.assertIsNotNone(i, t)
            self.assertEqual((i.kind, i.dx, i.dy), ("move", dx, dy), t)

    def test_colour_and_width(self):
        for t, c in (("make it red", "danger"), ("draw that in cyan", "cyan"), ("change the colour to violet", "violet"),
                     ("make it yellow please", "amber")):
            self.assertEqual(intents.match(t, True).word, c, t)
        self.assertEqual(self.kind("make it thicker"), "width")
        self.assertEqual(self.kind("thinner"), "width")
        self.assertEqual(self.kind("draw it again"), "again")

    def test_edits_need_a_drawing(self):
        for t in ("make it bigger", "move it left", "make it red", "draw it again", "thicker"):
            self.assertIsNone(self.kind(t, False), t)

    def test_pen(self):
        for t in ("let me draw", "Let me circle something", "pen mode", "start drawing", "I want to draw on the screen"):
            self.assertEqual(self.kind(t, False), "pen_start", t)
        self.assertEqual(self.kind("done", True, pen=True), "pen_done")
        self.assertEqual(self.kind("I'm done drawing", False, pen=True), "pen_done")
        self.assertIsNone(self.kind("done", False))

    def test_done_means_next_only_inside_a_tutorial(self):
        self.assertEqual(self.kind("done", True, True), "next")
        self.assertIsNone(self.kind("done", True, False))

    def test_explain_what_i_circled(self):
        for t in ("explain what I circled", "what is this circled button", "translate what I drew",
                  "tell me about the area I marked", "what does the part I highlighted do"):
            self.assertTrue(commands.wants_circled(t), t)
        for t in ("open youtube", "circle the save button", "what time is it"):
            self.assertFalse(commands.wants_circled(t), t)


class CommandActions(unittest.TestCase):
    def test_parse_shapes(self):
        self.assertEqual(commands.parse("clear drawings"), {"do": "clear_drawing"})
        self.assertEqual(commands.parse("next", True), {"do": "draw_step", "dir": 1})
        self.assertEqual(commands.parse("back", True), {"do": "draw_step", "dir": -1})
        self.assertEqual(commands.parse("step 2", True), {"do": "draw_step", "step": 2})
        self.assertEqual(commands.parse("let me draw"), {"do": "pen_start"})
        self.assertEqual(commands.parse("make that smaller", True)["patch"]["scale"], 0.7)
        self.assertIsNone(commands.parse("open youtube"))
        self.assertIsNone(commands.parse("next", False))

    def test_old_signature_still_works(self):
        self.assertEqual(commands.parse("next", drawing_open=True)["dir"], 1)

    def test_it_resolves_to_newest_real_shape_with_store(self):
        st = DrawStore()
        st.add(Drawing("d1", {"shape": "circle"}, created=1.0))
        st.add(Drawing("d2", {"shape": "arrow"}, created=2.0))
        st.add(Drawing("d3", {"shape": "badge"}, created=3.0))       # companion: not what "it" means
        self.assertEqual(commands.parse("clear it", True, store=st), {"do": "clear_drawing", "id": "d2"})
        self.assertEqual(commands.parse("make it bigger", True, store=st)["id"], "d2")
        self.assertEqual(commands.parse("remove the circle", True, store=st)["id"], "d1")
        self.assertEqual(commands.parse("remove the box", True, store=st)["do"], "noop")

    def test_it_in_a_tutorial_clears_the_tutorial(self):
        st = store_with([1, 2])
        self.assertEqual(commands.parse("clear it", True, store=st), {"do": "clear_drawing", "group": "g"})

    def test_thicker_is_relative(self):
        st = DrawStore()
        st.add(Drawing("d1", {"shape": "arrow", "width": 5}))
        self.assertEqual(commands.parse("thicker", True, store=st)["patch"]["width"], 8.0)
        self.assertEqual(commands.parse("thinner", True, store=st)["patch"]["width"], 3.1)
        st.get("d1").spec["width"] = 14
        self.assertEqual(commands.parse("make it much thicker", True, store=st)["patch"]["width"], 14.0)


class RunAgainstEngine(unittest.TestCase):
    def setUp(self):
        self.eng, self.ev, self.marks, self.src = engine()
        self.eng.draw({"do": "draw", "group": "tour", "shapes": [
            {"shape": "badge", "num": 1, "at": {"mark": "m1"}, "step": 1}, {"shape": "callout", "text": "Here", "at": {"mark": "m1"}, "step": 1},
            {"shape": "badge", "num": 2, "at": {"mark": "m2"}, "step": 2}, {"shape": "badge", "num": 3, "at": {"mark": "m3"}, "step": 3}]})

    def shown(self):
        return {d.id for d in self.eng.store.visible()}

    def test_next_back_goto_restart(self):
        self.assertTrue(commands.run(self.eng, "next")["ok"])
        self.assertEqual(self.shown(), {"d3"})
        commands.run(self.eng, "go to step 3")
        self.assertEqual(self.shown(), {"d4"})
        commands.run(self.eng, "back")
        self.assertEqual(self.shown(), {"d3"})
        commands.run(self.eng, "start over")
        self.assertEqual(self.shown(), {"d1", "d2"})

    def test_goto_reresolves_the_target(self):
        self.marks["m3"] = Box(900, 700, 80, 30)
        commands.run(self.eng, "step 3")
        d = self.eng.store.get("d4")
        self.assertGreater(d.rendered.anchor_rect.x, 800)      # not the old m3 box at x=500
        self.assertEqual(self.shown(), {"d4"})

    def test_finishing_by_voice_clears_group(self):
        for _ in range(2):
            commands.run(self.eng, "next")
        r = commands.run(self.eng, "next")
        self.assertTrue(r["done"])
        self.assertEqual(self.eng.store.items, {})
        self.assertIsNone(commands.run(self.eng, "next"))        # nothing left: falls through to the other commands

    def test_stop_the_tutorial_clears_only_that_group(self):
        self.eng.draw({"do": "draw", "shape": "circle", "at": {"mark": "m2"}})
        commands.run(self.eng, "stop the tutorial")
        self.assertEqual([d.shape for d in self.eng.store.all()], ["circle"])

    def test_clear_it_removes_only_the_newest_shape(self):
        self.eng.clear({})
        self.eng.draw({"do": "draw", "shape": "circle", "at": {"mark": "m1"}})
        self.eng.draw({"do": "draw", "shape": "arrow", "at": {"mark": "m2"}, "to": {"mark": "m3"}})
        r = commands.run(self.eng, "clear that")
        self.assertEqual(len(r["cleared"]), 1)
        self.assertEqual([d.shape for d in self.eng.store.all()], ["circle"])

    def test_clear_all_and_shape(self):
        self.eng.clear({})
        self.eng.draw({"do": "draw", "shapes": [{"shape": "circle", "at": {"mark": "m1"}}, {"shape": "circle", "at": {"mark": "m2"}},
                                                {"shape": "box", "at": {"mark": "m3"}}]})
        commands.run(self.eng, "remove the circles")
        self.assertEqual([d.shape for d in self.eng.store.all()], ["box"])
        r = commands.run(self.eng, "clear the annotations")
        self.assertTrue(r["ok"])
        self.assertEqual(self.eng.store.items, {})

    def test_edit_by_voice_changes_the_newest_shape(self):
        self.eng.clear({})
        self.eng.draw({"do": "draw", "shape": "circle", "at": {"mark": "m1"}})
        before = self.eng.store.last().rendered.anchor_rect
        self.assertTrue(commands.run(self.eng, "draw that again bigger")["ok"])
        self.assertEqual(self.eng.store.last().spec["scale"], 1.4)
        self.assertTrue(commands.run(self.eng, "make it red")["ok"])
        self.assertEqual(self.eng.store.last().spec["color"], "danger")
        self.assertTrue(commands.run(self.eng, "move it left")["ok"])
        self.assertEqual(self.eng.store.last().spec["shift"], [-60.0, 0.0])
        self.assertIsNotNone(before)

    def test_clear_with_nothing_is_ok_and_pen_phrase_runs(self):
        self.eng.clear({})
        self.assertIsNone(commands.run(self.eng, "next"))
        self.assertIsNone(commands.run(self.eng, "clear it"))
        r = commands.run(self.eng, "let me draw")
        self.assertTrue(r["ok"])
        self.assertIsNotNone(self.eng.pen)
        n = len(self.ev)
        self.assertTrue(commands.run(self.eng, "done")["ok"])
        self.assertEqual(self.ev[n][1]["op"], "pen_finish")


if __name__ == "__main__":
    unittest.main()
