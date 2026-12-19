"""Phone auth: signatures, replay, clock skew, revoke, rate limits, tickets, challenges, fresh confirm signatures."""
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakes  # noqa: E402  (also puts the repo root on sys.path and forces QT_QPA_PLATFORM=offscreen)
from fakes import Clock, DeviceKey  # noqa: E402

from phone import auth, devices  # noqa: E402
from phone.nonce import NonceCache  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nimbus-auth-")
        self.clock = Clock()
        self.reg = devices.DeviceRegistry(os.path.join(self.tmp, "devices.json"), max_devices=3, clock=self.clock)
        self.secret = auth.ServerSecret(os.path.join(self.tmp, "secret"))
        self.au = auth.Authenticator(self.reg, self.secret.key, clock=self.clock)
        self.phone = self.pair("Pixel")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pair(self, name):
        k = DeviceKey(name)
        k.device_id = self.reg.add(name, k.public_b64u)["id"]
        return k

    def hdr(self, key=None, method="POST", path="/api/x", body=b"", **kw):
        key = key or self.phone
        kw.setdefault("ts_ms", self.clock.ms)
        return key.auth_header(method, path, body, **kw)

    def verify(self, header, method="POST", path="/api/x", body=b"", ip="1.1.1.1"):
        return self.au.verify_request(method, path, header, body, ip=ip)


class Signatures(Base):
    def test_valid_signature_accepted(self):
        dev = self.verify(self.hdr(body=b'{"a":1}'), body=b'{"a":1}')
        self.assertEqual(dev["id"], self.phone.device_id)

    def test_der_encoded_signature_also_accepted(self):
        import hashlib
        import secrets
        n = secrets.token_urlsafe(16)
        body = b"x"
        msg = f"POST|/api/x|{self.clock.ms}|{n}|{hashlib.sha256(body).hexdigest()}".encode()
        h = auth.build_auth_header(self.phone.device_id, self.clock.ms, n, self.phone.sign_der(msg))
        self.assertEqual(self.verify(h, body=body)["id"], self.phone.device_id)

    def test_tampered_body_rejected(self):
        h = self.hdr(body=b"send $1")
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(h, body=b"send $1000")
        self.assertEqual(cm.exception.code, "bad_signature")

    def test_tampered_path_and_method_rejected(self):
        h = self.hdr(path="/api/x")
        with self.assertRaises(auth.AuthError):
            self.verify(h, path="/api/devices")
        with self.assertRaises(auth.AuthError):
            self.verify(self.hdr(method="GET"), method="POST")

    def test_query_string_is_covered_by_the_signature(self):
        h = self.hdr(method="GET", path="/api/x?a=1")
        with self.assertRaises(auth.AuthError):
            self.verify(h, method="GET", path="/api/x?a=2")

    def test_other_devices_key_rejected(self):
        thief = DeviceKey("thief")
        thief.device_id = self.phone.device_id  # claims to be the paired phone
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(self.hdr(key=thief))
        self.assertEqual(cm.exception.code, "bad_signature")

    def test_unknown_device_rejected(self):
        stranger = DeviceKey("stranger")
        stranger.device_id = "0" * 32
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(self.hdr(key=stranger))
        self.assertEqual(cm.exception.code, "unknown_device")

    def test_malformed_headers_rejected(self):
        for n, bad in enumerate(("", None, "Bearer abc", "Nimbus-Sig d=1", "Nimbus-Sig d=a, ts=1, n=b", "Nimbus-Sig " + "x=" * 800,
                    "Nimbus-Sig d=a, d=b, ts=1, n=2, s=3")):
            with self.assertRaises(auth.AuthError, msg=str(bad)[:30]) as cm:
                self.verify(bad, ip=f"10.0.0.{n}")
            self.assertIn(cm.exception.code, ("bad_header", "unknown_device"))

    def test_garbage_signature_is_not_a_crash(self):
        h = auth.build_auth_header(self.phone.device_id, self.clock.ms, "n" * 20, "!!!notbase64!!!")
        with self.assertRaises(auth.AuthError):
            self.verify(h)
        h = auth.build_auth_header(self.phone.device_id, self.clock.ms, "n" * 20, "AAAA")
        with self.assertRaises(auth.AuthError):
            self.verify(h)

    def test_weak_nonce_rejected(self):
        h = self.hdr(nonce="short")
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(h)
        self.assertEqual(cm.exception.code, "bad_timestamp_or_nonce")

    def test_public_key_forms(self):
        k = DeviceKey()
        raw = auth.normalize_public_key(k.public_b64u)
        self.assertEqual(raw, k.public_raw)
        self.assertEqual(auth.normalize_public_key(k.public_spki_b64u), k.public_raw)
        for bad in ("", "AAAA", auth.b64u_encode(b"\x04" + b"\x01" * 64), auth.b64u_encode(b"junk" * 20)):
            with self.assertRaises(ValueError):
                auth.normalize_public_key(bad)

    def test_fingerprint_is_stable_and_short(self):
        fp = auth.short_fingerprint(self.phone.public_raw)
        self.assertRegex(fp, r"^[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}$")
        self.assertEqual(fp, self.reg.list()[0]["fingerprint"])


