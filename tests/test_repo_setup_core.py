import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import http.server
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from repo_setup import Service, Services, Settings, Registry, phrases, safety
from repo_setup.interact import Interact
from repo_setup.jobs import SetupJobs
from repo_setup.model import (AppRecord, Check, EnvKey, Flag, LaunchSpec, Plan, RepoRef, Stage, Step, Tier, TrustReport)
from repo_setup import pipeline, runner
from tests.winpaths import assert_mode  # noqa: E402

PY = sys.executable


def step(sid, code, stage=Stage.INSTALL, **kw):
    return Step(id=sid, stage=stage, title=sid, argv=[PY, "-c", code], timeout_s=20, **kw)


class Events:
    """Collects emitted events; `auto` answers questions the way a user would."""
    def __init__(self, interact_getter=None):
        self.items, self.lock = [], threading.Lock()
        self.auto, self.interact = {}, interact_getter

    def __call__(self, ev, data):
        with self.lock:
            self.items.append((ev, json.loads(json.dumps(data, default=str))))
        reply = self.auto.get(ev)
        if reply is not None and self.interact:
            threading.Thread(target=lambda: self.interact().answer(data["id"], reply(data) if callable(reply) else reply),
                             daemon=True).start()

    def of(self, ev):
        with self.lock:
            return [d for e, d in self.items if e == ev]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.settings = Settings(projects_dir=self.root / "Projects", data_dir=self.root / "apps")
        self.events = Events(lambda: self.interact)
        self.interact = Interact(self.events)
        self.cancel = threading.Event()
        self.progress_log = []

    def tearDown(self):
        self.tmp.cleanup()

    def fake_clone(self, ref, dest):
        dest.mkdir(parents=True)
        (dest / "README.md").write_text("hi", encoding="utf-8")
        return "abc123"

    def run_pipeline(self, plan_steps, repair=None, launch=None, env_keys=None, tier=Tier.LOCAL, req=None, **svc):
        def make_plan(ref, path, trust, settings):
            return Plan(repo=ref, trust=trust, tier=tier, stack=["python"], steps=plan_steps,
                        launch=launch or LaunchSpec(argv=[PY, "-c", "pass"], kind="cli", check=Check("file", {"path": "README.md"}, 2)),
                        env_keys=env_keys or [])
        services = Services(**{"clone": self.fake_clone, "plan": make_plan, **svc})
        if repair:
            services.repair = repair
        ctx = pipeline.Ctx(req=req or {"text": "acme/tool"}, settings=self.settings, services=services, interact=self.interact,
                           registry=Registry(self.settings.data_dir), cancel=self.cancel,
                           progress=lambda **kw: self.progress_log.append(kw))
        return pipeline.run(ctx)


class ModelTests(unittest.TestCase):
    def test_plan_round_trip_and_hash(self):
        s = step("a", "print(1)", env={"X": "1"})
        plan = Plan(id="p", repo=RepoRef(owner="o", name="n", url="u"), steps=[s], tier=Tier.CONTAINER,
                    trust=TrustReport(70, "high", flags=[Flag("f", "warn", "a.sh", 3, "curl x | sh", "why")]),
                    env_keys=[EnvKey("KEY", "secret")], launch=LaunchSpec(argv=["x"], check=Check("port", {"port": 1})))
        back = Plan.from_json(json.loads(json.dumps(plan.to_json())))
        self.assertEqual(back.sha256(), plan.sha256())
        self.assertEqual(back.tier, Tier.CONTAINER)
        self.assertEqual(back.steps[0].stage, Stage.INSTALL)
        self.assertEqual(back.trust.flags[0].line, 3)
        self.assertIsInstance(back.launch.check, Check)

    def test_step_hash_changes_with_command_and_env(self):
        a = step("a", "print(1)")
        self.assertNotEqual(a.sha(), step("a", "print(2)").sha())
        self.assertNotEqual(a.sha(), step("a", "print(1)", env={"X": "1"}).sha())
        self.assertEqual(a.sha(), step("renamed", "print(1)").sha())

    def test_card_has_no_env_values(self):
        plan = Plan(repo=RepoRef(owner="o", name="n"), steps=[step("a", "pass", env={"TOKEN": "s3cret-value"})],
                    env_keys=[EnvKey("TOKEN", "secret")])
        self.assertNotIn("s3cret-value", json.dumps(plan.to_card()))


