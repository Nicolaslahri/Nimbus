"""Runs the node tests for push-sw.js and push.js."""
import os
import shutil
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PushJs(unittest.TestCase):
    def test_node_suite(self):
        r = subprocess.run(["node", "--test", os.path.join(HERE, "push_js.test.mjs")],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()
