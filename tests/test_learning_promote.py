"""promote: every lifecycle transition, user-only gates, taint, and audit invariants with quarantine."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import promote  # noqa: E402
from learning.core import Item, Kind, Origin, Status, Trust, new_id  # noqa: E402
from learning.testing import fake_episode, temp_learner, tainted_ctx, user_ctx  # noqa: E402

DAY = 86400.0
SAFE = [{"do": "open", "args": {"target": "firefox"}}]


def mk(L, status=Status.probation, kind=Kind.skill, trust=Trust.USER_VOICE, source="teach", body=None, text="open ff",
       alpha=1.0, beta=1.0, **kw):
    it = Item(new_id(L.clock()), kind, "global", text, "open ff", body if body is not None else {"steps": SAFE},
              trust, status, source, 0.5, alpha, beta, created=L.clock(), last_used=L.clock(), **kw)
    return L.store.put(it, "test", "seed")


def ev(L, it, kind="success", pol=1, w=1.0, day_offset=0.0, eid=""):
    L.store.add_evidence(it.id, eid, pol, w, kind, at=L.clock() + day_offset * DAY)


def good(L, it, n=3, days=(0, 1, 2)):
    for i in range(n):
        ev(L, it, "success", day_offset=days[i % len(days)] * 0 + i * 0.0 + (days[i % len(days)]))


class Base(unittest.TestCase):
    def setUp(self):
        self._cm = temp_learner(register=promote)
        self.L = self._cm.__enter__()
        self.P = self.L.service("promote")

    def tearDown(self):
        self._cm.__exit__(None, None, None)

    def status(self, it):
        return self.L.store.get(it.id).status


class EvaluateTests(Base):
    def test_quarantine_never_moves_by_itself(self):
        it = mk(self.L, Status.quarantine)
        for _ in range(5):
            ev(self.L, it, "verifier_ok")
        self.assertIsNone(self.P.evaluate(it))
        self.assertEqual(self.P.sweep([it.id]), {})
        self.assertEqual(self.status(it), Status.quarantine)

    def test_quarantine_to_candidate_only_by_clean_user_ctx(self):
        L = self.L
        it = mk(L, Status.quarantine)
        self.assertIsNone(self.P.user_accept(it.id, tainted_ctx(L, "yes accept")))
        self.assertIsNone(self.P.user_accept(it.id, user_ctx(L, "accept", Origin.model)))
        self.assertIsNone(self.P.user_accept(it.id, user_ctx(L, "accept", Origin.system)))
        self.assertIsNone(self.P.user_accept(it.id, None))
        self.assertEqual(self.status(it), Status.quarantine)
        got = self.P.user_accept(it.id, user_ctx(L, "accept that"))
        self.assertEqual(got.status, Status.candidate)
        self.assertEqual(L.store.changelog(it.id, 1)[0]["actor"], "user")
        # the generic apply path refuses to leave quarantine for a non-user actor
        it2 = mk(L, Status.quarantine)
        self.assertIsNone(self.P.apply(it2.id, Status.candidate))

    def test_candidate_to_probation_on_verifier_pass(self):
        it = mk(self.L, Status.candidate, trust=Trust.MODEL_OBS)
        self.assertIsNone(self.P.evaluate(it))
        ev(self.L, it, "verifier_ok")
        self.assertEqual(self.P.evaluate(it), Status.probation)
        self.assertEqual(self.P.sweep(), {it.id: "probation"})
        self.assertEqual(self.status(it), Status.probation)

    def test_candidate_to_probation_on_yes_save_that(self):
        L = self.L
        it = mk(L, Status.candidate, trust=Trust.MODEL_OBS)
        self.assertIsNone(self.P.confirm_save(it.id, tainted_ctx(L, "yes save that")))
        self.assertEqual(self.status(it), Status.candidate)
        got = self.P.confirm_save(it.id, user_ctx(L, "yes, save that"))
        self.assertEqual(got.status, Status.probation)

    def test_external_candidate_never_promotes(self):
        it = mk(self.L, Status.candidate, trust=Trust.EXTERNAL)
        ev(self.L, it, "verifier_ok")
        self.assertIsNone(self.P.evaluate(it))
        self.assertIsNone(self.P.confirm_save(it.id, user_ctx(self.L, "yes save")))

    def test_tainted_episode_evidence_does_not_count(self):
        L = self.L
        it = mk(L, Status.candidate, trust=Trust.MODEL_OBS)
        ep = fake_episode(L, tainted=True)
        ev(L, it, "verifier_ok", eid=ep.id)
        self.assertIsNone(self.P.evaluate(it))

    def test_probation_to_active_happy_path(self):
        L = self.L
        it = mk(L, alpha=7.0, beta=1.0)
        for d in (0, 0.5, 1.2):
            ev(L, it, "success", day_offset=d)
        self.assertEqual(self.P.evaluate(it), Status.active)
        self.assertEqual(self.P.sweep(), {it.id: "active"})

    def test_probation_needs_three_successes(self):
        L = self.L
        it = mk(L, alpha=7.0)
        ev(L, it, day_offset=0)
        ev(L, it, day_offset=1.5)
        self.assertIsNone(self.P.evaluate(it))

    def test_probation_needs_two_distinct_days(self):
        L = self.L
        it = mk(L, alpha=7.0)
        for _ in range(4):
            ev(L, it, day_offset=0.1)
        self.assertIsNone(self.P.evaluate(it))

    def test_probation_blocked_by_one_correction(self):
        L = self.L
        it = mk(L, alpha=7.0)
        for d in (0, 1, 2):
            ev(L, it, day_offset=d)
        ev(L, it, "correction", -1, 3.0, 2)
        ev(L, it, day_offset=3)               # the last outcome is a success again
        self.assertIsNone(self.P.evaluate(it))

    def test_probation_blocked_by_low_confidence(self):
        L = self.L
        it = mk(L, alpha=1.0, beta=1.0)       # lcb well under 0.7
        for d in (0, 1, 2):
            ev(L, it, day_offset=d)
        self.assertLess(L.item_conf(it), 0.7)
        self.assertIsNone(self.P.evaluate(it))

    def test_external_trust_never_becomes_active(self):
        L = self.L
        it = mk(L, trust=Trust.EXTERNAL, alpha=9.0)
        for d in (0, 1, 2):
            ev(L, it, day_offset=d)
        self.assertIsNone(self.P.evaluate(it))

    def test_tainted_successes_never_promote(self):
        L = self.L
        it = mk(L, alpha=9.0)
        ep = fake_episode(L, tainted=True)
        for d in (0, 1, 2):
            ev(L, it, day_offset=d, eid=ep.id)
        self.assertIsNone(self.P.evaluate(it))

    def test_deterministic_postcondition_shortcut(self):
        L = self.L
        post = {"steps": SAFE, "postcondition": {"kind": "window_title", "spec": "Firefox"}}
        it = mk(L, body=post, alpha=1.0)
        ev(L, it)
        self.assertIsNone(self.P.evaluate(it))            # one repeat is not enough
        ev(L, it)                                          # same day, 2 successes, no correction
        self.assertEqual(self.P.evaluate(it), Status.active)
        ev(L, it, "correction", -1, 3.0)
        self.assertIsNone(self.P.evaluate(self.L.store.get(it.id)))

    def test_vague_postcondition_gets_no_shortcut(self):
        L = self.L
        it = mk(L, body={"steps": SAFE, "postcondition": {"kind": "llm", "spec": "looks right"}})
        ev(L, it)
        ev(L, it)
        self.assertIsNone(self.P.evaluate(it))

    def test_non_skill_gets_no_shortcut(self):
        L = self.L
        it = mk(L, kind=Kind.fact, body={"postcondition": {"kind": "x"}})
        ev(L, it)
        ev(L, it)
        self.assertIsNone(self.P.evaluate(it))

    def test_active_to_suspect_two_consecutive_failures(self):
        L = self.L
        it = mk(L, Status.active)
        ev(L, it, "success", day_offset=-3)
        ev(L, it, "verifier_fail", -1, 1.0, -2)
        self.assertIsNone(self.P.evaluate(it))
        ev(L, it, "fail", -1, 1.0, -1)
        self.assertEqual(self.P.evaluate(it), Status.suspect)

    def test_active_failure_streak_broken_by_success(self):
        L = self.L
        it = mk(L, Status.active)
        ev(L, it, "fail", -1, 1.0, -3)
        ev(L, it, "success", day_offset=-2)
        ev(L, it, "fail", -1, 1.0, -1)
        self.assertIsNone(self.P.evaluate(it))

    def test_active_to_suspect_low_recent_rate(self):
        L = self.L
        it = mk(L, Status.active)
        seq = [True, False, True, False, True, False, True, False, True, True]     # 60% is not below 60%
        for i, ok in enumerate(seq):
            ev(L, it, "success" if ok else "fail", 1 if ok else -1, 1.0, -10 + i)
        self.assertIsNone(self.P.evaluate(it))
        seq2 = [True, False, True, False, False, True, False, True, False, True]   # 50%
        it2 = mk(L, Status.active)
        for i, ok in enumerate(seq2):
            ev(L, it2, "success" if ok else "fail", 1 if ok else -1, 1.0, -10 + i)
        self.assertEqual(self.P.evaluate(it2), Status.suspect)

    def test_rate_needs_a_sample(self):
        L = self.L
        it = mk(L, Status.active)
        ev(L, it, "success", day_offset=-4)
        ev(L, it, "fail", -1, 1.0, -3)
        ev(L, it, "success", day_offset=-2)
        ev(L, it, "fail", -1, 1.0, -1)
        self.assertIsNone(self.P.evaluate(it))            # 50% but only 4 outcomes and no 2-in-a-row

    def test_pinned_is_never_demoted(self):
        L = self.L
        it = mk(L, Status.active, pinned=True)
        ev(L, it, "fail", -1, 1.0, -2)
        ev(L, it, "fail", -1, 1.0, -1)
        self.assertIsNone(self.P.evaluate(it))

    def test_weak_signals_do_not_count_as_outcomes(self):
        L = self.L
        it = mk(L, Status.active)
        ev(L, it, "weak_ok", 1, 0.25, -3)
        ev(L, it, "weak_ok", 1, 0.25, -2)
        ev(L, it, "fail", -1, 1.0, -1)
        self.assertIsNone(self.P.evaluate(it))

    def test_probation_two_failures_to_suspect(self):
        L = self.L
        it = mk(L)
        ev(L, it, "fail", -1, 1.0, -2)
        ev(L, it, "stop", -1, 0.5, -1)
        self.assertEqual(self.P.evaluate(it), Status.suspect)

    def test_suspect_to_archived_after_two_failed_repairs(self):
        L = self.L
        it = mk(L, Status.suspect)
        ev(L, it, "repair_fail", -1, 1.0, 0)
        self.assertIsNone(self.P.evaluate(it))
        ev(L, it, "repair_fail", -1, 1.0, 0.1)
        self.assertEqual(self.P.evaluate(it), Status.archived)

    def test_suspect_to_archived_when_unused_30_days(self):
        L = self.L
        it = mk(L, Status.suspect)
        L.clock.advance(29 * DAY)
        self.assertIsNone(self.P.evaluate(it))
        L.clock.advance(2 * DAY)
        self.assertEqual(self.P.evaluate(it), Status.archived)

    def test_suspect_repaired_goes_back_on_probation(self):
        L = self.L
        it = mk(L, Status.suspect)
        ev(L, it, "repair_fail", -1, 1.0, 0)
        ev(L, it, "repair_ok", 1, 1.0, 0.2)
        self.assertEqual(self.P.evaluate(it), Status.probation)

    def test_repair_resets_failure_window(self):
        L = self.L
        it = mk(L, Status.active)
        ev(L, it, "fail", -1, 1.0, -3)
        ev(L, it, "fail", -1, 1.0, -2)
        ev(L, it, "repair_ok", 1, 1.0, -1)
        self.assertIsNone(self.P.evaluate(it))

    def test_archived_restorable_by_user_only(self):
        L = self.L
        it = mk(L, Status.archived)
        self.assertIsNone(self.P.evaluate(it))
        self.assertIsNone(self.P.restore(it.id, tainted_ctx(L, "restore")))
        self.assertIsNone(self.P.restore(it.id, user_ctx(L, "restore", Origin.model)))
        got = self.P.restore(it.id, user_ctx(L, "bring that back"))
        self.assertEqual(got.status, Status.probation)          # earns active again, no shortcut

    def test_superseded_archived_is_not_restorable(self):
        L = self.L
        new = mk(L, Status.active)
        old = L.store.put(mk(L, Status.archived).replace(superseded_by=new.id), "test", "x")
        self.assertIsNone(self.P.restore(old.id, user_ctx(L, "restore")))

    def test_disabled_and_tombstone_stay(self):
        L = self.L
        for st in (Status.disabled, Status.tombstone):
            it = mk(L, st)
            for d in (0, 1, 2):
                ev(L, it, day_offset=d)
            self.assertIsNone(self.P.evaluate(it))

    def test_one_episode_with_many_rows_is_one_success(self):
        L = self.L
        it = mk(L, Status.probation, body={"steps": SAFE, "postcondition": {"kind": "window_title", "value": "x"}})
        for k in ("verifier_ok", "success", "confirm_yes"):
            ev(L, it, k, eid="ep1")
        self.assertEqual(self.P.stats(it)["successes"], 1)
        self.assertIsNone(self.P.evaluate(it))                      # one run never promotes, even with a postcondition
        ev(L, it, "success", eid="ep2")
        self.assertEqual(self.P.evaluate(it), Status.active)

    def test_one_bad_episode_is_one_failure(self):
        L = self.L
        it = mk(L, Status.active)
        ev(L, it, "correction", -1, 3.0, eid="epx")
        ev(L, it, "fail", -1, 1.0, eid="epx")
        self.assertEqual(self.P.stats(it)["consec_fail"], 1)
        self.assertIsNone(self.P.evaluate(it))

    def test_public_apply_cannot_pose_as_the_user(self):
        L = self.L
        q = mk(L, Status.quarantine)
        self.assertIsNone(self.P.apply(q.id, Status.candidate, actor="user"))
        a = mk(L, Status.archived)
        self.assertIsNone(self.P.apply(a.id, Status.probation, actor="user"))
        self.assertEqual(self.status(q), Status.quarantine)
        self.assertEqual(self.status(a), Status.archived)

    def test_apply_only_allows_the_state_machine(self):
        L = self.L
        it = mk(L, Status.candidate)
        self.assertIsNone(self.P.apply(it.id, Status.active))        # no skipping probation
        it2 = mk(L, Status.archived)
        self.assertIsNone(self.P.apply(it2.id, Status.active))
        it3 = mk(L, Status.disabled)
        self.assertIsNone(self.P.apply(it3.id, Status.active))

    def test_policy_can_raise_confidence_but_not_lower_it(self):
        L = self.L
        L.register_service("policy", type("P", (), {"threshold": lambda s, k: {"promote_min_confidence": 0.1,
                                                                                "promote_active_uses": 3}.get(k, 3)})())
        self.assertEqual(self.P.conf_required(), 0.7)
        L.register_service("policy", type("P", (), {"threshold": lambda s, k: 0.9})())
        self.assertEqual(self.P.conf_required(), 0.9)

    def test_changelog_records_each_move_and_undo_works(self):
        L = self.L
        it = mk(L, Status.candidate, trust=Trust.MODEL_OBS)
        ev(L, it, "verifier_ok")
        self.P.sweep()
        log = L.store.changelog(it.id, 1)[0]
        self.assertEqual(log["actor"], "promote")
        self.assertIn("candidate -> probation", log["reason"])
        L.store.undo(1)
        self.assertEqual(self.status(it), Status.candidate)


class EventTests(Base):
    def test_registered_service_and_handlers(self):
        self.assertIsInstance(self.L.service("promote"), promote.Promote)
        names = [getattr(f, "__qualname__", "") for e in ("on_idle", "on_task_end", "on_episode_judged")
                 for f in self.L.handlers(e)] if hasattr(self.L, "handlers") else []
        self.assertIn("Promote.on_idle", names)

    def test_register_twice_does_not_double(self):
        promote.register(self.L)
        self.assertEqual(len([f for f in self.L.handlers("on_idle") if "Promote" in f.__qualname__]), 1)

    def test_episode_event_evaluates_used_items_only(self):
        L = self.L
        a = mk(L, Status.candidate, trust=Trust.MODEL_OBS)
        b = mk(L, Status.candidate, trust=Trust.MODEL_OBS)
        ev(L, a, "verifier_ok")
        ev(L, b, "verifier_ok")
        ctx = user_ctx(L, "go")
        ctx.used_item_ids.append(a.id)
        L.emit("on_task_end", ctx=ctx, outcome="ok", said="")
        L.emit("on_episode_judged", ctx=ctx, item_ids=[a.id]) if "on_episode_judged" in L._handlers else None
        self.assertEqual(self.status(a), Status.probation)
        self.assertEqual(self.status(b), Status.candidate)

    def test_one_event_cannot_chain_two_moves(self):
        L = self.L
        it = mk(L, Status.candidate, trust=Trust.MODEL_OBS, alpha=9.0)
        for d in (0, 1, 2):
            ev(L, it, "verifier_ok", day_offset=d)
        self.P.sweep([it.id])
        self.assertEqual(self.status(it), Status.probation)

    def test_idle_sweeps_and_is_throttled(self):
        L = self.L
        it = mk(L, Status.candidate, trust=Trust.MODEL_OBS)
        ev(L, it, "verifier_ok")
        L.emit("on_idle", ctx_none=None, idle_seconds=60)
        self.assertEqual(self.status(it), Status.probation)
        it2 = mk(L, Status.candidate, trust=Trust.MODEL_OBS)
        ev(L, it2, "verifier_ok")
        L.emit("on_idle", ctx_none=None, idle_seconds=60)          # inside the throttle window
        self.assertEqual(self.status(it2), Status.candidate)
        L.clock.advance(promote.SWEEP_EVERY + 1)
        L.emit("on_idle", ctx_none=None, idle_seconds=60)
        self.assertEqual(self.status(it2), Status.probation)

    def test_idle_runs_audit_and_stores_report(self):
        L = self.L
        L.emit("on_idle", ctx_none=None, idle_seconds=60)
        rep = self.P.last_report()
        self.assertTrue(rep["ok"])

    def test_off_mode_does_nothing(self):
        L = self.L
        it = mk(L, Status.candidate, trust=Trust.MODEL_OBS)
        ev(L, it, "verifier_ok")
        L.set_mode("off")
        L.emit("on_idle", ctx_none=None, idle_seconds=60)
        self.assertEqual(self.status(it), Status.candidate)


class AuditTests(Base):
    def audit(self, **kw):
        return promote.audit(self.L.store, L=self.L, **kw)

    def test_clean_db_is_clean(self):
        mk(self.L, Status.active)
        mk(self.L, Status.candidate)
        rep = self.audit()
        self.assertTrue(rep.ok, rep.findings)
        self.assertEqual(rep.quarantined, [])
        self.assertIn("clean", rep.summary())

    def test_item_without_provenance_is_quarantined(self):
        L = self.L
        bad = mk(L, Status.active, source="")
        rep = self.audit()
        self.assertEqual([f.target for f in rep.by_invariant("provenance")], [bad.id])
        self.assertEqual(self.status(bad), Status.quarantine)
        self.assertIn(bad.id, rep.quarantined)
        self.assertEqual(L.store.changelog(bad.id, 1)[0]["actor"], "audit")
        q = L.store.quarantine_list("pending")
        self.assertTrue(any(x["provenance"].get("item_id") == bad.id for x in q))

    def test_active_external_trust_is_quarantined(self):
        L = self.L
        bad = mk(L, Status.active, trust=Trust.EXTERNAL)
        prob = mk(L, Status.probation, trust=Trust.EXTERNAL)
        ok_cand = mk(L, Status.candidate, trust=Trust.EXTERNAL)   # candidates may hold T0 content (never used)
        rep = self.audit()
        self.assertEqual({f.target for f in rep.by_invariant("external_trust")}, {bad.id, prob.id})
        self.assertEqual(self.status(bad), Status.quarantine)
        self.assertEqual(self.status(prob), Status.quarantine)
        self.assertEqual(self.status(ok_cand), Status.candidate)

    def test_secret_in_item_is_redacted_and_quarantined_and_not_reported(self):
        L = self.L
        secret = "sk-ant-api03-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
        bad = mk(L, Status.active, text=f"my key is {secret}",
                 body={"steps": [{"do": "type", "args": {"text": secret}}]})
        rep = self.audit()
        self.assertEqual([f.target for f in rep.by_invariant("secrets")][:1], [bad.id])
        got = L.store.get(bad.id)
        self.assertEqual(got.status, Status.quarantine)
        self.assertNotIn(secret, got.text)
        self.assertNotIn(secret, str(got.body))
        self.assertNotIn(secret, repr(rep.to_dict()))
        self.assertNotIn(secret, str(L.store.quarantine_list("pending")))
        # history rows that held the secret are scrubbed too
        dump = " ".join(str(r) for r in L.store.db.execute("SELECT before,after FROM changelog"))
        self.assertNotIn(secret, dump)

    def test_secret_in_archived_item_is_redacted_in_place(self):
        L = self.L
        secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
        old = mk(L, Status.archived, text=f"token {secret}")
        rep = self.audit()
        self.assertTrue(rep.by_invariant("secrets"))
        self.assertEqual(self.status(old), Status.archived)
        self.assertNotIn(secret, L.store.get(old.id).text)

    def test_secret_in_episode_is_redacted(self):
        L = self.L
        secret = "sk-ant-api03-" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4"
        ep = fake_episode(L, request=f"set key {secret}")
        rep = self.audit()
        self.assertTrue(any(f.target == f"episode:{ep.id}" for f in rep.findings))
        self.assertNotIn(secret, L.store.get_episode(ep.id).request)

    def test_call_cycle_quarantines_newest_member(self):
        L = self.L
        a = mk(L, Status.probation, body={"steps": []})
        L.clock.advance(5)
        b = mk(L, Status.probation, body={"steps": [{"call": a.id}]})
        a = L.store.put(a.replace(body={"steps": [{"call": b.id}]}), "test", "loop")
        rep = self.audit()
        self.assertEqual([f.target for f in rep.by_invariant("cycle")], [b.id])
        self.assertEqual(self.status(b), Status.quarantine)
        self.assertEqual(self.status(a), Status.probation)

    def test_self_call_is_a_cycle(self):
        L = self.L
        a = mk(L, Status.probation, body={"steps": []})
        a = L.store.put(a.replace(body={"steps": [{"call": a.id}]}), "test", "self")
        self.audit()
        self.assertEqual(self.status(a), Status.quarantine)

    def test_three_cycle_and_acyclic_chain(self):
        L = self.L
        ids = []
        for _ in range(3):
            ids.append(mk(L, Status.active, body={"steps": []}).id)
            L.clock.advance(1)
        for i, iid in enumerate(ids):
            it = L.store.get(iid)
            L.store.put(it.replace(body={"steps": [{"call": ids[(i + 1) % 3]}]}), "t", "ring")
        leaf = mk(L, Status.active, body={"steps": []})
        top = mk(L, Status.active, body={"steps": [{"call": leaf.id}]})
        rep = self.audit()
        self.assertEqual(len(rep.by_invariant("cycle")), 1)
        self.assertEqual(self.status(leaf), Status.active)
        self.assertEqual(self.status(top), Status.active)
        self.assertEqual(self.audit().by_invariant("cycle"), [])           # nothing left to find

    def test_never_replay_step_in_active_skill(self):
        L = self.L
        bad = mk(L, Status.active, body={"steps": [{"do": "run", "args": {"cmd": "sudo rm -rf /home"}}]})
        ok = mk(L, Status.active)
        probation_risky = mk(L, Status.probation, body={"steps": [{"do": "run", "args": {"cmd": "sudo rm -rf /x"}}]})
        rep = self.audit()
        self.assertEqual([f.target for f in rep.by_invariant("risky_autoreplay")], [bad.id])
        self.assertEqual(self.status(bad), Status.quarantine)
        self.assertEqual(self.status(ok), Status.active)
        self.assertEqual(self.status(probation_risky), Status.probation)   # not auto-replayable yet

    def test_confirm_step_ok_unless_flagged_auto_replay(self):
        L = self.L
        step = {"do": "run", "args": {"cmd": "git push origin main"}}
        from learning.core import Risk, builtin_classify_action
        if builtin_classify_action({"do": "run", **step["args"]}) != Risk.confirm:
            step = {"do": "send", "args": {"to": "bob"}}
        plain = mk(L, Status.active, body={"steps": [step]})
        flagged = mk(L, Status.active, body={"steps": [step], "auto_replay": True})
        if builtin_classify_action({"do": step["do"], **step["args"]}) == Risk.confirm:
            self.audit()
            self.assertEqual(self.status(plain), Status.active)
            self.assertEqual(self.status(flagged), Status.quarantine)

    def test_risk_service_can_raise_a_step_to_never_replay(self):
        L = self.L
        L.register_service("risk", type("R", (), {"classify_action": lambda s, a: "never_replay"})())
        it = mk(L, Status.active)
        self.audit()
        self.assertEqual(self.status(it), Status.quarantine)

    def test_abnormal_firing_frequency(self):
        L = self.L
        hot = mk(L, Status.active)
        calm = mk(L, Status.active)
        pinned = mk(L, Status.active, pinned=True)
        for it in (hot, pinned):
            for _ in range(promote.FIRE_LIMIT_HOUR):
                ev(L, it, "weak_ok", 1, 0.25, -0.001)
        for _ in range(5):
            ev(L, calm)
        rep = self.audit()
        self.assertEqual([f.target for f in rep.by_invariant("firing_rate")], [hot.id])
        self.assertEqual(self.status(hot), Status.quarantine)
        self.assertEqual(self.status(calm), Status.active)
        self.assertEqual(self.status(pinned), Status.active)

    def test_old_evidence_is_not_a_burst(self):
        L = self.L
        it = mk(L, Status.active)
        for _ in range(100):
            ev(L, it, "weak_ok", 1, 0.25, -2)
        self.assertTrue(self.audit().ok)

    def test_report_only_mode_changes_nothing(self):
        L = self.L
        bad = mk(L, Status.active, source="")
        rep = self.audit(quarantine=False)
        self.assertFalse(rep.ok)
        self.assertEqual(rep.quarantined, [])
        self.assertEqual(self.status(bad), Status.active)

    def test_audit_is_idempotent_and_undoable(self):
        L = self.L
        bad = mk(L, Status.active, source="")
        self.audit()
        again = self.audit()
        self.assertTrue(again.ok)
        self.assertEqual(len(L.store.quarantine_list("pending")), 1)       # one review row, not two
        L.store.undo(1)
        self.assertEqual(self.status(bad), Status.active)

    def test_one_item_two_violations_quarantined_once(self):
        L = self.L
        bad = mk(L, Status.active, source="", trust=Trust.EXTERNAL)
        rep = self.audit()
        self.assertEqual(rep.quarantined.count(bad.id), 1)
        self.assertEqual(len(rep.findings), 2)

    def test_quarantined_item_cannot_self_promote_and_user_can_release(self):
        L = self.L
        bad = mk(L, Status.active, source="")
        self.audit()
        for _ in range(4):
            ev(L, bad, "verifier_ok")
        self.P.sweep()
        self.assertEqual(self.status(bad), Status.quarantine)
        self.assertEqual(self.P.user_accept(bad.id, user_ctx(L, "ok keep it")).status, Status.candidate)

    def test_service_audit_method_and_report_dict(self):
        L = self.L
        mk(L, Status.active, source="")
        rep = self.P.audit()
        self.assertEqual(rep.to_dict()["quarantined"], rep.quarantined)
        self.assertFalse(self.P.last_report()["ok"])


if __name__ == "__main__":
    unittest.main()
