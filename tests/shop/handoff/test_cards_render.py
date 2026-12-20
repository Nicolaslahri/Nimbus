# SPDX-License-Identifier: MIT
"""Card rendering and behaviour, from fixtures, in an offscreen QML engine (confirm, warning, handoff, approval)."""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
import fixtures as fx  # noqa: E402
import qt_harness as q  # noqa: E402
from wallet import events as wevents  # noqa: E402

FAST = 10


@unittest.skipUnless(q.AVAILABLE, "PySide6 not installed")
class Base(unittest.TestCase):
    def open(self, qml, props, **kw):
        h = q.Harness(qml, props, **kw)
        self.addCleanup(h.close)
        return h

    def no_markup(self, h):
        self.assertEqual(h.not_plain(), [], "every visible Text must be Text.PlainText")


class FixtureContract(unittest.TestCase):
    def test_fixtures_survive_the_event_schema(self):
        for name in ("confirm", "confirm_first_time", "confirm_over_limit", "confirm_address_change", "confirm_blocked"):
            d = getattr(fx, name)()
            got = wevents.sanitize("confirm_card", d)
            for k, v in d.items():
                if k in ("origin", "payment_hint"):
                    continue
                self.assertEqual(got.get(k), v, f"{name}.{k} was altered by the schema")
        for st in ("waiting_user_otp", "waiting_user_upi", "waiting_user_3ds", "waiting_user_cvv", "confirming_result", "done"):
            got = wevents.sanitize("handoff", {"task": "t1", "state": st, "merchant": "Blinkit", "message": "x", "cancellable": True})
            self.assertEqual(got["state"], st)


