import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import stat
import tempfile
import unittest
from tests import tmp_profile
import urllib.error
from unittest import mock

import devtools
import memory
import quick
from tests.winpaths import assert_mode  # noqa: E402


def make_project(root, name, files):
    p = os.path.join(root, name)
    os.makedirs(p)
    for fn, text in files.items():
        with open(os.path.join(p, fn), "w") as f:
            f.write(text)
    return p


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "Projects")
        os.makedirs(self.root)
        mem = mock.patch.object(memory, "PATH", os.path.join(self.tmp.name, "memory.json"))
        env = mock.patch.dict(os.environ, {**tmp_profile.profile_env(self.tmp.name),
                                           "XDG_CONFIG_HOME": os.path.join(self.tmp.name, "cfg"),
                                           "APPDATA": os.path.join(self.tmp.name, "cfg"),
                                           "XDG_STATE_HOME": os.path.join(self.tmp.name, "state"),
                                           "LOCALAPPDATA": os.path.join(self.tmp.name, "state")}, clear=False)
        for p in (mem, env, mock.patch.object(devtools, "plat", return_value="linux"),
                  mock.patch.object(devtools, "project_roots", return_value=[self.root])):
            p.start()
            self.addCleanup(p.stop)
        clip = mock.patch.object(quick, "clipboard", return_value="")  # never read the real clipboard
        clip.start()
        self.addCleanup(clip.stop)
        for var in ("GITHUB_TOKEN", "GH_TOKEN", "TMUX", "TERMINAL"):
            os.environ.pop(var, None)
        self.emit = mock.Mock()


class Phrases(unittest.TestCase):
    def test_match(self):
        cases = {
            "any github notifications": "dev_gh_notifications", "check github": "dev_gh_notifications",
            "pr status": "dev_pr_status", "did my checks pass": "dev_pr_status", "how is my pull request 12 doing": "dev_pr_status",
            "open an issue about the login bug": "dev_open_issue", "run my dev server": "dev_server",
            "start the dev server": "dev_server", "explain the last terminal error": "dev_explain_error",
            "why did my build fail": "dev_explain_error", "open nimbus in cursor": "dev_open_project",
            "open project nimbus": "dev_open_project", "docker status": "dev_docker_status",
            "what containers are running": "dev_docker_status", "is docker running": "dev_docker_status",
            "restart container plex": "dev_docker_act", "stop plex container": "dev_docker_act",
            "docker logs for plex": "dev_docker_logs"}
        for phrase, do in cases.items():
            m = quick.match(phrase)
            self.assertTrue(m, phrase)
            self.assertEqual(m[1]["do"], do, phrase)

    def test_not_stolen(self):
        self.assertIsNone(devtools.match("explain this error"))  # the screen route owns that
        self.assertEqual(quick.match("what time is it")[1]["do"], "say_time")
        self.assertEqual(quick.match("what's on my calendar today")[1]["do"], "agenda")

    def test_args(self):
        self.assertEqual(quick.match("restart container plex")[1], {"do": "dev_docker_act", "verb": "restart", "name": "plex"})
        self.assertEqual(quick.match("open nick flix in vs code")[1]["editor"], "vs code")
        self.assertEqual(quick.match("pull request 7 status")[1]["number"], "7")


class Projects(Base):
    def test_find_and_check(self):
        a = make_project(self.root, "NickFlix Website", {"package.json": "{}"})
        make_project(self.root, "Nimbus", {".git": ""})
        os.makedirs(os.path.join(self.root, "group"))
        c = make_project(os.path.join(self.root, "group"), "deep-app", {"Cargo.toml": ""})
        self.assertEqual(devtools.find_projects("nick flix")[0], a)
        self.assertEqual(devtools.find_projects("deep app")[0], c)
        self.assertEqual(devtools.check_project("nimbus"), os.path.join(self.root, "Nimbus"))
        self.assertEqual(devtools.check_project(a), a)
        with self.assertRaises(ValueError):
            devtools.check_project("nothing here")

    def test_asks_for_project_then_remembers(self):
        with self.assertRaises(quick.NeedInfo) as cm:
            quick.run({"do": "dev_server", "project": ""}, self.emit)
        self.assertEqual(cm.exception.slot, "dev_project")
        p = make_project(self.root, "site", {"index.html": ""})
        self.assertEqual(quick.answer_slot("dev_project", "site"), p)
        self.assertEqual(devtools.current_project(), p)


