import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening.supervisor import Supervisor, canary_pcm, read_heartbeat_file


class Comp:
    def __init__(self, name, fail=False, hang=False):
        self.name = name
        self.restarts = []
        self.resets = 0
        self.flushed = []
        self.stops = []
        self.closed = 0
        self.fail, self.hang = fail, hang
        self.ping_ok = True
        self.pings = 0
        self.out = []
        self.hang_ev = threading.Event()

    def restart(self, level):
        if self.hang:
            self.hang_ev.wait(5)
        if self.fail:
            raise RuntimeError("boom")
        self.restarts.append(level)

    def reset(self):
        self.resets += 1

    def flush(self, reason):
        self.flushed.append(reason)
        out, self.out = self.out, []
        return out

    def stop(self, forced=False):
        self.stops.append(forced)

    def followup_close(self):
        self.closed += 1

    def ping(self):
        self.pings += 1
        return self.ping_ok


def build(cfg=None, comps=None, **kw):
    ctx = T.make_ctx(cfg)
    ph = C.PhaseMachine(ctx.clock, ctx.cfg, ctx.bus)
    jobs = C.JobTracker(ctx.clock, ctx.cfg, ctx.bus)
    comps = comps if comps is not None else {k: Comp(k) for k in
            ("capture", "asr_pool", "endpoint", "vad", "aec", "decision", "ptt", "followup")}
    kw.setdefault("call_timeout_s", 0.5)
    sup = Supervisor(ctx, ph, jobs, ctx.beats, comps, exit_fn=kw.pop("exit_fn", lambda c: None), **kw)
    ph.fire(C.Event.boot_ok)
    return ctx, ph, jobs, comps, sup


def utt(i, secs=1.0, source="auto"):
    return T.make_utterance(i, T.silence(secs))


class PhaseStuck(unittest.TestCase):
    def test_speech_cap_flushes_endpoint_and_idles(self):
        ctx, ph, jobs, comps, sup = build()
        ph.fire(C.Event.speech_start)
        comps["endpoint"].out = [utt(5)]
        ctx.clock.advance(14.9)
        sup.tick()
        self.assertIs(ph.phase, C.Phase.SPEECH)
        ctx.clock.advance(0.2)
        sup.tick()
        self.assertIs(ph.phase, C.Phase.IDLE)
        self.assertEqual(comps["endpoint"].flushed, ["cap"])
        self.assertIsNotNone(jobs.get(5))          # cut-off audio still gets decoded

    def test_followup_timeout_closes(self):
        ctx, ph, jobs, comps, sup = build()
        ph.fire(C.Event.followup_open)
        ctx.clock.advance(8.1)
        sup.tick()
        self.assertIs(ph.phase, C.Phase.IDLE)
        self.assertEqual(comps["followup"].closed, 1)

    def test_ptt_timeout_stops_forced(self):
        ctx, ph, jobs, comps, sup = build()
        ph.fire(C.Event.ptt_start)
        ctx.clock.advance(60.1)
        sup.tick()
        self.assertIs(ph.phase, C.Phase.IDLE)
        self.assertEqual(comps["ptt"].stops, [True])

    def test_recover_timeout_escalates_and_eventually_exits(self):
        codes = []
        ctx, ph, jobs, comps, sup = build(exit_fn=codes.append)
        ph.fire(C.Event.fault)
        for _ in range(8):
            ctx.clock.advance(10.1)
            ph_before = ph.phase
            sup.tick()
            self.assertIs(ph_before, C.Phase.RECOVER)
            if codes:
                break
        self.assertEqual(codes, [C.EXIT_RESTART])
        self.assertIn(2, comps["capture"].restarts)

    def test_boot_overdue_proceeds_degraded(self):
        ctx = T.make_ctx()
        ph = C.PhaseMachine(ctx.clock, ctx.cfg, ctx.bus)
        jobs = C.JobTracker(ctx.clock, ctx.cfg, ctx.bus)
        seen = []
        sup = Supervisor(ctx, ph, jobs, ctx.beats, {}, status_fn=lambda t, ok: seen.append(t))
        ctx.clock.advance(120.5)
        sup.tick()
        self.assertIs(ph.phase, C.Phase.IDLE)
        self.assertIn("asr: degraded", seen)

    def test_suspend_expiry_resumes(self):
        cfg = C.Config()
        cfg.timeouts.suspend_s = 30.0
        ctx, ph, jobs, comps, sup = build(cfg)
        ph.fire(C.Event.suspend)
        ctx.clock.advance(30.5)
        sup.tick()
        self.assertIs(ph.phase, C.Phase.IDLE)

    def test_every_stuck_phase_recovers_within_deadline_plus_one_tick(self):
        for ev, limit in ((C.Event.speech_start, 15.0), (C.Event.followup_open, 8.0),
                          (C.Event.ptt_start, 60.0)):
            ctx, ph, jobs, comps, sup = build()
            ph.fire(ev)
            t = 0.0
            while ph.phase is not C.Phase.IDLE and t < limit + 5:
                ctx.clock.advance(1.0)
                t += 1.0
                sup.tick()
            self.assertIs(ph.phase, C.Phase.IDLE, ev)
            self.assertLessEqual(t, limit + 1.0, ev)

    def test_invariant_forces_idle_when_deadline_machinery_fails(self):
        ctx, ph, jobs, comps, sup = build()
        ph.check_deadlines = lambda: []        # simulate a broken deadline check
        ph.fire(C.Event.speech_start)
        ctx.clock.advance(16.9)
        sup.tick()
        self.assertIs(ph.phase, C.Phase.SPEECH)
        ctx.clock.advance(0.2)
        acts = sup.tick()
        self.assertIs(ph.phase, C.Phase.IDLE)
        self.assertTrue(any(a.why.startswith("invariant") for a in acts))
        self.assertIn(("forced_idle",), ctx.log.codes())


