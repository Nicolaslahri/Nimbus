import unittest

import helpers
from helpers import button, choice, field, graph, text
from checkout.classify import (ADDRESS_JOIN_ORDER, FALLBACK_THRESHOLD, address_fill_order, classify_graph, classify_node,
                               compatible, identifier_kind, parse_autocomplete, semantic_policy, SECRET_SEMANTICS)
from checkout.types import Node


def sem(n):
    return classify_node(n)


def by_nid(g):
    return {c.node.nid: c for c in classify_graph(g)}


class AutocompleteTest(unittest.TestCase):
    def test_sections_and_hints(self):
        i = parse_autocomplete(("shipping", "address-line1"))
        self.assertEqual((i.field, i.section, i.semantic, i.valid), ("address-line1", "shipping", "addr.line1", True))
        i = parse_autocomplete(("section-blue", "billing", "work", "tel"))
        self.assertEqual((i.field, i.section, i.named_section), ("tel", "billing", "section-blue"))

    def test_webauthn(self):
        i = parse_autocomplete(("username", "webauthn"))
        self.assertTrue(i.webauthn)
        self.assertEqual(i.semantic, "auth.username")
        self.assertEqual(parse_autocomplete(("current-password", "webauthn")).semantic, "auth.password")

    def test_off_and_garbage(self):
        self.assertFalse(parse_autocomplete(("off",)).valid)
        self.assertFalse(parse_autocomplete(("nope",)).valid)
        self.assertIsNone(parse_autocomplete(("zzz-unknown",)).semantic)

    def test_email_username_pair_prefers_email(self):
        self.assertEqual(parse_autocomplete(("email", "username")).semantic, "contact.email")


