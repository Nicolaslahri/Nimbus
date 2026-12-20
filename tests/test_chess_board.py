import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import shutil
import subprocess
import unittest

from goals import chess_board as cb
from goals import fairplay
from goals.deciders.chess import ChessDecider
from goals.events import GoalSpec, Obs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures", "chess")
NODE = shutil.which("node")


def dump(name, url=None):
    cmd = [NODE, os.path.join(ROOT, "tests", "chess_dump.cjs"), os.path.join(FIX, name + ".html")]
    if url:
        cmd.append(url)
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


class FakeEngine:
    def __init__(self, move="e1g1"):
        self.move, self.fens = move, []

    def set_strength(self, elo):
        return elo

    def bestmove(self, fen, ms):
        self.fens.append(fen)
        return self.move


class Validation(unittest.TestCase):
    def test_good_fen(self):
        self.assertEqual(cb.fen_problems("r1bqkbnr/1ppp1ppp/p1n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 4"), [])

    def test_bad_fens(self):
        self.assertEqual(cb.fen_problems(None), ["no_fen"])
        self.assertIn("kings", cb.fen_problems("8/8/8/8/8/8/8/8 w - - 0 1"))
        self.assertIn("pawn_on_back_rank", cb.fen_problems("P3k3/8/8/8/8/8/8/4K3 w - - 0 1"))
        self.assertIn("row_width", cb.fen_problems("rnbqkbnr/ppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"))
        self.assertIn("side", cb.fen_problems("4k3/8/8/8/8/8/8/4K3 x - - 0 1"))
        self.assertIn("ep", cb.fen_problems("4k3/8/8/8/8/8/8/4K3 w - e5 0 1"))

    def test_square_centres(self):
        w = cb.square_centres({"x": 0, "y": 0, "w": 800, "h": 800}, "white")
        b = cb.square_centres({"x": 0, "y": 0, "w": 800, "h": 800}, "black")
        self.assertEqual(w["a1"], {"x": 50.0, "y": 750.0})
        self.assertEqual(b["a1"], {"x": 750.0, "y": 50.0})

    def test_not_ok_raw_keeps_reason(self):
        d = cb.board_data({"ok": False, "reason": "no board on this page"})
        self.assertFalse(d["ok"])
        self.assertEqual(d["why"], "no board on this page")
        self.assertFalse(cb.board_data(None)["ok"])

    def test_variant_and_dragging_wait(self):
        raw = {"ok": True, "variant": "atomic", "fen": "4k3/8/8/8/8/8/8/4K3 w - - 0 1"}
        self.assertIn("variant", cb.board_data(raw)["why"])
        raw = {"ok": True, "fen": "4k3/8/8/8/8/8/8/4K3 w - - 0 1", "uncertain": ["dragging"], "squares": {"a1": {"x": 1, "y": 1}}}
        d = cb.board_data(raw)
        self.assertFalse(d["ok"])
        self.assertFalse(d["my_turn"])

    def test_read_board_survives_extension_failure(self):
        def boom():
            raise RuntimeError("no tab")
        d = cb.read_board(boom)
        self.assertFalse(d["ok"])
        self.assertIn("no tab", d["why"])

    def test_digest_ignores_clocks(self):
        a = {"fen": "x", "last_move": {"from": "e2", "to": "e4"}, "my_turn": True, "clocks": {"white": 10}}
        b = dict(a, clocks={"white": 9})
        self.assertEqual(cb.digest(a), cb.digest(b))
        self.assertNotEqual(cb.digest(a), cb.digest(dict(a, fen="y")))
        self.assertNotEqual(cb.digest(a), cb.digest(dict(a, over=True)))

    def test_promotion_actions(self):
        d = {"promotion": {"open": True, "choices": {"q": {"x": 5, "y": 6}, "n": {"x": 7, "y": 8}}}}
        self.assertEqual(cb.promotion_actions(d, "a7a8n")[-1], {"do": "click", "x": 7, "y": 8})
        self.assertEqual(cb.promotion_actions(d, "a7a8")[-1], {"do": "click", "x": 5, "y": 6})   # dialog open: queen
        self.assertEqual(cb.promotion_actions({}, "e2e4"), [])


