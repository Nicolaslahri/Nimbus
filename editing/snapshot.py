"""Snapshot safety: a cheap copy of the active sequence before Nimbus changes it, and a way back that never deletes anything.

Replaces undo-step counting as the safety net. Context.group() calls ensure() on entry; ensure() clones the active sequence
into the project bin "Nimbus Snapshots" with ONE bridge call (nimbusSnapshotTake in host/nimbus/snapshot.jsx), skipped when the
timeline has not changed since the last snapshot (editing.undo.fingerprint). Bulk operations (bulk=True) also save the project
and copy the .prproj to "<project folder>/Nimbus Backups/<name>_<YYYYMMDD-HHMMSS>.prproj".

Restore makes a copy of a snapshot the live sequence under the original name: the current sequence is renamed
"<name> (before restore <time>)" and kept, and the snapshot itself stays (so it can be restored again). Prune only moves old snapshots into "Nimbus Snapshots/Old". Deleting snapshot sequences is
a separate command and asks first.

The index (id, sequence id, name, label, time, fingerprint) lives in ~/.nimbus/snapshots.json, so dedupe survives a restart.
Premiere is the truth about what exists: list/restore read the project, the index only adds timing and fingerprints.
Unverified Premiere calls (Sequence.projectItem, ProjectItem.moveBin on a sequence, File.copy over a network path) are listed
by nimbusSnapshotProbe and exercised by tools/smoke_checks/pr_snapshot.py."""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
import tempfile
import threading
import time

from .core import NeedsApproval, SkillError, command, tool
from .undo import fingerprint

log = logging.getLogger("nimbus.snapshot")

KEEP_DEFAULT = 20          # snapshots kept per sequence before older ones move to "Nimbus Snapshots/Old"
INDEX_MAX = 500
_LOCK = threading.RLock()
_MEM: dict = {"path": None, "mtime": None, "entries": []}


# ================================================================ pure logic

def index_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".nimbus", "snapshots.json")


def backup_path(project_path: str, stamp: str) -> str:
    """'<project folder>/Nimbus Backups/<name>_<stamp>.prproj', keeping the separator the project path uses (same algorithm
    as _snapBackupPath in snapshot.jsx; no OS path functions so a Windows path computes the same everywhere)."""
    p = str(project_path or "")
    cut = max(p.rfind("/"), p.rfind("\\"))
    sep = p[cut] if cut >= 0 else "/"
    folder = p[:cut] if cut >= 0 else ""
    base = re.sub(r"\.prproj$", "", p[cut + 1:] if cut >= 0 else p, flags=re.I) or "project"
    return (folder + sep if folder else "") + "Nimbus Backups" + sep + f"{base}_{stamp}.prproj"


def clean_label(label, limit: int = 60) -> str:
    s = re.sub(r"[\r\n\t|]+", " ", str(label or ""))
    s = re.sub(r"\s{2,}", " ", s).strip()
    return (s[:limit].rstrip() or "snapshot")


_STOP = {"the", "a", "an", "to", "of", "that", "this", "my", "before", "after", "snapshot", "snapshots", "called", "named", "back", "go"}


def _stem(w: str) -> str:
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > len(suf) + 2 and w.endswith(suf):
            return w[:-len(suf)]
    return w


def _tokens(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z0-9]+", str(text).lower()) if w not in _STOP]


def score_label(query: str, label: str) -> float:
    q, lab = _tokens(query), _tokens(label)
    if not q:
        return 0.0
    hit = sum(1 for w in q if w in lab or any(difflib.SequenceMatcher(None, w, x).ratio() > 0.85 for x in lab))
    return hit / len(q) * 0.8 + difflib.SequenceMatcher(None, " ".join(q), " ".join(lab)).ratio() * 0.2


def pick_by_label(rows: list[dict], query: str, threshold: float = 0.45) -> dict | None:
    """Fuzzy 'before the silence cut' -> the snapshot labelled like that; ties go to the newest (rows are newest first)."""
    best, best_s = None, 0.0
    for r in rows:
        s = score_label(query, r.get("label", ""))
        if s > best_s + 1e-9:
            best, best_s = r, s
    return best if best is not None and best_s >= threshold else None


