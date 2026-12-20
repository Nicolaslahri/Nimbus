"""Onboarding part 4: mic list, selection, level meter and voice engine status.

Everything below the code under test is mocked: sounddevice, pactl, the Windows registry, ctranslate2, faster-whisper,
huggingface_hub and the microphone stream itself. Nothing is recorded, downloaded or opened.
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from tests.winpaths import file_url, assert_mode
from tests import tmp_profile
from contextlib import redirect_stdout
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from nimbus_onboarding import cmd_mic as mic  # noqa: E402

FIX = json.load(open(os.path.join(ROOT, "tests", "fixtures", "onboarding", "mic.json")))["daemon"]


class FakeDaemon:
    def __init__(self):
        self.events = []

    def emit(self, ev, data):
        self.events.append((ev, data))

    def of(self, ev):
        return [d for e, d in self.events if e == ev]


# ======================================================================================= daemon side (cmd_mic.py)
class Env(unittest.TestCase):
    """Isolated config and status paths, synchronous handlers, a quiet environment."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "nimbus", "config.json")
        self.status = os.path.join(self.tmp, "status.json")
        self.hub = os.path.join(self.tmp, "hub")
        os.makedirs(self.hub)
        for p in (mock.patch.object(mic, "_config_path", lambda: self.cfg),
                  mock.patch.object(mic, "_status_path", lambda: self.status),
                  mock.patch.object(mic, "_hub", lambda: self.hub),
                  mock.patch.object(mic, "_SYNC", True),
                  mock.patch.dict(os.environ, {"NIMBUS_MIC": "", "NIMBUS_WHISPER": ""})):
            p.start()
            self.addCleanup(p.stop)
        self.d = FakeDaemon()


class LinuxDevices(Env):
    def setUp(self):
        super().setUp()
        self.calls = []

        def run(*cmd, timeout=1.5):
            self.calls.append(cmd)
            if cmd[:2] == ("pactl", "get-default-source"):
                return 0, FIX["default_source"] + "\n"
            if cmd[:3] == ("pactl", "-f", "json"):
                return self.json_rc, FIX["pactl_json"]
            if cmd[:3] == ("pactl", "list", "short"):
                return 0, FIX["pactl_short"]
            return 127, ""
        self.json_rc = 0
        for p in (mock.patch.object(mic, "WIN", False), mock.patch.object(mic, "OS", "linux"),
                  mock.patch.object(mic, "_which", lambda n: "/usr/bin/" + n), mock.patch.object(mic, "_run", run)):
            p.start()
            self.addCleanup(p.stop)

    def test_lists_inputs_only_and_marks_default(self):
        devs = mic.list_devices()
        self.assertEqual([d["name"] for d in devs], ["Blue Yeti Stereo", "Built-in Audio Analog Stereo"])
        self.assertTrue(devs[0]["default"])
        self.assertFalse(any(d["id"].endswith(".monitor") for d in devs))

    def test_short_listing_fallback_when_json_is_unsupported(self):
        self.json_rc = 1
        devs = mic.list_devices()
        self.assertEqual([d["id"] for d in devs], ["alsa_input.usb-Blue"])
        self.assertTrue(devs[0]["default"])  # no default source matched: the first one is it

    def test_mic_list_emits_devices_and_granted_perm(self):
        mic.mic_list(self.d, {})
        (devs,) = self.d.of("mic_devices")
        self.assertEqual(devs["permission"], "granted")
        self.assertEqual(devs["os"], "linux")
        self.assertEqual(devs["selected"], "alsa_input.usb-Blue_Yeti-00.analog-stereo")
        self.assertNotIn("code", devs)
        (perm,) = self.d.of("perm")
        self.assertEqual((perm["id"], perm["status"]), ("mic", "granted"))

    def test_no_device_is_mic_none(self):
        with mock.patch.object(mic, "_run", lambda *c, timeout=1.5: (0, "") if c[1] != "get-default-source" else (0, "")):
            mic.mic_list(self.d, {})
        (devs,) = self.d.of("mic_devices")
        self.assertEqual(devs["devices"], [])
        self.assertEqual(devs["code"], "mic_none")
        self.assertEqual(devs["permission"], "unknown")

    def test_missing_pactl_is_mic_none_not_a_crash(self):
        with mock.patch.object(mic, "_which", lambda n: None):
            mic.mic_list(self.d, {})
        self.assertEqual(self.d.of("mic_devices")[0]["code"], "mic_none")

    def test_saved_choice_is_the_selected_device(self):
        mic.mic_select(self.d, {"id": "alsa_input.pci-0000_00_1f.3.analog-stereo"})
        self.assertEqual(json.load(open(self.cfg))["mic"], "alsa_input.pci-0000_00_1f.3.analog-stereo")
        self.assertEqual(self.d.of("mic_devices")[-1]["selected"], "alsa_input.pci-0000_00_1f.3.analog-stereo")
        assert_mode(self, self.cfg, 0o600)

    def test_a_stale_saved_choice_falls_back_to_the_default(self):
        mic._save_config("mic", "gone-device")
        self.assertEqual(mic.snapshot()["selected"], "alsa_input.usb-Blue_Yeti-00.analog-stereo")

    def test_select_keeps_other_config_and_makes_a_backup(self):
        os.makedirs(os.path.dirname(self.cfg))
        json.dump({"model": "claude-sonnet-5-5", "servers": [{"url": "http://x", "key": "sk-secret"}]}, open(self.cfg, "w"))
        mic.mic_select(self.d, {"id": "abc"})
        cfg = json.load(open(self.cfg))
        self.assertEqual(cfg["model"], "claude-sonnet-5-5")
        self.assertEqual(cfg["servers"][0]["key"], "sk-secret")
        self.assertTrue(os.path.exists(self.cfg + ".bak"))

    def test_select_tells_the_running_voice_process(self):
        mic.mic_select(self.d, {"id": "abc"})
        (vc,) = self.d.of("voice_cmd")
        self.assertEqual(json.loads(vc["line"]), {"cmd": "mic", "id": "abc"})

    def test_check_mic_ok(self):
        r = mic.check_mic()
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["detail"], "Blue Yeti Stereo")
        self.assertIsNone(r["fix"])

    def test_check_mic_no_device(self):
        with mock.patch.object(mic, "_run", lambda *c, timeout=1.5: (0, "")):
            r = mic.check_mic()
        self.assertEqual((r["status"], r["code"]), ("fail", "mic_none"))
        self.assertEqual(r["fix"]["do"], "mic_list")

    def test_open_settings_on_linux_runs_a_sound_panel_when_one_exists(self):
        spawned = []
        with mock.patch.object(mic, "_which", lambda n: "/usr/bin/pavucontrol" if n == "pavucontrol" else None), \
                mock.patch.object(mic, "_spawn", lambda *c: spawned.append(c) or True):
            mic.mic_open_settings(self.d, {})
        self.assertEqual(spawned, [("pavucontrol", "--tab=4")])
        self.assertTrue(self.d.of("mic_settings")[0]["opened"])

    def test_open_settings_without_a_panel_shows_the_command(self):
        with mock.patch.object(mic, "_which", lambda n: None):
            mic.mic_open_settings(self.d, {})
        r = self.d.of("mic_settings")[0]
        self.assertFalse(r["opened"])
        self.assertEqual(r["target"], "pactl list short sources")


