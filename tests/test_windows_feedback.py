"""Windows bar feedback parity: bar.py forwards the new commands and says an agent crash in plain words, the shared
shell components are copied into the Windows QML directory, and the real windows/bar.qml (offscreen, fake bridge)
reduces the same daemon events to the same honest states as the Linux bar."""
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
os.environ.setdefault("QT_QUICK_BACKEND", "software")

try:
    from PySide6.QtCore import QMetaObject, QObject, Property, Q_ARG, QUrl, Signal, Slot
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except ImportError:  # the Windows bar needs PySide6; the daemon tests do not
    HAVE_QT = False


def load_bar():
    spec = importlib.util.spec_from_file_location("nimbus_windows_bar", ROOT / "windows" / "bar.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class BridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bar = load_bar()

    def bridge(self):
        b = self.bar.Bridge.__new__(self.bar.Bridge)
        QObject.__init__(b)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        log = pathlib.Path(tmp) / "nimbusd-errors.log"
        log.write_text("Traceback (most recent call last):\nKeyError: 'secret detail'\n", encoding="utf-8")
        b.sent, b.got = [], []
        b._feedback, b.last_run = "normal", ""
        b.draws = self.bar.support.DrawTracker()
        b.draw_lines = {}
        b._hold, b._hold_lock = None, __import__("threading").Lock()  # the QML is "loaded": lines go straight through
        b.nimbusd = type("D", (), {"errlog": log, "write": lambda s, line: b.sent.append(line)})()
        b.client.connect(lambda line: b.got.append(json.loads(line)))
        return b

    def test_commands_pass_through_untouched(self):
        b = self.bridge()
        for cmd in ({"cmd": "fix", "id": "retry", "run": "r1"}, {"cmd": "undo", "undo_id": "u41"}, {"cmd": "pause", "mode": "step"},
                    {"cmd": "resume"}, {"cmd": "takeover"}):
            b.send(json.dumps(cmd))
        self.assertEqual([json.loads(x)["cmd"] for x in b.sent], ["fix", "undo", "pause", "resume", "takeover"])

    def test_feedback_command_reaches_the_daemon_and_the_overlay(self):
        b = self.bridge()
        seen = []
        b.feedbackChanged.connect(lambda: seen.append(b.feedback))
        b.send(json.dumps({"cmd": "feedback", "level": "detailed"}))
        self.assertEqual(json.loads(b.sent[-1]), {"cmd": "feedback", "level": "detailed"})
        self.assertEqual(b.feedback, "detailed")
        self.assertEqual(seen, ["detailed"])
        b.send(json.dumps({"cmd": "feedback", "level": "loud"}))     # not a level: remembered level stays
        self.assertEqual(b.feedback, "detailed")

    def test_crash_during_a_run_says_why_in_plain_words(self):
        b = self.bridge()
        b._client_line(json.dumps({"ev": "step", "data": {"run": "r7", "seq": 3, "id": "s1", "label": "Opening Gmail"}}))
        self.assertEqual(b.last_run, "r7")
        b.got.clear()
        b._client_died()
        evs = {e["ev"]: e["data"] for e in b.got}
        self.assertEqual(list(evs), ["conn", "fail", "exit"])
        self.assertEqual(evs["conn"]["state"], "restarted")
        fail = evs["fail"]
        self.assertEqual(fail["run"], "r7")
        self.assertEqual(fail["source"], "app")
        self.assertEqual(fail["fix"]["id"], "retry")
        self.assertNotIn("KeyError", fail["reason"])            # the exception text never reaches the screen
        self.assertIn("KeyError", fail["raw"])                  # it goes to the log field
        self.assertIs(evs["exit"]["verified"], False)
        self.assertEqual(evs["exit"]["outcome"], "failed")
        self.assertEqual(b.last_run, "")

    def test_crash_while_idle_only_says_restarted(self):
        b = self.bridge()
        b._client_line(json.dumps({"ev": "exit", "data": {"run": "r1", "ok": True, "outcome": "done", "verified": True}}))
        b.got.clear()
        b._client_died()
        self.assertEqual([e["ev"] for e in b.got], ["conn"])

    def test_every_shared_card_reaches_the_windows_qml_dir(self):
        names = {p.name for p in self.bar.shared_components()}
        for want in ("FailureCard.qml", "NimbusButton.qml", "TargetRing.qml", "Annotation.qml"):
            self.assertIn(want, names)
        self.assertNotIn("shell.qml", names)
        self.assertNotIn("Island.qml", names)                    # imports Quickshell
        for p in self.bar.shared_components():
            self.assertNotIn("import Quickshell", p.read_text(encoding="utf-8"))
        dest = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, dest, True)
        qml = self.bar.build_qml(dest)
        self.assertTrue(qml.exists())
        self.assertTrue((dest / "WinBloomHost.qml").exists())
        self.assertTrue((dest / "bloom" / "BloomStage.qml").exists())
        for n in names:
            self.assertTrue((dest / n).exists(), n)


