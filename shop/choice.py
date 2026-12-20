# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""The variant question: when a search has several real answers (500 ml or 1 L, two brands, packs), Nimbus lists the
actual options from the page as a numbered list and the user answers by voice or click.

Pure functions, no I/O. The spoken or typed answer is read here:
  a number ("1", "one", "number 2", "the second one", "2nd", Hindi "ek", "do", "teen", "char")   -> that option
  a size or brand ("1 litre", "the Amul one")                                                  -> the one option it fits
  "cancel", "stop", "never mind"                                                                -> the order ends
  anything else ("no, get Mother Dairy toned milk", "actually curd")                           -> a new search on the same site
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional, Sequence
from urllib.parse import urlsplit

from .intent import extract_units, format_money

MAX_OPTIONS = 5
IMAGE_MAX = 400


def clean_image_url(value: Any) -> str:
    """A product photo address from the page: https only, a real public host, no credentials, bounded. Anything else is ''."""
    if not isinstance(value, str):
        return ""
    u = value.strip()
    if not u or len(u) > IMAGE_MAX or re.search(r"[\s\x00-\x1f\x7f]", u):
        return ""
    try:
        sp = urlsplit(u)
        host = (sp.hostname or "").lower()
    except ValueError:
        return ""
    if sp.scheme != "https" or not host or sp.username or sp.password:
        return ""
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".test", ".invalid")) or "." not in host:
        return ""
    if re.fullmatch(r"[\d.]+", host) or ":" in host:        # a bare IPv4 or IPv6 address
        return ""
    return u


@dataclass(frozen=True)
class Option:
    name: str
    size: str
    price_paise: int
    image: str = ""

    def spoken(self) -> str:
        bits = [self.name] if not self.size or self.size.lower() in self.name.lower() else [f"{self.name}, {self.size}"]
        return f"{bits[0]}, {format_money(self.price_paise)}"

    def note(self) -> str:
        return " · ".join(x for x in (self.size if self.size.lower() not in self.name.lower() else "", format_money(self.price_paise)) if x)


def distinct(ranked: Sequence[Any]) -> list[Any]:
    """Candidates (best first, as shop.cart.pick_best ranks them) -> at most five, duplicates dropped."""
    out: list[Any] = []
    seen: set[str] = set()
    for r in ranked:
        c = r[0] if isinstance(r, (tuple, list)) else r
        key = f"{c.title.lower()}|{c.unit_text.lower()}|{c.unit_price_paise}"
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
        if len(out) >= MAX_OPTIONS:
            break
    return out


def options_from(cands: Sequence[Any]) -> list[Option]:
    return [Option(c.title[:80], c.unit_text[:30], c.unit_price_paise, getattr(c, "image", "") or "") for c in cands]


def question_text(item_query: str, options: Sequence[Option]) -> str:
    """The one sentence spoken: short, numbered, ends as a question so the voice gate expects a short answer."""
    parts = [f"{i}, {o.spoken()}" for i, o in enumerate(options, 1)]
    return f"I found {len(options)} for {item_query[:40]}. " + ". ".join(parts) + ". Which one?"


# ---------------------------------------------------------------- reading the answer
_NUMBERS = {"1": 1, "one": 1, "ek": 1, "एक": 1, "first": 1, "1st": 1, "pehla": 1, "pehle": 1, "pehli": 1, "पहला": 1,
            "2": 2, "two": 2, "do": 2, "दो": 2, "second": 2, "2nd": 2, "dusra": 2, "doosra": 2, "dusri": 2, "दूसरा": 2,
            "3": 3, "three": 3, "teen": 3, "तीन": 3, "third": 3, "3rd": 3, "teesra": 3, "tisra": 3, "तीसरा": 3,
            "4": 4, "four": 4, "char": 4, "chaar": 4, "चार": 4, "fourth": 4, "4th": 4, "chautha": 4, "chauthi": 4, "चौथा": 4,
            "6": 6, "six": 6, "7": 7, "seven": 7, "8": 8, "eight": 8, "9": 9, "nine": 9, "10": 10, "ten": 10,
            "5": 5, "five": 5, "paanch": 5, "panch": 5, "पांच": 5, "fifth": 5, "5th": 5, "paanchva": 5, "panchva": 5}
_LAST = {"last", "final", "aakhri", "akhri", "आखिरी"}
_YES_FIRST = {"yes", "yeah", "yep", "ok", "okay", "haan", "han", "ha", "sure", "this", "that", "theek", "thik", "hanji", "haanji"}
_FILL = {"the", "a", "an", "number", "no", "nbr", "num", "option", "choice", "pick", "choose", "take", "get", "want", "i", "ill",
         "i'll", "id", "i'd", "like", "go", "with", "please", "wala", "wali", "wale", "one", "ji", "hmm", "um", "uh", "item",
         "product", "dena", "de", "karo", "kar", "ye", "yeh", "woh", "wo", "us", "usko", "this", "that", "for", "me",
         "let's", "lets", "so", "and", "ok", "okay", "yes", "haan", "han"}
