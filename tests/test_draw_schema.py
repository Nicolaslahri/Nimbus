import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from drawing import compat, prompt, schema
from drawing.store import Drawing, DrawStore


def ids():
    n = [0]

    def f():
        n[0] += 1
        return f"d{n[0]}"
    return f


class Schema(unittest.TestCase):
    def test_every_shape_validates(self):
        for sh in schema.SHAPES:
            a = {"do": "draw", "shape": sh, "at": {"n": 1}, "to": {"n": 2}, "text": "hi", "points": [[1, 1], [5, 5]]}
            sp, er = schema.normalize(a)
            self.assertEqual(er, [], sh)
            self.assertEqual(sp[0]["shape"], sh)

    def test_requirements(self):
        for bad in ({"shape": "arrow", "at": {"n": 1}}, {"shape": "callout", "at": {"n": 1}}, {"shape": "circle"},
                    {"shape": "ink", "points": [[1, 1]]}, {"shape": "circle", "at": {"n": 1}, "color": "pink"},
                    {"shape": "circle", "at": {"n": 1}, "animate": "spin"}):
            self.assertTrue(schema.normalize({"do": "draw", **bad})[1], bad)

    def test_ids_assigned_and_kept(self):
        sp, _ = schema.normalize({"do": "draw", "shapes": [{"shape": "box", "at": {"n": 1}},
                                                           {"shape": "box", "at": {"n": 2}, "id": "mine"}]}, new_id=ids())
        self.assertEqual([s["id"] for s in sp], ["d1", "mine"])

    def test_off_image_px_rejected(self):
        a = {"do": "draw", "shape": "circle", "at": {"px": [1300, 10]}}
        sp, er = schema.normalize(a, image=(1280, 720))
        self.assertEqual(sp, [])
        self.assertIn("outside", er[0])
        self.assertEqual(schema.normalize({"do": "draw", "shape": "circle", "at": {"px": [10, 10]}}, image=(1280, 720))[1], [])
        sp, er = schema.normalize({"do": "draw", "shape": "box", "at": {"px": [1200, 10], "wh": [200, 20]}}, image=(1280, 720))
        self.assertTrue(er)
        sp, er = schema.normalize({"do": "draw", "shape": "ink", "points": [[1, 1], [-4, 9]]}, image=(1280, 720))
        self.assertTrue(er)

    def test_color_tokens_and_hex(self):
        sp, er = schema.normalize({"do": "draw", "shape": "box", "at": {"n": 1}, "color": "#FF00AA"})
        self.assertEqual(sp[0]["color"], "#ff00aa")
        self.assertEqual(schema.normalize({"do": "draw", "shape": "box", "at": {"n": 1}, "color": "danger"})[1], [])

    def test_bare_anchor_strings(self):
        self.assertEqual(schema.anchor_of("m7"), {"mark": "m7"})
        self.assertEqual(schema.anchor_of([3, 4]), {"px": [3.0, 4.0]})
        with self.assertRaises(schema.SchemaError):
            schema.anchor_of("whatever")


