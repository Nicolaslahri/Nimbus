import json, os, stat, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "voice"))
import mic_routing as mr
from tests.winpaths import assert_mode  # noqa: E402

BUILTIN = {"id": "builtin", "name": "Built-in Mic"}
HEADSET = {"id": "headset", "name": "USB Headset"}
FOLLOW = {"mode": "follow", "device": ""}
PIN_HS = {"mode": "pin", "device": "headset"}


class Fake:
    """A scripted device list: set .devices/.default/.cfg between polls."""
    def __init__(self, devices, default, cfg):
        self.devices, self.default, self.cfg = devices, default, cfg
    def monitor(self):
        return mr.MicMonitor(lambda: (list(self.devices), self.default), lambda: dict(self.cfg))


class Resolve(unittest.TestCase):
    def test_follow_uses_default(self):
        self.assertEqual(mr.resolve([BUILTIN, HEADSET], "headset", FOLLOW), ("headset", "follow"))

    def test_follow_without_valid_default_takes_first(self):
        self.assertEqual(mr.resolve([BUILTIN], "gone", FOLLOW), ("builtin", "follow"))

    def test_pin_wins_over_default(self):
        self.assertEqual(mr.resolve([BUILTIN, HEADSET], "builtin", PIN_HS), ("headset", "pinned"))

    def test_pin_missing_falls_back_to_default(self):
        self.assertEqual(mr.resolve([BUILTIN], "builtin", PIN_HS), ("builtin", "pinned_missing"))

    def test_no_devices(self):
        self.assertEqual(mr.resolve([], "", FOLLOW), (None, "none"))
        self.assertEqual(mr.resolve([], "", PIN_HS), (None, "none"))


class Monitor(unittest.TestCase):
    def test_first_poll_is_quiet(self):
        f = Fake([BUILTIN], "builtin", FOLLOW)
        m = f.monitor()
        self.assertEqual(m.poll(), [])
        self.assertEqual(m.target, "builtin")

    def test_follow_hot_swap_when_headset_becomes_default(self):
        f = Fake([BUILTIN], "builtin", FOLLOW)
        m = f.monitor(); m.poll()
        f.devices, f.default = [BUILTIN, HEADSET], "headset"
        ev = m.poll()
        self.assertEqual([e["kind"] for e in ev], ["changed"])
        self.assertIn("USB Headset", ev[0]["message"])
        self.assertEqual(m.target, "headset")
        self.assertEqual(m.poll(), [])  # stable afterwards

    def test_pinned_ignores_default_change(self):
        f = Fake([BUILTIN, HEADSET], "headset", {"mode": "pin", "device": "builtin"})
        m = f.monitor(); m.poll()
        f.default = "builtin"
        self.assertEqual(m.poll(), [])
        self.assertEqual(m.target, "builtin")

    def test_pinned_mic_disappears_then_returns(self):
        f = Fake([BUILTIN, HEADSET], "headset", PIN_HS)
        m = f.monitor(); m.poll()
        f.devices, f.default = [BUILTIN], "builtin"
        ev = m.poll()
        self.assertEqual([e["kind"] for e in ev], ["lost", "changed"])
        self.assertIn("disconnected", ev[0]["message"])
        self.assertEqual(ev[1]["message"], "")  # one notification, not two
        self.assertEqual(m.target, "builtin")
        f.devices = [BUILTIN, HEADSET]
        ev = m.poll()
        self.assertEqual([e["kind"] for e in ev], ["restored", "changed"])
        self.assertEqual(m.target, "headset")

    def test_follow_headset_unplugged_switches_back(self):
        f = Fake([BUILTIN, HEADSET], "headset", FOLLOW)
        m = f.monitor(); m.poll()
        f.devices, f.default = [BUILTIN], "builtin"
        ev = m.poll()
        self.assertEqual(ev[0]["kind"], "changed")
        self.assertEqual(m.target, "builtin")

    def test_all_mics_gone_and_back(self):
        f = Fake([BUILTIN], "builtin", FOLLOW)
        m = f.monitor(); m.poll()
        f.devices, f.default = [], ""
        self.assertEqual([e["kind"] for e in m.poll()], ["none"])
        self.assertIsNone(m.target)
        self.assertEqual(m.poll(), [])  # no repeat nag
        f.devices, f.default = [BUILTIN], "builtin"
        self.assertEqual([e["kind"] for e in m.poll()][0], "available")

    def test_start_with_pinned_missing_warns_once(self):
        f = Fake([BUILTIN], "builtin", PIN_HS)
        m = f.monitor()
        self.assertEqual([e["kind"] for e in m.poll()], ["lost"])
        self.assertEqual(m.poll(), [])

    def test_changing_config_to_pin_switches(self):
        f = Fake([BUILTIN, HEADSET], "builtin", FOLLOW)
        m = f.monitor(); m.poll()
        f.cfg = PIN_HS
        ev = m.poll()
        self.assertEqual(ev[0]["kind"], "changed")
        self.assertEqual(m.snapshot()["selected"], "headset")

    def test_snapshot(self):
        f = Fake([BUILTIN, HEADSET], "builtin", PIN_HS)
        m = f.monitor(); m.poll()
        snap = m.snapshot()
        self.assertEqual(snap["mode"], "pin")
        self.assertEqual([(d["id"], d["default"], d["selected"]) for d in snap["devices"]],
                         [("builtin", True, False), ("headset", False, True)])


