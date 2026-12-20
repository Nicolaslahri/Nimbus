import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import threading
import time
import unittest

from goals import chessrules as rules, fairplay, phrases, registry
from goals.deciders.chess import ChessDecider
from goals.deciders.generic import GenericDecider
from goals.engine import Stockfish
from goals.events import Decision, GoalSpec, Obs
from goals.limits import CostMeter, Limits
from goals.loop import GoalLoop
from goals.manager import GoalManager
from goals.observe import Observer, PollObserver, shot_changed, shot_hash


class Scripted(Observer):
    """Plays back a list of observations; wait_change blocks briefly, then moves to the next."""
    def __init__(self, seq):
        super().__init__()
        self.seq, self.i, self.settled = list(seq), 0, 0

    def snapshot(self):
        return self.seq[min(self.i, len(self.seq) - 1)]

    def wait_change(self, last, timeout):
        if self.i + 1 < len(self.seq):
            self.i += 1
            return True
        with self.cv:
            self.cv.wait(timeout=0.05)
        return False

    def settle(self, ms):
        self.settled += 1
        if self.i + 1 < len(self.seq):
            self.i += 1


class Fake:
    def __init__(self, decisions):
        self.decisions, self.seen = list(decisions), []

    def decide(self, obs, spec, memory):
        self.seen.append(obs.digest)
        return self.decisions.pop(0) if self.decisions else Decision("wait", "idle")


def mk(spec, seq, decisions, **kw):
    acts, events, said = [], [], []
    ob = Scripted(seq)
    loop = GoalLoop(spec, ob, Fake(decisions), acts.append, kw.pop("limits", Limits(idle_stop_minutes=0)),
                    emit=lambda e, d: events.append((e, d)), say=said.append, poll_s=0.05, **kw)
    return loop, acts, events, said, ob


def O(d, **data):
    return Obs(d, data)


