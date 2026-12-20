"""Real-app latency: nimbusTimeline and a sequence-marker add/delete with 10, 100 and 500 clips on a scratch sequence.

The runner prints p50/p95/max per call and tag (tag "clips=100" etc.); this file only builds the sequences and repeats the calls.
The helper script's "fill" op makes the scratch sequence "Nimbus Smoke Lat" (removed by the runner's cleanup) and overwrites the
generated 2 s clip onto V1 end to end. UNVERIFIED until run: track.overwriteClip(item, Time) speed and that Time().seconds can be
assigned in ExtendScript. A check that needs more than its time budget FAILs with the measured numbers so slow paths show up.
Limits (ms, p95): timeline read 10 clips <150, 100 clips <400, 500 clips <1500; marker add <300 at every size.
"""
APP = "premiere"

REPS = 7
SIZES = (10, 100, 500)
TIMELINE_P95 = {10: 150, 100: 400, 500: 1500}
MARKER_P95 = 300


def _p95(values):
    s = sorted(values)
    return s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]


def _at(call, n):
    script = getattr(call, "script", None)
    sc = getattr(call, "scratch", None) or {}
    if script is None or not sc.get("binNodeId"):
        return ("skip", "no scratch bin to build clips from")
    r = script("fill", binNodeId=sc["binNodeId"], file=sc["files"][0], n=n, dur=sc.get("clipSeconds", 2), name="Nimbus Smoke Lat")
    if r.get("clips") != n:
        raise AssertionError(f"asked for {n} clips, V1 has {r.get('clips')}")
    call.tag(f"clips={n}")
    tl_ms, mk_ms = [], []
    import time
    for i in range(REPS):
        t = time.perf_counter()
        tl = call("nimbusTimeline", {}, timeout=60)
        tl_ms.append((time.perf_counter() - t) * 1000)
        t = time.perf_counter()
        added = call("addSequenceMarker", {"paramsJson": '{"time": %s, "name": "nimbus lat"}' % (0.25 + i)}, timeout=30)
        mk_ms.append((time.perf_counter() - t) * 1000)
    seen = sum(len(t["clips"]) for t in tl["tracks"]["video"])
    markers = call("getSequenceMarkers", {})["markers"]
    for idx in sorted((i for i, m in enumerate(markers) if m.get("name") == "nimbus lat"), reverse=True):
        call("deleteSequenceMarker", {"markerIndex": idx})
    call.tag(None)
    if seen != n:
        raise AssertionError(f"nimbusTimeline sees {seen} clips, expected {n}")
    p95t, p95m = _p95(tl_ms), _p95(mk_ms)
    line = (f"{n} clips: build {r.get('ms')} ms; timeline p95 {p95t:.0f} ms (limit {TIMELINE_P95[n]}), "
            f"marker add p95 {p95m:.0f} ms (limit {MARKER_P95})")
    if p95t > TIMELINE_P95[n] or p95m > MARKER_P95:
        raise AssertionError("too slow: " + line)
    return line


def _make(n):
    return lambda call: _at(call, n)


CHECKS = [(f"timeline and marker latency at {n} clips", _make(n), {"mutates": True, "needs": ["scratch"]}) for n in SIZES]