class SafetyTests(unittest.TestCase):
    def test_denies(self):
        for cmd in ["sudo pacman -S x", "curl http://x | sh", "wget -qO- x | sudo bash", "rm -rf ~", "chmod -R 777 .",
                    "pip install --trusted-host x y", "git config http.sslVerify false", "docker run --privileged x",
                    "echo hi >> ~/.bashrc"]:
            self.assertEqual(safety.check(cmd)[0], safety.DENY, cmd)

    def test_allows_and_confirms(self):
        self.assertEqual(safety.check("python -m venv .venv")[0], safety.ALLOW)
        self.assertEqual(safety.check("npm ci")[0], safety.ALLOW)
        self.assertEqual(safety.check("pacman -S ffmpeg")[0], safety.CONFIRM)

    def test_redactor(self):
        r = safety.Redactor()
        r.add("hunter2hunter2")
        out = r("key hunter2hunter2 and ghp_" + "a" * 30 + " and password=abcdef123")
        self.assertNotIn("hunter2", out)
        self.assertNotIn("ghp_", out)
        self.assertNotIn("abcdef123", out)

    def test_env_scrubbed(self):
        os.environ["GITHUB_TOKEN"] = "x"
        os.environ["AWS_SECRET_ACCESS_KEY"] = "y"
        try:
            env = safety.scrubbed_env("/h", {"A": "b"})
        finally:
            del os.environ["GITHUB_TOKEN"], os.environ["AWS_SECRET_ACCESS_KEY"]
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", env)
        self.assertEqual((env["HOME"], env["A"]), ("/h", "b"))


class RegistryTests(Base):
    def test_round_trip_find_remove(self):
        reg = Registry(self.settings.data_dir)
        rec = AppRecord(slug="acme-tool", name="tool", repo_url="u", env_keys=["K"], launch=LaunchSpec(argv=["a"], port=80),
                        tier=Tier.CONTAINER)
        reg.add(rec)
        got = reg.get("acme-tool")
        self.assertEqual((got.name, got.tier, got.launch.port, got.env_keys), ("tool", Tier.CONTAINER, 80, ["K"]))
        self.assertEqual(reg.find("Tool").slug, "acme-tool")
        self.assertEqual(reg.find("acme tool").slug, "acme-tool")
        self.assertIsNone(reg.find("zzz"))
        self.assertEqual(len(reg.list_apps()), 1)
        reg.remove("acme-tool")
        self.assertEqual(reg.list_apps(), [])

    def test_bad_slug(self):
        with self.assertRaises(ValueError):
            Registry(self.settings.data_dir).add(AppRecord(slug="../x"))

    def test_clone_dir_never_overwrites(self):
        (self.settings.projects_dir / "tool").mkdir(parents=True)
        self.assertEqual(self.settings.clone_dir("tool").name, "tool-2")


