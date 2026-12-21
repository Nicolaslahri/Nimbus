"""The daemon side of Nimbus Hands: a hardened websocket bridge to the browser extension. Standard library only.

nimbusd.py's `Bridge` is a thin subclass of this one (it passes its own emit and log functions).

What it enforces
- Only a browser extension on this machine may connect: exact Origin (`chrome-extension://<32 a-p chars>` or a
  moz-extension uuid, optionally pinned to a list of ids), exact Host (127.0.0.1:<port>, localhost:<port>, [::1]:<port>),
  GET /hands, Upgrade/Connection/Sec-WebSocket-Version 13/Sec-WebSocket-Key validated.
- Pairing token (protocol v2): the extension's first message is {"type":"hello","v":2,"token":...,"id":<install id>,
  "ext":<version>,"caps":[...],"min_daemon":1}. The token is checked with hmac.compare_digest. When no token is
  configured the daemon stays open to v1 extensions (no hello) so an old extension keeps working.
- Frames: client frames must be masked, reserved bits clear, control frames short and unfragmented, messages are
  reassembled from fragments (FIN/continuation) and capped at MAX_FRAME (8 MiB) before the body is read. Unmasking is one
  big-integer XOR, not a Python loop.
- Liveness: the daemon pings every PING_EVERY seconds and drops a connection that is silent for READ_TIMEOUT seconds.
- One live connection per install id: a reconnect replaces the old socket ({"type":"replaced"} to the old one).
- Pending calls on a connection that goes away fail at once with a classified BridgeError, not after their timeout.
"""
from __future__ import annotations

import base64
import errno
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import socket
import struct
import sys
import threading
import time

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
PROTO = 2                       # highest protocol version spoken
DAEMON_PROTO = 1                # what we offer to extensions with a min_daemon
MAX_FRAME = 8 * 1024 * 1024     # one message, reassembled
PING_EVERY = 20.0
READ_TIMEOUT = 45.0
HELLO_GRACE = 5.0               # an unauthenticated connection has this long to say hello
HANDSHAKE_TIMEOUT = 5.0
MAX_HEADER = 16384
MAX_CONNS = 16
PREAUTH_MAX = 64 * 1024         # before the hello is accepted, a peer may send only this much per message

_CHROME_ORIGIN = re.compile(r"^chrome-extension://([a-p]{32})$")
_MOZ_ORIGIN = re.compile(r"^moz-extension://([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")
_INSTALL_ID = re.compile(r"^[A-Za-z0-9_.-]{4,64}$")
_B64_KEY = re.compile(r"^[A-Za-z0-9+/]{22}==$")

# Ops that only read: a dropped connection or a replaced socket is retried once on the new connection.
SAFE_RETRY = frozenset({"state", "tabs", "windows", "find", "read_table", "extract_text", "element_info", "read_site",
                        "media", "pdf_text", "downloads_list", "form_describe", "wait_load", "screenshot"})

RETRYABLE = frozenset({"timeout", "frame_gone", "stale_snapshot", "stale_ref", "disconnected", "replaced",
                       "not_visible", "blocked_by_overlay"})

HINTS = {
    "not_connected": "Open the browser with the Nimbus extension enabled (chrome://extensions), then try again.",
    "disconnected": "The browser connection dropped. Chrome may have put the extension to sleep; it reconnects by itself.",
    "replaced": "The extension reconnected from another window; the request can be sent again.",
    "timeout": "The page or the browser did not answer in time. A heavy page, a dialog or a sleeping tab can cause this.",
    "restricted_page": "The browser does not let extensions read this page (chrome://, the Web Store, a PDF viewer or a "
                       "blocked site). Switch to a normal web page.",
    "no_tab": "There is no tab to act on. Open a page first.",
    "stale_ref": "The page changed since the elements were numbered. Read the page again.",
    "stale_snapshot": "The page changed since it was read. Read the page again.",
    "frame_gone": "The frame closed or navigated. Read the page again.",
    "not_visible": "The element is not visible. Scroll to it or read the page again.",
    "blocked_by_overlay": "Something covers the element (a popup or banner). Close it first.",
    "blocked_by_policy": "Nimbus is not allowed to act on this site.",
    "site_readonly": "This site is read-only for Nimbus (banking, passwords). It can read but not click or type.",
    "needs_confirm": "The user has to confirm this action in the browser.",
    "stopped": "The user pressed Stop in the browser.",
    "bad_args": "The request was malformed.",
    "unsupported": "The extension does not support this operation. Update the extension.",
    "auth": "The pairing code does not match. Copy it again from Nimbus into the extension popup.",
    "internal": "",
}

_ERR_PATTERNS = (
    (re.compile(r"cannot access|restricted|chrome://|extensions gallery|cannot be scripted|blocked by (?:the )?browser", re.I),
     "restricted_page"),
    (re.compile(r"no (?:active |such )?tab|tab (?:was )?closed", re.I), "no_tab"),
    (re.compile(r"stale|no such element|not found in map", re.I), "stale_ref"),
    (re.compile(r"time(?:d)? ?out", re.I), "timeout"),
    (re.compile(r"frame", re.I), "frame_gone"),
    (re.compile(r"not visible|hidden", re.I), "not_visible"),
)


