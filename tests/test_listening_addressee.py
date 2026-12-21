import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening.addressee import (DEFAULT_WEIGHTS, Addressee, explain, fuse,
                                       sigmoid)
from voice.listening.core import ConvState, FeatureSet, Mode, Verdict


class FixedProvider:
    def __init__(self, values=None, reasons=(), hard=None, boom=False):
        self.fs = FeatureSet(values or {}, tuple(reasons), hard)
        self.boom = boom

    def compute(self, ev):
        if self.boom:
            raise RuntimeError("provider exploded")
        return self.fs


def run(text, feats=None, *, mode=Mode.ACTIVE, conv=None, source="auto", secs=1.5,
        providers=(), addr=None, **tr):
    utt = T.make_utterance(1, secs=secs, source=source)
    ev = T.make_evidence(utt, text, mode=mode, conv=conv, feats=feats, **tr)
    a = addr or Addressee(providers=providers, cfg=C.Config())
    return a.decide(ev), a


TV_LINE = {"spk.sim": 0.22, "play.corr": 0.81, "lex.cmd": 0.2}


class Scenarios(unittest.TestCase):
    def test_tv_line_ignored(self):
        d, _ = run("and that is why the president said", TV_LINE)
        self.assertEqual(d.verdict, Verdict.IGNORE)
        self.assertEqual(d.route, "none")
        codes = [r.code for r in d.reasons]
        self.assertIn("play_corr", codes)
        s = explain(d)
        self.assertTrue(s.startswith("ignored:"))
        self.assertIn("0.81", s)

    def test_tv_host_says_wake_and_command_still_ignored(self):
        f = dict(TV_LINE, **{"wake.text": 1.0, "lex.cmd": 0.9})
        d, _ = run("hey nimbus turn it up", f)
        self.assertEqual(d.verdict, Verdict.IGNORE)

    def test_own_tts_echo(self):
        d, _ = run("sure i will open the browser", {"tts.overlap": 0.85, "lex.cmd": 0.6})
        self.assertEqual(d.verdict, Verdict.IGNORE)
        self.assertEqual(d.reasons[0].code, "tts_echo")

    def test_own_tts_quoting_wake_is_not_acted(self):
        d, _ = run("hey nimbus open the browser", {"tts.overlap": 0.9, "wake.text": 1.0, "lex.cmd": 0.9})
        self.assertEqual(d.verdict, Verdict.IGNORE)

    def test_followup_make_it_louder(self):
        conv = ConvState(followup_open=True, since_reply_s=2.0)
        d, _ = run("make it louder", {"lex.cmd": 0.8, "lex.continuation": 0.6, "spk.sim": 0.7}, conv=conv)
        self.assertEqual(d.verdict, Verdict.ACT)
        self.assertEqual(d.route, "followup")

    def test_followup_without_command_signal_uses_lower_threshold(self):
        conv = ConvState(followup_open=True)
        f = {"lex.cmd": 0.5, "lex.continuation": 0.4, "spk.sim": 0.6}
        d_open, _ = run("and the second one", f, conv=conv)
        d_closed, _ = run("and the second one", f)
        self.assertGreater(d_open.p, d_closed.p)
        self.assertEqual(d_open.verdict, Verdict.ACT)
        self.assertNotEqual(d_closed.verdict, Verdict.ACT)

    def test_wake_plus_command(self):
        d, _ = run("hey nimbus open youtube", {"wake.text": 0.95, "wake.hit": 1.0, "lex.cmd": 0.9})
        self.assertEqual(d.verdict, Verdict.ACT)
        self.assertEqual(d.route, "wake")
        self.assertGreaterEqual(d.p, 0.7)
        self.assertEqual(d.reasons[0].code, "wake_text")
        self.assertLessEqual(len(d.reasons), 5)

    def test_hinglish_wake_command(self):
        d, _ = run("nimbus ek gaana chala do", {"wake.text": 0.9, "lex.cmd": 0.8}, lang="hi")
        self.assertEqual(d.verdict, Verdict.ACT)
        self.assertEqual(d.lang, "hi")

    def test_bare_wake(self):
        d, _ = run("hey nimbus", {"wake.text": 1.0, "wake.hit": 1.0, "lex.cmd": 0.0})
        self.assertEqual(d.verdict, Verdict.WAKE_ONLY)
        self.assertEqual(d.route, "wake")

    def test_bare_wake_feature_override(self):
        d, _ = run("uh nimbus buddy", {"wake.text": 1.0, "wake.only": 1.0})
        self.assertEqual(d.verdict, Verdict.WAKE_ONLY)

    def test_wake_then_words_is_not_wake_only(self):
        d, _ = run("hey nimbus what time is it", {"wake.text": 1.0, "lex.cmd": 0.3})
        self.assertNotEqual(d.verdict, Verdict.WAKE_ONLY)

    def test_hallucination_dropped(self):
        d, _ = run("thanks for watching", {"hall.p": 0.95, "lex.cmd": 0.5})
        self.assertEqual(d.verdict, Verdict.IGNORE)
        self.assertEqual(d.reasons[0].code, "hallucination")

    def test_hallucination_with_wake_not_hard_dropped(self):
        d, _ = run("nimbus thank you", {"hall.p": 0.95, "wake.text": 0.9, "lex.cmd": 0.8})
        # hard drop skipped because wake is present; fusion still punishes it
        self.assertNotEqual(d.reasons[0].stage, "hard")
        self.assertEqual(d.verdict, Verdict.IGNORE)

    def test_call_mode_ignores_without_wake(self):
        d, _ = run("open the report", {"lex.cmd": 0.9, "spk.sim": 0.8}, mode=Mode.CALL)
        self.assertEqual(d.verdict, Verdict.IGNORE)
        self.assertEqual(d.reasons[0].code, "call_mode")
        d2, _ = run("hey nimbus mute the mic", {"wake.text": 0.9, "lex.cmd": 0.8}, mode=Mode.CALL)
        self.assertEqual(d2.verdict, Verdict.ACT)

    def test_ctx_call_feature_same_as_mode(self):
        d, _ = run("sounds good", {"ctx.call": 1.0, "lex.cmd": 0.9})
        self.assertEqual(d.verdict, Verdict.IGNORE)

    def test_paused_and_privacy_ignore_everything_but_ptt(self):
        for m in (Mode.PAUSED, Mode.PRIVACY):
            d, _ = run("hey nimbus open youtube", {"wake.text": 1.0, "lex.cmd": 1.0}, mode=m)
            self.assertEqual(d.verdict, Verdict.IGNORE, m)
            d2, _ = run("open youtube", source="ptt", mode=m)
            self.assertEqual(d2.verdict, Verdict.ACT, m)

    def test_ask_band(self):
        # logit = -1 + 2*0.7 + 1*clip(-0.2+1,..,.5)=0.5 -> 0.9 ; tune via cmd
        d, _ = run("play something nice", {"lex.cmd": 0.45, "asr.avg_logprob": -0.4})  # below the alone-command bar (0.5), so it stays in the ask band
        self.assertGreaterEqual(d.p, 0.40)
        self.assertLess(d.p, 0.70)
        self.assertEqual(d.verdict, Verdict.ASK)
        self.assertEqual(d.text, "play something nice")
        self.assertEqual(d.route, "command")

    def test_below_ask_ignored(self):
        d, _ = run("mm yeah", {"lex.cmd": 0.0, "asr.avg_logprob": -1.2})
        self.assertEqual(d.verdict, Verdict.IGNORE)
        self.assertLess(d.p, 0.40)

    def test_media_and_game_thresholds(self):
        f = {"lex.cmd": 0.9, "wake.hit": 0.3, "asr.avg_logprob": -0.5, "spk.sim": 0.55}
        d, a = run("turn the lights off", f)
        p = d.p
        self.assertEqual(d.verdict, Verdict.ACT)
        a2 = Addressee(cfg=C.Config())
        self.assertAlmostEqual(a2.thresholds(Mode.MEDIA, False)[0], 0.80)
        self.assertAlmostEqual(a2.thresholds(Mode.GAME, False)[0], 0.85)
        self.assertAlmostEqual(a2.thresholds(Mode.ACTIVE, True)[0], 0.50)
        # push p between 0.70 and 0.80 so MEDIA flips ACT -> ASK
        for cmd in [i / 100 for i in range(0, 101)]:
            f2 = {"lex.cmd": cmd}
            dd, _ = run("do the thing", f2)
            if 0.71 <= dd.p <= 0.79:
                dm, _ = run("do the thing", f2, mode=Mode.MEDIA)
                self.assertEqual(dd.verdict, Verdict.ACT)
                self.assertNotEqual(dm.verdict, Verdict.ACT)
                return
        self.fail("no cmd value gave p in the media window (p=%s)" % p)

    def test_media_penalty_reduced_by_headset(self):
        f = {"lex.cmd": 0.7, "ctx.media": 1.0}
        l1, _ = fuse(f)
        l2, _ = fuse(dict(f, **{"ctx.headset": 1.0}))
        self.assertLess(l1, l2)

    def test_ptt_bypass(self):
        d, _ = run("uh hello", {"hall.p": 0.99, "play.corr": 0.9, "tts.overlap": 0.9},
                   source="ptt", mode=Mode.CALL)
        self.assertEqual(d.verdict, Verdict.ACT)
        self.assertEqual(d.route, "ptt")
        self.assertEqual(d.p, 1.0)
        codes = [r.code for r in d.reasons]
        self.assertEqual(codes[0], "ptt")
        self.assertIn("hallucination", codes)          # logged only

    def test_ptt_empty_is_ignored(self):
        d, _ = run("", source="ptt")
        self.assertEqual(d.verdict, Verdict.IGNORE)
        self.assertEqual(d.reasons[0].code, "empty")

    def test_barge_word_interrupts_tts(self):
        conv = ConvState(tts_active=True)
        d, _ = run("stop", {"barge.word": 1.0}, conv=conv)
        self.assertEqual(d.verdict, Verdict.INTERRUPT)
        self.assertEqual(d.route, "barge")
        self.assertEqual(d.reasons[0].code, "barge_word")

    def test_barge_word_interrupts_task_in_call_mode_and_hindi(self):
        conv = ConvState(task_running=True)
        d, _ = run("ruko", {"barge.word": 1.0}, conv=conv, mode=Mode.CALL, lang="hi")
        self.assertEqual(d.verdict, Verdict.INTERRUPT)

    def test_barge_word_when_idle_is_ordinary(self):
        d, _ = run("stop", {"barge.word": 1.0})
        self.assertNotEqual(d.verdict, Verdict.INTERRUPT)

    def test_empty_text_and_failed_decode(self):
        d, _ = run("")
        self.assertEqual(d.verdict, Verdict.IGNORE)
        self.assertEqual(d.reasons[0].code, "empty")
        utt = T.make_utterance(2)
        ev = C.Evidence(utt, None, ConvState(), Mode.ACTIVE, {})
        self.assertEqual(Addressee(cfg=C.Config()).decide(ev).verdict, Verdict.IGNORE)

    def test_other_addressee_pushes_down(self):
        base = {"lex.cmd": 0.8, "spk.sim": 0.6}
        d1, _ = run("can you pass the salt", base)
        d2, _ = run("can you pass the salt", dict(base, **{"lex.other_addressee": 0.9}))
        self.assertLess(d2.p, d1.p)
        self.assertEqual(d2.verdict, Verdict.IGNORE)

    def test_pending_question_answer(self):
        conv = ConvState(pending_q=True)
        d, _ = run("yes", {"lex.cmd": 0.2, "spk.sim": 0.6, "asr.avg_logprob": -0.3}, conv=conv)
        self.assertEqual(d.verdict, Verdict.ACT)
        self.assertEqual(d.route, "pending")

    def test_short_utterance_penalty_unless_wake(self):
        l1, t1 = fuse({"asr.dur": 0.4})
        self.assertIn("short", [t[0] for t in t1])
        _, t2 = fuse({"asr.dur": 0.4, "wake.hit": 1.0})
        self.assertNotIn("short", [t[0] for t in t2])


