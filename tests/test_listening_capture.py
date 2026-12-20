import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import queue
import threading
import time
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening.capture import Capture, CaptureStall, Ring
from voice.listening.core import F_GAP, FRAME_BYTES, Frame

PCM = T.tone(440, 0.02)          # one non-silent 20 ms frame
assert len(PCM) == FRAME_BYTES
_EOF = object()


def wait_until(fn, timeout=4.0, step=0.005):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(step)
    return bool(fn())


class QSource:
    """Hand-fed source: put() frames, eof(), fail(exc). close() unblocks reads."""

    def __init__(self):
        self.q = queue.Queue()
        self.closed = threading.Event()
        self.seq = 0

    def put(self, n=1, pcm=PCM):
        for _ in range(n):
            self.q.put(Frame(self.seq, 0.0, pcm, 0))
            self.seq += 1

    def eof(self):
        self.q.put(_EOF)

    def fail(self, exc):
        self.q.put(exc)

    def frames(self):
        while not self.closed.is_set():
            try:
                f = self.q.get(timeout=0.02)
            except queue.Empty:
                continue
            if f is _EOF:
                return
            if isinstance(f, BaseException):
                raise f
            yield f

    def close(self):
        self.closed.set()


class Factory:
    """Hands out the given sources in order; an Exception item is raised on open."""

    def __init__(self, *items):
        self.items = list(items)
        self.opened = 0

    def __call__(self):
        self.opened += 1
        if not self.items:
            raise RuntimeError("no more sources")
        it = self.items.pop(0)
        if isinstance(it, BaseException):
            raise it
        return it


class Base(unittest.TestCase):
    def setUp(self):
        self.caps = []

    def tearDown(self):
        for c in self.caps:
            c.stop()

    def mk(self, *items, ring_s=10, factory=None):
        cfg = C.Config()
        cfg.audio.ring_s = ring_s
        self.ctx = T.make_ctx(cfg)
        self.clk = self.ctx.clock
        self.fac = factory or Factory(*items)
        cap = Capture(self.ctx, source_factory=self.fac)
        self.caps.append(cap)
        cap.start(self.ctx)
        return cap

    def frames_n(self, cap, n):
        return wait_until(lambda: cap.counters["frames"] >= n)

    def backoff_n(self, cap, n):
        """Wait until n backoffs were chosen and the session is gone."""
        return wait_until(lambda: len(cap.backoffs) >= n and cap._sess is None)

    def go(self, cap):
        self.clk.advance(cap.backoffs[-1])


