
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # run as a script too
import http.server
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from voice.talkback import core, engines
from voice.talkback.core import Audio, EngineUnavailable, get_voice


def fake_samples(n=2400, v=0.5):
    return [v] * n


class HelperTests(unittest.TestCase):
    def test_pcm16_conversion_and_clipping(self):
        pcm = engines.to_pcm16([0.0, 1.0, -1.0, 2.0])
        self.assertEqual(len(pcm), 8)
        import struct
        self.assertEqual(struct.unpack("<4h", pcm), (0, 32767, -32767, 32767))

    def test_blend_parse_normalises(self):
        self.assertEqual(engines._parse_blend("bm_george"), [("bm_george", 1.0)])
        b = engines._parse_blend("bm_george:0.6,bm_fable:0.4")
        self.assertAlmostEqual(sum(w for _, w in b), 1.0)
        self.assertEqual([n for n, _ in b], ["bm_george", "bm_fable"])
        self.assertEqual(engines.kokoro_lang_code("hf_alpha"), "h")
        self.assertEqual(engines.kokoro_lang_code("bm_george"), "b")

    def test_models_dir_env(self):
        with mock.patch.dict("os.environ", {"NIMBUS_TALKBACK_DIR": "/x/y"}):
            self.assertEqual(engines.models_dir(), Path("/x/y"))

    def test_registered(self):
        for n in ("kokoro", "pocket", "edge", "openai"):
            self.assertEqual(core.create_engine(n).name, n)

    def test_job_adapter(self):
        class J:
            def update(self, **k): self.k = k
        j = J()
        engines.progress_for_job(j)("Downloading", 42)
        self.assertEqual(j.k, {"stage": "Downloading", "percent": 42})


class FakeKokoro(engines.KokoroEngine):
    def __init__(self, tmp, **kw):
        super().__init__(model_dir=Path(tmp), **kw)
        self.synth_calls = []
        self.fetched = []

    def available(self):
        return True

    def _load_model(self):
        return object()

    def _synth(self, text, voice, speed):
        self.synth_calls.append((text, voice.id, speed))
        for _ in range(3):
            if self._cancel.is_set():
                return
            yield fake_samples()


class KokoroTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.events = []

        def fetch(repo, filename, dest, progress, stage, lo, hi):
            progress(stage, lo)
            (dest / filename).parent.mkdir(parents=True, exist_ok=True)
            (dest / filename).write_bytes(b"x")
            progress(stage, hi)
        p = mock.patch.object(engines, "hf_fetch", fetch)
        p.start()
        self.addCleanup(p.stop)

    def test_first_enable_downloads_with_monotonic_progress(self):
        e = FakeKokoro(self.tmp, progress=lambda s, p: self.events.append(p))
        self.assertFalse(e.is_downloaded([get_voice("sterling")]))
        e.download([get_voice("atlas"), get_voice("sterling")])
        self.assertTrue(e.is_downloaded([get_voice("sterling")]))
        self.assertEqual(self.events, sorted(self.events))
        self.assertEqual(self.events[-1], 100)
        self.assertTrue((Path(self.tmp) / "voices/bm_fable.pt").exists())

    def test_warmup_downloads_once_then_stream_yields_pcm(self):
        e = FakeKokoro(self.tmp)
        out = list(e.stream("hello there", get_voice("atlas"), 1.0))
        self.assertEqual(len(out), 3)
        self.assertTrue(all(isinstance(a, Audio) and a.rate == 24000 and len(a.pcm) == 4800 for a in out))
        self.assertEqual(e.synth_calls[0][2], 0.95)          # atlas's own speed applied
        n = len(list(Path(self.tmp).rglob("*.pt")))
        e.warmup()
        self.assertEqual(n, len(list(Path(self.tmp).rglob("*.pt"))))

    def test_speed_multiplies_and_clamps(self):
        e = FakeKokoro(self.tmp)
        list(e.stream("hi", get_voice("aria"), 3.0))
        self.assertEqual(e.synth_calls[0][2], 2.0)

    def test_cancel_stops_stream_and_next_stream_resets(self):
        e = FakeKokoro(self.tmp)
        g = e.stream("one two three", get_voice("atlas"), 1.0)
        next(g)
        e.cancel()
        self.assertEqual(list(g), [])
        self.assertEqual(len(list(e.stream("again", get_voice("atlas"), 1.0))), 3)

    def test_pocket_voice_falls_back_to_a_kokoro_voice(self):
        e = FakeKokoro(self.tmp)
        self.assertEqual(e._voice_names(get_voice("alba")), [("bm_george", 1.0)])

    def test_unavailable_without_libs(self):
        e = engines.KokoroEngine(model_dir=Path(self.tmp))
        with mock.patch.object(engines, "_has_module", return_value=False):
            self.assertFalse(e.available())
            with self.assertRaises(EngineUnavailable):
                e.warmup()

    def test_device_choice(self):
        with mock.patch.dict(sys.modules, {"torch": types.SimpleNamespace(
                cuda=types.SimpleNamespace(is_available=lambda: True))}):
            self.assertEqual(engines.pick_device(), "cuda")
            self.assertEqual(engines.pick_device("cpu"), "cpu")
        with mock.patch.dict(sys.modules, {"torch": types.SimpleNamespace(
                cuda=types.SimpleNamespace(is_available=lambda: False))}):
            self.assertEqual(engines.pick_device(), "cpu")


