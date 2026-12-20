"""End to end and safety checks for the smart goal loops: fair play cannot be bypassed, stop is fast mid-think,
the model is not called when nothing changed, cost caps hold, Windows paths work, and 'play chess and keep playing'
runs a whole game against a simulated page built from the saved lichess / chess.com fixtures."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import importlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from goals import chess_board as cb, chessrules as rules, fairplay, phrases, registry
from goals.deciders.chess import ChessDecider
from goals.deciders.generic import GenericDecider
from goals.engine import Stockfish
from goals.events import Decision, GoalSpec, Obs
from goals.limits import CostMeter, Limits
from goals.loop import GoalLoop
from goals.manager import GoalManager
from goals.observe import PollObserver
from tests.winpaths import assert_mode  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "chess"
FAKE = str(ROOT / "tests" / "fake_uci.py")
NODE = shutil.which("node")


def dump(name, url=None):
    cmd = [NODE, str(ROOT / "tests" / "chess_dump.cjs"), str(FIX / (name + ".html"))] + ([url] if url else [])
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def fake_engine(**env):
    """A real Stockfish wrapper over the fake UCI process."""
    def popen(cmd, **kw):
        return subprocess.Popen([sys.executable, FAKE], env={**os.environ, **env}, **kw)
    return Stockfish("fake", popen=popen)


class CountingEngine:
    """In-process engine: picks a legal move (seeded), counts searches."""
    def __init__(self, seed=1, fixed=None):
        self.rng, self.fixed, self.searches = random.Random(seed), fixed, 0

    def set_strength(self, elo):
        return elo

    def bestmove(self, fen, ms):
        self.searches += 1
        if self.fixed:
            return self.fixed
        return rules.uci_of(self.rng.choice(sorted(rules.Pos.from_fen(fen).legal(), key=rules.uci_of)))


def wait_for(cond, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


class FakePage:
    """A chess page: the saved fixture's board, a live position, an opponent that answers after a few reads, and
    clicks that must land on two square centres to make a legal move. Raw dicts are what the reader returns."""
    def __init__(self, fixture, url, fen=None, opponent_delay=0.08, seed=7, over_on_mate=True):
        self.base = dump(fixture, url)
        self.url, self.rng, self.delay = url, random.Random(seed), opponent_delay
        self.fen = fen or self.base["fen"]
        self.last = self.base.get("last_move")
        self.pending = 0
        self.mine = self.base["orientation"][0]
        self.over, self.result = False, None
        self.clicks, self.moves_played, self.reads = [], [], 0
        self.lock = threading.Lock()
        self._check_over()

    def _check_over(self):
        st = rules.status(self.fen)
        if st in ("checkmate", "stalemate"):
            self.over, self.result = True, st

    def raw(self):
        with self.lock:
            self.reads += 1
            r = dict(self.base)
            r.update(fen=self.fen, last_move=self.last, over=self.over, result=self.result)
            if self.pending and not self.over:
                if time.monotonic() >= self.pending:
                    self.pending = 0
                    self._opponent()
                    r.update(fen=self.fen, last_move=self.last, over=self.over, result=self.result)
            return r

    def _opponent(self):
        legal = sorted(rules.uci_of(m) for m in rules.Pos.from_fen(self.fen).legal())
        if not legal:
            return
        mv = self.rng.choice(legal)
        self.fen, self.last = rules.apply(self.fen, mv), {"from": mv[:2], "to": mv[2:4]}
        self._check_over()

    def _square_at(self, x, y):
        sq = self.base["squares"]
        return min(sq, key=lambda s: (sq[s]["x"] - x) ** 2 + (sq[s]["y"] - y) ** 2)

    def act(self, actions):
        """The hands: two clicks (or a drag) make a move; a promotion menu click picks the piece."""
        with self.lock:
            pts = []
            for a in actions:
                if a["do"] == "click":
                    pts.append(self._square_at(a["x"], a["y"]))
                elif a["do"] == "drag":
                    pts += [self._square_at(a["x"], a["y"]), self._square_at(a["x2"], a["y2"])]
            self.clicks.append(pts)
            if len(pts) < 2:
                return
            uci = pts[0] + pts[1]
            legal = {rules.uci_of(m) for m in rules.Pos.from_fen(self.fen).legal()}
            cand = uci if uci in legal else uci + "q"
            assert cand in legal, f"illegal click move {uci} on {self.fen}"
            self.fen, self.last = rules.apply(self.fen, cand), {"from": uci[:2], "to": uci[2:4]}
            self.moves_played.append(cand)
            self._check_over()
            self.pending = (time.monotonic() + self.delay) if not self.over else 0

    def observer(self, poll=0.005):
        def read():
            d = cb.board_data(self.raw(), self.url)
            return Obs(cb.digest(d), d)
        return PollObserver(read, poll, poll * 2)


def run_loop(page, decider, spec, limits=None, **kw):
    events, said = [], []
    spec.params.setdefault("settle_ms", 20)
    loop = GoalLoop(spec, page.observer(), decider, page.act, limits or Limits(idle_stop_minutes=0),
                    emit=lambda e, d: events.append((e, d)), say=said.append, poll_s=0.02, **kw)
    t = threading.Thread(target=loop.run, daemon=True)
    t.start()
    return loop, t, events, said


@unittest.skipUnless(NODE, "node not installed")
class EndToEnd(unittest.TestCase):
    def test_play_chess_against_the_computer_until_checkmate(self):
        spec = phrases.parse_goal("play chess against the computer and keep playing")
        self.assertEqual(spec.kind, "chess")
        page = FakePage("chesscom_computer_white", "https://www.chess.com/play/computer",
                        fen="6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")
        eng = CountingEngine(fixed="a1a8")
        loop, t, events, said = run_loop(page, ChessDecider(engine=eng), spec)
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(page.moves_played, ["a1a8"])
        self.assertEqual(loop.state, "done")
        self.assertIn("Game over", loop.end_why)
        self.assertEqual(rules.status(page.fen), "checkmate")
        self.assertEqual(eng.searches, 1)
        self.assertTrue(any(e == "goal" and "a1a8" in d["pill"] for e, d in events))   # the pill showed the decision

    def test_keeps_playing_move_after_move_and_waits_for_the_opponent(self):
        spec = phrases.parse_goal("play chess against the computer and keep playing")
        page = FakePage("chesscom_computer_white", "https://www.chess.com/play/computer", opponent_delay=0.35)
        eng = CountingEngine(seed=3)
        loop, t, events, said = run_loop(page, ChessDecider(engine=eng), spec, Limits(max_cycles=12, idle_stop_minutes=0))
        t.join(20)
        self.assertFalse(t.is_alive())
        self.assertGreaterEqual(len(page.moves_played), 3)                  # more than one move: it kept playing
        self.assertEqual(eng.searches, len(page.moves_played))              # one search per move, none while waiting
        self.assertTrue(loop.end_why in ("cycle limit",) or "Game over" in loop.end_why, loop.end_why)
        pills = [d["pill"] for e, d in events if e == "goal"]
        self.assertTrue(any("Waiting for opponent" in p for p in pills))

    def test_stop_phrase_ends_the_goal_and_no_more_clicks(self):
        spec = phrases.parse_goal("play chess against the computer and keep playing")
        page = FakePage("chesscom_computer_white", "https://www.chess.com/play/computer", opponent_delay=0.06)
        eng = CountingEngine(seed=5)
        events = []
        spec.params["settle_ms"] = 20
        loop = GoalLoop(spec, page.observer(), ChessDecider(engine=eng), page.act, Limits(idle_stop_minutes=0),
                        emit=lambda e, d: events.append((e, d)), poll_s=0.02)
        mgr = GoalManager(lambda e, d: None, lambda sp: loop)
        self.assertEqual(mgr.start(spec), "")
        self.assertTrue(wait_for(lambda: len(page.moves_played) >= 2))
        handled, _ = mgr.handle_phrase("stop")
        self.assertTrue(handled)
        self.assertTrue(wait_for(lambda: not mgr.thread.is_alive(), 1.0))
        n = len(page.moves_played)
        time.sleep(0.2)
        self.assertEqual(len(page.moves_played), n)
        self.assertEqual(loop.state, "stopped")

    def test_pause_and_slower_are_live_commands(self):
        spec = phrases.parse_goal("play chess against the computer and keep playing")
        page = FakePage("chesscom_computer_white", "https://www.chess.com/play/computer", opponent_delay=0.06)
        loop, t, events, said = run_loop(page, ChessDecider(engine=CountingEngine(seed=2)), spec)
        mgr = GoalManager(lambda e, d: None, lambda sp: loop)
        mgr.loop, mgr.thread = loop, t
        self.assertTrue(wait_for(lambda: len(page.moves_played) >= 1))
        mgr.handle_phrase("pause")
        self.assertTrue(wait_for(lambda: loop.state == "paused", 1.0))
        time.sleep(0.1)
        n = len(page.moves_played)
        time.sleep(0.2)
        self.assertEqual(len(page.moves_played), n)                          # nothing while paused
        self.assertIn("slower", mgr.handle_phrase("slower")[1] or "slower")
        self.assertEqual(spec.params.get("pace_scale"), 1.5)
        mgr.handle_phrase("resume")
        self.assertTrue(wait_for(lambda: len(page.moves_played) > n))
        mgr.handle_phrase("stop")
        t.join(2)


@unittest.skipUnless(NODE, "node not installed")
class FairPlay(unittest.TestCase):
    """Every saved page: where the gate says no, the engine is never asked, at any strength, with or without friend_ok."""
    PAGES = {
        "lichess_ai_white": ("https://lichess.org/AbCd1234", True, False),
        "lichess_rated_black": ("https://lichess.org/Zx9Yw8Vu/black", False, False),
        "lichess_casual_human": ("https://lichess.org/Qw3Er4Ty", False, True),   # allowed only with a stated friend
        "lichess_tournament": ("https://lichess.org/AbCd9999", False, False),
        "lichess_puzzle": ("https://lichess.org/training/12345", True, False),
        "chesscom_computer_white": ("https://www.chess.com/play/computer", True, False),
        "chesscom_bot_live": ("https://www.chess.com/game/live/1", None, None),
        "chesscom_live_flipped": ("https://www.chess.com/game/live/12345678", False, True),
    }

    def verdicts(self, name):
        url, _, _ = self.PAGES[name]
        d = cb.board_data(dump(name, url), url)
        out = {}
        for friend in (False, True):
            eng = CountingEngine(seed=1)       # a legal move whatever the position
            dec = ChessDecider(engine=eng, friend_ok=friend).decide(Obs(cb.digest(d), d), GoalSpec("chess", "x"), [])
            out[friend] = (dec, eng.searches, d)
        return out

    def test_refused_pages_never_reach_the_engine(self):
        for name, (url, free, friend_only) in self.PAGES.items():
            if free is None:
                continue
            v = self.verdicts(name)
            d = v[False][2]
            if not d["my_turn"] or d.get("over"):
                continue            # nothing to play either way
            with self.subTest(page=name):
                if free:
                    self.assertEqual(v[False][0].kind, "act")
                elif friend_only:
                    self.assertTrue(v[False][0].refused)
                    self.assertEqual(v[False][1], 0)
                    self.assertEqual(v[True][0].kind, "act")        # the user said friend
                else:
                    for friend in (False, True):                    # rated or tournament: friend claim changes nothing
                        self.assertTrue(v[friend][0].refused, name)
                        self.assertEqual(v[friend][1], 0, name)

    def test_unknown_blank_or_hostile_hints_refuse(self):
        base = cb.board_data(dump("lichess_rated_black", "https://lichess.org/Zx9Yw8Vu/black"),
                             "https://lichess.org/Zx9Yw8Vu/black")
        for hints in ({}, None, {"rated": True, "analysis": False}, {"tournament": True}, {"rated": True, "tournament": True}):
            d = dict(base, hints=hints) if hints is not None else {k: v for k, v in base.items() if k != "hints"}
            for friend in (False, True):
                eng = CountingEngine(fixed="e1g1")
                dec = ChessDecider(engine=eng, friend_ok=friend).decide(Obs("x", d), GoalSpec("chess", "x"), [])
                if hints and (hints.get("rated") or hints.get("tournament")) or not friend:
                    self.assertTrue(dec.refused, (hints, friend))
                    self.assertEqual(eng.searches, 0, (hints, friend))

    def test_lookalike_urls_do_not_unlock_the_gate(self):
        for url in ("https://lichess.org/AbCd1234?next=lichess.org/analysis", "https://evil.example/lichess.org/training/1",
                    "https://www.chess.com/game/live/1#chess.com/play/computer", "https://lichess.org/AbCd1234#lichess.org/training"):
            self.assertFalse(fairplay.check(url, {}).allowed, url)
        for url in ("https://lichess.org/analysis", "https://lichess.org/training/9", "https://www.chess.com/play/computer",
                    "https://www.chess.com/puzzles/rated", "https://www.chess.com/analysis"):
            self.assertTrue(fairplay.check(url, {}).allowed, url)

    def test_friend_claim_cannot_be_set_by_a_live_command_or_the_page(self):
        spec = GoalSpec("chess", "play chess")
        loop = GoalLoop(spec, PollObserver(lambda: Obs("x"), .01, .01), ChessDecider(engine=None), lambda a: None, Limits())
        loop.adjust({"friend_ok": True, "style": "aggressive"})
        self.assertNotIn("friend_ok", spec.params)
        self.assertIsNone(phrases.parse_control("this is a casual game with my friend"))
        # only the starting phrase sets it, and 'rated' in that phrase cancels it
        self.assertTrue(phrases.parse_goal("play chess, a casual game with my friend").params.get("friend_ok"))
        self.assertFalse(phrases.parse_goal("play a rated game of chess with my friend").params.get("friend_ok"))
        self.assertFalse(phrases.parse_goal("play chess").params.get("friend_ok"))

    def test_generic_goals_cannot_play_chess_around_the_gate(self):
        calls = []
        g = GenericDecider(lambda p: calls.append(p) or ({"kind": "act", "summary": "move", "actions": [{"do": "click", "x": 1, "y": 1}]}, None))
        for url in ("https://lichess.org/AbCd1234", "https://www.chess.com/game/live/5"):
            dec = g.decide(Obs("d", {"url": url, "text": "board"}), GoalSpec("generic", "keep playing this game"), [])
            self.assertTrue(dec.refused, url)
        self.assertEqual(calls, [])
        dec = g.decide(Obs("d", {"url": "https://lichess.org/training/1", "text": "board"}), GoalSpec("generic", "x"), [])
        self.assertFalse(dec.refused)                                  # puzzles are allowed everywhere
        from goals.templates import TemplateDecider
        t = TemplateDecider(lambda p: calls.append(p) or ({"kind": "wait", "summary": "x"}, None))
        self.assertTrue(t.decide(Obs("d", {"url": "https://lichess.org/AbCd1234"}), GoalSpec("generic", "x", params={"hint": "game"}), []).refused)

    def test_refusal_ends_the_goal_with_the_reason(self):
        spec = phrases.parse_goal("play chess")
        page = FakePage("lichess_rated_black", "https://lichess.org/Zx9Yw8Vu/black")
        eng = CountingEngine(fixed="e7e5")
        loop, t, events, said = run_loop(page, ChessDecider(engine=eng), spec)
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual((eng.searches, page.moves_played), (0, []))
        self.assertIn("rated", loop.end_why.lower())
        self.assertTrue(any("cheating" in s or "rated" in s.lower() for s in said))


class StopMidThink(unittest.TestCase):
    def obs(self):
        d = {"url": "https://www.chess.com/play/computer", "hints": {"vs_computer": True}, "ok": True, "my_turn": True,
             "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "color": "white",
             "squares": {rules.name(i): {"x": i % 8 * 10, "y": i // 8 * 10} for i in range(64)}}
        return Obs("start", d)

    def loop_with(self, eng):
        acts = []
        ob = PollObserver(lambda: self.obs(), .01, .01)
        loop = GoalLoop(GoalSpec("chess", "play chess"), ob, ChessDecider(engine=eng), acts.append, Limits(idle_stop_minutes=0), poll_s=.02)
        t = threading.Thread(target=loop.run, daemon=True)
        t.start()
        return loop, t, acts

    def test_stop_kills_the_engine_within_200ms(self):
        times = []
        for _ in range(3):                      # best of three: a loaded CI box can stall one run, not all three
            tmp = tempfile.mkdtemp()
            eng = fake_engine(FAKE_UCI_SLOW=os.path.join(tmp, "go"), FAKE_UCI_MOVE="e2e4")
            proc = eng.p
            loop, t, acts = self.loop_with(eng)
            time.sleep(0.5)                                   # deep in a 60 s search
            self.assertIsNone(proc.poll())
            t0 = time.monotonic()
            loop.stop("you said stop")
            t.join(1)
            self.assertTrue(wait_for(lambda: proc.poll() is not None, 1.0))   # the engine process is dead
            times.append(time.monotonic() - t0)
            self.assertFalse(t.is_alive())
            self.assertEqual(acts, [])                         # and nothing was clicked
            self.assertEqual(loop.state, "stopped")
        self.assertLess(min(times), 0.2, f"stop took {times}")

    def test_pause_mid_think_then_resume_restarts_the_engine(self):
        tmp = tempfile.mkdtemp()
        slow = os.path.join(tmp, "go")
        eng = fake_engine(FAKE_UCI_SLOW=slow, FAKE_UCI_MOVE="e2e4")
        first = eng.p
        loop, t, acts = self.loop_with(eng)
        time.sleep(0.4)
        loop.pause()
        self.assertTrue(wait_for(lambda: first.poll() is not None, 0.5))
        self.assertEqual(acts, [])
        open(slow + ".fast", "w").close()                     # the next search answers at once
        loop.resume()
        self.assertTrue(wait_for(lambda: acts, 3.0))
        self.assertEqual([a["do"] for a in acts[0]][:2], ["click", "click"])
        self.assertIsNot(eng.p, first)
        loop.stop()
        t.join(2)
        eng.close()

    def test_abort_is_safe_when_idle_twice_and_after_close(self):
        eng = fake_engine(FAKE_UCI_MOVE="e2e4")
        eng.abort()
        eng.abort()
        self.assertEqual(eng.bestmove("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", 50), "e2e4")   # restarted
        eng.close()


class NoCallWhenNothingChanged(unittest.TestCase):
    def test_unchanged_board_costs_no_search(self):
        eng = CountingEngine(fixed="e2e4")
        d = {"url": "https://www.chess.com/play/computer", "hints": {"vs_computer": True}, "ok": True, "my_turn": False,
             "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 0 1", "color": "white", "squares": {}}
        decides = []

        class Spy(ChessDecider):
            def decide(self, obs, spec, memory):
                decides.append(obs.digest)
                return super().decide(obs, spec, memory)
        ob = PollObserver(lambda: Obs("same", d), .005, .01)
        loop = GoalLoop(GoalSpec("chess", "x"), ob, Spy(engine=eng), lambda a: None, Limits(idle_stop_minutes=0), poll_s=.02)
        t = threading.Thread(target=loop.run, daemon=True)
        t.start()
        time.sleep(0.5)
        loop.stop()
        t.join(1)
        self.assertEqual(len(decides), 1)                     # one look; 100 identical polls cost nothing
        self.assertEqual(eng.searches, 0)

    def test_generic_model_called_once_for_clock_noise(self):
        asks = []
        g = GenericDecider(lambda p: asks.append(p) or ({"kind": "wait", "summary": "ok"}, None))
        for i in range(5):
            g.decide(Obs(f"d{i}", {"url": "https://example.com", "text": f"Inbox\nNothing new\n12:0{i}"}), GoalSpec("generic", "keep sorting"), [])
        self.assertEqual(len(asks), 1)


class Ticker:
    """Something else on the screen changes every so often (a clock, an incoming message)."""
    def __init__(self, every=0.15):
        self.n, self.stop = 0, threading.Event()
        threading.Thread(target=self._run, args=(every,), daemon=True).start()

    def _run(self, every):
        while not self.stop.wait(every):
            self.n += 1


@unittest.skipUnless(NODE, "node not installed")
class ScreenMapping(unittest.TestCase):
    def test_viewport_points_become_screen_clicks_and_promotion_reaches_the_decider(self):
        raw = dump("chesscom_computer_white", "https://www.chess.com/play/computer")
        raw["promotion"] = {"open": False, "choices": {"q": {"x": 135, "y": 535}, "n": {"x": 135, "y": 465}}}
        d = cb.board_data(raw, "https://www.chess.com/play/computer")
        self.assertTrue(d["ok"])
        view = {"x": 100, "y": 80, "scale": 2}
        s = cb.to_screen(d, view)
        for sq in ("a1", "h8", "e4"):
            self.assertEqual(s["squares"][sq]["x"], round(100 + d["squares"][sq]["x"] * 2))
            self.assertEqual(s["squares"][sq]["y"], round(80 + d["squares"][sq]["y"] * 2))
        self.assertEqual(cb.to_screen(d, None)["squares"], d["squares"])          # old extension: unchanged
        self.assertEqual(s["promo"]["q"], {"x": 370, "y": 1150})          # 100 + 135 * 2, 80 + 535 * 2
        self.assertEqual(s["promotion"]["choices"]["n"], s["promo"]["n"])

    def test_dead_extension_waits_and_never_refuses_a_game_it_cannot_see(self):
        d = cb.read_board(lambda: (_ for _ in ()).throw(RuntimeError("the browser did not answer chess")))
        eng = CountingEngine(fixed="e2e4")
        dec = ChessDecider(engine=eng).decide(Obs(cb.digest(d), d), GoalSpec("chess", "x"), [])
        self.assertEqual(dec.kind, "wait")
        self.assertFalse(dec.refused)
        self.assertEqual(eng.searches, 0)


class SettleCap(unittest.TestCase):
    def test_a_page_that_never_goes_still_does_not_hold_the_loop(self):
        n = [0]

        def read():
            n[0] += 1
            return Obs(str(n[0]))                 # changes on every look, like a video
        t0 = time.monotonic()
        PollObserver(read, .01, .02).settle(400)
        self.assertLess(time.monotonic() - t0, 3.0)


class CostCaps(unittest.TestCase):
    def test_loop_stops_at_the_cap_and_never_overspends(self):
        meter = CostMeter(paid=True)            # unknown price: 0.01 per call, deliberately high
        asks = []

        def ask(p):
            asks.append(p)
            return {"kind": "act", "summary": f"step {len(asks)}", "actions": [{"do": "scroll", "dy": len(asks)}]}, None
        tick = Ticker()

        def read():                       # the screen keeps changing, so every cycle has something to decide on
            return Obs(f"d{tick.n}", {"text": f"line {tick.n}"})
        dec = GenericDecider(ask, meter, max_cost=0.03)
        loop = GoalLoop(GoalSpec("generic", "keep scrolling", params={"settle_ms": 20}), PollObserver(read, .01, .02), dec,
                        lambda a: None, Limits(max_cost=0.03, idle_stop_minutes=0), meter, poll_s=.01)
        t = threading.Thread(target=loop.run, daemon=True)
        t.start()
        t.join(10)
        tick.stop.set()
        self.assertFalse(t.is_alive())
        self.assertLessEqual(meter.total, 0.03 + 1e-9)
        self.assertLessEqual(len(asks), 3)
        self.assertIn("cost", loop.end_why.lower())

    def test_free_local_model_has_no_cap_and_chess_is_free(self):
        lim = Limits.from_config({"goal_max_cost": 1.0}, paid=False)
        self.assertEqual(lim.max_cost, 0.0)
        self.assertEqual(Limits.from_config({"goal_max_cost": 1.0}, paid=True).max_cost, 1.0)
        self.assertEqual(CostMeter(paid=False).add({"prompt_tokens": 10**6}), 0.0)

    def test_cycle_and_time_limits_end_the_goal(self):
        page_calls, tick = [], Ticker()
        ob = PollObserver(lambda: Obs(str(tick.n)), .01, .02)

        class Acts:
            def decide(self, obs, spec, memory):
                page_calls.append(1)
                return Decision("act", "tick", [{"do": "scroll"}])
        loop = GoalLoop(GoalSpec("generic", "x", params={"settle_ms": 20}), ob, Acts(), lambda a: None,
                        Limits(max_cycles=4, idle_stop_minutes=0), poll_s=.01)
        loop.run()
        tick.stop.set()
        self.assertEqual(loop.end_why, "cycle limit")
        self.assertEqual(loop.cycle, 4)
        clock = [0.0]
        lim = Limits(max_minutes=1, idle_stop_minutes=0, clock=lambda: clock[0])
        self.assertTrue(lim.check(0, 0))
        clock[0] = 61
        self.assertFalse(lim.check(0, 0))
        self.assertEqual(lim.why, "time limit")


class WindowsPaths(unittest.TestCase):
    WIN_PATH = r"C:\Users\Some One\AppData\Local\nimbus\media-tools\stockfish\17\stockfish.exe"

    def test_engine_start_has_no_console_window_and_keeps_a_path_with_spaces(self):
        seen = {}

        class P:
            def __init__(self, cmd, **kw):
                seen["cmd"], seen["kw"] = cmd, kw
                self.out = []
                self.stdin = self

            def write(self, s):
                for l in s.splitlines():
                    self.out.append({"uci": "uciok", "isready": "readyok"}.get(l, ""))

            def flush(self):
                pass

            @property
            def stdout(self):
                while self.out:
                    l = self.out.pop(0)
                    if l:
                        yield l + "\n"
        fake_os = types.SimpleNamespace(name="nt")
        with mock.patch("goals.engine.os", fake_os), mock.patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
            Stockfish(self.WIN_PATH, popen=P)
        self.assertEqual(seen["cmd"], [self.WIN_PATH])
        self.assertEqual(seen["kw"].get("creationflags"), 0x08000000)

    def test_stockfish_tool_names_and_release_pick(self):
        import media_tools, video
        with mock.patch.object(video, "WIN", True):
            importlib.reload(media_tools)
            try:
                self.assertEqual(media_tools.TOOLS["stockfish"], "stockfish.exe")
                assets = [{"name": "stockfish-ubuntu-x86-64-avx2.tar", "browser_download_url": "u1", "size": 1},
                          {"name": "stockfish-windows-x86-64-avx2.zip", "browser_download_url": "u2", "size": 2, "digest": "sha256:ab"}]
                with mock.patch.object(media_tools, "metadata", lambda url: {"assets": assets}), \
                        mock.patch("platform.machine", lambda: "AMD64"):
                    self.assertEqual(media_tools.release("stockfish")[0][0], "u2")
            finally:
                pass
        importlib.reload(media_tools)

    def test_lichess_token_file_is_usable_where_posix_modes_do_not_exist(self):
        from goals import lichess
        d = tempfile.mkdtemp()
        path = os.path.join(d, "nimbus", "lichess-token")
        lichess.save_token(path, "lip_abc")
        os.chmod(path, 0o644)
        fake = types.SimpleNamespace(name="nt", stat=os.stat, chmod=os.chmod, makedirs=os.makedirs, path=os.path,
                                     open=os.open, fdopen=os.fdopen, O_WRONLY=os.O_WRONLY, O_CREAT=os.O_CREAT, O_TRUNC=os.O_TRUNC)
        with mock.patch("goals.lichess.os", fake):
            self.assertEqual(lichess.load_token(path), "lip_abc")      # modes mean nothing on NTFS: not refused
        self.assertEqual(lichess.load_token(path), "lip_abc")          # posix: tightened, then read
        assert_mode(self, path, 0, mask=0o077)


if __name__ == "__main__":
    unittest.main()
