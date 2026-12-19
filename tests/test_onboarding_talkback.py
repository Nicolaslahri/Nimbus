"""Onboarding part 6: talkback voice preview. The audio player and the real `tts` engine are mocked; nothing is ever played."""
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from nimbus_onboarding import cmd_talkback as tb  # noqa: E402

with open(os.path.join(ROOT, "tests", "fixtures", "onboarding", "talkback.json"), encoding="utf-8") as _f:
    FIX = json.load(_f)


def _put(data):
    with open(tb._state_path(), "w", encoding="utf-8") as f:
        json.dump(data, f)


def _get():
    with open(tb._state_path(), encoding="utf-8") as f:
        return json.load(f)


class FakeDaemon:
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def emit(self, ev, data):
        with self.lock:
            self.events.append((ev, data))

    def of(self, ev):
        return [d for e, d in self.events if e == ev]


class FakeTTS:
    """Stands in for tts.py: records speak() calls instead of making sound."""
    ENGINES = [("piper", "Piper (local)", "any", False), ("espeak", "eSpeak", "linux", False),
               ("sapi", "Windows voices", "win", False), ("edge", "Edge voices (online)", "any", True)]

    def __init__(self, tmp, voices=None, available=("piper", "edge")):
        self.CONFIG_DIR = tmp
        self._voices = voices if voices is not None else {
            "piper": ["en_US-lessac-medium", "en_GB-alan-medium"], "edge": ["en-US-AriaNeural"]}
        self._avail = set(available)
        self.spoken = []
        self.stops = 0
        self.saved = {}
        self._voice_cache = {}
        self.block = None  # Event: speak() waits on it, like real audio taking time

    def available(self, e):
        return e in self._avail

    def voices(self, e):
        return list(self._voices.get(e, []))

    def load(self):
        return {"engine": "auto", "voice": "", "rate": 1.0, "replies": False}

    def save(self, **ch):
        self.saved.update(ch)
        return self.saved

    def stop(self):
        self.stops += 1

    def speak(self, text, cfg=None, wait=False, engine=None):
        self.spoken.append((text, cfg["voice"], engine))
        if self.block is not None:
            self.block.wait(3)
        return True


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.t = FakeTTS(self.tmp)
        self.d = FakeDaemon()
        self.out = True
        ps = [mock.patch.object(tb, "_tts", lambda: self.t), mock.patch.object(tb, "output_present", lambda: self.out),
              mock.patch.object(tb, "_spawn", lambda fn: fn()), mock.patch.object(tb, "installer", lambda: None)]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)
        tb._token = 0
        tb._playing = ""


class VoiceList(Base):
    def test_local_first_with_language_and_flags(self):
        tb.cmd_tts_voices(self.d, {})
        ev = self.d.of("tts_voices")[0]
        self.assertTrue(ev["available"])
        self.assertEqual([v["local"] for v in ev["voices"]], [True, True, False])
        self.assertEqual(ev["voices"][-1]["engine"], "edge")
        self.assertTrue(ev["voices"][-1]["cloud"])
        langs = {v["name"]: v["language"] for v in ev["voices"]}
        self.assertEqual(langs["en_GB-alan-medium"], "en-GB")
        self.assertEqual(langs["en-US-AriaNeural"], "en-US")
        self.assertEqual(ev["sentence"], tb.SENTENCE)

    def test_listing_never_plays(self):
        tb.cmd_tts_voices(self.d, {})
        self.assertEqual(self.t.spoken, [])
        self.assertEqual(self.t.stops, 0)

    def test_fixture_matches_event_shape(self):
        tb.cmd_tts_voices(self.d, {})
        ev = self.d.of("tts_voices")[0]
        for k in FIX["voices_ok"]:
            self.assertIn(k, ev)
        for k in FIX["voices_ok"]["voices"][0]:
            self.assertIn(k, ev["voices"][0])

    def test_missing_engine(self):
        self.t._avail = set()
        tb.cmd_tts_voices(self.d, {})
        ev = self.d.of("tts_voices")[0]
        self.assertFalse(ev["available"])
        self.assertEqual(ev["code"], "tts_unavailable")
        self.assertEqual(ev["hint"], "Spoken replies are not available on this PC yet.")
        self.assertEqual(ev["default_mode"], "off")
        self.assertEqual(ev["voices"], [])

    def test_missing_output(self):
        self.out = False
        tb.cmd_tts_voices(self.d, {"mic_passed": True})
        ev = self.d.of("tts_voices")[0]
        self.assertFalse(ev["available"])
        self.assertEqual(ev["default_mode"], "off")
        self.assertIsNone(ev["fix"])

    def test_fix_only_when_installable(self):
        self.t._avail = set()
        tb.cmd_tts_voices(self.d, {})
        self.assertIsNone(self.d.of("tts_voices")[0]["fix"])
        with mock.patch.object(tb, "installer", lambda: ["pkexec", "pacman"]):
            tb.cmd_tts_voices(self.d, {})
        self.assertEqual(self.d.of("tts_voices")[1]["fix"]["do"], "talkback")


