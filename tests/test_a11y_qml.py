"""The Windows bloom bar offscreen with large text; the text-size shortcuts reach the daemon. (High contrast was dropped.)
Run: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_a11y_qml"""
import unittest

from tests.win_bloom_harness import Host, spin


class Render(Host):
    def test_a11y_event_sets_scale(self):
        self.bridge.feed("a11y", {"text_scale": 1.5})
        spin(100)
        self.assertAlmostEqual(self.prop("fs"), 1.5)

    def test_defaults_without_event(self):
        self.assertEqual(self.prop("fs"), 1.0)

    def test_large_text_still_renders(self):
        self.bridge.feed("a11y", {"text_scale": 2.0})
        self.bridge.feed("card", {"type": "info", "icon": "schedule", "title": "3:40 PM", "text": "Friday, 19 December"})
        spin(500)
        self.assertFalse(self.view.grabWindow().isNull())

    def test_text_size_shortcut_reaches_the_daemon(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        ops = []
        for _ in range(5):  # an offscreen window takes a moment to count as the active one
            self.view.requestActivate()
            spin(250)
            QTest.keyClick(self.view, Qt.Key_Equal, Qt.ControlModifier)
            spin(150)
            ops = [m.get("op") for m in self.bridge.sent if m.get("cmd") == "a11y"]
            if "text_step" in ops:
                break
        self.assertIn("text_step", ops)


if __name__ == "__main__":
    unittest.main()
