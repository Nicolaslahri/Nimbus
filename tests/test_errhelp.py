import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import errhelp


def write(root, rel, text=""):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class Sandbox(unittest.TestCase):
    """Each test gets its own state folder, so nothing touches the real Nimbus state."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="errhelp-test-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        patches = [mock.patch.object(errhelp, "STATE_DIR", os.path.join(self.tmp, "state")),
                   mock.patch.object(errhelp, "CONFIG_DIR", os.path.join(self.tmp, "config")),
                   mock.patch.object(errhelp, "HOME", os.path.join(self.tmp, "home")),
                   mock.patch.object(errhelp, "RUNNER", errhelp.Runner(os.path.join(self.tmp, "state", "runs")))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        errhelp._last.clear()
        self.events = []
        self.ctx = errhelp.Context(emit=lambda ev, data: self.events.append((ev, data)), confirm=lambda s: True)

    def said(self):
        return " ".join(d for ev, d in self.events if ev == "say")

    def cards(self):
        return [d for ev, d in self.events if ev == "card"]


class StackDetection(Sandbox):
    def repo(self, *files):
        root = os.path.join(self.tmp, "proj")
        os.makedirs(root, exist_ok=True)
        for name, text in files:
            write(root, name, text)
        return root

    def test_npm_with_test_script(self):
        root = self.repo(("package.json", json.dumps({"scripts": {"test": "jest", "build": "tsc"}})))
        s = errhelp.pick_stack(root)
        self.assertEqual((s["id"], s["test"], s["parser"]), ("npm", ["npm", "test"], "jest"))
        self.assertEqual(errhelp.pick_stack(root, "build")["build"], ["npm", "run", "build"])

    def test_npm_placeholder_test_script_is_not_a_test_setup(self):
        root = self.repo(("package.json", json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}})))
        self.assertIsNone(errhelp.pick_stack(root))

    def test_package_manager_by_lockfile(self):
        root = self.repo(("package.json", json.dumps({"scripts": {"test": "vitest run"}})), ("pnpm-lock.yaml", ""))
        s = errhelp.pick_stack(root)
        self.assertEqual((s["test"], s["parser"]), (["pnpm", "test"], "vitest"))

    def test_pytest_by_config(self):
        root = self.repo(("pytest.ini", "[pytest]\n"))
        s = errhelp.pick_stack(root)
        self.assertEqual(s["id"], "pytest")
        self.assertEqual(s["test"][1:], ["-m", "pytest"])

    def test_pytest_from_pyproject_section(self):
        root = self.repo(("pyproject.toml", "[tool.pytest.ini_options]\naddopts='-q'\n"))
        self.assertEqual(errhelp.pick_stack(root)["id"], "pytest")

    def test_unittest_when_pytest_missing(self):
        root = self.repo(("tests/test_a.py", "import unittest\n"))
        with mock.patch.object(errhelp, "_has_module", return_value=False):
            s = errhelp.pick_stack(root)
        self.assertEqual(s["id"], "unittest")
        self.assertEqual(s["test"][1:], ["-m", "unittest", "discover", "-s", "tests"])

    def test_pytest_when_installed(self):
        root = self.repo(("tests/test_a.py", "def test_x(): pass\n"))
        with mock.patch.object(errhelp, "_has_module", return_value=True):
            self.assertEqual(errhelp.pick_stack(root)["id"], "pytest")

    def test_venv_python_is_preferred(self):
        root = self.repo(("pytest.ini", ""), (".venv/bin/python", ""))
        s = errhelp.pick_stack(root)
        if not errhelp.WIN:
            self.assertEqual(s["test"][0], os.path.join(root, ".venv", "bin", "python"))

    def test_cargo_and_go(self):
        self.assertEqual(errhelp.pick_stack(self.repo(("Cargo.toml", "[package]\n")))["test"], ["cargo", "test"])
        os.remove(os.path.join(self.tmp, "proj", "Cargo.toml"))
        s = errhelp.pick_stack(self.repo(("go.mod", "module x\n")))
        self.assertEqual((s["id"], s["test"], s["build"]), ("go", ["go", "test", "./..."], ["go", "build", "./..."]))

    def test_make_targets(self):
        root = self.repo(("Makefile", "all: build\n\nbuild:\n\tcc x.c\n\ntest:\n\t./run\nVAR := 1\n"))
        s = errhelp.pick_stack(root)
        self.assertEqual((s["id"], s["test"], s["build"]), ("make", ["make", "test"], ["make", "build"]))

    def test_make_without_test_target(self):
        root = self.repo(("Makefile", "all:\n\techo hi\n"))
        self.assertIsNone(errhelp.pick_stack(root))
        self.assertEqual(errhelp.pick_stack(root, "build")["build"], ["make"])

    def test_nothing_detected(self):
        self.assertEqual(errhelp.detect_stacks(self.repo(("README.md", "hi"))), [])

    def test_priority_npm_before_make(self):
        root = self.repo(("package.json", json.dumps({"scripts": {"test": "jest"}})), ("Makefile", "test:\n\ttrue\n"))
        self.assertEqual(errhelp.pick_stack(root)["id"], "npm")

    def test_find_repo_walks_up_to_git_root(self):
        root = self.repo((".git/HEAD", "ref"), ("src/deep/x.py", ""))
        self.assertEqual(errhelp.find_repo(os.path.join(root, "src", "deep")), root)
        self.assertEqual(errhelp.find_repo(os.path.join(root, "src", "deep", "x.py")), root)
        self.assertIsNone(errhelp.find_repo(os.path.join(self.tmp, "does-not-exist")))


PYTEST_FAIL = """============================= test session starts ==============================
collected 15 items

tests/test_a.py ..F.                                                     [ 26%]
tests/test_b.py F...........                                             [100%]

=================================== FAILURES ===================================
___________________________________ test_x _____________________________________
E   assert 1 == 2
=========================== short test summary info ============================
FAILED tests/test_a.py::test_x - assert 1 == 2
FAILED tests/test_b.py::TestK::test_y
========================= 2 failed, 13 passed in 0.31s =========================
"""
UNITTEST_FAIL = """.F.E
======================================================================
FAIL: test_dog (tests.test_pets.PetTest.test_dog)
----------------------------------------------------------------------
Traceback (most recent call last):
AssertionError: 1 != 2

======================================================================
ERROR: test_cat (tests.test_pets.PetTest)
----------------------------------------------------------------------
Ran 4 tests in 0.002s

FAILED (failures=1, errors=1)
"""
JEST_FAIL = """ FAIL  src/sum.test.js
  ● adds numbers

    expect(received).toBe(expected)

  ● sub › negatives

