"""Verifier and launcher for repo setup. Real short subprocesses, local sockets and a local HTTP server; no network."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from repo_setup import Registry, Services, Settings, launcher, pipeline, safety, verify
from repo_setup.interact import Interact
from repo_setup.model import AppRecord, Check, LaunchSpec, Plan, RepoRef, Stage, Step, TrustReport
from repo_setup.runner import Executor, Supervisor, pid_alive
from tests.winpaths import make_symlink  # noqa: E402

PY = sys.executable


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serve(status_for):
    """Local HTTP server. status_for(path) -> (status, headers dict)."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            st, hdr = status_for(self.path)
            self.send_response(st)
            for k, v in hdr.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


SERVER_CODE = ("import http.server,sys\n"
               "port=int(sys.argv[1])\n"
               "print('Running on http://127.0.0.1:%d' % port, flush=True)\n"
               "http.server.HTTPServer(('127.0.0.1', port), http.server.SimpleHTTPRequestHandler).serve_forever()\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.settings = Settings(projects_dir=self.root / "Projects", data_dir=self.root / "apps")
        self.clone = self.root / "Projects" / "tool"
        self.clone.mkdir(parents=True)
        self.app = self.settings.app_dir("acme-tool")
        self.app.mkdir(parents=True)
        self.cancel = threading.Event()
        self.log = []
        self.cleanup = []
        self.ctx = pipeline.Ctx(req={}, settings=self.settings, services=Services(), interact=Interact(lambda *a: None),
                                registry=Registry(self.settings.data_dir), cancel=self.cancel,
                                progress=lambda **kw: self.log.append(kw), app_dir=self.app)

    def tearDown(self):
        for fn in self.cleanup:
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        Supervisor(self.settings.data_dir).stop("acme-tool")
        self.tmp.cleanup()

    def rec_plan(self, **launch):
        ref = RepoRef(owner="acme", name="tool", url="https://github.com/acme/tool", description="A tool")
        spec = LaunchSpec(**launch)
        plan = Plan(repo=ref, trust=TrustReport(), launch=spec)
        rec = AppRecord(slug="acme-tool", name="tool", repo_url=ref.url, launch=spec, status="verified",
                        paths={"clone": str(self.clone), "data": str(self.app), "launcher_files": []})
        return plan, rec

    def notes(self):
        return [d["log"] for d in self.log if "log" in d]

    def evaluate(self, plan):
        ex = Executor(self.clone, self.app / "home", self.app / "logs" / "x.log", set(), safety.Redactor(), self.settings)
        self.cleanup.append(ex.close)
        return ex.check(plan.launch.check, self.clone)


class ParsingTests(unittest.TestCase):
    def test_learn_port(self):
        self.assertEqual(verify.learn_port("Running on http://127.0.0.1:5000\nPress CTRL+C"), 5000)
        self.assertEqual(verify.learn_port("Port 5173 is in use, trying another one...\n  Local: http://localhost:5174/"), 5174)
        self.assertEqual(verify.learn_port("INFO Uvicorn running on http://0.0.0.0:8000 (Press CTRL+C to quit)"), 8000)
        self.assertEqual(verify.learn_port("Server listening on port 3000"), 3000)
        self.assertEqual(verify.learn_port("To see the GUI go to: http://127.0.0.1:7860"), 7860)
        self.assertIsNone(verify.learn_port("starting up..."))
        self.assertIsNone(verify.learn_port("see https://example.com:443/docs"))

    def test_crash_line(self):
        log = "starting\nTraceback (most recent call last):\n  File x\nModuleNotFoundError: No module named 'flask'\n"
        self.assertIn("ModuleNotFoundError", verify.crash_line(log))
        self.assertEqual(verify.crash_line("all fine\nlistening"), "")
        self.assertIn("EADDRINUSE", verify.crash_line("Error: listen EADDRINUSE: address already in use :::3000"))

    def test_compose_state(self):
        ok = '{"Service":"web","State":"running","Health":""}\n{"Service":"db","State":"running","Health":"healthy"}'
        self.assertEqual(verify.compose_state(ok), (True, ""))
        self.assertEqual(verify.compose_state('[{"Service":"web","State":"running"}]'), (True, ""))
        bad = verify.compose_state('{"Service":"web","State":"restarting"}')
        self.assertFalse(bad[0])
        self.assertIn("web is restarting", bad[1])
        self.assertIn("unhealthy", verify.compose_state('{"Service":"db","State":"running","Health":"unhealthy"}')[1])
        self.assertFalse(verify.compose_state("")[0])
        self.assertFalse(verify.compose_state("not json")[0])

    def test_dotenv_and_notes(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / ".env").write_text("# c\nA=1\nexport B='two words'\nC=\"x\"\nbad line\n", encoding="utf-8")
            self.assertEqual(verify.read_dotenv(d), {"A": "1", "B": "two words", "C": "x"})
            (Path(d) / "README.md").write_text("The first user to sign up becomes admin. Download the models first.", encoding="utf-8")
            notes = verify.first_run_notes(d)
            self.assertEqual(len(notes), 2)
            self.assertIn("create the first account", notes[0])

    def test_failing_check_carries_reason_and_is_safe_text(self):
        chk = verify.failing("exited: sudo rm -rf / ' \" ; $(x)")
        self.assertNotIn("'", chk.spec["argv"][2].replace("sys.stderr.write('", "").rstrip("'); sys.exit(1)"))
        with tempfile.TemporaryDirectory() as d:
            ex = Executor(d, d, Path(d) / "l.log", set(), safety.Redactor(), Settings())
            ok, why = ex.check(verify.failing("exited: ModuleNotFoundError flask"), d)
            ex.close()
        self.assertFalse(ok)
        self.assertIn("ModuleNotFoundError flask", why)


class ProbeTests(unittest.TestCase):
    def test_health_then_root(self):
        srv = serve(lambda p: (404, {}) if p == "/health" else (200, {}))
        self.addCleanup(srv.shutdown)
        r = verify.http_probe(f"http://127.0.0.1:{srv.server_port}")
        self.assertTrue(r["alive"])
        self.assertTrue(r["good_url"].endswith("/api/health") or r["good_url"].endswith("/"))
        self.assertEqual(r["statuses"]["/health"], 404)

    def test_login_wall_counts_as_alive_but_not_good(self):
        srv = serve(lambda p: (401, {}))
        self.addCleanup(srv.shutdown)
        r = verify.http_probe(f"http://127.0.0.1:{srv.server_port}")
        self.assertTrue(r["alive"])
        self.assertEqual(r["good_url"], "")

    def test_server_error_is_not_alive(self):
        srv = serve(lambda p: (500, {}))
        self.addCleanup(srv.shutdown)
        self.assertFalse(verify.http_probe(f"http://127.0.0.1:{srv.server_port}")["alive"])

    def test_redirects_followed_locally_and_capped(self):
        srv = serve(lambda p: (302, {"Location": "/b"}) if p in ("/", "/a") else (200, {}))
        self.addCleanup(srv.shutdown)
        self.assertEqual(verify._get_status(f"http://127.0.0.1:{srv.server_port}/a"), 200)
        loop = serve(lambda p: (302, {"Location": "/loop"}))
        self.addCleanup(loop.shutdown)
        self.assertEqual(verify._get_status(f"http://127.0.0.1:{loop.server_port}/loop"), 302)

    def test_remote_hosts_refused(self):
        with self.assertRaises(ValueError):
            verify._get_status("http://example.com/")
        srv = serve(lambda p: (302, {"Location": "http://example.com/"}))
        self.addCleanup(srv.shutdown)
        with self.assertRaises(ValueError):
            verify._get_status(f"http://127.0.0.1:{srv.server_port}/")

    def test_window_seen(self):
        class P:
            def __init__(self, rc, out=""):
                self.returncode, self.stdout = rc, out
        self.assertTrue(verify.window_seen(42, lambda argv: P(0, json.dumps([{"pid": 42}]))))
        self.assertFalse(verify.window_seen(42, lambda argv: P(0, json.dumps([{"pid": 7}]))))

        def wm(argv):
            if argv[0] == "hyprctl":
                raise OSError
            return P(0, "0x01  0 43 host Title\n")
        self.assertFalse(verify.window_seen(42, wm))
        self.assertTrue(verify.window_seen(43, wm))

        def none(argv):
            raise OSError
        self.assertIsNone(verify.window_seen(1, none))


class ServerStartTests(Base):
    def server_launch(self, port=0, **kw):
        p = free_port()
        return self.rec_plan(argv=[PY, "-c", SERVER_CODE, str(p)], kind="server", port=port, **kw), p

    def test_server_port_learned_from_log_and_page_answers(self):
        (plan, rec), p = self.server_launch()
        stopper = verify.start(self.ctx, plan, self.clone, rec)
        self.assertTrue(callable(stopper))
        self.assertEqual(plan.launch.port, p)
        self.assertEqual(plan.launch.url, f"http://127.0.0.1:{p}/")
        self.assertEqual(plan.launch.check.kind, "http")
        ok, why = self.evaluate(plan)
        self.assertTrue(ok, why)
        info = json.loads((self.app / "run.json").read_text(encoding="utf-8"))
        self.assertEqual((info["port"], info["url"]), (p, plan.launch.url))
        self.assertTrue(Supervisor(self.settings.data_dir).status("acme-tool")["running"])
        rep = json.loads((self.app / "verify.json").read_text(encoding="utf-8"))
        self.assertEqual(rep["port"], p)
        stopper()
        self.assertFalse(Supervisor(self.settings.data_dir).status("acme-tool")["running"])

    def test_declared_port_and_url_kept(self):
        p = free_port()
        plan, rec = self.rec_plan(argv=[PY, "-c", SERVER_CODE, str(p)], kind="server", port=p, url=f"http://localhost:{p}/app")
        verify.start(self.ctx, plan, self.clone, rec)
        self.assertEqual((plan.launch.port, plan.launch.url), (p, f"http://localhost:{p}/app"))
        self.assertTrue(self.evaluate(plan)[0])

    def test_login_only_app_gets_port_check(self):
        code = ("import http.server,sys\n"
                "class H(http.server.BaseHTTPRequestHandler):\n"
                "    def do_GET(self):\n        self.send_response(401); self.end_headers()\n"
                "    def log_message(self,*a): pass\n"
                "p=int(sys.argv[1]); print('Listening on http://127.0.0.1:%d' % p, flush=True)\n"
                "http.server.HTTPServer(('127.0.0.1', p), H).serve_forever()\n")
        plan, rec = self.rec_plan(argv=[PY, "-c", code, str(free_port())], kind="server")
        verify.start(self.ctx, plan, self.clone, rec)
        self.assertEqual(plan.launch.check.kind, "port")
        self.assertTrue(self.evaluate(plan)[0])
        self.assertTrue(any("login page" in n for n in self.notes()))

    def test_crash_reports_reason_and_leaves_nothing_running(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "import nosuchmodule_xyz"], kind="server", port=free_port())
        self.assertIsNone(verify.start(self.ctx, plan, self.clone, rec))
        ok, why = self.evaluate(plan)
        self.assertFalse(ok)
        self.assertIn("ModuleNotFoundError", why)
        self.assertFalse(Supervisor(self.settings.data_dir).status("acme-tool")["running"])
        self.assertIn("ModuleNotFoundError", json.loads((self.app / "verify.json").read_text(encoding="utf-8"))["log_tail"])

    def test_never_opens_port_times_out(self):
        port = free_port()
        plan, rec = self.rec_plan(argv=[PY, "-c", "import time; time.sleep(60)"], kind="server", port=port,
                                  check=Check("port", {"port": port}, timeout_s=6))
        now = [0.0]

        def sleep(s):
            now[0] += s
            time.sleep(0.01)
        self.assertIsNone(verify.start(self.ctx, plan, self.clone, rec, clock=lambda: now[0], sleep=sleep))
        ok, why = self.evaluate(plan)
        self.assertFalse(ok)
        self.assertIn("nothing listening on port", why)
        self.assertFalse(Supervisor(self.settings.data_dir).status("acme-tool")["running"])

    def test_no_port_known_falls_back_to_process_alive(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "import time; time.sleep(60)"], kind="server")
        now = [0.0]

        def sleep(s):
            now[0] += 3
            time.sleep(0.01)
        stopper = verify.start(self.ctx, plan, self.clone, rec, clock=lambda: now[0], sleep=sleep)
        self.cleanup.append(stopper)
        self.assertEqual(plan.launch.check.kind, "process")
        self.assertTrue(self.evaluate(plan)[0])

    def test_dotenv_reaches_the_app_and_is_redacted(self):
        (self.clone / ".env").write_text("APP_TOKEN=supersecret99\n", encoding="utf-8")
        code = ("import os,http.server\n"
                "p=int(os.environ['PORT_FILE_PORT']) if 'PORT_FILE_PORT' in os.environ else 0\n"
                "print('Running on http://127.0.0.1:%d' % p, flush=True)\n"
                "print('token=' + os.environ['APP_TOKEN'], flush=True)\n"
                "http.server.HTTPServer(('127.0.0.1', p), http.server.SimpleHTTPRequestHandler).serve_forever()\n")
        p = free_port()
        (self.clone / ".env").write_text(f"APP_TOKEN=supersecret99\nPORT_FILE_PORT={p}\n", encoding="utf-8")
        plan, rec = self.rec_plan(argv=[PY, "-c", code], kind="server")
        stopper = verify.start(self.ctx, plan, self.clone, rec)
        self.cleanup.append(stopper)
        self.assertEqual(plan.launch.port, p)
        self.assertIn("supersecret99", (self.app / "logs" / "run.log").read_text(encoding="utf-8"))
        self.assertNotIn("supersecret99", json.dumps(self.log))
        self.assertNotIn("supersecret99", (self.app / "verify.json").read_text(encoding="utf-8"))

    def test_cancel_stops_the_app(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "import time; time.sleep(60)"], kind="server", port=free_port())
        self.cancel.set()
        self.assertIsNone(verify.start(self.ctx, plan, self.clone, rec))
        self.assertFalse(Supervisor(self.settings.data_dir).status("acme-tool")["running"])

    def test_refused_start_command_is_a_failing_check(self):
        plan, rec = self.rec_plan(argv=["sudo", "true"], kind="server", port=free_port())
        self.assertIsNone(verify.start(self.ctx, plan, self.clone, rec))
        self.assertFalse(self.evaluate(plan)[0])


