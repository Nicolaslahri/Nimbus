import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import os
import stat
import tempfile
import unittest
from unittest import mock

import inbox
import quick
from tests.winpaths import assert_mode  # noqa: E402

NOW = dt.datetime(2026, 12, 21, 10, 0)


def msg(uid, name, addr, subject, body, hours=0, **kw):
    return inbox.Msg(uid=str(uid), sender_name=name, sender_addr=addr, subject=subject, body=body,
                     date=NOW - dt.timedelta(hours=hours), message_id=f"<m{uid}@x>", **kw)


SENT = [
    "Hey Sam,\n\nThursday works for me! Can't wait.\n\nCheers,\nNick\n\nOn Mon, Sam wrote:\n> old text",
    "Hey Priya,\n\nSounds good, I'll send it over!\n\nCheers,\nNick",
    "Hey Tom,\n\nThanks, that's great!\n\nCheers,\nNick",
]


class Fake(inbox.Backend):
    me = "nick@example.com"

    def __init__(self, msgs=None):
        self.msgs = msgs if msgs is not None else [
            msg(1, "Priya Shah", "priya@acme.com", "Invoice for November", "Hi Nick,\n\nCould you send me the invoice by Friday? Thanks.", 3),
            msg(2, "Shop", "no-reply@shop.com", "Your receipt from Shop", "Thanks for your purchase. Order #123 total $20.", 5),
            msg(3, "Weekly Digest", "news@digest.io", "This week in design", "Top stories.", 6, bulk=True),
            msg(4, "Sam Lee", "sam@lee.com", "Lunch on Thursday?", "Want to grab lunch on Thursday at 1pm? Let me know.", 2),
            msg(5, "Sam Lee", "sam@lee.com", "Re: Lunch on Thursday?", "Also, please bring the slides.", 1, references="<m4@x>"),
            msg(6, "Bot", "alerts@ci.io", "Build passed", "All green, nothing to do here today.", 4),
        ]
        self.log, self.drafts, self.sent_calls = [], [], 0

    def unread(self, limit): return self.msgs[:limit]
    def archive(self, uids): self.log.append(("archive", uids))
    def star(self, uids): self.log.append(("star", uids))
    def sent_bodies(self, n): return SENT
    def save_draft(self, d):
        self.drafts.append(d)
        return "Drafts"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(inbox, "CONFIG_DIR", self.tmp.name)
        p.start()
        self.addCleanup(p.stop)
        self.be = Fake()
        f = mock.patch.object(inbox, "backend_factory", lambda: self.be)
        f.start()
        self.addCleanup(f.stop)
        self.addCleanup(inbox.end)
        self.notes, self.urls = [], []
        self.ctx = {"add_note": self.notes.append, "open_url": self.urls.append}

    def say(self, text):
        return inbox.handle(text, self.ctx)


class Tags(unittest.TestCase):
    def test_tags(self):
        be = Fake()
        tags = {m.uid: inbox.tag_of(m) for m in be.msgs}
        self.assertEqual(tags["1"], "needs-reply")
        self.assertEqual(tags["2"], "receipt")
        self.assertEqual(tags["3"], "newsletter")
        self.assertEqual(tags["6"], "FYI")

    def test_threads_group_and_summary(self):
        ths = inbox.group_threads(Fake().msgs)
        self.assertEqual(len(ths), 5)  # the two Sam messages are one thread
        sam = next(t for t in ths if t.who == "Sam Lee")
        self.assertEqual(len(sam.msgs), 2)
        self.assertEqual(sam.summary, "Also, please bring the slides.")
        self.assertEqual(ths[0].tag, "needs-reply")  # needs-reply first
        pri = next(t for t in ths if t.who == "Priya Shah")
        self.assertEqual(pri.summary, "Could you send me the invoice by Friday?")


