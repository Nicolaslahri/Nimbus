"""Spoken persona for Nimbus talkback: brief, calm, lightly witty, original wording (no film lines).

`TextShaper.shape(text, kind, voice)` is the one call the forwarder needs. It returns a `Spoken` with
  spoken   what to say (normalised, short)
  shown    what stays on screen (the original text)
  voice    voice id after language routing
  truncated / reason   why the spoken line differs from the shown one
`TextShaper.prep` is the plain str->str hook for SpeechQueue(prep=...).
"""
import random
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .text import detect_lang, first_sentence, normalise, route_voice, word_count

FORMALITY = ("formal", "polished", "casual")

# Phrase pools per (kind, lang). Original wording. `wit` pools are optional extras, used at wit >= 1.
_EN: Dict[str, Dict[str, List[str]]] = {
    "ack": {
        "formal": ["Certainly.", "Right away.", "Understood.", "Very well."],
        "polished": ["On it.", "Right away.", "One moment.", "Understood."],
        "casual": ["On it.", "Sure thing.", "Give me a second.", "Got it."],
        "wit": ["On it. Kettle's on, figuratively.", "Working on it. No applause needed yet."],
    },
    "done": {
        "formal": ["That is done.", "Done.", "That has been taken care of."],
        "polished": ["Done.", "All sorted.", "That's taken care of."],
        "casual": ["Done.", "All sorted.", "There you go."],
        "wit": ["Done. That was almost too easy.", "All sorted. I'll try to look humble."],
    },
    "error": {
        "formal": ["That did not work. The details are on screen."],
        "polished": ["That didn't work. Details are on screen."],
        "casual": ["That didn't work. Have a look at the screen."],
        "wit": [],
    },
    "details": {
        "formal": ["The details are on screen."],
        "polished": ["Details are on screen."],
        "casual": ["The rest is on screen."],
        "wit": [],
    },
    "not_understood": {
        "formal": ["I did not catch that. Could you say it again?"],
        "polished": ["I didn't quite catch that. Once more?"],
        "casual": ["Sorry, didn't catch that. Again?"],
        "wit": ["I missed that. My ears, such as they are, were elsewhere."],
    },
    "cancelled": {
        "formal": ["Cancelled."],
        "polished": ["Cancelled."],
        "casual": ["Okay, dropped it."],
        "wit": [],
    },
    "greet": {
        "formal": ["Good to hear from you."],
        "polished": ["Here and listening."],
        "casual": ["Hey, I'm here."],
        "wit": ["Here, awake, and mostly useful."],
    },
}

# Hindi pools are gender-neutral on purpose: the Hindi voices include a female and a male speaker.
_HI: Dict[str, List[str]] = {
    "ack": ["ठीक है।", "अभी देखते हैं।", "एक मिनट।"],
    "done": ["हो गया।", "काम हो गया।"],
    "error": ["यह नहीं हो पाया। विवरण स्क्रीन पर है।"],
    "details": ["विवरण स्क्रीन पर है।"],
    "not_understood": ["ठीक से सुनाई नहीं दिया। फिर से बोलिए?"],
    "cancelled": ["रद्द कर दिया।"],
    "greet": ["जी, मैं यहीं हूँ।"],
}

_FILLER = re.compile(r"^\s*(?:(?:sure|certainly|absolutely|of course|great question|no problem|okay|ok|alright|"
                     r"definitely|got it)\b[\s,!.:—-]*)+", re.I)
_CONTRACTIONS = (("can't", "cannot"), ("won't", "will not"), ("don't", "do not"), ("doesn't", "does not"),
                 ("didn't", "did not"), ("isn't", "is not"), ("aren't", "are not"), ("it's", "it is"),
                 ("that's", "that is"), ("I'm", "I am"), ("I'll", "I will"), ("I've", "I have"),
                 ("there's", "there is"), ("couldn't", "could not"), ("wouldn't", "would not"))
_ERROR_HINT = re.compile(r"(Traceback \(most recent call last\)|^\s*File \".+\", line \d+|\b\w+(?:Error|Exception)\b:|"
                         r"\bstack trace\b|\bat \S+\(\S+:\d+:\d+\)|errno \d+|\bsegmentation fault\b)", re.I | re.M)
_LISTY = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+", re.M)


def looks_like_error(text: str) -> bool:
    """Stack traces and raw exception dumps: never read aloud."""
    return bool(_ERROR_HINT.search(text or ""))


def _has_block(text: str) -> bool:
    """Code fences, tables, or lists of 4+ items: content that belongs on screen."""
    if "```" in text or "~~~" in text:
        return True
    if len(_LISTY.findall(text)) >= 4:
        return True
    return len(re.findall(r"^\s*\|.*\|\s*$", text, re.M)) >= 2


