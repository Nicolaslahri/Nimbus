"""Minimal chess rules: parse a FEN, list legal moves, apply one. Used to check the engine's move against what we read
off the page, so a misread board never turns into a click. Pure Python; python-chess is not needed.

Squares are 0..63 with a8 = 0 (FEN order). Moves are UCI strings: e2e4, e7e8q, e1g1 for castling."""
from __future__ import annotations

FILES = "abcdefgh"
START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
KN = ((-2, -1), (-2, 1), (-1, -2), (-1, 2), (1, -2), (1, 2), (2, -1), (2, 1))
KG = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))
DIAG, ORTH = ((-1, -1), (-1, 1), (1, -1), (1, 1)), ((-1, 0), (1, 0), (0, -1), (0, 1))


class FenError(ValueError):
    pass


def name(i: int) -> str:
    return FILES[i % 8] + str(8 - i // 8)


def index(s: str) -> int:
    return (8 - int(s[1])) * 8 + FILES.index(s[0])


class Pos:
    def __init__(self, board, white, castle, ep, half=0, full=1):
        self.board, self.white, self.castle, self.ep, self.half, self.full = board, white, castle, ep, half, full

    @classmethod
    def from_fen(cls, fen: str) -> "Pos":
        try:
            f = fen.split()
            rows = f[0].split("/")
            if len(rows) != 8:
                raise FenError("need 8 ranks")
            board: list[str] = []
            for r in rows:
                n = 0
                for c in r:
                    if c.isdigit():
                        board += ["."] * int(c); n += int(c)
                    elif c in "pnbrqkPNBRQK":
                        board.append(c); n += 1
                    else:
                        raise FenError("bad piece " + c)
                if n != 8:
                    raise FenError("bad rank width")
            if board.count("K") != 1 or board.count("k") != 1:
                raise FenError("need one king each")
            white = f[1] == "w" if len(f) > 1 else True
            castle = f[2] if len(f) > 2 and f[2] != "-" else ""
            ep = index(f[3]) if len(f) > 3 and f[3] != "-" else None
            return cls(board, white, castle, ep, int(f[4]) if len(f) > 4 else 0, int(f[5]) if len(f) > 5 else 1)
        except FenError:
            raise
        except (IndexError, ValueError, AttributeError) as e:
            raise FenError(f"bad FEN: {e}") from None

    def fen(self) -> str:
        out = []
        for r in range(8):
            row, n = "", 0
            for c in self.board[r * 8:r * 8 + 8]:
                if c == ".":
                    n += 1
                else:
                    row += (str(n) if n else "") + c; n = 0
            out.append(row + (str(n) if n else ""))
        return (f"{'/'.join(out)} {'w' if self.white else 'b'} {self.castle or '-'} "
                f"{name(self.ep) if self.ep is not None else '-'} {self.half} {self.full}")

    def own(self, c: str) -> bool:
        return c != "." and c.isupper() == self.white

    def attacked(self, sq: int, by_white: bool) -> bool:
        b, r, f = self.board, sq // 8, sq % 8
        def at(rr, ff):
            return b[rr * 8 + ff] if 0 <= rr < 8 and 0 <= ff < 8 else None
        pawn = "P" if by_white else "p"
        pr = r + 1 if by_white else r - 1          # a white pawn attacks upward, so it sits one rank below (higher index)
        if at(pr, f - 1) == pawn or at(pr, f + 1) == pawn:
            return True
        n, k = ("N", "K") if by_white else ("n", "k")
        if any(at(r + dr, f + df) == n for dr, df in KN) or any(at(r + dr, f + df) == k for dr, df in KG):
            return True
        for dirs, kinds in ((DIAG, "BQ"), (ORTH, "RQ")):
            for dr, df in dirs:
                rr, ff = r + dr, f + df
                while (c := at(rr, ff)) == ".":
                    rr, ff = rr + dr, ff + df
                if c and c != "." and c.upper() in kinds and c.isupper() == by_white:
                    return True
        return False

    def in_check(self, white: bool | None = None) -> bool:
        w = self.white if white is None else white
        return self.attacked(self.board.index("K" if w else "k"), not w)

    def _pseudo(self):
        b, w = self.board, self.white
        for i, c in enumerate(b):
            if not self.own(c):
                continue
            r, f, p = i // 8, i % 8, c.upper()
            if p == "P":
                step, start, last = (-1, 6, 0) if w else (1, 1, 7)
                nr = r + step
                if 0 <= nr < 8 and b[nr * 8 + f] == ".":
                    yield from self._pawn(i, nr * 8 + f, nr == last)
                    if r == start and b[(r + 2 * step) * 8 + f] == ".":
                        yield i, (r + 2 * step) * 8 + f, ""
                for df in (-1, 1):
                    if 0 <= f + df < 8 and 0 <= nr < 8:
                        t = nr * 8 + f + df
                        if (b[t] != "." and not self.own(b[t])) or t == self.ep:
                            yield from self._pawn(i, t, nr == last)
            elif p in "NK":
                for dr, df in (KN if p == "N" else KG):
                    rr, ff = r + dr, f + df
                    if 0 <= rr < 8 and 0 <= ff < 8 and not self.own(b[rr * 8 + ff]):
                        yield i, rr * 8 + ff, ""
                if p == "K":
                    yield from self._castles(i)
            else:
                for dr, df in (DIAG if p == "B" else ORTH if p == "R" else DIAG + ORTH):
                    rr, ff = r + dr, f + df
                    while 0 <= rr < 8 and 0 <= ff < 8:
                        t = rr * 8 + ff
                        if self.own(b[t]):
                            break
                        yield i, t, ""
                        if b[t] != ".":
                            break
                        rr, ff = rr + dr, ff + df

    @staticmethod
    def _pawn(a, t, promo):
        if promo:
            for p in "qrbn":
                yield a, t, p
        else:
            yield a, t, ""

    def _castles(self, i):
        w = self.white
        home = 60 if w else 4
        if i != home or self.in_check():
            return
        b = self.board
        rook = "R" if w else "r"
        for right, rsq, between, path, dest in (("K" if w else "k", home + 3, (home + 1, home + 2), (home + 1, home + 2), home + 2),
                                                ("Q" if w else "q", home - 4, (home - 1, home - 2, home - 3), (home - 1, home - 2), home - 2)):
            if (right in self.castle and b[rsq] == rook and all(b[s] == "." for s in between)
                    and not any(self.attacked(s, not w) for s in path)):
                yield i, dest, ""

    def make(self, m) -> "Pos":
        a, t, promo = m
        b = list(self.board)
        c, cap = b[a], b[t]
        b[a] = "."
        ep = None
        if c.upper() == "P":
            if t == self.ep:
                b[t + (8 if self.white else -8)] = "."
            if abs(t - a) == 16:
                ep = (a + t) // 2
        if c.upper() == "K" and abs(t - a) == 2:
            rf, rt = (a + 3, a + 1) if t > a else (a - 4, a - 1)
            b[rt], b[rf] = b[rf], "."
        b[t] = (promo.upper() if self.white else promo) if promo else c
        castle = self.castle
        for sq, rights in ((60, "KQ"), (4, "kq"), (63, "K"), (56, "Q"), (7, "k"), (0, "q")):
            if a == sq or t == sq:
                castle = "".join(x for x in castle if x not in rights)
        return Pos(b, not self.white, castle, ep, 0 if c.upper() == "P" or cap != "." else self.half + 1,
                   self.full + (0 if self.white else 1))

    def legal(self):
        for m in self._pseudo():
            if not self.make(m).in_check(self.white):
                yield m


def uci_of(m) -> str:
    return name(m[0]) + name(m[1]) + m[2]


def legal_moves(fen: str) -> set[str]:
    return {uci_of(m) for m in Pos.from_fen(fen).legal()}


def is_legal(fen: str, uci: str) -> bool:
    return uci in legal_moves(fen)


def apply(fen: str, uci: str) -> str:
    p = Pos.from_fen(fen)
    for m in p.legal():
        if uci_of(m) == uci:
            return p.make(m).fen()
    raise FenError("illegal move " + uci)


def status(fen: str) -> str:
    """'ok', 'check', 'checkmate', 'stalemate' for the side to move."""
    p = Pos.from_fen(fen)
    has = any(True for _ in p.legal())
    if not has:
        return "checkmate" if p.in_check() else "stalemate"
    return "check" if p.in_check() else "ok"


def describe(fen: str, uci: str) -> dict:
    """What the move does: capture, check, promotion, castle. Used to rank moves for a playing style."""
    p = Pos.from_fen(fen)
    a, t = index(uci[:2]), index(uci[2:4])
    mover = p.board[a]
    capture = p.board[t] != "." or (mover.upper() == "P" and t == p.ep)
    after = apply(fen, uci)
    return {"capture": capture, "check": Pos.from_fen(after).in_check(), "promo": uci[4:5],
            "castle": mover.upper() == "K" and abs(t - a) == 2, "piece": mover.upper(),
            "advance": mover.upper() == "P"}
