import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import unittest
from unittest import mock

import quiz
from tests.winpaths import assert_mode  # noqa: E402

NOTES = """# Biology

Chapter 3
Cells have membranes. Mitochondria make ATP for the cell. Plenty of text here to pass the length check easily.

Chapter 4
Photosynthesis turns light, water and carbon dioxide into glucose and oxygen in the chloroplast.
The light reactions happen in the thylakoid membranes and the Calvin cycle happens in the stroma.

Chapter 5
Respiration releases energy from glucose in the mitochondria, a different chapter entirely.
"""

QS = [
    {"q": "Where does the Calvin cycle happen?", "a": "In the stroma of the chloroplast.", "hint": "Not the membranes.", "topic": "calvin"},
    {"q": "What does photosynthesis produce?", "a": "Glucose and oxygen.", "hint": "A sugar and a gas.", "topic": "products"},
    {"q": "Where are the light reactions?", "a": "In the thylakoid membranes.", "hint": "Stacks inside the chloroplast.", "topic": "light"},
]


def grader(p):
    ok = p["student"].lower().strip() in ("right", p["answer"].lower())
    return {"score": 1.0 if ok else 0.1, "verdict": "correct" if ok else "wrong", "feedback": "Good." if ok else "No."}


class Rig:
    def __init__(self, test, qs=QS, **opts):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        self.notes = os.path.join(self.dir.name, "biology.md")
        with open(self.notes, "w") as f:
            f.write(NOTES)
        self.said, self.cards = [], []
        self.model = quiz.StubModel(qs, grader)
        self.store = quiz.Store(os.path.join(self.dir.name, "cfg", "quiz.json"))
        self.now = [1_000_000.0]
        def emit(ev, data):
            (self.said if ev == "say" else self.cards).append(data)
        self.q = quiz.Quiz(emit, lambda: self.model, self.store, roots=[self.dir.name], sync=True, clock=lambda: self.now[0])

    def say(self, text):
        return self.q.intercept(text)


class Parsing(unittest.TestCase):
    def test_request(self):
        p = quiz.parse_request("Quiz me on chapter 4 in ~/notes/bio.pdf with hints, 8 questions")
        self.assertEqual((p["topic"], p["path"], p["count"], p["hints_first"]), ("chapter 4", "~/notes/bio.pdf", 8, True))
        self.assertEqual(quiz.parse_request("nimbus quiz me on photosynthesis")["topic"], "photosynthesis")
        self.assertTrue(quiz.parse_request("quiz me on my weak spots")["review"])
        self.assertTrue(quiz.parse_request("quiz me")["review"] is False)
        self.assertIsNone(quiz.parse_request("open spotify"))
        self.assertIsNone(quiz.parse_request("what is a quiz"))

    def test_section_words(self):
        self.assertEqual(quiz.split_section("chapter four"), ("chapter", "4"))
        self.assertIsNone(quiz.split_section("photosynthesis"))


class Sources(unittest.TestCase):
    def test_section_selected(self):
        r = Rig(self)
        src = quiz.resolve_source({"topic": "chapter 4", "path": r.notes}, [])
        self.assertIn("Photosynthesis", src["text"])
        self.assertNotIn("Mitochondria make", src["text"])
        self.assertNotIn("Respiration", src["text"])

    def test_find_by_name_and_content(self):
        r = Rig(self)
        self.assertEqual(quiz.resolve_source({"topic": "biology"}, [r.dir.name])["path"], r.notes)
        self.assertEqual(quiz.resolve_source({"topic": "thylakoid"}, [r.dir.name])["path"], r.notes)
        with self.assertRaises(quiz.QuizError):
            quiz.resolve_source({"topic": "quantum chromodynamics"}, [r.dir.name])
        with self.assertRaises(quiz.QuizError):
            quiz.resolve_source({"topic": "x", "path": "/nonexistent/zzz"}, [])

    def test_folder_and_pdf(self):
        r = Rig(self)
        with mock.patch.object(quiz, "_pdf_text", return_value="Chapter 1\n" + "Mitosis splits a cell in two. " * 10 + "\fChapter 2\nmore"):
            pdf = os.path.join(r.dir.name, "cells.pdf")
            with open(pdf, "wb") as f:
                f.write(b"%PDF")
            src = quiz.resolve_source({"topic": "chapter 1", "path": r.dir.name}, [])
            self.assertEqual(src["path"], pdf)
            self.assertNotIn("more", src["text"])