class Triage(Base):
    def test_loop(self):
        r = self.say("go through my inbox")
        self.assertIn("5 threads", r["say"])
        self.assertTrue(inbox.active())
        self.assertEqual(r["card"]["type"], "notes")
        first = r["say"]
        r = self.say("next")
        self.assertNotEqual(r["say"], first)
        r = self.say("archive")
        self.assertTrue(r["say"].startswith("Archived."))
        self.assertEqual(self.be.log[-1][0], "archive")
        r = self.say("star it")
        self.assertEqual(self.be.log[-1][0], "star")
        r = self.say("snooze until tomorrow")
        self.assertIn("Snoozed", r["say"])
        r = self.say("next")
        self.assertTrue(r["say"].startswith("Inbox done") or "of 5" in r["say"])
        self.say("stop")
        self.assertFalse(inbox.active())

    def test_snooze_hides_thread_next_time(self):
        self.say("go through my inbox")
        self.say("snooze")
        inbox.end()
        r = self.say("triage my inbox")
        self.assertIn("4 threads", r["say"])
        mode = stat.S_IMODE(os.stat(os.path.join(self.tmp.name, "inbox-snooze.json")).st_mode)
        if os.name != "nt":
            self.assertEqual(mode, 0o600)

    def test_empty_and_inactive(self):
        self.be.msgs = []
        self.assertEqual(self.say("go through my inbox")["say"], "No unread mail")
        self.assertFalse(inbox.handles("next"))

    def test_session_times_out(self):
        self.say("go through my inbox")
        inbox._session.last_used -= inbox.IDLE_SECS + 5
        self.assertFalse(inbox.active())
        self.assertIsNone(quick.match("next"))

    def test_quick_routing_only_while_active(self):
        self.assertEqual(quick.match("go through my inbox")[1]["do"], "inbox")
        self.assertNotEqual((quick.match("next") or ("", {}))[1].get("do"), "inbox")
        self.say("go through my inbox")
        self.assertEqual(quick.match("next")[1]["do"], "inbox")
        self.assertEqual(quick.match("Reply: Thursday works")[1]["do"], "inbox")
        out = []
        quick.run(quick.match("archive")[1], lambda k, v: out.append((k, v)))
        self.assertEqual(self.be.log[-1][0], "archive")
        self.assertEqual(out[0][0], "card")

    def test_not_set_up_is_a_card_not_a_crash(self):
        def boom():
            raise inbox.integrations.NotSetUp("mail")
        out = []
        with mock.patch.object(inbox, "backend_factory", boom):
            quick.run({"do": "inbox", "text": "go through my inbox"}, lambda k, v: out.append((k, v)))
        self.assertIn("setup", out[0][1]["title"].lower())


