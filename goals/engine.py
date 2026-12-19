"""Stockfish over UCI as a separate process (GPL: never linked, only run). Installed on request via media_tools."""
from __future__ import annotations

import os
import re
import subprocess
import threading
from typing import Callable


_UNSET = object()


class EngineAborted(RuntimeError):
    """The search was cut short by abort() (the user said stop or pause). Not an engine fault."""


class Stockfish:
    def __init__(self, path: str, popen: Callable = subprocess.Popen) -> None:
        self.path, self._popen = path, popen
        self.elo_min, self.elo_max = 1320, 3190   # replaced by what the engine reports
        self._aborted = False
        self._lock = threading.Lock()
        self._elo = _UNSET
        self._start()

    def _start(self) -> None:
        # No console window on Windows: a visible one would steal focus from the board mid-game.
        flags = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
        self.p = self._popen([self.path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, bufsize=1, **flags)
        self._aborted = False
        self._send("uci")
        for line in self._until("uciok"):
            m = re.match(r"option name UCI_Elo type spin default \d+ min (\d+) max (\d+)", line)
            if m:
                self.elo_min, self.elo_max = int(m.group(1)), int(m.group(2))
        self._ready()
        if self._elo is not _UNSET:          # a restart keeps the strength the user chose
            self.set_strength(self._elo)

    def abort(self) -> None:
        """Kill the engine process now, from any thread. A search in progress raises EngineAborted; the next call
        starts a fresh process. Killing is deliberate: it frees the CPU at once and cannot wait on a long search."""
        with self._lock:
            self._aborted = True
            try:
                self.p.kill()
            except Exception:  # noqa: BLE001
                pass

    def _ensure(self) -> None:
        poll = getattr(self.p, "poll", None)
        if self._aborted or (poll is not None and poll() is not None):
            try:
                self.p.stdout.close()
            except Exception:  # noqa: BLE001
                pass
            self._start()

    def _send(self, line: str) -> None:
        try:
            self.p.stdin.write(line + "\n")
            self.p.stdin.flush()
        except (OSError, ValueError):
            if self._aborted:
                raise EngineAborted() from None
            raise RuntimeError("engine closed") from None

    def _until(self, word: str):
        try:
            for line in self.p.stdout:
                line = line.strip()
                yield line
                if line.startswith(word):
                    return
        except ValueError:      # reading a closed pipe
            pass
        if self._aborted:
            raise EngineAborted()
        raise RuntimeError("engine closed")

    def _ready(self) -> None:
        self._send("isready")
        for _ in self._until("readyok"):
            pass

    def set_strength(self, elo: int | None) -> int | None:
        """Clamp to the engine's own range. Below its minimum: Skill Level 0-5 and a very short search."""
        self._elo = elo
        self._ensure()
        if not elo:
            self._send("setoption name UCI_LimitStrength value false")
            self._send("setoption name Skill Level value 20")
            return None
        if elo < self.elo_min:
            self._send("setoption name UCI_LimitStrength value false")
            self._send(f"setoption name Skill Level value {max(0, min(5, (elo - 400) // 200))}")
            return self.elo_min
        elo = min(elo, self.elo_max)
        self._send("setoption name Skill Level value 20")
        self._send("setoption name UCI_LimitStrength value true")
        self._send(f"setoption name UCI_Elo value {elo}")
        return elo

    def bestmove(self, fen: str, movetime_ms: int = 400, moves: list[str] | None = None) -> str:
        self._ensure()
        self._send(f"position fen {fen}" + (f" moves {' '.join(moves)}" if moves else ""))
        self._send(f"go movetime {int(movetime_ms)}")
        for line in self._until("bestmove"):
            if line.startswith("bestmove"):
                mv = line.split()[1]
                return "" if mv in ("(none)", "0000") else mv
        return ""

    def candidates(self, fen: str, movetime_ms: int = 400, n: int = 4) -> list[tuple[str, int]]:
        """Top n moves as (uci, centipawns for the side to move), best first. Mate scores become +-100000."""
        self._ensure()
        self._send(f"setoption name MultiPV value {n}")
        self._send(f"position fen {fen}")
        self._send(f"go movetime {int(movetime_ms)}")
        best: dict[int, tuple[int, str, int]] = {}
        for line in self._until("bestmove"):
            m = re.search(r"depth (\d+) .*?multipv (\d+) score (cp|mate) (-?\d+).* pv (\S+)", line)
            if line.startswith("info") and m:
                d, k, kind, v, mv = int(m[1]), int(m[2]), m[3], int(m[4]), m[5]
                if k not in best or d >= best[k][0]:
                    best[k] = (d, mv, v if kind == "cp" else (100000 - abs(v)) * (1 if v > 0 else -1))
        self._send("setoption name MultiPV value 1")
        return [(mv, sc) for _, (_, mv, sc) in sorted(best.items())]

    def new_game(self) -> None:
        self._send("ucinewgame")
        self._ready()

    def close(self) -> None:
        try:
            self._send("quit")
            self.p.wait(timeout=2)
        except Exception:  # noqa: BLE001
            self.p.kill()


def find_stockfish() -> str | None:
    """Path of a usable Stockfish: the one installed through media_tools, else one on PATH. None when missing."""
    import shutil
    try:
        import media_tools
        p = media_tools.installed("stockfish")
        if p:
            return str(p)
    except Exception:  # noqa: BLE001
        pass
    return shutil.which("stockfish")
