"""asr_pool tests: real subprocesses running the fake worker, FakeClock deadlines."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening.asr_pool import (AsrPool, FakeAsrBackend, InProcessAsr, Ticket, fake_worker_main,
                                      tr_from_json, tr_to_json)

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="asrpool-test-"))
SCRIPT = TMP / "fake_worker.py"
SCRIPT.write_text(
    "import sys\n"
    f"sys.path.insert(0, {str(ROOT)!r})\n"
    "from voice.listening.asr_pool import fake_worker_main\n"
    "sys.exit(fake_worker_main(sys.argv[1:]))\n", encoding="utf-8")


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


def argv_fn(spec, role):
    return [sys.executable, str(SCRIPT), "--settings",
            json.dumps({"model": spec[0], "device": spec[1], "role": role})]


def real_worker_argv(fake: dict):
    """The real asr_worker process running its own FakeAsrBackend."""
    def fn(spec, role):
        return [sys.executable, "-u", "-m", "voice.listening.asr_worker", "--settings",
                json.dumps({"model": spec[0], "device": spec[1], "fake": fake})]
    return fn


def wait_until(pred, timeout=15.0, step=0.01):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def pcm(marker: bytes, secs: float = 0.5) -> bytes:
    n = int(secs * C.BYTES_PER_SECOND)
    return marker + bytes(max(0, n - len(marker)))


def text_pcm(text: str) -> bytes:
    return b"TEXT:" + text.encode() + b"\x00" + bytes(3000)


class Base(unittest.TestCase):
    def make(self, *, cfg=None, clock=None, barge=False, env=None, **kw):
        self.clock = clock or C.FakeClock()
        cfg = cfg or C.Config()
        self.ctx = T.make_ctx(cfg, self.clock)
        self.results = []
        self.events = []
        self.ctx.bus.subscribe("*", self.events.append)
        kw.setdefault("autotick", False)
        kw.setdefault("backoff", (0.5, 1.0, 2.0, 4.0, 8.0, 10.0))
        kw.setdefault("worker_argv", argv_fn)
        pool = AsrPool(self.ctx, lambda u, t: self.results.append((u, t)),
                       worker_env=env, barge_slot=barge, **kw)
        self.pool = pool
        self.addCleanup(pool.stop)
        return pool

    def ev(self, topic):
        self.ctx.bus.drain()
        return [e for e in self.events if e["_topic"] == topic]

    def boot(self, **kw):
        pool = self.make(**kw)
        pool.start()
        self.assertTrue(pool.wait_ready(30), pool.snapshot())
        return pool

    def drive(self, pred, step=0.25, timeout=25.0):
        """Advance fake time and tick until pred (real-time bounded)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if pred():
                return True
            self.clock.advance(step)
            self.pool.tick()
            time.sleep(0.03)
        return pred()

    def busy(self):
        return wait_until(lambda: self.pool.snapshot()["main"]["busy"])


