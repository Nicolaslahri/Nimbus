import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

import audio_devices as ad
import quick
from tests.winpaths import assert_mode  # noqa: E402


def sink(name, desc, vol=50, mute=False, bus="", form="", api="alsa"):
    return {"index": 1, "name": name, "description": desc, "mute": mute,
            "volume": {"front-left": {"value_percent": f"{vol}%"}, "front-right": {"value_percent": f"{vol}%"}},
            "properties": {"device.bus": bus, "device.form_factor": form, "device.api": api}}


SINKS = [sink("alsa_output.pci.analog-stereo", "Built-in Audio Analog Stereo", 70, form="speaker"),
         sink("alsa_output.usb-Arctis.analog-stereo", "Arctis Nova 7 Analog Stereo", 52, bus="usb", form="headset"),
         sink("bluez_output.AA_BB.1", "WH-1000XM5", 80, api="bluez5", form="headphone"),
         sink("alsa_output.hdmi-stereo", "HDMI / DisplayPort 1", 100)]
INPUTS = [{"index": 11, "sink": 0, "properties": {"application.name": "spotify", "application.process.binary": "spotify",
                                                  "media.name": "Song"}},
          {"index": 12, "sink": 0, "properties": {"application.name": "Firefox", "application.process.binary": "firefox"}}]
WPCTL = """PipeWire 'pipewire-0'
Audio
 ├─ Devices:
 │      47. Built-in Audio                      [alsa]
 │
 ├─ Sinks:
 │  *   52. Built-in Audio Analog Stereo        [vol: 0.40]
 │      60. WH-1000XM5                          [vol: 0.80 MUTED]
 │
 ├─ Sources:
 │  *   53. Built-in Audio Analog Stereo        [vol: 1.00]
 └─ Streams:
"""
BT_INFO = {"AA:BB:CC:DD:EE:01": "Name: WH-1000XM5\n\tIcon: audio-headphones\n\tConnected: yes\n",
           "AA:BB:CC:DD:EE:02": "Name: JBL Flip\n\tIcon: audio-speakers\n\tConnected: no\n",
           "AA:BB:CC:DD:EE:03": "Name: MX Master\n\tIcon: input-mouse\n\tConnected: no\n"}


class Fake:
    """A scripted `run`: records every command, answers from a table of prefixes."""

    def __init__(self, answers=None):
        self.calls, self.answers = [], answers or {}

    def __call__(self, cmd, timeout=8):
        self.calls.append(cmd)
        for prefix, out in self.answers.items():
            if " ".join(cmd).startswith(prefix):
                if isinstance(out, Exception):
                    raise out
                return out
        return ""


def pactl_fake():
    return Fake({"pactl -f json list sinks": json.dumps(SINKS), "pactl get-default-sink": "alsa_output.usb-Arctis.analog-stereo\n",
                 "pactl -f json list sink-inputs": json.dumps(INPUTS),
                 "bluetoothctl devices": "\n".join(f"Device {m} {i.split(chr(10))[0][6:]}" for m, i in BT_INFO.items()),
                 **{f"bluetoothctl info {m}": i for m, i in BT_INFO.items()},
                 "bluetoothctl connect": "Connection successful\n"})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(ad, "CONFIG_DIR", self.tmp.name)
        p.start()
        self.addCleanup(p.stop)
        self.fake = pactl_fake()
        p = mock.patch.object(ad, "run", self.fake)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(ad, "_BACKEND", ad.PactlBackend())
        p.start()
        self.addCleanup(p.stop)


