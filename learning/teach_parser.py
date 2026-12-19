"""teach_parser: a pure regex + slot grammar that recognises teaching utterances. No model, no storage.

    parse("when I say good morning open gmail and calendar")
        -> TeachIntent(kind="rule", trigger="good morning", action_text="open gmail and calendar", scope="global", ...)
    parse("what is the weather")  -> None                              (not a teaching utterance)
    parse("when I say hello")     -> TeachIntent(kind="unparsed", ...)  (teach-like; the caller should ask)

Kinds: rule, alias, fact, preference, skill_request, forget, undo, show_learned, stop_learning, resume_learning,
demo_start, demo_stop, unparsed.  `skill_request` = the user NAMES a task to learn ("this is how you do Z in W"; the
caller then records a demonstration); `demo_start` = "watch me", the name is optional.

What this module does and does not do
  * parse() / is_teach_like() / redact() are pure functions of the text.
  * handle(ctx) is the `intercept` hook (core tries control_cmds, corrections, teach_parser in that order). It only
    looks at turns typed or spoken by the user: model-origin, system-origin and tainted turns (screen / page / file
    text) never teach. It stores nothing. It announces recognised intents on the core `on_teach` event
    (payload ctx, intent, result) so rules / facts_kind / skills can store them; it returns a Handled only when a
    subscriber set result["handled"], when it has to ask a question, or when it refuses (secret, incognito).
  * A multi-step rule is handed to the routines API through a guarded adapter if one exists (routines_adapter);
    otherwise the intent is returned for rules.py.
  * Secrets are never carried: a teach-like utterance that holds a password, key, card number or similar comes back
    with sensitive=True and every free-text field blanked.
  * Triggers that would hijack the safety vocabulary (yes, no, stop, cancel, confirm) or that match everything
    ("{x}") are refused (kind="unparsed", issues=[...]). The parser never decides a risk level; that is core's gate.

Slots: {name} (also <name> and [name]) in a trigger or an action, e.g. "play {thing} on spotify".
"""
from __future__ import annotations

import dataclasses
import importlib
import importlib.util
import re
import sys
from dataclasses import dataclass, field
from typing import Any

from .core import Handled, Op, Origin, builtin_secret_scan, normalize

KINDS = ("rule", "alias", "fact", "preference", "skill_request", "forget", "undo", "show_learned", "stop_learning",
         "resume_learning", "demo_start", "demo_stop", "unparsed")
TEACHING_KINDS = ("rule", "alias", "fact", "preference", "skill_request", "demo_start")
CONF_ACT = 0.7           # handle() announces intents at or above this confidence
CONF_ASK = 0.5           # an unparsed teach-like utterance at or above this gets a clarifying question
_MAX_TRIGGER, _MAX_ACTION = 200, 600


@dataclass
class TeachIntent:
    kind: str
    trigger: str = ""                               # normalised phrase (may hold {slot}); forget: the target
    action_text: str = ""                           # what to do / what it means / the fact; original casing
    scope: str = "global"                           # "global" or "app:<name>"
    slots: dict = field(default_factory=dict)       # {slot name: "text"} plus kind-specific keys
    confidence: float = 0.0
    steps: list = field(default_factory=list)       # rule: action_text split into ordered steps
    polarity: str = ""                              # preference: "always" | "never"
    issues: list = field(default_factory=list)      # why a candidate was downgraded to "unparsed"
    sensitive: bool = False                         # looked like it held a secret; free text was blanked
    lang: str = "en"                                # "en" | "hi" (Hindi / Hinglish)
    raw: str = ""                                   # the utterance, secret-shaped strings redacted

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


# ================================================================ text helpers
_QUOTES = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'", "«": '"',
                         "»": '"', "–": "-", "—": "-", "…": "..."})
_WAKE = re.compile(r"^(?:(?:hey|hi|ok|okay|yo)\s+)?nimbus\s*[,.!:]?\s+", re.I)
_LEAD_FILLER = re.compile(r"^(?:(?:ok(?:ay)?|so|now|well|alright|all right|right|listen|hey|also|and|um+|uh+|hmm+|by the way|"
                          r"btw|one more thing|oh|actually|haan|han|acha|accha|toh)\b[,.]?\s+)+", re.I)
_TRAIL = re.compile(r"(?:[\s,]+(?:please|plz|thanks|thank you|na|yaar|bhai|dost))*[\s.!]*$", re.I)


def _clean(text: str) -> tuple[str, bool]:
    """-> (text without wake word / filler / trailing politeness, was_question)."""
    t = (text or "").translate(_QUOTES).strip()
    t = re.sub(r"\s+", " ", t)
    t = _WAKE.sub("", t)
    t = _LEAD_FILLER.sub("", t)
    q = t.endswith("?")
    t = _TRAIL.sub("", t.rstrip("?")).strip()
    t = re.sub(r"[<\[]\s*([a-z_][a-z0-9_ ]{0,20}?)\s*[>\]]",
               lambda m: "{" + re.sub(r"\s+", "_", m.group(1).strip().lower()) + "}", t, flags=re.I)
    return t, q


_SLOT = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def _words(s: str) -> list[str]:
    return re.findall(r"[\w\u0900-\u097F{}'+.-]+", s or "", flags=re.UNICODE)


def _strip_q(s: str) -> str:
    s = (s or "").strip()
    while len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1].strip()
    return s.strip(" \t\"'`,;:-")


def _slot_names(s: str) -> list[str]:
    return list(dict.fromkeys(_SLOT.findall(s or "")))


def _slots_for_names(*texts: str) -> dict:
    return {n: "text" for tx in texts for n in _slot_names(tx)}


# ================================================================ secrets
_SECRET_WORDS = re.compile(
    r"\b(?:pass\s?words?|paasword|pasword|passcodes?|pass\s?phrases?|otps?|one[- ]time (?:code|password|pin)|cvv|cvc|"
    r"api[ _-]?keys?|secret[ _-]?keys?|private[ _-]?keys?|access[ _-]?tokens?|auth(?:entication)? tokens?|bearer|"
    r"seed phrase|recovery (?:code|phrase|key)|card (?:number|no)|credit card|debit card|ssn|social security|"
    r"aadhaar|aadhar|my pin|pin (?:is|code|number)|bank account (?:number|no))\b", re.I)
_SECRET_SHAPES = re.compile(
    r"(?:\bsk-[A-Za-z0-9_-]{16,}|\bghp_[A-Za-z0-9]{20,}|\bAKIA[0-9A-Z]{12,}|\bxox[abp]-[A-Za-z0-9-]{10,}|"
    r"\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY|"
    r"\b(?:\d[ -]?){13,19}\b|\b[A-Za-z0-9+/_-]{32,}={0,2}\b)")


def looks_secret(text: str) -> bool:
    t = text or ""
    if _SECRET_WORDS.search(t) or _SECRET_SHAPES.search(t):
        return True
    try:
        return bool(builtin_secret_scan(t))          # the core scanner is the single source of truth too
    except Exception:  # noqa: BLE001
        return True


def redact(text: str) -> str:
    t = _SECRET_SHAPES.sub("[redacted]", text or "")
    return "[redacted]" if builtin_secret_scan(t) else t


# ================================================================ apps and scope
_APPS = frozenset("""chrome chromium firefox brave edge safari opera vivaldi zen arc spotify vscode code terminal konsole kitty
alacritty wezterm discord slack telegram whatsapp signal gmail outlook thunderbird obsidian notion premiere photoshop
illustrator blender resolve vlc mpv youtube netflix jellyfin plex steam files nautilus dolphin explorer finder settings
calendar maps zoom teams word excel powerpoint libreoffice writer calc gimp krita figma canva github gitlab chatgpt claude
reddit twitter instagram facebook linkedin amazon notes calculator docs sheets drive music qbittorrent kdenlive obs
audacity postman cursor pycharm intellij xcode vim neovim emacs sublime notepad paint lightroom filmora capcut inkscape
handbrake""".split()) | {"google chrome", "microsoft edge", "vs code", "visual studio code", "premiere pro", "adobe premiere pro",
                         "after effects", "davinci resolve", "file explorer", "android studio", "google docs",
                         "google sheets", "google drive", "whatsapp web"}
_NOT_APPS = frozenset("""a an the my our your this that these those every all any each new other another same one some english hindi
hinglish general future order short fact case time background foreground silence private public peace fullscreen full
parallel sequence morning evening night afternoon today tomorrow yesterday monday tuesday wednesday thursday friday
saturday sunday mondays tuesdays wednesdays thursdays fridays saturdays sundays weekdays weekends lowercase uppercase
caps bold italics detail brief long summary addition particular here there it them him her me you us now next once
example instance good real sure starters""".split())


def _app_ok(app: str, *, trusted_sep: bool = False, cap: bool = False) -> bool:
    a = normalize(app)
    if not a or len(a.split()) > 3 or len(a) > 30:
        return False
    if a.split()[0] in _NOT_APPS or a in _NOT_APPS:
        return False
    if a in _APPS:
        return True
    if cap and len(a.split()) == 1 and app.strip()[:1].isupper() and a.isalpha():
        return True                                     # "in Shotcut": a capitalised single word is a name
    return trusted_sep


