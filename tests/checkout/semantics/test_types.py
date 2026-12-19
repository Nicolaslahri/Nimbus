import unittest

import helpers  # noqa: F401
from checkout import types as T


class TypesTest(unittest.TestCase):
    def test_exact_shared_names_exist(self):
        for name in ("Node", "FormGraph", "Semantic", "Classified", "PageKind", "Control", "OrderIntent",
                     "CartSnapshot", "CartFinding", "HandoffKind", "Action", "PageDriver", "WalletBridge",
                     "ModelFallback", "Clock", "MetricsSink"):
            self.assertTrue(hasattr(T, name), name)

    def test_node_field_names_match_design(self):
        want = ("nid kind frame_path role tag input_type autocomplete name ident label placeholder aria title nearby "
                "pattern maxlength inputmode readonly disabled visible in_shadow frame_origin options checked "
                "selected rect has_value value_len lang text").split()
        have = set(T.Node.__dataclass_fields__)
        self.assertFalse(set(want) - have)

    def test_graph_and_semantic_field_names(self):
        self.assertFalse(set("url_origin url_path title lang nodes frames groups captured_at source".split())
                         - set(T.FormGraph.__dataclass_fields__))
        self.assertEqual(tuple(T.Semantic.__dataclass_fields__)[:5], ("name", "confidence", "evidence", "sensitivity", "fill"))
        self.assertEqual(tuple(T.Control.__dataclass_fields__)[:5], ("nid", "kind", "avoid_kind", "label", "confidence"))
        self.assertEqual(tuple(T.Action.__dataclass_fields__)[:5], ("op", "nid", "role", "handle", "text"))

    def test_pagekind_and_handoff_enums(self):
        names = {k.name for k in T.PageKind}
        for n in ("location_gate login_identifier login_password login_otp login_chooser search product variant cart address "
                  "slot shipping review payment_method payment_card payment_upi payment_redirect result subscription_plan "
                  "ticket_select bill_fetch unknown handoff_3ds handoff_upi handoff_passkey").split():
            self.assertIn(n, names)
        for n in ("OTP PASSKEY SOCIAL_LOGIN MAGIC_LINK CAPTCHA UPI_APPROVAL UPI_QR THREEDS_OTP THREEDS_APP CVV FILE_UPLOAD "
                  "GEOLOCATION AGE_GATE NETBANKING BANK_PAGE TERMS").split():
            self.assertIn(n, T.HandoffKind.__members__)

    def test_frozen_and_hashable(self):
        n = T.Node(nid="a")
        with self.assertRaises(Exception):
            n.nid = "b"  # type: ignore[misc]
        self.assertEqual(hash(n), hash(T.Node(nid="a")))
        g = T.FormGraph(nodes=(n,))
        self.assertIsNotNone(g.node("a"))

    def test_node_has_no_value_slot(self):
        self.assertNotIn("value", T.Node.__dataclass_fields__)
        d = T.Node.from_dict({"id": "x", "type": "tel", "maxLength": 10, "autocomplete": "shipping tel", "aria-label": "Phone",
                              "formControlName": "mobile"})
        self.assertEqual((d.ident, d.input_type, d.maxlength, d.aria, d.autocomplete), ("x", "tel", 10, "Phone", ("shipping", "tel")))
        self.assertEqual(d.attr("formcontrolname"), "mobile")

    def test_graph_from_dict(self):
        g = T.FormGraph.from_dict({"urlOrigin": "https://a.in", "urlPath": "/c", "nodes": [{"nid": "1", "kind": "field"}],
                                   "groups": [{"gid": "g", "kind": "otp", "nids": ["1"]}]})
        self.assertEqual((g.url_origin, len(g.nodes), g.groups[0].kind), ("https://a.in", 1, "otp"))

    def test_protocols_are_runtime_checkable(self):
        class D:
            def observe(self): ...
            def perform(self, a): ...
            def settle(self): ...
        self.assertIsInstance(D(), T.PageDriver)


if __name__ == "__main__":
    unittest.main()