class Linux(Base):
    def test_list(self):
        outs = ad.list_outputs()
        self.assertEqual([d["name"] for d in outs][:2], ["Built-in Audio Analog Stereo", "Arctis Nova 7 Analog Stereo"])
        self.assertEqual([d["kind"] for d in outs], ["speaker", "headphones", "bluetooth", "hdmi"])
        self.assertEqual([d["default"] for d in outs], [False, True, False, False])
        self.assertEqual(outs[1]["volume"], 52)

    def test_wpctl_parse(self):
        s = ad.parse_wpctl_sinks(WPCTL)
        self.assertEqual([(d["id"], d["default"], d["volume"], d["muted"]) for d in s],
                         [("52", True, 40, False), ("60", False, 80, True)])

    def test_wpctl_backend(self):
        self.fake.answers["wpctl status"] = WPCTL
        with mock.patch.object(ad, "_BACKEND", ad.WpctlBackend()):
            self.assertEqual(ad.switch_default("xm5"), "Audio → WH-1000XM5")
            self.assertIn(["wpctl", "set-default", "60"], self.fake.calls)
            ad.set_device_volume("built-in", 25)
            self.assertIn(["wpctl", "set-volume", "52", "0.25"], self.fake.calls)
            with self.assertRaises(ad.AudioError):
                ad.route_app("spotify", "xm5")

    def test_switch_default_by_word(self):
        self.assertEqual(ad.switch_default("headphones"), "Audio → Arctis Nova 7 Analog Stereo")  # in use wins the tie
        self.assertEqual(ad.switch_default("speakers"), "Audio → Built-in Audio Analog Stereo")
        self.assertIn(["pactl", "set-default-sink", "alsa_output.pci.analog-stereo"], self.fake.calls)
        self.assertEqual(ad.switch_default("the tv"), "Audio → HDMI / DisplayPort 1")

    def test_ambiguous_asks(self):
        self.fake.answers["pactl get-default-sink"] = "alsa_output.hdmi-stereo\n"
        self.assertEqual(ad.switch_default("my headphones"), "Audio → WH-1000XM5")  # the one Bluetooth headset wins
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "audio.json")))  # guesses are never saved
        two = SINKS + [sink("bluez_output.CC.1", "Galaxy Buds", 40, api="bluez5", form="headset")]
        self.fake.answers["pactl -f json list sinks"] = json.dumps(two)
        with self.assertRaises(ad.AudioError) as c:
            ad.switch_default("my headphones")
        self.assertIn("Galaxy Buds", str(c.exception))
        self.assertIn("WH-1000XM5", str(c.exception))
        self.assertEqual(ad.switch_default("buds"), "Audio → Galaxy Buds")

    def test_unknown_device(self):
        with self.assertRaises(ad.AudioError) as c:
            ad.switch_default("flux capacitor")
        self.assertIn("have:", str(c.exception))

    def test_learned_alias(self):
        self.fake.answers["pactl get-default-sink"] = "alsa_output.hdmi-stereo\n"
        ad.remember_alias("headphones", "WH-1000XM5")
        self.assertEqual(ad.switch_default("headphones"), "Audio → WH-1000XM5")
        path = os.path.join(self.tmp.name, "audio.json")
        with open(path) as f:
            self.assertEqual(json.load(f)["aliases"]["headphones"], "WH-1000XM5")
        if os.name == "posix":
            assert_mode(self, path, 0o600)

    def test_route_app(self):
        self.assertEqual(ad.route_app("Spotify", "my headphones"), "spotify → Arctis Nova 7 Analog Stereo")
        self.assertIn(["pactl", "move-sink-input", "11", "alsa_output.usb-Arctis.analog-stereo"], self.fake.calls)
        self.assertNotIn(["pactl", "move-sink-input", "12", "alsa_output.usb-Arctis.analog-stereo"], self.fake.calls)
        with self.assertRaises(ad.AudioError) as c:
            ad.route_app("vlc", "headphones")
        self.assertIn("isn't playing", str(c.exception))

    def test_device_volume(self):
        self.assertEqual(ad.set_device_volume("tv", 140), "HDMI / DisplayPort 1 volume 100%")
        self.assertIn(["pactl", "set-sink-volume", "alsa_output.hdmi-stereo", "100%"], self.fake.calls)
        self.assertEqual(ad.nudge_device_volume("speakers", -10), "Built-in Audio Analog Stereo volume 60%")
        self.assertEqual(ad.nudge_device_volume("speakers", 50), "Built-in Audio Analog Stereo volume 100%")
        ad.mute_device("tv", True)
        self.assertIn(["pactl", "set-sink-mute", "alsa_output.hdmi-stereo", "1"], self.fake.calls)

    def test_bluetooth(self):
        self.assertEqual(ad.bluetooth_device("jbl", True), "Connected JBL Flip")
        self.assertIn(["bluetoothctl", "connect", "AA:BB:CC:DD:EE:02"], self.fake.calls)
        self.assertEqual(ad.bluetooth_device("my headphones", True), "WH-1000XM5 is already connected")
        self.assertEqual(ad.bluetooth_device("headphones", False), "Disconnected WH-1000XM5")
        self.assertEqual(ad.bluetooth_device("mouse", True), "Connected MX Master")  # via the alias list
        with self.assertRaises(ad.AudioError):
            ad.bluetooth_device("toaster", True)

    def test_bluetooth_failure_is_reported(self):
        self.fake.answers["bluetoothctl connect"] = "Failed to connect: org.bluez.Error.Failed\n"
        with self.assertRaises(ad.AudioError) as c:
            ad.bluetooth_device("jbl", True)
        self.assertIn("did not connect", str(c.exception))

    def test_card(self):
        r = ad.card()
        self.assertEqual(r["say"], "Playing on Arctis Nova 7 Analog Stereo, 3 others")
        c = r["card"]
        self.assertEqual(c["type"], "audio")
        self.assertEqual(len(c["outputs"]), 4)
        self.assertEqual([b["connected"] for b in c["bluetooth"]], [True, False, False])
        self.assertTrue(c["per_app"])
        json.dumps(c)

    def test_card_actions(self):
        seen = []
        emit = lambda ev, data: seen.append((ev, data))  # noqa: E731
        ad.card_action("audio_default", {"id": "alsa_output.hdmi-stereo"}, emit)
        self.assertIn(["pactl", "set-default-sink", "alsa_output.hdmi-stereo"], self.fake.calls)
        self.assertEqual(seen[-1][0], "card")
        self.assertTrue(seen[-1][1]["quiet"])
        ad.card_action("audio_volume", {"id": "alsa_output.hdmi-stereo", "delta": -10}, emit)
        self.assertIn(["pactl", "set-sink-volume", "alsa_output.hdmi-stereo", "90%"], self.fake.calls)
        ad.card_action("audio_bt", {"id": "AA:BB:CC:DD:EE:02"}, emit)
        self.assertIn(["bluetoothctl", "connect", "AA:BB:CC:DD:EE:02"], self.fake.calls)
        ad.card_action("audio_bt", {"id": "AA:BB:CC:DD:EE:01"}, emit)
        self.assertIn(["bluetoothctl", "disconnect", "AA:BB:CC:DD:EE:01"], self.fake.calls)
        n = len(seen)
        ad.card_action("audio_default", {}, emit)  # a bad button press says why instead of raising
        self.assertEqual(seen[n][0], "say")

    def test_tool_missing(self):
        self.fake.answers["pactl -f json list sinks"] = ad.AudioError("pactl is not installed")
        with self.assertRaises(ad.AudioError):
            ad.list_outputs()


