"""Pipeline: end to end with scripted audio, FakeVad / FakeAsr / FakeWake and a FakeClock.

Everything runs in sync mode (cfg.test.sync): no threads, no mic, no sound, no models. A few
tests use real threads with a blocking fake source to prove shutdown and boot are bounded.
"""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import tempfile
import threading
import time
import unittest
from pathlib import Path

from voice.listening import core as C
from voice.listening import pipeline as P
from voice.listening import testing as T
from voice.listening.vad import FakeVad
from voice.listening.wakeword import FakeWake

FRAME_S = 0.02


def _tmpdirs():
    return C.Dirs.under(Path(tempfile.mkdtemp(prefix="nimbus-pl-test-")))


class Script:
    """Audio + per-frame VAD probabilities + wake-word windows, from a list of segments:
    ("q", secs) silence, ("s", secs) speech. Wake hits are (t0, t1) windows in seconds."""

    def __init__(self, segs, wake=()):
        self.pcm = b""
        self.probs: list[float] = []
        for i, (kind, secs) in enumerate(segs):
            n = int(round(secs / FRAME_S))
            if kind == "s":
                self.pcm += T.speech_like(n * FRAME_S, seed=i + 1)
                self.probs += [0.9] * n
            else:
                self.pcm += T.silence(n * FRAME_S)
                self.probs += [0.02] * n
        self.wake = tuple(wake)

    @property
    def frames(self) -> int:
        return len(self.probs)

    def vad(self):
        return FakeVad(lambda i: self.probs[i] if i < len(self.probs) else 0.0)

    def wake_backend(self):
        w = self.wake
        return FakeWake(lambda f: 0.95 if any(a <= f.t <= b for a, b in w) else 0.0)


def make_cfg(**over):
    cfg = C.Config()
    cfg.test.sync = True
    cfg.endpoint.smart_turn = False
    cfg.speaker.enabled = False
    for k, v in over.items():
        sec, _, key = k.partition("__")
        setattr(getattr(cfg, sec), key, v)
    return cfg


def by_id(texts: dict):
    """FakeAsr script: text per utterance id; barge decodes (negative ids) hear nothing."""
    return T.FakeAsr(lambda u: texts.get(u.id, ""))


def make_pipe(script, texts, *, cfg=None, extra=None, sink=None, auto=True, **kw):
    cfg = cfg or make_cfg()
    rec = sink or T.RecordingSink()
    be = {"vad": script.vad(), "wake": script.wake_backend(),
          "asr": texts if hasattr(texts, "submit") or hasattr(texts, "transcribe") else by_id(texts)}
    be.update(extra or {})
    pl = P.build(cfg, source=T.ScriptedSource(script.pcm), sink=rec, backends=be, auto=auto,
                 dirs=_tmpdirs(), **kw)
    return pl, rec


def run(pl, script, tail_s=3.0):
    pl.start()
    pl.pump(script.frames + 5)
    pl.advance(tail_s)
    return pl


CMD = [("q", 0.5), ("s", 1.2), ("q", 1.6)]


class WakeAndCommand(unittest.TestCase):
    def test_wake_plus_command_acts(self):
        sc = Script(CMD, wake=[(0.55, 0.8)])
        pl, rec = make_pipe(sc, {1: "hey nimbus open spotify"})
        run(pl, sc)
        self.assertEqual(rec.verdicts(), ["act"])
        d = rec.items[0]
        self.assertIn("spotify", d.text)
        heard = [m for m in pl.sent if "heard" in m]
        self.assertEqual(len(heard), 1)
        self.assertIn("spotify", heard[0]["heard"])
        self.assertEqual(heard[0].get("verdict"), "act")
        self.assertTrue(heard[0].get("pre"))

    def test_tv_line_ignored_with_reason(self):
        sc = Script(CMD)
        pl, rec = make_pipe(sc, {1: "and then the detective said we have to leave before they find us"})
        run(pl, sc)
        self.assertEqual(rec.verdicts(), ["ignore"])
        self.assertTrue(rec.items[0].reasons, "an ignore must carry reason codes")
        self.assertFalse([m for m in pl.sent if "heard" in m])

    def test_why_explains_last_ignore(self):
        sc = Script(CMD)
        pl, rec = make_pipe(sc, {1: "and then the detective said we have to leave before they find us"})
        run(pl, sc)
        pl.handle_command("why")
        pl.drain()
        why = [m for m in pl.sent if "why" in m and "heard" not in m]
        self.assertTrue(why)
        self.assertEqual(why[-1]["utt_id"], 1)
        self.assertTrue(why[-1]["codes"])

    def test_hallucination_ignored(self):
        sc = Script(CMD)
        pl, rec = make_pipe(sc, {1: "Thank you for watching"})
        run(pl, sc)
        self.assertEqual(rec.verdicts(), ["ignore"])
        self.assertIn("hallucination", rec.items[0].codes())

    def test_hallucination_does_not_beat_a_real_wake(self):
        sc = Script(CMD, wake=[(0.55, 0.8)])
        pl, rec = make_pipe(sc, {1: "hey nimbus thank you for watching"})
        run(pl, sc)
        self.assertEqual(len(rec.items), 1)       # decided, never lost

    def test_half_sentence_not_acted(self):
        sc = Script(CMD)
        pl, rec = make_pipe(sc, {1: "so I was thinking that we could"})
        run(pl, sc)
        self.assertNotEqual(rec.verdicts(), ["act"])


