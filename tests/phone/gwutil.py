"""Test helpers: a fake auth and daemon, an HTTP helper and a tiny WebSocket client. Everything binds 127.x on random ports."""
import base64
import http.client as httpc
import json
import os
import socket
import ssl
import struct
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from phone import gateway  # noqa: E402


class FakeAuth:
    """Accepts requests carrying `x-key: <device key>`; tickets are single use; challenge signature is "sig:"+nonce."""

    def __init__(self):
        self.keys = {"k1": "dev1", "k2": "dev2"}
        self.tickets = {}
        self.revoked = set()
        self.pair_calls = []
        self.verify_calls = []

    def verify_request(self, method, target, headers, body, ip):
        self.verify_calls.append((method, target, ip))
        d = self.keys.get(headers.get("x-key", ""))
        return d if d and d not in self.revoked else None

    def handle_pair(self, method, path, body, ip):
        self.pair_calls.append((method, path, body, ip))
        return (200, {"ok": True}) if body.get("secret") == "good" else (403, {"error": "bad_secret"})

    def issue_ticket(self, device_id):
        t = "t-" + os.urandom(6).hex()
        self.tickets[t] = device_id
        return t

    def redeem_ticket(self, ticket, ip):
        return self.tickets.pop(ticket, None)

    def verify_challenge(self, device_id, nonce, sig):
        return sig == "sig:" + nonce and device_id not in self.revoked

    def is_active(self, device_id):
        return device_id not in self.revoked

    def devices(self):
        return [{"id": "dev1", "name": "Pixel", "pub": "SECRET"}, {"id": "dev2", "name": "iPhone"}]


class FakeDaemon:
    def __init__(self):
        self.config = {"phone": {"enabled": True, "port": 0}}
        self.frames = []
        self.connects = []
        self.ring = []          # frames with seq for replay
        self.api_calls = []
        self.fail_frames = False

    def on_frame(self, device_id, frame, reply):
        if self.fail_frames:
            raise RuntimeError("boom")
        self.frames.append((device_id, frame))
        reply({"t": "echo", "got": frame.get("t")})

    def handle_api(self, device_id, req):
        self.api_calls.append((device_id, req.method, req.path, len(req.body)))
        return 200, {"echo": req.path}

    def replay(self, last_seq):
        if last_seq < 1:
            return None
        if last_seq < self.ring[0]["seq"] - 1 if self.ring else False:
            return None
        return [f for f in self.ring if f["seq"] > last_seq]

    snap = None

    def snapshot(self):
        return self.snap or []

    def on_connect(self, d):
        self.connects.append(("c", d))

    def on_disconnect(self, d):
        self.connects.append(("d", d))


def make_web():
    d = tempfile.mkdtemp(prefix="nimbus-phone-web-")
    for name, text in (("index.html", "<!doctype html><title>Nimbus</title><script src=/app.js></script>"),
                       ("app.js", "console.log(1)"), ("sw.js", "self.x=1"), (".secret.js", "nope"), ("notes.py", "nope")):
        with open(os.path.join(d, name), "w") as f:
            f.write(text)
    return d


def make_gateway(auth=None, daemon=None, cfg=None, **kw):
    auth, daemon = auth or FakeAuth(), daemon or FakeDaemon()
    c = {"enabled": True, "port": 0, "tls": "off"}
    c.update(cfg or {})
    kw.setdefault("state_dir", tempfile.mkdtemp(prefix="nimbus-phone-state-"))
    kw.setdefault("web_dir", make_web())
    kw.setdefault("binds", [("127.0.0.1", "local")])
    gw = gateway.Gateway(daemon, auth, c, **kw).start()
    return gw, auth, daemon