class Windows(Base):
    def setUp(self):
        super().setUp()
        self.b = ad.WindowsBackend()
        self.b._pycaw_devices = lambda: [ad._device("{0.0.0.00000000}.{a}", "Speakers (Realtek)", default=True, volume=30),
                                         ad._device("{0.0.0.00000000}.{b}", "Headphones (WH-1000XM5)", volume=60,
                                                    kind="headphones")]
        self.defaults, self.vols, self.opened = [], [], []
        self.b._policy_default = self.defaults.append
        p = mock.patch.object(ad, "_BACKEND", self.b)
        p.start()
        self.addCleanup(p.stop)

    def test_switch(self):
        self.assertEqual(ad.switch_default("headphones"), "Audio → Headphones (WH-1000XM5)")
        self.assertEqual(self.defaults, ["{0.0.0.00000000}.{b}"])

    def test_switch_falls_back_to_cmdlets(self):
        def boom(_):
            raise RuntimeError("PolicyConfig refused")
        self.b._policy_default = boom
        calls = []
        self.b._ps = lambda s, timeout=15: calls.append(s) or ""
        ad.switch_default("speakers")
        self.assertIn("Set-AudioDevice -ID '{0.0.0.00000000}.{a}'", calls[0])

    def test_list_without_pycaw_uses_cmdlets(self):
        def nope():
            raise ImportError("pycaw")
        self.b._pycaw_devices = nope
        self.b._ps = lambda s, timeout=15: json.dumps([{"ID": "i1", "Name": "Speakers", "Default": True},
                                                       {"ID": "i2", "Name": "Headset", "Default": False}])
        outs = ad.list_outputs()
        self.assertEqual([(d["id"], d["default"], d["volume"]) for d in outs], [("i1", True, None), ("i2", False, None)])
        self.b._pycaw_endpoint = lambda i: nope()
        with self.assertRaises(ad.AudioError) as c:
            ad.set_device_volume("headset", 20)
        self.assertIn("pycaw", str(c.exception))

    def test_volume(self):
        ep = mock.Mock()
        ep.GetMute.return_value = 1
        self.b._pycaw_endpoint = lambda i: (self.vols.append(i), ep)[1]
        self.assertEqual(ad.set_device_volume("headphones", 45), "Headphones (WH-1000XM5) volume 45%")
        ep.SetMasterVolumeLevelScalar.assert_called_once_with(0.45, None)
        ep.SetMute.assert_called_once_with(0, None)

    def test_route_app_opens_mixer(self):
        self.b.open_app_mixer = lambda: self.opened.append(1)
        msg = ad.route_app("Spotify", "headphones")
        self.assertEqual(self.opened, [1])
        self.assertIn("volume mixer", msg)
        self.assertIn("Spotify", msg)

    def test_bluetooth_opens_settings(self):
        fake_os = mock.Mock()
        self.b.bluetooth = lambda: [{"id": "WH-1000XM5", "name": "WH-1000XM5", "connected": None, "icon": ""}]
        with mock.patch.object(os, "startfile", fake_os.startfile, create=True):
            msg = ad.bluetooth_device("headphones", True)
        fake_os.startfile.assert_called_once_with("ms-settings:bluetooth")
        self.assertIn("press Connect on WH-1000XM5", msg)

    def test_real_list_through_winsys_stub(self):
        """The pycaw path itself, with winsys and pycaw replaced by stubs (no Windows needed)."""
        b = ad.WindowsBackend()
        winsys = types.SimpleNamespace(_com=lambda: None, audio_outputs=lambda: [("{0.0.0.00000000}.{a}", "Speakers")])
        ep = mock.Mock()
        ep.GetMasterVolumeLevelScalar.return_value = 0.3
        ep.GetMute.return_value = 0
        dev = mock.Mock()
        dev.Activate.return_value = ep
        enum = mock.Mock()
        enum.GetDefaultAudioEndpoint.return_value.GetId.return_value = "{0.0.0.00000000}.{a}"
        enum.GetDevice.return_value = dev
        comtypes = types.SimpleNamespace(CLSCTX_ALL=1, CoCreateInstance=lambda *a: enum)
        pycaw_c = types.SimpleNamespace(CLSID_MMDeviceEnumerator=1)
        pycaw_p = types.SimpleNamespace(IAudioEndpointVolume=types.SimpleNamespace(_iid_=1), IMMDeviceEnumerator=1)
        with mock.patch.dict(sys.modules, {"winsys": winsys, "comtypes": comtypes, "pycaw": types.ModuleType("pycaw"),
                                           "pycaw.constants": pycaw_c, "pycaw.pycaw": pycaw_p}), \
                mock.patch("ctypes.cast", lambda x, t: x), mock.patch("ctypes.POINTER", lambda t: t):
            outs = b._pycaw_devices()
        self.assertEqual(outs[0]["default"], True)
        self.assertEqual(outs[0]["volume"], 30)