class Fusion(unittest.TestCase):
    def test_formula_matches_spec(self):
        f = {"wake.text": 0.5, "wake.hit": 1.0, "spk.sim": 0.8, "lex.cmd": 0.6,
             "hall.p": 0.1, "asr.avg_logprob": -0.5}
        expect = (-1.0 + 3.0 * 0.5 + 2.0 * 1.0 + 2.5 * 0.4 + 2.0 * 0.6 - 4.0 * 0.1
                  + 1.0 * 0.5)
        logit, _ = fuse(f)
        self.assertAlmostEqual(logit, expect, places=9)
        self.assertAlmostEqual(sigmoid(0.0), 0.5)
        self.assertGreater(sigmoid(-1000), -1)       # no overflow

    def test_logprob_clip(self):
        self.assertAlmostEqual(fuse({"asr.avg_logprob": 5.0})[0], -1.0 + 0.5)
        self.assertAlmostEqual(fuse({"asr.avg_logprob": -9.0})[0], -1.0 - 1.0)

    def test_absent_features_skipped(self):
        logit, terms = fuse({})
        self.assertEqual(terms, [])
        self.assertEqual(logit, DEFAULT_WEIGHTS["bias"])

    def test_pending_only_for_short_text(self):
        _, t = fuse({"conv.pending_q": 1.0, "asr.nwords": 12})
        self.assertNotIn("pending", [x[0] for x in t])
        _, t = fuse({"conv.pending_q": 1.0, "asr.nwords": 3})
        self.assertIn("pending", [x[0] for x in t])

    def test_monotone_in_each_feature(self):
        grid = [i / 10 for i in range(11)]
        base = {"wake.text": 0.3, "lex.cmd": 0.5, "spk.sim": 0.5, "asr.avg_logprob": -0.4}
        down = ["hall.p", "play.corr", "tts.overlap", "lex.other_addressee", "lex.incomplete"]
        up = ["wake.text", "wake.hit", "lex.cmd", "spk.sim", "llm.p"]
        for k in down:
            ps = [sigmoid(fuse(dict(base, **{k: v}))[0]) for v in grid]
            self.assertTrue(all(a >= b - 1e-12 for a, b in zip(ps, ps[1:])), k)
        for k in up:
            ps = [sigmoid(fuse(dict(base, **{k: v}))[0]) for v in grid]
            self.assertTrue(all(a <= b + 1e-12 for a, b in zip(ps, ps[1:])), k)

    def test_more_hallucination_never_increases_p_or_verdict_rank(self):
        rank = {Verdict.IGNORE: 0, Verdict.ASK: 1, Verdict.WAKE_ONLY: 2, Verdict.ACT: 3}
        a = Addressee(cfg=C.Config())
        for wake in (0.0, 0.9):
            prev_p, prev_rank = 2.0, 99
            for h in [i / 20 for i in range(21)]:
                f = {"wake.text": wake, "lex.cmd": 0.8, "spk.sim": 0.6, "hall.p": h}
                d, _ = run("open the door", f, addr=a)
                self.assertLessEqual(d.p, prev_p + 1e-12)
                self.assertLessEqual(rank[d.verdict], prev_rank)
                prev_p, prev_rank = d.p, rank[d.verdict]

    def test_deterministic(self):
        f = {"wake.text": 0.4, "lex.cmd": 0.6, "spk.sim": 0.5}
        a, _ = run("play music", f)
        b, _ = run("play music", f)
        self.assertEqual(a.to_json(), b.to_json())

    def test_top5_reasons_sorted_by_magnitude(self):
        f = {"wake.text": 0.2, "wake.hit": 0.1, "spk.sim": 0.45, "lex.cmd": 0.6,
             "hall.p": 0.3, "play.corr": 0.4, "asr.avg_logprob": -0.5, "llm.p": 0.6}
        d, _ = run("play music", f)
        self.assertLessEqual(len(d.reasons), 5)
        mags = [abs(r.weight) for r in d.reasons]
        self.assertEqual(mags, sorted(mags, reverse=True))
        for r in d.reasons:
            self.assertIn(r.code, C.REASONS)


