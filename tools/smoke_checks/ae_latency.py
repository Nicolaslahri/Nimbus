"""Latency of the After Effects bridge by comp size (run by tools/ae_smoke.py, which prints the p50/p95 table from the call tags).

Builds layers in the scratch comp "Nimbus Smoke" (10, then 100, then 300 in total) and times aeSnapshot light and full at each size,
then one batched 50-step aeBatch against 50 single calls. The runner runs this file last because it leaves hundreds of layers in
the scratch comp (the layers go with the comp at the end; the solid footage items they made stay in the project's Solids folder). fn(call): call.tag(label) groups the timings; call.last_ms is the newest call's own
time (the runner's scratch guard is not in it). Imports nothing from tools/ or the app. VERIFY ON LAPTOP: every number.
"""
import time

APP = "ae"
SIZES = (10, 100, 300)
SAMPLES = {10: 5, 100: 5, 300: 3}
CHUNK = 50   # one aeBatch is one evalScript that freezes After Effects: keep each well under the 30 s limit


def _data(r):
    return r["data"] if isinstance(r, dict) and "success" in r and "data" in r else r


def _ms(call, started):
    ms = getattr(call, "last_ms", None)
    return ms if isinstance(ms, (int, float)) and ms > 0 else (time.perf_counter() - started) * 1000


def _tag(call, label):
    tag = getattr(call, "tag", None)
    if callable(tag):
        tag(label)


def _p50(values):
    s = sorted(values)
    return s[len(s) // 2] if s else 0.0


def _layers(call) -> int:
    return int(_data(call("aeCompInfo", {"specJson": {}}))["numLayers"])


def _build_to(call, total) -> int:
    have = _layers(call)
    while have < total:
        n = min(CHUNK, total - have)
        steps = [{"fn": "aeSolid", "args": {"specJson": {"name": f"Smoke lat {have + i}", "width": 16, "height": 16}}}
                 for i in range(n)]
        r = _data(call("aeBatch", {"steps": steps, "stopOnError": True, "groupLabel": "Nimbus smoke: latency layers"}, timeout=300))
        bad = [x for x in (r.get("results") or []) if not x.get("ok")]
        if bad:
            raise AssertionError(f"building layers failed: {bad[0].get('error')}")
        have += n
    return _layers(call)


def snapshot_by_layer_count(call):
    out = []
    for size in SIZES:
        if _layers(call) > size:
            out.append(f"{size}: comp already has more layers, skipped")
            continue
        actual = _build_to(call, size)
        for light in (True, False):
            label = f"{'light' if light else 'full'}@{size}"
            _tag(call, label)
            times = []
            for _ in range(SAMPLES[size]):
                t = time.perf_counter()
                snap = _data(call("aeSnapshot", {"optionsJson": '{"light": %s}' % ("true" if light else "false")}, timeout=120))
                times.append(_ms(call, t))
                got = len(snap.get("layers") or [])
                if got != min(actual, 500):
                    raise AssertionError(f"{label}: the snapshot lists {got} layers, the comp has {actual}")
            out.append(f"{label} p50 {_p50(times):.0f} ms")
        _tag(call, None)
    return "; ".join(out)


def batch_vs_single(call):
    steps = [{"fn": "aePing", "args": {}} for _ in range(50)]
    _tag(call, "batch-50")
    batch = []
    for _ in range(5):
        t = time.perf_counter()
        r = _data(call("aeBatch", {"steps": steps, "stopOnError": True}, timeout=120))
        batch.append(_ms(call, t))
        if len(r.get("results") or []) != 50:
            raise AssertionError(f"the 50-step batch returned {len(r.get('results') or [])} results")
    _tag(call, "single-50")
    singles = []
    for _ in range(50):
        t = time.perf_counter()
        call("aePing", {}, timeout=30)
        singles.append(_ms(call, t))
    _tag(call, None)
    b, s = _p50(batch), sum(singles)
    if b >= s:
        raise AssertionError(f"one 50-step batch ({b:.0f} ms) is not faster than 50 single calls ({s:.0f} ms): batching buys nothing")
    return f"batch of 50: {b:.0f} ms; 50 single calls: {s:.0f} ms ({s / max(b, .01):.1f}x slower)"


CHECKS = [
    ("aeSnapshot light/full at 10, 100, 300 layers", snapshot_by_layer_count, {"mutates": True, "needs": ["open_project"]}),
    ("batched 50 steps vs 50 single calls", batch_vs_single, {"mutates": False, "needs": []}),
]
