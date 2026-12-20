"""Real-app smoke checks for the surface no other task owns: timeline read shape, playhead, sequence markers, selection, batch,
QE, project save state. Run on the Windows laptop through tools/editing_smoke.py.

Everything that edits runs on the scratch sequence only (the runner activates it first). UNVERIFIED until the first laptop run:
every host call below returns what premiere.jsx documents, and the scratch helper script's API forms (the "scratch API probe" row
lists which exist). Saving the project writes the user's project file with the scratch items in it, so it only happens when
NIMBUS_SMOKE_SAVE=1; otherwise the check reads the save state.
"""
import json
import os

APP = "premiere"

TIMELINE_KEYS = ("name", "fps", "width", "height", "seconds", "playhead", "inPoint", "outPoint", "tracks")
CLIP_KEYS = ("index", "name", "start", "end", "inPoint", "outPoint", "selected", "enabled", "speed", "mediaPath", "nodeId")
NEED_FUNCS = ("createNewSequenceFromClips", "importFiles", "openSequence", "deleteSequence", "deleteBin", "createBin")


def _need(cond, msg):
    if not cond:
        raise AssertionError(msg)


def scratch_api_probe(call):
    script = getattr(call, "script", None)
    if script is None:
        return ("skip", "no helper script on this backend")
    r = script("probe")
    has = r.get("has", {})
    missing = [k for k in NEED_FUNCS if has.get(k) != "function"]
    _need(not missing, "Premiere lacks: " + ", ".join(missing) + f" (typeof table: {json.dumps(has)})")
    odd = sorted(k for k, v in has.items() if v not in ("function", "object"))
    return f"Premiere {r.get('version')} build {r.get('build')}; every scratch call exists" + (f"; not found: {', '.join(odd)}" if odd else "")


def timeline_shape(call):
    tl = call("nimbusTimeline", {}, timeout=20)
    missing = [k for k in TIMELINE_KEYS if k not in tl]
    _need(not missing, "nimbusTimeline lacks " + ", ".join(missing))
    _need(tl["fps"] > 0 and tl["width"] > 0 and tl["height"] > 0, f"bad fps/size {tl['fps']} {tl['width']}x{tl['height']}")
    _need(isinstance(tl["tracks"].get("video"), list) and isinstance(tl["tracks"].get("audio"), list), "tracks.video/audio are not lists")
    clips = [c for kind in ("video", "audio") for t in tl["tracks"][kind] for c in t["clips"]]
    for c in clips[:50]:
        gone = [k for k in CLIP_KEYS if k not in c]
        _need(not gone, f"clip {c.get('name')!r} lacks " + ", ".join(gone))
        _need(c["end"] >= c["start"], f"clip {c['name']!r} ends before it starts")
    return f"'{tl['name']}' {tl['fps']} fps {tl['width']}x{tl['height']}, {len(tl['tracks']['video'])}V/{len(tl['tracks']['audio'])}A tracks, {len(clips)} clips, {tl['seconds']:.2f} s"


def playhead_read_write(call):
    before = call("getPlayheadPosition", {})
    _need("seconds" in before, "getPlayheadPosition has no 'seconds'")
    call("setPlayheadPosition", {"seconds": 1.0})
    now = call("getPlayheadPosition", {})
    _need(abs(now["seconds"] - 1.0) < 0.05, f"playhead set to 1.0 reads back {now['seconds']}")
    call("setPlayheadPosition", {"seconds": before["seconds"]})
    return f"set 1.0 s, read {now['seconds']:.3f} s, restored {before['seconds']:.3f} s; ticks field {'present' if now.get('ticks') else 'MISSING'}"


