import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402
import json
import logging
import tempfile
import unittest
from pathlib import Path

from voice.listening import aec as A
from voice.listening import config as K
from voice.listening import headset as H
from voice.listening import testing as T

ARCTIS = {"name": "alsa_output.usb-SteelSeries_Arctis_Nova_7-00.analog-stereo",
          "description": "Arctis Nova 7 Analog Stereo",
          "properties": {"device.bus": "usb", "device.form_factor": "headset"}}
HDMI = {"name": "alsa_output.pci-0000_01_00.1.hdmi-stereo", "description": "HDMI / DisplayPort",
        "properties": {"device.bus": "pci"}}
BT_SPK = {"name": "bluez_output.08_3A.1", "description": "JBL Flip", "properties": {
    "device.bus": "bluetooth", "device.form_factor": "speaker"}}
BT_BUDS = {"name": "bluez_output.AA_BB.1", "description": "Pixel Buds", "properties": {
    "device.bus": "bluetooth", "device.form_factor": "headphone"}}
MIC_ARCTIS = {"name": "alsa_input.usb-SteelSeries_Arctis_Nova_7-00.mono-fallback",
              "description": "Arctis Nova 7 Mono", "properties": {"device.bus": "usb", "device.form_factor": "headset"}}
MIC_WEBCAM = {"name": "alsa_input.usb-Logitech_Webcam.analog-stereo", "description": "Webcam",
              "properties": {"device.bus": "usb", "device.form_factor": "webcam"}}
MONITOR = {"name": ARCTIS["name"] + ".monitor", "description": "Monitor of Arctis", "properties": {
    "device.class": "monitor"}}


def fake_pactl(sink, source, sinks=(ARCTIS, HDMI, BT_SPK, BT_BUDS), sources=(MIC_ARCTIS, MIC_WEBCAM, MONITOR)):
    state = {"sink": sink, "source": source}

    def run(argv):
        a = list(argv)
        if a[:2] == ["pactl", "get-default-sink"]:
            return state["sink"]["name"] + "\n" if state["sink"] else ""
        if a[:2] == ["pactl", "get-default-source"]:
            return state["source"]["name"] + "\n" if state["source"] else ""
        if a[-1] == "sinks":
            return json.dumps(list(sinks))
        if a[-1] == "sources":
            return json.dumps(list(sources))
        return ""
    run.state = state
    return run


class Props(unittest.TestCase):
    def test_arctis_form_factor(self):
        self.assertTrue(H.is_headset_props("alsa_output.usb-x", "Arctis Nova 7", "usb", "headset"))

    def test_name_alone(self):
        self.assertTrue(H.is_headset_props("x", "SteelSeries Arctis Nova 7 Game"))
        self.assertTrue(H.is_headset_props("x", "Logitech USB Headset"))

    def test_usb_or_bluetooth_alone_is_not_enough(self):
        self.assertFalse(H.is_headset_props("alsa_output.usb-x", "USB Audio", "usb", ""))
        self.assertFalse(H.is_headset_props("bluez_output.1", "JBL Flip", "bluetooth", "speaker"))

    def test_server_class_wins_over_name(self):
        self.assertFalse(H.is_headset_props("x", "Soundbuds Speaker", "", "speaker"))

    def test_icon(self):
        self.assertTrue(H.is_headset_props("x", "Foo", "", "", "audio-headset-bluetooth"))