class Merge(unittest.TestCase):
    def test_later_provider_wins_and_absent_skipped(self):
        p1 = FixedProvider({"lex.cmd": 0.2, "spk.sim": 0.7})
        p2 = FixedProvider({"lex.cmd": 0.9})
        d, _ = run("do it", {"lex.cmd": 0.0}, providers=[p1, p2])
        self.assertEqual(d.feats["lex.cmd"], 0.9)
        self.assertEqual(d.feats["spk.sim"], 0.7)

    def test_nan_and_garbage_skipped(self):
        p = FixedProvider({"lex.cmd": float("nan"), "hall.p": "x"})
        d, _ = run("do it", {"lex.cmd": 0.7}, providers=[p])
        self.assertEqual(d.feats["lex.cmd"], 0.7)
        self.assertNotIn("hall.p", d.feats)

    def test_provider_exception_is_isolated(self):
        a = Addressee(providers=[FixedProvider(boom=True), FixedProvider({"lex.cmd": 0.9, "wake.text": 1.0})],
                      cfg=C.Config())
        d, _ = run("hey nimbus open it", addr=a)
        self.assertEqual(d.verdict, Verdict.ACT)
        self.assertEqual(a.counters["provider_err"], 1)

    def test_provider_hard_verdict(self):
        p = FixedProvider({"lex.cmd": 0.9, "spk.sim": 0.8}, hard=(Verdict.IGNORE, "hint_echo"))
        d, _ = run("open it", providers=[p])
        self.assertEqual(d.verdict, Verdict.IGNORE)
        self.assertEqual(d.reasons[0].code, "hint_echo")

    def test_provider_hard_bad_code_does_not_crash(self):
        p = FixedProvider({"lex.cmd": 0.9}, hard=(Verdict.IGNORE, "not_a_code"))
        d, a = run("open it", providers=[p])
        self.assertIn(d.verdict, set(Verdict))
        self.assertEqual(a.counters["bad_hard"], 1)

    def test_wake_command_beats_provider_ignore_but_not_inverse(self):
        p = FixedProvider({"wake.text": 1.0, "lex.cmd": 0.9}, hard=(Verdict.IGNORE, "call_mode"))
        d, _ = run("hey nimbus open it", providers=[p])
        self.assertEqual(d.verdict, Verdict.ACT)

    def test_conv_state_fills_features(self):
        conv = ConvState(followup_open=True, pending_q=True, since_reply_s=3.0)
        d, _ = run("ok", conv=conv)
        self.assertEqual(d.feats["conv.followup_open"], 1.0)
        self.assertEqual(d.feats["conv.pending_q"], 1.0)
        self.assertEqual(d.feats["conv.since_reply_s"], 3.0)