_GO_AHEAD = re.compile(r"^\W*(?:do it|go ahead|go for it|that one|this one|sounds good)\W*$", re.I)
_CANCEL = re.compile(r"^\W*(?:cancel|stop|never ?mind|forget it|leave it|no thanks?|not now|nothing|none|"
                     r"rehne do|rehne de|chhodo|chodo|mat karo|nahi|nahin|nope|no|ruk jao|ruko|band karo)\W*$", re.I)
_LEAD = re.compile(r"^\W*(?:no|nope|nah|nahi|actually|hmm+|um+|uh+|wait|instead|rather|nahin|arre|sorry|well|okay|ok|please|i\s+want|"
                   r"i'd\s+like|i\s+would\s+like|get\s+me|get|show\s+me|search\s+for|find\s+me|find|give\s+me|buy|order|add|"
                   r"let'?s\s+(?:get|do)|make\s+it|i\s+meant|i\s+mean|then|now|try|the)\b[\s,.:;-]*", re.I)
_INTENT_LEAD = re.compile(r"^\W*(?:no|nope|nah|nahi|nahin|actually|instead|rather|i\s+want|i'd\s+like|i\s+would\s+like|get\s+me|get|"
                          r"show\s+me|search\s+for|find\s+me|find|give\s+me|buy|order|add|make\s+it|i\s+meant|i\s+mean|try)\b", re.I)
_SIZE_WORD = re.compile(r"\b(?:ml|l|ltr|ltrs|lt|litre|litres|liter|liters|millilitre|milliliter|g|gm|gms|gram|grams|kg|kgs|kilo|"
                        r"kilogram|pack|packs|pc|pcs|piece|pieces)\b", re.I)
_STOP = {"the", "a", "an", "one", "wala", "wali", "wale", "please", "i", "want", "get", "take", "pick", "choose", "with", "of",
         "pack", "packs", "in", "and", "or", "milk", "no", "yes", "ok", "okay", "from", "for", "me", "it", "this", "that"}


def _words(s: str) -> list[str]:
    return re.findall(r"[\w'ऀ-ॿ]+", s.lower())


def _number_pick(text: str, n: int) -> Optional[int]:
    """0-based index when the whole answer is about position, else None. 'do' and 'one' are numbers only when nothing else is said."""
    ws = _words(text)
    if not ws:
        return None
    if _SIZE_WORD.search(text) and re.search(r"\d", text):
        return None                                     # "1 litre": a size, not a position
    if _GO_AHEAD.match(text.strip()):
        return 0
    if any(w in _LAST for w in ws) and all(w in _LAST or w in _FILL for w in ws):
        return n - 1
    nums = [w for w in ws if w in _NUMBERS]
    if len(nums) > 1:
        nums = [w for w in nums if w != "one"] or nums     # "the second one": "one" is a pronoun here
    if len(nums) == 1 and _NUMBERS[nums[0]] > n and all(w in _NUMBERS or w in _FILL for w in ws):
        return -1                                       # "five" with four options: a position that is not there
    rest = [w for w in ws if w not in _NUMBERS and w not in _FILL]
    if rest:
        return None
    if len(nums) == 1 and 1 <= _NUMBERS[nums[0]] <= n:
        return _NUMBERS[nums[0]] - 1
    if not nums and ws and all(w in _YES_FIRST or w in _FILL for w in ws) and any(w in _YES_FIRST for w in ws):
        return 0                                        # "yes" / "this one": the highlighted first option
    if len(nums) > 1 and len(set(_NUMBERS[w] for w in nums)) == 1 and 1 <= _NUMBERS[nums[0]] <= n:
        return _NUMBERS[nums[0]] - 1
    return None


def _size_pick(text: str, options: Sequence[Option]) -> Optional[int]:
    want = extract_units(text)
    if not want:
        return None
    hits = []
    for i, o in enumerate(options):
        have = extract_units(o.size + " " + o.name)
        if any(w == h for w in want for h in have):
            hits.append(i)
    return hits[0] if len(hits) == 1 else None


def _brand_pick(text: str, options: Sequence[Option]) -> Optional[int]:
    said = {w for w in _words(text) if w not in _STOP and w not in _FILL and len(w) > 2 and not w.isdigit()}
    if not said:
        return None
    hits = [i for i, o in enumerate(options) if said & set(_words(o.name))]
    if len(hits) == 1 and said <= set(_words(options[hits[0]].name)):
        return hits[0]
    return None


def new_query(text: str, base_query: str) -> str:
    """'no, get Mother Dairy toned milk' -> 'Mother Dairy toned milk'. A bare size ('2 litre') is added to the base query."""
    t = text.strip()
    for _ in range(4):
        t2 = _LEAD.sub("", t, count=1)
        if t2 == t:
            break
        t = t2
    t = re.sub(r"\s+", " ", t).strip(" .,!?")
    t = re.sub(r"\s+(?:one|wala|wali|wale|please)$", "", t, flags=re.I).strip()      # "the Amul one" -> "Amul"
    if not t:
        return ""
    ws = _words(t)
    if ws and all(w.isdigit() or _SIZE_WORD.fullmatch(w) or w in _FILL for w in ws):
        base = re.sub(r"\b\d+(?:\.\d+)?\s*(?:ml|l|ltr|litre|liter|g|gm|kg|pack|pcs?)\b", "", base_query, flags=re.I).strip()
        return f"{base} {t}".strip()[:120]
    return t[:120]