def _scope_of(app: str) -> str:
    a = normalize(re.sub(r"\s+(?:app|application|window|browser|program)$", "", app.strip(), flags=re.I))
    return f"app:{a}" if a else "global"


_LEAD_SCOPE = re.compile(
    r"^(?:(?:when|while)\s+(?:i'?m|i am|you'?re|you are|we'?re)\s+(?:in|on|using|inside)|when using|while using|in|inside|on|for|within)"
    r"\s+(?:the\s+)?(?P<app>[\w.+-]+(?:\s[\w.+-]+){0,2}?)(?:\s+app)?(?P<sep>\s*[,:]\s*|\s+(?=when(?:ever)?\b|if\b|every time\b|"
    r"from now\b|always\b|never\b|this is\b|here'?s\b|here is\b|i'?ll\b|let me\b|remember\b|to\b))(?P<rest>.+)$", re.I)
_TAIL_SCOPE = re.compile(
    r"^(?P<body>.+?)\s*,?\s+(?:only|just)\s+(?:in|inside|within|on|for|when (?:i'?m |i am )?(?:in|using|on)|while (?:i'?m |i am )?"
    r"(?:in|using|on))\s+(?:the\s+)?(?P<app>[\w.+-]+(?:\s[\w.+-]+){0,2}?)(?:\s+app)?$", re.I)


def _scope_from_tail(body: str) -> tuple[str, str]:
    m = _TAIL_SCOPE.match(body)
    if m and _app_ok(m.group("app")):
        return m.group("body").strip(" ,"), _scope_of(m.group("app"))
    return body, "global"


def _task_and_app(task: str) -> tuple[str, str]:
    """'open a file in chrome' -> ('open a file', 'app:chrome'); the task is kept whole when no app is named."""
    task = _strip_q(task.strip(" ,.;"))
    m = re.match(r"^(?P<z>.+?)\s+(?:in|on|inside|within|using|with)\s+(?:the\s+)?(?P<app>[\w.+-]+(?:\s[\w.+-]+){0,2}?)(?:\s+app)?$", task, re.I)
    if m and _app_ok(m.group("app"), cap=True):
        return m.group("z"), _scope_of(m.group("app"))
    return task, "global"


# ================================================================ actions: splitting and Hindi mapping
_VERBS = (r"(?:open|launch|start|play|go to|goto|show|say|reply|respond|answer|send|press|type|click|mute|unmute|close|"
          r"switch|turn|set|read|tell|call|text|search|find|take|lock|pause|resume|stop|skip|run|navigate|bring|put|toggle|"
          r"enable|disable|increase|decrease|lower|raise|minimi[sz]e|maximi[sz]e|copy|paste|save|email|write|create|make|"
          r"look up|check|remind|schedule|log|shut ?down|restart|reboot|sleep|hibernate|volume|brightness|screenshot|"
          r"dim|brighten|focus|snap|tile|record|download|upload|share|post|tweet|dial|ping)")
_VERB_AT = re.compile(rf"\s+(?={_VERBS}\b)", re.I)
_STEP_SPLIT = re.compile(rf"\s*(?:,?\s+and then\s+|\s+then\s+|\s*;\s*|\s+and\s+(?={_VERBS}\b)|,\s*(?={_VERBS}\b)|\s+after that\s+)\s*", re.I)
_ALIAS_MARK = (r"(?:i\s+(?:actually\s+)?(?:mean|meant)|i\s+am\s+saying|it\s+means|that\s+means|this\s+means|means|"
               r"is\s+short\s+for|is\s+shorthand\s+for|stands\s+for|is\s+another\s+(?:way|word|name)\s+(?:of|for)|"
               r"is\s+the\s+same\s+as|is\s+same\s+as)")
_LEAD_MARK = re.compile(
    r"^(?:[,;:]\s*)?(?:(?:and\s+)?then\s+|(?:you\s+)?(?:should|must|need to|have to|has to|will|shall|gotta)\s+|"
    r"(?:i\s+want|i'd\s+like|i\s+would\s+like|i\s+need|i\s+expect)\s+you\s+to\s+|you(?:'re| are)\s+to\s+|"
    r"(?:please|just|simply)\s+|(?:you\s+)?(?:do|perform|execute|trigger)\s+|to\s+|you\s+(?=(?:say|reply|respond|answer|"
    r"open|launch|play|run|start|show|send|press|type)\b))+", re.I)


def _clean_action(a: str) -> str:
    a = _LEAD_MARK.sub("", (a or "").strip())
    a = re.sub(r"^(?:and|so|that|then)\s+", "", a, flags=re.I).strip(" ,;")
    if len(a) >= 2 and a[0] in "\"'" and a[-1] == a[0] and a.count(a[0]) == 2:
        a = a[1:-1].strip()
    return a


def _steps(action: str) -> list[str]:
    parts = [p.strip(" ,;.") for p in _STEP_SPLIT.split(action or "") if p and p.strip(" ,;.")]
    return parts or ([action.strip()] if action and action.strip() else [])


_HI_ACTION = [
    (re.compile(r"^(?P<o>.+?)\s+(?:khol(?:o|na|iye|iyega)?(?:\s+(?:do|dena|de|dijiye|diyo))?|kholo)$", re.I), "open {o}"),
    (re.compile(r"^(?P<o>.+?)\s+(?:band|bandh)\s+(?:karo|kar\s*do|kar\s*dena|karna|kariye|kardo)$", re.I), "close {o}"),
    (re.compile(r"^(?P<o>.+?)\s+(?:chalu|shuru|start)\s+(?:karo|kar\s*do|kar\s*dena|karna|kardo)$", re.I), "start {o}"),
    (re.compile(r"^(?P<o>.+?)\s+(?:chalao|chala\s*do|chalana|chalaao|chalaiye)$", re.I), "start {o}"),
    (re.compile(r"^(?P<o>.+?)\s+(?:laga\s*do|lagao|lagana|laga\s*dena)$", re.I), "play {o}"),
    (re.compile(r"^(?P<o>.+?)\s+(?:bhejo|bhej\s*do|bhejna|bhej\s*dena)$", re.I), "send {o}"),
    (re.compile(r"^(?P<o>.+?)\s+(?:dikhao|dikha\s*do|dikhana|dikha\s*dena)$", re.I), "show {o}"),
    (re.compile(r"^(?P<o>.+?)\s+(?:bolo|bol\s*do|bolna|bol\s*dena)$", re.I), "say {o}"),
    (re.compile(r"^(?P<o>.+?)\s+(?:kar\s*do|karo|karna|kardo|kar\s*dena|kariye|karein)$", re.I), "{o}"),
    (re.compile(r"^(?P<o>.+?)\s+(?:खोलो|खोल दो|खोलना)$"), "open {o}"),
    (re.compile(r"^(?P<o>.+?)\s+(?:बंद करो|बंद कर दो|बंद करना)$"), "close {o}"),
    (re.compile(r"^(?P<o>.+?)\s+(?:चलाओ|चला दो|चलाना)$"), "start {o}"),
]


def _hi_action(a: str) -> str:
    a = _strip_q(a)
    parts = [p for p in re.split(r"\s+(?:aur|phir|fir|uske baad|और|फिर)\s+", a) if p.strip()]
    out = []
    for p in parts or [a]:
        p = p.strip(" ,.")
        for rx, tpl in _HI_ACTION:
            m = rx.match(p)
            if m:
                p = tpl.format(o=_strip_q(m.group("o")))
                break
        out.append(p)
    return " and ".join(out) if len(out) > 1 else (out[0] if out else a)


def _mk(kind: str, conf: float, **kw) -> TeachIntent:
    return TeachIntent(kind=kind, confidence=round(conf, 2), **kw)


_DEVA = re.compile(r"[\u0900-\u097F]")


def _trigger_norm(raw: str) -> str:
    """core.normalize, except Devanagari is kept whole (normalize drops combining vowel signs)."""
    s = _strip_q(raw)
    if _DEVA.search(s):
        return re.sub(r"\s+", " ", re.sub(r"[^\w\u0900-\u097F{}\s'-]", " ", s.lower())).strip()
    return normalize(s)


# ================================================================ rules: "when I say X do Y"
_ALIAS_MID = re.compile(rf"^(?P<t>.+?)\s*[,;:]?\s+(?P<m>{_ALIAS_MARK})\s+(?P<a>.+)$", re.I)
_QUOTED = re.compile(r"^(?P<q>\"[^\"]+\"|'[^']+'(?=[\s,;:]|$))\s*(?P<rem>.*)$")


def _verb_boundary(rest: str, *, max_words_left: int = 12) -> int | None:
    """Index of the first whitespace before a verb that has >=1 word in front of it, else None."""
    for m in _VERB_AT.finditer(rest):
        if m.start() > 0 and len(rest[:m.start()].split()) <= max_words_left:
            return m.start()
    return None


