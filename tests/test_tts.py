import io
import json
import os
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

import quick
import tts


class Sandbox(unittest.TestCase):
    """Every test gets its own config folder, so the real one is never read or written."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name, val in (("CONFIG_DIR", self.dir.name), ("CONFIG_PATH", os.path.join(self.dir.name, "config.json")),
                          ("VOICES_DIR", os.path.join(self.dir.name, "voices"))):
            p = mock.patch.object(tts, name, val)
            p.start()
            self.addCleanup(p.stop)
        tts._voice_cache.clear()
        self.addCleanup(setattr, tts, "BACKEND", tts.BACKEND)
        tts.BACKEND = None


class Text(unittest.TestCase):
    def test_markdown_code_and_links_are_not_read_out(self):
        t = tts.clean_text("## Done\n- **Opened** [the docs](https://x.io/a)\n```py\nprint(1)\n```\nSee https://example.com/long/url now")
        self.assertNotIn("http", t)
        self.assertNotIn("print", t)
        self.assertNotIn("*", t)
        self.assertIn("Opened the docs", t)
        self.assertIn("code omitted", t)

    def test_long_text_is_cut_at_a_sentence(self):
        t = tts.clean_text("One sentence here. " * 200, limit=100)
        self.assertLessEqual(len(t), 100)
        self.assertTrue(t.endswith("."))

    def test_empty(self):
        self.assertEqual(tts.clean_text(None), "")


class Rates(unittest.TestCase):
    def test_clamp(self):
        self.assertEqual(tts.clamp_rate(9), 2.0)
        self.assertEqual(tts.clamp_rate(0), 0.5)
        self.assertEqual(tts.clamp_rate("nope"), 1.0)

    def test_engine_scales(self):
        self.assertEqual(tts.sapi_rate(1.0), 0)
        self.assertEqual(tts.sapi_rate(2.0), 10)
        self.assertEqual(tts.sapi_rate(0.5), -10)
        self.assertEqual(tts.spd_rate(1.5), 50)
        self.assertEqual(tts.edge_rate(1.25), "+25%")
        self.assertEqual(tts.edge_rate(0.5), "-50%")


class Config(Sandbox):
    """tts.py shares Talkback's "tts" block: replies <-> enabled, rate <-> speed, nothing else of the block is touched."""

    def test_defaults_without_a_file(self):
        self.assertEqual(tts.load(), tts.DEFAULTS)

    def test_save_keeps_other_keys_and_is_private(self):
        with open(tts.CONFIG_PATH, "w") as f:
            json.dump({"model": "x", "servers": [{"key": "secret"}], "tts": {"voice": "atlas", "volume": 0.7}}, f)
        tts.save(engine="espeak", rate=1.3, replies=True)
        whole = json.load(open(tts.CONFIG_PATH))
        self.assertEqual(whole["model"], "x")
        self.assertEqual(whole["servers"], [{"key": "secret"}])
        self.assertEqual((whole["tts"]["voice"], whole["tts"]["volume"]), ("atlas", 0.7))  # Talkback's own settings survive
        self.assertEqual((whole["tts"]["enabled"], whole["tts"]["speed"], whole["tts"]["fallback_engine"]), (True, 1.3, "espeak"))
        self.assertEqual(tts.load()["rate"], 1.3)
        self.assertTrue(os.path.exists(tts.CONFIG_PATH + ".bak"))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(tts.CONFIG_PATH).st_mode), 0o600)

    def test_bad_values_are_repaired(self):
        with open(tts.CONFIG_PATH, "w") as f:
            json.dump({"tts": {"fallback_engine": "bogus", "speed": 99, "enabled": True}}, f)
        c = tts.load()
        self.assertEqual((c["engine"], c["rate"], c["replies"]), ("auto", 2.0, True))

    def test_corrupt_file(self):
        with open(tts.CONFIG_PATH, "w") as f:
            f.write("{nope")
        self.assertEqual(tts.load(), tts.DEFAULTS)
        tts.save(replies=True)
        self.assertTrue(tts.load()["replies"])

    def test_with_talkback_the_change_goes_to_talkback(self):
        tb = mock.Mock()
        tts.BACKEND = tb
        tts.set_replies(True)
        tb._apply.assert_called_with(enabled=True, speed=1.0)
        tb.warm.assert_called_once()