class Compat(unittest.TestCase):
    def test_v1_fields(self):
        b = compat.upgrade_v1({"shape": "circle", "x": 10, "y": 20, "r": 30})
        self.assertEqual(b["at"], {"px": [10, 20], "wh": [0, 0]})
        self.assertEqual(b["radius_px"], 30.0)
        b = compat.upgrade_v1({"shape": "box", "x": 1, "y": 2, "w": 3, "h": 4})
        self.assertEqual(b["at"], {"px": [1, 2], "wh": [3, 4]})
        b = compat.upgrade_v1({"shape": "line", "x": 1, "y": 2, "x2": 5, "y2": 6})
        self.assertEqual(b["to"], {"px": [5, 6]})
        b = compat.upgrade_v1({"shape": "text", "text": "a", "x": 1, "y": 2, "box": True})
        self.assertEqual(b["at"], {"px": [1, 2]})
        self.assertAlmostEqual(b["fill"], 0.96)

    def test_v2_untouched(self):
        a = {"shape": "box", "at": {"n": 1}, "x": 5, "y": 5}
        self.assertEqual(compat.upgrade_v1(a)["at"], {"n": 1})

    def test_clear(self):
        self.assertTrue(compat.is_v1_clear({"do": "draw", "shape": "clear"}))
        self.assertFalse(compat.is_v1_clear({"do": "draw", "shape": "box"}))
        self.assertEqual(compat.v1_clear({"shape": "clear", "group": "t"}), {"do": "clear_drawing", "group": "t"})

    def test_v1_end_to_end(self):
        sp, er = schema.normalize({"do": "draw", "shape": "arrow", "x": 1, "y": 2, "x2": 30, "y2": 40}, image=(100, 100))
        self.assertEqual(er, [])
        self.assertEqual(sp[0]["at"], {"px": [1.0, 2.0]})


def spec(**kw):
    return schema.normalize({"do": "draw", "shape": "circle", "at": {"mark": "m7"}, "id": "d3", **kw})[0][0]


class Store(unittest.TestCase):
    def test_edit_recolour_scale_move(self):
        st = DrawStore()
        st.add(Drawing("d3", spec()))
        d = st.edit("d3", {"color": "danger"})
        self.assertEqual(d.spec["color"], "danger")
        st.edit("d3", {"bigger": True})
        self.assertAlmostEqual(st.get("d3").spec["scale"], 1.4)
        st.edit("d3", {"dx": 10, "dy": -5})
        st.edit("d3", {"dx": 10})
        self.assertEqual(st.get("d3").spec["shift"], [20.0, -5.0])
        self.assertEqual(st.get("d3").spec["id"], "d3")
        self.assertEqual(st.get("d3").spec["shape"], "circle")

    def test_edit_errors(self):
        st = DrawStore()
        st.add(Drawing("d3", spec()))
        with self.assertRaises(schema.SchemaError):
            st.edit("d3", {"color": "pink"})
        self.assertNotIn("pink", str(st.get("d3").spec))
        with self.assertRaises(KeyError):
            st.edit("nope", {})

    def test_context_line(self):
        st = DrawStore()
        st.add(Drawing("d3", spec(text="Save")))
        line = st.context_lines()[0]
        self.assertTrue(line.startswith("d3 circle on mark m7"), line)
        self.assertIn('text "Save"', line)

    def test_tutorial_group_lines(self):
        st = DrawStore()
        for i in (1, 2):
            st.add(Drawing(f"d{i}", schema.normalize({"do": "draw", "shape": "badge", "at": {"n": i}, "group": "t", "step": i})[0][0]))
        lines = st.context_lines()
        self.assertIn("[t step 1/2 current]", lines[0])
        self.assertIn("[t step 2/2]", lines[1])

    def test_max_live_drops_oldest_loose(self):
        st = DrawStore(max_live=2)
        for i in range(3):
            st.add(Drawing(f"d{i}", spec(), created=float(i)))
        self.assertEqual(sorted(st.items), ["d1", "d2"])


class Prompt(unittest.TestCase):
    def test_sections(self):
        p = prompt.build_prompt()
        for sh in schema.SHAPES:
            self.assertIn(sh, p)
        for w in ("draw_edit", "clear_drawing", "your_drawings", "group", "step", "blur", "drawn_region", '"ok":false'):
            self.assertIn(w, p)
        self.assertNotIn("{SHAPES}", p)
        self.assertEqual(prompt.DRAW_PROMPT, p)

    def test_custom_shapes(self):
        self.assertIn("Shapes: box circle.", prompt.build_prompt(("box", "circle")))

    def test_note(self):
        self.assertEqual(prompt.your_drawings_note([]), {})
        self.assertEqual(len(prompt.your_drawings_note([str(i) for i in range(20)])["your_drawings"]), 12)


if __name__ == "__main__":
    unittest.main()