class JobExpiry(unittest.TestCase):
    def _expire(self, state, advance):
        ctx, ph, jobs, comps, sup = build()
        u = utt(7)
        jobs.submit(u)
        if state is not C.JobState.QUEUED:
            jobs.advance(7, state)
        ctx.clock.advance(advance)
        acts = sup.tick()
        return ctx, comps, acts, jobs

    def test_queued_stale_drops_with_decision(self):
        ctx, comps, acts, jobs = self._expire(C.JobState.QUEUED, 6.5)
        self.assertEqual(ctx.log.codes(), [("stale",)])
        self.assertEqual(ctx.log.verdicts(), ["ignore"])
        self.assertEqual(jobs.get(7).state, C.JobState.EXPIRED)
        self.assertEqual(comps["asr_pool"].restarts, [])

    def test_decoding_restarts_asr_pool(self):
        ctx, comps, acts, jobs = self._expire(C.JobState.DECODING, 4.5)
        self.assertEqual(comps["asr_pool"].restarts, [1])
        self.assertEqual(ctx.log.codes(), [("decode_timeout",)])

    def test_deciding_synthesizes_low_conf_ignore(self):
        ctx, comps, acts, jobs = self._expire(C.JobState.DECIDING, 1.6)
        self.assertEqual(ctx.log.codes(), [("low_conf",)])
        self.assertEqual(ctx.log.verdicts(), ["ignore"])

    def test_dispatch_dropped(self):
        ctx, comps, acts, jobs = self._expire(C.JobState.DISPATCH, 2.1)
        self.assertEqual(ctx.log.codes(), [("stale",)])
        self.assertEqual(jobs.active(), [])

    def test_decision_has_latency_and_id(self):
        ctx, comps, acts, jobs = self._expire(C.JobState.QUEUED, 6.5)
        d = ctx.log.find(7)
        d = d[0] if isinstance(d, list) else d
        self.assertEqual(d.utt_id, 7)
        self.assertGreaterEqual(d.latency_ms, 6000)

    def test_nothing_vanishes_burst(self):
        ctx, ph, jobs, comps, sup = build()
        for i in range(1, 4):
            jobs.submit(utt(i))
        ctx.clock.advance(7)
        sup.tick()
        self.assertEqual(sorted(d.utt_id for d in ctx.log.recent(10)), [1, 2, 3])