class Plans(Sandbox):
    def test_text_never_lands_in_a_shell_or_powershell_line(self):
        evil = "'; Remove-Item -Recurse C:\\ ; $(rm -rf ~) \""
        with mock.patch.object(tts, "WIN", True):
            p = tts.plan("sapi", "Microsoft David Desktop", 1.5, evil)
        step = p["steps"][0]
        self.assertEqual(step["stdin"], evil)
        self.assertNotIn("Remove-Item", " ".join(step["argv"]))
        self.assertEqual(step["env"]["NIMBUS_TTS_VOICE"], "Microsoft David Desktop")
        self.assertEqual(step["env"]["NIMBUS_TTS_RATE"], "5")

    def test_espeak_uses_stdin_and_wpm(self):
        with mock.patch.object(tts, "have", lambda t: t == "espeak-ng"):
            s = tts.plan("espeak", "en-gb", 2.0, "-x hi")["steps"][0]
        self.assertEqual(s["argv"], ["espeak-ng", "-s", "350", "-v", "en-gb", "--stdin"])
        self.assertEqual(s["stdin"], "-x hi")

    def test_spd_text_after_double_dash(self):
        s = tts.plan("spd", "", 1.0, "--help")["steps"][0]
        self.assertEqual(s["argv"][-2:], ["--", "--help"])

    def test_piper_synthesizes_then_plays(self):
        os.makedirs(tts.VOICES_DIR)
        open(os.path.join(tts.VOICES_DIR, "amy.onnx"), "w").close()
        with mock.patch.object(tts, "have", lambda t: t in ("piper", "paplay")), mock.patch.object(tts, "WIN", False), \
                mock.patch.object(tts, "MAC", False):
            p = tts.plan("piper", "amy", 2.0, "hello", self.dir.name)
        synth, play = p["steps"]
        self.assertEqual(synth["argv"][0], "piper")
        self.assertIn(os.path.join(tts.VOICES_DIR, "amy.onnx"), synth["argv"])
        self.assertEqual(synth["argv"][synth["argv"].index("--length_scale") + 1], "0.5")
        self.assertEqual(play["argv"][0], "paplay")

    def test_piper_on_windows_plays_with_soundplayer(self):
        os.makedirs(tts.VOICES_DIR)
        open(os.path.join(tts.VOICES_DIR, "amy.onnx"), "w").close()
        with mock.patch.object(tts, "have", lambda t: t == "piper"), mock.patch.object(tts, "WIN", True):
            p = tts.plan("piper", "amy", 1.0, "hello", self.dir.name)
        self.assertEqual(p["steps"][1]["argv"][0], "powershell")
        self.assertTrue(p["steps"][1]["env"]["NIMBUS_TTS_FILE"].endswith(".wav"))

    def test_edge_rate_voice_and_online_player(self):
        with mock.patch.object(tts, "have", lambda t: t in ("edge-tts", "mpv")), mock.patch.object(tts, "WIN", False), \
                mock.patch.object(tts, "MAC", False):
            p = tts.plan("edge", "en-GB-SoniaNeural", 1.2, "hi", self.dir.name)
        a = p["steps"][0]["argv"]
        self.assertIn("en-GB-SoniaNeural", a)
        self.assertIn("--rate=+20%", a)
        self.assertEqual(p["steps"][1]["argv"][0], "mpv")

    def test_mac_say(self):
        s = tts.plan("say", "Samantha", 1.0, "hi")["steps"][0]
        self.assertEqual(s["argv"], ["say", "-r", "175", "-v", "Samantha"])

    def test_unknown_engine(self):
        with self.assertRaises(ValueError):
            tts.plan("nope", "", 1, "x")


