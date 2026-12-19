"""The real gateway on 127.0.0.1 (random port) with the real auth, registry, approvals and bridge behind it (fakes.Stack).

Covers: off by default, signed HTTP, tickets and the WebSocket handshake, fan-out and resume, revoke closing sockets,
Host/Origin checks, body caps, static file safety, pairing routes, rate limits, and the confirm/review round trip.
No real window, no listener beyond loopback.
"""
import json
import os
import socket
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakes  # noqa: E402
from fakes import DeviceKey, Stack, WSClient, http_call, jbody, until  # noqa: E402

from phone import auth, gateway, pairing  # noqa: E402


class OffByDefault(unittest.TestCase):
    def test_start_without_enable_does_nothing(self):
        class Api:
            config = {}
        self.assertIsNone(gateway.start(Api(), None, auth=object()))
        self.assertIsNone(gateway.start(Api(), {"enabled": False}, auth=object()))
        self.assertIsNone(gateway.start(Api(), {"port": 0}, auth=object()))
        self.assertIsNone(gateway.current())

    def test_default_config_is_closed(self):
        c = gateway.merge_config({})
        self.assertFalse(c["enabled"])
        self.assertFalse(c["allow_lan"])
        self.assertFalse(c["allow_http"])

    def test_refuses_to_run_without_an_auth_backend(self):
        with self.assertRaises(ValueError):
            gateway.Gateway(object(), None, {"enabled": True})

    def test_config_section_comes_from_daemon_config(self):
        class Api:
            config = {"phone": {"enabled": False}}
        self.assertIsNone(gateway.start(Api(), auth=object()))

    def test_string_false_does_not_enable(self):
        """A hand-edited "enabled": "false" must not start a network listener: only the literal true does."""
        class Api:
            config = {}
        gw = gateway.start(Api(), {"enabled": "false", "port": 0, "tls": "off"}, auth=object(),
                           binds=[("127.0.0.1", "local")])
        try:
            self.assertIsNone(gw)
        finally:
            gateway.stop()


class SignedHttp(unittest.TestCase):
    def setUp(self):
        self.s = Stack()
        self.k = self.s.pair_device("Pixel")

    def tearDown(self):
        self.s.close()

    def test_listens_on_loopback_only(self):
        self.assertEqual([l["ip"] for l in self.s.gateway.listeners], ["127.0.0.1"])
        for srv in self.s.gateway.servers:
            self.assertEqual(srv.server_address[0], "127.0.0.1")

    def test_unsigned_api_is_401_without_a_reason(self):
        st, _, body = http_call(self.s.port, "GET", "/api/ping")
        self.assertEqual(st, 401)
        self.assertEqual(jbody(body), {"error": "unauthorized"})

    def test_signed_ping_ok(self):
        st, _, body = self.s.call(self.k, "GET", "/api/ping")
        self.assertEqual(st, 200)
        self.assertTrue(jbody(body)["ok"])

    def test_every_failure_looks_the_same(self):
        """No oracle: a wrong key, an unknown device and a stale timestamp all get the identical 401 body."""
        thief = DeviceKey("thief")
        thief.device_id = self.k.device_id
        ghost = DeviceKey("ghost")
        ghost.device_id = "0" * 32
        bodies = set()
        for key, kw in ((thief, {}), (ghost, {}), (self.k, {"ts_ms": int(time.time() * 1000) - 600_000})):
            st, _, body = self.s.call(key, "GET", "/api/ping", **kw)
            self.assertEqual(st, 401)
            bodies.add(body)
        self.assertEqual(len(bodies), 1)

    def test_replayed_request_is_refused(self):
        h = {"Authorization": self.k.auth_header("GET", "/api/ping")}
        self.assertEqual(http_call(self.s.port, "GET", "/api/ping", headers=h)[0], 200)
        self.assertEqual(http_call(self.s.port, "GET", "/api/ping", headers=h)[0], 401)

    def test_body_is_covered_by_the_signature(self):
        body = b'{"a":1}'
        h = {"Authorization": self.k.auth_header("POST", "/api/echo", body)}
        self.assertEqual(http_call(self.s.port, "POST", "/api/echo", body=b'{"a":2}', headers=h)[0], 401)
        h = {"Authorization": self.k.auth_header("POST", "/api/echo", body)}
        st, _, out = http_call(self.s.port, "POST", "/api/echo", body=body, headers=h)
        self.assertEqual((st, jbody(out)["len"]), (200, len(body)))

    def test_query_string_is_covered_by_the_signature(self):
        h = {"Authorization": self.k.auth_header("GET", "/api/ping?x=1")}
        self.assertEqual(http_call(self.s.port, "GET", "/api/ping?x=2", headers=h)[0], 401)

    def test_revoked_device_is_locked_out_at_once(self):
        self.assertEqual(self.s.call(self.k, "GET", "/api/ping")[0], 200)
        self.s.registry.revoke(self.k.device_id)
        self.assertEqual(self.s.call(self.k, "GET", "/api/ping")[0], 401)

    def test_devices_list_hides_keys(self):
        st, _, body = self.s.call(self.k, "GET", "/api/devices")
        self.assertEqual(st, 200)
        d = jbody(body)["devices"][0]
        self.assertTrue(d["this"])
        for secret in ("pub", "public_key", "key", "secret", "pub_raw"):
            self.assertNotIn(secret, d)

    def test_unknown_api_route_is_404_after_auth(self):
        self.assertEqual(self.s.call(self.k, "GET", "/api/nothing-here")[0], 404)
        self.assertEqual(http_call(self.s.port, "GET", "/api/nothing-here")[0], 401)

    def test_daemon_api_only_sees_authenticated_calls(self):
        http_call(self.s.port, "POST", "/api/echo", body=b"x")
        self.assertEqual(self.s.api.api_calls, [])
        self.s.call(self.k, "POST", "/api/echo", body=b"x")
        self.assertEqual(self.s.api.api_calls, [(self.k.device_id, "POST", "/api/echo")])


