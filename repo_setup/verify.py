"""Verify an installed app really works, by running it. Never just an exit code.

`start(ctx, plan, clone, rec)` is the `Services.start` hook. It runs between the install steps and the pipeline's
own check, and it leaves behind a `plan.launch.check` that the pipeline's Executor can evaluate:
  server   start in the background, learn the real port from the log, probe /health, /api/health, /ping, /, keep the
           app running; the check is an http or port check on what actually answered
  gui      start, let it settle, make sure it is alive and its log has no Traceback/panic/FATAL
  compose  run the up command, then `docker compose ps`: everything running, nothing restarting
  cli      try `--help`, `--version`, `-h`; fall back to a pytest collect-only smoke run when a venv has pytest
If the app does not come up, the check is a failing one that carries the reason ("exited: ModuleNotFoundError..."),
so the pipeline reports installed_unverified with the cause instead of claiming success."""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

from . import safety
from .model import Check
from .runner import Blocked, StepError, Supervisor, pid_alive

GUI_SETTLE_S = 10.0  # how long a GUI app must stay alive, crash-free, before it counts as running
HEALTH_PATHS = ("/health", "/api/health", "/ping", "/")
_LOCAL = ("127.0.0.1", "localhost", "::1", "[::1]")
_PORT_RXS = [
    re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\]|\[::\]):(\d{2,5})", re.I),
    re.compile(r"\b(?:listening|serving|running|started|server)\b[^\n]{0,60}?\bport[: ]+(\d{2,5})", re.I),
    re.compile(r"\blistening (?:on|at) [^\n]*?:(\d{2,5})\b", re.I),
]
_CRASH_RX = re.compile(r"Traceback \(most recent call last\)|\bpanic:|\bFATAL\b|[Ss]egmentation fault|\bsegfault\b|"
                       r"ModuleNotFoundError|Error: Cannot find module|EADDRINUSE|[Aa]ddress already in use|"
                       r"error while loading shared libraries")
_FIRST_RUN = [
    (re.compile(r"first (?:user|account)[^.\n]{0,40}(?:admin|administrator)|create (?:an? )?(?:admin|account)|sign ?up", re.I),
     "First visit: you may need to create the first account yourself (it usually becomes the admin). I will not create accounts."),
    (re.compile(r"download(?:s|ed)? (?:the )?(?:models?|weights|checkpoints)|pull (?:a |the )?model", re.I),
     "Models or data files may need a separate download. I will ask before downloading them."),
]


# ---- log reading

def read_tail(path, limit: int = 20000) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - limit))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def learn_port(text: str) -> int | None:
    """The real port, from the log lines ("Running on http://127.0.0.1:5000", "Local: http://localhost:5174").
    The last mention wins: Vite and friends print "port in use, trying another" first."""
    best, best_pos = None, -1
    for rx in _PORT_RXS:
        for m in rx.finditer(text):
            if m.start() >= best_pos and 1 <= int(m[1]) <= 65535:
                best, best_pos = int(m[1]), m.start()
    return best


