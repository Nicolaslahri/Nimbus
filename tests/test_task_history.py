import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import csv
import importlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import task_history as th

ROOT = Path(__file__).resolve().parent.parent
CFG = {"history_privacy": "full", "history_days": 90}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        th.close()
        self.patches = [mock.patch.object(th, "DB_PATH", os.path.join(self.tmp.name, "history.db")),
                        mock.patch.object(th, "CONFIG_PATH", os.path.join(self.tmp.name, "config.json"))]
        for p in self.patches:
            p.start()
        th._cfg_cache = (-1.0, {})
        th._last_prune = 0.0

    def tearDown(self):
        th.close()
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_task(self, text, steps=(), said="", result="done", cfg=CFG, ago=0.0):
        rid = th.begin(text, "drive", cfg=cfg)
        if rid and ago:
            th._db().execute("UPDATE runs SET started=started-? WHERE id=?", (ago, rid)); th._db().commit()
        for i, (label, ok) in enumerate(steps, 1):
            th.observe("step", {"id": f"s{i}", "label": label})
            th.observe("result", {"id": f"s{i}", "ok": ok, **({} if ok else {"error": "boom"})})
        if said:
            th.observe("say", said)
        th.finish(result, said)
        return rid


class Redaction(unittest.TestCase):
    def test_secrets_removed(self):
        for text, leak in [("my password is hunter2 ok", "hunter2"),
                           ("use api key sk-abcdefghijklmnop1234 now", "abcdefghijklmnop1234"),
                           ("token=ghp_abcdefghijklmnopqrstuvwxyz0123", "ghp_abc"),
                           ("Authorization: Bearer abc123def456ghi789", "abc123def456"),
                           ("pay with 4111 1111 1111 1111", "4111 1111"),
                           ("open https://x.test/?api_key=SECRET99&a=1", "SECRET99"),
                           ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk", "eyJhbGci"),
                           ("-----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY-----", "MIIabc"),
                           ("secret: abcd", "abcd")]:
            out = th.redact(text)
            self.assertNotIn(leak, out, text)
            self.assertIn("***", out)

    def test_plain_text_untouched(self):
        for t in ("open spotify and play lo-fi", "set a 25 minute timer", "volume to 30"):
            self.assertEqual(th.redact(t), t)

    def test_clean_truncates(self):
        self.assertLessEqual(len(th.clean("word " * 500)), th.MAX_TEXT)


class Recording(Base):
    def test_full_run(self):
        self.run_task("open spotify", [("Open spotify", True), ("Click play", False)], said="Playing lo-fi")
        r = th.runs()[0]
        self.assertEqual(r["request"], "open spotify")
        self.assertEqual(r["said"], "Playing lo-fi")
        self.assertIsNotNone(r["ended"])
        st = th.steps(r["id"])
        self.assertEqual([s["label"] for s in st], ["Open spotify", "Click play"])
        self.assertEqual([s["ok"] for s in st], [1, 0])
        self.assertEqual(st[1]["error"], "boom")

    def test_secret_never_reaches_disk(self):
        self.run_task("log in, my password is hunter2", [("Type “hunter2”", True), ("Open https://x.test/?token=abcdefghijklmnopqrstuvwxyz123456", True)],
                      said="used api key sk-abcdefghijklmnop1234")
        raw = b"".join(open(f, "rb").read() for f in (th.DB_PATH, th.DB_PATH + "-wal") if os.path.exists(f))  # WAL holds recent rows
        self.assertEqual(th.steps(th.runs()[0]["id"])[0]["label"], "Type “***”")
        for leak in (b"hunter2", b"abcdefghijklmnopqrstuvwxyz123456", b"abcdefghijklmnop1234"):
            self.assertNotIn(leak, raw)

    def test_wal_mode_keeps_per_step_commits_cheap(self):
        self.run_task("open the calculator", [("Open calc", True)])
        self.assertEqual(th._db().execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")

    def test_requests_only(self):
        c = {"history_privacy": "requests"}
        self.run_task("open spotify", [("Open spotify", True)], said="hi", cfg=c)
        r = th.runs()[0]
        self.assertEqual(r["request"], "open spotify")
        self.assertEqual(th.steps(r["id"]), [])
        self.assertEqual(r["said"], "")
        self.assertEqual(r["result"], "done")

    def test_off_records_nothing(self):
        self.assertIsNone(th.begin("x", cfg={"history_privacy": "off"}))
        th.observe("step", {"id": "s1", "label": "x"})
        th.finish()
        self.assertEqual(th.runs(), [])

    def test_failure_from_exit_event(self):
        th.begin("do it", cfg=CFG)
        th.observe("exit", {"ok": False, "error": "gave up after 30 turns"})
        th.finish("done")
        self.assertTrue(th.runs()[0]["result"].startswith("failed: gave up"))

    def test_events_outside_a_run_ignored(self):
        th.observe("step", {"id": "s1", "label": "stray"})
        self.assertEqual(th.runs(), [])

    def test_database_private(self):
        self.run_task("x")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(th.DB_PATH).st_mode), 0o600)

    def test_step_cap(self):
        th.begin("many", cfg=CFG)
        for i in range(th.MAX_STEPS + 20):
            th.observe("step", {"id": f"s{i}", "label": "a"})
        th.finish()
        self.assertEqual(len(th.steps(th.runs()[0]["id"])), th.MAX_STEPS)


