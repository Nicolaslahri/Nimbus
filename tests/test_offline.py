import json
import os
import shutil
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import offline  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402


class Hosts(unittest.TestCase):
    def test_private(self):
        for h in ("127.0.0.1", "localhost", "192.168.0.62", "10.1.2.3", "172.16.0.9", "[::1]", "nas.home", "box.local", "homeserver"):
            self.assertTrue(offline.is_private_host(h), h)
        for h in ("8.8.8.8", "api.openai.com", "openrouter.ai", ""):
            self.assertFalse(offline.is_private_host(h), h)

    def test_host_of(self):
        self.assertEqual(offline.host_of("http://192.168.0.62:8090/v1"), "192.168.0.62")
        self.assertEqual(offline.host_of("https://user@api.groq.com/openai/v1"), "api.groq.com")
        self.assertEqual(offline.host_of("http://[::1]:11434/v1"), "[::1]")


class Connectivity(unittest.TestCase):
    def test_hysteresis(self):
        up = [True]
        c = offline.Connectivity(probe=lambda: up[0])
        self.assertFalse(c.offline)
        up[0] = False
        self.assertFalse(c.check())   # one miss is not an outage
        self.assertFalse(c.offline)
        self.assertTrue(c.check())    # two in a row is
        self.assertTrue(c.offline)
        up[0] = True
        self.assertTrue(c.check())    # one good check is enough to come back
        self.assertFalse(c.offline)

    def test_probe_errors_count_as_down(self):
        def boom():
            raise RuntimeError("no route")
        c = offline.Connectivity(probe=boom, fails=1)
        self.assertTrue(c.check())
        self.assertTrue(c.offline)

    def test_modes(self):
        c = offline.Connectivity(probe=lambda: True, mode="on")
        self.assertTrue(c.offline)
        self.assertTrue(c.set_mode("auto") is True)
        self.assertFalse(c.offline)
        c2 = offline.Connectivity(probe=lambda: False, mode="off", fails=1)
        c2.check()
        self.assertFalse(c2.offline)  # "off": never switches
        self.assertEqual(offline.parse_mode(True), "on")
        self.assertEqual(offline.parse_mode("nonsense"), "auto")

    def test_tcp_probe_tries_each_address(self):
        calls = []

        def conn(addr, timeout):
            calls.append(addr)
            if addr[0] == "8.8.8.8":
                class Ctx:
                    def __enter__(s): return s
                    def __exit__(s, *a): return False
                return Ctx()
            raise OSError("down")
        with patch.object(offline.socket, "create_connection", conn):
            self.assertTrue(offline.tcp_probe())
        self.assertEqual([a[0] for a in calls], ["1.1.1.1", "8.8.8.8"])
        with patch.object(offline.socket, "create_connection", side_effect=OSError):
            self.assertFalse(offline.tcp_probe())


class Classify(unittest.TestCase):
    def test_needs_net(self):
        cases = {"what's the weather in Paris": "web", "send an email to Sam saying hi": "message",
                 "whatsapp mom I'm late": "message", "play lo-fi on spotify": "media", "open youtube": "media",
                 "download the latest ffmpeg": "download", "open https://example.com": "web",
                 "go to github.com": "web", "message Priya hello": "message"}
        for text, kind in cases.items():
            self.assertEqual(offline.classify(text), kind, text)

    def test_local_stuff_is_not_queued(self):
        for text in ("turn the volume to 30", "pause spotify", "set a timer for 5 minutes", "screenshot this window",
                     "close chrome", "what time is it", "move this window to desktop 2", "go offline",
                     "what's queued", "run queued"):
            self.assertIsNone(offline.classify(text), text)

    def test_mode_commands(self):
        self.assertEqual(offline.parse_mode_command("go offline"), "on")
        self.assertEqual(offline.parse_mode_command("Nimbus, offline mode on"), "on")
        self.assertEqual(offline.parse_mode_command("offline mode off"), "auto")
        self.assertEqual(offline.parse_mode_command("go online"), "auto")
        self.assertIsNone(offline.parse_mode_command("open the offline docs"))

    def test_queue_commands(self):
        self.assertEqual(offline.parse_queue_command("what's queued?"), ("list", None))
        self.assertEqual(offline.parse_queue_command("Nimbus, show the queue"), ("list", None))
        self.assertEqual(offline.parse_queue_command("run queued"), ("run", None))
        self.assertEqual(offline.parse_queue_command("run queued 2"), ("run", 2))
        self.assertEqual(offline.parse_queue_command("clear the queue"), ("clear", None))
        self.assertIsNone(offline.parse_queue_command("play the next song in the queue"))


class QueueFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "nimbus", "offline-queue.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_persist_and_owner_only(self):
        q = offline.Queue(self.path)
        a = q.add("weather in Paris", "web")
        self.assertEqual(q.add("Weather in paris", "web")["id"], a["id"])  # same request: not twice
        q.add("email Sam hi", "message")
        again = offline.Queue(self.path)
        self.assertEqual([i["text"] for i in again.items], ["weather in Paris", "email Sam hi"])
        if os.name == "posix":
            assert_mode(self, self.path, 0o600)

    def test_messages_wait_for_a_name(self):
        q = offline.Queue(self.path)
        q.add("email Sam hi", "message")
        self.assertIsNone(q.take())                   # "run queued" never sends a message by itself
        q.add("weather in Paris", "web")
        self.assertEqual(q.take()["text"], "weather in Paris")
        self.assertEqual(q.take(1)["text"], "email Sam hi")  # naming it is the user's yes
        self.assertEqual(len(q), 0)

    def test_cap_clear_and_corrupt_file(self):
        q = offline.Queue(self.path)
        for i in range(60):
            q.add(f"search the web for {i}", "web")
        self.assertEqual(len(q), offline.Queue.MAX)
        self.assertEqual(q.clear(), offline.Queue.MAX)
        Path(self.path).write_text("{not json", encoding="utf-8")
        self.assertEqual(len(offline.Queue(self.path)), 0)

    def test_describe_flags_messages(self):
        q = offline.Queue(self.path)
        q.add("email Sam hi", "message")
        self.assertIn("run queued 1", offline.describe_queue(q)[0])


class Models(unittest.TestCase):
    PROVS = [
        {"id": "key:groq#llama", "model": "llama", "url": "https://api.groq.com/openai/v1"},
        {"id": "srv:http://192.168.0.62:8090/v1#qwen", "model": "qwen", "url": "http://192.168.0.62:8090/v1", "name": "qwen · home"},
        {"id": "srv:http://127.0.0.1:11434/v1#phi", "model": "phi", "url": "http://127.0.0.1:11434/v1"},
    ]

    def test_is_local(self):
        self.assertTrue(offline.is_local_model("srv:http://192.168.0.62:8090/v1#qwen", self.PROVS))
        self.assertTrue(offline.is_local_model("srv:http://127.0.0.1:1234/v1#x", []))
        self.assertFalse(offline.is_local_model("key:groq#llama", self.PROVS))
        self.assertFalse(offline.is_local_model("claude-sonnet-5-5", self.PROVS))
        self.assertFalse(offline.is_local_model("cli:codex", self.PROVS))

    def test_pick(self):
        self.assertEqual(offline.pick_local_model(self.PROVS)["model"], "qwen")
        self.assertEqual(offline.pick_local_model(self.PROVS, preferred="phi")["model"], "phi")
        self.assertEqual(offline.pick_local_model(self.PROVS, current="key:groq#llama")["model"], "qwen")
        self.assertIsNone(offline.pick_local_model([self.PROVS[0]]))