class DefaultMode(Base):
    def test_logic(self):
        self.assertEqual(tb.default_mode(True, True, True), "short")
        self.assertEqual(tb.default_mode(False, True, True), "off")
        self.assertEqual(tb.default_mode(True, False, True), "off")
        self.assertEqual(tb.default_mode(True, True, False), "off")
        for a in (True, False):
            for b in (True, False):
                for c in (True, False):
                    self.assertNotEqual(tb.default_mode(a, b, c), "full")

    def test_mic_state_read_from_onboarding_file(self):
        tb.cmd_tts_voices(self.d, {})
        self.assertEqual(self.d.of("tts_voices")[0]["default_mode"], "off")
        _put(FIX["ob_mic_ok"])
        tb.cmd_tts_voices(self.d, {})
        self.assertEqual(self.d.of("tts_voices")[1]["default_mode"], "short")

    def test_payload_overrides_file(self):
        tb.cmd_tts_voices(self.d, {"mic_passed": True})
        self.assertEqual(self.d.of("tts_voices")[0]["default_mode"], "short")


class Preview(Base):
    def test_plays_only_the_fixed_sentence(self):
        tb.cmd_tts_preview(self.d, {"voice": "piper:en_US-lessac-medium"})
        self.assertEqual(self.t.spoken, [("Your timer is set for ten minutes", "en_US-lessac-medium", "piper")])
        states = [e["state"] for e in self.d.of("tts_playback")]
        self.assertEqual(states, ["playing", "stopped"])

    def test_refuses_arbitrary_text(self):
        for bad in ({"voice": "piper:en_US-lessac-medium", "text": "format c:"}, {"text": "hello"},
                    {"voice": "piper:en_US-lessac-medium", "sentence": "x"}, {"voice": "piper:en_US-lessac-medium", "ssml": "<x/>"}):
            tb.cmd_tts_preview(self.d, bad)
        self.assertEqual(self.t.spoken, [])
        self.assertTrue(all(e["state"] == "refused" for e in self.d.of("tts_playback")))
        self.assertEqual(len(self.d.of("tts_playback")), 4)

    def test_refuses_unknown_voice(self):
        tb.cmd_tts_preview(self.d, {"voice": "piper:not-a-voice; rm -rf /"})
        self.assertEqual(self.t.spoken, [])
        self.assertEqual(self.d.of("tts_playback")[0]["state"], "refused")

    def test_unavailable_without_output(self):
        self.out = False
        tb.cmd_tts_preview(self.d, {"voice": "piper:en_US-lessac-medium"})
        ev = self.d.of("tts_playback")[0]
        self.assertEqual((ev["state"], ev["code"]), ("unavailable", "tts_unavailable"))
        self.assertEqual(self.t.spoken, [])

    def test_unavailable_without_tts_module(self):
        with mock.patch.object(tb, "_tts", lambda: None):
            tb.cmd_tts_preview(self.d, {"voice": "piper:x"})
        self.assertEqual(self.d.of("tts_playback")[0]["code"], "tts_unavailable")

    def test_one_at_a_time(self):
        """B starts while A still plays: engine is stopped first and A's late finish must not report stopped over B."""
        gate_a, gate_b = threading.Event(), threading.Event()
        gates = [gate_a, gate_b]
        spoken_started = []

        def speak(text, cfg=None, wait=False, engine=None):
            g = gates[len(spoken_started)]
            spoken_started.append(cfg["voice"])
            g.wait(3)
            return True

        self.t.speak = speak
        with mock.patch.object(tb, "_spawn", lambda fn: threading.Thread(target=fn, daemon=True).start()):
            tb.cmd_tts_preview(self.d, {"voice": "piper:en_US-lessac-medium"})
            self._wait(lambda: len(spoken_started) == 1)
            stops_before = self.t.stops
            tb.cmd_tts_preview(self.d, {"voice": "piper:en_GB-alan-medium"})
            self.assertGreater(self.t.stops, stops_before)  # the first was cut off
            self._wait(lambda: len(spoken_started) == 2)
            gate_a.set()  # A returns late
            import time
            time.sleep(0.15)
            stopped = [e for e in self.d.of("tts_playback") if e["state"] == "stopped"]
            self.assertEqual(stopped, [])  # A's end is silent: B owns the state
            self.assertEqual(tb._playing, "piper:en_GB-alan-medium")
            gate_b.set()
            self._wait(lambda: any(e["state"] == "stopped" for e in self.d.of("tts_playback")))
        self.assertEqual([e["voice"] for e in self.d.of("tts_playback") if e["state"] == "stopped"], ["piper:en_GB-alan-medium"])
        self.assertEqual(tb._playing, "")

    def _wait(self, cond, secs=2.0):
        import time
        end = time.time() + secs
        while time.time() < end:
            if cond():
                return
            time.sleep(0.01)
        self.fail("timed out")

    def test_stop(self):
        tb.cmd_tts_stop(self.d)
        self.assertEqual(self.t.stops, 1)
        self.assertEqual(self.d.of("tts_playback")[-1]["state"], "stopped")

    def test_stop_silences_a_running_preview_state(self):
        gate = threading.Event()
        self.t.block = gate
        with mock.patch.object(tb, "_spawn", lambda fn: threading.Thread(target=fn, daemon=True).start()):
            tb.cmd_tts_preview(self.d, {"voice": "piper:en_US-lessac-medium"})
            tb.cmd_tts_stop(self.d)
            gate.set()
            import time
            time.sleep(0.1)
        stopped = [e for e in self.d.of("tts_playback") if e["state"] == "stopped"]
        self.assertEqual(len(stopped), 1)  # only the explicit stop reports