class Retention(Base):
    def test_prune(self):
        self.run_task("old", ago=40 * 86400)
        self.run_task("new")
        self.assertEqual(th.prune(30), 1)
        self.assertEqual([r["request"] for r in th.runs()], ["new"])
        self.assertEqual(th._rows("SELECT COUNT(*) AS n FROM steps")[0]["n"], 0)

    def test_forever(self):
        self.run_task("old", ago=900 * 86400)
        self.assertEqual(th.prune(0), 0)
        self.assertEqual(len(th.runs()), 1)

    def test_begin_prunes_with_settings(self):
        self.run_task("old", ago=10 * 86400)
        th._last_prune = 0.0
        self.run_task("new", cfg={"history_privacy": "full", "history_days": 7})
        self.assertEqual([r["request"] for r in th.runs()], ["new"])

    def test_clear(self):
        self.run_task("a", [("s", True)]); self.run_task("b")
        self.assertEqual(th.clear(), 2)
        self.assertEqual(th.count(), 0)

    def test_settings_parse(self):
        self.assertEqual(th.settings({"history_privacy": "bogus", "history_days": "x"}), {"privacy": "full", "days": 90})
        self.assertEqual(th.valid_setting("off", 30), {"history_privacy": "off", "history_days": 30})
        self.assertEqual(th.valid_setting("nope", -3), {})


class Search(Base):
    def test_search_request_step_said(self):
        self.run_task("open spotify", [("Spotify: lo-fi", True)], said="Playing")
        self.run_task("volume to 30", [("Volume 30%", True)])
        self.assertEqual(len(th.runs("spotify")), 1)
        self.assertEqual(len(th.runs("lo-fi")), 1)
        self.assertEqual(len(th.runs("playing")), 1)
        self.assertEqual(th.runs("nothing here"), [])

    def test_like_wildcards_escaped(self):
        self.run_task("set 100% volume"); self.run_task("other")
        self.assertEqual(len(th.runs("%")), 1)
        self.assertEqual(len(th.runs("_")), 0)

    def test_for_bar(self):
        self.run_task("a", [("one", True)])
        d = th.for_bar()
        self.assertEqual(d["total"], 1)
        self.assertEqual(d["items"][0]["steps"], ["one"])
        self.assertIn("privacy", d)


class When(unittest.TestCase):
    NOW = time.mktime((2026, 12, 19, 16, 30, 0, 0, 0, -1))

    def span(self, text):
        w = th.parse_when(text, self.NOW)
        return w and (time.localtime(w[0]).tm_hour, time.localtime(w[1]).tm_hour, time.localtime(w[0]).tm_mday)

    def test_at_3pm(self):
        w = th.parse_when("at 3pm", self.NOW)
        mid = (w[0] + w[1]) / 2
        self.assertEqual(time.strftime("%H:%M", time.localtime(mid)), "15:00")

    def test_ambiguous_hour_picks_latest_past(self):
        mid = lambda w: time.strftime("%H:%M", time.localtime((w[0] + w[1]) / 2))  # noqa: E731
        self.assertEqual(mid(th.parse_when("around 3", self.NOW)), "15:00")
        self.assertEqual(mid(th.parse_when("at 9", self.NOW)), "09:00")
        self.assertEqual(mid(th.parse_when("at 15:30", self.NOW)), "15:30")

    def test_future_hour_means_yesterday(self):
        w = th.parse_when("at 5pm", self.NOW)  # 5pm is still ahead of 16:30
        self.assertEqual(time.localtime(w[0]).tm_mday, 18)

    def test_yesterday_this_morning_ago(self):
        w = th.parse_when("yesterday", self.NOW)
        self.assertEqual(time.localtime(w[0]).tm_mday, 18)
        w = th.parse_when("this morning", self.NOW)
        self.assertEqual((time.localtime(w[0]).tm_hour, time.localtime(w[0]).tm_mday), (5, 19))
        w = th.parse_when("an hour ago", self.NOW)
        self.assertTrue(w[0] < self.NOW - 3600 < w[1])
        w = th.parse_when("20 minutes ago", self.NOW)
        self.assertTrue(w[0] < self.NOW - 1200 < w[1])

    def test_no_time(self):
        self.assertIsNone(th.parse_when("open spotify", self.NOW))
        self.assertIsNone(th.parse_when("at 99", self.NOW))

    def test_when_text(self):
        self.assertEqual(th.when_text(self.NOW, self.NOW), "4:30 pm")
        self.assertTrue(th.when_text(self.NOW - 86400, self.NOW).startswith("yesterday"))


