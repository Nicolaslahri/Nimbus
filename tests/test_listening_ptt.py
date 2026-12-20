import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import random
import threading
import time
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening import ptt as P

BPS = C.BYTES_PER_SECOND


def wait_until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.005)
    return pred()


class Collect:
    def __init__(self):
        self.items = []
        self.lock = threading.Lock()

    def __call__(self, d):
        with self.lock:
            self.items.append(d)

    def of(self, key):
        with self.lock:
            return [d[key] for d in self.items if key in d]

    def finals(self):
        return self.of("final")


class FakeCapture:
    def __init__(self):
        self.seq = 0
        self.frames = []
        self.ok = True
        self.ring = type("R", (), {})()
        self.ring.next_seq = 0

    def push(self, secs=None, pcm=None, seed=1):
        pcm = pcm if pcm is not None else T.speech_like(secs, seed=seed)
        frames = T.to_frames(pcm, 0.0, self.seq)
        self.frames.extend(frames)
        self.seq += len(frames)
        self.ring.next_seq = self.seq

    def since(self, seq):
        return [f for f in self.frames if f.seq >= seq]

    def health(self):
        return C.Health(self.ok, "running" if self.ok else "down", 0.0, {})


class FakePool:
    """mode: ok | hang | raise | err | dead | submit_raise. Inline callback."""

    def __init__(self, text="hello there", mode="ok"):
        self.text, self.mode = text, mode
        self.calls = []          # (priority, audio_s, deadline_s)
        self.held = []           # callbacks never answered (hang)
        self.lock = threading.Lock()
        self.modes = None        # optional callable(priority) -> mode

    def alive(self):
        return self.mode != "dead"

    def submit(self, utt, *, deadline_s, priority, cb):
        mode = self.modes(priority) if self.modes else self.mode
        with self.lock:
            self.calls.append((priority, utt.audio_s, deadline_s))
        if mode == "hang":
            self.held.append(cb)
        elif mode == "submit_raise":
            raise RuntimeError("pool exploded")
        elif mode == "raise":
            cb(RuntimeError("decode crashed"))
        elif mode == "err":
            cb(T.make_transcript("", audio_s=utt.audio_s, ok=False, err="oom"))
        else:
            cb(T.make_transcript(self.text, audio_s=utt.audio_s))

    def n(self, priority):
        return sum(1 for c in self.calls if c[0] == priority)


def make(pool=None, *, autothread=False, cap=None, with_phase=True, cfg=None):
    clock = T.FakeClock()
    ctx = T.make_ctx(cfg, clock)
    cap = cap or FakeCapture()
    pool = pool or FakePool()
    out = Collect()
    phase = C.PhaseMachine(clock, ctx.cfg, ctx.bus) if with_phase else None
    if phase:
        phase.fire(C.Event.boot_ok)
    c = P.PttController(ctx, cap, pool, out, phase, None, autothread=autothread)
    return c, cap, pool, out, clock, phase, ctx


