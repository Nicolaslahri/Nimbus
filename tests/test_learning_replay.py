"""replay: success, mid-failure, confirm gating, never_replay, timeout, verify hooks, mark_used, event."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import replay  # noqa: E402
from learning.core import Plan, Risk  # noqa: E402
from learning.testing import temp_learner, user_ctx  # noqa: E402

OPEN = {"do": "open", "args": {"target": "firefox"}}
TYPE = {"do": "type", "args": {"text": "hello"}}
KEY = {"do": "key", "args": {"combo": "ctrl+l"}}


class Recorder:
    def __init__(self, **kw): self.kw, self.calls = kw, []

    def mark_used(self, item_id, ok, episode_id=''): self.calls.append((item_id, ok, episode_id))


def plan(*steps, risk=Risk.safe):
    return Plan(list(steps), risk)


class ReplayTests(unittest.TestCase):
    def test_success(self):
        with temp_learner(register=replay) as L:
            ctx = user_ctx(L, "go")
            ctx.used_item_ids.append("item1")
            skills = Recorder()
            L.register_service("skills", skills)
            r = L.service("replay").execute(plan(OPEN, KEY), ctx, L.host)
            self.assertTrue(r.ok)
            self.assertEqual(r.done_steps, 2)
            self.assertIsNone(r.failed_idx)
            self.assertTrue(ctx.replay)
            self.assertEqual(L.host.actions, [{"do": "open", "target": "firefox"}, {"do": "key", "combo": "ctrl+l"}])
            self.assertEqual(skills.calls, [("item1", True, ctx.episode_id)])
            self.assertIsNone(r.hint)

    def test_mid_failure_partial_progress_and_event(self):
        with temp_learner(register=replay) as L:
            ctx = user_ctx(L, "go")
            ctx.used_item_ids.append("item1")
            skills = Recorder()
            L.register_service("skills", skills)
            seen = []
            L.on("on_replay_fail", lambda L_, **kw: seen.append(kw))
            n = [0]

            def run(a):
                n[0] += 1
                if n[0] == 2:
                    return "FAILED: no such window"
                return "ok"
            L.host.run_action = run
            r = L.service("replay").execute(plan(OPEN, TYPE, KEY), ctx, L.host)
            self.assertFalse(r.ok)
            self.assertEqual((r.done_steps, r.failed_idx), (1, 1))
            self.assertEqual(n[0], 2)                        # aborted, step 3 never ran
            self.assertIn("A learned shortcut failed at step 2", r.hint)
            self.assertEqual(skills.calls[0][:2], ("item1", False))
            self.assertEqual(seen[0]["step_idx"], 1)

    def test_exception_aborts(self):
        with temp_learner(register=replay) as L:
            def run(a): raise PermissionError("too risky")
            L.host.run_action = run
            r = L.service("replay").execute(plan(OPEN), user_ctx(L, "go"), L.host)
            self.assertFalse(r.ok)
            self.assertIn("PermissionError", r.error)

    def test_confirm_denied_runs_nothing(self):
        with temp_learner(register=replay, confirm_answer=False) as L:
            skills = Recorder()
            L.register_service("skills", skills)
            r = L.service("replay").execute(plan(OPEN, TYPE, risk=Risk.confirm), user_ctx(L, "go"), L.host)
            self.assertFalse(r.ok)
            self.assertTrue(r.refused)
            self.assertEqual(L.host.actions, [])
            self.assertEqual(skills.calls, [])
            self.assertEqual(len(L.host.confirms), 1)
            self.assertIn("open(target=firefox)", L.host.confirms[0])     # full expanded list shown
            self.assertIn("type(text=hello)", L.host.confirms[0])

    def test_confirm_approved_runs(self):
        with temp_learner(register=replay) as L:
            r = L.service("replay").execute(plan(OPEN, risk=Risk.confirm), user_ctx(L, "go"), L.host)
            self.assertTrue(r.ok)
            self.assertEqual(len(L.host.confirms), 1)

    def test_safe_plan_with_risky_step_still_asks(self):
        with temp_learner(register=replay, confirm_answer=False) as L:
            risky = {"do": "run", "args": {"cmd": "rm -rf ~/stuff"}}
            r = L.service("replay").execute(plan(OPEN, risky), user_ctx(L, "go"), L.host)
            self.assertFalse(r.ok)
            self.assertEqual(L.host.actions, [])

    def test_never_replay_refused_even_if_confirm_would_say_yes(self):
        with temp_learner(register=replay) as L:
            r = L.service("replay").execute(plan(OPEN, risk=Risk.never_replay), user_ctx(L, "go"), L.host)
            self.assertTrue(r.refused)
            self.assertEqual((L.host.actions, L.host.confirms), ([], []))
            bad = {"do": "run", "args": {"cmd": "sudo shutdown now"}}
            r = L.service("replay").execute(plan(bad), user_ctx(L, "go"), L.host)
            self.assertTrue(r.refused)
            self.assertEqual(L.host.actions, [])

    def test_timeout(self):
        with temp_learner(register=replay) as L:
            def slow(a):
                time.sleep(0.5)
                return "ok"
            L.host.run_action = slow
            svc = L.service("replay")
            svc.step_timeout = 0.05
            t = time.time()
            r = svc.execute(plan(OPEN, KEY), user_ctx(L, "go"), L.host)
            self.assertLess(time.time() - t, 0.4)
            self.assertFalse(r.ok)
            self.assertEqual(r.failed_idx, 0)
            self.assertIn("timed out", r.error)

    def test_step_timeout_override(self):
        with temp_learner(register=replay) as L:
            def slow(a):
                time.sleep(0.15)
                return "ok"
            L.host.run_action = slow
            svc = L.service("replay")
            svc.step_timeout = 0.02
            r = svc.execute(plan({**OPEN, "timeout": 2}), user_ctx(L, "go"), L.host)
            self.assertTrue(r.ok)

    def test_verify_step_expect_failure(self):
        with temp_learner(register=replay) as L:
            class V:
                def step_expect(self, step, host, context):
                    return "window title did not change" if step["do"] == "type" else None
            L.register_service("verify", V())
            r = L.service("replay").execute(plan(OPEN, TYPE, KEY), user_ctx(L, "go"), L.host)
            self.assertFalse(r.ok)
            self.assertEqual((r.done_steps, r.failed_idx), (1, 1))
            self.assertIn("did not change", r.error)
            self.assertEqual(len(L.host.actions), 2)

    def test_verify_postcondition_failure(self):
        with temp_learner(register=replay) as L:
            class V:
                def postcondition(self, plan_, host, context): return False
            L.register_service("verify", V())
            skills = Recorder()
            L.register_service("skills", skills)
            ctx = user_ctx(L, "go")
            ctx.used_item_ids.append("s1")
            r = L.service("replay").execute(plan(OPEN), ctx, L.host)
            self.assertFalse(r.ok)
            self.assertEqual(r.failed_idx, 0)
            self.assertEqual(skills.calls[0][:2], ("s1", False))

    def test_real_verify_module_and_item_post(self):
        from learning import verify
        from learning.testing import skill_draft
        with temp_learner(register=verify) as L:
            replay.register(L)
            L.host.window = ("kitty", "editing notes")
            ctx = user_ctx(L, "go")
            # step expectation from the real verify module: title must match
            ok_step = {**OPEN, "expect": {"kind": "window_title_re", "pattern": "notes"}}
            self.assertTrue(L.service("replay").execute(plan(ok_step), ctx, L.host).ok)
            bad_step = {**OPEN, "expect": {"kind": "window_title_re", "pattern": "zzz"}}
            r = L.service("replay").execute(plan(bad_step), user_ctx(L, "go"), L.host)
            self.assertFalse(r.ok)
            self.assertEqual(r.failed_idx, 0)
            # item-level postcondition
            from learning.core import Item  # noqa: F401
            it = L.propose(user_ctx(L, "remember how", "user_voice"), skill_draft("t1", post={
                "kind": "window_title_re", "pattern": "never matches"}))
            c = user_ctx(L, "go")
            c.used_item_ids.append(it.item_id)
            r = L.service("replay").execute(plan(OPEN), c, L.host)
            self.assertFalse(r.ok)
            self.assertIn("postcondition", r.error)

    def test_broken_services_do_not_crash(self):
        with temp_learner(register=replay) as L:
            class Boom:
                def mark_used(self, *a, **k): raise RuntimeError("x")
            L.register_service("skills", Boom())
            ctx = user_ctx(L, "go")
            ctx.used_item_ids.append("s1")
            self.assertTrue(L.service("replay").execute(plan(OPEN), ctx, L.host).ok)

    def test_empty_plan_and_module_function(self):
        with temp_learner(register=replay) as L:
            self.assertFalse(replay.execute(Plan([], Risk.safe, "needs firefox in front"), user_ctx(L, "go"), L.host,
                                            learner=L).ok)
            self.assertTrue(replay.execute(plan(OPEN), user_ctx(L, "go"), L.host, learner=L).ok)

    def test_should_stop(self):
        with temp_learner(register=replay) as L:
            r = L.service("replay").execute(plan(OPEN, KEY), user_ctx(L, "go"), L.host, should_stop=lambda: True)
            self.assertFalse(r.ok)
            self.assertEqual(L.host.actions, [])


    def test_user_stop_is_not_a_skill_failure(self):
        with temp_learner(register=replay) as L:
            ctx = user_ctx(L, "go")
            ctx.used_item_ids.append("item1")
            skills = Recorder()
            L.register_service("skills", skills)
            seen = []
            L.on("on_replay_fail", lambda L_, **kw: seen.append(kw))
            r = L.service("replay").execute(plan(OPEN), ctx, L.host, should_stop=lambda: True)
            self.assertFalse(r.ok)
            self.assertEqual(skills.calls, [])       # no failure evidence against the skill
            self.assertEqual(seen, [])

    def test_tainted_turn_never_replays_risky_steps(self):
        with temp_learner(register=replay) as L:
            ctx = user_ctx(L, "go")
            ctx.taint("web page")
            L.host.confirm_answer = True
            r = L.service("replay").execute(plan(OPEN, risk=Risk.confirm), ctx, L.host)
            self.assertTrue(r.refused)
            self.assertEqual(L.host.actions, [])


if __name__ == "__main__":
    unittest.main()
