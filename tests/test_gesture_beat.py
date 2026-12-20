"""The design's "A gesture" state on the orb, and a log line with only the gesture's state and caption (2026-12-21:
palms armed gestures but nothing on screen or in the log said so)."""
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from camera import logsafe  # noqa: E402

JS = r"""
const fs = require('fs'); const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8').replace(/^\.(pragma|import).*$/mg, '');
const ctx = { MB: { decorate: b => b, idleMode: () => null }, console }; vm.createContext(ctx); vm.runInContext(src, ctx);
const out = [];
out.push(ctx.gestureBeat({ state: 'armed', recv: 1000 }, 1500));
out.push(ctx.gestureBeat({ state: 'flash', caption: 'Thumbs up: confirmed', recv: 1000 }, 2000));
out.push(ctx.gestureBeat({ state: 'armed', recv: 1000 }, 4000));
out.push(ctx.gestureBeat({ state: 'on', recv: 1000 }, 1200));
out.push(ctx.BEAT_IDS.indexOf('a-gesture') >= 0);
console.log(JSON.stringify(out));
"""


class GestureBeat(unittest.TestCase):
    def test_armed_and_fired_show_then_go(self):
        r = subprocess.run(["node", "-e", JS, os.path.join(ROOT, "shell/bloom/BloomBeats.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        armed, fired, gone, on, listed = json.loads(r.stdout)
        self.assertEqual((armed["id"], armed["label"], armed["scene"], armed["text"]), ("a-gesture", "Gesture", "complete", "Open palm: gestures ready."))
        self.assertEqual(fired["text"], "Thumbs up: confirmed")
        self.assertIsNone(gone)
        self.assertIsNone(on)
        self.assertTrue(listed)


class GestureLog(unittest.TestCase):
    def test_only_state_and_caption_are_logged(self):
        line = json.dumps({"ev": "gesture", "data": {"state": "flash", "caption": "Fist: muted", "tone": "ok",
                                                      "landmarks": [[0.1, 0.2]], "frame": "data:image/png;base64,AAAA"}})
        out = json.loads(logsafe.line_for_log("gesture", line))
        self.assertEqual(out, {"ev": "gesture", "data": {"state": "flash", "caption": "Fist: muted", "tone": "ok"}})
        self.assertIsNone(logsafe.line_for_log("presence", line))


if __name__ == "__main__":
    unittest.main()
