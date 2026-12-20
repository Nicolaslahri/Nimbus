"""Review pause: a short hold before Nimbus does the final, hard-to-undo thing the user asked for.

The pointer rests on the Send button, a pill counts down, the user may stop it ("wait", Esc, the Cancel button,
moving the mouse) or skip it ("just send it", "send now", "seedha bhej do").  This module is the core: settings,
the instant / cancel phrase lexicons, the countdown state machine and the hooks nimbusd.py calls.  The detector
(review_detect), the pointer (review_hover), the extra watchers (review_cancel) and the learning (review_learn)
are separate modules, imported lazily, so a missing one only means "no pause" or "no learning", never a crash.

Nothing here imports nimbusd or desktop.  nimbusd wires two things in at start-up: `EMIT` (its emit function)
and `ACTIVE_WINDOW` (its active_window_address function).
"""
from __future__ import annotations

import dataclasses
import importlib
import math
import queue
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field

from review_types import (CATEGORIES, DEFAULT_SECONDS, MAX_SECONDS, MIN_SECONDS, Candidate, Target, Ticket)

EMIT = None            # set by nimbusd: emit(event, data)
ACTIVE_WINDOW = None   # set by nimbusd: () -> address of the focused window ("" when unknown)

TICK = 0.05            # state machine step (seconds)
HOVER_GRACE = 0.25     # the mouse cannot cancel in the first 250 ms (our own park motion settles)
VERIFY_EVERY = 0.5     # how often the target is re-checked while counting
HARD_CAP = MAX_SECONDS + 2.0

# Words for the pill's "do it now" button and for the model's notes.
SHORT = {"message": "send", "email": "send", "post": "post", "submit": "submit", "calendar": "accept",
         "git": "merge", "bulk_delete": "delete", "command": "run", "order_final": "order"}
NOW_LABEL = {"send": "Send now", "post": "Post now", "submit": "Submit now", "accept": "Accept now",
             "merge": "Merge now", "delete": "Delete now", "run": "Run now", "order": "Order now"}
# keyboard-only actions: nimbusd calls keyboard_pause right before the final Enter, so `before` must not pause twice
INLINE_KEYBOARD = ("discord", "whatsapp", "type_in")


# ---------------------------------------------------------------------------------------------- settings

def _num(v, default: float, lo: float = MIN_SECONDS, hi: float = MAX_SECONDS) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return default
    return min(hi, max(lo, float(v)))


def _bool(v, default: bool) -> bool:
    return v if isinstance(v, bool) else default


@dataclass
class Settings:
    """config.json key `review_pause`.  Always valid: load() clamps and drops what it does not understand."""
    enabled: bool = True
    seconds: float = DEFAULT_SECONDS
    categories: dict = field(default_factory=lambda: {c: True for c in CATEGORIES})
    category_seconds: dict = field(default_factory=dict)
    hover: bool = True
    learn: bool = True
    mouse_tol_px: int = 24

    @classmethod
    def load(cls, cfg) -> "Settings":
        """`cfg` is the whole config dict or just the review_pause part; anything else gives the defaults."""
        raw = cfg.get("review_pause", cfg) if isinstance(cfg, dict) else {}
        if not isinstance(raw, dict):
            raw = {}
        s = cls()
        s.enabled = _bool(raw.get("enabled"), True)
        s.seconds = _num(raw.get("seconds"), DEFAULT_SECONDS)
        cats = raw.get("categories")
        if isinstance(cats, dict):
            for c in CATEGORIES:
                s.categories[c] = _bool(cats.get(c), True)
        cs = raw.get("category_seconds")
        if isinstance(cs, dict):
            for c in CATEGORIES:
                if c in cs and not isinstance(cs[c], bool) and isinstance(cs[c], (int, float)) and math.isfinite(cs[c]):
                    s.category_seconds[c] = _num(cs[c], s.seconds)
        s.hover = _bool(raw.get("hover"), True)
        s.learn = _bool(raw.get("learn"), True)
        s.mouse_tol_px = int(_num(raw.get("mouse_tol_px"), 24, 8, 200))
        return s

    def seconds_for(self, category: str) -> float:
        """How long this category pauses; 0 when the master switch or the category is off."""
        if not self.enabled or not self.categories.get(category, True):
            return 0.0
        return _num(self.category_seconds.get(category, self.seconds), self.seconds)

    def to_dict(self) -> dict:
        return {"enabled": self.enabled, "seconds": self.seconds, "categories": dict(self.categories),
                "category_seconds": dict(self.category_seconds), "hover": self.hover, "learn": self.learn,
                "mouse_tol_px": self.mouse_tol_px}

    def ui_dict(self) -> dict:
        """The `review_settings` event."""
        return {"enabled": self.enabled, "seconds": self.seconds, "categories": dict(self.categories),
                "category_seconds": dict(self.category_seconds), "hover": self.hover, "learn": self.learn}

    def patched(self, patch) -> "Settings":
        """A copy with a partial update from the bar applied (and validated the same way as a file)."""
        cur = self.to_dict()
        if isinstance(patch, dict):
            for k, v in patch.items():
                if k in ("categories", "category_seconds") and isinstance(v, dict):
                    cur[k] = {**cur[k], **v}
                elif k in cur:
                    cur[k] = v
        return Settings.load(cur)