def ago(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    if s < 5:
        return "just now"
    if s < 90:
        return f"{s} s ago"
    if s < 5400:
        return f"{round(s / 60)} min ago"
    if s < 172800:
        return f"{round(s / 3600)} h ago"
    return f"{round(s / 86400)} days ago"


# ================================================================ the index (~/.nimbus/snapshots.json)

def _load() -> list[dict]:
    path = index_path()
    with _LOCK:
        try:
            mtime = os.stat(path).st_mtime_ns
        except OSError:
            _MEM.update(path=path, mtime=None, entries=[])
            return _MEM["entries"]
        if _MEM["path"] == path and _MEM["mtime"] == mtime:
            return _MEM["entries"]
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            entries = [e for e in data.get("snapshots", []) if isinstance(e, dict) and e.get("id")]
        except (OSError, ValueError, AttributeError) as e:
            log.warning("snapshot index unreadable (%s); starting empty", e)
            entries = []
        _MEM.update(path=path, mtime=mtime, entries=entries)
        return entries


def _save(entries: list[dict]) -> None:
    path = index_path()
    with _LOCK:
        entries = entries[-INDEX_MAX:]
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "snapshots": entries}, f, indent=1)
            os.replace(tmp, path)
            _MEM.update(path=path, mtime=os.stat(path).st_mtime_ns, entries=entries)
        except OSError as e:
            log.warning("could not save snapshot index: %s", e)
            _MEM.update(path=path, mtime=None, entries=entries)


def _newest_for(entries: list[dict], sequence_id: str) -> dict | None:
    for e in reversed(entries):
        if e.get("sequence_id") == sequence_id and not e.get("gone"):
            return e
    return None


# ================================================================ the bridge side

def ensure(ctx, label: str, bulk: bool = False, force: bool = False) -> str | None:
    """Snapshot the active sequence before a change. Returns the snapshot's sequence id (the existing one when the timeline is
    unchanged since the last snapshot), or None when it could not be made. Never raises: a failed safety copy must not block the edit
    (it is logged, and the caller carries on)."""
    try:
        tl = ctx.timeline()
        seq_id = str(tl.get("id") or tl.get("name") or "")
        fp = fingerprint(tl)
        with _LOCK:
            last = _newest_for(_load(), seq_id)
        if last and last.get("fingerprint") == fp and not force and not (bulk and not last.get("backup")):
            return last["id"]
        r = ctx.pp("nimbusSnapshotTake", {"label": clean_label(label), "bulk": bool(bulk), "keep": KEEP_DEFAULT}, timeout=60)
        entry = {"id": r["id"], "sequence_id": seq_id, "name": r.get("name"), "label": r.get("label") or clean_label(label),
                 "time": time.time(), "fingerprint": fp, "project": r.get("projectPath", ""), "sequence": r.get("origName") or tl.get("name"),
                 "clips": r.get("clips"), "backup": (r.get("backup") or {}).get("path") or ""}
        pruned = set(r.get("pruned") or [])
        with _LOCK:
            entries = [e for e in _load() if e.get("id") != entry["id"]]
            for e in entries:
                if e.get("id") in pruned:
                    e["archived"] = True
            entries.append(entry)
            _save(entries)
        if r.get("problems"):
            log.info("snapshot %s: %s", r.get("name"), "; ".join(map(str, r["problems"])))
        bk = r.get("backup")
        if bk and not bk.get("ok"):
            log.warning("project backup copy failed (snapshot still made): %s", bk.get("error"))
            ctx.progress("Snapshot made, but the project backup copy failed: " + str(bk.get("error")))
        return entry["id"]
    except Exception as e:  # noqa: BLE001 - a snapshot problem never blocks the edit
        log.warning("snapshot skipped: %s", e)
        return None


def discard(ctx, snapshot_id: str) -> bool:
    """Delete one snapshot sequence (and the 'Nimbus Snapshots' bin once it is empty) after the edit it guarded succeeded.
    Only ever a Nimbus snapshot (the host refuses any other sequence). True when it is gone."""
    r = ctx.pp("nimbusSnapshotDelete", {"idsJson": json.dumps([snapshot_id]), "dropEmptyBin": True}, timeout=30)
    gone = snapshot_id in set(r.get("deleted") or [])
    if gone:
        with _LOCK:
            _save([e for e in _load() if e.get("id") != snapshot_id])
    return gone


def list_snapshots(ctx, include_archived: bool = False) -> list[dict]:
    """Snapshots in the open project, newest first: [{id, name, label, time, when, sequence, clips, archived}]."""
    r = ctx.pp("nimbusSnapshotList", {})
    rows = r.get("snapshots", [])
    with _LOCK:
        entries = _load()
        by_id = {e["id"]: e for e in entries}
        live = {x["id"] for x in rows}
        project = r.get("projectPath") or ""
        kept = [e for e in entries if e["id"] in live or (e.get("project") and project and e.get("project") != project)]
        if len(kept) != len(entries):
            _save(kept)
    out = []
    for x in rows:
        e = by_id.get(x["id"], {})
        out.append({"id": x["id"], "name": x["name"], "label": x["label"], "sequence": x.get("origName"), "clips": x.get("clips"),
                    "archived": bool(x.get("archived")), "time": e.get("time") or 0.0, "order": x.get("order", 0), "hms": x.get("time"),
                    "fingerprint": e.get("fingerprint")})
    out.sort(key=lambda s: (s["time"], s["order"]), reverse=True)
    now = time.time()
    for s in out:
        s["when"] = ago(now - s["time"]) if s["time"] else f"at {s['hms'][:2]}:{s['hms'][2:4]}:{s['hms'][4:]}" if s.get("hms") else "earlier"
    return out if include_archived else [s for s in out if not s["archived"]]


