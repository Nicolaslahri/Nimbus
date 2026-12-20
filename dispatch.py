#!/usr/bin/env python3
"""dispatch: send Nimbus a task from your phone, see the result there.

A small web server (standard library only) plus a phone page (dispatch_web/, installable as a PWA). The phone types or
dictates a task; it runs on this PC as a normal Nimbus task with the delete/send guard on; progress and the result
stream back as cards. No cloud relay, nothing leaves your own network: it listens on the Tailscale address (or the LAN
address) only, never on 0.0.0.0, and answers only private/tailnet clients.

  python3 dispatch.py pair      one-time pairing code, URL and QR (shown in the terminal)
  python3 dispatch.py devices   list paired phones
  python3 dispatch.py revoke ID forget a phone
  python3 dispatch.py serve     standalone test server with a stand-in host that only echoes the task

Inside nimbusd the same server is started by config {"dispatch": {"enabled": true}} or the bar's "dispatch" command.
Config keys (all optional): port 8788, bind "auto" | "tailnet" | "lan" | an address, tls "auto" | "off",
allow_http (plain HTTP on a LAN address), keep_awake "tasks" | "always" | "off", max_pending 10.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dispatch_web")

DEFAULTS = {"enabled": False, "port": 8788, "bind": "auto", "tls": "auto", "allow_http": False,
            "keep_awake": "tasks", "max_pending": 10}
MAX_TEXT = 2000          # characters in one task
MAX_BODY = 16 * 1024     # bytes in one request body
CODE_TTL = 300           # a pairing code works for 5 minutes, once
TASK_TIMEOUT = 30 * 60   # a dispatched task that runs longer than this is stopped
HISTORY = 50             # finished tasks kept
CREATE_NO_WINDOW = 0x08000000 if WIN else 0


def now() -> float:
    return time.time()


# ================================================================ rate limiting

class RateLimiter:
    """At most `limit` hits per `window` seconds for each key (sliding window)."""

    def __init__(self, limit: int, window: float, clock=now) -> None:
        self.limit, self.window, self.clock = limit, window, clock
        self.hits: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        return self.retry_after(key, count=True) == 0

    def retry_after(self, key: str, count: bool = False) -> int:
        """0 when allowed (and counted, when count is set); otherwise the seconds to wait."""
        t = self.clock()
        with self.lock:
            hits = [h for h in self.hits.get(key, []) if t - h < self.window]
            if len(hits) >= self.limit:
                self.hits[key] = hits
                return max(1, int(self.window - (t - hits[0]) + 0.999))
            if count:
                hits.append(t)
            if hits:
                self.hits[key] = hits
            else:
                self.hits.pop(key, None)
            if len(self.hits) > 4096:  # a flood of different addresses must not grow memory without end
                for k in [k for k, v in self.hits.items() if not v or t - v[-1] >= self.window]:
                    self.hits.pop(k, None)
            return 0


# ================================================================ pairing and tokens

def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


class Store:
    """Paired phones and open pairing codes, as hashes only, in one file in the config folder (mode 600).
    Reloaded before every read, so the `pair` command in another process and the running server agree."""

    def __init__(self, folder: str | None = None) -> None:
        self.folder = folder or CONFIG_DIR
        self.path = os.path.join(self.folder, "dispatch.json")
        self.lock = threading.RLock()

    def load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                d.setdefault("devices", [])
                d.setdefault("codes", [])
                return d
        except (OSError, ValueError):
            pass
        return {"devices": [], "codes": []}

    def save(self, d: dict) -> None:
        os.makedirs(self.folder, exist_ok=True)
        tmp = f"{self.path}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=2)
        if not WIN:
            os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)


class Auth:
    """One-time pairing codes in, long random device tokens out. Only hashes are stored."""

    def __init__(self, store: Store, clock=now, fail_limit: int = 5, lockout: float = 300) -> None:
        self.store, self.clock = store, clock
        self.fails = RateLimiter(fail_limit, lockout, clock)  # wrong codes per address

    def new_code(self) -> str:
        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
        with self.store.lock:
            d = self.store.load()
            t = self.clock()
            d["codes"] = [c for c in d["codes"] if c["exp"] > t][-9:] + [{"h": _hash(code), "exp": t + CODE_TTL}]
            self.store.save(d)
        return code

    def locked(self, ip: str) -> int:
        return self.fails.retry_after(ip)

    def redeem(self, code: str, name: str, ip: str) -> str | None:
        """The device token for a good code (used up by this), None for a bad one."""
        code = re.sub(r"[\s-]", "", str(code)).upper()
        with self.store.lock:
            if self.fails.retry_after(ip):
                return None
            d = self.store.load()
            t = self.clock()
            h = _hash(code)
            hit = next((c for c in d["codes"] if c["exp"] > t and hmac.compare_digest(c["h"], h)), None)
            if not hit:
                self.fails.allow(ip)  # counts a failure
                return None
            d["codes"] = [c for c in d["codes"] if c is not hit and c["exp"] > t]
            token = secrets.token_urlsafe(32)
            d["devices"].append({"id": secrets.token_hex(4), "name": (str(name) or "phone")[:40], "h": _hash(token),
                                 "created": t, "last_seen": t, "ip": ip})
            self.store.save(d)
            return token

    def verify(self, token: str) -> dict | None:
        if not token or len(token) > 200:
            return None
        h = _hash(token)
        with self.store.lock:
            d = self.store.load()
            for dev in d["devices"]:
                if hmac.compare_digest(dev["h"], h):
                    return {"id": dev["id"], "name": dev["name"]}
        return None

    def devices(self) -> list[dict]:
        return [{k: v for k, v in dev.items() if k != "h"} for dev in self.store.load()["devices"]]

    def revoke(self, dev_id: str) -> bool:
        with self.store.lock:
            d = self.store.load()
            keep = [x for x in d["devices"] if x["id"] != dev_id]
            if len(keep) == len(d["devices"]):
                return False
            d["devices"] = keep
            self.store.save(d)
            return True


# ================================================================ the task queue

class TaskQueue:
    """Tasks from phones, run one at a time through the host (the daemon). The host needs:
    start(text), busy() -> bool, answer(confirm_id, ok), stop(). Feed it the daemon's events with feed()."""

    def __init__(self, host, max_pending: int = 10, clock=now, task_timeout: float = TASK_TIMEOUT,
                 on_change=None) -> None:
        self.host, self.clock, self.max_pending, self.task_timeout = host, clock, max_pending, task_timeout
        self.on_change = on_change or (lambda active: None)  # keep-awake
        self.tasks: dict[str, dict] = {}
        self.order: list[str] = []
        self.current: dict | None = None
        self.cv = threading.Condition()
        self.closed = False
        self.worker: threading.Thread | None = None

    # ---- from the phone
    def submit(self, text: str, device: str) -> dict:
        text = " ".join(str(text).split())
        if not text:
            raise ValueError("empty task")
        if len(text) > MAX_TEXT:
            raise ValueError("task too long")
        with self.cv:
            if sum(1 for t in self.tasks.values() if t["state"] == "queued") >= self.max_pending:
                raise OverflowError("queue full")
            t = {"id": secrets.token_hex(6), "text": text, "device": device, "state": "queued", "created": self.clock(),
                 "started": None, "ended": None, "events": [], "result": "", "error": "", "confirm": None,
                 "n": 0}
            self.tasks[t["id"]] = t
            self.order.append(t["id"])
            self._trim()
            self._add(t, "queued", text="Waiting for your PC")
            self._ensure_worker()
            self.cv.notify_all()
        self._changed()
        return self.view(t)

    def cancel(self, tid: str) -> bool:
        stop = False
        with self.cv:
            t = self.tasks.get(tid)
            if not t or t["state"] in ("done", "failed", "cancelled"):
                return False
            if t["state"] == "queued":
                self._finish(t, "cancelled", error="cancelled from the phone")
            else:
                t["cancel"] = stop = True
        if stop:
            self.host.stop()
        self._changed()
        return True

    def answer(self, tid: str, cid: str, ok: bool) -> bool:
        with self.cv:
            t = self.tasks.get(tid)
            if not t or t["state"] != "running" or not t["confirm"] or t["confirm"]["id"] != cid:
                return False
            t["confirm"] = None
            self._add(t, "confirmed" if ok else "declined", text="You said yes" if ok else "You said no")
        self.host.answer(cid, bool(ok))
        return True

    # ---- views
    def view(self, t: dict, since: int = 0) -> dict:
        with self.cv:
            return {"id": t["id"], "text": t["text"], "state": t["state"], "created": t["created"],
                    "started": t["started"], "ended": t["ended"], "result": t["result"], "error": t["error"],
                    "confirm": t["confirm"], "n": t["n"], "events": [e for e in t["events"] if e["i"] >= since]}

    def get(self, tid: str) -> dict | None:
        with self.cv:
            return self.tasks.get(tid)

    def listing(self, device: str) -> list[dict]:
        with self.cv:  # newest first, this phone's own tasks, without their events
            return [self.view(self.tasks[i], since=10 ** 9) for i in reversed(self.order)
                    if self.tasks[i]["device"] == device]

    def wait(self, tid: str, since: int, timeout: float) -> dict | None:
        """Long poll: the task once it has events past `since` (or has ended), or as it is after the timeout."""
        end = time.monotonic() + timeout
        with self.cv:
            t = self.tasks.get(tid)
            while t and t["n"] <= since and t["state"] in ("queued", "running"):
                left = end - time.monotonic()
                if left <= 0 or self.closed:
                    break
                self.cv.wait(left)
            return self.view(t, since) if t else None

    # ---- from the daemon
    def feed(self, ev: str, data) -> None:
        """Every event the daemon emits. Those between a dispatched task's start and its exit belong to it."""
        with self.cv:
            t = self.current
            if not t or t["state"] != "running":
                return
            d = data if isinstance(data, dict) else {}
            if ev == "say" and data:
                t["result"] = str(data)[:4000]
                self._add(t, "say", text=str(data)[:4000])
            elif ev == "status":
                self._add(t, "status", text=str(data)[:200])
            elif ev == "step":
                self._add(t, "step", text=str(d.get("label", ""))[:200], id=str(d.get("id", ""))[:40])
            elif ev == "result":
                self._add(t, "result", id=str(d.get("id", ""))[:40], ok=bool(d.get("ok")),
                          text=str(d.get("error", ""))[:200])
            elif ev == "confirm":
                c = {"id": str(d.get("id", "")), "summary": str(d.get("summary", ""))[:300]}
                t["confirm"] = c
                self._add(t, "confirm", **c)
            elif ev == "card":
                card = self.clean_card(d)
                if card:
                    self._add(t, "card", card=card)
            elif ev == "exit":
                t["exited"] = d
                self.cv.notify_all()

    @staticmethod
    def clean_card(d: dict) -> dict | None:
        card = {k: v for k, v in d.items() if isinstance(v, (str, int, float, bool)) and len(str(v)) <= 500}
        return card or None

    # ---- internals
    def _add(self, t: dict, kind: str, **fields) -> None:
        t["n"] += 1
        t["events"].append({"i": t["n"], "at": self.clock(), "kind": kind, **fields})
        if len(t["events"]) > 200:
            del t["events"][:50]
        self.cv.notify_all()

    def _finish(self, t: dict, state: str, error: str = "") -> None:
        t["state"], t["ended"], t["confirm"] = state, self.clock(), None
        if error:
            t["error"] = error
        self._add(t, "end", state=state, text=t["result"] if state == "done" else error)

    def _trim(self) -> None:
        done = [i for i in self.order if self.tasks[i]["state"] in ("done", "failed", "cancelled")]
        for i in done[:-HISTORY] if len(done) > HISTORY else []:
            self.order.remove(i)
            self.tasks.pop(i, None)

    def _changed(self) -> None:
        with self.cv:
            active = any(t["state"] in ("queued", "running") for t in self.tasks.values())
        try:
            self.on_change(active)
        except Exception:  # noqa: BLE001
            pass

    def _ensure_worker(self) -> None:
        if self.worker is None or not self.worker.is_alive():
            self.worker = threading.Thread(target=self._run, name="dispatch-queue", daemon=True)
            self.worker.start()

    def close(self) -> None:
        with self.cv:
            self.closed = True
            self.cv.notify_all()

    def _next(self) -> dict | None:
        """The oldest queued task; None (and the worker retires) after a second with nothing to do."""
        with self.cv:
            for attempt in range(2):
                if self.closed:
                    break
                for tid in self.order:
                    if self.tasks[tid]["state"] == "queued":
                        return self.tasks[tid]
                if attempt == 0:
                    self.cv.wait(1.0)
            self.worker = None
            return None

    def _run(self) -> None:
        while not self.closed:
            t = self._next()
            if t is None:
                return
            self._run_one(t)
            self._changed()

    def _run_one(self, t: dict) -> None:
        while self.host.busy() and not self.closed:  # the user is using Nimbus right now: wait for them to finish
            time.sleep(0.5)
            if t["state"] != "queued":
                return
        with self.cv:
            if t["state"] != "queued" or self.closed:
                return
            t["state"], t["started"], self.current = "running", self.clock(), t
            t.pop("exited", None)
            self._add(t, "started", text="Running on your PC")
        try:
            self.host.start(t["text"])
        except Exception as e:  # noqa: BLE001
            with self.cv:
                self._finish(t, "failed", error=str(e)[:200] or "could not start")
                self.current = None
            return
        deadline = time.monotonic() + self.task_timeout
        with self.cv:
            while "exited" not in t and not self.closed and time.monotonic() < deadline:
                self.cv.wait(0.5)
            ex = t.get("exited")
        if ex is None:
            self.host.stop()
            with self.cv:
                self._finish(t, "failed", error="timed out" if not self.closed else "Nimbus is closing")
                self.current = None
            return
        retry = False
        with self.cv:
            self.current = None
            if ex.get("error") == "already busy":  # the desktop took the slot first: queue again, try later
                t["state"], t["started"], retry = "queued", None, True
                self._add(t, "queued", text="Waiting for your PC")
            elif t.get("cancel"):
                self._finish(t, "cancelled", error="cancelled from the phone")
            elif ex.get("ok"):
                self._finish(t, "done")
            else:
                self._finish(t, "failed", error=str(ex.get("error") or "failed")[:300])
        if retry:
            time.sleep(1)


