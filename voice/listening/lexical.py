"""Lexical features: is this TEXT directed at the assistant?

FeatureProvider "lexical". Pure, stdlib only, fast (well under 5 ms per call).
Replaces the old broad COMMAND regex that accepted TV dialogue ("can you
believe it"). English, Hindi (Devanagari + romanised) and Hinglish are scored
with one merged lexicon, because real speech mixes them inside one sentence.

Features produced (all 0..1):
  lex.cmd              imperative / command grammar AND a known entity
  lex.question         question shape (wh-word, aux inversion, '?', kya/kaun...)
  lex.other_addressee  vocatives to others, reported speech, lyrics, laughter...
  lex.incomplete       dangling conjunction/preposition/filler, too short
  lex.presence         "can you hear me", "are you there", "hello nimbus", "how are you"
  lex.continuation     relatedness to ConvState.last_text / last_reply
  barge.word           stop/wait/ruko/bas style interruption phrase

Lexicons live in voice/listening/data/lexicon_{en,hi}.json. User first names
(people the user talks to) come from ~/.config/nimbus/names.json, optional.
Nothing here raises: compute() degrades to an empty FeatureSet on any error.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Iterable, Optional

from .core import (ConvState, Ctx, Evidence, FeatureSet, Health, Reason, StageBase,
                   register)

__all__ = ["LexicalProvider", "Lexicon", "analyze", "tokenize", "load_lexicon",
           "DEFAULT_ASSISTANT_NAMES", "SOFT_WORD_CAP"]

SOFT_WORD_CAP = 25
DATA_DIR = Path(__file__).resolve().parent / "data"
DEFAULT_ASSISTANT_NAMES = ("nimbus", "nimbas", "nimbos", "nimbuss", "nimbis", "nimbo",
                           "limbus", "nimbuz", "nimbush", "nimbuth")

_TOKEN_RE = re.compile(r"[\wऀ-ॿ]+(?:'[\wऀ-ॿ]+)*", re.UNICODE)
_NUM_CMD_RE = re.compile(
    r"\b(workspace|desktop|tab|volume|brightness|window|screen|monitor|वॉल्यूम|आवाज़?|ब्राइटनेस)\s+"
    r"(\d+|[०-९]+|one|two|three|four|five|six|seven|eight|nine)\b"
    r"|\b\d{1,3}\s*(percent|%)|\bset\b.*\bto\s+\d+")

# ASR glues "Open Google.com" into "OpenGoogle.com": split lower->Upper joins, and spoken "dot com".
_CLICK_VERBS = frozenset(("click", "tap", "क्लिक"))

_CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])")
_DOMAIN_RE = re.compile(r"\b[\w-]+\.(?:com|org|net|in|io|co|tv|app|dev|ai|gov|edu|info|me)\b|\bdot\s+(?:com|org|net|in|io|co)\b",
                        re.I)
# Presence checks: the user is just testing whether Nimbus is there. Anchored, whole utterance.
# Talkback voice controls (voice/talkback/wiring.py): short phrases that end in "me"/"up" yet are whole commands.
# A bare pick ("2", "two", "ek", "teen", "2nd") is a complete answer while a question is open: it is not a dangling fragment.
_PICK_WORD_RE = re.compile(
    r"^(?:\d{1,2}(?:st|nd|rd|th)?|one|two|three|four|five|six|seven|eight|nine|ten|first|second|third|fourth|fifth|last|"
    r"ek|do|teen|char|chaar|paanch|panch|pehla|pehle|dusra|doosra|teesra|chautha|number|option|the|no|नंबर|एक|दो|तीन|चार|पांच|पहला|दूसरा|तीसरा)$",
    re.IGNORECASE)
_VOICE_CTL_RE = re.compile(r"^(?:(?:hey |ok |okay )?nimbus[,.]? )?(?:please )?(?:talk to me|speak to me|talk back(?: to me)?|"
                           r"start (?:talking|speaking)|stop (?:talking|speaking)|be quiet|shut up|speak (?:up|faster|slower|louder|softer)|"
                           r"talk (?:faster|slower|louder|softer)|mute your voice|unmute your voice)(?: please)?[.!?]*$", re.I)
# Whole-utterance player controls that start with a word the lexicon files under hesitation ("like"): "like the video".
_PLAYER_CTL_RE = re.compile(r"^(?:(?:hey |ok |okay )?nimbus[,.]? )?(?:please )?(?:like|dislike|subscribe to|save) "
                            r"(?:the|this|that) (?:video|channel|song|track|playlist)(?: please)?[.!?]*$", re.I)
_PRESENCE_RE = re.compile(
    r"^(?:(?:hey|hi|hello|ok|okay|yo|oye)[\s,]+)*(?:nimbus[\s,]+)?"
    r"(?:can you hear me|could you hear me|do you hear me|are you (?:there|listening|awake|up|alive|"
    r"working|with me|here)|you there|you listening|is anyone there|anybody there|"
    r"are you (?:still )?(?:there|listening)|how are you(?: doing| today)?|how('s| is) it going|"
    r"what's up|whats up|can you hear me now|testing(?: one two)?|test(?:ing)?,? (?:one|1),? (?:two|2)|"
    r"hello|hi|hey|hello nimbus|hey nimbus|hi nimbus|"
    r"sun (?:rahe|raha) ho|kya tum sun (?:rahe|raha) ho|aap (?:sun|there)|kaise ho|kya haal hai)"
    r"(?:\s+(?:nimbus|there|now|right now|again))*[\s?.!,]*$", re.I)

_SUBJ_EN = frozenset("he she they we i it there his her their my our this that these those you "
                     "he's she's it's they're we're you're i'm i've i'll i'd he'll she'll they'll "
                     "that's there's here's".split())
_SUBJ_HI = frozenset("woh wo vo usne unhone maine main mai hum humne tune tumne uska uski uske "
                     "unka unki unke mera meri mere humara hamara".split())
_SUBJ = _SUBJ_EN | _SUBJ_HI
_THIRD = frozenset("he she they woh wo vo usne unhone he's she's they're his her their".split())
_INTERJ = frozenset("hey hi hello oye oi arre are arey ae abe abey o ok okay ya yo ohh oh ah acha accha".split())
_AMBIG_VOC = frozenset("ji sir boss madam guru log love man chief champ dear ma'am baby girl boy".split())
_INFO_VERBS = frozenset("tell ask explain define summarize translate calculate say".split())
_HI_TAIL = frozenset("na zara jara please plz do dena yaar bhai ji hai hain".split())
_OPEN_OBJ = frozenset("play remind search call shuffle loop navigate download".split())
_SOFT_EXCLAIM = frozenset("yes yeah yep yup ok okay sure right thanks thank you please sorry hello hi hey "
                          "bye goodbye great nice cool really seriously exactly welcome cheers congrats "
                          "haan han haa ji theek thik accha acha achha nahi bilkul sahi shukriya".split())
_AUX_START = frozenset("is are am was were do does did can could would will should have has had".split())
_HI_Q = frozenset("kya kaun kab kahan kyun kyu kyon kaise kaisa kaisi kitna kitni kitne kidhar "
                  "क्या कौन कब कहाँ क्यों कैसे कितना कितने".split())
_YOU_WORDS = frozenset("you your you're yourself yours you've you'd you'll tune tumne tujhe tumhe "
                       "tera teri tumhara tumhari".split())
_YOU_OK_BEFORE = frozenset("can could would will let tell help thank love for remind show give ask need "
                           "see want to do did does are is please install uninstall update open close check fix "
                           "remove delete restart reset change connect stop start use clear set".split())  # real use: "install your browser extension"
# "add a walk-in": a hyphenated compound is one word, its last piece is not a dangling "in"/"up"/"on"
_HYPHEN_END_RE = re.compile(r"\w-\w+[.!?\s]*$")
_BARGE_FALLBACK = ("stop", "wait", "hold on", "ruko", "bas", "cancel", "quiet", "enough",
                   "never mind", "chup")


# --------------------------------------------------------------------------
# tokenising and phrase sets
# --------------------------------------------------------------------------
def tokenize(text: str) -> list:
    """Lower-case word tokens. Keeps Devanagari combining marks and apostrophes."""
    if not text:
        return []
    t = unicodedata.normalize("NFKC", text).lower().replace("’", "'").replace("`", "'")
    return _TOKEN_RE.findall(t)


class _Set:
    """A set of token tuples, so multi-word phrases match on word boundaries."""
    __slots__ = ("tuples", "maxn")

    def __init__(self, entries: Iterable = ()):
        self.tuples: set = set()
        self.maxn = 1
        for e in entries:
            tk = tuple(tokenize(str(e)))
            if tk:
                self.tuples.add(tk)
                self.maxn = max(self.maxn, len(tk))

    def __bool__(self):
        return bool(self.tuples)

    def at(self, toks: list, i: int) -> int:
        """Length of the longest phrase starting at toks[i], else 0."""
        for k in range(min(self.maxn, len(toks) - i), 0, -1):
            if tuple(toks[i:i + k]) in self.tuples:
                return k
        return 0

    def ends_at(self, toks: list, j: int) -> int:
        """Length of the longest phrase ending just before index j."""
        for k in range(min(self.maxn, j), 0, -1):
            if tuple(toks[j - k:j]) in self.tuples:
                return k
        return 0

    def find(self, toks: list) -> list:
        """Greedy non-overlapping (start, length) matches."""
        out, i, n = [], 0, len(toks)
        while i < n:
            k = self.at(toks, i)
            if k:
                out.append((i, k))
                i += k
            else:
                i += 1
        return out

    def has_token(self, tok: str) -> bool:
        return (tok,) in self.tuples

    def all_in(self, toks: list) -> bool:
        """True when the whole token list is covered by phrases of this set."""
        i, n = 0, len(toks)
        while i < n:
            k = self.at(toks, i)
            if not k:
                return False
            i += k
        return n > 0


_CATS = ("strong_verbs", "weak_verbs", "standalone", "needs_object", "apps", "media", "info",
         "phrases", "polite_prefix", "question_words", "trailing", "hesitation",
         "trailing_incomplete_ok", "vocatives", "other_phrases", "reported",
         "third_person_starts", "exclaim", "lyric_fillers", "pronoun_refs",
         "followup_adverbs", "ordinals", "yes_no", "barge", "stopwords")


def _read_json(path: Path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_lexicon(lang: str, path: Optional[os.PathLike] = None) -> dict:
    """Load lexicon_<lang>.json from the data dir (textnorm may read the same
    files; siblings never import each other). Returns {} (never raises)."""
    if path is None:
        path = DATA_DIR / f"lexicon_{lang}.json"
    try:
        d = _read_json(Path(path))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


class Lexicon:
    """Merged en+hi phrase sets, plus hi-only verb sets (Hindi verbs are
    clause-final, English verbs clause-initial)."""

    def __init__(self, en: Optional[dict] = None, hi: Optional[dict] = None):
        en = load_lexicon("en") if en is None else en
        hi = load_lexicon("hi") if hi is None else hi
        self.loaded = bool(en) and bool(hi)
        self.s: dict = {c: _Set(list(en.get(c, ())) + list(hi.get(c, ()))) for c in _CATS}
        self.hi_strong = _Set(hi.get("strong_verbs", ()))
        self.hi_weak = _Set(hi.get("weak_verbs", ()))
        if not self.s["barge"]:
            self.s["barge"] = _Set(_BARGE_FALLBACK)
        self.n_entries = sum(len(v.tuples) for v in self.s.values())
        self.entity_tuples = self.s["apps"].tuples | self.s["media"].tuples | self.s["info"].tuples


_DEFAULT: Optional[Lexicon] = None


def _default_lexicon() -> Lexicon:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = Lexicon()
    return _DEFAULT


def _load_names(path: Optional[os.PathLike]) -> list:
    """names.json: a list of names, {"names": [...]}, or {name: anything}."""
    try:
        p = Path(path) if path else Path(os.environ.get("NIMBUS_NAMES", "")
                                         or os.path.expanduser("~/.config/nimbus/names.json"))
        if not p.is_file():
            return []
        d = _read_json(p)
        if isinstance(d, dict):
            d = d.get("names", list(d.keys()))
        return [str(x) for x in d if isinstance(x, str)][:500] if isinstance(d, list) else []
    except Exception:
        return []


# --------------------------------------------------------------------------
# the scoring function
# --------------------------------------------------------------------------
def _clamp(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else float(x)


def _content(lx: Lexicon, toks: list) -> list:
    sw = lx.s["stopwords"]
    return [t for t in toks if not sw.has_token(t) and len(t) > 1]


_SCREEN_Q = re.compile(r"^(?:who|what|whose|which)(?: is| s|s| are|re)? (?:this|that|these|those|he|she|it|they)"
                       r"(?: (?:guy|person|man|woman|girl|boy|lady|dude|thing|one|app|page|site|website|video|song|movie|show|game|"
                       r"actor|actress|player|character|logo|picture|image|photo|word|place|building|car|product))?"
                       r"(?: (?:here|there|on (?:the |my )?screen|on this page|in this video))?$")


def analyze(text: str, conv: Optional[ConvState] = None, *, lexicon: Optional[Lexicon] = None,
            names: Optional[_Set] = None, assistant: Iterable = DEFAULT_ASSISTANT_NAMES,
            extra_barge: Iterable = ()) -> dict:
    """Score `text`. Returns the lex.* features plus barge.word. Pure."""
    lx = lexicon or _default_lexicon()
    S = lx.s
    conv = conv or ConvState()
    text = _CAMEL_RE.sub(" ", text or "")
    toks = tokenize(text)
    n = len(toks)
    out = {"lex.cmd": 0.0, "lex.question": 0.0, "lex.other_addressee": 0.0,
           "lex.incomplete": 0.0, "lex.continuation": 0.0, "barge.word": 0.0,
           "lex.presence": 0.0}
    if n == 0:
        out["lex.incomplete"] = 1.0
        return out
    names = names if names is not None else _Set()
    asst = frozenset(assistant)
    raw = (text or "").rstrip()

    # ---- assistant address + prefix stripping ---------------------------
    addressed = any(t in asst for t in toks[:3])
    i = 0
    while i < n:
        if toks[i] in asst or toks[i] in _INTERJ:
            i += 1
            continue
        k = S["polite_prefix"].at(toks, i)
        if k:
            i += k
            continue
        break
    r = toks[i:]
    rn = len(r)
    dec = bool(r) and i == 0 and r[0] in _SUBJ          # declarative: "he does", "i was there"

    # ---- entities --------------------------------------------------------
    n_ent = (len(S["apps"].find(r)) + len(S["media"].find(r)) + len(S["info"].find(r)))
    n_info = len(S["info"].find(r))
    n_app = len(S["apps"].find(r))
    if _DOMAIN_RE.search(text):                         # "google.com", "google dot com": a site to open
        n_app = max(n_app, 1)
        n_ent = max(n_ent, 1)
    phrase_hits = S["phrases"].find(r)
    num_cmd = bool(_NUM_CMD_RE.search(" ".join(r)))
    qw = S["question_words"]

    # ---- question --------------------------------------------------------
    q = 0.75 if raw.endswith("?") else 0.0
    if r and qw.at(r, 0):
        q = max(q, 0.55 if r[0] in _AUX_START else 0.65)
    if toks[0] in _AUX_START and n >= 3 and "?" not in raw and any(t in _YOU_WORDS or t == "i" for t in toks[1:3]):
        q = max(q, 0.6)                                 # ASR often drops the "?": "can you hear me"
    if any(t in _HI_Q for t in toks):
        q = max(q, 0.6)
    if raw.endswith("?") and q >= 0.6:
        q = 0.9
    out["lex.question"] = _clamp(q)

    # ---- command ---------------------------------------------------------
    sc = 0.0
    kind = None
    vlen = 0
    verb_final = False
    verb: list = []
    rest: list = []
    if rn:
        k = S["strong_verbs"].at(r, 0)
        if k:
            kind, vlen = "strong", k
        else:
            k = S["weak_verbs"].at(r, 0)
            if k:
                kind, vlen = "weak", k
        if kind:
            verb, rest = r[:vlen], r[vlen:]
        else:
            # Hindi verbs are clause-final: youtube kholo / volume kam karo / gaana laga do
            for hs, kd in ((lx.hi_strong, "strong"), (lx.hi_weak, "weak")):
                for j in range(rn, 0, -1):
                    kk = hs.ends_at(r, j)
                    if kk and all(t in _HI_TAIL for t in r[j:]):
                        kind, vlen, verb_final = kd, kk, True
                        verb, rest = r[j - kk:j], r[:j - kk]
                        break
                if kind:
                    break
    has_ent = bool(n_ent or phrase_hits or num_cmd)
    if kind == "strong":
        if not rest:
            sc = 0.8 if S["standalone"].all_in(verb) else 0.4
        elif has_ent:
            sc = 0.9
        elif len(rest) > 8:
            sc = 0.45
        else:
            sc = 0.7 if verb[0] in _OPEN_OBJ else 0.5
    elif kind == "weak":
        if has_ent:
            sc = 0.85 if verb_final else 0.8
        elif verb[0] in _INFO_VERBS and rest and rest[0] in ("me", "us", "about"):
            sc = 0.5
        else:
            sc = 0.2 if not rest else 0.25
    if phrase_hits:                                     # noun-phrase commands, "workspace 1"
        cover = sum(k2 for _, k2 in phrase_hits) / max(1, rn)
        sc = max(sc, 0.85 if cover >= 0.6 else (0.7 if phrase_hits[0][0] == 0 else 0.55))
    if num_cmd:
        sc = max(sc, 0.8)
    if rn and rn <= 2 and not dec and not kind:
        if S["standalone"].all_in(r):
            sc = max(sc, 0.6)                           # bare "next", "again", "louder"
        if n_app:
            sc = max(sc, 0.6)                           # bare app name
        elif n_ent:
            sc = max(sc, 0.45)
    if q and n_info and not dec:
        sc = max(sc, 0.7)                               # "what's the weather"
    if addressed and sc >= 0.2:
        sc += 0.1
    if dec:
        sc *= 0.2
    if n > SOFT_WORD_CAP:
        sc *= max(0.4, 1.0 - 0.04 * (n - SOFT_WORD_CAP))
    cmd = _clamp(sc)
    out["lex.cmd"] = cmd

    # ---- barge -----------------------------------------------------------
    bw = 0.0
    for B in (S["barge"], _Set(extra_barge) if extra_barge else None):
        if not B:
            continue
        if B.all_in(toks) or B.all_in(r):
            bw = 1.0
            break
        if n <= 5 and (B.at(toks, 0) or B.at(r, 0)):
            bw = max(bw, 0.9)
        elif n <= 4 and B.find(toks):
            bw = max(bw, 0.6)
    out["barge.word"] = bw

    # ---- other addressee ---------------------------------------------------
    oa = 0.0
    p = 0
    while p < n and toks[p] in _INTERJ:
        p += 1
    if p < n and toks[p] not in asst:                   # vocative at the start
        nk = names.at(toks, p)
        vk = max(S["vocatives"].at(toks, p), nk)
        if vk:
            ambig = vk == 1 and toks[p] in _AMBIG_VOC and not nk
            if p + vk >= n:
                oa = max(oa, 0.55 if ambig else 0.9)
            else:
                oa = max(oa, 0.5 if ambig else 0.85)
    if n >= 2 and toks[-1] not in asst:                 # vocative at the end
        nk = names.ends_at(toks, n)
        ek = max(S["vocatives"].ends_at(toks, n), nk)
        if ek and n - ek >= 1:
            ambig = ek == 1 and toks[-1] in _AMBIG_VOC and not nk
            oa = max(oa, 0.4 if ambig else 0.65)
    op = S["other_phrases"]
    hits = op.find(toks)
    if hits:
        oa = max(oa, 0.8 if op.all_in(toks) else 0.65 if hits[0][0] == 0 else 0.5)
    if n >= 4:                                          # second-person narrative
        if any(t in _YOU_WORDS and (j == 0 or toks[j - 1] not in _YOU_OK_BEFORE)
               for j, t in enumerate(toks)):
            oa = max(oa, 0.35 if cmd >= 0.5 else 0.5)
    if "guys" in toks or "y'all" in toks or "yall" in toks:
        oa = max(oa, 0.7)
    if S["reported"].find(toks):                        # reported speech
        oa = max(oa, 0.65 if cmd < 0.6 else 0.45)
    if S["third_person_starts"].at(toks, 0) or (dec and toks[0] in _THIRD):
        oa = max(oa, 0.5 if n < 5 else 0.6)             # third-person content
    if S["lyric_fillers"].find(toks) and n <= 10:       # lyrics-like
        oa = max(oa, 0.75)
    if n >= 3:
        if n >= 6 and len(set(toks)) / n <= 0.55:
            oa = max(oa, 0.7)
        bg = [(toks[j], toks[j + 1]) for j in range(n - 1)]
        if len(bg) - len(set(bg)) >= 2:
            oa = max(oa, 0.65)
        if any(toks[j] == toks[j + 1] == toks[j + 2] for j in range(n - 2)):
            oa = max(oa, 0.7)
    if n <= 5 and S["exclaim"].all_in(toks):            # laughter / exclamation
        oa = max(oa, 0.3 if all(t in _SOFT_EXCLAIM for t in toks) else 0.85)
    if n > SOFT_WORD_CAP:
        oa = max(oa, min(0.5, 0.2 + 0.01 * (n - SOFT_WORD_CAP)))
    if cmd >= 0.7:                                      # a clear command outweighs weak cues
        oa *= 0.5
    if addressed:
        oa *= 0.3
    if _SCREEN_Q.match(" ".join(toks)):   # "who is this guy?", "what's that?": about the screen, asked of Nimbus
        oa = 0.0                          # (live 2026-12-21: ignored every time as talk to someone else)
        out["lex.cmd"] = max(out["lex.cmd"], 0.85)
    out["lex.other_addressee"] = _clamp(oa)

    # ---- incomplete --------------------------------------------------------
    inc = 0.0
    ok_tail = S["trailing_incomplete_ok"]
    ell = raw.endswith(("...", "…", "--", "—", "–", "-"))
    known1 = bool(kind or n_ent or phrase_hits or bw or S["yes_no"].all_in(r)
                  or S["followup_adverbs"].all_in(r) or S["ordinals"].all_in(r))
    if rn == 0:
        inc = 0.0 if addressed else 0.4                 # "hey nimbus" is a bare wake; "yeah" is filler
    elif rn <= 1 and not known1:
        inc = 0.9 if (r and (S["trailing"].has_token(r[0]) or S["stopwords"].has_token(r[0]))) else 0.7
    tk = 0 if _HYPHEN_END_RE.search(raw) else S["trailing"].ends_at(toks, n)
    okt = ok_tail.ends_at(toks, n) if n >= 2 else 0
    if tk and not okt and not verb_final:
        inc = max(inc, 0.95 if n <= 2 else 0.85)
    hk = S["hesitation"].ends_at(toks, n)
    if hk and hk < n and not okt and not (verb_final and cmd >= 0.6):
        inc = max(inc, 0.8)
    if ell:
        inc = max(inc, 0.7)
    elif raw.endswith(","):
        inc = max(inc, 0.3)
    if kind == "strong" and not rest and S["needs_object"].all_in(verb) \
            and not S["standalone"].all_in(verb):
        inc = max(inc, 0.6)                             # "open" with nothing to open
    if verb_final and cmd >= 0.6 and not tk:
        inc = min(inc, 0.1)
    if kind == "strong" and verb and verb[-1] in _CLICK_VERBS and len(rest) >= 1:
        inc = min(inc, 0.1)                             # "click on add a walk-in", "click log in": the target may end in in/on/plus
    out["lex.incomplete"] = _clamp(inc)
    if n and n <= 8 and out["lex.incomplete"] >= 0.3:
        asked = bool(conv.pending_q)
        if not asked and conv.followup_open and conv.last_reply:
            try:
                from .followup import looks_like_question
                asked = looks_like_question(conv.last_reply)
            except Exception:  # noqa: BLE001
                asked = False
        if asked:    # a question is open (a shop's "which one?"): "2", "ek", "actually curd" answer it, they are not fragments
            if n <= 3 and all(_PICK_WORD_RE.match(w) for w in toks):
                out["lex.incomplete"] = 0.0
            else:
                out["lex.incomplete"] = min(out["lex.incomplete"], 0.3)

    if _VOICE_CTL_RE.match((text or "").strip()):    # "talk to me", "stop talking", "speak faster": short but complete
        out["lex.cmd"] = max(out["lex.cmd"], 0.95)
        out["lex.incomplete"] = 0.0
    if _PLAYER_CTL_RE.match((text or "").strip()):    # "like the video": 'like' is a hesitation word elsewhere, a command here
        out["lex.cmd"] = max(out["lex.cmd"], 0.9)
        out["lex.incomplete"] = 0.0
    if _PRESENCE_RE.match((text or "").strip()):
        out["lex.presence"] = 0.95
        out["lex.incomplete"] = 0.0
    out["lex.continuation"] = _continuation(lx, conv, r or toks, toks, cmd)
    return out


def _continuation(lx: Lexicon, conv: ConvState, r: list, toks: list, cmd: float) -> float:
    """Relatedness of this utterance to the previous turn (follow-up without wake word)."""
    S = lx.s
    has_ctx = bool(conv.last_text or conv.last_reply)
    rn = len(r)
    if rn and conv.pending_q and S["yes_no"].all_in(r):
        return 0.95
    if rn == 0 or (not has_ctx and not conv.followup_open):
        return 0.0
    sig = 0.0
    if has_ctx:                                         # "it", "that", "usko" need a referent
        pr = S["pronoun_refs"]
        if pr.at(r, 0):
            sig = 0.6
        elif rn <= 8 and pr.find(r) and (cmd >= 0.5 or S["followup_adverbs"].find(r)):
            sig = 0.55
    fa = S["followup_adverbs"]
    tn = len(toks)
    if fa.all_in(toks):
        sig = max(sig, 0.75)
    elif fa.at(toks, 0) and tn <= 6:                    # "also play blues", "aur chalao"
        sig = max(sig, 0.6)
    elif tn <= 5 and fa.ends_at(toks, tn):
        sig = max(sig, 0.65)
    if rn <= 5 and S["ordinals"].find(r):               # "the second one"
        lr = conv.last_reply or ""
        listy = (lr.count(",") + lr.count("\n") + sum(c.isdigit() for c in lr[:300]) >= 2
                 or " or " in lr)
        sig = max(sig, 0.9 if listy else 0.7)
    prev = set(_content(lx, tokenize(conv.last_text + " " + conv.last_reply)))
    if prev:                                            # shared words / entities
        shared = {t for t in _content(lx, r) if t in prev}
        if shared:
            w = sum(0.5 if (t,) in lx.entity_tuples else 0.3 for t in shared)
            sig = max(sig, min(0.8, w))
    if sig <= 0.0:
        return 0.0
    if conv.followup_open:
        sig += 0.15
        if conv.since_reply_s > 8:
            sig *= max(0.6, 1.0 - (conv.since_reply_s - 8) / 100.0)
    else:
        sig *= 0.6
        if conv.since_reply_s > 45:
            sig *= 0.5
    return _clamp(sig)


# --------------------------------------------------------------------------
# the provider
# --------------------------------------------------------------------------
@register("lexical")
class LexicalProvider(StageBase):
    """FeatureProvider: text-level directedness. See module docstring."""

    name = "lexical"

    def __init__(self, ctx: Optional[Ctx] = None, *, names: Optional[Iterable] = None,
                 names_path: Optional[os.PathLike] = None, lexicon: Optional[Lexicon] = None,
                 assistant_names: Iterable = DEFAULT_ASSISTANT_NAMES,
                 barge_fn=None):
        super().__init__(ctx)
        self._barge_fn = barge_fn
        self.lex = lexicon or _default_lexicon()
        self._names_given = list(names) if names is not None else None
        self._names_path = names_path
        self._assistant = tuple(assistant_names)
        self._names = _Set()
        self._extra_barge: tuple = ()
        self.reload()

    def reload(self) -> None:
        """Re-read names.json and the configured barge words. Cheap, never raises."""
        try:
            raw = self._names_given if self._names_given is not None else _load_names(self._names_path)
            asst = set(self._assistant)
            self._names = _Set([x for x in raw if x and x.lower() not in asst])
        except Exception:
            self._names = _Set()
        try:
            self._extra_barge = tuple(self.ctx.cfg.barge.words) if self.ctx is not None else ()
        except Exception:
            self._extra_barge = ()

    def start(self, ctx: Ctx) -> None:
        super().start(ctx)
        self.reload()

    def reset(self) -> None:
        self.reload()

    def health(self) -> Health:
        h = super().health()
        if not self.lex.loaded:
            h.counters["lexicon_missing"] = 1
            if h.ok:
                h.state = "degraded"
        return h

    def _barge_extra_score(self, text: str) -> float:
        """Optional injected matcher (e.g. barge.py's), never an import."""
        fn = self._barge_fn
        if not callable(fn):
            return 0.0
        try:
            v = fn(text)
            if isinstance(v, bool):
                return 1.0 if v else 0.0
            return _clamp(float(v)) if isinstance(v, (int, float)) else (1.0 if v else 0.0)
        except Exception:
            return 0.0

    def compute(self, ev: Evidence) -> FeatureSet:
        try:
            self.counters["calls"] += 1
            text = (ev.tr.text if ev.tr is not None else "") or ""
            f = analyze(text, ev.conv, lexicon=self.lex, names=self._names,
                        assistant=self._assistant, extra_barge=self._extra_barge)
            if text and f["barge.word"] < 1.0:
                f["barge.word"] = max(f["barge.word"], self._barge_extra_score(text))
            reasons = []
            if not text.strip():
                reasons.append(Reason("empty", self.name, 1.0))
            else:
                if f["lex.cmd"] >= 0.6:
                    reasons.append(Reason("cmd_like", self.name, f["lex.cmd"]))
                if f["lex.other_addressee"] >= 0.6:
                    reasons.append(Reason("other_addressee", self.name, -f["lex.other_addressee"]))
                if f["lex.incomplete"] >= 0.7:
                    reasons.append(Reason("incomplete", self.name, -f["lex.incomplete"]))
                if f["barge.word"] >= 0.9:
                    reasons.append(Reason("barge_word", self.name, f["barge.word"]))
            return FeatureSet(f, tuple(reasons))
        except Exception as e:
            self.counters["errors"] += 1
            self._warn_once(e)
            return FeatureSet({})

    def _warn_once(self, exc: BaseException) -> None:
        """Lexical must never fail silently: log the first exception of this session."""
        if getattr(self, "_warned", False):
            return
        self._warned = True
        import logging
        import sys
        import traceback
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        logging.getLogger("nimbus.listening").warning("lexical provider failed (first error): %s", tb)
        try:
            sys.stderr.write(f"[nimbus-listening] WARNING lexical provider failed: {tb}\n")
            sys.stderr.flush()
        except Exception:
            pass
