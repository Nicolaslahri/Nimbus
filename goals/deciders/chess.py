"""Chess decider: read the position the extension gives, check fair play, ask the engine, click two squares.

obs.data: {url, hints{vs_computer,puzzle,analysis,rated}, fen, my_turn, over, squares{'e2':{x,y},...}}. The extension
reader (extension/readers) builds it; vision fallback and SAN replay are not here yet (see the design notes)."""
from __future__ import annotations

from ..events import Decision, GoalSpec, Obs
from .. import fairplay, registry

BASE_MS = 400
PACE = {"fast": 0.5, "normal": 1.0, "slow": 2.0}


class ChessDecider:
    def __init__(self, engine=None, friend_ok: bool = False, **_) -> None:
        self.engine, self.friend_ok = engine, friend_ok

    def decide(self, obs: Obs, spec: GoalSpec, memory) -> Decision:
        d = obs.data
        v = fairplay.check(d.get("url", ""), d.get("hints"), self.friend_ok or bool(spec.params.get("friend_ok")))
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
        p = spec.params
        elo = self.engine.set_strength(p.get("elo"))
        ms = int(BASE_MS * float(p.get("pace_scale", 1.0)))
        uci = self.engine.bestmove(fen, ms)
        if len(uci) < 4:
            return Decision("done", "No legal move: game over")
        sq = d.get("squares") or {}
        a, b = sq.get(uci[:2]), sq.get(uci[2:4])
        if not a or not b:
            return Decision("wait", f"Cannot find squares for {uci}")
        actions = [{"do": "click", "x": a["x"], "y": a["y"]}, {"do": "click", "x": b["x"], "y": b["y"]}]
        if p.get("human"):
            actions.insert(1, {"do": "wait", "ms": 600})
        tag = f"engine ~{elo}" if elo else "engine"
        return Decision("act", f"{uci} ({tag}, {ms / 1000:.1f} s)", actions)


registry.register("chess", lambda **env: ChessDecider(**env))
