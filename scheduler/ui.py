"""Pure payload builders for the bar (shell/ and windows/). No I/O, no Qt, no daemon imports.

Every builder returns plain JSON-able dicts. `ev_*` helpers return `(ev, data)` pairs that fit the daemon's
`emit(ev, data)` (the wire line is `{"ev": ev, "data": data}`).

Bar -> daemon messages produced by shell/JobsPanel.qml and the job cards:
  {"cmd": "job",  "op": "list|cancel|pause|resume|run_now|move|delete|skip|restore", "id": ..., "when": ...}
  {"cmd": "card", "what": "job_cancel|job_run_now|job_skip_once|job_undo|job_dismiss|job_edit", "arg": <job id>}
`parse_card_action` and `parse_job_cmd` validate those on the daemon side.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Callable, Iterable, Optional

try:  # zoneinfo needs tzdata on Windows; the UI degrades to local time without it
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

SNAPSHOT_DEBOUNCE_S = 0.2
RESULT_CHARS = 400
UPCOMING_WINDOW_S = 24 * 3600
DEFAULT_COUNTDOWN_S = 30

JOB_OPS = frozenset({"list", "cancel", "pause", "resume", "run_now", "move", "delete", "skip", "restore"})
CARD_ACTIONS = {
    "job_cancel": "cancel", "job_run_now": "run_now", "job_skip_once": "skip",
    "job_undo": "cancel", "job_restore": "restore", "job_pause": "pause", "job_resume": "resume",
}
CARD_LOCAL = frozenset({"job_dismiss", "job_edit"})  # dismiss is client-side, edit opens the jobs panel

_DAYS = {"MO": "Mon", "TU": "Tue", "WE": "Wed", "TH": "Thu", "FR": "Fri", "SA": "Sat", "SU": "Sun"}
_DAYS_LONG = {"MO": "Monday", "TU": "Tuesday", "WE": "Wednesday", "TH": "Thursday", "FR": "Friday",
              "SA": "Saturday", "SU": "Sunday"}
_STATE_ORDER = {"running": 0, "held": 1, "active": 2, "paused": 3, "missed": 4, "failed": 5, "done": 6, "cancelled": 7}


# ---------------------------------------------------------------- time helpers
def _tz(name: Optional[str]):
    if name and ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            return None
    return None


def _local(ts: float, tz_name: Optional[str]) -> datetime:
    z = _tz(tz_name)
    return datetime.fromtimestamp(ts, z) if z else datetime.fromtimestamp(ts)


def _clock(dt: datetime) -> str:
    h = dt.hour % 12 or 12
    return f"{h}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"


def format_when(ts: Optional[float], tz_name: Optional[str] = None, now: Optional[float] = None) -> str:
    """'today 9:00 AM', 'tomorrow 6:00 PM', 'Fri 9:00 AM', 'Mar 4 9:00 AM'."""
    if ts is None:
        return ""
    now = time.time() if now is None else now
    d, n = _local(ts, tz_name), _local(now, tz_name)
    days = (d.date() - n.date()).days
    if days == 0:
        day = "today"
    elif days == 1:
        day = "tomorrow"
    elif 1 < days < 7:
        day = d.strftime("%a")
    else:
        day = f"{d.strftime('%b')} {d.day}"
    return f"{day} {_clock(d)}"


def format_in(seconds: float) -> str:
    """'in 5 min', 'in 2 h 10 min', 'in 3 days', 'now'."""
    s = int(round(seconds))
    if s <= 0:
        return "now"
    if s < 60:
        return f"in {s} s"
    m = int(round(s / 60))
    if m < 60:
        return f"in {m} min"
    h, m = divmod(m, 60)
    if h < 24:
        return f"in {h} h" + (f" {m} min" if m else "")
    d, h = divmod(h, 24)
    return f"in {d} day" + ("s" if d != 1 else "") + (f" {h} h" if h and d < 3 else "")


def _rrule_parts(rule: str) -> dict:
    out = {}
    for piece in (rule or "").replace("RRULE:", "").split(";"):
        if "=" in piece:
            k, v = piece.split("=", 1)
            out[k.strip().upper()] = v.strip().upper()
    return out


def describe_trigger(trigger: dict, tz_name: Optional[str] = None) -> str:
    """Short recurrence text from a Trigger dict. The parser's describe() wins when the caller has it."""
    t = trigger or {}
    if t.get("event"):
        ev = t["event"]
        return "when " + str(ev.get("type") or ev.get("name") or "an event happens").replace("_", " ")
    if t.get("interval_s"):
        s = int(t["interval_s"])
        if s % 3600 == 0:
            return "every hour" if s == 3600 else f"every {s // 3600} h"
        if s % 60 == 0:
            return "every minute" if s == 60 else f"every {s // 60} min"
        return f"every {s} s"
    if t.get("rrule"):
        p = _rrule_parts(t["rrule"])
        freq = p.get("FREQ", "")
        every = int(p.get("INTERVAL", "1") or 1)
        hours = [x for x in p.get("BYHOUR", "").split(",") if x != ""]
        mins = [x for x in p.get("BYMINUTE", "0").split(",") if x != ""]
        at = ""
        if hours:
            at = " at " + _clock(datetime(2000, 1, 1, int(hours[0]) % 24, int(mins[0] or 0) % 60))
        elif t.get("dtstart") is not None and freq in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
            at = " at " + _clock(_local(t["dtstart"], tz_name))
        days = [d[-2:] for d in p.get("BYDAY", "").split(",") if d]
        if freq == "DAILY":
            return ("every day" if every == 1 else f"every {every} days") + at
        if freq == "WEEKLY":
            if set(days) == {"MO", "TU", "WE", "TH", "FR"}:
                return "every weekday" + at
            if set(days) == {"SA", "SU"}:
                return "every weekend" + at
            if days:
                return "every " + ", ".join(_DAYS_LONG.get(d, d) for d in days) + at
            return ("every week" if every == 1 else f"every {every} weeks") + at
        if freq == "MONTHLY":
            md = p.get("BYMONTHDAY")
            return ("every month" + (f" on day {md}" if md else "")) + at
        if freq == "YEARLY":
            return "every year" + at
        if freq in ("HOURLY", "MINUTELY"):
            unit = "h" if freq == "HOURLY" else "min"
            return f"every {unit}" if every == 1 else f"every {every} {unit}"
        return "repeats"
    if t.get("at") is not None:
        return "once"
    return ""


