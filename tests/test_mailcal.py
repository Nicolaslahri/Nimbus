import datetime as dt
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mailcal  # noqa: E402
import quick  # noqa: E402

ICS = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Standup\r\nDTSTART:{s}\r\nDTEND:{e}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


def multistatus(ics: str) -> bytes:
    return ("<?xml version='1.0'?><d:multistatus xmlns:d='DAV:' xmlns:c='urn:ietf:params:xml:ns:caldav'><d:response>"
            f"<d:propstat><d:prop><c:calendar-data><![CDATA[{ics}]]></c:calendar-data></d:prop></d:propstat>"
            "</d:response></d:multistatus>").encode()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        p = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.tmp.name, "APPDATA": self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        mailcal.cancel()


class Storage(Base):
    @unittest.skipIf(sys.platform.startswith("win"), "POSIX modes")
    def test_secret_is_private_and_not_in_config(self):
        mailcal.add_imap_account("me@icloud.com", "app-pass-123")
        sec = mailcal._secret_path("me@icloud.com")
        self.assertEqual(stat.S_IMODE(os.stat(sec).st_mode), 0o600)
        self.assertNotIn("app-pass-123", open(mailcal._conf_path()).read())
        self.assertEqual(mailcal.accounts()["me@icloud.com"]["imap"], "imap.mail.me.com")

    def test_windows_config_dir(self):
        with mock.patch.object(mailcal, "WIN", True), mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\n\AppData\Roaming"}):
            self.assertTrue(mailcal.config_dir().endswith("nimbus"))
            self.assertIn("AppData", mailcal.config_dir())

    def test_unknown_domain_needs_imap(self):
        with self.assertRaises(ValueError):
            mailcal.add_imap_account("me@weird.example", "x")

    def test_not_connected(self):
        with self.assertRaises(mailcal.NotConnected):
            mailcal.pick()


