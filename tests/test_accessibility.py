import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import accessibility as a11y  # noqa: E402
import quick  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402


class FakeProc:
    def __init__(self):
        self.terminated = False

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True


class Settings(unittest.TestCase):
    def test_sanitize_clamps_and_rejects_junk(self):
        s = a11y.sanitize({"text_scale": 9, "tts_rate": 0.01, "high_contrast": "yes", "read_answers": True})
        self.assertEqual(s["text_scale"], 2.0)
        self.assertEqual(s["tts_rate"], 0.5)
        self.assertFalse(s["high_contrast"])  # only a real true counts
        self.assertTrue(s["read_answers"])
        self.assertEqual(a11y.sanitize("garbage"), a11y.DEFAULTS)
        self.assertEqual(a11y.sanitize({"text_scale": "big"})["text_scale"], 1.0)

    def test_save_load_roundtrip_and_private_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "nimbus", "a11y.json")
            a11y.save({"text_scale": 1.5, "high_contrast": True}, p)
            self.assertEqual(a11y.load(p)["text_scale"], 1.5)
            self.assertTrue(a11y.load(p)["high_contrast"])
            if os.name != "nt":
                assert_mode(self, p, 0o600)
            Path(p).write_text("{broken", encoding="utf-8")
            self.assertEqual(a11y.load(p), a11y.DEFAULTS)
            self.assertEqual(a11y.load(os.path.join(d, "missing.json")), a11y.DEFAULTS)


class Contrast(unittest.TestCase):
    def test_high_contrast_meets_aaa_on_every_surface(self):
        hc = a11y.HIGH_CONTRAST
        bg = hc["glassHi"]
        for name in ("ink", "dim", "cyan", "violet", "danger", "hairline"):
            self.assertGreaterEqual(a11y.contrast_ratio(hc[name], bg), 7.0, name)

    def test_normal_text_is_still_readable(self):
        self.assertGreaterEqual(a11y.contrast_ratio(a11y.NORMAL["ink"], a11y.NORMAL["glassHi"]), 7.0)

    def test_palette_follows_setting(self):
        self.assertEqual(a11y.palette({"high_contrast": True})["ink"], "#ffffff")
        self.assertEqual(a11y.palette({})["cyan"], a11y.NORMAL["cyan"])

    def test_qml_palettes_match_python(self):
        """The QML bars hard-code the high-contrast colours; they must not drift from this module."""
        root = Path(__file__).resolve().parent.parent
        for qml in (root / "shell" / "shell.qml", root / "windows" / "bar.qml"):
            text = qml.read_text(encoding="utf-8")
            for name, col in a11y.HIGH_CONTRAST.items():
                self.assertIn(f'{name}: hc ? "{col}"', text, f"{qml.name} {name}")


class Commands(unittest.TestCase):
    def test_phrases(self):
        P = a11y.parse_command
        self.assertEqual(P("larger text"), {"op": "text_step", "dir": 1})
        self.assertEqual(P("make the text bigger"), {"op": "text_step", "dir": 1})
        self.assertEqual(P("smaller text"), {"op": "text_step", "dir": -1})
        self.assertEqual(P("normal text size"), {"op": "text_set", "value": 1.0})
        self.assertEqual(P("text size to 150 percent"), {"op": "text_set", "value": 1.5})
        self.assertEqual(P("high contrast"), {"op": "contrast", "on": True})
        self.assertEqual(P("turn off high contrast"), {"op": "contrast", "on": False})
        self.assertEqual(P("high contrast mode off"), {"op": "contrast", "on": False})
        self.assertEqual(P("speak slower"), {"op": "rate_step", "dir": -1})
        self.assertEqual(P("speak faster"), {"op": "rate_step", "dir": 1})
        self.assertEqual(P("set speech speed to 70%"), {"op": "rate_set", "value": 0.7})
        self.assertEqual(P("read that aloud"), {"op": "read"})
        self.assertEqual(P("read the bar"), {"op": "read"})
        for t in ("read this", "read it", "read the screen", "read this page to me"):  # about the page or file, not Nimbus' answer
            self.assertIsNone(P(t), t)
        self.assertEqual(P("stop reading"), {"op": "stop"})
        self.assertEqual(P("read aloud on"), {"op": "autoread", "on": True})
        self.assertEqual(P("turn off read aloud"), {"op": "autoread", "on": False})

    def test_does_not_steal_other_commands(self):
        for t in ("open spotify", "read notes", "what's the weather", "set a timer for 5 minutes", "play slower music",
                  "read my email", "turn the volume down", "make a note text size matters", ""):
            self.assertIsNone(a11y.parse_command(t), t)

    def test_quick_match_routes_here(self):
        label, args = quick.match("Hey Nimbus, larger text please")
        self.assertEqual((label, args["do"], args["op"]), ("Accessibility", "a11y", "text_step"))