if HAVE_QT:
    class FakeBridge(QObject):
        client = Signal(str)
        voice = Signal(str)
        toggled = Signal()
        talkPressed = Signal()
        shown = Signal()
        relaunch = Signal()
        feedbackChanged = Signal()

        def __init__(self):
            super().__init__()
            self.sent, self.level = [], "normal"

        avatarUrl = Property(str, lambda s: QUrl.fromLocalFile(str(ROOT / "shell" / "assets" / "avatar.png")).toString(), constant=True)
        feedback = Property(str, lambda s: s.level, notify=feedbackChanged)

        @Slot(str)
        def send(self, line): self.sent.append(json.loads(line))
        @Slot(str)
        def voiceSend(self, line): pass
        @Slot(result=str)
        def loadSettings(self): return "{}"
        @Slot(str)
        def saveSettings(self, t): pass
        @Slot(str)
        def setMask(self, t): pass
        @Slot(str)
        def setFeedback(self, level): self.level = level; self.feedbackChanged.emit()
        @Slot()
        def startMove(self): pass
        @Slot()
        def resetPosition(self): pass
        @Slot()
        def quit(self): pass


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class BarQmlTests(unittest.TestCase):
    """The real windows/bar.qml with the shared components, driven by daemon events."""

    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv)
        cls.bar = load_bar()

    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        qml = self.bar.build_qml(self.dir)
        self.br = FakeBridge()
        self.view = QQuickView()
        self.view.rootContext().setContextProperty("bridge", self.br)
        self.view.setSource(QUrl.fromLocalFile(str(qml)))
        errs = [e.toString() for e in self.view.errors()]
        self.assertEqual(self.view.status(), QQuickView.Ready, errs)
        self.view.resize(760, 700)
        self.view.show()
        self.root = self.view.rootObject()
        self.fb = self.root.findChild(QObject, "feedback")
        self.addCleanup(self.view.close)

    def ev(self, name, data=None):
        o = {"ev": name}
        if data is not None:
            o["data"] = data
        self.br.client.emit(json.dumps(o))
        self.app.processEvents()

    def js(self, v):
        return v.toVariant() if hasattr(v, "toVariant") else v

    def state(self):
        return self.fb.property("runState")

    def test_loads_without_errors_and_palette_is_the_linux_one(self):
        # the eight tokens of shell/shell.qml, one value each (the font is the only platform-specific token)
        want = dict(glass="#f51b1d30", glassHi="#ff1b1d30", hairline="#24ffffff", cyan="#ff83e4fa", violet="#ffbdaaff",
                    ink="#fff5f5ff", dim="#ffb0b4ce", danger="#ffff899c")
        for k, v in want.items():
            self.assertEqual(self.root.property(k).name(self.root.property(k).NameFormat.HexArgb), v, k)
        # the font is the shared UI.Type token now (Segoe UI Variable Text on Windows, Google Sans Flex elsewhere)
        self.assertEqual(self.root.property("sans"), "Segoe UI Variable Text" if sys.platform == "win32" else "Google Sans Flex")

    def test_a_run_shows_thinking_then_the_step_then_a_verified_finish(self):
        self.ev("ack", {"run": "r1", "seq": 1})
        self.ev("thinking", {"run": "r1", "seq": 2, "model": "Sonnet 5.5", "started": int(time.time() * 1000)})
        self.assertEqual(self.state(), "thinking")
        self.ev("step", {"run": "r1", "seq": 3, "id": "s1", "label": "Opening Gmail", "icon": "open_in_new"})
        self.assertEqual(self.state(), "acting")
        self.ev("exit", {"run": "r1", "seq": 4, "ok": True, "outcome": "done", "verified": True, "ms": 3200})
        self.assertEqual(self.state(), "finished-verified")

    def test_ok_without_verification_is_never_done(self):
        self.ev("ack", {"run": "r1", "seq": 1})
        self.ev("exit", {"run": "r1", "seq": 2, "ok": True, "outcome": "done", "verified": False})
        self.assertEqual(self.state(), "finished-unverified")
        self.assertNotIn("Done", self.root.property("status"))

    def test_a_stop_is_not_a_failure_and_open_steps_are_not_run(self):
        self.ev("ack", {"run": "r1", "seq": 1})
        self.ev("step", {"run": "r1", "seq": 2, "id": "s1", "label": "Click Compose", "icon": "ads_click"})
        self.ev("exit", {"run": "r1", "seq": 3, "ok": False, "outcome": "stopped", "verified": None, "stop_reason": "you said stop"})
        self.assertEqual(self.state(), "stopped")
        self.assertIsNone(self.fb.property("failure"))
        self.assertEqual(self.root.property("errorText"), "")

    def test_failure_shows_the_plain_reason_never_the_raw_error(self):
        self.ev("ack", {"run": "r1", "seq": 1})
        self.ev("fail", {"run": "r1", "seq": 2, "source": "model", "reason": "Sonnet 5.5 did not answer in time.",
                         "fix": {"id": "retry", "label": "Try again"}, "partial": [], "raw": "TimeoutError: 120"})
        self.ev("exit", {"run": "r1", "seq": 3, "ok": False, "outcome": "failed", "verified": False, "error": "TimeoutError: 120"})
        self.assertEqual(self.state(), "failed")
        self.assertEqual(self.root.property("errorText"), "")
        self.assertEqual(self.js(self.fb.property("failure"))["reason"], "Sonnet 5.5 did not answer in time.")

    def test_target_and_step_points_are_left_for_the_overlay_but_do_not_break_the_bar(self):
        self.ev("ack", {"run": "r1", "seq": 1})
        self.ev("step", {"run": "r1", "seq": 2, "id": "s1", "label": "Click Send", "icon": "ads_click", "points": [[400, 300]]})
        self.ev("target", {"run": "r1", "seq": 3, "step": "s1", "label": "Send  ·  Gmail", "rect": [10, 10, 80, 30], "kind": "element"})
        self.assertEqual(self.js(self.fb.property("target"))["label"], "Send  ·  Gmail")
        self.ev("draw", {"id": "d1", "kind": "arrow", "at": [10, 10], "to": [50, 50]})
        self.assertEqual(self.state(), "acting")

    def test_intent_reaches_the_consent_prompt_and_answer_goes_to_the_daemon(self):
        self.ev("ack", {"run": "r1", "seq": 1})
        self.ev("intent", {"run": "r1", "seq": 2, "id": "c1", "summary": "Send this message to Priya", "irreversible": True, "timeout_s": 60})
        self.ev("confirm", {"run": "r1", "seq": 3, "id": "c1", "summary": "gmail.send"})
        c = self.js(self.root.property("confirm"))
        self.assertEqual(c["intent"], "Send this message to Priya")
        self.assertTrue(c["irreversible"])
        QMetaObject.invokeMethod(self.root, "answer", Q_ARG("QVariant", False), Q_ARG("QVariant", False))
        self.assertEqual(self.br.sent[-1], {"cmd": "confirm", "id": "c1", "ok": False, "always": False})
        self.assertIsNone(self.root.property("confirm"))

    def test_confirm_timeout_is_not_reported_as_a_no(self):
        self.ev("ack", {"run": "r1", "seq": 1})
        self.ev("confirm", {"run": "r1", "seq": 2, "id": "c1", "summary": "delete", "timeout_s": 10})
        self.ev("confirm_result", {"id": "c1", "outcome": "timeout"})
        self.assertIsNone(self.root.property("confirm"))
        self.assertEqual(self.fb.property("confirmNote"), "You did not answer in time, so Nimbus did not do it.")

    def test_quiet_cards_become_pills_not_the_centre_card(self):
        now = time.time()
        self.ev("card", {"type": "timer", "id": "t1", "label": "Focus", "ends": now + 600, "total": 1500, "quiet": True})
        self.ev("card", {"type": "media", "id": "media", "title": "Midnight City", "playing": True, "quiet": True})
        self.assertIsNone(self.root.property("card"))
        self.assertEqual(self.root.property("liveCount"), 2)

    def test_bg_event_feeds_the_background_pills(self):
        self.ev("bg", {"jobs": [{"id": "l1", "kind": "loop", "label": "Watch inbox", "state": "running", "every_s": 300},
                                {"id": "j9", "kind": "job", "label": "Old", "state": "done"}]})
        self.assertEqual(len(self.js(self.fb.property("bg"))), 2)

    def test_fix_buttons_retry_here_and_open_settings_here(self):
        QMetaObject.invokeMethod(self.root, "send", Q_ARG("QVariant", "send the report"))
        self.ev("ack", {"run": "r1", "seq": 1})
        self.ev("fail", {"run": "r1", "seq": 2, "source": "model", "reason": "Sonnet 5.5 did not answer in time.",
                         "fix": {"id": "retry", "label": "Try again"}, "partial": []})
        self.ev("exit", {"run": "r1", "seq": 3, "ok": False, "outcome": "failed", "verified": False})
        n = len(self.br.sent)
        QMetaObject.invokeMethod(self.root, "toClient", Q_ARG("QVariant", {"cmd": "fix", "id": "retry", "run": "r1"}))
        self.app.processEvents()
        runs = [m for m in self.br.sent[n:] if m.get("cmd") == "run"]
        self.assertEqual([m["text"] for m in runs], ["send the report"])            # run again here, not a daemon fix
        self.assertFalse([m for m in self.br.sent[n:] if m.get("cmd") == "fix"])
        QMetaObject.invokeMethod(self.root, "toClient", Q_ARG("QVariant", {"cmd": "fix", "id": "open_settings"}))
        self.assertTrue(self.root.property("fullSettingsOpen"))                      # the one settings window
        QMetaObject.invokeMethod(self.root, "toClient", Q_ARG("QVariant", {"cmd": "fix", "id": "reconnect_browser", "run": ""}))
        self.assertEqual(self.br.sent[-1]["cmd"], "fix")                              # the rest is the daemon's

    def test_speech_process_stopping_is_said_not_swallowed(self):
        self.br.voice.emit(json.dumps({"ready": True}))
        self.app.processEvents()
        self.assertTrue(self.root.property("voiceReady"))
        self.br.voice.emit(json.dumps({"ev": "exited"}))
        self.app.processEvents()
        self.assertFalse(self.root.property("voiceReady"))
        self.assertEqual(len(self.js(self.root.property("voiceCrashes"))), 1)

    def test_change_and_exit_are_kept_as_the_daemon_sent_them_for_the_receipt(self):
        self.ev("ack", {"run": "r1", "seq": 1})
        self.ev("exit", {"run": "r1", "seq": 2, "ok": True, "outcome": "done", "verified": True, "ms": 1000})
        self.assertIsNotNone(self.root.property("rawExit"))
        self.assertIsNone(self.root.property("rawChange"))
        self.ev("ack", {"run": "r2", "seq": 1})
        self.ev("change", {"run": "r2", "seq": 2, "summary": "Moved 3 files to Archive", "items": [], "undo_id": "u1", "undo_until": int(time.time() * 1000) + 600000})
        self.assertEqual(self.js(self.root.property("rawChange"))["undo_id"], "u1")

    def test_feedback_setting_reaches_daemon_and_overlay(self):
        QMetaObject.invokeMethod(self.root, "setFeedback", Q_ARG("QVariant", "quiet"))
        self.assertEqual(self.br.sent[-1], {"cmd": "feedback", "level": "quiet"})
        self.assertEqual(self.root.property("feedbackLevel"), "quiet")

    def test_connection_restart_and_voice_status_reach_the_reducer(self):
        self.ev("conn", {"state": "down", "since": 1, "detail": "Browser bridge", "fix": {"id": "reconnect_browser", "label": "Reconnect browser"}})
        self.assertEqual(self.js(self.fb.property("conn"))["state"], "down")
        self.br.voice.emit(json.dumps({"ev": "status", "text": "Downloading the speech model", "kind": "model_download"}))
        self.app.processEvents()
        self.assertEqual(self.fb.property("voiceStatus"), "Downloading the speech model")