class Probe(unittest.TestCase):
    def test_linux_headset_output(self):
        info = H.probe_linux(fake_pactl(ARCTIS, MIC_WEBCAM))
        self.assertTrue(info.headset)
        self.assertIn("Arctis", info.reason)

    def test_linux_speakers(self):
        self.assertFalse(H.probe_linux(fake_pactl(HDMI, MIC_ARCTIS)).headset)   # output decides
        self.assertFalse(H.probe_linux(fake_pactl(BT_SPK, MIC_WEBCAM)).headset)

    def test_linux_bluetooth_headphones(self):
        self.assertTrue(H.probe_linux(fake_pactl(BT_BUDS, None)).headset)

    def test_linux_only_headset_mic(self):
        self.assertTrue(H.probe_linux(fake_pactl(None, MIC_ARCTIS)).headset)

    def test_no_pactl(self):
        self.assertFalse(H.probe_linux(lambda argv: None).headset)

    def test_windows_form_factor(self):
        info = H.probe_windows(lambda: (("Speakers (Realtek)", 1), ("Microphone (Realtek)", 1)))
        self.assertFalse(info.headset)
        info = H.probe_windows(lambda: (("Headset Earphone (USB)", 5), ("Mic", -1)))
        self.assertTrue(info.headset)
        info = H.probe_windows(lambda: (("Speakers (Arctis Nova 7)", -1), ("Mic", -1)))
        self.assertTrue(info.headset)           # no form factor: the name decides

    def test_env_force(self):
        import os
        os.environ["NIMBUS_HEADSET"] = "1"
        try:
            self.assertTrue(H.probe("linux", lambda a: None).headset)
        finally:
            del os.environ["NIMBUS_HEADSET"]


class Apply(unittest.TestCase):
    def info(self, on):
        return H.HeadsetInfo(on, H.DeviceInfo("sink"), H.DeviceInfo("src"), "output X")

    def test_apply_and_revert(self):
        cfg = K.Config()
        cfg.wake.media_bonus = 0.12
        ah = H.AutoHeadset(cfg)
        self.assertTrue(ah.update(self.info(True)))
        self.assertEqual((cfg.aec.mode, cfg.wake.media_bonus, cfg.addressee.media_bonus), ("off", 0.0, 0.0))
        self.assertFalse(ah.update(self.info(True)))          # nothing new
        self.assertTrue(ah.update(self.info(False)))
        self.assertEqual((cfg.aec.mode, cfg.wake.media_bonus), ("auto", 0.12))

    def test_logged_once_per_decision(self):
        ah = H.AutoHeadset(K.Config())
        with self.assertLogs("nimbus.listening.headset", level="INFO") as cm:
            for _ in range(5):
                ah.update(self.info(True))
            ah.update(self.info(False))
        self.assertEqual(len(cm.output), 2)

    def test_user_profile_or_aec_wins(self):
        with tempfile.TemporaryDirectory() as d:
            for text in ('profile = "tv"\n', '[aec]\nmode = "soft"\n', '[aec]\nmode = "auto"\n'):
                p = Path(d) / "listening.toml"
                p.write_text(text)
                cfg = K.load(p, env={})
                before = cfg.aec.mode
                ah = H.AutoHeadset(cfg)
                ah.update(self.info(True))
                self.assertEqual(cfg.aec.mode, before, text)
                self.assertFalse(ah.active)

    def test_no_file_means_auto(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = K.load(Path(d) / "none.toml", env={})
            self.assertEqual(cfg._explicit, frozenset())
            ah = H.AutoHeadset(cfg)
            ah.update(self.info(True))
            self.assertEqual(cfg.aec.mode, "off")

    def test_explicit_media_bonus_kept(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "listening.toml"
            p.write_text("[wake]\nmedia_bonus = 0.2\n")
            cfg = K.load(p, env={})
            H.AutoHeadset(cfg).update(self.info(True))
            self.assertEqual((cfg.aec.mode, cfg.wake.media_bonus), ("off", 0.2))


class StageFollowsDevice(unittest.TestCase):
    def test_default_device_change_switches_aec(self):
        run = fake_pactl(ARCTIS, MIC_ARCTIS)
        cfg = K.Config()
        cfg.test.sync = True
        ctx = T.make_ctx(cfg)
        st = A.AecStage(ctx, runner=run, auto_monitor=False, backend=A.FakeAec())
        st.start(ctx)
        try:
            self.assertEqual(st.mode, "off")
            self.assertEqual(cfg.aec.mode, "off")
            run.state["sink"] = HDMI                                 # user switches the output to speakers
            ctx.bus.publish("device.changed", {"kind": "sink"})
            ctx.bus.drain()
            self.assertEqual(cfg.aec.mode, "auto")
            self.assertNotEqual(st.mode, "off")
            run.state["sink"] = BT_BUDS
            ctx.bus.publish("device.changed", {"kind": "sink"})
            ctx.bus.drain()
            self.assertEqual(st.mode, "off")
        finally:
            st.stop()


if __name__ == "__main__":
    unittest.main()