def crash_line(text: str) -> str:
    """The most telling error line in a log, or ''."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    hit = [i for i, ln in enumerate(lines) if _CRASH_RX.search(ln)]
    if not hit:
        return ""
    last = lines[-1] if re.search(r"\w+(?:Error|Exception)\b|panic|FATAL", lines[-1]) else lines[hit[-1]]
    return last[:200]


def first_run_notes(clone) -> list[str]:
    for name in ("README.md", "readme.md", "README.rst", "README"):
        try:
            text = (Path(clone) / name).read_text(errors="replace", encoding="utf-8")[:60000]
        except OSError:
            continue
        return [msg for rx, msg in _FIRST_RUN if rx.search(text)]
    return []


def read_dotenv(clone) -> dict:
    out = {}
    try:
        for line in (Path(clone) / ".env").read_text(errors="replace", encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip().removeprefix("export ").strip(), v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            if k:
                out[k] = v
    except OSError:
        pass
    return out


# ---- probes

def port_open(port: int, host: str = "127.0.0.1", timeout: float = 1.0) -> bool:
    if not port:
        return False
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _get_status(url: str, timeout: float = 3.0, hops: int = 3) -> int:
    """GET, following at most `hops` redirects, local addresses only. Returns the final status."""
    for _ in range(hops + 1):
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or (u.hostname or "") not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("not a local address")
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        conn = cls(u.hostname, u.port or (443 if u.scheme == "https" else 80), timeout=timeout)
        try:
            conn.request("GET", (u.path or "/") + (f"?{u.query}" if u.query else ""), headers={"User-Agent": "nimbus-verify"})
            resp = conn.getresponse()
            status, loc = resp.status, resp.getheader("Location")
            resp.read(2048)
        finally:
            conn.close()
        if 300 <= status < 400 and loc:
            url = urllib.parse.urljoin(url, loc)
            continue
        return status
    return status


def http_probe(base: str, paths=HEALTH_PATHS, getter=None) -> dict:
    """Probe a local web app. Alive = 2xx/3xx, or 401/403 (a login page counts).
    -> {"alive": bool, "good_url": first 2xx/3xx URL or "", "statuses": {path: status}}"""
    get = getter or _get_status
    out = {"alive": False, "good_url": "", "statuses": {}}
    for p in paths:
        url = urllib.parse.urljoin(base, p)
        try:
            st = get(url)
        except (OSError, http.client.HTTPException, ValueError):
            continue
        out["statuses"][p] = st
        if st < 400:
            out["alive"] = True
            out["good_url"] = out["good_url"] or url
            break
        if st in (401, 403):
            out["alive"] = True
    return out


def window_seen(pid: int, run=None) -> bool | None:
    """Best effort: did the process open a window? True/False, or None when no tool can tell."""
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace"))
    try:
        p = run(["hyprctl", "clients", "-j"])
        if p.returncode == 0:
            return any(int(c.get("pid", -1)) == pid for c in json.loads(p.stdout or "[]"))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    try:
        p = run(["wmctrl", "-lp"])
        if p.returncode == 0:
            return any(len(ln.split()) > 2 and ln.split()[2] == str(pid) for ln in p.stdout.splitlines())
    except (OSError, subprocess.SubprocessError):
        pass
    return None


# ---- checks the pipeline's Executor can evaluate

def _safe_msg(text: str, n: int = 110) -> str:
    return re.sub(r"[^A-Za-z0-9 .,:_/()-]+", " ", text).strip()[:n] or "unknown"


def failing(reason: str, timeout_s: int = 1) -> Check:
    """A check that always fails and says why. The pipeline shows it as 'Check said: ...'."""
    return Check("cmd", {"argv": [sys.executable, "-c", f"import sys; sys.stderr.write({_safe_msg(reason)!r}); sys.exit(1)"]},
                 timeout_s=timeout_s)


def absolutize(argv: list[str], cwd) -> list[str]:
    """Arguments that name files under the launch folder become absolute, so a check can run from the clone root."""
    out = []
    for i, a in enumerate(argv):
        p = Path(cwd) / a
        looks_like_path = "/" in a or "\\" in a or bool(os.path.splitext(a)[1]) or i == 0
        out.append(str(p) if (not a.startswith("-") and looks_like_path and p.exists()) else a)
    return out


def _run_cmd(argv, cwd, home, timeout=20, runner=None):
    if safety.check(safety.quote(argv))[0] == safety.DENY:
        return None
    run = runner or (lambda a, **kw: subprocess.run(a, **kw))
    try:
        return run(argv, cwd=str(cwd), env=safety.scrubbed_env(home), capture_output=True, text=True,
                   timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None


def cli_check(launch, clone, home, runner=None) -> Check | None:
    """Pick the first of --help, --version, -h, version that exits 0 with output. None when nothing works."""
    cwd = (Path(clone) / launch.cwd).resolve()
    if not safety.inside(clone, cwd) or not launch.argv:
        return None
    base = absolutize(list(launch.argv), cwd)
    for flag in ("--help", "--version", "-h", "version"):
        argv = base + [flag]
        p = _run_cmd(argv, clone, home, 20, runner)
        if p is not None and p.returncode == 0 and (p.stdout + p.stderr).strip():
            return Check("cmd", {"argv": argv, "env": dict(launch.env or {})}, timeout_s=30)
    return None


def smoke_check(clone, home, runner=None) -> Check | None:
    """pytest --collect-only in the app's own venv: catches import errors without running the test suite."""
    clone = Path(clone)
    for rel in (".venv/bin/python", ".venv/Scripts/python.exe"):
        py = clone / rel
        if py.exists():
            break
    else:
        return None
    if not ((clone / "tests").is_dir() or (clone / "pytest.ini").exists() or (clone / "test").is_dir()):
        return None
    p = _run_cmd([str(py), "-c", "import pytest"], clone, home, 20, runner)
    if p is None or p.returncode != 0:
        return None
    return Check("cmd", {"argv": [str(py), "-m", "pytest", "--collect-only", "-q"]}, timeout_s=120)