class Engines(Sandbox):
    def test_parsers(self):
        self.assertEqual(tts.parse_espeak_voices("Pty Language Age/Gender VoiceName File Other\n 5  en-gb  M  English_(Great_Britain) en\n 5  de  M  German de"),
                         ["en-gb", "de"])
        self.assertEqual(tts.parse_edge_voices("Name  Gender\n--\nen-US-AriaNeural  Female\nxx\nde-DE-KatjaNeural Female"),
                         ["en-US-AriaNeural", "de-DE-KatjaNeural"])

    def test_auto_prefers_local_and_never_edge(self):
        with mock.patch.object(tts, "have", lambda t: t in ("edge-tts", "mpv")):
            self.assertIsNone(tts.resolve("auto"))
        with mock.patch.object(tts, "have", lambda t: t in ("espeak", "spd-say")), mock.patch.object(tts, "WIN", False), \
                mock.patch.object(tts, "MAC", False):
            self.assertEqual(tts.resolve("auto"), "espeak")
            self.assertEqual(tts.resolve("spd"), "spd")
            self.assertEqual(tts.resolve("piper"), "espeak")  # chosen one missing: falls back

    def test_windows_resolves_to_sapi(self):
        with mock.patch.object(tts, "WIN", True), mock.patch.object(tts, "have", lambda t: t == "powershell"):
            self.assertEqual(tts.resolve("auto"), "sapi")
            self.assertTrue(tts.available("sapi"))

    def test_sapi_voices_listed_through_powershell(self):
        with mock.patch.object(tts, "WIN", True), mock.patch.object(tts, "_run", return_value="Microsoft David\r\nMicrosoft Zira\r\n"):
            self.assertEqual(tts.voices("sapi"), ["Microsoft David", "Microsoft Zira"])

    def test_no_engine_gives_a_hint_not_a_crash(self):
        with mock.patch.object(tts, "have", lambda t: False):
            self.assertIsNone(tts.resolve("auto"))
            self.assertIn("espeak-ng", tts.no_engine_hint())
            self.assertFalse(tts.speak("hello"))
            with mock.patch.object(tts, "selected_text", return_value=("some words", "selection")):
                self.assertIn("No voice", tts.read_selected())


class FakeProc:
    made = []

    def __init__(self, argv, **kw):
        self.argv, self.kw, self.returncode = argv, kw, 0
        self.stdin_data = None
        self.terminated = False
        FakeProc.made.append(self)

    def communicate(self, data=None, timeout=None):
        self.stdin_data = data
        return b"", b""

    def terminate(self):
        self.terminated = True


class Speaking(Sandbox):
    def setUp(self):
        super().setUp()
        FakeProc.made = []
        for p in (mock.patch.object(tts.subprocess, "Popen", FakeProc),
                  mock.patch.object(tts, "have", lambda t: t == "espeak-ng"), mock.patch.object(tts, "_run", return_value=""),
                  mock.patch.object(tts, "WIN", False), mock.patch.object(tts, "MAC", False)):
            p.start()
            self.addCleanup(p.stop)

    def test_speak_runs_engine_with_text_on_stdin(self):
        self.assertTrue(tts.speak("Hello there", wait=True))
        self.assertEqual(FakeProc.made[0].argv[0], "espeak-ng")
        self.assertEqual(FakeProc.made[0].stdin_data, b"Hello there")

    def test_engine_gets_utf8_stdin_environment(self):
        tts.speak("Namaste, caf\u00e9", wait=True)
        self.assertEqual(FakeProc.made[0].kw["env"]["PYTHONUTF8"], "1")
        self.assertIn("UTF8Encoding", tts._sapi_script())

    def test_stop_terminates_running_process(self):
        p = FakeProc(["x"])
        tts._current.append(p)
        tts.stop()
        self.assertTrue(p.terminated)

    def test_with_talkback_there_is_one_speak_path(self):
        tb = mock.Mock()
        tb.read_aloud.return_value = True
        tts.BACKEND = tb
        self.assertTrue(tts.speak("Hello there"))
        tb.read_aloud.assert_called_once()
        self.assertEqual(FakeProc.made, [])  # the system program did not run too
        tb.read_aloud.return_value = False   # Talkback cannot speak: the system program is the fallback
        self.assertTrue(tts.speak("Hello there", wait=True))
        self.assertEqual(FakeProc.made[0].argv[0], "espeak-ng")

    def test_stop_stops_talkback_too(self):
        tb = mock.Mock()
        tts.BACKEND = tb
        tts.stop()
        tb.stop.assert_called_once()

    def test_read_selected(self):
        with mock.patch.object(tts, "selected_text", return_value=("some words", "selection")):
            self.assertEqual(tts.read_selected(), "Reading the selected text")
        with mock.patch.object(tts, "selected_text", return_value=("  ", "")):
            self.assertEqual(tts.read_selected(), "Nothing selected to read")


