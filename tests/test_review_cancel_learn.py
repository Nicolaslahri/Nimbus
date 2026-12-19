"""Cancel / now signals and learning for the review pause. No cursor, no sends, no real clock."""
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import review_cancel  # noqa: E402
import review_learn  # noqa: E402
from review_types import CATEGORIES, Candidate, Ticket  # noqa: E402


class Clock:
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeHover:
    def __init__(self):
        self.away = False
        self.calls = []

    def moved_away(self, tol):
        self.calls.append(tol)
        return self.away


def pc(text):
    return text.lower().strip() in {"stop", "wait", "cancel", "no", "ruko", "hold on"}


def pi(text, scope="request"):
    return SimpleNamespace(instant=text.lower().strip() in {"now", "send now", "yes", "haan", "go"}, scope=scope)


def make(pointer=(10, 10), hover=True, clock=None, **kw):
    clock = clock or Clock()
    task = SimpleNamespace(cv=threading.Condition(), hands=SimpleNamespace(esc_at=0.0))
    t = Ticket(id="r1", cand=Candidate("email", "Sending to Rahul…", "send"), seconds=5, t0=clock(), pointer=pointer)
    h = FakeHover() if hover else None
    w = review_cancel.Watchers(task, h, t, clock=clock, parse_cancel=pc, parse_instant=pi, **kw)
    return w, h, task, clock


class Verdicts(unittest.TestCase):
    def test_nothing_yet(self):
        w, *_ = make()
        self.assertIsNone(w.poll())

    def test_button_cancel_and_now(self):
        w, *_ = make()
        w.feed_button("cancel")
        self.assertEqual(w.poll(), ("cancel", "button"))
        w, *_ = make()
        w.feed_button("now")
        self.assertEqual(w.poll(), ("now", "button"))

    def test_bad_button_ignored(self):
        w, *_ = make()
        self.assertFalse(w.feed_button("maybe"))
        self.assertIsNone(w.poll())

    def test_cancel_beats_now_either_order(self):
        w, *_ = make()
        w.feed_button("now")
        w.feed_voice("wait")
        self.assertEqual(w.poll(), ("cancel", "voice"))
        w, *_ = make()
        w.feed_voice("wait")
        w.feed_button("now")
        self.assertEqual(w.poll(), ("cancel", "voice"))

    def test_first_now_wins_among_nows(self):
        w, *_ = make()
        w.feed_button("now")
        w.feed_voice("send now")
        self.assertEqual(w.poll(), ("now", "button"))

    def test_latched(self):
        w, *_ = make()
        w.feed_button("now")
        self.assertEqual(w.poll(), ("now", "button"))
        self.assertFalse(w.feed_stop())
        self.assertEqual(w.poll(), ("now", "button"))
        self.assertEqual(w.result, ("now", "button"))

    def test_stop(self):
        w, *_ = make()
        w.feed_stop()
        self.assertEqual(w.poll(), ("cancel", "stop"))

    def test_target_changed(self):
        w, *_ = make()
        w.feed_target_changed()
        self.assertEqual(w.poll(), ("cancel", "target_changed"))

    def test_unknown_kind(self):
        w, *_ = make()
        self.assertFalse(w.signal("explode", "button"))


class Voice(unittest.TestCase):
    def test_cancel_words(self):
        for s in ("stop", "wait", "ruko", "hold on"):
            w, *_ = make()
            self.assertEqual(w.feed_voice(s), "cancel")
            self.assertEqual(w.poll(), ("cancel", "voice"))

    def test_now_words(self):
        for s in ("now", "send now", "haan"):
            w, *_ = make()
            self.assertEqual(w.feed_voice(s), "now")
            self.assertEqual(w.poll(), ("now", "voice"))

    def test_chatter_ignored(self):
        w, *_ = make()
        self.assertIsNone(w.feed_voice("what is the weather today"))
        self.assertIsNone(w.poll())

    def test_cancel_wins_in_one_utterance(self):
        w = review_cancel.Watchers(parse_cancel=lambda t: "wait" in t, parse_instant=lambda t, scope="now": True)
        self.assertEqual(w.feed_voice("no wait send it"), "cancel")

    def test_fallback_without_injection(self):
        w = review_cancel.Watchers(parse_instant=lambda t, scope="now": False)
        w._parse_cancel = None
        self.assertEqual(w.feed_voice("stop"), "cancel")
        w2 = review_cancel.Watchers(parse_instant=lambda t, scope="now": False)
        self.assertIsNone(w2.feed_voice("please stop by the shop and buy milk later"))

    def test_bool_parser_tolerated(self):
        w = review_cancel.Watchers(parse_cancel=lambda t: False, parse_instant=lambda t, scope="now": True)
        self.assertEqual(w.feed_voice("go"), "now")

    def test_parser_without_scope_kwarg(self):
        w = review_cancel.Watchers(parse_cancel=lambda t: False, parse_instant=lambda t: True)
        self.assertEqual(w.feed_voice("go"), "now")


