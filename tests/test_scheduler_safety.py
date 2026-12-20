"""scheduler.safety: classify table, presence, countdown, timeout rule."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import threading
import time
import unittest

from scheduler import safety
from scheduler.model import Job, Trigger
from scheduler.safety import Countdown, Safety, classify, decide_on_timeout

RISKY = [
    ("send a message to mom", "send"), ("send the invoice to John", "send"), ("email Sam the report", "send"),
    ("forward this to the team", "send"), ("reply to her saying yes", "send"), ("tweet that I am live", "send"),
    ("post this on twitter", "send"), ("whatsapp mom that I am late", "send"), ("text him that I am coming", "send"),
    ("publish the video", "send"), ("share my screen recording", "send"), ("dm Raj about the file", "send"),
    ("mom ko message bhejo", "send"), ("report bhej do", "send"),
    ("delete the old exports", "delete"), ("remove all temp files", "delete"), ("trash the downloads", "delete"),
    ("uninstall Slack", "delete"), ("empty the trash", "delete"), ("wipe the cache folder", "delete"),
    ("rm -rf build", "delete"), ("purani files delete karo", "delete"), ("file mita do", "delete"),
    ("format the usb drive", "delete"),
    ("buy more storage", "purchase"), ("purchase the plugin", "purchase"), ("order a pizza", "purchase"),
    ("checkout my cart", "purchase"), ("pay the electricity bill", "purchase"), ("subscribe to the plan", "purchase"),
    ("transfer money to Sam", "purchase"), ("book tickets for friday", "purchase"), ("kharidna hai ye", "purchase"),
    ("add to cart the blue one", "purchase"),
    ("shut down the computer", "power"), ("shutdown", "power"), ("power off the pc", "power"),
    ("restart the laptop", "power"), ("reboot", "power"), ("hibernate", "power"), ("suspend the machine", "power"),
    ("put the computer to sleep", "power"), ("log out", "power"), ("sign out of the session", "power"),
    ("turn off the pc", "power"), ("pc band karo", "power"),
]
SAFE = [
    "pause the music", "lock the screen", "open my work layout", "set volume to 30", "play lofi on spotify",
    "open Premiere", "export the Premiere sequence", "take a screenshot", "what is the weather", "dim the screen",
    "next song", "open my email", "show my messages", "go to workspace 2", "start a 25 minute focus session",
    "mute the microphone", "turn on night light", "open the downloads folder", "read my notes", "what time is it",
]


class Classify(unittest.TestCase):
    def test_risky_table(self):
        for text, cat in RISKY:
            with self.subTest(text=text):
                self.assertIn(cat, classify(text, external=False).categories)

    def test_safe_table(self):
        for text in SAFE:
            with self.subTest(text=text):
                self.assertEqual(classify(text, external=False).categories, set(), text)

    def test_table_size(self):
        self.assertGreaterEqual(len(RISKY) + len(SAFE), 60)

    def test_bulk_needs_a_risky_verb(self):
        self.assertIn("bulk", classify("delete all my files", external=False).categories)
        self.assertNotIn("bulk", classify("open all my files", external=False).categories)

    def test_matched_is_reported(self):
        r = classify("send the report and delete the draft", external=False)
        self.assertEqual({"send", "delete"} & r.categories, {"send", "delete"})
        self.assertTrue(r.matched)
        self.assertTrue(r)

    def test_empty(self):
        self.assertFalse(classify("", external=False))
        self.assertFalse(classify(None, external=False))  # type: ignore[arg-type]

    def test_external_never_raises(self):
        classify("pause the music")  # external modules absent or present, must not blow up


class Presence(unittest.TestCase):
    def mk(self, idle=None, locked=False, now=10_000.0):
        box = {"now": now}
        s = Safety(idle_fn=lambda: idle, locked_fn=lambda: locked, clock=lambda: box["now"])
        return s, box

    def test_present_idle_away_unknown(self):
        self.assertEqual(self.mk(idle=5)[0].presence(), "present")
        self.assertEqual(self.mk(idle=150)[0].presence(), "idle")
        self.assertEqual(self.mk(idle=400)[0].presence(), "away")
        self.assertEqual(self.mk(idle=None)[0].presence(), "unknown")

    def test_locked_is_away_even_if_touched(self):
        s, _ = self.mk(idle=1, locked=True)
        s.touch()
        self.assertEqual(s.presence(), "away")

    def test_touch_proves_presence_when_os_cannot_tell(self):
        s, box = self.mk(idle=None)
        s.touch()
        self.assertEqual(s.presence(), "present")
        box["now"] += 500
        self.assertEqual(s.presence(), "unknown")

    def test_probe_errors_are_unknown(self):
        def boom():
            raise OSError("no")
        s = Safety(idle_fn=boom, locked_fn=boom)
        self.assertEqual(s.presence(), "unknown")

    def test_idle_seconds_xprintidle_and_loginctl(self):
        calls = []

        def run(cmd, timeout=2.0):
            calls.append(cmd[0])
            return "4500\n" if cmd[0] == "xprintidle" else None
        self.assertEqual(safety.idle_seconds(run, platform="linux"), 4.5)

        def run2(cmd, timeout=2.0):
            if cmd[0] == "xprintidle":
                return None
            return "IdleHint=no\nIdleSinceHint=0\n"
        import os
        os.environ["XDG_SESSION_ID"] = "c1"
        self.assertEqual(safety.idle_seconds(run2, platform="linux"), 0.0)

    def test_locked_hint(self):
        import os
        os.environ["XDG_SESSION_ID"] = "c1"
        self.assertTrue(safety.session_locked(lambda c, timeout=2.0: "LockedHint=yes\n", platform="linux"))
        self.assertFalse(safety.session_locked(lambda c, timeout=2.0: "LockedHint=no\n", platform="linux"))
        self.assertIsNone(safety.session_locked(lambda c, timeout=2.0: None, platform="linux"))


class TimeoutRule(unittest.TestCase):
    def test_only_present_and_confirmed_runs(self):
        self.assertEqual(decide_on_timeout("present", 123.0), "run")
        self.assertEqual(decide_on_timeout("present", None), "hold")
        for p in ("idle", "away", "unknown"):
            self.assertEqual(decide_on_timeout(p, 123.0), "hold")


class CountdownTests(unittest.TestCase):
    def job(self):
        return Job(id="abc123", name="shut down", request="shut down", trigger=Trigger(at=1.0), tz="UTC")

    def test_card_then_cancel(self):
        ev = []
        cd = Countdown(self.job(), "s", ["power"], 5, ev.append)
        threading.Timer(0.05, lambda: cd.answer("cancel")).start()
        self.assertEqual(cd.wait(), "cancel")
        self.assertEqual(ev[0]["type"], "job_countdown")
        self.assertEqual(ev[0]["countdown_s"], 5)
        self.assertEqual(ev[0]["risk"], ["power"])
        self.assertEqual(ev[-1], {"ev": "card", "type": "cancelled", "id": "abc123"})

    def test_run_now_skip_timeout(self):
        for choice, want in (("run_now", "run_now"), ("skip_once", "skip")):
            cd = Countdown(self.job(), "s", [], 5, lambda e: None)
            cd.answer(choice)  # answered before wait(): kept
            self.assertEqual(cd.wait(), want)
        cd = Countdown(self.job(), "s", [], 0.05, lambda e: None)
        t0 = time.time()
        self.assertEqual(cd.wait(), "timeout")
        self.assertLess(time.time() - t0, 2)

    def test_bad_choice_ignored_first_answer_wins(self):
        cd = Countdown(self.job(), "s", [], 0.05, lambda e: None)
        self.assertFalse(cd.answer("maybe"))
        cd.answer("cancel")
        cd.answer("run_now")
        self.assertEqual(cd.wait(), "cancel")


class Flags(unittest.TestCase):
    def test_scheduled_flag_is_per_thread(self):
        safety.set_scheduled(True)
        seen = []
        th = threading.Thread(target=lambda: seen.append(safety.in_scheduled_run()))
        th.start(); th.join()
        self.assertTrue(safety.in_scheduled_run())
        self.assertEqual(seen, [False])
        safety.set_scheduled(False)

    def test_confirmer_roundtrip(self):
        safety.set_confirmer(lambda s: True)
        self.assertTrue(safety.current_confirmer()("x"))
        safety.set_confirmer(None)
        self.assertIsNone(safety.current_confirmer())

    def test_held_for_confirm_is_a_permission_error(self):
        e = safety.HeldForConfirm("delete 3 files")
        self.assertIsInstance(e, PermissionError)
        self.assertEqual(e.summary, "delete 3 files")


if __name__ == "__main__":
    unittest.main()