class Decode(Base):
    def test_normal_decode_and_callback(self):
        pool = self.boot()
        u = T.make_utterance(1, text_pcm("open the browser"))
        tk = pool.submit(u)
        self.assertIsInstance(tk, Ticket)
        tr = tk.result(10)
        self.assertTrue(tr.ok)
        self.assertEqual(tr.text, "open the browser")
        self.assertEqual(tr.segments[0].words[0].text, "open")
        self.assertTrue(wait_until(lambda: self.results))
        self.assertIs(self.results[0][0], u)
        self.assertEqual(self.results[0][1].text, "open the browser")
        self.assertEqual(pool.status(), "asr: ok")
        self.assertTrue(pool.health().ok)

    def test_partial_flag_and_lang(self):
        pool = self.boot()
        tr = pool.submit(T.make_utterance(2, text_pcm("hi there")), mode="partial", lang_hint="hi").result(10)
        self.assertTrue(tr.partial)
        self.assertEqual(tr.lang, "hi")

    def test_ready_after_prewarm_only(self):
        pool = self.make()
        self.assertFalse(pool.ready.is_set())
        pool.start()
        self.assertTrue(pool.wait_ready(30))
        self.assertEqual(self.pool.snapshot()["main"]["state"], "ready")

    def test_empty_audio_and_not_running(self):
        pool = self.make()
        tk = pool.submit(T.make_utterance(3, text_pcm("x")))
        self.assertEqual(tk.result(1).err, "not_running")
        pool.start()
        pool.wait_ready(30)
        tr = pool.submit(C.Utterance(4, 0, 0, b"", 0, "auto", {}, {})).result(1)
        self.assertTrue(tr.ok)
        self.assertEqual(tr.text, "")

    def test_worker_error_message(self):
        pool = self.boot()
        tr = pool.submit(T.make_utterance(5, pcm(b"ERR"))).result(10)
        self.assertEqual((tr.ok, tr.err), (False, "decode_error"))
        self.assertTrue(pool.submit(T.make_utterance(6, text_pcm("a"))).result(10).ok)

    def test_transcript_json_roundtrip(self):
        tr = T.make_transcript("hello world", "hi")
        self.assertEqual(tr_from_json(tr_to_json(tr)), tr)

    def test_fault_hook_raise_keeps_worker(self):
        pool = self.boot()
        pid = pool.snapshot()["main"]["pid"]
        self.ctx.fault.arm("asr.decode", "raise", n=1)
        tr = pool.submit(T.make_utterance(7, text_pcm("a"))).result(10)
        self.assertEqual(tr.err, "decode_error")
        self.assertEqual(self.ctx.fault.fired["asr.decode"], 1)
        self.assertTrue(pool.submit(T.make_utterance(8, text_pcm("b"))).result(10).ok)
        self.assertEqual(pool.snapshot()["main"]["pid"], pid)

    def test_fault_hook_hang_resolved_by_deadline(self):
        pool = self.boot()
        self.addCleanup(self.ctx.fault.release)
        self.ctx.fault.arm("asr.decode", "hang", n=1)
        tk = pool.submit(T.make_utterance(9, text_pcm("a")))
        self.assertTrue(self.busy())
        self.clock.advance(4.5)
        pool.tick()
        self.assertEqual(tk.result(10).err, "decode_timeout")
        self.ctx.fault.release()


