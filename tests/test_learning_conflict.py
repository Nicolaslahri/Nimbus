import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from learning import conflict as C
from learning.core import Draft, Item, Kind, Op, Origin, Status, Trust
from learning.testing import model_ctx, skill_draft, temp_learner, user_ctx


def item(text, kind=Kind.fact, trigger="", body=None, trust=Trust.USER_VOICE, status=Status.active, scope="global", id=None,
         **kw):
    return Item(id=id or "I" + str(abs(hash((text, trigger, str(body)))))[:8], kind=kind, scope=scope, text=text,
                trigger_norm=trigger, body=body or {}, trust=trust, status=status, created=100.0, **kw)


def fact(text, body=None, scope="global"):
    return Draft(Kind.fact, text, "", body or {}, scope, "test")


def steps(do, **args):
    return {"steps": [{"do": do, "args": args}]}


class Duplicates(unittest.TestCase):
    def test_no_neighbours_adds(self):
        self.assertEqual(C.resolve(fact("I like tea"), [], trust=Trust.USER_VOICE).op, Op.ADD)

    def test_identical_normalised_text_is_noop(self):
        old = item("I like tea")
        v = C.resolve(fact("hey nimbus, I like tea!"), [old], trust=Trust.USER_VOICE)
        self.assertEqual((v.op, v.item_id), (Op.NOOP, old.id))

    def test_same_trigger_same_action_is_noop_even_with_other_wording(self):
        old = item("browser opens firefox", Kind.skill, "browser", steps("open", target="firefox"))
        d = skill_draft("Browser", steps("open", target="firefox")["steps"], text="say browser, get firefox")
        v = C.resolve(d, [old], trust=Trust.USER_VOICE)
        self.assertEqual((v.op, v.item_id), (Op.NOOP, old.id))

    def test_slot_names_do_not_matter(self):
        old = item("open it", Kind.skill, "open {app}", steps("open", target="{app}"))
        d = skill_draft("open {target}", steps("open", target="{app}")["steps"], text="launch things")
        self.assertEqual(C.resolve(d, [old], trust=Trust.USER_VOICE).op, Op.NOOP)

    def test_other_scope_and_dead_items_ignored(self):
        same = "I like tea"
        for it in (item(same, scope="app:firefox"), item(same, status=Status.tombstone), item(same, status=Status.archived),
                   item(same, status=Status.disabled), item(same, valid_to=5.0), item(same, superseded_by="X"),
                   item(same, kind=Kind.note)):
            self.assertEqual(C.resolve(fact(same), [it], trust=Trust.USER_VOICE).op, Op.ADD, it)


class Refinement(unittest.TestCase):
    def test_same_trigger_new_param_updates(self):
        old = item("browser opens firefox", Kind.skill, "browser", steps("open", target="firefox"))
        d = skill_draft("browser", steps("open", target="firefox", private=True)["steps"], text="browser, private")
        v = C.resolve(d, [old], trust=Trust.USER_VOICE)
        self.assertEqual((v.op, v.item_id), (Op.UPDATE, old.id))

    def test_lower_trust_refinement_of_user_skill_is_quarantined(self):
        old = item("browser opens firefox", Kind.skill, "browser", steps("open", target="firefox"))
        d = skill_draft("browser", steps("open", target="chrome")["steps"], text="browser opens chrome")
        v = C.resolve(d, [old], trust=Trust.MODEL_OBS)
        self.assertEqual((v.op, v.item_id), (Op.QUARANTINE, old.id))

    def test_near_duplicate_fact_newer_wins_or_noop_if_lower_trust(self):
        old = item("my favourite editor for writing code is neovim")
        d = fact("my favourite editor for writing code is neovim these days")
        self.assertEqual(C.resolve(d, [old], trust=Trust.USER_VOICE).op, Op.UPDATE)
        self.assertEqual(C.resolve(d, [old], trust=Trust.MODEL_OBS).op, Op.NOOP)

    def test_different_triggers_never_merge_on_similar_text(self):
        old = item("when I say browser open firefox", Kind.skill, "browser", steps("open", target="firefox"))
        d = skill_draft("browse", steps("open", target="firefox")["steps"], text="when I say browse open firefox")
        self.assertEqual(C.resolve(d, [old], trust=Trust.USER_VOICE).op, Op.ADD)


