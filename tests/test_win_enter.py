"""BUG A: Enter in the Windows bar's field submits (Return and numpad Enter), Esc still folds. Offscreen, mock bridge."""
import os
import unittest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import Qt            # noqa: E402
from PySide6.QtTest import QTest         # noqa: E402

from tests.test_windows_hero import Host, spin   # noqa: E402


class EnterSubmits(Host):
    def open_bar(self):
        self.call("toggle")
        spin(450)
        self.assertTrue(self.prop("expanded"))
        self.bridge.sent.clear()

    def type_and_press(self, key, mods=Qt.NoModifier, text="open notepad"):
        self.open_bar()
        field = self.root.property("input")
        field = field.toVariant() if hasattr(field, "toVariant") else field
        field.forceActiveFocus()
        spin(50)
        for ch in text:
            QTest.keyClick(self.view, ch)
        spin(50)
        self.assertEqual(field.property("text"), text)
        QTest.keyClick(self.view, key, mods)
        spin(100)
        return field

    def runs(self):
        return [m for m in self.bridge.sent if m.get("cmd") == "run"]

    def test_return_submits(self):
        field = self.type_and_press(Qt.Key_Return)
        self.assertEqual([r["text"] for r in self.runs()], ["open notepad"])
        self.assertEqual(field.property("text"), "")

    def test_numpad_enter_submits(self):
        self.type_and_press(Qt.Key_Enter, Qt.KeypadModifier)
        self.assertEqual([r["text"] for r in self.runs()], ["open notepad"])

    def test_enter_does_not_send_twice(self):
        self.type_and_press(Qt.Key_Return)
        self.assertEqual(len(self.runs()), 1)

    def test_click_open_then_type_then_enter_submits(self):
        QTest.mouseClick(self.view, Qt.LeftButton, Qt.NoModifier, self.centre())
        spin(450)
        self.assertTrue(self.prop("expanded"))
        self.bridge.sent.clear()
        for ch in "hello":
            QTest.keyClick(self.view, ch)
        spin(50)
        QTest.keyClick(self.view, Qt.Key_Return)
        spin(100)
        self.assertEqual([r["text"] for r in self.runs()], ["hello"])

    def test_enter_still_sends_when_the_field_lost_focus(self):
        self.open_bar()
        field = self.root.property("input")
        field = field.toVariant() if hasattr(field, "toVariant") else field
        field.forceActiveFocus()
        for ch in "lost focus":
            QTest.keyClick(self.view, ch)
        spin(50)
        self.root.forceActiveFocus()                       # something else took the keyboard
        spin(50)
        self.assertFalse(field.property("activeFocus"))
        QTest.keyClick(self.view, Qt.Key_Return)
        spin(100)
        self.assertEqual([r["text"] for r in self.runs()], ["lost focus"])

    def test_enter_with_an_empty_field_sends_nothing(self):
        self.open_bar()
        QTest.keyClick(self.view, Qt.Key_Return)
        spin(100)
        self.assertEqual(self.runs(), [])

    def test_enter_runs_the_highlighted_quick_action_not_the_draft(self):
        self.open_bar()
        pal = self.root.property("quickPalette")
        pal = pal.toVariant() if hasattr(pal, "toVariant") else pal
        self.assertFalse(pal.property("open"))
        pal.setProperty("open", True)
        pal.setProperty("items", [{"name": "x", "label": "x"}])
        field = self.root.property("input")
        field = field.toVariant() if hasattr(field, "toVariant") else field
        field.forceActiveFocus()
        for ch in "draft":
            QTest.keyClick(self.view, ch)
        spin(50)
        # the open list owns Enter: the draft is not sent as a run
        QTest.keyClick(self.view, Qt.Key_Return)
        spin(100)
        self.assertEqual([r for r in self.runs() if r.get("text") == "draft"], [])

    def test_esc_folds_and_sends_nothing(self):
        self.type_and_press(Qt.Key_Escape)
        self.assertEqual(self.runs(), [])


class IdleCost(Host):
    def test_calm_orb_paints_slowly(self):
        from PySide6.QtCore import QObject
        self.root.setProperty("calm", True)
        spin(1200)
        view = self.root.findChild(QObject, "heroView")
        n0 = view.property("paintCount")
        spin(1000)
        painted = view.property("paintCount") - n0
        self.assertLessEqual(painted, 20, "a calm idle orb should not paint at 60 fps (%d frames/s)" % painted)

    def test_open_bar_settles_without_a_frame_clock(self):
        from PySide6.QtCore import QObject
        self.call("toggle")
        spin(1300)
        orb = self.view.rootObject().findChild(QObject, "heroView").parentItem().parentItem().parentItem()
        self.assertFalse(orb.property("settling"))


if __name__ == "__main__":
    unittest.main()
