import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import itertools
import unittest

from learning import provenance as P
from learning.core import Draft, Kind, Origin, Risk, Status, Trust, make_turn_ctx
from learning.testing import skill_draft, temp_learner, user_ctx

ORIGINS = list(Origin)


def ctx_of(origin, tainted=False, text="open firefox when I say browser"):
    c = make_turn_ctx(text, origin)
    if tainted:
        c.taint("screen")
    return c


def draft(text="open firefox when I say browser", trigger="browser", source="teach", kind=Kind.rule):
    return Draft(kind, text, trigger, {}, "global", source)


EXPECT = {  # (origin, tainted) -> (status, trust)
    Origin.user_voice: (Status.active, Trust.USER_VOICE),
    Origin.user_typed: (Status.active, Trust.USER_VOICE),
    Origin.user_ui: (Status.active, Trust.USER_VOICE),
    Origin.user_demo: (Status.candidate, Trust.USER_DEMO),
    Origin.model: (Status.candidate, Trust.MODEL_OBS),
    Origin.system: (Status.quarantine, Trust.EXTERNAL),
}


class Matrix(unittest.TestCase):
    def test_every_origin_and_taint(self):
        for origin, tainted in itertools.product(ORIGINS, (False, True)):
            c = ctx_of(origin, tainted)
            st, tr = P.decide(c, draft())
            if tainted:
                self.assertEqual((st, tr), (Status.quarantine, Trust.EXTERNAL), (origin, tainted))
            else:
                self.assertEqual((st, tr), EXPECT[origin], (origin, tainted))

    def test_tainted_never_active_even_with_claimed_trust(self):
        for origin in ORIGINS:
            c = ctx_of(origin, True)
            for claimed in Trust:
                for grounded in (True, False, None):
                    for confirmed in (True, False):
                        d = P.decide(c, draft(), claimed, grounded, confirmed)
                        self.assertEqual(d.status, Status.quarantine)
                        self.assertEqual(d.trust, Trust.EXTERNAL)

    def test_model_can_never_set_trust(self):
        c = ctx_of(Origin.model)
        for claimed in Trust:
            if claimed == Trust.EXTERNAL:
                continue                  # claiming less is always allowed
            d = P.decide(c, draft(source="user_voice"), claimed, True, True)
            self.assertEqual(d.trust, Trust.MODEL_OBS)
            self.assertEqual(d.status, Status.candidate)
            self.assertEqual(P.cap_trust(claimed, c), Trust.MODEL_OBS)
        # trust smuggled in the draft body is ignored
        dr = Draft(Kind.rule, "open firefox when I say browser", "browser", {"trust": 4, "status": "active"}, "global", "teach")
        self.assertEqual(P.decide(c, dr).status, Status.candidate)

    def test_decision_is_core_compatible(self):
        d = P.decide(ctx_of(Origin.user_voice), draft())
        self.assertEqual(Status(d), Status.active)
        self.assertEqual(d, "active")
        self.assertEqual(d[0], Status.active)
        self.assertEqual(d, (Status.active, Trust.USER_VOICE))


class Demo(unittest.TestCase):
    def test_demo_candidate_until_confirmed(self):
        c = ctx_of(Origin.user_demo, text="")
        self.assertEqual(P.decide(c, draft()).status, Status.candidate)
        d = P.decide(c, draft(), confirmed=True)
        self.assertEqual((d.status, d.trust), (Status.active, Trust.USER_DEMO))

    def test_confirmed_trust_is_probation(self):
        c = ctx_of(Origin.user_voice)
        self.assertEqual(P.decide(c, draft(), Trust.USER_CONFIRMED).status, Status.probation)

    def test_inferred_from_user_turn_is_candidate(self):
        self.assertEqual(P.decide(ctx_of(Origin.user_voice), draft(source="induced")).status, Status.candidate)


class Grounding(unittest.TestCase):
    def _case(self, hit, total):
        words = [f"word{i:03d}" for i in range(total)]
        d = Draft(Kind.fact, " ".join(words), "", {}, "global", "teach")
        return d, " ".join(words[:hit])

    def test_boundary_59_60(self):
        d, utt = self._case(59, 100)
        self.assertFalse(P.grounding_check(d, utt))
        d, utt = self._case(60, 100)
        self.assertTrue(P.grounding_check(d, utt))
        d, utt = self._case(3, 5)
        self.assertTrue(P.grounding_check(d, utt))
        d, utt = self._case(2, 5)
        self.assertFalse(P.grounding_check(d, utt))

    def test_empty_draft_tokens_grounded(self):
        self.assertTrue(P.grounding_check(Draft(Kind.fact, "a b", ""), "whatever"))

    def test_downgrade_one_level(self):
        d, utt = self._case(59, 100)
        c = make_turn_ctx(utt, Origin.user_voice)
        self.assertEqual(P.decide(c, d).status, Status.probation)          # active -> probation
        d60, utt60 = self._case(60, 100)
        self.assertEqual(P.decide(make_turn_ctx(utt60, Origin.user_voice), d60).status, Status.active)
        demo = make_turn_ctx(utt, Origin.user_demo)
        self.assertEqual(P.decide(demo, d).status, Status.candidate)       # candidate stays candidate
        self.assertEqual(P.decide(ctx_of(Origin.user_voice), d, grounded=False).status, Status.probation)

    def test_evidence_text_used(self):
        d = Draft(Kind.fact, "alpha1 bravo2 charlie3", "", {}, "global", "teach", evidence_text="alpha1 bravo2 charlie3")
        c = make_turn_ctx("unrelated chatter", Origin.user_voice)
        self.assertEqual(P.decide(c, d).status, Status.active)


