"""Persistent HTTP connections for the OpenAI-compatible model backends.

urllib opens a fresh TCP (and TLS) connection for every request. For a local llama.cpp server that is a few ms, but
for a remote API it is 100-300 ms of handshakes on every turn of a task, and the same again for each intent check.
This keeps idle connections per (scheme, host, port) in a small pool and reuses them (HTTP/1.1 keep-alive).

    with apihttp.post("http://127.0.0.1:8080/v1/chat/completions", body, headers, read_timeout=40) as r:
        for raw in r:            # raw bytes lines, same as urllib's response
            ...

Errors are raised as HttpError (an OSError with .code), like urllib.error.HTTPError, so callers keep their handling.
When a proxy is configured in the environment the request goes through urllib instead (http.client has no proxy).
"""
from __future__ import annotations

import http.client
import ipaddress
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

IDLE_MAX = 30.0      # drop pooled connections idle longer than this (servers close theirs after ~5-60 s)
POOL_PER_HOST = 4

_pool: dict[tuple, list] = {}
_lock = threading.Lock()
_warming: dict[tuple, threading.Event] = {}


class HttpError(OSError):
    """An HTTP status >= 400. .code is the status, .body the first part of the answer."""

    def __init__(self, code: int, reason: str = "", body: str = "") -> None:
        super().__init__(f"HTTP Error {code}: {reason}" + (f": {body[:200]}" if body else ""))
        self.code, self.reason, self.body = code, reason, body


