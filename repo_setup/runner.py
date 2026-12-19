"""Runs approved steps: scrubbed environment, process groups, redacted logs, timeouts, cancel, verification checks.
Also the Supervisor that keeps an installed app running in the background."""
from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from . import safety
from .model import Check, Step, Tier

WIN = sys.platform.startswith("win")


# environment names that make a program load someone else's code; no step may set them
BAD_ENV = re.compile(r"^(?:LD_[A-Z_]+|DYLD_[A-Z_]+|BASH_ENV|ENV|PROMPT_COMMAND|PYTHONSTARTUP|PERL5OPT|RUBYOPT|GIT_SSH_COMMAND|"
                     r"GIT_ASKPASS|GIT_EXEC_PATH|GIT_CONFIG_\w+|SSL_CERT_FILE|SSL_CERT_DIR|CURL_CA_BUNDLE|REQUESTS_CA_BUNDLE|"
                     r"NODE_EXTRA_CA_CERTS|NODE_TLS_REJECT_UNAUTHORIZED|PIP_TRUSTED_HOST|PIP_INDEX_URL|PIP_EXTRA_INDEX_URL)$", re.I)
LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}


class StepError(Exception):
    pass


class NotApproved(StepError):
    """The step is not in the approved plan (matched by hash)."""


class Blocked(StepError):
    """Refused by the safety rules, with the reason."""


class Cancelled(StepError):
    pass


class LimitReached(StepError):
    pass


@dataclass
class StepResult:
    rc: int | None = None
    ok: bool = False
    timed_out: bool = False
    cancelled: bool = False
    tail: list[str] = field(default_factory=list)
    seconds: float = 0.0


def kill_group(proc) -> None:
    try:
        if WIN:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass


def _spawn(argv, shell_text, cwd, env):
    kw = dict(cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
              text=True, errors="replace", bufsize=1)
    if WIN:
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    if shell_text:
        argv = ["powershell", "-NoProfile", "-Command", shell_text] if WIN else ["/bin/sh", "-c", shell_text]
    return subprocess.Popen(argv, **kw)


