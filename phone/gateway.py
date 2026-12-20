"""The phone gateway: HTTPS + WebSocket server hosted in a thread of nimbusd, off unless phone.enabled.

Public API
    start(daemon_api, cfg=None, auth=None, **kw) -> Gateway | None   None when phone.enabled is false
    stop()
    current() -> Gateway | None
    Gateway.broadcast(frame, device_id=None)    non-blocking fan-out; safe to call from the task thread (EMIT hooks)
    Gateway.send_to(device_id, frame)
    Gateway.close_device(device_id, reason)     revoke: closes that device's live sockets
    Gateway.connected_devices(), status(), base_url(), fingerprint(), warnings

Collaborators (duck typed; the gateway never imports them)

  auth (part 2). Every request goes through it, nothing is trusted here:
    verify_request(method, target, headers, body, ip) -> verdict   target = raw request target incl. query; headers lower-case.
        verdict: an object with .ok and .device_id, or (ok, device_id), or a device id string, or None/False to refuse.
    handle_pair(method, path, body: dict, ip) -> (status, dict)    unauthenticated /pair and /pair/* (the registration step)
    issue_ticket(device_id) -> str                                  short-lived WebSocket ticket (sent after a signed POST)
    redeem_ticket(ticket, ip) -> device_id | None                   single use
    verify_challenge(device_id, nonce, sig) -> bool                 per-session signed challenge on the open socket
    is_active(device_id) -> bool                                    optional; polled to drop sockets of revoked devices
    devices() -> list[dict]                                         optional; for GET /api/devices

  daemon_api (part 3). The gateway only calls these, all optional except on_frame:
    on_frame(device_id, frame: dict, reply) -> None   inbound command frames; must return quickly (queue the work). reply(frame)
                                                      sends a frame to that device only. Binary messages arrive as {"t":"binary","data":bytes}.
    handle_api(device_id, req: Request) -> (status, obj) | (status, bytes, ctype) | Response | dict    other /api/* routes
    replay(last_seq) -> list[dict] | None      frames after last_seq, None when the gap is too large
    snapshot() -> list[dict]                   full state frames for a client that cannot be replayed
    on_connect(device_id) / on_disconnect(device_id)
    config                                     dict holding the "phone" section when start() gets no cfg

Security shape: loopback + tailnet only (LAN only with allow_lan), Host and Origin checks, signed ticket + per-session signed
challenge for WebSockets, per-IP and per-device limits, lockout after repeated failures, body size caps per route, bounded
per-client queues (a slow phone is dropped, never waited for), no request logging.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import select
import socket
import threading
import time
from urllib.parse import urlsplit

from . import tls as tlsmod
from .ratelimit import Lockout, RateLimiter, TokenBucket
from .transport import (PhoneServer, Request, Response, Route, StaticFiles, WebSocket, WsClosed, WsSession, choose_bind,
                        is_local_client, lan_ip, valid_ws_key)

log = logging.getLogger("nimbus.phone")

PROTO = 1
DEFAULTS = {
    "enabled": False,          # off until the user turns it on in Settings
    "port": 8790,              # 0 picks a random free port (tests)
    "allow_lan": False,        # also listen on the LAN address: explicit opt-in only
    "allow_http": False,       # plain HTTP on the LAN even without TLS: explicit opt-in only
    "tls": "auto",             # auto | serve | self-signed | off  (see tls.py)
    "serve_port": 8443,        # the https port tailscale serve uses when tls=serve
    "allowed_hosts": [],       # extra Host header values to accept
    "max_connections": 64,     # per listener
    "max_ws_per_device": 3,
    "ws_ping_s": 20,
    "ws_check_s": 10,          # how often a live socket re-checks that its device is still allowed
    "ws_idle_s": 75,           # no traffic at all (pings answered count) for this long: drop
    "ws_queue": 256,           # outbound frames buffered per phone before it is dropped as too slow
    "ws_rate": 40,             # inbound frames per second per socket (burst 2x)
    "max_text_frame": 256 * 1024,
    "max_binary_frame": 1024 * 1024,
    "max_api_body": 64 * 1024,
    "max_share_body": 25 * 1024 * 1024,
    "max_audio_body": 8 * 1024 * 1024,
}
INBOUND = frozenset({"task", "cancel", "confirm_answer", "review_answer", "audio_start", "audio_chunk", "audio_end",
                     "screen_start", "screen_stop", "share", "quick", "ping", "binary"})
REQUIRED_AUTH = ("verify_request", "issue_ticket", "redeem_ticket", "verify_challenge", "is_active")
PAIR_BODY = 4 * 1024
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


def default_state_dir() -> str:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    else:
        base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "nimbus", "phone")


def default_web_dir() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


def _dumps(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), default=str)


def merge_config(cfg: dict | None) -> dict:
    out = dict(DEFAULTS)
    for k, v in (cfg or {}).items():
        if k in DEFAULTS and v is not None:
            out[k] = v
    for k in ("enabled", "allow_lan", "allow_http"):  # opt-ins are the literal true and nothing else: "false" is not a yes
        out[k] = out[k] is True
    try:
        out["port"] = max(0, min(65535, int(out["port"])))
    except (TypeError, ValueError):
        out["port"] = DEFAULTS["port"]
    out["tls"] = str(out["tls"]).lower() if str(out["tls"]).lower() in ("auto", "serve", "self-signed", "off") else "auto"
    return out


def _device_of(v) -> str | None:
    """Reduce whatever auth.verify_request returned to a device id, or None to refuse."""
    if not v:
        return None
    if isinstance(v, str):
        return v
    if isinstance(v, tuple):
        return str(v[1]) if len(v) > 1 and v[0] and v[1] else None
    if getattr(v, "ok", False) and getattr(v, "device_id", None):
        return str(v.device_id)
    return None


# ================================================================ one connected phone

class Client:
    """A live WebSocket. send() never blocks: a full queue marks the phone as too slow and the session closes it."""

    def __init__(self, device_id: str, ip: str, qsize: int) -> None:
        self.device_id, self.ip = device_id, ip
        self.q: queue.Queue = queue.Queue(maxsize=qsize)
        self.wake_r, self.wake_w = socket.socketpair()
        self.wake_r.setblocking(False)
        self.wake_w.setblocking(False)
        self.close_reason: tuple[int, str] | None = None
        self.since = time.time()
        self.last_rx = time.monotonic()

    def _wake(self) -> None:
        try:
            self.wake_w.send(b"x")
        except OSError:
            pass

    def send(self, text: str, seq: int | None = None) -> bool:
        try:
            self.q.put_nowait((seq, text))
        except queue.Full:
            self.close(4408, "too slow")
            return False
        self._wake()
        return True

    def reply(self, frame: dict) -> None:
        self.send(_dumps(frame))

    def close(self, code: int, reason: str, bye: dict | None = None) -> None:
        if self.close_reason is None:
            self.close_reason = (code, reason)
            if bye is not None:
                try:
                    self.q.put_nowait((None, _dumps(bye)))
                except queue.Full:
                    pass
        self._wake()

    def drain_wake(self) -> None:
        try:
            while self.wake_r.recv(256):
                pass
        except (BlockingIOError, OSError):
            pass

    def dispose(self) -> None:
        for s in (self.wake_r, self.wake_w):
            try:
                s.close()
            except OSError:
                pass


class _Session(WsSession):
    def __init__(self, gw: "Gateway", device_id: str, ip: str) -> None:
        self.gw, self.device_id, self.ip = gw, device_id, ip
        self.limits = (gw.cfg["max_text_frame"], gw.cfg["max_binary_frame"])

    def _wait(self, ws: WebSocket, client: Client | None, sock, t: float) -> tuple[bool, bool]:
        """(socket has data, woken). select() cannot see bytes already buffered in the codec or the TLS layer."""
        if ws.pending():
            return True, False
        rs = [sock] + ([client.wake_r] if client else [])
        try:
            r, _, _ = select.select(rs, [], [], t)
        except (OSError, ValueError):
            raise WsClosed(1006, "select failed")
        return sock in r, bool(client and client.wake_r in r)

    def run(self, ws: WebSocket, sock) -> None:
        gw, cfg = self.gw, self.gw.cfg
        client = None
        try:
            # 1. per-session challenge: the phone proves it holds its device key on this very socket
            nonce = secrets.token_urlsafe(24)
            ws.send_text(_dumps({"t": "challenge", "nonce": nonce, "proto": PROTO}))
            data, _ = self._wait(ws, None, sock, 10.0)
            first = None
            if data:
                op, payload = ws.read_message()
                first = _parse(payload) if op == 1 else None
            if not first or first.get("t") != "auth" or not gw._challenge_ok(self.device_id, nonce, first.get("sig")):
                gw.auth_lock.fail(self.ip)
                ws.close(4401, "auth")
                return
            gw.auth_lock.clear(self.ip)
            try:
                last_seq = max(0, int(first.get("last_seq") or 0))
            except (TypeError, ValueError):
                last_seq = 0
            # 2. register first so nothing emitted during the replay is lost, then replay what the phone missed
            client = gw._add_client(self.device_id, self.ip)
            if client is None:
                ws.close(4429, "too many connections")
                return
            frames, mode = gw._catch_up(last_seq)
            maxseq = max([f["seq"] for f in frames if isinstance(f.get("seq"), int)] or [0])  # live frames at or below it are duplicates
            ws.send_text(_dumps({"t": "hello", "device": self.device_id, "proto": PROTO, "mode": mode,
                                 "server_ms": int(time.time() * 1000), "ping_s": cfg["ws_ping_s"]}))
            for f in frames:
                ws.send_text(_dumps(f))
            gw._call("on_connect", self.device_id)
            bucket = TokenBucket(cfg["ws_rate"], cfg["ws_rate"] * 2)
            strikes, last_ping, last_check = 0, time.monotonic(), time.monotonic()
            # 3. the loop: one thread both reads and writes, so a TLS socket is never used by two threads
            while client.close_reason is None and not gw.stopping:
                if not gw._still_active(self.device_id):  # a revoked phone gets nothing more, not even for a second
                    client.close(4403, "revoked", {"t": "bye", "reason": "revoked"})
                    break
                try:
                    while True:
                        seq, text = client.q.get_nowait()
                        if seq is not None and seq <= maxseq:
                            continue
                        ws.send_text(text)
                except queue.Empty:
                    pass
                if client.close_reason is not None:
                    break
                has, woken = self._wait(ws, client, sock, 1.0)
                if woken:
                    client.drain_wake()
                if has:
                    op, payload = ws.read_message()
                    client.last_rx = time.monotonic()
                    if not bucket.take():
                        strikes += 1
                        client.reply({"t": "error", "code": "rate_limited"})
                        if strikes > 50:
                            client.close(4429, "rate limited")
                        continue
                    self._frame(client, op, payload)
                t = time.monotonic()
                if t - client.last_rx > cfg["ws_idle_s"]:
                    client.close(4408, "idle")
                if t - last_ping >= cfg["ws_ping_s"]:
                    ws.ping()
                    last_ping = t
                if t - last_check >= cfg["ws_check_s"]:
                    last_check = t
                    if not gw._still_active(self.device_id):
                        client.close(4403, "revoked", {"t": "bye", "reason": "revoked"})
            # flush a final bye queued with the close
            try:
                while True:
                    seq, text = client.q.get_nowait()
                    if seq is None:
                        ws.send_text(text)
            except queue.Empty:
                pass
            code, reason = client.close_reason or (1001, "bye")
            ws.close(code, reason)
        except WsClosed:
            pass
        except (OSError, ValueError):
            pass
        finally:
            if client is not None:
                gw._remove_client(client)
                gw._call("on_disconnect", self.device_id)
                client.dispose()

    def _frame(self, client: Client, op: int, payload: bytes) -> None:
        if not self.gw._still_active(self.device_id):  # revoked a moment ago: this frame is not obeyed
            client.close(4403, "revoked", {"t": "bye", "reason": "revoked"})
            return
        if op == 2:
            frame = {"t": "binary", "data": payload}
        else:
            frame = _parse(payload)
            if frame is None:
                client.reply({"t": "error", "code": "bad_frame"})
                return
            if frame["t"] not in INBOUND or frame["t"] == "binary":
                client.reply({"t": "error", "code": "unknown_frame", "frame": str(frame.get("t"))[:32]})
                return
            if frame["t"] == "ping":
                client.reply({"t": "pong", "n": frame.get("n"), "server_ms": int(time.time() * 1000)})
                return
        try:
            self.gw.daemon_api.on_frame(self.device_id, frame, client.reply)
        except Exception:
            log.exception("phone frame handler failed")
            client.reply({"t": "error", "code": "internal"})


def _parse(payload: bytes) -> dict | None:
    try:
        o = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    return o if isinstance(o, dict) and isinstance(o.get("t"), str) else None


# ================================================================ the gateway

class Gateway:
    def __init__(self, daemon_api, auth, cfg: dict | None = None, state_dir: str | None = None, web_dir: str | None = None,
                 binds: list[tuple[str, str]] | None = None, tailnet=None, lan=None, runner=None) -> None:
        if auth is None:
            raise ValueError("phone gateway needs an auth backend: refusing to start without one")
        missing = [m for m in REQUIRED_AUTH if not callable(getattr(auth, m, None))]
        if missing:  # a stray callable (an emit function, a mock) must never stand in for authentication
            raise ValueError("phone gateway auth backend lacks: " + ", ".join(missing))
        self.daemon_api, self.auth = daemon_api, auth
        self.cfg = merge_config(cfg)
        self.state_dir = state_dir or default_state_dir()
        self.static = StaticFiles(web_dir or default_web_dir())
        self._binds, self._tailnet, self._lan = binds, tailnet or tlsmod.tailnet_ip, lan or lan_ip
        self._run = runner or tlsmod.run
        self.listeners: list[dict] = []
        self.servers: list[PhoneServer] = []
        self.warnings: list[str] = []
        self.allowed_hosts: set[str] = set(LOCAL_HOSTS) | {h.lower() for h in self.cfg["allowed_hosts"]}
        self.clients: dict[str, set[Client]] = {}
        self.lock = threading.Lock()
        self.stopping = False
        self.started = False
        self.serve_url: str | None = None
        self.lan_seen = False                     # a phone really connected over the home network (the only proof the firewall is open)
        self.trust_proxy = self.cfg["tls"] == "serve"
        self.ip_rl = RateLimiter(300, 60)         # signed API + websocket upgrades per address
        self.static_rl = RateLimiter(600, 60)
        self.pair_rl = RateLimiter(10, 60)
        self.dev_rl = RateLimiter(240, 60)        # per device, after a valid signature
        self.auth_lock = Lockout(8, 300, 600)     # bad signatures / tickets / challenges per address
        self.pair_lock = Lockout(10, 600, 900)    # failed pairing attempts per address
        self.api_limits = {"/api/share": self.cfg["max_share_body"], "/api/audio": self.cfg["max_audio_body"]}

    # ------------------------------------------------------------ lifecycle
    def start(self) -> "Gateway":
        if self.started:
            return self
        binds = self._binds if self._binds is not None else choose_bind(self.cfg, self._tailnet, self._lan)
        tls_dir = os.path.join(self.state_dir, "tls")
        dns = tlsmod.tailnet_dns_name(self._run) if any(k == "tailnet" for _, k in binds) or self.trust_proxy else None
        if dns:
            self.allowed_hosts.add(dns.lower())
        port = self.cfg["port"]
        for ip, kind in binds:
            try:
                plan = tlsmod.make_context(tls_dir, ip, kind, "auto" if self.cfg["tls"] == "serve" else self.cfg["tls"], dns,
                                           self.cfg["allow_http"], self._run)
            except ValueError as e:
                if kind == "local":
                    raise
                self.warnings.append(f"not listening on {ip}: {e}")
                continue
            if plan.warning:
                self.warnings.append(plan.warning)
            try:
                srv = PhoneServer((ip, port), self, kind, plan.ctx, self.cfg["max_connections"])
            except OSError as e:
                if kind == "local":
                    self.stop()
                    raise
                try:  # the shared port is taken on this address: take any free one
                    srv = PhoneServer((ip, 0), self, kind, plan.ctx, self.cfg["max_connections"])
                except OSError:
                    self.warnings.append(f"not listening on {ip}: {e}")
                    continue
            actual = srv.server_address[1]
            if port == 0:
                port = actual  # one random port shared by every address
            self.allowed_hosts.add(ip.lower())
            self.servers.append(srv)
            self.listeners.append({"ip": ip, "port": actual, "kind": kind, "tls": plan.ctx is not None, "host": plan.host,
                                   "note": plan.note, "fingerprint": plan.fingerprint, "cert": plan.kind})
            threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, name=f"phone-gw-{ip}", daemon=True).start()
        if not self.servers:
            raise OSError("phone gateway could not listen on any address")
        if self.cfg["tls"] == "serve":
            ok, info = tlsmod.serve_apply(self.listeners[0]["port"], self.cfg["serve_port"], self._run)
            if ok:
                self.serve_url = info
            else:
                self.warnings.append(f"tls=serve is not active: {info}. The gateway is reachable on this PC only.")
        self.started = True
        return self

    def stop(self) -> None:
        self.stopping = True
        if self.serve_url:
            tlsmod.serve_off(self.cfg["serve_port"], self._run)
            self.serve_url = None
        for c in self._all_clients():
            c.close(1001, "going away", {"t": "bye", "reason": "stopped"})
        stoppers = [threading.Thread(target=srv.shutdown, daemon=True) for srv in self.servers]
        for t in stoppers:
            t.start()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and self._all_clients():
            time.sleep(0.02)
        for t in stoppers:
            t.join(2)
        for srv in self.servers:
            try:
                srv.server_close()
            except OSError:
                pass
        self.servers, self.listeners, self.started = [], [], False

    # ------------------------------------------------------------ info for the bar and pairing
    def port(self, kind: str | None = None) -> int | None:
        for l in self.listeners:
            if kind is None or l["kind"] == kind:
                return l["port"]
        return None

    def base_url(self) -> str | None:
        """The URL the pairing QR should carry: the tailscale-serve URL, else the tailnet listener, else loopback."""
        if self.serve_url:
            return self.serve_url
        for kind in ("tailnet", "lan", "local"):
            for l in self.listeners:
                if l["kind"] == kind:
                    return f"{'https' if l['tls'] else 'http'}://{l['host'] if l['tls'] else l['ip']}:{l['port']}"
        return None

    def fingerprint(self) -> str | None:
        """sha256 of the TLS certificate the QR pins; None behind tailscale serve (a real public-CA certificate)."""
        for l in self.listeners:
            if l.get("fingerprint"):
                return l["fingerprint"]
        return None

    def status(self) -> dict:
        return {"running": self.started and not self.stopping, "listeners": [dict(l) for l in self.listeners],
                "url": self.base_url(), "fingerprint": self.fingerprint(), "warnings": list(self.warnings),
                "connected": self.connected_devices(), "serve": bool(self.serve_url)}

    # ------------------------------------------------------------ clients
    def _all_clients(self) -> list[Client]:
        with self.lock:
            return [c for s in self.clients.values() for c in s]

    def _add_client(self, device_id: str, ip: str) -> Client | None:
        with self.lock:
            if self.stopping or len(self.clients.get(device_id, ())) >= self.cfg["max_ws_per_device"]:
                return None
            c = Client(device_id, ip, self.cfg["ws_queue"])
            self.clients.setdefault(device_id, set()).add(c)
            return c

    def _remove_client(self, c: Client) -> None:
        with self.lock:
            s = self.clients.get(c.device_id)
            if s:
                s.discard(c)
                if not s:
                    del self.clients[c.device_id]

    def connected_devices(self) -> list[dict]:
        with self.lock:
            return [{"device": d, "sockets": len(s), "since": min(c.since for c in s)} for d, s in self.clients.items() if s]

    def broadcast(self, frame: dict, device_id: str | None = None) -> int:
        """Fan a frame out to every connected phone (or one). Never blocks; returns how many queues accepted it."""
        try:
            text = _dumps(frame)
        except (TypeError, ValueError):
            log.debug("phone frame not serialisable")
            return 0
        seq = frame.get("seq") if isinstance(frame.get("seq"), int) else None
        with self.lock:
            targets = [c for d, s in self.clients.items() if device_id in (None, d) for c in s]
        return sum(1 for c in targets if c.send(text, seq))

    def send_to(self, device_id: str, frame: dict) -> int:
        return self.broadcast(frame, device_id)

    def close_device(self, device_id: str, reason: str = "revoked") -> int:
        with self.lock:
            targets = list(self.clients.get(device_id, ()))
        for c in targets:
            c.close(4403, reason, {"t": "bye", "reason": reason})
        return len(targets)

    def close_all(self, reason: str = "revoked") -> int:
        return sum(self.close_device(d, reason) for d in [x["device"] for x in self.connected_devices()])

    def _catch_up(self, last_seq: int) -> tuple[list[dict], str]:
        frames = None
        if last_seq > 0:
            frames = self._call("replay", last_seq)
        if isinstance(frames, list):
            return [f for f in frames if isinstance(f, dict)], "replay"
        snap = self._call("snapshot")
        return [f for f in (snap or []) if isinstance(f, dict)], "snapshot"

    def _call(self, name: str, *args):
        fn = getattr(self.daemon_api, name, None)
        if not callable(fn):
            return None
        try:
            return fn(*args)
        except Exception:
            log.exception("phone daemon_api.%s failed", name)
            return None

    def _challenge_ok(self, device_id: str, nonce: str, sig) -> bool:
        if not isinstance(sig, str) or not sig:
            return False
        try:
            return bool(self.auth.verify_challenge(device_id, nonce, sig))
        except Exception:
            return False

    def _still_active(self, device_id: str) -> bool:
        fn = getattr(self.auth, "is_active", None)
        if not callable(fn):
            return True
        try:
            return bool(fn(device_id))
        except Exception:
            return False

    # ------------------------------------------------------------ app protocol for transport
    def client_ip(self, peer: str, headers: dict, listener: str) -> str:
        if self.trust_proxy and peer in ("127.0.0.1", "::1"):
            hops = [h.strip() for h in headers.get("x-forwarded-for", "").split(",") if h.strip()]
            if hops and tlsmod.ip_of(hops[-1]):  # the last hop is the one the proxy itself saw
                return hops[-1]
        return peer

    def route(self, method: str, path: str) -> Route | None:
        if path == "/ws":
            return Route("ws", 0) if method == "GET" else None
        if path == "/api" or path.startswith("/api/"):
            return Route("api", self.api_limits.get(path, self.cfg["max_api_body"]))
        if path == "/pair" and method == "POST" or path.startswith("/pair/"):
            return Route("pair", PAIR_BODY)
        if method in ("GET", "HEAD"):
            return Route("static", 0)
        return None

    def _host_ok(self, req: Request) -> bool:
        host = req.header("host").lower()
        if not host:
            return False
        if host.startswith("["):
            name = host.split("]")[0] + "]"
        else:
            name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        return name in self.allowed_hosts

    def _origin_ok(self, req: Request) -> bool:
        origin = req.header("origin")
        if not origin:
            return True  # not a browser: a signature is still required
        return urlsplit(origin).netloc.lower() == req.header("host").lower()

    def _limited(self, retry: int) -> Response:
        return Response.json(429, {"error": "slow_down", "retry_after": retry}, {"Retry-After": retry})

    def note_peer(self, req: Request) -> None:
        if req.listener == "lan" and not req.peer.startswith("127.") and req.peer != next(
                (l["ip"] for l in self.listeners if l["kind"] == "lan"), ""):
            self.lan_seen = True

    def handle(self, req: Request) -> Response:
        if not is_local_client(req.ip):
            return Response.json(403, {"error": "forbidden"}, {"_close": True})
        if not self._host_ok(req):
            return Response.json(400, {"error": "bad_host"}, {"_close": True})
        route = self.route(req.method, req.path)
        if route is None:
            return Response.json(404, {"error": "not_found"})
        if route.kind == "static":
            return self._static(req)
        if not self._origin_ok(req):
            return Response.json(403, {"error": "bad_origin"})
        if route.kind == "pair":
            return self._pair(req)
        return self._api(req)

    def _static(self, req: Request) -> Response:
        r = self.static_rl.retry_after(req.ip, count=True)
        if r:
            return self._limited(r)
        got = self.static.lookup(req.path)
        if got is None:
            return Response.json(404, {"error": "not_found"})
        body, ctype, headers = got
        return Response(200, body, ctype, headers)

    def _pair(self, req: Request) -> Response:
        left = self.pair_lock.locked(req.ip)
        if left:
            return self._limited(left)
        r = self.pair_rl.retry_after(req.ip, count=True)
        if r:
            return self._limited(r)
        body = {}
        if req.body:
            try:
                body = json.loads(req.body)
            except (ValueError, RecursionError):
                body = None
            if not isinstance(body, dict):
                self.pair_lock.fail(req.ip)
                return Response.json(400, {"error": "bad_request"})
        fn = getattr(self.auth, "handle_pair", None)
        if not callable(fn):
            return Response.json(404, {"error": "not_found"})
        try:
            status, obj = fn(req.method, req.path, body, req.ip)
        except Exception:
            log.exception("phone pairing failed")
            return Response.json(500, {"error": "server_error"})
        if status >= 400 and status != 429:
            self.pair_lock.fail(req.ip)
        elif status < 300 and req.path.rstrip("/") == "/pair":
            self.pair_lock.clear(req.ip)
        return Response.json(status, obj)

    def _api(self, req: Request) -> Response:
        left = self.auth_lock.locked(req.ip)
        if left:
            return self._limited(left)
        r = self.ip_rl.retry_after(req.ip, count=True)
        if r:
            return self._limited(r)
        try:
            device = _device_of(self.auth.verify_request(req.method, req.target, req.headers, req.body, req.ip))
        except Exception:
            log.exception("phone auth failed")
            return Response.json(500, {"error": "server_error"})
        if not device:
            self.auth_lock.fail(req.ip)
            return Response.json(401, {"error": "unauthorized"})  # never says why: no oracle for guessing
        r = self.dev_rl.retry_after(device, count=True)
        if r:
            return self._limited(r)
        p = req.path.rstrip("/")
        if p == "/api/ping" and req.method == "GET":
            return Response.json(200, {"ok": True, "t": int(time.time() * 1000), "proto": PROTO})
        if p == "/api/ws-ticket" and req.method == "POST":
            return self._ticket(device)
        if p == "/api/devices" and req.method == "GET":
            return self._devices(device)
        return self._to_daemon(device, req)

    def _ticket(self, device: str) -> Response:
        try:
            ticket = self.auth.issue_ticket(device)
        except Exception:
            log.exception("phone ticket failed")
            return Response.json(500, {"error": "server_error"})
        if not ticket:
            return Response.json(403, {"error": "forbidden"})
        return Response.json(200, {"ticket": ticket})

    def _devices(self, device: str) -> Response:
        fn = getattr(self.auth, "devices", None)
        try:
            devs = fn() if callable(fn) else []
        except Exception:
            devs = []
        live = {c["device"] for c in self.connected_devices()}
        out = []
        for d in devs or []:
            if isinstance(d, dict):
                out.append({k: v for k, v in d.items() if k not in ("pub", "public_key", "key", "secret")}
                           | {"connected": d.get("id") in live, "this": d.get("id") == device})
        return Response.json(200, {"devices": out})

    def _to_daemon(self, device: str, req: Request) -> Response:
        fn = getattr(self.daemon_api, "handle_api", None)
        if not callable(fn):
            return Response.json(404, {"error": "not_found"})
        try:
            got = fn(device, req)
        except Exception:
            log.exception("phone api failed")
            return Response.json(500, {"error": "server_error"})
        if isinstance(got, Response):
            return got
        if isinstance(got, tuple) and len(got) == 3:
            return Response(int(got[0]), got[1] if isinstance(got[1], bytes) else str(got[1]).encode(), got[2])
        if isinstance(got, tuple) and len(got) == 2:
            return Response.json(int(got[0]), got[1])
        if isinstance(got, dict):
            return Response.json(200, got)
        return Response.json(404, {"error": "not_found"})

    def ws_admit(self, req: Request):
        if not is_local_client(req.ip) or not self._host_ok(req):
            return Response.json(403, {"error": "forbidden"})
        if not self._origin_ok(req):
            return Response.json(403, {"error": "bad_origin"})
        if (req.header("upgrade").lower() != "websocket" or "upgrade" not in req.header("connection").lower()
                or req.header("sec-websocket-version") != "13" or not valid_ws_key(req.header("sec-websocket-key"))):
            return Response.json(426, {"error": "upgrade_required"}, {"Upgrade": "websocket"})
        left = self.auth_lock.locked(req.ip)
        if left:
            return self._limited(left)
        r = self.ip_rl.retry_after(req.ip, count=True)
        if r:
            return self._limited(r)
        ticket = req.query.get("ticket", "")
        device = None
        if ticket and len(ticket) <= 512:
            try:
                device = self.auth.redeem_ticket(ticket, req.ip)
            except Exception:
                device = None
        if not device:
            self.auth_lock.fail(req.ip)
            return Response.json(401, {"error": "unauthorized"})
        with self.lock:
            if len(self.clients.get(str(device), ())) >= self.cfg["max_ws_per_device"]:
                return Response.json(429, {"error": "too_many_connections"})
        return _Session(self, str(device), req.ip)


# ================================================================ module API used by nimbusd

_current: Gateway | None = None
_lock = threading.Lock()


def current() -> Gateway | None:
    return _current


def start(daemon_api, cfg: dict | None = None, auth=None, **kw) -> Gateway | None:
    """Start the gateway when phone.enabled is true; otherwise do nothing and return None. `cfg` defaults to
    daemon_api.config["phone"]; `auth` defaults to daemon_api.auth. Extra keywords go to Gateway (state_dir, web_dir, ...)."""
    global _current
    if cfg is None:
        c = getattr(daemon_api, "config", None)
        cfg = c.get("phone") if isinstance(c, dict) else None
    cfg = merge_config(cfg)
    if not cfg["enabled"]:
        return None
    with _lock:
        if _current is not None:
            return _current
        gw = Gateway(daemon_api, auth if auth is not None else getattr(daemon_api, "auth", None), cfg, **kw)
        gw.start()
        _current = gw
        return gw


def stop() -> None:
    global _current
    with _lock:
        gw, _current = _current, None
    if gw:
        gw.stop()
