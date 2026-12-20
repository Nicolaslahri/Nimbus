import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

import breaks
import quick
from tests.winpaths import assert_mode  # noqa: E402


class Fake:
    """A clock that only moves when told to, plus settable idle and context."""

    def __init__(self):
        self.now = dt.datetime(2026, 12, 15, 10, 0).timestamp()
        self.idle_s = 0.0
        self.ctx = ""
        self.sent = []

    def clock(self):
        return self.now

    def idle(self):
        return self.idle_s

    def context(self):
        return self.ctx

    def deliver(self, kind, text, info):
        self.sent.append((kind, text))


def make(fake, **cfg):
    d = tempfile.mkdtemp()
    b = breaks.Breaks(clock=fake.clock, idle=fake.idle, context=fake.context, deliver=fake.deliver,
                      cfg_path=os.path.join(d, "cfg.json"), state_path=os.path.join(d, "state.json"))
    b.cfg.update(cfg)
    b.tick()  # first tick only sets the baseline
    return b


def run(b, fake, minutes, step=20):
    """Advance in 20 s steps; return the kinds nudged."""
    out = []
    for _ in range(int(minutes * 60 / step)):
        fake.now += step
        k = b.tick()
        if k:
            out.append(k)
    return out


class Cadence(unittest.TestCase):
    def test_eye_break_after_20_active_minutes(self):
        f = Fake()
        b = make(f, stretch=False, water=False)
        self.assertEqual(run(b, f, 19), [])
        self.assertEqual(run(b, f, 2), ["eye"])
        self.assertTrue(b.has_pending())
        self.assertIn("20 feet", f.sent[0][1])

    def test_each_toggle_is_respected(self):
        f = Fake()
        b = make(f, eye=False, stretch=False, water=True)
        kinds = run(b, f, 130)
        self.assertTrue(kinds and set(kinds) == {"water"})

    def test_master_switch_off_means_silence(self):
        f = Fake()
        b = make(f, enabled=False)
        self.assertEqual(run(b, f, 200), [])

    def test_cooldown_spaces_nudges(self):
        f = Fake()
        b = make(f, eye_min=20, stretch_min=20, water_min=20, cooldown_min=5)
        run(b, f, 21)
        times = []
        for _ in range(60):
            f.now += 20
            if b.tick():
                times.append(f.now)
        for x, y in zip(times, times[1:]):
            self.assertGreaterEqual(y - x, 5 * 60 - 1)

    def test_water_pace_adapts(self):
        f = Fake()
        b = make(f)
        f.now = dt.datetime(2026, 12, 15, 20, 0).timestamp()  # evening, nothing drunk
        self.assertEqual(b.water_pace(), "behind")
        behind = b.interval("water")
        f.now = dt.datetime(2026, 12, 15, 10, 0).timestamp()
        b.log_water(1000)
        self.assertEqual(b.water_pace(), "ahead")
        self.assertGreater(b.interval("water"), behind)

    def test_goal_met_stops_water_nudges(self):
        f = Fake()
        b = make(f, eye=False, stretch=False)
        b.log_water(2000)
        self.assertEqual(run(b, f, 200), [])


class Context(unittest.TestCase):
    def test_idle_resets_the_timers(self):
        f = Fake()
        b = make(f, stretch=False, water=False)
        run(b, f, 15)
        f.idle_s = 400  # away for more than idle_reset_min
        f.now += 20
        b.tick()
        f.idle_s = 0
        self.assertEqual(run(b, f, 10), [])  # 15 min before the break would have fired at 20
        self.assertEqual(b.acc["eye"], 600)

    def test_brief_idle_pauses_without_resetting(self):
        f = Fake()
        b = make(f, stretch=False, water=False)
        run(b, f, 10)
        f.idle_s = 120  # reading, not typing: time stops, nothing resets
        run(b, f, 5)
        self.assertAlmostEqual(b.acc["eye"], 600, delta=25)

    def test_sleep_gap_counts_as_a_break(self):
        f = Fake()
        b = make(f, stretch=False, water=False)
        run(b, f, 15)
        f.now += 3 * 3600
        b.tick()
        self.assertEqual(b.acc["eye"], 0)

    def test_call_fullscreen_dnd_pause_the_clock(self):
        for why in ("call", "fullscreen", "do not disturb"):
            f = Fake()
            b = make(f, stretch=False, water=False)
            f.ctx = why
            self.assertEqual(run(b, f, 40), [], why)
            self.assertEqual(b.acc["eye"], 0)
            f.ctx = ""
            self.assertEqual(run(b, f, 21), ["eye"], why)

    def test_quiet_hours_wrap_midnight(self):
        f = Fake()
        b = make(f, stretch=False, water=False, quiet_start="22:00", quiet_end="08:00")
        f.now = dt.datetime(2026, 12, 15, 23, 0).timestamp()
        b.tick()
        self.assertEqual(run(b, f, 40), [])
        f.now = dt.datetime(2026, 12, 16, 12, 0).timestamp()
        b.tick()
        self.assertEqual(run(b, f, 21), ["eye"])

    def test_manual_pause(self):
        f = Fake()
        b = make(f, stretch=False, water=False)
        b.pause(3600)
        self.assertEqual(run(b, f, 30), [])
        b.pause(0)
        self.assertEqual(run(b, f, 21), ["eye"])