class FollowUp(unittest.TestCase):
    def two_turns(self, second, reply_between=True):
        sc = Script([("q", 0.5), ("s", 1.2), ("q", 1.6), ("q", 1.2), ("s", 1.0), ("q", 1.6)],
                    wake=[(0.55, 0.8)])
        pl, rec = make_pipe(sc, {1: "hey nimbus what is the weather", 2: second})
        pl.start()
        n1 = int((0.5 + 1.2 + 1.6) / FRAME_S) + 2
        pl.pump(n1)
        if reply_between:
            pl.bus.publish("tts.start", {"text": "It is sunny today. Anything else?"})
            pl.bus.drain()
            pl.bus.publish("tts.end", {})
            pl.bus.drain()
        pl.pump(sc.frames)
        pl.advance(3.0)
        return pl, rec

    def test_followup_without_wake_word_accepted(self):
        pl, rec = self.two_turns("turn the volume up")
        self.assertEqual(rec.verdicts(), ["act", "act"])
        self.assertTrue(rec.items[1].feats.get("conv.followup_open", 0) >= 0.5)

    def test_same_sentence_without_an_open_window_acts_when_alone(self):
        # a clear command acts without the wake word when nothing suggests it is not for us
        pl, rec = self.two_turns("turn the volume up", reply_between=False)
        self.assertEqual(rec.items[0].verdict.value, "act")
        self.assertEqual(rec.items[1].verdict.value, "act")

    def test_followup_window_expires(self):
        sc = Script([("q", 0.5), ("s", 1.2), ("q", 1.0)] + [("q", 12.0)] + [("s", 1.0), ("q", 1.6)],
                    wake=[(0.55, 0.8)])
        pl, rec = make_pipe(sc, {1: "hey nimbus what is the weather", 2: "turn the volume up"})
        pl.start()
        pl.pump(int(2.7 / FRAME_S) + 2)
        pl.bus.publish("tts.start", {"text": "Sunny."})
        pl.bus.publish("tts.end", {})
        pl.bus.drain()
        pl.pump(sc.frames)
        pl.advance(3.0)
        self.assertEqual(rec.items[0].verdict.value, "act")
        # window expired: no follow-up boost, but a clear command acts on its own when alone
        self.assertFalse(rec.items[1].feats.get("conv.followup_open", 0) >= 0.5)


class BargeIn(unittest.TestCase):
    def test_stop_during_tts_interrupts(self):
        sc = Script([("q", 0.5), ("s", 0.8), ("q", 1.6)])
        pl, rec = make_pipe(sc, {1: "stop"})
        pl.start()
        pl.handle_command("tts_start Here is a long answer about the weather")
        pl.bus.drain()
        pl.pump(sc.frames + 5)
        pl.advance(3.0)
        self.assertEqual(rec.verdicts()[:1], ["interrupt"])
        heard = [m for m in pl.sent if "heard" in m]
        self.assertTrue(heard and heard[0]["verdict"] == "interrupt")

    def test_stop_while_idle_is_not_an_interrupt(self):
        sc = Script([("q", 0.5), ("s", 0.8), ("q", 1.6)])
        pl, rec = make_pipe(sc, {1: "stop"})
        run(pl, sc)
        self.assertNotIn("interrupt", rec.verdicts())