class StaleLadder(unittest.TestCase):
    def test_capture_stale_restart0_then_1(self):
        ctx, ph, jobs, comps, sup = build()
        for n in ("capture", "vad", "endpoint"):
            ctx.beats.register(n, 5.0)
        ctx.clock.advance(1.5)
        for n in ("vad", "endpoint"):
            ctx.beats.beat(n)
        sup.tick()
        self.assertEqual(comps["capture"].restarts, [0])
        self.assertEqual(comps["vad"].resets, 0)     # downstream not blamed
        ctx.clock.advance(1.5)
        for n in ("vad", "endpoint"):
            ctx.beats.beat(n)
        sup.tick()
        self.assertEqual(comps["capture"].restarts, [0, 1])

    def test_fresh_beats_no_action(self):
        ctx, ph, jobs, comps, sup = build()
        ctx.beats.register("capture", 5.0)
        for _ in range(5):
            ctx.clock.advance(0.9)
            ctx.beats.beat("capture")
            self.assertEqual(sup.tick(), [])

    def test_frame_pipeline_stale_resets_flushes_and_forces_idle(self):
        ctx, ph, jobs, comps, sup = build()
        ctx.beats.register("capture", 5.0)
        ctx.beats.register("vad", 10.0)
        ph.fire(C.Event.speech_start)
        ctx.clock.advance(2.5)
        ctx.beats.beat("capture")
        sup.tick()
        self.assertIs(ph.phase, C.Phase.IDLE)
        self.assertEqual(comps["vad"].resets, 1)
        self.assertEqual(comps["endpoint"].resets, 1)
        self.assertIn("forced_idle", comps["endpoint"].flushed)
        self.assertIn(("forced_idle",), ctx.log.codes())

    def test_decision_thread_stale_restarts(self):
        ctx, ph, jobs, comps, sup = build()
        ctx.beats.register("decision", 10.0)
        ctx.clock.advance(2.5)
        sup.tick()
        self.assertEqual(comps["decision"].restarts, [0])

    def test_level2_restarts_capture_and_asr(self):
        ctx, ph, jobs, comps, sup = build()
        ctx.beats.register("decision", 1.0)
        for _ in range(3):
            ctx.clock.advance(3.0)
            sup.tick()
        self.assertEqual(comps["decision"].restarts[:2], [0, 1])
        self.assertIn(2, comps["capture"].restarts)
        self.assertIn(2, comps["asr_pool"].restarts)

    def test_level3_exit_75_after_five_failures_in_a_minute(self):
        codes = []
        ctx, ph, jobs, comps, sup = build(exit_fn=codes.append)
        ctx.beats.register("capture", 0.5)
        for _ in range(5):
            ctx.clock.advance(5.0)
            sup.tick()
        self.assertEqual(codes, [75])
        self.assertEqual(sup.exit_requested, 75)
        # idempotent: no second exit request
        ctx.clock.advance(5.0)
        sup.tick()
        self.assertEqual(codes, [75])

    def test_ladder_resets_after_60s_healthy(self):
        codes = []
        ctx, ph, jobs, comps, sup = build(exit_fn=codes.append)
        ctx.beats.register("capture", 0.5)
        for _ in range(3):
            ctx.clock.advance(3.0)
            sup.tick()
        self.assertEqual(comps["capture"].restarts[:2], [0, 1])
        ctx.clock.advance(61.0)
        ctx.beats.beat("capture")
        sup.tick()
        ctx.clock.advance(3.0)
        sup.tick()                                  # fresh failure -> level 0 again
        self.assertEqual(comps["capture"].restarts[-1], 0)
        self.assertEqual(codes, [])

    def test_backoff_suppresses_rapid_repeat(self):
        ctx, ph, jobs, comps, sup = build()
        ctx.beats.register("capture", 5.0)
        ctx.clock.advance(1.5)
        sup.tick()
        n = len(comps["capture"].restarts)
        ctx.beats._d["capture"]["last"] -= 10          # stale again immediately
        sup.tick()                                     # same instant: inside 0.25 s backoff
        self.assertEqual(len(comps["capture"].restarts), n)

    def test_asr_ping_failure_restarts_pool(self):
        ctx, ph, jobs, comps, sup = build()
        comps["asr_pool"].ping_ok = False
        ctx.clock.advance(5.5)
        sup.tick()
        self.assertEqual(comps["asr_pool"].pings, 1)
        self.assertEqual(comps["asr_pool"].restarts, [1])

    def test_status_ok_after_recovery(self):
        seen = []
        ctx, ph, jobs, comps, sup = build(status_fn=lambda t, ok: seen.append((t, ok)))
        ctx.beats.register("capture", 5.0)
        ctx.clock.advance(1.5)
        sup.tick()
        self.assertIn(("capture: recovering", False), seen)
        ctx.clock.advance(4.0)
        ctx.beats.beat("capture")
        sup.tick()
        self.assertIn(("capture: ok", True), seen)

    def test_paused_heartbeat_never_acted_on(self):
        ctx, ph, jobs, comps, sup = build()
        ctx.beats.register("capture", 5.0)
        ctx.beats.pause("capture")
        ctx.clock.advance(30)
        self.assertEqual(sup.tick(), [])


