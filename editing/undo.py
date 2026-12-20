"""Undo history: "undo everything you just did", "redo", "what did you just do".

Nimbus records each operation it makes (editing.core.HISTORY: label, Premiere undo steps, time). This module takes
those operations back by stepping Premiere's own undo exactly that many times (one bridge round trip, nimbusUndoRun in
host/nimbus/undo.jsx), then reads the timeline back to check something really changed. It refuses when it would be
unsafe: nothing to undo, another sequence or project is active, or the timeline was edited outside Nimbus.

The group is the unit of safety (editing.core.Context.group): each history entry carries the snapshot taken before it
and the timeline fingerprint after it. Undo steps Premiere's undo only when the group's step count is exact AND the
timeline is still exactly as the group left it; otherwise (the count was an estimate that disagreed with the host's
measurement, or the user edited since) it restores the group's snapshot instead and says so. It never asks for approval.

Plain "undo" / "undo that" stay with premiere.match_quick (a single raw Premiere undo)."""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import threading
import time
from collections import Counter

from .core import HISTORY, SkillError, command, entry_of, num, stamp, tool

BURST_GAP = 20.0          # seconds: operations closer together than this belong to one "just did" burst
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
            return full, entry_of(e).with_steps(e[1] - left), left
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
                                          "ts": stamp(), "summary": summarize(tl), "tl": tl}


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


def _check_seq(tl: dict) -> None:
    st = _STATE
    if st and st["seq"] and tl.get("id") and st["seq"] != tl.get("id"):
        raise SkillError(f"The active sequence is now '{tl.get('name')}', but my last changes were in '{st.get('name')}'. "
                         "Premiere's undo would hit the wrong edit, so I did not undo anything. Switch back to that sequence first.")


def _check_safe(tl: dict, approved: bool) -> None:
    """Refuse (SkillError) when stepping Premiere's undo could hit something that is not ours. Never asks."""
    _check_seq(tl)
    st = _STATE
    if not st:
        return
    # If Nimbus changed things after we last looked, the saved fingerprint is out of date: nothing to compare with.
    if _foreign_pushes_after(st["ts"]):
        return
    if st["fp"] != fingerprint(tl) and not approved:
        raise SkillError(
            "The timeline was edited outside Nimbus since I last touched it, so undoing could also remove your own edits, "
            f"and I have no snapshot to restore instead. Compared with how I left it: {describe_change(st.get('tl') or tl, tl)}. "
            "I did not undo anything; use plain 'undo' to step Premiere back yourself.")


def _run(ctx, direction: str, steps: int, expect_project: str, expect_seq: str) -> dict:
    args = {"direction": direction, "count": steps}
    if expect_project:
        args["expectProject"] = expect_project
    if expect_seq:
        args["expectSeq"] = expect_seq
    return ctx.pp("nimbusUndoRun", args, timeout=30 + steps * 2)


# ================================================================ operations

def _snapshot_mod():
    try:
        from . import snapshot
        return snapshot
    except ImportError:
        return None


def _plan_mode(entries: list, cur_fp: str) -> tuple[str, str]:
    """("restore", why) when undoing these by counting Ctrl+Z is unsafe and a snapshot can replace it, else ("step", note)."""
    oldest, newest = entry_of(entries[-1]), entry_of(entries[0])
    inexact = any(entry_of(e).inexact for e in entries)
    edited = newest.fp_after is not None and cur_fp != newest.fp_after
    snap = oldest.snapshot_id and _snapshot_mod() is not None
    if snap and inexact:
        return "restore", "I was not sure how many Premiere steps that took"
    if snap and edited:
        return "restore", "the timeline was edited since, and stepping undo could have removed your own edits"
    if edited:
        return "step-edited", ""
    return "step", "inexact" if inexact else ""


# ---------------------------------------------------------------- an op's own way back (speed, markers)

def _drop_entry(e) -> None:
    """Forget one history entry (matched by its time stamp)."""
    with _LOCK:
        HISTORY.items = [x for x in HISTORY.items if x[2] != e[2]]


def _forget_older_steps(e) -> None:
    """Drop the history entries older than `e` that are undone by counting Premiere steps (they would now hit the inverse's steps)."""
    with _LOCK:
        HISTORY.items = [x for x in HISTORY.items if x[2] >= e[2] or entry_of(x).inverse]


