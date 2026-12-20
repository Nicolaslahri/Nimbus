"""Web Push: VAPID, RFC 8291 encryption, subscription registry, sender, notifier. No network."""
import json
import os
import stat
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature  # noqa: E402

from phone import push  # noqa: E402

d = push.b64u_decode
GOOD = "https://fcm.googleapis.com/fcm/send/abc123"


def make_sub(endpoint=GOOD):
    key = ec.generate_private_key(ec.SECP256R1())
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = os.urandom(16)
    return key, auth, {"endpoint": endpoint, "keys": {"p256dh": push.b64u(pub), "auth": push.b64u(auth)}}


class Recorder:
    def __init__(self, statuses=(201,)):
        self.calls, self.statuses = [], list(statuses)

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, headers, body))
        st = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return st, {}


class Encryption(unittest.TestCase):
    def test_rfc8291_vector(self):
        """Appendix A of RFC 8291, byte for byte."""
        asp = ec.derive_private_key(int.from_bytes(d("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
        out = push.encrypt_payload(
            b"When I grow up, I want to be a watermelon",
            d("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"),
            d("BTBZMqHH6r4Tts7J_aSIgg"), salt=d("DGv6ra1nlYgDCS1FRnbzlw"), as_private=asp)
        want = ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_"
                "yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
        self.assertEqual(push.b64u(out), want)

    def test_roundtrip_and_fresh_salt(self):
        key, auth, sub = make_sub()
        pub, a = d(sub["keys"]["p256dh"]), auth
        one = push.encrypt_payload(b"hello", pub, a)
        two = push.encrypt_payload(b"hello", pub, a)
        self.assertNotEqual(one, two)
        self.assertEqual(push.decrypt_payload(one, key, a), b"hello")

    def test_tamper_fails(self):
        key, auth, sub = make_sub()
        body = bytearray(push.encrypt_payload(b"hello", d(sub["keys"]["p256dh"]), auth))
        body[-1] ^= 1
        with self.assertRaises(Exception):
            push.decrypt_payload(bytes(body), key, auth)

    def test_rejects_bad_keys_and_big_payload(self):
        _, auth, sub = make_sub()
        with self.assertRaises(ValueError):
            push.encrypt_payload(b"x", b"\x01" * 65, auth)
        with self.assertRaises(ValueError):
            push.encrypt_payload(b"x", d(sub["keys"]["p256dh"]), b"short")
        with self.assertRaises(ValueError):
            push.encrypt_payload(b"x" * 4000, d(sub["keys"]["p256dh"]), auth)


class VapidTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "v.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_persisted_private_and_stable(self):
        v1 = push.Vapid(self.path)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        v2 = push.Vapid(self.path)
        self.assertEqual(v1.public_key, v2.public_key)
        self.assertEqual(len(d(v1.public_key)), 65)

    def test_jwt_verifies(self):
        v = push.Vapid(self.path, "mailto:me@example.com")
        header = v.authorization("https://fcm.googleapis.com/fcm/send/xyz", now=1000)
        self.assertTrue(header.startswith("vapid t="))
        jwt, k = header[len("vapid t="):].split(", k=")
        self.assertEqual(k, v.public_key)
        h, c, s = jwt.split(".")
        claims = json.loads(d(c))
        self.assertEqual(claims["aud"], "https://fcm.googleapis.com")
        self.assertEqual(claims["sub"], "mailto:me@example.com")
        self.assertEqual(claims["exp"], 1000 + 12 * 3600)
        raw = d(s)
        self.assertEqual(len(raw), 64)
        pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), d(k))
        pub.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                   f"{h}.{c}".encode(), ec.ECDSA(hashes.SHA256()))

    def test_corrupt_key_file_regenerates(self):
        with open(self.path, "w") as fh:
            fh.write("not json")
        self.assertEqual(len(d(push.Vapid(self.path).public_key)), 65)


class Subscriptions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "s.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_endpoint_allowlist(self):
        ok = ["https://fcm.googleapis.com/x", "https://updates.push.services.mozilla.com/wpush/v2/x",
              "https://web.push.apple.com/x", "https://wns2-par02p.notify.windows.com/x"]
        bad = ["http://fcm.googleapis.com/x", "https://evil.com/x", "https://fcm.googleapis.com.evil.com/x",
               "https://127.0.0.1/x", "https://192.168.0.62/x", "https://user:pw@fcm.googleapis.com/x",
               "https://localhost/x", "file:///etc/passwd", "", "https://" + "a" * 1100 + ".push.apple.com/"]
        for e in ok:
            self.assertTrue(push.endpoint_allowed(e), e)
        for e in bad:
            self.assertFalse(push.endpoint_allowed(e), e)

    def test_validation(self):
        _, _, sub = make_sub()
        push.validate_subscription(sub)
        for broken in (None, {}, {"endpoint": GOOD}, {"endpoint": GOOD, "keys": {"p256dh": "AAAA", "auth": "AAAA"}},
                       {"endpoint": GOOD, "keys": {"p256dh": sub["keys"]["p256dh"], "auth": "AAAA"}},
                       {"endpoint": "https://evil.com", "keys": sub["keys"]}):
            with self.assertRaises(push.SubscriptionError):
                push.validate_subscription(broken)

    def test_store_roundtrip_mode_and_cap(self):
        st = push.SubscriptionStore(self.path, max_devices=2)
        st.put("dev1", make_sub()[2], "Mozilla/5.0 (Linux; Android 14)")
        st.put("dev2", make_sub()[2], "Mozilla/5.0 (iPhone; CPU iPhone OS 17)")
        with self.assertRaises(push.SubscriptionError):
            st.put("dev3", make_sub()[2])
        st.put("dev1", make_sub()[2])  # replacing is not a new device
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        again = push.SubscriptionStore(self.path)
        self.assertEqual(len(again), 2)
        self.assertEqual(again.get("dev2")["platform"], "ios")
        self.assertTrue(again.remove("dev1"))
        self.assertFalse(again.remove("dev1"))
        self.assertEqual(len(push.SubscriptionStore(self.path)), 1)