# ================================================================ keep awake

class KeepAwake:
    """Stops the PC sleeping while dispatched work is queued (or always). OS adapters; macOS uses caffeinate,
    and where nothing works it does nothing (and says so in `how`)."""

    def __init__(self, mode: str = "tasks", popen=subprocess.Popen, platform: str | None = None) -> None:
        self.mode, self.popen = mode, popen
        self.platform = platform or sys.platform
        self.proc = None
        self.thread = None
        self.stop_ev: threading.Event | None = None
        self.on = False
        self.how = ""
        self.lock = threading.Lock()

    def set_active(self, active: bool) -> None:
        want = self.mode == "always" or (self.mode == "tasks" and active)
        if self.mode == "off":
            want = False
        with self.lock:
            if want and not self.on:
                self.on = self._acquire()
            elif not want and self.on:
                self._release()
                self.on = False

    def _acquire(self) -> bool:
        try:
            if self.platform.startswith("win"):
                self.stop_ev = threading.Event()
                ev = self.stop_ev

                def hold():  # the flag belongs to the thread that set it, so this thread holds it
                    import ctypes
                    k = ctypes.windll.kernel32  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
                    k.SetThreadExecutionState(0x80000001)
                    ev.wait()
                    k.SetThreadExecutionState(0x80000000)
                self.thread = threading.Thread(target=hold, daemon=True)
                self.thread.start()
                self.how = "SetThreadExecutionState"
                return True
            if self.platform == "darwin":
                self.proc = self.popen(["caffeinate", "-i"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.how = "caffeinate"
                return True
            if shutil.which("systemd-inhibit") or self.popen is not subprocess.Popen:
                self.proc = self.popen(["systemd-inhibit", "--what=idle:sleep", "--who=Nimbus",
                                        "--why=Phone dispatch task", "--mode=block", "sleep", "infinity"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.how = "systemd-inhibit"
                return True
        except Exception:  # noqa: BLE001
            pass
        self.how = "unavailable"
        return False

    def _release(self) -> None:
        if self.stop_ev:
            self.stop_ev.set()
            self.stop_ev = None
        if self.proc:
            try:
                self.proc.terminate()
            except Exception:  # noqa: BLE001
                pass
            self.proc = None


# ================================================================ where to listen

def _ip(s: str):
    try:
        return ipaddress.ip_address(s.split("%")[0])
    except ValueError:
        return None


CGNAT = ipaddress.ip_network("100.64.0.0/10")  # Tailscale addresses


def is_tailnet(s: str) -> bool:
    a = _ip(s)
    return bool(a and a.version == 4 and a in CGNAT)


PRIVATE = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "::1/128", "fc00::/7", "fe80::/10")]


def is_local_client(s: str) -> bool:
    """Private LAN, tailnet, loopback or link-local: the only places a request may come from."""
    a = _ip(s)
    if a is None:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return any(a.version == n.version and a in n for n in PRIVATE)


def bindable(s: str) -> bool:
    a = _ip(s)
    return bool(a and not a.is_unspecified and not a.is_multicast and is_local_client(s))


def _run(cmd: list[str], timeout: float = 6) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=CREATE_NO_WINDOW, encoding="utf-8")
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def find_tailscale() -> str | None:
    p = shutil.which("tailscale")
    if p:
        return p
    if WIN:
        c = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tailscale", "tailscale.exe")
        return c if os.path.exists(c) else None
    if MAC and os.path.exists("/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        return "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    return None


def tailnet_ip(run=_run) -> str | None:
    ts = find_tailscale()
    if ts:
        for line in run([ts, "ip", "-4"]).split():
            if is_tailnet(line):
                return line
    out = run(["ipconfig"] if WIN else ["ip", "-4", "-o", "addr"] if not MAC else ["ifconfig"])
    for m in re.finditer(r"\b(100\.(?:\d{1,3}\.){2}\d{1,3})\b", out):
        if is_tailnet(m.group(1)):
            return m.group(1)
    return None


def lan_ip() -> str | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # nothing is sent; it only picks the interface
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    a = _ip(ip)
    return ip if a and a.is_private and not a.is_loopback else None


def choose_bind(setting: str = "auto", tailnet=tailnet_ip, lan=lan_ip) -> tuple[str, str]:
    """(address, kind) for the setting. Never 0.0.0.0, never a public address. Raises ValueError when nothing fits."""
    setting = (setting or "auto").strip().lower()
    if setting in ("auto", "tailnet"):
        ip = tailnet()
        if ip:
            return ip, "tailnet"
        if setting == "tailnet":
            raise ValueError("Tailscale is not connected: no tailnet address to listen on")
    if setting in ("auto", "lan"):
        ip = lan()
        if ip:
            return ip, "lan"
        raise ValueError("no private network address found to listen on")
    if not bindable(setting):
        raise ValueError(f"refusing to listen on {setting}: only tailnet, LAN or loopback addresses are allowed")
    return setting, "tailnet" if is_tailnet(setting) else "lan" if not _ip(setting).is_loopback else "local"


# ---- HTTPS

def tls_context(folder: str, host: str, kind: str, mode: str = "auto", allow_http: bool = False,
                run=_run) -> tuple[ssl.SSLContext | None, str, str]:
    """(context or None, hostname to put in links, note). A real Tailscale certificate when the tailnet has HTTPS
    certificates on (phones can then install the page as an app); otherwise a self-signed one made with openssl;
    otherwise plain HTTP, which is only accepted on the tailnet (WireGuard already encrypts it) or when the user
    allowed it for the LAN."""
    if mode == "off":
        if kind == "lan" and not allow_http:
            raise ValueError("plain HTTP on the LAN is off: turn TLS on or set allow_http")
        return None, host, "plain HTTP (tls off)"
    os.makedirs(folder, exist_ok=True)
    ts = find_tailscale()
    if ts and kind == "tailnet":
        try:
            name = (json.loads(run([ts, "status", "--json"]) or "{}").get("Self") or {}).get("DNSName", "").rstrip(".")
        except ValueError:
            name = ""
        if name:
            cert, key = os.path.join(folder, "dispatch-ts.crt"), os.path.join(folder, "dispatch-ts.key")
            for f in (cert, key):  # an old pair must not pass for a fresh one
                if os.path.exists(f):
                    os.remove(f)
            run([ts, "cert", "--cert-file", cert, "--key-file", key, name], timeout=40)
            if os.path.exists(cert) and os.path.exists(key):
                if not WIN:
                    os.chmod(key, 0o600)
                ctx = _ctx(cert, key)
                if ctx:
                    return ctx, name, "Tailscale certificate"
    cert, key = os.path.join(folder, "dispatch.crt"), os.path.join(folder, "dispatch.key")
    if shutil.which("openssl"):
        if not (os.path.exists(cert) and os.path.exists(key)):
            run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                 "-keyout", key, "-out", cert, "-days", "825", "-subj", "/CN=Nimbus dispatch",
                 "-addext", f"subjectAltName=IP:{host}"], timeout=30)
        if os.path.exists(key):
            if not WIN:
                os.chmod(key, 0o600)
            ctx = _ctx(cert, key)
            if ctx:
                return ctx, host, "self-signed certificate (the phone asks you to trust it once)"
    if kind in ("tailnet", "local") or allow_http:
        return None, host, "plain HTTP over the tailnet (encrypted by Tailscale)" if kind == "tailnet" else "plain HTTP"
    raise ValueError("no way to make HTTPS (install openssl or enable Tailscale HTTPS certificates), "
                     "and plain HTTP on the LAN is off (allow_http)")


