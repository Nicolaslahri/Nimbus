"""Screen viewer in headless Chrome at phone size (390x844), loaded from file:// (no server, no network).
Skipped when no Chrome/Chromium is installed."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = "file://" + os.path.join(HERE, "screen_harness.html")
CHROME = next((c for c in (shutil.which(n) for n in ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser")) if c), None)


@unittest.skipUnless(CHROME, "no headless Chrome")
class Viewer(unittest.TestCase):
    def dump(self, scene):
        with tempfile.TemporaryDirectory() as prof:
            p = subprocess.run([CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", f"--user-data-dir={prof}",
                                "--window-size=390,844", "--virtual-time-budget=4000", "--dump-dom", f"{HARNESS}#{scene}"],
                               capture_output=True, text=True, timeout=60)
        return p.stdout

    def test_behaviour(self):
        dom = self.dump("test")
        m = re.search(r'<pre id="out"[^>]*>(.*?)</pre>', dom, re.S)
        self.assertIsNotNone(m, dom[:300])
        lines = m.group(1).strip().splitlines()
        self.assertGreaterEqual(len(lines), 15)
        bad = [l for l in lines if not l.startswith("ok")]
        self.assertEqual(bad, [], "\n".join(lines))

    def test_live_scene_shows_stop_and_frame(self):
        dom = self.dump("live")
        self.assertIn("sv-stop", dom)
        self.assertIn("data:image/jpeg;base64,", dom)
        self.assertNotIn('class="sv-live" hidden', dom)

    def test_idle_scene_viewer_hidden(self):
        self.assertIn("hidden", re.search(r'<div class="sv-live"[^>]*>', self.dump("idle")).group(0))


if __name__ == "__main__":
    unittest.main()