class Answers(unittest.TestCase):
    def nudged(self):
        f = Fake()
        b = make(f, stretch=False, water=False)
        run(b, f, 21)
        return f, b

    def test_snooze_once_then_skip(self):
        f, b = self.nudged()
        self.assertIn("10 minutes", b.snooze())
        self.assertFalse(b.has_pending())
        self.assertEqual(run(b, f, 11), ["eye"])  # back after the snooze, not a full interval
        self.assertTrue(f.sent[-1] and b.pending["snoozed"])
        self.assertIn("Skipped", b.snooze())  # second "later" is a skip
        self.assertGreater(b.mult["eye"], 1.0)
        self.assertEqual(run(b, f, 20), [])  # a full (stretched) gap again

    def test_skip_lengthens_next_gap_and_water_log_shortens(self):
        f, b = self.nudged()
        b.skip()
        self.assertEqual(b.today()["skipped"], 1)
        self.assertEqual(b.interval("eye"), 20 * 60 * 1.25)
        b.log_break("eye")
        self.assertAlmostEqual(b.mult["eye"], 1.0, places=6)

    def test_nothing_to_snooze(self):
        f = Fake()
        b = make(f)
        self.assertIn("No break", b.snooze())
        self.assertIn("No break", b.skip())

    def test_pending_expires(self):
        f, b = self.nudged()
        f.now += 20 * 60
        b.tick()
        self.assertFalse(b.has_pending())

    def test_logging_water_resets_water_timer_and_clears_nudge(self):
        f = Fake()
        b = make(f, eye=False, stretch=False)
        run(b, f, 50)  # behind pace by mid-morning, so it comes before the 60 minute base
        self.assertEqual(b.pending["kind"], "water")
        msg = b.log_water(250)
        self.assertIn("1 of 8", msg)
        self.assertIsNone(b.pending)
        self.assertEqual(b.acc["water"], 0)


class Stats(unittest.TestCase):
    def test_streak_and_brief_line(self):
        f = Fake()
        b = make(f)
        day = dt.datetime.fromtimestamp(f.now).date()
        for n in (1, 2, 3):
            b.days[(day - dt.timedelta(days=n)).isoformat()] = {"water_ml": 2000, "eye": 4, "stretch": 2, "skipped": 0}
        b.days[(day - dt.timedelta(days=5)).isoformat()] = {"water_ml": 2000}
        self.assertEqual(b.streak(), 3)  # today not met yet: the run up to yesterday
        self.assertIn("3 day water streak", b.brief_line())
        self.assertIn("water 8/8 glasses", b.brief_line())
        b.log_water(2000)
        self.assertEqual(b.streak(), 4)

    def test_brief_line_empty_without_data_or_when_off(self):
        f = Fake()
        b = make(f)
        self.assertEqual(b.brief_line(), "")
        b.cfg["enabled"] = False
        self.assertEqual(b.brief_line(), "")

    def test_state_persists_and_is_private(self):
        f = Fake()
        b = make(f)
        b.log_water(500)
        b.set_toggle("eye", False)
        b2 = breaks.Breaks(clock=f.clock, idle=f.idle, context=f.context, cfg_path=b.cfg_path, state_path=b.state_path)
        self.assertEqual(b2.today()["water_ml"], 500)
        self.assertFalse(b2.cfg["eye"])
        if os.name == "posix":
            assert_mode(self, b.cfg_path, 0o600)
            assert_mode(self, b.state_path, 0o600)

    def test_old_days_are_pruned(self):
        f = Fake()
        b = make(f)
        b.days["2020-01-01"] = {"water_ml": 1}
        b.log_water(250)
        self.assertNotIn("2020-01-01", b.days)


