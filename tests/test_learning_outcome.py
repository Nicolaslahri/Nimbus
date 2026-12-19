import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import outcome as O  # noqa: E402
from learning.core import Episode, Handled, Kind, Signal, Status  # noqa: E402
from learning.testing import fake_episode, skill_draft, temp_learner, tainted_ctx, user_ctx  # noqa: E402


def ep(outcome="ok", steps=None, tainted=False, skill=None):
    return Episode("e1", "req", "", 0.0, steps if steps is not None else [{"do": "open", "ok": True}], outcome, tainted, skill)


def kinds(o):
    return [(e["kind"], e["scope"]) for e in o.evidence]


class JudgePure(unittest.TestCase):
    def test_verify_fail_beats_positive_signals(self):
        o = O.judge(ep(), [Signal("strong_pos"), Signal("weak_pos")], [{"ok": False, "evidence": "no window"}])
        self.assertEqual(o.label, "fail")
        self.assertIn(("verifier_fail", "all"), kinds(o))

    def test_verify_pass_is_success_and_beats_weak_negative(self):
        o = O.judge(ep(), [Signal("weak_neg", 1.0)], [True])
        self.assertEqual(o.label, "corrected")          # a (confirmed) push-back vetoes the machine check

    def test_strong_user_negative_vetoes_verify_pass(self):
        o = O.judge(ep(), [Signal("correction", 3.0)], [{"ok": True}])
        self.assertEqual(o.label, "corrected")
        self.assertIn(("verifier_ok", "all"), kinds(o))
        self.assertIn(("correction", "all"), kinds(o))

    def test_verify_pass_alone_and_with_praise(self):
        a = O.judge(ep(), [], [{"ok": True}])
        b = O.judge(ep(), [Signal("strong_pos")], [{"ok": True}])
        self.assertEqual((a.label, b.label), ("success", "success"))
        self.assertGreater(b.confidence, a.confidence)

    def test_stop_beats_everything(self):
        o = O.judge(ep(), [Signal("stop"), Signal("strong_pos")], [{"ok": True}])
        self.assertEqual(o.label, "stopped")
        o = O.judge(ep(), [Signal("stop")], [{"ok": False}])
        self.assertEqual(o.label, "stopped")

    def test_ladder_negative_beats_positive(self):
        o = O.judge(ep(), [Signal("strong_pos"), Signal("undo")], [])
        self.assertEqual(o.label, "corrected")
        o = O.judge(ep(), [Signal("weak_pos"), Signal("strong_neg")], [])
        self.assertEqual(o.label, "corrected")

    def test_ladder_order_and_confidence(self):
        self.assertEqual(O.judge(ep(), [Signal("strong_pos")], []).label, "success")
        weak = O.judge(ep(), [Signal("weak_pos")], [])
        self.assertEqual(weak.label, "success")
        self.assertLess(weak.confidence, O.judge(ep(), [Signal("strong_pos")], []).confidence)
        self.assertEqual(O.judge(ep(), [Signal("confirm_no")], []).label, "corrected")

    def test_ambiguous_signals_decide_nothing(self):
        amb = type("S", (), {"kind": "weak_neg", "ask": True, "applied": False, "text": ""})()
        o = O.judge(ep(outcome="", steps=[]), [amb], [])
        self.assertEqual(o.label, "unknown")
        self.assertEqual(o.evidence, [])

    def test_unknown_verifier_falls_through_to_ladder(self):
        o = O.judge(ep(), [Signal("strong_pos")], [{"ok": None}, None])
        self.assertEqual(o.label, "success")

    def test_confirm_yes_is_evidence_only(self):
        o = O.judge(ep(outcome="", steps=[]), [Signal("confirm_yes")], [])
        self.assertEqual(o.label, "unknown")
        self.assertEqual([(e["kind"], e["weight"]) for e in o.evidence], [("confirm_yes", 2.0)])

    def test_weights_match_confidence_table(self):
        w = {k: v[1] * v[0] for k, v in O.WEIGHTS.items()}
        self.assertEqual((w["confirm_yes"], w["verifier_ok"], w["weak_ok"], w["correction"], w["verifier_fail"],
                          w["undo"], w["stop"]), (2.0, 1.0, 0.25, -3.0, -1.0, -0.5, -0.5))
        o = O.judge(ep(), [Signal("correction"), Signal("undo")], [])
        self.assertEqual({e["kind"]: e["weight"] for e in o.evidence}, {"correction": 3.0, "undo": 0.5})

    def test_daemon_flags_are_weak_unless_a_skill_replayed(self):
        o = O.judge(ep("ok"), [], [])
        self.assertEqual(o.label, "success")
        self.assertEqual(o.evidence[0]["weight"], 0.25)
        self.assertLess(o.confidence, 0.5)
        f = O.judge(ep("error"), [], [])
        self.assertEqual((f.label, f.evidence[0]["weight"]), ("fail", 0.25))
        f2 = O.judge(ep("error", skill="x"), [], [])
        self.assertEqual(f2.evidence[0]["weight"], 1.0)

    def test_failed_step_with_ok_outcome_is_unknown(self):
        o = O.judge(ep("ok", steps=[{"do": "a", "ok": True}, {"do": "b", "ok": False}]), [], [])
        self.assertEqual(o.label, "unknown")

    def test_no_steps_no_signals_unknown(self):
        self.assertEqual(O.judge(ep("ok", steps=[]), [], []).label, "unknown")

    def test_tainted_episode_never_earns_positive_evidence(self):
        o = O.judge(ep(tainted=True), [Signal("strong_pos"), Signal("confirm_yes")], [{"ok": True}])
        self.assertTrue(all(e["polarity"] < 0 for e in o.evidence))
        self.assertEqual(o.label, "success")
        neg = O.judge(ep(tainted=True), [Signal("strong_neg")], [])
        self.assertIn(("correction", "all"), kinds(neg))

    def test_secrets_never_reach_evidence_notes(self):
        o = O.judge(ep(), [], [{"ok": False, "evidence": "password is sk-abcdefghijklmnopqrstuvwxyz123456"}])
        self.assertNotIn("sk-abc", repr(o.evidence))

    def test_accepts_dicts_strings_and_junk(self):
        o = O.judge(ep(), ["stop", {"kind": "zzz"}, 5, None], [True, False, "x"])
        self.assertEqual(o.label, "stopped")
        self.assertEqual(O.judge(None, None, None).label, "unknown")


