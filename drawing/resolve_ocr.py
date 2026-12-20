"""OCR word boxes and fuzzy text matching. Backends are tesseract (TSV / pytesseract dict) and rapidocr; the
daemon gives a backend callable, tests give fake words. Words under the confidence floor are never matched."""
from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable

from .geometry import Box, ShotMap

OCR_MIN_CONF = 0.6      # per-word floor (0-1)
OCR_MIN_SCORE = 0.6     # fuzzy score floor


@dataclass
class Word:
    text: str
    box: Box
    conf: float = 1.0


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", s.lower()).strip()


_LEAD = re.compile(r"^(?:click(?: on)?|press|tap|hit|the|a|blue|green|primary)\s+", re.I)
_TAIL = re.compile(r"\s+(?:button|btn|icon|link|key|arrow|option|control|pill|window|app|tab)$", re.I)


def label_core(text: str) -> str:
    """The model writes anchor text like a label ("Send button", "Click Reply button", "the Chrome window"); the
    screen only has the word itself. Drop the describing words, never to nothing."""
    s = " ".join(str(text or "").split())
    for _ in range(4):
        t = _TAIL.sub("", _LEAD.sub("", s)).strip()
        if t == s:
            break
        s = t
    return s or " ".join(str(text or "").split())


STRICT_SCORE = 0.9      # strict: the whole token(s) must be (all but) identical, case aside


def match_words(query: str, words: list[Word], near=None, nth: int = 1, min_conf: float = OCR_MIN_CONF,
                strict: bool = False) -> Box | None:
    """Fuzzy match of `query` (one or more words). Consecutive words on one line are joined; the best-scoring
    distinct boxes are ordered by distance to `near` (layout point) or by reading order; `nth` picks one (1-based).
    strict: for a 'where is X' answer that is drawn without a model checking it: a run of words only counts when it
    is the query itself (case aside) or all but a stray OCR character of it. A word that merely looks like the query
    ("Clone" for "clock", a longer word holding it) is not a hit."""
    q = _norm(query)
    if not q:
        return None
    qn = len(q.split())
    ws = [w for w in words if w.conf >= min_conf and _norm(w.text)]
    ws.sort(key=lambda w: (round(w.box.cy / max(w.box.h, 1) * 0.5), w.box.x))
    cands: list[tuple[float, Box]] = []
    for i in range(len(ws)):
        for n in range(max(1, qn - 1), qn + 2):
            run = ws[i:i + n]
            if len(run) < n:
                break
            if n > 1 and any(abs(r.box.cy - run[0].box.cy) > max(run[0].box.h, 1) * 0.6 for r in run):
                break
            text = _norm(" ".join(r.text for r in run))
            score = SequenceMatcher(None, q, text).ratio()
            if strict:
                if text == q:
                    score = 1.0
                elif len(q) < 5:
                    score = 0.0         # a short word is either exactly right or a different word
            elif q in text.split() or (len(q) > 3 and q in text):
                score = max(score, 0.9)
            if score >= (STRICT_SCORE if strict else OCR_MIN_SCORE):
                x0, y0 = min(r.box.x for r in run), min(r.box.y for r in run)
                x1, y1 = max(r.box.x2 for r in run), max(r.box.y2 for r in run)
                cands.append((score, Box(x0, y0, x1 - x0, y1 - y0, run[0].box.screen, "ocr")))
    if not cands:
        return None
    best = max(s for s, _ in cands)
    good = [b for s, b in cands if s >= best - 0.08]
    uniq: list[Box] = []
    for b in good:
        if not any(abs(b.x - u.x) < 2 and abs(b.y - u.y) < 2 for u in uniq):
            uniq.append(b)
    if near is not None:
        uniq.sort(key=lambda b: (b.cx - near[0]) ** 2 + (b.cy - near[1]) ** 2)
    return uniq[min(max(nth, 1), len(uniq)) - 1]


def _to_layout(shot: ShotMap, x: float, y: float, w: float, h: float) -> Box | None:
    try:
        parts = shot.rect(x, y, max(w, 1), max(h, 1))
    except ValueError:
        return None
    if not parts:
        return None
    b = max(parts, key=lambda p: p.w * p.h)
    return Box(b.x, b.y, b.w, b.h, shot.name, "ocr")


def words_from_tsv(tsv: str, shot: ShotMap) -> list[Word]:
    """Tesseract TSV (screenshot px, conf 0-100) -> Words in layout points (conf 0-1)."""
    out = []
    for r in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        try:
            txt, conf = (r.get("text") or "").strip(), float(r.get("conf", -1))
            if not txt or conf < 0:
                continue
            b = _to_layout(shot, *(float(r[k]) for k in ("left", "top", "width", "height")))
            if b:
                out.append(Word(txt, b, conf / 100.0))
        except (ValueError, KeyError, TypeError):
            continue
    return out


