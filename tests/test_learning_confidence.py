import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from learning import confidence as C
from learning.core import Item, Kind, Status, Trust
from learning.testing import temp_learner

DAY = 86400.0


def mk(L, kind=Kind.skill, trust=Trust.MODEL_OBS, status=Status.active, pinned=False, **kw):
    a, b = C.prior(trust)
    now = L.clock()
    it = Item(id=f"it{len(L.store.find(limit=1000))}x", kind=kind, text="t", trust=trust, status=status,
              pinned=pinned, alpha=a, beta=b, created=now, last_used=now, **kw)
    return L.store.put(it, "test", "seed")


class BetaMaths(unittest.TestCase):
    def test_known_values(self):
        self.assertAlmostEqual(C.betainc(1, 1, 0.3), 0.3, places=9)
        self.assertAlmostEqual(C.betainc(2, 2, 0.5), 0.5, places=9)
        self.assertAlmostEqual(C.betainc(2, 1, 0.5), 0.25, places=9)       # CDF x^2
        self.assertAlmostEqual(C.lcb(1, 1, 0.2), 0.2, places=7)           # uniform quantile
        self.assertAlmostEqual(C.lcb(2, 1, 0.25), 0.5, places=7)          # sqrt(q)
        self.assertAlmostEqual(C.lcb(3, 3, 0.5), 0.5, places=7)           # symmetric median
        self.assertAlmostEqual(C.lcb(8, 1, 0.2), 0.2 ** (1 / 8), places=7)

    def test_quantile_inverts_cdf(self):
        for a, b in ((0.5, 0.5), (3, 7), (30, 2), (1.5, 40)):
            for q in (0.05, 0.2, 0.5, 0.9):
                x = C.beta_quantile(a, b, q)
                self.assertAlmostEqual(C.betainc(a, b, x), q, places=7)

    def test_edges(self):
        self.assertEqual(C.lcb(5, 2, 0), 0.0)
        self.assertEqual(C.lcb(5, 2, 1), 1.0)
        self.assertGreater(C.lcb(1000, 1), 0.99)


class Priors(unittest.TestCase):
    def test_priors(self):
        self.assertEqual(C.prior(Trust.USER_DEMO), (8.0, 1.0))
        self.assertEqual(C.prior(Trust.USER_VOICE), (8.0, 1.0))
        self.assertEqual(C.prior(Trust.USER_CONFIRMED), (4.0, 1.0))
        self.assertEqual(C.prior(Trust.MODEL_OBS), (1.0, 1.0))
        self.assertEqual(C.prior(Trust.EXTERNAL), (1.0, 1.0))

    def test_trust_orders_confidence(self):
        with temp_learner() as L:
            now = L.clock()
            cs = [C.conf(mk(L, trust=t), now) for t in (Trust.MODEL_OBS, Trust.USER_CONFIRMED, Trust.USER_DEMO)]
            self.assertLess(cs[0], cs[1])
            self.assertLess(cs[1], cs[2])
            self.assertAlmostEqual(cs[0], 0.2, places=6)


class Monotonic(unittest.TestCase):
    def test_positive_raises_negative_lowers(self):
        with temp_learner() as L:
            it = mk(L)
            prev = C.conf(it, L.clock())
            for kind in ("confirm", "verifier", "weak"):
                it = C.update(it, kind, L.store)
                self.assertGreater(it.conf, prev, kind)
                prev = it.conf
            for kind in ("undo", "verifier_fail", "correction"):
                it = C.update(it, kind, L.store)
                self.assertLess(it.conf, prev, kind)
                prev = it.conf

    def test_correction_outweighs_confirm(self):
        with temp_learner() as L:
            a = C.update(mk(L, trust=Trust.USER_CONFIRMED), "correction", L.store)
            b = C.update(mk(L, trust=Trust.USER_CONFIRMED), "verifier", L.store)
            self.assertLess(a.conf, b.conf)
            self.assertEqual(a.beta, 1.0 + 3.0)

    def test_weights_table(self):
        w = C.WEIGHTS
        self.assertEqual((w["confirm"], w["verifier"], w["weak"]), (2.0, 1.0, 0.25))
        self.assertEqual((w["correction"], w["verifier_fail"], w["undo"], w["stop"]), (-3.0, -1.0, -0.5, -0.5))

    def test_kind_sign_cannot_be_flipped(self):
        self.assertEqual(C.evidence_weight("correction", 5), -5.0)
        self.assertEqual(C.evidence_weight("confirm", -1), 1.0)
        self.assertEqual(C.evidence_weight("mystery"), 0.25)
        self.assertEqual(C.evidence_weight("mystery", 2, -1), -2.0)

    def test_more_evidence_beats_less_at_same_rate(self):
        self.assertGreater(C.lcb(20, 2), C.lcb(10, 1))
        self.assertGreater(C.lcb(10, 1), C.lcb(5, 0.5))


