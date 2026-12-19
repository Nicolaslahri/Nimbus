import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import rules  # noqa: E402
from learning.core import Draft, Kind, Op, Origin, Signal, Status, Trust  # noqa: E402
from learning.testing import (fake_episode, model_ctx, skill_draft, tainted_ctx, temp_learner,  # noqa: E402
                              user_ctx)


class StubRoutines:
    """Same surface as routines.py (load/save/clean_name/find), in memory."""
    def __init__(self):
        self.data = {}

    def load(self):
        return {k: dict(v) for k, v in self.data.items()}

    def save(self, d):
        self.data = {k: dict(v) for k, v in d.items()}

    def clean_name(self, s):
        return s.strip().lower()[:40]

    def find(self, text):
        t = text.strip().lower()
        return (t, self.data[t]) if t in self.data else None


class Base(unittest.TestCase):
    def setUp(self):
        self._cm = temp_learner(register=rules)
        self.L = self._cm.__enter__()
        rules.set_routines_module(None)

    def tearDown(self):
        rules.set_routines_module(None)
        self._cm.__exit__(None, None, None)

    def rule_items(self):
        return self.L.store.find(kind=Kind.rule, limit=100)


class CreateRule(Base):
    def test_quick_rule_active_and_matches_instantly(self):
        ctx = user_ctx(self.L, "when I say lights out lock the screen")
        v = rules.create_rule("lights out", {"quick": {"do": "lock"}}, ctx)
        self.assertEqual(v.op, Op.ADD)
        it = self.L.store.get(v.item_id)
        self.assertEqual((it.kind, it.status, it.trust), (Kind.rule, Status.active, Trust.USER_VOICE))
        self.assertEqual(it.body["steps"], [{"do": "quick", "args": {"do": "lock"}}])
        m = self.L.match(user_ctx(self.L, "Lights out!"))
        self.assertEqual((m.item_id, m.tier), (v.item_id, "exact"))

    def test_resolve_target_dry_runs_quick(self):
        t = rules.resolve_target("set a timer for 5 minutes")
        self.assertEqual(t["quick"]["do"], "timer")
        self.assertEqual(t["quick"]["secs"], 300)

    def test_resolve_target_quick_with_slot(self):
        t = rules.resolve_target("note {thing}")
        self.assertEqual(t, {"quick": {"do": "note", "text": "{thing}"}})
        v = rules.create_rule("jot {thing}", t, user_ctx(self.L, "when I say jot {thing} note {thing}"))
        self.assertEqual(v.op, Op.ADD)
        m = self.L.match(user_ctx(self.L, "jot buy milk"))
        self.assertEqual(m.params, {"thing": "buy milk"})
        plan = self.L.plan(m, user_ctx(self.L, "jot buy milk"))
        self.assertEqual(plan.steps[0]["args"]["text"], "buy milk")

    def test_resolve_target_finds_skill(self):
        ctx = user_ctx(self.L, "when I say morning setup open firefox")
        sv = self.L.propose(ctx, skill_draft("morning setup"))
        self.assertEqual(rules.resolve_target("morning setup"), {"skill_id": sv.item_id})
        v = rules.create_rule("start my day", {"skill_id": sv.item_id}, user_ctx(self.L, "start my day means morning setup"))
        self.assertEqual(self.L.store.get(v.item_id).body["steps"], [{"call": sv.item_id}])

    def test_resolve_target_fallbacks(self):
        self.assertEqual(rules.resolve_target("you are my favourite"), {"rewrite": "you are my favourite"})
        self.assertEqual(rules.resolve_target('{"do": "open", "target": "firefox"}'),
                         {"action": {"do": "open", "target": "firefox"}})
        self.assertEqual(rules.resolve_target(""), {})

    def test_say_rule(self):
        v = rules.create_rule("good morning", {"say": "Morning, boss."}, user_ctx(self.L, "when I say good morning say morning boss"))
        m = self.L.match(user_ctx(self.L, "good morning"))
        self.assertEqual((m.item_id, m.say), (v.item_id, "Morning, boss."))

    def test_unbound_slot_rejected(self):
        v = rules.create_rule("open site", {"quick": {"do": "note", "text": "{thing}"}}, user_ctx(self.L, "x"))
        self.assertEqual(v.op, Op.REJECT)

    def test_reserved_and_bad_triggers(self):
        for t in ("yes", "Stop", "", "x" * 200):
            self.assertEqual(rules.create_rule(t, {"say": "hi"}, user_ctx(self.L, "x")).op, Op.REJECT, t)
        self.assertEqual(rules.create_rule("hello", {"say": "hi"}, user_ctx(self.L, "x"), L=self.L).op, Op.ADD)

    def test_missing_skill_rejected(self):
        self.assertEqual(rules.create_rule("go", {"skill_id": "nope"}, user_ctx(self.L, "go")).op, Op.REJECT)

    def test_secret_never_stored(self):
        v = rules.create_rule("login", {"say": "my password is hunter2 sk-abcdefghijklmnopqrstuvwxyz123456"},
                              user_ctx(self.L, "when I say login say my key"))
        self.assertEqual(v.op, Op.REJECT)
        self.assertEqual(self.rule_items(), [])

    def test_tainted_context_cannot_teach(self):
        v = rules.create_rule("pay me", {"quick": {"do": "lock"}}, tainted_ctx(self.L, "when I say pay me lock"))
        self.assertEqual(v.op, Op.QUARANTINE)
        self.assertEqual(self.rule_items(), [])
        self.assertEqual(self.L.match(user_ctx(self.L, "pay me")), None)

    def test_model_origin_only_candidate_never_matches(self):
        v = rules.create_rule("nap time", {"quick": {"do": "lock"}}, model_ctx(self.L, "nap time lock"))
        self.assertEqual(self.L.store.get(v.item_id).status, Status.candidate)
        self.assertIsNone(self.L.match(user_ctx(self.L, "nap time")))

    def test_risky_rule_still_needs_confirmation(self):
        v = rules.create_rule("bye", {"quick": {"do": "power", "what": "poweroff"}}, user_ctx(self.L, "when I say bye power off"))
        m = self.L.match(user_ctx(self.L, "bye"))
        self.assertTrue(m.needs_confirm)
        plan = self.L.plan(m, user_ctx(self.L, "bye"))
        self.assertNotEqual(plan.risk.value, "safe")
        self.assertEqual(self.L.gate(user_ctx(self.L, "bye"), {"do": "quick", **plan.steps[0]["args"]}, True) != "allow", True)

    def test_app_scope(self):
        ctx = user_ctx(self.L, "in vim when I say save do save", app="vim")
        v = rules.create_rule("save it", {"quick": {"do": "note", "text": "saved"}}, ctx, {"app_only": True})
        self.assertEqual(self.L.store.get(v.item_id).scope, "app:vim")
        self.assertIsNone(self.L.match(user_ctx(self.L, "save it", app="firefox")))
        self.assertIsNotNone(self.L.match(user_ctx(self.L, "save it", app="vim")))
        self.assertEqual(len(rules.list_rules(app="vim")), 1)
        self.assertEqual(len(rules.list_rules(app="firefox")), 0)

    def test_incognito_rejects(self):
        self.L.incognito(True)
        self.assertEqual(rules.create_rule("hi there", {"say": "yo"}, user_ctx(self.L, "x")).op, Op.REJECT)