class Replay(Base):
    def test_same_request_twice_is_a_replay(self):
        h = self.hdr()
        self.verify(h)
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(h)
        self.assertEqual(cm.exception.code, "replay")

    def test_replay_from_another_ip_still_caught(self):
        h = self.hdr()
        self.verify(h, ip="1.1.1.1")
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(h, ip="9.9.9.9")
        self.assertEqual(cm.exception.code, "replay")

    def test_forged_request_cannot_burn_a_victims_nonce(self):
        # attacker sends a bad signature with the nonce the victim will use next
        n = "N" * 24
        bad = auth.build_auth_header(self.phone.device_id, self.clock.ms, n, auth.b64u_encode(b"\x01" * 64))
        with self.assertRaises(auth.AuthError):
            self.verify(bad)
        self.assertEqual(self.verify(self.hdr(nonce=n))["id"], self.phone.device_id)

    def test_nonce_is_per_device(self):
        other = self.pair("Second")
        n = "S" * 20
        self.verify(self.hdr(nonce=n))
        self.assertEqual(self.verify(self.hdr(key=other, nonce=n))["id"], other.device_id)

    def test_nonce_cache_expires_and_is_bounded(self):
        c = Clock(100.0)
        nc = NonceCache(ttl=10, max_entries=3, clock=c)
        self.assertTrue(nc.check_and_add("d", "a"))
        self.assertFalse(nc.check_and_add("d", "a"))
        c.advance(11)
        self.assertTrue(nc.check_and_add("d", "a"))  # expired, free again
        for i in range(10):
            nc.check_and_add("d", f"n{i}")
        self.assertLessEqual(len(nc), 3)


class Skew(Base):
    def test_inside_window_ok(self):
        for off in (-59_000, 0, 59_000):
            self.verify(self.hdr(ts_ms=self.clock.ms + off))

    def test_outside_window_rejected(self):
        for off in (-61_000, 61_000, -3_600_000):
            with self.assertRaises(auth.AuthError, msg=str(off)) as cm:
                self.verify(self.hdr(ts_ms=self.clock.ms + off))
            self.assertEqual(cm.exception.code, "bad_timestamp_or_nonce")

    def test_non_numeric_timestamp_rejected(self):
        h = auth.build_auth_header(self.phone.device_id, "soon", "n" * 20, "x")
        with self.assertRaises(auth.AuthError):
            self.verify(h)

    def test_old_request_replayed_after_skew_window_dies(self):
        h = self.hdr()
        self.verify(h)
        self.clock.advance(61)
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(h)
        self.assertEqual(cm.exception.code, "bad_timestamp_or_nonce")


