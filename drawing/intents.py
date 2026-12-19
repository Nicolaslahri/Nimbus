"""What a spoken or typed phrase means for the drawings on screen.

Phrase matching only: no engine, no store, no side effects. `match()` returns an `Intent` or None; commands.py
turns an Intent into the action the DrawEngine runs. The rules are deliberately narrow (whole-phrase matches), so
"open the next page" or "clear my calendar" never reach the overlay. The old rule wiped every drawing on any
`clear it|that|there|this`; here a pronoun only counts while something is on screen, and then it means the newest
drawing, not all of them.

Phrases that need something on screen (next, back, bigger, move it, make it red) are ignored when nothing is:
"next" with no tutorial is a media or browser command, not ours.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# kinds
CLEAR_ALL, CLEAR_LAST, CLEAR_SHAPE, CLEAR_TUTORIAL = "clear_all", "clear_last", "clear_shape", "clear_tutorial"
NEXT, BACK, GOTO, RESTART = "next", "back", "goto", "restart"
SCALE, WIDTH, COLOR, MOVE, AGAIN = "scale", "width", "color", "move", "again"
PEN_START, PEN_DONE, EXPLAIN_CIRCLED = "pen_start", "pen_done", "explain_circled"

# noun in the phrase -> shape name in the schema; "" = any drawing
NOUNS = {
    "drawing": "", "drawings": "", "annotation": "", "annotations": "", "marks": "", "markings": "", "overlay": "",
    "scribble": "ink", "scribbles": "ink", "sketch": "ink", "sketches": "ink", "ink": "ink", "writing": "",
    "arrow": "arrow", "arrows": "arrow", "line": "line", "lines": "line", "circle": "circle", "circles": "circle",
    "ellipse": "ellipse", "box": "box", "boxes": "box", "rectangle": "box", "rectangles": "box",
    "underline": "underline", "underlines": "underline", "highlight": "highlight", "highlights": "highlight",
    "badge": "badge", "badges": "badge", "number": "badge", "numbers": "badge", "callout": "callout",
    "callouts": "callout", "label": "label", "labels": "label", "spotlight": "spotlight", "blur": "blur",
    "measurement": "measure", "measurements": "measure", "text": "text",
}
COLORS = {"cyan": "cyan", "blue": "cyan", "violet": "violet", "purple": "violet", "red": "danger", "pink": "danger",
          "amber": "amber", "yellow": "amber", "orange": "amber", "white": "ink"}
NUMBERS = {"one": 1, "first": 1, "two": 2, "second": 2, "three": 3, "third": 3, "four": 4, "fourth": 4, "five": 5,
           "fifth": 5, "six": 6, "sixth": 6, "seven": 7, "seventh": 7, "eight": 8, "eighth": 8, "nine": 9, "ninth": 9,
           "ten": 10, "tenth": 10}

SHIFT = 60               # default nudge, layout points
SHIFT_SMALL, SHIFT_BIG = 25, 160


@dataclass(frozen=True)
class Intent:
    kind: str
    value: float = 0.0     # scale factor, width, step number
    word: str = ""         # colour token, direction, shape noun
    dx: float = 0.0
    dy: float = 0.0


# ---------------------------------------------------------------- normalising
_LEAD = re.compile(r"^(?:(?:hey|hi|ok(?:ay)?|alright|right|so|and|then|now|well|um+|uh+|nimbus|please|could you|can you|"
                   r"would you|will you|i want you to|i need you to|go ahead and)[,\s]+)+")
_TAIL = re.compile(r"(?:[,\s]+(?:please|thanks|thank you|now|for me|nimbus))+$")


def norm(text: str) -> str:
    t = (text or "").lower().replace("’", "'").strip()
    t = re.sub(r"[\"“”]", "", t)
    t = re.sub(r"\b(that|it|this|there)'s\b", r"\1 is", t)
    t = re.sub(r"[.!?,;:]+\s*$", "", t)
    t = _LEAD.sub("", t)
    t = _TAIL.sub("", t)
    t = re.sub(r"[.!?,;:]+\s*$", "", t)
    return re.sub(r"\s+", " ", t).strip()


def _alt(words) -> str:
    return "(?:" + "|".join(sorted((re.escape(w) for w in words), key=len, reverse=True)) + ")"


_NOUN = _alt(NOUNS)
_COLOR = _alt(COLORS)
_NUM = _alt(NUMBERS) + r"|\d{1,2}"
_DET = r"(?:(?:all|every|each)\s+(?:of\s+)?)?(?:(?:the|my|these|those|that|this|your|all the|all)\s+)?"
_WHERE = r"(?:\s+(?:from|off|on|in)\s+(?:the\s+|my\s+)?(?:screen|display|monitor|desktop|page|window))?"
# the thing an edit refers to: a pronoun or "the <shape>"
_SUBJ = r"(?:it|that|this|them|those|these|the (?:last |latest |newest |previous )?(?:" + _NOUN + r"|one|drawing|thing))"
_AMT = r"(?:(?:a (?:bit|little|touch)|slightly|just a bit|a lot|way|much|far|a little bit|bit)\s+)?"

CLEAR_VERB = r"(?:clear|remove|erase|delete|wipe(?: off| away)?|hide|dismiss|get rid of|take (?:away|off)|stop showing|clean up|close)"

_CLEAR_ALL = re.compile(rf"^{CLEAR_VERB}\s+(?:(?:all|every|everything)(?:\s+(?:of\s+)?(?:the|my|these|those))?\s*(?:{_NOUN})?|"
                        rf"{_DET}(?:drawings?|annotations?|marks|markings|overlay|writing|screen)){_WHERE}$")
_CLEAR_DRAWINGS = re.compile(rf"^{CLEAR_VERB}\s+{_DET}(?:drawings?|annotations?|overlay|scribbles?|markings)(?:\s+(?:and|&)\s+(?:drawings?|annotations?))?{_WHERE}$")
_CLEAR_EVERYTHING = re.compile(rf"^(?:{CLEAR_VERB}\s+(?:everything|all)|clean (?:the )?screen|clear (?:the )?screen)(?:\s+(?:off|up))?{_WHERE}$")
_CLEAR_SHAPE = re.compile(rf"^{CLEAR_VERB}\s+{_DET}(?:(?:last|latest|newest)\s+)?({_NOUN}){_WHERE}$")
_CLEAR_PRON = re.compile(rf"^{CLEAR_VERB}\s+(?:it|that|this|them|that one|this one|the last one|the last drawing|the latest one)"
                         rf"{_WHERE}$")
_CLEAR_TUT = re.compile(rf"^(?:{CLEAR_VERB}|stop|end|cancel|quit|exit|finish|skip)\s+(?:the\s+|this\s+|that\s+|my\s+)?"
                        r"(?:tutorial|walkthrough|walk-through|tour|guide|steps?|step by step|lesson)$")
_CLEAR_STOPSHOW = re.compile(r"^(?:stop|no more)\s+(?:drawing|annotating|pointing)$")

_NEXT = re.compile(r"^(?:next(?: (?:step|one|slide|part))?|go (?:on|next|forward|ahead)|go to (?:the )?next(?: step| one)?|"
                   r"continue|keep going|proceed|carry on|move on|show (?:me )?(?:the )?next(?: step| one)?|"
                   r"what'?s next|what next|done,? next|i did (?:that|it),? next|did (?:that|it),? next|"
                   r"(?:i'?ve |i have )?(?:done|did|clicked|finished) (?:that|it|this)(?:,? what'?s next| next)?|"
                   r"(?:i'?m )?(?:done|ready)(?: with (?:this|that) step)?|got it,? next|ok(?:ay)? next)$")
_BACK = re.compile(r"^(?:back|go back|previous(?: (?:step|one))?|go to (?:the )?previous(?: step| one)?|last step|"
                   r"(?:go )?(?:one )?step back|show (?:me )?(?:the )?(?:previous|last) (?:step|one)|"
                   r"(?:go )?back (?:a|one) step|undo (?:that )?step|before that|the one before)$")
_GOTO = re.compile(rf"^(?:(?:go to|show(?: me)?|jump to|skip to|take me to|back to)\s+)?(?:the\s+)?step\s+({_NUM})$|"
                   rf"^(?:(?:go to|show(?: me)?|jump to|skip to|take me to|back to)\s+)?(?:the\s+)?({_NUM})\s+step$")
_RESTART = re.compile(r"^(?:start (?:over|again|from the (?:top|start|beginning))|restart(?: (?:the )?(?:tutorial|steps?|tour|walkthrough))?|"
                      r"from the (?:top|start|beginning)|(?:(?:go )?(?:back )?to )?(?:the )?(?:first|beginning|start)(?: step)?|"
                      r"first step)$")

_BIGGER_W = r"(?:bigger|larger|greater|enlarge(?:d)?|grow|scale up|more prominent)"
_SMALLER_W = r"(?:smaller|tinier|shrink|shrunk|tighter|reduce|scale down|less prominent)"
_THICK_W = r"(?:thicker|bolder|heavier|fatter|wider)"
_THIN_W = r"(?:thinner|lighter|finer|slimmer)"

_VERB_DRAW = r"(?:draw|do|make|show|put|add|redraw|paint|mark)"
_AGAIN = r"(?:\s+again)?"
_SCALE_UP = re.compile(rf"^(?:(?:{_VERB_DRAW})\s+{_SUBJ}{_AGAIN},?\s+|(?:{_VERB_DRAW})\s+(?:it|that|this)\s+)?{_AMT}({_BIGGER_W}|"
                       rf"twice as (?:big|large)|too (?:small|tiny|little))(?:\s+(?:please|now|again|than that))?$|"
                       rf"^(?:{_SUBJ})\s+(?:is|looks|seems)\s+too\s+(?:small|tiny|little)$|"
                       rf"^(?:{_VERB_DRAW})\s+(?:it|that|this){_AGAIN}\s+{_AMT}({_BIGGER_W})$")
_SCALE_DOWN = re.compile(rf"^(?:(?:{_VERB_DRAW})\s+{_SUBJ}{_AGAIN},?\s+|(?:{_VERB_DRAW})\s+(?:it|that|this)\s+)?{_AMT}({_SMALLER_W}|"
                         rf"half (?:the|that) size|too (?:big|large|huge))(?:\s+(?:please|now|again|than that))?$|"
                         rf"^(?:{_SUBJ})\s+(?:is|looks|seems)\s+too\s+(?:big|large|huge)$")
_THICK = re.compile(rf"^(?:(?:{_VERB_DRAW})\s+{_SUBJ}{_AGAIN}\s+)?{_AMT}({_THICK_W})$|^(?:{_VERB_DRAW})\s+(?:the )?(?:line|stroke|outline)s?\s+{_THICK_W}$")
_THIN = re.compile(rf"^(?:(?:{_VERB_DRAW})\s+{_SUBJ}{_AGAIN}\s+)?{_AMT}({_THIN_W})$|^(?:{_VERB_DRAW})\s+(?:the )?(?:line|stroke|outline)s?\s+{_THIN_W}$")
_COLOR_RE = re.compile(rf"^(?:(?:{_VERB_DRAW}|change|colou?r|paint|turn)\s+(?:{_SUBJ}\s+)?(?:again\s+)?(?:in\s+|to\s+|into\s+)?|in\s+)({_COLOR})"
                       r"(?:\s+(?:please|instead))?$")
_COLOR_IN = re.compile(rf"^(?:{_VERB_DRAW}|redraw)\s+{_SUBJ}{_AGAIN},?\s+(?:in\s+|but\s+)?({_COLOR})$")
_COLOR_CHANGE = re.compile(rf"^(?:change|set|switch)\s+(?:the\s+|its\s+)?colou?r\s+(?:of\s+{_SUBJ}\s+)?to\s+({_COLOR})$")
_MOVE_DIRS = r"(left|right|up|down|higher|lower|upward|downward|to the left|to the right)"
_MOVE = re.compile(rf"^(?:move|shift|nudge|push|slide|drag|put|bring)\s+{_SUBJ}\s+{_AMT}(?:over\s+)?(?:to the\s+)?{_MOVE_DIRS}"
                   rf"(?:\s+(?:a (?:bit|little|touch)|slightly|a lot|far|much))?$|"
                   rf"^(?:move|shift|nudge)\s+{_SUBJ}\s+(?:a (?:bit|little|touch)|slightly|a lot|far|much)\s+(?:to the\s+)?{_MOVE_DIRS}$|"
                   rf"^(?:{_SUBJ})\s+(?:a (?:bit|little|touch)|slightly|a lot|more)\s+(?:to the\s+)?{_MOVE_DIRS}$")
_AGAIN_RE = re.compile(rf"^(?:{_VERB_DRAW}|play|replay|redo|do)\s+(?:it|that|this|the (?:drawing|arrow|circle|box|thing))\s+again$|"
                       r"^(?:redraw|replay|redo)(?:\s+(?:it|that|this))?$|^(?:once more|again|one more time)$|"
                       r"^(?:show|draw)\s+(?:it|that|this)\s+(?:once more|one more time)$")

_PEN_START = re.compile(r"^(?:let me (?:draw|circle|mark|sketch|scribble|annotate|point|show you)(?: (?:something|on (?:the|my) screen|here|it|that|this))?|"
                        r"i(?:'ll| will| want to| wanna| would like to) (?:draw|circle|mark|sketch|scribble|annotate)(?: (?:something|on (?:the|my) screen))?|"
                        r"(?:pen|draw|drawing|sketch|annotate|ink) mode|(?:start|enable|turn on|begin|open) (?:the )?(?:pen|drawing|draw|sketch|ink)(?: mode)?|"
                        r"(?:pick up|use|get) (?:the |a )?pen|let me circle something|i(?:'ll| will) circle (?:it|something|that)|"
                        r"watch (?:me|what i) (?:draw|circle|mark))$")
_PEN_DONE = re.compile(r"^(?:done|i'?m done|finished|i'?m finished|that'?s it|that'?s all|there(?: you go)?|all done|ok(?:ay)? done|"
                       r"(?:i'?m )?(?:done|finished) (?:drawing|circling|marking)|stop drawing|(?:stop|end|exit) (?:pen|drawing|ink) mode|"
                       r"(?:i )?circled (?:it|that|this)|there it is)$")
_EXPLAIN = re.compile(r"\b(?:explain|what(?:'s| is| are)|tell me (?:about|what)|read|translate|describe|help me with|look at|"
                      r"what does|why (?:is|does|did)|fix|summari[sz]e|how do i)\b.*\b(?:circled|i (?:circled|drew|marked|underlined|outlined|highlighted)|"
                      r"drawn|marked|outlined|underlined|highlighted|selected|scribbled|ringed)\b", re.I)
_EXPLAIN2 = re.compile(r"\b(?:what i|what i've|what i have)\s+(?:circled|drew|drawn|marked|outlined|underlined|highlighted)\b|"
                       r"\b(?:this|that|the)\s+(?:circled|marked|outlined|highlighted)\s+(?:part|area|bit|thing|region|section|button|text)\b|"
                       r"\bthe\s+(?:circle|drawing|scribble|area)\s+i\s+(?:made|drew|just drew)\b", re.I)


def number(word: str) -> int:
    w = (word or "").strip().lower()
    return int(w) if w.isdigit() else NUMBERS.get(w, 0)


def amount(t: str) -> str:
    """'small' for a bit/little/slightly, 'big' for a lot/much/way, else ''."""
    if re.search(r"\b(?:a lot|way|much|far|twice|huge|huger)\b", t):
        return "big"
    if re.search(r"\b(?:a bit|a little|a touch|slightly|just a bit|bit)\b", t):
        return "small"
    return ""


def wants_circled(text: str) -> bool:
    """'explain what I circled': the ask that goes with the region the user drew."""
    t = (text or "").lower()
    return bool(_EXPLAIN.search(t) or _EXPLAIN2.search(t))


def match(text: str, drawing_open: bool = False, tutorial_open: bool | None = None, pen_open: bool = False) -> Intent | None:
    """The drawing intent of a phrase. `drawing_open`: any drawing is on screen. `tutorial_open`: a step-by-step
    group is on screen (defaults to `drawing_open`, so old callers keep working). `pen_open`: the user pen is live."""
    if tutorial_open is None:
        tutorial_open = drawing_open
    t = norm(text)
    if not t or len(t) > 90:
        return None

    # --- pen mode first: "done" only means "done drawing" while the pen is live
    if pen_open and _PEN_DONE.match(t):
        return Intent(PEN_DONE)
    if _PEN_START.match(t):
        return Intent(PEN_START)

    # --- clearing
    if _CLEAR_STOPSHOW.match(t) and drawing_open:
        return Intent(CLEAR_ALL)
    if _CLEAR_TUT.match(t) and (tutorial_open or drawing_open):
        return Intent(CLEAR_TUTORIAL) if re.search(r"tutorial|walk|tour|guide|step|lesson", t) else Intent(CLEAR_ALL)
    if _CLEAR_DRAWINGS.match(t):      # names the drawings themselves: safe to act on with nothing on screen
        return Intent(CLEAR_ALL)
    if drawing_open:                  # generic words (everything, the line, the box) only mean us while we are on screen
        if _CLEAR_ALL.match(t) or _CLEAR_EVERYTHING.match(t):
            return Intent(CLEAR_ALL)
        m = _CLEAR_SHAPE.match(t)
        if m:
            shape = NOUNS.get(m.group(1), "")
            return Intent(CLEAR_SHAPE, word=shape) if shape else Intent(CLEAR_ALL)
        if _CLEAR_PRON.match(t):
            return Intent(CLEAR_LAST)

    if not drawing_open:
        return None

    # --- tutorial stepping
    if tutorial_open:
        if _RESTART.match(t):
            return Intent(RESTART)
        m = _GOTO.match(t)
        if m:
            n = number(m.group(1) or m.group(2))
            if n:
                return Intent(GOTO, value=n)
        if _NEXT.match(t):
            return Intent(NEXT)
        if _BACK.match(t):
            return Intent(BACK)

    # --- edits of the newest drawing
    amt = amount(t)
    m = _MOVE.match(t)
    if m:
        d = next(g for g in m.groups() if g)
        step = {"small": SHIFT_SMALL, "big": SHIFT_BIG}.get(amt, SHIFT)
        dx = -step if "left" in d else step if "right" in d else 0
        dy = -step if d in ("up", "higher", "upward") else step if d in ("down", "lower", "downward") else 0
        return Intent(MOVE, word=d.replace("to the ", ""), dx=dx, dy=dy)
    if _SCALE_UP.match(t):
        return Intent(SCALE, value={"small": 1.2, "big": 1.8}.get(amt, 1.4), word="bigger")
    if _SCALE_DOWN.match(t):
        return Intent(SCALE, value={"small": 0.85, "big": 0.55}.get(amt, 0.7), word="smaller")
    if _THICK.match(t):
        return Intent(WIDTH, value=8, word="thicker")
    if _THIN.match(t):
        return Intent(WIDTH, value=2, word="thinner")
    for rx in (_COLOR_IN, _COLOR_CHANGE, _COLOR_RE):
        m = rx.match(t)
        if m:
            return Intent(COLOR, word=COLORS[m.group(1)])
    if _AGAIN_RE.match(t):
        return Intent(AGAIN)
    return None
