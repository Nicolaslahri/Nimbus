"""Settings > Routines: the editor's side of routines.py.

Commands from the page ({"cmd":"routines", "op": ...}), every one answered with a "routines_state" event:

  list                                              just send the state
  save   {name, old?, phrases[], steps[], schedule?}  create, edit or rename; `old` is the name being edited
  duplicate {name}                                  a copy called "<name> copy" (no schedule, no extra phrases)
  delete {name, confirmed?}                         asks first unless the page already did (its dialog)
  run    {name}                                     runs it as the request "run <name> routine"

State: {routines: [{name, phrases, steps, schedule, schedule_text, scheduled, created, instant}], can_schedule,
        max_routines, max_steps, notice, error, saved}. `schedule` is the user's own words ("every weekday at 8am");
`schedule_text` is how the scheduler read them ("Every weekday at 8:00 am. Next: ..."); `scheduled` is true while the
scheduler still holds the job. A schedule makes a scheduler job whose request is "run <name> routine", so a scheduled
run goes through the same sensitive-step asks as a spoken one.

Pure text and files plus the scheduler's own store. Nothing here opens a window, a mic or the network, and no
secrets pass through it. The daemon hands in the hooks (fast_path resolver, confirm, run, scheduler engine).
"""
from __future__ import annotations

import re
import time

import routines

MAX_STEP_LEN = 300
MAX_PHRASES = 10
MAX_PHRASE_LEN = 60
MAX_SCHEDULE_LEN = 120
DUP_SUFFIX = " copy"


# ---------------------------------------------------------------- the scheduler side
def _engine(engine=None):
    if engine is not None:
        return engine
    try:
        import scheduler
        return getattr(scheduler.SCHED, "engine", None)
    except Exception:  # noqa: BLE001
        return None


def _job(engine, job_id: str):
    if not (engine and job_id):
        return None
    try:
        j = engine.store.get(job_id)
    except Exception:  # noqa: BLE001
        return None
    if j is None:
        return None
    try:
        from scheduler.model import LIVE_STATES
        return j if j.state in LIVE_STATES else None
    except Exception:  # noqa: BLE001
        return j


def _drop_job(engine, job_id: str) -> None:
    if engine and job_id:
        try:
            engine.delete(job_id)
        except Exception:  # noqa: BLE001
            pass


def parse_schedule(name: str, schedule: str):
    """(spec, None) or (None, why). Reads "run <name> routine <schedule>" with the scheduler's own parser."""
    try:
        from scheduler import parser as P
        from scheduler import commands as C
    except Exception:  # noqa: BLE001
        return None, "The scheduler is not available."
    try:
        # a stand-in name: "dawn", "noon" or "friday" in the real one would be read as part of the time
        res = P.parse(f"run it routine {schedule}", now=C._now(), tz=C._tzname())
    except Exception:  # noqa: BLE001
        res = None
    if res is None or res.spec is None or res.ambiguous:
        q = (res.questions[0] if res is not None and res.questions else "")
        return None, q or "I could not read that schedule. Try “every weekday at 8am” or “tomorrow at 9pm”."
    return res.spec, None


def _add_job(engine, name: str, spec):
    from scheduler.model import Job, Origin, State
    job = Job(id="", name=f"Routine: {name}", request=f"run {name} routine", trigger=spec.trigger, tz=spec.tz,
              kind=spec.kind, state=State.ACTIVE, created_by=Origin.UI, grace_s=spec.grace_s)
    return engine.add(job).id


# ---------------------------------------------------------------- the state
def _view(name: str, rt: dict, engine, now: float) -> dict:
    j = _job(engine, rt.get("job", ""))
    when = ""
    if j is not None:
        try:
            from scheduler import commands as C
            when = C.job_when(j, now)
        except Exception:  # noqa: BLE001
            when = ""
    return {"name": name, "phrases": list(rt.get("phrases", [])), "steps": list(rt.get("steps", [])),
            "schedule": rt.get("schedule", ""), "schedule_text": when, "scheduled": j is not None,
            "created": rt.get("created", 0),
            "sensitive": any(re.search(r"\b(?:send|message|text|whatsapp|discord|power off|shut ?down|restart|reboot)\b", s, re.I)
                             for s in rt.get("steps", []))}


def state(engine=None, **extra) -> dict:
    eng = _engine(engine)
    now = time.time()
    rs = routines.load()
    out = {"routines": [_view(k, v, eng, now) for k, v in sorted(rs.items())],
           "can_schedule": eng is not None, "max_routines": routines.MAX_ROUTINES, "max_steps": routines.MAX_STEPS,
           "notice": "", "error": "", "saved": ""}
    out.update(extra)
    return out


# ---------------------------------------------------------------- checking what the page sent
def _clean_steps(raw) -> tuple[list[str], str]:
    if isinstance(raw, str):
        raw = raw.splitlines()
    steps = []
    for s in raw if isinstance(raw, list) else []:
        if not isinstance(s, str):
            continue
        s = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", s)).strip()
        if not s:
            continue
        if len(s) > MAX_STEP_LEN:
            return [], f"A step can be {MAX_STEP_LEN} characters at most."
        if routines.parse_manage(s, {}) is not None:
            return [], f"A routine cannot contain routine commands: {s}."
        steps.append(s)
    if not steps:
        return [], "Add at least one step."
    if len(steps) > routines.MAX_STEPS:
        return [], f"A routine can have {routines.MAX_STEPS} steps at most."
    return steps, ""


def _clean_phrases(raw, name: str) -> list[str]:
    if isinstance(raw, str):
        raw = re.split(r"[,\n]", raw)
    out: list[str] = []
    for p in raw if isinstance(raw, list) else []:
        n = routines.norm(p)[:MAX_PHRASE_LEN] if isinstance(p, str) else ""
        if n and n != name and n not in out:
            out.append(n)
    return out[:MAX_PHRASES]