# ------------------------------------------------------------------------------------------ phrase lexicons

def _nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


# Devanagari -> the Latin lexicon.  Whole words first, then stems (so every inflection folds the same way).
_DEV_WORDS = {_nfkc(k): v for k, v in {
    "सीधा": "seedha", "सीधे": "seedha", "ही": "hi", "दो": "do", "दे": "de", "देना": "dena", "कल": "kal",
    "बाद": "baad", "में": "mein", "हाँ": "haan", "हां": "haan", "नहीं": "nahi", "नही": "nahi", "मत": "mat",
    "ठीक": "theek", "है": "hai", "बस": "bas", "चलो": "chalo", "अभी": "abhi", "तुरंत": "turant",
    "जल्दी": "jaldi", "बिना": "bina", "चेक": "check", "पोस्ट": "post", "सब्मिट": "submit", "करो": "kar",
    "कर": "kar", "करना": "kar", "देखे": "dekhe", "देखने": "dekhne", "की": "ki", "ज़रूरत": "zaroorat", "से": "se", "अरे": "arre", "करने": "karne",
    "जरूरत": "zaroorat", "यार": "yaar", "भाई": "bhai", "ज़रा": "zara", "जरा": "zara", "थोड़ा": "thoda",
    "एक": "ek", "मिनट": "minute", "सेकंड": "second", "जी": "ji", "ओके": "ok", "ठीक है": "theek hai",
}.items()}
_DEV_STEMS = [(_nfkc(k), v) for k, v in (("भेज", "bhej"), ("रुक", "ruk"), ("छोड़", "chhod"), ("छोड", "chhod"),
                                          ("रहने", "rehne"))]
_DEV_RE = re.compile("[ऀ-ॿ]")
_PUNCT = re.compile(r"[!\"#$%&()*+,\-./:;<=>?@\[\\\]^_`{|}~।॥…“”‘’¡¿]")
_ALIASES = {
    "sidha": "seedha", "sidhe": "seedha", "seedhe": "seedha", "seedha": "seedha", "turat": "turant",
    "turrant": "turant", "jaldee": "jaldi", "jldi": "jaldi", "abi": "abhi", "plz": "please", "pls": "please",
    "dnt": "dont", "nhi": "nahi", "nai": "nahi", "karo": "kar", "karna": "kar", "kro": "kar", "kr": "kar",
    "zarurat": "zaroorat", "jarurat": "zaroorat", "jaroorat": "zaroorat", "ok": "ok", "okey": "ok",
    "okay": "ok", "okk": "ok", "yeah": "yeah", "yup": "yep", "haanji": "haan", "hanji": "haan", "ha": "haan",
    "han": "haan", "hn": "haan", "nevermind": "nevermind", "thik": "theek", "rehne": "rehne", "rahne": "rehne",
    "chhodo": "chhod", "chodo": "chhod", "chhor": "chhod", "chod": "chhod", "tomorow": "tomorrow",
    "doublecheck": "double check",
}


def _norm(text: str) -> list[str]:
    """Lowercase tokens: punctuation gone, Devanagari and Hinglish spellings folded onto one lexicon."""
    t = _nfkc(str(text or "")).lower().replace("’", "'").replace("`", "'").replace("'", "")
    t = _PUNCT.sub(" ", t)
    out: list[str] = []
    for tok in t.split():
        if _DEV_RE.search(tok):
            if tok in _DEV_WORDS:
                tok = _DEV_WORDS[tok]
            else:
                for stem, lat in _DEV_STEMS:
                    if tok.startswith(stem):
                        tok = lat
                        break
        tok = re.sub(r"(.)\1{2,}", r"\1", tok)            # "bhej doooo" -> "bhej do"
        tok = _ALIASES.get(tok, tok)
        m = re.fullmatch(r"bhej(do|de|dena)", tok)
        if m:
            out += ["bhej", m.group(1)]
            continue
        if re.fullmatch(r"bhej\w*", tok):                  # bhejo, bhejna, bhejiye, bhejein ...
            tok = "bhej"
        elif re.fullmatch(r"ruk\w*", tok) and tok not in ("rukh",):   # ruko, ruke, rukiye, rukna
            tok = "ruk"
        elif re.fullmatch(r"p(?:oo|u)ch\w*", tok):          # pooche, puchhe ...
            tok = "puch"
        elif tok == "jao" or tok == "jaao":
            tok = "jao"
        out.append(tok)
    return out


@dataclass
class InstantVerdict:
    instant: bool = False
    scope: str = "request"
    phrase: str = ""

    def __bool__(self) -> bool:
        return self.instant


_V = r"(?:send|post|submit|publish|reply|merge)"
_OBJ = (r"(?:it|that|this|them|those|these|the (?:email|mail|message|msg|text|reply|form|post|comment|invite|"
        r"invitation|pr|application|order))")