class Keys(unittest.TestCase):
    def test_esc_cancels(self):
        w, *_ = make()
        self.assertTrue(w.feed_key("Escape"))
        self.assertEqual(w.poll(), ("cancel", "esc"))

    def test_enter_is_now(self):
        w, *_ = make()
        w.feed_key("Return")
        self.assertEqual(w.poll(), ("now", "key"))

    def test_esc_beats_enter(self):
        w, *_ = make()
        w.feed_key("enter")
        w.feed_esc()
        self.assertEqual(w.poll(), ("cancel", "esc"))

    def test_own_escape_ignored(self):
        w, _, task, _ = make()
        task.hands.esc_at = time.time()
        self.assertFalse(w.feed_esc())
        self.assertIsNone(w.poll())
        self.assertEqual(w.esc_count, 0)

    def test_old_own_escape_does_not_hide_user_esc(self):
        w, _, task, _ = make()
        task.hands.esc_at = time.time() - 5
        self.assertTrue(w.feed_esc())

    def test_other_keys_ignored(self):
        w, *_ = make()
        self.assertFalse(w.feed_key("a"))

    def test_double_esc_leaves_stop_to_task(self):
        w, _, task, _ = make()
        w.feed_esc()
        w.feed_esc()
        self.assertEqual(w.esc_count, 2)           # Task.esc counts too and stops the task on the second
        self.assertEqual(w.poll(), ("cancel", "esc"))


class Mouse(unittest.TestCase):
    def test_grace_period(self):
        w, h, _, clock = make()
        h.away = True
        clock.t += 0.1
        self.assertFalse(w.poll_mouse())
        self.assertFalse(w.poll_mouse())
        self.assertIsNone(w.poll())

    def test_needs_two_consecutive_samples(self):
        w, h, _, clock = make()
        clock.t += 0.5
        h.away = True
        self.assertFalse(w.poll_mouse())
        h.away = False
        self.assertFalse(w.poll_mouse())     # a bump that did not persist resets the streak
        h.away = True
        self.assertFalse(w.poll_mouse())
        self.assertTrue(w.poll_mouse())
        self.assertEqual(w.poll(), ("cancel", "mouse"))

    def test_uses_tolerance(self):
        w, h, _, clock = make(tol_px=40)
        clock.t += 0.5
        w.poll_mouse()
        self.assertEqual(h.calls, [40])
        self.assertEqual(review_cancel.MOUSE_TOL_PX, 24)

    def test_off_when_no_pointer_parked(self):
        w, h, _, clock = make(pointer=None)
        h.away = True
        clock.t += 1
        self.assertFalse(w.mouse_enabled())
        self.assertFalse(w.poll_mouse())
        self.assertFalse(w.poll_mouse())
        self.assertEqual(h.calls, [])
        self.assertFalse(w.feed_click())

    def test_off_without_hover(self):
        w, _, _, clock = make(hover=False)
        clock.t += 1
        self.assertFalse(w.poll_mouse())

    def test_mouse_disabled_by_setting(self):
        w, h, _, clock = make(mouse=False)
        h.away = True
        clock.t += 1
        self.assertFalse(w.poll_mouse())

    def test_hover_error_is_not_a_move(self):
        w, h, _, clock = make()
        clock.t += 1

        def boom(tol):
            raise RuntimeError("no cursor")
        h.moved_away = boom
        self.assertFalse(w.poll_mouse())
        self.assertFalse(w.poll_mouse())
        self.assertIsNone(w.poll())

    def test_click_cancels_when_parked(self):
        w, *_ = make()
        w.feed_click()
        self.assertEqual(w.poll(), ("cancel", "mouse"))

    def test_ticket_t0_extends_grace(self):
        w, h, _, clock = make()
        w.ticket.t0 = clock.t + 1.0   # counting starts later than the watcher object
        clock.t += 0.5
        h.away = True
        w.poll_mouse()
        self.assertFalse(w.poll_mouse())

    def test_thread_cancels_and_stops(self):
        h = FakeHover()
        h.away = True
        task = SimpleNamespace(cv=threading.Condition(), hands=SimpleNamespace(esc_at=0.0))
        t = Ticket(id="r", cand=Candidate("post", "Posting…", "post"), seconds=5, pointer=(5, 5))
        w = review_cancel.Watchers(task, h, t, grace_s=0.0, parse_cancel=pc, parse_instant=pi)
        with w:
            self.assertEqual(w.wait(2.0), ("cancel", "mouse"))
        self.assertIsNone(w._thread)

    def test_thread_not_started_without_pointer(self):
        w, *_ = make(pointer=None)
        w.start()
        self.assertIsNone(w._thread)
        w.close()


