import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import threading
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening.core import Event, Frame, Phase, PhaseMachine, Verdict
from voice.listening.endpoint import (CompositeTurn, Endpoint, FakeTurn, HeuristicTurn,
                                      SmartTurnOnnx, normalize_words)

FR = C.FRAME_MS / 1000.0
TONE = T.tone(300, FR, amp=0.3)
QUIET = bytes(C.FRAME_BYTES)


class FakeVad:
    """Script of ('s'|'q', seconds) -> (Frame, vad_bool) pairs."""

    def __init__(self, script, t0=0.0):
        self.script, self.t, self.seq = script, t0, 0

    def __iter__(self):
        for kind, secs in self.script:
            for _ in range(int(round(secs / FR))):
                f = Frame(self.seq, self.t, TONE if kind == "s" else QUIET)
                self.seq += 1
                self.t += FR
                yield f, kind == "s"


def make(turn=None, partial=None, tts=False, **cfgkw):
    cfg = C.Config()
    cfg.test.sync = True
    cfg.endpoint.smart_turn = False
    ctx = T.make_ctx(cfg)
    pm = PhaseMachine(ctx.clock, cfg, ctx.bus)
    pm.fire(Event.boot_ok)
    ep = Endpoint(ctx, turn=turn if turn is not None else FakeTurn(None), partial_fn=partial,
                  phase=pm, **cfgkw)
    ep.start(ctx)
    ep.tts_active = tts
    return ep, ctx, pm


def run(ep, script, t0=0.0):
    out = []
    for f, v in FakeVad(script, t0):
        out += ep.feed(f, v)
    return out


class Basics(unittest.TestCase):
    def test_normal_turn(self):
        ep, ctx, pm = make(FakeTurn(0.9))
        out = run(ep, [("q", 1.0), ("s", 1.2), ("q", 1.0)])
        self.assertEqual(len(out), 1)
        u = out[0]
        self.assertEqual(u.source, "auto")
        self.assertFalse(u.truncated)
        self.assertAlmostEqual(u.feats["turn.complete_p"], 0.9)
        self.assertEqual(u.complete_p, 0.9)
        self.assertEqual(pm.phase, Phase.IDLE)
        self.assertGreaterEqual(u.audio_s, 1.2)
        self.assertLess(u.audio_s, 1.2 + 0.3 + 0.2 + 0.05)      # preroll + pad, not the full silence
        self.assertEqual(u.preroll_ms, 300)

    def test_speech_start_fires_phase_event(self):
        ep, ctx, pm = make(FakeTurn(0.9))
        run(ep, [("q", 0.5), ("s", 0.4)])
        self.assertEqual(pm.phase, Phase.SPEECH)
        run(ep, [("q", 1.0)], t0=0.9)
        self.assertEqual(pm.phase, Phase.IDLE)

    def test_silence_default_600(self):
        ep, *_ = make(FakeTurn(0.7))
        out = []
        n = 0
        for f, v in FakeVad([("s", 1.0), ("q", 1.5)]):
            r = ep.feed(f, v)
            if r:
                n = ep_frames(f, 1.0)
                out += r
        self.assertEqual(len(out), 1)
        self.assertAlmostEqual(n, 0.6, delta=0.03)

    def test_beats_heartbeat(self):
        ep, ctx, _ = make()
        ctx.clock.advance(10)
        self.assertIn("endpoint", ctx.beats.stale())
        run(ep, [("q", 0.1)])
        self.assertNotIn("endpoint", ctx.beats.stale())

    def test_registered(self):
        self.assertIs(C.REGISTRY["endpoint"], Endpoint)
        self.assertIsInstance(C.build("endpoint", T.make_ctx()), Endpoint)

    def test_vad_input_forms(self):
        ep, *_ = make(FakeTurn(0.9))
        out = []
        # probability form with hysteresis, object form and dict form all work
        t = 0.0
        class O:
            def __init__(s, sp): s.speech = sp
        for form in (lambda sp: 0.9 if sp else 0.05, lambda sp: O(sp), lambda sp: {"speech": sp},
                     lambda sp: "speech" if sp else "silence"):
            ep.reset()
            res = []
            for f, v in FakeVad([("s", 0.8), ("q", 1.2)]):
                res += ep.feed(f, form(v))
            self.assertEqual(len(res), 1)

    def test_energy_fallback_without_vad(self):
        ep, *_ = make(FakeTurn(0.9))
        res = []
        for f, v in FakeVad([("q", 0.5), ("s", 0.8), ("q", 1.2)]):
            res += ep.feed(f, None)
        self.assertEqual(len(res), 1)


