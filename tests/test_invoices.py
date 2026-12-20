import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import invoices as I
from tests.winpaths import assert_mode  # noqa: E402

SELLER_GSTIN = "27AAPFU0939F1ZV"  # Maharashtra; valid checksum
KA_GSTIN = "29AAGCB7383J1Z4"      # Karnataka; valid checksum


def seller(**kw):
    return {**I.SELLER_TEMPLATE, "name": "Nick Traders", "gstin": SELLER_GSTIN, "upi_id": "nick@okbank", **kw}


class TaxMaths(unittest.TestCase):
    def test_intra_state_splits_equally(self):
        c = I.compute([{"desc": "x", "qty": 12, "rate": 450, "gst": 18}], "27", "27")
        self.assertEqual((c["taxable"], c["cgst"], c["sgst"], c["igst"], c["total"]), (540000, 48600, 48600, 0, 637200))
        self.assertFalse(c["inter"])

    def test_inter_state_is_igst(self):
        c = I.compute([{"desc": "x", "qty": 12, "rate": 450, "gst": 18}], "27", "29")
        self.assertEqual((c["cgst"], c["sgst"], c["igst"], c["total"]), (0, 0, 97200, 637200))

    def test_rounding_half_up_and_round_off(self):
        c = I.compute([{"desc": "x", "qty": 3, "rate": "33.33", "gst": 5}], "27", "27")  # 99.99 taxable
        self.assertEqual(c["taxable"], 9999)
        self.assertEqual(c["cgst"], 250)  # 99.99 * 2.5% = 2.49975 -> 2.50
        self.assertEqual(c["total"] % 100, 0)
        self.assertEqual(c["total"], c["taxable"] + c["tax"] + c["round_off"])
        self.assertLessEqual(abs(c["round_off"]), 50)

    def test_mixed_rates_sum_per_line(self):
        c = I.compute([{"desc": "a", "qty": 1, "rate": 100, "gst": 5}, {"desc": "b", "qty": 2, "rate": 50, "gst": 18}], "27", "29")
        self.assertEqual(c["igst"], 500 + 1800)

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            I.compute([{"desc": "x", "qty": 0, "rate": 1, "gst": 18}], "27", "27")

    def test_inr_and_words(self):
        self.assertEqual(I.inr(637200), "6,372.00")
        self.assertEqual(I.inr(12345678900), "12,34,56,789.00")
        self.assertEqual(I.words(637200), "Rupees Six Thousand Three Hundred Seventy Two Only")
        self.assertEqual(I.words(10000050), "Rupees One Lakh and Fifty Paise Only")
        self.assertEqual(I.paise("450.005"), 45001)


class Gstin(unittest.TestCase):
    def test_checksum(self):
        self.assertTrue(I.valid_gstin(SELLER_GSTIN))
        self.assertTrue(I.valid_gstin(KA_GSTIN.lower()))
        self.assertFalse(I.valid_gstin("27AAPFU0939F1ZX"))
        self.assertFalse(I.valid_gstin("99AAPFU0939F1ZV"))
        self.assertFalse(I.valid_gstin(""))


class Parsing(unittest.TestCase):
    def test_example(self):
        r = I.parse_request("Invoice Sharma Traders 12 units at 450, 18% GST")
        self.assertEqual(r["customer"], "Sharma Traders")
        self.assertEqual(r["gst"], 18.0)
        self.assertEqual([(i["qty"], i["rate"]) for i in r["items"]], [("12", "450")])

    def test_named_item_hsn_and_several(self):
        r = I.parse_request("create invoice for Rao Stores 5 kg of rice at rs 60 and 2 boxes of tea at 1,200 hsn 0902 with 5 percent gst")
        self.assertEqual(r["customer"], "Rao Stores")
        self.assertEqual(r["hsn"], "0902")
        self.assertEqual(r["gst"], 5.0)
        self.assertEqual([(i["qty"], i["desc"], i["rate"]) for i in r["items"]], [("5", "rice", "60"), ("2", "tea", "1200")])

    def test_not_an_invoice_request(self):
        self.assertIsNone(I.parse_request("invoice number please"))
        self.assertIsNone(I.parse_request("what time is it"))

    def test_quick_rule(self):
        import quick
        m = quick.match("Nimbus invoice Sharma Traders 12 units at 450, 18% GST")
        self.assertEqual(m[0], "Invoice")
        self.assertIsNone(quick.match("invoice number"))