def _split_trigger_action(rest: str) -> tuple[str, str, float, str] | None:
    """rest = everything after 'when I say'. -> (trigger, action or alias target, confidence, mode) mode rule|alias."""
    rest = rest.strip()
    m = _QUOTED.match(rest)
    if m:
        t, rem = _strip_q(m.group("q")), m.group("rem").strip()
        am = re.match(rf"^[,;:]?\s*{_ALIAS_MARK}\s+(?P<a>.+)$", rem, re.I)
        if am:
            return t, _strip_q(am.group("a")), 0.95, "alias"
        a = _clean_action(rem)
        return (t, a, 0.95, "rule") if a else (t, "", 0.5, "rule")
    am = _ALIAS_MID.match(rest)
    if am:
        return am.group("t").strip(" ,"), _strip_q(am.group("a")), 0.9, "alias"
    cm = re.match(r"^(?P<t>[^,;:]+?)\s*[,;:]\s*(?P<a>.+)$", rest)         # comma: the left part must not hold the action verb
    if cm and _verb_boundary(cm.group("t")) is None and len(cm.group("t").split()) <= 8:
        return cm.group("t"), _clean_action(cm.group("a")), 0.88, "rule"
    for rx, conf in (
        (r"^(?P<t>.+?)\s+(?:and\s+)?then\s+(?P<a>.+)$", 0.85),
        (r"^(?P<t>.+?)\s+(?:(?:you|nimbus)\s+)?(?:should|must|need to|have to|has to|gotta|will|shall)\s+(?P<a>.+)$", 0.85),
        (r"^(?P<t>.+?)\s+(?:i\s+want|i'd\s+like|i\s+would\s+like|i\s+need|i\s+expect)\s+you\s+to\s+(?P<a>.+)$", 0.85),
        (r"^(?P<t>.+?)\s+(?:you\s+)?(?:do|perform|execute|trigger)\s+(?P<a>.+)$", 0.85),
        (r"^(?P<t>.+?)\s+you\s+(?P<a>(?:say|reply|respond|answer|open|launch|play|run|start|show|send|press|type)\b.+)$", 0.85),
        (r"^(?P<t>.+?)\s+(?P<a>run\s+.+)$", 0.8),
    ):
        mm = re.match(rx, rest, re.I)
        if mm and mm.group("t").strip() and _verb_boundary(mm.group("t")) is None:
            return mm.group("t"), _clean_action(mm.group("a")), conf, "rule"
    i = _verb_boundary(rest)
    if i is not None:
        return rest[:i], _clean_action(rest[i:]), 0.72, "rule"
    return None


_RULE_HEAD = re.compile(
    r"^(?:when(?:ever)?|if|every\s*time|each\s*time|any\s*time|once|as soon as)\s+(?:i|you\s+hear\s+me|you\s+hear|we)\s+"
    r"(?:say|said|tell\s+you|ask(?:\s+you)?(?:\s+(?:for|to))?|type|call|mention|write|text|command)\s*"
    r"(?:the\s+(?:word|phrase|command)\s+)?[:,]?\s*(?P<rest>.*)$", re.I)


def _rule_from_rest(rest: str) -> TeachIntent:
    sp = _split_trigger_action(rest) if rest.strip() else None
    if not sp:
        trig = _trigger_norm(rest) if rest.strip() else ""
        return _mk("unparsed", 0.5 if trig else 0.35, trigger=trig, issues=["no_action"])
    t, a, conf, mode = sp
    scope = "global"
    if a:
        body, tail = _scope_from_tail(a)
        if tail != "global":
            a, scope = body, tail
    trig = _trigger_norm(t)
    if not trig:
        return _mk("unparsed", 0.4, issues=["no_trigger"])
    if not a:
        return _mk("unparsed", 0.5, trigger=trig, issues=["no_action"])
    if mode == "alias":
        return _mk("alias", conf, trigger=trig, action_text=a, scope=scope)
    return _mk("rule", conf, trigger=trig, action_text=a, scope=scope, steps=_steps(a))


# ================================================================ Hindi / Hinglish
_HI_SAY = (r"(?:bol(?:ta\s+hoon|ta\s+hu|ta\s+hun|ti\s+hoon|ti\s+hu|unga|ungi|oon|un|u|ein|e|o|ta)|"
           r"kah(?:ta\s+hoon|ta\s+hu|ta\s+hun|oon|un|u|e)|likh(?:oon|un|u))")
_HI_JAB = re.compile(r"^(?:jab(?:\s+bhi)?|jabhi|jo\s+bhi)\s+(?:(?:main|mai|mein|me|mujhe|hum|ham)\b\s*)?(?P<body>.+)$", re.I)
_HI_TO = r"(?:,\s*)?(?:(?:to|toh|tab\s+to|tab\s+toh|tab)\s+)?"
_HI_ALIAS_ACT = re.compile(r"^(?:mera\s+|mere\s+)?(?:matlab|meaning|mtlb)\s+(?:hai\s+|hota\s+hai\s+)?(?P<y>.+?)(?:\s+(?:hai|hota\s+hai|hota))?$", re.I)


def _hi_rule(t: str) -> TeachIntent | None:
    m = _HI_JAB.match(t)
    if not m:
        return None
    body = m.group("body").strip()
    q = _QUOTED.match(body)
    trig = act = None
    if q:                                               # jab main 'good morning' bolun to ...
        trig = _strip_q(q.group("q"))
        rem = re.sub(rf"^{_HI_SAY}\b\s*", "", q.group("rem").strip(), flags=re.I)
        act = re.sub(rf"^{_HI_TO}", "", rem, flags=re.I).strip()
    else:
        m1 = re.match(rf"^(?P<t>.+?)\s+{_HI_SAY}\b\s*{_HI_TO}(?P<a>.+)$", body, re.I)
        m2 = re.match(rf"^{_HI_SAY}\s+(?P<t>.+?)\s*(?:,\s*|\s+)(?:to|toh|tab\s+to|tab\s+toh|tab)\s+(?P<a>.+)$", body, re.I)
        mm = m1 or m2
        if mm:
            trig, act = _strip_q(mm.group("t")), mm.group("a").strip()
        else:
            m3 = re.match(rf"^(?P<t>.+?)\s+{_HI_SAY}\s*$", body, re.I)
            if m3:
                return _mk("unparsed", 0.5, trigger=_trigger_norm(m3.group("t")), lang="hi", issues=["no_action"])
    if not trig:
        return None
    if not act:
        return _mk("unparsed", 0.5, trigger=_trigger_norm(trig), lang="hi", issues=["no_action"])
    am = _HI_ALIAS_ACT.match(act)
    if am:
        return _mk("alias", 0.9, trigger=_trigger_norm(trig), action_text=_strip_q(am.group("y")), lang="hi")
    a = _hi_action(act)
    return _mk("rule", 0.85, trigger=_trigger_norm(trig), action_text=a, steps=_steps(a), lang="hi")


def _hi_rule_deva(t: str) -> TeachIntent | None:
    m = re.match(r"^जब\s+(?:मैं|मै|में)?\s*(?P<t>.+?)\s+(?:बोलूं|बोलूँ|बोलता हूं|बोलता हूँ|कहूं|कहूँ|बोलो|बोले)\s*(?:तो|तब)?\s+(?P<a>.+)$", t)
    if not m:
        return None
    a = _hi_action(m.group("a"))
    return _mk("rule", 0.85, trigger=_trigger_norm(m.group("t")), action_text=a, steps=_steps(a), lang="hi")


_ALIAS_X_BAD = re.compile(r"^(?:that|this|it|which|what|who|why|how|when|where|if|and|but|so|does|do|did|is|are|was|were|there|he|she|"
                          r"they|i|you|we|nothing|something|everything|anything|no|yes|not|then|because|since|while|whatever|silence)\b", re.I)


def _alias_x_ok(x: str) -> bool:
    x = _strip_q(x)
    return bool(x) and 1 <= len(_words(x)) <= 5 and not _ALIAS_X_BAD.match(x) and "?" not in x


def _fact_slots(c: str) -> dict:
    m = re.match(r"^(?:my|our)\s+(?P<k>[\w' -]{1,40}?)\s+(?:is|are|was|=|:)\s+(?P<v>.+)$", c, re.I)
    if m:
        return {"owner": "user", "subject": normalize(m.group("k")), "value": m.group("v").strip()}
    m = re.match(r"^(?P<k>[\w' .-]{1,40}?)\s+(?:is|are)\s+(?P<v>.+)$", c, re.I)
    if m and len(m.group("k").split()) <= 5:
        return {"subject": normalize(m.group("k")), "value": m.group("v").strip()}
    m = re.match(r"^i(?:'m| am)\s+(?P<v>.+)$", c, re.I)
    if m:
        return {"owner": "user", "subject": "self", "value": m.group("v").strip()}
    return {}