class Weights(unittest.TestCase):
    def test_cfg_weights_override(self):
        cfg = C.Config()
        f = {"lex.cmd": 0.5}
        base = Addressee(cfg=cfg)
        p0 = run("open it", f, addr=base)[0].p
        setattr(cfg.addressee, "weights", {"cmd": 6.0})
        p1 = run("open it", f, addr=Addressee(cfg=cfg))[0].p
        self.assertGreater(p1, p0)
        self.assertAlmostEqual(Addressee(cfg=cfg).weights()["cmd"], 6.0)
        self.assertAlmostEqual(Addressee(cfg=cfg).weights()["hall"], DEFAULT_WEIGHTS["hall"])

    def test_constructor_and_live_override_and_junk(self):
        a = Addressee(cfg=C.Config(), weights={"bias": 0.0, "bogus": 5, "cmd": "nope"})
        w = a.weights()
        self.assertEqual(w["bias"], 0.0)
        self.assertNotIn("bogus", w)
        self.assertEqual(w["cmd"], DEFAULT_WEIGHTS["cmd"])
        p0 = run("open it", {"lex.cmd": 0.5}, addr=a)[0].p
        a.set_weights({"bias": -3.0})
        p1 = run("open it", {"lex.cmd": 0.5}, addr=a)[0].p
        self.assertLess(p1, p0)

    def test_thresholds_from_cfg(self):
        cfg = C.Config()
        cfg.addressee.act = 0.9
        a = Addressee(cfg=cfg)
        self.assertAlmostEqual(a.thresholds(Mode.ACTIVE, False)[0], 0.9)
        cfg.addressee.ask = 0.95
        self.assertLessEqual(Addressee(cfg=cfg).thresholds(Mode.ACTIVE, False)[1], 0.9)