class Editors(Base):
    def test_open_project_linux(self):
        p = make_project(self.root, "Nimbus", {".git": ""})
        with mock.patch.object(devtools, "editor_binary", side_effect=lambda e: "/bin/" + e), \
                mock.patch.object(devtools, "spawn") as sp:
            r = devtools.open_project("nimbus", "cursor", {})
        sp.assert_called_once_with(["/bin/cursor", p])
        self.assertIn("Cursor", r["say"])
        self.assertEqual(devtools.current_project(), p)

    def test_windows_cmd_shim(self):
        with mock.patch.object(devtools, "plat", return_value="win"), \
                mock.patch.object(devtools, "which", return_value=r"C:\x\code.cmd"):
            self.assertEqual(devtools.editor_argv("code", r"D:\p"), ["cmd", "/c", r"C:\x\code.cmd", r"D:\p"])

    def test_windows_cmd_shim_refuses_shell_characters(self):
        with mock.patch.object(devtools, "plat", return_value="win"), \
                mock.patch.object(devtools, "which", return_value=r"C:\x\code.cmd"):
            self.assertIsNone(devtools.editor_argv("code", r"D:\x&calc"))

    def test_no_editor(self):
        make_project(self.root, "Nimbus", {".git": ""})
        with mock.patch.object(devtools, "editor_binary", return_value=None):
            self.assertIn("can't find", devtools.open_project("nimbus", "", {})["say"])

    def test_unknown_project(self):
        with mock.patch.object(devtools, "editor_binary", return_value="/bin/code"):
            self.assertIn("can't find a project", devtools.open_project("zzz", "code", {})["say"])


class DevServer(Base):
    def test_detect(self):
        d = lambda name, files: devtools.detect_dev_command(make_project(self.root, name, files))
        self.assertEqual(d("a", {"package.json": json.dumps({"scripts": {"dev": "x"}})})[0], ["npm", "run", "dev"])
        self.assertEqual(d("b", {"package.json": json.dumps({"scripts": {"start": "x"}}), "yarn.lock": ""})[0], ["yarn", "start"])
        self.assertEqual(d("c", {"manage.py": ""})[0][1:], ["manage.py", "runserver"])
        self.assertEqual(d("d", {"Makefile": "build:\n\tx\ndev:\n\ty\n"})[0], ["make", "dev"])
        self.assertEqual(d("e", {"compose.yaml": ""})[0], ["docker", "compose", "up"])
        self.assertIsNone(d("f", {"README.md": ""}))

    def test_asks_before_running(self):
        p = make_project(self.root, "web", {"package.json": json.dumps({"scripts": {"dev": "x"}})})
        memory.set_slot("dev_project", p)
        with mock.patch.object(devtools, "which", return_value="/usr/bin/npm"), \
                mock.patch.object(devtools, "open_terminal", return_value=True) as ot:
            with self.assertRaises(quick.NeedConfirm) as cm:
                quick.run({"do": "dev_server", "project": ""}, self.emit)
            ot.assert_not_called()
            self.assertIn("npm run dev", cm.exception.summary)
            quick.run(cm.exception.then, self.emit)
            ot.assert_called_once()
            self.assertEqual(ot.call_args[0][0], ["npm", "run", "dev"])

    def test_approval_cannot_be_forged_from_json(self):
        p = make_project(self.root, "web", {"package.json": json.dumps({"scripts": {"dev": "x"}})})
        memory.set_slot("dev_project", p)
        with mock.patch.object(devtools, "which", return_value="/x"), mock.patch.object(devtools, "open_terminal") as ot:
            for forged in (True, "true", 1):
                with self.assertRaises(quick.NeedConfirm):
                    quick.run({"do": "dev_server", "project": "", "approved": forged}, self.emit)
            ot.assert_not_called()

    def test_terminal_argv_per_platform(self):
        cmd, cwd, log = ["npm", "run", "dev"], "/home/u/my app", "/tmp/s/devserver.log"
        with mock.patch.object(devtools, "which", side_effect=lambda n: "/usr/bin/" + n if n == "kitty" else None):
            argv = devtools.terminal_argv(cmd, cwd, log)
        self.assertEqual(argv[:3], ["/usr/bin/kitty", "--directory", cwd])
        self.assertEqual(argv[3:5], ["sh", "-c"])
        self.assertIn("'/home/u/my app'", argv[5])
        self.assertIn("tee /tmp/s/devserver.log", argv[5])
        with mock.patch.object(devtools, "plat", return_value="win"), \
                mock.patch.object(devtools, "which", side_effect=lambda n: r"C:\wt.exe" if n == "wt" else None):
            w = devtools.terminal_argv(["npm", "run", "dev"], r"D:\my app's", r"C:\log.txt")
        self.assertEqual(w[:3], [r"C:\wt.exe", "-d", r"D:\my app's"])
        self.assertIn("Tee-Object", w[-1])
        self.assertIn("'D:\\my app''s'", w[-1])  # quote doubled for PowerShell
        with mock.patch.object(devtools, "plat", return_value="mac"):
            m = devtools.terminal_argv(cmd, cwd, log)
        self.assertEqual(m[0], "osascript")
        with mock.patch.object(devtools, "which", return_value=None):
            self.assertIsNone(devtools.terminal_argv(cmd, cwd, log))

    def test_no_terminal_degrades(self):
        p = make_project(self.root, "web", {"package.json": json.dumps({"scripts": {"dev": "x"}})})
        memory.set_slot("dev_project", p)
        with mock.patch.object(devtools, "which", side_effect=lambda n: "/usr/bin/npm" if n == "npm" else None):
            r = devtools.start_dev_server({"do": "dev_server", "approved": devtools.APPROVED})
        self.assertIn("terminal", r["say"])

    def test_windows_paths(self):
        with mock.patch.object(devtools, "plat", return_value="win"), \
                mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\u\AppData\Roaming", "LOCALAPPDATA": r"C:\L"}):
            self.assertTrue(devtools.config_dir().endswith("nimbus"))
            self.assertIn("state", devtools.state_dir())
            self.assertEqual(devtools._flags(), {"creationflags": 0x08000000})


