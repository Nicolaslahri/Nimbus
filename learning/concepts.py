"""concepts: PUMICE-style clarification of undefined terms and named slots ("my work folder", "the usual playlist").

Flow (no model anywhere in this module):
  find_undefined()  spot phrases in a request that name a personal thing nobody has defined yet
  ask_card()        one question card for one term (one question per turn)
  resolve()         turn the user's own answer into a Draft(kind=concept); only untainted user turns may define
  expand()          substitute known concepts into text, respecting app scope
Everything is stored through L.propose, so policy, secrets scan and injection checks still apply.

Service name: 'concepts'. handle(ctx) follows the teach_parser convention; core's intercept does not try it yet
(see core_requests in the module report), so until then the daemon can call L.service('concepts').handle(ctx).
"""
from __future__ import annotations

import functools
import re
import threading
from typing import Any

from .core import Draft, Handled, Kind, Op, Origin, Status, normalize, trust_for, Trust

PENDING_TTL = 300.0           # seconds the user has to answer a question
DECLINE_TTL = 86400.0         # a skipped term is not asked again for a day
KV_PENDING = "concepts.pending"
KV_DECLINED = "concepts.declined"
MAX_DEF = 300

# nouns that, after "my"/"our", name something only this user can define
SLOT_NOUNS = {
    "folder", "folders", "directory", "directories", "dir", "playlist", "playlists", "project", "projects",
    "repo", "repos", "repository", "workspace", "workspaces", "setup", "template", "templates", "mix", "channel",
    "server", "bookmarks", "library", "drive", "board", "team", "group", "routine",
    "account", "accounts", "stack", "preset", "presets", "vault", "stash",
}
# "my calendar", "my schedule" are NOT slot nouns: they are things Nimbus answers itself (calendar source or a plain
# "no calendar connected"), never something to ask the user to define.
# "my downloads folder" and friends are known to the OS, never ask about them
WELL_KNOWN = {"downloads", "documents", "desktop", "pictures", "music", "videos", "home", "trash", "temp", "recycle"}
HABIT_WORDS = {"usual", "regular", "favorite", "favourite", "daily"}
STOP = {"and", "or", "to", "in", "on", "at", "for", "with", "from", "then", "into", "of", "so", "but", "as", "by",
        "now", "please", "again", "today", "tonight", "later", "there", "here", "thanks", "thank", "is", "are", "that",
        "which", "when", "while", "if", "it", "me", "up", "down", "off", "out", "over"}
NO_ANSWER = re.compile(r"^(?:skip|never ?mind|cancel|forget it|nothing|no idea|i don'?t know|idk|dunno|no|nope|stop|"
                       r"not now|later|ignore (?:it|that)|don'?t worry about it)$")
NEVER_ASK = re.compile(r"\b(?:never|don'?t|do not|stop) ask(?:ing)?\b")
COMMAND_START = {"open", "play", "close", "search", "go", "send", "type", "click", "set", "turn", "show", "find",
                 "run", "start", "stop", "what", "how", "who", "why", "when", "where", "launch", "pause", "mute",
                 "take", "read", "write", "make", "create", "delete", "remove", "move", "copy", "paste", "save"}
# an answer that opens like a question or an unrelated request is the NEXT command, never a definition
QUESTION_START = {"what", "whats", "who", "whos", "whose", "whom", "when", "whens", "where", "wheres", "which", "why",
                  "how", "hows", "am", "is", "are", "was", "were", "do", "does", "did", "can", "could", "will", "would",
                  "should", "tell", "check", "list", "give", "remind", "summarize", "summarise", "any"}
_LEAD = re.compile(r"^(?:(?:it|that|this)\s+(?:is|'s)|it'?s|that'?s|its|means?|i mean|i meant|refers to|=|:)\s+", re.I)
_ONLY_SCOPE = re.compile(r"[\s,]*(?:but\s+)?(?:only|just)\s+(?:in|inside|for|when\s+(?:i'?m\s+)?(?:in|using)|when\s+using)\s+"
                         r"([\w][\w .-]{0,29})$", re.I)
_DEF_STMT = re.compile(r"^(remember\s+(?:that\s+)?)?(.{3,60}?)\s+(is|means|refers to|=)\s+(.+)$", re.I)
_BY_MEAN = re.compile(r"^by\s+(.{3,60}?)\s+i\s+mean\s+(.+)$", re.I)