class GuiStartTests(Base):
    def setUp(self):
        super().setUp()
        old = verify.GUI_SETTLE_S
        verify.GUI_SETTLE_S = 0.6
        self.addCleanup(setattr, verify, "GUI_SETTLE_S", old)

    def test_alive_after_settle(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "import time; time.sleep(60)"], kind="gui")
        stopper = verify.start(self.ctx, plan, self.clone, rec)
        self.assertEqual(plan.launch.check.kind, "process")
        self.assertTrue(self.evaluate(plan)[0])
        stopper()
        self.assertFalse(pid_alive(plan.launch.check.spec["pid"]) and Supervisor(self.settings.data_dir).status("acme-tool")["running"])

    def test_traceback_in_log_fails_even_if_alive(self):
        code = "import sys,time; print('Traceback (most recent call last):\\nValueError: boom', flush=True); time.sleep(60)"
        plan, rec = self.rec_plan(argv=[PY, "-c", code], kind="gui")
        self.assertIsNone(verify.start(self.ctx, plan, self.clone, rec))
        ok, why = self.evaluate(plan)
        self.assertFalse(ok)
        self.assertIn("crashed", why)
        self.assertFalse(Supervisor(self.settings.data_dir).status("acme-tool")["running"])

    def test_exits_immediately(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "raise SystemExit(3)"], kind="gui")
        self.assertIsNone(verify.start(self.ctx, plan, self.clone, rec))
        ok, why = self.evaluate(plan)
        self.assertFalse(ok)
        self.assertIn("exited", why)


