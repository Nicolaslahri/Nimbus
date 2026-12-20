import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "voice"))
import micsetup  # noqa: E402
from tests.winpaths import assert_mode, posix# noqa: E402

PACTL = json.dumps([
    {"name": "alsa_input.usb-Blue_Yeti-00.analog-stereo", "description": "Yeti Stereo Microphone", "properties": {}},
    {"name": "alsa_output.pci-0000_00_1f.3.analog-stereo.monitor", "description": "Monitor of Speakers", "monitor_of_sink": 5},
    {"name": "alsa_input.pci-0000_00_1f.3.analog-stereo", "description": "Built-in Audio", "properties": {}},
])
PWDUMP = json.dumps([
    {"type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": "out"}}},
    {"type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Source", "node.name": "mic1", "node.description": "Headset"}}},
])


class Devices(unittest.TestCase):
    def test_pactl_skips_monitors_and_marks_default(self):
        d = micsetup.parse_pactl_sources(PACTL, "alsa_input.pci-0000_00_1f.3.analog-stereo")
        self.assertEqual([x["name"] for x in d], ["Yeti Stereo Microphone", "Built-in Audio"])
        self.assertEqual([x["default"] for x in d], [False, True])

    def test_pw_dump_sources_only(self):
        d = micsetup.parse_pw_dump(PWDUMP, "mic1")
        self.assertEqual(d, [{"id": "mic1", "name": "Headset", "default": True}])

    def test_bad_json_is_empty(self):
        self.assertEqual(micsetup.parse_pactl_sources("nope"), [])
        self.assertEqual(micsetup.parse_pw_dump("{"), [])

    def test_windows_prefers_mme_ids_are_names_and_drops_outputs(self):
        apis = [{"name": "MME"}, {"name": "Windows WASAPI"}]
        devs = [
            {"name": "Microphone (Realtek Audio)", "max_input_channels": 2, "hostapi": 0},
            {"name": "Speakers (Realtek Audio)", "max_input_channels": 0, "hostapi": 0},
            {"name": "Microphone (Realtek Audio)", "max_input_channels": 2, "hostapi": 1},
            {"name": "Headset Mic", "max_input_channels": 1, "hostapi": 1},
        ]
        d = micsetup.parse_sd_devices(devs, apis, default_in=2)
        self.assertEqual([x["id"] for x in d], ["Microphone (Realtek Audio)", "Headset Mic"])  # not indices: they shift
        self.assertTrue(d[0]["default"] and not d[1]["default"])

    def test_windows_name_resolves_to_a_fresh_index(self):
        apis = [{"name": "Windows WASAPI"}, {"name": "MME"}]
        before = [{"name": "Microphone (Realtek Audio)", "max_input_channels": 2, "hostapi": 1}]
        after = [{"name": "Headset Mic", "max_input_channels": 1, "hostapi": 0},
                 {"name": "Microphone (Realtek Audio)", "max_input_channels": 2, "hostapi": 0},
                 {"name": "Microphone (Realtek Audio)", "max_input_channels": 2, "hostapi": 1}]
        self.assertEqual(micsetup.sd_index("Microphone (Realtek Audio)", before, apis), 0)
        self.assertEqual(micsetup.sd_index("Microphone (Realtek Audio)", after, apis), 2)  # MME copy, not the WASAPI one
        self.assertIsNone(micsetup.sd_index("Gone Mic", after, apis))

    def test_list_devices_never_raises(self):
        with mock.patch.object(micsetup, "WIN", True), mock.patch.object(micsetup, "list_windows", side_effect=RuntimeError):
            self.assertEqual(micsetup.list_devices(), [])
        with mock.patch.object(micsetup, "WIN", False), mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(micsetup.list_devices(), [])

    def test_windows_without_sounddevice(self):
        with mock.patch.dict(sys.modules, {"sounddevice": None}):
            self.assertEqual(micsetup.list_windows(), [])

    def test_parec_device_flag(self):
        self.assertIn("--device=abc", micsetup.parec_cmd("abc", 50))
        self.assertFalse(any(a.startswith("--device") for a in micsetup.parec_cmd("", 50)))


