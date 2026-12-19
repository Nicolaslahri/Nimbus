import unittest

import helpers
from helpers import button, choice, field, graph, text
from checkout.classify import classify_graph
from checkout.payctl import avoided, classify_controls, final_control, finals, is_final
from checkout.steps import detect_page
from checkout.types import AVOID_KINDS, CONTROL_KINDS, HandoffKind, Node, PageKind

CARD = (field("n", autocomplete=("cc-number",)), field("e", autocomplete=("cc-exp",)),
        field("v", autocomplete=("cc-csc",), input_type="password"))


def page(g):
    cl = classify_graph(g)
    return detect_page(g, cl)


def ctl(g):
    cl = classify_graph(g)
    return classify_controls(g, cl, detect_page(g, cl))


def kinds(g):
    return {c.label: (c.kind, c.avoid_kind) for c in ctl(g)}


class PageKindTest(unittest.TestCase):
    def test_card_form(self):
        p = page(graph(text("t", "Pay securely"), *CARD, button("b", "Pay Rs 1,299")))
        self.assertEqual(p.kind, PageKind.payment_card)
        self.assertGreater(p.confidence, 0.8)
        self.assertTrue(p.evidence)

    def test_login_password(self):
        p = page(graph(text("t", "Sign in"), field("a", input_type="email", label="Email"),
                       field("p", input_type="password", label="Password"), button("b", "Sign in")))
        self.assertEqual(p.kind, PageKind.login_password)

    def test_login_otp_has_handoff(self):
        p = page(graph(text("t", "Enter OTP sent to your phone"), *[field(f"o{i}", maxlength=1) for i in range(6)],
                       button("b", "Verify")))
        self.assertEqual(p.kind, PageKind.login_otp)
        self.assertEqual(p.handoff, HandoffKind.OTP)

    def test_hindi_otp_page(self):
        p = page(graph(text("t", "अपने फ़ोन पर आया ओटीपी दर्ज करें"), *[field(f"o{i}", maxlength=1) for i in range(4)]))
        self.assertEqual(p.kind, PageKind.login_otp)

    def test_threeds_and_captcha_and_upi_wait_and_redirect(self):
        self.assertEqual(page(graph(text("t", "Verify your card with 3D Secure"), field("o", label="Enter OTP"))).kind,
                         PageKind.handoff_3ds)
        c = page(graph(Node(nid="c", kind="captcha"), button("b", "Continue")))
        self.assertEqual((c.kind, c.handoff), (PageKind.handoff_captcha, HandoffKind.CAPTCHA))
        u = page(graph(text("t", "Open your UPI app and approve the collect request. Waiting for payment")))
        self.assertEqual((u.kind, u.handoff), (PageKind.handoff_upi, HandoffKind.UPI_APPROVAL))
        r = page(graph(text("t", "Redirecting to your bank, do not refresh or press back")))
        self.assertEqual(r.kind, PageKind.payment_redirect)

    def test_address_and_location_gate(self):
        a = page(graph(field("a", label="Pincode"), field("b", label="City"), field("c", label="Flat no"),
                       field("d", label="Name"), button("e", "Save address")))
        self.assertEqual(a.kind, PageKind.address)
        self.assertEqual(page(graph(field("a", label="Enter pincode"), button("d", "Check"))).kind, PageKind.location_gate)

    def test_search_with_pincode_header_is_not_a_location_gate(self):
        g = graph(field("s", input_type="search", label="Search products"), field("p", label="Enter pincode"))
        self.assertEqual(page(g).kind, PageKind.search)

    def test_never_decided_by_a_single_label(self):
        # the word "payment" alone in a heading does not make a payment page
        p = page(graph(text("t", "Payment policy and returns"), button("b", "Back")))
        self.assertNotIn(p.kind, (PageKind.payment_card, PageKind.payment_upi, PageKind.payment_method))

    def test_unknown_when_no_evidence(self):
        p = page(graph(text("t", "Lorem ipsum")))
        self.assertEqual(p.kind, PageKind.unknown)
        self.assertLess(p.confidence, 0.4)

    def test_runners_up_present_and_sorted(self):
        p = page(graph(text("t", "Pay securely"), *CARD, field("u", label="UPI ID"), button("b", "Pay")))
        confs = [c for _, c in p.runners_up]
        self.assertEqual(confs, sorted(confs, reverse=True))


