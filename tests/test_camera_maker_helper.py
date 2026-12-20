import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import unittest

from camera import consent, kill, router
from camera import features as feat
from camera.errors import CameraError
from camera.fakes import FakeCapture, FakeVision
from camera.features import maker_helper as mh
from camera.maker_session import (ELECTRIC_NOTE, EMPTY, LAST, MOVED, STORE, THERMOMETER_NOTE, MakerSession, parse_steps,
                                  step_prompt)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

STEPS = ["Chop the onions", "Heat the oil", "Add the sauce", "Simmer until the sauce coats a spoon", "Serve"]


class _Pumped:
    """The real broker with the capture loop driven by hand (fake clock, no threads, no device). Each lease pumps
    0.3 s so the fake camera has delivered a frame before the feature asks for it."""

    def __init__(self, case, broker):
        self.case, self.b = case, broker
        self.leases = 0

    def lease(self, *a, **k):
        self.leases += 1
        ls = self.b.lease(*a, **k)
        self.case.pump(self.b, 0.3)
        return ls

    def __getattr__(self, name):
        return getattr(self.b, name)


class MakerCase(CamCase):
    def setUp(self):
        super().setUp()
        self.saved_reg = dict(feat.registry)
        feat.registry.clear()
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(self.saved_reg)))
        self.addCleanup(STORE.end)
        self.addCleanup(mh._hooks.update, dict(mh._hooks))
        mh._hooks.update(steps=None, explain=None)
        STORE.end()
        mh.register()                 # also installs the guards (the testkit cleared the listener lists)
        consent.grant("maker-helper")
        self.said, self.cards, self.statuses = [], [], []
        self.b = self.make_broker()
        self.pb = _Pumped(self, self.b)
        self.vision = FakeVision(["Yes, the sauce coats the spoon."])
        saved = dict(router._env)
        router._env.update(emit=self.emit, confirm=None, broker=self.pb, vision=self.vision)
        self.addCleanup(router._env.update, saved)

    def emit(self, ev, data):
        {"say": self.said, "card": self.cards, "status": self.statuses}.get(ev, []).append(data)

    def say_it(self, text):
        done = []
        handled = router.route(text, sync=True, done=done.append)
        return handled, done

    def start(self, kind="cook", title="Tomato curry", steps=STEPS):
        return STORE.start(MakerSession(kind, title, steps), on_clear=lambda: self.cards.append({"type": "cancelled", "id": "maker"}))

    def ctx(self):
        return router.make_context(mh.SPEC)

    def settle(self):
        """Leave the camera unused for longer than the 1 s grace so the device closes."""
        self.pump(self.b, 1.2)


class SessionMachine(unittest.TestCase):
    def test_next_repeat_and_bounds(self):
        s = MakerSession("cook", "Dal", ["Wash lentils", "Boil", "Temper"])
        self.assertEqual((s.number, s.total, s.current), (1, 3, "Wash lentils"))
        self.assertEqual(s.next(), MOVED)
        self.assertEqual(s.number, 2)
        self.assertEqual(s.say_step(), "Step 2 of 3: Boil")
        self.assertEqual(s.next(), MOVED)
        self.assertEqual(s.next(), LAST)
        self.assertEqual(s.next(), LAST)               # never runs past the end
        self.assertEqual((s.number, s.current), (3, "Temper"))

    def test_empty_session_and_end(self):
        s = MakerSession("build", "", [])
        self.assertEqual(s.next(), EMPTY)
        self.assertEqual((s.number, s.total, s.current), (0, 0, None))
        s = MakerSession("build", "Shelf", ["Cut", "Screw"])
        s.end()
        self.assertEqual((s.steps, s.current, s.title, s.ended), ([], None, "", True))

    def test_parse_steps_shapes(self):
        self.assertEqual(parse_steps("1. Boil water\n2) Add pasta\n3: Drain"), ["Boil water", "Add pasta", "Drain"])
        self.assertEqual(parse_steps("- one thing\n- another thing"), ["one thing", "another thing"])
        self.assertEqual(parse_steps("Boil the water. Add the pasta. Drain it."), ["Boil the water.", "Add the pasta.", "Drain it."])
        self.assertEqual(parse_steps("<think>hm</think>\n1. A step\n2. Another"), ["A step", "Another"])
        self.assertEqual(parse_steps(""), [])
        self.assertEqual(len(parse_steps("\n".join(f"{i}. step number {i}" for i in range(1, 80)))), 30)

    def test_card_shape(self):
        s = MakerSession("cook", "Curry", [f"step {i}" for i in range(8)])
        s.index = 2
        c = s.card(note="Yes.")
        self.assertEqual((c["type"], c["icon"], c["title"], c["text"], c["note"], c["value"]),
                         ("maker", "skillet", "Step 3 of 8", "step 2", "Yes.", "3/8"))
        self.assertEqual(MakerSession("build", "x", ["a"]).card()["icon"], "build")
        self.assertEqual(c["label"], "Session")


