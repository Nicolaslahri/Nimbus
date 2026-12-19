"""Dev ports, Docker and homelab ops: instant commands that skip the AI.

    "what is on port 3000"      "kill port 8080"          "list dev servers"
    "list containers"           "restart the jellyfin container"      "logs for jellyfin"
    "why is jellyfin crashing"  "compose up media"        "docker prune"
    "is the NAS up"             "restart jellyfin on the server"      "status of nginx on the server"
    "tailscale status"          "wake the NAS"

Read-only by default. Anything that changes something (kill, restart, compose up, prune, wake) is described and the
user must confirm it first; with no way to ask, nothing changes. Hosts come only from ~/.ssh/config (narrowed by an
optional allowlist in devops.json in the Nimbus config dir). System processes and processes of other users are never
killed. Linux and Windows both work; macOS falls back to lsof and says so where a tool is missing.

match(text) -> (label, args) | None;  run(args, emit, confirm) -> str.  Every outside program goes through _run()
and every socket through _tcp()/_udp_broadcast(), so tests mock those.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
CONFIG = os.path.join(CONFIG_DIR, "devops.json")
SSH_CONFIG = os.path.join(HOME, ".ssh", "config")

NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,100}$")  # container, unit and host names: no shell characters
NO_WINDOW = 0x08000000 if WIN else 0

# processes that are never killed, even when they are the user's own
PROTECTED = {
    "systemd", "init", "sshd", "dockerd", "containerd", "containerd-shim", "runc", "podman", "conmon", "NetworkManager",
    "pipewire", "wireplumber", "pulseaudio", "dbus-daemon", "dbus-broker", "Xorg", "Xwayland", "Hyprland", "sway",
    "gnome-shell", "plasmashell", "kwin_wayland", "kwin_x11", "nimbusd", "quickshell", "tailscaled", "login", "agetty",
    "System", "Registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe",
    "svchost.exe", "dwm.exe", "explorer.exe", "spoolsv.exe", "MsMpEng.exe", "fontdrvhost.exe", "sihost.exe",
    "dockerd.exe", "com.docker.backend.exe", "vmmem", "wslservice.exe",
}
PROXIES = {"docker-proxy", "rootlessport", "rootlessport-child", "com.docker.backend", "com.docker.backend.exe",
           "wslrelay.exe", "vpnkit"}  # a published container port shows up as one of these
DEV_PROCS = {"node", "nodejs", "npm", "bun", "deno", "python", "python3", "uvicorn", "gunicorn", "flask", "ruby", "rails",
             "puma", "php", "php-fpm", "cargo", "go", "java", "dotnet", "vite", "next-server", "webpack", "hugo", "jekyll",
             "mongod", "redis-server", "postgres", "mysqld", "node.exe", "python.exe", "bun.exe", "deno.exe", "java.exe",
             "php.exe", "dotnet.exe", "ruby.exe", "http-server", "live-server", "caddy"}
DEV_PORTS = {80, 443, 1313, 3000, 3001, 3306, 4000, 4200, 4321, 5000, 5173, 5174, 5432, 6379, 8000, 8001, 8008, 8080,
             8081, 8443, 8888, 9000, 9229, 27017}


# ================================================================ plumbing

def _run(argv: list[str], timeout: float = 8, cwd: str | None = None) -> tuple[int, str, str]:
    """The one place outside programs run. Never raises: a missing tool is rc 127."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=cwd, stdin=subprocess.DEVNULL,
                           **({"creationflags": NO_WINDOW} if WIN else {}))
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", f"{argv[0]} is not installed"
    except subprocess.TimeoutExpired:
        return 124, "", f"{argv[0]} took longer than {timeout:g}s"
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)


