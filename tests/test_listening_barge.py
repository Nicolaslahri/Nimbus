import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import threading
import time
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening import barge as B

FB = C.FRAME_BYTES


def mkctx(sync=True, clock=None):
    cfg = C.Config()
    cfg.test.sync = sync
    return T.make_ctx(cfg, clock or C.FakeClock())


class FakeBargeAsr:
    def __init__(self, text="stop", latency_s=0.0, clock=None, block=None):
        self.text, self.latency_s, self.clock, self.block = text, latency_s, clock, block
        self.calls = 0

    def decode_barge(self, pcm, timeout_s=1.0):
        self.calls += 1
        if self.block is not None:
            self.block.wait(5)
        if self.clock is not None and self.latency_s:
            self.clock.advance(self.latency_s)
        return T.make_transcript(self.text, audio_s=len(pcm) / C.BYTES_PER_SECOND)


class Feeder:
    """Feeds 20 ms frames, advancing the FakeClock one frame per frame."""

    def __init__(self, det, ctx):
        self.det, self.ctx, self.seq = det, ctx, 0

    def feed(self, pcm):
        for i in range(0, len(pcm) - FB + 1, FB):
            self.ctx.clock.advance(0.02)
            self.det.process(C.Frame(self.seq, self.ctx.clock.now(), pcm[i:i + FB]))
            self.seq += 1

    def speech(self, secs, seed=1):
        self.feed(T.speech_like(secs, seed=seed))

    def quiet(self, secs):
        self.feed(T.silence(secs))


def setup(text="stop", **kw):
    ctx = mkctx()
    asr = FakeBargeAsr(text, clock=ctx.clock, **kw)
    det = B.BargeDetector(ctx, asr=asr)
    det.start(ctx)
    return ctx, det, asr, Feeder(det, ctx)


class MatcherTable(unittest.TestCase):
    def test_positive(self):
        for t, word in [
            ("stop", "stop"), ("Stop!", "stop"), ("stooop", "stop"), ("cancel", "cancel"),
            ("wait", "wait"), ("hold on", "hold on"), ("hold up", "hold up"),
            ("one sec", "one sec"), ("ek minute", "ek minute"), ("ek second", "ek second"),
            ("ruko", "ruko"), ("ruk jao", "ruk jao"), ("rukko", "rukko"), ("bas", "bas"),
            ("bas karo", "bas karo"), ("enough", "enough"), ("never mind", "never mind"),
            ("nevermind", "nevermind"), ("chup", "chup"), ("shut up", "shut up"),
            ("quiet", "quiet"), ("pause", "pause"), ("no no", "no no"),
            ("nahi nahi", "nahi nahi"), ("stop it", "stop"), ("stop that", "stop"),
            ("wait a second", "wait"), ("no no stop", "no no"), ("stop please", "stop"),
            ("stop yaar", "stop"), ("bas karo bhai", "bas karo"), ("stop talking", "stop"),
            ("hold on a second", "hold on"), ("Wait, wait!", "wait"),
        ]:
            m = B.match_barge(t)
            self.assertIsNotNone(m, t)
            self.assertEqual(m.word, word, t)

    def test_devanagari(self):
        for t in ("ठहरो", "रुको", "बस", "ठीक नहीं", "चुप", "रुको!", "बस करो"):
            self.assertIsNotNone(B.match_barge(t), t)
        self.assertTrue(B.match_barge("रुको").exact)

    def test_wake_flag(self):
        m = B.match_barge("nimbus please stop")
        self.assertTrue(m.with_wake)
        self.assertEqual(m.word, "stop")
        self.assertTrue(m.exact)
        self.assertTrue(B.match_barge("nimbus wait").with_wake)
        self.assertFalse(B.match_barge("stop").with_wake)

    def test_exact(self):
        self.assertTrue(B.match_barge("stop").exact)
        self.assertTrue(B.match_barge("stop please").exact)
        self.assertFalse(B.match_barge("stop it").exact)
        self.assertTrue(B.match_barge("stop").single_stop)
        self.assertFalse(B.match_barge("wait").single_stop)

    def test_negatives(self):
        for t in ("stop by the shop", "wait for the bus to arrive", "pause the video",
                  "stop the music", "cancel my subscription tomorrow", "play something",
                  "i could not stop laughing at the show", "", "   ", "the",
                  "what time is it", "enough food for everyone here today",
                  "bas se aa raha hu", "open the door and wait"):
            self.assertIsNone(B.match_barge(t), t)

    def test_word_list_complete(self):
        for w in ("stop", "hold on", "ek minute", "ruk jao", "shut up", "nimbus stop",
                  "nimbus wait", "ठहरो", "रुको", "बस", "ठीक नहीं", "no no", "nahi nahi"):
            self.assertIn(B.normalize_text(w), B.BARGE_WORDS)

    def test_never_raises(self):
        for t in (None, 5, "\x00\x01", "😀" * 50):
            try:
                B.match_barge(t)  # type: ignore[arg-type]
            except Exception as e:  # pragma: no cover
                self.fail(repr(e))


