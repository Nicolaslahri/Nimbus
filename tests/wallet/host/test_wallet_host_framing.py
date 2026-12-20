# SPDX-License-Identifier: MIT
"""Native host: framing, validation, refusal paths, replay, no payload leakage, real service round trip."""
import io
import json
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from wallet.host import nimbus_native_host as H  # noqa: E402
from tests.winpaths import wallet_endpoint  # noqa: E402

NONCE = "n" * 24
SECRET = "CANARY-secret-9f3a7c!"


def frame(obj, raw=None):
    body = raw if raw is not None else json.dumps(obj).encode()
    return struct.pack("=I", len(body)) + body


def unframe_all(data):
    out, i = [], 0
    while i < len(data):
        (n,) = struct.unpack("=I", data[i:i + 4])
        out.append(json.loads(data[i + 4:i + 4 + n]))
        i += 4 + n
    return out


def fill(**kw):
    m = {"type": "fill", "nonce": NONCE, "origin": "https://www.blinkit.com", "frame_url": "https://www.blinkit.com/login",
         "role": "password", "tab": 3, "frame": 0}
    m.update(kw)
    return m


class SvcError(Exception):
    def __init__(self, code, reason=None):
        super().__init__("service said CANARY-text " + code)
        self.code, self.reason = code, reason


class FakeService:
    def __init__(self, result=None, exc=None):
        self.calls, self.result, self.exc = [], result, exc

    def __call__(self, method, **p):
        self.calls.append((method, p))
        if self.exc:
            raise self.exc
        return dict(self.result if self.result is not None else {"value": SECRET})


def run(messages, svc=None, raw=None):
    svc = svc or FakeService()
    stdin = io.BytesIO(raw if raw is not None else b"".join(frame(m) for m in messages))
    stdout = io.BytesIO()
    code = H.serve(H.Host(svc), stdin, stdout)
    return code, unframe_all(stdout.getvalue()), svc


class Framing(unittest.TestCase):
    def test_roundtrip(self):
        buf = io.BytesIO(frame({"a": "bé"}))
        self.assertEqual(H.read_message(buf), {"a": "bé"})
        self.assertIs(H.read_message(buf), H.EOF)

    def test_native_endian_length_prefix(self):
        self.assertEqual(bytes(H.encode_message({"x": 1}))[:4], struct.pack("=I", len(b'{"x":1}')))

    def test_oversize_is_fatal_and_not_read(self):
        stream = io.BytesIO(struct.pack("=I", H.MAX_IN + 1) + b"x" * 10)
        with self.assertRaises(H.FrameError) as cm:
            H.read_message(stream)
        self.assertTrue(cm.exception.fatal)

    def test_short_header_and_body_fatal(self):
        for data in (b"\x01\x00", struct.pack("=I", 10) + b"abc"):
            with self.assertRaises(H.FrameError) as cm:
                H.read_message(io.BytesIO(data))
            self.assertTrue(cm.exception.fatal)

    def test_bad_json_is_not_fatal_and_loop_continues(self):
        code, replies, svc = run([], raw=frame(None, raw=b"{nope") + frame({"type": "ping"}))
        self.assertEqual(code, 0)
        self.assertEqual(replies[0]["error"], "bad_request")
        self.assertTrue(replies[1]["pong"])

    def test_invalid_utf8(self):
        code, replies, _ = run([], raw=frame(None, raw=b"\xff\xfe"))
        self.assertEqual(replies[0]["error"], "bad_request")

    def test_oversize_request_gets_error_then_exit_1(self):
        code, replies, svc = run([], raw=struct.pack("=I", H.MAX_IN + 1))
        self.assertEqual(code, 1)
        self.assertEqual(replies[0]["error"], "bad_request")
        self.assertEqual(svc.calls, [])

    def test_reply_too_large_refused(self):
        with self.assertRaises(H.FrameError):
            H.encode_message({"v": "x" * H.MAX_OUT})

    def test_write_message_wipes_buffer(self):
        seen = {}
        orig = H.wipe
        H.wipe = lambda b: (seen.setdefault("copy", bytes(b)), orig(b), seen.setdefault("after", bytes(b)))
        try:
            H.write_message(io.BytesIO(), {"value": SECRET})
        finally:
            H.wipe = orig
        self.assertIn(SECRET.encode(), seen["copy"])
        self.assertEqual(set(seen["after"]), {0})