# ---- the hook

def _project_flag(argv: list[str]) -> list[str]:
    for i, a in enumerate(argv):
        if a in ("-p", "--project-name") and i + 1 < len(argv):
            return ["-p", argv[i + 1]]
        if a.startswith("--project-name="):
            return ["-p", a.split("=", 1)[1]]
    return []


def compose_state(rows_text: str) -> tuple[bool, str]:
    """`docker compose ps --format json` -> (all running and healthy?, why not)."""
    rows = []
    text = rows_text.strip()
    try:
        data = json.loads(text) if text.startswith("[") else [json.loads(ln) for ln in text.splitlines() if ln.strip()]
        rows = data if isinstance(data, list) else [data]
    except ValueError:
        return False, "could not read the container list"
    if not rows:
        return False, "no containers are running"
    for r in rows:
        name, state, health = r.get("Service") or r.get("Name") or "?", str(r.get("State", "")).lower(), str(r.get("Health", "")).lower()
        if state != "running":
            return False, f"{name} is {state or 'not running'}"
        if health in ("unhealthy", "starting"):
            return False, f"{name} is {health}"
    return True, ""


def start(ctx, plan, clone, rec, *, supervisor=None, clock=time.monotonic, sleep=time.sleep, run=None):
    """Services.start. Starts the app if it is a server, GUI or compose app, and fills in `plan.launch.check`
    from what was actually observed. Returns a callable that stops the app, or None."""
    launch, clone = plan.launch, Path(clone)
    s = ctx.settings
    app = Path(ctx.app_dir)
    log_path = app / "logs" / "run.log"
    say = lambda text: ctx.step(log=ctx.redactor(text))  # noqa: E731
    if not launch.argv:
        return None
    for note in first_run_notes(clone):
        say("note: " + note)
    dotenv = read_dotenv(clone)
    for v in dotenv.values():
        ctx.redactor.add(v)
    record = lambda **kw: _write_report(app, launch.kind, **kw)  # noqa: E731

    if launch.kind == "cli":
        chk = launch.check or cli_check(launch, clone, app / "home", run) or smoke_check(clone, app / "home", run)
        launch.check = chk
        say("verify: " + (f"{chk.kind} check ready" if chk else "no automatic check found"))
        record(check=chk.to_json() if chk else None)
        return None

    sup = supervisor or Supervisor(s.data_dir)
    timeout = max(5, (launch.check.timeout_s if launch.check else 0) or 90)

    if launch.kind == "compose":
        return _start_compose(ctx, plan, clone, say, record, dotenv, timeout, clock, sleep, run)

    env_extra = dict(dotenv, PYTHONUNBUFFERED="1")
    already_open = bool(launch.port) and port_open(launch.port)
    try:
        info = sup.start(rec, clone, env_extra)
    except (StepError, Blocked, OSError) as e:
        launch.check = failing(f"could not start: {e}")
        say(f"verify: could not start: {e}")
        record(error=str(e))
        return None
    pid = int(info["pid"])
    stopper = lambda: sup.stop(rec.slug)  # noqa: E731
    t0 = clock()
    port = launch.port or 0

    if launch.kind == "gui":
        settle = GUI_SETTLE_S
        while clock() - t0 < settle:
            if ctx.cancel.is_set():
                stopper()
                return None
            if not pid_alive(pid):
                break
            sleep(0.25)
        text = read_tail(log_path)
        bad = crash_line(text)
        if not pid_alive(pid) or bad:
            reason = bad or "the app exited right after starting"
            launch.check = failing(f"exited: {reason}" if not pid_alive(pid) else f"crashed: {reason}")
            say(f"verify: {reason}")
            record(error=reason, log_tail=ctx.redactor(text[-800:]))
            stopper()
            return None
        seen = window_seen(pid)
        say("verify: process alive" + ("" if seen is None else (", window opened" if seen else ", no window seen yet")))
        launch.check = Check("process", {"pid": pid}, timeout_s=5)
        record(pid=pid, window=seen)
        return stopper

    # server
    reason = ""
    while True:
        if ctx.cancel.is_set():
            stopper()
            return None
        text = read_tail(log_path)
        learned = learn_port(text)
        if learned:
            port = learned
        alive = pid_alive(pid)
        if port and port_open(port) and (alive or not already_open):
            break  # up (or it daemonized and the port is ours)
        if not alive:
            reason = crash_line(text) or "the app exited before opening its port"
            reason = f"exited: {reason}"
            break
        if not port and clock() - t0 > 8:
            say("verify: no port known; the process is alive")
            launch.check = Check("process", {"pid": pid}, timeout_s=5)
            record(pid=pid, port=0)
            return stopper
        if clock() - t0 > timeout:
            reason = f"nothing listening on port {port or '?'} after {int(timeout)}s"
            break
        sleep(0.5)
    if reason:
        launch.check = failing(reason)
        say("verify: " + reason)
        record(error=reason, log_tail=ctx.redactor(read_tail(log_path)[-800:]))
        stopper()
        return None

    base = f"http://127.0.0.1:{port}"
    probe = http_probe(base)
    if port != launch.port or not launch.url:
        if launch.url:
            u = urllib.parse.urlsplit(launch.url)
            launch.url = urllib.parse.urlunsplit((u.scheme, f"{u.hostname}:{port}", u.path, u.query, u.fragment))
        else:
            launch.url = base + "/"
        launch.port = port
        _update_run_json(app, rec.slug, port, launch.url)
    if probe["good_url"]:
        launch.check = Check("http", {"url": probe["good_url"]}, timeout_s=20)
        say(f"verify: web page answered ({probe['good_url']})")
    else:
        launch.check = Check("port", {"port": port}, timeout_s=20)
        say(f"verify: port {port} is open" + (" (login page)" if probe["alive"] else ""))
    record(port=port, url=launch.url, statuses=probe["statuses"])
    return stopper