class Waking(unittest.TestCase):
    def test_signal_notifies_condition(self):
        w, _, task, _ = make()
        seen = []

        def waiter():
            with task.cv:
                seen.append(task.cv.wait_for(lambda: w.poll() is not None, timeout=2))
        th = threading.Thread(target=waiter)
        th.start()
        time.sleep(0.05)
        w.feed_button("cancel")
        th.join(3)
        self.assertEqual(seen, [True])

    def test_works_without_task(self):
        w = review_cancel.Watchers()
        w.feed_stop()
        self.assertEqual(w.poll(), ("cancel", "stop"))

    def test_wait_times_out(self):
        w = review_cancel.Watchers()
        self.assertIsNone(w.wait(0.05))


class FakeTime:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def days(self, n):
        self.t += n * 86400


class Learn(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "sub", "review_stats.json")
        self.clock = FakeTime()
        self.L = review_learn.Learner(self.path, clock=self.clock)

    def tearDown(self):
        self.dir.cleanup()

    def now(self, cat="email", n=5, src="button"):
        for _ in range(n):
            self.L.record(cat, "instant", src)

    def test_five_nows_suggest_shorten(self):
        self.now(n=4)
        self.assertIsNone(self.L.suggest("email"))
        self.now(n=1)
        s = self.L.suggest("email", 5.0)
        self.assertEqual(s.kind, "shorten")
        self.assertEqual(s.seconds, 2.0)
        self.assertEqual(s.text, "You usually skip the pause for emails. Shorten to 2 s?")

    def test_voice_and_key_count_as_now(self):
        for src in ("voice", "key", "button", "voice", "key"):
            self.L.record("message", "instant", src)
        self.assertEqual(self.L.suggest("message").kind, "shorten")

    def test_fired_breaks_streak(self):
        self.now(n=4)
        self.L.record("email", "fired", "timeout")
        self.now(n=1)
        self.assertIsNone(self.L.suggest("email"))

    def test_other_category_does_not_break(self):
        self.now(n=3)
        self.L.record("post", "fired", "timeout")
        self.now(n=2)
        self.assertIsNotNone(self.L.suggest("email"))
        self.assertIsNone(self.L.suggest("post"))

    def test_request_phrase_is_neutral_for_now_streak(self):
        self.now(n=3)
        self.L.record("email", "instant", "request_phrase")
        self.now(n=2)
        self.assertEqual(self.L.suggest("email").kind, "shorten")

    def test_request_phrase_alone_is_not_a_now(self):
        self.now(n=5, src="request_phrase")
        s = self.L.suggest("email")
        self.assertEqual(s.kind, "off")
        self.assertEqual(s.text, "Turn the pause off for emails?")
        self.assertEqual(s.seconds, 0.0)

    def test_request_streak_broken_by_now(self):
        self.now(n=3, src="request_phrase")
        self.now(n=1, src="button")
        self.now(n=2, src="request_phrase")
        self.assertIsNone(self.L.suggest("email"))

    def test_no_shorten_when_already_short(self):
        self.now()
        self.assertIsNone(self.L.suggest("email", 2.0))
        self.assertIsNotNone(self.L.suggest("email", 3.0))

    def test_once_per_seven_days(self):
        self.now()
        self.assertIsNotNone(self.L.suggest("email"))
        self.assertIsNone(self.L.suggest("email"))
        self.clock.days(6.9)
        self.assertIsNone(self.L.suggest("email"))
        self.clock.days(0.2)
        self.assertIsNotNone(self.L.suggest("email"))

    def test_peek_does_not_mark(self):
        self.now()
        self.assertIsNotNone(self.L.suggest("email", mark=False))
        self.assertIsNotNone(self.L.suggest("email"))

    def test_two_cancels_in_last_five_quiet_for_fourteen_days(self):
        self.L.record("email", "cancelled", "voice")
        self.L.record("email", "fired", "timeout")
        self.L.record("email", "cancelled", "esc")
        self.now()
        self.assertIsNone(self.L.suggest("email"))
        self.clock.days(13)
        self.assertIsNone(self.L.suggest("email"))
        self.clock.days(1.1)
        self.assertIsNotNone(self.L.suggest("email"))

    def test_cancels_are_per_category(self):
        self.L.record("email", "cancelled", "voice")
        self.L.record("email", "cancelled", "voice")
        self.now(cat="post")
        self.assertIsNotNone(self.L.suggest("post"))

    def test_old_cancels_outside_last_five_do_not_quiet(self):
        self.L.record("email", "cancelled", "voice")
        self.L.record("email", "fired", "timeout")
        self.L.record("email", "fired", "timeout")
        self.L.record("email", "fired", "timeout")
        self.L.record("email", "fired", "timeout")
        self.L.record("email", "cancelled", "voice")
        self.now()
        self.assertIsNotNone(self.L.suggest("email"))

    def test_never_changes_settings_by_itself(self):
        self.now(n=20)
        self.L.suggest("email")
        self.assertFalse(hasattr(self.L, "apply"))

    def test_answer_accept_returns_suggestion_and_resets(self):
        self.now()
        s = self.L.suggest("email")
        got = self.L.answer(s.id, True)
        self.assertEqual((got.category, got.seconds), ("email", 2.0))
        self.assertEqual(self.L.now_streak("email"), 0)
        self.assertIsNone(self.L.answer(s.id, True))    # one answer per suggestion

    def test_answer_decline_keeps_quiet_week(self):
        self.now()
        s = self.L.suggest("email")
        self.assertIsNone(self.L.answer(s.id, False))
        self.now(n=5)
        self.assertIsNone(self.L.suggest("email"))

    def test_event_payload(self):
        self.now()
        s = self.L.suggest("email")
        self.assertEqual(set(s.event()), {"id", "category", "text", "seconds"})

    def test_learn_off(self):
        self.L.enabled = False
        self.assertFalse(self.L.record("email", "instant", "button"))
        self.assertFalse(os.path.exists(self.path))
        self.assertIsNone(self.L.suggest("email"))

    def test_ignored_outcomes(self):
        self.assertFalse(self.L.record("email", "target_lost", "target_changed"))
        self.assertFalse(self.L.record("email", "instant", "setting_off"))
        self.assertFalse(self.L.record("nonsense", "fired", "timeout"))
        self.assertFalse(self.L.record("email", "fired", "carrier_pigeon"))
        self.assertFalse(self.L.record("email", "exploded", ""))

    def test_counts(self):
        self.L.record("email", "fired", "timeout")
        self.L.record("email", "instant", "voice")
        self.L.record("email", "cancelled", "esc")
        self.assertEqual(self.L.stats("email"), {"fired": 1, "instant": 1, "cancelled": 1})
        self.assertEqual(self.L.stats("post"), {"fired": 0, "instant": 0, "cancelled": 0})

    def test_record_ticket(self):
        t = Ticket(id="x", cand=Candidate("git", "Merging…", "merge"), seconds=5, outcome="instant", source="button")
        self.assertTrue(self.L.record_ticket(t))
        self.assertEqual(self.L.stats("git")["instant"], 1)

    def test_events_capped_at_thirty(self):
        for _ in range(45):
            self.L.record("email", "fired", "timeout")
        with open(self.path) as f:
            data = json.load(f)
        self.assertEqual(len(data["events"]), 30)

    @unittest.skipIf(os.name == "nt", "POSIX file modes do not exist on Windows")
    def test_file_private_and_without_content(self):
        self.L.record("message", "instant", "voice")
        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        self.assertEqual(mode, 0o600)
        with open(self.path) as f:
            data = json.load(f)
        self.assertEqual(set(data["events"][0]), {"ts", "category", "outcome", "source"})
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["review_stats.json"])

    def test_persists_across_instances(self):
        self.now()
        L2 = review_learn.Learner(self.path, clock=self.clock)
        self.assertEqual(L2.suggest("email").kind, "shorten")
        L3 = review_learn.Learner(self.path, clock=self.clock)
        self.assertIsNone(L3.suggest("email"))    # the 7-day mark persisted too

    def test_forget(self):
        self.now()
        self.L.forget()
        self.assertFalse(os.path.exists(self.path))
        self.assertIsNone(self.L.suggest("email"))
        self.assertEqual(self.L.stats("email")["instant"], 0)
        self.L.forget()   # twice is fine

    def test_corrupt_file_starts_fresh(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as f:
            f.write("{not json")
        L = review_learn.Learner(self.path, clock=self.clock)
        self.assertTrue(L.record("email", "fired", "timeout"))
        self.assertEqual(L.stats("email")["fired"], 1)

    def test_garbage_events_dropped(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as f:
            json.dump({"events": [1, {"category": "bogus"}, {"ts": 1, "category": "email", "outcome": "fired", "source": "timeout"}]}, f)
        L = review_learn.Learner(self.path, clock=self.clock)
        self.assertEqual(L.now_streak("email"), 0)
        self.assertEqual(len(L._load()["events"]), 1)

    def test_every_category_has_a_noun(self):
        self.assertEqual(set(review_learn.NOUN), set(CATEGORIES))


if __name__ == "__main__":
    unittest.main()