class Qr(unittest.TestCase):
    def test_finder_and_size(self):
        g = I.qr_matrix(I.upi_uri("nick@okbank", "Nick Traders", 637200, "INV-2627-0001"))
        self.assertEqual(len(g), 37)
        self.assertTrue(all(g[0][c] for c in range(7)) and g[7][7] is False and g[3][3])

    @unittest.skipUnless(shutil.which("zbarimg"), "needs zbarimg")
    def test_decodes(self):
        from PIL import Image
        for text in ["hi", I.upi_uri("nick@okbank", "Nick Traders", 637200, "INV-2627-0001"), "x" * 90, "y" * 213]:
            g = I.qr_matrix(text)
            n, s, q = len(g), 6, 4
            im = Image.new("L", ((n + 2 * q) * s,) * 2, 255)
            for r in range(n):
                for c in range(n):
                    if g[r][c]:
                        im.paste(0, ((c + q) * s, (r + q) * s, (c + q + 1) * s, (r + q + 1) * s))
            with tempfile.TemporaryDirectory() as d:
                p = os.path.join(d, "q.png")
                im.save(p)
                out = subprocess.run(["zbarimg", "-q", "--raw", p], capture_output=True, text=True).stdout
            self.assertEqual(out.rstrip("\n"), text)

    def test_too_long(self):
        with self.assertRaises(ValueError):
            I.qr_matrix("z" * 400)

    def test_upi_uri(self):
        self.assertEqual(I.upi_uri("nick@okbank", "Nick Traders", 637200, "INV-2627-0001"),
                         "upi://pay?pa=nick@okbank&pn=Nick%20Traders&am=6372.00&cu=INR&tn=INV-2627-0001")


class Numbering(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.con = I.connect(os.path.join(self.d, "i.db"))
        self.addCleanup(shutil.rmtree, self.d, True)

    def make(self, day=dt.date(2026, 12, 19), req="invoice Sharma Traders 12 units at 450, 18% GST", **kw):
        return I.create_invoice(req, today=day, con=self.con, seller=seller(), out_dir=os.path.join(self.d, "out"), **kw)

    def test_sequence_and_financial_year(self):
        a, b = self.make(), self.make()
        self.assertEqual((a["number"], b["number"]), ("INV-2627-0001", "INV-2627-0002"))
        c = self.make(day=dt.date(2027, 4, 1))
        self.assertEqual(c["number"], "INV-2728-0001")
        self.assertEqual(I.financial_year(dt.date(2027, 3, 31)), "2627")

    def test_failed_render_leaves_no_gap(self):
        self.make()
        with mock.patch.object(I, "render", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.make()
        self.assertEqual(self.make()["number"], "INV-2627-0002")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM invoices").fetchone()[0], 2)
        self.assertEqual(len(os.listdir(os.path.join(self.d, "out"))), 2)

    def test_state_decides_tax_head(self):
        I.upsert_customer(self.con, "Bangalore Co", gstin=KA_GSTIN)
        r = self.make(req="invoice Bangalore Co 1 at 1000, 18% GST")
        self.assertEqual((r["calc"]["igst"], r["calc"]["cgst"]), (18000, 0))
        r = self.make(req="invoice Walk In 1 at 1000, 18% GST")  # unregistered: seller's state
        self.assertEqual((r["calc"]["igst"], r["calc"]["cgst"]), (0, 9000))

    def test_saved_row_and_chaser_api(self):
        r = self.make()
        row = self.con.execute("SELECT * FROM invoices").fetchone()
        self.assertEqual((row["total_paise"], row["status"], row["customer"]), (637200, "unpaid", "Sharma Traders"))
        self.assertEqual(I.overdue(self.con, dt.date(2026, 12, 30)), [])
        od = I.overdue(self.con, dt.date(2027, 1, 20))
        self.assertEqual((od[0]["number"], od[0]["balance_paise"]), (r["number"], 637200))
        self.assertEqual(I.mark_paid(r["number"], 100000, self.con)["status"], "partial")
        self.assertEqual(I.mark_paid(r["number"], con=self.con)["status"], "paid")
        self.assertEqual(I.overdue(self.con, dt.date(2027, 1, 20)), [])

    def test_pdf_written(self):
        r = self.make()
        data = open(r["path"], "rb").read()
        self.assertTrue(data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF"))
        self.assertIn(b"INV-2627-0001", data)
        if shutil.which("pdftotext"):
            txt = subprocess.run(["pdftotext", "-layout", r["path"], "-"], capture_output=True, text=True).stdout
            for want in ("TAX INVOICE", "Sharma Traders", "6,372.00", "CGST", "SGST", "Six Thousand Three Hundred Seventy Two"):
                self.assertIn(want, txt)

    def test_many_lines_paginate(self):
        req = "invoice Big Co " + " and ".join("1 at 10" for _ in range(60))
        r = self.make(req=req)
        self.assertGreaterEqual(open(r["path"], "rb").read().count(b"/Type /Page "), 2)

    def test_seller_file_created_private(self):
        p = os.path.join(self.d, "inv.json")
        with self.assertRaises(ValueError):
            I.load_seller(p)
        self.assertTrue(os.path.exists(p))
        if os.name == "posix":
            assert_mode(self, p, 0o600)


if __name__ == "__main__":
    unittest.main()