class Taint(unittest.TestCase):
    def test_sources_listed(self):
        self.assertEqual(set(P.TAINT_SOURCES), {"screen", "web", "clipboard", "file", "run"})

    def test_mark_tainted_each_source(self):
        for src in P.TAINT_SOURCES:
            c = ctx_of(Origin.user_voice)
            P.mark_tainted(c, src)
            self.assertTrue(c.tainted)
            self.assertIn(src, c.taint_reasons)
            self.assertEqual(P.trust_for(c), Trust.EXTERNAL)
            self.assertEqual(P.decide(c, draft()).status, Status.quarantine)

    def test_unknown_source_still_taints(self):
        c = ctx_of(Origin.user_voice)
        P.mark_tainted(c, "")
        self.assertTrue(c.tainted)

    def test_cap_trust(self):
        self.assertEqual(P.cap_trust(Trust.USER_VOICE, ctx_of(Origin.user_voice, True)), Trust.EXTERNAL)
        self.assertEqual(P.cap_trust(Trust.USER_VOICE, ctx_of(Origin.user_demo)), Trust.USER_DEMO)
        self.assertEqual(P.cap_trust(Trust.USER_DEMO, ctx_of(Origin.user_voice)), Trust.USER_DEMO)
        self.assertEqual(P.cap_trust(Trust.EXTERNAL, ctx_of(Origin.user_voice)), Trust.EXTERNAL)
        self.assertEqual(P.cap_trust("junk", ctx_of(Origin.user_voice)), Trust.EXTERNAL)


class WithLearner(unittest.TestCase):
    def test_register_and_on_taint(self):
        with temp_learner(register=P) as L:
            self.assertTrue(L.has_service("provenance"))
            c = user_ctx(L, "hello")
            L.taint(c, "screen")
            self.assertTrue(c.tainted)
            L.taint(c, "weird")
            self.assertIn("weird", L.store.kv_get("provenance.unknown_taint"))
            P.register(L)       # twice is harmless

    def test_never_replay_skill_capped_at_probation(self):
        with temp_learner(register=P) as L:
            svc = L.service("provenance")
            c = user_ctx(L, "when I say wipe it run the wipe command")
            risky = skill_draft("wipe it", [{"do": "run", "args": {"cmd": "rm -rf /home"}}], text="when I say wipe it run the wipe command")
            self.assertEqual(svc.decide(c, risky).status, Status.probation)
            safe = skill_draft("wipe it", text="when I say wipe it run the wipe command")
            self.assertEqual(svc.decide(c, safe).status, Status.active)

    def test_propose_end_to_end(self):
        with temp_learner(register=P) as L:
            d = Draft(Kind.fact, "my editor is helix", "", {}, "global", "teach")
            v = L.propose(user_ctx(L, "remember my editor is helix"), d)
            self.assertEqual(L.store.get(v.item_id).status, Status.active)
            t = make_turn_ctx("remember my editor is helix", Origin.user_voice)
            t.taint("web")
            d2 = Draft(Kind.fact, "my shell is nushell", "", {}, "global", "teach")
            v2 = L.propose(t, d2)
            self.assertEqual(v2.op.value, "QUARANTINE")
            m = user_ctx(L, "x", Origin.model)
            v3 = L.propose(m, Draft(Kind.fact, "my browser is zen", "", {}, "global", "teach", evidence_text="my browser is zen"))
            self.assertEqual(L.store.get(v3.item_id).status, Status.candidate)


class SourceNames(unittest.TestCase):
    def test_inferred_source_variants_do_not_start_active(self):
        for src in ("induced", "reflect:2", "auto-induce", "Lesson"):
            d = P.decide(ctx_of(Origin.user_voice), draft(source=src))
            self.assertEqual(d.status, Status.candidate, src)
        self.assertEqual(P.decide(ctx_of(Origin.user_voice), draft(source="teach")).status, Status.active)


if __name__ == "__main__":
    unittest.main()
