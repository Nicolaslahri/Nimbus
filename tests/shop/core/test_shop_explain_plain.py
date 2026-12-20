import re
import unittest

from shop import explain
from shop.cart import FindingKind


class PlainReasons(unittest.TestCase):
    def test_no_reason_code_reaches_the_user(self):
        codes = [k.value for k in FindingKind] + list(explain._WHAT) + ["driver:product_moved", "no_pay_token", "weird_new_code", "x:3"]
        for c in codes:
            what, todo = explain.plain_reason(c)
            for t in (what, todo):
                self.assertFalse(re.search(r"[a-z]+_[a-z_]+|driver:", t), (c, t))

    def test_every_finding_kind_has_its_own_sentence(self):
        for k in FindingKind:
            self.assertNotIn("safety rule", explain.plain_reason(k.value)[0], k.value)


if __name__ == "__main__":
    unittest.main()
