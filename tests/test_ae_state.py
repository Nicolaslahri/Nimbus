import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import time
import unittest

from ae import core, state  # noqa: F401
from ae.core import Context, SkillError, match, run_command, run_tool


def L(i, name, typ="footage", sel=False, **kw):
    return dict({"index": i, "name": name, "type": typ, "selected": sel, "inPoint": 0, "outPoint": 5, "enabled": True}, **kw)


def comp(**kw):
    return dict({"id": 7, "name": "Main", "width": 1920, "height": 1080, "pixelAspect": 1, "fps": 29.97, "frameRate": 29.97,
                 "duration": 12.5, "time": 1.5, "workStart": 0, "workEnd": 12.5, "workAreaStart": 0, "workAreaDuration": 12.5,
                 "numLayers": 3}, **kw)


def snap(selected=(), props=(), layers=None, **kw):
    layers = layers or [L(1, "Title", "text"), L(2, "Bar", "shape"), L(3, "BG", "solid")]
    layers = [dict(l, selected=l["index"] in selected) for l in layers]
    return dict({"project": {"name": "Promo.aep", "path": "C:\\Promo.aep", "dirty": False}, "activeKind": "comp", "comp": comp(),
                 "layers": layers, "more": False, "selection": list(selected), "selectedProperties": list(props), "renderQueue": 0}, **kw)


class Fake:
    def __init__(self, s):
        self.s, self.calls = s, []

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append((fn, args))
        assert fn == "aeSnapshot", fn
        return self.s


def ask(phrase, s):
    f = Fake(s)
    m = match(phrase)
    assert m, phrase
    return run_command(m[0], m[1], Context(call=f)), f


POS = {"layer": 1, "path": ["ADBE Transform Group", "ADBE Position"], "name": "Position", "numKeys": 3, "selectedKeys": [1, 3],
       "propertyValueType": 6417, "canSetExpression": True, "isGroup": False}
OPA = dict(POS, layer=2, path=["ADBE Transform Group", "ADBE Opacity"], name="Opacity", numKeys=0, selectedKeys=[])


class Phrases(unittest.TestCase):
    def test_every_example_routes_to_ae_state(self):
        names = {c.name for c in core.COMMANDS if c.module == "ae.state"}
        self.assertEqual(names, {"ae_what_comp", "ae_what_selected", "ae_which_layer", "ae_list_layers", "ae_comp_length", "ae_now_time"})
        for c in core.COMMANDS:
            if c.module == "ae.state":
                for ex in c.examples:
                    self.assertEqual(match(ex)[0].name, c.name, ex)

    def test_phrase_variants(self):
        for p, n in [("What comp is this?", "ae_what_comp"), ("hey nimbus what's the current comp", "ae_what_comp"), ("which comp is open", "ae_what_comp"),
                     ("what's selected", "ae_what_selected"), ("which layers are selected", "ae_which_layer"),
                     ("what layer is selected", "ae_which_layer"), ("Kaunsa layer selected hai", "ae_which_layer"),
                     ("kaun sa layer selected hai?", "ae_which_layer"), ("list all layers", "ae_list_layers"), ("show me the layers", "ae_list_layers"),
                     ("how long is this comp", "ae_comp_length"), ("what's the duration", "ae_comp_length"),
                     ("what time am i at", "ae_now_time"), ("where's the playhead", "ae_now_time"), ("what frame am i on", "ae_now_time")]:
            self.assertEqual(match(p)[0].name, n, p)

    def test_does_not_steal_unrelated_phrases(self):
        for p in ("what is the weather", "fade this out", "select all layers", "how long is this song"):
            m = match(p)
            self.assertTrue(m is None or m[0].module != "ae.state", p)

    def test_one_round_trip_per_request(self):
        for p in ("what comp is this", "list layers", "what is selected", "what time am i at", "how long is this comp"):
            _, f = ask(p, snap(selected=[1]))
            self.assertEqual([c[0] for c in f.calls], ["aeSnapshot"], p)
            self.assertEqual(json.loads(f.calls[0][1]["optionsJson"]), {"light": True})


