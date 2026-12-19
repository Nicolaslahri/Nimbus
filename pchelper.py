"""PC helper: "why is my PC slow", "free up space", "is my internet down", battery and update checks.

Every check answers with a card ({"type": "helper"}: meter rows, findings, buttons) and a short spoken line.
Nothing here changes the PC by itself. Anything that closes a program or deletes files first becomes a *proposal*
(an opaque token kept in PENDING): the card then asks "are you sure?" with exactly what would go, and only the
second click (pc_do) acts. The paths and names that get acted on come from the proposal, never from the click.

Linux reads /proc, /sys and a few standard tools; Windows asks PowerShell (winsys.ps). The diagnosis rules are plain
functions over plain dicts, so tests can feed them numbers.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

WIN = sys.platform.startswith("win")
HOME = os.path.expanduser("~")
NO_WINDOW = 0x08000000 if WIN else 0
GB = 1024 ** 3


# ================================================================ small helpers

def run_cmd(cmd: list[str], timeout: float = 6) -> str:
    """stdout of a command, or "" when it is missing, fails to start or times out."""
    exe = shutil.which(cmd[0])
    if not exe:
        return ""
    try:
        kw = {"creationflags": NO_WINDOW} if WIN else {}
        r = subprocess.run([exe, *cmd[1:]], capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, **kw)
        return r.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def ps_json(script: str, timeout: float = 20):
    """Run PowerShell and parse its JSON output (None when it fails)."""
    try:
        import winsys
        out = winsys.ps(script, timeout=timeout).stdout
        return json.loads(out) if out else None
    except Exception:  # noqa: BLE001
        return None


def size_text(n: float) -> str:
    n = max(0.0, float(n))
    if n >= GB:
        return f"{n / GB:.1f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.0f} MB"
    return f"{n / 1024:.0f} KB"


def as_list(x) -> list:
    """PowerShell's ConvertTo-Json gives a bare object for one item and null for none."""
    return [] if x is None else x if isinstance(x, list) else [x]


def card(title: str, icon: str, rows=None, findings=None, actions=None, **extra) -> dict:
    c = {"type": "helper", "title": title, "icon": icon, "rows": rows or [], "findings": findings or [],
         "actions": actions or []}
    c.update(extra)
    return c


def finding(level: str, text: str) -> dict:
    return {"level": level, "text": text}  # level: ok | warn | bad | info


ORDER = {"bad": 0, "warn": 1, "info": 2, "ok": 3}


def worst_first(fs: list[dict]) -> list[dict]:
    return sorted(fs, key=lambda f: ORDER.get(f["level"], 2))


def spoken(fs: list[dict], fallback: str, n: int = 2) -> str:
    bad = [f["text"].rstrip(".") for f in worst_first(fs) if f["level"] in ("bad", "warn")][:n]
    return ". ".join(bad) if bad else fallback


# ================================================================ the words

SLOW = (r"^(?:why (?:is|are) (?:my |the )?(?:pc|computer|laptop|machine|system|desktop|everything|it) (?:so |really |very |being |getting )?"
        r"(?:slow|laggy|lagging|sluggish|freezing|hanging|stuttering|hot|loud|crawling)"
        r"|(?:my )?(?:pc|computer|laptop|machine|system) (?:is|feels|seems|keeps|has been|got) (?:so |really |very |getting )?"
        r"(?:slow|laggy|lagging|sluggish|freezing|hanging|stuttering|crawling)"
        r"|why is everything (?:so )?(?:slow|laggy|lagging)"
        r"|what(?:'s| is) (?:making|slowing)(?: down)? (?:my )?(?:pc|computer|laptop|system|machine)(?: slow)?"
        r"|what(?:'s| is) slowing (?:down )?(?:my )?(?:pc|computer|laptop|system|machine)"
        r"|(?:diagnose|check) (?:why )?(?:my )?(?:pc|computer|laptop|system) (?:is )?(?:slow|lagging|laggy)"
        r"|why (?:is|are) (?:my )?fans? (?:so )?(?:loud|spinning|running))$")
SPACE = (r"^(?:(?:free|clear|make)(?: up)?(?: some| more)?(?: disk| hard drive| drive)? (?:space|storage|room)(?: on (?:my |the )?(?:pc|computer|disk|drive|laptop))?"
         r"|(?:clean|clear) ?up (?:my |the )?(?:disk|drive|pc|computer|laptop|storage|system)"
         r"|disk clean ?up|clean (?:my )?(?:disk|pc|computer|drive)"
         r"|what(?:'s| is) (?:taking|using|eating|hogging|filling)(?: up)?(?: all)?(?: of)?(?: my| the)?(?: disk| drive| hard drive)? (?:space|storage)"
         r"|what(?:'s| is) (?:taking|filling|using)(?: up)? (?:my |the )?(?:disk|drive|storage)"
         r"|where (?:did|has|is) (?:all )?my (?:disk |drive )?(?:space|storage) (?:go|gone)"
         r"|(?:my )?(?:disk|drive|storage|pc|computer) is (?:full|almost full|running out of space)"
         r"|i(?:'m| am) running (?:out of|low on) (?:disk |drive )?(?:space|storage)"
         r"|(?:find|show|list)(?: me)? (?:the )?(?:biggest|largest|heaviest) (?:folders?|directories|files?|things)(?: on my (?:disk|pc|computer))?"
         r"|what(?:'s| is) (?:the )?(?:biggest|largest) (?:folder|directory|thing)(?: on my (?:disk|pc|computer))?)$")
NET = (r"^(?:is (?:my |the )?(?:internet|wi-?fi|network|connection|web|broadband) (?:down|working|up|ok|okay|broken|connected|out|dead|slow)"
       r"|(?:is|are) (?:the )?(?:internet|wi-?fi|network) (?:down|working|up|out)"
       r"|why is (?:my |the )?(?:internet|wi-?fi|network|connection) (?:so |really |very )?(?:slow|down|bad|laggy|not working|dropping|flaky)"
       r"|(?:my )?(?:internet|wi-?fi|network|connection) (?:is |isn't |is not |has stopped |stopped |keeps )?(?:down|not working|working|slow|broken|dead|dropping|cutting out)"
       r"|(?:check|test|diagnose|run|fix) (?:my |the |a |an )?(?:internet|network|wi-?fi|connection)(?: connection| diagnostics?| check| test)?(?: speed)?"
       r"|(?:run |do )?(?:a |an |the )?(?:internet )?speed ?test|how fast is (?:my |the )?(?:internet|wi-?fi|connection|network)"
       r"|network (?:diagnostics?|check|status|test)|am i (?:online|connected)|do i have (?:internet|wi-?fi|a connection))$")
POWER = (r"^(?:(?:battery|power) (?:health|info|information|details|life|stats|report|usage|draw|time)"
         r"|how(?:'s| is) my battery (?:health|life|doing|holding up)|how(?:'s| is) my battery"
         r"|how long (?:will|does|until|is)(?: my)?(?: battery| laptop| pc)?(?: last| left| remaining| until (?:it )?(?:dies|is empty|runs out))"
         r"|how much (?:battery )?(?:time|life|juice)(?: do i have)?(?: left)?|how long (?:until|till) (?:my )?(?:battery|laptop) (?:is |gets )?(?:dies?|dead|empty|full|charged)"
         r"|am i (?:on|running on) (?:battery|ac|power)|is my (?:laptop|pc|computer|battery) (?:charging|plugged in)"
         r"|how much power (?:am i|is my (?:pc|computer|laptop)) (?:using|drawing)|what(?:'s| is) (?:draining|killing|eating) my battery)$")
UPDATES = (r"^(?!.*nimbus)(?:(?:(?:are there|is there|do i have|have i got|got) (?:any )?|any )(?:pending |system |software |package |pc |windows |new )?updates"
           r"(?: available| pending| waiting| to install| for (?:my )?(?:pc|system|computer))?"
           r"|(?:check|show|list|how many)(?: me)?(?: for)?(?: the)?(?: any)?(?: my)? (?:pending |system |software |package |pc |windows |available )?updates"
           r"(?: (?:are )?(?:available|pending|waiting))?"
           r"|(?:pending|available|system|software) updates|what(?:'s| is) (?:out of date|outdated)"
           r"|is my (?:pc|system|computer|software|linux|windows|laptop) up to date|check for (?:system |software |windows |package )?updates)$")
