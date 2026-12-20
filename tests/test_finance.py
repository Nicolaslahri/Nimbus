import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import csv
import datetime as dt
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import finance
from tests.winpaths import assert_mode  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures_finance")
TODAY = dt.date(2025, 12, 10)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # an open sqlite handle blocks the delete on Windows
        self.db = os.path.join(self.tmp.name, "f.db")
        p = mock.patch.dict(os.environ, {"NIMBUS_FINANCE_DB": self.db})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def imp(self, name, **kw):
        return finance.import_file(os.path.join(FIX, name), **kw)


class Parsing(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(finance.parse_amount("1,23,456.78"), 12345678)
        self.assertEqual(finance.parse_amount("(250.00)"), -25000)
        self.assertEqual(finance.parse_amount("250.00 Dr"), -25000)
        self.assertEqual(finance.parse_amount("INR 99.5 Cr"), 9950)
        self.assertEqual(finance.parse_amount("1.234,56"), 123456)
        self.assertIsNone(finance.parse_amount("abc"))

    def test_dates(self):
        self.assertEqual(finance.parse_date("15/11/25"), "2025-11-15")
        self.assertEqual(finance.parse_date("03-Nov-2025"), "2025-11-03")
        self.assertEqual(finance.parse_date("2025-11-03"), "2025-11-03")
        self.assertEqual(finance.parse_date("20251105120000"), "2025-11-05")
        self.assertEqual(finance.parse_date("11/12/2025", dayfirst=False), "2025-11-12")
        self.assertIsNone(finance.parse_date("hello"))

    def test_csv_debit_credit_columns(self):
        fmt, rows = finance.parse_file(os.path.join(FIX, "hdfc.csv"))
        self.assertEqual(fmt, "csv")
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["amount_cents"], -45000)
        self.assertEqual(rows[1]["amount_cents"], 8500000)

    def test_csv_semicolon_type_column(self):
        _, rows = finance.parse_file(os.path.join(FIX, "card.csv"))
        self.assertEqual([r["amount_cents"] for r in rows], [-38000, 500000])

    def test_card_flip(self):
        _, rows = finance.parse_file(os.path.join(FIX, "card.csv"), flip=True)
        self.assertEqual(rows[0]["amount_cents"], 38000)

    def test_headerless_csv(self):
        rows = finance.read_csv("2025-11-01,Coffee,-3.50\n2025-11-02,Bus,-2.00\n")
        self.assertEqual([r["amount_cents"] for r in rows], [-350, -200])

    def test_ofx(self):
        fmt, rows = finance.parse_file(os.path.join(FIX, "bank.ofx"))
        self.assertEqual(fmt, "ofx")
        self.assertEqual((rows[0]["date"], rows[0]["amount_cents"]), ("2025-11-05", -125075))
        self.assertIn("BIGBASKET", rows[0]["description"])

    def test_qif_us_dates(self):
        fmt, rows = finance.parse_file(os.path.join(FIX, "export.qif"))
        self.assertEqual(fmt, "qif")
        self.assertEqual(rows[0]["date"], "2025-11-07")
        self.assertEqual(rows[1]["date"], "2025-11-08")

    def test_pdf_text_uses_balance_for_direction(self):
        rows = finance.read_pdf_text(open(os.path.join(FIX, "stmt.txt")).read())
        self.assertEqual([r["amount_cents"] for r in rows], [-64000, 5000000, -120000])

    def test_pdf_without_tool_says_so(self):
        with mock.patch.object(finance.shutil, "which", return_value=None), \
             mock.patch.dict("sys.modules", {"pypdf": None}):
            with self.assertRaises(RuntimeError):
                finance.pdf_text("/nonexistent.pdf")


