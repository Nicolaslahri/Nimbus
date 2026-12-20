import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from loops import safety
from loops.safety import is_game, GAME_HINTS
from loops.testing import FakeDriver, fake_registry


class Inject(FakeDriver):
    kind = "inj"
    injects_input = True


class Ticker(FakeDriver):
    kind = "tick"


def mk(**kw):
    reg, clock, emit = fake_registry(drivers={"inj": Inject, "scroll": Ticker, "plain": Ticker, "web": Ticker})
    sf = safety.install(reg, clock=clock, **kw)
    return reg, clock, sf


class IsGame(unittest.TestCase):
    def test_names(self):
        self.assertTrue(is_game(["firefox", "EasyAntiCheat.exe"]))
        self.assertTrue(is_game("VALORANT-Win64-Shipping.exe"))
        self.assertTrue(is_game(["BEService"]))
        self.assertTrue(is_game(["UnityWndClass"]))
        self.assertFalse(is_game(["firefox", "code", "kitty"]))
        self.assertFalse(is_game([]))
        self.assertFalse(is_game(None))
        self.assertTrue(GAME_HINTS)


class Takeover(unittest.TestCase):
    def test_move_stops_scroll_kind(self):
        pt = {"v": (100, 100)}
        reg, clock, sf = mk(pointer=lambda: pt["v"])
        l = reg.start({"kind": "scroll"})
        reg.poll()
        clock.advance(0.2)
        pt["v"] = (140, 100)
        reg.poll()
        self.assertEqual((l.state, l.why), ("done", "you took the mouse"))

    def test_small_move_ignored(self):
        pt = {"v": (100, 100)}
        reg, clock, sf = mk(pointer=lambda: pt["v"])
        l = reg.start({"kind": "scroll"})
        reg.poll()
        clock.advance(0.2)
        pt["v"] = (102, 103)
        reg.poll()
        self.assertEqual(l.state, "running")

    def test_hands_moved_grace(self):
        pt = {"v": (100, 100)}

        class H:
            moved = 0.0
            esc_at = None
        h = H()
        reg, clock, sf = mk(pointer=lambda: pt["v"], hands=h)
        l = reg.start({"kind": "scroll"})
        reg.poll()
        clock.advance(0.2)
        h.moved = clock()
        pt["v"] = (500, 500)
        reg.poll()
        self.assertEqual(l.state, "running")
        clock.advance(2.0)
        reg.poll()
        pt["v"] = (900, 100)
        clock.advance(0.2)
        reg.poll()
        self.assertEqual(l.state, "done")

    def test_both_loops_see_one_move(self):
        pt = {"v": (0, 0)}
        reg, clock, sf = mk(pointer=lambda: pt["v"])
        a = reg.start({"kind": "scroll"})
        b = reg.start({"kind": "inj", "limits": {"stop_on": ["takeover"]}})
        reg.poll()
        clock.advance(0.2)
        pt["v"] = (80, 0)
        reg.poll()
        self.assertEqual((a.state, b.state), ("done", "done"))

    def test_no_takeover_flag_means_ignored(self):
        pt = {"v": (0, 0)}
        reg, clock, sf = mk(pointer=lambda: pt["v"])
        l = reg.start({"kind": "inj"})
        reg.poll()
        clock.advance(0.2)
        pt["v"] = (300, 0)
        reg.poll()
        self.assertEqual(l.state, "running")

    def test_watch_triggered(self):
        class W:
            triggered = False
        w = W()
        reg, clock, sf = mk(watch=w)
        l = reg.start({"kind": "scroll"})
        reg.poll()
        self.assertEqual(l.state, "running")
        w.triggered = True
        reg.poll()
        self.assertEqual((l.state, l.why), ("done", "you took the mouse"))

    def test_keyboard_idle_for_non_injecting_loop(self):
        idle = {"v": 5000}
        reg, clock, sf = mk(input_idle=lambda: idle["v"])
        l = reg.start({"kind": "scroll"})
        reg.poll()
        self.assertEqual(l.state, "running")
        idle["v"] = 50
        clock.advance(1.1)   # probes are cached (PROBE_TTL_S) so a 200 Hz loop does not hammer them
        reg.poll()
        self.assertEqual(l.state, "done")

    def test_keyboard_idle_ignored_for_injecting_loop(self):
        reg, clock, sf = mk(input_idle=lambda: 10)
        l = reg.start({"kind": "inj", "limits": {"stop_on": ["takeover"]}})
        reg.poll()
        self.assertEqual(l.state, "running")


class Focus(unittest.TestCase):
    def test_blur_needs_one_second(self):
        cur = {"w": "a"}
        reg, clock, sf = mk(active_window=lambda: cur["w"])
        l = reg.start({"kind": "scroll", "window": "a"})
        reg.poll()
        cur["w"] = "b"
        reg.poll()
        clock.advance(0.5)
        reg.poll()
        self.assertEqual(l.state, "running")
        cur["w"] = "a"
        reg.poll()
        cur["w"] = "b"
        clock.advance(0.2)
        reg.poll()
        clock.advance(1.0)
        reg.poll()
        self.assertEqual((l.state, l.why), ("done", "you switched away"))

    def test_blur_only_when_flagged(self):
        reg, clock, sf = mk(active_window=lambda: "b")
        l = reg.start({"kind": "inj", "window": "a"})
        reg.poll()
        clock.advance(5)
        reg.poll()
        self.assertEqual(l.state, "running")

    def test_window_gone_from_list(self):
        wins = {"v": ["a", "c"]}
        reg, clock, sf = mk(windows=lambda: wins["v"])
        l = reg.start({"kind": "scroll", "window": "a"})
        reg.poll()
        self.assertEqual(l.state, "running")
        wins["v"] = ["c"]
        clock.advance(1.1)   # probes are cached (PROBE_TTL_S) so a 200 Hz loop does not hammer them
        reg.poll()
        self.assertEqual((l.state, l.why), ("done", "the window closed"))