class Resilience(unittest.TestCase):
    def test_component_exception_does_not_break_tick(self):
        comps = {"capture": Comp("capture", fail=True), "asr_pool": Comp("asr_pool")}
        ctx, ph, jobs, comps, sup = build(comps=comps)
        ctx.beats.register("capture", 0.5)
        ctx.clock.advance(2)
        sup.tick()
        ctx.clock.advance(2)
        sup.tick()
        self.assertEqual(sup.ticks, 2)

    def test_hung_component_does_not_block_tick(self):
        comps = {"capture": Comp("capture", hang=True), "asr_pool": Comp("asr_pool")}
        ctx, ph, jobs, comps, sup = build(comps=comps, call_timeout_s=0.1)
        ctx.beats.register("capture", 0.5)
        ctx.clock.advance(2)
        t0 = time.monotonic()
        sup.tick()
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertGreaterEqual(sup.call_timeouts, 1)
        comps["capture"].hang_ev.set()

    def test_section_error_isolated(self):
        ctx, ph, jobs, comps, sup = build()
        def bad():
            raise RuntimeError("x")
        ph.check_deadlines = bad
        ph.fire(C.Event.speech_start)
        jobs.submit(utt(1))
        ctx.clock.advance(7)
        sup.tick()
        self.assertEqual(sup.errors.get("phase"), 1)
        self.assertEqual(ctx.log.codes(), [("stale",)])      # jobs section still ran

    def test_thread_survives_tick_exception(self):
        ctx, ph, jobs, comps, sup = build(interval_s=0.01)
        n = {"c": 0}
        def boom():
            n["c"] += 1
            raise SystemExit("hostile") if n["c"] == 2 else RuntimeError("x")
        sup.tick = boom
        sup.start()
        try:
            deadline = time.time() + 2
            while n["c"] < 5 and time.time() < deadline:
                time.sleep(0.01)
            self.assertGreaterEqual(n["c"], 5)
            self.assertTrue(sup.alive())
        finally:
            sup.stop()

    def test_ensure_thread_revives(self):
        ctx, ph, jobs, comps, sup = build(interval_s=0.01)
        self.assertTrue(sup.ensure_thread())
        self.assertFalse(sup.ensure_thread())
        sup.stop()
        time.sleep(0.05)
        self.assertFalse(sup.alive())
        self.assertTrue(sup.ensure_thread())
        sup.stop()

    def test_exit_fn_exception_is_contained(self):
        def bad(code):
            raise RuntimeError("no exit")
        ctx, ph, jobs, comps, sup = build(exit_fn=bad)
        ctx.beats.register("capture", 0.5)
        for _ in range(6):
            ctx.clock.advance(5)
            sup.tick()
        self.assertEqual(sup.exit_requested, 75)


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "systemd notify socket: Linux only, Python has no AF_UNIX on Windows")
class Notify(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "notify.sock")
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.srv.bind(self.path)
        self.srv.settimeout(1.0)

    def tearDown(self):
        self.srv.close()

    def msgs(self):
        out = []
        self.srv.settimeout(0.05)
        try:
            while True:
                out.append(self.srv.recv(512).decode())
        except (socket.timeout, BlockingIOError):
            pass
        return out

    def test_ready_and_watchdog_interval(self):
        env = {"NOTIFY_SOCKET": self.path, "WATCHDOG_USEC": "10000000"}   # 10 s -> every 5 s
        ctx, ph, jobs, comps, sup = build(env=env, interval_s=3600)
        sup.start()
        sup.stop()
        got = self.msgs()
        self.assertIn("READY=1", got)
        sup.tick()
        self.assertEqual(self.msgs().count("WATCHDOG=1"), 1)
        ctx.clock.advance(2)
        sup.tick()
        self.assertEqual(self.msgs().count("WATCHDOG=1"), 0)
        ctx.clock.advance(3.1)
        sup.tick()
        self.assertEqual(self.msgs().count("WATCHDOG=1"), 1)

    def test_trigger_on_level3(self):
        env = {"NOTIFY_SOCKET": self.path, "WATCHDOG_USEC": "10000000"}
        ctx, ph, jobs, comps, sup = build(env=env)
        ctx.beats.register("capture", 0.5)
        for _ in range(5):
            ctx.clock.advance(5)
            sup.tick()
        got = self.msgs()
        self.assertIn("WATCHDOG=trigger", got)
        before = len(got)
        ctx.clock.advance(20)
        sup.tick()
        self.assertNotIn("WATCHDOG=1", self.msgs()[before:])      # no more keepalives

    def test_no_socket_no_error(self):
        ctx, ph, jobs, comps, sup = build(env={})
        sup.tick()
        self.assertEqual(sup.sd_errors, 0)

    def test_dead_socket_counted_not_raised(self):
        ctx, ph, jobs, comps, sup = build(env={"NOTIFY_SOCKET": self.path + ".gone",
                                               "WATCHDOG_USEC": "2000000"})
        sup.tick()
        self.assertGreaterEqual(sup.sd_errors, 1)

    def test_windows_heartbeat_file(self):
        hb = os.path.join(self.dir, "nimbus", "listening.hb")
        ctx, ph, jobs, comps, sup = build(platform="win", hb_file=hb, wall=lambda: 1234.5)
        sup.tick()
        rec = read_heartbeat_file(hb)
        self.assertEqual(rec["ts"], 1234.5)
        self.assertEqual(rec["phase"], "idle")
        self.assertIsNone(read_heartbeat_file(hb + ".none"))

    def test_hb_file_none_on_linux(self):
        ctx, ph, jobs, comps, sup = build(platform="linux")
        self.assertIsNone(sup.hb_file)


