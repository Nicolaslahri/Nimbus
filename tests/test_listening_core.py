import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import threading
import time
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening.core import (Event, JobState, Phase, PhaseMachine, JobTracker, Verdict)


def machine(**timeouts):
    clk = C.FakeClock()
    cfg = C.Config()
    for k, v in timeouts.items():
        setattr(cfg.timeouts, k, v)
    bus = C.Bus()
    return clk, PhaseMachine(clk, cfg, bus), bus


class Clocks(unittest.TestCase):
    def test_fake_clock_moves_only_on_advance(self):
        c = C.FakeClock(5.0)
        self.assertEqual(c.now(), 5.0)
        c.advance(2.5)
        self.assertEqual(c.now(), 7.5)
        self.assertEqual(c.wall(), 1_700_000_000.0 + 2.5)
        with self.assertRaises(ValueError):
            c.advance(-1)

    def test_sleepers_wake_in_order_at_their_deadline(self):
        c = C.FakeClock()
        seen = []

        def sleeper(name, s):
            c.sleep(s)
            seen.append((name, c.now()))
        ts = [threading.Thread(target=sleeper, args=("b", 2.0)),
              threading.Thread(target=sleeper, args=("a", 1.0))]
        for t in ts:
            t.start()
        self.assertTrue(c.wait_for_sleepers(2))
        c.advance(3.0)
        for t in ts:
            t.join(2)
        self.assertEqual(seen, [("a", 1.0), ("b", 2.0)])
        self.assertEqual(c.now(), 3.0)

    def test_real_clock_basics(self):
        r = C.RealClock()
        a = r.now()
        r.sleep(0.001)
        self.assertGreater(r.now(), a)


class Types(unittest.TestCase):
    def test_constants(self):
        self.assertEqual((C.SR, C.FRAME_MS, C.FRAME_SAMPLES, C.FRAME_BYTES), (16000, 20, 320, 640))
        self.assertEqual((C.F_GAP, C.F_AEC, C.F_REPLAY), (1, 2, 4))

    def test_reason_codes_validated(self):
        C.Reason("wake_hit", "wakeword")
        with self.assertRaises(ValueError):
            C.Reason("wake-hit", "x")
        self.assertEqual(len(C.REASONS), 28)
        self.assertTrue(all(r == r.lower() and " " not in r for r in C.REASONS))

    def test_decision_json_roundtrip(self):
        d = C.Decision(7, Verdict.ASK, 0.55, "play music", "en", "command",
                       (C.Reason("cmd_like", "lexical", 0.4, "x"),), {"wake.hit": 1.0},
                       "idle", "active", 120, 12.5)
        j = json.loads(json.dumps(d.to_json()))
        self.assertEqual(j["verdict"], "ask")
        d2 = C.Decision.from_json(j)
        self.assertEqual(d2.verdict, Verdict.ASK)
        self.assertEqual(d2.codes(), ("cmd_like",))
        self.assertEqual(d2.feats, {"wake.hit": 1.0})
        line = C.log_line(d, 99.0)
        self.assertEqual((line["v"], line["ts"]), (1, 99.0))
        self.assertEqual(C.Decision.from_json(line).utt_id, 7)   # extra keys tolerated

    def test_feature_keys_unique(self):
        self.assertEqual(len(C.FEATURE_KEYS), len(set(C.FEATURE_KEYS)))
        self.assertIn("barge.word", C.FEATURE_SET)

    def test_all_exports_exist(self):
        for n in C.__all__:
            self.assertTrue(hasattr(C, n), n)
        self.assertEqual(len(C.__all__), len(set(C.__all__)))

    def test_utterance_audio_s(self):
        u = T.make_utterance(secs=2.0)
        self.assertAlmostEqual(u.audio_s, 2.0, places=3)


