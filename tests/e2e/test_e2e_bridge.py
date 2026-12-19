# SPDX-License-Identifier: MIT
"""The browser bridge against rogue clients and a rogue server: pairing, challenge-response, sealed frames, caps."""
import base64
import hashlib
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from harness import E2E, EXT_ID, bridge_auth, free_port, nimbusd  # noqa: E402
import fake_extension as fx  # noqa: E402


def raw_client(port, origin):
    s, head = fx.ws_connect(port, origin)
    return s, head


class Pairing(E2E):
    def test_unpaired_extension_is_refused_when_no_pairing_is_open(self):
        other = fx.FakeExtension(self.port, "b" * 32, self.shop)
        with self.assertRaises(ConnectionRefusedError):
            other.connect(pair_code="000000")

    def test_web_page_and_missing_origin_are_refused(self):
        for origin in ("http://evil.test", "https://shop.test", "null", None):
            s, head = raw_client(self.port, origin)
            self.assertIn(b"403", head.split(b"\r\n")[0], origin)
            s.close()

    def test_wrong_pairing_code_is_denied_and_dies_after_five_tries(self):
        code = self.bridge.start_pairing()
        bad = "000000" if code != "000000" else "111111"
        for _ in range(5):
            e = fx.FakeExtension(self.port, "c" * 32, self.shop)
            with self.assertRaises((PermissionError, ConnectionError, ConnectionRefusedError)):
                e.connect(pair_code=bad)
        e = fx.FakeExtension(self.port, "c" * 32, self.shop)
        with self.assertRaises((PermissionError, ConnectionError, ConnectionRefusedError)):
            e.connect(pair_code=code)                           # the right code is dead now
        self.assertNotIn("c" * 32, self.bridge.auth.store.pins())

    def test_pairing_code_is_single_use(self):
        code = self.bridge.start_pairing()
        e1 = fx.FakeExtension(self.port, "d" * 32, self.shop)
        e1.connect(pair_code=code)
        self.addCleanup(e1.close)
        e2 = fx.FakeExtension(self.port, "e" * 32, self.shop)
        with self.assertRaises((PermissionError, ConnectionError, ConnectionRefusedError)):
            e2.connect(pair_code=code)

    def test_pairing_code_expires(self):
        now = [0.0]
        p = bridge_auth.Pairing(clock=lambda: now[0])
        code = p.start()
        now[0] += bridge_auth.PAIR_TTL_S + 1
        self.assertFalse(p.check(code))
        self.assertFalse(p.active)

    def test_reconnect_with_token_works_and_wrong_token_fails(self):
        self.ext.close()
        again = fx.FakeExtension(self.port, EXT_ID, self.shop, token=self.ext.token)
        again.connect()
        self.addCleanup(again.close)
        wrong = fx.FakeExtension(self.port, EXT_ID, self.shop, token="0" * 64)
        with self.assertRaises((PermissionError, ConnectionError, ConnectionRefusedError)):
            wrong.connect()

    def test_other_extension_id_cannot_use_a_stolen_token(self):
        thief = fx.FakeExtension(self.port, "f" * 32, self.shop, token=self.ext.token)
        with self.assertRaises((PermissionError, ConnectionError, ConnectionRefusedError)):
            thief.connect()                                     # token is right, ID was never pinned

    def test_header_id_must_equal_id_in_hello(self):
        s, head = raw_client(self.port, f"chrome-extension://{EXT_ID}")
        op, payload = fx.recv_frame(s)
        nd = json.loads(payload)["nonce"]
        ne = os.urandom(16).hex()
        fx.send_frame(s, json.dumps({"auth": "hello", "ext": "f" * 32, "nonce": ne,
                                     "proof": bridge_auth.ext_proof(self.ext.token, nd, ne, "f" * 32)}).encode())
        op, payload = fx.recv_frame(s)
        self.assertEqual(json.loads(payload)["auth"], "denied")

    def test_forget_pairing_unpairs_everything(self):
        token = self.ext.token
        self.bridge.forget_pairing()
        time.sleep(0.2)
        again = fx.FakeExtension(self.port, EXT_ID, self.shop, token=token)
        with self.assertRaises((PermissionError, ConnectionError, ConnectionRefusedError)):
            again.connect()
        self.assertEqual(self.bridge.auth.store.pins(), [])
        self.assertNotEqual(self.bridge.auth.store.token(), token)