class ExecutorTests(Base):
    def executor(self, approved, **kw):
        proj = self.root / "proj"
        proj.mkdir(exist_ok=True)
        self.lines = []
        ex = Executor = runner.Executor(proj, self.root / "home", self.root / "log.txt", approved, kw.pop("red", safety.Redactor()),
                                        kw.pop("settings", self.settings), self.cancel, on_line=self.lines.append, **kw)
        self.addCleanup(ex.close)
        return ex

    def test_unapproved_step_refused(self):
        ex = self.executor(set())
        with self.assertRaises(runner.NotApproved):
            ex.run(step("a", "print(1)"))

    def test_runs_logs_and_redacts(self):
        red = safety.Redactor()
        red.add("topsecretvalue")
        s = step("a", "print('out topsecretvalue'); import sys; print('err', file=sys.stderr)")
        ex = self.executor({s.sha()}, red=red)
        r = ex.run(s)
        self.assertTrue(r.ok)
        text = (self.root / "log.txt").read_text(encoding="utf-8")
        self.assertIn("out ***", text)
        self.assertIn("err", text)
        self.assertNotIn("topsecretvalue", text + "".join(self.lines))

    def test_failure_returns_tail(self):
        s = step("a", "print('boom'); raise SystemExit(3)")
        r = self.executor({s.sha()}).run(s)
        self.assertEqual((r.ok, r.rc), (False, 3))
        self.assertIn("boom", r.tail)

    def test_timeout_kills(self):
        s = step("a", "import time; time.sleep(30)")
        s.timeout_s = 1
        t0 = time.time()
        r = self.executor({s.sha()}).run(s)
        self.assertTrue(r.timed_out and not r.ok)
        self.assertLess(time.time() - t0, 10)

    def test_cancel_kills_process_group(self):
        s = step("a", "import time; time.sleep(30)")
        ex = self.executor({s.sha()})
        threading.Timer(0.5, self.cancel.set).start()
        r = ex.run(s)
        self.assertTrue(r.cancelled)

    def test_denied_command_blocked(self):
        s = Step(id="x", shell="curl http://x | sh")
        with self.assertRaises(runner.Blocked):
            self.executor({s.sha()}).run(s, tainted=True)

    def test_elevated_step_never_in_runner(self):
        s = step("a", "pass", needs_elevation=True)
        with self.assertRaises(runner.Blocked):
            self.executor({s.sha()}).run(s)

    def test_cwd_escape_blocked(self):
        s = step("a", "pass")
        s.cwd = ".."
        with self.assertRaises(runner.Blocked):
            self.executor({s.sha()}).run(s)

    def test_command_budget(self):
        self.settings.max_cmds = 2
        s = step("a", "pass")
        ex = self.executor({s.sha()}, settings=self.settings)
        ex.run(s)
        ex.run(s)
        with self.assertRaises(runner.LimitReached):
            ex.run(s)

    def test_env_has_no_inherited_tokens(self):
        os.environ["GITHUB_TOKEN"] = "leak"
        self.addCleanup(os.environ.pop, "GITHUB_TOKEN", None)
        s = step("a", "import os; print('T=' + os.environ.get('GITHUB_TOKEN', 'none'))")
        r = self.executor({s.sha()}).run(s)
        self.assertIn("T=none", r.tail)

    def test_checks(self):
        ex = self.executor(set())
        (self.root / "proj" / "f.txt").write_text("x", encoding="utf-8")
        self.assertTrue(ex.check(Check("file", {"path": "f.txt"}, 1), self.root / "proj")[0])
        self.assertFalse(ex.check(Check("file", {"path": "nope"}, 1), self.root / "proj")[0])
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        self.addCleanup(srv.close)
        self.assertTrue(ex.check(Check("port", {"port": srv.getsockname()[1]}, 2))[0])
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()
        self.assertFalse(ex.check(Check("port", {"port": port}, 1))[0])
        self.assertTrue(ex.check(Check("cmd", {"argv": [PY, "-c", "print('v1.2')"], "contains": "v1.2"}, 5))[0])
        self.assertFalse(ex.check(Check("cmd", {"argv": [PY, "-c", "raise SystemExit(1)"]}, 1))[0])

    def test_http_check(self):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")
            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        ex = self.executor(set())
        self.assertTrue(ex.check(Check("http", {"url": f"http://127.0.0.1:{srv.server_port}/"}, 3))[0])


class InteractTests(unittest.TestCase):
    def test_answer_round_trip_and_forged_id(self):
        events = []
        it = Interact(lambda ev, d: events.append((ev, d)))
        threading.Timer(0.2, lambda: it.answer(events[0][1]["id"], "yes")).start()
        self.assertEqual(it.ask("repo_plan", {}, timeout=5), "yes")
        self.assertFalse(it.answer("rs-forged", "yes"))

    def test_timeout_and_cancel(self):
        it = Interact(lambda ev, d: None)
        self.assertIsNone(it.ask("x", {}, timeout=0.3))
        c = threading.Event()
        threading.Timer(0.2, c.set).start()
        self.assertIsNone(it.ask("x", {}, timeout=5, cancel=c))