class ConfigTests(unittest.TestCase):
    def test_exact_defaults(self):
        c = C.Config()
        self.assertEqual((c.audio.source, c.audio.stall_s, c.audio.ring_s), ("default", 1.0, 10))
        self.assertEqual((c.vad.on, c.vad.off, c.vad.floor_ratio, c.vad.floor_min), (0.5, 0.35, 2.8, 0.012))
        self.assertEqual((c.endpoint.silence_ms, c.endpoint.silence_max_ms, c.endpoint.preroll_ms,
                          c.endpoint.pad_ms, c.endpoint.max_utt_s, c.endpoint.min_utt_ms), (600, 1200, 300, 150, 15.0, 250))
        self.assertEqual((c.wake.threshold, c.wake.media_bonus, c.wake.patience), (0.5, 0.12, 2))
        self.assertEqual((c.asr.model, c.asr.langs, c.asr.beam), ("large-v3-turbo", ("en", "hi"), 5))
        self.assertEqual((c.filters.hall_drop, c.filters.cps_max, c.filters.cps_min,
                          c.filters.lp_floor, c.filters.comp_max), (0.9, 25.0, 2.0, -1.5, 2.4))
        self.assertEqual((c.addressee.act, c.addressee.ask, c.addressee.followup_act,
                          c.addressee.media_bonus, c.addressee.game_bonus), (0.70, 0.40, 0.50, 0.10, 0.15))
        self.assertEqual((c.followup.base_s, c.followup.min_s, c.followup.max_s), (8.0, 5.0, 12.0))
        self.assertEqual((c.barge.window_ms, c.barge.vad_on, c.barge.grace_ms), (1500, 0.6, 300))
        self.assertEqual((c.context.poll_s, c.context.call_enter_s, c.context.call_exit_s), (1.5, 2.0, 5.0))
        t = c.timeouts
        self.assertEqual((t.boot_s, t.speech_s, t.followup_s, t.ptt_s, t.recover_s, t.suspend_s),
                         (120.0, 15.0, 8.0, 60.0, 10.0, None))
        self.assertEqual((c.log.path, c.log.max_mb, c.log.ring, c.test.seed),
                         ("~/.cache/nimbus-listening.jsonl", 20, 500, 1234))
        self.assertEqual(C.config_problems(c), [])

    def test_roundtrip_and_overlay(self):
        c = C.Config()
        d = json.loads(json.dumps(c.to_dict()))
        self.assertEqual(C.Config.from_dict(d), c)
        unknown = []
        c2 = c.overlay({"vad": {"on": 0.6, "nope": 1}, "asr": {"langs": ["en"]},
                        "timeouts": {"suspend_s": 30}, "bogus": {}}, unknown)
        self.assertEqual(c2.vad.on, 0.6)
        self.assertEqual(c2.asr.langs, ("en",))
        self.assertEqual(c2.timeouts.suspend_s, 30.0)
        self.assertEqual(sorted(unknown), ["bogus", "vad.nope"])
        self.assertEqual(c.vad.on, 0.5)         # overlay copies

    def test_problems(self):
        c = C.Config()
        c.vad.off = 0.9
        c.endpoint.max_utt_s = 99
        self.assertEqual(len(C.config_problems(c)), 2)


class FaultHookTests(unittest.TestCase):
    def test_noop_until_armed(self):
        f = C.FaultHook()
        f.hit("capture.read")
        f.arm("capture.read", "raise", n=2)
        for _ in range(2):
            with self.assertRaises(C.InjectedFault):
                f.hit("capture.read")
        f.hit("capture.read")                      # exhausted
        self.assertEqual(f.fired["capture.read"], 2)

    def test_sleep_uses_fake_clock(self):
        clk = C.FakeClock()
        f = C.FaultHook(clk)
        f.arm("asr.decode", "sleep", secs=3)
        t = threading.Thread(target=f.hit, args=("asr.decode",))
        t.start()
        self.assertTrue(clk.wait_for_sleepers(1))
        clk.advance(3)
        t.join(2)
        self.assertFalse(t.is_alive())

    def test_hang_released(self):
        f = C.FaultHook()
        f.arm("aec.process", "hang")
        t = threading.Thread(target=f.hit, args=("aec.process",), daemon=True)
        t.start()
        t.join(0.1)
        self.assertTrue(t.is_alive())
        f.disarm()
        t.join(2)
        self.assertFalse(t.is_alive())

    def test_bad_kind(self):
        with self.assertRaises(ValueError):
            C.FaultHook().arm("x", "explode")


