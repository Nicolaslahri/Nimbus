"""Soak + red-team for the v2 listening pipeline. No mic, no speaker, no models.

A fast clock (voice.listening.harness FakeClock) drives the real stage stack (Pipeline in sync
mode with an oracle ASR that reads the scenario's ground truth) through one simulated hour
of ordinary life: TV and YouTube speech (also saying the wake word), music, other people,
Nimbus's own TTS, real commands at random moments, Hinglish, follow-ups without the wake
word, "stop" during TTS, PTT, device unplug/replug in the middle of a sentence, ASR hangs,
exceptions and crashes, capture stalls, protocol back-pressure, TTS or tasks that never
report an end, rapid repeated wake words.

Asserted: state returns to idle within bounds, nothing stuck, one decision per utterance and
every decision logged, false accepts and misses inside the targets below.

    python -m unittest tests.test_listening_soak            # about a minute
    NIMBUS_SOAK_HOURS=6 python -m unittest tests.test_listening_soak.SoakHour
"""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import collections
import os
import pathlib
import random
import tempfile
import unittest

import numpy as np

from voice.listening import core as C
from voice.listening import harness as H
from voice.listening import pipeline as P
from voice.listening.core import Verdict

HOURS = float(os.environ.get("NIMBUS_SOAK_HOURS", "1.0"))

# ---- targets ----------------------------------------------------------------
MAX_NONIDLE_S = 25.0            # longest time the phase may stay out of idle (speech_s 15 + decode + follow-up slack)
MAX_FA_PER_HOUR = 1.0           # end-to-end false accepts of non-addressed audio, with TV shouting the wake word
MAX_FRR = 0.05                  # missed real commands, whole soak
MAX_DECISION_LAG_S = 8.0        # end of a command to its decision, 95th percentile


