"""Real-app smoke for the bridge layer (editing/bridge.py, premiere.py HOST/PORT). Run on the machine that runs Nimbus;
Premiere with the Nimbus panel open is on the same machine or on the host named by NIMBUS_PREMIERE_HOST or
~/.nimbus/premiere.json. Every check is read-only. UNVERIFIED until run: round-trip times on a real panel, that a
non-loopback "bind" is reachable through the laptop firewall, and that nimbusBatch is faster than single calls."""
import os
import sys
import time

APP = "premiere"


def _root():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if root not in sys.path:
        sys.path.insert(0, root)


def _imp():
    _root()
    import premiere
    from editing import bridge
    return premiere, bridge


def _pct(values, q):
    ordered = sorted(values)
    return ordered[max(1, -(-len(ordered) * q // 100)) - 1]


def _summary(ms):
    return f"p50 {_pct(ms, 50):.1f} ms, p95 {_pct(ms, 95):.1f} ms, max {max(ms):.1f} ms over {len(ms)}"


def where(call):
    premiere, bridge = _imp()
    b = bridge.get()
    return (f"host {premiere.HOST} port {premiere.PORT} ({'remote' if premiere.is_remote() else 'this machine'}), "
            f"bridge {b.name}, config {premiere.CONFIG_PATH}")


def ping_latency(call):
    premiere, _ = _imp()
    ms = []
    for _i in range(100):
        ms.append(premiere.ping_ms(timeout=3.0))
    if _pct(ms, 50) > 500:
        raise AssertionError(f"ping p50 above 500 ms to {premiere.address()}: " + _summary(ms))
    return f"ping to {premiere.address()}: " + _summary(ms)


def evaluate_latency(call):
    premiere, _ = _imp()
    ms = []
    for _i in range(100):
        t = time.perf_counter()
        call("getPlayheadPosition", {}, 10)
        ms.append((time.perf_counter() - t) * 1000.0)
    return f"getPlayheadPosition via {premiere.address()}: " + _summary(ms)


def batch_vs_singles(call):
    _, bridge = _imp()
    import json
    steps = [{"fn": "getPlayheadPosition", "args": {}} for _i in range(20)]
    t = time.perf_counter()
    r = call("nimbusBatch", {"stepsJson": json.dumps(steps), "stopOnError": True}, 20)
    batch_ms = (time.perf_counter() - t) * 1000.0
    rows = (r or {}).get("results", [])
    if len(rows) != 20 or not all(x.get("ok") for x in rows):
        raise AssertionError(f"nimbusBatch of 20 returned {len(rows)} rows, ok={[x.get('ok') for x in rows][:5]}")
    t = time.perf_counter()
    for _i in range(20):
        call("getPlayheadPosition", {}, 10)
    single_ms = (time.perf_counter() - t) * 1000.0
    return f"20 steps: one batch {batch_ms:.0f} ms vs 20 single calls {single_ms:.0f} ms"


def bridge_stats(call):
    _, bridge = _imp()
    snap = bridge.get().stats()
    if "ping" not in snap or "getPlayheadPosition" not in snap:
        raise AssertionError(f"bridge.stats() missing the calls just made: {sorted(snap)}")
    row = snap["getPlayheadPosition"]
    return f"stats: getPlayheadPosition count {row['count']} p50 {row['p50']} p95 {row['p95']} ms"


def timeline_read(call):
    _, bridge = _imp()
    t = time.perf_counter()
    tl = bridge.get().timeline()
    ms = (time.perf_counter() - t) * 1000.0
    if not isinstance(tl, dict) or "tracks" not in tl:
        raise AssertionError(f"nimbusTimeline answered without tracks: {str(tl)[:120]}")
    return f"nimbusTimeline {ms:.0f} ms, {len(tl['tracks'].get('video', []))} video / {len(tl['tracks'].get('audio', []))} audio tracks"


def path_mapping(call):
    premiere, _ = _imp()
    if not premiere.is_remote():
        return ("skip", "Premiere is on this machine: no path translation")
    if not premiere.PATHS:
        raise AssertionError(f'remote host but no "paths" in {premiere.CONFIG_PATH}: file paths cannot reach Premiere')
    src, dst = premiere.PATHS[0]
    sample = src + "probe.mp4"
    mapped = premiere.map_path(sample)
    if not mapped.startswith(dst):
        raise AssertionError(f"{sample} mapped to {mapped}")
    return f"{sample} -> {mapped}"


CHECKS = [
    ("bridge where", where, {"mutates": False}),
    ("bridge ping x100", ping_latency, {"mutates": False}),
    ("bridge evaluate x100", evaluate_latency, {"mutates": False}),
    ("bridge batch vs singles", batch_vs_singles, {"mutates": False}),
    ("bridge stats", bridge_stats, {"mutates": False}),
    ("bridge timeline read", timeline_read, {"mutates": False}),
    ("bridge remote path map", path_mapping, {"mutates": False}),
]
