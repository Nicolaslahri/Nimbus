"""Every learning module loads, registers once, and never duplicates a hook."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import learning  # noqa: E402
from learning import core  # noqa: E402
from learning.testing import temp_learner  # noqa: E402


class Registry(unittest.TestCase):
    def test_all_modules_load(self):
        self.assertEqual(learning.LOAD_ERRORS, {})

    def test_every_module_has_register(self):
        self.assertEqual([n for n, m in learning.MODULES.items() if not callable(getattr(m, "register", None))], [])

    def test_modules_import_only_core(self):
        bad = []
        for n in learning.MODULES:
            src = open(os.path.join(os.path.dirname(learning.__file__), n + ".py"), encoding="utf-8").read()
            if "import nimbusd" in src or "from nimbusd" in src:
                bad.append(n)
        self.assertEqual(bad, [])

    def test_register_all_no_duplicate_hooks(self):
        with temp_learner(load_modules=True) as L:
            self.assertEqual(L.errors, [])
            for ev in core.EVENTS:
                names = [(getattr(f, "__module__", ""), getattr(f, "__qualname__", repr(f))) for f in L.handlers(ev)]
                self.assertEqual(len(names), len(set(names)), ev)

    def test_register_twice_is_idempotent(self):
        with temp_learner() as L:
            for m in learning.MODULES.values():
                m.register(L)
            before = {e: len(L.handlers(e)) for e in core.EVENTS}
            for m in learning.MODULES.values():
                m.register(L)
            self.assertEqual(before, {e: len(L.handlers(e)) for e in core.EVENTS})

    def test_missing_service_is_a_stub(self):
        with temp_learner() as L:
            self.assertFalse(L.service("conflict"))
            self.assertIsNone(L.service("conflict").resolve(1, 2, 3))
            L.register_service("x", object())
            self.assertTrue(L.service("x"))

    def test_package_exports_contract(self):
        for n in ("Trust", "Kind", "Status", "Risk", "Origin", "TurnCtx", "Item", "Draft", "Match", "Plan", "Verdict",
                  "Signal", "Episode", "Store", "Learner", "make_test_learner", "open", "get"):
            self.assertTrue(hasattr(learning, n), n)


if __name__ == "__main__":
    unittest.main()