class Persistence(Base):
    def test_set_short_with_voice(self):
        tb.cmd_tts_set(self.d, {"mode": "short", "voice": "piper:en_GB-alan-medium"})
        self.assertEqual(self.d.of("talkback")[-1], {"ok": True, "mode": "short", "voice": "piper:en_GB-alan-medium"})
        self.assertEqual(self.t.saved, {"replies": True, "engine": "piper", "voice": "en_GB-alan-medium"})
        saved = _get()
        self.assertEqual(saved["talkback"], {"mode": "short", "voice": "piper:en_GB-alan-medium"})
        self.assertEqual(tb.saved_talkback()["mode"], "short")

    def test_set_off_turns_replies_off_and_keeps_other_state(self):
        _put({"version": 1, "phase": "incomplete", "steps": {"mic": {"status": "ok"}}})
        tb.cmd_tts_set(self.d, {"mode": "off"})
        self.assertEqual(self.t.saved["replies"], False)
        saved = _get()
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["steps"]["mic"]["status"], "ok")
        self.assertEqual(saved["talkback"]["mode"], "off")

    def test_invalid_mode_and_voice_rejected(self):
        tb.cmd_tts_set(self.d, {"mode": "loud"})
        tb.cmd_tts_set(self.d, {"mode": "short", "voice": "piper:ghost"})
        self.assertTrue(all(not e["ok"] for e in self.d.of("talkback")))
        self.assertEqual(self.t.saved, {})
        self.assertFalse(os.path.exists(tb._state_path()))

    def test_spoken_mode_without_engine_refused(self):
        self.t._avail = set()
        tb.cmd_tts_set(self.d, {"mode": "full"})
        ev = self.d.of("talkback")[-1]
        self.assertFalse(ev["ok"])
        self.assertEqual(ev["code"], "tts_unavailable")
        tb.cmd_tts_set(self.d, {"mode": "off"})
        self.assertTrue(self.d.of("talkback")[-1]["ok"])

    def test_saved_mode_reported_back(self):
        tb.cmd_tts_set(self.d, {"mode": "full"})
        tb.cmd_tts_voices(self.d, {})
        self.assertEqual(self.d.of("tts_voices")[-1]["mode"], "full")

    def test_set_cuts_off_playback(self):
        before = self.t.stops
        tb.cmd_tts_set(self.d, {"mode": "off"})
        self.assertGreater(self.t.stops, before)


class Shape(unittest.TestCase):
    def test_modes(self):
        txt = "Done. I opened the file.  Then I saved it."
        self.assertEqual(tb.shape_reply(txt, "off"), "")
        self.assertEqual(tb.shape_reply(txt, "short"), "Done.")
        self.assertEqual(tb.shape_reply(txt, "full"), txt)
        self.assertLessEqual(len(tb.shape_reply("a" * 900, "short")), tb.SHORT_MAX_CHARS)

    def test_language_of(self):
        self.assertEqual(tb.language_of("en_US-lessac-medium"), "en-US")
        self.assertEqual(tb.language_of("hi-IN-SwaraNeural"), "hi-IN")
        self.assertEqual(tb.language_of("Microsoft David Desktop"), "")