class CheckFlow(MakerCase):
    def test_each_check_opens_one_lease_and_the_camera_is_idle_between(self):
        self.start()
        self.assertEqual(self.factory_calls, 0)
        self.assertEqual(self.b.active_leases(), [])
        for n in range(1, 4):
            handled, done = self.say_it("is this done")
            self.assertTrue(handled)
            self.assertEqual(done, [True])
            self.assertEqual(self.pb.leases, n)
            self.assertEqual(self.factory_calls, n)            # the capture factory ran once per check
            self.assertEqual(self.b.active_leases(), [])       # ref count 0 the moment the check ends
            self.assertFalse(self.caps[-1].closed)             # still inside the 1 s grace window
            self.settle()
            self.assertTrue(self.caps[-1].closed)              # the device is closed 1 s after the check
            self.assertGreater(self.caps[-1].reads, 0)
        self.assertEqual(self.b.stats()["leases_opened"], 3)

    def test_session_phrases_never_touch_the_camera(self):
        self.start()
        for p in ("next step", "repeat that", "next step", "end session"):
            self.assertTrue(self.say_it(p)[0])
        self.assertEqual((self.factory_calls, self.pb.leases), (0, 0))

    def test_prompt_carries_the_current_step(self):
        s = self.start()
        s.index = 3
        self.say_it("is this done")
        prompt, system, fid, _shape = self.vision.calls[0]
        self.assertIn("Simmer until the sauce coats a spoon", prompt)
        self.assertTrue(prompt.startswith("Step 4: Simmer until the sauce coats a spoon."))
        self.assertIn("Does the image show this? Answer yes, no or not sure, with one reason", prompt)
        self.assertEqual(prompt, step_prompt(s))
        self.assertEqual(fid, "maker-helper")
        self.assertIn("not sure", system)
        self.say_it("next step")
        self.say_it("is this done")
        self.assertIn("Step 5: Serve", self.vision.calls[1][0])

    def test_protein_dish_ends_with_thermometer_note(self):
        self.vision.answers = ["Yes, the chicken looks golden."]
        self.start(title="Roast chicken", steps=["Season the chicken", "Roast until golden"])
        self.say_it("is this done")
        self.assertEqual(self.said[-1], "Yes, the chicken looks golden. " + THERMOMETER_NOTE)
        self.assertTrue(self.said[-1].endswith("Use a thermometer for meat."))
        self.assertTrue(self.cards[-1]["note"].endswith(THERMOMETER_NOTE))

    def test_protein_in_the_step_or_answer_counts_too(self):
        self.start(title="Dinner", steps=["Fry the sausages until browned"])
        self.say_it("is this done")
        self.assertTrue(self.said[-1].endswith(THERMOMETER_NOTE))
        STORE.end()
        self.vision.answers = ["No, the fish is still pale."]
        self.start(title="Dinner", steps=["Cook it"])
        self.say_it("is this done")
        self.assertTrue(self.said[-1].endswith(THERMOMETER_NOTE))

    def test_vegetarian_dish_has_no_suffix_and_the_answer_is_unchanged(self):
        self.vision.answers = ["Yes, the sauce coats the spoon."]
        self.start()
        self.say_it("is this done")
        self.assertEqual(self.said[-1], "Yes, the sauce coats the spoon.")
        self.assertNotIn("thermometer", self.said[-1])

    def test_not_sure_is_relayed_unchanged(self):
        ans = "Not sure: the pan is mostly out of the picture."
        self.vision.answers = [ans]
        self.start()
        self.say_it("is this done")
        self.assertEqual(self.said[-1], ans)
        self.assertEqual(self.cards[-1]["note"], ans)

    def test_no_electrical_or_gas_clearance(self):
        self.vision.answers = ["Yes, the wiring looks correct and it is safe to plug in."]
        self.start("build", "Lamp", ["Connect the mains wire to the switch", "Close the case"])
        self.say_it("is this done")
        self.assertEqual(self.said[-1], ELECTRIC_NOTE)
        self.assertNotIn("safe to", self.said[-1])
        self.vision.answers = ["Yes, both wires are in the terminal block."]
        self.say_it("is this done")
        self.assertTrue(self.said[-1].startswith("Yes, both wires are in the terminal block."))
        self.assertTrue(self.said[-1].endswith(ELECTRIC_NOTE))
        STORE.end()
        self.vision.answers = ["The burner flame looks fine and there is no gas leak."]
        self.start("cook", "Soup", ["Light the gas stove"])
        self.say_it("is this done")
        self.assertEqual(self.said[-1], ELECTRIC_NOTE)

    def test_no_picture_is_said_plainly(self):
        self.start()
        b = self.make_broker(factory=lambda w=640, h=480, fps=15: FakeCapture(frames=[]))
        router._env["broker"] = _Pumped(self, b)
        handled, done = self.say_it("is this done")
        self.assertEqual(done, [False])
        self.assertEqual(self.said[-1], "I could not get a picture. Try again.")
        self.assertEqual(self.vision.calls, [])

    def test_local_model_runs_after_the_lease_is_released_cloud_keeps_it(self):
        seen = []

        def ask(prompt):
            seen.append(len(self.b.active_leases()))
            return "Yes."
        self.vision.answers = ask
        self.start()
        self.say_it("is this done")
        consent.set_cloud("maker-helper", True, ack=("claude-x", "api.example.com"))
        self.say_it("is this done")
        self.assertEqual(seen, [0, 1])      # cloud: the lease (and the amber indicator) stays until the frame has gone
        self.assertEqual(self.b.active_leases(), [])

    def test_card_emitted_with_step_title(self):
        s = self.start()
        s.index = 2
        self.say_it("is this done")
        c = self.cards[-1]
        self.assertEqual((c["type"], c["icon"], c["title"]), ("maker", "skillet", "Step 3 of 5"))


