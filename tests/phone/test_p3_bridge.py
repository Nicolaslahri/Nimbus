"""Part 3: event ring, filter, bridge fan-out and command intake, and the nimbusd hooks."""
import os
import sys
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from phone import bridge as pb  # noqa: E402
from phone import filter as pf  # noqa: E402
from phone.ring import ClientQueue, Ring  # noqa: E402


class FakeTask:
    def __init__(self):
        self._running, self.stopped, self.why = True, False, ""
        self.answers_seen = []
        self.reviews = []
        self.first = None

    def stop(self, why):
        self.stopped, self.why = True, why

    def answer_confirm(self, cid, ok, by="pc", source="local"):
        if self.first is not None:
            return False
        self.first = (cid, ok, by)
        return True

    def answer_review(self, cid, do):
        self.reviews.append((cid, do))


class FakeDaemon:
    def __init__(self):
        self.task = None
        self.started = []

    def start_task(self, text, source="pc", ask_before=None, mode="drive"):
        if self.task and self.task._running:
            return False
        self.started.append((text, source, ask_before))
        self.task = FakeTask()
        return True


class RingTests(unittest.TestCase):
    def test_seq_and_bound(self):
        r = Ring(3)
        for i in range(5):
            r.append({"t": "say", "i": i})
        self.assertEqual(r.head, 5)
        self.assertEqual([f["seq"] for f in r.since(2)], [3, 4, 5])
        self.assertIsNone(r.since(1))          # frame 2 left the ring: gap
        self.assertEqual(r.since(5), [])
        self.assertIsNone(r.since(99))         # from before a restart
        self.assertIsNone(r.since(-1))
        self.assertIsNone(r.since("3"))

    def test_queue_never_blocks_and_flags_loss(self):
        q = ClientQueue(2)
        t0 = time.time()
        for i in range(1000):
            q.put({"i": i})
        self.assertLess(time.time() - t0, 1)
        self.assertEqual(len(q), 2)
        self.assertTrue(q.take_lost())
        self.assertFalse(q.take_lost())
        self.assertEqual([f["i"] for f in q.get_batch(0.01)], [998, 999])
        self.assertEqual(q.get_batch(0.01), [])

    def test_queue_wakes_waiter_and_close(self):
        q, got = ClientQueue(), []
        th = threading.Thread(target=lambda: got.extend(q.get_batch(5)))
        th.start()
        time.sleep(0.05)
        q.put({"a": 1})
        th.join(2)
        self.assertEqual(got, [{"a": 1}])
        th = threading.Thread(target=lambda: got.extend(q.get_batch(5)))
        th.start()
        q.close()
        th.join(2)
        self.assertFalse(th.is_alive())
        self.assertFalse(q.put({"x": 1}))


