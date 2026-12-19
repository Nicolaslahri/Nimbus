import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sandbox  # noqa: E402

REAL = sandbox.detect() in ("bwrap", "docker", "podman")
OUT = tempfile.mkdtemp(prefix="sbx-test-out-")


def go(code, lang="python", **kw):
    kw.setdefault("out_root", OUT)
    return sandbox.run(code, lang, **kw)


class Pure(unittest.TestCase):
    def test_lang_aliases(self):
        self.assertEqual(sandbox.norm_lang("py"), "python")
        self.assertEqual(sandbox.norm_lang("SH"), "bash")
        with self.assertRaises(sandbox.SandboxError):
            sandbox.norm_lang("ruby")

    def test_bwrap_argv_network_toggle(self):
        off = sandbox.bwrap_argv("/w", ["python3", "x"], False)
        on = sandbox.bwrap_argv("/w", ["python3", "x"], True)
        self.assertIn("--unshare-all", off)
        self.assertNotIn("--share-net", off)
        self.assertIn("--share-net", on)
        i = off.index("--ro-bind")
        self.assertEqual(off[i:i + 3], ["--ro-bind", "/", "/"])
        self.assertEqual(off[-2:], ["python3", "x"])

    def test_container_argv_hardened(self):
        a = sandbox.container_argv("docker", "/w", ["python3", "x"], False, "n", "img", 256)
        for flag in ("--read-only", "--cap-drop", "--pids-limit", "--network"):
            self.assertIn(flag, a)
        self.assertEqual(a[a.index("--network") + 1], "none")
        self.assertNotIn("--network", sandbox.container_argv("podman", "/w", ["x"], True, "n", "img", 256))

    def test_guard_shows_code_network_and_risks(self):
        t = sandbox.guard_summary("import requests\nprint(1)", "python", True, backend="bwrap")
        self.assertIn("import requests", t)
        self.assertIn("NETWORK: ON", t)
        self.assertIn("talks to the network", t)
        t = sandbox.guard_summary("print(1)", "python", False, backend="bwrap")
        self.assertIn("Network: off", t)
        t = sandbox.guard_summary("print(1)", "python", False, backend="jobobject")
        self.assertIn("cannot block", t)
        self.assertIn("NONE", sandbox.guard_summary("print(1)", "python", False, backend="none"))

    def test_refusals(self):
        with self.assertRaises(sandbox.SandboxError):
            go("print(1)", backend="none")  # no sandbox, unsandboxed off
        with self.assertRaises(sandbox.SandboxError):
            go("   ")
        with self.assertRaises(sandbox.SandboxError):
            go("print(1)", cfg={"sandbox": {"enabled": False}})
        with self.assertRaises(sandbox.SandboxError):
            go("print(1)", network=True, cfg={"sandbox": {"allow_network": False}}, backend="bwrap")

    def test_mac_has_no_backend(self):
        with mock.patch.object(sandbox, "IS_MAC", True), mock.patch.object(sandbox, "IS_WIN", False):
            self.assertEqual(sandbox.detect(), "none")

    def test_windows_picks_job_object(self):
        with mock.patch.object(sandbox, "IS_WIN", True):
            self.assertEqual(sandbox.detect(), "jobobject")

    def test_docker_runs_through_mock(self):
        calls = []

        class P:
            returncode = 0
            pid = 1
            stdout = __import__("io").BytesIO(b"hi\n")
            stderr = __import__("io").BytesIO(b"")

            def wait(self, timeout=None):
                return 0

        def fake(argv, **kw):
            calls.append(argv)
            return P()

        with mock.patch.object(sandbox.subprocess, "Popen", fake):
            r = go("print('hi')", backend="docker")
        self.assertEqual(r.stdout, "hi\n")
        self.assertEqual(calls[0][:2], ["docker", "run"])
        self.assertIn("none", calls[0])
        self.assertTrue(r.network_enforced)

    def test_card(self):
        c = sandbox.card(sandbox.Result(ok=False, rc=None, timed_out=True))
        self.assertEqual(c["title"], "Timed out")


