import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import unittest
from unittest import mock

import brief
import quick


class Parse(unittest.TestCase):
    def test_clock(self):
        self.assertEqual(brief.parse_clock("8am"), "08:00")
        self.assertEqual(brief.parse_clock("7:30 pm"), "19:30")
        self.assertEqual(brief.parse_clock("12am"), "00:00")
        self.assertEqual(brief.parse_clock("noon"), "12:00")
        self.assertEqual(brief.parse_clock("25:00"), "")
        self.assertEqual(brief.parse_clock("soon"), "")

    def test_voice_rules(self):
        m = lambda t: quick.match(t)
        for t in ("what's my day", "daily brief", "morning brief", "brief me", "how's my day looking"):
            self.assertEqual((m(t) or (0, {}))[1].get("act"), "show", t)
        self.assertEqual(m("set my daily brief for 8am")[1], {"do": "brief", "act": "set_time", "at": "8am"})
        self.assertEqual(m("turn off my daily brief")[1]["act"], "off")
        self.assertEqual(m("read my daily brief aloud")[1]["act"], "speak_on")
        self.assertEqual(m("stop reading my daily brief")[1]["act"], "speak_off")
        # existing commands are untouched
        self.assertEqual(m("what's on my calendar")[1]["do"], "agenda")
        self.assertEqual(m("what's the weather")[1]["do"], "weather")


class Due(unittest.TestCase):
    n = dt.datetime(2026, 12, 19, 8, 5)

    def test_due(self):
        self.assertTrue(brief.due(self.n, "08:00", ""))
        self.assertFalse(brief.due(self.n, "08:10", ""))  # not yet
        self.assertFalse(brief.due(self.n, "08:00", "2026-12-19"))  # already shown today
        self.assertFalse(brief.due(self.n, "", ""))  # off
        self.assertFalse(brief.due(self.n.replace(hour=13), "08:00", ""))  # too late to catch up
        self.assertFalse(brief.due(self.n, "junk", ""))


class Compose(unittest.TestCase):
    def test_skips_missing_parts(self):
        got = {"calendar": ("2 on your calendar", ["9 AM  Standup"]), "mail": None, "weather": ("20 degrees", ["Weather: 20"])}
        r = brief.compose(got, dt.datetime(2026, 12, 19, 8))
        self.assertTrue(r["say"].startswith("Good morning. 2 on your calendar."))
        self.assertEqual(r["card"]["items"], ["9 AM  Standup", "Weather: 20"])

    def test_nothing(self):
        r = brief.compose({}, dt.datetime(2026, 12, 19, 20))
        self.assertEqual(r["card"]["type"], "info")

    def test_gather_isolates_failures_and_timeouts(self):
        def boom():
            raise RuntimeError("secret-password-123")

        def slow():
            import time
            time.sleep(5)
        got = brief.gather([("a", lambda: ("x", ["y"])), ("b", boom), ("c", slow)], limit=0.3)
        self.assertEqual(got, {"a": ("x", ["y"]), "b": None, "c": None})


class Settings(unittest.TestCase):
    def test_configure(self):
        store = {}
        with mock.patch.object(brief.memory, "slot", lambda k: store.get(k, "")), \
                mock.patch.object(brief.memory, "set_slot", lambda k, v: store.__setitem__(k, v)):
            self.assertIn("8 AM", brief.configure("set_time", "8am")["say"])
            self.assertEqual(store["brief_time"], "08:00")
            brief.configure("speak_on")
            self.assertTrue(brief.get_settings()["speak"])
            brief.configure("off")
            self.assertEqual(brief.get_settings()["time"], "")
            with self.assertRaises(ValueError):
                brief.configure("set_time", "later")


if __name__ == "__main__":
    unittest.main()