class FilterTests(unittest.TestCase):
    def test_unknown_and_sensitive_events_dropped(self):
        for ev in ("keys", "setup", "models", "ready", "debug", "snap", "heard", "think", "apikey", "connected",
                   "draw", "draw2", "job", "bridge", "review_settings", "whatever"):
            self.assertEqual(pf.to_frames(ev, {"key": "sk-abcdefghijklmnopqrstuvwxyz"}, 1), [], ev)

    def test_scrub_secrets_and_home(self):
        home = os.path.expanduser("~")
        s = pf.scrub(f"saved {home}/x.txt api_key: hunter2 sk-abcdefghijklmnopqrstuvwxyz Bearer abcdefghijklmnop12 "
                     f"https://a.b/c?token=zzz&ok=1 {'a' * 64}")
        for bad in (home, "hunter2", "sk-abc", "abcdefghijklmnop12", "zzz", "a" * 64):
            self.assertNotIn(bad, s)
        self.assertIn("~/x.txt", s)
        self.assertIn("ok=1", s)

    def test_step_and_result(self):
        f = pf.to_frames("step", {"id": "s1", "label": "Open Spotify", "icon": "bolt", "points": [[1, 2]]}, 5)[0]
        self.assertEqual((f["t"], f["title"], f["status"]), ("step", "Open Spotify", "running"))
        self.assertNotIn("points", f)
        f = pf.to_frames("result", {"id": "s1", "ok": False, "error": f"boom {os.path.expanduser('~')}/z"}, 5)[0]
        self.assertEqual(f["status"], "failed")
        self.assertNotIn(os.path.expanduser("~") + "/", f["error"])

    def test_review_keeps_only_whitelisted(self):
        f = pf.to_frames("review", {"id": "r1", "label": "Send email", "seconds": 5, "rect": [1, 2, 3, 4],
                                    "pointer": [1, 1], "secret": "x"}, 77)[0]
        self.assertEqual(f["t0_ms"], 77)
        for k in ("rect", "pointer", "secret"):
            self.assertNotIn(k, f)

    def test_card_whitelist(self):
        f = pf.to_frames("card", {"type": "info", "title": "T", "text": "x", "path": "/etc/passwd", "token": "abc",
                                  "image": "AAAA"}, 1)[0]
        self.assertEqual(sorted(k for k in f if k != "t"), ["text", "title", "type"])

    def test_exit_and_busy(self):
        r = pf.to_frames("exit", {"ok": True, "ms": 5}, 1)
        self.assertEqual([x["t"] for x in r], ["result", "state"])
        self.assertEqual(r[1]["phase"], "done")
        self.assertEqual(pf.to_frames("exit", {"ok": False, "error": "already busy"}, 1), [])
        self.assertEqual(pf.to_frames("exit", {"ok": False, "error": "x"}, 1)[1]["phase"], "error")

    def test_extreme(self):
        self.assertTrue(pf.to_frames("confirm", {"id": "c", "summary": "Permanently delete 40 files"}, 1)[0]["extreme"])
        self.assertTrue(pf.to_frames("confirm", {"id": "c", "summary": "x", "extreme": True}, 1)[0]["extreme"])
        self.assertFalse(pf.to_frames("confirm", {"id": "c", "summary": "Open Spotify"}, 1)[0]["extreme"])

    def test_notify_payload_has_no_content(self):
        n = pf.notify_for({"t": "confirm", "id": "c1", "summary": "secret stuff"})
        self.assertNotIn("secret", str(n))
        self.assertIsNone(pf.notify_for({"t": "result", "ok": True}, 1000))
        self.assertEqual(pf.notify_for({"t": "result", "ok": True}, 60000)["kind"], "done")
        self.assertEqual(pf.notify_for({"t": "result", "ok": False}, 1)["kind"], "failed")


