"""tools/smoke_checks/pr_features.py: every phrase reaches its own skill, every skill with commands has a live smoke check,
and the check turns refusals into SKIP, approval asks into PASS and host errors into failures."""
import glob
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import editing  # noqa: E402,F401
from editing import core  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402
from smoke_checks import pr_features as pf  # noqa: E402

NOT_LIVE = {"workflows": "composes the other skills and exports, no host call of its own"}


class Coverage(unittest.TestCase):
    def test_every_phrase_reaches_its_module(self):
        for module, _label, phrase, _mut, _prep in pf.FEATURES:
            got = core.match(phrase)
            self.assertTrue(got, phrase)
            self.assertEqual(got[0].module, "editing." + module, phrase)

    def test_every_skill_with_commands_has_a_smoke_check(self):
        have = {m for m, *_ in pf.FEATURES}
        for f in glob.glob(os.path.join(ROOT, "tools", "smoke_checks", "pr_*.py")):
            have.add(os.path.basename(f)[3:-3])
        have |= {"ripple", "repeat", "socialzoom", "snapshot", "undo", "bridge", "capabilities"}
        modules = {c.module.split(".")[-1] for c in core.COMMANDS}
        missing = sorted(m for m in modules - have if m not in NOT_LIVE)
        self.assertEqual(missing, [], "skills with commands but no live smoke check")

    def test_mutating_checks_say_so(self):
        for name, _fn, meta in pf.CHECKS:
            self.assertIn("open_sequence", meta["needs"], name)
        self.assertTrue(any(m.get("mutates") for _n, _f, m in pf.CHECKS))


class Running(unittest.TestCase):
    def fake(self):
        fk = FakePremiere(make_timeline(video=[[("A", 0, 10), ("B", 10, 20)]]))
        fk.on("setPlayheadPosition", {"seconds": 5})
        fk.on("selectClip", {"ok": True})
        return fk

    def check(self, module, phrase):
        row = next(r for r in pf.FEATURES if r[0] == module and r[2] == phrase)
        return pf._one(module, phrase, row[4])

    def test_host_error_fails(self):
        fk = self.fake()                    # no handler for the skill's host call: FakePremiere raises
        with self.assertRaises(Exception):
            self.check("clipprops", "set opacity to 50")(fk)

    def test_refusal_is_a_skip(self):
        fk = self.fake()
        fk.timeline["tracks"]["video"] = [{"index": 0, "clips": []}]
        got = self.check("jlcuts", "j cut")(fk)
        self.assertIsInstance(got, tuple)
        self.assertEqual(got[0], "skip")

    def test_unmatched_phrase_is_a_failure(self):
        with self.assertRaises(AssertionError):
            pf._one("gaps", "blah blah nothing", None)(self.fake())


if __name__ == "__main__":
    unittest.main()