class PhaseTests(unittest.TestCase):
    def test_table_legal_and_total_paths(self):
        # every phase can reach IDLE using table entries only, from anywhere
        for ph in Phase:
            seen, frontier = {ph}, [ph]
            while frontier:
                cur = frontier.pop()
                for (p, _e), n in C.PHASE_TABLE.items():
                    if p is cur and n not in seen:
                        seen.add(n)
                        frontier.append(n)
            self.assertIn(Phase.IDLE, seen, ph)
        for (p, e), n in C.PHASE_TABLE.items():
            self.assertIsInstance(p, Phase)
            self.assertIsInstance(n, Phase)
        for ph in Phase:
            if ph is not Phase.RECOVER:
                self.assertIn((ph, Event.fault), C.PHASE_TABLE, ph)

    def test_boot_to_idle_and_speech_cycle(self):
        clk, pm, bus = machine()
        self.assertIs(pm.phase, Phase.BOOT)
        self.assertEqual(pm.remaining(), 120.0)
        pm.fire(Event.boot_ok)
        self.assertIs(pm.phase, Phase.IDLE)
        self.assertIsNone(pm.remaining())
        pm.fire(Event.speech_start)
        self.assertEqual(pm.remaining(), 15.0)
        pm.fire(Event.speech_end)
        self.assertIs(pm.phase, Phase.IDLE)

    def test_illegal_ignored_and_counted(self):
        clk, pm, bus = machine()
        pm.fire(Event.boot_ok)
        self.assertIs(pm.fire(Event.speech_end), Phase.IDLE)
        self.assertIs(pm.fire(Event.ptt_stop), Phase.IDLE)
        self.assertEqual(pm.illegal["idle+speech_end"], 1)
        self.assertEqual(sum(pm.illegal.values()), 2)

    def test_speech_timeout_forces_idle(self):
        clk, pm, bus = machine()
        pm.fire(Event.boot_ok)
        pm.fire(Event.speech_start)
        clk.advance(14.9)
        self.assertEqual(pm.check_deadlines(), [])
        clk.advance(0.2)
        self.assertEqual(pm.check_deadlines(), [(Phase.SPEECH, Event.timeout)])
        self.assertIs(pm.phase, Phase.IDLE)
        self.assertEqual(pm.check_deadlines(), [])

    def test_every_deadline_phase_times_out(self):
        for setup, ph, secs, after in [
            ([Event.boot_ok, Event.followup_open], Phase.FOLLOWUP, 8, Phase.IDLE),
            ([Event.boot_ok, Event.ptt_start], Phase.PTT, 60, Phase.IDLE),
            ([], Phase.BOOT, 120, Phase.RECOVER),
            ([Event.boot_ok, Event.fault], Phase.RECOVER, 10, Phase.RECOVER),
        ]:
            clk, pm, bus = machine()
            for e in setup:
                pm.fire(e)
            self.assertIs(pm.phase, ph)
            clk.advance(secs + 0.01)
            self.assertEqual(pm.check_deadlines(), [(ph, Event.timeout)])
            self.assertIs(pm.phase, after)

    def test_recover_rearms_and_repeat_fault_does_not_extend(self):
        clk, pm, bus = machine()
        pm.fire(Event.boot_ok)
        pm.fire(Event.fault)
        clk.advance(6)
        pm.fire(Event.fault)
        self.assertAlmostEqual(pm.remaining(), 4.0)
        clk.advance(4.5)
        self.assertEqual(len(pm.check_deadlines()), 1)
        self.assertIs(pm.phase, Phase.RECOVER)
        self.assertAlmostEqual(pm.remaining(), 10.0)
        pm.fire(Event.recovered)
        self.assertIs(pm.phase, Phase.IDLE)

    def test_suspended_has_no_deadline_unless_configured(self):
        clk, pm, bus = machine()
        pm.fire(Event.boot_ok)
        pm.fire(Event.suspend)
        clk.advance(1e6)
        self.assertEqual(pm.check_deadlines(), [])
        pm.fire(Event.resume)
        clk2, pm2, _ = machine(suspend_s=30.0)
        pm2.fire(Event.boot_ok)
        pm2.fire(Event.suspend)
        clk2.advance(31)
        self.assertEqual(len(pm2.check_deadlines()), 1)
        self.assertIs(pm2.phase, Phase.IDLE)

    def test_force_idle_from_every_phase(self):
        for ph in Phase:
            clk, pm, bus = machine()
            pm._phase = ph
            pm._deadline = clk.now() + 5
            pm.force_idle("test")
            self.assertIs(pm.phase, Phase.IDLE)
            self.assertIsNone(pm.remaining())
        self.assertEqual(pm.forced, 1)

    def test_adaptive_followup_deadline(self):
        clk, pm, bus = machine()
        pm.fire(Event.boot_ok)
        pm.fire(Event.followup_open, deadline_s=5.0)
        self.assertEqual(pm.remaining(), 5.0)
        pm.fire(Event.speech_start)
        self.assertEqual(pm.remaining(), 15.0)

    def test_phase_changed_published(self):
        clk, pm, bus = machine()
        got = []
        bus.subscribe("phase.changed", got.append)
        pm.fire(Event.boot_ok)
        pm.fire(Event.speech_start)
        clk.advance(20)
        pm.check_deadlines()
        bus.drain()
        self.assertEqual([(g["old"], g["new"]) for g in got],
                         [("boot", "idle"), ("idle", "speech"), ("speech", "idle")])
        self.assertEqual(got[-1]["why"], "timeout")

    def test_thread_safety_smoke(self):
        clk, pm, bus = machine()
        pm.fire(Event.boot_ok)
        evs = [Event.speech_start, Event.speech_end, Event.ptt_start, Event.ptt_cancel,
               Event.fault, Event.recovered, Event.suspend, Event.resume, Event.followup_open,
               Event.followup_close, Event.utt_cap]

        def worker(seed):
            import random
            r = random.Random(seed)
            for _ in range(2000):
                pm.fire(r.choice(evs))
                pm.check_deadlines()
                pm.remaining()
        ts = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        [t.start() for t in ts]
        [t.join(20) for t in ts]
        self.assertFalse(any(t.is_alive() for t in ts))
        pm.force_idle()
        self.assertIs(pm.phase, Phase.IDLE)


