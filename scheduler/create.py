"""Creating jobs: "in 20 minutes pause the music", "every weekday at 9 open my work layout", the model's schedule/add.

Two doors, one gate:
  * the user's own words (quick.match -> match() -> run_action op "add" with the phrase), and
  * the model's {"do":"schedule","op":"add",...} (validated through parser.validate_spec_json, never stored raw).
Both end in `_finish`, which classifies the request, asks for the creation-time yes when it is risky, and stores the job.

Rules that never bend:
  * Only the user's own words may create a job. A model-made add is refused unless its request is grounded in what the
    user actually said this task (a web page that says "schedule a shutdown" cannot create one), and unless it adds no
    risk category the user's words did not already carry.
  * A job run by the scheduler never creates jobs (no loops, no persistence from stored text).
  * Risky (send / delete / buy / power / bulk) jobs need a yes now. Nobody there to ask (user away, or a scheduled run)
    means refuse; it is never created unconfirmed-and-silent.
  * Simple one-shot reminders without a task stay with the island timers (quick.remind_in/remind_at): not duplicated.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import replace
from typing import Any, Callable, Optional

from . import safety
from .model import Job, Kind, Origin, State, Trigger, ValidationError

log = logging.getLogger("nimbus.scheduler.create")

MAX_REQUEST = 1000      # characters a stored request may have
MODEL_MIN_REPEAT_S = 300  # a model-made repeat is never more often than every five minutes
DEDUPE_S = 30           # the same request at (about) the same time within this window is the same job
GROUND_MIN = 0.6        # share of the request's content words the user's own words must contain
PENDING_TTL_S = 90
_WORD = re.compile(r"[a-z0-9ऀ-ॿ]+")
_FILLER = set("""a an the to and or of for in on at it my me i you please then also do this that these those with from into
up out so is are be as by we our your its into now later after before then every each all kar karo ko ka ki ke se me mein
hai hain jab tab phir aur""".split())
_YES = re.compile(r"(?:yes|yeah|yep|yup|sure|ok|okay|confirm|do it|go ahead|go on|proceed|please do|haan|ha|kar do|"
                  r"theek hai|schedule it|schedule it anyway)(?: please)?")
_NO = re.compile(r"(?:no|nope|nah|don'?t|do not|never ?mind|forget it|leave it|stop|abort|cancel(?: that| it)?|nahi|"
                 r"rehne do)(?: please)?")


# ------------------------------------------------------------------------------------------------ helpers
def _ctx():
    from . import commands
    return commands


def _now() -> float:
    return _ctx()._now()


def _tz() -> str:
    return _ctx()._tzname()


def _say(emit: Callable, text: str, card: Optional[dict] = None) -> str:
    return _ctx()._say(emit, text, card)


def words(text: str) -> list:
    return _WORD.findall((text or "").lower())


def _stem(w: str) -> str:
    return w[:4] if len(w) > 4 else w


def content_words(text: str) -> list:
    return [w for w in words(text) if w not in _FILLER and len(w) > 1]


def grounded(request: str, user_text: str) -> bool:
    """Is `request` made of the user's own words? Content words only, matched on a short stem so 'pausing' = 'pause'."""
    need = content_words(request)
    if not need:
        return True
    have = {_stem(w) for w in words(user_text)}
    hit = sum(1 for w in need if _stem(w) in have)
    return hit / len(need) >= GROUND_MIN


def _risk_of(text: str) -> set:
    try:
        return set(safety.classify(text).categories)
    except Exception:  # noqa: BLE001
        return set()


def _presence() -> str:
    try:
        return safety.SAFETY.presence()
    except Exception:  # noqa: BLE001
        return "unknown"


def _cfg(key: str, default: Any = None) -> Any:
    return _CFG.get(key, default)


_CFG: dict = {}


def configure(cfg: Optional[dict]) -> None:
    """[scheduler] config: os_wake (default for new jobs), model_adds (allow the model to create jobs, default true)."""
    _CFG.clear()
    _CFG.update(cfg or {})


# ------------------------------------------------------------------------------------------------ matcher
def _leave_to_timers(spec: Any, now: float) -> bool:
    """A plain one-shot 'remind me ...' within a day belongs to the island timers (quick remind_in / remind_at)."""
    return (spec.kind == Kind.NOTIFY and spec.trigger.kind == "at" and spec.trigger.at is not None
            and spec.trigger.at - now <= 86400)


