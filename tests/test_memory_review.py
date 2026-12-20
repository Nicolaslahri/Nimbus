import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import unittest
from unittest import mock

import memory
import memory_review
import quick
from tests.winpaths import assert_mode  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(memory, "PATH", os.path.join(self.tmp.name, "memory.json"))
        p.start()
        self.addCleanup(p.stop)
        memory_review._wipe_until = 0.0


class PendingFlow(Base):
    def test_learned_goes_pending_with_provenance(self):
        memory.remember("uses Firefox", "learned", task_id="t123")
        self.assertEqual(memory.facts(), [])
        (item,) = memory_review.pending()
        self.assertEqual((item["text"], item["task"]), ("Uses Firefox", "t123"))
        self.assertTrue(item["at"] and item["id"])

    def test_explicit_user_fact_is_saved_directly(self):
        memory.remember("prefers Celsius")
        self.assertEqual(memory.facts(), ["Prefers Celsius"])
        self.assertEqual(memory_review.pending(), [])

    def test_approve_edit_reject(self):
        for t in ("likes tea", "lives in Pune", "hates mornings"):
            memory.remember(t, "learned")
        self.assertEqual(memory_review.approve(1), "Likes tea")
        self.assertEqual(memory_review.approve("last", "lives in Mumbai"), "Lives in Mumbai")
        self.assertEqual(memory_review.reject(1), "Lives in Pune")
        self.assertEqual(memory_review.pending(), [])
        self.assertEqual(memory.facts(), ["Likes tea", "Lives in Mumbai"])

    def test_duplicate_pending_ignored_and_bad_ref(self):
        memory.remember("likes tea", "learned")
        memory.remember("Likes tea.", "learned")
        self.assertEqual(len(memory_review.pending()), 1)
        self.assertEqual(memory_review.approve(9), "")
        self.assertEqual(memory_review.reject("nope"), "")

    def test_auto_approve_is_off_by_default_and_switchable(self):
        self.assertFalse(memory_review.auto_approve())
        memory_review.set_auto_approve(True)
        memory.remember("likes tea", "learned")
        self.assertEqual(memory.facts(), ["Likes tea"])
        self.assertEqual(memory_review.pending(), [])
        memory_review.set_auto_approve(False)
        self.assertFalse(memory_review.auto_approve())

    def test_wipe_needs_confirmation(self):
        memory.remember("likes tea", "learned")
        self.assertEqual(memory_review.confirm_wipe(), -1)
        self.assertEqual(len(memory_review.pending()), 1)
        self.assertEqual(memory_review.request_wipe(), 1)
        self.assertEqual(memory_review.confirm_wipe(), 1)
        self.assertEqual(memory_review.pending(), [])
        self.assertEqual(memory_review.confirm_wipe(), -1)

    def test_export_and_permissions(self):
        memory.remember("likes tea", "learned")
        memory.remember("prefers Celsius")
        out = memory_review.export()
        data = json.load(open(out))
        self.assertEqual([i["text"] for i in data["pending"]], ["Likes tea"])
        self.assertEqual([i["text"] for i in data["approved"]], ["Prefers Celsius"])
        if os.name == "posix":
            assert_mode(self, out, 0o600)
            assert_mode(self, memory_review._path(), 0o600)


class PromptFilter(Base):
    def test_unapproved_lessons_never_reach_prompts(self):
        memory.remember("secret pending lesson", "learned")
        memory.remember("prefers Celsius")
        # even a fact flagged unapproved inside memory.json is kept out
        d = memory._load()
        d["facts"].append({"text": "Flagged unapproved", "source": "learned", "approved": False})
        memory._save(d)
        blob = json.dumps(memory.for_model()) + json.dumps(memory.facts()) + json.dumps(memory.summary())
        self.assertIn("Prefers Celsius", blob)
        self.assertNotIn("pending lesson", blob)
        self.assertNotIn("Flagged unapproved", blob)

    def test_approved_lesson_reaches_prompt(self):
        memory.remember("uses Firefox", "learned")
        self.assertNotIn("facts", memory.for_model())
        memory_review.approve()
        self.assertEqual(memory.for_model()["facts"], ["Uses Firefox"])


class Commands(Base):
    def run_cmd(self, text):
        for rx, fn in quick.RULES:
            m = rx.match(text)
            if m:
                args = fn(m)
                if args:  # like quick.match: a rule that declines lets the next one try
                    return args
        return None

    def test_phrases_parse(self):
        self.assertEqual(self.run_cmd("show pending memories")["op"], "show")
        self.assertEqual(self.run_cmd("approve memory 2")["ref"], "2")
        self.assertEqual(self.run_cmd("reject all memories")["ref"], "all")
        self.assertEqual(self.run_cmd("edit memory to likes coffee")["text"], "likes coffee")
        self.assertEqual(self.run_cmd("wipe pending memories")["op"], "wipe")
        self.assertEqual(self.run_cmd("export memories")["op"], "export")
        self.assertFalse(self.run_cmd("turn off auto approve")["on"])

    def test_actions(self):
        memory.remember("likes tea", "learned")
        self.assertIn("1 waiting", quick.memory_review_action({"op": "show"})["say"])
        quick.memory_review_action({"op": "approve", "ref": None})
        self.assertEqual(memory.facts(), ["Likes tea"])
        memory.remember("likes jazz", "learned")
        self.assertIn("confirm wipe", quick.memory_review_action({"op": "wipe"}))
        self.assertIn("Wiped 1", quick.memory_review_action({"op": "wipe_confirm"}))


if __name__ == "__main__":
    unittest.main()
