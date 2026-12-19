"""ui_marks for the model: a numbered list of what is on screen it can point at, with text and screenshot pixels.

Marks merge a11y controls, page elements and OCR lines; boxes that mean the same thing collapse to the most
trustworthy source (dom > a11y > ocr). Ids stay stable across turns (MarkBook) so "m7" still means the same Save button
after the model has drawn something."""
from __future__ import annotations

from .geometry import Box, ShotMap

SOURCE_RANK = {"dom": 0, "a11y": 1, "ocr": 2}
MAX_MARKS = 80
MIN_SIDE = 6.0


def _iou(a: Box, b: Box) -> float:
    inter = a.overlap(b)
    return inter / (a.w * a.h + b.w * b.h - inter) if inter else 0.0


def _visible(b: Box, shot: ShotMap) -> bool:
    return b.w >= MIN_SIDE and b.h >= MIN_SIDE // 2 and b.overlap(Box(shot.x, shot.y, shot.w, shot.h)) >= 0.5 * b.w * b.h


def collect(shot: ShotMap, a11y=(), dom=(), ocr=()) -> list[dict]:
    """Candidates [{name, role, box, source}] on this screen, de-duplicated, in reading order."""
    raw = []
    for n in a11y:
        raw.append({"name": n.get("name", ""), "role": n.get("role", ""), "box": n["box"], "source": "a11y"})
    for e in dom:                       # (name, role, Box) tuples
        raw.append({"name": e[0], "role": e[1], "box": e[2], "source": "dom"})
    for w in ocr:
        raw.append({"name": w.text, "role": "text", "box": w.box, "source": "ocr"})
    raw = [r for r in raw if _visible(r["box"], shot)]
    raw.sort(key=lambda r: (SOURCE_RANK.get(r["source"], 3), -(r["box"].w * r["box"].h)))
    kept: list[dict] = []
    for r in raw:
        dup = next((k for k in kept if _iou(k["box"], r["box"]) > 0.6 or
                    (r["source"] == "ocr" and r["name"] and k["name"] and r["name"].lower() in k["name"].lower()
                     and k["box"].overlap(r["box"]) >= 0.7 * r["box"].w * r["box"].h)), None)
        if dup is None:
            kept.append(r)
    kept.sort(key=lambda r: (round(r["box"].y / 24), r["box"].x))
    return kept


class MarkBook:
    """Hands out ids. A control seen again (same role + name, within 24 px of where it was) keeps its id."""

    def __init__(self):
        self.next, self.known = 1, {}      # id -> (role, name, cx, cy)

    def id_for(self, role: str, name: str, box: Box, taken: set) -> str:
        for i, (r, n, cx, cy) in self.known.items():
            if i not in taken and r == role and n == name and abs(cx - box.cx) <= 24 and abs(cy - box.cy) <= 24:
                self.known[i] = (role, name, box.cx, box.cy)
                return i
        i = f"m{self.next}"
        self.next += 1
        self.known[i] = (role, name, box.cx, box.cy)
        return i


def build(shot: ShotMap, a11y=(), dom=(), ocr=(), book: MarkBook | None = None, limit: int = MAX_MARKS) -> list[dict]:
    """[{id, name, role, source, box: [x,y,w,h] layout points, px: [x,y,w,h] screenshot px}]"""
    book = book or MarkBook()
    out, taken = [], set()
    for r in collect(shot, a11y, dom, ocr)[:limit]:
        b = r["box"]
        i = book.id_for(r["role"], r["name"], b, taken)
        taken.add(i)
        x0, y0 = shot.image_point(b.x, b.y)
        x1, y1 = shot.image_point(b.x2, b.y2)
        out.append({"id": i, "name": r["name"], "role": r["role"], "source": r["source"], "box": b.rect(),
                    "px": [round(x0), round(y0), round(max(x1 - x0, 1)), round(max(y1 - y0, 1))]})
    return out


def as_text(marks: list[dict]) -> str:
    """One line per mark, ready for the prompt: `m7 button "Save" 640,300 80x24` (screenshot pixels)."""
    lines = []
    for m in marks:
        px = m["px"]
        name = f' "{m["name"][:40]}"' if m["name"] else ""
        lines.append(f'{m["id"]} {m["role"] or "item"}{name} {px[0]},{px[1]} {px[2]}x{px[3]}')
    return "\n".join(lines)
