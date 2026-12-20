"""The speed regression of 2026-12-19/20: simple commands fell to a model call plus a goal-check call plus a 350 ms
highlight lead. These tests pin the fixes with fakes (no real model, screen or window) and assert on elapsed time."""
from __future__ import annotations

import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import claude_warm  # noqa: E402
import feedback  # noqa: E402
import nimbusd  # noqa: E402
import routing  # noqa: E402
import verify  # noqa: E402
from test_feedback import DaemonSide, FakeBrain, Harness  # noqa: E402


class OneStepBrain(FakeBrain):
    """Does one action and, like the real model often does, forgets to say done in the same reply."""

    def __init__(self, actions, delay=0.0):
        super().__init__(actions, delay=delay)
        self.asked: list = []

    def ask(self, content, on_action=None):
        self.asked.append(content)
        if self.delay:
            time.sleep(self.delay)
        self.turns += 1
        if self.turns == 1:
            for a in self.actions:
                if on_action:
                    on_action(a)
            return {"see": "ok", "say": "Done.", "done": False}
        return {"see": "DONE", "say": "", "done": True}


def fake_task(route_tier=None, total=0, lean="", cfg=None, dry=False):
    route = SimpleNamespace(tier=route_tier) if route_tier else None
    budget = verify.Budget()
    budget.total = total
    t = SimpleNamespace(dry=dry, d=SimpleNamespace(cfg=cfg if cfg is not None else {}), route=route, lean=lean, budget=budget,
                        GOAL_CHECK_MIN_ACTIONS=nimbusd.Task.GOAL_CHECK_MIN_ACTIONS)
    return t


class GoalCheckPolicy(unittest.TestCase):
    def due(self, **kw):
        reacted = kw.pop("reacted", False)
        return nimbusd.Task.goal_check_due(fake_task(**kw), reacted)

    def test_short_and_routed_tasks_skip_the_second_model_turn(self):
        self.assertFalse(self.due(route_tier=routing.FAST, total=1))
        self.assertFalse(self.due(route_tier=routing.INSTANT, total=1))
        self.assertFalse(self.due(route_tier=routing.FULL, total=3))          # under four actions
        self.assertFalse(self.due(route_tier=routing.FULL, total=6, lean="fast"))
        self.assertFalse(self.due(route_tier=routing.FULL, total=6, reacted=True))  # the screen reacted to every step

    def test_long_unconfirmed_full_task_still_gets_one(self):
        self.assertTrue(self.due(route_tier=routing.FULL, total=5))

    def test_config_can_turn_it_off_or_restore_the_old_rule(self):
        self.assertFalse(self.due(route_tier=routing.FULL, total=9, cfg={"goal_check": False}))
        self.assertTrue(self.due(route_tier=routing.FAST, total=1, cfg={"goal_check": "always"}))
        self.assertFalse(self.due(route_tier=routing.FULL, total=9, dry=True))


class Models(unittest.TestCase):
    def test_cheap_model_is_the_default_for_a_simple_step(self):
        cfg = dict(nimbusd.DEFAULTS)
        d = routing.Decision(routing.FAST)
        self.assertEqual(routing.pick_model(d, "claude-sonnet-5-5", cfg), "claude-haiku-5-5")
        self.assertEqual(routing.pick_model(routing.Decision(routing.FULL), "claude-sonnet-5-5", cfg), "claude-sonnet-5-5")

    def test_a_claude_id_is_never_handed_to_another_provider_and_empty_means_off(self):
        cfg = dict(nimbusd.DEFAULTS)
        self.assertEqual(routing.pick_model(routing.Decision(routing.FAST), "gpt-5", cfg), "gpt-5")
        self.assertEqual(routing.fast_model({"fast_model": ""}, "claude-sonnet-5-5"), "")
        self.assertEqual(routing.fast_model({"fast_model": "small"}, "gpt-5"), "small")

    def test_brain_is_not_reused_by_default_and_long_histories_retire(self):
        self.assertIs(nimbusd.DEFAULTS["claude_reuse"], False)
        self.assertLessEqual(claude_warm.MAX_REUSE_ASKS, 4)
        self.assertFalse(claude_warm.reusable(alive=True, dirty=False, closed=False, asks=claude_warm.MAX_REUSE_ASKS,
                                              born=time.time(), model="m", want_model="m", skey="s", want_skey="s"))


class Lean(Harness):
    def run_one(self, lean, lead_ms=300):
        t = nimbusd.Task(self.d, "click it", False)
        t.lean = lean
        t.act = lambda a, w: "Clicked"
        t.observer = SimpleNamespace(window_geo=lambda: None, snap=lambda *a, **k: {})
        with mock.patch.object(feedback, "LEAD_MS", lead_ms), mock.patch.object(verify, "kind_of", lambda a: "exempt"), \
                mock.patch.object(nimbusd, "FLY", 0.0):
            t0 = time.perf_counter()
            res = t._run_actions([{"do": "click", "x": 500, "y": 300, "label": "Add"}], [])
            return time.perf_counter() - t0, res

    def setUp(self):
        super().setUp()
        from test_feedback import fake_daemon
        self.d = fake_daemon(FakeBrain())

    def test_quick_actions_skip_the_350ms_target_lead(self):
        normal, res = self.run_one("")
        lean, res2 = self.run_one("instant")
        self.assertGreaterEqual(normal, 0.3)
        self.assertLess(lean, 0.15)
        self.assertTrue(res and res2 and "FAILED" not in res2[0])

    def test_instant_actions_take_no_before_snapshot(self):
        t = nimbusd.Task(self.d, "volume 50", False)
        t.lean = "instant"
        t.act = lambda a, w: "ok"
        snaps = []
        t.observer = SimpleNamespace(window_geo=lambda: snaps.append("geo"), snap=lambda *a, **k: snaps.append("snap") or {})
        with mock.patch.object(verify, "kind_of", lambda a: "pixels"):
            t._run_actions([{"do": "click", "x": 5, "y": 5}], [])
        self.assertEqual(snaps, [])


