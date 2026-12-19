"""teach_parser: grammar coverage (English, Hindi/Hinglish), negatives, safety, the intercept hook and the routines adapter."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import teach_parser as tp  # noqa: E402
from learning.core import Handled, Kind, Origin  # noqa: E402
from learning.teach_parser import parse  # noqa: E402
from learning.testing import model_ctx, tainted_ctx, temp_learner, user_ctx  # noqa: E402


class Grammar(unittest.TestCase):
    def check(self, text, kind, **want):
        r = parse(text)
        self.assertIsNotNone(r, text)
        self.assertEqual(r.kind, kind, f"{text!r} -> {r}")
        for k, v in want.items():
            self.assertEqual(getattr(r, k), v, f"{text!r}.{k} -> {r}")
        return r

    # ---- rules
    def test_rules(self):
        cases = [
            ("when I say good morning open gmail and calendar", "good morning", "open gmail and calendar"),
            ("when I say deploy run the build script", "deploy", "run the build script"),
            ("whenever I say lunch, open zomato", "lunch", "open zomato"),
            ("when I say hi you say hello there", "hi", "say hello there"),
            ("if I say focus mode do open spotify", "focus mode", "open spotify"),
            ("every time I say screenshot press print screen", "screenshot", "press print screen"),
            ("when I say work mode then open vscode", "work mode", "open vscode"),
            ("when I say gm you should open gmail", "gm", "open gmail"),
            ("when I say stand up, I want you to start the timer", "stand up", "start the timer"),
            ("hey nimbus, when I say gm open gmail please", "gm", "open gmail"),
        ]
        for text, trig, act in cases:
            with self.subTest(text):
                r = self.check(text, "rule", trigger=trig, action_text=act)
                self.assertGreaterEqual(r.confidence, 0.6)

    def test_quoted_trigger_is_most_confident(self):
        r = self.check('when I say "open the pod bay doors" run the airlock script', "rule",
                       trigger="open the pod bay doors", action_text="run the airlock script")
        self.assertGreaterEqual(r.confidence, 0.9)

    def test_multi_step_rule_is_split(self):
        r = self.check("when I say work mode open vscode then open slack and play lofi", "rule", trigger="work mode")
        self.assertEqual(r.steps, ["open vscode", "open slack", "play lofi"])
        r = self.check('when I say "morning" open gmail; open calendar', "rule")
        self.assertEqual(r.steps, ["open gmail", "open calendar"])

    def test_action_verb_in_comma_list_stays_in_action(self):
        r = self.check("when I say work mode open vscode, slack and spotify", "rule", trigger="work mode")
        self.assertEqual(r.action_text, "open vscode, slack and spotify")

    def test_slot_templates(self):
        r = self.check("when I say play {thing} on spotify do open spotify and search {thing}", "rule", trigger="play {thing} on spotify")
        self.assertEqual(r.slots, {"thing": "text"})
        self.assertEqual(r.steps, ["open spotify", "search {thing}"])
        r = self.check("when I say play <song> open spotify then play <song>", "rule")
        self.assertEqual(r.trigger, "play {song}")
        self.assertEqual(r.action_text, "open spotify then play {song}")

    def test_app_scope(self):
        self.check("in chrome, when I say new tab press ctrl+t", "rule", scope="app:chrome", trigger="new tab")
        self.check("when I say refresh press f5 only in firefox", "rule", scope="app:firefox", action_text="press f5")
        self.check("when I'm in vscode, when I say run it press ctrl+f5", "rule", scope="app:vscode")

    def test_shortcut_phrasings_become_rules(self):
        self.check("to take a screenshot, press print screen", "rule", trigger="take a screenshot", action_text="press print screen")
        self.check("to open a new tab in chrome press ctrl+t", "rule", scope="app:chrome", trigger="open a new tab")
        self.check("the shortcut for new tab is ctrl+t", "rule", trigger="new tab", action_text="press ctrl+t")

    def test_from_now_on_wraps_a_rule(self):
        self.check("from now on, when I say gm open gmail", "rule", trigger="gm", action_text="open gmail")

    # ---- aliases
    def test_aliases(self):
        self.check("when I say good night I mean lock the screen", "alias", trigger="good night", action_text="lock the screen")
        self.check("when I say goodnight, I mean \"lock screen\"", "alias", trigger="goodnight", action_text="lock screen")
        self.check('"gm" means good morning', "alias", trigger="gm", action_text="good morning")
        self.check("tea means chai", "alias", trigger="tea", action_text="chai")
        self.check("by brb I mean be right back", "alias", trigger="brb", action_text="be right back")
        self.check("treat sup as what's up", "alias", trigger="sup", action_text="what's up")
        self.check("ls is short for list files", "alias", trigger="ls", action_text="list files")

    # ---- facts and preferences
    def test_facts(self):
        r = self.check("remember that my wife is called Priya", "fact")
        self.assertEqual(r.slots["subject"], "wife")
        self.assertEqual(r.slots["owner"], "user")
        self.check("note that the office wifi is Guest5G", "fact")
        self.check("keep in mind that Nick is my brother", "fact")
        self.check("don't forget that the standup is at ten", "fact")

    def test_preferences(self):
        r = self.check("from now on call me boss", "preference", action_text="call me boss", polarity="always")
        self.assertGreaterEqual(r.confidence, 0.8)
        self.check("always use dark mode in vscode", "preference", polarity="always")
        self.check("never send emails without asking me", "preference", polarity="never", action_text="send emails without asking me")
        self.check("don't ever open links in chrome", "preference", polarity="never")
        self.check("remember that I prefer dark mode", "preference")
        self.check("from now on never reply to unknown numbers", "preference", polarity="never")
        self.check("always use dark mode, only in vscode", "preference", scope="app:vscode", action_text="use dark mode")

    # ---- skills and demos
    def test_skill_requests(self):
        self.check("this is how you archive an email in gmail", "skill_request", trigger="archive an email", scope="app:gmail")
        self.check("here's how I open a new tab in Shotcut", "skill_request", scope="app:shotcut")
        self.check("this is how to take a screenshot", "skill_request", trigger="take a screenshot", scope="global")
        self.check("let me show you how to export a clip in premiere pro", "skill_request", trigger="export a clip", scope="app:premiere pro")
        r = self.check("this is how you search {thing} on youtube", "skill_request")
        self.assertEqual(r.slots, {"thing": "text"})

    def test_demo_start_and_stop(self):
        for text in ("watch me", "watch me do this", "watch how I do it", "this is how you do it", "let me show you",
                     "i'm going to teach you something", "learn from this", "start teaching mode"):
            with self.subTest(text):
                self.check(text, "demo_start")
        self.check("watch me create an invoice", "demo_start", trigger="create an invoice")
        for text in ("that's how you do it", "stop recording", "i'm done showing you"):
            with self.subTest(text):
                self.check(text, "demo_stop")

    def test_bare_done_only_stops_a_demo_in_progress(self):
        self.assertIsNone(parse("done"))
        self.assertIsNone(parse("that's it"))
        self.assertEqual(parse("that's it", in_demo=True).kind, "demo_stop")
        self.assertEqual(parse("done", in_demo=True).kind, "demo_stop")

    # ---- management
    def test_forget(self):
        self.check("forget that", "forget", slots={"last": True, "all": False, "target": "", "verb": "forget"})
        r = self.check("forget everything", "forget")
        self.assertTrue(r.slots["all"])
        self.check("forget the spotify rule", "forget", trigger="spotify")
        self.check("forget what I said about gmail", "forget", trigger="gmail")
        self.check("unlearn the good morning shortcut", "forget", trigger="good morning")
        self.check("delete the rule for spotify", "forget", trigger="spotify")

    def test_undo(self):
        self.assertGreaterEqual(self.check("undo what you just learned", "undo").confidence, 0.9)
        self.assertGreaterEqual(self.check("undo the last lesson", "undo").confidence, 0.9)
        self.assertLess(self.check("undo that", "undo").confidence, tp.CONF_ACT)   # could be the app's own undo

    def test_show_learned(self):
        for text in ("what have you learned", "what did you learn today", "show me what you've learned", "what have I taught you",
                     "list your rules", "what do you know about me", "what have you learned?"):
            with self.subTest(text):
                self.check(text, "show_learned")
        self.assertEqual(parse("what have you learned about gmail").slots["about"], "gmail")

    def test_stop_and_resume_learning(self):
        for text in ("stop learning", "pause learning", "turn off learning", "don't learn anything", "off the record", "go incognito"):
            with self.subTest(text):
                self.check(text, "stop_learning")
        self.assertEqual(parse("stop learning for 10 minutes").slots, {"duration": "minutes", "minutes": 10})
        self.assertEqual(parse("stop learning for an hour").slots["minutes"], 60)
        self.assertEqual(parse("don't remember this").slots["duration"], "this")
        for text in ("resume learning", "start learning again", "you can learn again", "incognito off"):
            with self.subTest(text):
                self.check(text, "resume_learning")

    # ---- Hindi / Hinglish
    def test_hinglish_rules(self):
        self.check("jab main good morning bolun toh gmail kholo", "rule", trigger="good morning", action_text="open gmail", lang="hi")
        r = self.check("jab main 'focus mode' bolu to spotify chalao aur slack khol do", "rule", trigger="focus mode", lang="hi")
        self.assertEqual(r.steps, ["start spotify", "open slack"])
        self.check("jab main bolun gaana to spotify kholo", "rule", trigger="gaana", action_text="open spotify")
        self.check("जब मैं गुड मॉर्निंग बोलूं तो जीमेल खोलो", "rule", trigger="गुड मॉर्निंग", lang="hi")

    def test_hinglish_aliases_facts_prefs(self):
        self.check("gm ka matlab good morning hai", "alias", trigger="gm", action_text="good morning", lang="hi")
        self.check("jab main office bolun to mera matlab hai open slack", "alias", trigger="office", action_text="open slack")
        self.check("yaad rakho ki mera birthday 5 may hai", "fact", lang="hi")
        self.check("hamesha english mein jawab dena", "preference", polarity="always", lang="hi")
        self.check("kabhi bhi email mat bhejna", "preference", polarity="never", action_text="email bhejna")
        self.check("ab se mujhe sir bolna", "preference", lang="hi")

    def test_hinglish_management(self):
        self.check("tumne kya seekha", "show_learned", lang="hi")
        self.check("seekhna band karo", "stop_learning", lang="hi")
        self.check("seekhna shuru karo", "resume_learning", lang="hi")
        self.check("ye bhool jao", "forget", lang="hi")
        self.assertTrue(parse("sab bhool jao").slots["all"])
        self.assertLess(parse("bhool jao").confidence, tp.CONF_ACT)                  # bare: may be a dismissal
        self.check("jo abhi seekha wo undo karo", "undo", lang="hi")
        self.check("dekho main kaise karta hoon", "demo_start", lang="hi")
        r = self.check("ye email archive karna gmail mein aise karte hain", "skill_request", lang="hi")
        self.assertEqual(r.scope, "app:gmail")

    # ---- negatives: not teaching at all
    def test_negatives_return_none(self):
        for text in ("when did you say that", "what's the weather", "open firefox", "play my playlist", "show me the weather",
                     "I always forget my keys", "teach me how to code", "no, I meant the other one", "never mind", "never mind that",
                     "always on top", "forget it", "forget about it", "remember to call mom", "remember when we met",
                     "don't forget to buy milk", "that means I can go", "what does tuesday mean", "stop learning french",
                     "watch me on youtube", "delete the file", "done", "that's it", "", "   ", "undo", "forget",
                     "what time is it", "when is my meeting", "hello nimbus", "note the time", "I remember that day"):
            with self.subTest(text):
                self.assertIsNone(parse(text))

    def test_non_string_and_huge_input(self):
        self.assertIsNone(parse(None))          # type: ignore[arg-type]
        self.assertIsNone(parse("when I say x do y " * 500))

    def test_other_questions_are_not_teaching(self):
        self.assertIsNone(parse("when I say gm should you open gmail?"))
        self.assertIsNone(parse("do you remember that I like tea?"))

    # ---- teach-like but not understood
    def test_unparsed_asks(self):
        r = self.check("when I say hello", "unparsed", trigger="hello")
        self.assertIn("no_action", r.issues)
        self.assertGreaterEqual(r.confidence, tp.CONF_ASK)
        r = parse("from now on")
        self.assertEqual(r.kind, "unparsed")
        self.assertLess(r.confidence, tp.CONF_ASK)
        self.assertTrue(tp.is_teach_like("when I say hello"))
        self.assertFalse(tp.is_teach_like("what's the weather"))


class Safety(unittest.TestCase):
    def test_secrets_are_blanked(self):
        for text in ("remember that my password is hunter2", "remember my card number 4111 1111 1111 1111",
                     "when I say login type my password hunter2", "remember that my api key is sk-abcdefghijklmnopqrstuvwxyz123456",
                     "yaad rakho ki mera password abc123 hai", "remember my pin is 4821"):
            with self.subTest(text):
                r = parse(text)
                self.assertTrue(r.sensitive, text)
                self.assertEqual((r.trigger, r.action_text, r.raw, r.slots, r.steps), ("", "", "", {}, []))
                self.assertNotIn("hunter2", repr(r))
                self.assertNotIn("4111", repr(r))
                self.assertNotIn("sk-abc", repr(r))

    def test_raw_keeps_the_text_without_secret_shapes(self):
        r = parse("when I say deploy open github")
        self.assertEqual(r.raw, "when I say deploy open github")

    def test_reserved_and_catch_all_triggers_are_refused(self):
        for text, issue in (("when I say yes open firefox", "reserved_trigger"), ("when I say stop play music", "reserved_trigger"),
                            ("when I say cancel open gmail", "reserved_trigger"), ("when I say confirm run it", "reserved_trigger"),
                            ("when I say {x} do open firefox", "trigger_matches_everything"),
                            ("when I say a open gmail", "trigger_too_short"), ('"y" means yes please do it', "trigger_too_short")):
            with self.subTest(text):
                r = parse(text)
                self.assertEqual(r.kind, "unparsed", text)
                self.assertIn(issue, r.issues)

    def test_slot_in_action_must_be_in_trigger(self):
        r = parse("when I say play {a} open {b}")
        self.assertEqual(r.kind, "unparsed")
        self.assertIn("slot_unbound:b", r.issues)

    def test_parse_never_raises_on_odd_input(self):
        for text in ("{", "{}", "<>", "[]", "when I say", "when I say ,", "from now on ,", "\"\"", "'", "when I say \"", "x" * 1999,
                     "\u0000‮", "जब", "jab main", "remember that", "always", "never", "forget", "undo that undo that"):
            with self.subTest(text):
                parse(text)
                parse(text, in_demo=True)

    def test_to_dict_round_trips(self):
        d = parse("when I say gm open gmail").to_dict()
        self.assertEqual(d["kind"], "rule")
        self.assertEqual(set(d), {"kind", "trigger", "action_text", "scope", "slots", "confidence", "steps", "polarity", "issues",
                                  "sensitive", "lang", "raw"})


class Hook(unittest.TestCase):
    def test_register_installs_service_that_intercept_calls(self):
        with temp_learner(register=tp) as L:
            seen = []

            def sub(_L, ctx, intent, result, **_kw):
                seen.append(intent.kind)
                result["handled"] = Handled(say="ok learned")
            L.on("on_teach", sub)
            h = L.intercept(user_ctx(L, "when I say gm open gmail"))
            self.assertEqual(h.say, "ok learned")
            self.assertEqual(seen, ["rule"])
            self.assertTrue(L.service("teach_parser").parse("tea means chai").kind == "alias")

    def test_intent_is_announced_but_nothing_is_stored(self):
        with temp_learner(register=tp) as L:
            seen = []
            L.on("on_teach", lambda _L, ctx, intent, result, **_kw: seen.append(intent))
            self.assertIsNone(L.intercept(user_ctx(L, "when I say gm open gmail")))      # nobody took it: falls to the model
            self.assertEqual(len(seen), 1)
            self.assertEqual(L.store.find(kind=None, status=None, limit=100), [])
            self.assertEqual(L.store.changelog(), [])

    def test_only_user_turns_can_teach(self):
        with temp_learner(register=tp) as L:
            seen = []
            L.on("on_teach", lambda _L, ctx, intent, result, **_kw: seen.append(intent))
            phrase = "when I say gm open gmail"
            self.assertIsNone(L.intercept(model_ctx(L, phrase)))
            self.assertIsNone(L.intercept(tainted_ctx(L, phrase, "page")))
            self.assertIsNone(L.intercept(user_ctx(L, phrase, Origin.system)))
            self.assertIsNone(L.intercept(user_ctx(L, phrase, Origin.user_demo)))
            self.assertEqual(seen, [])
            L.intercept(user_ctx(L, phrase, Origin.user_typed))
            L.intercept(user_ctx(L, phrase, Origin.user_ui))
            self.assertEqual(len(seen), 2)

    def test_tainted_after_the_fact_still_blocks(self):
        with temp_learner(register=tp) as L:
            c = user_ctx(L, "remember that my sister is called Asha")
            c.taint("clipboard")
            self.assertIsNone(L.intercept(c))

    def test_secret_is_refused_out_loud(self):
        with temp_learner(register=tp) as L:
            seen = []
            L.on("on_teach", lambda _L, ctx, intent, result, **_kw: seen.append(intent))
            h = L.intercept(user_ctx(L, "remember that my password is hunter2"))
            self.assertIn("secret", h.say)
            self.assertNotIn("hunter2", h.say)
            self.assertEqual(seen, [])

    def test_unparsed_asks_but_vague_teach_like_does_not(self):
        with temp_learner(register=tp) as L:
            h = L.intercept(user_ctx(L, "when I say hello"))
            self.assertIn("when you say", h.say)
            h = L.intercept(user_ctx(L, "when I say {x} do open firefox"))
            self.assertIn("match too much", h.say)
            self.assertIsNone(L.intercept(user_ctx(L, "from now on")))

    def test_low_confidence_falls_through_to_the_model(self):
        with temp_learner(register=tp) as L:
            seen = []
            L.on("on_teach", lambda _L, ctx, intent, result, **_kw: seen.append(intent))
            self.assertIsNone(L.intercept(user_ctx(L, "undo that")))
            self.assertIsNone(L.intercept(user_ctx(L, "bhool jao")))
            self.assertEqual(seen, [])

    def test_incognito_declines_teaching_but_not_management(self):
        with temp_learner(register=tp) as L:
            seen = []
            L.on("on_teach", lambda _L, ctx, intent, result, **_kw: seen.append(intent.kind))
            h = L.intercept(user_ctx(L, "when I say gm open gmail", incognito=True))
            self.assertIn("Incognito", h.say)
            self.assertEqual(seen, [])
            L.intercept(user_ctx(L, "what have you learned", incognito=True))
            self.assertEqual(seen, ["show_learned"])

    def test_bare_done_is_a_demo_stop_only_while_recording(self):
        with temp_learner(register=tp) as L:
            seen = []
            L.on("on_teach", lambda _L, ctx, intent, result, **_kw: seen.append(intent.kind))
            L.intercept(user_ctx(L, "done"))
            self.assertEqual(seen, [])
            L.register_service("demo_recorder", types.SimpleNamespace(is_recording=lambda: True))
            L.intercept(user_ctx(L, "done"))
            self.assertEqual(seen, ["demo_stop"])

    def test_a_crashing_subscriber_never_breaks_the_turn(self):
        with temp_learner(register=tp) as L:
            def boom(_L, **kw):
                raise RuntimeError("bad module")
            L.on("on_teach", boom)
            self.assertIsNone(L.intercept(user_ctx(L, "when I say gm open gmail")))

    def test_module_handle_survives_a_broken_ctx(self):
        self.assertIsNone(tp.handle(None))
        self.assertIsNone(tp.handle(object()))

    def test_order_after_control_and_corrections(self):
        with temp_learner(register=tp) as L:
            calls = []
            L.register_service("control_cmds", types.SimpleNamespace(handle=lambda c: calls.append("control") or None))
            L.register_service("corrections", types.SimpleNamespace(handle=lambda c: calls.append("corr") or Handled(say="fixed")))
            self.assertEqual(L.intercept(user_ctx(L, "when I say gm open gmail")).say, "fixed")
            self.assertEqual(calls, ["control", "corr"])


class Routines(unittest.TestCase):
    def setUp(self):
        self.calls = []
        mod = types.ModuleType("routines")
        mod.add_routine = lambda trigger, steps, scope="global": self.calls.append((trigger, steps, scope)) or "R1"
        self._old = sys.modules.get("routines")
        sys.modules["routines"] = mod

    def tearDown(self):
        if self._old is None:
            sys.modules.pop("routines", None)
        else:
            sys.modules["routines"] = self._old

    def test_multi_step_rule_goes_to_routines_when_present(self):
        r = parse("when I say work mode open vscode then open slack")
        self.assertEqual(tp.routines_adapter(r), "R1")
        self.assertEqual(self.calls, [("work mode", ["open vscode", "open slack"], "global")])

    def test_single_step_unsafe_or_weak_intents_are_not_handed_over(self):
        for text in ("when I say gm open gmail", "when I say yes open a then open b", "remember that my password is hunter2",
                     "from now on call me boss"):
            self.assertIsNone(tp.routines_adapter(parse(text)), text)
        weak = parse("when I say work mode open vscode then open slack")
        weak.confidence = 0.5
        self.assertIsNone(tp.routines_adapter(weak))
        self.assertIsNone(tp.routines_adapter(None))
        self.assertEqual(self.calls, [])

    def test_handle_uses_the_adapter_only_for_trusted_user_turns(self):
        with temp_learner(register=tp) as L:
            h = L.intercept(user_ctx(L, "when I say work mode open vscode then open slack"))
            self.assertIn("work mode", h.say)
            self.assertEqual(h.item_id, "R1")
            self.assertEqual(len(self.calls), 1)
            self.assertIsNone(L.intercept(tainted_ctx(L, "when I say work mode open vscode then open slack")))
            self.assertEqual(len(self.calls), 1)

    def test_a_failing_routines_api_degrades_to_none(self):
        sys.modules["routines"].add_routine = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
        self.assertIsNone(tp.routines_adapter(parse("when I say work mode open vscode then open slack")))

    def test_no_routines_module_returns_none(self):
        sys.modules.pop("routines", None)
        self.assertIsNone(tp.routines_adapter(parse("when I say work mode open vscode then open slack")))


class Adversarial(unittest.TestCase):
    def test_taught_phrase_never_becomes_a_confirmation_answer(self):
        for text in ("when I say sure thing say yes", "go means confirm", '"fine" means yes', "when I say ready then confirm"):
            it = parse(text)
            self.assertEqual(it.kind, "unparsed", text)
            self.assertTrue({"reserved_target", "reserved_trigger"} & set(it.issues), text)

    def test_core_secret_scanner_also_blocks(self):
        it = parse("when I say deploy type sk-abcdefghijklmnopqrstuvwxyz123456")
        self.assertTrue(it.sensitive)
        self.assertNotIn("sk-abcdef", it.raw)

    def test_rule_reaches_rules_module_and_is_spoken(self):
        from learning import rules
        with temp_learner() as L:
            tp.register(L)
            rules.register(L)
            h = L.intercept(user_ctx(L, "when I say gm open gmail"))
            self.assertIsNotNone(h)
            self.assertIn("gm", h.say)
            self.assertEqual(len(L.store.find(kind=Kind.rule, status=None, limit=10)), 1)

    def test_off_and_global_incognito_and_disabled_app_do_not_announce(self):
        from learning import policy
        with temp_learner() as L:
            tp.register(L)
            policy.register(L)
            seen = []
            L.on("on_teach", lambda _L, ctx, intent, result, **_kw: seen.append(intent.kind))
            L.incognito(True)
            self.assertIn("Incognito", L.intercept(user_ctx(L, "when I say gm open gmail")).say)
            L.incognito(False)
            policy.set_app_disabled("gimp")
            h = L.intercept(user_ctx(L, "when I say gm open gmail", app="gimp"))
            self.assertIn("switched off", h.say)
            self.assertEqual(seen, [])


class Registration(unittest.TestCase):
    def test_register_is_idempotent_and_exposes_kinds(self):
        with temp_learner() as L:
            tp.register(L)
            first = L.service("teach_parser")
            tp.register(L)
            self.assertTrue(callable(first.handle))
            self.assertIn("rule", tp.KINDS)
            self.assertEqual(Kind.rule.value, "rule")


if __name__ == "__main__":
    unittest.main()
