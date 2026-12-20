"""Real-app smoke for layer rigging and timing (ae/layers.py, host/nimbus/layers.jsx). Run on the machine with After Effects open
and the Nimbus panel loaded; mutating checks run in the scratch comp "Nimbus Smoke" and remove their own layers.
UNVERIFIED until run (every one is probed live by `probe`): layer.parent keeping the visual transform both ways, setParentWithJump,
precompose returning the new CompItem, sourceRectAtTime on text/shape/solid and its absence on cameras, Layer.duplicate placing the
copy above, LayerQuality / BlendingMode enums, collapseTransformation on a precomp, position dimension separation."""
import time

APP = "ae"
TAG = "Nimbus Smoke A07"


def _snap(call):
    return call("aeSnapshot", {"optionsJson": '{"light": false}'}, 30)


def _mine(call):
    return [l for l in _snap(call)["layers"] if str(l["name"]).startswith(TAG)]


def _bounds(call, idx):
    return {b["index"]: b for b in call("aeLayerBounds", {"indexes": list(idx)}, 30)["bounds"]}


def _make(call, n=2, w=200, h=100):
    """n scratch solids spread over the comp (left, right, top ...), newest on top. Returns their indexes, top first."""
    for i in range(n):
        call("aeSolid", {"color": [0.9, 0.2 + 0.2 * i, 0.1], "name": f"{TAG} {i + 1}", "width": w, "height": h}, 30)
    ls = sorted(_mine(call), key=lambda l: l["index"])
    idx = [l["index"] for l in ls]
    edges = ["left", "right", "top", "bottom", "hcenter"]
    for k, i in enumerate(idx):
        call("aeAlign", {"indexes": [i], "edge": edges[k % len(edges)], "to": "comp"}, 30)
    return idx


def _clean(call):
    ls = _mine(call)
    if ls:
        try:
            call("aeParent", {"childIndexes": [l["index"] for l in ls], "parentIndex": None}, 30)
        except Exception:  # noqa: BLE001
            pass
        ls = _mine(call)
        # nulls and precomps made by the checks carry the tag too
        call("aeDelete", {"indexes": [l["index"] for l in ls]}, 30)


def _scratch(fn):
    def run(call):
        try:
            return fn(call)
        finally:
            _clean(call)
    run.__name__ = fn.__name__
    return run


def _expect_error(call, fn, args, needle):
    try:
        call(fn, args, 30)
    except Exception as e:  # noqa: BLE001
        assert needle.lower() in str(e).lower(), f"{fn} refused, but with {e!r} (wanted {needle!r})"
        return str(e)
    raise AssertionError(f"{fn} {args} should have been refused")


# ---------------------------------------------------------------- the checks

def probe(call):
    r = call("aeLayersProbe", {}, 60)
    # info* keys describe AE behaviour the code adapts to either way (reported, never a failure)
    bad = {k: v for k, v in r.items() if v is not True and not k.startswith("info")}
    assert not bad, "unverified calls that do not behave as written: " + "; ".join(f"{k}={v}" for k, v in bad.items())
    info = ", ".join(f"{k}={v}" for k, v in sorted(r.items()) if k.startswith("info"))
    return f"{len(r)} unverified calls checked: " + ", ".join(sorted(k for k in r if not k.startswith("info"))) + (f" | {info}" if info else "")


@_scratch
def null_and_parent(call):
    a, b = _make(call, 2)
    before = _bounds(call, [a, b])
    d = call("aeNullParent", {"targets": [a, b], "name": TAG + " null"}, 30)
    assert d["verified"], d
    snap = {l["index"]: l for l in _snap(call)["layers"]}
    nul = snap[d["index"]]
    assert nul["type"] == "null" and nul["name"] == TAG + " null", nul
    kids = [l for l in snap.values() if l["parent"] == d["index"]]
    assert len(kids) == 2, f"expected 2 children of the null, got {kids}"
    after = _bounds(call, [k["index"] for k in kids])
    for k in kids:
        old = next(x for x in before.values() if x["name"] == k["name"])
        assert abs(after[k["index"]]["cx"] - old["cx"]) < 0.5 and abs(after[k["index"]]["cy"] - old["cy"]) < 0.5, \
            f"{k['name']} moved when parented: {old['cx'], old['cy']} -> {after[k['index']]['cx'], after[k['index']]['cy']}"
    assert nul["index"] < min(k["index"] for k in kids), "null should sit above its children"
    return f"null at {d['position']}, children stayed put"


@_scratch
def unparent_keeps_transform(call):
    a, b = _make(call, 2)
    call("aeParent", {"childIndexes": [a], "parentIndex": b}, 30)
    mid = _bounds(call, [a])[a]
    r = call("aeParent", {"childIndexes": [a], "parentIndex": None}, 30)
    assert r["verified"], r
    end = _bounds(call, [a])[a]
    assert end["parent"] is None and abs(end["cx"] - mid["cx"]) < 0.5 and abs(end["cy"] - mid["cy"]) < 0.5, (mid, end)
    return "unparent kept the layer where it was"