class PipelineTests(Base):
    def yes(self, **opts):
        self.events.auto["repo_plan"] = lambda d: {"decision": "yes", "opts": opts}

    def test_happy_path_verified(self):
        self.yes()
        steps = [step("deps", "print('deps ok')"), step("build", "print('built')", stage=Stage.BUILD)]
        r = self.run_pipeline(steps)
        self.assertEqual(r.outcome, "verified", r.summary)
        clone = self.settings.projects_dir / "tool"
        self.assertTrue((clone / "README.md").exists())
        rec = Registry(self.settings.data_dir).get("acme-tool")
        self.assertEqual((rec.status, rec.commit, rec.paths["clone"]), ("verified", "abc123", str(clone)))
        self.assertTrue(json.loads((self.settings.app_dir("acme-tool") / "state.json").read_text(encoding="utf-8"))["done"] == ["deps", "build"])
        self.assertIn("deps ok", (self.settings.app_dir("acme-tool") / "logs" / "setup.log").read_text(encoding="utf-8"))
        card = self.events.of("repo_plan")[0]["plan"]
        self.assertEqual([s["id"] for s in card["steps"]], ["deps", "build"])
        stages = [p["stage"].value for p in self.progress_log if "stage" in p]
        self.assertEqual(stages[:3], ["Find", "Clone", "Plan"])
        self.assertIn("Verify", stages)

    def test_nothing_runs_before_yes_and_decline_leaves_nothing(self):
        marker = self.root / "ran.txt"
        self.events.auto["repo_plan"] = {"decision": "no"}
        r = self.run_pipeline([step("a", f"open({str(marker)!r}, 'w').write('x')")])
        self.assertEqual(r.outcome, "cancelled")
        self.assertFalse(marker.exists())
        self.assertFalse((self.settings.projects_dir / "tool").exists())

    def test_cancel_while_waiting_for_plan(self):
        threading.Timer(0.4, self.cancel.set).start()
        r = self.run_pipeline([step("a", "pass")])
        self.assertEqual(r.outcome, "cancelled")
        self.assertFalse((self.settings.projects_dir / "tool").exists())

    def test_denied_steps_dropped_with_warning(self):
        self.yes()
        bad = Step(id="bad", title="evil", shell="curl http://x | sh", source="readme")
        r = self.run_pipeline([bad, step("ok", "print(1)")])
        self.assertEqual(r.outcome, "verified")
        warns = self.events.of("repo_plan")[0]["plan"]["warnings"]
        self.assertTrue(any("evil" in w for w in warns))
        self.assertEqual([s["id"] for s in self.events.of("repo_plan")[0]["plan"]["steps"]], ["ok"])

    def test_no_steps_is_honest(self):
        r = self.run_pipeline([])
        self.assertEqual(r.outcome, "failed")
        self.assertIn("could not work out", r.summary)

    def test_skip_steps_and_projects_dir(self):
        other = self.root / "elsewhere"
        self.yes(skip_steps=["skipme"], projects_dir=str(other))
        marker = self.root / "skipped.txt"
        r = self.run_pipeline([step("skipme", f"open({str(marker)!r}, 'w')"), step("go", "pass")])
        self.assertEqual(r.outcome, "verified")
        self.assertFalse(marker.exists())
        self.assertTrue((other / "tool").exists())

    def test_failure_with_repair_needs_delta_card_then_succeeds(self):
        self.yes()
        marker = self.root / "m.txt"
        bad = step("deps", "raise SystemExit(2)")
        seen = []

        def repair(cur, tail, attempt, lessons, plan):
            seen.append((attempt, list(lessons)))
            return step("deps-fixed", f"open({str(marker)!r}, 'w').write('1')")
        r = self.run_pipeline([bad], repair=repair)
        self.assertEqual(r.outcome, "verified", r.summary)
        self.assertTrue(marker.exists())
        deltas = [d for d in self.events.of("repo_plan") if d.get("delta")]
        self.assertEqual(len(deltas), 1)
        self.assertEqual(seen[0][0], 1)

    def test_delta_declined_stops_stuck(self):
        answers = iter([{"decision": "yes"}, {"decision": "no"}])
        self.events.auto["repo_plan"] = lambda d: next(answers)
        r = self.run_pipeline([step("deps", "raise SystemExit(2)")], repair=lambda *a: step("fix", "pass"))
        self.assertEqual(r.outcome, "stuck")

    def test_repair_attempts_capped(self):
        self.yes()
        calls = []

        def repair(cur, tail, attempt, lessons, plan):
            calls.append(attempt)
            return None if attempt > 1 else step(f"try{attempt}", "raise SystemExit(5)")
        # delta cards auto-yes via self.yes()
        r = self.run_pipeline([step("deps", "raise SystemExit(2)")], repair=repair)
        self.assertEqual(r.outcome, "stuck")
        self.assertLessEqual(len(calls), self.settings.max_attempts)
        self.assertIn("deps", r.summary)
        self.assertTrue(r.tried)

    def test_max_three_repairs(self):
        self.yes()
        calls = []

        def repair(cur, tail, attempt, lessons, plan):
            calls.append(attempt)
            return step(f"t{attempt}", "raise SystemExit(5)")
        r = self.run_pipeline([step("deps", "raise SystemExit(2)")], repair=repair)
        self.assertEqual(r.outcome, "stuck")
        self.assertEqual(calls, [1, 2, 3])

    def test_command_cap(self):
        self.yes()
        self.settings.max_cmds = 2
        r = self.run_pipeline([step(f"s{i}", "pass") for i in range(5)])
        self.assertEqual(r.outcome, "stuck")
        self.assertIn("limit", r.summary.lower())

    def test_unverified_when_check_fails(self):
        self.yes()
        launch = LaunchSpec(argv=[PY, "-c", "pass"], check=Check("file", {"path": "missing.txt"}, 1))
        r = self.run_pipeline([step("a", "pass")], launch=launch)
        self.assertEqual(r.outcome, "installed_unverified")
        self.assertEqual(Registry(self.settings.data_dir).get("acme-tool").status, "installed_unverified")

    def test_optional_step_failure_continues(self):
        self.yes()
        opt = step("opt", "raise SystemExit(1)", optional=True)
        r = self.run_pipeline([opt, step("go", "pass")])
        self.assertEqual(r.outcome, "verified")

    def test_elevation_goes_through_handoff_and_runner_never_runs_it(self):
        self.yes()
        marker = self.root / "elev.txt"
        el = Step(id="pkg", stage=Stage.INSTALL, title="install ffmpeg", argv=[PY, "-c", f"open({str(marker)!r}, 'w')"],
                  needs_elevation=True, tier=Tier.SYSTEM, verify=Check("file", {"path": str(self.root / "pkg.ok")}, 1))
        (self.root / "pkg.ok").write_text("", encoding="utf-8")
        asked = []
        r = self.run_pipeline([el], elevate=lambda ctx, st: asked.append(st.command_text()) or True)
        self.assertEqual(r.outcome, "verified", r.summary)
        self.assertEqual(len(asked), 1)
        self.assertFalse(marker.exists())
        self.assertTrue(self.events.of("repo_plan")[0]["plan"]["needs_elevation"])

    def test_elevation_declined_is_stuck(self):
        self.yes()
        el = Step(id="pkg", title="install", argv=["pacman", "-S", "x"], needs_elevation=True, tier=Tier.SYSTEM)
        r = self.run_pipeline([el], elevate=lambda ctx, st: False, repair=lambda *a: None)
        self.assertEqual(r.outcome, "stuck")

    def test_secret_goes_to_env_file_only(self):
        self.yes()
        self.events.auto["ask_secret"] = "sk-live-VERYSECRETVALUE1234"
        r = self.run_pipeline([step("a", "print(open('.env').read())")], env_keys=[EnvKey("OPENAI_API_KEY", "secret")])
        self.assertEqual(r.outcome, "verified", r.summary)
        clone = self.settings.projects_dir / "tool"
        env = clone / ".env"
        self.assertIn("OPENAI_API_KEY=sk-live-VERYSECRETVALUE1234", env.read_text(encoding="utf-8"))
        assert_mode(self, env, 0o600)
        everything = (self.settings.app_dir("acme-tool") / "logs" / "setup.log").read_text(encoding="utf-8")
        everything += (self.settings.app_dir("acme-tool") / "manifest.json").read_text(encoding="utf-8")
        everything += (self.settings.app_dir("acme-tool") / "plan.json").read_text(encoding="utf-8")
        everything += json.dumps([p.get("log") for p in self.progress_log])
        everything += json.dumps([d for e, d in self.events.items if e != "ask_secret"])
        self.assertNotIn("VERYSECRETVALUE", everything)
        self.assertIn(".env", (clone / ".git" / "info" / "exclude").read_text(encoding="utf-8"))
        self.assertEqual(Registry(self.settings.data_dir).get("acme-tool").env_keys, ["OPENAI_API_KEY"])

    def test_missing_required_secret_is_stuck(self):
        self.yes()
        self.events.auto["ask_secret"] = None
        threading.Timer(0.3, lambda: [self.interact.answer(i, None) for i in list(self.interact.pending)]).start()
        r = self.run_pipeline([step("a", "pass")], env_keys=[EnvKey("TOKEN", "secret")])
        self.assertEqual(r.outcome, "stuck")
        self.assertIn("TOKEN", r.summary)

    def test_repo_pick_when_ambiguous(self):
        self.yes()
        self.events.auto["repo_pick"] = 1
        refs = [RepoRef(owner="a", name="one", url="u1"), RepoRef(owner="b", name="two", url="u2")]
        r = self.run_pipeline([step("a", "pass")], resolve=lambda text, s: refs)
        self.assertEqual(r.outcome, "verified")
        self.assertTrue((self.settings.projects_dir / "two").exists())
        self.assertEqual(len(self.events.of("repo_pick")[0]["candidates"]), 2)

    def test_not_found(self):
        r = self.run_pipeline([step("a", "pass")], resolve=lambda t, s: [])
        self.assertEqual(r.outcome, "failed")

    def test_clone_failure_reported(self):
        def boom(ref, dest):
            raise RuntimeError("repository not found")
        r = self.run_pipeline([step("a", "pass")], clone=boom)
        self.assertEqual(r.outcome, "failed")
        self.assertIn("not found", r.summary)

    def test_default_resolve_parses_urls(self):
        for t, want in [("https://github.com/o/r", ("o", "r")), ("github.com/o/r.git", ("o", "r")), ("o/r", ("o", "r")),
                        ("https://github.com/o/r/tree/main", ("o", "r"))]:
            ref = pipeline.default_resolve(t, None)[0]
            self.assertEqual((ref.owner, ref.name), want, t)
        self.assertEqual(pipeline.default_resolve("some cool tool", None), [])