class LoopTests(unittest.TestCase):
    def test_acts_only_on_change(self):
        loop, acts, ev, said, ob = mk(GoalSpec("generic"), [O("a"), O("a"), O("b")],
                                      [Decision("act", "click", [{"do": "click", "x": 1, "y": 2}]), Decision("done", "finished")])
        loop.run()
        self.assertEqual(acts, [[{"do": "click", "x": 1, "y": 2}]])
        self.assertEqual(loop.state, "done")
        self.assertEqual([e for e, _ in ev if e == "goal_end"], ["goal_end"])
        self.assertTrue(any("click" in d["pill"] for e, d in ev if e == "goal"))

    def test_wait_does_not_recall_decider(self):
        loop, acts, *_ = mk(GoalSpec("generic"), [O("a"), O("b")], [Decision("wait", "w"), Decision("done", "d")])
        loop.run()
        self.assertEqual(loop.decider.seen, ["a", "b"])
        self.assertEqual(acts, [])

    def test_cycle_limit(self):
        step = Decision("act", "x", [{"do": "click"}])
        loop, acts, ev, said, _ = mk(GoalSpec("generic"), [O(str(i)) for i in range(10)], [step] * 10,
                                     limits=Limits(max_cycles=3, idle_stop_minutes=0))
        loop.run()
        self.assertEqual(len(acts), 3)
        self.assertIn("Stopped: cycle limit", said)

    def test_cost_limit_and_meter(self):
        m = CostMeter(paid=True, price=(1.0, 2.0))
        self.assertAlmostEqual(m.add({"prompt_tokens": 1_000_000, "completion_tokens": 500_000}), 2.0)
        self.assertEqual(CostMeter(paid=False).add(None), 0.0)
        self.assertGreater(CostMeter(paid=True).add(None), 0)   # unknown price counts a default per call
        lim = Limits(max_cost=1.0, idle_stop_minutes=0)
        self.assertFalse(lim.check(0, 1.0))
        self.assertEqual(lim.why, "cost limit")

    def test_time_and_idle_limits(self):
        t = [0.0]
        lim = Limits(max_minutes=10, idle_stop_minutes=5, clock=lambda: t[0])
        t[0] = 4 * 60
        self.assertTrue(lim.check(0, 0))
        t[0] = 6 * 60
        self.assertFalse(lim.check(0, 0))
        self.assertIn("nothing changed", lim.why)

    def test_stop_interrupts_wait(self):
        loop, *_ = mk(GoalSpec("generic"), [O("a")], [Decision("wait", "w")])
        loop.poll_s = 30
        th = threading.Thread(target=loop.run, daemon=True)
        th.start()
        time.sleep(0.2)
        t0 = time.time()
        loop.stop("stopped")
        th.join(2)
        self.assertFalse(th.is_alive())
        self.assertLess(time.time() - t0, 1.5)

    def test_pause_and_resume(self):
        loop, acts, *_ = mk(GoalSpec("generic"), [O("a"), O("b"), O("c")], [Decision("act", "x", [{"do": "click"}]), Decision("done", "d")])
        loop.pause()
        th = threading.Thread(target=loop.run, daemon=True)
        th.start()
        time.sleep(0.3)
        self.assertEqual(acts, [])
        loop.resume()
        th.join(3)
        self.assertEqual(len(acts), 1)

    def test_takeover_pauses(self):
        loop, acts, ev, said, _ = mk(GoalSpec("generic"), [O("a")], [Decision("act", "x", [{"do": "click"}])],
                                     takeover=lambda o, l: "you took over")
        th = threading.Thread(target=loop.run, daemon=True)
        th.start()
        time.sleep(0.3)
        self.assertEqual(loop.state, "paused")
        self.assertEqual(acts, [])
        loop.stop()
        th.join(2)

    def test_draft_only_holds_send_until_yes(self):
        acts_in = [{"do": "type", "text": "hi"}, {"do": "key", "key": "Return"}]
        loop, acts, ev, said, _ = mk(GoalSpec("generic", policy="draft_only"), [O("a"), O("b"), O("c")],
                                     [Decision("act", "reply", acts_in), Decision("done", "d")])
        th = threading.Thread(target=loop.run, daemon=True)
        th.start()
        time.sleep(0.3)
        self.assertEqual(acts, [[{"do": "type", "text": "hi"}]])   # drafted, not sent
        self.assertTrue(any(e == "goal_ask" for e, _ in ev))
        loop.answer(True)
        th.join(3)
        self.assertEqual(acts[1], [{"do": "key", "key": "Return"}])

    def test_draft_only_no_drops_send(self):
        loop, acts, *_ = mk(GoalSpec("generic", policy="draft_only"), [O("a"), O("b")],
                            [Decision("act", "reply", [{"do": "key", "key": "Return"}]), Decision("done", "d")],
                            ask_user=lambda t: False)
        loop.run()
        self.assertEqual(acts, [])

    def test_adjust(self):
        loop, *_ = mk(GoalSpec("chess"), [O("a")], [])
        loop.adjust({"elo_delta": 200})
        self.assertEqual(loop.spec.params["elo"], 1700)
        loop.adjust({"pace_scale": 1.5})
        self.assertAlmostEqual(loop.spec.params["pace_scale"], 1.5)
        loop.adjust({"max_cycles_more": 5})
        self.assertEqual(loop.limits.max_cycles, 5)


class PhraseTests(unittest.TestCase):
    def test_controls(self):
        c = phrases.parse_control
        self.assertEqual(c("stop"), ("stop", {}))
        self.assertEqual(c("Nimbus, hold on"), ("pause", {}))
        self.assertEqual(c("keep going"), ("resume", {}))
        self.assertEqual(c("play more aggressively"), ("set", {"style": "aggressive"}))
        self.assertEqual(c("play safer"), ("set", {"style": "safe"}))
        self.assertEqual(c("slower"), ("set", {"pace_scale": 1.5}))
        self.assertEqual(c("play at 1500"), ("set", {"elo": 1500}))
        self.assertEqual(c("easier"), ("set", {"elo_delta": -200}))
        self.assertEqual(c("only 5 more moves"), ("set", {"max_cycles_more": 5}))
        self.assertEqual(c("for ten minutes"), ("set", {"max_minutes_more": 10}))
        self.assertIsNone(c("open youtube"))

    def test_goals(self):
        g = phrases.parse_goal
        self.assertEqual(g("play chess and keep playing").kind, "chess")
        self.assertEqual(g("Nimbus play chess").kind, "chess")
        self.assertEqual(g("keep replying to my friend's questions in this chat").policy, "draft_only")
        self.assertEqual(g("keep sorting my emails as they arrive").policy, "confirm_each")
        self.assertEqual(g("keep playing this 2048 game").observer, "shot")
        self.assertEqual(g("keep answering this quiz").params["hint"], "quiz")
        self.assertIsNone(g("play some music"))
        self.assertIsNone(g("keep it simple"))