class Loop(unittest.TestCase):
    def test_full_voice_loop(self):
        r = Rig(self)
        self.assertTrue(r.say("Quiz me on chapter 4 in " + r.notes))
        self.assertTrue(r.q.active)
        self.assertIn("Where does the Calvin cycle happen?", r.said)
        self.assertTrue(r.say("In the stroma of the chloroplast."))      # right
        self.assertIn("Correct. Good.", r.said)
        r.say("hint")                                                     # hint on request
        self.assertIn("A sugar and a gas.", r.said)
        r.say("glucose and oxygen.")                                      # right but hinted: capped
        r.say("I have no idea about that")                                # wrong -> goes to the retry round
        self.assertIn("Let's go back to 1 you missed.", r.said)
        self.assertEqual(r.said.count("Where are the light reactions?"), 2)
        r.say("In the thylakoid membranes.")                              # fixed on the second try
        self.assertFalse(r.q.active)
        card = r.store.data["sessions"][-1]
        self.assertEqual((card["asked"], card["correct"], card["retry_fixed"], card["hints"]), (3, 2, 1, 1))
        self.assertIn("light", card["weak"])
        self.assertTrue(any("Score:" in s for s in r.said))
        self.assertTrue(r.cards and r.cards[-1]["type"] == "answer")

    def test_hint_caps_score(self):
        r = Rig(self)
        r.say("quiz me on chapter 4 in " + r.notes + " with hints")
        self.assertIn("Hint: Not the membranes.", r.said)
        r.say("In the stroma of the chloroplast.")
        self.assertEqual(r.q.session.results[0]["score"], quiz.HINT_CAP)

    def test_commands(self):
        r = Rig(self)
        r.say("quiz me on chapter 4 in " + r.notes)
        r.say("repeat")
        self.assertEqual(r.said.count("Where does the Calvin cycle happen?"), 2)
        r.say("skip")
        self.assertTrue(any(s.startswith("Skipped. The answer:") for s in r.said))
        r.say("quiz me on something")           # already running
        self.assertIn("A quiz is already running. Say stop to end it.", r.said)
        r.say("stop")
        self.assertFalse(r.q.active)
        self.assertFalse(r.say("open spotify"))  # not ours once finished

    def test_model_failure_falls_back_to_keywords(self):
        r = Rig(self)
        def boom(p):
            raise RuntimeError("network")
        r.model.grader = boom
        r.say("quiz me on chapter 4 in " + r.notes)
        r.say("it happens in the stroma of the chloroplast")
        self.assertGreaterEqual(r.q.session.results[0]["score"], quiz.PASS)

    def test_bad_source_is_spoken(self):
        r = Rig(self)
        self.assertTrue(r.say("quiz me on underwater basket weaving"))
        self.assertTrue(any("could not find" in s for s in r.said))
        self.assertFalse(r.q.active)


class Memory(unittest.TestCase):
    def test_weakness_and_review_queue(self):
        r = Rig(self)
        r.say("quiz me on chapter 4 in " + r.notes)
        for a in ("In the stroma of the chloroplast.", "wrong", "wrong", "wrong"):
            r.say(a)
        t = r.store.data["topics"]
        self.assertEqual(t["products"]["known"], 0)
        self.assertGreater(t["calvin"]["avg"], t["products"]["avg"])
        self.assertEqual(r.store.weakest(1)[0][0] in ("products", "light"), True)
        due = {q["topic"] for q in r.store.due(now=r.now[0])}
        self.assertEqual(due, {"products", "light"})          # the known one is not due for a day
        # a new store from disk keeps it, and the file is private
        again = quiz.Store(r.store.path)
        self.assertEqual(len(again.data["queue"]), 3)
        if os.name == "posix":
            assert_mode(self, r.store.path, 0o600)
        # review by voice, no source needed
        r2 = Rig(self)
        r2.store = r2.q.store = again
        r2.model.questions = []
        r2.say("quiz me on my weak spots")
        self.assertIn("Quiz on your review queue: 2 questions. Say hint if you want one. Say skip, repeat or stop any time.", r2.said)
        r2.say("glucose and oxygen.")
        self.assertEqual(r2.q.session.results[0]["score"], 1.0)

    def test_review_when_empty(self):
        r = Rig(self)
        r.say("quiz me on my weak spots")
        self.assertTrue(any("Nothing to review" in s for s in r.said))

    def test_spaced_interval_grows(self):
        s = quiz.Store(os.path.join(tempfile.mkdtemp(), "q.json"))
        item = {"q": "Q?", "a": "A", "topic": "t"}
        s.record(item, 1.0, 0)
        s.record(item, 1.0, 0)
        self.assertEqual(s.data["queue"][0]["interval"], 2.5)
        s.record(item, 0.0, 0)
        self.assertEqual((s.data["queue"][0]["interval"], s.data["queue"][0]["streak"]), (0, 0))


class Hooks(unittest.TestCase):
    def test_daemon_wiring(self):
        import nimbusd
        self.assertTrue(hasattr(nimbusd.Daemon, "quiz_model"))
        self.assertTrue(callable(nimbusd.quiz.parse_request))

    def test_grading_ignores_empty_answer(self):
        r = Rig(self)
        g = quiz.grade(r.model, QS[0] | {"evidence": ""}, "   ")
        self.assertEqual(g["score"], 0.0)


if __name__ == "__main__":
    unittest.main()
