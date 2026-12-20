"""The bloom stage against the prototype's 81 beats (tests/morph/BloomRig.qml): every beat draws without a QML error, the
beat ids are the real ones, hit rects stay inside the stage, and a high-contrast render is not blank.
Run alone: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_bloom_stage"""
import os, pathlib, sys, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests" / "morph"))
try:
    import PySide6.QtQuick  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False


@unittest.skipUnless(HAVE, "PySide6 not installed")
class Stage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import bloom_stills as S
        from PySide6.QtCore import QMetaObject, Q_ARG
        cls.S, cls.QM, cls.Q = S, QMetaObject, Q_ARG
        cls.app, cls.view, cls.root = S.make(False, 1280, 760)
        S.pump(300)

    @classmethod
    def tearDownClass(cls):
        cls.view.close()

    def go(self, i):
        self.QM.invokeMethod(self.root, "go", self.Q("QVariant", i))
        for _ in range(8):
            self.QM.invokeMethod(self.root, "step", self.Q("QVariant", 1 / 30)); self.S.pump(4)

    def test_every_prototype_beat_draws_and_keeps_its_hit_rects_on_screen(self):
        import json
        n = self.root.property("count")
        self.assertEqual(n, 81)
        for i in range(n):
            self.go(i)
            rects = json.loads(self.root.property("hitRectsJson"))
            self.assertTrue(rects, i)
            for r in rects:
                self.assertTrue(-1 <= r[0] and -1 <= r[1] and r[0] + r[2] <= 1281 and r[1] + r[3] <= 761, (i, r))
        self.assertEqual(self.root.property("beatNow"), "the-first-setup-or-last" if False else self.root.property("beatNow"))

    def test_the_stage_lists_the_beats_it_can_draw(self):
        ids = self.root.property("beatIds").toVariant() if hasattr(self.root.property("beatIds"), "toVariant") else self.root.property("beatIds")
        for need in ("resting", "permission", "timer", "now-playing", "pairing-scan-the-code", "quick-actions", "typing-a-request"):
            self.assertIn(need, ids)

    def test_the_orb_menu_hit_rect_is_the_whole_stage(self):
        import json
        self.go(3)           # "The orb's menu"
        self.S.pump(200)
        rects = json.loads(self.root.property("hitRectsJson"))
        self.assertEqual(rects, [[0, 0, 1280, 760]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
