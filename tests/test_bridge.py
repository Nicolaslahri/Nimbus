"""nimbus_bridge.Bridge: handshake checks, token, framing, replace, pending failure, errors, port in use."""
import base64
import json
import os
import socket
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import nimbus_bridge as nb  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402

EXT = "chrome-extension://" + "a" * 32


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def mask_frame(opcode: int, data: bytes, fin: bool = True, masked: bool = True, rsv: int = 0) -> bytes:
    n = len(data)
    b0 = (0x80 if fin else 0) | rsv | opcode
    m = 0x80 if masked else 0
    head = bytes([b0]) + (bytes([m | n]) if n < 126 else bytes([m | 126]) + struct.pack(">H", n)
                          if n < 65536 else bytes([m | 127]) + struct.pack(">Q", n))
    if not masked:
        return head + data
    key = os.urandom(4)
    return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(data))


class WS:
    """A bare websocket client, as the extension would be."""

    def __init__(self, port, origin=EXT, host=None, path="/hands", version="13", key=None, extra=""):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        key = key or base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {path} HTTP/1.1\r\nHost: {host or f'127.0.0.1:{port}'}\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: {version}\r\n")
        if origin is not None:
            req += f"Origin: {origin}\r\n"
        self.s.sendall((req + extra + "\r\n").encode())
        self.buf = b""
        head = self._head()
        self.status = int(head.split(" ", 2)[1])

    def _head(self) -> str:
        while b"\r\n\r\n" not in self.buf:
            c = self.s.recv(4096)
            if not c:
                break
            self.buf += c
        h, _, self.buf = self.buf.partition(b"\r\n\r\n")
        return h.decode()

    def _take(self, n):
        while len(self.buf) < n:
            c = self.s.recv(65536)
            if not c:
                raise ConnectionError
            self.buf += c
        b, self.buf = self.buf[:n], self.buf[n:]
        return b

    def recv(self):
        b0, b1 = self._take(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._take(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._take(8))[0]
        return b0 & 0x0F, self._take(n)

    def recv_json(self):
        while True:
            op, d = self.recv()
            if op == 1:
                return json.loads(d)

    def send_json(self, o):
        self.s.sendall(mask_frame(1, json.dumps(o).encode()))

    def send_raw(self, b):
        self.s.sendall(b)

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


def wait_for(fn, t=3.0):
    end = time.time() + t
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.01)
    return fn()


class Base(unittest.TestCase):
    token = None
    kw: dict = {}

    def setUp(self):
        self.events = []
        self.logs = []
        self.b = nb.Bridge(0, emit=lambda ev, d: self.events.append((ev, d)), log=self.logs.append, token=self.token,
                           connect_grace=0, ping_interval=60, **self.kw)
        self.port = self.b.port
        self.ws = []

    def tearDown(self):
        for w in self.ws:
            w.close()
        self.b.close()

    def connect(self, **kw):
        w = WS(self.port, **kw)
        self.ws.append(w)
        return w

    def hello(self, w, token="x", id="install-1", v=2, **extra):
        w.send_json({"type": "hello", "v": v, "token": token, "ext": "1.0", "id": id, "caps": ["state"], **extra})
        return w.recv_json()

    def serve_one(self, w, reply_fn):
        """Answer the next request on w in a thread."""
        def run():
            req = w.recv_json()
            w.send_json(reply_fn(req))
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t