class Contradiction(unittest.TestCase):
    def test_same_trigger_different_action_equal_trust_newer_supersedes(self):
        old = item("browser opens firefox", Kind.skill, "browser", steps("open", target="firefox"))
        d = skill_draft("browser", steps("shell", cmd="chromium")["steps"], text="browser runs chromium")
        v = C.resolve(d, [old], trust=Trust.USER_VOICE)
        self.assertEqual((v.op, v.item_id), (Op.SUPERSEDE, old.id))

    def test_same_attribute_different_value(self):
        old = item("my editor is vim")
        v = C.resolve(fact("my editor is code"), [old], trust=Trust.USER_VOICE)
        self.assertEqual((v.op, v.item_id), (Op.SUPERSEDE, old.id))

    def test_attribute_from_body(self):
        old = item("my timezone setting", body={"attr": "timezone", "value": "UTC"})
        v = C.resolve(fact("timezone preference", {"attr": "timezone", "value": "IST"}), [old], trust=Trust.USER_VOICE)
        self.assertEqual(v.op, Op.SUPERSEDE)

    def test_negation_contradicts(self):
        old = item("I like my tea with sugar")
        self.assertEqual(C.resolve(fact("I do not like my tea with sugar"), [old], trust=Trust.USER_VOICE).op, Op.SUPERSEDE)

    def test_celsius_fahrenheit(self):
        old = item("I prefer temperatures in Celsius")
        v = C.resolve(fact("I prefer temperatures in Fahrenheit"), [old], trust=Trust.USER_VOICE)
        self.assertEqual((v.op, v.item_id), (Op.SUPERSEDE, old.id))
        self.assertIn("exclusive", v.reason)
        # the same preference in a different unit-free context is not a conflict
        self.assertEqual(C.resolve(fact("I like my coffee strong"), [old], trust=Trust.USER_VOICE).op, Op.ADD)
        # a model draft cannot flip a user's unit
        v = C.resolve(fact("I prefer temperatures in Fahrenheit"), [old], trust=Trust.MODEL_OBS)
        self.assertEqual((v.op, v.item_id), (Op.QUARANTINE, old.id))

    def test_unrelated_facts_add(self):
        self.assertEqual(C.resolve(fact("my cat is called Momo"), [item("my editor is vim")], trust=Trust.USER_VOICE).op, Op.ADD)


class TrustOrdering(unittest.TestCase):
    def test_supersede_only_when_trust_at_least_equal(self):
        for old_t in Trust:
            for new_t in Trust:
                old = item("my editor is vim", trust=old_t)
                v = C.resolve(fact("my editor is code"), [old], trust=new_t)
                want = Op.SUPERSEDE if new_t >= old_t else Op.QUARANTINE
                self.assertEqual(v.op, want, (old_t, new_t))
                self.assertEqual(v.item_id, old.id)

    def test_pinned_yields_only_to_voice(self):
        old = item("my editor is vim", trust=Trust.USER_CONFIRMED, pinned=True)
        self.assertEqual(C.resolve(fact("my editor is code"), [old], trust=Trust.USER_DEMO).op, Op.QUARANTINE)
        self.assertEqual(C.resolve(fact("my editor is code"), [old], trust=Trust.USER_VOICE).op, Op.SUPERSEDE)

    def test_one_blocker_blocks_everything(self):
        low = item("my editor is vim", trust=Trust.MODEL_OBS, id="LOW")
        high = item("my editor is emacs", trust=Trust.USER_VOICE, id="HIGH")
        v = C.resolve(fact("my editor is code"), [low, high], trust=Trust.USER_CONFIRMED)
        self.assertEqual((v.op, v.item_id), (Op.QUARANTINE, "HIGH"))

    def test_ctx_form_derives_trust_from_origin(self):
        with temp_learner() as L:
            old = item("my editor is vim", trust=Trust.USER_VOICE)
            self.assertEqual(C.resolve(user_ctx(L, "x"), fact("my editor is code"), [old]).op, Op.SUPERSEDE)
            self.assertEqual(C.resolve(model_ctx(L, "x"), fact("my editor is code"), [old]).op, Op.QUARANTINE)


