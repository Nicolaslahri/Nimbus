"""Settings > Voice, daemon side: the engines and voices Talkback really has, the system engines (eSpeak, Piper, SAPI),
the voice download, and the page's commands. Nothing is installed, downloaded or played: the machine is faked."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # run as a script too
import io
import json
import struct
import time
import unittest
import wave
from types import SimpleNamespace
from unittest import mock

from voice.talkback import engines, page, system, wiring
from voice.talkback.core import Audio, EngineUnavailable, VOICES, get_voice
from tests.test_talkback_wiring import Rig, until


def machine(kokoro=(False, False), kinds=(), voices=None, hub=True, pocket=False):
    """Patch what describe() looks at so it sees exactly this computer."""
    state = {"installed": kokoro[0], "downloaded": kokoro[1], "hub": hub}
    ps = [mock.patch.object(page, "kokoro_state", return_value=state),
          mock.patch.object(system, "available_kinds", return_value=list(kinds)),
          mock.patch.object(system, "voice_names", side_effect=lambda k: list((voices or {}).get(k, []))),
          mock.patch.object(page, "_has", side_effect=lambda m: pocket if m == "pocket_tts" else hub)]

    class Ctx:
        def __enter__(self):
            for p in ps:
                p.start()

        def __exit__(self, *a):
            for p in ps:
                p.stop()
    return Ctx()


def describe(raw=None, **kw):
    with machine(**kw):
        return page.describe(raw or {})


class PageDescribe(unittest.TestCase):
    def test_nothing_installed(self):
        d = describe()
        self.assertEqual(d["active"], "")
        self.assertFalse(d["download"]["needed"])
        self.assertEqual(d["voices"], [])
        self.assertIn("pip install kokoro", d["hint"])
        self.assertFalse(any(e["available"] for e in d["engines"]))

    def test_voices_on_disk_but_package_missing_names_the_package(self):
        d = describe(kokoro=(False, True))
        self.assertEqual(d["active"], "")
        self.assertIn("kokoro Python package is missing", d["hint"])

    def test_kokoro_installed_but_model_missing_means_download_not_warning(self):
        d = describe(kokoro=(True, False))
        self.assertEqual(d["active"], "")                    # nothing can speak yet ...
        self.assertTrue(d["download"]["needed"])             # ... and the page offers the download instead of the warning
        self.assertEqual(d["download"]["mb"], 350)
        self.assertIn("Download", d["hint"])
        self.assertEqual([v["id"] for v in d["voices"]][:2], ["atlas", "sterling"])   # the voices it will have

    def test_kokoro_ready(self):
        d = describe(kokoro=(True, True))
        self.assertEqual(d["active"], "kokoro")
        self.assertFalse(d["download"]["needed"])
        self.assertEqual([v["id"] for v in d["voices"]], ["atlas", "sterling", "isla", "aria", "meera", "arjun"])
        self.assertEqual(d["hint"], "")

    def test_system_engine_alone_speaks_and_lists_its_voices(self):
        d = describe(kinds=["espeak"], voices={"espeak": ["en-gb", "en-us", "hi"]})
        self.assertEqual(d["active"], "system")
        self.assertEqual([v["id"] for v in d["voices"]], ["en-gb", "en-us", "hi"])
        self.assertEqual(d["voice"], "en-gb")
        self.assertTrue(next(e for e in d["engines"] if e["id"] == "system")["available"])
        self.assertIn("eSpeak", next(e for e in d["engines"] if e["id"] == "system")["name"])

    def test_system_is_the_last_choice_of_automatic(self):
        d = describe(kokoro=(True, True), kinds=["espeak"], voices={"espeak": ["en"]})
        self.assertEqual(d["active"], "kokoro")
        d = describe(kokoro=(True, False), kinds=["espeak"], voices={"espeak": ["en"]})
        self.assertEqual(d["active"], "system")              # speaks meanwhile ...
        self.assertTrue(d["download"]["needed"])             # ... and the better voices are still on offer

    def test_chosen_system_voice_is_kept_when_it_exists(self):
        d = describe({"engine": "system", "system_voice": "hi"}, kinds=["espeak"], voices={"espeak": ["en", "hi"]})
        self.assertEqual(d["voice"], "hi")
        d = describe({"engine": "system", "system_voice": "gone"}, kinds=["espeak"], voices={"espeak": ["en-gb", "hi"]})
        self.assertEqual(d["voice"], "en-gb")

    def test_a_chosen_engine_that_is_missing_says_so(self):
        d = describe({"engine": "pocket"})
        self.assertEqual(d["active"], "")
        self.assertIn("Pocket", d["hint"])
        d = describe({"engine": "system"})
        self.assertIn("espeak-ng", d["hint"])

    def test_replies_speed_and_volume_come_from_the_config(self):
        d = describe({"enabled": True, "speed": 1.4, "voice": "isla", "volume": 0.5}, kokoro=(True, True))
        self.assertEqual((d["replies"], d["rate"], d["voice"], d["volume"]), (True, 1.4, "isla", 0.5))

    def test_online_engines_only_listed_when_enabled(self):
        self.assertNotIn("edge", [e["id"] for e in describe()["engines"]])
        d = describe({"online": {"edge": True}})
        e = next(e for e in d["engines"] if e["id"] == "edge")
        self.assertTrue(e["online"])

    def test_the_event_is_plain_json(self):
        json.dumps(describe(kokoro=(True, True)))


class SystemEngines(unittest.TestCase):
    def wav(self, rate=22050, n=2205, ch=1):
        b = io.BytesIO()
        with wave.open(b, "wb") as w:
            w.setnchannels(ch)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(struct.pack("<h", 1000) * n * ch)
        return b.getvalue()

    def test_parse_espeak_voice_table(self):
        out = ("Pty Language       Age/Gender VoiceName          File                 Other Languages\n"
               " 5  en-gb          --/M      English_(Great_Britain) gmw/en-GB\n"
               " 2  hi             --/M      Hindi              sit/hi\n")
        self.assertEqual(system.parse_espeak_voices(out), ["en-gb", "hi"])

    def test_wav_becomes_mono_audio(self):
        a = system._wav_audio(self.wav(ch=2))
        self.assertEqual((a.rate, len(a.pcm)), (22050, 2205 * 2))
        self.assertIsNone(system._wav_audio(b"not a wav"))

    def test_sapi_rate_scale(self):
        self.assertEqual((system.sapi_rate(1.0), system.sapi_rate(2.0), system.sapi_rate(0.5)), (0, 10, -10))

    def test_availability_needs_the_program_and_for_piper_a_voice(self):
        with mock.patch.object(system, "have", side_effect=lambda t: t == "piper"), \
                mock.patch.object(system, "piper_models", return_value={}), mock.patch.object(system, "WIN", False):
            self.assertEqual(system.available_kinds(), [])
        with mock.patch.object(system, "have", side_effect=lambda t: t in ("piper", "espeak-ng")), \
                mock.patch.object(system, "piper_models", return_value={"lessac": "/v/lessac.onnx"}), mock.patch.object(system, "WIN", False):
            self.assertEqual(system.available_kinds(), ["piper", "espeak"])
            self.assertEqual(system.pick_kind(""), "piper")
            self.assertEqual(system.pick_kind("espeak"), "espeak")
            self.assertEqual(system.pick_kind("sapi"), "piper")

    def fake_popen(self, out, record):
        class P:
            def __init__(s, argv, **kw):
                record.append((argv, kw))
                s.stdin = io.BytesIO()
                s.stdin.close = lambda: None
                s.stdout = io.BytesIO(out)
                s.returncode = 0

            def wait(s, timeout=None):
                return 0

            def terminate(s):
                pass
        return P

    def test_espeak_line_is_synthesised_from_stdin_and_speed(self):
        calls = []
        with mock.patch.object(system, "have", side_effect=lambda t: t == "espeak-ng"), mock.patch.object(system, "WIN", False), \
                mock.patch.object(system, "voice_names", return_value=["en-gb", "hi"]), \
                mock.patch.object(system.subprocess, "Popen", self.fake_popen(self.wav(), calls)):
            e = system.SystemEngine("espeak", "hi")
            e.warmup()
            out = list(e.stream("Hello there", get_voice("atlas"), 1.2))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].rate, 22050)
        argv = calls[0][0]
        self.assertEqual(argv[0], "espeak-ng")
        self.assertIn("--stdout", argv)
        self.assertEqual(argv[argv.index("-v") + 1], "hi")
        self.assertEqual(argv[argv.index("-s") + 1], str(round(170 * 1.2)))
        self.assertNotIn("Hello there", argv)                         # the text never rides on the command line

    def test_unknown_system_voice_falls_back_to_the_default(self):
        calls = []
        with mock.patch.object(system, "have", side_effect=lambda t: t == "espeak-ng"), mock.patch.object(system, "WIN", False), \
                mock.patch.object(system, "voice_names", return_value=["en-gb", "en-us"]), \
                mock.patch.object(system.subprocess, "Popen", self.fake_popen(self.wav(), calls)):
            e = system.SystemEngine("espeak", "klingon")
            list(e.stream("Hi", get_voice("atlas"), 1.0))
        argv = calls[0][0]
        self.assertEqual(argv[argv.index("-v") + 1], "en-gb")

    def test_piper_streams_raw_audio_at_the_models_rate(self):
        import tempfile
        from pathlib import Path
        calls = []
        with tempfile.TemporaryDirectory() as d:
            model = Path(d) / "amy.onnx"
            model.write_bytes(b"x")
            Path(str(model) + ".json").write_text(json.dumps({"audio": {"sample_rate": 16000}}))
            raw = b"\x01\x00" * 20000
            with mock.patch.object(system, "have", side_effect=lambda t: t == "piper"), mock.patch.object(system, "WIN", False), \
                    mock.patch.object(system, "piper_models", return_value={"amy": str(model)}), \
                    mock.patch.object(system, "voice_names", return_value=["amy"]), \
                    mock.patch.object(system.subprocess, "Popen", self.fake_popen(raw, calls)):
                e = system.SystemEngine("piper", "amy")
                out = list(e.stream("Hello", get_voice("atlas"), 2.0))
        self.assertEqual({a.rate for a in out}, {16000})
        self.assertEqual(sum(len(a.pcm) for a in out), len(raw))
        argv = calls[0][0]
        self.assertEqual(argv[argv.index("--length_scale") + 1], "0.5")
        self.assertIn("--output_raw", argv)

    def test_a_cancelled_line_yields_nothing(self):
        with mock.patch.object(system, "have", side_effect=lambda t: t == "espeak-ng"), mock.patch.object(system, "WIN", False):
            e = system.SystemEngine("espeak")
            e._cancelled = True
            e.warmup()
            with self.assertRaises(system._Cancelled):
                e._start(["x"], "t")

    def test_no_system_engine_is_a_clear_error(self):
        with mock.patch.object(system, "available_kinds", return_value=[]):
            with self.assertRaises(EngineUnavailable) as c:
                system.SystemEngine().warmup()
        self.assertIn("espeak-ng", str(c.exception))


class ResolveEngine(unittest.TestCase):
    def test_automatic_uses_a_system_engine_when_nothing_else_can(self):
        with mock.patch.object(engines.KokoroEngine, "available", return_value=False), \
                mock.patch.object(engines, "find_worker_python", return_value=None), \
                mock.patch.object(engines.PocketEngine, "available", return_value=False), \
                mock.patch.object(system, "available_kinds", return_value=["espeak"]):
            e = engines.resolve_engine("auto")
        self.assertEqual(e.name, "system")

    def test_automatic_never_starts_the_big_download_by_itself(self):
        with mock.patch.object(engines.KokoroEngine, "available", return_value=True), \
                mock.patch.object(engines.KokoroEngine, "is_downloaded", return_value=False), \
                mock.patch.object(engines.PocketEngine, "available", return_value=False), \
                mock.patch.object(system, "available_kinds", return_value=[]):
            with self.assertRaises(EngineUnavailable) as c:
                engines.resolve_engine("auto")
        self.assertIn("Settings > Voice", str(c.exception))

    def test_downloaded_kokoro_wins_over_a_system_engine(self):
        with mock.patch.object(engines.KokoroEngine, "available", return_value=True), \
                mock.patch.object(engines.KokoroEngine, "is_downloaded", return_value=True), \
                mock.patch.object(engines, "pick_device", return_value="cpu"), \
                mock.patch.object(engines.PocketEngine, "available", return_value=False), \
                mock.patch.object(system, "available_kinds", return_value=["espeak"]):
            self.assertEqual(engines.resolve_engine("auto").name, "kokoro")

    def test_explicit_system_choice_and_the_factory_pass_the_voice_on(self):
        with mock.patch.object(system, "available_kinds", return_value=["espeak"]):
            e = engines.resolve_engine("system", system_voice="hi")
            self.assertEqual((e.name, e.voice), ("system", "hi"))


class Controller(unittest.TestCase):
    def rig(self, tts=None, **kw):
        r = Rig(tts if tts is not None else {}, **kw)
        r.pages = lambda: [d for ev, d in r.events if ev == "tts"]
        return r

    def test_every_settings_change_pushes_the_page(self):
        r = self.rig()
        with machine(kokoro=(True, True)):
            r.tb.handle({"cmd": "tts_set", "changes": {"replies": True}})
            self.assertTrue(r.pages()[-1]["replies"])
            self.assertTrue(r.saved[-1]["enabled"])               # Speak replies is Talkback's own enabled switch
            r.tb.handle({"cmd": "tts_set", "changes": {"rate": 1.5}})
            self.assertEqual(r.pages()[-1]["rate"], 1.5)
            self.assertEqual(r.saved[-1]["speed"], 1.5)
            r.tb.handle({"cmd": "tts_set", "changes": {"voice": "isla"}})
            self.assertEqual(r.pages()[-1]["voice"], "isla")
            self.assertEqual(r.saved[-1]["voice"], "isla")
            r.tb.handle({"cmd": "tts_set", "changes": {"replies": False}})
            self.assertFalse(r.tb.enabled)

    def test_speed_is_kept_inside_the_engines_range(self):
        r = self.rig()
        with machine(kokoro=(True, True)):
            r.tb.handle({"cmd": "tts_set", "changes": {"rate": 9}})
        self.assertEqual(r.tb.cfg.speed, 2.0)

    def test_nonsense_changes_are_ignored(self):
        r = self.rig({"voice": "isla"})
        with machine(kokoro=(True, True)):
            r.tb.handle({"cmd": "tts_set", "changes": {"engine": "rm -rf", "rate": "fast", "replies": "yes", "voice": 5}})
            r.tb.handle({"cmd": "tts_set", "changes": None})
            r.tb.handle({"cmd": "tts_set"})
        self.assertEqual((r.tb.cfg.engine, r.tb.cfg.voice), ("auto", "isla"))
        self.assertFalse(r.tb.enabled)

    def test_a_system_voice_is_stored_apart_from_the_talkback_voice(self):
        r = self.rig({"voice": "isla"})
        with machine(kinds=["espeak"], voices={"espeak": ["en-gb", "hi"]}):
            r.tb.handle({"cmd": "tts_set", "changes": {"voice": "hi"}})
            self.assertEqual(r.saved[-1]["system_voice"], "hi")
            self.assertEqual(r.tb.cfg.voice, "isla")
            self.assertEqual(r.pages()[-1]["voice"], "hi")

    def test_choosing_another_engine_clears_the_old_engines_voice_and_rebuilds(self):
        r = self.rig({"enabled": True, "system_voice": "hi"})
        r.tb.on_emit("say", "Hello there.")
        self.assertTrue(until(lambda: r.engine.texts))
        built = r.tb._q
        with machine(kinds=["espeak"], voices={"espeak": ["en"]}, kokoro=(True, True)):
            r.tb.handle({"cmd": "tts_set", "changes": {"engine": "system"}})
        self.assertEqual(r.saved[-1]["system_voice"], "")
        self.assertIsNot(r.tb._q, built)                         # the next line builds the new engine

    def test_preview_speaks_even_with_replies_off(self):
        r = self.rig()
        self.assertFalse(r.tb.enabled)
        r.tb.handle({"cmd": "tts_preview", "voice": "isla", "text": "Hi, this is how Nimbus sounds."})
        self.assertTrue(until(lambda: r.engine.texts))
        self.assertEqual(r.engine.calls[0][1], "isla")
        self.assertEqual(r.states("preview")[0], "isla")

    def test_tts_get_sends_the_page(self):
        r = self.rig()
        with machine(kokoro=(True, False)):
            r.tb.handle({"cmd": "tts_get"})
        self.assertTrue(r.pages()[-1]["download"]["needed"])

    def test_engine_error_reaches_the_page_as_a_line(self):
        def missing(cfg, raw, tap):
            raise EngineUnavailable("the voices are not downloaded yet: open Settings > Voice and choose Download voices")
        r = self.rig({}, factory=missing)
        r.tb.handle({"cmd": "tts_preview", "voice": "atlas", "text": ""})
        self.assertTrue(until(lambda: r.tb._unavailable))
        self.assertTrue(until(lambda: [d for ev, d in r.events if ev == "tts_msg"]))
        self.assertIn("Download voices", [d for ev, d in r.events if ev == "tts_msg"][0]["text"])

    # -- the download

    def test_download_reports_progress_and_clears_the_need(self):
        r = self.rig({"enabled": True})
        state = {"downloaded": False}

        def fake_download(progress, voices=None):
            for p in (0, 40, 95, 100):
                progress("Downloading voice engine", p)
            state["downloaded"] = True
        with mock.patch.object(page, "download_voices", side_effect=fake_download), \
                mock.patch.object(page, "kokoro_state", side_effect=lambda: {"installed": True, "downloaded": state["downloaded"], "hub": True}), \
                mock.patch.object(system, "available_kinds", return_value=[]), mock.patch.object(page, "_has", return_value=True):
            r.tb._unavailable = "the voices are not downloaded yet"
            r.tb.handle({"cmd": "tts_download"})
            self.assertTrue(until(lambda: r.pages() and r.pages()[-1]["download"]["state"] == "done"))
            percents = [p["download"]["percent"] for p in r.pages() if p["download"]["state"] == "running"]
            self.assertIn(40, percents)
            last = r.pages()[-1]
            self.assertFalse(last["download"]["needed"])
            self.assertEqual(last["active"], "kokoro")
            self.assertEqual(r.tb._unavailable, "")             # speech may be tried again now

    def test_download_failure_is_shown_and_can_be_retried(self):
        r = self.rig()
        with mock.patch.object(page, "download_voices", side_effect=EngineUnavailable("download failed for kokoro-v1_0.pth: offline")), \
                mock.patch.object(page, "kokoro_state", return_value={"installed": True, "downloaded": False, "hub": True}), \
                mock.patch.object(system, "available_kinds", return_value=[]), mock.patch.object(page, "_has", return_value=True):
            r.tb.handle({"cmd": "tts_download"})
            self.assertTrue(until(lambda: r.pages() and r.pages()[-1]["download"]["state"] == "error"))
            self.assertIn("offline", r.pages()[-1]["download"]["error"])
            self.assertTrue(r.pages()[-1]["download"]["needed"])
            r.tb.handle({"cmd": "tts_download"})                  # "Try again"
            self.assertTrue(until(lambda: len([p for p in r.pages() if p["download"]["state"] == "error"]) >= 2))

    def test_a_second_download_click_does_not_start_another(self):
        r = self.rig()
        gate, started = __import__("threading").Event(), []

        def slow(progress, voices=None):
            started.append(1)
            gate.wait(2)
        with mock.patch.object(page, "download_voices", side_effect=slow), \
                mock.patch.object(page, "kokoro_state", return_value={"installed": True, "downloaded": False, "hub": True}), \
                mock.patch.object(system, "available_kinds", return_value=[]), mock.patch.object(page, "_has", return_value=True):
            r.tb.handle({"cmd": "tts_download"})
            r.tb.handle({"cmd": "tts_download"})
            self.assertTrue(until(lambda: started))
            time.sleep(0.05)
            gate.set()
            self.assertTrue(until(lambda: r.pages()[-1]["download"]["state"] == "done"))
        self.assertEqual(len(started), 1)

    def test_download_fetches_from_the_official_kokoro_repo(self):
        fetched = []
        with mock.patch.object(engines, "hf_fetch", side_effect=lambda repo, f, *a: fetched.append((repo, f))):
            page.download_voices(lambda s, p: None)
        self.assertEqual({r for r, _ in fetched}, {"hexgrad/Kokoro-82M"})
        names = [f for _, f in fetched]
        self.assertIn("kokoro-v1_0.pth", names)
        self.assertIn("voices/bm_george.pt", names)               # Atlas
        self.assertIn("voices/hf_alpha.pt", names)                # Meera
        self.assertIn("config.json", names)

    def test_download_is_not_started_after_close(self):
        r = self.rig()
        r.tb.close()
        r.tb.handle({"cmd": "tts_download"})
        self.assertEqual(r.tb._dl["state"], "idle")


class DaemonCommands(unittest.TestCase):
    def test_daemon_routes_the_page_commands_to_talkback(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "nimbusd.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('cmd in ("tts_config", "tts_preview", "tts_get", "tts_set", "tts_download")', src)
        self.assertIn('emit("tts", self.talkback.page())', src)

    def test_read_answers_stays_quiet_while_talkback_speaks(self):
        import accessibility
        spoken = []
        sp = SimpleNamespace(speak=lambda text, rate=None: spoken.append(text))
        accessibility.SUPERSEDED = lambda: True
        try:
            accessibility.on_event("say", "Hello", {"read_answers": True, "tts_rate": 1.0}, sp)
            self.assertEqual(spoken, [])
            accessibility.SUPERSEDED = lambda: False
            accessibility.on_event("say", "Hello", {"read_answers": True, "tts_rate": 1.0}, sp)
            self.assertEqual(spoken, ["Hello"])
        finally:
            accessibility.SUPERSEDED = None


if __name__ == "__main__":
    unittest.main()
