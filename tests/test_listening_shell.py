"""The listener as the bar sees it: state lines, the ignored peek, mute / why / listen-only / enrollment,
and the voice/listen.py engine choice (v2 by default, legacy as the fallback)."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import sys
import tempfile
import unittest

from voice.listening import core as C
from voice.listening import peek as K
from voice.listening import speaker as S
from voice.listening import pipeline as P
from voice.listening import protocol as PR
from voice.listening import testing as T

from tests.test_listening_pipeline import CMD, Script, by_id, make_cfg, make_pipe, run

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "voice"))
import listen as L  # noqa: E402


def lines(pl, key):
    return [m for m in pl.sent if key in m]


def dec(codes, text="and then the detective said we have to leave", verdict=C.Verdict.IGNORE):
    return C.make_decision(1, verdict, p=0.1, text=text, route="none",
                           reasons=[C.Reason(c, "t", -1.0) for c in codes], t=1.0)


class Peek(unittest.TestCase):
    def test_labels(self):
        for codes, kind, label in [(["play_corr"], "media", "TV audio"), (["tts_echo"], "echo", "my own voice"),
                                   (["call_mode"], "call", "you are on a call"),
                                   (["other_addressee"], "other", "talking to someone else"),
                                   (["spk_low"], "voice", "not your voice"),
                                   (["hallucination"], "noise", "noise"), (["incomplete"], "partial", "unfinished sentence"),
                                   (["cmd_like"], "not_me", "not for me")]:
            self.assertEqual(K.classify(dec(codes)), (kind, label), codes)

    def test_strongest_evidence_wins(self):
        self.assertEqual(K.classify(dec(["spk_low", "tts_echo", "play_corr"]))[0], "echo")

    def test_payload_only_for_real_ignores(self):
        self.assertIsNone(K.peek_payload(dec(["cmd_like"], verdict=C.Verdict.ACT)))
        self.assertIsNone(K.peek_payload(dec(["too_short"], text="uh")))
        self.assertIsNone(K.peek_payload(dec(["enrolling"])))
        self.assertIsNone(K.peek_payload(dec(["low_conf"], text="")))
        pk = K.peek_payload(dec(["play_corr"]), "ignored: it matched the TV")
        self.assertEqual((pk["kind"], pk["label"], pk["ignored"]), ("media", "TV audio", pk["ignored"]))
        self.assertEqual(pk["reason"], "ignored: it matched the TV")

    def test_ask_band_gets_a_visible_peek(self):
        d = dec(["cmd_like"], text="open the music player", verdict=C.Verdict.ASK)
        self.assertEqual(K.classify(d)[0], "ask")
        pk = K.peek_payload(d, "not sure")
        self.assertEqual((pk["kind"], pk["ignored"]), ("ask", "open the music player"))
        self.assertIsNone(K.peek_payload(dec(["cmd_like"], text="", verdict=C.Verdict.ASK)))
        self.assertIn("ask", K.KINDS)


class StateAndPeek(unittest.TestCase):
    def test_ignored_line_and_lstate(self):
        sc = Script(CMD)
        pl, rec = make_pipe(sc, {1: "and then the detective said we have to leave before they find us"})
        run(pl, sc)
        ig = lines(pl, "ignored")
        self.assertEqual(len(ig), 1)
        self.assertIn(ig[0]["kind"], K.KINDS)
        self.assertTrue(ig[0]["label"])
        states = [m["lstate"]["state"] for m in lines(pl, "lstate")]
        self.assertIn("listening", states)
        self.assertIn("hearing", states)
        self.assertEqual(states[-1], "listening")

    def test_hallucination_is_labelled_noise(self):
        sc = Script(CMD)
        pl, _ = make_pipe(sc, {1: "Thank you for watching"})
        run(pl, sc)
        self.assertEqual([m["kind"] for m in lines(pl, "ignored")], ["noise"])

    def test_tts_and_task_states(self):
        sc = Script([("q", 0.2)])
        pl, _ = make_pipe(sc, {})
        run(pl, sc, tail_s=0.2)
        pl.bus.publish("tts.start", {"text": "hello there"}); pl.bus.drain()
        self.assertEqual(pl.lstate()["state"], "speaking")
        pl.bus.publish("tts.end", {}); pl.bus.drain()
        pl.bus.publish("task.state", {"running": True}); pl.bus.drain()
        self.assertEqual(pl.lstate()["state"], "working")
        pl.bus.publish("task.state", {"running": False}); pl.bus.drain()
        self.assertIn(pl.lstate()["state"], ("listening", "followup"))   # a finished task opens the follow-up window

    def test_mute_reports_until_and_expires(self):
        sc = Script([("q", 0.2)])
        pl, _ = make_pipe(sc, {})
        run(pl, sc, tail_s=0.2)
        pl.handle_command("mute 60")
        pl.bus.drain()
        st = pl.lstate()
        self.assertEqual(st["state"], "muted")
        self.assertGreater(st["until"], pl.clock.wall())
        pl.advance(61)
        self.assertEqual(pl.lstate()["state"], "listening")
        self.assertEqual(lines(pl, "lstate")[-1]["lstate"]["state"], "listening")

    def test_unmute_line(self):
        sc = Script([("q", 0.2)])
        pl, _ = make_pipe(sc, {})
        run(pl, sc, tail_s=0.2)
        pl.handle_command("mute 600")
        pl.bus.drain()
        pl.handle_command("unmute")
        pl.bus.drain()
        self.assertEqual(pl.lstate()["state"], "listening")

    def test_protocol_parses_new_lines(self):
        self.assertEqual(PR.parse_line("listen_only on"), ("listen_only", {"on": True}))
        self.assertEqual(PR.parse_line("listen_only off"), ("listen_only", {"on": False}))
        self.assertEqual(PR.parse_line("enroll"), ("enroll", {"action": "start"}))
        self.assertEqual(PR.parse_line("enroll cancel"), ("enroll", {"action": "cancel"}))
        self.assertEqual(PR.parse_line('{"cmd":"listen_only","on":false}'), ("listen_only", {"on": False}))


class Reply(unittest.TestCase):
    def test_shown_reply_opens_followup_and_remembers_a_question(self):
        sc = Script([("q", 0.2)])
        pl, _ = make_pipe(sc, {})
        run(pl, sc, tail_s=0.2)
        self.assertFalse(pl._conv().followup_open)
        pl.handle_command("reply Which one, the first or the second?")
        pl.bus.drain()
        conv = pl._conv()
        self.assertTrue(conv.followup_open)
        self.assertTrue(conv.pending_q)
        self.assertFalse(conv.tts_active, "a shown reply is not speech")
        self.assertEqual(pl.lstate()["state"], "followup")

    def test_protocol_parses_reply(self):
        self.assertEqual(PR.parse_line("reply hello there"), ("reply", {"text": "hello there"}))


class FakeSpeaker:
    """Just enough of SpeakerStage for the pipeline: enroll(), enrolled."""
    def __init__(self):
        self.enrolled = False
        self.clips = None

    def enroll(self, clips):
        self.clips = list(clips)
        self.enrolled = True

    def compute(self, ev):
        return C.FeatureSet({})

    def start(self, ctx=None): pass
    def stop(self): pass
    def reset(self): pass


class ListenOnly(unittest.TestCase):
    def pipe(self, texts, segs):
        sc = Script(segs)
        pl, rec = make_pipe(sc, texts)
        pl.speaker = FakeSpeaker()
        return sc, pl

    def test_enrollment_takes_three_clips_then_locks(self):
        talk = [("q", 0.4), ("s", 2.0), ("q", 1.6)]
        sc, pl = self.pipe({1: "one two three four five", 2: "six seven eight nine ten", 3: "alpha beta gamma delta"},
                           talk * 3)
        pl.start()
        pl.handle_command("listen_only on")
        self.assertEqual(lines(pl, "enroll")[-1]["enroll"]["state"], "start")
        self.assertEqual(pl.lstate()["state"], "enrolling")
        pl.pump(sc.frames + 5)
        pl.advance(3)
        states = [m["enroll"]["state"] for m in lines(pl, "enroll")]
        self.assertEqual(states, ["start", "clip", "clip", "done"])
        self.assertEqual(len(pl.speaker.clips), 3)
        self.assertTrue(pl.cfg.speaker.required)
        self.assertFalse([m for m in pl.sent if "heard" in m], "enrollment speech must not run as commands")
        st = pl.lstate()
        self.assertTrue(st.get("only_me"))
        self.assertNotEqual(st["state"], "enrolling")

    def test_enrollment_times_out(self):
        sc, pl = self.pipe({}, [("q", 0.2)])
        pl.start()
        pl.handle_command("enroll")
        pl.advance(P.Pipeline.ENROLL_TIMEOUT_S + 2.0)
        self.assertEqual(lines(pl, "enroll")[-1]["enroll"]["state"], "timeout")
        self.assertNotEqual(pl.lstate()["state"], "enrolling")

    def test_enrollment_cancel(self):
        sc, pl = self.pipe({}, [("q", 0.2)])
        pl.start()
        pl.handle_command("enroll")
        pl.handle_command("enroll cancel")
        self.assertEqual(lines(pl, "enroll")[-1]["enroll"]["state"], "cancelled")

    def test_already_enrolled_just_turns_it_on_and_off(self):
        sc, pl = self.pipe({}, [("q", 0.2)])
        pl.speaker.enrolled = True
        pl.start()
        pl.handle_command("listen_only on")
        self.assertTrue(pl.cfg.speaker.required)
        self.assertEqual(lines(pl, "only_me")[-1]["only_me"], True)
        pl.handle_command("listen_only off")
        self.assertFalse(pl.cfg.speaker.required)

    def test_no_speaker_stage_says_so(self):
        sc = Script([("q", 0.2)])
        pl, _ = make_pipe(sc, {})
        pl.speaker = None
        pl.start()
        pl.handle_command("listen_only on")
        self.assertTrue([m for m in pl.sent if m.get("only_me") is False])

    def test_state_file_roundtrip(self):
        sc = Script([("q", 0.2)])
        pl, _ = make_pipe(sc, {})
        pl.sync = False                     # _save_state / _load_state are skipped in sync mode
        pl.cfg.speaker.required = True
        pl._mute_wall = pl.clock.wall() + 120
        pl._save_state()
        pl.cfg.speaker.required = False
        pl._state_loaded = False
        pl._load_state()
        self.assertTrue(pl.cfg.speaker.required)


class RequiredSpeaker(unittest.TestCase):
    def test_required_pushes_a_foreign_voice_harder(self):
        from pathlib import Path
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ctx = T.make_ctx(make_cfg(speaker__enabled=True))
        st = S.SpeakerStage(S.FakeSpeaker(), ctx, path=Path(tmp.name) / "speaker.npz")
        st.enroll([S.fake_clip(7, 1.2, v) for v in range(5)])

        def sim(required):
            ctx.cfg.speaker.required = required
            ev = T.make_evidence(T.make_utterance(1, S.fake_clip(8, 1.0, 0)), "hello")
            return st.compute(ev).values["spk.sim"]
        off, on = sim(False), sim(True)
        self.assertLess(on, off, "a foreign voice must score lower when listen-only is on")
        self.assertGreaterEqual(on, -1.0)
        ev = T.make_evidence(T.make_utterance(2, S.fake_clip(7, 1.0, 99)), "hello")
        self.assertGreater(st.compute(ev).values["spk.sim"], 0.6, "the enrolled voice is untouched")


class Engine(unittest.TestCase):
    def test_default_is_v2(self):
        self.assertEqual(L.choose_engine({}, now=1000.0, starts=[]), "v2")

    def test_env_forces_legacy(self):
        self.assertEqual(L.choose_engine({"NIMBUS_LISTEN": "legacy"}, now=1000.0, starts=[]), "legacy")
        self.assertEqual(L.choose_engine({"NIMBUS_LISTEN": "LEGACY"}, now=1000.0, starts=[]), "legacy")

    def test_crash_loop_falls_back(self):
        self.assertEqual(L.choose_engine({}, now=1000.0, starts=[950.0, 960.0]), "v2")
        self.assertEqual(L.choose_engine({}, now=1000.0, starts=[900.0, 950.0, 990.0]), "legacy")
        self.assertEqual(L.choose_engine({}, now=1000.0, starts=[100.0, 200.0, 300.0]), "v2", "old starts are forgotten")


def _nimbusd():
    try:
        import nimbusd
        return nimbusd
    except ImportError as e:    # PIL and friends are the daemon's, not the listener's
        raise unittest.SkipTest(f"nimbusd not importable here: {e}")


class DaemonSide(unittest.TestCase):
    def setUp(self):
        self.nd = _nimbusd()
        self.sent, self.emitted = [], []
        self._o = (self.nd.listen_cmd, self.nd.emit)
        self.nd.listen_cmd = self.sent.append
        self.nd.emit = lambda ev, data: self.emitted.append((ev, data))

    def tearDown(self):
        self.nd.listen_cmd, self.nd.emit = self._o

    def run_cmd(self, text):
        return self.nd.Daemon.listener_command(object(), {"text": text}, text)

    def test_mute_command_reaches_listener(self):
        self.assertTrue(self.run_cmd("stop listening for 10 minutes"))
        self.assertEqual(self.sent, ["mute 600"])
        self.assertTrue(any(ev == "say" and "10 minutes" in d for ev, d in self.emitted))
        heard = [d for ev, d in self.emitted if ev == "heard"]
        self.assertEqual(heard[0]["listener"], "mute")

    def test_why_and_listen_only(self):
        self.assertTrue(self.run_cmd("why did you ignore that"))
        self.assertTrue(self.run_cmd("listen to me only"))
        self.assertTrue(self.run_cmd("listen to everyone"))
        self.assertEqual(self.sent, ["why 1", "listen_only on", "listen_only off"])

    def test_ordinary_requests_are_not_listener_commands(self):
        self.assertFalse(self.run_cmd("open youtube and play some music"))
        self.assertEqual(self.sent, [])


class SpeakingHelper(unittest.TestCase):
    def test_estimate_bounds(self):
        nimbusd = _nimbusd()
        self.assertGreaterEqual(nimbusd.Speaking.estimate(""), 0.8)
        self.assertLessEqual(nimbusd.Speaking.estimate("word " * 5000), nimbusd.Speaking.MAX_S)

    def test_begin_end_is_one_pair_and_timer_closes_it(self):
        nimbusd = _nimbusd()
        sent = []
        orig = nimbusd.listen_cmd
        nimbusd.listen_cmd = sent.append
        try:
            sp = nimbusd.Speaking()
            sp.begin("hello world", 0.05)
            sp.begin("again", 0.05)           # overlapping: still one start
            import time
            time.sleep(0.5)
            self.assertEqual(sent, ["tts_start hello world", "tts_end"])
        finally:
            nimbusd.listen_cmd = orig


if __name__ == "__main__":
    unittest.main()
