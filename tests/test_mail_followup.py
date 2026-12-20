"""Follow-up tracker and snooze: a fake mailbox and a fake clock, no network."""
import datetime as dt
import os
import sqlite3
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mail_followup as mf  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402

NOW = dt.datetime(2026, 12, 16, 10, 30)  # a Wednesday


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += dt.timedelta(**kw)


class FakeBackend(mf.MailBackend):
    def __init__(self):
        self.sent = mf.Message("<sent1@x>", "Invoice 42", "me@x.com", "Rahul Sharma <rahul@acme.com>", NOW, "Please pay.")
        self.inbox = [mf.Message("<in1@x>", "Contract", "Dana <dana@y.com>", "me@x.com", NOW,
                                 "Please sign by 20 December 2026.")]
        self.snoozed, self.drafts, self.replies, self.fail = [], [], [], False

    def latest_sent(self, to_hint=""):
        return self.sent if (not to_hint or to_hint.lower() in self.sent.to.lower()) else None

    def current_message(self):
        return self.inbox[-1] if self.inbox else None

    def replies_since(self, thread_id, since):
        if self.fail:
            raise OSError("offline")
        return [r[1] for r in self.replies if r[0] == thread_id and r[1].date >= since]

    def hide(self, thread_id):
        m = next(m for m in self.inbox if m.thread_id == thread_id)
        self.inbox.remove(m)
        self.snoozed.append(m)

    def restore(self, thread_id):
        m = next(m for m in self.snoozed if m.thread_id == thread_id)
        self.snoozed.remove(m)
        self.inbox.append(m)

    def save_draft(self, to, subject, body, thread_id):
        self.drafts.append((to, subject, body, thread_id))
        return f"<draft{len(self.drafts)}@x>"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: self.svc.close())
        self.be, self.clock, self.notes = FakeBackend(), Clock(), []
        self.svc = mf.FollowupService(self.be, os.path.join(self.tmp.name, "f.db"), self.clock,
                                      lambda t, b: self.notes.append((t, b)))


class Dates(unittest.TestCase):
    def w(self, text):
        return mf.parse_when(text, NOW)

    def test_relative(self):
        self.assertEqual(self.w("in 3 days"), NOW + dt.timedelta(days=3))
        self.assertEqual(self.w("in two hours"), NOW + dt.timedelta(hours=2))
        self.assertEqual(self.w("within a week"), NOW + dt.timedelta(days=7))

    def test_weekday_morning(self):
        self.assertEqual(self.w("until Monday morning"), dt.datetime(2026, 12, 21, 9, 0))
        self.assertEqual(self.w("Wednesday"), dt.datetime(2026, 12, 23, 9, 0))  # same weekday means next week
        self.assertEqual(self.w("friday at 3pm"), dt.datetime(2026, 12, 18, 15, 0))

    def test_named_and_iso(self):
        self.assertEqual(self.w("12 March"), dt.datetime(2027, 3, 12, 9, 0))
        self.assertEqual(self.w("Dec 24th at 5pm"), dt.datetime(2026, 12, 24, 17, 0))
        self.assertEqual(self.w("2026-12-30"), dt.datetime(2026, 12, 30, 9, 0))

    def test_misc(self):
        self.assertEqual(self.w("tomorrow evening"), dt.datetime(2026, 12, 17, 18, 0))
        self.assertEqual(self.w("next week"), dt.datetime(2026, 12, 21, 9, 0))
        self.assertIsNone(self.w("whenever"))

    def test_dates_in_mail(self):
        ds = mf.dates_in_text("Deadline is 20 December 2026. Old: 1 Jan 2020. Also 2027-02-01.", NOW)
        self.assertEqual(ds, [dt.datetime(2026, 12, 20), dt.datetime(2027, 2, 1)])

    def test_mail_date_resurface(self):
        at, day = mf.mail_date_resurface("sign by 20 December", NOW)
        self.assertEqual((at, day), (dt.datetime(2026, 12, 19, 9, 0), dt.datetime(2026, 12, 20)))
        at, _ = mf.mail_date_resurface("sign by 17 December", NOW)  # day before already passed -> morning of
        self.assertEqual(at, dt.datetime(2026, 12, 17, 8, 0))
        self.assertIsNone(mf.mail_date_resurface("no dates here", NOW))


