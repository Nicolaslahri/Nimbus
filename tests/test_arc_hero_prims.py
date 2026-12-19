"""The numeric primitive export of ArcHero.js (what the GPU shader draws) matches the Canvas painters: runs tests/arc/hero_prims.test.js."""
import os, shutil, subprocess, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@unittest.skipUnless(shutil.which("node"), "node not installed")
class HeroPrims(unittest.TestCase):
    def test_hero_prims(self):
        for t in ("hero.test.js", "hero_prims.test.js"):
            r = subprocess.run(["node", os.path.join(ROOT, "tests", "arc", t)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
