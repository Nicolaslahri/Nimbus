"""Real-app checks for client notes to markers + the resolve loop (P07). Run by tools/editing_smoke.py against live Premiere
on the scratch sequence "Nimbus Smoke". Imports nothing from tools/. Everything here is UNVERIFIED on a real Premiere until
this has run once: sequence.markers.createMarker, marker.comments, marker.end = Time, setColorByIndex / colorIndex, deleteMarker.

Order matters: add 20 -> next/done -> export -> delete them. The last check always removes every Nimbus-tagged note marker,
so a failed run does not leave notes on the scratch sequence."""
import json
import os
import sys
import tempfile
import time

APP = "premiere"
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
N = 20


def _lines():
    kinds = ["cut this", "music too loud", "grade too warm", "logo bigger", "make it punchier"]
    return "\n".join(f"0:{10 + i * 2:02d} {kinds[i % 5]} {i}" if 10 + i * 2 < 60 else f"1:{(10 + i * 2) - 60:02d} {kinds[i % 5]} {i}"
                     for i in range(N))


def _skill():
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    from editing import core, notes
    return core, notes


def _ctx(call, core):
    return core.Context(call=lambda fn, args=None, timeout=30.0: call(fn, args or {}, timeout=timeout))


def _list(call):
    r = call("nimbusMarkersList", {})
    return r["markers"]


def _ours(call):
    return [m for m in _list(call) if "[nimbus-note " in (m.get("comment") or "")]


def add_20_in_one_call(call):
    """20 notes through nimbusNotesAdd in ONE bridge call; reports the call latency and checks every marker back."""
    core, notes = _skill()
    parsed = notes.parse_notes_ex(_lines(), 25)
    assert len(parsed["notes"]) == N, f"parser found {len(parsed['notes'])} of {N}"
    rows = [notes.marker_row(n) for n in parsed["notes"]]
    t0 = time.perf_counter()
    r = call("nimbusNotesAdd", {"markersJson": json.dumps({"markers": rows, "skipDuplicates": True})}, timeout=60)
    ms = (time.perf_counter() - t0) * 1000
    assert not r["failed"], f"failed rows: {r['failed'][:3]}"
    assert r["created"] == N and r["verified"], f"created {r['created']} verified {r['verified']}"
    ours = _ours(call)
    assert len(ours) >= N, f"read back {len(ours)} tagged markers"
    colors = sorted({m["color"] for m in ours})
    return f"{N} notes in {ms:.0f} ms ({ms / N:.1f} ms each); colours seen {colors}; duplicate re-add skipped: " \
           f"{call('nimbusNotesAdd', {'markersJson': json.dumps({'markers': rows[:3], 'skipDuplicates': True})})['skipped']}/3"


def undo_one_group(call):
    """Measures how many Premiere undo steps 3 notes cost (the skill ESTIMATES one per note) and that undoing them removes them."""
    core, notes = _skill()
    before = len(_list(call))
    rows = [{"time": 400 + i, "name": f"undo probe {i}", "comment": f"undo probe {i}\n[nimbus-note open]", "color": 1} for i in range(3)]
    r = call("nimbusNotesAdd", {"markersJson": json.dumps({"markers": rows, "skipDuplicates": False})}, timeout=60)
    assert r["created"] == 3 and r["verified"], f"add failed: {r}"
    u = call("nimbusUndoRun", {"direction": "undo", "count": 3})
    left = len(_list(call)) - before
    if left:   # the estimate (1 step per note) was too low: finish the cleanup so the scratch sequence stays clean
        call("nimbusUndoRun", {"direction": "undo", "count": left * 3})
    assert left == 0, f"3 undo steps left {left} of 3 probe markers: Premiere uses more than 1 undo step per note, so the undo estimate in add_notes is wrong"
    return f"3 notes undone with 3 steps (done {u.get('done')}); estimate of 1 step per note holds"


def next_and_done(call):
    """next note moves the playhead to the first open note; done flips the tag and turns the marker green; reopen restores it."""
    core, notes = _skill()
    if len(_ours(call)) < N:
        add_20_in_one_call(call)
    call("setPlayheadPosition", {"seconds": 0})
    t0 = time.perf_counter()
    msg = notes.goto_note(_ctx(call, core), "next")
    ms_next = (time.perf_counter() - t0) * 1000
    ph = float(call("getPlayheadPosition", {})["seconds"])
    first = min(m["start"] for m in _ours(call))
    assert abs(ph - first) < 0.05, f"playhead {ph} not on the first note {first}"
    t0 = time.perf_counter()
    done = notes.set_note_state(_ctx(call, core), "done")
    ms_done = (time.perf_counter() - t0) * 1000
    m = [x for x in _ours(call) if abs(x["start"] - first) < 0.05][0]
    assert "[nimbus-note done]" in m["comment"] and m["color"] == 0, f"after done: color {m['color']} comment {m['comment']!r}"
    left = notes.count_notes(_ctx(call, core))
    notes.set_note_state(_ctx(call, core), "open")
    m = [x for x in _ours(call) if abs(x["start"] - first) < 0.05][0]
    assert "[nimbus-note open]" in m["comment"], "reopen did not restore the tag"
    return f"next {ms_next:.0f} ms ({msg[:50]}...), done {ms_done:.0f} ms, count: {left}"


def export_files(call):
    """export writes the CSV and markdown with open and done notes (into a temp folder, not your Videos)."""
    core, notes = _skill()
    if len(_ours(call)) < N:
        add_20_in_one_call(call)
    with tempfile.TemporaryDirectory() as d:
        os.environ["NIMBUS_NOTES_DIR"] = d
        try:
            t0 = time.perf_counter()
            out = notes.export_notes(_ctx(call, core))
            ms = (time.perf_counter() - t0) * 1000
            files = sorted(os.listdir(d))
        finally:
            os.environ.pop("NIMBUS_NOTES_DIR", None)
        assert [f.rsplit(".", 1)[-1] for f in files] == ["csv", "md"], files
    return f"{out[:60]}... in {ms:.0f} ms"


def clear_and_delete_all(call):
    """Remove every Nimbus-tagged note marker (open and done) and confirm nothing else was touched."""
    core, notes = _skill()
    before_all = len(_list(call))
    ours = len(_ours(call))
    if ours == 0:
        return ("skip", "no Nimbus notes on the scratch sequence")
    t0 = time.perf_counter()
    notes.clear_notes(_ctx(call, core), "all")
    ms = (time.perf_counter() - t0) * 1000
    left = _list(call)
    assert not [m for m in left if "[nimbus-note " in (m.get("comment") or "")], "tagged notes remain"
    assert len(left) == before_all - ours, f"{before_all} markers before, {ours} ours, {len(left)} after"
    return f"deleted {ours} notes in {ms:.0f} ms; {len(left)} other markers untouched"


CHECKS = [
    ("notes: add 20 in one call", add_20_in_one_call, {"mutates": True, "needs": ["open_sequence"]}),
    ("notes: undo steps per note", undo_one_group, {"mutates": True, "needs": ["open_sequence"]}),
    ("notes: next, done, reopen", next_and_done, {"mutates": True, "needs": ["open_sequence"]}),
    ("notes: export csv + markdown", export_files, {"mutates": True, "needs": ["open_sequence"]}),
    ("notes: delete them", clear_and_delete_all, {"mutates": True, "needs": ["open_sequence"]}),
]
