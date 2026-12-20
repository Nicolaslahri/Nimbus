import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # run as a script too
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from voice.talkback import engines
from voice.talkback.core import SpeechQueue, TalkbackConfig, get_voice
from voice.talkback.testing import FakeSink


def fake_engine(slow=False, **kw):
    env = {"NIMBUS_KOKORO_FAKE": "1"}
    if slow:
        env["NIMBUS_KOKORO_FAKE_SLOW"] = "1"
    e = engines.KokoroWorkerEngine(python=Path(sys.executable), env=env, **kw)
    e.START_TIMEOUT = 30
    return e


class WorkerProtocolTests(unittest.TestCase):
    def setUp(self):
        self.e = fake_engine()
        self.addCleanup(self.e.close)

    def test_available_and_warm(self):
        self.assertTrue(self.e.available())
        self.e.warmup()
        self.assertEqual(self.e.starts, 1)
        self.e.warmup()
        self.assertEqual(self.e.starts, 1)

    def test_stream_gives_audio_in_pieces(self):
        chunks = list(self.e.stream("Hello, I am Nimbus", get_voice("atlas"), 1.0))
        self.assertEqual(len(chunks), 3)
        self.assertTrue(all(c.rate == 24000 and len(c.pcm) == 4800 for c in chunks))
        again = list(self.e.stream("Again", get_voice("isla"), 1.0))      # same worker, next line
        self.assertEqual(len(again), 3)
        self.assertEqual(self.e.starts, 1)

    def test_restarts_after_the_worker_dies(self):
        self.e.warmup()
        self.e._proc.kill()
        self.e._proc.wait()
        chunks = list(self.e.stream("Back again", get_voice("atlas"), 1.0))
        self.assertEqual(len(chunks), 3)
        self.assertEqual(self.e.starts, 2)

    def test_dies_during_the_first_line_then_retries(self):
        self.e.warmup()
        first = self.e._proc

        def kill_soon():
            time.sleep(0.02)
            first.kill()
        # the worker is killed while the line is just starting; the engine starts a fresh one and still speaks
        threading.Thread(target=kill_soon).start()
        got = list(self.e.stream("Hi", get_voice("atlas"), 1.0))
        self.assertEqual(len(got), 3)

    def test_stop_cuts_the_line_and_the_next_one_works(self):
        e = fake_engine(slow=True)
        self.addCleanup(e.close)
        e.warmup()
        got = []
        it = e.stream("a long line", get_voice("atlas"), 1.0)
        got.append(next(it))
        t0 = time.monotonic()
        e.cancel()
        rest = list(it)
        self.assertLess(time.monotonic() - t0, 0.25)
        self.assertEqual(rest, [])
        nxt = list(e.stream("next", get_voice("atlas"), 1.0))
        self.assertEqual(len(nxt), 3)

    def test_close_ends_the_process(self):
        self.e.warmup()
        p = self.e._proc
        self.e.close()
        self.assertIsNotNone(p.poll())

    def test_speech_queue_plays_through_a_sink(self):
        sink = FakeSink()
        q = SpeechQueue(self.e, sink, TalkbackConfig.from_dict({"enabled": True}))
        self.addCleanup(q.close)
        q.say("Hello, I am Nimbus")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not (sum(a.seconds for a in sink.written) >= 0.29):
            time.sleep(0.05)
        self.assertGreaterEqual(sum(a.seconds for a in sink.written), 0.29)


class WorkerSelectionTests(unittest.TestCase):
    def _venv(self, root, name, mods):
        v = Path(root) / name
        (v / "bin").mkdir(parents=True)
        (v / "bin" / "python").write_text("")
        for m in mods:
            (v / "lib/python3.13/site-packages" / m).mkdir(parents=True)
        return v

    @unittest.skipIf(sys.platform == "win32", "posix venv layout")
    def test_search_order_skips_a_venv_without_torch(self):
        with tempfile.TemporaryDirectory() as d:
            plain = self._venv(d, "plain", ["faster_whisper"])
            full = self._venv(d, "full", ["torch", "kokoro"])
            with mock.patch.dict("os.environ", {"NIMBUS_VENV": str(plain)}), \
                    mock.patch.object(engines, "_venv_dirs", return_value=[plain, full]):
                self.assertEqual(engines.find_worker_python(), full / "bin" / "python")
            with mock.patch.object(engines, "_venv_dirs", return_value=[plain]):
                self.assertIsNone(engines.find_worker_python())

    def test_in_process_kokoro_wins_when_it_can_import(self):
        with mock.patch.object(engines.KokoroEngine, "available", return_value=True):
            self.assertIsInstance(engines.make_kokoro(), engines.KokoroEngine)

    def test_worker_is_used_when_torch_is_missing_here(self):
        with mock.patch.object(engines.KokoroEngine, "available", return_value=False), \
                mock.patch.object(engines, "find_worker_python", return_value=Path(sys.executable)):
            e = engines.make_kokoro()
            self.assertIsInstance(e, engines.KokoroWorkerEngine)
            self.assertEqual(e.name, "kokoro")

    def test_nothing_available_stays_in_process_and_unavailable(self):
        with mock.patch.object(engines.KokoroEngine, "available", return_value=False), \
                mock.patch.object(engines, "find_worker_python", return_value=None):
            e = engines.make_kokoro()
            self.assertIsInstance(e, engines.KokoroEngine)
            self.assertFalse(e.available())

    def test_registered_as_kokoro(self):
        from voice.talkback import core
        self.assertIs(core._ENGINES["kokoro"], engines.make_kokoro)


if __name__ == "__main__":
    unittest.main()