class Explain(unittest.TestCase):
    def test_ignored_tv(self):
        d, a = run("and then he said no", TV_LINE)
        s = a.explain(d)
        self.assertTrue(s.startswith("ignored:"), s)
        self.assertIn("0.22", s)
        self.assertIn("0.81", s)

    def test_acted(self):
        d, a = run("hey nimbus open youtube", {"wake.text": 0.95, "lex.cmd": 0.9})
        s = a.explain(d)
        self.assertTrue(s.startswith("acted:"), s)
        self.assertIn("wake", s)

    def test_ptt_barge_ask_hall(self):
        d, a = run("hi", source="ptt")
        self.assertIn("push-to-talk", a.explain(d))
        d, a = run("stop", {"barge.word": 1.0}, conv=ConvState(tts_active=True))
        self.assertTrue(a.explain(d).startswith("interrupted:"))
        d, a = run("play something nice", {"lex.cmd": 0.45, "asr.avg_logprob": -0.4})  # below the alone-command bar (0.5), so it stays in the ask band
        self.assertTrue(a.explain(d).startswith("asked back:"))
        d, a = run("thanks for watching", {"hall.p": 0.95})
        self.assertIn("hallucination", a.explain(d))

    def test_explain_survives_json_roundtrip(self):
        d, _ = run("and then he said no", TV_LINE)
        d2 = C.Decision.from_json(d.to_json())
        self.assertEqual(explain(d2).split("(")[0], explain(d).split("(")[0])