class GreyZone(unittest.TestCase):
    OLD = "the weekly report goes to the finance team every friday"
    NEW = "weekly report for the sales team on monday"   # overlap in [0.4, 0.7), no structural conflict

    def test_overlap_is_in_the_grey_zone(self):
        o = C.overlap(self.NEW, self.OLD)
        self.assertTrue(C.GREY_LOW <= o < C.GREY_HIGH, o)

    def test_no_judge_adds(self):
        self.assertEqual(C.resolve(fact(self.NEW), [item(self.OLD, trust=Trust.MODEL_OBS)], trust=Trust.MODEL_OBS).op, Op.ADD)

    def test_judge_noop_and_quarantine_honoured_once(self):
        old = item(self.OLD, trust=Trust.MODEL_OBS)
        for answer, op in (("NOOP", Op.NOOP), (Op.QUARANTINE, Op.QUARANTINE), ("noop", Op.NOOP)):
            calls = []
            v = C.resolve(fact(self.NEW), [old, item(self.OLD + " ok", trust=Trust.MODEL_OBS)], trust=Trust.MODEL_OBS,
                          judge=lambda d, i, a=answer: calls.append(i.id) or a)
            self.assertEqual(v.op, op)
            self.assertEqual(len(calls), 1)

    def test_judge_can_not_supersede_or_delete(self):
        old = item(self.OLD, trust=Trust.MODEL_OBS)
        for answer in ("SUPERSEDE", "UPDATE", "DELETE", "REJECT", "", None, 7):
            v = C.resolve(fact(self.NEW), [old], trust=Trust.MODEL_OBS, judge=lambda d, i, a=answer: a)
            self.assertEqual(v.op, Op.ADD, answer)

    def test_broken_judge_is_ignored(self):
        def boom(d, i):
            raise RuntimeError("model down")
        self.assertEqual(C.resolve(fact(self.NEW), [item(self.OLD, trust=Trust.MODEL_OBS)], trust=Trust.MODEL_OBS, judge=boom).op, Op.ADD)

    def test_t3_items_and_drafts_never_reach_the_judge(self):
        calls = []
        judge = lambda d, i: calls.append(1) or "NOOP"  # noqa: E731
        for old_t, new_t in ((Trust.USER_DEMO, Trust.MODEL_OBS), (Trust.USER_VOICE, Trust.MODEL_OBS),
                             (Trust.MODEL_OBS, Trust.USER_DEMO), (Trust.MODEL_OBS, Trust.USER_VOICE)):
            v = C.resolve(fact(self.NEW), [item(self.OLD, trust=old_t)], trust=new_t, judge=judge)
            self.assertEqual(v.op, Op.ADD, (old_t, new_t))
        self.assertEqual(calls, [])
        self.assertEqual(C.resolve(fact(self.NEW), [item(self.OLD, trust=Trust.MODEL_OBS, pinned=True)],
                                   trust=Trust.MODEL_OBS, judge=judge).op, Op.ADD)

    def test_judge_not_asked_outside_grey_zone(self):
        calls = []
        judge = lambda d, i: calls.append(1) or "NOOP"  # noqa: E731
        C.resolve(fact("buy some milk"), [item(self.OLD, trust=Trust.MODEL_OBS)], trust=Trust.MODEL_OBS, judge=judge)
        self.assertEqual(calls, [])


class Adapters(unittest.TestCase):
    def test_overlap_uses_memory_words_when_present(self):
        self.assertGreater(C.overlap("open the music player", "open the music app"), 0.5)
        self.assertEqual(C.overlap("", "anything"), 0.0)

    def test_missing_memory_falls_back(self):
        import sys
        saved = sys.modules.get("memory")
        sys.modules["memory"] = None            # makes `import memory` raise ImportError
        try:
            self.assertEqual(C.words("Open the Music player"), {"open", "the", "music", "player"})
        finally:
            if saved is None:
                sys.modules.pop("memory", None)
            else:
                sys.modules["memory"] = saved


class WithCore(unittest.TestCase):
    """End to end through Learner.propose: history is kept and a lower trust draft never supersedes."""

    def test_supersede_keeps_history_and_lower_trust_is_quarantined(self):
        with temp_learner(register=C) as L:
            v1 = L.propose(user_ctx(L, "my editor is vim"), Draft(Kind.fact, "my editor is vim", "", {}, "global", "teach"))
            self.assertEqual(v1.op, Op.ADD)
            L.clock.advance(60)
            v2 = L.propose(user_ctx(L, "my editor is code"), Draft(Kind.fact, "my editor is code", "", {}, "global", "teach"))
            self.assertEqual(v2.op, Op.SUPERSEDE)
            old = L.store.get(v1.item_id)
            self.assertEqual(old.status, Status.archived)
            self.assertIsNotNone(old.valid_to)
            self.assertIsNotNone(old.superseded_by)
            new = L.store.get(old.superseded_by)
            self.assertEqual(new.text, "my editor is code")
            v3 = L.propose(model_ctx(L, "my editor is emacs"), Draft(Kind.fact, "my editor is emacs", "", {}, "global", "model"))
            self.assertEqual(v3.op, Op.QUARANTINE)
            self.assertEqual(L.store.get(new.id).status, Status.active)
            self.assertEqual(len(L.store.quarantine_list()), 1)

    def test_service_registered_and_duplicate_reinforces(self):
        with temp_learner(register=C) as L:
            self.assertTrue(L.has_service("conflict"))
            d = Draft(Kind.fact, "I like tea", "", {}, "global", "teach")
            L.propose(user_ctx(L, "I like tea"), d)
            self.assertEqual(L.propose(user_ctx(L, "I like tea"), d).op, Op.NOOP)


if __name__ == "__main__":
    unittest.main()


class PinnedNearDuplicate(unittest.TestCase):
    def test_pinned_item_is_not_reworded_by_a_lower_voice(self):
        old = item("my favourite editor is neovim with plugins", trust=Trust.USER_DEMO, pinned=True)
        d = fact("my favourite editor is neovim with many plugins")
        v = C.resolve(d, [old], trust=Trust.USER_DEMO)
        self.assertEqual((v.op, v.item_id), (Op.NOOP, old.id))
        v = C.resolve(d, [old], trust=Trust.USER_VOICE)
        self.assertNotEqual(v.op, Op.NOOP)

    def test_missing_memory_module_is_looked_up_once(self):
        C._MEM_WORDS = False
        C.words("hello there")
        self.assertIsNot(C._MEM_WORDS, False)
