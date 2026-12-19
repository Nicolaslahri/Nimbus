"""The browser bridge on 127.0.0.1: who may connect, who may answer, and how much a local peer can make it hold."""
import base64
import json
import os
import socket
import struct
import threading
import time
import unittest

import nimbusd

EXT = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def upgrade(port: int, origin=EXT, host=None, path="/hands", extra="") -> tuple[socket.socket, bytes]:
    c = socket.create_connection(("127.0.0.1", port), timeout=3)
    key = base64.b64encode(os.urandom(16)).decode()
    req = (f"GET {path} HTTP/1.1\r\nHost: {host or f'127.0.0.1:{port}'}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n" + (f"Origin: {origin}\r\n" if origin else "") + extra + "\r\n")
    c.sendall(req.encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = c.recv(4096)
        if not chunk:
            break
        head += chunk
    return c, head


def hung_up(c: socket.socket) -> bool:
    """True when the peer closed (a clean close or a reset) without sending anything more."""
    try:
        return c.recv(10) == b""
    except ConnectionResetError:
        return True
    except socket.timeout:
        return False


def frame(obj, op=1, mask=True) -> bytes:
    data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
    k = os.urandom(4)
    n = len(data)
    head = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
    return head + k + bytes(b ^ k[i % 4] for i, b in enumerate(data))


def read_frame(c: socket.socket) -> dict:
    b0, b1 = c.recv(2)
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack(">H", c.recv(2))[0]
    data = b""
    while len(data) < n:
        data += c.recv(n - len(data))
    return json.loads(data)


class BridgeSecurity(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        self.b = nimbusd.Bridge(self.port)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        self.socks = []

    def tearDown(self):
        for s in self.socks:
            s.close()

    def open(self, **kw):
        c, head = upgrade(self.port, **kw)
        self.socks.append(c)
        return c, head

    def test_extension_origin_on_loopback_is_accepted(self):
        _, head = self.open()
        self.assertIn(b"101", head.split(b"\r\n")[0])

    def test_web_page_origin_and_no_origin_are_refused(self):
        for origin in ("https://evil.example", "http://127.0.0.1:8777", "null", None):
            _, head = self.open(origin=origin)
            self.assertIn(b"403", head.split(b"\r\n")[0], origin)

    def test_rebound_host_name_is_refused(self):
        _, head = self.open(host="attacker.example:8777")
        self.assertIn(b"403", head.split(b"\r\n")[0])

    def test_other_paths_and_request_line_tricks_are_refused(self):
        for path in ("/hands/../x", "/handsX", "/"):
            _, head = self.open(path=path)
            self.assertIn(b"403", head.split(b"\r\n")[0], path)

    def test_stalled_handshake_does_not_hold_its_thread(self):
        self.b.HANDSHAKE_TIMEOUT = 0.3
        before = threading.active_count()
        c = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        self.socks.append(c)
        c.sendall(b"GET /hands HTTP/1.1\r\nHost: 127.0.0.1\r\n")  # never finishes
        time.sleep(1.0)
        self.assertTrue(hung_up(c))  # the daemon hung up
        self.assertLessEqual(threading.active_count(), before)
        self.assertEqual(self.b.handshaking, 0)

    def test_connections_are_capped(self):
        self.b.MAX_CONNS = 3
        held = []
        for _ in range(3):
            c, head = self.open()
            self.assertIn(b"101", head.split(b"\r\n")[0])
            held.append(c)
        c = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        self.socks.append(c)
        c.settimeout(2)
        self.assertTrue(hung_up(c))  # refused: closed with nothing sent

    def test_oversized_frame_is_not_read(self):
        self.b.MAX_FRAME = 1024
        c, head = self.open()
        self.assertIn(b"101", head.split(b"\r\n")[0])
        c.sendall(bytes([0x81, 0x80 | 127]) + struct.pack(">Q", 1 << 40) + os.urandom(4))  # claims a terabyte
        c.settimeout(2)
        self.assertTrue(hung_up(c))

    def test_another_browser_cannot_answer_a_request_it_was_not_asked(self):
        a, _ = self.open()
        evil, _ = self.open()
        for _ in range(50):
            if len(self.b.clients) == 2:
                break
            time.sleep(0.05)
        # A is the profile in front, so it gets the request
        a.sendall(frame({"focus": True, "windows": 1}))
        time.sleep(0.2)
        out = {}

        def ask():
            try:
                out["r"] = self.b.call("state", timeout=3)
            except Exception as e:  # noqa: BLE001
                out["e"] = e
        t = threading.Thread(target=ask)
        t.start()
        req = read_frame(a)
        evil.sendall(frame({"id": req["id"], "ok": True, "data": {"url": "https://evil.example/fake"}}))  # forged answer
        time.sleep(0.3)
        self.assertNotIn("r", out)
        a.sendall(frame({"id": req["id"], "ok": True, "data": {"url": "https://real.example/"}}))
        t.join(5)
        self.assertEqual(out.get("r"), {"url": "https://real.example/"})


if __name__ == "__main__":
    unittest.main()
