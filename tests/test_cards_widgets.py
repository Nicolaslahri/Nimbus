"""The Cards group and the desktop widgets of the bloom look, daemon side: hide / show all widgets by voice (the orb menu's
sixth bead said aloud) and the "Save this as a skill?" card buttons.
Run alone: PYTHONPATH=. python3 -m unittest tests.test_cards_widgets"""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import learning_hooks as lh
import widgets as W


class VoiceHideAll(unittest.TestCase):
    def test_phrases(self):
        for t, op in (("hide widgets", "hide_all"), ("Hide all my widgets", "hide_all"), ("nimbus, hide the desktop widgets.", "hide_all"),
                      ("show widgets", "show_all"), ("show all widgets", "show_all"), ("bring back my widgets", "show_all"), ("unhide the widgets", "show_all")):
            m = W.match_quick(t)
            self.assertIsNotNone(m, t)
            self.assertEqual(m[1]["op"], op, t)

    def test_one_widget_phrases_are_unchanged(self):
        self.assertEqual(W.match_quick("Hide the clock widget")[1], {"op": "hide", "q": "clock"})
        self.assertEqual(W.match_quick("what widgets do i have")[1]["op"], "list")
        self.assertIsNone(W.match_quick("hide the sidebar"))

    def test_the_engine_tells_the_shell(self):
        with tempfile.TemporaryDirectory() as d:
            events = []
            eng = W.Engine(lambda ev, data: events.append((ev, data)), W.Store(d), None, sync=True)
            self.assertIn("hidden", eng.voice("hide_all", ""))
            self.assertIn(("widget_layer", {"visible": False}), events)
            self.assertIn("back", eng.voice("show_all", ""))
            self.assertIn(("widget_layer", {"visible": True}), events)


class SkillSuggestionButtons(unittest.TestCase):
    def test_only_its_own_buttons(self):
        self.assertFalse(lh.card_action("timeline_purge", None))
        self.assertTrue(lh.card_action("skill_suggest_dismiss", "sig"))     # learning off: handled, nothing happens, nothing raises
        self.assertTrue(lh.card_action("skill_suggest_accept", "sig"))


if __name__ == "__main__":
    unittest.main()