_IMM = r"(?:now|right now|right away|immediately|instantly|straight away|straightaway|at once|asap|directly)"
_STRONG_IMM = r"(?:right now|right away|immediately|instantly|straight away|straightaway|at once|asap)"
_JV = r"(?:send|post|submit|do|book|place|merge|publish|reply|confirm|accept|apply|comment|share)"

# (regex, skip_the_negation_check_before_it).  Patterns that carry their own negative ("no need to") ignore the guard.
_POSITIVE: list[tuple[str, bool]] = [
    # English
    (rf"\bjust {_JV}(?: (?:it|that|this|them|those|these)\b|(?: the \w+)?(?= (?:now|please|already|off)$|$))", False),
    (rf"\bjust {_JV} {_OBJ}\b", False),
    (rf"\b{_V}(?: {_OBJ})? {_IMM}\b", False),
    (r"\bdo (?:it|that) " + _IMM + r"\b", False),
    (rf"\b{_V}\b.{{0,60}}\b{_STRONG_IMM}\s*$", False),
    (r"\b(?:immediately|instantly|right away|straight away|straightaway) (?:send|post|submit)\b", False),
    (r"\bno need to (?:double check|check|review|confirm|wait|pause|hold)\b", True),
    (r"\b(?:dont|do not)(?: need to)? (?:wait|pause|hold|check|review|double check)\b", True),
    (r"\bno (?:pause|countdown|hover)\b", True),
    (r"\bwithout (?:waiting|checking|reviewing|pausing|the (?:pause|countdown|check|review|hover))\b", True),
    (r"\bskip (?:the )?(?:pause|countdown|check|review|hover|wait)\b", False),
    (r"\bgo ahead and (?:send|post|submit)\b", False),
    (r"\b(?:send|post) (?:it )?already\b", False),
    (r"\bfire (?:it )?(?:off|away)\b", False),
    (r"\byolo\b", False),
    # Hinglish (Devanagari folds into these)
    (r"\b(?:seedha|direct) (?:bhej|post|submit|kar)\b", False),
    (r"\b(?:turant|abhi|jaldi|foran|fatafat|ekdum|ek dum|direct) (?:bhej|post|submit|kar|de)\b", False),
    (r"\bbhej (?:de|do|dena) (?:abhi|turant|seedha|jaldi)\b", False),
    (r"\bbina (?:ruk|dekhe|check|puch)\b", True),
    (r"\b(?:check|wait|ruk|pause|dekh) mat(?: kar)?\b", True),
    (r"\b(?:dekhne|check kar|check karne|puchne|pehle dekhne|pehle check karne) ki zaroorat nahi\b", True),
    (r"\bjaise hai waise(?: hi)? bhej\b", False),
    (r"\bjaldi(?: se)? bhej\b", False),
    (r"\bbhej hi (?:do|de)\b", False),
    (r"\b(?:just|chalo|bas) bhej(?: do)?\b", False),
]
_POSITIVE_RE = [(re.compile(p), neg_ok) for p, neg_ok in _POSITIVE]

# Only while the pill is up.  Whole utterance, a few filler words around it.
_NOW_WHOLE = re.compile(
    r"(?:(?:ok|yes|yeah|yep|haan|theek hai|chalo|ab|bas|bilkul|sure|alright|fine|good|great|perfect|nice|cool|looks good|that looks good|go ahead and|please) )*"
    r"(?:send(?: it| that| them)?(?: now)?|post(?: it| now)?|submit(?: it| now)?|publish(?: it)?|merge(?: it)?|"
    r"book(?: it)?|accept|go(?: ahead| on| for it)?|do it(?: now)?|now|yes|yeah|yep|ok|sure|done|"
    r"confirm(?:ed)?|bhej(?: do| de| dena| dijiye)?|kar(?: do| de)?|haan|chalo|theek hai|bilkul|go go|"
    r"yes please|ok please|looks good|that looks good|good|great|perfect|lgtm|all good)(?: (?:now|please|ji|abhi|turant))*")
_NOW_FILL = {"nimbus", "bhai", "yaar", "ji", "please", "zara"}

_NEG = {"dont", "never", "not", "nahi", "mat", "na", "cant", "cannot", "wont"}
_AFTER_BAD = ("nahi", "mat", "later", "tomorrow", "after", "baad", "kal", "abhi nahi", "tonight")
_PLURAL = re.compile(r"\b(?:all|them|everything|every|sab|sabko|sabhi)\b")


