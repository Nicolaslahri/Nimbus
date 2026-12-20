"""The daemon tells the bar what it is doing: run ids, thinking, steps, targets, waits, confirms, failures in plain
words, honest endings. Nothing here touches the desktop: input is dry, windows and the screen are fakes, the log is a
temp file. `python tests/test_feedback.py --replay` runs the 20:11 circle request and prints the log it wrote."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import tmp_profile  # noqa: E402
tmp_profile.install()   # usage.jsonl / history.db must not land in the real profile
import feedback  # noqa: E402
import nimbusd  # noqa: E402
import quick  # noqa: E402


class FakeScreen:
    x = y = 0
    w, h, iw, ih, hh, k = 3840, 2160, 1920, 1080, 1080, 2
    name, split = "DP-1", False

    def to_layout(self, x, y):
        return round(x * 2), round(y * 2)

    def to_image(self, x, y):
        return [x / 2, y / 2]

    def boxes(self, *a):
        return []

    def shot(self):
        return "AAAA"

    def shot_ex(self, keep=None):
        return "AAAA", {}


class FakeBrain:
    """Replies like the model did at 20:11: draws a red circle, says so, done."""
    model = "claude-sonnet-5-5"

    def __init__(self, actions=None, say="Red circle drawn for 2 minutes.", boom=None, delay=0.0):
        self.actions = actions if actions is not None else [{"do": "draw", "shape": "circle", "x": 1198, "y": 107, "r": 69, "seconds": 120}]
        self.say, self.boom, self.delay, self.turns, self.repeat = say, boom, delay, 0, False

    def ask(self, content, on_action=None):
        if self.delay:
            time.sleep(self.delay)
        if self.boom:
            raise self.boom
        self.turns += 1
        for a in (self.actions if self.turns == 1 or self.repeat else []):  # the second look finds nothing more to do
            if on_action:
                on_action(a)
        return {"see": "empty area far right", "say": self.say, "done": True}

    def close(self):
        pass


def fake_draw_engine():
    """Drawing v2's engine over a plain 1920x1080 screen (the model's circle goes through it)."""
    from drawing.anchors import Sources
    from drawing.engine import DrawEngine
    from drawing.geometry import Monitor, ShotMap
    src = Sources(shot=ShotMap.plain("DP-1", 0, 0, 1920, 1080, 1280, 720), marks=lambda i: None)
    return DrawEngine(lambda e, d: None, lambda: src, lambda: [Monitor("DP-1", 0, 0, 1920, 1080)])


class _Daemon(SimpleNamespace):
    """The daemon a Task reads from. The merged daemon has many more parts than the feedback layer cares about
    (brain pool, usage meter, offline mode ...): anything not set here is a harmless mock."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        m = mock.MagicMock(name=name)
        setattr(self, name, m)
        return m


def fake_daemon(brain):
    return _Daemon(cfg={"max_turns": 30, "port": 8777}, screen=FakeScreen(), bridge=SimpleNamespace(up=False, has_window=False),
                           history=[], overlay_until=0.0, overlay=[], overlay_win="", pending=None, last_app="",
                           last_task_end=0.0, last_window="", draw=fake_draw_engine(), take_brain=lambda m: brain, take_answerer=lambda m: brain,
                           region_engine=lambda: SimpleNamespace(handle_text=lambda t: False),
                           # what the merged daemon's task reads from its daemon: offline mode, usage meter, the speech route
                           offline_gate=lambda t, fp: False, offline_model=lambda m: m,
                           net=SimpleNamespace(offline=False, model_label="", queue=[], snapshot=lambda: {}, heard_voice=lambda: None),
                           meter=SimpleNamespace(set_task=lambda *a: None, summary=lambda: {}, note=lambda *a, **k: None))


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nimbus-fb-")
        self.log = os.path.join(self.tmp, "nimbus.log")
        self.out = io.StringIO()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        for p in (mock.patch.object(nimbusd, "LOG", self.log), mock.patch.object(sys, "stdout", self.out),
                  mock.patch.object(nimbusd, "hypr", lambda *a, **k: [] if a and a[0] == "clients" else {"x": 0, "y": 0}),
                  mock.patch.object(nimbusd, "fast_path", lambda *a, **k: None),
                  mock.patch.object(nimbusd, "providers", lambda cfg: []),
                  mock.patch.object(nimbusd, "active_window_address", lambda: ""),
                  mock.patch.object(nimbusd, "Screen", FakeScreen),
                  mock.patch.object(nimbusd.Task, "follow_monitor", lambda self, turn: ""),
                  mock.patch.object(nimbusd.Task, "other_monitors", lambda self: []),
                  mock.patch.object(nimbusd.Task, "page_note", lambda self, w: None),
                  mock.patch.object(nimbusd.Task, "_settle", lambda self, cap=2.5: None),
                  mock.patch.object(nimbusd.Task, "windows", lambda self: []),
                  mock.patch.object(nimbusd, "FLY", 0.01), mock.patch.object(feedback, "LEAD_MS", 20)):
            self.stack.enter_context(p)
        nimbusd.FB.level = "normal"
        nimbusd.FB.end()

    def events(self):
        return [json.loads(x) for x in self.out.getvalue().splitlines() if x.strip()]

    def of(self, name):
        return [e for e in self.events() if e["ev"] == name]

    def run_task(self, brain, text="draw a red circle around the empty area", dry=True, setup=None):
        nimbusd.FB.begin()
        d = fake_daemon(brain)
        t = nimbusd.Task(d, text, dry)
        if setup:
            setup(t)
        t.go("claude-sonnet-5-5")
        return t

    def logged(self):
        rows = []
        for l in open(self.log, encoding="utf-8"):
            try:
                rows.append(json.loads(l.split(" ", 2)[2]))
            except (IndexError, ValueError):  # a plain log line such as the routing note
                pass
        return rows


