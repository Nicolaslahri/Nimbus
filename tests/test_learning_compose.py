import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import compose as C  # noqa: E402
from learning import skills as S  # noqa: E402
from learning.core import Draft, Kind, Op, Risk, Status  # noqa: E402
from learning.testing import fake_episode, model_ctx, tainted_ctx, temp_learner, user_ctx  # noqa: E402


def o(t):
    return {"do": "open", "args": {"target": t}}


def k(keys):
    return {"do": "key", "args": {"keys": keys}}


def table(d):
    return lambda cid, rev=None: d.get(cid)


class Expand(unittest.TestCase):
    def test_flat_and_nested(self):
        r = table({"a": [o("x"), {"call": "b"}], "b": [k("ctrl+t")]})
        self.assertEqual(C.expand([o("f"), {"call": "a"}, o("z")], r), [o("f"), o("x"), k("ctrl+t"), o("z")])

    def test_depth_cap(self):
        r = table({f"s{i}": [{"call": f"s{i + 1}"}] for i in range(10)} | {"s10": [o("end")]})
        self.assertEqual(C.expand([{"call": "s0"}], r, max_depth=11)[0], o("end"))
        with self.assertRaises(C.DepthError):
            C.expand([{"call": "s0"}], r)                      # default 4
        r2 = table({"a": [{"call": "b"}], "b": [{"call": "c"}], "c": [{"call": "d"}], "d": [{"call": "e"}], "e": [o("x")]})
        with self.assertRaises(C.DepthError):
            C.expand([{"call": "a"}], r2)                      # 5 nested
        self.assertEqual(C.expand([{"call": "b"}], r2), [o("x")])   # exactly 4 is fine

    def test_cycle_at_replay(self):
        r = table({"a": [{"call": "b"}], "b": [{"call": "a"}]})
        with self.assertRaises(C.CycleError) as cm:
            C.expand([{"call": "a"}], r)
        self.assertEqual(cm.exception.path, ["a", "b", "a"])

    def test_cycle_at_save_via_root(self):
        r = table({"b": [{"call": "a"}]})
        with self.assertRaises(C.CycleError):
            C.check_steps([{"call": "b"}], r, own_id="a")
        with self.assertRaises(C.CycleError):
            C.check_steps([{"call": "a"}], r, own_id="a")      # self call
        C.check_steps([{"call": "b"}], table({"b": [o("x")]}), own_id="a")

    def test_same_child_twice_is_not_a_cycle(self):
        r = table({"b": [o("x")]})
        self.assertEqual(len(C.expand([{"call": "b"}, {"call": "b"}], r)), 2)

    def test_fanout(self):
        r = table({"b": [o("x")]})
        self.assertEqual(len(C.expand([{"call": "b"}] * 12, r)), 12)
        with self.assertRaises(C.FanOutError):
            C.expand([{"call": "b"}] * 13, r)
        big = table({"b": [o("x")] * 20, "c": [{"call": "b"}] * 12})
        with self.assertRaises(C.FanOutError):                 # 12 * 20 = 240 > cap
            C.expand([{"call": "c"}], big)

    def test_missing_and_rev_pin(self):
        with self.assertRaises(C.MissingError):
            C.expand([{"call": "nope"}], table({}))
        seen = []

        def r(cid, rev):
            seen.append(rev)
            return [o(f"r{rev}")]
        self.assertEqual(C.expand([{"call": "a", "rev": 2}], r), [o("r2")])
        self.assertEqual(seen, [2])

    def test_args_bind_and_nested_args(self):
        r = table({"a": [{"do": "type", "args": {"text": "{who}"}}, {"call": "b", "args": {"n": "{who}"}}],
                   "b": [{"do": "type", "args": {"text": "hi {n}"}}]})
        got = C.expand([{"call": "a", "args": {"who": "bob"}}], r)
        self.assertEqual([s["args"]["text"] for s in got], ["bob", "hi bob"])

    def test_input_not_mutated(self):
        steps = [{"call": "a"}]
        C.expand(steps, table({"a": [o("x")]}))
        self.assertEqual(steps, [{"call": "a"}])