class Intercept(Base):
    def test_repeat_phrases(self):
        self.run_task("open spotify and play lo-fi")
        for p in ("repeat that", "Repeat that.", "do that again", "Nimbus, do it again", "again", "run that again",
                  "please repeat that", "one more time", "do the same again"):
            h = th.intercept(p, cfg=CFG)
            self.assertEqual((h or {}).get("kind"), "repeat", p)
            self.assertEqual(h["text"], "open spotify and play lo-fi")
            self.assertFalse(h["sensitive"])

    def test_not_history_requests(self):
        for p in ("turn repeat on", "repeat the song", "open spotify", "play it again sam", "what's the weather"):
            self.assertIsNone(th.intercept(p, cfg=CFG), p)

    def test_repeat_sensitive_flagged(self):
        self.run_task("send hello to Sam on whatsapp")
        self.assertTrue(th.intercept("repeat that", cfg=CFG)["sensitive"])
        self.run_task("open the calculator", [("WhatsApp → Sam: “hi”", True)])
        self.assertTrue(th.intercept("do that again", cfg=CFG)["sensitive"])

    def test_repeat_skips_unfinished_and_redacted(self):
        self.run_task("open notes")
        self.run_task("my password is hunter2")
        th.begin("still running", cfg=CFG)
        h = th.intercept("repeat that", cfg=CFG)
        self.assertEqual(h["text"], "open notes")

    def test_repeat_nothing(self):
        self.assertIn("nothing to repeat", th.intercept("repeat that", cfg=CFG)["say"])

    def test_recall_at_time(self):
        now = time.time()
        lt = time.localtime(now)
        self.run_task("open spotify", ago=0.0)
        h = th.intercept("what did you do " + time.strftime("at %I:%M%p", lt).replace(" 0", " ").lower().replace("at 0", "at "), cfg=CFG)
        self.assertEqual(h["kind"], "say")
        self.assertIn("open spotify", h["say"])

    def test_recall_empty_window(self):
        self.run_task("old thing", ago=3 * 86400)
        h = th.intercept("what did you do today", cfg=CFG)
        self.assertIn("nothing", h["say"].lower())

    def test_recall_recent_and_open(self):
        self.run_task("one"); self.run_task("two")
        h = th.intercept("what did you do", cfg=CFG)
        self.assertIn("two", h["say"]); self.assertTrue(h["open"])
        self.assertTrue(th.intercept("show my history", cfg=CFG)["open"])

    def test_search_phrase(self):
        self.run_task("open spotify"); self.run_task("volume to 30")
        h = th.intercept("search history for spotify", cfg=CFG)
        self.assertIn("open spotify", h["say"]); self.assertNotIn("volume", h["say"])
        self.assertEqual(h["query"], "spotify")
        h = th.intercept("when did you open spotify", cfg=CFG)
        self.assertIn("open spotify", h["say"])
        self.assertIn("Nothing", th.intercept("search history for zebra", cfg=CFG)["say"])

    def test_off_mode(self):
        off = {"history_privacy": "off"}
        for p in ("repeat that", "what did you do today", "search history for x"):
            self.assertIn("off", th.intercept(p, cfg=off)["say"].lower())

    def test_clear_by_voice_does_not_delete(self):
        self.run_task("a")
        h = th.intercept("clear my history", cfg=CFG)
        self.assertEqual(h["kind"], "say")
        self.assertEqual(th.count(), 1)


