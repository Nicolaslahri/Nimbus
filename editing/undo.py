"""Undo history: "undo everything you just did", "redo", "what did you just do".

Nimbus records each operation it makes (editing.core.HISTORY: label, Premiere undo steps, time). This module takes
those operations back by stepping Premiere's own undo exactly that many times (one bridge round trip, nimbusUndoRun in
host/nimbus/undo.jsx), then reads the timeline back to check something really changed. It refuses when it would be
unsafe: nothing to undo, another sequence or project is active, or the timeline was edited outside Nimbus.

Plain "undo" / "undo that" stay with premiere.match_quick (a single raw Premiere undo)."""
from __future__ import annotations

import hashlib
import threading
import time
from collections import Counter

from .core import HISTORY, NeedsApproval, SkillError, command, num, tool

BURST_GAP = 20.0          # seconds: operations closer together than this belong to one "just did" burst
MAX_STEPS_UNAPPROVED = 40  # undoing more Premiere steps than this at once asks first
_LOCK = threading.Lock()
# What we last saw right after our own undo/redo: {"fp", "seq", "project", "ts", "summary"}. None until then.
_STATE: dict | None = None
# Undone batches, newest last. Each: {"entries": [(label, steps, ts)], "ts": undo time}. Redo takes the last.
_REDO: list[dict] = []
_MINE: set[float] = set()  # timestamps of HISTORY entries that redo re-added (not "foreign" new work)


# ================================================================ pure logic (tested without Premiere)

def _clip_keys(tl: dict) -> Counter:
    keys = Counter()
    for kind in ("video", "audio"):
        for t in (tl.get("tracks") or {}).get(kind, []):
            for c in t.get("clips", []):
                keys[(kind, t.get("index"), c.get("name"), round(float(c.get("start", 0)), 3), round(float(c.get("end", 0)), 3),
                      round(float(c.get("inPoint", 0)), 3), bool(c.get("enabled", True)), round(float(c.get("speed", 1) or 1), 4))] += 1
    return keys


def fingerprint(tl: dict) -> str:
    """A short hash of what 'the edit' is: sequence, tracks and every clip's place/trim/speed/enabled.
    Playhead, selection and zoom are left out on purpose (the user moves those all the time)."""
    parts = [str(tl.get("id") or tl.get("name")), str(len((tl.get("tracks") or {}).get("video", []))),
             str(len((tl.get("tracks") or {}).get("audio", [])))]
    parts += [repr(k) + "x" + str(n) for k, n in sorted(_clip_keys(tl).items(), key=lambda kv: repr(kv[0]))]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def summarize(tl: dict) -> dict:
    return {"clips": sum(_clip_keys(tl).values()), "seconds": round(float(tl.get("seconds") or 0), 2),
            "name": tl.get("name"), "id": tl.get("id")}


def describe_change(before: dict, after: dict) -> str:
    """'clips 8 -> 5, 4 clips changed' (plain words about what differs between two timeline snapshots)."""
    kb, ka = _clip_keys(before), _clip_keys(after)
    gone, new = kb - ka, ka - kb
    changed = max(sum(gone.values()), sum(new.values()))
    nb, na = sum(kb.values()), sum(ka.values())
    if not changed:
        return "no clip changes"
    bits = [f"{nb} clip{'s' if nb != 1 else ''} before, {na} now" if nb != na else f"{na} clips, positions or settings differ"]
    bits.append(f"{changed} clip{'s' if changed != 1 else ''} changed")
    return ", ".join(bits)


def plan_undo(items: list[tuple], scope: str = "last", count: int = 1, gap: float = BURST_GAP) -> list[tuple]:
    """Which operations to take back, newest first.
    scope "last": the newest operation; "count": the newest N; "recent": the burst of operations that ran
    back to back (each within `gap` seconds of the next one), i.e. 'everything you just did'."""
    if not items:
        return []
    newest_first = list(reversed(items))
    if scope == "last":
        return newest_first[:1]
    if scope == "count":
        return newest_first[:max(1, int(count))]
    if scope == "recent":
        burst = [newest_first[0]]
        for it in newest_first[1:]:
            if burst[-1][2] - it[2] <= gap:
                burst.append(it)
            else:
                break
        return burst
    raise ValueError(f"unknown scope {scope!r}")