class TextPath(unittest.TestCase):
    def ev(self, text, **kw):
        conv = C.ConvState(tts_active=kw.pop("tts", False), task_running=kw.pop("task", False))
        return T.make_evidence(text=text, conv=conv, feats=kw)

    def test_idle_never(self):
        self.assertIsNone(B.barge_check(self.ev("stop")))
        self.assertIsNone(B.barge_check(self.ev("nimbus stop")))

    def test_tts_single_stop(self):
        d = B.barge_check(self.ev("stop", tts=True))
        self.assertEqual(d.verdict, C.Verdict.INTERRUPT)
        self.assertEqual(d.route, "barge")
        self.assertIn("barge_word", d.codes())

    def test_task_running_ruko(self):
        self.assertIsNotNone(B.barge_check(self.ev("ruko", task=True)))

    def test_other_word_needs_wake_or_speaker(self):
        self.assertIsNone(B.barge_check(self.ev("wait", tts=True)))
        self.assertIsNotNone(B.barge_check(self.ev("nimbus wait", tts=True)))
        self.assertIsNotNone(B.barge_check(self.ev("wait", tts=True, **{"spk.sim": 0.6})))
        self.assertIsNone(B.barge_check(self.ev("wait", tts=True, **{"spk.sim": 0.1})))

    def test_non_barge_text(self):
        self.assertIsNone(B.barge_check(self.ev("stop by the shop", tts=True)))
        self.assertIsNone(B.barge_check(
            T.make_evidence(utt=T.make_utterance(), text=None, conv=C.ConvState(tts_active=True))))


