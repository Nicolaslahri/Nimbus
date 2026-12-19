"""Spoken goals and live commands. Plain regexes, no model: they must work instantly while a loop runs."""
from __future__ import annotations

import re

from .events import GoalSpec

_NIM = r"^\W*(?:(?:hey\s+)?nimbus\W+)?"
_END = r"\W*$"


def _n(words: str) -> int | None:
    w = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "twenty": 20}
    return int(words) if words.isdigit() else w.get(words)


def parse_control(text: str) -> tuple[str, dict] | None:
    """A live command for a running goal -> (op, params). op: stop pause resume set status."""
    t = text.lower().strip(" .!?")
    t = re.sub(r"^(?:(?:hey\s+)?nimbus[, ]+)", "", t)
    if re.fullmatch(r"(?:stop|cancel|that'?s enough|enough|ruko|bas|never ?mind|stop (?:playing|it|that|the game))", t):
        return "stop", {}
    if re.fullmatch(r"(?:pause|hold on|wait|hold up|give me a (?:sec|second|moment))", t):
        return "pause", {}
    if re.fullmatch(r"(?:resume|continue|keep going|go on|carry on|start again|go ahead)", t):
        return "resume", {}
    if re.fullmatch(r"(?:status|how'?s it going|how are we doing|what'?s happening|what are you doing)", t):
        return "status", {}
    if re.search(r"\b(?:more aggressiv\w*|go for the attack|attack more|be aggressive)\b", t):
        return "set", {"style": "aggressive"}
    if re.search(r"\b(?:play safe\w*|safer|defensive\w*|play it safe)\b", t):
        return "set", {"style": "safe"}
    if re.fullmatch(r"(?:slower|slow down|think longer|take your time|think more)", t):
        return "set", {"pace_scale": 1.5}
    if re.fullmatch(r"(?:faster|speed up|quicker|think less|hurry up)", t):
        return "set", {"pace_scale": 0.67}
    m = re.search(r"\b(?:play )?(?:at|around|about|elo)\s+(\d{3,4})\b", t)
    if m and re.search(r"\bplay\b|elo", t):
        return "set", {"elo": int(m.group(1))}
    if re.fullmatch(r"(?:play )?easier|go easy(?: on (?:me|them))?|dumb it down", t):
        return "set", {"elo_delta": -200}
    if re.fullmatch(r"(?:play )?harder|get harder|more difficult|play stronger", t):
        return "set", {"elo_delta": 200}
    if re.search(r"\b(?:use the engine less|play like a human|more human|act human)\b", t):
        return "set", {"human": True}
    if re.search(r"\bdraft only\b", t):
        return "set", {"policy": "draft_only"}
    if re.search(r"\byou can send\b", t):
        return "set", {"policy": "confirm_each"}   # sending still needs a spoken yes per send
    m = re.search(r"\bonly (\w+) more (?:moves?|turns?|times?|cycles?|goes)\b", t)
    if m and _n(m.group(1)):
        return "set", {"max_cycles_more": _n(m.group(1))}
    m = re.search(r"\bfor (\w+) (?:more )?minutes?\b", t)
    if m and _n(m.group(1)):
        return "set", {"max_minutes_more": _n(m.group(1))}
    return None


def parse_yes_no(text: str) -> bool | None:
    t = text.lower().strip(" .!?")
    if re.fullmatch(r"(?:yes|yeah|yep|yup|ok|okay|sure|send it|go ahead|do it|haan|ha)", t):
        return True
    if re.fullmatch(r"(?:no|nope|nah|don'?t|do not|skip it|not that|nahi)", t):
        return False
    return None


_FRIEND_GAME = re.compile(r"\b(?:casual|friendly)\b.*\b(?:friend|mate|buddy|brother|sister|cousin)\b|"
                          r"\b(?:friend|mate|buddy|brother|sister|cousin)\b.*\b(?:casual|friendly|agrees?|okay with it|knows)\b|"
                          r"\bwith (?:my|a) friend who (?:agrees|knows|is okay with it)\b", re.I)
_CHESS = re.compile(_NIM + r"(?:let'?s )?play (?:an? (?:(?:casual|friendly|quick|rated|unrated) )?(?:game of )?)?chess(?:\b.*)?" + _END, re.I)


def parse_goal(text: str) -> GoalSpec | None:
    """Start phrases -> GoalSpec, else None. Ambiguous 'keep ...ing' goals go to the generic decider with the user's words."""
    t = re.sub(_NIM, "", text.strip(), flags=re.I).strip(" .!?")
    low = t.lower()
    if _CHESS.match(text.strip(" .!?")):   # playing chess means playing on, move after move, until told to stop
        # Engine moves against a person only when the user says it is a casual game with a friend who agrees.
        # "rated" anywhere in the phrase cancels it: the fair-play gate also refuses rated games on its own.
        friend = bool(_FRIEND_GAME.search(low)) and not re.search(r"\brated\b(?<!unrated)", low)
        return GoalSpec("chess", t, "auto", "dom", {"friend_ok": True} if friend else {})
    if re.match(r"keep (?:replying|responding|answering)\b.*\b(?:chat|messages?|friend|questions?|dm)", low) and "quiz" not in low:
        return GoalSpec("generic", t, "draft_only", "dom", {"hint": "reply"})
    if re.match(r"keep (?:answering|solving)\b.*\bquiz", low):
        return GoalSpec("generic", t, "auto", "dom", {"hint": "quiz"})
    if re.match(r"keep (?:sorting|filing|labell?ing|triaging)\b.*\b(?:emails?|mail|inbox)", low):
        return GoalSpec("generic", t, "confirm_each", "dom", {"hint": "mail"})
    if re.match(r"keep playing\b.*\b(?:game|2048|tetris|snake)", low):
        return GoalSpec("generic", t, "auto", "shot", {"hint": "game"})
    if re.match(r"keep \w+ing\b", low) and re.search(r"until i say stop|as long as|on your own|by yourself", low):
        return GoalSpec("generic", t, "confirm_each", "poll")
    return None