def _parse_hi(t: str) -> TeachIntent | None:
    tl = t.lower()
    if re.search(r"\b(?:seekhna|sikhna)\s+(?:shuru|chalu|start)\b|सीखना शुरू", tl):
        return _mk("resume_learning", 0.9, lang="hi")
    if (re.search(r"\b(?:seekhna|sikhna)\s+(?:band|bandh|roko|ruk|rok)\b", tl) or re.search(r"\b(?:ab\s+)?mat\s+(?:seekho|sikho)\b", tl)
            or re.search(r"\byaad\s+mat\s+(?:rakho|rakhna)\b", tl) or "सीखना बंद" in t or "याद मत रखो" in t):
        return _mk("stop_learning", 0.9, slots={"duration": "this" if re.search(r"\b(?:ye|yeh|isse|ise)\b", tl) else "until_resumed"},
                   lang="hi")
    if (re.search(r"\bkya(?:\s+kya)?\s+(?:seekh|sikh|seekha|sikha|seekhe|sikhe|seekhi|sikhi)\w*", tl)
            or re.search(r"\bseekh(?:a|i|e)\s+hu(?:a|i|e)\s+(?:cheez|baat|kuch|sab)\w*\s+(?:dikhao|batao|bataiye)", tl)
            or re.search(r"क्या\s+(?:क्या\s+)?सीखा", t)):
        return _mk("show_learned", 0.9, lang="hi")
    fm = re.match(r"^(?:(?P<t>.+?)\s+)?(?:bhool|bhul|भूल)\s*(?:jao|ja|jana|jaana|jaiye|jaye|ja\s*do|jaao|जाओ)(?:\s+na)?$", tl)
    if fm:
        tgt = (fm.group("t") or "").strip()
        if tgt in ("", "ye", "yeh", "wo", "woh", "isse", "usse", "isko", "usko", "ye wala", "wo wala"):
            return _mk("forget", 0.85 if tgt else 0.6, slots={"last": True, "all": False, "target": ""}, lang="hi")
        if tgt in ("sab", "sab kuch", "sabkuch", "sab kuchh", "ye sab", "wo sab", "sab ye"):
            return _mk("forget", 0.85, slots={"last": False, "all": True, "target": ""}, lang="hi")
        tgt = _trigger_norm(re.sub(r"\s+(?:ke\s+(?:baare|bare)\s+(?:mein|me))$", "", tgt))
        return _mk("forget", 0.8, trigger=tgt, slots={"last": False, "all": False, "target": tgt}, lang="hi")
    if re.match(r"^(?:jo\s+(?:abhi\s+)?)(?:seekha|sikha|sikhaya|sikhaaya|bataya|yaad\s+rakha)\s+(?:wo\s+|woh\s+|usse\s+|usko\s+)?"
                r"(?:undo|wapas|hata)\w*(?:\s+(?:karo|kar\s*do|do))?$", tl):
        return _mk("undo", 0.9, slots={"target": "last_learned"}, lang="hi")
    if re.match(r"^(?:(?:ye|yeh|wo|woh|isko|isse|usko)\s+)?undo\s+(?:karo|kar\s*do|kardo|kar\s*dena|kariye)$", tl):
        return _mk("undo", 0.55, slots={"target": "last"}, lang="hi")
    if (re.match(r"^(?:dekho|dekhna|dekh)\s+(?:main|mai|mein)\s+(?:kaise|kese|kaisey)\s+\w+(?:\s+(?:hoon|hu|hun))?(?:\s+(?:ye|yeh|isse))?$", tl)
            or re.match(r"^(?:ye|yeh|isse)\s+(?:seekho|sikho|dekho)$", tl) or re.match(r"^mujhe\s+dekho$", tl)
            or re.match(r"^main\s+(?:tumhe|tujhe|aapko|tumhein)\s+(?:dikhata|dikhaata|dikhati|sikhata|sikhaata|sikhati)\s+(?:hoon|hu|hun)$", tl)):
        return _mk("demo_start", 0.85, lang="hi")
    if re.match(r"^(?:recording|demo)\s+(?:band|bandh)\s+(?:karo|kar\s*do|kardo)$", tl) or re.match(r"^bas\s+itna\s+hi$", tl):
        return _mk("demo_stop", 0.8, lang="hi")
    sm = re.match(r"^(?:ye\s+|yeh\s+)?(?P<z>.+?)\s+(?:(?:aise|aisey|is\s+tarah|iss\s+tarah|is\s+tarike\s+se)\s+"
                  r"(?:karte|karta|karo|karna|karein|hota|hote|kiya\s+jata|kiya\s+jaata)(?:\s+(?:hain|hai|ho|hein))?|karne\s+ka\s+"
                  r"(?:tarika|tareeka)\s+(?:ye|yeh)\s+hai)$", t, re.I)
    if sm:
        z, scope = sm.group("z").strip(), "global"
        am = re.match(r"^(?P<z>.+?)\s+(?P<app>[\w.+-]+)\s+(?:mein|me|main|par|pe)$", z, re.I)
        if am and _app_ok(am.group("app"), cap=True):
            z, scope = am.group("z"), _scope_of(am.group("app"))
        z = re.sub(r"^(?:ye|yeh)\s+", "", z, flags=re.I)
        return _mk("skill_request", 0.8, trigger=_trigger_norm(z), scope=scope, lang="hi")
    am = (re.match(r"^(?P<x>.+?)\s+(?:ka|ke|ki)\s+(?:matlab|mtlb|meaning)\s+(?:hai\s+)?(?P<y>.+?)(?:\s+(?:hai|hota\s+hai|hota))?$", tl)
          or re.match(r"^(?P<x>.+?)\s+se\s+(?:mera|mere)\s+(?:matlab|mtlb)\s+(?P<y>.+?)(?:\s+(?:hai|hota\s+hai))?$", tl)
          or re.match(r"^(?P<x>.+?)\s+(?:का|के|की)\s+मतलब\s+(?P<y>.+?)\s+है$", t))
    if am and _alias_x_ok(am.group("x")):
        return _mk("alias", 0.85, trigger=_trigger_norm(am.group("x")), action_text=_strip_q(am.group("y")), lang="hi")
    r = _hi_rule(t) or _hi_rule_deva(t)
    if r:
        return r
    fm = (re.match(r"^(?:ye\s+|yeh\s+)?(?:yaad\s+rakho|yaad\s+rakhna|yaad\s+rakh\s+lo|yaad\s+rakhiye|dhyan\s+rakho|dhyan\s+rakhna|"
                   r"dhyan\s+me\s+rakho|note\s+kar\s+lo|याद\s+रखो|याद\s+रखना)\s*(?:ki|ke|कि)?\s*[,:]?\s*(?P<c>.+)$", t, re.I)
          or re.match(r"^(?P<c>.+?)[,]?\s+(?:ye\s+|isse\s+|ise\s+)?(?:yaad\s+rakh(?:o|na|\s+lo)|याद\s+रखना)$", t, re.I))
    if fm:
        c = fm.group("c").strip()
        if re.search(r"\b(?:pasand|chahiye|hamesha|humesha|kabhi|mat\s+\w+|nahi\s+karna)\b", c, re.I):
            neg = bool(re.search(r"\b(?:mat|nahi|nahin|kabhi\s+nahi)\b", c, re.I))
            return _mk("preference", 0.8, action_text=c, polarity="never" if neg else "always", lang="hi")
        return _mk("fact", 0.85, action_text=c, slots=_fact_slots(c), lang="hi")
    pm = re.match(r"^(?:ab\s+se|aaj\s+se|isse\s+aage|ab\s+aage\s+se|aage\s+se|अब\s+से|आज\s+से)\s*[,]?\s*(?P<c>.+)$", t, re.I)
    if pm:
        inner = _parse_hi(pm.group("c").strip())
        if inner and inner.kind in ("rule", "alias"):
            return inner
        c = re.sub(r"^(?:hamesha|humesha)\s+", "", pm.group("c").strip(), flags=re.I)
        neg = bool(re.search(r"\b(?:mat|nahi|nahin|kabhi)\b", c, re.I))
        return _mk("preference", 0.8, action_text=c, polarity="never" if neg else "always", lang="hi")
    hm = re.match(r"^(?:hamesha|humesha|हमेशा)\s+(?P<c>.+)$", t, re.I)
    if hm:
        c = hm.group("c").strip()
        imp = bool(re.search(r"\b(?:karna|karo|karein|kholna|use|rakho|dena|bhejna|dikhana|batana|rakhna|lagana|chalana)\b", c, re.I))
        return _mk("preference", 0.8 if imp else 0.55, action_text=c, polarity="always", lang="hi")
    nm = (re.match(r"^kabhi\s+(?:bhi\s+)?(?P<c>.+?)\s+(?:mat|nahi|nahin)\s+(?P<v>\w+)$", t, re.I)
          or re.match(r"^(?P<c>.+?)\s+(?:kabhi\s+(?:bhi\s+)?)?mat\s+(?:karna|karo|kijiye|karein|karnaa)$", t, re.I))
    if nm and _words(nm.group("c")):
        verb = nm.groupdict().get("v") or ""
        return _mk("preference", 0.8, action_text=f'{nm.group("c").strip()} {verb}'.strip(), polarity="never", lang="hi")
    return None


# ================================================================ English control families
_STOP_QUAL = (r"(?:\s+(?:now|please|for now|for a (?:while|bit|minute|moment)|for \d+\s*(?:min(?:ute)?s?|hours?|hrs?)|for an? hour|"
              r"until i say|until further notice|from now on|everything|anything|this|that|from (?:this|me|now)|on this|right now|"
              r"today|here|in this (?:app|window)|any ?more|anymore|at all|altogether|completely|entirely))*")


