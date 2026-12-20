"""Failure injection: a brain that raises, a bridge that drops, a task that hangs, a log that grows."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import base64
import http.server
import io
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from tests import tmp_profile
tmp_profile.install()   # usage.jsonl / history.db must not land in the real profile
import nimbusd
import reliability


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class LogRotation(unittest.TestCase):
    def test_keeps_three_old_files(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "n.log")
            for i in range(8):
                reliability.append_log(path, "x" * 200 + str(i), max_bytes=150, keep=3)
            names = sorted(os.listdir(d))
            self.assertEqual(names, ["n.log", "n.log.1", "n.log.2", "n.log.3"])
            self.assertIn("7", open(path).read())

    def test_threads_do_not_lose_lines(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "n.log")
            ts = [threading.Thread(target=lambda i=i: [reliability.append_log(path, f"t{i} line {j}") for j in range(50)])
                  for i in range(8)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(len(open(path).read().splitlines()), 400)


class Hooks(unittest.TestCase):
    def test_thread_crash_is_logged_with_its_name(self):
        seen = []
        old_t, old_s = reliability.threading.excepthook, reliability.sys.excepthook
        self.addCleanup(setattr, reliability.threading, "excepthook", old_t)
        self.addCleanup(setattr, reliability.sys, "excepthook", old_s)
        reliability.install_excepthooks(lambda where, trace: seen.append((where, trace)))

        def boom():
            raise ValueError("kaboom")
        t = threading.Thread(target=boom, name="warm-thread")
        t.start()
        t.join()
        self.assertEqual(seen[0][0], "thread warm-thread")
        self.assertIn("kaboom", seen[0][1])


class FakeTask:
    def __init__(self):
        self._running, self.stopped, self.why, self.text = True, False, "", "do it"

    def stop(self, why):
        self.stopped, self.why = True, why


class WatchdogTests(unittest.TestCase):
    def make(self, task, **kw):
        self.clock = Clock()
        self.progress = [self.clock()]
        self.forced = []
        return reliability.Watchdog(lambda: task, lambda t, m: self.forced.append(m), clock=self.clock,
                                    progress=lambda: self.progress[0], **kw)

    def test_active_task_is_left_alone(self):
        t = FakeTask()
        w = self.make(t, stall_s=60)
        for _ in range(10):
            self.clock.t += 30
            self.progress[0] = self.clock.t  # events keep arriving
            self.assertEqual(w.check(), "")
        self.assertFalse(t.stopped)

    def test_stalled_task_is_stopped_then_abandoned(self):
        t = FakeTask()
        w = self.make(t, stall_s=60, grace_s=8)
        w.check()
        self.clock.t += 61
        self.assertEqual(w.check(), "stopping")
        self.assertTrue(t.stopped)
        self.assertIn("no progress", t.why)
        self.clock.t += 5
        self.assertEqual(w.check(), "")
        self.clock.t += 5
        self.assertEqual(w.check(), "forced")
        self.assertIn("no progress", self.forced[0])

    def test_task_that_ends_after_stop_is_not_forced(self):
        t = FakeTask()
        w = self.make(t, stall_s=60)
        self.clock.t += 61
        w.check()
        t._running = False
        self.clock.t += 30
        self.assertEqual(w.check(), "")
        self.assertEqual(self.forced, [])

    def test_total_limit(self):
        t = FakeTask()
        w = self.make(t, stall_s=10_000, max_s=300)
        w.check()
        for _ in range(11):
            self.clock.t += 30
            self.progress[0] = self.clock.t
            r = w.check()
        self.assertEqual(r, "stopping")
        self.assertIn("ran for more than 5 minutes", t.why)

    def test_stop_the_task_ignores_is_forced(self):
        t = FakeTask()
        w = self.make(t, grace_s=8)
        t.stop("stopped")  # the user pressed Stop; the thread is blocked and never ends
        w.check()
        self.clock.t += 9
        self.assertEqual(w.check(), "forced")
        self.assertIn("did not respond", self.forced[0])

    def test_new_task_gets_a_fresh_clock(self):
        a, b = FakeTask(), FakeTask()
        cur = [a]
        clock = Clock()
        w = reliability.Watchdog(lambda: cur[0], lambda *x: None, stall_s=60, clock=clock, progress=lambda: 0.0)
        w.check()
        clock.t += 50
        cur[0] = b
        w.check()
        clock.t += 50
        self.assertEqual(w.check(), "")  # 50 s into b, not 100


class Supervisor(unittest.TestCase):
    def test_survives_one_bad_command(self):
        calls, errors = [], []

        def loop():
            calls.append(1)
            if len(calls) == 1:
                raise KeyError("bad command")
        self.assertTrue(reliability.supervise(loop, errors.append))
        self.assertEqual((len(calls), len(errors)), (2, 1))

    def test_crash_loop_gives_up(self):
        clock = Clock()

        def loop():
            raise RuntimeError("always")
        self.assertFalse(reliability.supervise(loop, lambda e: None, max_crashes=5, clock=clock))


class Classification(unittest.TestCase):
    def test_transient(self):
        self.assertTrue(reliability.is_transient(ConnectionResetError()))
        e = OSError()
        e.code = 503
        self.assertTrue(reliability.is_transient(e))
        e.code = 401
        self.assertFalse(reliability.is_transient(e))
        self.assertFalse(reliability.is_transient(TimeoutError()))

    def test_brain_died(self):
        self.assertTrue(reliability.brain_died(RuntimeError("Claude stopped: killed")))
        self.assertTrue(reliability.brain_died(TimeoutError("Claude did not answer in 40 s")))
        self.assertFalse(reliability.brain_died(RuntimeError("Claude is not signed in: run claude")))
        self.assertFalse(reliability.brain_died(ValueError("no plan")))


# ---------------------------------------------------------------- the daemon pieces, with injected failures

class Capture:
    def __init__(self):
        self.events = []

    def __call__(self, ev, data):
        self.events.append((ev, data))

    def of(self, ev):
        return [d for e, d in self.events if e == ev]


def make_daemon():
    d = nimbusd.Daemon.__new__(nimbusd.Daemon)
    d.cfg = dict(nimbusd.DEFAULTS)
    d.screen = SimpleNamespace(iw=100, ih=100)
    d.task, d.history, d.pending = None, [], None
    d.model = "m"
    d.last_task_end, d.overlay_until, d.overlay, d.last_app, d.last_window = 0.0, 0.0, [], "", ""
    d.jobs = mock.Mock(approve_only=mock.Mock(return_value=False), waiting=mock.Mock(return_value=False))
    d.net, d.meter = mock.Mock(offline=False), mock.Mock()  # online, and nobody counting tokens here
    return d


class TaskCrash(unittest.TestCase):
    def run_start(self, go):
        d, cap = make_daemon(), Capture()
        with mock.patch.object(nimbusd, "emit", cap), mock.patch.object(nimbusd, "Screen", return_value=d.screen), \
                mock.patch.object(nimbusd.Task, "go", go), mock.patch.object(nimbusd.desktop, "active_window", return_value={}), \
                mock.patch.object(nimbusd, "log_line"), mock.patch.object(nimbusd, "log_error"):
            d.start({"cmd": "run", "text": "hello there", "read_only": True})
            t = d.task
            for _ in range(200):
                if not t._running:
                    break
                time.sleep(0.01)
        return d, t, cap

    def test_exception_in_task_sends_exit(self):
        def go(self, model):
            raise OSError("the screen is gone")
        d, t, cap = self.run_start(go)
        self.assertFalse(t._running)
        (ex,) = cap.of("exit")
        self.assertEqual((ex["ok"], ex["error"], ex["outcome"]), (False, "the screen is gone", "failed"))

    def test_missing_model_program_is_explained(self):
        def go(self, model):
            raise FileNotFoundError(2, "No such file", "/usr/bin/claude")
        d, t, cap = self.run_start(go)
        self.assertIn("could not start claude", cap.of("exit")[0]["error"])

    def test_task_that_forgets_exit_gets_one(self):
        d, t, cap = self.run_start(lambda self, model: None)
        self.assertEqual(len(cap.of("exit")), 1)

    def test_force_end_silences_the_old_thread(self):
        d, cap = make_daemon(), Capture()
        release = threading.Event()
        said_late = []

        def go(self, model):
            release.wait(5)
            nimbusd.emit("say", "late words")  # the real emit, dropped once abandoned
            said_late.append(1)
        with mock.patch.object(nimbusd, "Screen", return_value=d.screen), mock.patch.object(nimbusd.Task, "go", go), \
                mock.patch.object(nimbusd.desktop, "active_window", return_value={}), mock.patch.object(nimbusd, "log_line"):
            d.start({"cmd": "run", "text": "hello there", "read_only": True})
            t = d.task
            time.sleep(0.05)
            out = io.StringIO()
            with mock.patch.object(nimbusd.sys, "stdout", out):
                d.force_end(t, "Nimbus stopped the task: it made no progress for 3 minutes")
                release.set()
                for _ in range(200):
                    if said_late:
                        break
                    time.sleep(0.01)
                time.sleep(0.05)
        lines = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual([l["ev"] for l in lines], ["exit"])
        self.assertIn("no progress", lines[0]["data"]["error"])
        self.assertFalse(t._running)

    def test_bad_command_is_reported_not_fatal(self):
        d, cap = make_daemon(), Capture()
        d._cmd = "model"
        with mock.patch.object(nimbusd, "emit", cap), mock.patch.object(nimbusd, "log_error"):
            d.command_failed(KeyError("x"))
            d._cmd = "run"
            d.command_failed(RuntimeError("boom"))
        self.assertIn("still running", cap.of("say")[0])
        self.assertEqual(cap.of("exit"), [{"ok": False, "error": "boom"}])

    def test_closed_bar_pipe_ends_the_daemon(self):
        class Dead:
            def write(self, s):
                raise BrokenPipeError

            def flush(self):
                pass
        gone = mock.Mock()
        with mock.patch.object(nimbusd.sys, "stdout", Dead()), mock.patch.object(nimbusd, "_bar_gone", gone), \
                mock.patch.object(nimbusd, "log_line"):
            nimbusd.emit("say", "hi")
        gone.assert_called()  # a mock that returns: the real one exits, but a "say" also emits a "voice" line, which hits the dead pipe again


class FakeBrain:
    def __init__(self, replies):
        self.replies, self.closed, self.seen = list(replies), False, []

    def ask(self, content, on_action=None):
        self.seen.append(content)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def close(self):
        self.closed = True


class BrainFailure(unittest.TestCase):
    def setUp(self):
        d = make_daemon()
        d.hands = None
        self.d = d
        with mock.patch.object(nimbusd, "Hands"):
            self.task = nimbusd.Task(d, "open my files", True)
        self.patches = [mock.patch.object(nimbusd, "emit", Capture()), mock.patch.object(nimbusd, "log_line")]
        [p.start() for p in self.patches]
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    def test_dead_model_is_replaced_once(self):
        old = FakeBrain([RuntimeError("Claude stopped: killed")])
        new = FakeBrain([{"done": True}])
        self.d.take_brain = lambda model: new
        reply, brain = self.task.ask_brain(old, "m", {"windows": []}, "AAAA", None, [], "open my files")
        self.assertEqual(reply, {"done": True})
        self.assertIs(brain, new)
        self.assertTrue(old.closed)
        sent = json.loads(new.seen[0][1]["text"])
        self.assertEqual(sent["task"], "open my files")
        self.assertIn("reconnected", sent)

    def test_second_failure_is_raised(self):
        self.d.take_brain = lambda model: FakeBrain([TimeoutError("Claude did not answer in 40 s; try again")])
        with self.assertRaises(TimeoutError):
            self.task.ask_brain(FakeBrain([RuntimeError("Claude stopped: x")]), "m", {}, "A", None, [], "t")

    def test_no_retry_after_actions_started(self):
        with self.assertRaises(RuntimeError):
            self.task.ask_brain(FakeBrain([RuntimeError("Claude stopped: x")]), "m", {}, "A", None, [1.0], "t")

    def test_no_retry_when_not_signed_in(self):
        self.d.take_brain = lambda model: self.fail("must not start another brain")
        with self.assertRaises(RuntimeError):
            self.task.ask_brain(FakeBrain([RuntimeError("Claude is not signed in: run `claude`")]), "m", {}, "A", None, [], "t")

    def test_no_retry_after_stop(self):
        self.task.stopped = True
        with self.assertRaises(RuntimeError):
            self.task.ask_brain(FakeBrain([RuntimeError("Claude stopped: x")]), "m", {}, "A", None, [], "t")


# ---------------------------------------------------------------- a flaky OpenAI-compatible server

class FlakyServer:
    """Answers the first `fail` requests with a 503, then streams a reply (or drips tokens for ever)."""

    def __init__(self, fail=1, drip=False):
        outer = self
        self.hits = 0

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.hits += 1
                if outer.hits <= fail:
                    self.send_response(503)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    if drip:
                        for _ in range(100):
                            self.wfile.write(b'data: {"choices":[{"delta":{"content":" "}}]}\n\n')
                            self.wfile.flush()
                            time.sleep(0.1)
                        return
                    body = json.dumps({"choices": [{"delta": {"content": '{"see":"ok","actions":[],"done":true}'}}]})
                    self.wfile.write(f"data: {body}\n\ndata: [DONE]\n\n".encode())
                except OSError:
                    pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class ApiBrainFailure(unittest.TestCase):
    def brain(self, srv, **extra):
        return nimbusd.ApiBrain({"id": "t", "name": "T", "url": srv.url, "model": "m", **extra}, None, "sys")

    def test_one_503_is_retried(self):
        srv = FlakyServer(fail=1)
        self.addCleanup(srv.close)
        with mock.patch.object(nimbusd, "log_line"):
            r = self.brain(srv).ask([{"type": "text", "text": "hi"}])
        self.assertTrue(r["done"])
        self.assertEqual(srv.hits, 2)

    def test_persistent_503_fails_with_a_clear_error(self):
        srv = FlakyServer(fail=99)
        self.addCleanup(srv.close)
        with mock.patch.object(nimbusd, "log_line"), self.assertRaises(RuntimeError) as cm:
            self.brain(srv).ask([{"type": "text", "text": "hi"}])
        self.assertIn("503", str(cm.exception))
        self.assertEqual(srv.hits, 2)  # tried once more, not for ever

    def test_endless_drip_hits_the_turn_limit(self):
        srv = FlakyServer(fail=0, drip=True)
        self.addCleanup(srv.close)
        t0 = time.time()
        with self.assertRaises(RuntimeError) as cm:
            self.brain(srv, turn_max=0.5).ask([{"type": "text", "text": "hi"}])
        self.assertIn("took more than", str(cm.exception))
        self.assertLess(time.time() - t0, 5)


# ---------------------------------------------------------------- the browser bridge

def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def ws_connect(port, origin="chrome-extension://" + "a" * 32):
    c = socket.create_connection(("127.0.0.1", port), timeout=3)
    key = base64.b64encode(os.urandom(16)).decode()
    c.sendall((f"GET /hands HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: {origin}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = c.recv(4096)
        if not chunk:
            break
        head += chunk
    return c, head


def read_server_frame(c):
    b0, b1 = c.recv(2)
    n = b1 & 0x7F
    data = b""
    while len(data) < n:
        data += c.recv(n - len(data))
    return data


def send_client_frame(c, payload: bytes):
    mask = os.urandom(4)
    n = len(payload)
    head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
    c.sendall(head + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))


class BridgeFailure(unittest.TestCase):
    def setUp(self):
        self.patches = [mock.patch.object(nimbusd, "emit", Capture()), mock.patch.object(nimbusd, "log_line"),
                        mock.patch.object(nimbusd, "log_error")]
        [p.start() for p in self.patches]
        self.addCleanup(lambda: [p.stop() for p in self.patches])
        # the bridge now pairs by default (code in the user's config dir); these tests exercise failure handling, so run it open
        env = mock.patch.dict(os.environ, {"NIMBUS_BRIDGE_OPEN": "1", "NIMBUS_BRIDGE_TOKEN_FILE": os.devnull + ".none"})
        env.start()
        self.addCleanup(env.stop)

    def wait_for(self, cond, secs=3):
        end = time.time() + secs
        while time.time() < end and not cond():
            time.sleep(0.01)
        self.assertTrue(cond())

    def test_call_works_and_answers(self):
        port = free_port()
        b = nimbusd.Bridge(port)
        time.sleep(0.2)
        c, head = ws_connect(port)
        self.addCleanup(c.close)
        self.assertIn(b"101", head)
        self.wait_for(lambda: b.up)
        res = []
        th = threading.Thread(target=lambda: res.append(b.call("ping", timeout=3)))
        th.start()
        req = json.loads(read_server_frame(c))
        send_client_frame(c, json.dumps({"id": req["id"], "ok": True, "data": "pong"}).encode())
        th.join(3)
        self.assertEqual(res, ["pong"])

    def test_dropped_browser_fails_the_call_fast(self):
        port = free_port()
        b = nimbusd.Bridge(port)
        time.sleep(0.2)
        c, _ = ws_connect(port)
        self.wait_for(lambda: b.up)
        errs = []

        def call():
            try:
                b.call("snapshot", timeout=30)
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        th = threading.Thread(target=call)
        t0 = time.time()
        th.start()
        read_server_frame(c)
        c.close()  # the browser crashes while we wait for its answer
        th.join(5)
        self.assertFalse(th.is_alive())
        self.assertLess(time.time() - t0, 5)
        self.assertEqual(getattr(errs[0], "code", ""), "disconnected")  # BridgeError now carries the reason as a code, the text says "connection closed"
        self.wait_for(lambda: not b.up)

    def test_call_without_a_browser_says_so(self):
        b = nimbusd.Bridge(free_port())
        with self.assertRaisesRegex(RuntimeError, "not connected"):
            b.call("x")

    def test_non_extension_origin_is_refused(self):
        port = free_port()
        nimbusd.Bridge(port)
        time.sleep(0.2)
        c, head = ws_connect(port, origin="https://evil.example")
        self.addCleanup(c.close)
        self.assertIn(b"403", head)

    def test_stalled_handshake_does_not_block_others(self):
        port = free_port()
        b = nimbusd.Bridge(port)
        time.sleep(0.2)
        idle = socket.create_connection(("127.0.0.1", port))  # says nothing
        self.addCleanup(idle.close)
        c, head = ws_connect(port)
        self.addCleanup(c.close)
        self.assertIn(b"101", head)
        self.wait_for(lambda: b.up)

    def test_oversized_frame_closes_the_client(self):
        port = free_port()
        b = nimbusd.Bridge(port)
        time.sleep(0.2)
        c, _ = ws_connect(port)
        self.addCleanup(c.close)
        self.wait_for(lambda: b.up)
        c.sendall(bytes([0x81, 0x80 | 127]) + struct.pack(">Q", 1 << 40) + b"\0\0\0\0")
        self.wait_for(lambda: not b.up)

    def test_port_in_use_is_retried(self):
        port = free_port()
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", port))
        blocker.listen(1)
        b = nimbusd.Bridge(port, serve=False)
        b.bind_retry = 0.1  # was the class attribute retry_s before the bridge moved to nimbus_bridge.py
        b.start()
        self.addCleanup(b.close)
        time.sleep(0.3)
        self.assertFalse(b.up)
        blocker.close()  # the old daemon exits
        time.sleep(0.4)
        c, head = ws_connect(port)
        self.addCleanup(c.close)
        self.assertIn(b"101", head)
        self.wait_for(lambda: b.up)


if __name__ == "__main__":
    unittest.main()
