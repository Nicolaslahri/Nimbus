"""Stockfish over UCI as a separate process (GPL: never linked, only run). Installed on request via media_tools."""
from __future__ import annotations

import re
import subprocess
from typing import Callable


class Stockfish:
    def __init__(self, path: str, popen: Callable = subprocess.Popen) -> None:
        self.p = popen([path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.elo_min, self.elo_max = 1320, 3190   # replaced by what the engine reports
        self._send("uci")
        for line in self._until("uciok"):
            m = re.match(r"option name UCI_Elo type spin default \d+ min (\d+) max (\d+)", line)
            if m:
                self.elo_min, self.elo_max = int(m.group(1)), int(m.group(2))
        self._ready()

    def _send(self, line: str) -> None:
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()

    def _until(self, word: str):
        for line in self.p.stdout:
            line = line.strip()
            yield line
            if line.startswith(word):
                return
        raise RuntimeError("engine closed")

    def _ready(self) -> None:
        self._send("isready")
        for _ in self._until("readyok"):
            pass

    def set_strength(self, elo: int | None) -> int | None:
        """Clamp to the engine's own range. Below its minimum: Skill Level 0-5 and a very short search."""
        if not elo:
            self._send("setoption name UCI_LimitStrength value false")
            return None
        if elo < self.elo_min:
            self._send("setoption name UCI_LimitStrength value false")
            self._send(f"setoption name Skill Level value {max(0, min(5, (elo - 400) // 200))}")
            return self.elo_min
        elo = min(elo, self.elo_max)
        self._send("setoption name UCI_LimitStrength value true")
        self._send(f"setoption name UCI_Elo value {elo}")
        return elo

    def bestmove(self, fen: str, movetime_ms: int = 400, moves: list[str] | None = None) -> str:
        self._send(f"position fen {fen}" + (f" moves {' '.join(moves)}" if moves else ""))
        self._send(f"go movetime {int(movetime_ms)}")
        for line in self._until("bestmove"):
            if line.startswith("bestmove"):
                mv = line.split()[1]
                return "" if mv in ("(none)", "0000") else mv
        return ""

    def close(self) -> None:
        try:
            self._send("quit")
            self.p.wait(timeout=2)
        except Exception:  # noqa: BLE001
            self.p.kill()