class HardwareMode(MakerCase):
    def test_connector_led_and_part_prompts(self):
        self.vision.answers = ["A USB-C port. Not sure of the model."]
        self.assertTrue(self.say_it("what is this connector")[0])
        self.assertIn("connector", self.vision.calls[-1][0].lower())
        self.assertEqual(self.said[-1], "A USB-C port. Not sure of the model.")
        self.assertEqual(self.b.active_leases(), [])
        self.say_it("what's that LED saying")
        self.assertIn("LED", self.vision.calls[-1][0])
        self.say_it("is this the right screw")
        self.assertIn("screw", self.vision.calls[-1][0])
        self.assertEqual(self.pb.leases, 3)

    def test_part_prompt_includes_the_step_when_a_session_is_live(self):
        self.start("build", "Shelf", ["Fix the bracket with two M4 screws"])
        self.say_it("is this the right screw")
        self.assertIn("Fix the bracket with two M4 screws", self.vision.calls[-1][0])

    def test_led_error_reading_feeds_the_explain_error_flow(self):
        seen = []
        mh.configure(explain_error=lambda t: seen.append(t) or "Red on a router usually means no internet.")
        self.vision.answers = ["A red LED labelled WAN is lit. It may be an error."]
        self.say_it("what's that LED saying")
        self.assertEqual(len(seen), 1)
        self.assertIn("WAN", seen[0])
        self.assertTrue(self.said[-1].endswith("Red on a router usually means no internet."))

    def test_calm_reading_does_not_call_explain(self):
        seen = []
        mh.configure(explain_error=lambda t: seen.append(t))
        self.vision.answers = ["A green power LED, steady."]
        self.say_it("what's that LED saying")
        self.assertEqual(seen, [])

    def test_broken_explain_hook_never_breaks_the_answer(self):
        def boom(t):
            raise RuntimeError("x")
        mh.configure(explain_error=boom)
        self.vision.answers = ["A red error LED."]
        self.say_it("what is that LED saying")
        self.assertEqual(self.said[-1], "A red error LED.")