class Words(unittest.TestCase):
    def test_follow(self):
        a = mf.match("remind me if he doesn't reply in 3 days")
        self.assertEqual((a["op"], a["who"], a["when"]), ("track", "", "in 3 days"))
        a = mf.match("Remind me if Rahul hasn't replied by Friday")
        self.assertEqual((a["who"], a["when"]), ("Rahul", "by Friday"))
        self.assertEqual(mf.match("remind me if she doesn't respond")["when"], "")

    def test_snooze(self):
        a = mf.match("snooze this until Monday morning")
        self.assertEqual((a["op"], a["when"], a["from_mail"]), ("snooze", "Monday morning", False))
        self.assertTrue(mf.match("snooze this email until the date in it")["from_mail"])

    def test_others(self):
        self.assertEqual(mf.match("cancel follow up with Rahul")["who"], "Rahul")
        self.assertEqual(mf.match("what follow ups do I have")["op"], "list")

    def test_not_ours(self):
        for t in ("remind me in 5 minutes to stretch", "what time is it", "show me the weather", "stop the music"):
            self.assertIsNone(mf.match(t), t)

    def test_through_quick(self):
        import quick
        got = quick.match("remind me if he doesn't reply in 3 days")
        self.assertEqual(got[1]["do"], "followup")
        self.assertEqual(quick.match("snooze this until Monday morning")[1]["op"], "snooze")
        self.assertEqual(quick.match("remind me in 5 minutes to stretch")[1]["do"], "rem_add")  # the reminders module owns timed reminders


class NudgeRoundTrip(Base):
    def test_no_reply_drafts_nudge_and_never_sends(self):
        r = mf.run_command({"do": "followup", "op": "track", "who": "", "when": "in 3 days"}, self.svc)
        self.assertIn("draft a nudge", r["say"])
        self.clock.advance(days=2)
        self.assertEqual(self.svc.tick(), [])
        self.assertEqual(self.be.drafts, [])
        self.clock.advance(days=1, minutes=1)
        ev = self.svc.tick()
        self.assertEqual([e["kind"] for e in ev], ["nudge"])
        to, subj, body, tid = self.be.drafts[0]
        self.assertEqual((to, subj, tid), ("Rahul Sharma <rahul@acme.com>", "Re: Invoice 42", "<sent1@x>"))
        self.assertIn("Hi Rahul", body)
        self.assertEqual(self.notes[0][0], "No reply yet")
        self.assertEqual(self.svc.tick(), [])  # only once
        self.assertEqual(len(self.be.drafts), 1)

    def test_reply_cancels(self):
        self.svc.track("", "in 3 days")
        self.clock.advance(days=1)
        self.be.replies.append(("<sent1@x>", mf.Message("<r1@x>", "Re: Invoice 42", "rahul@acme.com", "me@x.com", self.clock())))
        ev = self.svc.tick()
        self.assertEqual([e["kind"] for e in ev], ["replied"])
        self.clock.advance(days=5)
        self.assertEqual(self.svc.tick(), [])
        self.assertEqual(self.be.drafts, [])
        self.assertEqual(self.svc.pending()["followups"], [])

    def test_offline_never_nudges(self):
        self.svc.track("", "in 1 day")
        self.clock.advance(days=2)
        self.be.fail = True
        self.assertEqual(self.svc.tick(), [])
        self.assertEqual(self.be.drafts, [])
        self.be.fail = False
        self.assertEqual([e["kind"] for e in self.svc.tick()], ["nudge"])

    def test_default_wait_and_retrack_and_cancel(self):
        a = self.svc.track("", "")
        self.assertEqual(a["deadline"], NOW + dt.timedelta(days=3))
        b = self.svc.track("rahul", "in 5 days")
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(len(self.svc.pending()["followups"]), 1)
        self.assertEqual(len(self.svc.cancel("rahul")), 1)
        self.assertEqual(self.svc.pending()["followups"], [])

    def test_unknown_person_and_bad_time(self):
        with self.assertRaises(ValueError):
            self.svc.track("nobody", "in 3 days")
        with self.assertRaises(ValueError):
            self.svc.track("", "whenever")

    def test_state_survives_restart_and_is_private(self):
        self.svc.track("", "in 3 days")
        again = mf.FollowupService(self.be, self.svc.path, self.clock)
        self.addCleanup(again.close)
        self.assertEqual(len(again.pending()["followups"]), 1)
        if os.name != "nt":
            assert_mode(self, self.svc.path, 0o600)


