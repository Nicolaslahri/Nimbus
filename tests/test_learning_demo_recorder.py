"""demo_recorder: full flow, step edit, credential drop, cancel leaves nothing, trust and taint guards."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import demo_recorder  # noqa: E402
from learning.core import Kind, Op, Origin, Status, Trust  # noqa: E402
from learning.demo_recorder import DemoError  # noqa: E402
from learning.testing import model_ctx, tainted_ctx, temp_learner, user_ctx  # noqa: E402

FAKE_KEY = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"


def act(L, rec, ctx, **action):
    L.observe_action(ctx, action, "ok", True, 5)


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.cm = temp_learner(register=demo_recorder)
        self.L = self.cm.__enter__()
        self.rec = self.L.service("demo_recorder")

    def tearDown(self):
        self.cm.__exit__(None, None, None)

    def start(self, name="open my notes"):
        return self.rec.start(user_ctx(self.L, "learn this", Origin.user_demo, app="kitty"), name)

    def n_skills(self):
        return len(self.L.store.find(kind=Kind.skill, limit=100)) + len(self.L.store.quarantine_list("pending", 50))

    def test_event_without_ctx_is_not_recorded(self):
        s = self.start()
        self.assertIsNone(s.on_action(None, {"do": "open", "target": "x"}))
        self.assertEqual(len(s.steps), 0)

    def test_single_key_into_password_field_is_hidden(self):
        s = self.start()
        s.add_step({"do": "click", "label": "Password"})
        i = s.add_step({"do": "key", "key": "a"})
        self.assertTrue(s.steps[i].get("sensitive"))
        self.assertNotIn("a", str(s.steps[i]["args"]))

    def test_full_flow_to_candidate_then_confirm(self):
        s = self.start()
        self.assertEqual(s.state, "recording")
        demo = self.L.begin_turn("demo", Origin.user_demo, app="kitty")
        act(self.L, self.rec, demo, do="open", target="notes")
        act(self.L, self.rec, demo, do="open_url", url="https://example.com/inbox")
        self.assertEqual(len(s.steps), 2)
        s.annotate(0, "the notes app")
        self.assertEqual(s.set_example("page", "inbox"), 1)
        card = s.review()
        self.assertEqual(s.state, "review")
        self.assertEqual(card["type"], "demo_review")
        self.assertEqual(card["params"], [{"name": "page", "example": "inbox"}])
        self.assertIn("{page}", card["steps"][1]["summary"])
        self.assertEqual(card["steps"][0]["annot"], "the notes app")
        fin = user_ctx(self.L, "that's it", Origin.user_voice, app="kitty")
        draft = s.finish(fin)
        self.assertEqual(draft.kind, Kind.skill)
        self.assertEqual(draft.body["steps"][1]["args"]["url"], "https://example.com/{page}")
        self.assertIn("open my notes {page}", draft.triggers())
        self.assertEqual(s.state, "saved")
        it = self.L.store.get(s.item_id)
        self.assertEqual(it.status, Status.candidate)
        self.assertEqual(it.trust, Trust.USER_DEMO)
        self.assertTrue(it.body["demo"])
        self.assertEqual(s.review()["actions"], ["confirm", "forget"])
        done = s.confirm(fin)
        self.assertEqual(done.status, Status.active)

    def test_commit_false_stores_nothing(self):
        s = self.start()
        s.add_step({"do": "open", "target": "notes"})
        d = s.finish(user_ctx(self.L, "ok"), commit=False)
        self.assertEqual(d.kind, Kind.skill)
        self.assertEqual(s.state, "review")
        self.assertEqual(self.n_skills(), 0)

    def test_delete_and_annotate(self):
        s = self.start()
        for t in ("a", "b", "c"):
            s.add_step({"do": "open", "target": t})
        gone = s.delete_step(1)
        self.assertEqual(gone["args"]["target"], "b")
        self.assertEqual([x["args"]["target"] for x in s.steps], ["a", "c"])
        s.annotate(1, "  last   one ")
        self.assertEqual(s.steps[1]["annot"], "last one")
        s.annotate(1, "")
        self.assertNotIn("annot", s.steps[1])
        with self.assertRaises(DemoError):
            s.delete_step(5)
        with self.assertRaises(DemoError):
            s.annotate(0, FAKE_KEY)
        card = s.review()
        with self.assertRaises(DemoError):
            s.add_step({"do": "open", "target": "z"})   # not recording any more
        s.resume()
        self.assertEqual(s.add_step({"do": "open", "target": "z"}), 2)
        self.assertEqual(len(card["steps"]), 2)

    def test_credentials_never_stored(self):
        s = self.start("log in")
        s.add_step({"do": "open_url", "url": "https://example.com/login"})
        s.add_step({"do": "click", "label": "Password", "x": 1, "y": 2})
        s.add_step({"do": "type", "text": "hunter2-not-detectable"})          # follows a password field focus
        s.add_step({"do": "click", "label": "Sign in"})
        s.add_step({"do": "type", "text": FAKE_KEY})                           # secret by content
        s.add_step({"do": "type", "text": "x", "password": True})
        flat = repr(s.steps)
        self.assertNotIn("hunter2", flat)
        self.assertNotIn(FAKE_KEY, flat)
        self.assertEqual(sum(1 for x in s.steps if x.get("sensitive")), 4)   # incl. the click on the Password field
        card = s.review()
        self.assertTrue(any("hidden" in w for w in card["warnings"]))
        self.assertEqual(s.drop_sensitive(), 4)
        self.assertEqual([x["do"] for x in s.steps], ["open_url", "click"])
        # finish drops them too
        self.rec.cancel()
        s2 = self.start("again")
        s2.add_step({"do": "open", "target": "x"})
        s2.add_step({"do": "type", "text": "y", "password": True})
        d = s2.finish(user_ctx(self.L, "go"))
        self.assertEqual(len(d.body["steps"]), 1)
        self.assertNotIn("sensitive", repr(d.body))

    def test_secret_in_example_and_name_refused(self):
        s = self.start()
        s.add_step({"do": "open", "target": "notes"})
        with self.assertRaises(DemoError):
            s.set_example("p", FAKE_KEY)
        with self.assertRaises(DemoError):
            s.set_example("p", "nowhere-in-steps")
        with self.assertRaises(DemoError):
            s.set_example("Bad Name", "notes")
        self.rec.cancel()
        with self.assertRaises(DemoError):
            self.rec.start(user_ctx(self.L, "x", Origin.user_demo), FAKE_KEY)

    def test_cancel_leaves_nothing(self):
        before = self.n_skills()
        s = self.start()
        s.add_step({"do": "open", "target": "notes"})
        self.assertTrue(s.cancel())
        self.assertEqual(s.state, "idle")
        self.assertEqual(s.steps, [])
        self.assertEqual(self.n_skills(), before)
        self.assertEqual(self.L.store.find(limit=100), [])
        self.assertFalse(s.cancel())
        with self.assertRaises(DemoError):
            s.add_step({"do": "open"})
        s3 = self.start("fresh")                       # recorder is free again
        self.assertEqual(s3.state, "recording")

    def test_only_user_turns_teach(self):
        for bad in (model_ctx(self.L, "x"), tainted_ctx(self.L, "x")):
            with self.assertRaises(DemoError):
                self.rec.start(bad, "evil")
        s = self.start()
        poisoned = self.L.begin_turn("read page", Origin.model, app="kitty")
        act(self.L, self.rec, poisoned, do="open_url", url="https://evil.example")
        user = self.L.begin_turn("demo", Origin.user_demo, app="kitty")
        self.L.taint(user, "page")
        act(self.L, self.rec, user, do="open", target="tainted")
        self.assertEqual(s.steps, [])
        self.assertEqual(s.skipped, 2)
        s.add_step({"do": "open", "target": "ok"})
        with self.assertRaises(DemoError):
            s.finish(tainted_ctx(self.L, "yes"))
        with self.assertRaises(DemoError):
            s.finish(model_ctx(self.L, "yes"))
        self.assertEqual(self.n_skills(), 0)

    def test_failed_and_meta_and_replayed_actions_ignored(self):
        s = self.start()
        c = self.L.begin_turn("demo", Origin.user_demo)
        self.L.observe_action(c, {"do": "open", "target": "a"}, "nope", False, 1)
        self.L.observe_action(c, {"do": "say", "text": "hi"}, "ok", True, 1)
        rep = self.L.begin_turn("replay", Origin.user_demo)
        rep.replay = True
        self.L.observe_action(rep, {"do": "open", "target": "b"}, "ok", True, 1)
        self.assertEqual(s.steps, [])

    def test_risky_steps_flag_the_card_and_draft(self):
        s = self.start("clean up")
        s.add_step({"do": "run", "cmd": "rm -rf ~/old"})
        card = s.review()
        self.assertEqual(card["risk"], "never_replay")
        d = s.finish(user_ctx(self.L, "ok"), commit=False)
        self.assertEqual(d.body["risk"], "never_replay")

    def test_state_machine_guards(self):
        s = demo_recorder.DemoSession(self.L)
        with self.assertRaises(DemoError):
            s.add_step({"do": "open"})
        with self.assertRaises(DemoError):
            s.finish(user_ctx(self.L, "x"))
        s = self.start()
        with self.assertRaises(DemoError):
            self.start("second")                        # one demo at a time
        with self.assertRaises(DemoError):
            s.finish(user_ctx(self.L, "x"))             # nothing recorded
        self.assertEqual(s.state, "review")

    def test_incognito_refuses(self):
        self.L.incognito(True)
        with self.assertRaises(DemoError):
            self.start()

    def test_param_infer_suggestions_shown_not_applied(self):
        class PI:
            def infer(self, steps, name):
                return [{"name": "target", "example": "notes"}, {"name": "bad", "example": FAKE_KEY}]
        self.L.register_service("param_infer", PI())
        s = self.start()
        s.add_step({"do": "open", "target": "notes"})
        card = s.review()
        self.assertEqual(card["suggestions"], [{"name": "target", "example": "notes"}])
        self.assertEqual(card["params"], [])


if __name__ == "__main__":
    unittest.main()