class CliCheckTests(Base):
    def test_help_flag_chosen(self):
        (self.clone / "tool.py").write_text("import argparse; argparse.ArgumentParser(prog='tool').parse_args()\n", encoding="utf-8")
        plan, rec = self.rec_plan(argv=[PY, "tool.py"], kind="cli")
        self.assertIsNone(verify.start(self.ctx, plan, self.clone, rec))
        self.assertEqual(plan.launch.check.kind, "cli" if False else "cmd")
        self.assertEqual(plan.launch.check.spec["argv"][-1], "--help")
        self.assertTrue(self.evaluate(plan)[0])

    def test_falls_back_to_version(self):
        (self.clone / "t.py").write_text("import sys\nif sys.argv[1:] == ['--version']: print('1.0')\nelse: sys.exit(2)\n", encoding="utf-8")
        plan, rec = self.rec_plan(argv=[PY, "t.py"], kind="cli")
        verify.start(self.ctx, plan, self.clone, rec)
        self.assertEqual(plan.launch.check.spec["argv"][-1], "--version")

    def test_subfolder_files_become_absolute(self):
        sub = self.clone / "src"
        sub.mkdir()
        (sub / "m.py").write_text("print('usage: m')\n", encoding="utf-8")
        plan, rec = self.rec_plan(argv=[PY, "m.py"], cwd="src", kind="cli")
        verify.start(self.ctx, plan, self.clone, rec)
        self.assertEqual(plan.launch.check.spec["argv"][1], str(sub / "m.py"))
        self.assertTrue(self.evaluate(plan)[0])

    def test_nothing_works_means_no_check_not_a_fake_one(self):
        (self.clone / "bad.py").write_text("import sys; sys.exit(1)\n", encoding="utf-8")
        plan, rec = self.rec_plan(argv=[PY, "bad.py"], kind="cli")
        verify.start(self.ctx, plan, self.clone, rec)
        self.assertIsNone(plan.launch.check)
        self.assertTrue(any("no automatic check" in n for n in self.notes()))

    def test_pytest_collect_fallback(self):
        (self.clone / ".venv" / "bin").mkdir(parents=True)
        make_symlink(PY, self.clone / ".venv" / "bin" / "python")
        (self.clone / "tests").mkdir()
        (self.clone / "bad.py").write_text("import sys; sys.exit(1)\n", encoding="utf-8")
        calls = []

        class P:
            returncode, stdout, stderr = 0, "", ""

        def fake(argv, **kw):
            calls.append(argv)
            p = P()
            if "bad.py" in " ".join(argv):
                p.returncode = 1
            return p
        chk = verify.smoke_check(self.clone, self.app / "home", runner=fake)
        self.assertEqual(chk.spec["argv"][-3:], ["pytest", "--collect-only", "-q"])
        self.assertIsNone(verify.smoke_check(self.root, self.app / "home", runner=fake))  # no venv there

    def test_denied_check_command_is_not_run(self):
        plan, rec = self.rec_plan(argv=["sudo", "tool"], kind="cli")
        verify.start(self.ctx, plan, self.clone, rec)
        self.assertIsNone(plan.launch.check)