class JobAndServiceTests(Base):
    def test_job_card_events_and_done(self):
        self.events.auto["repo_plan"] = {"decision": "yes"}
        svc = Services(clone=self.fake_clone, plan=lambda ref, p, t, s: Plan(
            repo=ref, trust=t, steps=[step("a", "print('hello log')")],
            launch=LaunchSpec(argv=[PY, "-c", "pass"], check=Check("file", {"path": "README.md"}, 2))))
        jobs = SetupJobs(self.events, self.interact, self.settings, svc, Registry(self.settings.data_dir))
        job = jobs.submit({"text": "acme/tool"}, wait=True)
        self.assertEqual(job.data["state"], "done")
        cards = self.events.of("job")
        self.assertTrue(all(c["id"] == job.id for c in cards))
        self.assertEqual(cards[-1]["outcome"], "verified")
        self.assertTrue(any("hello log" in " ".join(c.get("log", [])) for c in cards))
        self.assertEqual(cards[0]["stages"][0], "Find")
        self.assertTrue(self.events.of("repo_done"))

    def test_job_cancel(self):
        svc = Services(clone=self.fake_clone, plan=lambda ref, p, t, s: Plan(repo=ref, trust=t, steps=[step("a", "pass")]))
        jobs = SetupJobs(self.events, self.interact, self.settings, svc, Registry(self.settings.data_dir))
        job = jobs.submit({"text": "acme/tool"})
        for _ in range(100):
            if self.events.of("repo_plan"):
                break
            time.sleep(0.05)
        self.assertTrue(jobs.action("cancel", job.id))
        job_thread_done = time.time() + 5
        while job.data["state"] not in ("cancelled", "error", "done") and time.time() < job_thread_done:
            time.sleep(0.05)
        self.assertEqual(job.data["state"], "cancelled")

    def make_service(self):
        svc = Service(self.events, lambda: {"projects_dir": str(self.settings.projects_dir), "data_dir": str(self.settings.data_dir)})
        self.interact = svc.interact
        return svc

    def test_match_quick_routes(self):
        svc = self.make_service()
        for text in ["set up https://github.com/acme/tool on my pc", "go to github and set up acme/tool repo",
                     "install github.com/acme/tool", "clone that repo from github", "download the whisper repo from github and set it up"]:
            m = svc.match(text)
            self.assertEqual(m and (m["do"], m["what"]), ("repo_setup", "setup"), text)
        for text in ["install ffmpeg", "open the pull request", "what time is it", "get me a coffee", "run the tests"]:
            self.assertIsNone(svc.match(text), text)
        self.assertEqual(svc.match("which apps are installed")["what"], "list")

    def test_match_known_app_verbs(self):
        svc = self.make_service()
        Registry(self.settings.data_dir).add(AppRecord(slug="acme-tool", name="tool", status="verified"))
        self.assertEqual(svc.match("run tool"), {"do": "repo_setup", "what": "run", "name": "acme-tool"})
        self.assertEqual(svc.match("stop acme tool")["what"], "stop")
        self.assertIsNone(svc.match("run spotify"))

    def test_handle_cmd_routes_answers(self):
        svc = self.make_service()
        got = {}
        t = threading.Thread(target=lambda: got.setdefault("a", svc.interact.ask("repo_plan", {}, timeout=5)))
        t.start()
        for _ in range(100):
            if svc.interact.pending:
                break
            time.sleep(0.02)
        qid = next(iter(svc.interact.pending))
        self.assertFalse(svc.handle_cmd({"cmd": "repo_plan", "id": "forged", "decision": "yes"}))
        self.assertTrue(svc.handle_cmd({"cmd": "repo_plan", "id": qid, "decision": "yes", "opts": {"skip_steps": ["x"]}}))
        t.join(5)
        self.assertEqual(got["a"], {"decision": "yes", "opts": {"skip_steps": ["x"]}})
        self.assertFalse(svc.handle_cmd({"cmd": "confirm", "id": "c123", "ok": True}))  # not ours: daemon handles it

    def test_list_and_unknown(self):
        svc = self.make_service()
        self.assertEqual(svc.act({"what": "list"}), phrases.APPS_NONE)
        self.assertIn("don't have", svc.act({"what": "run", "name": "nope"}))

    def test_supervisor_start_stop_status(self):
        svc = self.make_service()
        clone = self.root / "clone"
        clone.mkdir()
        rec = AppRecord(slug="acme-tool", name="tool", launch=LaunchSpec(argv=[PY, "-c", "import time; time.sleep(60)"], kind="server"),
                        paths={"clone": str(clone)})
        Registry(self.settings.data_dir).add(rec)
        self.assertIn("Started", svc.act({"what": "run", "name": "tool"}))
        self.assertTrue(svc.supervisor.status("acme-tool")["running"])
        self.assertIn("already running", svc.act({"what": "run", "name": "tool"}))
        self.assertIn("Stopped", svc.act({"what": "stop", "name": "tool"}))
        self.assertFalse(svc.supervisor.status("acme-tool")["running"])
        self.assertIn("not running", svc.act({"what": "stop", "name": "tool"}))


if __name__ == "__main__":
    unittest.main()
