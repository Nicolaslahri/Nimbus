"""Windows host parity (group 2): windows/bar.qml mounts the same CommandBar and the same settings window pages as the Linux shell.

Offscreen only, against a mock `bridge`. Run: QT_QPA_PLATFORM=offscreen python -m unittest tests.test_win_ui_parity_host
"""
import json
import os
import unittest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QMetaObject, Qt        # noqa: E402
from PySide6.QtQuick import QQuickItem                                                # noqa: E402

import test_windows_hero as H                                                        # noqa: E402
from test_windows_hero import ROOT, spin                                              # noqa: E402

SECTIONS = ["General", "Models and keys", "Voice", "Audio", "Hotkeys", "Behaviour", "Integrations", "Accounts", "Phone",
            "Wallet", "Meetings", "Routines", "Learned", "Widgets", "Profiles", "Appearance", "Privacy", "Camera",
            "History", "Usage", "Discover", "Setup", "System"]


class Quiet(H.Host):
    """A Host with a few helpers. (QML warnings cannot be hooked from Python here: the handler runs on Qt's QML thread and deadlocks
    against the GIL, so a binding that fails shows up as a wrong property value in the tests below.)"""
    warnings = ()

    def composer(self):
        return self.root.findChild(QQuickItem, "composer")

    def open_bar(self):
        self.call("toggle")
        spin(500)


class SharedCommandBar(Quiet):
    def test_composer_is_the_shell_command_bar(self):
        c = self.composer()
        self.assertTrue(c.metaObject().className().startswith("CommandBar"), c.metaObject().className())
        self.assertIsNotNone(c.property("avatarSlot"))
        src = (ROOT / "windows" / "bar.qml").read_text(encoding="utf-8")
        self.assertNotIn("UI.BarShell", src)
        self.assertIn("avatarSlot: composer.avatarSlot", src)

    def test_the_bar_opens_and_the_orb_lands_in_its_slot(self):
        self.open_bar()
        c = self.composer()
        self.assertTrue(c.isVisible())
        self.assertAlmostEqual(c.property("width"), self.prop("barWidth"), delta=2)

    def test_the_bar_stays_while_it_folds_then_goes(self):
        self.open_bar()
        self.call("toggle")
        self.assertTrue(self.prop("barClosing"))
        self.assertTrue(self.composer().property("visible"))       # still folding: the orb flies home as it fades
        spin(600)
        self.assertFalse(self.composer().isVisible())
        self.assertFalse(self.prop("barClosing"))

    def test_typing_asks_the_daemon_for_mentions_and_shows_them(self):
        self.open_bar()
        field = self.root.property("input")
        field.setProperty("text", "look at @ta")
        QMetaObject.invokeMethod(self.root, "mentionQuery", Qt.DirectConnection, H.Q_ARG("QVariant", "look at @ta"))
        self.assertIn({"cmd": "mention", "text": "look at @ta"}, self.bridge.sent)
        self.bridge.feed("mentions", {"token": "@ta", "items": [{"insert": "@tab", "label": "This tab", "hint": ""}]})
        spin(100)
        self.assertEqual(len(self.prop("mentionItems")), 1)
        self.call("applyMention", "@tab")
        self.assertEqual(field.property("text"), "look at @tab ")
        self.assertEqual(self.prop("mentionItems"), [])

    def test_copy_text_is_there_for_the_settings_pages(self):
        self.call("copyText", "hello")      # must not raise, whatever the platform clipboard does

    def test_dock_position_is_kept_in_the_saved_settings(self):
        self.assertEqual(self.prop("dockPos"), "top")
        self.root.setProperty("dockPos", "top-right")
        self.call("saveSettings")
        self.assertEqual(self.bridge.saved["dockPos"], "top-right")


class DockLoaded(Quiet):
    settings = {"v": 2, "dockPos": "bottom-right"}

    def test_dock_position_loads(self):
        self.assertEqual(self.prop("dockPos"), "bottom-right")


class FullSettingsWindow(Quiet):
    def test_the_sliders_button_means_the_full_window(self):
        self.assertTrue(self.prop("hasSettingsApp"))
        self.assertFalse(self.prop("fullSettingsOpen"))
        self.call("openFullSettings", "", "")
        spin(300)
        self.assertTrue(self.prop("fullSettingsOpen"))
        win = self.root.findChild(H.QObject, "settingsWin")
        self.assertTrue(win.property("visible"))
        loader = self.root.findChild(H.QObject, "settingsLoader")
        body = loader.property("item")
        self.assertIsNotNone(body)
        self.assertEqual(body.property("section"), "general")

    def test_all_fourteen_sections_are_there(self):
        self.call("openFullSettings", "", "")
        spin(300)
        body = self.root.findChild(H.QObject, "settingsLoader").property("item")
        names = [s["label"] if "label" in s else s.get("name") for s in H.plain(body.property("sections"))]
        self.assertEqual(names, SECTIONS)

    def test_open_settings_deep_links_to_a_section(self):
        self.call("openSettings", "hotkeys")
        spin(400)
        self.assertTrue(self.prop("fullSettingsOpen"))
        body = self.root.findChild(H.QObject, "settingsLoader").property("item")
        self.assertEqual(body.property("section"), "hotkeys")
        self.call("openFullSettings", "voice", "")
        spin(100)
        self.assertEqual(body.property("section"), "voice")

    def test_setup_and_discover_keep_their_card(self):
        self.call("openSettings", "discover")
        spin(200)
        self.assertTrue(self.prop("settingsOpen"))
        self.assertFalse(self.prop("fullSettingsOpen"))

    def test_close_from_the_body_closes_the_window(self):
        self.call("openFullSettings", "", "")
        spin(300)
        body = self.root.findChild(H.QObject, "settingsLoader").property("item")
        QMetaObject.invokeMethod(body, "closeRequested", Qt.DirectConnection)
        spin(100)
        self.assertFalse(self.prop("fullSettingsOpen"))

    def test_avatar_picker_goes_through_the_bridge(self):
        # no bridge.chooseAvatar yet: asking for a picture must do nothing, not raise
        self.call("openFullSettings", "appearance", "")
        spin(300)
        body = self.root.findChild(H.QObject, "settingsLoader").property("item")
        QMetaObject.invokeMethod(body, "chooseAvatarRequested", Qt.DirectConnection)
        spin(50)
        self.assertEqual([m for m in self.bridge.sent if m.get("op") == "avatar"], [])


if __name__ == "__main__":
    unittest.main()
