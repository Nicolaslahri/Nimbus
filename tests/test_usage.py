import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

import usage
from tests.winpaths import assert_mode, posix# noqa: E402


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


# 2026-12-19 12:00 local
T0 = 1797681600.0


def make(tmp, clock=None):
    return usage.Tracker(tmp, clock or Clock(T0))


class Pricing(unittest.TestCase):
    def test_known_and_unknown(self):
        self.assertEqual(usage.price_for("claude-sonnet-5-5")[0], 3.0)
        self.assertEqual(usage.price_for("anthropic/claude-haiku-5-5")[1], 5.0)
        self.assertIsNone(usage.price_for("my-weird-model"))

    def test_override_wins_longest_prefix(self):
        p = usage.price_for("claude-sonnet-5-5", {"claude-sonnet-5": [9, 9]})
        self.assertEqual(p, (9.0, 9.0, 0.0, 0.0))

    def test_cost_math(self):
        c, ok = usage.estimate_cost("claude-sonnet-5", 1_000_000, 1_000_000, 0, 0)
        self.assertTrue(ok)
        self.assertAlmostEqual(c, 18.0)

    def test_free_and_local(self):
        self.assertEqual(usage.estimate_cost("gpt-5", 10**6, 10**6, free=True), (0.0, True))
        for u in ("http://localhost:8080/v1", "http://127.0.0.1:1234/v1", "http://192.168.0.62:8090/v1",
                  "http://box.local/v1", "http://[::1]:11434/v1"):
            self.assertTrue(usage.is_local_url(u), u)
        for u in ("https://api.openai.com/v1", "https://openrouter.ai/api/v1", "http://8.8.8.8/v1"):
            self.assertFalse(usage.is_local_url(u), u)


class Parsing(unittest.TestCase):
    def test_claude_result(self):
        t = usage.from_claude_result({"usage": {"input_tokens": 10, "output_tokens": 5,
                                                "cache_read_input_tokens": 100, "cache_creation_input_tokens": 7}})
        self.assertEqual(t, {"tin": 10, "tout": 5, "cache_read": 100, "cache_write": 7})
        self.assertEqual(usage.from_claude_result({})["tin"], 0)

    def test_openai_usage(self):
        t = usage.from_openai_usage({"prompt_tokens": 100, "completion_tokens": 20,
                                     "prompt_tokens_details": {"cached_tokens": 40}})
        self.assertEqual(t, {"tin": 60, "tout": 20, "cache_read": 40, "cache_write": 0})
        self.assertIsNone(usage.from_openai_usage({}))
        self.assertIsNone(usage.from_openai_usage(None))

    def test_rough_tokens_skips_images(self):
        n = usage.rough_tokens([{"content": "a" * 40}, {"content": [{"type": "text", "text": "b" * 40},
                                                                     {"type": "image_url", "image_url": {"url": "x" * 9999}}]}])
        self.assertEqual(n, 20)