class Words(unittest.TestCase):
    def test_water_phrases(self):
        cases = {"I drank a glass": 250, "drank two glasses of water": 500, "had a bottle": 500,
                 "log 500 ml": 500, "I drank 1 liter": 1000, "I just drank a cup": 250}
        for text, ml in cases.items():
            a = breaks.parse(text)
            self.assertEqual(a and a["ml"], ml, text)
        self.assertEqual(breaks.parse("I drank water")["ml"], None)

    def test_not_water(self):
        for text in ("I drank a glass of milk", "I had a coffee", "play music", "what time is it", "skip forward 10 seconds"):
            self.assertIsNone(breaks.parse(text), text)

    def test_settings_phrases(self):
        self.assertEqual(breaks.parse("turn off water reminders")["on"], False)
        self.assertEqual(breaks.parse("enable eye breaks")["what"], "eye")
        self.assertEqual(breaks.parse("quiet hours 10pm to 7am")["a"], "10pm")
        self.assertEqual(breaks.parse("pause breaks for 2 hours")["secs"], 7200)
        self.assertEqual(breaks.parse("set water goal to 10 glasses")["n"], 10)

    def test_later_and_skip_only_while_a_nudge_waits(self):
        f = Fake()
        b = make(f, stretch=False, water=False)
        with mock.patch.object(breaks, "ENGINE", b):
            self.assertIsNone(breaks.match("skip"))
            self.assertIsNone(breaks.match("later"))
            run(b, f, 21)
            self.assertEqual(breaks.match("later")["act"], "snooze")
            self.assertEqual(breaks.match("skip")["act"], "skip")

    def test_quick_routes_the_phrases_without_hijacking_others(self):
        f = Fake()
        b = make(f)
        with mock.patch.object(breaks, "ENGINE", b):
            m = quick.match("I drank a glass")
            self.assertEqual(m[1]["do"], "breaks")
            out = quick.run(m[1], lambda *a: None)
            self.assertIn("Logged", out["say"] if isinstance(out, dict) else out)
        self.assertEqual(b.today()["water_ml"], 250)
        self.assertEqual(quick.match("what time is it")[1]["do"], "say_time")

    def test_handle_goal_and_quiet(self):
        f = Fake()
        b = make(f)
        with mock.patch.object(breaks, "ENGINE", b):
            breaks.handle(breaks.parse("set water goal to 10 glasses"))
            self.assertEqual(b.cfg["goal_ml"], 2500)
            breaks.handle(breaks.parse("quiet hours 10pm to 7am"))
            self.assertEqual((b.cfg["quiet_start"], b.cfg["quiet_end"]), ("22:00", "07:00"))
            breaks.handle(breaks.parse("no quiet hours"))
            self.assertEqual(b.cfg["quiet_start"], "")


class Adapters(unittest.TestCase):
    def test_context_never_raises_and_reports_first_reason(self):
        with mock.patch.object(breaks, "WIN", False), mock.patch.object(breaks, "MAC", False), \
                mock.patch.object(breaks, "_linux_in_call", side_effect=OSError), \
                mock.patch.object(breaks, "_linux_fullscreen", return_value=True), \
                mock.patch.object(breaks, "_linux_dnd", return_value=True):
            self.assertEqual(breaks.os_context(), "fullscreen")

    def test_mac_degrades_to_no_context(self):
        with mock.patch.object(breaks, "WIN", False), mock.patch.object(breaks, "MAC", True):
            self.assertEqual(breaks.os_context(), "")

    def test_linux_call_detection_ignores_nimbus_own_mic(self):
        out = ('Source Output #1\n\tCorked: no\n\tProperties:\n\t\tapplication.name = "ALSA plug-in [python3.14]"\n'
               'Source Output #2\n\tCorked: no\n\tProperties:\n\t\tapplication.name = "ZOOM VoiceEngine"\n')
        with mock.patch.object(breaks, "_have", return_value=True), mock.patch.object(breaks, "_sh", return_value=out):
            self.assertTrue(breaks._linux_in_call())
        with mock.patch.object(breaks, "_have", return_value=True), mock.patch.object(breaks, "_sh", return_value=out.split("Source Output #2")[0]):
            self.assertFalse(breaks._linux_in_call())

    def test_linux_dnd_reads_mako(self):
        with mock.patch.object(breaks, "_have", side_effect=lambda t: t == "makoctl"), \
                mock.patch.object(breaks, "_sh", return_value="default\ndo-not-disturb"):
            self.assertTrue(breaks._linux_dnd())

    def test_idle_locked_screen_counts_as_away(self):
        with mock.patch.object(breaks, "WIN", False), mock.patch.object(breaks, "MAC", False), \
                mock.patch.object(breaks, "_sh", return_value="yes"):
            self.assertGreater(breaks.os_idle(), 3600)

    def test_idle_unknown_is_none(self):
        with mock.patch.object(breaks, "WIN", False), mock.patch.object(breaks, "MAC", False), \
                mock.patch.object(breaks, "_have", return_value=False), mock.patch.object(breaks, "_sh", return_value=""):
            self.assertIsNone(breaks.os_idle())

    def test_unknown_idle_still_nudges(self):
        f = Fake()
        f.idle_s = None
        b = make(f, stretch=False, water=False)
        self.assertEqual(run(b, f, 21), ["eye"])


if __name__ == "__main__":
    unittest.main()
