"""A fake browser extension: connects to Bridge over a real websocket and answers like extension/background.js does
(state with since/settle/unchanged, click, type, scroll, batch, navigate), with a model of the page and optional
simulated latencies. Used by the bridge tests and by bench_bridge.py."""
import base64
import json
import os
import socket
import struct
import threading
import time

from bridge_fast import unmask


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class FakePage:
    def __init__(self, n_elements=120):
        self.gen = 0
        self.doc = "doc1"
        self.scroll = 0
        self.href = "https://example.com/"
        self.n = n_elements

    def key(self, mx):
        return f"{self.doc}.{self.gen}|0,{self.scroll}|1280x800|{self.href}|{mx}"

    def elements(self, mx):
        return [{"n": i + 1, "role": "link", "name": f"Item {i + 1} of the page",
                 "box": [10, 20 * i, 300, 18]} for i in range(min(mx, self.n))]


class FakePeer:
    def __init__(self, port, ipc_ms=0.0, scan_ms=0.0, n_elements=120, focus_on_connect=False, token="TEST-TOKEN"):
        self.port = port
        self.token = token
        self.ipc_ms, self.scan_ms = ipc_ms, scan_ms  # simulated extension-side costs
        self.page = FakePage(n_elements)
        self.requests = []  # every request the bridge sent us
        self.scans = 0  # full page scans done
        self.sock = None
        self.stop = False
        self.fail_ops = set()
        self.legacy = False  # act like the old extension: no `since`, always a full scan
        self.connected = threading.Event()

    # ---- websocket client side (masked frames out, plain frames in)
    def connect(self, timeout=3.0):
        end = time.time() + timeout
        while True:
            try:
                s = socket.create_connection(("127.0.0.1", self.port), timeout=1)
                break
            except OSError:
                if time.time() > end:
                    raise
                time.sleep(0.02)
        s.settimeout(None)
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET /hands HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Origin: chrome-extension://{'a' * 32}\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += s.recv(4096)
        assert head.startswith(b"HTTP/1.1 101"), head
        self.sock = s
        # the bridge wants a hello with the pairing token first, and answers with a welcome
        self.send({"type": "hello", "v": 2, "token": self.token, "ext": "1.0", "id": "fake-install", "caps": ["state"]})
        op, payload = self._read()
        assert json.loads(payload).get("type") == "welcome", payload
        self.connected.set()
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def send(self, obj):
        data = json.dumps(obj).encode()
        n = len(data)
        mask = os.urandom(4)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n)
                                if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n))
        self.sock.sendall(head + mask + unmask(data, mask))

    def _exact(self, n):
        b = b""
        while len(b) < n:
            c = self.sock.recv(n - len(b))
            if not c:
                raise ConnectionError
            b += c
        return b

    def _read(self):
        b0, b1 = self._exact(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._exact(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._exact(8))[0]
        return b0 & 0x0F, self._exact(n)

    def _loop(self):
        try:
            while not self.stop:
                op, payload = self._read()
                if op == 8:
                    break
                if op != 1:
                    continue
                req = json.loads(payload)
                self.requests.append(req)
                try:
                    self.send({"id": req["id"], "ok": True, "data": self.handle(req)})
                except Exception as e:  # noqa: BLE001
                    self.send({"id": req["id"], "ok": False, "error": str(e)})
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        self.stop = True
        try:
            self.sock.close()
        except OSError:
            pass

    # ---- what the extension does
    def sleep(self, ms):
        if ms:
            time.sleep(ms / 1000)

    def handle(self, req):
        op = req["op"]
        if op in self.fail_ops:
            raise RuntimeError(f"{op} failed on purpose")
        self.sleep(self.ipc_ms)
        if op == "state":
            mx = req.get("max") or 120
            if not self.legacy and req.get("since") and req["since"] == self.page.key(mx):
                return self._state({"unchanged": True, "key": req["since"]})
            self.scans += 1
            self.sleep(self.scan_ms)
            return self._state({"key": self.page.key(mx), "elements": self.page.elements(mx), "scrollY": self.page.scroll,
                                "height": 5000, "viewport": [1280, 800], "chrome": [0, 80], "zoom": 1})
        if op == "click":
            self.page.gen += 1
            return {"clicked": f"element {req.get('n')}"}
        if op == "type":
            self.page.gen += 1
            return {"typed": len(req.get("text", ""))}
        if op == "scroll":
            self.page.scroll += req.get("dy", 600)
            self.page.gen += 1
            return {"y": self.page.scroll}
        if op == "navigate":
            self.page.doc = "doc" + str(int(self.page.doc[3:]) + 1)
            self.page.gen = 0
            self.page.href = req["url"]
            return {"url": req["url"]}
        if op == "batch":
            out = []
            for sub in req["ops"]:
                try:
                    out.append({"ok": True, "data": self.handle(sub)})
                except Exception as e:  # noqa: BLE001
                    out.append({"ok": False, "error": str(e)})
                    break
            return out
        raise RuntimeError("unknown op " + op)

    def _state(self, page):
        return {"url": self.page.href, "title": "Example", "tabs": [{"id": 1, "title": "Example", "url": self.page.href, "active": True}],
                "page": page}