def _duration(tl: str) -> dict:
    m = re.search(r"for\s+(\d+)\s*(min(?:ute)?s?|hours?|hrs?)", tl)
    if m:
        return {"duration": "minutes", "minutes": int(m.group(1)) * (60 if m.group(2).startswith("h") else 1)}
    if re.search(r"for an? hour", tl):
        return {"duration": "minutes", "minutes": 60}
    if re.search(r"for (?:a|the) (?:while|bit|minute|moment)|for now|right now", tl):
        return {"duration": "minutes", "minutes": 15}
    if re.search(r"(?:\b(?:this|that|it|here)|\bfrom this|\bon this)$", tl) and "learning" not in tl:
        return {"duration": "this"}
    return {"duration": "until_resumed"}


def _parse_session_control(tl: str) -> TeachIntent | None:
    if (re.match(rf"^(?:(?:please|you can|you should)\s+)?(?:stop|pause|quit|disable|cease|halt|suspend)\s+(?:the\s+)?(?:learning|remembering|"
                 rf"memori[sz]ing|recording what i (?:do|say)|taking notes)\s*{_STOP_QUAL}$", tl)
            or re.match(rf"^(?:turn|switch)\s+(?:off|of)\s+(?:the\s+)?learning{_STOP_QUAL}$", tl)
            or re.match(rf"^(?:turn|switch)\s+learning\s+off{_STOP_QUAL}$", tl)
            or re.match(rf"^learning\s+(?:off|paused?|disabled){_STOP_QUAL}$", tl)
            or re.match(rf"^(?:do\s*n[o']?t|do not|dont|never)\s+(?:learn|remember|memori[sz]e|record|keep|save)\s+(?:anything|this|that|"
                        rf"from this|any of this|what i (?:say|do)|it){_STOP_QUAL}$", tl)
            or re.match(rf"^(?:no more|stop all)\s+learning{_STOP_QUAL}$", tl)
            or re.match(r"^(?:go|be|stay)\s+(?:off the record|incognito|private)$", tl)
            or re.match(r"^(?:off the record|incognito(?: mode)?(?: on)?|this is off the record|(?:that|this) is private)$", tl)):
        return _mk("stop_learning", 0.93, slots=_duration(tl))
    if (re.match(r"^(?:you can |please )?(?:resume|restart|enable|continue|keep|start|begin|re-?enable)\s+(?:the\s+)?learning"
                 r"(?:\s+(?:again|now|from me|from this|please))*$", tl)
            or re.match(r"^(?:turn|switch)\s+(?:learning\s+on|on\s+(?:the\s+)?learning)(?:\s+again)?$", tl)
            or re.match(r"^learning\s+(?:on|back on|enabled)$", tl)
            or re.match(r"^you can\s+learn\s+again$", tl)
            or re.match(r"^(?:incognito|off the record)\s+(?:off|over|is over)$", tl)):
        return _mk("resume_learning", 0.93)
    return None


_SHOW_STEM = r"(?:what|which|show|list|tell|give|display|read|open|print|dump|summari[sz]e|recap)"
_SHOW_BODY = (r"(?:you(?:'ve| have| had)?\s+(?:learn(?:ed|t)?|picked up|remember(?:ed)?|memori[sz]ed)\b|"
              r"you\s+know\s+about\s+(?:me|my\b)|you\s+remember\s+about\s+(?:me|my\b)|i(?:'ve| have)?\s+taught\s+you|"
              r"taught\s+you|your\s+(?:learnings?|learned\s+\w+|memor(?:y|ies)|rules|skills|lessons|shortcuts)|"
              r"(?:learned|learnt)\s+(?:rules|skills|things|stuff|shortcuts|lessons|facts|habits)|"
              r"the\s+learning\s+(?:panel|list|log))")


def _parse_show_learned(tl: str) -> TeachIntent | None:
    if re.match(r"^(?:show|open|list)\s+(?:me\s+)?(?:the\s+)?(?:learned|learning)(?:\s+(?:panel|list|log|items|stuff|things))?$", tl):
        return _mk("show_learned", 0.9)
    if re.match(rf"^{_SHOW_STEM}\b.*\b{_SHOW_BODY}", tl) and len(tl.split()) <= 18:
        slots: dict[str, Any] = {}
        m = re.search(r"\babout\s+(?!me\b|my\b|myself\b)(?P<a>[\w'. -]{2,40}?)(?:\s+(?:so far|today|lately|recently))?$", tl)
        if m:
            slots["about"] = normalize(m.group("a"))
        for w in ("today", "yesterday", "this week", "lately", "recently", "so far"):
            if w in tl:
                slots["since"] = w
                break
        if re.search(r"\b(?:about|from)\s+me\b|\bmy\b", tl):
            slots.setdefault("about", "me")
        return _mk("show_learned", 0.92, slots=slots)
    return None


_UNDO_OBJ = (r"(?:that|this|it|the last (?:thing|lesson|rule|skill|one|change|teaching)|what (?:you|i) (?:just )?(?:learned|learnt|taught|said)|"
             r"what you (?:just )?(?:learned|learnt)|(?:that|the|this|your) (?:last |latest |new )?(?:lesson|rule|skill|shortcut|teaching|alias|"
             r"memory|habit|change|learning))")


def _parse_undo(tl: str) -> TeachIntent | None:
    m = re.match(rf"^(?:please\s+)?(?:undo|revert|rollback|roll back|take back)\s+(?P<o>{_UNDO_OBJ})$", tl)
    if not m:
        return None
    explicit = bool(re.search(r"lesson|rule|skill|shortcut|teaching|alias|memory|habit|change|learn|taught|last", m.group("o")))
    return _mk("undo", 0.95 if explicit else 0.55, slots={"target": "last_learned" if explicit else "last"})


_FORGET_NOUN = r"(?:rule|skill|shortcut|alias|preference|habit|memory|lesson|fact|thing|stuff|trigger|command|routine|note)"
_DEL_NOUN = r"(?:rule|skill|shortcut|alias|preference|habit|lesson|routine)"
_NOUN_ONLY = re.compile(rf"^{_DEL_NOUN}$")


def _parse_forget(tl: str) -> TeachIntent | None:
    verb = "forget"
    m = re.match(r"^(?:please\s+)?(?:forget|unlearn|un-learn)\s+(?P<t>.+)$", tl)
    if not m:
        verb = "delete"
        m = re.match(rf"^(?:please\s+)?(?:delete|remove|erase|drop)\s+(?:the\s+|that\s+|this\s+|my\s+)?(?P<t>(?:.+?\s+)?{_DEL_NOUN}s?"
                     rf"(?:\s+(?:for|about|called|named)\s+.+)?|(?:everything|all)\s+(?:you(?:'ve| have)?\s+)?(?:learned|learnt|taught).*)$", tl)
        if not m:
            return None
    tgt = m.group("t").strip()
    if tgt in ("it", "about it", "that thing", "it all", "me", "about me", "that part", "this part", "this conversation"):
        return None                                      # "forget it" is a dismissal, not an instruction
    slots: dict[str, Any] = {"last": False, "all": False, "target": "", "verb": verb}
    if re.match(r"^(?:everything|all|all of (?:it|that|this)|all that|all you(?:'ve| have)? (?:learned|learnt|taught)|"
                r"everything (?:you(?:'ve| have)?|i(?:'ve| have)?) (?:learned|learnt|taught(?: you)?|told you)(?: so far)?|"
                r"all (?:you(?:'ve| have)? )?(?:learned|learnt|taught)(?: so far)?)$", tgt):
        slots["all"] = True
        return _mk("forget", 0.9, slots=slots)
    if (re.match(r"^(?:that|this|that one|this one|the last (?:thing|one|lesson|rule|skill)|what (?:i|you) (?:just )?(?:said|taught|learned|"
                 r"learnt|told you)|what you just (?:learned|learnt)|that (?:last )?(?:rule|skill|shortcut|lesson|alias|thing|part)|"
                 r"(?:that|the last) (?:one|thing) i (?:said|taught|told you))$", tgt) or _NOUN_ONLY.match(tgt)):
        slots["last"] = True
        return _mk("forget", 0.9 if re.search(r"rule|skill|lesson|shortcut|learned|taught|alias|last", tgt) else 0.75, slots=slots)
    tgt = re.sub(r"^(?:everything|all|what|whatever)\s+(?:i(?:'ve| have)?\s+|you(?:'ve| have)?\s+)?(?:said|told you|taught you|taught|learned|"
                 r"learnt|know|remember(?:ed)?)\s*(?:you\s+)?(?:about|regarding|for)\s+", "", tgt)
    tgt = re.sub(r"^(?:everything\s+)?(?:about|regarding)\s+", "", tgt)
    tgt = re.sub(r"^(?:the|my|our|that|this)\s+", "", tgt)
    tgt = re.sub(rf"\s+{_FORGET_NOUN}s?$", "", tgt)
    tgt = re.sub(rf"^{_FORGET_NOUN}s?\s+(?:for|about|called|named)\s+", "", tgt)
    tgt = _strip_q(tgt)
    if not tgt or len(tgt.split()) > 12:
        return None
    return _mk("forget", 0.85, trigger=_trigger_norm(tgt), slots={**slots, "target": _trigger_norm(tgt)})


# ================================================================ demos and skill requests
_DEMO_TAIL = r"(?:\s+(?:closely|carefully|now|first|once|please|and learn(?: from it)?|and remember(?: it| this)?|work|here))*"


