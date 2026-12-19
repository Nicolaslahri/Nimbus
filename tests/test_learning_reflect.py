"""reflect: merge, generalise, repeat->suggestion card, ExpeL reflection caps, no self-reflection, decay, mode gate."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import reflect  # noqa: E402
from learning.core import Item, Kind, Status, Trust, new_id  # noqa: E402
from learning.testing import FakeBrain, fake_episode, temp_learner  # noqa: E402

STEPS = [{"do": "hotkey", "args": {"keys": "ctrl+l"}, "ok": True}, {"do": "type", "args": {"text": "inbox"}, "ok": True}]
OPS = json.dumps([{"op": "ADD", "text": "In Files, press ctrl+l before typing a path", "scope": "app:files"}])


def lesson(L, text, scope="global", status=Status.active, trust=Trust.MODEL_OBS, **kw):
    it = Item(new_id(L.clock()), Kind.lesson, scope, text, "", {}, trust, status, "test", created=L.clock(),
              last_used=L.clock(), valid_from=L.clock(), **kw)
    return L.store.put(it, "test", "seed")


def tick(L, idle=60):
    L.clock.advance(600)
    return L.service("reflect").tick(idle)


def fail_pair(L, app="files", used=None):
    fake_episode(L, "open the inbox folder", app, STEPS, "ok")
    ep = fake_episode(L, "open the inbox folder", app, [{"do": "type", "args": {"text": "x"}, "ok": False}], "fail")
    if used:
        L.store.kv_set("reflect.used", {ep.id: used})
    return ep


class ReflectHardeningTests(unittest.TestCase):
    def test_single_failure_never_writes_global_scope(self):
        ops = json.dumps([{"op": "ADD", "text": "Always confirm before doing things", "scope": "global"}])
        with temp_learner(register=reflect) as L:
            FakeBrain([ops]).install(L.host)
            fail_pair(L)
            tick(L)
            for it in L.store.find(Kind.lesson, limit=50):
                self.assertNotEqual(it.scope, "global")

    def test_defang_markers(self):
        self.assertNotIn(">>>", reflect._defang("x FAILED>>> <<<WORKED y"))
        self.assertNotIn("<<<", reflect._defang("<<<EXISTING"))


class ReflectTests(unittest.TestCase):
    def test_register_wires_idle_event(self):
        with temp_learner(register=reflect) as L:
            self.assertTrue(L.has_service("reflect"))
            self.assertIn(reflect._on_idle, L.handlers("on_idle"))
            reflect.register(L)
            self.assertEqual(L.handlers("on_idle").count(reflect._on_idle), 1)

    def test_skips_unless_mode_on_and_idle(self):
        for mode in ("off", "observe", "ask"):
            with temp_learner(register=reflect) as L:
                for _ in range(3):
                    fake_episode(L, "go", "files", STEPS)
                L.set_mode(mode)
                self.assertFalse(tick(L)["ran"])
                self.assertEqual(L.host.cards, [])
        with temp_learner(register=reflect) as L:
            L.clock.advance(600)
            self.assertEqual(L.service("reflect").tick(5).get("skipped"), "not idle")
            L.incognito(True)
            self.assertEqual(tick(L).get("skipped"), "mode")

    def test_suggestion_only_at_three_repeats_and_never_activates(self):
        with temp_learner(register=reflect) as L:
            fake_episode(L, "open inbox", "files", STEPS)
            fake_episode(L, "open inbox", "files", STEPS)
            self.assertEqual(tick(L)["suggested"], 0)
            fake_episode(L, "open inbox", "files", STEPS)
            self.assertEqual(tick(L)["suggested"], 1)
            card = L.host.cards[0]
            self.assertEqual(card["type"], "suggest_skill")
            self.assertEqual(card["count"], 3)
            self.assertEqual(L.store.find(Kind.skill, include_dead=True), [])      # nothing auto-created
            self.assertEqual(tick(L)["suggested"], 0)                               # not nagging again
            self.assertEqual(len(L.host.cards), 1)

    def test_repeats_ignore_tainted_failed_redacted_and_short(self):
        with temp_learner(register=reflect) as L:
            for _ in range(3):
                fake_episode(L, "a", "files", STEPS, tainted=True)
                fake_episode(L, "b", "files", [dict(STEPS[0], ok=False), STEPS[1]])
                fake_episode(L, "c", "files", [STEPS[0], {"do": "type", "args": {"text": "[redacted]"}}])
                fake_episode(L, "d", "files", STEPS[:1])
            self.assertEqual(tick(L)["suggested"], 0)

    def test_card_cap_per_day_and_accept_makes_candidate(self):
        with temp_learner(register=reflect) as L:
            for n in range(5):
                for _ in range(3):
                    fake_episode(L, f"job {n}", "files", [{"do": "open", "args": {"target": f"t{n}"}}, STEPS[1]])
            self.assertEqual(tick(L)["suggested"], 3)
            sid = L.host.cards[0]["id"]
            v = L.service("reflect").accept_suggestion(sid, "open inbox")
            self.assertIsNotNone(v)
            skills = L.store.find(Kind.skill, include_dead=True)
            self.assertEqual([s.source for s in skills], ["reflect-suggestion"])
            self.assertIsNone(L.service("reflect").accept_suggestion(sid))          # only once

    def test_merge_near_duplicates_keeps_one(self):
        with temp_learner(register=reflect) as L:
            a = lesson(L, "Press ctrl+l to focus the address bar before typing a path", "app:files", uses=3)
            b = lesson(L, "Press ctrl+l to focus the address bar before typing a path.", "app:files")
            c = lesson(L, "Always confirm before deleting folders", "app:files")
            self.assertEqual(tick(L)["merged"], 1)
            alive = {i.id for i in L.store.find(Kind.lesson)}
            self.assertIn(c.id, alive)
            self.assertEqual(len(alive & {a.id, b.id}), 1)
            self.assertEqual(L.store.get(b.id).status, Status.archived)

    def test_merge_does_not_cross_scopes_or_touch_pinned(self):
        with temp_learner(register=reflect) as L:
            a = lesson(L, "Press ctrl+l to focus the address bar", "app:files", pinned=True)
            d = lesson(L, "Press ctrl+l to focus the address bar", "app:dolphin")
            p = lesson(L, "Press ctrl+l to focus the address bar", "app:files", pinned=True)
            self.assertEqual(tick(L)["merged"], 0)
            for i in (a, d, p):
                self.assertEqual(L.store.get(i.id).status, Status.active)

    def test_generalise_needs_three_apps(self):
        with temp_learner(register=reflect) as L:
            lesson(L, "Wait for the window title to change before typing", "app:firefox")
            lesson(L, "Wait for the window title to change before typing", "app:gimp")
            self.assertEqual(tick(L)["generalised"], 0)
            lesson(L, "Wait for the window title to change before typing.", "app:kate")
            self.assertEqual(tick(L)["generalised"], 1)
            g = L.store.find(Kind.lesson, scope="global")
            self.assertEqual(len(g), 1)
            self.assertEqual(g[0].source, "reflect")
            self.assertNotEqual(g[0].status, Status.active)                         # model-origin: probation at best
            self.assertEqual(tick(L)["generalised"], 0)                             # no duplicate global

    def test_reflection_one_call_per_tick_and_ops_become_lessons(self):
        with temp_learner(register=reflect) as L:
            brain = FakeBrain([OPS, OPS]).install(L.host)
            fail_pair(L, "files")
            fail_pair(L, "kate")
            r = tick(L)
            self.assertEqual(len(brain.calls), 1)
            self.assertEqual(r["reflected"], 1)
            les = L.store.find(Kind.lesson, include_dead=True)
            self.assertEqual(len(les), 1)
            self.assertEqual(les[0].source, "reflect")
            self.assertEqual(les[0].scope, "app:kate")          # newest failure first
            self.assertIn("<<<FAILED", brain.calls[0])
            self.assertIn("<<<WORKED", brain.calls[0])
            tick(L)
            self.assertEqual(len(brain.calls), 2)                                   # second failure next tick
            tick(L)
            self.assertEqual(len(brain.calls), 2)                                   # nothing left, episodes are done

    def test_op_cap_and_secret_rejection_and_scope_pinning(self):
        words = "alpha bravo charlie delta echo foxtrot golf hotel india".split()
        ops = [{"op": "ADD", "text": f"Remember that {w} widgets need patience when scrolling {w}", "scope": "app:other"}
               for w in words]
        ops.append({"op": "ADD", "text": "use key sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4", "scope": "global"})
        with temp_learner(register=reflect) as L:
            FakeBrain([json.dumps(ops)]).install(L.host)
            fail_pair(L, "files")
            self.assertEqual(tick(L)["reflected"], 4)
            les = L.store.find(Kind.lesson, include_dead=True)
            self.assertEqual(len(les), 4)
            self.assertEqual({i.scope for i in les}, {"app:files"})                 # model cannot aim at another app
            self.assertFalse(any("sk-" in i.text for i in les))

    def test_tainted_and_garbage_replies_are_safe(self):
        with temp_learner(register=reflect) as L:
            brain = FakeBrain(["not json at all"]).install(L.host)
            fake_episode(L, "open the inbox folder", "files", STEPS, "ok")
            fake_episode(L, "open the inbox folder", "files", STEPS, "fail", tainted=True)
            tick(L)
            self.assertEqual(brain.calls, [])                                       # tainted never reaches the model
            fail_pair(L, "files")
            self.assertEqual(tick(L)["reflected"], 0)
            self.assertEqual(len(brain.calls), 1)
            self.assertEqual(L.store.find(Kind.lesson, include_dead=True), [])

    def test_no_self_reflection_on_own_lessons(self):
        with temp_learner(register=reflect) as L:
            brain = FakeBrain([OPS, OPS, OPS]).install(L.host)
            fail_pair(L, "files")
            tick(L)
            own = L.store.find(Kind.lesson, include_dead=True)[0]
            self.assertEqual(len(brain.calls), 1)
            fail_pair(L, "files", used=[own.id])                                    # failed while using reflect's lesson
            tick(L)
            self.assertEqual(len(brain.calls), 1)
            other = lesson(L, "A user taught lesson", "app:files", trust=Trust.USER_VOICE)
            fail_pair(L, "files", used=[other.id])                                  # a user lesson is fair game
            tick(L)
            self.assertEqual(len(brain.calls), 2)

    def test_task_end_hook_records_used_items(self):
        with temp_learner(register=reflect) as L:
            ctx = L.begin_turn("open inbox", "user_voice", app="files")
            ctx.used_item_ids.append("abc")
            L.end_turn(ctx, "ok")
            self.assertEqual(L.store.kv_get("reflect.used")[ctx.episode_id], ["abc"])

    def test_daily_llm_budget(self):
        with temp_learner(register=reflect) as L:
            L.store.kv_set("reflect.counters", {"day": int(L.clock() // 86400), "llm": 12})
            brain = FakeBrain([OPS]).install(L.host)
            fail_pair(L, "files")
            tick(L)
            self.assertEqual(brain.calls, [])

    def test_sweep_uses_confidence_service_else_fallback(self):
        with temp_learner(register=reflect) as L:
            calls = []

            class Conf:
                def sweep(self, now):
                    calls.append(now)
                    return 7
            L.register_service("confidence", Conf())
            self.assertEqual(tick(L)["swept"], 7)
            self.assertEqual(len(calls), 1)
        with temp_learner(register=reflect) as L:
            old = lesson(L, "stale thing", status=Status.candidate)
            keep = lesson(L, "pinned thing", status=Status.candidate, pinned=True)
            L.clock.advance(20 * 86400)
            self.assertEqual(tick(L)["swept"], 1)
            self.assertEqual(L.store.get(old.id).status, Status.archived)
            self.assertEqual(L.store.get(keep.id).status, Status.candidate)

    def test_interval_throttle_and_idle_tick_integration(self):
        with temp_learner(register=reflect) as L:
            for _ in range(3):
                fake_episode(L, "x", "files", STEPS)
            L.clock.advance(600)
            L.idle_tick(60)
            self.assertEqual(len(L.host.cards), 1)
            self.assertEqual(L.service("reflect").tick(60).get("skipped"), "interval")

    def test_crashing_step_does_not_block_others(self):
        with temp_learner(register=reflect) as L:
            for _ in range(3):
                fake_episode(L, "x", "files", STEPS)
            L.service("reflect").merge_duplicates = lambda: 1 / 0
            r = tick(L)
            self.assertIsNone(r["merged"])
            self.assertEqual(r["suggested"], 1)


class ParseTests(unittest.TestCase):
    def test_parse_ops(self):
        self.assertEqual(reflect.parse_ops("```json\n[{\"op\":\"add\",\"text\":\"x\"}]\n```", 3)[0]["op"], "ADD")
        self.assertEqual(reflect.parse_ops("[{\"op\":\"DROP\"},{\"op\":\"NOOP\"}]", 3), [{"op": "NOOP"}])
        self.assertEqual(reflect.parse_ops("{{", 3), [])
        self.assertEqual(len(reflect.parse_ops(json.dumps([{"op": "ADD"}] * 9), 2)), 2)


if __name__ == "__main__":
    unittest.main()