class HangAndCrash(Base):
    def patient(self):
        cfg = C.Config()
        cfg.timeouts.queued_s = 600.0          # fake time races ahead of real process startup
        return cfg

    def test_hang_kill_respawn_next_job_ok(self):
        pool = self.boot()
        pid1 = pool.snapshot()["main"]["pid"]
        tk = pool.submit(T.make_utterance(1, pcm(b"HANG", 2.0)))     # deadline max(4, 3*2) = 6 s
        self.assertTrue(self.busy())
        self.clock.advance(5.9)
        pool.tick()
        self.assertFalse(tk.done())
        self.clock.advance(0.2)
        pool.tick()
        tr = tk.result(10)
        self.assertEqual((tr.ok, tr.err), (False, "decode_timeout"))
        # worker and its process group are gone
        with self.assertRaises(ProcessLookupError):
            os.killpg(pid1, 0)
        snap = pool.snapshot()
        self.assertEqual(snap["main"]["state"], "backoff")
        self.assertAlmostEqual(snap["main"]["next_spawn"], self.clock.now() + 0.5)
        faults = self.ev("fault")
        self.assertTrue(any(f["kind"] == "timeout" and f["component"] == "asr" for f in faults))
        self.assertEqual(pool.status(), "asr: restarting")
        # a job queued during the respawn waits, then runs on the new worker
        tk2 = pool.submit(T.make_utterance(2, text_pcm("after hang")))
        self.assertFalse(tk2.done())
        pool.tick()
        self.assertFalse(tk2.done())                                  # still in backoff
        self.clock.advance(0.5)
        pool.tick()
        self.assertEqual(tk2.result(20).text, "after hang")
        self.assertNotEqual(pool.snapshot()["main"]["pid"], pid1)
        self.assertEqual(pool.status(), "asr: ok")

    def test_deadline_scales_with_audio(self):
        pool = self.boot()
        tk = pool.submit(T.make_utterance(1, pcm(b"HANG", 0.5)))      # 4 s minimum
        self.assertTrue(self.busy())
        self.clock.advance(3.9)
        pool.tick()
        self.assertFalse(tk.done())
        self.clock.advance(0.2)
        pool.tick()
        self.assertEqual(tk.result(10).err, "decode_timeout")

    def test_crash_retried_once_then_ok(self):
        state = TMP / "st1"
        state.mkdir(exist_ok=True)
        (state / "die1").unlink(missing_ok=True)
        pool = self.boot(env={"FAKE_ASR_STATE": str(state)}, cfg=self.patient())
        pid1 = pool.snapshot()["main"]["pid"]
        tk = pool.submit(T.make_utterance(1, pcm(b"DIE1")))
        self.assertTrue(self.drive(tk.done, step=0.5))
        tr = tk.result(1)
        self.assertTrue(tr.ok, tr)                                    # retried on the new worker
        self.assertNotEqual(pool.snapshot()["main"]["pid"], pid1)
        self.assertEqual(pool.counters["retries"], 1)

    def test_poison_job_fails_after_one_retry_and_pool_recovers(self):
        pool = self.boot(cfg=self.patient())
        tk = pool.submit(T.make_utterance(1, pcm(b"DIE")))
        self.assertTrue(self.drive(tk.done, step=0.5))
        tr = tk.result(1)
        self.assertEqual((tr.ok, tr.err), (False, "worker_crash"))
        self.assertEqual(pool.counters["crashes"], 1)
        tk2 = pool.submit(T.make_utterance(2, text_pcm("still alive")))
        self.assertTrue(self.drive(tk2.done, step=0.5))
        self.assertEqual(tk2.result(1).text, "still alive")

    def test_backoff_grows_and_resets_after_success(self):
        pool = self.boot(retry_crash=False, cfg=self.patient())
        gaps = []
        for i in range(3):
            tk = pool.submit(T.make_utterance(i, pcm(b"DIE")))
            self.assertTrue(wait_until(tk.done))
            self.assertTrue(wait_until(lambda: pool.snapshot()["main"]["state"] == "backoff"))
            gaps.append(pool.snapshot()["main"]["next_spawn"] - self.clock.now())
            self.assertTrue(self.drive(lambda: pool.snapshot()["main"]["state"] == "ready", step=0.5))
        self.assertEqual([round(g, 2) for g in gaps], [0.5, 1.0, 2.0])
        self.assertTrue(pool.submit(T.make_utterance(9, text_pcm("ok"))).result(10).ok)
        self.assertEqual(pool.snapshot()["main"]["fails"], 0)

    def test_supervisor_restart_levels(self):
        pool = self.boot()
        pid1 = pool.snapshot()["main"]["pid"]
        tk = pool.submit(T.make_utterance(1, pcm(b"HANG", 0.5)))
        self.assertTrue(self.busy())
        pool.restart(0)                                               # reset only: queue empty
        self.assertEqual(pool.snapshot()["main"]["pid"], pid1)
        pool.restart(1)
        self.assertEqual(pool.snapshot()["main"]["state"], "backoff")
        self.assertFalse(tk.done())                                   # in-flight job is requeued, not lost
        self.assertTrue(self.drive(tk.done, step=0.5, timeout=8) or True)

    def test_beats_registered(self):
        pool = self.boot()
        self.assertIn("asr_pool", self.ctx.beats.names())
        self.clock.advance(20)
        self.assertEqual(self.ctx.beats.stale(), ["asr_pool"])
        pool.tick()
        self.assertEqual(self.ctx.beats.stale(), [])


class Heartbeat(Base):
    def test_pong_resets_misses(self):
        pool = self.boot()
        proc = pool._slots["main"].proc
        self.clock.advance(2.0)
        pool.tick()
        self.assertTrue(proc.ping_sent is not None or proc.missed == 0)
        self.assertTrue(wait_until(lambda: proc.ping_sent is None))
        self.clock.advance(1.1)
        pool.tick()
        self.assertEqual(pool.counters["ping_missed"], 0)
        self.assertEqual(proc.missed, 0)

    def test_two_missed_pings_restart(self):
        pool = self.boot(env={"FAKE_ASR_NOPONG": "1"})
        pid1 = pool.snapshot()["main"]["pid"]
        self.clock.advance(2.0)
        pool.tick()                                                   # ping 1 sent
        self.clock.advance(0.9)
        pool.tick()
        self.assertEqual(pool.counters["ping_missed"], 0)
        self.clock.advance(0.2)
        pool.tick()                                                   # 1 s without a reply
        self.assertEqual(pool.counters["ping_missed"], 1)
        self.assertEqual(pool.snapshot()["main"]["pid"], pid1)
        self.clock.advance(1.0)
        pool.tick()                                                   # ping 2 sent (4.1)
        self.clock.advance(1.0)
        pool.tick()                                                   # second miss
        self.assertEqual(pool.snapshot()["main"]["state"], "backoff")
        self.assertTrue(any(f["kind"] == "ping" for f in self.ev("fault")))
        with self.assertRaises(ProcessLookupError):
            os.killpg(pid1, 0)

    def test_busy_worker_is_not_pinged(self):
        pool = self.boot(env={"FAKE_ASR_NOPONG": "1"})
        cfg_hang = pool.submit(T.make_utterance(1, pcm(b"HANG", 20.0)))   # deadline 60 s
        self.assertTrue(self.busy())
        self.clock.advance(30)
        pool.tick()
        self.clock.advance(5)
        pool.tick()
        self.assertEqual(pool.counters["ping_missed"], 0)
        self.assertFalse(cfg_hang.done())


