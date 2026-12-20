import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import time
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening.core import Verdict
from voice.listening import selfvoice as S


def make(clock=None, **kw):
    clk = clock or C.FakeClock(100.0)
    ctx = T.make_ctx(clock=clk)
    sv = S.SelfVoice(ctx, **kw)
    sv.start(ctx)
    return clk, ctx, sv


def speak(ctx, clk, text, secs):
    ctx.bus.publish("tts.start", {"text": text})
    ctx.bus.drain()
    clk.advance(secs)
    ctx.bus.publish("tts.end", {})
    ctx.bus.drain()


def ev_for(sv, text, t0, secs=1.5, feats=None, source="auto", seed=0):
    utt = T.make_utterance(1, t0=t0, secs=secs, source=source, seed=seed)
    return T.make_evidence(utt, text, feats=feats)


class Gate(unittest.TestCase):
    def test_tail_window(self):
        clk, ctx, sv = make()
        self.assertEqual(sv.get_vad_bias(), 0.0)
        ctx.bus.publish("tts.start", {"text": "hello there"})
        ctx.bus.drain()
        self.assertTrue(sv.tts_active())
        self.assertAlmostEqual(sv.get_vad_bias(), 0.1)
        clk.advance(2.0)
        ctx.bus.publish("tts.end", {})
        ctx.bus.drain()
        self.assertTrue(sv.tts_active())            # tail
        clk.advance(0.39)
        self.assertTrue(sv.tts_active())
        clk.advance(0.02)
        self.assertFalse(sv.tts_active())
        self.assertEqual(sv.get_vad_bias(), 0.0)

    def test_vad_bias_published_on_change_only(self):
        clk, ctx, sv = make()
        seen = []
        ctx.bus.subscribe("vad.bias", lambda p: seen.append(p["bias"]))
        sv.tts_start("hi")
        sv.process(C.Frame(0, clk.now(), bytes(640)))
        sv.tts_end()
        clk.advance(1.0)
        sv.process(C.Frame(1, clk.now(), bytes(640)))
        ctx.bus.drain()
        self.assertEqual(seen, [0.1, 0.0])

    def test_lost_tts_end_cannot_stick(self):
        clk, ctx, sv = make()
        sv.tts_start("short one")
        clk.advance(60.0)
        self.assertFalse(sv.tts_active())

    def test_reset_clears_active(self):
        clk, ctx, sv = make()
        sv.tts_start("hello")
        sv.reset()
        clk.advance(0.5)
        self.assertFalse(sv.tts_active())

    def test_utterance_ctx_annotated(self):
        clk, ctx, sv = make()
        speak(ctx, clk, "the weather is sunny", 2.0)
        utt = T.make_utterance(2, t0=clk.now() - 0.3, secs=1.0)   # inside the tail
        sv.compute(T.make_evidence(utt, "hmm"))
        self.assertTrue(utt.ctx["tts_active"])
        self.assertEqual(utt.ctx["tts_text"], "the weather is sunny")
        late = T.make_utterance(3, t0=clk.now() + 5, secs=1.0)
        sv.annotate(late)
        self.assertFalse(late.ctx["tts_active"])

    def test_rolling_text_expiry(self):
        clk, ctx, sv = make()
        speak(ctx, clk, "first reply", 1.0)
        clk.advance(20.0)
        speak(ctx, clk, "second reply", 1.0)
        self.assertEqual([t for _, t in sv.recent_texts()], ["first reply", "second reply"])
        clk.advance(15.0)
        self.assertEqual([t for _, t in sv.recent_texts()], ["second reply"])
        clk.advance(40.0)
        self.assertEqual(sv.recent_texts(), [])
        self.assertEqual(sv.overlap("second reply"), 0.0)

    def test_stop_unsubscribes(self):
        clk, ctx, sv = make()
        sv.stop()
        ctx.bus.publish("tts.start", {"text": "x"})
        ctx.bus.drain()
        self.assertFalse(sv.tts_active())

    def test_health_and_registry(self):
        ctx = T.make_ctx()
        st = C.build("selfvoice", ctx)
        self.assertIsInstance(st, C.FeatureProvider)
        st.start(ctx)
        self.assertTrue(st.health().ok)


