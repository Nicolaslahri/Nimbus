# SPDX-License-Identifier: MIT
"""Confirmation card and pay gate: card only from a verified cart, single-use bound tokens, signed mandate."""
import dataclasses
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import shopcore_fakes as K  # noqa: E402
from shop import cart as C  # noqa: E402
from shop import confirm as X  # noqa: E402
from shop import policy as P  # noqa: E402
from shop.intent import freeze  # noqa: E402
from wallet import events  # noqa: E402
from test_shop_core_cart import BREAD, MILK, PICKS, snap  # noqa: E402


class Gate(unittest.TestCase):
    def setUp(self):
        self.clock = K.Clock()
        self.audit = K.Audit()
        self.frozen = freeze(K.make_intent())
        self.gate = X.PayGate(audit=self.audit, clock=self.clock, wall=self.clock)
        self.policy = P.Policy(P.Limits(), [K.ORIGIN])
        self.snap = snap()
        self.card = self.make_card(self.snap)

    def make_card(self, s, extra=(), warnings=False):
        v = C.verify_cart(self.frozen, s, picks=PICKS, address=K.ADDR)
        d = P.PolicyDecision(True, extra_confirms=tuple(extra), reasons=("because",) * len(extra))
        return X.build_card(v, self.frozen, d, address_hint="Home, Pune 411001", payment_hint="UPI", wall=self.clock)

    def present(self, card=None, s=None, tab=7, frame=0):
        card = card or self.card
        self.gate.present(card, self.frozen, tab=tab, frame=frame, picks=PICKS, address=K.ADDR)
        return card

    def approve(self, card=None, **kw):
        card = card or self.card
        kw.setdefault("source", "local_ui")
        return self.gate.approve(card.card_id, **kw)

    def redeem(self, token, reread=None, origin=K.ORIGIN, tab=7, frame=0):
        return self.gate.redeem(token, reread=reread if reread is not None else self.snap, origin=origin, tab=tab, frame=frame)


class BuildCard(Gate):
    def test_card_content(self):
        c = self.card
        self.assertEqual(c.total_paise, 12800)
        self.assertEqual(c.total_text, "Rs 128")
        self.assertEqual([l.quantity for l in c.lines], [2, 1])
        self.assertEqual(c.origin, K.ORIGIN)
        self.assertEqual(c.cart_hash, C.cart_hash(self.snap))
        self.assertEqual(c.intent_hash, self.frozen.hash)
        self.assertEqual(c.slot_or_eta, "10-15 min")
        self.assertAlmostEqual(c.expires_at, K.NOW + X.CARD_TTL_S)

    def test_event_matches_schema_and_survives_sanitize(self):
        ev = self.card.to_event()
        clean = events.sanitize("confirm_card", ev)
        for k in ("id", "task", "merchant", "origin", "lines", "fees", "total", "address_display", "cart_hash", "expires_at"):
            self.assertEqual(clean[k], ev[k], k)
        self.assertEqual(clean["lines"][0]["qty"], 2)
        self.assertIn("Home, Pune 411001", ev["address_display"])

    def test_refuses_blocking_cart(self):
        s = snap(extras=(("Delivery tip", 20),))
        v = C.verify_cart(self.frozen, s, picks=PICKS, address=K.ADDR)
        with self.assertRaises(X.CardRefused) as e:
            X.build_card(v, self.frozen, P.PolicyDecision(True))
        self.assertEqual(e.exception.reason, "cart_not_verified")

    def test_refuses_unreadable_total(self):
        v = C.verify_cart(self.frozen, snap(total=None), picks=PICKS, address=K.ADDR)
        with self.assertRaises(X.CardRefused):
            X.build_card(v, self.frozen, P.PolicyDecision(True))

    def test_refuses_unverified_snapshot(self):
        hand = C.Verification(self.snap, (), C.cart_hash(self.snap), self.frozen.hash)
        with self.assertRaises(X.CardRefused):
            X.build_card(hand, self.frozen, P.PolicyDecision(True))
        with self.assertRaises(X.CardRefused):
            X.build_card(self.snap, self.frozen, P.PolicyDecision(True))        # a raw snapshot is not a Verification

    def test_refuses_when_policy_blocks(self):
        v = C.verify_cart(self.frozen, self.snap, picks=PICKS, address=K.ADDR)
        with self.assertRaises(X.CardRefused) as e:
            X.build_card(v, self.frozen, P.PolicyDecision(False, blocks=("merchant_not_allowed",)))
        self.assertIn("policy_blocked", e.exception.reason)

    def test_refuses_other_intent(self):
        v = C.verify_cart(self.frozen, self.snap, picks=PICKS, address=K.ADDR)
        other = freeze(K.make_intent(max_total_paise=77777))
        with self.assertRaises(X.CardRefused):
            X.build_card(v, other, P.PolicyDecision(True))

    def test_refuses_tampered_intent(self):
        v = C.verify_cart(self.frozen, self.snap, picks=PICKS, address=K.ADDR)
        object.__setattr__(self.frozen.intent, "max_total_paise", 10 ** 8)
        with self.assertRaises(Exception):
            X.build_card(v, self.frozen, P.PolicyDecision(True))