def parse_instant(text: str, scope: str = "request") -> InstantVerdict:
    """Did the user ask to skip the pause?  scope "request": the original request ("just send it").  scope "now":
    what was said while the pill is up, which also takes the bare "yes" / "send now" / "haan"."""
    toks = _norm(text)
    if not toks:
        return InstantVerdict(False, scope, "")
    line = " ".join(toks)
    if scope == "now":
        if len(toks) <= 8:
            core = [t for t in toks if t not in _NOW_FILL]
            if core and _NOW_WHOLE.fullmatch(" ".join(core)):
                return InstantVerdict(True, scope, " ".join(core))
        if len(toks) > 8:
            return InstantVerdict(False, scope, "")
    for rx, neg_ok in _POSITIVE_RE:
        for m in rx.finditer(line):
            before = line[:m.start()].split()[-3:]
            after = line[m.end():].split()[:3]
            if not neg_ok and any(t in _NEG for t in before):
                continue
            tail = " ".join(after)
            if any(tail == w or tail.startswith(w + " ") or (" " + w + " ") in (" " + tail + " ") for w in _AFTER_BAD):
                continue
            return InstantVerdict(True, scope, m.group(0))
    return InstantVerdict(False, scope, "")


# Cancel words.  Whole short utterances, or a strong word at the very start of a longer one.
_C_FILL = r"(?:please|ok|hey|nimbus|bhai|yaar|zara|thoda|just|oh|uh|um|arre|arey|aree|are|ji|haan|a|it|that|abhi|actually|hmm|sorry)"
_C_ONE = (r"(?:no|nope|nahi|stop|wait|cancel|abort|undo|nevermind|never mind|hold on|hold it|hold up|hang on|"
          r"dont(?= (?:send|post|submit|do|reply|merge|publish|it|that)\b|$)|dont send|dont post|dont submit|"
          r"dont do it|dont do that|not yet|not now|one sec|one second|a sec|a second|wait a sec|wait a second|"
          r"wait a minute|abhi nahi|nahi bhej|mat bhej|mat kar|ruk|ruk jao|ruk zara|ek minute|ek sec|ek second|thoda ruk|"
          r"rehne do|chhod do|chhod|nahi nahi|no no|nope nope|stop stop|wait wait)")
_CANCEL_WHOLE = re.compile(rf"(?:{_C_FILL} )*{_C_ONE}(?: (?:{_C_FILL}|{_C_ONE}))*")
_C_STRONG = re.compile(r"(?:stop|wait|cancel|abort|undo|hold on|hold it|hold up|hang on|ruk|one sec|one second|"
                       r"ek minute|ek sec|ek second|thoda ruk|nevermind|never mind|rehne do|chhod do|chhod|"
                       r"not yet|not now|abhi nahi|let me (?:check|read|see|look|review|edit|change|fix|think|double check)|"
                       r"(?:just )?(?:one|a) (?:moment|minute))\b")
_C_LEAD = {"no", "nahi", "nope", "oh", "uh", "um", "hey", "nimbus", "ok", "please", "arre", "arey", "aree", "are", "actually", "hmm", "sorry",
           "bhai", "yaar", "stop", "wait", "hold", "ruk", "ek", "thoda", "zara", "ji"}


def parse_cancel(text: str) -> bool:
    """True for "wait", "stop", "ruko", "no no", "hold on", "mat bhejo" ...  A "wait" at the end of a long
    sentence does not count; "don't wait, send it" is not a cancel."""
    toks = _norm(text)
    if not toks:
        return False
    line = " ".join(toks)
    if re.search(r"\bruk mat\b|\bmat ruk\b|\bstop by\b", line):   # "ruko mat" means do not stop
        return False
    if len(toks) <= 5 and _CANCEL_WHOLE.fullmatch(line):
        return True
    for pos in (0, 1):
        if pos == 1 and toks[0] not in _C_LEAD:
            break
        if _C_STRONG.match(" ".join(toks[pos:])):
            return True
    return False


# ----------------------------------------------------------------------------------------------- the pause

class ReviewCancelled(PermissionError):
    """The pause ended without the action: the user stopped it, or the button moved.  The run loop ends the batch."""

    WHO = {"voice": "the user's voice", "esc": "the user pressing Esc", "button": "the user pressing Cancel",
           "mouse": "the user moving the mouse", "stop": "the user stopping the task",
           "target_changed": "the window or button changing", "key": "the user's key press"}

    def __init__(self, ticket: Ticket, outcome: str, source: str) -> None:
        self.ticket, self.outcome, self.source = ticket, outcome, source
        super().__init__(self.model_note())

    def model_note(self) -> str:
        who = self.WHO.get(self.source, self.source or "the user")
        if self.outcome == "target_lost":
            return ("stopped in the review pause: the button moved or went away, so nothing was sent. "
                    "Look at the page again before trying once more")
        keyboard = self.ticket.cand.keyboard
        extra = " The text is typed but not sent." if keyboard else ""
        return f"cancelled in the review pause by {who}: do not retry unless the user asks.{extra}"

    @property
    def user_text(self) -> str:
        return "The button moved, so I stopped." if self.outcome == "target_lost" else "Cancelled"


class Pause:
    """The live pause of a Task.  Other threads (voice, bar, Esc) post into `q`; the pause thread reads it."""

    def __init__(self, task, ticket: Ticket) -> None:
        self.task, self.ticket = task, ticket
        self.q: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.committed = False   # True once the click is certain: a cancel after this point is too late and says so

    def post(self, kind: str, source: str) -> bool:
        """kind "cancel" or "now"; thread-safe.  False when the signal was not taken (unknown kind, or the pause
        already committed to the click, so the caller must not tell the user it was stopped)."""
        if kind not in ("cancel", "now"):
            return False
        with self.lock:
            if self.committed:
                return False
            self.q.put((kind, source))
        cv = getattr(self.task, "cv", None)
        if cv is not None:
            with cv:
                cv.notify_all()
        return True


