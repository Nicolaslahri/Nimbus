"""The After Effects skill registry as a whole, plus every node test (tests/ae_*.cjs) so one Python run covers both halves.

  - every ae module imports (ae.LOAD_ERRORS is empty)
  - every instant command has examples, and each example routes to ITS OWN command (not swallowed by an earlier one)
  - tool names are unique (inside ae and against the Premiere registry) and well formed
  - tests/ae_host.cjs bundles the same host source as aftereffects.host_source()
  - each tests/ae_*.cjs runs under node as its own subtest
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import glob
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = shutil.which("node")
NOT_TESTS = {"ae_host.cjs", "ae_fake.cjs"}       # shared modules, not runnable tests


class Registry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ae
        cls.ae = ae

    def test_every_module_loads(self):
        self.assertEqual(self.ae.LOAD_ERRORS, {}, self.ae.LOAD_ERRORS)

    def test_commands_have_handlers_patterns_and_examples(self):
        problems = []
        for c in self.ae.COMMANDS:
            if not callable(c.handler):
                problems.append(f"{c.name}: handler is not callable")
            if not c.sources:
                problems.append(f"{c.name} ({c.module}): no patterns")
            if not c.examples:
                problems.append(f"{c.name} ({c.module}): no examples")
            try:
                c.patterns
            except Exception as e:  # noqa: BLE001
                problems.append(f"{c.name} ({c.module}): pattern does not compile: {e}")
        self.assertEqual(problems, [], "\n" + "\n".join(problems))

    def test_every_example_routes_to_its_own_command(self):
        wrong = []
        for c in self.ae.COMMANDS:
            for ex in c.examples:
                m = self.ae.match(ex)
                if m is None:
                    wrong.append(f"{c.name} ({c.module}): {ex!r} matches no command")
                elif m[0] is not c:
                    wrong.append(f"{c.name} ({c.module}): {ex!r} is taken by {m[0].name} ({m[0].module}, priority {m[0].priority})")
        self.assertEqual(wrong, [], "\n" + "\n".join(wrong))

    def test_no_example_is_swallowed_by_an_earlier_command(self):
        """Same check from the other side: walk COMMANDS in match order; an example must not match anything ahead of its own command."""
        from editing.core import normalize
        bad = []
        order = list(self.ae.COMMANDS)
        for i, c in enumerate(order):
            for ex in c.examples:
                t = normalize(ex)
                for rw in list(self.ae.REWRITERS):
                    t = rw(t)
                for earlier in order[:i]:
                    if earlier is not c and any(rx.match(t) for rx in earlier.patterns):
                        bad.append(f"{ex!r} ({c.name}) is swallowed by earlier {earlier.name} ({earlier.module})")
                        break
        self.assertEqual(bad, [], "\n" + "\n".join(bad))

    def test_tool_names_are_unique_and_well_formed(self):
        names = [t.name for t in self.ae.TOOLS.values()]
        self.assertEqual(len(names), len(set(names)))
        for key, t in self.ae.TOOLS.items():
            self.assertEqual(key, t.name)
            self.assertRegex(t.name, r"^[a-z][a-z0-9_]*$", f"tool name {t.name!r}")
            self.assertTrue(t.description.strip(), f"{t.name}: no description")
            self.assertTrue(callable(t.handler), t.name)
        try:
            import editing
        except Exception:  # noqa: BLE001  the Premiere registry is optional here
            return
        clash = sorted(set(names) & set(getattr(editing, "TOOLS", {}) or {}))
        self.assertEqual(clash, [], f"tool names also used by the Premiere skills: {clash}")

    def test_command_names_are_unique_per_module(self):
        seen = {}
        dupes = []
        for c in self.ae.COMMANDS:
            k = (c.module, c.name)
            if k in seen:
                dupes.append(f"{c.name} registered twice in {c.module}")
            seen[k] = c
        self.assertEqual(dupes, [])

    def test_node_bundle_equals_python_host_source(self):
        if not NODE:
            self.skipTest("node not installed")
        import aftereffects
        r = subprocess.run([NODE, "-e", "process.stdout.write(require('./tests/ae_host.cjs')())"], cwd=ROOT, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
        self.assertEqual(r.stdout.decode("utf-8"), aftereffects.host_source())


class NodeTests(unittest.TestCase):
    def test_every_ae_cjs_passes(self):
        if not NODE:
            self.skipTest("node not installed")
        files = sorted(f for f in glob.glob(os.path.join(ROOT, "tests", "ae_*.cjs")) if os.path.basename(f) not in NOT_TESTS)
        self.assertTrue(files, "no tests/ae_*.cjs found")
        for f in files:
            with self.subTest(os.path.basename(f)):
                r = subprocess.run([NODE, f], cwd=ROOT, capture_output=True, text=True, timeout=180)
                out = (r.stdout + r.stderr).strip()
                self.assertEqual(r.returncode, 0, f"{os.path.basename(f)} exited {r.returncode}:\n{out[-1500:]}")


if __name__ == "__main__":
    unittest.main()
