"""Phone bridge: ring replay, event filter, command intake, first-answer-wins confirms, approvals, review pauses."""
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakes  # noqa: E402
from fakes import Clock, DeviceKey, FakeDaemon  # noqa: E402

from phone import approvals, auth, devices, filter as pfilter  # noqa: E402
from phone.bridge import Phone, PhoneBridge  # noqa: E402
from phone.ring import ClientQueue, Ring  # noqa: E402


class RingTests(unittest.TestCase):
    def test_seq_increases_and_frames_are_copied(self):
        r = Ring(5)
        src = {"t": "say", "text": "a"}
        out = r.append(src)
        self.assertEqual(out["seq"], 1)
        self.assertNotIn("seq", src)
        self.assertEqual(r.append({"t": "say"})["seq"], 2)
        self.assertEqual(r.head, 2)

    def test_replay_after_seq(self):
        r = Ring(10)
        for i in range(6):
            r.append({"t": "say", "text": str(i)})
        self.assertEqual([f["seq"] for f in r.since(3)], [4, 5, 6])
        self.assertEqual(r.since(6), [])
        self.assertEqual(len(r.since(0)), 6)

    def test_gap_too_big_returns_none(self):
        r = Ring(3)
        for _ in range(10):
            r.append({"t": "x"})
        self.assertEqual(r.oldest(), 8)
        self.assertIsNone(r.since(2))       # frames 3..7 already fell out
        self.assertEqual([f["seq"] for f in r.since(7)], [8, 9, 10])  # exactly contiguous still works

    def test_future_or_junk_seq_returns_none(self):
        r = Ring(3)
        r.append({"t": "x"})
        for bad in (99, -1, "1", None, True, 1.5):
            self.assertIsNone(r.since(bad), bad)

    def test_empty_ring(self):
        r = Ring(3)
        self.assertEqual(r.since(0), [])
        self.assertEqual(r.head, 0)

    def test_thread_safe_seq_is_unique(self):
        r = Ring(5000)
        seqs = []

        def run():
            for _ in range(400):
                seqs.append(r.append({"t": "x"})["seq"])
        ts = [threading.Thread(target=run) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(set(seqs)), 3200)

    def test_client_queue_drops_oldest_and_flags_loss(self):
        q = ClientQueue(3)
        self.assertTrue(all(q.put({"n": i}) for i in range(3)))
        self.assertFalse(q.put({"n": 3}))
        self.assertTrue(q.take_lost())
        self.assertFalse(q.take_lost())  # once
        self.assertEqual([f["n"] for f in q.get_batch(0.1)], [1, 2, 3])

    def test_client_queue_put_never_blocks_and_close_wakes(self):
        q = ClientQueue(2)
        t0 = time.monotonic()
        for i in range(1000):
            q.put({"n": i})
        self.assertLess(time.monotonic() - t0, 1.0)
        q2 = ClientQueue(2)
        out = []
        th = threading.Thread(target=lambda: out.append(q2.get_batch(10)))
        th.start()
        time.sleep(0.05)
        q2.close()
        th.join(2)
        self.assertEqual(out, [[]])
        self.assertFalse(q2.put({"n": 1}))