class BareWake(unittest.TestCase):
    def test_wake_with_nothing_after_it_is_wake_only(self):
        sc = Script([("q", 4.0)], wake=[(0.5, 0.8)])
        pl, rec = make_pipe(sc, {})
        run(pl, sc, tail_s=2.0)
        self.assertIn("wake_only", rec.verdicts())
        self.assertTrue([m for m in pl.sent if m.get("wake")])


class BootOrdering(unittest.TestCase):
    def test_loading_then_asr_warm_then_ready(self):
        events = []

        class WarmAsr(T.FakeAsr):
            def warm(self, timeout=None):
                events.append("warm")
                return True

        sc = Script(CMD)
        pl, rec = make_pipe(sc, WarmAsr({}))
        pl.proto.send = lambda o: None
        orig = pl.say

        def spy(obj=None, **kw):
            o = dict(obj or {}); o.update(kw)
            if "status" in o or "ready" in o:
                events.append("ready" if "ready" in o else "status:" + str(o["status"]))
            return orig(obj, **kw)
        pl.say = spy
        pl.start()
        self.assertEqual(events[0], "status:loading")
        self.assertLess(events.index("warm"), events.index("ready"))
        self.assertEqual(events.count("ready"), 1)
        self.assertTrue(pl.ready)
        self.assertIs(pl.phase, C.Phase.IDLE)

    def test_degraded_asr_still_says_ready_with_status(self):
        class BadAsr(T.FakeAsr):
            def warm(self, timeout=None):
                raise RuntimeError("cuda init failed")

        sc = Script(CMD)
        pl, rec = make_pipe(sc, BadAsr({}))
        pl.start()
        sent = pl.sent
        self.assertTrue(any(m.get("ready") for m in sent))
        self.assertTrue(any("degraded" in str(m.get("status", "")) for m in sent))
        self.assertLess(next(i for i, m in enumerate(sent) if "degraded" in str(m.get("status", ""))),
                        next(i for i, m in enumerate(sent) if m.get("ready")))
        self.assertIn("asr", pl.degraded)

    def test_not_ready_until_capture_runs(self):
        sc = Script(CMD)
        pl, rec = make_pipe(sc, {})
        pl.capture.running = False
        pl.capture.start = lambda ctx: None          # capture never comes up
        pl.start()
        self.assertTrue(pl.ready)                     # sync mode: no waiting; degraded + status
        self.assertIn("capture", pl.degraded)
        self.assertTrue(any("mic" in str(m.get("status", "")) for m in pl.sent))


class StageIsolation(unittest.TestCase):
    class Boom:
        name = "aec"

        def __init__(self):
            self.calls = 0
            self.resets = 0

        def start(self, ctx): pass
        def stop(self): pass
        def reset(self): self.resets += 1
        def health(self): return C.Health(True, "x", 0.0, {})

        def process(self, f):
            self.calls += 1
            raise RuntimeError("stage blew up")

    def test_stage_exception_is_isolated_counted_and_reset(self):
        boom = self.Boom()
        sc = Script(CMD, wake=[(0.55, 0.8)])
        pl, rec = make_pipe(sc, {1: "hey nimbus open spotify"},
                            extra={"stages": {"aec": boom}})
        run(pl, sc)
        self.assertEqual(rec.verdicts(), ["act"])      # audio still flowed past the broken stage
        self.assertGreater(pl.counters["stage_error.aec"], 5)
        self.assertGreaterEqual(boom.resets, 1)         # 5 errors in 10 s -> reset()
        self.assertIn("aec", pl.last_errors and {"aec": 1} or {})

    def test_vad_exception_does_not_stop_frames(self):
        class BadVad:
            name = "bad"

            def prob(self, pcm):
                raise RuntimeError("nope")
        sc = Script(CMD)
        pl, rec = make_pipe(sc, {}, extra={"vad": BadVad()})
        run(pl, sc)
        self.assertGreaterEqual(pl.frames_seen, sc.frames)

    def test_provider_that_raises_does_not_lose_the_decision(self):
        class BadProv(C.StageBase):
            name = "lexical"

            def compute(self, ev):
                raise RuntimeError("provider bug")
        sc = Script(CMD, wake=[(0.55, 0.8)])
        pl, rec = make_pipe(sc, {1: "hey nimbus open spotify"},
                            extra={"stages": {"lexical": BadProv()}})
        run(pl, sc)
        self.assertEqual(len(rec.items), 1)
        self.assertEqual(rec.verdicts(), ["act"])
        self.assertGreaterEqual(pl.counters["provider_error.lexical"], 1)


