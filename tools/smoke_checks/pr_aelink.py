"""Real-app smoke checks for editing/aelink.py (P09). Run on the Windows laptop through tools/editing_smoke.py.

Each fn(call) uses call(fn_name, args=None, timeout=30) -> result and raises on a bridge error.
Checks:
  - probe: typeof of app.project.importAEComps / importAllAEComps / ProjectItem.refreshMedia (all UNVERIFIED)
  - the handoff: host collects the clips, the JSON file is written under a scratch dir, read back and schema checked
  - the Dynamic Link scan over the real project (ms)
  - optional, needs env: NIMBUS_SMOKE_AEP (a .aep) [+ NIMBUS_SMOKE_COMP] imports a comp; NIMBUS_SMOKE_RENDER places a render
"""
import json
import os
import tempfile
import time

APP = "premiere"

CLIP_KEYS = ("name", "mediaPath", "inPoint", "outPoint", "start", "end", "track", "trackType")


def probe_typeof(call):
    r = call("nimbusDlCaps", {})
    parts = {k: r.get(k) for k in ("importAEComps", "importAllAEComps", "refreshMedia", "createBin")}
    if not r.get("hasProject"):
        return ("skip", "no project is open")
    absent = [k for k, v in parts.items() if v == "absent"]
    return f"typeof {json.dumps(parts)}; scan {r.get('scanMs')} ms over {r.get('items')} items" + \
           (f"; ABSENT: {', '.join(absent)} (the skill reports a clear error for these)" if absent else "")


def handoff_write(call):
    try:
        d = call("nimbusAeHandoff", {"selectionJson": json.dumps({"scope": "all"})})
    except Exception as e:  # noqa: BLE001
        if "Select a clip" in str(e) or "No active sequence" in str(e):
            return ("skip", str(e))
        raise
    assert d["clips"], "host returned no clips"
    for c in d["clips"]:
        assert all(k in c for k in CLIP_KEYS), f"clip row lacks fields: {sorted(c)}"
        assert c["end"] >= c["start"], "clip ends before it starts"
    doc = {"version": 1, "id": "smoke-" + time.strftime("%H%M%S"), "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "premiereProject": d.get("premiereProject", ""),
           "sequence": {k: d["sequence"].get(k) for k in ("name", "fps", "width", "height")},
           "clips": [{k: c.get(k) for k in CLIP_KEYS} for c in d["clips"]]}
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, f"pr2ae-{doc['id']}.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        with open(p, encoding="utf-8") as f:
            back = json.load(f)
    assert back == doc, "handoff did not survive a JSON round trip"
    return f"{len(doc['clips'])} clips, fps {doc['sequence']['fps']}, project {doc['premiereProject'] or '(unsaved)'}, skipped {d.get('skipped')}"


def status_scan(call):
    t = time.perf_counter()
    r = call("getDynamicLinkStatus", {})
    ms = round((time.perf_counter() - t) * 1000)
    assert "linkedItems" in r and "scanned" in r, f"unexpected answer {sorted(r)}"
    return f"{r['dynamicLinkCount']} links among {r['scanned']} items; host scan {r.get('scanMs')} ms, round trip {ms} ms"


def import_comp(call):
    aep, comp = os.environ.get("NIMBUS_SMOKE_AEP"), os.environ.get("NIMBUS_SMOKE_COMP")
    if not aep:
        return ("skip", "set NIMBUS_SMOKE_AEP (and NIMBUS_SMOKE_COMP) to a real .aep to try importAEComps")
    if comp:
        r = call("importAEComp", {"aepPath": aep, "compName": comp, "targetBin": "Nimbus Smoke"})
    else:
        r = call("importAllAEComps", {"aepPath": aep, "targetBin": "Nimbus Smoke"})
    assert r.get("verified"), f"Premiere answered but no new project item appeared: {r}"
    return f"imported {r['newItems']}"


def place_render(call):
    path = os.environ.get("NIMBUS_SMOKE_RENDER")
    if not path:
        return ("skip", "set NIMBUS_SMOKE_RENDER to a rendered .mov/.mp4 to try placing an After Effects render")
    r = call("nimbusAePlace", {"path": path, "bin": "After Effects Renders", "placeAt": 0.0, "track": -1, "seconds": 0, "label": "Nimbus smoke render"})
    assert r.get("verified"), f"placed but not read back: {r}"
    return f"on V{r['trackIndex'] + 1} {r['start']:.2f}-{r['end']:.2f}, tracks added {r.get('addedTracks')}"


def refresh_all(call):
    r = call("refreshAllDynamicLinks", {})
    if not r.get("linked"):
        return ("skip", "no After Effects links in the project to refresh")
    assert r["refreshedCount"] == r["linked"], f"refreshed {r['refreshedCount']} of {r['linked']}: {r.get('failed')}"
    return f"refreshed {r['refreshedCount']}"


CHECKS = [
    ("aelink probe importAEComps typeof", probe_typeof, {"mutates": False, "needs": []}),
    ("aelink handoff collect + file write", handoff_write, {"mutates": False, "needs": ["open_sequence"]}),
    ("aelink dynamic link status scan", status_scan, {"mutates": False, "needs": []}),
    ("aelink refresh all links", refresh_all, {"mutates": True, "needs": []}),
    ("aelink import comp from aep", import_comp, {"mutates": True, "needs": []}),
    ("aelink place render", place_render, {"mutates": True, "needs": ["open_sequence"]}),
]