def split_progress(entries: list[tuple], done: int) -> tuple[list[tuple], tuple | None, int]:
    """entries newest first, `done` Premiere steps really undone. Returns (fully undone entries,
    the entry only partly undone as (label, steps, ts) with the steps still left on it or None, steps undone in it)."""
    full, left = [], done
    for e in entries:
        if left >= e[1]:
            full.append(e)
            left -= e[1]
        elif left > 0:
            return full, (e[0], e[1] - left, e[2]), left
        else:
            break
    return full, None, 0


def ago(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    if s < 5:
        return "just now"
    if s < 90:
        return f"{s} s ago"
    if s < 5400:
        return f"{round(s / 60)} min ago"
    return f"{round(s / 3600)} h ago"


def _steps(n: int) -> str:
    return f"{n} step{'s' if n != 1 else ''}"


def history_text(items: list[tuple], redo_n: int = 0, now: float | None = None, limit: int = 8) -> str:
    now = time.time() if now is None else now
    if not items:
        out = "I have not changed the timeline yet this session, so there is nothing of mine to undo."
    else:
        newest_first = list(reversed(items))[:limit]
        rows = [f"{i + 1}. {e[0]} ({_steps(e[1])}, {ago(now - e[2])})" for i, e in enumerate(newest_first)]
        more = len(items) - len(newest_first)
        out = f"I made {len(items)} change{'s' if len(items) != 1 else ''}, newest first: " + "; ".join(rows) + \
            (f"; and {more} older" if more > 0 else "") + "."
    if redo_n:
        out += f" {redo_n} undone change{'s' if redo_n != 1 else ''} can be redone."
    return out


# ================================================================ state helpers

def remember(tl: dict | None, project: str = "") -> None:
    """Record the timeline as Nimbus last left it. Called after our own undo/redo; core can call it after a group."""
    global _STATE
    with _LOCK:
        _STATE = None if tl is None else {"fp": fingerprint(tl), "seq": tl.get("id"), "name": tl.get("name"), "project": project,
                                          "ts": time.time(), "summary": summarize(tl), "tl": tl}


def reset() -> None:
    """Forget everything we know (tests, or when Premiere restarts)."""
    global _STATE
    with _LOCK:
        _STATE = None
        _REDO.clear()
        _MINE.clear()


def _foreign_pushes_after(ts: float) -> bool:
    """True when Nimbus made a new change after `ts` that this module did not re-add itself."""
    return any(it[2] > ts and it[2] not in _MINE for it in list(HISTORY.items))


def _check_safe(tl: dict, approved: bool) -> None:
    """Refuse (SkillError) or ask (NeedsApproval) when stepping Premiere's undo could hit something that is not ours."""
    st = _STATE
    if not st:
        return
    if st["seq"] and tl.get("id") and st["seq"] != tl.get("id"):
        raise SkillError(f"The active sequence is now '{tl.get('name')}', but my last changes were in '{st.get('name')}'. "
                         "Premiere's undo would hit the wrong edit, so I did not undo anything. Switch back to that sequence first.")
    # If Nimbus changed things after we last looked, the saved fingerprint is out of date: nothing to compare with.
    if _foreign_pushes_after(st["ts"]):
        return
    if st["fp"] != fingerprint(tl) and not approved:
        raise NeedsApproval(
            "The timeline was edited outside Nimbus since I last touched it, so undoing could also remove your own edits.",
            [f"Compared with how I left it: {describe_change(st.get('tl') or tl, tl)}.",
             "Say yes to undo anyway, or no to leave the timeline alone."])


def _run(ctx, direction: str, steps: int, expect_project: str, expect_seq: str) -> dict:
    args = {"direction": direction, "count": steps}
    if expect_project:
        args["expectProject"] = expect_project
    if expect_seq:
        args["expectSeq"] = expect_seq
    return ctx.pp("nimbusUndoRun", args, timeout=30 + steps * 2)


# ================================================================ operations

def undo_ops(ctx, scope: str = "last", count: int = 1) -> str:
    """Take back Nimbus's own operations (see plan_undo for scopes). Returns what happened, verified."""
    with _LOCK:
        entries = plan_undo(list(HISTORY.items), scope, count)
    if not entries:
        raise SkillError("Nothing to undo: I have not changed anything yet this session. Plain 'undo' steps Premiere back one action.")
    total = sum(e[1] for e in entries)
    if total > MAX_STEPS_UNAPPROVED and not ctx.approved:
        raise NeedsApproval(f"Undo {len(entries)} changes ({total} Premiere steps)?", [e[0] for e in entries])

    tl = ctx.timeline(fresh=True)            # round trip 1: what is there right now
    _check_safe(tl, ctx.approved)
    st = _STATE or {}
    r = _run(ctx, "undo", total, st.get("project", ""), st.get("seq") or "")   # round trip 2: undo + before/after
    done, before, after = int(r.get("done", 0)), r.get("before"), r.get("after")
    if done <= 0:
        raise SkillError(f"Premiere would not undo ({r.get('stoppedBecause') or 'no reason given'}); nothing was changed.")

    full, partial, partial_done = split_progress(entries, done)
    with _LOCK:
        # drop what was really undone from our history; keep what is left of a partly undone entry
        keep = len(HISTORY.items) - len(full) - (1 if partial else 0)
        HISTORY.items = HISTORY.items[:max(0, keep)] + ([partial] if partial else [])
        undone = list(reversed(full)) + ([(partial[0], partial_done, partial[2])] if partial else [])
        _REDO.append({"entries": undone, "ts": time.time()})
    ctx.stale()
    if after:
        remember(after, r.get("project", ""))

    names = ", ".join(f"'{e[0]}'" for e in full) or f"part of '{partial[0]}'"
    out = f"Undid {names}"
    if partial and full:
        out += f" and part of '{partial[0]}'"
    out += f" ({_steps(done)} in Premiere)."
    if done < total:
        out += f" Premiere only stepped back {done} of {total} ({r.get('stoppedBecause') or 'it ran out of undo history'}); the rest stays in my history."
    if before and after:
        if fingerprint(before) != fingerprint(after):
            out += f" Checked: {describe_change(before, after)}."
        else:
            out += " I could not confirm it: the clips on the timeline look identical before and after (it may have been a non-clip change like a marker or effect setting)."
    else:
        out += " I could not read the timeline back to confirm."
    return out


def redo_ops(ctx) -> str:
    """Put back the batch of changes the last undo took away."""
    with _LOCK:
        batch = _REDO[-1] if _REDO else None
    if not batch:
        raise SkillError("Nothing to redo: I have not undone anything (or Premiere's redo history is gone).")
    if _foreign_pushes_after(batch["ts"]):
        with _LOCK:
            _REDO.clear()
        raise SkillError("I made a newer change after that undo, so Premiere dropped its redo history. The undone work cannot be redone; ask me to do it again.")
    tl = ctx.timeline(fresh=True)
    st = _STATE
    if st and st["fp"] != fingerprint(tl):
        with _LOCK:
            _REDO.clear()
        raise SkillError("The timeline was edited after my undo, so Premiere's redo history is gone and a redo would hit the wrong state. I did not redo anything.")
    total = sum(e[1] for e in batch["entries"])
    r = _run(ctx, "redo", total, (st or {}).get("project", ""), (st or {}).get("seq") or "")
    done, before, after = int(r.get("done", 0)), r.get("before"), r.get("after")
    if done <= 0:
        with _LOCK:
            _REDO.clear()
        raise SkillError(f"Premiere has nothing to redo ({r.get('stoppedBecause') or 'its redo history is empty'}); nothing was changed.")
    with _LOCK:
        if batch in _REDO:
            _REDO.remove(batch)
        # entries are oldest first; redo restores in that order. Steps beyond what Premiere redid stay undone.
        left, back, rest = done, [], []
        for e in batch["entries"]:
            if left >= e[1]:
                back.append(e)
                left -= e[1]
            elif left > 0:
                back.append((e[0], left, e[2]))
                rest.append((e[0], e[1] - left, e[2]))
                left = 0
            else:
                rest.append(e)
        for e in back:
            HISTORY.push(e[0], e[1])
        _MINE.update(it[2] for it in HISTORY.items[-len(back):])
        if rest:
            _REDO.append({"entries": rest, "ts": batch["ts"]})
    ctx.stale()
    if after:
        remember(after, r.get("project", ""))
    out = "Redid " + ", ".join(f"'{e[0]}'" for e in back) + f" ({_steps(done)} in Premiere)."
    if done < total:
        out += f" Premiere only redid {done} of {total} steps."
    if before and after:
        out += (f" Checked: {describe_change(before, after)}." if fingerprint(before) != fingerprint(after)
                else " I could not confirm it: the clips look identical before and after.")
    return out


def history_ops() -> str:
    return history_text(list(HISTORY.items), sum(len(b["entries"]) for b in _REDO))


# ================================================================ instant commands

@command("undo_last", r"undo (?:what|whatever) you (?:just )?(?:did|made|changed)", r"undo your last (?:edit|change|operation|action|move)",
         r"(?:revert|take back) (?:what|whatever) you (?:just )?(?:did|made|changed)", r"take (?:that|it) back",
         examples=["undo what you just did", "undo your last edit", "take that back"])
def undo_last_cmd(ctx):
    return undo_ops(ctx, "last")


@command("undo_everything", r"undo everything(?: you(?:'ve| have)? (?:just )?(?:did|done|made))?", r"undo (?:all of|all) (?:that|it|your changes)",
         r"(?:revert|take back) everything you (?:just )?(?:did|made|changed)",
         examples=["undo everything you just did", "undo everything", "undo all of that", "revert everything you changed"])
def undo_everything_cmd(ctx):
    return undo_ops(ctx, "recent")


@command("undo_count", r"undo (?:your |the )?last (?P<n>{num}) (?:things|edits|changes|operations|actions|moves|steps)(?: you (?:did|made))?",
         examples=["undo the last 3 things you did", "undo your last two changes", "undo last 5 edits"])
def undo_count_cmd(ctx, n="1"):
    return undo_ops(ctx, "count", max(1, int(num(n, 1) or 1)))


@command("undo_redo", r"redo(?: that| it| the last (?:thing|edit|change))?", r"redo what you (?:just )?undid", r"put (?:that|it) back",
         r"bring (?:that|it) back",
         examples=["redo", "redo that", "put it back", "redo what you just undid"])
def undo_redo_cmd(ctx):
    return redo_ops(ctx)


@command("undo_history", r"what did you (?:just )?do", r"what have you (?:just )?(?:done|changed|edited)(?: so far)?",
         r"(?:show|list) (?:me )?(?:what you (?:did|changed)|your changes|your history)", r"what can you undo",
         examples=["what did you just do", "what have you changed so far", "what can you undo", "list what you did"])
def undo_history_cmd(ctx):
    return history_ops()


# ================================================================ AI tools

@tool("undo_revert", "Undo Nimbus's own recent timeline changes safely (verified; refuses if the timeline was edited elsewhere). "
      "scope last = newest change, recent = everything just done in one go, count = the newest N changes.",
      {"scope": "last|recent|count", "count": "number of changes when scope=count"},
      keywords=["undo", "revert", "take back", "rollback", "undo everything"])
def undo_revert_tool(ctx, scope="last", count=1):
    if scope not in ("last", "recent", "count"):
        raise SkillError("scope must be last, recent or count")
    return undo_ops(ctx, scope, int(num(count, 1) or 1))


@tool("undo_redo", "Redo the changes the last Nimbus undo took away (verified).", {}, keywords=["redo", "put back", "restore"])
def undo_redo_tool(ctx):
    return redo_ops(ctx)


@tool("undo_history", "List what Nimbus changed in the timeline this session (newest first) and what can be redone.", {},
      keywords=["history", "what did you do", "changes", "log"])
def undo_history_tool(ctx):
    return history_ops()