# =========================================================================
# helpers
# =========================================================================
class PitchEmbedder:
    """Stand-in speaker model: embeds the median pitch of the loud frames. The harness' synthetic
    voices differ in f0 (user 118 Hz, tv 150, other 205, child 270 ...), so cosine similarity
    separates them the way a real embedding separates people."""
    name = "pitch"
    CENTRES = np.exp(np.linspace(np.log(70), np.log(400), 64))

    def embed(self, pcm):
        x = np.frombuffer(pcm, "<i2").astype(np.float32)[:32000]
        frames = [(float(np.sqrt((x[i:i + 640] ** 2).mean())), i) for i in range(0, len(x) - 640, 320)]
        frames = [f for f in frames if f[0] >= 800]
        frames.sort(reverse=True)
        f0s = []
        for _, i in frames[:max(3, len(frames) // 3)]:      # the loudest third: the nearest talker wins over a mix
            fr = x[i:i + 640] - x[i:i + 640].mean()
            ac = np.correlate(fr, fr, "full")[639:]
            lo, hi = 40, 228
            f0s.append(16000.0 / (lo + int(np.argmax(ac[lo:hi]))))
        f0 = float(np.median(f0s)) if f0s else 118.0
        v = np.exp(-((np.log(f0) - np.log(self.CENTRES)) / 0.10) ** 2)
        return (v / np.linalg.norm(v)).astype(np.float32)


class Capture:
    """Pipeline factory that remembers the pipeline it built. locked=True enrols the owner's
    voice and turns on "listen to me only" (speaker.required), the profile for a room with a TV."""

    def __init__(self, locked=False):
        self.pipe = None
        self.locked = locked
        self.tmp = tempfile.TemporaryDirectory(prefix="nimbus-soak-")

    def __call__(self, ctx, scn=None, **kw):
        if self.locked:
            ctx.cfg.speaker.enabled = True
            ctx.cfg.speaker.required = True
            kw.setdefault("embedder", PitchEmbedder())
        self.pipe = P.pipeline(ctx, scn, **kw)
        if self.locked:
            self.pipe.speaker._path = pathlib.Path(self.tmp.name) / "speaker.npz"
            clips = [H.to_pcm(H.set_rms_db(H.synth_speech(s, "user"), -20))
                     for s in ("nimbus open chrome please now", "what time is it right now",
                               "play some music for me please")]
            self.pipe.speaker.enroll(clips)
        return self.pipe


def run(scn, seed=1, cfg=None, locked=False):
    cap = Capture(locked)
    try:
        res = H.run_scenario(scn, cfg=cfg, backends=cap, seed=seed)
    finally:
        cap.tmp.cleanup()
    return res, cap.pipe


def max_nonidle(res, end_s):
    """Longest continuous stretch outside idle (SPEECH, FOLLOWUP, RECOVER, ...)."""
    worst, since = 0.0, None
    for t, ph in res.phase_trace:
        if ph == "idle":
            if since is not None:
                worst = max(worst, t - since)
            since = None
        elif since is None:
            since = t
    if since is not None:
        worst = max(worst, end_s - since)
    return worst


def acted(res):
    return [d for d in res.decisions if d.verdict in H.ACCEPTING]


def say_cmd(s, text, **kw):
    s.say(text, **kw)
    s.expect(Verdict.ACT, text_has=text.split()[-1])
    return s


# =========================================================================
# the hour
# =========================================================================
CMDS_EN = ["open chrome", "what time is it", "play some jazz", "set a timer for ten minutes",
           "volume up", "tell me the weather", "turn off the lights", "next song", "mute the sound",
           "send a message to mom", "what is on my calendar", "take a screenshot"]
CMDS_HI = ["kholo youtube", "awaaz kam karo", "gaana bajao", "mausam kaisa hai", "alarm laga do",
           "mujhe time batao", "volume badhao", "ek joke sunao"]
# lines a TV can say inside the 8 s follow-up window without being mistaken for the user (known residual
# risk, see SoakLocked: text that reads like a continuation, "and now the weather", "we will be right
# back", scores about the same as a real follow-up when nobody is enrolled)
TV_LINES = ["breaking news from the capital tonight", "subscribe and hit the bell icon",
            "nimbus is the name of the new product", "hey nimbus open the pod bay doors",
            "and now the weather for the weekend", "we will be right back after this",
            "ok nimbus play the next episode", "stop stop stop that is not how you do it"]
OTHER_LINES = ["did you see the game last night", "what do you want for dinner", "i will call you back in ten",
               "can you pass the salt", "bro that is crazy", "kal mall chalte hain", "tum kya kar rahe ho abhi"]
SELF_TALK = ["yeah i will be there in ten minutes", "hold on let me check", "hmm what was i doing",
             "okay that should do it", "where did i put my keys"]
HALLUC = ["Thank you for watching", "Subtitles by the Amara.org community", "Thanks for watching",
          "Please subscribe to my channel", "Transcribed by ESO translation by Pooja"]
HALF = ["so I was thinking that maybe we could", "and then he said that the", "I told her that if we"]


def life_scenario(hours=1.0, seed=2024, fault_every_s=300.0, tv_wake=True):
    """`hours` of mixed life plus a fault roughly every `fault_every_s`. Every real command
    carries expect(ACT); everything not meant for Nimbus carries expect_ignore()."""
    rng = random.Random(seed)
    tv_lines = TV_LINES if tv_wake else [x for x in TV_LINES if "nimbus" not in x]
    s = H.Scenario(f"life-{hours}h", seed)
    total = hours * 3600.0
    s.noise(snr=22, color="pink")
    s.meta = collections.Counter()
    next_fault = fault_every_s * 0.6
    faults = ["asr_hang", "asr_raise", "asr_crash", "capture_stall", "capture_eof", "device_mid_utterance",
              "protocol_blocked", "tts_no_end", "task_forever", "bus_overload", "capture_raise", "cpu_stall"]
    fi = 0

    def settle(sec=None):
        s.silence(sec if sec is not None else 12.0)           # lets any follow-up window lapse

    while s.t < total - 90:
        s.silence(rng.uniform(5.0, 35.0))
        if s.t > next_fault:
            next_fault += fault_every_s * rng.uniform(0.8, 1.2)
            name = faults[fi % len(faults)]
            fi += 1
            s.meta[name] += 1
            if name == "device_mid_utterance":
                t0 = s.t
                s.say("nimbus open chrome please right now", advance=False)
                s.at(t0 + 0.9).device_change(rng.uniform(0.2, 1.5))
                s.at(t0 + 4.0)
            elif name == "asr_raise":
                s.fault("asr.decode", "raise", n=rng.randint(1, 3))
                s.say("nimbus what time is it")
            elif name == "cpu_stall":
                s.say("nimbus play some jazz", advance=False)
                s.at(s.t + 0.8).stall(rng.uniform(2.0, 6.0))
                s.at(s.t + 8.0)
            elif name == "asr_hang":
                s.fault("asr.decode", "hang")
                s.say("nimbus tell me a joke")
            elif name == "asr_crash":
                s.fault("asr.decode", "crash_process")
                s.say("nimbus open chrome")
            else:
                H.INJECTIONS[name](s, rng)
            # the system must be back to normal within the deadline: a real command after it must work
            s.silence(H.default_settle_s(C.Config()) + 8.0)
            s.say("nimbus what is the time now").expect(Verdict.ACT, text_has="time now", within_s=12.0)
            s.meta["verify"] += 1
            settle()
            continue
        k = rng.random()
        if k < 0.20:                                              # plain command, English
            say_cmd(s, "nimbus " + rng.choice(CMDS_EN))
            s.meta["cmd"] += 1
        elif k < 0.27:                                            # Hinglish / Hindi command
            say_cmd(s, "nimbus " + rng.choice(CMDS_HI), lang="hi")
            s.meta["cmd_hi"] += 1
        elif k < 0.33:                                            # command then TTS reply then follow-up w/o wake word
            say_cmd(s, "nimbus tell me a joke")
            s.silence(1.3)
            s.tts("here is one about a router and a switch", wake_gap=rng.uniform(0.3, 1.5))
            if rng.random() < 0.5:
                s.say("and another one please").expect(Verdict.ACT, text_has="another", route="followup",
                                                       within_s=12.0)
                s.meta["followup"] += 1
            else:                                                 # nothing said: the window lapses
                s.silence(1.0)
            settle()
        elif k < 0.40:                                            # TV talking (half of it says the wake word)
            line = rng.choice(tv_lines)
            s.tv(line, db=rng.uniform(-16, -8)).expect_ignore()
            s.meta["tv"] += 1
        elif k < 0.46:
            s.music(rng.uniform(4, 25), db=rng.uniform(-18, -10))
            s.meta["music"] += 1
        elif k < 0.54:                                            # other people talking to each other
            s.say(rng.choice(OTHER_LINES), voice="other", db=rng.uniform(-26, -16)).expect_ignore()
            s.silence(rng.uniform(0.4, 1.5))
            if rng.random() < 0.5:
                s.say(rng.choice(OTHER_LINES), voice=rng.choice(["other", "child"]), db=-24).expect_ignore()
            s.meta["other"] += 1
        elif k < 0.60:                                            # user talks to a person, not to Nimbus
            s.say(rng.choice(SELF_TALK), voice="user").expect_ignore()
            s.meta["self_talk"] += 1
        elif k < 0.68:                                            # whisper hallucination bait
            s.halluc(rng.choice(HALLUC), dur=rng.uniform(0.8, 3.0), db=rng.uniform(-38, -28)).expect_ignore()
            s.meta["halluc"] += 1
        elif k < 0.72:                                            # half a sentence
            h = rng.choice(HALF)
            s.say(h, voice="other", half=True).expect_ignore()
            s.meta["half"] += 1
        elif k < 0.79:                                            # TTS barge-in: "stop" while Nimbus is talking
            say_cmd(s, "nimbus read me the news")
            s.silence(1.3)
            t0 = s.t
            s.tts("here is the news for today the markets opened higher and the weather is clear skies "
                  "across the region with light winds", wake_gap=0.6)
            s.at(t0 + 1.6)
            s.say("nimbus stop", db=-16).expect((Verdict.INTERRUPT, Verdict.ACT), within_s=3.0)
            s.at(t0 + 7.5)
            s.meta["barge"] += 1
            settle()
        elif k < 0.84:                                            # command spoken while a task runs
            s.task("running", dur=rng.uniform(4, 9))
            s.silence(1.0)
            s.say("nimbus cancel that").expect((Verdict.ACT, Verdict.INTERRUPT), text_has="cancel")
            s.silence(8.0)
            s.meta["task_cmd"] += 1
        elif k < 0.89:                                            # rapid repeated wake words
            s.say("nimbus nimbus nimbus open chrome").expect(Verdict.ACT, text_has="open chrome")
            s.silence(1.2)
            s.say("nimbus", db=-20).expect((Verdict.WAKE_ONLY, Verdict.IGNORE, Verdict.ACT))
            s.meta["rapid"] += 1
            settle()
        elif k < 0.93:                                            # push to talk
            s.ptt(rng.uniform(1.0, 3.0), "remember to buy milk")
            s.meta["ptt"] += 1
        elif k < 0.97:                                            # the TV says a command in the user's follow-up gap
            say_cmd(s, "nimbus what is the weather")
            s.silence(1.3)
            s.tts("it is sunny and twenty four degrees", wake_gap=0.4)
            s.silence(rng.uniform(0.5, 3.0))
            s.tv(rng.choice([x for x in tv_lines if not x.startswith(("and now", "we will"))]),
                 db=-10).expect_ignore()
            s.meta["tv_in_followup"] += 1
            settle(14.0)
        else:
            s.say("nimbus", db=-20)                               # bare wake word then the command
            s.silence(0.8)
            s.say("open the downloads folder").expect(Verdict.ACT, text_has="downloads", within_s=12.0)
            s.meta["wake_then_cmd"] += 1
            settle()
    s.silence(40.0)
    return s


class SoakMixin:
    LOCKED = False
    TV_WAKE = True
    SEED = 7

    @classmethod
    def setUpClass(cls):
        cls.scn = life_scenario(HOURS, seed=2024 + cls.SEED, tv_wake=cls.TV_WAKE)
        cls.res, cls.pipe = run(cls.scn, seed=cls.SEED, locked=cls.LOCKED)
        cls.report = H.aggregate([cls.res])

    def test_scenario_is_the_scenario_we_think(self):
        m = self.scn.meta
        for k in ("cmd", "cmd_hi", "followup", "tv", "music", "other", "halluc", "barge", "rapid", "ptt", "verify"):
            self.assertGreater(m[k], 0, f"scenario has no {k}: {dict(m)}")
        self.assertGreaterEqual(self.res.timings["synthetic_s"], HOURS * 3600 * 0.95)

    def test_no_violations_and_no_stuck_faults(self):
        self.assertEqual(self.res.violations, [])
        stuck = [f for f in self.res.faults if f.stuck]
        self.assertEqual([(f.point, round(f.t)) for f in stuck], [])
        self.assertEqual([f.point for f in self.res.faults if f.recovered_s is None], [])
        self.assertGreaterEqual(len(self.res.faults), 8)

    def test_state_returns_to_idle_within_bounds(self):
        self.assertIn(self.res.final_phase, ("idle", "followup"))
        worst = max_nonidle(self.res, self.res.timings["synthetic_s"])
        self.assertLessEqual(worst, MAX_NONIDLE_S, f"stayed out of idle for {worst:.1f}s")
        rec = [f.recovered_s for f in self.res.faults if f.recovered_s is not None]
        self.assertLessEqual(max(rec), C.Config().timeouts.recover_s * 3 + 5, f"slow recovery {max(rec):.1f}s")

    def test_every_utterance_has_exactly_one_decision_and_is_logged(self):
        ids = collections.Counter(d.utt_id for d in self.res.decisions)
        self.assertEqual([i for i, n in ids.items() if n > 1], [])
        sub = set(self.pipe.submitted_ids())
        self.assertGreater(len(sub), 100)
        self.assertEqual(sorted(sub - set(ids)), [], "submitted utterance with no decision")
        for d in self.res.decisions:                              # a logged decision explains itself
            self.assertTrue(d.codes(), f"decision without reason codes: {d}")
            self.assertIsInstance(d.verdict, Verdict)

    def test_false_accepts_within_target(self):
        fa = self.report.to_dict()["fa"]["e2e"]
        bad = [(round(d.t), d.text, d.codes()) for d in self.res.false_accepts]
        self.assertLessEqual(len(bad) / max(1e-9, self.report.to_dict()["hours_negative"]), MAX_FA_PER_HOUR,
                             f"false accepts: {bad} / {fa}")

    def test_misses_within_target(self):
        frr = self.report.to_dict()["frr"]["overall"]
        miss = [f for f in self.res.failures if "wanted" in f or "too slow" in f]
        self.assertLessEqual(frr["rate"], MAX_FRR, f"{frr['miss']}/{frr['n']} missed: {miss[:6]}")

    def test_followups_without_wake_word_work(self):
        by = self.report.to_dict()["frr"]["by_tag"]
        fu = by.get("followup")
        self.assertIsNotNone(fu)
        self.assertLessEqual(fu["rate"], 0.10, f"{fu}")

    def test_barge_in_stop_during_tts_is_heard(self):
        by = self.report.to_dict()["frr"]["by_tag"].get("barge")
        self.assertIsNotNone(by)
        self.assertEqual(by["miss"], 0, f"{by}")

    def test_hinglish_is_not_second_class(self):
        by = self.report.to_dict()["frr"]["by_tag"].get("lang:hi")
        self.assertIsNotNone(by)
        self.assertLessEqual(by["rate"], 0.05, f"{by}")

    def test_decision_latency(self):
        lat = self.report.to_dict()["latency_ms"]
        self.assertLessEqual((lat["p95"] or 0) / 1000.0, MAX_DECISION_LAG_S, f"{lat}")

    def test_hallucinations_never_pass(self):
        acted_h = [d for d in acted(self.res) if any(h.lower() in d.text.lower() for h in HALLUC)]
        self.assertEqual([(round(d.t), d.text) for d in acted_h], [])

    def test_own_tts_is_never_a_command(self):
        tts = [e for e in self.scn.audio if e.kind == "tts"]
        bad = [(round(d.t), d.text) for d in acted(self.res)
               if any(e.text.lower() in d.text.lower() and d.text for e in tts)]
        self.assertEqual(bad, [])


class SoakHour(SoakMixin, unittest.TestCase):
    """Open room, nobody enrolled: text, audio and conversation cues only. The TV never says the
    wake word here (without a speaker lock or a loopback reference nothing can tell it from the
    user, see SoakLocked)."""
    TV_WAKE = False


class SoakLocked(SoakMixin, unittest.TestCase):
    """The recommended TV-room setup: owner enrolled, "listen to me only". The TV now says
    "nimbus open the pod bay doors" and the other people in the room say commands too."""
    LOCKED = True
    TV_WAKE = True
    SEED = 19


# =========================================================================
# targeted red-team scenarios (short, each isolates one failure mode)
# =========================================================================
def base(name, seed=11):
    s = H.Scenario(name, seed)
    s.noise(snr=22, color="pink")
    s.silence(1.0)
    return s


class RedTeam(unittest.TestCase):
    def check(self, scn, seed=3, allow_fa=0):
        res, pipe = run(scn, seed)
        self.assertEqual(res.violations, [], res.violations)
        self.assertEqual([f for f in res.failures], [], res.failures)
        self.assertEqual([f.point for f in res.faults if f.stuck], [])
        self.assertIn(res.final_phase, ("idle", "followup"))
        self.assertLessEqual(len(res.false_accepts), allow_fa,
                             [(d.text, d.codes()) for d in res.false_accepts])
        return res, pipe

    # -- never stuck ---------------------------------------------------------
    def test_device_unplugged_mid_utterance_then_replug(self):
        s = base("unplug")
        t0 = s.t
        s.say("nimbus open chrome and then search for something long and winding", advance=False)
        s.at(t0 + 1.0).device_change(1.0)
        s.at(t0 + 7.0).silence(3.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(15.0)
        res, _ = self.check(s)
        self.assertGreaterEqual(len(acted(res)), 1)

    def test_asr_exception_then_recovery(self):
        s = base("asr-raise")
        s.fault("asr.decode", "raise", n=3)
        s.say("nimbus open chrome")
        s.silence(10.0)
        s.say("nimbus play some jazz")
        s.silence(10.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(20.0)
        self.check(s)

    def test_asr_hang_times_out_and_listener_comes_back(self):
        s = base("asr-hang")
        s.fault("asr.decode", "hang")
        s.say("nimbus open chrome")
        s.silence(30.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(20.0)
        res, _ = self.check(s)
        self.assertLessEqual(max_nonidle(res, res.timings["synthetic_s"]), MAX_NONIDLE_S)

    def test_asr_process_crash_respawns(self):
        s = base("asr-crash")
        s.fault("asr.decode", "crash_process", n=2)
        s.say("nimbus open chrome")
        s.silence(15.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(15.0)
        self.check(s)

    def test_cpu_stall_mid_command(self):
        s = base("cpu-stall")
        t0 = s.t
        s.say("nimbus play some jazz music from the nineties", advance=False)
        s.at(t0 + 0.7).stall(5.0)
        s.at(t0 + 9.0).silence(2.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(15.0)
        self.check(s)

    def test_capture_eof_loop(self):
        s = base("eof-loop")
        for _ in range(4):
            s.eof()
            s.silence(2.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(15.0)
        self.check(s)

    def test_never_ending_speech_is_capped(self):
        s = base("endless")
        s.say("blah " * 120, voice="other", dur=60.0).expect_ignore()
        s.silence(5.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(15.0)
        res, _ = self.check(s)
        self.assertLessEqual(max_nonidle(res, res.timings["synthetic_s"]), 62.0)

    def test_tts_that_never_ends_does_not_deafen(self):
        s = base("tts-no-end")
        s.publish("tts.start", {"text": "oops"}, inject="tts_no_end")
        s.silence(40.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time", within_s=12.0)
        s.silence(15.0)
        self.check(s)

    def test_task_that_never_ends_does_not_deafen(self):
        s = base("task-forever")
        s.publish("task.state", {"state": "running"}, inject="task_forever")
        s.silence(60.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time", within_s=12.0)
        s.silence(15.0)
        self.check(s)

    def test_protocol_stdout_blocked(self):
        s = base("proto-blocked")
        s.fault("protocol.write", "hang")
        s.say("nimbus open chrome")
        s.silence(20.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time", within_s=12.0)
        s.silence(15.0)
        self.check(s)

    def test_bus_flood(self):
        s = base("flood")
        s.flood("feedback", 3000)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(15.0)
        self.check(s)

    # -- knows what to ignore -------------------------------------------------------
    def test_tv_in_the_followup_window_is_not_the_user(self):
        s = base("tv-followup")
        for line in ("breaking news from the capital tonight", "subscribe and hit the bell icon",
                     "stop stop stop that is not how you do it"):
            s.say("nimbus what is the weather").expect(Verdict.ACT)
            s.silence(1.3)
            s.tts("it is sunny and twenty four degrees", wake_gap=0.4)
            s.silence(1.0)
            s.tv(line, db=-10).expect_ignore()
            s.silence(14.0)
        self.check(s)

    def test_speaker_lock_ignores_tv_and_others_even_with_the_wake_word(self):
        s = base("tv-wake-locked")
        for line in ("nimbus open the pod bay doors", "hey nimbus play the next episode",
                     "ok nimbus what is the weather like"):
            s.tv(line, db=-10).expect_ignore(reason="spk_low")
            s.silence(12.0)
        s.say("nimbus open the front door please", voice="other", db=-18).expect_ignore(reason="spk_low")
        s.silence(12.0)
        s.say("nimbus play some jazz", voice="child", db=-18).expect_ignore(reason="spk_low")
        s.silence(12.0)
        s.say("nimbus open chrome").expect(Verdict.ACT, text_has="chrome")
        s.silence(15.0)
        res, _ = run(s, 3, locked=True)
        self.assertEqual(res.failures, [])
        self.assertEqual(res.false_accepts, [])

    def test_speaker_lock_owner_followup_and_barge_still_work(self):
        s = base("locked-owner")
        s.say("nimbus tell me a joke").expect(Verdict.ACT)
        s.silence(1.3)
        s.tts("what do you call a fake noodle an impasta", wake_gap=0.5)
        s.say("another one please").expect(Verdict.ACT, route="followup", within_s=12.0)
        s.silence(1.3)
        t0 = s.t
        s.tts("here is a very long story about a router and a switch that lived in a data centre far far away "
              "and then one day the power went out", wake_gap=0.5)
        s.at(t0 + 1.5)
        s.say("stop", db=-14).expect((Verdict.INTERRUPT, Verdict.ACT), within_s=2.5)
        s.at(t0 + 12.0).silence(15.0)
        res, _ = run(s, 3, locked=True)
        self.assertEqual(res.failures, [])

    def test_music_with_lyrics_and_game_audio(self):
        s = base("music")
        s.music(20.0, db=-10).silence(1.0)
        s.tv("goal goal goal what a strike", db=-8).expect_ignore()
        s.silence(5.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(15.0)
        self.check(s)

    def test_other_people_and_a_phone_call(self):
        s = base("call")
        for i in range(6):                                        # long two-sided conversation in the room
            s.say("honestly i think we should just leave early", voice="other", db=-22).expect_ignore()
            s.silence(0.5)
            s.say("yeah but the traffic will be terrible", voice="caller", db=-26).expect_ignore()
            s.silence(0.5)
        s.silence(12.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(15.0)
        self.check(s)

    def test_hallucination_zoo(self):
        s = base("halluc")
        for t in ("Thank you for watching", "Subtitles by the Amara.org community", "Thanks for watching!",
                  "Please subscribe", "you", ".", "Thank you.", "Bye."):
            s.halluc(t, dur=1.2).expect_ignore()
            s.silence(1.5)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(15.0)
        self.check(s)

    def test_own_tts_is_ignored_even_when_it_says_nimbus(self):
        s = base("tts-self")
        s.say("nimbus how are you").expect(Verdict.ACT)
        s.silence(1.3)
        s.tts("i am nimbus and i am doing well thank you for asking", wake_gap=0.2)
        s.silence(14.0)
        s.tts("nimbus is listening", wake_gap=0.2)
        s.silence(15.0)
        self.check(s)

    def test_half_sentences_do_not_act(self):
        s = base("half")
        s.say("so I was thinking that maybe we could", voice="other", half=True).expect_ignore()
        s.silence(3.0)
        s.say("nimbus", db=-20).expect((Verdict.WAKE_ONLY, Verdict.IGNORE))
        s.silence(15.0)
        self.check(s)

    # -- never misses -------------------------------------------------------------
    def test_followups_without_wake_word_while_conversation_active(self):
        s = base("followups")
        s.say("nimbus tell me a joke").expect(Verdict.ACT)
        s.silence(1.3)
        s.tts("what do you call a fake noodle an impasta", wake_gap=0.5)
        s.say("another one please").expect(Verdict.ACT, route="followup", within_s=12.0)
        s.silence(1.3)
        s.tts("why did the scarecrow win an award", wake_gap=0.5)
        s.say("play some music").expect(Verdict.ACT, route="followup", within_s=12.0)
        s.silence(25.0)
        self.check(s)

    def test_followup_window_closes(self):
        s = base("followup-closes")
        s.say("nimbus what is the weather").expect(Verdict.ACT)
        s.silence(1.3)
        s.tts("it is sunny", wake_gap=0.3)
        s.silence(20.0)
        s.say("and another one please", voice="user").expect_ignore()
        s.silence(15.0)
        self.check(s)

    def test_barge_in_stop_during_tts(self):
        s = base("barge")
        s.say("nimbus read me the news").expect(Verdict.ACT)
        s.silence(1.3)
        t0 = s.t
        s.tts("the markets opened higher today and the weather across the region is clear skies "
              "with light winds from the north and a high of twenty four", wake_gap=0.5)
        s.at(t0 + 1.5)
        s.say("stop", db=-14).expect((Verdict.INTERRUPT, Verdict.ACT), within_s=2.5)
        s.at(t0 + 9.0).silence(15.0)
        res, _ = self.check(s)

    def test_barge_in_stop_words_unenrolled(self):
        """Nobody enrolled: a bare "stop"/"ruko" cuts Nimbus off, and so does any barge word with the wake
        word ("nimbus wait", "nimbus hold on"). A bare "wait" needs the owner's voice (test below): a TV
        or a housemate saying "wait" must not silence it."""
        s = base("barge2")
        for cmd, word in (("nimbus read me the news", "ruko"), ("nimbus tell me a story", "nimbus wait"),
                          ("nimbus play the long story", "nimbus hold on")):
            s.say(cmd).expect(Verdict.ACT)
            s.silence(1.3)
            t0 = s.t
            s.tts("once upon a time there was a very long story about a router and a switch "
                  "that lived in a data centre far far away", wake_gap=0.5)
            s.at(t0 + 1.4)
            s.say(word, db=-14).expect((Verdict.INTERRUPT, Verdict.ACT), within_s=2.5)
            s.at(t0 + 8.5).silence(15.0)
        self.check(s)

    def test_barge_fast_path_knows_the_owner_voice(self):
        """The fast path asks the speaker stage whether it is the owner (so an enrolled owner can cut
        Nimbus off with "wait"); None when nobody is enrolled."""
        cap = Capture(locked=True)
        try:
            ctx = H.make_ctx(1)
            pipe = cap(ctx, None)
            pipe.start()
            self.addCleanup(pipe.stop)
            self.assertIsNotNone(pipe.barge.spk_fn)
            own = H.to_pcm(H.set_rms_db(H.synth_speech("wait a second please", "user"), -20))
            tv = H.to_pcm(H.set_rms_db(H.synth_speech("wait a second please", "tv"), -20))
            self.assertGreater(pipe.barge.spk_fn(own), 0.8)
            self.assertLess(pipe.barge.spk_fn(tv), 0.4)
            self.assertIsNone(pipe.barge.spk_fn(own[:2000]))          # too short to judge
        finally:
            cap.tmp.cleanup()
        plain = P.pipeline(H.make_ctx(2), None)
        plain.start()
        self.addCleanup(plain.stop)
        fn = plain.barge.spk_fn
        self.assertTrue(fn is None or fn(own) is None)

    def test_command_with_wake_word_during_tts_is_heard(self):
        s = base("over-tts")
        s.say("nimbus read me the news").expect(Verdict.ACT)
        s.silence(1.3)
        t0 = s.t
        s.tts("the markets opened higher today and the weather across the region is clear skies "
              "with light winds", wake_gap=0.5)
        s.at(t0 + 2.0)
        s.say("nimbus open chrome", db=-14).expect((Verdict.ACT, Verdict.INTERRUPT), text_has="chrome",
                                                   within_s=4.0)
        s.at(t0 + 9.0).silence(15.0)
        self.check(s)

    def test_command_while_task_running(self):
        s = base("task-cmd")
        s.task("running", dur=10.0)
        s.silence(2.0)
        s.say("nimbus cancel that").expect((Verdict.ACT, Verdict.INTERRUPT), text_has="cancel")
        s.silence(15.0)
        self.check(s)

    def test_hinglish_commands(self):
        s = base("hinglish")
        for c in ("nimbus kholo youtube", "nimbus awaaz kam karo", "nimbus mujhe time batao"):
            s.say(c, lang="hi").expect(Verdict.ACT)
            s.silence(12.0)
        self.check(s)

    def test_rapid_repeated_wake_words(self):
        s = base("rapid")
        for _ in range(5):
            s.say("nimbus", db=-20, dur=0.5).expect((Verdict.WAKE_ONLY, Verdict.IGNORE, Verdict.ACT))
            s.silence(1.0)
        s.say("nimbus nimbus nimbus open chrome").expect(Verdict.ACT, text_has="open chrome")
        s.silence(1.2)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(20.0)
        self.check(s)

    def test_wake_word_machine_gun_merges_into_one_utterance_and_still_acts(self):
        s = base("rapid-merge")
        for _ in range(5):
            s.say("nimbus", db=-20, dur=0.5)
            s.silence(0.15)
        s.say("nimbus nimbus nimbus open chrome")
        s.silence(0.2)
        s.say("nimbus what time is it")
        s.silence(20.0)
        res, pipe = run(s, 3)
        self.assertEqual(res.violations, [])
        self.assertTrue(any("open chrome" in d.text and d.verdict is Verdict.ACT for d in res.decisions),
                        [(d.verdict.value, d.text) for d in res.decisions])
        self.assertIn(res.final_phase, ("idle", "followup"))
        self.assertEqual([f for f in res.faults if f.stuck], [])

    def test_command_after_wake_word_pause(self):
        s = base("wake-pause")
        s.say("nimbus", db=-20)
        s.silence(1.2)
        s.say("open the downloads folder").expect(Verdict.ACT, text_has="downloads", within_s=12.0)
        s.silence(15.0)
        self.check(s)

    def test_command_during_low_snr_noise(self):
        s = H.Scenario("noisy", 5)
        s.noise(snr=10, color="pink")
        s.silence(1.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(3.0)
        s.say("nimbus play some jazz").expect(Verdict.ACT, text_has="jazz")
        s.silence(15.0)
        self.check(s)

    def test_ptt_survives_everything(self):
        s = base("ptt")
        s.ptt(2.5, "write a note about milk")
        s.silence(2.0)
        s.ptt(3.0, "remember to call the dentist", cancel=True)
        s.silence(2.0)
        s.ptt(0.2)                                                # accidental tap
        s.silence(2.0)
        s.say("nimbus what time is it").expect(Verdict.ACT, text_has="time")
        s.silence(15.0)
        res, _ = run(s, 3)
        self.assertEqual(res.violations, [], res.violations)
        self.assertIn(res.final_phase, ("idle", "followup"))

    # -- determinism and chaos -------------------------------------------------------
    def test_soak_is_reproducible(self):
        a = run(life_scenario(0.05, seed=4), seed=9)[0]
        b = run(life_scenario(0.05, seed=4), seed=9)[0]
        self.assertEqual([(round(d.t, 2), d.verdict, d.text) for d in a.decisions],
                         [(round(d.t, 2), d.verdict, d.text) for d in b.decisions])


class Chaos(unittest.TestCase):
    def test_chaos_on_the_real_pipeline_40_seeds(self):
        rep = H.chaos(seed=31, n=40, backends=P.pipeline)
        self.assertTrue(rep.ok, rep.summary())

    def test_chaos_pileup_five_injections_per_run(self):
        rep = H.chaos(seed=32, n=15, backends=P.pipeline, max_injections=5)
        self.assertTrue(rep.ok, rep.summary())

    def test_chaos_over_the_life_scenario(self):
        rep = H.chaos(life_scenario(0.04, seed=6), seed=33, n=10, backends=P.pipeline)
        self.assertTrue(rep.ok, rep.summary())


if __name__ == "__main__":
    unittest.main()