def _parse_demo_stop(tl: str, in_demo: bool) -> TeachIntent | None:
    if (re.match(r"^(?:please\s+)?(?:stop|end|finish|close|save|done with)\s+(?:the\s+|this\s+)?(?:recording|demo|demonstration|lesson|teaching|"
                 r"training|learning mode)$", tl)
            or re.match(r"^(?:i'?m|i am|i have|i've|we are|we're)\s+(?:done|finished)\s+(?:showing(?: you)?|with the demo|recording|teaching|"
                        r"demonstrating)(?:\s+(?:this|that|it|you))?$", tl)
            or re.match(r"^that(?:'s| is)\s+(?:how|the way)(?:\s+(?:you|it|i)(?:\s+(?:do|does|is done|works|go|did))?)?(?:\s+it|\s+this)?$", tl)
            or re.match(r"^that(?:'s| is)\s+the\s+whole\s+(?:thing|process|demo)$", tl)
            or (in_demo and re.match(r"^(?:learn|save|remember)\s+(?:that|this|it)(?:\s+now)?$", tl))):
        return _mk("demo_stop", 0.9)
    if in_demo and re.match(r"^(?:that(?:'s| is)\s+(?:it|all)|(?:all |i'?m )?(?:done|finished)|stop|end|the end|save(?: it)?|ho gaya|"
                            r"ho gya|bas|bas ho gaya|bas itna|itna hi|ok(?:ay)? that(?:'s| is) it)$", tl):
        return _mk("demo_stop", 0.88)
    return None


def _parse_demo_and_skill(t: str, tl: str) -> TeachIntent | None:
    m = re.match(r"^(?:so\s+)?(?:this|here)(?:\s+is|'s)\s+how\s+(?:(?:you|i|we|one|to)\s+)?(?:(?:can|should|would|do|does|usually|normally|"
                 r"always)\s+)*(?P<task>.+)$", t, re.I)
    if m:
        task = m.group("task").strip()
        dm = re.match(r"^(?P<z>.+?)\s+(?:is|are|gets?)\s+(?:done|made|handled|set up)(?:\s+(?P<rest>.+))?$", task, re.I)
        if dm:
            task = dm.group("z") + (" " + dm.group("rest") if dm.group("rest") else "")
        if re.match(r"^(?:it|this|that|this one|that one|the thing)$", task.strip(" ,."), re.I):
            return _mk("demo_start", 0.85)
        task, scope = _task_and_app(task)
        return _mk("skill_request", 0.93 if scope != "global" else 0.88, trigger=_trigger_norm(task), scope=scope,
                   slots=_slots_for_names(task))
    m = re.match(r"^(?:let me|lemme|allow me to|i(?:'ll| will| am going to|'m going to| want to| wanna| can| shall)|i'd like to|"
                 r"let us|let's)\s+(?:show|teach|train|demonstrate(?: to)?)\s+(?:you|nimbus)\s*(?P<rest>.*)$", t, re.I)
    if m:
        rest = m.group("rest").strip()
        hm = re.match(r"^(?:how\s+to|how\s+i|how\s+you\s+(?:can|should|do)|to)\s+(?P<z>.+)$", rest, re.I)
        if hm:
            z = re.sub(r"^do\s+", "", hm.group("z"), flags=re.I)
            if re.match(r"^(?:it|this|that)$", z.strip(), re.I):
                return _mk("demo_start", 0.85)
            z, scope = _task_and_app(z)
            return _mk("skill_request", 0.9, trigger=_trigger_norm(z), scope=scope, slots=_slots_for_names(z))
        if re.match(r"^(?:something|this|it|that|a thing|a (?:new )?(?:trick|shortcut|thing)|how|how it'?s done|how i do (?:it|this|that))?$", rest, re.I):
            return _mk("demo_start", 0.85)
    m = re.match(r"^(?:(?:teach|train)\s+yourself|learn|can you learn|try to learn|you should learn|go learn)\s+(?:how\s+)?to\s+(?P<z>.+)$", t, re.I)
    if m:
        z, scope = _task_and_app(m.group("z"))
        return _mk("skill_request", 0.78, trigger=_trigger_norm(z), scope=scope, slots=_slots_for_names(z))
    m = re.match(r"^(?:please\s+)?(?:watch|observe)\s+(?:me|what i(?:'m| am)?\s+(?:do|doing)|how i(?:'m| am)?\s+(?:do|doing)?(?:\s+(?:it|this|that))?)"
                 r"(?P<rest>.*)$", t, re.I)
    if m:
        rest = m.group("rest").strip()
        dm = re.match(r"^(?:do(?:ing)?|while i|when i)\s+(?P<z>.+)$", rest, re.I)
        if not dm and re.match(rf"^{_VERBS}\b", rest, re.I):
            dm = re.match(r"^(?P<z>.+)$", rest)
        if dm and not re.match(r"^(?:it|this|that)$", dm.group("z").strip(), re.I):
            z, scope = _task_and_app(dm.group("z"))
            return _mk("demo_start", 0.88, trigger=_trigger_norm(z), scope=scope)
        if re.match(rf"^(?:do(?:ing)? (?:it|this|that))?{_DEMO_TAIL}$", rest, re.I):
            return _mk("demo_start", 0.9)
        return None                                      # "watch me on youtube" is not a teaching phrase
    if (re.match(r"^(?:learn|study)\s+(?:this|from this|from me|what i (?:do|am doing)|how i do (?:it|this|that)|my (?:way|steps))$", tl)
            or re.match(r"^(?:start|begin|enter|enable|turn on|activate)\s+(?:the\s+)?(?:demo|teach(?:ing)?|training|learning)\s+mode$", tl)
            or re.match(r"^(?:start|begin)\s+(?:a\s+|the\s+)?(?:demo|demonstration|teaching session|training session|lesson)$", tl)
            or re.match(r"^(?:record|capture)\s+(?:what i do|how i do (?:it|this)|my steps|me teaching)$", tl)
            or re.match(r"^(?:teaching|learning|demo|training) mode(?: on)?$", tl)):
        return _mk("demo_start", 0.85)
    return None


# ================================================================ facts, preferences, shortcuts, aliases
_REMEMBER_HEAD = re.compile(
    r"^(?:please\s+)?(?:(?:i\s+want\s+you\s+to|you\s+(?:should|must|need\s+to|have\s+to))\s+)?"
    r"(?P<verb>remember|memori[sz]e|keep\s+in\s+mind|bear\s+in\s+mind|don'?t\s+forget|do\s+not\s+forget|note|make\s+a\s+note|"
    r"for\s+future\s+reference|fyi|just\s+so\s+you\s+know|note\s+to\s+self)"
    r"(?P<that>\s+that\b)?\s*[,:]?\s*(?P<c>.+)$", re.I)
_PREF_WORDS = re.compile(r"\b(?:i|i'm|im|i am|we|my)\b.*\b(?:prefer|like|love|hate|dislike|want|need|use|usually|always|never|favou?rite|"
                         r"can'?t stand|don'?t like|enjoy)\b", re.I)


def _parse_remember(t: str, depth: int) -> TeachIntent | None:
    m = _REMEMBER_HEAD.match(t)
    if not m:
        return None
    verb, that, c = m.group("verb").lower(), m.group("that"), m.group("c").strip()
    if verb == "note" and not that and not re.match(r"^note\s*:", t, re.I):
        return None
    if not that and re.match(r"^(?:to|about|me\b|you\b|when\b|what\b|where\b|who\b|why\b|how\b|which\b|if\b|the (?:time|day|date))", c, re.I):
        return None                                      # "remember to call mom" is a reminder; "remember when" a question
    if re.match(r"^(?:it|this|that|them|him|her)$", c, re.I) or len(c.split()) < 2:
        return None
    if depth < 2:
        inner = _parse(c, False, depth + 1)
        if inner and inner.kind in ("rule", "alias") and inner.confidence >= 0.6:
            inner.confidence = round(min(inner.confidence, 0.9), 2)
            return inner
    if _PREF_WORDS.search(c) and not re.match(r"^(?:my|our)\s+[\w' -]{1,40}?\s+(?:is|are|was)\b", c, re.I):
        pol = "never" if re.search(r"\b(?:never|hate|dislike|don'?t like|can'?t stand|not)\b", c, re.I) else "always"
        return _mk("preference", 0.8, action_text=c, polarity=pol)
    return _mk("fact", 0.9 if that else 0.8, action_text=c, slots=_fact_slots(c))


_FROM_NOW = re.compile(r"^(?:from\s+now\s+on|going\s+forward|from\s+here\s+on(?:\s+out)?|from\s+today(?:\s+on(?:wards?)?)?|"
                       r"in\s+(?:the\s+)?future|henceforth|starting\s+now|from\s+this\s+point(?:\s+on)?|hereafter|from\s+now)\b\s*[,:]?\s*(?P<c>.+)$", re.I)
_NEVER_EXCL = re.compile(r"^(?:mind|again|ever\s+mind|forget|ending|before|more|been|have|having|had|was|were|is|are|will|would|gonna|"
                         r"did|does|do you|say die|too\s+(?:late|much)|enough)\b", re.I)