def _update_run_json(app: Path, slug: str, port: int, url: str) -> None:
    path = app / "run.json"
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        info.update(port=port, url=url)
        path.write_text(json.dumps(info), encoding="utf-8")
    except (OSError, ValueError):
        pass


def _write_report(app: Path, kind: str, **kw) -> None:
    try:
        app.mkdir(parents=True, exist_ok=True)
        (app / "verify.json").write_text(json.dumps(dict(kind=kind, at=time.time(), **kw), default=str), encoding="utf-8")
    except OSError:
        pass


def _start_compose(ctx, plan, clone, say, record, dotenv, timeout, clock, sleep, run):
    launch = plan.launch
    cwd = (clone / launch.cwd).resolve()
    if not safety.inside(clone, cwd) or safety.check(safety.quote(launch.argv), tainted=False)[0] == safety.DENY:
        launch.check = failing("start command refused")
        record(error="refused")
        return None
    env = safety.scrubbed_env(os.environ.get("HOME", str(ctx.app_dir)), dict(launch.env or {}, **dotenv))
    runner = run or subprocess.run
    try:
        p = runner(list(launch.argv), cwd=str(cwd), env=env, capture_output=True, text=True, timeout=1800,
                   stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        launch.check = failing(f"compose failed: {e}")
        record(error=str(e))
        return None
    if p.returncode != 0:
        lines = (p.stderr or p.stdout or "").strip().splitlines()
        why = ctx.redactor(lines[-1] if lines else "compose up failed")
        launch.check = failing(f"compose failed: {why}")
        say("verify: compose failed: " + why)
        record(error=why)
        return None
    ps = ["docker", "compose", *_project_flag(launch.argv), "ps", "--format", "json"]
    t0, why = clock(), ""
    while True:
        if ctx.cancel.is_set():
            return None
        q = runner(ps, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        ok, why = compose_state(q.stdout) if q.returncode == 0 else (False, "docker compose ps failed")
        if ok or clock() - t0 > timeout:
            break
        sleep(2)
    if not ok:
        launch.check = failing(f"containers not healthy: {why}")
        say("verify: " + why)
        record(error=why)
        return None
    say("verify: all containers running")
    launch.check = (Check("port", {"port": launch.port}, timeout_s=30) if launch.port
                    else Check("cmd", {"argv": ps, "contains": '"running"'}, timeout_s=30))
    record(containers="running")

    def stopper():
        runner(["docker", "compose", *_project_flag(launch.argv), "stop"], cwd=str(cwd), env=env,
               capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    return stopper
