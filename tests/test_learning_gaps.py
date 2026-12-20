"""Gaps found by the completeness critic: looser 'what have you learned' wordings, password-field role from the page."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import learning_hooks as lh  # noqa: E402
from test_learning_e2e import Session  # noqa: E402


class ShowLearnedWordings(unittest.TestCase):
    def setUp(self):
        self.s = Session()
        self.s.say("remember that I like dark mode")
        self.s.say("when I say standup open slack")

    def tearDown(self):
        self.s.close()

    def test_looser_wordings_list_what_it_learned(self):
        for t in ("what do you know about me", "what do you remember", "show what you learned", "what did I teach you",
                  "list my shortcuts", "what are my shortcuts"):
            r = self.s.say(t)
            self.assertTrue(r["handled"], t)
            self.assertIn("2 things", r["said"], t)

    def test_ordinary_questions_still_reach_the_model(self):
        for t in ("what is the capital of peru", "what do you know about quantum physics", "list my files"):
            self.assertFalse(self.s.say(t)["handled"], t)


class PasswordRole(unittest.TestCase):
    def test_typing_into_an_element_with_password_role_is_dropped_from_the_trace(self):
        s = Session()
        try:
            ctx = lh.begin("log me in", "voice", "firefox")
            lh.observe(ctx, {"do": "web_click", "n": 4, "role": "password", "name": "Pass"}, "ok", True)
            lh.observe(ctx, {"do": "web_type", "n": 4, "text": "hunter22x", "role": "password", "name": "Pass"}, "ok", True)
            lh.end(ctx, "done", "")
            eps = s.L.store.recent_episodes(5)
            self.assertTrue(eps)
            self.assertNotIn("hunter22x", repr([e.steps for e in eps]))
            raw = s.L.store.db.execute("SELECT * FROM steps").fetchall() if hasattr(s.L.store, "db") else []
            self.assertNotIn("hunter22x", repr([tuple(r) for r in raw]))
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
