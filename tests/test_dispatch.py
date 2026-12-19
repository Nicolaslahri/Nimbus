"""Phone dispatch: pairing and tokens, rate limits, the task queue, where it listens, keep-awake, and the HTTP API."""
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import dispatch  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeHost:
    """Stands in for the daemon: a started task finishes when the test says so."""

    def __init__(self):
        self.started, self.answers, self.stopped = [], [], 0
        self.is_busy = False
        self.queue = None

    def busy(self):
        return self.is_busy

    def start(self, text):
        self.started.append(text)

    def answer(self, cid, ok):
        self.answers.append((cid, ok))

    def stop(self):
        self.stopped += 1
        if self.queue:
            self.queue.feed("exit", {"ok": False, "error": "stopped from the phone"})


def until(fn, secs=5.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.02)
    return False


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.store = dispatch.Store(self.dir.name)
        self.auth = dispatch.Auth(self.store, self.clock, fail_limit=3, lockout=300)

    def tearDown(self):
        self.dir.cleanup()

    def test_code_pairs_once(self):
        code = self.auth.new_code()
        token = self.auth.redeem(code, "Pixel", "100.64.0.2")
        self.assertTrue(token)
        self.assertEqual(self.auth.verify(token)["name"], "Pixel")
        self.assertIsNone(self.auth.redeem(code, "again", "100.64.0.2"))  # used up

    def test_code_accepts_spacing_and_case(self):
        code = self.auth.new_code()
        self.assertTrue(self.auth.redeem(" " + code[:4].lower() + "-" + code[4:] + " ", "p", "100.64.0.2"))

    def test_code_expires(self):
        code = self.auth.new_code()
        self.clock.t += dispatch.CODE_TTL + 1
        self.assertIsNone(self.auth.redeem(code, "late", "100.64.0.2"))

    def test_wrong_codes_lock_the_address_out_even_for_the_right_code(self):
        code = self.auth.new_code()
        for _ in range(3):
            self.assertIsNone(self.auth.redeem("WRONGONE", "x", "100.64.0.9"))
        self.assertGreater(self.auth.locked("100.64.0.9"), 0)
        self.assertIsNone(self.auth.redeem(code, "x", "100.64.0.9"))
        self.assertTrue(self.auth.redeem(code, "x", "100.64.0.10"))  # another address is not locked
        self.clock.t += 301
        self.assertEqual(self.auth.locked("100.64.0.9"), 0)

    def test_only_hashes_are_stored_and_file_is_private(self):
        code = self.auth.new_code()
        token = self.auth.redeem(code, "Pixel", "100.64.0.2")
        with open(self.store.path, encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn(token, raw)
        self.assertNotIn(code, raw)
        if not dispatch.WIN:
            self.assertEqual(stat.S_IMODE(os.stat(self.store.path).st_mode), 0o600)

    def test_bad_tokens(self):
        self.assertIsNone(self.auth.verify(""))
        self.assertIsNone(self.auth.verify("nope"))
        self.assertIsNone(self.auth.verify("x" * 500))

    def test_revoke(self):
        token = self.auth.redeem(self.auth.new_code(), "Pixel", "100.64.0.2")
        dev = self.auth.verify(token)
        self.assertTrue(self.auth.revoke(dev["id"]))
        self.assertIsNone(self.auth.verify(token))
        self.assertFalse(self.auth.revoke(dev["id"]))

    def test_other_process_sees_new_codes(self):  # the `pair` command runs in another process than the server
        other = dispatch.Auth(dispatch.Store(self.dir.name), self.clock)
        code = other.new_code()
        self.assertTrue(self.auth.redeem(code, "p", "100.64.0.2"))


class RateLimiterTests(unittest.TestCase):
    def test_window(self):
        c = Clock()
        r = dispatch.RateLimiter(2, 60, c)
        self.assertTrue(r.allow("a"))
        self.assertTrue(r.allow("a"))
        self.assertFalse(r.allow("a"))
        self.assertTrue(r.allow("b"))
        self.assertGreater(r.retry_after("a"), 0)
        c.t += 61
        self.assertTrue(r.allow("a"))

    def test_retry_after_alone_does_not_count(self):
        r = dispatch.RateLimiter(1, 60, Clock())
        for _ in range(5):
            self.assertEqual(r.retry_after("a"), 0)
        self.assertTrue(r.allow("a"))


class QueueTests(unittest.TestCase):
    def make(self, **kw):
        host = FakeHost()
        q = dispatch.TaskQueue(host, **kw)
        host.queue = q
        self.addCleanup(q.close)
        return host, q

    def test_runs_and_streams_result(self):
        host, q = self.make()
        t = q.submit("open spotify", "dev1")
        self.assertTrue(until(lambda: host.started == ["open spotify"]))
        q.feed("status", "Working…")
        q.feed("step", {"id": "s1", "label": "Open Spotify"})
        q.feed("card", {"type": "info", "title": "Hi", "text": "there", "blob": "x" * 5000})
        q.feed("say", "Opened Spotify")
        q.feed("exit", {"ok": True, "ms": 5})
        self.assertTrue(until(lambda: q.get(t["id"])["state"] == "done"))
        v = q.view(q.get(t["id"]))
        self.assertEqual(v["result"], "Opened Spotify")
        kinds = [e["kind"] for e in v["events"]]
        self.assertEqual(kinds[0], "queued")
        for k in ("started", "status", "step", "card", "say", "end"):
            self.assertIn(k, kinds)
        card = next(e["card"] for e in v["events"] if e["kind"] == "card")
        self.assertNotIn("blob", card)  # oversized fields are dropped
        self.assertEqual(card["title"], "Hi")

    def test_failure_reports_error(self):
        host, q = self.make()
        t = q.submit("do it", "d")
        self.assertTrue(until(lambda: host.started))
        q.feed("exit", {"ok": False, "error": "no browser"})
        self.assertTrue(until(lambda: q.get(t["id"])["state"] == "failed"))
        self.assertEqual(q.get(t["id"])["error"], "no browser")

    def test_one_at_a_time_in_order(self):
        host, q = self.make()
        a, b = q.submit("first", "d"), q.submit("second", "d")
        self.assertTrue(until(lambda: host.started == ["first"]))
        time.sleep(0.3)
        self.assertEqual(host.started, ["first"])
        self.assertEqual(q.get(b["id"])["state"], "queued")
        q.feed("exit", {"ok": True})
        self.assertTrue(until(lambda: host.started == ["first", "second"]))
        q.feed("exit", {"ok": True})
        self.assertTrue(until(lambda: q.get(b["id"])["state"] == "done"))

    def test_waits_while_desktop_is_busy(self):
        host, q = self.make()
        host.is_busy = True
        q.submit("later", "d")
        time.sleep(0.8)
        self.assertEqual(host.started, [])
        host.is_busy = False
        self.assertTrue(until(lambda: host.started == ["later"]))

    def test_already_busy_exit_requeues(self):
        host, q = self.make()
        t = q.submit("x", "d")
        self.assertTrue(until(lambda: len(host.started) == 1))
        q.feed("exit", {"ok": False, "error": "already busy"})
        self.assertTrue(until(lambda: len(host.started) == 2, 6))
        q.feed("exit", {"ok": True})
        self.assertTrue(until(lambda: q.get(t["id"])["state"] == "done"))

    def test_events_of_other_work_are_ignored(self):
        host, q = self.make()
        q.feed("say", "desktop task talking")
        q.feed("exit", {"ok": True})
        t = q.submit("mine", "d")
        self.assertTrue(until(lambda: host.started))
        self.assertEqual(q.get(t["id"])["result"], "")

    def test_cancel_queued_and_running(self):
        host, q = self.make()
        a, b = q.submit("a", "d"), q.submit("b", "d")
        self.assertTrue(until(lambda: host.started == ["a"]))
        self.assertTrue(q.cancel(b["id"]))
        self.assertEqual(q.get(b["id"])["state"], "cancelled")
        self.assertTrue(q.cancel(a["id"]))
        self.assertTrue(until(lambda: q.get(a["id"])["state"] == "cancelled"))
        self.assertEqual(host.stopped, 1)
        time.sleep(0.3)
        self.assertEqual(host.started, ["a"])  # the cancelled queued task never ran
        self.assertFalse(q.cancel(a["id"]))

    def test_confirm_round_trip(self):
        host, q = self.make()
        t = q.submit("delete the old files", "d")
        self.assertTrue(until(lambda: host.started))
        q.feed("confirm", {"id": "c1", "summary": "Delete 3 files?", "countdown_s": 60})
        self.assertEqual(q.view(q.get(t["id"]))["confirm"]["summary"], "Delete 3 files?")
        self.assertFalse(q.answer(t["id"], "wrong", True))
        self.assertTrue(q.answer(t["id"], "c1", False))
        self.assertEqual(host.answers, [("c1", False)])
        self.assertIsNone(q.view(q.get(t["id"]))["confirm"])
        self.assertFalse(q.answer(t["id"], "c1", True))  # only once

    def test_limits(self):
        host, q = self.make(max_pending=2)
        host.is_busy = True
        with self.assertRaises(ValueError):
            q.submit("   ", "d")
        with self.assertRaises(ValueError):
            q.submit("x" * (dispatch.MAX_TEXT + 1), "d")
        q.submit("1", "d")
        q.submit("2", "d")
        with self.assertRaises(OverflowError):
            q.submit("3", "d")

    def test_timeout_stops_task(self):
        host, q = self.make(task_timeout=0.4)
        t = q.submit("hang", "d")
        self.assertTrue(until(lambda: q.get(t["id"])["state"] == "failed"))
        self.assertEqual(q.get(t["id"])["error"], "timed out")
        self.assertGreaterEqual(host.stopped, 1)

    def test_start_exception_fails_task(self):
        host, q = self.make()
        host.start = lambda text: (_ for _ in ()).throw(RuntimeError("boom"))
        t = q.submit("x", "d")
        self.assertTrue(until(lambda: q.get(t["id"])["state"] == "failed"))
        self.assertEqual(q.get(t["id"])["error"], "boom")

    def test_long_poll_wakes_on_event(self):
        host, q = self.make()
        t = q.submit("x", "d")
        self.assertTrue(until(lambda: host.started))
        n = q.get(t["id"])["n"]
        threading.Timer(0.2, lambda: q.feed("say", "hello")).start()
        t0 = time.monotonic()
        v = q.wait(t["id"], n, 5)
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(v["events"][-1]["text"], "hello")

    def test_change_callback_for_keep_awake(self):
        seen = []
        host, q = self.make(on_change=seen.append)
        q.submit("x", "d")
        self.assertTrue(until(lambda: host.started))
        q.feed("exit", {"ok": True})
        self.assertTrue(until(lambda: seen and seen[-1] is False))
        self.assertIn(True, seen)

    def test_history_is_trimmed(self):
        host, q = self.make()
        for i in range(dispatch.HISTORY + 5):
            t = q.submit(f"t{i}", "d")
            self.assertTrue(until(lambda: len(host.started) == i + 1))
            q.feed("exit", {"ok": True})
            self.assertTrue(until(lambda: q.get(t["id"])["state"] == "done"))
        self.assertLessEqual(len(q.order), dispatch.HISTORY + 1)


class BindTests(unittest.TestCase):
    def test_auto_prefers_tailnet_then_lan(self):
        self.assertEqual(dispatch.choose_bind("auto", lambda: "100.101.1.2", lambda: "192.168.1.5"), ("100.101.1.2", "tailnet"))
        self.assertEqual(dispatch.choose_bind("auto", lambda: None, lambda: "192.168.1.5"), ("192.168.1.5", "lan"))

    def test_nothing_available_is_an_error(self):
        with self.assertRaises(ValueError):
            dispatch.choose_bind("auto", lambda: None, lambda: None)
        with self.assertRaises(ValueError):
            dispatch.choose_bind("tailnet", lambda: None, lambda: "192.168.1.5")

    def test_refuses_wildcard_and_public(self):
        for bad in ("0.0.0.0", "::", "8.8.8.8", "203.0.113.9", "example.com"):
            with self.assertRaises(ValueError, msg=bad):
                dispatch.choose_bind(bad, lambda: None, lambda: None)

    def test_explicit_private_addresses(self):
        self.assertEqual(dispatch.choose_bind("10.0.0.4")[0], "10.0.0.4")
        self.assertEqual(dispatch.choose_bind("100.64.1.1")[1], "tailnet")
        self.assertEqual(dispatch.choose_bind("127.0.0.1")[1], "local")

    def test_client_filter(self):
        for ok in ("127.0.0.1", "192.168.0.10", "10.1.2.3", "172.16.0.1", "100.100.1.1", "::1", "fd7a:115c:a1e0::1",
                   "::ffff:192.168.0.2"):
            self.assertTrue(dispatch.is_local_client(ok), ok)
        for bad in ("8.8.8.8", "1.1.1.1", "100.128.0.1", "2001:db8::1", "garbage"):
            self.assertFalse(dispatch.is_local_client(bad), bad)

    def test_tailnet_ip_from_interface_listing(self):
        out = "2: tailscale0    inet 100.88.7.6/32 scope global tailscale0\n3: eth0 inet 192.168.0.5/24"
        orig = dispatch.find_tailscale
        dispatch.find_tailscale = lambda: None
        try:
            self.assertEqual(dispatch.tailnet_ip(lambda cmd, timeout=6: out), "100.88.7.6")
        finally:
            dispatch.find_tailscale = orig


class TlsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.orig = dispatch.shutil.which, dispatch.find_tailscale
        dispatch.shutil.which = lambda n: None
        dispatch.find_tailscale = lambda: None
        self.addCleanup(self.restore)

    def restore(self):
        dispatch.shutil.which, dispatch.find_tailscale = self.orig

    def test_no_tools_tailnet_falls_back_to_plain(self):
        ctx, host, note = dispatch.tls_context(self.dir.name, "100.64.0.1", "tailnet")
        self.assertIsNone(ctx)
        self.assertIn("Tailscale", note)

    def test_no_tools_lan_is_refused_unless_allowed(self):
        with self.assertRaises(ValueError):
            dispatch.tls_context(self.dir.name, "192.168.0.5", "lan")
        self.assertIsNone(dispatch.tls_context(self.dir.name, "192.168.0.5", "lan", allow_http=True)[0])

    def test_lan_with_tls_off_needs_allow_http(self):
        with self.assertRaises(ValueError):
            dispatch.tls_context(self.dir.name, "192.168.0.5", "lan", mode="off")


class KeepAwakeTests(unittest.TestCase):
    class Proc:
        def __init__(self, cmd):
            self.cmd, self.ended = cmd, False

        def terminate(self):
            self.ended = True

    def make(self, mode, platform):
        self.procs = []

        def popen(cmd, **kw):
            p = self.Proc(cmd)
            self.procs.append(p)
            return p
        return dispatch.KeepAwake(mode, popen, platform)

    def test_linux_inhibits_only_while_active(self):
        k = self.make("tasks", "linux")
        k.set_active(True)
        k.set_active(True)
        self.assertEqual(len(self.procs), 1)
        self.assertIn("systemd-inhibit", self.procs[0].cmd[0])
        k.set_active(False)
        self.assertTrue(self.procs[0].ended)
        self.assertFalse(k.on)

    def test_mac_uses_caffeinate(self):
        k = self.make("tasks", "darwin")
        k.set_active(True)
        self.assertEqual(self.procs[0].cmd[0], "caffeinate")

    def test_off_never_inhibits_and_always_always_does(self):
        k = self.make("off", "linux")
        k.set_active(True)
        self.assertEqual(self.procs, [])
        k = self.make("always", "linux")
        k.set_active(False)
        self.assertEqual(len(self.procs), 1)

    def test_failure_degrades_quietly(self):
        def boom(cmd, **kw):
            raise OSError("nope")
        k = dispatch.KeepAwake("tasks", boom, "linux")
        k.set_active(True)
        self.assertFalse(k.on)
        self.assertEqual(k.how, "unavailable")


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.host = FakeHost()
        cls.svc = dispatch.Service(cls.host, {"bind": "127.0.0.1", "port": 0, "tls": "off", "keep_awake": "off"}, cls.dir.name)
        cls.host.queue = cls.svc.queue
        cls.url = cls.svc.start()

    @classmethod
    def tearDownClass(cls):
        cls.svc.stop()
        cls.dir.cleanup()

    def call(self, method, path, body=None, token=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}") if "json" in r.headers.get("Content-Type", "") else r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}"), e.headers

    def pair(self):
        code = self.svc.auth.new_code()
        s, d, _ = self.call("POST", "/api/pair", {"code": code, "name": "test phone"})
        self.assertEqual(s, 200)
        return d["token"]

    def test_page_is_served_with_a_strict_policy(self):
        s, body, h = self.call("GET", "/")
        self.assertEqual(s, 200)
        self.assertIn(b"Nimbus", body)
        self.assertIn("default-src 'self'", h["Content-Security-Policy"])
        self.assertEqual(self.call("GET", "/app.js")[0], 200)
        self.assertEqual(self.call("GET", "/manifest.webmanifest")[0], 200)
        self.assertEqual(self.call("GET", "/sw.js")[0], 200)

    def test_no_token_no_api(self):
        self.assertEqual(self.call("GET", "/api/state")[0], 401)
        self.assertEqual(self.call("POST", "/api/tasks", {"text": "hi"})[0], 401)
        self.assertEqual(self.call("GET", "/api/state", token="bogus")[0], 401)
        self.assertEqual(self.call("GET", "/api/ping")[0], 200)

    def test_wrong_pairing_code(self):
        s, d, _ = self.call("POST", "/api/pair", {"code": "AAAAAAAA"})
        self.assertEqual(s, 401)
        self.assertNotIn("token", d)

    def test_send_task_and_get_result(self):
        token = self.pair()
        s, t, _ = self.call("POST", "/api/tasks", {"text": "what time is it"}, token)
        self.assertEqual(s, 202)
        self.assertTrue(until(lambda: "what time is it" in self.host.started))
        self.svc.feed("status", "Working…")
        self.svc.feed("say", "It is noon")
        self.svc.feed("exit", {"ok": True})
        s, v, _ = self.call("GET", f"/api/tasks/{t['id']}?since=0&wait=5", token=token)
        for _ in range(50):
            if v["state"] == "done":
                break
            s, v, _ = self.call("GET", f"/api/tasks/{t['id']}?since={v['n']}&wait=2", token=token)
        self.assertEqual(v["state"], "done")
        self.assertEqual(v["result"], "It is noon")
        s, st, _ = self.call("GET", "/api/state", token=token)
        self.assertEqual(st["tasks"][0]["id"], t["id"])
        self.assertEqual(st["tasks"][0]["events"], [])

    def test_tasks_belong_to_their_phone(self):
        a, b = self.pair(), self.pair()
        self.host.is_busy = True
        try:
            s, t, _ = self.call("POST", "/api/tasks", {"text": "mine"}, a)
            self.assertEqual(self.call("GET", f"/api/tasks/{t['id']}", token=b)[0], 404)
            self.assertEqual(self.call("POST", f"/api/tasks/{t['id']}/cancel", {}, b)[0], 404)
            self.assertEqual(self.call("GET", f"/api/tasks/{t['id']}", token=a)[0], 200)
            self.assertEqual(self.call("POST", f"/api/tasks/{t['id']}/cancel", {}, a)[1]["ok"], True)
        finally:
            self.host.is_busy = False

    def test_bad_input(self):
        token = self.pair()
        self.assertEqual(self.call("POST", "/api/tasks", {"text": ""}, token)[0], 400)
        self.assertEqual(self.call("POST", "/api/tasks", None, token, raw=b"not json")[0], 400)
        self.assertEqual(self.call("POST", "/api/tasks", None, token, raw=b"x" * (dispatch.MAX_BODY + 10))[0], 400)
        self.assertEqual(self.call("POST", "/api/tasks", {"text": "x" * 3000}, token)[0], 400)
        self.assertEqual(self.call("GET", "/api/tasks/../../etc/passwd", token=token)[0], 404)
        self.assertEqual(self.call("GET", "/nope")[0], 404)

    def test_task_rate_limit(self):
        token = self.pair()
        self.host.is_busy = True
        old, self.svc.task_limit = self.svc.task_limit, dispatch.RateLimiter(3, 60)
        try:
            codes = [self.call("POST", "/api/tasks", {"text": f"t{i}"}, token)[0] for i in range(5)]
            self.assertEqual(codes[:3], [202, 202, 202])
            self.assertEqual(codes[3:], [429, 429])
            s, _, h = self.call("POST", "/api/tasks", {"text": "again"}, token)
            self.assertTrue(h["Retry-After"])
        finally:
            self.svc.task_limit = old
            self.host.is_busy = False

    def test_pairing_lockout_over_http(self):
        old, self.svc.auth.fails = self.svc.auth.fails, dispatch.RateLimiter(3, 300)
        try:
            codes = [self.call("POST", "/api/pair", {"code": "BADBADBA"})[0] for _ in range(5)]
            self.assertEqual(codes[:3], [401, 401, 401])
            self.assertEqual(codes[3:], [429, 429])
            good = self.svc.auth.new_code()
            self.assertEqual(self.call("POST", "/api/pair", {"code": good})[0], 429)
        finally:
            self.svc.auth.fails = old

    def test_logout_revokes(self):
        token = self.pair()
        self.assertEqual(self.call("POST", "/api/logout", {}, token)[0], 200)
        self.assertEqual(self.call("GET", "/api/state", token=token)[0], 401)

    def test_confirm_over_http(self):
        token = self.pair()
        self.host.started.clear()
        s, t, _ = self.call("POST", "/api/tasks", {"text": "remove my downloads"}, token)
        self.assertTrue(until(lambda: self.host.started))
        self.svc.feed("confirm", {"id": "cx", "summary": "Delete 12 files?"})
        s, v, _ = self.call("GET", f"/api/tasks/{t['id']}", token=token)
        self.assertEqual(v["confirm"]["id"], "cx")
        self.assertEqual(self.call("POST", f"/api/tasks/{t['id']}/confirm", {"id": "cx", "ok": True}, token)[1]["ok"], True)
        self.assertIn(("cx", True), self.host.answers)
        self.svc.feed("exit", {"ok": True})
        self.assertTrue(until(lambda: self.svc.queue.get(t["id"])["state"] == "done"))


class DaemonHostTests(unittest.TestCase):
    def test_runs_as_a_guarded_drive_task(self):
        calls = []

        class D:
            task = None

            class jobs:
                @staticmethod
                def waiting():
                    return False

            def start(self, o):
                calls.append(o)
        h = dispatch.DaemonHost(D())
        h.start("open files")
        self.assertEqual(calls[0]["mode"], "drive")
        self.assertIs(calls[0]["ask_deletes"], True)  # the guard is on for phone tasks
        self.assertFalse(h.busy())

    def test_a_phone_answer_reaches_the_real_task_method(self):
        # the daemon's Task exposes answer_confirm(cid, ok) only; calling anything else crashed the phone's yes/no
        class Task:
            def __init__(self):
                self.got = []

            def answer_confirm(self, cid, ok):
                self.got.append((cid, ok))

        class D:
            task = Task()
        h = dispatch.DaemonHost(D())
        h.answer("c1", True)
        h.answer("c2", False)
        self.assertEqual(D.task.got, [("c1", True), ("c2", False)])
        D.task = None
        h.answer("c3", True)   # no task running: nothing to answer, no crash


if __name__ == "__main__":
    unittest.main()