class BridgeError(RuntimeError):
    """A bridge call that failed. `str(e)` is the plain message (older callers match on it); the rest is for retries
    and for telling the user what to do."""

    def __init__(self, message: str, code: str = "internal", hint: str = "", retryable: bool | None = None,
                 op: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint or HINTS.get(code, "")
        self.retryable = (code in RETRYABLE) if retryable is None else bool(retryable)
        self.op = op

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "hint": self.hint, "retryable": self.retryable, "op": self.op}

    def describe(self) -> str:
        return f"{self.message} ({self.hint})" if self.hint else self.message


class BridgeTimeout(BridgeError, TimeoutError):
    """The browser did not answer in time (also a TimeoutError, as the daemon has always raised)."""


class _Proto(Exception):
    """A websocket protocol violation by the peer: close with this status."""

    def __init__(self, code: int, why: str) -> None:
        super().__init__(why)
        self.code = code
        self.why = why


class _Reject(Exception):
    """An HTTP handshake the peer does not get."""

    def __init__(self, status: str, why: str) -> None:
        super().__init__(why)
        self.status = status
        self.why = why


# ------------------------------------------------------------------ helpers

def unmask(data: bytes, mask: bytes) -> bytes:
    """XOR a payload with its 4-byte mask as one big-integer operation (about 100x faster than a per-byte loop)."""
    n = len(data)
    if not n or mask == b"\0\0\0\0":
        return bytes(data)
    key = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")


def _scrub(o, depth: int = 0):
    """A JSON-safe copy: no NaN/inf, no bytes/sets/objects, no non-string keys, bounded depth."""
    if depth > 40:
        return "..."
    if o is None or isinstance(o, (bool, int, str)):
        return o
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {str(k): _scrub(v, depth + 1) for k, v in o.items()}
    if isinstance(o, (list, tuple, set, frozenset)):
        return [_scrub(v, depth + 1) for v in o]
    if isinstance(o, (bytes, bytearray)):
        return base64.b64encode(bytes(o)).decode()
    return str(o)


def safe_dumps(o) -> str:
    """json.dumps that never raises on what the daemon throws at it (and is pure ASCII, so lone surrogates are safe)."""
    try:
        return json.dumps(o, allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return json.dumps(_scrub(o))


def classify(err, op: str = "") -> BridgeError:
    """Turn whatever the extension put in "error" (a v2 object, a v1 string, nothing) into a BridgeError."""
    if isinstance(err, dict):
        msg = str(err.get("message") or err.get("error") or f"{op} failed")
        code = str(err.get("code") or "")
        if not code:
            code = _guess(msg)
        return BridgeError(msg, code, str(err.get("hint") or ""), err.get("retryable") if "retryable" in err else None, op)
    msg = str(err) if err else f"{op} failed"
    return BridgeError(msg, _guess(msg), "", None, op)


def _guess(msg: str) -> str:
    for rx, code in _ERR_PATTERNS:
        if rx.search(msg):
            return code
    return "internal"


# ------------------------------------------------------------------ pairing token

def token_path() -> str:
    p = os.environ.get("NIMBUS_BRIDGE_TOKEN_FILE")
    if p:
        return os.path.expanduser(p)
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "Nimbus", "bridge_token")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "nimbus", "bridge_token")


def normalise_token(t) -> str:
    return re.sub(r"[\s-]+", "", str(t or "")).upper()


