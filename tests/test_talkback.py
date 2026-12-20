
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # run as a script too
import time
import unittest

from voice.talkback import (SpeechQueue, TalkbackConfig, VOICES, DEFAULT_VOICE, chunk_text, get_voice, list_voices,
                            register_engine, create_engine, EngineUnavailable)
from voice.talkback.testing import EventLog, FakeEngine, FakeSink


def make(enabled=True, **kw):
    eng = FakeEngine(**{k: kw.pop(k) for k in list(kw) if k in ("pieces", "piece_ms", "synth_delay", "fail_on")})
    sink = FakeSink(**kw)
    log = EventLog()
    q = SpeechQueue(eng, sink, TalkbackConfig(enabled=enabled), on_event=log)
    return q, eng, sink, log


class Config(unittest.TestCase):
    def test_off_by_default(self):
        self.assertFalse(TalkbackConfig().enabled)
        self.assertFalse(TalkbackConfig.from_dict({}).enabled)
        self.assertFalse(TalkbackConfig.from_dict(None).enabled)
        self.assertFalse(TalkbackConfig.from_dict({"enabled": "yes"}).enabled)   # only a real true turns it on
        self.assertTrue(TalkbackConfig.from_dict({"enabled": True}).enabled)

    def test_sanitised(self):
        c = TalkbackConfig.from_dict({"voice": "nope", "speed": 9, "volume": -1, "engine": "x", "junk": 1})
        self.assertEqual((c.voice, c.speed, c.volume, c.engine), (DEFAULT_VOICE, 2.0, 0.0, "auto"))
        self.assertEqual(TalkbackConfig.from_dict(c.to_dict()), c)

    def test_voices(self):
        self.assertEqual(get_voice("atlas").engine_voice, "bm_george")
        self.assertEqual(get_voice(None).id, DEFAULT_VOICE)
        self.assertNotIn("alba", [v.id for v in list_voices()])
        self.assertIn("alba", [v.id for v in list_voices(cpu_engine=True)])
        self.assertEqual(len(list_voices()), 6)
        self.assertEqual(get_voice("meera").lang, "hi")

    def test_engine_registry(self):
        register_engine("fake", FakeEngine)
        self.assertIsInstance(create_engine("fake"), FakeEngine)
        with self.assertRaises(EngineUnavailable):
            create_engine("missing")