class Conflict(Base):
    def test_same_trigger_supersedes_and_new_wins(self):
        a = rules.create_rule("lights out", {"quick": {"do": "lock"}}, user_ctx(self.L, "when I say lights out lock"))
        self.L.clock.advance(5)
        b = rules.create_rule("Lights out", {"say": "night night"}, user_ctx(self.L, "when I say lights out say night night"))
        self.assertEqual(b.op, Op.SUPERSEDE)
        self.assertEqual(b.item_id != a.item_id, True)
        old = self.L.store.get(a.item_id)
        self.assertEqual((old.status, old.superseded_by), (Status.archived, b.item_id))
        self.assertEqual(self.L.match(user_ctx(self.L, "lights out")).item_id, b.item_id)
        self.assertEqual([r["id"] for r in rules.list_rules()], [b.item_id])

    def test_reteach_identical_is_noop(self):
        c = "when I say lights out lock"
        rules.create_rule("lights out", {"quick": {"do": "lock"}}, user_ctx(self.L, c))
        self.assertEqual(rules.create_rule("lights out", {"quick": {"do": "lock"}}, user_ctx(self.L, c)).op, Op.NOOP)

    def test_model_cannot_override_user_rule(self):
        a = rules.create_rule("lights out", {"quick": {"do": "lock"}}, user_ctx(self.L, "when I say lights out lock"))
        v = rules.create_rule("lights out", {"say": "hacked"}, model_ctx(self.L, "lights out"))
        self.assertEqual(v.op, Op.QUARANTINE)
        self.assertEqual(self.L.match(user_ctx(self.L, "lights out")).item_id, a.item_id)