class FilterTests(unittest.TestCase):
    def frames(self, ev, data):
        return pfilter.to_frames(ev, data, 1000)

    def test_unknown_events_are_dropped(self):
        for ev in ("key", "setup", "debug", "models", "snapshot", "heard", "draw", "job", "screenshot", "env", "anything"):
            self.assertEqual(self.frames(ev, {"x": 1}), [], ev)

    def test_secrets_are_scrubbed_from_every_string(self):
        sk = "sk-" + "a1B2c3D4" * 4
        gh = "ghp_" + "a" * 36
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0.abcdefghijklmnop"
        text = f"key {sk} and {gh} Bearer abcdef1234567890xyz {jwt} https://x.io/a?token=abc123&b=2 password: hunter2"
        for ev, data in (("say", text), ("status", text), ("step", {"id": "1", "label": text})):
            blob = repr(self.frames(ev, data))
            for leak in (sk, gh, "abcdef1234567890xyz", jwt, "abc123", "hunter2"):
                self.assertNotIn(leak, blob, (ev, leak))

    def test_home_folder_hidden(self):
        home = os.path.expanduser("~")
        out = self.frames("say", f"saved to {home}/Documents/tax.pdf")[0]["text"]
        self.assertNotIn(home, out)
        self.assertIn("~/Documents", out)

    def test_long_text_is_capped(self):
        self.assertLessEqual(len(self.frames("say", "x " * 9000)[0]["text"]), pfilter.MAX_STR)

    def test_denied_keys_never_cross(self):
        data = {"id": "c", "title": "t", "api_key": "k" * 8, "token": "t", "screenshot": "AAAA", "path": "/etc/passwd",
                "nested": {"password": "p"}}
        blob = repr(pfilter.scrub_data(data))
        for leak in ("api_key", "screenshot", "/etc/passwd", "password"):
            self.assertNotIn(leak, blob)

    def test_card_whitelists_fields(self):
        f = self.frames("card", {"type": "result", "title": "T", "text": "x", "secret_blob": "s", "image": "AAA"})[0]
        self.assertEqual(f["t"], "card")
        self.assertNotIn("secret_blob", f)
        self.assertNotIn("image", f)

    def test_status_maps_to_phase(self):
        self.assertEqual(self.frames("status", "Thinking...")[0]["phase"], "thinking")
        self.assertEqual(self.frames("status", "Opening Chrome")[0]["phase"], "acting")

    def test_step_then_result_pair(self):
        s = self.frames("step", {"id": "s1", "label": "Open Gmail", "icon": "mail"})[0]
        self.assertEqual((s["t"], s["status"], s["title"]), ("step", "running", "Open Gmail"))
        self.assertEqual(self.frames("result", {"id": "s1", "ok": True})[0]["status"], "done")
        r = self.frames("result", {"id": "s1", "ok": False, "error": "no window"})[0]
        self.assertEqual((r["status"], r["error"]), ("failed", "no window"))

    def test_exit_gives_result_and_state_but_not_for_busy_refusal(self):
        f = self.frames("exit", {"ok": True, "ms": 1200})
        self.assertEqual([x["t"] for x in f], ["result", "state"])
        self.assertEqual(f[1]["phase"], "done")
        self.assertEqual(self.frames("exit", {"ok": False, "error": "boom"})[1]["phase"], "error")
        self.assertEqual(self.frames("exit", {"ok": False, "error": "already busy"}), [])

    def test_say_empty_dropped_and_dict_form(self):
        self.assertEqual(self.frames("say", "   "), [])
        self.assertEqual(self.frames("say", {"text": "hi"})[0]["text"], "hi")

    def test_extreme_detection(self):
        for s in ("Permanently delete 40 files", "Buy the ticket for $80", "rm -rf the build folder", "Empty the trash",
                  "Wipe the drive", "Send money to Sam", "Restart the PC"):
            self.assertTrue(pfilter.is_extreme(s), s)
        for s in ("Open Chrome", "Reply to Anna", "Play music"):
            self.assertFalse(pfilter.is_extreme(s), s)
        self.assertTrue(pfilter.is_extreme("harmless looking", flagged=True))

    def test_confirm_frame_marks_extreme_without_trusting_the_event_only(self):
        f = self.frames("confirm", {"id": "c1", "summary": "Permanently delete the folder?"})[0]
        self.assertTrue(f["extreme"])
        self.assertEqual(f["t0_ms"], 1000)  # stamped by the server, never by the sender

    def test_notify_payload_has_no_content(self):
        n = pfilter.notify_for({"t": "confirm", "id": "c1", "summary": "secret plans"})
        self.assertEqual(n["kind"], "needs_you")
        self.assertNotIn("secret", repr(n))
        self.assertIsNone(pfilter.notify_for({"t": "result", "ok": True}, task_ms=1000))   # short task: no ping
        self.assertEqual(pfilter.notify_for({"t": "result", "ok": True}, task_ms=60000)["kind"], "done")
        self.assertEqual(pfilter.notify_for({"t": "result", "ok": False})["kind"], "failed")
        self.assertIsNone(pfilter.notify_for({"t": "say"}))


class BridgeBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nimbus-bridge-")
        self.now = [1_700_000_000_000]
        self.d = FakeDaemon()
        self.b = PhoneBridge(self.d, ring_size=50, queue_size=8, clock=lambda: self.now[0],
                             quick_actions=[{"id": "q1", "prompt": "Summarise my unread mail"},
                                            {"id": "q2", "prompt": "Lock the screen", "ask_before": "delete"}],
                             attach_roots=[self.tmp])
        self.d.hooks.append(self.b.hook)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)