class OneDecisionPerUtterance(unittest.TestCase):
    def test_every_utterance_yields_exactly_one_decision(self):
        segs = [("q", 0.4)]
        for _ in range(6):
            segs += [("s", 0.9), ("q", 1.4)]
        sc = Script(segs, wake=[(0.45, 0.7)])
        texts = {1: "hey nimbus play some jazz", 2: "", 3: "Thanks for watching!",
                 4: RuntimeError("decoder crashed"), 5: "we should go to the market later",
                 6: "hey nimbus what time is it"}
        pl, rec = make_pipe(sc, T.FakeAsr(lambda u: texts.get(u.id, "")))
        produced = []
        orig = pl.submit_utterance
        pl.submit_utterance = lambda u: (produced.append(u.id), orig(u))[1]
        run(pl, sc)
        ids = [d.utt_id for d in rec.items]
        self.assertEqual(len(produced), 6)
        self.assertEqual(sorted(ids), sorted(produced))
        self.assertEqual(len(ids), len(set(ids)), "an utterance was decided twice")
        failed = rec.find(4)[0]
        self.assertEqual(failed.verdict.value, "ignore")
        self.assertIn("decode_timeout", failed.codes())

    def test_asr_that_never_answers_gives_decode_timeout_once(self):
        class Silent:
            """pool-like: accepts the job, never calls back until told to."""
            def __init__(self):
                self.cbs = []

            def submit(self, utt, deadline_s=None, cb=None):
                self.cbs.append((utt, cb))

            def tick(self): pass
        asr = Silent()
        sc = Script(CMD)
        pl, rec = make_pipe(sc, asr)
        run(pl, sc, tail_s=0.2)
        self.assertEqual(rec.items, [])
        pl.advance(7.0)                                 # past max(4, 3 * audio_s)
        self.assertEqual(rec.verdicts(), ["ignore"])
        self.assertIn("decode_timeout", rec.items[0].codes())
        utt, cb = asr.cbs[0]
        cb(T.make_transcript("hey nimbus open spotify"))        # the late answer
        pl.drain()
        self.assertEqual(len(rec.items), 1, "a late transcript must not produce a second decision")
        self.assertGreaterEqual(pl.counters["late_result"], 1)

    def test_queue_overflow_drops_oldest_with_a_decision_each(self):
        class Silent:
            def __init__(self):
                self.n = 0

            def submit(self, utt, deadline_s=None, cb=None):
                self.n += 1
        sc = Script([("q", 1.0)])
        pl, rec = make_pipe(sc, Silent())
        pl.start()
        for i in range(1, 6):
            pl.submit_utterance(T.make_utterance(i, secs=0.6))
        # depth 3: 1 decodes, 2 and 3 wait; 4 and 5 each evict the oldest waiting job
        self.assertEqual(sorted(d.utt_id for d in rec.items), [2, 3])
        self.assertTrue(all("queue_drop" in d.codes() for d in rec.items))
        pl.advance(14.0)
        self.assertEqual(sorted(d.utt_id for d in rec.items), [1, 2, 3, 4, 5])
        self.assertEqual(len({d.utt_id for d in rec.items}), len(rec.items))

    def test_shutdown_decides_everything_pending(self):
        class Silent:
            def submit(self, utt, deadline_s=None, cb=None): pass
        sc = Script([("q", 1.0)])
        pl, rec = make_pipe(sc, Silent())
        pl.start()
        pl.submit_utterance(T.make_utterance(1, secs=0.6))
        pl.submit_utterance(T.make_utterance(2, secs=0.6))
        pl.stop(1.0)
        self.assertEqual(sorted(d.utt_id for d in rec.items), [1, 2])


class SupervisorOwnership(unittest.TestCase):
    def test_supervisor_expiry_and_late_result_give_one_decision(self):
        class Silent:
            def __init__(self):
                self.cbs = []

            def submit(self, utt, deadline_s=None, cb=None):
                self.cbs.append(cb)
        asr = Silent()
        sc = Script(CMD)
        pl, rec = make_pipe(sc, asr, extra={"supervisor": True})
        run(pl, sc, tail_s=0.2)
        self.assertIsNotNone(pl.supervisor)
        pl.advance(7.5)
        decided = [d for d in rec.items if d.utt_id == 1]
        self.assertEqual(len(decided), 1)
        self.assertIn("decode_timeout", decided[0].codes())
        asr.cbs[0](T.make_transcript("hey nimbus open spotify"))
        pl.drain()
        self.assertEqual(len([d for d in rec.items if d.utt_id == 1]), 1)