class Elsewhere(Base):
    def test_no_backend_message(self):
        with mock.patch.object(ad, "_BACKEND", ad.NoBackend()):
            with self.assertRaises(ad.AudioError) as c:
                ad.list_outputs()
        self.assertIn("no audio control", str(c.exception))

    def test_mac(self):
        self.fake.answers.update({"SwitchAudioSource -c": "MacBook Speakers\n",
                                  "SwitchAudioSource -a": "MacBook Speakers\nAirPods Pro\n", "osascript": "42\n"})
        with mock.patch.object(ad, "_BACKEND", ad.MacBackend()), mock.patch.object(ad, "have", lambda t: True):
            self.assertEqual([d["volume"] for d in ad.list_outputs()], [42, None])
            self.assertEqual(ad.switch_default("airpods"), "Audio → AirPods Pro")
            self.assertIn(["SwitchAudioSource", "-s", "AirPods Pro", "-t", "output"], self.fake.calls)
            with self.assertRaises(ad.AudioError):
                ad.route_app("Music", "airpods")
        with mock.patch.object(ad, "_BACKEND", ad.MacBackend()), mock.patch.object(ad, "have", lambda t: False):
            with self.assertRaises(ad.AudioError) as c:
                ad.list_outputs()
            self.assertIn("SwitchAudioSource", str(c.exception))


