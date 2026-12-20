"""Real-app checks for batch deliverables (editing/deliverables.py, host/nimbus/deliverables.jsx + export.jsx).
Run on the machine with Premiere via tools/editing_smoke.py. Every call form the Adobe docs do not confirm is exercised
here and reported, so the capability table can be filled from facts. Imports nothing from tools/."""
import os
import tempfile
import time

APP = "premiere"

_made: list[str] = []


def _probe(call):
    r = call("nimbusDeliverableProbe", {})
    missing = [k for k in ("clone", "getSettings", "setSettings", "settingsWidthField", "encodeSequence", "startBatch", "launchEncoder")
               if not r.get(k)]
    detail = ("autoReframeSequence=%s exportAsMediaDirect=%s queueReaders=%s version=%s"
              % (r.get("autoReframeSequence"), r.get("exportAsMediaDirect"), r.get("queueReaders"), r.get("version")))
    if missing:
        raise AssertionError("missing on this Premiere: " + ", ".join(missing) + " | " + detail)
    return detail


def _copy(call, mode, ratio, w, h):
    name = "Nimbus Smoke %s %dx%d" % (mode, w, h)
    r = call("nimbusDeliverableSequence", {"ratio": ratio, "mode": mode, "name": name, "width": w, "height": h}, 120)
    _made.append(r.get("id"))
    assert (r.get("width"), r.get("height")) == (w, h), "copy is %sx%s, wanted %dx%d" % (r.get("width"), r.get("height"), w, h)
    return r


def _copy_fill(call):
    r = _copy(call, "fill", "9:16", 1080, 1920)
    detail = "method=%s scaled=%s failed=%s problems=%s" % (r.get("method"), r.get("scaled"), r.get("failed"), r.get("problems"))
    if r.get("failed"):
        raise AssertionError("some clips kept their old scale (is Scale source-relative on this build?): " + detail)
    return detail


def _copy_auto(call):
    if not call("nimbusDeliverableProbe", {}).get("autoReframeSequence"):
        return ("skip", "this Premiere has no sequence.autoReframeSequence")
    r = _copy(call, "auto", "9:16", 1080, 1920)
    return "method=%s problems=%s" % (r.get("method"), r.get("problems"))


def _copy_square_fit(call):
    r = _copy(call, "fit", "1:1", 1080, 1080)
    return "method=%s scaled=%s failed=%s" % (r.get("method"), r.get("scaled"), r.get("failed"))


def _epr(call):
    prep = call("nimbusExportPrepare", {"wantPresets": True})
    tpl = next((p for p in prep.get("presets", []) if "match source" in p["name"].lower() and "high" in p["name"].lower()), None)
    if not tpl:
        return ("skip", "no Match Source - High bitrate preset found")
    out = os.path.join(tempfile.gettempdir(), "nimbus_smoke_%d.epr" % int(time.time()))
    r = call("nimbusDeliverableEpr", {"templatePath": tpl["path"], "outputPath": out,
                                      "specJson": '{"width":1080,"height":1920,"bitrateScale":1.0}'})
    assert r.get("verified"), "preset not written"
    return "rewrote %s in %s" % (r.get("rewritten"), tpl["name"])


def _queue_two_without_starting(call):
    prep = call("nimbusExportPrepare", {"wantPresets": True})
    if not prep.get("ame"):
        return ("skip", "Media Encoder export is not available")
    tpl = next((p for p in prep.get("presets", []) if "match source" in p["name"].lower()), None)
    if not tpl:
        return ("skip", "no Match Source preset found")
    folder = tempfile.mkdtemp(prefix="nimbus_deliv_")
    jobs = [{"sequenceID": "", "outputPath": os.path.join(folder, "smoke_a.mp4"), "presetPath": tpl["path"], "range": "all", "removeOnDone": True},
            {"sequenceID": "", "outputPath": os.path.join(folder, "smoke_b.mp4"), "presetPath": tpl["path"], "range": "all", "removeOnDone": True}]
    import json
    r = call("nimbusExportBatch", {"specJson": json.dumps({"startBatch": False, "jobs": jobs})}, 120)
    ids = [q.get("jobID") for q in r.get("queued", [])]
    assert len(ids) == 2 and len(set(ids)) == 2, "expected two distinct job ids, got %r (failed: %r)" % (ids, r.get("failed"))
    assert r.get("started") is False, "the queue was started although startBatch was false"
    probe = call("nimbusDeliverableProbe", {})
    reader = (probe.get("queueReaders") or ["none"])[0]
    return "queued 2 jobs %s into %s; queue reader: %s (remove the 2 smoke jobs in Media Encoder)" % (ids, folder, reader)


def _clean_copies(call):
    n = 0
    for sid in [s for s in _made if s]:
        r = call("nimbusDeliverableDelete", {"sequenceID": sid})
        n += 1 if r.get("deleted") else 0
    _made.clear()
    return "removed %d smoke copies" % n


CHECKS = [
    ("deliverables capability probe", _probe, {"mutates": False, "needs": ["open_sequence"]}),
    ("9:16 copy by fill (clone, setSettings, scale)", _copy_fill, {"mutates": True, "needs": ["open_sequence"]}),
    ("9:16 copy by autoReframeSequence", _copy_auto, {"mutates": True, "needs": ["open_sequence"]}),
    ("1:1 copy by fit", _copy_square_fit, {"mutates": True, "needs": ["open_sequence"]}),
    (".epr width/height rewrite", _epr, {"mutates": False, "needs": []}),
    ("queue 2 jobs without starting", _queue_two_without_starting, {"mutates": True, "needs": ["open_sequence"]}),
    ("remove smoke copies", _clean_copies, {"mutates": True, "needs": []}),
]
