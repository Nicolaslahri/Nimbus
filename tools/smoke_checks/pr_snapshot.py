"""Real-app smoke checks for editing/snapshot.py (Premiere). Run through tools/editing_smoke.py on the machine with Premiere.
Mutating checks run on the scratch sequence "Nimbus Smoke" the runner creates. Each check names the UNVERIFIED API call it settles."""
APP = "premiere"


def _clips(tl):
    return sum(len(t.get("clips", [])) for k in ("video", "audio") for t in (tl.get("tracks") or {}).get(k, []))


def _names(call):
    return [s["name"] for s in call("nimbusSequencesList")["sequences"]]


def api_surface(call):
    p = call("nimbusSnapshotProbe")
    must = ["sequenceClone", "openSequence", "rootCreateBin"]
    missing = [k for k in must if not p.get(k)]
    assert not missing, f"Premiere lacks {missing}: snapshots cannot work here ({p})"
    soft = [k for k in ("sequenceProjectItem", "itemMoveBin", "itemParent", "projectSave", "fileCopy", "setPlayerPosition") if not p.get(k)]
    return "ok" + (f"; UNVERIFIED calls missing: {soft} (snapshots still made, but binning/backup may degrade)" if soft else "; every call present")


def take(call):
    tl = call("nimbusTimeline")
    n = _clips(tl)
    r = call("nimbusSnapshotTake", {"label": "smoke take", "bulk": False, "keep": 20}, 60)
    assert r["name"].startswith("SNAP ") and r["name"].endswith("| " + tl["name"]), r["name"]
    assert r["clips"] == n, f"snapshot has {r['clips']} clips, sequence has {n}"
    assert r["inBin"], f"snapshot not moved into the Nimbus Snapshots bin: {r.get('problems')} (Sequence.projectItem.moveBin UNVERIFIED)"
    after = call("nimbusTimeline")
    assert after["id"] == tl["id"], "the original sequence is no longer the active one"
    assert abs(after["playhead"] - tl["playhead"]) < 0.05, f"playhead moved {tl['playhead']} -> {after['playhead']}"
    return f"{n} clips cloned in {r['ms']} ms (host side), bin ok, original still active, playhead kept"


def take_bulk(call):
    r = call("nimbusSnapshotTake", {"label": "smoke bulk", "bulk": True, "keep": 20}, 120)
    b = r.get("backup") or {}
    assert b.get("ok"), f"project backup failed: {b.get('error')} (app.project.save + File.copy; UNVERIFIED on network paths)"
    return f"snapshot + backup copy at {b['path']} ({r['ms']} ms host side)"


def list_rows(call):
    call("nimbusSnapshotTake", {"label": "smoke list", "bulk": False, "keep": 20}, 60)
    rows = call("nimbusSnapshotList")["snapshots"]
    assert any(r["label"] == "smoke list" for r in rows), "the snapshot just taken is not listed"
    return f"{len(rows)} snapshot sequences listed"


def restore(call):
    tl = call("nimbusTimeline")
    n = _clips(tl)
    snap = call("nimbusSnapshotTake", {"label": "smoke restore", "bulk": False, "keep": 20}, 60)
    seqs_before = len(_names(call))
    r = call("nimbusSnapshotRestore", {"id": snap["id"], "originalId": tl["id"]}, 60)
    assert r["verified"], r
    live = call("nimbusTimeline")
    assert live["name"] == tl["name"], f"restored sequence is named {live['name']!r}, expected {tl['name']!r}"
    assert _clips(live) == n, f"clip count {_clips(live)} after restore, expected {n}"
    names = _names(call)
    assert len(names) == seqs_before + 1, f"{seqs_before} sequences before, {len(names)} after (expected one added, none deleted)"
    assert any("(before restore" in x for x in names), "the previous sequence was not kept as '(before restore ...)'"
    return f"restored {n} clips as the active sequence; previous kept as {r['previousName']!r}; snapshot still listed"


def prune(call):
    for i in range(3):
        call("nimbusSnapshotTake", {"label": f"smoke prune {i}", "bulk": False, "keep": 20}, 60)
    total = len(_names(call))
    r = call("nimbusSnapshotPrune", {"keep": 1})
    assert r["deleted"] == 0 and len(_names(call)) == total, "prune must never delete sequences"
    assert r["count"] >= 2, f"expected at least 2 snapshots moved to Nimbus Snapshots/Old, got {r['count']}"
    return f"{r['count']} snapshots moved to Old, none deleted"


CHECKS = [
    ("snapshot api surface", api_surface, {"mutates": False, "needs": ["open_sequence"]}),
    ("snapshot take", take, {"mutates": True, "needs": ["open_sequence"]}),
    ("snapshot take + project backup", take_bulk, {"mutates": True, "needs": ["open_sequence"]}),
    ("snapshot list", list_rows, {"mutates": True, "needs": ["open_sequence"]}),
    ("snapshot restore keeps clip count", restore, {"mutates": True, "needs": ["open_sequence"]}),
    ("snapshot prune moves, never deletes", prune, {"mutates": True, "needs": ["open_sequence"]}),
]