# ---------------------------------------------------------------- rows
def _get(job: Any, key: str, default=None):
    if isinstance(job, dict):
        return job.get(key, default)
    return getattr(job, key, default)


def _enum(v) -> str:
    return str(getattr(v, "value", v) or "")


def _trigger_dict(job: Any) -> dict:
    t = _get(job, "trigger") or {}
    if isinstance(t, dict):
        return t
    return t.to_dict() if hasattr(t, "to_dict") else {}


def history_rows(job: Any, limit: int = 5) -> list:
    """Newest first: [{ts, outcome, ok, text}]"""
    out = []
    for h in reversed(list(_get(job, "history", []) or [])):
        if isinstance(h, dict):
            d = h
        else:
            d = h.to_dict() if hasattr(h, "to_dict") else {}
        out.append({"ts": d.get("ts", 0), "outcome": d.get("outcome", ""),
                    "ok": d.get("outcome") in ("ok", "ran", "late"),
                    "text": (d.get("result_text") or d.get("detail") or "")[:RESULT_CHARS]})
        if len(out) >= limit:
            break
    return out


def job_row(job: Any, now: Optional[float] = None, describe: Optional[Callable[[dict, str], str]] = None) -> dict:
    """One row of the jobs snapshot. `job` is a Job or its dict form."""
    now = time.time() if now is None else now
    tz = _get(job, "tz")
    trig = _trigger_dict(job)
    state = _enum(_get(job, "state"))
    nxt = _get(job, "next_run")
    hist = history_rows(job)
    last = next((h for h in hist if h["outcome"] in ("ok", "failed", "held", "missed", "late", "ran")), None)
    try:
        human = (describe or describe_trigger)(trig, tz)
    except Exception:
        human = describe_trigger(trig, tz)
    recurring = bool(trig.get("rrule") or trig.get("interval_s") or trig.get("event"))
    return {
        "id": _get(job, "id"), "name": _get(job, "name") or _get(job, "request", "")[:40],
        "request": _get(job, "request", ""), "human": human,
        "state": state, "kind": _enum(_get(job, "kind")),
        "trigger_kind": "event" if trig.get("event") else "interval" if trig.get("interval_s")
        else "rrule" if trig.get("rrule") else "at",
        "recurring": recurring,
        "next_run": nxt, "when": format_when(nxt, tz, now) if nxt and state in ("active", "running", "held") else "",
        "in": format_in(nxt - now) if nxt and state == "active" else "",
        "risk": list(_get(job, "risk") or []), "needs_confirm": bool(_get(job, "needs_confirm")),
        "paused": state == "paused", "pause_until": _get(job, "pause_until"),
        "run_count": _get(job, "run_count", 0) or 0,
        "last_run": _get(job, "last_run"),
        "last_result": last["text"] if last else "", "last_ok": last["ok"] if last else None,
        "history": hist,
    }