class HostAndOrigin(unittest.TestCase):
    def setUp(self):
        self.s = Stack()
        self.k = self.s.pair_device()

    def tearDown(self):
        self.s.close()

    def test_dns_rebinding_host_is_refused(self):
        for host in ("evil.example.com", "evil.example.com:80", "127.0.0.1.evil.com", ""):
            st, _, _ = http_call(self.s.port, "GET", "/", headers={"Host": host})
            self.assertEqual(st, 400, host)

    def test_good_hosts(self):
        for host in (f"127.0.0.1:{self.s.port}", f"localhost:{self.s.port}", "127.0.0.1"):
            self.assertEqual(http_call(self.s.port, "GET", "/", headers={"Host": host})[0], 200, host)

    def test_cross_origin_api_call_is_refused_even_when_signed(self):
        h = {"Authorization": self.k.auth_header("GET", "/api/ping"), "Origin": "https://evil.example"}
        self.assertEqual(http_call(self.s.port, "GET", "/api/ping", headers=h)[0], 403)

    def test_same_origin_ok(self):
        h = {"Authorization": self.k.auth_header("GET", "/api/ping"), "Origin": f"http://127.0.0.1:{self.s.port}"}
        self.assertEqual(http_call(self.s.port, "GET", "/api/ping", headers=h, host="127.0.0.1")[0], 200)

    def test_no_cors_preflight(self):
        st, hdrs, _ = http_call(self.s.port, "OPTIONS", "/api/ping", headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 405)
        self.assertNotIn("access-control-allow-origin", hdrs)

    def test_ws_upgrade_from_foreign_origin_refused(self):
        st, _, body = self.s.call(self.k, "POST", "/api/ws-ticket", body=b"{}")
        t = jbody(body)["ticket"]
        ws = WSClient(self.s.port, f"/ws?ticket={t}", headers={"Origin": "https://evil.example"})
        self.assertEqual(ws.status, 403)

    def test_non_private_client_addresses_are_refused(self):
        from phone.transport import is_local_client
        for ip in ("8.8.8.8", "1.1.1.1", "::ffff:8.8.8.8", "2001:4860:4860::8888", "", "garbage", "0.0.0.0"):
            self.assertFalse(is_local_client(ip), ip)
        for ip in ("127.0.0.1", "192.168.0.5", "10.1.2.3", "100.101.102.103", "172.16.0.1", "::1"):
            self.assertTrue(is_local_client(ip), ip)