class JobTests(unittest.TestCase):
    def setUp(self):
        self.clk = C.FakeClock()
        self.cfg = C.Config()
        self.bus = C.Bus()
        self.jt = JobTracker(self.clk, self.cfg, self.bus)

    def utt(self, i, source="auto", secs=1.0):
        return T.make_utterance(i, secs=secs, source=source)

    def test_queue_depth_drops_oldest_non_barge(self):
        for i in (1, 2, 3):
            self.jt.submit(self.utt(i, "barge" if i == 1 else "auto"))
            self.clk.advance(0.1)
        j4 = self.jt.submit(self.utt(4))
        self.assertEqual(j4.dropped_ids, [2])
        self.assertIs(self.jt.get(2).state, JobState.DROPPED)
        self.assertIs(self.jt.get(1).state, JobState.QUEUED)
        self.assertEqual(len(self.jt.active()), 3)

    def test_all_barge_newcomer_barge_drops_oldest(self):
        for i in (1, 2, 3):
            self.jt.submit(self.utt(i, "barge"))
            self.clk.advance(0.1)
        j = self.jt.submit(self.utt(4, "barge"))
        self.assertEqual(j.dropped_ids, [1])

    def test_newcomer_loses_when_nothing_droppable(self):
        for i in (1, 2, 3):
            self.jt.submit(self.utt(i))
            self.jt.advance(i, JobState.DECODING)
        j = self.jt.submit(self.utt(4))
        self.assertIs(j.state, JobState.DROPPED)
        self.assertEqual(len(self.jt.active()), 3)

    def test_deadlines_per_state(self):
        self.jt.submit(self.utt(1, secs=1.0))
        self.clk.advance(6.01)
        self.assertEqual([j.id for j in self.jt.expired()], [1])
        self.assertEqual(self.jt.expired(), [])         # exactly once
        self.assertIs(self.jt.get(1).state, JobState.EXPIRED)

        self.jt.submit(self.utt(2, secs=2.0))
        self.jt.advance(2, JobState.DECODING)
        self.clk.advance(5.9)                           # max(4, 3*2)=6
        self.assertEqual(self.jt.expired(), [])
        self.clk.advance(0.2)
        self.assertEqual(len(self.jt.expired()), 1)

        self.jt.submit(self.utt(3, secs=0.5))
        self.jt.advance(3, JobState.DECODING)
        self.clk.advance(4.1)                           # floor of 4 s
        self.assertEqual(len(self.jt.expired()), 1)

        self.jt.submit(self.utt(4))
        self.jt.advance(4, JobState.DECIDING)
        self.clk.advance(1.6)
        self.assertEqual(len(self.jt.expired()), 1)
        self.jt.submit(self.utt(5))
        self.jt.advance(5, JobState.DISPATCH)
        self.clk.advance(1.9)
        self.assertEqual(self.jt.expired(), [])
        self.clk.advance(0.2)
        self.assertEqual(len(self.jt.expired()), 1)

    def test_done_not_expired_and_no_regress(self):
        self.jt.submit(self.utt(1))
        self.jt.advance(1, JobState.DECIDING)
        self.jt.advance(1, JobState.QUEUED)             # backwards ignored
        self.assertIs(self.jt.get(1).state, JobState.DECIDING)
        self.jt.advance(1, JobState.DONE)
        self.clk.advance(100)
        self.assertEqual(self.jt.expired(), [])
        self.jt.advance(999, JobState.DONE)             # unknown id: no raise

    def test_job_state_events(self):
        got = []
        self.bus.subscribe("job.state", got.append)
        self.jt.submit(self.utt(1))
        self.jt.advance(1, JobState.DONE)
        self.bus.drain()
        self.assertEqual([g["state"] for g in got], ["queued", "done"])

    def test_history_bounded(self):
        for i in range(300):
            self.jt.submit(self.utt(i))
            self.jt.advance(i, JobState.DONE)
        self.assertLessEqual(len(self.jt._done), JobTracker.HISTORY)