class Validation(unittest.TestCase):
    def check_bad(self, msg):
        _, replies, svc = run([msg])
        self.assertEqual(replies[0]["ok"], False, msg)
        self.assertEqual(replies[0]["error"], "bad_request", msg)
        self.assertEqual(svc.calls, [], msg)

    def test_bad_shapes_never_reach_service(self):
        for m in ([], "x", 5, None, {}, {"type": "nope"}, {"type": "fill"},
                  fill(nonce="short"), fill(nonce="a b" + "c" * 20), fill(nonce=5), fill(origin=""), fill(origin="x" * 301),
                  fill(frame_url=""), fill(role="cvv"), fill(role=None), fill(tab="3"), fill(tab=True), fill(tab=-1),
                  fill(frame=2**40), fill(extra="x"), {"type": "ping", "extra": 1}, fill(id=[1]), fill(id={"a": 1})):
            self.check_bad(m)

    def test_fill_forwards_exact_params_only(self):
        _, replies, svc = run([fill(id=7)])
        self.assertEqual(replies, [{"ok": True, "value": SECRET, "id": 7}])
        method, p = svc.calls[0]
        self.assertEqual(method, "release_fill")
        self.assertEqual(set(p), {"nonce", "origin", "frame_url", "role", "tab", "frame"})

    def test_top_origin_is_forwarded_and_validated(self):
        _, replies, svc = run([fill(top_origin="https://shop.example")])
        self.assertEqual(svc.calls[0][1]["top_origin"], "https://shop.example")
        for bad in ("", 5, "x" * 301, ["a"]):
            self.check_bad(fill(top_origin=bad))

    def test_ping_needs_no_service(self):
        _, replies, svc = run([{"type": "ping", "id": "a"}])
        self.assertEqual(replies, [{"ok": True, "pong": True, "protocol": 1, "id": "a"}])
        self.assertEqual(svc.calls, [])

    def test_all_wallet_roles_accepted(self):
        from wallet.models import FillRole
        self.assertEqual(H._ROLES, {r.value for r in FillRole})


class Refusals(unittest.TestCase):
    def test_service_error_codes_pass_through_without_text(self):
        for code in ("locked", "not_approved", "origin_refused", "not_found"):
            _, replies, _ = run([fill()], FakeService(exc=SvcError(code, "embedded_domain" if code == "origin_refused" else None)))
            self.assertEqual(replies[0]["error"], code)
            self.assertNotIn("CANARY", json.dumps(replies))
        _, replies, _ = run([fill()], FakeService(exc=SvcError("origin_refused", "embedded_domain")))
        self.assertEqual(replies[0]["reason"], "embedded_domain")

    def test_unknown_code_and_hostile_reason_are_dropped(self):
        _, replies, _ = run([fill()], FakeService(exc=SvcError("weird", "CANARY with spaces")))
        self.assertEqual(replies[0], {"ok": False, "error": "error"})

    def test_service_down(self):
        _, replies, _ = run([fill()], FakeService(exc=ConnectionError("CANARY path /run/x")))
        self.assertEqual(replies[0]["error"], "unavailable")
        self.assertNotIn("CANARY", json.dumps(replies))

    def test_arbitrary_exception_is_generic(self):
        _, replies, _ = run([fill()], FakeService(exc=RuntimeError("CANARY boom")))
        self.assertEqual(replies[0], {"ok": False, "error": "error"})

    def test_missing_value_is_error_not_success(self):
        _, replies, _ = run([fill()], FakeService(result={"other": 1}))
        self.assertEqual(replies[0]["error"], "error")

    def test_nonce_replay_refused_locally(self):
        svc = FakeService()
        _, replies, _ = run([fill(), fill()], svc)
        self.assertTrue(replies[0]["ok"])
        self.assertEqual(replies[1]["error"], "nonce_replayed")
        self.assertEqual(len(svc.calls), 1)

    def test_nonce_consumed_even_when_service_refuses(self):
        svc = FakeService(exc=SvcError("locked"))
        _, replies, _ = run([fill(), fill()], svc)
        self.assertEqual([r["error"] for r in replies], ["locked", "nonce_replayed"])
        self.assertEqual(len(svc.calls), 1)

    def test_seen_cache_is_bounded(self):
        h = H.Host(FakeService())
        for i in range(H.SEEN_CAP + 50):
            h.handle(fill(nonce=f"{i:030d}"))
        self.assertLessEqual(len(h._seen), H.SEEN_CAP)


class Caller(unittest.TestCase):
    CH = "chrome-extension://" + "a" * 32 + "/"

    def test_chrome_pinned(self):
        self.assertTrue(H.caller_allowed([self.CH], [self.CH], []))
        self.assertTrue(H.caller_allowed([self.CH, "--parent-window=123"], [self.CH], []))

    def test_other_extension_refused(self):
        self.assertFalse(H.caller_allowed(["chrome-extension://" + "b" * 32 + "/"], [self.CH], []))
        self.assertFalse(H.caller_allowed([], [self.CH], []))
        self.assertFalse(H.caller_allowed([self.CH[:-1]], [self.CH], []))

    def test_firefox_pinned(self):
        self.assertTrue(H.caller_allowed(["/path/manifest.json", "nimbus@example.org"], [], ["nimbus@example.org"]))
        self.assertFalse(H.caller_allowed(["/path/manifest.json", "evil@example.org"], [], ["nimbus@example.org"]))

    def test_no_pins_means_nobody(self):
        self.assertFalse(H.caller_allowed([self.CH], [], []))

    def test_main_refuses_without_reading_or_writing(self):
        stdin, stdout = io.BytesIO(frame({"type": "ping"})), io.BytesIO()
        code = H.main(["--chrome-origin", self.CH, "chrome-extension://" + "b" * 32 + "/"], stdin, stdout, FakeService())
        self.assertEqual(code, H.EXIT_REFUSED_CALLER)
        self.assertEqual(stdout.getvalue(), b"")
        self.assertEqual(stdin.tell(), 0)

    def test_main_allows_pinned(self):
        stdin, stdout = io.BytesIO(frame({"type": "ping"})), io.BytesIO()
        self.assertEqual(H.main(["--chrome-origin", self.CH, self.CH], stdin, stdout, FakeService()), 0)
        self.assertTrue(unframe_all(stdout.getvalue())[0]["pong"])


