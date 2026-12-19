"""Lichess Board API route for chess goals: a cleaner path than reading and clicking the web board.

Used only for games against Lichess AI (or a bot) and for a casual friend challenge the user stated is agreed.
The token is created by the user on lichess.org (scopes board:play and challenge:write) and stored chmod 600;
Nimbus never types it anywhere else. Shapes follow the lichess-org/api OpenAPI spec (gameFull / gameState NDJSON,
POST /api/challenge/ai, POST /api/board/game/{id}/move/{uci}); nothing here was run against the live service.

Reuses ChessDecider (fair play, rules check, strength, style, pace): the stream's move list is replayed into the current
FEN, the decider picks a move as if to click two squares, and the wrapper turns that into one `lichess_move` action
carrying the engine's exact UCI (promotions included)."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Iterable

from . import chessrules as rules
from .deciders.chess import ChessDecider
from .events import Decision, GoalSpec, Obs
from .observe import PushObserver, digest_of

BASE = "https://lichess.org"
UA = "Nimbus-assistant/1.0 (desktop voice assistant; github.com/nimbus)"
START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
LIVE = ("created", "started")
BACKOFF_429 = 60.0
NOT_NEEDED_SCOPES = "Create a token at lichess.org/account/oauth/token with board:play and challenge:write."


class LichessError(Exception):
    def __init__(self, msg: str, status: int = 0) -> None:
        super().__init__(msg)
        self.status = status


# ---- token store
def save_token(path: str, token: str) -> None:
    """Write the token with mode 0600 (created that way, never briefly world-readable)."""
    token = (token or "").strip()
    if not token:
        raise ValueError("empty token")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    os.chmod(path, 0o600)   # also tightens a pre-existing file


def load_token(path: str) -> str:
    """Return the token, or '' when missing. A file others can read is tightened first; on failure it is refused."""
    try:
        st = os.stat(path)
    except OSError:
        return ""
    if os.name == "posix" and st.st_mode & 0o077:
        try:
            os.chmod(path, 0o600)
        except OSError:
            return ""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


# ---- HTTP client
class Lichess:
    """Minimal Board API client. One request at a time (lock), a User-Agent, and a one-minute back-off on 429.
    `opener(req, timeout)` and `sleep(seconds)` are injectable for tests."""

    def __init__(self, token: str, opener: Callable | None = None, sleep: Callable[[float], None] = time.sleep,
                 base: str = BASE) -> None:
        self.token, self.base = token, base.rstrip("/")
        self.opener = opener or urllib.request.urlopen
        self.sleep = sleep
        self._lock = threading.Lock()
        self._me: dict | None = None

    def _req(self, method: str, path: str, form: dict | None = None) -> urllib.request.Request:
        data = urllib.parse.urlencode(form).encode() if form is not None else (b"" if method == "POST" else None)
        r = urllib.request.Request(self.base + path, data=data, method=method)
        r.add_header("Authorization", "Bearer " + self.token)
        r.add_header("User-Agent", UA)
        if method == "POST":
            r.add_header("Content-Type", "application/x-www-form-urlencoded")
        return r

    def _open(self, req: urllib.request.Request, timeout: float):
        try:
            return self.opener(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            msg = ""
            try:
                msg = json.loads(e.read().decode("utf-8", "replace")).get("error", "")
            except Exception:  # noqa: BLE001
                pass
            if e.code in (401, 403):
                raise LichessError(f"Lichess refused the token ({e.code}). {NOT_NEEDED_SCOPES}", e.code) from None
            raise LichessError(msg or f"Lichess error {e.code}", e.code) from None
        except urllib.error.URLError as e:
            raise LichessError(f"Cannot reach Lichess: {e.reason}") from None

    def call(self, method: str, path: str, form: dict | None = None, timeout: float = 15) -> dict:
        """One JSON request. 429 -> wait a minute and try once more; a second 429 raises."""
        with self._lock:
            for attempt in (0, 1):
                try:
                    with self._open(self._req(method, path, form), timeout) as r:
                        body = r.read().decode("utf-8", "replace")
                    return json.loads(body) if body.strip() else {}
                except LichessError as e:
                    if e.status == 429 and attempt == 0:
                        self.sleep(BACKOFF_429)
                        continue
                    raise
        return {}

    def stream(self, path: str, timeout: float = 30) -> Iterable[dict]:
        """Yield the JSON objects of an NDJSON stream; keep-alive blank lines are skipped. Ends when the server closes."""
        with self._open(self._req("GET", path), timeout) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else str(raw).strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    continue

    # ---- endpoints
    def account(self) -> dict:
        if self._me is None:
            self._me = self.call("GET", "/api/account")
        return self._me

    def challenge_ai(self, level: int, limit: int = 600, increment: int = 0, color: str = "random") -> dict:
        """Start a game against Lichess AI. Returns {id, player ('white'|'black'), ...}."""
        form = {"level": max(1, min(8, int(level))), "clock.limit": int(limit), "clock.increment": int(increment),
                "color": color}
        r = self.call("POST", "/api/challenge/ai", form)
        if not r.get("id"):
            raise LichessError("Lichess did not return a game id")
        return r

    def challenge_friend(self, username: str, limit: int = 600, increment: int = 0, friend_ok: bool = False) -> dict:
        """Casual (never rated) challenge to a named friend. Only with the user's stated friend condition."""
        if not friend_ok:
            raise LichessError("A challenge to a person needs you to say it is a casual game with a friend who agrees.")
        if not re.fullmatch(r"[A-Za-z0-9_-]{2,30}", username or ""):
            raise LichessError("That does not look like a Lichess username.")
        return self.call("POST", "/api/challenge/" + urllib.parse.quote(username),
                         {"rated": "false", "clock.limit": int(limit), "clock.increment": int(increment)})

    def move(self, game_id: str, uci: str) -> dict:
        if not re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", uci or ""):
            raise LichessError(f"Not a UCI move: {uci!r}")
        return self.call("POST", f"/api/board/game/{urllib.parse.quote(game_id)}/move/{uci}")

    def resign(self, game_id: str) -> dict:
        return self.call("POST", f"/api/board/game/{urllib.parse.quote(game_id)}/resign")

    def game_stream(self, game_id: str) -> Iterable[dict]:
        return self.stream(f"/api/board/game/stream/{urllib.parse.quote(game_id)}", timeout=90)

    def event_stream(self) -> Iterable[dict]:
        return self.stream("/api/stream/event", timeout=90)