_ALWAYS_EXCL = re.compile(r"^(?:been|have|having|had|was|were|is|are|will|would|does|did|and\s+forever|on\s+top|there|in\s+my|"
                          r"the\s+same|a\s+(?:pleasure|good)|sunny)\b", re.I)


def _pref_from(c: str, default_pol: str, conf: float) -> TeachIntent | None:
    c, pol = c.strip(), default_pol
    m = re.match(r"^(?:you\s+(?:should|must|need to|have to|will|shall|are to|can)\s+|i\s+want\s+you\s+to\s+|please\s+|make sure\s+(?:you\s+|to\s+)?)", c, re.I)
    if m:
        c = c[m.end():]
    m = re.match(r"^(?:do\s*n[o']?t|do not|dont|never|stop|no more|avoid|you\s+shouldn'?t|you\s+should\s+not|you\s+mustn'?t|"
                 r"you\s+must\s+not|you\s+won'?t|you\s+will\s+not|you\s+can'?t|you\s+cannot)\s+(?:ever\s+|again\s+)?", c, re.I)
    if m:
        pol, c = "never", re.sub(r"^you\s+", "", c[m.end():], flags=re.I)
    else:
        m = re.match(r"^(?P<p>always)\s+", c, re.I)
        if m:
            pol, c = "always", c[m.end():]
    c = c.strip(" ,.;:")
    if len(c.split()) < 2 and not _SLOT.search(c):
        return None
    body, scope = _scope_from_tail(c)
    return _mk("preference", conf, action_text=body, polarity=pol, scope=scope, slots=_slots_for_names(body))


def _parse_preference(t: str, depth: int) -> TeachIntent | None:
    m = _FROM_NOW.match(t)
    if m:
        c = m.group("c").strip()
        if depth < 2:
            inner = _parse(c, False, depth + 1)
            if inner and inner.kind in ("rule", "alias", "skill_request"):
                return inner
        return _pref_from(c, "always", 0.85)
    m = re.match(r"^(?:please\s+)?(?:you\s+(?:should|must|need to|have to|will|shall)\s+|i\s+want\s+you\s+to\s+|make sure\s+(?:you\s+|to\s+)?|"
                 r"i'?d\s+like\s+you\s+to\s+|i\s+would\s+like\s+you\s+to\s+)?(?P<p>always|never)\s+(?P<c>.+)$", t, re.I)
    if m:
        c, p = m.group("c"), m.group("p").lower()
        if (p == "never" and _NEVER_EXCL.match(c)) or (p == "always" and _ALWAYS_EXCL.match(c)):
            return None
        return _pref_from(("never " if p == "never" else "always ") + c, "always", 0.85)
    m = re.match(r"^(?:please\s+)?(?:(?:do\s*n[o']?t|do not|dont)\s+ever|you\s+(?:should|must)\s*n[o']?t\s+ever|never\s+ever)\s+(?P<c>.+)$", t, re.I)
    if m:
        return _pref_from("never " + m.group("c"), "never", 0.85)
    m = re.match(r"^i\s+(?:really\s+|much\s+)?(?:prefer|would\s+prefer|like\s+it\s+when\s+you|like\s+you\s+to|would\s+like\s+you\s+to\s+always|"
                 r"want\s+you\s+to\s+always|want\s+you\s+to\s+never)\s+(?P<c>.+)$", t, re.I)
    if m:
        pol = "never" if re.search(r"want\s+you\s+to\s+never", t, re.I) else "always"
        return _pref_from(m.group("c"), pol, 0.7)
    return None


def _parse_to_task(t: str) -> TeachIntent | None:
    m = re.match(r"^to\s+(?P<task>.+?)(?:\s*[,;:]\s*|\s+you\s+|\s+(?=(?:press|hit)\s))(?:you\s+)?(?:just\s+|simply\s+|first\s+|can\s+)?(?P<act>(?:press|hit|click|use|run|type|go to|open|"
                 r"select|say|tap|choose|drag|double[- ]click|right[- ]click)\b.+)$", t, re.I)
    if m:
        task, scope = _task_and_app(m.group("task"))
        act = _clean_action(m.group("act"))
        return _mk("rule", 0.75, trigger=_trigger_norm(task), action_text=act, scope=scope, steps=_steps(act))
    m = re.match(r"^(?:the\s+)?(?:keyboard\s+)?shortcut\s+(?:for|to)\s+(?P<task>.+?)\s+(?:is|=)\s+(?P<keys>.+)$", t, re.I)
    if m:
        task, scope = _task_and_app(m.group("task"))
        keys = _strip_q(m.group("keys"))
        return _mk("rule", 0.8, trigger=_trigger_norm(task), action_text=f"press {keys}", scope=scope, steps=[f"press {keys}"])
    return None


def _parse_alias(t: str) -> TeachIntent | None:
    m = (re.match(r"^by\s+(?P<x>.+?)\s*,?\s+i\s+(?:actually\s+)?(?:mean|meant)\s+(?P<y>.+)$", t, re.I)
         or re.match(r"^(?:consider|treat|count|interpret)\s+(?P<x>.+?)\s+as\s+(?P<y>.+)$", t, re.I))
    if m and _alias_x_ok(m.group("x")):
        return _mk("alias", 0.9, trigger=_trigger_norm(m.group("x")), action_text=_strip_q(m.group("y")),
                   slots=_slots_for_names(m.group("x"), m.group("y")))
    m = re.match(r"^(?P<x>\"[^\"]+\"|'[^']+'|[^,]+?)\s+(?:(?:always|just)\s+)?(?:means|stands\s+for|is\s+short\s+for|is\s+shorthand\s+for|"
                 r"is\s+another\s+(?:word|way|name)\s+(?:of|for)|is\s+the\s+same\s+as|=)\s+(?P<y>.+)$", t, re.I)
    if m and _alias_x_ok(m.group("x")) and len(m.group("y").strip()) >= 2:
        quoted = m.group("x")[:1] in "\"'"
        return _mk("alias", 0.9 if quoted else 0.72, trigger=_trigger_norm(m.group("x")), action_text=_strip_q(m.group("y")),
                   slots=_slots_for_names(m.group("x"), m.group("y")))
    return None


# ================================================================ top-level grammar
_TEACH_LIKE = re.compile(
    r"^(?:(?:from now on|going forward|henceforth)\b|(?:when(?:ever)?|if|every\s*time|each\s*time)\s+i\s+(?:say|tell you|ask you|type)\b|"
    r"this is how\b|here'?s how\b|here is how\b|(?:let me|i'?ll|i will|i'm going to|i am going to)\s+(?:show|teach)\s+you\b|"
    r"teach yourself\b|jab\s+(?:main|mai|mein|bhi)\b|yaad\s+rakh\w*\b|dhyan\s+rakh\w*\b|ab\s+se\b|aaj\s+se\b|hamesha\b|"
    r"remember\s+that\b|keep in mind\b)", re.I)


def _parse(t: str, in_demo: bool, depth: int = 0) -> TeachIntent | None:
    tl = t.lower()
    r = _parse_demo_stop(tl, in_demo) or _parse_session_control(tl) or _parse_hi(t) or _parse_undo(tl) or _parse_forget(tl)
    if r:
        return r
    ms = _LEAD_SCOPE.match(t)                           # "in chrome, when I say ..."
    if ms and depth < 3 and _app_ok(ms.group("app"), trusted_sep=bool(ms.group("sep").strip())):
        inner = _parse(ms.group("rest").strip(), in_demo, depth + 1)
        if inner and inner.kind in ("rule", "alias", "preference", "fact", "skill_request", "demo_start") and inner.scope == "global":
            inner.scope = _scope_of(ms.group("app"))
            return inner
    mh = _RULE_HEAD.match(t)
    if mh:
        return _rule_from_rest(mh.group("rest"))
    return (_parse_preference(t, depth) or _parse_demo_and_skill(t, tl) or _parse_remember(t, depth)
            or _parse_to_task(t) or _parse_alias(t))


_RESERVED = frozenset({"yes", "no", "yep", "yeah", "nope", "ok", "okay", "sure", "stop", "cancel", "confirm", "confirmed", "deny", "abort",
                       "never mind", "nevermind", "halt", "quit", "nimbus", "hey nimbus", "undo", "do it", "go ahead", "approve", "allow",
                       "haan", "nahi", "nahin", "ruko", "ruk jao", "band karo"})


_RESERVED_FILL = frozenset({"please", "pls", "plz", "now", "just", "nimbus", "hey", "thanks", "thank", "you", "right", "the", "that", "it"})


_ANSWER_VERB = re.compile(r"^(?:say|reply|respond|answer|type|press|click|tap|choose|select|hit|tell it|tell you|with)\s+(?:with\s+)?", re.I)


def _is_reserved(phrase: str) -> bool:
    """True for a phrase that is, or is only a politely padded form of, the answering/stopping vocabulary."""
    p = normalize(phrase or "")
    if not p:
        return False
    if p in _RESERVED:
        return True
    core = " ".join(w for w in p.split() if w not in _RESERVED_FILL)
    return bool(core) and (core in _RESERVED or all(w in _RESERVED for w in core.split()))