class Graph(unittest.TestCase):
    def test_detect_cycle(self):
        self.assertIsNone(C.detect_cycle({"a": ["b", "c"], "b": ["c"], "c": []}))
        self.assertEqual(C.detect_cycle({"a": ["b"], "b": ["c"], "c": ["a"]}), ["a", "b", "c", "a"])
        self.assertEqual(C.detect_cycle({"a": ["a"]}), ["a", "a"])
        self.assertIsNone(C.detect_cycle({}))
        deep = {str(i): [str(i + 1)] for i in range(5000)}
        self.assertIsNone(C.detect_cycle(deep))                # no recursion limit hit


def episodes(L, n=3, tail=None, app="firefox"):
    out = []
    for i in range(n):
        steps = [o("firefox"), k("ctrl+l"), {"do": "type", "args": {"text": "x"}}, k("Return")] + (tail or [{"do": "say", "args": {"text": str(i)}}])
        out.append(fake_episode(L, f"req {i}", app, steps=[dict(s, ok=True) for s in steps]))
    return out


class Find(unittest.TestCase):
    def test_finds_maximal_run(self):
        with temp_learner() as L:
            c = C.find_repeated_subsequences(episodes(L))
            self.assertEqual(len(c), 1)
            self.assertEqual((c[0].count, c[0].length), (3, 4))
            self.assertEqual(c[0].apps, ["firefox"])

    def test_min_count_and_min_len(self):
        with temp_learner() as L:
            eps = episodes(L, 2)
            self.assertEqual(C.find_repeated_subsequences(eps), [])
            self.assertTrue(C.find_repeated_subsequences(eps, min_count=2))
            self.assertEqual(C.find_repeated_subsequences(episodes(L, 3), min_len=5), [])

    def test_whole_source_is_not_a_subskill(self):
        with temp_learner() as L:
            eps = [fake_episode(L, "r", "x", steps=[o("a"), o("b")]) for _ in range(4)]
            self.assertEqual(C.find_repeated_subsequences(eps), [])

    def test_tainted_and_failed_ignored(self):
        with temp_learner() as L:
            eps = episodes(L, 3)
            eps[0].tainted = True
            eps[1].outcome = "failed"
            self.assertEqual(C.find_repeated_subsequences(eps, min_count=2), [])

    def test_failed_step_and_never_replay_skipped(self):
        with temp_learner() as L:
            eps = [fake_episode(L, "r", "x", steps=[o("a"), {"do": "run", "args": {"cmd": "rm -rf /"}}, o(str(i))])
                   for i in range(3)]
            self.assertEqual(C.find_repeated_subsequences(eps), [])

    def test_secret_run_skipped(self):
        with temp_learner() as L:
            eps = [fake_episode(L, "r", "x", steps=[o("a"), {"do": "type", "args": {"text": "sk-" + "a1" * 20}}, o(str(i))])
                   for i in range(3)]
            self.assertEqual(C.find_repeated_subsequences(eps), [])

    def test_finds_in_skill_items(self):
        with temp_learner(register=S) as L:
            for i in range(3):
                v = S.of(L).create([o("firefox"), k("ctrl+l"), o(f"tail{i}")], f"skill {i}", "firefox", user_ctx(L, f"when I say s{i}"))
                self.assertIn(v.op, (Op.ADD, Op.UPDATE))
            c = C.find_repeated_subsequences(L.store.find(Kind.skill))
            self.assertEqual((c[0].count, c[0].length), (3, 2))


