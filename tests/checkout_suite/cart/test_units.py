import sys, unittest
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from checkout.units import (  # noqa: E402
    Money, canonical_tokens, convert_money, find_money, find_quantities, name_tokens, normalize_unit, pack_equal,
    parse_money, parse_number, parse_pack, parse_quantity, parse_strengths, quantity_equal, strengths_equal,
    to_ascii_digits,
)


class Numbers(unittest.TestCase):
    def test_grouping(self):
        self.assertEqual(parse_number("1,50,000.50"), D("150000.50"))   # lakh
        self.assertEqual(parse_number("1,234.56"), D("1234.56"))
        self.assertEqual(parse_number("1.234,56"), D("1234.56"))
        self.assertEqual(parse_number("12,5"), D("12.5"))
        self.assertEqual(parse_number("12,34,567"), D("1234567"))
        self.assertIsNone(parse_number("abc"))

    def test_devanagari(self):
        self.assertEqual(to_ascii_digits("₹१,२३४"), "₹1,234")
        self.assertEqual(parse_number("१,५०,०००"), D("150000"))
        self.assertEqual(find_money("कुल ₹१२०")[0], Money(D("120"), "INR"))


class MoneyTests(unittest.TestCase):
    def test_symbols(self):
        cases = {
            "₹1,499.00": ("1499.00", "INR"), "Rs. 68": ("68", "INR"), "Rs68": ("68", "INR"), "INR 225": ("225", "INR"),
            "225 rupees": ("225", "INR"), "रु ५०": ("50", "INR"), "50 रुपये": ("50", "INR"), "$12.99": ("12.99", "USD"),
            "US$5": ("5", "USD"), "€9,99": ("9.99", "EUR"), "£3": ("3", "GBP"), "1.5 lakh rupees": ("150000.0", "INR"),
        }
        for s, (a, c) in cases.items():
            m = find_money(s)
            self.assertTrue(m, s)
            self.assertEqual((m[0].amount, m[0].currency), (D(a), c), s)

    def test_negative_and_multiple(self):
        self.assertEqual(find_money("-₹20")[0].amount, D("-20"))
        self.assertEqual(find_money("(₹20)")[0].amount, D("-20"))
        ms = find_money("₹68 ₹80")
        self.assertEqual([m.amount for m in ms], [D("68"), D("80")])

    def test_no_money_in_plain_numbers(self):
        self.assertEqual(find_money("Qty 2, 500 g"), [])

    def test_bare_number_default_currency(self):
        self.assertEqual(parse_money("1,299", "INR"), Money(D("1299"), "INR"))

    def test_conversion(self):
        c = convert_money(Money(D("10"), "USD"), "INR")
        self.assertEqual(c.currency, "INR")
        self.assertEqual(c.amount, D("850.00"))
        self.assertIsNone(convert_money(Money(D("10"), "XXX"), "INR"))
        self.assertIsNone(convert_money(Money(D("10"), ""), "INR"))
        self.assertEqual(convert_money(Money(D("10"), "USD"), "INR", {"USD": D(80), "INR": D(1)}).amount, D("800.00"))


class Quantities(unittest.TestCase):
    def test_units(self):
        self.assertTrue(quantity_equal(parse_quantity("1 L"), parse_quantity("1000 ml")))
        self.assertTrue(quantity_equal(parse_quantity("0.5 kg"), parse_quantity("500g")))
        self.assertFalse(quantity_equal(parse_quantity("1 L"), parse_quantity("1 kg")))   # volume vs mass
        self.assertEqual(parse_quantity("2 dozen").base, D(24))
        self.assertEqual(normalize_unit("ltr"), "l")
        self.assertEqual(normalize_unit("ग्राम"), "g")

    def test_hindi_hinglish(self):
        self.assertTrue(quantity_equal(parse_quantity("aadha kilo"), parse_quantity("500 g")))
        self.assertTrue(quantity_equal(parse_quantity("dedh litre"), parse_quantity("1500 ml")))
        self.assertTrue(quantity_equal(parse_quantity("दो लीटर"), parse_quantity("2 L")))
        self.assertTrue(quantity_equal(parse_quantity("paav"), parse_quantity("250 g")))
        self.assertTrue(quantity_equal(parse_quantity("६ pcs"), parse_quantity("6 pcs")))

    def test_not_inside_words(self):
        self.assertEqual(find_quantities("Gold Flake 20 cigarettes"), [])
        self.assertEqual(find_quantities("Mango 3 gms")[0].unit, "g")

    def test_pack(self):
        p = parse_pack("Cola 6x200ml")
        self.assertEqual((p.count, str(p.each), str(p.total)), (6, "200 ml", "1200 ml"))
        self.assertTrue(pack_equal(parse_pack("6 × 200 ml"), parse_pack("6x200ml")))
        self.assertEqual(parse_pack("500 g x 2").count, 2)
        self.assertEqual(parse_pack("pack of 6").count, 6)
        self.assertEqual(parse_pack("3-pack").count, 3)
        self.assertIsNone(parse_pack("Eggs 6 pcs"))

    def test_strength(self):
        a, b = parse_strengths("Paracetamol 650mg"), parse_strengths("Paracetamol 500 mg")
        self.assertFalse(strengths_equal(a, b))
        self.assertTrue(strengths_equal(parse_strengths("0.5 g mg 500 mg")[:1], b))
        self.assertTrue(strengths_equal(parse_strengths("10 mcg"), parse_strengths("0.01 mg")))
        self.assertEqual(parse_strengths("Vitamin D3 60000 IU")[0].unit, "iu")
        self.assertEqual(parse_strengths("500 ml bottle"), [])   # ml is not a strength


class Words(unittest.TestCase):
    def test_hinglish_normalisation(self):
        self.assertEqual(name_tokens("Dudh 1 L"), name_tokens("milk 1 litre"))
        self.assertEqual(name_tokens("अंडे"), name_tokens("Eggs"))
        self.assertIn("potato", canonical_tokens("aloo"))
        self.assertIn("onion", canonical_tokens("प्याज़"))
        self.assertNotIn("1", name_tokens("Milk 1 L"))


if __name__ == "__main__":
    unittest.main()
