import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from loops import readalong
from loops.readalong import ReadAlongDriver
from loops.runtime import LoopError, LoopRegistry
from loops.testing import FakeClock, FakeEmit

PARAS = ["One a. One b.", "Two a b c d e f g h i j.", "Three."]


class Handle:
    def __init__(self, text, rate):
        self.text, self.rate, self.finished, self.cancelled = text, rate, False, False
        self.paused = False

    def wait(self, timeout=None):
        return self.finished

    def cancel(self):
        self.cancelled = True


class Plain(Handle):
    pause = None  # placeholder; deleted below
del Plain.pause


class Speaker:
    def __init__(self, cls=Handle):
        self.cls, self.calls, self.handles = cls, [], []

    def __call__(self, text, rate):
        self.calls.append((text, rate))
        h = self.cls(text, rate)
        self.handles.append(h)
        return h

    def finish(self):
        self.handles[-1].finished = True


def mk(paras=PARAS, cls=Handle, **params):
    clock = FakeClock()
    reg = LoopRegistry(emit=FakeEmit(), clock=clock, drivers={})
    sp, scrolls = Speaker(cls), []
    readalong.install(reg, lambda: list(paras), sp, scrolls.append)
    loop = reg.start({"kind": "read_along", "params": params})
    return reg, loop, sp, scrolls, clock


def drive(reg, loop, n=1):
    for _ in range(n):
        reg.step(loop)