class Config(unittest.TestCase):
    def test_roundtrip_private_and_clamped(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "sub", "mic.json")
            micsetup.save({"device": "x", "gain": 99, "floor": 0.01}, p)
            self.assertEqual(micsetup.load(p), {"device": "x", "gain": 8.0, "floor": 0.01})
            if os.name != "nt":
                assert_mode(self, p, 0o600)
            micsetup.update(p, gain=2)
            self.assertEqual(micsetup.load(p)["device"], "x")

    def test_corrupt_file_gives_defaults(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "mic.json")
            Path(p).write_text("{broken", encoding="utf-8")
            self.assertEqual(micsetup.load(p), micsetup.DEFAULTS)
            Path(p).write_text(json.dumps({"gain": "loud"}), encoding="utf-8")
            self.assertEqual(micsetup.load(p), micsetup.DEFAULTS)

    def test_env_overrides_saved_device(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "mic.json")
            micsetup.save({"device": "saved"}, p)
            with mock.patch.dict(os.environ, {"NIMBUS_MIC": "env"}):
                self.assertEqual(micsetup.configured_device(p), "env")
            with mock.patch.dict(os.environ, {"NIMBUS_MIC": ""}):
                self.assertEqual(micsetup.configured_device(p), "saved")

    def test_config_dir_per_os(self):
        with mock.patch.object(micsetup, "WIN", True), mock.patch.dict(os.environ, {"APPDATA": "C:\\Users\\a\\AppData\\Roaming"}):
            self.assertTrue(micsetup.config_dir().endswith("nimbus"))
        with mock.patch.object(micsetup, "WIN", False), mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/x"}):
            self.assertEqual(posix(micsetup.config_dir()), "/x/nimbus")


class Levels(unittest.TestCase):
    def test_floor_quality(self):
        self.assertEqual(micsetup.floor_report([0.0005] * 40)["quality"], "quiet")
        self.assertEqual(micsetup.floor_report([0.01] * 40)["quality"], "noisy")
        self.assertEqual(micsetup.floor_report([])["floor"], 0.0)

    def test_floor_ignores_a_cough(self):
        frames = [0.001] * 38 + [0.3, 0.3]
        self.assertAlmostEqual(micsetup.floor_report(frames)["floor"], 0.001, places=4)

    def test_quiet_voice_gets_boost(self):
        sp = micsetup.speech_report([0.001] * 20 + [0.02] * 20, 0.001)
        gain, advice = micsetup.suggest_gain(sp, 0.001)
        self.assertAlmostEqual(gain, 4.0, places=1)
        self.assertIn("boost", advice)

    def test_hot_voice_gets_cut(self):
        sp = micsetup.speech_report([0.3] * 20, 0.001)
        gain, advice = micsetup.suggest_gain(sp, 0.001)
        self.assertLess(gain, 0.5 + 1e-9)
        self.assertEqual(gain, 0.5)

    def test_no_clipping_boost(self):
        sp = {"level": 0.02, "peak": 0.5, "heard": True}
        gain, _ = micsetup.suggest_gain(sp, 0.0)
        self.assertLessEqual(0.5 * gain, 0.95 + 1e-9)

    def test_silence_is_not_a_suggestion(self):
        sp = micsetup.speech_report([0.0005] * 30, 0.0005)
        self.assertFalse(sp["heard"])
        self.assertEqual(micsetup.suggest_gain(sp, 0.0005)[0], 1.0)

    def test_noisy_room_warns(self):
        sp = micsetup.speech_report([0.05] * 20, 0.01)
        self.assertIn("loud", micsetup.suggest_gain(sp, 0.01)[1])

    def test_apply_gain_clips(self):
        import numpy as np
        pcm = np.array([1000, -1000, 30000, -30000], np.int16).tobytes()
        out = np.frombuffer(micsetup.apply_gain(pcm, 2.0), np.int16)
        self.assertEqual(list(out), [2000, -2000, 32767, -32768])
        self.assertEqual(micsetup.apply_gain(pcm, 1.0), pcm)

    def test_frame_levels_and_gainproc(self):
        import numpy as np
        pcm = (np.ones(1600, np.int16) * 1000).tobytes()
        self.assertEqual(len(micsetup.frame_levels(pcm)), 2)

        class P:
            class stdout:
                @staticmethod
                def read(n=-1):
                    return pcm
            terminated = False

            def terminate(self):
                self.terminated = True

            def wait(self, *a):
                return 0
        g = micsetup.GainProc(P(), 2.0)
        self.assertEqual(int(np.frombuffer(g.stdout.read(10), np.int16)[0]), 2000)
        g.terminate()
        self.assertTrue(g.proc.terminated)