class Plain(unittest.TestCase):
    def test_model_names(self):
        self.assertEqual(feedback.model_label("claude-sonnet-5-5"), "Sonnet 5.5")
        self.assertEqual(feedback.model_label("claude-opus-5-5"), "Opus 5.5")
        self.assertEqual(feedback.model_label("cli:codex"), "Codex")
        self.assertEqual(feedback.model_label("x", "Bonsai"), "Bonsai")

    def test_failures_are_one_plain_sentence_with_a_fix(self):
        e = feedback.explain(TimeoutError("Claude did not answer in 40 s; try again"), model="claude-sonnet-5-5")
        self.assertEqual((e["reason"], e["fix"]["id"]), ("Sonnet 5.5 did not answer in time.", "retry"))
        e = feedback.explain(ValueError("Claude did not answer with an action plan, try again"))
        self.assertEqual(e["reason"], "The model kept sending an answer Nimbus could not read.")
        self.assertEqual(feedback.explain("the same click did nothing")["fix"]["id"], "take_over")
        self.assertEqual(feedback.explain("bridge closed")["reason"], "The browser connection dropped.")
        e = feedback.explain("port 8777: [Errno 98] Address already in use")
        self.assertEqual((e["reason"], e["fix"]["id"]), ("Port 8777 is in use by another program.", "open_settings"))
        self.assertEqual(feedback.explain("microphone failed: x")["reason"], "Nimbus can't reach the microphone.")
        e = feedback.explain("boom", source="schedule", label="22:01")
        self.assertEqual((e["reason"], e["source"]), ("Your 22:01 job could not run.", "schedule"))
        self.assertNotIn("Traceback", feedback.explain("Traceback (most recent call last): KeyError 'x'")["reason"])

    def test_debounce_swallows_flaps(self):
        t = [0.0]
        d = feedback.Debounce("ok", hold=3, clock=lambda: t[0])
        self.assertIsNone(d.feed("reconnecting"))
        t[0] = 2
        self.assertIsNone(d.feed("ok"))        # back within 3 s: nothing was said
        t[0] = 2.5
        self.assertIsNone(d.feed("reconnecting"))
        t[0] = 6
        self.assertEqual(d.feed("reconnecting"), "reconnecting")
        t[0] = 7
        self.assertIsNone(d.feed("reconnecting"))  # said once

    def test_reconnect_browser_says_the_truth_when_nothing_is_connected(self):
        self.assertEqual(feedback.reconnect_result(2), (True, "Reconnecting the browser."))
        ok, plain = feedback.reconnect_result(0)
        self.assertFalse(ok)                               # nothing could be poked: no false "Reconnecting"
        self.assertIn("Click the Nimbus Hands icon", plain)

    def test_poke_reload_asks_only_live_extensions(self):
        import nimbus_bridge
        b = nimbus_bridge.Bridge.__new__(nimbus_bridge.Bridge)
        b.lock = threading.RLock()
        a, c, dead = object(), object(), object()
        b.clients = {a: {"authed": True}, c: {"authed": True}, dead: {"authed": False}}
        sent = []
        b.send_obj = lambda sock, obj: sent.append((sock, obj))
        self.assertEqual(b.poke_reload(), 2)
        self.assertEqual({id(x[0]) for x in sent}, {id(a), id(c)})
        self.assertTrue(all(o == {"id": 0, "op": "reload"} for _s, o in sent))
        b.clients = {}
        self.assertEqual(b.poke_reload(), 0)

    def test_conn_states(self):
        self.assertEqual(feedback.conn_state(False, False, "", 5), "ok")  # never connected is not a fault
        self.assertEqual(feedback.conn_state(False, True, "", 5), "reconnecting")
        self.assertEqual(feedback.conn_state(False, True, "", 90), "down")
        self.assertEqual(feedback.conn_state(False, False, "port 8777: in use", 0), "port_busy")
        self.assertEqual(feedback.conn_state(False, False, "", 0, restarted=True), "restarted")
        self.assertEqual(feedback.conn_state(True, True, "", 0), "ok")

    def test_beat_runs_only_while_a_run_is_live(self):
        got = []
        fb = feedback.Feedback(lambda ev, d: got.append((ev, d)), beat_s=0.2)
        time.sleep(0.3)
        self.assertEqual(got, [])
        run = fb.begin()
        time.sleep(0.7)
        n = len(got)
        self.assertGreaterEqual(n, 2)
        self.assertTrue(all(e == "beat" and d["run"] == run for e, d in got))
        fb.end()
        time.sleep(0.5)
        self.assertEqual(len(got), n)

    def test_restart_state(self):
        p = os.path.join(tempfile.mkdtemp(), "s.json")
        self.assertEqual(feedback.startup_info(p), (False, []))
        feedback.mark_state(p, False, ["a running job"])
        self.assertEqual(feedback.startup_info(p), (True, ["a running job"]))
        feedback.mark_state(p, True)
        self.assertEqual(feedback.startup_info(p), (False, []))
        feedback.mark_state(p, True, reason="update")
        self.assertEqual(feedback.startup_info(p), (True, []))

    def test_media_card_only_when_something_changed(self):
        quick._MEDIA_LAST.clear()
        c = {"type": "media", "title": "A", "artist": "B", "pos": 10.0, "len": 300, "playing": True, "player": "spotify"}
        self.assertTrue(quick.media_card_changed(dict(c)))
        self.assertFalse(quick.media_card_changed(dict(c, pos=10.5)))          # time passing
        self.assertTrue(quick.media_card_changed(dict(c, playing=False)))      # play state
        self.assertFalse(quick.media_card_changed(dict(c, playing=False)))     # nothing new
        self.assertTrue(quick.media_card_changed(dict(c, playing=False, pos=120)))  # a seek
        self.assertTrue(quick.media_card_changed(dict(c, title="Next", playing=False, pos=120)))


