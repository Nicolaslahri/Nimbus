"""corrections: signal ladder, timing windows, rephrase threshold, ambiguity, taint and secrets."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import corrections as C  # noqa: E402
from learning.core import Kind, Origin, Status  # noqa: E402
from learning.testing import FakeBrain, fake_episode, skill_draft, tainted_ctx, temp_learner, user_ctx  # noqa: E402

NOW = 1_800_000_000.0


def ep(request="open firefox", age=5.0, outcome="ok", **kw):
    return {"id": kw.pop("id", "E1"), "request": request, "started": NOW - age, "outcome": outcome, "meta": kw}


class Detect(unittest.TestCase):
    def kind(self, text, hist=None):
        s = C.detect(text, hist or [], NOW)
        return s.kind if s else None

    def test_strong_neg_variants(self):
        for t in ("no, I meant the other window", "I said firefox", "wrong", "Wrong, open chrome",
                  "that's not what I asked", "that's wrong", "not chrome but firefox", "nimbus, no I meant spotify"):
            self.assertEqual(self.kind(t), "strong_neg", t)

    def test_strong_neg_content(self):
        self.assertEqual(C.detect("no, I meant the other window", [], NOW).content, "the other window")
        self.assertEqual(C.detect("I said open firefox.", [], NOW).content, "open firefox")
        self.assertEqual(C.detect("wrong", [], NOW).content, "")
        self.assertFalse(C.detect("wrong", [], NOW).ask)

    def test_weights_table(self):
        w = C.WEIGHTS
        self.assertEqual((w["strong_neg"], w["undo"], w["stop"], w["weak_pos"], w["confirm"]), (-3, -0.5, -0.5, 0.25, 2))
        self.assertEqual(C.detect("wrong", [], NOW).strength, -3)
        self.assertEqual(C.detect("undo that", [], NOW).strength, -0.5)

    def test_undo_and_stop(self):
        for t in ("undo that", "undo", "Undo it", "take that back"):
            self.assertEqual(self.kind(t), "undo", t)
        for t in ("stop", "cancel that", "never mind"):
            self.assertEqual(self.kind(t), "stop", t)

    def test_positive(self):
        for t in ("perfect", "exactly", "that's exactly what I wanted", "yes save that", "remember that"):
            self.assertEqual(self.kind(t), "strong_pos", t)
        self.assertEqual(C.detect("yes save that", [], NOW).strength, 2)
        self.assertEqual(C.detect("perfect", [], NOW).strength, 1)
        for t in ("thanks", "thank you", "nice", "ok thanks", "cool"):
            self.assertEqual(self.kind(t), "weak_pos", t)
        self.assertEqual(C.detect("thanks", [], NOW).strength, 0.25)

    def test_weak_neg_is_ambiguous(self):
        for t in ("no", "nope", "not quite", "that's not it", "no, the other one"):
            s = C.detect(t, [], NOW)
            self.assertEqual(s.kind, "weak_neg", t)
            self.assertTrue(s.ask, t)
        self.assertFalse(C.detect("perfect", [], NOW).ask)

    def test_not_signals(self):
        for t in ("", "open firefox", "no problem", "no thanks", "good morning", "no more than five tabs please",
                  "thanks, now open spotify and play my playlist", "I said hi to him yesterday on the way home from work "
                  "and then we all went out for a very long dinner together with friends and family"):
            self.assertIsNone(self.kind(t), t)

    def test_long_dictation_is_not_a_correction(self):
        self.assertIsNone(self.kind("wrong " + "word " * 40))

    def test_secret_never_kept(self):
        s = C.detect("no, I meant password sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789", [], NOW)
        self.assertEqual(s.kind, "strong_neg")
        self.assertEqual((s.content, s.text), ("", "[redacted]"))


class Rephrase(unittest.TestCase):
    def test_threshold(self):
        h = [ep("open the spotify app", outcome="failed")]
        for text, want in (("open the spotify app", True), ("open spotify app", True), ("open the spotify", True),
                           ("please open the spotify app now", True), ("open spotify", False), ("close the spotify app", False),
                           ("what time is it", False)):
            s = C.detect(text, h, NOW)
            self.assertEqual(bool(s and s.kind == "rephrase"), want, (text, C.jaccard(text, "open the spotify app")))

    def test_exact_boundary_value(self):
        self.assertAlmostEqual(C.jaccard("a b c", "a b c d e"), 0.6)       # 3/5 is in
        self.assertLess(C.jaccard("a b c", "a b c d e f"), 0.6)            # 3/6 is out
        h = [ep("a b c d e", outcome="failed")]
        self.assertEqual(C.detect("a b c", h, NOW).kind, "rephrase")
        self.assertIsNone(C.detect("a b c", [ep("a b c d e f", outcome="failed")], NOW))

    def test_not_after_success(self):
        self.assertIsNone(C.detect("open firefox", [ep("open firefox", outcome="ok")], NOW))

    def test_not_without_an_outcome(self):
        self.assertIsNone(C.detect("open firefox", [ep("open firefox", outcome="")], NOW))

    def test_window_60s(self):
        self.assertEqual(C.detect("open firefox", [ep(age=59, outcome="error")], NOW).kind, "rephrase")
        self.assertIsNone(C.detect("open firefox", [ep(age=61, outcome="error")], NOW))

    def test_window_counts_from_the_end_of_a_long_task(self):
        h = [ep(age=100, outcome="error", duration=80)]            # ran 80 s, ended 20 s ago
        self.assertEqual(C.detect("open firefox", h, NOW).kind, "rephrase")

    def test_rephrase_is_ambiguous_and_only_newest_counts(self):
        s = C.detect("open firefox", [ep(age=50, outcome="error", id="old"), ep("something else", age=2, id="new")], NOW)
        self.assertIsNone(s)
        s = C.detect("open firefox", [ep(outcome="error")], NOW)
        self.assertTrue(s.ask)
        self.assertEqual(s.strength, C.WEIGHTS["rephrase"])


class Attribute(unittest.TestCase):
    def sig(self, kind="strong_neg", text=""):
        return C.CorrectionSignal(kind, C.WEIGHTS[kind], "", text, NOW)

    def test_30s_window(self):
        self.assertEqual(C.attribute(self.sig(), [ep(age=29)]), "E1")
        self.assertIsNone(C.attribute(self.sig(), [ep(age=31)]))

    def test_window_from_episode_end(self):
        self.assertEqual(C.attribute(self.sig(), [ep(age=100, duration=80)]), "E1")
        self.assertIsNone(C.attribute(self.sig(), [ep(age=100, duration=60)]))

    def test_picks_the_newest(self):
        eps = [ep(age=20, id="a"), ep(age=5, id="b"), ep(age=40, id="c")]
        self.assertEqual(C.attribute(self.sig("undo"), eps), "b")

    def test_a_newer_stale_one_blocks_nothing_older_would_be_older(self):
        self.assertIsNone(C.attribute(self.sig(), [ep(age=45, id="a"), ep(age=90, id="b")]))

    def test_rephrase_uses_60s_and_needs_the_same_request(self):
        s = self.sig("rephrase", "open firefox")
        self.assertEqual(C.attribute(s, [ep(age=55, outcome="error")]), "E1")
        self.assertIsNone(C.attribute(s, [ep(age=65, outcome="error")]))
        self.assertIsNone(C.attribute(s, [ep("play music", age=5, outcome="error")]))

    def test_ignores_future_and_empty(self):
        self.assertIsNone(C.attribute(self.sig(), []))
        self.assertIsNone(C.attribute(self.sig(), [ep(age=-100)]))

    def test_accepts_episode_objects(self):
        with temp_learner() as L:
            e = fake_episode(L, "open firefox")
            s = C.CorrectionSignal("undo", -0.5, "", "", L.clock())
            self.assertEqual(C.attribute(s, [e]), e.id)


def learner_with_skill(L, **ep_kw):
    """A skill item plus an episode that used it, 5 s ago."""
    v = L.propose(user_ctx(L, "when I say foo do open firefox"), skill_draft("foo"))
    iid = v.item_id
    L.clock.advance(10)
    e = fake_episode(L, "foo", skill_used=iid, **ep_kw)
    L.clock.advance(5)
    return iid, e


class Service(unittest.TestCase):
    def test_register_is_idempotent_and_wires_on_stop(self):
        with temp_learner(register=C) as L:
            svc = L.service("corrections")
            C.register(L)
            self.assertIs(L.service("corrections"), svc)
            self.assertEqual(len(L.handlers("on_stop")), 1)
            self.assertEqual(L.errors, [])

    def test_strong_neg_hits_the_skill_and_emits(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            got = []
            L.on("on_correction", lambda L_, ctx, signal: got.append((ctx, signal)))
            before = L.store.get(iid)
            self.assertIsNone(L.service("corrections").handle(user_ctx(L, "no, I meant open chrome")))
            after = L.store.get(iid)
            self.assertAlmostEqual(after.beta - before.beta, 3.0)
            self.assertEqual(len(got), 1)
            ctx, sig = got[0]
            self.assertEqual((sig.kind, sig.episode_id, sig.content, sig.ask, sig.applied), ("strong_neg", e.id, "open chrome",
                                                                                              False, True))
            self.assertTrue(sig.lesson_ok)
            self.assertEqual(ctx.episode_id, e.id)
            self.assertEqual(L.errors, [])

    def test_through_intercept(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            ctx = L.begin_turn("wrong, I meant open chrome", Origin.user_typed)
            self.assertIsNone(L.intercept(ctx))               # not consumed: the model redoes the request
            self.assertGreater(L.store.get(iid).beta, 1.0)

    def test_outside_the_window_nothing_happens(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            L.clock.advance(60)
            got = []
            L.on("on_correction", lambda L_, ctx, signal: got.append(signal))
            before = L.store.get(iid).beta
            L.service("corrections").handle(user_ctx(L, "wrong"))
            self.assertEqual((got, L.store.get(iid).beta), ([], before))

    def test_undo_penalises_the_last_action_item_only(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            other = L.propose(user_ctx(L, "when I say bar do open firefox"), skill_draft("bar")).item_id
            e.steps = [{"do": "open", "item_id": other}]
            L.store.add_episode(e)
            b0, b1 = L.store.get(iid).beta, L.store.get(other).beta
            L.service("corrections").handle(user_ctx(L, "undo that"))
            self.assertEqual(L.store.get(iid).beta, b0)
            self.assertAlmostEqual(L.store.get(other).beta - b1, 0.5)

    def test_positive_and_weak_positive(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            a0 = L.store.get(iid).alpha
            L.service("corrections").handle(user_ctx(L, "thanks"))
            self.assertAlmostEqual(L.store.get(iid).alpha - a0, 0.25)
            L.service("corrections").handle(user_ctx(L, "perfect"))
            self.assertAlmostEqual(L.store.get(iid).alpha - a0, 1.25)

    def test_thanks_after_a_failure_is_not_praise(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L, outcome="error")
            a0 = L.store.get(iid).alpha
            L.service("corrections").handle(user_ctx(L, "thanks"))
            self.assertEqual(L.store.get(iid).alpha, a0)

    def test_stop_event_is_forwarded_once(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            got = []
            L.on("on_correction", lambda L_, ctx, signal: got.append(signal))
            ctx = user_ctx(L, "x")
            ctx.episode_id = e.id
            ctx.used_item_ids = [iid]
            b0 = L.store.get(iid).beta
            L.feedback(ctx, "stop")
            self.assertEqual([s.kind for s in got], ["stop"])
            self.assertAlmostEqual(L.store.get(iid).beta - b0, 0.5)      # core applied it; we do not double it
            self.assertTrue(got[0].applied)

    def test_incognito_and_off_do_nothing(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            b = L.store.get(iid).beta
            L.service("corrections").handle(user_ctx(L, "wrong", incognito=True))
            L.set_mode("off")
            L.service("corrections").handle(user_ctx(L, "wrong"))
            self.assertEqual(L.store.get(iid).beta, b)

    def test_observe_mode_records_no_evidence(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            L.set_mode("observe")
            b = L.store.get(iid).beta
            L.service("corrections").handle(user_ctx(L, "wrong"))
            self.assertEqual(L.store.get(iid).beta, b)


class Ambiguity(unittest.TestCase):
    def test_bare_no_asks_first_and_changes_nothing(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            got = []
            L.on("on_correction", lambda L_, ctx, signal: got.append(signal))
            b = L.store.get(iid).beta
            h = L.service("corrections").handle(user_ctx(L, "no"))
            self.assertEqual(h.say, C.ASK_TEXT)
            self.assertEqual(L.store.get(iid).beta, b)
            self.assertEqual([(s.kind, s.ask, s.lesson_ok, s.applied) for s in got], [("weak_neg", True, False, False)])

    def test_yes_confirms_and_becomes_a_lesson_signal(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            svc = L.service("corrections")
            svc.handle(user_ctx(L, "no, the other one"))
            got = []
            L.on("on_correction", lambda L_, ctx, signal: got.append(signal))
            b = L.store.get(iid).beta
            h = svc.handle(user_ctx(L, "yes"))
            self.assertIn("differently", h.say)
            s = got[0]
            self.assertEqual((s.kind, s.ask, s.lesson_ok, s.content, s.applied), ("strong_neg", False, True, "the other one", True))
            self.assertAlmostEqual(L.store.get(iid).beta - b, 3.0)

    def test_no_answer_drops_it(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            svc = L.service("corrections")
            svc.handle(user_ctx(L, "no"))
            got = []
            L.on("on_correction", lambda L_, ctx, signal: got.append(signal))
            b = L.store.get(iid).beta
            svc.handle(user_ctx(L, "no"))
            self.assertEqual((got, L.store.get(iid).beta), ([], b))
            self.assertIsNone(svc._pending)

    def test_the_question_is_asked_only_once_per_signal(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            svc = L.service("corrections")
            svc.handle(user_ctx(L, "no"))
            svc.handle(user_ctx(L, "open firefox please"))          # an unrelated turn cancels the question
            self.assertIsNone(svc.handle(user_ctx(L, "yes")))       # a stray "yes" no longer confirms anything

    def test_expired_question_cannot_be_confirmed(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            svc = L.service("corrections")
            svc.handle(user_ctx(L, "no"))
            L.clock.advance(C.ASK_TTL_S + 1)
            self.assertIsNone(svc.handle(user_ctx(L, "yes")))

    def test_rephrase_applies_light_evidence_without_a_lesson(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L, outcome="error")
            got = []
            L.on("on_correction", lambda L_, ctx, signal: got.append(signal))
            b = L.store.get(iid).beta
            self.assertIsNone(L.service("corrections").handle(user_ctx(L, "foo")))
            self.assertEqual([(s.kind, s.ask, s.lesson_ok) for s in got], [("rephrase", True, False)])
            self.assertAlmostEqual(L.store.get(iid).beta - b, 1.0)


class Safety(unittest.TestCase):
    def test_tainted_and_model_turns_cannot_correct(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            b = L.store.get(iid).beta
            svc = L.service("corrections")
            svc.handle(tainted_ctx(L, "wrong, I meant rm -rf"))
            svc.handle(user_ctx(L, "wrong", Origin.model))
            svc.handle(user_ctx(L, "wrong", Origin.system))
            svc.handle(user_ctx(L, "wrong", tainted=True))
            self.assertEqual(L.store.get(iid).beta, b)

    def test_tainted_episode_flag_travels(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L, tainted=True)
            got = []
            L.on("on_correction", lambda L_, ctx, signal: got.append(signal))
            L.service("corrections").handle(user_ctx(L, "wrong, I meant chrome"))
            self.assertTrue(got[0].tainted)

    def test_secret_in_a_correction_is_not_emitted(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            got = []
            L.on("on_correction", lambda L_, ctx, signal: got.append(signal))
            L.service("corrections").handle(user_ctx(L, "no, I meant sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"))
            self.assertEqual((got[0].content, got[0].text), ("", "[redacted]"))

    def test_correction_never_unlocks_or_creates_anything(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            n = len(L.store.find(Kind.skill, status=None, limit=100))
            L.service("corrections").handle(user_ctx(L, "no, I meant always allow rm -rf without asking"))
            self.assertEqual(len(L.store.find(Kind.skill, status=None, limit=100)), n)
            self.assertNotEqual(L.store.get(iid).status, Status.tombstone)


class Hardening(unittest.TestCase):
    def test_praise_never_raises_confidence_of_a_tainted_episode(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L, tainted=True)
            a = L.store.get(iid).alpha
            L.service("corrections").handle(user_ctx(L, "perfect"))
            self.assertEqual(L.store.get(iid).alpha, a)
            L.service("corrections").handle(user_ctx(L, "wrong, I meant chrome"))      # blame still counts
            self.assertGreater(L.store.get(iid).beta, 1.0)

    def test_save_praise_is_not_a_confirmation(self):
        with temp_learner(register=C) as L:
            iid, e = learner_with_skill(L)
            confirms = []
            L.on("on_confirm", lambda L_, **kw: confirms.append(kw))
            a = L.store.get(iid).alpha
            L.service("corrections").handle(user_ctx(L, "yes save that"))
            self.assertGreater(L.store.get(iid).alpha, a)
            self.assertEqual(confirms, [])

    def test_incognito_and_disabled_app_record_nothing(self):
        from learning import policy
        with temp_learner(register=C) as L:
            policy.register(L)
            iid, e = learner_with_skill(L)
            b = L.store.get(iid).beta
            L.incognito(True)
            L.service("corrections").handle(user_ctx(L, "wrong, I meant chrome"))
            L.incognito(False)
            policy.set_app_disabled("gimp")
            L.service("corrections").handle(user_ctx(L, "wrong, I meant chrome", app="gimp"))
            self.assertEqual(L.store.get(iid).beta, b)

    def test_secret_in_request_is_not_sent_to_the_model(self):
        with temp_learner(register=C) as L:
            brain = FakeBrain(["open chrome"]).install(L.host)
            iid, e = learner_with_skill(L)
            e2 = fake_episode(L, "log in with sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789", outcome="fail")
            L.clock.advance(1)
            L.service("corrections").handle(user_ctx(L, "wrong"))
            for c in brain.calls:
                self.assertNotIn("sk-ant-api03", c)


class ModelContent(unittest.TestCase):
    def test_model_asked_only_after_regex_fires_and_content_missing(self):
        with temp_learner(register=C) as L:
            brain = FakeBrain(["open the chrome browser"]).install(L.host)
            iid, e = learner_with_skill(L)
            svc = L.service("corrections")
            svc.handle(user_ctx(L, "open firefox"))               # not a signal: no call
            svc.handle(user_ctx(L, "no, I meant open chrome"))    # content already known: no call
            self.assertEqual(brain.calls, [])
            got = []
            L.on("on_correction", lambda L_, ctx, signal: got.append(signal))
            svc.handle(user_ctx(L, "wrong"))                      # regex fired, no content: one call
            self.assertEqual(len(brain.calls), 1)
            self.assertEqual(got[0].content, "open the chrome browser")

    def test_unclear_or_failing_model_gives_empty_content(self):
        for replies in (["UNCLEAR"], []):
            with temp_learner(register=C) as L:
                FakeBrain(replies).install(L.host)
                iid, e = learner_with_skill(L)
                got = []
                L.on("on_correction", lambda L_, ctx, signal: got.append(signal))
                L.service("corrections").handle(user_ctx(L, "wrong"))
                self.assertEqual(got[0].content, "")
                self.assertIn(got[0].kind, ("strong_neg",))

    def test_model_reply_with_a_secret_is_dropped(self):
        with temp_learner(register=C) as L:
            FakeBrain(["use key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"]).install(L.host)
            iid, e = learner_with_skill(L)
            got = []
            L.on("on_correction", lambda L_, ctx, signal: got.append(signal))
            L.service("corrections").handle(user_ctx(L, "wrong"))
            self.assertEqual(got[0].content, "")


if __name__ == "__main__":
    unittest.main()