class Revoke(Base):
    def test_revoked_device_is_refused_immediately(self):
        self.verify(self.hdr())
        self.assertTrue(self.reg.revoke(self.phone.device_id))
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(self.hdr())
        self.assertEqual(cm.exception.code, "unknown_device")

    def test_revoke_fires_listeners_so_sockets_close(self):
        seen = []
        self.reg.on_revoke(seen.append)
        self.reg.on_revoke(lambda d: 1 / 0)  # a broken listener must not stop the rest
        self.reg.on_revoke(seen.append)
        self.reg.revoke(self.phone.device_id)
        self.assertEqual(seen, [self.phone.device_id] * 2)

    def test_revoke_all(self):
        b = self.pair("B")
        gone = []
        self.reg.on_revoke(gone.append)
        self.assertEqual(set(self.reg.revoke_all()), {self.phone.device_id, b.device_id})
        self.assertEqual(set(gone), {self.phone.device_id, b.device_id})
        self.assertEqual(len(self.reg), 0)

    def test_revoke_unknown_is_false(self):
        self.assertFalse(self.reg.revoke("f" * 32))

    def test_revoked_device_ticket_is_dead(self):
        ticket = self.au.issue_ticket(self.phone.device_id)
        self.reg.revoke(self.phone.device_id)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.redeem_ticket(ticket, ip="1.1.1.1")
        self.assertEqual(cm.exception.code, "unknown_device")

    def test_revocation_survives_restart(self):
        self.reg.revoke(self.phone.device_id)
        again = devices.DeviceRegistry(self.reg.path, clock=self.clock)
        self.assertIsNone(again.get(self.phone.device_id))


class Registry(Base):
    def test_file_is_mode_600_and_holds_no_private_material(self):
        path = self.reg.path
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        text = open(path).read()
        self.assertNotIn("PRIVATE", text)
        self.assertIn(self.phone.device_id, text)

    def test_device_limit(self):
        self.pair("B")
        self.pair("C")
        with self.assertRaises(devices.RegistryError) as cm:
            self.reg.add("D", DeviceKey().public_b64u)
        self.assertEqual(cm.exception.code, "too_many_devices")

    def test_same_key_cannot_pair_twice(self):
        with self.assertRaises(devices.RegistryError) as cm:
            self.reg.add("again", self.phone.public_b64u)
        self.assertEqual(cm.exception.code, "already_paired")

    def test_names_are_sanitised(self):
        self.assertEqual(devices.clean_name("<script>alert(1)</script>\n"), "scriptalert(1)/script")
        self.assertEqual(devices.clean_name(""), "Phone")
        self.assertEqual(len(devices.clean_name("x" * 500)), devices.NAME_MAX)

    def test_corrupt_registry_fails_closed(self):
        with open(self.reg.path, "w") as f:
            f.write("{not json")
        fresh = devices.DeviceRegistry(self.reg.path, clock=self.clock)
        self.assertEqual(len(fresh), 0)
        self.assertTrue(os.path.exists(self.reg.path + ".corrupt"))

    def test_tampered_entry_with_wrong_id_is_dropped(self):
        import json
        data = json.load(open(self.reg.path))
        d = data["devices"].pop(self.phone.device_id)
        d["id"] = "a" * 32
        data["devices"]["a" * 32] = d
        json.dump(data, open(self.reg.path, "w"))
        self.assertEqual(len(devices.DeviceRegistry(self.reg.path, clock=self.clock)), 0)

    def test_list_never_exposes_the_public_key_or_secrets(self):
        row = self.reg.list()[0]
        self.assertEqual(set(row), {"id", "name", "fingerprint", "created", "last_seen"})

    def test_last_seen_updates(self):
        self.clock.advance(5)
        self.verify(self.hdr())
        self.assertEqual(self.reg.list()[0]["last_seen"], self.clock.t)


