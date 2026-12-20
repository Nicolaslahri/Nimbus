"""Exercise the actual socket reader without installing Premiere or binding a port."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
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


def _write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class FakePanel:
    """A WebSocket server speaking just what the Nimbus panel speaks: bearer token, ping, evalCommand."""

    def __init__(self, address="127.0.0.1", token="t" * 40, delay=0.0):
        self.token, self.delay = token, delay
        self.seen = []        # headers of each connection, lowercased
        self.calls = []       # (action, params)
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((address, 0))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        self.stop = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.stop.set()
        try:
            self.srv.close()
        except OSError:
            pass

    def _accept(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, c):
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = c.recv(4096)
                if not chunk:
                    return
                head += chunk
            lines = head.decode().split("\r\n")
            headers = {k.strip().lower(): v.strip() for k, v in (ln.split(":", 1) for ln in lines[1:] if ":" in ln)}
            self.seen.append(headers)
            if headers.get("authorization") != "Bearer " + self.token:
                c.sendall(b"HTTP/1.1 401 Unauthorized\r\n\r\n")
                return
            accept = base64.b64encode(hashlib.sha1(headers["sec-websocket-key"].encode() + GUID).digest())
            c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            while True:
                msg = self._frame(c)
                if msg is None:
                    return
                self.calls.append((msg["action"], msg["params"]))
                if self.delay:
                    threading.Event().wait(self.delay)
                result = {"pong": True} if msg["action"] == "ping" else {"fn": msg["params"].get("function_name")}
                body = json.dumps({"requestId": msg["requestId"], "success": True, "result": result}).encode()
                c.sendall(bytes([0x81, len(body)]) + body if len(body) < 126 else
                          bytes([0x81, 126]) + struct.pack(">H", len(body)) + body)
        except OSError:
            pass
        finally:
            c.close()

    @staticmethod
    def _frame(c):
        def need(n):
            data = b""
            while len(data) < n:
                chunk = c.recv(n - len(data))
                if not chunk:
                    raise OSError("closed")
                data += chunk
            return data
        try:
            b1, b2 = need(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", need(2))[0]
            mask = need(4)
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(need(n)))
        except OSError:
            return None
        if b1 & 0x0F == 0x8:
            return None
        return json.loads(data)


class Overrides(unittest.TestCase):
    """HOST/PORT really steer the socket, the Host header and the error text."""

    def setUp(self):
        self.panel = FakePanel()
        self.addCleanup(self.panel.close)
        for name, value in (("HOST", "127.0.0.1"), ("PORT", self.panel.port)):
            p = patch.object(premiere, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(premiere, "token", return_value=self.panel.token)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(premiere.reload_config)
        premiere._conn["ws"] = None
        self.addCleanup(lambda: premiere._conn.update(ws=None))

    def test_call_and_ping_reach_the_fake_panel(self):
        self.assertEqual(premiere.call("nimbusTimeline"), {"fn": "nimbusTimeline"})
        self.assertTrue(premiere.ping())
        self.assertGreater(premiere.ping_ms(), 0)
        self.assertEqual(self.panel.seen[0]["host"], f"127.0.0.1:{self.panel.port}")
        self.assertEqual(premiere.last_call["fn"], "ping")

    def test_second_loopback_alias_is_used_in_connect_and_host_header(self):
        try:
            other = FakePanel("127.0.0.2")
        except OSError:
            self.skipTest("127.0.0.2 is not available here")
        self.addCleanup(other.close)
        with patch.object(premiere, "HOST", "127.0.0.2"), patch.object(premiere, "PORT", other.port):
            premiere._conn["ws"] = None
            self.assertEqual(premiere.call("getProjectState"), {"fn": "getProjectState"})
        self.assertEqual(other.seen[0]["host"], f"127.0.0.2:{other.port}")
        self.assertEqual(self.panel.seen, [])  # nothing leaked to the default address

    def test_wrong_token_is_reported_not_retried(self):
        with patch.object(premiere, "token", return_value="x" * 40):
            with self.assertRaisesRegex(premiere.PremiereError, "refused Nimbus's token"):
                premiere.call("nimbusTimeline")
        self.assertEqual(len(self.panel.seen), 1)

    def test_remote_down_error_names_host_and_port(self):
        premiere._conn["ws"] = None
        with patch.object(premiere, "HOST", "192.168.7.7"), patch.object(premiere, "PORT", 9811), \
             patch.object(socket, "create_connection", side_effect=ConnectionRefusedError("no")):
            with self.assertRaisesRegex(premiere.PremiereError, r"Premiere panel at 192\.168\.7\.7:9811 did not answer"):
                premiere.call("nimbusTimeline")

    def test_remote_token_rejection_says_to_copy_the_token(self):
        class Sock:
            def __init__(self): self.data = b"HTTP/1.1 401 Unauthorized\r\n\r\n"
            def sendall(self, b): pass
            def setsockopt(self, *a): pass
            def recv(self, n): out, self.data = self.data, b""; return out
            def close(self): pass
        with patch.object(premiere, "HOST", "10.1.2.3"), patch.object(socket, "create_connection", return_value=Sock()):
            with self.assertRaisesRegex(PermissionError, r"10\.1\.2\.3:9811.*copy the token file"):
                premiere._WS(9811, "tok", 1)

    def test_remote_state_and_install_do_not_look_at_this_machine(self):
        with patch.object(premiere, "HOST", "100.64.0.5"), patch.object(premiere, "ping", return_value=False):
            st = premiere.state()
            self.assertEqual(st["premiere_note"], "Premiere panel at 100.64.0.5:%d did not answer" % premiere.PORT)
            self.assertFalse(st["premiere_connected"])
            self.assertTrue(st["premiere"])
            self.assertEqual(premiere.app_path(), "")
            self.assertFalse(premiere.premiere_running())
            self.assertIn("100.64.0.5", premiere.install())
            self.assertIn("not on this machine", premiere.install())
        with patch.object(premiere, "HOST", "100.64.0.5"), patch.object(premiere, "ping", return_value=True):
            self.assertTrue(premiere.state()["premiere_connected"])

    def test_latency_observers_see_every_call(self):
        seen = []
        probe = lambda name, secs, ok: seen.append((name, ok))  # noqa: E731
        premiere.ON_CALL.append(probe)
        self.addCleanup(premiere.ON_CALL.remove, probe)
        premiere.call("nimbusTimeline")
        premiere.ping()
        self.assertEqual(seen[-2:], [("nimbusTimeline", True), ("ping", True)])


class ConfigPrecedence(unittest.TestCase):
    CFG = {"host": "10.0.0.9", "port": 9900, "paths": [["/mnt/DriveD/", "D:\\"], ["bad"], [1, 2], ["", "x"]]}

    def test_default(self):
        self.assertEqual(premiere.resolve_config({}, {})[:2], ("127.0.0.1", 9811))

    def test_file_beats_default(self):
        host, port, pairs = premiere.resolve_config({}, self.CFG)
        self.assertEqual((host, port), ("10.0.0.9", 9900))
        self.assertEqual(pairs[0], ("/mnt/DriveD/", "D:\\"))

    def test_env_beats_file(self):
        host, port, _ = premiere.resolve_config({"NIMBUS_PREMIERE_HOST": "laptop", "NIMBUS_PREMIERE_PORT": "9911"}, self.CFG)
        self.assertEqual((host, port), ("laptop", 9911))

    def test_blank_or_bad_values_fall_through(self):
        host, port, _ = premiere.resolve_config({"NIMBUS_PREMIERE_HOST": "  ", "NIMBUS_PREMIERE_PORT": "99999"}, self.CFG)
        self.assertEqual((host, port), ("10.0.0.9", 9900))
        self.assertEqual(premiere.resolve_config({}, {"port": "nope"})[1], 9811)

    def test_load_config_reads_the_file_and_survives_garbage(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "premiere.json")
            with patch.object(premiere, "CONFIG_PATH", path):
                self.assertEqual(premiere.load_config(), {})
                _write(path, "{broken")
                self.assertEqual(premiere.load_config(), {})
                _write(path, "[1]")
                self.assertEqual(premiere.load_config(), {})
                _write(path, json.dumps({"host": "h", "port": 9812}))
                self.assertEqual(premiere.load_config()["host"], "h")
                with patch.dict(os.environ, {"NIMBUS_PREMIERE_HOST": "", "NIMBUS_PREMIERE_PORT": ""}):
                    self.assertEqual(premiere.reload_config(), ("h", 9812))
            premiere.reload_config()

    def test_is_remote(self):
        for h in ("127.0.0.1", "127.0.0.2", "localhost", "::1", "[::1]", ""):
            self.assertFalse(premiere.is_remote(h), h)
        for h in ("192.168.0.9", "100.101.102.103", "laptop.tailnet.ts.net", "0.0.0.0"):
            self.assertTrue(premiere.is_remote(h), h)


class MapPath(unittest.TestCase):
    def setUp(self):
        for name, value in (("HOST", "192.168.0.50"),
                            ("PATHS", [("/mnt/DriveD/", "D:\\"), ("/mnt/DriveD/Projects/", "P:\\"), ("/home/n/", "C:\\Users\\n\\")])):
            p = patch.object(premiere, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_longest_prefix_wins_and_separators_follow_the_target(self):
        self.assertEqual(premiere.map_path("/mnt/DriveD/Footage/a b.mp4"), "D:\\Footage\\a b.mp4")
        self.assertEqual(premiere.map_path("/mnt/DriveD/Projects/x/y.mov"), "P:\\x\\y.mov")
        self.assertEqual(premiere.map_path("/home/n/luts/k.cube"), "C:\\Users\\n\\luts\\k.cube")

    def test_no_pair_means_an_error_not_a_guess(self):
        with self.assertRaisesRegex(premiere.PremiereError, "cannot see /srv/x.mp4.*paths"):
            premiere.map_path("/srv/x.mp4")

    def test_local_premiere_never_changes_a_path(self):
        with patch.object(premiere, "HOST", "127.0.0.1"):
            self.assertEqual(premiere.map_path("/srv/x.mp4"), "/srv/x.mp4")
            self.assertEqual(premiere.map_path(""), "")

    def test_unmap_reverses_and_blanks_unknown_paths(self):
        self.assertEqual(premiere.unmap_path("D:\\Footage\\a.mp4"), "/mnt/DriveD/Footage/a.mp4")
        self.assertEqual(premiere.unmap_path("Z:\\nowhere.mp4"), "")
        self.assertEqual(premiere.unmap_path("d:\\footage\\a.mp4"), "/mnt/DriveD/footage/a.mp4")

    def test_apply_grade_maps_the_lut_path(self):
        clip = {"trackIndex": 0, "index": 1, "mediaPath": "D:\\a.mp4", "trackType": "video"}
        sent = []
        with patch.object(premiere, "selected_video", return_value=clip), \
             patch.object(premiere, "call", side_effect=lambda fn, args=None, **k: sent.append((fn, args))):
            premiere.apply_grade(clip, "/mnt/DriveD/luts/k.cube")
        self.assertEqual(sent[0][1]["lutPath"], "D:\\luts\\k.cube")


class PanelHost(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_panel_bind_and_token_rules(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        r = subprocess.run(["node", os.path.join(root, "tests", "premiere_panel_host.cjs")], cwd=root,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class SmokeCheck(unittest.TestCase):
    """tools/smoke_checks/pr_bridge.py runs its reporting checks against the fake panel (the rest needs real Premiere)."""

    def test_where_ping_and_evaluate_report_host_and_percentiles(self):
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "smoke_checks", "pr_bridge.py")
        spec = importlib.util.spec_from_file_location("pr_bridge_smoke", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.APP, "premiere")
        self.assertTrue(all(len(c) == 3 and callable(c[1]) for c in mod.CHECKS))
        panel = FakePanel()
        self.addCleanup(panel.close)
        self.addCleanup(lambda: premiere._conn.update(ws=None))
        with patch.object(premiere, "HOST", "127.0.0.1"), patch.object(premiere, "PORT", panel.port), \
             patch.object(premiere, "token", return_value=panel.token):
            premiere._conn["ws"] = None
            call = lambda fn, args=None, timeout=30: premiere.call(fn, args, timeout)  # noqa: E731
            out = dict((n, f) for n, f, _ in mod.CHECKS)
            self.assertIn(f"host 127.0.0.1 port {panel.port}", out["bridge where"](call))
            self.assertRegex(out["bridge ping x100"](call), r"p50 .* ms, p95 .* ms, max .* ms over 100")
            self.assertRegex(out["bridge evaluate x100"](call), r"over 100")
            self.assertIn("count 100", out["bridge stats"](call))
            self.assertEqual(out["bridge remote path map"](call)[0], "skip")


if __name__ == "__main__":
    unittest.main()