class Replay(E2E):
    def test_old_hello_proof_does_not_work_on_a_new_challenge(self):
        s, _ = raw_client(self.port, f"chrome-extension://{EXT_ID}")
        op, payload = fx.recv_frame(s)
        nd1 = json.loads(payload)["nonce"]
        ne = os.urandom(16).hex()
        proof = bridge_auth.ext_proof(self.ext.token, nd1, ne, EXT_ID)    # a sniffed handshake
        s.close()
        s, _ = raw_client(self.port, f"chrome-extension://{EXT_ID}")
        op, payload = fx.recv_frame(s)
        self.assertNotEqual(json.loads(payload)["nonce"], nd1)
        fx.send_frame(s, json.dumps({"auth": "hello", "ext": EXT_ID, "nonce": ne, "proof": proof}).encode())
        op, payload = fx.recv_frame(s)
        self.assertEqual(json.loads(payload)["auth"], "denied")


class Sealed(E2E):
    def _authed_raw(self):
        """A second, authenticated connection whose frames the test controls by hand."""
        s, _ = raw_client(self.port, f"chrome-extension://{EXT_ID}")
        op, payload = fx.recv_frame(s)
        nd = json.loads(payload)["nonce"]
        ne = os.urandom(16).hex()
        fx.send_frame(s, json.dumps({"auth": "hello", "ext": EXT_ID, "nonce": ne,
                                     "proof": bridge_auth.ext_proof(self.ext.token, nd, ne, EXT_ID)}).encode())
        op, payload = fx.recv_frame(s)
        self.assertEqual(json.loads(payload)["auth"], "ok")
        return s, bridge_auth.Channel(bridge_auth.session_key(self.ext.token, nd, ne, EXT_ID), "e2d", "d2e")

    def test_unsealed_frame_drops_the_connection(self):
        s, ch = self._authed_raw()
        fx.send_frame(s, json.dumps({"id": 1, "ok": True, "data": {"x": 1}}).encode())
        s.settimeout(3)
        with self.assertRaises((ConnectionError, OSError)):
            while True:
                fx.recv_frame(s)

    def test_tampered_and_replayed_frames_are_dropped(self):
        s, ch = self._authed_raw()
        good = ch.seal({"windows": 1, "focus": True})
        bad = dict(good, mac="0" * 64)
        fx.send_frame(s, json.dumps(bad).encode())
        s.settimeout(3)
        with self.assertRaises((ConnectionError, OSError)):
            while True:
                fx.recv_frame(s)

    def test_replayed_sealed_frame_is_dropped(self):
        s, ch = self._authed_raw()
        f1 = ch.seal({"windows": 1})
        fx.send_frame(s, json.dumps(f1).encode())
        fx.send_frame(s, json.dumps(f1).encode())                # same sequence number again
        s.settimeout(3)
        with self.assertRaises((ConnectionError, OSError)):
            while True:
                fx.recv_frame(s)

    def test_forged_reply_cannot_answer_a_pending_call(self):
        """An unsealed reply to a pending request is not accepted: the call times out instead of returning forged data."""
        s, ch = self._authed_raw()
        results = []

        def call():
            try:
                results.append(self.bridge.call("read_cart", timeout=1.5))
            except Exception as e:  # noqa: BLE001
                results.append(e)
        # make the real extension go quiet so only the forger could answer
        self.ext.close()
        time.sleep(0.2)
        t = threading.Thread(target=call)
        t.start()
        fx.send_frame(s, json.dumps({"id": self.bridge.n, "ok": True, "data": {"total": 1}}).encode())
        t.join(5)
        self.assertTrue(isinstance(results[0], Exception), results)

    def test_oversize_frame_closes_the_connection(self):
        s, ch = self._authed_raw()
        s.sendall(bytes([0x81, 0x80 | 127]) + (bridge_auth.MAX_FRAME + 1).to_bytes(8, "big") + b"\0\0\0\0")
        s.settimeout(3)
        with self.assertRaises((ConnectionError, OSError)):
            while True:
                fx.recv_frame(s)