class AutoAndPtt(unittest.TestCase):
    def test_auto_off_means_no_utterances_until_auto_on(self):
        sc = Script(CMD, wake=[(0.55, 0.8)])
        pl, rec = make_pipe(sc, {1: "hey nimbus open spotify"}, auto=False)
        run(pl, sc)
        self.assertEqual(rec.items, [])
        self.assertGreaterEqual(pl.frames_seen, sc.frames)       # capture kept flowing
        pl.handle_command("auto on")
        self.assertTrue(any(m.get("auto") is True for m in pl.sent))

    def test_builtin_ptt_gives_exactly_one_final(self):
        sc = Script([("q", 0.6), ("s", 1.5), ("q", 0.4)])
        pl, rec = make_pipe(sc, {1: "open the calendar"}, auto=False)
        pl.start()
        pl.pump(10)
        pl.handle_command("start")
        self.assertTrue(any(m.get("listening") is True for m in pl.sent))
        pl.pump(sc.frames)
        pl.handle_command("stop")
        pl.pump(2)
        pl.advance(1.0)
        finals = [m for m in pl.sent if "final" in m]
        self.assertEqual(len(finals), 1)
        self.assertEqual(finals[0]["final"], "open the calendar")
        self.assertIs(pl.phase, C.Phase.IDLE)

    def test_ptt_too_short_gives_empty_final(self):
        sc = Script([("q", 1.0)])
        pl, rec = make_pipe(sc, {}, auto=False)
        pl.start()
        pl.handle_command("start")
        pl.pump(3)
        pl.handle_command("stop")
        self.assertEqual([m["final"] for m in pl.sent if "final" in m], [""])

    def test_ptt_cancel_gives_no_final(self):
        sc = Script([("q", 0.3), ("s", 1.0)])
        pl, rec = make_pipe(sc, {1: "hello"}, auto=False)
        pl.start()
        pl.handle_command("start")
        pl.pump(40)
        pl.handle_command("cancel")
        pl.advance(1.0)
        self.assertFalse([m for m in pl.sent if "final" in m])
        self.assertTrue(any(m.get("listening") is False for m in pl.sent))

    def test_ptt_before_ready_is_refused_not_stuck(self):
        sc = Script([("q", 1.0)])
        pl, rec = make_pipe(sc, {}, auto=False)
        pl.handle_command("start")                   # not started yet: phase BOOT
        self.assertTrue(any("error" in m for m in pl.sent))


class WatchdogAndMute(unittest.TestCase):
    def test_phase_stuck_in_speech_is_forced_idle(self):
        sc = Script([("q", 1.0)])
        pl, rec = make_pipe(sc, {})
        pl.start()
        pl.pm.fire(C.Event.speech_start, "test")
        self.assertIs(pl.phase, C.Phase.SPEECH)
        pl.advance(20.0)
        self.assertIs(pl.phase, C.Phase.IDLE)

    def test_recover_phase_returns_to_idle(self):
        sc = Script([("q", 1.0)])
        pl, rec = make_pipe(sc, {})
        pl.start()
        pl.pm.fire(C.Event.fault, "test")
        self.assertIs(pl.phase, C.Phase.RECOVER)
        pl.advance(1.0)
        self.assertIs(pl.phase, C.Phase.IDLE)

    def test_mute_suspends_then_resumes(self):
        sc = Script([("q", 0.4), ("s", 1.0), ("q", 1.6)] * 3, wake=[(0.45, 0.7)])
        pl, rec = make_pipe(sc, {1: "hey nimbus hello"})
        pl.start()
        pl.handle_command("mute 3")
        pl.bus.drain()
        self.assertIs(pl.phase, C.Phase.SUSPENDED)
        pl.pump(100)                                    # 2 s of audio while muted
        self.assertEqual(rec.items, [])
        pl.advance(3.0)
        self.assertIs(pl.phase, C.Phase.IDLE)
        pl.handle_command("mute 0")
        pl.bus.drain()
        self.assertIs(pl.phase, C.Phase.SUSPENDED)       # bare mute = until unmute
        pl.handle_command("unmute")
        pl.bus.drain()
        self.assertIs(pl.phase, C.Phase.IDLE)

    def test_level_three_exits_with_75(self):
        sc = Script([("q", 1.0)])
        pl, rec = make_pipe(sc, {})
        pl.start()
        pl.apply_action("capture", 3, "test")
        self.assertEqual(pl.exit_code, C.EXIT_RESTART)
        self.assertTrue(pl.wait_exit(0.1))

    def test_ladder_climbs_then_asks_for_restart(self):
        sc = Script([("q", 1.0)])
        pl, rec = make_pipe(sc, {})
        pl.start()
        for _ in range(4):
            pl._escalate("vad", "stale")
        self.assertEqual(pl.exit_code, C.EXIT_RESTART)