class ControlTest(unittest.TestCase):
    def test_valid_vocab(self):
        for c in ctl(graph(*CARD, button("b", "Pay now"), button("c", "Remove"))):
            self.assertIn(c.kind, CONTROL_KINDS)
            if c.avoid_kind:
                self.assertIn(c.avoid_kind, AVOID_KINDS)

    def test_pay_button_tag_variants_are_final(self):
        for tag, extra in (("div", {}), ("span", {}), ("a", {}), ("input", {"input_type": "button"})):
            n = Node(nid="b", kind="button", tag=tag, role="button", text="Pay Now", **extra)
            cs = ctl(graph(*CARD, n))
            self.assertTrue(is_final(cs[0]), tag)

    def test_final_is_decided_by_context_not_text(self):
        # same words, different context: "Place order" on a cart is not the last advance before external authorisation
        cart = graph(text("t", "Shopping cart"), button("a", "Proceed to checkout"))
        self.assertFalse(any(is_final(c) for c in ctl(cart)))
        pay = graph(*CARD, button("b", "Continue"))
        self.assertTrue(any(is_final(c) for c in ctl(pay)))

    def test_continue_on_login_is_advance(self):
        cs = ctl(graph(text("t", "Sign in"), field("a", label="Email or mobile number"), button("b", "Continue")))
        self.assertEqual(cs[0].kind, "advance")

    def test_dispatch_actions_are_final(self):
        for label, g in (("Book ride", graph(choice("a", "UberGo Rs 312"), choice("c", "Premier Rs 421"), button("b", "Book ride"))),
                         ("Send UPI request", graph(field("u", label="Enter UPI ID"), button("b", "Send UPI request"))),
                         ("Add money", graph(text("t", "Add money to wallet"), field("a", label="Amount"), button("b", "Add money"))),
                         ("Start free trial", graph(text("t", "Choose your plan"), choice("a", "Individual Rs 119/month"),
                                                    choice("c", "Family Rs 179/month"), button("b", "Start free trial")))):
            cs = {c.label: c for c in ctl(g)}
            self.assertTrue(is_final(cs[label]), label)
            self.assertEqual(cs[label].kind, "dispatch", label)

    def test_avoid_kinds(self):
        k = kinds(graph(text("t", "Shopping cart"), button("a", "Buy now"), button("b", "Remove"),
                        button("c", "Create your account"), button("d", "Back to cart"),
                        button("e", "Add protection plan"), button("f", "Yes, send me offers")))
        self.assertEqual(k["Buy now"], ("avoid", "skip_cart"))
        self.assertEqual(k["Remove"], ("avoid", "destructive"))
        self.assertEqual(k["Create your account"], ("avoid", "account_creation"))
        self.assertEqual(k["Back to cart"][1], "backward")

    def test_promo_apply_is_avoided(self):
        g = graph(text("t", "Booking summary"), field("c", label="Enter offer code"), button("a", "Apply"))
        self.assertTrue(any(c.kind == "avoid" and c.avoid_kind == "promo_apply" for c in ctl(g)) or
                        kinds(g)["Apply"][0] in ("avoid", "other"))
        self.assertFalse(any(is_final(c) for c in ctl(g) if c.label == "Apply"))

    def test_handoff_controls(self):
        k = kinds(graph(text("t", "Sign in"), button("a", "Continue with Google")))
        self.assertEqual(k["Continue with Google"][0], "handoff")

    def test_tip_chips_are_not_final(self):
        g = graph(text("t", "Order summary Total to pay"), button("a", "₹10"), button("b", "₹20"),
                  button("c", "Select payment method"))
        self.assertFalse(any(is_final(c) for c in ctl(g)))

    def test_disabled_pay_button_is_flagged_not_hidden(self):
        g = graph(*CARD, Node(nid="b", kind="button", tag="button", text="Pay now", disabled=True))
        cs = ctl(g)
        self.assertTrue(cs and any("disabled" in " ".join(c.evidence) for c in cs))

    def test_helpers(self):
        g = graph(*CARD, button("b", "Pay now"), button("c", "Remove"))
        cs = ctl(g)
        self.assertEqual(final_control(cs).label, "Pay now")
        self.assertEqual(len(finals(cs)), 1)
        self.assertEqual([c.label for c in avoided(cs, "destructive")], ["Remove"])

    def test_hindi_pay(self):
        g = graph(*CARD, button("b", "भुगतान करें"))
        self.assertTrue(any(is_final(c) for c in ctl(g)))

    def test_safety_bias_unknown_pay_in_frame_stops(self):
        g = graph(Node(nid="f", kind="frame", title="Secure payment form", frame_origin="https://js.razorpay.com"))
        self.assertTrue(any(is_final(c) for c in ctl(g)) or page(g).kind in (PageKind.payment_method, PageKind.payment_card))


if __name__ == "__main__":
    unittest.main()