class Canary(unittest.TestCase):
    def run_canary(self, fn, **kw):
        calls = []

        def wrapped(pcm):
            calls.append(len(pcm))
            return fn(pcm)
        ctx, ph, jobs, comps, sup = build(canary_fn=wrapped, canary_clip=T.silence(0.5), **kw)
        return ctx, ph, jobs, comps, sup, calls

    def finish(self, sup):
        t = time.time() + 2
        while sup._canary is not None and "result" not in sup._canary and time.time() < t:
            time.sleep(0.005)

    def test_not_due_before_10_minutes(self):
        ctx, ph, jobs, comps, sup, calls = self.run_canary(lambda p: True)
        ctx.clock.advance(599)
        sup.tick()
        self.assertEqual(calls, [])

    def test_runs_after_10_quiet_minutes_and_passes(self):
        ctx, ph, jobs, comps, sup, calls = self.run_canary(lambda p: True)
        ctx.clock.advance(601)
        sup.tick()
        self.finish(sup)
        sup.tick()
        self.assertEqual(len(calls), 1)
        self.assertEqual(sup.canary_failures, 0)
        self.assertEqual(comps["asr_pool"].restarts, [])

    def test_waits_for_30s_of_quiet(self):
        ctx, ph, jobs, comps, sup, calls = self.run_canary(lambda p: True)
        ctx.clock.advance(601)
        ph.fire(C.Event.speech_start)
        sup.tick()                                  # speech seen now
        ph.fire(C.Event.speech_end)
        ctx.clock.advance(10)
        sup.tick()
        self.assertEqual(calls, [])
        ctx.clock.advance(25)
        sup.tick()
        self.finish(sup)
        self.assertEqual(len(calls), 1)

    def test_skipped_when_not_idle_or_jobs_active(self):
        ctx, ph, jobs, comps, sup, calls = self.run_canary(lambda p: True)
        ctx.clock.advance(601)
        jobs.submit(utt(1))
        sup.tick()
        self.assertEqual(calls, [])

    def test_failure_restarts_asr_and_publishes_fault(self):
        faults = []
        ctx, ph, jobs, comps, sup, calls = self.run_canary(lambda p: False)
        ctx.bus.subscribe("fault", faults.append)
        ctx.clock.advance(601)
        sup.tick()
        self.finish(sup)
        sup.tick()
        ctx.bus.drain()
        self.assertEqual(sup.canary_failures, 1)
        self.assertEqual(comps["asr_pool"].restarts, [1])
        self.assertTrue(any(f.get("component") == "canary" for f in faults))

    def test_exception_counts_as_failure(self):
        def boom(p):
            raise RuntimeError("asr dead")
        ctx, ph, jobs, comps, sup, calls = self.run_canary(boom)
        ctx.clock.advance(601)
        sup.tick()
        self.finish(sup)
        sup.tick()
        self.assertEqual(sup.canary_failures, 1)
        self.assertEqual(comps["asr_pool"].restarts, [1])

    def test_hung_canary_times_out(self):
        ev = threading.Event()
        ctx, ph, jobs, comps, sup, calls = self.run_canary(lambda p: ev.wait(5))
        ctx.clock.advance(601)
        sup.tick()
        ctx.clock.advance(5)
        sup.tick()
        self.assertEqual(sup.canary_failures, 0)
        ctx.clock.advance(6)
        sup.tick()
        self.assertEqual(sup.canary_failures, 1)
        self.assertEqual(comps["asr_pool"].restarts, [1])
        ev.set()

    def test_decision_result_judged_by_verdict(self):
        good = C.make_decision(0, C.Verdict.ACT)
        bad = C.make_decision(0, C.Verdict.IGNORE)
        self.assertTrue(Supervisor._canary_ok(good))
        self.assertFalse(Supervisor._canary_ok(bad))

    def test_pipeline_component_run_canary_dry_run(self):
        seen = {}

        class Pipe:
            def run_canary(self, pcm, dry_run=False):
                seen["dry"] = dry_run
                return True
        comps = {"asr_pool": Comp("asr_pool"), "pipeline": Pipe()}
        ctx, ph, jobs, comps, sup = build(comps=comps, canary_clip=T.silence(0.2))
        ctx.clock.advance(601)
        sup.tick()
        self.finish(sup)
        time.sleep(0.02)
        self.assertTrue(seen.get("dry"))

    def test_canary_clip_generated_and_cached(self):
        d = Path(tempfile.mkdtemp()) / "data" / "canary.wav"
        pcm = canary_pcm(d, secs=0.5)
        self.assertGreater(len(pcm), C.SR // 2)
        self.assertTrue(d.exists())
        self.assertEqual(canary_pcm(d), pcm)                      # read back from cache
        self.assertGreater(T.rms(pcm), 0.01)


if __name__ == "__main__":
    unittest.main()