def _undo_speed(ctx, inv: dict) -> str:
    """Put each clip back to the speed and length it had before the op (read from the entry, so it survives a restart), then
    read the timeline back to prove it."""
    from . import speed as _speed
    tl = ctx.timeline(fresh=True)
    if inv.get("sequence") and tl.get("id") and inv["sequence"] != tl.get("id"):
        raise SkillError(f"The active sequence is not the one I changed the speed in. Switch back to it first; nothing was changed.")
    idx = _speed._index(tl)
    todo = []
    for c in inv.get("clips", []):
        cur = idx.get((c["trackType"], c["trackIndex"], c["clipIndex"]))
        if cur is None or (c.get("name") and cur.get("name") != c["name"]):
            raise SkillError(f"The timeline changed since I set the speed ('{c.get('name') or 'a clip'}' is not where it was), so I did not "
                             "touch it. Fix the speed by hand or say 'reset the speed'.")
        todo.append((c, cur))
    for c, cur in sorted(todo, key=lambda x: -x[1]["start"]):   # last clip first: earlier ones cannot shift the ones still to do
        r = ctx.pp("nimbusSpeedApply", {
            "itemsJson": json.dumps([{"nodeId": "", "trackType": c["trackType"], "trackIndex": c["trackIndex"], "clipIndex": c["clipIndex"],
                                      "start": cur["start"], "name": cur.get("name", "")}]),
            "mode": "set", "speed": c["speed"], "reverse": "on" if c.get("reversed") else "off", "pitch": True, "ripple": True,
            "linked": False, "force": False}, timeout=60)
        ctx.steps += int(r.get("mutations") or 0)
        bad = [x for x in r.get("results", []) if not x.get("ok")]
        if bad:
            raise SkillError(f"Premiere would not put '{c.get('name')}' back: {bad[0].get('error') or 'no reason given'}.")
    tl2 = ctx.timeline(fresh=True)
    idx2 = _speed._index(tl2)
    tol = max(0.5 / ctx.fps, 0.02)
    off = []
    for c, _cur in todo:
        now = idx2.get((c["trackType"], c["trackIndex"], c["clipIndex"]))
        if now is None or abs(_speed._dur(now) - c["duration"]) > tol or abs(float(now.get("speed") or 1) - c["speed"]) > 0.001:
            off.append(c.get("name") or "clip")
    if off:
        raise SkillError("I tried to put the speed back but " + ", ".join(f"'{n}'" for n in sorted(set(off))[:4]) +
                         " did not come out as before: check the timeline.")
    names = ", ".join(sorted({f"'{c.get('name')}'" for c, _ in todo}))
    return f"put the speed of {names} back to {_speed.pct_text(todo[0][0]['speed'])} ({_speed.fmt(todo[0][0]['duration'])})"


def _undo_markers(ctx, inv: dict) -> str:
    d = ctx.pp("nimbusMarkersList", {})
    rows = d.get("markers", [])
    tol = max(0.01, 1.1 / float(d.get("fps") or ctx.fps))
    picked = []
    for want in inv.get("items", []):
        hit = [m for m in rows if abs(float(m["start"]) - float(want["time"])) <= tol and (m.get("name") or "") == (want.get("name") or "")
               and all(m["index"] != p["index"] for p in picked)]
        if not hit:
            raise SkillError("That marker is no longer where I put it, so I did not remove anything.")
        picked.append(hit[-1])
    r = ctx.pp("nimbusMarkersEdit", {"targets": [{"index": m["index"], "start": m["start"]} for m in picked], "remove": True})
    if not r.get("verified") or r.get("removed") != len(picked):
        raise SkillError("Premiere did not remove the marker; nothing else was touched.")
    ctx.steps += 0
    return f"removed {len(picked)} marker{'s' if len(picked) != 1 else ''}"


_INVERSES = {"speed": _undo_speed, "markers": _undo_markers}