class FanOut(BridgeBase):
    def test_events_reach_every_client_in_order(self):
        qa, _ = self.b.connect("a")
        qb, _ = self.b.connect("b")
        self.d.emit("say", "one")
        self.d.emit("say", "two")
        for q in (qa, qb):
            got = [f for f in q.get_batch(0.2) if f["t"] == "say"]
            self.assertEqual([f["text"] for f in got], ["one", "two"])
            self.assertEqual([f["seq"] for f in got], sorted(f["seq"] for f in got))

    def test_hook_never_raises_and_respects_disable(self):
        self.d.emit("say", object())  # junk must not blow up the task thread
        self.b.enabled = False
        q, _ = self.b.connect("a")
        self.d.emit("say", "hidden")
        self.assertEqual(q.get_batch(0.05), [])

    def test_hook_is_fast_with_a_stuck_client(self):
        self.b.connect("slow")  # never drained
        t0 = time.monotonic()
        for i in range(500):
            self.d.emit("say", f"m{i}")
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_steps_are_numbered_and_results_enriched(self):
        q, _ = self.b.connect("a")
        self.b.task_started("open gmail")
        self.d.emit("step", {"id": "s1", "label": "Open Gmail"})
        self.d.emit("step", {"id": "s2", "label": "Read inbox"})
        self.d.emit("result", {"id": "s1", "ok": True})
        frames = q.get_batch(0.2)
        steps = [f for f in frames if f["t"] == "step"]
        self.assertEqual([(s["n"], s["status"]) for s in steps], [(1, "running"), (2, "running"), (1, "done")])
        self.assertEqual(steps[2]["title"], "Open Gmail")

    def test_finish_stops_running_steps_and_clears_cards(self):
        self.b.task_started("x")
        self.d.emit("step", {"id": "s1", "label": "Doing"})
        self.d.open_confirm("c1")
        self.d.emit("exit", {"ok": False, "error": "stopped"})
        snap = self.b.snapshot()
        self.assertEqual(snap["steps"][0]["status"], "stopped")
        self.assertIsNone(snap["confirm"])
        self.assertEqual(snap["phase"], "error")

    def test_notifications_only_for_the_right_frames(self):
        got = []
        self.b.on_notify.append(got.append)
        self.b.task_started("long job")
        self.d.open_confirm("c1")
        self.assertEqual([n["kind"] for n in got], ["needs_you"])
        self.now[0] += 60_000
        self.d.emit("exit", {"ok": True, "ms": 60000})
        self.assertEqual([n["kind"] for n in got], ["needs_you", "done"])

    def test_short_task_does_not_notify_done(self):
        got = []
        self.b.on_notify.append(got.append)
        self.b.task_started("quick")
        self.now[0] += 2000
        self.d.emit("exit", {"ok": True, "ms": 2000})
        self.assertEqual(got, [])

    def test_notify_callback_failure_is_contained(self):
        self.b.on_notify.append(lambda n: 1 / 0)
        self.d.open_confirm("c1")  # must not raise
        self.assertEqual(self.b.snapshot()["confirm"]["id"], "c1")

    def test_notes_are_not_kept_in_the_ring(self):
        self.d.open_confirm("c1")
        self.assertNotIn("notify", [f["t"] for f in self.b.ring.since(0)])


class Reconnect(BridgeBase):
    def test_small_gap_replays_from_the_ring(self):
        self.d.emit("say", "a")
        head = self.b.ring.head
        self.d.emit("say", "b")
        self.d.emit("say", "c")
        q, first = self.b.connect("a", last_seq=head, epoch=self.b.epoch)
        self.assertEqual([f["text"] for f in first], ["b", "c"])

    def test_no_loss_between_replay_and_live(self):
        self.d.emit("say", "a")
        q, first = self.b.connect("a", last_seq=0, epoch=self.b.epoch)
        self.d.emit("say", "live")
        self.assertEqual([f["text"] for f in q.get_batch(0.2)], ["live"])
        self.assertEqual([f["text"] for f in first], ["a"])

    def test_gap_too_large_sends_one_snapshot(self):
        for i in range(80):
            self.d.emit("say", str(i))
        q, first = self.b.connect("a", last_seq=1, epoch=self.b.epoch)
        self.assertEqual(len(first), 1)
        self.assertTrue(first[0]["snapshot"])

    def test_other_epoch_means_daemon_restarted(self):
        self.d.emit("say", "a")
        q, first = self.b.connect("a", last_seq=1, epoch="old-epoch")
        self.assertTrue(first[0]["snapshot"])
        self.assertEqual(first[0]["epoch"], self.b.epoch)

    def test_first_connect_gets_a_snapshot_with_live_state(self):
        self.b.task_started("play jazz")
        self.d.emit("step", {"id": "s1", "label": "Open Spotify"})
        self.d.open_confirm("c1", "Play on the speaker?")
        _, first = self.b.connect("a")
        s = first[0]
        self.assertEqual(s["task"]["text"], "play jazz")
        self.assertEqual(s["steps"][0]["title"], "Open Spotify")
        self.assertEqual(s["confirm"]["id"], "c1")
        self.assertEqual(s["seq"], self.b.ring.head)

    def test_reconnect_replaces_old_queue(self):
        q1, _ = self.b.connect("a")
        q2, _ = self.b.connect("a")
        self.assertTrue(q1.closed)
        self.assertEqual(self.b.clients(), ["a"])
        self.b.disconnect("a", q1)  # a late cleanup from the old connection must not drop the new one
        self.assertEqual(self.b.clients(), ["a"])
        self.b.disconnect("a", q2)
        self.assertEqual(self.b.clients(), [])

    def test_kick_closes_queue(self):
        q, _ = self.b.connect("a")
        self.b.kick("a")
        self.assertTrue(q.closed)
        self.assertEqual(self.b.clients(), [])

    def test_overflow_flags_resync(self):
        q, _ = self.b.connect("a")  # queue_size 8
        for i in range(30):
            self.d.emit("say", str(i))
        self.assertTrue(q.take_lost())
        self.assertTrue(self.b.resync()["snapshot"])