def marker_add_delete(call):
    base = call("getSequenceMarkers", {})
    n0 = base["count"]
    r = call("addSequenceMarker", {"paramsJson": json.dumps({"time": 0.5, "name": "nimbus smoke", "comment": "temp", "color": 2, "duration": 0})})
    _need(r.get("verified"), f"marker add not verified: {r}")
    mid = call("getSequenceMarkers", {})
    _need(mid["count"] == n0 + 1, f"{n0} markers before, {mid['count']} after the add")
    idx = next((i for i, m in enumerate(mid["markers"]) if m.get("name") == "nimbus smoke"), None)
    _need(idx is not None, "the new marker is not in getSequenceMarkers")
    d = call("deleteSequenceMarker", {"markerIndex": idx})
    after = call("getSequenceMarkers", {})
    _need(after["count"] == n0, f"{n0} markers before, {after['count']} after the delete ({d})")
    return f"added at 0.5 s, found at index {idx}, deleted; count {n0} -> {n0 + 1} -> {n0}"


def selection_roundtrip(call):
    tl = call("nimbusTimeline", {})
    _need(tl["tracks"]["video"] and tl["tracks"]["video"][0]["clips"], "scratch V1 has no clip to select")
    call("selectClip", {"trackType": "video", "trackIndex": 0, "clipIndex": 0})
    got = call("getSelectedClips", {})
    _need(got["selectedCount"] >= 1, f"selected one clip, getSelectedClips says {got['selectedCount']}")
    tl2 = call("nimbusTimeline", {})
    _need(tl2["tracks"]["video"][0]["clips"][0]["selected"], "nimbusTimeline does not mark the clip selected")
    call("deselectAll", {})
    left = call("getSelectedClips", {})
    _need(left["selectedCount"] == 0, f"{left['selectedCount']} clip(s) still selected after deselectAll")
    return "select, read back in getSelectedClips and nimbusTimeline, deselectAll"


def batch_one_trip(call):
    steps = [{"fn": "getPlayheadPosition", "args": {}}, {"fn": "getSequenceMarkers", "args": {}}, {"fn": "nimbusTimeline", "args": {}}]
    r = call("nimbusBatch", {"stepsJson": json.dumps(steps), "stopOnError": True}, timeout=30)
    _need(r["done"] == 3 and len(r["results"]) == 3, f"batch ran {r.get('done')} of 3")
    _need(all(x["ok"] for x in r["results"]), "a batch step failed: " + json.dumps([x for x in r["results"] if not x["ok"]])[:200])
    bad = call("nimbusBatch", {"stepsJson": json.dumps([{"fn": "noSuchHostFunction", "args": {}}, steps[0]]), "stopOnError": True})
    _need(bad["done"] == 1 and not bad["results"][0]["ok"], "stopOnError did not stop at the failing step")
    return "3 steps in one trip; stopOnError stops at the first failure"


def enable_qe(call):
    script = getattr(call, "script", None)
    if script is None:
        return ("skip", "no helper script on this backend")
    r = script("qe")
    _need(r.get("qe") == "object", f"app.enableQE() returned {r.get('result')!r} and qe is {r.get('qe')}")
    return f"app.enableQE() -> {r.get('result')}; qe.project is {r.get('project')}"


def save_state(call):
    info = call("getProjectInfo", {})
    path = info.get("path") or info.get("projectPath") or ""
    if os.environ.get("NIMBUS_SMOKE_SAVE") != "1":
        return ("skip", "saving writes the scratch items into the user's project; set NIMBUS_SMOKE_SAVE=1 to run it "
                + (f"(project has a saved path: {bool(path)})" if info else ""))
    r = call("saveProject", {})
    _need(r.get("saved"), f"saveProject says {r}")
    return f"saved {r.get('fileSize')} bytes"


CHECKS = [
    ("scratch API probe", scratch_api_probe, {}),
    ("timeline read shape", timeline_shape, {"needs": ["open_sequence"]}),
    ("playhead set and read", playhead_read_write, {"mutates": True}),
    ("sequence marker add and delete", marker_add_delete, {"mutates": True}),
    ("selection round trip", selection_roundtrip, {"mutates": True}),
    ("batch in one trip", batch_one_trip, {"needs": ["open_sequence"]}),
    ("enableQE", enable_qe, {}),
    ("project save", save_state, {}),
]