class Speaking(unittest.TestCase):
    def which(self, *have):
        return lambda exe: f"/bin/{exe}" if exe in have else None

    def test_linux_prefers_espeak_and_uses_double_dash(self):
        argv, env = a11y.speak_command("-rm -rf; hello", 0.7, "linux", self.which("espeak-ng", "spd-say"))
        self.assertEqual(argv[0], "espeak-ng")
        self.assertEqual(argv[-2:], ["--", "-rm -rf; hello"])  # text is one argument, never parsed as an option
        self.assertEqual(argv[argv.index("-s") + 1], str(int(175 * 0.7)))

    def test_linux_falls_back_to_speech_dispatcher(self):
        argv, _ = a11y.speak_command("hi", 0.55, "linux", self.which("spd-say"))
        self.assertEqual(argv[0], "spd-say")
        self.assertEqual(argv[argv.index("-r") + 1], "-45")

    def test_no_engine_means_none(self):
        self.assertIsNone(a11y.speak_command("hi", 1.0, "linux", self.which()))
        self.assertIsNone(a11y.speak_command("hi", 1.0, "darwin", self.which()))

    def test_macos_say(self):
        argv, _ = a11y.speak_command("hi", 1.0, "darwin", self.which("say"))
        self.assertEqual(argv[:3], ["say", "-r", "175"])

    def test_windows_sapi_text_goes_in_env_not_the_script(self):
        evil = "'; Remove-Item C:\\ -Recurse; '"
        argv, env = a11y.speak_command(evil, 0.5, "win32", self.which("powershell"))
        self.assertTrue(argv[0].endswith("powershell"))
        self.assertNotIn(evil, " ".join(argv))
        self.assertEqual(env["NIMBUS_TTS_TEXT"], evil)
        self.assertEqual(env["NIMBUS_TTS_RATE"], "-10")

    def test_sapi_rate_mapping(self):
        self.assertEqual([a11y.sapi_rate(x) for x in (0.5, 0.75, 1.0, 1.5)], [-10, -5, 0, 5])

    def test_speaker_replaces_and_stops(self):
        procs = []

        def popen(argv, **kw):
            p = FakeProc()
            procs.append((argv, kw, p))
            return p
        sp = a11y.Speaker(lambda: {"tts_rate": 0.8}, popen, "linux", self.which("espeak-ng"))
        self.assertTrue(sp.speak("first"))
        self.assertTrue(sp.speak("second"))
        self.assertTrue(procs[0][2].terminated)       # the old voice was cut off
        self.assertFalse(procs[1][2].terminated)
        self.assertEqual(procs[1][0][procs[1][0].index("-s") + 1], "140")  # saved rate 0.8 was used
        self.assertTrue(sp.stop())
        self.assertTrue(procs[1][2].terminated)
        self.assertFalse(sp.stop())

    def test_speaker_without_engine_or_text(self):
        sp = a11y.Speaker(lambda: {}, lambda *a, **k: self.fail("must not start"), "linux", self.which())
        self.assertFalse(sp.speak("hello"))
        self.assertFalse(a11y.Speaker(lambda: {}, None, "linux", self.which("espeak")).speak("   "))

    def test_clean_for_speech(self):
        t = a11y.clean_for_speech("**Done** see https://x.io/a?b=1 ```rm -rf /``` now\x07")
        self.assertNotIn("http", t)
        self.assertNotIn("rm -rf", t)
        self.assertNotIn("\x07", t)
        long = ("Sentence number one. " * 200)
        out = a11y.clean_for_speech(long)
        self.assertLessEqual(len(out), a11y.MAX_SPOKEN)
        self.assertTrue(out.endswith("."))


