import random
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from goals import chessrules as rules
from goals.deciders.chess import ChessDecider, choose, squares_from_board
from goals.engine import Stockfish
from goals.events import GoalSpec, Obs

COMP = "https://www.chess.com/play/computer"


def perft(p, d):
    return 1 if d == 0 else sum(perft(p.make(m), d - 1) for m in p.legal())


class RulesTests(unittest.TestCase):
    def test_perft(self):
        self.assertEqual(perft(rules.Pos.from_fen(rules.START_FEN), 3), 8902)
        kiwi = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1"
        self.assertEqual(perft(rules.Pos.from_fen(kiwi), 2), 2039)
        self.assertEqual(perft(rules.Pos.from_fen("8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1"), 3), 2812)

    def test_fen_roundtrip_and_errors(self):
        self.assertEqual(rules.Pos.from_fen(rules.START_FEN).fen(), rules.START_FEN)
        for bad in ("", "f", "8/8/8/8/8/8/8 w - - 0 1", "8/8/8/8/8/8/8/8 w - - 0 1", "9/8/8/8/8/8/8/8 w"):
            with self.assertRaises(rules.FenError):
                rules.Pos.from_fen(bad)

    def test_legality(self):
        self.assertTrue(rules.is_legal(rules.START_FEN, "e2e4"))
        self.assertFalse(rules.is_legal(rules.START_FEN, "e2e5"))
        self.assertFalse(rules.is_legal(rules.START_FEN, "e7e5"))      # not your piece
        self.assertEqual(len(rules.legal_moves(rules.START_FEN)), 20)

    def test_castling_promotion_ep(self):
        self.assertIn("e1g1", rules.legal_moves("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"))
        self.assertIn("e1c1", rules.legal_moves("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"))
        self.assertNotIn("e1g1", rules.legal_moves("r3k2r/8/8/8/8/8/5r2/R3K2R w KQkq - 0 1"))   # through an attacked square
        promos = {m for m in rules.legal_moves("8/P6k/8/8/8/8/8/K7 w - - 0 1") if m.startswith("a7a8")}
        self.assertEqual(promos, {"a7a8q", "a7a8r", "a7a8b", "a7a8n"})
        self.assertIn("e5d6", rules.legal_moves("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1"))

    def test_apply_and_status(self):
        self.assertIn(" b ", rules.apply(rules.START_FEN, "e2e4"))
        self.assertEqual(rules.status("rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"), "checkmate")
        self.assertEqual(rules.status("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1"), "stalemate")
        with self.assertRaises(rules.FenError):
            rules.apply(rules.START_FEN, "e2e5")

    def test_describe(self):
        d = rules.describe("4k3/8/8/8/8/8/4R3/4K3 w - - 0 1", "e2e7")
        self.assertTrue(d["check"])
        self.assertFalse(d["capture"])


class FakeEngine:
    def __init__(self, move="e2e4", cands=None):
        self.move, self.cands, self.calls = move, cands, []

    def set_strength(self, elo):
        self.calls.append(("elo", elo))
        return elo

    def bestmove(self, fen, ms, moves=None):
        self.calls.append(("ms", ms))
        return self.move

    def candidates(self, fen, ms, n=4):
        return self.cands or [(self.move, 0)]


BOARD = {"x": 0, "y": 0, "w": 800, "h": 800}


def spec(**p):
    return GoalSpec("chess", params=p)


def dec(engine, params=None, **data):
    data.setdefault("url", COMP)
    data.setdefault("fen", rules.START_FEN)
    data.setdefault("my_turn", True)
    data.setdefault("board", BOARD)
    return ChessDecider(engine, rng=random.Random(1)).decide(Obs("d", data), spec(**(params or {})), [])


