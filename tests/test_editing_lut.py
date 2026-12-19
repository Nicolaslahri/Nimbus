"""LUT file handling for the colorlog/lut skill: name resolution, extension and existence checks, and the lut.jsx host script
(node, fake two-property Lumetri). Paths use os.path / pathlib so the same tests run on Windows (wtest.sh)."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from editing import colorlog as C  # noqa: E402
from editing.core import SkillError  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Paths(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lib = Path(self.tmp.name) / "Lüts with spaces"
        (self.lib / "Sub Folder").mkdir(parents=True)
        for n in ("Café Noir.cube", "Sub Folder/Teal Orange.3dl", "Sub Folder/Faded.look", "readme.txt", "Warm.cube", "Warm Film Long.cube"):
            (self.lib / n).write_text("x")
        self.folders = [self.lib]

    def tearDown(self):
        self.tmp.cleanup()

    def test_resolve_by_name_ignores_case_punctuation_and_extension(self):
        for text, want in [("cafe noir", None), ("Café Noir", "Café Noir.cube"), ("café-noir.cube", "Café Noir.cube"),
                           ("teal orange", "Teal Orange.3dl"), ("faded", "Faded.look")]:
            if want is None:
                with self.assertRaises(SkillError):           # accents are not folded away: say so instead of guessing
                    C.resolve_lut(text, self.folders)
                continue
            self.assertEqual(os.path.basename(C.resolve_lut(text, self.folders)), want)

    def test_exact_beats_prefix_beats_contains(self):
        self.assertEqual(os.path.basename(C.resolve_lut("warm", self.folders)), "Warm.cube")
        self.assertEqual(os.path.basename(C.resolve_lut("film", self.folders)), "Warm Film Long.cube")

    def test_full_path_with_spaces_and_non_ascii(self):
        p = str(self.lib / "Café Noir.cube")
        self.assertEqual(C.resolve_lut(p, self.folders), p)
        self.assertEqual(C.validate_lut_file(p), p)

    def test_bad_extension_missing_file_and_empty_are_refused(self):
        for bad, text in [(str(self.lib / "readme.txt"), "not a LUT file"), (str(self.lib / "gone.cube"), "no such LUT file"), ("", "which LUT")]:
            with self.assertRaises(SkillError) as e:
                C.validate_lut_file(bad)
            self.assertIn(text, str(e.exception))
        with self.assertRaises(SkillError):
            C.resolve_lut(str(self.lib / "gone.cube"), self.folders)

    def test_unknown_name_lists_what_exists(self):
        with self.assertRaises(SkillError) as e:
            C.resolve_lut("nothing like it", self.folders)
        self.assertIn("Café Noir", str(e.exception))

    def test_explicit_conversion_lut_is_checked_for_kind(self):
        with self.assertRaises(SkillError):
            C.ensure_conversion_lut(C.PROFILES["slog3"], str(self.lib / "readme.txt"))
        path, how = C.ensure_conversion_lut(C.PROFILES["slog3"], str(self.lib / "Warm.cube"))
        self.assertEqual(how, "given")


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class HostScript(unittest.TestCase):
    def test_lut_jsx_under_node(self):
        p = subprocess.run(["node", os.path.join(ROOT, "tests", "editing_lut.cjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("lut.jsx ok", p.stdout)


class Smoke(unittest.TestCase):
    def test_smoke_file_runs_against_a_recording(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("pr_lut", os.path.join(ROOT, "tools", "smoke_checks", "pr_lut.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        state = {"input": "", "look": ""}

        def call(fn, args=None, timeout=30):
            args = args or {}
            if fn == "nimbusTimeline":
                return {"tracks": {"video": [{"index": 0, "clips": [{"index": 0, "name": "A", "start": 0.0}]}]}}
            if fn == "nimbusLutProbe":
                return {"hasLumetri": True, "slots": {"input": {"ok": True, "lookup": "name+relative"}, "look": {"ok": True, "lookup": "name+relative"}}}
            if fn == "lumetriApplyLUT":
                if not args["lutPath"].endswith(".cube"):
                    raise RuntimeError("lumetriApplyLUT: not a LUT file (need .cube)")
                if not os.path.isfile(args["lutPath"]):
                    raise RuntimeError("lumetriApplyLUT: LUT file not found")
                state["input"] = args["lutPath"]
                return {"verified": True, "shows": os.path.basename(args["lutPath"]), "lookup": "name+relative"}
            if fn == "nimbusColorlogApply":
                op = json.loads(args["opsJson"])[0]
                state[op["lut"]["slot"]] = op["lut"]["path"]
                return {"results": [{"lutVerified": True, "lutAfter": os.path.basename(op["lut"]["path"]), "lutLookup": "name+relative"}]}
            if fn == "nimbusExportFrame":
                spec = json.loads(args["specJson"])
                with open(spec["outputPath"], "wb") as f:
                    f.write(b"graded-pixels" if state["input"] else b"plain-pixels")
                return {"outputPath": spec["outputPath"], "bytes": 10}
            if fn == "nimbusColorlogRead":
                return {"results": [{"inputLut": state["input"] + "/", "look": state["look"] + "/"}]}
            if fn == "nimbusLutClearSlot":
                state[args["slot"]] = ""
                return {"cleared": True}
            raise AssertionError(fn)
        import json
        self.assertGreaterEqual(len(m.CHECKS), 3)
        for name, fn, meta in m.CHECKS:
            out = fn(call)
            self.assertFalse(isinstance(out, tuple) and out[0] == "skip", name)
        self.assertEqual(state, {"input": "", "look": ""})


if __name__ == "__main__":
    unittest.main()