def sort_rows(rows: Iterable[dict]) -> list:
    """Live jobs by next run (event jobs and paused ones after), then finished ones, newest last-run first."""
    def key(r):
        live = r["state"] in ("running", "held", "active", "paused")
        nr = r["next_run"] if r["next_run"] is not None else float("inf")
        return (0 if live else 1, _STATE_ORDER.get(r["state"], 9) if r["state"] in ("running", "held") else 2,
                nr if live else -(r["last_run"] or 0), r["name"] or "")
    return sorted(rows, key=key)


def jobs_snapshot(jobs: Iterable[Any], now: Optional[float] = None,
                  describe: Optional[Callable] = None, open_panel: bool = False) -> dict:
    """Data for {"ev":"jobs"}: sorted rows plus counts the bar shows on its button."""
    now = time.time() if now is None else now
    rows = sort_rows(job_row(j, now, describe) for j in jobs)
    live = [r for r in rows if r["state"] in ("active", "paused", "running", "held")]
    out = {"jobs": rows, "now": now, "count": len(live),
           "active": sum(1 for r in rows if r["state"] == "active"),
           "paused": sum(1 for r in rows if r["state"] == "paused"),
           "held": sum(1 for r in rows if r["state"] == "held")}
    if open_panel:
        out["open"] = True
    return out


def ev_jobs(jobs: Iterable[Any], now: Optional[float] = None, describe: Optional[Callable] = None,
            open_panel: bool = False) -> tuple:
    return "jobs", jobs_snapshot(jobs, now, describe, open_panel)


def island_pill(job: Any, now: Optional[float] = None) -> Optional[dict]:
    """Island `timer` card for the nearest job within 24 h; None when the job does not qualify."""
    now = time.time() if now is None else now
    nxt = _get(job, "next_run")
    if nxt is None or _enum(_get(job, "state")) != "active":
        return None
    if not (0 < nxt - now <= UPCOMING_WINDOW_S):
        return None
    return {"type": "timer", "id": "job:" + str(_get(job, "id")), "ends": nxt, "total": max(1.0, nxt - now),
            "label": _get(job, "name") or "Scheduled job", "quiet": True}


def nearest_pill(jobs: Iterable[Any], now: Optional[float] = None) -> Optional[dict]:
    pills = [p for p in (island_pill(j, now) for j in jobs) if p]
    return min(pills, key=lambda p: p["ends"]) if pills else None


# ---------------------------------------------------------------- cards (data for ev "card")
def _short(text: str, n: int = RESULT_CHARS) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def card_scheduled(job: Any, human: str = "", now: Optional[float] = None) -> dict:
    row = job_row(job, now)
    return {"type": "job_scheduled", "id": row["id"], "name": row["name"], "human": human or row["human"],
            "when": row["when"], "in": row["in"], "needs_confirm": row["needs_confirm"], "risk": row["risk"],
            "recurring": row["recurring"]}


