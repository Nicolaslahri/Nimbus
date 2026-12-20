import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import json
import os
import stat
import tempfile
import threading
import time
import unittest
import urllib.error

from goals import chessrules as rules, lichess as L
from goals.events import GoalSpec, Obs
from goals.limits import Limits
from goals.observe import PushObserver


class Resp:
    def __init__(self, body=b"", lines=None):
        self.body, self.lines = body, lines

    def read(self):
        return self.body

    def __iter__(self):
        return iter(self.lines or [])

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeNet:
    """Records requests; replies from a queue of Resp or HTTP status codes."""
    def __init__(self, replies):
        self.replies, self.reqs = list(replies), []

    def __call__(self, req, timeout=0):
        self.reqs.append(req)
        r = self.replies.pop(0)
        if isinstance(r, int):
            raise urllib.error.HTTPError(req.full_url, r, "x", {}, io.BytesIO(b'{"error":"nope"}'))
        return r


def J(o):
    return Resp(json.dumps(o).encode())


def ndjson(*evs):
    out = []
    for e in evs:
        out += [json.dumps(e).encode() + b"\n", b"\n"]
    return Resp(lines=out)


FULL = {"type": "gameFull", "id": "abcd1234", "rated": False, "initialFen": "startpos",
        "white": {"id": "me", "name": "me"}, "black": {"id": "ai", "name": "Lichess AI", "aiLevel": 3},
        "state": {"type": "gameState", "moves": "", "status": "started", "wtime": 1, "btime": 1}}


class FakeEngine:
    """First legal move, or a fixed one."""
    def __init__(self, fixed=""):
        self.calls, self.fixed = [], fixed

    def set_strength(self, elo):
        return elo

    def bestmove(self, fen, ms, moves=None):
        self.calls.append(fen)
        return self.fixed or sorted(rules.legal_moves(fen))[0]


class TokenTests(unittest.TestCase):
    def test_saved_0600_and_tightened(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "sub", "tok")
        L.save_token(p, " lip_abc \n")
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        os.chmod(p, 0o644)
        self.assertEqual(L.load_token(p), "lip_abc")
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(L.load_token(os.path.join(d, "none")), "")
        with self.assertRaises(ValueError):
            L.save_token(p, "  ")


class ClientTests(unittest.TestCase):
    def test_challenge_ai(self):
        net = FakeNet([J({"id": "abcd1234", "player": "black"})])
        c = L.Lichess("tok", net)
        r = c.challenge_ai(12, 300, 2, "white")
        q = net.reqs[0]
        self.assertTrue(q.full_url.endswith("/api/challenge/ai"))
        self.assertEqual(q.get_header("Authorization"), "Bearer tok")
        self.assertIn("Nimbus", q.get_header("User-agent"))
        body = q.data.decode()
        self.assertIn("level=8", body)           # clamped
        self.assertIn("clock.limit=300", body)
        self.assertEqual(r["player"], "black")

    def test_429_backs_off_a_minute_then_retries(self):
        naps = []
        c = L.Lichess("t", FakeNet([429, J({"ok": True})]), sleep=naps.append)
        self.assertEqual(c.call("POST", "/x"), {"ok": True})
        self.assertEqual(naps, [60.0])
        c2 = L.Lichess("t", FakeNet([429, 429]), sleep=naps.append)
        with self.assertRaises(L.LichessError):
            c2.call("POST", "/x")

    def test_bad_token_message(self):
        with self.assertRaises(L.LichessError) as e:
            L.Lichess("t", FakeNet([401])).call("GET", "/api/account")
        self.assertIn("board:play", str(e.exception))

    def test_move_validates_uci(self):
        net = FakeNet([J({"ok": True})])
        c = L.Lichess("t", net)
        with self.assertRaises(L.LichessError):
            c.move("g", "e2; rm")
        c.move("abcd1234", "e7e8q")
        self.assertTrue(net.reqs[0].full_url.endswith("/api/board/game/abcd1234/move/e7e8q"))

    def test_friend_needs_stated_condition_and_is_unrated(self):
        net = FakeNet([J({"challenge": {}})])
        c = L.Lichess("t", net)
        with self.assertRaises(L.LichessError):
            c.challenge_friend("bob")
        with self.assertRaises(L.LichessError):
            c.challenge_friend("bob/../x", friend_ok=True)
        self.assertEqual(net.reqs, [])
        c.challenge_friend("bob", friend_ok=True)
        self.assertIn("rated=false", net.reqs[0].data.decode())

    def test_stream_skips_keepalive(self):
        c = L.Lichess("t", FakeNet([ndjson({"type": "gameFull"}, {"type": "gameState"})]))
        self.assertEqual([e["type"] for e in c.game_stream("g")], ["gameFull", "gameState"])