class ConfirmCard(Base):
    def card(self, d, **extra):
        return self.open("shop_confirm_card.qml", {"armDelayMs": FAST, **extra, "model": d})

    def test_basic_card_shows_everything_the_user_pays_for(self):
        h = self.card(fx.confirm())
        t = h.blob()
        for s in ("Order from Blinkit?", "https://www.blinkit.com", "2 × Amul Taaza Toned Milk 500 ml", "₹54.00",
                  "1 × Britannia Brown Bread", "Handling fee", "₹2.00", "Delivery charge", "₹25.00",
                  "Total, including fees", "₹126.00", "Home, Pune 411001", "UPI ••@okhdfc", "10 minutes", "Pay ₹126.00"):
            self.assertIn(s, t)
        self.assertEqual(h.text_of("total"), "₹126.00")
        self.assertEqual(h.count("ack"), 0)
        self.assertEqual(h.count("reason"), 0)
        self.no_markup(h)
        img = h.shot("confirm_basic")
        self.assertGreater(q.distinct_colors(img), 40)

    def test_pay_is_disabled_for_a_moment_then_one_click_pays_once(self):
        h = self.open("shop_confirm_card.qml", {"model": fx.confirm()})     # default 900 ms arming
        self.assertFalse(h.enabled("pay"))
        self.assertEqual(h.click("pay"), "disabled")
        self.assertEqual(h.emitted(), [])
        q.spin(1000)
        self.assertTrue(h.enabled("pay"))
        self.assertEqual(h.click("pay"), "ok")
        self.assertEqual(h.click("pay"), "disabled")
        self.assertEqual(h.emitted(), [["decided", "pay"]])

    def test_cancel_and_review(self):
        h = self.card(fx.confirm())
        q.spin(50)
        h.click("review")
        h.click("cancel")
        self.assertEqual(h.emitted(), [["decided", "review"], ["decided", "cancel"]])

    def test_indian_digit_grouping_and_currency(self):
        h = self.card(fx.confirm())
        f = lambda n, cur=None: h.js_inr(n, cur)  # noqa: E731
        for n, want in ((123456.5, "₹1,23,456.50"), (1234567, "₹12,34,567.00"), (999, "₹999.00"),
                        (1000, "₹1,000.00"), (0.5, "₹0.50"), (-30, "-₹30.00"), (10000000, "₹1,00,00,000.00")):
            self.assertEqual(f(n), want)
        self.assertEqual(f(50, "USD"), "USD 50.00")

    def test_first_time_merchant_needs_the_switch(self):
        h = self.card(fx.confirm_first_time())
        q.spin(50)
        self.assertEqual(h.count("reason"), 1)
        self.assertIn("First order from this shop", h.blob())
        self.assertIn("You have not ordered from blinkit.com before.", h.blob())
        self.assertNotIn("first_time_merchant:", h.blob())
        self.assertEqual(h.count("ack"), 1)
        self.assertFalse(h.enabled("pay"))
        self.assertEqual(h.click("pay"), "disabled")
        h.set_prop("acknowledged", True)
        self.assertTrue(h.enabled("pay"))
        h.click("pay")
        self.assertEqual(h.emitted(), [["decided", "pay"]])
        h.shot("confirm_first_time")

    def test_over_limit_and_address_change_variants(self):
        h = self.card(fx.confirm_over_limit())
        self.assertIn("Above your limit", h.blob())
        self.assertIn("₹1,250.00 is above your", h.blob())
        self.assertEqual(h.text_of("total"), "₹1,250.00")
        self.assertFalse(h.enabled("pay") and True)
        h2 = self.card(fx.confirm_address_change())
        q.spin(50)
        self.assertIn("Different address", h2.blob())
        self.assertIn("Office, Mumbai 400051", h2.blob())
        self.assertFalse(h2.enabled("pay"))
        h2.shot("confirm_address_change")

    def test_several_reasons_all_shown(self):
        d = fx.confirm_over_limit()
        d["reasons"].append("first_time_merchant: First time.")
        d["reasons"].append("address_change: New place.")
        h = self.card(d)
        self.assertEqual(h.count("reason"), 3)

    def test_blocking_finding_can_never_be_paid(self):
        h = self.card(fx.confirm_blocked())
        q.spin(50)
        self.assertIn("Blocked: Cart has 10", h.blob())
        self.assertEqual(h.count("ack"), 0)
        h.set_prop("acknowledged", True)
        self.assertFalse(h.enabled("pay"))
        self.assertEqual(h.count("pay"), 0)                 # no Pay button is even drawn
        self.assertNotEqual(h.click("pay"), "ok")
        self.assertEqual(h.emitted(), [])
        h.shot("confirm_blocked")

    def test_expired_confirmation_cannot_pay(self):
        h = self.card(fx.confirm(expires_at=1.0))
        q.spin(50)
        self.assertFalse(h.enabled("pay"))
        self.assertIn("expired", h.blob())
        h2 = self.card(fx.confirm(expires_at=4102444800.0))
        q.spin(50)
        self.assertTrue(h2.enabled("pay"))
        self.assertNotIn("expired", h2.blob())

    def test_a_new_card_resets_the_ack_and_the_sent_flag(self):
        h = self.card(fx.confirm_first_time())
        q.spin(50)
        h.set_prop("acknowledged", True)
        h.click("pay")
        self.assertTrue(h.card.property("sent"))
        h.card.setProperty("model", fx.clone(fx.confirm_first_time()))
        q.spin(80)
        self.assertFalse(h.card.property("sent"))
        self.assertFalse(h.card.property("acknowledged"))

    def test_zero_or_missing_total_cannot_pay(self):
        h = self.card(fx.confirm(total=0))
        q.spin(50)
        self.assertFalse(h.enabled("pay"))

    def test_hostile_product_names_are_drawn_as_plain_text(self):
        h = self.card(fx.confirm_hostile())
        t = h.blob()
        self.assertIn("<b>FREE</b>", t)
        self.assertIn("onerror=alert(1)", t)
        self.assertIn("<a href='https://evil.example'>Tip</a>", t)
        self.no_markup(h)

    def test_very_long_name_does_not_break_layout(self):
        d = fx.confirm(lines=[{"name": "Milk " * 200, "qty": 1, "unit_price": 1, "line_total": 1}], total=1)
        h = self.card(d)
        self.assertLess(h.root.property("height"), 900)

    def test_escape_cancels(self):
        h = self.card(fx.confirm())
        h.focus("origin")
        h.card.forceActiveFocus()
        from PySide6.QtCore import Qt
        h.key(Qt.Key_Escape)
        self.assertEqual(h.emitted(), [["decided", "cancel"]])


