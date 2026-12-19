import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import claude_warm  # noqa: E402
import nimbusd  # noqa: E402

MOCK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mock_claude.py")
PLAN = [{"type": "text", "text": "{}"}]


class Scr:
    iw, ih = 1920, 1080

    def layout_desc(self):
        return "one monitor"


class Flags(unittest.TestCase):
    def test_flags(self):
        a = claude_warm.launch_args("claude-haiku-5-5", "SYS", {})
        self.assertEqual(a[a.index("--tools") + 1], "")
        self.assertIn("--no-session-persistence", a)
        self.assertNotIn("--bare", a)
        self.assertEqual(a[-2:], ["--system-prompt", "SYS"])

    def test_bare_only_with_api_key(self):
        self.assertIn("--bare", claude_warm.launch_args("m", "s", {"ANTHROPIC_API_KEY": "x"}))
        self.assertNotIn("--bare", claude_warm.launch_args("m", "s", {"ANTHROPIC_API_KEY": "x"}, bare=False))

    def test_env(self):
        e = claude_warm.child_env({"A": "1"})
        self.assertEqual(e["MAX_THINKING_TOKENS"], "0")
        self.assertEqual(e["A"], "1")
        self.assertEqual(e["DISABLE_TELEMETRY"], "1")

    def test_policy(self):
        ok = dict(alive=True, dirty=False, closed=False, asks=3, born=time.time(), model="m", want_model="m",
                  skey="k", want_skey="k")
        self.assertTrue(claude_warm.reusable(**ok))
        for k, v in (("alive", False), ("dirty", True), ("closed", True), ("asks", 99), ("born", 0),
                     ("want_model", "x"), ("want_skey", "z")):
            self.assertFalse(claude_warm.reusable(**{**ok, k: v}), k)


class Mocked(unittest.TestCase):
    def setUp(self):
        self.log = tempfile.mktemp()
        env = {"MOCK_LOG": self.log, "MOCK_SPAWN_MS": "150", "MOCK_TURN_MS": "20"}
        self.patches = [mock.patch.object(nimbusd, "claude_command", lambda: [sys.executable, MOCK]),
                        mock.patch.object(nimbusd, "screen_for", lambda *a, **k: Scr()),
                        mock.patch.dict(os.environ, env)]
        for p in self.patches:
            p.start()
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        d.cfg = {"claude_reuse": True, "model": "claude-sonnet-5-5"}
        d.screen, d.spare, d.spare_lock, d.model = Scr(), None, threading.Lock(), "claude-sonnet-5-5"
        self.d = d

    def tearDown(self):
        with self.d.spare_lock:
            b, self.d.spare = self.d.spare, None
        if b:
            b.close()
        for p in self.patches:
            p.stop()
        if os.path.exists(self.log):
            os.unlink(self.log)

    def starts(self):
        return [json.loads(x) for x in open(self.log) if '"start"' in x] if os.path.exists(self.log) else []

    def task(self, model="claude-sonnet-5-5"):
        b = self.d.take_brain(model)
        r = b.ask(PLAN)
        self.d.release_brain(b, model)
        return r

    def test_process_reused_across_tasks_with_reset_note(self):
        self.d.warm(self.d.model)
        r1 = self.task()
        r2 = self.task()
        r3 = self.task()
        self.assertEqual(r1["pid"], r2["pid"])
        self.assertEqual(r2["pid"], r3["pid"])
        self.assertEqual(len(self.starts()), 1)          # one process for three tasks
        self.assertEqual([r1["saw_reset"], r2["saw_reset"]], [False, True])
        self.assertGreater(r3["turn_in_process"], r2["turn_in_process"])

    def test_first_task_waits_for_inflight_warmup_not_cold_start(self):
        self.d.warm(self.d.model)
        time.sleep(0.05)  # the spare is published at once, its warm-up turn still runs
        self.task()
        self.assertEqual(len(self.starts()), 1)

    def test_reuse_off_spawns_per_task(self):
        self.d.cfg["claude_reuse"] = False
        self.d.warm(self.d.model)
        self.task(); self.task()
        time.sleep(0.4)
        self.assertGreaterEqual(len(self.starts()), 2)

    def test_stopped_brain_is_not_reused(self):
        self.d.warm(self.d.model)
        b = self.d.take_brain(self.d.model)
        b.ask(PLAN)
        b.close()  # Task.stop()
        self.d.release_brain(b, self.d.model)
        time.sleep(0.4)
        b2 = self.d.take_brain(self.d.model)
        self.assertIsNot(b2, b)
        self.assertTrue(b2.alive())
        b2.close()

    def test_timeout_mid_turn_is_dirty(self):
        b = nimbusd.Brain("claude-sonnet-5-5", Scr())
        b.dirty = True  # as _ask leaves it when a turn raised
        self.assertFalse(b.reusable("claude-sonnet-5-5", b.skey))
        b.close()

    def test_model_change_ends_spare(self):
        self.d.warm("claude-sonnet-5-5")
        time.sleep(0.3)
        old = self.d.spare
        b = self.d.take_brain("claude-haiku-5-5")  # other model asked for: the old spare is not used
        self.assertFalse(old.alive() and old is b)
        self.assertEqual(b.model, "claude-haiku-5-5")
        b.close()

    def test_turn_cap_retires_process(self):
        b = nimbusd.Brain("claude-sonnet-5-5", Scr())
        b.asks = claude_warm.MAX_REUSE_ASKS
        self.assertFalse(b.reusable("claude-sonnet-5-5", b.skey))
        b.close()

    def test_stale_line_not_taken_as_answer(self):
        b = nimbusd.Brain("claude-sonnet-5-5", Scr())
        b.lines.put(json.dumps({"type": "result", "is_error": False, "result": '{"see":"STALE","done":true}'}) + "\n")
        self.assertEqual(b.ask(PLAN)["see"], "ok")
        b.close()

    def test_launch_flags_reach_process(self):
        b = nimbusd.Brain("claude-sonnet-5-5", Scr())
        b.ask(PLAN)
        s = self.starts()[0]
        self.assertIn("--no-session-persistence", s["argv"])
        self.assertEqual(s["env"]["MAX_THINKING_TOKENS"], "0")
        self.assertEqual(s["env"]["DISABLE_TELEMETRY"], "1")
        b.close()


if __name__ == "__main__":
    unittest.main()
