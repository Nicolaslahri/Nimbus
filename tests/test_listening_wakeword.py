"""Tests for voice/listening/wakeword.py: FakeWake sequences, patience, bonuses,
bare wake, text wake variants, hint echo, third person, robustness."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from voice.listening.core import (FRAME_BYTES, F_GAP, Config, Frame, Mode, FeatureSet,
                                  REGISTRY, build)
from voice.listening.testing import (make_ctx, make_evidence, make_utterance, FakeClock)
from voice.listening import wakeword as W
from voice.listening.wakeword import (FakeWake, OpenWakeWordBackend, WakeWord, text_wake,
                                      wake_split)

PCM = bytes(FRAME_BYTES)


def frames(n, t0=0.0, flags=0):
    return [Frame(i, t0 + i * 0.02, PCM, flags) for i in range(n)]


def make(script=(), cfg=None, default=0.0):
    ctx = make_ctx(cfg or Config())
    fw = FakeWake(script, default)
    ww = WakeWord(backend=fw)
    ww.start(ctx)
    return ww, ctx, fw


def run(ww, n, t0=0.0, flags=0):
    for f in frames(n, t0, flags):
        ww.process(f)


class AudioPath(unittest.TestCase):
    def test_patience_two_consecutive(self):
        ww, ctx, _ = make([0.9, 0.1, 0.9, 0.1, 0.9, 0.1])
        run(ww, 6)
        self.assertEqual(ww.counters["hits"], 0)
        ww2, _, _ = make([0.9, 0.9])
        run(ww2, 2)
        self.assertEqual(ww2.counters["hits"], 1)

    def test_one_hit_per_burst_and_refractory(self):
        ww, _, _ = make([0.9] * 20)
        run(ww, 20)
        self.assertEqual(ww.counters["hits"], 1)

    def test_below_threshold_no_hit(self):
        ww, _, _ = make([0.49] * 10)
        run(ww, 10)
        self.assertEqual(ww.counters["hits"], 0)

    def test_media_bonus(self):
        ww, _, _ = make([0.58] * 4)
        run(ww, 4)
        self.assertEqual(ww.counters["hits"], 1)
        ww2, _, _ = make([0.58] * 4)
        ww2.set_mode(Mode.MEDIA)
        self.assertAlmostEqual(ww2.threshold(), 0.62)
        run(ww2, 4)
        self.assertEqual(ww2.counters["hits"], 0)
        ww3, _, _ = make([0.7] * 4)
        ww3.set_mode(Mode.GAME)
        run(ww3, 4)
        self.assertEqual(ww3.counters["hits"], 1)

    def test_tts_bonus_via_bus(self):
        ww, ctx, _ = make([0.55] * 4)
        ctx.bus.publish("tts.start", {})
        ctx.bus.drain()
        self.assertAlmostEqual(ww.threshold(), 0.6)
        run(ww, 4)
        self.assertEqual(ww.counters["hits"], 0)
        ctx.bus.publish("tts.end", {})
        ctx.bus.drain()
        self.assertAlmostEqual(ww.threshold(), 0.6)        # echo tail still covered
        self.assertAlmostEqual(ww.threshold(tts=False), 0.5)
        ww._tts_tail_until = -1.0
        self.assertAlmostEqual(ww.threshold(), 0.5)

    def test_lemon_is_not_the_name(self):
        from voice.listening.wakeword import text_wake
        for t in ("nimbu pani chahiye", "निंबू पानी दो"):
            self.assertEqual(text_wake(t).score, 0.0, t)
        self.assertEqual(text_wake("hey nimbas what time").score, 1.0)

    def test_mode_changed_via_bus(self):
        ww, ctx, _ = make()
        ctx.bus.publish("mode.changed", {"mode": "media"})
        ctx.bus.drain()
        self.assertEqual(ww.mode, Mode.MEDIA)
        ctx.bus.publish("mode.changed", {"mode": Mode.ACTIVE})
        ctx.bus.drain()
        self.assertEqual(ww.mode, Mode.ACTIVE)

    def test_lost_tts_end_expires(self):
        ww, ctx, _ = make()
        ww.set_tts_active(True)
        ctx.clock.advance(W.TTS_STALE_S + 1)
        self.assertAlmostEqual(ww.threshold(), 0.5)

    def test_bus_publish(self):
        ww, ctx, _ = make([0.9, 0.9])
        got = []
        ctx.bus.subscribe("wake.hit", got.append)
        run(ww, 2)
        ctx.bus.drain()
        self.assertEqual(len(got), 1)
        self.assertAlmostEqual(got[0]["score"], 0.9)

    def test_gap_resets_streak(self):
        ww, _, fw = make([0.9, 0.9, 0.9])
        ww.process(Frame(0, 0.0, PCM))
        ww.process(Frame(1, 0.02, PCM, F_GAP))
        self.assertEqual(ww.counters["hits"], 0)
        self.assertGreaterEqual(fw.resets, 1)

    def test_nan_and_out_of_range_scores(self):
        ww, _, _ = make([float("nan"), 5.0, 5.0])
        run(ww, 3)
        self.assertEqual(ww.counters["hits"], 1)       # 5.0 clamps to 1.0


class Attach(unittest.TestCase):
    def test_hit_attaches_to_utterance(self):
        ww, ctx, _ = make({50: 0.9, 51: 0.9})          # hit at t=1.02
        run(ww, 80)
        utt = make_utterance(1, t0=0.5, secs=2.0)
        fs = ww.compute(make_evidence(utt, "play music"))
        self.assertEqual(fs.values["wake.hit"], 1.0)
        self.assertGreater(fs.values["wake.score"], 0.8)
        self.assertIn("wake_hit", [r.code for r in fs.reasons])

    def test_hit_window_before_t0(self):
        ww, _, _ = make({50: 0.9, 51: 0.9})            # hit t=1.02
        run(ww, 60)
        late = make_utterance(1, t0=1.9, secs=1.0)     # window starts 0.9 -> includes 1.02
        self.assertEqual(ww.compute(make_evidence(late, "x")).values["wake.hit"], 1.0)

    def test_hit_outside_window(self):
        ww, _, _ = make({50: 0.9, 51: 0.9})            # hit t=1.02
        run(ww, 60)
        far = make_utterance(2, t0=3.0, secs=1.0)
        fs = ww.compute(make_evidence(far, "hello"))
        self.assertEqual(fs.values["wake.hit"], 0.0)
        before = make_utterance(3, t0=-5.0, secs=2.0)   # t1 = -3
        self.assertEqual(ww.compute(make_evidence(before, "hello")).values["wake.hit"], 0.0)

    def test_hit_consumed_once(self):
        ww, _, _ = make({10: 0.9, 11: 0.9})            # hit t=0.22
        run(ww, 30)
        a = make_utterance(1, t0=0.1, secs=2.0)
        b = make_utterance(2, t0=0.5, secs=2.0)
        self.assertEqual(ww.compute(make_evidence(a, "play")).values["wake.hit"], 1.0)
        self.assertEqual(ww.compute(make_evidence(b, "again")).values["wake.hit"], 0.0)
        self.assertEqual(ww.compute(make_evidence(a, "play")).values["wake.hit"], 1.0)  # idempotent

    def test_peak_score_without_hit(self):
        ww, _, _ = make({5: 0.4})
        run(ww, 20)
        fs = ww.compute(make_evidence(make_utterance(1, t0=0.0, secs=1.0), "hi"))
        self.assertEqual(fs.values["wake.hit"], 0.0)
        self.assertAlmostEqual(fs.values["wake.score"], 0.4)


class BareWake(unittest.TestCase):
    def test_bare_after_1_2s(self):
        ww, ctx, _ = make({10: 0.9, 11: 0.9})          # hit t=0.22
        run(ww, 40)                                    # to t=0.78
        self.assertIsNone(ww.armed(0.78))
        run(ww, 100, t0=0.8)                           # t up to 2.78
        a = ww.armed(2.0)
        self.assertIsNotNone(a)
        self.assertAlmostEqual(a.t, 0.22, places=2)
        self.assertEqual(len(ww.pop_bare()), 1)
        self.assertEqual(ww.pop_bare(), [])            # once only

    def test_not_bare_when_speech_follows(self):
        ww, _, _ = make({10: 0.9, 11: 0.9})
        run(ww, 30)
        ww.note_speech(0.9)
        run(ww, 100, t0=0.6)
        self.assertEqual(ww.counters["bare"], 0)

    def test_speech_during_wake_word_itself_does_not_count(self):
        ww, _, _ = make({10: 0.9, 11: 0.9})
        run(ww, 30)
        ww.note_speech(0.3)                             # the word "nimbus" itself
        run(ww, 100, t0=0.6)
        self.assertEqual(ww.counters["bare"], 1)

    def test_not_bare_when_utterance_has_command(self):
        ww, _, _ = make({10: 0.9, 11: 0.9})
        run(ww, 30)
        ww.compute(make_evidence(make_utterance(1, t0=0.0, secs=2.5), "play music"))
        run(ww, 100, t0=0.6)
        self.assertEqual(ww.counters["bare"], 0)

    def test_wake_word_only_utterance_still_bare(self):
        ww, _, _ = make({10: 0.9, 11: 0.9})
        run(ww, 30)
        ww.compute(make_evidence(make_utterance(1, t0=0.0, secs=0.5), "Nimbus"))
        run(ww, 100, t0=0.6)
        a = ww.armed(2.0)
        self.assertIsNotNone(a)
        self.assertEqual(a.utt_id, 1)

    def test_armed_expires_after_10s(self):
        ww, _, _ = make({10: 0.9, 11: 0.9})
        run(ww, 100)
        self.assertIsNotNone(ww.armed(2.5))
        self.assertIsNotNone(ww.armed(11.0))     # armed at ~1.42 s, valid 10 s
        self.assertIsNone(ww.armed(12.0))

    def test_consume_once(self):
        ww, _, _ = make({10: 0.9, 11: 0.9})
        run(ww, 100)
        self.assertIsNotNone(ww.consume(2.5))
        self.assertIsNone(ww.consume(2.5))

    def test_callback_and_poll_with_clock(self):
        ww, ctx, _ = make({0: 0.9, 1: 0.9})
        got = []
        ww.on_bare(got.append)
        run(ww, 3)
        self.assertEqual(ww.poll(0.5), [])
        ctx.clock.advance(5.0)
        self.assertEqual(len(ww.poll()), 1)
        self.assertEqual(len(got), 1)

    def test_bad_callback_ignored(self):
        ww, _, _ = make({0: 0.9, 1: 0.9})
        ww.on_bare(lambda a: 1 / 0)
        run(ww, 3)
        ww.poll(5.0)
        self.assertEqual(ww.counters["cb_errors"], 1)


class Robust(unittest.TestCase):
    def test_backend_exception_never_raises_and_degrades(self):
        class Boom:
            name, available = "boom", True

            def score(self, f):
                raise RuntimeError("x")

            def reset(self):
                pass
        ctx = make_ctx()
        ww = WakeWord(backend=Boom())
        ww.start(ctx)
        run(ww, 10)
        self.assertGreaterEqual(ww.counters["errors"], 5)
        self.assertEqual(ww.health().state, "degraded")
        # degraded => text wake is primary even if text_fallback were off
        ctx.cfg.wake.text_fallback = False
        fs = ww.compute(make_evidence(make_utterance(1), "nimbus play"))
        self.assertEqual(fs.values["wake.text"], 1.0)

    def test_degraded_retries_later(self):
        calls = []

        class Flaky:
            name, available = "flaky", True

            def score(self, f):
                calls.append(f.t)
                if f.t < 1.0:
                    raise RuntimeError("x")
                return 0.0

            def reset(self):
                pass
        ww = WakeWord(backend=Flaky())
        ww.start(make_ctx())
        run(ww, 50)                                    # fail, degrade
        n = len(calls)
        run(ww, 50, t0=1.0)
        self.assertEqual(len(calls), n)                # still degraded
        run(ww, 5, t0=40.0)                            # past retry_s
        self.assertGreater(len(calls), n)
        self.assertEqual(ww.health().state, "running")

    def test_fault_hook_raise_and_hang_released(self):
        ww, ctx, _ = make([0.9] * 30)
        ctx.fault.arm("wake.process", "raise", n=2)
        run(ww, 5)                                     # no exception escapes
        self.assertEqual(ctx.fault.fired["wake.process"], 2)
        ctx.fault.arm("wake.process", "hang", n=1, secs=0.05)
        run(ww, 2, t0=1.0)

    def test_slow_backend_degrades(self):
        import time as _t

        class Slow:
            name, available = "slow", True

            def score(self, f):
                _t.sleep(0.02)
                return 0.0

            def reset(self):
                pass
        ctx = make_ctx()
        ctx.cfg.wake.slow_s = 0.005          # extra field; WakeCfg is a plain dataclass
        ww = WakeWord(backend=Slow())
        ww.start(ctx)
        run(ww, 5)
        self.assertEqual(ww.health().state, "degraded")
        self.assertGreaterEqual(ww.counters["degraded_slow"], 1)

    def test_restart_and_reset(self):
        ww, _, fw = make([0.9, 0.9])
        run(ww, 2)
        ww.restart(1)
        self.assertEqual(len(ww._hits), 0)
        self.assertIsNone(ww.armed(0.0))

    def test_compute_never_raises(self):
        ww, _, _ = make()
        self.assertEqual(ww.compute(None).values, {})  # type: ignore[arg-type]

    def test_stop_unsubscribes(self):
        ww, ctx, _ = make()
        ww.stop()
        ctx.bus.publish("tts.start", {})
        ctx.bus.drain()
        self.assertFalse(ww._tts)

    def test_registered(self):
        self.assertIn("wakeword", REGISTRY)
        ctx = make_ctx()
        st = build("wakeword", ctx)
        self.assertIsInstance(st, WakeWord)
        st.start(ctx)
        self.assertEqual(st.health().state, "text_only")   # no oww model here
        self.assertIn("text wake is primary", st.backend_note)


class OwwBackend(unittest.TestCase):
    def test_not_installed_or_no_model_reports(self):
        b = OpenWakeWordBackend(model_path="/nonexistent/nimbus.onnx")
        self.assertFalse(b.load())
        self.assertFalse(b.available)
        self.assertTrue(b.reason)
        self.assertEqual(b.score(W.Frame(0, 0.0, PCM)), 0.0)

    def test_fake_model_chunks(self):
        seen = []

        class M:
            _fake = True

            def __init__(self, **kw):
                self.kw = kw

            def predict(self, x):
                seen.append(len(x))
                return {"nimbus": 0.8}
        b = OpenWakeWordBackend(model_path="m.onnx", verifier_path="v.pkl", model_factory=M)
        self.assertTrue(b.load())
        self.assertIn("custom_verifier_models", b._model.kw)
        self.assertEqual(b._model.kw["vad_threshold"], 0.5)
        s = 0.0
        for i in range(4):
            s = b.score(W.Frame(i, i * 0.02, PCM))
        self.assertEqual(seen, [1280])                 # 4 x 320 samples = one 80 ms chunk
        self.assertAlmostEqual(s, 0.8)

    def test_factory_rejecting_kwargs_falls_back(self):
        class M:
            _fake = True

            def __init__(self, wakeword_models=None, inference_framework=None):
                pass

            def predict(self, x):
                return {}
        b = OpenWakeWordBackend(model_path="m.onnx", verifier_path="v.pkl", model_factory=M)
        self.assertTrue(b.load())

    def test_factory_exception_is_not_fatal(self):
        def bad(**kw):
            raise ValueError("corrupt")
        bad._fake = True
        b = OpenWakeWordBackend(model_path="m.onnx", model_factory=bad)
        self.assertFalse(b.load())
        self.assertIn("corrupt", b.reason)

    def test_engine_text_and_missing(self):
        cfg = Config()
        cfg.wake.engine = "text"
        ctx = make_ctx(cfg)
        ww = WakeWord()
        ww.start(ctx)
        self.assertIsNone(ww.backend)


class TextWake(unittest.TestCase):
    def score(self, s):
        return text_wake(s).score

    def test_exact_start(self):
        self.assertEqual(self.score("Nimbus play some music"), 1.0)
        self.assertEqual(self.score("nimbus"), 1.0)
        self.assertEqual(self.score("Nimbus, what's the weather?"), 1.0)

    def test_variants(self):
        for s in ("Nimbas play music", "Nimbuss play music", "nim bus play music",
                  "Nembus play music", "nimbuz play music", "Nimbis play music"):
            self.assertGreaterEqual(self.score(s), 0.95, s)

    def test_devanagari(self):
        for s in ("निम्बस गाना चलाओ", "निंबस गाना चलाओ", "निम्बास गाना चलाओ", "निम्बुस मौसम बताओ",
                  "निम बस गाना चलाओ"):
            self.assertGreaterEqual(self.score(s), 0.95, s)

    def test_hindi_vocatives(self):
        r = text_wake("nimbus bhai gaana chala do")
        self.assertEqual(r.score, 1.0)
        self.assertEqual(r.after, "gaana chala do")
        r = text_wake("bhai nimbus volume kam karo")
        self.assertGreaterEqual(r.score, 0.7)
        self.assertEqual(r.after, "volume kam karo")
        r = text_wake("निम्बस भाई गाना चलाओ")
        self.assertEqual(r.score, 1.0)
        self.assertEqual(r.after, "गाना चलाओ")

    def test_leading_filler_still_start(self):
        for s in ("hey nimbus open firefox", "ok nimbus open firefox", "arre nimbus open firefox",
                  "अरे निम्बस फ़ायरफ़ॉक्स खोलो"):
            self.assertEqual(self.score(s), 1.0, s)
        self.assertEqual(text_wake("hey nimbus open firefox").after, "open firefox")

    def test_end_and_mid(self):
        self.assertEqual(self.score("play some music nimbus"), 0.7)
        self.assertEqual(self.score("play music nimbus please"), 0.7)
        self.assertEqual(self.score("so nimbus play music"), 0.7)
        r = text_wake("play some music, Nimbus.")
        self.assertEqual(r.after, "play some music.")

    def test_not_in_scanned_window(self):
        self.assertEqual(self.score("i was telling my friend yesterday about nimbus the other day ok"), 0.0)

    def test_no_wake(self):
        for s in ("play some music", "", "   ", "the weather is nice", "numbers are fun",
                  "nimble fingers", "in bus stop"):
            self.assertEqual(self.score(s), 0.0, s)

    def test_text_after_wake(self):
        self.assertEqual(text_wake("Nimbus, play some music").after, "play some music")
        self.assertEqual(text_wake("Nimbus").after, "")
        self.assertEqual(text_wake("no wake here").after, "no wake here")
        self.assertEqual(wake_split("Nimbus what time is it?"), (1.0, "what time is it?"))

    def test_hint_echo_rejected(self):
        for s in ("Nimbus Claude ChatGPT Discord Spotify", "Nimbus, Claude, ChatGPT",
                  "Nimbus Claude", "Claude ChatGPT Discord Spotify", "Nimbus Nimbus Nimbus",
                  "ChatGPT Discord Spotify Nimbus"):
            r = text_wake(s)
            self.assertEqual(r.score, 0.0, s)
        self.assertTrue(text_wake("Nimbus Claude ChatGPT Discord Spotify").hint_echo)

    def test_hint_words_in_real_command_ok(self):
        self.assertEqual(self.score("Nimbus open Spotify"), 1.0)
        self.assertEqual(self.score("Nimbus tell Claude to fix the bug"), 1.0)
        self.assertEqual(self.score("Nimbus play Spotify"), 1.0)

    def test_lone_name_is_wake(self):
        self.assertEqual(self.score("Nimbus."), 1.0)
        self.assertFalse(text_wake("Nimbus").hint_echo)

    def test_third_person_weaker(self):
        cmd = text_wake("nimbus play some music").score
        tp = text_wake("nimbus is a cool project")
        self.assertLess(tp.score, cmd)
        self.assertLess(tp.score, 0.5)
        self.assertTrue(tp.third_person)
        self.assertGreater(tp.other_addressee, 0.5)
        self.assertLess(self.score("I think nimbus is a cool project"), 0.5)
        self.assertLess(self.score("tell me about nimbus"), 0.5)
        self.assertLess(self.score("nimbus's voice is nice"), 0.5)
        self.assertLess(self.score("nimbus ek bahut accha project hai"), 0.5)

    def test_second_person_questions_not_third(self):
        self.assertEqual(self.score("nimbus is it going to rain today"), 1.0)
        self.assertEqual(self.score("nimbus is there any mail"), 1.0)

    def test_mid_long_sentence_downweighted(self):
        r = text_wake("so then nimbus can you please play some music for me")
        self.assertLess(r.score, 0.7)
        self.assertGreater(r.other_addressee, 0.0)

    def test_devanagari_and_latin_mixed_sentence(self):
        self.assertEqual(self.score("nimbus यार गाना चलाओ"), 1.0)


class ComputePath(unittest.TestCase):
    def test_compute_text_only(self):
        ctx = make_ctx()
        ww = WakeWord()
        ww.start(ctx)
        ev = make_evidence(make_utterance(1), "Nimbus play some music")
        fs = ww.compute(ev)
        self.assertIsInstance(fs, FeatureSet)
        self.assertEqual(fs.values["wake.text"], 1.0)
        self.assertNotIn("wake.hit", fs.values)             # unknown without an audio model
        self.assertEqual(ev.feats["text_after_wake"], "play some music")
        self.assertIn("wake_text", [r.code for r in fs.reasons])

    def test_compute_no_transcript(self):
        ww, _, _ = make()
        fs = ww.compute(make_evidence(make_utterance(1), None))
        self.assertNotIn("wake.text", fs.values)
        self.assertEqual(fs.values["wake.hit"], 0.0)

    def test_hint_echo_reason(self):
        ww = WakeWord()
        ww.start(make_ctx())
        fs = ww.compute(make_evidence(make_utterance(1), "Nimbus Claude ChatGPT Discord Spotify"))
        self.assertEqual(fs.values["wake.text"], 0.0)
        self.assertIn("hint_echo", [r.code for r in fs.reasons])
        self.assertNotIn("wake_text", [r.code for r in fs.reasons])

    def test_third_person_feature(self):
        ww = WakeWord()
        ww.start(make_ctx())
        fs = ww.compute(make_evidence(make_utterance(1), "nimbus is a cool project"))
        self.assertGreater(fs.values["lex.other_addressee"], 0.5)
        self.assertIn("other_addressee", [r.code for r in fs.reasons])
        fs2 = ww.compute(make_evidence(make_utterance(2), "nimbus play music"))
        self.assertNotIn("lex.other_addressee", fs2.values)

    def test_text_fallback_off_with_audio_backend(self):
        cfg = Config()
        cfg.wake.text_fallback = False
        ww, _, _ = make(cfg=cfg)
        fs = ww.compute(make_evidence(make_utterance(1), "nimbus play"))
        self.assertEqual(fs.values["wake.text"], 0.0)

    def test_features_in_vocabulary(self):
        from voice.listening.core import FEATURE_SET
        ww, _, _ = make()
        fs = ww.compute(make_evidence(make_utterance(1), "nimbus is a cool project"))
        self.assertTrue(set(fs.values) <= FEATURE_SET, set(fs.values) - FEATURE_SET)

    def test_audio_and_text_together(self):
        ww, _, _ = make({10: 0.9, 11: 0.9})
        run(ww, 30)
        fs = ww.compute(make_evidence(make_utterance(1, t0=0.0, secs=2.0), "nimbus play music"))
        self.assertEqual(fs.values["wake.hit"], 1.0)
        self.assertEqual(fs.values["wake.text"], 1.0)


if __name__ == "__main__":
    unittest.main()
