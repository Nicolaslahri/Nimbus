import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import math
import os
import tempfile
import threading
import unittest

import numpy as np

from voice.listening import core as C
from voice.listening import harness as H
from voice.listening import testing as T
from voice.listening.core import F_GAP, FRAME_BYTES, SR, FakeClock, Phase, Verdict


def seg_db(scn, t0, t1):
    pcm = scn.render(t1)
    a = int(t0 * SR) * 2
    b = int(t1 * SR) * 2
    return H.rms_db(pcm[a:b])


class Audio(unittest.TestCase):
    def test_say_level_is_accurate(self):
        for db in (-30.0, -20.0, -12.0):
            s = H.Scenario().silence(0.5).say("nimbus open chrome", db=db)
            ev = s.audio[0]
            self.assertAlmostEqual(seg_db(s, ev.t0, ev.t1), db, delta=0.3)

    def test_noise_bed_snr_sets_level_relative_to_speech(self):
        s = H.Scenario().noise(snr=10, color="pink").silence(3.0)
        self.assertAlmostEqual(seg_db(s, 0.5, 2.5), -30.0, delta=0.5)
        s2 = H.Scenario().noise(db=-40, color="white").silence(3.0)
        self.assertAlmostEqual(seg_db(s2, 0.5, 2.5), -40.0, delta=0.5)

    def test_sources_mix_by_power(self):
        s = H.Scenario()
        s.say("one two three", db=-20, advance=False)
        s.tv("the weather tonight", db=-20, advance=False, dur=s.audio[0].dur)
        both = seg_db(s, 0.0, s.audio[0].dur)
        self.assertAlmostEqual(both, -20 + 3.0, delta=1.2)       # two uncorrelated -20 dB sources

    def test_speech_has_syllable_modulation_not_a_tone(self):
        x = H.synth_speech("nimbus open chrome please", "user")
        self.assertAlmostEqual(H.rms_db(x), 0.0, delta=0.1)
        env = np.abs(x[: len(x) // 320 * 320].reshape(-1, 320)).mean(axis=1)
        self.assertGreater(env.max() / (env.min() + 1e-6), 8)
        self.assertNotEqual(H.synth_speech("a b", "user").tobytes(), H.synth_speech("a b", "other").tobytes())

    def test_render_is_deterministic_and_clone_identical(self):
        def build():
            return (H.Scenario(seed=7).noise(snr=15, color="pink").silence(0.3).say("nimbus hello there")
                    .tv("news at ten", db=-12).tts("done", wake_gap=0.2))
        a, b = build(), build()
        self.assertEqual(a.render(), b.render())
        self.assertEqual(a.render(), a.clone().render())

    def test_frames_shape_and_timing(self):
        s = H.Scenario().silence(1.0).say("hi", dur=0.5)
        fr = list(s.frames())
        self.assertEqual(len(fr), int(math.ceil(s.duration / 0.02)))
        self.assertTrue(all(len(f.pcm) == FRAME_BYTES for f in fr))
        self.assertEqual([f.seq for f in fr[:3]], [0, 1, 2])
        self.assertAlmostEqual(fr[50].t, 1.0)

    def test_block_boundaries_do_not_change_audio(self):
        s = H.Scenario().silence(0.7).say("nimbus this crosses a block boundary", db=-18)
        whole = np.frombuffer(s.render(), "<i2")
        parts = np.concatenate([np.frombuffer(f.pcm, "<i2") for f in s.frames()])
        self.assertTrue(np.array_equal(whole, parts))

    def test_wav_event_and_wavreplay_resample(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.wav")
            T.write_wav(p, H.to_pcm(H.set_rms_db(H.synth_speech("hello there friend"), -22)))
            s = H.Scenario().wav(p, text="hello there friend")
            self.assertAlmostEqual(s.audio[0].dur, H.speech_duration("hello there friend"), places=2)
            rep = H.WavReplay(p, offset=0.5)
            n = sum(1 for _ in rep.frames())
            self.assertAlmostEqual(n * 0.02, H.speech_duration("hello there friend") - 0.5, delta=0.05)
            import wave
            p8 = os.path.join(d, "c8.wav")
            with wave.open(p8, "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
                w.writeframes(np.zeros(8000, "<i2").tobytes())
            self.assertEqual(len(H.load_wav_np(p8)), SR)


class Spec(unittest.TestCase):
    def test_spec_roundtrip_and_shorthand(self):
        s = H.Scenario("x").silence(1).say("nimbus open chrome", voice="user").expect(Verdict.ACT, text_has="chrome")
        s2 = H.Scenario.from_spec(s.to_spec())
        self.assertEqual(s.render(), s2.render())
        self.assertEqual(s2.expects[0].verdicts(), (Verdict.ACT,))
        j = H.Scenario.from_spec([["silence", 1], ["say", "nimbus hi", {"voice": "user"}],
                                  ["expect", {"verdict": "act"}]])
        self.assertEqual(len(j.audio), 1)
        with self.assertRaises(ValueError):
            H.Scenario.from_spec([["__init__"]])

    def test_dsl_cursor_and_events(self):
        s = (H.Scenario().silence(2).say("nimbus open chrome").tv("news", db=-6).tts("Done", wake_gap=0.4)
             .at(5.0).fault("asr.decode", "hang"))
        self.assertEqual(s.audio[0].t0, 2.0)
        tts = [e for e in s.audio if e.kind == "tts"][0]
        self.assertTrue(any(c.kind == "bus" and c.args["topic"] == "tts.start" and c.t == tts.t0 for c in s.ctl))
        self.assertTrue(any(c.kind == "bus" and c.args["topic"] == "tts.end" and c.t == tts.t1 for c in s.ctl))
        f = [c for c in s.ctl if c.kind == "fault"][0]
        self.assertEqual((f.t, f.args["kind"], f.inject), (5.0, "hang", "asr.decode"))
        self.assertEqual(s.t, 5.0)

    def test_truth_orders_by_overlap(self):
        s = H.Scenario().say("one two", advance=False).at(0.5).tv("three", dur=0.2)
        self.assertEqual(s.truth(0.0, 1.0)[0].kind, "say")


class Sources(unittest.TestCase):
    def test_fast_mode_advances_fake_clock_per_frame(self):
        clk = FakeClock()
        src = H.ScriptedSource(H.Scenario().silence(1.0), clock=clk)
        last = 0.0
        for f in src.frames():
            self.assertAlmostEqual(clk.now(), f.t)
            last = f.t
        self.assertAlmostEqual(last, 0.98)
        self.assertTrue(src.exhausted)

    def test_stall_drops_frames_marks_gap_and_runs_idle_hook(self):
        clk, idle = FakeClock(), []
        src = H.ScriptedSource(H.Scenario().silence(6.0), clock=clk, stall_at=(2.0, 3.0),
                               on_idle=lambda: idle.append(clk.now()))
        fr = list(src.frames())
        ts = [f.t for f in fr]
        self.assertFalse(any(2.0 <= t < 5.0 - 1e-6 for t in ts))
        gap = [f for f in fr if f.flags & F_GAP]
        self.assertEqual(len(gap), 1)
        self.assertAlmostEqual(gap[0].t, 5.0)
        self.assertGreater(len(idle), 100)                    # watchdogs ran during the stall
        self.assertTrue(all(2.0 <= t <= 5.0 for t in idle))

    def test_eof_then_reopen_loses_downtime(self):
        clk = FakeClock()
        src = H.ScriptedSource(H.Scenario().silence(6.0), clock=clk, eof_at=2.0)
        first = list(src.frames())
        self.assertTrue(src.ended)
        self.assertFalse(src.exhausted)
        self.assertAlmostEqual(first[-1].t, 1.98)
        clk.advance(1.0)
        src.reopen()
        rest = list(src.frames())
        self.assertTrue(rest[0].flags & F_GAP)
        self.assertGreaterEqual(rest[0].t, 2.98)
        self.assertTrue(src.exhausted)

    def test_device_change_event_and_gap(self):
        events = []
        src = H.ScriptedSource(H.Scenario().silence(3.0), clock=FakeClock(), device_change_at=1.0,
                               device_gap_s=0.3, on_event=lambda t, p: events.append(t))
        fr = list(src.frames())
        self.assertEqual(events, ["device.changed"])
        self.assertFalse(any(1.0 <= f.t < 1.3 - 1e-6 for f in fr))

    def test_accepts_bytes_arrays_and_frames(self):
        pcm = T.silence(0.2)
        for data in (pcm, np.zeros(3200, "<i2"), np.zeros(3200, np.float32), T.to_frames(pcm)):
            self.assertEqual(len(list(H.ScriptedSource(data).frames())), 10)


class Faults(unittest.TestCase):
    def test_raise_n_times_then_clear(self):
        h = H.HarnessFaultHook()
        h.arm("p", "raise", n=2)
        for _ in range(2):
            with self.assertRaises(C.InjectedFault):
                h.hit("p")
        h.hit("p")
        self.assertEqual((h.fired["p"], h.hits["p"]), (2, 2))
        self.assertFalse(h.armed("p"))

    def test_crash_process_is_distinct_and_still_an_injected_fault(self):
        h = H.HarnessFaultHook()
        h.arm("asr.decode", "crash_process")
        with self.assertRaises(H.ProcessCrash) as cm:
            h.hit("asr.decode")
        self.assertIsInstance(cm.exception, C.InjectedFault)
        self.assertEqual(cm.exception.exit_code, -9)

    def test_unknown_kind_rejected(self):
        with self.assertRaises(ValueError):
            H.HarnessFaultHook().arm("p", "explode")

    def test_sleep_uses_the_fake_clock(self):
        clk = FakeClock()
        h = H.HarnessFaultHook(clk)
        h.arm("p", "sleep", secs=2.0)
        done = threading.Event()
        threading.Thread(target=lambda: (h.hit("p"), done.set()), daemon=True).start()
        self.assertTrue(clk.wait_for_sleepers(1))
        self.assertFalse(done.is_set())
        clk.advance(2.0)
        self.assertTrue(done.wait(2))

    def test_hang_blocks_until_release_or_disarm(self):
        for how in ("release", "disarm"):
            h = H.HarnessFaultHook()
            h.arm("p", "hang")
            done = threading.Event()
            threading.Thread(target=lambda: (h.hit("p"), done.set()), daemon=True).start()
            self.assertFalse(done.wait(0.1))
            getattr(h, how)()
            self.assertTrue(done.wait(2), how)

    def test_hang_with_secs_times_out(self):
        h = H.HarnessFaultHook()
        h.arm("p", "hang", secs=0.05)
        done = threading.Event()
        threading.Thread(target=lambda: (h.hit("p"), done.set()), daemon=True).start()
        self.assertTrue(done.wait(2))

    def test_take_never_blocks(self):
        h = H.HarnessFaultHook()
        h.arm("p", "hang")
        h.arm("p", "sleep", secs=9)
        self.assertEqual(h.take("p"), ("hang", 0.0))
        self.assertEqual(h.take("p"), ("sleep", 9))
        self.assertIsNone(h.take("p"))
        self.assertIsNone(h.take("other"))

    def test_unarmed_is_free(self):
        h = H.HarnessFaultHook()
        h.hit("anything")
        self.assertEqual(sum(h.hits.values()), 0)


class Fixtures(unittest.TestCase):
    def test_make_ctx_defaults(self):
        ctx = H.make_ctx()
        self.assertIsInstance(ctx.clock, FakeClock)
        self.assertIsInstance(ctx.fault, H.HarnessFaultHook)
        self.assertIsInstance(ctx.log, H.RecordingSink)
        self.assertTrue(ctx.cfg.test.sync)
        self.assertEqual(ctx.cfg.test.seed, 1234)
        self.assertEqual(H.make_ctx(seed=5).rng.random(), H.make_ctx(seed=5).rng.random())

    def test_make_ctx_overrides_do_not_mutate_input_config(self):
        base = C.Config()
        ctx = H.make_ctx(cfg=base, overrides={"timeouts": {"speech_s": 3.0}}, seed=9)
        self.assertEqual(ctx.cfg.timeouts.speech_s, 3.0)
        self.assertEqual(base.timeouts.speech_s, 15.0)
        self.assertEqual(base.test.seed, 1234)
        self.assertEqual(H.make_ctx(cfg={"vad": {"on": 0.7}}).cfg.vad.on, 0.7)

    def test_make_ctx_accepts_custom_fault_and_clock(self):
        clk, fh = FakeClock(10.0), C.FaultHook()
        ctx = H.make_ctx(clock=clk, fault=fh)
        self.assertIs(ctx.fault, fh)
        self.assertEqual(ctx.clock.now(), 10.0)

    def test_recording_sink(self):
        s = H.RecordingSink()
        s.emit(C.make_decision(1, Verdict.ACT))
        s.emit(C.make_decision(1, Verdict.IGNORE))
        s.emit(C.make_decision(2, Verdict.IGNORE))
        self.assertEqual(s.duplicates(), [1])
        self.assertEqual(len(s.acted()), 1)
        self.assertEqual(s.ids(), [1, 1, 2])


class Math(unittest.TestCase):
    def test_clopper_pearson_known_values(self):
        lo, hi = H.clopper_pearson(0, 10)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 1 - 0.025 ** 0.1, places=6)         # 0.3085
        lo, hi = H.clopper_pearson(5, 10)
        self.assertAlmostEqual(lo, 0.18709, places=4)
        self.assertAlmostEqual(hi, 0.81291, places=4)
        lo, hi = H.clopper_pearson(1, 100)
        self.assertAlmostEqual(lo, 0.000253, places=5)
        self.assertAlmostEqual(hi, 0.05446, places=4)
        lo, hi = H.clopper_pearson(10, 10)
        self.assertEqual(hi, 1.0)
        self.assertAlmostEqual(lo, 0.025 ** 0.1, places=6)
        self.assertEqual(H.clopper_pearson(0, 0), (0.0, 1.0))
        lo90, hi90 = H.clopper_pearson(5, 10, alpha=0.10)
        self.assertGreater(lo90, 0.1871)
        self.assertLess(hi90, 0.8129)

    def test_clopper_pearson_covers_the_point_estimate_and_orders(self):
        for n in (1, 7, 50, 400):
            for k in range(0, n + 1, max(1, n // 6)):
                lo, hi = H.clopper_pearson(k, n)
                self.assertLessEqual(lo, k / n + 1e-12)
                self.assertGreaterEqual(hi, k / n - 1e-12)

    def test_poisson_interval(self):
        lo, hi = H.poisson_interval(0)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 3.6889, places=3)
        lo, hi = H.poisson_interval(5)
        self.assertAlmostEqual(lo, 1.6235, places=3)
        self.assertAlmostEqual(hi, 11.6683, places=3)

    def test_percentile(self):
        self.assertEqual(H.percentile([1, 2, 3, 4], 50), 2.5)
        self.assertEqual(H.percentile([5], 95), 5)
        self.assertIsNone(H.percentile([], 50))
        self.assertAlmostEqual(H.percentile(range(101), 95), 95)


def fake_result(name="r", *, outcomes=(), faults=(), neg_s=3600.0, fa=0, wake_fa=0, silence=False,
                hall_pass=0, violations=()):
    return H.Result(name, [], [], [], {}, list(outcomes), list(faults), list(violations), neg_s, neg_s,
                    [C.make_decision(i, Verdict.ACT) for i in range(fa)], wake_fa, silence, hall_pass)


def oc(ok=True, tags=(), lat=500.0, barge=False, pos=True):
    return H.Outcome("s", 0, pos, ok, "act", list(tags), lat, "" if ok else "miss", barge)


class Metrics(unittest.TestCase):
    def test_fa_per_hour_with_interval_and_rule_of_three(self):
        rep = H.aggregate([fake_result(neg_s=7200.0, fa=0)])
        e = rep["fa"]["e2e"]
        self.assertEqual(e["per_h"], 0.0)
        self.assertAlmostEqual(e["ci95"][1], 3.6889 / 2, places=3)
        self.assertTrue(any("rule of three" in n and "1.5" in n for n in rep["notes"]))
        rep = H.aggregate([fake_result(neg_s=7200.0, fa=4, wake_fa=10)])
        self.assertAlmostEqual(rep["fa"]["e2e"]["per_h"], 2.0)
        self.assertAlmostEqual(rep["fa"]["wake"]["per_h"], 5.0)
        lo, hi = rep["fa"]["e2e"]["ci95"]
        self.assertLess(lo, 2.0)
        self.assertGreater(hi, 2.0)

    def test_frr_overall_and_split_by_tags(self):
        outs = ([oc(True, ["snr:10"])] * 18 + [oc(False, ["snr:10"])] * 2
                + [oc(True, ["lang:hi"])] * 9 + [oc(False, ["lang:hi"])]
                + [oc(True, ["followup"])] * 5 + [oc(False, ["barge"], barge=True)]
                + [oc(True, [], pos=False)])
        rep = H.aggregate([fake_result(outcomes=outs)])
        self.assertEqual(rep["frr"]["overall"]["n"], 36)
        self.assertEqual(rep["frr"]["overall"]["miss"], 4)
        bt = rep["frr"]["by_tag"]
        self.assertEqual((bt["snr:10"]["n"], bt["snr:10"]["miss"]), (20, 2))
        self.assertAlmostEqual(bt["snr:10"]["rate"], 0.1)
        self.assertEqual(bt["lang:hi"]["rate"], 0.1)
        self.assertEqual(bt["followup"]["miss"], 0)
        self.assertIn("note", bt["followup"])                          # 0 misses -> rule of three
        self.assertEqual(bt["group:snr"]["n"], 20)
        self.assertEqual(bt["group:barge"]["miss"], 1)

    def test_hallucination_per_1000(self):
        rs = [fake_result(silence=True, hall_pass=0) for _ in range(199)] + [fake_result(silence=True, hall_pass=2)]
        rep = H.aggregate(rs)
        self.assertEqual(rep["hallucination"]["silence_clips"], 200)
        self.assertEqual(rep["hallucination"]["passed"], 1)
        self.assertAlmostEqual(rep["hallucination"]["per_1000"], 5.0)
        self.assertEqual(H.aggregate([fake_result()])["hallucination"]["per_1000"], None)

    def test_latency_barge_stuck_recovery(self):
        outs = [oc(True, lat=x) for x in (100, 200, 300, 400, 500)] + [oc(True, ["barge"], lat=250, barge=True),
                                                                      oc(True, ["barge"], lat=350, barge=True)]
        faults = [H.FaultRecord("a", 1, 30, "idle", False, 2.0), H.FaultRecord("b", 2, 31, "speech", True, None),
                  H.FaultRecord("c", 3, 32, "idle", False, 6.0)]
        rep = H.aggregate([fake_result(outcomes=outs, faults=faults)])
        self.assertEqual(rep["latency_ms"]["p50"], 300)
        self.assertEqual(rep["barge_ms"]["p50"], 300)
        self.assertEqual(rep["barge_ms"]["max"], 350)
        s = rep["stuck"]
        self.assertEqual((s["faults"], s["stuck"], s["unrecovered"]), (3, 1, 1))
        self.assertAlmostEqual(s["per_10k"], 10000 / 3)
        self.assertEqual(rep["recovery_s"]["max"], 6.0)

    def test_report_serialises_and_summarises(self):
        rep = H.aggregate([fake_result(outcomes=[oc()], faults=[H.FaultRecord("a", 1, 2, "idle", False, 0.0)])])
        json.loads(rep.to_json())
        self.assertIn("FA e2e", rep.summary())
        self.assertIn("stuck", rep.summary())


def good_report(**over):
    outs = [oc(True, ["snr:10"])] * 40 + [oc(True, ["barge"], lat=200, barge=True)] * 5
    rs = [fake_result(outcomes=outs, neg_s=36000.0, faults=[H.FaultRecord("a", 1, 2, "idle", False, 0.0)] * 20)]
    rs += [fake_result(silence=True) for _ in range(50)]
    return H.aggregate(rs)


class Gates(unittest.TestCase):
    def test_clean_report_passes_defaults(self):
        self.assertEqual(H.check_gates(good_report()), [])

    def test_each_gate_trips(self):
        rep = good_report().to_dict()
        def tripped(mut, needle):
            d = json.loads(json.dumps(rep))
            mut(d)
            msgs = H.check_gates(d)
            self.assertTrue(any(needle in m for m in msgs), (needle, msgs))
        tripped(lambda d: d["fa"]["e2e"].update(per_h=0.2), "FA_e2e")
        tripped(lambda d: d["frr"]["by_tag"]["snr:10"].update(rate=0.06, miss=3), "FRR@10dB")
        tripped(lambda d: d["hallucination"].update(per_1000=1.0), "hallucination")
        tripped(lambda d: d["stuck"].update(per_10k=1.0, stuck=1), "stuck")
        tripped(lambda d: d["stuck"].update(unrecovered=2), "never recovered")
        tripped(lambda d: d["barge_ms"].update(p95=301.0), "barge")
        tripped(lambda d: d["violations"].append("x"), "invariant")

    def test_boundaries_are_inclusive(self):
        d = good_report().to_dict()
        d["fa"]["e2e"]["per_h"] = 0.1
        d["frr"]["by_tag"]["snr:10"]["rate"] = 0.05
        d["barge_ms"]["p95"] = 300.0
        self.assertEqual(H.check_gates(d), [])

    def test_custom_gates_and_strict_no_data(self):
        d = good_report().to_dict()
        d["fa"]["e2e"]["per_h"] = 0.5
        self.assertEqual(H.check_gates(d, {"fa_e2e_per_h": 1.0}), [])
        empty = H.aggregate([])
        self.assertEqual(H.check_gates(empty), [])
        self.assertGreaterEqual(len(H.check_gates(empty, strict=True)), 4)


class StubEndToEnd(unittest.TestCase):
    def run_it(self, scn, **kw):
        return H.run_scenario(scn, backends=H.stub_pipeline(**kw))

    def test_wake_command_acts_and_strips_wake_word(self):
        s = H.Scenario().silence(1).say("nimbus open chrome").expect(Verdict.ACT, text_has="open chrome",
                                                                   reason="wake_text").silence(1)
        r = self.run_it(s)
        self.assertTrue(r.passed, r.failures)
        self.assertEqual(r.decisions[0].text, "open chrome")
        self.assertEqual(r.final_phase, "idle")
        self.assertIn("speech", r.phases())
        self.assertIn("followup", r.phases())
        self.assertGreater(r.outcomes[0].latency_ms, 500)           # silence endpointing + decode

    def test_interferers_are_ignored_and_counted_as_no_false_accept(self):
        s = (H.Scenario().silence(1).tv("breaking news tonight", db=-8).expect_ignore("media_mode")
             .silence(2).say("did you see the game", voice="other").expect_ignore("other_addressee")
             .silence(2).tts("opening chrome", wake_gap=1.0).silence(1))
        r = self.run_it(s)
        self.assertTrue(r.passed, r.failures)
        self.assertEqual(r.false_accepts, [])
        self.assertEqual([d.verdict for d in r.decisions], [Verdict.IGNORE] * 3)

    def test_tv_saying_the_wake_word_is_a_wake_fa_but_not_an_e2e_fa(self):
        s = H.Scenario().silence(1).tv("nimbus play the next episode", db=-8).expect_ignore().silence(2)
        r = self.run_it(s)
        self.assertTrue(r.passed, r.failures)
        self.assertEqual((r.wake_fa, len(r.false_accepts)), (1, 0))

    def test_followup_without_wake_word_only_inside_the_window(self):
        s = (H.Scenario().silence(1).say("nimbus what time is it").expect(Verdict.ACT)
             .silence(1).say("and the weather").expect(Verdict.ACT, route="followup")
             .silence(20).say("and the news").expect_ignore("other_addressee").silence(1))
        r = self.run_it(s)
        self.assertTrue(r.passed, r.failures)

    def test_hallucination_filtered_vs_passed_through(self):
        s = H.Scenario("hall").noise(db=-55).silence(1).halluc("Thank you for watching").silence(2)
        ok = self.run_it(s)
        self.assertTrue(ok.silence_clip)
        self.assertEqual(ok.hall_pass, 0)
        self.assertEqual(ok.decisions[0].codes(), ("hallucination",))
        bad = self.run_it(s, hall_filter=False)
        self.assertEqual(bad.hall_pass, 1)
        self.assertEqual(H.aggregate([bad])["hallucination"]["per_1000"], 1000.0)
        self.assertTrue(H.check_gates(H.aggregate([bad])))

    def test_barge_interrupt_during_tts(self):
        s = (H.Scenario().silence(1).say("nimbus play some music").expect(Verdict.ACT).silence(1)
             .tts("playing music from your library and a few other things as well", wake_gap=0))
        s.at(s.audio[-1].t0 + 1.0).say("stop", db=-14).expect(Verdict.INTERRUPT, route="barge")
        s.silence(2)
        r = self.run_it(s)
        self.assertTrue(r.passed, r.failures)
        self.assertIn("barge", r.outcomes[-1].tags)

    def test_half_sentence_and_hindi_tags_flow_to_frr(self):
        s = (H.Scenario().silence(1).say("nimbus open the", half=True).expect_ignore("incomplete")
             .silence(2).say("nimbus youtube kholo", lang="hi").expect(Verdict.ACT, tags=["x"]).silence(1))
        r = self.run_it(s)
        self.assertTrue(r.passed, r.failures)
        self.assertIn("lang:hi", r.outcomes[1].tags)
        self.assertIn("half_sentence", r.outcomes[0].tags)

    def test_failed_expectation_is_reported_with_reason(self):
        s = H.Scenario().silence(1).say("hello there friend", voice="other").expect(Verdict.ACT).silence(1)
        r = self.run_it(s)
        self.assertFalse(r.passed)
        self.assertIn("wanted", r.failures[0])
        rep = H.aggregate([r])
        self.assertEqual(rep["frr"]["overall"]["miss"], 1)

    def test_snr_and_interferer_tags_derived_from_scene(self):
        s = (H.Scenario().noise(snr=10, color="pink").silence(1).say("nimbus open chrome", advance=False)
             .expect(Verdict.ACT))
        s.tv("a loud documentary about whales", db=-14, advance=False)
        s.silence(4)
        r = self.run_it(s)
        self.assertIn("snr:10", r.outcomes[0].tags)
        self.assertIn("interferer", r.outcomes[0].tags)

    def test_ptt_gives_exactly_one_final(self):
        s = H.Scenario().silence(1).ptt(2.0, "write a note").silence(1).ptt(1.0, cancel=True).silence(1)
        r = self.run_it(s)
        self.assertEqual(r.violations, [])
        self.assertEqual([d.route for d in r.decisions], ["ptt"])

    def test_task_state_enables_barge_without_tts(self):
        s = (H.Scenario().silence(1).task("running", dur=8).silence(1)
             .say("nimbus wait", db=-14).expect(Verdict.INTERRUPT).silence(1))
        r = self.run_it(s)
        self.assertTrue(r.passed, r.failures)

    def test_long_utterance_is_capped_not_stuck(self):
        s = H.Scenario().silence(1).say("one " * 60, dur=20.0, db=-20).silence(2)
        r = self.run_it(s)
        self.assertEqual(r.violations, [])
        self.assertEqual(r.final_phase, "idle")
        self.assertGreaterEqual(len(r.decisions), 1)


class FaultsEndToEnd(unittest.TestCase):
    def cmd(self):
        return H.Scenario().silence(1).say("nimbus open chrome").silence(1)

    def test_asr_hang_is_reaped_by_the_job_deadline(self):
        s = self.cmd()
        s.at(0.5).fault("asr.decode", "hang")
        r = H.run_scenario(s)
        self.assertEqual(r.violations, [])
        self.assertEqual(r.decisions[0].codes(), ("decode_timeout",))
        self.assertGreater(r.decisions[0].t, 5.0)                         # waited for the deadline, not forever
        self.assertFalse(r.faults[0].stuck)

    def test_asr_crash_gives_one_decision_immediately(self):
        s = self.cmd()
        s.at(0.5).fault("asr.decode", "crash_process")
        r = H.run_scenario(s)
        self.assertEqual(len(r.decisions), 1)
        self.assertEqual(r.decisions[0].codes(), ("decode_timeout",))
        self.assertLess(r.decisions[0].t, 4.0)

    def test_capture_stall_recovers(self):
        s = self.cmd().silence(8)
        s.at(1.5).stall(4.0)
        r = H.run_scenario(s)
        self.assertEqual(r.violations, [])
        self.assertIn("recover", r.phases())
        self.assertEqual(r.final_phase, "idle")
        self.assertFalse(r.faults[0].stuck)
        self.assertLess(r.faults[0].recovered_s, 10.0)

    def test_eof_reopen_and_device_change_keep_listening(self):
        s = H.Scenario().silence(1).eof().silence(3).device_change(0.5).silence(2).say("nimbus open chrome").silence(1)
        r = H.run_scenario(s)
        self.assertEqual(r.violations, [])
        self.assertEqual(r.decisions[-1].verdict, Verdict.ACT)
        self.assertEqual(len(r.faults), 2)
        self.assertFalse(any(f.stuck for f in r.faults))

    def test_tts_start_without_end_and_task_forever_do_not_wedge(self):
        s = (H.Scenario().silence(1).publish("tts.start", {}, inject="tts_no_end")
             .publish("task.state", {"state": "running"}, inject="task_forever").silence(5)
             .say("nimbus open chrome").silence(1))
        r = H.run_scenario(s)
        self.assertEqual(r.violations, [])
        self.assertFalse(any(f.stuck for f in r.faults))

    def test_bus_overload_and_blocked_protocol(self):
        s = H.Scenario().silence(1).flood("feedback", 5000).silence(1).say("nimbus open chrome").silence(1)
        s.at(2.5).fault("protocol.write", "hang")
        r = H.run_scenario(s)
        self.assertEqual(r.violations, [])
        self.assertEqual(r.decisions[0].verdict, Verdict.ACT)

    def test_a_broken_pipeline_is_caught_as_stuck(self):
        class Stuck:
            phase = Phase.SPEECH
            def feed(self, f): pass
        s = self.cmd()
        s.at(0.5).stall(1.0)
        r = H.run_scenario(s, backends=lambda ctx, scn: Stuck())
        self.assertTrue(r.faults[0].stuck)
        self.assertTrue(any("phase stuck" in v for v in r.violations))
        rep = H.aggregate([r])
        self.assertEqual(rep["stuck"]["stuck"], 1)
        self.assertTrue(any("stuck" in m for m in H.check_gates(rep)))

    def test_a_pipeline_that_raises_does_not_kill_the_harness(self):
        class Boom:
            def feed(self, f): raise RuntimeError("boom")
            def tick(self): raise ValueError("tick boom")
        r = H.run_scenario(self.cmd(), backends=lambda ctx, scn: Boom())
        self.assertTrue(any("RuntimeError" in v for v in r.violations))
        self.assertTrue(any("ValueError" in v for v in r.violations))

    def test_double_decision_and_missing_decision_are_flagged(self):
        class Dup:
            phase = Phase.IDLE
            def __init__(self, ctx, scn): self.ctx, self.n = ctx, 0
            def feed(self, f):
                if f.seq == 10:
                    for _ in range(2):
                        self.ctx.log.emit(C.make_decision(1, Verdict.IGNORE))
            def submitted_ids(self): return [1, 2]
        r = H.run_scenario(self.cmd(), backends=Dup)
        self.assertTrue(any("more than one decision" in v for v in r.violations))
        self.assertTrue(any("never got a decision" in v for v in r.violations))

    def test_thread_death_is_detected(self):
        class T:
            phase = Phase.IDLE
            def __init__(self, ctx, scn): self.done = False
            def feed(self, f):
                if not self.done:
                    self.done = True
                    t = threading.Thread(target=lambda: 1 / 0, name="worker-x")
                    t.start(); t.join()
        r = H.run_scenario(self.cmd(), backends=T)
        self.assertTrue(any("thread died" in v and "worker-x" in v for v in r.violations))

    def test_ptt_stop_must_have_a_final(self):
        class NoPtt:
            phase = Phase.IDLE
            def feed(self, f): pass
        r = H.run_scenario(H.Scenario().silence(1).ptt(1.0).silence(1), backends=lambda c, s: NoPtt())
        self.assertTrue(any("PTT" in v for v in r.violations))


class ChaosSoak(unittest.TestCase):
    def test_chaos_smoke_50_seeds_against_stub(self):
        rep = H.chaos(seed=7, n=50)
        self.assertTrue(rep.ok, rep.summary())
        self.assertEqual(rep.runs, 50)
        self.assertGreaterEqual(len(rep.injections), 8)               # variety actually exercised
        agg = rep.aggregate()
        self.assertGreater(agg["stuck"]["faults"], 50)
        self.assertEqual(agg["stuck"]["stuck"], 0)
        self.assertEqual(H.check_gates(agg, {"fa_e2e_per_h": 1e9}), [])

    def test_chaos_is_reproducible(self):
        a = H.chaos(seed=3, n=4)
        b = H.chaos(seed=3, n=4)
        self.assertEqual(a.injections, b.injections)
        self.assertEqual([r.verdicts() for r in a.results], [r.verdicts() for r in b.results])

    def test_chaos_catches_a_pipeline_that_wedges_on_a_fault(self):
        class Wedge(H.StubPipeline):
            def tick(self):
                if self.stats["stall"] == 0:
                    super().tick()                     # after the first stall the watchdogs die
                else:
                    self.pm.fire(C.Event.fault, "wedged")
        rep = H.chaos(seed=1, n=12, backends=lambda ctx, scn: Wedge(ctx, scn), kinds=["capture_stall"])
        self.assertFalse(rep.ok)
        self.assertIn("stuck", rep.summary() + str(rep.violations))

    def test_chaos_custom_kinds_and_scenario(self):
        s = H.Scenario("tiny").silence(1).say("nimbus open chrome").silence(2)
        rep = H.chaos(s, seed=2, n=8, kinds=["asr_hang", "asr_crash"], max_injections=1)
        self.assertTrue(rep.ok, rep.summary())
        self.assertEqual(set(rep.injections), {"asr_hang", "asr_crash"})

    def test_soak_fast_and_clean(self):
        sr = H.soak(0.2, seed=5, fault_every_s=240)
        self.assertTrue(sr.ok, sr.violations[:3])
        self.assertGreater(sr.speedup, 50)
        self.assertGreater(sr.decisions, 20)
        self.assertGreaterEqual(len(sr.result.faults), 2)
        self.assertEqual(sr.report["stuck"]["stuck"], 0)
        self.assertIn("soak", sr.summary())

    def test_soak_two_hours_is_seconds(self):
        sr = H.soak(2.0, seed=11)
        self.assertGreaterEqual(sr.synthetic_s, 2 * 3600)
        self.assertTrue(sr.ok, sr.violations[:3])
        self.assertLess(sr.wall_s, 120)


class Cli(unittest.TestCase):
    def manifest(self):
        return {"seed": 5, "scenarios": [
            {"id": "wake", "tags": ["smoke"], "ops": [["silence", 1], ["say", "nimbus open chrome"],
                                                      ["expect", {"verdict": "act", "text_has": "chrome"}],
                                                      ["silence", 1]]},
            {"id": "tv", "ops": [["silence", 1], ["tv", "the news tonight", {"db": -10}], ["expect_ignore"],
                                 ["silence", 1]]},
            {"id": "hall", "ops": [["noise", {"db": -55}], ["silence", 1], ["halluc", "Thank you for watching"],
                                   ["silence", 2]]}]}

    def test_run_manifest_and_report_file(self):
        with tempfile.TemporaryDirectory() as d:
            mp, rp = os.path.join(d, "m.json"), os.path.join(d, "out.json")
            json.dump(self.manifest(), open(mp, "w"))
            rc = H.main(["run", mp, "--report", rp])
            out = json.load(open(rp))
            self.assertEqual(out["scenarios"], 3)
            self.assertEqual(out["hallucination"]["silence_clips"], 1)
            self.assertEqual(out["frr"]["overall"]["n"], 1)
            self.assertIn("gate_failures", out)
            self.assertEqual(rc, 0, out["gate_failures"])

    def test_cli_exit_code_reflects_gate_failures(self):
        with tempfile.TemporaryDirectory() as d:
            m = self.manifest()
            m["scenarios"][2]["ops"].insert(0, ["tag", "x"])
            m["pipeline"] = "tests.test_listening_harness:leaky_pipeline"
            mp = os.path.join(d, "m.json")
            json.dump(m, open(mp, "w"))
            self.assertEqual(H.main(["run", mp]), 1)

    def test_wav_entries(self):
        with tempfile.TemporaryDirectory() as d:
            T.write_wav(os.path.join(d, "a.wav"), H.to_pcm(H.set_rms_db(H.synth_speech("nimbus open chrome"), -20)))
            m = {"wavs": [{"id": "a", "path": "a.wav", "text": "nimbus open chrome",
                           "expect": {"verdict": "act", "text_has": "chrome"}, "tags": ["snr:10"]}]}
            res, rep = H.run_manifest(m, d)
            self.assertTrue(res[0].passed, res[0].failures)
            self.assertEqual(rep["frr"]["by_tag"]["snr:10"]["n"], 1)

    def test_bad_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bad.json")
            json.dump({"nope": 1}, open(p, "w"))
            with self.assertRaises(ValueError):
                H.load_manifest(p)


def leaky_pipeline(ctx, scn):
    return H.StubPipeline(ctx, scn, hall_filter=False)


if __name__ == "__main__":
    unittest.main()
