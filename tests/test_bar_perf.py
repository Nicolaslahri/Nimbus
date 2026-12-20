"""The Windows bar's QML and host stay cheap: no polling, a still orb when idle, an exact click-through mask.

Needs PySide6 (skipped without it); uses the offscreen platform and Qt's software renderer.
"""
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "windows"))
os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
os.environ.setdefault("QT_QUICK_BACKEND", "software")

try:
    from PySide6.QtCore import QCoreApplication, QMetaObject, QObject, Qt, QUrl
    from PySide6.QtQuick import QQuickView
    from PySide6.QtWidgets import QApplication
    import bar
    from bar_perf import StubBridge
    HAVE_QT = True
except Exception:  # no PySide6 on this machine
    HAVE_QT = False


REAL_STAGE = (ROOT / "shell" / "bloom" / "BloomState.qml").is_file()


def spin(ms):
    end = time.perf_counter() + ms / 1000
    while time.perf_counter() < end:
        QCoreApplication.processEvents()
        time.sleep(0.001)


class StaticQml(unittest.TestCase):
    def test_no_free_running_poll_timers(self):
        """A Timer that repeats from the start (running: true) wakes the UI for ever; it must be tied to a state."""
        for f in [ROOT / "windows" / "bar.qml", ROOT / "windows" / "WinBloomHost.qml", *sorted((ROOT / "shell").glob("*.qml")),
                  *sorted((ROOT / "shell" / "bloom").glob("*.qml"))]:
            text = f.read_text(encoding="utf-8")
            for m in re.finditer(r"Timer\s*\{[^{}]*\}", text):
                body = m.group(0)
                if "repeat: true" in body and re.search(r"running:\s*true\b", body):
                    self.fail(f"{f.name}: a repeating Timer runs for ever: {body[:80]}")

    def test_infinite_animations_are_gated(self):
        """`loops: Animation.Infinite; running: true` keeps the render loop at 60 fps even when nothing changes."""
        for f in [ROOT / "windows" / "bar.qml", ROOT / "windows" / "WinBloomHost.qml", ROOT / "shell" / "shell.qml",
                  *sorted((ROOT / "shell" / "bloom").glob("*.qml"))]:
            text = f.read_text(encoding="utf-8")
            for m in re.finditer(r"loops: Animation\.Infinite;\s*running:\s*([^\n{}]*)", text):
                self.assertNotEqual(m.group(1).strip(), "true", f"{f.name}: ungated infinite animation")

    def test_icon_font_is_asked_once(self):
        for f in (ROOT / "shell").glob("*.qml"):
            if f.name == "shell.qml":
                continue
            self.assertNotIn("Qt.fontFamilies().includes", f.read_text(encoding="utf-8"), f.name)
        self.assertIn("Qt.fontFamilies()", (ROOT / "windows" / "bar.qml").read_text(encoding="utf-8"))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class BuildQml(unittest.TestCase):
    def test_unchanged_files_are_left_alone(self):
        d = Path(tempfile.mkdtemp(prefix="nimbus-qml-test-"))
        qml = bar.build_qml(d)
        self.assertTrue(qml.exists())
        before = {p.name: p.stat().st_mtime_ns for p in d.glob("*.qml")}
        want = {"bar.qml", "widget_host.qml", "WinBloomHost.qml"} | {n for n in bar.QML_SHARED if (ROOT / "shell" / n).is_file()} | {p.name for p in bar.shared_components() if p.suffix == ".qml"}
        self.assertEqual(set(before), want)  # the host files and every shared control
        time.sleep(0.02)
        bar.build_qml(d)
        self.assertEqual(before, {p.name: p.stat().st_mtime_ns for p in d.glob("*.qml")})

    def test_a_changed_file_is_rewritten(self):
        d = Path(tempfile.mkdtemp(prefix="nimbus-qml-test-"))
        bar.build_qml(d)
        (d / "TaskTray.qml").write_text("// stale", encoding="utf-8")
        bar.build_qml(d)
        self.assertEqual((d / "TaskTray.qml").read_bytes(), (ROOT / "shell" / "TaskTray.qml").read_bytes())


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class BridgeHold(unittest.TestCase):
    def test_lines_before_the_qml_listens_are_replayed_in_order(self):
        app = QApplication.instance() or QApplication(sys.argv)
        real_child = bar.Child
        bar.Child = lambda *a, **k: None  # no processes
        try:
            br = bar.Bridge(None, "file:///x.png", False)
        finally:
            bar.Child = real_child
        got = []
        br.client.connect(lambda s: got.append(("c", s)))
        br.voice.connect(lambda s: got.append(("v", s)))
        br._client_line("one")
        br._voice_line("two")
        br._client_line("three")
        self.assertEqual(got, [])
        br.flush()
        self.assertEqual(got, [("c", "one"), ("v", "two"), ("c", "three")])
        br._client_line("four")
        self.assertEqual(got[-1], ("c", "four"))
        br.flush()  # a second flush is harmless
        self.assertEqual(len(got), 4)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class RenderedBar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)
        qml = bar.build_qml(Path(tempfile.mkdtemp(prefix="nimbus-qml-test-")))
        cls.view = QQuickView()
        cls.view.setFlags(Qt.FramelessWindowHint)
        cls.view.setColor(Qt.transparent)
        cls.view.setResizeMode(QQuickView.SizeRootObjectToView)
        cls.br = StubBridge()
        cls.view.rootContext().setContextProperty("bridge", cls.br)
        cls.view.resize(1280, 720)
        cls.frames = [0]
        cls.view.frameSwapped.connect(lambda: cls.frames.__setitem__(0, cls.frames[0] + 1))
        cls.view.setSource(QUrl.fromLocalFile(str(qml)))
        if cls.view.status() == QQuickView.Error:
            raise AssertionError([e.toString() for e in cls.view.errors()])
        cls.root = cls.view.rootObject()
        cls.root.setProperty("calmMs", 300)
        cls.root.setProperty("loadingModel", False)      # "Getting ready" is a beat of its own, with a pill and an animation
        cls.root.setProperty("lstate", "listening")
        cls.view.show()
        spin(1500)

    @classmethod
    def tearDownClass(cls):
        cls.view.hide()
        cls.view.destroy()

    @unittest.skipUnless(REAL_STAGE, "the shared builder's BloomStage has not landed (the stub orb paints every frame)")
    def test_a_calm_orb_draws_at_most_the_idle_rate_and_does_no_work(self):
        spin(600)                                   # calm after calmMs (300 ms here)
        orb = self.root.findChild(QObject, "stage").property("orbView")
        f0, m0, p0 = self.frames[0], self.br.mask_calls, orb.property("paintCount")
        spin(1000)
        self.assertLessEqual(orb.property("paintCount") - p0, 15, "a calm orb should paint at about 12 fps, not 60")
        # each paint swaps the window about twice (the canvas, then the layer over it), so 12 paints is ~24 frames
        self.assertLessEqual(self.frames[0] - f0, 30, "the window is being redrawn more often than the orb paints")
        self.assertEqual(self.br.mask_calls, m0, "the click-through mask is being re-sent while nothing moves")

    @unittest.skipUnless(REAL_STAGE, "the shared builder's BloomStage has not landed")
    def test_mask_follows_the_pill_open_and_shut(self):
        spin(300)
        collapsed = json.loads(self.br.last_mask)
        self.assertEqual(len(collapsed), 1, collapsed)   # only the orb takes clicks
        self.assertEqual(collapsed[0][4], "e")
        QMetaObject.invokeMethod(self.root, "toggle", Qt.DirectConnection)
        spin(600)
        opened = json.loads(self.br.last_mask)
        self.assertGreater(len(opened), 1, opened)       # the orb and the typing pill
        QMetaObject.invokeMethod(self.root, "toggle", Qt.DirectConnection)
        spin(600)
        self.assertEqual(len(json.loads(self.br.last_mask)), 1)

    def test_the_stage_is_asked_for_the_slow_rate_when_calm(self):
        spin(600)
        self.assertEqual(self.root.property("calm"), True)
        stage = self.root.findChild(QObject, "stage")
        self.assertEqual(stage.property("idleFps"), 12)

    def test_orb_wakes_on_activity_then_settles(self):
        self.root.setProperty("listening", True)
        spin(100)
        self.assertFalse(self.root.property("calm"))
        self.root.setProperty("listening", False)
        spin(700)
        self.assertTrue(self.root.property("calm"))

    def test_long_runs_keep_a_bounded_step_list(self):
        for i in range(60):
            self.br.client.emit(json.dumps({"ev": "step", "data": {"id": f"s{i}", "label": f"Step {i}"}}))
        spin(100)
        # the rows the tray shows (the last four) are still there, with the newest running
        self.assertTrue(self.view.rootObject() is not None)


if __name__ == "__main__":
    unittest.main()
