"""The shared fake After Effects: its own node self-test (index invalidation, ease array sizes, 1-based vs 0-based, undo
balance, parent maths, ...), the Python-side FakeAE / make_comp helpers, and the GUESS bookkeeping."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import os
import re
import shutil
import subprocess
import unittest

from ae.core import Context, SkillError
from ae.testing import FakeAE, make_comp, no_comp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = shutil.which("node")


class NodeSelfTest(unittest.TestCase):
    def test_fake_selftest_passes(self):
        if not NODE:
            self.skipTest("node not installed")
        r = subprocess.run([NODE, os.path.join(ROOT, "tests", "ae_fake_selftest.cjs")], cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        m = re.search(r"(\d+) passed", r.stdout)
        self.assertTrue(m and int(m.group(1)) >= 25, r.stdout)

    def test_every_guess_in_the_fake_is_listed_for_the_laptop_run(self):
        with open(os.path.join(ROOT, "tests", "ae_fake.cjs"), encoding="utf-8") as f:
            ids = set(re.findall(r"GUESS\[(G\d+)\]", f.read()))
        with open(os.path.join(ROOT, "tests", "fixtures", "ae_real", "README.md"), encoding="utf-8") as f:
            readme = f.read()
        listed = set(re.findall(r"^\| (G\d+) \|", readme, re.M))
        self.assertTrue(ids, "the fake should mark its guesses")
        self.assertEqual(sorted(ids - listed), [], "GUESS ids missing from tests/fixtures/ae_real/README.md")
        self.assertEqual(sorted(listed - ids), [], "README rows whose GUESS no longer exists in the fake")
        for row in re.findall(r"^\| (G\d+) \|(.*)$", readme, re.M):
            self.assertGreaterEqual(row[1].count("|"), 3, f"{row[0]}: needs 'Fake does', 'How to confirm' and 'Real AE' columns")


class MakeComp(unittest.TestCase):
    def test_shape_matches_the_snapshot_contract(self):
        c = make_comp(layers=["Title", ("BG", 1, 4), {"name": "N", "type": "null", "parent": 1}], fps=24, size=(1280, 720), time=2, selected=["BG"])
        self.assertEqual(c["comp"]["fps"], 24)
        self.assertEqual((c["comp"]["width"], c["comp"]["height"]), (1280, 720))
        self.assertEqual(c["comp"]["time"], 2.0)
        self.assertEqual(c["comp"]["workEnd"], 10.0)
        self.assertEqual([layer["index"] for layer in c["layers"]], [1, 2, 3])     # 1-based, top first
        self.assertEqual(c["selection"], [2])
        self.assertEqual((c["layers"][1]["inPoint"], c["layers"][1]["outPoint"]), (1.0, 4.0))
        self.assertEqual(c["layers"][2]["parent"], 1)
        self.assertEqual(c["layers"][2]["type"], "null")
        for k in ("index", "name", "type", "selected", "inPoint", "outPoint", "startTime", "parent", "enabled", "solo", "shy", "locked", "label"):
            self.assertIn(k, c["layers"][0])

    def test_selection_by_index_and_properties(self):
        c = make_comp(layers=["A", "B"], selected=[2], selected_properties=[(2, ["ADBE Transform Group", "ADBE Opacity"], "Opacity", 3)])
        self.assertEqual(c["selection"], [2])
        p = c["selectedProperties"][0]
        self.assertEqual((p["layer"], p["path"], p["name"], p["numKeys"], p["isGroup"]), (2, ["ADBE Transform Group", "ADBE Opacity"], "Opacity", 3, False))

    def test_no_comp(self):
        n = no_comp()
        self.assertIsNone(n["comp"])
        self.assertEqual(n["layers"], [])


class Fake(unittest.TestCase):
    def test_snapshot_is_built_in_and_light_mode_trims(self):
        f = FakeAE(make_comp(layers=["A", "B"], selected=["A"]))
        ctx = f.context()
        full = ctx.snapshot()
        self.assertIn("stretch", full["layers"][0])
        light = ctx.snapshot(fresh=True, light=True)
        self.assertNotIn("stretch", light["layers"][0])
        self.assertEqual(light["layers"][0]["name"], "A")
        self.assertEqual(len(f.called("aeSnapshot")), 2)

    def test_unregistered_call_raises_naming_the_function(self):
        f = FakeAE()
        with self.assertRaises(SkillError) as e:
            f.context().ae("aeNope", {"x": 1})
        self.assertIn("aeNope", str(e.exception))
        self.assertIn('"x": 1', str(e.exception))

    def test_on_value_and_callable_and_called(self):
        f = FakeAE()
        f.on("aeA", {"v": 1}).on("aeB", lambda a: {"echo": a})
        ctx = f.context()
        self.assertEqual(ctx.ae("aeA"), {"v": 1})
        self.assertEqual(ctx.ae("aeB", {"q": 2}), {"echo": {"q": 2}})
        self.assertEqual(f.called("aeB"), [{"q": 2}])
        self.assertEqual(f.names(), ["aeA", "aeB"])

    def test_batch_runs_steps_through_handlers_and_stops_on_error(self):
        import aftereffects
        f = FakeAE()
        f.on("ok", lambda a: {"n": a.get("n", 0)})

        def boom(a):
            raise aftereffects.AEError("nope")
        f.on("boom", boom)
        ctx = f.context()
        self.assertEqual(ctx.batch([("ok", {"n": 1}), ("ok", {"n": 2})]), [{"n": 1}, {"n": 2}])
        with self.assertRaises(SkillError) as e:
            ctx.batch([("ok", {}), ("boom", {}), ("ok", {})])
        self.assertIn("step 2 (boom) failed: nope", str(e.exception))
        self.assertEqual(len(f.called("ok")), 3)                                    # the third step never ran
        out = ctx.batch([("boom", {}), ("ok", {"n": 5})], stop_on_error=False)
        self.assertFalse(out[0]["ok"])
        self.assertEqual(out[1], {"n": 5})
        raw = f("aeBatch", {"stepsJson": json.dumps([{"fn": "aeBatch", "args": {}}]), "stopOnError": False})
        self.assertEqual(raw["results"][0]["error"], "no nested batches")

    def test_context_kwargs_pass_through(self):
        ctx = FakeAE().context(approved=True, text="hi")
        self.assertIsInstance(ctx, Context)
        self.assertTrue(ctx.approved)
        self.assertEqual(ctx.text, "hi")


if __name__ == "__main__":
    unittest.main()