def is_local(host: str) -> bool:
    """Loopback, private-network or .local/.home hosts: a model server of the user's own, not a cloud API."""
    host = (host or "").strip("[]").lower()
    if host in ("localhost", "") or host.endswith((".local", ".home", ".lan", ".localhost")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def _key(scheme: str, host: str, port: int) -> tuple:
    return (scheme, host, port)


def _proxied(url: str) -> bool:
    p = urllib.parse.urlsplit(url)
    try:
        return bool(urllib.request.getproxies().get(p.scheme)) and not urllib.request.proxy_bypass(p.hostname or "")
    except Exception:  # noqa: BLE001
        return False


def _connect(scheme: str, host: str, port: int, connect_timeout: float) -> http.client.HTTPConnection:
    cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    c = cls(host, port, timeout=connect_timeout)
    c.connect()
    try:
        c.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        c.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass
    return c


def _take(key: tuple):
    now = time.time()
    with _lock:
        lst = _pool.get(key, [])
        while lst:
            c, t = lst.pop()
            if now - t < IDLE_MAX:
                return c
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
    return None


def _give(key: tuple, c) -> None:
    with _lock:
        lst = _pool.setdefault(key, [])
        if len(lst) >= POOL_PER_HOST:
            old, _t = lst.pop(0)
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
        lst.append((c, time.time()))


def close_all() -> None:
    with _lock:
        conns = [c for lst in _pool.values() for c, _t in lst]
        _pool.clear()
    for c in conns:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass


def pooled(url: str | None = None) -> int:
    """How many idle connections are held (for tests and diagnostics)."""
    with _lock:
        return sum(len(v) for k, v in _pool.items() if url is None or k[2] == urllib.parse.urlsplit(url).port)


def default_timeouts(url: str, read: float) -> tuple[float, float]:
    """(connect, stall) timeouts. Connecting to a machine on the LAN either works in a moment or never will, so
    fail fast and let the user see the error; a cloud API gets a little longer. The stall timeout is how long the
    stream may go silent once the answer has started: model servers send tokens continuously, so a long gap means
    stuck, while the wait before the FIRST byte (prompt processing) keeps the full `read` allowance."""
    host = urllib.parse.urlsplit(url).hostname or ""
    return (4.0 if is_local(host) else 10.0), min(read, 25.0)


class Response:
    """The open answer. Iterating yields byte lines. Leaving the block returns the connection to the pool if the
    answer was read to its end, otherwise closes it (a half-read stream cannot be reused)."""

    def __init__(self, conn, resp, key, stall: float) -> None:
        self.conn, self.resp, self.key, self.stall = conn, resp, key, stall
        self.status = resp.status
        self._first = True

    def __iter__(self):
        return self

    def __next__(self) -> bytes:
        line = self.resp.readline()
        if self._first:
            self._first = False
            try:
                self.conn.sock.settimeout(self.stall)
            except (AttributeError, OSError):
                pass
        if not line:
            raise StopIteration
        return line

    def read(self) -> bytes:
        data = self.resp.read()
        return data

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        reuse = False
        try:
            if not exc[0] and not self.resp.will_close and not self.resp.isclosed():
                # The caller stopped at "data: [DONE]": the closing chunk is normally already on its way.
                self.conn.sock.settimeout(0.5)
                self.resp.read()
            reuse = bool(not exc[0] and self.resp.isclosed() and not self.resp.will_close)
        except Exception:  # noqa: BLE001
            reuse = False
        if reuse:
            _give(self.key, self.conn)
        else:
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001
                pass


class _UrllibResponse:
    """The same interface over a urllib response, for the proxy path."""

    def __init__(self, r) -> None:
        self.r, self.status = r, getattr(r, "status", 200)

    def __iter__(self):
        return iter(self.r)

    def read(self) -> bytes:
        return self.r.read()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.r.close()


def post(url: str, body: bytes, headers: dict | None = None, read_timeout: float = 40.0,
         connect_timeout: float | None = None, stall_timeout: float | None = None):
    """POST `body` to `url` and return the open response (use it in a with block).

    read_timeout: how long to wait for the server to start answering (prompt processing can be slow).
    connect_timeout / stall_timeout default from default_timeouts()."""
    headers = {"Content-Type": "application/json", **(headers or {})}
    if _proxied(url):
        req = urllib.request.Request(url, data=body, headers=headers)
        try:
            return _UrllibResponse(urllib.request.urlopen(req, timeout=read_timeout))
        except urllib.error.HTTPError as e:
            raise HttpError(e.code, str(e.reason), _body_text(e)) from None
    p = urllib.parse.urlsplit(url)
    scheme = p.scheme or "http"
    host = p.hostname or ""
    port = p.port or (443 if scheme == "https" else 80)
    path = (p.path or "/") + (("?" + p.query) if p.query else "")
    ct, stall = default_timeouts(url, read_timeout)
    ct = connect_timeout if connect_timeout is not None else ct
    stall = stall_timeout if stall_timeout is not None else stall
    key = _key(scheme, host, port)
    hdrs = {"Host": p.netloc.split("@")[-1], "Content-Length": str(len(body)), "Accept-Encoding": "identity", **headers}
    warm = _warming.get(key)
    if warm is not None:
        warm.wait(ct)       # a prewarm is mid-handshake: join it instead of opening a second connection
    for attempt in (0, 1):
        conn = _take(key) if attempt == 0 else None
        reused = conn is not None
        try:
            if conn is None:
                conn = _connect(scheme, host, port, ct)
            conn.sock.settimeout(read_timeout)
            conn.putrequest("POST", path, skip_host=True, skip_accept_encoding=True)
            for k, v in hdrs.items():
                conn.putheader(k, v)
            conn.endheaders(body)
            resp = conn.getresponse()
        except (http.client.RemoteDisconnected, http.client.BadStatusLine, BrokenPipeError, ConnectionResetError,
                ConnectionAbortedError) as e:
            _close(conn)
            if reused:      # a stale pooled connection the server had already closed: retry on a fresh one
                continue
            raise OSError(f"connection lost: {e}") from None
        except OSError as e:
            _close(conn)
            if reused and not isinstance(e, socket.timeout):
                continue    # the pooled socket was dead (closed under us): once more on a fresh connection
            raise
        if resp.status >= 400:
            try:
                text = resp.read(2000).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                text = ""
            _close(conn)
            raise HttpError(resp.status, resp.reason or "", text)
        return Response(conn, resp, key, stall)
    raise OSError("connection lost")


def prewarm(url: str) -> None:
    """Open (and pool) a connection to the server in the background, so the first request of a task skips the
    TCP/TLS handshake. Silent on failure: the real request reports errors."""
    if _proxied(url):
        return

    def go() -> None:
        try:
            p = urllib.parse.urlsplit(url)
            scheme = p.scheme or "http"
            port = p.port or (443 if scheme == "https" else 80)
            key = _key(scheme, p.hostname or "", port)
            if pooled_key(key) or key in _warming:
                return
            ev = _warming[key] = threading.Event()
            try:
                _give(key, _connect(scheme, p.hostname or "", port, default_timeouts(url, 10)[0]))
            finally:
                _warming.pop(key, None)
                ev.set()
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=go, daemon=True, name="apihttp-prewarm").start()


def pooled_key(key: tuple) -> int:
    with _lock:
        return len(_pool.get(key, []))


def _close(c) -> None:
    try:
        if c is not None:
            c.close()
    except Exception:  # noqa: BLE001
        pass


def _body_text(e) -> str:
    try:
        return e.read(2000).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""
