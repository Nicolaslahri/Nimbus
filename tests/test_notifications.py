import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import notifications as N
import quick

SAMPLE = '''method call time=1700000000.1 sender=:1.50 -> destination=org.freedesktop.Notifications serial=12 path=/org/freedesktop/Notifications; interface=org.freedesktop.Notifications; member=Notify
   string "Signal"
   uint32 0
   string "icon"
   string "Maya"
   string "are you free tonight?
second line"
   array [
   ]
   array [
      dict entry(
         string "urgency"
         variant             byte 1
      )
      dict entry(
         string "category"
         variant             string "im.received"
      )
   ]
   int32 -1
method return time=1700000000.2 sender=:1.9 -> destination=:1.50 serial=3 reply_serial=12
   uint32 7
method call time=1700000001.0 sender=:1.50 -> destination=org.freedesktop.Notifications serial=13 path=/org/freedesktop/Notifications; interface=org.freedesktop.Notifications; member=Notify
   string "System"
   uint32 0
   string ""
   string "Disk almost full"
   string "Only 2 GB left"
   array [
   ]
   array [
      dict entry(
         string "urgency"
         variant             byte 2
      )
   ]
   int32 -1
'''


def tmp_center(**rules):
    d = tempfile.mkdtemp()
    r = N.Rules(os.path.join(d, "rules.json"))
    r.data.update(rules)
    return N.Center(os.path.join(d, "log.json"), r), d


def at(h, m=0):
    return dt.datetime(2026, 12, 19, h, m)


class Parser(unittest.TestCase):
    def test_dbus_blocks(self):
        p, out = N.DbusNotifyParser(), []
        for line in SAMPLE.splitlines():
            n = p.feed(line)
            if n:
                out.append(n)
        n = p.feed("method call x")  # flush not needed, both already emitted
        self.assertEqual([x["app"] for x in out], ["Signal", "System"])
        self.assertEqual(out[0]["summary"], "Maya")
        self.assertIn("second line", out[0]["body"])
        self.assertEqual(out[0]["prio"], 2)
        self.assertEqual(out[1]["prio"], 3)  # urgency byte 2

    def test_ignores_other_calls(self):
        p = N.DbusNotifyParser()
        for line in ["method call time=1 member=GetServerInformation interface=org.freedesktop.Notifications", '   string "x"', "   int32 5"]:
            self.assertIsNone(p.feed(line))


class Ranking(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(N.classify("Firefox", "Your verification code is 123456"), 3)
        self.assertEqual(N.classify("Slack", "Dana", "can you review?"), 2)
        self.assertEqual(N.classify("Spotify", "Now playing"), 0)
        self.assertEqual(N.classify("Calc", "Done"), 1)

    def test_html_stripped(self):
        n = N.make_note("A", "<b>Hi</b>", "x &nbsp; <i>y</i>")
        self.assertEqual(n["summary"], "Hi")


class Rules(unittest.TestCase):
    def test_quiet_hours_wrap_midnight(self):
        r = N.Rules(os.path.join(tempfile.mkdtemp(), "r.json"))
        r.data["quiet"] = {"start": "22:00", "end": "07:00"}
        self.assertTrue(r.in_quiet_hours(at(23)))
        self.assertTrue(r.in_quiet_hours(at(3)))
        self.assertFalse(r.in_quiet_hours(at(12)))

    def test_hold_vip_urgent_mute(self):
        c, _ = tmp_center(quiet={"start": "22:00", "end": "07:00"}, vip_apps=["signal"], mute_apps=["spotify"])
        t = at(23).timestamp()
        chat = N.make_note("Slack", "hi", "there", ts=t)
        vip = N.make_note("Signal", "hi", "there", ts=t + 5)
        bad = N.make_note("Bank", "Payment failed", "", ts=t + 10)
        mute = N.make_note("Spotify", "x", "", ts=t + 15)
        for n in (chat, vip, bad, mute):
            c.add(n, at(23))
        self.assertEqual([n["held"] for n in (chat, vip, bad, mute)], ["quiet hours", "", "", "muted app"])

    def test_rules_file_private(self):
        r = N.Rules(os.path.join(tempfile.mkdtemp(), "r.json"))
        r.save()
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(r.path).st_mode), 0o600)


