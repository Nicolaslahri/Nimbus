"""Windows system-info helpers: process names, top CPU/RAM users, and GPU users on any vendor.

Pure functions parse text so they can be unit-tested on Linux; the callers in quick.py pick the platform.
"""
from __future__ import annotations

import ntpath
import re
import shutil
import subprocess
import sys

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # creationflags must stay 0 off Windows


def proc_name(pid: int, fallback: str = "") -> str:
    """Friendly process name: psutil first, else the file name from a Windows path (which may hold spaces)."""
    try:
        import psutil
        n = psutil.Process(pid).name()
        if n:
            return re.sub(r"\.exe$", "", n, flags=re.I)
    except Exception:
        pass
    base = ntpath.basename((fallback or "").strip().strip('"').replace("/", "\\"))
    return re.sub(r"\.exe$", "", base, flags=re.I) or fallback


def _fmt_mb(v: float) -> str:
    return f"{v / 1024:.1f} GB" if v >= 1024 else f"{v:.0f} MB"


def parse_nvidia_apps(text: str) -> dict[str, int]:
    """Parse `--query-compute-apps=pid,process_name,used_memory` (csv, no units). `[N/A]` memory (WDDM) is skipped."""
    seen: dict[str, int] = {}
    for line in text.splitlines():
        parts = [x.strip() for x in line.rsplit(",", 1)[0].split(",", 1)] if line.count(",") >= 2 else []
        if len(parts) != 2:
            continue
        mem = line.rsplit(",", 1)[1].strip()
        try:
            pid, mb = int(parts[0]), int(mem)
        except ValueError:
            continue
        k = proc_name(pid, parts[1])
        seen[k] = seen.get(k, 0) + mb
    return seen


def parse_gpu_counters(text: str) -> dict[int, int]:
    """Parse 'pid,bytes' lines from the GPU Process Memory counters into {pid: MB}, summing duplicates."""
    out: dict[int, int] = {}
    for line in text.splitlines():
        m = re.match(r"\s*(\d+)\s*,\s*(\d+)", line)
        if m:
            out[int(m.group(1))] = out.get(int(m.group(1)), 0) + int(m.group(2)) // 1048576
    return out


_PS_GPU = (
    "$ErrorActionPreference='SilentlyContinue';"
    "(Get-Counter '\\GPU Process Memory(*)\\Dedicated Usage').CounterSamples | "
    "ForEach-Object { if ($_.InstanceName -match 'pid_(\\d+)') { \"$($Matches[1]),$([int64]$_.CookedValue)\" } }"
)


def gpu_users(n: int = 3) -> list[tuple[str, str]]:
    """Processes using the most GPU memory: nvidia-smi when it reports memory, else the WDDM counters (any vendor)."""
    seen: dict[str, int] = {}
    exe = shutil.which("nvidia-smi")
    if exe:
        try:
            out = subprocess.run([exe, "--query-compute-apps=pid,process_name,used_memory",
                                  "--format=csv,noheader,nounits"], capture_output=True, text=True,
                                 timeout=3, creationflags=NO_WINDOW, encoding="utf-8", errors="replace").stdout
            seen = parse_nvidia_apps(out)
        except (OSError, subprocess.SubprocessError):
            seen = {}
    if not seen:
        try:
            import winsys
            r = winsys.ps(_PS_GPU, timeout=8)
            for pid, mb in parse_gpu_counters(r.stdout or "").items():
                if mb > 0:
                    k = proc_name(pid) or f"process {pid}"
                    seen[k] = seen.get(k, 0) + mb
        except Exception:
            pass
    return [(k, _fmt_mb(v)) for k, v in sorted(seen.items(), key=lambda kv: -kv[1])[:n] if v > 0]


def cpu_ram_users(what: str, n: int = 3) -> list[tuple[str, str]]:
    """Top processes by CPU share (percent of the whole machine) or memory, grouped by name, via psutil."""
    try:
        import psutil
    except ImportError:
        return []
    agg: dict[str, float] = {}
    procs = []
    for p in psutil.process_iter(["name"]):
        try:
            if what == "cpu":
                p.cpu_percent(None)
            procs.append(p)
        except Exception:
            continue
    if what == "cpu":
        import time
        time.sleep(0.3)
    for p in procs:
        try:
            v = p.cpu_percent(None) / max(1, psutil.cpu_count() or 1) if what == "cpu" else p.memory_info().rss
            name = re.sub(r"\.exe$", "", p.info.get("name") or "", flags=re.I)
            if name and name.lower() not in ("system idle process", "idle"):
                agg[name] = agg.get(name, 0) + v
        except Exception:
            continue
    best = [(k, v) for k, v in sorted(agg.items(), key=lambda kv: -kv[1])[:n] if v > 0]
    if what == "cpu":
        return [(k, f"{v:.0f}%") for k, v in best]
    return [(k, _fmt_mb(v / 1048576)) for k, v in best]