class TestFlow(unittest.TestCase):
    def test_normal_flow(self):
        c, cap, pool, out, clock, phase, ctx = make()
        g = c.start()
        self.assertIsNotNone(g)
        self.assertEqual(phase.phase, C.Phase.PTT)
        self.assertEqual(out.of("listening"), [True])
        cap.push(1.5)
        c.tick()
        self.assertAlmostEqual(c.audio_s(), 1.5, places=1)
        sid = c.stop()
        self.assertIsNotNone(sid)
        self.assertEqual(out.of("listening"), [True, False])
        self.assertTrue(wait_until(lambda: out.finals() == ["hello there"]))
        self.assertEqual(phase.phase, C.Phase.IDLE)
        self.assertEqual(pool.n("final"), 1)
        self.assertEqual(c.pending, 0)

    def test_final_logged_as_ptt_route_never_ignore(self):
        c, cap, pool, out, clock, phase, ctx = make(FakePool("thank you for watching"))
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()
        self.assertTrue(wait_until(lambda: out.finals()))
        self.assertEqual(out.finals(), ["thank you for watching"])   # not dropped
        d = ctx.log.recent(5)[-1]
        self.assertEqual(d.route, "ptt")
        self.assertNotEqual(d.verdict, C.Verdict.IGNORE)
        self.assertIn("ptt", d.codes())

    def test_hallucination_hit_is_logged_not_dropped(self):
        c, cap, pool, out, clock, phase, ctx = make(FakePool("thank you for watching"))
        c.hall_check = lambda s: True
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()
        self.assertTrue(wait_until(lambda: out.finals()))
        self.assertEqual(out.finals(), ["thank you for watching"])
        self.assertIn("hallucination", ctx.log.recent(5)[-1].codes())

    def test_err_transcript_gives_empty_final_with_error(self):
        c, cap, pool, out, *_ = make(FakePool(mode="err"))
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()
        self.assertTrue(wait_until(lambda: out.finals() == [""]))
        self.assertEqual(out.of("error"), ["oom"])

    def test_final_deadline_rule(self):
        c, cap, pool, out, clock, phase, ctx = make()
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()
        wait_until(lambda: pool.n("final") == 1)
        pri, aud, dl = pool.calls[-1]
        self.assertLessEqual(dl, 8.0)
        self.assertGreaterEqual(dl, 2.0)
        c.start()
        cap.push(20.0)
        c.tick()
        c.stop()
        wait_until(lambda: pool.n("final") == 2)
        self.assertEqual(pool.calls[-1][2], 8.0)

    def test_transcribe_only_object_is_wrapped(self):
        c, cap, _, out, clock, phase, ctx = make()
        c.pool = T.FakeAsr(["hi from fake"])
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()
        self.assertTrue(wait_until(lambda: out.finals() == ["hi from fake"]))

    def test_start_twice_returns_none(self):
        c, cap, *_ = make()
        self.assertIsNotNone(c.start())
        self.assertIsNone(c.start())


class TestNoAudio(unittest.TestCase):
    def test_stop_without_start_emits_empty_final_immediately(self):
        c, cap, pool, out, *_ = make()
        c.stop()
        self.assertEqual(out.finals(), [""])
        self.assertEqual(pool.calls, [])

    def test_mic_failed_then_stop(self):
        c, cap, pool, out, *_ = make()
        cap.ok = False
        self.assertIsNone(c.start())
        self.assertTrue(out.of("error"))
        self.assertEqual(out.of("listening"), [])
        c.stop()
        self.assertEqual(out.finals(), [""])     # no 'Transcribing...' wedge

    def test_no_capture_object(self):
        c, cap, pool, out, *_ = make()
        c.capture = None
        self.assertIsNone(c.start())
        c.stop()
        self.assertEqual(out.finals(), [""])

    def test_tiny_audio_is_empty_final_without_decode(self):
        c, cap, pool, out, *_ = make()
        c.start()
        cap.push(0.1)
        c.tick()
        c.stop()
        self.assertEqual(out.finals(), [""])
        self.assertEqual(pool.n("final"), 0)

    def test_dead_pool(self):
        c, cap, pool, out, *_ = make(FakePool(mode="dead"))
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()
        self.assertTrue(wait_until(lambda: out.finals() == [""]))
        self.assertTrue(out.of("error"))

    def test_no_pool_at_all(self):
        c, cap, pool, out, *_ = make()
        c.pool = None
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()
        self.assertTrue(wait_until(lambda: out.finals() == [""]))