class ExplainErrors(Base):
    PY = ("Starting\nTraceback (most recent call last):\n  File \"app.py\", line 3, in <module>\n    import flask\n"
          "ModuleNotFoundError: No module named 'flask'\n")

    def test_extract_python(self):
        ex = devtools.extract_error(self.PY)
        self.assertTrue(ex[0].startswith("Traceback"))
        what, fix = devtools.explain(ex)
        self.assertIn("flask", what)
        self.assertIn("pip install flask", fix)

    def test_extract_ansi_node(self):
        out = "\x1b[31mError: listen EADDRINUSE: address already in use :::3000\x1b[0m\n    at Server.setupListenHandle\n"
        ex = devtools.extract_error(out)
        self.assertNotIn("\x1b", "".join(ex))
        what, fix = devtools.explain(ex)
        self.assertIn("port", what)
        self.assertIn("3000", fix)
        with mock.patch.object(devtools, "plat", return_value="win"):
            self.assertIn("netstat", devtools.explain(ex)[1])

    def test_unknown_error_and_clean_output(self):
        self.assertEqual(devtools.extract_error("all good\nlistening on 3000\n"), [])
        what, fix = devtools.explain(["boom: it failed weirdly"])
        self.assertIn("failed weirdly", what)
        self.assertIn("Claude", fix)

    def test_reads_dev_log_then_clipboard(self):
        self.assertEqual(devtools.explain_last_error()["card"]["title"], "No error found")
        log = devtools.dev_log()
        os.makedirs(os.path.dirname(log))
        with open(log, "w") as f:
            f.write(self.PY)
        r = devtools.explain_last_error()
        self.assertIn("flask", r["say"])
        self.assertIn("dev server log", " ".join(r["card"]["items"]))
        os.remove(log)
        with mock.patch.object(quick, "clipboard", return_value="npm ERR! code ERESOLVE\nnpm ERR! conflict"):
            self.assertIn("legacy-peer-deps", devtools.explain_last_error()["say"])

    def test_tmux(self):
        with mock.patch.dict(os.environ, {"TMUX": "1"}), mock.patch.object(devtools, "which", return_value="/usr/bin/tmux"), \
                mock.patch.object(devtools, "run_cmd", return_value=(0, self.PY, "")):
            self.assertEqual(devtools.last_terminal_output()[0], "your tmux pane")


