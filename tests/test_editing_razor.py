"""Razor ladder: cuts.py reports the form that worked to the capability table; host files only razor through _nimbusRazorAt."""
import json
import os
import re
import shutil
import subprocess
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import editing  # noqa: E402
from editing import cuts, match, run_command  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

HOST = os.path.join(ROOT, "integrations", "premiere", "panel", "src", "host", "nimbus")


def rig(form="timecode", verified=True):
    tl = make_timeline(video=[[("A", 0, 20)]], audio=[[("A", 0, 20)]], playhead=5.0)
    fake = FakePremiere(tl)

    def apply(args):
        plan = json.loads(args["planJson"])
        return {"razors": [{"type": r["type"], "index": r["index"], "time": r["time"], "status": "cut"} for r in plan["razors"]],
                "removed": [], "shifted": [], "problems": [] if verified else ["V1: no razor form worked"], "undoSteps": len(plan["razors"]),
                "verified": verified, "razorForm": form}
    fake.on("nimbusCutsApply", apply)
    return fake, fake.context()


class Reporting(unittest.TestCase):
    def fake_caps(self):
        mod = types.ModuleType("editing.capabilities")
        mod.report = mock.Mock()
        return mod

    def test_cut_reports_winning_form(self):
        mod = self.fake_caps()
        fake, ctx = rig("timecode")
        with mock.patch.dict(sys.modules, {"editing.capabilities": mod}):
            out = run_command(*match("cut here on targeted tracks"), ctx=ctx)
        self.assertIn("Cut", out)
        mod.report.assert_called_once_with("razor_form", "timecode", True)

    def test_each_form_is_reported_as_is(self):
        for form in ("ticks", "clone_trim"):
            mod = self.fake_caps()
            fake, ctx = rig(form)
            with mock.patch.dict(sys.modules, {"editing.capabilities": mod}):
                run_command(*match("cut at 10 seconds"), ctx=ctx)
            mod.report.assert_called_once_with("razor_form", form, True)

    def test_already_an_edit_reports_nothing(self):
        mod = self.fake_caps()
        with mock.patch.dict(sys.modules, {"editing.capabilities": mod}):
            cuts.report_razor_form({"razorForm": "none"})
            cuts.report_razor_form({"razorForm": None})
            cuts.report_razor_form({})
        mod.report.assert_not_called()

    def test_works_when_capabilities_is_missing_or_broken(self):
        fake, ctx = rig("timecode")
        with mock.patch.dict(sys.modules, {"editing.capabilities": None}):   # None makes the import raise ImportError
            self.assertIn("Cut", run_command(*match("cut here on targeted tracks"), ctx=ctx))
        mod = self.fake_caps()
        mod.report.side_effect = RuntimeError("disk full")
        fake, ctx = rig("ticks")
        with mock.patch.dict(sys.modules, {"editing.capabilities": mod}):
            self.assertIn("Cut", run_command(*match("cut here on targeted tracks"), ctx=ctx))

    def test_unverified_cut_is_an_error(self):
        fake, ctx = rig("timecode", verified=False)
        with self.assertRaises(editing.SkillError):
            run_command(*match("cut at 10 seconds"), ctx=ctx)


class Phrases(unittest.TestCase):
    def test_split_here_on_v2_routes_to_cuts(self):
        cmd, slots = match("split here on v2")
        self.assertEqual(cmd.name, "cuts_named_tracks")
        self.assertEqual(slots["tracks"], "v2")
        cmd, slots = match("cut at 10 seconds")
        self.assertEqual(cmd.name, "cuts_at_time")


class HostFiles(unittest.TestCase):
    def test_no_skill_calls_qe_razor_directly(self):
        for name in ("cuts", "fillers", "multicam", "takes", "silence", "speed"):
            text = open(os.path.join(HOST, name + ".jsx"), encoding="utf-8").read()
            self.assertIsNone(re.search(r"\.razor\(", text), name + ".jsx still calls razor() itself")
            self.assertIn("_nimbusRazorAt(", text, name)

    def test_ladder_lives_in_one_file(self):
        text = open(os.path.join(HOST, "01_razor.jsx"), encoding="utf-8").read()
        for needle in ("function _nimbusRazorTimecode", "function _nimbusRazorAt", "function razorClip", "function razorAllTracks",
                       "_nimbusCap", "clone_trim", "UNVERIFIED"):
            self.assertIn(needle, text)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_node_suite(self):
        for name in ("razor", "cuts", "fillers", "multicam", "takes", "silence", "speed"):
            r = subprocess.run(["node", os.path.join(ROOT, "tests", f"editing_{name}.cjs")], capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, name + ": " + r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