class TestFailures(unittest.TestCase):
    def test_decode_crash(self):
        c, cap, pool, out, *_ = make(FakePool(mode="raise"))
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()
        self.assertTrue(wait_until(lambda: out.finals() == [""]))
        self.assertIn("decode crashed", out.of("error")[0])

    def test_submit_raises(self):
        c, cap, pool, out, *_ = make(FakePool(mode="submit_raise"))
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()
        self.assertTrue(wait_until(lambda: out.finals() == [""]))

    def test_decode_hang_gives_final_within_10s(self):
        c, cap, pool, out, clock, *_ = make(FakePool(mode="hang"))
        c.start()
        cap.push(2.0)
        c.tick()
        c.stop()
        self.assertTrue(wait_until(lambda: pool.n("final") == 1))
        clock.advance(9.0)
        time.sleep(0.2)
        self.assertEqual(out.finals(), [])
        clock.advance(1.1)
        self.assertTrue(wait_until(lambda: out.finals() == [""]))
        self.assertEqual(c.stats.watchdog_fires, 1)
        self.assertEqual(c.pending, 0)
        # the stuck decode finally answers: must not produce a second final
        pool.held[0](T.make_transcript("late", audio_s=2.0))
        time.sleep(0.1)
        self.assertEqual(out.finals(), [""])

    def test_broken_emitter_does_not_wedge(self):
        c, cap, pool, out, *_ = make()

        def bad(d):
            raise OSError("pipe closed")
        c.emitter = bad
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()
        self.assertTrue(wait_until(lambda: c.stats.finals == 1))