QML = """
import QtQuick
import QtQuick.Layouts
Item {
  id: root; width: 640; height: 480
  property bool expanded: true; property bool showMic: true; property bool busy: false; property bool askConsent: false
  property var confirm: null; property bool showSettings: false
  readonly property string sans: "Sans"; readonly property color cyan: "#83e4fa"; readonly property color ink: "#f5f5ff"
  readonly property color dim: "#b0b4ce"; readonly property color danger: "#ff899c"; readonly property color hairline: "#24ffffff"
  signal micMessage(var m)
  property var sent: []
  function micSend(s) { sent.push(s) }
  ColumnLayout { width: 600; MicCard { ui: root } }
  Component.onCompleted: micMessage({kind: "devices", devices: [{id: "a", name: "Mic", default: true}], selected: "a", gain: 1, floor: 0})
}
"""


class CardRenders(unittest.TestCase):
    def test_mic_card_loads_offscreen(self):
        try:
            os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QGuiApplication
            from PySide6.QtQuick import QQuickView
        except ImportError:
            self.skipTest("PySide6 not installed")
        app = QGuiApplication.instance() or QGuiApplication([])
        shell = Path(__file__).resolve().parent.parent / "shell"
        with tempfile.TemporaryDirectory() as t:
            for f in shell.glob("*.qml"):
                if f.name != "shell.qml":
                    (Path(t) / f.name).write_text(f.read_text(encoding="utf-8"))
            (Path(t) / "t.qml").write_text(QML, encoding="utf-8")
            v = QQuickView()
            v.setSource(QUrl.fromLocalFile(str(Path(t) / "t.qml")))
            self.assertEqual([e.toString() for e in v.errors()], [])
            self.assertIsNotNone(v.rootObject())
        del app

    def test_mic_card_without_ui_does_not_throw(self):
        """Visibility flips before `ui` is bound: no 'Cannot call method micSend of undefined' (startup log 12-21)."""
        try:
            os.environ["QT_QPA_PLATFORM"] = "offscreen"
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QGuiApplication
            from PySide6.QtQuick import QQuickView
        except ImportError:
            self.skipTest("PySide6 not installed")
        app = QGuiApplication.instance() or QGuiApplication([])
        shell = Path(__file__).resolve().parent.parent / "shell"
        src = "import QtQuick\nItem { width: 100; height: 100; MicCard { id: c; visible: false }\n" \
              "  Component.onCompleted: { c.visible = true; c.visible = false } }\n"
        msgs = []
        from PySide6.QtCore import qInstallMessageHandler
        old = qInstallMessageHandler(lambda mode, ctx, m: msgs.append(m))
        try:
            with tempfile.TemporaryDirectory() as t:
                for f in shell.glob("*.qml"):
                    if f.name != "shell.qml":
                        (Path(t) / f.name).write_text(f.read_text(encoding="utf-8"))
                (Path(t) / "t.qml").write_text(src, encoding="utf-8")
                v = QQuickView()
                v.setSource(QUrl.fromLocalFile(str(Path(t) / "t.qml")))
                v.rootObject()
        finally:
            qInstallMessageHandler(old)
        self.assertEqual([m for m in msgs if "micSend" in m], [])
        del app

    def test_mic_card_guards_every_micsend(self):
        text = (Path(__file__).resolve().parent.parent / "shell" / "MicCard.qml").read_text(encoding="utf-8")
        calls = [l for l in text.splitlines() if "ui.micSend(" in l and not l.strip().startswith("//")]
        self.assertEqual(len(calls), 1, calls)   # only the guarded send() helper touches it
        self.assertIn("card.ui && card.ui.micSend", calls[0])


if __name__ == "__main__":
    unittest.main()