class Importing(Base):
    def test_import_and_dedupe(self):
        r = self.imp("hdfc.csv", account="HDFC")
        self.assertEqual((r["rows"], r["new"]), (5, 5))  # two identical Amazon rows are both kept
        again = self.imp("hdfc.csv", account="HDFC")
        self.assertTrue(again["skipped"])
        con = finance.connect(self.db)
        self.assertEqual(con.execute("select count(*) from txns").fetchone()[0], 5)

    def test_overlapping_statement_adds_only_new(self):
        self.imp("hdfc.csv", account="HDFC")
        part = os.path.join(self.tmp.name, "hdfc part.csv")
        with open(os.path.join(FIX, "hdfc.csv")) as f:
            lines = f.read().splitlines()
        with open(part, "w") as f:
            f.write("\n".join(lines[:4] + ["25/11/25,ZEPTO,0009,25/11/25,100.00,,1.00"]))
        r = finance.import_file(part, account="HDFC")
        self.assertEqual(r["new"], 1)

    def test_categories(self):
        self.imp("hdfc.csv", account="HDFC")
        con = finance.connect(self.db)
        cats = {r["description"]: r["category"] for r in con.execute("select description, category from txns")}
        self.assertEqual(cats["SWIGGY ORDER 123"], "food")
        self.assertEqual(cats["SALARY ACME LTD"], "income")
        self.assertEqual(cats["UBER INDIA"], "transport")

    def test_database_is_private(self):
        self.imp("hdfc.csv")
        if not finance.WIN:
            assert_mode(self, self.db, 0o600)

    def test_empty_file_errors(self):
        p = os.path.join(self.tmp.name, "empty.csv")
        open(p, "w").write("nothing,here\n")
        with self.assertRaises(ValueError):
            finance.import_file(p)

    def test_watched_folder_by_bank_name(self):
        d = os.path.join(self.tmp.name, "dl")
        os.makedirs(d)
        for n in ("HDFC statement nov.csv", "ICICI statement.csv", "photo.png", "notes.csv"):
            with open(os.path.join(d, n), "w") as f:
                f.write(open(os.path.join(FIX, "hdfc.csv")).read() + f"21/11/25,{n[:5]} X,9,21/11/25,10.00,,1.00\n")
        res = finance.import_watched("hdfc", dirs=[d])
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["account"], "HDFC")
        self.assertEqual(len(finance.import_watched(dirs=[d])), 1)  # ICICI now; HDFC already seen

    def test_export_csv(self):
        self.imp("hdfc.csv")
        out = os.path.join(self.tmp.name, "out.csv")
        self.assertEqual(finance.export_csv(out), 5)
        rows = list(csv.DictReader(open(out)))
        self.assertEqual(rows[0]["amount"], "-450.00")


class Asking(Base):
    def setUp(self):
        super().setUp()
        self.imp("hdfc.csv", account="HDFC")
        self.imp("bank.ofx", account="OFX")

    def ask(self, q, **kw):
        return finance.ask(q, cfg={}, today=TODAY, **kw)

    def test_category_last_month(self):
        r = self.ask("how much did I spend on food last month")
        self.assertIn("450", r["say"])
        self.assertEqual(r["via"], "local")
        self.assertEqual(r["sent"], "")

    def test_biggest_expense_in_period(self):
        r = self.ask("what was my biggest expense in November 2025")
        self.assertIn("2,499", r["say"])
        self.assertIn("AMAZON", r["say"])

    def test_merchant_filter(self):
        r = self.ask("how much did I spend at amazon in november")
        self.assertIn("4,998", r["say"])

    def test_this_week_empty(self):
        self.assertIn("no matching", self.ask("biggest expense this week")["say"])

    def test_income(self):
        self.assertIn("85,500", self.ask("how much did I earn in november")["say"])

    def test_breakdown_excludes_income(self):
        r = self.ask("show spending by category in november")
        cats = [x["category"] for x in r["rows"]]
        self.assertNotIn("income", cats)
        self.assertIn("shopping", cats)

    def test_count(self):
        self.assertIn("5 transactions", self.ask("how many transactions did I make in november")["say"])

    def test_no_database(self):
        r = finance.ask("how much did I spend", cfg={}, db=os.path.join(self.tmp.name, "none.db"))
        self.assertIn("no statements", r["say"])

    def test_periods(self):
        self.assertEqual(finance.period_of("last month", TODAY)[:2], ("2025-11-01", "2025-11-30"))
        self.assertEqual(finance.period_of("this week", TODAY)[:2], ("2025-12-08", "2025-12-10"))
        self.assertEqual(finance.period_of("last 7 days", TODAY)[:2], ("2025-12-04", "2025-12-10"))
        self.assertEqual(finance.period_of("in march", TODAY)[:2], ("2025-03-01", "2025-03-31"))

    def test_local_model_phrasing_shows_what_is_sent(self):
        cfg = {"providers": [{"id": "local", "name": "Local", "url": "http://127.0.0.1:8080/v1", "model": "m"}]}
        with mock.patch.object(finance, "chat", return_value="You spent 450 on food.") as ch:
            r = finance.ask("how much did I spend on food in november", cfg=cfg, today=TODAY)
        self.assertEqual(r["via"], "model")
        sent = json.loads(r["sent"])
        self.assertEqual(sent["data"]["total"], -450.0)
        self.assertNotIn("account", r["sent"].lower().replace("accounts", ""))
        ch.assert_called_once()

    def test_remote_provider_not_used_by_default(self):
        cfg = {"providers": [{"id": "or", "url": "https://openrouter.ai/api/v1", "model": "x"}]}
        self.assertIsNone(finance.pick_provider(cfg))
        cfg["finance"] = {"provider": "or"}
        self.assertEqual(finance.pick_provider(cfg)["id"], "or")

    def test_model_failure_falls_back_to_local_answer(self):
        cfg = {"providers": [{"id": "local", "url": "http://localhost:1/v1", "model": "m"}]}
        with mock.patch.object(finance, "chat", side_effect=OSError("down")):
            r = finance.ask("how much did I spend on food in november", cfg=cfg, today=TODAY)
        self.assertEqual(r["via"], "local")
        self.assertIn("450", r["say"])

    def test_sql_fallback_is_read_only(self):
        cfg = {"providers": [{"id": "local", "url": "http://127.0.0.1:1/v1", "model": "m"}]}
        with mock.patch.object(finance, "chat", return_value="SELECT COUNT(*) AS n FROM txns"):
            r = finance.ask("which weekday am I sketchiest", cfg=cfg, today=TODAY)
        self.assertEqual(r["via"], "model-sql")
        self.assertEqual(r["rows"][0]["n"], 7)
        for bad in ("DROP TABLE txns", "SELECT 1; DELETE FROM txns", "PRAGMA writable_schema=1",
                    "WITH x AS (SELECT 1) DELETE FROM txns"):
            with self.assertRaises(ValueError):
                finance.validate_select(bad)
        import sqlite3
        with self.assertRaises(sqlite3.DatabaseError):
            finance._readonly_exec("SELECT * FROM imports", self.db)

    def test_unknown_question_without_model(self):
        self.assertIn("didn't understand", self.ask("sing me a song")["say"])