_W = r"[a-z][\w'-]*"
_RE_MY = re.compile(rf"\b(my|our)((?:\s+{_W}){{1,3}})")
_RE_HABIT = re.compile(rf"\b(?:(my|our)|(the))\s+(usual|regular|favou?rite|daily)\b((?:\s+{_W}){{0,2}})")


def _clean_words(words: list[str]) -> list[str]:
    out = []
    for w in words:
        if w in STOP:
            break
        out.append(w)
    return out


def _spans(text: str) -> list[tuple[int, str]]:
    """(position, normalized term) for every candidate phrase."""
    t = re.sub(r"[^\w\s'-]", " ", (text or "").lower())
    t = re.sub(r"\s+", " ", t)
    found: list[tuple[int, str]] = []
    for m in _RE_HABIT.finditer(t):
        det = m.group(1) or m.group(2)
        rest = _clean_words(m.group(4).split())
        found.append((m.start(), " ".join([det, m.group(3)] + rest)))
    for m in _RE_MY.finditer(t):
        words = _clean_words(m.group(2).split())
        if not words:
            continue
        if words[0] in HABIT_WORDS:
            continue                                   # handled by the habit pattern
        head = None                                    # cut at the first slot noun: "my work folder and ..."
        for i, w in enumerate(words):
            if w in SLOT_NOUNS:
                head = i
                break
        if head is None:
            continue
        words = words[:head + 1]
        if any(w in WELL_KNOWN for w in words[:-1]):
            continue
        found.append((m.start(), " ".join([m.group(1)] + words)))
    found.sort(key=lambda p: p[0])
    seen, out = set(), []
    for pos, term in found:
        if term not in seen:
            seen.add(term)
            out.append((pos, term))
    return out


def _name_of(c: Any) -> str:
    if isinstance(c, str):
        return normalize(c)
    if isinstance(c, dict):
        return normalize(c.get("name") or (c.get("body") or {}).get("name") or c.get("trigger_norm") or c.get("trigger") or "")
    body = getattr(c, "body", None) or {}
    return normalize(body.get("name") or getattr(c, "trigger_norm", "") or "")


def _rule_text(r: Any) -> list[str]:
    if isinstance(r, str):
        return [normalize(r)]
    if isinstance(r, dict):
        t = r.get("trigger_norm") or r.get("trigger") or r.get("text") or ""
    else:
        t = getattr(r, "trigger_norm", "") or ""
    ts = t if isinstance(t, list) else str(t).split("\n")
    return [normalize(x) for x in ts if x and x.strip()]


@functools.lru_cache(maxsize=8192)
def _template_re(tpl: str) -> re.Pattern | None:
    if "{" not in tpl:
        return None
    parts = re.split(r"\{[^}]*\}", tpl)
    try:
        return re.compile("^" + r"\s*.+?\s*".join(re.escape(p.strip()) for p in parts) + "$")
    except re.error:
        return None


class _Rules(list):
    """Normalised rule phrases, with the lookups find_undefined needs built once (not once per turn)."""

    def __init__(self, rules: list) -> None:
        super().__init__(rules)
        self.exact = frozenset(rules)
        self.templates = [rx for rx in (_template_re(r) for r in rules) if rx]
        self.blob = "\n".join(rules)


def find_undefined(action_text: str, known_concepts: list | None = None, known_quick_rules: list | None = None) -> list[str]:
    """Terms in the request that name a personal thing and are defined neither as a concept nor in a quick rule."""
    known = {n for n in (_name_of(c) for c in (known_concepts or [])) if n}
    if isinstance(known_quick_rules, _Rules):
        pre = known_quick_rules
    else:
        rules: list[str] = []
        for r in known_quick_rules or []:
            rules += _rule_text(r)
        pre = _Rules(rules)
    full = normalize(action_text)
    if full in pre.exact or any(rx.match(full) for rx in pre.templates):
        return []                                      # an instant rule already handles this exact request
    out = []
    for _, term in _spans(action_text):
        if term in known:
            continue
        if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", pre.blob):
            continue
        out.append(term)
    return out


def _head(term: str) -> str:
    w = term.split()
    return w[-1] if w else ""


def _plain(s: str) -> str:
    """Text safe to show or speak: no backslashes or control characters, whatever the term held."""
    return re.sub(r"[\\\x00-\x1f\"]+", " ", s or "").strip()