class Handshake(Base):
    def test_accepts_extension(self):
        w = self.connect()
        self.assertEqual(w.status, 101)
        self.assertTrue(wait_for(lambda: self.b.up))
        self.assertIn(("bridge", {"connected": True}), self.events)

    def test_firefox_origin(self):
        w = self.connect(origin="moz-extension://12345678-1234-1234-1234-123456789abc")
        self.assertEqual(w.status, 101)

    def test_bad_origins(self):
        for o in (None, "https://evil.example", "http://127.0.0.1:%d" % self.port, "chrome-extension://short",
                  "chrome-extension://" + "a" * 32 + "/", "chrome-extension://" + "z" * 32, "null",
                  "chrome-extension://" + "a" * 32 + ".evil.com"):
            w = self.connect(origin=o)
            self.assertEqual(w.status, 403, o)
        self.assertFalse(self.b.up)

    def test_bad_host_dns_rebinding(self):
        self.assertEqual(self.connect(host="evil.example:%d" % self.port).status, 403)
        self.assertEqual(self.connect(host="127.0.0.1").status, 403)
        self.assertEqual(self.connect(host="localhost:%d" % self.port).status, 101)

    def test_bad_path_and_version(self):
        self.assertEqual(self.connect(path="/").status, 404)
        self.assertEqual(self.connect(version="8").status, 426)
        self.assertEqual(self.connect(key="short").status, 400)

    def test_not_websocket(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        s.sendall(f"GET /hands HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nOrigin: {EXT}\r\n\r\n".encode())
        self.assertIn(b" 426 ", s.recv(200))
        s.close()

    def test_pinned_extension_ids(self):
        self.b.ext_ids = frozenset({"b" * 32})
        self.assertEqual(self.connect(origin=EXT).status, 403)
        self.assertEqual(self.connect(origin="chrome-extension://" + "b" * 32).status, 101)

    def test_garbage_does_not_kill_accept_loop(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        s.sendall(b"\x00\xff garbage\r\n\r\n")
        s.close()
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        s.close()  # connect and leave
        self.assertEqual(self.connect().status, 101)

    def test_huge_header_refused(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        s.sendall(b"GET /hands HTTP/1.1\r\n" + b"X: " + b"a" * 20000)
        self.assertIn(b" 431 ", s.recv(200))
        s.close()


class Tokened(Base):
    token = "ABCD-EFGH-JKLM"

    def test_good_token(self):
        w = self.connect()
        r = self.hello(w, token="abcd efgh jklm")  # case and separators do not matter
        self.assertEqual(r["type"], "welcome")
        self.assertEqual(r["v"], 2)
        self.assertFalse(r["replaced"])
        self.assertTrue(wait_for(lambda: self.b.up))

    def test_bad_token_rejected(self):
        w = self.connect()
        r = self.hello(w, token="WRONG-WRONG-WRNG")
        self.assertEqual(r, {"type": "reject", "code": "auth"})
        self.assertTrue(wait_for(lambda: not self.b.clients))
        self.assertFalse(self.b.up)

    def test_missing_or_nonstring_token(self):
        for t in (None, 123, ["ABCD"], ""):
            w = self.connect()
            self.assertEqual(self.hello(w, token=t)["type"], "reject")

    def test_not_live_before_hello(self):
        w = self.connect()
        self.assertFalse(self.b.up)
        self.assertIsNone(self.b.sock)
        w.send_json({"focus": True, "windows": 2})  # ignored: not authenticated
        time.sleep(0.1)
        self.assertFalse(self.b.up)
        self.assertEqual(self.hello(w, token=self.token)["type"], "welcome")
        self.assertTrue(wait_for(lambda: self.b.up))

    def test_no_hello_times_out(self):
        self.b.hello_grace = 0.2
        w = self.connect()
        self.assertTrue(wait_for(lambda: not self.b.clients, 3))
        w.close()

    def test_calls_blocked_until_authed(self):
        w = self.connect()
        with self.assertRaises(nb.BridgeError) as e:
            self.b.call("state")
        self.assertEqual(e.exception.code, "not_connected")
        w.close()

    def test_tokens_match_helper(self):
        self.assertTrue(nb.tokens_match("a-b c", "ABC"))
        self.assertFalse(nb.tokens_match("ABD", "ABC"))
        self.assertFalse(nb.tokens_match(None, "ABC"))
        self.assertFalse(nb.tokens_match("ABC", None))
        self.assertEqual(len(nb.normalise_token(nb.new_token())), 12)

    def test_daemon_too_old(self):
        w = self.connect()
        w.send_json({"type": "hello", "v": 2, "token": self.token, "min_daemon": 9})
        self.assertEqual(w.recv_json()["code"], "daemon_too_old")


class V1Compat(Base):
    def test_v1_client_works_without_hello(self):
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        w.send_json({"focus": True, "windows": 3})
        self.assertTrue(wait_for(lambda: self.b.clients[self.b.sock]["windows"] == 3))
        t = self.serve_one(w, lambda r: {"id": r["id"], "ok": True, "data": {"url": "u"}})
        self.assertEqual(self.b.call("state", timeout=3), {"url": "u"})
        t.join(2)

    def test_v2_result_field(self):
        w = self.connect()
        self.assertEqual(self.hello(w)["type"], "welcome")
        self.assertTrue(wait_for(lambda: self.b.up))
        t = self.serve_one(w, lambda r: {"id": r["id"], "ok": True, "result": {"n": 1}})
        self.assertEqual(self.b.call("click", n=3), {"n": 1})
        t.join(2)

    def test_request_shape(self):
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        seen = []
        t = self.serve_one(w, lambda r: (seen.append(r), {"id": r["id"], "ok": True, "data": None})[1])
        self.b.call("type", n=4, text="hi", enter=True)
        t.join(2)
        self.assertEqual(seen[0]["op"], "type")
        self.assertEqual(seen[0]["text"], "hi")
        self.assertTrue(seen[0]["enter"])

    def test_two_profiles_focus_choice(self):
        a, c = self.connect(), self.connect()
        self.assertTrue(wait_for(lambda: len(self.b.clients) == 2))
        a.send_json({"focus": True, "windows": 1})
        time.sleep(0.05)
        c.send_json({"focus": True, "windows": 1})
        self.assertTrue(wait_for(lambda: self.b.sock and max(i["focus"] for i in self.b.clients.values()) > 0))
        time.sleep(0.1)
        t = self.serve_one(c, lambda r: {"id": r["id"], "ok": True, "data": "c"})
        self.assertEqual(self.b.call("tabs", timeout=3), "c")
        t.join(2)

    def test_window_less_profile_loses(self):
        a, c = self.connect(), self.connect()
        self.assertTrue(wait_for(lambda: len(self.b.clients) == 2))
        a.send_json({"focus": True, "windows": 0})
        time.sleep(0.1)
        c.send_json({"windows": 1})
        self.assertTrue(wait_for(lambda: self.b.has_window))
        t = self.serve_one(c, lambda r: {"id": r["id"], "ok": True, "data": "c"})
        self.assertEqual(self.b.call("tabs", timeout=3), "c")
        t.join(2)

    def test_reply_from_wrong_client_is_ignored(self):
        a, c = self.connect(), self.connect()
        self.assertTrue(wait_for(lambda: len(self.b.clients) == 2))
        a.send_json({"focus": True, "windows": 1})
        self.assertTrue(wait_for(lambda: self.b.sock is not None and self.b.clients[self.b.sock]["focus"] > 0))
        got = []

        def run():
            try:
                got.append(self.b.call("tabs", timeout=0.5))
            except Exception as e:  # noqa: BLE001
                got.append(e)
        th = threading.Thread(target=run)
        th.start()
        req = a.recv_json()
        c.send_json({"id": req["id"], "ok": True, "data": "spoofed"})
        th.join(3)
        self.assertIsInstance(got[0], nb.BridgeTimeout)


class Framing(Base):
    def live(self):
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        return w

    def test_fragmented_message(self):
        w = self.live()
        body = json.dumps({"id": 1, "ok": True, "data": "x" * 70000}).encode()
        third = len(body) // 3
        got = []
        t = threading.Thread(target=lambda: got.append(self.b.call("state", timeout=3)))
        t.start()
        req = w.recv_json()
        body = json.dumps({"id": req["id"], "ok": True, "data": "x" * 70000}).encode()
        w.send_raw(mask_frame(1, body[:third], fin=False))
        w.send_raw(mask_frame(9, b"mid"))  # a ping between fragments is legal
        w.send_raw(mask_frame(0, body[third:2 * third], fin=False))
        w.send_raw(mask_frame(0, body[2 * third:], fin=True))
        t.join(3)
        self.assertEqual(got[0], "x" * 70000)
        op, data = w.recv()
        self.assertEqual((op, data), (10, b"mid"))

    def test_extended_lengths(self):
        w = self.live()
        for size in (125, 126, 65535, 65536):
            got = []
            t = threading.Thread(target=lambda: got.append(self.b.call("state", timeout=3)))
            t.start()
            req = w.recv_json()
            pad = size - len(json.dumps({"id": req["id"], "ok": True, "data": ""}))
            w.send_raw(mask_frame(1, json.dumps({"id": req["id"], "ok": True, "data": "y" * pad}).encode()))
            t.join(3)
            self.assertEqual(len(got[0]), pad)

    def test_oversize_closes_1009(self):
        self.b.max_frame = 1000
        w = self.live()
        w.send_raw(mask_frame(1, b"z" * 2000))
        op, data = w.recv()
        self.assertEqual(op, 8)
        self.assertEqual(struct.unpack(">H", data[:2])[0], 1009)
        self.assertTrue(wait_for(lambda: not self.b.clients))

    def test_oversize_by_fragments(self):
        self.b.max_frame = 1000
        w = self.live()
        w.send_raw(mask_frame(1, b"a" * 600, fin=False))
        w.send_raw(mask_frame(0, b"a" * 600, fin=True))
        op, data = w.recv()
        self.assertEqual(struct.unpack(">H", data[:2])[0], 1009)

    def test_unmasked_frame_closes_1002(self):
        w = self.live()
        w.send_raw(mask_frame(1, b"{}", masked=False))
        op, data = w.recv()
        self.assertEqual((op, struct.unpack(">H", data[:2])[0]), (8, 1002))

    def test_reserved_bits_and_opcodes(self):
        for raw in (mask_frame(1, b"{}", rsv=0x40), mask_frame(3, b"{}"), mask_frame(0, b"{}"),
                    mask_frame(9, b"p", fin=False), mask_frame(9, b"p" * 126)):
            w = self.live()
            w.send_raw(raw)
            op, data = w.recv()
            self.assertEqual((op, struct.unpack(">H", data[:2])[0]), (8, 1002))
            w.close()
            self.assertTrue(wait_for(lambda: not self.b.clients))

    def test_ping_pong(self):
        w = self.live()
        w.send_raw(mask_frame(9, b"hello"))
        self.assertEqual(w.recv(), (10, b"hello"))

    def test_client_close_frame(self):
        w = self.live()
        w.send_raw(mask_frame(8, struct.pack(">H", 1000)))
        self.assertEqual(w.recv()[0], 8)
        self.assertTrue(wait_for(lambda: ("bridge", {"connected": False}) in self.events))

    def test_bad_json_ignored(self):
        w = self.live()
        w.send_raw(mask_frame(1, b"{not json"))
        w.send_raw(mask_frame(1, b"[1,2]"))
        w.send_raw(mask_frame(2, b"\x00\x01"))
        time.sleep(0.1)
        self.assertTrue(self.b.up)

    def test_invalid_utf8_ignored(self):
        w = self.live()
        w.send_raw(mask_frame(1, b"\xff\xfe"))
        time.sleep(0.1)
        self.assertTrue(self.b.up)

    def test_unmask_matches_reference(self):
        for n in (0, 1, 3, 4, 5, 1000, 4097):
            data = os.urandom(n)
            m = os.urandom(4)
            self.assertEqual(nb.unmask(data, m), bytes(b ^ m[i & 3] for i, b in enumerate(data)))

    def test_unmask_fast(self):
        data = os.urandom(2_000_000)
        t = time.perf_counter()
        nb.unmask(data, b"\x01\x02\x03\x04")
        self.assertLess(time.perf_counter() - t, 0.5)


class Liveness(Base):
    kw = {"read_timeout": 0.4}

    def test_silent_client_dropped(self):
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        self.assertTrue(wait_for(lambda: not self.b.clients, 3))
        w.close()

    def test_daemon_pings(self):
        self.b.ping_interval = 0.1
        b2 = nb.Bridge(0, ping_interval=0.1, read_timeout=5, connect_grace=0)
        try:
            w = WS(b2.port)
            w.s.settimeout(3)
            op, data = w.recv()
            self.assertEqual(op, 9)
            w.close()
        finally:
            b2.close()


class Replace(Base):
    def test_same_install_replaces_old(self):
        a = self.connect()
        self.assertFalse(self.hello(a, id="inst-aaaa")["replaced"])
        self.assertTrue(wait_for(lambda: self.b.up))
        c = self.connect()
        self.assertTrue(self.hello(c, id="inst-aaaa")["replaced"])
        self.assertEqual(a.recv_json(), {"type": "replaced"})
        self.assertTrue(wait_for(lambda: len(self.b.clients) == 1))
        self.assertTrue(self.b.up)

    def test_different_installs_coexist(self):
        a, c = self.connect(), self.connect()
        self.hello(a, id="inst-aaaa")
        self.hello(c, id="inst-bbbb")
        self.assertTrue(wait_for(lambda: len(self.b.clients) == 2))

    def test_replace_fails_pending_of_old_immediately(self):
        a = self.connect()
        self.hello(a, id="inst-aaaa")
        self.assertTrue(wait_for(lambda: self.b.up))
        got = []
        t0 = time.time()
        t = threading.Thread(target=lambda: got.append(self._try("click")))
        t.start()
        a.recv_json()
        c = self.connect()
        self.hello(c, id="inst-aaaa")
        t.join(3)
        self.assertLess(time.time() - t0, 2)
        self.assertEqual(got[0].code, "replaced")
        self.assertTrue(got[0].retryable)

    def _try(self, op):
        try:
            return self.b.call(op, timeout=10)
        except nb.BridgeError as e:
            return e


class Pending(Base):
    def test_disconnect_fails_call_at_once(self):
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        got = []

        def run():
            try:
                self.b.call("click", timeout=30)
            except nb.BridgeError as e:
                got.append(e)
        t0 = time.time()
        t = threading.Thread(target=run)
        t.start()
        w.recv_json()
        w.close()
        t.join(5)
        self.assertLess(time.time() - t0, 3)
        self.assertEqual(got[0].code, "disconnected")
        self.assertTrue(got[0].retryable)
        self.assertIsInstance(got[0], RuntimeError)

    def test_read_op_retries_on_new_connection(self):
        a = self.connect()
        self.hello(a, id="inst-aaaa")
        self.assertTrue(wait_for(lambda: self.b.up))
        got = []
        t = threading.Thread(target=lambda: got.append(self.b.call("state", timeout=10)))
        t.start()
        a.recv_json()
        c = self.connect()
        self.hello(c, id="inst-aaaa")  # replaces a; the pending state call is retried here
        req = c.recv_json()
        c.send_json({"id": req["id"], "ok": True, "data": "again"})
        t.join(5)
        self.assertEqual(got, ["again"])

    def test_timeout_is_timeouterror_too(self):
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        with self.assertRaises(TimeoutError) as e:
            self.b.call("scroll", timeout=0.1)
        self.assertIsInstance(e.exception, nb.BridgeError)
        self.assertEqual(e.exception.code, "timeout")
        self.assertEqual(str(e.exception), "the browser did not answer scroll")
        self.assertEqual(self.b.waiting, {})
        w.close()

    def test_not_connected_message(self):
        with self.assertRaises(RuntimeError) as e:
            self.b.call("state")
        self.assertEqual(str(e.exception), "the browser extension is not connected")
        self.assertEqual(e.exception.code, "not_connected")
        self.assertTrue(e.exception.hint)

    def test_reconnect_grace(self):
        self.b.connect_grace = 2
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        w.close()
        self.assertTrue(wait_for(lambda: not self.b.up))
        got = []
        t = threading.Thread(target=lambda: got.append(self.b.call("tabs", timeout=3)))
        t.start()
        time.sleep(0.2)
        c = self.connect()
        req = c.recv_json()
        c.send_json({"id": req["id"], "ok": True, "data": "back"})
        t.join(5)
        self.assertEqual(got, ["back"])


class Errors(Base):
    def ask(self, reply):
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        t = self.serve_one(w, lambda r: {"id": r["id"], **reply})
        with self.assertRaises(nb.BridgeError) as e:
            self.b.call("click", timeout=3, n=1)
        t.join(2)
        return e.exception

    def test_v1_string_error_keeps_text(self):
        e = self.ask({"ok": False, "error": "element 4 is gone"})
        self.assertEqual(str(e), "element 4 is gone")
        self.assertEqual(e.code, "internal")

    def test_v2_error_object(self):
        e = self.ask({"ok": False, "error": {"code": "stale_snapshot", "message": "page changed", "hint": "reread",
                                              "retryable": True}})
        self.assertEqual((e.code, e.message, e.hint, e.retryable), ("stale_snapshot", "page changed", "reread", True))
        self.assertEqual(e.to_dict()["op"], "click")

    def test_restricted_page_guess(self):
        e = self.ask({"ok": False, "error": "Cannot access a chrome:// URL"})
        self.assertEqual(e.code, "restricted_page")
        self.assertIn("chrome://", e.hint)
        self.assertFalse(e.retryable)

    def test_guess_table(self):
        for msg, code in (("No tab with id 5", "no_tab"), ("timed out", "timeout"), ("frame was removed", "frame_gone"),
                          ("stale element", "stale_ref"), ("weird", "internal")):
            self.assertEqual(nb.classify(msg).code, code, msg)

    def test_missing_error(self):
        e = self.ask({"ok": False})
        self.assertEqual(str(e), "click failed")

    def test_error_object_without_code(self):
        self.assertEqual(nb.classify({"message": "no tab here"}).code, "no_tab")


class PortInUse(unittest.TestCase):
    def test_clear_message_and_recovery(self):
        port = free_port()
        hog = socket.socket()
        hog.bind(("127.0.0.1", port))
        hog.listen(1)
        events = []
        b = nb.Bridge(port, emit=lambda ev, d: events.append((ev, d)), bind_retry=0.1)
        try:
            self.assertIn("already in use", b.bind_error)
            ev = [d for e, d in events if e == "bridge"][0]
            self.assertEqual(ev["code"], "port_in_use")
            self.assertFalse(ev["connected"])
            self.assertEqual(len([1 for e, d in events if e == "bridge"]), 1)  # said once, not every retry
            time.sleep(0.4)
            self.assertEqual(len([1 for e, d in events if e == "bridge"]), 1)
            hog.close()
            self.assertTrue(wait_for(lambda: b.bind_error is None, 3))
            w = WS(port)
            self.assertEqual(w.status, 101)
            w.close()
        finally:
            b.close()
            hog.close()


class Misc(Base):
    def test_json_safe_request(self):
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        seen = []
        t = self.serve_one(w, lambda r: (seen.append(r), {"id": r["id"], "ok": True, "data": 1})[1])
        self.b.call("type", n=1, text="a\ud800b", extra={1, 2}, f=float("nan"), blob=b"ab", obj=object)
        t.join(2)
        self.assertEqual(seen[0]["f"], None)
        self.assertEqual(seen[0]["blob"], "YWI=")
        self.assertEqual(sorted(seen[0]["extra"]), [1, 2])

    def test_safe_dumps(self):
        self.assertEqual(nb.safe_dumps({"a": float("inf")}), '{"a": null}')
        self.assertEqual(nb.safe_dumps({1: (1, 2)}), '{"1": [1, 2]}')
        self.assertTrue(nb.safe_dumps(object()).startswith('"<object'))

    def test_emit_is_json_safe_and_survives_errors(self):
        def boom(ev, d):
            raise ValueError("x")
        b = nb.Bridge(0, emit=boom, connect_grace=0)
        try:
            w = WS(b.port)
            self.assertEqual(w.status, 101)
            self.assertTrue(wait_for(lambda: b.up))
            w.close()
        finally:
            b.close()

    def test_latency_logged_and_stats(self):
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        for _ in range(2):
            t = self.serve_one(w, lambda r: {"id": r["id"], "ok": True, "data": 1})
            self.b.call("scroll", timeout=3, dy=5)
            t.join(2)
        ops = [json.loads(l)["data"] for l in self.logs if '"bridge_op"' in l]
        self.assertEqual(len(ops), 2)
        self.assertEqual(ops[0]["op"], "scroll")
        self.assertEqual(ops[0]["code"], "ok")
        self.assertNotIn("dy", ops[0])
        s = self.b.stats()["scroll"]
        self.assertEqual(s["n"], 2)
        self.assertGreaterEqual(s["max_ms"], s["avg_ms"])

    def test_state_uses_page_cache(self):
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        sinces = []

        def serve():
            for i in range(2):
                r = w.recv_json()
                sinces.append(r.get("since"))
                page = {"key": "k1", "els": [1]} if i == 0 else {"unchanged": True, "key": "k1"}
                w.send_json({"id": r["id"], "ok": True, "data": {"url": "u", "page": page}})
        th = threading.Thread(target=serve, daemon=True)
        th.start()
        a = self.b.state(max=50)
        b = self.b.state(max=50)
        th.join(3)
        self.assertEqual(sinces, [None, "k1"])
        self.assertEqual(a["page"], b["page"])
        self.assertEqual(self.b.pages.hits, 1)

    def test_events_and_loop_callbacks(self):
        got = []
        self.b.on_event = lambda m, i: got.append(("event", m["name"]))
        self.b.on_loop = lambda m: got.append(("loop", m["loop"]))
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        w.send_json({"type": "event", "name": "status", "data": {"focus": True, "windows": 4}})
        w.send_json({"loop": "L1", "ended": True})
        self.assertTrue(wait_for(lambda: len(got) == 2))
        self.assertEqual(self.b.clients[self.b.sock]["windows"], 4)

    def test_wait_focus(self):
        w = self.connect()
        self.assertTrue(wait_for(lambda: self.b.up))
        t0 = time.time()
        threading.Timer(0.1, lambda: w.send_json({"focus": True})).start()
        self.assertTrue(self.b.wait_focus(t0, 2))
        self.assertFalse(self.b.wait_focus(time.time() + 5, 0.05))

    def test_connection_cap(self):
        self.b.max_conns = 2
        a, c = self.connect(), self.connect()
        self.assertTrue(wait_for(lambda: len(self.b.clients) == 2))
        self.assertEqual(self.connect().status, 503)

    def test_many_clients_no_race(self):
        ws = [self.connect() for _ in range(8)]
        self.assertTrue(wait_for(lambda: len(self.b.clients) == 8))
        for w in ws:
            w.close()
        self.assertTrue(wait_for(lambda: not self.b.clients))
        self.assertFalse(self.b.up)
        self.assertEqual(self.events.count(("bridge", {"connected": True})), 1 + 0 * len(ws))

    def test_token_file_roundtrip(self):
        import tempfile
        p = os.path.join(tempfile.mkdtemp(), "sub", "tok")
        t = nb.new_token()
        nb.save_token(t, p)
        self.assertEqual(nb.load_token(p), t)
        assert_mode(self, p, 0o600)
        self.assertIsNone(nb.load_token(p + "x"))


class DaemonImport(unittest.TestCase):
    def test_nimbusd_bridge_is_subclass(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "nimbusd.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("class Bridge(nimbus_bridge.Bridge):", src)
        self.assertNotIn("def _frame(", src)



class LogSpam(unittest.TestCase):
    def test_repeated_reconnect_lines_are_rate_limited(self):
        logs = []
        b = nb.Bridge(0, log=logs.append, token="t")
        for _ in range(50):
            b._log("bridge_close", {"why": "closed", "id": "x"})
        self.assertEqual(len(logs), 1)  # one line, 49 suppressed
        b._log("bridge_close", {"why": "timeout", "id": "x"})  # a different state: logged
        self.assertEqual(len(logs), 2)
        b._log_state["bridge_close"]["at"] -= 61  # a minute later: one summary with the count
        b._log("bridge_close", {"why": "timeout", "id": "x"})
        self.assertEqual(len(logs), 3)
        self.assertIn("more in the last minute", logs[2])
        b._log("bridge_op", {"op": "x", "ms": 1, "code": "ok"})  # other events are never limited
        b._log("bridge_op", {"op": "x", "ms": 1, "code": "ok"})
        self.assertEqual(len(logs), 5)

if __name__ == "__main__":
    unittest.main()
