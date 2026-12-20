"""HTTP and WebSocket plumbing for the phone gateway (standard library only).

This module knows nothing about devices or Nimbus. It parses requests into `Request` objects, hands them to an `app` object
(the Gateway), writes the `Response` it returns, and runs the RFC 6455 WebSocket codec. Limits are enforced here: header
and body sizes, slow clients (socket timeouts), concurrent connections, frame sizes.

app protocol (what the Gateway implements):
    app.route(method, path)      -> Route | None        body-size policy for a path, before any body is read
    app.handle(req)              -> Response            ordinary HTTP
    app.ws_admit(req)            -> Response | WsSession  a Response rejects the upgrade; a WsSession is run after the handshake
    app.client_ip(peer, headers, listener) -> str
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import socket
import ssl
import struct
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

from . import tls as tlsmod
from .tls import is_tailnet, ip_of

WIN = sys.platform.startswith("win")
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
HEADER_TIMEOUT = 15.0       # a request must arrive within this long, per socket read
MAX_TARGET = 2048           # request-target length
MAX_HEADERS = 64


# ================================================================ addresses

_PRIVATE_NETS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "::1/128", "fc00::/7", "fe80::/10")]


def is_local_client(s: str) -> bool:
    """Private LAN, tailnet, loopback or link-local: the only places a request may come from."""
    a = ip_of(s)
    if a is None:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return any(a.version == n.version and a in n for n in _PRIVATE_NETS)


def lan_ip() -> str | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # nothing is sent; it only picks the interface
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    a = ip_of(ip)
    return ip if a and a.is_private and not a.is_loopback and not is_tailnet(ip) else None


def choose_bind(cfg: dict | None = None, tailnet=tlsmod.tailnet_ip, lan=lan_ip) -> list[tuple[str, str]]:
    """[(address, kind)] to listen on: always 127.0.0.1, plus the tailnet address (100.64.0.0/10) when Tailscale is up.
    Never 0.0.0.0 and never a LAN address unless `allow_lan` is set. With tls=serve (Tailscale terminates HTTPS and forwards
    to loopback) only loopback is listed."""
    cfg = cfg or {}
    out: list[tuple[str, str]] = [("127.0.0.1", "local")]
    if str(cfg.get("tls", "auto")).lower() == "serve":
        return out
    t = tailnet()
    if t and is_tailnet(t):
        out.append((t, "tailnet"))
    if cfg.get("allow_lan") is True:
        l = lan()
        a = ip_of(l) if l else None
        if a and a.is_private and not a.is_unspecified and l not in [o[0] for o in out]:
            out.append((l, "lan"))
    return out


# ================================================================ request / response

@dataclass
class Request:
    method: str
    target: str                     # raw request target: path plus query, what a signature covers
    path: str
    query: dict
    headers: dict                   # lower-case names
    body: bytes
    ip: str                         # client address used for limits (the proxied client behind tailscale serve)
    peer: str                       # the socket peer
    listener: str                   # "local" | "tailnet" | "lan"
    tls: bool

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    ctype: str = "application/json; charset=utf-8"
    headers: dict = field(default_factory=dict)

    @staticmethod
    def json(status: int, obj, headers: dict | None = None) -> "Response":
        return Response(status, json.dumps(obj, separators=(",", ":"), default=str).encode(), headers=dict(headers or {}))


@dataclass
class Route:
    kind: str            # "static" | "pair" | "api" | "ws"
    max_body: int = 0


# ================================================================ static files

TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
         ".webp": "image/webp", ".ico": "image/x-icon", ".json": "application/json", ".webmanifest": "application/manifest+json",
         ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8", ".map": "application/json"}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; img-src 'self' data: blob:; "
       "media-src 'self' blob:; connect-src 'self'; worker-src 'self'; manifest-src 'self'; font-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
MAX_STATIC = 8 * 1024 * 1024


class StaticFiles:
    """The PWA shell. Public on purpose (the app has to load before it can pair) and holds nothing private."""

    def __init__(self, root: str) -> None:
        self.root = os.path.realpath(root)

    def lookup(self, path: str):
        """(bytes, content-type, headers) or None."""
        if "\x00" in path or "\\" in path:
            return None
        rel = path.lstrip("/") or "index.html"
        parts = rel.split("/")
        if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
            if rel != "index.html":
                return None
        ext = os.path.splitext(parts[-1])[1].lower()
        if ext == "":  # an app route such as /settings or /pair: the page itself handles it
            rel, ext = "index.html", ".html"
        if ext not in TYPES:
            return None
        full = os.path.realpath(os.path.join(self.root, *rel.split("/")))
        if os.path.commonpath([full, self.root]) != self.root or not os.path.isfile(full):
            return None
        try:
            if os.path.getsize(full) > MAX_STATIC:
                return None
            with open(full, "rb") as f:
                data = f.read()
        except OSError:
            return None
        h = {"Cache-Control": "no-cache"}
        if rel == "sw.js":
            h["Service-Worker-Allowed"] = "/"
        return data, TYPES[ext], h


# ================================================================ WebSocket codec

class WsClosed(Exception):
    def __init__(self, code: int = 1006, reason: str = "") -> None:
        super().__init__(f"{code} {reason}")
        self.code, self.reason = code, reason


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")


def valid_ws_key(key: str) -> bool:
    try:
        return len(base64.b64decode(key, validate=True)) == 16
    except (ValueError, TypeError):
        return False


class WebSocket:
    """Server side of RFC 6455 over an already upgraded socket. Used from one thread only (the session loop): it both
    reads and writes, so a TLS socket is never touched by two threads at once."""

    def __init__(self, sock, max_text: int = 256 * 1024, max_binary: int = 1024 * 1024) -> None:
        self.sock, self.max_text, self.max_binary = sock, max_text, max_binary
        self.closed = False
        self.close_sent = False
        self.buf = b""

    # -- reading
    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise WsClosed(1006, "connection lost")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def pending(self) -> bool:
        """Bytes already received but not yet parsed (select() cannot see them)."""
        if self.buf:
            return True
        p = getattr(self.sock, "pending", None)
        return bool(p and p())

    def read_message(self) -> tuple[int, bytes]:
        """Next complete data message as (opcode 1|2, payload). Answers pings, raises WsClosed on close or bad framing."""
        msg_op, parts, size = 0, [], 0
        while True:
            b1, b2 = self._read(2)
            fin, rsv, op = b1 & 0x80, b1 & 0x70, b1 & 0x0F
            if rsv:
                raise self._fail(1002, "reserved bits")
            if not b2 & 0x80:
                raise self._fail(1002, "client frames must be masked")
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            if op >= 8:  # control frame
                if n > 125 or not fin:
                    raise self._fail(1002, "bad control frame")
            else:
                limit = self.max_binary if (msg_op or op) == 2 else self.max_text
                if size + n > limit:
                    raise self._fail(1009, "message too big")
            mask = self._read(4)
            data = self._read(n) if n else b""
            if n:
                data = _unmask(data, mask)
            if op == 8:
                code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 1005
                self.close(1000)
                raise WsClosed(code, data[2:].decode("utf-8", "replace"))
            if op == 9:
                self.send(10, data)
                continue
            if op == 10:
                continue
            if op in (1, 2):
                if msg_op:
                    raise self._fail(1002, "unexpected new message")
                msg_op = op
            elif op == 0:
                if not msg_op:
                    raise self._fail(1002, "unexpected continuation")
            else:
                raise self._fail(1002, "unknown opcode")
            parts.append(data)
            size += n
            if fin:
                payload = b"".join(parts)
                if msg_op == 1:
                    try:
                        payload.decode("utf-8")
                    except UnicodeDecodeError:
                        raise self._fail(1007, "invalid utf-8")
                return msg_op, payload

    def _fail(self, code: int, reason: str) -> WsClosed:
        self.close(code, reason)
        return WsClosed(code, reason)

    # -- writing
    def send(self, op: int, payload: bytes = b"") -> None:
        n = len(payload)
        head = bytes([0x80 | op])
        if n < 126:
            head += bytes([n])
        elif n < 65536:
            head += bytes([126]) + struct.pack(">H", n)
        else:
            head += bytes([127]) + struct.pack(">Q", n)
        self.sock.sendall(head + payload)

    def send_text(self, text: str) -> None:
        self.send(1, text.encode("utf-8"))

    def send_binary(self, data: bytes) -> None:
        self.send(2, data)

    def ping(self) -> None:
        self.send(9, b"")

    def close(self, code: int = 1000, reason: str = "") -> None:
        if self.close_sent:
            return
        self.close_sent = True
        try:
            self.send(8, struct.pack(">H", code) + reason.encode("utf-8")[:120])
        except OSError:
            pass


def _unmask(data: bytes, mask: bytes) -> bytes:
    n = len(data)
    if n == 0:
        return data
    key = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")


class WsSession:
    """Returned by app.ws_admit: run(ws, sock) is called once the handshake is done and returns when the session ends."""

    def run(self, ws: WebSocket, sock) -> None:  # pragma: no cover - interface
        raise NotImplementedError


# ================================================================ server

class PhoneServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = not WIN   # on Windows SO_REUSEADDR would let another process share the port
    request_queue_size = 64

    def __init__(self, addr, app, listener: str, ctx: ssl.SSLContext | None, max_conn: int = 64) -> None:
        self.app, self.listener, self.ctx = app, listener, ctx
        self.slots = threading.BoundedSemaphore(max_conn)
        super().__init__(addr, _Handler)

    @property
    def secure(self) -> bool:
        return self.ctx is not None

    def process_request(self, request, client_address) -> None:
        if not self.slots.acquire(blocking=False):  # too many open connections: refuse rather than queue
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def finish_request(self, request, client_address) -> None:
        conn = request
        if self.ctx is not None:
            try:
                request.settimeout(10)
                conn = self.ctx.wrap_socket(request, server_side=True)
            except (ssl.SSLError, OSError):
                return
        try:
            self.RequestHandlerClass(conn, client_address, self)
        finally:
            if conn is not request:
                try:
                    conn.close()
                except OSError:
                    pass

    def handle_error(self, request, client_address) -> None:  # a bad client is not worth a traceback
        pass


SEC_HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
               "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin",
               "Permissions-Policy": "camera=(), geolocation=(), payment=(), microphone=(self)"}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = HEADER_TIMEOUT
    server_version = "Nimbus"
    sys_version = ""

    def log_message(self, *a) -> None:  # no request log: URLs, tickets and addresses stay out of files
        pass

    def log_error(self, *a) -> None:
        pass

    def version_string(self) -> str:
        return "Nimbus"

    # -- verbs
    def do_GET(self) -> None:
        self._serve("GET")

    def do_HEAD(self) -> None:
        self._serve("HEAD")

    def do_POST(self) -> None:
        self._serve("POST")

    def do_PUT(self) -> None:
        self._serve("PUT")

    def do_DELETE(self) -> None:
        self._serve("DELETE")

    def do_OPTIONS(self) -> None:  # no CORS: another origin may not talk to the gateway
        self._reply(Response.json(405, {"error": "method_not_allowed"}), close=True)

    do_PATCH = do_OPTIONS

    # -- core
    def _serve(self, method: str) -> None:
        srv: PhoneServer = self.server  # type: ignore[assignment]
        app = srv.app
        try:
            if len(self.path) > MAX_TARGET or len(self.headers) > MAX_HEADERS:
                return self._reply(Response.json(414, {"error": "too_long"}), close=True)
            headers = {k.lower(): v for k, v in self.headers.items()}
            peer = self.client_address[0]
            ip = app.client_ip(peer, headers, srv.listener)
            parts = urlsplit(self.path)
            path = parts.path or "/"
            if "\x00" in self.path or not path.startswith("/"):
                return self._reply(Response.json(400, {"error": "bad_request"}), close=True)
            route = app.route(method, path)
            if route is None:
                return self._reply(Response.json(404, {"error": "not_found"}), close=True)
            body = b""
            if "transfer-encoding" in headers:
                return self._reply(Response.json(411, {"error": "length_required"}), close=True)
            cl = headers.get("content-length")
            if cl is not None:
                if not cl.isdigit():
                    return self._reply(Response.json(400, {"error": "bad_length"}), close=True)
                n = int(cl)
                if n > route.max_body:
                    return self._reply(Response.json(413, {"error": "too_big"}), close=True)
                body = self._read_body(n)
                if body is None:
                    return
            elif method in ("POST", "PUT"):
                return self._reply(Response.json(411, {"error": "length_required"}), close=True)
            query = dict(parse_qsl(parts.query, keep_blank_values=True, max_num_fields=20))
            req = Request(method, self.path, path, query, headers, body, ip, peer, srv.listener, srv.secure)
            note = getattr(app, "note_peer", None)
            if note:
                note(req)
            if route.kind == "ws":
                return self._upgrade(app, req)
            resp = app.handle(req)
            self._reply(resp, head=(method == "HEAD"), close=bool(resp.headers.pop("_close", False)))
        except (socket.timeout, TimeoutError, ConnectionError, ssl.SSLError, OSError):
            self.close_connection = True
        except Exception:  # never leak a traceback or crash the thread
            self.close_connection = True
            try:
                self._reply(Response.json(500, {"error": "server_error"}), close=True)
            except Exception:
                pass

    def _read_body(self, n: int) -> bytes | None:
        out, left = [], n
        while left > 0:
            chunk = self.rfile.read(min(left, 65536))
            if not chunk:
                self.close_connection = True
                return None
            out.append(chunk)
            left -= len(chunk)
        return b"".join(out)

    def _reply(self, resp: Response, head: bool = False, close: bool = False) -> None:
        srv = self.server
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.ctype)
        self.send_header("Content-Length", str(len(resp.body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in SEC_HEADERS.items():
            self.send_header(k, v)
        if getattr(srv, "secure", False):
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        if resp.ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
        for k, v in resp.headers.items():
            if k != "_close":
                self.send_header(k, str(v))
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if not head:
            self.wfile.write(resp.body)

    def _upgrade(self, app, req: Request) -> None:
        got = app.ws_admit(req)
        if isinstance(got, Response):
            return self._reply(got, close=True)
        key = req.header("sec-websocket-key")
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept_key(key))
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        sock = self.connection
        sock.settimeout(HEADER_TIMEOUT)
        ws = WebSocket(sock, *getattr(got, "limits", (256 * 1024, 1024 * 1024)))
        try:
            got.run(ws, sock)
        finally:
            try:
                ws.close(1001)
            except OSError:
                pass