CHECKUP = (r"^(?:(?:run |do |give me |start )?(?:a |an |the )?(?:pc|computer|system|laptop|full) (?:checkup|check-up|check up|health check|health|diagnostics?|diagnosis|scan|tune-?up)"
           r"|(?:check|check up on|look over|scan) (?:my )?(?:pc|computer|system|laptop)(?: health)?|(?:run |do |give me |start )?(?:a |an |the )?health check|diagnose my (?:pc|computer|system|laptop)"
           r"|is (?:everything|my (?:pc|computer|laptop)) (?:ok|okay|fine|healthy))$")
KINDS = [("slow", SLOW), ("space", SPACE), ("net", NET), ("power", POWER), ("updates", UPDATES), ("checkup", CHECKUP)]
KIND_RX = [(k, re.compile(rx, re.I)) for k, rx in KINDS]
LABEL = {"slow": "Checking what's slow", "space": "Looking for space", "net": "Checking the network",
         "power": "Power info", "updates": "Checking updates", "checkup": "PC checkup"}


def match(text: str) -> dict | None:
    """The quick-command dict for a phrase, or None. ("speed test" asks for the bigger download.)"""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?").strip()).lower()
    for kind, rx in KIND_RX:
        if rx.match(t):
            a = {"do": "pc", "what": kind}
            if kind == "net" and re.search(r"speed ?test|how fast", t):
                a["speed"] = True
            return a
    return None


# ================================================================ pending proposals (the ask-first flow)

PENDING: dict[str, dict] = {}
PENDING_LOCK = threading.Lock()
PENDING_TTL = 900


def propose(kind: str, **data) -> str:
    token = secrets.token_hex(5)
    now = time.time()
    with PENDING_LOCK:
        for k in [k for k, v in PENDING.items() if now - v["ts"] > PENDING_TTL]:
            del PENDING[k]
        PENDING[token] = {"kind": kind, "ts": now, **data}
    return token


def take(token: str) -> dict | None:
    """The proposal if it is still fresh (it stays until spent, so the confirm card can be shown)."""
    with PENDING_LOCK:
        p = PENDING.get(str(token))
        if p and time.time() - p["ts"] <= PENDING_TTL:
            return p
    return None


def spend(token: str) -> dict | None:
    """Use a proposal once: a double click on "Yes" cannot act twice."""
    with PENDING_LOCK:
        p = PENDING.pop(str(token), None)
    return p if p and time.time() - p["ts"] <= PENDING_TTL else None


# ================================================================ why is my PC slow

SYSTEM_PROCS = re.compile(
    r"^(?:systemd.*|init|kthreadd|Hyprland|hyprland|quickshell|qs|Xorg|Xwayland|sddm.*|gdm.*|lightdm|kwin.*|plasmashell|"
    r"pipewire.*|wireplumber|pulseaudio|dbus.*|NetworkManager|sshd|login|python[\d.]*|nimbusd.*|claude|node|"
    r"bash|zsh|fish|sh|kitty|foot|alacritty|tmux.*|"
    r"System|System Idle Process|Registry|smss|csrss|wininit|winlogon|services|lsass|svchost|explorer|dwm|fontdrvhost|"
    r"pythonw?|nimbus.*|taskmgr|MsMpEng|SearchHost|ShellExperienceHost|RuntimeBroker|sihost|ctfmon)$", re.I)


def protected(name: str) -> bool:
    return bool(SYSTEM_PROCS.match(re.sub(r"\.exe$", "", name, flags=re.I)))


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _linux_procs() -> dict[int, tuple]:
    out = {}
    page = os.sysconf("SC_PAGE_SIZE")
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            stat = _read(f"/proc/{d}/stat")
            i = stat.rfind(")")
            comm = stat[stat.find("(") + 1:i]
            f = stat[i + 2:].split()
            ticks, rss = int(f[11]) + int(f[12]), int(f[21]) * page
        except (OSError, ValueError, IndexError):
            continue
        io = 0
        try:
            for line in _read(f"/proc/{d}/io").splitlines():
                if line.startswith(("read_bytes", "write_bytes")):
                    io += int(line.split()[1])
        except (OSError, ValueError):
            pass
        out[int(d)] = (comm, ticks, rss, io)
    return out


def _linux_cpu_total() -> tuple[int, int]:
    v = list(map(int, _read("/proc/stat").splitlines()[0].split()[1:]))
    return sum(v), v[3] + v[4]


def _disk_busy_ms() -> dict[str, int]:
    out = {}
    try:
        for line in _read("/proc/diskstats").splitlines():
            c = line.split()
            if re.match(r"^(?:sd[a-z]+|nvme\d+n\d+|vd[a-z]+|mmcblk\d+|xvd[a-z]+)$", c[2]):
                out[c[2]] = int(c[12])
    except (OSError, ValueError, IndexError):
        pass
    return out


def _temps_linux() -> list[tuple[str, float]]:
    merged: dict[str, float] = {}
    base = "/sys/class/hwmon"
    for h in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        try:
            name = _read(f"{base}/{h}/name").strip()
        except OSError:
            continue
        label = {"coretemp": "CPU", "k10temp": "CPU", "zenpower": "CPU", "cpu_thermal": "CPU", "nvme": "SSD",
                 "amdgpu": "GPU", "nouveau": "GPU", "acpitz": "Board"}.get(name)
        if not label:
            continue
        for f in os.listdir(f"{base}/{h}"):
            if re.match(r"^temp\d+_input$", f):
                try:
                    v = int(_read(f"{base}/{h}/{f}")) / 1000
                except (OSError, ValueError):
                    continue
                if 0 < v < 150:
                    merged[label] = max(merged.get(label, 0), v)
    return sorted(merged.items())


def snapshot_linux(interval: float = 0.6) -> dict:
    p1, c1, d1, t1 = _linux_procs(), _linux_cpu_total(), _disk_busy_ms(), time.time()
    time.sleep(interval)
    p2, c2, d2, t2 = _linux_procs(), _linux_cpu_total(), _disk_busy_ms(), time.time()
    dt = max(0.05, t2 - t1)
    cores = os.cpu_count() or 1
    tick = os.sysconf("SC_CLK_TCK")
    cpu_by: dict[str, float] = {}
    ram_by: dict[str, float] = {}
    io_by: dict[str, float] = {}
    for pid, (comm, ticks, rss, io) in p2.items():
        old = p1.get(pid)
        if old:
            cpu_by[comm] = cpu_by.get(comm, 0) + max(0, ticks - old[1]) / tick / dt * 100 / cores
            io_by[comm] = io_by.get(comm, 0) + max(0, io - old[3]) / dt
        ram_by[comm] = ram_by.get(comm, 0) + rss
    mem = {k: int(v) for k, v in re.findall(r"^(\w+):\s+(\d+)", _read("/proc/meminfo"), re.M)}
    total_t, idle_t = c2[0] - c1[0], c2[1] - c1[1]
    busy = {k: (d2[k] - d1[k]) / (dt * 1000) * 100 for k in d2 if k in d1}
    dev = max(busy, key=busy.get) if busy else ""
    try:
        up = float(_read("/proc/uptime").split()[0])
        load = float(_read("/proc/loadavg").split()[0])
    except (OSError, ValueError):
        up, load = 0.0, 0.0
    return {"cpu": round(100 * (1 - idle_t / max(1, total_t))), "cores": cores, "load1": load, "uptime": up,
            "ram_total": mem["MemTotal"] * 1024, "ram_used": (mem["MemTotal"] - mem["MemAvailable"]) * 1024,
            "swap_total": mem.get("SwapTotal", 0) * 1024, "swap_used": (mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) * 1024,
            "disk_busy": min(100, round(busy.get(dev, 0))), "disk_dev": dev,
            "top_cpu": sorted(cpu_by.items(), key=lambda kv: -kv[1])[:5],
            "top_ram": sorted(ram_by.items(), key=lambda kv: -kv[1])[:5],
            "top_disk": sorted(io_by.items(), key=lambda kv: -kv[1])[:3],
            "temps": _temps_linux()}


