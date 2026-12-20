import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from goals.deciders.generic import GenericDecider, compact, parse_reply, sanitize_actions, text_diff
from goals.events import GoalSpec, Obs
from goals.limits import CostMeter

SPEC = GoalSpec("generic", "keep scrolling")
ACT = {"kind": "act", "summary": "scroll", "actions": [{"do": "scroll", "dy": 400}]}


class Model:
    def __init__(self, *replies, usage=None):
        self.replies, self.prompts, self.images, self.usage = list(replies), [], [], usage

    def __call__(self, prompt, images=None):
        self.prompts.append(prompt)
        self.images.append(images)
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(r, Exception):
            raise r
        return r, self.usage


def O(d="a", **data):
    return Obs(d, data)


class ChangeGate(unittest.TestCase):
    def test_clock_tick_does_not_call_model(self):
        m = Model(({"kind": "wait", "summary": "w"}))
        g = GenericDecider(m)
        g.decide(O("a", text="Feed\npost 1", clock="10:00", ts=1), SPEC, [])
        r = g.decide(O("b", text="Feed\npost 1", clock="10:01", ts=2), SPEC, [])
        self.assertEqual((r.kind, len(m.prompts)), ("wait", 1))

    def test_real_change_calls_and_sends_diff(self):
        m = Model(ACT)
        g = GenericDecider(m)
        g.decide(O("a", text="Feed\npost 1"), SPEC, [])
        g.decide(O("b", text="Feed\npost 1\npost 2"), SPEC, [])
        self.assertEqual(len(m.prompts), 2)
        self.assertIn("post 2", m.prompts[1])
        self.assertIn("added", m.prompts[1])

    def test_screen_change_flag_forces_call(self):
        m = Model(ACT)
        g = GenericDecider(m)
        g.decide(O("a", text="x"), SPEC, [])
        g.decide(O("b", text="x", shot_changed=True), SPEC, [])
        self.assertEqual(len(m.prompts), 2)

    def test_image_goes_out_of_band_only_when_supported(self):
        m = Model(ACT)
        GenericDecider(m).decide(O("a", text="x", image="QUJD"), SPEC, [])
        self.assertEqual(m.images[0], ["QUJD"])
        self.assertNotIn("QUJD", m.prompts[0])
        prompts = []
        GenericDecider(lambda p: (prompts.append(p) or ACT, None)).decide(O("a", image="QUJD"), SPEC, [])
        self.assertEqual(len(prompts), 1)
        self.assertNotIn("QUJD", prompts[0])


class Budget(unittest.TestCase):
    def test_action_budget_and_vocabulary(self):
        acts = [{"do": "click"}, {"do": "evil_rm"}, {"do": "type", "text": "x" * 900}, {"do": "key"}, {"do": "scroll"}, "junk"]
        kept, dropped = sanitize_actions(acts, 3)
        self.assertEqual([a["do"] for a in kept], ["click", "type", "key"])
        self.assertEqual(len(kept[1]["text"]), 500)
        self.assertEqual(dropped, 3)

    def test_decide_caps_actions(self):
        m = Model({"kind": "act", "summary": "many", "actions": [{"do": "click"}] * 6})
        r = GenericDecider(m, max_actions=2).decide(O("a", text="x"), SPEC, [])
        self.assertEqual(len(r.actions), 2)

    def test_act_with_no_valid_action_waits(self):
        r = GenericDecider(Model({"kind": "act", "summary": "s", "actions": [{"do": "nope"}]})).decide(O("a"), SPEC, [])
        self.assertEqual(r.kind, "wait")


class Memory(unittest.TestCase):
    def test_last_n_cycles_fed_back(self):
        m = Model(ACT)
        g = GenericDecider(m, memory_n=2)
        for i in range(4):
            g.decide(O(str(i), text=f"line {i}"), SPEC, [])
        self.assertEqual(len(g.cycles), 2)
        self.assertIn('"scroll"', m.prompts[-1])
        self.assertEqual(m.prompts[-1].count('"summary": "scroll"'), 2)

    def test_prompt_size_bounded(self):
        m = Model(ACT)
        g = GenericDecider(m)
        for i in range(30):
            g.decide(O(str(i), text="y" * 20000 + str(i)), SPEC, [])
        self.assertTrue(all(len(p) < 13000 for p in m.prompts))

    def test_loop_memory_used_before_own(self):
        m = Model(ACT)
        GenericDecider(m).decide(O("a", text="x"), SPEC, [{"summary": "earlier thing"}])
        self.assertIn("earlier thing", m.prompts[0])

    def test_stuck_same_action_no_change_asks(self):
        g = GenericDecider(Model(ACT), max_repeat=3)
        kinds = [g.decide(O(str(i), text="same", shot_changed=False, k=i), SPEC, []).kind for i in range(5)]
        self.assertIn("ask", kinds)

    def test_scrolling_with_new_text_is_not_stuck(self):
        g = GenericDecider(Model(ACT), max_repeat=3)
        kinds = [g.decide(O(str(i), text=f"post {i}"), SPEC, []).kind for i in range(6)]
        self.assertEqual(set(kinds), {"act"})