class FairPlay(unittest.TestCase):
    def test_modes(self):
        self.assertTrue(fairplay.check("https://www.chess.com/play/computer").allowed)
        self.assertTrue(fairplay.check("https://lichess.org/training").allowed)
        self.assertTrue(fairplay.check("https://lichess.org/analysis").allowed)
        self.assertTrue(fairplay.check("https://lichess.org/abcd1234", {"vs_computer": True}).allowed)
        r = fairplay.check("https://lichess.org/abcd1234", {"rated": True})
        self.assertFalse(r.allowed)
        self.assertIn("rated", r.reason.lower())
        self.assertFalse(fairplay.check("https://lichess.org/abcd1234", {"rated": True}, friend_ok=True).allowed)
        self.assertFalse(fairplay.check("https://www.chess.com/game/live/1").allowed)
        self.assertTrue(fairplay.check("https://www.chess.com/game/live/1", friend_ok=True).allowed)


class FakeEngine:
    def set_strength(self, elo):
        return elo

    def bestmove(self, fen, ms, moves=None):
        return "e2e4"


SQ = {"e2": {"x": 10, "y": 20}, "e4": {"x": 10, "y": 60}}


class ChessTests(unittest.TestCase):
    def d(self, **data):
        return ChessDecider(FakeEngine()).decide(Obs("x", data), GoalSpec("chess", params={"elo": 1500}), [])

    def test_move(self):
        r = self.d(url="https://www.chess.com/play/computer", fen=rules.START_FEN, my_turn=True, squares=SQ)
        self.assertEqual(r.kind, "act")
        self.assertEqual(r.actions[1], {"do": "click", "x": 10, "y": 60})
        self.assertIn("e2e4", r.summary)

    def test_waits_for_opponent(self):
        self.assertEqual(self.d(url="https://lichess.org/analysis", my_turn=False).summary, "Waiting for opponent")

    def test_refuses_rated(self):
        r = self.d(url="https://lichess.org/xyz", hints={"rated": True}, fen=rules.START_FEN, my_turn=True, squares=SQ)
        self.assertTrue(r.refused)
        self.assertEqual(r.actions, [])

    def test_loop_refusal_ends_and_speaks(self):
        said = []
        loop = GoalLoop(GoalSpec("chess"), Scripted([Obs("a", dict(url="https://lichess.org/x", hints={"rated": True}, my_turn=True))]),
                        ChessDecider(FakeEngine()), lambda a: self.fail("must not act"), Limits(idle_stop_minutes=0), say=said.append)
        loop.run()
        self.assertTrue(any("rated games" in s for s in said))


class FakeProc:
    def __init__(self):
        self.sent, self.out = [], []
        self.stdin = self

    def write(self, s):
        for l in s.splitlines():
            self.sent.append(l)
            if l == "uci":
                self.out += ["option name UCI_Elo type spin default 1320 min 1320 max 3190", "uciok"]
            elif l == "isready":
                self.out.append("readyok")
            elif l.startswith("go"):
                self.out.append("bestmove g1f3 ponder d7d5")

    def flush(self):
        pass

    @property
    def stdout(self):
        while self.out:
            yield self.out.pop(0) + "\n"


