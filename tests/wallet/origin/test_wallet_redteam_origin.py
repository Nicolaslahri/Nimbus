# SPDX-License-Identifier: MIT
"""Red-team B: look-alike and tricky origins must never match a bound shop. Values are made up."""
import os
import sys
import unittest
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from wallet.origin import origin_matches  # noqa: E402

BOUND = NS(origins=["https://blinkit.com"], payment_iframe_origins=[])
REFUSED = ["https://www.blinkit.com", "https://blinkit.com:8443", "https://blink1t.com", "https://blinkit.co", "http://blinkit.com",
           "https://blinkit.com.evil.test", "https://rn.blinkit.com.evil.com", "https://evil-blinkit.com", "https://blinkit-com.evil.com",
           "https://evil.com#@blinkit.com", "https://blinkit.com\\@evil.com", "https://blinkit.com@evil.com", "https://blinkit.com.",
           "https://bіinkit.com", "https://xn--blinkt-ysa.com", "https://blinkit.com​.evil.com", "https://blinkit.com。evil.com",
           "https://blinkit%2ecom", "https://127.0.0.1", "https://[::1]", "null", "", None, "blob:https://blinkit.com/x", "javascript:alert(1)"]


class LookAlikes(unittest.TestCase):
    def test_every_trick_is_refused(self):
        for o in REFUSED:
            v = origin_matches(o, BOUND)
            self.assertFalse(v.ok, o)

    def test_the_real_origin_matches_in_any_case(self):
        self.assertTrue(origin_matches("https://blinkit.com", BOUND).ok)
        self.assertTrue(origin_matches("https://BLINKIT.com", BOUND).ok)

    def test_an_empty_or_missing_binding_matches_nothing(self):
        for b in (None, NS(origins=[], payment_iframe_origins=[]), NS()):
            self.assertFalse(origin_matches("https://blinkit.com", b).ok)


if __name__ == "__main__":
    unittest.main()