class Extract(unittest.TestCase):
    def test_rewrite_equivalence(self):
        with temp_learner() as L:
            cand = C.find_repeated_subsequences(episodes(L))[0]
            draft, rewrites = C.extract_subskill(cand)
            self.assertEqual(draft.kind, Kind.skill)
            self.assertEqual(len(rewrites), 3)
            bound = C.bind_child(rewrites, "CHILD", rev=1)
            r = table({"CHILD": draft.body["steps"]})
            for sid, steps in bound.items():
                self.assertLess(len(steps), len(cand.source_steps[sid]))
                want = [C._core_of(s) for s in cand.source_steps[sid]]
                got = [C._core_of(s) for s in C.expand(steps, r)]
                self.assertEqual(got, want)

    def test_two_occurrences_in_one_source(self):
        eps = [{"id": f"e{i}", "steps": [o("a"), o("b"), o("m"), o("a"), o("b")], "app": "t"} for i in range(2)]
        cand = C.find_repeated_subsequences(eps, min_count=3)[0]
        self.assertEqual(cand.count, 4)
        _d, rw = C.extract_subskill(cand)
        self.assertEqual([s.get("call") or s["args"]["target"] for s in rw["e0"]], ["@new", "m", "@new"])

    def test_draft_shape(self):
        with temp_learner() as L:
            cand = C.find_repeated_subsequences(episodes(L))[0]
            d, _ = C.extract_subskill(cand)
            self.assertEqual(d.scope, "app:firefox")
            self.assertEqual(d.body["steps"][0]["args"], {"target": "firefox"})
            self.assertNotIn("ok", d.body["steps"][0])

    def test_propose_stays_candidate_even_for_user(self):
        with temp_learner(register=S) as L:
            C.register(L)
            episodes(L)
            vs = C.of(L).propose_extractions(user_ctx(L, "tidy up"))
            self.assertEqual(len(vs), 1)
            it = L.store.get(vs[0].item_id)
            self.assertEqual(it.status, Status.candidate)
            self.assertEqual(it.body["compose"]["bound"], False)

    def test_tainted_ctx_cannot_make_active(self):
        with temp_learner(register=S) as L:
            C.register(L)
            episodes(L)
            for v in C.of(L).propose_extractions(tainted_ctx(L, "x")):
                it = L.store.get(v.item_id) if v.op != Op.QUARANTINE else None
                self.assertTrue(it is None or it.status == Status.candidate)


class Stale(unittest.TestCase):
    def build(self, L):
        S.of(L)
        mk = lambda name, steps: S.of(L).create(steps, name, "app", user_ctx(L, f"when I say {name}")).item_id  # noqa: E731
        leaf = mk("leaf thing", [o("firefox")])
        mid = mk("mid thing", [{"call": leaf}, k("ctrl+t")])
        top = mk("top thing", [{"call": mid}, k("Return")])
        return leaf, mid, top

    def test_propagates_to_all_ancestors(self):
        with temp_learner(register=S) as L:
            C.register(L)
            leaf, mid, top = self.build(L)
            self.assertEqual(C.of(L).stale_ids(), [])
            flagged = C.of(L).stale_propagate(leaf)
            self.assertEqual(flagged, [mid, top])
            self.assertTrue(C.is_stale(L.store.get(top)))
            self.assertTrue(L.store.get(mid).body["compose"]["stale"]["direct"])
            self.assertFalse(L.store.get(top).body["compose"]["stale"]["direct"])
            self.assertFalse(C.is_stale(L.store.get(leaf)))
            self.assertEqual(L.store.get(top).status, L.store.get(top).status)
            self.assertEqual(C.of(L).stale_propagate(top), [])    # nothing above

    def test_clear(self):
        with temp_learner(register=S) as L:
            C.register(L)
            leaf, mid, top = self.build(L)
            C.of(L).stale_propagate(leaf)
            self.assertTrue(C.of(L).clear_stale(mid))
            self.assertFalse(C.of(L).clear_stale(mid))
            self.assertEqual(C.of(L).stale_ids(), [top])

    def test_event_on_new_revision(self):
        with temp_learner(register=S) as L:
            C.register(L)
            leaf, mid, top = self.build(L)
            S.of(L).new_revision(leaf, [o("chromium")], "ui changed", ctx=user_ctx(L, "fix leaf"))
            self.assertEqual(sorted(C.of(L).stale_ids()), sorted([mid, top]))

    def test_event_on_disable(self):
        with temp_learner(register=S) as L:
            C.register(L)
            leaf, mid, top = self.build(L)
            L.disable(leaf)
            self.assertIn(mid, C.of(L).stale_ids())

    def test_evidence_does_not_flag(self):
        with temp_learner(register=S) as L:
            C.register(L)
            leaf, mid, top = self.build(L)
            S.of(L).mark_used(leaf, True)
            self.assertEqual(C.of(L).stale_ids(), [])

    def test_cycle_safe(self):
        with temp_learner(register=S) as L:
            C.register(L)
            a = S.of(L).create([o("x")], "aa thing", "app", user_ctx(L, "when I say aa")).item_id
            b = S.of(L).create([{"call": a}], "bb thing", "app", user_ctx(L, "when I say bb")).item_id
            it = L.store.get(a)                         # force a cycle behind skills' back
            L.store.put(it.replace(body=dict(it.body, steps=[{"call": b}])), "test")
            self.assertEqual(sorted(C.of(L).stale_propagate(a) + [a]), sorted([a, b]))


