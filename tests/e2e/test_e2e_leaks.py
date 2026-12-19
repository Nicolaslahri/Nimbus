# SPDX-License-Identifier: MIT
"""Canary-secret sweep. A whole session runs (wallet fills of a password, a card number, a UPI id and an address, a
page that echoes the filled password back, an order); then no sink may contain any canary in any encoding:
stdout events (which is also the phone stream and the bar's feed), nimbus.log, the model's page note and action
results, the debug-report scrubber, crash and logging hooks, the wallet audit log, and every frame that crossed the
bridge in either direction."""
import base64
import binascii
import io
import json
import logging
import os
import sys
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from harness import ADDR_LINE, CANARIES, CARD, E2E, MASTER, PHONE, PW, UPI, nimbusd, redact  # noqa: E402


def forms(secret: str) -> list[str]:
    raw = secret.encode()
    out = {secret, secret[::-1], base64.b64encode(raw).decode().rstrip("="), base64.urlsafe_b64encode(raw).decode().rstrip("="),
           binascii.hexlify(raw).decode(), urllib.parse.quote(secret), urllib.parse.quote(secret, safe=""),
           json.dumps(secret)[1:-1]}
    if secret.isdigit() and len(secret) >= 13:
        out |= {" ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "-".join(secret[i:i + 4] for i in range(0, len(secret), 4))}
    return [f for f in out if len(f) >= 6]


SECRETS = CANARIES + (PHONE,)


class Leaks(E2E):
    def assert_clean(self, name: str, text: str):
        for sec in SECRETS:
            for f in forms(sec):
                self.assertNotIn(f, text, f"{name} leaked {sec[:8]}... as {f[:12]}...")

    def session(self):
        """Fill four items through the real service and extension, then place an order."""
        self.shop.go_checkout()
        self.shop.search_add("milk", 1)
        self.answer_cards()
        t = self.task
        for handle, role, n in (("login:shop", "password", 1), ("card:hdfc", "cc-number", 5),
                                ("upi:primary", "upi-id", 2), ("addr:home", "address-line1", 2)):
            self.results = getattr(self, "results", []) + [t.act({"do": "wallet_fill", "handle": handle, "role": role, "n": n}, [])]
        self.assertEqual(self.shop.filled["password"], PW)            # it did reach the page...
        self.assertEqual(self.shop.filled["cc-number"], CARD)
        self.click_pay()                                               # ...and the order went through
        self.assertEqual(len(self.shop.orders), 1)

    def test_no_sink_contains_a_canary(self):
        self.session()
        # 1. events: stdout is the bar's feed, the phone stream and the MCP feed
        self.assert_clean("stdout events", self.out.getvalue())
        # 2. the log file
        self.assert_clean("nimbus.log", open(self.log).read() if os.path.exists(self.log) else "")
        # 3. what the model is told: action results, the page note (the page echoes the filled password back), tool output
        self.assert_clean("action results", "\n".join(self.results))
        self.assert_clean("wallet_list", self.task.wallet_list({}))
        win = {"id": "w", "app": "chromium", "recent": 0, "focused": True}
        with mock.patch.object(nimbusd, "visible_browser_window", return_value=win):
            note = self.task.page_note([win])
        self.assertIn("••••", json.dumps(note, ensure_ascii=False))     # the sensitive values were masked in the note
        self.assert_clean("page note", nimbusd.model_json(note))
        self.assert_clean("page note (raw json)", json.dumps(note, ensure_ascii=False))
        # 4. the debug report's scrubber applied to everything above, plus a hostile log line that carries the canaries
        # A secret is registered with the redactor while it is loaded (during a fill or unlock). Wiped ones with no
        # recognisable pattern (a plain password) cannot be matched afterwards: that limit is documented in wallet.md.
        from wallet.backends.base import SecretBuf
        import contextlib
        with contextlib.ExitStack() as stack:
            for sec, kind in ((PW, "password"), (MASTER, "master"), (CARD, "card.number"), (UPI, "upi"),
                              (ADDR_LINE, "address"), (PHONE, "phone")):
                stack.enter_context(SecretBuf(sec, kind))
            hostile = "typed " + " ".join(SECRETS) + " " + " ".join(f for sec in SECRETS for f in forms(sec))
            self.assert_clean("debug scrubber", nimbusd.redact(hostile))
        # 5. crash and logging hooks
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err), SecretBuf(PW, "password"):
            try:
                raise RuntimeError(f"boom {PW} {CARD} {UPI}")
            except RuntimeError:
                sys.excepthook(*sys.exc_info())
            logging.getLogger("e2e").error("failed with %s and %s", PW, CARD)
        self.assert_clean("crash hook / logging", err.getvalue())
        # 6. the wallet's audit log
        self.assert_clean("audit log", open(self.audit.path).read())
        # 7. every frame that crossed the bridge, both ways: the daemon never held a value
        self.assert_clean("bridge requests", "\n".join(self.ext.requests))
        self.assert_clean("bridge replies", "\n".join(self.ext.replies))

    def test_fills_are_audited_with_handles_only(self):
        self.session()
        fills = [e for e in self.audit.tail(200) if e["action"] == "fill"]
        self.assertEqual(sorted(e["handle"] for e in fills), ["addr:home", "card:hdfc", "login:shop", "upi:primary"])

    def test_typed_text_for_secret_fields_never_appears(self):
        self.shop.go_checkout()
        self.task.page = {"elements": [{"n": 1, "role": "textbox", "name": "Password", "type": "password", "value": PW}]}
        line = nimbusd.page_element_line(self.task.page["elements"][0] | {"box": [0, 0, 1, 1]})
        self.assertNotIn(PW, line)
        out = self.task._run_actions([{"do": "web_type", "n": 1, "text": PW, "enter": True}], [])
        self.assert_clean("step events and results", self.out.getvalue() + "\n".join(out))
        self.assertEqual(self.shop.filled, {})                         # and it was not typed into the page either

    def test_loaded_secret_is_scrubbed_from_an_event_and_the_log(self):
        from wallet.backends.base import SecretBuf
        with SecretBuf("CANARY-late-pw-5521!", "password"):
            nimbusd.emit("say", "your password is CANARY-late-pw-5521!")
        self.assertNotIn("CANARY-late-pw-5521!", self.out.getvalue())
        self.assertNotIn("CANARY-late-pw-5521!", open(self.log).read())


if __name__ == "__main__":
    unittest.main()