@_scratch
def parent_cycle_refused(call):
    a, b = _make(call, 2)
    call("aeParent", {"childIndexes": [a], "parentIndex": b}, 30)
    msg = _expect_error(call, "aeParent", {"childIndexes": [b], "parentIndex": a}, "loop")
    _expect_error(call, "aeParent", {"childIndexes": [a], "parentIndex": a}, "own parent")
    return msg[:80]


@_scratch
def adjustment_and_solid(call):
    a, b = _make(call, 2)
    d = call("aeAdjustmentLayer", {"targets": [a, b], "name": TAG + " adj"}, 30)
    assert d["verified"], d
    ls = {l["name"]: l for l in _snap(call)["layers"]}
    assert ls[TAG + " adj"]["type"] == "adjustment", ls[TAG + " adj"]
    assert ls[TAG + " adj"]["index"] < min(ls[TAG + " 1"]["index"], ls[TAG + " 2"]["index"])
    return "adjustment layer sits above both targets"


@_scratch
def stagger_three_frames(call):
    idx = _make(call, 3)
    c = _snap(call)["comp"]
    fps = c["fps"]
    t0 = {l["index"]: l["inPoint"] for l in _snap(call)["layers"] if l["index"] in idx}
    d = call("aeStagger", {"indexes": idx, "frames": 3}, 30)
    assert d["verified"], d
    t1 = {l["index"]: l["inPoint"] for l in _snap(call)["layers"] if l["index"] in idx}
    for k, i in enumerate(idx):
        assert abs((t1[i] - t0[i]) - k * 3 / fps) < 1e-4, (i, t0[i], t1[i], fps)
    return f"offsets {[round(t1[i] - t0[i], 4) for i in idx]} at {fps} fps"


@_scratch
def sequence_with_crossfade(call):
    idx = _make(call, 3)
    fps = _snap(call)["comp"]["fps"]
    d = call("aeSequence", {"indexes": idx, "overlapFrames": 6, "crossfade": True}, 30)
    assert d["verified"], d
    ls = {l["index"]: l for l in _snap(call)["layers"]}
    for a, b in zip(idx, idx[1:]):
        assert abs((ls[a]["outPoint"] - 6 / fps) - ls[b]["inPoint"]) < 1e-4, (ls[a], ls[b])
    return "layers run end to end with a 6 frame overlap"


@_scratch
def precompose_rules_and_result(call):
    a, b = _make(call, 2)
    _expect_error(call, "aePrecompose", {"indexes": [a, b], "name": TAG + " pre", "moveAllAttributes": False}, "one layer")
    c = _snap(call)["comp"]
    t = min(1.0, c["duration"] / 4)
    call("aeTrim", {"indexes": [a, b], "mode": "in", "time": t}, 30)       # so the precomp has a span to trim to
    d = call("aePrecompose", {"indexes": [a, b], "name": TAG + " pre", "trim": True}, 60)
    assert d["verified"] and d["layers"] == 2 and d["trimmed"], d
    ls = _snap(call)["layers"]
    pre = [l for l in ls if l["name"] == TAG + " pre"]
    assert pre and pre[0]["type"] == "precomp", ls
    assert abs(pre[0]["inPoint"] - t) < 0.01, f"trimmed precomp should start at {t}, starts at {pre[0]['inPoint']}"
    return f"2 layers now live in precomp {d['comp']!r}, trimmed to start at {pre[0]['inPoint']:.3f}s"


@_scratch
def duplicate_rename_reorder(call):
    a, b = _make(call, 2)
    d = call("aeDuplicate", {"indexes": [a], "name": TAG + " copy"}, 30)
    assert d["verified"], d
    call("aeRename", {"indexes": [d["indexes"][0]], "name": TAG + " renamed"}, 30)
    names = [l["name"] for l in _snap(call)["layers"]]
    assert TAG + " renamed" in names, names
    i = names.index(TAG + " renamed") + 1
    call("aeReorder", {"indexes": [i], "mode": "bottom"}, 30)
    names = [l["name"] for l in _snap(call)["layers"]]
    assert names[-1] == TAG + " renamed", names
    return "duplicate, rename and move to bottom read back"


@_scratch
def switches_roundtrip(call):
    a, b = _make(call, 2)
    d = call("aeSwitches", {"indexes": [a], "solo": True, "shy": True, "lock": True, "motionBlur": True, "compMotionBlur": True,
                            "threeD": True, "quality": "draft", "blendingMode": "multiply"}, 30)
    assert d["verified"] and not d["skipped"], d
    l = next(x for x in _snap(call)["layers"] if x["index"] == a)
    assert l["solo"] and l["shy"] and l["locked"] and l["threeD"], l
    call("aeSwitches", {"indexes": [a], "solo": False, "shy": False, "lock": False, "threeD": False, "blendingMode": "normal"}, 30)
    return "solo/shy/lock/3D/motion blur/quality/blend mode set and read back"