if HAVE_QT:
    class FakeOverlayScreen(QObject):
        """windows/bar.py OverlayScreen as the overlay sees it: a monitor covering x 100..1100 of the desktop."""
        def __init__(self):
            super().__init__()
            self.active = None

        dpr = Property(float, lambda s: 1.0, constant=True)

        @Slot(float, float, result="QVariantMap")
        def local(self, x, y):
            return {"x": x - 100, "y": y, "on": 100 <= x < 1100}

        @Slot(bool)
        def setActive(self, on): self.active = on


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class OverlayQmlTests(unittest.TestCase):
    """windows/overlay.qml: the pointer, the target ring and the drawings, from the same events as the Linux pointer layer."""

    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv)

    def load(self, level="normal"):
        self.br = FakeBridge()
        self.br.level = level
        self.ov = FakeOverlayScreen()
        self.view = QQuickView()
        self.view.rootContext().setContextProperty("bridge", self.br)
        self.view.rootContext().setContextProperty("ov", self.ov)
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        self.view.setSource(QUrl.fromLocalFile(str(ROOT / "windows" / "overlay.qml")))
        self.assertEqual(self.view.status(), QQuickView.Ready, [e.toString() for e in self.view.errors()])
        self.view.resize(1000, 600)
        self.view.show()
        self.addCleanup(self.view.close)
        self.root = self.view.rootObject()
        self.ring = self.root.findChild(QObject, "targetRing")

    def ev(self, name, data):
        self.br.client.emit(json.dumps({"ev": name, "data": data}))
        self.app.processEvents()

    def click_step(self):
        self.ev("step", {"id": "s1", "label": "Click Compose", "icon": "ads_click", "points": [[500, 300]]})
        self.ev("target", {"run": "r1", "step": "s1", "label": "Compose  ·  Gmail", "rect": [400, 260, 160, 50], "kind": "element"})

    def test_target_ring_shows_for_a_click_and_is_converted_to_this_monitor(self):
        self.load()
        self.click_step()
        self.assertTrue(self.ring.property("shown"))
        self.assertEqual(self.ring.property("rx"), 297.0)          # 400 - 100 (monitor origin) - 3 (outset)
        self.assertTrue(self.ov.active)
        self.assertEqual(self.root.property("pointerLabel"), "")    # the ring's caption names the element; one pill, not two

    def test_a_target_on_another_monitor_is_not_drawn_here(self):
        self.load()
        self.ev("step", {"id": "s1", "label": "Click Compose", "icon": "ads_click"})
        self.ev("target", {"run": "r1", "step": "s1", "label": "Compose", "rect": [1500, 260, 160, 50], "kind": "element"})
        self.assertFalse(self.ring.property("shown"))

    def test_quiet_never_shows_the_ring_and_keeps_the_pointer_caption(self):
        self.load("quiet")
        self.click_step()
        self.assertFalse(self.ring.property("shown"))
        self.assertEqual(self.root.property("pointerLabel"), "Click Compose")

    def test_normal_ignores_targets_of_steps_that_are_not_click_or_type(self):
        self.load("normal")
        self.ev("step", {"id": "s1", "label": "Open Gmail", "icon": "open_in_new"})
        self.ev("target", {"run": "r1", "step": "s1", "label": "Gmail", "rect": [400, 260, 160, 50], "kind": "window"})
        self.assertFalse(self.ring.property("shown"))
        self.br.level = "detailed"
        self.br.feedbackChanged.emit()
        self.ev("target", {"run": "r1", "step": "s1", "label": "Gmail", "rect": [400, 260, 160, 50], "kind": "window"})
        self.assertTrue(self.ring.property("shown"))               # the overlay follows the bar's Feedback setting

    def test_result_fail_and_exit_take_the_ring_away(self):
        self.load()
        self.click_step()
        self.ev("result", {"id": "s1", "ok": True, "state": "ok"})
        self.assertFalse(self.ring.property("shown"))
        self.click_step()
        self.ev("fail", {"run": "r1", "reason": "x", "fix": None})
        self.assertFalse(self.ring.property("shown"))
        self.click_step()
        self.ev("exit", {"run": "r1", "ok": True, "outcome": "done", "verified": True})
        self.assertFalse(self.ring.property("shown"))

    def test_drawings_still_work_on_this_monitor(self):
        self.load()
        self.ev("draw", {"id": "d1", "shape": "box", "at": [300, 200], "size2": [100, 50], "color": "#ff4d4d"})
        self.assertTrue(self.root.property("active"))


if __name__ == "__main__":
    unittest.main()