class RateLimits(Base):
    def test_per_ip_rate_limit(self):
        self.au.throttle = auth.Throttle(rate=5, window=60, clock=self.clock)
        for _ in range(5):
            self.verify(self.hdr(), ip="2.2.2.2")
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(self.hdr(), ip="2.2.2.2")
        self.assertEqual((cm.exception.code, cm.exception.status), ("rate_limited", 429))
        other = self.pair("Other")  # a different address (and device) is unaffected
        self.verify(self.hdr(key=other), ip="3.3.3.3")

    def test_window_slides(self):
        self.au.throttle = auth.Throttle(rate=2, window=10, clock=self.clock)
        self.verify(self.hdr())
        self.verify(self.hdr())
        with self.assertRaises(auth.AuthError):
            self.verify(self.hdr())
        self.clock.advance(11)
        self.verify(self.hdr())

    def test_lockout_after_repeated_bad_signatures(self):
        thief = DeviceKey("thief")
        thief.device_id = self.phone.device_id
        codes = []
        for _ in range(12):
            try:
                self.verify(self.hdr(key=thief))
            except auth.AuthError as e:
                codes.append((e.code, e.status))
        self.assertIn(("locked_out", 429), codes)
        # the real phone is locked out too (same device key bucket) until the lockout ends: fail closed
        with self.assertRaises(auth.AuthError) as cm:
            self.verify(self.hdr())
        self.assertEqual(cm.exception.status, 429)
        self.assertGreater(cm.exception.retry_after, 0)

    def test_lockout_ends(self):
        t = auth.Throttle(max_failures=3, lockout=100, clock=self.clock)
        for _ in range(3):
            t.fail("ip:x")
        self.assertTrue(t.is_locked("ip:x"))
        with self.assertRaises(auth.AuthError):
            t.check("ip:x")
        self.clock.advance(101)
        t.check("ip:x")
        self.assertFalse(t.is_locked("ip:x"))

    def test_success_clears_failure_count(self):
        t = auth.Throttle(max_failures=3, clock=self.clock)
        t.fail("dev:a")
        t.fail("dev:a")
        t.succeed("dev:a")
        t.fail("dev:a")
        self.assertFalse(t.is_locked("dev:a"))

    def test_unknown_device_spraying_locks_the_ip(self):
        stranger = DeviceKey()
        stranger.device_id = "e" * 32
        locked = False
        for i in range(10):
            try:
                self.verify(self.hdr(key=stranger), ip="6.6.6.6")
            except auth.AuthError as e:
                locked = locked or e.code == "locked_out"
        self.assertTrue(locked)
        self.verify(self.hdr(), ip="7.7.7.7")  # a good address elsewhere still works

    def test_throttle_memory_is_bounded(self):
        t = auth.Throttle(rate=1000, clock=self.clock)
        for i in range(6000):
            t.check(f"ip:{i}")
            self.clock.advance(0.001)
        self.clock.advance(120)
        t.check("ip:last")
        self.assertLess(len(t._hits), 6000)


class Tickets(Base):
    def test_ticket_single_use(self):
        t = self.au.issue_ticket(self.phone.device_id)
        self.assertEqual(self.au.redeem_ticket(t, ip="1.1.1.1")["id"], self.phone.device_id)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.redeem_ticket(t, ip="1.1.1.1")
        self.assertEqual(cm.exception.code, "replay")

    def test_ticket_expires(self):
        t = self.au.issue_ticket(self.phone.device_id)
        self.clock.advance(auth.TICKET_TTL_S + 1)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.redeem_ticket(t, ip="1.1.1.1")
        self.assertEqual(cm.exception.code, "ticket_expired")

    def test_forged_and_foreign_tickets_rejected(self):
        t = self.au.issue_ticket(self.phone.device_id)
        payload, _, mac = t.partition(".")
        for n, bad in enumerate(("", "x", "x.y", payload + ".", payload + "." + "A" * len(mac), "A" + t[1:])):
            with self.assertRaises(auth.AuthError, msg=bad[:20]) as cm:
                self.au.redeem_ticket(bad, ip=f"1.1.1.{n}")
            self.assertEqual(cm.exception.code, "bad_ticket")
        other = auth.Authenticator(self.reg, b"\x07" * 32, clock=self.clock)  # a different server secret
        with self.assertRaises(auth.AuthError):
            other.redeem_ticket(t, ip="1.1.1.1")

    def test_challenge_signed_by_device(self):
        ch = self.au.new_challenge()
        sig = self.phone.challenge_sig(ch)
        self.assertEqual(self.au.verify_challenge(self.phone.device_id, ch, sig)["id"], self.phone.device_id)

    def test_challenge_wrong_key_stale_or_other_device(self):
        ch = self.au.new_challenge()
        other = self.pair("B")
        with self.assertRaises(auth.AuthError) as cm:
            self.au.verify_challenge(self.phone.device_id, ch, other.challenge_sig(ch))
        self.assertEqual(cm.exception.code, "bad_signature")
        # a signature made for another device id does not transfer
        k = self.phone
        sig_for_b = k.sign(f"WS|{other.device_id}|{ch}".encode())
        with self.assertRaises(auth.AuthError):
            self.au.verify_challenge(self.phone.device_id, ch, sig_for_b)
        self.clock.advance(auth.CHALLENGE_TTL_S + 1)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.verify_challenge(self.phone.device_id, ch, self.phone.challenge_sig(ch))
        self.assertEqual(cm.exception.code, "challenge_expired")
        with self.assertRaises(auth.AuthError):
            self.au.verify_challenge(self.phone.device_id, "nonsense", "x")

    def test_challenges_are_unique(self):
        self.assertEqual(len({self.au.new_challenge() for _ in range(50)}), 50)