class EngineTests(unittest.TestCase):
    def test_uci(self):
        p = FakeProc()
        e = Stockfish("sf", popen=lambda *a, **k: p)
        self.assertEqual((e.elo_min, e.elo_max), (1320, 3190))
        self.assertEqual(e.set_strength(5000), 3190)
        self.assertEqual(e.set_strength(800), 1320)
        self.assertTrue(any(l.startswith("setoption name Skill Level") for l in p.sent))
        self.assertEqual(e.bestmove("startfen", 100), "g1f3")


class GenericTests(unittest.TestCase):
    def test_fresh_prompt_and_cost(self):
        prompts, meter = [], CostMeter(paid=True, price=(1, 1))
        def ask(p):
            prompts.append(p)
            return {"kind": "act", "summary": "scroll", "actions": [{"do": "scroll"}]}, {"prompt_tokens": 1000, "completion_tokens": 100}
        g = GenericDecider(ask, meter)
        r = g.decide(Obs("a", {"x": 1}), GoalSpec("generic", "keep scrolling"), [])
        self.assertEqual(r.kind, "act")
        self.assertGreater(meter.total, 0)
        self.assertIn("keep scrolling", prompts[0])

    def test_garbage_reply_waits(self):
        r = GenericDecider(lambda p: ({"oops": 1}, None)).decide(Obs("a"), GoalSpec("generic"), [])
        self.assertEqual(r.kind, "wait")


class ObserverTests(unittest.TestCase):
    def test_shot_hash(self):
        a = bytes([0] * 128 + [255] * 128)
        self.assertFalse(shot_changed(shot_hash(a), shot_hash(a)))
        self.assertTrue(shot_changed(shot_hash(a), shot_hash(bytes(reversed(a)))))

    def test_poll_wait_change_cancels(self):
        o = PollObserver(lambda: Obs("same"), poll_s=0.01, max_s=0.02)
        n = [0]
        o.bind(threading.Condition(), lambda: (n.__setitem__(0, n[0] + 1), n[0] > 3)[1])
        self.assertFalse(o.wait_change("same", 5))


class ManagerTests(unittest.TestCase):
    def test_start_control_stop(self):
        said = []
        def factory(spec):
            return GoalLoop(spec, Scripted([O("a")]), Fake([]), lambda a: None, Limits(idle_stop_minutes=0), say=said.append, poll_s=0.05)
        m = GoalManager(lambda e, d: None, factory)
        self.assertEqual(m.start(GoalSpec("generic")), "")
        self.assertTrue(m.active)
        self.assertIn("already", m.start(GoalSpec("generic")))
        self.assertEqual(m.handle_phrase("play at 1700"), (True, "OK: strength 1700"))
        self.assertEqual(m.handle_phrase("hold on")[0], True)
        self.assertEqual(m.loop.state, "paused")
        m.handle_phrase("resume")
        self.assertFalse(m.handle_phrase("open youtube")[0])
        m.handle_phrase("stop")
        m.thread.join(2)
        self.assertFalse(m.active)

    def test_factory_refusal(self):
        self.assertEqual(GoalManager(lambda e, d: None, lambda s: "no engine").start(GoalSpec("chess")), "no engine")


if __name__ == "__main__":
    unittest.main()


class DaemonHooks(unittest.TestCase):
    def daemon(self):
        import nimbusd
        d = object.__new__(nimbusd.Daemon)
        d.goals = GoalManager(lambda e, x: None, lambda s: "no engine")
        d.cfg = dict(nimbusd.DEFAULTS)
        d.jobs = type("J", (), {"waiting": lambda s: False})()
        return nimbusd, d

    def test_spoken_goal_starts_goal_not_task(self):
        nimbusd, d = self.daemon()
        out = []
        orig = nimbusd.emit
        nimbusd.emit = lambda e, x: out.append((e, x))
        try:
            d.start({"text": "play chess and keep playing"})
        finally:
            nimbusd.emit = orig
        self.assertIn(("say", "no engine"), out)
        self.assertEqual(out[-1][0], "exit")

    def test_config_defaults(self):
        import nimbusd
        self.assertEqual(nimbusd.DEFAULTS["goal_max_cycles"], 500)
