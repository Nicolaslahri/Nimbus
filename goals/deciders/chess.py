"""Chess decider: read the position the extension gives, check fair play, ask the engine, play the move on the board.

obs.data from the extension reader (extension/readers builds it; vision fallback and SAN replay are not here yet):
  url, hints{vs_computer,puzzle,analysis,rated}, fen, my_turn, over, color ('white'|'black', optional),
  squares{'e2':{x,y},...}            screen centre of every square (the reader already accounts for a flipped board), or
  board{x,y,w,h} + orientation       board rectangle and which colour is at the bottom; squares are computed here,
  promo{'q':{x,y},...}               promotion menu buttons when the page shows them (optional).

Every engine move is checked against the rules for the FEN we read, so a misread board waits instead of clicking."""
from __future__ import annotations

import random

from ..events import Decision, GoalSpec, Obs
from .. import chessrules as rules, fairplay, registry
from ..engine import EngineAborted

BASE_MS = 400
AGGRESSIVE_MARGIN = 80      # centipawns the aggressive style may give up to get a check, capture or promotion
HUMAN_MARGIN = 25           # and the human style, to avoid the engine's one perfect line every time
BONUS = {"check": 40, "capture": 30, "promo": 60}
MATE = 90000


def squares_from_board(board: dict, orientation: str = "white") -> dict:
    """Square centres from the board rectangle. White at the bottom: a1 bottom-left; black at the bottom: h8 bottom-left."""
    x, y, w, h = (float(board[k]) for k in ("x", "y", "w", "h"))
    out = {}
    for i in range(64):
        f, r = i % 8, 7 - i // 8                     # file 0..7 (a..h), rank 0..7 (1..8)
        col, row = (f, 7 - r) if orientation != "black" else (7 - f, r)
        out[rules.name(i)] = {"x": round(x + (col + .5) * w / 8), "y": round(y + (row + .5) * h / 8)}
    return out


def choose(fen: str, cands: list[tuple[str, int]], style: str | None, human: bool, rng) -> str:
    """Pick among the engine's top moves. Default: the best. Aggressive: forcing moves within a margin of the best.
    Human: sometimes a near-best alternative. A winning mate is always taken."""
    if not cands:
        return ""
    top = cands[0][1]
    if top >= MATE:
        return cands[0][0]
    if style == "aggressive":
        near = [c for c in cands if c[1] >= top - AGGRESSIVE_MARGIN]
        def score(c):
            d = rules.describe(fen, c[0])
            return c[1] + sum(v for k, v in BONUS.items() if d[k])
        return max(near, key=score)[0]
    if human and len(cands) > 1 and rng.random() < .25:
        near = [c for c in cands if c[1] >= top - HUMAN_MARGIN]
        return rng.choice(near)[0]
    return cands[0][0]


class ChessDecider:
    reobserve_after_act = True     # the loop looks again after our move: the reply or the end of the game is news
    def __init__(self, engine=None, friend_ok: bool = False, rng=None, **_) -> None:
        self.engine, self.friend_ok = engine, friend_ok
        self.rng = rng or random.Random()
        self._last: tuple[str, str] | None = None     # (fen, move) of the last act: same position again means it missed
        self._flip = False

    def cancel(self) -> None:
        """Stop stands over thinking: kill a running search at once (the next decide starts the engine again)."""
        if self.engine is not None and hasattr(self.engine, "abort"):
            self.engine.abort()

    def close(self) -> None:
        if self.engine is not None and hasattr(self.engine, "close"):
            self.engine.close()

    def decide(self, obs: Obs, spec: GoalSpec, memory) -> Decision:
        d = obs.data
        p = spec.params
        if d.get("ok") is False:     # the reader found no usable board: nothing to play, nothing to judge yet
            return Decision("wait", (d.get("why") or "No chess board in view")[:70])
        v = fairplay.check(d.get("url", ""), d.get("hints"), self.friend_ok or bool(p.get("friend_ok")))
        if not v.allowed:
            return Decision("done", f"Refused: {v.mode.replace('_', ' ')}", refused=True, reason=v.reason)
        if d.get("over"):
            return Decision("done", "Game over")
        if not d.get("my_turn"):
            return Decision("wait", "Waiting for opponent")
        if self.engine is None:
            return Decision("done", "No engine: ask me to install Stockfish")
        fen = d.get("fen")
        if not fen:
            return Decision("wait", "Cannot read the board yet")
        try:
            pos = rules.Pos.from_fen(fen)
            legal = {rules.uci_of(m) for m in pos.legal()}
        except rules.FenError:
            return Decision("wait", "Board read looks wrong, trying again")
        color = str(d.get("color") or "")[:1].lower()
        if color in ("w", "b") and (color == "w") != pos.white:
            return Decision("wait", "Waiting for opponent")
        if not legal:
            return Decision("done", "Checkmate" if pos.in_check() else "Stalemate")

        ms = int(p.get("think_ms") or BASE_MS * float(p.get("pace_scale", 1.0)))
        style, human = p.get("style"), bool(p.get("human"))
        try:
            elo = self.engine.set_strength(p.get("elo"))
            if (style == "aggressive" or human) and hasattr(self.engine, "candidates"):
                uci = choose(fen, self.engine.candidates(fen, ms, 4), style, human, self.rng)
            else:
                uci = self.engine.bestmove(fen, ms)
        except EngineAborted:
            return Decision("wait", "Stopped thinking")
        except RuntimeError:
            return Decision("done", "The chess engine stopped working")
        if not uci:
            return Decision("done", "No move from the engine")
        if uci not in legal:
            return Decision("wait", f"Engine move {uci} does not fit the board I read")

        sq = d.get("squares") or (squares_from_board(d["board"], d.get("orientation") or d.get("color") or "white")
                                  if d.get("board") else {})
        a, b = sq.get(uci[:2]), sq.get(uci[2:4])
        if not a or not b:
            return Decision("wait", f"Cannot find squares for {uci}")

        missed = self._last == (fen, uci)
        self._last = (fen, uci)
        self._flip = (not self._flip) if missed else False
        drag = (p.get("move_mode") == "drag") != self._flip       # a missed move is retried the other way
        jit = (lambda v: v + self.rng.randint(-6, 6)) if human else (lambda v: v)
        pa, pb = {"x": jit(a["x"]), "y": jit(a["y"])}, {"x": jit(b["x"]), "y": jit(b["y"])}
        actions: list[dict] = []
        if human:
            actions.append({"do": "wait", "ms": self.rng.randint(300, 900)})   # a person does not move instantly
        if missed:
            actions.append({"do": "key", "keys": "escape"})       # drop a half-made selection first
        if drag:
            actions.append({"do": "drag", "x": pa["x"], "y": pa["y"], "x2": pb["x"], "y2": pb["y"]})
        else:
            actions += [{"do": "click", **pa}, {"do": "click", **pb}]
        note = ""
        if len(uci) == 5:
            actions.append({"do": "wait", "ms": 350})
            menu = (d.get("promo") or {}).get(uci[4])
            if menu:
                actions.append({"do": "click", "x": menu["x"], "y": menu["y"]})
            else:
                actions.append({"do": "click", **pb})            # the queen sits on the promotion square in the menu
                if uci[4] != "q":
                    note = ", queen: promotion menu not read"
        tag = f"engine ~{elo}" if elo else "engine"
        if style:
            tag += f", {style}"
        return Decision("act", f"{uci} ({tag}, {ms / 1000:.1f} s{note})", actions)


registry.register("chess", lambda **env: ChessDecider(**env))