class TestRace(unittest.TestCase):
    def test_start_stop_start_keeps_first_snapshot(self):
        pool = FakePool(mode="hang")
        c, cap, _, out, clock, phase, ctx = make(pool)
        c.start()
        cap.push(1.0, seed=1)
        c.tick()
        c.stop()
        wait_until(lambda: pool.n("final") == 1)
        first_len = pool.calls[0][1]
        # start again while stop #1 is pending
        g2 = c.start()
        self.assertIsNotNone(g2)
        cap.push(3.0, seed=2)
        c.tick()
        self.assertAlmostEqual(c.audio_s(), 3.0, places=1)       # not polluted by #1
        pool.mode = "ok"
        pool.text = "second"
        c.stop()
        self.assertTrue(wait_until(lambda: out.finals() == ["second"]))
        pool.held[0](T.make_transcript("first", audio_s=first_len))
        self.assertTrue(wait_until(lambda: out.finals() == ["second", "first"]))
        self.assertAlmostEqual(first_len, 1.0, places=1)
        self.assertAlmostEqual(pool.calls[1][1], 3.0, places=1)

    def test_stale_generation_stop_ignored(self):
        c, cap, pool, out, *_ = make()
        g = c.start()
        cap.push(1.0)
        c.tick()
        self.assertIsNone(c.stop(g + 5))
        self.assertTrue(c.recording)
        self.assertIsNotNone(c.stop(g))

    def test_concurrent_stops_one_final_each_owed(self):
        c, cap, pool, out, *_ = make()
        c.start()
        cap.push(1.0)
        c.tick()
        ids = []

        def go():
            ids.append(c.stop())
        ts = [threading.Thread(target=go) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        owed = [i for i in ids if i is not None]
        self.assertTrue(wait_until(lambda: len(out.finals()) >= len(owed) and c.pending == 0))
        self.assertEqual(len(out.finals()), 8 - ids.count(None))


class TestCancel(unittest.TestCase):
    def test_cancel_no_final(self):
        c, cap, pool, out, clock, phase, ctx = make()
        c.start()
        cap.push(1.0)
        c.tick()
        self.assertTrue(c.cancel())
        self.assertEqual(out.of("listening"), [True, False])
        self.assertEqual(out.finals(), [])
        self.assertEqual(phase.phase, C.Phase.IDLE)
        self.assertFalse(c.recording)
        self.assertFalse(c.cancel())
        # audio dropped: a new session starts clean
        c.start()
        self.assertEqual(c.audio_s(), 0.0)

    def test_cancel_leaves_pending_stop_alone(self):
        pool = FakePool(mode="hang")
        c, cap, _, out, clock, *_ = make(pool)
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()
        c.start()
        c.cancel()
        clock.advance(10.5)
        self.assertTrue(wait_until(lambda: out.finals() == [""]))


class TestCap(unittest.TestCase):
    def test_cap_at_60s_auto_final_once(self):
        c, cap, pool, out, clock, phase, ctx = make()
        c.start()
        cap.push(61.0)
        c.tick()
        self.assertFalse(c.recording)
        self.assertTrue(wait_until(lambda: out.finals() == ["hello there"]))
        self.assertEqual(out.of("listening"), [True, False])
        self.assertAlmostEqual(pool.calls[0][1], 60.0, places=1)
        self.assertEqual(c.stats.caps, 1)
        self.assertEqual(phase.phase, C.Phase.IDLE)
        # the user's key-release stop is a no-op, not a second final
        self.assertIsNone(c.stop())
        time.sleep(0.05)
        self.assertEqual(len(out.finals()), 1)
        # and the next press works normally
        self.assertIsNotNone(c.start())

    def test_cap_via_feed(self):
        c, cap, pool, out, *_ = make()
        c.start()
        for f in T.to_frames(T.speech_like(61.0), 0.0, 0):
            c.feed(f)
        self.assertFalse(c.recording)
        self.assertTrue(wait_until(lambda: len(out.finals()) == 1))

    def test_configured_cap(self):
        cfg = C.Config()
        cfg.timeouts.ptt_s = 5.0
        c, cap, pool, out, *_ = make(cfg=cfg)
        c.start()
        cap.push(6.0)
        c.tick()
        self.assertFalse(c.recording)
        self.assertTrue(wait_until(lambda: pool.calls and abs(pool.calls[0][1] - 5.0) < 0.1))


class TestCaptureDeath(unittest.TestCase):
    def test_health_down_mid_recording(self):
        c, cap, pool, out, *_ = make()
        c.start()
        cap.push(2.0)
        c.tick()
        cap.ok = False
        c.tick()
        self.assertFalse(c.recording)
        self.assertTrue(out.of("error"))
        self.assertTrue(wait_until(lambda: out.finals() == ["hello there"]))
        self.assertAlmostEqual(pool.calls[0][1], 2.0, places=1)
        self.assertEqual(c.stats.capture_deaths, 1)
        self.assertIsNone(c.stop())          # the release does not add a final

    def test_stall_mid_recording(self):
        c, cap, pool, out, clock, *_ = make()
        c.start()
        cap.push(2.0)
        c.tick()
        clock.advance(3.5)
        c.tick()
        self.assertFalse(c.recording)
        self.assertTrue(out.of("error"))
        self.assertTrue(wait_until(lambda: len(out.finals()) == 1))

    def test_death_with_no_audio(self):
        c, cap, pool, out, clock, *_ = make()
        c.start()
        cap.ok = False
        c.tick()
        self.assertEqual(out.finals(), [""])

    def test_forced_idle_ends_session(self):
        c, cap, pool, out, clock, phase, ctx = make()
        c.start()
        cap.push(1.0)
        c.tick()
        phase.force_idle("watchdog")
        c.tick()
        self.assertFalse(c.recording)
        self.assertTrue(wait_until(lambda: len(out.finals()) == 1))


class TestPartials(unittest.TestCase):
    def test_partials_every_09s_coalesced(self):
        pool = FakePool(text="par")
        c, cap, _, out, clock, *_ = make(pool)
        c.start()
        cap.push(1.0)
        c.tick()                                  # t=0, too early
        self.assertEqual(pool.n("partial"), 0)
        clock.advance(0.95)
        c.tick()
        self.assertEqual(pool.n("partial"), 1)
        self.assertEqual(out.of("partial"), ["par"])
        clock.advance(0.95)
        c.tick()
        self.assertEqual(pool.n("partial"), 2)
        self.assertEqual(out.of("partial"), ["par"])   # same text not repeated

    def test_previous_partial_running_skips(self):
        pool = FakePool(mode="hang")
        c, cap, _, out, clock, *_ = make(pool)
        c.start()
        cap.push(1.0)
        for _ in range(4):
            clock.advance(1.0)
            cap.push(0.02)
            c.tick()
        self.assertEqual(pool.n("partial"), 1)
        self.assertGreaterEqual(c.stats.partials_skipped, 3)

    def test_stuck_partial_unsticks(self):
        pool = FakePool(mode="hang")
        c, cap, _, out, clock, *_ = make(pool)
        c.start()
        cap.push(1.0)
        clock.advance(1.0)
        c.tick()
        for _ in range(14):
            clock.advance(1.0)
            cap.push(0.02)
            c.tick()
        self.assertGreaterEqual(pool.n("partial"), 2)

    def test_no_partial_while_final_waiting(self):
        pool = FakePool(mode="hang")
        pool.modes = lambda pri: "hang" if pri == "final" else "ok"
        c, cap, _, out, clock, *_ = make(pool)
        c.start()
        cap.push(1.0)
        c.tick()
        c.stop()                                  # final pending (hangs)
        wait_until(lambda: pool.n("final") == 1)
        c.start()
        cap.push(1.0)
        clock.advance(1.0)
        c.tick()
        self.assertEqual(pool.n("partial"), 0)

    def test_stale_partial_not_emitted_after_stop(self):
        pool = FakePool(mode="hang")
        c, cap, _, out, clock, *_ = make(pool)
        c.start()
        cap.push(1.0)
        clock.advance(1.0)
        c.tick()
        self.assertEqual(pool.n("partial"), 1)
        c.cancel()
        pool.held[0](T.make_transcript("ghost", audio_s=1.0))
        self.assertEqual(out.of("partial"), [])

    def test_partial_window_is_last_25s(self):
        pool = FakePool()
        c, cap, _, out, clock, *_ = make(pool)
        c.start()
        cap.push(40.0)
        clock.advance(1.0)
        c.tick()
        self.assertAlmostEqual(pool.calls[0][1], 25.0, places=1)


class TestThreaded(unittest.TestCase):
    def test_autothread_pulls_and_stops(self):
        c, cap, pool, out, clock, phase, ctx = make(autothread=True)
        c.start()
        cap.push(1.0)
        self.assertTrue(wait_until(lambda: c.audio_s() > 0.9))
        c.stop()
        self.assertTrue(wait_until(lambda: out.finals() == ["hello there"]))
        c.shutdown()


class TestProperty(unittest.TestCase):
    def test_exactly_one_final_per_stop(self):
        for seed in range(6):
            rng = random.Random(seed)
            pool = FakePool()
            c, cap, _, out, clock, phase, ctx = make(pool)
            pool.modes = lambda pri, rng=rng: rng.choice(["ok", "ok", "hang", "raise", "submit_raise"])
            owed = 0
            for _ in range(40):
                op = rng.choice(["start", "start", "push", "stop", "stop", "cancel", "tick", "adv", "capdown"])
                if op == "start":
                    c.start()
                elif op == "push":
                    cap.push(rng.choice([0.1, 0.5, 1.5, 3.0]))
                elif op == "stop":
                    if c.stop() is not None:
                        owed += 1
                elif op == "cancel":
                    c.cancel()
                elif op == "tick":
                    c.tick()
                elif op == "adv":
                    clock.advance(rng.choice([0.3, 1.0, 4.0]))
                    c.tick()
                elif op == "capdown":
                    cap.ok = rng.random() < 0.5
                owed_auto = c.stats.stops - owed
                _ = owed_auto
            # settle: everything pending must resolve through the watchdog
            cap.ok = True
            c.cancel()
            clock.advance(11.0)
            self.assertTrue(wait_until(lambda: c.pending == 0, 8.0), f"seed {seed} pending")
            time.sleep(0.05)
            self.assertEqual(len(out.finals()), c.stats.stops, f"seed {seed}")
            ids = [i for i, _t in c.finals]
            self.assertEqual(len(ids), len(set(ids)), f"seed {seed} duplicate final")
            # late answers of every held decode must change nothing
            before = len(out.finals())
            for cb in list(pool.held):
                cb(T.make_transcript("late", audio_s=1.0))
            time.sleep(0.05)
            self.assertEqual(len(out.finals()), before)
            self.assertFalse(c.recording)


if __name__ == "__main__":
    unittest.main()
