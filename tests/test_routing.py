"""Routing: the local classifier over a labelled corpus, the speculative screenshot, and the hooks in Task.go.

Run `python3 tests/test_routing.py --report` for the accuracy table and the expected-latency estimate."""
import os
import sys
import threading
import time
import unittest
from collections import Counter
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import routing  # noqa: E402
import quick  # noqa: E402

CORPUS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "routing_corpus.tsv")


def load_corpus() -> list[tuple[str, str, str]]:
    rows, section = [], "dev"
    for line in open(CORPUS, encoding="utf-8"):
        line = line.rstrip("\n")
        if line.startswith("## holdout"):
            section = "holdout"
        elif line.strip() and not line.startswith("#"):
            label, text = line.split("|", 1)
            rows.append((label, text, section))
    return rows


# Latency model in seconds, from README's measured medians (instant 9 ms, whole AI task 2.9 s). The text and
# fast-model figures are ASSUMPTIONS, not measurements: a text-only answer skips the screenshot, window and page
# reads and writes a short reply; a small model answers roughly twice as fast as the full one.
LAT = {"instant": 0.009, "text_full": 1.0, "text_fast": 0.5, "screen_full": 2.9, "screen_fast": 1.3}
MISS_TEXT = LAT["text_full"]       # a text answer that says needs_screen: that time is lost, then the screen route runs
MISS_FAST = 0.5 * LAT["screen_fast"] * 2   # the fast model burns up to its turn cap before the full model takes over


def legacy_tier(text: str, label: str) -> str:
    """What the daemon did before routing: instant if a rule hits, a text answer when QUESTION matches, else full."""
    import nimbusd
    if label == "instant":
        return "instant"
    if nimbusd.QUESTION.match(text) and not nimbusd.SCREENISH.search(text):
        return "text"
    return "full"


def estimate(rows, fast_model: bool) -> dict:
    before = after = 0.0
    for label, text, _ in rows:
        old = legacy_tier(text, label)
        before += {"instant": LAT["instant"], "text": LAT["text_full"] if label == "text" else MISS_TEXT + LAT["screen_full"],
                   "full": LAT["screen_full"]}[old]
        d = routing.classify(text, quick_match=quick.match)
        t = d.tier
        if label == "instant" or t == "instant":
            after += LAT["instant"] if label == "instant" else LAT["screen_full"]
        elif t == "text":
            ok = label == "text"
            cost = LAT["text_fast"] if fast_model and d.text_model == "fast" else LAT["text_full"]
            after += cost if ok else cost + LAT["screen_full"]
        elif t == "fast":
            if fast_model:
                after += LAT["screen_fast"] if label == "fast" else MISS_FAST + LAT["screen_full"]
            else:
                after += LAT["screen_full"]
        else:
            after += LAT["screen_full"] if label != "text" else LAT["screen_full"]
    n = len(rows)
    return {"before_avg_s": before / n, "after_avg_s": after / n, "saved_pct": 100 * (1 - after / before)}


def estimate_non_instant(rows, fast_model: bool) -> dict:
    return estimate([r for r in rows if r[0] != "instant"], fast_model)


class Corpus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = load_corpus()
        cls.got = [routing.classify(t, quick_match=quick.match).tier for _, t, _ in cls.rows]

    def test_size_and_labels(self):
        self.assertEqual(len(self.rows), 200)
        self.assertEqual(set(l for l, _, _ in self.rows), set(routing.TIERS))

    def test_never_under_routes_a_hard_request(self):
        """The costly mistake: a multi-step or risky request sent to the text answerer or the small model."""
        bad = [(t, g) for (l, t, _), g in zip(self.rows, self.got) if l == "full" and g in ("text", "fast")]
        self.assertEqual(bad, [])

    def test_text_and_fast_are_precise(self):
        for tier, floor in (("text", 0.95), ("fast", 0.93)):
            picked = [(l, t) for (l, t, _), g in zip(self.rows, self.got) if g == tier]
            ok = sum(1 for l, _ in picked if l == tier)
            self.assertGreaterEqual(ok / len(picked), floor, f"{tier} precision {ok}/{len(picked)}: "
                                    f"{[t for l, t in picked if l != tier]}")

    def test_overall_accuracy(self):
        ok = sum(1 for (l, _, _), g in zip(self.rows, self.got) if l == g)
        self.assertGreaterEqual(ok / len(self.rows), 0.95)

    def test_holdout_accuracy(self):
        h = [(l, g) for (l, _, s), g in zip(self.rows, self.got) if s == "holdout"]
        self.assertGreaterEqual(sum(1 for l, g in h if l == g) / len(h), 0.9)

    def test_classifier_is_fast(self):
        t0 = time.perf_counter()
        for _ in range(5):
            for _, text, _ in self.rows:
                routing.classify(text, quick_match=quick.match)
        per = (time.perf_counter() - t0) / (5 * len(self.rows))
        self.assertLess(per, 0.005, f"{per * 1e6:.0f} us per request")

    def test_expected_saving(self):
        no_fast = estimate(self.rows, fast_model=False)
        with_fast = estimate(self.rows, fast_model=True)
        self.assertGreater(no_fast["saved_pct"], 0)
        self.assertGreater(with_fast["saved_pct"], no_fast["saved_pct"])


