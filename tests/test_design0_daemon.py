"""What the daemon now says for the orb's design states: `looking`, `choice` (+ the `choice` reply and the "choose" action), the goal text,
the change folder. Run alone: PYTHONPATH=. python3 -m unittest tests.test_design0_daemon"""
import contextlib, io, json, os, pathlib, sys, tempfile, threading, time, unittest
from unittest import mock

import nimbusd
from tests.test_feedback import FakeBrain, fake_daemon
from tests.test_goals import mk, O
from goals.events import Decision, GoalSpec


class Daemon(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nimbus-d0-")
        self.out = io.StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(nimbusd, "LOG", os.path.join(self.tmp, "nimbus.log")))
        stack.enter_context(mock.patch.object(sys, "stdout", self.out))
        nimbusd.FB.begin()

    def events(self, name):
        return [json.loads(x)["data"] for x in self.out.getvalue().splitlines() if x.strip() and json.loads(x)["ev"] == name]

    def task(self):
        return nimbusd.Task(fake_daemon(FakeBrain()), "which project", False)

    def ask_in_thread(self, t, *a, **kw):
        res = []
        th = threading.Thread(target=lambda: res.append(t.ask_choice(*a, **kw)), daemon=True)
        th.start()
        for _ in range(100):
            if self.events("choice"):
                break
            time.sleep(0.02)
        return th, res

    def test_a_choice_is_asked_with_options_and_answered_by_index(self):
        t = self.task()
        th, res = self.ask_in_thread(t, "Which project?", [{"text": "Coast · Final", "note": "edited today"}, {"text": "Coast · Draft", "note": "3 weeks ago"}],
                                     "I found two Premiere projects.")
        ev = self.events("choice")[0]
        self.assertEqual((ev["label"], ev["text"]), ("Which project?", "I found two Premiere projects."))
        self.assertEqual([o["text"] for o in ev["options"]], ["Coast · Final", "Coast · Draft"])
        self.assertTrue(t.answer_choice(ev["id"], 1))
        th.join(2)
        self.assertEqual(res, [1])
        self.assertEqual({k: v for k, v in self.events("choice_done")[0].items() if k in ("id", "index")}, {"id": ev["id"], "index": 1})
        self.assertFalse(t.answer_choice(ev["id"], 0), "the first pick wins")

    def test_no_answer_in_time_or_a_stop_picks_nothing(self):
        t = self.task()
        self.assertIsNone(t.ask_choice("Which?", ["a", "b"], timeout=0.2))
        t2 = self.task()
        th, res = self.ask_in_thread(t2, "Which?", ["a", "b"])
        with t2.cv:
            t2.stopped = True; t2.cv.notify_all()
        th.join(2)
        self.assertEqual(res, [None])

    def test_one_option_or_nobody_to_ask_is_not_a_question(self):
        t = self.task()
        self.assertIsNone(t.ask_choice("Which?", ["only"]))
        t.unattended = True
        self.assertIsNone(t.ask_choice("Which?", ["a", "b"]))
        self.assertEqual(self.events("choice"), [])

    def test_the_choose_action_reaches_the_pill_and_a_dry_run_asks_nothing(self):
        t = self.task()
        t.dry = True
        self.assertEqual(t.act({"do": "choose", "question": "Which?", "options": ["a", "b"]}, []), "would ask you to pick one")
        self.assertEqual(self.events("choice"), [])
        src = pathlib.Path(nimbusd.__file__).read_text(encoding="utf-8")
        self.assertIn('"do":"choose","question"', src)                      # the model is told how to ask
        self.assertIn('elif cmd == "choice" and t:', src)                   # and the pick comes back as {"cmd":"choice","id","index"}

    def test_the_goal_event_carries_the_users_words(self):
        loop, acts, ev, said, ob = mk(GoalSpec("generic", text="Keep the inbox at zero"), [O("a"), O("a"), O("b")],
                                      [Decision("act", "click", [{"do": "click", "x": 1, "y": 2}]), Decision("done", "finished")])
        loop.run()
        goals = [d for e, d in ev if e == "goal"]
        self.assertTrue(goals and all(g["text"] == "Keep the inbox at zero" for g in goals))

    def test_a_finished_job_reports_the_folder_its_file_is_in(self):
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        job = mock.Mock(); job.out = "/home/a/Archive/clip.mov"
        d.jobs = mock.Mock(items={"j1": job}); d.changes_seen = set()
        nimbusd.Daemon.job_event(d, "job", {"id": "j1", "state": "done", "label": "Export"})
        ch = self.events("change")[0]
        self.assertEqual(ch["folder"], "/home/a/Archive"); self.assertEqual(ch["summary"], "Export: saved clip.mov"); self.assertTrue(ch["undo_id"])

    def test_the_agent_loop_and_the_screen_question_say_looking(self):
        self.assertIn('emit("looking", {"hold_ms": 2400})', pathlib.Path(nimbusd.__file__).read_text(encoding="utf-8"))
        self.assertIn('emit("looking", {"hold_ms": 2400})', (pathlib.Path(nimbusd.__file__).parent / "vision_answer.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
