"""Regression corpus for the instant-command routing: quick.match, video_quick, site_url, fast_path, COMMAND/QUESTION.

The phrases and their expected actions live in tests/routing_corpus.py. A failing case names the phrase, so a changed
regex shows exactly which sentences it broke.
"""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nimbusd  # noqa: E402
import quick  # noqa: E402
import routing_corpus as C  # noqa: E402


def contains(expected, actual) -> bool:
    """Every key of `expected` is in `actual` with an equal value (recursively for dicts)."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and contains(v, actual[k]) for k, v in expected.items())
    return expected == actual


def check_case(test: unittest.TestCase, phrase: str, expected, got, name) -> None:
    if expected is None:
        test.assertIsNone(got, f"{phrase!r} should not match, got {got}")
        return
    test.assertIsNotNone(got, f"{phrase!r} should match {expected}")
    do, args = name(got)
    want, sub = (expected, {}) if isinstance(expected, str) else expected
    test.assertEqual(do, want, f"{phrase!r} -> {got}")
    test.assertTrue(contains(sub, args), f"{phrase!r}: wanted {sub} inside {args}")


class QuickMatch(unittest.TestCase):
    def setUp(self):  # the corpus assumes a mail account; without one mail phrases are not instant (see MailWithoutSetup)
        p = mock.patch.object(quick, "mail_ready", lambda: True)
        p.start()
        self.addCleanup(p.stop)

    def test_corpus(self):
        for phrase, expected in C.QUICK:
            with self.subTest(phrase=phrase):
                check_case(self, phrase, expected, quick.match(phrase), lambda g: (g[1]["do"], g[1]))

    def test_corpus_size(self):
        self.assertGreaterEqual(len(C.QUICK), 300)

    def test_every_rule_has_a_label(self):
        for phrase, expected in C.QUICK:
            got = quick.match(phrase)
            if got:
                self.assertTrue(got[0], phrase)
                self.assertIn(got[1]["do"], quick.LABELS)

    def test_ignores_wake_word_polite_words_and_end_marks(self):
        base = quick.match("what time is it")
        for variant in ("Nimbus, what time is it", "hey nimbus what time is it", "please what time is it", "what time is it please",
                        "can you what time is it", "WHAT TIME IS IT?!", "  what   time  is it  ", "what time is it."):
            self.assertEqual(quick.match(variant), base, variant)

    def test_unit_questions_need_real_units(self):
        self.assertIsNone(quick.match("a dog in a car"))
        self.assertEqual(quick.match("a mile in km")[1]["do"], "convert")
        self.assertEqual(quick.match("5 km in miles")[1]["amount"], "5")


class VideoQuick(unittest.TestCase):
    def test_corpus(self):
        for phrase, expected in C.VIDEO:
            with self.subTest(phrase=phrase):
                check_case(self, phrase, expected, nimbusd.video_quick(phrase), lambda g: (g["op"], g))

    def test_corpus_size(self):
        self.assertGreaterEqual(len(C.VIDEO), 80)


class SiteUrl(unittest.TestCase):
    def test_corpus(self):
        for phrase, expected in C.SITES:
            with self.subTest(phrase=phrase):
                self.assertEqual(nimbusd.site_url(phrase.lower()), expected, phrase)

    def test_corpus_size(self):
        self.assertGreaterEqual(len(C.SITES), 40)


class FastPath(unittest.TestCase):
    def run_fast(self, phrase: str, bridge_up: bool, recent_change: bool = False):
        # "undo that" is quick undo only when the change journal holds a recent Nimbus change, else Ctrl+Z: pin it.
        with mock.patch.object(quick.journal, "has_recent", lambda *a, **k: recent_change), \
             mock.patch.object(nimbusd.desktop, "active_window", return_value={"app": "foot", "class": "foot", "title": "shell"}), \
             mock.patch.object(nimbusd, "spotify_installed", return_value=False), \
             mock.patch.object(nimbusd, "find_app_window", return_value=None), \
             mock.patch.object(quick, "_active_player", return_value=""):
            return nimbusd.fast_path(phrase, mock.Mock(up=bridge_up))

    def test_corpus(self):
        for phrase, up, expected in C.FAST:
            with self.subTest(phrase=phrase, bridge=up):
                got = self.run_fast(phrase, up)
                if expected is None:
                    self.assertIsNone(got, f"{phrase!r} -> {got}")
                else:
                    self.assertIsNotNone(got, phrase)
                    label, actions = got
                    self.assertTrue(label and actions, phrase)
                    self.assertTrue(contains(expected, actions[0]), f"{phrase!r}: wanted {expected} in {actions[0]}")

    def test_undo_that_is_quick_undo_after_a_recent_nimbus_change(self):
        label, actions = self.run_fast("undo that", False, recent_change=True)
        self.assertTrue(contains({"do": "quick", "args": {"do": "undo", "scope": "last"}}, actions[0]), actions[0])

    def test_undo_that_falls_back_to_ctrl_z_without_a_recent_change(self):
        label, actions = self.run_fast("undo that", False, recent_change=False)
        self.assertTrue(contains({"do": "key", "keys": "ctrl+z"}, actions[0]), actions[0])

    def test_every_action_has_a_do(self):
        for phrase, up, expected in C.FAST:
            got = self.run_fast(phrase, up)
            for a in (got[1] if got else []):
                self.assertIn("do", a, phrase)

    def test_two_known_commands_in_one_sentence_run_together(self):
        label, actions = self.run_fast("pause. what time is it", False)
        self.assertEqual([a["do"] for a in actions], ["media", "quick"])

    def test_one_unknown_part_hands_the_whole_thing_to_the_model(self):
        self.assertIsNone(self.run_fast("pause. write me a limerick", False))


class Intent(unittest.TestCase):
    def test_corpus(self):
        for phrase, command, answerable in C.INTENT:
            with self.subTest(phrase=phrase):
                self.assertEqual(bool(nimbusd.COMMAND.match(phrase)), command, f"COMMAND {phrase!r}")
                self.assertEqual(nimbusd.answerable(phrase), answerable, f"answerable {phrase!r}")

    def test_looks_like_command(self):
        bridge = mock.Mock(up=False)
        for phrase in ("open youtube", "what time is it", "set a timer for 5 minutes", "go to github"):
            self.assertTrue(nimbusd.looks_like_command(phrase, bridge), phrase)
        for phrase in ("Mumbai", "yes", "the second one"):
            self.assertFalse(nimbusd.looks_like_command(phrase, bridge), phrase)


if __name__ == "__main__":
    unittest.main()


class MailWithoutSetup(unittest.TestCase):
    """Owner report 2026-12-21: "do I have any new emails" said "Mail needs a one-time setup" and "read my latest email" went to
    chat messaging, while "summarize my inbox" worked through the signed-in Gmail in the browser. With no mail setup every mail
    question takes that browser path (the model), never a setup card and never the chat tool."""
    PHRASES = ["do I have any new emails", "check my email", "emails from Sam", "any new email from Sam", "read my latest email",
               "what's my latest email", "how many unread emails do I have", "show my unread emails", "summarize my inbox",
               "check my inbox", "read my emails", "read my unread emails", "how many emails do I have", "who emailed me", "did Sam email me"]

    def test_not_an_instant_command_without_setup(self):
        with mock.patch.object(quick, "mail_ready", lambda: False):
            for t in self.PHRASES:
                self.assertIsNone(quick.match(t), t)

    def test_instant_command_with_a_mail_account(self):
        with mock.patch.object(quick, "mail_ready", lambda: True):
            self.assertEqual(quick.match("do I have any new emails")[1]["do"], "mail")
            self.assertEqual(quick.match("emails from Sam")[1], {"do": "mail", "from": "Sam"})

    def test_routes_to_the_model_with_the_screen_not_text_only(self):
        import routing
        with mock.patch.object(quick, "mail_ready", lambda: False):
            for t in self.PHRASES:
                d = routing.classify(t, quick_match=quick.match)
                self.assertNotIn(d.tier, ("instant", "text"), f"{t}: {d}")

    def test_prompt_sends_mail_to_the_browser_not_chat_messages(self):
        src = (Path(nimbusd.__file__)).read_text(encoding="utf-8")
        self.assertIn("never reads email", src)
        self.assertIn("open mail.google.com in a new tab", src)

    def test_mail_configured_false_without_config(self):
        import integrations
        with mock.patch.object(integrations, "_mail_cfg", side_effect=integrations.NotSetUp("mail")):
            self.assertFalse(integrations.mail_configured())
        with mock.patch.object(integrations, "_mail_cfg", return_value={"host": "h", "user": "u", "password": "p"}):
            self.assertTrue(integrations.mail_configured())

    def test_inbox_triage_needs_imap_but_a_running_walk_still_works(self):
        import inbox, integrations
        with mock.patch.object(integrations, "mail_configured", lambda: False), mock.patch.object(inbox, "active", lambda: False):
            self.assertIsNone(quick.match("check my inbox"))
        with mock.patch.object(integrations, "mail_configured", lambda: True), mock.patch.object(inbox, "active", lambda: False):
            self.assertEqual(quick.match("check my inbox")[1]["do"], "inbox")
        with mock.patch.object(integrations, "mail_configured", lambda: False), mock.patch.object(inbox, "active", lambda: True):
            self.assertEqual(quick.match("next")[1]["do"], "inbox")