class RogueServer(unittest.TestCase):
    """Nimbus is down and something else holds the port: the extension must not trust or obey it."""

    def test_extension_refuses_a_daemon_that_cannot_prove_itself(self):
        port = free_port()
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(1)

        def rogue():
            c, _ = srv.accept()
            head = b""
            while b"\r\n\r\n" not in head:
                head += c.recv(1)
            key = [l for l in head.decode().split("\r\n") if l.lower().startswith("sec-websocket-key")][0].split(":")[1].strip()
            acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            c.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {acc}\r\n\r\n".encode())

            def send(obj):
                d = json.dumps(obj).encode()
                c.sendall(bytes([0x81, len(d)]) + d if len(d) < 126 else bytes([0x81, 126]) + len(d).to_bytes(2, "big") + d)
            send({"auth": "challenge", "v": 1, "nonce": "ab" * 16})
            fx.recv_frame(c)   # the hello (it is masked, so we only read it)
            send({"auth": "ok", "proof": "0" * 64})
            time.sleep(0.5)
        threading.Thread(target=rogue, daemon=True).start()
        ext = fx.FakeExtension(port, EXT_ID, None, token="1" * 64)
        with self.assertRaises(PermissionError) as e:
            ext.connect()
        self.assertIn("daemon proof", str(e.exception))
        srv.close()


class PortReservation(unittest.TestCase):
    def test_squatter_on_the_port_is_detected_not_shared(self):
        squat = socket.socket()
        squat.bind(("127.0.0.1", 0))
        squat.listen(1)
        port = squat.getsockname()[1]
        self.assertTrue(bridge_auth.port_in_use(port))
        with self.assertRaises(bridge_auth.PortTaken):
            bridge_auth.reserve_port(port)
        squat.close()
        s = bridge_auth.reserve_port(port)
        s.close()

    def test_bridge_reports_a_taken_port(self):
        squat = socket.socket()
        squat.bind(("127.0.0.1", 0))
        squat.listen(1)
        port = squat.getsockname()[1]
        import io
        from unittest import mock
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out), tempfile.TemporaryDirectory() as t, \
                mock.patch.object(nimbusd, "LOG", os.path.join(t, "l.log")):
            nimbusd.Bridge(port, store=bridge_auth.Store(t))
            time.sleep(0.5)
        squat.close()
        self.assertIn("taken by another program", out.getvalue())


class Primitives(unittest.TestCase):
    def test_token_file_is_private_and_stable(self):
        with tempfile.TemporaryDirectory() as t:
            st = bridge_auth.Store(t)
            a = st.token()
            self.assertEqual(a, st.token())
            self.assertEqual(os.stat(st.token_path).st_mode & 0o777, 0o600)
            self.assertNotEqual(st.rotate(), a)

    def test_origin_parsing(self):
        self.assertEqual(bridge_auth.origin_ext_id("chrome-extension://" + "a" * 32), "a" * 32)
        self.assertIsNone(bridge_auth.origin_ext_id("chrome-extension://short"))
        self.assertIsNone(bridge_auth.origin_ext_id("https://" + "a" * 32))
        self.assertIsNone(bridge_auth.origin_ext_id(None))


if __name__ == "__main__":
    unittest.main()