class ComposeTests(Base):
    def fake_runner(self, ps_out, up_rc=0):
        calls = []

        class P:
            def __init__(s, rc, out="", err=""):
                s.returncode, s.stdout, s.stderr = rc, out, err

        def run(argv, **kw):
            calls.append(list(argv))
            if "up" in argv:
                return P(up_rc, "", "pull access denied" if up_rc else "")
            if "ps" in argv:
                return P(0, ps_out)
            return P(0)
        run.calls = calls
        return run

    def plan(self, **kw):
        return self.rec_plan(argv=["docker", "compose", "-p", "nimbus-acme-tool", "up", "-d"], kind="compose", **kw)

    def test_running_containers_pass_and_stopper_uses_project(self):
        run = self.fake_runner('{"Service":"web","State":"running"}')
        plan, rec = self.plan()
        stopper = verify.start(self.ctx, plan, self.clone, rec, run=run)
        self.assertEqual(plan.launch.check.kind, "cmd")
        self.assertEqual(plan.launch.check.spec["argv"][:4], ["docker", "compose", "-p", "nimbus-acme-tool"])
        stopper()
        self.assertEqual(run.calls[-1], ["docker", "compose", "-p", "nimbus-acme-tool", "stop"])

    def test_declared_port_makes_a_port_check(self):
        plan, rec = self.plan(port=8123)
        verify.start(self.ctx, plan, self.clone, rec, run=self.fake_runner('{"Service":"web","State":"running"}'))
        self.assertEqual((plan.launch.check.kind, plan.launch.check.spec), ("port", {"port": 8123}))

    def test_restarting_container_fails(self):
        now = [0.0]
        plan, rec = self.plan(check=Check("cmd", {}, timeout_s=6))
        r = verify.start(self.ctx, plan, self.clone, rec, run=self.fake_runner('{"Service":"web","State":"restarting"}'),
                         clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + 5))
        self.assertIsNone(r)
        self.assertIn("web is restarting", self.evaluate(plan)[1])

    def test_up_failure_reported(self):
        plan, rec = self.plan()
        self.assertIsNone(verify.start(self.ctx, plan, self.clone, rec, run=self.fake_runner("", up_rc=1)))
        self.assertIn("pull access denied", self.evaluate(plan)[1])

    def test_privileged_compose_command_refused(self):
        plan, rec = self.rec_plan(argv=["docker", "run", "--privileged", "x"], kind="compose")
        run = self.fake_runner("")
        self.assertIsNone(verify.start(self.ctx, plan, self.clone, rec, run=run))
        self.assertEqual(run.calls, [])


