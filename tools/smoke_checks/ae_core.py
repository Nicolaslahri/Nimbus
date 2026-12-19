"""Live checks for the shared After Effects bridge behaviour that no feature task owns (run by tools/ae_smoke.py, and by
tools/editing_smoke.py after the merge). Each check is fn(call): call(fn_name, args=None, timeout=30) -> result.
Return a detail string = PASS, ("skip", reason) = SKIP, raise = FAIL. Imports nothing from tools/ or the app.

Everything marked VERIFY ON LAPTOP has only ever run against the documented API: the dispatch error text, the batch result shape, the
undo menu command (aeQuickMenu "undo") and unicode through the ExtendScript JSON polyfill.
Checks that edit (mutates: True) only run while the scratch comp "Nimbus Smoke" is active; the runner refuses their calls otherwise.
"""
APP = "ae"

UNICODE_NAME = "Nimbus Café ☃ 日本 \U0001F600 \"q\" \\b"


def _data(r):
    return r["data"] if isinstance(r, dict) and "success" in r and "data" in r else r


def _num_layers(call) -> int:
    info = _data(call("aeCompInfo", {"specJson": {}}))
    if not isinstance(info, dict) or "numLayers" not in info:
        raise AssertionError(f"aeCompInfo has no numLayers: {info!r}")
    return int(info["numLayers"])


def _solid(call, name, **extra):
    spec = {"name": name, "width": 16, "height": 16, "color": [0.5, 0.5, 0.5]}
    spec.update(extra)
    r = _data(call("aeSolid", {"specJson": spec}))
    if not isinstance(r, dict) or not isinstance(r.get("index"), int):
        raise AssertionError(f"aeSolid answered {r!r}")
    return r


