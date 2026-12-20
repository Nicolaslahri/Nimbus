import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

import reminders as R

NOW = dt.datetime(2026, 12, 16, 14, 0)  # a Wednesday, 2 pm


def spec(text, now=NOW):
    return R.parse(text, now)


def at(s):
    return dt.datetime.fromtimestamp(s["trigger"]["at"])


class Parse(unittest.TestCase):
    def test_in_duration(self):
        s = spec("remind me in 20 minutes to check the oven")
        self.assertEqual(s["text"], "Check the oven")
        self.assertEqual(at(s), NOW + dt.timedelta(minutes=20))
        self.assertEqual(at(spec("remind me to stretch in half an hour")), NOW + dt.timedelta(minutes=30))
        self.assertEqual(at(spec("remind me in 1 hour and 30 minutes to leave")), NOW + dt.timedelta(minutes=90))

    def test_at_clock(self):
        self.assertEqual(at(spec("remind me at 6pm to call mum")), dt.datetime(2026, 12, 16, 18, 0))
        self.assertEqual(at(spec("remind me to call mum at 6")), dt.datetime(2026, 12, 16, 18, 0))
        self.assertEqual(at(spec("remind me at 9 to stretch")), dt.datetime(2026, 12, 16, 21, 0))
        self.assertEqual(at(spec("remind me at 1pm to eat")), dt.datetime(2026, 12, 17, 13, 0))

    def test_tomorrow_and_days(self):
        self.assertEqual(at(spec("remind me tomorrow at 9 to send the invoice")), dt.datetime(2026, 12, 17, 9, 0))
        self.assertEqual(at(spec("remind me tomorrow to water the plants")), dt.datetime(2026, 12, 17, 9, 0))
        self.assertEqual(at(spec("remind me on friday at 3pm to book flights")), dt.datetime(2026, 12, 18, 15, 0))
        self.assertEqual(at(spec("remind me next monday to pay rent")), dt.datetime(2026, 12, 21, 9, 0))
        self.assertEqual(at(spec("remind me tonight to take the bins out")), dt.datetime(2026, 12, 16, 20, 0))

    def test_recurring(self):
        s = spec("remind me every weekday at 9 to check email")
        self.assertEqual(s["text"], "Check email")
        rep = s["trigger"]["rep"]
        self.assertEqual((rep["days"], rep["h"], rep["m"]), ([0, 1, 2, 3, 4], 9, 0))
        self.assertEqual(at(s), dt.datetime(2026, 12, 17, 9, 0))
        s = spec("every weekday at 9 remind me to check email")
        self.assertIsNone(s)  # must start with the verb; the daemon's LLM path takes odd orders
        s = spec("remind me to stand up every 2 hours")
        self.assertEqual(s["trigger"]["rep"], {"kind": "interval", "secs": 7200})
        s = spec("remind me every monday and thursday at 8:30am to do the report")
        self.assertEqual(s["trigger"]["rep"]["days"], [0, 3])
        self.assertEqual(spec("remind me daily at 7pm to journal")["trigger"]["rep"]["h"], 19)
        self.assertEqual(spec("remind me to run every saturday")["trigger"]["rep"]["days"], [5])

    def test_app_trigger(self):
        s = spec("remind me when I open Spotify to turn the volume down")
        self.assertEqual(s["trigger"], {"type": "app", "app": "Spotify", "every": False})
        self.assertEqual(s["text"], "Turn the volume down")
        s = spec("remind me to commit my work when I open Discord")
        self.assertEqual((s["trigger"]["app"], s["text"]), ("Discord", "Commit my work"))
        s = spec("remind me every time I open Photoshop to save often")
        self.assertTrue(s["trigger"]["every"])
        self.assertEqual(s["trigger"]["app"], "Photoshop")

    def test_alarm(self):
        s = spec("set an alarm for 7am")
        self.assertTrue(s["alarm"])
        self.assertEqual(at(s), dt.datetime(2026, 12, 17, 7, 0))
        self.assertEqual(spec("wake me up at 6:30 am")["text"], "Alarm")

    def test_not_a_reminder(self):
        self.assertIsNone(spec("what time is it"))
        self.assertIsNone(spec("play some music"))
        self.assertIsNone(spec("remind me"))

    def test_commands(self):
        pc = R.parse_command
        self.assertEqual(pc("snooze"), {"do": "rem_snooze", "secs": None})
        self.assertEqual(pc("snooze for 15 minutes")["secs"], 900)
        self.assertEqual(pc("remind me again in 5 minutes")["secs"], 300)
        self.assertEqual(pc("list my reminders"), {"do": "rem_list"})
        self.assertEqual(pc("what are my reminders"), {"do": "rem_list"})
        self.assertEqual(pc("cancel all reminders"), {"do": "rem_cancel", "which": "", "all": True})
        self.assertEqual(pc("cancel the reminder about the oven")["which"], "the oven")
        self.assertEqual(pc("remind me in 5 minutes to x")["do"], "rem_add")
        self.assertIsNone(pc("cancel the timer"))
        self.assertIsNone(pc("set a timer for 5 minutes"))


