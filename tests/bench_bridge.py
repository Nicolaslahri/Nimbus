"""Round-trip benchmark for the browser bridge against a fake extension (not a unit test: run it by hand).

    python3 tests/bench_bridge.py [baseline_nimbusd.py]

With a baseline file (e.g. `git show bb803a5:nimbusd.py > /tmp/nimbusd_base.py`) it runs the old Bridge and the old
always-full-scan extension behaviour next to the new ones. Extension-side costs (ipc_ms, scan_ms) are MODELLED, not
measured in a real browser; the Python side (framing, JSON, sockets, threads) is real."""
import importlib.util
import os
import statistics as st
import sys
import tempfile
import time

os.environ.setdefault("XDG_CACHE_HOME", tempfile.mkdtemp())
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
import nimbusd  # noqa: E402
from fake_bridge_peer import FakePeer, free_port  # noqa: E402


def load_baseline(path):
    spec = importlib.util.spec_from_file_location("nimbusd_base", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def setup(mod, legacy, ipc, scan, n=150):
    b = mod.Bridge(free_port())
    p = FakePeer(b.port, ipc_ms=ipc, scan_ms=scan, n_elements=n)
    p.legacy = legacy
    p.connect()
    while not b.up:
        time.sleep(0.005)
    return b, p


def read_state(b):
    return b.state(max=150) if hasattr(b, "state") else b.call("state", timeout=4, max=150)


def task(b):
    """What one agent task does: read the page, act, read again, ... (7 round trips, 4 page reads)."""
    read_state(b); b.call("click", n=3)
    read_state(b); b.call("type", n=5, text="lo-fi", enter=True)
    read_state(b); b.call("scroll", dy=700)
    read_state(b)


def idle_reads(b):
    """The agent looks at a page that did not change between turns (waiting, thinking, a screenshot-only step)."""
    for _ in range(4):
        read_state(b)


def timeit(fn, b, reps):
    xs = []
    for _ in range(reps):
        t = time.perf_counter(); fn(b); xs.append((time.perf_counter() - t) * 1000)
    return st.median(xs), min(xs)


def main():
    mods = [("new", nimbusd, False)]
    if len(sys.argv) > 1:
        mods.insert(0, ("old", load_baseline(sys.argv[1]), True))
    print("A. Python-side overhead only (peer answers instantly, 150 elements = %d-byte page state)" % len(
        __import__("json").dumps({"elements": FakePeer(0).page.elements(150)})))
    for name, mod, legacy in mods:
        b, p = setup(mod, legacy, 0, 0)
        for op, kw in (("state", None), ("click", dict(n=3)), ("type", dict(n=5, text="lo-fi", enter=True))):
            f = (lambda b: read_state(b)) if kw is None else (lambda b, op=op, kw=kw: b.call(op, **kw))
            med, _ = timeit(f, b, 300)
            print(f"   {name:4} {op:6} median {med:6.2f} ms")
        p.close()
    for ipc, scan, label in ((3, 40, "light page: ipc 3 ms, full scan 40 ms"), (5, 150, "heavy page: ipc 5 ms, full scan 150 ms")):
        print(f"B. modelled extension, {label}")
        for title, fn, reps in (("task of 7 calls, page changes after every action", task, 20),
                                ("4 page reads, page unchanged", idle_reads, 20)):
            for name, mod, legacy in mods:
                b, p = setup(mod, legacy, ipc, scan)
                med, _ = timeit(fn, b, reps)
                print(f"   {name:4} {title:50} median {med:7.1f} ms   full scans {p.scans / (reps):.1f}/run")
                p.close()


if __name__ == "__main__":
    main()
