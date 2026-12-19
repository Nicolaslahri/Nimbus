"""winfix-r3:bar: Qt message handler to bar-errors.log, start-up order, overlay rebuild keeps drawings, COM apartment."""
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
QML = (ROOT / "windows" / "bar.qml").read_text(encoding="utf-8")
SRC = (ROOT / "windows" / "bar.py").read_text(encoding="utf-8")


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 not installed")
class BarR3(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("nimbus_bar_r3", ROOT / "windows" / "bar.py")
        cls.bar = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.bar)

    # ---- D5: QML errors and console.warn reach the log
    def test_format_keeps_warnings_and_qml_console_but_not_qt_debug(self):
        f = self.bar.format_qt_message
        ctx = SimpleNamespace(file="file:///x/bar.qml", line=12, category="qml")
        self.assertIn("[qml] warning: file:///x/bar.qml:12: boom", f(1, ctx, "boom"))
        self.assertIn("[qml] debug: ", f(0, ctx, "console.log text"))
        self.assertIsNone(f(0, SimpleNamespace(file=None, line=0, category="qt.qpa.fonts"), "noise"))
        self.assertIn("critical: ", f(2, SimpleNamespace(file=None, line=0, category=None), "bad"))
        self.assertNotIn(":0:", f(1, SimpleNamespace(file="a.qml", line=0, category="default"), "x"))

    def test_qml_warning_and_console_warn_land_in_the_log(self):
        from PySide6.QtCore import QCoreApplication, QUrl, qInstallMessageHandler
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        QCoreApplication.instance() or QCoreApplication([])
        b = self.bar
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(b, "DATA", Path(d)), mock.patch.object(sys, "stderr", None), \
                    mock.patch.object(sys, "stdout", None):
                path = b.setup_logging(crash_log=False)
                try:
                    self.assertFalse(__import__("faulthandler").is_enabled())   # held back until start-up is over
                    eng = QQmlEngine()
                    comp = QQmlComponent(eng)
                    comp.setData(b'import QtQml\nQtObject { Component.onCompleted: console.warn("from-qml-warn") }',
                                 QUrl("file:///probe.qml"))
                    comp.create()
                    comp2 = QQmlComponent(eng)
                    comp2.setData(b'import QtQml\nQtObject { property int x: nope.y }', QUrl("file:///bad.qml"))
                    comp2.create()
                    sys.stderr.flush()
                    text = path.read_text("utf-8")
                    self.assertIn("from-qml-warn", text)
                    self.assertIn("bad.qml", text)          # the binding error with its file name
                finally:
                    qInstallMessageHandler(None)
                    sys.stderr.close()

    def test_a_terminal_run_installs_no_handler(self):
        tty = mock.Mock()
        tty.isatty.return_value = True
        with mock.patch.object(sys, "stderr", tty), mock.patch.object(self.bar, "install_qt_message_handler") as inst:
            self.bar.setup_logging()
        inst.assert_not_called()

    def test_crash_log_is_enabled_on_request_only(self):
        import faulthandler
        b = self.bar
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(b, "DATA", Path(d)), mock.patch.object(sys, "stderr", None), \
                    mock.patch.object(sys, "stdout", None):
                b.setup_logging(crash_log=False)
                try:
                    self.assertFalse(faulthandler.is_enabled())
                    b.enable_crash_log()
                    if sys.platform == "win32":   # winfix-r4:overlay-tests  Windows: unhandled-exception filter, not first-chance logging
                        self.assertFalse(faulthandler.is_enabled())
                        self.assertIsNotNone(b._crash_filter)
                    else:
                        self.assertTrue(faulthandler.is_enabled())
                finally:
                    faulthandler.disable()
                    from PySide6.QtCore import qInstallMessageHandler
                    qInstallMessageHandler(None)
                    sys.stderr.close()
        self.assertIn("setup_logging(crash_log=not WIN)", SRC)    # main() holds it back on Windows
        self.assertIn("QTimer.singleShot(8000, enable_crash_log)", SRC)

    # ---- the GUI thread joins COM as an apartment, as Qt does
    def test_com_apartment_flag_is_set_before_any_library_loads(self):
        i = SRC.index("sys.coinit_flags")
        self.assertLess(i, SRC.index("from PySide6"))
        if sys.platform == "win32":
            self.assertEqual(sys.coinit_flags, 0x2)

    # ---- start-up order
    def test_children_wait_for_start(self):
        b = self.bar
        with mock.patch.object(b.threading, "Thread") as th:
            c = b.Child("probe", ["x"], lambda line: None, start=False)
            th.assert_not_called()
            c.start()
            c.start()   # once only
            self.assertEqual(th.call_count, 1)
        with mock.patch.object(b.threading, "Thread") as th:
            c = b.Child("probe", ["x"], lambda line: None, start=False)
            c.stop()
            c.start()   # stopped before it ever started: stays down
            th.assert_not_called()

    def test_main_starts_children_and_tray_after_the_first_paint(self):
        main = SRC[SRC.index("def main()"):]
        self.assertIn("QTimer.singleShot(250, bridge.start_children)", main)
        self.assertIn("QTimer.singleShot(600, setup_tray)", main)
        self.assertLess(main.index("view.show()"), main.index("QTimer.singleShot(600, setup_tray)"))
        self.assertIn("start=False", SRC[SRC.index("class Bridge"):SRC.index("def start_children")])

    def test_qml_defers_the_heavy_panels(self):
        self.assertNotRegex(QML, r"\n\s+AssistantPanel \{")
        self.assertNotRegex(QML, r"\n\s+ResultCard \{")
        self.assertIn('setSource("AssistantPanel.qml"', QML)
        self.assertIn('setSource("ResultCard.qml"', QML)
        self.assertEqual(QML.count("asynchronous: true"), 2)

    def test_bar_qml_loads_and_the_deferred_panels_come_up(self):
        from PySide6.QtCore import QCoreApplication, QObject, QTimer, QUrl, Signal, Slot, Property
        from PySide6.QtQuick import QQuickView
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import qInstallMessageHandler
        app = QApplication.instance() or QApplication([])
        masks, msgs = [], []
        qInstallMessageHandler(lambda m, c, t: msgs.append(self.bar.format_qt_message(m, c, t)))
        self.addCleanup(qInstallMessageHandler, None)

        class B(QObject):
            client = Signal(str)
            voice = Signal(str)
            toggled = Signal()
            talkPressed = Signal()
            shown = Signal()
            settingsRequested = Signal()
            avatarUrl = Property(str, lambda s: "", constant=True)

            @Slot(str)
            def send(self, line): pass

            @Slot(str)
            def voiceSend(self, line): pass

            @Slot(result=str)
            def loadSettings(self): return "{}"

            @Slot(str)
            def saveSettings(self, text): pass

            @Slot(str)
            def setMask(self, text): masks.append(json.loads(text))

            @Slot()
            def startMove(self): pass

            @Slot()
            def quit(self): pass

            @Slot()
            def resetPosition(self): pass

        with tempfile.TemporaryDirectory() as d:
            q = self.bar.build_qml(Path(d))
            v = QQuickView()
            br = B()
            v.rootContext().setContextProperty("bridge", br)
            v.setSource(QUrl.fromLocalFile(str(q)))
            self.assertEqual(v.status(), QQuickView.Ready, [e.toString() for e in v.errors()])
            v.resize(760, 700)
            v.show()
            root = v.rootObject()

            def until(cond, sec=15.0):
                t0 = time.time()
                while time.time() - t0 < sec:
                    app.processEvents()
                    if masks and cond(masks[-1]):
                        return True
                    time.sleep(0.02)
                return False
            if any("Failed to create platform window" in (m or "") for m in msgs) or not until(lambda m: bool(m), 6.0):
                self.skipTest("this platform does not lay the window out headless (Wine's null display): no mask to read")
            root.setProperty("expanded", True)
            root.setProperty("showSettings", True)       # asked for before the panel has loaded: it appears once it has
            self.assertTrue(until(lambda m: any(r[3] > 150 for r in m)), [masks[-1:], msgs])   # the settings panel is in the mask
            root.setProperty("showSettings", False)
            self.assertTrue(until(lambda m: not any(r[3] > 250 for r in m)), masks[-1:])
            br.client.emit(json.dumps({"ev": "card", "data": {"type": "info", "id": "x", "title": "hi", "text": "yo"}}))
            self.assertTrue(until(lambda m: any(70 < r[3] < 250 and r[2] == 640 for r in m)), masks[-1:])   # the card shows
            v.close()

    # ---- overlay rebuild keeps the drawings
    def test_draw_lines_tracked_and_removed(self):
        b = self.bar
        store = {}
        a = json.dumps({"ev": "draw", "data": {"id": "a", "at": [1, 2]}})
        c = json.dumps({"ev": "draw", "data": {"id": "c", "at": [3, 4]}})
        b.track_draw_line(store, a)
        b.track_draw_line(store, c)
        b.track_draw_line(store, json.dumps({"ev": "say", "data": "I draw"}))
        b.track_draw_line(store, "not json but draw")
        self.assertEqual(list(store), ["a", "c"])
        b.track_draw_line(store, a)                                  # re-sent: kept once, newest last
        self.assertEqual(list(store), ["c", "a"])
        b.track_draw_line(store, json.dumps({"ev": "draw", "data": {"clear": True}}))
        self.assertEqual(store, {})

    def test_bridge_remembers_and_forgets_drawings(self):
        b = self.bar
        line = json.dumps({"ev": "draw", "data": {"id": "a", "at": [1, 2]}})
        fake = SimpleNamespace(draws=b.support.DrawTracker(), draw_lines={}, client=mock.Mock(), nimbusd=mock.Mock())
        b.Bridge._client_line(fake, line)
        self.assertEqual(fake.draw_lines, {"a": line})
        b.Bridge.drawingGone(fake, "a", False)                       # expired or clicked: gone for good
        self.assertEqual(fake.draw_lines, {})

    def test_overlay_build_hands_live_drawings_to_the_new_windows(self):
        b = self.bar
        l1 = json.dumps({"ev": "draw", "data": {"id": "a", "at": [1, 2]}})
        l2 = json.dumps({"ev": "draw", "data": {"id": "b", "at": [3, 4]}})
        bridge = SimpleNamespace(draw_lines={"a": l1, "b": l2}, client=mock.Mock())
        old = SimpleNamespace(view=mock.Mock(), deleteLater=mock.Mock())
        ov = SimpleNamespace(app=SimpleNamespace(screens=lambda: []), bridge=bridge, screens=[old])
        with mock.patch.object(b, "_monitor_rects", return_value={}):
            b.Overlay.build(ov)
        old.view.hide.assert_called_once()
        self.assertEqual([c.args[0] for c in bridge.client.emit.call_args_list], [l1, l2])


if __name__ == "__main__":
    unittest.main()
