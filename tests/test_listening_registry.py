import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import subprocess
import sys
import unittest
from pathlib import Path

from voice import listening
from voice.listening import core as C
from voice.listening import testing as T

ROOT = Path(__file__).resolve().parent.parent


class Registry(unittest.TestCase):
    def setUp(self):
        self._saved = dict(C.REGISTRY)

    def tearDown(self):
        C.REGISTRY.clear()
        C.REGISTRY.update(self._saved)

    def test_register_and_build_by_name(self):
        @C.register("dummy")
        class Dummy(C.StageBase):
            name = "dummy"
        ctx = T.make_ctx()
        st = C.build("dummy", ctx)
        self.assertIsInstance(st, Dummy)
        self.assertIsInstance(st, C.Stage)
        st.start(ctx)
        self.assertTrue(st.health().ok)
        st.stop()
        st.reset()
        st.reset()
        self.assertFalse(st.health().ok)

    def test_factory_function_and_unknown(self):
        C.register("f")(lambda ctx: C.StageBase(ctx))
        self.assertIsInstance(C.build("f", T.make_ctx()), C.StageBase)
        with self.assertRaises(C.UnknownStage) as cm:
            C.build("nope", T.make_ctx())
        self.assertIn("f", str(cm.exception))
        self.assertIsInstance(cm.exception, KeyError)

    def test_stagebase_beats_heartbeat(self):
        class S(C.StageBase):
            name = "s"
        ctx = T.make_ctx()
        ctx.beats.register("s", 1.0)
        s = S()
        s.start(ctx)
        ctx.clock.advance(2)
        self.assertEqual(ctx.beats.stale(), ["s"])
        s.beat()
        self.assertEqual(ctx.beats.stale(), [])
        self.assertEqual(s.health().last_beat, 2.0)


class PackageLoading(unittest.TestCase):
    def test_core_names_reexported(self):
        for n in ("Config", "PhaseMachine", "Decision", "register", "FakeClock"):
            self.assertTrue(hasattr(listening, n), n)

    def test_modules_listed_and_state_is_consistent(self):
        self.assertEqual(len(listening.MODULES), 29)
        seen = set(listening.LOADED) | set(listening.MISSING) | set(listening.LOAD_ERRORS)
        self.assertEqual(seen, set(listening.MODULES))

    def test_broken_module_is_isolated(self):
        code = (
            "import sys, pathlib, types\n"
            "import importlib.abc, importlib.machinery\n"
            "class F(importlib.abc.MetaPathFinder, importlib.abc.Loader):\n"
            "    def find_spec(self, name, path, target=None):\n"
            "        if name.endswith('listening.vad'):\n"
            "            return importlib.machinery.ModuleSpec(name, self)\n"
            "        if name.endswith('listening.aec'):\n"
            "            return importlib.machinery.ModuleSpec(name, self)\n"
            "    def create_module(self, spec): return None\n"
            "    def exec_module(self, m):\n"
            "        if m.__name__.endswith('vad'): raise RuntimeError('boom')\n"
            "        if m.__name__.endswith('aec'): import numpy_not_here\n"
            "sys.meta_path.insert(0, F())\n"
            "import voice.listening as L\n"
            "print(sorted(L.LOAD_ERRORS))\n"
            "print(hasattr(L, 'Config'))\n"
        )
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT))
        lines = out.stdout.split("\n")
        self.assertEqual(lines[0], "['aec', 'vad']", out.stderr)
        self.assertEqual(lines[1], "True")

    def test_modules_import_only_from_core(self):
        """Rule: sibling modules never import each other (except testing/core)."""
        import re
        allowed = {"core", "testing"}
        pat = re.compile(r"^\s*(?:from\s+\.(\w+)\s+import|from\s+\.\s+import\s+(\w+)|import\s+voice\.listening\.(\w+))", re.M)
        bad = []
        for p in (ROOT / "voice" / "listening").glob("*.py"):
            if p.name in ("__init__.py", "core.py", "testing.py"):
                continue
            for m in pat.finditer(p.read_text(encoding="utf-8")):
                tgt = m.group(1) or m.group(2) or m.group(3)
                if tgt not in allowed:
                    bad.append((p.name, tgt))
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