class EvidenceTable(unittest.TestCase):
    def test_update_writes_row_and_matches_recompute(self):
        with temp_learner() as L:
            it = mk(L, trust=Trust.USER_CONFIRMED)
            for k in ("confirm", "weak", "undo", "correction", "verifier"):
                it = C.update(it, {"kind": k, "episode_id": "e1"}, L.store)
            rows = L.store.evidence(it.id)
            self.assertEqual(len(rows), 5)
            self.assertEqual(sorted(r["kind"] for r in rows), sorted(["confirm", "weak", "undo", "correction", "verifier"]))
            # alpha = 4 + 2 + 0.25 + 1 ; beta = 1 + 0.5 + 3
            self.assertAlmostEqual(it.alpha, 7.25)
            self.assertAlmostEqual(it.beta, 4.5)
            # tamper with cache, recompute restores it from the table
            bad = L.store.put(it.replace(alpha=99.0, beta=0.0), "test", "tamper")
            fixed = C.recompute(bad, L.store, L.clock())
            self.assertAlmostEqual(fixed.alpha, 7.25)
            self.assertAlmostEqual(fixed.beta, 4.5)
            self.assertAlmostEqual(fixed.conf, C.conf(fixed, L.clock()))

    def test_counters_and_last_used(self):
        with temp_learner() as L:
            it = mk(L)
            L.clock.advance(10 * DAY)
            it = C.update(it, "verifier", L.store)
            it = C.update(it, "stop", L.store)
            self.assertEqual((it.uses, it.successes, it.failures), (2, 1, 1))
            self.assertEqual(it.last_used, L.clock())

    def test_service_registered_and_core_uses_it(self):
        with temp_learner(register=C) as L:
            svc = L.service("confidence")
            it = mk(L, trust=Trust.USER_DEMO)
            self.assertAlmostEqual(L.item_conf(it), C.conf(it, L.clock()))
            it2 = svc.update(it, "confirm")
            self.assertGreater(it2.alpha, it.alpha)


class Freshness(unittest.TestCase):
    def test_half_lives(self):
        with temp_learner() as L:
            t0 = L.clock()
            for kind, days in ((Kind.lesson, 45), (Kind.skill, 90), (Kind.fact, 365)):
                it = mk(L, kind=kind, trust=Trust.MODEL_OBS)
                self.assertAlmostEqual(C.freshness(it, t0), 1.0)
                self.assertAlmostEqual(C.freshness(it, t0 + days * DAY), 0.5, places=9)
                self.assertAlmostEqual(C.freshness(it, t0 + 2 * days * DAY), 0.25, places=9)

    def test_ages_from_last_used_not_created(self):
        with temp_learner() as L:
            it = mk(L, kind=Kind.lesson)
            L.clock.advance(45 * DAY)
            it = C.update(it, "verifier", L.store)          # touches last_used
            self.assertAlmostEqual(C.freshness(it, L.clock()), 1.0)
            self.assertAlmostEqual(C.freshness(it, L.clock() + 45 * DAY), 0.5, places=9)

    def test_decay_lowers_conf_monotonically(self):
        with temp_learner() as L:
            it = mk(L, kind=Kind.skill, trust=Trust.USER_CONFIRMED)
            t0 = L.clock()
            cs = [C.conf(it, t0 + d * DAY) for d in (0, 30, 90, 400)]
            self.assertEqual(cs, sorted(cs, reverse=True))
            self.assertAlmostEqual(cs[2], cs[0] / 2, places=9)

    def test_future_clock_skew_is_not_over_one(self):
        with temp_learner() as L:
            it = mk(L, kind=Kind.lesson)
            self.assertEqual(C.freshness(it, L.clock() - 10 * DAY), 1.0)


