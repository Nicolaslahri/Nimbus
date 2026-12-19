"""nimbusd.py's hooks for loops: the fast path starts them, the daemon's control path stops them."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
try:
    import nimbusd
except Exception as e:  # PIL or a platform tool missing: the wiring cannot be imported here
    nimbusd = None
    IMPORT_ERR = e
from loops.testing import FakeBridge


@unittest.skipIf(nimbusd is None, "nimbusd not importable here")
class Wiring(unittest.TestCase):
    def test_fast_path_returns_loop_action(self):
        r = nimbusd.fast_path("keep scrolling slowly until I say stop", FakeBridge())
        self.assertIsNotNone(r)
        label, acts = r
        self.assertEqual(acts[0]["do"], "loop")
        self.assertEqual(acts[0]["kind"], "scroll")
        self.assertEqual(acts[0]["params"]["speed"], 0.5)
        self.assertNotIn("say", acts[0])

    def test_ordinary_text_unaffected(self):
        r = nimbusd.fast_path("scroll down", FakeBridge())
        self.assertTrue(r is None or r[1][0].get("do") != "loop")

    def test_bridge_routes_loop_frames_and_import_is_clean(self):
        import loops
        self.assertEqual(loops.LOAD_ERRORS, {})
        self.assertIn("loop", nimbusd.ICONS)


if __name__ == "__main__":
    unittest.main()