def http(gw, method, path, body=None, headers=None, host=None, ip="127.0.0.1", ssl_ctx=None, port=None, raw=False):
    port = port or gw.listeners[0]["port"]
    h = {"Host": host or f"127.0.0.1:{port}"}
    h.update(headers or {})
    if ssl_ctx:
        c = httpc.HTTPSConnection(ip, port, timeout=10, context=ssl_ctx)
    else:
        c = httpc.HTTPConnection(ip, port, timeout=10)
    try:
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            c.putheader(k, v)
        if body is not None:
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            c.putheader("Content-Length", str(len(body)))
        c.endheaders(body)
        r = c.getresponse()
        data = r.read()
        if raw:
            return r.status, dict(r.getheaders()), data
        try:
            return r.status, json.loads(data) if data[:1] in (b"{", b"[") else data.decode("utf-8", "replace"), dict(r.getheaders())
        except ValueError:
            return r.status, data.decode("utf-8", "replace"), dict(r.getheaders())
    finally:
        c.close()


def api(gw, method, path, key="k1", body=None, **kw):
    h = {"x-key": key}
    h.update(kw.pop("headers", {}))
    return http(gw, method, path, body, h, **kw)


class WsClient:
    def __init__(self, gw, ticket, host=None, origin=None, ip="127.0.0.1", port=None, ssl_ctx=None, timeout=5):
        port = port or gw.listeners[0]["port"]
        s = socket.create_connection((ip, port), timeout=timeout)
        if ssl_ctx:
            s = ssl_ctx.wrap_socket(s, server_hostname=ip)
        self.sock = s
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET /ws?ticket={ticket} HTTP/1.1\r\nHost: {host or f'127.0.0.1:{port}'}\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n")
        if origin:
            req += f"Origin: {origin}\r\n"
        s.sendall((req + "\r\n").encode())
        self.buf = b""
        head = b""
        while b"\r\n\r\n" not in head:
            c = s.recv(1)
            if not c:
                break
            head += c
        self.status = int(head.split(b" ", 2)[1]) if head else 0
        self.head = head

    def _read(self, n):
        while len(self.buf) < n:
            c = self.sock.recv(65536)
            if not c:
                raise EOFError
            self.buf += c
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv_frame(self):
        b1, b2 = self._read(2)
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._read(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._read(8))[0]
        return b1 & 0x0F, self._read(n)

    def recv(self):
        """Next JSON frame (skips pings); ('close', code) for a close frame."""
        while True:
            op, data = self.recv_frame()
            if op == 1:
                return json.loads(data)
            if op == 8:
                return {"t": "__close__", "code": struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 1005}
            if op == 9:
                self.send_raw(10, data)

    def send_raw(self, op, payload=b"", fin=True, mask=True):
        n = len(payload)
        head = bytes([(0x80 if fin else 0) | op])
        m = 0x80 if mask else 0
        if n < 126:
            head += bytes([m | n])
        elif n < 65536:
            head += bytes([m | 126]) + struct.pack(">H", n)
        else:
            head += bytes([m | 127]) + struct.pack(">Q", n)
        if mask:
            k = os.urandom(4)
            payload = bytes(b ^ k[i % 4] for i, b in enumerate(payload))
            head += k
        self.sock.sendall(head + payload)

    def send(self, obj):
        self.send_raw(1, json.dumps(obj).encode())

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def open_ws(gw, auth, key="k1", daemon_last_seq=0, **kw):
    """Full handshake: signed ticket, upgrade, challenge answer. Returns (client, first frames until hello)."""
    ticket = http(gw, "POST", "/api/ws-ticket", b"", {"x-key": key}, **{k: v for k, v in kw.items() if k in ("host", "ssl_ctx", "port", "ip")})[1]["ticket"]
    ws = WsClient(gw, ticket, **kw)
    if ws.status != 101:
        return ws, []
    ch = ws.recv()
    ws.send({"t": "auth", "sig": "sig:" + ch["nonce"], "last_seq": daemon_last_seq})
    got = []
    while True:
        f = ws.recv()
        got.append(f)
        if f["t"] in ("hello", "__close__"):
            return ws, got


def wait_for(fn, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.02)
    return fn()
