"""Local-model helpers that behave the same on Linux and Windows: where nvidia-smi lives, how to read its output
when it prints Windows paths or [N/A], and which local servers (Ollama, LM Studio, llama.cpp) to look for.

Pure functions where possible, so they can be tested on Linux with a faked platform."""
from __future__ import annotations

import ntpath
import os
import re
import shutil
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000


def _win() -> bool:
    return sys.platform.startswith("win")


def nvidia_smi(env: dict | None = None) -> str | None:
    """Path to nvidia-smi. On Windows it is usually in System32 (driver 400+), older drivers use NVSMI under
    Program Files, and neither is always on PATH for a GUI-launched process."""
    env = os.environ if env is None else env
    exe = shutil.which("nvidia-smi")
    if exe or not _win():
        return exe
    roots = [env.get("SystemRoot") or env.get("WINDIR") or r"C:\Windows"]
    cands = [ntpath.join(roots[0], "System32", "nvidia-smi.exe")]
    for pf in (env.get("ProgramFiles"), env.get("ProgramW6432"), r"C:\Program Files"):
        if pf:
            cands.append(ntpath.join(pf, "NVIDIA Corporation", "NVSMI", "nvidia-smi.exe"))
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def run_smi(exe: str, args: list[str], timeout: float = 3) -> str:
    """nvidia-smi output as text; no console window flashes up on Windows; never raises."""
    kw = {"creationflags": CREATE_NO_WINDOW} if _win() else {}
    try:
        return subprocess.run([exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, **kw).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def proc_basename(name: str) -> str:
    """'C:\\Program Files\\Ollama\\ollama.exe' -> 'ollama'; '/usr/bin/python3' -> 'python3'. Spaces in the path are fine."""
    name = (name or "").strip().strip('"')
    base = ntpath.basename(name.replace("/", "\\")) if ("\\" in name or re.match(r"^[A-Za-z]:", name)) else os.path.basename(name)
    return re.sub(r"\.exe$", "", base, flags=re.I) or name


def parse_compute_apps(out: str, namer=None) -> dict[str, int]:
    """Rows of `--query-compute-apps=pid,process_name,used_memory --format=csv,noheader,nounits` -> {name: MiB}.
    Under Windows WDDM the memory is often [N/A]; such rows still count (as 0) so the process is listed."""
    seen: dict[str, int] = {}
    for line in out.splitlines():
        parts = [x.strip() for x in line.rsplit(",", 1)[0].split(",", 1)] if line.count(",") >= 2 else []
        if len(parts) != 2:
            continue
        try:
            int(parts[0])
        except ValueError:
            continue
        mem_s = line.rsplit(",", 1)[1].strip()
        mem = int(mem_s) if mem_s.isdigit() else 0
        k = namer(int(parts[0]), parts[1]) if namer else proc_basename(parts[1])  # namer: /proc/<pid>/comm on Linux
        seen[k] = seen.get(k, 0) + mem
    return seen


def parse_gpu_line(out: str) -> dict | None:
    """First line of `name,utilization.gpu,memory.used,memory.total` (nounits). None if unreadable."""
    try:
        name, util, used, total = [x.strip() for x in out.splitlines()[0].split(",")]
        return {"name": name.replace("NVIDIA GeForce ", ""), "util": int(util), "used": int(used), "total": int(total)}
    except (ValueError, IndexError):
        return None


def local_servers(env: dict | None = None) -> list[tuple[str, str]]:
    """Servers worth probing on this PC: Ollama (honouring OLLAMA_HOST), LM Studio, llama.cpp's llama-server."""
    env = os.environ if env is None else env
    ollama = "http://127.0.0.1:11434/v1"
    host = (env.get("OLLAMA_HOST") or "").strip()
    if host:
        if not re.match(r"^https?://", host):
            host = "http://" + host
        m = re.match(r"^(https?://)([^/:]*)(:\d+)?", host)
        if m:
            h = m.group(2)
            if h in ("", "0.0.0.0", "::", "[::]"):  # a bind address, not somewhere to connect to
                h = "127.0.0.1"
            ollama = f"{m.group(1)}{h}{m.group(3) or ':11434'}/v1"
    return [("Ollama", ollama), ("LM Studio", "http://127.0.0.1:1234/v1"), ("llama.cpp", "http://127.0.0.1:8080/v1")]