class Selection(Sandbox):
    def test_linux_wayland_prefers_primary_selection(self):
        calls = []

        def fake(argv, timeout=8, text_in=None):
            calls.append(argv)
            return "picked" if "-p" in argv else "clip"

        with mock.patch.object(tts, "WIN", False), mock.patch.object(tts, "MAC", False), \
                mock.patch.object(tts, "have", lambda t: t == "wl-paste"), mock.patch.object(tts, "_run", fake), \
                mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}):
            self.assertEqual(tts.selected_text(), ("picked", "selection"))

    def test_linux_falls_back_to_clipboard(self):
        with mock.patch.object(tts, "WIN", False), mock.patch.object(tts, "MAC", False), \
                mock.patch.object(tts, "have", lambda t: t == "xclip"), \
                mock.patch.object(tts, "_run", lambda argv, timeout=8, text_in=None: "" if "primary" in argv else "from clipboard"), \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WAYLAND_DISPLAY", None)
            self.assertEqual(tts.selected_text(), ("from clipboard", "clipboard"))

    def test_windows_copies_with_ctrl_c_and_restores_clipboard(self):
        board = {"v": "old clipboard"}
        fake_win = types.SimpleNamespace(clipboard_get=lambda: board["v"], clipboard_set=lambda t: board.update(v=t))
        keys = []
        user32 = types.SimpleNamespace(keybd_event=lambda vk, scan, flags, extra: (keys.append((vk, flags)),
                                                                                  board.update(v="highlighted") if (vk, flags) == (0x43, 0) else None))
        fake_ctypes = types.SimpleNamespace(windll=types.SimpleNamespace(user32=user32))
        with mock.patch.dict(sys.modules, {"winsys": fake_win, "ctypes": fake_ctypes}), mock.patch.object(tts, "WIN", True), \
                mock.patch.object(tts.time, "sleep", lambda s: None):
            self.assertEqual(tts.selected_text(), ("highlighted", "selection"))
        self.assertEqual(board["v"], "old clipboard")
        self.assertEqual(keys, [(0x11, 0), (0x43, 0), (0x43, 2), (0x11, 2)])

    def test_windows_nothing_selected_uses_clipboard(self):
        board = {"v": "kept"}
        fake_win = types.SimpleNamespace(clipboard_get=lambda: board["v"], clipboard_set=lambda t: board.update(v=t))
        fake_ctypes = types.SimpleNamespace(windll=types.SimpleNamespace(user32=types.SimpleNamespace(keybd_event=lambda *a: None)))
        with mock.patch.dict(sys.modules, {"winsys": fake_win, "ctypes": fake_ctypes}), mock.patch.object(tts, "WIN", True), \
                mock.patch.object(tts.time, "sleep", lambda s: None):
            self.assertEqual(tts.selected_text(), ("kept", "clipboard"))


class Commands(Sandbox):
    def test_phrases(self):
        cases = {
            "read the selected text aloud": {"do": "tts", "what": "read"},
            "read selected text aloud": {"do": "tts", "what": "read"},
            "read to me": {"do": "tts", "what": "read"},
            "mute replies": {"do": "tts", "what": "replies", "on": False},
            "unmute the replies": {"do": "tts", "what": "replies", "on": True},
            "turn on the voice": {"do": "tts", "what": "replies", "on": True},
        }
        for text, want in cases.items():
            self.assertEqual(quick.match(text)[1], want, text)

    def test_bare_read_aloud_stays_with_accessibility(self):
        # "read aloud" (no selection named) turns on answers read aloud, owned by accessibility.py before voice output
        self.assertEqual(quick.match("read aloud")[1], {"do": "a11y", "op": "autoread", "on": True})
        # "stop talking", "talk to me" and "speak faster" are Talkback's (nimbusd.talk_command), not a quick rule
        self.assertEqual(quick.match("stop talking")[1], {"do": "a11y", "op": "stop"})
        for t in ("talk to me", "speak faster"):
            m = quick.match(t)
            self.assertFalse(m and m[1].get("do") == "tts", t)

    def test_existing_mute_commands_unchanged(self):
        self.assertIsNone(quick.match("mute"))
        self.assertEqual(quick.match("mute the mic")[1]["do"], "mic")

    def test_run_changes_settings(self):
        self.assertEqual(quick.voice_output({"what": "replies", "on": True}), "Replies will be spoken")
        self.assertTrue(tts.load()["replies"])
        self.assertEqual(quick.voice_output({"what": "replies", "on": False}), "Replies muted")
        self.assertFalse(tts.load()["replies"])
        self.assertEqual(quick.voice_output({"what": "rate", "up": True}), "Speaking at 1.15x")
        for _ in range(20):
            quick.voice_output({"what": "rate", "up": False})
        self.assertEqual(tts.load()["rate"], 0.5)


if __name__ == "__main__":
    unittest.main()