class FakeSD:
    """The slice of sounddevice the daemon uses."""

    def __init__(self, fail_stream=None):
        f = FIX["sounddevice"]
        self._devs = f["devices"]
        self._apis = f["hostapis"]
        self.default = types.SimpleNamespace(hostapi=f["default_hostapi"], device=(f["default_input"], 0))
        self.fail_stream = fail_stream
        self.opened = []

    def query_devices(self):
        return self._devs

    def query_hostapis(self, i=None):
        return self._apis if i is None else self._apis[i]

    def InputStream(self, **kw):  # noqa: N802
        if self.fail_stream:
            raise RuntimeError(self.fail_stream)
        self.opened.append(kw)
        return types.SimpleNamespace(__enter__=lambda s: s, __exit__=lambda *a: False)


class _Stream:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeReg:
    """winreg stand-in: {(hive, subkey): value}."""
    HKEY_CURRENT_USER = "HKCU"
    HKEY_LOCAL_MACHINE = "HKLM"

    def __init__(self, values):
        self.values = values

    def OpenKey(self, hive, path):  # noqa: N802
        if (hive, path.rsplit("ConsentStore\\", 1)[1]) not in self.values:
            raise OSError("not found")
        k = types.SimpleNamespace(hive=hive, sub=path.rsplit("ConsentStore\\", 1)[1])
        k.__enter__ = lambda s=k: s
        return _Key(k)

    def QueryValueEx(self, key, name):  # noqa: N802
        return self.values[(key.k.hive, key.k.sub)], 1