def _taken(rs: dict, word: str, own: str) -> str:
    """The routine that already answers to `word` (name or phrase), other than `own`."""
    for k, v in rs.items():
        if k != own and (k == word or word in (routines.norm(p) for p in v.get("phrases", []))):
            return k
    return ""


def save(o: dict, resolver=None, engine=None) -> dict:
    """Create, edit or rename. Returns the state to send."""
    eng = _engine(engine)
    rs = routines.load()
    old = routines.clean_name(str(o.get("old") or ""))
    name = routines.clean_name(str(o.get("name") or ""))

    def bad(msg):
        return state(eng, error=msg)

    if not name:
        return bad("Give the routine a name.")
    if len(name.split()) > 6 or routines.parse_manage(name, {}) is not None:
        return bad(f"“{name}” is not a good routine name.")
    if old and old not in rs:
        return bad(f"No routine called {old}.")
    if name != old and name in rs:
        return bad(f"There is already a routine called {name}.")
    steps, why = _clean_steps(o.get("steps"))
    if why:
        return bad(why)
    phrases = _clean_phrases(o.get("phrases"), name)
    for p in [name] + phrases:
        hit = _taken(rs, p, old)
        if hit:
            return bad(f"“{p}” already runs the routine {hit}.")
    if not old and len(rs) >= routines.MAX_ROUTINES:
        return bad(f"You already have {routines.MAX_ROUTINES} routines. Delete one first.")
    schedule = re.sub(r"\s+", " ", str(o.get("schedule") or "")).strip()
    if len(schedule) > MAX_SCHEDULE_LEN:
        return bad("That schedule is too long.")

    prev = rs.get(old, {}) if old else {}
    prev_job = prev.get("job", "")
    job_id = ""
    if schedule:
        if eng is None:
            return bad("The scheduler is not running, so this routine cannot be scheduled.")
        same = (name == old and schedule == prev.get("schedule", "") and _job(eng, prev_job) is not None)
        if same:
            job_id = prev_job
        else:
            spec, why = parse_schedule(name, schedule)
            if spec is None:
                return bad(why)
            try:
                job_id = _add_job(eng, name, spec)
            except Exception as ex:  # noqa: BLE001  LimitError and the like are speakable
                return bad(str(ex) if ex.__class__.__name__ == "LimitError" else "I could not schedule that.")
    if prev_job and prev_job != job_id:
        _drop_job(eng, prev_job)

    rt = {"phrases": phrases, "steps": steps, "created": prev.get("created") or time.time()}
    if schedule:
        rt["schedule"], rt["job"] = schedule, job_id
    with routines._lock:
        rs = routines.load()
        rs.pop(old, None)
        rs[name] = rt
        routines.save(rs)
    note = ""
    if resolver is not None:
        _, slow = routines.check_steps(steps, resolver)
        note = "All steps are instant." if not slow else f"{len(slow)} of {len(steps)} steps will use the model."
    return state(eng, notice=f"Saved {name}. {note}".strip(), saved=name)


def duplicate(o: dict, engine=None) -> dict:
    eng = _engine(engine)
    rs = routines.load()
    src = routines.clean_name(str(o.get("name") or ""))
    if src not in rs:
        return state(eng, error=f"No routine called {src}.")
    if len(rs) >= routines.MAX_ROUTINES:
        return state(eng, error=f"You already have {routines.MAX_ROUTINES} routines. Delete one first.")
    base = src[:routines.MAX_NAME - len(DUP_SUFFIX)].strip() + DUP_SUFFIX
    new, n = base, 2
    while new in rs or _taken(rs, new, ""):
        new = f"{base} {n}"
        n += 1
    with routines._lock:
        rs = routines.load()
        rs[new] = {"phrases": [], "steps": list(rs[src]["steps"]), "created": time.time()}
        routines.save(rs)
    return state(eng, notice=f"Copied {src} to {new}.", saved=new)


def delete(o: dict, confirm, engine=None) -> dict:
    eng = _engine(engine)
    rs = routines.load()
    name = routines.clean_name(str(o.get("name") or ""))
    if name not in rs:
        return state(eng, error=f"No routine called {name}.")
    if o.get("confirmed") is not True and not (confirm and confirm(f"Delete routine {name} ({len(rs[name]['steps'])} steps)")):
        return state(eng, notice="Kept it.")
    _drop_job(eng, rs[name].get("job", ""))
    with routines._lock:
        rs = routines.load()
        rs.pop(name, None)
        routines.save(rs)
    return state(eng, notice=f"Deleted {name}.")


def handle(o: dict, emit, resolver=None, confirm=None, run=None, engine=None) -> None:
    """The daemon's entry: do the op and emit routines_state. `run(text)` starts a request as if the user said it."""
    op = str(o.get("op") or "list")
    start = None
    try:
        if op == "save":
            st = save(o, resolver, engine)
        elif op == "duplicate":
            st = duplicate(o, engine)
        elif op == "delete":
            st = delete(o, confirm, engine)
        elif op == "run":
            name = routines.clean_name(str(o.get("name") or ""))
            if name not in routines.load():
                st = state(engine, error=f"No routine called {name}.")
            else:
                st = state(engine, notice=f"Running {name}.")
                start = f"run {name} routine"
        else:
            st = state(engine)
    except Exception:  # noqa: BLE001
        st = state(engine, error="Something went wrong with the routines.")
    emit("routines_state", st)
    if start and run is not None:  # after the answer: starting a request can take a while
        run(start)