@dataclass(frozen=True)
class Spoken:
    spoken: str
    shown: str
    voice: str
    lang: str = "en"
    truncated: bool = False
    reason: str = ""           # "" | "long" | "block" | "error"


class Persona:
    """Phrase picker. Formality: formal | polished (default) | casual. Wit: 0 none, 1 occasional, 2 frequent.
    `address` ("sir", "ma'am", a name) is added to short acknowledgements only, and never by default."""

    def __init__(self, formality: str = "polished", wit: int = 1, address: str = "", seed: Optional[int] = None):
        self.formality = formality if formality in FORMALITY else "polished"
        self.wit = max(0, min(2, int(wit)))
        self.address = (address or "").strip()
        self._rng = random.Random(seed)
        self._last: Dict[str, str] = {}

    def phrase(self, kind: str, lang: str = "en") -> str:
        if lang in ("hi", "hinglish"):
            pool = _HI.get(kind) or _HI["done"]
            return self._pick(kind, pool)
        pools = _EN.get(kind) or _EN["done"]
        pool = list(pools[self.formality])
        # wit never goes on errors, and only on a fraction of light lines
        if self.wit and kind in ("ack", "done", "greet", "not_understood") and pools.get("wit"):
            if self._rng.random() < (0.12 if self.wit == 1 else 0.35) and self.formality != "formal":
                pool = list(pools["wit"])
        out = self._pick(kind, pool)
        if self.address and kind in ("ack", "done", "greet") and out.endswith("."):
            out = out[:-1] + ", " + self.address + "."
        return out

    def _pick(self, kind: str, pool: List[str]) -> str:
        choices = [p for p in pool if p != self._last.get(kind)] or pool
        pick = self._rng.choice(choices)
        self._last[kind] = pick
        return pick

    def polish(self, text: str, lang: str = "en") -> str:
        """Calm the delivery of free text: no exclamation marks, no chirpy opener, contractions per formality."""
        if lang != "en":
            return text.replace("!", "।") if lang == "hi" else text.replace("!", ".")
        t = _FILLER.sub("", text) if len(text.split()) > 3 else text
        t = re.sub(r"!+", ".", t)
        t = re.sub(r"\.{2,}(?!\.)", "…", t)
        if self.formality == "formal":
            for a, b in _CONTRACTIONS:
                t = re.sub(r"\b" + re.escape(a) + r"\b", b, t, flags=re.I)
        t = t.strip()
        return (t[:1].upper() + t[1:]) if t else t


class TextShaper:
    """Everything between 'text on screen' and 'text for the engine'."""

    def __init__(self, persona: Optional[Persona] = None, max_words: int = 40, auto_language: bool = True):
        self.persona = persona or Persona()
        self.max_words = max(8, int(max_words))
        self.auto_language = auto_language

    def prep(self, text: str) -> str:
        """str -> str hook for SpeechQueue(prep=...): normalisation only, language detected per line."""
        return normalise(text, detect_lang(text))

    def shape(self, text: str, kind: str = "answer", voice: Optional[str] = None) -> Spoken:
        text = (text or "").strip()
        lang = detect_lang(text)
        vid = route_voice(text, voice, self.auto_language)
        plang = "en" if lang == "en" else ("hi" if lang == "hi" else "hinglish")
        if not text:
            return Spoken("", "", vid, plang)
        if looks_like_error(text):
            return Spoken(normalise(self.persona.phrase("error", plang), plang), text, vid, plang, True, "error")
        if kind == "status":
            body = normalise(self.persona.polish(text, plang), plang)
            return Spoken(body, text, vid, plang)
        if _has_block(text):
            lead = _prose_before_block(text)
            if lead:
                lead = self.persona.polish(lead, plang)
                if lead[-1] not in ".!?…।":
                    lead += "।" if plang == "hi" else "."
                spoken = normalise(first_sentence(lead, self.max_words), plang)
                spoken = (spoken + " " + self.persona.phrase("details", plang)).strip()
            else:
                spoken = self.persona.phrase("details", plang)
            return Spoken(spoken, text, vid, plang, True, "block")
        body = normalise(self.persona.polish(text, plang), plang)
        if word_count(body) > self.max_words:
            short = first_sentence(body, self.max_words)
            return Spoken((short + " " + self.persona.phrase("details", plang)).strip(), text, vid, plang, True, "long")
        return Spoken(body, text, vid, plang)


def _prose_before_block(text: str) -> str:
    """Intro sentence ahead of a code fence, table or list ('Here is the script:'), if there is one."""
    m = re.search(r"```|~~~|^\s*(?:[-*+•]|\d+[.)])\s+|^\s*\|", text, re.M)
    head = text[:m.start()] if m else ""
    head = head.strip().rstrip(":").strip()
    return head if 2 <= len(head.split()) <= 40 else ""