WIN_SNAP = r"""
$p = @(Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | Where-Object { $_.Name -notin '_Total','Idle' } |
  Select-Object Name,PercentProcessorTime,WorkingSetPrivate,IODataBytesPerSec)
$os = Get-CimInstance Win32_OperatingSystem | Select-Object TotalVisibleMemorySize,FreePhysicalMemory,TotalVirtualMemorySize,FreeVirtualMemory,LastBootUpTime
$d = Get-CimInstance Win32_PerfFormattedData_PerfDisk_PhysicalDisk | Where-Object { $_.Name -eq '_Total' } | Select-Object PercentDiskTime
$c = Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor | Where-Object { $_.Name -eq '_Total' } | Select-Object PercentProcessorTime
$t = @(try { Get-CimInstance -Namespace root/wmi MSAcpi_ThermalZoneTemperature | Select-Object CurrentTemperature } catch { })
@{procs=$p; os=$os; disk=$d; cpu=$c; temp=$t; cores=[Environment]::ProcessorCount; now=(Get-Date).ToUniversalTime().ToString('o')} | ConvertTo-Json -Depth 4 -Compress
"""

EMPTY_SNAP = {"cpu": 0, "cores": 1, "load1": 0.0, "uptime": 0.0, "ram_total": 1, "ram_used": 0, "swap_total": 0, "swap_used": 0,
              "disk_busy": 0, "disk_dev": "", "top_cpu": [], "top_ram": [], "top_disk": [], "temps": []}


def _iso_secs(s: str) -> float | None:
    import calendar
    m = re.search(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)", str(s or ""))
    return calendar.timegm(tuple(map(int, m.groups())) + (0, 0, 0)) if m else None


def parse_win_snapshot(j: dict) -> dict:
    """The PowerShell JSON (see WIN_SNAP) as the same dict snapshot_linux returns."""
    cores = int(j.get("cores") or 1)
    cpu_by: dict[str, float] = {}
    ram_by: dict[str, float] = {}
    io_by: dict[str, float] = {}
    for p in as_list(j.get("procs")):
        name = re.sub(r"#\d+$", "", str(p.get("Name", "?")))
        cpu_by[name] = cpu_by.get(name, 0) + float(p.get("PercentProcessorTime") or 0) / cores
        ram_by[name] = ram_by.get(name, 0) + float(p.get("WorkingSetPrivate") or 0)
        io_by[name] = io_by.get(name, 0) + float(p.get("IODataBytesPerSec") or 0)
    o = j.get("os") or {}
    tot, free = int(o.get("TotalVisibleMemorySize") or 0) * 1024, int(o.get("FreePhysicalMemory") or 0) * 1024
    vtot, vfree = int(o.get("TotalVirtualMemorySize") or 0) * 1024, int(o.get("FreeVirtualMemory") or 0) * 1024
    swap_total = max(0, vtot - tot)
    swap_used = max(0, min(swap_total, (vtot - vfree) - (tot - free)))
    temps = []
    for t in as_list(j.get("temp")):
        k = (float(t.get("CurrentTemperature") or 0) / 10) - 273.15  # tenths of a kelvin
        if 0 < k < 150:
            temps.append(k)
    boot, now = _iso_secs(o.get("LastBootUpTime")), _iso_secs(j.get("now"))
    return {"cpu": round(float((j.get("cpu") or {}).get("PercentProcessorTime") or 0)), "cores": cores, "load1": 0.0,
            "uptime": max(0.0, now - boot) if boot and now else 0.0, "ram_total": tot, "ram_used": max(0, tot - free),
            "swap_total": swap_total, "swap_used": swap_used,
            "disk_busy": min(100, round(float((j.get("disk") or {}).get("PercentDiskTime") or 0))), "disk_dev": "disk",
            "top_cpu": sorted(cpu_by.items(), key=lambda kv: -kv[1])[:5],
            "top_ram": sorted(ram_by.items(), key=lambda kv: -kv[1])[:5],
            "top_disk": sorted(io_by.items(), key=lambda kv: -kv[1])[:3],
            "temps": [("CPU", max(temps))] if temps else []}


def gpu_stats() -> dict | None:
    """NVIDIA only (nvidia-smi); AMD/Intel GPUs are skipped rather than guessed."""
    out = run_cmd(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                   "--format=csv,noheader,nounits"], 4)
    try:
        name, util, used, total, temp = [x.strip() for x in out.splitlines()[0].split(",")]
        return {"name": name.replace("NVIDIA GeForce ", ""), "util": int(util), "used": int(used) * 1048576,
                "total": int(total) * 1048576, "temp": float(temp)}
    except (ValueError, IndexError):
        return None


def snapshot() -> dict:
    if WIN:
        j = ps_json(WIN_SNAP, 25)
        s = parse_win_snapshot(j) if j else dict(EMPTY_SNAP)
    else:
        s = snapshot_linux()
    g = gpu_stats()
    s["gpu"] = g
    if g:
        s["temps"] = [t for t in s["temps"] if t[0] != "GPU"] + [("GPU", g["temp"])]
    return s


def diagnose_slow(s: dict) -> list[dict]:
    """What is stressing the machine, worst first. Plain numbers in, findings out."""
    fs: list[dict] = []
    top_cpu = s["top_cpu"][0] if s.get("top_cpu") else None
    cpu = s["cpu"]
    if cpu >= 85:
        who = f" Biggest: {top_cpu[0]} ({top_cpu[1]:.0f}%)." if top_cpu else ""
        fs.append(finding("bad", f"The CPU is maxed out ({cpu}%).{who}"))
    elif cpu >= 60:
        who = f" Most of it is {top_cpu[0]}." if top_cpu else ""
        fs.append(finding("warn", f"The CPU is busy ({cpu}%).{who}"))
    ram_pct = round(100 * s["ram_used"] / max(1, s["ram_total"]))
    top_ram = s["top_ram"][0] if s.get("top_ram") else None
    who = f" {top_ram[0]} alone holds {size_text(top_ram[1])}." if top_ram else ""
    if ram_pct >= 90:
        fs.append(finding("bad", f"Memory is almost full ({ram_pct}%, {size_text(s['ram_used'])} of {size_text(s['ram_total'])}).{who}"))
    elif ram_pct >= 80:
        fs.append(finding("warn", f"Memory is getting full ({ram_pct}%).{who}"))
    if s["swap_total"] and s["swap_used"] > 1 * GB and s["swap_used"] / s["swap_total"] > 0.4:
        fs.append(finding("warn", f"It is swapping to disk ({size_text(s['swap_used'])} of swap in use), which makes everything stutter."))
    if s["disk_busy"] >= 85:
        top_io = s["top_disk"][0] if s.get("top_disk") and s["top_disk"][0][1] > 1e6 else None
        who = f" Heaviest: {top_io[0]} ({size_text(top_io[1])}/s)." if top_io else ""
        fs.append(finding("bad", f"The disk is the bottleneck ({s['disk_busy']}% busy).{who}"))
    g = s.get("gpu")
    if g and g["util"] >= 90:
        fs.append(finding("warn", f"The GPU is flat out ({g['util']}%, {size_text(g['used'])} of video memory)."))
    elif g and g["total"] and g["used"] / g["total"] > 0.92:
        fs.append(finding("warn", f"Video memory is nearly full ({size_text(g['used'])} of {size_text(g['total'])})."))
    hot = [t for t in s.get("temps", []) if t[1] >= 80]
    if hot:
        name, v = max(hot, key=lambda t: t[1])
        fs.append(finding("bad" if v >= 90 else "warn", f"The {name} is hot ({v:.0f} C), so it may be slowing itself down to cool off."))
    if s["cores"] and s.get("load1", 0) > s["cores"] * 1.5 and cpu < 85:
        fs.append(finding("warn", f"Many programs are waiting for the CPU (load {s['load1']:.1f} on {s['cores']} cores)."))
    days = s.get("uptime", 0) / 86400
    if days >= 14:
        fs.append(finding("info", f"It has been on for {days:.0f} days. A restart clears leaks and pending updates."))
    if not any(f["level"] in ("bad", "warn") for f in fs):
        fs.insert(0, finding("ok", f"Nothing is stressed right now (CPU {cpu}%, memory {ram_pct}%). If one app is slow, tell me which."))
    return worst_first(fs)