class Fuzzy(unittest.TestCase):
    REPLY = "Right now the weather in Mumbai is sunny with a high of thirty degrees"

    def test_exact_and_partial_echo(self):
        self.assertGreaterEqual(S.fuzzy_overlap(self.REPLY, self.REPLY), 0.99)
        self.assertGreaterEqual(S.fuzzy_overlap("the weather in Mumbai is sunny with a high", self.REPLY), 0.7)

    def test_asr_errors(self):
        heard = "right now the weather in mumbai is sunny with a hi of thirty degree"
        self.assertGreaterEqual(S.fuzzy_overlap(heard, self.REPLY), 0.7)
        heard2 = "write now the whether in mumbay is sunni with a high of thirty degrees"
        self.assertGreaterEqual(S.fuzzy_overlap(heard2, self.REPLY), 0.7)

    def test_hinglish_transliteration(self):
        said = "Aapka kaam ho gaya hai, kya aur kuch chahiye"
        heard = "आपका काम हो गया है क्या और कुछ चाहिए"
        self.assertGreaterEqual(S.fuzzy_overlap(heard, said), 0.7)
        heard2 = "apka kam ho gya hai kya aur kuchh chahiye"
        self.assertGreaterEqual(S.fuzzy_overlap(heard2, said), 0.7)

    def test_unrelated_and_commands_stay_low(self):
        for cmd in ("open the browser", "play some music", "what time is it", "stop",
                    "set a timer for five minutes", "weather"):
            self.assertLess(S.fuzzy_overlap(cmd, self.REPLY), 0.7, cmd)

    def test_single_common_word_not_echo(self):
        self.assertLess(S.fuzzy_overlap("okay", "okay I will open it now"), 0.7)

    def test_romanize_and_skeleton(self):
        self.assertEqual(S.skeleton("kya"), S.skeleton("kyaa"))
        self.assertEqual(S.skeleton(S.romanize("क्या")), S.skeleton("kya"))
        self.assertEqual(S.romanize("hello"), "hello")


class Corr(unittest.TestCase):
    def setUp(self):
        self.clk, self.ctx, self.sv = make()
        self.ref_pcm = T.concat(T.speech_like(2.5, seed=3, syl_hz=3.7),
                                T.silence(0.15),
                                T.speech_like(1.5, seed=4, syl_hz=2.9, f0=170))
        self.t_ref0 = 90.0

    def provider(self, t0, t1):
        a = int(round((t0 - self.t_ref0) * 16000)) * 2
        b = int(round((t1 - self.t_ref0) * 16000)) * 2
        a = max(a, 0)
        return self.ref_pcm[a:b]

    def utt_from(self, start_s, secs, delay_s, g=0.4):
        # mic hears the reference delayed by delay_s
        t0 = self.t_ref0 + start_s + delay_s
        a = int(round(start_s * 16000)) * 2
        pcm = self.ref_pcm[a:a + int(round(secs * 16000)) * 2]
        return T.make_utterance(5, T.gain(pcm, g), t0=t0)

    def test_delayed_copy_high(self):
        self.sv.set_reference_provider(self.provider)
        for d in (0.0, 0.08, 0.2, 0.28):
            u = self.utt_from(0.5, 2.5, d)
            c = self.sv.play_corr(u)
            self.assertGreater(c, 0.8, d)

    def test_unrelated_low(self):
        self.sv.set_reference_provider(self.provider)
        other = T.speech_like(2.5, seed=9, syl_hz=5.3, f0=210)
        u = T.make_utterance(6, other, t0=self.t_ref0 + 0.5)
        self.assertLess(self.sv.play_corr(u), 0.5)

    def test_noise_residual_low(self):
        self.sv.set_reference_provider(self.provider)
        u = T.make_utterance(6, T.noise(2.5, 0.05, seed=2), t0=self.t_ref0 + 0.5)
        self.assertLess(self.sv.play_corr(u), 0.5)

    def test_no_reference_zero(self):
        u = self.utt_from(0.5, 2.0, 0.1)
        self.assertEqual(self.sv.play_corr(u), 0.0)
        self.sv.set_reference_provider(lambda a, b: None)
        self.assertEqual(self.sv.play_corr(u), 0.0)
        self.sv.set_reference_provider(lambda a, b: bytes(len(u.pcm) + 9600))   # silent ref
        self.assertEqual(self.sv.play_corr(u), 0.0)

    def test_provider_error_is_zero(self):
        def boom(a, b):
            raise RuntimeError("ring gone")
        self.sv.set_reference_provider(boom)
        self.assertEqual(self.sv.play_corr(self.utt_from(0.5, 2.0, 0.1)), 0.0)
        self.assertEqual(self.sv.counters["ref_err"], 1)

    def test_fast_enough(self):
        self.sv.set_reference_provider(self.provider)
        u = self.utt_from(0.2, 3.0, 0.1)
        self.sv.play_corr(u)
        t = time.perf_counter()
        for _ in range(5):
            self.sv.play_corr(u)
        per = (time.perf_counter() - t) / 5
        self.assertLess(per, 0.12, per)      # generous: pure python, shared CI box

    def test_compute_reports_corr_and_reason(self):
        self.sv.set_reference_provider(self.provider)
        u = self.utt_from(0.5, 2.5, 0.1)
        fs = self.sv.compute(T.make_evidence(u, "something else entirely"))
        self.assertGreater(fs.values["play.corr"], 0.75)
        self.assertIn("play_corr", [r.code for r in fs.reasons])


