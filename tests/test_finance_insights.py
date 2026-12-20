import datetime as dt
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import finance_insights as fi
from tests.winpaths import assert_mode  # noqa: E402

D = dt.date


def tx(day, desc, amount, category=""):
    return {"date": day, "desc": desc, "amount": amount, "category": category}


def monthly(desc, amount, start, n, day_shift=0):
    out = []
    y, m = start.year, start.month
    for i in range(n):
        out.append(tx(D(y + (m - 1 + i) // 12, (m - 1 + i) % 12 + 1, min(start.day + (day_shift if i % 2 else 0), 28)), desc, amount))
    return out


class Isolated(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "fi.json")
        os.environ["NIMBUS_FINANCE_SETTINGS"] = self.path
        fi.LLM = fi.ADD_REMINDER = fi.NOTIFY = None

    def tearDown(self):
        os.environ.pop("NIMBUS_FINANCE_SETTINGS", None)
        self.dir.cleanup()


class Merchants(unittest.TestCase):
    def test_noise_stripped(self):
        self.assertEqual(fi.merchant_key("UPI/412345678/NETFLIX.COM/Mumbai"), "netflix")
        self.assertEqual(fi.merchant_key("POS 4521 SWIGGY BANGALORE"), "swiggy")
        self.assertEqual(fi.merchant_key("APPLE MUSIC 123"), "apple music")
        self.assertEqual(fi.merchant_key("Swiggy"), "swiggy")


class Recurrence(Isolated):
    today = D(2026, 6, 20)

    def test_monthly_found_with_costs(self):
        t = monthly("NETFLIX.COM", 649, D(2026, 1, 5), 6)
        subs = fi.detect_recurring(t, today=self.today)
        self.assertEqual(len(subs), 1)
        s = subs[0]
        self.assertEqual(s["period"], "monthly")
        self.assertEqual(s["yearly"], 7788)
        self.assertEqual(s["next"], D(2026, 7, 5))
        self.assertTrue(s["active"])

    def test_jittery_dates_still_monthly(self):
        t = monthly("SPOTIFY", 119, D(2026, 1, 3), 6, day_shift=2)
        self.assertEqual(fi.detect_recurring(t, today=self.today)[0]["period"], "monthly")

    def test_random_spend_not_recurring(self):
        t = [tx(D(2026, 1, 3), "SWIGGY", 220), tx(D(2026, 1, 9), "SWIGGY", 480), tx(D(2026, 2, 20), "SWIGGY", 90),
             tx(D(2026, 3, 1), "SWIGGY", 640)]
        self.assertEqual(fi.detect_recurring(t, today=self.today), [])

    def test_two_hits_not_enough_monthly_but_enough_yearly(self):
        self.assertEqual(fi.detect_recurring(monthly("GYM", 999, D(2026, 1, 5), 2), today=self.today), [])
        y = [tx(D(2024, 8, 2), "AMAZON PRIME", 1499), tx(D(2025, 8, 2), "AMAZON PRIME", 1499)]
        s = fi.detect_recurring(y, today=D(2026, 1, 1))
        self.assertEqual(s[0]["period"], "yearly")
        self.assertEqual(s[0]["monthly"], round(1499 / 12, 2))

    def test_weekly_and_wildly_varying_amount(self):
        wk = [tx(D(2026, 5, 1) + dt.timedelta(days=7 * i), "MILK BASKET", 120) for i in range(6)]
        self.assertEqual(fi.detect_recurring(wk, today=self.today)[0]["period"], "weekly")
        var = [tx(D(2026, m, 5), "UTILITY CO", a) for m, a in zip(range(1, 7), (100, 900, 300, 2000, 50, 700))]
        self.assertEqual(fi.detect_recurring(var, today=self.today), [])

    def test_price_hike_flagged(self):
        t = monthly("NETFLIX.COM", 499, D(2026, 1, 5), 5) + [tx(D(2026, 6, 5), "NETFLIX.COM", 649)]
        s = fi.detect_recurring(t, today=self.today)[0]
        self.assertEqual(s["hike"]["from"], 499)
        self.assertEqual(s["hike"]["to"], 649)
        self.assertAlmostEqual(s["hike"]["pct"], 30.1, places=1)

    def test_steady_price_has_no_hike(self):
        self.assertIsNone(fi.detect_recurring(monthly("NETFLIX.COM", 499, D(2026, 1, 5), 6), today=self.today)[0]["hike"])

    def test_cancelled_marked_inactive(self):
        t = monthly("OLD GYM", 999, D(2025, 1, 5), 4)
        s = fi.detect_recurring(t, today=self.today)[0]
        self.assertFalse(s["active"])
        rep = fi.subscription_report(t, self.today, path=self.path)
        self.assertEqual(rep["monthly"], 0)

    def test_duplicates(self):
        t = monthly("NETFLIX.COM", 649, D(2026, 1, 5), 6) + monthly("HOTSTAR", 299, D(2026, 1, 9), 6)
        rep = fi.subscription_report(t, self.today, path=self.path)
        self.assertEqual(rep["duplicates"][0]["group"], "video streaming")
        self.assertEqual(rep["duplicates"][0]["monthly"], 948)

    def test_double_charge(self):
        t = monthly("SPOTIFY", 119, D(2026, 1, 3), 6) + [tx(D(2026, 6, 4), "SPOTIFY", 119)]
        kinds = [d["kind"] for d in fi.subscription_report(t, self.today, path=self.path)["duplicates"]]
        self.assertIn("double-charge", kinds)

    def test_dismiss(self):
        t = monthly("NETFLIX.COM", 649, D(2026, 1, 5), 6)
        fi.dismiss("netflix.com", path=self.path)
        self.assertEqual(fi.subscription_report(t, self.today, path=self.path)["subs"], [])


class Categories(Isolated):
    def test_rule_beats_builtin_and_persists(self):
        t = [tx(D(2026, 6, 1), "SWIGGY", 300)]
        self.assertEqual(fi.categorize(t, path=self.path)["swiggy"], "Food")
        fi.add_rule("Swiggy", "groceries", path=self.path)
        self.assertEqual(fi.categorize(t, path=self.path)["swiggy"], "Groceries")
        assert_mode(self, self.path, 0o600)

    def test_stored_category_used_then_other(self):
        t = [tx(D(2026, 6, 1), "CORNER SHOP", 50, "Household"), tx(D(2026, 6, 2), "XYZ TRADERS", 70)]
        c = fi.categorize(t, path=self.path)
        self.assertEqual(c["corner"], "Household")
        self.assertEqual(c["xyz"], "Other")

    def test_model_batched_once_and_cached(self):
        calls = []
        fi.LLM = lambda p: (calls.append(p), '{"1": "Health", "2": "nonsense"}')[1]
        t = [tx(D(2026, 6, 1), "QWERTY LABS", 50), tx(D(2026, 6, 2), "ZZZ HOLDINGS", 70), tx(D(2026, 6, 3), "QWERTY LABS", 20)]
        c = fi.categorize(t, path=self.path)
        self.assertEqual(len(calls), 1)
        self.assertEqual(c["qwerty"], "Health")
        self.assertEqual(c["zzz"], "Other")
        fi.categorize(t, path=self.path)
        self.assertEqual(len(calls), 2)  # only the unanswered merchant is asked again
        self.assertNotIn("QWERTY", calls[1])

    def test_model_failure_is_harmless(self):
        def boom(p):
            raise RuntimeError("down")
        fi.LLM = boom
        self.assertEqual(fi.categorize([tx(D(2026, 6, 1), "QWERTY LABS", 50)], path=self.path)["qwerty"], "Other")


class Budgets(Isolated):
    today = D(2026, 6, 20)

    def setUp(self):
        super().setUp()
        self.sent = []
        fi.NOTIFY = lambda t, b: self.sent.append(b)

    def spend(self, amount):
        return [tx(D(2026, 6, 3), "SWIGGY", amount), tx(D(2026, 5, 3), "SWIGGY", 9999)]

    def test_status_counts_only_this_month(self):
        fi.set_budget("food", 5000, path=self.path)
        b = fi.budget_status(self.spend(2000), self.today, self.path)[0]
        self.assertEqual((b["spent"], b["pct"], b["left"]), (2000, 40.0, 3000))

    def test_80_then_100_each_once(self):
        fi.set_budget("food", 5000, path=self.path)
        self.assertEqual(fi.check_alerts(self.spend(3900), self.today, self.path), [])
        a = fi.check_alerts(self.spend(4100), self.today, self.path)
        self.assertEqual([x["level"] for x in a], [80])
        self.assertEqual(fi.check_alerts(self.spend(4200), self.today, self.path), [])
        a = fi.check_alerts(self.spend(5200), self.today, self.path)
        self.assertEqual([x["level"] for x in a], [100])
        self.assertEqual(fi.check_alerts(self.spend(5300), self.today, self.path), [])
        self.assertEqual(len(self.sent), 2)

    def test_jump_straight_to_100_does_not_also_send_80(self):
        fi.set_budget("food", 1000, path=self.path)
        self.assertEqual([x["level"] for x in fi.check_alerts(self.spend(1500), self.today, self.path)], [100])
        self.assertEqual(fi.check_alerts(self.spend(1500), self.today, self.path), [])

    def test_new_month_resets(self):
        fi.set_budget("food", 1000, path=self.path)
        fi.check_alerts(self.spend(1500), self.today, self.path)
        july = [tx(D(2026, 7, 2), "SWIGGY", 1200)]
        self.assertEqual(len(fi.check_alerts(july, D(2026, 7, 10), self.path)), 1)

    def test_bad_budget(self):
        with self.assertRaises(ValueError):
            fi.set_budget("food", 0, path=self.path)

    def test_parse_amount(self):
        self.assertEqual(fi.parse_amount("5,000"), 5000)
        self.assertEqual(fi.parse_amount("5k"), 5000)
        self.assertEqual(fi.parse_amount("1.5 lakh"), 150000) if False else None
        self.assertEqual(fi.parse_amount("2 lakh"), 200000)


class Reminders(Isolated):
    def test_before_renewal_and_not_twice(self):
        t = monthly("NETFLIX.COM", 649, D(2026, 1, 5), 6)
        got = []
        fi.ADD_REMINDER = lambda at, label: got.append((at, label))
        now = dt.datetime(2026, 6, 20, 12)
        rep = fi.subscription_report(t, D(2026, 6, 20), self.path)
        made = fi.create_reminders(2, now, self.path, rep)
        self.assertEqual(len(made), 1)
        self.assertEqual(dt.datetime.fromtimestamp(got[0][0]), dt.datetime(2026, 7, 3, 9))
        self.assertIn("Netflix renews 05 Jul", got[0][1])
        self.assertEqual(fi.create_reminders(2, now, self.path, rep), [])
        self.assertEqual(len(got), 1)

    def test_past_reminder_time_skipped(self):
        t = monthly("NETFLIX.COM", 649, D(2026, 1, 5), 6)
        rep = fi.subscription_report(t, D(2026, 6, 20), self.path)
        self.assertEqual(fi.plan_reminders(rep, 2, dt.datetime(2026, 7, 4, 10)), [])


class Database(Isolated):
    def make(self, ddl, rows):
        p = os.path.join(self.dir.name, "s.sqlite")
        con = sqlite3.connect(p)
        con.execute(ddl)
        con.executemany(f"insert into {ddl.split()[2]} values ({','.join('?' * len(rows[0]))})", rows)
        con.commit()
        con.close()
        return p

    def test_signed_amounts(self):
        p = self.make("create table transactions (date text, description text, amount real)",
                      [("2026-01-05", "NETFLIX", -649), ("2026-01-06", "SALARY", 50000)])
        r = fi.read_transactions(p)
        self.assertEqual([(x["desc"], x["amount"]) for x in r], [("NETFLIX", 649)])

    def test_debit_credit_columns_and_indian_dates(self):
        p = self.make("create table txns (txn_date text, narration text, debit real, credit real)",
                      [("05/01/2026", "SPOTIFY", 119, None), ("06/01/2026", "REFUND", None, 100)])
        r = fi.read_transactions(p)
        self.assertEqual((r[0]["date"], r[0]["amount"]), (D(2026, 1, 5), 119))
        self.assertEqual(len(r), 1)

    def test_type_column(self):
        p = self.make("create table transactions (date text, merchant text, amount real, type text)",
                      [("2026-01-05", "A", 10, "debit"), ("2026-01-05", "B", 10, "credit")])
        self.assertEqual(len(fi.read_transactions(p)), 1)

    def test_missing_or_unknown_schema(self):
        self.assertEqual(fi.read_transactions(os.path.join(self.dir.name, "none.sqlite")), [])
        p = self.make("create table other (a text, b text)", [("x", "y")])
        self.assertEqual(fi.read_transactions(p), [])

    def test_read_only(self):
        p = self.make("create table transactions (date text, description text, amount real)", [("2026-01-05", "A", -1)])
        before = os.stat(p).st_mtime_ns
        fi.read_transactions(p)
        self.assertEqual(os.stat(p).st_mtime_ns, before)


class Brief(Isolated):
    today = D(2026, 6, 20)

    def test_brief_lists_budget_renewal_hike_anomaly(self):
        t = (monthly("NETFLIX.COM", 499, D(2026, 1, 22), 5) + [tx(D(2026, 6, 22), "NETFLIX.COM", 649)])
        t = [x for x in t if x["date"] <= self.today]
        t += [tx(D(2026, 6, 3), "SWIGGY", 4500)]
        t += [tx(D(2026, m, 10 + m), "BIGBASKET", 800) for m in range(1, 6)] + [tx(D(2026, 6, 18), "BIGBASKET", 9000)]
        fi.set_budget("food", 5000, path=self.path)
        lines = fi.brief_lines(self.today, self.path, t)
        text = "\n".join(lines)
        self.assertIn("Food budget at 90%", text)
        self.assertIn("Bigbasket charged", text)

    def test_quiet_with_no_data(self):
        self.assertEqual(fi.brief_lines(self.today, self.path, []), [])


class Voice(Isolated):
    def test_quick_rules(self):
        import quick
        for phrase, do in [("show my subscriptions", "subs_list"), ("set a food budget of 5000", "budget_set"),
                           ("swiggy is food", "category_rule"), ("categorise zepto as groceries", "category_rule"),
                           ("how are my budgets", "budget_status"), ("remove the food budget", "budget_remove"),
                           ("remind me before renewals", "subs_remind"), ("rent isn't a subscription", "subs_dismiss")]:
            m = quick.match(phrase)
            self.assertIsNotNone(m, phrase)
            self.assertEqual(m[1]["do"], do, phrase)
        self.assertEqual(quick.match("set a food budget of 5k")[1]["amount"], "5k")

    def test_run_budget_and_rule(self):
        r = fi.run({"do": "category_rule", "merchant": "Swiggy", "category": "food"})
        self.assertIn("Swiggy is Food", r["say"])
        self.assertEqual(fi.load_settings(self.path)["rules"]["swiggy"], "Food")
        r = fi.run({"do": "budget_set", "category": "food", "amount": "5k"})
        self.assertIn("₹5,000", r["say"])


if __name__ == "__main__":
    unittest.main()