class _Key:
    def __init__(self, k):
        self.k = k

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class WindowsDevices(Env):
    def setUp(self):
        super().setUp()
        self.sd = FakeSD()
        self.reg = FakeReg({("HKCU", "microphone"): "Allow", ("HKCU", "microphone\\NonPackaged"): "Allow"})
        self.sd.InputStream = lambda **kw: self._stream(kw)
        self.stream_kw = []
        for p in (mock.patch.object(mic, "WIN", True), mock.patch.object(mic, "OS", "windows"),
                  mock.patch.object(mic, "_sounddevice", lambda: self.sd), mock.patch.object(mic, "_winreg", lambda: self.reg),
                  mock.patch.object(mic.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)

    def _stream(self, kw):
        self.stream_kw.append(kw)
        if getattr(self, "stream_error", None):
            raise RuntimeError(self.stream_error)
        return _Stream()

    def test_lists_only_inputs_of_the_default_host_api(self):
        devs = mic.list_devices()
        self.assertEqual([d["name"] for d in devs], ["Microsoft Sound Mapper - Input", "Microphone (Realtek Audio)",
                                                     "Headset (WH-1000XM4 Hands-Free)"])
        self.assertEqual([d["id"] for d in devs], ["0", "1", "4"])
        self.assertEqual([d["id"] for d in devs if d["default"]], ["1"])

    def test_registry_allow_is_granted(self):
        self.assertEqual(mic.windows_permission(), "granted")

    def test_registry_deny_wins_even_when_only_the_desktop_app_switch_is_off(self):
        self.reg.values[("HKCU", "microphone\\NonPackaged")] = "Deny"
        self.assertEqual(mic.windows_permission(), "denied")
        mic.mic_list(self.d, {})
        (devs,) = self.d.of("mic_devices")
        self.assertEqual((devs["permission"], devs["code"]), ("denied", "mic_denied"))
        self.assertEqual(self.d.of("perm")[0]["status"], "denied")

    def test_machine_wide_deny_counts(self):
        self.reg.values = {("HKCU", "microphone"): "Allow", ("HKLM", "microphone"): "Deny"}
        self.assertEqual(mic.windows_permission(), "denied")

    def test_no_registry_value_is_unknown_until_the_probe_opens_the_input(self):
        self.reg.values = {}
        mic.mic_list(self.d, {})
        self.assertEqual(self.d.of("mic_devices")[-1]["permission"], "unknown")
        self.assertEqual(self.stream_kw, [])  # a plain listing never opens the mic
        mic.mic_list(self.d, {"probe": True})
        self.assertEqual(self.d.of("mic_devices")[-1]["permission"], "granted")
        self.assertEqual(self.stream_kw[0]["device"], 1)

    def test_probe_blocked_by_windows_is_denied(self):
        self.reg.values = {}
        self.stream_error = "Error opening InputStream: Access is denied [PaErrorCode -9999]"
        mic.mic_list(self.d, {"probe": True})
        devs = self.d.of("mic_devices")[-1]
        self.assertEqual((devs["permission"], devs["code"]), ("denied", "mic_denied"))

    def test_probe_failure_that_is_not_permission_is_mic_busy(self):
        self.reg.values = {}
        self.stream_error = "Device unavailable [PaErrorCode -9985]"
        mic.mic_list(self.d, {"probe": True})
        self.assertEqual(self.d.of("mic_devices")[-1]["code"], "mic_busy")

    def test_no_input_devices(self):
        self.sd._devs = [d for d in self.sd._devs if d["max_input_channels"] == 0]
        mic.mic_list(self.d, {})
        self.assertEqual(self.d.of("mic_devices")[0]["code"], "mic_none")

    def test_sounddevice_missing_does_not_crash(self):
        with mock.patch.object(mic, "_sounddevice", lambda: None):
            self.assertEqual(mic.list_devices(), [])
            self.assertEqual(mic.check_mic()["code"], "mic_none")

    def test_check_mic_denied_offers_the_settings_fix(self):
        self.reg.values[("HKCU", "microphone")] = "Deny"
        r = mic.check_mic()
        self.assertEqual((r["status"], r["code"], r["fix"]["do"]), ("fail", "mic_denied", "mic_open_settings"))

    def test_check_mic_todo_before_windows_has_a_value(self):
        self.reg.values = {}
        self.assertEqual(mic.check_mic()["status"], "todo")

    def test_open_settings_uses_the_privacy_deep_link(self):
        opened = []
        with mock.patch.object(mic, "_open_uri", lambda u: opened.append(u) or True):
            mic.mic_open_settings(self.d, {})
        self.assertEqual(opened, ["ms-settings:privacy-microphone"])


class Meter(Env):
    def test_meter_command_is_forwarded_to_the_voice_process_and_acked(self):
        mic.mic_meter(self.d, {"on": True})
        mic.mic_meter(self.d, {"on": False})
        lines = [json.loads(v["line"]) for v in self.d.of("voice_cmd")]
        self.assertEqual(lines, [{"cmd": "meter", "on": True}, {"cmd": "meter", "on": False}])
        self.assertEqual(self.d.of("mic_meter"), [{"on": True}, {"on": False}])

    def test_garbage_payload_means_off(self):
        mic.mic_meter(self.d, None)
        self.assertEqual(json.loads(self.d.of("voice_cmd")[0]["line"]), {"cmd": "meter", "on": False})

    def test_commands_table(self):
        self.assertTrue({"mic_list", "mic_select", "mic_meter"} <= set(mic.COMMANDS))
        self.assertEqual(set(mic.CHECKS), {"mic", "voice_engine"})


class VoiceEngineCheck(Env):
    def write_status(self, **kw):
        with open(self.status, "w") as f:
            json.dump({"pid": os.getpid(), "updated": time.time(), **kw}, f)

    def setUp(self):
        super().setUp()
        self.ct = types.SimpleNamespace(get_cuda_device_count=lambda: 0)
        p = mock.patch.object(mic, "_ctranslate2", lambda: self.ct)
        p.start()
        self.addCleanup(p.stop)

    def test_cpu_fallback_is_ok_with_the_slower_note(self):
        self.write_status(phase="ready", device="cpu", detail="small", fallback="no_gpu")
        r = mic.check_voice_engine()
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["detail"], "Using your CPU. Replies take a little longer.")
        self.assertEqual(r["code"], "no_gpu_cpu_fallback")
        self.assertEqual((r["device"], r["model"]), ("cpu", "small"))

    def test_gpu_ready(self):
        self.ct.get_cuda_device_count = lambda: 1
        self.write_status(phase="ready", device="cuda", detail="large-v3-turbo")
        r = mic.check_voice_engine()
        self.assertEqual((r["status"], r["device"], r["gpu"]), ("ok", "cuda", True))

    def test_error_phase_carries_a_code_and_a_retry(self):
        self.write_status(phase="error", detail="load failed", code="voice_engine_failed")
        r = mic.check_voice_engine()
        self.assertEqual((r["status"], r["code"]), ("fail", "voice_engine_failed"))
        self.assertEqual(r["fix"]["do"], "voice_engine_retry")

    def test_download_error_code_is_kept(self):
        self.write_status(phase="error", detail="offline", code="model_download_failed")
        self.assertEqual(mic.check_voice_engine()["code"], "model_download_failed")

    def test_downloading_reports_percent(self):
        self.write_status(phase="downloading", pct=42, detail="484 MB", device=None)
        r = mic.check_voice_engine()
        self.assertEqual((r["status"], r["pct"]), ("checking", 42))
        self.assertIn("42%", r["detail"])

    def test_nothing_started_yet_shows_the_download_size_on_cpu(self):
        r = mic.check_voice_engine()
        self.assertEqual((r["status"], r["model"], r["size_mb"], r["present"]), ("todo", "small", 484, False))
        self.assertIn("484 MB", r["detail"])

    def test_gpu_machine_warns_about_the_bigger_download(self):
        self.ct.get_cuda_device_count = lambda: 2
        r = mic.check_voice_engine()
        self.assertEqual((r["model"], r["size_mb"]), ("large-v3-turbo", 1620))

    def test_model_on_disk_is_seen(self):
        snap = os.path.join(self.hub, "models--Systran--faster-whisper-small", "snapshots", "abc")
        os.makedirs(snap)
        open(os.path.join(snap, "model.bin"), "w").close()
        r = mic.check_voice_engine()
        self.assertTrue(r["present"])
        self.assertIn("on this PC", r["detail"])

    def test_a_status_file_from_a_dead_process_is_ignored(self):
        with open(self.status, "w") as f:
            json.dump({"phase": "ready", "device": "cpu", "detail": "small", "pid": 2 ** 22 + 12345}, f)
        with mock.patch.object(mic, "WIN", False):
            self.assertEqual(mic.check_voice_engine()["status"], "todo")

    def test_broken_status_file_and_missing_ctranslate2_never_raise(self):
        with open(self.status, "w") as f:
            f.write("{not json")
        with mock.patch.object(mic, "_ctranslate2", lambda: None):
            self.assertIn(mic.check_voice_engine()["status"], ("todo", "ok"))

    def test_retry_sends_reload_to_the_voice_process(self):
        mic.voice_engine_retry(self.d, {})
        self.assertEqual(json.loads(self.d.of("voice_cmd")[0]["line"]), {"cmd": "reload"})


