"""Exercise the actual socket reader without installing Premiere or binding a port."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import base64
import hashlib
import socket
import unittest
from unittest.mock import patch

import premiere


class PanelConnection(unittest.TestCase):
    def setUp(self):
        client, self.peer = socket.socketpair()
        self.addCleanup(self.peer.close)
        self.peer.settimeout(2)
        guid = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        key = base64.b64encode(b"x"*16)
        accept = base64.b64encode(hashlib.sha1(key + guid).digest())
        self.peer.sendall(b"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        with patch.object(socket, "create_connection", return_value=client), patch("os.urandom", return_value=b"x"*16):
            self.ws = premiere._WS(9811, "test", 1)
        self.addCleanup(self.ws.close)
        self.assertIn(key, self.peer.recv(4096))

    def test_idle_pongs_and_fragmented_reply(self):
        for _ in range(3):
            self.peer.sendall(b"\x89\x02hi")
            with self.peer.makefile("rb", buffering=8) as stream:
                pong = stream.read(8)
            self.assertEqual(pong[:2], b"\x8a\x82")
            self.assertEqual(bytes([pong[6]^pong[2], pong[7]^pong[3]]), b"hi")
        self.peer.sendall(b'\x01\x0d{"requestId":' + b'\x80\x04"r"}')
        self.assertEqual(self.ws.response("r", 1), {"requestId": "r"})

    def test_timeout_and_cancel(self):
        with self.assertRaises(socket.timeout):
            self.ws.response("r", .02)
        with self.assertRaises(InterruptedError):
            self.ws.response("r", 10, lambda: True)

    def test_dropped_copy_is_never_replayed(self):
        self.peer.close()
        with patch.dict(premiere._conn, ws=self.ws), patch.object(premiere, "_WS", return_value=self.ws) as connect, \
             patch.object(premiere, "token", return_value="test"):
            with self.assertRaisesRegex(premiere.PremiereError,"graded copy"):
                premiere.call("nimbusGradeCopy", timeout=1)
            self.assertLessEqual(connect.call_count,1)