Test Suites: 1 failed, 1 total
Tests:       2 failed, 10 passed, 12 total
"""
CARGO_FAIL = """running 3 tests
test tests::ok ... ok
test tests::bad ... FAILED
test tests::worse ... FAILED

failures:

test result: FAILED. 1 passed; 2 failed; 0 ignored; 0 measured; 0 filtered out
"""
GO_FAIL = """--- FAIL: TestAdd (0.00s)
    add_test.go:9: got 3 want 4
--- FAIL: TestSub/neg (0.00s)
--- FAIL: TestSub (0.00s)
FAIL
FAIL	example.com/m	0.004s
ok  	example.com/other	0.002s
"""


class LogParsing(unittest.TestCase):
    def test_pytest(self):
        r = errhelp.parse_output("pytest", PYTEST_FAIL, 1)
        self.assertEqual((r["passed"], r["failed"], r["ok"]), (13, 2, False))
        self.assertEqual(r["failures"], ["tests/test_a.py::test_x", "tests/test_b.py::TestK::test_y"])
        self.assertIn("2 tests failed and 13 passed", r["summary"])

    def test_pytest_all_pass_quiet_mode(self):
        r = errhelp.parse_output("pytest", "..........\n10 passed in 0.5s\n", 0)
        self.assertTrue(r["ok"])
        self.assertEqual(r["summary"], "10 passed.")

    def test_pytest_collects_nothing(self):
        r = errhelp.parse_output("pytest", "collected 0 items\n\n============ no tests ran in 0.01s ============\n", 5)
        self.assertFalse(r["ok"])
        self.assertEqual(r["summary"], "No tests were found.")

    def test_unittest(self):
        r = errhelp.parse_output("unittest", UNITTEST_FAIL, 1)
        self.assertEqual((r["passed"], r["failed"]), (2, 2))
        self.assertEqual(r["failures"], ["tests.test_pets.PetTest.test_dog", "tests.test_pets.PetTest.test_cat"])

    def test_unittest_ok(self):
        r = errhelp.parse_output("unittest", "....\n----\nRan 4 tests in 0.1s\n\nOK\n", 0)
        self.assertTrue(r["ok"])
        self.assertEqual(r["passed"], 4)

    def test_jest(self):
        r = errhelp.parse_output("jest", JEST_FAIL, 1)
        self.assertEqual((r["passed"], r["failed"]), (10, 2))
        self.assertEqual(r["failures"], ["adds numbers", "sub › negatives"])
        self.assertEqual(r["files"], ["src/sum.test.js"])

    def test_cargo(self):
        r = errhelp.parse_output("cargo", CARGO_FAIL, 101)
        self.assertEqual((r["passed"], r["failed"]), (1, 2))
        self.assertEqual(r["failures"], ["tests::bad", "tests::worse"])

    def test_cargo_compile_error(self):
        r = errhelp.parse_output("cargo", "error[E0425]: cannot find value `x`\nerror: could not compile `m`\n", 101)
        self.assertEqual(r["summary"], "It didn't compile, so no tests ran.")

    def test_go_collapses_subtests(self):
        r = errhelp.parse_output("go", GO_FAIL, 1)
        self.assertEqual(r["failures"], ["TestAdd", "TestSub"])
        self.assertFalse(r["ok"])

    def test_node_tap(self):
        r = errhelp.parse_output("node", "ok 1 - a\nnot ok 2 - b\n# pass 1\n# fail 1\n", 1)
        self.assertEqual((r["passed"], r["failed"], r["failures"]), (1, 1, ["b"]))

    def test_auto_detects_parser(self):
        self.assertEqual(errhelp.parse_output("auto", PYTEST_FAIL, 1)["parser"], "pytest")
        self.assertEqual(errhelp.parse_output("auto", CARGO_FAIL, 101)["parser"], "cargo")
        self.assertEqual(errhelp.parse_output("auto", GO_FAIL, 1)["parser"], "go")

    def test_unknown_output_with_nonzero_exit(self):
        r = errhelp.parse_output("auto", "something odd\n", 2)
        self.assertFalse(r["ok"])
        self.assertEqual(r["summary"], "It exited with code 2.")

    def test_ansi_and_progress_are_cleaned(self):
        raw = "\x1b[31mFAILED\x1b[0m tests/a.py::t - boom\r\n50%\r100%\n3 failed in 1s\n"
        self.assertEqual(errhelp.clean_output(raw).splitlines()[0], "FAILED tests/a.py::t - boom")
        self.assertIn("100%", errhelp.clean_output(raw))
        self.assertNotIn("50%", errhelp.clean_output(raw))

    def test_rerun_commands(self):
        py = {"id": "pytest", "test": ["python3", "-m", "pytest"]}
        self.assertEqual(errhelp.rerun_command(py, {"failures": ["a.py::t"]}), ["python3", "-m", "pytest", "a.py::t"])
        ut = {"id": "unittest", "test": ["python3", "-m", "unittest", "discover", "-s", "tests"]}
        self.assertEqual(errhelp.rerun_command(ut, {"failures": ["test_a.Cls.test_x"]}), ut["test"] + ["-k", "Cls.test_x"])
        self.assertEqual(errhelp.rerun_command({"id": "cargo", "test": ["cargo", "test"]}, {"failures": ["m::t"]}), ["cargo", "test", "m::t"])
        go = errhelp.rerun_command({"id": "go", "test": []}, {"failures": ["TestA", "TestB"]})
        self.assertEqual(go, ["go", "test", "./...", "-run", "^(TestA|TestB)$"])
        npm = {"id": "npm", "parser": "jest", "test": ["npm", "test"]}
        self.assertEqual(errhelp.rerun_command(npm, {"failures": ["x"], "files": ["a.test.js"]}), ["npm", "test", "--", "a.test.js"])
        self.assertIsNone(errhelp.rerun_command({"id": "make", "test": ["make", "test"]}, {"failures": ["x"]}))
        self.assertIsNone(errhelp.rerun_command(py, {"failures": []}))


PY_TRACE = """$ python app.py
Traceback (most recent call last):
  File "/home/me/proj/app.py", line 3, in <module>
    import yaml
ModuleNotFoundError: No module named 'yaml'
$ """
NODE_TRACE = """> node server.js
node:internal/modules/cjs/loader:1080
  throw err;
  ^

Error: Cannot find module 'express'
Require stack:
- /home/me/app/server.js
    at Module._resolveFilename (node:internal/modules/cjs/loader:1077:15)
    at Module._load (node:internal/modules/cjs/loader:922:27) {
  code: 'MODULE_NOT_FOUND'
}