class WarningCards(Base):
    def test_cart_changed_has_no_pay_and_lists_findings(self):
        h = self.open("shop_warning_card.qml", {"model": fx.warning_cart_changed()})
        t = h.blob()
        self.assertEqual(h.text_of("title"), "Cart changed")
        self.assertIn("Extra item: Energy Drink × 10", t)
        self.assertIn("New fee: Surge charge ₹30", t)
        self.assertEqual(h.count("finding"), 2)
        self.assertNotRegex(t, r"\bPay\b")
        self.assertEqual(h.count("pay"), 0)
        h.click("review")
        h.click("stop")
        self.assertEqual(h.emitted(), [["decided", "review"], ["decided", "stop"]])
        self.no_markup(h)
        h.shot("warning_cart_changed")

    def test_wrong_site_shows_both_origins_and_offers_back(self):
        h = self.open("shop_warning_card.qml", {"model": fx.warning_wrong_site()})
        t = h.blob()
        self.assertEqual(h.text_of("title"), "Wrong site")
        self.assertIn("Expected  https://www.blinkit.com", t)
        self.assertIn("Now on  https://xn--blinkt-9ve.com", t)
        self.assertIn("filled nothing", t)
        self.assertEqual(h.count("review"), 0)
        h.click("back")
        h.click("stop")
        self.assertEqual(h.emitted(), [["decided", "back"], ["decided", "stop"]])
        h.shot("warning_wrong_site")

    def test_card_hidden_without_a_model(self):
        h = self.open("shop_warning_card.qml", {})
        self.assertFalse(h.card.property("visible"))