class FastPath(unittest.TestCase):
    def test_single_stop_interrupts_during_tts(self):
        ctx, det, asr, fd = setup("stop")
        got = []
        ctx.bus.subscribe("tts.interrupt", got.append)
        evs = []
        ctx.bus.subscribe("protocol.event", evs.append)
        det.note_tts(True)
        fd.quiet(0.5)                       # past the 300 ms grace
        fd.speech(0.5)
        fd.quiet(0.4)
        ctx.bus.drain()
        self.assertEqual(det.counters["fired"], 1)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["source"], "barge")
        self.assertTrue(evs[0]["barge"])
        self.assertEqual(evs[0]["text"], "stop")
        d = ctx.log.last() if hasattr(ctx.log, "last") else ctx.log.recent(1)[-1]
        self.assertEqual(d.verdict, C.Verdict.INTERRUPT)
        self.assertEqual(d.route, "barge")

    def test_inactive_when_idle(self):
        ctx, det, asr, fd = setup("stop")
        fd.quiet(0.3)
        fd.speech(1.0)
        fd.quiet(0.4)
        self.assertEqual(asr.calls, 0)
        self.assertEqual(det.counters["fired"], 0)

    def test_grace_window(self):
        ctx, det, asr, fd = setup("stop")
        det.note_tts(True)
        fd.speech(0.28)                     # entirely inside the 300 ms grace
        fd.quiet(0.4)
        self.assertEqual(asr.calls, 0)
        # speech after grace is heard
        fd.speech(0.5)
        fd.quiet(0.4)
        self.assertGreaterEqual(asr.calls, 1)
        self.assertEqual(det.counters["fired"], 1)

    def test_grace_boundary_fake_clock(self):
        ctx, det, asr, fd = setup("stop")
        det.note_tts(True)
        t0 = ctx.clock.now()
        fd.speech(0.2)
        self.assertEqual(det.counters["submits"], 0)
        ctx.clock.advance(0.3 - (ctx.clock.now() - t0) + 0.001)
        fd.speech(0.5, seed=2)
        fd.quiet(0.4)
        self.assertEqual(det.counters["fired"], 1)

    def test_task_running_active_without_grace(self):
        ctx, det, asr, fd = setup("ruko")
        det.note_task(True)
        fd.speech(0.4)
        fd.quiet(0.4)
        self.assertEqual(det.counters["fired"], 1)

    def test_bus_state_events(self):
        ctx, det, asr, fd = setup("stop")
        ctx.bus.publish("task.state", {"state": "running"})
        ctx.bus.drain()
        self.assertTrue(det.active())
        ctx.bus.publish("task.state", {"running": False})
        ctx.bus.drain()
        self.assertFalse(det.active())
        ctx.bus.publish("tts.start", {})
        ctx.bus.drain()
        self.assertTrue(det.active())
        ctx.bus.publish("tts.end", {})
        ctx.bus.drain()
        self.assertFalse(det.active())

    def test_wake_arms_then_expires(self):
        ctx, det, asr, fd = setup("nimbus wait")
        ctx.bus.publish("wake.hit", {})
        ctx.bus.drain()
        self.assertTrue(det.active())
        ctx.clock.advance(B.WAKE_ARM_S + 0.1)
        self.assertFalse(det.active())

    def test_latency_under_200ms(self):
        ctx, det, asr, fd = setup("stop", latency_s=0.05)
        det.note_task(True)
        fd.speech(0.4)
        fd.quiet(0.4)
        d = ctx.log.recent(1)[-1]
        self.assertLess(d.latency_ms, 200)

    def test_rate_limit(self):
        ctx, det, asr, fd = setup("stop")
        det.note_task(True)
        fd.speech(0.3)                       # fires at ~240 ms of speech
        fd.quiet(0.25)
        self.assertEqual(det.counters["fired"], 1)
        fd.speech(0.2, seed=3)               # inside 700 ms of the first fire
        fd.quiet(0.25)
        self.assertEqual(det.counters["fired"], 1)
        self.assertGreaterEqual(det.counters["rate_limited"], 1)
        ctx.clock.advance(1.0)
        fd.speech(0.4, seed=4)
        fd.quiet(0.25)
        self.assertEqual(det.counters["fired"], 2)

    def test_not_addressed_word_rejected(self):
        ctx, det, asr, fd = setup("wait")    # TV says "wait": no wake, no speaker
        det.note_tts(True)
        fd.quiet(0.4)
        fd.speech(0.5)
        fd.quiet(0.4)
        self.assertEqual(det.counters["fired"], 0)
        self.assertGreaterEqual(det.counters["rejected_unaddressed"], 1)

    def test_speaker_gate(self):
        ctx = mkctx()
        det = B.BargeDetector(ctx, asr=FakeBargeAsr("wait"), spk_fn=lambda pcm: 0.7)
        det.start(ctx)
        det.note_task(True)
        fd = Feeder(det, ctx)
        fd.speech(0.4)
        fd.quiet(0.4)
        self.assertEqual(det.counters["fired"], 1)

    def test_non_barge_speech_ignored(self):
        ctx, det, asr, fd = setup("stop by the shop")
        det.note_tts(True)
        fd.quiet(0.4)
        fd.speech(1.0)
        fd.quiet(0.4)
        self.assertEqual(det.counters["fired"], 0)
        self.assertGreaterEqual(det.counters["no_match"], 1)

    def test_asr_errors_never_propagate(self):
        class Boom:
            def decode_barge(self, pcm, timeout_s=1.0):
                raise RuntimeError("x")
        ctx = mkctx()
        det = B.BargeDetector(ctx, asr=Boom())
        det.start(ctx)
        det.note_task(True)
        fd = Feeder(det, ctx)
        fd.speech(0.4)
        fd.quiet(0.4)
        self.assertGreaterEqual(det.counters["errors"], 1)
        fd.speech(0.2)                       # still alive

    def test_returns_frame_always(self):
        ctx, det, asr, fd = setup()
        f = C.Frame(0, 0.0, T.silence(0.02))
        self.assertIs(det.process(f), f)
        det.vad_fn = lambda p: 1 / 0
        det.note_task(True)
        self.assertIs(det.process(f), f)

    def test_transcribe_fallback_interface(self):
        ctx = mkctx()
        det = B.BargeDetector(ctx, asr=T.FakeAsr(lambda u: "stop"))
        det.start(ctx)
        det.note_task(True)
        fd = Feeder(det, ctx)
        fd.speech(0.4)
        fd.quiet(0.4)
        self.assertEqual(det.counters["fired"], 1)

    def test_no_asr_degraded(self):
        ctx = mkctx()
        det = B.BargeDetector(ctx)
        det.start(ctx)
        self.assertTrue(det.health().state.startswith("degraded"))

    def test_registry(self):
        ctx = mkctx()
        self.assertIsInstance(C.build("barge", ctx), B.BargeDetector)

    def test_reset_and_stop_fast(self):
        ctx, det, asr, fd = setup()
        det.note_tts(True)
        t = time.monotonic()
        det.reset()
        det.stop()
        self.assertLess(time.monotonic() - t, 0.1)