class Game(unittest.TestCase):
    def test_pause_and_resume_injecting_only(self):
        g = {"v": True}
        reg, clock, sf = mk(game_probe=lambda: g["v"])
        inj = reg.start({"kind": "inj"})
        pl = reg.start({"kind": "plain"})
        reg.poll()
        self.assertEqual((inj.state, inj.why), ("paused", "game mode"))
        self.assertEqual(pl.state, "running")
        g["v"] = False
        clock.advance(1.1)   # probes are cached (PROBE_TTL_S) so a 200 Hz loop does not hammer them
        reg.poll()
        self.assertEqual(inj.state, "running")

    def test_user_pause_not_auto_resumed(self):
        g = {"v": False}
        reg, clock, sf = mk(game_probe=lambda: g["v"])
        l = reg.start({"kind": "inj"})
        reg.pause(l, "by user")
        reg.poll()
        self.assertEqual(l.state, "paused")

    def test_probe_may_return_process_names(self):
        names = {"v": ["kitty"]}
        reg, clock, sf = mk(game_probe=lambda: names["v"])
        l = reg.start({"kind": "inj"})
        reg.poll()
        self.assertEqual(l.state, "running")
        names["v"] = ["kitty", "EasyAntiCheat"]
        clock.advance(1.1)   # probes are cached (PROBE_TTL_S) so a 200 Hz loop does not hammer them
        reg.poll()
        self.assertEqual(l.state, "paused")


class Runaway(unittest.TestCase):
    def test_sustained_fast_ticks_stop(self):
        reg, clock, sf = mk()
        l = reg.start({"kind": "plain"})
        reg.poll()
        for _ in range(12):
            clock.advance(0.25)
            l.ticks += 100            # 400 ticks/s
            reg.poll()
            if l.state == "done":
                break
        self.assertEqual(l.state, "done")
        self.assertIn("runaway", l.why)

    def test_brief_burst_and_normal_rate_ok(self):
        reg, clock, sf = mk()
        l = reg.start({"kind": "plain"})
        reg.poll()
        clock.advance(0.25)
        l.ticks += 100
        reg.poll()
        for _ in range(20):
            clock.advance(0.25)
            l.ticks += 20             # 80 ticks/s
            reg.poll()
        self.assertEqual(l.state, "running")

    def test_paused_loop_not_judged(self):
        reg, clock, sf = mk()
        l = reg.start({"kind": "plain"})
        reg.poll()
        reg.pause(l, "x")
        for _ in range(12):
            clock.advance(0.25)
            l.ticks += 500
            reg.poll()
        self.assertEqual(l.state, "paused")


class Cost(unittest.TestCase):
    """Guards run on every tick (up to 200 Hz): probes must be cached and per-loop tables must not leak."""

    def test_probes_are_not_called_every_tick(self):
        n = {"game": 0, "focus": 0, "idle": 0}

        def game():
            n["game"] += 1
            return False

        def focus():
            n["focus"] += 1
            return "a"

        def idle():
            n["idle"] += 1
            return 9999
        reg, clock, sf = mk(game_probe=game, active_window=focus, input_idle=idle)
        l = reg.start({"kind": "inj", "window": "a", "limits": {"stop_on": ["blur", "takeover"]}})
        p = reg.start({"kind": "plain", "window": "a", "limits": {"stop_on": ["blur", "takeover"]}})
        for _ in range(500):
            clock.advance(0.002)           # 500 ticks across one second
            sf.guard(l)
            sf.guard(p)
        self.assertLessEqual(n["game"], 3)
        self.assertLessEqual(n["focus"], 6)
        self.assertLessEqual(n["idle"], 12)
        reg.stop_all("x")

    def test_failing_probe_does_not_stop_a_loop(self):
        def boom():
            raise OSError("no wmctrl")
        reg, clock, sf = mk(game_probe=boom, active_window=boom, windows=boom, input_idle=boom)
        l = reg.start({"kind": "inj", "window": "a", "limits": {"stop_on": ["blur", "takeover"]}})
        for _ in range(5):
            clock.advance(2)
            reg.poll()
        self.assertEqual(l.state, "running")
        reg.stop_all("x")

    def test_stopped_loop_is_forgotten(self):
        pt = {"v": (0, 0)}
        reg, clock, sf = mk(pointer=lambda: pt["v"])
        l = reg.start({"kind": "scroll"})
        reg.poll()
        self.assertIn(l.id, sf._seen)
        reg.stop(l.id)
        self.assertNotIn(l.id, sf._seen)
        self.assertNotIn(l.id, sf._ticks)

    def test_new_kinds_have_safe_defaults(self):
        for k in ("scroll_native", "click_every", "read_along", "refresh_native", "volume_guard", "sleep_timer"):
            self.assertIn(k, safety.KIND_DEFAULTS)
            self.assertLessEqual(safety.KIND_DEFAULTS[k]["max_s"], 12 * 3600)


if __name__ == "__main__":
    unittest.main()