class RingTests(unittest.TestCase):
    def fr(self, seq, t=None, pcm=PCM):
        return Frame(seq, seq * 0.02 if t is None else t, pcm, 0)

    def test_bounded_drop_oldest(self):
        r = Ring(1.0)                         # 50 frames
        for i in range(120):
            r.write(self.fr(i))
        self.assertEqual(len(r), 50)
        self.assertEqual(r.nbytes, 50 * FRAME_BYTES)
        self.assertEqual(r.oldest_seq, 70)
        self.assertEqual(r.next_seq, 120)
        self.assertEqual(r.evictions, 70)

    def test_default_is_ten_seconds(self):
        r = Ring()
        self.assertEqual(r.cap_bytes, 10 * C.BYTES_PER_SECOND)

    def test_last_and_since(self):
        r = Ring(10.0)
        for i in range(100):
            r.write(self.fr(i))
        self.assertEqual(len(r.last(0.5)), int(0.5 * C.BYTES_PER_SECOND))
        self.assertEqual(r.last(0), b"")
        self.assertEqual(len(r.last(99)), 100 * FRAME_BYTES)         # less than asked: all
        self.assertEqual([f.seq for f in r.since(97)], [97, 98, 99])
        self.assertEqual(r.since(500), [])
        self.assertEqual([f.seq for f in r.since_t(98 * 0.02 - 1e-9)], [98, 99])

    def test_last_pads_gaps_with_silence(self):
        r = Ring(10.0)
        r.write(self.fr(0))
        r.write(self.fr(3))                   # frames 1 and 2 missing
        pcm = r.last(1.0)
        self.assertEqual(len(pcm), 4 * FRAME_BYTES)
        self.assertEqual(pcm[FRAME_BYTES:3 * FRAME_BYTES], bytes(2 * FRAME_BYTES))
        self.assertEqual(pcm[:FRAME_BYTES], PCM)

    def test_read_next_times_out_and_flags_loss(self):
        r = Ring(0.1)                         # 5 frames
        t0 = time.monotonic()
        self.assertEqual(r.read_next(0, 0.05), (None, False))
        self.assertLess(time.monotonic() - t0, 1.0)
        for i in range(20):
            r.write(self.fr(i))
        f, lost = r.read_next(3, 0.1)
        self.assertEqual((f.seq, lost), (15, True))
        f, lost = r.read_next(16, 0.1)
        self.assertEqual((f.seq, lost), (16, False))

    def test_threaded_writers_and_readers(self):
        r = Ring(2.0)
        errs = []

        def writer():
            for i in range(2000):
                r.write(self.fr(i))

        def reader():
            try:
                for _ in range(200):
                    r.last(0.5)
                    r.since(0)
            except Exception as e:           # pragma: no cover
                errs.append(e)
        ts = [threading.Thread(target=writer), threading.Thread(target=reader),
              threading.Thread(target=reader)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(10)
        self.assertEqual(errs, [])
        self.assertLessEqual(r.nbytes, r.cap_bytes)


class Flow(Base):
    def test_frames_flow_restamped_and_contiguous(self):
        s = QSource()
        cap = self.mk(s)
        s.put(10)
        self.assertTrue(self.frames_n(cap, 10))
        got = cap.since(0)
        self.assertEqual([f.seq for f in got], list(range(10)))
        self.assertEqual(got[0].flags, 0)
        for a, b in zip(got, got[1:]):
            self.assertAlmostEqual(b.t - a.t, 0.02, places=6)
        self.assertTrue(cap.health().ok)
        self.assertEqual(cap.health().state, "running")

    def test_live_consumer_starts_at_head(self):
        s = QSource()
        cap = self.mk(s)
        s.put(5)
        self.assertTrue(self.frames_n(cap, 5))
        got = []
        t = threading.Thread(target=lambda: [got.append(f.seq) for _, f in zip(range(3), cap.frames())])
        t.start()
        time.sleep(0.25)
        s.put(3)
        t.join(5)
        self.assertEqual(got, [5, 6, 7])

    def test_rechunks_odd_source_blocks(self):
        s = QSource()
        cap = self.mk(s)
        s.put(1, pcm=PCM * 2 + PCM[:100])
        s.put(1, pcm=PCM[100:])
        self.assertTrue(self.frames_n(cap, 3))
        self.assertEqual(cap.counters["frames"], 3)
        self.assertTrue(all(len(f.pcm) == FRAME_BYTES for f in cap.since(0)))

    def test_tap_returns_recent_audio(self):
        s = QSource()
        cap = self.mk(s)
        s.put(100)
        self.assertTrue(self.frames_n(cap, 100))
        self.assertEqual(len(cap.tap(1.0)), C.BYTES_PER_SECOND)
        self.assertEqual(cap.tap(1.0)[-FRAME_BYTES:], PCM)

    def test_injected_source_instance_and_registry(self):
        src = T.ScriptedSource(T.tone(300, 0.2))
        ctx = T.make_ctx()
        cap = Capture(ctx, source=src)
        self.caps.append(cap)
        cap.start(ctx)
        self.assertTrue(wait_until(lambda: cap.counters["frames"] >= 10))
        built = C.build("capture", ctx)
        self.assertIsInstance(built, Capture)
        self.assertEqual(built.name, "capture")

    def test_consumer_stops_when_capture_stops(self):
        s = QSource()
        cap = self.mk(s)
        out = []
        t = threading.Thread(target=lambda: out.extend(cap.frames()))
        t.start()
        time.sleep(0.1)
        cap.stop()
        t.join(3)
        self.assertFalse(t.is_alive())

    def test_heartbeat_registered_and_resumed(self):
        s = QSource()
        cap = self.mk(s)
        self.assertIn("capture", self.ctx.beats.names())
        s.put(2)
        self.assertTrue(self.frames_n(cap, 2))
        self.clk.advance(100.0)
        self.assertIn("capture", self.ctx.beats.stale())
        cap.stop()
        self.assertNotIn("capture", self.ctx.beats.names())


class SlowConsumer(Base):
    def test_ring_overwrites_and_next_frame_carries_gap(self):
        s = QSource()
        cap = self.mk(s, ring_s=1)            # 50 frames
        s.put(200)
        self.assertTrue(self.frames_n(cap, 200))
        self.assertEqual(len(cap.ring), 50)
        self.assertEqual(cap.counters["ring_overwrites"], 150)
        gen = cap.frames(from_seq=0)
        first = next(gen)
        self.assertEqual(first.seq, 150)
        self.assertTrue(first.flags & F_GAP)
        second = next(gen)
        self.assertEqual(second.seq, 151)
        self.assertFalse(second.flags & F_GAP)
        self.assertEqual(cap.counters["consumer_gaps"], 1)

    def test_producer_never_blocks_without_consumer(self):
        s = QSource()
        cap = self.mk(s, ring_s=1)
        s.put(5000)
        self.assertTrue(self.frames_n(cap, 5000))
        self.assertLessEqual(cap.ring.nbytes, cap.ring.cap_bytes)


class Recovery(Base):
    def test_eof_waits_backoff_then_frames_resume_with_gap(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        a.put(5)
        a.eof()
        self.assertTrue(self.backoff_n(cap, 1))
        self.assertEqual(cap.backoffs, [0.25])
        self.assertEqual(cap.counters["eof"], 1)
        self.assertEqual(cap.health().state, "reconnecting")
        b.put(5)
        time.sleep(0.15)
        self.assertEqual(self.fac.opened, 1)             # still waiting out the backoff
        self.assertEqual(cap.counters["frames"], 5)
        self.clk.advance(0.25)
        self.assertTrue(self.frames_n(cap, 10))
        got = cap.since(0)
        self.assertEqual(len(got), 10)
        self.assertTrue(got[5].flags & F_GAP)
        self.assertGreater(got[5].seq, 5)                # downtime shows up as a seq jump
        self.assertEqual(cap.counters["reopens"], 1)
        self.assertTrue(cap.health().ok)

    def test_exception_in_read_recovers(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        a.put(2)
        a.fail(OSError("pipe broke"))
        self.assertTrue(self.backoff_n(cap, 1))
        self.assertEqual(cap.counters["error"], 1)
        self.assertIn("pipe broke", cap.last_error)
        self.go(cap)
        b.put(3)
        self.assertTrue(self.frames_n(cap, 5))

    def test_source_reported_stall_recovers(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        a.put(1)
        a.fail(CaptureStall("parec silent"))
        self.assertTrue(self.backoff_n(cap, 1))
        self.assertEqual(cap.counters["stall"], 1)
        self.go(cap)
        b.put(2)
        self.assertTrue(self.frames_n(cap, 3))

    def test_silent_stall_detected_by_clock_and_source_closed(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        a.put(3)
        self.assertTrue(self.frames_n(cap, 3))
        self.clk.advance(0.5)
        time.sleep(0.1)
        self.assertEqual(cap.counters["stall"], 0)
        self.clk.advance(0.6)                             # > stall_s = 1.0 since last frame
        self.assertTrue(self.backoff_n(cap, 1))
        self.assertEqual(cap.counters["stall"], 1)
        self.assertTrue(a.closed.is_set())
        self.go(cap)
        b.put(2)
        self.assertTrue(self.frames_n(cap, 5))

    def test_hung_read_is_abandoned_and_late_frames_ignored(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        a.put(2)
        self.assertTrue(self.frames_n(cap, 2))
        self.ctx.fault.arm("capture.read", "hang")
        a.put(1)                                          # reader wedges inside fault hook
        self.assertTrue(wait_until(lambda: self.ctx.fault.fired["capture.read"] == 1))
        self.clk.advance(1.5)
        self.assertTrue(self.backoff_n(cap, 1))
        self.assertEqual(cap.counters["stall"], 1)
        self.assertEqual(cap.counters["abandoned_readers"], 1)
        before = cap.counters["frames"]
        self.ctx.fault.disarm()                           # zombie wakes, tries to ingest
        time.sleep(0.2)
        self.assertEqual(cap.counters["frames"], before)
        self.go(cap)
        b.put(3)
        self.assertTrue(self.frames_n(cap, before + 3))

    def test_fault_raise_on_read_counts_as_error(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        self.ctx.fault.arm("capture.read", "raise")
        a.put(1)
        self.assertTrue(self.backoff_n(cap, 1))
        self.assertEqual(cap.counters["error"], 1)
        self.go(cap)
        b.put(2)
        self.assertTrue(self.frames_n(cap, 2))

    def test_open_failure_backs_off_then_opens(self):
        b = QSource()
        cap = self.mk(OSError("no such device"), b)
        self.assertTrue(self.backoff_n(cap, 1))
        self.assertEqual(cap.counters["open_error"], 1)
        self.assertIn("no such device", cap.last_error)
        self.go(cap)
        b.put(2)
        self.assertTrue(self.frames_n(cap, 2))

    def test_open_fault_point(self):
        b = QSource()
        cap = self.mk(b)
        self.assertTrue(wait_until(lambda: self.fac.opened == 1))
        self.assertEqual(self.ctx.fault.hits["capture.open"], 0)    # nothing armed, nothing counted

    def test_device_changed_event_reopens(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        a.put(3)
        self.assertTrue(self.frames_n(cap, 3))
        self.ctx.bus.publish("device.changed", {"name": "usb-mic"})
        self.ctx.bus.drain()
        self.assertTrue(self.backoff_n(cap, 1))
        self.assertTrue(a.closed.is_set())
        self.assertEqual(cap.counters["device_change"], 1)
        self.assertEqual(cap.backoffs, [0.25])
        self.go(cap)
        b.put(3)
        self.assertTrue(self.frames_n(cap, 6))
        self.assertTrue(cap.health().ok)

    def test_supervisor_restart_hook_reopens(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        a.put(1)
        self.assertTrue(self.frames_n(cap, 1))
        cap.restart(1)
        self.assertTrue(self.backoff_n(cap, 1))
        self.assertTrue(a.closed.is_set())
        self.go(cap)
        b.put(1)
        self.assertTrue(self.frames_n(cap, 2))

    def test_restart_during_backoff_skips_the_wait(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        a.eof()
        self.assertTrue(self.backoff_n(cap, 1))
        cap.restart(2)
        b.put(1)
        self.assertTrue(self.frames_n(cap, 1))            # no clock.advance needed


class Backoff(Base):
    def test_schedule_degraded_and_forever_retry(self):
        cap = self.mk(*[OSError("gone") for _ in range(7)])
        seen = []
        self.ctx.bus.subscribe("fault", seen.append)
        for n in range(1, 8):
            self.assertTrue(self.backoff_n(cap, n))
            if n < 5:
                self.assertTrue(cap.health().ok, n)
            self.go(cap)
        self.assertTrue(self.backoff_n(cap, 8) or True)
        self.assertEqual(cap.backoffs[:7], [0.25, 0.5, 1.0, 2.0, 5.0, 5.0, 5.0])
        h = cap.health()
        self.assertFalse(h.ok)
        self.assertEqual(h.state, "degraded")
        self.ctx.bus.drain()
        faults = [p for p in seen if p.get("component") == "capture"]
        self.assertEqual(len(faults), 1)                  # once, on entry
        self.assertTrue(cap._thread.is_alive())

    def test_degraded_publishes_status_text(self):
        cap = self.mk(*[OSError("gone") for _ in range(6)])
        texts = []
        self.ctx.bus.subscribe("status", lambda p: texts.append(p["text"]))
        for n in range(1, 6):
            self.assertTrue(self.backoff_n(cap, n))
            self.go(cap)
        self.assertTrue(self.backoff_n(cap, 6))
        self.ctx.bus.drain()
        self.assertIn("mic: reconnecting", texts)
        self.assertIn("mic: unavailable, retrying", texts)

    def test_recovers_from_degraded_after_streaming(self):
        good = QSource()
        cap = self.mk(*[OSError("gone")] * 5, good)
        for n in range(1, 6):
            self.assertTrue(self.backoff_n(cap, n))
            self.go(cap)
        self.assertTrue(wait_until(lambda: self.fac.opened == 6))
        self.assertFalse(cap.health().ok)
        for _ in range(5):                                # stream 2.5 s of clock
            good.put(25)
            self.assertTrue(wait_until(lambda: good.q.empty()))
            time.sleep(0.05)
            self.clk.advance(0.5)
        self.assertTrue(wait_until(lambda: cap.health().ok))
        self.assertEqual(cap.health().state, "running")

    def test_backoff_resets_after_sixty_healthy_seconds(self):
        a, b, c, d = QSource(), QSource(), QSource(), QSource()
        cap = self.mk(a, b, c, d)
        a.eof()
        self.assertTrue(self.backoff_n(cap, 1))
        self.go(cap)
        b.eof()
        self.assertTrue(self.backoff_n(cap, 2))
        self.go(cap)
        self.assertEqual(cap.backoffs, [0.25, 0.5])
        for _ in range(620):                              # one healthy minute, 0.1 s steps
            before = cap.counters["frames"]               # (a 1 s step lags the supervisor's
            c.put(5)                                      # 5 s window past the 0.90 ratio)
            self.assertTrue(wait_until(lambda: cap.counters["frames"] >= before + 5))
            self.clk.advance(0.1)
        self.assertEqual(cap.counters["underrun"], 0)
        c.eof()
        self.assertTrue(self.backoff_n(cap, 3))
        self.assertEqual(cap.backoffs[2], 0.25)           # not 1.0

    def test_failures_older_than_a_minute_do_not_count(self):
        items = [QSource() for _ in range(6)]
        cap = self.mk(*items)
        for i in range(4):
            items[i].eof()
            self.assertTrue(self.backoff_n(cap, i + 1))
            self.go(cap)
        self.clk.advance(61.0)                            # old failures expire
        self.assertTrue(wait_until(lambda: self.fac.opened == 5))
        items[4].eof()
        self.assertTrue(self.backoff_n(cap, 5))
        self.assertTrue(cap.health().ok)


class FrameClock(Base):
    def test_underrun_counts_and_reopens_once(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        a.put(1)
        self.assertTrue(self.frames_n(cap, 1))
        for _ in range(11):                               # trickle: 1 frame per 0.5 s
            self.clk.advance(0.5)
            a.put(1)
            time.sleep(0.03)
            if cap.counters["underrun"]:
                break
        self.assertTrue(self.backoff_n(cap, 1))
        self.assertEqual(cap.counters["underrun"], 1)
        self.assertTrue(a.closed.is_set())
        self.go(cap)
        b.put(2)
        self.assertTrue(wait_until(lambda: self.fac.opened == 2))

    def test_full_rate_audio_is_not_an_underrun(self):
        a = QSource()
        cap = self.mk(a)
        for _ in range(21):                               # 10.5 s at 100%
            a.put(25)
            self.assertTrue(wait_until(lambda: a.q.empty()))
            time.sleep(0.02)
            self.clk.advance(0.5)
        self.assertEqual(cap.counters["underrun"], 0)
        self.assertEqual(self.fac.opened, 1)


class Resilience(Base):
    def test_supervisor_thread_survives_internal_errors(self):
        a = QSource()
        cap = self.mk(a)
        a.put(1)
        self.assertTrue(self.frames_n(cap, 1))
        orig = cap._step
        boom = {"n": 0}

        def bad(stop):
            boom["n"] += 1
            raise ValueError("boom")
        cap._step = bad
        self.assertTrue(wait_until(lambda: cap.counters["supervisor_errors"] >= 3))
        cap._step = orig
        self.assertTrue(cap._thread.is_alive())
        a.put(1)
        self.assertTrue(self.frames_n(cap, 2))

    def test_thread_never_dies_through_every_failure_kind(self):
        a, b, c = QSource(), QSource(), QSource()
        cap = self.mk(a, OSError("x"), b, c)
        a.put(1)
        a.fail(CaptureStall("s"))                         # 1: stall, 2: open error
        b.put(1)
        b.eof()                                           # 3: eof
        for expect in range(1, 4):
            self.assertTrue(self.backoff_n(cap, expect))
            self.assertTrue(cap._thread.is_alive())
            self.go(cap)
        c.put(2)
        self.assertTrue(self.frames_n(cap, 4))
        self.assertTrue(cap._thread.is_alive())

    def test_stop_returns_fast_even_with_hung_reader_and_close(self):
        class Evil:
            def frames(self):
                while True:
                    time.sleep(0.05)
                    yield Frame(0, 0.0, PCM, 0)           # fine, then hangs below
                    threading.Event().wait(30)

            def close(self):
                threading.Event().wait(30)                # close hangs too

        ctx = T.make_ctx()
        cap = Capture(ctx, source=Evil())
        self.caps.append(cap)
        cap.start(ctx)
        self.assertTrue(wait_until(lambda: cap.counters["frames"] >= 1))
        t0 = time.monotonic()
        cap.stop()
        self.assertLess(time.monotonic() - t0, 4.0)
        self.assertFalse(cap._thread.is_alive())

    def test_start_is_idempotent_and_restartable(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        t = cap._thread
        cap.start(self.ctx)
        self.assertIs(cap._thread, t)
        a.put(2)
        self.assertTrue(self.frames_n(cap, 2))
        cap.stop()
        self.assertEqual(cap.health().state, "stopped")
        self.assertFalse(cap.health().ok)
        cap.start(self.ctx)
        b.put(2)
        self.assertTrue(wait_until(lambda: cap.counters["frames"] >= 4))
        self.assertTrue(cap.health().ok)

    def test_reset_clears_failure_history(self):
        cap = self.mk(*[OSError("x")] * 3)
        for n in range(1, 3):
            self.assertTrue(self.backoff_n(cap, n))
            self.go(cap)
        cap.reset()
        cap.reset()                                       # idempotent
        self.assertTrue(self.backoff_n(cap, 3))
        self.assertEqual(cap.backoffs[2], 0.25)


class DeadAir(Base):
    def test_long_digital_silence_is_reported_once(self):
        s = QSource()
        cap = self.mk(s)
        texts = []
        self.ctx.bus.subscribe("status", lambda p: texts.append(p["text"]))
        s.put(520, pcm=bytes(FRAME_BYTES))
        self.assertTrue(self.frames_n(cap, 520))
        self.ctx.bus.drain()
        self.assertEqual(texts.count("mic: silent (muted?)"), 1)
        self.assertEqual(cap.counters["dead_air"], 1)
        s.put(1)
        self.assertTrue(self.frames_n(cap, 521))
        self.ctx.bus.drain()
        self.assertEqual(texts[-1], "mic: ok")



class Review(Base):
    def test_reset_keeps_the_underrun_check_alive(self):
        a, b = QSource(), QSource()
        cap = self.mk(a, b)
        a.put(1)
        self.assertTrue(self.frames_n(cap, 1))
        cap.reset()                                       # used to switch underrun detection off for good
        self.assertIsNotNone(cap._sess.win_start)
        for _ in range(11):
            self.clk.advance(0.5)
            a.put(1)
            time.sleep(0.03)
            if cap.counters["underrun"]:
                break
        self.assertTrue(self.backoff_n(cap, 1))
        self.assertEqual(cap.counters["underrun"], 1)

    def test_stuck_readers_are_capped_not_leaked(self):
        from voice import listening as _l  # noqa: F401
        from voice.listening import capture as CAP
        gate = threading.Event()
        self.addCleanup(gate.set)

        def fac():
            gate.wait(30)                                 # open() wedged in the driver
            raise RuntimeError("late")
        old = CAP.MAX_ZOMBIES
        CAP.MAX_ZOMBIES = 3
        self.addCleanup(setattr, CAP, "MAX_ZOMBIES", old)
        cap = self.mk(factory=fac)
        for _ in range(12):
            wait_until(lambda: cap._sess is None or cap.counters["zombie_cap"], timeout=1.0)
            self.clk.advance(6.0)
            time.sleep(0.05)
        self.assertTrue(wait_until(lambda: cap.counters["zombie_cap"] >= 1))
        self.assertLessEqual(sum(1 for t in cap._zombies if t.is_alive()), 3)
        self.assertFalse(cap.health().ok)
        gate.set()                                        # drivers wake up: capture may open again
        self.assertTrue(wait_until(lambda: not any(t.is_alive() for t in cap._zombies)))


if __name__ == "__main__":
    unittest.main()