class T(unittest.TestCase):
    def tearDown(self):
        pass

    def test_order_and_end(self):
        reg, loop, sp, scrolls, clock = mk()
        for _ in range(7):
            drive(reg, loop)
            if sp.handles and loop.state == "running":
                sp.finish()
            if loop.state == "done":
                break
        for _ in range(10):
            drive(reg, loop)
            if loop.state == "done":
                break
            if sp.handles:
                sp.finish()
        self.assertEqual([c[0] for c in sp.calls],
                         ["One a.", "One b.", "Two a b c d e f g h i j.", "Three."])
        self.assertEqual(loop.state, "done")
        self.assertEqual(loop.why, "article end")
        self.assertEqual(scrolls, [0, 1, 2])

    def test_early_scroll_at_80_percent_and_throttle(self):
        reg, loop, sp, scrolls, clock = mk(["a b c d e f g h i j", "next one"], wpm=60)
        drive(reg, loop)
        self.assertEqual(scrolls, [0])
        clock.advance(7)          # est 10 s, 70%
        drive(reg, loop)
        self.assertEqual(scrolls, [0])
        clock.advance(1.5)        # 85%
        drive(reg, loop, 5)
        self.assertEqual(scrolls, [0, 1])   # fired once only
        sp.finish()
        drive(reg, loop, 3)
        self.assertEqual(scrolls, [0, 1])   # next paragraph already visible, no repeat

    def test_word_timing_fraction_used(self):
        class H(Handle):
            frac = 0.0
            def fraction(self):
                return self.frac
        reg, loop, sp, scrolls, clock = mk(["a b c d", "x"], cls=H)
        drive(reg, loop)
        clock.advance(100)       # clock says done but real timings say 10%
        sp.handles[-1].frac = 0.1
        drive(reg, loop)
        self.assertEqual(scrolls, [0])
        sp.handles[-1].frac = 0.9
        drive(reg, loop)
        self.assertEqual(scrolls, [0, 1])

    def test_rate_ladder_next_sentence(self):
        reg, loop, sp, scrolls, clock = mk()
        drive(reg, loop)
        reg.adjust(None, "faster")
        self.assertEqual(sp.calls[0][1], 1.0)      # current sentence unchanged
        self.assertEqual(loop.params["speed"], 1.4)
        sp.finish()
        drive(reg, loop, 2)
        self.assertEqual(sp.calls[1], ("One b.", 1.4))
        reg.adjust(None, "slower")
        reg.adjust(None, "slower")
        self.assertEqual(loop.params["speed"], 0.7)
        self.assertEqual(loop.params["speed"], 0.7)

    def test_skip_and_back(self):
        reg, loop, sp, scrolls, clock = mk()
        drive(reg, loop)
        reg.adjust(None, "set", {"jump": 1})
        drive(reg, loop)
        self.assertTrue(sp.handles[0].cancelled)
        self.assertEqual(sp.calls[-1][0], "Two a b c d e f g h i j.")
        self.assertEqual(scrolls[-1], 1)
        reg.adjust(None, "reverse")
        drive(reg, loop)
        self.assertEqual(sp.calls[-1][0], "One a.")
        self.assertEqual(scrolls[-1], 0)
        reg.adjust(None, "reverse")     # at the start: stays on the first paragraph
        drive(reg, loop)
        self.assertEqual(sp.calls[-1][0], "One a.")

    def test_skip_past_last_ends(self):
        reg, loop, sp, scrolls, clock = mk(["only"])
        drive(reg, loop)
        loop.params["jump"] = 1
        drive(reg, loop)
        self.assertEqual((loop.state, loop.why), ("done", "article end"))

    def test_pause_resume_with_native_pause(self):
        class P(Handle):
            def pause(self): self.paused = True
            def resume(self): self.paused = False
        reg, loop, sp, scrolls, clock = mk(cls=P)
        drive(reg, loop)
        reg.pause(loop)
        self.assertTrue(sp.handles[0].paused)
        n = len(sp.calls)
        drive(reg, loop, 3)
        self.assertEqual(len(sp.calls), n)
        reg.resume(loop)
        self.assertFalse(sp.handles[0].paused)
        self.assertFalse(sp.handles[0].cancelled)

    def test_pause_without_native_pause_repeats_sentence(self):
        reg, loop, sp, scrolls, clock = mk(cls=Plain)
        drive(reg, loop)
        reg.pause(loop)
        self.assertTrue(sp.handles[0].cancelled)
        reg.resume(loop)
        drive(reg, loop)
        self.assertEqual([c[0] for c in sp.calls], ["One a.", "One a."])

    def test_stop_cancels_speech(self):
        reg, loop, sp, scrolls, clock = mk()
        drive(reg, loop)
        reg.stop(loop, "stopped")
        self.assertTrue(sp.handles[0].cancelled)
        self.assertFalse(reg.active())

    def test_no_text_or_no_tts_refuses(self):
        reg = LoopRegistry(emit=FakeEmit(), clock=FakeClock(), drivers={})
        readalong.install(reg, lambda: ["  "], Speaker(), lambda i: None)
        with self.assertRaises(LoopError):
            reg.start({"kind": "read_along"})
        reg2 = LoopRegistry(emit=FakeEmit(), clock=FakeClock(), drivers={})
        readalong.install(reg2, None, None, None)
        with self.assertRaises(LoopError):
            reg2.start({"kind": "read_along"})

    def test_lazy_loaded_page_continues(self):
        pages = [["a"], ["a", "b"]]
        calls = {"n": 0}
        def get():
            calls["n"] += 1
            return pages[0] if calls["n"] == 1 else pages[1]
        clock = FakeClock()
        reg = LoopRegistry(emit=FakeEmit(), clock=clock, drivers={})
        sp = Speaker()
        readalong.install(reg, get, sp, lambda i: None)
        loop = reg.start({"kind": "read_along"})
        drive(reg, loop)
        sp.finish()
        drive(reg, loop, 4)
        self.assertEqual(loop.state, "running")
        drive(reg, loop)
        self.assertEqual(sp.calls[-1][0], "b")

    def test_tick_never_blocks_and_status(self):
        reg, loop, sp, scrolls, clock = mk()
        self.assertEqual(reg.step(loop), readalong.POLL_S)
        self.assertEqual(loop.to_dict()["detail"], "paragraph 1/3")

    def test_scroll_error_does_not_stop(self):
        clock = FakeClock()
        reg = LoopRegistry(emit=FakeEmit(), clock=clock, drivers={})
        def bad(i): raise RuntimeError("no tab")
        readalong.install(reg, lambda: ["x"], Speaker(), bad)
        loop = reg.start({"kind": "read_along"})
        drive(reg, loop)
        self.assertEqual(loop.state, "running")

    def test_stop_does_not_wait_for_a_tick_stuck_in_the_page_bridge(self):
        import threading, time
        gate = threading.Event()
        calls = []
        def paras():
            calls.append(1)
            if len(calls) > 1:
                gate.wait(5)          # the refetch at the article end hangs
            return list(PARAS)
        clock = FakeClock()
        reg = LoopRegistry(emit=FakeEmit(), clock=clock, drivers={})
        sp = Speaker()
        readalong.install(reg, paras, sp, lambda i: None)
        loop = reg.start({"kind": "read_along", "params": {"start": 2}})
        d = loop.driver
        d.pi = len(d.paras)           # at the end: the next tick refetches
        t = threading.Thread(target=reg.step, args=(loop,), daemon=True)
        t.start()
        time.sleep(0.05)
        t0 = time.monotonic()
        reg.stop(loop, "you said stop")
        self.assertLess(time.monotonic() - t0, 0.2)
        gate.set()
        t.join(2)

    def test_stop_during_speak_start_does_not_leave_it_talking(self):
        reg, loop, sp, scrolls, clock = mk()
        d = loop.driver
        orig = sp.__call__
        def slow(text, rate):
            h = Speaker.__call__(sp, text, rate)
            d.stopping = True         # stop() arrived while speak() was starting
            return h
        d.speak = slow
        d.handle = None
        d._speak_current(loop)
        self.assertTrue(sp.handles[-1].cancelled)

    def test_quick_repeats_of_back_add_up(self):
        reg, loop, sp, scrolls, clock = mk()
        p = loop.driver.adjust(loop, "reverse")
        loop.params.update(p)
        p = loop.driver.adjust(loop, "reverse")
        self.assertEqual(p["jump"], -2)

    def test_first_back_repeats_the_paragraph_second_goes_to_the_previous(self):
        reg, loop, sp, scrolls, clock = mk(paras=["Intro.", "One a. One b."], start=1)
        d = loop.driver
        drive(reg, loop)
        sp.finish(); drive(reg, loop)           # first sentence done, now inside paragraph 1
        self.assertEqual((d.pi, d.si), (1, 1))
        loop.params["jump"] = -1; drive(reg, loop)
        self.assertEqual((d.pi, d.si), (1, 0))
        loop.params["jump"] = -1; drive(reg, loop)
        self.assertEqual(d.pi, 0)


if __name__ == "__main__":
    unittest.main()
