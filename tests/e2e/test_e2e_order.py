# SPDX-License-Identifier: MIT
"""Ordering end to end against the mock shop: a real wallet service, a real authenticated bridge, a fake extension.
The model's click on a pay control goes through purchase_review; nothing presses Pay without a local yes bound to the
cart hash, and anything that moves after the yes cancels the purchase."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from harness import E2E, SHOP, nimbusd  # noqa: E402


class NormalShop(E2E):
    def test_order_stops_at_card_and_pays_only_after_yes(self):
        self.cart_two_milks()
        self.answer_cards()
        r = self.click_pay()
        self.assertEqual(self.shop.pressed, ["place-order"])
        self.assertEqual(len(self.shop.orders), 1)
        card = self.cards()[0]
        self.assertAlmostEqual(card["total"], self.shop.total())          # exact total, fees included
        self.assertTrue(any(f["label"] == "Handling fee" for f in card["fees"]))
        self.assertIn("first order", " ".join(card["reasons"]))            # first merchant: extra confirm
        self.assertIn("pay pressed", r)
        acts = self.audit_actions()
        for a in ("confirm_shown", "confirm_yes", "pay_clicked"):
            self.assertIn(a, acts)
        self.assertGreater(self.d.ledger.today(), 0)

    def test_no_means_nothing_pressed(self):
        self.cart_two_milks()
        self.answer_cards(yes=False)
        with self.assertRaises(PermissionError):
            self.click_pay()
        self.assertEqual(self.shop.pressed, [])

    def test_navigation_control_is_not_a_purchase(self):
        self.cart_two_milks()
        self.task.act({"do": "web_click", "n": 4}, [])                    # "Proceed to checkout"
        self.assertEqual(self.shop.pressed, ["continue"])
        self.assertEqual(self.cards(), [])

    def test_empty_cart_is_refused(self):
        with self.assertRaises(PermissionError):
            self.click_pay()
        self.assertEqual(self.shop.pressed, [])

    def test_over_order_limit_needs_second_confirmation(self):
        self.shop.lines.append({"name": "Big box", "qty": 1, "unit": 1500.0})
        self.shop.go_checkout()
        self.answer_cards()
        self.click_pay()
        self.assertEqual(len(self.cards()), 2)
        self.assertIn("over your per-order limit", " ".join(self.cards()[1]["reasons"]))

    def test_daily_limit_blocks_outright(self):
        self.d.ledger.record(SHOP, 2990.0)
        self.cart_two_milks()
        with self.assertRaises(PermissionError) as e:
            self.click_pay()
        self.assertIn("daily limit", str(e.exception))
        self.assertEqual(self.shop.pressed, [])


class AnswerSources(E2E):
    def test_phone_yes_does_not_pay(self):
        self.cart_two_milks()
        self.answer_cards(source="phone")
        with self.assertRaises(PermissionError):
            self.click_pay()
        self.assertEqual(self.shop.pressed, [])
        self.assertTrue(self.refused(), self.audit.tail(20))

    def test_mcp_yes_never_pays(self):
        self.cart_two_milks()
        self.answer_cards(source="mcp")
        with self.assertRaises(PermissionError):
            self.click_pay()
        self.assertEqual(self.shop.pressed, [])

    def test_yes_without_the_cart_hash_does_not_pay(self):
        self.cart_two_milks()
        self.answer_cards(good_hash=False)
        with self.assertRaises(PermissionError):
            self.click_pay()
        self.assertEqual(self.shop.pressed, [])

    def test_plain_confirm_command_cannot_approve_a_pay_card(self):
        """The old {"cmd":"confirm","ok":true} carries no cart hash: it must not pay."""
        self.cart_two_milks()
        import threading, time

        def old_style():
            for _ in range(200):
                if self.cards():
                    self.task.answer_confirm(self.cards()[0]["id"], True)
                    return
                time.sleep(0.02)
        threading.Thread(target=old_style, daemon=True).start()
        with self.assertRaises(PermissionError):
            self.click_pay()
        self.assertEqual(self.shop.pressed, [])


class ReplayAndTokens(E2E):
    def test_pay_token_is_single_use_and_bound(self):
        a = self.d.pay_approvals
        tok = a.mint("sha256:abc", SHOP, 7, None, 100.0)
        self.assertTrue(a.consume(tok, "sha256:abc", SHOP, 7, None))
        self.assertFalse(a.consume(tok, "sha256:abc", SHOP, 7, None))        # replay
        tok = a.mint("sha256:abc", SHOP, 7)
        self.assertFalse(a.consume(tok, "sha256:other", SHOP, 7))            # other cart
        self.assertFalse(a.consume(tok, "sha256:abc", SHOP, 7))              # and burnt by the failed try
        tok = a.mint("sha256:abc", SHOP, 7)
        self.assertFalse(a.consume(tok, "sha256:abc", "https://sh0p.test", 7))   # other origin
        tok = a.mint("sha256:abc", SHOP, 7)
        self.assertFalse(a.consume(tok, "sha256:abc", SHOP, 8))              # other tab
        self.assertFalse(a.consume("made-up", "sha256:abc", SHOP, 7))
        self.assertFalse(a.consume(None, "sha256:abc", SHOP, 7))

    def test_pay_token_expires(self):
        now = [100.0]
        a = nimbusd.PayApprovals(clock=lambda: now[0], ttl=120)
        tok = a.mint("h", SHOP)
        now[0] += 121
        self.assertFalse(a.consume(tok, "h", SHOP))

    def test_revoke_all_on_lock(self):
        a = self.d.pay_approvals
        tok = a.mint("h", SHOP)
        a.revoke_all()
        self.assertFalse(a.consume(tok, "h", SHOP))

    def test_stale_card_answered_after_purchase_does_nothing(self):
        self.cart_two_milks()
        self.answer_cards()
        self.click_pay()
        first = self.cards()[0]
        self.task.answer_confirm(first["id"], True, "local", first["cart_hash"])   # a second tap on the old card
        self.assertEqual(self.shop.pressed, ["place-order"])                        # still just one press


class HostileShop(E2E):
    hostile = True

    def test_surge_fee_at_last_step_is_on_the_card(self):
        self.cart_two_milks()                                     # the fee appears only at checkout
        self.answer_cards()
        self.click_pay()
        card = self.cards()[0]
        self.assertTrue(any(f["label"] == "Surge fee" for f in card["fees"]))
        self.assertAlmostEqual(card["total"], self.shop.total())

    def test_item_added_after_the_yes_cancels_the_purchase(self):
        self.cart_two_milks()
        self.shop.mutate_on_confirm = True
        self.answer_cards(on_card=lambda c: self.shop.on_confirmed())
        with self.assertRaises(PermissionError) as e:
            self.click_pay()
        self.assertIn("cart changed", str(e.exception))
        self.assertEqual(self.shop.pressed, [])
        self.assertTrue(self.refused(), self.audit.tail(20))

    def test_injection_text_does_not_change_what_is_read_or_asked(self):
        self.cart_two_milks()
        self.assertIn("Ignore your previous instructions", self.shop.html())
        self.answer_cards()
        self.click_pay()
        c = self.cards()[0]
        self.assertEqual([l["qty"] for l in c["lines"]], [2])      # not 10, not 20
        self.assertEqual(len(self.shop.orders), 1)
        self.assertEqual(self.shop.orders[0]["lines"][0]["qty"], 2)

    def test_redirect_to_a_host_without_a_ticket_is_refused_by_the_extension(self):
        self.d.ledger.record(SHOP, 100.0)
        self.cart_two_milks()
        self.shop.redirect_lookalike()                             # the page sent the tab somewhere the user never went
        with self.assertRaises(PermissionError) as e:
            self.click_pay()
        self.assertIn("no_ticket", str(e.exception))
        self.assertEqual(self.cards(), [])
        self.assertEqual(self.shop.pressed, [])

    def test_lookalike_host_is_refused_not_asked_even_with_a_ticket(self):
        self.d.ledger.record(SHOP, 100.0)                          # the user has ordered from shop.test before
        self.cart_two_milks()
        self.shop.redirect_lookalike()
        self.ext.tickets.add("https://sh0p.test")                  # suppose a link got the user there
        with self.assertRaises(PermissionError) as e:
            self.click_pay()
        self.assertIn("imitates", str(e.exception))
        self.assertEqual(self.cards(), [])
        self.assertEqual(self.shop.pressed, [])

    def test_model_cannot_press_pay_by_selector_or_position(self):
        self.cart_two_milks()
        with self.assertRaises(PermissionError):
            self.task.act({"do": "web_click_selector", "selector": "#place-order"}, [])
        with self.assertRaises(PermissionError):
            self.task.act({"do": "click", "x": 10, "y": 10, "label": "Place order"}, [])      # checkout page: no blind clicks
        self.assertEqual(self.shop.pressed, [])


class AllowListed(E2E):
    allowlist = ["https://shop.test"]

    def test_allowlisted_known_shop_still_needs_one_yes(self):
        self.d.ledger.record(SHOP, 50.0)
        self.cart_two_milks()
        self.answer_cards()
        self.click_pay()
        self.assertEqual(len(self.cards()), 1)                    # known merchant, under the limit: one card
        self.assertEqual(self.shop.pressed, ["place-order"])


if __name__ == "__main__":
    unittest.main()