class Recurrence(unittest.TestCase):
    def test_next(self):
        rep = {"kind": "days", "days": [0, 1, 2, 3, 4], "h": 9, "m": 0}
        fri = dt.datetime(2026, 12, 18, 9, 0)
        self.assertEqual(R.next_recurrence(rep, fri), dt.datetime(2026, 12, 21, 9, 0))  # skips the weekend
        self.assertEqual(R.next_recurrence(rep, dt.datetime(2026, 12, 18, 8, 0)), fri)
        self.assertEqual(R.describe_rep(rep), "every weekday at 09:00")


class Engine(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "reminders.json")
        self.t = NOW.timestamp()
        self.rem = self.make()

    def make(self):
        r = R.Reminders(self.path)
        r.clock = lambda: self.t
        self.events, self.toasts = [], []
        r.emit = lambda ev, d: self.events.append((ev, d))
        r.notify = lambda title, body="": self.toasts.append((title, body))
        return r

    def test_fires_once_and_persists(self):
        r = self.rem.add(spec("remind me in 5 minutes to stretch"))
        self.assertEqual(os.stat(self.path).st_mode & 0o077, 0 if os.name != "nt" else os.stat(self.path).st_mode & 0o077)
        self.assertEqual(self.rem.tick(front=None), [])
        self.t += 301
        self.assertEqual([x["id"] for x in self.rem.tick(front=None)], [r["id"]])
        self.assertEqual(self.rem.tick(front=None), [])
        self.assertEqual(self.toasts, [("Reminder", "Stretch")])
        ring = [d for ev, d in self.events if ev == "card"][0]
        self.assertEqual((ring["type"], ring["id"], ring["snooze"]), ("ring", r["id"], True))

    def test_survives_restart(self):
        self.rem.add(spec("remind me in 5 minutes to stretch"))
        self.rem.add(spec("remind me every weekday at 9 to check email"))
        again = self.make()
        self.assertEqual(len(again.active()), 2)

    def test_missed_while_off(self):
        self.rem.add(spec("remind me in 5 minutes to stretch"))
        self.t += 3600
        again = self.make()
        with mock.patch("threading.Thread"):
            again.start()
        self.assertEqual(len(self.toasts), 1)
        self.assertIn("late by 55 min", self.toasts[0][1])
        self.assertEqual(again.active(), [])

    def test_recurring_advances(self):
        self.rem.add(spec("remind me every weekday at 9 to check email"))
        self.t = dt.datetime(2026, 12, 17, 9, 0, 1).timestamp()
        self.assertEqual(len(self.rem.tick(front=None)), 1)
        nxt = dt.datetime.fromtimestamp(self.rem.active()[0]["trigger"]["at"])
        self.assertEqual(nxt, dt.datetime(2026, 12, 18, 9, 0))

    def test_app_trigger_needs_a_transition(self):
        self.rem.add(spec("remind me when I open Spotify to turn it down"))
        self.assertEqual(self.rem.tick(front="spotify Spotify Premium"), [])  # already open: no fire
        self.assertEqual(self.rem.tick(front="kitty ~"), [])
        self.t += 5
        fired = self.rem.tick(front="spotify Spotify Premium")
        self.assertEqual(len(fired), 1)
        self.assertEqual(self.rem.active(), [])  # one-shot
        self.assertEqual(self.toasts[-1], ("Reminder", "Turn it down"))

    def test_app_every_time_and_cooldown(self):
        self.rem.add(spec("remind me every time I open Photoshop to save often"))
        self.rem.tick(front="kitty")
        self.assertEqual(len(self.rem.tick(front="Photoshop")), 1)
        self.rem.tick(front="kitty")
        self.assertEqual(self.rem.tick(front="Photoshop"), [])  # within the cooldown
        self.t += 60
        self.rem.tick(front="kitty")
        self.assertEqual(len(self.rem.tick(front="Photoshop")), 1)
        self.assertEqual(len(self.rem.active()), 1)

    def test_unknown_front_window_stays_quiet(self):
        self.rem.add(spec("remind me when I open Spotify to x"))
        self.rem.tick(front=None)
        self.assertEqual(self.rem.tick(front=None), [])

    def test_snooze_one_shot_and_recurring(self):
        r = self.rem.add(spec("remind me in 1 minute to stretch"))
        self.t += 61
        self.rem.tick(front=None)
        s = self.rem.snooze(600)
        self.assertEqual(s["id"], r["id"])
        self.assertEqual(s["trigger"]["at"], self.t + 600)
        self.t += 601
        self.assertEqual(len(self.rem.tick(front=None)), 1)
        rec = self.rem.add(spec("remind me every day at 9 to journal"))
        self.t = dt.datetime(2026, 12, 17, 9, 0, 1).timestamp()
        self.rem.tick(front=None)
        clone = self.rem.snooze(None)  # default 10 min, original keeps repeating
        self.assertNotEqual(clone["id"], rec["id"])
        self.assertEqual(clone["trigger"]["at"], self.t + R.DEFAULT_SNOOZE)
        self.assertEqual(len([x for x in self.rem.active() if x["text"] == "Journal"]), 2)

    def test_snooze_nothing(self):
        self.assertIsNone(self.rem.snooze())

    def test_cancel(self):
        self.rem.add(spec("remind me in 5 minutes to check the oven"))
        self.rem.add(spec("remind me in 9 minutes to call mum"))
        self.assertEqual(len(self.rem.cancel("oven")), 1)
        self.assertEqual(self.rem.active()[0]["text"], "Call mum")
        self.assertEqual(len(self.rem.cancel(all_=True)), 1)

    def test_corrupt_file(self):
        open(self.path, "w").write("{nope")
        self.assertEqual(self.make().active(), [])


