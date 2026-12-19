"""The pure parts of tools/bench_live.py: phrase file, log parsing, timing summary, judging, comparing (no bar needed)."""
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
import bench_live as bl  # noqa: E402


def ev(name, data=None):
    return {"ev": name, "data": data}


class Parse(unittest.TestCase):
    def test_shipped_phrase_file_parses(self):
        cases = bl.parse_phrases(open(bl.DEFAULT_PHRASES, encoding="utf-8").read())
        self.assertGreater(len(cases), 15)
        self.assertTrue(any(c["tier"] == "model" for c in cases))
        self.assertTrue(all(c["budget_ms"] > 0 for c in cases))
        self.assertTrue(next(c for c in cases if c["phrase"] == "mute")["risky"])

    def test_bad_line_is_reported(self):
        with self.assertRaises(ValueError):
            bl.parse_phrases("what time is it\tfast\t50")

    def test_log_lines(self):
        self.assertEqual(bl.parse_log_line('12-20 01:02:16 {"ev": "say", "data": "hi"}')["data"], "hi")
        self.assertEqual(bl.parse_log_line('{"ev": "exit", "data": {"ok": true}}')["ev"], "exit")
        self.assertIsNone(bl.parse_log_line("12-20 01:02:16 plain text"))
        self.assertIsNone(bl.parse_log_line('12-20 01:02:16 {"no": "ev"}'))
        self.assertIsNone(bl.parse_log_line("{broken"))


class Judge(unittest.TestCase):
    def test_instant_pass(self):
        s = bl.summarize([(10.010, ev("step", {"label": "Volume 30%"})), (10.012, ev("say", "Volume 30%")),
                          (10.020, ev("exit", {"ok": True, "ms": 9}))], 10.0)
        self.assertEqual((s["first_ms"], s["exit_ms"], s["daemon_ms"], s["steps"], s["model"]), (10.0, 20.0, 9, 1, False))
        self.assertEqual(bl.judge({"tier": "instant", "budget_ms": 50}, s)[0], "PASS")

    def test_instant_fails_on_model_shot_and_clear_step(self):
        s = bl.summarize([(1.1, ev("step", {"label": "Clear drawing"})), (1.2, ev("screenshot", {})), (1.3, ev("think", {})),
                          (1.4, ev("exit", {"ok": True, "ms": 400}))], 1.0)
        status, why = bl.judge({"tier": "instant", "budget_ms": 50}, s)
        self.assertEqual(status, "FAIL")
        self.assertEqual(len(why), 4)  # over budget, model, screenshot, clear step

    def test_no_exit_is_fail(self):
        self.assertEqual(bl.judge({"tier": "instant", "budget_ms": 50}, bl.summarize([], 0.0))[0], "FAIL")

    def test_model_tier_is_slow_not_fail(self):
        s = bl.summarize([(1.0 + 1.5, ev("status", "Thinking")), (1.0 + 3, ev("exit", {"ok": True}))], 1.0)
        self.assertEqual(bl.judge({"tier": "model", "budget_ms": 1000}, s)[0], "SLOW")
        s = bl.summarize([(1.2, ev("status", "Looking")), (4, ev("step", {"label": "Draw “”"})), (5, ev("exit", {"ok": True}))], 1.0)
        self.assertIn("empty step label", bl.judge({"tier": "model", "budget_ms": 1000}, s)[1])

    def test_compare(self):
        d = bl.compare([{"phrase": "a", "exit_ms": 20.0}, {"phrase": "b", "exit_ms": 5.0}], [{"phrase": "a", "exit_ms": 3600.0}])
        self.assertIn("-3580", d["a"])
        self.assertEqual(d["b"], "new")


class Tail(unittest.TestCase):
    def test_tail_reads_only_new_lines_and_joins_split_lines(self):
        import tempfile
        p = os.path.join(tempfile.mkdtemp(), "log")
        open(p, "w").write('12-20 00:00:00 {"ev": "old", "data": 1}\n')
        t = bl.LogTail(p)
        self.assertEqual(t.poll(), [])
        with open(p, "a") as f:
            f.write('12-20 00:00:01 {"ev": "say", "data": "a')
            f.flush()
            self.assertEqual(t.poll(), [])
            f.write('b"}\n12-20 00:00:01 {"ev": "exit", "data": {}}\n')
            f.flush()
        got = t.poll()
        self.assertEqual([e["ev"] for _, e in got], ["say", "exit"])
        self.assertEqual(got[0][1]["data"], "ab")


if __name__ == "__main__":
    unittest.main()