_NOT_IMPERATIVE = set("""i we you they he she it the a an my our his her their its there here this that these those what whats
when where why how who whom whose which is are was were am be been will would could should shall might may must have has had
if but so because since while although though also just really actually maybe probably honestly basically anyway okay ok yeah
well oh um uh hmm i'm i'll i've i'd we're we'll we've you're you'll they're they'll he's she's it's that's there's let's
mera meri mere main hum tum aap woh yeh ye kya kab kaha kyun kaise""".split())
_LEAD = re.compile(r"^(?:(?:hey|hi|ok|okay|yo)\s+)?(?:nimbus\s*[,.!]?\s+)?(?:(?:please|can you|could you|would you|will you|"
                   r"kindly|just|then|and|also|and then)\s+)*", re.I)


_TIMER_NOISE = set("start starter starts set up put begin a an the my us uh ah um er one on of hey ok".split())


def looks_like_command(request: str, kind: Any, text: str) -> bool:
    """Is this said TO the assistant (an instruction), or is it ordinary speech that happens to contain a time?
    "pause the music in an hour" is a command; "we are meeting tomorrow at 6pm" and "the movie starts in 20 minutes"
    are not, and always-on listening must never turn overheard talk into a job."""
    req = _LEAD.sub("", (request or "").strip())
    toks = words(req)
    if not toks:
        # nothing to do yet: only a remind/schedule word makes it a request that we should ask "what?" about
        return bool(re.search(r"\b(?:remind|reminder|schedule|yaad|yaad dila\w*|alarm|queue)\b", text, re.I))
    first = toks[0]
    if re.search(r"\btimer\b", text, re.I) and all(t in _TIMER_NOISE for t in toks):
        return False  # "start us timer for two minutes": leftover of a mangled timer phrase, never a job
    if first in _NOT_IMPERATIVE:
        return False
    if len(first) > 4 and first.endswith("ing") and first not in ("bring", "string", "spring", "sing"):
        return False  # "meeting with the team", "going to the gym"
    if re.search(r"\?\s*$", text.strip()) and first in ("do", "does", "did"):
        return False
    return True


def match(text: str) -> Optional[dict]:
    """quick.match hook for creation. None for anything that is not a schedule (or while a stored job is running)."""
    if safety.in_scheduled_run() or _ctx()._engine() is None:
        return None
    try:
        from . import parser as P
    except ImportError:
        return None
    if not isinstance(text, str) or len(text) > 600 or not text.strip():
        return None
    if ("\n" in text.strip()) or text.count(". ") > 3:
        return None
    try:
        res = P.parse(text, now=_now(), tz=_tz())
    except ValidationError as ex:  # understood but impossible: claim it so the user hears why
        return {"do": "schedule", "op": "add", "text": text, "error": str(ex.args[0]) if ex.args else "That time doesn't work."}
    except Exception:  # noqa: BLE001
        log.exception("parser failed on %r", text[:80])
        return None
    if res is None or (res.spec is None and not res.questions):
        return None
    if res.spec is not None and not looks_like_command(res.spec.request, res.spec.kind, text):
        return None
    if res.spec is None:  # an unresolved time question ("at 9" am or pm?): same rule on the words around the time
        if not looks_like_command(P.strip_schedule(text), Kind.TASK, text):
            return None
    if res.spec is not None and _leave_to_timers(res.spec, _now()) and not res.ambiguous:
        return None
    return {"do": "schedule", "op": "add", "text": text}


# ------------------------------------------------------------------------------------------------ op: add
def add_op(action: dict, emit: Callable) -> str:
    if safety.in_scheduled_run():
        return _say(emit, "A scheduled job can't schedule other jobs.")
    if action.get("error"):
        return _say(emit, str(action["error"]))
    e = _ctx()._engine()
    if e is None:
        return _say(emit, "The scheduler isn't running.")
    from . import parser as P
    now = _now()
    tz = _tz()
    if isinstance(action.get("text"), str) and not action.get("request") and not action.get("rrule") \
            and not action.get("event") and not action.get("at_iso"):
        # the user's own phrase
        res = P.parse(action["text"], now=now, tz=tz)
        if res is None:
            return _say(emit, "I didn't catch when to do that.")
        origin = Origin.VOICE
        return _from_parse(res, action["text"], origin, emit)
    return _from_model(action, emit)


def _from_parse(res: Any, text: str, origin: Origin, emit: Callable) -> str:
    if res.ambiguous or res.spec is None:
        return _ask(res, text, origin, emit)
    return _finish(res.spec, origin, emit, user_text=text)