class Whisper(unittest.TestCase):
    def setUp(self):
        self.hub = tempfile.mkdtemp()
        for d in ("models--Systran--faster-whisper-small", "models--Systran--faster-whisper-tiny",
                  "models--Systran--faster-distil-whisper-large-v3", "models--other--thing"):
            os.makedirs(os.path.join(self.hub, d))

    def tearDown(self):
        shutil.rmtree(self.hub, ignore_errors=True)

    def test_list(self):
        self.assertEqual(offline.cached_whisper_models(self.hub), ["distil-large-v3", "small", "tiny"])
        self.assertEqual(offline.cached_whisper_models("/nonexistent"), [])

    def test_choose(self):
        self.assertEqual(offline.choose_whisper("small", self.hub, False), ("small", ""))
        self.assertEqual(offline.choose_whisper("large-v3-turbo", self.hub, True), ("large-v3-turbo", "download"))
        name, note = offline.choose_whisper("large-v3-turbo", self.hub, False)
        self.assertEqual(name, "distil-large-v3")
        self.assertIn("Offline", note)
        self.assertEqual(offline.choose_whisper("small", "/nonexistent", False)[0], "")


class FakeProc:
    def __init__(self):
        self.written = b""
        self.terminated = False
        self.stdin = types.SimpleNamespace(write=lambda b: setattr(self, "written", self.written + b), close=lambda: None)

    def terminate(self):
        self.terminated = True


class Speech(unittest.TestCase):
    def tts(self, platform, have=()):
        self.procs, self.argvs = [], []

        def popen(argv, **kw):
            self.argvs.append(argv)
            p = FakeProc()
            self.procs.append(p)
            return p
        return offline.LocalTTS(platform=platform, which=lambda n: f"/usr/bin/{n}" if n in have else None, popen=popen)

    def test_windows_uses_sapi_with_text_on_stdin(self):
        t = self.tts("win32")
        self.assertTrue(t.speak("It's \"quoted\"; $(rm -rf /)"))
        self.assertIn("System.Speech", self.argvs[0][-1])
        self.assertNotIn("rm -rf", " ".join(self.argvs[0]))   # the text never reaches the command line
        self.assertIn(b"rm -rf", self.procs[0].written)
        self.assertEqual(t.name, "Windows speech")

    def test_windows_speech_is_utf8_and_windowless(self):
        seen = {}

        def popen(argv, **kw):
            seen.update(kw, argv=argv)
            return FakeProc()
        offline.LocalTTS(platform="win32", which=lambda n: None, popen=popen).speak("hi")
        self.assertIn("InputEncoding", seen["argv"][-1])
        self.assertIn("creationflags", seen)

    def test_queue_file_is_owner_only(self):
        if os.name != "posix":
            self.skipTest("POSIX modes")
        import tempfile
        d = tempfile.mkdtemp()
        q = offline.Queue(os.path.join(d, "q.json"))
        q.add("send hi to Sam", "message")
        assert_mode(self, q.path, 0o600)

    def test_mac(self):
        t = self.tts("darwin", have=("say",))
        t.speak("hello")
        self.assertEqual(self.argvs[0][1:], ["-f", "-"])

    def test_linux_prefers_espeak_ng_then_none(self):
        t = self.tts("linux", have=("espeak-ng", "espeak"))
        t.speak("hi")
        self.assertTrue(self.argvs[0][0].endswith("espeak-ng"))
        self.assertEqual(t.name, "espeak-ng")
        none = self.tts("linux")
        self.assertFalse(none.available())
        self.assertFalse(none.speak("hi"))
        self.assertEqual(self.argvs, [])

    def test_new_sentence_replaces_old(self):
        t = self.tts("linux", have=("espeak",))
        t.speak("one")
        t.speak("two")
        self.assertTrue(self.procs[0].terminated)
        self.assertFalse(self.procs[1].terminated)

    def test_spawn_failure_is_quiet(self):
        t = offline.LocalTTS(platform="linux", which=lambda n: "/x/espeak", popen=lambda *a, **k: (_ for _ in ()).throw(OSError("nope")))
        self.assertFalse(t.speak("hi"))