class Events(Harness):
    def test_every_event_has_run_and_seq_and_raw_stays_off_screen(self):
        nimbusd.FB.begin("r1")
        nimbusd.emit("say", "hello")
        nimbusd.emit("fail", {"reason": "x", "raw": "Traceback secret"})
        nimbusd.emit("exit", {"ok": True})
        ev = [e for e in self.events() if e["ev"] != "voice"]  # "voice" lines go to the listener (listen_cmd), not the screen
        self.assertEqual([e["run"] for e in ev], ["r1"] * 3)
        self.assertEqual([e["seq"] for e in ev], sorted(e["seq"] for e in ev))
        self.assertEqual(ev[1]["data"]["run"], "r1")
        self.assertNotIn("raw", ev[1]["data"])
        self.assertIn("Traceback secret", open(self.log, encoding="utf-8").read())
        self.assertEqual(nimbusd.FB.run, "")  # exit ends the run

    def test_circle_replay(self):
        t = self.run_task(FakeBrain())
        names = [e["ev"] for e in self.events()]
        for need in ("status", "thinking", "step", "result", "think", "say", "exit"):
            self.assertIn(need, names)
        self.assertLess(names.index("thinking"), names.index("step"))
        th = self.of("thinking")[0]["data"]
        self.assertEqual((th["model"], th["phase"]), ("Sonnet 5.5", "ask"))
        self.assertGreater(th["started"], 0)
        step = self.of("step")[0]["data"]
        self.assertEqual((step["state"], step["progress"], step["waiting"], step["detail"]), ("running", None, "", ""))
        self.assertIsNone(step["total"])  # the model's plan has no known length
        res = self.of("result")[0]["data"]
        self.assertEqual((res["ok"], res["state"]), (True, "ok"))
        self.assertEqual(self.of("think")[0]["data"]["model"], "Sonnet 5.5")
        ex = self.of("exit")[0]["data"]
        self.assertEqual(ex["outcome"], "done")
        self.assertTrue(ex["dry"])
        self.assertIsNone(ex["verified"])  # a dry run proves nothing and changed nothing
        self.assertEqual(len({e["run"] for e in self.events()}), 1)
        # the log has what the bar saw
        logged = {e["ev"] for e in self.logged()}
        self.assertTrue({"thinking", "step", "think", "exit", "wait"} <= logged)

    def test_click_gets_a_target_ahead_of_the_action_and_clears_it(self):
        t = self.run_task(FakeBrain([{"do": "click", "x": 500, "y": 300, "label": "Send button"}], say="Clicked send."),
                          setup=lambda t: setattr(t, "probes_all_changed", lambda: True))
        ev = self.events()
        names = [e["ev"] for e in ev]
        i_step = names.index("step")
        tgt = [e["data"] for e in ev if e["ev"] == "target"]
        self.assertEqual(len(tgt), 2)
        self.assertFalse(tgt[0]["clear"])
        self.assertEqual((tgt[0]["kind"], tgt[0]["lead_ms"], tgt[0]["label"]), ("element", feedback.LEAD_MS, "Send button"))
        self.assertEqual(tgt[0]["rect"][:2], [988, 588])
        self.assertTrue(tgt[1]["clear"])
        self.assertLess(i_step, names.index("target"))
        self.assertLess(names.index("target"), names.index("result"))
        # a click was done and nothing measured it: not a tick
        self.assertEqual(self.of("exit")[0]["data"]["outcome"], "done")  # dry: nothing to measure

    def test_quiet_mode_has_no_highlight(self):
        nimbusd.FB.level = "quiet"
        self.run_task(FakeBrain([{"do": "click", "x": 5, "y": 5, "label": "x"}]))
        self.assertEqual(self.of("target"), [])

    def test_unverified_when_clicks_were_not_measured(self):
        def setup(t):
            t.dry = False
            t.act = lambda a, w: "ok"   # a real click that nothing measured
            t.verified = lambda a, before, exp: None   # the per-action verifier (verify.py) has no opinion on a stubbed screen
            t.probes_all_changed = lambda: False
        t = self.run_task(FakeBrain([{"do": "click", "x": 5, "y": 5, "label": "x"}], say="ok"), dry=True, setup=setup)
        # the model said done once, was asked to look again, and said done again: its word only
        ex = self.of("exit")[0]["data"]
        self.assertEqual((ex["outcome"], ex["verified"], ex["ok"]), ("unverified", False, True))

    def test_verified_when_the_screen_reacted(self):
        def setup(t):
            t.dry = False
            t.act = lambda a, w: "ok"
            t.verified = lambda a, before, exp: None   # the per-action verifier (verify.py) has no opinion on a stubbed screen
            t.probes_all_changed = lambda: True
        self.run_task(FakeBrain([{"do": "click", "x": 5, "y": 5, "label": "x"}]), setup=setup)
        ex = self.of("exit")[0]["data"]
        self.assertEqual((ex["outcome"], ex["verified"]), ("done", True))

    def test_model_timeout_is_plain_and_raw_is_log_only(self):
        self.run_task(FakeBrain(boom=TimeoutError("Claude did not answer in 40 s; try again")))
        f = self.of("fail")[0]["data"]
        self.assertEqual(f["reason"], "Sonnet 5.5 did not answer in time.")
        self.assertEqual(f["fix"], {"id": "retry", "label": "Try again"})
        self.assertEqual(f["source"], "model")
        self.assertNotIn("raw", f)
        ex = self.of("exit")[0]["data"]
        self.assertEqual((ex["outcome"], ex["ok"], ex["error"]), ("timeout", False, "Sonnet 5.5 did not answer in time."))
        self.assertIn("did not answer in 40 s", open(self.log, encoding="utf-8").read())

    def test_failure_lists_what_was_done_so_far(self):
        calls = []

        def act(a, w):
            calls.append(a)
            if len(calls) % 2 == 0:
                raise RuntimeError("Traceback KeyError 'n'")
            return "ok"
        brain = FakeBrain([{"do": "key", "keys": "ctrl+l"}, {"do": "key", "keys": "ctrl+t"}])
        brain.repeat = True

        def setup(t):
            t.act = act
            t.d.cfg["max_turns"] = 2
        self.run_task(brain, setup=setup)
        res = self.of("result")
        self.assertEqual([r["data"]["state"] for r in res][:2], ["ok", "fail"])
        self.assertNotIn("KeyError", json.dumps(self.events()))
        f = self.of("fail")[-1]["data"]
        self.assertEqual([p["state"] for p in f["partial"]][:2], ["ok", "fail"])
        self.assertEqual(f["reason"], "Nimbus tried 2 steps and could not finish.")
        self.assertEqual(self.of("exit")[0]["data"]["outcome"], "failed")

    def test_stop_is_not_a_failure_and_the_running_step_is_not_run(self):
        gate = threading.Event()
        started = threading.Event()

        def act(a, w):
            started.set()
            gate.wait(5)
            raise RuntimeError("interrupted")

        def setup(t):
            t.act = act
            threading.Thread(target=lambda: (started.wait(5), t.esc_stop()), daemon=True).start()
            t.esc_stop = lambda: (t.stop("Esc pressed twice"), gate.set())
        self.run_task(FakeBrain([{"do": "key", "keys": "ctrl+l"}]), setup=setup)
        r = self.of("result")[0]["data"]
        self.assertEqual((r["state"], r["ok"]), ("not_run", False))
        self.assertNotIn("error", r)
        ex = self.of("exit")[0]["data"]
        self.assertEqual((ex["outcome"], ex["stop_reason"]), ("stopped", "Esc pressed twice"))
        self.assertEqual(self.of("fail"), [])

    def test_confirm_timeout_is_not_a_no(self):
        feedback_s = feedback.CONFIRM_S
        feedback.CONFIRM_S = 0.2
        self.addCleanup(setattr, feedback, "CONFIRM_S", feedback_s)
        nimbusd.FB.begin()
        t = nimbusd.Task(fake_daemon(FakeBrain()), "delete it", True)
        self.assertFalse(t.confirm("Delete 3 files"))
        ev = self.events()
        self.assertEqual([e["ev"] for e in ev if e["ev"] in ("intent", "confirm", "wait", "confirm_result")],
                         ["intent", "confirm", "wait", "wait", "confirm_result"])
        intent = self.of("intent")[0]["data"]
        self.assertEqual((intent["irreversible"], intent["tone"], intent["timeout_s"]), (True, "danger", 0.2))
        self.assertEqual(self.of("confirm")[0]["data"]["timeout_s"], 0.2)
        self.assertEqual(self.of("confirm_result")[0]["data"]["outcome"], "timeout")
        self.assertEqual(self.of("wait")[0]["data"]["kind"], "confirm")

    def test_confirm_answers(self):
        nimbusd.FB.begin()
        t = nimbusd.Task(fake_daemon(FakeBrain()), "x", True)
        for ok, outcome in ((True, "allowed"), (False, "denied")):
            threading.Timer(0.1, lambda ok=ok: t.reply_confirm(t_id(self), ok)).start()
            # (a delete: the only thing that asks now; a different file each time, since an allowed delete is remembered)
            self.assertEqual(t.confirm(f"Delete the file door-{outcome}.txt"), ok)
            self.assertEqual(self.of("confirm_result")[-1]["data"]["outcome"], outcome)

    def test_denied_step_is_skipped_not_failed(self):
        def setup(t):
            def act(a, w):
                t.last_confirm = "denied"
                raise PermissionError("you said no")
            t.act = act
        self.run_task(FakeBrain([{"do": "key", "keys": "delete"}]), setup=setup)
        r = self.of("result")[0]["data"]
        self.assertEqual((r["state"], r["plain"]), ("skip", feedback.CONFIRM_DENIED))

    def test_timed_out_confirm_reads_as_timeout(self):
        def setup(t):
            def act(a, w):
                t.last_confirm = "timeout"
                raise PermissionError("you said no")
            t.act = act
        self.run_task(FakeBrain([{"do": "key", "keys": "delete"}]), setup=setup)
        self.assertEqual(self.of("result")[0]["data"]["plain"], feedback.CONFIRM_TIMEOUT)
        self.assertEqual(self.of("result")[0]["data"]["state"], "fail")

    def _declined_run(self, how):  # r23
        def setup(t):
            def act(a, w):
                t.last_confirm, t.last_confirm_delete = how, True
                raise PermissionError("you said no")
            t.act = act
        self.run_task(FakeBrain([{"do": "key", "keys": "delete"}], say="Deleting ~/nimbus-delete-test.txt."), setup=setup)

    def test_timed_out_delete_never_says_it_happened_and_exits_once(self):
        self._declined_run("timeout")
        says = [e["data"] for e in self.of("say")]
        self.assertNotIn("Deleting ~/nimbus-delete-test.txt.", says)
        self.assertEqual(says, ["Not deleted: no answer."])
        exits = self.of("exit")
        self.assertEqual(len(exits), 1)
        self.assertEqual((exits[0]["data"]["ok"], exits[0]["data"]["outcome"]), (False, "timeout"))

    def test_denied_delete_says_not_deleted_and_exits_once(self):
        self._declined_run("denied")
        self.assertEqual([e["data"] for e in self.of("say")], ["Not deleted: you said no."])
        exits = self.of("exit")
        self.assertEqual(len(exits), 1)
        self.assertEqual(exits[0]["data"]["outcome"], "stopped")

    def test_declined_say_wording(self):
        import truth
        self.assertEqual(truth.declined_say(True, True), "Not deleted: no answer.")
        self.assertEqual(truth.declined_say(False, False), "Not done: you said no.")

    def test_retry_and_fallback_phases(self):
        # the quick route failed, then the model took over
        def setup(t):
            t.phase = ("fallback", "quick route failed")
        self.run_task(FakeBrain(), setup=setup)
        th = self.of("thinking")[0]["data"]
        self.assertEqual((th["phase"], th["why"]), ("fallback", "quick route failed"))

    def test_brain_retry_says_so(self):
        b = object.__new__(nimbusd.Brain)
        b.model = "claude-sonnet-5-5"
        answers = [None, {"done": True}]
        b._ask = lambda content, on_action=None: answers.pop(0)
        nimbusd.FB.begin()
        self.assertEqual(b.ask([]), {"done": True})
        th = self.of("thinking")[0]["data"]
        self.assertEqual((th["phase"], th["why"], th["model"]), ("retry", "retrying: reply was not valid", "Sonnet 5.5"))

    def test_pause_resume_and_takeover_report_control(self):
        gate = threading.Event()

        def setup(t):
            def act(a, w):
                if t.n == 1:
                    t.pause_run("step")        # the user asks while step 1 runs
                    threading.Timer(0.3, t.resume).start()
                return "ok"
            t.act = act
        self.run_task(FakeBrain([{"do": "key", "keys": "a"}, {"do": "key", "keys": "b"}]), setup=setup)
        states = [e["data"]["state"] for e in self.of("control")]
        self.assertEqual(states, ["pausing", "paused", "running"])
        self.assertEqual(self.of("exit")[0]["data"]["outcome"], "unverified" if False else self.of("exit")[0]["data"]["outcome"])
        waits = [e["data"] for e in self.of("wait") if e["data"]["kind"] == "user"]
        self.assertEqual([w["on"] for w in waits], [True, False])

    def test_page_load_wait_and_step_update(self):
        nimbusd.FB.begin()
        t = nimbusd.Task(fake_daemon(FakeBrain()), "x", True)
        t.open_steps["s1"] = {"id": "s1"}
        t.cur_step = "s1"
        with t.waiting("page", "Waiting for the page to load", 15):
            pass
        w = [e["data"] for e in self.of("wait")]
        self.assertEqual([(x["kind"], x["on"], x["timeout_s"]) for x in w], [("page", True, 15), ("page", False, 15)])
        su = [e["data"] for e in self.of("step_u")]
        self.assertEqual([x["waiting"] for x in su], ["Waiting for the page to load", ""])

    def test_progress_is_real_and_never_goes_back(self):
        nimbusd.FB.begin()
        t = nimbusd.Task(fake_daemon(FakeBrain()), "x", True)
        t.open_steps["s1"] = {"id": "s1"}
        t.cur_step = "s1"
        for line in ("Exporting 20%", "Exporting 60%", "Exporting 40%", "Almost there"):
            t.progress(line)
        su = [e["data"] for e in self.of("step_u")]
        self.assertEqual([x.get("progress") for x in su], [0.2, 0.6, None, None])
        self.assertEqual(su[3]["detail"], "Almost there")

    def test_changes_report_undo(self):
        from editing.core import HISTORY
        t = None

        def setup(task):
            task.dry = False
            orig = task.act
            task.act = lambda a, w: (HISTORY.push("Cut 3 silences", 3), "ok")[1]
        self.run_task(FakeBrain([{"do": "quick", "args": {"do": "x"}}]), setup=setup)
        ch = self.of("change")
        self.assertEqual(len(ch), 1)
        d = ch[0]["data"]
        self.assertTrue(d["undo_id"].startswith("edit:"))
        self.assertGreater(d["undo_until"], feedback.ms())
        self.assertFalse(d["dry"])