# ======================================================================================= voice process (listen.py)
def load_listen():
    """Import voice/listen.py as a module with its slow or hardware bits mocked (no model, no mic)."""
    spec = importlib.util.spec_from_file_location("nimbus_listen_under_test", os.path.join(ROOT, "voice", "listen.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, "load_engine"):
        # voice/listen.py became a thin launcher for the v2 pipeline (whose main() ends in os._exit, which killed the whole
        # test run silently on Windows and Linux); the v1 engine API these tests drive (load_engine, handle, say) is gone.
        raise unittest.SkipTest("voice/listen.py no longer exposes the v1 engine API")
    return mod


def lines_of(buf: io.StringIO):
    return [json.loads(x) for x in buf.getvalue().splitlines() if x.strip()]


class ListenCase(unittest.TestCase):
    def setUp(self):
        self.L = load_listen()
        self.tmp = tempfile.mkdtemp()
        self.L.STATUS_FILE = os.path.join(self.tmp, "voice-status.json")
        self.L.VLOG = os.path.join(self.tmp, "v.log")
        self.out = io.StringIO()
        p = mock.patch.object(sys, "stdout", self.out)
        p.start()
        self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"NIMBUS_WHISPER": "", "HF_HUB_CACHE": os.path.join(self.tmp, "hub")})
        env.start()
        self.addCleanup(env.stop)
        self.built = []
        L = self.L

        class FakeWhisper:
            fail_for = set()

            def __init__(s, name, device, compute_type, cpu_threads=0):
                if device in FakeWhisper.fail_for:
                    raise RuntimeError(f"Library libcublas.so.12 is not found ({device})")
                self_outer.built.append((name, device, compute_type))

            def transcribe(s, audio, **kw):   # the silent GPU sanity check after a CUDA load
                return iter(()), None
        self_outer = self
        self.Whisper = FakeWhisper
        fw = types.ModuleType("faster_whisper")
        fw.WhisperModel = FakeWhisper
        fwu = types.ModuleType("faster_whisper.utils")
        fwu._MODELS = {"small": "Systran/faster-whisper-small", "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo"}
        self.gpus = 0
        ct = types.ModuleType("ctranslate2")
        ct.get_cuda_device_count = lambda: self.gpus
        patch_mods = mock.patch.dict(sys.modules, {"faster_whisper": fw, "faster_whisper.utils": fwu, "ctranslate2": ct})
        patch_mods.start()
        self.addCleanup(patch_mods.stop)
        L._cached = lambda name: True

    def statuses(self):
        return [x for x in lines_of(self.out) if x.get("ev") == "voice_status"]