# ---- game state
def side_to_move(fen: str, nmoves: int) -> str:
    """'white' or 'black' to move after nmoves plies from fen."""
    side = (fen.split() + ["w", "w"])[1]
    white = (side == "w") == (nmoves % 2 == 0)
    return "white" if white else "black"


def my_color(full: dict, me_id: str = "") -> str:
    """Our colour from a gameFull event: the non-AI side vs AI, else the side whose id is ours."""
    w, b = full.get("white") or {}, full.get("black") or {}
    if "aiLevel" in w:
        return "black"
    if "aiLevel" in b:
        return "white"
    if me_id and str(w.get("id", "")).lower() == me_id.lower():
        return "white"
    if me_id and str(b.get("id", "")).lower() == me_id.lower():
        return "black"
    return ""


def hints_of(full: dict, color: str) -> dict:
    """Fair-play hints. An AI or a BOT opponent counts as a computer; anything else keeps its rated flag."""
    opp = (full.get("black") if color == "white" else full.get("white")) or {}
    comp = "aiLevel" in opp or str(opp.get("title", "")).upper() == "BOT"
    return {"vs_computer": comp, "rated": bool(full.get("rated")) and not comp}


def game_obs(game_id: str, full: dict, state: dict, color: str) -> Obs:
    start = full.get("initialFen") or "startpos"
    start = START_FEN if start == "startpos" else start
    moves = [m for m in (state.get("moves") or "").split() if m]
    fen = start
    try:
        for m in moves:
            fen = rules.apply(fen, m)
    except rules.FenError:
        fen = ""           # cannot follow the game: the decider waits and the stream resends on reconnect
    status = state.get("status", "started")
    over = status not in LIVE
    mine = bool(color) and side_to_move(start, len(moves)) == color
    data = {"url": f"{BASE}/{game_id}", "game_id": game_id, "hints": hints_of(full, color), "fen": fen,
            "start_fen": start, "moves": moves, "color": color, "my_turn": mine and not over, "over": over, "status": status,
            "winner": state.get("winner", ""), "wtime": state.get("wtime"), "btime": state.get("btime")}
    return Obs(digest_of({"m": moves, "s": status, "w": data["winner"]}), data)


