"""Setup detection: what is on this machine, as check results {status, detail, fix}.

status is ok | warn | fail | todo | na | checking. Detection never makes a network call (the local-server probe only
opens a TCP connection to 127.0.0.1), never logs or returns a secret, and runs checks in worker threads with a 5 s
cache, so it stays under about 150 ms cold. Checks that belong to other parts (mic, hotkeys, ...) come in through
EXTERNAL; while a part has none loaded its id answers todo / "not checked"."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

WIN = sys.platform.startswith("win")
TTL = 5.0  # seconds a result stays fresh
BUDGET = 2.0  # seconds before a slow check is reported as "checking" instead of blocking everything
PORTS = ((8080, "llama.cpp"), (11434, "Ollama"), (1234, "LM Studio"), (5001, "KoboldCpp"))
PROBE_TIMEOUT = 0.4

# Ids other parts own. A missing provider answers todo / "not checked".
PART_CHECKS = ("mic", "voice_engine", "hotkeys", "input_control", "screen_capture", "talkback", "browser", "premiere")
BUILTIN_IDS = ("brain", "claude_cli", "local_servers", "os", "desktop", "python", "install_log")
ALL_IDS = BUILTIN_IDS + PART_CHECKS

clock = time.monotonic  # tests replace this
EXTERNAL: dict = {}  # id -> fn() -> {status, detail, fix}, filled by the package from the cmd_*.py CHECKS
# What the daemon knows and this module does not (set by nimbus_onboarding.register). All optional.
HOOKS: dict = {"config_dir": None, "log_path": None, "api_keys": lambda: [], "servers": lambda: 0}

_cache: dict = {}
_lock = threading.Lock()
_ALIVE = ("ok", "warn", "fail", "todo", "na", "checking")


def result(status: str, detail: str = "", fix: dict | None = None, **data) -> dict:
    r = {"status": status, "detail": detail, "fix": fix, "checked": True}
    if data:
        r["data"] = data
    return r


def _home() -> str:
    return os.path.expanduser("~")


# ---------------------------------------------------------------- Claude Code

def claude_login(home: str | None = None, now: float | None = None) -> dict:
    """Judge the Claude Code login by the credentials file's content, not its existence. Valid when it parses, holds an
    access token that has not expired, or an expired one with a refresh token that still works (Claude Code renews it
    itself). Returns {valid, reason}; never the tokens."""
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(home or _home(), ".claude")
    p = os.path.join(base, ".credentials.json")
    if not os.path.isfile(p):
        return {"valid": False, "reason": "missing"}
    try:
        with open(p, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {"valid": False, "reason": "unreadable"}
    oauth = raw.get("claudeAiOauth") if isinstance(raw, dict) else None
    if not isinstance(oauth, dict):
        return {"valid": False, "reason": "empty"}
    access, refresh = oauth.get("accessToken"), oauth.get("refreshToken")
    if not (isinstance(access, str) and access.strip()):
        return {"valid": False, "reason": "empty"}
    now_ms = (now if now is not None else time.time()) * 1000
    exp = oauth.get("expiresAt")
    if not isinstance(exp, (int, float)) or exp > now_ms:
        return {"valid": True, "reason": "ok"}
    rexp = oauth.get("refreshTokenExpiresAt")
    if isinstance(refresh, str) and refresh.strip() and (not isinstance(rexp, (int, float)) or rexp > now_ms):
        return {"valid": True, "reason": "ok"}
    return {"valid": False, "reason": "expired"}


def find_claude() -> str | None:
    """The claude CLI on PATH or in the folders its installers use. A flat look only (no directory walks)."""
    hit = shutil.which("claude")
    if hit:
        return hit
    h, env = _home(), os.environ.get
    names = ("claude.exe", "claude.cmd", "claude") if WIN else ("claude",)
    dirs = [os.path.join(h, ".local", "bin"), os.path.join(h, ".claude", "local"), os.path.join(h, ".npm-global", "bin"),
            os.path.join(h, ".bun", "bin"), os.path.join(h, ".volta", "bin"), "/usr/local/bin", "/opt/homebrew/bin"]
    if WIN:
        dirs += [os.path.join(env("APPDATA", ""), "npm"), os.path.join(env("LOCALAPPDATA", ""), "pnpm"),
                 os.path.join(env("LOCALAPPDATA", ""), "Programs", "claude"), os.path.join(h, "scoop", "shims")]
    for d in dirs:
        for n in names:
            if d and os.path.isfile(os.path.join(d, n)):
                return os.path.join(d, n)
    return None


def probe_ports(ports=PORTS, timeout: float = PROBE_TIMEOUT) -> list[dict]:
    """Which local model servers accept a connection on 127.0.0.1, probed in parallel."""
    def one(item):
        port, name = item
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            return s.connect_ex(("127.0.0.1", port)) == 0
        except OSError:
            return False
        finally:
            s.close()
    with ThreadPoolExecutor(max_workers=len(ports)) as ex:
        hits = list(ex.map(one, ports))
    return [{"name": n, "port": p} for (p, n), ok in zip(ports, hits) if ok]


# ---------------------------------------------------------------- built-in checks

def check_claude_cli() -> dict:
    if not find_claude():
        return result("todo", "Claude Code is not installed", {"label": "Install and sign in", "do": "signin"},
                      found=False, signed_in=False)
    login = claude_login()
    if os.environ.get("ANTHROPIC_API_KEY") and not login["valid"]:
        return result("ok", "Claude Code with an API key from the environment", None, found=True, signed_in=True)
    if login["valid"]:
        return result("ok", "Claude Code, signed in", None, found=True, signed_in=True)
    why = {"expired": "the sign-in expired", "missing": "not signed in"}.get(login["reason"], "the sign-in is unreadable")
    return result("warn", f"Claude Code is installed but {why}", {"label": "Sign in", "do": "signin"},
                  found=True, signed_in=False)


def check_local_servers() -> dict:
    found = probe_ports()
    if not found:
        return result("todo", "No local model server found", None, servers=[])
    names = ", ".join(f"{s['name']} :{s['port']}" for s in found)
    return result("ok", names, None, servers=found)


def check_brain(cli: dict | None = None, servers: dict | None = None) -> dict:
    """Something to think with: a working Claude login, an API key, or a local server. Says which, never the key."""
    cli = cli or run_check("claude_cli")
    servers = servers or run_check("local_servers")
    via = []
    if cli["status"] == "ok":
        via.append("claude")
    try:
        keys = [str(k) for k in HOOKS["api_keys"]()]
    except Exception:  # noqa: BLE001
        keys = []
    if keys:
        via.append("key")
    try:
        configured = int(HOOKS["servers"]() or 0)
    except Exception:  # noqa: BLE001
        configured = 0
    if configured:
        via.append("server")
    if servers["status"] == "ok":
        via.append("local")
    if not via:
        fix = {"label": "Sign in with Claude", "do": "signin"} if cli.get("data", {}).get("found") else None
        return result("fail", "No AI brain yet: sign in to Claude, add an API key, or start a local server", fix, via=[])
    first = via[0]
    detail = {"claude": "Claude, signed in", "key": "API key for " + ", ".join(keys),
              "server": "A model server you added", "local": "Local server: " + servers["detail"]}[first]
    return result("ok", detail, None, via=via)


def check_os() -> dict:
    name = "windows" if WIN else ("darwin" if sys.platform == "darwin" else "linux")
    session = "" if WIN else (os.environ.get("XDG_SESSION_TYPE") or ("wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11")).lower()
    return result("ok", name + (f" ({session})" if session else ""), None, name=name, session=session)


def check_desktop() -> dict:
    if WIN:
        return result("ok", "windows", None, name="windows")
    de = (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "").lower()
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or "hypr" in de:
        name = "hyprland"
    elif "gnome" in de or "unity" in de:
        name = "gnome"
    elif "kde" in de or "plasma" in de:
        name = "kde"
    else:
        name = de.split(":")[0] or "unknown"
    return result("ok", name, None, name=name)


def check_python() -> dict:
    return result("ok", sys.executable or "python", None, version=".".join(map(str, sys.version_info[:3])))


def check_install_log() -> dict:
    p = HOOKS.get("log_path")
    if not p:
        p = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(_home(), "AppData", "Local"), "nimbus", "nimbus.log") \
            if WIN else os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.join(_home(), ".cache")), "nimbus.log")
    return result("ok" if os.path.exists(p) else "todo", p, None, path=p)


BUILTIN = {"claude_cli": check_claude_cli, "local_servers": check_local_servers, "os": check_os,
           "desktop": check_desktop, "python": check_python, "install_log": check_install_log}


# ---------------------------------------------------------------- running

def _unchecked() -> dict:
    return {"status": "todo", "detail": "not checked", "fix": None, "checked": False}


def _normalize(r) -> dict:
    if not isinstance(r, dict) or r.get("status") not in _ALIVE:
        return {"status": "warn", "detail": "check returned nothing usable", "fix": None, "checked": True}
    out = {"status": r["status"], "detail": str(r.get("detail") or ""), "fix": r.get("fix") or None,
           "checked": r.get("checked", True)}
    if r.get("data") is not None:
        out["data"] = r["data"]
    return out


_SECRET = re.compile(r"\b(?:sk|pk|rk|key|ghp|xox[a-z])[-_][A-Za-z0-9_\-]{8,}|Bearer\s+\S+", re.I)


def redact(text: str) -> str:
    return _SECRET.sub("[hidden]", text)


def _safe(fn):
    try:
        r = _normalize(fn())
    except Exception as e:  # noqa: BLE001  never leak the message: it may carry a path or value
        r = {"status": "warn", "detail": f"check failed ({type(e).__name__})", "fix": None, "checked": True}
    r["detail"] = redact(r["detail"])
    return r


def run_check(cid: str, force: bool = False) -> dict:
    """One check, from the cache while fresh."""
    now = clock()
    with _lock:
        hit = _cache.get(cid)
        if hit and not force and now - hit[0] < TTL:
            return hit[1]
    if cid == "brain":
        r = _safe(check_brain)
    else:
        fn = EXTERNAL.get(cid) or BUILTIN.get(cid)
        r = _safe(fn) if fn else (_unchecked() if cid in PART_CHECKS else {"status": "na", "detail": "unknown check",
                                                                           "fix": None, "checked": False})
    with _lock:
        _cache[cid] = (clock(), r)
    return r


def run_all(ids=None, force: bool = False) -> dict:
    """Every check (or just ids) in parallel worker threads. Slow ones past BUDGET come back as 'checking' and
    finish in the background (the cache picks them up). brain reuses claude_cli and local_servers from the same run."""
    ids = list(ids or (ALL_IDS + tuple(i for i in EXTERNAL if i not in ALL_IDS)))
    out: dict = {}
    pending = {}
    ex = ThreadPoolExecutor(max_workers=8)
    try:
        for cid in ids:
            if cid != "brain":
                pending[cid] = ex.submit(run_check, cid, force)
        done, _ = wait(pending.values(), timeout=BUDGET)
        for cid, fut in pending.items():
            out[cid] = fut.result() if fut in done else {"status": "checking", "detail": "", "fix": None, "checked": True}
        if "brain" in ids:
            now = clock()
            with _lock:
                hit = _cache.get("brain")
            if hit and not force and now - hit[0] < TTL:
                out["brain"] = hit[1]
            else:
                cli = out.get("claude_cli") or run_check("claude_cli")
                srv = out.get("local_servers") or run_check("local_servers")
                if "checking" in (cli["status"], srv["status"]):
                    out["brain"] = {"status": "checking", "detail": "", "fix": None, "checked": True}
                else:
                    r = _safe(lambda: check_brain(cli, srv))
                    with _lock:
                        _cache["brain"] = (clock(), r)
                    out["brain"] = r
    finally:
        ex.shutdown(wait=False)
    return {cid: out[cid] for cid in ids}


def cached(ids=None) -> dict:
    """Whatever is in the cache now (stale or not); ids never run are 'checking'."""
    ids = list(ids or (ALL_IDS + tuple(i for i in EXTERNAL if i not in ALL_IDS)))
    with _lock:
        return {cid: (_cache[cid][1] if cid in _cache else {"status": "checking", "detail": "", "fix": None, "checked": True})
                for cid in ids}


def invalidate(ids=None) -> None:
    with _lock:
        for cid in list(ids) if ids else list(_cache):
            _cache.pop(cid, None)
