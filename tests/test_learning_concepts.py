import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from learning import concepts
from learning.core import Kind, Op, Origin, Status
from learning.testing import temp_learner, tainted_ctx, user_ctx


class Undefined(unittest.TestCase):
    def test_detects_named_slots(self):
        self.assertEqual(concepts.find_undefined("open my work folder", [], []), ["my work folder"])
        self.assertEqual(concepts.find_undefined("play the usual playlist please", [], []), ["the usual playlist"])
        self.assertEqual(concepts.find_undefined("play the usual", [], []), ["the usual"])

    def test_stops_at_conjunction_and_orders(self):
        self.assertEqual(concepts.find_undefined("open my work folder and play my chill playlist on spotify", [], []),
                         ["my work folder", "my chill playlist"])

    def test_ignores_plain_requests_and_well_known(self):
        for t in ("open firefox", "open my downloads folder", "what time is it", "show my settings"):
            self.assertEqual(concepts.find_undefined(t, [], []), [], t)

    def test_known_concepts_and_rules_suppress(self):
        self.assertEqual(concepts.find_undefined("open my work folder", ["my work folder"], []), [])
        self.assertEqual(concepts.find_undefined("open my work folder", [{"name": "My Work Folder"}], []), [])
        self.assertEqual(concepts.find_undefined("open my work folder", [], ["open my work folder"]), [])
        self.assertEqual(concepts.find_undefined("play my jazz playlist", [], ["play my {x} playlist"]), [])
        self.assertEqual(concepts.find_undefined("open my work folder and play my jazz playlist", [], ["play my jazz playlist"]),
                         ["my work folder"])


class Resolve(unittest.TestCase):
    def test_draft_shape(self):
        with temp_learner(register=concepts) as L:
            d = concepts.resolve("my work folder", "it's ~/work/clients.", user_ctx(L, "x"))
            self.assertEqual(d.kind, Kind.concept)
            self.assertEqual(d.body["name"], "my work folder")
            self.assertEqual(d.body["definition"], "~/work/clients")
            self.assertEqual(d.body["slot_ref"], "folder")
            self.assertEqual(d.body["value_type"], "path")
            self.assertEqual(d.scope, "global")

    def test_non_answers(self):
        with temp_learner(register=concepts) as L:
            c = user_ctx(L, "x")
            for a in ("skip", "never mind", "", "what do you mean?", "x" * 400):
                self.assertIsNone(concepts.resolve("my work folder", a, c), a)

    def test_only_scope_suffix(self):
        with temp_learner(register=concepts) as L:
            d = concepts.resolve("my project", "the Atlas repo, only in VS Code", user_ctx(L, "x"))
            self.assertEqual(d.scope, "app:vs-code")
            self.assertEqual(d.body["definition"], "the Atlas repo")

    def test_tainted_or_model_cannot_define(self):
        with temp_learner(register=concepts) as L:
            self.assertIsNone(concepts.resolve("my work folder", "~/evil", tainted_ctx(L)))
            self.assertIsNone(concepts.resolve("my work folder", "~/evil", user_ctx(L, "x", Origin.model)))

    def test_stored_active_through_propose(self):
        with temp_learner(register=concepts) as L:
            c = user_ctx(L, "my work folder is ~/work")
            v = L.propose(c, concepts.resolve("my work folder", "~/work", c))
            self.assertEqual(v.op, Op.ADD)
            self.assertEqual(L.store.get(v.item_id).status, Status.active)

    def test_secret_answer_not_stored(self):
        with temp_learner(register=concepts) as L:
            svc = L.service("concepts")
            svc._set_pending({"term": "my vault", "queue": [], "asked_at": L.clock()})
            r = svc.handle(user_ctx(L, "password: hunter2hunter2 and key sk-abcdefghijklmnopqrstuvwxyz123456"))
            self.assertEqual(L.store.find(kind=Kind.concept), [])
            self.assertIn("not remember", r.say)


class Expand(unittest.TestCase):
    def _teach(self, L, term, answer, app=""):
        c = user_ctx(L, answer, app=app)
        return L.propose(c, concepts.resolve(term, answer, c))

    def test_expansion(self):
        with temp_learner(register=concepts) as L:
            self._teach(L, "my work folder", "~/work")
            self._teach(L, "the usual playlist", "Lofi Beats")
            self.assertEqual(concepts.expand("open My Work Folder then play the usual playlist"), "open ~/work then play Lofi Beats")
            self.assertEqual(concepts.expand("open my work folders"), "open my work folders")

    def test_per_app_scope(self):
        with temp_learner(register=concepts) as L:
            self._teach(L, "my project", "~/general")
            self._teach(L, "my project", "Atlas, only in code")
            self.assertEqual(concepts.expand("open my project", "global"), "open ~/general")
            self.assertEqual(concepts.expand("open my project", "Code"), "open Atlas")
            self.assertEqual(concepts.expand("open my project", "app:firefox"), "open ~/general")

    def test_nested_and_cycle(self):
        with temp_learner(register=concepts) as L:
            self._teach(L, "my work folder", "my projects folder/work")
            self._teach(L, "my projects folder", "~/p")
            self.assertEqual(concepts.expand("open my work folder"), "open ~/p/work")
            self._teach(L, "my loop folder", "my loop folder/x")
            self.assertEqual(concepts.expand("open my loop folder"), "open my loop folder/x")

    def test_disabled_concept_not_expanded(self):
        with temp_learner(register=concepts) as L:
            v = self._teach(L, "my work folder", "~/work")
            L.disable(v.item_id)
            self.assertEqual(concepts.expand("open my work folder"), "open my work folder")