class Commands(BridgeBase):
    def test_task_starts_with_source_phone_and_plain_defaults(self):
        r = self.b.handle({"t": "task", "text": "  open gmail  "}, device="Pixel")
        self.assertTrue(r["ok"])
        self.assertEqual(self.d.tasks, [("open gmail", "phone", None)])

    def test_task_validation(self):
        cases = [({"t": "task"}, "empty"), ({"t": "task", "text": "  "}, "empty"), ({"t": "task", "text": 5}, "empty"),
                 ({"t": "task", "text": "x" * 4001}, "too_long")]
        for frame, err in cases:
            r = self.b.handle(frame)
            self.assertEqual((r["ok"], r["error"]), (False, err), frame)
        self.assertEqual(self.d.tasks, [])

    def test_ask_before_is_shape_checked(self):
        self.b.handle({"t": "task", "text": "a", "ask_before": "delete"})
        self.d.task = None
        self.b.handle({"t": "task", "text": "b", "ask_before": "rm -rf; x"})
        self.assertEqual([t[2] for t in self.d.tasks], ["delete", None])

    def test_busy_task_is_refused(self):
        self.b.handle({"t": "task", "text": "first"})
        r = self.b.handle({"t": "task", "text": "second"})
        self.assertEqual((r["ok"], r["error"]), (False, "busy"))
        self.assertEqual(len(self.d.tasks), 1)

    def test_daemon_refusal_reported(self):
        self.d.refuse = True
        self.assertEqual(self.b.handle({"t": "task", "text": "x"})["error"], "busy")

    def test_no_daemon(self):
        b = PhoneBridge(None)
        self.assertEqual(b.handle({"t": "task", "text": "x"})["error"], "no_daemon")

    def test_attachments_only_from_quarantine(self):
        inside = os.path.join(self.tmp, "photo.jpg")
        open(inside, "wb").write(b"x")
        r = self.b.handle({"t": "task", "text": "what is this", "attachments": [{"path": inside}]})
        self.assertTrue(r["ok"])
        self.assertIn(f"[attached file: {os.path.realpath(inside)}]", self.d.tasks[-1][0])

    def test_attachment_outside_or_traversal_refused(self):
        self.d.task = None
        for p in ("/etc/passwd", os.path.join(self.tmp, "..", "..", "etc", "passwd"), self.tmp, os.path.join(self.tmp, "missing")):
            r = self.b.handle({"t": "task", "text": "x", "attachments": [{"path": p}]})
            self.assertEqual((r["ok"], r["error"]), (False, "bad_attachment"), p)
        self.assertEqual(self.d.tasks, [])

    def test_symlink_escape_refused(self):
        link = os.path.join(self.tmp, "link")
        os.symlink("/etc/hostname", link)
        r = self.b.handle({"t": "task", "text": "x", "attachments": [link]})
        self.assertEqual(r["error"], "bad_attachment")

    def test_too_many_attachments_refused(self):
        r = self.b.handle({"t": "task", "text": "x", "attachments": ["a"] * 9})
        self.assertEqual(r["error"], "bad_attachment")

    def test_quick_actions_only_run_known_prompts(self):
        self.assertTrue(self.b.handle({"t": "quick", "id": "q1"})["ok"])
        self.assertEqual(self.d.tasks[-1][0], "Summarise my unread mail")
        self.d.task = None
        self.assertTrue(self.b.handle({"t": "quick", "id": "q2"})["ok"])
        self.assertEqual(self.d.tasks[-1][2], "delete")
        self.assertEqual(self.b.handle({"t": "quick", "id": "evil", "prompt": "rm -rf ~"})["error"], "unknown_quick")

    def test_cancel(self):
        self.assertEqual(self.b.handle({"t": "cancel"})["error"], "nothing_running")
        self.b.handle({"t": "task", "text": "x"})
        self.assertTrue(self.b.handle({"t": "cancel"})["ok"])
        self.assertTrue(self.d.task.stopped)
        self.assertIn("phone", self.d.task.stop_reasons[0])

    def test_unknown_and_malformed_frames(self):
        for f in ("str", 5, None, [], {}, {"t": "rm"}, {"t": 5}):
            r = self.b.handle(f)
            self.assertFalse(r["ok"], f)
        self.assertEqual(self.b.handle({"t": "ping"})["t"], "pong")