def ep_frames(f, speech_end):
    """Silence seconds elapsed at frame f when speech ended at speech_end."""
    return f.t + FR - speech_end


class MidSentence(unittest.TestCase):
    def finalize_after(self, turn, partial=None):
        ep, *_ = make(turn, partial)
        for f, v in FakeVad([("s", 1.0), ("q", 2.0)]):
            r = ep.feed(f, v)
            if r:
                return ep_frames(f, 1.0), r[0]
        self.fail("never finalized")

    def test_incomplete_extends_toward_max(self):
        sil, u = self.finalize_after(FakeTurn(0.0))
        self.assertAlmostEqual(sil, 1.2, delta=0.03)
        self.assertEqual(u.feats["turn.complete_p"], 0.0)

    def test_halfway_p(self):
        sil, _ = self.finalize_after(FakeTurn(0.25))
        self.assertAlmostEqual(sil, 0.9, delta=0.03)

    def test_complete_p_uses_default(self):
        sil, _ = self.finalize_after(FakeTurn(0.6))
        self.assertAlmostEqual(sil, 0.6, delta=0.03)

    def test_pause_then_resume_is_one_utterance(self):
        ep, *_ = make(FakeTurn(0.1))
        out = run(ep, [("s", 0.8), ("q", 0.5), ("s", 0.8), ("q", 2.0)])
        self.assertEqual(len(out), 1)
        self.assertGreater(out[0].audio_s, 0.8 + 0.5 + 0.8 - 0.05)

    def test_heuristic_trailing_filler_extends(self):
        ep, *_ = make(CompositeTurn(None, HeuristicTurn()), partial=lambda pcm: "open the door and")
        sil = None
        for f, v in FakeVad([("s", 1.0), ("q", 2.0)]):
            if ep.feed(f, v):
                sil = ep_frames(f, 1.0)
                break
        self.assertGreater(sil, 0.9)

    def test_turn_detector_exception_falls_back(self):
        ep, *_ = make(FakeTurn(exc=RuntimeError("x")))
        out = run(ep, [("s", 1.0), ("q", 1.5)])
        self.assertEqual(len(out), 1)
        self.assertIsNone(out[0].complete_p)
        self.assertNotIn("turn.complete_p", out[0].feats)
        self.assertEqual(ep.counters["turn_errors"], 1)

    def test_turn_runs_once_per_silence_episode(self):
        turn = FakeTurn(0.9)
        ep, *_ = make(turn)
        run(ep, [("s", 1.0), ("q", 1.5)])
        self.assertEqual(len(turn.calls), 1)

    def test_hung_turn_detector_does_not_block(self):
        block = threading.Event()
        cfg_turn = FakeTurn(0.9, block=block)
        ep, ctx, pm = make(cfg_turn)
        ep._sync = False
        try:
            out = run(ep, [("s", 1.0), ("q", 2.0)])
            self.assertEqual(len(out), 1)          # finalized by frame time alone
            # a second turn while the first eval thread still hangs: still finishes
            out = run(ep, [("s", 1.0), ("q", 2.0)], t0=3.0)
            self.assertEqual(len(out), 1)
            self.assertGreaterEqual(ep.counters["eval_busy"] + ep.counters["turn_hung"], 1)
        finally:
            block.set()
            ep.wait_eval(2)

    def test_async_eval_result_is_used(self):
        ep, *_ = make(FakeTurn(0.0))
        ep._sync = False
        res = []
        for f, v in FakeVad([("s", 1.0), ("q", 0.3)]):
            res += ep.feed(f, v)
        ep.wait_eval(2)
        for f, v in FakeVad([("q", 2.0)], t0=1.3):
            f2 = Frame(f.seq + 100, f.t, f.pcm)
            res += ep.feed(f2, v)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].complete_p, 0.0)


