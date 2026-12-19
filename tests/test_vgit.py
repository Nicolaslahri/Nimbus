"""Voice git: phrases, the commit flow with a preview and confirm, and gh calls against a stubbed gh."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import vgit  # noqa: E402

REAL_EXEC = vgit._exec
ENV = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@x",
       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


def put(path, text, mode="w"):
    with open(path, mode) as f:
        f.write(text)


def sh(repo, *a):
    return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, env={**os.environ, **ENV}, check=True).stdout


def make_repo(td, name="proj", commit=True):
    repo = os.path.realpath(os.path.join(td, name))
    os.makedirs(repo)
    sh(repo, "init", "-q", "-b", "main")
    sh(repo, "config", "user.name", "T")
    sh(repo, "config", "user.email", "t@x")
    if commit:
        with open(os.path.join(repo, "a.txt"), "w") as f:
            f.write("one\n")
        sh(repo, "add", "-A")
        sh(repo, "commit", "-q", "-m", "first")
    return repo


class FakeGh:
    """Stands in for the gh command: maps an argument prefix to (code, stdout, stderr)."""

    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, argv, cwd=None, stdin=None, timeout=30, env=None):
        if argv[0] != "gh":
            return REAL_EXEC(argv, cwd=cwd, stdin=stdin, timeout=timeout, env={**ENV, **(env or {})})
        self.calls.append(argv[1:])
        key = " ".join(argv[1:3])
        for k, v in self.table.items():
            if key.startswith(k):
                return v(argv) if callable(v) else v
        return 1, "", "unexpected gh " + key


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.events = []
        self.emit = lambda ev, d: self.events.append((ev, d))
        self.asked = []
        self.answer = True
        vgit._LAST_REPO.clear()
        vgit.WATCHES.clear()

    def ctx(self, repo, draft=lambda p: None, **cfg):
        def confirm(s):
            self.asked.append(s)
            return self.answer
        return vgit.Ctx(window={"title": repo}, confirm=confirm, draft=draft, config=cfg, pid=0)

    def said(self):
        return [d for ev, d in self.events if ev == "say"]

    def cards(self):
        return [d for ev, d in self.events if ev == "card"]


class Phrases(unittest.TestCase):
    def test_matches(self):
        cases = {
            "git status": "status", "what's the git status": "status",
            "stage all and commit": "commit", "commit everything": "commit", "Nimbus, please commit my changes": "commit",
            "new branch for the login fix": "branch", "create a branch called dark mode": "branch",
            "stash": "stash", "stash my changes": "stash", "git stash pop": "stash_pop",
            "push": None, "git push": "push", "push this branch": "push",
            "open a PR": "open_pr", "open a pull request": "open_pr", "open a draft PR": None,
            "what PRs need my review": "review_queue", "is CI green": "ci", "is ci green on this branch?": "ci",
            "summarise this PR": "pr_summary", "summarize PR 42": "pr_summary",
            "why did CI fail": "ci_log", "show the failing job log": "ci_log",
            "merge this PR": "merge", "merge PR 7": "merge", "watch this PR's checks": "watch", "watch ci": "watch",
            "stop watching": "unwatch",
        }
        for text, want in cases.items():
            m = vgit.match(text)
            self.assertEqual(m[1]["what"] if m else None, want, text)

    def test_not_hijacked(self):
        for t in ("what time is it", "push the button", "open spotify", "stage a play", "commit to memory",
                  "branch out", "merge these two paragraphs", "status", "play music"):
            self.assertIsNone(vgit.match(t), t)

    def test_args(self):
        self.assertEqual(vgit.match("stage all and commit")[1]["all"], True)
        self.assertEqual(vgit.match("git commit")[1]["all"], False)
        self.assertEqual(vgit.match("commit all changes saying fix typo")[1]["message"], "fix typo")
        self.assertEqual(vgit.match("new branch for the login fix")[1]["topic"], "login fix")
        self.assertEqual(vgit.match("summarize PR 42")[1]["number"], "42")
        self.assertEqual(vgit.match("open a pull request to develop")[1]["base"], "develop")


class RepoFinding(Base):
    def test_title_path_and_last_repo(self):
        repo = make_repo(self.td.name)
        sub = os.path.join(repo, "sub")
        os.makedirs(sub)
        ctx = vgit.Ctx(window={"title": f"user@host: {sub}"}, pid=0)
        self.assertEqual(vgit.find_repo(ctx), repo)
        # nothing in the title now: falls back to the repo used last
        self.assertEqual(vgit.find_repo(vgit.Ctx(window={"title": "Firefox"}, pid=0)), repo)

    def test_process_cwd_deepest_first(self):
        repo = make_repo(self.td.name)
        with mock.patch.object(vgit, "proc_cwds", return_value=["/nonexistent", repo]):
            self.assertEqual(vgit.find_repo(vgit.Ctx(window={}, pid=123)), repo)

    def test_no_repo_is_a_clear_error(self):
        with self.assertRaises(vgit.VGitError) as e:
            vgit.find_repo(vgit.Ctx(window={"title": "Spotify"}, pid=0))
        self.assertIn("which repo", str(e.exception))


class CommitFlow(Base):
    def test_commit_preview_confirm_yes(self):
        repo = make_repo(self.td.name)
        put(os.path.join(repo, "a.txt"), "two\n", "a")
        put(os.path.join(repo, "new.py"), "print(1)\n", "w")
        seen = {}
        with mock.patch.object(vgit, "_exec", FakeGh({})):
            said = vgit.run({"what": "commit", "all": True}, self.emit,
                            self.ctx(repo, draft=lambda p: seen.setdefault("p", p) and "Add new.py and extend a.txt\n\nSmall change."))
        self.assertTrue(said.startswith("Committed"))
        card = self.cards()[0]
        self.assertTrue(card["preview"])
        self.assertIn("new.py", card["text"])  # the untracked file is in the stat before anything is staged
        self.assertIn("Add new.py and extend a.txt", card["text"])
        self.assertIn("+print(1)", seen["p"])   # the model saw the patch, including the new file
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(sh(repo, "log", "-1", "--pretty=%s").strip(), "Add new.py and extend a.txt")
        self.assertEqual(sh(repo, "status", "--porcelain").strip(), "")

    def test_confirm_no_leaves_repo_untouched(self):
        repo = make_repo(self.td.name)
        put(os.path.join(repo, "a.txt"), "two\n", "a")
        self.answer = False
        vgit.run({"what": "commit", "all": True}, self.emit, self.ctx(repo))
        self.assertEqual(sh(repo, "rev-list", "--count", "HEAD").strip(), "1")
        self.assertEqual(sh(repo, "diff", "--cached", "--name-only").strip(), "")  # nothing got staged either
        self.assertIn("not committing", self.said()[-1])

    def test_fallback_message_without_model(self):
        repo = make_repo(self.td.name)
        put(os.path.join(repo, "b.txt"), "x\n", "w")
        vgit.run({"what": "commit", "all": True}, self.emit, self.ctx(repo))
        self.assertEqual(sh(repo, "log", "-1", "--pretty=%s").strip(), "Update b.txt")

    def test_given_message_and_staged_only(self):
        repo = make_repo(self.td.name)
        put(os.path.join(repo, "a.txt"), "two\n", "a")
        put(os.path.join(repo, "other.txt"), "x\n", "w")
        sh(repo, "add", "a.txt")
        vgit.run({"what": "commit", "all": False, "message": "fix the thing"}, self.emit, self.ctx(repo))
        self.assertEqual(sh(repo, "log", "-1", "--pretty=%s").strip(), "Fix the thing")
        self.assertEqual(sh(repo, "status", "--porcelain").strip(), "?? other.txt")

    def test_clean_tree_and_nothing_staged(self):
        repo = make_repo(self.td.name)
        self.assertIn("Nothing to commit", vgit.run({"what": "commit", "all": True}, self.emit, self.ctx(repo)))
        put(os.path.join(repo, "n.txt"), "x\n", "w")
        self.assertIn("Nothing is staged", vgit.run({"what": "commit", "all": False}, self.emit, self.ctx(repo)))
        self.assertEqual(self.asked, [])

    def test_secret_file_hidden_from_model_and_flagged(self):
        repo = make_repo(self.td.name)
        put(os.path.join(repo, ".env"), "API_KEY=hunter2hunter2\n", "w")
        put(os.path.join(repo, "ok.py"), "x = 1\n", "w")
        prompts = []
        vgit.run({"what": "commit", "all": True}, self.emit, self.ctx(repo, draft=lambda p: prompts.append(p) or "Add files"))
        self.assertNotIn("hunter2", prompts[0])
        self.assertIn("x = 1", prompts[0])
        self.assertIn("secrets", self.cards()[0]["text"])
        self.assertIn(".env", self.asked[0])

    def test_hook_failure_is_reported(self):
        repo = make_repo(self.td.name)
        hook = os.path.join(repo, ".git", "hooks", "pre-commit")
        put(hook, "#!/bin/sh\necho lint failed >&2\nexit 1\n", "w")
        os.chmod(hook, 0o755)
        put(os.path.join(repo, "b.txt"), "x\n", "w")
        with self.assertRaises(vgit.VGitError) as e:
            vgit.run({"what": "commit", "all": True}, self.emit, self.ctx(repo))
        self.assertIn("lint failed", str(e.exception))

    def test_messages_cleaned(self):
        self.assertEqual(vgit.clean_message("```\nFix bug.\n```"), "Fix bug.")
        self.assertEqual(vgit.clean_message("Here is the commit message:\nAdd x"), "Add x")
        self.assertEqual(len(vgit.clean_message("x" * 200).splitlines()[0]), 72)
        self.assertEqual(vgit.clean_message(None), "")


class BranchStashPush(Base):
    def test_branch_stash_status(self):
        repo = make_repo(self.td.name)
        put(os.path.join(repo, "a.txt"), "two\n", "a")
        said = vgit.run({"what": "branch", "topic": "the Login fix!"}, self.emit, self.ctx(repo))
        self.assertIn("the-login-fix", said)
        self.assertEqual(sh(repo, "rev-parse", "--abbrev-ref", "HEAD").strip(), "the-login-fix")
        with self.assertRaises(vgit.VGitError):
            vgit.run({"what": "branch", "topic": "the login fix"}, self.emit, self.ctx(repo))
        self.assertIn("1 changed", vgit.run({"what": "status"}, self.emit, self.ctx(repo)))
        self.assertIn("Stashed 1", vgit.run({"what": "stash"}, self.emit, self.ctx(repo)))
        self.assertEqual(sh(repo, "status", "--porcelain").strip(), "")
        self.assertIn("restored", vgit.run({"what": "stash_pop"}, self.emit, self.ctx(repo)))
        self.assertIn("nothing in the stash", vgit.run({"what": "stash_pop"}, self.emit, self.ctx(repo)))

    def test_branch_prefix(self):
        repo = make_repo(self.td.name)
        vgit.run({"what": "branch", "topic": "x y"}, self.emit, self.ctx(repo, branch_prefix="nick/"))
        self.assertEqual(sh(repo, "rev-parse", "--abbrev-ref", "HEAD").strip(), "nick/x-y")

    def test_push_needs_confirm_and_never_forces(self):
        repo = make_repo(self.td.name)
        remote = os.path.join(self.td.name, "remote.git")
        subprocess.run(["git", "init", "-q", "--bare", remote], check=True)
        sh(repo, "remote", "add", "origin", remote)
        self.answer = False
        vgit.run({"what": "push"}, self.emit, self.ctx(repo))
        self.assertEqual(subprocess.run(["git", "-C", remote, "branch"], capture_output=True, text=True).stdout.strip(), "")
        self.assertIn("main branch", self.asked[0])
        self.answer = True
        self.assertEqual(vgit.run({"what": "push"}, self.emit, self.ctx(repo)), "Pushed main")
        self.assertIn("main", subprocess.run(["git", "-C", remote, "branch"], capture_output=True, text=True).stdout)
        self.assertIn("up to date", vgit.run({"what": "push"}, self.emit, self.ctx(repo)))


PR = {"number": 7, "title": "Add dark mode", "body": "Adds it", "author": {"login": "ann"}, "state": "OPEN", "isDraft": False,
      "additions": 10, "deletions": 2, "changedFiles": 3, "reviewDecision": "APPROVED", "mergeable": "MERGEABLE",
      "url": "https://github.com/o/r/pull/7", "headRefName": "dark", "baseRefName": "main",
      "statusCheckRollup": [{"name": "build", "conclusion": "SUCCESS"}, {"name": "lint", "conclusion": "SUCCESS"}]}


class GitHub(Base):
    def repo(self):
        self.n = getattr(self, "n", 0) + 1
        return make_repo(self.td.name, f"proj{self.n}")

    def test_open_pr_pushes_then_creates_after_confirm(self):
        repo = self.repo()
        remote = os.path.join(self.td.name, "remote.git")
        subprocess.run(["git", "init", "-q", "--bare", remote], check=True)
        sh(repo, "remote", "add", "origin", remote)
        sh(repo, "push", "-q", "-u", "origin", "main")
        sh(repo, "switch", "-q", "-c", "dark")
        put(os.path.join(repo, "d.txt"), "d\n", "w")
        sh(repo, "add", "-A")
        sh(repo, "commit", "-q", "-m", "Add dark theme")
        gh = FakeGh({"pr view": (1, "", "no pull requests found for branch"), "--version": (0, "gh 2", ""),
                     "pr create": (0, "https://github.com/o/r/pull/9\n", "")})
        with mock.patch.object(vgit, "_exec", gh):
            vgit.run({"what": "open_pr"}, self.emit, self.ctx(repo, draft=lambda p: "Dark theme\n\nAdds a dark theme."))
        create = next(c for c in gh.calls if c[:2] == ["pr", "create"])
        self.assertEqual(create[create.index("--title") + 1], "Dark theme")
        self.assertIn("push dark", self.asked[0].lower())
        self.assertIn("dark", subprocess.run(["git", "-C", remote, "branch"], capture_output=True, text=True).stdout)
        self.assertEqual(self.cards()[-1]["url"], "https://github.com/o/r/pull/9")

    def test_open_pr_declined_does_nothing(self):
        repo = self.repo()
        sh(repo, "switch", "-q", "-c", "dark")
        put(os.path.join(repo, "d.txt"), "d\n", "w")
        sh(repo, "add", "-A")
        sh(repo, "commit", "-q", "-m", "x")
        self.answer = False
        gh = FakeGh({"pr view": (1, "", "no pull requests found"), "--version": (0, "gh", "")})
        with mock.patch.object(vgit, "_exec", gh):
            vgit.run({"what": "open_pr"}, self.emit, self.ctx(repo))
        self.assertFalse([c for c in gh.calls if c[:2] == ["pr", "create"]])

    def test_open_pr_on_main_refused(self):
        repo = self.repo()
        with mock.patch.object(vgit, "_exec", FakeGh({})):
            with self.assertRaises(vgit.VGitError):
                vgit.run({"what": "open_pr"}, self.emit, self.ctx(repo))

    def test_review_queue(self):
        rows = [{"number": 3, "title": "Fix cache", "repository": {"name": "r"}, "url": "u", "author": {"login": "bo"}}]
        with mock.patch.object(vgit, "_exec", FakeGh({"search prs": (0, json.dumps(rows), "")})):
            said = vgit.run({"what": "review_queue"}, self.emit, self.ctx(self.repo()))
        self.assertIn("1 pull request need", said)
        self.assertIn("Fix cache", said)
        with mock.patch.object(vgit, "_exec", FakeGh({"search prs": (0, "[]", "")})):
            self.assertIn("No pull requests", vgit.run({"what": "review_queue"}, self.emit, self.ctx(self.repo())))

    def test_ci_failing_pending_green_and_no_pr(self):
        repo = self.repo()
        for rows, code, want in [([{"name": "t", "bucket": "fail"}, {"name": "b", "bucket": "pass"}], 1, "1 failing: t"),
                                 ([{"name": "t", "bucket": "pending"}], 8, "still running"),
                                 ([{"name": "t", "bucket": "pass"}], 0, "All 1 checks passed")]:
            with mock.patch.object(vgit, "_exec", FakeGh({"pr checks": (code, json.dumps(rows), "")})):
                self.assertIn(want, vgit.run({"what": "ci"}, self.emit, self.ctx(repo)))
        gh = FakeGh({"pr checks": (1, "", "no pull requests found for branch main"),
                     "run list": (0, json.dumps([{"status": "completed", "conclusion": "success", "name": "ci"}]), "")})
        with mock.patch.object(vgit, "_exec", gh):
            self.assertIn("All 1 checks passed", vgit.run({"what": "ci"}, self.emit, self.ctx(repo)))

    def test_ci_log_tail_redacts(self):
        log = "\n".join(f"job\tstep\t2026-01-01T00:00:0{i % 10}.0Z line {i}" for i in range(100)) + \
              "\njob\tstep\t2026-01-01T00:01:00.0Z Error: token=abc123secretvalue failed"
        gh = FakeGh({"run list": (0, json.dumps([{"databaseId": 5, "name": "tests", "url": "u", "displayTitle": "t"}]), ""),
                     "run view": (0, log, "")})
        with mock.patch.object(vgit, "_exec", gh):
            said = vgit.run({"what": "ci_log"}, self.emit, self.ctx(self.repo()))
        card = self.cards()[-1]
        self.assertNotIn("abc123secretvalue", card["text"])
        self.assertNotIn("abc123secretvalue", said)
        self.assertLessEqual(len(card["text"].splitlines()), vgit.LOG_TAIL)
        self.assertIn("line 99", card["text"])
        self.assertNotIn("line 10\n", card["text"])

    def test_pr_summary_uses_model_and_degrades(self):
        gh = FakeGh({"pr view": (0, json.dumps(PR), ""), "pr diff": (0, "diff --git a/x b/x\n+hi\n", "")})
        with mock.patch.object(vgit, "_exec", gh):
            said = vgit.run({"what": "pr_summary"}, self.emit, self.ctx(self.repo(), draft=lambda p: "Adds a dark theme. Low risk."))
            self.assertEqual(said, "Adds a dark theme. Low risk.")
            said = vgit.run({"what": "pr_summary", "number": "7"}, self.emit, self.ctx(self.repo()))
        self.assertIn("Add dark mode", said)
        self.assertIn("All 2 checks passed", said)

    def test_merge_confirm_gates_and_warns(self):
        repo = self.repo()
        bad = dict(PR, statusCheckRollup=[{"name": "build", "conclusion": "FAILURE"}])
        gh = FakeGh({"pr view": (0, json.dumps(bad), ""), "pr merge": (0, "", "")})
        self.answer = False
        with mock.patch.object(vgit, "_exec", gh):
            vgit.run({"what": "merge"}, self.emit, self.ctx(repo))
            self.assertFalse([c for c in gh.calls if c[:2] == ["pr", "merge"]])
            self.assertIn("1 failing", self.asked[0])
            self.answer = True
            vgit.run({"what": "merge"}, self.emit, self.ctx(repo))
        merge = next(c for c in gh.calls if c[:2] == ["pr", "merge"])
        self.assertIn("--squash", merge)
        self.assertNotIn("--admin", merge)

    def test_merge_refuses_draft_conflicts_closed(self):
        repo = self.repo()
        for patch, word in [({"isDraft": True}, "draft"), ({"mergeable": "CONFLICTING"}, "conflicts"), ({"state": "MERGED"}, "merged")]:
            with mock.patch.object(vgit, "_exec", FakeGh({"pr view": (0, json.dumps(dict(PR, **patch)), "")})):
                with self.assertRaises(vgit.VGitError) as e:
                    vgit.run({"what": "merge"}, self.emit, self.ctx(repo))
            self.assertIn(word, str(e.exception))
        self.assertEqual(self.asked, [])

    def test_gh_missing_and_signed_out(self):
        repo = self.repo()
        with mock.patch.object(vgit, "_exec", FakeGh({"search prs": (127, "", "gh: not found")})):
            with self.assertRaises(vgit.VGitError) as e:
                vgit.run({"what": "review_queue"}, self.emit, self.ctx(repo))
        self.assertIn("isn't installed", str(e.exception))
        with mock.patch.object(vgit, "_exec", FakeGh({"search prs": (4, "", "To get started with GitHub CLI, please run: gh auth login")})):
            with self.assertRaises(vgit.VGitError) as e:
                vgit.run({"what": "review_queue"}, self.emit, self.ctx(repo))
        self.assertIn("gh auth login", str(e.exception))

    def test_watch_announces_when_checks_finish(self):
        repo = self.repo()
        pending = dict(PR, statusCheckRollup=[{"name": "b", "status": "IN_PROGRESS"}])
        state = {"pr": pending}
        gh = FakeGh({"pr view": lambda argv: (0, json.dumps(state["pr"]), "")})
        notes = []
        ctx = self.ctx(repo, no_poll=True)
        ctx.notify = lambda t, b: notes.append((t, b))
        with mock.patch.object(vgit, "_exec", gh):
            vgit.run({"what": "watch"}, self.emit, ctx)
            self.assertEqual(len(vgit.WATCHES), 1)
            self.assertEqual(vgit.poll_once(self.emit, ctx), 1)       # still running: silent
            self.assertEqual(notes, [])
            state["pr"] = dict(PR, statusCheckRollup=[{"name": "b", "conclusion": "FAILURE"}])
            self.assertEqual(vgit.poll_once(self.emit, ctx), 0)
        self.assertEqual(notes[0][0], "CI failed")
        self.assertIn("1 failing", self.said()[-1])

    def test_watch_gives_up_after_two_hours(self):
        repo = self.repo()
        pending = dict(PR, statusCheckRollup=[{"name": "b", "status": "QUEUED"}])
        gh = FakeGh({"pr view": (0, json.dumps(pending), "")})
        ctx = self.ctx(repo, no_poll=True)
        with mock.patch.object(vgit, "_exec", gh):
            vgit.run({"what": "watch"}, self.emit, ctx)
            n = len(self.events)
            self.assertEqual(vgit.poll_once(self.emit, ctx, now=vgit.time.time() + vgit.WATCH_MAX_S + 5), 0)
        self.assertEqual(len(self.events), n)


class Draft(unittest.TestCase):
    def test_model_draft_prefers_local_url(self):
        class R:
            def __enter__(s): return s
            def __exit__(s, *a): pass
            def read(s): return json.dumps({"choices": [{"message": {"content": "Add x"}}]}).encode()
        with mock.patch.object(vgit.urllib.request, "urlopen", return_value=R()) as u:
            self.assertEqual(vgit.model_draft("p", {"vgit": {"url": "http://h/v1"}}), "Add x")
        self.assertTrue(u.call_args[0][0].full_url.endswith("/chat/completions"))

    def test_model_draft_none_when_nothing_configured(self):
        self.assertIsNone(vgit.model_draft("p", {}))


if __name__ == "__main__":
    unittest.main()