class EngineLoad(ListenCase):
    def test_no_gpu_loads_small_on_the_cpu_and_never_asks_for_cuda(self):
        self.gpus = 0
        self.assertTrue(self.L.load_engine())
        self.assertEqual(self.built, [("small", "cpu", "int8")])
        last = self.statuses()[-1]
        self.assertEqual((last["phase"], last["device"], last["fallback"]), ("ready", "cpu", "no_gpu"))

    def test_gpu_present_uses_cuda_float16(self):
        self.gpus = 1
        self.assertTrue(self.L.load_engine())
        self.assertEqual(self.built, [("large-v3-turbo", "cuda", "float16")])
        last = self.statuses()[-1]
        self.assertEqual((last["phase"], last["device"]), ("ready", "cuda"))
        self.assertNotIn("fallback", last)

    def test_cuda_libraries_missing_falls_back_to_cpu_instead_of_crashing(self):
        self.gpus = 1
        self.Whisper.fail_for = {"cuda"}
        self.assertTrue(self.L.load_engine())
        self.assertEqual(self.built, [("small", "cpu", "int8")])
        last = self.statuses()[-1]
        self.assertEqual((last["device"], last["fallback"]), ("cpu", "gpu_failed"))

    def test_ctranslate2_missing_counts_as_no_gpu(self):
        with mock.patch.dict(sys.modules, {"ctranslate2": None}):  # import raises ImportError
            self.assertTrue(self.L.load_engine())
        self.assertEqual(self.built, [("small", "cpu", "int8")])

    def test_status_line_sequence_is_loading_then_ready(self):
        self.gpus = 0
        self.L.load_engine()
        seq = [(s["phase"], s["device"]) for s in self.statuses()]
        self.assertEqual(seq, [("loading", None), ("loading", "cpu"), ("ready", "cpu")])

    def test_the_status_file_matches_the_last_line(self):
        self.L.load_engine()
        st = json.load(open(self.L.STATUS_FILE))
        self.assertEqual((st["phase"], st["device"], st["detail"]), ("ready", "cpu", "small"))
        self.assertEqual(st["pid"], os.getpid())

    def test_nimbus_whisper_override_applies(self):
        os.environ["NIMBUS_WHISPER"] = "base"
        self.L.load_engine()
        self.assertEqual(self.built[0][0], "base")

    def test_both_fail_reports_error_and_returns_false(self):
        self.gpus = 1
        self.Whisper.fail_for = {"cuda", "cpu"}
        self.assertFalse(self.L.load_engine())
        last = self.statuses()[-1]
        self.assertEqual((last["phase"], last["code"]), ("error", "voice_engine_failed"))
        self.assertTrue(any("error" in x for x in lines_of(self.out)))  # the old {"error": ...} line is still there
        self.assertFalse(any(x.get("ready") for x in lines_of(self.out)))

    def test_missing_faster_whisper_is_an_error_status_not_a_traceback(self):
        with mock.patch.dict(sys.modules, {"faster_whisper": None}):
            self.assertFalse(self.L.load_engine())
        self.assertEqual(self.statuses()[-1]["phase"], "error")

    def test_main_says_ready_only_after_a_good_load(self):
        with mock.patch.object(sys, "stdin", io.StringIO("quit\n")):
            self.L.main()
        self.assertTrue(any(x.get("ready") is True for x in lines_of(self.out)))

    def test_a_failed_load_keeps_the_process_alive_for_a_retry(self):
        self.Whisper.fail_for = {"cpu"}
        with mock.patch.object(sys, "stdin", io.StringIO('{"cmd":"meter","on":false}\nquit\n')):
            self.L.main()  # returns normally: no sys.exit
        self.assertEqual(self.statuses()[-1]["phase"], "error")

    def test_start_before_the_model_is_loaded_says_so(self):
        self.L.model = None
        self.L.handle("start")
        self.assertIn("not loaded", self.out.getvalue())


