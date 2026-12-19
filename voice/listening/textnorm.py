"""Pure text utilities for the listening stack (stdlib only, no I/O at import).

norm / tokens / script_of / translit_hi / rom_variants / fuzzy_name / overlap /
fix_names / strip_hint_echo, plus number helpers (words_to_digits, digits_to_words).
All hot-path functions are well under 1 ms for ~30 words.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import unicodedata
from typing import Dict, Iterable, List, Optional, Set, Tuple

__all__ = [
    "norm", "tokens", "script_of", "translit_hi", "rom_variants", "fuzzy_name",
    "is_name", "jaro_winkler", "overlap", "fix_names", "load_names", "names_table",
    "strip_hint_echo", "words_to_digits", "digits_to_words", "HINT_WORDS",
    "NAMES_ENV", "default_names_path",
]

# --------------------------------------------------------------------------
# numbers 0-20
# --------------------------------------------------------------------------
_EN_NUM = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
           "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
           "seventeen", "eighteen", "nineteen", "twenty"]
_HI_NUM_LAT = ["shunya", "ek", "do", "teen", "chaar", "paanch", "chhe", "saat", "aath", "nau",
               "das", "gyarah", "barah", "terah", "chaudah", "pandrah", "solah", "satrah",
               "atharah", "unnis", "bees"]
_HI_NUM_DEV = [["शून्य"], ["एक"], ["दो"], ["तीन"], ["चार"], ["पाँच", "पांच"], ["छह", "छः", "छे", "छ"],
               ["सात"], ["आठ"], ["नौ"], ["दस"], ["ग्यारह"], ["बारह"], ["तेरह"], ["चौदह"],
               ["पंद्रह", "पन्द्रह"], ["सोलह"], ["सत्रह"], ["अठारह"], ["उन्नीस"], ["बीस"]]
_HI_LAT_EXTRA = {"char": 4, "panch": 5, "paanch": 5, "chhah": 6, "che": 6, "chhe": 6, "chhah": 6,
                 "sat": 7, "aat": 8, "ath": 8, "gyaarah": 11, "baarah": 12, "pandra": 15,
                 "pandraah": 15, "bis": 20, "zero": 0, "shunya": 0, "shoonya": 0}
_AMBIG_LAT = {"do", "teen"}  # real English words; only converted in Devanagari form


def _nfc_no_nukta(s: str) -> str:
    return unicodedata.normalize("NFKC", s).replace("़", "")


_W2D: Dict[str, str] = {}
_AMBIG_W2D: Dict[str, str] = {}
for _i, _w in enumerate(_EN_NUM):
    _W2D[_w] = str(_i)
for _i, _w in enumerate(_HI_NUM_LAT):
    (_AMBIG_W2D if _w in _AMBIG_LAT else _W2D)[_w] = str(_i)
for _w, _i in _HI_LAT_EXTRA.items():
    _W2D[_w] = str(_i)
for _i, _ws in enumerate(_HI_NUM_DEV):
    for _w in _ws:
        _W2D[_nfc_no_nukta(_w)] = str(_i)
_D2W_EN = {str(i): w for i, w in enumerate(_EN_NUM)}
_D2W_HI = {str(i): w for i, w in enumerate(_HI_NUM_LAT)}


def words_to_digits(text: str, ambiguous: bool = False) -> str:
    """Replace number words 0-20 (en, hi latin, hi devanagari) with digits.

    Ambiguous latin hindi words ('do', 'teen') are kept unless ambiguous=True.
    Works on whitespace-separated tokens; other text is untouched.
    """
    out = []
    for t in text.split():
        k = t.lower()
        v = _W2D.get(k)
        if v is None and ambiguous:
            v = _AMBIG_W2D.get(k)
        out.append(v if v is not None else t)
    return " ".join(out)


def digits_to_words(text: str, lang: str = "en") -> str:
    """Replace standalone integers 0-20 with words ('en' or 'hi')."""
    table = _D2W_HI if lang == "hi" else _D2W_EN
    return " ".join(table.get(t, t) if t.isascii() else t for t in text.split())


# --------------------------------------------------------------------------
# norm
# --------------------------------------------------------------------------
_APOS = {"'", "’", "‘", "`", "ʼ"}
_DROP_CAT = {"Cf", "Cc", "Co", "Cs", "Cn"}  # format / control chars (ZWJ etc.) removed


def _norm_once(text: str, numbers: bool) -> str:
    s = unicodedata.normalize("NFKC", text)
    out: List[str] = []
    for ch in s:
        if ch in _APOS:
            continue  # don't -> dont
        if ch.isalnum() or unicodedata.category(ch)[0] == "M":
            if ch == "़":  # nukta: drop so ज़/ज match
                continue
            if unicodedata.category(ch) == "Nd" and not ch.isascii():
                out.append(str(unicodedata.digit(ch, 0)))
                continue
            out.append(ch.lower())
            continue
        cat = unicodedata.category(ch)
        if cat in _DROP_CAT:
            if ch in "\t\n\r\x0b\x0c\x85":
                out.append(" ")
            continue
        out.append(" ")  # punctuation, symbols, emoji, music notes, spaces
    res = " ".join("".join(out).split())
    if numbers:
        res = words_to_digits(res)
    return res


def norm(text: str, numbers: bool = True) -> str:
    """Canonical comparison form: NFKC, lowercase, no punctuation/emoji/notes,
    single spaces, number words 0-20 -> digits (en/hi). Idempotent."""
    if not text:
        return ""
    cur = text
    for _ in range(4):  # NFKC/lower can re-compose after removals; iterate to fixpoint
        nxt = _norm_once(cur, numbers)
        if nxt == cur:
            return nxt
        cur = nxt
    return cur


def tokens(text: str, numbers: bool = True) -> List[str]:
    return norm(text, numbers).split()


# --------------------------------------------------------------------------
# script
# --------------------------------------------------------------------------
def script_of(text: str) -> str:
    """'latin' | 'devanagari' | 'mixed' (no letters at all -> 'latin')."""
    lat = dev = 0
    for ch in text:
        o = ord(ch)
        if 0x0900 <= o <= 0x097F or 0xA8E0 <= o <= 0xA8FF:
            if ch.isalpha():
                dev += 1
        elif ch.isalpha():
            lat += 1
    if dev and lat:
        return "mixed"
    return "devanagari" if dev else "latin"


# --------------------------------------------------------------------------
# devanagari -> romanization
# --------------------------------------------------------------------------
_HI_WORDS = {
    "रुको": "ruko", "रुक": "ruk", "रुकिए": "rukiye", "रुकिये": "rukiye", "ठहरो": "ruko",
    "ठहर": "ruk", "रोको": "roko", "रोक": "rok", "बस": "bas", "खोलो": "kholo", "खोल": "khol",
    "खोलिए": "kholiye", "बंद": "band", "बन्द": "band", "करो": "karo", "कर": "kar",
    "करना": "karna", "आवाज़": "awaaz", "आवाज": "awaaz", "कम": "kam", "ज़्यादा": "zyada",
    "ज्यादा": "zyada", "बढ़ाओ": "badhao", "बढ़ा": "badha", "घटाओ": "ghatao", "एक": "ek",
    "दो": "do", "तीन": "teen", "चार": "chaar", "पाँच": "paanch", "पांच": "paanch",
    "मिनट": "minute", "सुनो": "suno", "चुप": "chup", "हाँ": "haan", "हां": "haan",
    "नहीं": "nahi", "नही": "nahi", "निम्बस": "nimbus", "निंबस": "nimbus", "निम्बुस": "nimbus",
    "चलाओ": "chalao", "चालू": "chalu", "गाना": "gaana", "गाने": "gaane", "वापस": "wapas",
    "अगला": "agla", "पिछला": "pichla", "थोड़ा": "thoda", "ज़ोर": "zor", "और": "aur",
    "मत": "mat", "क्या": "kya", "है": "hai", "को": "ko", "का": "ka", "की": "ki", "में": "mein",
    "से": "se", "पर": "par", "यह": "yeh", "ये": "ye", "वो": "wo", "मैं": "main", "तुम": "tum",
    "आप": "aap", "मुझे": "mujhe", "जी": "ji", "ठीक": "theek", "सही": "sahi", "बजाओ": "bajao",
    "खेलो": "khelo", "सेकंड": "second", "घंटा": "ghanta", "ज़रा": "zara", "ज़रा": "zara",
    "रखो": "rakho", "हटाओ": "hatao", "जाओ": "jao", "बताओ": "batao", "दिखाओ": "dikhao",
    "पॉज़": "pause", "प्ले": "play", "स्टॉप": "stop", "वॉल्यूम": "volume", "म्यूट": "mute",
    "यूट्यूब": "youtube", "स्पॉटिफ़ाई": "spotify", "क्लाउड": "claude", "डिस्कॉर्ड": "discord",
}
_HI_WORDS = {_nfc_no_nukta(k): v for k, v in _HI_WORDS.items()}

_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j",
    "झ": "jh", "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t",
    "थ": "th", "द": "d", "ध": "dh", "न": "n", "प": "p", "फ": "ph", "ब": "b", "भ": "bh",
    "म": "m", "य": "y", "र": "r", "ल": "l", "ळ": "l", "व": "v", "श": "sh", "ष": "sh",
    "स": "s", "ह": "h",
}
_NUKTA_CONS = {"ज": "z", "फ": "f", "क": "q", "ख": "kh", "ग": "g", "ड": "r", "ढ": "rh"}
_VOW = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri", "ए": "e",
        "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ऍ": "e"}
_MATRA = {"ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "ृ": "ri", "े": "e", "ै": "ai",
          "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e"}
_VIRAMA = "्"
_DEV_RUN = re.compile(r"[ऀ-ॿ]+")
_DIGITS_DEV = {chr(0x966 + i): str(i) for i in range(10)}


def _translit_word(w: str) -> str:
    key = _nfc_no_nukta(w)
    hit = _HI_WORDS.get(key)
    if hit is not None:
        return hit
    d = unicodedata.normalize("NFD", w)  # splits क़ -> क + nukta
    units: List[List] = []  # [text, inherent_a?]
    i, n = 0, len(d)
    while i < n:
        ch = d[i]
        nukta = i + 1 < n and d[i + 1] == "़"
        if ch in _CONS:
            base = _NUKTA_CONS.get(ch, _CONS[ch]) if nukta else _CONS[ch]
            i += 2 if nukta else 1
            if i < n and d[i] == _VIRAMA:
                units.append([base, False])
                i += 1
            elif i < n and d[i] in _MATRA:
                units.append([base + _MATRA[d[i]], False])
                i += 1
            else:
                units.append([base + "a", True])
            continue
        if ch in _VOW:
            units.append([_VOW[ch], False])
        elif ch in ("ं", "ँ"):  # anusvara / chandrabindu
            if units and units[-1][1]:
                units[-1][1] = False
                units[-1][0] = units[-1][0][:-1] + "a"
            units.append(["n", False])
        elif ch == "ः":
            units.append(["h", False])
        elif ch in _DIGITS_DEV:
            units.append([_DIGITS_DEV[ch], False])
        elif ch in ("़", _VIRAMA, "‍", "‌"):
            pass
        i += 1
    # schwa deletion at word end (kamal, band)
    if len(units) > 1 and units[-1][1]:
        units[-1][0] = units[-1][0][:-1]
    return "".join(u[0] for u in units)


def translit_hi(text: str) -> str:
    """Devanagari -> tolerant lowercase romanization; other text passes through."""
    if not text:
        return ""
    return _DEV_RUN.sub(lambda m: _translit_word(m.group(0)), unicodedata.normalize("NFC", text)).lower()


_RV_SUBS = (
    ("aa", "a"), ("ee", "i"), ("ii", "i"), ("oo", "u"), ("uu", "u"), ("ou", "u"), ("au", "o"),
    ("ai", "e"), ("ey", "e"), ("ay", "e"), ("ye", "i"), ("o", "u"), ("e", "i"),
)
_RV_CONS = (("w", "v"), ("z", "j"), ("ph", "f"), ("chh", "ch"), ("sh", "s"), ("kh", "k"),
            ("gh", "g"), ("dh", "d"), ("th", "t"), ("bh", "b"), ("jh", "j"), ("q", "k"), ("c", "k"))
_DEDUP = re.compile(r"(.)\1+")


def _squash(s: str) -> str:
    for a, b in _RV_SUBS:
        s = s.replace(a, b)
    return _DEDUP.sub(r"\1", s)


def rom_variants(word: str) -> Set[str]:
    """Tolerant forms of one word for reverse matching: ruko/rukko/roko share a form.

    Two words match if rom_variants(a) & rom_variants(b) is non-empty."""
    if not word:
        return set()
    w = norm(word, numbers=False)
    if script_of(w) != "latin":
        w = norm(translit_hi(w), numbers=False)
    w = w.replace(" ", "")
    if not w:
        return set()
    out = {w}
    ded = _DEDUP.sub(r"\1", w)
    out.add(ded)
    sq = _squash(w)
    out.add(sq)
    c = sq
    for a, b in _RV_CONS:
        c = c.replace(a, b)
    out.add(_DEDUP.sub(r"\1", c))
    if len(ded) > 3 and ded.endswith("a"):  # trailing schwa: kama/kam
        out.add(ded[:-1])
    return out


# --------------------------------------------------------------------------
# fuzzy name matching
# --------------------------------------------------------------------------
def jaro_winkler(a: str, b: str, p: float = 0.1) -> float:
    if a == b:
        return 1.0
    la, lb = len(a), len(b)
    if not la or not lb:
        return 0.0
    rng = max(max(la, lb) // 2 - 1, 0)
    ma = [False] * la
    mb = [False] * lb
    m = 0
    for i in range(la):
        lo, hi = max(0, i - rng), min(i + rng + 1, lb)
        for j in range(lo, hi):
            if not mb[j] and a[i] == b[j]:
                ma[i] = mb[j] = True
                m += 1
                break
    if not m:
        return 0.0
    t = 0
    k = 0
    for i in range(la):
        if ma[i]:
            while not mb[k]:
                k += 1
            if a[i] != b[k]:
                t += 1
            k += 1
    t //= 2
    jaro = (m / la + m / lb + (m - t) / m) / 3
    pre = 0
    for x, y in zip(a[:4], b[:4]):
        if x != y:
            break
        pre += 1
    return jaro + pre * p * (1 - jaro)


_PHON_MAP = {"v": "b", "w": "b", "p": "b", "m": "n", "z": "s", "c": "k", "q": "k", "x": "ks",
             "f": "b", "d": "t", "g": "k", "j": "s"}
_VOWELS = set("aeiouy")


def _phon(s: str) -> str:
    out: List[str] = []
    for ch in s:
        if ch in _VOWELS:
            ch = "a"
        else:
            ch = _PHON_MAP.get(ch, ch)
        if not out or out[-1] != ch:
            out.append(ch)
    return "".join(out)


def _name_key(tok: str) -> str:
    t = norm(tok, numbers=False)
    if script_of(t) != "latin":
        t = norm(translit_hi(t), numbers=False)
    return "".join(ch for ch in t if ch.isalpha())  # 'nim bus' -> 'nimbus'


def fuzzy_name(token: str, target: str = "nimbus", thr: float = 0.78) -> float:
    """Similarity 0..1 of a (possibly misheard / split / Devanagari) token to a name.

    max(Jaro-Winkler on letters, phonetic-collapsed JW). Compare to `thr`
    (see is_name). Spaces are ignored so 'nim bus' == 'nimbus'."""
    a, b = _name_key(token), _name_key(target)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    s1 = jaro_winkler(a, b)
    pa, pb = _phon(a), _phon(b)
    s2 = 0.97 if pa == pb else jaro_winkler(pa, pb) * 0.95
    # same shape but different last consonant (number vs nimbus) is not the name
    if a[-1] not in _VOWELS and b[-1] not in _VOWELS and a[-1] != b[-1] and pa[-1:] != pb[-1:]:
        s2 *= 0.85
    score = max(s1, s2)
    # Jaro-Winkler alone accepts numbers/minus/nimble/newbies (all >= 0.85) for "nimbus",
    # i.e. any TV line with those words would wake the assistant. Gate on real letter edits:
    # one edit always passes, two only when first and last letter agree (nimbas, nembuz).
    # Misheard names beyond that belong in the mishear table (fix_names), not here.
    if score >= thr and not _edit_gate(a, b):
        return min(score, thr - 0.01)
    return score


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


_CANON = str.maketrans({"z": "s", "w": "v", "c": "k", "q": "k"})


def _edit_gate(a: str, b: str) -> bool:
    x, y = a.translate(_CANON), b.translate(_CANON)
    d = _lev(x, y)
    if d <= 1:
        return True
    return d == 2 and len(y) >= 5 and x[0] == y[0] and x[-1] == y[-1]


def is_name(token: str, target: str = "nimbus", thr: float = 0.78) -> bool:
    return fuzzy_name(token, target, thr) >= thr


# --------------------------------------------------------------------------
# overlap (selfvoice)
# --------------------------------------------------------------------------
_OVERLAP_MAX_TOK = 120


def overlap(a: str, b: str) -> float:
    """max(token Jaccard, difflib ratio, longest common token run / shorter length).

    Order-insensitive enough to catch partial/garbled echoes of TTS text; a
    single shared token against a long text is down-weighted. difflib is
    quadratic, so a side longer than _OVERLAP_MAX_TOK tokens is scanned in
    overlapping windows (best window wins) instead of being compared whole:
    a minute-long TTS paragraph cannot stall the decision thread, and a short
    heard phrase is still found wherever in the paragraph it was spoken."""
    ta, tb = norm(a).split(), norm(b).split()
    if not ta or not tb:
        return 0.0
    cap = _OVERLAP_MAX_TOK
    if len(ta) > cap and len(tb) > cap:
        ta, tb = ta[:cap], tb[:cap]
    for short, long_ in ((ta, tb), (tb, ta)):
        if len(long_) > cap:
            win = max(cap // 2, min(cap, len(short) * 2))
            step = max(1, win // 2)
            best = 0.0
            for i in range(0, len(long_), step):
                best = max(best, _overlap_tokens(short, long_[i:i + win]))
                if i + win >= len(long_):
                    break
            return best
    return _overlap_tokens(ta, tb)


def _overlap_tokens(ta: List[str], tb: List[str]) -> float:
    na, nb = " ".join(ta), " ".join(tb)
    sa, sb = set(ta), set(tb)
    jac = len(sa & sb) / len(sa | sb)
    ratio = difflib.SequenceMatcher(None, na, nb, autojunk=False).ratio()
    m = difflib.SequenceMatcher(None, ta, tb, autojunk=False).find_longest_match(0, len(ta), 0, len(tb))
    shorter = min(len(ta), len(tb))
    run = m.size / shorter
    if m.size < 2 and max(len(ta), len(tb)) > 3:
        run *= 0.5
    return max(jac, ratio, run)


# --------------------------------------------------------------------------
# known mishears
# --------------------------------------------------------------------------
NAMES_ENV = "NIMBUS_NAMES_JSON"

_BUILTIN_MISHEARS = {
    "nibia": "Nimbus", "nimbas": "Nimbus", "nimbos": "Nimbus", "nimbis": "Nimbus",
    "nimbuz": "Nimbus", "nembus": "Nimbus", "nimmus": "Nimbus", "nimbass": "Nimbus",
    "nimbuss": "Nimbus", "nim bus": "Nimbus", "nim bas": "Nimbus", "nimb us": "Nimbus",
    "numbus": "Nimbus", "निम्बस": "Nimbus", "निंबस": "Nimbus", "निम्बुस": "Nimbus",
    "chat gpt": "ChatGPT", "chat g p t": "ChatGPT", "chatgp t": "ChatGPT",
}
_BUILTIN_RULES = [
    [r"\b(?:tel|tell|telle|teleglot)[\s-]+(?:a\s+)?(?:claude|claud|cloud|clod|lord)\b", "ask Claude"],
    [r"\bteleglot\b", "ask Claude"],
    [r"\b(ask)\s+(?:lord|lard|clod|cloud|clawed|claud|clor)\b", r"\1 Claude"],
]


def default_names_path() -> str:
    return os.environ.get(NAMES_ENV) or os.path.join(os.path.expanduser("~"), ".config", "nimbus", "names.json")


class _Table:
    __slots__ = ("word_re", "words", "rules")

    def __init__(self, mishears: Dict[str, str], rules: Iterable):
        self.words = {k.lower(): v for k, v in mishears.items() if k}
        keys = sorted(self.words, key=len, reverse=True)
        self.word_re = None
        if keys:
            alt = "|".join(re.escape(k).replace(r"\ ", r"[\s-]+") for k in keys)
            self.word_re = re.compile(r"(?<![^\W_])(?:%s)(?![^\W_])" % alt, re.I | re.U)
        self.rules = []
        for r in rules:
            try:
                self.rules.append((re.compile(r[0], re.I | re.U), r[1]))
            except (re.error, IndexError, TypeError):
                continue


def load_names(path: Optional[str] = None, base: Optional[dict] = None) -> _Table:
    """Built-in table merged with a JSON file:
    {"mishears": {"nibia": "Nimbus"}, "rules": [["regex", "replacement"]]}.
    Missing/corrupt file -> built-ins only."""
    mis = dict(_BUILTIN_MISHEARS)
    rules = list(_BUILTIN_RULES)
    try:
        p = path or default_names_path()
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                m = d.get("mishears", {})
                if isinstance(m, dict):
                    mis.update({str(k): str(v) for k, v in m.items()})
                r = d.get("rules", [])
                if isinstance(r, list):
                    rules.extend(x for x in r if isinstance(x, (list, tuple)) and len(x) == 2)
    except (OSError, ValueError):
        pass
    return _Table(mis, rules)


_cache: Dict[str, Tuple[float, _Table]] = {}


def names_table(path: Optional[str] = None) -> _Table:
    p = path or default_names_path()
    try:
        mt = os.stat(p).st_mtime
    except OSError:
        mt = -1.0
    hit = _cache.get(p)
    if hit and hit[0] == mt:
        return hit[1]
    t = load_names(p)
    _cache[p] = (mt, t)
    return t


def fix_names(text: str, table: Optional[_Table] = None) -> str:
    """Repair known recognizer mishears of the wake name and 'ask Claude'."""
    if not text:
        return ""
    t = table or names_table()
    s = text
    for rx, rep in t.rules:
        s = rx.sub(rep, s)
    if t.word_re is not None:
        words = t.words
        s = t.word_re.sub(lambda m: words.get(re.sub(r"[\s-]+", " ", m.group(0).lower()), m.group(0)), s)
    return s


# --------------------------------------------------------------------------
# whisper initial-prompt (hint) echo
# --------------------------------------------------------------------------
HINT_WORDS = ("nimbus", "claude", "chatgpt", "discord", "spotify")


def strip_hint_echo(text: str, hints: Iterable[str] = HINT_WORDS) -> Tuple[str, bool]:
    """(cleaned, is_echo). Whisper sometimes parrots its prompt hint
    ('Nimbus Claude ChatGP'). Echo = >=2 tokens, all but the last exactly hint
    words, the last a prefix (>=2 chars) of a hint word. Echo -> ('', True);
    anything with other content -> (text, False). A lone 'Nimbus' is NOT an echo."""
    toks = tokens(text, numbers=False)
    if len(toks) < 2:
        return text, False
    hs = tuple(h.lower() for h in hints)
    hset = set(hs)
    for t in toks[:-1]:
        if t not in hset:
            return text, False
    last = toks[-1]
    if len(last) < 2 or not any(h.startswith(last) for h in hs):
        return text, False
    return "", True