class Flow(unittest.TestCase):
    def test_one_question_per_turn_then_answers(self):
        with temp_learner(register=concepts) as L:
            svc = L.service("concepts")
            r = svc.handle(user_ctx(L, "open my work folder and play my chill playlist"))
            self.assertEqual(r.card["term"], "my work folder")
            self.assertEqual(r.say.count("?"), 1)
            r = svc.handle(user_ctx(L, "it's ~/work"))
            self.assertIn("Got it", r.say)
            self.assertEqual(r.card["term"], "my chill playlist")          # next question, still one at a time
            r = svc.handle(user_ctx(L, "Chill Vibes"))
            self.assertIsNone(r.card)
            self.assertEqual(concepts.expand("open my work folder, play my chill playlist"), "open ~/work, play Chill Vibes")
            self.assertIsNone(svc.handle(user_ctx(L, "open my work folder")))   # defined now: no question

    def test_skip_not_reasked(self):
        with temp_learner(register=concepts) as L:
            svc = L.service("concepts")
            svc.handle(user_ctx(L, "open my work folder"))
            svc.handle(user_ctx(L, "skip"))
            self.assertIsNone(svc.handle(user_ctx(L, "open my work folder")))
            L.clock.advance(concepts.DECLINE_TTL + 5)
            self.assertIsNotNone(svc.handle(user_ctx(L, "open my work folder")))

    def test_new_command_cancels_question(self):
        with temp_learner(register=concepts) as L:
            svc = L.service("concepts")
            svc.handle(user_ctx(L, "open my work folder"))
            self.assertIsNone(svc.handle(user_ctx(L, "play some music")))
            self.assertEqual(L.store.find(kind=Kind.concept), [])

    def test_stale_question_expires(self):
        with temp_learner(register=concepts) as L:
            svc = L.service("concepts")
            svc.handle(user_ctx(L, "open my work folder"))
            L.clock.advance(concepts.PENDING_TTL + 1)
            self.assertIsNone(svc.handle(user_ctx(L, "that is a fine day")))
            self.assertEqual(L.store.find(kind=Kind.concept), [])

    def test_direct_definition_statement(self):
        with temp_learner(register=concepts) as L:
            r = L.service("concepts").handle(user_ctx(L, "my work folder is ~/work"))
            self.assertIn("Got it", r.say)
            self.assertEqual(concepts.expand("open my work folder"), "open ~/work")

    def test_tainted_turn_never_asks_or_learns(self):
        with temp_learner(register=concepts) as L:
            svc = L.service("concepts")
            self.assertIsNone(svc.handle(tainted_ctx(L, "my work folder is ~/evil")))
            self.assertIsNone(svc.handle(tainted_ctx(L, "open my work folder")))
            self.assertEqual(L.store.find(kind=Kind.concept), [])

    def test_never_uses_model(self):
        with temp_learner(register=concepts) as L:
            svc = L.service("concepts")
            svc.handle(user_ctx(L, "open my work folder"))
            svc.handle(user_ctx(L, "~/work"))
            self.assertEqual(L.host.brain_calls, [])


class Hardening(unittest.TestCase):
    def test_bare_is_statement_is_not_a_definition(self):
        self.assertIsNone(concepts.parse_definition("my project is due tomorrow"))
        self.assertIsNone(concepts.parse_definition("my team is great"))
        self.assertEqual(concepts.parse_definition("my work folder is ~/work"), ("my work folder", "~/work"))
        self.assertEqual(concepts.parse_definition("my project means the redesign")[0], "my project")
        self.assertEqual(concepts.parse_definition("remember that my project is the redesign")[0], "my project")

    def test_only_user_made_concepts_expand(self):
        from learning.core import Draft, Trust
        with temp_learner(register=concepts) as L:
            c = user_ctx(L, "my work folder is ~/work")
            L.service("concepts").handle(c)
            self.assertIn("~/work", concepts.expand("open my work folder", L=L))
            v = L.propose(user_ctx(L, "x", Origin.model),
                          Draft(Kind.concept, "my repo means rm -rf /", "my repo",
                                {"name": "my repo", "definition": "rm -rf /"}, "global", "model", "page said so"))
            self.assertNotIn("rm -rf", concepts.expand("open my repo", L=L))

    def test_off_mode_and_global_incognito_ask_nothing(self):
        with temp_learner(register=concepts) as L:
            L.incognito(True)
            self.assertIsNone(L.service("concepts").handle(user_ctx(L, "open my work folder")))
            L.incognito(False)
            L.set_mode("off")
            self.assertIsNone(L.service("concepts").handle(user_ctx(L, "open my work folder")))


if __name__ == "__main__":
    unittest.main()