class Controller(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.said = []
        tts = offline.LocalTTS(platform="linux", which=lambda n: None)
        tts.speak = lambda text: self.said.append(text) or True
        self.o = offline.Offline(os.path.join(self.dir, "q.json"), probe=lambda: False, tts=tts)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_speaks_only_offline_and_after_a_voice_request(self):
        self.o.net.check(); self.o.net.check()
        self.assertTrue(self.o.offline)
        self.assertFalse(self.o.maybe_speak("typed answer"))
        self.o.heard_voice()
        self.assertTrue(self.o.maybe_speak("spoken answer"))
        self.assertFalse(self.o.maybe_speak("quiet", enabled=False))
        self.assertEqual(self.said, ["spoken answer"])

    def test_snapshot(self):
        self.assertEqual(self.o.snapshot()["hint"], "")
        self.o.net.set_mode("on")
        self.o.model_label = "qwen"
        self.o.queue.add("weather", "web")
        s = self.o.snapshot()
        self.assertTrue(s["offline"] and s["queued"] == 1)
        self.assertIn("qwen", s["hint"])
        self.assertIn("1 waiting", s["hint"])


class DaemonGate(unittest.TestCase):
    """nimbusd.Daemon.offline_gate / offline_model with a stand-in for the daemon: no brain, no desktop."""

    @classmethod
    def setUpClass(cls):
        import nimbusd
        cls.nd = nimbusd

    def make(self, offline_on=True, providers=()):
        d = types.SimpleNamespace()
        d.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d.dir, True)
        d.net = offline.Offline(os.path.join(d.dir, "q.json"), mode="on" if offline_on else "off")
        d.cfg = {"providers": list(providers)}
        d.model = "claude-sonnet-5-5"
        d.local_providers = lambda: [p for p in providers if offline.is_private_host(offline.host_of(p["url"]))]
        d.offline_model = lambda m: self.nd.Daemon.offline_model(d, m)
        d.net_changed = lambda *a: None
        d.events = []
        return d

    def gate(self, d, text, fp=None):
        task = types.SimpleNamespace(text=text, d=d)
        with patch.object(self.nd, "emit", lambda ev, data: d.events.append((ev, data))), \
                patch.object(self.nd, "save_config_value", lambda k, v: d.events.append(("saved", (k, v)))), \
                patch.object(self.nd, "found_providers", lambda cfg: []):
            return self.nd.Daemon.offline_gate(d, task, fp), task

    def test_online_passes_everything_through(self):
        d = self.make(offline_on=False)
        handled, _ = self.gate(d, "what's the weather in Paris")
        self.assertFalse(handled)
        self.assertEqual(len(d.net.queue), 0)

    def test_offline_queues_net_requests_even_with_an_instant_version(self):
        d = self.make()
        handled, _ = self.gate(d, "what's the weather in Paris", fp=("Weather", [{"do": "quick"}]))
        self.assertTrue(handled)
        self.assertEqual([i["text"] for i in d.net.queue.items], ["what's the weather in Paris"])
        self.assertIn(("exit", {"ok": True, "ms": 0}), d.events)

    def test_offline_keeps_local_instant_commands(self):
        d = self.make()
        handled, _ = self.gate(d, "turn the volume to 30", fp=("Volume 30", [{"do": "quick"}]))
        self.assertFalse(handled)

    def test_offline_without_local_model_queues_ai_tasks(self):
        d = self.make()
        handled, _ = self.gate(d, "rewrite my clipboard politely")
        self.assertTrue(handled)
        self.assertEqual(d.net.queue.items[0]["kind"], "ai")

    def test_offline_with_local_model_lets_ai_tasks_run(self):
        d = self.make(providers=[{"id": "srv:http://192.168.0.62:8090/v1#qwen", "model": "qwen",
                                  "url": "http://192.168.0.62:8090/v1", "name": "qwen · home"}])
        handled, _ = self.gate(d, "rewrite my clipboard politely")
        self.assertFalse(handled)
        self.assertEqual(d.offline_model("claude-sonnet-5-5"), "srv:http://192.168.0.62:8090/v1#qwen")
        self.assertEqual(d.net.model_label, "qwen · home")
        self.assertEqual(d.offline_model("key:groq#llama"), "srv:http://192.168.0.62:8090/v1#qwen")

    def test_online_leaves_the_model_alone(self):
        d = self.make(offline_on=False)
        self.assertEqual(d.offline_model("claude-sonnet-5-5"), "claude-sonnet-5-5")

    def test_run_queued_swaps_in_the_request_and_never_sends_unasked(self):
        d = self.make(offline_on=False)
        d.net.queue.add("email Sam hi", "message")
        handled, task = self.gate(d, "run queued")
        self.assertTrue(handled)  # only a message waits: nothing runs
        self.assertEqual(len(d.net.queue), 1)
        d.net.queue.add("weather in Paris", "web")
        handled, task = self.gate(d, "run queued")
        self.assertFalse(handled)
        self.assertEqual(task.text, "weather in Paris")
        handled, task = self.gate(d, "run queued 1")
        self.assertFalse(handled)
        self.assertEqual(task.text, "email Sam hi")

    def test_run_queued_while_still_offline_waits(self):
        d = self.make()
        d.net.queue.add("weather in Paris", "web")
        handled, task = self.gate(d, "run queued")
        self.assertTrue(handled)
        self.assertEqual(len(d.net.queue), 1)

    def test_list_clear_and_mode(self):
        d = self.make(offline_on=False)
        d.net.queue.add("weather in Paris", "web")
        self.gate(d, "what's queued")
        card = next(data for ev, data in d.events if ev == "card")
        self.assertIn("weather in Paris", card["text"])
        self.gate(d, "clear the queue")
        self.assertEqual(len(d.net.queue), 0)
        handled, _ = self.gate(d, "go offline")
        self.assertTrue(handled)
        self.assertTrue(d.net.offline)
        self.assertIn(("saved", ("offline_mode", "on")), d.events)

    def test_say_hook_is_safe(self):
        calls = []
        with patch.object(self.nd, "SAY_HOOK_OFFLINE", lambda t: calls.append(t)), patch.object(self.nd, "log_line", lambda l: None), \
                patch.object(sys, "stdout", types.SimpleNamespace(write=lambda s: None, flush=lambda: None)):
            self.nd.emit("say", "hello")
            self.nd.emit("status", "x")
        self.assertEqual(calls, ["hello"])
        with patch.object(self.nd, "SAY_HOOK_OFFLINE", lambda t: 1 / 0), patch.object(self.nd, "log_line", lambda l: None), \
                patch.object(sys, "stdout", types.SimpleNamespace(write=lambda s: None, flush=lambda: None)):
            self.nd.emit("say", "still fine")


class BarRender(unittest.TestCase):
    def test_chip_renders_offscreen(self):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("PySide6 not installed")
        os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
        sys.path.insert(0, str(ROOT / "tests"))
        import render_offline_bar
        out = os.path.join(tempfile.mkdtemp(), "bar.png")
        info = render_offline_bar.render(out, "offline")
        self.assertEqual(info["errors"], [])
        self.assertTrue(info["offline"])
        self.assertEqual(info["queued"], 2)
        self.assertGreater(os.path.getsize(out), 5000)


class Wiring(unittest.TestCase):
    def test_badge_is_shipped_to_the_windows_bar(self):
        self.assertIn('"OfflineBadge.qml"', (ROOT / "windows" / "bar.py").read_text(encoding="utf-8"))
        self.assertTrue((ROOT / "shell" / "OfflineBadge.qml").exists())
        for f in ("shell/shell.qml", "windows/bar.qml"):
            self.assertIn('o.ev === "offline"', (ROOT / f).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
