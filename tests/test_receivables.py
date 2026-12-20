import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import os
import sqlite3
import tempfile
import unittest
from urllib.parse import parse_qs, urlparse

import receivables as rc
from tests.winpaths import assert_mode  # noqa: E402

TODAY = dt.date(2026, 12, 19)


def d(n):
    return (TODAY - dt.timedelta(days=n)).isoformat()


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.own = os.path.join(self.tmp.name, "own.db")
        self.src = os.path.join(self.tmp.name, "gst.db")
        con = sqlite3.connect(self.src)
        con.execute("CREATE TABLE invoices (invoice_number TEXT, customer_name TEXT, mobile TEXT, grand_total REAL,"
                    " date TEXT, due_date TEXT, status TEXT)")
        rows = [("INV-1", "Rohit Sharma", "98765 43210", 30000, d(50), d(20), "unpaid"),   # 20 days
                ("INV-2", "Rohit Sharma", "98765 43210", 24000, d(90), d(70), "unpaid"),   # 70 days
                ("INV-3", "Mehta Traders", "+91 99999 11111", 20000, d(40), d(5), "sent"),  # 5 days
                ("INV-4", "Kapoor Studio", "", 10000, d(200), d(120), "unpaid"),           # 120 days
                ("INV-5", "Done Client", "9000000000", 5000, d(60), d(30), "paid"),
                ("INV-6", "Future Co", "9000000001", 7000, d(1), d(-14), "unpaid"),        # not due
                ("INV-7", "Gone Co", "9000000002", 7000, d(60), d(40), "cancelled")]
        con.executemany("INSERT INTO invoices VALUES (?,?,?,?,?,?,?)", rows)
        con.commit()
        con.close()
        self.cfg = {"upi_id": "me@okbank", "business_name": "Nick Studio"}

    def run_cmd(self, a, **kw):
        out = []
        r = rc.run(a, lambda ev, data=None: out.append((ev, data)), today=TODAY, cfg=self.cfg, own=self.own,
                   source=self.src, **kw)
        return r, out


class Ageing(Env):
    def test_buckets_and_total(self):
        ag = rc.ageing(rc.load(self.cfg, self.own, self.src), TODAY)
        b = ag["buckets"]
        self.assertEqual(b["1-30 days"], {"count": 2, "amount": 50000.0})
        self.assertEqual(b["61-90 days"]["amount"], 24000.0)
        self.assertEqual(b["90+ days"]["amount"], 10000.0)
        self.assertEqual(b["31-60 days"]["count"], 0)
        self.assertEqual(ag["total"], 84000.0)
        self.assertEqual(len(ag["clients"]), 3)

    def test_paid_cancelled_and_not_due_excluded(self):
        names = {i["client"] for i in rc.load(self.cfg, self.own, self.src)}
        self.assertNotIn("Done Client", names)
        self.assertNotIn("Gone Co", names)
        ag = rc.ageing(rc.load(self.cfg, self.own, self.src), TODAY)
        self.assertNotIn("Future Co", [c["client"] for c in ag["clients"]])

    def test_bucket_edges(self):
        self.assertIsNone(rc.bucket_of(0))
        self.assertEqual(rc.bucket_of(1), "1-30 days")
        self.assertEqual(rc.bucket_of(30), "1-30 days")
        self.assertEqual(rc.bucket_of(31), "31-60 days")
        self.assertEqual(rc.bucket_of(90), "61-90 days")
        self.assertEqual(rc.bucket_of(91), "90+ days")

    def test_oldest_first(self):
        ag = rc.ageing(rc.load(self.cfg, self.own, self.src), TODAY)
        self.assertEqual(ag["clients"][0]["client"], "Kapoor Studio")

    def test_brief_line(self):
        self.assertEqual(rc.brief_line(rc.load(self.cfg, self.own, self.src), TODAY), "Rs 84,000 overdue across 3 clients")
        self.assertIsNone(rc.brief_line([], TODAY))

    def test_inr_grouping(self):
        self.assertEqual(rc.inr(84000), "Rs 84,000")
        self.assertEqual(rc.inr(1250000), "Rs 12,50,000")
        self.assertEqual(rc.inr(999), "Rs 999")
        self.assertEqual(rc.inr(1234.5), "Rs 1,234.50")

    def test_due_date_falls_back_to_terms(self):
        con = sqlite3.connect(self.src)
        con.execute("UPDATE invoices SET due_date=NULL WHERE invoice_number='INV-3'")
        con.commit()
        con.close()
        inv = next(i for i in rc.load(self.cfg, self.own, self.src) if i["no"] == "INV-3")
        self.assertEqual(inv["due"], TODAY - dt.timedelta(days=40) + dt.timedelta(days=15))

    def test_source_database_is_never_written(self):
        before = open(self.src, "rb").read()
        self.run_cmd({"do": "paid", "who": "INV-1"})
        self.run_cmd({"do": "chase", "who": "Sharma"}, opener=lambda u: None)
        self.assertEqual(before, open(self.src, "rb").read())

    def test_own_schema_fallback(self):
        con = rc.open_own(self.own)
        con.execute("INSERT INTO invoices(invoice_no, client, phone, amount, due_date) VALUES ('A1','Zed','',500,?)", (d(3),))
        con.commit()
        con.close()
        inv = rc.load({}, self.own, None) if rc.find_invoice_db({}) is None else None
        if inv is not None:
            self.assertEqual(inv[0]["client"], "Zed")