class GitHub(Base):
    def test_token_file_is_private(self):
        path = devtools.save_token("ghp_secret")
        assert_mode(self, path, 0o600)
        self.assertEqual(devtools.github_token(), "ghp_secret")
        os.chmod(path, 0o644)
        devtools.github_token()
        assert_mode(self, path, 0o600)

    def test_needs_setup(self):
        with mock.patch.object(devtools, "which", return_value=None):
            with self.assertRaises(devtools.NotSetUp):
                devtools.github_token()
            r = quick.run({"do": "dev_gh_notifications"}, self.emit)
        self.assertIn("one-time", r)
        card = self.emit.call_args_list[0][0][1]
        self.assertNotIn("ghp_", json.dumps(card))

    def test_gh_cli_token_fallback(self):
        with mock.patch.object(devtools, "which", return_value="/usr/bin/gh"), \
                mock.patch.object(devtools, "run_cmd", return_value=(0, "gho_x\n", "")):
            self.assertEqual(devtools.github_token(), "gho_x")

    def test_notifications(self):
        data = [{"repository": {"full_name": "me/app"}, "subject": {"title": "Fix it"}, "reason": "review_requested"}]
        with mock.patch.object(devtools, "github_token", return_value="t"), mock.patch.object(devtools, "_http_json", return_value=data):
            r = devtools.notifications()
        self.assertIn("1 unread", r["say"])
        self.assertIn("review requested", r["card"]["items"][0])
        with mock.patch.object(devtools, "github_token", return_value="t"), mock.patch.object(devtools, "_http_json", return_value=[]):
            self.assertIn("No unread", devtools.notifications()["say"])

    def test_http_errors_hide_the_token(self):
        err = urllib.error.HTTPError("u", 401, "no", {}, None)
        with mock.patch.object(devtools, "github_token", return_value="ghp_top"), mock.patch.object(devtools, "_http_json", side_effect=err):
            with self.assertRaises(RuntimeError) as cm:
                devtools.api("/x")
        self.assertNotIn("ghp_top", str(cm.exception))
        with mock.patch.object(devtools, "github_token", return_value="t"), \
                mock.patch.object(devtools, "_http_json", side_effect=urllib.error.URLError("down")):
            with self.assertRaisesRegex(RuntimeError, "reach GitHub"):
                devtools.api("/x")

    def test_remote_parsing(self):
        for url, want in (("git@github.com:Nicolaslahri/Nimbus.git", ("Nicolaslahri", "Nimbus")),
                          ("https://github.com/a/b", ("a", "b")), ("https://gitlab.com/a/b.git", None)):
            with mock.patch.object(devtools, "_git", return_value=url):
                self.assertEqual(devtools.git_remote("/p"), want)

    def test_pr_status(self):
        memory.set_slot("dev_project", self.root)
        pr = {"number": 7, "title": "Add thing", "html_url": "https://github.com/a/b/pull/7", "draft": False,
              "mergeable_state": "blocked", "head": {"sha": "abc"}}
        runs = {"check_runs": [{"status": "completed", "conclusion": "success"}, {"status": "completed", "conclusion": "failure"},
                               {"status": "in_progress", "conclusion": None}]}
        reviews = [{"user": {"login": "x"}, "state": "APPROVED"}, {"user": {"login": "y"}, "state": "CHANGES_REQUESTED"}]

        def fake(path):
            if "check-runs" in path:
                return runs
            if path.endswith("/reviews?per_page=50"):
                return reviews
            if "/pulls/7" in path:
                return pr
            return [{"number": 7}]
        with mock.patch.object(devtools, "_git", side_effect=lambda p, *a: "git@github.com:a/b.git" if a[0] == "remote" else "feat"), \
                mock.patch.object(devtools, "api", side_effect=fake):
            r = devtools.pr_status()
        self.assertIn("checks failing", r["say"])
        self.assertIn("changes requested", r["say"])
        self.assertEqual(r["card"]["items"][0], "Checks: 1 passed, 1 failing, 1 running")

    def test_pr_none_and_issue_url(self):
        memory.set_slot("dev_project", self.root)
        with mock.patch.object(devtools, "_git", side_effect=lambda p, *a: "git@github.com:a/b.git" if a[0] == "remote" else "main"), \
                mock.patch.object(devtools, "api", return_value=[]):
            self.assertIn("No open pull request", devtools.pr_status()["say"])
        self.assertEqual(devtools.issue_url("a", "b", "Login & logout"), "https://github.com/a/b/issues/new?title=Login+%26+logout")
        with mock.patch.object(devtools, "_git", side_effect=lambda p, *a: "git@github.com:a/b.git"), mock.patch.object(devtools, "open_url") as ou:
            devtools.run({"do": "dev_open_issue", "title": "login bug"}, self.emit)
        self.assertEqual(ou.call_args[0][0], "https://github.com/a/b/issues/new?title=Login+bug")


