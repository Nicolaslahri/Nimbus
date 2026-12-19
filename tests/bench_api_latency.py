"""Time to first action of ApiBrain against the fake server: python3 tests/bench_api_latency.py [repo_dir].

Run it in two checkouts (before/after) to compare. accept_ms stands in for the TCP+TLS handshake of a remote API
(localhost has almost none), ttft_ms for server prompt processing, token_ms for generation speed. Prints JSON."""
import json
import os
import statistics
import sys
import time

repo = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, repo)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
import nimbusd  # noqa: E402
from fake_openai import Server  # noqa: E402

ACCEPT_MS = int(os.environ.get("ACCEPT_MS", 60))
TTFT_MS, TOKEN_MS = 80, 15
TASKS, TURNS = 4, 4
IMG = {"type": "image", "source": {"media_type": "image/jpeg", "data": "A" * 200000}}  # ~150 KB screenshot


def main():
    srv = Server(token_ms=TOKEN_MS, accept_ms=ACCEPT_MS, ttft_ms=TTFT_MS).start()
    firsts, totals = [], []
    t_all = time.time()
    for _ in range(TASKS):
        prov = {"id": "t", "name": "t", "url": srv.url, "model": "m", "vision": True}
        b = nimbusd.ApiBrain(prov, None, system="SYS " * 500)
        for _ in range(TURNS):
            t0, first = time.time(), []
            b.ask([IMG, {"type": "text", "text": "{}"}], lambda a: first.append(time.time()) if not first else None)
            firsts.append((first[0] - t0) * 1000)
            totals.append((time.time() - t0) * 1000)
        b.close()
    out = {"repo": repo, "turns": len(firsts), "connections": srv.connections,
           "first_action_ms_median": round(statistics.median(firsts)), "first_action_ms_mean": round(statistics.mean(firsts)),
           "turn_ms_median": round(statistics.median(totals)), "wall_s": round(time.time() - t_all, 2)}
    print(json.dumps(out), flush=True)
    os._exit(0)


main()