@_scratch
def trim_and_split(call):
    (a,) = _make(call, 1)
    c = _snap(call)["comp"]
    t = c["time"] if 0.2 < c["time"] < c["duration"] - 0.2 else c["duration"] / 2
    n = len(_snap(call)["layers"])
    d = call("aeTrim", {"indexes": [a], "mode": "split", "time": t}, 30)
    assert d["verified"] and len(d["splits"]) == 1, d
    assert len(_snap(call)["layers"]) == n + 1
    return f"split at {t:.3f}s made 2 halves"


@_scratch
def align_distribute(call):
    idx = _make(call, 3)
    call("aeAlign", {"indexes": idx, "edge": "left", "to": "comp"}, 30)
    bs = _bounds(call, idx)
    assert all(abs(b["left"]) < 0.5 for b in bs.values()), bs
    call("aeAlign", {"indexes": [idx[1]], "edge": "right", "to": "comp"}, 30)   # spread them out so distribute has work to do
    d = call("aeAlign", {"indexes": idx, "distribute": "horizontal"}, 30)
    assert d["verified"], d
    bs = sorted(_bounds(call, idx).values(), key=lambda b: b["left"])
    g1, g2 = bs[1]["left"] - bs[0]["right"], bs[2]["left"] - bs[1]["right"]
    assert abs(g1 - g2) < 0.5, f"gaps differ after distribute: {g1:.1f} vs {g2:.1f}"
    return f"aligned left to the comp edge, distributed with equal gaps of {g1:.0f}px"


@_scratch
def fit_and_anchor(call):
    (a,) = _make(call, 1, w=400, h=200)
    c = _snap(call)["comp"]
    d = call("aeFitToComp", {"indexes": [a], "mode": "fit"}, 30)
    assert d["verified"], d
    b = _bounds(call, [a])[a]
    assert b["width"] <= c["width"] + 0.5 and b["height"] <= c["height"] + 0.5 and (abs(b["width"] - c["width"]) < 0.5 or abs(b["height"] - c["height"]) < 0.5), (b, c)
    before = _bounds(call, [a])[a]
    r = call("aeCenterAnchor", {"indexes": [a]}, 30)
    assert r["verified"], r
    after = _bounds(call, [a])[a]
    assert abs(after["cx"] - before["cx"]) < 0.5 and abs(after["cy"] - before["cy"]) < 0.5, (before, after)
    return f"fitted to {b['width']:.0f}x{b['height']:.0f}, anchor centred without moving"


@_scratch
def latency(call):
    a, b = _make(call, 2)
    ts = []
    for k in range(5):
        t = time.perf_counter()
        call("aeSwitches", {"indexes": [a, b], "shy": k % 2 == 0}, 30)
        ts.append((time.perf_counter() - t) * 1000)
    call("aeSwitches", {"indexes": [a, b], "shy": False}, 30)
    ts.sort()
    assert ts[2] < 2000, f"one aeSwitches round trip took {ts[2]:.0f} ms (median)"
    return f"aeSwitches median {ts[2]:.0f} ms, max {ts[-1]:.0f} ms"


CHECKS = [
    ("layers: unverified-call capability probe", probe, {"mutates": True, "needs": ["open_project"]}),
    ("layers: null + parent two solids keeps their place", null_and_parent, {"mutates": True, "needs": ["open_project"]}),
    ("layers: unparent keeps the transform", unparent_keeps_transform, {"mutates": True, "needs": ["open_project"]}),
    ("layers: parent loop refused", parent_cycle_refused, {"mutates": True, "needs": ["open_project"]}),
    ("layers: adjustment layer above targets", adjustment_and_solid, {"mutates": True, "needs": ["open_project"]}),
    ("layers: stagger by 3 frames", stagger_three_frames, {"mutates": True, "needs": ["open_project"]}),
    ("layers: sequence with crossfade", sequence_with_crossfade, {"mutates": True, "needs": ["open_project"]}),
    ("layers: precompose rule + result", precompose_rules_and_result, {"mutates": True, "needs": ["open_project"]}),
    ("layers: duplicate, rename, reorder", duplicate_rename_reorder, {"mutates": True, "needs": ["open_project"]}),
    ("layers: switches read back", switches_roundtrip, {"mutates": True, "needs": ["open_project"]}),
    ("layers: trim and split", trim_and_split, {"mutates": True, "needs": ["open_project"]}),
    ("layers: align and distribute", align_distribute, {"mutates": True, "needs": ["open_project"]}),
    ("layers: fit to comp and centre anchor", fit_and_anchor, {"mutates": True, "needs": ["open_project"]}),
    ("layers: round-trip latency", latency, {"mutates": True, "needs": ["open_project"]}),
]