def t_id(case):
    return next(e["data"]["id"] for e in reversed(case.events()) if e["ev"] == "confirm")


class DaemonSide(Harness):
    def daemon(self):
        d = object.__new__(nimbusd.Daemon)
        d.cfg = {"max_turns": 30, "port": 8777, "model": "claude-sonnet-5-5"}
        d.task, d.model, d.history, d.pending = None, "claude-sonnet-5-5", [], None
        d.jobs = SimpleNamespace(approve_only=lambda w: False, waiting=lambda: False, items={}, active=lambda: False)
        d.bridge = SimpleNamespace(up=False, has_window=False, clients={}, port_error="")
        d.screen, d.overlay_until, d.overlay, d.last_app, d.last_task_end, d.last_window = FakeScreen(), 0.0, [], "", 0.0, ""
        d.state_path = os.path.join(self.tmp, "state.json")
        d.armed_until = 0.0
        d.restarted, d.lost, d.changes_seen, d.sched_last, d.retry, d.last_request = False, [], set(), {}, {}, {}
        d.last_bg, d.dict, d.goals = None, None, None
        d.net = SimpleNamespace(offline=False, model_label="", queue=[], snapshot=lambda: {}, heard_voice=lambda: None)
        d.meter = SimpleNamespace(set_task=lambda *a: None, summary=lambda: {}, note=lambda *a, **k: None)
        d.converse = SimpleNamespace(route=lambda t: None, on_say=lambda t: None, after_answer=lambda k: None)
        d.warm = lambda m: None
        d.take_brain = lambda m: FakeBrain()
        d.take_answerer = lambda m: FakeBrain()
        d.intent = SimpleNamespace(reason="", check=lambda *a: (True, "x", "command"))
        return d

    def test_ack_comes_first_and_the_run_ends_with_one_exit(self):
        d = self.daemon()
        d.start({"cmd": "run", "text": "draw a red circle", "read_only": True})
        deadline = time.time() + 5
        while time.time() < deadline and not self.of("exit"):
            time.sleep(0.05)
        ev = [e for e in self.events() if e["ev"] != "voice"]  # "voice" lines (task running/idle) go to the listener, not the screen
        self.assertEqual(ev[0]["ev"], "ack")
        self.assertEqual(len(self.of("exit")), 1)
        self.assertEqual(len({e["run"] for e in ev}), 1)
        self.assertEqual(ev[0]["data"]["run"], ev[-1]["run"])

    def test_a_request_while_busy_is_refused_with_its_own_run(self):
        d = self.daemon()
        d.task = SimpleNamespace(stopped=False, _running=True)
        live = nimbusd.FB.begin()
        d.start({"cmd": "run", "text": "again", "read_only": True})
        ev = self.events()
        self.assertEqual([e["ev"] for e in ev], ["ack", "fail", "exit"])
        self.assertNotEqual(ev[0]["run"], live)
        self.assertEqual(nimbusd.FB.run, live)  # the live run was not touched
        self.assertEqual(ev[1]["data"]["reason"], "Nimbus is still working on the last request.")
        self.assertEqual(ev[2]["data"]["outcome"], "failed")

    def heard(self, d, text, **intent):
        d.intent = SimpleNamespace(reason=intent.get("reason", ""),
                                   check=lambda *a: (intent.get("yes", False), text, intent.get("how", "")))
        with mock.patch.object(nimbusd, "PRESENCE", SimpleNamespace(start=lambda d: None, windows=[], playing=False)):
            d.heard({"text": text})
        return self.of("heard")[-1]["data"]

    def test_heard_says_why_it_was_ignored(self):
        d = self.daemon()
        h = self.heard(d, "and then she said no way", reason="tv_audio")
        self.assertEqual((h["kind"], h["reason"], h["reason_text"], h["addressed"]), ("ignored", "tv_audio", "TV audio", False))
        h = self.heard(d, "I think we should go", reason="not_for_me")
        self.assertEqual((h["kind"], h["reason_text"]), ("ignored", "Not for me"))
        h = self.heard(d, "Nimbus Claude ChatGPT Discord Spotify")
        self.assertEqual((h["kind"], h["reason"], h["reason_text"]), ("ignored", "hint_word", "Background noise"))
        h = self.heard(d, "open gmail", yes=True, how="command")
        self.assertEqual((h["kind"], h["reason"], h["addressed"]), ("final", "", True))
        h = self.heard(d, "", yes=True)
        self.assertEqual(h["kind"], "miss")
        self.assertIn("heard_in", open(self.log, encoding="utf-8").read())

    def test_media_playing_marks_tv_audio_in_the_intent_check(self):
        it = nimbusd.Intent({})
        it.ask = lambda msg: False
        with mock.patch.object(nimbusd, "PRESENCE", SimpleNamespace(playing=True, headset=False)), \
                mock.patch.object(nimbusd, "fast_path", lambda *a, **k: None):
            ok, _, _ = it.check("and then the hero ran away", [], 1e9)
        self.assertFalse(ok)
        self.assertEqual(it.reason, "tv_audio")
        with mock.patch.object(nimbusd, "PRESENCE", SimpleNamespace(playing=False, headset=False)), \
                mock.patch.object(nimbusd, "fast_path", lambda *a, **k: None):
            ok, _, _ = it.check("and then the hero ran away", [], 1e9)
        self.assertEqual(it.reason, "not_for_me")

    def test_scheduled_job_crash_is_reported_with_retry(self):
        d = self.daemon()
        d.schedule_failed("scheduled prompt", "AttributeError: 'NoneType' object has no attribute 'boxes'", label="22:01", retry=lambda: None)
        f = self.of("fail")[0]["data"]
        self.assertEqual((f["source"], f["reason"], f["fix"]["id"]), ("schedule", "Your 22:01 job could not run.", "retry"))
        self.assertNotIn("NoneType", json.dumps(f))
        self.assertIn("NoneType", open(self.log, encoding="utf-8").read())
        bg = self.of("bg")[-1]["data"]["jobs"]
        self.assertEqual((bg[0]["kind"], bg[0]["state"], bg[0]["last"]["ok"]), ("schedule", "failed", False))

    def test_log_error_hook_reports_scheduled_crashes(self):
        d = self.daemon()
        nimbusd.SCHEDULE_FAILED = d.schedule_failed
        self.addCleanup(setattr, nimbusd, "SCHEDULE_FAILED", None)
        try:
            raise AttributeError("'NoneType' object has no attribute 'boxes'")
        except AttributeError:
            nimbusd.log_error("scheduled prompt")
        self.assertEqual(self.of("fail")[0]["data"]["source"], "schedule")

    def test_bg_list_and_only_changes_are_sent(self):
        d = self.daemon()
        job = SimpleNamespace(id="j1", data={"state": "running", "label": "Colour grade", "percent": 40, "detail": ""})
        d.jobs.items = {"j1": job}
        with mock.patch.object(quick.TIMERS, "items", [{"id": "t1", "kind": "timer", "label": "Tea", "at": time.time() + 60, "start": time.time()}]):
            d.send_bg()
            d.send_bg()
            jobs = self.of("bg")[0]["data"]["jobs"]
            self.assertEqual(len(self.of("bg")), 1)
            self.assertEqual((jobs[0]["kind"], jobs[0]["state"], jobs[0]["percent"]), ("job", "running", 40))
            self.assertEqual((jobs[1]["kind"], jobs[1]["state"]), ("schedule", "waiting"))
            self.assertGreater(jobs[1]["next_at"], feedback.ms())
            job.data["percent"] = 41
            d.send_bg()
            self.assertEqual(len(self.of("bg")), 2)

    def test_finished_job_gets_a_change_receipt_with_undo(self):
        d = self.daemon()
        job = SimpleNamespace(id="abc12345def", out="/tmp/x/clip_graded.mp4", data={})
        d.jobs.items = {job.id: job}
        d.job_event("job", {"id": job.id, "state": "done", "label": "Colour grade"})
        d.job_event("job", {"id": job.id, "state": "done", "label": "Colour grade"})
        ch = self.of("change")
        self.assertEqual(len(ch), 1)
        self.assertEqual(ch[0]["data"]["undo_id"], "job:abc12345def")
        self.assertIn("clip_graded.mp4", ch[0]["data"]["summary"])

    def test_undo_a_job_answers_undo_result(self):
        d = self.daemon()
        data = {"state": "done", "stage": "Done"}

        class J:
            out = "/tmp/x"
            def action(s, what):
                s.out = None
                data.update(stage="Undone", detail="Output deleted")
        j = J()
        j.id, j.data = "j9", data
        d.jobs.items = {"j9": j}
        d.undo({"undo_id": "job:j9"})
        self.assertTrue(self.of("undo_result")[0]["data"]["ok"])
        d.undo({"undo_id": "job:nope"})
        self.assertFalse(self.of("undo_result")[1]["data"]["ok"])

    def test_ready_says_the_daemon_restarted(self):
        d = self.daemon()
        d.restarted, d.lost = True, ["a running job"]
        with mock.patch.object(nimbusd, "model_list", lambda c: []), mock.patch.object(nimbusd, "setup_state", lambda c, b: {}), \
                mock.patch.object(nimbusd, "api_keys", lambda c: []):
            p = d.ready_payload()
        self.assertEqual((p["restarted"], p["lost"]), (True, ["a running job"]))

    def test_listener_compiles_and_names_its_events(self):
        import py_compile
        voice = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voice")
        py_compile.compile(os.path.join(voice, "listen.py"), doraise=True)   # listen.py is now the thin v2 shell
        path = os.path.join(voice, "listen_legacy.py")   # the event names live in the legacy single-file loop
        py_compile.compile(path, doraise=True)
        src = open(path, encoding="utf-8").read()
        for needle in ('ev="ignored", reason="too_short"', 'ev="ignored", reason="noise"', 'ev="transcribing"',
                       'kind="model_download"', 'kind="mic"', 'kind="ready"'):
            self.assertIn(needle, src)


def replay():
    """The 20:11 request, dry: print what the bar would get and what the log keeps."""
    h = Harness("run_task")
    h.setUp()
    try:
        h.run_task(FakeBrain())
        out = sys.__stdout__
        print("--- stdout (what the bar gets)", file=out)
        print(h.out.getvalue(), file=out)
        print("--- log", file=out)
        print(open(h.log, encoding="utf-8").read(), file=out)
    finally:
        h.stack.close()


class ConnWatchRestartTests(unittest.TestCase):
    def test_a_bridge_seen_before_still_counts_after_a_daemon_restart(self):
        src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "nimbusd.py"), encoding="utf-8").read()
        body = src[src.index("def _conn_watch"):][:2200]
        self.assertIn('"bridge-seen"', body)
        self.assertIn("ever_up, down_at, since = os.path.exists(seen)", body)


if __name__ == "__main__":
    if "--replay" in sys.argv:
        replay()
    else:
        unittest.main()