class Log(unittest.TestCase):
    def test_dedupe_cap_persist_perms(self):
        c, d = tmp_center()
        now = time.time()
        a = N.make_note("A", "s", "b", ts=now)
        self.assertTrue(c.add(a))
        self.assertIsNone(c.add(N.make_note("A", "s", "b", ts=now + 1)))
        old = N.make_note("A", "old", "", ts=now - N.MAX_AGE - 10)
        c.add(old)
        self.assertEqual(len(c.items), 1)  # too old is dropped
        again = N.Center(c.path, c.rules)
        self.assertEqual(len(again.items), 1)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(c.path).st_mode), 0o600)

    def test_capture_off(self):
        c, _ = tmp_center(capture=False)
        self.assertIsNone(c.add(N.make_note("A", "s")))

    def test_tick_digest_after_quiet(self):
        c, _ = tmp_center(quiet={"start": "22:00", "end": "07:00"})
        out = []
        c.tick(lambda e, d: out.append((e, d)), at(23))
        c.add(N.make_note("Slack", "Dana", "ping", ts=at(23, 5).timestamp()), at(23, 5))
        c.tick(lambda e, d: out.append((e, d)), at(23, 30))
        self.assertEqual(out, [])
        c.tick(lambda e, d: out.append((e, d)), at(7, 30))
        self.assertEqual(out[0][0], "card")
        self.assertTrue(out[0][1]["items"])


class Digest(unittest.TestCase):
    def test_orders_by_priority(self):
        now = time.time()
        ns = [N.make_note("Spotify", "Song", "", ts=now - 100), N.make_note("Slack", "Dana", "need you", ts=now - 50),
              N.make_note("Bank", "Payment failed", "", ts=now - 10), N.make_note("Slack", "Dana", "again", ts=now - 5)]
        say, lines = N.digest(ns, now)
        self.assertIn("4 notifications from 3 apps", say)
        self.assertIn("1 urgent", say)
        self.assertTrue(lines[0].startswith("! Bank"))
        self.assertIn("+1 more", next(l for l in lines if "Slack" in l))

    def test_empty(self):
        self.assertEqual(N.digest([])[0], "Nothing missed")


class Adapters(unittest.TestCase):
    def test_picks_by_platform(self):
        self.assertIsInstance(N.pick_listener("linux"), N.DbusListener)
        self.assertIsInstance(N.pick_listener("win32"), N.WindowsListener)
        st = N.pick_listener("darwin").start(lambda n: None)
        self.assertFalse(st["ok"])

    def test_dbus_missing(self):
        st = N.DbusListener(which=lambda x: None).start(lambda n: None)
        self.assertFalse(st["ok"])
        self.assertIn("dbus-monitor", st["why"])

    def test_dbus_stream(self):
        class P:
            stdout = iter(SAMPLE.splitlines(True))
        got = []
        done = threading.Event()
        lst = N.DbusListener(popen=lambda *a, **k: P(), which=lambda x: "/bin/dbus-monitor")
        st = lst.start(lambda n: (got.append(n), len(got) == 2 and done.set()))
        self.assertTrue(st["ok"])
        self.assertTrue(done.wait(2))

    def test_windows_mocked(self):
        calls = [[{"key": 1, "app": "Teams", "summary": "Lee", "body": "hello", "ts": time.time()}],
                 [{"key": 1, "app": "Teams", "summary": "Lee", "body": "hello", "ts": time.time()},
                  {"key": 2, "app": "Mail", "summary": "Invoice", "body": "", "ts": time.time()}]]
        it = iter(calls)
        got = []
        done = threading.Event()
        w = N.WindowsListener(fetch_factory=lambda: (lambda: next(it, [])), interval=0.01)
        st = w.start(lambda n: (got.append(n["app"]), len(got) == 2 and done.set()))
        self.assertTrue(st["ok"])
        self.assertTrue(done.wait(2))
        w.stop()
        self.assertEqual(got, ["Teams", "Mail"])  # key 1 is not repeated

    def test_windows_denied(self):
        def refuse():
            raise RuntimeError("Windows has not allowed notification access")
        st = N.WindowsListener(fetch_factory=refuse).start(lambda n: None)
        self.assertFalse(st["ok"])
        self.assertIn("not allowed", st["why"])

    def test_winrt_missing_is_a_status(self):
        with mock.patch.dict(sys.modules, {"winrt": None, "winrt.windows": None,
                                           "winrt.windows.ui": None, "winrt.windows.ui.notifications": None}):
            with self.assertRaises(RuntimeError):
                N._winrt_fetch()

    def test_start_never_raises(self):
        class Boom(N.Listener):
            def start(self, on_note):
                raise OSError("nope")
        c, _ = tmp_center()
        with mock.patch.object(N, "CENTER", c):
            st = N.start(lambda *a: None, listener=Boom())
        self.assertFalse(st["ok"])

    def test_no_reply_capability(self):
        for name in dir(N):
            self.assertNotRegex(name.lower(), r"^(reply|send|invoke|activate)")