def _ask(res: Any, text: str, origin: Origin, emit: Callable) -> str:
    q = (res.questions or ["What should I do, and when?"])[0]
    c = _ctx()
    c.CTX.pending = {"kind": "add", "pr": res, "text": text, "origin": origin, "ts": _now(), "tries": 0}
    return _say(emit, q)


def _from_model(action: dict, emit: Callable) -> str:
    """The model's own add: validated, grounded in the user's words, then the same gate as a spoken one."""
    from . import parser as P
    if _cfg("model_adds", True) is False:
        return _say(emit, "Scheduling by the assistant is switched off.")
    user_text = safety.current_user_text() or ""
    if not user_text.strip():
        return _say(emit, "I only schedule things you ask for in your own words.")
    d = dict(action)
    d.pop("do", None)
    d.pop("op", None)
    d["task"] = d.pop("request", None) or d.pop("task", None)
    if d.get("at_iso") and not d.get("when"):
        d["when"] = d.pop("at_iso")
    d.pop("at_iso", None)
    d.pop("which", None)
    try:
        spec = P.validate_spec_json(d, now=_now(), tz=_tz())
    except ValidationError as ex:
        return _say(emit, str(ex.args[0]) if ex.args else "That schedule isn't valid.")
    if not grounded(spec.request, user_text):
        log.warning("refused a model-made job not found in the user's words: %r", spec.request[:80])
        return _say(emit, "I only schedule things you ask for in your own words, so I didn't create that job.")
    extra = _risk_of(spec.request) - _risk_of(user_text)
    if extra:
        log.warning("refused a model-made job that adds risk %s", sorted(extra))
        return _say(emit, "That job would do something you didn't ask for, so I didn't create it.")
    return _finish(spec, Origin.MODEL, emit, user_text=user_text)


# ------------------------------------------------------------------------------------------------ the gate + store
def _confirm_text(spec: Any, risk: set) -> str:
    return f"{spec.human.split('. Say')[0]}: {spec.request}. That would {safety.describe_risk(risk)}. Schedule it?"


def _clean(spec: Any) -> Any:
    """Control characters out, length capped: what is stored is what the model will later be asked to do."""
    req = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", spec.request or "").strip()
    return replace(spec, request=req)


def _repeats_too_fast(e: Any, spec: Any, now: float) -> bool:
    t = spec.trigger
    if not t.recurring:
        return False
    try:
        probe = Job(id="probe", name="p", request="x", trigger=t, tz=spec.tz)
        a = e.compute_next(probe, now)
        b = e.compute_next(probe, a) if a is not None else None
        return a is not None and b is not None and b - a < MODEL_MIN_REPEAT_S
    except Exception:  # noqa: BLE001
        return True


def _finish(spec: Any, origin: Origin, emit: Callable, user_text: str = "", confirmed: bool = False) -> str:
    c = _ctx()
    e = c._engine()
    now = _now()
    spec = _clean(spec)
    if not spec.request and spec.kind != Kind.ROUTINE:
        return _say(emit, "There's nothing to run in that.")
    if len(spec.request) > MAX_REQUEST:
        return _say(emit, "That's too long for a job. Say it shorter.")
    ev = spec.trigger.event
    if origin == Origin.MODEL and ev is not None and not re.fullmatch(r"[a-z][a-z0-9_.-]{1,40}", str(ev.get("type", ""))):
        return _say(emit, "I don't know that kind of trigger.")
    if origin == Origin.MODEL and _repeats_too_fast(e, spec, now):
        return _say(emit, "I won't repeat a job I made that often. Every five minutes at most.")
    risk = set() if spec.kind == Kind.NOTIFY else _risk_of(spec.request)
    away = _presence() == "away"
    if risk and not confirmed:
        if away:
            return _say(emit, "That needs your OK and you're not at the computer, so I haven't scheduled it.")
        confirmer = safety.current_confirmer()
        if origin == Origin.MODEL:
            if confirmer is None:
                return _say(emit, "That needs your OK and nobody can answer right now, so I haven't scheduled it.")
            try:
                ok = bool(confirmer(_confirm_text(spec, risk)))
            except PermissionError:
                ok = False
            if not ok:
                return _say(emit, "Okay, I didn't schedule it.")
        else:  # the user's own phrase: ask in the next utterance, with buttons
            c.CTX.pending = {"kind": "add_confirm", "spec": spec, "origin": origin, "ts": now}
            text = _confirm_text(spec, risk)
            return _say(emit, text + " Say yes or no.",
                        c._card("job_confirm", text, [], now, op="add",
                                buttons=[{"label": "Yes", "do": "job_yes"}, {"label": "No", "do": "job_no"}]))
    return _store(spec, origin, risk, emit, now, away)