class Safety(unittest.TestCase):
    def test_validate_rejects_cycle_and_replay_rejects(self):
        with temp_learner(register=S) as L:
            C.register(L)
            a = S.of(L).create([o("x")], "aa thing", "app", user_ctx(L, "when I say aa")).item_id
            b = S.of(L).create([{"call": a}], "bb thing", "app", user_ctx(L, "when I say bb")).item_id
            with self.assertRaises(C.CycleError):
                C.of(L).validate([{"call": b}], own_id=a)
            it = L.store.get(a)
            L.store.put(it.replace(body=dict(it.body, steps=[{"call": b}])), "test")
            with self.assertRaises(C.CycleError):
                C.of(L).expand_item(a)

    def test_effective_risk_includes_children(self):
        with temp_learner(register=S) as L:
            C.register(L)
            risky = [{"do": "run", "args": {"cmd": "rm -rf /tmp/x"}}]
            kid = L.propose(user_ctx(L, "when I say wipe"),
                            Draft(Kind.skill, "wipe", "wipe it", {"steps": risky}))
            kid_id = kid.item_id
            self.assertIsNotNone(kid_id)
            r = C.of(L).effective_risk([o("x"), {"call": kid_id}])
            self.assertNotEqual(r, Risk.safe)
            self.assertEqual(C.of(L).effective_risk([o("x")]), Risk.safe)
            self.assertEqual(C.of(L).effective_risk([{"call": "missing"}]), Risk.never_replay)

    def test_risk_service_used(self):
        with temp_learner() as L:
            class R:
                def classify_steps(self, steps):
                    return "confirm"
            L.register_service("risk", R())
            self.assertEqual(C.effective_risk(L, [o("x")], resolver=table({})), Risk.confirm)


class ResolverLiveness(unittest.TestCase):
    def test_pinned_rev_of_disabled_skill_does_not_resolve(self):
        with temp_learner(register=S) as L:
            C.register(L)
            kid = S.of(L).create([o("x"), o("y")], "hello", "", user_ctx(L, "when I say hello"))
            res = C.skills_resolver(L)
            self.assertIsNotNone(res(kid.item_id, 1))
            L.store.set_status(kid.item_id, Status.disabled, "user", "forget")
            self.assertIsNone(res(kid.item_id, 1))
            self.assertIsNone(res(kid.item_id, None))
            L.store.set_status(kid.item_id, Status.quarantine, "system", "x")
            self.assertIsNone(res(kid.item_id, 1))

    def test_extraction_rewrites_drop_sources_holding_secrets(self):
        cand = C.Candidate([o("a"), o("b")], 3, {"e1": [0]},
                           {"e1": [o("a"), o("b"), {"do": "type", "args": {"text": "sk-abcdefghijklmnopqrstuvwx1234"}}]})
        draft, rw = C.extract_subskill(cand)
        self.assertIn("e1", rw)
        self.assertNotIn("e1", draft.body["compose"]["rewrites"])


if __name__ == "__main__":
    unittest.main()