class Hard(unittest.TestCase):
    def test_overlap_rule(self):
        clk, ctx, sv = make()
        speak(ctx, clk, "I opened the browser for you", 2.0)
        clk.advance(1.0)                                  # past the tail, inside the grace
        fs = sv.compute(ev_for(sv, "i opened the browser for you", clk.now() - 0.5))
        self.assertEqual(fs.hard, (Verdict.IGNORE, "tts_echo"))
        self.assertGreaterEqual(fs.values["tts.overlap"], 0.7)
        fs = sv.compute(ev_for(sv, "open the calendar", clk.now() - 0.5))
        self.assertIsNone(fs.hard)
        self.assertEqual(fs.values["tts.active"], 0.0)

    def test_user_repeating_reply_later_is_a_command(self):
        clk, ctx, sv = make()
        speak(ctx, clk, "Do you want me to set a timer for five minutes", 3.0)
        clk.advance(6.0)
        fs = sv.compute(ev_for(sv, "yes set a timer for five minutes", clk.now() - 2.0))
        self.assertIsNone(fs.hard)
        self.assertEqual(fs.values["tts.overlap"], 0.0)

    def test_quick_answer_after_tts_not_blamed_on_preroll(self):
        clk, ctx, sv = make()
        speak(ctx, clk, "Which song do you want", 2.0)
        clk.advance(0.5)          # preroll (300 ms) reaches into the tail, the speech does not
        utt = T.make_utterance(1, t0=clk.now() - 0.3, secs=1.0, preroll_ms=300)
        fs = sv.compute(T.make_evidence(utt, "something calm please"))
        self.assertIsNone(fs.hard)

    def test_strong_voice_in_open_conversation_passes_during_tts(self):
        clk, ctx, sv = make()
        sv.tts_start("Here is a long story about a dragon and a knight")
        clk.advance(1.0)
        conv = C.ConvState(followup_open=True)
        e = T.make_evidence(T.make_utterance(1, t0=clk.now() - 0.8, secs=1.2), "no the other one",
                            conv=conv, feats={"spk.sim": 0.8, "spk.enrolled": 1.0})
        self.assertIsNone(sv.compute(e).hard)
        e = T.make_evidence(T.make_utterance(1, t0=clk.now() - 0.8, secs=1.2), "no the other one",
                            feats={"spk.sim": 0.8, "spk.enrolled": 1.0})
        self.assertEqual(sv.compute(e).hard, (Verdict.IGNORE, "tts_echo"))

    def test_during_tts_only_barge_passes(self):
        clk, ctx, sv = make()
        ctx.bus.publish("tts.start", {"text": "Here is a long story about a dragon and a knight"})
        ctx.bus.drain()
        clk.advance(1.0)
        t0 = clk.now() - 0.8
        fs = sv.compute(ev_for(sv, "open the calendar", t0))
        self.assertEqual(fs.hard, (Verdict.IGNORE, "tts_echo"))
        self.assertEqual(fs.values["tts.active"], 1.0)
        for w in ("stop", "wait a second", "ruko", "रुको", "nimbus stop please"):
            fs = sv.compute(ev_for(sv, w, t0))
            self.assertIsNone(fs.hard, w)
        fs = sv.compute(ev_for(sv, "anything", t0, feats={"barge.word": 1.0}))
        self.assertIsNone(fs.hard)
        fs = sv.compute(ev_for(sv, "anything", t0, source="barge"))
        self.assertIsNone(fs.hard)

    def test_wake_text_with_speaker_passes_during_tts(self):
        clk, ctx, sv = make()
        sv.tts_start("Here is a long story about a dragon and a knight")
        clk.advance(1.0)
        t0 = clk.now() - 0.8
        ok = sv.compute(ev_for(sv, "nimbus open mail", t0, feats={"wake.text": 1.0, "spk.sim": 0.7}))
        self.assertIsNone(ok.hard)
        low = sv.compute(ev_for(sv, "nimbus open mail", t0, feats={"wake.text": 1.0, "spk.sim": 0.1}))
        self.assertEqual(low.hard, (Verdict.IGNORE, "tts_echo"))
        nowake = sv.compute(ev_for(sv, "open mail", t0, feats={"spk.sim": 0.9}))
        self.assertEqual(nowake.hard, (Verdict.IGNORE, "tts_echo"))
        unk = sv.compute(ev_for(sv, "nimbus open mail", t0, feats={"wake.text": 1.0}))
        self.assertIsNone(unk.hard)                      # nobody enrolled: wake text alone
        enr = sv.compute(ev_for(sv, "nimbus open mail", t0,
                                feats={"wake.text": 1.0, "spk.enrolled": 1.0}))
        self.assertEqual(enr.hard, (Verdict.IGNORE, "tts_echo"))

    def test_ptt_never_hard_ignored(self):
        clk, ctx, sv = make()
        sv.tts_start("open the calendar now")
        fs = sv.compute(ev_for(sv, "open the calendar now", clk.now(), source="ptt"))
        self.assertIsNone(fs.hard)

    def test_no_transcript_no_hard(self):
        clk, ctx, sv = make()
        sv.tts_start("hello there my friend")
        utt = T.make_utterance(1, t0=clk.now(), secs=1.0)
        fs = sv.compute(C.Evidence(utt, None, C.ConvState(), C.Mode.ACTIVE, {}))
        self.assertIsNone(fs.hard)
        self.assertNotIn("tts.overlap", fs.values)

    def test_reasons_are_valid_codes(self):
        clk, ctx, sv = make()
        sv.tts_start("alpha beta gamma delta")
        fs = sv.compute(ev_for(sv, "alpha beta gamma delta", clk.now()))
        self.assertTrue(all(r.code in C.REASONS for r in fs.reasons))

    def test_chunked_reply_spanning_two_segments(self):
        clk, ctx, sv = make()
        speak(ctx, clk, "I found three files in your downloads folder.", 2.0)
        speak(ctx, clk, "The biggest one is a video from last week.", 2.0)
        clk.advance(0.2)
        heard = "three files in your downloads folder the biggest one is a video"
        fs = sv.compute(ev_for(sv, heard, clk.now() - 3.0, secs=3.0))
        self.assertEqual(fs.hard, (Verdict.IGNORE, "tts_echo"))


if __name__ == "__main__":
    unittest.main()
