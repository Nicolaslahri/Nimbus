import json
import os
import socket
import ssl
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from phone import gateway, tls  # noqa: E402
from gwutil import (FakeAuth, FakeDaemon, WsClient, api, http, make_gateway, make_web, open_ws, wait_for)  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.gw, self.auth, self.daemon = make_gateway()
        self.addCleanup(self.gw.stop)


class Off(unittest.TestCase):
    def test_off_by_default(self):
        d = FakeDaemon()
        d.config = {}
        self.assertIsNone(gateway.start(d, auth=FakeAuth()))
        d.config = {"phone": {"enabled": False}}
        self.assertIsNone(gateway.start(d, auth=FakeAuth()))
        self.assertIsNone(gateway.current())
        self.assertFalse(gateway.DEFAULTS["enabled"])
        self.assertFalse(gateway.DEFAULTS["allow_lan"])

    def test_refuses_to_start_without_auth(self):
        with self.assertRaises(ValueError):
            gateway.start(FakeDaemon(), cfg={"enabled": True, "port": 0})

    def test_module_start_stop(self):
        d = FakeDaemon()
        d.auth = FakeAuth()
        d.config = {"phone": {"enabled": True, "port": 0, "tls": "off"}}
        gw = gateway.start(d, binds=[("127.0.0.1", "local")], web_dir=make_web(), state_dir=make_web())
        try:
            self.assertIs(gateway.current(), gw)
            self.assertIs(gateway.start(d), gw)  # second start is the same gateway
            port = gw.port()
            self.assertEqual(http(gw, "GET", "/")[0], 200)
        finally:
            gateway.stop()
        self.assertIsNone(gateway.current())
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1)