class BridgeOut(unittest.TestCase):
    def setUp(self):
        self.d = FakeDaemon()
        self.b = pb.PhoneBridge(self.d, ring_size=50, queue_size=10)

    def test_fanout_and_state(self):
        q, first = self.b.connect("a")
        self.assertEqual(first[0]["snapshot"], True)
        self.b.hook("status", "Thinking…")
        self.b.hook("step", {"id": "s1", "label": "Open x", "icon": "bolt"})
        self.b.hook("result", {"id": "s1", "ok": True})
        got = q.get_batch(0.1)
        self.assertEqual([f["t"] for f in got], ["state", "step", "step"])
        self.assertEqual([f["seq"] for f in got], [1, 2, 3])
        self.assertEqual(got[2]["title"], "Open x")   # result frame carries the title from state
        snap = self.b.snapshot()
        self.assertEqual(snap["steps"][0]["status"], "done")
        self.assertEqual(snap["phase"], "acting")

    def test_hook_never_raises_and_never_blocks_on_full_queue(self):
        self.b.connect("slow")  # nobody reads it
        t0 = time.time()
        for i in range(2000):
            self.b.hook("say", f"line {i}")
        self.assertLess(time.time() - t0, 2)
        self.b.hook("step", object())
        self.b.hook("confirm", None)
        q = self.b._clients["slow"]
        self.assertTrue(q.take_lost())

    def test_disabled_hook_is_inert(self):
        self.b.enabled = False
        self.b.hook("say", "hi")
        self.assertEqual(self.b.ring.head, 0)

    def test_replay_and_snapshot(self):
        for i in range(4):
            self.b.hook("say", f"m{i}")
        q, frames = self.b.connect("p", last_seq=2, epoch=self.b.epoch)
        self.assertEqual([f["text"] for f in frames], ["m2", "m3"])
        q, frames = self.b.connect("p", last_seq=2, epoch="other-run")
        self.assertTrue(frames[0]["snapshot"])
        q, frames = self.b.connect("p", last_seq=9999, epoch=self.b.epoch)
        self.assertTrue(frames[0]["snapshot"])
        small = pb.PhoneBridge(self.d, ring_size=3)
        for i in range(10):
            small.hook("say", f"m{i}")
        q, frames = small.connect("p", last_seq=1, epoch=small.epoch)
        self.assertTrue(frames[0]["snapshot"])
        self.assertEqual(frames[0]["seq"], 10)

    def test_no_frame_lost_between_replay_and_live(self):
        for i in range(3):
            self.b.hook("say", f"m{i}")
        q, frames = self.b.connect("p", last_seq=1, epoch=self.b.epoch)
        self.b.hook("say", "live")
        seen = [f["text"] for f in frames] + [f["text"] for f in q.get_batch(0.1)]
        self.assertEqual(seen, ["m1", "m2", "live"])

    def test_reconnect_replaces_old_queue(self):
        q1, _ = self.b.connect("p")
        q2, _ = self.b.connect("p")
        self.assertTrue(q1.closed)
        self.assertEqual(self.b.clients(), ["p"])
        self.b.kick("p")
        self.assertTrue(q2.closed)
        self.assertEqual(self.b.clients(), [])

    def test_confirm_review_state_and_clearing(self):
        self.b.hook("confirm", {"id": "c1", "summary": "Open x", "countdown_s": 60})
        self.assertEqual(self.b.snapshot()["confirm"]["id"], "c1")
        self.assertIn("t0_ms", self.b.snapshot()["confirm"])
        self.b.hook("confirm_done", {"id": "c1", "by": "phone:Pixel"})
        self.assertIsNone(self.b.snapshot()["confirm"])
        self.b.hook("review", {"id": "r1", "label": "Send", "seconds": 5})
        self.assertEqual(self.b.snapshot()["review"]["id"], "r1")
        self.b.hook("review_end", {"id": "r1", "outcome": "sent"})
        self.assertIsNone(self.b.snapshot()["review"])
        self.b.hook("confirm", {"id": "c2", "summary": "x"})
        self.b.hook("exit", {"ok": True, "ms": 3})
        self.assertIsNone(self.b.snapshot()["confirm"])
        self.assertEqual(self.b.snapshot()["phase"], "done")

    def test_task_started_resets_steps(self):
        self.b.hook("step", {"id": "s1", "label": "a"})
        self.b.task_started("play music", "phone")
        s = self.b.snapshot()
        self.assertEqual(s["steps"], [])
        self.assertEqual((s["task"]["text"], s["task"]["source"]), ("play music", "phone"))
        self.assertEqual(s["phase"], "thinking")

    def test_notifications_not_in_ring_and_callback(self):
        got = []
        self.b.on_notify.append(got.append)
        q, _ = self.b.connect("p")
        self.b.hook("confirm", {"id": "c1", "summary": "Open x"})
        frames = q.get_batch(0.1)
        self.assertEqual([f["t"] for f in frames], ["confirm", "notify"])
        self.assertNotIn("seq", frames[1])
        self.assertEqual(got[0]["kind"], "needs_you")
        self.assertEqual(self.b.ring.head, 1)

    def test_long_task_notifies_on_finish(self):
        now = [1_000_000]
        b = pb.PhoneBridge(self.d, clock=lambda: now[0], notify_after_s=20)
        got = []
        b.on_notify.append(got.append)
        b.task_started("x")
        now[0] += 5000
        b.hook("exit", {"ok": True, "ms": 5000})
        self.assertEqual(got, [])
        b.task_started("y")
        now[0] += 60000
        b.hook("exit", {"ok": True, "ms": 60000})
        self.assertEqual(got[0]["kind"], "done")


