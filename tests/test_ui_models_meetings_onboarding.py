"""Settings pages added by shell/settings_wiring2: Models extras (fast model, Test, Find local models), Meetings, and
Setup / Discover on both hosts. Offscreen Qt only; the daemon side (meeting_capture.page_command) runs with fakes.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_ui_models_meetings_onboarding
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.test_settings_entry import HAVE_QT, Scene, pump  # noqa: E402

TMPL = """
import QtQuick
import "%(shell_ui)s"
import "%(shell)s/settings_wiring2/%(js)s.js" as W
%(extra_import)s
Item {
    id: top
    width: 900; height: 1400
    property string sentJson: "[]"
    property string liveJson: "{}"
    property string openedJson: "[]"
    property string readout: JSON.stringify(%(readout)s)
    function fire(name, args) { page[name].apply(page, args) }
    function setProp(name, v) { page[name] = (v === "__null__") ? null : v }
    QtObject {
        id: ui
        property var obLive: JSON.parse(top.liveJson)
        property var ob: ({})
        property string keyMsg: ""
        property string connectMsg: ""
        function toClient(m) { top.sentJson = JSON.stringify(JSON.parse(top.sentJson).concat([m])) }
        function openWizard(step) { top.openedJson = JSON.stringify(JSON.parse(top.openedJson).concat([step])) }
    }
    %(page)s { id: page; anchors.fill: parent }
    Component.onCompleted: { try { %(attach)s } catch (e) { top.sentJson = JSON.stringify(["ERR " + e + " " + e.lineNumber]) } }
}
"""


class Base(unittest.TestCase):
    PAGE = ""
    JS = ""
    READOUT = "{}"
    ATTACH = "W.attach(ui, page, Qt)"

    def setUp(self):
        self.s = Scene(TMPL, js=self.JS, page=self.PAGE, readout=self.READOUT, attach=self.ATTACH, extra_import="")
        self.top = self.s.root

    def sent(self):
        return json.loads(self.top.property("sentJson"))

    def clear(self):
        self.top.setProperty("sentJson", "[]")

    def r(self):
        return json.loads(self.top.property("readout"))

    def live(self, **kw):
        cur = json.loads(self.top.property("liveJson"))
        cur.update(kw)
        self.top.setProperty("liveJson", json.dumps(cur))
        pump(0.1)

    def fire(self, name, *args):
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt as QtC
        QMetaObject.invokeMethod(self.top, "fire", QtC.DirectConnection, Q_ARG("QVariant", name), Q_ARG("QVariant", list(args)))
        pump(0.05)

    def opened(self):
        return json.loads(self.top.property("openedJson"))


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class ModelsExtra(Base):
    PAGE = "ModelsPage"
    JS = "models_extra"
    READOUT = "{fastModel: page.fastModel, routingOn: page.routingOn, testingId: page.testingId, detecting: page.detecting, result: page.result}"

    def test_attach_asks_for_the_fast_model(self):
        self.assertIn({"cmd": "fast_model", "query": True}, self.sent())

    def test_fast_model_binds_to_the_daemon_event(self):
        self.assertEqual((self.r()["fastModel"], self.r()["routingOn"]), ("", False))
        self.live(fast_model={"model": "claude-haiku-5-5", "routing": True})
        self.assertEqual((self.r()["fastModel"], self.r()["routingOn"]), ("claude-haiku-5-5", True))
        self.live(fast_model={"model": "claude-haiku-5-5", "routing": False})   # off, but the choice is remembered
        self.assertEqual((self.r()["fastModel"], self.r()["routingOn"]), ("claude-haiku-5-5", False))

    def test_switch_and_pick_send_fast_model(self):
        self.clear()
        self.fire("fast_model", "claude-haiku-5-5", True)
        self.fire("fast_model", "claude-haiku-5-5", False)
        self.assertEqual(self.sent(), [{"cmd": "fast_model", "model": "claude-haiku-5-5", "routing": True},
                                       {"cmd": "fast_model", "routing": False}])

    def test_test_button_spins_until_the_provider_answers(self):
        self.clear()
        self.fire("test", "openai")
        self.assertEqual(self.sent(), [{"cmd": "provider_test", "provider": "openai"}])
        self.assertEqual(self.r()["testingId"], "openai")
        self.live(provider={"ok": True, "action": "test", "provider": "openai", "name": "OpenAI", "model": "gpt-x", "ms": 420})
        r = self.r()
        self.assertEqual(r["testingId"], "")
        self.assertEqual((r["result"]["action"], r["result"]["provider"], r["result"]["ok"]), ("test", "openai", True))
        self.assertEqual(r["result"]["message"], "OpenAI works: gpt-x answered in 420 ms")

    def test_failed_test_shows_the_daemons_sentence(self):
        self.fire("test", "openai")
        self.live(provider={"ok": False, "action": "test", "provider": "openai", "error": "No OpenAI key saved yet"})
        r = self.r()["result"]
        self.assertFalse(r["ok"])
        self.assertEqual(r["message"], "No OpenAI key saved yet")

    def test_find_local_models(self):
        self.clear()
        self.fire("provider_detect")
        self.assertEqual(self.sent(), [{"cmd": "provider_detect"}])
        self.assertTrue(self.r()["detecting"])
        self.live(provider={"ok": True, "action": "detect", "local": [{"name": "Ollama", "models": ["a", "b"]}]})
        r = self.r()
        self.assertFalse(r["detecting"])
        self.assertEqual(r["result"]["message"], "On this PC: Ollama (2)")
        self.live(provider={"ok": True, "action": "detect", "local": []})
        self.assertIn("No local model servers", self.r()["result"]["message"])

    def test_a_dismissed_banner_comes_back_with_the_next_result(self):
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt as QtC
        self.live(provider={"ok": True, "action": "detect", "local": []})
        QMetaObject.invokeMethod(self.top, "setProp", QtC.DirectConnection, Q_ARG("QVariant", "result"), Q_ARG("QVariant", "__null__"))
        pump(0.05)
        self.assertIsNone(self.r()["result"])
        self.live(provider={"ok": True, "action": "test", "provider": "x", "name": "X", "model": "m", "ms": 1})
        self.assertEqual(self.r()["result"]["action"], "test")

    def test_secret_fields_never_copied(self):
        self.live(provider={"ok": False, "action": "test", "provider": "x", "error": "bad", "key": "sk-secret", "url": "http://u"})
        self.assertNotIn("sk-secret", json.dumps(self.r()))


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class MeetingsWiring(Base):
    PAGE = "MeetingsPage"
    JS = "meetings"
    READOUT = "{st: page.st, loading: page.loading}"

    def test_attach_asks_for_state(self):
        self.assertIn({"cmd": "meeting_page", "op": "state"}, self.sent())

    def test_state_binds(self):
        self.assertFalse(self.r()["st"]["recording"])
        self.live(meeting_state={"recording": True, "settings": {"dir": "/x"}, "current": {"started": 1, "tracks": ["mic"], "bookmarks": 0, "errors": {}}})
        self.assertTrue(self.r()["st"]["recording"])

    def test_start_stop_mark_and_options_send_commands(self):
        self.clear()
        for m in ({"op": "start", "kind": "lecture", "title": "Physics"}, {"op": "mark", "note": "exam"}, {"op": "stop"},
                  {"op": "set", "keep_audio": True}, {"op": "open"}):
            self.fire("meeting", m)
        self.assertEqual(self.sent(), [dict(cmd="meeting_page", **m) for m in (
            {"op": "start", "kind": "lecture", "title": "Physics"}, {"op": "mark", "note": "exam"}, {"op": "stop"},
            {"op": "set", "keep_audio": True}, {"op": "open"})])

    def test_unknown_op_is_not_sent(self):
        self.clear()
        self.fire("meeting", {"op": "rm -rf"})
        self.assertEqual(self.sent(), [])


MEET_SCENE = """
import QtQuick
import "%(shell_ui)s"
Item {
    width: 900; height: 1400
    property string sentJson: "[]"
    property string stJson: "{}"
    MeetingsPage {
        id: page; objectName: "page"; anchors.fill: parent
        st: JSON.parse(parent.stJson)
        onMeeting: function (m) { parent.sentJson = JSON.stringify(JSON.parse(parent.sentJson).concat([m])) }
    }
}
"""

REC = {"recording": True, "error": "", "note": "", "settings": {"dir": "", "default_dir": "/home/u/Documents/Nimbus meetings", "mic": "", "keep_audio": False, "auto_offer": False},
       "current": {"title": "Meeting", "kind": "meeting", "started": 0, "tracks": ["mic", "system"], "bookmarks": 2, "lines": 4, "folder": "/f", "errors": {}}, "last": None}
IDLE = dict(REC, recording=False, current=None,
            last={"folder": "/f", "lines": 12, "bookmarks": 1, "seconds": 125, "complete": True})


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class MeetingsPageUi(unittest.TestCase):
    def scene(self, st):
        s = Scene(MEET_SCENE)
        s.root.setProperty("stJson", json.dumps(st))
        pump(0.15)
        return s

    def click(self, s, name):
        from PySide6.QtCore import QMetaObject
        item = s.find(name)
        self.assertIsNotNone(item, name)
        QMetaObject.invokeMethod(item, "click")
        pump(0.05)

    def sent(self, s):
        return json.loads(s.root.property("sentJson"))

    def test_idle_shows_start_not_stop(self):
        s = self.scene(IDLE)
        self.assertTrue(s.find("meetStart").isVisible())
        self.assertFalse(s.find("meetStop").isVisible())
        self.assertFalse(s.find("meetMark").isVisible())
        self.assertTrue(s.find("meetOpen").isVisible())
        self.assertIn("Last recording", s.shown_texts())

    def test_recording_shows_stop_and_mark(self):
        s = self.scene(REC)
        self.assertFalse(s.find("meetStart").isVisible())
        self.assertTrue(s.find("meetStop").isVisible())
        self.assertTrue(s.find("meetMark").isVisible())
        self.assertNotIn("Last recording", s.shown_texts())

    def test_start_sends_kind_and_title(self):
        s = self.scene(IDLE)
        s.find("meetTitle").setProperty("text", "Physics 101")
        self.click(s, "meetStart")
        got = [m for m in self.sent(s) if m.get("op") == "start"]
        self.assertEqual(got, [{"op": "start", "kind": "meeting", "title": "Physics 101"}])

    def test_stop_and_mark(self):
        s = self.scene(REC)
        s.find("meetMarkNote").setProperty("text", "exam hint")
        self.click(s, "meetMark")
        self.click(s, "meetStop")
        ops = [m for m in self.sent(s) if m.get("op") in ("mark", "stop")]
        self.assertEqual(ops, [{"op": "mark", "note": "exam hint"}, {"op": "stop"}])

    def test_options_toggle_sends_set(self):
        s = self.scene(IDLE)
        self.click(s, "meetKeepAudio")
        self.click(s, "meetAutoOffer")
        sets = [m for m in self.sent(s) if m.get("op") == "set"]
        self.assertEqual(sets, [{"op": "set", "keep_audio": True}, {"op": "set", "auto_offer": True}])

    def test_error_banner(self):
        s = self.scene(dict(IDLE, error="Couldn't record: no mic"))
        self.assertIn("Couldn't record: no mic", s.shown_texts())


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class SetupWiring(Base):
    PAGE = "SetupPage"
    JS = "setup"
    READOUT = "{ob: page.ob, osName: page.osName, providerName: page.providerName, localOnly: page.localOnly}"

    def test_attach_refreshes_and_binds_the_onboarding_object(self):
        self.assertIn({"cmd": "onboarding"}, self.sent())
        self.live(onboarding={"phase": "done", "steps": [{"id": "brain", "status": "ok", "via": ["claude"]}]})
        r = self.r()
        self.assertEqual(r["ob"]["phase"], "done")
        self.assertEqual(r["providerName"], "Claude")
        self.assertFalse(r["localOnly"])
        self.live(onboarding={"steps": [{"id": "brain", "via": ["local"]}]})
        self.assertTrue(self.r()["localOnly"])

    def test_buttons_become_commands(self):
        self.clear()
        self.fire("setupFix", "mic")
        self.fire("openWizard", "brain", "single")
        self.fire("openWizard", "welcome", "full")
        self.fire("runFullSetup")
        self.fire("command", "rescan:mic")
        self.fire("command", "perm_open_settings:mic")
        self.fire("command", "tts_set:local")
        self.fire("command", "signin")
        self.fire("command", "wizard:hotkey")
        self.fire("command", "retry")
        self.fire("command", "open_url:file:///etc/passwd")
        self.assertEqual(self.sent(), [
            {"cmd": "setup_fix", "id": "mic"}, {"cmd": "rescan", "ids": ["mic"]}, {"cmd": "perm_open_settings", "id": "mic"},
            {"cmd": "tts_set", "mode": "local"}, {"cmd": "signin"}])
        self.assertEqual(self.opened(), ["brain", "all", "all", "hotkey"])


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class DiscoverWiring(Base):
    PAGE = "DiscoverPage"
    JS = "discover"
    READOUT = "{items: page.items, loading: page.loading, error: page.error}"

    def test_loading_until_tips_arrive(self):
        self.assertIn({"cmd": "tips_list"}, self.sent())
        self.assertTrue(self.r()["loading"])
        self.live(tips={"items": [{"id": "a", "title": "A", "body": "b", "action": {"label": "Try", "cmd": "send", "payload": {"text": "hi"}}}]})
        r = self.r()
        self.assertFalse(r["loading"])
        self.assertEqual(r["items"][0]["id"], "a")

    def test_try_it_off_and_reload(self):
        self.live(tips={"items": []})
        self.clear()
        self.fire("tryIt", {"id": "a", "action": {"cmd": "send", "payload": {"text": "hi"}}})
        self.fire("setOff", "a", True)
        self.fire("reload")
        self.assertEqual(self.sent(), [
            {"text": "hi", "cmd": "send"}, {"cmd": "tips_dismiss", "id": "a", "accepted": True},
            {"cmd": "tips_off", "id": "a", "off": True}, {"cmd": "tips_list"}])


class MeetingDaemonSide(unittest.TestCase):
    def setUp(self):
        import meeting_capture as mc
        self.mc = mc
        self.dir = tempfile.mkdtemp(prefix="meet_")
        self.cfg = {"meeting_dir": self.dir}
        self.saved = {}
        self.events = []
        self.m = mc.Manager()
        self.m.configure(self.cfg)
        from tests.test_meeting_capture import FakeSource, FakeTranscriber
        self.m.make_sources = lambda cfg: ({"mic": FakeSource("mic", [])}, [])
        self.m.make_transcriber = lambda cfg: FakeTranscriber()

    def run_cmd(self, **o):
        self.mc.page_command(o, self.cfg, lambda k, v: self.saved.__setitem__(k, v), lambda ev, d: self.events.append((ev, d)), manager=self.m)
        return [d for ev, d in self.events if ev == "meeting_state"][-1]

    def test_state_has_options_and_no_transcript_text(self):
        st = self.run_cmd(op="state")
        self.assertFalse(st["recording"])
        self.assertEqual(st["settings"]["dir"], self.dir)
        self.assertFalse(st["settings"]["keep_audio"])
        self.assertIsNone(st["current"])

    def test_set_validates_and_saves(self):
        st = self.run_cmd(op="set", keep_audio=True, mic="alsa_input.usb", dir=self.dir)
        self.assertEqual(self.saved, {"meeting_keep_audio": True, "meeting_mic": "alsa_input.usb", "meeting_dir": self.dir})
        self.assertTrue(st["settings"]["keep_audio"])
        self.assertEqual(st["error"], "")
        self.saved.clear()
        st = self.run_cmd(op="set", dir="relative/dir")
        self.assertIn("full folder path", st["error"])
        self.assertEqual(self.saved, {})
        f = os.path.join(self.dir, "file.txt")
        open(f, "w").close()
        self.assertIn("file", self.run_cmd(op="set", dir=f)["error"])
        self.assertIn("usable", self.run_cmd(op="set", mic="a\nb")["error"])

    def test_start_mark_stop_cycle(self):
        st = self.run_cmd(op="start", kind="lecture", title="Physics")
        self.assertTrue(st["recording"])
        self.assertEqual(st["current"]["kind"], "lecture")
        st = self.run_cmd(op="mark", note="exam")
        self.assertEqual(st["current"]["bookmarks"], 1)
        st = self.run_cmd(op="stop")
        self.assertFalse(st["recording"])
        self.assertEqual(st["last"]["bookmarks"], 1)
        kinds = [e[0] for e in self.events]
        self.assertIn("card", kinds)
        self.assertIn("say", kinds)

    def test_unknown_op(self):
        self.assertIn("Unknown", self.run_cmd(op="explode")["error"])

    def test_daemon_routes_the_command(self):
        src = (ROOT / "nimbusd.py").read_text(encoding="utf-8")
        self.assertIn('cmd == "meeting_page"', src)
        self.assertIn("meeting_capture.page_command", src)
        self.assertIn('emit("fast_model"', src)


if __name__ == "__main__":
    unittest.main()