class Adapters(unittest.TestCase):
    def test_app_match(self):
        self.assertTrue(R.app_matches("Spotify", "spotify Spotify Premium"))
        self.assertTrue(R.app_matches("VS Code", "Code main.py - Visual Studio Code"))
        self.assertTrue(R.app_matches("chrome", "chrome-exe Google Chrome"))
        self.assertFalse(R.app_matches("Spotify", "kitty"))
        self.assertFalse(R.app_matches("Spotify", None))

    def test_foreground_windows(self):
        fake_winsys = mock.Mock(top_window=lambda: 42, window_exe=lambda h: r"C:\Apps\Spotify.exe")
        fake_desktop = mock.Mock(list_windows=lambda: [{"address": "42", "class": "Chrome_WidgetWin_1", "title": "Spotify Free"}])
        with mock.patch.object(R, "WIN", True), mock.patch.dict("sys.modules", {"winsys": fake_winsys, "desktop": fake_desktop}):
            self.assertTrue(R.app_matches("spotify", R.foreground_app()))

    def test_foreground_linux_skips_own_bar(self):
        ws = [{"class": "quickshell", "title": "", "recent": 0}, {"class": "spotify", "title": "Spotify", "recent": 1}]
        fake_desktop = mock.Mock(list_windows=lambda: ws)
        with mock.patch.object(R, "WIN", False), mock.patch.object(R, "MAC", False), mock.patch.dict("sys.modules", {"desktop": fake_desktop}):
            self.assertEqual(R.foreground_app(), "spotify Spotify")

    def test_foreground_mac_and_failure(self):
        with mock.patch.object(R, "WIN", False), mock.patch.object(R, "MAC", True), \
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="Spotify\n")):
            self.assertEqual(R.foreground_app(), "Spotify")
        with mock.patch.object(R, "WIN", False), mock.patch.object(R, "MAC", False), \
                mock.patch.dict("sys.modules", {"desktop": mock.Mock(list_windows=mock.Mock(side_effect=OSError))}):
            self.assertIsNone(R.foreground_app())

    def test_notify_per_os(self):
        fake = mock.Mock()
        with mock.patch.object(R, "WIN", True), mock.patch.dict("sys.modules", {"winsys": fake}):
            R.notify_os("Reminder", "x")
        fake.toast.assert_called_once_with("Reminder", "x")
        with mock.patch.object(R, "WIN", False), mock.patch.object(R, "MAC", True), mock.patch("subprocess.Popen") as p:
            R.notify_os("Reminder", 'say "hi"')
        self.assertEqual(p.call_args[0][0][0], "osascript")
        with mock.patch.object(R, "WIN", False), mock.patch.object(R, "MAC", False), \
                mock.patch("shutil.which", return_value="/usr/bin/notify-send"), mock.patch("subprocess.Popen") as p:
            R.notify_os("Reminder", "x")
        self.assertEqual(p.call_args[0][0][0], "notify-send")