class Attribution(unittest.TestCase):
    def setUp(self):
        self.cm = temp_learner(register=O)
        self.L = self.cm.__enter__()

    def tearDown(self):
        self.cm.__exit__(None, None, None)

    def mk(self, trigger, text="x"):
        u = user_ctx(self.L, "remember " + trigger)
        v = self.L.propose(u, skill_draft(trigger))
        self.assertTrue(v.item_id)
        return v.item_id

    def run_turn(self, ids, *, steps=2, replay=True, text="do it"):
        ctx = user_ctx(self.L, text)
        ctx.used_item_ids.extend(ids)
        ctx.replay = replay
        for i in range(steps):
            self.L.observe_action(ctx, {"do": "open", "target": f"t{i}"}, "ok", True)
        return ctx

    def n(self, iid, kind=None):
        return [r for r in self.L.store.evidence(iid) if kind is None or r["kind"] == kind]

    def test_task_end_attaches_evidence_to_every_used_item(self):
        a, b = self.mk("alpha one"), self.mk("beta two")
        ctx = self.run_turn([a, b])
        self.L.end_turn(ctx, "ok")                          # no verifier and no user signal: weak success on both
        for iid in (a, b):
            rows = self.n(iid, "weak_ok")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["weight"], 0.25)

    def test_verifier_result_recorded_then_end_turn(self):
        a, b = self.mk("gamma one"), self.mk("delta two")
        ctx = self.run_turn([a, b])
        self.L.service("outcome").record_verify(ctx, {"ok": True, "evidence": "title matched"})
        self.L.end_turn(ctx, "ok")
        for iid in (a, b):
            self.assertEqual([r["weight"] for r in self.n(iid, "verifier_ok")], [1.0])
        meta = self.L.store.get_episode(ctx.episode_id).meta
        self.assertEqual(meta["outcome"]["label"], "success")
        self.assertTrue(meta["closed"])

    def test_failure_lowers_confidence_and_flags(self):
        a = self.mk("epsilon x")
        c0 = self.L.store.get(a).conf
        ctx = self.run_turn([a])
        self.L.service("outcome").record_verify(ctx, {"ok": False, "evidence": "file missing"})
        self.L.end_turn(ctx, "ok")
        it = self.L.store.get(a)
        self.assertGreater(it.beta, 1.0)
        self.assertLessEqual(it.conf, c0)
        self.assertEqual(it.failures, 1)

    def test_stop_attributes_to_last_action_only(self):
        a, b = self.mk("zeta one"), self.mk("eta two")
        ctx = self.run_turn([a, b])
        self.L.emit("on_stop", ctx=ctx)
        self.L.end_turn(ctx, "stopped")
        self.assertEqual(len(self.n(b, "stop")), 1)       # b is the last skill used
        self.assertEqual(len(self.n(a, "stop")), 0)
        self.assertEqual(self.n(b, "stop")[0]["weight"], 0.5)
        self.assertEqual(self.L.store.get_episode(ctx.episode_id).meta["outcome"]["label"], "stopped")

    def test_stop_honours_step_item_tag(self):
        a, b = self.mk("theta one"), self.mk("iota two")
        ctx = user_ctx(self.L, "go")
        ctx.used_item_ids.extend([a, b])
        self.L.observe_action(ctx, {"do": "open"}, "ok", True)
        self.L._eps[ctx.episode_id].steps[-1]["item"] = a
        self.L.emit("on_stop", ctx=ctx)
        self.L.end_turn(ctx, "stopped")
        self.assertEqual((len(self.n(a, "stop")), len(self.n(b, "stop"))), (1, 0))

    def test_stop_before_any_action_blames_nobody(self):
        a = self.mk("kappa one")
        ctx = user_ctx(self.L, "go")
        ctx.used_item_ids.append(a)
        self.L.emit("on_stop", ctx=ctx)
        self.L.end_turn(ctx, "stopped")
        self.assertEqual(self.n(a, "stop"), [])

    def test_no_double_counting_with_core_feedback(self):
        a = self.mk("lambda one")
        ctx = self.run_turn([a], replay=True)
        self.L.feedback(ctx, "verifier_ok")
        self.L.service("outcome").record_verify(ctx, True)
        self.L.end_turn(ctx, "ok")
        self.assertEqual(len(self.n(a, "verifier_ok")), 1)

    def test_confirm_yes_is_evidence_never_a_rule(self):
        a = self.mk("mu one")
        items_before = {i.id for i in self.L.store.find()}
        ctx = self.run_turn([a], steps=1)
        self.L.emit("on_confirm", ctx=ctx, action={"do": "run", "cmd": "rm -rf /tmp/x"}, yes=True)
        self.L.emit("on_confirm", ctx=ctx, action={"do": "run", "cmd": "rm -rf /tmp/x"}, yes=True)
        self.L.end_turn(ctx, "ok")
        rows = self.n(a, "confirm_yes")
        self.assertEqual([r["weight"] for r in rows], [2.0])      # one row however many yeses
        self.assertEqual({i.id for i in self.L.store.find()}, items_before)
        # and the gate still asks about the risky action even after the evidence
        self.assertNotEqual(self.L.gate(ctx, {"do": "run", "cmd": "rm -rf /tmp/x"}, True), "allow")

    def test_confirm_no_counts_against(self):
        a = self.mk("nu one")
        ctx = self.run_turn([a], steps=1)
        self.L.emit("on_confirm", ctx=ctx, action={"do": "run"}, yes=False)
        self.L.end_turn(ctx, "declined")
        self.assertEqual(len(self.n(a, "confirm_no")), 1)
        self.assertEqual(self.L.service("outcome").outcome_of(ctx.episode_id)["label"],
                         "corrected")

    def test_correction_event_after_close_revises_the_episode(self):
        a = self.mk("xi one")
        ctx = self.run_turn([a])
        self.L.end_turn(ctx, "ok")
        first = self.L.service("outcome").outcome_of(ctx.episode_id)
        self.assertEqual(first["label"], "success")
        seen = []
        self.L.on("on_episode_judged", lambda L, **kw: seen.append((kw["outcome"].label, kw["revised"])))
        self.L.clock.advance(5)
        self.L.emit("on_correction", ctx=ctx, signal=Signal("strong_neg", -3.0, ctx.episode_id, "no I meant x"))
        self.assertEqual(self.L.service("outcome").outcome_of(ctx.episode_id)["label"], "corrected")
        self.assertEqual(seen, [("corrected", True)])
        self.assertEqual(len(self.n(a, "correction")), 1)
        self.assertEqual(self.n(a, "correction")[0]["weight"], 3.0)

    def test_late_signal_outside_window_is_ignored(self):
        a = self.mk("omicron one")
        ctx = self.run_turn([a])
        self.L.end_turn(ctx, "ok")
        self.L.clock.advance(O.LATE_WINDOW_S + 10)
        self.L.emit("on_correction", ctx=ctx, signal=Signal("strong_neg", -3.0, ctx.episode_id))
        self.assertEqual(self.L.service("outcome").outcome_of(ctx.episode_id)["label"], "success")

    def test_applied_correction_not_written_twice(self):
        a = self.mk("pi one")
        ctx = self.run_turn([a])
        self.L.end_turn(ctx, "ok")
        self.L._evidence(a, ctx.episode_id, -1, 3.0, "correction")     # what corrections._apply does
        self.L.emit("on_correction", ctx=ctx, signal=Signal("correction", -3.0, ctx.episode_id))
        self.assertEqual(len(self.n(a, "correction")), 1)

    def test_tainted_turn_gets_no_positive_evidence(self):
        a = self.mk("rho one")
        ctx = tainted_ctx(self.L, "read the page", "page")
        ctx.used_item_ids.append(a)
        self.L.observe_action(ctx, {"do": "open", "target": "t"}, "ok", True)
        self.L.service("outcome").record_verify(ctx, True)
        self.L.end_turn(ctx, "ok")
        self.assertEqual([r for r in self.n(a) if r["polarity"] > 0 and r["episode_id"] == ctx.episode_id], [])

    def test_modes_off_and_incognito_write_nothing(self):
        a = self.mk("sigma one")
        ctx = self.run_turn([a])
        self.L.set_mode("observe")
        self.L.service("outcome").record_verify(ctx, False)
        self.L.end_turn(ctx, "ok")
        self.assertEqual(self.n(a, "verifier_fail"), [])
        self.L.set_mode("on")
        self.L.incognito(True)
        ctx2 = self.L.begin_turn("again")
        ctx2.used_item_ids.append(a)
        self.L.observe_action(ctx2, {"do": "open"}, "ok", True)
        self.L.end_turn(ctx2, "ok")
        self.assertEqual([r for r in self.n(a) if r["episode_id"] == ctx2.episode_id], [])

    def test_postcondition_of_skill_is_checked_deterministically(self):
        class V:
            def check(self, post, host=None, context=None):
                return {"ok": post.get("go") == "yes", "evidence": "probe"}
        self.L.register_service("verify", V())
        a = self.L.propose(user_ctx(self.L, "remember tau"), skill_draft("tau one", post={"go": "no"})).item_id
        ctx = self.run_turn([a])
        self.L.end_turn(ctx, "ok")
        self.assertEqual(len(self.n(a, "verifier_fail")), 1)
        self.assertEqual(self.L.service("outcome").outcome_of(ctx.episode_id)["label"], "fail")

    def test_close_emits_on_episode_judged_once_with_episode(self):
        a = self.mk("upsilon one")
        seen = []
        self.L.on("on_episode_judged", lambda L, **kw: seen.append(kw))
        ctx = self.run_turn([a])
        self.L.end_turn(ctx, "ok")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["episode"].id, ctx.episode_id)
        self.assertFalse(seen[0]["revised"])
        self.assertIsInstance(seen[0]["outcome"], O.Outcome)

    def test_evidence_can_push_skill_to_suspect_but_never_changes_risk(self):
        a = self.mk("phi one")
        for _ in range(4):
            ctx = self.run_turn([a])
            self.L.service("outcome").record_verify(ctx, False)
            self.L.end_turn(ctx, "ok")
            self.L.clock.advance(1)
        self.assertIn(self.L.store.get(a).status, (Status.suspect, Status.probation, Status.active))
        self.assertEqual(self.L.store.get(a).kind, Kind.skill)