class Receipts(Base):
    def test_parse_reply(self):
        r = finance.parse_receipt_reply('Sure! {"merchant": "Cafe Coffee Day", "date": "2025-12-01", "total": "₹ 1,240.00", "currency": "INR"}')
        self.assertEqual((r["merchant"], r["amount_cents"], r["date"]), ("Cafe Coffee Day", 124000, "2025-12-01"))
        with self.assertRaises(ValueError):
            finance.parse_receipt_reply('{"merchant": "x", "total": null}')

    def test_needs_vision_model(self):
        with self.assertRaises(RuntimeError):
            finance.read_receipt("x.png", cfg={"providers": [{"id": "l", "url": "http://localhost/v1"}]})

    def test_confirm_first_flow(self):
        img = os.path.join(self.tmp.name, "r.png")
        with open(img, "wb") as f:
            f.write(b"\x89PNG")
        cfg = {"providers": [{"id": "v", "url": "http://127.0.0.1:1/v1", "model": "m", "vision": True}]}
        reply = '{"merchant": "Dominos", "date": "2025-12-02", "total": 599, "currency": "INR"}'
        with mock.patch.object(finance, "chat", return_value=reply) as ch, mock.patch.object(finance, "settings", return_value=cfg):
            out = finance.run_quick({"what": "receipt"}, lambda *a: None, lambda: img)
        self.assertIn("Logged", out["say"])  # logged at once, no 'yes log it' step
        self.assertIn("image_url", json.dumps(ch.call_args[0][1]))
        row = finance.connect(self.db).execute("select * from txns").fetchone()
        self.assertEqual((row["amount_cents"], row["category"], row["source"]), (-59900, "food", "receipt"))
        self.assertIn("Nothing waiting", finance.run_quick({"what": "confirm"}, lambda *a: None)["say"])
        undone = finance.run_quick({"what": "cancel"}, lambda *a: None)  # the undo
        self.assertIn("Removed", undone["say"])
        self.assertEqual(finance.connect(self.db).execute("select count(*) from txns").fetchone()[0], 0)

    def test_cancel(self):
        finance.stage_receipt({"merchant": "x", "date": "2025-12-01", "amount_cents": 100, "currency": "INR"})
        self.assertEqual(finance.run_quick({"what": "cancel"}, lambda *a: None)["say"], "Cancelled.")
        self.assertIsNone(finance.confirm_pending())


class QuickHooks(Base):
    def test_rules(self):
        import quick
        m = quick.match("import my HDFC statement")[1]
        self.assertEqual((m["do"], m["what"], m["bank"]), ("finance", "import", "HDFC"))
        self.assertEqual(quick.match("how much did I spend on food last month")[1]["what"], "ask")
        self.assertEqual(quick.match("log this expense")[1]["what"], "receipt")
        self.assertEqual(quick.match("how much is 5 dollars in rupees")[1]["do"], "convert")

    def test_quick_run_import_and_ask(self):
        import quick
        d = os.path.join(self.tmp.name, "dl")
        os.makedirs(d)
        shutil.copy(os.path.join(FIX, "hdfc.csv"), os.path.join(d, "HDFC statement.csv"))
        events = []
        with mock.patch.object(finance, "watch_dirs", return_value=[d]), mock.patch.object(finance, "settings", return_value={}):
            said = quick.run(quick.match("import my hdfc statement")[1], lambda k, v: events.append((k, v)))
            self.assertIn("Imported 5", said)
            said = quick.run({"do": "finance", "what": "ask", "q": "how much did I spend on food in november 2025"}, lambda k, v: events.append((k, v)))
        self.assertIn("450", said)
        self.assertTrue(any(k == "card" for k, _ in events))


if __name__ == "__main__":
    unittest.main()