def ask_card(term: str) -> dict:
    """The card for ONE clarification question."""
    term = normalize(term)
    head = _head(term)
    hints = {"folder": "a path like ~/work, or just its name", "directory": "a path like ~/work, or just its name",
             "dir": "a path like ~/work, or just its name", "playlist": "the playlist's name", "project": "the project's name or folder",
             "repo": "the repo's name or path", "account": "which account (name or address)"}
    return {"type": "concept_ask", "id": "concept:" + re.sub(r"\W+", "-", term).strip("-"), "kind": "concept",
            "term": term, "title": "What do you mean?", "text": f"What do you mean by \u201c{_plain(term)}\u201d?",
            "hint": f"Tell me {hints.get(head, 'what it is')}. I will remember it.",
            "buttons": [{"label": "Skip", "say": "skip"}, {"label": "Do not ask again", "say": "never ask about that"}],
            "single": True}


def _value_type(definition: str) -> str:
    d = definition.strip()
    if re.match(r"^(?:https?://|www\.)", d, re.I):
        return "url"
    if re.match(r"^(?:~|/|\.{1,2}/|[A-Za-z]:[\\/])", d) or re.search(r"[\\/]", d) and " " not in d:
        return "path"
    return "name"


def scope_of(scope: str | None) -> str:
    s = (scope or "").strip()
    if not s or s.lower() == "global":
        return "global"
    if s.lower().startswith("app:"):
        s = s[4:]
    n = re.sub(r"\s+", "-", normalize(s))
    return f"app:{n}" if n else "global"


def _scope_applies(item_scope: str, scope: str) -> bool:
    """Same rule as core: global always applies, app:x applies when the current app matches."""
    if item_scope == "global":
        return True
    if not item_scope.startswith("app:") or not scope.startswith("app:"):
        return False
    a, b = item_scope[4:], scope[4:]
    return bool(a and b and (a == b or a in b or b in a))


def looks_like_command(text: str) -> bool:
    """True when `text` is a question or a fresh request, so it cannot be the user's answer to "what do you mean"."""
    n = normalize(text)
    if not n:
        return False
    if (text or "").strip().endswith("?"):
        return True
    first = re.split(r"[\s']", n, maxsplit=1)[0]
    if re.match(r"^(?:it|that|this)(?:'?s| is)\b", n) or re.match(r"^(?:it'?s|that'?s|its|means?)\b", n):
        return False
    return first in QUESTION_START or first in COMMAND_START


def looks_like_question(text: str) -> bool:
    """Narrower than looks_like_command: only a question, never a plain verb ("open ~/work" can be a real definition)."""
    n = normalize(text)
    if not n:
        return False
    if (text or "").strip().endswith("?"):
        return True
    return re.split(r"[\s']", n, maxsplit=1)[0] in (QUESTION_START - {"tell", "check", "list", "give", "remind", "summarize", "summarise"})


def clean_answer(answer_text: str) -> tuple[str, str]:
    """(definition, scope). definition '' when the answer carries no definition."""
    a = (answer_text or "").strip()
    scope = "global"
    m = _ONLY_SCOPE.search(a)
    if m:
        scope = scope_of(m.group(1))
        a = a[:m.start()]
    for _ in range(2):
        a = _LEAD.sub("", a.strip())
    a = a.strip().strip("\"'`").strip().rstrip(".!").strip()
    return a, scope


def _user_ok(ctx) -> bool:
    return (not ctx.tainted and ctx.origin in (Origin.user_voice, Origin.user_typed, Origin.user_ui)
            and trust_for(ctx) >= Trust.USER_VOICE)


def resolve(term: str, answer_text: str, ctx) -> Draft | None:
    """The user's answer -> a concept Draft. None when it is no answer (skip, question, too long) or when the
    turn is not the user's own untainted voice/typing: text from pages, screens or models never defines anything."""
    if not _user_ok(ctx):
        return None
    term = normalize(term)
    raw = (answer_text or "").strip()
    if not term or not raw or NO_ANSWER.match(normalize(raw)) or raw.endswith("?"):
        return None
    definition, scope = clean_answer(raw)
    if looks_like_command(definition) and not _LEAD.match(raw):
        return None
    if not definition or len(definition) > MAX_DEF or normalize(definition) == term:
        return None
    if normalize(definition) in {"yes", "yeah", "yep", "ok", "okay", "sure", "no", "none"}:
        return None
    body = {"name": term, "definition": definition, "slot_ref": _head(term) or "thing",
            "value_type": _value_type(definition)}
    return Draft(Kind.concept, f"{term} means {definition}", term, body, scope, "concepts", f"{term} {raw}")