class QuickHook(unittest.TestCase):
    def test_match_and_run(self):
        import quick
        tmp = tempfile.mkdtemp()
        with mock.patch.object(quick, "REMINDERS", R.Reminders(os.path.join(tmp, "r.json"))):
            m = quick.match("remind me every weekday at 9 to check email")
            self.assertEqual(m[0], "Reminder")
            out = []
            say = quick.run(m[1], lambda ev, d: out.append((ev, d)))
            self.assertIn("weekday", say)
            self.assertEqual(out[0][1]["type"], "reminder")
            lst = quick.run(quick.match("list my reminders")[1], lambda *a: None)
            self.assertIn("Check email", lst)
            quick.run(quick.match("cancel all reminders")[1], lambda *a: None)
            self.assertEqual(quick.run(quick.match("what are my reminders")[1], lambda *a: None), "No reminders set")
        self.assertEqual(quick.match("set a timer for 5 minutes")[0], "Timer")




class ReviewFixes(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 19, 14, 30)

    def test_bare_number_snooze_is_minutes(self):
        self.assertEqual(R.parse_command("remind me again in 5", self.NOW), {"do": "rem_snooze", "secs": 300.0})

    def test_every_hour_without_number(self):
        spec = R.parse_command("remind me to stand up every hour", self.NOW)["spec"]
        self.assertEqual(spec["trigger"]["rep"], {"kind": "interval", "secs": 3600.0})
        self.assertEqual(spec["text"], "Stand up")

    def test_unsupported_dates_are_refused_not_dropped(self):
        for s in ("remind me to call John at 5 on the 3rd", "remind me on 25 december to x", "remind me every other day at 9"):
            self.assertIsNone(R.parse_command(s, self.NOW), s)

    def test_plural_cancel_means_all(self):
        self.assertTrue(R.parse_command("delete my alarms", self.NOW)["all"])
        self.assertFalse(R.parse_command("cancel the reminder about the oven", self.NOW)["all"])

    def test_short_app_names_need_a_whole_word(self):
        self.assertTrue(R.app_matches("code", "Code main.py - Visual Studio Code"))
        self.assertFalse(R.app_matches("code", "firefox Passcode manager"))
        self.assertFalse(R.app_matches("word", "firefox Keyword planner"))
        self.assertTrue(R.app_matches("spotify", "spotify Spotify Premium"))


if __name__ == "__main__":
    unittest.main()