class Tracking(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_record_and_summary(self):
        tr = make(self.tmp.name)
        tr.set_task("a")
        tr.record("Claude", "claude-sonnet-5-5", {"tin": 1000, "tout": 500})
        tr.set_task("b")
        tr.record("Local", "qwen", {"tin": 2000, "tout": 100}, free=True)
        s = tr.summary()
        self.assertEqual(s["task"]["tokens"], 2100)       # task b only
        self.assertEqual(s["today"]["tokens"], 3600)
        self.assertAlmostEqual(s["today"]["cost"], 0.0105, places=4)
        self.assertEqual({p["name"] for p in s["providers"]}, {"Claude", "Local"})
        self.assertEqual(len(s["days"]), 14)
        self.assertEqual(s["days"][-1]["tokens"], 3600)
        self.assertEqual(s["label"], "$0.01")

    def test_zero_tokens_ignored(self):
        tr = make(self.tmp.name)
        self.assertIsNone(tr.record("x", "m", {"tin": 0, "tout": 0}))
        self.assertIsNone(tr.record("x", "m", None))
        self.assertEqual(tr.summary()["today"]["calls"], 0)

    def test_unpriced_counts_tokens_not_cost(self):
        tr = make(self.tmp.name)
        tr.record("Acme", "acme-1", {"tin": 5000, "tout": 1000})
        s = tr.summary()
        self.assertEqual((s["today"]["cost"], s["today"]["unpriced"], s["label"]), (0.0, 1, "6.0k"))
        tr.record("Acme", "acme-1", {"tin": 10, "tout": 10}, reported_cost=0.5)  # a price the server reported
        self.assertAlmostEqual(tr.summary()["today"]["cost"], 0.5)

    def test_persists_and_prunes(self):
        clock = Clock(T0)
        tr = make(self.tmp.name, clock)
        tr.record("Claude", "claude-haiku-5-5", {"tin": 100, "tout": 100})
        clock.t = T0 + 500 * 86400                      # long after: the old event is dropped on load
        tr.record("Claude", "claude-haiku-5-5", {"tin": 1, "tout": 1})
        again = usage.Tracker(self.tmp.name, clock)
        self.assertEqual(len(again.events), 1)
        self.assertEqual(again.summary()["today"]["tokens"], 2)

    def test_files_private_and_corrupt_lines_skipped(self):
        tr = make(self.tmp.name)
        tr.record("Claude", "claude-haiku-5-5", {"tin": 1, "tout": 1})
        tr.set_budget(daily=1)
        if os.name == "posix":
            for f in (tr.events_path, tr.budget_path):
                assert_mode(self, f, 0o600)
        with open(tr.events_path, "a") as f:
            f.write("not json\n{\"ts\": \"x\"}\n")
        self.assertEqual(len(usage.Tracker(self.tmp.name, Clock(T0)).events), 1)

    def test_resaving_same_budget_keeps_alert_state(self):
        tr = make(self.tmp.name, Clock(T0))
        alerts = []
        tr.on_alert = alerts.append
        tr.set_budget(daily=1.0)
        tr.record("C", "claude-sonnet-5", {"tin": 0, "tout": 100_000})   # $1.50, over
        self.assertEqual(len(alerts), 1)
        tr.set_budget(daily=1.0)                                          # the bar re-sends the same value on blur
        tr.record("C", "claude-sonnet-5", {"tin": 0, "tout": 1000})
        self.assertEqual(len(alerts), 1)
        tr.set_budget(daily=float("nan"))
        self.assertEqual(tr.budget["daily_usd"], 0.0)

    def test_bad_price_overrides_ignored(self):
        self.assertIsNotNone(usage.price_for("claude-haiku-5-5", ["not", "a", "dict"]))

    def test_unwritable_dir_does_not_raise(self):
        f = os.path.join(self.tmp.name, "afile")
        open(f, "w").close()
        tr = usage.Tracker(os.path.join(f, "sub"), Clock(T0))  # a path under a file: cannot be created
        self.assertIsNotNone(tr.record("c", "claude-haiku-5-5", {"tin": 1, "tout": 1}))

    def test_budget_alerts_once_per_period(self):
        clock = Clock(T0)
        tr = make(self.tmp.name, clock)
        alerts = []
        tr.on_alert = alerts.append
        tr.set_budget(daily=1.0)
        tr.record("C", "claude-sonnet-5", {"tin": 0, "tout": 40_000})   # $0.60
        self.assertEqual(alerts, [])
        tr.record("C", "claude-sonnet-5", {"tin": 0, "tout": 20_000})   # $0.90: 90%
        self.assertEqual(len(alerts), 1)
        self.assertIn("80%", alerts[0])
        tr.record("C", "claude-sonnet-5", {"tin": 0, "tout": 1000})     # still warn level: no repeat
        self.assertEqual(len(alerts), 1)
        tr.record("C", "claude-sonnet-5", {"tin": 0, "tout": 20_000})   # over
        self.assertEqual(len(alerts), 2)
        self.assertIn("over", alerts[1])
        tr.record("C", "claude-sonnet-5", {"tin": 0, "tout": 1000})
        self.assertEqual(len(alerts), 2)
        # survives a restart without re-alerting, and a new day starts fresh
        tr2 = usage.Tracker(self.tmp.name, clock)
        a2 = []
        tr2.on_alert = a2.append
        tr2.record("C", "claude-sonnet-5", {"tin": 0, "tout": 1000})
        self.assertEqual(a2, [])
        clock.t += 86400
        tr2.record("C", "claude-sonnet-5", {"tin": 0, "tout": 70_000})
        self.assertEqual(len(a2), 1)

    def test_jump_straight_over_alerts_once(self):
        tr = make(self.tmp.name)
        alerts = []
        tr.on_alert = alerts.append
        tr.set_budget(monthly=0.5)
        tr.record("C", "claude-sonnet-5", {"tin": 0, "tout": 100_000})
        self.assertEqual(len(alerts), 1)
        self.assertIn("monthly", alerts[0])

    def test_on_change_gets_summary(self):
        tr = make(self.tmp.name)
        got = []
        tr.on_change = got.append
        tr.record("C", "claude-haiku-5-5", {"tin": 1, "tout": 1})
        self.assertEqual(got[0]["today"]["calls"], 1)

    def test_set_budget_clamps(self):
        tr = make(self.tmp.name)
        self.assertEqual(tr.set_budget(daily=-5, monthly=3)["daily_usd"], 0.0)


class DataDir(unittest.TestCase):
    def test_windows_uses_appdata(self):
        with mock.patch.object(usage, "WIN", True), mock.patch.dict(os.environ, {"APPDATA": "C:\\U\\a\\Roaming"}, clear=False):
            os.environ.pop("NIMBUS_USAGE_DIR", None)
            self.assertEqual(usage.data_dir(), os.path.join("C:\\U\\a\\Roaming", "nimbus"))

    def test_linux_uses_xdg(self):
        with mock.patch.object(usage, "WIN", False), mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/x/cfg"}, clear=False):
            os.environ.pop("NIMBUS_USAGE_DIR", None)
            self.assertEqual(posix(usage.data_dir()), "/x/cfg/nimbus")


class ApiBrainHook(unittest.TestCase):
    """The streaming API brain reports server-sent usage, falls back to a guess, and retries without stream_options."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        import nimbusd
        self.nd = nimbusd
        self.tr = usage.Tracker(self.tmp.name, Clock(T0))
        p = mock.patch.object(usage, "_TRACKER", self.tr)
        p.start()
        self.addCleanup(p.stop)

    def brain(self, url="https://api.example.com/v1"):
        prov = {"id": "p:m", "name": "Example", "url": url, "model": "gpt-5-mini", "key": "k"}
        return self.nd.ApiBrain(prov, None, system="sys")

    @staticmethod
    def stream(lines):
        class R(io.BytesIO):
            def __enter__(s):
                return s

            def __exit__(s, *a):
                return False
        return R(("\n".join(lines) + "\n").encode())

    def test_usage_chunk_recorded(self):
        chunks = ['data: ' + json.dumps({"choices": [{"delta": {"content": '{"action":"done"}'}}]}),
                  'data: ' + json.dumps({"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 8}}),
                  "data: [DONE]"]
        with mock.patch("nimbusd.apihttp.post", return_value=self.stream(chunks)) as uo:
            self.brain()._ask([{"type": "text", "text": "hi"}])
        sent = json.loads(uo.call_args[0][1])
        self.assertEqual(sent["stream_options"], {"include_usage": True})
        e = self.tr.events[-1]
        self.assertEqual((e["tin"], e["tout"], e["provider"]), (120, 8, "Example"))
        self.assertGreater(e["cost"], 0)

    def test_local_model_is_free_and_guessed_without_usage(self):
        chunks = ['data: ' + json.dumps({"choices": [{"delta": {"content": "x" * 40}}]}), "data: [DONE]"]
        with mock.patch("nimbusd.apihttp.post", return_value=self.stream(chunks)):
            self.brain("http://192.168.0.62:8090/v1")._ask([{"type": "text", "text": "y" * 80}])
        e = self.tr.events[-1]
        self.assertTrue(e["free"])
        self.assertEqual(e["cost"], 0.0)
        self.assertEqual((e["tin"] >= 20, e["tout"]), (True, 10))

    def test_server_rejecting_stream_options_is_retried(self):
        import apihttp
        err = apihttp.HttpError(400, "bad")
        ok = self.stream(['data: ' + json.dumps({"choices": [{"delta": {"content": "{}"}}]}), "data: [DONE]"])
        b = self.brain()
        with mock.patch("nimbusd.apihttp.post", side_effect=[err, ok]) as uo:
            b._ask([{"type": "text", "text": "hi"}])
        self.assertFalse(b.want_usage)
        self.assertNotIn("stream_options", json.loads(uo.call_args[0][1]))
        self.assertEqual(len(b.messages), 3)  # system, user, assistant: the failed attempt left nothing behind


if __name__ == "__main__":
    unittest.main()
