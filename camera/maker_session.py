"""Maker helper session: the ordered steps, the current step, and the wording rules. No camera in this file.

A session lives in memory only. It is never written to disk, never logged, and it disappears when the user ends it,
the camera kill switch trips, or the feature's camera consent is turned off. Nothing here can open the camera.
"""
import re
import threading

from . import consent, kill

FEATURE_ID = "maker-helper"
MAX_STEPS = 30
MAX_STEP_CHARS = 300

# Next-step results
MOVED, LAST, EMPTY = "moved", "last", "empty"

THERMOMETER_NOTE = "Use a thermometer for meat."
ELECTRIC_NOTE = "I can't confirm electrical or gas safety from a picture; have a qualified person check it."

_PROTEIN = re.compile(
    r"\b(?:chicken|beef|pork|lamb|mutton|goat|veal|steak|turkey|duck|sausages?|bacon|ham|keema|mince[d]?|kebabs?|tikka|"
    r"burgers?|ribs?|roast|meatballs?|meat|fish|salmon|tuna|cod|prawns?|shrimps?|seafood|patty|patties|drumsticks?|wings?)\b", re.I)
_COOKING = re.compile(
    r"\b(?:cook|bake|baking|roast|fry|frying|boil|simmer|grill|saute|sauté|stew|curry|soup|sauce|pasta|rice|dal|dough|bread|"
    r"cake|pizza|omelet+e?|pancakes?|biryani|recipe|dish|dinner|lunch|breakfast|noodles|salad|sandwich|toast|cookies?|"
    r"chicken|paneer|eggs?|potato(?:es)?|tea|coffee|curd|chutney|roti|paratha|dosa|idli)\b", re.I)
_ELECTRIC = re.compile(
    r"\b(?:mains|live wires?|voltage|volts?|240\s*v|230\s*v|120\s*v|110\s*v|breaker|fuse box|consumer unit|outlet|socket|"
    r"wiring|wires?|electrical|electric(?:ity)?|power supply|battery pack|lipo|gas|propane|butane|lpg)\b", re.I)
_CLEARANCE = re.compile(
    r"\b(?:(?:safe|ok|okay|fine|clear|good)\s+to\s+(?:touch|plug|power|switch|turn|energi[sz]e|use|connect|light|ignite|handle)"
    r"|(?:is|it'?s|looks?|appears?)\s+(?:completely\s+|totally\s+)?safe|no\s+(?:gas\s+)?leaks?|not\s+live|isolated|"
    r"de-?energi[sz]ed|dead\s+wires?|properly\s+(?:wired|earthed|grounded)|correctly\s+wired|good\s+to\s+(?:go|power))\b", re.I)
_STEP_LINE = re.compile(r"^\s*(?:(?:step\s*)?\d{1,2}\s*[.):\-]|[-*•]\s+)\s*(.+)$", re.I)
_THINK = re.compile(r"<think>.*?</think>", re.S)


def mentions_protein(*texts: str) -> bool:
    return any(_PROTEIN.search(t or "") for t in texts)


def mentions_electrical(*texts: str) -> bool:
    return any(_ELECTRIC.search(t or "") for t in texts)


def looks_like_cooking(task: str) -> bool:
    return bool(_COOKING.search(task or ""))


def _tidy(s: str) -> str:
    s = re.sub(r"\s+", " ", s or "").strip().strip("*_`")
    return s[:MAX_STEP_CHARS].rstrip()


def parse_steps(text: str) -> list:
    """Steps from a recipe, a manual or an LLM list: numbered lines, bullets, else one per line, else sentences."""
    text = _THINK.sub("", text or "").strip()
    if not text:
        return []
    lines = [l for l in text.splitlines() if l.strip()]
    numbered = [m.group(1) for l in lines if (m := _STEP_LINE.match(l))]
    if len(numbered) >= 2:
        steps = numbered
    elif len(lines) >= 2:
        steps = lines
    else:
        steps = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", text)
    out = [_tidy(s) for s in steps]
    return [s for s in out if len(s) >= 3][:MAX_STEPS]


def looks_like_steps(text: str) -> bool:
    """True when text pasted after a dish name is itself a step list (two or more lines or numbered items)."""
    lines = [l for l in (text or "").splitlines() if l.strip()]
    return len(lines) >= 2 or len(re.findall(r"(?:^|\s)\d{1,2}[.)]\s+\S", text or "")) >= 2