def _ctx(cert: str, key: str) -> ssl.SSLContext | None:
    try:
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        c.minimum_version = ssl.TLSVersion.TLSv1_2
        c.load_cert_chain(cert, key)
        return c
    except (ssl.SSLError, OSError):
        return None


# ================================================================ the web server

TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".svg": "image/svg+xml", ".webmanifest": "application/manifest+json"}
STATIC = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/style.css": "style.css",
          "/sw.js": "sw.js", "/manifest.webmanifest": "manifest.webmanifest", "/icon.svg": "icon.svg"}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


class Handler(BaseHTTPRequestHandler):
    server_version = "NimbusDispatch"
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, *a) -> None:  # no request log: URLs and addresses stay out of files
        pass

    # ---- plumbing
    def send_json(self, code: int, obj, extra: dict | None = None) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def body(self) -> dict | None:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n < 0 or n > MAX_BODY:
            return None
        try:
            o = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return None
        return o if isinstance(o, dict) else None

    def device(self) -> dict | None:
        h = self.headers.get("Authorization", "")
        return self.server.svc.auth.verify(h[7:].strip()) if h.startswith("Bearer ") else None

    def do_GET(self) -> None:
        self.route("GET")

    def do_POST(self) -> None:
        self.route("POST")

    def route(self, method: str) -> None:
        svc = self.server.svc
        ip = self.client_address[0]
        path = urlparse(self.path).path
        if not is_local_client(ip):
            return self.send_json(403, {"error": "forbidden"})
        wait = svc.ip_limit.retry_after(ip, count=True)
        if wait:
            return self.send_json(429, {"error": "slow down"}, {"Retry-After": str(wait)})
        if method == "GET" and path in STATIC:
            return self.static(STATIC[path])
        if not path.startswith("/api/"):
            return self.send_json(404, {"error": "not found"})
        try:
            self.api(method, path, svc, ip)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            pass
        except Exception:  # noqa: BLE001
            self.send_json(500, {"error": "server error"})

    def static(self, name: str) -> None:
        try:
            with open(os.path.join(WEB_DIR, name), "rb") as f:
                data = f.read()
        except OSError:
            return self.send_json(404, {"error": "not found"})
        self.send_response(200)
        self.send_header("Content-Type", TYPES.get(os.path.splitext(name)[1], "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def api(self, method: str, path: str, svc: "Service", ip: str) -> None:
        if method == "GET" and path == "/api/ping":
            return self.send_json(200, {"ok": True, "app": "nimbus-dispatch"})
        if method == "POST" and path == "/api/pair":
            wait = svc.auth.locked(ip)
            if wait:
                return self.send_json(429, {"error": "too many wrong codes"}, {"Retry-After": str(wait)})
            o = self.body()
            if o is None:
                return self.send_json(400, {"error": "bad request"})
            token = svc.auth.redeem(str(o.get("code", "")), str(o.get("name", "")), ip)
            if not token:
                return self.send_json(401, {"error": "wrong or expired code"})
            return self.send_json(200, {"token": token})
        dev = self.device()
        if not dev:
            return self.send_json(401, {"error": "not paired"})
        q = svc.queue
        if method == "GET" and path == "/api/state":
            return self.send_json(200, {"device": dev, "tasks": q.listing(dev["id"]), "keep_awake": svc.keep.mode,
                                        "busy": svc.host.busy()})
        if method == "POST" and path == "/api/logout":
            svc.auth.revoke(dev["id"])
            return self.send_json(200, {"ok": True})
        if method == "POST" and path == "/api/tasks":
            if not svc.task_limit.allow(dev["id"]):
                return self.send_json(429, {"error": "too many tasks, wait a minute"},
                                      {"Retry-After": str(svc.task_limit.retry_after(dev["id"]))})
            o = self.body()
            if o is None:
                return self.send_json(400, {"error": "bad request"})
            try:
                t = q.submit(str(o.get("text", "")), dev["id"])
            except ValueError as e:
                return self.send_json(400, {"error": str(e)})
            except OverflowError:
                return self.send_json(429, {"error": "queue is full"})
            return self.send_json(202, t)
        m = re.fullmatch(r"/api/tasks/([0-9a-f]{12})(?:/(cancel|confirm))?", path)
        if not m:
            return self.send_json(404, {"error": "not found"})
        tid, action = m.group(1), m.group(2)
        t = q.get(tid)
        if not t or t["device"] != dev["id"]:
            return self.send_json(404, {"error": "no such task"})
        if method == "GET" and not action:
            qs = parse_qs(urlparse(self.path).query)
            since_s, wait = (qs.get("since") or ["0"])[0], (qs.get("wait") or ["0"])[0]
            since = int(since_s) if since_s.isdigit() else 0
            secs = min(25.0, float(wait)) if re.fullmatch(r"\d+(\.\d+)?", wait) else 0.0
            return self.send_json(200, q.wait(tid, since, secs) if secs else q.view(t, since))
        if method == "POST" and action == "cancel":
            return self.send_json(200, {"ok": q.cancel(tid)})
        if method == "POST" and action == "confirm":
            o = self.body()
            if o is None:
                return self.send_json(400, {"error": "bad request"})
            return self.send_json(200, {"ok": q.answer(tid, str(o.get("id", "")), o.get("ok") is True)})
        return self.send_json(404, {"error": "not found"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16

    def __init__(self, addr, svc: "Service", ctx: ssl.SSLContext | None) -> None:
        self.svc, self.ctx = svc, ctx
        super().__init__(addr, Handler)

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(30)
        if self.ctx:
            try:  # handshake in the request's own thread would be better, but a failed one just raises here
                sock = self.ctx.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
            except (ssl.SSLError, OSError):
                sock.close()
                raise
        return sock, addr

    def handle_error(self, request, client_address) -> None:  # a bad client is not worth a traceback on the console
        pass

    def finish_request(self, request, client_address):
        if self.ctx:
            try:
                request.do_handshake()
            except (ssl.SSLError, OSError):
                return
        super().finish_request(request, client_address)


# ================================================================ the service

class Service:
    def __init__(self, host, cfg: dict | None = None, folder: str | None = None, clock=now) -> None:
        c = dict(DEFAULTS)
        c.update(cfg or {})
        self.cfg, self.host, self.folder = c, host, folder or CONFIG_DIR
        self.store = Store(self.folder)
        self.auth = Auth(self.store, clock)
        self.keep = KeepAwake(str(c["keep_awake"]))
        self.queue = TaskQueue(host, int(c["max_pending"]), clock, on_change=self.keep.set_active)
        self.ip_limit = RateLimiter(120, 60, clock)    # requests a minute per address (a long poll is one)
        self.task_limit = RateLimiter(10, 60, clock)   # tasks a minute per phone
        self.server: Server | None = None
        self.thread: threading.Thread | None = None
        self.url = ""
        self.note = ""

    def start(self) -> str:
        """Start listening; returns the base URL. Raises ValueError with a plain reason when it cannot."""
        if self.server:
            return self.url
        addr, kind = choose_bind(str(self.cfg["bind"]))
        ctx, name, note = tls_context(self.folder, addr, kind, str(self.cfg["tls"]), bool(self.cfg["allow_http"]))
        port = int(self.cfg["port"])
        try:
            self.server = Server((addr, port), self, ctx)
        except OSError as e:
            raise ValueError(f"cannot listen on {addr}:{port}: {e.strerror or e}") from e
        self.url = f"{'https' if ctx else 'http'}://{name if ':' not in name else '[' + name + ']'}:{self.server.server_address[1]}"
        self.note = note
        self.thread = threading.Thread(target=self.server.serve_forever, name="dispatch-http", daemon=True)
        self.thread.start()
        return self.url

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        self.queue.close()
        self.keep.set_active(False)

    def pair_info(self) -> dict:
        """A fresh one-time code and the link that carries it (in the #fragment: it never reaches a server log)."""
        code = self.auth.new_code()
        return {"url": self.url, "code": code, "link": f"{self.url}/#code={code}", "expires_in": CODE_TTL,
                "note": self.note}

    def feed(self, ev: str, data) -> None:
        self.queue.feed(ev, data)


def qr_text(link: str) -> str:
    """The link as a terminal QR code when the `qrencode` tool is there, else an empty string."""
    exe = shutil.which("qrencode")
    if not exe:
        return ""
    try:
        r = subprocess.run([exe, "-t", "ANSIUTF8", "-m", "1", "-o", "-", link], capture_output=True, text=True, timeout=5, encoding="utf-8")
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def qr_svg(link: str, path: str) -> bool:
    """The link as an SVG QR file (for the bar to show); needs `qrencode`."""
    exe = shutil.which("qrencode")
    if not exe:
        return False
    try:
        return subprocess.run([exe, "-t", "SVG", "-m", "2", "-o", path, link], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# ================================================================ nimbusd hooks

class DaemonHost:
    """The host a Service uses inside nimbusd: runs a task as a normal Nimbus task with the guard on."""

    def __init__(self, daemon) -> None:
        self.d = daemon

    def busy(self) -> bool:
        t = self.d.task
        return bool(t and not t.stopped and getattr(t, "_running", False)) or bool(self.d.jobs.waiting())

    def start(self, text: str) -> None:
        self.d.start({"cmd": "run", "text": text, "mode": "drive", "ask_deletes": True, "source": "phone"})

    def answer(self, cid: str, ok: bool) -> None:
        t = self.d.task
        if t:
            t.answer(cid, ok)

    def stop(self) -> None:
        t = self.d.task
        if t:
            t.stop("stopped from the phone")


def cfg_of(daemon_cfg: dict) -> dict:
    c = daemon_cfg.get("dispatch")
    return c if isinstance(c, dict) else {}


def attach(daemon, emit, hooks: list, save_config=None) -> "Controller":
    """Called once by the daemon: registers the event hook, starts the server when enabled in config."""
    ctl = Controller(daemon, emit, save_config)
    hooks.append(ctl.feed)
    if cfg_of(daemon.cfg).get("enabled") is True:
        threading.Thread(target=ctl.enable, args=(False,), daemon=True).start()
    return ctl


class Controller:
    """What the bar's {"cmd":"dispatch","what":"pair|enable|disable|status|revoke"} talks to."""

    def __init__(self, daemon, emit, save_config=None) -> None:
        self.d, self.emit, self.save_config = daemon, emit, save_config
        self.svc: Service | None = None
        self.lock = threading.Lock()

    def feed(self, ev: str, data) -> None:
        svc = self.svc
        if svc:
            svc.feed(ev, data)

    def enable(self, persist: bool = True) -> Service | None:
        with self.lock:
            if self.svc and self.svc.server:
                return self.svc
            svc = Service(DaemonHost(self.d), cfg_of(self.d.cfg))
            try:
                url = svc.start()
            except ValueError as e:
                self.emit("card", {"type": "info", "icon": "phonelink_off", "title": "Phone dispatch is off",
                                   "text": str(e)})
                return None
            self.svc = svc
            if persist and self.save_config:
                self.save_config("dispatch", {**cfg_of(self.d.cfg), "enabled": True})
            self.emit("dispatch", {"on": True, "url": url, "note": svc.note})
            return svc

    def disable(self) -> None:
        with self.lock:
            svc, self.svc = self.svc, None
        if svc:
            svc.stop()
        if self.save_config:
            self.save_config("dispatch", {**cfg_of(self.d.cfg), "enabled": False})
        self.emit("dispatch", {"on": False})

    def command(self, o: dict) -> None:
        what = str(o.get("what", "status"))
        if what == "disable":
            return self.disable()
        if what == "revoke" and self.svc:
            ok = self.svc.auth.revoke(str(o.get("id", "")))
            self.emit("say", "Phone forgotten." if ok else "No such phone.")
            return self.emit("dispatch", {"on": True, "url": self.svc.url, "devices": self.svc.auth.devices(), "keep_awake": self.svc.keep.mode})
        svc = self.enable() if what in ("enable", "pair") else self.svc
        if not svc:
            return self.emit("dispatch", {"on": False}) if what == "status" else None
        if what == "pair":
            info = svc.pair_info()
            svg = os.path.join(svc.folder, "dispatch-pair.svg")
            info["qr"] = svg if qr_svg(info["link"], svg) else ""
            if info["qr"] and not WIN:
                os.chmod(svg, 0o600)
            self.emit("dispatch", {"on": True, "pair": info})
            self.emit("card", {"type": "info", "icon": "smartphone", "title": "Pair your phone",
                               "text": f"Open {info['url']} on the phone and enter {info['code']} "
                                       f"(valid {info['expires_in'] // 60} minutes, once)."})
        elif what == "status":
            self.emit("dispatch", {"on": True, "url": svc.url, "devices": svc.auth.devices(), "keep_awake": svc.keep.mode})


# ================================================================ command line

class EchoHost:
    """A stand-in for `serve`: it answers every task with what it was told."""

    def __init__(self) -> None:
        self.feed = lambda ev, data: None
        self._busy = False

    def busy(self) -> bool:
        return self._busy

    def start(self, text: str) -> None:
        def go():
            self._busy = True
            self.feed("status", "Working…")
            time.sleep(1)
            self.feed("step", {"id": "1", "label": "Think about it"})
            time.sleep(1)
            self.feed("say", f"You asked: {text}")
            self.feed("exit", {"outcome": "done", "verified": None, "ok": True, "ms": 2000})
            self._busy = False
        threading.Thread(target=go, daemon=True).start()

    def answer(self, cid: str, ok: bool) -> None:
        pass

    def stop(self) -> None:
        pass


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "help"
    store = Store()
    auth = Auth(store)
    cfg = {}
    try:
        with open(os.path.join(CONFIG_DIR, "config.json"), encoding="utf-8") as f:
            cfg = cfg_of(json.load(f))
    except (OSError, ValueError):
        pass
    if cmd == "devices":
        for d in auth.devices():
            print(f"{d['id']}  {d['name']}  paired {time.strftime('%Y-%m-%d %H:%M', time.localtime(d['created']))}")
        return 0
    if cmd == "revoke" and len(argv) > 1:
        print("forgotten" if auth.revoke(argv[1]) else "no such phone")
        return 0
    if cmd == "pair":
        c = {**DEFAULTS, **cfg}
        try:
            addr, kind = choose_bind(str(c["bind"]))
        except ValueError as e:
            print(f"Cannot pair: {e}", file=sys.stderr)
            return 1
        code = auth.new_code()
        scheme = "http" if c["tls"] == "off" or (kind == "tailnet" and not shutil.which("openssl") and not find_tailscale()) else "https"
        link = f"{scheme}://{addr}:{c['port']}/#code={code}"
        print(f"Pairing code {code}  (once, {CODE_TTL // 60} minutes)\nOpen on the phone: {link}")
        print("The scheme above is a guess until Nimbus is running; the bar's pair card shows the exact link.")
        print(qr_text(link))
        return 0
    if cmd == "serve":
        host = EchoHost()
        svc = Service(host, {**cfg, "enabled": True})
        host.feed = svc.feed
        try:
            print("Listening on", svc.start(), "-", svc.note)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
        info = svc.pair_info()
        print(f"Pairing code {info['code']}\nOpen on the phone: {info['link']}")
        print(qr_text(info["link"]))
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            svc.stop()
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