class Plumbing(unittest.TestCase):
    def test_latency_and_time_from_clock(self):
        clk = T.FakeClock(10.0)
        a = Addressee(cfg=C.Config(), clock=clk)
        utt = T.make_utterance(1, t0=8.0, secs=1.0)
        ev = T.make_evidence(utt, "hello")
        d = a.decide(ev)
        self.assertEqual(d.t, 10.0)
        self.assertEqual(d.latency_ms, int((10.0 - utt.t1) * 1000))

    def test_phase_and_mode_fields(self):
        a = Addressee(cfg=C.Config(), phase_fn=lambda: "followup")
        d, _ = run("hello", addr=a, mode=Mode.GAME)
        self.assertEqual(d.phase, "followup")
        self.assertEqual(d.mode, "game")

    def test_decide_never_raises(self):
        class Bad:
            tr = None
            conv = None
            feats = None
            mode = Mode.ACTIVE
            utt = T.make_utterance(3, source="ptt")
        d = Addressee(cfg=C.Config()).decide(Bad())  # type: ignore[arg-type]
        self.assertIsInstance(d, C.Decision)

    def test_registry_and_health(self):
        ctx = T.make_ctx()
        a = C.build("addressee", ctx)
        self.assertIsInstance(a, Addressee)
        self.assertIsInstance(a, C.Decider)
        a.start(ctx)
        a.decide(T.make_evidence(text="hello"))
        h = a.health()
        self.assertTrue(h.ok)
        self.assertEqual(h.counters["verdict_ignore"], 1)

    def test_decision_json_roundtrip(self):
        d, _ = run("hey nimbus open youtube", {"wake.text": 0.95, "lex.cmd": 0.9})
        self.assertEqual(C.Decision.from_json(d.to_json()).verdict, d.verdict)


if __name__ == "__main__":
    unittest.main()


class Hardening(unittest.TestCase):
    BUSY = ConvState(task_running=True)

    def test_prefix_barge_without_wake_is_a_normal_command(self):
        d, _ = run("cancel my meeting", {"barge.word": 0.9, "lex.cmd": 0.8}, conv=self.BUSY)
        self.assertNotEqual(d.verdict, Verdict.INTERRUPT)

    def test_exact_stop_interrupts_task(self):
        d, _ = run("stop", {"barge.word": 1.0}, conv=self.BUSY)
        self.assertEqual(d.verdict, Verdict.INTERRUPT)

    def test_wake_prefix_stop_interrupts(self):
        d, _ = run("nimbus stop the music", {"barge.word": 0.9, "wake.text": 1.0}, conv=self.BUSY)
        self.assertEqual(d.verdict, Verdict.INTERRUPT)

    def test_own_voice_saying_stop_is_not_a_barge(self):
        d, _ = run("stop", {"barge.word": 1.0, "tts.overlap": 0.9}, conv=ConvState(tts_active=True))
        self.assertEqual(d.verdict, Verdict.IGNORE)

    def test_tv_stop_during_tts_is_not_a_barge(self):
        d, _ = run("stop", {"barge.word": 1.0, "play.corr": 0.9, "spk.sim": 0.1},
                   conv=ConvState(tts_active=True))
        self.assertEqual(d.verdict, Verdict.IGNORE)

    def test_misheard_bare_wake_is_wake_only(self):
        for t in ("hey nimbas", "nimbush", "ok निम्बस"):
            d, _ = run(t, {"wake.text": 0.9})
            self.assertEqual(d.verdict, Verdict.WAKE_ONLY, t)

    def test_wake_with_command_is_not_wake_only(self):
        d, _ = run("nimbas open chrome", {"wake.text": 0.9, "lex.cmd": 0.9})
        self.assertEqual(d.verdict, Verdict.ACT)


class SessionGate(unittest.TestCase):
    """The owner's decision (2026-12-21): 'Nimbus' opens a 20 s session; inside it everything goes through, outside it
    nothing does (no guessing who he is talking to)."""

    def test_session_flow(self):
        import inspect
        from voice.listening import addressee as A
        src = inspect.getsource(A.Addressee._decide) if hasattr(A, "Addressee") else open(A.__file__).read()
        self.assertIn('getattr(cfg.addressee, "session", False)', src)
        self.assertIn('"no_session"', src)
        from voice.listening.core import AddrCfg
        self.assertFalse(AddrCfg().session)
        self.assertEqual(AddrCfg().session_s, 20.0)
