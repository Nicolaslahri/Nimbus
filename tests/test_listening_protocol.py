import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import json
import os
import tempfile
import threading
import time
import unittest

from voice.listening import protocol as P
from voice.listening.core import Config, Reason, Verdict, make_decision
from voice.listening.testing import make_ctx, FakeClock


def sync_ctx(**kw):
    cfg = Config()
    cfg.test.sync = True
    return make_ctx(cfg, **kw)


def lines(out):
    return out.getvalue().splitlines()


def dec(verdict=Verdict.ACT, text="open youtube", p=0.9, t=1.0, codes=("cmd_like",), **kw):
    feats = kw.pop("feats", {"asr.dur": 1.84})
    return make_decision(1, verdict, p=p, text=text, route=kw.pop("route", "command"),
                         reasons=[Reason(c, "t") for c in codes], feats=feats, t=t, **kw)


class LegacyShapes(unittest.TestCase):
    def setUp(self):
        self.ctx = sync_ctx()
        self.out = io.StringIO()
        self.em = P.Emitter(self.ctx, self.out)

    def emit(self, **kw):
        self.out.seek(0)
        self.out.truncate()
        self.em.say(**kw)
        self.em.pump()
        return self.out.getvalue()

    def test_byte_for_byte(self):
        self.assertEqual(self.emit(ready=True), '{"ready": true}\n')
        self.assertEqual(self.emit(level=0.5), '{"level": 0.5}\n')
        self.assertEqual(self.emit(partial="hel"), '{"partial": "hel"}\n')
        self.assertEqual(self.emit(final="hello"), '{"final": "hello"}\n')
        self.assertEqual(self.emit(error="boom"), '{"error": "boom"}\n')
        self.assertEqual(self.emit(listening=True), '{"listening": true}\n')
        self.assertEqual(self.emit(speaking=False, level=0), '{"speaking": false, "level": 0}\n')
        self.assertEqual(self.emit(heard="hi", secs=1.8), '{"heard": "hi", "secs": 1.8}\n')
        self.assertEqual(self.emit(auto=False), '{"auto": false}\n')
        self.assertEqual(self.emit(status="x"), '{"status": "x"}\n')

    def test_unicode_not_escaped(self):
        self.assertEqual(self.emit(final="ठहरो"), '{"final": "ठहरो"}\n')

    def test_matches_old_say(self):
        kw = dict(heard="a b", secs=0.4)
        old = json.dumps(kw, ensure_ascii=False) + "\n"
        self.assertEqual(self.emit(**kw), old)

    def test_ascii_fallback_on_encode_error(self):
        class Narrow(io.StringIO):
            def write(self, s):
                if any(ord(c) > 127 for c in s):
                    raise UnicodeEncodeError("ascii", s, 0, 1, "no")
                return super().write(s)
        out = Narrow()
        em = P.Emitter(self.ctx, out)
        em.say(final="ठ")
        em.pump()
        self.assertEqual(json.loads(out.getvalue())["final"], "ठ")


