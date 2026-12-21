"""Resolve the onboarding flow: check results + saved state -> the `onboarding` object the UI shows.

Pure functions (no I/O). resolve() returns the object and the state to save, so the caller writes only on change.

Rules (plan sections 5-7):
- a step whose checks are ok or na is done and hidden from the wizard; skip stays skip;
- a step that was ok and now fails becomes a repair entry, never a wizard replay;
- steps added in a later flow version are flagged new, shown in Setup, never replayed;
- `current` resumes the saved step unless it is resolved, then the first unresolved one."""
from __future__ import annotations

import time

from . import state as st_mod

# Each step: the checks it reads, whether only brain is mandatory, and the flow version that introduced it.
FLOW = [
    {"id": "welcome", "since": 1, "required": False, "checks": []},
    {"id": "brain", "since": 1, "required": True, "checks": ["brain"]},
    {"id": "mic", "since": 1, "required": False, "checks": ["mic", "voice_engine"]},
    {"id": "hotkey", "since": 1, "required": False, "checks": ["hotkeys"]},
    {"id": "voicereply", "since": 1, "required": False, "checks": ["talkback"]},
    {"id": "connect", "since": 1, "required": False, "checks": ["browser", "premiere"], "premiere_if": True},
    {"id": "try", "since": 1, "required": False, "checks": []},
]
UNRESOLVED = ("todo", "warn", "fail", "checking")
_RANK = {"checking": 5, "fail": 4, "todo": 3, "warn": 2, "ok": 1, "na": 0}


def _now_ms() -> int:
    return int(time.time() * 1000)


def persona(checks: dict) -> dict:
    """Who is setting up: inferred from the OS, whether Claude Code and Premiere are there, and local servers."""
    data = lambda cid: (checks.get(cid) or {}).get("data") or {}  # noqa: E731
    prem = checks.get("premiere") or {}
    has_prem = prem.get("status") in ("ok", "warn", "fail") or bool(data("premiere").get("detected"))
    servers = [s["name"] for s in data("local_servers").get("servers", [])]
    has_claude = bool(data("claude_cli").get("found"))
    kind = "creator" if has_prem else "developer" if (has_claude or servers) else "newcomer"
    return {"os": data("os").get("name"), "desktop": data("desktop").get("name"), "hasClaude": has_claude,
            "hasPremiere": has_prem, "localServers": servers, "kind": kind}


def _aggregate(step: dict, checks: dict, pers: dict) -> tuple[str, str, bool]:
    """(status, message, repairable) for a step from its checks."""
    ids = list(step["checks"])
    if step.get("premiere_if") and not pers["hasPremiere"]:
        ids = [i for i in ids if i != "premiere"]
    worst, msg, repairable = "na", "", False
    for cid in ids:
        r = checks.get(cid) or {"status": "checking", "detail": "", "checked": True}
        s = r["status"]
        if _RANK[s] > _RANK[worst]:
            worst = s
        if s not in ("ok", "na") and not msg:
            msg = r.get("detail", "")
        if s == "fail" or (s == "todo" and r.get("checked", True)):
            repairable = True
    return worst, msg, repairable


REPAIR_AFTER_MS = 60_000