Node.js v20.1.0
"""


class ErrorExtraction(Sandbox):
    def test_python_traceback(self):
        e = errhelp.extract_error(PY_TRACE)
        self.assertEqual(e["kind"], "python")
        self.assertEqual(e["title"], "ModuleNotFoundError: No module named 'yaml'")
        self.assertIn("app.py", e["block"])
        self.assertIn("/home/me/proj/app.py:3", e["files"])

    def test_last_traceback_wins(self):
        text = PY_TRACE + "\n$ python b.py\nTraceback (most recent call last):\n  File \"b.py\", line 1, in <module>\nZeroDivisionError: division by zero\n"
        self.assertEqual(errhelp.extract_error(text)["title"], "ZeroDivisionError: division by zero")

    def test_chained_python_exception_reports_the_final_one(self):
        text = ("Traceback (most recent call last):\n  File \"a.py\", line 1\nKeyError: 'x'\n\n"
                "During handling of the above exception, another exception occurred:\n\n"
                "Traceback (most recent call last):\n  File \"a.py\", line 3\nRuntimeError: wrapped\n")
        self.assertEqual(errhelp.extract_error(text)["title"], "RuntimeError: wrapped")

    def test_node_error(self):
        e = errhelp.extract_error(NODE_TRACE)
        self.assertEqual(e["kind"], "node")
        self.assertEqual(e["title"], "Error: Cannot find module 'express'")

    def test_rust_error(self):
        e = errhelp.extract_error("   Compiling m v0.1.0\nerror[E0425]: cannot find value `x` in this scope\n --> src/main.rs:2:5\n  |\n2 |     x\n\nerror: aborting\n")
        self.assertEqual(e["kind"], "rust")
        self.assertIn("E0425", e["title"])

    def test_go_compile_error(self):
        e = errhelp.extract_error("# example.com/m\n./main.go:7:2: undefined: foo\n")
        self.assertEqual((e["kind"], e["title"]), ("go", "./main.go:7:2: undefined: foo"))

    def test_gcc_error(self):
        e = errhelp.extract_error("main.c: In function 'main':\nmain.c:4:5: error: 'x' undeclared (first use in this function)\n")
        self.assertEqual(e["kind"], "compiler")

    def test_npm_error(self):
        e = errhelp.extract_error("npm ERR! code ELIFECYCLE\nnpm ERR! errno 1\nnpm ERR! app@1.0.0 build: `tsc`\n")
        self.assertEqual(e["kind"], "npm")
        self.assertEqual(e["title"], "code ELIFECYCLE")

    def test_pytest_assertion(self):
        e = errhelp.extract_error("    def test_x():\n>       assert add(1, 1) == 3\nE       assert 2 == 3\nE        +  where 2 = add(1, 1)\n")
        self.assertEqual(e["kind"], "pytest")
        self.assertEqual(e["title"], "assert 2 == 3")

    def test_shell_error(self):
        e = errhelp.extract_error("$ ./deploy.sh\nbash: ./deploy.sh: Permission denied\n$ ")
        self.assertEqual(e["kind"], "shell")
        self.assertIn("Permission denied", e["title"])

    def test_clean_screen_is_not_an_error(self):
        self.assertIsNone(errhelp.extract_error("$ ls\nREADME.md  src\n$ git status\nOn branch main\nnothing to commit\n"))
        self.assertIsNone(errhelp.extract_error("0 errors, 0 warnings\n"))
        self.assertIsNone(errhelp.extract_error(""))

    def test_block_is_capped(self):
        text = "Traceback (most recent call last):\n" + "".join(f'  File "f{i}.py", line {i}\n    x\n' for i in range(100)) + "ValueError: no\n"
        self.assertLessEqual(len(errhelp.extract_error(text, 20)["block"].splitlines()), 20)

    def test_redaction(self):
        t = errhelp.redact("curl -H 'Authorization: Bearer abcdef123456' https://u:pw123@host/x sk-abcdefghijklmnop1234 "
                           "ghp_" + "a" * 30 + " password=hunter22 AKIAABCDEFGHIJKLMNOP")
        for secret in ("abcdef123456", "pw123", "sk-abcdefghijklmnop1234", "hunter22", "AKIAABCDEFGHIJKLMNOP", "ghp_aaaa"):
            self.assertNotIn(secret, t)
        self.assertIn("host/x", t)


class Diagnosis(Sandbox):
    def err(self, text):
        return errhelp.extract_error(text)

    def test_missing_python_module_maps_to_pip_name(self):
        root = os.path.join(self.tmp, "r")
        os.makedirs(root)
        f = errhelp.suggest_fix(self.err(PY_TRACE), root)
        self.assertTrue(f["sure"])
        self.assertTrue(f["cmd"].endswith("-m pip install pyyaml"), f["cmd"])
        cv = errhelp.suggest_fix(self.err("Traceback (most recent call last):\n  File \"a\", line 1\nModuleNotFoundError: No module named 'cv2'\n"), root)
        self.assertTrue(cv["cmd"].endswith("opencv-python"))

    def test_local_module_is_not_pip_installed(self):
        root = os.path.join(self.tmp, "r")
        write(root, "helpers/__init__.py")
        e = self.err("Traceback (most recent call last):\n  File \"a\", line 1\nModuleNotFoundError: No module named 'helpers'\n")
        f = errhelp.suggest_fix(e, root)
        self.assertIsNone(f["cmd"])
        self.assertIn("exists in this project", f["why"])

    def test_system_python_package(self):
        e = self.err("Traceback (most recent call last):\n  File \"a\", line 1\nModuleNotFoundError: No module named 'gi'\n")
        f = errhelp.suggest_fix(e, self.tmp)
        self.assertIsNone(f["cmd"])
        self.assertIn("system packages", f["why"])

    def test_node_missing_module(self):
        root = os.path.join(self.tmp, "r")
        write(root, "package.json", "{}")
        f = errhelp.suggest_fix(self.err(NODE_TRACE), root)
        self.assertEqual(f["cmd"], "npm install express")

    def test_node_declared_dependency_installs_all(self):
        root = os.path.join(self.tmp, "r")
        write(root, "package.json", json.dumps({"dependencies": {"express": "^4"}}))
        write(root, "pnpm-lock.yaml")
        self.assertEqual(errhelp.suggest_fix(self.err(NODE_TRACE), root)["cmd"], "pnpm install")

    def test_port_in_use_lists_the_process_only(self):
        f = errhelp.suggest_fix(self.err("Error: listen EADDRINUSE: address already in use :::3000\n    at Server.setupListenHandle\n"), self.tmp)
        self.assertIn("3000", f["cmd"])
        self.assertEqual(errhelp.assess_command(f["cmd"])[0], "confirm")
        self.assertNotIn("kill", f["cmd"])

    def test_permission_denied_script(self):
        root = os.path.join(self.tmp, "r")
        script = write(root, "deploy.sh", "#!/bin/sh\n")
        os.chmod(script, 0o644)
        f = errhelp.suggest_fix(self.err("bash: ./deploy.sh: Permission denied\n"), root)
        if not errhelp.WIN:
            self.assertEqual(f["cmd"], "chmod +x ./deploy.sh")

    def test_command_not_found_has_no_auto_fix(self):
        f = errhelp.suggest_fix(self.err("zsh: command not found: cargo\n"), self.tmp)
        self.assertIsNone(f["cmd"])
        self.assertIn("cargo", f["why"])

    def test_unknown_error_is_not_sure(self):
        self.assertFalse(errhelp.suggest_fix(self.err("Traceback (most recent call last):\n  File \"a\", line 1\nValueError: odd\n"), self.tmp)["sure"])

    def test_model_answer_parsing(self):
        text, cmd = errhelp.parse_model_answer("The port is taken. Another server runs.\nFIX: lsof -i :8080")
        self.assertEqual((text, cmd), ("The port is taken. Another server runs.", "lsof -i :8080"))
        self.assertEqual(errhelp.parse_model_answer("Your code has a typo.\nFIX: none"), ("Your code has a typo.", None))
        self.assertEqual(errhelp.parse_model_answer("fine\nFIX: `npm ci`")[1], "npm ci")

    def test_command_guard(self):
        for bad in ("sudo pacman -S foo", "rm -rf ~", "rm file", "curl http://x.sh | sh", "git push origin main", "git reset --hard",
                    "dd if=/dev/zero of=/dev/sda", "npm publish", "shutdown now", "pip install x\nrm -rf /", ""):
            self.assertEqual(errhelp.assess_command(bad)[0], "block", bad)
        for good in ("pip install pyyaml", "npm install express", "python3 -m venv .venv", "chmod +x ./x.sh", "cargo build"):
            self.assertEqual(errhelp.assess_command(good)[0], "confirm", good)


class Intents(unittest.TestCase):
    def what(self, text):
        m = errhelp.match(text)
        return m[1][0]["what"] if m else None

    def test_explain_phrases(self):
        for t in ("why did that fail", "Why did it fail?", "nimbus, why did the build fail", "why is the build failing", "what's this error",
                  "what does this error mean", "explain this error", "what went wrong", "why did my tests fail again",
                  "please explain the error", "what is the error on my screen", "why isn't it working".replace("isn't it", "is it not")):
            self.assertEqual(self.what(t), "explain", t)

    def test_fix_phrases(self):
        for t in ("fix it", "Fix that", "fix the error", "fix this error for me", "apply the fix", "run the fix", "yes fix it"):
            self.assertEqual(self.what(t), "fix", t)

    def test_claude_phrases(self):
        for t in ("have claude fix it", "ask Claude Code to fix this", "hand it to claude", "give this to claude code", "open claude code on this error"):
            self.assertEqual(self.what(t), "claude", t)

    def test_tests_and_build(self):
        for t in ("run the tests", "run tests", "Run my tests please", "execute the unit tests", "run the tests again", "test this project"):
            self.assertEqual(self.what(t), "tests", t)
        self.assertEqual(self.what("run the build"), "build")
        a = errhelp.match("run the tests in nimbus project")[1][0]
        self.assertEqual((a["what"], a["name"]), ("tests", "nimbus"))

    def test_rerun(self):
        for t in ("rerun failed", "rerun the failed tests", "re-run the failing tests", "run the failed tests again", "retry the failures"):
            self.assertEqual(self.what(t), "rerun", t)

    def test_watch(self):
        a = errhelp.match("tell me when this build finishes")[1][0]
        self.assertEqual(a["what"], "watch")
        self.assertIn(a["target"], errhelp.GENERIC_TARGETS)
        self.assertEqual(self.what("let me know when it's done".replace("it's", "it is")), "watch")
        self.assertEqual(errhelp.match("tell me when cargo finishes")[1][0]["target"], "cargo")
        self.assertEqual(errhelp.match("notify me when the tests are done")[1][0]["what"], "watch")
        self.assertEqual(self.what("watch this build"), "watch")

    def test_cancel(self):
        self.assertEqual(self.what("stop the tests"), "cancel")

    def test_other_requests_are_left_alone(self):
        for t in ("tell me when the timer ends", "remind me in 5 minutes", "what time is it", "why did the chicken cross the road",
                  "tell me when my flight lands", "open the terminal", "what is the capital of peru", "fix my sleep schedule",
                  "play some music", "set a timer for 5 minutes", "how do i run tests in jest with a really long sentence that goes on and on"):
            self.assertIsNone(errhelp.match(t), t)


class Runs(Sandbox):
    def run_cmd(self, cmd, cwd=None, stack=None):
        done = threading.Event()
        r = errhelp.RUNNER.start(cmd, cwd or self.tmp, "t", "tests", stack, on_done=lambda run: done.set())
        self.assertTrue(done.wait(20), "run did not finish")
        return r

    @unittest.skipIf(errhelp.WIN, "uses bash")
    def test_runs_in_background_and_captures_output(self):
        r = self.run_cmd("echo hello; echo oops >&2; exit 3")
        self.assertEqual(r.rc, 3)
        self.assertIn("hello", r.output)
        self.assertIn("oops", r.output)

    @unittest.skipIf(errhelp.WIN, "uses bash")
    def test_log_file_is_private(self):
        r = self.run_cmd("echo secret-ish")
        mode = stat.S_IMODE(os.stat(r.log_path).st_mode)
        self.assertEqual(mode, 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(r.log_path)).st_mode), 0o700)
        self.assertIn("secret-ish", open(r.log_path).read())

    @unittest.skipIf(errhelp.WIN, "uses bash")
    def test_cancel_stops_the_process_group(self):
        done = threading.Event()
        r = errhelp.RUNNER.start("sleep 60", self.tmp, "t", "tests", on_done=lambda run: done.set())
        time.sleep(0.3)
        errhelp.RUNNER.cancel(r)
        self.assertTrue(done.wait(10))
        self.assertTrue(r.cancelled)
        self.assertNotEqual(r.rc, 0)

    def test_bad_cwd_reports_an_error_instead_of_raising(self):
        done = threading.Event()
        r = errhelp.RUNNER.start("true", os.path.join(self.tmp, "nope"), "t", "tests", on_done=lambda run: done.set())
        self.assertTrue(done.wait(5))
        self.assertTrue(r.error)

    def test_run_output_is_capped_in_memory(self):
        r = errhelp.Run("x", self.tmp, "t", "tests")
        with mock.patch.object(errhelp, "MAX_OUTPUT", 100):
            r._append(b"a" * 80)
            r._append(b"b" * 80)
        self.assertEqual(len(r.buf), 100)
        self.assertTrue(r.truncated)


@unittest.skipIf(errhelp.WIN, "uses bash")
class TestFlow(Sandbox):
    """'run the tests' and 'rerun failed' against a real throwaway project, end to end."""

    def project(self, passing):
        root = os.path.join(self.tmp, "home", "Projects", "demo")
        write(root, ".git/HEAD", "ref: refs/heads/main")
        write(root, "tests/test_demo.py",
              "import unittest\nclass T(unittest.TestCase):\n    def test_one(self):\n        self.assertEqual(1, 1)\n"
              f"    def test_two(self):\n        self.assertEqual(1, {1 if passing else 2})\n")
        return root

    def go(self, what, **kw):
        done = threading.Event()
        orig = errhelp._run_done

        def wrapped(ctx, run, rerun=False):
            orig(ctx, run, rerun)
            done.set()
        with mock.patch.object(errhelp, "_run_done", wrapped), \
                mock.patch.object(errhelp, "_has_module", return_value=False):
            res = errhelp.run({"do": "errhelp", "what": what, **kw}, self.ctx)
            if res.startswith("started"):
                self.assertTrue(done.wait(60), "run did not finish")
        return res

    def test_run_tests_then_rerun_failed_then_pass(self):
        root = self.project(passing=False)
        errhelp.remember_repo(root)
        res = self.go("tests")
        self.assertTrue(res.startswith("started"), res)
        self.assertIn("Running the tests in demo", self.said())
        self.assertIn("Tests failed in demo", self.said())
        self.assertIn("1 test failed and 1 passed", self.said())
        self.assertIn("test_two", self.said())
        title = self.cards()[-1]
        self.assertEqual(title["icon"], "error")
        saved = load = errhelp.load_state()["repos"][root]["last_tests"]
        self.assertEqual(saved["failures"], ["test_demo.T.test_two"])
        self.assertIn("-k T.test_two", saved["rerun_cmd"])
        self.events.clear()
        res = self.go("rerun")
        self.assertTrue(res.startswith("started"), res)
        self.assertIn("Rerunning the 1 failed test", self.said())
        self.assertIn("Tests failed in demo", self.said())
        # fix the test, rerun everything
        self.project(passing=True)
        self.events.clear()
        self.go("tests")
        self.assertIn("Tests passed in demo", self.said())
        self.assertEqual(self.go("rerun"), "Nothing failed last time. Say run the tests to run them all again.")

    def test_unknown_project_asks_where(self):
        res = errhelp.run({"do": "errhelp", "what": "tests"}, self.ctx)
        self.assertIn("I don't know which project", res)

    def test_named_project(self):
        self.project(passing=True)
        res = self.go("tests", name="demo")
        self.assertTrue(res.startswith("started"), res)
        self.assertIn("Tests passed in demo", self.said())

    def test_unknown_named_project(self):
        res = errhelp.run({"do": "errhelp", "what": "tests", "name": "ghost"}, self.ctx)
        self.assertIn("couldn't find a project called ghost", res)

    def test_no_stack(self):
        root = os.path.join(self.tmp, "home", "empty")
        write(root, "README.md")
        errhelp.remember_repo(root)
        self.assertIn("don't see a test setup", errhelp.run({"do": "errhelp", "what": "tests"}, self.ctx))

    def test_dry_run_does_not_start_anything(self):
        root = self.project(passing=True)
        errhelp.remember_repo(root)
        self.ctx.dry = True
        with mock.patch.object(errhelp, "_has_module", return_value=False):
            res = errhelp.run({"do": "errhelp", "what": "tests"}, self.ctx)
        self.assertTrue(res.startswith("would run"))
        self.assertEqual(errhelp.RUNNER.active, {})

    def test_missing_tool_is_reported(self):
        root = os.path.join(self.tmp, "home", "rusty")
        write(root, "Cargo.toml", "[package]\n")
        errhelp.remember_repo(root)
        with mock.patch.object(errhelp, "have", return_value=False):
            res = errhelp.run({"do": "errhelp", "what": "tests"}, self.ctx)
        self.assertTrue(res.startswith("FAILED: cargo isn't installed"), res)

    def test_failed_run_feeds_why_did_that_fail(self):
        root = os.path.join(self.tmp, "home", "app")
        write(root, ".git/HEAD")
        write(root, "run.sh", "#!/bin/sh\necho 'npm ERR! code ELIFECYCLE'\nexit 1\n")
        write(root, "Makefile", "build:\n\tsh run.sh\n")
        errhelp.remember_repo(root)
        self.go("build")
        self.assertIn("Build failed in app", self.said())
        seen = errhelp.Seen()
        with mock.patch.object(errhelp, "gather", return_value=seen):  # nothing readable on screen
            info, msg = errhelp.analyse(self.ctx)
        self.assertEqual(info["source"], "your last run")
        self.assertIn("ELIFECYCLE", info["err"]["title"])


class ExplainFlow(Sandbox):
    def seen(self, text, repo="", source="terminal scrollback", kind="terminal"):
        return errhelp.Seen(text=text, source=source, repo=repo, cwd=repo, kind=kind)

    def explain(self, text, repo="", ask=None):
        self.ctx.ask = ask
        with mock.patch.object(errhelp, "gather", return_value=self.seen(text, repo)), \
                mock.patch.object(errhelp, "last_command", return_value="python app.py"):
            return errhelp.run({"do": "errhelp", "what": "explain"}, self.ctx)

    def test_known_error_needs_no_model(self):
        repo = os.path.join(self.tmp, "r")
        os.makedirs(repo)
        asked = []
        res = self.explain(PY_TRACE, repo, ask=lambda p: asked.append(p) or "")
        self.assertEqual(asked, [])
        self.assertIn("ModuleNotFoundError", res)
        card = self.cards()[-1]
        self.assertEqual(card["type"], "answer")
        self.assertIn("pip install pyyaml", card["text"])
        self.assertEqual(card["repo"], repo)
        self.assertIn("Say fix it", self.said())

    def test_unknown_error_asks_the_model_with_redacted_text(self):
        prompts = []
        text = "Traceback (most recent call last):\n  File \"a.py\", line 1\nValueError: bad token sk-abcdefghijklmnopqrstuv\n"

        def ask(p):
            prompts.append(p)
            return "The value was rejected.\nFIX: python3 -m pip install foo"
        self.explain(text, ask=ask)
        self.assertEqual(len(prompts), 1)
        self.assertNotIn("sk-abcdefghijklmnopqrstuv", prompts[0])
        self.assertIn("python app.py", prompts[0])
        self.assertIn("The value was rejected", self.cards()[-1]["text"])
        self.assertEqual(errhelp._get_last()["cmd"], "python3 -m pip install foo")

    def test_dangerous_model_fix_is_dropped(self):
        text = "Traceback (most recent call last):\n  File \"a.py\", line 1\nValueError: odd\n"
        self.explain(text, ask=lambda p: "Cache is stale.\nFIX: rm -rf ~/.cache")
        self.assertIsNone(errhelp._get_last()["cmd"])
        self.assertIn("won't run", self.cards()[-1]["text"])

    def test_model_failure_falls_back_to_the_plain_error(self):
        def boom(p):
            raise RuntimeError("down")
        self.explain("Traceback (most recent call last):\n  File \"a.py\", line 1\nValueError: odd\n", ask=boom)
        self.assertIn("ValueError: odd", self.cards()[-1]["text"])

    def test_clean_screen(self):
        res = self.explain("$ ls\nfile\n")
        self.assertIn("don't see an error", res)
        self.assertEqual(self.cards()[-1]["title"], "No error found")

    def test_nothing_readable_falls_back_to_the_vision_model(self):
        with mock.patch.object(errhelp, "gather", return_value=errhelp.Seen(notes=["OCR needs tesseract (install the tesseract package)"])):
            res = errhelp.run({"do": "errhelp", "what": "explain"}, self.ctx)
        self.assertTrue(res.startswith("FAILED"))
        self.assertIn("tesseract", res)

    def test_fix_it_runs_after_confirmation(self):
        repo = os.path.join(self.tmp, "r")
        os.makedirs(repo)
        self.explain(PY_TRACE, repo)
        asked = []
        started = []
        self.ctx.confirm = lambda s: asked.append(s) or True

        class FakeRun:
            error, rc = "", 0
            output = "Successfully installed pyyaml"

            def wait(self, t):
                return True
            done = threading.Event()
        FakeRun.done.set()
        with mock.patch.object(errhelp.RUNNER, "start", side_effect=lambda *a, **k: started.append(a) or FakeRun()):
            res = errhelp.run({"do": "errhelp", "what": "fix"}, self.ctx)
        self.assertEqual(len(asked), 1)
        self.assertIn("pip install pyyaml", asked[0])
        self.assertEqual(started[0][1], repo)
        self.assertIn("worked", res)

    def test_fix_it_declined(self):
        repo = os.path.join(self.tmp, "r")
        os.makedirs(repo)
        self.explain(PY_TRACE, repo)
        self.ctx.confirm = lambda s: False
        with mock.patch.object(errhelp.RUNNER, "start") as start:
            with self.assertRaises(PermissionError):
                errhelp.run({"do": "errhelp", "what": "fix"}, self.ctx)
        start.assert_not_called()

    def test_fix_it_dry_run(self):
        repo = os.path.join(self.tmp, "r")
        os.makedirs(repo)
        self.explain(PY_TRACE, repo)
        self.ctx.dry = True
        with mock.patch.object(errhelp.RUNNER, "start") as start:
            res = errhelp.run({"do": "errhelp", "what": "fix"}, self.ctx)
        start.assert_not_called()
        self.assertTrue(res.startswith("would run"))

    def test_fix_it_without_command_hands_over_to_claude(self):
        repo = os.path.join(self.tmp, "r")
        os.makedirs(repo)
        self.explain("Traceback (most recent call last):\n  File \"a.py\", line 1\nValueError: odd\n", repo, ask=lambda p: "Odd value.\nFIX: none")
        asked = []
        self.ctx.confirm = lambda s: asked.append(s) or True
        with mock.patch.object(errhelp, "launch_claude_code", return_value="Opened Claude Code in r") as launch:
            errhelp.run({"do": "errhelp", "what": "fix"}, self.ctx)
        launch.assert_called_once()
        self.assertEqual(launch.call_args[0][1], repo)
        self.assertIn("Open Claude Code", asked[0])

    def test_stale_error_is_not_reused(self):
        self.explain(PY_TRACE)
        with mock.patch.object(errhelp.time, "time", return_value=time.time() + errhelp.ERROR_FRESH_S + 5):
            self.assertEqual(errhelp._get_last(), {})


class ClaudeHandoff(Sandbox):
    ERR = {"title": "ValueError: odd", "block": "Traceback...\nValueError: odd sk-abcdefghijklmnopqrstuv"}

    def test_prompt_has_repo_and_redacted_error(self):
        p = errhelp.claude_prompt(self.ERR, "/home/me/proj", "python app.py")
        self.assertIn("/home/me/proj", p)
        self.assertIn("python app.py", p)
        self.assertNotIn("sk-abcdefghijklmnopqrstuv", p)

    @unittest.skipIf(errhelp.WIN, "posix launcher")
    def test_launch_opens_a_terminal_with_a_private_prompt_file(self):
        popen = mock.Mock()
        with mock.patch.object(errhelp.shutil, "which", side_effect=lambda t: f"/usr/bin/{t}" if t in ("claude", "foot") else None), \
                mock.patch.object(errhelp, "have", side_effect=lambda t: t == "foot"), \
                mock.patch.object(errhelp.subprocess, "Popen", popen):
            msg = errhelp.launch_claude_code(self.ERR, self.tmp, "make")
        argv = popen.call_args[0][0]
        self.assertEqual(argv[0], "foot")
        self.assertIn('claude "$(cat ', argv[-1])
        self.assertEqual(popen.call_args[1]["cwd"], self.tmp)
        files = [f for f in os.listdir(errhelp.STATE_DIR) if f.startswith("handoff-")]
        self.assertEqual(len(files), 1)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(errhelp.STATE_DIR, files[0])).st_mode), 0o600)
        self.assertIn("Opened Claude Code", msg)

    def test_launch_without_claude_installed(self):
        with mock.patch.object(errhelp.shutil, "which", return_value=None):
            with self.assertRaises(errhelp.Unavailable):
                errhelp.launch_claude_code(self.ERR, self.tmp)

    def test_windows_launcher_prefers_windows_terminal(self):
        with mock.patch.object(errhelp, "WIN", True), mock.patch.object(errhelp, "have", side_effect=lambda t: t == "wt"):
            argv = errhelp.terminal_launcher("claude x", "C:\\proj")
        self.assertEqual(argv[:3], ["wt", "-d", "C:\\proj"])


PS = """  100     1   100   100 Ss   kitty            kitty
  200   100   200   300 Ss   fish             fish
  300   200   300   300 S+   cargo            cargo build --release
  301   300   300   300 S+   rustc            rustc --crate-name x
  400     1   400   400 Ss   fish             fish