class Words(unittest.TestCase):
    def m(self, text):
        r = quick.match(text)
        return r[1] if r else None

    def test_phrases(self):
        self.assertEqual(self.m("what did I miss")["do"], "notif_missed")
        self.assertEqual(self.m("what did I miss in the last hour")["window"], "hour")
        self.assertEqual(self.m("any notifications")["do"], "notif_missed")
        self.assertEqual(self.m("do not disturb for 2 hours")["secs"], 7200)
        self.assertEqual(self.m("quiet hours 10pm to 7am"), {"do": "notif_quiet", "start": "22:00", "end": "07:00"})
        self.assertEqual(self.m("mute notifications from Discord")["app"], "Discord")
        self.assertEqual(self.m("clear notifications")["confirm"], False)
        self.assertEqual(self.m("yes, clear notifications")["confirm"], True)

    def test_existing_dnd_unchanged(self):
        self.assertEqual(self.m("do not disturb on"), {"do": "dnd", "on": True})
        self.assertEqual(self.m("turn off notifications"), {"do": "dnd", "on": False})
        self.assertEqual(self.m("silence notifications"), {"do": "dnd", "on": True})

    def test_run_flow_and_delete_confirmation(self):
        c, _ = tmp_center()
        now = time.time()
        c.add(N.make_note("Slack", "Dana", "ping", ts=now))
        c.status = {"source": "dbus", "ok": True, "why": ""}
        d = dt.datetime.now()
        r = N.run({"do": "notif_missed", "window": ""}, c=c, now=d)
        self.assertIn("1 notification", r["say"])
        self.assertEqual(c.unseen(), [])
        r = N.run({"do": "notif_missed", "window": ""}, c=c, now=d)
        self.assertEqual(r["say"], "Nothing missed")
        # delete asks first
        r = N.run({"do": "notif_clear", "confirm": True}, c=c, now=d)
        self.assertEqual(r["card"]["title"], "Not cleared")
        self.assertEqual(len(c.items), 1)
        N.run({"do": "notif_clear", "confirm": False}, c=c, now=d)
        self.assertEqual(len(c.items), 1)
        r = N.run({"do": "notif_clear", "confirm": True}, c=c, now=d)
        self.assertEqual(c.items, [])

    def test_unavailable_is_explained(self):
        c, _ = tmp_center()
        c.status = {"source": "macos", "ok": False, "why": "macOS has no public way"}
        r = N.run({"do": "notif_missed", "window": ""}, c=c)
        self.assertIn("macOS", r["card"]["text"])

    def test_mute_and_dnd_persist(self):
        c, _ = tmp_center()
        N.run({"do": "notif_mute", "app": "Discord", "on": True}, c=c)
        N.run({"do": "notif_dnd", "secs": 3600}, c=c, now=at(12))
        again = N.Rules(c.rules.path)
        self.assertEqual(again.data["mute_apps"], ["discord"])
        self.assertTrue(again.data["dnd_until"] > 0)

    def test_quick_run_dispatch(self):
        c, _ = tmp_center()
        out = []
        with mock.patch.object(N, "CENTER", c):
            quick.run({"do": "notif_status"}, lambda e, d: out.append(e))
        self.assertIn("card", out)


if __name__ == "__main__":
    unittest.main()


class Regressions(unittest.TestCase):
    def test_device_commands_are_not_hijacked(self):
        import quick
        self.assertEqual(quick.match("unmute the mic")[1]["do"], "mic")
        for phrase in ("unmute sound", "unmute my speakers", "what happened", "miss", "always allow", "mute spotify"):
            m = quick.match(phrase)
            self.assertFalse(m and m[1]["do"].startswith("notif_"), phrase)

    def test_notification_phrases_still_work(self):
        import quick
        for phrase, do in (("what did i miss", "notif_missed"), ("did i miss anything", "notif_missed"),
                           ("unmute discord notifications", "notif_mute"), ("always allow signal notifications", "notif_vip"),
                           ("what happened while i was away", "notif_missed")):
            self.assertEqual(quick.match(phrase)[1]["do"], do, phrase)

    def test_verification_codes_are_not_logged(self):
        n = N.make_note("Messages", "Your verification code is 482913")
        self.assertNotIn("482913", n["summary"])
        n = N.make_note("Bank", "Security code", "Use 123-456 to sign in")
        self.assertNotIn("123", n["body"])
        self.assertEqual(N.make_note("Chat", "Lunch at 12345 Main St?")["summary"], "Lunch at 12345 Main St?")
        self.assertEqual(N.make_note("Messages", "Your verification code is 482913")["prio"], 3)  # still urgent
