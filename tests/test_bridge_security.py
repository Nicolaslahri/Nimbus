"""The browser bridge (nimbusd.Bridge, port 8777) is a door any web page can knock on: a page can open sockets to
127.0.0.1. These tests knock the way an attacker would and check the door stays shut and cheap to hold."""
import base64
import os
import socket
import struct
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nimbusd  # noqa: E402

EXT = "chrome-extension://" + "a" * 32


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class SmallBridge(nimbusd.Bridge):
    MAX_CONNS = 2
    HANDSHAKE_TIMEOUT = 0.4


def request(port, origin=EXT, host=None, path="/hands", key=True):
    lines = [f"GET {path} HTTP/1.1", f"Host: {host or f'127.0.0.1:{port}'}", "Upgrade: websocket", "Connection: Upgrade",
             "Sec-WebSocket-Version: 13"]
    if key:
        lines.append("Sec-WebSocket-Key: " + base64.b64encode(os.urandom(16)).decode())
    if origin is not None:
        lines.append("Origin: " + origin)
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def knock(port, **kw):
    s = socket.create_connection(("127.0.0.1", port), timeout=3)
    s.sendall(request(port, **kw))
    reply = s.recv(4096)
    return s, reply


class BridgeDoor(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        self.bridge = SmallBridge(self.port)
        for _ in range(50):   # the server thread binds in the background
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        time.sleep(0.5)       # let the probe connection above finish (it holds one slot until its handshake times out)

    def status(self, **kw):
        s, reply = knock(self.port, **kw)
        s.close()
        return reply.split(b"\r\n")[0]

    def test_extension_origin_connects(self):
        self.assertIn(b"101", self.status())

    def test_web_page_origin_refused(self):
        for o in ("https://evil.example", "http://localhost:3000", "null", None, "chrome-extension://", "chrome-extension://short",
                  "chrome-extension://" + "A" * 32, "chrome-extension://" + "a" * 32 + ".evil.com", "chrome-extension://" + "a" * 32 + "/x"):
            self.assertIn(b"403", self.status(origin=o), o)

    def test_rebound_host_refused(self):
        self.assertIn(b"403", self.status(host="evil.example:%d" % self.port))
        self.assertIn(b"403", self.status(host="localhost"))

    def test_wrong_path_and_missing_key_refused(self):
        self.assertIn(b"403", self.status(path="/other"))
        self.assertIn(b"403", self.status(key=False))

    def test_silent_connection_is_dropped(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        t0 = time.time()
        self.assertEqual(s.recv(10), b"")   # server closed it
        self.assertLess(time.time() - t0, 2.0)
        s.close()

    def test_connection_cap(self):
        a = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        b = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        time.sleep(0.05)
        c = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        self.assertIn(b"503", c.recv(100))
        for x in (a, b, c):
            x.close()
        time.sleep(0.8)   # both held sockets time out and free their slots
        self.assertIn(b"101", self.status())

    def test_oversized_frame_closes_the_socket(self):
        s, reply = knock(self.port)
        self.assertIn(b"101", reply)
        s.sendall(bytes([0x81, 0xFF]) + struct.pack(">Q", 1 << 40) + b"\0\0\0\0")   # text frame claiming 1 TiB
        s.settimeout(3)
        try:
            self.assertEqual(s.recv(10), b"")
        except ConnectionResetError:
            pass   # closed with unread data: the kernel resets, which is closed too
        s.close()


if __name__ == "__main__":
    unittest.main()