class Applying(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "a11y.json")
        self.events = []
        self.speaker = a11y.Speaker(lambda: a11y.load(self.path), lambda *a, **k: FakeProc(), "linux",
                                    lambda e: "/bin/espeak-ng" if e == "espeak-ng" else None)
        a11y.LAST.update(say="", card="")

    def tearDown(self):
        self.dir.cleanup()

    def emit(self, ev, data):
        self.events.append((ev, data))

    def do(self, **a):
        return a11y.apply(a, self.emit, self.speaker, self.path)

    def test_text_steps_stop_at_the_ends_and_are_saved(self):
        for _ in range(6):
            r = self.do(op="text_step", dir=1)
        self.assertEqual(a11y.load(self.path)["text_scale"], 2.0)
        self.assertIn("largest", r["say"])
        self.assertEqual(self.events[-1][0], "a11y")
        self.assertEqual(self.events[-1][1]["text_scale"], 2.0)
        for _ in range(6):
            r = self.do(op="text_step", dir=-1)
        self.assertEqual(a11y.load(self.path)["text_scale"], 1.0)

    def test_contrast_event_carries_palette(self):
        self.do(op="contrast", on=True)
        ev, data = self.events[-1]
        self.assertTrue(data["high_contrast"])
        self.assertEqual(data["palette"]["ink"], "#ffffff")
        self.do(op="contrast_toggle")
        self.assertFalse(a11y.load(self.path)["high_contrast"])

    def test_slower_speech_steps_and_floors(self):
        for _ in range(10):
            self.do(op="rate_step", dir=-1)
        self.assertEqual(a11y.load(self.path)["tts_rate"], 0.5)

    def test_read_speaks_what_the_bar_shows(self):
        a11y.on_event("say", "It's 3:40 PM", {}, self.speaker)
        a11y.on_event("card", {"type": "info", "title": "3:40 PM", "text": "Friday, 19 December"}, {}, self.speaker)
        self.assertEqual(a11y.screen_text(), "It's 3:40 PM. 3:40 PM. Friday, 19 December")
        r = self.do(op="read")
        self.assertEqual(r["say"], "")
        self.assertIsNotNone(self.speaker._proc)

    def test_read_with_nothing_or_no_engine(self):
        self.assertIn("nothing", self.do(op="read")["say"])
        a11y.on_event("say", "hello", {}, self.speaker)
        mute = a11y.Speaker(lambda: {}, None, "linux", lambda e: None)
        with self.assertRaises(RuntimeError):
            a11y.apply({"op": "read"}, self.emit, mute, self.path)

    def test_autoread_refuses_without_engine_and_keeps_setting_off(self):
        mute = a11y.Speaker(lambda: {}, None, "linux", lambda e: None)
        with self.assertRaises(RuntimeError):
            a11y.apply({"op": "autoread", "on": True}, self.emit, mute, self.path)
        self.assertFalse(a11y.load(self.path)["read_answers"])

    def test_answers_are_read_only_when_switched_on(self):
        a11y.on_event("say", "quiet", {"read_answers": False}, self.speaker)
        self.assertIsNone(self.speaker._proc)
        a11y.on_event("say", "loud", {"read_answers": True, "tts_rate": 1.0}, self.speaker)
        self.assertIsNotNone(self.speaker._proc)

    def test_cancelled_card_clears_screen_text(self):
        a11y.on_event("card", {"type": "timer", "label": "Tea"}, {}, self.speaker)
        a11y.on_event("card", {"type": "cancelled"}, {}, self.speaker)
        self.assertEqual(a11y.screen_text(), "")

    def test_unknown_op(self):
        with self.assertRaises(ValueError):
            self.do(op="nope")

    def test_describe_card(self):
        self.assertEqual(a11y.describe_card({"type": "notes", "items": ["a", "b"]}), "a. b")
        self.assertEqual(a11y.describe_card(None), "")


class DaemonWiring(unittest.TestCase):
    def test_daemon_has_the_hooks(self):
        src = (Path(__file__).resolve().parent.parent / "nimbusd.py").read_text(encoding="utf-8")
        self.assertIn("accessibility.on_event(ev, data)", src)
        self.assertIn('cmd == "a11y"', src)
        self.assertIn("accessibility.SPEAKER.stop()", src)


if __name__ == "__main__":
    unittest.main()