class MakerSession:
    """kind is 'cook' or 'build'. steps may be empty (a build session that only answers hardware questions)."""

    def __init__(self, kind: str, title: str, steps) -> None:
        self.kind = "cook" if kind == "cook" else "build"
        self.title = _tidy(title) or ("Cooking" if self.kind == "cook" else "Build session")
        self.steps = [_tidy(s) for s in steps if _tidy(s)][:MAX_STEPS]
        self.index = 0
        self.ended = False

    @property
    def total(self) -> int:
        return len(self.steps)

    @property
    def number(self) -> int:
        return self.index + 1 if self.steps else 0

    @property
    def current(self):
        return self.steps[self.index] if self.steps and not self.ended else None

    def next(self) -> str:
        if not self.steps:
            return EMPTY
        if self.index >= len(self.steps) - 1:
            return LAST
        self.index += 1
        return MOVED

    def end(self) -> None:
        self.steps = []
        self.index = 0
        self.title = ""
        self.ended = True

    def protein(self, *extra: str) -> bool:
        return mentions_protein(self.title, self.current or "", *extra)

    def electrical(self, *extra: str) -> bool:
        return mentions_electrical(self.title, self.current or "", *extra)

    def say_step(self) -> str:
        if not self.steps:
            return "There are no steps yet."
        return f"Step {self.number} of {self.total}: {self.current}"

    def card(self, note: str = "", checking: bool = False) -> dict:
        n, t = self.number, self.total
        return {"type": "maker", "id": "maker", "icon": "skillet" if self.kind == "cook" else "build",
                "kind": self.kind, "title": f"Step {n} of {t}" if t else (self.title or "Build session"),
                "heading": self.title, "text": self.current or "Ask me about a part, a connector or an LED.",
                "note": note, "step": n, "total": t, "checking": bool(checking),
                "label": "Session", "value": f"{n}/{t}" if t else "on"}


class SessionStore:
    """Holds the one live session. get() ends it by itself if the kill switch is tripped or consent has gone."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._s = None
        self._on_clear = None

    def start(self, session: MakerSession, on_clear=None) -> MakerSession:
        with self._lock:
            self._drop()
            self._s, self._on_clear = session, on_clear
            return session

    def get(self):
        with self._lock:
            if self._s is not None and (kill.is_tripped() or not consent.is_granted(FEATURE_ID)):
                self._drop(notify=True)
            return self._s

    def end(self) -> None:
        with self._lock:
            self._drop(notify=True)

    clear = end

    def _drop(self, notify: bool = False) -> None:
        s, cb = self._s, self._on_clear
        self._s = self._on_clear = None
        if s is not None:
            s.end()
            if notify and cb:
                try:
                    cb()
                except Exception:  # noqa: BLE001
                    pass


STORE = SessionStore()


def _on_kill(tripped: bool) -> None:
    if tripped:
        STORE.end()


def _on_consent(fid) -> None:
    if fid in (None, FEATURE_ID) and not consent.is_granted(FEATURE_ID):
        STORE.end()


def install_guards() -> None:
    """Clear the session the moment the kill switch trips or the feature is switched off (idempotent)."""
    kill.add_listener(_on_kill)
    consent.add_listener(_on_consent)


# ---------------------------------------------------------------- prompts and wording
SYSTEM = ("You are a careful kitchen and workshop helper looking at one photo. Reply in one or two short plain sentences. "
          "Say 'not sure' freely when the picture is unclear, too dark, out of focus or does not show enough. "
          "Doneness is only a suggestion. Never say that anything electrical, mains, battery or gas related is safe, "
          "isolated, off or correctly wired.")


def step_prompt(session: MakerSession) -> str:
    step = (session.current or "").rstrip(" .")
    return f"Step {session.number}: {step}. Does the image show this? Answer yes, no or not sure, with one reason."


def steps_request(kind: str, task: str) -> str:
    verb = "cook" if kind == "cook" else "do"
    return (f"Write the steps to {verb} this: {task}. Give 4 to 12 short steps as a numbered list, one action per step, "
            "plain text, no introduction and no closing remarks.")


def part_prompt(text: str, what: str, session) -> str:
    ctx = f" The current step is: {session.current}." if session is not None and session.current else ""
    return (f"The user is holding up a {what} and asked: \"{text}\".{ctx} Say whether it looks like the right {what} for the job. "
            "Note head type, drive, size, thread or markings you can actually see. Answer yes, no or not sure, with one reason.")


CONNECTOR_PROMPT = ("Identify the connector or port in the image (for example USB-C, USB-A, micro-USB, HDMI, DisplayPort, barrel jack, "
                    "RJ45, JST, Molex, Dupont header, XLR). Give its name and what it is used for in one short sentence. "
                    "Read any printed model number or label you can see. If you cannot tell, say not sure.")
LED_PROMPT = ("Describe the LED or indicator light: its colour, whether it looks steady or lit, and read any label, icon or model number "
              "next to it. One photo cannot show blinking, so say so if the pattern matters. Only say what a pattern means if printed text "
              "in the picture tells you; otherwise say not sure.")

_ERRORISH = re.compile(r"\b(?:error|fault|fail(?:ed|ure)?|alarm|warning|code\s*[A-Z]?\d+|E\d{1,3}|red|blinking|flashing|amber|orange)\b", re.I)


def looks_like_error(text: str) -> bool:
    return bool(_ERRORISH.search(text or ""))


def finish_answer(answer: str, session, *, doneness: bool, extra_context: str = "") -> str:
    """The model's words, unchanged, plus the safety copy. A 'not sure' stays 'not sure'. If the model gives
    electrical or gas clearance the answer is replaced: this feature never clears anything electrical or gas."""
    answer = _THINK.sub("", answer or "").strip() or "Not sure, I could not read the picture."
    elec = mentions_electrical(answer, extra_context) or (session is not None and session.electrical())
    if elec and _CLEARANCE.search(answer):
        return ELECTRIC_NOTE
    out = answer
    if elec:
        out = f"{out.rstrip()} {ELECTRIC_NOTE}"
    if doneness and session is not None and session.kind == "cook" and session.protein(answer, extra_context):
        out = f"{out.rstrip()} {THERMOMETER_NOTE}"
    return out