class BusTests(unittest.TestCase):
    def test_drop_oldest_counts(self):
        bus = C.Bus(depth=4)
        got = []
        bus.subscribe("x", got.append)
        for i in range(10):
            bus.publish("x", {"i": i})
        self.assertEqual(bus.stats()["drops"], 6)
        bus.drain()
        self.assertEqual([g["i"] for g in got], [6, 7, 8, 9])
        self.assertEqual(got[0]["_topic"], "x")

    def test_default_depth_256(self):
        bus = C.Bus()
        bus.subscribe("x", lambda p: None)
        for i in range(300):
            bus.publish("x", {})
        self.assertEqual(bus.stats()["drops"], 44)

    def test_unsubscribe_wildcard_and_isolation(self):
        bus = C.Bus()
        a, b = [], []
        un = bus.subscribe("t", a.append)
        bus.subscribe("*", b.append)
        bus.subscribe("t", lambda p: 1 / 0)           # failing handler
        bus.publish("t", {"v": 1})
        bus.publish("u", {"v": 2})
        bus.drain()
        self.assertEqual(len(a), 1)
        self.assertEqual(len(b), 2)
        self.assertEqual(bus.stats()["errors"], 1)
        un()
        bus.publish("t", {})
        bus.drain()
        self.assertEqual(len(a), 1)

    def test_payload_not_shared(self):
        bus = C.Bus()
        got = []
        bus.subscribe("t", lambda p: (p.update(x=1), got.append(p)))
        bus.subscribe("t", got.append)
        bus.publish("t", {})
        bus.drain()
        self.assertNotIn("x", got[1])

    def test_threaded_delivery(self):
        bus = C.Bus()
        ev = threading.Event()
        bus.subscribe("t", lambda p: ev.set())
        bus.start()
        try:
            bus.publish("t", {})
            self.assertTrue(ev.wait(2))
        finally:
            bus.stop()

    def test_hung_handler_does_not_stall_others(self):
        bus = C.Bus(budget_s=0.05)
        release = threading.Event()
        started = threading.Event()
        ok = threading.Event()

        def hang(p):
            started.set()
            release.wait(10)
        bus.subscribe("a", hang)
        bus.subscribe("b", lambda p: ok.set())
        bus.start()
        try:
            bus.publish("a", {})
            self.assertTrue(started.wait(2))
            time.sleep(0.12)
            bus.publish("b", {})                 # publish itself rescues the bus
            self.assertTrue(ok.wait(2))
            self.assertGreaterEqual(bus.stats()["replaced"], 1)
        finally:
            release.set()
            bus.stop()

    def test_publish_never_blocks(self):
        bus = C.Bus()
        bus.subscribe("t", lambda p: time.sleep(1))
        t0 = time.monotonic()
        for _ in range(1000):
            bus.publish("t", {})
        self.assertLess(time.monotonic() - t0, 0.5)