class Executor:
    """One per setup run. Owns the approved hash set, command budget, log file and redaction."""

    def __init__(self, root, home, log_path, approved: set[str], redactor: safety.Redactor, settings,
                 cancel: threading.Event | None = None, on_line=None, spawn=None, clock=time.monotonic, sleep=time.sleep):
        self.root, self.home = Path(root), str(home)
        self.log_path = Path(log_path)
        self.approved = set(approved)
        self.redact = redactor
        self.s = settings
        self.cancel = cancel or threading.Event()
        self.on_line = on_line or (lambda line: None)
        self.spawn = spawn or _spawn
        self.clock, self.sleep = clock, sleep
        self.count = 0
        self.started = clock()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = open(self.log_path, "a", encoding="utf-8")
        try:
            os.chmod(self.log_path, 0o600)  # logs can hold lines a pattern did not catch
        except OSError:
            pass

    def close(self) -> None:
        try:
            self._log.close()
        except OSError:
            pass

    def approve(self, step: Step) -> None:
        """Only after the user approved a plan-delta card for this exact step."""
        self.approved.add(step.sha())

    def note(self, text: str) -> None:
        line = self.redact(text)
        self._log.write(line + "\n")
        self._log.flush()
        self.on_line(line)

    # ---- running
    def run(self, step: Step, tainted: bool = False) -> StepResult:
        if step.sha() not in self.approved:
            raise NotApproved(step.title or step.id)
        if step.needs_elevation or step.tier == Tier.SYSTEM:
            raise Blocked("elevated steps go through the elevation handoff, not the runner")
        if not step.shell and (why := safety.argv_ok(step.argv)):
            raise Blocked(why)
        verdict, why = safety.check(step.command_text(), tainted=tainted)
        if verdict == safety.DENY:
            raise Blocked(why)
        if self.count >= self.s.max_cmds:
            raise LimitReached(f"{self.s.max_cmds} commands")
        if self.clock() - self.started > self.s.total_timeout_s:
            raise LimitReached("time")
        if bad := [k for k in step.env if BAD_ENV.match(str(k))]:
            raise Blocked(f"a step may not set {bad[0]}")
        cwd = (self.root / step.cwd).resolve()
        if not safety.inside(self.root, cwd) or not cwd.is_dir():
            raise Blocked("working folder is outside the project")
        self.count += 1
        env = safety.scrubbed_env(self.home, step.env)
        self.note(f"$ {step.command_text()}")
        return self._exec(step, cwd, env, step.timeout_s or self.s.cmd_timeout_s)

    def _exec(self, step, cwd, env, timeout) -> StepResult:
        t0 = self.clock()
        res = StepResult()
        tail = deque(maxlen=200)
        try:
            proc = self.spawn(step.argv, step.shell, str(cwd), env)
        except OSError as e:
            self.note(f"cannot start: {e}")
            res.rc, res.tail = 127, [f"cannot start: {e}"]
            return res

        def pump():
            for raw in proc.stdout:
                line = self.redact(raw.rstrip("\n"))
                tail.append(line)
                self._log.write(line + "\n")
                self._log.flush()
                self.on_line(line)
        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        while proc.poll() is None:
            if self.cancel.is_set():
                kill_group(proc)
                res.cancelled = True
                break
            if self.clock() - t0 > timeout:
                kill_group(proc)
                res.timed_out = True
                self.note(f"timed out after {int(timeout)}s")
                break
            self.sleep(0.05)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            kill_group(proc)
        reader.join(timeout=2)
        try:
            proc.stdout.close()
        except (OSError, AttributeError):
            pass
        res.rc = proc.returncode
        res.ok = res.rc == 0 and not res.timed_out and not res.cancelled
        res.tail, res.seconds = list(tail), self.clock() - t0
        return res

    # ---- verification: a runtime fact, never just an exit code
    def check(self, chk: Check, cwd=None) -> tuple[bool, str]:
        deadline = self.clock() + max(1, chk.timeout_s)
        last = "not checked"
        while True:
            ok, last = self._check_once(chk, cwd)
            if ok or self.clock() >= deadline or self.cancel.is_set():
                return ok, last
            self.sleep(0.5)

    def _check_once(self, chk: Check, cwd) -> tuple[bool, str]:
        sp = chk.spec
        try:
            if chk.kind == "port":
                if str(sp.get("host", "127.0.0.1")).lower() not in LOOPBACK:
                    return False, "a port check only looks at this PC"
                with socket.create_connection((sp.get("host", "127.0.0.1"), int(sp["port"])), timeout=2):
                    return True, f"port {sp['port']} open"
            if chk.kind == "http":
                u = urllib.parse.urlparse(str(sp["url"]))
                if u.scheme not in ("http", "https") or (u.hostname or "").lower() not in LOOPBACK:
                    return False, "an http check only looks at this PC"
                with urllib.request.urlopen(sp["url"], timeout=3) as r:
                    return (r.status < 500), f"HTTP {r.status}"
            if chk.kind == "file":
                p = Path(sp["path"])
                p = p if p.is_absolute() else Path(cwd or self.root) / p
                return p.exists(), f"{p} {'exists' if p.exists() else 'missing'}"
            if chk.kind == "process":
                return pid_alive(int(sp["pid"])), "process alive"
            if chk.kind == "cmd":
                argv = list(sp["argv"])
                if why := safety.argv_ok(argv):
                    return False, why
                if safety.check(safety.quote(argv))[0] == safety.DENY:
                    return False, "check command refused"
                p = subprocess.run(argv, cwd=str(cwd or self.root), env=safety.scrubbed_env(self.home, sp.get("env")),
                                   capture_output=True, text=True, timeout=min(30, chk.timeout_s), stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
                out = self.redact((p.stdout + p.stderr)[-300:])
                want = sp.get("contains")
                return (p.returncode == 0 and (not want or want in out)), f"exit {p.returncode}: {out.strip()[:120]}"
        except (OSError, ValueError, KeyError, urllib.error.URLError, subprocess.SubprocessError) as e:
            return False, str(e)[:160]
        return False, f"unknown check {chk.kind}"


def proc_start(pid: int) -> str:
    """When this process started, as the OS counts it ('' when unknown). A pid number alone can be a different
    program after a reboot; the pair (pid, start) cannot."""
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return ""


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if WIN:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie is not running
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


class Supervisor:
    """Starts installed apps in the background, remembers the pid, stops the whole process group."""

    def __init__(self, data_dir, spawn=None):
        self.data_dir = Path(data_dir)
        self.spawn = spawn or self._spawn

    def _pidfile(self, slug) -> Path:
        return self.data_dir / slug / "run.json"

    @staticmethod
    def _spawn(argv, cwd, env, log):
        kw = dict(cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        if WIN:
            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "DETACHED_PROCESS", 0)
        else:
            kw["start_new_session"] = True
        return subprocess.Popen(argv, **kw)

    def status(self, slug: str) -> dict:
        try:
            info = json.loads(self._pidfile(slug).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"running": False}
        alive = pid_alive(int(info.get("pid", 0)))
        if alive and info.get("ptime") and proc_start(int(info["pid"])) != info["ptime"]:
            alive = False  # the number was reused by some other program: it is not ours, so never signal it
        return {"running": alive, **{k: info.get(k) for k in ("pid", "port", "url", "started")}}

    def start(self, rec, clone: Path, env_extra: dict | None = None) -> dict:
        if self.status(rec.slug)["running"]:
            return self.status(rec.slug)
        launch = rec.launch
        if not launch.argv:
            raise StepError("this app has no start command")
        cwd = (Path(clone) / launch.cwd).resolve()
        if not safety.inside(clone, cwd):
            raise Blocked("start folder is outside the project")
        if safety.check(safety.quote(launch.argv), tainted=False)[0] == safety.DENY:
            raise Blocked("start command refused")
        if bad := [k for k in {**dict(launch.env or {}), **(env_extra or {})} if BAD_ENV.match(str(k))]:
            raise Blocked(f"the start command may not set {bad[0]}")
        app = self.data_dir / rec.slug
        (app / "logs").mkdir(parents=True, exist_ok=True)
        env = safety.scrubbed_env(str(app / "home"), dict(launch.env, **(env_extra or {})))
        env["HOME"] = os.environ.get("HOME", env["HOME"])  # a running app uses the user's own home for its data
        with open(app / "logs" / "run.log", "ab") as log:
            proc = self.spawn(list(launch.argv), str(cwd), env, log)
        info = {"pid": proc.pid, "port": launch.port, "url": launch.url, "started": time.time(), "ptime": proc_start(proc.pid)}
        self._pidfile(rec.slug).write_text(json.dumps(info), encoding="utf-8")
        return {"running": True, **info}

    def stop(self, slug: str) -> bool:
        st = self.status(slug)
        try:
            self._pidfile(slug).unlink()
        except OSError:
            pass
        if not st.get("running"):
            return False
        pid = int(st["pid"])
        try:
            if WIN:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=10)
            else:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
                for _ in range(40):
                    if not pid_alive(pid):
                        break
                    time.sleep(0.1)
                else:
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
        return True