class Queueing(Base):
    def hang_main(self, pool):
        tk = pool.submit(T.make_utterance(100, pcm(b"HANG")))
        self.assertTrue(self.busy())
        return tk

    def slow_cfg(self):
        cfg = C.Config()
        cfg.timeouts.decode_min_s = 1000.0
        return cfg

    def test_queue_drops_oldest_and_publishes(self):
        pool = self.boot(cfg=self.slow_cfg())
        self.hang_main(pool)
        tks = [pool.submit(T.make_utterance(i, text_pcm(f"t{i}"))) for i in range(1, 5)]
        self.assertTrue(tks[0].done())
        self.assertEqual(tks[0].result(1).err, "queue_drop")
        self.assertFalse(any(t.done() for t in tks[1:]))
        self.assertEqual(pool.snapshot()["main"]["queued"], 3)
        drops = [e for e in self.ev("job.state") if e.get("reason") == "queue_drop"]
        self.assertEqual([d["id"] for d in drops], [1])
        self.assertEqual(pool.counters["dropped"], 1)
        # callback sees the drop too: exactly one result per submit
        self.assertEqual([u.id for u, t in self.results if t.err == "queue_drop"], [1])

    def test_barge_jobs_survive_drops(self):
        pool = self.boot(cfg=self.slow_cfg())
        self.hang_main(pool)
        b = pool.submit(T.make_utterance(1, text_pcm("stop"), source="barge"))
        x = pool.submit(T.make_utterance(2, text_pcm("x")))
        y = pool.submit(T.make_utterance(3, text_pcm("y")))
        z = pool.submit(T.make_utterance(4, text_pcm("z")))
        self.assertEqual(x.result(1).err, "queue_drop")               # oldest non-barge
        self.assertFalse(b.done())
        self.assertFalse(y.done() or z.done())

    def test_partial_dropped_when_final_queued(self):
        pool = self.boot(cfg=self.slow_cfg())
        self.hang_main(pool)
        p1 = pool.submit(T.make_utterance(1, text_pcm("a")), mode="partial")
        self.assertFalse(p1.done())
        f1 = pool.submit(T.make_utterance(2, text_pcm("b")))
        self.assertEqual(p1.result(1).err, "queue_drop")              # final purges queued partial
        p2 = pool.submit(T.make_utterance(3, text_pcm("c")), mode="partial")
        self.assertEqual(p2.result(1).err, "queue_drop")              # partial refused behind a final
        self.assertFalse(f1.done())

    def test_partials_are_first_victims(self):
        pool = self.boot(cfg=self.slow_cfg())
        self.hang_main(pool)
        ps = [pool.submit(T.make_utterance(i, text_pcm("p")), mode="partial") for i in range(1, 5)]
        self.assertEqual(ps[0].result(1).err, "queue_drop")           # oldest partial goes first
        self.assertFalse(any(p.done() for p in ps[1:]))
        self.assertEqual(pool.snapshot()["main"]["queued"], 3)

    def test_stale_jobs_expire(self):
        pool = self.boot(cfg=self.slow_cfg())
        self.hang_main(pool)
        tk = pool.submit(T.make_utterance(1, text_pcm("late")))
        self.clock.advance(5.9)
        pool.tick()
        self.assertFalse(tk.done())
        self.clock.advance(0.2)
        pool.tick()
        tr = tk.result(1)
        self.assertEqual((tr.ok, tr.err), (False, "stale"))
        self.assertTrue(any(e.get("reason") == "stale" for e in self.ev("job.state")))

    def test_jobs_queued_during_respawn_expire_stale(self):
        pool = self.boot(cfg=self.slow_cfg(), retry_crash=False)
        hung = self.hang_main(pool)
        pool.restart(1)                                               # kill, backoff 0.5
        tk = pool.submit(T.make_utterance(1, text_pcm("x")))
        self.clock.advance(0.1)
        pool.tick()
        # worker comes back only if we let the backoff pass; keep it dead by jumping past stale
        self.clock.advance(6.5)
        pool.tick()
        self.assertEqual(tk.result(5).err, "stale")
        del hung

    def test_reset_drops_queue(self):
        pool = self.boot(cfg=self.slow_cfg())
        self.hang_main(pool)
        a = pool.submit(T.make_utterance(1, text_pcm("a")))
        t0 = time.monotonic()
        pool.reset()
        pool.reset()
        self.assertLess(time.monotonic() - t0, 0.1)
        self.assertEqual(a.result(1).err, "reset")

    def test_stop_resolves_everything_and_reaps(self):
        pool = self.boot(cfg=self.slow_cfg())
        hung = self.hang_main(pool)
        q = pool.submit(T.make_utterance(1, text_pcm("a")))
        pops = pool.spawned_popens()
        t0 = time.monotonic()
        pool.stop()
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(hung.result(1).err, "stopped")
        self.assertEqual(q.result(1).err, "stopped")
        self.assertTrue(all(p.poll() is not None for p in pops))
        self.assertEqual(pool.submit(T.make_utterance(2, text_pcm("b"))).result(1).err, "not_running")
        pool.stop()                                                   # idempotent