class Coalescing(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.ctx = sync_ctx(clock=self.clock)
        self.out = io.StringIO()
        self.em = P.Emitter(self.ctx, self.out)

    def test_pending_level_keeps_latest(self):
        for v in (0.1, 0.2, 0.3):
            self.em.say(level=v)
        self.em.pump()
        self.assertEqual(lines(self.out), ['{"level": 0.3}'])

    def test_level_rate_limited_after_write(self):
        self.em.say(level=0.1)
        self.em.pump()
        self.em.say(level=0.2)              # <50 ms since the last one: dropped
        self.em.pump()
        self.clock.advance(0.06)
        self.em.say(level=0.3)
        self.em.pump()
        self.assertEqual(lines(self.out), ['{"level": 0.1}', '{"level": 0.3}'])

    def test_zero_level_never_rate_dropped(self):
        self.em.say(level=0.7)
        self.em.pump()
        self.em.say(level=0)
        self.em.pump()
        self.assertEqual(lines(self.out)[-1], '{"level": 0}')

    def test_partial_keeps_latest(self):
        for t in ("a", "a b", "a b c"):
            self.em.say(partial=t)
        self.em.pump()
        self.assertEqual(lines(self.out), ['{"partial": "a b c"}'])

    def test_droppable_dropped_first_never_final(self):
        for i in range(3000):
            self.em.say(status=f"s{i}")
            if i % 3 == 0:
                self.em.say(final=f"f{i}")
        self.em.pump()
        got = [json.loads(l) for l in lines(self.out)]
        finals = [g["final"] for g in got if "final" in g]
        self.assertEqual(finals, [f"f{i}" for i in range(0, 3000, 3)])
        self.assertLess(self.em.stats()["max_depth"], 2100)
        self.assertGreater(self.em.stats()["dropped"] + self.em.stats()["evicted"], 0)

    def test_critical_grows_past_hard_cap(self):
        for i in range(2600):
            self.em.say(heard=f"h{i}", secs=1)
        self.em.pump()
        self.assertEqual(len(lines(self.out)), 2600)


class BlockedPipe(unittest.TestCase):
    def test_blocked_stdout_does_not_block_producers(self):
        release = threading.Event()
        entered = threading.Event()
        written = []

        class Pipe:
            def write(self, s):
                entered.set()
                release.wait(10)
                written.append(s)

            def flush(self):
                pass

        ctx = make_ctx()
        em = P.Emitter(ctx, Pipe())
        em.start()
        em.say(heard="first", secs=1)
        self.assertTrue(entered.wait(2))          # writer is now stuck inside write
        t0 = time.monotonic()
        for i in range(20000):
            em.say(level=i / 20000)
            em.say(partial=f"p{i}")
            if i % 100 == 0:
                em.say(final=f"f{i}")
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertLessEqual(em.depth(), 2048)
        self.assertGreater(em.stuck_s(), 0.0)
        release.set()
        self.assertTrue(em.flush(5))
        out = [json.loads(w) for w in written]
        self.assertEqual(out[0]["heard"], "first")
        self.assertEqual(sum(1 for o in out if "final" in o), 200)
        self.assertLess(len(out), 400)            # levels/partials were coalesced
        em.stop()

    def test_broken_pipe_does_not_crash(self):
        class Dead:
            def write(self, s):
                raise BrokenPipeError()

            def flush(self):
                pass

        em = P.Emitter(sync_ctx(), Dead())
        em.say(heard="x", secs=1)
        em.say(level=0.1)
        em.pump()
        st = em.stats()
        self.assertGreaterEqual(st["write_errors"], 2)
        self.assertEqual(st["written"], 0)
        self.assertEqual(em.depth(), 0)           # retries are bounded

    def test_injected_write_fault_retries_critical(self):
        ctx = sync_ctx()
        out = io.StringIO()
        em = P.Emitter(ctx, out)
        ctx.fault.arm("protocol.write", "raise", n=1)
        em.say(heard="keep", secs=1)
        em.pump()
        self.assertEqual(json.loads(out.getvalue())["heard"], "keep")
        self.assertEqual(em.stats()["retried"], 1)

    def test_injected_write_fault_loses_only_droppable(self):
        ctx = sync_ctx()
        out = io.StringIO()
        em = P.Emitter(ctx, out)
        ctx.fault.arm("protocol.write", "raise", n=1)
        em.say(level=0.5)
        em.pump()
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(em.stats()["lost"], 1)

    def test_writer_thread_end_to_end(self):
        out = io.StringIO()
        em = P.Emitter(make_ctx(), out)
        em.say(ready=True)
        self.assertTrue(em.flush(3))
        self.assertEqual(out.getvalue(), '{"ready": true}\n')
        em.stop()


class Reader(unittest.TestCase):
    def make(self, text="", sync=True):
        ctx = sync_ctx() if sync else make_ctx()
        r = P.StdinReader(ctx, io.StringIO(text), handler_budget_s=0.05)
        calls = []
        for n in P.LEGACY_CMDS:
            r.on(n, lambda n=n: calls.append(n))
        return ctx, r, calls

    def topics(self, ctx):
        got = []
        ctx.bus.subscribe("*", lambda p: got.append(dict(p)))
        return got

    def test_legacy_commands(self):
        ctx, r, calls = self.make()
        for l in ("start", "stop", "cancel", "auto on", "auto off", "quit"):
            r.handle_line(l + "\n")
        self.assertEqual(calls, ["start", "stop", "cancel", "auto_on", "auto_off", "quit"])
        self.assertTrue(r.quit_event.is_set())

    def test_eof_is_quit(self):
        ctx, r, calls = self.make("start\n", sync=False)
        r.start()
        r.join(3)
        self.assertFalse(r.is_alive())
        deadline = time.monotonic() + 2
        while "quit" not in calls and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(calls.count("quit"), 1)
        self.assertIn("start", calls)

    def test_quit_once_after_explicit_quit_then_eof(self):
        ctx, r, calls = self.make("quit\n", sync=False)
        r.start()
        r.join(3)
        time.sleep(0.05)
        self.assertEqual(calls.count("quit"), 1)

    def test_new_plain_commands_to_bus(self):
        ctx, r, calls = self.make()
        got = self.topics(ctx)
        for l in ("tts_start Hello there, sir", "tts_end", "task running", "task idle",
                  "mute 30", "mute", "unmute", "why", "why 3", "feedback ignored",
                  "feedback wrong"):
            self.assertIsNotNone(r.handle_line(l), l)
        ctx.bus.drain()
        by = [(g["_topic"], {k: v for k, v in g.items() if k != "_topic"}) for g in got]
        self.assertEqual(by, [
            ("tts.start", {"text": "Hello there, sir"}),
            ("tts.end", {}),
            ("task.state", {"running": True, "state": "running"}),
            ("task.state", {"running": False, "state": "idle"}),
            ("mute", {"secs": 30.0}),
            ("mute", {"secs": 0.0}),
            ("mute", {"secs": 0.0, "unmute": True}),
            ("why", {"n": 1}),
            ("why", {"n": 3}),
            ("feedback", {"kind": "ignored"}),
            ("feedback", {"kind": "wrong"}),
        ])
        self.assertEqual(r.unknown, 0)

    def test_json_forms(self):
        ctx, r, calls = self.make()
        got = self.topics(ctx)
        for o in ({"cmd": "start"}, {"cmd": "auto", "on": True}, {"cmd": "auto", "on": False},
                  {"cmd": "tts_start", "text": "yo"}, {"cmd": "task", "state": "running"},
                  {"cmd": "mute", "secs": 5}, {"cmd": "why", "n": 2},
                  {"cmd": "feedback", "kind": "wrong"}, {"cmd": "tts_end"}):
            self.assertIsNotNone(r.handle_line(json.dumps(o)), o)
        ctx.bus.drain()
        self.assertEqual(calls, ["start", "auto_on", "auto_off"])
        self.assertEqual([g["_topic"] for g in got],
                         ["tts.start", "task.state", "mute", "why", "feedback", "tts.end"])
        self.assertEqual(got[2]["secs"], 5.0)

    def test_unknown_lines_counted_never_crash(self):
        ctx, r, calls = self.make()
        for l in ("", "   ", "banana", "mute abc", "mute -3", "task maybe", "why x",
                  "feedback great", "{bad json", "[1,2]", '{"cmd": "nope"}', "start now",
                  "\x00\xff", '{"cmd": "mute", "secs": "x"}'):
            r.handle_line(l)
        self.assertEqual(calls, [])
        self.assertEqual(r.unknown, 11 + 1)       # blank lines are not counted
        self.assertEqual(len(r.unknown_samples), 5)

    def test_reader_survives_handler_exception(self):
        ctx, r, calls = self.make()
        r.on("start", lambda: 1 / 0)
        r.handle_line("start")
        r.handle_line("stop")
        self.assertIn("stop", calls)
        self.assertEqual(r.counts["handler_errors"], 1)

    def test_hung_handler_does_not_block_cancel(self):
        ctx, r, calls = self.make(sync=False)
        gate = threading.Event()
        r._handlers["start"] = [lambda: gate.wait(5)]
        r.handle_line("start")
        time.sleep(0.15)                          # past the 50 ms budget
        r.handle_line("cancel")
        deadline = time.monotonic() + 2
        while "cancel" not in calls and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIn("cancel", calls)
        self.assertGreaterEqual(r.counts["abandoned"], 1)
        gate.set()

    def test_reader_loop_survives_bad_stream_lines(self):
        ctx, r, calls = self.make("???\n\nstart\nmute zz\nstop\n", sync=False)
        r.start()
        r.join(3)
        deadline = time.monotonic() + 2
        while "quit" not in calls and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(calls[:2], ["start", "stop"])
        self.assertEqual(r.unknown, 2)
        self.assertEqual(calls[-1], "quit")


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(2.0)
        self.ctx = sync_ctx(clock=self.clock)
        self.out = io.StringIO()
        self.em = P.Emitter(self.ctx, self.out)
        self.tmp = tempfile.mkdtemp()
        self.vpath = os.path.join(self.tmp, "nimbus-voice.log")
        self.disp = P.Dispatcher(self.ctx, self.em, voice_log=P.VoiceLog(self.vpath))

    def sent(self):
        self.em.pump()
        return [json.loads(l) for l in lines(self.out)]

    def vlog(self):
        if not os.path.exists(self.vpath):
            return ""
        with open(self.vpath, encoding="utf-8") as f:
            return f.read()

    def test_act_shape(self):
        self.assertEqual(self.disp.submit(dec()), "emitted")
        self.em.pump()
        line = lines(self.out)[0]
        self.assertEqual(line, '{"heard": "open youtube", "secs": 1.8, "p": 0.9, '
                               '"verdict": "act", "why": ["cmd_like"], "pre": true, '
                               '"route": "command", "barge": false}')
        self.assertIn("heard 1.8 s: 'open youtube'", self.vlog())

    def test_pre_false_below_act_threshold(self):
        self.disp.submit(dec(p=0.6))
        self.assertFalse(self.sent()[0]["pre"])

    def test_ask_is_maybe(self):
        self.disp.submit(dec(Verdict.ASK, p=0.5))
        o = self.sent()[0]
        self.assertTrue(o["maybe"])
        self.assertEqual(o["verdict"], "ask")
        self.assertFalse(o["pre"])

    def test_interrupt_and_wake_only(self):
        self.disp.submit(dec(Verdict.INTERRUPT, text="stop", route="barge", codes=("barge_word",)))
        self.disp.submit(dec(Verdict.WAKE_ONLY, text="nimbus", route="wake", codes=("wake_hit",)))
        a, b = self.sent()
        self.assertTrue(a["barge"])
        self.assertEqual(b["verdict"], "wake_only")
        self.assertFalse(b["barge"])
        self.assertNotIn("maybe", b)

    def test_ignore_emits_nothing_but_logs(self):
        r = self.disp.submit(dec(Verdict.IGNORE, text="thank you for watching", p=0.1,
                                 codes=("hallucination",)))
        self.assertEqual(r, "ignored")
        self.assertEqual(self.sent(), [])
        self.assertIn("dropped: 'thank you for watching'", self.vlog())

    def test_emit_ignored_flag(self):
        self.ctx.cfg.log.emit_ignored = True
        self.disp.submit(dec(Verdict.IGNORE, text="tv", codes=("media_mode", "play_corr")))
        self.assertEqual(self.sent(), [{"ignored": "tv", "why": ["media_mode", "play_corr"]}])

    def test_stale_dropped(self):
        self.clock.advance(7.0)                   # now 9.0, decision made at t=1.0 -> 8 s old
        self.assertEqual(self.disp.submit(dec(t=1.0)), "stale")
        self.assertEqual(self.sent(), [])
        logged = self.ctx.log.items[-1]
        self.assertIn("stale", logged.codes())
        self.assertEqual(logged.verdict, Verdict.IGNORE)
        self.assertIn("stale", self.vlog())

    def test_stale_boundary_and_unknown_t(self):
        self.clock.advance(6.5)                   # now 8.5
        self.assertEqual(self.disp.submit(dec(t=2.6)), "emitted")     # 5.9 s old
        self.assertEqual(self.disp.submit(dec(t=2.4)), "stale")       # 6.1 s old
        self.assertEqual(self.disp.submit(dec(t=0.0)), "emitted")     # unknown time
        self.assertEqual(len(self.sent()), 2)

    def test_stale_applies_to_interrupt_too(self):
        self.clock.advance(20)
        self.assertEqual(self.disp.submit(dec(Verdict.INTERRUPT, t=1.0)), "stale")

    def run_task(self, running=True):
        self.ctx.bus.publish("task.state", {"running": running})
        self.ctx.bus.drain()

    def test_task_guard_downgrades_low_p_act(self):
        self.run_task()
        self.assertEqual(self.disp.submit(dec(p=0.75)), "downgraded")
        o = self.sent()[0]
        self.assertEqual(o["verdict"], "ask")
        self.assertTrue(o["maybe"])
        self.assertFalse(o["pre"])
        self.assertIn("low_conf", self.ctx.log.items[-1].codes())

    def test_task_guard_exemptions(self):
        self.run_task()
        self.assertEqual(self.disp.submit(dec(p=0.9)), "emitted")                     # confident
        self.assertEqual(self.disp.submit(dec(p=0.72, feats={"wake.text": 1.0})), "emitted")
        self.assertEqual(self.disp.submit(dec(p=0.72, codes=("wake_text",))), "emitted")
        self.assertEqual(self.disp.submit(dec(Verdict.INTERRUPT, p=0.5)), "emitted")
        self.assertEqual(self.disp.submit(dec(Verdict.ASK, p=0.5)), "emitted")
        self.assertEqual([o["verdict"] for o in self.sent()],
                         ["act", "act", "act", "interrupt", "ask"])

    def test_task_guard_off_when_idle(self):
        self.run_task(True)
        self.run_task(False)
        self.assertEqual(self.disp.submit(dec(p=0.75)), "emitted")

    def test_task_state_string_form(self):
        self.ctx.bus.publish("task.state", {"state": "running"})
        self.ctx.bus.drain()
        self.assertTrue(self.disp.task_running)

    def test_never_drops_heard(self):
        for i in range(3000):
            self.em.say(level=0.1)
            self.disp.submit(dec(text=f"cmd {i}"))
        self.em.pump()
        self.assertEqual(sum(1 for l in lines(self.out) if '"heard"' in l), 3000)

    def test_why_query(self):
        self.disp.submit(dec(Verdict.IGNORE, text="uh huh", p=0.2, codes=("too_short",)))
        self.ctx.log.emit(dec(Verdict.IGNORE, text="uh huh", p=0.2, codes=("too_short",)))
        self.ctx.bus.publish("why", {"n": 1})
        self.ctx.bus.drain()
        st = [o for o in self.sent() if "status" in o]
        self.assertEqual(st[0]["status"], 'Ignored "uh huh" (too_short; p=0.20)')
        self.ctx.bus.publish("why", {"n": 5})
        self.ctx.bus.drain()
        self.assertEqual(self.sent()[-1]["status"], "Nothing ignored recently")

    def test_voice_log_rotates_at_cap(self):
        vl = P.VoiceLog(self.vpath, max_bytes=300)
        for i in range(40):
            vl.write(f"heard 1.0 s: 'line number {i}'")
        self.assertTrue(os.path.exists(self.vpath + ".1"))
        self.assertLess(os.path.getsize(self.vpath), 600)

    def test_voice_log_failure_is_silent(self):
        # a path whose parent is a regular file can never be created, on any OS (was /proc/..., which on Windows made a C:\proc folder)
        with tempfile.TemporaryDirectory() as d:
            blocker = os.path.join(d, "file")
            open(blocker, "w").close()
            self._voice_log_failure(os.path.join(blocker, "x", "y.log"))

    def _voice_log_failure(self, path):
        vl = P.VoiceLog(path)
        vl.write("x")
        self.assertEqual(vl.errors, 1)

    def test_close_unsubscribes(self):
        self.disp.close()
        self.ctx.bus.publish("task.state", {"running": True})
        self.ctx.bus.drain()
        self.assertFalse(self.disp.task_running)


class StageTests(unittest.TestCase):
    def test_registered_and_healthy(self):
        from voice.listening.core import build
        ctx = sync_ctx()
        st = build("protocol", ctx)
        st._out = io.StringIO()
        st.start(ctx)
        st.emitter._out = st._out
        self.assertTrue(st.health().ok)
        st.emitter.say(ready=True)
        st.stop()


class ParseTests(unittest.TestCase):
    def test_parse_line(self):
        self.assertEqual(P.parse_line("AUTO ON"), ("auto_on", {}))
        self.assertEqual(P.parse_line("  quit \r\n"), ("quit", {}))
        self.assertIsNone(P.parse_line("mute nan"))
        self.assertIsNone(P.parse_line("mute inf"))

    def test_classify(self):
        self.assertEqual(P.classify({"speaking": False, "level": 0}), "state")
        self.assertEqual(P.classify({"heard": "x", "secs": 1}), "critical")
        self.assertEqual(P.classify({"level": 1}), "level")


if __name__ == "__main__":
    unittest.main()