def words_from_data(data: dict, shot: ShotMap) -> list[Word]:
    """pytesseract.image_to_data(output_type=DICT) -> Words."""
    out = []
    n = len(data.get("text", []))
    for i in range(n):
        try:
            txt, conf = str(data["text"][i]).strip(), float(data["conf"][i])
            if not txt or conf < 0:
                continue
            b = _to_layout(shot, data["left"][i], data["top"][i], data["width"][i], data["height"][i])
            if b:
                out.append(Word(txt, b, conf / 100.0))
        except (ValueError, KeyError, TypeError, IndexError):
            continue
    return out


def words_from_rapid(result, shot: ShotMap) -> list[Word]:
    """rapidocr result [[quad, text, conf], ...] (a text line each) -> one Word per whitespace-separated token, the
    line box split in proportion to character count so a single word can still be targeted."""
    out = []
    for item in result or []:
        try:
            quad, txt, conf = item[0], str(item[1]).strip(), float(item[2])
            if not txt:
                continue
            if len(item) > 3 and item[3]:       # the GPU worker sends each word with its own box
                for wd, wx0, wy0, wx1, wy1, wc in item[3]:
                    b = _to_layout(shot, wx0, wy0, wx1 - wx0, wy1 - wy0)
                    if b:
                        out.append(Word(str(wd), b, float(wc)))
                continue
            xs, ys = [p[0] for p in quad], [p[1] for p in quad]
            x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
            toks = txt.split()
            total = max(1, sum(len(t) for t in toks) + len(toks) - 1)
            cur = 0
            for t in toks:
                tx0 = x0 + (x1 - x0) * cur / total
                tx1 = x0 + (x1 - x0) * (cur + len(t)) / total
                cur += len(t) + 1
                b = _to_layout(shot, tx0, y0, tx1 - tx0, y1 - y0)
                if b:
                    out.append(Word(t, b, conf))
        except (ValueError, TypeError, IndexError, KeyError):
            continue
    return out


def words_from_rapid_layout(result, shot: ShotMap, scale: float) -> list[Word]:
    """words_from_rapid for a grab of the whole monitor (image px; scale = image px per layout point)."""
    out = []
    for w in words_from_rapid(result, ShotMap.plain(shot.name, 0, 0, shot.w * scale, shot.h * scale)):
        b = w.box
        out.append(Word(w.text, Box(shot.x + b.x / scale, shot.y + b.y / scale, max(b.w / scale, 1.0),
                                    max(b.h / scale, 1.0), shot.name, "ocr"), w.conf))
    return out


def gpu_words(image_path: str, shot: ShotMap) -> list[Word] | None:
    """The screenshot read on the GPU (warm worker), or None when that is not available right now."""
    try:
        from . import gpu_ocr
        lines = gpu_ocr.engine().read(image_path)
    except Exception:  # noqa: BLE001
        return None
    return None if lines is None else words_from_rapid(lines, shot)


def auto_backend(image_path: str, shot: ShotMap, timeout: float = 12.0) -> list[Word]:
    """GPU first, tesseract when there is no usable GPU worker (or it is still loading)."""
    got = gpu_words(image_path, shot)
    return got if got is not None else tesseract_backend(image_path, shot, timeout)


def tesseract_backend(image_path: str, shot: ShotMap, timeout: float = 12.0) -> list[Word]:
    exe = shutil.which("tesseract")
    if not (exe and image_path):
        return []
    try:
        tsv = subprocess.run([exe, image_path, "-", "--psm", "11", "tsv"], capture_output=True, text=True,
                             timeout=timeout, encoding="utf-8", errors="replace").stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return words_from_tsv(tsv, shot)


class OcrResolver:
    """Lazy, cached OCR for one screenshot. `backend()` returns the Words; it runs once and only when asked."""

    def __init__(self, backend: Callable[[], list[Word]] | None, screen: str = ""):
        self.backend, self.screen, self._words = backend, screen, None

    def words(self) -> list[Word]:
        if self._words is None:
            try:
                self._words = list(self.backend()) if self.backend else []
            except Exception:  # noqa: BLE001  (an OCR crash must not break drawing)
                self._words = []
        return self._words

    def find(self, text: str, near=None, nth: int = 1) -> Box | None:
        return match_words(text, self.words(), near, nth)