class Docker(Base):
    PS = "\n".join(json.dumps(d) for d in [
        {"Names": "plex", "Image": "plexinc/pms", "State": "running", "Status": "Up 3 days", "ID": "a1"},
        {"Names": "db", "Image": "postgres", "State": "running", "Status": "Up 1 hour (unhealthy)", "ID": "b2"},
        {"Names": "old-job", "Image": "x", "State": "exited", "Status": "Exited (1) 2 days ago", "ID": "c3"},
        {"Names": "plex-meta", "Image": "x", "State": "exited", "Status": "Exited (0) 1 day ago", "ID": "d4"}])

    def run_ok(self, argv, **kw):
        return (0, self.PS, "")

    def test_status(self):
        with mock.patch.object(devtools, "which", return_value="/usr/bin/docker"), mock.patch.object(devtools, "run_cmd", side_effect=self.run_ok):
            r = devtools.docker_status()
        self.assertIn("2 of 4 containers running", r["say"])
        self.assertIn("db", r["say"])
        self.assertIn("old-job", r["say"])
        self.assertNotIn("plex-meta", r["say"].split("problems")[1])

    def test_not_installed_and_not_running(self):
        with mock.patch.object(devtools, "which", return_value=None):
            with self.assertRaises(RuntimeError):
                devtools.docker_list()
        with mock.patch.object(devtools, "which", return_value="/usr/bin/docker"), \
                mock.patch.object(devtools, "run_cmd", return_value=(1, "", "Cannot connect to the Docker daemon at unix:///var/run/docker.sock")):
            with self.assertRaisesRegex(RuntimeError, "isn't running"):
                devtools.docker_list()

    def test_stop_asks_first_and_uses_listed_id(self):
        calls = []

        def fake(argv, **kw):
            calls.append(argv)
            return (0, self.PS, "")
        with mock.patch.object(devtools, "which", return_value="/usr/bin/docker"), mock.patch.object(devtools, "run_cmd", side_effect=fake):
            with self.assertRaises(quick.NeedConfirm) as cm:
                quick.run({"do": "dev_docker_act", "verb": "restart", "name": "db"}, self.emit)
            self.assertFalse([c for c in calls if c[1] == "restart"])
            quick.run(cm.exception.then, self.emit)
        self.assertIn(["/usr/bin/docker", "restart", "b2"], calls)

    def test_ambiguous_and_injection_names(self):
        with mock.patch.object(devtools, "which", return_value="/usr/bin/docker"), mock.patch.object(devtools, "run_cmd", side_effect=self.run_ok):
            with self.assertRaises(quick.NeedConfirm) as cm:  # plex and plex-meta: the exact name wins
                devtools.docker_action("stop", "plex", {})
            self.assertIn("plex?", cm.exception.summary)
            r = devtools.docker_action("start", "pl", {})  # a prefix of two names is ambiguous
            self.assertIn("can't tell", r["say"])
        with mock.patch.object(devtools, "which", return_value="/usr/bin/docker"), mock.patch.object(devtools, "run_cmd", side_effect=self.run_ok):
            r = devtools.docker_action("stop", "x; rm -rf ~", {})
        self.assertIn("can't tell", r["say"])


if __name__ == "__main__":
    unittest.main()
