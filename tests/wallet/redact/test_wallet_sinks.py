# SPDX-License-Identifier: MIT
"""Canary secrets in every registered encoding must not appear in any sink output; false positives; hot-path speed."""
import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from wallet import events, redact  # noqa: E402
from wallet.backends.base import SecretBuf  # noqa: E402

PW = "CANARY-sink-Zq81!kP"
CARD = "4111111111111111"


def encodings(s):
    return [s] + [v for v in redact._variants(s, "t") if len(v) >= 6 and v != s]


class Sinks(unittest.TestCase):
    def setUp(self):
        self.bufs = [SecretBuf(PW, "password"), SecretBuf(CARD, "card")]
        self.canaries = [e for s in (PW, CARD) for e in encodings(s)]

    def tearDown(self):
        for b in self.bufs:
            b.wipe()

    def assertClean(self, out):
        text = out if isinstance(out, str) else json.dumps(out, default=str)
        for c in self.canaries:
            self.assertNotIn(c, text, c)

    def test_every_sink_every_encoding(self):
        for c in self.canaries:
            payload = {"note": f"x {c} y", "nested": [{"k": c}], c: 1, "err": ValueError(c)}
            self.assertClean(events.sanitize("custom", payload))
            self.assertClean(events.phone_event("custom", payload))
            self.assertClean(events.mcp_response(payload))
            self.assertClean(events.debug_report(payload))
            self.assertClean(events.safe_model_json(payload))
            self.assertClean(events.page_note(payload))
            self.assertClean(events.log_line(f"line {c}"))
            self.assertClean(events.backend_stderr(f"bw: bad {c}\n".encode()))
            self.assertClean(events.crash_text(tb_text=f"Traceback\nValueError: {c}"))
            got = []
            events.wrap_emit(lambda ev, d: got.append((ev, d)))("custom", payload)
            self.assertClean(got)

    def test_wallet_events_with_canary_in_allowed_text_fields(self):
        for c in self.canaries:
            for ev, d in (("shop_state", {"message": c, "step": c}), ("handoff", {"message": c, "state": "done"}),
                          ("wallet_refused", {"reason": c, "warning": c}),
                          ("confirm_card", {"merchant": c, "reasons": [c]})):
                self.assertClean(events.phone_event(ev, d))

    def test_typed_text_sensitive_logs_length_only(self):
        r = events.sanitize("web_type", {"text": PW, "autocomplete": "current-password", "tab": 3})
        self.assertEqual(r["length"], len(PW))
        self.assertTrue(r["masked"])
        self.assertNotIn("text", r)
        self.assertClean(r)
        r = events.sanitize("web_type", {"value": CARD, "role": "cc-number"})
        self.assertNotIn("value", r)
        self.assertEqual(r["length"], 16)

    def test_typed_text_normal_field_kept_but_scrubbed(self):
        r = events.sanitize("web_type", {"text": f"milk {PW}", "name": "q"})
        self.assertIn("milk", r["text"])
        self.assertClean(r)

    def test_failure_drops_for_all_hooks(self):
        with mock.patch.object(redact, "scrub", side_effect=RuntimeError), \
                mock.patch.object(redact, "scrub_line", side_effect=RuntimeError):
            got = []
            events.wrap_emit(lambda ev, d: got.append(1))("custom", {"a": PW})
            self.assertEqual(got, [])
            self.assertIsNone(events.phone_event("custom", {"a": PW}))
            for out in (events.mcp_response({"a": PW}), events.debug_report({"a": PW}), events.log_line(PW),
                        events.backend_stderr(PW), events.crash_text(tb_text=PW)):
                self.assertClean(out)

    def test_pattern_layer_without_registry(self):
        for b in self.bufs:
            b.wipe()
        self.canaries = []
        self.assertNotIn("4111-1111", events.log_line("pay 4111-1111-1111-1111 ok"))
        self.assertNotIn("1234", events.log_line("cvv: 1234"))
        self.assertNotIn("987654", events.log_line("Your OTP is 987654"))
        self.assertNotIn("asha@okhdfc", events.log_line("upi asha@okhdfc"))
        self.assertNotIn("abcdefghijklmnop1234", events.log_line("Authorization: Bearer abcdefghijklmnop1234"))
        self.assertNotIn("hunter22", events.log_line("BW_SESSION=hunter22xyz"))


class FalsePositives(unittest.TestCase):
    def test_ordinary_text_kept(self):
        for s in ("order 12345678 placed", "total Rs 1,299.00", "email me at a@example.com", "id 1700000000000",
                  "Visa ••4242", "version 3.8.27 build 4321", "phone 9876543210"):
            self.assertEqual(events.log_line(s), s, s)

    def test_non_luhn_16_digits_kept(self):
        self.assertEqual(redact.scrub_line("n 4111111111111112"), "n 4111111111111112")


class Perf(unittest.TestCase):
    def test_hot_path_bound(self):
        bufs = [SecretBuf(f"CANARY-perf-{i}-abcdefgh") for i in range(20)]
        try:
            line = "step click button#add-to-cart origin=https://blinkit.com total=249.00 " * 4
            redact.scrub_line(line)
            t = time.perf_counter()
            for _ in range(2000):
                redact.scrub_line(line)
            per = (time.perf_counter() - t) / 2000
            self.assertLess(per, 0.002, f"{per * 1e6:.0f}us per line")
        finally:
            for b in bufs:
                b.wipe()


if __name__ == "__main__":
    unittest.main()
