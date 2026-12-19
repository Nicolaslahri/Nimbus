"""Auth, pairing, device registry and nonce cache (phone part 2). Pure: no sockets, no Qt."""
import json
import os
import stat
import sys
import tempfile
import threading
import unittest

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from phone import auth  # noqa: E402
from phone.devices import DeviceRegistry, RegistryError, clean_name  # noqa: E402
from phone.nonce import NonceCache  # noqa: E402
from phone.pairing import MAX_BAD_ATTEMPTS, MAX_BAD_TOTAL, PairingError, PairingManager, canonical_pair  # noqa: E402


def read_json(path):
    with open(path) as f:
        return json.load(f)


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class FakePhone:
    """Behaves like the PWA: WebCrypto P-256, signatures in IEEE P1363 form."""

    def __init__(self, clock, name="Pixel 9"):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.clock, self.name, self._n = clock, name, 0
        raw = self.key.public_key().public_bytes(serialization.Encoding.X962,
                                                 serialization.PublicFormat.UncompressedPoint)
        self.pub = auth.b64u_encode(raw)
        self.id = auth.device_id_for(raw)

    def sign(self, message):
        der = self.key.sign(message, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return auth.b64u_encode(r.to_bytes(32, "big") + s.to_bytes(32, "big"))

    def nonce(self):
        self._n += 1
        return f"nonce{self._n:020d}"

    def header(self, method, path, body=b"", ts=None, nonce=None):
        ts = int(self.clock() * 1000) if ts is None else ts
        nonce = nonce or self.nonce()
        sig = self.sign(auth.canonical_request(method, path, ts, nonce, body))
        return auth.build_auth_header(self.id, ts, nonce, sig)

    def pair_proof(self, secret, name=None):
        return self.sign(canonical_pair(secret, name or self.name, self.pub))

    def confirm_sig(self, confirm_id, ok, ts=None, nonce=None):
        ts = int(self.clock() * 1000) if ts is None else ts
        nonce = nonce or self.nonce()
        return ts, nonce, self.sign(auth.canonical_confirm(self.id, confirm_id, ok, ts, nonce))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.path = os.path.join(self.tmp.name, "phone", "devices.json")
        self.reg = DeviceRegistry(self.path, max_devices=3, clock=self.clock)
        self.secret = auth.ServerSecret(os.path.join(self.tmp.name, "phone", "server.key"))
        self.au = auth.Authenticator(self.reg, self.secret.key, clock=self.clock)
        self.phone = FakePhone(self.clock)

    def pair(self, phone=None):
        phone = phone or self.phone
        return self.reg.add(phone.name, phone.pub)


class TestNonce(unittest.TestCase):
    def test_replay_and_expiry(self):
        c = Clock()
        n = NonceCache(ttl=10, clock=c)
        self.assertTrue(n.check_and_add("d", "a"))
        self.assertFalse(n.check_and_add("d", "a"))
        self.assertTrue(n.check_and_add("e", "a"))      # scoped per device
        c.advance(11)
        self.assertTrue(n.check_and_add("d", "a"))      # expired, reusable
        self.assertEqual(len(n), 1)

    def test_bounded(self):
        c = Clock()
        n = NonceCache(ttl=1000, max_entries=50, clock=c)
        for i in range(500):
            n.check_and_add("d", str(i))
        self.assertLessEqual(len(n), 50)

    def test_threads_one_winner(self):
        n = NonceCache()
        wins = []
        ts = [threading.Thread(target=lambda: wins.append(n.check_and_add("d", "x"))) for _ in range(20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sum(wins), 1)


class TestRegistry(Base):
    def test_add_persist_mode600(self):
        rec = self.pair()
        self.assertEqual(rec["id"], self.phone.id)
        self.assertEqual(len(rec["fingerprint"].split("-")), 3)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        again = DeviceRegistry(self.path, clock=self.clock)
        self.assertEqual(again.get(self.phone.id)["name"], "Pixel 9")
        data = read_json(self.path)
        self.assertNotIn("pub_raw", json.dumps(data))
        self.assertNotIn("private", json.dumps(data).lower())

    def test_list_has_no_key(self):
        self.pair()
        item = self.reg.list()[0]
        self.assertNotIn("pub", item)
        self.assertNotIn("pub_raw", item)

    def test_accepts_spki(self):
        spki = self.phone.key.public_key().public_bytes(serialization.Encoding.DER,
                                                        serialization.PublicFormat.SubjectPublicKeyInfo)
        rec = self.reg.add("x", auth.b64u_encode(spki))
        self.assertEqual(rec["id"], self.phone.id)

    def test_rejects_bad_keys(self):
        for bad in ("", "AAAA", auth.b64u_encode(b"\x04" + b"\x01" * 64), "!!!"):
            with self.assertRaises(ValueError):
                self.reg.add("x", bad)
        p384 = ec.generate_private_key(ec.SECP384R1()).public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        with self.assertRaises(ValueError):
            self.reg.add("x", auth.b64u_encode(p384))

    def test_duplicate_and_cap(self):
        self.pair()
        with self.assertRaises(RegistryError) as cm:
            self.pair()
        self.assertEqual(cm.exception.code, "already_paired")
        self.pair(FakePhone(self.clock))
        self.pair(FakePhone(self.clock))
        with self.assertRaises(RegistryError) as cm:
            self.pair(FakePhone(self.clock))
        self.assertEqual(cm.exception.code, "too_many_devices")

    def test_revoke_notifies_and_persists(self):
        self.pair()
        seen = []
        self.reg.on_revoke(seen.append)
        self.reg.on_revoke(lambda d: 1 / 0)             # broken listener must not matter
        self.assertTrue(self.reg.revoke(self.phone.id))
        self.assertEqual(seen, [self.phone.id])
        self.assertFalse(self.reg.revoke(self.phone.id))
        self.assertIsNone(DeviceRegistry(self.path).get(self.phone.id))

    def test_revoke_all(self):
        self.pair()
        self.pair(FakePhone(self.clock))
        seen = []
        self.reg.on_revoke(seen.append)
        self.assertEqual(len(self.reg.revoke_all()), 2)
        self.assertEqual(len(seen), 2)
        self.assertEqual(len(self.reg), 0)

    def test_corrupt_file_fails_closed(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write("{not json")
        reg = DeviceRegistry(self.path)
        self.assertEqual(len(reg), 0)
        self.assertTrue(os.path.exists(self.path + ".corrupt"))

    def test_tampered_entry_dropped(self):
        self.pair()
        data = read_json(self.path)
        data["devices"]["deadbeef" * 4] = data["devices"].pop(self.phone.id)  # id != hash(pub)
        with open(self.path, "w") as f:
            json.dump(data, f)
        self.assertEqual(len(DeviceRegistry(self.path)), 0)

    def test_last_seen_throttled(self):
        self.pair()
        self.clock.advance(5)
        self.reg.touch(self.phone.id)
        self.assertEqual(self.reg.get(self.phone.id)["last_seen"], self.clock())
        on_disk = read_json(self.path)["devices"][self.phone.id]["last_seen"]
        self.assertEqual(on_disk, 0.0)                   # not flushed yet
        self.clock.advance(61)
        self.reg.touch(self.phone.id)
        self.assertEqual(read_json(self.path)["devices"][self.phone.id]["last_seen"], self.clock())

    def test_name_sanitised(self):
        self.assertEqual(clean_name("<b>Bob\n</b>" + "x" * 100)[:7], "bBob/bx")
        self.assertEqual(clean_name(""), "Phone")


class TestRequestAuth(Base):
    def setUp(self):
        super().setUp()
        self.pair()

    def verify(self, header, method="POST", path="/api/task", body=b'{"a":1}', ip="100.64.0.9"):
        return self.au.verify_request(method, path, header, body, ip)

    def code(self, header, **kw):
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(header, **kw)
        return cm.exception.code

    def test_good_request(self):
        h = self.phone.header("POST", "/api/task", b'{"a":1}')
        dev = self.verify(h)
        self.assertEqual(dev["id"], self.phone.id)
        self.assertGreater(self.reg.get(self.phone.id)["last_seen"], 0)

    def test_der_signature_also_ok(self):
        ts, n = int(self.clock() * 1000), self.phone.nonce()
        der = self.phone.key.sign(auth.canonical_request("GET", "/x", ts, n), ec.ECDSA(hashes.SHA256()))
        h = auth.build_auth_header(self.phone.id, ts, n, auth.b64u_encode(der))
        self.assertEqual(self.verify(h, method="GET", path="/x", body=b"")["id"], self.phone.id)

    def test_replay_rejected(self):
        h = self.phone.header("POST", "/api/task", b'{"a":1}')
        self.verify(h)
        self.assertEqual(self.code(h), "replay")

    def test_tampered_fields(self):
        h = self.phone.header("POST", "/api/task", b'{"a":1}')
        self.assertEqual(self.code(h, body=b'{"a":2}'), "bad_signature")
        self.assertEqual(self.code(h, path="/api/other"), "bad_signature")
        self.assertEqual(self.code(h, method="GET"), "bad_signature")

    def test_query_string_is_signed(self):
        h = self.phone.header("GET", "/api/x?a=1", b"")
        self.assertEqual(self.code(h, method="GET", path="/api/x?a=2", body=b""), "bad_signature")

    def test_clock_skew(self):
        late = int((self.clock() - 61) * 1000)
        early = int((self.clock() + 61) * 1000)
        edge = int((self.clock() - 59) * 1000)
        self.assertEqual(self.code(self.phone.header("POST", "/api/task", b"b", ts=late), body=b"b"),
                         "bad_timestamp_or_nonce")
        self.assertEqual(self.code(self.phone.header("POST", "/api/task", b"b", ts=early), body=b"b"),
                         "bad_timestamp_or_nonce")
        self.verify(self.phone.header("POST", "/api/task", b"b", ts=edge), body=b"b")

    def test_expired_by_waiting(self):
        h = self.phone.header("POST", "/api/task", b"b")
        self.clock.advance(61)
        self.assertEqual(self.code(h, body=b"b"), "bad_timestamp_or_nonce")

    def test_bad_nonce_shape(self):
        h = self.phone.header("POST", "/api/task", b"", nonce="short")
        self.assertEqual(self.code(h, body=b""), "bad_timestamp_or_nonce")

    def test_unknown_and_revoked(self):
        other = FakePhone(self.clock)
        self.assertEqual(self.code(other.header("POST", "/api/task", b"")), "unknown_device")
        h = self.phone.header("POST", "/api/task", b"")
        self.reg.revoke(self.phone.id)
        self.assertEqual(self.code(h, body=b""), "unknown_device")

    def test_other_devices_key_rejected(self):
        other = FakePhone(self.clock)
        ts, n = int(self.clock() * 1000), other.nonce()
        sig = other.sign(auth.canonical_request("POST", "/api/task", ts, n, b""))
        h = auth.build_auth_header(self.phone.id, ts, n, sig)  # claims to be self.phone
        self.assertEqual(self.code(h, body=b""), "bad_signature")

    def test_bad_headers(self):
        for h in (None, "", "Bearer abc", "Nimbus-Sig d=1", "Nimbus-Sig " + "x" * 2000,
                  "Nimbus-Sig d=1, ts=1, n=2, s=3, z=9x"):
            with self.assertRaises(auth.AuthError):
                self.verify(h)

    def test_lockout_after_bad_signatures(self):
        for _ in range(5):
            h = self.phone.header("POST", "/api/task", b"b")
            self.code(h, body=b"tampered")
        h = self.phone.header("POST", "/api/task", b"b")
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(h, body=b"b")
        self.assertEqual((cm.exception.code, cm.exception.status), ("locked_out", 429))
        self.assertGreater(cm.exception.retry_after, 0)
        self.clock.advance(901)
        self.verify(self.phone.header("POST", "/api/task", b"b"), body=b"b")

    def test_rate_limit(self):
        au = auth.Authenticator(self.reg, self.secret.key, clock=self.clock,
                                throttle=auth.Throttle(rate=5, clock=self.clock))
        for _ in range(5):
            au.verify_request("GET", "/s", self.phone.header("GET", "/s"), b"", "1.2.3.4")
        with self.assertRaises(auth.AuthError) as cm:
            au.verify_request("GET", "/s", self.phone.header("GET", "/s"), b"", "1.2.3.4")
        self.assertEqual((cm.exception.code, cm.exception.status), ("rate_limited", 429))
        # a different device on another address is unaffected by this one's limit
        other = FakePhone(self.clock)
        self.pair(other)
        au.verify_request("GET", "/s", other.header("GET", "/s"), b"", "5.6.7.8")

    def test_attacker_cannot_burn_victim_nonce(self):
        n = self.phone.nonce()
        forged = auth.build_auth_header(self.phone.id, int(self.clock() * 1000), n, auth.b64u_encode(b"x" * 64))
        self.code(forged, body=b"")
        good = self.phone.header("POST", "/api/task", b"", nonce=n)
        self.verify(good, body=b"")


class TestTicketAndChallenge(Base):
    def setUp(self):
        super().setUp()
        self.pair()

    def test_ticket_roundtrip_single_use(self):
        t = self.au.issue_ticket(self.phone.id)
        self.assertEqual(self.au.redeem_ticket(t, "1.1.1.1")["id"], self.phone.id)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.redeem_ticket(t, "1.1.1.1")
        self.assertEqual(cm.exception.code, "replay")

    def test_ticket_expiry(self):
        t = self.au.issue_ticket(self.phone.id)
        self.clock.advance(31)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.redeem_ticket(t)
        self.assertEqual(cm.exception.code, "ticket_expired")

    def test_ticket_forgery(self):
        t = self.au.issue_ticket(self.phone.id)
        payload, _, mac = t.partition(".")
        other = auth.Authenticator(self.reg, b"k" * 32, clock=self.clock)  # different server secret
        for bad in (t[:-2] + "AA", payload + "." + auth.b64u_encode(b"z" * 32), "x", "", other.issue_ticket(self.phone.id)):
            with self.assertRaises(auth.AuthError) as cm:
                self.au.redeem_ticket(bad)
            self.assertEqual(cm.exception.code, "bad_ticket")

    def test_ticket_for_revoked_device(self):
        t = self.au.issue_ticket(self.phone.id)
        self.reg.revoke(self.phone.id)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.redeem_ticket(t)
        self.assertEqual(cm.exception.code, "unknown_device")

    def test_challenge(self):
        ch = self.au.new_challenge()
        sig = self.phone.sign(auth.canonical_challenge(self.phone.id, ch))
        self.assertEqual(self.au.verify_challenge(self.phone.id, ch, sig)["id"], self.phone.id)
        with self.assertRaises(auth.AuthError):
            self.au.verify_challenge(self.phone.id, ch, self.phone.sign(b"other"))
        self.clock.advance(31)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.verify_challenge(self.phone.id, ch, sig)
        self.assertEqual(cm.exception.code, "challenge_expired")

    def test_challenge_not_transferable_between_devices(self):
        other = FakePhone(self.clock)
        self.pair(other)
        ch = self.au.new_challenge()
        sig = other.sign(auth.canonical_challenge(other.id, ch))
        with self.assertRaises(auth.AuthError):
            self.au.verify_challenge(self.phone.id, ch, sig)


class TestFreshConfirm(Base):
    def setUp(self):
        super().setUp()
        self.pair()

    def test_fresh_ok(self):
        ts, n, sig = self.phone.confirm_sig("c1", True)
        self.assertEqual(self.au.verify_confirm(self.phone.id, "c1", True, ts, n, sig)["id"], self.phone.id)

    def test_stale_over_30s(self):
        ts, n, sig = self.phone.confirm_sig("c1", True)
        self.clock.advance(31)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.verify_confirm(self.phone.id, "c1", True, ts, n, sig)
        self.assertEqual(cm.exception.code, "stale_signature")

    def test_bound_to_confirm_id_and_answer(self):
        ts, n, sig = self.phone.confirm_sig("c1", False)
        for cid, ok in (("c2", False), ("c1", True)):
            with self.assertRaises(auth.AuthError) as cm:
                self.au.verify_confirm(self.phone.id, cid, ok, ts, n, sig)
            self.assertEqual(cm.exception.code, "bad_signature")

    def test_replay(self):
        ts, n, sig = self.phone.confirm_sig("c1", True)
        self.au.verify_confirm(self.phone.id, "c1", True, ts, n, sig)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.verify_confirm(self.phone.id, "c1", True, ts, n, sig)
        self.assertEqual(cm.exception.code, "replay")

    def test_request_signature_is_not_a_confirm_signature(self):
        ts, n = int(self.clock() * 1000), self.phone.nonce()
        sig = self.phone.sign(auth.canonical_request("POST", "/api/confirm", ts, n, b""))
        with self.assertRaises(auth.AuthError):
            self.au.verify_confirm(self.phone.id, "c1", True, ts, n, sig)


class TestPairing(Base):
    def setUp(self):
        super().setUp()
        self.pm = PairingManager(self.reg, clock=self.clock)

    def submit(self, secret, phone=None, name=None, proof=None):
        phone = phone or self.phone
        return self.pm.submit(secret, phone.pub, name or phone.name, proof or phone.pair_proof(secret, name))

    def test_happy_path(self):
        events = []
        self.pm.on_event(lambda e, p: events.append((e, p)))
        w = self.pm.start()
        self.assertTrue(self.pm.is_open())
        self.assertEqual(self.pm.seconds_left(), 300)
        r = self.submit(w["secret"])
        self.assertFalse(self.pm.is_open())              # single use
        self.assertEqual(self.reg.get(self.phone.id), None)   # not registered before approval
        self.assertEqual(self.pm.status(r["request_id"], r["poll_token"]), {"state": "pending"})
        card = self.pm.pending()[0]
        self.assertEqual((card["name"], card["fingerprint"]), ("Pixel 9", r["fingerprint"]))
        self.assertNotIn(w["secret"], json.dumps(card))
        rec = self.pm.approve(r["request_id"])
        self.assertEqual(rec["id"], self.phone.id)
        self.assertEqual(self.pm.status(r["request_id"], r["poll_token"]),
                         {"state": "approved", "device_id": self.phone.id})
        self.assertEqual([e for e, _ in events], ["window_open", "pending", "approved"])
        # paired device can now make signed requests
        self.au.verify_request("GET", "/api/me", self.phone.header("GET", "/api/me"), b"", "127.0.0.1")

    def test_window_expires_after_5_min(self):
        w = self.pm.start()
        self.clock.advance(301)
        self.assertFalse(self.pm.is_open())
        with self.assertRaises(PairingError) as cm:
            self.submit(w["secret"])
        self.assertEqual(cm.exception.code, "pairing_failed")

    def test_secret_single_use(self):
        w = self.pm.start()
        self.submit(w["secret"])
        with self.assertRaises(PairingError):
            self.submit(w["secret"], phone=FakePhone(self.clock))

    def test_one_source_guessing_cannot_close_the_window(self):
        # a stranger on the tailnet must not be able to kill the owner's QR with a few wrong guesses
        w = self.pm.start()
        for _ in range(MAX_BAD_ATTEMPTS * 4):
            with self.assertRaises(PairingError) as cm:
                self.pm.submit("nope", self.phone.pub, "x", "p", source="100.64.0.9")
            self.assertEqual(cm.exception.code, "pairing_failed")
        self.assertTrue(self.pm.is_open())
        with self.assertRaises(PairingError):                      # the guesser itself is ignored from now on, even with the right secret
            self.pm.submit(w["secret"], self.phone.pub, self.phone.name, self.phone.pair_proof(w["secret"]),
                           source="100.64.0.9")
        r = self.pm.submit(w["secret"], self.phone.pub, self.phone.name, self.phone.pair_proof(w["secret"]),
                           source="100.64.0.2")                    # the owner's phone still pairs
        self.assertIn("request_id", r)

    def test_many_sources_together_still_close_the_window(self):
        w = self.pm.start()
        for i in range(MAX_BAD_TOTAL):
            with self.assertRaises(PairingError):
                self.pm.submit("nope", self.phone.pub, "x", "p", source=f"100.64.1.{i}")
        self.assertFalse(self.pm.is_open())
        with self.assertRaises(PairingError):
            self.submit(w["secret"])

    def test_no_window_is_same_error_as_wrong_secret(self):
        with self.assertRaises(PairingError) as cm:
            self.submit("whatever")
        self.assertEqual(cm.exception.code, "pairing_failed")

    def test_proof_of_possession_required(self):
        w = self.pm.start()
        thief = FakePhone(self.clock)
        with self.assertRaises(PairingError) as cm:      # signs with a key that is not the submitted one
            self.pm.submit(w["secret"], self.phone.pub, "x", thief.pair_proof(w["secret"], "x"))
        self.assertEqual(cm.exception.code, "bad_proof")
        with self.assertRaises(PairingError) as cm:      # proof bound to name
            self.pm.submit(w["secret"], self.phone.pub, "other", self.phone.pair_proof(w["secret"], "x"))
        self.assertEqual(cm.exception.code, "bad_proof")

    def test_bad_key(self):
        w = self.pm.start()
        with self.assertRaises(PairingError) as cm:
            self.pm.submit(w["secret"], "AAAA", "x", "AAAA")
        self.assertEqual(cm.exception.code, "bad_key")

    def test_deny(self):
        w = self.pm.start()
        r = self.submit(w["secret"])
        self.assertTrue(self.pm.deny(r["request_id"]))
        self.assertEqual(self.pm.status(r["request_id"], r["poll_token"])["state"], "denied")
        with self.assertRaises(PairingError):
            self.pm.approve(r["request_id"])
        self.assertEqual(len(self.reg), 0)

    def test_approval_expires(self):
        w = self.pm.start()
        r = self.submit(w["secret"])
        self.clock.advance(121)
        self.assertEqual(self.pm.pending(), [])
        self.assertEqual(self.pm.status(r["request_id"], r["poll_token"])["state"], "expired")
        with self.assertRaises(PairingError):
            self.pm.approve(r["request_id"])

    def test_poll_token_required(self):
        w = self.pm.start()
        r = self.submit(w["secret"])
        with self.assertRaises(PairingError):
            self.pm.status(r["request_id"], "guess")
        with self.assertRaises(PairingError):
            self.pm.status("nope", r["poll_token"])

    def test_cannot_approve_twice_or_unknown(self):
        w = self.pm.start()
        r = self.submit(w["secret"])
        self.pm.approve(r["request_id"])
        with self.assertRaises(PairingError):
            self.pm.approve(r["request_id"])
        with self.assertRaises(PairingError):
            self.pm.approve("unknown")

    def test_full_registry(self):
        for _ in range(3):
            self.pair(FakePhone(self.clock))
        with self.assertRaises(PairingError) as cm:
            self.pm.start()
        self.assertEqual(cm.exception.code, "too_many_devices")

    def test_already_paired_device(self):
        self.pair()
        w = self.pm.start()
        with self.assertRaises(PairingError) as cm:
            self.submit(w["secret"])
        self.assertEqual(cm.exception.code, "already_paired")

    def test_cancel(self):
        w = self.pm.start()
        self.pm.cancel()
        with self.assertRaises(PairingError):
            self.submit(w["secret"])

    def test_restart_replaces_secret(self):
        a = self.pm.start()
        b = self.pm.start()
        self.assertNotEqual(a["secret"], b["secret"])
        with self.assertRaises(PairingError):
            self.submit(a["secret"])

    def test_qr_payload_secret_in_fragment(self):
        url = PairingManager.qr_payload("https://pc.tail1234.ts.net/", "SEC", "AB:CD")
        self.assertEqual(url, "https://pc.tail1234.ts.net/pair#s=SEC&f=AB%3ACD")
        self.assertNotIn("SEC", url.split("#")[0])

    def test_secret_entropy(self):
        self.assertGreaterEqual(len(self.pm.start()["secret"]), 40)


class TestServerSecret(unittest.TestCase):
    def test_created_600_and_stable(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a", "server.key")
            k1 = auth.ServerSecret(p).key
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
            self.assertEqual(len(k1), 32)
            self.assertEqual(auth.ServerSecret(p).key, k1)


if __name__ == "__main__":
    unittest.main()