class Caps(unittest.TestCase):
    def test_cap_at_15s_truncated_never_dropped(self):
        ep, ctx, pm = make(FakeTurn(0.9))
        out = run(ep, [("s", 16.0)])
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].truncated)
        self.assertAlmostEqual(out[0].audio_s - out[0].preroll_ms / 1000, 15.0, delta=0.05)
        self.assertEqual(ep.counters["caps"], 1)
        self.assertEqual(pm.phase, Phase.SPEECH)       # new segment already started

    def test_continuation_marked_and_audio_conserved(self):
        ep, *_ = make(FakeTurn(0.9))
        out = run(ep, [("s", 20.0), ("q", 1.5)])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[1].ctx.get("continuation_of"), out[0].id)
        total = sum(u.audio_s - u.preroll_ms / 1000 for u in out)
        self.assertGreater(total, 19.6)

    def test_phase_timeout_flush_cap(self):
        ep, ctx, pm = make(FakeTurn(0.9))
        run(ep, [("s", 2.0)])
        self.assertEqual(pm.phase, Phase.SPEECH)
        ctx.clock.advance(ctx.cfg.timeouts.speech_s + 1)
        self.assertEqual(pm.check_deadlines(), [(Phase.SPEECH, Event.timeout)])
        out = ep.flush("cap")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].truncated)
        self.assertEqual(ep.flush("cap"), [])        # idempotent

    def test_too_short_dropped_and_logged(self):
        ep, ctx, pm = make(FakeTurn(0.9))
        out = run(ep, [("q", 0.5), ("s", 0.18), ("q", 0.6), ("s", 1.0), ("q", 1.5)])
        self.assertEqual(len(out), 1)               # the real one survives
        logs = ctx.log.items
        self.assertEqual(len(logs), 1)
        d = logs[0]
        self.assertEqual(d.verdict, Verdict.IGNORE)
        self.assertEqual(d.codes(), ("too_short",))
        self.assertEqual(ep.counters["too_short"], 1)
        self.assertEqual(pm.phase, Phase.IDLE)       # never entered SPEECH for the click

    def test_tiny_blip_not_logged(self):
        ep, ctx, _ = make()
        out = run(ep, [("s", 0.04), ("q", 0.6)])
        self.assertEqual(out, [])
        self.assertEqual(ctx.log.items, [])

    def test_min_utt_enforced_when_min_speech_is_lower(self):
        ep, ctx, _ = make()
        ep._min_speech_ms = 100.0
        out = run(ep, [("s", 0.12), ("q", 1.5)])
        self.assertEqual(out, [])
        self.assertEqual(ctx.log.codes(), [("too_short",)])