class StateTests(unittest.TestCase):
    def test_turns_and_colour(self):
        self.assertEqual(L.side_to_move(L.START_FEN, 0), "white")
        self.assertEqual(L.side_to_move(L.START_FEN, 3), "black")
        self.assertEqual(L.side_to_move("8/8/8/8/8/8/8/k1K5 b - - 0 1", 0), "black")
        self.assertEqual(L.my_color(FULL), "white")
        self.assertEqual(L.my_color({"white": {"aiLevel": 1}, "black": {"id": "x"}}), "black")
        self.assertEqual(L.my_color({"white": {"id": "Bob"}, "black": {"id": "me"}}, "me"), "black")

    def test_hints(self):
        self.assertEqual(L.hints_of(FULL, "white"), {"vs_computer": True, "rated": False})
        human = {"rated": True, "white": {"id": "me"}, "black": {"id": "bob"}}
        self.assertEqual(L.hints_of(human, "white"), {"vs_computer": False, "rated": True})
        bot = {"rated": True, "white": {"id": "me"}, "black": {"id": "b", "title": "BOT"}}
        self.assertTrue(L.hints_of(bot, "white")["vs_computer"])

    def test_game_obs(self):
        o = L.game_obs("g", FULL, {"moves": "e2e4", "status": "started"}, "white")
        self.assertFalse(o.data["my_turn"])
        o2 = L.game_obs("g", FULL, {"moves": "e2e4 e7e5", "status": "started"}, "white")
        self.assertTrue(o2.data["my_turn"])
        self.assertNotEqual(o.digest, o2.digest)
        o3 = L.game_obs("g", FULL, {"moves": "e2e4", "status": "mate", "winner": "white"}, "white")
        self.assertTrue(o3.data["over"])
        self.assertFalse(o3.data["my_turn"])


class DeciderTests(unittest.TestCase):
    def dec(self, full=FULL, moves="", status="started", friend=False, fixed="", **spec):
        eng = FakeEngine(fixed)
        o = L.game_obs("abcd1234", full, {"moves": moves, "status": status, "winner": "white" if status == "mate" else ""}, "white")
        r = L.LichessDecider(eng, friend).decide(o, GoalSpec("chess", params=spec), [])
        return r, eng

    def test_ai_game_plays_via_api_from_current_fen(self):
        r, eng = self.dec(moves="")
        self.assertEqual(r.kind, "act")
        self.assertEqual(r.actions, [{"do": "lichess_move", "game": "abcd1234", "uci": "a2a3"}])
        self.assertEqual(eng.calls[0], L.START_FEN)
        r2, eng2 = self.dec(moves="e2e4 e7e5")
        self.assertEqual(r2.kind, "act")
        self.assertIn("4p3/4P3", eng2.calls[0])        # the replayed position, not the start

    def test_promotion_keeps_fifth_char(self):
        full = {**FULL, "initialFen": "8/P6k/8/8/8/8/8/K7 w - - 0 1"}
        r, _ = self.dec(full, fixed="a7a8n")
        self.assertEqual(r.actions[-1]["uci"], "a7a8n")

    def test_human_style_keeps_a_think_pause(self):
        r, _ = self.dec(human=True)
        self.assertEqual([a["do"] for a in r.actions], ["wait", "lichess_move"])

    def test_waits_on_opponent(self):
        r, eng = self.dec(moves="e2e4")
        self.assertEqual(r.kind, "wait")
        self.assertEqual(eng.calls, [])

    def test_rated_human_refused_even_with_friend(self):
        human = {**FULL, "rated": True, "black": {"id": "bob", "name": "bob"}}
        r, eng = self.dec(human, friend=True)
        self.assertTrue(r.refused)
        self.assertEqual(eng.calls, [])

    def test_unknown_human_refused_friend_allowed(self):
        human = {**FULL, "black": {"id": "bob", "name": "bob"}}
        self.assertTrue(self.dec(human)[0].refused)
        r, _ = self.dec(human, friend=True)
        self.assertEqual(r.kind, "act")

    def test_game_over_summary(self):
        r, _ = self.dec(moves="f2f3 e7e5 g2g4 d8h4", status="mate")
        self.assertEqual(r.kind, "done")
        self.assertIn("white wins", r.summary)

    def test_unreadable_moves_wait(self):
        r, eng = self.dec(moves="e2e5")
        self.assertEqual(r.kind, "wait")
        self.assertEqual(eng.calls, [])

    def test_empty_obs_waits(self):
        r = L.LichessDecider(FakeEngine()).decide(Obs("", {}), GoalSpec("chess"), [])
        self.assertEqual(r.kind, "wait")


