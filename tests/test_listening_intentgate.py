import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import threading
import time
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening import intentgate as G


def mk(backend=None, *, pre=0.5, clock=None, cfg=None):
    ctx = T.make_ctx(cfg=cfg, clock=clock)
    gate = G.IntentGate(ctx, backend=backend or G.FakeLlm("yes"), pre_fn=lambda ev: pre)
    gate.start(ctx)
    return gate, ctx


_UTT = T.make_utterance(secs=0.3)


def ev(text="turn it up a bit", mode=C.Mode.ACTIVE, **kw):
    return T.make_evidence(_UTT, text=text, mode=mode, **kw)


def settle(gate, e, tries=200):
    """Wait (real time, short) until the background answer is cached."""
    for _ in range(tries):
        fs = gate.compute(e)
        if "llm.p" in fs.values:
            return fs
        time.sleep(0.01)
    return fs


class Helpers(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(G.parse_answer("Yes."), G.YES_P)
        self.assertEqual(G.parse_answer("  no, it is lyrics"), G.NO_P)
        self.assertEqual(G.parse_answer("maybe"), G.MAYBE_P)
        self.assertEqual(G.parse_answer("haan"), G.YES_P)
        self.assertEqual(G.parse_answer("nahi"), G.NO_P)
        self.assertIsNone(G.parse_answer("The utterance"))
        self.assertIsNone(G.parse_answer(""))

    def test_normalize(self):
        self.assertEqual(G.normalize_text("  Hello,   WORLD!! "), "hello world")

    def test_prompt_contents(self):
        conv = C.ConvState(followup_open=True, last_reply="Playing jazz.\nEnjoy")
        p = G.build_prompt("pause it", mode="media", conv=conv, recent_ignored=["a b", "c d"])
        for s in ("media", "lyrics", "TV", "Playing jazz. Enjoy", "a b", "c d",
                  "pause it", "yes, no, or maybe", "follow-up"):
            self.assertIn(s, p)

    def test_cfg_default_and_overlay(self):
        self.assertEqual(G.intent_cfg_from(C.Config()).timeout_s, 1.5)

        class X:
            intent = {"timeout_s": "0.5", "bogus": 1}
        self.assertEqual(G.intent_cfg_from(X()).timeout_s, 0.5)

    def test_openai_body(self):
        o = G.OpenAICompat("http://h:1", key="k")
        self.assertEqual(o.endpoint, "http://h:1/v1/chat/completions")
        b = o.body("hi")
        self.assertEqual(b["max_tokens"], 8)
        self.assertFalse(b["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual(b["model"], "qwen3.8-27b")

    def test_openai_unreachable_is_error(self):
        o = G.OpenAICompat("http://127.0.0.1:9", key="k")
        with self.assertRaises(G.LlmError):
            o.ask("x", 0.3)


class Band(unittest.TestCase):
    def test_never_outside_band(self):
        for pre in (0.0, 0.29, 0.75, 0.99):
            llm = G.FakeLlm("yes")
            gate, _ = mk(llm, pre=pre)
            self.assertEqual(gate.compute(ev()).values, {})
            self.assertEqual(gate.resolve(ev(), 0.2).values, {})
            self.assertEqual(llm.calls, 0)

    def test_band_edges_inclusive_low(self):
        llm = G.FakeLlm("yes")
        gate, _ = mk(llm, pre=0.30)
        self.assertEqual(gate.resolve(ev(), 1.0).values["llm.p"], G.YES_P)

    def test_no_pre_means_absent(self):
        ctx = T.make_ctx()
        llm = G.FakeLlm("yes")
        gate = G.IntentGate(ctx, backend=llm)
        self.assertEqual(gate.compute(ev()).values, {})
        self.assertEqual(llm.calls, 0)

    def test_pre_from_feats(self):
        ctx = T.make_ctx()
        gate = G.IntentGate(ctx, backend=G.FakeLlm("no"))
        fs = gate.resolve(ev(feats={"addr.p_pre": 0.5}), 1.0)
        self.assertEqual(fs.values["llm.p"], G.NO_P)

    def test_empty_text_and_privacy_modes(self):
        llm = G.FakeLlm("yes")
        gate, _ = mk(llm)
        self.assertEqual(gate.resolve(ev(text="  ..  "), 0.1).values, {})
        self.assertEqual(gate.resolve(ev(mode=C.Mode.PRIVACY), 0.1).values, {})
        self.assertEqual(gate.resolve(ev(mode=C.Mode.PAUSED), 0.1).values, {})
        self.assertEqual(llm.calls, 0)

    def test_pre_fn_error_is_absent(self):
        ctx = T.make_ctx()

        def boom(e):
            raise RuntimeError("x")
        gate = G.IntentGate(ctx, backend=G.FakeLlm("yes"), pre_fn=boom)
        self.assertEqual(gate.compute(ev()).values, {})

    def test_disabled(self):
        cfg = C.Config()
        cfg.intent = {"enabled": False}      # ad hoc attribute; core has no IntentCfg
        llm = G.FakeLlm("yes")
        gate, _ = mk(llm, cfg=cfg)
        self.assertEqual(gate.resolve(ev(), 0.1).values, {})
        self.assertEqual(llm.calls, 0)


class Answers(unittest.TestCase):
    def test_yes_reason_and_no_reason(self):
        gate, _ = mk(G.FakeLlm("yes"))
        fs = gate.resolve(ev("open firefox"), 1.0)
        self.assertEqual([r.code for r in fs.reasons], ["llm_yes"])
        gate, _ = mk(G.FakeLlm("no"))
        fs = gate.resolve(ev("la la la baby"), 1.0)
        self.assertEqual([r.code for r in fs.reasons], ["llm_no"])
        gate, _ = mk(G.FakeLlm("maybe"))
        fs = gate.resolve(ev("hmm okay"), 1.0)
        self.assertEqual(fs.reasons, ())
        self.assertEqual(fs.values["llm.p"], G.MAYBE_P)

    def test_features_are_known_keys(self):
        gate, _ = mk()
        fs = gate.resolve(ev(), 1.0)
        self.assertTrue(set(fs.values) <= C.FEATURE_SET)

    def test_garbage_answer_is_absent_and_counts_failure(self):
        gate, _ = mk(G.FakeLlm("The utterance seems"))
        self.assertEqual(gate.resolve(ev(), 0.5).values, {})
        self.assertEqual(gate.breaker.fails, 1)

    def test_prompt_gets_recent_ignored_from_log(self):
        llm = G.FakeLlm("no")
        gate, ctx = mk(llm)
        ctx.log.emit(C.make_decision(1, C.Verdict.IGNORE, text="never gonna give"))
        ctx.log.emit(C.make_decision(2, C.Verdict.ACT, text="play music"))
        gate.resolve(ev(), 1.0)
        self.assertIn("never gonna give", llm.prompts[0])
        self.assertNotIn("play music", llm.prompts[0])


class Cache(unittest.TestCase):
    def test_cache_hit_no_second_call(self):
        llm = G.FakeLlm("yes")
        gate, _ = mk(llm)
        gate.resolve(ev("Open Firefox!"), 1.0)
        fs = gate.compute(ev("open   firefox"))
        self.assertEqual(fs.values["llm.p"], G.YES_P)
        self.assertEqual(llm.calls, 1)
        self.assertEqual(gate.counters["cache_hit"], 1)

    def test_key_includes_mode(self):
        llm = G.FakeLlm("yes")
        gate, _ = mk(llm)
        gate.resolve(ev("open firefox"), 1.0)
        gate.resolve(ev("open firefox", mode=C.Mode.MEDIA), 1.0)
        self.assertEqual(llm.calls, 2)

    def test_lru_bound(self):
        cfg = C.Config()
        cfg.intent = {"cache_size": 3}
        gate, _ = mk(G.FakeLlm("yes"), cfg=cfg)
        for i in range(6):
            gate.resolve(ev(f"command number {i}"), 1.0)
        self.assertEqual(len(gate._cache), 3)
        self.assertIsNone(gate._cache_get(gate._key(ev("command number 0"), "command number 0")))
        self.assertIsNotNone(gate._cache_get(gate._key(ev("command number 5"), "command number 5")))

    def test_failures_not_cached(self):
        llm = G.FakeLlm([TimeoutError("t"), "yes"])
        gate, _ = mk(llm)
        self.assertEqual(gate.resolve(ev(), 0.5).values, {})
        self.assertEqual(gate.resolve(ev(), 0.5).values["llm.p"], G.YES_P)


class Fail(unittest.TestCase):
    def test_timeout_absent_not_penalty(self):
        gate, _ = mk(G.FakeLlm(TimeoutError("slow")))
        fs = gate.resolve(ev(), 0.5)
        self.assertEqual(fs.values, {})
        self.assertEqual(fs.reasons, ())
        self.assertEqual(gate.counters["timeout"], 1)

    def test_resolve_bounded_when_backend_hangs(self):
        gate_ev = threading.Event()
        llm = G.FakeLlm("yes", gate=gate_ev, gate_timeout=3.0)
        gate, _ = mk(llm)
        t0 = time.monotonic()
        fs = gate.resolve(ev(), 0.15)
        self.assertLess(time.monotonic() - t0, 0.6)
        self.assertEqual(fs.values, {})
        gate_ev.set()
        # late answer still lands in the cache for the next utterance
        self.assertEqual(settle(gate, ev()).values["llm.p"], G.YES_P)
        gate.stop()

    def test_fault_hook_error(self):
        gate, ctx = mk(G.FakeLlm("yes"))
        ctx.fault.arm("intentgate.query", "raise", n=1)
        self.assertEqual(gate.resolve(ev(), 0.5).values, {})
        self.assertEqual(gate.counters["error"], 1)
        self.assertEqual(gate.resolve(ev(), 1.0).values["llm.p"], G.YES_P)


class BreakerTests(unittest.TestCase):
    def test_open_and_close_under_fake_clock(self):
        clock = T.FakeClock()
        llm = G.FakeLlm([TimeoutError("t")] * 3 + ["yes"])
        gate, _ = mk(llm, clock=clock)
        for i in range(3):
            gate.resolve(ev(f"cmd {i}"), 0.5)
        self.assertEqual(gate.health().state, "breaker_open")
        n = llm.calls
        self.assertEqual(gate.resolve(ev("cmd 9"), 0.2).values, {})
        self.assertEqual(llm.calls, n)                 # open: no calls
        self.assertEqual(gate.counters["skip_breaker"], 1)
        clock.advance(59.0)
        gate.resolve(ev("cmd 9"), 0.2)
        self.assertEqual(llm.calls, n)
        clock.advance(2.0)                             # half-open: one probe
        fs = gate.resolve(ev("cmd 9"), 1.0)
        self.assertEqual(llm.calls, n + 1)
        self.assertEqual(fs.values["llm.p"], G.YES_P)
        self.assertEqual(gate.health().state, "running")
        self.assertEqual(gate.breaker.fails, 0)

    def test_failed_probe_reopens(self):
        clock = T.FakeClock()
        llm = G.FakeLlm(RuntimeError("down"))
        gate, _ = mk(llm, clock=clock)
        for i in range(3):
            gate.resolve(ev(f"cmd {i}"), 0.5)
        clock.advance(61)
        gate.resolve(ev("probe"), 0.5)
        self.assertEqual(llm.calls, 4)
        self.assertEqual(gate.breaker.state(clock.now()), "open")
        gate.resolve(ev("again"), 0.2)
        self.assertEqual(llm.calls, 4)

    def test_success_resets_consecutive_count(self):
        llm = G.FakeLlm([TimeoutError("t"), TimeoutError("t"), "no", TimeoutError("t")])
        gate, _ = mk(llm)
        for i in range(4):
            gate.resolve(ev(f"cmd {i}"), 0.5)
        self.assertEqual(gate.breaker.state(0.0), "closed")

    def test_half_open_single_probe(self):
        b = G.Breaker(3, 60.0)
        for _ in range(3):
            b.failure(0.0)
        self.assertFalse(b.allow(10.0))
        self.assertTrue(b.allow(61.0))
        self.assertFalse(b.allow(61.0))
        b.success()
        self.assertTrue(b.allow(62.0))


class Queue(unittest.TestCase):
    def test_newer_replaces_older(self):
        gate_ev = threading.Event()
        llm = G.FakeLlm("yes", gate=gate_ev)
        gate, _ = mk(llm)
        gate.compute(ev("first one"))                  # taken by worker, blocks
        self.assertTrue(llm.entered.wait(2.0))
        gate.compute(ev("second one"))                 # waits in slot
        gate.compute(ev("third one"))                  # replaces second
        self.assertEqual(gate.counters["replaced"], 1)
        gate_ev.set()
        self.assertEqual(settle(gate, ev("third one")).values["llm.p"], G.YES_P)
        time.sleep(0.05)
        self.assertEqual(llm.calls, 2)
        self.assertNotIn("second one", " ".join(llm.prompts))
        gate.stop()

    def test_same_key_joins_inflight(self):
        gate_ev = threading.Event()
        llm = G.FakeLlm("yes", gate=gate_ev)
        gate, _ = mk(llm)
        gate.compute(ev("same text"))
        gate.compute(ev("same text"))
        gate_ev.set()
        gate.resolve(ev("same text"), 1.0)
        self.assertEqual(llm.calls, 1)
        gate.stop()

    def test_replaced_waiter_returns_absent_fast(self):
        gate_ev = threading.Event()
        llm = G.FakeLlm("yes", gate=gate_ev)
        gate, _ = mk(llm)
        gate.compute(ev("blocker"))
        llm.entered.wait(2.0)
        out = {}

        def waiter():
            out["fs"] = gate.resolve(ev("old one"), 1.5)
        th = threading.Thread(target=waiter)
        th.start()
        time.sleep(0.1)
        gate.compute(ev("newer one"))
        th.join(1.0)
        self.assertFalse(th.is_alive())
        self.assertEqual(out["fs"].values, {})
        gate_ev.set()
        gate.stop()


class NeverBlocks(unittest.TestCase):
    def test_compute_returns_instantly_with_worker_stuck(self):
        gate_ev = threading.Event()
        llm = G.FakeLlm("yes", gate=gate_ev, gate_timeout=10.0)
        gate, _ = mk(llm)
        gate.compute(ev("stuck one"))
        llm.entered.wait(2.0)
        t0 = time.monotonic()
        for i in range(50):
            self.assertEqual(gate.compute(ev(f"queued {i}")).values, {})
        self.assertLess(time.monotonic() - t0, 0.5)
        gate_ev.set()
        gate.stop()

    def test_stuck_worker_abandoned_and_replaced(self):
        clock = T.FakeClock()
        gate_ev = threading.Event()
        llm = G.FakeLlm(lambda p: "yes" if "fresh" in p else "no", gate=gate_ev,
                        gate_timeout=10.0)
        gate, _ = mk(llm, clock=clock)
        gate.compute(ev("hung request"))
        llm.entered.wait(2.0)
        clock.advance(30.0)                            # past 4*timeout+1
        # the hung worker is abandoned on the next submit; a new worker serves it
        llm.gate = None
        fs = gate.resolve(ev("fresh request"), 1.0)
        self.assertEqual(gate.counters["worker_stuck"], 1)
        self.assertEqual(fs.values.get("llm.p"), G.YES_P)
        gate_ev.set()                                  # late result is discarded
        time.sleep(0.1)
        self.assertEqual(gate.counters["late_discard"], 1)
        gate.stop()

    def test_stuck_without_release_still_returns(self):
        clock = T.FakeClock()
        gate_ev = threading.Event()
        llm = G.FakeLlm("yes", gate=gate_ev, gate_timeout=3.0)
        gate, _ = mk(llm, clock=clock)
        gate.compute(ev("hung request"))
        llm.entered.wait(2.0)
        clock.advance(30.0)
        t0 = time.monotonic()
        gate.compute(ev("another"))
        self.assertLess(time.monotonic() - t0, 0.3)
        self.assertEqual(gate.counters["worker_stuck"], 1)
        gate_ev.set()
        gate.stop()

    def test_hang_fault_does_not_block_caller(self):
        gate, ctx = mk(G.FakeLlm("yes"))
        ctx.fault.arm("intentgate.query", "hang", n=1)
        t0 = time.monotonic()
        self.assertEqual(gate.resolve(ev(), 0.1).values, {})
        self.assertLess(time.monotonic() - t0, 0.5)
        ctx.fault.release()
        gate.stop()

    def test_stop_releases_waiters_and_is_idempotent(self):
        gate_ev = threading.Event()
        gate, _ = mk(G.FakeLlm("yes", gate=gate_ev))
        gate.compute(ev("a long one"))
        gate.stop()
        gate.stop()
        self.assertEqual(gate.compute(ev("after stop")).values, {})
        gate_ev.set()

    def test_reset_fast_and_keeps_cache(self):
        gate, _ = mk(G.FakeLlm("yes"))
        gate.resolve(ev("cached one"), 1.0)
        t0 = time.monotonic()
        gate.reset()
        self.assertLess(time.monotonic() - t0, 0.1)
        self.assertIn("llm.p", gate.compute(ev("cached one")).values)

    def test_sync_mode_inline(self):
        cfg = C.Config()
        cfg.test.sync = True
        llm = G.FakeLlm("yes")
        gate, _ = mk(llm, cfg=cfg)
        self.assertEqual(gate.resolve(ev(), 0.0).values["llm.p"], G.YES_P)
        self.assertIsNone(gate._worker)


class Stage(unittest.TestCase):
    def test_registered_and_protocol(self):
        self.assertIn("intentgate", C.REGISTRY)
        ctx = T.make_ctx()
        stage = C.build("intentgate", ctx)
        self.assertIsInstance(stage, C.FeatureProvider)
        self.assertEqual(stage.name, "intentgate")
        self.assertIsInstance(stage.health(), C.Health)
        stage.stop()

    def test_default_backend_is_openai_compat(self):
        gate = G.IntentGate(T.make_ctx())
        self.assertIsInstance(gate.backend, G.OpenAICompat)
        self.assertIsInstance(G.FakeLlm(), G.LlmBackend)


if __name__ == "__main__":
    unittest.main()


class Hardening(unittest.TestCase):
    def test_cache_key_depends_on_conversation_state(self):
        gate, _ = mk()
        a = gate._key(ev("yes"), "yes")
        b = gate._key(ev("yes", conv=C.ConvState(pending_q=True)), "yes")
        self.assertNotEqual(a, b)

    def test_prompt_marks_utterance_untrusted_and_strips_quotes(self):
        p = G.build_prompt('say "yes" now', mode="active")
        self.assertIn("untrusted", p)
        self.assertNotIn('"yes"', p)

    def test_leak_counter_recovers_when_worker_returns(self):
        clk = C.FakeClock()
        gate_ev = threading.Event()
        llm = G.FakeLlm("yes", gate=gate_ev, gate_timeout=10.0)
        gate, ctx = mk(llm, clock=clk)
        gate.resolve(ev("first thing"), 0.05)
        self.assertTrue(llm.entered.wait(2))
        clk.advance(60)
        gate.resolve(ev("second thing"), 0.05)
        self.assertEqual(gate._leaked, 1)
        gate_ev.set()
        for _ in range(200):
            if gate._leaked == 0:
                break
            time.sleep(0.01)
        self.assertEqual(gate._leaked, 0)