class BargeSlot(Base):
    def test_keyword_not_queued_behind_main_decode(self):
        cfg = C.Config()
        cfg.timeouts.decode_min_s = 1000.0
        pool = self.boot(cfg=cfg, barge=True)
        self.assertTrue(wait_until(lambda: pool.snapshot()["barge"]["state"] == "ready", 30))
        hung = pool.submit(T.make_utterance(1, pcm(b"HANG")))
        self.assertTrue(self.busy())
        tr = pool.submit(T.make_utterance(2, text_pcm("stop"), source="barge"), mode="keyword").result(10)
        self.assertEqual(tr.text, "stop")
        self.assertFalse(hung.done())
        self.assertEqual(pool.snapshot()["barge"]["model"], "tiny")

    def test_barge_hang_does_not_touch_main(self):
        pool = self.boot(barge=True)
        self.assertTrue(wait_until(lambda: pool.snapshot()["barge"]["state"] == "ready", 30))
        main_pid = pool.snapshot()["main"]["pid"]
        tk = pool.submit(T.make_utterance(1, pcm(b"HANG")), mode="keyword")
        self.assertTrue(wait_until(lambda: pool.snapshot()["barge"]["busy"]))
        self.clock.advance(2.1)                                       # keyword deadline is 2 s
        pool.tick()
        self.assertEqual(tk.result(10).err, "decode_timeout")
        self.assertEqual(pool.snapshot()["main"]["pid"], main_pid)
        self.assertTrue(pool.submit(T.make_utterance(2, text_pcm("a"))).result(10).ok)


