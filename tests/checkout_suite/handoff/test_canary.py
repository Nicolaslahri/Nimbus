"""Canary test: run everything these modules do with secrets in reach, and prove no emitted byte carries one.

"Emitted" = every repr/str of every object handed back, the wallet audit log, metrics JSONL on disk, stdout, stderr,
logging records, exception messages, and handoff cards. Each canary is searched in raw form and in the usual
encodings (base64 at three alignments, hex, url-encoding, JSON, rot13, reversed, utf-16, card groupings).
"""
import contextlib
import io
import json
import logging
import os
import tempfile
import unittest

from tests.checkout_suite.handoff.support import FakeClock, G, canary_variants, fld, txt

from checkout.desktop import build_form_graph, plan_desktop_fill
from checkout.handoff import (HandoffWaiter, RecordingCapture, build_card, detect_handoffs, request_cvv_secure_input)
from checkout.metrics import JsonlMetricsSink, RunMetrics
from checkout.types import FieldRef, HandoffKind as K, PageKind
from checkout.wallet_bridge import Confirmation, FillRole, StubItem, StubWallet, WalletRefusal

CART = "cd" * 16


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class CanaryTests(unittest.TestCase):
    def test_nothing_emitted_contains_a_canary_in_any_encoding(self):
        out, err = io.StringIO(), io.StringIO()
        lh = ListHandler()
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(lh)
        root.setLevel(logging.DEBUG)
        emitted: list[str] = []
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                    tempfile.TemporaryDirectory() as d:
                w = StubWallet(task_origins=["https://shop.example"], clock=FakeClock(), per_order_limit="5000")
                extra = StubItem("login:notepad", "notepad login", {FillRole.PASSWORD: "CANARY-app-pw-77aa"},
                                 bound_hosts=("app:notepad",))
                w._items[extra.handle] = extra
                canaries = list(w.all_canaries())
                self.assertGreater(len(canaries), 15)
                for c in canaries:  # (sanity: the variants really exist)
                    self.assertGreater(len(canary_variants(c)), 8)
                canaries_lower = [v.lower() for c in canaries for v in canary_variants(c)]

                sink = JsonlMetricsSink(os.path.join(d, "m.jsonl"))
                run = RunMetrics(sink, origin="https://user:" + canaries[0] + "@shop.example/cart?pw=" + canaries[1],
                                 run_id=canaries[2])

                # ---- web side: page text may contain anything, including a canary; outputs must not echo it
                page_text = f"Enter the OTP {canaries[3]} sent to you. Verified by Visa Amount INR 10.00 XXXX4242"
                web = G(txt("t", page_text, label=canaries[4]), fld("o", name="otp", label=canaries[5]),
                        fld("c", autocomplete=("cc-csc",), label="CVV"), origin="https://shop.example")
                sigs = detect_handoffs(web)
                self.assertTrue(sigs)
                for s in sigs:
                    emitted += [repr(s), str(s), repr(s.evidence), repr(build_card(s)), build_card(s).body,
                                build_card(s).body_hi, repr(s.nids)]
                    run.handoff(s.kind)

                # ---- wallet side
                emitted.append(repr(w.list_handles()))
                self.assertTrue(w.authorise_origin("login:blinkit", "https://www.blinkit.com"))
                for role in ("username", "password", "totp", "cc-number"):
                    t = w.request_fill("login:blinkit", role, FieldRef("x"))
                    emitted += [repr(t), str(t)]
                    if t.ok:
                        sec = w.native_host.redeem(t.nonce, "https://www.blinkit.com", "", role)
                        emitted += [repr(sec), str(sec), f"{sec}", f"{sec!r}"]
                self.assertTrue(w.authorise_origin("card:hdfc-visa", "https://shop.example", "https://js.stripe.com"))
                for role in ("cc-number", "cc-name", "cc-exp", "cc-csc"):
                    t = w.request_fill("card:hdfc-visa", role, FieldRef("c", "f", "https://js.stripe.com"))
                    emitted += [repr(t)]
                    if t.ok:
                        emitted.append(repr(w.native_host.redeem(t.nonce, "https://shop.example",
                                                                 "https://js.stripe.com", role)))
                sec_sig = [s for s in sigs if s.kind == K.CVV][0]
                tkt = request_cvv_secure_input(w, sec_sig, "card:hdfc-visa", FieldRef("c", "f", "https://js.stripe.com"))
                emitted.append(repr(tkt))
                emitted.append(repr(w.native_host.provide_secure_input(tkt.nonce, "000", "https://shop.example",
                                                                       "https://js.stripe.com")))
                # refusals and their messages
                for bad in ("https://evil.example", "https://blinkit.com.evil.io"):
                    w.authorise_origin("login:blinkit", bad)
                    emitted.append(repr(w.request_fill("login:blinkit", "password", FieldRef("p"))))
                try:
                    w.native_host.redeem("bogus", "https://x.example", "", "password")
                except WalletRefusal as e:
                    emitted += [str(e), repr(e)]
                # pay tokens
                tok = w.mint_pay_token(CART, "100.00", "https://shop.example", "t", "f",
                                       confirmation=Confirmation.from_ui(CART, "100.00", "https://shop.example"))
                self.assertTrue(w.consume_pay_token(tok, CART, "100.00", "https://shop.example", "t", "f"))
                try:
                    w.mint_pay_token(CART, canaries[6], "https://shop.example")
                except (WalletRefusal, ValueError) as e:
                    emitted += [str(e), repr(e)]
                # hostile audit events with canaries in every slot
                for k in ("action", "handle", "role", "origin", "frame_origin", "outcome", "reason", "cart_hash",
                          "kind", "tab", "frame", "password", "value", "secret"):
                    w.audit({k: canaries[7], "action": canaries[8], "reason": canaries[9],
                             "origin": "https://shop.example/?p=" + canaries[10]})
                emitted.append(repr(w.audit_log))
                emitted.append(json.dumps(w.audit_log))

                # ---- desktop side: tree carries live values (password, email); graph and plans must not
                tree = {"role": "window", "name": "Acme", "children": [
                    {"role": "edit", "name": "User", "value": canaries[0], "automation_id": "u"},
                    {"role": "edit", "name": "Secret", "is_password": True, "value": canaries[1], "automation_id": "p"},
                    {"role": "text", "name": "Enter OTP"}]}
                g = build_form_graph(tree, app="notepad", platform="uia")
                emitted += [repr(g), json.dumps([n.__dict__ if hasattr(n, "__dict__") else str(n) for n in g.nodes],
                                                default=str)]
                pw = [n for n in g.nodes if n.input_type == "password"][0]
                plan = plan_desktop_fill(w, "login:notepad", "password", pw, g, platform="uia")
                self.assertTrue(plan.ok, plan.reason)
                emitted.append(repr(plan))

                # ---- wait loop with notifier
                cards, cap = [], RecordingCapture()
                pages = [web, G(fld("a", label="Address"), path="/address"), G(fld("a", label="Address"), path="/address")]
                it = iter(pages)
                waiter = HandoffWaiter(lambda: next(it, pages[-1]),
                                       lambda gr: PageKind.address if gr.url_path == "/address" else PageKind.unknown,
                                       capture=cap, clock=FakeClock(), notify=cards.append)
                outcome = waiter.wait(sigs[0])
                emitted += [repr(outcome), repr(cards), repr(cap.history)]

                # ---- metrics with hostile inputs
                run.classification(5, 4, [0.9, 0.8], fallback=1)
                run.refusal(canaries[11])
                run.cart_finding(canaries[12], canaries[13])
                run.step(canaries[14])
                run.unknown_field(role=canaries[15], input_type=canaries[0], lang=canaries[1])
                sink.record(canaries[2], value=canaries[3], note=canaries[4].lower(), origin=canaries[5].lower(),
                            outcome=canaries[6].lower(), blob={"x": canaries[7]}, lst=[canaries[8]])
                summary = run.end(canaries[9])
                emitted.append(json.dumps(summary))
                with open(os.path.join(d, "m.jsonl"), encoding="utf-8") as fh:
                    emitted.append(fh.read())

            emitted += [out.getvalue(), err.getvalue(), "\n".join(lh.lines)]
        finally:
            root.removeHandler(lh)
            root.setLevel(old_level)

        blob = "\n".join(emitted).lower()
        self.assertGreater(len(blob), 2000)
        # the page-text canaries (3, 4, 5) are not wallet secrets but must not be echoed either
        for needle in canaries_lower:
            self.assertNotIn(needle, blob, f"leaked: {needle[:12]}...")

    def test_variants_catch_encodings(self):
        import base64
        c = "CANARY-pw-abc123"
        v = {x.lower() for x in canary_variants(c)}
        self.assertIn(base64.b64encode(c.encode()).decode().lower(), v)
        self.assertIn(c.encode().hex(), v)
        self.assertIn("canary-pw-abc123", v)
        # a deliberately leaky blob is caught
        leak = "token=" + base64.urlsafe_b64encode(c.encode()).decode()
        self.assertTrue(any(x.lower() in leak.lower() for x in canary_variants(c)))


if __name__ == "__main__":
    unittest.main()