class PocketTests(unittest.TestCase):
    def make(self):
        e = engines.PocketEngine()
        e.available = lambda: True
        model = mock.Mock()
        model.sample_rate = 24000
        model.generate_audio_stream = lambda state, text: iter([fake_samples(), fake_samples()])
        e._load_model = lambda: model
        return e, model

    def test_stream_and_voice_mapping(self):
        e, model = self.make()
        out = list(e.stream("hi there", get_voice("atlas"), 1.0))
        self.assertEqual(len(out), 2)
        model.get_state_for_audio_prompt.assert_called_with("alba")     # kokoro voice -> default pocket voice
        list(e.stream("again", get_voice("alba"), 1.0))
        self.assertEqual(model.get_state_for_audio_prompt.call_count, 1)  # state cached

    def test_noncommercial_voices_never_used(self):
        e = engines.PocketEngine()
        v = core.Voice("x", "X", "s", "pocket", "jean")
        self.assertEqual(e._voice_name(v), "alba")

    def test_cancel(self):
        e, _ = self.make()
        g = e.stream("a b c", get_voice("alba"), 1.0)
        next(g)
        e.cancel()
        self.assertEqual(list(g), [])


class EdgeTests(unittest.TestCase):
    def test_stream_decodes_and_maps_voice(self):
        e = engines.EdgeTTSEngine()
        seen = {}
        e.warmup = lambda: None
        e._fetch_mp3 = lambda text, voice, rate: seen.update(voice=voice, rate=rate) or b"mp3"
        e._decode = lambda mp3: b"\x01\x00" * 100
        out = list(e.stream("hello", get_voice("isla"), 1.2))
        self.assertEqual(len(out), 1)
        self.assertEqual(seen, {"voice": "en-GB-SoniaNeural", "rate": "+20%"})

    def test_unavailable_without_package(self):
        with mock.patch.object(engines, "_has_module", return_value=False):
            self.assertFalse(engines.EdgeTTSEngine().available())
            with self.assertRaises(EngineUnavailable):
                engines.EdgeTTSEngine().warmup()

    def test_fetch_collects_audio_events(self):
        class Comm:
            def __init__(self, text, voice, rate=None): pass
            async def stream(self):
                yield {"type": "WordBoundary"}
                yield {"type": "audio", "data": b"ab"}
                yield {"type": "audio", "data": b"cd"}
        with mock.patch.dict(sys.modules, {"edge_tts": types.SimpleNamespace(Communicate=Comm)}):
            self.assertEqual(engines.EdgeTTSEngine()._fetch_mp3("t", "v", "+0%"), b"abcd")


