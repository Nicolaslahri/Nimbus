"""Settings > Audio wiring (shell/settings_wiring/audio.js): inputs bind to the host's live map, every signal becomes a
daemon command, and the daemon's mic/audio pieces answer. Offscreen Qt only.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_settings_wiring_audio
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

SCENE = """
import QtQuick
import "%(shell_ui)s"
import "%(shell)s/settings_wiring/audio.js" as WAudio
Item {
    id: top
    width: 900; height: 1400
    property string sentJson: "[]"
    property string liveJson: "{}"
    property string readout: JSON.stringify({
        loading: page.loading, inputs: page.inputs, outputs: page.outputs, followSystem: page.followSystem, inputId: page.inputId,
        level: page.level, diagnosis: page.diagnosis, scanning: page.scanning, error: page.error, testResult: page.testResult })
    function fire(name, args) { page[name].apply(page, args) }
    function call(name) { page[name]() }
    QtObject {
        id: ui
        property var obLive: JSON.parse(top.liveJson)
        function toClient(m) { top.sentJson = JSON.stringify(JSON.parse(top.sentJson).concat([m])) }
    }
    AudioPage { id: page; anchors.fill: parent }
    Component.onCompleted: WAudio.attach(ui, page, Qt)
}
"""

LIVE = {
    "mic_devices": {"devices": [{"id": "mic1", "name": "USB Mic", "default": False}, {"id": "mic2", "name": "Built-in", "default": True}],
                    "selected": "mic2", "pinned": "", "permission": "granted", "os": "linux"},
    "mic_level": {"level": 0.4, "peak": 0.5},
    "audio_outputs": {"outputs": [{"id": "s1", "name": "Speakers", "default": True, "bt": False, "volume": 0.6},
                                  {"id": "s2", "name": "Buds", "default": False, "bt": True, "volume": 0.3}], "error": ""},
}


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class AudioWiring(unittest.TestCase):
    def setUp(self):
        self.s = Scene(SCENE)
        self.top = self.s.root

    def sent(self):
        return json.loads(self.top.property("sentJson"))

    def clear(self):
        self.top.setProperty("sentJson", "[]")

    def r(self):
        return json.loads(self.top.property("readout"))

    def live(self, **kw):
        cur = dict(LIVE)
        cur.update(kw)
        self.top.setProperty("liveJson", json.dumps(cur))
        pump(0.1)

    def fire(self, name, *args):
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt as QtC
        QMetaObject.invokeMethod(self.top, "fire", QtC.DirectConnection, Q_ARG("QVariant", name), Q_ARG("QVariant", list(args)))

    def call(self, name):
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt as QtC
        QMetaObject.invokeMethod(self.top, "call", QtC.DirectConnection, Q_ARG("QVariant", name))

    def test_attach_asks_for_devices_and_outputs(self):
        sent = self.sent()
        self.assertIn({"cmd": "mic_list"}, sent)
        self.assertIn({"cmd": "audio", "op": "list"}, sent)
        self.assertTrue(self.r()["loading"])

    def test_inputs_bind_to_the_live_map(self):
        self.live()
        r = self.r()
        self.assertFalse(r["loading"])
        self.assertEqual(len(r["inputs"]), 2)
        self.assertEqual(len(r["outputs"]), 2)
        self.assertTrue(r["followSystem"])
        self.assertAlmostEqual(r["level"], 0.4, places=3)
        self.live(mic_devices=dict(LIVE["mic_devices"], pinned="mic1"))
        r = self.r()
        self.assertFalse(r["followSystem"])
        self.assertEqual(r["inputId"], "mic1")

    def test_diagnosis_from_the_daemon_failure_code(self):
        self.live(mic_devices=dict(LIVE["mic_devices"], devices=[], code="mic_none", detail="No microphone input device was found."))
        d = self.r()["diagnosis"]
        self.assertEqual(d["title"], "No microphone found")
        self.assertTrue(d["steps"])

    def test_signals_become_commands(self):
        self.live()
        self.clear()
        self.fire("setInput", "mic1")
        self.fire("setInput", "system")
        self.fire("setOutput", "s2")
        self.fire("rescan")
        sent = self.sent()
        self.assertIn({"cmd": "mic_select", "id": "mic1"}, sent)
        self.assertIn({"cmd": "mic_select", "id": ""}, sent)
        self.assertIn({"cmd": "audio", "op": "default", "id": "s2"}, sent)
        self.assertIn({"cmd": "mic_list", "probe": True}, sent)
        self.assertTrue(self.r()["scanning"])
        self.live(mic_devices=dict(LIVE["mic_devices"], selected="mic1"), audio_outputs=dict(LIVE["audio_outputs"], outputs=[]))   # fresh payloads: the spinner stops
        self.assertFalse(self.r()["scanning"])

    def test_host_echo_does_not_send_a_volume(self):
        self.live()
        self.clear()
        self.live(audio_outputs=dict(LIVE["audio_outputs"], outputs=[dict(LIVE["audio_outputs"]["outputs"][0], volume=0.9)]))
        pump(0.4)
        self.assertEqual([m for m in self.sent() if m.get("op") == "volume"], [])

    def test_volume_sends_the_last_value_once(self):
        self.live()
        self.clear()
        for v in (0.2, 0.5, 0.8):
            self.fire("setVolume", "s1", v)
        pump(0.5)
        vols = [m for m in self.sent() if m.get("op") == "volume"]
        self.assertEqual(len(vols), 1)
        self.assertEqual(vols[0]["id"], "s1")
        self.assertAlmostEqual(vols[0]["volume"], 0.8, places=3)

    def test_mic_test_hears_the_level_and_reports(self):
        self.live()
        self.clear()
        self.call("startTest")
        self.assertIn({"cmd": "mic_meter", "on": True}, self.sent())
        self.live(mic_level={"level": 0.7, "peak": 0.8})
        pump(3.4)
        r = self.r()["testResult"]
        self.assertTrue(r["heard"], r)

    def test_mic_test_quiet_room_reports_nothing_heard(self):
        self.live(mic_level={"level": 0.01, "peak": 0.02})
        self.call("startTest")
        pump(3.4)
        self.assertFalse(self.r()["testResult"]["heard"])

    def test_error_shows_and_dismiss_clears_it(self):
        self.live(audio_outputs={"outputs": [], "error": "Couldn't change the audio output: x"})
        self.assertEqual(self.r()["error"], "Couldn't change the audio output: x")
        self.call("dismissError")
        pump(0.1)
        self.assertEqual(self.r()["error"], "")


class DaemonSide(unittest.TestCase):
    def test_audio_settings_command(self):
        import audio_devices as ad

        class Fake:
            per_app = False
            def __init__(self): self.vol = {"a": 50, "b": 20}; self.default = "a"
            def outputs(self):
                return [{"id": k, "name": k.upper(), "default": k == self.default, "volume": v, "muted": False, "kind": "bluetooth" if k == "b" else "speaker"} for k, v in self.vol.items()]
            def set_default(self, i): self.default = i
            def set_volume(self, i, pct): self.vol[i] = pct
        old, ad._BACKEND = ad._BACKEND, Fake()
        try:
            got = []
            ad.settings_command({"op": "volume", "id": "b", "volume": 0.75}, lambda ev, d: got.append((ev, d)))
            ad.settings_command({"op": "default", "id": "b"}, lambda ev, d: got.append((ev, d)))
            ev, d = got[-1]
            self.assertEqual(ev, "audio_outputs")
            self.assertEqual(d["error"], "")
            b = [o for o in d["outputs"] if o["id"] == "b"][0]
            self.assertEqual((b["volume"], b["default"], b["bt"]), (0.75, True, True))
        finally:
            ad._BACKEND = old

    def test_mic_devices_carries_pinned(self):
        from nimbus_onboarding import cmd_mic
        cmd_mic._SYNC = True
        out = []
        class D:
            def emit(self, ev, d): out.append((ev, d))
        old = cmd_mic.list_devices, os.environ.get("NIMBUS_MIC")
        cmd_mic.list_devices = lambda: [{"id": "m", "name": "M", "default": True}]
        os.environ["NIMBUS_MIC"] = "m"
        try:
            cmd_mic.mic_list(D(), {})
        finally:
            cmd_mic.list_devices = old[0]
            if old[1] is None: os.environ.pop("NIMBUS_MIC", None)
            else: os.environ["NIMBUS_MIC"] = old[1]
        self.assertEqual([d for e, d in out if e == "mic_devices"][0]["pinned"], "m")


if __name__ == "__main__":
    unittest.main()
