"""[A03] ae/resolve.py: layer phrases, property table, value parsing, aliases, commands. No After Effects needed."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import os
import sys
import tempfile
import types
import unittest

from ae import core, resolve
from ae.core import Context, SkillError, match, run_command, run_tool


def comp_snap(layers, selected=(), project="C:\\proj\\shop.aep", w=1920, h=1080, fps=30):
    """layers: list of (name, type) or (name, type, label), top layer first. selected: names."""
    rows = []
    for i, spec in enumerate(layers):
        name, typ = spec[0], spec[1]
        rows.append({"index": i + 1, "name": name, "type": typ, "selected": name in selected, "inPoint": 0, "outPoint": 10,
                     "startTime": 0, "parent": None, "enabled": True, "solo": False, "shy": False, "locked": False,
                     "label": spec[2] if len(spec) > 2 else 0})
    return {"project": project, "comp": {"id": 1, "name": "Main", "width": w, "height": h, "fps": fps, "duration": 10},
            "layers": rows, "selectedProperties": []}


class Fake:
    def __init__(self, handlers=None):
        self.calls, self.handlers = [], handlers or {}

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append((fn, args))
        h = self.handlers.get(fn)
        if h is None:
            raise AssertionError(f"unexpected bridge call {fn}")
        return h(args) if callable(h) else h


STD = [("Logo", "ShapeLayer"), ("Title", "TextLayer"), ("Subtitle", "TextLayer"), ("Null 1", "NullLayer"),
       ("BG", "SolidLayer", 1), ("Footage.mp4", "AVLayer"), ("Cam", "CameraLayer")]


def ctx_for(layers=STD, selected=(), fake=None, **kw):
    c = Context(call=fake or Fake())
    c.set_snapshot(comp_snap(layers, selected, **kw))
    return c


def rj():
    with open(resolve.alias_path(), encoding="utf-8") as fh:
        return json.load(fh)


class Home(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
        os.environ["HOME"] = os.environ["USERPROFILE"] = self.tmp.name

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def idx(self, c, phrase):
        return [l["index"] for l in resolve.layers(c, phrase)]


class Selection(Home):
    def test_this_and_friends_are_the_selection(self):
        for p in ("this", "these", "it", "selected", None, "", "the selected layers", "This."):
            self.assertEqual(self.idx(ctx_for(selected=("Title", "BG")), p), [2, 5], p)

    def test_nothing_selected_asks_a_question(self):
        with self.assertRaises(SkillError) as e:
            resolve.layers(ctx_for(), "this")
        self.assertTrue(str(e.exception).startswith("which layer?"))
        self.assertIn("Logo, Title, Subtitle", str(e.exception))

    def test_long_list_is_cut(self):
        many = [(f"L{i}", "ShapeLayer") for i in range(20)]
        with self.assertRaises(SkillError) as e:
            resolve.layers(ctx_for(many), None)
        self.assertIn("and 12 more", str(e.exception))

    def test_no_comp_and_no_layers(self):
        c = Context(call=Fake()); c.set_snapshot({"project": "p", "comp": None, "layers": []})
        with self.assertRaisesRegex(SkillError, "open a composition"):
            resolve.layers(c, "this")
        with self.assertRaisesRegex(SkillError, "no layers"):
            resolve.layers(ctx_for([]), "this")

    def test_no_bridge_call_needed(self):
        f = Fake()
        c = ctx_for(selected=("Logo",), fake=f)
        resolve.layers(c, "the title"); resolve.layers(c, "layer 2"); resolve.layers(c, "all text layers")
        self.assertEqual(f.calls, [])


class Names(Home):
    def test_exact_case_insensitive(self):
        self.assertEqual(self.idx(ctx_for(), "LOGO"), [1])
        self.assertEqual(self.idx(ctx_for(), "the title layer"), [2])
        self.assertEqual(self.idx(ctx_for(), "bg"), [5])
        self.assertEqual(self.idx(ctx_for(), "Footage.mp4"), [6])

    def test_fuzzy_typo_and_partial(self):
        self.assertEqual(self.idx(ctx_for(), "tital"), [2])
        self.assertEqual(self.idx(ctx_for(), "the sub title"), [3])
        self.assertEqual(self.idx(ctx_for(), "footage"), [6])
        self.assertEqual(self.idx(ctx_for(), "camera"), [7])

    def test_fuzzy_tie_lists_candidates(self):
        L = [("Logo v2", "ShapeLayer"), ("Logo bg", "ShapeLayer"), ("Title", "TextLayer")]
        with self.assertRaises(SkillError) as e:
            resolve.layers(ctx_for(L), "logo")
        m = str(e.exception)
        self.assertIn("Logo v2 (layer 1, shape)", m)
        self.assertIn("Logo bg (layer 2, shape)", m)
        self.assertTrue(m.startswith("which layer"))

    def test_tie_broken_by_selection(self):
        L = [("Logo v2", "ShapeLayer"), ("Logo bg", "ShapeLayer")]
        self.assertEqual(self.idx(ctx_for(L, selected=("Logo bg",)), "logo"), [2])

    def test_duplicate_exact_names_ask(self):
        L = [("Logo", "ShapeLayer"), ("Logo", "ShapeLayer"), ("Title", "TextLayer")]
        with self.assertRaisesRegex(SkillError, r"Logo \(layer 1, shape\) or Logo \(layer 2, shape\)"):
            resolve.layers(ctx_for(L), "logo")

    def test_no_match_asks(self):
        with self.assertRaises(SkillError) as e:
            resolve.layers(ctx_for(), "zebra crossing")
        self.assertIn("which layer is 'zebra crossing'?", str(e.exception))

    def test_several_names(self):
        self.assertEqual(self.idx(ctx_for(), "logo and title"), [1, 2])
        self.assertEqual(self.idx(ctx_for(), "the title, the bg"), [2, 5])

    def test_camel_case_names(self):
        L = [("HeroLogo", "ShapeLayer"), ("EndCard", "TextLayer")]
        self.assertEqual(self.idx(ctx_for(L), "hero logo"), [1])
        self.assertEqual(self.idx(ctx_for(L), "end card"), [2])


class Indexes(Home):
    def test_layer_n_is_one_based_as_ae_shows(self):
        self.assertEqual(self.idx(ctx_for(), "layer 1"), [1])
        self.assertEqual(self.idx(ctx_for(), "layer 3"), [3])
        self.assertEqual(self.idx(ctx_for(), "layer 7"), [7])
        self.assertEqual(self.idx(ctx_for(), "layer three"), [3])
        self.assertEqual(self.idx(ctx_for(), "the 2nd layer"), [2])
        self.assertEqual(self.idx(ctx_for(), "third layer"), [3])
        self.assertEqual(self.idx(ctx_for(), "layer number 4"), [4])

    def test_guards(self):
        with self.assertRaisesRegex(SkillError, "count from 1"):
            resolve.layers(ctx_for(), "layer 0")
        with self.assertRaisesRegex(SkillError, "no layer 8, this comp has 7 layers"):
            resolve.layers(ctx_for(), "layer 8")

    def test_snapshot_without_index_gets_one_based(self):
        c = Context(call=Fake()); s = comp_snap(STD)
        for r in s["layers"]:
            del r["index"]
        c.set_snapshot(s)
        self.assertEqual(self.idx(c, "layer 1"), [1])
        self.assertEqual(self.idx(c, "title"), [2])

    def test_top_bottom(self):
        self.assertEqual(self.idx(ctx_for(), "top layer"), [1])
        self.assertEqual(self.idx(ctx_for(), "the bottom layer"), [7])
        self.assertEqual(self.idx(ctx_for(), "last layer"), [7])

    def test_above_below(self):
        self.assertEqual(self.idx(ctx_for(selected=("Title",)), "the layer above"), [1])
        self.assertEqual(self.idx(ctx_for(selected=("Title",)), "the layer below"), [3])
        self.assertEqual(self.idx(ctx_for(selected=("Title", "Subtitle")), "above"), [1])
        self.assertEqual(self.idx(ctx_for(selected=("Title", "Subtitle")), "below"), [4])
        with self.assertRaisesRegex(SkillError, "nothing above"):
            resolve.layers(ctx_for(selected=("Logo",)), "layer above")
        with self.assertRaisesRegex(SkillError, "nothing below"):
            resolve.layers(ctx_for(selected=("Cam",)), "the layer below")
        with self.assertRaisesRegex(SkillError, "^which layer"):
            resolve.layers(ctx_for(), "the layer above")


class Groups(Home):
    def test_all(self):
        self.assertEqual(self.idx(ctx_for(), "all layers"), list(range(1, 8)))
        self.assertEqual(self.idx(ctx_for(), "everything"), list(range(1, 8)))

    def test_types(self):
        c = ctx_for()
        self.assertEqual(self.idx(c, "all text layers"), [2, 3])
        self.assertEqual(self.idx(c, "all shape layers"), [1])
        self.assertEqual(self.idx(c, "all nulls"), [4])
        self.assertEqual(self.idx(c, "all solids"), [5])
        self.assertEqual(self.idx(c, "every text layer"), [2, 3])
        self.assertEqual(self.idx(c, "text layers"), [2, 3])
        self.assertEqual(self.idx(c, "all cameras"), [7])
        self.assertEqual(self.idx(c, "all footage"), [6])

    def test_type_with_none(self):
        with self.assertRaisesRegex(SkillError, "no light layers"):
            resolve.layers(ctx_for(), "all lights")

    def test_adjustment_flag(self):
        s = comp_snap([("Adj", "SolidLayer"), ("Sol", "SolidLayer")])
        s["layers"][0]["adjustment"] = True
        c = Context(call=Fake()); c.set_snapshot(s)
        self.assertEqual(self.idx(c, "all adjustment layers"), [1])
        self.assertEqual(self.idx(c, "all solids"), [2])

    def test_everything_except(self):
        c = ctx_for()
        self.assertEqual(self.idx(c, "everything except bg"), [1, 2, 3, 4, 6, 7])
        self.assertEqual(self.idx(c, "all layers except the title"), [1, 3, 4, 5, 6, 7])
        self.assertEqual(self.idx(c, "everything but layer 1"), [2, 3, 4, 5, 6, 7])
        self.assertEqual(self.idx(c, "everything except logo and title"), [3, 4, 5, 6, 7])

    def test_label_colours(self):
        L = [("A", "ShapeLayer", 1), ("B", "ShapeLayer", 9), ("C", "ShapeLayer", "Red")]
        self.assertEqual(self.idx(ctx_for(L), "all red layers"), [1, 3])
        self.assertEqual(self.idx(ctx_for(L), "green layers"), [2])
        with self.assertRaisesRegex(SkillError, "no blue layers"):
            resolve.layers(ctx_for(L), "all blue layers")

    def test_a_layer_actually_named_like_a_type(self):
        L = [("Text", "ShapeLayer"), ("Other", "TextLayer")]
        self.assertEqual(self.idx(ctx_for(L), "text"), [1])
        self.assertEqual(self.idx(ctx_for(L), "all text layers"), [2])


class Aliases(Home):
    def test_set_resolve_forget(self):
        c = ctx_for(selected=("Logo",))
        snap = c.snapshot()
        resolve.set_alias(snap, "the Logo ", snap["layers"][4])   # alias "logo" -> BG, shadows nothing wrong
        self.assertEqual(self.idx(ctx_for(), "the logo"), [5])
        self.assertTrue(resolve.forget_alias(snap, "logo"))
        self.assertEqual(self.idx(ctx_for(), "the logo"), [1])
        self.assertFalse(resolve.forget_alias(snap, "logo"))

    def test_file_is_per_project(self):
        c = ctx_for()
        resolve.set_alias(c.snapshot(), "hero", c.snapshot()["layers"][1])
        d = rj()
        self.assertEqual(d["projects"]["C:/proj/shop.aep"]["hero"]["layer"], "Title")
        other = ctx_for(project="C:\\proj\\other.aep")
        with self.assertRaises(SkillError):
            resolve.layers(other, "the hero")
        self.assertEqual(self.idx(c, "hero"), [2])
        self.assertTrue(resolve.alias_path().startswith(self.tmp.name))

    def test_project_as_dict(self):
        c = ctx_for(project={"name": "x.aep", "path": "D:/x.aep"})
        resolve.set_alias(c.snapshot(), "hero", c.snapshot()["layers"][1])
        self.assertIn("D:/x.aep", rj()["projects"])

    def test_corrupt_file_is_ignored(self):
        os.makedirs(os.path.dirname(resolve.alias_path()))
        with open(resolve.alias_path(), "w") as fh:
            fh.write("{nope")
        c = ctx_for()
        self.assertEqual(resolve.aliases(c.snapshot()), {})
        resolve.set_alias(c.snapshot(), "hero", c.snapshot()["layers"][0])
        self.assertEqual(self.idx(c, "hero"), [1])

    def test_renamed_layer_found_through_comment(self):
        c0 = ctx_for()
        resolve.set_alias(c0.snapshot(), "logo", c0.snapshot()["layers"][0])
        L = [("Brand Mark", "ShapeLayer")] + STD[1:]
        f = Fake({"aeAliasFind": lambda a: {"index": 1, "name": "Brand Mark"}})
        c = ctx_for(L, fake=f)
        self.assertEqual(self.idx(c, "the logo"), [1])
        self.assertEqual(f.calls, [("aeAliasFind", {"alias": "logo"})])
        # healed: next time no bridge call
        f2 = Fake()
        self.assertEqual(self.idx(ctx_for(L, fake=f2), "logo"), [1])
        self.assertEqual(f2.calls, [])

    def test_renamed_and_comment_gone_asks(self):
        c0 = ctx_for()
        resolve.set_alias(c0.snapshot(), "logo", c0.snapshot()["layers"][0])
        c = ctx_for(STD[1:], fake=Fake({"aeAliasFind": lambda a: None}))
        with self.assertRaisesRegex(SkillError, "used to be Logo.*which layer"):
            resolve.layers(c, "logo")

    def test_alias_beats_exact_name(self):
        c = ctx_for()
        resolve.set_alias(c.snapshot(), "title", c.snapshot()["layers"][4])
        self.assertEqual(self.idx(c, "title"), [5])


class Commands(Home):
    def do(self, text, c):
        m = match(text)
        self.assertIsNotNone(m, text)
        return m[0].name, run_command(*m, ctx=c)

    def test_patterns_route(self):
        for text, name, slots in [
            ("call this the logo", "ae_alias_set", {"alias": "logo"}),
            ("Call it logo", "ae_alias_set", {"alias": "logo"}),
            ("this is the product", "ae_alias_set", {"alias": "product"}),
            ("isko logo bolo", "ae_alias_set", {"alias": "logo"}),
            ("forget the name logo", "ae_alias_forget", {"alias": "logo"}),
            ("select the logo", "ae_select_layers", {"what": "the logo"}),
            ("select all text layers", "ae_select_layers", {"what": "all text layers"}),
            ("select layer 3", "ae_select_layers", {"what": "layer 3"}),
            ("logo ko select karo", "ae_select_layers", {"what": "logo"}),
        ]:
            cmd, got = match(text)
            self.assertEqual(cmd.name, name, text)
            for k, v in slots.items():
                self.assertEqual(got[k], v, text)

    def test_select_does_not_steal_keyframe_phrases(self):
        for text in ("select all keyframes", "select the keyframes", "select every keyframe", "select all the masks"):
            m = match(text)
            self.assertTrue(m is None or m[0].name != "ae_select_layers", text)

    def test_call_this_the_logo_end_to_end(self):
        f = Fake({"aeAliasMark": {"ok": True}})
        c = ctx_for(selected=("Title",), fake=f)
        _, out = self.do("call this the hero", c)
        self.assertIn("Title (layer 2, text)", out)
        self.assertIn("'the hero'", out)
        self.assertEqual(f.calls, [("aeAliasMark", {"layerIndex": 2, "alias": "hero"})])
        self.assertEqual(self.idx(ctx_for(), "hero"), [2])

    def test_alias_needs_exactly_one_layer(self):
        with self.assertRaisesRegex(SkillError, "2 layers, which one"):
            self.do("call this the hero", ctx_for(selected=("Title", "BG"), fake=Fake({"aeAliasMark": {}})))
        with self.assertRaisesRegex(SkillError, "^which layer"):
            self.do("call this the hero", ctx_for())

    def test_alias_saved_even_if_host_mark_fails(self):
        def boom(a):
            raise SkillError("comment locked")
        _, out = self.do("this is the product", ctx_for(selected=("BG",), fake=Fake({"aeAliasMark": boom})))
        self.assertIn("could not mark the layer comment", out)
        self.assertEqual(self.idx(ctx_for(), "product"), [5])

    def test_unverified_comment_write_is_reported(self):
        _, out = self.do("this is the product", ctx_for(selected=("BG",), fake=Fake({"aeAliasMark": {"verified": False}})))
        self.assertIn("could not mark the layer comment", out)

    def test_forget_renamed_layer_strips_the_comment_via_find(self):
        c0 = ctx_for()
        resolve.set_alias(c0.snapshot(), "logo", c0.snapshot()["layers"][0])
        f = Fake({"aeAliasFind": {"index": 1, "name": "Brand Mark"}, "aeAliasMark": {"verified": True}})
        self.do("forget the name logo", ctx_for([("Brand Mark", "ShapeLayer")] + STD[1:], fake=f))
        self.assertIn(("aeAliasMark", {"layerIndex": 1, "alias": "logo", "remove": True}), f.calls)

    def test_duplicate_layer_names_use_the_comment_mark(self):
        c0 = ctx_for()
        resolve.set_alias(c0.snapshot(), "logo", c0.snapshot()["layers"][0])
        L = [("Logo", "ShapeLayer"), ("Logo", "ShapeLayer")] + STD[1:]
        c = ctx_for(L, fake=Fake({"aeAliasFind": {"index": 2, "name": "Logo"}}))
        self.assertEqual(self.idx(c, "logo"), [2])

    def test_position_on_3d_layer_gets_three_numbers(self):
        p = resolve.prop("position", three_d=True)
        self.assertEqual(resolve.value("100 pixels right", p, {})["value"], [100.0, 0.0, 0.0])

    def test_select_marks_snapshot_stale(self):
        c = ctx_for(fake=Fake({"aeResolveSelect": {"verified": True}}))
        self.do("select the logo", c)
        self.assertIsNone(c._snap)

    def test_forget(self):
        c = ctx_for(selected=("Title",), fake=Fake({"aeAliasMark": {}}))
        self.do("call this the hero", c)
        _, out = self.do("forget the name hero", ctx_for(fake=Fake({"aeAliasMark": {}})))
        self.assertIn("forgot", out)
        with self.assertRaisesRegex(SkillError, "no name 'hero'"):
            self.do("forget the name hero", ctx_for())

    def test_select(self):
        f = Fake({"aeResolveSelect": lambda a: {"verified": True, "selected": a["indices"]}})
        _, out = self.do("select all text layers", ctx_for(fake=f))
        self.assertEqual(f.calls, [("aeResolveSelect", {"indices": [2, 3]})])
        self.assertIn("2 layers", out)
        f = Fake({"aeResolveSelect": {"verified": True}})
        _, out = self.do("select layer 3", ctx_for(fake=f))
        self.assertEqual(f.calls[0][1], {"indices": [3]})
        self.assertIn("Subtitle (layer 3, text)", out)

    def test_select_unverified_is_not_claimed(self):
        with self.assertRaisesRegex(SkillError, "did not change"):
            self.do("select the logo", ctx_for(fake=Fake({"aeResolveSelect": {"verified": False}})))

    def test_tools(self):
        r = run_tool("ae_layers", {"phrase": "all text layers"}, ctx_for())
        self.assertEqual([l["index"] for l in r["layers"]], [2, 3])
        self.assertEqual(r["layers"][0]["text"], "Title (layer 2, text)")
        c = ctx_for(selected=("BG",), fake=Fake({"aeAliasMark": {}}))
        r = run_tool("ae_alias", {"action": "set", "alias": "back"}, c)
        self.assertEqual(r["index"], 5)
        self.assertEqual(run_tool("ae_alias", {"action": "list"}, ctx_for())["aliases"]["back"]["layer"], "BG")
        run_tool("ae_alias", {"action": "forget", "alias": "back"}, ctx_for(fake=Fake({"aeAliasMark": {}})))
        self.assertEqual(run_tool("ae_alias", {"action": "list"}, ctx_for())["aliases"], {})


class Describe(unittest.TestCase):
    def test_describe(self):
        self.assertEqual(resolve.describe({"name": "Logo", "index": 3, "type": "ShapeLayer"}), "Logo (layer 3, shape)")
        self.assertEqual(resolve.describe({"name": "x", "index": 1, "type": "text"}), "x (layer 1, text)")
        self.assertEqual(resolve.describe({"name": "x", "index": 1, "type": "AVLayer"}), "x (layer 1, footage)")
        self.assertEqual(resolve.describe({"name": "x", "index": 1, "type": "CameraLayer"}), "x (layer 1, camera)")


class Props(unittest.TestCase):
    TG = "ADBE Transform Group"

    def test_transform_table(self):
        for phrase, path, dims, unit in [
            ("position", "ADBE Position", 2, "px"), ("the position", "ADBE Position", 2, "px"),
            ("scale", "ADBE Scale", 2, "percent"), ("rotation", "ADBE Rotate Z", 1, "degrees"),
            ("opacity", "ADBE Opacity", 1, "percent"), ("anchor point", "ADBE Anchor Point", 2, "px"),
            ("its anchor", "ADBE Anchor Point", 2, "px"), ("transparency", "ADBE Opacity", 1, "percent"),
            ("the logo's size", "ADBE Scale", 2, "percent"),
        ]:
            p = resolve.prop(phrase) if phrase != "the logo's size" else resolve.prop("size")
            self.assertEqual(p["path"], [self.TG, path], phrase)
            self.assertEqual((p["dims"], p["unit"]), (dims, unit), phrase)

    def test_three_d_dims_and_rotations(self):
        self.assertEqual(resolve.prop("position", three_d=True)["dims"], 3)
        self.assertEqual(resolve.prop("scale", three_d=True)["dims"], 3)
        self.assertEqual(resolve.prop("rotation", three_d=True)["path"][-1], "ADBE Rotate Z")
        for ph, mn in (("x rotation", "ADBE Rotate X"), ("y rotation", "ADBE Rotate Y"), ("orientation", "ADBE Orientation")):
            p = resolve.prop(ph)
            self.assertEqual(p["path"], [self.TG, mn])
            self.assertTrue(p["needs_3d"])
        self.assertEqual(resolve.prop("orientation")["dims"], 3)

    def test_separated_dimensions(self):
        self.assertEqual(resolve.prop("x position")["path"], [self.TG, "ADBE Position_0"])
        self.assertEqual(resolve.prop("position y")["path"], [self.TG, "ADBE Position_1"])
        self.assertTrue(resolve.prop("y position")["needs_separated"])
        self.assertEqual(resolve.prop("x position")["dims"], 1)
        p = resolve.prop("position", separated=True)
        self.assertEqual(p["separated_paths"], [[self.TG, "ADBE Position_0"], [self.TG, "ADBE Position_1"]])
        self.assertEqual(len(resolve.prop("position", separated=True, three_d=True)["separated_paths"]), 3)
        self.assertNotIn("separated_paths", resolve.prop("position"))

    def test_audio_time_text(self):
        self.assertEqual(resolve.prop("audio levels")["path"], ["ADBE Audio Group", "ADBE Audio Levels"])
        self.assertEqual(resolve.prop("volume")["unit"], "dB")
        self.assertEqual(resolve.prop("time remap")["path"], ["ADBE Time Remapping"])
        self.assertEqual(resolve.prop("source text")["path"], ["ADBE Text Properties", "ADBE Text Document"])

    def test_masks(self):
        self.assertEqual(resolve.prop("mask path")["path"], ["ADBE Mask Parade", 1, "ADBE Mask Shape"])
        self.assertEqual(resolve.prop("mask 2 feather")["path"], ["ADBE Mask Parade", 2, "ADBE Mask Feather"])
        self.assertEqual(resolve.prop("mask opacity")["path"], ["ADBE Mask Parade", 1, "ADBE Mask Opacity"])
        self.assertEqual(resolve.prop("mask 3 expansion")["path"], ["ADBE Mask Parade", 3, "ADBE Mask Offset"])
        with self.assertRaisesRegex(SkillError, "from 1"):
            resolve.prop("mask 0 feather")

    def test_mutation_safe(self):
        resolve.prop("position")["path"].append("junk")
        self.assertEqual(len(resolve.prop("position")["path"]), 2)

    def test_unknown_and_empty(self):
        with self.assertRaisesRegex(SkillError, "don't know a property called 'zebra stripes'"):
            resolve.prop("the zebra stripes")
        with self.assertRaisesRegex(SkillError, "which property"):
            resolve.prop("")

    def test_effects_deferral(self):
        mod = types.ModuleType("ae.effects")
        mod.param = lambda phrase: {"path": ["ADBE Effect Parade", "ADBE Glo2", "ADBE Glo2-0003"], "dims": 1, "unit": "percent"} \
            if "glow" in phrase else (_ for _ in ()).throw(SkillError("no"))
        prev = sys.modules.get("ae.effects")
        sys.modules["ae.effects"] = mod
        try:
            p = resolve.prop("the glow intensity")
            self.assertEqual(p["path"][1], "ADBE Glo2")
            with self.assertRaisesRegex(SkillError, "don't know"):
                resolve.prop("blah")
            self.assertEqual(resolve.prop("position")["path"][-1], "ADBE Position")   # the table still wins
        finally:
            if prev is None:
                del sys.modules["ae.effects"]
            else:
                sys.modules["ae.effects"] = prev


class RealEffects(unittest.TestCase):
    def test_real_effects_module_is_used_when_present(self):
        try:
            import ae.effects  # noqa: F401
        except ImportError:
            self.skipTest("ae.effects not there yet")
        p = resolve.prop("the glow intensity")
        self.assertEqual(p["path"][0], "ADBE Effect Parade")
        self.assertEqual(resolve.prop("opacity")["path"], ["ADBE Transform Group", "ADBE Opacity"])   # transform table first


class Values(unittest.TestCase):
    COMP = {"width": 1920, "height": 1080, "fps": 24}

    def v(self, phrase, prop, **kw):
        return resolve.value(phrase, resolve.prop(prop, **kw), self.COMP)

    def test_percent(self):
        self.assertEqual(self.v("50 percent", "scale"), {"mode": "set", "value": [50.0, 50.0]})
        self.assertEqual(self.v("50%", "opacity"), {"mode": "set", "value": 50.0})
        self.assertEqual(self.v("fifty percent", "opacity"), {"mode": "set", "value": 50.0})
        self.assertEqual(self.v("to 120", "scale", three_d=True)["value"], [120.0] * 3)

    def test_multipliers(self):
        self.assertEqual(self.v("double", "scale"), {"mode": "mul", "value": 2.0})
        self.assertEqual(self.v("twice the size", "scale"), {"mode": "mul", "value": 2.0})
        self.assertEqual(self.v("half", "scale"), {"mode": "mul", "value": 0.5})
        self.assertEqual(self.v("half", "opacity"), {"mode": "set", "value": 50.0})

    def test_relative_scale(self):
        self.assertEqual(self.v("10 percent bigger", "scale"), {"mode": "mul", "value": 1.1})
        r = self.v("20 percent smaller", "scale")
        self.assertEqual(r["mode"], "mul")
        self.assertAlmostEqual(r["value"], 0.8)

    def test_position_keywords(self):
        for ph, xy in [("centre", [960, 540]), ("center", [960, 540]), ("top left", [0, 0]), ("top right", [1920, 0]),
                       ("bottom left", [0, 1080]), ("bottom right", [1920, 1080]), ("top", [960, 0]),
                       ("bottom", [960, 1080]), ("left", [0, 540]), ("right", [1920, 540]), ("top centre", [960, 0])]:
            self.assertEqual(self.v(ph, "position"), {"mode": "set", "value": [float(xy[0]), float(xy[1])]}, ph)

    def test_position_directions(self):
        self.assertEqual(self.v("100 pixels right", "position"), {"mode": "add", "value": [100.0, 0.0]})
        self.assertEqual(self.v("50 px left", "position")["value"], [-50.0, 0.0])
        self.assertEqual(self.v("20 up", "position")["value"], [0.0, -20.0])        # AE y grows downwards
        self.assertEqual(self.v("down 30", "position")["value"], [0.0, 30.0])
        self.assertEqual(self.v("100 pixels right and 50 down", "position")["value"], [100.0, 50.0])
        self.assertEqual(self.v("one hundred pixels right", "position")["value"], [100.0, 0.0])

    def test_position_explicit(self):
        self.assertEqual(self.v("500, 300", "position"), {"mode": "set", "value": [500.0, 300.0]})
        self.assertEqual(self.v("960 by 540", "position")["value"], [960.0, 540.0])
        self.assertEqual(self.v("x 100 y 200", "position")["value"], [100.0, 200.0])
        with self.assertRaisesRegex(SkillError, "x and y"):
            self.v("500", "position")
        self.assertEqual(self.v("500", "x position"), {"mode": "set", "value": 500.0})
        self.assertEqual(self.v("plus 200", "x position"), {"mode": "add", "value": 200.0})

    def test_anchor_is_layer_space(self):
        self.assertEqual(self.v("centre", "anchor point"), {"mode": "set", "fraction": [0.5, 0.5], "of": "layer"})
        self.assertEqual(self.v("top left", "anchor point")["fraction"], [0.0, 0.0])

    def test_rotation(self):
        self.assertEqual(self.v("45 degrees", "rotation"), {"mode": "set", "value": 45.0})
        self.assertEqual(self.v("minus 20", "rotation")["value"], -20.0)
        self.assertEqual(self.v("-20 degrees", "rotation")["value"], -20.0)
        self.assertEqual(self.v("a quarter turn", "rotation")["value"], 90.0)
        self.assertEqual(self.v("half turn", "rotation")["value"], 180.0)
        self.assertEqual(self.v("two turns", "rotation")["value"], 720.0)
        self.assertEqual(self.v("by 45", "rotation"), {"mode": "add", "value": 45.0})
        self.assertEqual(self.v("reduce by 10 degrees", "rotation"), {"mode": "add", "value": -10.0})

    def test_opacity_words(self):
        self.assertEqual(self.v("fully visible", "opacity")["value"], 100.0)
        self.assertEqual(self.v("invisible", "opacity")["value"], 0.0)
        self.assertEqual(self.v("increase by 10", "opacity"), {"mode": "add", "value": 10.0})

    def test_audio_and_time(self):
        self.assertEqual(self.v("-6 db", "audio levels"), {"mode": "set", "value": [-6.0, -6.0]})
        self.assertEqual(self.v("minus six", "volume")["value"], [-6.0, -6.0])
        self.assertEqual(self.v("mute", "audio levels")["value"], [-192.0, -192.0])
        self.assertEqual(self.v("2 seconds", "time remap")["value"], 2.0)
        self.assertEqual(self.v("12 frames", "time remap")["value"], 0.5)   # fps 24
        self.assertEqual(self.v("500 ms", "time remap")["value"], 0.5)

    def test_text_keeps_case(self):
        self.assertEqual(self.v('"Summer Sale 50% OFF"', "source text"), {"mode": "set", "value": "Summer Sale 50% OFF"})
        with self.assertRaises(SkillError):
            self.v("", "source text")

    def test_unreadable(self):
        with self.assertRaisesRegex(SkillError, "couldn't read a value"):
            self.v("banana", "rotation")
        with self.assertRaisesRegex(SkillError, "what value"):
            self.v("", "opacity")

    def test_defaults_without_comp(self):
        self.assertEqual(resolve.value("centre", resolve.prop("position"))["value"], [960.0, 540.0])


if __name__ == "__main__":
    unittest.main()