class OrientationTests(unittest.TestCase):
    def test_white_bottom(self):
        s = squares_from_board(BOARD, "white")
        self.assertEqual(s["a1"], {"x": 50, "y": 750})
        self.assertEqual(s["h8"], {"x": 750, "y": 50})

    def test_black_bottom(self):
        s = squares_from_board(BOARD, "black")
        self.assertEqual(s["h8"], {"x": 50, "y": 750})
        self.assertEqual(s["a1"], {"x": 750, "y": 50})

    def test_decider_uses_orientation(self):
        r = dec(FakeEngine("e7e5"), fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1", orientation="black")
        # black at the bottom: rank 8 is the bottom row, so e7 is col 3, row 6 => x=350, y=650
        self.assertEqual(r.actions[0], {"do": "click", "x": 350, "y": 650})


class DeciderTests(unittest.TestCase):
    def test_click_from_then_to(self):
        r = dec(FakeEngine())
        self.assertEqual(r.kind, "act")
        self.assertEqual(r.actions, [{"do": "click", "x": 450, "y": 650}, {"do": "click", "x": 450, "y": 450}])

    def test_drag_mode(self):
        r = dec(FakeEngine(), {"move_mode": "drag"})
        self.assertEqual(r.actions, [{"do": "drag", "x": 450, "y": 650, "x2": 450, "y2": 450}])

    def test_illegal_engine_move_waits(self):
        r = dec(FakeEngine("e2e5"))
        self.assertEqual(r.kind, "wait")
        self.assertEqual(r.actions, [])

    def test_bad_fen_waits(self):
        self.assertEqual(dec(FakeEngine(), fen="garbage").kind, "wait")

    def test_wrong_turn_for_my_colour(self):
        self.assertEqual(dec(FakeEngine(), color="black").kind, "wait")

    def test_checkmate_and_stalemate_end(self):
        self.assertEqual(dec(FakeEngine(), fen="rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3").summary, "Checkmate")
        self.assertEqual(dec(FakeEngine(), fen="7k/5Q2/6K1/8/8/8/8/8 b - - 0 1").summary, "Stalemate")

    def test_think_time_and_pace(self):
        e = FakeEngine()
        dec(e, {"pace_scale": 2.0})
        self.assertIn(("ms", 800), e.calls)
        e = FakeEngine()
        dec(e, {"think_ms": 150, "elo": 1500})
        self.assertIn(("ms", 150), e.calls)
        self.assertIn(("elo", 1500), e.calls)

    def test_promotion_with_menu(self):
        r = dec(FakeEngine("a7a8n"), fen="8/P6k/8/8/8/8/8/K7 w - - 0 1", promo={"n": {"x": 1, "y": 2}})
        self.assertEqual(r.actions[-1], {"do": "click", "x": 1, "y": 2})
        self.assertEqual(len(r.actions), 4)

    def test_promotion_queen_without_menu_reclicks_square(self):
        r = dec(FakeEngine("a7a8q"), fen="8/P6k/8/8/8/8/8/K7 w - - 0 1")
        self.assertEqual(r.actions[-1], r.actions[1])
        self.assertNotIn("queen:", r.summary)

    def test_underpromotion_without_menu_says_queen(self):
        r = dec(FakeEngine("a7a8r"), fen="8/P6k/8/8/8/8/8/K7 w - - 0 1")
        self.assertIn("queen", r.summary)

    def test_castling_is_king_to_g1(self):
        r = dec(FakeEngine("e1g1"), fen="r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1")
        self.assertEqual(r.actions[0], {"do": "click", "x": 450, "y": 750})
        self.assertEqual(r.actions[1], {"do": "click", "x": 650, "y": 750})

    def test_missed_move_is_retried_the_other_way(self):
        d = ChessDecider(FakeEngine(), rng=random.Random(1))
        o = Obs("d", dict(url=COMP, fen=rules.START_FEN, my_turn=True, board=BOARD))
        first = d.decide(o, spec(), [])
        again = d.decide(o, spec(), [])
        self.assertEqual(first.actions[0]["do"], "click")
        self.assertEqual([a["do"] for a in again.actions], ["key", "drag"])
        third = d.decide(o, spec(), [])
        self.assertEqual(third.actions[1]["do"], "click")

    def test_human_mode_waits_and_jitters_within_square(self):
        r = dec(FakeEngine(), {"human": True})
        self.assertEqual(r.actions[0]["do"], "wait")
        c = [a for a in r.actions if a["do"] == "click"]
        self.assertTrue(abs(c[0]["x"] - 450) <= 6 and abs(c[0]["y"] - 650) <= 6)


class FairPlayTests(unittest.TestCase):
    def test_rated_human_game_refused_with_reason(self):
        e = FakeEngine()
        r = dec(e, url="https://lichess.org/AbCdEfGh", hints={"rated": True})
        self.assertTrue(r.refused)
        self.assertIn("cheating", r.reason)
        self.assertEqual(r.actions, [])
        self.assertEqual(e.calls, [])          # the engine is never even asked

    def test_unknown_human_game_refused(self):
        self.assertTrue(dec(FakeEngine(), url="https://www.chess.com/game/live/123").refused)

    def test_friend_game_allowed_when_stated_and_not_rated(self):
        d = ChessDecider(FakeEngine(), friend_ok=True)
        o = Obs("d", dict(url="https://www.chess.com/game/live/123", fen=rules.START_FEN, my_turn=True, board=BOARD))
        self.assertEqual(d.decide(o, spec(), []).kind, "act")
        o.data["hints"] = {"rated": True}
        self.assertTrue(d.decide(o, spec(), []).refused)

    def test_bots_puzzles_analysis_allowed(self):
        for url in (COMP, "https://lichess.org/training", "https://lichess.org/analysis"):
            self.assertEqual(dec(FakeEngine(), url=url).kind, "act", url)


class StyleTests(unittest.TestCase):
    FEN = "rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"

    def test_best_by_default(self):
        self.assertEqual(choose(self.FEN, [("g1f3", 30), ("e4d5", 10)], None, False, random.Random(0)), "g1f3")

    def test_aggressive_takes_capture_within_margin(self):
        self.assertEqual(choose(self.FEN, [("g1f3", 30), ("e4d5", 10)], "aggressive", False, random.Random(0)), "e4d5")

    def test_aggressive_does_not_throw_the_game(self):
        self.assertEqual(choose(self.FEN, [("g1f3", 300), ("e4d5", 10)], "aggressive", False, random.Random(0)), "g1f3")

    def test_mate_always_taken(self):
        self.assertEqual(choose(self.FEN, [("g1f3", 99990), ("e4d5", 99000)], "aggressive", True, random.Random(0)), "g1f3")

    def test_human_only_picks_near_best(self):
        picks = {choose(self.FEN, [("g1f3", 30), ("e4d5", 20), ("a2a3", -200)], None, True, random.Random(i)) for i in range(60)}
        self.assertEqual(picks, {"g1f3", "e4d5"})

    def test_decider_aggressive_uses_candidates(self):
        r = dec(FakeEngine(cands=[("g1f3", 30), ("e4d5", 10)]), {"style": "aggressive"}, fen=self.FEN)
        self.assertIn("e4d5", r.summary)
        self.assertIn("aggressive", r.summary)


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
                self.out += ["info depth 8 multipv 1 score cp 12 nodes 5 pv e2e4 e7e5",
                             "info depth 9 multipv 1 score cp 30 nodes 9 pv g1f3 d7d5",
                             "info depth 9 multipv 2 score cp 10 nodes 9 pv e2e4 e7e5",
                             "info depth 9 multipv 3 score mate 3 nodes 9 pv d2d4",
                             "bestmove g1f3 ponder d7d5"]

    def flush(self):
        pass

    @property
    def stdout(self):
        while self.out:
            yield self.out.pop(0) + "\n"


class EngineTests(unittest.TestCase):
    def test_candidates_parse_best_depth_and_reset_multipv(self):
        p = FakeProc()
        e = Stockfish("sf", popen=lambda *a, **k: p)
        c = e.candidates("fen", 100, 3)
        self.assertEqual(c[0], ("g1f3", 30))
        self.assertEqual(c[1], ("e2e4", 10))
        self.assertEqual(c[2][0], "d2d4")
        self.assertGreater(c[2][1], 90000)
        self.assertIn("setoption name MultiPV value 3", p.sent)
        self.assertEqual(p.sent[-1], "setoption name MultiPV value 1")

    def test_full_strength_resets_skill(self):
        p = FakeProc()
        e = Stockfish("sf", popen=lambda *a, **k: p)
        e.set_strength(800)
        e.set_strength(None)
        self.assertEqual(p.sent[-1], "setoption name Skill Level value 20")


class InstallTests(unittest.TestCase):
    def test_stockfish_is_an_approved_tool(self):
        import media_tools
        self.assertIn("stockfish", media_tools.TOOLS)

    def test_unpack_takes_only_the_binary(self):
        import media_tools
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            src = t / "src"; src.mkdir()
            (src / "stockfish-ubuntu-x86-64-avx2").write_bytes(b"\0" * 1_100_000)
            (src / "Copying.txt").write_text("gpl", encoding="utf-8")
            (src / "README.md").write_text("x", encoding="utf-8")
            arc = t / "stockfish-ubuntu-x86-64-avx2.tar"
            with tarfile.open(arc, "w") as tf:
                for f in src.iterdir():
                    tf.add(f, arcname="stockfish/" + f.name)
            out = t / "out"; out.mkdir()
            media_tools.unpack_stockfish(arc, out)
            self.assertEqual([f.name for f in out.iterdir()], [media_tools.TOOLS["stockfish"]])
            self.assertFalse(arc.exists())

    def test_release_picks_platform_asset(self):
        import media_tools
        data = {"assets": [{"name": "stockfish-ubuntu-x86-64-avx2.tar", "browser_download_url": "https://x/a.tar", "size": 9, "digest": "sha256:ab"},
                           {"name": "stockfish-windows-x86-64-avx2.zip", "browser_download_url": "https://x/a.zip", "size": 8, "digest": "sha256:cd"}]}
        with mock.patch.object(media_tools, "metadata", return_value=data), \
             mock.patch.object(media_tools.video, "WIN", False), \
             mock.patch.object(media_tools.platform, "machine", return_value="x86_64"), \
             mock.patch.object(media_tools.Path, "read_text", return_value="flags : sse avx2 popcnt"), \
             mock.patch.object(media_tools.sys, "platform", "linux"):
            self.assertEqual(media_tools.release("stockfish")[0][1], "stockfish-ubuntu-x86-64-avx2.tar")


if __name__ == "__main__":
    unittest.main()