class Config(unittest.TestCase):
    def test_roundtrip_and_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sub", "voice_mic.json")
            mr.save_config({"mode": "pin", "device": "headset"}, p)
            self.assertEqual(mr.load_config(p), PIN_HS)
            if os.name == "posix":
                assert_mode(self, p, 0o600)
            mr.save_config({"mode": "follow"}, p)
            self.assertEqual(mr.load_config(p), FOLLOW)

    def test_missing_or_corrupt_file_follows(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.json")
            self.assertEqual(mr.load_config(p), FOLLOW)
            Path(p).write_text("{nope", encoding="utf-8")
            self.assertEqual(mr.load_config(p), FOLLOW)
            Path(p).write_text(json.dumps({"mode": "pin", "device": ""}), encoding="utf-8")
            self.assertEqual(mr.load_config(p), FOLLOW)

    def test_env_override_pins(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NIMBUS_MIC": "Mic X"}):
            self.assertEqual(mr.load_config(os.path.join(d, "none.json")), {"mode": "pin", "device": "Mic X"})


PULSE_JSON = json.dumps([
    {"name": "alsa_output.x.monitor", "description": "Monitor of X", "monitor_source": "alsa_output.x"},
    {"name": "alsa_input.usb", "description": "USB Headset", "monitor_source": ""},
    {"name": "alsa_input.pci", "description": "Built-in", "monitor_source": ""}])


class Adapters(unittest.TestCase):
    def test_pulse_skips_monitors(self):
        def run(cmd):
            return PULSE_JSON if "list" in cmd and "sources" in cmd else "alsa_input.usb\n"
        devs, default = mr.list_pulse(run)
        self.assertEqual([d["id"] for d in devs], ["alsa_input.usb", "alsa_input.pci"])
        self.assertEqual(devs[0]["name"], "USB Headset")
        self.assertEqual(default, "alsa_input.usb")

    def test_pulse_old_pactl_short_format(self):
        def run(cmd):
            if "--format=json" in cmd:
                raise OSError("unknown option")
            if cmd[-2:] == ["short", "sources"]:
                return "1\talsa_output.x.monitor\tm\ts16\tRUNNING\n2\talsa_input.pci\tm\ts16\tIDLE\n"
            return "alsa_input.pci\n"
        devs, default = mr.list_pulse(run)
        self.assertEqual([d["id"] for d in devs], ["alsa_input.pci"])
        self.assertEqual(default, "alsa_input.pci")

    def test_pulse_without_pactl(self):
        def run(cmd):
            raise FileNotFoundError("pactl")
        self.assertEqual(mr.list_pulse(run), ([], ""))

    def test_sounddevice_windows_style_dedupes_host_apis(self):
        sd = mock.Mock()
        sd.default.hostapi = 0
        sd.default.device = (3, 5)
        table = [
            {"name": "Speakers", "max_input_channels": 0, "hostapi": 0},
            {"name": "Microphone (Realtek)", "max_input_channels": 2, "hostapi": 0},
            {"name": "Microphone (Realtek)", "max_input_channels": 2, "hostapi": 1},  # same device, other host API
            {"name": "Headset (Jabra)", "max_input_channels": 1, "hostapi": 0},
            {"name": "Mic", "max_input_channels": 1, "hostapi": 0},
        ]
        sd.query_devices.side_effect = lambda idx=None, kind=None: table if idx is None and kind is None else table[idx if idx is not None else 1]
        devs, default = mr.list_sounddevice(sd, reinit=True)
        self.assertEqual([d["id"] for d in devs], ["Microphone (Realtek)", "Headset (Jabra)", "Mic"])
        self.assertEqual(default, "Headset (Jabra)")
        sd._terminate.assert_called()  # refreshed so a new headset is seen

    def test_default_listing_never_reinits_portaudio(self):
        sd = mock.MagicMock()
        sd.default.hostapi = 0
        sd.default.device = (0, 1)
        sd.query_devices.side_effect = lambda *a, **k: [{"name": "Mic", "max_input_channels": 1, "hostapi": 0}] if not a and not k else {"name": "Mic"}
        mr.list_sounddevice(sd)
        sd._terminate.assert_not_called()  # that would close the stream that is recording

    def test_isolated_listing_reads_child_output_and_falls_back(self):
        out = json.dumps([[{"id": "Mic", "name": "Mic"}], "Mic"])
        self.assertEqual(mr.list_sounddevice_isolated(run=lambda cmd: "noise\n" + out), ([{"id": "Mic", "name": "Mic"}], "Mic"))
        with mock.patch.object(mr, "list_sounddevice", return_value=([], "")) as inproc:
            self.assertEqual(mr.list_sounddevice_isolated(run=lambda cmd: "garbage"), ([], ""))
            inproc.assert_called_once()

    def test_sounddevice_no_input_device(self):
        sd = mock.Mock()
        sd.default.hostapi = 0
        sd.default.device = (-1, -1)
        def q(idx=None, kind=None):
            if kind == "input":
                raise ValueError("No input device found")
            return []
        sd.query_devices.side_effect = q
        self.assertEqual(mr.list_sounddevice(sd), ([], ""))

    def test_list_devices_picks_adapter_by_os(self):
        with mock.patch.object(mr, "WIN", True), mock.patch.object(mr, "list_sounddevice_isolated", return_value=([BUILTIN], "builtin")) as w:
            self.assertEqual(mr.list_devices(), ([BUILTIN], "builtin")); w.assert_called()
        with mock.patch.object(mr, "WIN", False), mock.patch.object(mr, "MAC", True), \
                mock.patch.object(mr, "list_sounddevice_isolated", side_effect=ImportError("no sounddevice")):
            self.assertEqual(mr.list_devices(), ([], ""))  # degrades, never raises

    def test_windows_config_dir(self):
        with mock.patch.object(mr, "WIN", True), mock.patch.dict(os.environ, {"APPDATA": "C:\\Users\\n\\AppData\\Roaming"}):
            self.assertTrue(mr.config_dir().endswith("nimbus"))
            self.assertIn("AppData", mr.config_dir())

    def test_notify_never_raises(self):
        mr.notify("t", "b", run=mock.Mock(side_effect=OSError("no notify-send")))


if __name__ == "__main__":
    unittest.main()