def _items(L, scope: str) -> dict[str, tuple[str, str]]:
    """name -> (definition, item scope) for live concepts that apply in `scope`; app scope beats global."""
    key = ("items", getattr(L.store, "version", None), scope)
    hit = getattr(L, "_concepts_cache", None)          # lives on the learner, so it dies with it
    if hit and hit[0] == key:
        return hit[1]
    best: dict[str, tuple[tuple, str, str]] = {}
    for it in L.store.find(kind=Kind.concept, limit=2000):
        if it.status not in (Status.active, Status.probation) or not _scope_applies(it.scope, scope):
            continue
        if int(it.trust) < int(Trust.USER_CONFIRMED):
            continue                                   # a concept expands into what the model reads: only user-made ones
        name, d = normalize((it.body or {}).get("name") or it.trigger_norm), (it.body or {}).get("definition")
        if not name or not d:
            continue
        rank = (1 if it.scope != "global" else 0, int(it.trust), it.created)
        if name not in best or rank > best[name][0]:
            best[name] = (rank, d, it.scope)
    out = {n: (d, s) for n, (_, d, s) in best.items()}
    try:
        L._concepts_cache = (key, out)
    except AttributeError:
        pass
    return out


_L = None


def expand(text: str, scope: str = "global", L=None) -> str:
    """Substitute known concepts into text. Longest names first, nested concepts composed, cycles cut."""
    L = L or _L
    if L is None or not text:
        return text
    try:
        defs = {n: d for n, (d, _) in _items(L, scope_of(scope)).items()}
    except Exception:  # noqa: BLE001
        return text
    return _sub(text, defs, (), 0)


def _sub(text: str, defs: dict[str, str], stack: tuple, depth: int) -> str:
    names = sorted((n for n in defs if n not in stack), key=len, reverse=True)
    if not names or depth > 3:
        return text
    rx = re.compile(r"(?<!\w)(?:" + "|".join(r"\s+".join(map(re.escape, n.split())) for n in names) + r")(?!\w)", re.I)

    def rep(m: re.Match) -> str:
        n = re.sub(r"\s+", " ", m.group(0).lower())
        return _sub(defs[n], defs, stack + (n,), depth + 1) if n in defs else m.group(0)
    return rx.sub(rep, text)


def parse_definition(text: str) -> tuple[str, str] | None:
    """'my work folder is ~/work' / 'by the usual I mean lofi beats' -> (term, answer). Only slot-style terms."""
    t = (text or "").strip()
    m = _BY_MEAN.match(t)
    if m:
        left, right = m.group(1), m.group(2)
    else:
        m = _DEF_STMT.match(t)
        if not m:
            return None
        left, right = m.group(2), m.group(4)
        # a bare "my project is due tomorrow" is a statement, not a definition: "is" needs "remember" or a path/url
        if m.group(3).lower() == "is" and not m.group(1) and _value_type(right.strip()) == "name":
            return None
    spans = _spans(left)
    if not spans or normalize(left) != spans[0][1] and not normalize(left).endswith(spans[0][1]):
        return None
    return spans[0][1], right