@unittest.skipUnless(REAL, "no bwrap/docker/podman here")
class Real(unittest.TestCase):
    def test_python_runs(self):
        r = go("print(sum(range(10)))")
        self.assertTrue(r.ok, r.stderr)
        self.assertEqual(r.stdout.strip(), "45")

    def test_bash_runs(self):
        r = go("echo $((6*7))", "bash")
        self.assertEqual(r.stdout.strip(), "42")

    def test_output_files_and_input_copy(self):
        d = tempfile.mkdtemp()
        src = os.path.join(d, "in.csv")
        open(src, "w").write("a,b\n1,2\n")
        r = go("import csv;rows=list(csv.reader(open('in.csv')));open('out.txt','w').write(str(rows))", files=[src])
        self.assertTrue(r.ok, r.stderr)
        self.assertEqual([f["name"] for f in r.files], ["out.txt"])
        self.assertIn("'1', '2'", open(r.files[0]["path"]).read())
        self.assertEqual(open(src).read(), "a,b\n1,2\n")  # the original is untouched
        shutil.rmtree(d)

    def test_timeout_enforced(self):
        r = go("import time;time.sleep(30)", timeout=2)
        self.assertTrue(r.timed_out)
        self.assertFalse(r.ok)
        self.assertLess(r.seconds, 8)

    def test_timeout_kills_children(self):
        r = go("sleep 30 & sleep 30; echo no", "bash", timeout=2)
        self.assertTrue(r.timed_out)
        self.assertLess(r.seconds, 8)

    def test_memory_limit(self):
        r = go("x = bytearray(3*10**9)\nprint('allocated')", cfg={"sandbox": {"memory_mb": 256}})
        self.assertFalse(r.ok)
        self.assertNotIn("allocated", r.stdout)

    def test_output_capped(self):
        r = go("print('x'*500000)", cfg={"sandbox": {"max_output_chars": 1000}})
        self.assertLessEqual(len(r.stdout), 1000)
        self.assertTrue(r.truncated)

    def test_cannot_write_system(self):
        r = go("open('/etc/nimbus-escape','w').write('x')")
        self.assertFalse(r.ok)
        self.assertFalse(os.path.exists("/etc/nimbus-escape"))
        r = go("open('/usr/nimbus-escape','w')")
        self.assertFalse(r.ok)

    def test_home_hidden(self):
        secret = os.path.join(os.path.expanduser("~"), ".nimbus-sbx-secret-test")
        open(secret, "w").write("s3cret")
        try:
            r = go(f"print(open({secret!r}).read())")
            self.assertFalse(r.ok)
            self.assertNotIn("s3cret", r.stdout)
        finally:
            os.remove(secret)

    def test_tmp_write_does_not_persist(self):
        go("open('/tmp/nimbus-persist','w').write('x')")
        self.assertFalse(os.path.exists("/tmp/nimbus-persist"))

    def test_network_off_by_default(self):
        r = go("import socket\nsocket.create_connection(('1.1.1.1', 53), 3)")
        self.assertFalse(r.ok)
        self.assertTrue(r.network_enforced)
        r = go("import socket;print(sorted(n for _, n in socket.if_nameindex()))")
        self.assertEqual(r.stdout.strip(), "['lo']")

    def test_network_on_shares_host_interfaces(self):
        names = {"lo"}
        import socket
        host = {n for _, n in socket.if_nameindex()}
        r = go("import socket;print(sorted(n for _, n in socket.if_nameindex()))", network=True)
        self.assertEqual(r.stdout.strip(), str(sorted(host)))

    def test_cannot_see_host_processes_or_env(self):
        with mock.patch.dict(os.environ, {"NIMBUS_SBX_SECRET": "topsecret"}):
            r = go("import os;print(os.environ.get('NIMBUS_SBX_SECRET'));print(len(os.listdir('/proc')) < 40)")
        self.assertIn("None", r.stdout)
        self.assertNotIn("topsecret", r.stdout)

    def test_symlink_not_exfiltrated(self):
        r = go("import os;os.symlink('/etc/passwd','leak.txt')")
        self.assertEqual(r.files, [])

    def test_file_size_cap(self):
        r = go("open('big','wb').write(b'0'*(5*2**20))", cfg={"sandbox": {"file_mb": 1}})
        self.assertFalse(r.ok)

    def test_failing_script_reports(self):
        r = go("raise SystemExit(3)")
        self.assertEqual(r.rc, 3)
        self.assertFalse(r.ok)


class Hook(unittest.TestCase):
    def test_nimbusd_run_code_asks_first(self):
        import nimbusd
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.dry, t.ask_deletes, t.stopped, t.scheduled = False, False, False, None
        t.d = mock.Mock()
        t.hands, t.page = mock.Mock(), None
        t.confirm = mock.Mock(return_value=False)
        with mock.patch.object(nimbusd, "emit"):
            with self.assertRaises(PermissionError):
                t.act({"do": "run_code", "code": "print(1)"}, [])
        shown = t.confirm.call_args[0][0]
        self.assertIn("print(1)", shown)

    def test_dry_run_does_not_run(self):
        import nimbusd
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.dry, t.ask_deletes, t.stopped, t.scheduled = True, False, False, None
        t.d = mock.Mock()
        t.hands, t.page = mock.Mock(), None
        t.confirm = mock.Mock()
        with mock.patch.object(sandbox, "run") as run:
            nimbusd_ret = t.act({"do": "run_code", "code": "print(1)"}, [])
        run.assert_not_called()
        t.confirm.assert_not_called()
        self.assertIn("dry", nimbusd_ret)


if __name__ == "__main__":
    unittest.main()