class _Real:
    def now(self) -> float:
        return time.monotonic()

    def wall_ms(self) -> int:
        return int(time.time() * 1000)

    def wait(self, cv, timeout: float) -> None:
        with cv:
            cv.wait(timeout)


def _emit(task, ev: str, data: dict) -> None:
    fn = getattr(task, "emit", None) or EMIT
    if fn:
        try:
            fn(ev, data)
        except Exception:  # noqa: BLE001  (a closed pipe must not turn a send into a crash)
            pass


def _cfg_of(task):
    cfg = getattr(task, "review_cfg", None)
    if cfg is None:
        cfg = getattr(getattr(task, "d", None), "cfg", None)
    return cfg if isinstance(cfg, dict) else {}


def settings_of(task) -> Settings:
    return Settings.load(_cfg_of(task))


def _active_address() -> str:
    try:
        return str(ACTIVE_WINDOW() or "") if ACTIVE_WINDOW else ""
    except Exception:  # noqa: BLE001
        return ""


def _module(name: str):
    try:
        return importlib.import_module(name)
    except Exception:  # noqa: BLE001  (not merged yet, or broken: the feature degrades, it does not crash)
        return None


class _Adapter:
    """What Hover reads from a Task (live: the page and window change between steps)."""

    def __init__(self, task) -> None:
        self.task = task

    hands = property(lambda s: s.task.hands)
    screen = property(lambda s: s.task.screen)
    page = property(lambda s: getattr(s.task, "page", None))
    win = property(lambda s: getattr(s.task, "win", None))
    bridge = property(lambda s: getattr(getattr(s.task, "d", None), "bridge", None))

    def draw(self, d: dict) -> None:
        _emit(self.task, "draw", d)

    def undraw(self, did: str) -> None:
        _emit(self.task, "draw", {"clear": True, "id": did})

    def window_arg(self) -> dict:
        fn = getattr(self.task, "window_arg", None)
        win = getattr(self.task, "win", None)
        if not callable(fn) or not win:
            return {}
        try:
            return fn(win.get("id"), [win])
        except Exception:  # noqa: BLE001
            return {}


def _kind_of(cand: Candidate) -> str:
    t = cand.target
    if cand.keyboard:
        return "keyboard"
    if t.element_n is not None or t.selector:
        return "web"
    if t.x is not None:
        return "pixel"
    return "command"


def _skip_reason(task, cand: Candidate, st: Settings) -> str:
    """"" when the pause runs; otherwise which source skipped it."""
    if st.seconds_for(cand.category) <= 0:
        return "setting_off"
    if getattr(task, "instant", False):
        return "request_phrase"
    return ""


LEARNER = None   # review_learn.Learner; tests inject a fake or a temp-file one


def _learner():
    global LEARNER
    if LEARNER is None:
        mod = _module("review_learn")
        if mod is None or not hasattr(mod, "Learner"):
            return None
        try:
            LEARNER = mod.Learner()
        except Exception:  # noqa: BLE001
            return None
    return LEARNER


def _learn_record(task, st: Settings, ticket: Ticket) -> None:
    """Count the finished pause and, when the habit is clear, offer a shorter one (never changes anything itself)."""
    if not st.learn:
        return
    ln = _learner()
    if ln is None:
        return
    cat = ticket.cand.category
    try:
        ln.record(cat, ticket.outcome, ticket.source)
        sug = ln.suggest(cat, st.seconds_for(cat))
    except Exception:  # noqa: BLE001
        return
    if sug is not None:
        _emit(task, "review_suggest", sug.event())


def _finish(task, pause: Pause | None, ticket: Ticket, outcome: str, source: str, hover, watchers,
            st: Settings | None, emit_end: bool = True) -> None:
    ticket.outcome, ticket.source = outcome, source
    if watchers is not None:
        try:
            watchers.stop()
        except Exception:  # noqa: BLE001
            pass
    if emit_end:   # the pill ends first: releasing the ring can take a bridge round trip
        _emit(task, "review_end", {"id": ticket.id, "outcome": outcome, "source": source})
    if hover is not None:
        try:
            hover.release()
        except Exception:  # noqa: BLE001
            pass
    if pause is not None and getattr(task, "pause", None) is pause:
        task.pause = None
    if st is not None:
        _learn_record(task, st, ticket)


