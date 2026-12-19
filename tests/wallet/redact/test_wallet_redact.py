# SPDX-License-Identifier: MIT
"""Redaction layer: registry encodings, pattern layer, deep scrub, event schemas, logging and crash hooks."""
import base64
import io
import json
import logging
import os
import pickle
import sys
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from wallet import events, redact  # noqa: E402
from wallet.backends.base import SecretBuf  # noqa: E402

PW = "CANARY-pw-7f3a9c!x"
CARD = "4242424242424242"


class SecretBufTests(unittest.TestCase):
    def test_repr_str_format_never_show_content(self):
        b = SecretBuf(PW, "password")
        for text in (repr(b), str(b), f"{b}", "%s" % b, "{}".format(b)):
            self.assertNotIn("CANARY", text)
        b.wipe()

    def test_not_serialisable(self):
        b = SecretBuf(PW)
        with self.assertRaises(TypeError):
            json.dumps({"x": b})
        with self.assertRaises(TypeError):
            pickle.dumps(b)
        with self.assertRaises(TypeError):
            import copy
            copy.copy(b)
        b.wipe()

    def test_registered_on_creation_and_unregistered_on_wipe(self):
        before = redact.registered_count()
        b = SecretBuf(PW, "password")
        self.assertEqual(redact.registered_count(), before + 1)
        self.assertNotIn("CANARY", redact.scrub_line(f"x {PW} y"))
        b.wipe()
        self.assertEqual(redact.registered_count(), before)
        self.assertIn("CANARY", redact.scrub_line(f"x {PW} y"))
        with self.assertRaises(ValueError):
            b.expose()

    def test_wipe_zeroes_buffer(self):
        b = SecretBuf(PW)
        inner = b._b
        b.wipe()
        self.assertEqual(set(inner), {0})

    def test_deep_scrub_replaces_secretbuf_object(self):
        b = SecretBuf(PW)
        self.assertNotIn("CANARY", json.dumps(redact.scrub({"a": [b]})))
        b.wipe()


class RegistryEncodings(unittest.TestCase):
    def setUp(self):
        self.b = SecretBuf(PW, "password")

    def tearDown(self):
        self.b.wipe()

    def check(self, text):
        out = redact.scrub_line(text)
        self.assertNotIn("CANARY", out, text)
        self.assertNotIn("7f3a9c", out, text)

    def test_raw_json_url_hex_reverse(self):
        self.check("pw=" + PW)
        self.check(json.dumps({"p": PW}))
        self.check(urllib.parse.quote(PW, safe=""))
        self.check(urllib.parse.quote_plus(PW))
        self.check(PW.encode().hex())
        self.check(PW.encode().hex().upper())
        self.check(PW[::-1])

    def test_base64_at_every_alignment_and_urlsafe(self):
        for pre in ("", "a", "ab", "abc"):
            blob = (pre + PW + "tail").encode()
            self.check(base64.b64encode(blob).decode())
            self.check(base64.urlsafe_b64encode(blob).decode())

    def test_tail_fragment(self):
        self.check("leaked fragment " + PW[-6:])

    def test_card_grouped_forms(self):
        c = SecretBuf(CARD, "card.number")
        try:
            for form in (CARD, "4242 4242 4242 4242", "4242-4242-4242-4242"):
                self.assertNotIn("4242 4242", redact.scrub_line("n " + form))
                self.assertNotIn(CARD, redact.scrub_line("n " + form))
        finally:
            c.wipe()

    def test_amex_grouping(self):
        a = SecretBuf("378282246310005", "card.number")
        try:
            self.assertNotIn("378282", redact.scrub_line("378282 246310 005"))
            self.assertNotIn("378282", redact.scrub_line("3782-822463-10005"))
        finally:
            a.wipe()

    def test_short_secret_matches_only_whole_token(self):
        c = SecretBuf("737", "cvv")
        try:
            self.assertNotIn("737", redact.scrub_line("code 737 ok"))
            self.assertIn("17373", redact.scrub_line("id 17373"))
        finally:
            c.wipe()