def restore(ctx, snapshot_id: str | None = None, label: str | None = None) -> str:
    """Make a snapshot the live sequence (newest when no id/label). The current sequence is kept, renamed '(before restore <time>)'."""
    rows = list_snapshots(ctx, include_archived=True)
    live_rows = [s for s in rows if not s["archived"]] or rows
    if not rows:
        raise SkillError("there are no snapshots in this project yet")
    if snapshot_id:
        pick = next((s for s in rows if s["id"] == snapshot_id), None)
        if not pick:
            raise SkillError("that snapshot is not in the open project any more")
    elif label:
        pick = pick_by_label(live_rows, label) or pick_by_label(rows, label)
        if not pick:
            raise SkillError(f"no snapshot labelled like '{label}'. Snapshots: " + ", ".join(f"'{s['label']}'" for s in live_rows[:6]))
    else:
        pick = live_rows[0]
    tl = ctx.timeline()
    r = ctx.pp("nimbusSnapshotRestore", {"id": pick["id"], "originalId": str(tl.get("id") or "")}, timeout=60)
    ctx.stale()
    note = f" ({'; '.join(map(str, r['problems']))})" if r.get("problems") else ""
    prev = r.get("previousName")
    return (f"Restored snapshot '{pick['label']}' ({pick['when']}): {r.get('clips', '?')} clips, verified as the active sequence."
            + (f" Your version from before is kept as '{prev}'." if prev else "") + note)


def prune(ctx, keep: int = KEEP_DEFAULT) -> str:
    r = ctx.pp("nimbusSnapshotPrune", {"keep": max(0, int(keep))})
    n = int(r.get("count", 0))
    if n:
        with _LOCK:
            moved = set(r.get("moved") or [])
            entries = _load()
            for e in entries:
                if e.get("id") in moved:
                    e["archived"] = True
            _save(entries)
    return (f"Moved {n} old snapshot{'s' if n != 1 else ''} into 'Nimbus Snapshots/Old' (kept the newest {keep} per sequence). Nothing was deleted."
            if n else f"Nothing to clean up: no sequence has more than {keep} snapshots.")


def delete_all(ctx) -> str:
    rows = list_snapshots(ctx, include_archived=True)
    if not rows:
        return "There are no snapshots to delete."
    if not ctx.approved:
        raise NeedsApproval(f"Delete all {len(rows)} snapshot sequences from this project?",
                            ["Only the snapshot copies go; your real sequences and media stay.", "This cannot be undone."])
    r = ctx.pp("nimbusSnapshotDelete", {"idsJson": json.dumps([s["id"] for s in rows])})
    gone = set(r.get("deleted") or [])
    with _LOCK:
        _save([e for e in _load() if e.get("id") not in gone])
    return f"Deleted {len(gone)} snapshot sequence{'s' if len(gone) != 1 else ''}." + (f" {len(r.get('skipped') or [])} could not be deleted." if r.get("skipped") else "")


# ================================================================ commands and tools

def _take_text(ctx, label: str, bulk: bool) -> str:
    sid = ensure(ctx, label, bulk=bulk, force=True)
    if not sid:
        raise SkillError("could not make a snapshot (Premiere refused the sequence clone); nothing was changed")
    return f"Snapshot '{clean_label(label)}' saved in the 'Nimbus Snapshots' bin." + (" Project saved and backed up too." if bulk else "")


def _list_text(ctx) -> str:
    rows = list_snapshots(ctx)
    if not rows:
        return "No snapshots in this project yet."
    return f"{len(rows)} snapshot{'s' if len(rows) != 1 else ''}, newest first: " + "; ".join(f"'{s['label']}' ({s['when']}, {s['clips']} clips)" for s in rows[:8]) + ("..." if len(rows) > 8 else "")


@command("snapshot_take", r"(?:take|make|save|create) (?:a |another )?snapshot(?: of (?:this|the (?:timeline|sequence|edit)|it))?",
         r"snapshot (?:this|it|the (?:timeline|sequence|edit))",
         examples=["take a snapshot", "take a snapshot of the timeline", "snapshot this"])
def snapshot_take_cmd(ctx):
    return _take_text(ctx, "manual", False)


