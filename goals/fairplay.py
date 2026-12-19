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


def classify(url: str = "", hints: dict | None = None, friend_ok: bool = False) -> str:
    """hints from the extension: vs_computer, puzzle, analysis, rated, vs_human (each optional bool)."""
    h, u = hints or {}, (url or "").lower()
    if h.get("vs_computer"):
        return "computer"
    if h.get("puzzle") or re.search(r"lichess\.org/training|chess\.com/puzzles", u):
        return "puzzle"
    if h.get("analysis") or re.search(r"lichess\.org/(?:analysis|study|editor)|chess\.com/analysis", u):
        return "analysis"
    if re.search(r"chess\.com/play/computer|chess\.com/game/computer", u):
        return "computer"
    if h.get("rated"):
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