class PatternLayer(unittest.TestCase):
    def test_luhn_card_redacted_non_luhn_kept(self):
        self.assertNotIn("4242", redact.scrub_line("card 4242 4242 4242 4242 done"))
        self.assertIn("4242424242424241", redact.scrub_line("4242424242424241"))  # fails Luhn
        self.assertNotIn("5555", redact.scrub_line("5555555555554444"))

    def test_epoch_ms_timestamps_kept(self):
        for i in range(60):
            ts = str(1766000000000 + i * 7)
            self.assertEqual(redact.scrub_line("t=" + ts), "t=" + ts)

    def test_upi_redacted_email_and_hint_kept(self):
        self.assertIn("[redacted:upi]", redact.scrub_line("pay to ramesh.k@okhdfc now"))
        self.assertEqual(redact.scrub_line("mail nick@example.com"), "mail nick@example.com")
        self.assertEqual(redact.scrub_line("UPI ••@okhdfc"), "UPI ••@okhdfc")
        self.assertEqual(redact.scrub_line("Visa ••4242"), "Visa ••4242")
        self.assertEqual(redact.scrub_line("Home, Pune 411001"), "Home, Pune 411001")

    def test_cvv_and_otp_context(self):
        self.assertNotIn("737", redact.scrub_line("cvv: 737"))
        self.assertNotIn("737", redact.scrub_line('{"cvv": "737"}'))
        self.assertNotIn("737", redact.scrub_line("CVC=737"))
        self.assertNotIn("482913", redact.scrub_line("your OTP is 482913"))
        self.assertNotIn("482913", redact.scrub_line("482913 is your OTP for Blinkit"))
        self.assertIn("order 482913 shipped", redact.scrub_line("order 482913 shipped"))

    def test_tokens(self):
        self.assertNotIn("abcdef0123456789abcd", redact.scrub_line("Authorization: Bearer abcdef0123456789abcdXYZ"))
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk"
        self.assertNotIn("eyJzdWIi", redact.scrub_line("t " + jwt))
        self.assertNotIn("S3cr3tKeyValue", redact.scrub_line("BW_SESSION=S3cr3tKeyValue12345"))
        self.assertNotIn("A" * 86, redact.scrub_line("k " + "A" * 86 + "=="))
        self.assertNotIn("hunter22", redact.scrub_line('{"password": "hunter22"}'))
        out = redact.scrub_line('{"password": "hunter22", "x": 1}')
        self.assertEqual(json.loads(out)["x"], 1)  # still valid JSON
        self.assertNotIn("hunter22", redact.scrub_line("password=hunter22&next=1"))

    def test_json_line_stays_valid_after_scrub(self):
        line = json.dumps({"ev": "step", "data": {"note": "otp is 482913", "n": 3}})
        json.loads(redact.scrub_line(line))


class DeepScrub(unittest.TestCase):
    def test_dict_keys_values_nested_bytes_exception(self):
        b = SecretBuf(PW)
        try:
            obj = {PW: 1, "a": [PW, {"b": (PW,)}], "c": PW.encode(), "e": ValueError("bad " + PW)}
            out = json.dumps(redact.scrub(obj), default=repr)
            self.assertNotIn("CANARY", out)
        finally:
            b.wipe()

    def test_sensitive_keys_masked(self):
        out = redact.scrub({"password": "zzzz", "cvv": 123, "token": "t", "pay_token": "p", "name": "ok", "value": "v"})
        self.assertEqual(out["password"], "[redacted:secret]")
        self.assertEqual(out["cvv"], "[redacted:secret]")
        self.assertEqual(out["token"], "[redacted:secret]")
        self.assertEqual(out["name"], "ok")
        self.assertEqual(out["value"], "v")  # a bare value is masked only beside a sensitive role
        self.assertEqual(redact.scrub({"role": "cc-number", "value": "4000"})["value"], "[redacted:secret]")

    def test_int_card_number(self):
        self.assertEqual(redact.scrub({"n": 4242424242424242})["n"], "[redacted]")
        self.assertEqual(redact.scrub({"n": 42})["n"], 42)

    def test_cycles_and_depth(self):
        a: list = []
        a.append(a)
        redact.scrub(a)
        deep: list = []
        cur = deep
        for _ in range(100):
            nxt: list = []
            cur.append(nxt)
            cur = nxt
        redact.scrub(deep)

    def test_dataclass(self):
        from wallet.models import MaskedHint, Handle
        out = redact.scrub(MaskedHint(Handle("card", "x"), "Visa ••4242"))
        self.assertEqual(out["text"], "Visa ••4242")