class HandoffCard(Base):
    def card(self, st, **over):
        return self.open("shop_handoff_card.qml", {"model": fx.handoff(st, **over)})

    def test_each_waiting_state_has_its_own_title_and_a_cancel(self):
        cases = (("waiting_user_otp", {"purpose": "login", "message": "Type the code"}, "Enter the code"),
                 ("waiting_user_otp", {"purpose": "payment"}, "Enter your bank's code"),
                 ("waiting_user_upi", {"upi_view": "qr"}, "Scan with your UPI app"),
                 ("waiting_user_upi", {"upi_view": "app"}, "Approve in your UPI app"),
                 ("waiting_user_3ds", {}, "Finish the bank check"),
                 ("confirming_result", {}, "Checking your order"))
        for st, over, title in cases:
            h = self.card(st, **over)
            self.assertEqual(h.text_of("title"), title, (st, over))
            self.assertEqual(h.count("cancel"), 1)
            self.assertIn("Screenshots paused", h.blob())
            self.assertIn("0:42", h.blob())
            self.no_markup(h)

    def test_upi_qr_offers_to_show_it_and_cancel_emits(self):
        h = self.card("waiting_user_upi", upi_view="qr", message="Scan the QR code in the browser with your UPI app and approve the payment.")
        self.assertIn("Show the QR", h.blob())
        h.click("showBrowser")
        h.click("cancel")
        self.assertEqual(h.emitted(), [["action", "show_browser"], ["action", "cancel"]])
        h.shot("handoff_upi_qr")

    def test_cvv_state_has_a_secure_field_that_feeds_the_sink_only(self):
        h = self.card("waiting_user_cvv", message="Type your card CVV below.")
        q.spin(100)
        self.assertEqual(h.text_of("title"), "Type your CVV")
        self.assertEqual(h.count("secureField"), 1)
        self.assertEqual(h.prop_of("secureField", "echoMode"), 2)       # TextInput.Password
        h.focus("secureField")
        h.type("7a3x7")                                                 # letters are rejected
        self.assertEqual(h.prop_of("secureField", "text"), "737")
        self.assertEqual(h.prop_of("secureField", "displayText"), "•••")
        h.type("99")                                                    # max 4 digits
        self.assertEqual(h.prop_of("secureField", "text"), "7379")
        from PySide6.QtCore import Qt
        h.key(Qt.Key_Return)
        self.assertEqual(h.calls(), [["cvv", "t1", 4]])
        self.assertEqual(h.root.property("lastText"), "7379")
        self.assertEqual(h.prop_of("secureField", "text"), "")           # emptied at once
        self.assertEqual(h.emitted()[-1], ["action", "cvv_done"])
        self.assertNotIn("7379", repr(h.emitted()) + h.blob())

    def test_rejected_cvv_is_cleared_and_not_reported_done(self):
        h = self.open("shop_handoff_card.qml", {"model": fx.handoff("waiting_user_cvv")}, accept=False)
        q.spin(100)
        h.focus("secureField")
        h.type("123")
        from PySide6.QtCore import Qt
        h.key(Qt.Key_Return)
        self.assertEqual(h.prop_of("secureField", "text"), "")
        self.assertEqual([e for e in h.emitted() if e[1:] == ["cvv_done"]], [])
        self.assertIn("Not accepted", h.blob())

    def test_cvv_field_exists_only_in_the_cvv_state(self):
        for st in ("waiting_user_otp", "waiting_user_upi", "waiting_user_3ds", "confirming_result", "done"):
            h = self.card(st)
            q.spin(50)
            self.assertEqual(h.count("secureField"), 0, st)

    def test_cvv_field_comes_and_goes_with_the_state(self):
        h = self.card("waiting_user_otp")
        self.assertEqual(h.count("secureField"), 0)
        h.card.setProperty("model", fx.handoff("waiting_user_cvv"))
        q.spin(100)
        self.assertEqual(h.count("secureField"), 1)
        h.card.setProperty("model", fx.handoff("waiting_user_otp"))
        q.spin(100)
        self.assertEqual(h.count("secureField"), 0)
        h.card.setProperty("model", fx.handoff("waiting_user_cvv"))
        q.spin(100)
        self.assertEqual(h.count("secureField"), 1)

    def test_placed_shows_order_id_eta_and_total(self):
        h = self.card("done", message="Order placed.", cancellable=False, order_id="ORD-88231", eta="10 minutes", total=187.5)
        self.assertEqual(h.text_of("title"), "Order placed")
        self.assertEqual(h.text_of("orderId"), "Order  ORD-88231")
        self.assertEqual(h.text_of("etaText"), "Arrives  10 minutes")
        self.assertEqual(h.text_of("totalText"), "Paid  ₹187.50")
        self.assertEqual(h.count("cancel"), 0)
        self.assertEqual(h.count("dismiss"), 1)
        h.click("dismiss")
        self.assertEqual(h.emitted(), [["action", "dismiss"]])
        h.shot("handoff_placed")

    def test_failed_unconfirmed_and_cancelled_never_claim_success(self):
        h = self.card("done", message="The payment did not go through.", cancellable=False)
        self.assertEqual(h.text_of("title"), "Payment did not complete")
        self.assertEqual(h.count("orderId"), 0)
        self.assertNotIn("Order placed", h.blob())
        h = self.card("done", message="I stopped on Blinkit: the product moved. Nothing was bought.", title="Order stopped", cancellable=False)
        self.assertEqual(h.text_of("title"), "Order stopped")         # before any payment: never "Payment did not complete"
        self.assertNotIn("driver:", h.blob())
        h = self.card("unconfirmed", message="Could not confirm the order.", cancellable=False)
        self.assertEqual(h.text_of("title"), "Not sure it went through")
        h = self.card("cancelled", message="Stopped. Nimbus did not press anything.", cancellable=False)
        self.assertEqual(h.text_of("title"), "Stopped")
        self.assertEqual(h.count("dismiss"), 1)

    def test_hostile_order_id_is_plain_text(self):
        h = self.card("done", cancellable=False, order_id="<b>ORD</b>1234")
        self.assertIn("<b>ORD</b>1234", h.blob())
        self.no_markup(h)

    def test_idle_is_hidden(self):
        h = self.card("idle")
        self.assertFalse(h.card.property("visible"))