class Answers(unittest.TestCase):
    def test_comp(self):
        r, _ = ask("what comp is this", snap())
        self.assertEqual(r, "Main, 1920x1080 at 29.97 fps, 12.5 s in Promo.aep.")
        r, _ = ask("what comp is this", snap(project={"name": None}))
        self.assertEqual(r, "Main, 1920x1080 at 29.97 fps, 12.5 s.")

    def test_length_and_time(self):
        self.assertEqual(ask("how long is this comp", snap())[0], "12.5 s, 375 frames at 29.97 fps.")
        self.assertEqual(ask("what time am i at", snap())[0], "1.5 s, frame 45 at 29.97 fps.")

    def test_which_layer_zero_one_many(self):
        self.assertEqual(ask("which layer is selected", snap())[0], "No layer is selected.")
        self.assertEqual(ask("which layer is selected", snap(selected=[2]))[0], "Layer 2: Bar (shape).")
        self.assertEqual(ask("kaunsa layer selected hai", snap(selected=[1, 3]))[0], "2 layers selected: 1 Title, 3 BG.")
        many = [L(i, f"L{i}") for i in range(1, 9)]
        r = ask("which layer is selected", snap(selected=range(1, 9), layers=many))[0]
        self.assertEqual(r, "8 layers selected: 1 L1, 2 L2, 3 L3, 4 L4, 5 L5 and 3 more.")

    def test_selected_prefers_properties_across_layers(self):
        r = ask("what is selected", snap(selected=[1, 2], props=[POS, OPA]))[0]
        self.assertEqual(r, "2 properties selected on 2 layers: Position, Opacity, 2 keys selected.")
        r = ask("what is selected", snap(selected=[1], props=[POS]))[0]
        self.assertEqual(r, "1 property selected on layer 1: Position, 2 keys selected.")
        group = dict(POS, isGroup=True, numKeys=None, selectedKeys=[])
        self.assertEqual(ask("what is selected", snap(selected=[1], props=[group]))[0], "Layer 1: Title (text).")
        self.assertEqual(ask("what is selected", snap())[0], "Nothing is selected in Main.")

    def test_list_layers(self):
        self.assertEqual(ask("list layers", snap())[0], "3 layers: 1 Title, 2 Bar, 3 BG.")
        big = [L(i, f"L{i}") for i in range(1, 15)]
        s = snap(layers=big)
        s["comp"]["numLayers"] = 14
        self.assertTrue(ask("list layers", s)[0].endswith("12 L12, and 2 more."))
        s = snap()
        s["layers"], s["comp"]["numLayers"] = [], 0
        self.assertEqual(ask("list layers", s)[0], "Main has no layers.")

    def test_no_comp(self):
        for p in ("what comp is this", "list layers", "what time am i at"):
            with self.assertRaises(SkillError) as e:
                ask(p, {"project": {"name": None}, "activeKind": "none", "comp": None, "layers": []})
            self.assertIn("no composition", str(e.exception))
        with self.assertRaises(SkillError) as e:
            ask("what comp is this", {"activeKind": "footage", "comp": None})
        self.assertIn("footage", str(e.exception))

    def test_several_project_items_selected(self):
        with self.assertRaises(SkillError) as e:
            ask("what comp is this", {"activeKind": "none", "comp": None, "layers": [], "projectSelection": 3})
        self.assertIn("click one composition", str(e.exception))

    def test_now_time_uses_display_start(self):
        s = snap()
        s["comp"]["displayStartTime"] = 10
        self.assertEqual(ask("what time am i at", s)[0], "1.5 s, frame 345 at 29.97 fps.")

    def test_answers_are_one_short_sentence(self):
        for p in ("what comp is this", "what is selected", "which layer is selected", "list layers", "how long is this comp", "what time am i at"):
            r = ask(p, snap(selected=[1, 2], props=[POS, OPA]))[0]
            self.assertLess(len(r), 160, r)
            self.assertEqual(r.count(". "), 0, r)

    def test_fast(self):
        s = snap(selected=[1], layers=[L(i, f"L{i}") for i in range(1, 501)])
        t = time.perf_counter()
        for _ in range(20):
            ask("list layers", s)
        self.assertLess((time.perf_counter() - t) / 20, 0.15)


class ToolTests(unittest.TestCase):
    def run_tool(self, s, **args):
        f = Fake(s)
        return run_tool("ae_state", args, Context(call=f)), f

    def test_comp_default_is_light(self):
        r, f = self.run_tool(snap(selected=[3]))
        self.assertEqual(r["comp"]["name"], "Main")
        self.assertEqual(r["selection"], [{"index": 3, "name": "BG", "type": "solid"}])
        self.assertNotIn("layers", r)
        self.assertEqual(json.loads(f.calls[0][1]["optionsJson"]), {"light": True})
        self.assertIn("1920x1080", r["summary"])

    def test_layers_are_full(self):
        r, f = self.run_tool(snap(), what="layers")
        self.assertEqual(len(r["layers"]), 3)
        self.assertFalse(r["more"])
        self.assertEqual(json.loads(f.calls[0][1]["optionsJson"]), {"light": False})
        r, f = self.run_tool(snap(), what="all", light=True)
        self.assertEqual(json.loads(f.calls[0][1]["optionsJson"]), {"light": True})

    def test_no_comp_is_data_not_error(self):
        r, _ = self.run_tool({"comp": None, "activeKind": "none"})
        self.assertIn("no composition", r["summary"])
        r, _ = self.run_tool({"comp": None, "activeKind": "footage"})
        self.assertIn("footage", r["summary"])

    def test_snapshot_read_makes_no_undo_entry(self):
        from ae.core import HISTORY
        before = list(HISTORY.items)
        ctx = Context(call=Fake(snap()))
        with ctx.group("read only"):
            ctx.snapshot(fresh=True)
        self.assertEqual(HISTORY.items, before)

    def test_bad_what(self):
        with self.assertRaises(SkillError):
            self.run_tool(snap(), what="everything")

    def test_found_by_search(self):
        self.assertIn("ae_state", [t["name"] for t in core.find_tools("which layer is selected in the comp", limit=5)])


if __name__ == "__main__":
    unittest.main()