class SingleNodeTest(unittest.TestCase):
    def test_password_type_is_secret_even_with_junk_label(self):
        s = sem(field("a", input_type="password", label="Zzz qqq"))
        self.assertEqual((s.name, s.sensitivity), ("auth.password", "secret"))

    def test_masked_cvv_is_cvv_not_password(self):
        s = sem(field("a", input_type="password", label="CVV", maxlength=4))
        self.assertEqual((s.name, s.sensitivity, s.fill), ("pay.card.cvv", "secret", "user"))

    def test_new_password(self):
        s = sem(field("a", input_type="password", label="Confirm password", autocomplete=("new-password",)))
        self.assertEqual((s.name, s.fill), ("auth.password_new", "user"))

    def test_autocomplete_wins_with_opaque_label(self):
        s = sem(field("a", autocomplete=("shipping", "postal-code"), label="Zxy"))
        self.assertEqual(s.name, "addr.pincode")

    def test_cc_fields_by_autocomplete(self):
        names = {t: sem(field("a", autocomplete=(t,))).name for t in
                 ("cc-number", "cc-exp", "cc-exp-month", "cc-exp-year", "cc-csc", "cc-name")}
        self.assertEqual(names, {"cc-number": "pay.card.number", "cc-exp": "pay.card.expiry",
                                 "cc-exp-month": "pay.card.expiry_month", "cc-exp-year": "pay.card.expiry_year",
                                 "cc-csc": "pay.card.cvv", "cc-name": "pay.card.name"})

    def test_name_suffix_tokens(self):
        self.assertEqual(sem(field("a", name="ctl00$txtPinCode")).name, "addr.pincode")
        self.assertEqual(sem(field("a", name="billing_address[postalCode]")).name, "addr.pincode")
        self.assertEqual(sem(field("a", attrs=(("formcontrolname", "mobileNumber"),))).name, "contact.phone")
        self.assertEqual(sem(field("a", attrs=(("data_field", "cardNumber"),))).name, "pay.card.number")

    def test_placeholder_shapes(self):
        self.assertEqual(sem(field("a", placeholder="MM / YY")).name, "pay.card.expiry")
        self.assertEqual(sem(field("a", placeholder="1234 5678 9012 3456")).name, "pay.card.number")
        self.assertEqual(sem(field("a", placeholder="name@okaxis")).name, "pay.upi.vpa")
        self.assertEqual(sem(field("a", placeholder="you@example.com")).name, "contact.email")
        self.assertEqual(sem(field("a", placeholder="+91 98765 43210")).name, "contact.phone")

    def test_type_inputmode_pattern_maxlength(self):
        self.assertEqual(sem(field("a", input_type="tel", maxlength=10)).name, "contact.phone")
        self.assertEqual(sem(field("a", input_type="email")).name, "contact.email")
        self.assertEqual(sem(field("a", input_type="search")).name, "search.query")
        s = sem(field("a", pattern="[1-9][0-9]{5}", inputmode="numeric", maxlength=6))
        self.assertEqual(s.name, "addr.pincode")
        self.assertLess(s.confidence, FALLBACK_THRESHOLD)  # shape alone is weak: fallback candidate

    def test_label_aria_nearby(self):
        self.assertEqual(sem(field("a", aria="Flat, House no., Building")).name, "addr.flat")
        self.assertEqual(sem(field("a", label="", nearby="Delivery pincode")).name in ("addr.pincode",), True)

    def test_bilingual_labels(self):
        self.assertEqual(sem(field("a", label="पिन कोड")).name, "addr.pincode")
        self.assertEqual(sem(field("a", label="शहर")).name, "addr.city")
        self.assertEqual(sem(field("a", label="राज्य")).name, "addr.state")
        self.assertEqual(sem(field("a", label="कार्ड नंबर")).name, "pay.card.number")
        self.assertEqual(sem(field("a", label="Apna naam")).name, "contact.name")
        self.assertEqual(sem(field("a", label="Mobile nambar")).name, "contact.phone")
        self.assertEqual(sem(field("a", label="यूपीआई आईडी")).name, "pay.upi.vpa")

    def test_options_signals(self):
        states = ("Select", "Delhi", "Karnataka", "Maharashtra", "Tamil Nadu", "Kerala")
        self.assertEqual(sem(field("a", tag="select", input_type="select", options=states)).name, "addr.state")
        months = tuple(f"{i:02d}" for i in range(1, 13))
        self.assertEqual(sem(field("a", tag="select", options=months, nearby="Card expiry")).name, "pay.card.expiry_month")
        years = tuple(str(y) for y in range(2026, 2040))
        self.assertEqual(sem(field("a", tag="select", options=years, name="exp_year")).name, "pay.card.expiry_year")

    def test_cross_check_disagreement_lowers_confidence(self):
        agree = sem(field("a", autocomplete=("email",), label="Email address"))
        clash = sem(field("a", autocomplete=("email",), label="Mobile number"))
        self.assertGreater(agree.confidence, clash.confidence)
        self.assertTrue(any(e.startswith("disagree") for e in clash.evidence))
        self.assertEqual(clash.name, "contact.email")  # autocomplete outranks label

    def test_unknown_for_no_signal(self):
        s = sem(field("a", name="xq1", ident="f17"))
        self.assertEqual((s.name, s.confidence), ("unknown", 0.0))
        self.assertEqual(s.fill, "skip")

    def test_checkbox_consent(self):
        self.assertEqual(sem(field("a", input_type="checkbox", label="I agree to the Terms and Conditions")).name, "consent.terms")
        s = sem(field("a", input_type="checkbox", label="Send me offers and updates on WhatsApp"))
        self.assertEqual((s.name, s.fill), ("consent.marketing", "skip"))
        self.assertEqual(sem(field("a", input_type="checkbox", label="Securely save this card")).name, "consent.save_card")
        self.assertEqual(sem(field("a", input_type="checkbox", label="Create an account?")).name, "consent.create_account")

    def test_file_and_captcha(self):
        self.assertEqual(sem(field("a", input_type="file", label="Upload prescription")).name, "file.prescription")
        c = sem(Node(nid="c", kind="captcha"))
        self.assertEqual((c.name, c.fill, c.sensitivity), ("captcha", "user", "secret"))

    def test_hidden_readonly_disabled_never_filled(self):
        for kw in ({"visible": False}, {"readonly": True}, {"disabled": True}):
            s = sem(field("a", label="Email", **kw))
            self.assertEqual(s.name, "contact.email")
            self.assertEqual(s.fill, "skip", kw)