class Words(unittest.TestCase):
    def m(self, text):
        r = quick.match(text)
        return r[1] if r else None

    def test_phrases(self):
        self.assertEqual(self.m("play Spotify on my headphones"), {"do": "audio_app", "app": "Spotify", "name": "headphones"})
        self.assertEqual(self.m("Nimbus, send Chrome to the speakers")["do"], "audio_app")
        self.assertEqual(self.m("what are my audio outputs")["do"], "audio_list")
        self.assertEqual(self.m("show bluetooth devices")["focus"], "bluetooth")
        self.assertEqual(self.m("set headphones volume to 40%"), {"do": "audio_vol", "name": "headphones", "pct": 40})
        self.assertEqual(self.m("turn my speakers volume down")["delta"], -10)
        self.assertEqual(self.m("mute the headphones"), {"do": "audio_mute", "name": "headphones", "state": True})
        self.assertEqual(self.m("switch audio output to headphones")["do"], "audio_out")
        self.assertEqual(self.m("connect my headphones"), {"do": "bluetooth", "name": "headphones", "on": True})

    def test_not_stolen(self):
        for t in ("play lo-fi on spotify", "play some jazz", "set the volume to 30", "play music on youtube", "output",
                  "play jazz on my speakers", "play despacito on the tv"):
            self.assertNotEqual((self.m(t) or {}).get("do", "")[:5], "audio", t)

    def test_run_goes_through_module(self):
        emitted = []
        with mock.patch.object(ad, "route_app", return_value="spotify → X") as r:
            self.assertEqual(quick.run({"do": "audio_app", "app": "spotify", "name": "headphones"}, lambda *a: emitted.append(a)),
                             "spotify → X")
        r.assert_called_once_with("spotify", "headphones")
        with mock.patch.object(ad, "card", return_value={"say": "s", "card": {"type": "audio"}}):
            quick.run({"do": "audio_list"}, lambda *a: emitted.append(a))
        self.assertIn(("card", {"type": "audio"}), emitted)
        with mock.patch.object(ad, "card_action") as ca:
            quick.card_action("audio_default", {"id": "x"}, lambda *a: None)
        ca.assert_called_once()


if __name__ == "__main__":
    unittest.main()