class Cost(unittest.TestCase):
    def test_cap_blocks_call(self):
        meter = CostMeter(paid=True, price=(1000, 1000))
        m = Model(ACT, usage={"prompt_tokens": 1000, "completion_tokens": 0})   # $1 per call
        g = GenericDecider(m, meter, max_cost=1.5)
        spec = GoalSpec("generic", "x")
        r1 = g.decide(O("a", text="1"), spec, [])
        r2 = g.decide(O("b", text="2"), spec, [])
        self.assertEqual((r1.kind, r2.kind, len(m.prompts)), ("act", "done", 1))
        self.assertEqual(r2.reason, "cost limit")

    def test_cap_from_spec_params(self):
        meter = CostMeter(paid=True)
        g = GenericDecider(Model(ACT), meter)
        spec = GoalSpec("generic", "x", params={"max_cost": 0.015})
        kinds = [g.decide(O(str(i), text=str(i)), spec, []).kind for i in range(4)]
        self.assertEqual(kinds[-1], "done")

    def test_local_free_never_capped(self):
        g = GenericDecider(Model(ACT), CostMeter(paid=False), max_cost=0.01)
        self.assertEqual([g.decide(O(str(i), text=str(i)), SPEC, []).kind for i in range(5)], ["act"] * 5)

    def test_min_gap_skips_call(self):
        t = [100.0]
        m = Model(ACT)
        g = GenericDecider(m, min_gap_s=5, clock=lambda: t[0])
        g.decide(O("a", text="1"), SPEC, [])
        self.assertEqual(g.decide(O("b", text="2"), SPEC, []).kind, "wait")
        t[0] += 6
        self.assertEqual(g.decide(O("c", text="3"), SPEC, []).kind, "act")
        self.assertEqual(len(m.prompts), 2)


class Robust(unittest.TestCase):
    def test_garbage_waits_then_asks(self):
        g = GenericDecider(Model(({"oops": 1})), max_fail=3)
        kinds = [g.decide(O(str(i), text=str(i)), SPEC, []).kind for i in range(3)]
        self.assertEqual(kinds, ["wait", "wait", "ask"])

    def test_model_errors_back_off_then_done(self):
        g = GenericDecider(Model(RuntimeError("down")), max_fail=2)
        a = g.decide(O("a", text="1"), SPEC, [])
        b = g.decide(O("b", text="2"), SPEC, [])
        self.assertEqual((a.kind, b.kind), ("wait", "done"))

    def test_string_reply_with_json(self):
        self.assertEqual(parse_reply('Sure: {"kind": "wait"} ok')["kind"], "wait")
        self.assertIsNone(parse_reply("no json"))
        r = GenericDecider(Model('```json\n{"kind":"done","summary":"finished"}\n```')).decide(O("a"), SPEC, [])
        self.assertEqual((r.kind, r.summary), ("done", "finished"))

    def test_no_model(self):
        self.assertEqual(GenericDecider().decide(O("a"), SPEC, []).kind, "done")

    def test_registry_builds_it(self):
        from goals import registry
        self.assertIsInstance(registry.make("generic", ask=None).inner, GenericDecider)   # TemplateDecider wraps it

    def test_helpers(self):
        self.assertEqual(text_diff("a\nb", "b\nc"), {"added": ["c"], "removed": ["a"]})
        self.assertEqual(text_diff("a 10:01", "a 10:02"), {})
        d = compact({"image": "zzz", "elements": [{"text": "t" * 300}] * 60})
        self.assertNotIn("image", d)
        self.assertEqual((len(d["elements"]), d["elements_more"], len(d["elements"][0]["text"])), (40, 20, 80))


if __name__ == "__main__":
    unittest.main()