class ConceptsService:
    def __init__(self, L) -> None:
        self.L = L
        self._lock = threading.RLock()
        self._rules_cache: tuple | None = None
        try:
            self.migrate()
        except Exception:  # noqa: BLE001
            pass

    def migrate(self) -> int:
        """Forget concepts an earlier build learned from a question or command ("my calendar" -> "what's my next
        meeting"), and any question still pending for a term that is no longer asked about. -> items removed."""
        n = 0
        for it in self.L.store.find(kind=Kind.concept, limit=2000):
            if it.status not in (Status.active, Status.probation, Status.candidate):
                continue
            d = str((it.body or {}).get("definition") or "")
            if d and looks_like_question(d) and not _LEAD.match(d):
                self.L.forget(it.id)
                n += 1
        p = self.L.store.kv_get(KV_PENDING)
        if p and _head(str(p.get("term") or "")) in {"calendar", "schedule", "agenda"}:
            self.L.store.kv_set(KV_PENDING, None)
        return n

    # ---- state
    def _declined(self) -> dict:
        d = self.L.store.kv_get(KV_DECLINED, {}) or {}
        now = self.L.clock()
        return {k: v for k, v in d.items() if v is None or v > now}

    def _decline(self, term: str, forever: bool) -> None:
        d = self._declined()
        d[term] = None if forever else self.L.clock() + DECLINE_TTL
        if len(d) > 200:                                 # keep the newest; "never" entries are kept first
            keep = sorted(d.items(), key=lambda kv: (kv[1] is not None, kv[1] or 0), reverse=True)[:200]
            d = dict(keep)
        self.L.store.kv_set(KV_DECLINED, d)

    def _pending(self) -> dict | None:
        p = self.L.store.kv_get(KV_PENDING)
        if p and self.L.clock() - float(p.get("asked_at", 0)) <= PENDING_TTL and p.get("term"):
            return p
        return None

    def _set_pending(self, p: dict | None) -> None:
        self.L.store.kv_set(KV_PENDING, p)

    def known_names(self, scope: str = "global") -> list[str]:
        return list(_items(self.L, scope_of(scope)))

    def known_rules(self) -> list[str]:
        ver = getattr(self.L.store, "ix_version", None)
        c = self._rules_cache
        if c is not None and c[0] == ver:
            return c[1]
        out: list[str] = []
        store = self.L.store
        if hasattr(store, "trigger_texts"):   # one light query: building an Item per row made this rebuild take tens of ms
            for t in store.trigger_texts([Kind.rule, Kind.skill], [Status.active, Status.probation], 3000):
                out += _rule_text({"trigger_norm": t})
        else:
            for it in store.find(limit=3000, status=[Status.active, Status.probation]):
                if it.kind in (Kind.rule, Kind.skill):
                    out += _rule_text(it)
        out = _Rules(out)
        self._rules_cache = (ver, out)
        return out

    def undefined_in(self, text: str, scope: str = "global") -> list[str]:
        dec = self._declined()
        return [t for t in find_undefined(text, self.known_names(scope), self.known_rules()) if t not in dec]

    # ---- the daemon-facing entry point
    def handle(self, ctx) -> Handled | None:
        if not _user_ok(ctx) or ctx.incognito or self.L.mode == "off" or self.L.incognito():
            return None
        with self._lock:
            return self._handle(ctx)

    def _handle(self, ctx) -> Handled | None:
        scope = scope_of(ctx.app)
        pend = self._pending()
        if pend:
            r = self._answer(ctx, pend)
            if r is not None:
                return r
        else:
            self._set_pending(None) if self.L.store.kv_get(KV_PENDING) else None
        stmt = parse_definition(ctx.text)
        if stmt:
            return self._define(ctx, stmt[0], stmt[1], [])
        terms = self.undefined_in(ctx.text, scope)
        if not terms:
            return None
        self._set_pending({"term": terms[0], "queue": terms[1:], "asked_at": self.L.clock(), "request": ctx.text[:200]})
        card = ask_card(terms[0])
        return Handled(say=card["text"], card=card)

    def _answer(self, ctx, pend: dict) -> Handled | None:
        term, queue = pend["term"], list(pend.get("queue") or [])
        raw = (ctx.text or "").strip()
        n = normalize(raw)
        if NEVER_ASK.search(n) or NO_ANSWER.match(n):
            self._decline(term, forever=bool(NEVER_ASK.search(n)))
            self._set_pending(None)
            return Handled(say="Okay, I will not ask about that.")
        if looks_like_command(raw):
            self._set_pending(None)                    # a fresh command or question, not an answer: learn nothing
            return None
        return self._define(ctx, term, raw, queue)

    def _define(self, ctx, term: str, answer: str, queue: list[str]) -> Handled:
        d = resolve(term, answer, ctx)
        self._set_pending(None)
        if d is None:
            return Handled(say=f'I did not catch what "{term}" means. Say it again, or say skip.')
        v = self.L.propose(ctx, d)
        if v.op in (Op.REJECT, Op.QUARANTINE):
            return Handled(say=f"I will not remember that ({v.reason}).")
        say = f"Got it. {term} means {d.body['definition']}."
        if queue:
            card = ask_card(queue[0])
            self._set_pending({"term": queue[0], "queue": queue[1:], "asked_at": self.L.clock(), "request": ""})
            return Handled(say=f"{say} {card['text']}", card=card, item_id=v.item_id)
        return Handled(say=say, item_id=v.item_id)

    def expand(self, text: str, scope: str = "global") -> str:
        return expand(text, scope, self.L)

    find_undefined = staticmethod(find_undefined)
    ask_card = staticmethod(ask_card)

    def resolve(self, term: str, answer_text: str, ctx):
        return resolve(term, answer_text, ctx)


def register(L) -> None:
    global _L
    _L = L
    L.register_service("concepts", ConceptsService(L))