class Immunity(unittest.TestCase):
    def test_pinned_never_decays(self):
        with temp_learner() as L:
            far = L.clock() + 5000 * DAY
            for kind in (Kind.lesson, Kind.skill, Kind.fact, Kind.rule):
                it = mk(L, kind=kind, pinned=True)
                self.assertEqual(C.freshness(it, far), 1.0, kind)

    def test_user_taught_rules_and_demoed_skills_never_decay(self):
        with temp_learner() as L:
            far = L.clock() + 5000 * DAY
            self.assertEqual(C.freshness(mk(L, kind=Kind.rule, trust=Trust.USER_VOICE), far), 1.0)
            self.assertEqual(C.freshness(mk(L, kind=Kind.rule, trust=Trust.USER_CONFIRMED), far), 1.0)
            self.assertEqual(C.freshness(mk(L, kind=Kind.skill, trust=Trust.USER_DEMO), far), 1.0)
            self.assertLess(C.freshness(mk(L, kind=Kind.rule, trust=Trust.MODEL_OBS), far), 0.01)
            self.assertLess(C.freshness(mk(L, kind=Kind.skill, trust=Trust.MODEL_OBS), far), 0.01)

    def test_sweep_never_demotes_pinned_or_taught(self):
        with temp_learner() as L:
            p = mk(L, kind=Kind.lesson, pinned=True)
            r = mk(L, kind=Kind.rule, trust=Trust.USER_VOICE)
            for it in (p, r):
                for _ in range(6):
                    it = C.update(it, "correction", L.store) if it.pinned else it
            L.clock.advance(3000 * DAY)
            changed = {c["id"] for c in C.sweep(L.store, L.clock())}
            self.assertNotIn(p.id, changed)
            self.assertNotIn(r.id, changed)
            self.assertEqual(L.store.get(p.id).status, Status.active)


class Sweep(unittest.TestCase):
    def test_failures_make_suspect_and_recovery(self):
        with temp_learner() as L:
            it = mk(L, kind=Kind.skill, trust=Trust.MODEL_OBS)
            it = C.update(it, "correction", L.store)
            ch = C.sweep(L.store, L.clock())
            self.assertEqual([(c["id"], c["new"]) for c in ch], [(it.id, Status.suspect)])
            self.assertEqual(L.store.get(it.id).status, Status.suspect)
            for _ in range(40):
                it = C.update(it, "confirm", L.store)
            ch = C.sweep(L.store, L.clock())
            self.assertEqual(ch[0]["new"], Status.active)

    def test_staleness_demotes_then_archives(self):
        with temp_learner() as L:
            it = mk(L, kind=Kind.lesson, trust=Trust.USER_CONFIRMED)   # lcb ~0.57
            L.clock.advance(60 * DAY)
            self.assertEqual(C.sweep(L.store, L.clock())[0]["new"], Status.suspect)
            L.clock.advance(400 * DAY)
            self.assertEqual(C.sweep(L.store, L.clock())[0]["new"], Status.archived)
            self.assertEqual(L.store.get(it.id).status, Status.archived)

    def test_sweep_does_not_promote_candidates(self):
        with temp_learner() as L:
            it = mk(L, status=Status.candidate, trust=Trust.USER_DEMO)
            for _ in range(10):
                it = C.update(it, "confirm", L.store)
            self.assertEqual(C.sweep(L.store, L.clock()), [])
            self.assertEqual(L.store.get(it.id).status, Status.candidate)

    def test_sweep_idempotent_and_quiet(self):
        with temp_learner() as L:
            mk(L, trust=Trust.USER_CONFIRMED)
            self.assertEqual(C.sweep(L.store, L.clock()), [])
            n = len(L.store.changelog()) if hasattr(L.store, "changelog") else 0
            C.sweep(L.store, L.clock())
            if hasattr(L.store, "changelog"):
                self.assertEqual(len(L.store.changelog()), n)

    def test_sweep_via_service(self):
        with temp_learner(register=C) as L:
            mk(L)
            self.assertEqual(L.service("confidence").sweep(), [])


class Hardening(unittest.TestCase):
    def test_non_finite_and_huge_weights(self):
        import math
        self.assertTrue(math.isfinite(C.evidence_weight("x", float("nan"))))
        self.assertTrue(math.isfinite(C.evidence_weight("x", float("inf"))))
        self.assertLessEqual(C.evidence_weight("confirm", 1e9), C.MAX_WEIGHT)
        self.assertEqual(C.lcb(float("nan"), 1), 0.0)
        self.assertEqual(C.lcb(float("inf"), 1), 0.0)

    def test_same_episode_cannot_farm_confidence(self):
        with temp_learner() as L:
            it = mk(L)
            a = C.update(it, {"kind": "confirm", "episode_id": "ep1"}, L.store)
            b = C.update(a, {"kind": "confirm", "episode_id": "ep1"}, L.store)
            self.assertEqual(a.alpha, b.alpha)
            self.assertEqual(len(L.store.evidence(it.id)), 1)
            c = C.update(b, {"kind": "confirm", "episode_id": "ep2"}, L.store)
            self.assertGreater(c.alpha, b.alpha)


if __name__ == "__main__":
    unittest.main()
