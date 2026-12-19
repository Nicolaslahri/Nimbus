#!/usr/bin/env python3
"""Live speed benchmark: sends phrases to the RUNNING bar and times what the daemon logs.

    python3 tools/bench_live.py                       # the safe phrases in tools/bench_phrases.tsv
    python3 tools/bench_live.py --all                 # also the ones that touch the screen (go back, close tab, mute, timers)
    python3 tools/bench_live.py --only volume --repeat 3
    python3 tools/bench_live.py --json after.json --compare before.json

It never starts or stops the daemon or the bar. It sends each phrase with
`qs -p <shell> ipc call nimbus ask "<phrase>"` (the same call the hotkeys use), tails the daemon's log and stamps each line
with the time it ARRIVES (the log's own clock has 1 s resolution, far too coarse for a 10 ms command). Per phrase it reports:

    first   ms from sending to the first status / step / say (the first thing the user sees)
    exit    ms from sending to the exit event; "ms" is the daemon's own figure for the same task
    model   whether a model call happened (a "think" event)
    steps   visible steps, shots screenshots taken, labels the step labels

Tiers (tools/bench_phrases.tsv): `instant` must finish inside its budget with no model call (exit 1 otherwise);
`model` is judged on first feedback and only reported as SLOW, never fails the run.
Timing starts just before `qs ipc` is spawned, so it includes the IPC call (about 20-40 ms) the user also waits for.
Volume phrases save the volume and mute state first and put them back at the end.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SHELL = os.environ.get("NIMBUS_SHELL") or os.path.join(os.path.dirname(HERE), "shell")
DEFAULT_LOG = os.environ.get("NIMBUS_LOG") or os.path.join(
    os.environ.get("XDG_CACHE_HOME", os.path.join(os.path.expanduser("~"), ".cache")), "nimbus.log")
DEFAULT_PHRASES = os.path.join(HERE, "bench_phrases.tsv")
SINK = "@DEFAULT_AUDIO_SINK@"
FEEDBACK = ("status", "step", "say")
LINE = re.compile(r"^(?:\d\d-\d\d \d\d:\d\d:\d\d )?(\{.*\})\s*$")


# ---------------------------------------------------------------- pure helpers (tested in tests/test_bench_live.py)

def parse_phrases(text: str) -> list[dict]:
    """TSV: phrase <TAB> tier (instant|model) <TAB> budget_ms <TAB> flags (comma list: risky, volume). # comments."""
    out = []
    for n, raw in enumerate(text.splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        cols = [c.strip() for c in raw.split("\t")]
        if len(cols) < 3 or cols[1] not in ("instant", "model") or not cols[2].isdigit():
            raise ValueError(f"line {n}: want 'phrase<TAB>instant|model<TAB>budget_ms[<TAB>flags]', got {raw!r}")
        flags = {f for f in (cols[3] if len(cols) > 3 else "").split(",") if f}
        out.append({"phrase": cols[0], "tier": cols[1], "budget_ms": int(cols[2]), "risky": "risky" in flags,
                    "volume": "volume" in flags})
    return out


def parse_log_line(line: str) -> dict | None:
    """One log line to {"ev", "data"}, or None for anything that is not an event."""
    m = LINE.match(line.strip())
    if not m:
        return None
    try:
        o = json.loads(m.group(1))
    except ValueError:
        return None
    return o if isinstance(o, dict) and "ev" in o else None


def summarize(events: list[tuple[float, dict]], t_send: float) -> dict:
    """events: [(arrival time, event)] for one phrase, t_send on the same clock. Everything in ms from t_send."""
    ms = lambda t: round((t - t_send) * 1000, 1)  # noqa: E731
    first = next((ms(t) for t, e in events if e["ev"] in FEEDBACK), None)
    done = next(((ms(t), e) for t, e in events if e["ev"] == "exit"), None)
    exit_data = (done[1].get("data") or {}) if done else {}
    steps = [str((e.get("data") or {}).get("label", "")) for _, e in events if e["ev"] == "step"]
    return {"first_ms": first, "exit_ms": done[0] if done else None, "daemon_ms": exit_data.get("ms"),
            "ok": exit_data.get("ok") if done else None, "error": exit_data.get("error", ""),
            "model": any(e["ev"] == "think" for _, e in events),
            "steps": len(steps), "shots": sum(e["ev"] == "screenshot" for _, e in events), "labels": steps,
            "say": next((str(e.get("data")) for _, e in events if e["ev"] == "say"), "")}


def judge(case: dict, s: dict) -> tuple[str, list[str]]:
    """PASS / FAIL / SLOW and the reasons. instant: exit inside budget, no model. model: first feedback inside budget."""
    why = []
    if s["exit_ms"] is None:
        return "FAIL", ["no exit event before the timeout"]
    if case["tier"] == "instant":
        if s["exit_ms"] > case["budget_ms"]:
            why.append(f"exit {s['exit_ms']:.0f} ms over budget {case['budget_ms']} ms")
        if s["model"]:
            why.append("used the model")
        if s["shots"]:
            why.append(f"{s['shots']} screenshot(s)")
        if any("clear" in lab.lower() for lab in s["labels"]):
            why.append("visible 'Clear drawing' step")
        return ("FAIL" if why else "PASS"), why
    if s["first_ms"] is None or s["first_ms"] > case["budget_ms"]:
        why.append(f"first feedback {s['first_ms']} ms over {case['budget_ms']} ms")
    if any(not lab.strip() or lab.strip() in ("Draw “”", 'Draw ""') for lab in s["labels"]):
        why.append("empty step label")
    return ("SLOW" if why else "PASS"), why


def compare(rows: list[dict], before: list[dict]) -> dict[str, str]:
    """A delta text per phrase against an earlier --json run."""
    old = {r["phrase"]: r for r in before}
    out = {}
    for r in rows:
        o = old.get(r["phrase"])
        if not o or o.get("exit_ms") is None or r.get("exit_ms") is None:
            out[r["phrase"]] = "new"
            continue
        d = r["exit_ms"] - o["exit_ms"]
        out[r["phrase"]] = f"{d:+.0f} ms ({o['exit_ms']:.0f} -> {r['exit_ms']:.0f})"
    return out


# ---------------------------------------------------------------- talking to the bar and the log

class LogTail:
    """Reads new lines of the daemon's log, stamping each with its arrival time (time.monotonic())."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.f = open(path, "r", encoding="utf-8", errors="replace")
        self.f.seek(0, os.SEEK_END)
        self.buf = ""

    def poll(self) -> list[tuple[float, dict]]:
        chunk = self.f.read()
        now = time.monotonic()
        if not chunk:
            try:  # rotated at 5 MB: start the new file
                if os.stat(self.path).st_size < self.f.tell():
                    self.f.close()
                    self.f = open(self.path, "r", encoding="utf-8", errors="replace")
            except OSError:
                pass
            return []
        self.buf += chunk
        *lines, self.buf = self.buf.split("\n")
        return [(now, e) for e in map(parse_log_line, lines) if e]


def send(shell: str, phrase: str) -> float:
    """Sends the phrase and returns time.monotonic() from just before the spawn; raises RuntimeError when qs ipc fails."""
    t = time.monotonic()
    r = subprocess.run(["qs", "-p", shell, "ipc", "call", "nimbus", "ask", phrase], capture_output=True, text=True, timeout=10, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"qs ipc failed ({r.returncode}): {(r.stderr or r.stdout).strip()[:300]}")
    return t


def run_phrase(case: dict, tail: LogTail, shell: str, timeout: float) -> dict:
    while tail.poll():  # let the previous task's last lines pass
        time.sleep(0.05)
    time.sleep(0.25)
    tail.poll()
    t_send = send(shell, case["phrase"])
    events: list[tuple[float, dict]] = []
    deadline = t_send + timeout
    while time.monotonic() < deadline:
        got = tail.poll()
        events += got
        if any(e["ev"] == "exit" for _, e in got):
            time.sleep(0.15)  # a trailing result / card line
            events += tail.poll()
            break
        time.sleep(0.002)
    s = summarize(events, t_send)
    status, why = judge(case, s)
    return {**case, **s, "status": status, "why": why}


# ---------------------------------------------------------------- volume save / restore

def read_volume() -> tuple[float, bool] | None:
    if not shutil.which("wpctl"):
        return None
    out = subprocess.run(["wpctl", "get-volume", SINK], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    m = re.search(r"Volume:\s*([\d.]+)", out)
    return (float(m.group(1)), "MUTED" in out) if m else None


def restore_volume(v: tuple[float, bool] | None) -> None:
    if v:
        subprocess.run(["wpctl", "set-volume", SINK, f"{round(v[0] * 100)}%"], capture_output=True)
        subprocess.run(["wpctl", "set-mute", SINK, "1" if v[1] else "0"], capture_output=True)


# ---------------------------------------------------------------- main

def print_table(rows: list[dict], deltas: dict[str, str] | None = None) -> None:
    w = max(len(r["phrase"]) for r in rows)
    f = lambda v: "-" if v is None else f"{v:.0f}"  # noqa: E731
    print(f"{'phrase':<{w}}  {'tier':<7} {'first':>6} {'exit':>6} {'daemon':>6} {'budget':>6} {'model':>5} {'steps':>5} {'shots':>5}  result")
    for r in rows:
        extra = f"   {deltas[r['phrase']]}" if deltas and r["phrase"] in deltas else ""
        print(f"{r['phrase']:<{w}}  {r['tier']:<7} {f(r['first_ms']):>6} {f(r['exit_ms']):>6} {f(r['daemon_ms']):>6} "
              f"{r['budget_ms']:>6} {'yes' if r['model'] else 'no':>5} {r['steps']:>5} {r['shots']:>5}  {r['status']}{extra}")
        for x in r["why"]:
            print(f"{'':<{w}}    - {x}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--phrases", default=DEFAULT_PHRASES)
    ap.add_argument("--shell", default=DEFAULT_SHELL, help="the bar's shell folder (default $NIMBUS_SHELL or ../shell)")
    ap.add_argument("--log", default=DEFAULT_LOG, help="the daemon's log (default ~/.cache/nimbus.log)")
    ap.add_argument("--all", action="store_true", help="include phrases that touch the screen or sound (risky)")
    ap.add_argument("--only", default="", help="only phrases containing this text")
    ap.add_argument("--tier", choices=("instant", "model"), help="only this tier")
    ap.add_argument("--repeat", type=int, default=1, help="run each phrase this many times (the median is reported)")
    ap.add_argument("--timeout", type=float, default=40.0, help="seconds to wait for a phrase to finish")
    ap.add_argument("--json", help="write the rows here")
    ap.add_argument("--compare", help="an earlier --json file: print the change in exit time")
    ap.add_argument("--list", action="store_true", help="show the phrases that would run and stop")
    args = ap.parse_args(argv)

    cases = parse_phrases(open(args.phrases, encoding="utf-8").read())
    cases = [c for c in cases if (args.all or not c["risky"]) and args.only in c["phrase"] and (not args.tier or c["tier"] == args.tier)]
    if not cases:
        print("no phrases selected (risky ones need --all)")
        return 2
    if args.list:
        for c in cases:
            print(f"{c['tier']:<7} {c['budget_ms']:>5}  {c['phrase']}")
        return 0
    if not shutil.which("qs"):
        print("qs (Quickshell) is not on PATH: this needs the running bar")
        return 2
    if not os.path.exists(args.log):
        print(f"no log at {args.log}: is the daemon running?")
        return 2

    saved = read_volume() if any(c["volume"] or "volume" in c["phrase"] or "awaaz" in c["phrase"] for c in cases) else None
    tail = LogTail(args.log)
    rows = []
    try:
        for c in cases:
            runs = []
            for _ in range(max(1, args.repeat)):
                try:
                    runs.append(run_phrase(c, tail, args.shell, args.timeout))
                except (RuntimeError, subprocess.TimeoutExpired) as e:
                    print(f"{e}\nThe bar did not take the phrase: is it running with this shell path ({args.shell})? Stopping.")
                    return 2
            runs.sort(key=lambda r: r["exit_ms"] if r["exit_ms"] is not None else 1e9)
            rows.append(runs[len(runs) // 2])
    finally:
        restore_volume(saved)

    deltas = None
    if args.compare:
        deltas = compare(rows, json.load(open(args.compare, encoding="utf-8")))
    print_table(rows, deltas)
    bad = [r for r in rows if r["status"] == "FAIL"]
    slow = [r for r in rows if r["status"] == "SLOW"]
    print(f"\n{len(rows) - len(bad) - len(slow)} passed, {len(bad)} failed, {len(slow)} slow (model tier, first feedback over budget)")
    if args.json:
        json.dump(rows, open(args.json, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