class HeartbeatTests(unittest.TestCase):
    def test_stale_and_beat(self):
        clk = C.FakeClock()
        hb = C.Heartbeats(clk)
        calls = []
        hb.register("capture", 1.0, calls.append)
        hb.register("asr", 5.0)
        clk.advance(2)
        self.assertEqual(hb.stale(), ["capture"])
        hb.beat("capture")
        self.assertEqual(hb.stale(), [])
        self.assertAlmostEqual(hb.age("capture"), 0.0)
        clk.advance(6)
        self.assertEqual(sorted(hb.stale()), ["asr", "capture"])
        hb.pause("asr")
        self.assertEqual(hb.stale(), ["capture"])
        hb.resume("asr")
        self.assertEqual(hb.age("asr"), 0.0)
        hb.restart_fn("capture")(1)
        self.assertEqual(calls, [1])
        self.assertEqual(hb.age("nope"), float("inf"))
        hb.beat("nope")


class SinkTests(unittest.TestCase):
    def test_ring_and_multi(self):
        ring = C.RingSink(3)
        rec = T.RecordingSink()

        class Bad:
            def emit(self, d):
                raise RuntimeError

        m = C.MultiSink(Bad(), ring, rec)
        for i in range(5):
            m.emit(C.make_decision(i, Verdict.IGNORE if i % 2 else Verdict.ACT))
        self.assertEqual(m.errors, 5)
        self.assertEqual([d.utt_id for d in ring.recent(10)], [2, 3, 4])
        self.assertEqual(ring.last_ignored().utt_id, 3)
        self.assertEqual(len(rec.items), 5)


class SupervisionShape(unittest.TestCase):
    def test_protocols_and_action(self):
        a = C.Action("capture", 1, "stale")
        self.assertEqual((a.component, a.level, a.why), ("capture", 1, "stale"))

        class Sup:
            def start(self): pass
            def stop(self): pass
            def tick(self): return [a]
        self.assertIsInstance(Sup(), C.SupervisorLike)
        self.assertEqual(C.EXIT_RESTART, 75)
        self.assertEqual(C.BACKOFF_S, (0.25, 0.5, 1.0, 2.0, 5.0))

    def test_tick_thread_survives_errors(self):
        n = []

        def fn():
            n.append(1)
            raise RuntimeError
        t = C.TickThread(fn, 0.005)
        t.start()
        time.sleep(0.1)
        t.stop()
        self.assertGreater(len(n), 2)
        self.assertEqual(t.errors, len(n))


class CtxTests(unittest.TestCase):
    def test_make_has_no_threads_or_disk(self):
        before = threading.active_count()
        ctx = T.make_ctx()
        self.assertEqual(threading.active_count(), before)
        self.assertEqual(ctx.platform, "linux")
        self.assertFalse(ctx.dirs.cache.exists())
        a = ctx.rng.random()
        self.assertEqual(T.make_ctx().rng.random(), a)      # seeded
        ctx.fault.hit("anything")

    def test_import_has_no_threads(self):
        import subprocess, sys
        out = subprocess.run([sys.executable, "-c",
                              "import threading, voice.listening; print(threading.active_count())"],
                             capture_output=True, text=True, cwd=str(__import__('pathlib').Path(__file__).parent.parent))
        self.assertEqual(out.stdout.strip(), "1", out.stderr)