def _store(spec: Any, origin: Origin, risk: set, emit: Callable, now: float, away: bool) -> str:
    c = _ctx()
    e = c._engine()
    dup = _duplicate(e, spec)
    if dup is not None:
        return _say(emit, f"That's already scheduled: {dup.name}.")
    job = Job(id="", name=spec.name, request=spec.request, trigger=spec.trigger, tz=spec.tz, kind=spec.kind,
              state=State.ACTIVE, created_by=origin, created_while_away=away, grace_s=spec.grace_s,
              needs_confirm=bool(risk), risk=sorted(risk), confirmed_at=now if risk else None,
              os_wake=bool(_cfg("os_wake", False)))
    try:
        saved = e.add(job)
    except ValidationError as ex:
        return _say(emit, str(ex.args[0]) if ex.args else "That schedule isn't valid.")
    except Exception as ex:  # noqa: BLE001  LimitError, disk errors: always speakable, never a traceback
        log.exception("could not store job")
        return _say(emit, str(ex) if ex.__class__.__name__ == "LimitError" else "I couldn't save that job.")
    c.note_ref(saved.id)
    human = spec.human.split(". Say")[0]
    card = None
    try:
        from . import ui
        card = ui.card_scheduled(saved, human, now)
    except Exception:  # noqa: BLE001
        card = {"type": "job_scheduled", "id": saved.id, "name": saved.name, "human": human}
    return _say(emit, f"Okay. {human}: {saved.request}", card)


def _duplicate(engine: Any, spec: Any) -> Optional[Job]:
    """The same words at the same time are the same job (double-heard speech, a retried tool call)."""
    try:
        for j in engine.store.all([State.ACTIVE, State.PAUSED, State.HELD]):
            if j.request.strip().lower() != spec.request.strip().lower() or j.kind != spec.kind:
                continue
            a, b = j.trigger, spec.trigger
            if a.kind != b.kind:
                continue
            if a.kind == "at" and abs((a.at or 0) - (b.at or 0)) <= DEDUPE_S:
                return j
            if a.kind == "rrule" and (a.rrule or "").upper() == (b.rrule or "").upper() and a.until == b.until:
                return j
            if a.kind == "event" and a.event == b.event:
                return j
    except Exception:  # noqa: BLE001
        return None
    return None


# ------------------------------------------------------------------------------------------------ answers to our questions
def pending_claims(t: str, p: dict) -> bool:
    """commands._pending_answer: does this utterance answer our pending question?"""
    if p["kind"] == "add_confirm":
        return bool(_YES.fullmatch(t) or _NO.fullmatch(t))
    return len(t.split()) <= 8 or bool(_NO.fullmatch(t))


def answer(p: dict, text: str, emit: Callable) -> str:
    """commands._answer for kind add / add_confirm."""
    c = _ctx()
    t = c._norm(text)
    c.CTX.pending = None
    if _NO.fullmatch(t):
        return _say(emit, "Okay, never mind.", {"type": "cancelled", "id": "job_confirm"})
    if p["kind"] == "add_confirm":
        if not _YES.fullmatch(t):
            return _say(emit, "Okay, I didn't schedule it.", {"type": "cancelled", "id": "job_confirm"})
        spec = p["spec"]
        if _presence() == "away":
            return _say(emit, "You're away, so I haven't scheduled it.")
        return _store(spec, p["origin"], _risk_of(spec.request), emit, _now(), False)
    res = p["pr"]
    codes = list(res.ambiguous)
    nxt = None
    if "what" in codes or "deictic" in codes:
        nxt = res.with_request(text)
    elif res.alternatives:
        nxt = res.pick(text)
    if nxt is None or nxt.spec is None:
        p["tries"] = p.get("tries", 0) + 1
        if p["tries"] >= 2:
            return _say(emit, "I couldn't work that out, so I didn't schedule anything.")
        c.CTX.pending = p
        p["ts"] = _now()
        return _say(emit, (res.questions or ["Sorry, say that again?"])[0])
    if nxt.ambiguous:
        return _ask(nxt, p["text"], p["origin"], emit)
    return _finish(nxt.spec, p["origin"], emit, user_text=p["text"])


def install() -> None:
    """Register the op with scheduler.commands (idempotent)."""
    c = _ctx()
    c.register_op("add", add_op)
    if match not in c._MATCHERS:
        c.register_matcher(match)