class BridgeIn(unittest.TestCase):
    def setUp(self):
        self.d = FakeDaemon()
        self.b = pb.PhoneBridge(self.d, quick_actions=[{"id": "q1", "prompt": "Mute everything"}])

    def test_task_starts_with_source_phone_and_ask_before_not_ask_deletes(self):
        r = self.b.handle({"t": "task", "text": "  open spotify ", "ask_before": "more", "ask_deletes": False}, "Pixel")
        self.assertTrue(r["ok"])
        self.assertEqual(self.d.started, [("open spotify", "phone", "more")])

    def test_task_validation(self):
        self.assertEqual(self.b.handle({"t": "task", "text": " "})["error"], "empty")
        self.assertEqual(self.b.handle({"t": "task", "text": "x" * 5000})["error"], "too_long")
        self.assertEqual(self.b.handle({"t": "task", "text": 5})["error"], "empty")
        self.b.handle({"t": "task", "text": "a", "ask_before": "../../etc"})
        self.assertIsNone(self.d.started[-1][2])           # bad ask_before value is dropped, not passed on
        self.assertEqual(self.b.handle("nope")["error"], "bad_frame")
        self.assertEqual(self.b.handle({"t": "format_disk"})["error"], "unknown_command")

    def test_busy(self):
        self.b.handle({"t": "task", "text": "a"})
        r = self.b.handle({"t": "task", "text": "b"})
        self.assertEqual((r["ok"], r["error"]), (False, "busy"))

    def test_cancel(self):
        self.assertEqual(self.b.handle({"t": "cancel"})["error"], "nothing_running")
        self.b.handle({"t": "task", "text": "a"})
        self.assertTrue(self.b.handle({"t": "cancel"})["ok"])
        self.assertTrue(self.d.task.stopped)

    def test_confirm_first_answer_wins(self):
        self.b.handle({"t": "task", "text": "a"})
        r1 = self.b.handle({"t": "confirm_answer", "id": "c1", "ok": True}, "Pixel 8")
        r2 = self.b.handle({"t": "confirm_answer", "id": "c1", "ok": False}, "iPhone")
        self.assertTrue(r1["accepted"])
        self.assertTrue(r2["late"])
        self.assertEqual(self.d.task.first, ("c1", True, "phone:Pixel 8"))
        self.assertEqual(self.b.handle({"t": "confirm_answer", "id": "c1", "ok": "yes"})["error"], "bad_frame")

    def test_extreme_confirm_needs_fresh_signature_to_approve(self):
        self.b.handle({"t": "task", "text": "a"})
        self.b.hook("confirm", {"id": "c9", "summary": "Permanently delete 40 files"})
        r = self.b.handle({"t": "confirm_answer", "id": "c9", "ok": True}, "p", fresh=False)
        self.assertEqual(r["error"], "needs_fresh_signature")
        self.assertIsNone(self.d.task.first)
        self.assertTrue(self.b.handle({"t": "confirm_answer", "id": "c9", "ok": False}, "p", fresh=False)["ok"])  # declining is always safe
        self.d.task.first = None
        self.assertTrue(self.b.handle({"t": "confirm_answer", "id": "c9", "ok": True}, "p", fresh=True)["ok"])

    def test_device_name_cleaned(self):
        self.b.handle({"t": "task", "text": "a"})
        self.b.handle({"t": "confirm_answer", "id": "c1", "ok": True}, 'Pixel"<script>')
        self.assertEqual(self.d.task.first[2], "phone:Pixelscript")

    def test_review_answer(self):
        self.b.handle({"t": "task", "text": "a"})
        self.assertTrue(self.b.handle({"t": "review_answer", "id": "r1", "do": "cancel"})["ok"])
        self.assertEqual(self.d.task.reviews, [("r1", "cancel")])
        self.assertEqual(self.b.handle({"t": "review_answer", "id": "r1", "do": "rm"})["error"], "bad_frame")

    def test_quick(self):
        self.assertTrue(self.b.handle({"t": "quick", "id": "q1"})["ok"])
        self.assertEqual(self.d.started[0][:2], ("Mute everything", "phone"))
        self.assertEqual(self.b.handle({"t": "quick", "id": "nope"})["error"], "unknown_quick")

    def test_attachments_only_from_quarantine(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            good = os.path.join(td, "a.jpg")
            open(good, "wb").write(b"x")
            b = pb.PhoneBridge(self.d, attach_roots=[td])
            self.assertEqual(b.handle({"t": "task", "text": "describe", "attachments": ["/etc/passwd"]})["error"], "bad_attachment")
            self.assertEqual(b.handle({"t": "task", "text": "d", "attachments": [os.path.join(td, "..", "x")]})["error"], "bad_attachment")
            self.assertTrue(b.handle({"t": "task", "text": "describe", "attachments": [{"path": good}]})["ok"])
            self.assertIn("[attached file:", self.d.started[-1][0])

    def test_ping(self):
        self.assertEqual(self.b.handle({"t": "ping"})["t"], "pong")


class PhoneWiring(unittest.TestCase):
    def _phone(self, hooks, emitted, cfg=None):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp(prefix="nimbus-wire-")
        self.addCleanup(shutil.rmtree, tmp, True)
        ph = pb.Phone(FakeDaemon(), lambda e, d: emitted.append((e, d)), hooks,
                      {"phone": dict({"port": 0, "tls": "off"}, **(cfg or {}))},
                      state_dir=tmp, gateway_kw={"binds": [("127.0.0.1", "local")]})
        self.addCleanup(ph.shutdown)
        return ph

    def test_off_by_default_and_toggle(self):
        hooks, emitted = [], []
        ph = self._phone(hooks, emitted)
        self.assertEqual(hooks, [])
        ph.command({"what": "enable"})
        self.assertEqual(len(hooks), 2)
        ph.command({"what": "enable"})
        self.assertEqual(len(hooks), 2)
        ph.bridge.connect("p")
        ph.command({"what": "disable"})
        self.assertEqual((hooks, ph.bridge.clients()), ([], []))
        self.assertEqual(emitted[-1][0], "phone_devices")
        self.assertFalse(emitted[-1][1]["enabled"])

    def test_enabled_in_config_registers_hook_only_when_on(self):
        hooks = []
        self._phone(hooks, [], {"enabled": True})
        self.assertEqual(len(hooks), 2)


class NimbusdHooks(unittest.TestCase):
    """The real Task / emit code, with no windows and no phone server."""

    @classmethod
    def setUpClass(cls):
        import nimbusd
        cls.n = nimbusd

    def setUp(self):
        self.events = []
        self.hook = lambda ev, data: self.events.append((ev, data))
        self.n.EMIT_HOOKS.append(self.hook)
        self.patch = mock.patch.object(self.n.sys, "stdout", mock.MagicMock())
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.n.EMIT_HOOKS.remove(self.hook)

    def test_emit_calls_hooks_and_survives_a_bad_one(self):
        def bad(ev, data):
            raise RuntimeError("x")
        self.n.EMIT_HOOKS.insert(0, bad)
        try:
            self.n.emit("say", "hi")
        finally:
            self.n.EMIT_HOOKS.remove(bad)
        self.assertIn(("say", "hi"), self.events)

    def make_task(self):
        return self.n.Task(mock.Mock(), "x", True)

    def test_old_answer_without_open_confirm_still_recorded_silently(self):
        t = self.make_task()
        self.assertTrue(t.answer_confirm("c1", True))
        self.assertTrue(t.answers["c1"])
        self.assertEqual([e for e in self.events if e[0] == "confirm_done"], [])

    def test_first_answer_wins_and_confirm_done_emitted(self):
        t = self.make_task()
        res = []
        th = threading.Thread(target=lambda: res.append(t.confirm_delete("Delete x")))
        th.start()
        for _ in range(100):
            if any(e[0] == "confirm" for e in self.events):
                break
            time.sleep(0.01)
        cid = next(d["id"] for e, d in self.events if e == "confirm")
        self.assertTrue(t.answer_confirm(cid, True, by="phone:Pixel"))
        self.assertFalse(t.answer_confirm(cid, False, by="pc"))
        th.join(3)
        self.assertEqual(res, [True])
        done = [d for e, d in self.events if e == "confirm_done"]
        self.assertEqual(done, [{"id": cid, "by": "phone:Pixel"}])

    def test_stop_ends_confirm_with_confirm_done(self):
        t = self.make_task()
        res = []
        th = threading.Thread(target=lambda: res.append(t.confirm_delete("Delete x")))
        th.start()
        time.sleep(0.1)
        t.stop("stopped")
        th.join(3)
        self.assertEqual(res, [False])
        done = [d for e, d in self.events if e == "confirm_done"]
        self.assertEqual(done[0]["by"], "stop")
        cid = done[0]["id"]
        self.assertFalse(t.answer_confirm(cid, True))   # a late answer after the stop loses

    def test_start_task_passes_source_and_ask_before_not_ask_deletes(self):
        d = self.n.Daemon.__new__(self.n.Daemon)
        d.task, d.phone = None, mock.Mock()
        seen = {}

        def fake_start(o):
            seen.update(o)
            d.task = mock.Mock(text=o["text"], stopped=False, _running=True)
        d.start = fake_start
        self.assertTrue(self.n.Daemon.start_task(d, "play jazz", source="phone", ask_before="more"))
        self.assertEqual(seen["source"], "phone")
        self.assertEqual(seen["ask_before"], "more")
        self.assertNotIn("ask_deletes", seen)
        self.assertFalse(self.n.Daemon.start_task(d, "again", source="phone"))   # busy


if __name__ == "__main__":
    unittest.main()