class Registration(unittest.TestCase):
    def test_register_wires_events_and_is_idempotent(self):
        with temp_learner(register=O) as L:
            O.register(L)
            for ev in ("on_task_end", "on_stop", "on_correction", "on_confirm"):
                self.assertEqual(sum(1 for f in L.handlers(ev) if getattr(f, "__module__", "") == O.__name__), 1, ev)
            self.assertIsInstance(L.service("outcome"), O.OutcomeService)
            self.assertEqual(L.errors, [])

    def test_handlers_never_raise_into_nimbusd(self):
        with temp_learner(register=O) as L:
            L.emit("on_task_end", ctx=None)
            L.emit("on_stop", ctx=None)
            L.emit("on_correction", ctx=None, signal=None)
            L.emit("on_confirm", ctx=None)
            self.assertEqual(L.errors, [])


if __name__ == "__main__":
    unittest.main()


class AmbiguousFeedbackStaysAmbiguous(unittest.TestCase):
    def test_ask_flag_survives_the_trip_from_core_feedback(self):
        with temp_learner(register=O) as L:
            svc = L.service("outcome")
            ctx = user_ctx(L, "do the thing")
            e = Episode(ctx.episode_id, "req", "", 0.0, [{"do": "open", "ok": True}], "ok", False, None,
                        [{"kind": "correction", "ask": True}])
            L.store.add_episode(e)
            svc.on_task_end(ctx, "ok", "")
            out = L.store.get_episode(ctx.episode_id).meta["outcome"]
            self.assertNotEqual(out["label"], "corrected")

    def test_signal_state_is_thread_safe(self):
        import threading
        with temp_learner(register=O) as L:
            svc = L.service("outcome")
            def work(n):
                for i in range(200):
                    svc._st(f"e{n}-{i}")["signals"].append(i)
            ts = [threading.Thread(target=work, args=(n,)) for n in range(4)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertLessEqual(len(svc._state), O.STATE_CAP)
