"""Never claim a success that did not happen: reads what the model itself saw, and drops repeated replies.

Pure functions, no I/O, so the task loop in nimbusd.py stays thin and the rules can be tested alone.
"""
from __future__ import annotations

import difflib
import re

# The model marks its own look with "NOT DONE: ..." (or says the drawing failed / nothing is marked).
_NOT_DONE = re.compile(r"\bnot\s+done\b|\bdrawing\s+failed\b|\bnothing\s+is\s+(?:marked|highlighted|drawn)\b|"
                       r"\bnothing\s+(?:was\s+)?(?:marked|highlighted|drawn)\s+on\s+(?:the\s+)?screen\b", re.I)
_PREFIX = re.compile(r"^\W*not\s+done\s*[:\-–—]?\s*", re.I)


def not_done_reason(see: str) -> str:
    """'' when the model's look does not deny the work; else the plain reason (what it said, without the marker)."""
    s = " ".join(str(see or "").split())
    if not s or not _NOT_DONE.search(s):
        return ""
    # a look that says "done" after a retry ("was NOT DONE, now done") is not a denial
    m = _NOT_DONE.search(s)
    tail = s[m.end():]
    if re.search(r"\b(?:now|since|after that)\s+(?:it\s+is\s+|it's\s+)?(?:done|visible|marked|highlighted)\b", tail, re.I):
        return ""
    reason = _PREFIX.sub("", s[m.start():] if m.start() else s).strip(" .")
    return reason or "it did not work"


def asks_user(say: str) -> bool:
    """The reply ends by asking the user something."""
    s = str(say or "").strip()
    return bool(s) and s.endswith(("?", "?\"", "?'", "？"))


def failure_say(reason: str) -> str:
    r = " ".join(str(reason or "").split()).rstrip(".")
    return ("That did not work" + (f": {r}" if r else "") + ".")[:240]


def declined_say(timed_out: bool, delete: bool = False) -> str:  # r23
    """The one plain line after a confirm that was denied or got no answer: what did NOT happen, never the planned reply."""
    what = "Not deleted" if delete else "Not done"
    return f"{what}: no answer." if timed_out else f"{what}: you said no."


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", " ".join(str(t).lower().split()))


def is_repeat(new: str, earlier: list[str]) -> bool:
    """The same line again, or nearly (a model re-saying its interim line at the end)."""
    n = _norm(new)
    if not n:
        return True
    for e in earlier:
        o = _norm(e)
        if not o:
            continue
        if n == o or (min(len(n), len(o)) >= 20 and (n in o or o in n)):
            return True
        if difflib.SequenceMatcher(None, n, o).ratio() >= 0.8:
            return True
    return False


REFUSALS = ("PREMIERE: ", "AE: ", "VIDEO: ")   # nimbusd's own prefix for "the editor said no, and why"


class Honesty:
    """Per task: what has been said, what the model last saw, and whether the last step failed."""

    def __init__(self) -> None:
        self.said: list[str] = []
        self.see = ""
        self.step_failed = False      # a step failed and nothing after it worked
        self.refusal = ""             # the editor's own plain "no, because ..." for that step
        self.asked = False            # the task ended by asking the user
        self.model_ran = False

    def say_once(self, text: str) -> str:
        """The text to emit, or '' when it repeats an earlier say of this task."""
        t = str(text or "").strip()
        if not t or is_repeat(t, self.said):
            return ""
        self.said.append(t)
        return t

    def turn(self, see: str, results: list[str]) -> None:
        self.model_ran = True
        self.see = str(see or "")
        # a refusal from an editor bridge ("PREMIERE: the playhead is not in a gap...") is not a success either
        refused = [r.split(": ", 1)[1] for r in results if r.startswith(REFUSALS)]
        if any("FAILED" in r for r in results) or refused:
            self.step_failed = True
            self.refusal = refused[0] if refused else ""
        elif results:
            self.step_failed = False
            self.refusal = ""

    def verdict(self, outcome: str, last_say: str = "") -> tuple[str, str]:
        """(outcome, plain reason) after applying the rules; the outcome is unchanged when nothing denies it."""
        if outcome not in ("done", "unverified") or not self.model_ran:
            return outcome, ""
        why = not_done_reason(self.see)
        if why:
            return "failed", why
        if self.step_failed:
            return "failed", self.refusal or "the last step failed"
        if asks_user(last_say):
            return "needs_you", ""
        return outcome, ""