class Edges(unittest.TestCase):
    def tier(self, text, **kw):
        return routing.classify(text, **kw).tier

    def test_deletes_and_money_stay_on_the_full_model(self):
        for t in ("delete the old screenshots", "transfer 50 dollars to my brother", "buy this", "send it to Sam",
                  "uninstall steam", "log into my bank"):
            self.assertEqual(self.tier(t), "full", t)

    def test_pointing_at_the_screen_is_not_a_text_question(self):
        for t in ("what is this error", "what's on my screen", "who is that", "explain this page", "summarize this video"):
            self.assertNotEqual(self.tier(t), "text", t)

    def test_chains_are_full(self):
        for t in ("click the button and then type my name", "open firefox, go to github", "scroll down; click next"):
            self.assertEqual(self.tier(t), "full", t)

    def test_wake_word_and_politeness_are_ignored(self):
        self.assertEqual(self.tier("Hey Nimbus, could you please scroll down?"), "fast")
        self.assertEqual(self.tier("nimbus what is the capital of peru"), "text")

    def test_empty_and_gibberish_are_full(self):
        self.assertEqual(self.tier(""), "full")
        self.assertEqual(self.tier("asdf qwer zxcv"), "full")

    def test_that_as_relative_pronoun(self):
        self.assertEqual(self.tier("write a python function that merges two lists"), "text")

    def test_hard_text_uses_the_full_model(self):
        d = routing.classify("explain in detail how tcp congestion control works")
        self.assertEqual((d.tier, d.text_model), ("text", "full"))
        d = routing.classify("what is the capital of peru")
        self.assertEqual((d.tier, d.text_model), ("text", "fast"))

    def test_clipboard_questions_stay_text(self):
        self.assertEqual(self.tier("summarize what I copied"), "text")


class Models(unittest.TestCase):
    def test_no_fast_model_means_the_users_model(self):
        for tier in routing.TIERS:
            self.assertEqual(routing.pick_model(routing.Decision(tier), "big", {}), "big")

    def test_fast_model_used_for_fast_and_cheap_text_only(self):
        cfg = {"fast_model": "small"}
        self.assertEqual(routing.pick_model(routing.Decision("fast"), "big", cfg), "small")
        self.assertEqual(routing.pick_model(routing.Decision("text", text_model="fast"), "big", cfg), "small")
        self.assertEqual(routing.pick_model(routing.Decision("text", text_model="full"), "big", cfg), "big")
        self.assertEqual(routing.pick_model(routing.Decision("full"), "big", cfg), "big")

    def test_kill_switch(self):
        cfg = {"fast_model": "small", "routing": False}
        self.assertFalse(routing.enabled(cfg))
        self.assertEqual(routing.pick_model(routing.Decision("fast"), "big", cfg), "big")


class SpeculativeShot(unittest.TestCase):
    def test_overlaps_and_hands_over(self):
        t0 = time.perf_counter()
        sp = routing.Speculative(lambda: (time.sleep(0.15), "IMG")[1])
        time.sleep(0.15)                 # the work that normally comes before the screenshot starts
        self.assertEqual(sp.take(), "IMG")
        self.assertLess(time.perf_counter() - t0, 0.27)   # sequential would be >= 0.30

    def test_other_screen_or_failure_or_cancel_gives_none(self):
        a, b = object(), object()
        self.assertIsNone(routing.Speculative(lambda: "x", a).take(b))
        def boom():
            raise RuntimeError("grim missing")
        self.assertIsNone(routing.Speculative(boom).take())
        sp = routing.Speculative(lambda: "x")
        sp.cancel()
        self.assertIsNone(sp.take())

    def test_stale_shot_is_dropped(self):
        now = [100.0]
        sp = routing.Speculative(lambda: "x", clock=lambda: now[0])
        sp.thread.join()
        now[0] += routing.SPEC_MAX_AGE + 1
        self.assertIsNone(sp.take())


