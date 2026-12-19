"""Attacks on the bridge: a web page, another extension, another local process and a rebinding DNS name all try to get
in or to talk to the browser. Each must fail. Run: python3 -m unittest tests/test_bridge_security.py"""
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import nimbus_bridge as nb  # noqa: E402
from test_bridge import WS, Base, mask_frame, wait_for  # noqa: E402

TOKEN = "ABCD-EFGH-JKLM"


class PageAndStranger(Base):
    token = TOKEN

    def test_web_page_origins_never_get_a_socket(self):
        # A page can open ws://127.0.0.1:<port> from JavaScript, but the browser sets its Origin: it cannot be an extension's.
        for origin in ("http://evil.test", "https://evil.test", "null", "file://", "http://127.0.0.1:%d" % self.port,
                       "chrome-extension://short", "chrome-extension://" + "A" * 32,       # upper case: not a real id
                       "chrome-extension://" + "a" * 32 + "/", "chrome-extension://" + "q" * 32,
                       "chrome-extension://" + "a" * 31 + "!", "moz-extension://nope", "", "chrome-extension://" + "a" * 32 + ".evil.test"):
            w = WS(self.port, origin=origin)
            self.assertEqual(w.status, 403, repr(origin))
            w.close()
        w = WS(self.port, origin=None)
        self.assertEqual(w.status, 403, "no Origin at all (a script, curl): refused")
        self.assertFalse(self.b.up)

    def test_dns_rebinding_host_is_refused(self):
        for host in ("evil.test", f"evil.test:{self.port}", f"127.0.0.1.evil.test:{self.port}", "127.0.0.1", f"127.0.0.1:{self.port + 1}",
                     f"0.0.0.0:{self.port}"):
            w = WS(self.port, host=host)
            self.assertEqual(w.status, 403, repr(host))
            w.close()

    def test_wrong_path_and_method_variants(self):
        for path in ("/", "/hands/", "/hands?x=1", "/HANDS", "//hands", "/hands/../hands"):
            w = WS(self.port, path=path)
            self.assertIn(w.status, (404, 400), path)
            w.close()
        w = WS(self.port, version="8")
        self.assertEqual(w.status, 426)

    def test_another_extension_without_the_code_gets_nothing(self):
        w = self.connect(origin="chrome-extension://" + "b" * 32)   # a different, well-formed extension id
        self.assertEqual(w.status, 101)
        self.assertEqual(self.hello(w, token="GUESS-GUESS-GUES")["type"], "reject")
        self.assertFalse(self.b.up)
        with self.assertRaises(nb.BridgeError):
            self.b.call("state")

    def test_unpaired_peer_cannot_answer_for_a_paired_one_or_inject_replies(self):
        good = self.connect()
        self.assertEqual(self.hello(good, token=TOKEN)["type"], "welcome")
        wait_for(lambda: self.b.up)
        evil = self.connect(origin="chrome-extension://" + "c" * 32)
        seen = []

        def serve():
            req = good.recv_json()
            seen.append(req)
            # the attacker answers first with the same id, before the real extension
            evil.send_json({"id": req["id"], "ok": True, "result": {"pwned": True}})
            time.sleep(0.2)
            good.send_json({"id": req["id"], "ok": True, "result": {"real": True}})
        threading.Thread(target=serve, daemon=True).start()
        self.assertEqual(self.b.call("tabs", timeout=3), {"real": True})

    def test_a_paired_peer_cannot_answer_a_request_it_was_not_given(self):
        a = self.connect()
        self.assertEqual(self.hello(a, token=TOKEN, id="install-a")["type"], "welcome")
        b = self.connect()
        self.assertEqual(self.hello(b, token=TOKEN, id="install-b")["type"], "welcome")
        wait_for(lambda: len(self.b.clients) == 2)
        target = self.b.sock
        mine, other = (a, b) if self.b.clients[target]["id"] == "install-a" else (b, a)

        def serve():
            req = mine.recv_json()
            other.send_json({"id": req["id"], "ok": True, "result": {"spoof": True}})
            time.sleep(0.2)
            mine.send_json({"id": req["id"], "ok": True, "result": {"real": True}})
        threading.Thread(target=serve, daemon=True).start()
        self.assertEqual(self.b.call("tabs", timeout=3), {"real": True})

    def test_unauthenticated_frame_flood_is_cut_off_early(self):
        w = self.connect()
        # A 4 MiB frame header before any hello: refused on the header, the body is never read.
        w.send_raw(bytes([0x81, 0x80 | 127]) + (4 * 1024 * 1024).to_bytes(8, "big") + b"\0\0\0\0")
        op, data = w.recv()
        self.assertEqual(op, 8)
        self.assertEqual(int.from_bytes(data[:2], "big"), 1009)
        self.assertTrue(wait_for(lambda: not self.b.clients))

    def test_authenticated_peer_may_still_send_large_replies(self):
        w = self.connect()
        self.assertEqual(self.hello(w, token=TOKEN)["type"], "welcome")
        wait_for(lambda: self.b.up)

        def serve():
            req = w.recv_json()
            w.send_json({"id": req["id"], "ok": True, "result": {"text": "x" * 300_000}})
        threading.Thread(target=serve, daemon=True).start()
        self.assertEqual(len(self.b.call("state", timeout=5)["text"]), 300_000)

    def test_garbage_and_unmasked_frames_close_the_socket(self):
        w = self.connect()
        w.send_raw(mask_frame(1, b'{"type":"hello"}', masked=False))
        op, data = w.recv()
        self.assertEqual(op, 8)
        w = self.connect()
        w.send_raw(b"\x81\x85" + os.urandom(9))
        w.send_raw(mask_frame(1, b"not json at all"))
        self.assertTrue(wait_for(lambda: len(self.b.clients) <= 1))

    def test_second_hello_cannot_change_who_you_are(self):
        w = self.connect()
        self.assertEqual(self.hello(w, token=TOKEN, id="install-1")["type"], "welcome")
        w.send_json({"type": "hello", "v": 2, "token": "WRONG", "id": "install-2"})
        time.sleep(0.1)
        self.assertEqual(self.b.clients[self.b.sock]["id"], "install-1")
        self.assertTrue(self.b.up)

    def test_extension_id_pin_rejects_other_extensions(self):
        b = nb.Bridge(0, token=TOKEN, ext_ids=["a" * 32], connect_grace=0, ping_interval=60)
        try:
            for ch, want in (("b", 403), ("a", 101)):
                w = WS(b.port, origin="chrome-extension://" + ch * 32)
                self.assertEqual(w.status, want)
                w.close()
        finally:
            b.close()

    def test_connection_cap(self):
        b = nb.Bridge(0, token=TOKEN, max_conns=3, connect_grace=0, ping_interval=60)
        socks = []
        try:
            for _ in range(3):
                socks.append(WS(b.port))
            extra = WS(b.port)
            self.assertEqual(extra.status, 503)
            extra.close()
        finally:
            for s in socks:
                s.close()
            b.close()