class Chunking(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(chunk_text("  "), [])

    def test_first_chunk_at_clause(self):
        line = "Certainly, I will open the project, then load the last timeline you worked on."
        c = chunk_text(line)
        self.assertEqual(c[0], "Certainly, I will open the project,")
        self.assertEqual(" ".join(c), line)

    def test_short_line_single_chunk(self):
        self.assertEqual(chunk_text("Done."), ["Done."])
        self.assertEqual(chunk_text("Yes, done."), ["Yes, done."])

    def test_sentences_and_tiny_merge(self):
        c = chunk_text("Opening it now. Done. All three clips are on the timeline, ready for your review.")
        self.assertEqual(c, ["Opening it now.", "Done. All three clips are on the timeline, ready for your review."])

    def test_decimals_and_abbrev_not_split(self):
        c = chunk_text("It is 3.5 gigabytes. Dr. Rao called about the render.")
        self.assertEqual(c, ["It is 3.5 gigabytes.", "Dr. Rao called about the render."])

    def test_long_sentence_cut(self):
        text = " ".join(["word"] * 70) + "."
        c = chunk_text(text, max_chunk_words=30)
        self.assertTrue(all(len(x.split()) <= 30 for x in c))
        self.assertEqual(sum(len(x.split()) for x in c), 70)

    def test_hindi_danda(self):
        c = chunk_text("मैं आपका काम कर रहा हूँ। थोड़ा इंतज़ार कीजिए।")
        self.assertEqual(len(c), 2)


class Queue(unittest.TestCase):
    def tearDown(self):
        getattr(self, "q", None) and self.q.close()

    def test_disabled_does_nothing(self):
        self.q, eng, sink, log = make(enabled=False)
        self.assertIsNone(self.q.say("Hello there"))
        time.sleep(0.05)
        self.assertEqual(eng.calls, [])
        self.assertEqual(self.q._threads, [])          # no worker thread while off

    def test_plays_in_order_with_events(self):
        self.q, eng, sink, log = make()
        for t in ("First line here.", "Second line here.", "Third line here."):
            self.q.say(t)
        self.assertTrue(self.q.wait_idle())
        self.assertEqual(eng.texts, ["First line here.", "Second line here.", "Third line here."])
        self.assertEqual(log.names.count("speaking_started"), 1)       # one burst
        self.assertEqual(log.names.count("speaking_stopped"), 1)
        self.assertEqual(log.names.count("line_done"), 3)
        self.assertFalse(log.info("speaking_stopped")[0]["interrupted"])
        self.assertEqual(len(sink.written), 6)
        self.assertLess(log.names.index("speaking_started"), log.names.index("first_audio"))

    def test_speed_and_voice_passed(self):
        self.q, eng, sink, log = make()
        self.q.config.speed = 1.2
        self.q.say("Hello there my friend.", voice="isla")
        self.assertTrue(self.q.wait_idle())
        self.assertEqual(eng.calls[0][1], "isla")
        self.assertAlmostEqual(eng.calls[0][2], 1.2)
        self.q.say("Hello there my friend.")                            # atlas has its own 0.95
        self.assertTrue(self.q.wait_idle())
        self.assertAlmostEqual(eng.calls[1][2], 0.95 * 1.2)

    def test_stop_is_fast_and_silences(self):
        self.q, eng, sink, log = make(pieces=50, piece_ms=200, realtime=True)
        self.q.say("A very long reply that keeps going and going, and then some more words.")
        self.assertTrue(log.wait_for("speaking_started"))
        t = time.monotonic()
        self.assertTrue(self.q.stop())
        self.assertLess(time.monotonic() - t, 0.1)
        self.assertGreaterEqual(eng.cancels, 1)
        self.assertGreaterEqual(sink.stops, 1)
        self.assertFalse(self.q.speaking)
        self.assertTrue(log.info("speaking_stopped")[-1]["interrupted"])
        n = len(sink.written)
        time.sleep(0.15)
        self.assertLessEqual(len(sink.written) - n, 1)                  # nothing more plays after stop

    def test_stop_drops_queued_and_next_line_still_works(self):
        self.q, eng, sink, log = make(pieces=20, piece_ms=100, realtime=True)
        self.q.say("Line one is long and keeps on going for a while.")
        self.q.say("Line two should be dropped.")
        self.assertTrue(log.wait_for("speaking_started"))
        self.q.stop()
        self.q.say("Fresh line after the stop.")
        deadline = time.monotonic() + 3
        while "Fresh line after the stop." not in eng.texts and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIn("Fresh line after the stop.", eng.texts)
        self.assertNotIn("Line two should be dropped.", eng.texts)

    def test_stop_when_idle(self):
        self.q, eng, sink, log = make()
        self.assertFalse(self.q.stop())
        self.assertEqual(log.names, [])

    def test_answer_replaces_queued_status(self):
        self.q, eng, sink, log = make(pieces=10, piece_ms=100, realtime=True)
        self.q.say("Working on the first thing now.")
        self.assertTrue(log.wait_for("speaking_started"))
        self.q.say("Status one is waiting.", kind="status")
        self.q.say("Status two is waiting.", kind="status")
        self.q.say("Here is the real answer.", kind="answer")
        self.q.wait_idle(5)
        self.assertNotIn("Status one is waiting.", eng.texts)
        self.assertNotIn("Status two is waiting.", eng.texts)
        self.assertIn("Here is the real answer.", eng.texts)

    def test_status_kept_when_no_answer(self):
        self.q, eng, sink, log = make()
        self.q.say("Status line stays.", kind="status")
        self.assertTrue(self.q.wait_idle())
        self.assertEqual(eng.texts, ["Status line stays."])

    def test_engine_error_does_not_kill_queue(self):
        self.q, eng, sink, log = make(fail_on="boom")
        self.q.say("This will boom.")
        self.q.say("This one is fine.")
        self.assertTrue(self.q.wait_idle())
        self.assertEqual(len(log.info("error")), 1)
        self.assertIn("RuntimeError", log.info("error")[0]["error"])
        self.assertIn("This one is fine.", eng.texts)
        self.assertEqual(len(sink.written), 2)

    def test_first_audio_fast_while_rest_synthesises_ahead(self):
        self.q, eng, sink, log = make(pieces=1, piece_ms=50, synth_delay=0.01)
        self.q.say("Certainly, I will open the project, then load the last timeline you worked on.")
        self.assertTrue(self.q.wait_idle())
        self.assertEqual(eng.texts[0], "Certainly, I will open the project,")               # short first chunk
        self.assertLess(log.info("first_audio")[0]["ms"], 100)

    def test_turning_off_silences(self):
        self.q, eng, sink, log = make(pieces=50, piece_ms=200, realtime=True)
        self.q.say("A long reply that is still playing when the user turns talkback off.")
        self.assertTrue(log.wait_for("speaking_started"))
        self.q.apply_config(TalkbackConfig(enabled=False, volume=0.4))
        self.assertFalse(self.q.speaking)
        self.assertEqual(sink.volume, 0.4)
        self.assertIsNone(self.q.say("Ignored."))

    def test_prep_hook(self):
        self.q, eng, sink, log = make()
        self.q.prep = lambda t: t.replace("**", "")
        self.q.say("This is **bold** text here.")
        self.assertTrue(self.q.wait_idle())
        self.assertEqual(eng.texts, ["This is bold text here."])

    def test_listener_gate_pattern(self):
        # the listener gates on speaking_started and ungates on speaking_stopped
        gate = []
        self.q, eng, sink, _ = make()
        self.q.on_event = lambda n, **i: gate.append(n) if n in ("speaking_started", "speaking_stopped") else None
        self.q.say("Gate me please.")
        self.assertTrue(self.q.wait_idle())
        time.sleep(0.02)
        self.assertEqual(gate, ["speaking_started", "speaking_stopped"])


if __name__ == "__main__":
    unittest.main()