class Hooks(unittest.TestCase):
    """Task.go with the desktop mocked out: which path does each kind of request take?"""

    def setUp(self):
        import nimbusd
        self.nimbusd = nimbusd
        self.d = mock.Mock()
        self.d.cfg = {"max_turns": 30, "fast_model": "small"}
        self.d.overlay_until, self.d.last_app, self.d.last_task_end, self.d.pending = 0.0, "", 0.0, None
        self.d.offline_gate = mock.Mock(return_value=False)  # online: the offline gate lets the request through
        self.d.region_engine.return_value.handle_text.return_value = False  # no circle-and-ask selection is waiting
        self.d.screen = mock.Mock()
        self.d.screen.shot_ex = mock.Mock(return_value=("IMG", {}))

    def run_go(self, text, cfg=None, fp=None, answered=False):
        n = self.nimbusd
        if cfg is not None:
            self.d.cfg.update(cfg)
        task = n.Task(self.d, text, True)
        with mock.patch.object(n, "fast_path", return_value=fp), mock.patch.object(n, "emit"), \
                mock.patch.object(n.Task, "run_actions", return_value=["ok"]), mock.patch.object(n.Task, "windows", return_value=[]), \
                mock.patch.object(n, "log_line"), mock.patch.object(n.Task, "claude") as claude, \
                mock.patch.object(n.Task, "answer", return_value=answered) as answer:
            task.go("big")
        return task, claude, answer

    def test_instant_command_untouched(self):
        task, claude, answer = self.run_go("scroll down", fp=("ok", [{"do": "scroll"}]))
        self.assertIsNone(task.spec)
        claude.assert_not_called()

    def test_text_question_goes_to_the_answerer_with_the_fast_model(self):
        task, claude, answer = self.run_go("what is the capital of peru", answered=True)
        answer.assert_called_once()
        self.assertEqual(answer.call_args[0][0], "small")
        claude.assert_not_called()
        self.assertIsNone(task.spec)
        self.d.screen.shot_ex.assert_not_called()

    def test_text_that_needs_the_screen_falls_through_to_the_full_model(self):
        task, claude, answer = self.run_go("what is the capital of peru", answered=False)
        claude.assert_called_once_with("big", "what is the capital of peru")

    def test_simple_step_uses_the_fast_model_then_can_escalate(self):
        task, claude, answer = self.run_go("scroll down a bit")
        claude.assert_called_once_with("small", "scroll down a bit", fast=True, max_turns=routing.FAST_MAX_TURNS,
                                       escalate="big")
        self.assertIsNotNone(task.spec)          # the screenshot was already on its way
        self.assertEqual(task.spec.take(), ("IMG", {}))

    def test_complex_task_uses_the_full_model_and_a_speculative_shot(self):
        task, claude, answer = self.run_go("fill out this form with my details")
        claude.assert_called_once_with("big", "fill out this form with my details")
        self.assertIsNotNone(task.spec)

    def test_no_fast_model_configured_runs_everything_on_the_users_model(self):
        self.d.cfg["fast_model"] = ""
        task, claude, answer = self.run_go("scroll down a bit")
        claude.assert_called_once_with("big", "scroll down a bit")

    def test_routing_off_restores_the_old_behaviour(self):
        task, claude, answer = self.run_go("scroll down a bit", cfg={"routing": False})
        claude.assert_called_once_with("big", "scroll down a bit")
        self.assertIsNone(task.spec)

    def test_no_speculative_shot_while_a_drawing_is_up(self):
        self.d.overlay_until = time.time() + 60
        task, claude, answer = self.run_go("fill out this form with my details")
        self.assertIsNone(task.spec)