class Flush(unittest.TestCase):
    def test_flush_from_idle(self):
        ep, *_ = make()
        run(ep, [("q", 0.5)])
        self.assertEqual(ep.flush("watchdog"), [])

    def test_flush_from_candidate(self):
        ep, *_ = make()
        run(ep, [("q", 0.3), ("s", 0.12)])
        self.assertEqual(ep.health().state, "running:candidate")
        out = ep.flush("ptt")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].source, "ptt")
        self.assertEqual(ep.health().state, "running:idle")

    def test_flush_from_candidate_too_short_non_ptt(self):
        ep, ctx, _ = make()
        run(ep, [("s", 0.12)])
        self.assertEqual(ep.flush("watchdog"), [])
        self.assertEqual(ctx.log.codes(), [("too_short",)])

    def test_flush_from_active_speaking(self):
        ep, *_ = make()
        run(ep, [("q", 0.3), ("s", 2.0)])
        out = ep.flush("watchdog")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].truncated)
        self.assertGreaterEqual(out[0].audio_s, 2.0)
        self.assertEqual(ep.health().state, "running:idle")
        # next turn works normally
        out = run(ep, [("q", 0.3), ("s", 1.0), ("q", 1.5)], t0=3.0)
        self.assertEqual(len(out), 1)

    def test_flush_from_active_in_silence_trims(self):
        ep, *_ = make(FakeTurn(0.0))
        run(ep, [("s", 1.0), ("q", 0.4)])
        out = ep.flush("shutdown")
        self.assertEqual(len(out), 1)
        self.assertFalse(out[0].truncated)
        self.assertLess(out[0].audio_s, 1.0 + 0.3 + 0.2)

    def test_flush_any_state_then_feed_never_wedged(self):
        for script in ([("q", 0.2)], [("s", 0.1)], [("s", 0.5)], [("s", 0.5), ("q", 0.3)]):
            ep, *_ = make()
            run(ep, script)
            ep.flush("x")
            ep.flush("x")
            out = run(ep, [("q", 0.3), ("s", 1.0), ("q", 1.5)], t0=9.0)
            self.assertEqual(len(out), 1, script)

    def test_flush_deferred_when_frame_thread_holds_lock(self):
        ep, *_ = make()
        run(ep, [("s", 1.0)])
        got = []
        ep._lock.acquire()
        try:
            t = threading.Thread(target=lambda: got.append(ep.flush("watchdog")))
            t.start()
            t.join(3)
        finally:
            ep._lock.release()
        self.assertEqual(got, [[]])
        self.assertEqual(ep.counters["flush_deferred"], 1)
        out = run(ep, [("s", 0.1)], t0=1.0)             # next frame performs the flush
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].truncated)

    def test_reset_fast_and_idempotent(self):
        ep, *_ = make()
        run(ep, [("s", 1.0)])
        ep.reset()
        ep.reset()
        self.assertEqual(ep.flush("x"), [])

    def test_tick_flushes_when_frames_stop(self):
        ep, ctx, pm = make()
        run(ep, [("s", 1.0)])
        self.assertEqual(ep.tick(), [])
        ctx.clock.advance(ep.stall_s + 0.5)
        out = ep.tick()
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].truncated)
        self.assertEqual(pm.phase, Phase.IDLE)
        self.assertEqual(ep.tick(), [])

    def test_gap_in_frame_times_finalizes(self):
        ep, *_ = make()
        run(ep, [("s", 1.0)])
        out = run(ep, [("q", 0.1)], t0=30.0)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].truncated)

    def test_device_changed_event_flushes(self):
        ep, ctx, _ = make()
        run(ep, [("s", 1.0)])
        ctx.bus.publish("device.changed", {})
        ctx.bus.drain()
        out = run(ep, [("q", 0.1)], t0=1.0)
        self.assertEqual(len(out), 1)

    def test_injected_fault_salvages_audio_and_recovers(self):
        ep, ctx, pm = make()
        run(ep, [("s", 1.0)])
        ctx.fault.arm("endpoint.feed", "raise", n=1)
        out = run(ep, [("s", 0.02)], t0=1.0)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].truncated)
        self.assertEqual(pm.phase, Phase.IDLE)
        self.assertEqual(ep.counters["faults"], 1)
        out = run(ep, [("q", 0.3), ("s", 1.0), ("q", 1.5)], t0=2.0)
        self.assertEqual(len(out), 1)

    def test_internal_error_never_escapes(self):
        ep, *_ = make()
        run(ep, [("s", 1.0)])
        ep._speech = lambda f, v: 1 / 0
        out = ep.feed(Frame(999, 1.0, TONE), True)
        self.assertEqual(len(out), 1)
        self.assertEqual(ep.counters["errors"], 1)


class PreRoll(unittest.TestCase):
    def test_preroll_contains_audio_before_vad_fired(self):
        ep, *_ = make(FakeTurn(0.9))
        marker = T.tone(800, FR, amp=0.4)
        frames = []
        seq = 0
        t = 0.0
        for _ in range(50):                               # 1 s of quiet
            frames.append((Frame(seq, t, QUIET), False)); seq += 1; t += FR
        for _ in range(10):                               # 200 ms speech audio before VAD fires
            frames.append((Frame(seq, t, marker), False)); seq += 1; t += FR
        for _ in range(60):
            frames.append((Frame(seq, t, TONE), True)); seq += 1; t += FR
        for _ in range(80):
            frames.append((Frame(seq, t, QUIET), False)); seq += 1; t += FR
        out = []
        for f, v in frames:
            out += ep.feed(f, v)
        self.assertEqual(len(out), 1)
        u = out[0]
        self.assertEqual(u.preroll_ms, 300)
        pre = u.pcm[: u.preroll_ms * 32]
        self.assertEqual(pre[-10 * C.FRAME_BYTES:], marker * 10)          # the marker is in pre-roll
        self.assertEqual(pre[: 5 * C.FRAME_BYTES], QUIET * 5)             # preceded by quiet
        self.assertAlmostEqual(u.t0, 1.0 + 0.2 - 0.3, delta=0.001)

    def test_preroll_shorter_at_stream_start(self):
        ep, *_ = make(FakeTurn(0.9))
        out = run(ep, [("q", 0.1), ("s", 1.0), ("q", 1.5)])
        self.assertEqual(out[0].preroll_ms, 100)

    def test_quick_second_utterance_gets_preroll_from_tail(self):
        ep, *_ = make(FakeTurn(0.9))
        out = run(ep, [("s", 1.0), ("q", 0.8), ("s", 1.0), ("q", 1.5)])
        self.assertEqual(len(out), 2)
        self.assertGreater(out[1].preroll_ms, 0)


