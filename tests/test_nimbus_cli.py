import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import json
import os
import socket
import stat
import tempfile
import threading
import unittest
from unittest import mock

import nimbus_cli as cli


class FakeBackend:
    def __init__(self):
        self.calls = []

    def status(self):
        return {"running": True, "model": "m", "busy": False}

    def instant(self, text):
        self.calls.append(("instant", text))
        if text == "volume 30":
            return cli.reply(True, say="Volume 30", cards=[{"type": "info"}])
        return None

    def ai(self, text, timeout, ask=False):
        self.calls.append(("ai", text, ask))
        return cli.reply(True, how="ai", say="done: " + text)


class Handle(unittest.TestCase):
    def setUp(self):
        self.b = FakeBackend()

    def h(self, **req):
        return cli.handle({"v": 1, **req}, self.b)

    def test_status(self):
        r = self.h(verb="status")
        self.assertTrue(r["ok"]); self.assertEqual(r["how"], "status"); self.assertEqual(r["model"], "m")

    def test_do_instant_skips_ai(self):
        r = self.h(verb="do", text="volume 30")
        self.assertEqual((r["how"], r["say"]), ("instant", "Volume 30"))
        self.assertEqual([c[0] for c in self.b.calls], ["instant"])

    def test_do_falls_back_to_ai(self):
        r = self.h(verb="do", text="close chrome")
        self.assertEqual(r["how"], "ai")

    def test_no_ai_exit_4(self):
        r = self.h(verb="do", text="close chrome", no_ai=True)
        self.assertFalse(r["ok"]); self.assertEqual(r["code"], cli.NO_MATCH)
        self.assertNotIn("ai", [c[0] for c in self.b.calls])

    def test_ask_goes_straight_to_ai_with_stdin(self):
        r = self.h(verb="ask", text="summarize", stdin="hello file")
        self.assertEqual(self.b.calls, [("ai", "summarize\n\n--- input ---\nhello file", True)])
        self.assertTrue(r["ok"])

    def test_ask_no_ai_is_usage(self):
        self.assertEqual(self.h(verb="ask", text="x", no_ai=True)["code"], cli.USAGE)

    def test_bad_requests(self):
        self.assertEqual(self.h(verb="nope")["code"], cli.USAGE)
        self.assertEqual(self.h(verb="do", text="  ")["code"], cli.USAGE)
        self.assertEqual(cli.handle([1], self.b)["code"], cli.USAGE)
        self.assertEqual(cli.handle({"v": 9, "verb": "status"}, self.b)["code"], cli.USAGE)
        self.assertEqual(self.h(verb="do", text="x", timeout="abc")["code"], cli.USAGE)

    def test_non_ascii_token_is_denied_not_a_crash(self):
        self.assertEqual(cli.handle({"verb": "status", "token": "t\u00e9"}, self.b, token="t")["code"], cli.DENIED)

    def test_token(self):
        self.assertEqual(cli.handle({"verb": "status"}, self.b, token="t")["code"], cli.DENIED)
        self.assertTrue(cli.handle({"verb": "status", "token": "t"}, self.b, token="t")["ok"])

    def test_backend_exception_contained(self):
        self.b.status = mock.Mock(side_effect=RuntimeError("boom"))
        r = self.h(verb="status")
        self.assertFalse(r["ok"]); self.assertIn("boom", r["error"])

    def test_stdin_capped(self):
        self.h(verb="ask", text="s", stdin="x" * (cli.MAX_STDIN + 500))
        self.assertLessEqual(len(self.b.calls[0][1]), cli.MAX_STDIN + 60)