@unittest.skipUnless(NODE, "node not installed")
class FromFixtures(unittest.TestCase):
    def data(self, name, url=None):
        return cb.board_data(dump(name, url))

    def test_computer_game_is_playable_end_to_end(self):
        d = self.data("chesscom_computer_white", "https://www.chess.com/play/computer")
        self.assertTrue(d["ok"])
        self.assertTrue(d["my_turn"])
        self.assertEqual(d["my_color"], "white")
        eng = FakeEngine("e1g1")
        dec = ChessDecider(engine=eng).decide(Obs(cb.digest(d), d), GoalSpec("chess", "play chess"), None)
        self.assertEqual(dec.kind, "act")
        self.assertEqual(eng.fens, [d["fen"]])
        self.assertEqual([a["do"] for a in dec.actions], ["click", "click"])
        sq = d["squares"]
        self.assertEqual((dec.actions[0]["x"], dec.actions[0]["y"]), (sq["e1"]["x"], sq["e1"]["y"]))
        self.assertEqual((dec.actions[1]["x"], dec.actions[1]["y"]), (sq["g1"]["x"], sq["g1"]["y"]))

    def test_lichess_stockfish_game_allowed_not_my_turn_waits(self):
        d = self.data("lichess_ai_white", "https://lichess.org/AbCd1234")
        self.assertTrue(fairplay.check(d["url"], d["hints"]).allowed)
        d = self.data("lichess_rated_black", "https://lichess.org/Zx9Yw8Vu/black")
        self.assertEqual(d["my_color"], "black")
        self.assertTrue(d["my_turn"])           # black to move after 1.e4, user is black

    def test_rated_human_game_is_refused_even_with_friend_claim(self):
        d = self.data("lichess_rated_black", "https://lichess.org/Zx9Yw8Vu/black")
        eng = FakeEngine("e7e5")
        for friend in (False, True):
            dec = ChessDecider(engine=eng, friend_ok=friend).decide(Obs(cb.digest(d), d), GoalSpec("chess", "x"), None)
            self.assertEqual(dec.kind, "done")
            self.assertTrue(dec.refused)
        self.assertEqual(eng.fens, [])           # the engine was never asked

    def test_unknown_human_game_refused_unless_friend_stated(self):
        d = self.data("lichess_casual_human", "https://lichess.org/Qw3Er4Ty")
        eng = FakeEngine("e1g1")
        dec = ChessDecider(engine=eng).decide(Obs(cb.digest(d), d), GoalSpec("chess", "x"), None)
        self.assertTrue(dec.refused)
        self.assertEqual(eng.fens, [])
        dec = ChessDecider(engine=eng, friend_ok=True).decide(Obs(cb.digest(d), d), GoalSpec("chess", "x"), None)
        self.assertEqual(dec.kind, "act")

    def test_chesscom_live_game_is_not_assumed_computer(self):
        d = self.data("chesscom_live_flipped", "https://www.chess.com/game/live/12345678")
        self.assertFalse(fairplay.check(d["url"], d["hints"]).allowed)
        self.assertTrue(d["my_turn"])

    def test_tournament_is_rated(self):
        d = self.data("lichess_tournament", "https://lichess.org/Tourn001")
        self.assertFalse(fairplay.check(d["url"], d["hints"], friend_ok=True).allowed)

    def test_spectator_never_my_turn(self):
        d = self.data("lichess_spectator", "https://lichess.org/Spect001")
        self.assertFalse(d["my_turn"])
        self.assertEqual(d["why"], "not your game")

    def test_over_game_ends(self):
        d = self.data("chesscom_over", "https://www.chess.com/play/computer")
        self.assertTrue(d["over"])
        self.assertEqual(d["result"], "1-0")
        dec = ChessDecider(engine=FakeEngine()).decide(Obs(cb.digest(d), d), GoalSpec("chess", "x"), None)
        self.assertEqual(dec.summary, "Game over")

    def test_unknown_side_to_move_waits(self):
        d = self.data("chesscom_promo", "https://www.chess.com/play/computer")
        self.assertFalse(d["ok"])
        self.assertFalse(d["my_turn"])
        dec = ChessDecider(engine=FakeEngine()).decide(Obs(cb.digest(d), d), GoalSpec("chess", "x"), None)
        self.assertEqual(dec.kind, "wait")

    def test_promotion_dialog_clicks(self):
        raw = dump("chesscom_promo_open", "https://www.chess.com/play/computer")
        self.assertEqual(cb.promotion_actions(cb.board_data(raw), "a7a8q")[-1], {"do": "click", "x": 135, "y": 535})

    def test_other_page_is_not_ok(self):
        d = cb.board_data(dump("lichess_ai_white", "https://example.com/x"))
        self.assertFalse(d["ok"])

    def test_digest_changes_with_the_opponents_move(self):
        a = self.data("lichess_ai_white", "https://lichess.org/AbCd1234")
        b = self.data("lichess_start", "https://lichess.org/Start001")
        self.assertNotEqual(cb.digest(a), cb.digest(b))
        self.assertEqual(cb.digest(a), cb.digest(self.data("lichess_ai_white", "https://lichess.org/AbCd1234")))


@unittest.skipUnless(NODE, "node not installed")
class NodeSuite(unittest.TestCase):
    def test_reader_node_tests(self):
        p = subprocess.run([NODE, os.path.join(ROOT, "tests", "chess_reader.cjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("tests passed", p.stdout)


if __name__ == "__main__":
    unittest.main()