def new_token() -> str:
    """A pairing code to paste into the extension once: 12 characters of an unambiguous alphabet, 60 bits."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    raw = "".join(secrets.choice(alphabet) for _ in range(12))
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def ensure_token(path: str | None = None, log=None) -> str | None:
    """The pairing code, made on first use. An open bridge would let ANY browser extension on this machine drive the
    user's browser, so the daemon pairs by default; NIMBUS_BRIDGE_OPEN=1 keeps the old unpaired behaviour for a v1
    extension. Returns None only in that open mode."""
    if os.environ.get("NIMBUS_BRIDGE_OPEN") == "1":
        return load_token(path)
    t = load_token(path)
    if t is None:
        t = new_token()
        try:
            where = save_token(t, path)
        except OSError as e:
            if log:
                log(f"could not save the pairing code: {e}")
            return t  # still paired for this run
        if log:
            log(f"pairing code created in {where}; run `python3 nimbus_bridge.py pair` to see it")
    return t


def load_token(path: str | None = None) -> str | None:
    """The configured pairing code: NIMBUS_BRIDGE_TOKEN, else the token file. None means "not paired": v1 extensions
    are accepted without a code."""
    env = os.environ.get("NIMBUS_BRIDGE_TOKEN")
    if env and normalise_token(env):
        return env.strip()
    try:
        with open(path or token_path(), encoding="utf-8") as f:
            t = f.read().strip()
        return t or None
    except OSError:
        return None


def save_token(token: str, path: str | None = None) -> str:
    p = path or token_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p


def session_key(token, nonce: str, install_id: str) -> bytes | None:
    """The per-connection key both sides derive from the pairing code and the welcome's nonce (HMAC-SHA256). Nothing secret
    is sent for it. It signs pay tokens (the wallet's final-pay click is only accepted with a token made under this key), so
    a token cannot be replayed on another connection and only the paired daemon can make one."""
    t = normalise_token(token)
    if not t or not nonce:
        return None
    return hmac.new(t.encode("ascii", "ignore"), f"session1|{nonce}|{install_id or ''}".encode(), hashlib.sha256).digest()


def tokens_match(given, wanted) -> bool:
    if not isinstance(given, str) or not wanted:
        return False
    return hmac.compare_digest(normalise_token(given).encode(), normalise_token(wanted).encode())


# ------------------------------------------------------------------ reading frames

class _Reader:
    """Buffered reads for one connection: one recv per burst, not one per header field."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buf = bytearray()
        self.pos = 0

    def take(self, n: int) -> bytes:
        while len(self.buf) - self.pos < n:
            chunk = self.sock.recv(max(65536, min(n, 1 << 20)))
            if not chunk:
                raise ConnectionError("peer closed")
            if self.pos > 65536 or self.pos == len(self.buf):
                del self.buf[:self.pos]
                self.pos = 0
            self.buf += chunk
        b = bytes(self.buf[self.pos:self.pos + n])
        self.pos += n
        return b


class _Pending:
    __slots__ = ("ev", "box", "client", "op")

    def __init__(self, client, op: str) -> None:
        self.ev = threading.Event()
        self.box: list = []
        self.client = client
        self.op = op

    def fail(self, code: str, message: str) -> None:
        if not self.box:
            self.box.append({"ok": False, "error": {"code": code, "message": message}, "_bridge": True})
        self.ev.set()


class PageCache:
    """The last full page state per browser connection: the extension tags a state with a key that changes when the page
    does; we send the key we hold as `since` and it answers {"unchanged": true} instead of resending the page."""

    def __init__(self) -> None:
        self._d: dict = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def since(self, conn, max_elements: int):
        with self._lock:
            e = self._d.get(conn)
        return e["key"] if e and e["max"] == max_elements else None

    def merge(self, conn, max_elements: int, page):
        if not isinstance(page, dict):
            return page
        with self._lock:
            if page.get("unchanged"):
                e = self._d.get(conn)
                if e and e["key"] == page.get("key"):
                    self.hits += 1
                    return e["page"]
                return {"_stale": True}  # the cache went away between ask and answer: ask again without `since`
            self.misses += 1
            if page.get("key") and not page.get("error"):
                self._d[conn] = {"key": page["key"], "max": max_elements, "page": page}
            else:
                self._d.pop(conn, None)
            return page

    def drop(self, conn) -> None:
        with self._lock:
            self._d.pop(conn, None)


def iid_of(info: dict):
    return info.get("id")


# ------------------------------------------------------------------ the bridge

class Bridge:
    """A websocket server on 127.0.0.1 for the browser extension. Standard library only.

    Every Chrome profile (or browser) with the extension is its own client; all stay connected and each request goes to
    the profile the user was in last (the extension reports focus and its window count)."""

    GUID = GUID

    def __init__(self, port: int, emit=None, log=None, token: str | None = None, ext_ids=None, version: str = "1",
                 host: str = "127.0.0.1", read_timeout: float = READ_TIMEOUT, ping_interval: float = PING_EVERY,
                 hello_grace: float = HELLO_GRACE, max_frame: int = MAX_FRAME, connect_grace: float = 1.5,
                 bind_retry: float = 5.0, max_conns: int = MAX_CONNS, start: bool = True) -> None:
        self.port = int(port)
        self.host = host
        self.token = token if token and normalise_token(token) else None
        self.ext_ids = frozenset(ext_ids) if ext_ids else frozenset()
        self.version = str(version)
        self.read_timeout = read_timeout
        self.ping_interval = ping_interval
        self.hello_grace = hello_grace
        self.max_frame = max_frame
        self.connect_grace = connect_grace
        self.bind_retry = bind_retry
        self.max_conns = max_conns
        self._emit_fn = emit
        self._log_fn = log
        self.clients: dict = {}  # socket -> {"focus", "windows", "id", "v", "authed", "lock", ...}
        self.lock = threading.RLock()  # guards clients
        self.send_lock = threading.Lock()  # for sockets that are not (or no longer) in clients
        self._plock = threading.Lock()  # guards waiting
        self.waiting: dict[int, _Pending] = {}
        self._rid = 0
        self.cv = threading.Condition()  # woken when a client connects, leaves, reports focus or its window count
        self.pages = PageCache()
        self.dirty = True  # something acted on the page since the last state read: let it settle before reading
        self.timings: list[tuple[str, float]] = []  # (op, round trip in ms) of the last 200 calls
        self.on_loop = None  # callback(msg) for page-loop events ("loop" in msg, no id)
        self.on_draw_event = None  # callback(msg) for {"draw_ev": "scroll"|"resize"|"layout"} pushed by the page (drawing/follow.py)
        self.on_event = None  # callback(msg, client_info) for {"type": "event"} messages
        self.on_page = None  # called with {url, title} when the active tab finishes loading (prompt auto-trigger)
        self.rejected = 0
        self.ext_sync = None  # ext_build.ExtSync: reload the extension when the folder on disk is newer than what Chrome loaded
        self._ever_up = 0.0  # when a client was last live
        self._stop = threading.Event()
        self._srv: socket.socket | None = None
        self._handshaking = 0
        self.bind_error: str | None = None
        if start:
            self.start()

    @property
    def port_error(self) -> str:
        """Why the port could not be bound (another program has it), "" when it is ours."""
        return str(self.bind_error or "")

    # ---- small plumbing

    def _emit(self, ev: str, data) -> None:
        if self._emit_fn:
            try:
                self._emit_fn(ev, _scrub(data))
            except Exception:  # noqa: BLE001
                pass

    LOG_LIMITED = ("bridge_close", "bridge_reject", "bridge_accept", "bridge_badjson", "bridge_bind")
    LOG_SUMMARY_S = 60.0

    def _log(self, ev: str, data) -> None:
        """Log a line. A reconnecting extension repeats the same close/reject line every few seconds: one line per
        state change, then one summary per minute (with a count) while the same thing keeps happening."""
        if ev in self.LOG_LIMITED and self._log_fn:
            key = str(data.get("why") or data.get("error") or "") if isinstance(data, dict) else str(data)
            now = time.time()
            st = self.__dict__.setdefault("_log_state", {})
            with self.__dict__.setdefault("_log_lock", threading.Lock()):
                cur = st.get(ev)
                if cur is not None and cur["key"] == key:
                    cur["n"] += 1
                    if now - cur["at"] < self.LOG_SUMMARY_S:
                        return
                    n, cur["n"], cur["at"] = cur["n"], 0, now
                    ev, data = ev, {"summary": f"{n} more in the last minute", "why": key}
                else:
                    st[ev] = {"key": key, "n": 0, "at": now}
        if self._log_fn:
            try:
                self._log_fn(safe_dumps({"ev": ev, "data": data}))
            except Exception:  # noqa: BLE001
                pass

    def _notify(self) -> None:
        with self.cv:
            self.cv.notify_all()

    # ---- lifecycle

    def start(self) -> None:
        """Bind now (so "port in use" is known on return) and serve in the background. If the port is taken, keep trying:
        the previous daemon is often still shutting down."""
        self._bind()
        threading.Thread(target=self._serve, daemon=True, name="bridge-accept").start()
        threading.Thread(target=self._maintain, daemon=True, name="bridge-ping").start()

    def close(self) -> None:
        self._stop.set()
        srv, self._srv = self._srv, None
        if srv:
            try:
                srv.close()
            except OSError:
                pass
        for c in list(self.clients):
            self._drop(c, "daemon closing")

    def _bind(self) -> bool:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if not sys.platform.startswith("win"):
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        else:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # never share the port with another process
        try:
            srv.bind((self.host, self.port))
            srv.listen(8)
        except OSError as e:
            srv.close()
            in_use = e.errno in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", -1), 10048, 10013)
            msg = (f"port {self.port} is already in use (is another Nimbus daemon running?): {e.strerror or e}"
                   if in_use else f"port {self.port}: {e.strerror or e}")
            if msg != self.bind_error:
                self.bind_error = msg
                self._emit("bridge", {"connected": False, "error": msg, "code": "port_in_use" if in_use else "bind"})
                self._log("bridge_bind", {"error": msg})
            return False
        srv.settimeout(1.0)
        self.port = srv.getsockname()[1]  # port 0 picks a free one
        self._srv = srv
        self.bind_error = None
        return True

    def _serve(self) -> None:
        while not self._stop.is_set():
            if self._srv is None:
                if self._stop.wait(self.bind_retry) or not self._bind():
                    continue
            try:
                c, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError as e:
                if self._stop.is_set():
                    return
                self._log("bridge_accept", {"error": str(e)})
                if e.errno in (errno.EBADF, errno.EINVAL, errno.ENOTSOCK):  # the listener is gone: bind again
                    self._srv = None
                else:
                    time.sleep(0.5)  # EMFILE and friends: do not spin
                continue
            except Exception as e:  # noqa: BLE001
                self._log("bridge_accept", {"error": repr(e)})
                time.sleep(0.2)
                continue
            try:
                threading.Thread(target=self._client, args=(c,), daemon=True, name="bridge-client").start()
            except Exception:  # noqa: BLE001
                try:
                    c.close()
                except OSError:
                    pass

    def _maintain(self) -> None:
        """Ping every client; one that cannot be written to is gone."""
        while not self._stop.wait(self.ping_interval):
            for c in list(self.clients):
                try:
                    self._send(c, b"nimbus", 9)
                except Exception:  # noqa: BLE001
                    self._drop(c, "ping failed")

    # ---- which client acts

    def _live(self) -> list:
        with self.lock:
            return [(c, i) for c, i in self.clients.items() if i.get("authed")]

    @property
    def sock(self) -> socket.socket | None:
        """The profile to act in: one with open windows, the most recently focused first."""
        best = None
        for c, i in self._live():
            key = (i.get("windows", 1) > 0, i.get("focus", 0.0))
            if best is None or key > best[0]:
                best = (key, c)
        return best[1] if best else None

    @property
    def up(self) -> bool:
        return bool(self._live())

    @property
    def has_window(self) -> bool:
        """Does the chosen profile have a window? (A new tab in a profile with none opens a whole new window.)"""
        c = self.sock
        return bool(c) and self.clients.get(c, {}).get("windows", 1) > 0

    def wait_focus(self, since: float, timeout: float = 0.3) -> bool:
        """Block until some browser reports focus (or its window count changes) after `since` (time.time()), at most
        `timeout` seconds."""
        def heard() -> bool:
            return any(i.get("focus", 0.0) > since or i.get("changed", 0.0) > since for _, i in self._live())
        with self.cv:
            return self.cv.wait_for(heard, timeout)

    # ---- handshake

    def _allowed_hosts(self) -> set[str]:
        p = self.port
        return {f"127.0.0.1:{p}", f"localhost:{p}", f"[::1]:{p}"}

    def _read_head(self, c: socket.socket) -> bytes:
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = c.recv(4096)
            if not chunk:
                raise ConnectionError("closed during handshake")
            head += chunk
            if len(head) > MAX_HEADER:
                raise _Reject("431 Request Header Fields Too Large", "header too large")
        return head

    def _handshake(self, c: socket.socket) -> tuple[bytes, dict]:
        """Validate the upgrade request. Returns (leftover bytes after the headers, info). Raises _Reject."""
        head = self._read_head(c)
        raw, _, rest = head.partition(b"\r\n\r\n")
        lines = raw.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) != 3 or parts[0] != "GET" or parts[2] != "HTTP/1.1":
            raise _Reject("400 Bad Request", "not a GET HTTP/1.1 request")
        hdr: dict[str, str] = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hdr[k.strip().lower()] = v.strip()
        if parts[1] != "/hands":
            raise _Reject("404 Not Found", "unknown path")
        host = hdr.get("host", "").lower()
        if host not in self._allowed_hosts():
            raise _Reject("403 Forbidden", f"bad Host {host!r}")  # DNS-rebinding guard
        origin = hdr.get("origin", "")
        m = _CHROME_ORIGIN.match(origin) or _MOZ_ORIGIN.match(origin)
        if not m:
            raise _Reject("403 Forbidden", f"bad Origin {origin!r}")
        if self.ext_ids and m.group(1) not in self.ext_ids:
            raise _Reject("403 Forbidden", "extension id is not pinned")
        if hdr.get("upgrade", "").lower() != "websocket" or "upgrade" not in hdr.get("connection", "").lower():
            raise _Reject("426 Upgrade Required", "not a websocket upgrade")
        if hdr.get("sec-websocket-version") != "13":
            raise _Reject("426 Upgrade Required", "websocket version 13 only")
        key = hdr.get("sec-websocket-key", "")
        if not _B64_KEY.match(key):
            raise _Reject("400 Bad Request", "bad Sec-WebSocket-Key")
        acc = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        c.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Accept: {acc}\r\n\r\n").encode())
        return rest, {"origin": origin, "ext_origin_id": m.group(1)}

    @staticmethod
    def _http_fail(c: socket.socket, status: str) -> None:
        extra = "Sec-WebSocket-Version: 13\r\n" if status.startswith("426") else ""
        try:
            c.sendall(f"HTTP/1.1 {status}\r\n{extra}Content-Length: 0\r\nConnection: close\r\n\r\n".encode())
        except OSError:
            pass

    # ---- one connection

    def _client(self, c: socket.socket) -> None:
        with self.lock:
            busy = len(self.clients) + self._handshaking >= self.max_conns
            if not busy:
                self._handshaking += 1
        if busy:
            self._http_fail(c, "503 Service Unavailable")
            c.close()
            return
        try:
            c.settimeout(HANDSHAKE_TIMEOUT)
            try:
                rest, meta = self._handshake(c)
            except _Reject as e:
                self.rejected += 1
                self._log("bridge_reject", {"why": e.why})
                self._http_fail(c, e.status)
                c.close()
                return
            except Exception:  # noqa: BLE001
                c.close()
                return
        finally:
            with self.lock:
                self._handshaking -= 1
        try:
            c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # small request/reply frames: no Nagle delay
        except OSError:
            pass
        authed = self.token is None
        c.settimeout(self.read_timeout if authed else self.hello_grace)
        info = {"focus": 0.0, "windows": 1, "id": None, "v": 1, "authed": authed, "lock": threading.Lock(),
                "origin": meta["origin"], "since": time.time(), "last_rx": time.time(), "ext": ""}
        rd = _Reader(c)
        if rest:
            rd.buf += rest
        with self.lock:
            self.clients[c] = info
        if authed:
            self._became_live(c)
        reason = "closed"
        try:
            while True:
                kind, payload = self._read_message(c, rd, info)
                if kind == "close":
                    reason = "peer closed"
                    break
                if kind != 1:  # binary messages are not part of the protocol
                    continue
                try:
                    msg = json.loads(payload.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    if not info.get("authed"):
                        raise _Proto(1008, "expected hello") from None
                    self._log("bridge_badjson", {"bytes": len(payload)})
                    continue
                if isinstance(msg, dict):
                    self._on_message(c, info, msg)
        except _Proto as e:
            reason = f"protocol: {e.why}"
            try:
                self._send(c, struct.pack(">H", e.code) + e.why.encode()[:100], 8)
            except Exception:  # noqa: BLE001
                pass
        except socket.timeout:
            reason = "read timeout" if info.get("authed") else "no hello"
        except Exception as e:  # noqa: BLE001
            reason = str(e) or type(e).__name__
        self._drop(c, reason)

    def _read_message(self, c: socket.socket, rd: _Reader, info: dict) -> tuple:
        """The next complete message: (opcode 1|2, payload) or ("close", payload). Handles control frames in place and
        reassembles fragmented messages (FIN/continuation)."""
        parts: list[bytes] = []
        total = 0
        kind = None
        while True:
            cap = self.max_frame if info.get("authed") else min(self.max_frame, PREAUTH_MAX)
            b0, b1 = rd.take(2)
            info["last_rx"] = time.time()
            fin = b0 & 0x80
            if b0 & 0x70:
                raise _Proto(1002, "reserved bits set")
            opc = b0 & 0x0F
            if not b1 & 0x80:
                raise _Proto(1002, "client frame not masked")
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", rd.take(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", rd.take(8))[0]
            if opc >= 8:
                if not fin or n > 125 or opc > 10:
                    raise _Proto(1002, "bad control frame")
            elif n > cap or total + n > cap:
                raise _Proto(1009, "message too big")
            mask = rd.take(4)
            data = unmask(rd.take(n), mask) if n else b""
            if opc == 8:
                if len(data) == 1:
                    raise _Proto(1002, "bad close payload")
                try:
                    self._send(c, data[:2], 8)  # echo the status
                except Exception:  # noqa: BLE001
                    pass
                return "close", data
            if opc == 9:
                self._send(c, data, 10)
                continue
            if opc == 10:
                continue
            if opc in (1, 2):
                if kind is not None:
                    raise _Proto(1002, "new message inside a fragmented one")
                kind = opc
            elif opc == 0:
                if kind is None:
                    raise _Proto(1002, "continuation without a message")
            else:
                raise _Proto(1002, "reserved opcode")
            parts.append(data)
            total += n
            if fin:
                return kind, b"".join(parts)

    def _became_live(self, c: socket.socket) -> None:
        with self.lock:
            first = len(self._live()) == 1
            self._ever_up = time.time()
        self.__dict__.setdefault("_log_state", {}).clear()  # up again: the next drop is a new state change, logged
        if first:
            self._emit("bridge", {"connected": True})
        self._notify()

    def _on_message(self, c: socket.socket, info: dict, msg: dict) -> None:
        typ = msg.get("type")
        if typ == "hello":
            if not info.get("hello_done"):
                self._hello(c, info, msg)
            return
        if not info.get("authed"):
            return  # nothing counts before the pairing code has been checked
        if typ == "ping":
            self._send(c, b'{"type":"pong"}')
            return
        if typ == "event":
            if msg.get("name") == "status" and isinstance(msg.get("data"), dict):
                self._status(info, msg["data"])
            cb = self.on_event
            if cb:
                try:
                    cb(msg, info)
                except Exception:  # noqa: BLE001
                    pass
            return
        if "loop" in msg and "id" not in msg:  # a page loop's event (ended, takeover, tick...)
            cb = self.on_loop
            if cb:
                try:
                    cb(msg)
                except Exception:  # noqa: BLE001
                    pass
            return
        if "draw_ev" in msg and "id" not in msg:  # the page scrolled / resized: drawings follow
            cb = self.on_draw_event
            if cb:
                try:
                    cb(msg)
                except Exception:  # noqa: BLE001
                    pass
            return
        if "id" not in msg and isinstance(msg.get("page"), dict) and self.on_page:   # the active tab finished loading
            threading.Thread(target=self.on_page, args=(msg["page"],), daemon=True).start()
            return
        if "id" not in msg and ("focus" in msg or "windows" in msg):
            self._status(info, msg)
            return
        with self._plock:
            p = self.waiting.get(msg.get("id"))
        if p is not None and p.client is c and not p.box:  # a reply for a request this very client was given
            p.box.append(msg)
            p.ev.set()

    def _status(self, info: dict, d: dict) -> None:
        if d.get("focus"):
            info["focus"] = time.time()
        if "windows" in d:
            try:
                info["windows"] = int(d["windows"] or 0)
            except (TypeError, ValueError):
                info["windows"] = 0
            info["changed"] = time.time()
        self._notify()

    def _hello(self, c: socket.socket, info: dict, msg: dict) -> None:
        info["hello_done"] = True
        if self.token is not None and not tokens_match(msg.get("token"), self.token):
            self.rejected += 1
            time.sleep(0.25)  # makes guessing the code slow
            self._log("bridge_reject", {"why": "bad token"})
            try:
                self._send(c, b'{"type":"reject","code":"auth"}')
                self._send(c, struct.pack(">H", 1008) + b"auth", 8)
            except Exception:  # noqa: BLE001
                pass
            raise _Proto(1008, "auth")
        try:
            need = int(msg.get("min_daemon") or 1)
        except (TypeError, ValueError):
            need = 1
        if need > DAEMON_PROTO:
            try:
                self._send(c, b'{"type":"reject","code":"daemon_too_old"}')
            except Exception:  # noqa: BLE001
                pass
            raise _Proto(1008, "daemon too old")
        iid = msg.get("id")
        info["id"] = iid if isinstance(iid, str) and _INSTALL_ID.match(iid) else None
        info["v"] = 2 if msg.get("v") in (2, "2") or (isinstance(msg.get("v"), int) and msg["v"] >= 2) else 1
        info["ext"] = str(msg.get("ext") or "")[:40]
        info["build"] = str(msg.get("build") or "")[:80]  # the extension build baked into the code Chrome loaded
        caps = msg.get("caps")
        info["caps"] = [str(x)[:40] for x in caps[:200]] if isinstance(caps, list) else []
        was_authed = info["authed"]
        with self.lock:
            old = [o for o, i in self.clients.items() if o is not c and iid_of(i) and iid_of(i) == info["id"]]
        nonce = secrets.token_hex(16)
        info["key"] = session_key(self.token, nonce, info["id"] or "")
        self._send(c, safe_dumps({"type": "welcome", "v": min(PROTO, max(info["v"], 1)), "daemon": self.version,
                                  "server_nonce": secrets.token_hex(8), "session_nonce": nonce, "replaced": bool(old)}).encode())
        info["authed"] = True  # live only after the welcome, so no request can overtake it
        c.settimeout(self.read_timeout)
        if not was_authed:
            self._became_live(c)
        self._sync_extension(c, info)  # also with no pairing code: such a client is authed from the first byte
        for o in old:  # one live socket per install: the reconnect wins
            try:
                self._send(o, b'{"type":"replaced"}')
            except Exception:  # noqa: BLE001
                pass
            self._drop(o, "replaced", code="replaced")

    def _sync_extension(self, c: socket.socket, info: dict) -> None:
        """The extension on disk changed since Chrome loaded it: have it reload itself (ext_build decides; at most once per
        build per 10 min). Off the read thread because hashing the folder reads every file."""
        sync = getattr(self, "ext_sync", None)
        if sync is None:
            return
        reported, iid = info.get("build", ""), info.get("id")

        def run() -> None:
            try:
                go, why = sync.decide(reported, iid)
                if go:
                    self._log("bridge_ext_reload", {"why": why, "id": iid})
                    self.send_obj(c, {"id": 0, "op": "reload"})
                elif why in ("rate limited", "still stale after reloads"):
                    self._log("bridge_ext_stale", {"why": why, "id": iid})
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=run, daemon=True).start()

    def _drop(self, c: socket.socket, why: str = "", code: str = "disconnected") -> None:
        with self.lock:
            info = self.clients.pop(c, None)
            left = len(self._live())
        with self._plock:
            mine = [p for p in self.waiting.values() if p.client is c]
        for p in mine:  # nobody waits out a timeout for a browser that is gone
            p.fail(code, f"the browser connection closed during {p.op} ({why})" if why else "the browser connection closed")
        self.pages.drop(c)
        try:
            c.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            c.close()
        except OSError:
            pass
        if info is not None:
            self._log("bridge_close", {"why": why, "id": info.get("id")})
            if info.get("authed") and left == 0:
                self._emit("bridge", {"connected": False})
            self._notify()

    # ---- sending

    def _send(self, c: socket.socket, data: bytes, op: int = 1) -> None:
        n = len(data)
        head = bytes([0x80 | op]) + (bytes([n]) if n < 126 else
                                     bytes([126]) + struct.pack(">H", n) if n < 65536 else
                                     bytes([127]) + struct.pack(">Q", n))
        info = self.clients.get(c)
        lock = info["lock"] if info else self.send_lock
        with lock:
            c.sendall(head + data)

    # ---- calling the extension

    def _next_id(self) -> int:
        with self._plock:
            self._rid += 1
            return self._rid

    def _pick(self, op: str) -> socket.socket:
        c = self.sock
        if c is None and self.connect_grace and time.time() - self._ever_up < 60 and self._ever_up:
            # It was here a moment ago: a sleeping service worker reconnects within a second or two.
            with self.cv:
                self.cv.wait_for(lambda: self.sock is not None, self.connect_grace)
            c = self.sock
        if c is None:
            raise BridgeError("the browser extension is not connected", "not_connected", op=op)
        return c

    def call(self, op: str, timeout: float = 12, client=None, **kw):
        """Send one op to the extension and return its result. Raises BridgeError (a RuntimeError) with .code/.hint/
        .retryable; BridgeTimeout (also a TimeoutError) when it does not answer. Ops that only read are retried once when the
        connection drops mid-call."""
        tries = 2 if op in SAFE_RETRY else 1
        for i in range(tries):
            try:
                return self._call_once(op, timeout, kw, client)
            except BridgeError as e:
                if i + 1 < tries and e.code in ("disconnected", "replaced"):
                    continue
                raise

    def _call_once(self, op: str, timeout: float, kw: dict, client=None):
        c = client if client is not None and client in self.clients else self._pick(op)
        rid = self._next_id()
        p = _Pending(c, op)
        with self._plock:
            self.waiting[rid] = p
        if op != "state":
            self.dirty = True
        t0 = time.perf_counter()
        code = "ok"
        try:
            try:
                self._send(c, safe_dumps({"id": rid, "op": op, **kw}).encode())
            except OSError as e:
                self._drop(c, f"send failed: {e}")
                raise BridgeError(f"the browser connection closed during {op}", "disconnected", op=op) from e
            if not p.ev.wait(timeout):
                raise BridgeTimeout(f"the browser did not answer {op}", "timeout", op=op)
            msg = p.box[0]
            if not msg.get("ok"):
                err = classify(msg.get("error"), op)
                code = err.code
                raise err
            return msg["result"] if "result" in msg else msg.get("data")
        except BridgeError as e:
            code = e.code
            raise
        finally:
            with self._plock:
                self.waiting.pop(rid, None)
            ms = (time.perf_counter() - t0) * 1000
            self.timings.append((op, ms))
            del self.timings[:-200]
            self._log("bridge_op", {"op": op, "ms": round(ms, 1), "code": code})
            if code == "ok" and op not in ("state", "tabs", "ping", "hello", "page_context", "loop_list", "media_state"):
                self.last_page_op = time.time()   # Nimbus just acted in the browser (scroll_target uses it)

    # ---- what the wallet and the shop flow need from the bridge

    def send_obj(self, c: socket.socket, obj: dict) -> None:
        """One message to one client, outside the request/reply bookkeeping (for example {"op": "reload"})."""
        self._send(c, safe_dumps(obj).encode())

    def poke_reload(self) -> int:
        """Ask every live extension to reload itself (it reconnects as it starts). Returns how many were asked: 0 means no
        extension is connected, so nothing can be poked from here (there is no native messaging host to reach a worker that
        is gone; the extension reconnects by itself every 10 s at most and also on any tab, window or toolbar click)."""
        n = 0
        for c, info in self._live():
            sync = getattr(self, "ext_sync", None)
            if sync is not None:
                try:
                    sync.prepare_manual(info.get("id"))  # the reload must load the files as they are now
                except Exception:  # noqa: BLE001
                    pass
            try:
                self.send_obj(c, {"id": 0, "op": "reload"})
                n += 1
            except Exception:  # noqa: BLE001
                pass
        return n

    def pay_token(self, client, **payload) -> str:
        """A signed pay token for `client` (the connection the pay click will go to), or ''. The extension's wallet checks it
        under the same per-connection key before it presses a pay control (bridge_auth.mint_pay_token / NimbusWallet.pair)."""
        import bridge_auth
        info = self.clients.get(client) or {}
        key = info.get("key")
        return bridge_auth.mint_pay_token(key, **payload) if key else ""

    def start_pairing(self) -> str:
        """The pairing code for the bar to show; the user types it into the extension once. It is the stored code (made if none)."""
        t = self.token or load_token()
        if not t:
            t = new_token()
            save_token(t)
            self.token = t
        return t

    def forget_pairing(self) -> None:
        """Make a new pairing code and drop every live connection: each extension has to pair again."""
        t = new_token()
        try:
            save_token(t)
        except OSError:
            pass
        self.token = t
        for c in list(self.clients):
            self._drop(c, "pairing forgotten", code="disconnected")

    def state(self, max: int = 150, timeout: float = 4) -> dict:
        """The active tab's page state. Cheap when nothing changed: the extension is told which snapshot we hold and
        answers "unchanged", and the cached page is reused. After an action it first waits for the page to go quiet."""
        for _ in range(2):
            c = self.sock
            since = self.pages.since(c, max)
            settle = 40 if self.dirty else 0
            self.dirty = False
            st = self.call("state", timeout=timeout, max=max, since=since, settle=settle)
            page = self.pages.merge(c, max, (st or {}).get("page"))
            if not (isinstance(page, dict) and page.get("_stale")):
                if isinstance(st, dict):
                    st["page"] = page
                return st
        raise BridgeError("the page state kept changing", "stale_snapshot", op="state")

    def batch(self, ops: list[dict], timeout: float = 12) -> list[dict]:
        """Several ops in ONE round trip, run in order, stopping at the first failure."""
        self.dirty = True
        return self.call("batch", timeout=timeout, ops=ops) or []

    def stats(self) -> dict:
        """Per-op latency of the recent calls: {op: {"n", "avg_ms", "max_ms"}}."""
        out: dict[str, dict] = {}
        for op, ms in list(self.timings):
            s = out.setdefault(op, {"n": 0, "sum": 0.0, "max_ms": 0.0})
            s["n"] += 1
            s["sum"] += ms
            s["max_ms"] = max(s["max_ms"], ms)
        return {op: {"n": s["n"], "avg_ms": round(s["sum"] / s["n"], 1), "max_ms": round(s["max_ms"], 1)}
                for op, s in out.items()}

    def info(self) -> dict:
        """What is connected, for status screens and the pairing UI."""
        return {"port": self.port, "paired": self.token is not None, "bind_error": self.bind_error,
                "clients": [{"id": i.get("id"), "v": i.get("v"), "ext": i.get("ext"), "windows": i.get("windows"),
                             "authed": i.get("authed"), "since": i.get("since")} for _, i in list(self.clients.items())]}


def _main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "pair"
    if cmd == "pair":
        t = load_token()
        if t is None or "--new" in argv:
            t = new_token()
            print("pairing code saved to", save_token(t))
        print(t)
        return 0
    print("usage: python3 nimbus_bridge.py pair [--new]")
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
