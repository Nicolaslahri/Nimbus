"""Windows system-info helpers: process names, top CPU/RAM users, and GPU users on any vendor.

Pure functions parse text so they can be unit-tested on Linux; the callers in quick.py pick the platform.
"""
from __future__ import annotations

import ntpath
import os
import re
import shutil
import subprocess
import sys
import threading
import time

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

# winfix-r2:sys-com  speed: nvidia-smi says [N/A] for every process on WDDM, so remember that and skip it; read the GPU
# memory counters through PDH (ctypes, ~10 ms) instead of starting PowerShell + Get-Counter (~2 s); cache the answers.
_TTL = 3.0
_cache: dict = {}
_lock = threading.Lock()
_SMI_NA_UNTIL = 0.0  # nvidia-smi reported no per-process memory: do not run it again for a while


def _cached(key, fn):
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (time.monotonic(), val)
    return val


def decode_out(b) -> str:
    """Program output as text: UTF-8, bad bytes replaced (never the console code page, never raises)."""
    if isinstance(b, str):
        return b
    return (b or b"").decode("utf-8", "replace")


_PID_IN_INSTANCE = re.compile(r"pid_(\d+)")


def pdh_gpu_memory() -> dict[int, int] | None:
    """{pid: MB} of dedicated GPU memory per process from the PDH counter `\\GPU Process Memory(*)\\Dedicated Usage`,
    or None when PDH is unavailable (not Windows, old Windows, no GPU counters)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        pdh = ctypes.WinDLL("pdh")

        class Val(ctypes.Structure):
            _fields_ = [("CStatus", ctypes.c_ulong), ("big", ctypes.c_longlong)]

        class Item(ctypes.Structure):
            _fields_ = [("name", ctypes.c_wchar_p), ("v", Val)]

        q, c = ctypes.c_void_p(), ctypes.c_void_p()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(q)) != 0:
            return None
        try:
            if pdh.PdhAddEnglishCounterW(q, "\\GPU Process Memory(*)\\Dedicated Usage", 0, ctypes.byref(c)) != 0:
                return None
            if pdh.PdhCollectQueryData(q) != 0:  # a memory (not rate) counter: one sample is enough
                return None
            size, count = ctypes.c_ulong(0), ctypes.c_ulong(0)
            pdh.PdhGetFormattedCounterArrayW(c, 0x400, ctypes.byref(size), ctypes.byref(count), None)  # PDH_FMT_LARGE
            if not size.value:
                return None
            buf = ctypes.create_string_buffer(size.value)
            if pdh.PdhGetFormattedCounterArrayW(c, 0x400, ctypes.byref(size), ctypes.byref(count), buf) != 0:
                return None
            items = ctypes.cast(buf, ctypes.POINTER(Item))
            out: dict[int, int] = {}
            for i in range(count.value):
                m = _PID_IN_INSTANCE.search(items[i].name or "")
                if m and items[i].v.CStatus in (0, 1):
                    out[int(m.group(1))] = out.get(int(m.group(1)), 0) + items[i].v.big // 1048576
            return out
        finally:
            pdh.PdhCloseQuery(q)
    except Exception:  # noqa: BLE001
        return None


def _gpu_from_counters(counters: dict[int, int]) -> dict[str, int]:
    seen: dict[str, int] = {}
    for pid, mb in counters.items():
        if mb > 0:
            k = proc_name(pid) or f"process {pid}"
            seen[k] = seen.get(k, 0) + mb
    return seen


def _gpu_users_raw() -> dict[str, int]:
    """winfix-r4:models-sys  PDH first (~10 ms); nvidia-smi (a 300 ms process) only when PDH has nothing to say."""
    global _SMI_NA_UNTIL
    counters = pdh_gpu_memory()
    seen = _gpu_from_counters(counters) if counters else {}
    if seen:
        return seen
    exe = shutil.which("nvidia-smi") if time.monotonic() >= _SMI_NA_UNTIL else None
    if exe:
        try:
            r = subprocess.run([exe, "--query-compute-apps=pid,process_name,used_memory",
                                "--format=csv,noheader,nounits"], capture_output=True,
                               timeout=3, creationflags=NO_WINDOW)
            out = decode_out(r.stdout)
            seen = parse_nvidia_apps(out)
            if not seen and out.strip():  # rows came back but all memory was [N/A] (WDDM): stop asking for a while
                _SMI_NA_UNTIL = time.monotonic() + 300
        except (OSError, subprocess.SubprocessError):
            seen = {}
    if not seen and counters is None:
        try:
            import winsys
            r = winsys.ps(_PS_GPU, timeout=8)
            seen = _gpu_from_counters(parse_gpu_counters(r.stdout or ""))
        except Exception:  # noqa: BLE001
            seen = {}
    return seen


def gpu_users(n: int = 3) -> list[tuple[str, str]]:
    """Processes using the most GPU memory: nvidia-smi when it reports memory, else the WDDM counters (any vendor)."""
    seen = _cached("gpu", _gpu_users_raw)
    return [(k, _fmt_mb(v)) for k, v in sorted(seen.items(), key=lambda kv: -kv[1])[:n] if v > 0]


def _clean_name(name: str) -> str:
    return re.sub(r"\.exe$", "", name or "", flags=re.I)


def aggregate_ram(snap: dict) -> dict[str, float]:
    """{name: bytes} summed over processes from a win_ntquery snapshot."""
    agg: dict[str, float] = {}
    for _pid, (name, _cpu, ws) in snap.items():
        n = _clean_name(name)
        if n and n.lower() not in ("system idle process", "idle"):
            agg[n] = agg.get(n, 0) + float(ws)
    return agg


def aggregate_cpu(first: dict, second: dict, dt: float, ncpu: int) -> dict[str, float]:
    """{name: percent of the whole machine} from two snapshots `dt` seconds apart (new pids count from zero)."""
    agg: dict[str, float] = {}
    for pid, (name, t1, _ws) in second.items():
        n = _clean_name(name)
        if not n or n.lower() in ("system idle process", "idle"):
            continue
        t0 = first[pid][1] if pid in first and first[pid][0] == name else t1
        agg[n] = agg.get(n, 0) + max(0.0, t1 - t0) / dt / max(1, ncpu) * 100
    return agg


def _nt_cpu_ram(what: str) -> dict[str, float] | None:
    """cpu_ram via win_ntquery (~5 ms a pass); None when unavailable so the psutil path runs."""
    try:
        import win_ntquery
    except ImportError:
        return None
    first = win_ntquery.snapshot()
    if first is None:
        return None
    if what != "cpu":
        return aggregate_ram(first)
    # winfix-r4:models-sys  the sample window is measured, not assumed: ~60 ms of wall time gives CPU times a stable
    # delta (they tick at 15.6 ms) while the whole cold call stays under 150 ms with the two ~5 ms snapshots
    t0 = time.monotonic()
    time.sleep(0.06)
    second = win_ntquery.snapshot()
    if second is None:
        return None
    dt = max(0.03, time.monotonic() - t0)
    return aggregate_cpu(first, second, dt, os.cpu_count() or 1)


def _cpu_ram_raw(what: str) -> dict[str, float]:
    fast = _nt_cpu_ram(what)  # winfix-r3:sysinfo  one ntdll call per pass instead of psutil.process_iter
    if fast is not None:
        return fast
    try:
        import psutil
    except ImportError:
        return {}
    ncpu = max(1, psutil.cpu_count() or 1)

    def snap() -> dict:
        # One pass with attrs: psutil reads each process once (oneshot) instead of one syscall per question.
        out = {}
        for p in psutil.process_iter(["name", "memory_info", "cpu_times"] if what == "cpu" else ["name", "memory_info"]):
            try:
                i = p.info
                name = re.sub(r"\.exe$", "", i.get("name") or "", flags=re.I)
                if not name or name.lower() in ("system idle process", "idle"):
                    continue
                if what == "cpu":
                    t = i.get("cpu_times")
                    out[p.pid] = (name, (t.user + t.system) if t else 0.0)
                else:
                    m = i.get("memory_info")
                    out[p.pid] = (name, float(m.rss) if m else 0.0)
            except Exception:  # noqa: BLE001
                continue
        return out
    first = snap()
    agg: dict[str, float] = {}
    if what == "cpu":
        t0 = time.monotonic()
        time.sleep(0.12)
        second = snap()
        dt = max(0.05, time.monotonic() - t0)
        for pid, (name, t1) in second.items():
            if pid in first:
                agg[name] = agg.get(name, 0) + max(0.0, t1 - first[pid][1]) / dt / ncpu * 100
    else:
        for name, v in first.values():
            agg[name] = agg.get(name, 0) + v
    return agg


def cpu_ram_users(what: str, n: int = 3) -> list[tuple[str, str]]:
    """Top processes by CPU share (percent of the whole machine) or memory, grouped by name, via psutil."""
    agg = _cached(what, lambda: _cpu_ram_raw(what))
    best = [(k, v) for k, v in sorted(agg.items(), key=lambda kv: -kv[1])[:n] if v > 0]
    if what == "cpu":
        return [(k, f"{v:.0f}%") for k, v in best]
    return [(k, _fmt_mb(v / 1048576)) for k, v in best]