class Tokens(Gate):
    def test_happy_path(self):
        self.present()
        tok = self.approve()
        res = self.redeem(tok)
        self.assertTrue(res.ok, res.reason)
        self.assertIsInstance(res.permit, X.PayPermit)
        self.assertEqual((res.permit.total_paise, res.permit.origin), (12800, K.ORIGIN))
        self.assertEqual(self.audit.actions(), ["confirm_shown", "confirm_yes", "pay_clicked"])

    def test_single_use_replay_and_double_click(self):
        self.present()
        tok = self.approve()
        self.assertTrue(self.redeem(tok).ok)
        for _ in range(3):
            r = self.redeem(tok)
            self.assertFalse(r.ok)
            self.assertEqual(r.reason, "token_used")
        self.assertEqual(self.audit.actions().count("pay_clicked"), 1)

    def test_double_yes_mints_once(self):
        self.present()
        self.approve()
        with self.assertRaises(X.ApprovalRefused) as e:
            self.approve()
        self.assertEqual(e.exception.reason, "already_approved")

    def test_token_string_replay_and_forgery(self):
        self.present()
        tok = self.approve()
        self.assertEqual(self.redeem("forged-token").reason, "unknown_token")
        self.assertTrue(self.redeem(tok.reveal()).ok)
        self.assertEqual(self.redeem(tok.reveal()).reason, "token_used")

    def test_expired_token(self):
        self.present()
        tok = self.approve()
        self.clock.advance(X.TOKEN_TTL_S + 1)
        r = self.redeem(tok)
        self.assertEqual(r.reason, "token_expired")
        self.assertTrue(r.retryable)
        self.assertEqual(self.redeem(tok).reason, "token_used")            # expiry burned it

    def test_expired_card_cannot_be_approved(self):
        self.present()
        self.clock.advance(X.CARD_TTL_S + 1)
        with self.assertRaises(X.ApprovalRefused) as e:
            self.approve()
        self.assertEqual(e.exception.reason, "card_expired")

    def test_cart_mutated_after_card(self):
        self.present()
        tok = self.approve()
        changed = snap(items=(dict(MILK, qty=3, line_total=81), BREAD))
        r = self.redeem(tok, reread=changed)
        self.assertFalse(r.ok)
        self.assertIn(r.reason, ("cart_findings", "cart_changed"))
        self.assertIsNone(r.permit)
        self.assertEqual(self.redeem(tok).reason, "token_used")            # the token is gone; a new card is needed
        self.assertNotIn("pay_clicked", self.audit.actions())

    def test_fee_appears_at_the_last_step(self):
        self.present()
        tok = self.approve()
        r = self.redeem(tok, reread=snap(fees=(("Delivery fee", 25), ("Handling fee", 4), ("Platform fee", 9))))
        self.assertEqual(r.reason, "cart_changed")                          # allowed kind, but not what the user saw

    def test_hidden_charge_total_changes_only(self):
        self.present()
        tok = self.approve()
        r = self.redeem(tok, reread=snap(total=140))
        self.assertFalse(r.ok)

    def test_total_unreadable_at_reread(self):
        self.present()
        tok = self.approve()
        r = self.redeem(tok, reread=snap(total=None))
        self.assertEqual(r.reason, "total_unreadable")

    def test_reread_missing(self):
        self.present()
        tok = self.approve()
        r = self.gate.redeem(tok, reread=None, origin=K.ORIGIN, tab=7, frame=0)
        self.assertEqual(r.reason, "total_unreadable")

    def test_binding_origin_tab_frame(self):
        for kw, reason in (({"origin": "https://shop.test.evil.com"}, "binding_mismatch"), ({"tab": 8}, "binding_mismatch"),
                           ({"frame": 3}, "binding_mismatch")):
            self.setUp()
            self.present()
            tok = self.approve()
            self.assertEqual(self.redeem(tok, **kw).reason, reason)

    def test_reread_from_other_origin(self):
        self.present()
        tok = self.approve()
        r = self.redeem(tok, reread=snap(origin="https://evil.test"))
        self.assertEqual(r.reason, "origin_changed")

    def test_new_card_supersedes_old_tokens(self):
        self.present()
        old = self.approve()
        card2 = self.make_card(self.snap)
        self.present(card2)
        self.assertEqual(self.redeem(old).reason, "token_used")
        with self.assertRaises(X.ApprovalRefused) as e:
            self.approve()
        self.assertEqual(e.exception.reason, "card_superseded")
        self.assertTrue(self.redeem(self.approve(card2), ).ok)

    def test_remote_yes_refused_by_default(self):
        self.present()
        for src in ("phone", "mcp", "api", "model", "remote", "", "LOCAL_UI"):
            with self.assertRaises(X.ApprovalRefused) as e:
                self.approve(source=src)
            self.assertEqual(e.exception.reason, "local_yes_required", src)

    def test_remote_yes_when_enabled(self):
        g = X.PayGate(audit=self.audit, clock=self.clock, wall=self.clock, allow_remote_yes=True)
        g.present(self.card, self.frozen, tab=7, frame=0, picks=PICKS, address=K.ADDR)
        g.approve(self.card.card_id, source="phone")
        g2 = X.PayGate(audit=self.audit, clock=self.clock, wall=self.clock, allow_remote_yes=True)
        g2.present(self.card, self.frozen, tab=7, frame=0)
        with self.assertRaises(X.ApprovalRefused):
            g2.approve(self.card.card_id, source="model")                    # never a model source, even when remote is on

    def test_extra_confirms_must_be_acknowledged(self):
        card = self.make_card(self.snap, extra=(P.FIRST_TIME_MERCHANT, P.OVER_ORDER_LIMIT))
        self.present(card)
        with self.assertRaises(X.ApprovalRefused) as e:
            self.approve(card)
        self.assertIn("extra_confirm_missing", e.exception.reason)
        with self.assertRaises(X.ApprovalRefused):
            self.approve(card, acknowledged=[P.FIRST_TIME_MERCHANT])
        self.assertTrue(self.redeem(self.approve(card, acknowledged=[P.FIRST_TIME_MERCHANT, P.OVER_ORDER_LIMIT])).ok)

    def test_unknown_card(self):
        with self.assertRaises(X.ApprovalRefused):
            self.gate.approve("nope", source="local_ui")

    def test_revoke_all(self):
        self.present()
        tok = self.approve()
        self.gate.revoke_all()
        self.assertFalse(self.redeem(tok).ok)

    def test_token_is_opaque(self):
        self.present()
        tok = self.approve()
        for s in (repr(tok), str(tok), f"{tok}", json.dumps({"c": tok.card_id})):
            self.assertNotIn(tok.reveal(), s)
        self.assertGreaterEqual(len(tok.reveal()), 32)

    def test_permit_is_single_use(self):
        self.present()
        res = self.redeem(self.approve())
        self.assertTrue(res.permit.consume())
        self.assertFalse(res.permit.consume())

    def test_wrapper_functions(self):
        self.present()
        tok = X.mint_pay_token(self.gate, self.card.card_id, source="local_ui")
        self.assertTrue(X.redeem_pay_token(self.gate, tok, reread=self.snap, origin=K.ORIGIN, tab=7, frame=0).ok)