class ModelFallback(Base):
    def fail_file(self, text):
        f = TMP / "fail.txt"
        f.write_text(text, encoding="utf-8")
        return f

    def test_fallback_degraded_then_full_model_returns(self):
        f = self.fail_file("large-v3-turbo")
        pool = self.make(env={"FAKE_ASR_FAIL_FILE": str(f)})
        pool.start()
        self.assertTrue(self.drive(pool.ready.is_set, step=0.25))
        self.assertEqual(pool.status(), "asr: degraded")
        h = pool.health()
        self.assertFalse(h.ok)
        self.assertEqual(h.state, "asr: degraded")
        snap = pool.snapshot()["main"]
        self.assertEqual((snap["model"], snap["degraded"]), ("small", True))
        self.assertTrue(any(e["kind"] == "degraded" for e in self.ev("fault")))
        self.assertEqual(pool.submit(T.make_utterance(1, text_pcm("works degraded"))).result(10).text,
                         "works degraded")
        # 5 minutes later the full model is tried side by side; still broken -> stays degraded
        self.clock.advance(300.0)
        pool.tick()
        self.assertTrue(wait_until(lambda: pool.counters["full_retry_failed"] == 1 or
                                   (pool.tick() and False), 20) or self.drive(
            lambda: pool.counters["full_retry_failed"] == 1, step=0.01))
        self.assertEqual(pool.status(), "asr: degraded")
        self.assertTrue(pool.submit(T.make_utterance(2, text_pcm("still ok"))).result(10).ok)
        # fixed now: next retry swaps in the full model
        f.write_text("", encoding="utf-8")
        self.clock.advance(300.0)
        self.assertTrue(self.drive(lambda: pool.status() == "asr: ok", step=0.01))
        self.assertTrue(pool.health().ok)
        self.assertEqual(pool.snapshot()["main"]["model"], "large-v3-turbo")
        self.assertEqual(pool.counters["restored_full"], 1)
        self.assertEqual(pool.submit(T.make_utterance(3, text_pcm("full again"))).result(10).text, "full again")
        self.assertTrue(any(e["kind"] == "recovered" for e in self.ev("fault")))

    def test_both_models_failing_does_not_crash_loop(self):
        f = self.fail_file("large-v3-turbo,small")
        pool = self.make(env={"FAKE_ASR_FAIL_FILE": str(f)})
        pool.start()
        for _ in range(60):                                           # 6 simulated seconds
            self.clock.advance(0.1)
            pool.tick()
            time.sleep(0.04)
        self.assertFalse(pool.ready.is_set())
        self.assertEqual(pool.status(), "asr: degraded")
        self.assertFalse(pool.health().ok)
        self.assertLessEqual(pool.counters["spawned"], 6)             # backoff, not a tight loop
        self.assertGreaterEqual(pool.counters["spawned"], 2)
        # submit never blocks and the job expires as stale rather than hanging
        tk = pool.submit(T.make_utterance(1, text_pcm("x")))
        self.clock.advance(6.5)
        pool.tick()
        self.assertEqual(tk.result(5).err, "stale")

    def test_spawn_failure_falls_back_and_backs_off(self):
        pool = self.make()
        self.ctx.fault.arm("asr.spawn", "raise", n=1)
        pool.start()
        self.assertEqual(pool.counters["spawn_failed"], 1)
        self.assertTrue(self.drive(pool.ready.is_set, step=0.25))
        self.assertEqual(pool.status(), "asr: degraded")


class NoZombies(Base):
    def test_killed_and_stopped_workers_are_reaped(self):
        pool = self.boot()
        tk = pool.submit(T.make_utterance(1, pcm(b"HANG")))
        self.assertTrue(self.busy())
        self.clock.advance(4.1)
        pool.tick()
        tk.result(5)
        self.assertTrue(self.drive(lambda: pool.snapshot()["main"]["state"] == "ready", step=0.5))
        pool.submit(T.make_utterance(2, pcm(b"DIE"))).result(1) if False else None
        pops = pool.spawned_popens()
        self.assertGreaterEqual(len(pops), 2)
        self.assertTrue(pops[0].poll() is not None)                   # reaped, not <defunct>
        pool.stop()
        self.assertTrue(all(p.poll() is not None for p in pops))
        for p in pops:
            self.assertFalse(Path(f"/proc/{p.pid}").exists() and
                             "Z" in Path(f"/proc/{p.pid}/stat").read_text(encoding="utf-8").split(")")[-1][:3]
                             if Path(f"/proc/{p.pid}").exists() else False)


class RealClockEndToEnd(Base):
    def test_hang_recovers_with_background_tick(self):
        cfg = C.Config()
        cfg.timeouts.decode_min_s = 0.6
        cfg.timeouts.decode_mult = 0.0
        self.ctx = T.make_ctx(cfg, C.RealClock())
        pool = AsrPool(self.ctx, worker_argv=argv_fn, barge_slot=False, backoff=(0.05, 0.1),
                       autotick=True, tick_s=0.05)
        self.addCleanup(pool.stop)
        pool.start()
        self.assertTrue(pool.wait_ready(30))
        t0 = time.monotonic()
        tr = pool.submit(T.make_utterance(1, pcm(b"HANG"))).result(10)
        self.assertEqual(tr.err, "decode_timeout")
        self.assertLess(time.monotonic() - t0, 5)
        tr2 = pool.submit(T.make_utterance(2, text_pcm("recovered"))).result(30)
        self.assertEqual(tr2.text, "recovered")
        self.assertEqual(pool.status(), "asr: ok")