@dataclass(frozen=True)
class Reading:
    kind: str                   # "pick" | "refine" | "cancel" | "unclear"
    index: int = -1             # pick: 0-based
    query: str = ""             # refine: what to search for now


def interpret(text: str, options: Sequence[Option], base_query: str) -> Reading:
    t = (text or "").strip()
    if not t or not options:
        return Reading("unclear")
    if _CANCEL.match(t):
        return Reading("cancel")
    i = _number_pick(t, len(options))
    if i == -1:
        return Reading("unclear")
    if i is not None:
        return Reading("pick", i)
    i = _size_pick(t, options)
    if i is not None:
        return Reading("pick", i)
    want = extract_units(t)
    if want:                                            # "Nandini 1 litre": the size narrows, the brand picks
        sub = [i for i, o in enumerate(options) if any(w == h for w in want for h in extract_units(o.size + " " + o.name))]
        rest = re.sub(r"\d+(?:\.\d+)?\s*[a-z]*", " ", t.lower())
        j = _brand_pick(rest, [options[i] for i in sub]) if len(sub) > 1 else None
        if j is not None:
            return Reading("pick", sub[j])
    stripped = _LEAD.sub("", t, count=1)
    i = _brand_pick(stripped if _words(stripped) else t, options)
    if i is not None and len(_words(stripped)) <= 4:
        return Reading("pick", i)
    # A different product needs a sign that it is one (live 2026-12-21: "People are on stage." from a video playing nearby
    # was taken as the answer and searched for): a lead like "no / actually / instead / get / order / find", a size or
    # number, or a word shared with what was asked for or with the options. Anything else: keep waiting for the answer.
    tl = t.lower()
    shared = set(_words(base_query.lower()) + [w for o in options for w in _words((o.name + " " + o.size).lower())]) - _FILL
    if not (_INTENT_LEAD.match(t) or _SIZE_WORD.search(tl) or re.search(r"\d", tl) or (set(_words(tl)) & shared)):
        return Reading("unclear")
    q = new_query(t, base_query)
    return Reading("refine", query=q) if q else Reading("unclear")


# ---------------------------------------------------------------- the extras question
EXTRAS_OPTIONS = ("Remove them", "Keep them and order everything", "Stop")


def extras_options() -> list[Option]:
    """Three fixed answers as choice rows (no price: the note stays empty)."""
    return [Option(t, "", 0) for t in EXTRAS_OPTIONS]


def extras_text(extras: Sequence[Any]) -> str:
    """What the cart holds beyond the order: "Name x2 (Rs 50), Name x1 (Rs 20)". `extras` are shop.cart.ExtraLine."""
    return ", ".join(f"{e.name[:50]} x{e.quantity} ({format_money(e.price_paise)})" for e in list(extras)[:5]) + (
        f" and {len(extras) - 5} more" if len(extras) > 5 else "")


def extras_question(extras: Sequence[Any]) -> str:
    """The one sentence spoken: short, numbered, ends as a question so the voice gate expects a short answer."""
    return (f"Your cart also has: {extras_text(extras)}. 1, remove them. 2, keep them and order everything. 3, stop. Which one?")


def read_extras_answer(text: str) -> Reading:
    """Spoken answer to the extras question -> Reading("pick", 0|1|2) or cancel/unclear. Never a new search: "something else" is unclear."""
    t = (text or "").strip().lower()
    if not t:
        return Reading("unclear")
    neg = bool(re.search(r"\b(don'?t|do not|dont|not|never|no need)\b", t))
    keep = bool(re.search(r"\b(keep (them|it|those|everything|all)|order (everything|it all|all of it|all)|leave (them|it))\b|^keep$", t))
    drop = bool(re.search(r"\b(remove|delete|take (them |it )?out|get rid|hata|hatao|nikal)\b", t))
    if keep and drop:                                    # both words: unclear, ask again (never guess toward ordering more)
        return Reading("unclear")
    if (keep or drop) and neg:                           # "don't remove them" is not an answer to any of the three
        return Reading("cancel") if re.search(r"\b(stop|cancel|never ?mind|forget it)\b", t) else Reading("unclear")
    if keep:
        return Reading("pick", 1)
    if drop:
        return Reading("pick", 0)
    if re.search(r"\b(stop|cancel|never ?mind|forget it|no)\b", t):
        return Reading("cancel")
    opts = extras_options()
    r = interpret(t, opts, "")
    if r.kind == "pick":
        return r
    if r.kind == "cancel":
        return r
    return Reading("unclear")
