"""Real-app checks for the undo/grouping skill (P06). Run by tools/editing_smoke.py against live Premiere on the scratch
sequence "Nimbus Smoke". Imports nothing from tools/. Every call form here that Adobe does not document is marked UNVERIFIED."""
import json

APP = "premiere"


def _tl(call):
    return call("nimbusTimeline", {})


def _marker_count(call):
    r = call("getSequenceMarkers", {})
    if isinstance(r, str):
        r = json.loads(r)
    if isinstance(r, dict):
        for k in ("markers", "count", "numMarkers"):
            if k in r:
                v = r[k]
                return len(v) if isinstance(v, list) else int(v)
    return len(r) if isinstance(r, list) else -1


def _delete_marker(call, name):
    """Markers are listed by time, so the one we added is not necessarily the last: find it by name."""
    r = call("getSequenceMarkers", {})
    r = json.loads(r) if isinstance(r, str) else r
    for m in (r.get("markers") or []):
        if m.get("name") == name:
            call("deleteSequenceMarker", {"markerIndex": m["index"]})
            return


def _layout(call):
    """Clip layout only: selection/targeting change on their own after undo/redo, so they are not part of the comparison."""
    tl = _tl(call)
    return json.dumps([[(c["name"], c["start"], c["end"], c["inPoint"], c["enabled"], c.get("speed", 1)) for c in t["clips"]]
                       for k in ("video", "audio") for t in tl["tracks"][k]], sort_keys=True)


def undo_state_fields(call):
    """nimbusUndoRun reports per-step measured state (steps/changedSteps/dirty*), UNVERIFIED: app.project.dirty."""
    call("addSequenceMarker", {"paramsJson": json.dumps({"time": 1.0, "name": "nimbus undo probe"})})
    r = call("nimbusUndoRun", {"direction": "undo", "count": 1})
    for k in ("done", "steps", "changedSteps", "dirtyBefore", "dirtyAfter", "before", "after", "project"):
        assert k in r, f"missing {k} in {sorted(r)}"
    assert r["done"] == 1, f"undo did not step: {r}"
    call("nimbusUndoRun", {"direction": "redo", "count": 1})
    call("nimbusUndoRun", {"direction": "undo", "count": 1})      # leave the scratch sequence as found (no probe marker)
    return f"changedSteps={r['changedSteps']} dirty {r['dirtyBefore']}->{r['dirtyAfter']} (null = app.project.dirty absent on this build)"


def marker_undo_steps_measured(call):
    """How many undo entries does one addSequenceMarker really make? Nimbus assumed 1 (UNVERIFIED); a group whose estimate
    disagrees is restored from its snapshot instead of counted."""
    before = _marker_count(call)
    call("addSequenceMarker", {"paramsJson": json.dumps({"time": 2.0, "name": "nimbus undo count"})})
    assert _marker_count(call) == before + 1, "marker was not added"
    r = call("nimbusUndoRun", {"direction": "undo", "count": 1})
    after = _marker_count(call)
    call("nimbusUndoRun", {"direction": "redo", "count": r["done"]})
    _delete_marker(call, "nimbus undo count")
    assert r["done"] == 1
    assert after == before, f"undo reported done=1 but the marker count is {after}, was {before}: qe undo may be a silent no-op"
    return f"one undo step removed the marker: {after == before}; steps={r['steps']}"


def undo_redo_roundtrip_signature(call):
    """undo then redo returns the sequence to the exact same clip layout (what fingerprint_after relies on)."""
    sig0 = _layout(call)
    m0 = _marker_count(call)
    call("addSequenceMarker", {"paramsJson": json.dumps({"time": 3.0, "name": "nimbus roundtrip"})})
    call("nimbusUndoRun", {"direction": "undo", "count": 1})
    m_undone = _marker_count(call)
    call("nimbusUndoRun", {"direction": "redo", "count": 1})
    m_redone = _marker_count(call)
    sig1 = _layout(call)
    call("nimbusUndoRun", {"direction": "undo", "count": 1})
    assert (m_undone, m_redone) == (m0, m0 + 1), f"marker count after undo/redo was {m_undone}/{m_redone}, expected {m0}/{m0 + 1}"
    assert sig0 == sig1, "clip layout differs after undo+redo"
    return "marker undone then redone; clip layout identical (a marker leaves clips alone, so this proves redo does not disturb them)"


def undo_guards_refuse(call):
    """expectProject / expectSeq refuse before touching anything."""
    for args in ({"expectProject": "Z:/nope.prproj"}, {"expectSeq": "no-such-sequence"}):
        try:
            call("nimbusUndoRun", dict({"direction": "undo", "count": 1}, **args))
        except Exception as e:
            assert "different" in str(e), str(e)
        else:
            raise AssertionError(f"guard {args} did not refuse")
    return "wrong project and wrong sequence both refused"


CHECKS = [
    ("undo run reports measured state", undo_state_fields, {"mutates": True, "needs": ["open_sequence"]}),
    ("marker add costs one undo step", marker_undo_steps_measured, {"mutates": True, "needs": ["open_sequence"]}),
    ("undo then redo restores clip layout", undo_redo_roundtrip_signature, {"mutates": True, "needs": ["open_sequence"]}),
    ("undo guards refuse wrong project/sequence", undo_guards_refuse, {"mutates": False, "needs": ["open_sequence"]}),
]