class FastStop(unittest.TestCase):
    def sil(self, turn, text, **kw):
        ep, *_ = make(turn, partial=lambda pcm: text, **kw)
        for f, v in FakeVad([("s", 0.6), ("q", 2.0)]):
            r = ep.feed(f, v)
            if r:
                return ep_frames(f, 0.6), r[0]
        self.fail("no utt")

    def test_barge_word_shortens_to_400(self):
        sil, u = self.sil(FakeTurn(0.3), "stop")
        self.assertAlmostEqual(sil, 0.25, delta=0.03)
        self.assertEqual(u.feats["barge.word"], 1.0)

    def test_hindi_and_devanagari_barge_words(self):
        for w in ("ruko", "bas karo", "रुको", "Nimbus, stop!"):
            sil, _ = self.sil(FakeTurn(0.3), w)
            self.assertAlmostEqual(sil, 0.25, delta=0.03, msg=w)

    def test_complete_short_command_with_high_p(self):
        sil, _ = self.sil(FakeTurn(0.9), "volume up")
        self.assertAlmostEqual(sil, 0.25, delta=0.03)      # complete short commands close after 250 ms

    def test_scroll_follow_ons_close_fast_whatever_the_turn_model_says(self):
        for t in ("more", "up", "back to top", "stop"):
            sil, _ = self.sil(FakeTurn(0.6), t)
            self.assertAlmostEqual(sil, 0.25, delta=0.03, msg=t)

    def test_a_sentence_that_only_starts_like_a_command_keeps_the_full_pause(self):
        # live 2026-12-21: "open youtube ... and play x" was cut at the pause and only "up on YouTube." was heard
        sil, _ = self.sil(FakeTurn(0.9), "turn off the lights")
        self.assertAlmostEqual(sil, 0.6, delta=0.03)

    def test_short_command_but_low_p_keeps_default(self):
        sil, _ = self.sil(FakeTurn(0.7), "turn off the lights")
        self.assertAlmostEqual(sil, 0.6, delta=0.03)

    def test_long_text_not_shortened(self):
        sil, _ = self.sil(FakeTurn(0.95), "please set an alarm for tomorrow morning at seven o clock")
        self.assertAlmostEqual(sil, 0.6, delta=0.03)

    def test_no_shortening_when_text_ends_open(self):
        sil, _ = self.sil(FakeTurn(0.95), "turn off the")
        self.assertGreaterEqual(sil, 0.6 - 0.03)

    def test_custom_barge_words_from_config(self):
        cfg = C.Config()
        cfg.test.sync = True
        cfg.endpoint.smart_turn = False
        cfg.barge.words = ("zzz",)
        ctx = T.make_ctx(cfg)
        ep = Endpoint(ctx, turn=FakeTurn(0.3), partial_fn=lambda p: "zzz")
        ep.start(ctx)
        for f, v in FakeVad([("s", 0.6), ("q", 2.0)]):
            if ep.feed(f, v):
                self.assertAlmostEqual(ep_frames(f, 0.6), 0.25, delta=0.03)
                return
        self.fail()