def slow_report(s: dict | None = None) -> dict:
    s = s or snapshot()
    fs = diagnose_slow(s)
    stressed = any(f["level"] in ("bad", "warn") for f in fs)
    ram_pct = round(100 * s["ram_used"] / max(1, s["ram_total"]))
    rows = [{"label": "CPU", "icon": "memory", "pct": s["cpu"], "text": f"{s['cores']} cores"},
            {"label": "Memory", "icon": "memory_alt", "pct": ram_pct,
             "text": f"{size_text(s['ram_used'])} / {size_text(s['ram_total'])}"},
            {"label": "Disk", "icon": "hard_drive", "pct": s["disk_busy"], "text": "busy"}]
    g = s.get("gpu")
    if g:
        rows.append({"label": "GPU", "icon": "developer_board", "pct": g["util"],
                     "text": f"{size_text(g['used'])} / {size_text(g['total'])}"})
    for name, v in s.get("temps", [])[:3]:
        rows.append({"label": f"{name} temp", "icon": "thermostat", "pct": min(100, round(v)), "text": f"{v:.0f} C"})
    for name, v in s.get("top_cpu", [])[:3]:
        if v >= 3:
            rows.append({"label": name, "icon": "bolt", "plain": True, "text": f"{v:.0f}% CPU"})
    for name, v in s.get("top_ram", [])[:3]:
        if v >= 300 * 1024 ** 2:
            rows.append({"label": name, "icon": "memory_alt", "plain": True, "text": f"{size_text(v)} memory"})
    actions: list[dict] = []
    if stressed:
        cands = []
        if s["cpu"] >= 60 and s.get("top_cpu"):
            cands.append(s["top_cpu"][0][0])
        if ram_pct >= 80 and s.get("top_ram"):
            cands.append(s["top_ram"][0][0])
        for name in dict.fromkeys(cands):
            if not protected(name):
                actions.append({"label": f"Close {name}", "icon": "close", "what": "pc_ask", "danger": True,
                                "arg": propose("kill", name=name)})
    actions.append({"label": "Task manager", "icon": "monitor_heart", "what": "pc_monitor", "arg": ""})
    say = spoken(fs, fs[0]["text"])
    return {"say": say, "card": card("Why it's slow" if stressed else "Nothing looks slow", "speed", rows, fs, actions)}


def kill_by_name(name: str) -> int:
    """Ask every process of this user with that name to close (SIGTERM / plain taskkill). Returns how many were asked."""
    if protected(name):
        raise PermissionError(f"{name} is a system program, I won't close it")
    if WIN:
        out = run_cmd(["taskkill", "/IM", name if name.lower().endswith(".exe") else name + ".exe"], 10)
        return len(re.findall(r"SUCCESS", out))
    n = 0
    me = os.getuid()
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) == os.getpid():
            continue
        try:
            if os.stat(f"/proc/{d}").st_uid != me or _read(f"/proc/{d}/comm").strip() != name:
                continue
            os.kill(int(d), signal.SIGTERM)
            n += 1
        except OSError:
            continue
    return n


# ================================================================ free up space

def dir_size(path: str, seconds: float = 4.0) -> tuple[int, bool]:
    """(bytes on disk, complete?). du where there is one (fast), else a walk that gives up after `seconds`."""
    if not WIN and shutil.which("du"):
        try:
            r = subprocess.run(["du", "-skx", "--", path], capture_output=True, text=True, timeout=seconds, encoding="utf-8")
            m = re.match(r"(\d+)", r.stdout)
            if m:
                return int(m.group(1)) * 1024, True
        except subprocess.TimeoutExpired:
            return 0, False
        except OSError:
            pass
    end = time.time() + seconds
    total, stack = 0, [path]
    while stack:
        if time.time() > end:
            return total, False
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total, True


def cache_targets() -> list[dict]:
    """Safe-to-delete places: caches that programs rebuild. {label, paths}. (The trash is handled apart.)"""
    if WIN:
        la = os.environ.get("LOCALAPPDATA", "")
        t = [("Temporary files", [os.environ.get("TEMP") or os.path.join(la, "Temp")]),
             ("Chrome cache", [os.path.join(la, r"Google\Chrome\User Data\Default\Cache")]),
             ("Edge cache", [os.path.join(la, r"Microsoft\Edge\User Data\Default\Cache")]),
             ("npm cache", [os.path.join(la, "npm-cache")]), ("pip cache", [os.path.join(la, r"pip\Cache")])]
    else:
        c = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache"))
        t = [("Thumbnails", [f"{c}/thumbnails"]), ("pip cache", [f"{c}/pip"]), ("npm cache", [os.path.join(HOME, ".npm/_cacache")]),
             ("Yarn cache", [f"{c}/yarn"]), ("Chrome cache", [f"{c}/google-chrome", f"{c}/chromium"]),
             ("Brave cache", [f"{c}/BraveSoftware"]), ("Firefox cache", [f"{c}/mozilla"]),
             ("AUR build cache", [f"{c}/paru", f"{c}/yay"]), ("Mesa shader cache", [f"{c}/mesa_shader_cache"])]
    out = []
    for label, paths in t:
        have = [p for p in paths if p and os.path.isdir(p) and not os.path.islink(p)]
        if have:
            out.append({"label": label, "paths": have})
    return out


def trash_paths() -> list[str]:
    if WIN:
        return []
    base = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local/share"), "Trash")
    return [p for p in (f"{base}/files", f"{base}/info") if os.path.isdir(p)]


def win_recycle_bytes() -> int:
    j = ps_json("$s=@((New-Object -ComObject Shell.Application).Namespace(10).Items()); "
                "@{b=[int64](($s | Measure-Object -Property Size -Sum).Sum)} | ConvertTo-Json -Compress", 20)
    return int((j or {}).get("b") or 0)