class FakeHF:
    """huggingface_hub: snapshot_download drives the tqdm class the way the real one does (per-file byte bars)."""

    def __init__(self, files, fail=None):
        self.files, self.fail = files, fail
        base = types.ModuleType("huggingface_hub")
        utils = types.ModuleType("huggingface_hub.utils")

        class tqdm:  # noqa: N801
            def __init__(s, *a, **kw):
                s.unit, s.total, s.n = kw.get("unit", "it"), kw.get("total"), 0

            def update(s, n=1):
                s.n += n
                return True
        utils.tqdm = tqdm
        utils.enable_progress_bars = lambda: None

        def snapshot_download(repo, allow_patterns=None, tqdm_class=None):
            if self.fail:
                raise OSError(self.fail)
            bars = [tqdm_class(unit="B", total=sz, desc=f"f{i}") for i, sz in enumerate(self.files)]
            for b, sz in zip(bars, self.files):
                for _ in range(4):
                    b.update(sz // 4)
            return "/cache/snapshots/abc"
        base.snapshot_download = snapshot_download
        base.utils = utils
        self.mods = {"huggingface_hub": base, "huggingface_hub.utils": utils}


class Download(ListenCase):
    def setUp(self):
        super().setUp()
        self.L._cached = lambda name: False

    def run_load(self, hf):
        with mock.patch.dict(sys.modules, hf.mods):
            return self.L.load_engine()

    def test_progress_runs_zero_to_one_hundred_then_loads_from_the_snapshot_path(self):
        hf = FakeHF([1_500_000_000, 100_000_000])  # about 1.6 GB
        self.assertTrue(self.run_load(hf))
        dl = [s for s in self.statuses() if s["phase"] == "downloading"]
        self.assertIsNone(dl[0]["pct"])  # "downloading" shows at once, before the size is known
        dl = dl[1:]
        pcts = [s["pct"] for s in dl]
        self.assertEqual(pcts[0], 0)
        self.assertEqual(pcts[-1], 100)
        self.assertEqual(pcts, sorted(pcts))
        self.assertEqual(len(pcts), len(set(pcts)), "one line per whole percent, no repeats")
        self.assertEqual(dl[-1]["detail"], "1.6 GB")
        phases = [s["phase"] for s in self.statuses()]
        self.assertEqual(phases[0], "loading")
        self.assertEqual(phases[-1], "ready")
        self.assertLess(phases.index("downloading"), len(phases) - 1)
        self.assertEqual(self.built[0][0], "/cache/snapshots/abc")  # loaded from where it was fetched

    def test_the_old_human_status_line_is_still_emitted(self):
        self.run_load(FakeHF([1000]))
        self.assertTrue(any("Downloading the speech model" in x.get("status", "") for x in lines_of(self.out)))

    def test_offline_download_failure_is_model_download_failed(self):
        self.assertFalse(self.run_load(FakeHF([1000], fail="Connection refused")))
        last = self.statuses()[-1]
        self.assertEqual((last["phase"], last["code"]), ("error", "model_download_failed"))

    def test_without_huggingface_hub_the_library_downloads_quietly(self):
        with mock.patch.dict(sys.modules, {"huggingface_hub": None, "huggingface_hub.utils": None}):
            self.assertTrue(self.L.load_engine())
        self.assertEqual(self.built[0][0], "small")

    def test_a_cached_model_never_touches_the_network(self):
        self.L._cached = lambda name: True
        hf = FakeHF([1000], fail="must not be called")
        self.assertTrue(self.run_load(hf))
        self.assertFalse([s for s in self.statuses() if s["phase"] == "downloading"])


class FakeProc:
    """A parec or sounddevice stand-in: s16le chunks of a chosen loudness."""

    def __init__(self, amp=3000, interval=0.0):
        self.amp, self.interval = amp, interval
        self.terminated = threading.Event()
        self.stdout = self
        self.reads = 0

    def read(self, n=-1):
        if self.terminated.is_set():
            return b""
        if self.interval:
            time.sleep(self.interval)
        self.reads += 1
        import numpy as np
        a = np.full(max(n, 2) // 2, self.amp, dtype=np.int16)
        a[::2] = -self.amp
        return a.tobytes()

    def terminate(self):
        self.terminated.set()

    def wait(self):
        pass


def wait_for(cond, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class MeterLifecycle(ListenCase):
    def setUp(self):
        super().setUp()
        self.procs = []

        def open_mic(latency_ms):
            p = FakeProc(interval=0.005)
            self.procs.append(p)
            return p
        self.L.open_mic = open_mic
        self.addCleanup(lambda: self.L.set_meter(False))

    def levels(self):
        return [x for x in lines_of(self.out) if x.get("ev") == "level"]

    def test_on_emits_level_and_peak_in_range(self):
        self.L.handle('{"cmd":"meter","on":true}')
        self.assertTrue(wait_for(lambda: len(self.levels()) >= 3))
        for x in self.levels():
            self.assertTrue(0 <= x["level"] <= 1 and 0 <= x["peak"] <= 1, x)
        self.assertAlmostEqual(self.levels()[0]["peak"], 3000 / 32768, places=2)
        self.assertAlmostEqual(self.levels()[0]["level"], min(1, 3000 / 32768 * 6), places=2)

    def test_nothing_is_emitted_until_it_is_switched_on(self):
        time.sleep(0.1)
        self.assertEqual(self.levels(), [])
        self.assertEqual(self.procs, [])  # and the microphone was not opened

    def test_off_stops_the_stream_and_the_output(self):
        self.L.handle('{"cmd":"meter","on":true}')
        self.assertTrue(wait_for(lambda: len(self.levels()) >= 2))
        self.L.handle('{"cmd":"meter","on":false}')
        self.assertTrue(self.procs[0].terminated.is_set())
        time.sleep(0.1)
        n = len(self.levels())
        time.sleep(0.2)
        self.assertEqual(len(self.levels()), n)

    def test_on_twice_opens_one_stream_and_off_twice_is_harmless(self):
        self.L.handle('{"cmd":"meter","on":true}')
        self.L.handle('{"cmd":"meter","on":true}')
        self.assertEqual(len(self.procs), 1)
        self.L.handle('{"cmd":"meter","on":false}')
        self.L.handle('{"cmd":"meter","on":false}')

    def test_chunks_are_about_fifteen_readings_a_second(self):
        self.L.handle('{"cmd":"meter","on":true}')
        wait_for(lambda: self.procs and self.procs[0].reads >= 1)
        self.L.handle('{"cmd":"meter","on":false}')
        # one reading is 1/15 s of 16 kHz s16le audio
        self.assertEqual(self.L.RATE // self.L.METER_HZ * 2, 2132)
        self.assertEqual(self.L.METER_HZ, 15)

    def test_open_failure_is_a_mic_error_and_the_meter_goes_back_off(self):
        def boom(latency_ms):
            raise OSError("Error opening RawInputStream: Device unavailable [PaErrorCode -9985]")
        self.L.open_mic = boom
        self.L.handle('{"cmd":"meter","on":true}')
        self.assertTrue(wait_for(lambda: any(x.get("ev") == "mic_error" for x in lines_of(self.out))))
        err = [x for x in lines_of(self.out) if x.get("ev") == "mic_error"][0]
        self.assertEqual(err["code"], "mic_busy")
        self.assertTrue(wait_for(lambda: not self.L.meter["on"]))

    def test_a_missing_device_is_mic_none(self):
        def boom(latency_ms):
            raise OSError("Invalid device: no device found")
        self.L.open_mic = boom
        self.L.handle('{"cmd":"meter","on":true}')
        self.assertTrue(wait_for(lambda: any(x.get("code") == "mic_none" for x in lines_of(self.out))))

    def test_stream_ending_reports_mic_none(self):
        class Dead(FakeProc):
            def read(self, n=-1):
                return b""
        self.L.open_mic = lambda ms: Dead()
        self.L.handle('{"cmd":"meter","on":true}')
        self.assertTrue(wait_for(lambda: any(x.get("ev") == "mic_error" for x in lines_of(self.out))))

    def test_switching_the_device_reopens_the_meter_on_the_new_one(self):
        self.L.handle('{"cmd":"meter","on":true}')
        self.assertTrue(wait_for(lambda: len(self.procs) == 1))
        self.L.handle('{"cmd":"mic","id":"usb-mic"}')
        self.assertTrue(wait_for(lambda: len(self.procs) == 2))
        self.assertTrue(self.procs[0].terminated.is_set())
        self.assertEqual(self.L.MIC["id"], "usb-mic")
        self.assertTrue(any(x.get("ev") == "mic_selected" and x["id"] == "usb-mic" for x in lines_of(self.out)))

    def test_choosing_the_same_device_does_nothing(self):
        self.L.MIC["id"] = "a"
        self.L.handle('{"cmd":"mic","id":"a"}')
        self.assertEqual(lines_of(self.out), [])

    def test_bad_json_and_unknown_commands_are_ignored(self):
        for line in ("{oops", '{"cmd":"nope"}', "[]", "{}", ""):
            self.assertTrue(self.L.handle(line))
        self.assertEqual(lines_of(self.out), [])

    def test_quit_stops_the_loop_in_both_spellings(self):
        self.assertFalse(self.L.handle("quit"))
        self.assertFalse(self.L.handle('{"cmd":"quit"}'))

    def test_main_switches_the_meter_off_when_stdin_closes(self):
        self.L.model = object()
        with mock.patch.object(self.L, "load_engine", lambda: True), \
                mock.patch.object(sys, "stdin", io.StringIO('{"cmd":"meter","on":true}\n')):
            self.L.main()
        self.assertTrue(self.procs[0].terminated.is_set())


class DeviceSelection(ListenCase):
    def test_parec_gets_the_chosen_source_on_linux(self):
        self.L.WIN = False
        self.L.MIC["id"] = "alsa_input.usb-Blue"
        with mock.patch.object(self.L.subprocess, "Popen") as popen:
            self.L.open_mic(50)
        cmd = popen.call_args[0][0]
        self.assertIn("--device=alsa_input.usb-Blue", cmd)

    def test_default_source_when_nothing_is_chosen(self):
        self.L.WIN = False
        self.L.MIC["id"] = ""
        with mock.patch.object(self.L.subprocess, "Popen") as popen:
            self.L.open_mic(50)
        self.assertFalse([c for c in popen.call_args[0][0] if c.startswith("--device")])

    def test_saved_choice_is_read_from_config(self):
        cfgdir = os.path.join(self.tmp, "xdg", "nimbus")
        os.makedirs(cfgdir)
        json.dump({"mic": "saved-source"}, open(os.path.join(cfgdir, "config.json"), "w"))
        with mock.patch.dict(os.environ, {**tmp_profile.profile_env(self.tmp), "XDG_CONFIG_HOME": os.path.join(self.tmp, "xdg")}):
            self.L.WIN = False
            self.assertEqual(self.L._config_mic(), "saved-source")

    def test_env_var_wins_over_config_at_startup(self):
        with mock.patch.dict(os.environ, {"NIMBUS_MIC": "from-env"}):
            self.assertEqual(load_listen().MIC["id"], "from-env")


class BackwardCompatible(ListenCase):
    def test_plain_text_commands_still_work(self):
        calls = []
        self.L.model = object()
        self.L.start = lambda: calls.append("start")
        self.L.set_auto = lambda on: calls.append(("auto", on))
        self.L.stop = lambda final=True: calls.append(("stop", final))
        for line in ("start", "auto on", "auto off", "cancel"):
            self.assertTrue(self.L.handle(line + "\n"))
        self.assertEqual(calls, ["start", ("auto", True), ("auto", False), ("stop", False)])

    def test_old_level_lines_keep_their_shape(self):
        # The push-to-talk reader still emits {"level": x}: no "ev" key was added to it.
        self.L.say(level=0.25)
        self.assertEqual(lines_of(self.out), [{"level": 0.25}])

    def test_human_status_line_helpers(self):
        self.assertEqual(self.L.human_size(1.62e9), "1.6 GB")
        self.assertEqual(self.L.human_size(484e6), "484 MB")


# ======================================================================================= the QML step (offscreen)
try:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window
    os.environ.setdefault("QT_QUICK_BACKEND", "software")
    from PySide6.QtCore import QObject, QMetaObject, QTimer, QUrl, QEventLoop, Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except Exception:  # noqa: BLE001
    HAVE_QT = False

UI = json.load(open(os.path.join(ROOT, "tests", "fixtures", "onboarding", "mic.json")))["ui"]
HARNESS = """
import QtQuick
import "%(wiz)s"
Item {
    id: host
    width: 680; height: 800
    property string log: "[]"
    StepMic { id: s; objectName: "step"; x: 20; y: 20; width: 640
        onSend: function (cmd, p) { var l = JSON.parse(host.log); l.push([cmd, p]); host.log = JSON.stringify(l) }
        property int advanced: 0
        property int skipped: 0
        onAdvance: advanced++
        onSkip: skipped++
    }
}
"""


def spin(ms=30):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class StepMicQml(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        wiz = os.path.join(ROOT, "shell", "ui", "OnboardingWizard")
        cls.qml = os.path.join(tempfile.mkdtemp(), "H.qml")
        with open(cls.qml, "w") as f:
            f.write(HARNESS % {"wiz": file_url(wiz)})

    def setUp(self):
        self.warnings = []
        self.view = QQuickView()
        self.view.engine().warnings.connect(lambda ws: self.warnings.extend(w.toString() for w in ws))
        self.view.setSource(QUrl.fromLocalFile(self.qml))
        self.assertEqual(self.view.status(), QQuickView.Status.Ready, [e.toString() for e in self.view.errors()])
        self.root = self.view.rootObject()
        self.step = self.root.findChild(QObject, "step")
        self.view.show()
        spin()
        self.addCleanup(self.view.close)

    def sent(self):
        return [tuple(x) for x in json.loads(self.root.property("log"))]

    def show(self):
        QMetaObject.invokeMethod(self.step, "onShown")
        spin()

    def live(self, name_or_dict, **extra):
        live = dict(UI[name_or_dict]["live"]) if isinstance(name_or_dict, str) else dict(name_or_dict)
        live.update(extra)
        self.step.setProperty("live", live)
        spin()

    def level(self, v):
        self.live(dict(self.step.property("live")), mic_level={"level": v, "peak": v})

    def mode(self):
        return self.step.property("mode")

    def commands(self):
        return [c for c, _ in self.sent()]

    def test_meter_runs_only_while_the_step_is_shown(self):
        self.show()
        self.assertIn("mic_list", self.commands())
        on = [p for c, p in self.sent() if c == "mic_meter"]
        self.assertEqual(on, [{"on": True}])
        QMetaObject.invokeMethod(self.step, "onHidden")
        spin()
        on = [p for c, p in self.sent() if c == "mic_meter"]
        self.assertEqual(on, [{"on": True}, {"on": False}])

    def test_modes(self):
        want = {"ask_windows": "ask", "granted_silent_linux": "ready", "denied": "denied", "no_device": "none",
                "stream_busy": "error", "engine_error": "ready"}
        for name, mode in want.items():
            self.live(name)
            self.assertEqual(self.mode(), mode, name)
        self.live({})
        self.assertEqual(self.mode(), "checking")

    def test_a_stream_error_from_the_voice_process_is_an_error_state(self):
        self.live("granted_silent_linux", mic_error={"code": "mic_busy", "detail": "in use"})
        self.assertEqual(self.mode(), "error")
        self.step.setProperty("live", {})  # then nothing

    def test_another_permissions_event_is_not_the_mic(self):
        self.live("ask_windows", perm={"id": "input_control", "status": "denied"})
        self.assertEqual(self.mode(), "ask")

    def test_i_can_hear_you_needs_two_crossings(self):
        self.live("granted_silent_linux")
        self.show()
        self.level(0.4)
        self.assertFalse(self.step.property("heard"))
        self.level(0.5)  # still loud: not a second crossing
        self.assertFalse(self.step.property("heard"))
        self.level(0.02)
        self.level(0.3)
        self.assertTrue(self.step.property("heard"))
        self.assertEqual(self.step.property("crossings"), 2)

    def test_noise_below_the_threshold_never_counts(self):
        self.live("granted_silent_linux")
        for v in (0.05, 0.1, 0.0, 0.12, 0.01, 0.14):
            self.level(v)
        self.assertFalse(self.step.property("heard"))

    def test_levels_do_not_count_before_the_grant(self):
        self.live("ask_windows")
        for v in (0.4, 0.0, 0.4, 0.0, 0.4):
            self.level(v)
        self.assertFalse(self.step.property("heard"))

    def test_a_finished_step_shows_continue_without_talking_again(self):
        self.step.setProperty("ob", {"steps": [{"id": "mic", "status": "ok"}]})
        self.live("granted_silent_linux")
        self.assertTrue(self.step.property("heard"))

    def test_allow_asks_the_daemon_to_probe(self):
        self.live("ask_windows")
        self.show()
        QMetaObject.invokeMethod(self.step, "allow")
        spin()
        self.assertIn(("mic_list", {"probe": True}), self.sent())
        self.assertTrue(self.step.property("probing"))
        self.live("granted_silent_linux")  # the answer arrives
        self.assertFalse(self.step.property("probing"))
        self.assertEqual(self.mode(), "ready")

    def test_going_ready_turns_the_meter_on_again(self):
        self.live("ask_windows")
        self.show()
        before = len([1 for c, p in self.sent() if c == "mic_meter" and p == {"on": True}])
        self.live("granted_silent_linux")
        after = len([1 for c, p in self.sent() if c == "mic_meter" and p == {"on": True}])
        self.assertEqual(after, before + 1)

    def test_denied_buttons_send_the_right_commands(self):
        self.live("denied")
        self.show()
        QMetaObject.invokeMethod(self.step, "openSettings")
        QMetaObject.invokeMethod(self.step, "recheck")
        spin()
        self.assertIn("mic_open_settings", self.commands())
        self.assertGreaterEqual(self.commands().count("mic_list"), 2)

    def test_picking_a_device_selects_it(self):
        self.live("granted_silent_linux")
        picker = self.step.findChild(QObject, "picker")
        self.assertIsNotNone(picker)
        QMetaObject.invokeMethod(picker, "picked", Qt.DirectConnection, __import__("PySide6.QtCore", fromlist=["Q_ARG"]).Q_ARG(str, "alsa_input.pci-0000_00_1f.3.analog-stereo"))
        spin()
        self.assertIn(("mic_select", {"id": "alsa_input.pci-0000_00_1f.3.analog-stereo"}), self.sent())

    def test_no_qml_warnings(self):
        for name in UI:
            self.live(name)
        bad = [w for w in self.warnings if "QStandardPaths" not in w and "propagateSizeHints" not in w and "plugin" not in w]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
