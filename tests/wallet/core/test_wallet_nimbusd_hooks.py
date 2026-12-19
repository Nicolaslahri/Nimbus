# SPDX-License-Identifier: MIT
"""The three tiny hooks in nimbusd.py: emit(), log_line() and the model note. Secrets must not get through."""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
import nimbusd  # noqa: E402
from wallet import events, redact  # noqa: E402
from wallet.backends.base import SecretBuf  # noqa: E402

PW = "CANARY-pw-7f3a9c!x"
CARD = "4242424242424242"


class Hooks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = os.path.join(self.tmp.name, "nimbus.log")
        p = mock.patch.object(nimbusd, "LOG", self.log)
        p.start()
        self.addCleanup(p.stop)
        self.secret = SecretBuf(PW, "password")
        self.card = SecretBuf(CARD, "card.number")
        self.addCleanup(self.secret.wipe)
        self.addCleanup(self.card.wipe)

    def emit(self, ev, data):
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out):
            nimbusd.emit(ev, data)
        return out.getvalue()

    def test_hooks_are_active(self):
        self.assertIsNotNone(nimbusd._wallet_events)

    def test_emit_and_log_scrub_registered_and_pattern_secrets(self):
        out = self.emit("step", {"label": "typed " + PW, "n": [CARD, "4242 4242 4242 4242"], "cvv": "737", "note": "otp is 482913"})
        logged = open(self.log).read()
        for text in (out, logged):
            for s in ("CANARY", CARD, "4242 4242", "737", "482913"):
                self.assertNotIn(s, text)
        json.loads(out)  # still one valid JSON line

    def test_emit_keeps_normal_events_intact(self):
        out = json.loads(self.emit("say", "Opening YouTube for you"))
        self.assertEqual(out, {"ev": "say", "data": "Opening YouTube for you"})
        out = json.loads(self.emit("result", {"id": 3, "ok": True, "ms": 120}))
        self.assertEqual(out["data"], {"id": 3, "ok": True, "ms": 120})

    def test_wallet_events_use_allow_listed_schema(self):
        out = json.loads(self.emit("wallet_fill", {"handle": "login:blinkit", "role": "password", "origin": "https://www.blinkit.com",
                                                   "outcome": "ok", "value": PW, "data": {"p": PW}}))
        self.assertEqual(set(out["data"]), {"handle", "role", "origin", "outcome"})

    def test_failed_redaction_drops_event_and_never_emits_raw(self):
        with mock.patch.object(redact, "scrub", side_effect=RuntimeError("boom")):
            self.assertEqual(self.emit("step", {"label": PW}), "")
        self.assertFalse(os.path.exists(self.log) and PW in open(self.log).read())

    def test_failed_line_redaction_replaces_line(self):
        with mock.patch.object(redact, "scrub_line", side_effect=RuntimeError("boom")):
            nimbusd.log_line("typed " + PW)
        self.assertNotIn(PW, open(self.log).read())

    def test_log_error_traceback_scrubbed(self):
        try:
            raise ValueError("bad " + PW)
        except ValueError:
            nimbusd.log_error("test")
        self.assertNotIn(PW, open(self.log).read())

    def test_model_note_scrubbed(self):
        note = {"browser": {"url": "https://x.test", "elements": [f"textbox 'card' value={CARD}", f"password field {PW}"],
                            "visible_text": f"Your OTP is 482913 and cvv: 737, pay me at canary.user@okhdfc"},
                "last_actions": [f"typed {PW}"], "hint": "Visa ••4242"}
        text = nimbusd.model_json(note)
        for s in ("CANARY", CARD, "482913", "737", "canary.user"):
            self.assertNotIn(s, text)
        self.assertIn("Visa ••4242", text)
        self.assertEqual(json.loads(text)["browser"]["url"], "https://x.test")

    def test_model_note_withheld_if_redaction_fails(self):
        with mock.patch.object(redact, "scrub", side_effect=RuntimeError):
            self.assertNotIn(PW, nimbusd.model_json({"x": PW}))

    def test_confirm_card_and_handoff_pass_through_schemas(self):
        out = json.loads(self.emit("confirm_card", {"id": "c", "merchant": "Blinkit", "total": 99.0, "payment_hint": "Visa ••4242",
                                                    "lines": [{"name": "Milk", "qty": 1, "unit_price": 99, "line_total": 99}],
                                                    "debug_dump": PW}))
        self.assertEqual(out["data"]["payment_hint"], "Visa ••4242")
        self.assertNotIn("debug_dump", out["data"])


if __name__ == "__main__":
    unittest.main()