def resolve(checks: dict, state: dict, flow: list | None = None, now_ms: int | None = None) -> tuple[dict, dict]:
    """(onboarding object, state to persist). `state` is not modified."""
    flow = flow or FLOW
    now = now_ms or _now_ms()
    s = st_mod.copy_state(state)
    st_mod.upgrade(s, flow)
    pers = persona(checks)
    s["persona"] = {k: pers[k] for k in ("os", "desktop", "hasClaude", "hasPremiere", "localServers")}
    brain_ok = (checks.get("brain") or {}).get("status") == "ok"
    out_steps, repair = [], []
    for step in flow:
        sid = step["id"]
        ent = s["steps"].setdefault(sid, {"status": "todo"})
        is_new = bool(ent.get("new"))
        if step["checks"]:
            agg, msg, repairable = _aggregate(step, checks, pers)
        elif sid == "try":
            agg, msg, repairable = ("ok" if s.get("firstWinAt") or ent.get("status") == "ok" else "todo"), "", False
        else:  # welcome and other plain-information steps are done when the user has moved past them
            agg, msg, repairable = ("ok" if ent.get("status") == "ok" else "todo"), "", False
        if ent.get("status") == "skip":
            status = "skip"
        elif agg in ("ok", "na"):
            status = "ok"
            if ent.get("status") != "ok":
                ent["status"], ent["doneAt"] = "ok", now
            for k in ("repairSince", "repairDismissedAt"):
                ent.pop(k, None)  # healthy again: a later failure raises a fresh repair
        else:
            status = agg
            if step["checks"] and ent.get("status") == "ok" and repairable:
                ent.setdefault("repairSince", now)
                # only a failure that lasts: the listener restarting for a minute is not "it stopped working after the
                # update" (live 2026-12-21: the microphone alert while the mic worked)
                if not ent.get("repairDismissedAt") and now - ent["repairSince"] >= REPAIR_AFTER_MS:
                    repair.append({"id": sid, "since": ent["repairSince"], "detail": msg})
        replay = ent.get("status") == "ok" and status != "ok"  # was fine once: Setup shows it, the wizard does not
        applies = True
        if sid == "try":
            applies = brain_ok or status == "ok"
        out_steps.append({"id": sid, "status": status, "msg": msg, "required": step["required"], "applies": applies,
                          "new": is_new, "_replay": replay})
    open_ids = [x["id"] for x in out_steps if x["applies"] and not x["new"] and not x["_replay"]
                and x["status"] in UNRESOLVED]
    if s["phase"] != "done" and not open_ids:
        s["phase"] = "done"
    touched = s.get("welcomeShownAt") is not None or bool(s.get("current")) or any(
        e.get("skippedAt") for e in s["steps"].values())
    if s["phase"] == "first_run" and touched:
        s["phase"] = "incomplete"
    current = None
    if s["phase"] == "done":
        s["current"] = None
    elif open_ids:
        current = s.get("current") if s.get("current") in open_ids else open_ids[0]
    steps = [{k: v for k, v in x.items() if not k.startswith("_")} for x in out_steps]
    brain_step = next((x for x in steps if x["id"] == "brain"), None)
    nudge = bool(s["phase"] != "first_run" and brain_step and brain_step["status"] in UNRESOLVED
                 and brain_step["status"] != "checking") or s["phase"] == "incomplete"
    obj = {"version": s["version"], "phase": s["phase"], "current": current, "steps": steps, "persona": pers,
           "repair": repair, "firstWinAt": s.get("firstWinAt"), "timeToWinMs": s.get("timeToWinMs"),
           "nudge": nudge, "offerTryCard": bool(s.get("offerTryCard"))}
    return obj, s


def apply_op(state: dict, op: str, sid: str | None = None, now_ms: int | None = None) -> bool:
    """onboarding_set ops on a state dict. True if the op is known (state may or may not have changed)."""
    now = now_ms or _now_ms()
    ent = state["steps"].setdefault(sid, {"status": "todo"}) if sid else None
    if op == "shown" and sid:
        state["current"] = sid
        if sid == "welcome" and not state.get("welcomeShownAt"):
            state["welcomeShownAt"] = now
        ent.pop("new", None)
    elif op == "skip" and sid:
        ent.update({"status": "skip", "skippedAt": now})
        ent.pop("new", None)
        if state.get("current") == sid:
            state["current"] = None
    elif op == "unskip" and sid:
        if ent.get("status") == "skip":
            ent["status"] = "todo"
            ent.pop("skippedAt", None)
    elif op == "complete":
        if sid:  # one step done (the user moved past welcome or try)
            ent.update({"status": "ok", "doneAt": now})
            ent.pop("new", None)
        else:  # the whole run is finished
            state["phase"] = "done"
            state["current"] = None
    elif op == "reset":
        keep = {k: state.get(k) for k in ("talkback", "tips", "winsCount")}
        fresh = st_mod.fresh()
        state.clear()
        state.update(fresh)
        state.update({k: v for k, v in keep.items() if v is not None})
    elif op == "dismiss_repair" and sid:
        ent["repairDismissedAt"] = now
    elif op == "nudge_later":
        state["nudgeDismissals"] = int(state.get("nudgeDismissals") or 0) + 1
    else:
        return False
    return True