def top_folders(root: str = HOME, n: int = 6, seconds: float = 12.0) -> list[tuple[str, int, bool]]:
    """[(path, bytes, complete)] for the biggest folders directly under root, measured in parallel."""
    try:
        names = [e.path for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
    except OSError:
        return []
    end = time.time() + seconds
    out = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {p: ex.submit(dir_size, p, max(0.5, end - time.time())) for p in names}
        for p, f in futs.items():
            try:
                b, ok = f.result(timeout=max(0.5, end - time.time() + 1))
            except Exception:  # noqa: BLE001
                continue
            out.append((p, b, ok))
    return sorted(out, key=lambda x: -x[1])[:n]


def root_hints() -> list[dict]:
    """Things that need admin rights to clear: reported with the command to run, never run."""
    hints: list[dict] = []
    if WIN:
        return hints
    m = re.search(r"take up ([\d.]+)([KMGT])", run_cmd(["journalctl", "--disk-usage"], 4))
    if m:
        size = float(m.group(1)) * {"K": 1024, "M": 1024 ** 2, "G": GB, "T": GB * 1024}[m.group(2)]
        if size >= 500 * 1024 ** 2:
            hints.append({"label": "System logs", "bytes": size, "cmd": "sudo journalctl --vacuum-size=200M"})
    for path, cmd, label in (("/var/cache/pacman/pkg", "sudo paccache -rk2", "Old package downloads"),
                             ("/var/cache/apt/archives", "sudo apt clean", "Package downloads"),
                             ("/var/cache/dnf", "sudo dnf clean all", "Package downloads")):
        if os.path.isdir(path):
            b, _ = dir_size(path, 3)
            if b >= 500 * 1024 ** 2:
                hints.append({"label": label, "bytes": b, "cmd": cmd})
    return hints


def space_report(folders=None, caches=None, trash_bytes=None, hints=None) -> dict:
    """Disk full? Shows where the space went and what is safe to clear. Deletes nothing."""
    root = os.environ.get("USERPROFILE", HOME) if WIN else HOME
    du = shutil.disk_usage(root)
    pct = round(100 * du.used / du.total)
    with ThreadPoolExecutor(max_workers=3) as ex:
        f_folders = ex.submit(top_folders, root) if folders is None else None
        f_caches = ex.submit(lambda: [(t, sum(dir_size(p)[0] for p in t["paths"])) for t in cache_targets()]) if caches is None else None
        f_hints = ex.submit(root_hints) if hints is None else None
        folders = folders if folders is not None else f_folders.result()
        caches = caches if caches is not None else f_caches.result()
        hints = hints if hints is not None else f_hints.result()
    if trash_bytes is None:
        trash_bytes = win_recycle_bytes() if WIN else sum(dir_size(p, 3)[0] for p in trash_paths())
    caches = sorted([c for c in caches if c[1] >= 20 * 1024 ** 2], key=lambda c: -c[1])
    cache_total = sum(b for _, b in caches)
    fs = []
    if pct >= 90 or du.free < 10 * GB:
        fs.append(finding("bad", f"The disk is {pct}% full, only {size_text(du.free)} left."))
    elif pct >= 80:
        fs.append(finding("warn", f"The disk is {pct}% full ({size_text(du.free)} free)."))
    else:
        fs.append(finding("ok", f"The disk is {pct}% full ({size_text(du.free)} free)."))
    safe = cache_total + trash_bytes
    bin_name = "recycle bin" if WIN else "trash"
    if safe >= 100 * 1024 ** 2:
        fs.append(finding("info", f"About {size_text(safe)} can be cleared safely: caches {size_text(cache_total)}, "
                                  f"{bin_name} {size_text(trash_bytes)}. Nothing is deleted until you say yes."))
    for h in hints:
        fs.append(finding("info", f"{h['label']} take {size_text(h['bytes'])}. Clearing them needs admin rights, so I only give you the command."))
    rows = [{"label": "Disk", "icon": "hard_drive", "pct": pct, "text": f"{size_text(du.free)} free"}]
    biggest = max((f[1] for f in folders), default=1) or 1
    for path, b, ok in folders[:6]:
        rows.append({"label": os.path.basename(path) or path, "icon": "folder", "pct": round(100 * b / biggest), "plain": True,
                     "text": ("" if ok else "over ") + size_text(b)})
    actions = []
    if caches:
        items = [{"label": t["label"], "paths": t["paths"], "bytes": b} for t, b in caches]
        actions.append({"label": f"Clear caches ({size_text(cache_total)})", "icon": "cleaning_services", "what": "pc_ask",
                        "arg": propose("clean", items=items, trash=False), "primary": True})
    if trash_bytes >= 20 * 1024 ** 2:
        item = {"label": "Recycle bin" if WIN else "Trash", "paths": trash_paths(), "bytes": trash_bytes}
        actions.append({"label": f"Empty {bin_name} ({size_text(trash_bytes)})", "icon": "delete", "what": "pc_ask", "danger": True,
                        "arg": propose("clean", items=[item], trash=True)})
    if folders:
        actions.append({"label": f"Open {os.path.basename(folders[0][0])}", "icon": "folder_open", "what": "open", "arg": folders[0][0]})
    for h in hints[:2]:
        actions.append({"label": f"Copy: {h['cmd']}"[:40], "icon": "content_copy", "what": "copy", "arg": h["cmd"]})
    say = (f"Disk {pct}% full, {size_text(du.free)} free. " +
           (f"Biggest folder: {os.path.basename(folders[0][0])}, {size_text(folders[0][1])}. " if folders else "") +
           (f"I can clear about {size_text(safe)} if you say yes." if safe >= 100 * 1024 ** 2 else "Nothing big is safe to clear."))
    return {"say": say, "card": card("Free up space", "cleaning_services", rows, fs, actions)}


def clear_dir_contents(path: str) -> None:
    """Remove what is inside a directory (not the directory itself), never following symlinks."""
    for e in os.scandir(path):
        try:
            if e.is_dir(follow_symlinks=False):
                shutil.rmtree(e.path, ignore_errors=True)
            else:
                os.unlink(e.path)
        except OSError:
            continue


def allowed_clean_paths() -> set[str]:
    ok = {os.path.realpath(p) for t in cache_targets() for p in t["paths"]} | {os.path.realpath(p) for p in trash_paths()}
    ok.discard(os.path.realpath(HOME))
    ok.discard(os.path.realpath(os.sep))
    return ok


def do_clean(p: dict) -> tuple[int, list[str]]:
    """Carry out a 'clean' proposal. Only paths that are still on the allow-list are touched."""
    freed, done = 0, []
    allowed = allowed_clean_paths()
    for it in p["items"]:
        if p.get("trash") and WIN:
            run_cmd(["powershell", "-NoProfile", "-Command", "Clear-RecycleBin -Force -ErrorAction SilentlyContinue"], 60)
            freed += it["bytes"]
            done.append(it["label"])
            continue
        touched = False
        for path in it["paths"]:
            if os.path.realpath(path) in allowed and os.path.isdir(path) and not os.path.islink(path):
                clear_dir_contents(path)
                touched = True
        if touched:
            freed += it["bytes"]
            done.append(it["label"])
    return freed, done


# ================================================================ is my internet down

def tcp_ms(host: str, port: int, timeout: float = 2.5) -> float | None:
    """Milliseconds to connect, or None. A refused connection still means the host answered."""
    t = time.time()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except ConnectionRefusedError:
        pass
    except OSError:
        return None
    return (time.time() - t) * 1000


def default_gateway() -> str | None:
    if WIN:
        j = ps_json("@{g=(Get-NetRoute -DestinationPrefix 0.0.0.0/0 | Sort-Object RouteMetric | Select-Object -First 1).NextHop} | ConvertTo-Json -Compress", 10)
        g = (j or {}).get("g")
        return g if g and g != "0.0.0.0" else None
    try:
        for line in _read("/proc/net/route").splitlines()[1:]:
            c = line.split()
            if c[1] == "00000000" and int(c[3], 16) & 2:
                return socket.inet_ntoa(bytes.fromhex(c[2])[::-1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def parse_ping(out: str) -> tuple[float | None, int]:
    """(average ms, loss percent) from Linux or Windows ping output."""
    loss = 100
    m = re.search(r"(\d+(?:\.\d+)?)% (?:packet )?loss", out)
    if m:
        loss = round(float(m.group(1)))
    avg = None
    m = re.search(r"= [\d.]+/([\d.]+)/", out)
    if m:
        avg = float(m.group(1))
    else:
        m = re.search(r"Average = (\d+)ms", out)
        if m:
            avg = float(m.group(1))
    return avg, loss


def ping(host: str, count: int = 3) -> tuple[float | None, int]:
    cmd = ["ping", "-n", str(count), "-w", "1000", host] if WIN else ["ping", "-c", str(count), "-W", "1", "-q", host]
    out = run_cmd(cmd, count * 2 + 3)
    if out:
        return parse_ping(out)
    ms = next((m for m in (tcp_ms(host, 80, 1.5), tcp_ms(host, 53, 1.5), tcp_ms(host, 443, 1.5)) if m is not None), None)  # no ping tool
    return (ms, 0) if ms is not None else (None, 100)


def resolve(name: str = "example.com", timeout: float = 3.0) -> float | None:
    """Milliseconds for the system resolver to answer, or None."""
    box: list[float] = []

    def go():
        t = time.time()
        try:
            socket.getaddrinfo(name, 443, proto=socket.IPPROTO_TCP)
            box.append((time.time() - t) * 1000)
        except OSError:
            pass
    th = threading.Thread(target=go, daemon=True)
    th.start()
    th.join(timeout)
    return box[0] if box else None


def dns_servers() -> list[str]:
    if WIN:
        j = ps_json("@{d=@(Get-DnsClientServerAddress -AddressFamily IPv4 | ForEach-Object { $_.ServerAddresses })} | ConvertTo-Json -Compress", 10)
        return [str(x) for x in as_list((j or {}).get("d"))][:3]
    try:
        return re.findall(r"^nameserver\s+(\S+)", _read("/etc/resolv.conf"), re.M)[:3]
    except OSError:
        return []


def wifi_info() -> dict | None:
    if WIN:
        out = run_cmd(["netsh", "wlan", "show", "interfaces"], 6)
        ssid = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.M)
        sig = re.search(r"^\s*Signal\s*:\s*(\d+)%", out, re.M)
        return {"ssid": ssid.group(1).strip(), "signal": int(sig.group(1)) if sig else None} if ssid else None
    out = run_cmd(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL", "dev", "wifi"], 5)
    for line in out.splitlines():
        if line.startswith("*:"):
            parts = line[2:].rsplit(":", 1)
            try:
                return {"ssid": parts[0].replace("\\:", ":"), "signal": int(parts[1])}
            except (ValueError, IndexError):
                return {"ssid": parts[0], "signal": None}
    return None


def download_mbps(nbytes: int = 2_000_000, seconds: float = 6.0) -> float | None:
    """A rough download speed from Cloudflare's test endpoint (reads at most `nbytes`, stops after `seconds`)."""
    url = f"https://speed.cloudflare.com/__down?bytes={nbytes}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Nimbus"})
        t0 = time.time()
        got = 0
        first = None
        with urllib.request.urlopen(req, timeout=5) as r:
            while time.time() - t0 < seconds:
                chunk = r.read(65536)
                if not chunk:
                    break
                if first is None:
                    first = time.time()  # after the handshake and first byte: it is the transfer that is timed
                    continue
                got += len(chunk)
        dt = time.time() - (first or t0)
        return got * 8 / max(dt, 0.05) / 1e6 if got > 50_000 else None
    except (OSError, ValueError):
        return None


def net_facts(speed: bool = False, big: bool = False) -> dict:
    gw = default_gateway()
    with ThreadPoolExecutor(max_workers=5) as ex:
        f_gw = ex.submit(ping, gw) if gw else None
        f_ip = ex.submit(lambda: next((m for m in (tcp_ms("1.1.1.1", 443), tcp_ms("8.8.8.8", 53), tcp_ms("9.9.9.9", 443)) if m is not None), None))
        f_dns, f_wifi, f_srv = ex.submit(resolve), ex.submit(wifi_info), ex.submit(dns_servers)
        gw_ms, gw_loss = f_gw.result() if f_gw else (None, 100)
        facts = {"gateway": gw, "gw_ms": gw_ms, "gw_loss": gw_loss, "ip_ms": f_ip.result(), "dns_ms": f_dns.result(),
                 "wifi": f_wifi.result(), "dns_servers": f_srv.result(), "mbps": None}
    if speed and facts["ip_ms"] is not None and facts["dns_ms"] is not None:
        facts["mbps"] = download_mbps(20_000_000, 8.0) if big else download_mbps()
    return facts


def diagnose_net(f: dict) -> tuple[str, list[dict]]:
    """(headline, findings) from net_facts: the first broken layer wins."""
    if f["gateway"] is None:
        return "No connection", [finding("bad", "No network connection: this PC is not connected to Wi-Fi or a cable.")]
    if f["gw_ms"] is None:
        return "Router unreachable", [finding("bad", "I can't reach your router. The problem is the Wi-Fi or cable between here and it, "
                                                     "not your provider. Try reconnecting, or restart the router.")]
    if f["ip_ms"] is None:
        return "Internet down", [
            finding("ok", f"Your router answers ({f['gw_ms']:.0f} ms)."),
            finding("bad", "But nothing beyond it does: the internet connection itself is down. Restart the modem/router, "
                           "and if that does not help it is your provider's outage.")]
    if f["dns_ms"] is None:
        srv = ", ".join(f["dns_servers"]) or "none set"
        return "DNS is failing", [
            finding("ok", f"The internet is reachable ({f['ip_ms']:.0f} ms)."),
            finding("bad", f"But website names don't resolve (DNS servers: {srv}). Restart the router, or set the DNS to "
                           "1.1.1.1 or 8.8.8.8 in your network settings.")]
    fs = [finding("ok", f"Online: router {f['gw_ms']:.0f} ms, internet {f['ip_ms']:.0f} ms, DNS {f['dns_ms']:.0f} ms.")]
    if f["gw_loss"] >= 10:
        fs.append(finding("warn", f"Your router drops {f['gw_loss']}% of packets: the Wi-Fi link is flaky. Move closer or use a cable."))
    elif f["gw_ms"] > 50:
        fs.append(finding("warn", f"The link to your router is slow ({f['gw_ms']:.0f} ms): weak Wi-Fi or a busy network."))
    if f["ip_ms"] > 200:
        fs.append(finding("warn", f"The internet is slow to answer ({f['ip_ms']:.0f} ms)."))
    if f["dns_ms"] > 400:
        fs.append(finding("warn", f"Name lookups are slow ({f['dns_ms']:.0f} ms), so pages start late. A faster DNS (1.1.1.1) helps."))
    w = f.get("wifi")
    if w and w.get("signal") is not None and w["signal"] < 40:
        fs.append(finding("warn", f"The Wi-Fi signal is weak ({w['signal']}%)."))
    if f.get("mbps") is not None:
        fs.append(finding("warn" if f["mbps"] < 5 else "info", f"Download speed is about {f['mbps']:.0f} Mbps."))
    return "Internet is working", fs


def net_report(speed: bool = True, big: bool = False, facts: dict | None = None) -> dict:
    f = facts if facts is not None else net_facts(speed=speed, big=big)
    head, fs = diagnose_net(f)
    up = f["gateway"] is not None and None not in (f["gw_ms"], f["ip_ms"], f["dns_ms"])
    ms = lambda v, none: f"{v:.0f} ms" if v is not None else none  # noqa: E731
    rows = [{"label": "Router", "icon": "router", "plain": True, "text": ms(f["gw_ms"], "no answer")},
            {"label": "Internet", "icon": "public", "plain": True, "text": ms(f["ip_ms"], "no answer")},
            {"label": "DNS", "icon": "dns", "plain": True, "text": ms(f["dns_ms"], "failing")}]
    w = f.get("wifi")
    if w and w.get("signal") is not None:
        rows.append({"label": f"Wi-Fi {w['ssid']}"[:24], "icon": "wifi", "pct": w["signal"], "text": "signal"})
    if f.get("mbps") is not None:
        rows.append({"label": "Download", "icon": "download", "plain": True, "text": f"~{f['mbps']:.0f} Mbps"})
    actions = []
    if up and not big:
        actions.append({"label": "Bigger speed test", "icon": "speed", "what": "pc_speed", "arg": ""})
    actions.append({"label": "Network settings", "icon": "settings_ethernet", "what": "pc_settings", "arg": "network"})
    say = head + (f", about {f['mbps']:.0f} megabits down" if f.get("mbps") and up else "") + (
        ". " + fs[-1]["text"] if not up else "")
    return {"say": say, "card": card(head, "wifi" if up else "wifi_off", rows, fs, actions)}


# ================================================================ battery and power

def read_battery_linux(base: str = "/sys/class/power_supply") -> dict:
    """The laptop battery's numbers from sysfs (empty dict on a desktop)."""
    out: dict = {}
    num = lambda s: float(s) if re.match(r"^-?\d+(?:\.\d+)?$", s or "") else None  # noqa: E731
    for d in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        p = f"{base}/{d}"

        def rd(f, p=p):
            try:
                return _read(f"{p}/{f}").strip()
            except OSError:
                return ""
        kind = rd("type")
        if kind == "Mains" and rd("online") == "1":
            out["ac"] = True
        if kind != "Battery" or rd("scope") == "Device" or not rd("capacity"):
            continue
        volt = (num(rd("voltage_now")) or num(rd("voltage_min_design")) or 0) / 1e6
        now, full, design, power = num(rd("energy_now")), num(rd("energy_full")), num(rd("energy_full_design")), num(rd("power_now"))
        if now is None:  # charge-based (microamp-hours): convert to microwatt-hours with the voltage
            c_now, c_full, c_des, cur = num(rd("charge_now")), num(rd("charge_full")), num(rd("charge_full_design")), num(rd("current_now"))
            now, full, design = (c_now * volt if c_now is not None else None, c_full * volt if c_full is not None else None,
                                 c_des * volt if c_des is not None else None)
            power = cur * volt if cur is not None else None
        out.update({"pct": int(rd("capacity")), "status": rd("status"), "now": now, "full": full, "design": design,
                    "watts": abs(power) / 1e6 if power else None, "cycles": int(rd("cycle_count") or 0) or None,
                    "name": rd("model_name") or d})
    return out


def battery_estimate(b: dict) -> tuple[float | None, int | None]:
    """(hours left or to full, health %) from read_battery_linux numbers."""
    hours = None
    if b.get("watts") and b.get("now") is not None:
        w = b["watts"] * 1e6
        if b.get("status") == "Discharging":
            hours = b["now"] / w
        elif b.get("status") == "Charging" and b.get("full"):
            hours = max(0.0, b["full"] - b["now"]) / w
    health = round(100 * b["full"] / b["design"]) if b.get("full") and b.get("design") else None
    return hours, health


def hours_text(h: float) -> str:
    m = round(h * 60)
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def power_profile() -> str:
    return "" if WIN else run_cmd(["powerprofilesctl", "get"], 3).strip()


def parse_win_battery(j: dict) -> dict:
    b = j.get("b")
    if not b:
        return {}
    full, design = as_list(j.get("full")), as_list(j.get("design"))
    status = int(b.get("BatteryStatus") or 0)  # 1 = discharging, 2 = on AC, 6-9 = charging, 3/5 = full
    run = b.get("EstimatedRunTime")
    return {"pct": int(b.get("EstimatedChargeRemaining") or 0),
            "status": "Discharging" if status == 1 else "Charging" if status in (6, 7, 8, 9) else "Full" if status in (3, 5) else "AC",
            "now": None, "full": float(full[0]) if full else None, "design": float(design[0]) if design else None,
            "watts": None, "cycles": None, "name": "Battery", "ac": status != 1,
            "minutes": int(run) if run and int(run) < 71582788 else None}  # 71582788 = "unknown" in WMI


def read_battery_windows() -> dict:
    return parse_win_battery(ps_json(
        "$b=Get-CimInstance Win32_Battery | Select-Object -First 1 EstimatedChargeRemaining,BatteryStatus,EstimatedRunTime\n"
        "$f=@(try{Get-CimInstance -Namespace root/wmi BatteryFullChargedCapacity | Select-Object -First 1 -ExpandProperty FullChargedCapacity}catch{})\n"
        "$d=@(try{Get-CimInstance -Namespace root/wmi BatteryStaticData | Select-Object -First 1 -ExpandProperty DesignedCapacity}catch{})\n"
        "@{b=$b; full=$f; design=$d} | ConvertTo-Json -Compress", 15) or {})


def power_report(b: dict | None = None, profile: str | None = None, hog: tuple | None = None) -> dict:
    if b is None:
        b = read_battery_windows() if WIN else read_battery_linux()
    profile = power_profile() if profile is None else profile
    fs: list[dict] = []
    rows: list[dict] = []
    if "pct" not in b:
        head = "No battery"
        fs.append(finding("info", "This PC has no battery: it runs on mains power" + (f". Power profile: {profile}." if profile else ".")))
        say = "No battery here, this PC runs on mains power"
    else:
        hours, health = battery_estimate(b)
        if hours is None and b.get("minutes") and b.get("status") == "Discharging":
            hours = b["minutes"] / 60
        pct = b["pct"]
        plugged = b.get("status") in ("Charging", "Full", "Not charging", "AC") or bool(b.get("ac"))
        rows.append({"label": "Battery", "icon": "battery_charging_full" if plugged else "battery_full", "pct": pct,
                     "text": b.get("status") or ""})
        if b.get("status") == "Discharging":
            head = f"On battery, {pct}%"
            if hours:
                fs.append(finding("warn" if pct <= 20 else "info", f"About {hours_text(hours)} left at the current drain."))
            elif pct <= 20:
                fs.append(finding("warn", f"Battery is low ({pct}%). Plug in soon."))
        elif b.get("status") == "Full" or (plugged and pct >= 99):
            head = "Plugged in, full"
            fs.append(finding("ok", "Fully charged and plugged in."))
        else:
            head = f"Charging, {pct}%"
            fs.append(finding("info", "Plugged in and charging" + (f", about {hours_text(hours)} to full." if hours else ".")))
        if b.get("watts"):
            rows.append({"label": "Power draw", "icon": "bolt", "plain": True, "text": f"{b['watts']:.1f} W"})
            if b.get("status") == "Discharging" and b["watts"] > 25:
                fs.append(finding("warn", f"The PC is drawing {b['watts']:.0f} W, which drains the battery fast."))
        if health is not None:
            lvl = "bad" if health < 60 else "warn" if health < 80 else "ok"
            fs.append(finding(lvl, f"Battery health is {health}% of its original capacity"
                                   + (f" ({b['cycles']} charge cycles)." if b.get("cycles") else ".")))
            rows.append({"label": "Health", "icon": "health_and_safety", "pct": min(100, health), "text": "of original capacity"})
        if hog and b.get("status") == "Discharging" and hog[1] >= 15:
            fs.append(finding("info", f"Biggest drain right now: {hog[0]} ({hog[1]:.0f}% CPU)."))
        if profile and profile != "power-saver" and b.get("status") == "Discharging" and pct <= 50:
            fs.append(finding("info", f"Power profile is '{profile}'. Power saver would stretch the battery."))
        say = head + (f", about {hours_text(hours)} left" if hours and b.get("status") == "Discharging" else "")
        if health is not None and health < 80:
            say += f". Health {health}%"
    actions = []
    if profile and shutil.which("powerprofilesctl"):
        for key, label, icon in (("power-saver", "Power saver", "eco"), ("balanced", "Balanced", "balance"),
                                 ("performance", "Performance", "bolt")):
            if key != profile:
                actions.append({"label": label, "icon": icon, "what": "pc_profile", "arg": key})
    actions.append({"label": "Power settings", "icon": "settings", "what": "pc_settings", "arg": "power"})
    return {"say": say, "card": card(head, "battery_full", rows, fs, actions)}


# ================================================================ pending updates

def parse_updates(manager: str, out: str) -> list[str]:
    """Package names that have an update, from the output of each manager's list command."""
    names: list[str] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            if manager == "dnf" and names:
                break  # a blank line ends the list (obsoleting packages follow)
            continue
        if manager in ("pacman", "aur"):
            if " -> " in line:
                names.append(line.split()[0])
        elif manager == "apt":
            if "/" in line and "upgradable" in line:
                names.append(line.split("/")[0])
        elif manager == "dnf":
            c = line.split()
            if len(c) == 3 and "." in c[0] and not line.startswith(("Last metadata", "Obsoleting")):
                names.append(c[0].rsplit(".", 1)[0])
        elif manager == "flatpak":
            names.append(line.split()[0])
        elif manager == "windows":
            names.append(line)
    return names


def parse_winget(out: str) -> int:
    m = re.search(r"(\d+) upgrades? available", out)
    return int(m.group(1)) if m else 0


def reboot_needed_linux() -> bool:
    """A newer kernel was installed than the one running: its modules directory is gone."""
    rel = os.uname().release if hasattr(os, "uname") else ""
    return bool(rel) and os.path.isdir("/usr/lib/modules") and not os.path.isdir(f"/usr/lib/modules/{rel}")


def gather_updates() -> dict:
    """{'groups': [(label, [names])], 'cmd': str, 'reboot': bool, 'tool': bool}"""
    cmd = ""
    jobs: dict = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        if WIN:
            jobs["Windows Update"] = ex.submit(lambda: parse_updates("windows", run_cmd(
                ["powershell", "-NoProfile", "-Command",
                 "$r=(New-Object -ComObject Microsoft.Update.Session).CreateUpdateSearcher().Search('IsInstalled=0 and IsHidden=0');"
                 "$r.Updates | ForEach-Object { $_.Title }"], 50)))
            if shutil.which("winget"):
                jobs["Apps (winget)"] = ex.submit(lambda: ["app"] * parse_winget(
                    run_cmd(["winget", "upgrade", "--include-unknown", "--accept-source-agreements"], 40)))
            cmd = "winget upgrade --all"
        else:
            if shutil.which("checkupdates"):
                jobs["System"] = ex.submit(lambda: parse_updates("pacman", run_cmd(["checkupdates"], 45)))
                cmd = "sudo pacman -Syu"
                aur = next((x for x in ("paru", "yay") if shutil.which(x)), None)
                if aur:
                    jobs["AUR"] = ex.submit(lambda: parse_updates("aur", run_cmd([aur, "-Qua"], 40)))
                    cmd = aur
            elif shutil.which("apt"):
                jobs["System"] = ex.submit(lambda: parse_updates("apt", run_cmd(["apt", "list", "--upgradable"], 20)))
                cmd = "sudo apt update && sudo apt upgrade"
            elif shutil.which("dnf"):
                jobs["System"] = ex.submit(lambda: parse_updates("dnf", run_cmd(["dnf", "-q", "check-update"], 60)))
                cmd = "sudo dnf upgrade"
            if shutil.which("flatpak"):
                jobs["Flatpak"] = ex.submit(lambda: parse_updates("flatpak", run_cmd(["flatpak", "remote-ls", "--updates", "--columns=application"], 40)))
        groups: list[tuple[str, list[str]]] = []
        for label, fut in jobs.items():
            try:
                groups.append((label, fut.result(timeout=70)))
            except Exception:  # noqa: BLE001
                groups.append((label, []))
    return {"groups": groups, "cmd": cmd, "reboot": False if WIN else reboot_needed_linux(), "tool": bool(jobs)}


def updates_report(u: dict | None = None) -> dict:
    u = u or gather_updates()
    if not u["tool"]:
        c = card("Updates", "system_update", [], [finding("info", "I don't know how to check updates with this package manager.")], [])
        return {"say": "I can't check updates here", "card": c}
    total = sum(len(n) for _, n in u["groups"])
    rows = [{"label": label, "icon": "system_update", "plain": True, "text": f"{len(names)} pending" if names else "up to date"}
            for label, names in u["groups"]]
    fs: list[dict] = []
    if total == 0:
        fs.append(finding("ok", "Everything is up to date."))
    else:
        first = [n for _, ns in u["groups"] for n in ns][:6]
        fs.append(finding("warn" if total >= 30 else "info", f"{total} update{'s' if total != 1 else ''} waiting: "
                          + ", ".join(first) + ("..." if total > len(first) else ".")))
    if u.get("reboot"):
        fs.append(finding("warn", "A newer kernel is installed than the one running. Restart to use it."))
    actions = []
    if total and WIN:
        actions.append({"label": "Open Windows Update", "icon": "system_update", "what": "pc_settings", "arg": "update", "primary": True})
        actions.append({"label": "Copy: winget upgrade --all", "icon": "content_copy", "what": "copy", "arg": u["cmd"]})
    elif total and u["cmd"]:
        actions.append({"label": "Copy update command", "icon": "content_copy", "what": "copy", "arg": u["cmd"], "primary": True})
    say = (f"{total} update{'s' if total != 1 else ''} pending" if total else "Everything is up to date") + (
        ", and a restart is due" if u.get("reboot") else "")
    return {"say": say, "card": card("Updates", "system_update", rows, fs, actions)}


# ================================================================ checkup (all of it, briefly)

def checkup_report() -> dict:
    jobs = {"slow": slow_report, "space": space_report, "net": lambda: net_report(facts=net_facts()),
            "power": power_report, "updates": updates_report}
    parts: dict = {}
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {k: ex.submit(fn) for k, fn in jobs.items()}
        for k, fut in futs.items():
            try:
                parts[k] = fut.result(timeout=100)
            except Exception:  # noqa: BLE001
                parts[k] = None
    rows, fs = [], []
    for key, label in (("slow", "Performance"), ("space", "Disk space"), ("net", "Network"), ("power", "Battery"), ("updates", "Updates")):
        p = parts.get(key)
        if not p:
            continue
        c = p["card"]
        worst = worst_first(c["findings"])[0] if c["findings"] else finding("ok", "")
        rows.append({"label": label, "icon": {"bad": "error", "warn": "warning", "ok": "check_circle", "info": "info"}[worst["level"]],
                     "plain": True, "level": worst["level"], "text": p["say"][:48]})
        fs += [f for f in c["findings"] if f["level"] in ("bad", "warn")]
    if not fs:
        fs = [finding("ok", "All good: nothing needs attention.")]
    actions = [{"label": "Why is it slow?", "icon": "speed", "what": "pc_run", "arg": "slow"},
               {"label": "Free up space", "icon": "cleaning_services", "what": "pc_run", "arg": "space"},
               {"label": "Updates", "icon": "system_update", "what": "pc_run", "arg": "updates"}]
    return {"say": spoken(fs, fs[0]["text"], 3), "card": card("PC checkup", "health_and_safety", rows, worst_first(fs)[:6], actions)}


# ================================================================ entry points

def run(a: dict) -> dict:
    """quick.run's {"do": "pc", "what": ...}: returns {"say", "card"}."""
    what = a.get("what", "")
    if what == "slow":
        return slow_report()
    if what == "space":
        return space_report()
    if what == "net":
        return net_report(speed=True, big=bool(a.get("speed")))
    if what == "power":
        return power_report()
    if what == "updates":
        return updates_report()
    if what == "checkup":
        return checkup_report()
    raise ValueError(f"unknown PC check {what}")


def confirm_card(p: dict, token: str) -> dict:
    no = {"label": "No", "icon": "close", "what": "dismiss", "arg": ""}
    if p["kind"] == "kill":
        fs = [finding("warn", f"This asks every {p['name']} window and process to close. Anything you haven't saved in it can be lost.")]
        return card(f"Close {p['name']}?", "close", [], fs,
                    [{"label": f"Yes, close {p['name']}", "icon": "check", "what": "pc_do", "arg": token, "danger": True}, no], confirm=True)
    fs = [finding("warn", f"{it['label']}: {size_text(it['bytes'])}" + (" (deleted for good)" if p.get("trash") else " (programs rebuild it)"))
          for it in p["items"]]
    total = sum(it["bytes"] for it in p["items"])
    return card(f"Delete {size_text(total)}?", "delete", [], fs,
                [{"label": "Yes, delete", "icon": "check", "what": "pc_do", "arg": token, "danger": True}, no], confirm=True)


def open_monitor() -> str:
    if WIN:
        subprocess.Popen(["taskmgr"], creationflags=NO_WINDOW)
        return "Opened Task Manager"
    for exe in ("resources", "gnome-system-monitor", "plasma-systemmonitor", "ksysguard", "mate-system-monitor", "xfce4-taskmanager"):
        if shutil.which(exe):
            subprocess.Popen([exe], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return "Opened the system monitor"
    return "No system monitor app found"


def card_action(what: str, arg, emit) -> bool:
    """Buttons on helper cards. Returns True when the action was one of ours."""
    if what == "pc_run":
        r = run({"do": "pc", "what": str(arg)})
    elif what == "pc_speed":
        r = net_report(speed=True, big=True)
    elif what == "pc_profile":
        if str(arg) not in ("power-saver", "balanced", "performance"):
            return True
        run_cmd(["powerprofilesctl", "set", str(arg)], 5)
        r = power_report()
    elif what == "pc_ask":
        p = take(str(arg))
        if p:
            emit("card", confirm_card(p, str(arg)))
        else:
            emit("say", "That offer has expired. Ask me again.")
        return True
    elif what == "pc_do":
        p = spend(str(arg))
        if not p:
            emit("say", "That offer has expired, or it was already done.")
            return True
        if p["kind"] == "kill":
            try:
                n = kill_by_name(p["name"])
            except PermissionError as e:
                emit("say", str(e))
                return True
            msg = f"Asked {n} {p['name']} process{'es' if n != 1 else ''} to close" if n else f"{p['name']} isn't running any more"
            emit("card", card("Done", "check_circle", [], [finding("ok", msg + ".")], []))
        else:
            freed, done = do_clean(p)
            msg = f"Freed about {size_text(freed)}" + (f" ({', '.join(done)})" if done else "")
            emit("card", card("Cleaned up", "check_circle", [], [finding("ok", msg + ".")], []))
        emit("say", msg)
        return True
    elif what == "pc_monitor":
        emit("say", open_monitor())
        return True
    elif what == "pc_settings":
        if WIN:
            os.startfile("ms-settings:" + {"update": "windowsupdate", "power": "powersleep", "network": "network"}.get(str(arg), ""))  # noqa: S606
        else:
            import quick
            try:
                quick.open_settings({"network": "wifi"}.get(str(arg), str(arg)))
            except RuntimeError as e:
                emit("say", str(e))
        return True
    else:
        return False
    emit("card", r["card"])
    emit("say", r["say"])
    return True