class Messages(Env):
    def test_levels(self):
        self.assertEqual([rc.escalation_level(x) for x in (1, 14, 15, 30, 31, 60, 61, 200)], [0, 0, 1, 1, 2, 2, 3, 3])
        self.assertEqual(rc.escalation_level(3, prior_chases=1), 1)
        self.assertEqual(rc.escalation_level(100, prior_chases=5), 3)

    def test_templates_escalate_and_differ(self):
        inv = [{"no": "INV-9", "amount": 5000.0, "due": TODAY - dt.timedelta(days=10), "client": "A B", "phone": ""}]
        for lang in ("en", "hi"):
            texts = [rc.build_message("Asha Rao", inv, lv, lang, today=TODAY) for lv in range(4)]
            self.assertEqual(len(set(texts)), 4)
            self.assertTrue(all("Asha" in t and "INV-9" in t for t in texts))
            self.assertIn("final", texts[3].lower())
        self.assertIn("baaki", rc.build_message("Asha", inv, 1, "hi", today=TODAY))
        self.assertNotIn("baaki", rc.build_message("Asha", inv, 1, "en", today=TODAY))

    def test_upi_link(self):
        inv = [{"no": "INV-9", "amount": 5000.0, "due": TODAY - dt.timedelta(days=10), "client": "A", "phone": ""}]
        t = rc.build_message("Asha", inv, 0, "en", vpa="me@okbank", payee="Nick Studio", today=TODAY)
        link = next(w for w in t.split() if w.startswith("upi://"))
        q = parse_qs(urlparse(link).query)
        self.assertEqual((q["pa"], q["am"], q["cu"], q["pn"]), (["me@okbank"], ["5000.00"], ["INR"], ["Nick Studio"]))
        self.assertNotIn("upi://", rc.build_message("Asha", inv, 0, "en", vpa="not a vpa", today=TODAY))

    def test_phone_and_url(self):
        self.assertEqual(rc.phone_digits("98765 43210"), "919876543210")
        self.assertEqual(rc.phone_digits("+91 99999-11111"), "919999911111")
        self.assertEqual(rc.phone_digits("abc"), "")
        u = rc.whatsapp_url("98765 43210", "Hi & bye\nline 2")
        q = parse_qs(urlparse(u).query)
        self.assertEqual(q["phone"], ["919876543210"])
        self.assertEqual(q["text"], ["Hi & bye\nline 2"])
        self.assertTrue(u.startswith("https://web.whatsapp.com/send?"))
        self.assertNotIn("phone", urlparse(rc.whatsapp_url("", "x")).query)


class Fake:
    up = True

    def __init__(self):
        self.calls = []

    def call(self, op, timeout=0, **kw):
        self.calls.append((op, kw))
        return {}