def _undo_with_inverses(ctx, entries: list) -> str:
    """Newest first. Each op with its own inverse is taken back by that inverse and nothing else; runs of ops without one go
    back by Premiere's undo, exactly their own step count. One Nimbus op is never undone by another op's steps."""
    said, pending = [], []

    def flush():
        if pending:
            said.append(_undo_step_entries(ctx, list(pending)))
            pending.clear()

    stopped = None
    forgot = False
    for n, e in enumerate(entries):
        inv = e.inverse
        if not inv:
            if stopped is not None:
                break
            pending.append(e)
            continue
        flush()
        fn = _INVERSES.get(inv.get("kind"))
        if fn is None:
            raise SkillError(f"I do not know how to take back '{e[0]}'.")
        before_steps = ctx.steps
        text = fn(ctx, inv)
        _drop_entry(e)
        if ctx.steps > before_steps:
            _forget_older_steps(e)      # the inverse put its own steps on Premiere's undo stack: older step counts no longer line up
            forgot = True
        ctx.stale()
        said.append(f"Undid '{e[0]}': {text}.")
        stopped = e      # Premiere's own undo stack still holds what that op did, so older steps are not safe to count back
    if stopped is not None and not forgot and any(not x.inverse for x in entries[entries.index(stopped) + 1:]):
        said.append("Say undo again for the earlier change.")
    flush()
    if forgot:
        said.append("Edits made before that cannot be counted back safely any more, so use Premiere's own undo for them.")
    return " ".join(said)


def _undo_entries(ctx, entries: list) -> str:
    entries = [entry_of(e) for e in entries]
    if any(e.inverse for e in entries):
        return _undo_with_inverses(ctx, entries)
    return _undo_step_entries(ctx, entries)


def _undo_step_entries(ctx, entries: list) -> str:
    entries = [entry_of(e) for e in entries]
    total = sum(e[1] for e in entries)
    tl = ctx.timeline(fresh=True)            # round trip 1: what is there right now
    mode, why = _plan_mode(entries, fingerprint(tl))
    if mode == "restore":
        return _restore_entries(ctx, entries, tl, why)
    if mode == "step-edited" and not ctx.approved:
        raise SkillError("The timeline was edited outside Nimbus since my last change and I have no snapshot to restore, so "
                         "undoing could also remove your own edits. I did not undo anything; use plain 'undo' to step back yourself.")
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
        undone = list(reversed(full)) + ([entry_of(partial).with_steps(partial_done)] if partial else [])
        _REDO.append({"entries": undone, "ts": stamp()})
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
    if why == "inexact":
        out += " The step count was an estimate, so double-check the timeline."
    if before and after:
        if fingerprint(before) != fingerprint(after):
            out += f" Checked: {describe_change(before, after)}."
        else:
            out += " I could not confirm it: the clips on the timeline look identical before and after (it may have been a non-clip change like a marker or effect setting)."
    else:
        out += " I could not read the timeline back to confirm."
    return out


def _restore_entries(ctx, entries: list, tl: dict, why: str) -> str:
    """Take the entries back by restoring the snapshot made before the oldest one (no Ctrl+Z counting)."""
    snap_mod = _snapshot_mod()
    _check_seq(tl)
    sid = entries[-1].snapshot_id
    redo_id = None
    try:                                   # keep the current state so 'redo' can come back to it
        redo_id = snap_mod.ensure(ctx, "Before undo")
    except Exception:
        redo_id = None
    try:
        snap_mod.restore(ctx, sid)
    except SkillError:
        raise
    except Exception as e:
        raise SkillError(f"I could not restore the snapshot ({e}); nothing was changed.") from e
    with _LOCK:
        HISTORY.items = HISTORY.items[:max(0, len(HISTORY.items) - len(entries))]
        _REDO.append({"entries": list(reversed(entries)), "ts": time.time(), "snapshot": redo_id})
    ctx.stale()
    after = None
    try:
        after = ctx.timeline(fresh=True)
        remember(after, "")
    except Exception:
        pass
    names = ", ".join(f"'{e[0]}'" for e in entries)
    out = f"Restored the snapshot from before {names} instead of stepping undo, because {why}."
    out += " Anything you edited by hand after that point is not in it." if "edited" in why else ""
    if after is not None:
        out += f" Checked: {describe_change(tl, after)}."
    else:
        out += " I could not read the timeline back to confirm."
    return out


def undo_ops(ctx, scope: str = "last", count: int = 1) -> str:
    """Take back Nimbus's own operations (see plan_undo for scopes). Returns what happened, verified."""
    with _LOCK:
        entries = plan_undo(list(HISTORY.items), scope, count)
    if not entries:
        raise SkillError("Nothing to undo: I have not changed anything yet this session. Plain 'undo' steps Premiere back one action.")
    return _undo_entries(ctx, entries)


