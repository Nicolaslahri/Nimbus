"""Enter in the Windows bar submits (Return and numpad Enter), Esc closes, and an idle orb stays cheap.

The typing pill is the shared stage's (shell/bloom, BloomStage): it submits with Enter and reports it as the intent
"submit" {text}. Windows' part, tested here with a mock bridge, is that the intent becomes exactly one `run` command, that an
empty draft or a busy daemon sends nothing, and that Esc and the hotkey reach the stage. The key-for-key test through the
real stage runs once the shared builder's stage has landed. Run: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_win_enter
"""
import os
import sys as _sys; from pathlib import Path as _P; _sys.path.insert(0, str(_P(__file__).resolve().parent.parent))   # script mode (python tests/x.py) needs the repo root
import unittest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import Qt            # noqa: E402
from PySide6.QtTest import QTest         # noqa: E402

from tests.test_windows_hero import Host, REAL_STAGE, plain, spin   # noqa: E402


class SubmitIntent(Host):
    def runs(self):
        return [m for m in self.bridge.sent if m.get("cmd") == "run"]

    def test_a_typed_request_runs_once(self):
        self.call("onStageIntent", "submit", {"text": "open notepad"})
        spin(50)
        self.assertEqual([r["text"] for r in self.runs()], ["open notepad"])

    def test_the_same_request_is_not_sent_twice(self):
        self.call("onStageIntent", "submit", {"text": "open notepad"})
        self.call("onStageIntent", "submit", {"text": "open notepad"})    # busy now: the second is ignored
        self.assertEqual(len(self.runs()), 1)

    def test_an_empty_draft_sends_nothing(self):
        self.call("onStageIntent", "submit", {"text": "   "})
        self.assertEqual(self.runs(), [])

    def test_the_draft_is_cleared_after_it_is_sent(self):
        self.root.property("input").setProperty("text", "hello")
        self.call("onStageIntent", "submit", {"text": "hello"})
        self.assertEqual(plain(self.root.property("input").property("text")), "")

    def test_esc_closes_the_stage_and_sends_nothing(self):
        self.call("pressEsc")
        self.assertEqual(self.runs(), [])

    def test_the_hotkey_opens_the_typing_pill(self):
        self.call("toggle")
        self.assertTrue(plain(self.root.property("expanded")))


@unittest.skipUnless(REAL_STAGE, "the shared builder's BloomStage has not landed")
class EnterInTheRealPill(Host):
    def type_and_press(self, key, mods=Qt.NoModifier, text="open notepad"):
        self.call("toggle")
        spin(450)
        self.assertTrue(plain(self.stage().property("typing")))
        for ch in text:
            QTest.keyClick(self.view, ch)
        spin(50)
        QTest.keyClick(self.view, key, mods)
        spin(100)

    def runs(self):
        return [m for m in self.bridge.sent if m.get("cmd") == "run"]

    def test_return_submits(self):
        self.type_and_press(Qt.Key_Return)
        self.assertEqual([r["text"] for r in self.runs()], ["open notepad"])

    def test_numpad_enter_submits(self):
        self.type_and_press(Qt.Key_Enter, Qt.KeypadModifier)
        self.assertEqual([r["text"] for r in self.runs()], ["open notepad"])

    def test_enter_does_not_send_twice(self):
        self.type_and_press(Qt.Key_Return)
        self.assertEqual(len(self.runs()), 1)

    def test_enter_with_an_empty_field_sends_nothing(self):
        self.call("toggle")
        spin(450)
        QTest.keyClick(self.view, Qt.Key_Return)
        spin(100)
        self.assertEqual(self.runs(), [])

    def test_esc_closes_the_pill_and_sends_nothing(self):
        self.type_and_press(Qt.Key_Escape)
        self.assertEqual(self.runs(), [])
        self.assertFalse(plain(self.stage().property("typing")))


class IdleCost(Host):
    def test_a_calm_orb_asks_for_12_fps(self):
        self.assertEqual(plain(self.stage().property("idleFps")), 30)      # just woke
        self.root.setProperty("calm", True)
        spin(60)
        self.assertEqual(plain(self.stage().property("idleFps")), 12)

    def test_activity_wakes_it(self):
        self.root.setProperty("calm", True)
        self.root.setProperty("hearing", True)
        spin(60)
        self.assertFalse(plain(self.root.property("calm")))


if __name__ == "__main__":
    unittest.main()