def _tcp(host: str, port: int, timeout: float = 2.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _udp_broadcast(payload: bytes, addr: str = "255.255.255.255", port: int = 9) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(payload, (addr, port))


def _signal(pid: int, sig: int) -> None:
    os.kill(pid, sig)


def _sleep(s: float) -> None:
    time.sleep(s)


def have(tool: str) -> bool:
    return shutil.which(tool) is not None


def config() -> dict:
    """devops.json: {"hosts": [allowlist], "aliases": {"nas": "homeserver"}, "wol": {"nas": "AA:BB:..."},
    "compose": {"media": "/path"}, "engine": "docker|podman"}. Holds no secrets; ssh keys stay in ~/.ssh."""
    try:
        with open(CONFIG, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _aliases() -> dict[str, str]:
    a = config().get("aliases")
    return {str(k).lower(): str(v) for k, v in a.items()} if isinstance(a, dict) else {}


def _lines(text: str) -> list[str]:
    return [l for l in text.splitlines() if l.strip()]


# ================================================================ ports

def _parse_ss(out: str) -> list[dict]:
    rows = []
    for line in out.splitlines():
        f = line.split()
        if len(f) < 5 or not f[0].upper().startswith("LISTEN"):
            continue
        m = re.search(r":(\d+)$", f[3])
        if not m:
            continue
        pm = re.search(r'\(\("([^"]*)",pid=(\d+)', line)
        rows.append({"port": int(m.group(1)), "addr": f[3].rsplit(":", 1)[0].strip("[]") or "*",
                     "proc": pm.group(1) if pm else "", "pid": int(pm.group(2)) if pm else 0})
    return rows


def _parse_lsof(out: str) -> list[dict]:
    rows = []
    for line in out.splitlines():
        m = re.match(r"^(\S+)\s+(\d+)\s+\S+.*?TCP\s+(\S+):(\d+)\s+\(LISTEN\)", line)
        if m:
            rows.append({"port": int(m.group(4)), "addr": m.group(3).strip("[]"), "proc": m.group(1).replace("\\x20", " "),
                         "pid": int(m.group(2))})
    return rows


def _parse_netstat(out: str) -> list[dict]:
    rows = []
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 5 and f[0].upper() == "TCP" and f[3].upper() == "LISTENING":
            m = re.search(r":(\d+)$", f[1])
            if m and f[4].isdigit():
                rows.append({"port": int(m.group(1)), "addr": f[1].rsplit(":", 1)[0].strip("[]"), "proc": "", "pid": int(f[4])})
    return rows


def _win_names() -> dict[int, str]:
    rc, out, _ = _run(["tasklist", "/FO", "CSV", "/NH"], timeout=10)
    names = {}
    for row in csv.reader(io.StringIO(out)):
        if len(row) >= 2 and row[1].isdigit():
            names[int(row[1])] = row[0]
    return names


def listeners() -> list[dict]:
    """Every TCP listener as {port, addr, proc, pid}; proc/pid are empty for other users' sockets on Linux."""
    if WIN:
        rc, out, err = _run(["netstat", "-ano", "-p", "TCP"], timeout=10)
        if rc != 0:
            raise RuntimeError("netstat failed: " + (err or "no output"))
        rows, names = _parse_netstat(out), _win_names()
        for r in rows:
            r["proc"] = names.get(r["pid"], "")
    else:
        rows = []
        if have("ss") and not MAC:
            rc, out, err = _run(["ss", "-ltnpH"], timeout=8)
            if rc == 0:
                rows = _parse_ss(out)
        if not rows and have("lsof"):
            rc, out, err = _run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"], timeout=10)
            rows = _parse_lsof(out)
        elif not rows and not have("ss"):
            raise RuntimeError("I need ss or lsof to look at ports, and neither is installed")
    seen, uniq = set(), []
    for r in sorted(rows, key=lambda r: (r["port"], r["pid"])):
        if (r["port"], r["pid"]) not in seen:  # IPv4 and IPv6 listeners of one process are one line
            seen.add((r["port"], r["pid"]))
            uniq.append(r)
    return uniq


def engine() -> str | None:
    pref = config().get("engine")
    for e in ([pref] if pref in ("docker", "podman") else []) + ["docker", "podman"]:
        if have(e):
            return e
    return None


def container_ports() -> dict[int, str]:
    """Host port -> container name for everything the engine publishes (Docker-aware port commands)."""
    eng = engine()
    if not eng:
        return {}
    rc, out, _ = _run([eng, "ps", "--format", "{{.Names}}\t{{.Ports}}"], timeout=8)
    if rc != 0:
        return {}
    mapping: dict[int, str] = {}
    for line in out.splitlines():
        name, _, ports = line.partition("\t")
        for lo, hi in re.findall(r":(\d+)(?:-(\d+))?->", ports):
            for p in range(int(lo), int(hi or lo) + 1):
                mapping[p] = name.strip()
    return mapping


def _uid_of(pid: int) -> int | None:
    rc, out, _ = _run(["ps", "-o", "uid=", "-p", str(pid)], timeout=4)
    first = out.split()[0] if rc == 0 and out.split() else ""
    return int(first) if first.isdigit() else None


def _win_owner(pid: int) -> str:
    rc, out, _ = _run(["tasklist", "/FI", f"PID eq {pid}", "/V", "/FO", "CSV", "/NH"], timeout=10)
    for row in csv.reader(io.StringIO(out)):
        if len(row) >= 7:
            return row[6]
    return ""


def protected_reason(pid: int, proc: str) -> str | None:
    """Why a process must not be killed, or None. System processes, other users' and Nimbus itself are off limits."""
    if not pid:
        return "I can't see which process that is, so it probably isn't yours"
    if pid == 1 or (WIN and pid <= 4):
        return "that is a system process"
    if pid in (os.getpid(), os.getppid()):
        return "that is Nimbus itself"
    if proc.lower() in {p.lower() for p in PROTECTED}:
        return f"{proc} is a system process"
    if WIN:
        owner = _win_owner(pid)
        if owner.upper().startswith(("NT AUTHORITY", "NT SERVICE", "WINDOW MANAGER", "FONT DRIVER")):
            return f"{proc or 'that process'} belongs to Windows"
    else:
        uid = _uid_of(pid)
        if uid is None:
            return "I can't tell who owns that process"
        if uid == 0 or uid != os.getuid():
            return f"{proc or 'that process'} belongs to {'root' if uid == 0 else 'another user'}"
    return None


def port_info(port: int) -> dict | None:
    """What holds a port: {"port","proc","pid","addr","container"} or None when it is free."""
    rows = [r for r in listeners() if r["port"] == port]
    if not rows:
        return None
    r = rows[0]
    info = dict(r, container="")
    if r["proc"] in PROXIES or not r["pid"]:
        info["container"] = container_ports().get(port, "")
    return info


def _port_say(port: int, info: dict | None) -> dict:
    if not info:
        return {"say": f"Nothing is listening on port {port}",
                "card": {"type": "info", "icon": "lan", "title": f"Port {port} is free", "text": "No process is listening"}}
    if info["container"]:
        what = f"Docker container {info['container']}"
    elif info["proc"]:
        what = f"{info['proc']} (pid {info['pid']})"
    else:
        what = "a process I can't see (probably another user's)"
    return {"say": f"Port {port}: {what}",
            "card": {"type": "info", "icon": "lan", "title": f"Port {port}", "text": f"{what} · {info['addr']}"}}


def kill_port(port: int, force: bool, confirm) -> str:
    info = port_info(port)
    if not info:
        return f"Nothing is listening on port {port}"
    if info["container"]:  # Docker-aware: stop the container, never docker-proxy
        eng = engine() or "docker"
        if not confirm(f"Stop container {info['container']} (it publishes port {port})?"):
            return "OK, left it running"
        rc, out, err = _run([eng, "stop", info["container"]], timeout=40)
        return f"Stopped container {info['container']}, port {port} is free" if rc == 0 else f"Couldn't stop it: {err or out}"
    if info["proc"] in PROXIES:
        return f"Port {port} is held by {info['proc']} for a container I can't identify, so I left it alone"
    why = protected_reason(info["pid"], info["proc"])
    if why:
        return f"Not killing port {port}: {why}"
    name = f"{info['proc'] or 'process'} (pid {info['pid']})"
    if not confirm(f"{'Force kill' if force else 'Kill'} {name} on port {port}?"):
        return "OK, left it running"
    if WIN:
        rc, out, err = _run(["taskkill", "/PID", str(info["pid"]), "/T"] + (["/F"] if force else []), timeout=10)
        if rc != 0:
            return f"Couldn't kill it: {err or out}"
    else:
        try:
            _signal(info["pid"], signal.SIGKILL if force else signal.SIGTERM)
        except ProcessLookupError:
            pass
        except OSError as e:
            return f"Couldn't kill it: {e}"
    for _ in range(6):
        _sleep(0.5)
        if not any(r["port"] == port and r["pid"] == info["pid"] for r in listeners()):
            return f"Killed {name}, port {port} is free"
    return f"Asked {name} to stop but port {port} is still in use. Say \"force kill port {port}\" if you want it gone"


def dev_servers() -> list[dict]:
    mine, cports = [], container_ports()
    for r in listeners():
        cont = cports.get(r["port"], "")
        if cont:
            mine.append(dict(r, container=cont))
        elif r["proc"] and r["proc"].lower() not in {p.lower() for p in PROTECTED} and r["proc"] not in PROXIES \
                and (r["proc"] in DEV_PROCS or r["port"] in DEV_PORTS):
            if not WIN and r["pid"] and _uid_of(r["pid"]) != os.getuid():
                continue  # other users' and root's servers are not "yours"
            mine.append(dict(r, container=""))
    return mine


def _dev_say(rows: list[dict]) -> dict:
    if not rows:
        return {"say": "No dev servers running", "card": {"type": "info", "icon": "dns", "title": "No dev servers",
                                                          "text": "Nothing is listening on a dev port"}}
    items = [f":{r['port']}  " + (f"container {r['container']}" if r["container"] else f"{r['proc']} (pid {r['pid']})") for r in rows]
    say = f"{len(rows)} dev server{'s' if len(rows) != 1 else ''}: " + ", ".join(
        f"{r['port']} {r['container'] or r['proc']}" for r in rows[:4]) + (" and more" if len(rows) > 4 else "")
    return {"say": say, "card": {"type": "notes", "title": "Dev servers", "items": items[:8]}}


# ================================================================ containers

def _need_engine() -> str:
    eng = engine()
    if not eng:
        raise RuntimeError("Docker and Podman aren't installed here")
    return eng


def containers(all_: bool = True) -> list[dict]:
    eng = _need_engine()
    rc, out, err = _run([eng, "ps"] + (["-a"] if all_ else []) + ["--format", "{{json .}}"], timeout=10)
    if rc != 0:
        raise RuntimeError(f"{eng} said: {err or 'not running'}")
    rows = []
    for line in out.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        names = d.get("Names") or d.get("Name") or ""
        rows.append({"name": (names[0] if isinstance(names, list) else names).split(",")[0],
                     "image": d.get("Image", ""), "status": d.get("Status", ""), "state": (d.get("State") or "").lower()})
    return rows


def find_container(name: str) -> str:
    """Spoken name -> real container name; "jellyfin" finds "jellyfin-1". Raises when none or several fit."""
    names = [r["name"] for r in containers(True)]
    want = name.lower().strip()
    hits = [n for n in names if n.lower() == want] or [n for n in names if want in n.lower()]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise LookupError(f"No container called {name}")
    raise LookupError(f"{len(hits)} containers match {name}: " + ", ".join(hits[:4]))


def _containers_say(rows: list[dict]) -> dict:
    if not rows:
        return {"say": "No containers", "card": {"type": "info", "icon": "deployed_code", "title": "No containers", "text": ""}}
    up = [r for r in rows if r["state"] == "running" or r["status"].startswith("Up")]
    down = [r for r in rows if r not in up]
    items = [f"{r['name']}  ·  {r['status']}" for r in up + down]
    say = f"{len(up)} running" + (f", {len(down)} stopped: " + ", ".join(r["name"] for r in down[:3]) if down else "")
    return {"say": say, "card": {"type": "notes", "title": "Containers", "items": items[:8]}}


ERR_RX = re.compile(r"\b(error|err|exception|fatal|panic|traceback|failed|failure|cannot|can't|refused|denied|unable|"
                    r"killed|oom|segfault|critical|EADDRINUSE|ENOENT)\b", re.I)
CAUSES = [  # (pattern, plain-English cause)
    (r"EADDRINUSE|address already in use|port is already allocated", "a port it needs is already in use"),
    (r"out of memory|\bOOM\b|cannot allocate memory|OutOfMemory", "it ran out of memory"),
    (r"permission denied|EACCES", "a permission problem on a file or port"),
    (r"no space left on device", "the disk is full"),
    (r"connection refused|ECONNREFUSED|could not connect|no route to host", "it can't reach something it depends on (a database or another service)"),
    (r"password authentication failed|access denied|authentication failed|invalid credentials", "a wrong password or credential"),
    (r"no such file or directory|ENOENT|cannot find module|ModuleNotFoundError|ImportError", "a missing file or module"),
    (r"yaml|parse error|syntax error|invalid (?:config|configuration)|unknown (?:option|field)", "a bad config file"),
]


def summarize_crash(name: str, state: dict, log_lines: list[str]) -> str:
    """Plain-English reason from the exit state and the last log lines. No AI needed for the common causes."""
    bits = []
    code, oom, status, restarts = state.get("exit"), state.get("oom"), state.get("status", ""), state.get("restarts", 0)
    if oom or code == 137:
        bits.append("was killed" + (" for running out of memory" if oom else " (exit 137: killed, often out of memory or a stop)"))
    elif status == "running" and restarts:
        bits.append(f"is running but has restarted {restarts} times")
    elif status == "running":
        bits.append("is running right now and hasn't restarted")
    elif code not in (None, 0):
        bits.append(f"exited with code {code}")
    elif status in ("exited", "dead"):
        bits.append("stopped cleanly (exit 0)")
    else:
        bits.append(f"is {status or 'in an unknown state'}")
    if restarts and status != "running":
        bits.append(f"restarted {restarts} times")
    text = "\n".join(log_lines)
    cause = next((c for rx, c in CAUSES if re.search(rx, text, re.I)), "")
    errs = [l.strip() for l in log_lines if ERR_RX.search(l)]
    msg = f"{name} " + ", ".join(bits) + "."
    if cause:
        msg += f" Likely cause: {cause}."
    if errs:
        msg += f" Last error: {errs[-1][:140]}"
    elif not log_lines:
        msg += " Its log is empty."
    return msg


def _parse_state(line: str) -> dict:
    m = re.match(r"^(\S+)\s+exit=(-?\d+)\s+oom=(\w+)\s+restarts=(\d+)", line.strip())
    if not m:
        return {}
    return {"status": m.group(1), "exit": int(m.group(2)), "oom": m.group(3).lower() == "true", "restarts": int(m.group(4))}


STATE_FMT = "{{.State.Status}} exit={{.State.ExitCode}} oom={{.State.OOMKilled}} restarts={{.RestartCount}}"


def crash_report(name: str) -> dict:
    eng = _need_engine()
    real = find_container(name)
    rc, out, err = _run([eng, "inspect", "-f", STATE_FMT, real], timeout=8)
    state = _parse_state(out) if rc == 0 else {}
    rc, out, err = _run([eng, "logs", "--tail", "100", real], timeout=15)
    log = _lines(out + "\n" + err)
    say = summarize_crash(real, state, log)
    return {"say": say, "card": {"type": "notes", "title": f"Why {real}", "items": [say] + [l[:120] for l in log[-5:]]}}


def logs_report(name: str, n: int = 50) -> dict:
    eng = _need_engine()
    real = find_container(name)
    rc, out, err = _run([eng, "logs", "--tail", str(n), real], timeout=15)
    log = _lines(out + "\n" + err)
    errs = sum(1 for l in log if ERR_RX.search(l))
    say = f"Last {len(log)} lines of {real}" + (f", {errs} look like errors" if errs else ", no errors")
    return {"say": say, "card": {"type": "notes", "title": f"{real} logs", "items": [l[:120] for l in log[-8:]] or ["(empty)"]}}


def restart_container(name: str, confirm) -> str:
    eng = _need_engine()
    real = find_container(name)
    if not confirm(f"Restart container {real}?"):
        return "OK, left it alone"
    rc, out, err = _run([eng, "restart", real], timeout=60)
    return f"Restarted {real}" if rc == 0 else f"Couldn't restart {real}: {err or out}"


COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")


def _compose_dir(project: str) -> str:
    cfg = config().get("compose")
    if not isinstance(cfg, dict) or not cfg:
        raise LookupError("Tell me where your compose projects are: add them under \"compose\" in devops.json in the Nimbus config folder")
    key = project.strip().lower()
    if not key:
        if len(cfg) != 1:
            raise LookupError("Which project? " + ", ".join(sorted(cfg)[:6]))
        key = next(iter(cfg)).lower()
    hits = [k for k in cfg if k.lower() == key] or [k for k in cfg if key in k.lower()]
    if not hits:
        raise LookupError(f"I don't know a project called {project}. I know " + ", ".join(sorted(cfg)[:6]))
    if len(hits) > 1:
        raise LookupError(f"Which one: {', '.join(hits[:4])}?")
    path = os.path.expanduser(str(cfg[hits[0]]))
    if not any(os.path.exists(os.path.join(path, f)) for f in COMPOSE_FILES):
        raise LookupError(f"There's no compose file in {path}")
    return path


def compose_up(project: str, confirm) -> str:
    eng = _need_engine()
    path = _compose_dir(project)
    if not confirm(f"Run {eng} compose up -d in {path}?"):
        return "OK, not starting it"
    rc, out, err = _run([eng, "compose", "up", "-d"], timeout=300, cwd=path)
    return f"Compose is up in {os.path.basename(path.rstrip('/' + chr(92)))}" if rc == 0 else f"Compose failed: {(err or out)[-160:]}"


def prune(confirm) -> str:
    eng = _need_engine()
    if not confirm(f"{eng.capitalize()} prune: delete stopped containers, unused networks, dangling images and build cache? Volumes are kept."):
        return "OK, nothing deleted"
    rc, out, err = _run([eng, "system", "prune", "-f"], timeout=300)
    if rc != 0:
        return f"Prune failed: {err or out}"
    m = re.search(r"reclaimed space:\s*(.+)", out, re.I)
    return f"Pruned, freed {m.group(1).strip()}" if m else "Pruned"


# ================================================================ homelab hosts

def ssh_hosts(path: str | None = None) -> dict[str, dict]:
    """Concrete `Host` entries of ~/.ssh/config: {alias: {"hostname","user","port"}}. Wildcards are not hosts."""
    try:
        with open(path or SSH_CONFIG, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return {}
    hosts: dict[str, dict] = {}
    cur: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        m = re.match(r"^(\S+?)(?:\s*=\s*|\s+)(.*)$", line)
        if not m:
            continue
        k, v = m.group(1).lower(), m.group(2).strip()
        if k == "host":
            cur = [h for h in v.split() if not re.search(r"[*?!]", h) and NAME_RX.match(h)]
            for h in cur:
                hosts.setdefault(h, {"hostname": h, "user": "", "port": 22})
        elif k == "match":
            cur = []
        elif k == "hostname":
            for h in cur:
                hosts[h]["hostname"] = v
        elif k == "user":
            for h in cur:
                hosts[h]["user"] = v
        elif k == "port" and v.isdigit():
            for h in cur:
                hosts[h]["port"] = int(v)
    return hosts


def allowed_hosts() -> dict[str, dict]:
    """Hosts from ~/.ssh/config, narrowed to the "hosts" list in devops.json when there is one."""
    hosts = ssh_hosts()
    allow = config().get("hosts")
    if isinstance(allow, list) and allow:
        keep = {str(a).lower() for a in allow}
        hosts = {k: v for k, v in hosts.items() if k.lower() in keep}
    return hosts


def resolve_host(spoken: str) -> str | None:
    """"the NAS" / "server" / "homeserver" -> an allowlisted ssh alias, or None."""
    hosts = allowed_hosts()
    w = re.sub(r"^(?:the|my)\s+", "", spoken.strip().lower())
    w = _aliases().get(w, w).lower()
    exact = [h for h in hosts if h.lower() == w]
    if exact:
        return exact[0]
    part = [h for h in hosts if len(w) >= 3 and (h.lower().startswith(w) or w in re.split(r"[-._ ]", h.lower()))]
    if len(part) == 1:
        return part[0]
    if w in ("server", "home server", "homeserver", "box", "lab", "homelab") and len(hosts) == 1:
        return next(iter(hosts))
    return None


def ssh(host: str, remote: str, timeout: float = 25) -> tuple[int, str, str]:
    """Run one command on an allowlisted host. BatchMode: never prompts, so a missing key fails fast."""
    if host not in allowed_hosts():
        return 1, "", f"{host} isn't in your allowed hosts"
    return _run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", host, "--", remote], timeout=timeout)


def host_up(host: str) -> dict:
    info = allowed_hosts()[host]
    target, port = info["hostname"], info["port"]
    flag = ["-n", "1", "-w", "2000"] if WIN else (["-c", "1", "-t", "2"] if MAC else ["-c", "1", "-W", "2"])
    rc, out, _ = _run(["ping"] + flag + [target], timeout=5)
    pong = rc == 0
    ssh_up = _tcp(target, port)
    if ssh_up:
        say, sub = f"{host} is up", f"answers on port {port}"
    elif pong:
        say, sub = f"{host} is up, but SSH isn't answering", f"pings, nothing on port {port}"
    else:
        say, sub = f"{host} looks down", "no ping and no SSH answer"
    return {"say": say, "card": {"type": "info", "icon": "dns" if (pong or ssh_up) else "cloud_off", "title": host, "text": sub}}


def _unit_ok(unit: str) -> str:
    if not NAME_RX.match(unit):
        raise ValueError(f"{unit} isn't a service name I can use")
    return unit


def service_status(unit: str, host: str = "") -> dict:
    unit = _unit_ok(unit)
    where = f" on {host}" if host else ""
    if host:
        rc, out, err = ssh(host, f"systemctl status {unit} --no-pager -n 3")
    elif WIN:
        rc, out, err = _run(["sc", "query", unit], timeout=8)
        st = re.search(r"STATE\s*:\s*\d+\s+(\w+)", out)
        say = f"{unit} is {st.group(1).lower()}" if st else f"No service called {unit}"
        return {"say": say, "card": {"type": "info", "icon": "settings_suggest", "title": unit, "text": say}}
    elif have("systemctl"):
        rc, out, err = _run(["systemctl", "status", unit, "--no-pager", "-n", "3"], timeout=8)
    else:
        return {"say": "systemctl isn't available on this computer"}
    if rc in (255, 127, 124) or (rc == 1 and not out):
        return {"say": f"Couldn't check {unit}{where}: {err or 'no answer'}"}
    m = re.search(r"Active:\s*(.+)", out)
    active = m.group(1).strip() if m else ("not found" if "could not be found" in (out + err) else "unknown")
    say = f"{unit}{where}: {active.split(' since')[0].split(';')[0]}"
    return {"say": say, "card": {"type": "notes", "title": f"{unit}{where}", "items": [active] + [l[:110] for l in _lines(out)[-3:]]}}


def service_logs(unit: str, host: str = "") -> dict:
    unit = _unit_ok(unit)
    where = f" on {host}" if host else ""
    if host:
        rc, out, err = ssh(host, f"docker logs --tail 50 {unit} 2>&1 || journalctl -u {unit} -n 50 --no-pager")
    elif have("journalctl") and not WIN:
        rc, out, err = _run(["journalctl", "-u", unit, "-n", "50", "--no-pager"], timeout=10)
    else:
        return {"say": "journalctl isn't available on this computer"}
    if rc != 0 and not out:
        return {"say": f"Couldn't read logs for {unit}{where}: {err or 'no answer'}"}
    log = _lines(out)
    errs = sum(1 for l in log if ERR_RX.search(l))
    say = f"Last {len(log)} lines of {unit}{where}" + (f", {errs} look like errors" if errs else ", no errors")
    return {"say": say, "card": {"type": "notes", "title": f"{unit}{where}", "items": [l[:120] for l in log[-8:]] or ["(empty)"]}}


def remote_why(unit: str, host: str) -> dict:
    unit = _unit_ok(unit)
    rc, out, err = ssh(host, f"docker inspect -f '{STATE_FMT}' {unit} 2>/dev/null; echo ---; "
                             f"(docker logs --tail 100 {unit} 2>&1 || journalctl -u {unit} -n 100 --no-pager 2>&1)")
    if rc in (255, 127, 124) or not out:
        return {"say": f"Couldn't reach {host}: {err or 'no answer'}"}
    head, _, body = out.partition("---")
    say = summarize_crash(f"{unit} on {host}", _parse_state(head), _lines(body))
    return {"say": say, "card": {"type": "notes", "title": f"Why {unit}", "items": [say] + [l[:120] for l in _lines(body)[-5:]]}}


def remote_restart(unit: str, host: str, confirm) -> str:
    unit = _unit_ok(unit)
    if not confirm(f"Restart {unit} on {host}?"):
        return "OK, left it alone"
    rc, out, err = ssh(host, f"docker restart {unit} >/dev/null 2>&1 || sudo -n systemctl restart {unit}", timeout=70)
    if rc == 0:
        return f"Restarted {unit} on {host}"
    return f"Couldn't restart {unit} on {host}: " + (err.splitlines()[-1] if err else "it isn't a container there, and systemctl needs passwordless sudo")


def tailscale() -> dict:
    win_exe = r"C:\Program Files\Tailscale\tailscale.exe"
    exe = shutil.which("tailscale") or (win_exe if WIN and os.path.exists(win_exe) else "")
    if not exe:
        return {"say": "Tailscale isn't installed here"}
    rc, out, err = _run([exe, "status", "--json"], timeout=8)
    if rc != 0 or not out:
        return {"say": "Tailscale isn't running or you're logged out" + (f": {err}" if err else "")}
    try:
        d = json.loads(out)
    except ValueError:
        return {"say": "I couldn't read Tailscale's answer"}
    peers = list((d.get("Peer") or {}).values())
    up = [p for p in peers if p.get("Online")]
    me = d.get("Self") or {}
    items = [f"{p.get('HostName', '?')}  ·  {'online' if p.get('Online') else 'offline'}" for p in sorted(peers, key=lambda p: not p.get("Online"))]
    say = f"Tailscale is running: {len(up)} of {len(peers)} devices online"
    if d.get("BackendState") not in (None, "Running"):
        say = f"Tailscale is {d.get('BackendState')}"
    return {"say": say, "card": {"type": "notes", "title": "Tailscale" + (f" · {me['HostName']}" if me.get("HostName") else ""),
                                 "items": items[:8] or ["No other devices"]}}


MAC_RX = re.compile(r"^[0-9a-f]{2}([:-])(?:[0-9a-f]{2}\1){4}[0-9a-f]{2}$", re.I)


def magic_packet(mac: str) -> bytes:
    return b"\xff" * 6 + bytes.fromhex(re.sub(r"[:-]", "", mac)) * 16


def wol_target(spoken: str) -> tuple[str, str] | None:
    """(name, mac) from the "wol" map in devops.json (names or ssh aliases), or None."""
    wol = config().get("wol")
    if not isinstance(wol, dict):
        return None
    w = re.sub(r"^(?:the|my)\s+", "", spoken.strip().lower())
    w = _aliases().get(w, w).lower()
    for k, v in wol.items():
        if k.lower() == w and MAC_RX.match(str(v)):
            return k, str(v)
    return None


def wake(spoken: str, confirm) -> str:
    t = wol_target(spoken)
    if not t:
        return f"I don't have a MAC address for {spoken}. Add it under \"wol\" in devops.json in the Nimbus config folder"
    name, mac = t
    if not confirm(f"Send a wake-on-LAN packet to {name}?"):
        return "OK, not waking it"
    try:
        _udp_broadcast(magic_packet(mac))
    except OSError as e:
        return f"Couldn't send the packet: {e}"
    return f"Sent the wake packet to {name}. Give it a minute"


# ================================================================ the words

RULES: list[tuple[re.Pattern, callable]] = []
N = r"([A-Za-z0-9][A-Za-z0-9_.@-]*)"
HOSTSFX = r"(?:\s+on\s+(?:the\s+|my\s+)?([A-Za-z0-9][A-Za-z0-9_. -]*?)(?:\s+(?:server|box|machine|host))?)?"


def rule(pattern: str):
    def deco(fn):
        RULES.append((re.compile(pattern, re.I), fn))
        return fn
    return deco


def _host_or_none(spoken: str | None) -> str | None:
    """"" when no host was said, the alias when it is an allowed host, "?" when a host was said but isn't known."""
    if not spoken:
        return ""
    return resolve_host(spoken) or "?"


@rule(r"^(?:what(?:'s| is)|who(?:'s| is)|which (?:process|app|program) (?:is )?)\s*(?:running |listening |using |on )*(?:on |to |at |using )?"
      r"(?:the )?(?:local\s*host:|port\s+)(\d{2,5})\??$|^(?:what(?:'s| is)|who(?:'s| is)) using port (\d{2,5})\??$"
      r"|^is port (\d{2,5}) (?:in use|free|busy|taken|open|used)\??$|^(?:what(?:'s| is)|who(?:'s| is)) (?:on|using|holding) (?:port )?(\d{4,5})\??$")
def _port(m):
    return {"do": "port_info", "port": int(next(g for g in m.groups() if g))}


@rule(r"^(force\s+)?(?:kill|free(?: up)?|stop|clear|close|release)\s+(?:the\s+)?(?:process\s+(?:on|using|holding)\s+)?(?:local\s*host:|port\s+)(\d{2,5})$"
      r"|^(force\s+)?(?:kill|stop)\s+(?:whatever(?:'s| is) (?:on|using|holding))\s+port\s+(\d{2,5})$")
def _killport(m):
    g = m.groups()
    return {"do": "kill_port", "port": int(g[1] or g[3]), "force": bool(g[0] or g[2])}


@rule(r"^(?:list|show|what(?:'s| are| is)?|which|check)\s*(?:me\s+)?(?:all\s+)?(?:my\s+|the\s+)?(?:running\s+|local\s+)?"
      r"(?:dev(?:elopment)?\s+servers?|local\s+servers?|servers? (?:are |i have )?running|ports? (?:are )?(?:in use|open|listening)|"
      r"listening ports|open ports)(?:\s+(?:are\s+)?(?:running|up|on))?\??$|^dev servers?$"
      r"|^(?:what|which)\s+(?:dev(?:elopment)?|local)\s+servers?\s+(?:are\s+|do i have\s+)?(?:running|up|on)\??$")
def _devs(m):
    return {"do": "dev_servers"}


@rule(r"^(?:list|show|what(?:'s| are))\s*(?:me\s+)?(?:all\s+|my\s+|the\s+|running\s+)*(?:(?:docker|podman)\s+)?containers?(?:\s+(?:are\s+)?(?:running|up))?\??$"
      r"|^(?:which|what)\s+(?:(?:docker|podman)\s+)?containers?\s+(?:are\s+)?(?:running|up|down)\??$|^(?:docker|podman)\s+ps$")
def _list(m):
    return {"do": "containers"}


@rule(r"^restart\s+(?:the\s+)?(?:(?:docker|podman)\s+)?container\s+" + N + r"$|^restart\s+(?:the\s+)?(?:(?:docker|podman)\s+)?" + N + r"\s+container$"
      r"|^(?:docker|podman)\s+restart\s+" + N + r"$")
def _crestart(m):
    return {"do": "c_restart", "name": next(g for g in m.groups() if g)}


@rule(r"^restart\s+(?:the\s+)?" + N + r"(?:\s+(?:service|container|stack))?\s+on\s+(?:the\s+|my\s+)?([A-Za-z0-9][A-Za-z0-9_. -]*?)(?:\s+(?:server|box|machine|host))?$")
def _rrestart(m):
    host = resolve_host(m.group(2))
    if not host:
        return None  # an unknown host: let the other commands (or the AI) have it
    return {"do": "r_restart", "name": m.group(1), "host": host}


@rule(r"^why\s+(?:is|did|does|was|has|isn't|won't|wont)\s+(?:the\s+)?" + N + r"(?:\s+(?:container|service|stack))?\s+"
      r"(?:keep\s+)?(?:crash(?:ing|ed)?|restart(?:ing|ed)?|dying|died|dead|fail(?:ing|ed)?|down|exit(?:ing|ed)?|stopp?(?:ing|ed)|not\s+(?:working|running|starting|up)|"
      r"(?:keeps?|kept) (?:crashing|restarting|dying))" + HOSTSFX + r"\??$"
      r"|^what(?:'s| is)\s+wrong\s+with\s+(?:the\s+)?" + N + r"(?:\s+(?:container|service))?" + HOSTSFX + r"\??$")
def _why(m):
    g = m.groups()
    name, host = (g[0], g[1]) if g[0] else (g[2], g[3])
    h = _host_or_none(host)
    return None if h == "?" else {"do": "why", "name": name, "host": h}


@rule(r"^(?:show |get |tail |read )?(?:me )?(?:the )?(?:last )?(?:(?:container|docker|service)\s+)?logs?\s+(?:for|of|from)\s+(?:the\s+)?" + N +
      r"(?:\s+(?:container|service))?" + HOSTSFX + r"$|^(?:tail|show|read)\s+(?:the\s+)?" + N + r"\s+logs" + HOSTSFX + r"$"
      r"|^(?:journalctl|journal)\s+(?:-u\s+|for\s+|of\s+)?" + N + HOSTSFX + r"$")
def _logs(m):
    g = m.groups()
    name, host = (g[0], g[1]) if g[0] else (g[2], g[3]) if g[2] else (g[4], g[5])
    h = _host_or_none(host)
    return None if h == "?" else {"do": "logs", "name": name, "host": h}


@rule(r"^(?:(?:docker|podman)\s+)?compose\s+up(?:\s+(?:the\s+|my\s+|in\s+)?([A-Za-z0-9][A-Za-z0-9_. -]*?))?(?:\s+(?:stack|project))?$"
      r"|^(?:bring|spin|start)\s+up\s+(?:the\s+|my\s+)?([A-Za-z0-9][A-Za-z0-9_. -]*?)\s+(?:stack|project|compose)$")
def _compose(m):
    return {"do": "compose_up", "project": (m.group(1) or m.group(2) or "").strip()}


@rule(r"^(?:(?:docker|podman)\s+(?:system\s+)?prune|(?:prune|clean\s+up|clean\s+out)\s+(?:unused\s+)?(?:docker|podman|container)(?:\s+(?:stuff|images|containers|data))?|"
      r"clean\s+up\s+(?:unused\s+)?(?:docker|podman)\s+(?:stuff|images|containers|data))$")
def _prune(m):
    return {"do": "prune"}


@rule(r"^is\s+(?:the\s+|my\s+)?([A-Za-z0-9][A-Za-z0-9_. -]*?)(?:\s+(?:server|box|machine|host))?\s+(?:up|online|alive|reachable|down|awake)(?:\s+right now)?\??$"
      r"|^(?:ping|check)\s+(?:the\s+|my\s+)?([A-Za-z0-9][A-Za-z0-9_. -]*?)(?:\s+(?:server|box|machine|host))?$")
def _up(m):
    host = resolve_host(m.group(1) or m.group(2))
    return {"do": "host_up", "host": host} if host else None  # an unknown name falls through to the other commands


@rule(r"^(?:systemctl\s+status|service\s+status\s+(?:of|for)?|status\s+(?:of|for)(?:\s+the)?(?:\s+service)?|how(?:'s| is))\s*" + N + r"(?:\s+(?:service|doing))?" + HOSTSFX + r"\??$"
      r"|^is\s+" + N + r"\s+(?:service\s+)?(?:active|running)" + HOSTSFX + r"\??$")
def _status(m):
    g = m.groups()
    name, host = (g[0], g[1]) if g[0] else (g[2], g[3])
    h = _host_or_none(host)
    if h == "?" or name.lower() in ("it", "that", "this", "everything", "the", "my", "spotify", "chrome", "firefox"):
        return None
    return {"do": "svc_status", "name": name, "host": h}


@rule(r"^(?:tailscale(?:\s+status)?|(?:show|check|what(?:'s| is))\s+(?:my\s+|the\s+)?tailscale(?:\s+status)?|who(?:'s| is) on (?:my\s+)?(?:tailscale|tailnet)|"
      r"(?:what|which)\s+(?:devices|machines)\s+are\s+on\s+(?:my\s+)?(?:tailscale|tailnet)|is\s+tailscale\s+(?:up|connected|running|on)|tailnet status)\??$")
def _tail(m):
    return {"do": "tailscale"}


@rule(r"^(?:wake(?:\s+up)?|wake[- ]on[- ]lan|wol)\s+(?:the\s+|my\s+)?([A-Za-z0-9][A-Za-z0-9_. -]*?)(?:\s+(?:server|box|machine|pc|computer)|\s+(?:with|via|using)\s+wake[- ]on[- ]lan)?$")
def _wake(m):
    return {"do": "wake", "name": m.group(1)} if wol_target(m.group(1)) else None


LABELS = {"port_info": "Port", "kill_port": "Kill port", "dev_servers": "Dev servers", "containers": "Containers",
          "c_restart": "Restart container", "r_restart": "Restart on server", "why": "Why is it down", "logs": "Logs",
          "compose_up": "Compose up", "prune": "Prune", "host_up": "Host check", "svc_status": "Service status",
          "tailscale": "Tailscale", "wake": "Wake on LAN"}
CONFIRMS = {"kill_port", "c_restart", "r_restart", "compose_up", "prune", "wake"}  # everything that changes something


def match(text: str) -> tuple[str, dict] | None:
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!").strip())
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+)?", "", t, flags=re.I)
    t = re.sub(r"\s+please$", "", t, flags=re.I)
    if not t or len(t.split()) > 14:
        return None
    for rx, fn in RULES:
        m = rx.match(t)
        if m:
            args = fn(m)
            if args:
                return LABELS.get(args["do"], args["do"]), args
    return None


# ================================================================ doing it

def _no_confirm(summary: str) -> bool:
    return False  # nothing changes unless the user can be asked


def run(a: dict, emit, confirm=None) -> str:
    """Do one matched command. emit("card"/"say", ...) shows the answer; confirm(summary) -> bool asks the user."""
    do = a["do"]
    if do in CONFIRMS and confirm is None:
        r: dict | str = "I can only do that when I can ask you first, and I can't right now"
    else:
        try:
            r = _do(do, a, confirm or _no_confirm)
        except (RuntimeError, LookupError, ValueError) as e:
            r = str(e.args[0]) if e.args else str(e)
    if isinstance(r, str):
        r = {"say": r}
    if r.get("card"):
        emit("card", r["card"])
    if r.get("say"):
        emit("say", r["say"])
    return r.get("say") or "ok"


def _do(do: str, a: dict, ask) -> dict | str:
    host = a.get("host") or ""
    if do == "port_info":
        return _port_say(a["port"], port_info(a["port"]))
    if do == "kill_port":
        return kill_port(a["port"], bool(a.get("force")), ask)
    if do == "dev_servers":
        return _dev_say(dev_servers())
    if do == "containers":
        return _containers_say(containers(True))
    if do == "c_restart":
        return restart_container(a["name"], ask)
    if do == "r_restart":
        return remote_restart(a["name"], a["host"], ask)
    if do == "why":
        return remote_why(a["name"], host) if host else _why_local(a["name"])
    if do == "logs":
        return service_logs(a["name"], host) if host else _logs_local(a["name"])
    if do == "compose_up":
        return compose_up(a.get("project", ""), ask)
    if do == "prune":
        return prune(ask)
    if do == "host_up":
        return host_up(a["host"])
    if do == "svc_status":
        return service_status(a["name"], host)
    if do == "tailscale":
        return tailscale()
    if do == "wake":
        return wake(a["name"], ask)
    raise ValueError(f"unknown devops command {do}")


def _why_local(name: str) -> dict:
    """A container when the engine knows it, otherwise a local service."""
    try:
        return crash_report(name)
    except (LookupError, RuntimeError):
        if have("journalctl") and not WIN and NAME_RX.match(name):
            return service_logs(name)
        raise


def _logs_local(name: str) -> dict:
    try:
        return logs_report(name)
    except (LookupError, RuntimeError):
        if have("journalctl") and not WIN and NAME_RX.match(name):
            return service_logs(name)
        raise