def match_label(items: list, query: str) -> int | None:
    """Index in items of the history label that best fits `query` (fuzzy), newest wins ties; None when nothing fits."""
    q = re.sub(r"\s+", " ", query.strip().lower()).strip(" .!?")
    q = re.sub(r"^(?:the|my|that|your)\s+", "", q)
    q = re.sub(r"\s+(?:edit|change|step|operation|move)$", "", q)
    best, best_i = 0.0, None
    for i, e in enumerate(items):
        lab = str(e[0]).lower()
        score = difflib.SequenceMatcher(None, q, lab).ratio()
        if q and (q in lab or lab in q):
            score = max(score, 0.85)
        elif q and set(q.split()) & set(lab.split()):
            score = max(score, 0.55 * len(set(q.split()) & set(lab.split())) / max(len(set(q.split())), 1) + 0.3)
        if score >= best and score >= 0.6:
            best, best_i = score, i
    return best_i


def undo_to(ctx, label: str) -> str:
    """'go back to before the <label>': take back that operation and everything after it."""
    with _LOCK:
        items = list(HISTORY.items)
    i = match_label(items, label)
    if i is None:
        have = ", ".join(f"'{e[0]}'" for e in reversed(items[-5:])) or "nothing yet"
        raise SkillError(f"I could not find a change of mine that matches '{label}'. Recent ones: {have}.")
    return _undo_entries(ctx, list(reversed(items[i:])))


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
    if batch.get("snapshot"):
        return _redo_snapshot(ctx, batch)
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
                back.append(entry_of(e).with_steps(left))
                rest.append(entry_of(e).with_steps(e[1] - left))
                left = 0
            else:
                rest.append(e)
        for e in back:
            HISTORY.push(e[0], e[1], snapshot_id=getattr(e, "snapshot_id", None))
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


def _redo_snapshot(ctx, batch: dict) -> str:
    snap_mod = _snapshot_mod()
    if snap_mod is None:
        raise SkillError("Snapshots are not available, so I cannot redo that.")
    try:
        snap_mod.restore(ctx, batch["snapshot"])
    except SkillError:
        raise
    except Exception as e:
        raise SkillError(f"I could not restore the state from before the undo ({e}); nothing was changed.") from e
    with _LOCK:
        if batch in _REDO:
            _REDO.remove(batch)
        for e in batch["entries"]:
            HISTORY.push(e[0], e[1], snapshot_id=getattr(e, "snapshot_id", None), ts=None)
        _MINE.update(it[2] for it in HISTORY.items[-len(batch["entries"]):])
    ctx.stale()
    try:
        remember(ctx.timeline(fresh=True), "")
    except Exception:
        pass
    return "Redid " + ", ".join(f"'{e[0]}'" for e in batch["entries"]) + " by restoring the state from just before the undo."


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


@command("undo_to", r"(?:go|take (?:it|that|this)|put (?:it|that|this)) back to (?:before|prior to) (?:the |my |that |your )?(?P<label>.+)",
         r"(?:revert|roll back|rewind) to (?:before|prior to) (?:the |my |that |your )?(?P<label>.+)",
         examples=["go back to before the fade out", "roll back to before the zoom"])
def undo_to_cmd(ctx, label):
    return undo_to(ctx, label)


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
      {"scope": "last|recent|count|to", "count": "number of changes when scope=count",
       "label": "scope=to: take back the change whose label matches this, and everything after it"},
      keywords=["undo", "revert", "take back", "rollback", "undo everything"])
def undo_revert_tool(ctx, scope="last", count=1, label=""):
    if scope == "to" or (label and scope == "last"):
        return undo_to(ctx, str(label))
    if scope not in ("last", "recent", "count"):
        raise SkillError("scope must be last, recent, count or to")
    return undo_ops(ctx, scope, int(num(count, 1) or 1))


@tool("undo_redo", "Redo the changes the last Nimbus undo took away (verified).", {}, keywords=["redo", "put back", "restore"])
def undo_redo_tool(ctx):
    return redo_ops(ctx)


@tool("undo_history", "List what Nimbus changed in the timeline this session (newest first) and what can be redone.", {},
      keywords=["history", "what did you do", "changes", "log"])
def undo_history_tool(ctx):
    return history_ops()
