# SPDX-License-Identifier: MIT
"""Shared CLI plumbing: argv secret guard, env scrubbing, timeouts, pins, throttle, parsing."""
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from wallet.backends import _cli  # noqa: E402
from wallet.backends._cli import (BinaryChanged, BinaryPins, CliTimeout, SecretInArgv, Throttle, clean_env, parse_json,  # noqa: E402
                                  parse_json_stream, run_cli, split_origins)
from wallet.backends.base import BackendUnavailable, Locked  # noqa: E402
from wallet.backends._external import build_binding, origins_from_urls  # noqa: E402
from tests.winpaths import assert_mode, make_symlink  # noqa: E402


POSIX = os.name != "nt"
posix_only = unittest.skipUnless(POSIX, "POSIX file modes / symlinks (Windows protects the profile by ACL)")


def script(d, name, body):
    """A runnable fake program. POSIX: an extensionless #!python file. Windows cannot run that, so it is <name>.cmd
    calling <name>.py."""
    p = os.path.join(d, name)
    if not POSIX:
        open(p + ".py", "w").write(body)
        open(p + ".cmd", "w").write('@"%s" "%s.py" %%*\r\n' % (sys.executable, p))
        return p + ".cmd"
    open(p, "w").write("#!%s\n%s" % (sys.executable, body))
    os.chmod(p, 0o755)
    return p


def plain_file(d, name, body):
    """A file that is only pinned and hashed, never run: same bytes on every OS."""
    p = os.path.join(d, name)
    open(p, "w").write("#!%s\n%s" % (sys.executable, body))
    os.chmod(p, 0o755)
    return p


class TestRunCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.echo = script(self.tmp.name, "echo", "import sys,os,json\nprint(json.dumps({'argv':sys.argv[1:],'env':sorted(os.environ),"
                                                  "'stdin':sys.stdin.read()}))\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_secret_in_argv_refused_before_start(self):
        marker = os.path.join(self.tmp.name, "ran")
        p = script(self.tmp.name, "touch", "import sys\nopen(%r,'w').write('x')\n" % marker)
        for bad in (["--password", "hunter2-CANARY"], ["a=hunter2-CANARY"], ["xhunter2-CANARYx"]):
            with self.subTest(bad=bad), self.assertRaises(SecretInArgv):
                run_cli(p, bad, env={}, forbidden=["hunter2-CANARY"])
        self.assertFalse(os.path.exists(marker))
        run_cli(p, ["fine"], env={}, forbidden=["hunter2-CANARY"])
        self.assertTrue(os.path.exists(marker))

    def test_exact_env_and_stdin_only(self):
        r = run_cli(self.echo, ["x"], env={"ONLY": "1"}, stdin=b"secret-on-stdin")
        d = parse_json(r.stdout)
        self.assertEqual(d["argv"], ["x"])
        self.assertEqual(d["stdin"], "secret-on-stdin")
        self.assertIn("ONLY", d["env"])
        self.assertNotIn("HOME", d["env"])

    def test_no_shell_interpretation(self):
        args = ["$(touch /tmp/x)", ";", "&&", "`id`"] if POSIX else ["$(touch x)", "`id`"]   # cmd.exe parses & | ; < > itself
        r = run_cli(self.echo, args, env={})
        self.assertEqual(parse_json(r.stdout)["argv"], args)

    def test_timeout_kills_process_group(self):
        marker = os.path.join(self.tmp.name, "child-alive")
        child = script(self.tmp.name, "child", "import time\ntime.sleep(1.5)\nopen(%r, 'w').write('x')\n" % marker)
        p = script(self.tmp.name, "slow", "import subprocess, time\nsubprocess.Popen([%r])\ntime.sleep(30)\n" % child)
        with self.assertRaises(CliTimeout):
            run_cli(p, [], env={}, timeout=0.5)
        import time
        time.sleep(2)
        self.assertFalse(os.path.exists(marker))

    def test_exit_code_and_stderr_are_captured_lowercased_and_bounded(self):
        p = script(self.tmp.name, "fail", "import sys\nsys.stderr.write('BAD '*2000)\nsys.exit(3)\n")
        r = run_cli(p, [], env={})
        self.assertEqual(r.returncode, 3)
        self.assertFalse(r.ok)
        self.assertTrue(r.stderr.startswith("bad ") and len(r.stderr) <= 2000)

    def test_missing_binary(self):
        with self.assertRaises(BackendUnavailable):
            run_cli("/nonexistent/prog", [], env={})


class TestEnv(unittest.TestCase):
    def test_allowlist_and_never_list(self):
        with mock.patch.dict(os.environ, {"AWS_SECRET_ACCESS_KEY": "x", "NODE_TLS_REJECT_UNAUTHORIZED": "0", "PATH": "/usr/bin"}):
            e = clean_env({"NODE_OPTIONS": "--inspect", "BW_SESSION": "s"}, passthrough=["AWS_SECRET_ACCESS_KEY"])
        self.assertNotIn("NODE_TLS_REJECT_UNAUTHORIZED", e)
        self.assertNotIn("NODE_OPTIONS", e)
        self.assertEqual(e["BW_SESSION"], "s")
        self.assertEqual(e["PATH"], "/usr/bin")
        with mock.patch.dict(os.environ, {"AWS_SECRET_ACCESS_KEY": "x"}):
            self.assertNotIn("AWS_SECRET_ACCESS_KEY", clean_env())


class TestPins(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.bin = plain_file(self.tmp.name, "tool", "print(1)\n")
        self.pins = BinaryPins(os.path.join(self.tmp.name, "pins.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_tofu_then_same_ok(self):
        self.assertEqual(self.pins.resolve("tool", self.bin), os.path.realpath(self.bin))
        self.assertEqual(self.pins.resolve("tool", self.bin), os.path.realpath(self.bin))

    def test_content_change_refused_until_approved(self):
        self.pins.resolve("tool", self.bin)
        open(self.bin, "a").write("# x\n")
        with self.assertRaises(BinaryChanged):
            BinaryPins(self.pins.path).resolve("tool", self.bin)       # fresh process: no stat cache
        BinaryPins(self.pins.path).approve("tool", self.bin)
        BinaryPins(self.pins.path).resolve("tool", self.bin)

    def test_same_size_same_mtime_swap_still_caught_by_new_process(self):
        self.pins.resolve("tool", self.bin)
        st = os.stat(self.bin)
        data = open(self.bin).read().replace("print(1)", "print(2)")
        open(self.bin, "w").write(data)
        os.utime(self.bin, ns=(st.st_atime_ns, st.st_mtime_ns))
        with self.assertRaises(BinaryChanged):
            BinaryPins(self.pins.path).resolve("tool", self.bin)

    def test_path_change_refused(self):
        self.pins.resolve("tool", self.bin)
        other = plain_file(self.tmp.name, "tool2", "print(1)\n")
        with self.assertRaises(BinaryChanged):
            self.pins.resolve("tool", other)

    @posix_only
    def test_symlink_is_resolved_to_target(self):
        link = os.path.join(self.tmp.name, "link")
        make_symlink(self.bin, link)
        self.assertEqual(self.pins.resolve("tool", link), os.path.realpath(self.bin))

    @posix_only
    def test_refusals(self):
        os.chmod(self.bin, 0o666)
        with self.assertRaises(BackendUnavailable):
            self.pins.resolve("tool", self.bin)
        os.chmod(self.bin, 0o755)
        os.chmod(self.bin, 0o644)
        with self.assertRaises(BackendUnavailable):               # not executable
            self.pins.resolve("tool", self.bin)
        with self.assertRaises(BackendUnavailable):
            self.pins.resolve("tool", self.tmp.name)               # a directory
        with self.assertRaises(BackendUnavailable):
            self.pins.resolve("tool", "/does/not/exist")

    @posix_only
    def test_pin_file_is_private_and_holds_no_secrets(self):
        self.pins.resolve("tool", self.bin)
        assert_mode(self, self.pins.path, 0o600)
        self.pins.forget("tool")
        self.assertEqual(open(self.pins.path).read().strip().replace(" ", ""), "{}")


class TestThrottle(unittest.TestCase):
    def test_backoff(self):
        t = [0.0]
        th = Throttle(lambda: t[0])
        for _ in range(4):
            th.failed()
            th.check()
        th.failed()
        with self.assertRaises(Locked):
            th.check()
        t[0] += 1.1
        th.check()
        th.failed()
        t[0] += 1.1
        with self.assertRaises(Locked):
            th.check()
        th.ok()
        th.check()


class TestParsing(unittest.TestCase):
    def test_json_stream(self):
        self.assertEqual(parse_json_stream(b'{"a":1}\n{"b":2} [3]'), [{"a": 1}, {"b": 2}, [3]])
        self.assertEqual(parse_json_stream(b"  "), [])
        with self.assertRaises(BackendUnavailable):
            parse_json_stream(b'{"a":1} nope')
        with self.assertRaises(BackendUnavailable):
            parse_json(b"nope")

    def test_origins(self):
        self.assertEqual(split_origins("HTTPS://A.test, https://b.test;https://c.test"),
                         ["https://a.test", "https://b.test", "https://c.test"])
        b = build_binding("https://a.test http://insecure.test https://x.test/path https://ok.test:8443", None, [])
        self.assertEqual(b.origins, ["https://a.test", "https://ok.test:8443"])      # http, paths dropped
        self.assertEqual(origins_from_urls(["https://Blinkit.com/a?b", "http://x.test", "javascript:alert(1)",
                                            "https://blinkit.com:443/", "https://é.test/"]), ["https://blinkit.com"])
        # explicit empty string falls back to the URLs; typo-only explicit list does NOT widen to URLs
        self.assertEqual(build_binding("", None, ["https://u.test/"]).origins, ["https://u.test"])
        self.assertEqual(build_binding("not-an-origin", None, ["https://u.test/"]).origins, [])


if __name__ == "__main__":
    unittest.main()