class _Handler(http.server.BaseHTTPRequestHandler):
    requests = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _Handler.requests.append((self.path, self.headers.get("Authorization"), body))
        if self.headers.get("Authorization") != "Bearer sk-test":
            self.send_response(401)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/pcm")
        self.end_headers()
        self.wfile.write(b"\x01\x00" * 5001)        # odd sample count straddling chunk size
        self.wfile.flush()

    def log_message(self, *a):
        pass


class OpenAITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_streams_pcm_with_key_and_body(self):
        _Handler.requests.clear()
        e = engines.OpenAITTSEngine(api_key="sk-test", base_url=self.url)
        out = list(e.stream("hello", get_voice("atlas"), 1.0))
        self.assertEqual(sum(len(a.pcm) for a in out), 10002)
        self.assertTrue(all(len(a.pcm) % 2 == 0 for a in out))
        path, auth, body = _Handler.requests[0]
        self.assertEqual(path, "/v1/audio/speech")
        import json
        j = json.loads(body)
        self.assertEqual((j["voice"], j["response_format"]), ("onyx", "pcm"))
        self.assertIn("British", j["instructions"])

    def test_bad_key_is_engine_unavailable(self):
        e = engines.OpenAITTSEngine(api_key="nope", base_url=self.url)
        with self.assertRaises(EngineUnavailable):
            list(e.stream("hi", get_voice("atlas"), 1.0))

    def test_no_key_unavailable(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            e = engines.OpenAITTSEngine()
            self.assertFalse(e.available())
            with self.assertRaises(EngineUnavailable):
                e.warmup()


class ResolveTests(unittest.TestCase):
    def patch(self, kokoro, pocket, device="cpu"):
        from voice.talkback import system
        ps = [mock.patch.object(engines.KokoroEngine, "available", lambda s: kokoro),
              mock.patch.object(engines, "find_worker_python", lambda: None),   # no venv worker on this machine
              mock.patch.object(engines.KokoroEngine, "is_downloaded", lambda s, v=None: True),   # automatic only counts downloaded voices
              mock.patch.object(system, "available_kinds", lambda: []),
              mock.patch.object(engines.PocketEngine, "available", lambda s: pocket),
              mock.patch.object(engines, "pick_device", lambda d=None: device)]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)

    def test_auto_gpu_prefers_kokoro(self):
        self.patch(True, True, "cuda")
        self.assertEqual(engines.resolve_engine("auto").name, "kokoro")

    def test_auto_cpu_prefers_pocket(self):
        self.patch(True, True, "cpu")
        self.assertEqual(engines.resolve_engine("auto").name, "pocket")

    def test_auto_falls_back_to_whichever_exists(self):
        self.patch(True, False, "cpu")
        self.assertEqual(engines.resolve_engine("auto").name, "kokoro")
        self.patch(False, True, "cuda")
        self.assertEqual(engines.resolve_engine("auto").name, "pocket")

    def test_nothing_installed_raises(self):
        self.patch(False, False)
        with self.assertRaises(EngineUnavailable):
            engines.resolve_engine("auto")

    def test_online_needs_explicit_optin(self):
        with self.assertRaises(EngineUnavailable):
            engines.resolve_engine("edge")
        with self.assertRaises(EngineUnavailable):
            engines.resolve_engine("openai", online={"openai": False})
        self.assertEqual(engines.resolve_engine("edge", online={"edge": True}).name, "edge")
        e = engines.resolve_engine("openai", online={"openai": {"api_key": "k", "model": "tts-1"}})
        self.assertEqual((e.api_key, e.model), ("k", "tts-1"))

    def test_auto_never_picks_online(self):
        self.patch(False, False)
        with self.assertRaises(EngineUnavailable):
            engines.resolve_engine("auto", online={"edge": True, "openai": {"api_key": "k"}})

    def test_prepare_passes_progress_and_warms(self):
        e = engines.PocketEngine()
        e.warmup = mock.Mock()
        cb = lambda s, p: None
        engines.prepare(e, cb)
        self.assertIs(e.progress, cb)
        e.warmup.assert_called_once()


if __name__ == "__main__":
    unittest.main()