class Calendar(Base):
    def test_caldav_events_and_agenda(self):
        mailcal.add_imap_account("me@fastmail.com", "pw", caldav="https://cal.example/dav/")
        c = mailcal.load_conf()
        c["accounts"]["me@fastmail.com"]["calendar_url"] = "https://cal.example/dav/me/"
        mailcal.save_conf(c)
        now = dt.datetime.now().replace(microsecond=0)
        s, e = now + dt.timedelta(hours=2), now + dt.timedelta(hours=3)
        f = lambda d: d.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        seen = {}

        def fake(method, url, headers=None, data=None, timeout=12):
            seen["auth"], seen["method"] = headers.get("Authorization"), method
            return 207, multistatus(ICS.format(s=f(s), e=f(e)))
        with mock.patch.object(mailcal, "http", fake):
            r = mailcal.whats_next()
        self.assertEqual(seen["method"], "REPORT")
        self.assertTrue(seen["auth"].startswith("Basic "))
        self.assertIn("Standup", r["say"])

    def test_graph_events(self):
        c = mailcal.load_conf()
        c["accounts"]["outlook"] = {"kind": "graph", "user": "outlook", "client_id": "cid"}
        mailcal.save_conf(c)
        mailcal._store_token("outlook", {"access_token": "tok", "refresh_token": "r", "expires_in": 3600})
        now = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)
        body = {"value": [{"subject": "Review", "start": {"dateTime": now.strftime("%Y-%m-%dT%H:%M:%S.0000000")},
                           "end": {"dateTime": (now + dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.0000000")},
                           "isAllDay": False, "location": {"displayName": "Room 4"}}]}
        with mock.patch.object(mailcal, "http", lambda *a, **k: (200, json.dumps(body).encode())):
            evs = mailcal.events(dt.datetime.now(), dt.datetime.now() + dt.timedelta(days=1))
        self.assertEqual(evs[0]["title"], "Review")
        self.assertEqual(evs[0]["where"], "Room 4")

    def test_add_event_waits_for_yes(self):
        mailcal.add_imap_account("me@fastmail.com", "pw", caldav="https://cal.example/dav/")
        c = mailcal.load_conf()
        c["accounts"]["me@fastmail.com"]["calendar_url"] = "https://cal.example/dav/me/"
        mailcal.save_conf(c)
        calls = []
        with mock.patch.object(mailcal, "http", lambda m, u, h=None, d=None, timeout=12: calls.append((m, u)) or (201, b"")):
            r = mailcal.draft_event("Meeting", dt.datetime.now() + dt.timedelta(days=1))
            self.assertEqual(calls, [])  # a draft writes nothing
            self.assertIn("Say yes", r["say"])
            mailcal.confirm()
        self.assertEqual(calls[0][0], "PUT")
        self.assertTrue(calls[0][1].endswith(".ics"))

    def test_ics_escapes_title(self):
        ics = mailcal.make_ics("A, B; C\nD", dt.datetime(2030, 1, 1, 9))
        self.assertIn("SUMMARY:A\\, B\; C\\nD", ics)


class DeviceFlow(Base):
    def test_flow_saves_token_privately(self):
        answers = iter([(200, json.dumps({"device_code": "dc", "user_code": "ABCD", "verification_uri": "https://microsoft.com/devicelogin",
                                          "interval": 1, "expires_in": 60}).encode()),
                        (400, b'{"error":"authorization_pending"}'),
                        (200, b'{"access_token":"A","refresh_token":"R","expires_in":3600}')])
        with mock.patch.object(mailcal, "http", lambda *a, **k: next(answers)):
            f = mailcal.start_device_flow("cid")
            self.assertEqual(f["user_code"], "ABCD")
            n = mailcal.finish_device_flow(f, sleep=lambda s: None)
        self.assertEqual(mailcal.accounts()[n]["kind"], "graph")
        if not sys.platform.startswith("win"):
            self.assertEqual(stat.S_IMODE(os.stat(mailcal._secret_path(n + ".token")).st_mode), 0o600)

    def test_needs_client_id(self):
        with self.assertRaises(mailcal.NotConnected):
            mailcal.start_device_flow()


class FakeIMAP:
    def __init__(self):
        self.criteria = None

    def login(self, u, p): pass
    def select(self, *a, **k): return "OK", [b"1"]
    def search(self, charset, *crit):
        self.criteria = crit
        return "OK", [b"1 2"]

    def fetch(self, i, what):
        if "HEADER" in what:
            return "OK", [(b"1 (FLAGS (\\Seen))", b"From: Priya <priya@x.com>\r\nSubject: Budget\r\nMessage-ID: <m1@x>\r\n\r\n")]
        return "OK", [(b"1", b"Can you send the numbers today?")]

    def logout(self): pass


class Mail(Base):
    def setUp(self):
        super().setUp()
        mailcal.add_imap_account("me@gmail.com", "pw")
        self.box = FakeIMAP()
        for p in (mock.patch.object(mailcal, "imap_connect", lambda h: self.box),):
            p.start()
            self.addCleanup(p.stop)

    def test_search_from(self):
        r = mailcal.mail_from('Pri"ya')
        self.assertEqual(self.box.criteria, ("FROM", '"Priya"'))  # quote stripped: no IMAP injection
        self.assertIn("Budget", r["say"])
        self.assertIn("Can you send", r["say"])

    def test_reply_sends_only_after_confirm(self):
        sent = []

        class S:
            def login(self, u, p): pass
            def send_message(self, m): sent.append(m)
            def quit(self): pass
        with mock.patch.object(mailcal, "smtp_connect", lambda h, p: S()):
            r = mailcal.draft_reply("priya", "yes will do")
            self.assertEqual(sent, [])
            self.assertIn("send it", r["say"].lower())
            mailcal.confirm()
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["To"], "priya@x.com")
            self.assertEqual(sent[0]["Subject"], "Re: Budget")
            self.assertEqual(sent[0]["In-Reply-To"], "<m1@x>")
            self.assertEqual(mailcal.confirm()["say"], "Nothing is waiting for a yes")  # never twice

    def test_cancel_and_expiry(self):
        mailcal.draft_reply("priya", "ok")
        self.assertTrue(mailcal.cancel())
        self.assertIsNone(mailcal.pending())
        mailcal.draft_reply("priya", "ok")
        with mock.patch("mailcal.time.time", return_value=time_far()):
            self.assertIsNone(mailcal.pending())

    def test_unread_flag_found_anywhere(self):
        self.assertTrue(mailcal._seen([(b"1 (BODY[HEADER] {5}", b"x"), b" FLAGS (\\Seen))"]))
        self.assertFalse(mailcal._seen([(b"1 (FLAGS ())", b"x")]))

    def test_smtp_default_port_is_starttls(self):
        ports = []

        class S:
            def login(self, u, p): pass
            def send_message(self, m): pass
            def quit(self): pass
        with mock.patch.object(mailcal, "smtp_connect", lambda h, p: ports.append(p) or S()):
            mailcal.draft_reply("priya", "ok")
            mailcal.confirm()
        self.assertEqual(ports, [587])

    def test_draft_shows_recipient_address(self):
        r = mailcal.draft_reply("priya", "ok")
        self.assertIn("priya@x.com", r["say"])


class CalDavSafety(Base):
    def test_credentials_never_leave_the_configured_host_or_https(self):
        a = {"user": "u", "caldav": "https://caldav.example.com/"}
        with mock.patch.object(mailcal, "http") as h, mock.patch.object(mailcal, "_password", return_value="pw"):
            for bad in ("https://evil.example.org/x", "http://caldav.example.com/x"):
                with self.assertRaises(RuntimeError):
                    mailcal._caldav_req(a, "n", "PROPFIND", bad)
            h.assert_not_called()


def time_far():
    import time
    return time.time() + 10_000


class Rules(Base):
    def test_phrases(self):
        self.assertEqual(quick.match("add meeting tomorrow 5pm")[1]["do"], "add_event")
        self.assertEqual(quick.match("draft a reply to priya saying thanks")[1]["do"], "mail_reply")
        self.assertIsNone(quick.match("send it"))  # nothing waiting: not ours
        mailcal._set_pending("reply", {}, "x")
        self.assertEqual(quick.match("send it")[1]["do"], "confirm_pending")
        self.assertEqual(quick.match("cancel")[1]["do"], "cancel_pending")


if __name__ == "__main__":
    unittest.main()