def run_pause(task, cand: Candidate, hover=None, watchers=None, *, settings: Settings | None = None,
              seconds: float | None = None, clock=None) -> Ticket:
    """Hold, count down, and return the Ticket when the action may go ahead.  Blocks.  Raises ReviewCancelled
    when the user stopped it or the button moved.  `hover` (review_hover.Hover) parks the pointer; `watchers`
    (review_cancel.Watchers) adds the mouse/Esc/voice sources.  Both are optional."""
    clock = clock or getattr(task, "clock", None) or _Real()
    st = settings or settings_of(task)
    secs = _num(seconds, st.seconds_for(cand.category)) if seconds is not None else st.seconds_for(cand.category)
    secs = min(secs, MAX_SECONDS)
    ticket = Ticket(id=f"r{time.time_ns()}", cand=cand, seconds=secs)
    kind = _kind_of(cand)
    pause = Pause(task, ticket)
    task.pause = pause
    start = clock.now()
    rect = pointer = None
    park = None
    try:
        # HOVERING: the countdown does not start until the pointer is parked, so the user gets the full time.
        if hover is not None and kind != "command":
            try:
                park = hover.begin(cand.target, kind, secs)
            except Exception:  # noqa: BLE001  (no layout, hidden window...: the pill alone still works)
                park = None
        if park is not None:
            pointer = getattr(park, "pointer", None)
            rect = getattr(park, "rect", None)
        ticket.pointer = tuple(pointer) if pointer else None
        if kind in ("keyboard",) and not cand.target.window:
            cand.target.window = _active_address()
        ticket.t0 = clock.now()
        _emit(task, "review", {
            "id": ticket.id, "category": cand.category, "label": cand.label, "short": cand.short,
            "now_label": NOW_LABEL.get(cand.short, "Do it now"), "seconds": secs, "t0_ms": clock.wall_ms(),
            "kind": kind, "rect": list(rect) if rect else None, "pointer": list(pointer) if pointer else None,
            "can_mouse_cancel": bool(pointer), "instant_hint": True})
        if watchers is not None:
            try:
                watchers.start()
            except Exception:  # noqa: BLE001
                watchers = None
        outcome, source = _count(task, pause, cand, ticket, hover, watchers, st, kind, secs, start, clock)
    except BaseException:
        _finish(task, pause, ticket, "cancelled", "stop", hover, watchers, None)
        raise
    if outcome in ("cancelled", "target_lost"):
        _finish(task, pause, ticket, outcome, source, hover, watchers, st)
        raise ReviewCancelled(ticket, outcome, source)
    _finish(task, pause, ticket, outcome, source, hover, watchers, st)
    return ticket


def _count(task, pause, cand, ticket, hover, watchers, st, kind, secs, start, clock) -> tuple[str, str]:
    """COUNTING -> FIRING.  Returns (outcome, source)."""
    cv = getattr(task, "cv", None) or threading.Condition()
    t0 = ticket.t0
    last_verify = t0
    seen_far = 0
    can_mouse = ticket.pointer is not None and hover is not None and watchers is None
    verifies = hover is not None and kind in ("pixel", "web")
    while True:
        now = clock.now()
        if getattr(task, "stopped", False):
            return "cancelled", "stop"
        # signals: cancel beats now, whatever order they arrived in
        got: list[tuple[str, str]] = []
        while True:
            try:
                got.append(pause.q.get_nowait())
            except queue.Empty:
                break
        if watchers is not None:
            try:
                v = watchers.poll()
            except Exception:  # noqa: BLE001
                v = None
            if v:
                got.append(v)
        cancels = [s for k, s in got if k == "cancel"]
        if cancels:
            return "cancelled", cancels[0] if cancels[0] in ("voice", "esc", "button", "mouse", "stop", "key") else "button"
        nows = [s for k, s in got if k == "now"]
        if nows:
            return _fire(task, pause, watchers, hover, verifies, "instant",
                         nows[0] if nows[0] in ("voice", "button", "key") else "button")
        if now - start > HARD_CAP:
            return "cancelled", "stop"
        # target still the one the user was shown
        if now - last_verify >= VERIFY_EVERY:
            last_verify = now
            if verifies:
                try:
                    if hover.verify() is False:
                        return "target_lost", "target_changed"
                except Exception:  # noqa: BLE001  (cannot tell: keep going, the fire-time check decides)
                    pass
            if kind == "keyboard" and cand.target.window:
                cur = _active_address()
                if cur and cur != cand.target.window:
                    return "cancelled", "target_changed"
        # the mouse (only when the real cursor was parked and no Watchers does it)
        if can_mouse and now - t0 >= HOVER_GRACE:
            try:
                far = hover.moved_away(st.mouse_tol_px)
            except Exception:  # noqa: BLE001
                far = False
            seen_far = seen_far + 1 if far else 0
            if seen_far >= 2:   # a palm bump is one sample; a real move persists
                return "cancelled", "mouse"
        if now - t0 >= ticket.seconds:
            return _fire(task, pause, watchers, hover, verifies, "fired", "timeout")
        clock.wait(cv, min(TICK, max(0.0, ticket.seconds - (now - t0))))


def _fire(task, pause, watchers, hover, verifies: bool, outcome: str, source: str) -> tuple[str, str]:
    """FIRING: one last look at the control, then the point of no return.  A cancel that arrived while the control was
    being checked (a bridge round trip can take most of a second) still wins; after `commit` it is too late."""
    if verifies:
        try:
            if hover.verify() is False:
                return "target_lost", "target_changed"
        except Exception:  # noqa: BLE001
            pass
    return _commit(task, pause, watchers) or (outcome, source)