class FreshConfirmSignature(Base):
    """Extreme confirms need a signature made in the last 30 s over this exact confirm."""

    def sig(self, cid="c1", ok=True, **kw):
        kw.setdefault("ts_ms", self.clock.ms)
        return self.phone.confirm_sig(cid, ok, **kw)

    def test_fresh_signature_ok(self):
        ts, n, s = self.sig()
        self.assertEqual(self.au.verify_confirm(self.phone.device_id, "c1", True, ts, n, s)["id"], self.phone.device_id)

    def test_stale_signature_rejected(self):
        ts, n, s = self.sig()
        self.clock.advance(auth.FRESH_S + 1)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.verify_confirm(self.phone.device_id, "c1", True, ts, n, s)
        self.assertEqual(cm.exception.code, "stale_signature")

    def test_signature_bound_to_confirm_id_and_answer(self):
        ts, n, s = self.sig("c1", False)
        with self.assertRaises(auth.AuthError):
            self.au.verify_confirm(self.phone.device_id, "c2", False, ts, n, s)
        ts, n, s = self.sig("c1", False)
        with self.assertRaises(auth.AuthError):
            self.au.verify_confirm(self.phone.device_id, "c1", True, ts, n, s)  # a "no" cannot be flipped into a "yes"

    def test_signature_single_use(self):
        ts, n, s = self.sig()
        self.au.verify_confirm(self.phone.device_id, "c1", True, ts, n, s)
        with self.assertRaises(auth.AuthError) as cm:
            self.au.verify_confirm(self.phone.device_id, "c1", True, ts, n, s)
        self.assertEqual(cm.exception.code, "replay")

    def test_other_device_cannot_use_it(self):
        other = self.pair("B")
        ts, n, s = self.sig()
        with self.assertRaises(auth.AuthError):
            self.au.verify_confirm(other.device_id, "c1", True, ts, n, s)

    def test_a_request_signature_is_not_a_confirm_signature(self):
        h = auth.parse_auth_header(self.hdr(path="/api/confirm"))
        with self.assertRaises(auth.AuthError):
            self.au.verify_confirm(self.phone.device_id, "c1", True, int(h["ts"]), h["n"], h["s"])


class CanonicalForms(unittest.TestCase):
    def test_request_string_layout(self):
        import hashlib
        got = auth.canonical_request("post", "/a?b=1", 5, "nn", b"hi")
        self.assertEqual(got, f"POST|/a?b=1|5|nn|{hashlib.sha256(b'hi').hexdigest()}".encode())

    def test_header_roundtrip(self):
        h = auth.build_auth_header("dev", 12, "nonce", "sig")
        self.assertEqual(auth.parse_auth_header(h), {"d": "dev", "ts": "12", "n": "nonce", "s": "sig"})

    def test_server_secret_is_private_and_stable(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "sub", "secret")
        a = auth.ServerSecret(p)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(len(a.key), 32)
        self.assertEqual(auth.ServerSecret(p).key, a.key)


if __name__ == "__main__":
    unittest.main()