class Replies(Base):
    def go_to(self, who):
        self.say("go through my inbox")
        for _ in range(6):
            if inbox._session.cur.who == who:
                return
            self.say("next")
        self.fail("thread not found")

    def test_reply_in_user_style_and_draft_only(self):
        self.go_to("Priya Shah")
        r = self.say("Reply: Thursday works, ask for invoice")
        body = inbox._session.draft.body
        self.assertTrue(body.startswith("Hey Priya,"), body)
        self.assertIn("Thursday works for me", body)
        self.assertIn("Could you send over the invoice?", body)
        self.assertTrue(body.rstrip().endswith("Cheers,\nNick"), body)
        self.assertEqual(inbox._session.draft.subject, "Re: Invoice for November")
        self.assertEqual(inbox._session.draft.to, "priya@acme.com")
        self.assertEqual(len(self.be.drafts), 1)  # saved at once, no 'say save' step
        self.assertIn("not sent", r["say"])
        r = self.say("save it")  # "looks good": just moves on, no second copy
        self.assertEqual(len(self.be.drafts), 1)
        self.assertEqual(self.be.drafts[0].in_reply_to, "<m1@x>")

    def test_tone_presets(self):
        self.go_to("Priya Shah")
        self.say("reply: Thursday works, say I can't do Friday")
        self.say("make it formal")
        b = inbox._session.draft.body
        self.assertTrue(b.startswith("Dear Priya,"), b)
        self.assertIn("cannot", b)
        self.assertIn("Best regards,", b)
        self.say("brief")  # bare tone words are not commands
        self.say("make it friendly")
        self.assertIn("Cheers", inbox._session.draft.body)
        self.say("discard")
        self.assertIsNone(inbox._session.draft)

    def test_no_send_capability(self):
        import inspect
        src = inspect.getsource(inbox)
        self.assertNotIn("smtplib", src)
        self.assertFalse(hasattr(inbox.Backend, "send"))
        self.assertFalse(hasattr(inbox.ImapBackend, "send"))

    def test_profile_cached_0600(self):
        self.go_to("Priya Shah")
        self.say("reply: ok")
        path = os.path.join(self.tmp.name, "inbox-style.json")
        self.assertTrue(os.path.exists(path))
        if os.name != "nt":
            assert_mode(self, path, 0o600)
        text = open(path).read()  # noqa
        self.assertNotIn("old text", text)  # profile has numbers and sign-off words, not mail
        with mock.patch.object(self.be, "sent_bodies", side_effect=AssertionError("cache not used")):
            p = inbox.load_profile(self.be)
        self.assertEqual(p["greeting"], "hey")
        self.assertEqual(p["signoff"], "Cheers,")
        self.assertEqual(p["signature"], "Nick")

    def test_profile_numbers(self):
        p = inbox.build_profile(SENT)
        self.assertEqual(p["samples"], 3)
        self.assertGreater(p["exclaim"], 0.2)
        self.assertEqual(inbox.build_profile([])["samples"], 0)

    def test_default_style_without_sent_mail(self):
        be = Fake()
        be.sent_bodies = lambda n: []
        self.be = be
        self.go_to("Priya Shah")
        self.say("reply: sounds good")
        self.assertIn("Sounds good to me", inbox._session.draft.body)

    def test_clauses(self):
        f = inbox.clause_to_sentence
        self.assertEqual(f("ask if they can do friday"), "Could you let me know if they can do friday?".replace("they can do friday", "they can do Friday"))
        self.assertEqual(f("decline"), "Thanks for thinking of me, but I'll have to pass on this.")
        self.assertEqual(f("tell them I'll be late"), "I'll be late.")


class Actions(Base):
    def test_todo_and_event_need_yes(self):
        self.say("go through my inbox")
        while inbox._session.cur.who != "Sam Lee":
            self.say("next")
        r = self.say("what do I need to do from this email")
        self.assertIn("Say yes", r["say"])
        self.assertEqual((self.notes, self.urls), ([], []))  # nothing created before the yes
        self.say("yes")
        self.assertTrue(any("slides" in n.lower() for n in self.notes), self.notes)
        self.assertEqual(len(self.urls), 1)
        self.assertIn("calendar.google.com", self.urls[0])

    def test_no_cancels(self):
        self.say("go through my inbox")
        self.say("what do I need to do from this email")
        self.say("no")
        self.say("yes")
        self.assertEqual(self.notes, [])

    def test_find_when(self):
        today = dt.date(2026, 12, 21)  # a Monday
        self.assertEqual(inbox.find_when("lunch on Thursday at 1pm", today), (dt.date(2026, 12, 24), (13, 0)))
        self.assertEqual(inbox.find_when("due 5 Jan", today)[0], dt.date(2027, 1, 5))
        self.assertEqual(inbox.find_when("tomorrow 14:30", today), (dt.date(2026, 12, 22), (14, 30)))
        until, _ = inbox.snooze_until("snooze for 3 hours", NOW)
        self.assertEqual(until, NOW + dt.timedelta(hours=3))


class ImapParse(unittest.TestCase):
    def test_parse(self):
        raw = (b"From: =?utf-8?q?Priya_Shah?= <Priya@Acme.com>\r\nTo: nick@example.com\r\nSubject: Hi\r\nDate: Mon, 21 Dec 2026 09:00:00 +0000\r\n"
               b"List-Unsubscribe: <mailto:x@y.z>\r\nMessage-ID: <a@b>\r\n\r\nHello there, please reply.\r\n")
        m = inbox.parse_message("7", raw)
        self.assertEqual((m.sender_name, m.sender_addr, m.bulk, m.uid), ("Priya Shah", "priya@acme.com", True, "7"))
        self.assertIn("please reply", m.body)


if __name__ == "__main__":
    unittest.main()
