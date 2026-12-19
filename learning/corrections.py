"""corrections: the feedback signal ladder. Regex plus timing decide that the user is correcting Nimbus; the
model is asked for the correction's content only after a regex has fired (and only for an explicit correction).

Ladder (kind -> weight, see WEIGHTS):
  strong_neg  "no, I meant X", "I said X", "wrong", "that's not what I asked"      -3
  rephrase    near-identical request (token Jaccard >= 0.6) within 60 s of a non-success   -1, ask
  undo        "undo that"                                                          -0.5 (last action only)
  stop        the Stop button / "stop" (core's on_stop)                            -0.5 (last action only)
  strong_pos  "perfect", "yes save that" (save = +2)                               +1
  weak_pos    "thanks", "nice"                                                     +0.25
  weak_neg    a bare "no", "not quite", "that's not it"                            0 until confirmed, ask

Windows: a signal attaches to the newest episode that ended <= 30 s ago (rephrase: <= 60 s).
Ambiguous negatives (weak_neg, rephrase) have ask=True and never become a lesson without the user's one-time
answer to "Do you want me to do it differently next time?" (handle() asks, the next turn answers).
Only untainted user-origin turns count: web/screen/file text can never correct or teach.

API (also L.service("corrections")): detect(text, history, now), attribute(signal, episodes), handle(ctx),
WEIGHTS, register(L). Emits on_correction(ctx=<ctx of the corrected episode>, signal=CorrectionSignal).
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Any

from .core import Origin, Signal, Trust, builtin_secret_scan, trust_for

WEIGHTS = {"strong_neg": -3.0, "rephrase": -1.0, "undo": -0.5, "stop": -0.5, "strong_pos": 1.0,
           "save": 2.0, "weak_pos": 0.25, "weak_neg": -1.0, "confirm": 2.0}
WINDOW_S = 30.0
REPHRASE_WINDOW_S = 60.0
REPHRASE_JACCARD = 0.6
ASK_TTL_S = 120.0
MAX_STRONG_WORDS = 16
ASK_TEXT = "Do you want me to do it differently next time?"
SUCCESS = {"ok", "success", "done", "completed", "complete"}
ASK_KINDS = ("weak_neg", "rephrase")


@dataclass(frozen=True)
class CorrectionSignal(Signal):
    """A core Signal plus what the ladder knows. strength is the signed weight."""
    at: float = 0.0
    content: str = ""        # what the user said they wanted (redacted, clipped); "" if not stated
    ask: bool = False        # ambiguous: needs the one-time confirmation before it can become a lesson
    applied: bool = False    # evidence already applied to the items of the episode
    tainted: bool = False    # the corrected episode had read untrusted content

    @property
    def lesson_ok(self) -> bool:
        return not self.ask and self.kind in ("strong_neg", "confirmed_neg") and bool(self.episode_id)


# ---------------------------------------------------------------- patterns
_I = re.I
_NEG_FOLLOW = r"(?!\s*(?:problem|worries|thanks|thank you|need|rush|hurry|idea|way|doubt|more|longer|one))"
_STRONG_NEG = [
    re.compile(r"^(?:no|nope|nah)\b[,.!\s]*(?:i|we)\s+(?:meant|mean|said|asked(?: for)?|wanted)\b[\s,:]*(?P<c>.*)$", _I),
    re.compile(r"^(?:i|we)\s+(?:meant|said|asked for)\b[\s,:]*(?P<c>.*)$", _I),
    re.compile(r"^(?:that(?:'s| is| was)|this is|it(?:'s| is)) not what (?:i|we) (?:meant|said|asked(?: for)?|wanted)\b[\s,.:;-]*"
               r"(?P<c>.*)$", _I),
    re.compile(r"^(?:that(?:'s| is| was)|this is|it(?:'s| is)) (?:wrong|incorrect|not right)\b[\s,.:;-]*(?P<c>.*)$", _I),
    re.compile(r"^(?:wrong|incorrect)\b[\s,.!:;-]*(?P<c>.*)$", _I),
    re.compile(r"^not\s+(?P<a>[^,]{1,40}?),?\s+but\s+(?P<c>.+)$", _I),
]
_LEAD_MEANT = re.compile(r"^(?:no[,.\s]+)?(?:i|we)\s+(?:meant|mean|said|asked for|wanted)\b[\s,:]*", _I)
_UNDO = re.compile(r"^(?:undo(?: (?:that|it|this|the last (?:one|thing|action)))?|take (?:that|it) back|revert (?:that|it))"
                   r"[\s.!]*$", _I)
_STOP = re.compile(r"^(?:stop|cancel|abort|halt|never ?mind)(?: (?:that|it|please|now))?[\s.!]*$", _I)
_SAVE = re.compile(r"^(?:(?:yes|yeah|yep)[,\s]+)?(?:please\s+)?(?:save|remember|keep) (?:that|it|this)(?: for (?:next time|later))?"
                   r"[\s.!]*$", _I)
_STRONG_POS = re.compile(r"^(?:perfect|exactly|excellent|nailed it|spot on|great job|that(?:'s| is) (?:exactly )?(?:right|it|perfect"
                         r"|what i (?:wanted|meant)))\b[\s,.!a-z]{0,24}$", _I)
_WEAK_POS = re.compile(r"^(?:ok(?:ay)?[,\s]+)?(?:thanks|thank you|thx|cheers|cool|nice|good|great|awesome|well done|that works|"
                       r"works now)(?: (?:a lot|so much|nimbus|mate|man))?[\s.!]*$", _I)
_WEAK_NEG = re.compile(r"^(?:(?:no|nope|nah|hmm+,? no)(?=\s*(?:[,.!]|$))|not quite|not really|not that(?: one)?|"
                       r"that(?:'s| is) not it|not it)\b" + _NEG_FOLLOW + r"[\s,.!]*(?P<c>.*)$", _I)

_WORD = re.compile(r"[a-z0-9']+")


def _tokens(text: str) -> set[str]:
    t = re.sub(r"^(?:(?:hey|hi|ok|okay|yo)\s+)?nimbus\b[\s,.!]*", "", (text or "").lower().strip())
    return set(_WORD.findall(t))


def _verb(text: str) -> str:
    t = re.sub(r"^(?:please|can you|could you|would you|will you)\s+", "", (text or "").lower().strip())
    t = re.sub(r"^(?:(?:hey|hi|ok|okay|yo)\s+)?nimbus\b[\s,.!]*", "", t)
    t = re.sub(r"^(?:please|can you|could you|would you|will you)\s+", "", t)
    return (_WORD.findall(t) or [""])[0]


def jaccard(a: str, b: str) -> float:
    x, y = _tokens(a), _tokens(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def is_rephrase(text: str, prev_request: str) -> bool:
    """Token Jaccard >= 0.6, and the lead verb must match unless the overlap is very high ("open X" is not "close X")."""
    j = jaccard(text, prev_request)
    return j >= REPHRASE_JACCARD and (_verb(text) == _verb(prev_request) or j >= 0.8)


def _g(ep: Any, name: str, default: Any = None) -> Any:
    return ep.get(name, default) if isinstance(ep, dict) else getattr(ep, name, default)


def _meta(ep: Any) -> dict:
    m = _g(ep, "meta", None)
    return m if isinstance(m, dict) else {}


def ended_at(ep: Any) -> float:
    """When the episode stopped being active (meta['ended'], else start + meta['duration'], else start)."""
    m = _meta(ep)
    started = float(_g(ep, "started", 0.0) or 0.0)
    if m.get("ended"):
        return max(started, float(m["ended"]))
    return started + float(m.get("duration") or 0.0)


def _is_success(ep: Any) -> bool:
    return str(_g(ep, "outcome", "") or "").strip().lower() in SUCCESS


def _clean_content(c: str) -> str:
    c = _LEAD_MEANT.sub("", (c or "").strip())
    c = re.sub(r"^(?:to|that i (?:wanted|meant))\s+(?=\S)", "", c, flags=_I)
    c = c.strip(" \t\n.,;:!?\"'")
    if builtin_secret_scan(c):
        return ""
    return c[:200]


def _safe_text(text: str) -> str:
    return "[redacted]" if builtin_secret_scan(text) else (text or "")[:300]


# ---------------------------------------------------------------- detect / attribute
def detect(text: str, history: list | None = None, now: float | None = None) -> CorrectionSignal | None:
    """Classify one user utterance against recent episodes (newest first or any order). Pure; no side effects."""
    raw = (text or "").strip()
    if not raw or len(raw) > 400:
        return None
    t = re.sub(r"^(?:(?:hey|hi|ok|okay|yo)\s+)?nimbus\b[\s,.!]*", "", raw, flags=_I).strip() or raw
    n = len(t.split())
    now = float(now if now is not None else 0.0)
    hist = sorted(history or [], key=lambda e: float(_g(e, "started", 0.0) or 0.0), reverse=True)

    def sig(kind: str, content: str = "", weight: float | None = None, **kw) -> CorrectionSignal:
        w = WEIGHTS[kind] if weight is None else weight
        return CorrectionSignal(kind=kind, strength=w, episode_id="", text=_safe_text(raw), at=now,
                                content=_clean_content(content), ask=kind in ASK_KINDS)

    if _UNDO.match(t):
        return sig("undo")
    if _STOP.match(t):
        return sig("stop")
    if _SAVE.match(t):
        return sig("strong_pos", "save", WEIGHTS["save"])
    if n <= MAX_STRONG_WORDS:
        for rx in _STRONG_NEG:
            m = rx.match(t)
            if m:
                return sig("strong_neg", m.group("c") or "")
    if n <= 8 and _STRONG_POS.match(t):
        return sig("strong_pos")
    if n <= 5 and _WEAK_POS.match(t):
        return sig("weak_pos")
    m = _WEAK_NEG.match(t)
    if m and len((m.group("c") or "").split()) <= 8:
        return sig("weak_neg", m.group("c") or "")
    if hist:                                      # only the newest episode can be rephrased
        ep = hist[0]
        req = str(_g(ep, "request", "") or "")
        if req and _g(ep, "outcome", "") and not _is_success(ep) and -1 <= now - ended_at(ep) <= REPHRASE_WINDOW_S \
                and is_rephrase(t, req):
            return sig("rephrase", t)
    return None


def attribute(signal: CorrectionSignal, episodes: list, now: float | None = None) -> str | None:
    """The id of the episode a signal is about, or None. Newest episode that ended within the window
    (30 s; 60 s for a rephrase). A rephrase must also have a near-identical request."""
    now = float(now if now is not None else (getattr(signal, "at", 0.0) or 0.0))
    window = REPHRASE_WINDOW_S if signal.kind == "rephrase" else WINDOW_S
    for ep in sorted(episodes or [], key=lambda e: float(_g(e, "started", 0.0) or 0.0), reverse=True):
        if float(_g(ep, "started", 0.0) or 0.0) > now + 1:
            continue                                  # from the future: not ours
        age = max(0.0, now - ended_at(ep))
        if age > window:
            return None                               # every older episode is older still
        if signal.kind == "rephrase" and not is_rephrase(signal.text, str(_g(ep, "request", "") or "")):
            return None
        return _g(ep, "id") or None
    return None


# ---------------------------------------------------------------- the service
class Corrections:
    WEIGHTS = WEIGHTS

    def __init__(self, L) -> None:
        self.L = L
        self._lock = threading.Lock()
        self._pending: dict | None = None        # the one outstanding "do it differently?" question
        self._stopped: dict[str, float] = {}     # episode id -> when the user hit stop

    # -- helpers
    detect = staticmethod(detect)
    attribute = staticmethod(attribute)

    def _history(self, ctx=None) -> list:
        try:
            eps = self.L.store.recent_episodes(8)
        except Exception:  # noqa: BLE001
            return []
        return [e for e in eps if ctx is None or e.id != ctx.episode_id]

    def _ep_ctx(self, ep):
        c = self.L.ctx_for_episode(ep)
        c.used_item_ids = [ep.skill_used] if ep.skill_used else []
        return c

    def _last_item(self, ep) -> list:
        for st in reversed(ep.steps or []):
            if isinstance(st, dict) and st.get("item_id"):
                return [st["item_id"]]
        return [ep.skill_used] if ep.skill_used else []

    def _learning_on(self, ctx) -> bool:
        if self.L.mode == "off" or getattr(ctx, "incognito", False) or self.L.incognito():
            return False
        pol = self.L.service("policy") if self.L.has_service("policy") else None
        try:
            return not (pol is not None and pol.allow(None, ctx, "trace") is False)
        except Exception:  # noqa: BLE001
            return False

    def _apply(self, sig: CorrectionSignal, ep, ctx_for_ep, *, only_last: bool = False) -> bool:
        """Turn a signal into evidence on the items the episode used. Returns True when evidence was written."""
        if self.L.mode in ("off", "observe") or not ep:
            return False
        ids = self._last_item(ep) if only_last else list(ctx_for_ep.used_item_ids)
        w = abs(sig.strength)
        try:
            if sig.strength > 0:
                if ep.tainted or ctx_for_ep.tainted:
                    return False                 # praise never raises confidence of anything that read untrusted text
                # "success", not "confirm_yes": praise is not an answer to a confirmation card (no on_confirm event)
                self.L.feedback(ctx_for_ep, "weak_ok" if w < 1 else "success", item_ids=ids, weight=w)
            elif sig.kind in ("undo", "stop"):
                self.L.feedback(ctx_for_ep, sig.kind, item_ids=ids, weight=w)
            else:
                for iid in ids:
                    self.L._evidence(iid, ep.id, -1, w, "correction")
            self.L.store.update_episode_feedback(ep.id, {"kind": sig.kind, "at": self.L.clock(), "w": sig.strength})
            return True
        except Exception:  # noqa: BLE001
            self.L._err("corrections.apply")
            return False

    def _content_via_model(self, sig: CorrectionSignal, ep) -> str:
        """Regex fired but gave no content ("wrong."): ask the model once what the user wanted instead."""
        req = "[redacted]" if builtin_secret_scan(ep.request) else ep.request[:200]
        said = str(ep.meta.get("said", ""))
        said = "[redacted]" if builtin_secret_scan(said) else said[:200]
        prompt = ("The user just corrected the assistant. Original request: %r. Assistant outcome: %r. The user said: %r.\n"
                  "In one short line (max 15 words) say what the user actually wanted instead. If unclear reply UNCLEAR."
                  % (req, said, sig.text[:200]))
        got = self.L.llm(prompt, system="You extract user intent. Reply with one line only.", max_tokens=60, episode_id=ep.id)
        if not got:
            return ""
        got = got.strip().splitlines()[0] if got.strip() else ""
        if not got or got.upper().startswith("UNCLEAR"):
            return ""
        return _clean_content(got)

    def _emit(self, sig: CorrectionSignal, ep, ctx_for_ep) -> None:
        self.L.emit("on_correction", ctx=ctx_for_ep, signal=sig)

    # -- the interception point
    def handle(self, ctx):
        """Called by Learner.intercept for each user turn. Records feedback; returns a Handled only to ask the
        one-time question. Everything else (including the corrected request itself) still goes to the model."""
        from .core import Handled
        if not self._learning_on(ctx) or trust_for(ctx) != Trust.USER_VOICE or ctx.origin == Origin.user_demo:
            return None
        text = ctx.text or ""
        with self._lock:
            pend, self._pending = self._pending, None
        if pend and ctx.now - pend["at"] <= ASK_TTL_S:
            ans = self._answer(text)
            if ans is not None:
                return self._resolve_pending(pend, ans, ctx, Handled)
        hist = self._history(ctx)
        sig = detect(text, hist, ctx.now)
        if sig is None or sig.kind == "stop":        # stop is fed by on_stop, not by words
            return None
        eid = attribute(sig, hist, ctx.now)
        if not eid:
            return None
        ep = next(e for e in hist if e.id == eid)
        ectx = self._ep_ctx(ep)
        if sig.kind == "weak_pos" and not _is_success(ep) and ep.outcome:
            return None                              # "thanks" after a failure is not praise
        content = sig.content
        if sig.kind == "strong_neg" and not content:
            content = self._content_via_model(sig, ep)
        sig = CorrectionSignal(sig.kind, sig.strength, eid, sig.text, sig.at, content, sig.ask, False, ep.tainted)
        if sig.kind == "weak_neg":
            with self._lock:
                self._pending = {"episode_id": eid, "at": ctx.now, "content": content, "text": sig.text}
            self.L.emit("on_correction", ctx=ectx, signal=sig)       # ask=True: lessons must wait for the answer
            return Handled(say=ASK_TEXT, consumed=True)
        applied = self._apply(sig, ep, ectx, only_last=sig.kind == "undo")
        sig = CorrectionSignal(sig.kind, sig.strength, eid, sig.text, sig.at, content, sig.ask, applied, ep.tainted)
        self._emit(sig, ep, ectx)
        return None

    @staticmethod
    def _answer(text: str) -> bool | None:
        t = re.sub(r"[^\w\s']", " ", (text or "").lower()).strip()
        if re.fullmatch(r"(?:yes|yeah|yep|yup|sure|ok|okay|please do|do it|yes please)(?: please)?", t):
            return True
        if re.fullmatch(r"(?:no|nope|nah|no thanks|no thank you|don't|dont|never ?mind|leave it)", t):
            return False
        return None

    def _resolve_pending(self, pend: dict, yes: bool, ctx, Handled):
        ep = self.L.store.get_episode(pend["episode_id"])
        if not yes or ep is None:
            return Handled(say="Okay, leaving it as it is.", consumed=True)
        ectx = self._ep_ctx(ep)
        sig = CorrectionSignal("strong_neg", WEIGHTS["strong_neg"], ep.id, pend["text"], ctx.now, pend["content"], False,
                               False, ep.tainted)
        applied = self._apply(sig, ep, ectx)
        sig = CorrectionSignal(sig.kind, sig.strength, ep.id, sig.text, sig.at, sig.content, False, applied, ep.tainted)
        self._emit(sig, ep, ectx)
        return Handled(say="Got it, I will do it differently next time.", consumed=True)

    # -- on_stop
    def on_stop(self, ctx) -> None:
        """core.feedback('stop') already wrote the -0.5 evidence; here we remember it and tell the lesson modules."""
        if ctx is None:
            return
        with self._lock:
            self._stopped[ctx.episode_id] = ctx.now
            if len(self._stopped) > 50:
                self._stopped = dict(list(self._stopped.items())[-20:])
        sig = CorrectionSignal("stop", WEIGHTS["stop"], ctx.episode_id, "", ctx.now, "", False, True,
                               bool(getattr(ctx, "tainted", False)))
        self.L.emit("on_correction", ctx=ctx, signal=sig)


def _on_stop(L, ctx=None, **kw) -> None:
    svc = L.service("corrections")
    if isinstance(svc, Corrections):
        svc.on_stop(ctx)


def register(L) -> None:
    if not isinstance(L._services.get("corrections"), Corrections):
        L.register_service("corrections", Corrections(L))
    L.on("on_stop", _on_stop, 40)