def card_countdown(job: Any, countdown_s: int = DEFAULT_COUNTDOWN_S, summary: str = "", risk: Any = None,
                   will_hold: bool = False) -> dict:
    """Run-time gate. `will_hold`: nobody confirmed it at creation, so timing out HOLDS instead of running."""
    r = list(risk if risk is not None else (_get(job, "risk") or []))
    return {"type": "job_countdown", "id": _get(job, "id"), "name": _get(job, "name") or "Scheduled job",
            "summary": summary or _short(_get(job, "request", ""), 160), "risk": r,
            "countdown_s": max(1, int(countdown_s)), "will_hold": bool(will_hold),
            "icon": "alarm", "recurring": bool(_trigger_dict(job).get("rrule"))}


def card_result(job: Any, ok: bool, text: str = "") -> dict:
    return {"type": "job_result", "id": _get(job, "id"), "name": _get(job, "name") or "Scheduled job",
            "ok": bool(ok), "text": _short(text)}


def card_held(job: Any, reason: str = "") -> dict:
    return {"type": "job_held", "id": _get(job, "id"), "name": _get(job, "name") or "Scheduled job",
            "text": _short(reason) or "Needs your confirmation before it runs.", "risk": list(_get(job, "risk") or [])}


def card_missed(job: Any, count: int = 1, late_s: float = 0.0) -> dict:
    return {"type": "job_missed", "id": _get(job, "id"), "name": _get(job, "name") or "Scheduled job",
            "count": int(count), "late": format_in(late_s).replace("in ", "") if late_s > 0 else "",
            "text": _short(_get(job, "request", ""), 160)}


def ev_card(data: dict) -> tuple:
    return "card", data


def from_engine_event(ev: dict, job: Any = None) -> Optional[tuple]:
    """Map a core engine `job_event` to (ev, data) for the bar, or None when nothing should show.

    `job` is the current Job (for names and requests); events carry id/name already."""
    kind = ev.get("kind")
    j = job if job is not None else {"id": ev.get("id"), "name": ev.get("name")}
    if kind == "finished":
        return "card", card_result(j, True, ev.get("text") or ev.get("result") or "Done")
    if kind == "failed":
        return "card", card_result(j, False, ev.get("text") or ev.get("error") or "It did not finish")
    if kind == "held":
        return "card", card_held(j, ev.get("reason") or ev.get("held_reason") or "")
    if kind == "missed":
        return "card", card_missed(j, ev.get("count", 1) or 1, ev.get("late_s", 0) or 0)
    if kind in ("cancelled", "paused_auto") and ev.get("id"):
        return "card", {"type": "cancelled", "id": str(ev["id"])}
    return None


# ---------------------------------------------------------------- bar -> daemon
def pill_removed(job_id: str) -> dict:
    """Card data that removes a job's island pill."""
    return {"type": "cancelled", "id": "job:" + str(job_id)}


def parse_job_cmd(msg: dict) -> Optional[dict]:
    """Validate {"cmd":"job",...}; returns {"op","id","when"} or None. Accepts the legacy `what` key."""
    if not isinstance(msg, dict):
        return None
    op = str(msg.get("op") or msg.get("what") or "").strip()
    if op not in JOB_OPS:
        return None
    jid = msg.get("id")
    if op != "list" and not (isinstance(jid, str) and jid.strip()):
        return None
    when = msg.get("when")
    if op == "move" and not (isinstance(when, str) and when.strip()):
        return None
    out = {"op": op, "id": (jid or "").strip() or None}
    if when:
        out["when"] = str(when).strip()
    return out


def parse_card_action(what: str, arg: Any) -> Optional[dict]:
    """Translate a job_* card button into a job cmd; None for local-only or unknown actions."""
    op = CARD_ACTIONS.get(str(what))
    if op is None or not isinstance(arg, str) or not arg.strip():
        return None
    return {"op": op, "id": arg.strip().removeprefix("job:")}