class Payload(unittest.TestCase):
    def test_minimal_and_content_free(self):
        for kind in push.KINDS:
            p = push.build_payload(kind, "abc")
            self.assertEqual(set(p) - {"id"}, {"v", "k", "title", "body", "ts"})
        self.assertEqual(push.build_payload("confirm", "c1", extreme=True)["x"], 1)
        self.assertNotIn("x", push.build_payload("confirm", "c1"))
        self.assertEqual(len(push.build_payload("done", "z" * 500)["id"]), 64)
        with self.assertRaises(ValueError):
            push.build_payload("bogus")


class Sender(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = push.SubscriptionStore(os.path.join(self.tmp.name, "s.json"))
        self.vapid = push.Vapid(os.path.join(self.tmp.name, "v.json"))
        self.key, self.auth, sub = make_sub()
        self.store.put("dev", sub)

    def tearDown(self):
        self.tmp.cleanup()

    def sender(self, rec):
        return push.WebPushSender(self.vapid, self.store, rec, sleep=lambda s: None)

    def test_send_headers_and_decryptable(self):
        rec = Recorder([201])
        res = self.sender(rec).send("dev", push.build_payload("confirm", "c1"), ttl=120, topic="confirm:c1")
        self.assertTrue(res.ok)
        url, h, body = rec.calls[0]
        self.assertEqual(url, GOOD)
        self.assertEqual(h["Content-Encoding"], "aes128gcm")
        self.assertEqual(h["TTL"], "120")
        self.assertEqual(h["Urgency"], "high")
        self.assertLessEqual(len(h["Topic"]), 32)
        self.assertTrue(h["Authorization"].startswith("vapid t="))
        self.assertEqual(json.loads(push.decrypt_payload(body, self.key, self.auth))["k"], "confirm")
        self.assertNotIn(b"confirm", body)  # ciphertext, not JSON

    def test_gone_subscription_removed(self):
        for code in (404, 410):
            self.store.put("dev", make_sub()[2])
            res = self.sender(Recorder([code])).send("dev", push.build_payload("done"))
            self.assertTrue(res.removed)
            self.assertIsNone(self.store.get("dev"))

    def test_retries_then_gives_up(self):
        rec = Recorder([503, 503, 201])
        self.assertTrue(self.sender(rec).send("dev", push.build_payload("done")).ok)
        self.assertEqual(len(rec.calls), 3)
        rec = Recorder([500])
        res = self.sender(rec).send("dev", push.build_payload("done"))
        self.assertFalse(res.ok)
        self.assertEqual(len(rec.calls), 3)
        self.assertIsNotNone(self.store.get("dev"))  # transient failure keeps it

    def test_transport_exception_is_contained(self):
        def boom(*a):
            raise OSError("down")
        res = self.sender(boom).send("dev", push.build_payload("done"))
        self.assertFalse(res.ok)
        self.assertEqual(res.error, "OSError")

    def test_unknown_device(self):
        self.assertFalse(self.sender(Recorder()).send("nobody", push.build_payload("done")).ok)


class NotifierTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = [1000.0]
        self.rec = Recorder([201])
        self.fg = set()

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, **cfg):
        cfg.setdefault("enabled", True)
        n = push.Notifier(self.tmp.name, cfg, transport=self.rec, clock=lambda: self.now[0],
                          foreground=lambda: self.fg, start_worker=False)
        n.sender._sleep = lambda s: None
        n.store.put("dev1", make_sub()[2])
        return n

    def drain(self, n):
        out = []
        while not n._q.empty():
            out.append(n._q.get_nowait())
        return out

    def test_off_by_default(self):
        n = push.Notifier(self.tmp.name, None, transport=self.rec, start_worker=False)
        n.handle_event({"t": "confirm", "id": "c1"})
        self.assertTrue(n._q.empty())
        with self.assertRaises(push.SubscriptionError):
            n.subscribe("dev1", make_sub()[2])

    def test_events_map_to_kinds(self):
        n = self.make()
        n.handle_event({"t": "confirm", "id": "c1", "extreme": True, "summary": "delete everything"})
        n.handle_event({"t": "review", "id": "r1"})
        n.handle_event({"t": "error", "id": "e1"})
        self.assertEqual(self.drain(n), [("confirm", "c1", True), ("review", "r1", False), ("error", "e1", False)])

    def test_done_only_for_long_tasks(self):
        n = self.make(min_task_s=20)
        n.handle_event({"t": "state", "state": "thinking"})
        self.now[0] += 5
        n.handle_event({"t": "state", "state": "done"})
        self.assertEqual(self.drain(n), [])
        n.handle_event({"t": "state", "state": "acting"})
        self.now[0] += 45
        n.handle_event({"t": "state", "state": "done"})
        self.assertEqual(self.drain(n), [("done", None, False)])
        n.handle_event({"t": "state", "state": "done"})  # no task running: nothing
        self.assertEqual(self.drain(n), [])

    def test_error_state_after_task(self):
        n = self.make()
        n.handle_event({"t": "state", "state": "acting"})
        self.now[0] += 1
        n.handle_event({"t": "state", "state": "error"})
        self.assertEqual(self.drain(n), [("error", None, False)])

    def test_dedup_and_kind_toggle(self):
        n = self.make(kinds={"confirm": True, "review": False, "done": True, "error": True})
        n.handle_event({"t": "confirm", "id": "c1"})
        n.handle_event({"t": "confirm", "id": "c1"})
        n.handle_event({"t": "review", "id": "r1"})
        self.assertEqual(len(self.drain(n)), 1)
        self.now[0] += 10
        n.handle_event({"t": "confirm", "id": "c1"})
        self.assertEqual(len(self.drain(n)), 1)

    def test_queue_is_bounded(self):
        n = self.make()
        for i in range(200):
            n.handle_event({"t": "confirm", "id": f"c{i}"})
        self.assertEqual(n._q.qsize(), 64)
        self.assertEqual(n.stats["dropped"], 136)

    def test_deliver_skips_foreground_device(self):
        n = self.make()
        n.store.put("dev2", make_sub()[2])
        self.fg = {"dev1"}
        res = n.deliver("confirm", "c1")
        self.assertEqual([r.device_id for r in res], ["dev2"])
        self.fg = set()
        n.config.skip_when_foreground = False
        self.assertEqual(len(n.deliver("confirm", "c1")), 2)

    def test_forget_device_on_revoke(self):
        n = self.make()
        n.forget_device("dev1")
        self.assertEqual(n.deliver("done"), [])

    def test_worker_delivers_in_background(self):
        n = push.Notifier(self.tmp.name, {"enabled": True}, transport=self.rec)
        n.store.put("dev1", make_sub()[2])
        n.handle_event({"t": "confirm", "id": "c9"})
        for _ in range(100):
            if self.rec.calls:
                break
            time.sleep(0.02)
        n.close()
        self.assertEqual(len(self.rec.calls), 1)

    def test_ntfy_called_with_same_minimal_payload(self):
        seen = []

        class Fake:
            def publish(self, kind, payload):
                seen.append((kind, payload))
        n = self.make()
        n.ntfy = Fake()
        n.deliver("done", "t1")
        self.assertEqual(seen[0][0], "done")
        self.assertEqual(set(seen[0][1]), {"v", "k", "title", "body", "ts", "id"})

    def test_api_router(self):
        n = self.make()
        _, _, sub = make_sub()
        self.assertEqual(n.handle_api("POST", "/api/push/subscribe", "dev9", {"subscription": sub})[0], 200)
        st = n.handle_api("GET", "/api/push/status", "dev9")[1]
        self.assertTrue(st["subscribed"])
        self.assertEqual(st["public_key"], n.vapid.public_key)
        self.assertIn("Google", st["disclosure"])
        self.assertEqual(n.handle_api("POST", "/api/push/subscribe", "dev9", {"subscription": {"endpoint": "https://evil.com"}})[0], 400)
        code, body = n.handle_api("POST", "/api/push/test", "dev9")
        self.assertEqual((code, body["ok"]), (200, True))
        self.assertEqual(n.handle_api("POST", "/api/push/unsubscribe", "dev9")[1]["removed"], True)
        self.assertEqual(n.handle_api("GET", "/api/push/nope", "dev9")[0], 404)
        n.config.enabled = False
        self.assertEqual(n.handle_api("POST", "/api/push/test", "dev9")[0], 409)


class ConfigTests(unittest.TestCase):
    def test_from_dict_defensive(self):
        self.assertFalse(push.PushConfig.from_dict(None).enabled)
        c = push.PushConfig.from_dict({"enabled": 1, "min_task_s": "oops", "kinds": {"done": False}, "ntfy": "x"})
        self.assertTrue(c.enabled)
        self.assertEqual(c.min_task_s, 20.0)
        self.assertEqual(c.kinds, {"confirm": True, "review": True, "done": False, "error": True})
        self.assertEqual(c.ntfy, {})


if __name__ == "__main__":
    unittest.main()