class Starting(MakerCase):
    def test_help_me_cook_asks_the_local_model_for_steps(self):
        asked = []
        mh.configure(step_provider=lambda p: asked.append(p) or "1. Boil water\n2. Add pasta\n3. Drain")
        handled, done = self.say_it("help me cook pasta")
        self.assertTrue(handled and done == [True])
        self.assertIn("pasta", asked[0])
        s = STORE.get()
        self.assertEqual((s.kind, s.title, s.total), ("cook", "pasta", 3))
        self.assertEqual(self.cards[-1]["icon"], "skillet")
        self.assertIn("Step 1 of 3: Boil water", self.said[-1])
        self.assertEqual((self.factory_calls, self.pb.leases), (0, 0))   # starting a session never opens the camera

    def test_pasted_recipe_is_used_as_is(self):
        mh.configure(step_provider=lambda p: self.fail("the model should not be asked"))
        self.say_it("help me cook dal:\n1. Wash the lentils\n2. Boil for 20 minutes\n3. Temper with cumin")
        s = STORE.get()
        self.assertEqual((s.title, s.steps), ("dal", ["Wash the lentils", "Boil for 20 minutes", "Temper with cumin"]))

    def test_named_recipe_file(self):
        p = os.path.join(self.tmp, "dal.txt")
        with open(p, "w") as f:
            f.write("1. Wash\n2. Boil\n")
        mh.configure(step_provider=lambda p: self.fail("the model should not be asked"))
        self.say_it(f"help me cook dal from {p}")
        self.assertEqual(STORE.get().steps, ["Wash", "Boil"])

    def test_walk_me_through_is_a_build_session_unless_it_is_food(self):
        mh.configure(step_provider=lambda p: "1. Unscrew the cover\n2. Swap the fan")
        self.say_it("walk me through replacing the fan")
        self.assertEqual((STORE.get().kind, self.cards[-1]["icon"]), ("build", "build"))
        mh.configure(step_provider=lambda p: "1. Mix\n2. Bake")
        self.say_it("walk me through baking bread")
        self.assertEqual(STORE.get().kind, "cook")

    def test_start_a_build_session_has_no_steps_but_answers_hardware_questions(self):
        self.say_it("start a build session")
        s = STORE.get()
        self.assertEqual((s.kind, s.total), ("build", 0))
        self.assertEqual(self.cards[-1]["title"], "Build session")
        self.say_it("what is this connector")
        self.assertEqual(self.pb.leases, 1)

    def test_provider_failure_says_so_and_starts_nothing(self):
        def down(p):
            raise RuntimeError("down")
        mh.configure(step_provider=down)
        handled, done = self.say_it("help me cook pasta")
        self.assertEqual(done, [False])
        self.assertIsNone(STORE.get())
        self.assertIn("Paste the recipe", self.said[-1])

    def test_one_step_answer_is_not_a_session(self):
        mh.configure(step_provider=lambda p: "Just boil it")
        self.say_it("help me cook pasta")
        self.assertIsNone(STORE.get())

    def test_new_session_replaces_the_old(self):
        self.start()
        mh.configure(step_provider=lambda p: "1. A step\n2. B step")
        self.say_it("help me cook rice")
        self.assertEqual(STORE.get().title, "rice")


