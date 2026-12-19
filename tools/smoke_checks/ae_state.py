"""Real-app smoke for the state read (ae/state.py, host/nimbus/state.jsx aeSnapshot). Read-only. Run on the machine
with After Effects open and the Nimbus panel loaded. UNVERIFIED until run: app.project.dirty, comp.selectedProperties
on multi-layer selections, layer type detection (adjustment/null/solid/precomp/audio), Property.selectedKeys,
CompItem.pixelAspect, and how fast one aeSnapshot round trip is on a big comp."""
import time

APP = "ae"


def _snap(call, light):
    t = time.perf_counter()
    d = call("aeSnapshot", {"optionsJson": '{"light": %s}' % ("true" if light else "false")}, 30)
    return d, (time.perf_counter() - t) * 1000


def _need_comp(d):
    if not d.get("comp"):
        return ("skip", "open a composition (and select a layer or two) first")
    return None


def snapshot_light(call):
    d, ms = _snap(call, True)
    for k in ("project", "comp", "layers", "more", "selection", "selectedProperties", "renderQueue", "activeKind"):
        assert k in d, f"aeSnapshot result has no {k!r}: {sorted(d)}"
    skip = _need_comp(d)
    if skip:
        return skip
    c = d["comp"]
    for k in ("id", "name", "width", "height", "fps", "duration", "time", "workStart", "workEnd", "pixelAspect"):
        assert k in c, f"comp has no {k!r}"
    assert c["fps"] > 0 and c["width"] > 0, c
    assert len(d["layers"]) == min(c["numLayers"], 500), (len(d["layers"]), c["numLayers"])
    assert "threeD" not in (d["layers"][0] if d["layers"] else {}), "light mode must skip per-layer extras"
    return f"{ms:.0f} ms, comp {c['name']!r} {c['width']}x{c['height']} @ {c['fps']}, {len(d['layers'])} layers (light)"


def snapshot_full(call):
    d, ms = _snap(call, False)
    skip = _need_comp(d)
    if skip:
        return skip
    ls = d["layers"]
    types = {"text", "shape", "solid", "null", "adjustment", "camera", "light", "footage", "precomp", "audio"}
    for l in ls[:50]:
        assert l["type"] in types, f"layer {l['index']} has type {l['type']!r}"
        for k in ("index", "name", "selected", "inPoint", "outPoint", "startTime", "stretch", "parent", "enabled", "solo", "shy",
                  "locked", "label", "threeD", "hasVideo", "hasAudio", "source"):
            assert k in l, f"layer {l['index']} has no {k!r}"
    assert [l["index"] for l in ls] == list(range(1, len(ls) + 1)), "layer indexes are not 1-based and contiguous"
    return f"{ms:.0f} ms for {len(ls)} layers (full), types {sorted({l['type'] for l in ls})}"


def selection_matches(call):
    d, _ = _snap(call, False)
    skip = _need_comp(d)
    if skip:
        return skip
    flagged = [l["index"] for l in d["layers"] if l["selected"]]
    assert flagged == sorted(d["selection"]), f"layer.selected {flagged} vs selection {d['selection']} (0-based/1-based mix-up?)"
    props = d["selectedProperties"]
    for p in props:
        assert p["layer"] in d["selection"] or p["layer"] is None, f"selected property on unselected layer {p}"
    return f"{len(flagged)} layer(s) selected, {len(props)} selected propert{'y' if len(props) == 1 else 'ies'}" + \
        (": " + "/".join(props[0]["path"]) if props else " (select a keyframe or property to exercise that path)")


def repeat_latency(call):
    d, _ = _snap(call, True)
    if _need_comp(d):
        return _need_comp(d)
    ms = sorted(_snap(call, True)[1] for _ in range(10))
    return f"light snapshot p50 {ms[4]:.0f} ms, max {ms[-1]:.0f} ms over 10 (target under 150 ms of our own work)"


CHECKS = [
    ("aeSnapshot light", snapshot_light, {"mutates": False, "needs": ["open_project"]}),
    ("aeSnapshot full", snapshot_full, {"mutates": False, "needs": ["open_project"]}),
    ("selection indexes match layers", selection_matches, {"mutates": False, "needs": ["open_project"]}),
    ("aeSnapshot repeat latency", repeat_latency, {"mutates": False, "needs": ["open_project"]}),
]