class TestingHelpers(unittest.TestCase):
    def test_tone_level_and_frames(self):
        pcm = T.tone(440, 1.0, amp=0.5)
        self.assertEqual(len(pcm), C.BYTES_PER_SECOND)
        self.assertAlmostEqual(T.rms(pcm), 0.5 / 2 ** 0.5, delta=0.01)
        fr = T.to_frames(pcm)
        self.assertEqual(len(fr), 50)
        self.assertTrue(all(len(f.pcm) == C.FRAME_BYTES for f in fr))
        self.assertAlmostEqual(fr[10].t, 0.2)
        self.assertEqual(T.frames_to_pcm(fr), pcm)

    def test_partial_frame_padded(self):
        fr = T.to_frames(bytes(700))
        self.assertEqual(len(fr), 2)

    def test_noise_deterministic_and_speech_like_has_modulation(self):
        self.assertEqual(T.noise(0.2, seed=3), T.noise(0.2, seed=3))
        self.assertNotEqual(T.noise(0.2, seed=3), T.noise(0.2, seed=4))
        s = T.speech_like(1.0, seed=1)
        self.assertEqual(s, T.speech_like(1.0, seed=1))
        wins = [T.rms(s[i:i + 640]) for i in range(0, len(s) - 640, 640)]
        self.assertGreater(max(wins), 4 * (min(wins) + 1e-4))     # syllable gaps
        self.assertGreater(T.rms(s), 0.02)

    def test_snr_mix(self):
        sig = T.speech_like(1.0, seed=2)
        out = T.mix_at_snr(sig, T.noise(1.0, 0.3, seed=1), 10.0)
        extra = T.gain(T.noise(1.0, 0.3, seed=1), 1.0)
        self.assertEqual(len(out), len(sig))
        self.assertLess(T.dbfs(out) - T.dbfs(sig), 1.0)
        self.assertGreater(T.dbfs(T.scale_to_dbfs(sig, -20)), -21)

    def test_mix_clips_not_wraps(self):
        loud = T.tone(100, 0.1, amp=0.9)
        pk = T.peak(T.mix(loud, loud))
        self.assertTrue(0.99 <= pk <= 1.001, pk)

    def test_wav_roundtrip(self):
        import tempfile, os
        pcm = T.tone(300, 0.2)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.wav")
            T.write_wav(p, pcm)
            self.assertEqual(T.read_wav(p), pcm)
            src = T.ScriptedSource(p)
            self.assertEqual(T.frames_to_pcm(list(src.frames()))[:len(pcm)], pcm)

    def test_scripted_source_gaps_and_close(self):
        src = T.ScriptedSource(T.silence(0.2), gaps={3: 5})
        fr = list(src.frames())
        self.assertEqual(len(fr), 10)
        self.assertTrue(fr[3].flags & C.F_GAP)
        self.assertEqual(fr[3].seq, 3 + 5)
        self.assertEqual(fr[4].seq, 4 + 5)
        src2 = T.ScriptedSource(T.silence(0.2))
        it = src2.frames()
        next(it)
        src2.close()
        self.assertEqual(list(it), [])

    def test_fake_asr(self):
        asr = T.FakeAsr(["hey nimbus play music", RuntimeError("boom")])
        u = T.make_utterance(1, secs=2.0)
        tr = asr.transcribe(u)
        self.assertEqual(tr.text, "hey nimbus play music")
        self.assertEqual(len(tr.segments[0].words), 4)
        self.assertAlmostEqual(tr.audio_s, 2.0, places=2)
        with self.assertRaises(RuntimeError):
            asr.transcribe(u)
        self.assertEqual(asr.transcribe(u).text, "")
        self.assertEqual(T.FakeAsr({5: "x"}).transcribe(T.make_utterance(5)).text, "x")

    def test_make_evidence(self):
        ev = T.make_evidence(text="stop", mode=C.Mode.CALL)
        self.assertEqual(ev.tr.text, "stop")
        self.assertIs(ev.mode, C.Mode.CALL)
        self.assertIsNone(T.make_evidence().tr)


if __name__ == "__main__":
    unittest.main()