def _commit(task, pause, watchers) -> tuple[str, str] | None:
    """Close the pause to new signals.  Returns a cancel verdict if one is already waiting, else None (committed)."""
    if watchers is not None:
        try:
            watchers.stop()       # the mouse thread must not latch a verdict after the decision
        except Exception:  # noqa: BLE001
            pass
        try:
            v = watchers.poll()
        except Exception:  # noqa: BLE001
            v = None
        if v and v[0] == "cancel":
            return "cancelled", v[1] if v[1] in ("voice", "esc", "button", "mouse", "stop", "key") else "button"
    with pause.lock:
        while True:
            try:
                kind, src = pause.q.get_nowait()
            except queue.Empty:
                break
            if kind == "cancel":
                return "cancelled", src if src in ("voice", "esc", "button", "mouse", "stop", "key") else "button"
        if getattr(task, "stopped", False):
            return "cancelled", "stop"
        pause.committed = True
    return None


# ------------------------------------------------------------------------------------------------- hooks

def _make_hover(task, st: Settings):
    if not st.hover:
        return None
    mod = _module("review_hover")
    if mod is None or not hasattr(mod, "Hover"):
        return None
    try:
        return mod.Hover(_Adapter(task))
    except Exception:  # noqa: BLE001
        return None


def _watchers_class():
    """review_cancel.Watchers when that module exists (it adds the mouse and Esc sources); None otherwise."""
    mod = _module("review_cancel")
    return getattr(mod, "Watchers", None) if mod is not None else None


def _short(label: str) -> str:
    s = label.strip().rstrip("….").strip()
    return s[:1].lower() + s[1:] if s else "act"


def _execute(task, cand: Candidate, st: Settings) -> Ticket:
    """decide -> pause.  Returns the Ticket (outcome instant when nothing was held)."""
    skip = _skip_reason(task, cand, st)
    if skip:
        t = Ticket(id=f"r{time.time_ns()}", cand=cand, seconds=0.0, outcome="instant", source=skip)
        if skip == "request_phrase":
            _learn_record(task, st, t)
        return t
    if getattr(task, "dry", False):
        s = st.seconds_for(cand.category)
        t = Ticket(id="dry", cand=cand, seconds=s, outcome="", source="")
        t.note = f"would pause {s:g} s before {_short(cand.label)}"
        return t
    hover = _make_hover(task, st)
    kind = _kind_of(cand)
    wcls = _watchers_class() if kind in ("pixel", "web") else None
    # the Watchers need the ticket, which run_pause makes: hand them a lazy proxy
    watchers = _LazyWatchers(wcls, task, hover) if wcls is not None else None
    return run_pause(task, cand, hover, watchers, settings=st)


class _LazyWatchers:
    """Builds review_cancel.Watchers(task, hover, ticket) once the pause has its ticket (at start())."""

    def __init__(self, cls, task, hover) -> None:
        self.cls, self.task, self.hover, self.inner = cls, task, hover, None

    def start(self) -> None:
        pause = getattr(self.task, "pause", None)
        self.inner = self.cls(self.task, self.hover, pause.ticket if pause else None)
        self.inner.start()

    def poll(self):
        return self.inner.poll() if self.inner is not None else None

    def stop(self) -> None:
        if self.inner is not None:
            getattr(self.inner, "close", getattr(self.inner, "stop", lambda: None))()


_DETECT_FIELDS = ("user_text", "page", "win", "element", "host", "paid_ok", "cfg", "windows")


def _ctx(task, action: dict, windows) -> object | None:
    det = _module("review_detect")
    if det is None or not hasattr(det, "DetectCtx"):
        return None
    url = str(getattr(task, "url", "") or "")
    m = re.match(r"^[a-z][a-z0-9+.-]*://([^/?#:]+)", url, re.I)
    host = (m.group(1).lower() if m else "")
    elem = None
    try:
        if action.get("n") is not None and hasattr(task, "element"):
            elem = task.element(action.get("n"))
    except Exception:  # noqa: BLE001
        elem = None
    vals = {"user_text": getattr(task, "text", ""), "page": getattr(task, "page", None),
            "win": getattr(task, "win", None), "element": elem, "host": host,
            "paid_ok": bool(getattr(task, "paid_ok", False)), "cfg": _cfg_of(task), "windows": list(windows or []),
            "to_layout": getattr(getattr(task, "screen", None), "to_layout", None)}
    names = {f.name for f in dataclasses.fields(det.DetectCtx)} if dataclasses.is_dataclass(det.DetectCtx) \
        else set(_DETECT_FIELDS)
    try:
        return det.DetectCtx(**{k: v for k, v in vals.items() if k in names})
    except Exception:  # noqa: BLE001
        return None