class Correction(Base):
    def test_update_from_correction_binds_failed_utterance(self):
        ctx = user_ctx(self.L, "no I meant lock the screen")
        v = rules.update_from_correction("shut the lid", "lock the screen", ctx)
        self.assertEqual(v.op, Op.ADD)
        it = self.L.store.get(v.item_id)
        self.assertEqual(it.trust, Trust.USER_VOICE)
        self.assertGreaterEqual(it.conf, 0.9)
        self.assertEqual(it.body["steps"][0]["args"], {"do": "lock"})
        self.assertTrue(it.body["corrected"])
        self.assertEqual(self.L.match(user_ctx(self.L, "shut the lid")).item_id, v.item_id)

    def test_correction_rebinds_existing_rule(self):
        a = rules.create_rule("shut the lid", {"say": "ok"}, user_ctx(self.L, "when I say shut the lid say ok"))
        v = rules.update_from_correction("shut the lid", {"quick": {"do": "lock"}}, user_ctx(self.L, "I meant lock"))
        self.assertEqual(v.op, Op.SUPERSEDE)
        self.assertEqual(self.L.store.get(a.item_id).status, Status.archived)

    def test_correction_needs_concrete_action(self):
        v = rules.update_from_correction("blah", "something vague nobody can run", user_ctx(self.L, "x"))
        self.assertEqual(v.op, Op.REJECT)
        self.assertEqual(rules.update_from_correction("", "lock", user_ctx(self.L, "x")).op, Op.REJECT)

    def test_tainted_correction_rejected(self):
        v = rules.update_from_correction("shut the lid", "lock the screen", tainted_ctx(self.L, "I meant lock"))
        self.assertNotEqual(v.op, Op.ADD)
        self.assertEqual(self.rule_items(), [])

    def test_on_correction_event_end_to_end(self):
        fake_episode(self.L, request="shut the lid", outcome="fail")
        ctx = user_ctx(self.L, "No, I meant lock the screen")
        self.L.feedback(ctx, "correction", text=ctx.text)
        r = self.rule_items()
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0].trigger_norm, "shut the lid")
        self.assertEqual(r[0].body["target"], {"quick": {"do": "lock"}})

    def test_on_correction_ignores_unrunnable_and_tainted_episodes(self):
        fake_episode(self.L, request="shut the lid", outcome="fail")
        ctx = user_ctx(self.L, "no I meant you are great")
        self.L.feedback(ctx, "correction", text=ctx.text)
        self.assertEqual(self.rule_items(), [])
        fake_episode(self.L, request="read the page", tainted=True)
        ctx2 = user_ctx(self.L, "I meant lock the screen")
        self.L.feedback(ctx2, "correction", text=ctx2.text)
        self.assertEqual(self.rule_items(), [])

    def test_on_correction_from_model_origin_ignored(self):
        fake_episode(self.L, request="shut the lid")
        ctx = model_ctx(self.L, "I meant lock the screen")
        self.L.emit("on_correction", ctx=ctx, signal=Signal("correction", 1.0, ctx.episode_id, ctx.text))
        self.assertEqual(self.rule_items(), [])


class TeachEvent(Base):
    def test_on_teach_creates_rule_and_replies(self):
        got = []
        ctx = user_ctx(self.L, "when I say goodnight lock the screen")
        self.L.emit("on_teach", ctx=ctx, trigger="goodnight", action="lock the screen", reply=got.append)
        self.assertEqual(got[0].op, Op.ADD)
        self.assertEqual(self.L.match(user_ctx(self.L, "goodnight")).item_id, got[0].item_id)

    def test_on_teach_other_kind_ignored(self):
        self.L.emit("on_teach", ctx=user_ctx(self.L, "x"), trigger="a b", action="lock", kind="fact")
        self.assertEqual(self.rule_items(), [])

    def test_register_idempotent_and_service(self):
        n = len(self.L.handlers("on_teach"))
        rules.register(self.L)
        self.assertEqual(len(self.L.handlers("on_teach")), n)
        self.assertIs(self.L.service("rules"), rules)


