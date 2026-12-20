import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import tempfile
import unittest

import focus


class Fake:
    def __init__(self):
        self.t = 1_800_000_000.0
        self.events = []
        self.calls = []
        self.h = focus.Hooks(
            dnd=lambda on: self.calls.append(("dnd", on)),
            music_play=lambda: self.calls.append(("play",)),
            music_pause=lambda: self.calls.append(("pause",)),
            notify=lambda a, b: self.calls.append(("notify", a)),
            sound=lambda n: self.calls.append(("sound", n)),
            clock=lambda: self.t,
            emit=lambda ev, d: self.events.append((ev, d)))


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f = Fake()
        self.fo = focus.Focus(self.tmp.name, self.f.h, start_thread=False)

    def test_complete_session(self):
        r = self.fo.start(25 * 60, "report", music=True)
        self.assertIn("25 min", r["say"])
        self.assertEqual(r["card"]["type"], "timer")
        self.assertEqual(r["card"]["label"], "Focus · report")
        self.assertIn(("dnd", True), self.f.calls)
        self.assertIn(("play",), self.f.calls)
        self.f.t += 25 * 60 + 1
        self.fo.tick()
        self.assertFalse(self.fo.active)
        self.assertIn(("dnd", False), self.f.calls)
        self.assertIn(("pause",), self.f.calls)
        self.assertIn(("notify", "Focus session complete"), self.f.calls)
        said = [d for ev, d in self.f.events if ev == "say"]
        self.assertTrue(any("Focus done: 25 min" in s for s in said))
        self.assertEqual(self.fo.stats()[self.fo._day()]["secs"], 1500)
        self.assertIn("25 min focused in 1 session", self.fo.today_line())

    def test_stop_counts_elapsed(self):
        self.fo.start(30 * 60)
        self.f.t += 10 * 60
        r = self.fo.stop()
        self.assertIn("10 min", r["say"])
        self.assertFalse(self.fo.active)
        self.assertEqual(self.fo.stats()[self.fo._day()]["completed"], 0)
        self.assertEqual(self.fo.stop()["say"], "No focus session running")

    def test_very_short_not_counted(self):
        self.fo.start(600)
        self.f.t += 20
        self.fo.stop()
        self.assertEqual(self.fo.stats().get(self.fo._day(), {}).get("sessions", 0), 0)

    def test_pause_resume(self):
        self.fo.start(20 * 60)
        self.f.t += 5 * 60
        self.assertIn("15 min left", self.fo.pause()["say"])
        self.assertIn(("dnd", False), self.f.calls)
        self.f.t += 60 * 60  # an hour away does not run the clock
        self.fo.tick()
        self.assertTrue(self.fo.active)
        r = self.fo.resume()
        self.assertAlmostEqual(r["card"]["ends"], self.f.t + 15 * 60)
        self.f.t += 15 * 60 + 1
        self.fo.tick()
        self.assertEqual(self.fo.stats()[self.fo._day()]["secs"], 1200)

    def test_break_reminder_only_long_sessions(self):
        self.fo.start(25 * 60)
        self.f.t += 24 * 60
        self.fo.tick()
        self.assertFalse(any(c[0] == "notify" for c in self.f.calls))
        self.fo.stop()
        self.fo.start(90 * 60)
        self.f.t += 31 * 60
        self.fo.tick()
        self.assertIn(("notify", "Break reminder"), self.f.calls)
        n = len([c for c in self.f.calls if c == ("notify", "Break reminder")])
        self.fo.tick()
        self.assertEqual(n, len([c for c in self.f.calls if c == ("notify", "Break reminder")]))

    def test_extend_and_status(self):
        self.fo.start(10 * 60)
        r = self.fo.extend(5 * 60)
        self.assertAlmostEqual(r["card"]["ends"], self.f.t + 15 * 60)
        self.assertIn("15 min left", self.fo.status()["say"])

    def test_restart_restores_and_finishes_missed(self):
        self.fo.start(10 * 60)
        fo2 = focus.Focus(self.tmp.name, self.f.h, start_thread=False)
        self.f.events.clear()
        fo2.restore()
        self.assertTrue(fo2.active)
        self.assertTrue(self.f.events[0][1]["quiet"])
        self.f.t += 3600
        fo3 = focus.Focus(self.tmp.name, self.f.h, start_thread=False)
        fo3.restore()
        self.assertFalse(fo3.active)

    def test_missing_dnd_does_not_block(self):
        def boom(on):
            raise RuntimeError("no daemon")
        self.f.h.dnd = boom
        r = self.fo.start(600)
        self.assertTrue(self.fo.active)
        self.assertIn("Do Not Disturb unavailable", r["say"])

    def test_new_start_replaces_old(self):
        self.fo.start(600)
        self.f.t += 120
        self.fo.start(300)
        self.assertEqual(self.fo.stats()[self.fo._day()]["secs"], 120)
        self.assertEqual(self.fo.s["total"], 300)


class Phrases(unittest.TestCase):
    def m(self, s):
        import quick
        r = quick.match(s)
        return r[1] if r else None

    def test_start(self):
        a = self.m("start a 25 minute focus session")
        self.assertEqual((a["do"], a["act"], a["secs"]), ("focus", "start", 1500))
        a = self.m("start a focus session on the report with music")
        self.assertEqual((a["label"], a["music"]), ("report", True))
        self.assertEqual(self.m("focus for 45 minutes")["secs"], 2700)
        self.assertEqual(self.m("25 minute pomodoro")["secs"], 1500)

    def test_controls(self):
        for s, act in [("pause focus", "pause"), ("resume focus", "resume"), ("stop focus", "stop"),
                       ("end my focus session", "stop"), ("how's my focus going", "status"),
                       ("how much have I focused today", "stats")]:
            self.assertEqual(self.m(s)["act"], act, s)

    def test_not_stolen(self):
        self.assertIsNone(self.m("focus firefox"))
        self.assertEqual(self.m("set a 5 minute timer")["do"], "timer")
        self.assertEqual(self.m("do not disturb on")["do"], "dnd")


if __name__ == "__main__":
    unittest.main()