class BargeBurst(unittest.TestCase):
    def test_burst_routed_to_barge_while_tts(self):
        ep, *_ = make(tts=True)
        out = run(ep, [("q", 0.4), ("s", 0.1), ("q", 0.6)])
        self.assertEqual([u.source for u in out], ["barge"])
        self.assertEqual(out[0].preroll_ms, 300)
        self.assertGreaterEqual(out[0].audio_s, 0.3 + 0.08)

    def test_burst_ignored_when_not_speaking(self):
        ep, *_ = make(tts=False)
        out = run(ep, [("q", 0.4), ("s", 0.1), ("q", 0.6)])
        self.assertEqual(out, [])

    def test_barge_disabled(self):
        ep, *_ = make(tts=True, barge_enabled=False)
        self.assertEqual(run(ep, [("s", 0.1), ("q", 0.6)]), [])

    def test_burst_then_full_speech_gives_barge_then_auto(self):
        ep, *_ = make(FakeTurn(0.9), tts=True)
        out = run(ep, [("q", 0.4), ("s", 1.0), ("q", 1.5)])
        self.assertEqual([u.source for u in out], ["barge", "auto"])

    def test_one_barge_per_run(self):
        ep, *_ = make(tts=True)
        out = run(ep, [("s", 0.2), ("q", 0.3), ("s", 0.2), ("q", 1)])
        self.assertEqual(sum(u.source == "barge" for u in out), 2)   # two separate runs

    def test_low_vad_prob_not_a_barge(self):
        ep, *_ = make(tts=True)
        res = []
        for f, v in FakeVad([("s", 0.1), ("q", 0.6)]):
            res += ep.feed(f, {"speech": v, "p": 0.55 if v else 0.0})
        self.assertEqual(res, [])

    def test_tts_bus_events_toggle(self):
        ep, ctx, _ = make()
        ctx.bus.publish("tts.start", {})
        ctx.bus.drain()
        self.assertTrue(ep.tts_active)
        ctx.bus.publish("tts.end", {})
        ctx.bus.drain()
        self.assertFalse(ep.tts_active)
        ep.stop()
        ctx.bus.publish("tts.start", {})
        ctx.bus.drain()
        self.assertFalse(ep.tts_active)


class Detectors(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_words("Hey, Nimbus!  Stop..."), ["hey", "nimbus", "stop"])

    def test_heuristic(self):
        h = HeuristicTurn()
        p = lambda s: h.complete_p(b"", s)
        self.assertIsNone(p(""))
        self.assertLess(p("open the door and"), 0.3)
        self.assertLess(p("mujhe batao lekin"), 0.3)
        self.assertLess(p("uh"), 0.2)
        self.assertLess(p("set a timer for the"), 0.4)
        self.assertLess(p("remind me to,"), 0.3)
        self.assertLess(p("खाना बनाओ और"), 0.3)
        self.assertLess(p("मुझे बताओ लेकिन"), 0.3)
        self.assertLess(p("hey nimbus"), 0.4)
        self.assertGreater(p("what time is it?"), 0.9)
        self.assertGreater(p("turn the lights on"), 0.7)
        self.assertGreater(p("light band karo"), 0.7)

    def test_composite_veto_and_fallback(self):
        c = CompositeTurn(FakeTurn(0.99), HeuristicTurn())
        self.assertLess(c.complete_p(b"x", "call mom and"), 0.4)
        self.assertEqual(c.complete_p(b"x", "call mom"), 0.99)
        self.assertEqual(CompositeTurn(None, HeuristicTurn()).complete_p(b"x", "call mom and"), 0.1 + 0.1)
        self.assertIsNone(CompositeTurn(None, HeuristicTurn()).complete_p(b"x", ""))

    def test_fake_turn_sequence(self):
        f = FakeTurn([0.1, 0.9])
        self.assertEqual([f.complete_p(b"", ""), f.complete_p(b"", ""), f.complete_p(b"", "")],
                         [0.1, 0.9, 0.9])

    def test_smart_turn_missing_model_is_graceful(self):
        s = SmartTurnOnnx(model_path="/nonexistent/model.onnx")
        self.assertIsNone(s.complete_p(T.tone(300, 1.0)))
        self.assertTrue(s.status().startswith("missing"))
        self.assertFalse(s.available())

    def test_smart_turn_log_mel_shape(self):
        try:
            import numpy  # noqa: F401
        except Exception:
            self.skipTest("numpy not installed")
        m = SmartTurnOnnx().log_mel(T.tone(300, 3.0))
        self.assertEqual(m.shape, (80, 800))
        self.assertTrue(float(m.max()) <= 2.0 and float(m.min()) >= -1.0 - 1e-3)

    @T.requires_models
    def test_smart_turn_real_model(self):
        s = SmartTurnOnnx(dirs=T.make_ctx().dirs)
        p = s.complete_p(T.speech_like(2.0))
        self.assertTrue(p is None or 0 <= p <= 1)

    def test_default_turn_without_model_reports_status(self):
        cfg = C.Config()
        ctx = T.make_ctx(cfg)
        ep = Endpoint(ctx)
        self.assertIn("audio=", ep.turn.status())
        self.assertIsNone(ep.turn.audio.complete_p(T.tone(300, 1.0)))


