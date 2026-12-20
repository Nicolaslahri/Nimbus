"""Offscreen render of the Windows/Qt bar with the offline chip showing (also used by test_offline.py).

    QT_QPA_PLATFORM=offscreen python3 tests/render_offline_bar.py out.png [online|offline|queued]

A mock bridge (tests/win_bloom_harness.py) stands in for bar.py, so no daemon, microphone or desktop is touched.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "windows"))


def render(out: str, state: str = "offline") -> dict:
    """Render the bloom bar with the offline state fed in, as a PNG at `out`."""
    sys.path.insert(0, str(ROOT))
    from tests import win_bloom_harness as W

    class H(W.Host):
        def runTest(self):
            pass

    H.setUpClass()
    t = H()
    t.setUp()
    try:
        t.root.setProperty("loadingModel", False)      # "Getting ready" would be the beat otherwise
        t.root.setProperty("lstate", "listening")
        ev = {"offline": {"offline": True, "queued": 2, "hint": "No internet, using qwen3.8-27b, speech recognition on this PC"},
              "queued": {"offline": False, "queued": 3, "hint": "3 waiting"},
              "online": {"offline": False, "queued": 0, "hint": ""}}[state]
        t.bridge.feed("offline", ev)
        W.spin(1500)
        t.grab(out)
        errors = [e.toString() for e in t.view.errors()]
        return {"errors": errors, "ok": t.root is not None, "offline": W.plain(t.root.property("offline")),
                "queued": W.plain(t.root.property("offlineQueued")), "beat": W.plain(t.stage().property("beatId")),
                "w": t.view.width(), "h": t.view.height()}
    finally:
        t.tearDown()
        H.tearDownClass()


if __name__ == "__main__":
    print(json.dumps(render(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "offline")))