@command("snapshot_take_labelled", r"(?:snapshot|save a snapshot of) (?:this|it|the (?:timeline|sequence|edit)) as (?P<label>.+)",
         r"(?:take|make|save) a snapshot (?:called|named|as) (?P<label>.+)", examples=["snapshot this as rough cut", "take a snapshot called before color"])
def snapshot_take_labelled_cmd(ctx, label):
    return _take_text(ctx, label, False)


@command("snapshot_take_full", r"(?:take|make) a (?:full|backup) snapshot", r"snapshot (?:this )?(?:and|with) (?:a )?(?:project )?backup",
         examples=["take a full snapshot", "snapshot and backup"])
def snapshot_take_full_cmd(ctx):
    return _take_text(ctx, "manual full", True)


@command("snapshot_restore", r"restore (?:the )?(?:last|latest|newest|previous|most recent) snapshot", r"restore (?:a |the )?snapshot",
         r"(?:go back to|revert to|roll back to) (?:the )?(?:last|latest) snapshot",
         examples=["restore the last snapshot", "restore snapshot", "roll back to the latest snapshot"])
def snapshot_restore_cmd(ctx):
    return restore(ctx)


# "go back to before the silence cut" belongs to undo.undo_to (it reads Nimbus's own history, which maps to snapshots when it has them).
@command("snapshot_restore_label", r"restore (?:the )?snapshot (?:called |named |from |of )?(?:before )?(?:the )?(?P<label>.+)",
         r"(?:go|roll) back to (?:the )?snapshot (?:called |named |from |of )?(?:before )?(?:the )?(?P<label>.+)",
         examples=["restore snapshot rough cut", "restore the snapshot before the silence cut", "go back to the snapshot called fade out"])
def snapshot_restore_label_cmd(ctx, label):
    return restore(ctx, label=label)


@command("snapshot_list", r"(?:list|show) (?:my |the |all )?snapshots", r"what snapshots (?:do i have|are there)",
         examples=["list snapshots", "show my snapshots"])
def snapshot_list_cmd(ctx):
    return _list_text(ctx)


@command("snapshot_prune", r"clean up (?:the |my )?(?:old )?snapshots", r"(?:tidy|prune) (?:the |my )?(?:old )?snapshots",
         examples=["clean up old snapshots", "prune snapshots"])
def snapshot_prune_cmd(ctx):
    return prune(ctx)


@command("snapshot_delete_all", r"delete (?:all|every) (?:the |my )?snapshots?", examples=["delete all snapshots"])
def snapshot_delete_all_cmd(ctx):
    return delete_all(ctx)


@tool("snapshot_take", "Save a snapshot (a safety copy of the active sequence in the 'Nimbus Snapshots' bin) you can restore later. "
      "backup=true also saves the project and copies the .prproj into 'Nimbus Backups'.",
      {"label": "text, what this snapshot is for", "backup": "bool, also copy the project file (default false)"},
      keywords=["snapshot", "safety copy", "checkpoint", "backup", "save version"])
def snapshot_take_tool(ctx, label="manual", backup=False):
    return _take_text(ctx, label, bool(backup))


@tool("snapshot_restore", "Restore a snapshot as the live sequence (newest when none named). The current version is kept as "
      "'<name> (before restore <time>)'; nothing is deleted. label matches fuzzily ('silence cut').",
      {"snapshot_id": "sequence id from snapshot_list (optional)", "label": "text, part of the snapshot label (optional)"},
      keywords=["restore", "go back", "revert", "roll back", "undo everything", "snapshot"])
def snapshot_restore_tool(ctx, snapshot_id=None, label=None):
    return restore(ctx, snapshot_id=snapshot_id, label=label)


@tool("snapshot_list", "List the snapshots in this project, newest first.", {}, keywords=["snapshots", "checkpoints", "versions", "history"])
def snapshot_list_tool(ctx):
    return {"snapshots": [{k: s[k] for k in ("id", "label", "when", "sequence", "clips")} for s in list_snapshots(ctx)], "text": _list_text(ctx)}


@tool("snapshot_prune", "Move snapshots beyond the newest N per sequence into 'Nimbus Snapshots/Old'. Never deletes.",
      {"keep": "number, snapshots to keep per sequence (default 20)"}, keywords=["clean up snapshots", "old snapshots", "tidy"])
def snapshot_prune_tool(ctx, keep=KEEP_DEFAULT):
    return prune(ctx, int(keep))


@tool("snapshot_delete_all", "Delete every snapshot sequence in the project (asks the user first). Real sequences and media are untouched.",
      {}, keywords=["delete snapshots", "remove snapshots"])
def snapshot_delete_all_tool(ctx):
    return delete_all(ctx)