class AuditFailsClosed(Gate):
    def test_cannot_present_without_audit(self):
        self.gate = X.PayGate(audit=K.Audit(fail=True), clock=self.clock, wall=self.clock)
        with self.assertRaises(X.AuditFailure):
            self.present()

    def test_cannot_approve_without_audit(self):
        self.present()
        self.audit.fail = True
        with self.assertRaises(X.AuditFailure):
            self.approve()

    def test_cannot_pay_without_audit(self):
        self.present()
        tok = self.approve()
        self.audit.fail = True
        r = self.redeem(tok)
        self.assertEqual((r.ok, r.reason), (False, "audit_unavailable"))


class Mandate(Gate):
    KEY = b"k" * 32

    def test_signed_and_verifiable(self):
        sink = []
        self.gate = X.PayGate(audit=self.audit, clock=self.clock, wall=self.clock, mandate_key=self.KEY, mandate_sink=sink.append)
        self.present()
        self.approve()
        self.assertEqual(len(sink), 1)
        rec = sink[0]
        self.assertTrue(X.verify_mandate(rec, self.KEY))
        self.assertEqual((rec["cart_hash"], rec["intent_hash"], rec["total_paise"]), (self.card.cart_hash, self.frozen.hash, 12800))
        self.assertEqual(rec["decision"]["source"], "local_ui")
        row = [f for a, f in self.audit.rows if a == "confirm_yes"][0]
        self.assertTrue(row["reason"].startswith("mandate:"))

    def test_tamper_and_wrong_key(self):
        rec = X.build_mandate(self.card, source="local_ui", acknowledged=[], at=K.NOW, key=self.KEY)
        self.assertTrue(X.verify_mandate(rec, self.KEY))
        self.assertFalse(X.verify_mandate(rec, b"x" * 32))
        bad = dict(rec, total_paise=1)
        self.assertFalse(X.verify_mandate(bad, self.KEY))
        self.assertFalse(X.verify_mandate({k: v for k, v in rec.items() if k != "sig"}, self.KEY))

    def test_unsigned_without_key_and_no_secrets(self):
        rec = X.build_mandate(self.card, source="local_ui", acknowledged=["x"], at=K.NOW, key=None)
        self.assertNotIn("sig", rec)
        text = json.dumps(rec)
        for needle in ("password", "cvv", "4242", K.ADDR_TEXT):
            self.assertNotIn(needle, text)

    def test_broken_sink_does_not_block_or_leak(self):
        def boom(rec):
            raise RuntimeError("sink down")
        self.gate = X.PayGate(audit=self.audit, clock=self.clock, wall=self.clock, mandate_key=self.KEY, mandate_sink=boom)
        self.present()
        self.assertTrue(self.redeem(self.approve()).ok)


if __name__ == "__main__":
    unittest.main()
