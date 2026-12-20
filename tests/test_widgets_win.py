"""The Windows widget windows, exercised offscreen with the Windows APIs replaced (cursor, mouse button)."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "windows"))

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

import widgets as W


def line(ev, data):
    return json.dumps({"ev": ev, "data": data})


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class WindowsWidgets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        spec = importlib.util.spec_from_file_location("nimbus_bar", os.path.join(ROOT, "windows", "bar.py"))
        cls.bar = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.bar)

    def setUp(self):
        import widgets_win
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from pathlib import Path
        self.bar.build_qml(Path(self.tmp.name))
        self.sent = []
        self.cursor = [500, 500]
        self.down = [True]
        self.mgr = widgets_win.WidgetManager(self.sent.append, self.tmp.name, cursor_pos=lambda: tuple(self.cursor),
                                             button_down=lambda: self.down[0])
        self.addCleanup(self.mgr.close)
        self.cmds = lambda: [json.loads(s) for s in self.sent]

    def info(self, **kw):
        return {"id": "clock", "name": "Clock", "visible": True, "layer": "bottom", "x": 100, "y": 80, "w": 240, "h": 120,
                "min_w": 100, "min_h": 60, "screen": "", "draggable": True, "resizable": True, **kw}

    def pump(self):
        for _ in range(5):
            self.app.processEvents()

    def test_build_qml_ships_the_widget_files(self):
        for n in ("widget_host.qml", "WidgetView.qml", "WidgetNode.qml", "NimbusButton.qml"):
            self.assertTrue(os.path.exists(os.path.join(self.tmp.name, n)), n)

    def test_list_creates_windows_and_hides_remove_them(self):
        self.mgr.on_line(line("widgets", {"widgets": [self.info(), self.info(id="notes", visible=False)]}))
        self.assertEqual(list(self.mgr.windows), ["clock"])
        w = self.mgr.windows["clock"]
        self.assertIsNotNone(w.root)
        self.assertEqual((w.view.width(), w.view.height()), (240, 120))
        self.assertTrue(w.view.flags() & Qt.WindowStaysOnBottomHint)
        self.assertFalse(w.view.flags() & Qt.WindowStaysOnTopHint)
        self.mgr.on_line(line("widgets", {"widgets": [self.info(layer="overlay")]}))
        self.assertTrue(self.mgr.windows["clock"].view.flags() & Qt.WindowStaysOnTopHint)
        self.mgr.on_line(line("widgets", {"widgets": [self.info(visible=False)]}))
        self.assertEqual(self.mgr.windows, {})

    def test_the_layer_switch_hides_and_brings_back_every_widget(self):
        self.mgr.on_line(line("widgets", {"widgets": [self.info(), self.info(id="notes", name="Notes")]}))
        self.assertEqual(sorted(self.mgr.windows), ["clock", "notes"])
        self.mgr.set_layer_visible(False)
        self.assertEqual(self.mgr.windows, {})
        self.mgr.on_line(line("widgets", {"widgets": [self.info()]}))     # a daemon refresh while hidden stays hidden
        self.assertEqual(self.mgr.windows, {})
        self.mgr.set_layer_visible(True)
        self.assertEqual(list(self.mgr.windows), ["clock"])

    def test_frames_and_questions_reach_the_window(self):
        self.mgr.on_line(line("widgets", {"widgets": [self.info()]}))
        spec, _ = W.validate_spec(W.TEMPLATES["clock"])
        frame = W.render_frame(spec, {"clock": {"time": "09:41", "date": "Sat"}}, {})
        self.mgr.on_line(line("widget_frame", {"id": "clock", "frame": frame}))
        self.pump()
        got = self.mgr.windows["clock"].root.property("frame")
        self.assertEqual(got["root"]["children"][0]["text"], "09:41")
        self.mgr.on_line(line("widget_confirm", {"token": "t1", "id": "clock", "kind": "action", "prompt": "Run it?"}))
        self.assertEqual(self.mgr.windows["clock"].root.property("confirm")["token"], "t1")
        self.mgr.on_line(line("widget_confirm", {"token": "t1", "id": "clock", "kind": "closed", "prompt": ""}))
        self.assertIsNone(self.mgr.windows["clock"].root.property("confirm"))

    def test_button_clicks_become_daemon_commands(self):
        self.mgr.on_line(line("widgets", {"widgets": [self.info()]}))
        r = self.mgr.windows["clock"].root
        r.act.emit("toggle", {"x": 1})
        r.answer.emit("tok", True)
        r.hideRequested.emit()
        self.assertEqual(self.cmds(), [
            {"cmd": "widget_action", "id": "clock", "action": "toggle", "args": {"x": 1}},
            {"cmd": "widget_answer", "token": "tok", "ok": True},
            {"cmd": "widget_hide", "id": "clock"}])

    def test_dragging_follows_the_cursor_and_saves_where_it_ended(self):
        self.mgr.on_line(line("widgets", {"widgets": [self.info()]}))
        w = self.mgr.windows["clock"]
        x0, y0 = w.view.x(), w.view.y()
        w.root.moveBegin.emit()
        self.cursor[:] = [560, 530]
        w._follow()
        self.assertEqual((w.view.x(), w.view.y()), (x0 + 60, y0 + 30))
        self.down[0] = False
        self.cursor[:] = [580, 540]
        w._follow()                                            # released: the window stays where it is dropped
        moves = [c for c in self.cmds() if c["cmd"] == "widget_move"]
        self.assertEqual(len(moves), 1)
        self.assertEqual((moves[0]["x"], moves[0]["y"]), (w.view.x() - self._screen_x(w), w.view.y() - self._screen_y(w)))
        self.assertEqual(w.mode, "")

    def _screen_x(self, w):
        from PySide6.QtGui import QGuiApplication
        return QGuiApplication.primaryScreen().geometry().x()

    def _screen_y(self, w):
        from PySide6.QtGui import QGuiApplication
        return QGuiApplication.primaryScreen().geometry().y()

    def test_resizing_respects_the_minimum_size(self):
        self.mgr.on_line(line("widgets", {"widgets": [self.info()]}))
        w = self.mgr.windows["clock"]
        w.root.resizeBegin.emit()
        self.cursor[:] = [300, 300]                            # 200 px up and left: would be smaller than the minimum
        w._follow()
        self.assertEqual((w.view.width(), w.view.height()), (100, 60))
        self.down[0] = False
        w._follow()
        res = [c for c in self.cmds() if c["cmd"] == "widget_resize"]
        self.assertEqual((res[0]["w"], res[0]["h"]), (100, 60))

    def test_unrelated_lines_are_ignored_cheaply(self):
        self.mgr.on_line(line("say", "hello"))
        self.mgr.on_line("not json at all \"widget")
        self.assertEqual(self.mgr.windows, {})

    def test_ready_asks_for_the_list(self):
        self.mgr.on_line(line("ready", {}))
        self.assertEqual(self.cmds(), [{"cmd": "widget_list"}])


if __name__ == "__main__":
    unittest.main()
