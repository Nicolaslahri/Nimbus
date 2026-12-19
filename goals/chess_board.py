"""Python side of the chess board reader.

The extension reader (extension/readers/chess.js, function nimbusReadChess) returns a raw dict for a lichess or
chess.com page. `board_data` validates it and turns it into the `obs.data` dict that `deciders.chess.ChessDecider`
expects: {url, hints, fen, my_turn, over, squares, ...}. `digest` gives the change-detection key. Nothing here
decides fair play (that is `fairplay.check`, run by the decider); this module only makes sure the facts handed to it
are sound, and says why when they are not, so a wrong read waits instead of playing a wrong move."""
from __future__ import annotations

import re
from typing import Callable

FILES = "abcdefgh"
STANDARD_START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR"


def placement_problems(placement: str) -> list[str]:
    """Sanity checks on the piece-placement field of a FEN."""
    rows = placement.split("/")
    if len(rows) != 8:
        return ["rows"]
    bad: list[str] = []
    count = {c: 0 for c in "KQRBNPkqrbnp"}
    for i, row in enumerate(rows):
        width = 0
        for ch in row:
            if ch.isdigit():
                width += int(ch)
            elif ch in count:
                width += 1
                count[ch] += 1
                if ch in "Pp" and i in (0, 7):
                    bad.append("pawn_on_back_rank")
            else:
                bad.append("bad_char")
        if width != 8:
            bad.append("row_width")
    if count["K"] != 1 or count["k"] != 1:
        bad.append("kings")
    if count["P"] > 8 or count["p"] > 8:
        bad.append("too_many_pawns")
    if sum(v for c, v in count.items() if c.isupper()) > 16 or sum(v for c, v in count.items() if c.islower()) > 16:
        bad.append("too_many_pieces")
    return sorted(set(bad))


def fen_problems(fen: str | None) -> list[str]:
    if not fen:
        return ["no_fen"]
    parts = fen.split()
    if len(parts) != 6:
        return ["fields"]
    bad = placement_problems(parts[0])
    if parts[1] not in ("w", "b"):
        bad.append("side")
    if not re.fullmatch(r"-|K?Q?k?q?", parts[2]):
        bad.append("castling")
    if not re.fullmatch(r"-|[a-h][36]", parts[3]):
        bad.append("ep")
    return bad


def square_centres(rect: dict, orientation: str = "white") -> dict:
    """Fallback when only the board rectangle is known: {'e2': {'x','y'}} for all 64 squares (viewport pixels)."""
    s = rect["w"] / 8.0
    out = {}
    for f in range(8):
        for r in range(8):
            col, row = (7 - f, r) if orientation == "black" else (f, 7 - r)
            out[f"{FILES[f]}{r + 1}"] = {"x": round(rect["x"] + (col + 0.5) * s, 1), "y": round(rect["y"] + (row + 0.5) * s, 1)}
    return out


def board_data(raw: dict | None, url: str | None = None) -> dict:
    """Raw reader output to ChessDecider's obs.data. `ok` False with `why` when the page cannot be trusted."""
    raw = raw or {}
    hints = dict(raw.get("hints") or {})
    data = {
        "url": url or raw.get("url", ""), "site": raw.get("site"), "hints": hints, "fen": None, "my_turn": False,
        "over": bool(raw.get("over")), "result": raw.get("result"), "squares": raw.get("squares") or {},
        "orientation": raw.get("orientation"), "my_color": raw.get("orientation"), "last_move": raw.get("last_move"),
        "moves": raw.get("moves") or [], "uncertain": list(raw.get("uncertain") or []), "promotion": raw.get("promotion") or {}, "promo": {}, "color": None,
        "opponent": raw.get("opponent", ""), "clocks": raw.get("clocks"), "ok": False, "why": "",
    }
    if not raw.get("ok"):
        data["why"] = raw.get("reason") or "no board"
        return data
    if raw.get("variant", "standard") != "standard":
        data["why"] = f"variant: {raw['variant']}"
        return data
    problems = fen_problems(raw.get("fen"))
    if problems:
        data["why"] = "cannot read side to move" if "side_to_move" in data["uncertain"] and problems == ["no_fen"] else "bad position: " + ", ".join(problems)
        return data
    if "geometry" in data["uncertain"] or not data["squares"]:
        if raw.get("board_rect") and raw["board_rect"].get("w"):
            data["squares"] = square_centres(raw["board_rect"], raw.get("orientation") or "white")
        else:
            data["why"] = "board has no size on screen"
            return data
    bad_flags = [u for u in data["uncertain"] if u.split(":")[0] in ("overlap", "piece", "dragging")]
    if bad_flags:
        data["why"] = "board is changing: " + ", ".join(bad_flags)   # mid-animation or mid-drag: read again
        return data
    data["fen"] = raw["fen"]
    data["ok"] = True
    data["color"] = (raw.get("orientation") or "white")
    data["promo"] = {k: v for k, v in ((raw.get("promotion") or {}).get("choices") or {}).items() if v}   # decider's name
    mine = (raw.get("orientation") or "white")[0]
    side = raw["fen"].split()[1]
    spectating = bool(hints.get("spectator")) or raw.get("can_move") is False
    data["my_turn"] = side == mine and not spectating and not data["over"]
    if spectating:
        data["why"] = "not your game"
    return data


def digest(data: dict) -> str:
    """Change key: position, last move, game over, open promotion. Clocks and cursor are left out on purpose."""
    promo = "P" if (data.get("promotion") or {}).get("open") else ""
    lm = data.get("last_move") or {}
    return "|".join([data.get("fen") or data.get("why") or "?", f"{lm.get('from', '')}{lm.get('to', '')}",
                     "over" if data.get("over") else "", promo, "mine" if data.get("my_turn") else ""])


def promotion_actions(data: dict, uci: str) -> list[dict]:
    """Extra click after the destination click when the move is a promotion (uci like 'a7a8q'); queen if unspecified."""
    if len(uci) < 5 and not (data.get("promotion") or {}).get("open"):
        return []
    piece = uci[4].lower() if len(uci) >= 5 else "q"
    c = ((data.get("promotion") or {}).get("choices") or {}).get(piece)
    return [{"do": "wait", "ms": 400}, {"do": "click", "x": c["x"], "y": c["y"]}] if c else []


def read_board(fetch: Callable[[], dict | None], url: str | None = None) -> dict:
    """fetch returns the raw reader dict (an extension 'read' call); never raises, a failed read is a not-ok board."""
    try:
        raw = fetch()
    except Exception as e:      # noqa: BLE001 - extension down, tab closed, timeout
        return board_data({"ok": False, "reason": f"extension: {e}"}, url)
    return board_data(raw, url)


def to_screen(data: dict, view: dict | None) -> dict:
    """Move every viewport coordinate in board data to screen pixels. view = {x, y, scale}: where the page's top-left
    corner is on the screen and the CSS-pixel to screen-pixel ratio. No view (extension too old) leaves it alone."""
    if not view:
        return data
    ox, oy, k = float(view.get("x", 0)), float(view.get("y", 0)), float(view.get("scale", 1) or 1)
    mv = lambda p: {"x": round(ox + p["x"] * k), "y": round(oy + p["y"] * k)}
    out = dict(data)
    out["squares"] = {sq: mv(p) for sq, p in (data.get("squares") or {}).items()}
    out["promo"] = {c: mv(p) for c, p in (data.get("promo") or {}).items()}
    pr = data.get("promotion") or {}
    out["promotion"] = {**pr, "choices": {c: mv(p) for c, p in (pr.get("choices") or {}).items() if p}} if pr else pr
    return out