class Http(Base):
    def test_static_shell_and_headers(self):
        st, body, h = http(self.gw, "GET", "/")
        self.assertEqual(st, 200)
        self.assertIn("<title>Nimbus", body)
        self.assertIn("default-src 'self'", h["Content-Security-Policy"])
        self.assertEqual(h["X-Content-Type-Options"], "nosniff")
        self.assertEqual(h["X-Frame-Options"], "DENY")
        self.assertNotIn("Access-Control-Allow-Origin", h)
        self.assertNotIn("Python", h.get("Server", ""))
        self.assertEqual(http(self.gw, "GET", "/app.js")[0], 200)
        self.assertEqual(http(self.gw, "GET", "/settings")[0], 200)
        self.assertEqual(http(self.gw, "HEAD", "/")[0], 200)

    def test_static_traversal_and_private_files(self):
        for p in ("/../../etc/passwd", "/.secret.js", "/notes.py", "/nothing.js"):
            self.assertEqual(http(self.gw, "GET", p)[0], 404, p)

    def test_encoded_dots_never_reach_the_filesystem(self):
        st, body, _ = http(self.gw, "GET", "/%2e%2e/%2e%2e/etc/passwd")
        self.assertNotIn("root:", str(body))

    def test_unknown_verbs_and_routes(self):
        self.assertEqual(http(self.gw, "POST", "/random")[0], 404)
        self.assertEqual(http(self.gw, "OPTIONS", "/api/ping")[0], 405)
        self.assertEqual(http(self.gw, "POST", "/ws", b"")[0], 404)

    def test_host_header_must_match(self):
        for host in ("evil.example.com", "evil.example.com:80", "127.0.0.1.evil.com"):
            self.assertEqual(http(self.gw, "GET", "/", host=host)[0], 400, host)
        self.assertEqual(http(self.gw, "GET", "/", host="localhost:1234")[0], 200)

    def test_cross_origin_api_refused(self):
        st, *_ = api(self.gw, "GET", "/api/ping", headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        port = self.gw.port()
        st, *_ = api(self.gw, "GET", "/api/ping", headers={"Origin": f"http://127.0.0.1:{port}"})
        self.assertEqual(st, 200)

    def test_api_needs_valid_auth(self):
        self.assertEqual(http(self.gw, "GET", "/api/ping")[0], 401)
        self.assertEqual(api(self.gw, "GET", "/api/ping", key="bogus")[0], 401)
        st, body, _ = api(self.gw, "GET", "/api/ping")
        self.assertEqual((st, body["ok"]), (200, True))
        self.assertEqual(body["proto"], 1)

    def test_every_api_request_goes_through_auth_with_full_target(self):
        api(self.gw, "GET", "/api/ping?x=1")
        self.assertIn(("GET", "/api/ping?x=1", "127.0.0.1"), self.auth.verify_calls)

    def test_401_does_not_say_why(self):
        a = http(self.gw, "GET", "/api/ping")[1]
        b = api(self.gw, "GET", "/api/ping", key="bogus")[1]
        self.assertEqual(a, b)

    def test_lockout_after_repeated_bad_signatures(self):
        for _ in range(8):
            self.assertEqual(api(self.gw, "GET", "/api/ping", key="bad")[0], 401)
        st, body, h = api(self.gw, "GET", "/api/ping", key="bad")
        self.assertEqual(st, 429)
        self.assertGreater(int(h["Retry-After"]), 0)
        self.assertEqual(api(self.gw, "GET", "/api/ping", key="k1")[0], 429)  # even a good key from a locked address waits

    def test_revoked_device_refused(self):
        self.auth.revoked.add("dev1")
        self.assertEqual(api(self.gw, "GET", "/api/ping")[0], 401)

    def test_per_ip_rate_limit(self):
        self.gw.ip_rl.limit = 5
        codes = [api(self.gw, "GET", "/api/ping")[0] for _ in range(8)]
        self.assertEqual(codes[:5], [200] * 5)
        self.assertEqual(set(codes[5:]), {429})

    def test_per_device_rate_limit_is_separate(self):
        self.gw.dev_rl.limit = 3
        codes = [api(self.gw, "GET", "/api/ping", key="k1")[0] for _ in range(5)]
        self.assertEqual(codes, [200, 200, 200, 429, 429])
        self.assertEqual(api(self.gw, "GET", "/api/ping", key="k2")[0], 200)

    def test_body_caps(self):
        self.assertEqual(api(self.gw, "POST", "/api/x", body=b"a" * (64 * 1024 + 1))[0], 413)
        self.assertEqual(api(self.gw, "POST", "/api/x", body=b"a" * 1000)[0], 200)
        st, *_ = api(self.gw, "POST", "/api/share", body=b"a" * (1024 * 1024))   # share allows big uploads
        self.assertEqual(st, 200)
        self.assertEqual(http(self.gw, "POST", "/pair", b"a" * 5000)[0], 413)
        self.assertEqual(http(self.gw, "GET", "/", b"x")[0], 413)  # static takes no body

    def test_chunked_and_missing_length_refused(self):
        s = socket.create_connection(("127.0.0.1", self.gw.port()), timeout=5)
        s.sendall(b"POST /api/x HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n")
        self.assertIn(b" 411 ", s.recv(200))
        s.close()
        s = socket.create_connection(("127.0.0.1", self.gw.port()), timeout=5)
        s.sendall(b"POST /api/x HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.assertIn(b" 411 ", s.recv(200))
        s.close()

    def test_garbage_request_does_not_kill_server(self):
        s = socket.create_connection(("127.0.0.1", self.gw.port()), timeout=5)
        s.sendall(b"\x16\x03\x01garbage\r\n\r\n")
        s.close()
        s = socket.create_connection(("127.0.0.1", self.gw.port()), timeout=5)
        s.sendall(b"GET /" + b"a" * 5000 + b" HTTP/1.1\r\nHost: x\r\n\r\n")
        s.recv(100)
        s.close()
        self.assertEqual(http(self.gw, "GET", "/")[0], 200)

    def test_daemon_api_routes_and_gateway_routes(self):
        st, body, _ = api(self.gw, "POST", "/api/anything", body={"a": 1})
        self.assertEqual((st, body), (200, {"echo": "/api/anything"}))
        self.assertEqual(self.daemon.api_calls[-1][0], "dev1")
        st, body, _ = api(self.gw, "GET", "/api/devices")
        names = {d["name"]: d for d in body["devices"]}
        self.assertNotIn("pub", names["Pixel"])
        self.assertTrue(names["Pixel"]["this"])
        self.assertFalse(names["iPhone"]["this"])

    def test_daemon_api_exception_is_a_500_not_a_crash(self):
        self.daemon.handle_api = lambda d, r: 1 / 0
        self.assertEqual(api(self.gw, "GET", "/api/x")[0], 500)
        self.assertEqual(api(self.gw, "GET", "/api/ping")[0], 200)

    def test_auth_exception_fails_closed(self):
        self.auth.verify_request = lambda *a: 1 / 0
        self.assertEqual(api(self.gw, "GET", "/api/ping")[0], 500)

    def test_ticket_only_for_authenticated(self):
        self.assertEqual(http(self.gw, "POST", "/api/ws-ticket", b"")[0], 401)
        st, body, _ = api(self.gw, "POST", "/api/ws-ticket", body=b"")
        self.assertEqual(st, 200)
        self.assertTrue(body["ticket"])

    def test_pairing_route_is_open_but_limited(self):
        st, body, _ = http(self.gw, "POST", "/pair", {"secret": "good"})
        self.assertEqual((st, body), (200, {"ok": True}))
        self.assertEqual(self.auth.pair_calls[-1][3], "127.0.0.1")
        self.assertEqual(http(self.gw, "POST", "/pair/status", {})[0], 403)

    def test_pairing_failures_lock_the_address(self):
        for _ in range(10):
            http(self.gw, "POST", "/pair", {"secret": "bad"})
        n = len(self.auth.pair_calls)
        st, _, h = http(self.gw, "POST", "/pair", {"secret": "good"})
        self.assertEqual(st, 429)
        self.assertEqual(len(self.auth.pair_calls), n)  # auth is not even asked
        self.assertIn("Retry-After", h)

    def test_pairing_bad_json(self):
        self.assertEqual(http(self.gw, "POST", "/pair", b"not json")[0], 400)
        self.assertEqual(http(self.gw, "POST", "/pair", b"[1]")[0], 400)

    def test_pair_rate_limit(self):
        self.gw.pair_rl.limit = 3
        codes = [http(self.gw, "POST", "/pair", {"secret": "good"})[0] for _ in range(5)]
        self.assertEqual(codes, [200, 200, 200, 429, 429])

    def test_static_rate_limit(self):
        self.gw.static_rl.limit = 4
        codes = [http(self.gw, "GET", "/app.js")[0] for _ in range(6)]
        self.assertEqual(codes, [200] * 4 + [429] * 2)

    def test_connection_cap(self):
        gw, *_ = make_gateway(cfg={"max_connections": 2})
        self.addCleanup(gw.stop)
        held = [socket.create_connection(("127.0.0.1", gw.port()), timeout=5) for _ in range(2)]
        time.sleep(0.2)
        s = socket.create_connection(("127.0.0.1", gw.port()), timeout=5)
        s.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.assertEqual(s.recv(100), b"")  # refused: closed without an answer
        s.close()
        for h in held:
            h.close()
        time.sleep(0.3)
        self.assertEqual(http(gw, "GET", "/")[0], 200)

    def test_slow_client_times_out(self):
        from phone import transport
        with mock.patch.object(transport._Handler, "timeout", 0.5):
            gw, *_ = make_gateway()
            self.addCleanup(gw.stop)
            s = socket.create_connection(("127.0.0.1", gw.port()), timeout=5)
            s.sendall(b"GET / HTTP/1.1\r\nHost: 127")  # never finishes the request
            t = time.time()
            self.assertEqual(s.recv(100), b"")
            self.assertLess(time.time() - t, 3)
            s.close()


class Sockets(Base):
    def test_full_flow_hello_task_echo(self):
        ws, got = open_ws(self.gw, self.auth)
        self.assertEqual(got[-1]["t"], "hello")
        self.assertEqual(got[-1]["device"], "dev1")
        self.assertEqual(got[-1]["mode"], "snapshot")
        ws.send({"t": "task", "text": "open youtube"})
        self.assertEqual(ws.recv(), {"t": "echo", "got": "task"})
        self.assertEqual(self.daemon.frames[-1], ("dev1", {"t": "task", "text": "open youtube"}))
        self.assertEqual(wait_for(lambda: ("c", "dev1") in self.daemon.connects), True)
        ws.close()
        self.assertTrue(wait_for(lambda: ("d", "dev1") in self.daemon.connects))
        self.assertTrue(wait_for(lambda: not self.gw.connected_devices()))

    def test_ticket_is_single_use_and_required(self):
        ticket = api(self.gw, "POST", "/api/ws-ticket", body=b"")[1]["ticket"]
        self.assertEqual(WsClient(self.gw, ticket).status, 101)
        self.assertEqual(WsClient(self.gw, ticket).status, 401)
        self.assertEqual(WsClient(self.gw, "").status, 401)
        self.assertEqual(WsClient(self.gw, "x" * 600).status, 401)

    def test_bad_tickets_lock_out_the_address(self):
        for _ in range(8):
            self.assertEqual(WsClient(self.gw, "nope").status, 401)
        self.assertEqual(WsClient(self.gw, "nope").status, 429)

    def test_wrong_challenge_answer_closes(self):
        ticket = api(self.gw, "POST", "/api/ws-ticket", body=b"")[1]["ticket"]
        ws = WsClient(self.gw, ticket)
        ch = ws.recv()
        self.assertEqual(ch["t"], "challenge")
        ws.send({"t": "auth", "sig": "forged"})
        self.assertEqual(ws.recv(), {"t": "__close__", "code": 4401})
        self.assertEqual(self.daemon.connects, [])

    def test_no_auth_frame_times_out_and_commands_before_auth_ignored(self):
        ticket = api(self.gw, "POST", "/api/ws-ticket", body=b"")[1]["ticket"]
        ws = WsClient(self.gw, ticket)
        ws.recv()
        ws.send({"t": "task", "text": "sneaky"})  # a command instead of the signed answer
        self.assertEqual(ws.recv()["code"], 4401)
        self.assertEqual(self.daemon.frames, [])

    def test_origin_and_host_checked_on_upgrade(self):
        ticket = api(self.gw, "POST", "/api/ws-ticket", body=b"")[1]["ticket"]
        self.assertEqual(WsClient(self.gw, ticket, origin="https://evil.example").status, 403)
        ticket = api(self.gw, "POST", "/api/ws-ticket", body=b"")[1]["ticket"]
        self.assertEqual(WsClient(self.gw, ticket, host="evil.example").status, 403)

    def test_plain_get_on_ws_is_426(self):
        self.assertEqual(http(self.gw, "GET", "/ws?ticket=x")[0], 426)

    def test_broadcast_reaches_everyone_target_only_one(self):
        a, _ = open_ws(self.gw, self.auth, "k1")
        b, _ = open_ws(self.gw, self.auth, "k2")
        self.assertEqual(self.gw.broadcast({"t": "step", "n": 1, "seq": 7}), 2)
        self.assertEqual(a.recv()["n"], 1)
        self.assertEqual(b.recv()["seq"], 7)
        self.assertEqual(self.gw.send_to("dev2", {"t": "notify", "text": "done"}), 1)
        self.assertEqual(b.recv()["t"], "notify")
        a.send({"t": "ping", "n": 5})
        self.assertEqual(a.recv()["t"], "pong")  # nothing else was queued for a

    def test_replay_after_last_seq_and_no_duplicates(self):
        self.daemon.ring = [{"t": "step", "seq": i, "n": i} for i in range(1, 6)]
        ws, got = open_ws(self.gw, self.auth, daemon_last_seq=3)
        self.assertEqual(got[0]["t"], "hello")  # hello first, then the missed frames
        self.assertEqual(got[0]["mode"], "replay")
        ws.recv()  # seq 4
        self.assertEqual(ws.recv()["seq"], 5)

    def test_too_old_falls_back_to_snapshot(self):
        self.daemon.ring = [{"t": "step", "seq": i} for i in range(100, 103)]
        self.daemon.snap = [{"t": "state", "state": "idle", "seq": 102}]
        ws, got = open_ws(self.gw, self.auth, daemon_last_seq=5)
        self.assertEqual(got[0]["mode"], "snapshot")
        self.assertEqual(ws.recv()["t"], "state")

    def test_live_frame_during_replay_is_not_duplicated(self):
        self.daemon.ring = [{"t": "step", "seq": i} for i in range(1, 4)]
        orig = self.daemon.replay

        def replay(last):
            self.gw.broadcast({"t": "step", "seq": 3})  # arrives while the replay is being prepared
            self.gw.broadcast({"t": "step", "seq": 4})
            return orig(last)
        self.daemon.replay = replay
        ws, _ = open_ws(self.gw, self.auth, daemon_last_seq=1)
        seqs = [ws.recv()["seq"], ws.recv()["seq"], ws.recv()["seq"]]
        self.assertEqual(seqs, [2, 3, 4])

    def test_unknown_and_malformed_frames(self):
        ws, _ = open_ws(self.gw, self.auth)
        ws.send({"t": "rm_rf"})
        self.assertEqual(ws.recv()["code"], "unknown_frame")
        ws.send_raw(1, b"not json")
        self.assertEqual(ws.recv()["code"], "bad_frame")
        ws.send_raw(1, b"[1,2]")
        self.assertEqual(ws.recv()["code"], "bad_frame")
        ws.send({"t": "binary", "data": "x"})  # a client cannot fake the internal binary frame type
        self.assertEqual(ws.recv()["code"], "unknown_frame")
        self.assertEqual(self.daemon.frames, [])

    def test_binary_audio_passes_through(self):
        ws, _ = open_ws(self.gw, self.auth)
        ws.send_raw(2, b"\x01\x02\x03")
        self.assertEqual(ws.recv()["got"], "binary")
        self.assertEqual(self.daemon.frames[-1][1], {"t": "binary", "data": b"\x01\x02\x03"})

    def test_daemon_exception_keeps_socket_alive(self):
        ws, _ = open_ws(self.gw, self.auth)
        self.daemon.fail_frames = True
        ws.send({"t": "task", "text": "x"})
        self.assertEqual(ws.recv()["code"], "internal")
        self.daemon.fail_frames = False
        ws.send({"t": "cancel"})
        self.assertEqual(ws.recv()["got"], "cancel")

    def test_oversized_frame_closes_1009(self):
        gw, auth, d = make_gateway(cfg={"max_text_frame": 2000})
        self.addCleanup(gw.stop)
        ws, _ = open_ws(gw, auth)
        ws.send({"t": "task", "text": "a" * 3000})
        self.assertEqual(ws.recv()["code"], 1009)

    def test_frame_rate_limit(self):
        gw, auth, d = make_gateway(cfg={"ws_rate": 1})  # burst of 2
        self.addCleanup(gw.stop)
        ws, _ = open_ws(gw, auth)
        for _ in range(6):
            ws.send({"t": "cancel"})
        codes = []
        for _ in range(6):
            f = ws.recv()
            codes.append(f.get("code") or f["t"])
        self.assertIn("rate_limited", codes)
        self.assertLess(len(d.frames), 6)

    def test_revoke_closes_live_socket(self):
        ws, _ = open_ws(self.gw, self.auth)
        self.assertEqual(self.gw.close_device("dev1"), 1)
        self.assertEqual(ws.recv(), {"t": "bye", "reason": "revoked"})
        self.assertEqual(ws.recv()["code"], 4403)
        self.assertTrue(wait_for(lambda: not self.gw.connected_devices()))

    def test_revoke_noticed_even_if_nobody_calls_close(self):
        gw, auth, d = make_gateway(cfg={"ws_check_s": 1})
        self.addCleanup(gw.stop)
        ws, _ = open_ws(gw, auth)
        auth.revoked.add("dev1")
        self.assertEqual(ws.recv(), {"t": "bye", "reason": "revoked"})
        self.assertEqual(ws.recv()["code"], 4403)

    def test_max_sockets_per_device(self):
        socks = [open_ws(self.gw, self.auth)[0] for _ in range(3)]
        ticket = api(self.gw, "POST", "/api/ws-ticket", body=b"")[1]["ticket"]
        self.assertEqual(WsClient(self.gw, ticket).status, 429)
        for s in socks:
            s.close()

    def test_slow_client_is_dropped_not_waited_for(self):
        gw, auth, d = make_gateway(cfg={"ws_queue": 4})
        self.addCleanup(gw.stop)
        ws, _ = open_ws(gw, auth)
        c = next(iter(gw.clients["dev1"]))
        with mock.patch.object(c, "_wake"):  # the session never gets to drain: the queue fills
            t = time.time()
            for i in range(50):
                gw.broadcast({"t": "step", "n": i})
            self.assertLess(time.time() - t, 1.0)   # broadcast never blocked
        self.assertIsNotNone(c.close_reason)
        self.assertEqual(c.close_reason[0], 4408)

    def test_idle_socket_dropped(self):
        gw, auth, d = make_gateway(cfg={"ws_idle_s": 1, "ws_ping_s": 100})
        self.addCleanup(gw.stop)
        ws, _ = open_ws(gw, auth)
        got = ws.recv()
        self.assertEqual(got["code"], 4408)

    def test_ping_sent_by_server(self):
        gw, auth, d = make_gateway(cfg={"ws_ping_s": 1})
        self.addCleanup(gw.stop)
        ws, _ = open_ws(gw, auth)
        ws.sock.settimeout(4)
        op, _ = ws.recv_frame()
        self.assertEqual(op, 9)

    def test_stop_says_bye_and_frees_the_port(self):
        gw, auth, d = make_gateway()
        ws, _ = open_ws(gw, auth)
        port = gw.port()
        gw.stop()
        seen = []
        try:
            while True:
                f = ws.recv()
                seen.append(f["t"])
                if f["t"] == "__close__":
                    break
        except EOFError:
            pass
        self.assertIn("bye", seen)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1)

    def test_many_clients_concurrent_broadcast(self):
        clients = [open_ws(self.gw, self.auth, "k1" if i % 2 else "k2")[0] for i in range(4)]
        n = 100
        for i in range(n):
            self.gw.broadcast({"t": "step", "n": i, "seq": i + 1})
        for c in clients:
            self.assertEqual([c.recv()["n"] for _ in range(n)], list(range(n)))
            c.close()


class Binding(unittest.TestCase):
    def test_two_listeners_share_one_random_port(self):
        gw, auth, d = make_gateway(binds=[("127.0.0.1", "local"), ("127.0.0.2", "tailnet")], cfg={"tls": "off"})
        self.addCleanup(gw.stop)
        self.assertEqual({l["port"] for l in gw.listeners}, {gw.listeners[0]["port"]})
        self.assertEqual([l["ip"] for l in gw.listeners], ["127.0.0.1", "127.0.0.2"])
        for ip in ("127.0.0.1", "127.0.0.2"):
            self.assertEqual(http(gw, "GET", "/", ip=ip, host=f"{ip}:{gw.port()}")[0], 200)
        self.assertEqual(http(gw, "GET", "/", host=f"127.0.0.3:{gw.port()}")[0], 400)  # not one of ours

    def test_never_listens_on_all_interfaces_by_default(self):
        with mock.patch("phone.gateway.PhoneServer", wraps=gateway.PhoneServer) as ps:
            gw, *_ = make_gateway(binds=None, tailnet=lambda: None, lan=lambda: "192.168.1.9")
            self.addCleanup(gw.stop)
        addrs = [c.args[0][0] for c in ps.call_args_list]
        self.assertEqual(addrs, ["127.0.0.1"])

    def test_port_in_use_on_extra_address_picks_another(self):
        blocker = socket.socket()
        blocker.bind(("127.0.0.2", 0))
        blocker.listen(1)
        self.addCleanup(blocker.close)
        gw, *_ = make_gateway(binds=[("127.0.0.1", "local"), ("127.0.0.2", "tailnet")], cfg={"port": blocker.getsockname()[1], "tls": "off"})
        self.addCleanup(gw.stop)
        self.assertEqual(len(gw.listeners), 2)

    def test_loopback_failure_is_fatal(self):
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        self.addCleanup(blocker.close)
        with self.assertRaises(OSError):
            make_gateway(cfg={"port": blocker.getsockname()[1]})

    def test_tls_listener_selfsigned_with_warning_and_fingerprint(self):
        with mock.patch.object(tls, "find_tailscale", return_value=None):
            gw, auth, d = make_gateway(binds=[("127.0.0.1", "local"), ("127.0.0.2", "tailnet")], cfg={"tls": "auto"})
        self.addCleanup(gw.stop)
        self.assertEqual([l["tls"] for l in gw.listeners], [False, True])
        self.assertTrue(any("Self-signed" in w for w in gw.warnings))
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        port = gw.listeners[1]["port"]
        st, body, h = http(gw, "GET", "/", ip="127.0.0.2", port=port, host=f"127.0.0.2:{port}", ssl_ctx=ctx)
        self.assertEqual(st, 200)
        self.assertIn("Strict-Transport-Security", h)
        self.assertEqual(gw.base_url(), f"https://127.0.0.2:{port}")
        # the fingerprint the QR pins is the certificate the server actually presents
        s = ctx.wrap_socket(socket.create_connection(("127.0.0.2", port)), server_hostname="127.0.0.2")
        import hashlib
        h = hashlib.sha256(s.getpeercert(True)).hexdigest().upper()
        s.close()
        self.assertEqual(gw.fingerprint(), ":".join(h[i:i + 2] for i in range(0, 64, 2)))
        # plain HTTP to the TLS port gets nothing useful
        raw = socket.create_connection(("127.0.0.2", port), timeout=3)
        raw.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.2\r\n\r\n")
        try:
            self.assertNotIn(b"Nimbus", raw.recv(500))
        except ConnectionError:
            pass
        raw.close()

    def test_websocket_over_tls(self):
        with mock.patch.object(tls, "find_tailscale", return_value=None):
            gw, auth, d = make_gateway(binds=[("127.0.0.1", "local"), ("127.0.0.2", "tailnet")], cfg={"tls": "auto"})
        self.addCleanup(gw.stop)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        port = gw.listeners[1]["port"]
        ws, got = open_ws(gw, auth, ip="127.0.0.2", port=port, host=f"127.0.0.2:{port}", ssl_ctx=ctx)
        self.assertEqual(got[-1]["t"], "hello")
        gw.broadcast({"t": "step", "n": 1})
        self.assertEqual(ws.recv()["n"], 1)
        ws.send({"t": "cancel"})
        self.assertEqual(ws.recv()["got"], "cancel")

    @staticmethod
    def serve_runner(calls):
        """A fake `tailscale` that remembers the port it was told to forward to."""
        seen = {}

        def runner(cmd, timeout=6):
            calls.append(cmd)
            if cmd[1:] == ["status", "--json"]:
                return '{"Self":{"DNSName":"pc.t.ts.net."}}'
            if cmd[1:2] == ["serve"] and "--bg" in cmd:
                seen["target"] = cmd[-1]
            if cmd[1:3] == ["serve", "status"]:
                return seen.get("target", "")
            return ""
        return runner

    def test_serve_mode_loopback_only_trusts_forwarded_for(self):
        calls = []
        with mock.patch.object(tls, "find_tailscale", return_value="/ts"):
            gw, auth, d = make_gateway(binds=None, tailnet=lambda: "100.64.0.9", lan=lambda: "192.168.1.2",
                                       runner=self.serve_runner(calls), cfg={"tls": "serve", "allow_lan": True})
        self.addCleanup(gw.stop)
        self.assertEqual([l["kind"] for l in gw.listeners], ["local"])
        self.assertEqual(gw.serve_url, "https://pc.t.ts.net:8443")
        self.assertTrue(any("--bg" in c for c in calls))
        self.assertFalse(any("funnel" in " ".join(c) for c in calls))
        # a Host header with the tailnet name is accepted, and the proxied client address is the key for limits
        st, *_ = api(gw, "GET", "/api/ping", headers={"X-Forwarded-For": "100.64.1.2"}, host="pc.t.ts.net")
        self.assertEqual(st, 200)
        self.assertEqual(auth.verify_calls[-1][2], "100.64.1.2")
        # a forwarded public address is refused outright
        self.assertEqual(api(gw, "GET", "/api/ping", headers={"X-Forwarded-For": "8.8.8.8"}, host="pc.t.ts.net")[0], 403)

    def test_forwarded_for_ignored_when_not_in_serve_mode(self):
        gw, auth, d = make_gateway()
        self.addCleanup(gw.stop)
        api(gw, "GET", "/api/ping", headers={"X-Forwarded-For": "100.64.1.2"})
        self.assertEqual(auth.verify_calls[-1][2], "127.0.0.1")

    def test_serve_failure_is_a_warning_not_a_crash(self):
        with mock.patch.object(tls, "find_tailscale", return_value=None):
            gw, *_ = make_gateway(cfg={"tls": "serve"})
        self.addCleanup(gw.stop)
        self.assertIsNone(gw.serve_url)
        self.assertTrue(any("not active" in w for w in gw.warnings))
        self.assertTrue(gw.base_url().startswith("http://127.0.0.1:"))

    def test_stop_turns_serve_off(self):
        calls = []
        with mock.patch.object(tls, "find_tailscale", return_value="/ts"):
            gw, *_ = make_gateway(runner=self.serve_runner(calls), cfg={"tls": "serve"})
            self.assertEqual(gw.base_url(), "https://pc.t.ts.net:8443")
            self.assertIsNone(gw.fingerprint())
            gw.stop()
        self.assertEqual(calls[-1], ["/ts", "serve", "--https=8443", "off"])


class Status(Base):
    def test_status_shape(self):
        s = self.gw.status()
        self.assertTrue(s["running"])
        self.assertEqual(s["listeners"][0]["ip"], "127.0.0.1")
        self.assertTrue(s["url"].startswith("http://127.0.0.1:"))
        json.dumps(s)


if __name__ == "__main__":
    unittest.main()