class SnoozeRoundTrip(Base):
    def test_snooze_returns_with_notification(self):
        r = mf.run_command({"do": "followup", "op": "snooze", "when": "Monday morning"}, self.svc)
        self.assertIn("Snoozed until Mon", r["say"].replace("Monday", "Mon"))
        self.assertEqual((len(self.be.inbox), len(self.be.snoozed)), (0, 1))
        self.clock.t = dt.datetime(2026, 12, 21, 8, 59)
        self.assertEqual(self.svc.tick(), [])
        self.clock.t = dt.datetime(2026, 12, 21, 9, 0)
        ev = self.svc.tick()
        self.assertEqual([e["kind"] for e in ev], ["return"])
        self.assertEqual((len(self.be.inbox), len(self.be.snoozed)), (1, 0))
        self.assertEqual(self.notes[0][0], "Snoozed mail is back")
        self.assertEqual(self.svc.pending()["snoozes"], [])

    def test_date_in_mail_sets_return(self):
        r = self.svc.snooze("", from_mail_date=True)
        self.assertEqual(r["until"], dt.datetime(2026, 12, 19, 9, 0))
        self.assertIn("20 Dec", r["reason"])
        self.clock.t = dt.datetime(2026, 12, 19, 9, 5)
        self.assertEqual([e["kind"] for e in self.svc.tick()], ["return"])

    def test_no_date_in_mail_errors_and_hides_nothing(self):
        self.be.inbox[-1].body = "no dates"
        with self.assertRaises(ValueError):
            self.svc.snooze("", from_mail_date=True)
        self.assertEqual(len(self.be.inbox), 1)

    def test_unsnooze_early(self):
        self.svc.snooze("tomorrow")
        self.assertEqual(len(self.svc.unsnooze()), 1)
        self.assertEqual(len(self.be.inbox), 1)
        self.clock.advance(days=3)
        self.assertEqual(self.svc.tick(), [])

    def test_list_card(self):
        self.svc.snooze("tomorrow")
        self.svc.track("", "in 3 days")
        r = mf.run_command({"do": "followup", "op": "list"}, self.svc)
        self.assertEqual(len(r["card"]["items"]), 2)


class Misc(unittest.TestCase):
    def test_parse_msg(self):
        raw = (b"Message-ID: <a@b>\r\nSubject: Hello\r\nFrom: A <a@b.com>\r\nTo: c@d.com\r\n"
               b"Date: Wed, 16 Dec 2026 10:00:00 +0000\r\nContent-Type: text/plain\r\n\r\nSee you 5 Jan 2027")
        m = mf._parse_msg(raw)
        self.assertEqual((m.thread_id, m.subject), ("<a@b>", "Hello"))
        self.assertIn("5 Jan", m.body)

    def test_search_quote_blocks_injection(self):
        self.assertEqual(mf._q('a" OR ALL "'), '"a OR ALL "')


if __name__ == "__main__":
    unittest.main()
