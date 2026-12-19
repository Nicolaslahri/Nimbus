# SPDX-License-Identifier: MIT
"""Golden vectors for wallet/origin.py. The extension's JS twin must pass the same file."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from wallet import origin as O  # noqa: E402
from wallet.backends.base import OriginRefused, check_origin  # noqa: E402
from wallet.models import OriginBinding  # noqa: E402

VEC = json.load(open(os.path.join(os.path.dirname(__file__), "..", "..", "vectors", "origin.json"), encoding="utf-8"))


class Vectors(unittest.TestCase):
    def test_cases(self):
        default = VEC["binding"]
        for c in VEC["cases"]:
            b = c.get("binding", default)
            v = O.origin_matches(c["origin"], OriginBinding(b["origins"], b["payment_iframe_origins"]))
            self.assertEqual((v.ok, v.reason), (c["ok"], c["reason"]), c["name"])
            if not v.ok:
                self.assertIsNone(v.matched, c["name"])

    def test_parse(self):
        for src, want, reason in VEC["parse"]:
            if want is None:
                with self.assertRaises(O.OriginError) as cm:
                    O.parse_origin(src)
                self.assertEqual(cm.exception.reason, reason, src)
            else:
                self.assertEqual(O.parse_origin(src).origin, want, src)

    def test_etld1(self):
        for host, want in VEC["etld1"]:
            self.assertEqual(O.etld1(host), want, host)

    def test_skeleton(self):
        for src, want in VEC["skeleton"]:
            self.assertEqual(O.skeleton(src), O.skeleton(want), src)

    def test_mixed_script(self):
        for label, want in VEC["mixed_script"]:
            self.assertEqual(O.is_mixed_script(label), want, label)

    def test_confusable_table_matches_vector_file(self):
        self.assertEqual(VEC["confusables"], dict(sorted(O.CONFUSABLES.items())))

    def test_every_refusal_has_text(self):
        for c in VEC["cases"]:
            self.assertTrue(O.warning_text(c["reason"]))

    def test_no_case_ok_without_exact_binding_entry(self):
        # the rule is exact match: every ok vector normalises to a listed origin
        b = VEC["binding"]
        listed = {O.parse_origin(o).origin for o in b["origins"] + b["payment_iframe_origins"]}
        for c in VEC["cases"]:
            if c["ok"] and "binding" not in c:
                self.assertIn(O.parse_origin(c["origin"]).origin, listed, c["name"])


class Gate(unittest.TestCase):
    """check_origin in backends/base.py must route through this module."""
    B = OriginBinding(["https://www.blinkit.com"], ["https://checkout.razorpay.com"])

    def test_login_ok(self):
        check_origin("https://www.blinkit.com", "username", self.B)

    def test_lookalike_refused_with_reason(self):
        with self.assertRaises(OriginRefused) as cm:
            check_origin("https://www.blinkit.com.evil.test", "password", self.B)
        self.assertEqual(cm.exception.reason, "embedded_domain")

    def test_payment_iframe_only_for_payment_roles(self):
        check_origin("https://checkout.razorpay.com", "cc-number", self.B)
        for role in ("username", "password", "address-line1"):
            with self.assertRaises(OriginRefused):
                check_origin("https://checkout.razorpay.com", role, self.B)

    def test_module_is_used_not_fallback(self):
        # the fallback would call this "punycode"; the real module says mixed_script
        with self.assertRaises(OriginRefused) as cm:
            check_origin("https://аpple.com", "username", OriginBinding(["https://apple.com"], []))
        self.assertEqual(cm.exception.reason, "mixed_script")


class Misc(unittest.TestCase):
    def test_origin_of_url(self):
        self.assertEqual(O.origin_of_url("https://www.Blinkit.com/a/b?x=1#f"), "https://www.blinkit.com")
        self.assertIsNone(O.origin_of_url("http://www.blinkit.com/"))
        self.assertIsNone(O.origin_of_url("https://u@www.blinkit.com/"))
        self.assertIsNone(O.origin_of_url(None))

    def test_validate_binding_origin(self):
        self.assertTrue(O.validate_binding_origin("https://www.blinkit.com").ok)
        for bad in ("https://co.in", "https://xn--bcher-kva.example", "http://a.com", "https://1.2.3.4"):
            self.assertFalse(O.validate_binding_origin(bad).ok, bad)

    def test_suspicious_flag(self):
        v = O.origin_matches("https://b1inkit.com", OriginBinding(["https://blinkit.com"], []))
        self.assertTrue(v.suspicious)
        v = O.origin_matches("https://cdn.blinkit.com", OriginBinding(["https://blinkit.com"], []))
        self.assertFalse(v.suspicious)

    def test_non_string_inputs_refuse(self):
        for bad in (None, 5, b"https://a.com", ["https://a.com"]):
            self.assertFalse(O.origin_matches(bad, OriginBinding(["https://a.com"], [])).ok)

    def test_psl_loads_without_private_section(self):
        psl = O.load_psl(include_private=False)
        self.assertEqual(O.etld1("x.github.io", psl), "github.io")
        self.assertEqual(O.etld1("x.github.io"), "x.github.io")


if __name__ == "__main__":
    unittest.main()
