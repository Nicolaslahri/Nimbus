"""Latency of back-to-back tasks through Daemon.take_brain/release_brain with the mock CLI (not a unit test).
  python3 tests/bench_claude_latency.py [repo_dir]     repo_dir defaults to this checkout; point it at an older
  checkout to get the 'before' numbers. Prints the wait for the first answer of each task, in ms."""
import os
import sys
import tempfile
import threading
import time

repo = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, repo)
os.environ.update(MOCK_SPAWN_MS="1500", MOCK_TURN_MS="300", MOCK_LOG=tempfile.mktemp())
import nimbusd  # noqa: E402

MOCK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mock_claude.py")
nimbusd.claude_command = lambda: [sys.executable, MOCK]


class Scr:
    iw, ih = 1920, 1080
    def layout_desc(self): return "one monitor"


d = nimbusd.Daemon.__new__(nimbusd.Daemon)
d.cfg, d.screen, d.spare, d.spare_lock, d.model = {"model": "claude-sonnet-5-5"}, Scr(), None, threading.Lock(), "claude-sonnet-5-5"
d.warm(d.model)
time.sleep(float(os.environ.get("BENCH_IDLE", "4")))  # idle: the daemon has been up a while
rows = []
for gap in (4, 0.5, 0.5, 4, 0.5):
    t0 = time.time()
    b = d.take_brain(d.model)
    b.ask([{"type": "text", "text": "{}"}])       # turn 1
    first = (time.time() - t0) * 1000
    b.ask([{"type": "text", "text": "{}"}])       # turn 2
    getattr(d, "release_brain", lambda b, m: b.close())(b, d.model)
    rows.append((gap, first))
    time.sleep(gap)
print("gap_before_next_s  first_answer_ms")
for g, f in rows:
    print(f"{g:>6}  {f:8.0f}")
print("mean first-answer ms: %.0f" % (sum(f for _, f in rows) / len(rows)))
time.sleep(2)
log = open(os.environ["MOCK_LOG"]).read().splitlines()
print("processes started:", sum('"start"' in x for x in log), " model turns (incl. warm-ups):", sum('"turn"' in x for x in log))
for b in (d.spare,):
    if b: b.close()