class EndToEnd(unittest.TestCase):
    def test_full_game_loop_against_ai(self):
        st = lambda mv, **k: {"type": "gameState", "moves": mv, "status": "started", **k}
        net = FakeNet([J({"id": "me"}), None, J({"ok": True}), J({"ok": True})])

        def lines():   # the next server event arrives only after our move was posted, like a real opponent
            def moved(n):
                end = time.time() + 5
                while sum("/move/" in r.full_url for r in net.reqs) < n and time.time() < end:
                    time.sleep(0.01)
            yield json.dumps(FULL).encode() + b"\n"
            moved(1)
            yield json.dumps(st("e2e4 e7e5")).encode() + b"\n"
            moved(2)
            yield json.dumps(st("e2e4 e7e5 g1f3", status="resign", winner="white")).encode() + b"\n"
        net.replies[1] = Resp(lines=lines())
        c = L.Lichess("t", net, sleep=lambda s: None)
        events, said = [], []
        loop = L.make_loop(GoalSpec("chess", params={"settle_ms": 10}), c, FakeEngine(), Limits(idle_stop_minutes=0),
                           lambda e, d: events.append((e, d)), said.append, game=("abcd1234", "white"))
        self.assertNotIsInstance(loop, str)
        t = threading.Thread(target=loop.run, daemon=True)
        t.start()
        t.join(15)
        self.assertFalse(t.is_alive())
        moves = [r.full_url for r in net.reqs if "/move/" in r.full_url]
        self.assertEqual(len(moves), 2)
        self.assertTrue(moves[0].endswith("/move/a2a3"))
        self.assertIn("Game over", loop.last_pill)

    def test_no_engine_and_failed_start(self):
        self.assertIsInstance(L.make_loop(GoalSpec("chess"), L.Lichess("t", FakeNet([])), None, None, None, None, game=("g", "")), str)
        net = FakeNet([401])
        r = L.make_loop(GoalSpec("chess", params={"lichess": {"mode": "ai", "level": 2}}), L.Lichess("t", net), FakeEngine(),
                        Limits(), lambda e, d: None, lambda s: None)
        self.assertIsInstance(r, str)
        self.assertIn("board:play", r)

    def test_friend_start_refused_without_condition(self):
        r = L.start_game(L.Lichess("t", FakeNet([])), {"mode": "friend", "opponent": "bob"}, friend_ok=False)
        self.assertIsInstance(r, str)

    def test_friend_start_waits_for_game_start(self):
        net = FakeNet([J({"challenge": {}}), J({"id": "me"}),
                       ndjson({"type": "challenge"}, {"type": "gameStart", "game": {"gameId": "zzzz9999", "color": "black"}})])
        self.assertEqual(L.start_game(L.Lichess("t", net), {"mode": "friend", "opponent": "bob"}, True), ("zzzz9999", "black"))


class WatcherTests(unittest.TestCase):
    def test_reconnects_then_gives_up(self):
        errs = []
        net = FakeNet([500, 500, 500])
        w = L.GameWatcher(L.Lichess("t", net), "g", PushObserver(), retries=1, on_error=errs.append, sleep=lambda s: None)
        w.run()
        self.assertEqual(errs, ["Lost the Lichess game stream."])

    def test_bad_token_stops_immediately(self):
        errs = []
        w = L.GameWatcher(L.Lichess("t", FakeNet([401])), "g", PushObserver(), on_error=errs.append, sleep=lambda s: None)
        w.run()
        self.assertEqual(len(errs), 1)


class PhraseTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(L.parse_lichess("play lichess against the AI at level 5"), {"mode": "ai", "level": 5})
        self.assertEqual(L.parse_lichess("challenge bob on lichess"), {"mode": "friend", "opponent": "bob"})
        self.assertIsNone(L.parse_lichess("play chess"))


class ActorTests(unittest.TestCase):
    def test_retry_once_then_report(self):
        errs = []
        net = FakeNet([400, 400])
        L.make_actor(L.Lichess("t", net), errs.append)([{"do": "lichess_move", "game": "g", "uci": "e2e4"}])
        self.assertEqual(len(net.reqs), 2)
        self.assertEqual(len(errs), 1)


if __name__ == "__main__":
    unittest.main()