class LauncherTests(Base):
    def setUp(self):
        super().setUp()
        self.paths = launcher.Paths(self.root / "xdg" / "applications", self.root / "bin", self.root / "menu")
        self.calls = []

        class P:
            returncode, stdout, stderr = 0, "", ""
        self.run = lambda argv, **kw: (self.calls.append(argv), P())[1]
        self.opened = []

    def mk(self, **kw):
        kw.setdefault("which", lambda c: f"/usr/bin/{c}" if c in ("desktop-file-validate", "update-desktop-database") else None)
        return launcher.Launcher(self.paths, windows=kw.pop("windows", False), run=self.run, opener=self.opened.append,
                                 python=PY, **kw)

    def test_desktop_entry_and_wrapper(self):
        self.clone = self.clone.parent / "My Tool"
        self.clone.mkdir()
        plan, rec = self.rec_plan(argv=[PY, "-c", "print(1)"], kind="server", port=8000, url="http://127.0.0.1:8000/")
        rec.paths["clone"] = str(self.clone)
        plan.repo.description = "Video thing"
        (self.clone / "assets").mkdir()
        (self.clone / "assets" / "icon.png").write_bytes(b"\x89PNG")
        files = self.mk().create(self.ctx, plan, rec)
        entry = self.paths.applications / "nimbus-acme-tool.desktop"
        self.assertIn(str(entry), files)
        text = entry.read_text(encoding="utf-8")
        for want in ("[Desktop Entry]", "Name=tool", "Terminal=false", "Categories=AudioVideo;", "X-Nimbus-Slug=acme-tool",
                     f"Icon={self.app / 'launcher' / 'icon.png'}"):
            self.assertIn(want, text)
        script = self.app / "launcher" / "run.sh"
        self.assertIn(f'Exec="{script}"', text)
        self.assertTrue(os.access(script, os.X_OK))
        self.assertTrue((self.app / "launcher" / "app_runner.py").exists())
        spec = json.loads((self.app / "launcher" / "launch.json").read_text(encoding="utf-8"))
        self.assertEqual((spec["port"], spec["kind"], spec["clone"]), (8000, "server", str(self.clone)))
        self.assertIn(["update-desktop-database", str(self.paths.applications)], self.calls)
        self.assertEqual(rec.paths["launcher_files"], [])  # the pipeline stores what create returns

    def test_exec_quote(self):
        self.assertEqual(launcher.exec_quote("/a b/c"), '"/a b/c"')
        self.assertEqual(launcher.exec_quote('/a"$b`c%d'), '"/a\\"\\$b\\`c%%d"')

    def test_cli_gets_terminal_and_bin_link(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "print(1)"], kind="cli")
        files = self.mk().create(self.ctx, plan, rec)
        link = self.paths.bin / "tool"
        self.assertIn(str(link), files)
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.path.realpath(link), os.path.realpath(self.app / "launcher" / "run.sh"))
        self.assertIn("Terminal=true", (self.paths.applications / "nimbus-acme-tool.desktop").read_text(encoding="utf-8"))
        self.assertIn("ConsoleOnly", (self.paths.applications / "nimbus-acme-tool.desktop").read_text(encoding="utf-8"))
        self.assertTrue(any("PATH" in n for n in self.notes()))
        again = self.mk().create(self.ctx, plan, rec)  # idempotent
        self.assertIn(str(link), again)

    def test_never_shadows_an_existing_command(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "print(1)"], kind="cli")
        files = self.mk(which=lambda c: "/usr/bin/tool" if c == "tool" else None).create(self.ctx, plan, rec)
        self.assertFalse((self.paths.bin / "tool").exists())
        self.assertFalse(any(f.endswith("/tool") for f in files))
        self.assertTrue(any("already a command" in n for n in self.notes()))
        # a foreign file in the bin folder is left alone too
        self.paths.bin.mkdir(parents=True, exist_ok=True)
        (self.paths.bin / "tool").write_text("mine", encoding="utf-8")
        self.mk().create(self.ctx, plan, rec)
        self.assertEqual((self.paths.bin / "tool").read_text(encoding="utf-8"), "mine")

    def test_no_start_command_writes_no_menu_entry(self):
        plan, rec = self.rec_plan(argv=[], kind="cli")
        self.assertEqual(self.mk().create(self.ctx, plan, rec), [])
        self.assertFalse(self.paths.applications.exists())

    def test_desktop_validation_warning_is_reported_not_fatal(self):
        class Bad:
            returncode, stdout, stderr = 1, "error: bad key", ""
        lc = launcher.Launcher(self.paths, windows=False, run=lambda argv, **kw: Bad(), python=PY,
                               which=lambda c: "/x/" + c, opener=self.opened.append)
        plan, rec = self.rec_plan(argv=[PY, "-c", "1"], kind="gui")
        self.assertTrue(lc.create(self.ctx, plan, rec))
        self.assertTrue(any("menu entry warning" in n for n in self.notes()))

    def test_opens_page_only_when_verified_server(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "1"], kind="server", port=9, url="http://127.0.0.1:9/")
        self.mk().create(self.ctx, plan, rec)
        self.assertEqual(self.opened, ["http://127.0.0.1:9/"])
        rec.status = "installed_unverified"
        self.mk().create(self.ctx, plan, rec)
        self.assertEqual(len(self.opened), 1)
        rec.status = "verified"
        rec.launch.kind = "gui"
        self.mk().create(self.ctx, plan, rec)
        self.assertEqual(len(self.opened), 1)
        self.mk(open_browser=False).create(self.ctx, *(lambda p, r: (setattr(r.launch, "kind", "server") or p, r))(plan, rec))
        self.assertEqual(len(self.opened), 1)

    def test_opener_failure_does_not_fail_setup(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "1"], kind="server", port=9, url="http://127.0.0.1:9/")

        def boom(u):
            raise RuntimeError("no browser")
        lc = launcher.Launcher(self.paths, windows=False, run=self.run, opener=boom, python=PY, which=lambda c: None)
        self.assertTrue(lc.create(self.ctx, plan, rec))

    def test_default_opener_uses_the_job_owner_emit(self):
        events = []

        class Owner:
            def emit(self, ev, data):
                events.append((ev, data))

        class Job:
            owner = Owner()

            def progress(self, **kw):
                pass
        self.ctx.progress = Job().progress
        plan, rec = self.rec_plan(argv=[PY, "-c", "1"], kind="server", port=9, url="http://127.0.0.1:9/")
        launcher.Launcher(self.paths, windows=False, run=self.run, python=PY, which=lambda c: None).create(self.ctx, plan, rec)
        self.assertEqual(events, [("open_url", {"url": "http://127.0.0.1:9/"})])

    def test_windows_files(self):
        self.clone.joinpath("icon.ico").write_bytes(b"ICO")
        plan, rec = self.rec_plan(argv=["python", "app.py"], kind="cli")
        lc = self.mk(windows=True)
        files = lc.create(self.ctx, plan, rec)
        raw = (self.app / "launcher" / "run.cmd").read_bytes()
        self.assertIn(b"app_runner.py", raw)
        self.assertIn(b"\r\n", raw)
        ps = [c for c in self.calls if c and c[0] == "powershell"][0]
        self.assertIn("WScript.Shell", ps[-1])
        self.assertNotIn(str(self.clone), ps[-1])  # paths travel in the environment, not the script text
        self.assertIn(str(self.paths.start_menu / "tool.lnk"), files)
        shim = self.paths.bin / "tool.cmd"
        self.assertIn(str(shim), files)
        self.assertIn(str(self.app / "launcher" / "run.cmd"), shim.read_text(encoding="utf-8"))
        self.assertTrue((self.app / "launcher" / "icon.ico").exists())

    def test_remove_files_only_what_was_recorded(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "1"], kind="cli")
        lc = self.mk()
        rec.paths["launcher_files"] = lc.create(self.ctx, plan, rec)
        outside = self.root / "keep.txt"
        outside.write_text("x", encoding="utf-8")
        foreign_link = self.paths.bin / "foreign"
        make_symlink(outside, foreign_link)
        rec.paths["launcher_files"] += [str(outside), str(foreign_link), str(self.root / "missing")]
        removed, kept = lc.remove_files(rec)
        self.assertFalse((self.paths.applications / "nimbus-acme-tool.desktop").exists())
        self.assertFalse((self.paths.bin / "tool").is_symlink())
        self.assertFalse((self.app / "launcher" / "run.sh").exists())
        self.assertTrue(outside.exists())
        self.assertTrue(foreign_link.is_symlink())
        self.assertCountEqual(kept, [str(outside), str(foreign_link), str(self.root / "missing")])
        self.assertEqual(len(removed), 3)

    def test_remove_refuses_traversal_through_allowed_folder(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "1"], kind="gui")
        lc = self.mk()
        victim = self.root / "victim.txt"
        victim.write_text("x", encoding="utf-8")
        self.paths.applications.mkdir(parents=True)
        rec.paths["launcher_files"] = [str(self.paths.applications / ".." / ".." / "victim.txt")]
        removed, kept = lc.remove_files(rec)
        self.assertEqual(removed, [])
        self.assertTrue(victim.exists())