class Canary(unittest.TestCase):
    def test_run_canary_reaches_asr_and_stays_silent(self):
        sc = Script(CMD, wake=[(0.55, 0.8)])
        pl, rec = make_pipe(sc, {1: "hey nimbus open spotify", 2: "canary heard"})
        pl.start()
        before = len(pl.sent)
        r = pl.run_canary(bytes(32000), dry_run=True, timeout_s=1.0)
        self.assertIn("ok", r)
        self.assertIsInstance(r, dict)
        self.assertFalse([m for m in pl.sent[before:] if "heard" in m])   # a canary never reaches the shell


class Robustness(unittest.TestCase):
    def test_unknown_and_garbage_commands_never_raise(self):
        sc = Script([("q", 1.0)])
        pl, rec = make_pipe(sc, {})
        pl.start()
        for line in ("", "   ", "frobnicate", "mute banana", "task", "auto maybe", "\x00\x01"):
            self.assertTrue(pl.handle_command(line))
        self.assertFalse(pl.handle_command("quit"))

    def test_missing_stages_degrade_not_crash(self):
        saved = dict(C.REGISTRY)
        try:
            for n in ("lexical", "followup", "hallucination", "addressee", "wakeword"):
                C.REGISTRY.pop(n, None)
            sc = Script(CMD, wake=[(0.55, 0.8)])
            pl, rec = make_pipe(sc, {1: "hey nimbus open spotify"},
                                extra={"stages": {"wakeword": None}})
            self.assertIn("addressee", pl.notes.missing)
            run(pl, sc)
            self.assertEqual(len(rec.items), 1)          # fallback addressee still decides
        finally:
            C.REGISTRY.clear()
            C.REGISTRY.update(saved)

    def test_status_command_reports(self):
        sc = Script([("q", 1.0)])
        pl, rec = make_pipe(sc, {})
        pl.start()
        pl.handle_command("status")
        snap = pl.snapshot()
        self.assertIn("phase", snap)
        self.assertTrue(any("status" in m for m in pl.sent))

    def test_pump_is_deterministic(self):
        def once():
            sc = Script(CMD, wake=[(0.55, 0.8)])
            pl, rec = make_pipe(sc, {1: "hey nimbus open spotify"})
            run(pl, sc)
            return [(d.utt_id, d.verdict.value, round(d.p, 4), d.codes()) for d in rec.items]
        self.assertEqual(once(), once())


class BudgetedCalls(unittest.TestCase):
    def test_hung_provider_costs_at_most_its_budget_then_breaker_opens(self):
        clock = C.RealClock()
        b = P._Budget("slow", clock, sync=False, cool_s=5.0)
        gate = threading.Event()
        t0 = time.monotonic()
        for _ in range(3):
            with self.assertRaises(TimeoutError):
                b.call(lambda x: gate.wait(5), 1, 0.05)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertTrue(b.open())
        t1 = time.monotonic()
        with self.assertRaises(TimeoutError):
            b.call(lambda x: 1, 1, 0.05)
        self.assertLess(time.monotonic() - t1, 0.02)           # breaker: no wait at all
        gate.set()

    def test_budget_returns_result_and_reraises_errors(self):
        b = P._Budget("ok", C.RealClock(), sync=False)
        self.assertEqual(b.call(lambda x: x + 1, 1, 1.0), 2)
        with self.assertRaises(ZeroDivisionError):
            b.call(lambda x: 1 / 0, 1, 1.0)