class Navigation(MakerCase):
    def test_next_repeat_end_through_the_router(self):
        self.start(steps=["Chop", "Fry", "Serve"])
        self.say_it("next step")
        self.assertEqual(self.said[-1], "Step 2 of 3: Fry")
        self.say_it("repeat that")
        self.assertEqual(self.said[-1], "Step 2 of 3: Fry")
        self.say_it("next step")
        self.say_it("next step")
        self.assertEqual(self.said[-1], "That was the last step. Say end session when you are done.")
        self.assertEqual(STORE.get().number, 3)
        self.assertTrue(self.say_it("end session")[0])
        self.assertIsNone(STORE.get())
        self.assertEqual(self.cards[-1], {"type": "cancelled", "id": "maker"})
        self.assertIn("Nothing was saved", self.said[-1])

    def test_ended_session_text_is_gone(self):
        s = self.start()
        self.say_it("end session")
        self.assertEqual((s.steps, s.title), ([], ""))
        self.assertFalse(self.say_it("repeat that")[0])

    def test_session_phrases_are_left_alone_without_a_session(self):
        for p in ("next step", "repeat that", "end session", "is this done"):
            self.assertIsNone(feat.match_phrase(p), p)
            self.assertFalse(router.route(p, sync=True), p)
        self.start()
        for p in ("next step", "repeat that", "end session", "is this done"):
            self.assertIsNotNone(feat.match_phrase(p), p)

    def test_phrases_are_left_alone_when_the_feature_is_off(self):
        consent.revoke("maker-helper")
        for p in ("help me cook pasta", "walk me through the code", "start a build session", "what is this connector",
                  "what's that LED saying", "is this the right screw"):
            self.assertIsNone(feat.match_phrase(p), p)
        self.assertEqual(self.pb.leases, 0)

    def test_the_listed_phrases_all_route_when_on(self):
        for p in ("help me cook pasta", "walk me through installing a fan", "start a build session", "is this the right screw",
                  "what is this connector", "what's that LED saying", "Nimbus, help me cook rice"):
            hit = feat.match_phrase(p)
            self.assertIsNotNone(hit, p)
            self.assertEqual(hit[0].id, "maker-helper")


class KillAndPrivacy(MakerCase):
    def test_kill_clears_the_session(self):
        s = self.start()
        self.assertIsNotNone(STORE.get())
        kill.trip("test")
        self.assertIsNone(STORE.get())
        self.assertEqual((s.steps, s.title), ([], ""))
        self.assertEqual(self.cards[-1], {"type": "cancelled", "id": "maker"})   # the card goes away too

    def test_no_check_after_kill(self):
        self.start()
        self.say_it("is this done")
        n = self.factory_calls
        kill.trip("test")
        self.assertFalse(router.route("is this done", sync=True))     # not even routed: there is no session
        for p in ("what is this connector", "what's that LED saying", "is this the right screw"):
            self.say_it(p)                                             # not routed either: the feature is gated by the kill switch
        self.assertEqual(self.pb.leases, 1)
        self.assertEqual(self.factory_calls, n)
        self.assertEqual(len(self.vision.calls), 1)
        with self.assertRaises(CameraError):
            self.b.lease("maker-helper", "x")

    def test_run_directly_after_kill_refuses_without_touching_the_camera(self):
        self.start()
        kill.trip("test")
        for p in ("is this done", "what is this connector"):
            res = mh.run(self.ctx(), p)
            self.assertFalse(res.ok)
        self.assertEqual((self.pb.leases, self.factory_calls, len(self.vision.calls)), (0, 0, 0))
        self.assertEqual(self.said[-1], "The camera is switched off.")

    def test_starting_a_session_while_killed_is_refused(self):
        kill.trip("test")
        mh.configure(step_provider=lambda p: self.fail("no model call while killed"))
        res = mh.run(self.ctx(), "help me cook pasta")
        self.assertFalse(res.ok)
        self.assertIsNone(STORE.get())

    def test_turning_the_feature_off_clears_the_session(self):
        s = self.start()
        consent.revoke("maker-helper")
        self.assertIsNone(STORE.get())
        self.assertEqual(s.steps, [])
        self.assertFalse(router.route("next step", sync=True))

    def test_other_features_consent_changes_do_not_clear_it(self):
        self.start()
        consent.grant("something-else")
        consent.revoke("something-else")
        self.assertIsNotNone(STORE.get())

    def test_forget_all_clears_the_session(self):
        self.start()
        consent.forget_all()
        self.assertIsNone(STORE.get())

    def test_the_session_is_never_written_to_disk(self):
        self.start(title="Secret family recipe", steps=["Add the secret spice", "Stir"])
        self.say_it("next step")
        self.say_it("is this done")
        for n in os.listdir(self.tmp):
            with open(os.path.join(self.tmp, n), errors="ignore") as f:
                self.assertNotIn("secret spice", f.read().lower())

    def test_off_by_default_and_registered_without_opening_a_camera(self):
        consent.revoke("maker-helper")
        self.assertFalse(consent.is_granted("maker-helper"))
        self.assertEqual(self.factory_calls, 0)
        self.assertEqual(mh.SPEC.id, "maker-helper")
        self.assertTrue(mh.SPEC.cloud_capable and mh.SPEC.needs_vision)


if __name__ == "__main__":
    unittest.main()