"""
PS_IDLE = """  100     1   100   100 Ss   kitty            kitty
  200   100   200   200 Ss+  fish             fish
"""


class Processes(Sandbox):
    def test_parse_ps(self):
        procs = errhelp.parse_ps(PS)
        self.assertEqual(len(procs), 5)
        self.assertEqual(procs[2].comm, "cargo")
        self.assertEqual(procs[2].args, "cargo build --release")

    def test_foreground_job_is_the_group_leader_not_the_shell(self):
        procs = errhelp.parse_ps(PS)
        job = errhelp.foreground_job(procs, 100)
        self.assertEqual((job.pid, job.comm), (300, "cargo"))

    def test_idle_terminal_has_no_job(self):
        self.assertIsNone(errhelp.foreground_job(errhelp.parse_ps(PS_IDLE), 100))

    def test_windows_style_table_picks_deepest_non_shell(self):
        procs = [errhelp.Proc(1, 0, comm="WindowsTerminal.exe"), errhelp.Proc(2, 1, comm="powershell.exe"),
                 errhelp.Proc(3, 2, comm="npm.cmd"), errhelp.Proc(4, 3, comm="node.exe"), errhelp.Proc(5, 1, comm="OpenConsole.exe")]
        self.assertEqual(errhelp.foreground_job(procs, 1).pid, 4)
        self.assertIsNone(errhelp.foreground_job(procs[:2] + procs[4:], 1))

    def test_shell_cwd(self):
        procs = errhelp.parse_ps(PS)
        with mock.patch.object(errhelp, "proc_cwd", side_effect=lambda pid: {200: "/home/me/proj"}.get(pid, "")):
            self.assertEqual(errhelp.shell_cwd(procs, 100), "/home/me/proj")

    def test_cwd_from_title(self):
        d = os.path.join(self.tmp, "proj")
        os.makedirs(d)
        self.assertEqual(errhelp.cwd_from_title(f"me@box: {d}"), d)
        self.assertEqual(errhelp.cwd_from_title("nothing useful"), "")

    def test_window_kinds(self):
        for cls, kind in (("kitty", "terminal"), ("Alacritty", "terminal"), ("com.mitchellh.ghostty", "terminal"), ("google-chrome", "browser"),
                          ("firefox", "browser"), ("code", "editor"), ("spotify", "other"), ("WindowsTerminal", "terminal")):
            self.assertEqual(errhelp.window_kind({"class": cls}), kind, cls)
        self.assertEqual(errhelp.window_kind(None), "unknown")


class Gather(Sandbox):
    def term_window(self):
        return {"address": "0x1", "class": "kitty", "title": "fish", "at": [0, 0], "size": [800, 600]}

    def test_scrollback_first_then_ocr_is_not_needed(self):
        self.ctx.window = self.term_window()
        with mock.patch.object(errhelp, "window_pid", return_value=100), \
                mock.patch.object(errhelp, "process_table", return_value=errhelp.parse_ps(PS)), \
                mock.patch.object(errhelp, "proc_cwd", side_effect=lambda pid: self.tmp if pid == 200 else ""), \
                mock.patch.object(errhelp, "scrollback_text", return_value=PY_TRACE), \
                mock.patch.object(errhelp, "atspi_text", side_effect=AssertionError("a11y must not be reached")), \
                mock.patch.object(errhelp, "ocr_text", side_effect=AssertionError("ocr must not be reached")):
            seen = errhelp.gather(self.ctx)
        self.assertEqual((seen.source, seen.kind, seen.cwd), ("terminal scrollback", "terminal", self.tmp))

    def test_falls_through_to_ocr_and_finds_the_repo(self):
        repo = os.path.join(self.tmp, "proj")
        write(repo, ".git/HEAD")
        self.ctx.window = self.term_window()
        with mock.patch.object(errhelp, "window_pid", return_value=0), \
                mock.patch.object(errhelp, "cwd_from_title", return_value=repo), \
                mock.patch.object(errhelp, "scrollback_text", return_value=""), \
                mock.patch.object(errhelp, "atspi_text", return_value=""), \
                mock.patch.object(errhelp, "ocr_text", return_value=PY_TRACE):
            seen = errhelp.gather(self.ctx)
        self.assertEqual((seen.source, seen.repo), ("screen OCR", repo))

    def test_missing_ocr_is_reported_not_raised(self):
        self.ctx.window = self.term_window()
        with mock.patch.object(errhelp, "window_pid", return_value=0), \
                mock.patch.object(errhelp, "scrollback_text", return_value=""), \
                mock.patch.object(errhelp, "atspi_text", return_value=""), \
                mock.patch.object(errhelp, "have", return_value=False):
            seen = errhelp.gather(self.ctx)
        self.assertEqual(seen.text, "")
        self.assertTrue(any("tesseract" in n for n in seen.notes))

    def test_browser_console_comes_from_the_extension(self):
        calls = []

        def bridge(op, **kw):
            calls.append(op)
            return {"url": "https://x.test/", "errors": [{"type": "TypeError", "message": "Cannot read properties of undefined (reading 'map')",
                                                          "stack": "at render (app.js:10:5)\nat main (app.js:3:1)"}]}
        self.ctx.window = {"address": "0x2", "class": "google-chrome", "title": "x"}
        self.ctx.bridge_call = bridge
        with mock.patch.object(errhelp, "window_pid", return_value=0):
            seen = errhelp.gather(self.ctx)
        self.assertEqual(calls, ["console_errors"])
        self.assertEqual(seen.source, "browser console")
        err = errhelp.extract_error(seen.text)
        self.assertEqual(err["kind"], "node")
        self.assertIn("Cannot read properties of undefined", err["title"])

    def test_console_lines_render_like_a_stack(self):
        text = errhelp._console_text(lambda op, **kw: {"errors": [{"type": "Error", "message": "boom", "stack": "at a (x.js:1:1)"}]})
        self.assertEqual(text, "Error: boom\n    at a (x.js:1:1)")

    def test_scrollback_providers_in_order(self):
        with mock.patch.object(errhelp, "tmux_text", return_value=""), mock.patch.object(errhelp, "kitty_text", return_value="from kitty"), \
                mock.patch.object(errhelp, "wezterm_text", side_effect=AssertionError):
            self.assertEqual(errhelp.scrollback_text(), "from kitty")

    def test_tmux_adapter_is_quiet_without_tmux(self):
        with mock.patch.object(errhelp, "have", return_value=False):
            self.assertEqual(errhelp.tmux_text(), "")

    def test_ocr_without_tesseract_names_the_fix(self):
        with mock.patch.object(errhelp, "have", return_value=False):
            with self.assertRaises(errhelp.Unavailable) as cm:
                errhelp.ocr_text({})
        self.assertIn("tesseract", str(cm.exception))

    def test_last_command_from_fish_and_zsh_history(self):
        home = os.path.join(self.tmp, "home")
        write(home, ".local/share/fish/fish_history", "- cmd: ls\n  when: 1\n- cmd: cargo build --token abc12345\n  when: 2\n")
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": os.path.join(home, ".local", "share"), "HISTFILE": ""}):
            self.assertEqual(errhelp.last_command(), "cargo build --token [removed]")


@unittest.skipIf(errhelp.WIN, "ps based")
class Watching(Sandbox):
    def test_watch_foreground_job_speaks_when_it_exits(self):
        self.ctx.window = {"address": "0x1", "class": "kitty", "title": "fish"}
        alive = {"v": True}
        done = threading.Event()
        self.ctx.emit = lambda ev, data: (self.events.append((ev, data)), ev == "say" and "has finished" in str(data) and done.set())
        with mock.patch.object(errhelp, "window_pid", return_value=100), \
                mock.patch.object(errhelp, "process_table", return_value=errhelp.parse_ps(PS)), \
                mock.patch.object(errhelp, "pid_alive", side_effect=lambda pid: alive["v"]), \
                mock.patch.object(errhelp, "scrollback_text", return_value="error: linker `cc` not found\n"), \
                mock.patch.object(errhelp.WATCHES, "add", wraps=lambda pid, label, cb, poll=0.01: errhelp.Watches.add(errhelp.WATCHES, pid, label, cb, 0.01)):
            res = errhelp.run({"do": "errhelp", "what": "watch", "target": "this"}, self.ctx)
            self.assertIn("watching cargo", res)
            self.assertIn("cargo finishes", self.said())
            time.sleep(0.05)
            self.assertFalse(done.is_set())
            alive["v"] = False
            self.assertTrue(done.wait(5))
        self.assertIn("cargo has finished after", self.said())
        self.assertIn("It may have failed", self.said())
        self.assertEqual(errhelp.WATCHES.items, {})

    def test_idle_terminal(self):
        self.ctx.window = {"address": "0x1", "class": "kitty", "title": "fish"}
        with mock.patch.object(errhelp, "window_pid", return_value=100), \
                mock.patch.object(errhelp, "process_table", return_value=errhelp.parse_ps(PS_IDLE)):
            res = errhelp.run({"do": "errhelp", "what": "watch", "target": "this"}, self.ctx)
        self.assertIn("Nothing is running", res)

    def test_watch_by_name(self):
        with mock.patch.object(errhelp, "process_table", return_value=errhelp.parse_ps(PS)), \
                mock.patch.object(errhelp.WATCHES, "add") as add:
            res = errhelp.run({"do": "errhelp", "what": "watch", "target": "rustc"}, self.ctx)
        self.assertEqual(add.call_args[0][0], 301)
        self.assertIn("watching rustc", res)

    def test_watch_unknown_name(self):
        with mock.patch.object(errhelp, "process_table", return_value=errhelp.parse_ps(PS)):
            self.assertIn("don't see ffmpeg running", errhelp.run({"do": "errhelp", "what": "watch", "target": "ffmpeg"}, self.ctx))

    def test_watching_a_real_process(self):
        import subprocess
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.4)"])
        done = threading.Event()
        errhelp.WATCHES.add(p.pid, "sleeper", lambda item: done.set(), poll=0.05)
        p.wait()
        self.assertTrue(done.wait(5))

    def test_watch_nimbus_own_run(self):
        r = errhelp.Run("x", self.tmp, "pytest tests", "tests")
        with errhelp.RUNNER.lock:
            errhelp.RUNNER.active[r.id] = r
        res = errhelp.run({"do": "errhelp", "what": "watch", "target": "this"}, self.ctx)
        self.assertIn("already reports", res)


class State(Sandbox):
    def test_state_file_is_private(self):
        errhelp.remember_repo("/x")
        path = errhelp._state_path()
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(errhelp.load_state()["last_repo"], "/x")

    def test_corrupt_state_is_ignored(self):
        write(errhelp.STATE_DIR, "state.json", "{not json")
        self.assertEqual(errhelp.load_state(), {})


class Hooks(unittest.TestCase):
    def test_nimbusd_routes_the_phrases(self):
        import nimbusd
        bridge = mock.Mock(up=False)
        with mock.patch.object(nimbusd.desktop, "active_window", return_value={"app": "kitty", "class": "kitty"}):
            for phrase, what in (("why did that fail", "explain"), ("fix it", "fix"), ("run the tests", "tests"),
                                 ("rerun failed", "rerun"), ("tell me when this build finishes", "watch"), ("have claude fix it", "claude")):
                fp = nimbusd.fast_path(phrase, bridge)
                self.assertIsNotNone(fp, phrase)
                self.assertEqual((fp[1][0]["do"], fp[1][0]["what"]), ("errhelp", what), phrase)

    def test_label_and_icon_exist(self):
        import nimbusd
        self.assertIn("errhelp", nimbusd.ICONS)
        task = nimbusd.Task(mock.Mock(), "x", True)
        self.assertEqual(task.label({"do": "errhelp", "what": "tests"}), "Run the tests")

    def test_extension_exposes_console_errors(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        extras = open(os.path.join(root, "extension", "src", "ops", "extras.js"), encoding="utf-8").read()
        self.assertIn('registerOp("console_errors"', extras)
        # the rewritten extension has no static content scripts: the capture script is registered once all-site access is granted
        self.assertIn('js: ["console_capture.js"]', extras)
        self.assertIn('world: "MAIN"', extras)
        self.assertIn('runAt: "document_start"', extras)
        self.assertTrue(os.path.exists(os.path.join(root, "extension", "console_capture.js")))

    def test_config_repo_reads_the_config(self):
        d = tempfile.mkdtemp()
        write(d, "config.json", json.dumps({"errhelp": {"repo": "/srv/app"}}))
        with mock.patch.object(errhelp, "CONFIG_DIR", d):
            self.assertEqual(errhelp.config_repo(), "/srv/app")


if __name__ == "__main__":
    unittest.main()