class Export(Base):
    def setUp(self):
        super().setUp()
        self.run_task("open spotify", [("Open spotify", True), ("Click play", False)], said="Playing")
        self.run_task("=HYPERLINK(\"http://x\")", [("+cmd", True)])

    def test_json(self):
        d = json.loads(th.export_text("json"))
        self.assertEqual(len(d), 2)
        self.assertEqual(d[1]["steps"][1]["ok"], False)

    def test_csv_no_formulas(self):
        rows = list(csv.reader(io.StringIO(th.export_text("csv"))))
        self.assertEqual(rows[0][:2], ["started", "request"])
        for r in rows[1:]:
            self.assertNotIn(r[1][:1], "=+-@")
            self.assertNotIn(r[4][:1], "=+-@")

    def test_markdown(self):
        md = th.export_text("md")
        self.assertIn("# Nimbus task history", md)
        self.assertIn("failed: boom", md)

    def test_file(self):
        folder = tempfile.mkdtemp(dir=self.tmp.name)
        path = th.export_file("csv", folder=folder)
        self.assertTrue(path.endswith(".csv") and os.path.dirname(path) == folder)
        self.assertIn("open spotify", open(path, encoding="utf-8").read())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertTrue(th.export_file("exe", folder=folder).endswith(".json"))


class PlatformPaths(unittest.TestCase):
    def test_windows_uses_appdata(self):
        with mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\x\AppData\Roaming"}), mock.patch.object(sys, "platform", "win32"):
            mod = importlib.reload(th)
            try:
                self.assertTrue(mod.WIN)
                self.assertIn("nimbus", mod.DB_PATH)
                self.assertTrue(mod.DB_PATH.startswith(os.path.join(r"C:\Users\x\AppData\Roaming", "nimbus")))
            finally:
                pass
        importlib.reload(th)

    def test_posix_uses_xdg(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/xdg-test"}), mock.patch.object(sys, "platform", "darwin"):
            mod = importlib.reload(th)
            self.assertEqual(mod.DB_PATH, os.path.join("/tmp/xdg-test", "nimbus", "history.db"))
        importlib.reload(th)


class DaemonWiring(Base):
    def setUp(self):
        super().setUp()
        import nimbusd
        self.nd = nimbusd
        self.nd_th = nimbusd.task_history  # the same module object as th after reload
        self.d = types.SimpleNamespace(cfg=dict(CFG))
        self.said = []

    def history_request(self, text):
        with mock.patch.object(self.nd, "emit", lambda ev, data: self.said.append((ev, data))):
            return self.nd.Daemon.history_request(self.d, {"text": text, "mode": "drive"})

    def test_emit_feeds_history(self):
        th.begin("open x", cfg=CFG)
        with mock.patch.object(self.nd, "log_line"), mock.patch.object(sys, "stdout", io.StringIO()):
            self.nd.emit("step", {"id": "s1", "label": "Open x"})
            self.nd.emit("result", {"id": "s1", "ok": True})
        th.finish()
        self.assertEqual([s["label"] for s in th.steps(th.runs()[0]["id"])], ["Open x"])

    def test_emit_survives_history_failure(self):
        with mock.patch.object(self.nd, "log_line"), mock.patch.object(sys, "stdout", io.StringIO()), \
                mock.patch.object(th, "observe", side_effect=RuntimeError("disk")):
            self.nd.emit("say", "still works")

    def test_repeat_rewrites_request(self):
        self.run_task("open notes")
        o, again = self.history_request("repeat that")
        self.assertEqual(o["text"], "open notes")
        self.assertEqual(again["kind"], "repeat")
        self.assertEqual(self.said, [])

    def test_recall_answers_without_task(self):
        self.run_task("open notes")
        o, again = self.history_request("what did you do")
        self.assertIsNone(o)
        evs = [e for e, _ in self.said]
        self.assertEqual(evs, ["say", "history", "exit"])
        self.assertTrue(self.said[1][1]["open"])

    def test_normal_request_passes(self):
        o, again = self.history_request("open spotify")
        self.assertEqual((o["text"], again), ("open spotify", None))

    def test_command_set_and_clear(self):
        self.run_task("a")
        saved = {}
        with mock.patch.object(self.nd, "emit", lambda ev, data: self.said.append((ev, data))), \
                mock.patch.object(self.nd, "save_config_value", lambda k, v: saved.__setitem__(k, v)):
            self.nd.Daemon.history_command(self.d, {"what": "set", "privacy": "requests", "days": 30})
            self.assertEqual(saved, {"history_privacy": "requests", "history_days": 30})
            self.assertEqual(self.said[-1][1]["privacy"], "requests")
            self.nd.Daemon.history_command(self.d, {"what": "clear"})
        self.assertEqual(th.count(), 0)
        self.assertIn("Cleared 1 task", self.said[-1][1]["note"])


class QmlRender(unittest.TestCase):
    def test_history_page_renders(self):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("PySide6 not installed")
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": "software"}
        out = os.path.join(tempfile.mkdtemp(), "h.png")
        r = subprocess.run([sys.executable, str(ROOT / "tests" / "render_history.py"), out], env=env, capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.getsize(out) > 5000)


if __name__ == "__main__":
    unittest.main()