class NoPayloadLogging(unittest.TestCase):
    def test_module_has_no_logging_and_no_prints(self):
        src = open(H.__file__, encoding="utf-8").read()
        for bad in ("import logging", "logging.", "print(", "traceback"):
            self.assertNotIn(bad, src)

    def test_stderr_silent_on_refusals(self):
        import contextlib
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            run([fill()], FakeService(exc=SvcError("locked")))
            run([fill(role="nope")])
        self.assertEqual(err.getvalue(), "")


class RealService(unittest.TestCase):
    """Whole path with the real wallet service over a unix socket and a fake in-memory backend."""

    def test_fill_through_socket_and_refuse_when_locked(self):
        from wallet import service as S
        if not hasattr(__import__("socket"), "AF_UNIX") and not hasattr(S, "serve"):
            self.skipTest("unix sockets")
        from wallet.audit import AuditLog
        from wallet.backends.base import Locked, NotFound, SecretBuf, check_origin
        from wallet.config import Settings
        from wallet.lock import LockManager
        from wallet.models import Handle, OriginBinding

        class Mem:
            def __init__(self):
                self.state = "unlocked"
                self.bind = OriginBinding(["https://www.blinkit.com"], [])

            def status(self):
                return {"state": self.state}

            def lock(self):
                self.state = "locked"

            def hint(self, h):
                from wallet.models import MaskedHint
                return MaskedHint(h, "Blinkit: n***@example.com")

            def binding(self, h):
                return self.bind

            def get_fill(self, h, role, origin):
                if self.state != "unlocked":
                    raise Locked("locked")
                check_origin(origin, role, self.bind)
                return SecretBuf(SECRET.encode(), "password")

        with tempfile.TemporaryDirectory() as d:
            os.environ["NIMBUS_WALLET_RUNTIME"] = d
            try:
                be = Mem()
                svc = S.WalletService(be, Settings(), AuditLog(os.path.join(d, "audit.jsonl")),
                                      lock_manager=LockManager(lambda r: None, 300))
                S.write_tokens(svc, d)
                srv, _t = getattr(S, "serve", S.serve_unix)(svc, wallet_endpoint(d))
                try:
                    daemon = S.WalletClient(svc.tokens["daemon"], wallet_endpoint(d))
                    daemon.call("approve_items", task="t1", handles=["login:blinkit"])
                    transport = lambda m, **p: S.WalletClient(open(os.path.join(d, "host.token")).read(), wallet_endpoint(d)).call(m, **p)

                    def go(origin, frame_url, **kw):
                        n = daemon.call("authorize_fill", handle="login:blinkit", role="password", tab=3, frame=0, task="t1")["nonce"]
                        return H.Host(transport).handle(fill(nonce=n, origin=origin, frame_url=frame_url, **kw))

                    ok = go("https://www.blinkit.com", "https://www.blinkit.com/login")
                    self.assertEqual(ok, {"ok": True, "value": SECRET})
                    bad = go("https://www.blinkit.com.evil.test", "https://www.blinkit.com.evil.test/")
                    self.assertEqual(bad["error"], "origin_refused")
                    self.assertEqual(bad["reason"], "embedded_domain")
                    self.assertNotIn(SECRET, json.dumps(bad))
                    n = daemon.call("authorize_fill", handle="login:blinkit", role="password", tab=3, frame=0, task="t1")["nonce"]
                    be.lock()
                    locked = H.Host(transport).handle(fill(nonce=n))
                    self.assertEqual(locked["error"], "locked")
                    self.assertNotIn(SECRET, open(os.path.join(d, "audit.jsonl")).read())
                finally:
                    srv.close()
            finally:
                os.environ.pop("NIMBUS_WALLET_RUNTIME", None)

    def test_default_transport_without_service_is_unavailable(self):
        # real default transport, no token file present
        with tempfile.TemporaryDirectory() as d:
            os.environ["NIMBUS_WALLET_RUNTIME"] = d
            try:
                reply = H.Host(H.default_transport()).handle(fill())
            finally:
                os.environ.pop("NIMBUS_WALLET_RUNTIME", None)
        self.assertEqual(reply["error"], "unavailable")


if __name__ == "__main__":
    unittest.main()