class EventSchemas(unittest.TestCase):
    def test_free_form_data_dropped(self):
        out = events.sanitize("wallet_fill", {"handle": "login:blinkit", "role": "password", "origin": "https://blinkit.com",
                                              "outcome": "ok", "data": {"value": PW}, "value": PW, "note": PW})
        self.assertEqual(set(out), {"handle", "role", "origin", "outcome"})

    def test_bad_values_dropped(self):
        out = events.sanitize("wallet_fill", {"handle": "../etc/passwd", "role": "rm -rf", "outcome": "maybe", "tab": "3", "frame": True})
        self.assertEqual(out, {})

    def test_strings_are_scrubbed_and_capped(self):
        b = SecretBuf(PW)
        try:
            out = events.sanitize("wallet_refused", {"handle": "card:x", "warning": "tried " + PW + "x" * 500, "reason": "origin_mismatch"})
            self.assertNotIn("CANARY", json.dumps(out))
            self.assertLessEqual(len(out["warning"]), 200)
        finally:
            b.wipe()

    def test_confirm_card_nested_schema(self):
        out = events.sanitize("confirm_card", {
            "id": "c1", "merchant": "Blinkit", "origin": "https://blinkit.com", "total": 123.5, "needs_extra_confirm": False,
            "lines": [{"name": "Amul milk 500 ml", "qty": 2, "unit_price": 30, "line_total": 60, "secret": PW}],
            "fees": [{"label": "Handling", "amount": 4}], "payment_hint": "Visa ••4242", "page_text": PW, "reasons": ["first time"]})
        self.assertEqual(out["lines"][0], {"name": "Amul milk 500 ml", "qty": 2, "unit_price": 30, "line_total": 60})
        self.assertNotIn("page_text", out)
        self.assertEqual(out["payment_hint"], "Visa ••4242")

    def test_handoff_state_enum(self):
        self.assertEqual(events.sanitize("handoff", {"state": "waiting_user_otp", "message": "type the OTP in the page"})["state"], "waiting_user_otp")
        self.assertNotIn("state", events.sanitize("handoff", {"state": "pay_now"}))

    def test_other_events_deep_scrubbed(self):
        b = SecretBuf(PW)
        try:
            self.assertNotIn("CANARY", json.dumps(events.sanitize("step", {"text": PW, "k": [PW]})))
        finally:
            b.wipe()

    def test_failure_drops_event_and_audits(self):
        seen = []
        events.set_failure_audit(lambda ev, why: seen.append((ev, why)))
        try:
            with mock.patch.object(redact, "scrub", side_effect=RuntimeError("boom " + PW)):
                self.assertIsNone(events.safe_event("step", {"x": 1}))
            self.assertEqual(seen, [("step", "RuntimeError")])
            self.assertNotIn("CANARY", json.dumps(seen))
        finally:
            events.set_failure_audit(None)

    def test_safe_line_and_model_json_fail_closed(self):
        with mock.patch.object(redact, "scrub_line", side_effect=RuntimeError):
            self.assertIn("dropped", events.safe_line("anything"))
        with mock.patch.object(redact, "scrub", side_effect=RuntimeError):
            self.assertIn("withheld", events.safe_model_json({"a": PW}))


class Hooks(unittest.TestCase):
    def test_logging_hook_scrubs_message_args_and_traceback(self):
        redact.install_logging_hook()
        b = SecretBuf(PW)
        stream = io.StringIO()
        h = logging.StreamHandler(stream)
        log = logging.getLogger("wallet-test")
        log.addHandler(h)
        log.setLevel(logging.DEBUG)
        try:
            log.info("fill %s for %s", PW, "x")
            try:
                raise ValueError("bad " + PW)
            except ValueError:
                log.exception("failed")
        finally:
            log.removeHandler(h)
            b.wipe()
        self.assertNotIn("CANARY", stream.getvalue())
        self.assertIn("Traceback", stream.getvalue())

    def test_crash_hook_redacts_traceback(self):
        b = SecretBuf(PW)
        err = io.StringIO()
        old = sys.excepthook, sys.stderr
        try:
            redact.install_crash_hooks()
            sys.stderr = err
            try:
                raise RuntimeError("secret " + PW)
            except RuntimeError:
                sys.excepthook(*sys.exc_info())
        finally:
            sys.excepthook, sys.stderr = old
            b.wipe()
        self.assertNotIn("CANARY", err.getvalue())
        self.assertIn("RuntimeError", err.getvalue())


if __name__ == "__main__":
    unittest.main()