class ConfirmFirstAnswerWins(BridgeBase):
    def test_phone_answer_reaches_the_task_with_its_name(self):
        self.d.open_confirm("c1")
        r = self.b.handle({"t": "confirm_answer", "id": "c1", "ok": True}, device="Pixel 8")
        self.assertEqual((r["ok"], r["accepted"]), (True, True))
        self.assertEqual(self.d.confirm_answers, [("c1", True, "phone:Pixel 8")])

    def test_second_phone_loses(self):
        self.d.open_confirm("c1")
        a = self.b.handle({"t": "confirm_answer", "id": "c1", "ok": True}, device="A")
        b = self.b.handle({"t": "confirm_answer", "id": "c1", "ok": False}, device="B")
        self.assertTrue(a["accepted"])
        self.assertFalse(b["accepted"])
        self.assertTrue(b["late"])
        self.assertEqual(len(self.d.confirm_answers), 1)

    def test_pc_answering_first_beats_the_phone(self):
        self.d.open_confirm("c1")
        self.d.task.answer_confirm("c1", False, by="pc")   # the bar clicked Cancel
        r = self.b.handle({"t": "confirm_answer", "id": "c1", "ok": True}, device="Pixel")
        self.assertFalse(r["accepted"])
        self.assertEqual(self.d.confirm_answers, [("c1", False, "pc")])

    def test_confirm_done_clears_the_card_on_other_clients(self):
        q, _ = self.b.connect("other")
        self.d.open_confirm("c1")
        self.d.emit("confirm_done", {"id": "c1", "by": "phone:Pixel"})
        got = [f for f in q.get_batch(0.2) if f["t"] in ("confirm", "confirm_done")]
        self.assertEqual([(f["t"], f["id"]) for f in got], [("confirm", "c1"), ("confirm_done", "c1")])
        self.assertEqual(got[1]["by"], "phone:Pixel")
        self.assertIsNone(self.b.snapshot()["confirm"])

    def test_concurrent_answers_exactly_one_wins(self):
        for n in range(20):
            cid = f"c{n}"
            self.d.open_confirm(cid)
            wins, start = [], threading.Barrier(6)

            def go(i):
                start.wait()
                wins.append(self.b.handle({"t": "confirm_answer", "id": cid, "ok": i % 2 == 0}, device=f"d{i}")["accepted"])
            ts = [threading.Thread(target=go, args=(i,)) for i in range(6)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(wins.count(True), 1, cid)

    def test_bad_frames(self):
        self.d.open_confirm("c1")
        for f in ({"t": "confirm_answer"}, {"t": "confirm_answer", "id": "c1"}, {"t": "confirm_answer", "id": "c1", "ok": "yes"},
                  {"t": "confirm_answer", "id": 5, "ok": True}):
            self.assertEqual(self.b.handle(f)["error"], "bad_frame", f)
        self.assertEqual(self.d.confirm_answers, [])

    def test_nothing_running(self):
        self.assertEqual(self.b.handle({"t": "confirm_answer", "id": "c", "ok": True})["error"], "nothing_running")

    def test_extreme_approve_needs_fresh_signature_but_deny_never_does(self):
        self.d.open_confirm("c1", "Permanently delete 40 files?")
        r = self.b.handle({"t": "confirm_answer", "id": "c1", "ok": True}, fresh=False)
        self.assertEqual((r["ok"], r["error"]), (False, "needs_fresh_signature"))
        self.assertEqual(self.d.confirm_answers, [])
        self.assertTrue(self.b.handle({"t": "confirm_answer", "id": "c1", "ok": False}, fresh=False)["accepted"])  # a phone can always say no

    def test_extreme_approve_with_fresh_signature(self):
        self.d.open_confirm("c1", "Permanently delete 40 files?")
        self.assertTrue(self.b.handle({"t": "confirm_answer", "id": "c1", "ok": True}, fresh=True)["accepted"])

    def test_device_label_cannot_inject(self):
        self.d.open_confirm("c1")
        self.b.handle({"t": "confirm_answer", "id": "c1", "ok": True}, device="Pixel\n\x1b[31m<b>x</b>")
        by = self.d.confirm_answers[0][2]
        self.assertTrue(by.startswith("phone:"))
        for ch in "\n\x1b<>":
            self.assertNotIn(ch, by)


class ReviewPause(BridgeBase):
    def test_review_card_then_cancel(self):
        q, _ = self.b.connect("a")
        self.d.task = fakes.FakeTask(self.d)
        self.d.emit("review", {"id": "r1", "category": "send", "label": "Sending the email to Sam", "short": "Send",
                               "now_label": "Send now", "seconds": 5, "rect": [1, 2, 3, 4], "pointer": [5, 6]})
        f = [x for x in q.get_batch(0.2) if x["t"] == "review"][0]
        self.assertEqual((f["id"], f["seconds"], f["now_label"]), ("r1", 5, "Send now"))
        self.assertNotIn("rect", f)       # screen coordinates stay on the PC
        self.assertNotIn("pointer", f)
        self.assertEqual(f["t0_ms"], self.now[0])  # countdown anchor comes from the server clock
        self.assertTrue(self.b.handle({"t": "review_answer", "id": "r1", "do": "cancel"}, device="Pixel")["ok"])
        self.assertEqual(self.d.reviews, [("r1", "cancel")])

    def test_review_answer_validation(self):
        self.d.task = fakes.FakeTask(self.d)
        for f in ({"t": "review_answer", "id": "r1", "do": "explode"}, {"t": "review_answer", "do": "now"},
                  {"t": "review_answer", "id": 1, "do": "now"}):
            self.assertEqual(self.b.handle(f)["error"], "bad_frame")
        self.assertEqual(self.d.reviews, [])

    def test_review_end_clears_snapshot(self):
        self.d.emit("review", {"id": "r1", "seconds": 5})
        self.assertEqual(self.b.snapshot()["review"]["id"], "r1")
        self.d.emit("review_end", {"id": "r1", "outcome": "cancelled", "source": "phone"})
        self.assertIsNone(self.b.snapshot()["review"])

    def test_review_end_of_other_id_keeps_current(self):
        self.d.emit("review", {"id": "r2", "seconds": 5})
        self.d.emit("review_end", {"id": "r1"})
        self.assertEqual(self.b.snapshot()["review"]["id"], "r2")

    def test_review_notifies_phone(self):
        got = []
        self.b.on_notify.append(got.append)
        self.d.emit("review", {"id": "r1", "seconds": 5})
        self.assertEqual(got[0]["kind"], "needs_you")


class ApprovalsTests(unittest.TestCase):
    """The stricter, auth-aware approvals layer (signatures for extreme confirms, expiry, ack frames)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nimbus-appr-")
        self.clock = Clock()
        self.reg = devices.DeviceRegistry(os.path.join(self.tmp, "d.json"), clock=self.clock)
        self.au = auth.Authenticator(self.reg, b"k" * 32, clock=self.clock)
        self.sunk = []
        self.rsunk = []
        self.ap = approvals.Approvals(self.au, lambda c, ok, by: self.sunk.append((c, ok, by)),
                                      lambda r, do, by: self.rsunk.append((r, do, by)), clock=self.clock)
        self.k = DeviceKey("Pixel 8")
        self.k.device_id = self.reg.add("Pixel 8", self.k.public_b64u)["id"]
        self.dev = {"id": self.k.device_id, "name": "Pixel 8"}

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def card(self, cid="c1", extreme=False, countdown=30):
        self.ap.observe("confirm", {"id": cid, "summary": "Do the thing?", "countdown_s": countdown, "extreme": extreme,
                                    "t0_ms": self.clock.ms})

    def test_normal_confirm_accept_and_done_event(self):
        self.card()
        r = self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True})
        self.assertTrue(r.accepted)
        self.assertEqual(self.sunk, [("c1", True, "phone:Pixel 8")])
        self.assertEqual(r.done_event(), {"id": "c1", "by": "phone:Pixel 8", "ok": True})
        self.assertEqual(r.frame(), {"t": "confirm_ack", "id": "c1", "accepted": True, "code": "ok"})

    def test_second_answer_is_already_answered(self):
        self.card()
        self.ap.answer_confirm(self.dev, {"id": "c1", "ok": False})
        r = self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True})
        self.assertEqual((r.accepted, r.code), (False, "already_answered"))
        self.assertEqual(len(self.sunk), 1)

    def test_unknown_confirm_and_bad_requests(self):
        self.assertEqual(self.ap.answer_confirm(self.dev, {"id": "nope", "ok": True}).code, "unknown_confirm")
        self.card()
        for f in ({"id": "c1"}, {"id": "c1", "ok": 1}, {"id": "../x", "ok": True}, "x", None, {"ok": True}):
            self.assertEqual(self.ap.answer_confirm(self.dev, f).code, "bad_request", f)
        self.assertEqual(self.ap.answer_confirm({}, {"id": "c1", "ok": True}).code, "bad_request")
        self.assertEqual(self.sunk, [])

    def test_revoked_device_cannot_answer(self):
        self.card()
        self.reg.revoke(self.k.device_id)
        r = self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True})
        self.assertEqual((r.accepted, r.code, r.status), (False, "unknown_device", 401))
        self.assertEqual(self.sunk, [])

    def test_expired_confirm(self):
        self.card(countdown=10)
        self.clock.advance(10 + approvals.GRACE_S + 1)
        self.assertEqual(self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True}).code, "expired")
        self.assertEqual(self.sunk, [])

    def test_inside_grace_still_accepted(self):
        self.card(countdown=10)
        self.clock.advance(10 + approvals.GRACE_S - 0.5)
        self.assertTrue(self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True}).accepted)

    def test_extreme_approve_without_signature_says_approve_on_pc(self):
        self.card(extreme=True)
        r = self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True})
        self.assertEqual((r.accepted, r.code, r.need_pc), (False, "approve_on_pc", True))
        self.assertEqual(self.sunk, [])
        # the card stays up for the PC
        self.assertEqual(self.ap.snapshot()["confirms"][0]["id"], "c1")

    def test_extreme_approve_with_fresh_signature(self):
        self.card(extreme=True)
        ts, n, sig = self.k.confirm_sig("c1", True, ts_ms=self.clock.ms)
        r = self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True, "ts": ts, "nonce": n, "sig": sig})
        self.assertTrue(r.accepted, r)
        self.assertEqual(self.sunk, [("c1", True, "phone:Pixel 8")])

    def test_extreme_signature_rejections(self):
        self.card(extreme=True)
        other = DeviceKey("x")
        other.device_id = self.k.device_id
        ts, n, sig = other.confirm_sig("c1", True, ts_ms=self.clock.ms)           # wrong key
        self.assertEqual(self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True, "ts": ts, "nonce": n, "sig": sig}).code, "bad_signature")
        ts, n, sig = self.k.confirm_sig("c1", False, ts_ms=self.clock.ms)         # a "no" re-labelled as "yes"
        self.assertEqual(self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True, "ts": ts, "nonce": n, "sig": sig}).code, "bad_signature")
        ts, n, sig = self.k.confirm_sig("c1", True, ts_ms=self.clock.ms - 40_000)  # older than 30 s
        self.assertEqual(self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True, "ts": ts, "nonce": n, "sig": sig}).code, "stale_signature")
        ts, n, sig = self.k.confirm_sig("c1", True, ts_ms=self.clock.ms)
        self.assertEqual(self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True, "ts": "soon", "nonce": n, "sig": sig}).code,
                         "bad_timestamp_or_nonce")
        self.assertEqual(self.sunk, [])

    def test_signature_made_before_the_card_existed_is_refused(self):
        ts, n, sig = self.k.confirm_sig("c1", True, ts_ms=self.clock.ms - 10_000)
        self.clock.advance(5)
        self.card(extreme=True)
        r = self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True, "ts": ts, "nonce": n, "sig": sig})
        self.assertEqual(r.code, "stale_signature")

    def test_extreme_deny_needs_no_signature(self):
        self.card(extreme=True)
        self.assertTrue(self.ap.answer_confirm(self.dev, {"id": "c1", "ok": False}).accepted)

    def test_signature_cannot_be_replayed_for_a_second_card(self):
        self.card("c1", extreme=True)
        ts, n, sig = self.k.confirm_sig("c1", True, ts_ms=self.clock.ms)
        frame = {"id": "c1", "ok": True, "ts": ts, "nonce": n, "sig": sig}
        self.assertTrue(self.ap.answer_confirm(self.dev, frame).accepted)
        self.card("c1", extreme=True)  # same id re-used by a new card
        self.assertEqual(self.ap.answer_confirm(self.dev, frame).code, "replay")

    def test_only_a_literal_true_marks_extreme(self):
        for v in ("true", 1, "yes", None):
            self.ap.observe("confirm", {"id": "c9", "summary": "x", "extreme": v, "t0_ms": self.clock.ms})
            self.assertFalse(self.ap.snapshot()["confirms"][-1]["extreme"], v)
            self.ap.observe("confirm_done", {"id": "c9"})

    def test_hostile_event_data_is_sanitised(self):
        self.ap.observe("confirm", {"id": "c1", "summary": "Hi\x1b[31m\x00there" + "A" * 5000, "countdown_s": 10 ** 9,
                                    "t0_ms": self.clock.ms + 10 ** 12})
        f = self.ap.snapshot()["confirms"][0]
        self.assertNotIn("\x1b", f["summary"])
        self.assertLessEqual(len(f["summary"]), approvals.MAX_SUMMARY)
        self.assertLessEqual(f["countdown_s"], approvals.MAX_COUNTDOWN_S)
        self.assertLessEqual(f["t0_ms"], self.clock.ms + 6000)  # a future start cannot extend the window
        for bad in ({"id": "a b"}, {"id": 3}, {"summary": "x"}, {"id": "x" * 100}):
            self.assertIsNone(self.ap.observe("confirm", bad))
        self.assertIsNone(self.ap.observe("confirm", "str"))

    def test_pending_is_bounded(self):
        for i in range(100):
            self.card(f"c{i}")
        self.assertLessEqual(len(self.ap.snapshot()["confirms"]), approvals.MAX_PENDING)

    def test_snapshot_drops_expired_and_answered(self):
        self.card("a", countdown=5)
        self.card("b", countdown=100)
        self.ap.answer_confirm(self.dev, {"id": "b", "ok": False})
        self.clock.advance(5 + approvals.GRACE_S + 1)
        self.assertEqual(self.ap.snapshot()["confirms"], [])

    def test_sink_failure_is_an_error_not_a_crash(self):
        self.ap._confirm_sink = lambda *a: 1 / 0
        self.card()
        self.assertEqual(self.ap.answer_confirm(self.dev, {"id": "c1", "ok": True}).code, "error")

    def test_review_cancel_and_now(self):
        self.ap.observe("review", {"id": "r1", "seconds": 5, "label": "Sending", "t0_ms": self.clock.ms})
        r = self.ap.answer_review(self.dev, {"id": "r1", "do": "cancel"})
        self.assertTrue(r.accepted)
        self.assertEqual(self.rsunk, [("r1", "cancel", "phone:Pixel 8")])
        self.assertEqual(self.ap.answer_review(self.dev, {"id": "r1", "do": "now"}).code, "already_answered")

    def test_review_validation_and_expiry(self):
        self.ap.observe("review", {"id": "r1", "seconds": 5, "t0_ms": self.clock.ms})
        self.assertEqual(self.ap.answer_review(self.dev, {"id": "r1", "do": "delete-everything"}).code, "bad_request")
        self.assertEqual(self.ap.answer_review(self.dev, {"id": "zzz", "do": "now"}).code, "unknown_review")
        self.clock.advance(5 + approvals.GRACE_S + 1)
        self.assertEqual(self.ap.answer_review(self.dev, {"id": "r1", "do": "now"}).code, "expired")
        self.assertEqual(self.rsunk, [])

    def test_review_frame_has_no_coordinates(self):
        f = self.ap.observe("review", {"id": "r1", "seconds": 5, "rect": [1, 2, 3, 4], "pointer": [1, 1], "t0_ms": self.clock.ms})
        self.assertNotIn("rect", f)
        self.assertNotIn("pointer", f)

    def test_review_seconds_are_clamped(self):
        f = self.ap.observe("review", {"id": "r1", "seconds": 99999, "t0_ms": self.clock.ms})
        self.assertLessEqual(f["seconds"], 15)


class PhoneWiring(unittest.TestCase):
    """The object nimbusd holds: off by default, hook only when enabled, disable removes everything."""

    def test_off_by_default_adds_no_hook(self):
        hooks = []
        p = Phone(FakeDaemon(), lambda *a: None, hooks, {})
        self.assertEqual(hooks, [])
        self.assertFalse(p.on)

    def test_enabled_false_values_stay_off(self):
        for v in (False, None, "true", 1, "yes"):
            hooks = []
            Phone(FakeDaemon(), lambda *a: None, hooks, {"phone": {"enabled": v}})
            self.assertEqual(hooks, [], v)

    def test_command_enable_disable(self):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp(prefix="nimbus-wire-")
        self.addCleanup(shutil.rmtree, tmp, True)
        hooks, events = [], []
        p = Phone(FakeDaemon(), lambda ev, d: events.append((ev, d)), hooks, {"phone": {"port": 0, "tls": "off"}},
                  state_dir=tmp, gateway_kw={"binds": [("127.0.0.1", "local")]})
        self.addCleanup(p.shutdown)
        p.command({"what": "enable"})
        self.assertEqual(len(hooks), 2)  # the bridge and the approvals/notification hook
        self.assertEqual(events[-1][0], "phone_devices")
        self.assertTrue(events[-1][1]["enabled"])
        q, _ = p.bridge.connect("a")
        p.command({"what": "disable"})
        self.assertEqual(hooks, [])
        self.assertTrue(q.closed)
        self.assertFalse(events[-1][1]["enabled"])

    def test_task_started_ignored_while_off(self):
        p = Phone(FakeDaemon(), lambda *a: None, [], {})
        p.task_started("x")
        self.assertIsNone(p.bridge.task)


if __name__ == "__main__":
    unittest.main()
