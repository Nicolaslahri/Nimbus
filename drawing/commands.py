"""Voice / text commands about drawings: "clear drawings", "next", "back", "draw that again bigger"..."""
from __future__ import annotations

import re

CLEAR = re.compile(r"^(?:please )?(?:clear|remove|erase|delete|wipe|hide|get rid of|dismiss)\s+(?:all\s+|every\s+)?(?:of\s+)?"
                   r"(?:the\s+|my\s+|these\s+|those\s+|that\s+|this\s+)?(?:drawings?|annotations?|arrows?|circles?|boxes|marks|"
                   r"highlights?|writing|text|ink|scribbles?|sketch(?:es)?|spotlight|labels?|steps?|tutorial|overlay)"
                   r"(?:\s+(?:from|off|on)\s+(?:the\s+)?screen)?\s*[.!]*$", re.I)
CLEAR_IT = re.compile(r"^(?:please )?(?:clear|remove|erase|get rid of|dismiss)\s+(?:it|that|this|them)\s*[.!]*$", re.I)
NEXT = re.compile(r"^(?:ok(?:ay)?,?\s+|and\s+|now\s+)?(?:next(?:\s+(?:step|one))?|go on|continue|keep going|done,? next)\s*[.!]*$", re.I)
BACK = re.compile(r"^(?:go\s+)?(?:back|previous(?:\s+(?:step|one))?|last step|step back)\s*[.!]*$", re.I)
BIGGER = re.compile(r"^(?:draw|make|do) (?:that|it|this)(?: again)?,? (?:a (?:bit|little) |much |way )?(bigger|larger|smaller|thicker|thinner|"
                    r"in (?:cyan|violet|red|amber|yellow|orange|pink|purple|white)|again)(?:\s+please)?\s*[.!]*$", re.I)
MOVE = re.compile(r"^move (?:it|that|this) (?:a (?:bit|little) )?(left|right|up|down)\s*[.!]*$", re.I)
LET_ME_DRAW = re.compile(r"^(?:ok(?:ay)?,?\s+)?(?:let me draw|i(?:'ll| will| want to) draw|pen mode|start drawing|let me circle(?: something)?|"
                         r"let me (?:mark|sketch|scribble))\b.*$", re.I)
DONE_DRAWING = re.compile(r"^(?:done|i'?m done|finished|that'?s it|that'?s all)(?: drawing)?\s*[.!]*$", re.I)
EXPLAIN_CIRCLED = re.compile(r"\b(?:explain|what(?:'s| is)|tell me about|read|translate|describe)\b.*\b(?:circled|drew|drawn|marked|outlined|underlined)\b", re.I)

COLORS = {"cyan": "cyan", "violet": "violet", "purple": "violet", "red": "danger", "pink": "danger", "amber": "amber",
          "yellow": "amber", "orange": "amber", "white": "ink"}
SHIFT = 60


def parse(text: str, drawing_open: bool = False) -> dict | None:
    """The drawing action a phrase means, or None. Actions: clear_drawing, draw_step, draw_edit (id filled by the
    engine from the newest drawing), pen_start, pen_done."""
    t = text.strip()
    if not t:
        return None
    if CLEAR.match(t) or (CLEAR_IT.match(t) and drawing_open):
        return {"do": "clear_drawing"}
    if drawing_open and NEXT.match(t):
        return {"do": "draw_step", "dir": 1}
    if drawing_open and BACK.match(t):
        return {"do": "draw_step", "dir": -1}
    m = BIGGER.match(t)
    if m and drawing_open:
        w = m.group(1).lower()
        if w in ("bigger", "larger"):
            return {"do": "draw_edit", "patch": {"scale": 1.4}}
        if w == "smaller":
            return {"do": "draw_edit", "patch": {"scale": 0.7}}
        if w == "thicker":
            return {"do": "draw_edit", "patch": {"width": 8}}
        if w == "thinner":
            return {"do": "draw_edit", "patch": {"width": 2}}
        if w.startswith("in "):
            return {"do": "draw_edit", "patch": {"color": COLORS[w[3:]]}}
        return {"do": "draw_edit", "patch": {"scale": 1.4}}
    m = MOVE.match(t)
    if m and drawing_open:
        d = m.group(1).lower()
        return {"do": "draw_edit", "patch": {"dx": {"left": -SHIFT, "right": SHIFT}.get(d, 0), "dy": {"up": -SHIFT, "down": SHIFT}.get(d, 0)}}
    if LET_ME_DRAW.match(t):
        return {"do": "pen_start"}
    return None


def wants_circled(text: str) -> bool:
    """'explain what I circled': the ask that goes with the drawn region."""
    return bool(EXPLAIN_CIRCLED.search(text))
