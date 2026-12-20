"""Latency of the instant-command path over tests/fixtures/fastpath_corpus.txt.

Everything outside our own code is stubbed (window lists, subprocesses, D-Bus), and the stubs count their calls,
so the numbers are our own CPU work plus how many external calls the hot path would have made.

    python3 tests/bench_fastpath.py            # p50 / p95 / max per entry point, and external calls
"""
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
CORPUS = ROOT / "tests" / "fixtures" / "fastpath_corpus.txt"

WINDOWS = [{"address": f"0x{i}", "class": c, "title": t, "at": [0, 0], "size": [800, 600], "workspace": "1", "recent": i}
           for i, (c, t) in enumerate([("kitty", "~"), ("google-chrome", "YouTube - Google Chrome"), ("discord", "Discord"),
                                       ("Claude", "Claude"), ("spotify", "Spotify"), ("firefox", "Mozilla Firefox"),
                                       ("code", "nimbusd.py - Code"), ("nautilus", "Downloads")])]


def corpus() -> list[str]:
    return [l.strip() for l in CORPUS.read_text(encoding="utf-8").splitlines() if l.strip()]


class Calls:
    def __init__(self):
        self.n = {}

    def hit(self, k):
        self.n[k] = self.n.get(k, 0) + 1


def stubs(calls: Calls):
    """Stub the lowest layer (hyprctl, D-Bus, processes) so the hot-path caches stay in play and every external
    call is counted. Fake clients look like `hyprctl clients -j`."""
    import desktop
    import nimbusd
    import quick

    clients = [{"address": w["address"], "class": w["class"], "title": w["title"], "at": w["at"], "size": w["size"],
                "workspace": {"name": w["workspace"]}, "focusHistoryID": w["recent"], "mapped": True} for w in WINDOWS]

    def hypr(*a):
        calls.hit("hyprctl")
        return list(clients)

    def sp_run(cmd, *a, **k):
        calls.hit("process:" + str(cmd[0] if isinstance(cmd, (list, tuple)) else cmd))
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    def run(*a, **k):
        calls.hit("dbus/run")
        return ""

    def sh(*a, **k):
        calls.hit("quick.sh")
        return ""

    return [mock.patch.object(subprocess, "run", sp_run), mock.patch.object(subprocess, "Popen", lambda *a, **k: calls.hit("popen")),
            mock.patch.object(desktop, "hypr", hypr), mock.patch.object(desktop, "SESSION", "hyprland"),
            mock.patch.object(nimbusd, "run", run), mock.patch.object(quick, "sh", sh),
            mock.patch.object(nimbusd.shutil, "which", lambda x: "/usr/bin/flatpak" if x == "flatpak" else None)]


def measure(fn, phrases, rounds=5, cold=False):
    """Best of `rounds` per phrase; cold=True empties the regex cache first (the first request after a start)."""
    import re
    ts = []
    clock = time.process_time if cold else time.perf_counter  # cold: our own CPU work, not the load of a busy box
    for p in phrases:
        best = 1e9
        for _ in range(rounds):
            if cold:
                re.purge()
            t0 = clock()
            try:
                fn(p)
            except Exception:  # noqa: BLE001
                pass
            best = min(best, clock() - t0)
        ts.append(best * 1000)
    ts.sort()
    return {"p50": statistics.median(ts), "p95": ts[int(len(ts) * 0.95) - 1], "max": ts[-1], "mean": statistics.fmean(ts)}


def main() -> dict:
    import nimbusd
    try:
        import hotpath
    except ImportError:  # the code before the latency work
        hotpath = type("NoHotpath", (), {})
    calls = Calls()
    ps = stubs(calls)
    for p in ps:
        p.start()
    try:
        up, down = SimpleNamespace(up=True), nimbusd._NoBridge()
        phrases = corpus()
        out = {}
        for name, fn in (("fast_path(bridge up)", lambda t: nimbusd.fast_path(t, up)),
                         ("fast_path(no bridge)", lambda t: nimbusd.fast_path(t, down)),
                         ("voice check + task (2x fast_path)", lambda t: (nimbusd.fast_path(t, down), nimbusd.fast_path(t, up))),
                         ("looks_like_command", lambda t: nimbusd.looks_like_command(t, up)),
                         ("quick.match", lambda t: nimbusd.quick.match(t)),
                         ("COMMAND.match", lambda t: nimbusd.COMMAND.match(t))):
            out[name] = measure(fn, phrases)
            calls.n.clear()  # external calls: one pass, each phrase a separate utterance (nothing remembered from the last)
            for p in phrases:
                if hasattr(hotpath, "forget_recent"):
                    hotpath.forget_recent()
                try:
                    fn(p)
                except Exception:  # noqa: BLE001
                    pass
            out[name]["external_calls_per_phrase"] = {k: round(v / len(phrases), 2) for k, v in sorted(calls.n.items())}
        calls.n.clear()
        hotpath.forget_recent() if hasattr(hotpath, "forget_recent") else None
        out["fast_path COLD cache"] = measure(lambda t: nimbusd.fast_path(t, up), phrases, rounds=1, cold=True)
        out["fast_path COLD cache"]["external_calls_per_phrase"] = {k: round(v / len(phrases), 2) for k, v in calls.n.items()}
        return out
    finally:
        for p in reversed(ps):
            p.stop()


if __name__ == "__main__":
    for k, v in main().items():
        print(f"{k:24s} p50 {v['p50']:7.3f} ms  p95 {v['p95']:7.3f} ms  max {v['max']:7.3f} ms  mean {v['mean']:7.3f}  ext {v['external_calls_per_phrase']}")