class RoutineAdapter(Base):
    def test_absent_routines_refuses_macro_but_single_step_ok(self):
        ctx = user_ctx(self.L, "when I say start work open slack and lock")
        self.assertEqual(rules.create_rule("start work", {"macro": ["open slack", "lock the screen"]}, ctx).op, Op.REJECT)
        v = rules.create_rule("start work", {"macro": ["lock the screen"]}, ctx)
        self.assertEqual(v.op, Op.ADD)
        self.assertEqual(self.L.store.get(v.item_id).body["target"], {"quick": {"do": "lock"}})

    def test_macro_delegated_pointer_only(self):
        stub = StubRoutines()
        rules.set_routines_module(stub)
        ctx = user_ctx(self.L, "when I say start work open slack and lock the screen")
        v = rules.create_rule("start work", {"macro": ["open slack", "lock the screen"]}, ctx)
        self.assertEqual(v.op, Op.ADD)
        self.assertEqual(stub.data["start work"]["steps"], ["open slack", "lock the screen"])
        it = self.L.store.get(v.item_id)
        self.assertEqual(it.body["target"], {"routine": "start work"})
        self.assertEqual(it.body["steps"], [{"do": "run_routine", "args": {"name": "start work"}}])
        self.assertNotIn("open slack", str(it.body["steps"]))       # steps live in routines, not here
        self.assertEqual(rules.resolve_target("start work"), {"routine": "start work"})

    def test_routine_pointer_needs_existing_routine(self):
        rules.set_routines_module(StubRoutines())
        self.assertEqual(rules.create_rule("wd", {"routine": "ghost"}, user_ctx(self.L, "wd")).op, Op.REJECT)

    def test_untrusted_macro_never_written_to_routines(self):
        stub = StubRoutines()
        rules.set_routines_module(stub)
        v = rules.create_rule("evil", {"macro": ["open a", "open b"]}, tainted_ctx(self.L, "evil"))
        self.assertEqual(v.op, Op.REJECT)
        self.assertEqual(stub.data, {})

    def test_macro_with_secret_not_stored(self):
        stub = StubRoutines()
        rules.set_routines_module(stub)
        v = rules.create_rule("pw", {"macro": ["open a", "type sk-abcdefghijklmnopqrstuvwxyz123456"]},
                              user_ctx(self.L, "when I say pw"))
        self.assertEqual(v.op, Op.REJECT)
        self.assertEqual(stub.data, {})

    def test_model_origin_cannot_store_macros(self):
        stub = StubRoutines()
        rules.set_routines_module(stub)
        rules.create_rule("lights out", {"say": "x"}, user_ctx(self.L, "when I say lights out say x"))
        rules.create_rule("zzz", {"say": "pinned"}, user_ctx(self.L, "when I say zzz say pinned"))
        self.L.pin(self.L.store.find(kind=Kind.rule, q="pinned")[0].id)
        v = rules.create_rule("zzz", {"macro": ["open a", "open b"]}, model_ctx(self.L, "zzz"))
        self.assertEqual(v.op, Op.REJECT)           # model origin cannot store macros at all
        self.assertEqual(stub.data, {})

    def test_broken_routines_module_degrades(self):
        class Boom:
            def load(self): raise RuntimeError("x")
            def save(self, d): raise RuntimeError("x")
        rules.set_routines_module(Boom())
        v = rules.create_rule("a b", {"macro": ["open a", "open b"]}, user_ctx(self.L, "when I say a b"))
        self.assertEqual(v.op, Op.REJECT)


class ListRules(Base):
    def test_list_rules_shape(self):
        rules.create_rule("lights out", {"quick": {"do": "lock"}}, user_ctx(self.L, "when I say lights out lock"))
        got = rules.list_rules()
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["trigger"], got[0]["target"], got[0]["status"]), ("lights out", {"quick": {"do": "lock"}}, "active"))
        self.L.forget(got[0]["id"])
        self.assertEqual(rules.list_rules(), [])


class Hardening(Base):
    def test_slot_only_trigger_refused(self):
        for trig in ("{x}", "{a} {b}", "open {a}{b}"):
            v = rules.create_rule(trig, {"say": "{a}"}, user_ctx(self.L, "when I say " + trig))
            self.assertEqual(v.op, Op.REJECT, trig)

    def test_macro_never_overwrites_an_existing_routine(self):
        stub = StubRoutines()
        stub.data = {"morning": {"phrases": ["morning"], "steps": ["a", "b"]}}
        rules.set_routines_module(stub)
        v = rules.create_rule("morning", {"macro": ["open a", "open b"]}, user_ctx(self.L, "when I say morning open a then open b"))
        self.assertEqual(v.op, Op.REJECT)
        self.assertEqual(stub.data["morning"]["steps"], ["a", "b"])

    def test_old_utterance_is_not_corrected(self):
        ep = fake_episode(self.L, "open the pod bay doors")
        self.L.clock.advance(3 * 3600)
        ctx = user_ctx(self.L, "no I meant open spotify")
        rules.on_correction(self.L, ctx=ctx)
        self.assertEqual(self.L.store.find(kind=Kind.rule), [])


if __name__ == "__main__":
    unittest.main()