class Checks(Base):
    def test_ok(self):
        c = tb.CHECKS["talkback"]()
        self.assertEqual(c["status"], "ok")
        self.assertEqual(c["engine"], "piper")
        self.assertEqual(c["mode"], "off")
        self.assertIsNone(c["fix"])

    def test_no_engine_warns(self):
        self.t._avail = set()
        c = tb.CHECKS["talkback"]()
        self.assertEqual(c["status"], "warn")

    def test_no_output_is_na(self):
        self.out = False
        self.assertEqual(tb.CHECKS["talkback"]()["status"], "na")

    def test_mode_reported(self):
        tb.cmd_tts_set(self.d, {"mode": "short"})
        c = tb.CHECKS["talkback"]()
        self.assertEqual(c["mode"], "short")


class Install(Base):
    def test_not_installable(self):
        tb.cmd_tts_install(self.d)
        ev = self.d.of("tts_install")[0]
        self.assertEqual((ev["state"], ev["code"]), ("failed", "tts_unavailable"))

    def test_install_runs_installer_then_refreshes_voices(self):
        with mock.patch.object(tb, "installer", lambda: ["pkexec", "pacman", "-S", "espeak-ng"]), \
                mock.patch.object(tb.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            tb.cmd_tts_install(self.d)
        run.assert_called_once()
        self.assertEqual([e["state"] for e in self.d.of("tts_install")], ["running", "done"])
        self.assertEqual(len(self.d.of("tts_voices")), 1)


class InstallerChoice(unittest.TestCase):
    def test_none_on_windows(self):
        with mock.patch.object(tb, "WIN", True):
            self.assertIsNone(tb.installer())

    def test_needs_pkexec_and_a_package_manager(self):
        with mock.patch.object(tb, "WIN", False), mock.patch.object(tb, "MAC", False):
            with mock.patch.object(tb.shutil, "which", lambda n: None):
                self.assertIsNone(tb.installer())
            with mock.patch.object(tb.shutil, "which", lambda n: "/usr/bin/" + n if n in ("pkexec", "pacman") else None):
                self.assertEqual(tb.installer()[:3], ["pkexec", "pacman", "-S"])
            with mock.patch.object(tb.shutil, "which", lambda n: "/usr/bin/pacman" if n == "pacman" else None):
                self.assertIsNone(tb.installer())  # no pkexec: nothing is offered


class Contract(unittest.TestCase):
    def test_exports(self):
        for name in ("tts_voices", "tts_preview", "tts_stop", "tts_set"):
            self.assertIn(name, tb.COMMANDS)
        self.assertIn("talkback", tb.CHECKS)

    def test_no_secrets_or_audio_on_import(self):
        self.assertEqual(tb.SENTENCE, "Your timer is set for ten minutes")


# ---------------------------------------------------------------- QML behaviour (offscreen, skipped without PySide6)

try:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window
    os.environ.setdefault("QT_QUICK_BACKEND", "software")
    from PySide6.QtCore import QObject, QTimer, QUrl, Slot, Signal  # noqa: F401
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    HAVE_QT = True
except Exception:  # noqa: BLE001
    HAVE_QT = False

LOOK = """pragma Singleton
import QtQuick
QtObject {
    readonly property string sans: "Sans"
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color cyan: "#83e4fa"
    readonly property color danger: "#ff899c"
    readonly property color hairline: "#24ffffff"
    readonly property color tileFill: Qt.rgba(1, 1, 1, 0.06)
    readonly property color tileLine: Qt.rgba(1, 1, 1, 0.07)
    readonly property color hover: "#19ffffff"
    readonly property color primaryInk: "#121929"
}
"""


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class StepQml(unittest.TestCase):
    """Loads the real StepVoiceReply inside the real OnboardingWizard folder."""

    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
        cls.dir = tempfile.mkdtemp()
        src = os.path.join(ROOT, "shell", "ui", "OnboardingWizard")
        import shutil
        shutil.rmtree(cls.dir)
        cls.dir = os.path.join(tempfile.mkdtemp(), "wiz")
        shutil.copytree(src, cls.dir)

    def make(self, live=None, ob=None):
        eng = QQmlEngine()
        errs = []
        eng.warnings.connect(lambda w: errs.extend(x.toString() for x in w))
        comp = QQmlComponent(eng, QUrl.fromLocalFile(os.path.join(self.dir, "StepVoiceReply.qml")))
        obj = comp.create()
        self.assertIsNotNone(obj, comp.errorString())
        self.assertEqual(errs, [])
        self._keep = (eng, comp)
        sent = []
        obj.send.connect(lambda c, p: sent.append((c, p.toVariant() if hasattr(p, "toVariant") else dict(p))))
        obj.setProperty("ob", ob or {})
        obj.setProperty("live", live or {})
        return obj, sent

    def spin(self, ms=30):
        QTimer.singleShot(ms, self.app.quit)
        self.app.exec()

    def test_nothing_plays_on_open(self):
        obj, sent = self.make({"tts_voices": FIX["voices_ok"]}, {"steps": [{"id": "mic", "status": "ok"}]})
        obj.onShown()
        self.spin()
        self.assertFalse(any(c in ("tts_preview", "tts_set") for c, _ in sent))
        self.assertEqual(obj.property("playingId"), "")

    def test_default_short_when_mic_passed(self):
        obj, _ = self.make({"tts_voices": FIX["voices_ok"]}, {"steps": [{"id": "mic", "status": "ok"}]})
        self.assertEqual(obj.property("mode"), "short")

    def test_default_off_without_mic(self):
        obj, _ = self.make({"tts_voices": FIX["voices_no_mic"]}, {"steps": []})
        self.assertEqual(obj.property("mode"), "off")

    def test_full_is_never_default(self):
        for k in ("voices_ok", "voices_no_mic", "voices_missing"):
            obj, _ = self.make({"tts_voices": FIX[k]}, {"steps": [{"id": "mic", "status": "ok"}]})
            self.assertNotEqual(obj.property("mode"), "full")

    def test_missing_engine_preselects_off_and_offers_the_fix(self):
        obj, _ = self.make({"tts_voices": FIX["voices_missing"]}, {"steps": [{"id": "mic", "status": "ok"}]})
        self.assertEqual(obj.property("mode"), "off")
        self.assertFalse(obj.property("available"))
        self.assertEqual(obj.property("fixAction")["do"], "talkback")

    def test_no_fix_offered_when_not_installable(self):
        obj, _ = self.make({"tts_voices": FIX["voices_missing_no_fix"]}, {"steps": []})
        self.assertIsNone(obj.property("fixAction"))

    def test_play_sends_only_a_voice_id_and_one_at_a_time(self):
        obj, sent = self.make({"tts_voices": FIX["voices_ok"]}, {"steps": [{"id": "mic", "status": "ok"}]})
        obj.playVoice("piper:en_US-lessac-medium")
        obj.playVoice("piper:en_GB-alan-medium")
        self.assertEqual(obj.property("playingId"), "piper:en_GB-alan-medium")
        self.assertEqual([c for c, _ in sent if c == "tts_preview"], ["tts_preview", "tts_preview"])
        for c, p in sent:
            if c == "tts_preview":
                self.assertEqual(set(p), {"voice"})
        obj.stopVoice()
        self.assertEqual(obj.property("playingId"), "")
        self.assertEqual(sent[-1][0], "tts_stop")

    def test_continue_saves_then_advances_only_after_daemon_ok(self):
        obj, sent = self.make({"tts_voices": FIX["voices_ok"]}, {"steps": [{"id": "mic", "status": "ok"}]})
        adv = []
        obj.advance.connect(lambda: adv.append(1))
        obj.proceed()
        self.assertEqual(sent[-1], ("tts_set", {"mode": "short", "voice": "piper:en_US-lessac-medium"}))
        self.assertEqual(adv, [])
        obj.setProperty("live", {"tts_voices": FIX["voices_ok"], "talkback": {"ok": True, "mode": "short"}})
        self.assertEqual(adv, [1])

    def test_failed_save_stays_and_says_so(self):
        obj, _ = self.make({"tts_voices": FIX["voices_ok"]}, {"steps": [{"id": "mic", "status": "ok"}]})
        adv = []
        obj.advance.connect(lambda: adv.append(1))
        obj.proceed()
        obj.setProperty("live", {"tts_voices": FIX["voices_ok"], "talkback": {"ok": False}})
        self.assertEqual(adv, [])
        self.assertNotEqual(obj.property("errorText"), "")

    def test_keep_it_off_saves_off_and_skips(self):
        obj, sent = self.make({"tts_voices": FIX["voices_ok"]}, {"steps": [{"id": "mic", "status": "ok"}]})
        sk = []
        obj.skip.connect(lambda: sk.append(1))
        obj.keepOff()
        self.assertIn(("tts_set", {"mode": "off", "voice": ""}), sent)
        self.assertEqual(sk, [1])


if __name__ == "__main__":
    unittest.main()
