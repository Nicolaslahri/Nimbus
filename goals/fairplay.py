"""Chess fair-play gate. Engine moves only where an engine is allowed: bots, puzzles, analysis boards, or a casual
game the user said is with a consenting friend. Rated or unknown human games are refused, with the reason."""
from __future__ import annotations

import re
from dataclasses import dataclass

REFUSE_RATED = ("Engine moves are not allowed in rated games against people: chess.com and lichess count that as "
                "cheating. I will not play this one.")
REFUSE_UNKNOWN = ("This looks like a game against a person. I only play engine moves against computers, puzzles, "
                  "analysis boards, or a casual game you tell me is with a friend who agrees.")


@dataclass
class Verdict:
    allowed: bool
    mode: str          # computer | puzzle | analysis | friend | rated_human | human
    reason: str = ""


_HOST = r"^(?:https?://)?(?:[\w-]+\.)*"     # anchored: a lookalike in a query string or another host does not count


def classify(url: str = "", hints: dict | None = None, friend_ok: bool = False) -> str:
    """hints from the extension: vs_computer, puzzle, analysis, rated, vs_human (each optional bool)."""
    h, u = hints or {}, (url or "").lower()
    if h.get("vs_computer"):
        return "computer"
    if h.get("puzzle") or re.search(_HOST + r"(?:lichess\.org/training|chess\.com/puzzles)", u):
        return "puzzle"
    if h.get("analysis") or re.search(_HOST + r"(?:lichess\.org/(?:analysis|study|editor)|chess\.com/analysis)", u):
        return "analysis"
    if re.search(_HOST + r"chess\.com/(?:play|game)/computer", u):
        return "computer"
    if h.get("rated") or h.get("tournament"):    # tournament games are rated play: a stated friend game cannot be one
        return "rated_human"
    if friend_ok:
        return "friend"
    return "human"


def check(url: str = "", hints: dict | None = None, friend_ok: bool = False) -> Verdict:
    mode = classify(url, hints, friend_ok)
    if mode == "rated_human":
        return Verdict(False, mode, REFUSE_RATED)   # a stated friend game cannot override a rated flag
    if mode == "human":
        return Verdict(False, mode, REFUSE_UNKNOWN)
    return Verdict(True, mode)


CHESS_SITE = re.compile(r"^(?:https?://)?(?:[\w-]+\.)*(?:lichess\.org|chess\.com)(?:[/:?#]|$)", re.I)
REFUSE_GENERIC = ("This is a chess site. I only make chess moves through the chess goal, which checks the game is "
                  "against a computer, a puzzle or an analysis board. Say 'play chess' for that.")


def generic_guard(url: str = "") -> str:
    """The generic (model) decider must not play chess around the gate. Returns the refusal text for a lichess.org or
    chess.com page, else ''. Puzzles, computer games and analysis boards are fine: the same rule as the chess goal."""
    if not url or not CHESS_SITE.match(url):
        return ""
    return "" if classify(url) in ("computer", "puzzle", "analysis") else REFUSE_GENERIC