class FastStep(Harness):
    def setUp(self):
        super().setUp()
        from test_feedback import fake_daemon

        self.brain = OneStepBrain([{"do": "click", "x": 500, "y": 300, "label": "Add a walk-in"}], delay=0.05)
        self.d = fake_daemon(self.brain)
        self.d.take_fast_brain = lambda m: self.brain

    def run_fast(self, reacted=True):
        t = nimbusd.Task(self.d, "click on add a walk-in", False)
        t.act = lambda a, w: "Clicked"
        t.verified = lambda a, before, exp: None
        t.probes_all_changed = lambda: reacted
        t0 = time.perf_counter()
        nimbusd.FB.begin()
        t.claude("claude-haiku-5-5", "click on add a walk-in", fast=True, max_turns=4, escalate="")
        return t, time.perf_counter() - t0

    def test_one_verified_step_is_one_model_call(self):
        t, took = self.run_fast()
        self.assertEqual(self.brain.turns, 1)                      # no goal check, no "anything else?" turn
        self.assertFalse(any(verify.Budget.GOAL_PROMPT in str(c) for c in self.brain.asked))
        self.assertEqual(self.of("exit")[0]["data"]["outcome"], "done")
        self.assertLess(took, 0.6)                                  # model 50 ms + settle; was model x2 + lead + goal check

    def test_a_click_that_did_nothing_still_gets_a_second_look(self):
        t, _ = self.run_fast(reacted=False)
        self.assertEqual(self.brain.turns, 2)

    def test_a_step_with_no_effect_is_not_called_done(self):
        t = nimbusd.Task(self.d, "click on add a walk-in", False)
        t.act = lambda a, w: "Clicked"
        t.verified = lambda a, before, exp: SimpleNamespace(ok=False, why="the screen did not change")
        t.probes_all_changed = lambda: False
        nimbusd.FB.begin()
        t.claude("claude-haiku-5-5", "click on add a walk-in", fast=True, max_turns=4, escalate="")
        self.assertGreaterEqual(self.brain.turns, 2)


class QuickRuleFallback(unittest.TestCase):
    def test_router_quick_rule_with_empty_fast_path_runs_the_rule_not_the_model(self):
        d = mock.Mock()
        d.cfg = {"max_turns": 30}
        d.overlay_until, d.last_app, d.last_task_end, d.pending = 0.0, "", 0.0, None
        d.offline_gate = mock.Mock(return_value=False)
        d.region_engine.return_value.handle_text.return_value = False
        d.screen = mock.Mock()
        d.screen.shot_ex = mock.Mock(return_value=("IMG", {}))
        task = nimbusd.Task(d, "shut chrome please now", True)
        rule = {"do": "window", "what": "close", "target": "chrome"}
        ran = []
        with mock.patch.object(nimbusd, "fast_path", return_value=None), mock.patch.object(nimbusd, "emit"), \
                mock.patch.object(nimbusd.quick, "match", return_value=("Window", rule)), \
                mock.patch.object(nimbusd.Task, "run_actions", lambda self, a, w: ran.append(a) or ["ok"]), \
                mock.patch.object(nimbusd.Task, "windows", return_value=[]), mock.patch.object(nimbusd, "log_line"), \
                mock.patch.object(nimbusd.Task, "claude") as claude:
            t0 = time.perf_counter()
            task.go("big")
            took = time.perf_counter() - t0
        claude.assert_not_called()
        self.assertEqual(ran, [[{"do": "quick", "args": rule}]])
        self.assertLess(took, 0.5)


class SideLane(Harness):
    def busy_daemon(self):
        d = DaemonSide.daemon(self)
        d.quiz = SimpleNamespace(intercept=lambda t: False)
        d.task = SimpleNamespace(stopped=False, _running=True)
        return d

    def start_while_busy(self, d, text, fp):
        acted = []
        with mock.patch.object(nimbusd, "fast_path", return_value=fp), \
                mock.patch.object(nimbusd, "screen_ctx", lambda b: None), \
                mock.patch.object(nimbusd.Task, "act", lambda self, a, w: acted.append(a) or "ok"):
            t0 = time.perf_counter()
            d.start({"cmd": "run", "text": text})
            return acted, time.perf_counter() - t0

    def test_volume_runs_beside_a_working_task(self):
        d = self.busy_daemon()
        live = d.task
        acted, took = self.start_while_busy(d, "volume 50", ("Volume 50%", [{"do": "volume", "set": 50}]))
        self.assertEqual(acted, [{"do": "volume", "set": 50}])
        self.assertIs(d.task, live)                                    # the running task was not touched
        self.assertEqual(self.of("exit")[-1]["data"]["outcome"], "done")
        self.assertLess(took, 0.3)

    def test_anything_else_is_still_turned_away_while_busy(self):
        d = self.busy_daemon()
        acted, _ = self.start_while_busy(d, "close chrome", ("Window", [{"do": "quick", "args": {"do": "window"}}]))
        self.assertEqual(acted, [])
        self.assertEqual(self.of("exit")[-1]["data"]["outcome"], "failed")


if __name__ == "__main__":
    unittest.main()