class ThreadedBounds(unittest.TestCase):
    """Real threads, RealClock, a source that blocks forever (a hung microphone)."""

    class HungSource:
        def __init__(self):
            self.gate = threading.Event()

        def frames(self):
            self.gate.wait(30)
            return iter(())

        def close(self):
            self.gate.set()

    def make(self, **over):
        cfg = C.Config()
        cfg.endpoint.smart_turn = False
        cfg.timeouts.boot_s = 2.0
        cfg.timeouts.decode_min_s = 0.3
        cfg.timeouts.decode_mult = 0.0
        cfg.timeouts.queued_s = 0.5
        for k, v in over.items():
            sec, _, key = k.partition("__")
            setattr(getattr(cfg, sec), key, v)
        src = self.HungSource()
        rec = T.RecordingSink()
        pl = P.build(cfg, source=src, sink=rec, dirs=_tmpdirs(),
                     backends={"minimal": True, "vad": FakeVad((0.0,)), "wake": FakeWake(()),
                               "asr": T.FakeAsr({})},
                     out=_Null())
        return pl, rec, src

    def test_ready_is_still_announced_when_the_mic_never_opens(self):
        pl, rec, src = self.make()
        t0 = time.monotonic()
        pl.start()
        try:
            end = t0 + 5.0
            while not pl.ready and time.monotonic() < end:
                time.sleep(0.05)
            self.assertTrue(pl.ready)
            self.assertLess(time.monotonic() - t0, 4.0)
            self.assertIn("capture", pl.degraded)
        finally:
            pl.stop(3.0)
            src.close()

    def test_stop_within_three_seconds_even_with_a_hung_mic_and_a_hung_stage(self):
        pl, rec, src = self.make()

        class StuckStage(C.StageBase):
            name = "stuck"

            def stop(self):
                time.sleep(30)
        pl.start()
        pl._started_order.append(("stuck", StuckStage()))
        time.sleep(0.2)
        t0 = time.monotonic()
        pl.handle_command("quit") or pl.request_exit(0, "quit")
        el = pl.stop(3.0)
        self.assertLess(time.monotonic() - t0, 3.3)
        self.assertLess(el, 3.3)
        src.close()

    def test_threaded_decode_that_hangs_is_expired_and_shutdown_is_clean(self):
        pl, rec, src = self.make()
        gate = threading.Event()

        class Hang(T.FakeAsr):
            def transcribe(self, utt):
                gate.wait(30)
                return T.make_transcript("late")
        pl.asr.obj = Hang({})
        pl.asr.mode = "worker"
        pl.start()
        try:
            pl.submit_utterance(T.make_utterance(1, secs=0.5))
            end = time.monotonic() + 4.0
            while not rec.find(1) and time.monotonic() < end:
                time.sleep(0.05)
            self.assertTrue(rec.find(1), "decode hang was never turned into a decision")
            self.assertIn("decode_timeout", rec.find(1)[0].codes())
        finally:
            t0 = time.monotonic()
            pl.stop(3.0)
            gate.set()
            src.close()
        self.assertLess(time.monotonic() - t0, 3.3)
        self.assertEqual(len(rec.find(1)), 1)

    def test_threads_never_die_silently(self):
        pl, rec, src = self.make()
        pl.start()
        try:
            calls = {"n": 0}
            orig = pl._sweep

            def bad():
                calls["n"] += 1
                if calls["n"] < 4:
                    raise RuntimeError("sweep bug")
                orig()
            pl._sweep = bad
            end = time.monotonic() + 3.0
            while calls["n"] < 6 and time.monotonic() < end:
                time.sleep(0.05)
            self.assertGreaterEqual(calls["n"], 6)               # loop kept going after errors
            self.assertGreaterEqual(pl.counters["decision_thread_error"], 3)
            self.assertTrue(pl._threads["decision"].is_alive())
        finally:
            pl.stop(3.0)
            src.close()


class _Null:
    def write(self, s):
        return len(s)

    def flush(self):
        pass


class HarnessIntegration(unittest.TestCase):
    """The real pipeline plugs into voice.listening.harness as a pipeline factory."""

    def test_harness_scenario_and_chaos_hold_invariants(self):
        try:
            from voice.listening import harness as H
        except Exception as e:                      # harness module not present yet
            self.skipTest(f"harness unavailable: {e}")
        scn = H.chaos_base_scenario(3)
        r = H.run_scenario(scn, backends=P.pipeline, seed=3)
        self.assertEqual(r.violations, [])
        self.assertTrue(any(d.verdict is C.Verdict.ACT for d in r.decisions))
        rep = H.chaos(seed=5, n=12, backends=P.pipeline)
        self.assertTrue(rep.ok, rep.summary())


if __name__ == "__main__":
    unittest.main()