def before(task, action: dict, windows) -> Ticket | None:
    """The hook in Task.act: detect a review-worthy final action and hold it.  None when nothing needs a pause."""
    task.kb_cand = None   # a verdict left over from an earlier action must never pause this one
    st = settings_of(task)
    if not st.enabled:
        return None
    det = _module("review_detect")
    if det is None or not hasattr(det, "classify"):
        return None
    ctx = _ctx(task, action, windows)
    if ctx is None:
        return None
    try:
        cand = det.classify(action, ctx)
    except Exception:  # noqa: BLE001  (a detector bug must never block or fake a send)
        return None
    if cand is None:
        return None
    if cand.keyboard and action.get("do") in INLINE_KEYBOARD and not getattr(task, "dry", False):
        task.kb_cand = cand   # keyboard_pause runs right before the final Enter, when the text is in the box
        return None
    tg = cand.target
    if tg.x is None and not cand.keyboard and hasattr(task, "point"):
        try:
            pt = task.point(action)
        except Exception:  # noqa: BLE001
            pt = None
        if pt:
            tg.x, tg.y = int(pt[0]), int(pt[1])
    if not tg.window and not cand.keyboard:
        tg.window = _active_address()
    if not tg.name and ctx is not None and getattr(ctx, "element", None):
        tg.name = str((ctx.element or {}).get("name", ""))
    return _execute(task, cand, st)


def keyboard_pause(task, category: str = "", label: str = "", window: str = "") -> Ticket | None:
    """The hold for sends that end in Enter (discord, whatsapp, type_in).  Called right before that Enter.
    Only runs when the detector approved this very action in `before` (not a note to self, not an AI chat, not a
    search box): `category` and `label` are only a fallback for the wording."""
    cand = getattr(task, "kb_cand", None)
    task.kb_cand = None
    st = settings_of(task)
    if cand is None or not st.enabled or cand.category not in CATEGORIES:
        return None
    if window:
        cand.target.window = window
    return _execute(task, cand, st)


def answer(task, cid: str, what: str) -> None:
    """stdin {"cmd":"review","id":..,"do":"cancel"|"now"} from the pill's buttons."""
    p = getattr(task, "pause", None)
    if p is None or p.ticket.id != cid or what not in ("cancel", "now"):
        return
    p.post(what, "button")


_BARE_YES = {"yes", "yeah", "yep", "ok", "sure", "haan", "theek", "hai", "bilkul", "go", "done", "confirm", "confirmed",
             "chalo", "kar", "do", "de", "ab", "bas", "alright", "fine", "on", "ahead"}


def hear(task, text: str, typed: bool = False) -> bool:
    """Words heard while a task runs.  True when a live pause took them (the caller then does nothing else).
    Always-on listening hears the room too, so by voice a bare "yes" / "ok" / "haan" does not skip the pause (a
    cancel word always counts, it is the safe direction); typed words and "send now" style phrases do."""
    p = getattr(task, "pause", None)
    if p is None:
        return False
    if parse_cancel(text):
        return p.post("cancel", "voice")
    v = parse_instant(text, "now")
    if v.instant and not typed and all(t in _BARE_YES or t in _NOW_FILL for t in _norm(text)):
        return False
    if v.instant:
        if not p.post("now", "voice" if not typed else "key"):
            return False             # too late: the click is already going out
        if _PLURAL.search(" ".join(_norm(text))):
            task.instant = True      # "send all of them now": the rest of this request goes straight through
        return True
    return False


def on_esc(task) -> bool:
    """One Esc ends a live pause.  (Task.esc still turns a second Esc inside a second into a task stop.)"""
    p = getattr(task, "pause", None)
    if p is None:
        return False
    return p.post("cancel", "esc")


# --------------------------------------------------------------------------------- settings from the bar

def apply_settings(cfg: dict, patch, save, emit=None) -> Settings:
    """stdin {"cmd":"review_settings","settings":{...}}: merge, validate, persist, tell the bar.  `patch` may carry
    "forget": true (the "Forget what it learned" button).  `save(key, value)` is nimbusd's save_config_value."""
    cur = Settings.load(cfg)
    new = cur.patched(patch) if isinstance(patch, dict) else cur
    if isinstance(patch, dict) and (patch.get("forget") or patch.get("forget_learned")):
        ln = _learner()
        try:
            if ln is not None:
                ln.forget()
        except Exception:  # noqa: BLE001
            pass
    if isinstance(patch, dict) and any(k in patch for k in cur.to_dict()):
        cfg["review_pause"] = new.to_dict()
        if save:
            save("review_pause", cfg["review_pause"])
    if emit:
        emit("review_settings", new.ui_dict())
    return new


def answer_suggestion(cfg: dict, sid: str, accept: bool, save, emit=None) -> None:
    """stdin {"cmd":"review_suggest_answer","id":..,"accept":bool}: accepting writes the shorter pause."""
    ln = _learner()
    if ln is None:
        return
    try:
        sug = ln.answer(sid, bool(accept))
    except Exception:  # noqa: BLE001
        return
    if sug is None:
        return
    patch = {"categories": {sug.category: False}} if not sug.seconds else \
        {"category_seconds": {sug.category: sug.seconds}}
    apply_settings(cfg, patch, save, emit)