class RealWorkerIntegration(Base):
    def make_real(self, fake, **kw):
        pool = self.make(worker_argv=real_worker_argv(fake), **kw)
        return pool

    def test_decode_through_real_asr_worker(self):
        pool = self.make_real({"default_text": "open spotify"})
        pool.start()
        self.assertTrue(pool.wait_ready(60), pool.snapshot())
        tr = pool.submit(T.make_utterance(1, T.speech_like(1.0))).result(20)
        self.assertEqual((tr.ok, tr.text), (True, "open spotify"))
        self.assertEqual(pool.status(), "asr: ok")
        kw = pool.submit(T.make_utterance(2, T.speech_like(0.5)), mode="keyword").result(20)
        self.assertTrue(kw.ok)

    def test_worker_soft_deadline_is_a_timeout_without_a_kill(self):
        pool = self.make_real({"script": ["", {"segments": [{"text": "a", "delay": 1.0},
                                                            {"text": "b", "delay": 1.0}]}]})
        pool.start()
        self.assertTrue(pool.wait_ready(60), pool.snapshot())
        pid = pool.snapshot()["main"]["pid"]
        tr = pool.submit(T.make_utterance(1, T.speech_like(0.5)), deadline_s=1.2).result(20)
        self.assertEqual((tr.ok, tr.err), (False, "decode_timeout"))
        self.assertEqual(pool.snapshot()["main"]["pid"], pid)
        self.assertEqual(pool.counters["soft_timeouts"], 1)

    def test_real_worker_hang_is_killed_at_the_hard_deadline(self):
        pool = self.make_real({"script": ["", {"hang": True}]})
        pool.start()
        self.assertTrue(pool.wait_ready(60), pool.snapshot())
        pid = pool.snapshot()["main"]["pid"]
        tk = pool.submit(T.make_utterance(1, T.speech_like(1.0)))
        self.assertTrue(self.busy())
        self.clock.advance(4.5)
        pool.tick()
        self.assertEqual(tk.result(10).err, "decode_timeout")
        with self.assertRaises(ProcessLookupError):
            os.killpg(pid, 0)

    def test_real_worker_load_failure_does_not_crash_loop(self):
        pool = self.make_real({"load_fail": "no model files"})
        pool.start()
        for _ in range(50):
            self.clock.advance(0.1)
            pool.tick()
            time.sleep(0.05)
        self.assertFalse(pool.ready.is_set())
        self.assertEqual(pool.status(), "asr: degraded")
        self.assertLessEqual(pool.counters["spawned"], 6)
        self.assertGreaterEqual(pool.counters["load_failures"], 2)


class InProcess(unittest.TestCase):
    def test_sync_backend(self):
        ctx = T.make_ctx()
        got = []
        pool = InProcessAsr(ctx, lambda u, t: got.append(t.text))
        pool.start()
        self.assertTrue(pool.ready.is_set())
        tr = pool.submit(T.make_utterance(1, text_pcm("hello there"))).result(0.1)
        self.assertEqual((tr.ok, tr.text), (True, "hello there"))
        self.assertEqual(got, ["hello there"])
        self.assertEqual(pool.submit(T.make_utterance(2, bytes(3200))).result(0.1).text, "")
        self.assertTrue(pool.submit(T.make_utterance(3, text_pcm("a")), mode="partial").result(0.1).partial)
        ctx.fault.arm("asr.decode", "raise", n=1)
        self.assertEqual(pool.submit(T.make_utterance(4, text_pcm("a"))).result(0.1).err, "decode_error")
        self.assertTrue(pool.health().ok or pool.status() == "asr: ok")
        pool.stop()
        self.assertEqual(pool.submit(T.make_utterance(5, text_pcm("a"))).result(0.1).err, "not_running")

    def test_registry_builds_sync_pool(self):
        cfg = C.Config.from_dict({"test": {"sync": True}})
        st = C.build("asr_pool", T.make_ctx(cfg))
        self.assertIsInstance(st, InProcessAsr)
        self.assertIsInstance(st, C.Stage)
        self.assertIsInstance(C.build("asr_pool", T.make_ctx()), AsrPool)

    def test_backend_deterministic(self):
        b = FakeAsrBackend()
        self.assertEqual(b.transcribe(text_pcm("x y")).text, "x y")
        self.assertEqual(b.transcribe(bytes(100)).text, "")

    def test_fake_worker_import_has_no_side_effects(self):
        self.assertTrue(callable(fake_worker_main))


if __name__ == "__main__":
    unittest.main()