class PolicyTest(unittest.TestCase):
    def test_secret_semantics_never_none(self):
        for name in SECRET_SEMANTICS:
            self.assertEqual(semantic_policy(name)[0], "secret", name)
        for name in ("auth.password", "auth.otp", "pay.card.number", "pay.card.cvv", "pay.card.expiry"):
            self.assertEqual(semantic_policy(name)[0], "secret")

    def test_fill_policies(self):
        self.assertEqual(semantic_policy("pay.card.cvv")[1], "user")
        self.assertEqual(semantic_policy("auth.otp")[1], "user")
        self.assertEqual(semantic_policy("pay.card.number")[1], "wallet")
        self.assertEqual(semantic_policy("consent.marketing")[1], "skip")
        self.assertEqual(semantic_policy("promo.code")[1], "skip")
        self.assertEqual(semantic_policy("search.query")[1], "intent")
        self.assertEqual(semantic_policy("pay.method")[1], "choice")

    def test_compatible_families(self):
        self.assertTrue(compatible("contact.phone", "auth.identifier"))
        self.assertTrue(compatible("addr.flat", "addr.line1"))
        self.assertFalse(compatible("addr.city", "addr.state"))


class GraphTest(unittest.TestCase):
    def test_otp_boxes_group(self):
        boxes = [field(f"o{i}", maxlength=1, input_type="tel") for i in range(6)]
        res = classify_graph(graph(text("t", "Enter the OTP sent to your mobile"), *boxes))
        leads = [c for c in res if c.node.nid.startswith("o") and c.group_lead]
        self.assertEqual(len(leads), 1)
        self.assertTrue(all(c.semantic.name == "auth.otp" and c.semantic.fill == "user" for c in res if c.node.nid.startswith("o")))
        self.assertEqual(len(leads[0].group_nids), 6)

    def test_otp_boxes_sequential_ids(self):
        boxes = [field(f"o{i}", ident=f"PHONE_SMS_OTP-{i}") for i in range(4)]
        res = classify_graph(graph(*boxes))
        self.assertTrue(all(c.semantic.name == "auth.otp" for c in res))

    def test_two_maxlength1_fields_are_not_otp(self):
        res = classify_graph(graph(field("a", maxlength=1, label="Initial"), field("b", maxlength=1, label="Initial")))
        self.assertTrue(all(c.semantic.name != "auth.otp" for c in res))

    def test_split_card_number(self):
        res = classify_graph(graph(*[field(f"c{i}", maxlength=4, input_type="tel") for i in range(4)],
                                   field("e", autocomplete=("cc-exp",)), field("v", autocomplete=("cc-csc",))))
        self.assertEqual([c.semantic.name for c in res][:4], ["pay.card.number"] * 4)
        self.assertEqual(sum(1 for c in res if c.group_lead and c.semantic.name == "pay.card.number"), 1)

    def test_split_expiry_month_year(self):
        res = by_nid(graph(field("n", autocomplete=("cc-number",)),
                           field("m", placeholder="MM", maxlength=2), field("y", placeholder="YY", maxlength=2),
                           field("v", label="CVV", input_type="password", maxlength=3)))
        self.assertEqual(res["m"].semantic.name, "pay.card.expiry_month")
        self.assertEqual(res["y"].semantic.name, "pay.card.expiry_year")

    def test_choice_group_payment_methods(self):
        g = graph(*[choice(f"p{i}", t, name="pm") for i, t in enumerate(("UPI", "Credit / Debit card", "Net banking", "Cash on delivery"))])
        res = classify_graph(g)
        self.assertTrue(all(c.semantic.name == "pay.method" and c.semantic.fill == "choice" for c in res))
        self.assertEqual(len({c.group_id for c in res}), 1)

    def test_choice_chips_with_aria_pressed(self):
        chips = [Node(nid=f"c{i}", kind="choice", role="button", tag="button", label=t, text=t, nearby="Save as",
                      attrs=(("aria_pressed", "true" if i == 0 else "false"),)) for i, t in enumerate(("Home", "Work", "Other"))]
        res = classify_graph(graph(*chips, groups=()))
        self.assertTrue(all(c.semantic.name == "addr.label" for c in res))

    def test_button_run_of_tiles_becomes_choice(self):
        g = graph(*[button(f"b{i}", t) for i, t in enumerate(("UPI", "Cards", "Net banking", "Wallets"))])
        res = classify_graph(g)
        self.assertTrue(all(c.semantic.name == "pay.method" and c.semantic.fill == "choice" for c in res))

    def test_two_action_buttons_are_not_a_choice(self):
        res = classify_graph(graph(button("a", "Continue"), button("b", "Back")))
        self.assertEqual(res, ())

    def test_login_context_makes_identifier(self):
        g = graph(text("t", "Sign in"), field("a", input_type="email", label="Email"), button("b", "Continue"),
                  url_path="/signin")
        c = by_nid(g)["a"]
        self.assertEqual(c.semantic.name, "auth.identifier")
        self.assertEqual(identifier_kind(c), "email")

    def test_checkout_email_stays_contact(self):
        g = graph(field("a", input_type="email", label="Email"), field("b", label="Pincode"), field("c", label="City"),
                  field("d", label="Address line 1"))
        self.assertEqual(by_nid(g)["a"].semantic.name, "contact.email")

    def test_identifier_one_field_phone_or_email(self):
        g = graph(text("t", "Login"), field("a", label="Email or mobile number"))
        c = by_nid(g)["a"]
        self.assertEqual((c.semantic.name, identifier_kind(c)), ("auth.identifier", "any"))

    def test_hidden_password_does_not_make_login_context(self):
        g = graph(field("p", input_type="password", visible=False, label="Password"),
                  field("a", label="Mobile number"), field("b", label="Pincode"), field("c", label="Flat no"))
        self.assertEqual(by_nid(g)["a"].semantic.name, "contact.phone")

    def test_bare_name_in_address_form_is_contact_name(self):
        g = graph(field("n", label="Name"), field("p", label="Pincode"), field("a", label="Flat / house no"), field("c", label="City"))
        s = by_nid(g)["n"].semantic
        self.assertEqual(s.name, "contact.name")
        self.assertGreaterEqual(s.confidence, FALLBACK_THRESHOLD)

    def test_bare_name_after_card_fields_is_card_name(self):
        g = graph(field("n1", autocomplete=("cc-number",)), field("n2", autocomplete=("cc-exp",)),
                  field("n3", autocomplete=("cc-csc",), input_type="password"), field("n4", label="Name"))
        self.assertEqual(by_nid(g)["n4"].semantic.name, "pay.card.name")

    def test_passenger_context(self):
        g = graph(text("t", "Passenger details"), field("a", label="Name"), field("b", label="Age"),
                  choice("g1", "Male", name="gender"), choice("g2", "Female", name="gender"))
        r = by_nid(g)
        self.assertEqual(r["a"].semantic.name, "pax.name")
        self.assertEqual(r["b"].semantic.name, "pax.age")

    def test_bill_page_phone_is_consumer_number(self):
        g = graph(text("t", "Mobile recharge"), field("a", input_type="tel", label="Mobile number"))
        self.assertEqual(by_nid(g)["a"].semantic.name, "bill.consumer_no")

    def test_split_address_join_order(self):
        g = graph(field("l2", label="Area / locality"), field("l1", label="Street address"), field("fl", label="Flat / house no"),
                  field("so", label="Society name"), field("lm", label="Landmark"), field("to", label="Tower"))
        order = [c.node.nid for c in address_fill_order(classify_graph(g))]
        self.assertEqual(order, ["fl", "so", "to", "l1", "l2", "lm"])
        self.assertEqual(ADDRESS_JOIN_ORDER[0], "addr.flat")

    def test_adapter_hints_cannot_weaken_secrets(self):
        g = graph(field("p", input_type="password", label="Password"), field("a", label="Zzz"))
        res = {c.node.nid: c for c in classify_graph(g, hints={"p": "promo.code", "a": "addr.city"})}
        self.assertEqual(res["p"].semantic.name, "auth.password")
        self.assertEqual(res["a"].semantic.name, "addr.city")
        self.assertEqual(res["a"].source, "hint")

    def test_needs_fallback_flags(self):
        res = by_nid(graph(field("a", name="xq1"), field("b", label="Email")))
        self.assertTrue(res["a"].needs_fallback)
        self.assertFalse(res["b"].needs_fallback)

    def test_no_values_anywhere(self):
        res = classify_graph(graph(field("a", label="Password", input_type="password", has_value=True, value_len=9)))
        blob = repr(res)
        self.assertNotIn("hunter2", blob)


if __name__ == "__main__":
    unittest.main()