def _fails(call, fn, args, timeout=20):
    """The error text when the call fails, or None when it was accepted."""
    try:
        call(fn, args, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return str(e)
    return None


def dispatch_error_envelope(call):
    text = _fails(call, "aeNoSuchCommand", {})
    if text is None:
        raise AssertionError("an unknown command was accepted")
    if "Unsupported" not in text:
        raise AssertionError(f"unknown command gave {text[:100]!r}, expected the 'Unsupported After Effects command' envelope")
    bad = _fails(call, "aeCompInfo", {"specJson": "{not json"})
    if bad is None:
        raise AssertionError("aeCompInfo accepted broken JSON arguments")
    if not bad.strip():
        raise AssertionError("broken arguments failed with an empty message")
    if "open a composition" in bad:
        raise AssertionError("broken arguments were not read before the comp was needed (the failure is about the comp, not "
                             f"the JSON): {bad[:100]!r}")
    alive = _data(call("aePing", {}, timeout=10))
    if not isinstance(alive, dict) or not alive.get("ae"):
        raise AssertionError(f"the bridge did not answer after two errors: {alive!r}")
    return f"unknown -> {text[:50]!r}; bad args -> {bad[:60]!r}; bridge still answers"


def batch_stop_on_error(call):
    steps = [{"fn": "aePing", "args": {}}, {"fn": "aeNoSuchCommand", "args": {}}, {"fn": "aePing", "args": {}}]
    stop = _data(call("aeBatch", {"steps": steps, "stopOnError": True}, timeout=30))
    res = stop.get("results") if isinstance(stop, dict) else None
    if not isinstance(res, list) or len(res) != 2 or not res[0].get("ok") or res[1].get("ok") or not res[1].get("error"):
        raise AssertionError(f"stopOnError=true should give [ok, error]: {stop!r}")
    if stop.get("total") != 3 or stop.get("done") != 2:
        raise AssertionError(f"done/total should be 2/3: {stop!r}")
    go = _data(call("aeBatch", {"steps": steps, "stopOnError": False}, timeout=30))
    res2 = go.get("results") if isinstance(go, dict) else None
    if not isinstance(res2, list) or [r.get("ok") for r in res2] != [True, False, True]:
        raise AssertionError(f"stopOnError=false should run all three: {go!r}")
    nested = _data(call("aeBatch", {"steps": [{"fn": "aeBatch", "args": {"steps": []}}], "stopOnError": True}, timeout=30))
    nres = nested.get("results") if isinstance(nested, dict) else None
    if not nres or nres[0].get("ok"):
        raise AssertionError(f"a batch inside a batch must be refused: {nested!r}")
    return "stops at the first error, runs on with stopOnError=false, refuses nested batches"


def undo_group_is_one_entry(call):
    before = _num_layers(call)
    steps = [{"fn": "aeSolid", "args": {"specJson": {"name": f"Smoke undo {i}", "width": 16, "height": 16}}} for i in (1, 2, 3)]
    r = _data(call("aeBatch", {"steps": steps, "stopOnError": True, "groupLabel": "Nimbus smoke: undo group"}, timeout=60))
    if not all(x.get("ok") for x in (r.get("results") or [])) or len(r.get("results") or []) != 3:
        raise AssertionError(f"the 3-change group failed: {r!r}")
    mid = _num_layers(call)
    if mid != before + 3:
        raise AssertionError(f"3 solids should make {before + 3} layers, comp has {mid}")
    try:
        u = _data(call("aeQuickMenu", {"specJson": {"name": "undo"}}, timeout=30))
        u = u if isinstance(u, dict) else {}
    except Exception as e:  # noqa: BLE001
        text = str(e)
        if "Unsupported" in text or "menu command" in text:
            return ("skip", f"cannot undo from the bridge here ({text[:100]}): VERIFY ON LAPTOP with Edit > Undo by hand")
        raise
    after = _num_layers(call)
    if after == mid:
        try:   # leave the scratch comp as we found it
            call("aeDelete", {"specJson": {"indexes": [1, 2, 3]}}, timeout=30)
        except Exception:  # noqa: BLE001
            pass
    if after == before:
        return f"one undo reverted the whole 3-change group ({mid} -> {after} layers; undo id {u.get('id')} via {u.get('via')})"
    if after == mid:
        raise AssertionError("the undo menu command changed nothing: executeCommand may be blocked, or the id is wrong "
                             f"({u!r}); VERIFY ON LAPTOP")
    # leave the comp as we found it
    for _ in range(max(0, after - before)):
        try:
            call("aeQuickMenu", {"specJson": {"name": "undo"}}, timeout=30)
        except Exception:  # noqa: BLE001
            break
    raise AssertionError(f"one undo left {after - before} of the 3 changes: the group is {mid - after} undo entries, not 1")


def unicode_round_trip(call):
    before = _num_layers(call)
    made = _solid(call, UNICODE_NAME)
    try:
        snap = _data(call("aeSnapshot", {"optionsJson": '{"light": true}'}, timeout=30))
        names = [layer.get("name") for layer in snap.get("layers", [])]
        if UNICODE_NAME not in names:
            near = [n for n in names if isinstance(n, str) and "Caf" in n]
            raise AssertionError(f"the layer name did not survive the JSON polyfill: sent {UNICODE_NAME!r}, found {near!r}")
        got = made.get("name")
        if got != UNICODE_NAME:
            raise AssertionError(f"aeSolid reported {got!r}, expected {UNICODE_NAME!r}")
    finally:
        try:
            call("aeDelete", {"specJson": {"indexes": [made["index"]]}}, timeout=30)
        except Exception:  # noqa: BLE001
            pass
    if _num_layers(call) != before:
        raise AssertionError("the unicode scratch layer could not be removed again")
    return "accents, CJK, snowman, an emoji, a quote and a backslash made the round trip unchanged"


def index_base_guard(call):
    before = _num_layers(call)
    made = _solid(call, "Smoke index guard")
    try:
        if made["index"] != 1:
            raise AssertionError(f"a new layer lands on top: expected 1-based index 1, aeSolid said {made['index']}")
        snap = _data(call("aeSnapshot", {"optionsJson": '{"light": true}'}, timeout=30))
        layers = snap.get("layers") or []
        if not layers or layers[0].get("index") != 1 or layers[0].get("name") != "Smoke index guard":
            raise AssertionError(f"aeSnapshot layers must be 1-based and top first: {layers[:1]!r}")
        if layers[-1].get("index") != len(layers):
            raise AssertionError("the last layer's index should equal the layer count (1-based)")
        text = _fails(call, "aeDelete", {"specJson": {"indexes": [0]}})
        if text is None:
            raise AssertionError("index 0 was accepted: indexes must be 1-based (After Effects layers start at 1)")
        if _num_layers(call) != before + 1:
            raise AssertionError("a refused index-0 delete still changed the layer count")
    finally:
        try:
            call("aeDelete", {"specJson": {"indexes": [made["index"]]}}, timeout=30)
        except Exception:  # noqa: BLE001
            pass
    return f"layers are 1-based (new top layer = 1), index 0 refused: {text[:70]!r}"


CHECKS = [
    ("dispatch error envelope", dispatch_error_envelope, {"mutates": False, "needs": []}),
    ("batch stop-on-error", batch_stop_on_error, {"mutates": False, "needs": []}),
    ("undo group is one entry", undo_group_is_one_entry, {"mutates": True, "needs": ["open_project"]}),
    ("JSON polyfill unicode round trip", unicode_round_trip, {"mutates": True, "needs": ["open_project"]}),
    ("1-based layer index guard", index_base_guard, {"mutates": True, "needs": ["open_project"]}),
]