class StaticAndLimits(unittest.TestCase):
    def setUp(self):
        self.s = Stack()

    def tearDown(self):
        self.s.close()

    def test_shell_is_public_and_hardened(self):
        st, h, body = http_call(self.s.port, "GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(b"shell", body)
        self.assertIn("default-src 'self'", h["content-security-policy"])
        self.assertEqual(h["x-content-type-options"], "nosniff")
        self.assertEqual(h["x-frame-options"], "DENY")
        self.assertEqual(h["referrer-policy"], "no-referrer")
        self.assertEqual(h["cache-control"], "no-cache")

    def test_app_routes_serve_the_shell(self):
        st, _, body = http_call(self.s.port, "GET", "/settings")
        self.assertEqual(st, 200)
        self.assertIn(b"shell", body)

    def test_path_traversal_and_hidden_files_blocked(self):
        secret = os.path.join(self.s.tmp, "secret")
        self.assertTrue(os.path.exists(secret))
        for p in ("/../secret", "/%2e%2e/secret", "/..%2fsecret", "/static/../../secret", "//etc/passwd", "/.env",
                  "/..\\secret", "/app.js/../../secret", "/%00", "/a/%2e%2e/%2e%2e/secret"):
            st, _, body = http_call(self.s.port, "GET", p)
            self.assertNotEqual(body[:1], b"\x00", p)
            self.assertNotIn(open(secret, "rb").read(), body, p)
            self.assertIn(st, (200, 400, 404), p)

    def test_unknown_extension_is_404(self):
        self.assertEqual(http_call(self.s.port, "GET", "/index.php")[0], 404)
        self.assertEqual(http_call(self.s.port, "GET", "/x.exe")[0], 404)

    def test_no_server_banner_leak(self):
        _, h, _ = http_call(self.s.port, "GET", "/")
        self.assertEqual(h["server"], "Nimbus")
        self.assertNotIn("python", json.dumps(h).lower())

    def test_post_to_static_is_404(self):
        self.assertEqual(http_call(self.s.port, "POST", "/", body=b"x")[0], 404)

    def test_oversized_body_refused_before_reading(self):
        k = self.s.pair_device()
        c = socket.create_connection(("127.0.0.1", self.s.port), timeout=3)
        c.sendall(b"POST /api/echo HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 99999999\r\n\r\n")
        self.assertIn(b" 413 ", c.recv(200))
        c.close()

    def test_post_without_length_and_chunked_refused(self):
        for head in (b"POST /api/echo HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
                     b"POST /api/echo HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"):
            c = socket.create_connection(("127.0.0.1", self.s.port), timeout=3)
            c.sendall(head)
            self.assertIn(b" 411 ", c.recv(200))
            c.close()

    def test_huge_url_and_bad_content_length(self):
        c = socket.create_connection(("127.0.0.1", self.s.port), timeout=3)
        c.sendall(b"GET /" + b"a" * 5000 + b" HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.assertRegex(c.recv(200), rb" (414|400|431) ")
        c.close()
        c = socket.create_connection(("127.0.0.1", self.s.port), timeout=3)
        c.sendall(b"POST /api/echo HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: -5\r\n\r\n")
        self.assertIn(b" 400 ", c.recv(200))
        c.close()

    def test_larger_cap_only_for_share_and_audio(self):
        self.assertGreater(self.s.gateway.api_limits["/api/share"], self.s.gateway.cfg["max_api_body"])
        self.assertGreater(self.s.gateway.api_limits["/api/audio"], self.s.gateway.cfg["max_api_body"])
        r = self.s.gateway.route("POST", "/api/anything")
        self.assertEqual(r.max_body, self.s.gateway.cfg["max_api_body"])

    def test_static_rate_limit(self):
        self.s.gateway.static_rl.limit = 5
        codes = [http_call(self.s.port, "GET", "/")[0] for _ in range(8)]
        self.assertEqual(codes[:5], [200] * 5)
        self.assertEqual(codes[5], 429)


class Lockouts(unittest.TestCase):
    def test_bad_signatures_lock_the_address_out(self):
        s = Stack()
        try:
            k = s.pair_device()
            thief = DeviceKey("t")
            thief.device_id = k.device_id
            codes = [s.call(thief, "GET", "/api/ping")[0] for _ in range(12)]
            self.assertEqual(codes[:8], [401] * 8)
            self.assertIn(429, codes[8:])
            st, h, _ = s.call(k, "GET", "/api/ping")  # the lockout is per address: the real phone waits too (fail closed)
            self.assertEqual(st, 429)
            self.assertIn("retry-after", h)
        finally:
            s.close()

    def test_per_ip_request_rate_limit(self):
        s = Stack()
        try:
            k = s.pair_device()
            s.gateway.ip_rl.limit = 5
            codes = [s.call(k, "GET", "/api/ping")[0] for _ in range(8)]
            self.assertEqual(codes[:5], [200] * 5)
            self.assertEqual(set(codes[5:]), {429})
        finally:
            s.close()

    def test_per_device_rate_limit(self):
        s = Stack()
        try:
            a, b = s.pair_device("a"), s.pair_device("b")
            s.gateway.dev_rl.limit = 3
            codes = [s.call(a, "GET", "/api/ping")[0] for _ in range(5)]
            self.assertEqual(codes[3:], [429, 429])
            self.assertEqual(s.call(b, "GET", "/api/ping")[0], 200)  # another device is unaffected
        finally:
            s.close()


class Pairing(unittest.TestCase):
    def setUp(self):
        self.s = Stack()

    def tearDown(self):
        self.s.close()

    def pair_post(self, body, path="/pair"):
        return http_call(self.s.port, "POST", path, json_body=body)

    def test_pairing_closed_by_default(self):
        k = DeviceKey("new")
        st, _, body = self.pair_post({"secret": "x" * 40, "pub": k.public_b64u, "name": "n", "proof": "p"})
        self.assertEqual(st, 403)
        self.assertEqual(jbody(body), {"error": "pairing_failed"})
        self.assertEqual(len(self.s.registry), 0)

    def test_full_pairing_needs_the_pc_to_approve(self):
        w = self.s.pairing.start()
        k = DeviceKey("Pixel 8")
        name = "Pixel 8"
        proof = k.sign(pairing.canonical_pair(w["secret"], name, k.public_b64u))
        st, _, body = self.pair_post({"secret": w["secret"], "pub": k.public_b64u, "name": name, "proof": proof})
        self.assertEqual(st, 200, body)
        r = jbody(body)
        self.assertEqual(len(self.s.registry), 0)   # nothing registered until the PC taps Approve
        st, _, body = self.pair_post({"request_id": r["request_id"], "poll_token": r["poll_token"]}, "/pair/status")
        self.assertEqual(jbody(body), {"state": "pending"})
        card = self.s.pairing.pending()[0]
        self.assertEqual(card["name"], "Pixel 8")
        self.assertEqual(card["fingerprint"], auth.short_fingerprint(k.public_raw))
        rec = self.s.pairing.approve(card["request_id"])
        k.device_id = rec["id"]
        st, _, body = self.pair_post({"request_id": r["request_id"], "poll_token": r["poll_token"]}, "/pair/status")
        self.assertEqual(jbody(body)["state"], "approved")
        self.assertEqual(self.s.call(k, "GET", "/api/ping")[0], 200)

    def test_secret_is_single_use(self):
        w = self.s.pairing.start()
        k1, k2 = DeviceKey("one"), DeviceKey("two")
        for k, want in ((k1, 200), (k2, 403)):
            proof = k.sign(pairing.canonical_pair(w["secret"], k.name, k.public_b64u))
            st, _, _ = self.pair_post({"secret": w["secret"], "pub": k.public_b64u, "name": k.name, "proof": proof})
            self.assertEqual(st, want, k.name)

    def test_wrong_secret_attempts_do_not_close_the_window(self):
        w = self.s.pairing.start()
        k = DeviceKey("n")
        for _ in range(pairing.MAX_BAD_ATTEMPTS):
            self.pair_post({"secret": "w" * 43, "pub": k.public_b64u, "name": "n", "proof": "p"})
        self.assertTrue(self.s.pairing.is_open())               # a stranger cannot kill the owner's QR
        proof = k.sign(pairing.canonical_pair(w["secret"], "n", k.public_b64u))
        st, _, _ = self.pair_post({"secret": w["secret"], "pub": k.public_b64u, "name": "n", "proof": proof})
        self.assertEqual(st, 403)                               # the guessing address itself is ignored from now on

    def test_proof_of_key_possession_required(self):
        w = self.s.pairing.start()
        k, other = DeviceKey("n"), DeviceKey("o")
        proof = other.sign(pairing.canonical_pair(w["secret"], "n", k.public_b64u))  # signed with someone else's key
        st, _, body = self.pair_post({"secret": w["secret"], "pub": k.public_b64u, "name": "n", "proof": proof})
        self.assertEqual(st, 403)
        self.assertEqual(jbody(body), {"error": "bad_proof"})

    def test_gateway_locks_an_address_that_keeps_failing(self):
        k = DeviceKey("n")
        codes = [self.pair_post({"secret": "w" * 43, "pub": k.public_b64u, "name": "n", "proof": "p"})[0] for _ in range(14)]
        self.assertIn(429, codes)

    def test_garbage_bodies(self):
        for raw in (b"not json", b"[1,2]", b'"s"', b"\xff\xfe", b"{" * 5000):
            st, _, _ = http_call(self.s.port, "POST", "/pair", body=raw)
            self.assertIn(st, (400, 403, 413, 429), raw[:10])

    def test_pair_body_cap(self):
        c = socket.create_connection(("127.0.0.1", self.s.port), timeout=3)
        c.sendall(b"POST /pair HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 100000\r\n\r\n")
        self.assertIn(b" 413 ", c.recv(200))
        c.close()


class WebSocketFlow(unittest.TestCase):
    def setUp(self):
        self.s = Stack(cfg={"ws_rate": 20, "max_ws_per_device": 2})
        self.k = self.s.pair_device("Pixel")

    def tearDown(self):
        self.s.close()

    def test_handshake_hello_and_snapshot(self):
        ws, h = self.s.hello(self.k)
        self.assertEqual((h["t"], h["device"], h["proto"]), ("hello", self.k.device_id, 1))
        self.assertEqual(h["mode"], "snapshot")
        first = ws.drain(0.3)
        self.assertEqual(first[0]["t"], "state")
        self.assertTrue(first[0]["snapshot"])
        ws.close()

    def test_ticket_is_single_use(self):
        _, _, body = self.s.call(self.k, "POST", "/api/ws-ticket", body=b"{}")
        t = jbody(body)["ticket"]
        a = WSClient(self.s.port, f"/ws?ticket={t}")
        self.assertEqual(a.status, 101)
        b = WSClient(self.s.port, f"/ws?ticket={t}")
        self.assertEqual(b.status, 401)
        a.close()

    def test_no_ticket_or_junk_ticket(self):
        for q in ("", "?ticket=", "?ticket=abc.def", "?ticket=" + "A" * 600):
            self.assertEqual(WSClient(self.s.port, "/ws" + q).status, 401, q)

    def test_ws_needs_a_proper_upgrade(self):
        st, _, _ = http_call(self.s.port, "GET", "/ws?ticket=x")
        self.assertIn(st, (426, 401, 403))

    def test_bad_challenge_signature_closes_4401(self):
        ws, ch = self.s.open_ws(self.k, sign=False)
        other = DeviceKey("o")
        other.device_id = self.k.device_id
        ws.send_json({"t": "auth", "sig": other.sign(f"WS|{self.k.device_id}|{ch['nonce']}".encode())})
        op, data = ws.recv()
        self.assertEqual(op, 8)
        self.assertEqual(ws.close_code, 4401)

    def test_challenge_signed_for_another_nonce_fails(self):
        ws, ch = self.s.open_ws(self.k, sign=False)
        ws.send_json({"t": "auth", "sig": self.k.sign(f"WS|{self.k.device_id}|someone-elses-nonce".encode())})
        ws.recv()
        self.assertEqual(ws.close_code, 4401)

    def test_a_command_before_auth_is_not_executed(self):
        ws, ch = self.s.open_ws(self.k, sign=False)
        ws.send_json({"t": "task", "text": "delete everything"})
        ws.recv()
        self.assertEqual(ws.close_code, 4401)
        self.assertEqual(self.s.daemon.tasks, [])

    def test_failed_ws_auth_counts_toward_lockout(self):
        for _ in range(8):
            ws, _ = self.s.open_ws(self.k, sign=False)
            ws.send_json({"t": "auth", "sig": "AAAA"})
            ws.recv()
        _, _, body = self.s.call(self.k, "POST", "/api/ws-ticket", body=b"{}")
        st = http_call(self.s.port, "GET", "/api/ping")[0]
        self.assertEqual(st, 429)

    def test_live_events_fan_out_in_order(self):
        ws, _ = self.s.hello(self.k)
        ws.drain(0.3)
        for i in range(5):
            self.s.daemon.emit("say", f"m{i}")
        got = []
        until(lambda: got.extend(f for f in ws.drain(0.2) if f["t"] == "say") or len(got) >= 5)
        self.assertEqual([f["text"] for f in got], [f"m{i}" for i in range(5)])
        self.assertEqual([f["seq"] for f in got], sorted(f["seq"] for f in got))
        ws.close()

    def test_resume_replays_only_what_was_missed(self):
        self.s.daemon.emit("say", "old1")
        self.s.daemon.emit("say", "old2")
        head = self.s.bridge.ring.head
        self.s.daemon.emit("say", "new1")
        ws, h = self.s.hello(self.k, last_seq=head)
        self.assertEqual(h["mode"], "replay")
        texts = [f.get("text") for f in ws.drain(0.4) if f["t"] == "say"]
        self.assertEqual(texts, ["new1"])
        ws.close()

    def test_stale_resume_falls_back_to_snapshot(self):
        ws, h = self.s.hello(self.k, last_seq=10_000)
        self.assertEqual(h["mode"], "snapshot")
        ws.close()

    def test_commands_reach_the_daemon_with_source_phone(self):
        ws, _ = self.s.hello(self.k)
        ws.send_json({"t": "task", "text": "open gmail"})
        ack = ws.wait_for(lambda f: f["t"] == "ack")
        self.assertTrue(ack["ok"])
        self.assertEqual(self.s.daemon.tasks, [("open gmail", "phone", None)])
        ws.close()

    def test_unknown_and_malformed_frames_get_an_error_not_a_crash(self):
        ws, _ = self.s.hello(self.k)
        ws.send_json({"t": "format_disk"})
        self.assertEqual(ws.wait_for(lambda f: f["t"] == "error")["code"], "unknown_frame")
        ws._frame(1, b"{nope")
        self.assertEqual(ws.wait_for(lambda f: f["t"] == "error")["code"], "bad_frame")
        ws.send_json([1, 2, 3])
        self.assertEqual(ws.wait_for(lambda f: f["t"] == "error")["code"], "bad_frame")
        ws.send_json({"t": "binary", "data": "x"})   # the internal binary marker cannot be forged over text
        self.assertEqual(ws.wait_for(lambda f: f["t"] == "error")["code"], "unknown_frame")
        ws.send_json({"t": "ping", "n": 7})
        self.assertEqual(ws.wait_for(lambda f: f["t"] == "pong")["n"], 7)
        self.assertEqual(self.s.daemon.tasks, [])
        ws.close()

    def test_inbound_flood_is_rate_limited(self):
        ws, _ = self.s.hello(self.k)
        for _ in range(120):
            ws.send_json({"t": "ping"})
        errs = [f for f in ws.drain(1.0) if f.get("code") == "rate_limited"]
        self.assertTrue(errs)
        ws.close()

    def test_oversized_text_frame_closes_1009(self):
        s = Stack(cfg={"max_text_frame": 2048})
        try:
            k = s.pair_device()
            ws, _ = s.hello(k)
            ws.send_json({"t": "task", "text": "x" * 4000})
            ws.drain(1.0)
            self.assertEqual(ws.close_code, 1009)
        finally:
            s.close()

    def test_max_sockets_per_device(self):
        a, _ = self.s.hello(self.k)
        b, _ = self.s.hello(self.k)
        _, _, body = self.s.call(self.k, "POST", "/api/ws-ticket", body=b"{}")
        c = WSClient(self.s.port, "/ws?ticket=" + jbody(body)["ticket"])
        self.assertEqual(c.status, 429)
        a.close()
        b.close()

    def test_client_masking_is_enforced(self):
        ws, _ = self.s.hello(self.k)
        payload = b'{"t":"ping"}'
        ws.sock.sendall(bytes([0x81, len(payload)]) + payload)   # unmasked client frame
        ws.drain(0.3)
        self.assertTrue(ws.closed)
        self.assertEqual(ws.close_code, 1002)

    def test_revoke_closes_live_sockets_with_bye(self):
        ws, _ = self.s.hello(self.k)
        until(lambda: self.s.gateway.connected_devices())
        self.s.registry.revoke(self.k.device_id)
        bye = ws.wait_for(lambda f: f["t"] == "bye")
        self.assertEqual(bye["reason"], "revoked")
        ws.drain(0.3)
        self.assertEqual(ws.close_code, 4403)
        until(lambda: not self.s.gateway.connected_devices())

    def test_revoked_device_cannot_get_a_new_ticket_or_socket(self):
        self.s.registry.revoke(self.k.device_id)
        self.assertEqual(self.s.call(self.k, "POST", "/api/ws-ticket", body=b"{}")[0], 401)

    def test_server_stop_says_goodbye(self):
        ws, _ = self.s.hello(self.k)
        until(lambda: self.s.gateway.connected_devices())
        threading_stop = self.s.gateway.stop
        import threading
        threading.Thread(target=threading_stop, daemon=True).start()
        bye = ws.wait_for(lambda f: f["t"] == "bye")
        self.assertEqual(bye["reason"], "stopped")

    def test_disconnect_is_reported_to_the_daemon_side(self):
        ws, _ = self.s.hello(self.k)
        until(lambda: self.s.api.connected)
        ws.close()
        until(lambda: self.s.api.disconnected)
        self.assertEqual(self.s.api.disconnected, [self.k.device_id])

    def test_slow_phone_is_dropped_not_waited_for(self):
        s = Stack(cfg={"ws_queue": 4})
        try:
            k = s.pair_device()
            ws, _ = s.hello(k)
            c = until(lambda: s.gateway._all_clients())[0]
            t0 = time.monotonic()
            for i in range(300):
                s.gateway.broadcast({"t": "say", "text": str(i), "seq": 10_000 + i})
            self.assertLess(time.monotonic() - t0, 1.0)
            ws.drain(0.5)
        finally:
            s.close()


class ConfirmAndReviewOverTheSocket(unittest.TestCase):
    def setUp(self):
        self.s = Stack()
        self.a, self.b = self.s.pair_device("Phone A"), self.s.pair_device("Phone B")
        self.wa, _ = self.s.hello(self.a)
        self.wb, _ = self.s.hello(self.b)
        self.wa.drain(0.3)
        self.wb.drain(0.3)

    def tearDown(self):
        self.wa.close()
        self.wb.close()
        self.s.close()

    def test_both_phones_see_the_card_first_answer_wins_and_the_other_clears(self):
        self.s.daemon.open_confirm("c1", "Send the email to Sam?", extreme=False)  # an ordinary card: a bare yes is enough
        ca = self.wa.wait_for(lambda f: f["t"] == "confirm")
        cb = self.wb.wait_for(lambda f: f["t"] == "confirm")
        self.assertEqual((ca["id"], cb["id"]), ("c1", "c1"))
        self.assertEqual(ca["t0_ms"], cb["t0_ms"])   # one server timestamp: both countdowns agree
        self.wa.send_json({"t": "confirm_answer", "id": "c1", "ok": True})
        self.assertTrue(self.wa.wait_for(lambda f: f["t"] == "confirm_ack")["accepted"])
        done = self.wb.wait_for(lambda f: f["t"] == "confirm_done")
        self.assertEqual(done["id"], "c1")
        self.assertTrue(done["by"].startswith("phone:"))
        self.wb.send_json({"t": "confirm_answer", "id": "c1", "ok": False})
        late = self.wb.wait_for(lambda f: f["t"] == "confirm_ack")
        self.assertFalse(late["accepted"])
        self.assertEqual(late["code"], "already_answered")
        self.assertEqual(self.s.daemon.confirm_answers, [("c1", True, "phone:Phone A")])

    def test_extreme_confirm_needs_a_fresh_signature_from_the_phone(self):
        self.s.daemon.open_confirm("c2", "Permanently delete 40 files?", extreme=True)
        self.wa.wait_for(lambda f: f["t"] == "confirm")
        self.wa.send_json({"t": "confirm_answer", "id": "c2", "ok": True})
        ack = self.wa.wait_for(lambda f: f["t"] == "confirm_ack")
        self.assertEqual((ack["accepted"], ack["code"]), (False, "approve_on_pc"))
        self.assertEqual(self.s.daemon.confirm_answers, [])
        ts, n, sig = self.a.confirm_sig("c2", True)
        self.wa.send_json({"t": "confirm_answer", "id": "c2", "ok": True, "ts": ts, "nonce": n, "sig": sig})
        ack = self.wa.wait_for(lambda f: f["t"] == "confirm_ack")
        self.assertTrue(ack["accepted"], ack)

    def test_extreme_signature_of_the_other_phone_does_not_work(self):
        self.s.daemon.open_confirm("c3", "Permanently delete the folder?", extreme=True)
        self.wa.wait_for(lambda f: f["t"] == "confirm")
        ts, n, sig = self.b.confirm_sig("c3", True)   # B's key, sent over A's socket
        self.wa.send_json({"t": "confirm_answer", "id": "c3", "ok": True, "ts": ts, "nonce": n, "sig": sig})
        ack = self.wa.wait_for(lambda f: f["t"] == "confirm_ack")
        self.assertFalse(ack["accepted"])
        self.assertEqual(self.s.daemon.confirm_answers, [])

    def test_the_pc_can_answer_first(self):
        self.s.daemon.open_confirm("c4", "Open the link?")
        self.wa.wait_for(lambda f: f["t"] == "confirm")
        self.s.daemon.task.answer_confirm("c4", True, by="pc")
        done = self.wa.wait_for(lambda f: f["t"] == "confirm_done")
        self.assertEqual(done["by"], "pc")
        self.wa.send_json({"t": "confirm_answer", "id": "c4", "ok": True})
        self.assertFalse(self.wa.wait_for(lambda f: f["t"] == "confirm_ack")["accepted"])

    def test_reconnecting_phone_gets_the_open_card_back(self):
        self.s.daemon.open_confirm("c5", "Install the update?")
        self.wa.wait_for(lambda f: f["t"] == "confirm")
        self.wa.close()
        wa2, _ = self.s.hello(self.a)
        frames = wa2.drain(0.5)
        pend = [f for f in frames if f["t"] == "pending_sync"][0]
        self.assertEqual([c["id"] for c in pend["confirms"]], ["c5"])
        snap = [f for f in frames if f.get("snapshot")][0]
        self.assertEqual(snap["confirm"]["id"], "c5")
        wa2.close()

    def test_review_pause_cancel_from_a_phone(self):
        self.s.daemon.task = fakes.FakeTask(self.s.daemon)
        self.s.daemon.emit("review", {"id": "r1", "seconds": 5, "label": "Sending to Sam", "now_label": "Send now"})
        r = self.wa.wait_for(lambda f: f["t"] == "review")
        self.assertEqual((r["id"], r["seconds"]), ("r1", 5))
        self.wa.send_json({"t": "review_answer", "id": "r1", "do": "cancel"})
        self.assertTrue(self.wa.wait_for(lambda f: f["t"] == "review_ack")["accepted"])
        end = self.wb.wait_for(lambda f: f["t"] == "review_end")
        self.assertEqual(end["id"], "r1")
        self.assertEqual(self.s.daemon.reviews, [("r1", "cancel")])

    def test_cancel_stops_the_running_task(self):
        self.wa.send_json({"t": "task", "text": "long job"})
        self.wa.wait_for(lambda f: f["t"] == "ack")
        self.wa.send_json({"t": "cancel"})
        self.assertTrue(self.wa.wait_for(lambda f: f["t"] == "ack" and f["re"] == "cancel")["ok"])
        self.assertTrue(self.s.daemon.task.stopped)


if __name__ == "__main__":
    unittest.main()