class Escalation(unittest.TestCase):
    def make(self):
        import nimbusd
        d = mock.Mock()
        d.cfg = {"max_turns": 30}
        d.overlay_until, d.overlay, d.history = 0.0, [], []
        d.screen.to_image.return_value = (0, 0)
        d.screen.shot_ex.return_value = ("IMG", {})
        task = nimbusd.Task(d, "do the thing", True)
        return nimbusd, d, task

    def brain(self, reply):
        b = mock.Mock()
        b.ask.return_value = reply
        return b

    def run_claude(self, task, nimbusd, **kw):
        events = []
        with mock.patch.object(nimbusd, "emit", lambda ev, data: events.append((ev, data))), \
                mock.patch.object(nimbusd, "log_line"), mock.patch.object(nimbusd, "hypr", return_value={"x": 0, "y": 0}), \
                mock.patch.object(nimbusd, "load_notes", return_value=[]), \
                mock.patch.object(nimbusd.Task, "windows", return_value=[]), \
                mock.patch.object(nimbusd.Task, "follow_monitor", return_value=""), \
                mock.patch.object(nimbusd.Task, "other_monitors", return_value=[]), \
                mock.patch.object(nimbusd.Task, "page_note", return_value=None), \
                mock.patch.object(nimbusd.Task, "settle"):
            task.claude(**kw)
        return events

    def test_fast_model_out_of_turns_hands_over_to_the_full_model(self):
        nimbusd, d, task = self.make()
        d.take_fast_brain.return_value = self.brain({"say": "", "actions": [], "done": False})
        d.take_brain.return_value = self.brain({"say": "done", "actions": [], "done": True})
        ev = self.run_claude(task, nimbusd, model="small", text="do the thing", fast=True,
                             max_turns=3, escalate="big")
        self.assertEqual(d.take_fast_brain.return_value.ask.call_count, 3)       # capped at the fast turn limit
        d.take_brain.assert_called_once_with("big")
        sent = d.take_brain.return_value.ask.call_args[0][0][1]["text"]
        self.assertIn("A faster model already tried", sent)
        self.assertEqual(ev[-1][0], "exit")
        self.assertTrue(ev[-1][1]["ok"])  # the one exit now carries the outcome too

    def test_fast_model_that_finishes_never_wakes_the_full_one(self):
        nimbusd, d, task = self.make()
        d.take_fast_brain.return_value = self.brain({"say": "ok", "actions": [], "done": True})
        ev = self.run_claude(task, nimbusd, model="small", text="x", fast=True, max_turns=3, escalate="big")
        d.take_brain.assert_not_called()
        self.assertTrue(ev[-1][1]["ok"])

    def test_stopped_task_does_not_escalate(self):
        nimbusd, d, task = self.make()
        task.stopped, task.why = True, "stopped"
        d.take_fast_brain.return_value = self.brain({"done": False})
        self.run_claude(task, nimbusd, model="small", text="x", fast=True, max_turns=3, escalate="big")
        d.take_brain.assert_not_called()

    def test_speculative_screenshot_replaces_the_first_capture(self):
        nimbusd, d, task = self.make()
        d.take_brain.return_value = self.brain({"say": "", "actions": [], "done": True})
        task.spec = routing.Speculative(lambda: ("EARLY", {}), task.screen)
        task.screen.shot_ex.return_value = ("LATE", {})
        self.run_claude(task, nimbusd, model="big", text="x")
        img = d.take_brain.return_value.ask.call_args[0][0][0]["source"]["data"]
        self.assertEqual(img, "EARLY")
        task.screen.shot_ex.assert_not_called()

    def test_failed_speculative_shot_falls_back_to_a_fresh_one(self):
        nimbusd, d, task = self.make()
        d.take_brain.return_value = self.brain({"say": "", "actions": [], "done": True})
        def boom():
            raise RuntimeError("no grim")
        task.spec = routing.Speculative(boom, task.screen)
        task.screen.shot_ex.return_value = ("FRESH", {})
        self.run_claude(task, nimbusd, model="big", text="x")
        self.assertEqual(d.take_brain.return_value.ask.call_args[0][0][0]["source"]["data"], "FRESH")


if __name__ == "__main__":
    if "--report" in sys.argv:
        rows = load_corpus()
        conf = Counter()
        for l, t, s in rows:
            conf[(l, routing.classify(t, quick_match=quick.match).tier)] += 1
        tiers = routing.TIERS
        print("rows=label, cols=predicted:", tiers)
        for l in tiers:
            print(f"{l:8s}", [conf[(l, g)] for g in tiers])
        ok = sum(conf[(t, t)] for t in tiers)
        print(f"accuracy {ok}/{len(rows)} = {ok / len(rows):.1%}")
        h = [(l, routing.classify(t, quick_match=quick.match).tier) for l, t, s in rows if s == "holdout"]
        print(f"holdout accuracy {sum(1 for a, b in h if a == b)}/{len(h)}")
        for fm in (False, True):
            print("fast_model" if fm else "no fast_model", "all:", {k: round(v, 3) for k, v in estimate(rows, fm).items()})
            print("   ... without instant commands:", {k: round(v, 3) for k, v in estimate_non_instant(rows, fm).items()})
        t0 = time.perf_counter()
        for _ in range(20):
            for _, t, _ in rows:
                routing.classify(t, quick_match=quick.match)
        print(f"classify: {(time.perf_counter() - t0) / (20 * len(rows)) * 1e6:.0f} us per request")
    else:
        unittest.main()