@unittest.skipIf(cli.WIN, "unix socket round trip")
class SocketRoundTrip(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nimbus-cli-test-")
        self.path = os.path.join(self.dir, "nimbus.sock")
        self.srv = cli.Server(FakeBackend(), path=self.path, tcp=False)
        self.srv.start()
        self.env = mock.patch.dict(os.environ, {"NIMBUS_SOCKET": self.path})
        self.env.start()

    def tearDown(self):
        self.env.stop(); self.srv.stop()
        os.rmdir(self.dir)

    def run_cli(self, *argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(list(argv), stdin=io.StringIO(stdin), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_socket_is_mode_600(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_verbs(self):
        code, out, _ = self.run_cli("do", "volume 30")
        self.assertEqual((code, out), (0, "Volume 30\n"))
        code, out, _ = self.run_cli("ask", "summarize", stdin="")
        self.assertEqual(code, 0); self.assertIn("done: summarize", out)
        code, out, _ = self.run_cli("status")
        self.assertEqual(code, 0); self.assertIn("idle", out)

    def test_json_and_exit_codes(self):
        code, out, _ = self.run_cli("do", "--json", "volume 30")
        self.assertEqual(json.loads(out)["cards"], [{"type": "info"}])
        code, out, err = self.run_cli("do", "--no-ai", "close chrome")
        self.assertEqual(code, cli.NO_MATCH); self.assertIn("no instant command", err)
        self.assertEqual(self.run_cli("do")[0], cli.USAGE)
        self.assertEqual(self.run_cli("bogus")[0], cli.USAGE)

    def test_garbage_does_not_kill_server(self):
        s = socket.socket(socket.AF_UNIX); s.connect(self.path); s.sendall(b"not json\n")
        self.assertEqual(json.loads(s.recv(4096))["code"], cli.USAGE); s.close()
        self.assertTrue(cli.request({"verb": "status"})["ok"])

    def test_second_server_refused_stale_socket_replaced(self):
        with self.assertRaises(OSError):
            cli.Server(FakeBackend(), path=self.path, tcp=False).start()
        self.srv.stop()
        open(self.path, "w").close()  # a stale leftover
        self.srv = cli.Server(FakeBackend(), path=self.path, tcp=False)
        self.srv.start()
        self.assertTrue(cli.request({"verb": "status"})["ok"])

    def test_not_running(self):
        self.srv.stop()
        code, _, err = self.run_cli("status")
        self.assertEqual(code, cli.NOT_RUNNING); self.assertIn("not running", err)
        code, out, _ = self.run_cli("--json", "status")
        self.assertEqual(json.loads(out)["code"], cli.NOT_RUNNING)


class TcpRoundTrip(unittest.TestCase):
    def test_token_port(self):
        d = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": d, "APPDATA": d, "NIMBUS_CLI_TCP": "1"}):
            srv = cli.Server(FakeBackend(), tcp=True)
            addr = srv.start()
            try:
                self.assertEqual(addr[0], "127.0.0.1")
                info = json.load(open(cli.tcp_info_path()))
                if not cli.WIN:
                    self.assertEqual(stat.S_IMODE(os.stat(cli.tcp_info_path()).st_mode), 0o600)
                self.assertTrue(cli.request({"verb": "status"})["ok"])
                s = socket.create_connection(("127.0.0.1", info["port"]))  # no token
                s.sendall(cli.encode({"v": 1, "verb": "status"}))
                self.assertEqual(json.loads(s.recv(4096))["code"], cli.DENIED); s.close()
            finally:
                srv.stop()
            self.assertFalse(os.path.exists(cli.tcp_info_path()))


class DaemonBackendTest(unittest.TestCase):
    def make(self):
        nd = mock.Mock()
        taps = []
        nd.add_tap.side_effect = taps.append
        nd.remove_tap.side_effect = lambda f: taps.remove(f)
        d = mock.Mock(task=None, model="m")
        d.bridge.up = True
        return cli.DaemonBackend(d, nd), d, nd, taps

    def test_ai_collects_say_and_exit(self):
        b, d, nd, taps = self.make()
        d.start.side_effect = lambda o: (taps[0]("say", "Closed"), taps[0]("exit", {"ok": True, "ms": 3}))
        r = b.ai("close chrome", 5)
        self.assertEqual((r["ok"], r["say"]), (True, "Closed"))
        self.assertEqual(d.start.call_args[0][0]["ask_deletes"], True)  # confirm-first stays on
        self.assertEqual(taps, [])

    def test_ai_failure_and_timeout_and_busy(self):
        b, d, nd, taps = self.make()
        d.start.side_effect = lambda o: taps[0]("exit", {"ok": False, "error": "nope"})
        r = b.ai("x", 5); self.assertEqual((r["ok"], r["error"], r["code"]), (False, "nope", cli.FAILED))
        d.start.side_effect = None
        d.task = mock.Mock(_running=False)
        r = b.ai("x", 0.05); self.assertEqual(r["code"], cli.TIMEOUT); d.task.stop.assert_called()
        d.task = mock.Mock(_running=True, text="old")
        self.assertEqual(b.ai("x", 1)["code"], cli.BUSY)
        self.assertTrue(b.status()["busy"])

    def test_instant_runs_quick(self):
        b, d, nd, taps = self.make()
        nd.fix_names.side_effect = lambda t: t
        nd.quick.NeedInfo = type("NI", (Exception,), {})
        nd.quick.match.return_value = ("Time", {"do": "say_time"})
        def run(a, emit):
            emit("card", {"type": "info"}); return "It's noon"
        nd.quick.run.side_effect = run
        r = b.instant("what time is it")
        self.assertEqual((r["ok"], r["say"], r["cards"]), (True, "It's noon", [{"type": "info"}]))
        nd.quick.match.return_value = None
        self.assertIsNone(b.instant("zzz"))


class WiredIn(unittest.TestCase):
    def test_emit_taps(self):
        import nimbusd
        seen = []
        f = lambda ev, data: seen.append((ev, data))
        nimbusd.add_tap(f)
        with mock.patch.object(nimbusd, "log_line"), mock.patch.object(nimbusd.sys, "stdout", io.StringIO()):
            nimbusd.emit("say", "hi")
        nimbusd.remove_tap(f)
        # a shown (not spoken) say now also relays a "voice" reply line to the listener (follow-up window), so only the say matters
        self.assertEqual([e for e in seen if e[0] == "say"], [("say", "hi")])


if __name__ == "__main__":
    unittest.main()