class Commands(Env):
    def test_match(self):
        m = rc.match
        self.assertEqual(m("who owes me money?")[1], {"do": "owes"})
        self.assertEqual(m("hey nimbus, who owes me")[1], {"do": "owes"})
        self.assertEqual(m("chase Sharma")[1], {"do": "chase", "who": "Sharma", "lang": ""})
        self.assertEqual(m("chase Sharma in Hinglish")[1], {"do": "chase", "who": "Sharma", "lang": "Hinglish"})
        self.assertEqual(m("remind Mehta to pay")[1]["who"], "Mehta")
        self.assertEqual(m("mark Sharma paid")[1], {"do": "paid", "who": "Sharma"})
        self.assertEqual(m("mark invoice INV-1 as paid")[1], {"do": "paid", "who": "INV-1"})
        self.assertEqual(m("Mehta has paid")[1]["who"], "Mehta")
        self.assertEqual(m("undo paid Sharma")[1], {"do": "unpaid", "who": "Sharma"})
        self.assertEqual(m("daily brief")[1], {"do": "brief"})
        for t in ("i got paid", "chase me", "what's the weather", "play some music"):
            self.assertIsNone(m(t), t)

    def test_chase_prefills_and_never_sends(self):
        br = Fake()
        r, out = self.run_cmd({"do": "chase", "who": "Sharma", "lang": ""}, bridge=br)
        self.assertEqual([c[0] for c in br.calls], ["navigate"])  # no type, no key press, no click
        kw = br.calls[0][1]
        self.assertTrue(kw["newTab"])
        q = parse_qs(urlparse(kw["url"]).query)
        self.assertEqual(q["phone"], ["919876543210"])
        self.assertIn("INV-1", q["text"][0])
        self.assertIn("INV-2", q["text"][0])
        self.assertIn("Rs 54,000", q["text"][0])   # both invoices together
        self.assertIn("upi://pay", q["text"][0])
        self.assertIn("final", q["text"][0].lower())  # 70 days overdue -> level 3
        self.assertIn("haven't sent", r)
        self.assertEqual(rc.prior_chases("Rohit Sharma", self.own), 1)

    def test_chase_falls_back_to_opener_then_to_card(self):
        opened = []
        r, _ = self.run_cmd({"do": "chase", "who": "Mehta", "lang": "hinglish"}, opener=opened.append)
        self.assertEqual(len(opened), 1)
        self.assertIn("baaki", parse_qs(urlparse(opened[0]).query)["text"][0])
        r, out = self.run_cmd({"do": "chase", "who": "Mehta", "lang": ""})
        self.assertIn("couldn't open", r)
        self.assertTrue(any(ev == "card" for ev, _ in out))

    def test_second_chase_escalates(self):
        o = []
        self.run_cmd({"do": "chase", "who": "Mehta", "lang": ""}, opener=o.append)
        self.run_cmd({"do": "chase", "who": "Mehta", "lang": ""}, opener=o.append)
        t = [parse_qs(urlparse(u).query)["text"][0] for u in o]
        self.assertNotEqual(t[0], t[1])

    def test_chase_without_phone_or_upi(self):
        self.cfg = {}
        o = []
        r, out = self.run_cmd({"do": "chase", "who": "Kapoor", "lang": ""}, opener=o.append)
        q = parse_qs(urlparse(o[0]).query)
        self.assertNotIn("phone", q)
        self.assertNotIn("upi://", q["text"][0])
        card = next(d for ev, d in out if ev == "card")
        self.assertEqual(len(card["items"]), 3)

    def test_chase_errors(self):
        for who, frag in (("Nobody", "don't see"), ("Future", "nothing overdue"), ("Done", "don't see")):
            r, _ = self.run_cmd({"do": "chase", "who": who, "lang": ""}, opener=lambda u: self.fail("opened"))
            self.assertIn(frag, r)
        con = sqlite3.connect(self.src)
        con.execute("INSERT INTO invoices VALUES ('INV-8','Rohit Verma','', 100, ?, ?, 'unpaid')", (d(40), d(10)))
        con.commit()
        con.close()
        r, _ = self.run_cmd({"do": "chase", "who": "Rohit", "lang": ""}, opener=lambda u: self.fail("opened"))
        self.assertIn("Which one", r)

    def test_mark_paid_and_undo(self):
        r, _ = self.run_cmd({"do": "paid", "who": "Mehta"})
        self.assertIn("Marked Mehta Traders paid", r)
        self.assertEqual(rc.brief_line(rc.load(self.cfg, self.own, self.src), TODAY), "Rs 64,000 overdue across 2 clients")
        r, _ = self.run_cmd({"do": "paid", "who": "Mehta"})
        self.assertIn("can't find", r)
        self.run_cmd({"do": "unpaid", "who": "Mehta"})
        self.assertEqual(rc.brief_line(rc.load(self.cfg, self.own, self.src), TODAY), "Rs 84,000 overdue across 3 clients")

    def test_mark_paid_multi_invoice_needs_number(self):
        r, _ = self.run_cmd({"do": "paid", "who": "Sharma"})
        self.assertIn("Say which invoice number", r)
        self.assertEqual(len(rc.load(self.cfg, self.own, self.src)), 5)
        self.run_cmd({"do": "paid", "who": "inv-2"})
        self.assertEqual(rc.brief_line(rc.load(self.cfg, self.own, self.src), TODAY), "Rs 60,000 overdue across 3 clients")

    def test_owes_card_and_brief(self):
        r, out = self.run_cmd({"do": "owes"})
        self.assertEqual(r, "Rs 84,000 overdue across 3 clients")
        card = next(d for ev, d in out if ev == "card")
        self.assertTrue(card["items"][0].startswith("Kapoor Studio: Rs 10,000, 120 days"))
        r, _ = self.run_cmd({"do": "brief"})
        self.assertEqual(r, "Rs 84,000 overdue across 3 clients")

    def test_empty_and_bad_database(self):
        empty = os.path.join(self.tmp.name, "e.db")
        sqlite3.connect(empty).close()
        out = []
        r = rc.run({"do": "owes"}, lambda *a: out.append(a), today=TODAY, cfg={}, own=self.own, source=empty)
        self.assertIn("no invoices table", r)

    def test_own_db_is_private(self):
        rc.open_own(self.own).close()
        if os.name == "posix":
            assert_mode(self, self.own, 0o600)


if __name__ == "__main__":
    unittest.main()