def _validate(it: TeachIntent) -> TeachIntent:
    """Safety checks on the finished intent: bad slots, runaway triggers, the reserved vocabulary."""
    if it.kind not in ("rule", "alias", "skill_request"):
        return it
    issues = list(it.issues)
    if len(it.trigger) > _MAX_TRIGGER or len(it.action_text) > _MAX_ACTION:
        issues.append("too_long")
    if it.kind in ("rule", "alias"):
        literal = [w for w in _words(_SLOT.sub(" ", it.trigger)) if len(w) > 1 or w.isdigit()]
        if not literal:
            issues.append("trigger_matches_everything" if _SLOT.search(it.trigger) or not it.trigger else "trigger_too_short")
        elif _is_reserved(it.trigger):
            issues.append("reserved_trigger")
        # a taught shorthand must never turn into an answer to a confirmation ("sure thing" -> "yes", "go" -> "confirm")
        targets = [it.action_text] + (list(it.steps) if it.kind == "rule" else [])
        targets = [_ANSWER_VERB.sub("", x or "") for x in targets]
        if any(_is_reserved(x) for x in targets if x):
            issues.append("reserved_target")
        issues += [f"slot_unbound:{n}" for n in _slot_names(it.action_text) if n not in _slot_names(it.trigger)]
        if it.kind == "alias" and normalize(it.action_text) == it.trigger:
            issues.append("alias_to_itself")
    if issues:
        return dataclasses.replace(it, kind="unparsed", confidence=0.4, issues=issues, steps=[])
    return it


def _finish(it: TeachIntent, raw: str) -> TeachIntent:
    if looks_secret(raw) and it.kind in TEACHING_KINDS + ("unparsed",):
        return TeachIntent(kind=it.kind, scope=it.scope, confidence=it.confidence, polarity=it.polarity, issues=["secret"],
                           sensitive=True, lang=it.lang, raw="")
    if it.kind in ("rule", "alias", "preference", "skill_request"):
        for n in _slot_names(it.trigger) + _slot_names(it.action_text):
            it.slots.setdefault(n, "text")
    it = _validate(it)
    it.raw = redact(raw)
    if it.kind != "rule":
        it.steps = []
    return it


def is_teach_like(text: str) -> bool:
    """Cheap pre-check: does the utterance open like a teaching phrase (whether or not it parses)?"""
    t, q = _clean(text)
    return bool(not q and (_TEACH_LIKE.match(t) or _RULE_HEAD.match(t)))


def parse(text: str, *, in_demo: bool = False) -> TeachIntent | None:
    """Parse one utterance. None = not teaching. kind="unparsed" = looks like teaching but could not be understood.
    in_demo=True (a demonstration is being recorded) also accepts bare "done" / "that's it" as demo_stop."""
    if not isinstance(text, str) or not text.strip() or len(text) > 2000:
        return None
    t, q = _clean(text)
    if not t:
        return None
    if q:                                                # a question is never a rule; only "what have you learned?" is answered
        r = _parse_show_learned(t.lower()) or _parse_hi(t)
        return _finish(r, text) if r and r.kind == "show_learned" else None
    it = _parse(t, in_demo) or _parse_show_learned(t.lower())
    if it is None and is_teach_like(t) and len(_words(t)) >= 3:
        it = _mk("unparsed", 0.3, issues=["teach_like_unparsed"])
    return _finish(it, text) if it is not None else None


# ================================================================ routines adapter (guarded, optional)
def _routines_module():
    mod = sys.modules.get("routines")
    if mod is not None:
        return mod
    try:
        if importlib.util.find_spec("routines") is None:
            return None
        return importlib.import_module("routines")
    except Exception:  # noqa: BLE001
        return None


def routines_adapter(intent: TeachIntent) -> Any:
    """Hand a clean multi-step rule to the routines API when one exists. Returns the API's result (True when it
    returned nothing), or None when there is no routines module, the intent is not a confident multi-step rule, or
    the call fails; then rules.py gets the intent. Only plain text steps are passed, never recorded actions."""
    if (intent is None or intent.kind != "rule" or len(intent.steps) < 2 or intent.issues or intent.sensitive
            or intent.confidence < CONF_ACT):
        return None
    mod = _routines_module()
    if mod is None:
        return None
    for name in ("add_routine", "create_routine", "register_routine", "teach_routine"):
        fn = getattr(mod, name, None)
        if not callable(fn):
            continue
        for call in (lambda: fn(trigger=intent.trigger, steps=list(intent.steps), scope=intent.scope),
                     lambda: fn(intent.trigger, list(intent.steps))):
            try:
                res = call()
                return True if res is None else res
            except TypeError:
                continue
            except Exception:  # noqa: BLE001
                return None
    return None


# ================================================================ the intercept hook
_USER_ORIGINS = (Origin.user_voice, Origin.user_typed, Origin.user_ui)


def _demo_active(L) -> bool:
    svc = L.service("demo_recorder") if L is not None else None
    for n in ("is_recording", "recording", "active", "is_active"):
        v = getattr(svc, n, None)
        try:
            if callable(v):
                return bool(v())
            if isinstance(v, bool):
                return v
        except Exception:  # noqa: BLE001
            continue
    return False


def _ask_text(it: TeachIntent) -> str:
    if any(i.startswith("slot_unbound") for i in it.issues):
        return "That action uses a slot your trigger does not have. Put the same {slot} in both."
    if "trigger_matches_everything" in it.issues or "trigger_too_short" in it.issues:
        return "That trigger would match too much. Give me a specific phrase to listen for."
    if "reserved_trigger" in it.issues:
        return "I keep that word for answering and stopping, so I will not use it as a trigger."
    if "reserved_target" in it.issues:
        return "I will not turn a phrase into a yes, no or stop. Those answers always have to come from you."
    if it.trigger and "no_action" in it.issues:
        return f'What should I do when you say "{it.trigger}"? Say it like: when I say {it.trigger}, open something.'
    return "I think you are teaching me something, but I did not follow. Try: when I say X, do Y."


def _reply_for(it: TeachIntent, v: Any) -> Handled:
    op = getattr(v, "op", None)
    if op in (Op.ADD, Op.UPDATE, Op.SUPERSEDE):
        say = f'Got it. When you say "{it.trigger}", I will {it.action_text}.'
        return Handled(say=say[:300], item_id=getattr(v, "item_id", None))
    if op == Op.NOOP:
        return Handled(say="I already know that.")
    if op == Op.QUARANTINE:
        return Handled(say="I set that aside for you to review before I use it.")
    return Handled(say=f"I did not learn that ({getattr(v, 'reason', '') or 'rejected'}).")


def handle(ctx, L=None) -> Handled | None:
    """intercept hook. Never teaches from model / system / tainted turns, never stores."""
    try:
        if ctx is None or ctx.origin not in _USER_ORIGINS or ctx.tainted or not ctx.text:
            return None
        it = parse(ctx.text, in_demo=_demo_active(L))
        if it is None:
            return None
        if it.sensitive:
            return Handled(say="That looks like a secret, so I will not learn it.")
        if it.kind == "unparsed":
            asks = it.confidence >= CONF_ASK or (it.confidence >= 0.4 and "teach_like_unparsed" not in it.issues)
            return Handled(say=_ask_text(it)) if asks else None
        if it.confidence < CONF_ACT:
            return None
        teaching = it.kind in TEACHING_KINDS
        if L is not None and (L.mode == "off"):
            return None
        if teaching and (ctx.incognito or (L is not None and L.incognito())):
            return Handled(say="Incognito is on, so I will not learn that.")
        if teaching and L is not None:
            pol = L.service("policy") if L.has_service("policy") else None
            if pol is not None and pol.allow(None, ctx, "write") is False and L.mode != "observe":
                return Handled(say="Learning is switched off here, so I will not learn that.")
        box: dict[str, Any] = {"handled": None}
        if L is not None:
            payload: dict[str, Any] = {"ctx": ctx, "intent": it, "result": box, "kind": it.kind}
            if it.kind in ("rule", "alias"):
                # the shape rules.on_teach consumes: an alias is a one-phrase rule
                payload.update(kind="rule", trigger=it.trigger,
                               action=(list(it.steps) if it.kind == "rule" and len(it.steps) > 1 else it.action_text),
                               params={"scope": it.scope, "evidence": ctx.text},
                               reply=lambda v, _it=it: box.__setitem__("handled", _reply_for(_it, v)))
            L.emit("on_teach", **payload)
        if isinstance(box.get("handled"), Handled):
            return box["handled"]
        if it.kind == "rule" and len(it.steps) > 1:
            res = routines_adapter(it)
            if res is not None:
                return Handled(say=f'Learned a routine for "{it.trigger}".', item_id=res if isinstance(res, str) else None)
        return None
    except Exception:  # noqa: BLE001  a parser bug must never break a turn
        return None


class _Svc:
    """The registered service: handle() for intercept, parse() for other modules."""
    parse = staticmethod(parse)
    is_teach_like = staticmethod(is_teach_like)
    redact = staticmethod(redact)
    routines_adapter = staticmethod(routines_adapter)

    def __init__(self, L) -> None:
        self.L = L

    def handle(self, ctx) -> Handled | None:
        return handle(ctx, self.L)


def register(L) -> None:
    L.register_service("teach_parser", _Svc(L))
