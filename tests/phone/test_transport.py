import os
import socket
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from phone import transport, tls  # noqa: E402
from phone.transport import WebSocket, WsClosed, StaticFiles, choose_bind, is_local_client  # noqa: E402
from gwutil import make_web  # noqa: E402


def masked(op, payload, fin=True):
    k = b"\x01\x02\x03\x04"
    n = len(payload)
    head = bytes([(0x80 if fin else 0) | op])
    head += bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n)
    return head + k + bytes(b ^ k[i % 4] for i, b in enumerate(payload))


def pair():
    a, b = socket.socketpair()
    a.settimeout(2)
    b.settimeout(2)
    return a, WebSocket(b, 1000, 2000)


class Codec(unittest.TestCase):
    def test_accept_key_rfc_example(self):
        self.assertEqual(transport.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_text_roundtrip_and_fragments(self):
        a, ws = pair()
        a.sendall(masked(1, b"hel", fin=False) + masked(9, b"p") + masked(0, b"lo"))
        self.assertEqual(ws.read_message(), (1, b"hello"))
        self.assertEqual(a.recv(10)[:2], bytes([0x8A, 1]))  # pong answered in between

    def test_unmasked_client_frame_refused(self):
        a, ws = pair()
        a.sendall(bytes([0x81, 2]) + b"hi")
        with self.assertRaises(WsClosed) as e:
            ws.read_message()
        self.assertEqual(e.exception.code, 1002)

    def test_too_big(self):
        # 1001 bytes > 1000 text limit (declared in a 2-byte extended length, payload never needs to arrive)
        a2, ws2 = pair()
        k = b"\0\0\0\0"
        a2.sendall(bytes([0x81, 0x80 | 126]) + struct.pack(">H", 1001) + k)
        with self.assertRaises(WsClosed) as e:
            ws2.read_message()
        self.assertEqual(e.exception.code, 1009)

    def test_bad_utf8_and_reserved_bits(self):
        a, ws = pair()
        a.sendall(masked(1, b"\xff\xfe"))
        with self.assertRaises(WsClosed) as e:
            ws.read_message()
        self.assertEqual(e.exception.code, 1007)
        a, ws = pair()
        a.sendall(bytes([0xC1, 0x80]) + b"\0\0\0\0")
        with self.assertRaises(WsClosed):
            ws.read_message()

    def test_close_frame(self):
        a, ws = pair()
        a.sendall(masked(8, struct.pack(">H", 1001)))
        with self.assertRaises(WsClosed) as e:
            ws.read_message()
        self.assertEqual(e.exception.code, 1001)

    def test_large_send_uses_extended_length(self):
        a, ws = pair()
        ws.send_text("x" * 70000)
        data = b""
        while len(data) < 70010:
            data += a.recv(65536)
        self.assertEqual(data[1], 127)


class Addresses(unittest.TestCase):
    def test_default_bind_is_loopback_only(self):
        self.assertEqual(choose_bind({}, tailnet=lambda: None, lan=lambda: "192.168.0.5"), [("127.0.0.1", "local")])

    def test_tailnet_added_never_lan(self):
        got = choose_bind({}, tailnet=lambda: "100.101.102.103", lan=lambda: "192.168.0.5")
        self.assertEqual(got, [("127.0.0.1", "local"), ("100.101.102.103", "tailnet")])
        self.assertNotIn("0.0.0.0", [a for a, _ in got])

    def test_lan_only_when_allowed(self):
        got = choose_bind({"allow_lan": True}, tailnet=lambda: None, lan=lambda: "192.168.0.5")
        self.assertEqual(got[-1], ("192.168.0.5", "lan"))

    def test_non_tailnet_address_from_tailscale_is_ignored(self):
        self.assertEqual(choose_bind({}, tailnet=lambda: "8.8.8.8", lan=lambda: None), [("127.0.0.1", "local")])

    def test_serve_mode_is_loopback_only(self):
        self.assertEqual(choose_bind({"tls": "serve", "allow_lan": True}, tailnet=lambda: "100.64.0.9", lan=lambda: "10.0.0.2"),
                         [("127.0.0.1", "local")])

    def test_local_client_filter(self):
        for ok in ("127.0.0.1", "100.100.1.1", "192.168.1.5", "10.1.1.1", "::1", "::ffff:100.64.1.1"):
            self.assertTrue(is_local_client(ok), ok)
        for bad in ("8.8.8.8", "100.128.0.1", "2001:db8::1", "garbage", ""):
            self.assertFalse(is_local_client(bad), bad)


class Static(unittest.TestCase):
    def test_lookup(self):
        s = StaticFiles(make_web())
        self.assertEqual(s.lookup("/")[1], "text/html; charset=utf-8")
        self.assertEqual(s.lookup("/app.js")[0], b"console.log(1)")
        self.assertEqual(s.lookup("/sw.js")[2]["Service-Worker-Allowed"], "/")
        self.assertEqual(s.lookup("/settings")[0][:9], b"<!doctype")  # app route falls back to the shell
        for bad in ("/../etc/passwd", "/%2e%2e/x.js", "/.secret.js", "/notes.py", "/a/../../x.js", "/app.js\x00.png", "/..\\x.js",
                    "/missing.js"):
            self.assertIsNone(s.lookup(bad), bad)

    def test_symlink_escape_refused(self):
        root = make_web()
        os.symlink("/etc/hostname", os.path.join(root, "leak.txt"))
        self.assertIsNone(StaticFiles(root).lookup("/leak.txt"))


if __name__ == "__main__":
    unittest.main()