class ThreadedWorker(unittest.TestCase):
    def test_hung_decode_does_not_block_process_and_is_replaced(self):
        ctx = mkctx(sync=False)
        gate = threading.Event()
        asr = FakeBargeAsr("stop", block=gate)
        det = B.BargeDetector(ctx, asr=asr)
        det.start(ctx)
        det.note_task(True)
        fd = Feeder(det, ctx)
        t = time.monotonic()
        fd.speech(0.4)                       # decode hangs in the worker
        self.assertLess(time.monotonic() - t, 1.0)   # process never waited
        time.sleep(0.1)
        self.assertEqual(det.counters["fired"], 0)
        # age the hung decode past the timeout, new burst gets a fresh worker
        det._busy_since = time.monotonic() - B.DECODE_TIMEOUT_S - 0.1
        asr.block = None
        fd.quiet(0.4)
        fd.speech(0.4, seed=5)
        fd.quiet(0.3)
        for _ in range(50):
            if det.counters["fired"]:
                break
            time.sleep(0.02)
        gate.set()
        self.assertGreaterEqual(det.counters["abandoned"], 1)
        self.assertEqual(det.counters["fired"], 1)
        det.stop()

    def test_threaded_fire(self):
        ctx = mkctx(sync=False)
        det = B.BargeDetector(ctx, asr=FakeBargeAsr("ruko"))
        det.start(ctx)
        det.note_tts(True)
        fd = Feeder(det, ctx)
        fd.quiet(0.4)
        fd.speech(0.5)
        fd.quiet(0.3)
        for _ in range(50):
            if det.counters["fired"]:
                break
            time.sleep(0.02)
        self.assertEqual(det.counters["fired"], 1)
        det.stop()


if __name__ == "__main__":
    unittest.main()


class Hardening(unittest.TestCase):
    def test_repeated_word_runs_still_match(self):
        for t in ("no no no", "stop stop stop", "ruko ruko ruko ruko"):
            self.assertIsNotNone(B.match_barge(t), t)

    def test_lost_tts_end_expires(self):
        ctx = mkctx()
        det = B.BargeDetector(ctx)
        det.start(ctx)
        det.note_tts(True)
        self.assertTrue(det.active())
        ctx.clock.advance(B.TTS_MAX_S + 1)
        det._expire_flags(ctx.clock.now())
        self.assertFalse(det._tts_active)

    def test_lost_task_end_expires(self):
        ctx = mkctx()
        det = B.BargeDetector(ctx)
        det.start(ctx)
        det.note_task(True)
        ctx.clock.advance(B.TASK_MAX_S + 1)
        det._expire_flags(ctx.clock.now())
        self.assertFalse(det._task_running)

    def test_hung_asr_does_not_leak_threads(self):
        ctx = mkctx(sync=False)
        gate = threading.Event()
        asr = FakeBargeAsr("stop", block=gate)
        det = B.BargeDetector(ctx, asr=asr)
        det.start(ctx)
        base = threading.active_count()
        try:
            for _ in range(8):
                det._submit(b"\0" * FB, 0.0, 0.0)
                time.sleep(0.05)
                with det._lock:
                    det._busy_since = time.monotonic() - B.DECODE_TIMEOUT_S - 1
            det._submit(b"\0" * FB, 0.0, 0.0)
            self.assertLessEqual(threading.active_count() - base, B.MAX_HUNG + 1)
            self.assertGreaterEqual(det.counters["skip_hung"], 1)
        finally:
            gate.set()
            det.stop()