class Robustness(unittest.TestCase):
    def test_stuck_vad_never_hangs_and_conserves_audio(self):
        ep, *_ = make()
        out = run(ep, [("s", 40.0)])
        self.assertEqual(len(out), 2)
        self.assertTrue(all(u.truncated for u in out))

    def test_flapping_vad_never_wedges(self):
        ep, *_ = make()
        script = [("s", 0.04), ("q", 0.04)] * 200 + [("q", 2.0)]
        run(ep, script)
        self.assertEqual(ep.health().state, "running:idle")

    def test_f_gap_flag_frames_accepted(self):
        ep, *_ = make(FakeTurn(0.9))
        out = []
        for i, (f, v) in enumerate(FakeVad([("s", 1.0), ("q", 1.5)])):
            if i == 10:
                f = Frame(f.seq + 5, f.t + 0.1, f.pcm, C.F_GAP)
            out += ep.feed(f, v)
        self.assertEqual(len(out), 1)

    def test_phase_not_idle_no_illegal_noise(self):
        ep, ctx, pm = make(FakeTurn(0.9))
        pm.fire(Event.suspend)
        run(ep, [("s", 1.0), ("q", 1.5)])
        self.assertEqual(pm.phase, Phase.SUSPENDED)
        self.assertEqual(dict(pm.illegal), {})

    def test_followup_phase_enters_speech(self):
        ep, ctx, pm = make(FakeTurn(0.9))
        pm.fire(Event.followup_open)
        run(ep, [("s", 0.5)])
        self.assertEqual(pm.phase, Phase.SPEECH)

    def test_health_and_snapshot(self):
        ep, *_ = make()
        run(ep, [("s", 1.0), ("q", 1.5)])
        h = ep.health()
        self.assertTrue(h.ok)
        self.assertEqual(h.counters["utterances"], 1)
        self.assertEqual(ep.snapshot()["state"], "idle")
        ep.stop()
        self.assertFalse(ep.health().ok)


if __name__ == "__main__":
    unittest.main()


class FlappingVad(unittest.TestCase):
    """Speech over loud media reaches the endpoint as 60-160 ms bursts with 100-250 ms holes
    (VAD flapping under the soft AEC). It used to drop the candidate at every hole > 100 ms,
    logging many 'too_short' and capturing nothing."""

    @staticmethod
    def burst(pairs, lead=1.0, tail=1.2):
        script = [("q", lead)]
        for s, q in pairs:
            script += [("s", s), ("q", q)]
        script.append(("q", tail))
        return script

    def test_command_over_media_is_one_utterance(self):
        ep, ctx, pm = make(FakeTurn(0.9))
        # about 1.6 s of speech: 6 bursts with 140-240 ms holes
        out = run(ep, self.burst([(0.16, 0.14), (0.10, 0.20), (0.16, 0.24), (0.12, 0.14),
                                  (0.16, 0.20), (0.14, 0.0)]))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].source, "auto")
        self.assertEqual(ep.counters["too_short"], 0)

    def test_pre_roll_kept_when_bridging(self):
        ep, ctx, pm = make(FakeTurn(0.9))
        out = run(ep, self.burst([(0.08, 0.20), (0.12, 0.16), (0.10, 0.18), (0.12, 0.0)]))
        self.assertEqual(len(out), 1)
        self.assertGreater(out[0].preroll_ms, 0)

    def test_media_blips_alone_do_not_trigger(self):
        ep, ctx, pm = make(FakeTurn(0.9))
        # 80 ms blips every 500 ms: holes longer than the bridge, never 250 ms of speech
        out = run(ep, [("q", 1.0)] + [("s", 0.08), ("q", 0.42)] * 6 + [("q", 1.0)])
        self.assertEqual(out, [])
        self.assertEqual(ep.counters["utterances"], 0)

    def test_sparse_density_is_dropped(self):
        ep, ctx, pm = make(FakeTurn(0.9))
        # one 20 ms frame of speech every 280 ms: holes within the bridge but far too sparse
        out = run(ep, [("q", 1.0)] + [("s", 0.02), ("q", 0.26)] * 8 + [("q", 1.0)])
        self.assertEqual(out, [])
