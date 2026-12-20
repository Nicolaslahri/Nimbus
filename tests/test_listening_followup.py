import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import threading
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening import followup as F
from voice.listening.core import Event, Mode, Phase, Verdict


def make(**kw):
    clk = C.FakeClock(100.0)
    ctx = T.make_ctx(clock=clk)
    pm = C.PhaseMachine(clk, ctx.cfg, ctx.bus)
    pm.fire(Event.boot_ok)
    fu = F.Followup(ctx, pm)
    fu.start(ctx)
    ctx.bus.drain()
    return clk, ctx, pm, fu


def pump(clk, ctx, pm, secs, step=0.5):
    t = 0.0
    while t < secs - 1e-9:
        clk.advance(step)
        pm.check_deadlines()
        ctx.bus.drain()
        t += step


def reply(clk, ctx, text="Done."):
    ctx.bus.publish("tts.start", {"text": text})
    ctx.bus.drain()
    clk.advance(1.0)
    ctx.bus.publish("tts.end", {})
    ctx.bus.drain()


def dec(verdict, route="followup", text="x"):
    return C.make_decision(1, verdict, route=route, text=text)


def ev_at(fu, clk, text, *, mode=Mode.ACTIVE, dt=0.0):
    t0 = clk.now() + dt
    return T.make_evidence(T.make_utterance(1, t0=t0, secs=1.0), text, mode=mode)


class Helpers(unittest.TestCase):
    def test_question_detection(self):
        for s in ("Which one do you want?", "Kaun sa wala?", "Shall I send it", "Ready?"):
            self.assertTrue(F.looks_like_question(s), s)
        for s in ("Done.", "Playing music", ""):
            self.assertFalse(F.looks_like_question(s), s)

    def test_short_answer(self):
        for s in ("yes", "haan kar do", "the second one", "no thanks"[:2], "3", "pehla wala"):
            self.assertTrue(F.is_short_answer(s), s)
        for s in ("Yeah, he does", "she said yes", "tell me about the weather in paris today ok",
                  "what time is it", ""):
            self.assertFalse(F.is_short_answer(s), s)

    def test_window_length_formula(self):
        cfg = C.FollowCfg()
        wl = lambda **k: F.window_length(cfg, **dict(dict(pending_q=False, last_two_acted=False,
                                                          ignore_streak=0), **k))
        self.assertEqual(wl(), 8.0)
        self.assertEqual(wl(pending_q=True), 11.0)
        self.assertEqual(wl(pending_q=True, last_two_acted=True), 12.0)
        self.assertEqual(wl(last_two_acted=True), 10.0)
        self.assertEqual(wl(ignore_streak=1), 6.0)
        self.assertEqual(wl(ignore_streak=2), 5.0)
        self.assertEqual(wl(ignore_streak=9), 5.0)


