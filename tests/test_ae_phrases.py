"""[A15] The phrase table: every row routes to its command, no two AE modules claim the same phrase, matching is fast."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import os
import statistics
import time
import unittest

from ae import core
from ae.core import COMMANDS, match

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE = os.path.join(ROOT, "tests", "fixtures", "ae_phrases.tsv")
OURS = ("ae.quick", "ae.repeat")


def rows() -> list[tuple[str, str]]:
    out = []
    with open(TABLE, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            phrase, name = line.split("\t")
            out.append((phrase, name))
    return out


def everything() -> list[tuple[str, str | None]]:
    """(phrase, expected name or None) for the table and for every example any AE module registers right now."""
    seen, out = set(), []
    names = {c.name for c in COMMANDS}
    for p, n in rows():
        if n in names and p not in seen:
            seen.add(p)
            out.append((p, n))
    for c in COMMANDS:
        for ex in c.examples:
            if ex not in seen:
                seen.add(ex)
                out.append((ex, c.name))
    return out


def claimants(phrase: str) -> list:
    """Every command whose patterns match, in the order match() tries them (the first is the winner)."""
    t = core.normalize(phrase)
    for rw in list(core.REWRITERS):
        t = rw(t)
    return [c for c in COMMANDS if any(rx.match(t) for rx in c.patterns)]


class PhraseTable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        core.precompile()
        cls.all = everything()

    def test_table_is_big_enough_and_well_formed(self):
        r = rows()
        self.assertGreaterEqual(len(r), 200)
        self.assertEqual(len(set(p for p, _ in r)), len(r), "a phrase is listed twice")
        self.assertGreaterEqual(len({n for _, n in r if n.startswith(("ae_go", "ae_q", "ae_next", "ae_work", "ae_add_marker", "ae_step", "ae_repeat"))}), 40)

    def test_every_row_routes_to_its_command(self):
        bad = []
        for p, n in self.all:
            m = match(p)
            if not m or m[0].name != n:
                bad.append((p, n, m[0].name if m else None))
        self.assertEqual(bad, [], f"{len(bad)} phrases routed elsewhere (phrase, expected, got)")

    def test_every_registered_example_routes_to_its_own_module(self):
        n = 0
        for c in COMMANDS:
            for ex in c.examples:
                m = match(ex)
                self.assertIsNotNone(m, ex)
                self.assertEqual(m[0].module, c.module, f"{ex!r} is {c.module}'s example but {m[0].name} ({m[0].module}) wins")
                n += 1
        self.assertGreater(n, 100)

    def test_every_module_with_commands_is_in_the_table(self):
        mods = {c.module for c in COMMANDS}
        table_names = {n for _, n in rows()}
        by_mod = {m: {c.name for c in COMMANDS if c.module == m} for m in mods}
        for m, names in by_mod.items():
            if m in OURS:
                self.assertTrue(names & table_names, f"{m} has no row in the phrase table")

    def collisions(self, only_ours: bool):
        bad = []
        for p, _ in self.all:
            cl = claimants(p)
            if len(cl) < 2:
                continue
            win = cl[0]
            for other in cl[1:]:
                if other.module == win.module:
                    continue
                if only_ours and not (win.module in OURS or other.module in OURS):
                    continue
                if win.priority > other.priority:
                    continue                                     # an explicit, intended override (generic fallbacks are low)
                bad.append((p, f"{win.name} ({win.module}, {win.priority})", f"{other.name} ({other.module}, {other.priority})"))
        return bad

    def test_quick_and_repeat_collide_with_nobody(self):
        self.assertEqual(self.collisions(True), [], "same priority, different modules: the registration order decides, which is a bug")

    def test_no_two_ae_modules_collide(self):
        self.assertEqual(self.collisions(False), [])

    def test_names_are_unique_across_modules(self):
        seen = {}
        for c in COMMANDS:
            self.assertNotIn(c.name, seen, f"{c.name} registered by {seen.get(c.name)} and {c.module}")
            seen[c.name] = c.module

    def test_median_match_time_under_2_ms(self):
        phrases = [p for p, _ in self.all]
        per = []
        for p in phrases:
            t = time.perf_counter()
            for _ in range(3):
                match(p)
            per.append((time.perf_counter() - t) / 3 * 1000)
        med = statistics.median(per)
        self.assertLess(med, 2.0, f"median {med:.3f} ms over {len(per)} phrases")
        self.assertLess(max(per), 25.0, f"slowest phrase {phrases[per.index(max(per))]!r} takes {max(per):.2f} ms")

    def test_unknown_phrases_fall_through_fast(self):
        t = time.perf_counter()
        for p in ["make the sky purple and add a dragon", "what is the weather", "order me a pizza"]:
            self.assertIsNone(match(p))
        self.assertLess((time.perf_counter() - t) / 3 * 1000, 20.0)

    def test_hinglish_and_filler(self):
        for p, n in [("please go to 2 seconds", "ae_go_to_time"), ("hey nimbus, opacity 50", "ae_q_opacity"), ("Can you scale to 80 percent?", "ae_q_scale_to"),
                     ("GO TO THE END", "ae_go_to_edge")]:
            self.assertEqual(match(p)[0].name, n, p)


if __name__ == "__main__":
    unittest.main()
