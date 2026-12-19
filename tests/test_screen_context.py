import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import nimbusd  # noqa: E402


class AnswerRouting(unittest.TestCase):
    def test_screen_route(self):
        for q in ("is it safe?", "who is she", "translate it", "which one is cheaper", "what's playing",
                  "explain that", "define this word", "what is the second one", "is this email legit"):
            self.assertFalse(nimbusd.text_only_question(q, True), q)
            self.assertFalse(nimbusd.text_only_question(q, False), q)

    def test_text_only_route(self):
        for q in ("what is the capital of France", "what does photosynthesis mean"):
            self.assertTrue(nimbusd.text_only_question(q, True), q)
            self.assertTrue(nimbusd.text_only_question(q, False), q)

    def test_bare_question_with_screen_present(self):
        self.assertFalse(nimbusd.text_only_question("how much", True))
        self.assertTrue(nimbusd.text_only_question("what does \"serendipity\" mean", True))

    def test_summarise_article_is_not_text_only(self):
        self.assertFalse(nimbusd.text_only_question("summarise this article", True))


class PageNote(unittest.TestCase):
    def test_note_has_boxes_selection_video(self):
        page = {"elements": [{"n": 1, "role": "link", "name": "First", "box": [10, 20, 100, 30], "result": 1}],
                "scrollY": 0, "height": 900, "selection": "hello", "visible_text": "some text",
                "video": {"title": "T", "currentTime": 5, "paused": True}}

        class Bridge:
            up = True

            def call(self, op, **kw):
                return {"url": "u", "title": "t", "tabs": [{"id": 1, "active": True, "title": "t"}], "page": page}

            def state(self, max=150, timeout=4):
                return self.call("state", max=max, timeout=timeout)

        t = nimbusd.Task.__new__(nimbusd.Task)
        t.d = type("D", (), {"bridge": Bridge()})()
        win = {"id": "w", "app": "chromium", "recent": 0}
        with mock.patch.object(nimbusd, "visible_browser_window", return_value=win):
            note = t.page_note([win])
        self.assertIn("[10,20,100,30]", note["elements"][0])
        self.assertIn("result#1", note["elements"][0])
        # page text reaches the model fenced as data (action_guard.fence), with the text itself unchanged inside
        self.assertEqual(note["selection"], '<untrusted source="page selection">hello</untrusted>')
        self.assertEqual(note["visible_text"], '<untrusted source="page visible_text">some text</untrusted>')
        self.assertTrue(note["video"]["paused"])


# The page-state field checks (viewport order, selection, visible text, video) now live in the extension's own suite:
# extension/test/snapshot/content.test.mjs.


if __name__ == "__main__":
    unittest.main()


class SmallTalk(unittest.TestCase):
    def test_about_nimbus_stays_text_only_with_browser_up(self):
        import nimbusd
        for q in ("how are you", "what can you do", "who are you"):
            self.assertTrue(nimbusd.text_only_question(q, True), q)