class Timing(unittest.TestCase):
    def test_tts_end_opens_and_core_expires(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        self.assertIs(pm.phase, Phase.FOLLOWUP)
        self.assertAlmostEqual(pm.remaining(), 8.0, places=3)
        self.assertTrue(fu.conv_state().followup_open)
        pump(clk, ctx, pm, 7.5)
        self.assertIs(pm.phase, Phase.FOLLOWUP)
        pump(clk, ctx, pm, 1.0)
        self.assertIs(pm.phase, Phase.IDLE)
        self.assertFalse(fu.conv_state().followup_open)
        self.assertEqual(fu.snapshot()["closed_reason"], "expired")

    def test_task_done_opens(self):
        clk, ctx, pm, fu = make()
        ctx.bus.publish("task.state", {"running": True})
        ctx.bus.drain()
        self.assertTrue(fu.conv_state().task_running)
        self.assertIs(pm.phase, Phase.IDLE)
        ctx.bus.publish("task.state", {"running": False})
        ctx.bus.drain()
        self.assertIs(pm.phase, Phase.FOLLOWUP)

    def test_task_done_while_speaking_waits_for_tts_end(self):
        clk, ctx, pm, fu = make()
        ctx.bus.publish("tts.start", {"text": "ok"})
        ctx.bus.publish("task.state", {"running": False})
        ctx.bus.drain()
        self.assertIs(pm.phase, Phase.IDLE)
        ctx.bus.publish("tts.end", {})
        ctx.bus.drain()
        self.assertIs(pm.phase, Phase.FOLLOWUP)

    def test_wake_only_arms_10s(self):
        clk, ctx, pm, fu = make()
        fu.note_decision(dec(Verdict.WAKE_ONLY, "wake"))
        self.assertIs(pm.phase, Phase.FOLLOWUP)
        self.assertAlmostEqual(pm.remaining(), 10.0, places=3)

    def test_tts_start_closes_open_window(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        ctx.bus.publish("tts.start", {"text": "more"})
        ctx.bus.drain()
        self.assertIs(pm.phase, Phase.IDLE)
        self.assertFalse(fu.snapshot()["open"])

    def test_no_pm_tick_backstop(self):
        clk = C.FakeClock(0.0)
        ctx = T.make_ctx(clock=clk)
        fu = F.Followup(ctx)
        fu.start(ctx)
        ctx.bus.publish("tts.end", {})
        ctx.bus.drain()
        self.assertTrue(fu.snapshot()["open"])
        clk.advance(8.5)
        fu.tick()
        self.assertTrue(fu.snapshot()["open"])   # grace
        clk.advance(1.0)
        fu.tick()
        self.assertFalse(fu.snapshot()["open"])


class Adaptive(unittest.TestCase):
    def test_question_extends(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx, "Which file do you want?")
        self.assertAlmostEqual(pm.remaining(), 11.0, places=3)
        self.assertTrue(fu.conv_state().pending_q)

    def test_two_acts_extend_and_restart(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        pump(clk, ctx, pm, 3.0)
        fu.note_decision(dec(Verdict.ACT))          # window restarts, fresh base
        self.assertIs(pm.phase, Phase.FOLLOWUP)
        self.assertAlmostEqual(pm.remaining(), 8.0, places=3)
        pump(clk, ctx, pm, 2.0)
        fu.note_decision(dec(Verdict.ACT))          # last two acted -> +2
        self.assertAlmostEqual(pm.remaining(), 10.0, places=3)

    def test_ignore_shrinks_then_hard_closes(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        fu.note_decision(dec(Verdict.IGNORE))
        self.assertAlmostEqual(pm.remaining(), 6.0, places=3)
        self.assertEqual(fu.conv_state().ignore_streak, 1)
        fu.note_decision(dec(Verdict.IGNORE))
        self.assertAlmostEqual(pm.remaining(), 5.0, places=3)
        fu.note_decision(dec(Verdict.IGNORE))
        self.assertIs(pm.phase, Phase.IDLE)
        self.assertEqual(fu.snapshot()["closed_reason"], "ignore_streak")
        self.assertFalse(fu.conv_state().followup_open)

    def test_ignore_with_elapsed_time_counts_from_open(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        pump(clk, ctx, pm, 5.5)
        fu.note_decision(dec(Verdict.IGNORE))      # len 6, 5.5 elapsed -> 0.5 left
        self.assertLessEqual(pm.remaining(), 0.55)
        pump(clk, ctx, pm, 1.0)
        self.assertIs(pm.phase, Phase.IDLE)

    def test_act_resets_streak(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        fu.note_decision(dec(Verdict.IGNORE))
        fu.note_decision(dec(Verdict.ACT))
        self.assertEqual(fu.conv_state().ignore_streak, 0)
        fu.note_decision(dec(Verdict.IGNORE))
        self.assertTrue(fu.snapshot()["open"])

    def test_ignore_outside_window_is_noop(self):
        clk, ctx, pm, fu = make()
        fu.note_decision(dec(Verdict.IGNORE, "none"))
        self.assertEqual(fu.conv_state().ignore_streak, 0)


class SpeechInside(unittest.TestCase):
    def test_window_survives_speech_and_rearms(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        pump(clk, ctx, pm, 2.0)
        pm.fire(Event.speech_start)
        pump(clk, ctx, pm, 1.0)
        pm.fire(Event.speech_end)
        ctx.bus.drain()
        self.assertIs(pm.phase, Phase.FOLLOWUP)
        self.assertAlmostEqual(pm.remaining(), 5.0, places=1)
        self.assertTrue(fu.snapshot()["open"])

    def test_speech_past_deadline_closes_instead_of_rearming(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        pm.fire(Event.speech_start)
        clk.advance(9.0)
        pm.fire(Event.speech_end)
        ctx.bus.drain()
        self.assertIs(pm.phase, Phase.IDLE)
        self.assertFalse(fu.snapshot()["open"])

    def test_open_during_speech_is_deferred(self):
        clk, ctx, pm, fu = make()
        pm.fire(Event.speech_start)
        reply(clk, ctx)
        self.assertIs(pm.phase, Phase.SPEECH)
        pm.fire(Event.speech_end)
        ctx.bus.drain()
        self.assertIs(pm.phase, Phase.FOLLOWUP)


class Closing(unittest.TestCase):
    def test_call_mode_closes_and_blocks(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        ctx.bus.publish("mode.changed", {"mode": "call"})
        ctx.bus.drain()
        self.assertIs(pm.phase, Phase.IDLE)
        self.assertFalse(fu.snapshot()["open"])
        reply(clk, ctx)
        self.assertIs(pm.phase, Phase.IDLE)
        ctx.bus.publish("mode.changed", {"mode": "active"})
        ctx.bus.drain()
        reply(clk, ctx)
        self.assertIs(pm.phase, Phase.FOLLOWUP)

    def test_mute_closes_and_unmute(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        ctx.bus.publish("mute", {"secs": 30})
        ctx.bus.drain()
        self.assertFalse(fu.snapshot()["open"])
        reply(clk, ctx)
        self.assertFalse(fu.snapshot()["open"])
        clk.advance(31)
        reply(clk, ctx)
        self.assertTrue(fu.snapshot()["open"])

    def test_suspend_phase_closes(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        pm.fire(Event.suspend, "call")
        ctx.bus.drain()
        self.assertFalse(fu.snapshot()["open"])

    def test_forced_idle_closes(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        pm.force_idle()
        ctx.bus.drain()
        self.assertFalse(fu.snapshot()["open"])

    def test_interrupt_closes(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        fu.note_decision(dec(Verdict.INTERRUPT, "barge"))
        self.assertFalse(fu.snapshot()["open"])
        self.assertIs(pm.phase, Phase.IDLE)

    def test_reset_never_wedges(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        fu.reset()
        self.assertIs(pm.phase, Phase.IDLE)
        self.assertFalse(fu.conv_state().followup_open)


class Features(unittest.TestCase):
    def test_open_features_and_reason(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx, "Opened it.")
        clk.advance(2.0)
        ev = ev_at(fu, clk, "now close it")
        fs = fu.compute(ev)
        self.assertEqual(fs.values["conv.followup_open"], 1.0)
        self.assertAlmostEqual(fs.values["conv.since_reply_s"], 2.0, places=2)
        self.assertEqual(fs.values["conv.pending_q"], 0.0)
        self.assertEqual([r.code for r in fs.reasons], ["followup_open"])
        self.assertIsNone(fs.hard)
        self.assertTrue(ev.conv.followup_open)
        self.assertEqual(ev.conv.last_reply, "Opened it.")
        self.assertTrue(set(fs.values) <= C.FEATURE_SET)

    def test_closed_state_features(self):
        clk, ctx, pm, fu = make()
        fs = fu.compute(ev_at(fu, clk, "hello there"))
        self.assertEqual(fs.values["conv.followup_open"], 0.0)
        self.assertGreaterEqual(fs.values["conv.since_reply_s"], 1e8)
        self.assertEqual(fs.reasons, ())

    def test_expired_reason_and_decode_race(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        t_start = clk.now() + 7.5            # utterance began 0.5 s before expiry
        pump(clk, ctx, pm, 9.0)
        ev = T.make_evidence(T.make_utterance(1, t0=t_start, secs=1.0), "play it")
        fs = fu.compute(ev)
        self.assertEqual(fs.values["conv.followup_open"], 1.0)  # started inside, decoded late
        late = T.make_evidence(T.make_utterance(2, t0=clk.now() + 1.0, secs=1.0), "play it")
        fs2 = fu.compute(late)
        self.assertEqual(fs2.values["conv.followup_open"], 0.0)
        self.assertEqual([r.code for r in fs2.reasons], ["followup_expired"])

    def test_pending_answer_mode(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx, "Which one, the first or the second?")
        for text, want in (("the second one", 1.0), ("haan", 1.0), ("Yeah, he does", 0.0),
                           ("what is the weather like in london tomorrow", 0.0)):
            fs = fu.compute(ev_at(fu, clk, text))
            self.assertEqual(fs.values["conv.pending_q"], want, text)
            self.assertEqual(fs.values["conv.followup_open"], 1.0)

    def test_no_pending_answer_without_question(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx, "Done.")
        fs = fu.compute(ev_at(fu, clk, "yes"))
        self.assertEqual(fs.values["conv.pending_q"], 0.0)

    def test_call_mode_utterance_not_open(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx)
        fs = fu.compute(ev_at(fu, clk, "hello", mode=Mode.CALL))
        self.assertEqual(fs.values["conv.followup_open"], 0.0)

    def test_last_text_flows_to_conv(self):
        clk, ctx, pm, fu = make()
        fu.note_decision(dec(Verdict.ACT, "command", "open youtube"))
        reply(clk, ctx, "Opened.")
        ev = ev_at(fu, clk, "and then search cats")
        fu.compute(ev)
        self.assertEqual(ev.conv.last_text, "open youtube")


class Integration(unittest.TestCase):
    def test_registry_and_health(self):
        ctx = T.make_ctx()
        st = C.build("followup", ctx)
        st.start(ctx)
        self.assertIsInstance(st, F.Followup)
        self.assertTrue(st.health().ok)
        st.stop()
        self.assertFalse(st.health().ok)

    def test_bad_payloads_do_not_raise(self):
        clk, ctx, pm, fu = make()
        for topic, p in (("tts.start", {"text": None}), ("task.state", {}), ("mode.changed", {}),
                         ("mute", {}), ("phase.changed", {})):
            ctx.bus.publish(topic, p)
        ctx.bus.drain()
        self.assertEqual(ctx.bus.stats().get("errors", 0) if isinstance(ctx.bus.stats(), dict) else 0, 0)

    def test_stop_unsubscribes(self):
        clk, ctx, pm, fu = make()
        fu.stop()
        ctx.bus.publish("tts.end", {})
        ctx.bus.drain()
        self.assertIs(pm.phase, Phase.IDLE)

    def test_threaded_bus_end_to_end(self):
        ctx = T.make_ctx(clock=C.RealClock())
        pm = C.PhaseMachine(ctx.clock, ctx.cfg, ctx.bus)
        pm.fire(Event.boot_ok)
        fu = F.Followup(ctx, pm)
        fu.start(ctx)
        ctx.bus.start()
        try:
            ctx.bus.publish("tts.end", {})
            for _ in range(200):
                if pm.phase is Phase.FOLLOWUP:
                    break
                threading.Event().wait(0.01)
            self.assertIs(pm.phase, Phase.FOLLOWUP)
        finally:
            ctx.bus.stop()


class ThreadSafety(unittest.TestCase):
    def test_hammer(self):
        clk, ctx, pm, fu = make()
        errors = []
        stop = threading.Event()

        def worker(i):
            try:
                n = 0
                while not stop.is_set() and n < 300:
                    n += 1
                    k = (i + n) % 6
                    if k == 0:
                        fu.note_decision(dec(Verdict.ACT))
                    elif k == 1:
                        fu.note_decision(dec(Verdict.IGNORE))
                    elif k == 2:
                        fu.compute(ev_at(fu, clk, "yes please"))
                    elif k == 3:
                        fu.open_window("reply")
                    elif k == 4:
                        fu.conv_state(); fu.snapshot()
                    else:
                        fu.tick()
            except Exception as e:      # pragma: no cover
                errors.append(repr(e))

        ts = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(6)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(20)
        stop.set()
        self.assertFalse(errors, errors)
        self.assertFalse(any(t.is_alive() for t in ts))
        # whatever happened, the supervisor path returns to idle
        pm.force_idle()
        fu.reset()
        self.assertFalse(fu.snapshot()["open"])


if __name__ == "__main__":
    unittest.main()


class Hardening(unittest.TestCase):
    def test_lost_tts_end_does_not_wedge(self):
        clk, ctx, pm, fu = make()
        ctx.bus.publish("tts.start", {"text": "hello"})
        ctx.bus.drain()
        clk.advance(F.TTS_MAX_S + 5)
        ctx.bus.publish("task.state", {"running": False})
        ctx.bus.drain()
        self.assertTrue(fu.snapshot()["open"])

    def test_lost_task_end_clears(self):
        clk, ctx, pm, fu = make()
        ctx.bus.publish("task.state", {"running": True})
        ctx.bus.drain()
        self.assertTrue(fu.conv_state().task_running)
        clk.advance(F.TASK_MAX_S + 5)
        fu.tick()
        self.assertFalse(fu.conv_state().task_running)

    def test_task_state_string_payload(self):
        clk, ctx, pm, fu = make()
        ctx.bus.publish("task.state", {"state": "running"})
        ctx.bus.drain()
        self.assertTrue(fu.conv_state().task_running)

    def test_stale_question_not_inherited(self):
        clk, ctx, pm, fu = make()
        reply(clk, ctx, "Which one do you want?")
        reply(clk, ctx, "")
        self.assertFalse(fu.conv_state().pending_q)

    def test_bad_mute_duration_never_raises(self):
        clk, ctx, pm, fu = make()
        ctx.bus.publish("mute", {"secs": "abc"})
        ctx.bus.drain()
        clk.advance(301)
        self.assertTrue(fu.open_window("reply"))