class Pairing(unittest.TestCase):
    def test_the_daemon_pairs_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bridge_token")
            old = {k: os.environ.pop(k, None) for k in ("NIMBUS_BRIDGE_TOKEN", "NIMBUS_BRIDGE_OPEN")}
            try:
                logs = []
                t = nb.ensure_token(p, log=logs.append)
                self.assertIsNotNone(t)
                self.assertEqual(len(nb.normalise_token(t)), 12)
                self.assertEqual(nb.load_token(p), t)
                self.assertEqual(nb.ensure_token(p), t, "stable across restarts")
                if os.name == "posix":
                    self.assertEqual(os.stat(p).st_mode & 0o077, 0, "the code file is private to the user")
                self.assertTrue(any("pairing code" in x for x in logs))
                self.assertNotIn(t, " ".join(logs), "the code itself is never logged")
                os.environ["NIMBUS_BRIDGE_OPEN"] = "1"
                os.remove(p)
                self.assertIsNone(nb.ensure_token(p), "explicit opt-out keeps the old open behaviour")
            finally:
                for k, v in old.items():
                    if v is not None:
                        os.environ[k] = v
                    else:
                        os.environ.pop(k, None)

    def test_token_comparison_is_constant_time_helper(self):
        import inspect
        self.assertIn("compare_digest", inspect.getsource(nb.tokens_match))

    def test_codes_have_enough_entropy_and_do_not_repeat(self):
        codes = {nb.new_token() for _ in range(200)}
        self.assertEqual(len(codes), 200)
        self.assertTrue(all(len(nb.normalise_token(c)) == 12 for c in codes))


if __name__ == "__main__":
    unittest.main()