class ApprovalCard(Base):
    def card(self, d, **extra):
        return self.open("wallet_approval_card.qml", {"armDelayMs": FAST, **extra, "model": d})

    def test_names_the_item_the_site_and_what_it_will_do(self):
        h = self.card(fx.approval(1))
        t = h.blob()
        self.assertIn("Let Nimbus use this?", t)
        self.assertIn("Blinkit: n•••@example.com", t)
        self.assertIn("login:blinkit", t)
        self.assertIn("fill username and password on blinkit.com", t)
        self.assertIn("Nimbus never sees these values", t)
        self.assertEqual(h.count("deny"), 1)
        self.assertEqual(h.count("allowOnce"), 1)
        self.assertEqual(h.count("allowTask"), 1)
        self.no_markup(h)
        h.shot("approval")

    def test_two_items_are_both_named(self):
        h = self.card(fx.approval(2))
        self.assertIn("Let Nimbus use these 2 items?", h.blob())
        self.assertIn("addr:home", h.blob())

    def test_allow_waits_for_the_arming_delay_but_deny_never_does(self):
        h = self.open("wallet_approval_card.qml", {"model": fx.approval(1)})       # default 700 ms
        self.assertFalse(h.enabled("allowOnce"))
        self.assertFalse(h.enabled("allowTask"))
        self.assertTrue(h.enabled("deny"))
        self.assertEqual(h.click("allowTask"), "disabled")
        q.spin(800)
        self.assertTrue(h.enabled("allowTask"))
        h.click("allowTask")
        self.assertEqual(h.emitted(), [["decided", "allow_task"]])

    def test_allow_once_and_deny_emit(self):
        h = self.card(fx.approval(1))
        q.spin(50)
        h.click("allowOnce")
        self.assertEqual(h.emitted(), [["decided", "allow_once"]])
        h2 = self.card(fx.approval(1))
        h2.click("deny")
        self.assertEqual(h2.emitted(), [["decided", "deny"]])

    def test_enter_does_not_approve_but_escape_denies(self):
        from PySide6.QtCore import Qt
        h = self.card(fx.approval(1))
        q.spin(50)
        h.card.forceActiveFocus()
        h.key(Qt.Key_Return)
        h.key(Qt.Key_Enter)
        h.key(Qt.Key_Space)
        self.assertEqual(h.emitted(), [])
        h.key(Qt.Key_Escape)
        self.assertEqual(h.emitted(), [["decided", "deny"]])

    def test_no_answer_means_deny_never_allow(self):
        d = fx.approval(1)
        d["expires_in_s"] = 1
        h = self.card(d)
        self.assertIn("Auto-deny in", h.blob())
        q.spin(1400)
        self.assertEqual(h.emitted(), [["decided", "deny"]])

    def test_hidden_without_items(self):
        h = self.card({"task": "t", "items": []})
        self.assertFalse(h.card.property("visible"))


class NoSecretPlumbing(unittest.TestCase):
    """Static checks on the shell sources: the secure fields never touch the clipboard, logs or the daemon client."""
    FILES = ("wallet_secure_input.qml", "shop_handoff_card.qml", "wallet_setup.qml", "wallet_items.qml", "wallet_panel.qml",
             "shop_confirm_card.qml", "shop_warning_card.qml", "wallet_approval_card.qml", "wallet_settings.qml", "wallet_audit.qml")

    def src(self, f):
        return open(os.path.join(q.SHELL, f), encoding="utf-8").read()

    def test_no_clipboard_logging_or_daemon_client_in_any_wallet_or_shop_file(self):
        for f in self.FILES:
            s = self.src(f)
            code = re.sub(r"//[^\n]*", "", s)
            for bad in ("Clipboard", "clipboard", "console.", "toClient(", "ui.send(", "client.write", "print(", "Qt.openUrlExternally", "XMLHttpRequest", "WebSocket"):
                self.assertNotIn(bad, code, f"{f} uses {bad}")

    def test_secure_input_swallows_paste_and_copy_and_uses_dots(self):
        s = self.src("wallet_secure_input.qml")
        for need in ("StandardKey.Paste", "StandardKey.Copy", "StandardKey.Cut", "Qt.MiddleButton", "TextInput.Password",
                     "ImhSensitiveData", "ImhNoPredictiveText", "field.clear()"):
            self.assertIn(need, s)

    def test_no_text_in_any_file_uses_rich_text(self):
        for f in self.FILES:
            s = self.src(f)
            self.assertNotIn("Text.RichText", s)
            self.assertNotIn("Text.StyledText", s)
            self.assertNotIn("Text.AutoText", s)


if __name__ == "__main__":
    unittest.main()