class GameWatcher:
    """Streams one game on a thread and feeds a PushObserver. Reconnects (lichess resends gameFull) until the game ends."""

    def __init__(self, client: Lichess, game_id: str, observer: PushObserver, me_id: str = "", color: str = "",
                 on_error: Callable[[str], None] = lambda m: None, retries: int = 5, sleep: Callable[[float], None] = time.sleep) -> None:
        self.client, self.game_id, self.obs = client, game_id, observer
        self.me_id, self.color, self.on_error, self.retries, self.sleep = me_id, color, on_error, retries, sleep
        self.full: dict = {}
        self.over = False
        self._halt = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> "GameWatcher":
        self.thread = threading.Thread(target=self.run, daemon=True, name=f"lichess-{self.game_id}")
        self.thread.start()
        return self

    def stop(self) -> None:
        self._halt.set()

    def handle(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "gameFull":
            self.full = ev
            self.color = self.color or my_color(ev, self.me_id)
            self.obs.feed(game_obs(self.game_id, ev, ev.get("state") or {}, self.color))
        elif t == "gameState" and self.full:
            self.obs.feed(game_obs(self.game_id, self.full, ev, self.color))
        if self.full and (ev.get("status") or (ev.get("state") or {}).get("status", "started")) not in LIVE:
            self.over = True

    def run(self) -> None:
        fails = 0
        while not self._halt.is_set() and not self.over:
            try:
                for ev in self.client.game_stream(self.game_id):
                    fails = 0
                    self.handle(ev)
                    if self._halt.is_set() or self.over:
                        return
            except LichessError as e:
                if e.status in (401, 403, 404):
                    self.on_error(str(e))
                    return
            fails += 1
            if fails > self.retries:
                self.on_error("Lost the Lichess game stream.")
                return
            self.sleep(min(30.0, 2.0 ** fails))


class WaitFirstObserver(PushObserver):
    """PushObserver for a game. snapshot() waits (up to a second) for the first gameFull, so the decider never sees an
    empty board. settle() is a no-op and the snapshot GoalLoop takes right after acting reports the digest we acted on:
    Lichess AI can answer before our move's HTTP reply returns, and the loop must not swallow that reply as 'settled'."""

    def __init__(self) -> None:
        super().__init__()
        self.acted = ""
        self._after_act = False

    def mark_acting(self) -> None:
        self.acted = self._obs.digest

    def snapshot(self) -> Obs:
        with self.cv:
            if not self._obs.digest and not self.cancelled():
                self.cv.wait(timeout=1.0)
            if self._after_act:
                self._after_act = False
                return Obs(self.acted, self._obs.data, self._obs.ts)
            return self._obs

    def settle(self, ms: int) -> None:
        self._after_act = True


# ---- decider: ChessDecider with the move sent through the API
_UCI = re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?")


class LichessDecider:
    """Wraps ChessDecider. Fair play, the rules check, strength, style and pace all stay in the inner decider."""
    reobserve_after_act = True     # the loop looks again after our move: the reply or the end of the game is news

    def __init__(self, engine=None, friend_ok: bool = False, **kw) -> None:
        self.inner = ChessDecider(engine, friend_ok, **kw)

    def close(self) -> None:
        self.inner.close()

    def cancel(self) -> None:
        self.inner.cancel()

    def decide(self, obs: Obs, spec: GoalSpec, memory) -> Decision:
        d = dict(obs.data)
        if not d.get("game_id"):
            return Decision("wait", "Waiting for the game")
        # Every square maps to itself so the inner decider can always "find" its two clicks; the move is the UCI.
        d["squares"] = {f"{f}{r}": {"x": i, "y": int(r)} for i, f in enumerate("abcdefgh") for r in "12345678"}
        out = self.inner.decide(Obs(obs.digest, d, obs.ts), spec, memory)
        if out.kind == "done" and not out.refused and d.get("over"):
            who = d.get("winner")
            out.summary = f"Game over: {who} wins ({d.get('status')})" if who else f"Game over: {d.get('status')}"
        if out.kind == "act":
            m = _UCI.match(out.summary)
            if not m:
                return Decision("wait", "No move to play")
            think = next((a for a in out.actions if a.get("do") == "wait"), None)
            out.actions = ([{"do": "wait", "ms": think["ms"]}] if think else []) + [
                {"do": "lichess_move", "game": d["game_id"], "uci": m.group(0)}]
        return out


def make_actor(client: Lichess, on_error: Callable[[str], None] = lambda m: None,
               observer: WaitFirstObserver | None = None) -> Callable[[list[dict]], None]:
    """Actor for GoalLoop: plays each lichess_move; on a failed move re-tries once, then reports and stops acting."""
    def act(actions: list[dict]) -> None:
        if observer is not None:
            observer.mark_acting()
        for a in actions:
            if a.get("do") == "wait":
                time.sleep(min(2.0, a.get("ms", 0) / 1000))
            elif a.get("do") == "lichess_move":
                for attempt in (0, 1):
                    try:
                        client.move(a["game"], a["uci"])
                        break
                    except LichessError as e:
                        if attempt:
                            on_error(f"Lichess rejected {a['uci']}: {e}")
                        else:
                            time.sleep(0.5)
    return act


# ---- phrases and start-up
_AI = re.compile(r"\b(?:play|challenge|start)\b.*\blichess\b.*\b(?:ai|computer|stockfish|bot)\b|\blichess\b.*\blevel\s*(\d)", re.I)
_LEVEL = re.compile(r"\blevel\s*(\d)\b", re.I)
_FRIEND = re.compile(r"\bchallenge\s+(?:my friend\s+)?@?([A-Za-z0-9_-]{2,30})\s+on\s+lichess\b", re.I)


def parse_lichess(text: str) -> dict | None:
    """'play lichess AI level 3' -> {'mode':'ai','level':3}; 'challenge bob on lichess' -> {'mode':'friend',...}."""
    m = _FRIEND.search(text or "")
    if m:
        return {"mode": "friend", "opponent": m.group(1)}
    if _AI.search(text or ""):
        lv = _LEVEL.search(text)
        return {"mode": "ai", "level": max(1, min(8, int(lv.group(1)))) if lv else 3}
    return None


def start_game(client: Lichess, params: dict, friend_ok: bool = False,
               wait_s: float = 120.0) -> tuple[str, str] | str:
    """Create the game and return (game_id, our colour), or a string reason it could not start."""
    try:
        if params.get("mode") == "friend":
            if not friend_ok:
                return "A challenge to a person needs you to say it is a casual game with a friend who agrees."
            client.challenge_friend(params["opponent"], friend_ok=True)
            me = client.account().get("id", "")
            end = time.monotonic() + wait_s
            for ev in client.event_stream():
                if ev.get("type") == "gameStart":
                    g = ev.get("game") or {}
                    if g.get("gameId") or g.get("id"):
                        return (g.get("gameId") or g["id"], (g.get("color") or ""))
                if ev.get("type") == "challengeDeclined":
                    return "Your friend declined the challenge."
                if time.monotonic() > end:
                    break
            return f"No answer from {params['opponent']} yet."
        r = client.challenge_ai(params.get("level", 3), params.get("limit", 600), params.get("increment", 0),
                                params.get("color", "random"))
        return r["id"], r.get("player", "")
    except LichessError as e:
        return str(e)


def make_loop(spec: GoalSpec, client: Lichess, engine, limits, emit, say, game: tuple[str, str] | str | None = None):
    """Build the GoalLoop for a Lichess game. Returns a GoalLoop, or a string saying why not. `game` is the result of
    start_game (or None to start one from spec.params['lichess'])."""
    from .loop import GoalLoop
    if engine is None:
        return "I need Stockfish for chess: say 'install stockfish' first."
    friend_ok = bool(spec.params.get("friend_ok"))
    if game is None:
        game = start_game(client, spec.params.get("lichess") or {"mode": "ai", "level": 3}, friend_ok)
    if isinstance(game, str):
        return game
    game_id, color = game
    me = ""
    try:
        me = client.account().get("id", "")
    except LichessError:
        pass
    observer = WaitFirstObserver()
    box: dict = {}
    watcher = GameWatcher(client, game_id, observer, me, color, on_error=lambda m: box["loop"].pause(m) if "loop" in box else say(m))
    decider = LichessDecider(engine, friend_ok)
    loop = GoalLoop(spec, observer, decider, make_actor(client, lambda m: box["loop"].pause(m), observer), limits, None, emit, say,
                    goal_id="lichess", poll_s=2.0)
    box["loop"] = loop
    inner_stop = loop.stop

    def stop(why: str = "stopped") -> None:
        watcher.stop()
        inner_stop(why)
    loop.stop = stop   # type: ignore[method-assign]
    watcher.start()
    say(f"Lichess game {game_id}: https://lichess.org/{game_id}")
    return loop