class RunnerScriptTests(Base):
    """The generated wrapper really starts the app, from a clean environment."""

    def build(self, plan, rec, **kw):
        lc = launcher.Launcher(launcher.Paths(self.root / "apps_dir", self.root / "bin", self.root / "menu"),
                               windows=False, run=lambda *a, **k: None, opener=lambda u: None, python=PY,
                               which=lambda c: None, **kw)
        lc.create(self.ctx, plan, rec)
        return self.app / "launcher" / "run.sh"

    def env(self, opener_out=None):
        env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV",)}
        if opener_out:
            op = self.root / "opener.sh"
            op.write_text(f'#!/bin/sh\necho "$1" >> {opener_out}\n', encoding="utf-8")
            op.chmod(0o755)
            env["BROWSER"] = f"{op} %s"
        return env

    def test_cli_passes_args_and_loads_dotenv_and_venv(self):
        (self.clone / ".env").write_text("GREETING=hello\n", encoding="utf-8")
        (self.clone / ".venv" / "bin").mkdir(parents=True)
        code = "import os,sys; print(os.environ['GREETING'], sys.argv[1:], os.environ['PATH'].split(os.pathsep)[0])"
        plan, rec = self.rec_plan(argv=[PY, "-c", code], kind="cli")
        script = self.build(plan, rec)
        p = subprocess.run([str(script), "a", "b"], capture_output=True, text=True, env=self.env(), timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("hello ['a', 'b']", p.stdout)
        self.assertIn(str(self.clone / ".venv" / "bin"), p.stdout)
        self.assertNotIn("hello", (self.app / "launcher" / "launch.json").read_text(encoding="utf-8"))  # secrets never in launch.json

    def test_cli_exit_code_passes_through(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "raise SystemExit(7)"], kind="cli")
        self.assertEqual(subprocess.run([str(self.build(plan, rec))], env=self.env(), timeout=30).returncode, 7)

    def test_server_start_open_stop_cycle_shared_with_supervisor(self):
        p = free_port()
        out = self.root / "opened.txt"
        plan, rec = self.rec_plan(argv=[PY, "-c", SERVER_CODE, str(p)], kind="server", port=p, url=f"http://127.0.0.1:{p}/")
        script = self.build(plan, rec)
        runner = self.app / "launcher" / "app_runner.py"
        r = subprocess.run([str(script)], capture_output=True, text=True, env=self.env(out), timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        sup = Supervisor(self.settings.data_dir)
        self.assertTrue(sup.status("acme-tool")["running"])  # the same run.json
        self.assertTrue(verify.port_open(p))
        for _ in range(50):
            if out.exists():
                break
            time.sleep(0.1)
        self.assertIn(f"http://127.0.0.1:{p}/", out.read_text(encoding="utf-8"))
        again = subprocess.run([str(script)], capture_output=True, text=True, env=self.env(out), timeout=30)
        self.assertIn("already running", again.stdout)
        st = subprocess.run([PY, str(runner), "status"], capture_output=True, text=True)
        self.assertEqual((st.returncode, st.stdout.strip()), (0, "running"))
        subprocess.run([PY, str(runner), "stop"], capture_output=True, text=True, timeout=30)
        self.assertFalse(sup.status("acme-tool")["running"])
        self.assertFalse(verify.port_open(p))

    def test_server_that_never_listens_reports_failure(self):
        plan, rec = self.rec_plan(argv=[PY, "-c", "raise SystemExit(1)"], kind="server", port=free_port(), url="http://127.0.0.1:1/")
        r = subprocess.run([str(self.build(plan, rec))], capture_output=True, text=True, env=self.env(), timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("did not open port", r.stdout)


class EndToEndTests(Base):
    """pipeline.run with the real verify.start and launcher.create plugged in."""

    def test_server_app_verified_with_launcher(self):
        p = free_port()
        paths = launcher.Paths(self.root / "apps_dir", self.root / "bin", self.root / "menu")
        opened = []
        lc = launcher.Launcher(paths, windows=False, run=lambda *a, **k: None, opener=opened.append, python=PY,
                               which=lambda c: None)
        interact = Interact(lambda ev, data: threading.Thread(
            target=lambda: interact.answer(data["id"], {"decision": "yes", "opts": {}}), daemon=True).start()
            if ev == "repo_plan" else None)

        def fake_clone(ref, dest):
            dest.mkdir(parents=True)
            (dest / "README.md").write_text("hi", encoding="utf-8")
            (dest / "server.py").write_text(SERVER_CODE, encoding="utf-8")
            return "abc123"

        def make_plan(ref, path, trust, settings):
            return Plan(repo=ref, trust=trust, stack=["python"],
                        steps=[Step(id="s1", stage=Stage.INSTALL, title="noop", argv=[PY, "-c", "print('ok')"], timeout_s=20)],
                        launch=LaunchSpec(argv=[PY, "server.py", str(p)], kind="server", port=p))
        services = Services(clone=fake_clone, plan=make_plan, start=verify.start, launcher=lc.create)
        ctx = pipeline.Ctx(req={"text": "acme/tool"}, settings=self.settings, services=services, interact=interact,
                           registry=Registry(self.settings.data_dir), cancel=self.cancel,
                           progress=lambda **kw: self.log.append(kw))
        self.addCleanup(lambda: Supervisor(self.settings.data_dir).stop("acme-tool"))
        r = pipeline.run(ctx)
        self.assertEqual(r.outcome, "verified", r.summary)
        rec = Registry(self.settings.data_dir).get("acme-tool")
        self.assertEqual(rec.status, "verified")
        self.assertEqual(rec.launch.port, p)
        self.assertEqual(rec.launch.check.kind, "http")
        self.assertTrue(any(f.endswith(".desktop") for f in rec.paths["launcher_files"]))
        self.assertTrue(all(os.path.exists(f) for f in rec.paths["launcher_files"]))
        self.assertEqual(opened, [f"http://127.0.0.1:{p}/"])
        self.assertTrue(Supervisor(self.settings.data_dir).status("acme-tool")["running"])

    def test_broken_app_is_installed_unverified_with_the_reason(self):
        paths = launcher.Paths(self.root / "apps_dir", self.root / "bin", self.root / "menu")
        opened = []
        lc = launcher.Launcher(paths, windows=False, run=lambda *a, **k: None, opener=opened.append, python=PY,
                               which=lambda c: None)
        interact = Interact(lambda ev, data: threading.Thread(
            target=lambda: interact.answer(data["id"], {"decision": "yes", "opts": {}}), daemon=True).start()
            if ev == "repo_plan" else None)

        def fake_clone(ref, dest):
            dest.mkdir(parents=True)
            return "abc123"

        def make_plan(ref, path, trust, settings):
            return Plan(repo=ref, trust=trust, steps=[Step(id="s1", title="noop", argv=[PY, "-c", "pass"], timeout_s=20)],
                        launch=LaunchSpec(argv=[PY, "-c", "import nosuchmodule_xyz"], kind="server", port=free_port()))
        ctx = pipeline.Ctx(req={"text": "acme/tool"}, settings=self.settings,
                           services=Services(clone=fake_clone, plan=make_plan, start=verify.start, launcher=lc.create),
                           interact=interact, registry=Registry(self.settings.data_dir), cancel=self.cancel,
                           progress=lambda **kw: self.log.append(kw))
        r = pipeline.run(ctx)
        self.assertEqual(r.outcome, "installed_unverified")
        self.assertIn("ModuleNotFoundError", r.summary)
        self.assertEqual(opened, [])  # never open a page for an app that did not come up


if __name__ == "__main__":
    unittest.main()
