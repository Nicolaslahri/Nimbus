"""Simple spoken commands must pass the listening gate on the first try, and fast.

The old build acted on "click this, play, pause, volume"; the gate later dropped click phrases
(no click verb, "walk-in"/"log in" read as a dangling preposition) and Devanagari loanwords
(पॉज, वॉल्यूम 30). Every phrase here is said once, in ACTIVE mode, with no wake word."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),) if _p not in _sys.path]  # noqa: E402
import time
import unittest
from pathlib import Path

from voice.listening import core as C
from voice.listening import lexical as L
from voice.listening import testing as T
from voice.listening.addressee import Addressee
from voice.listening.core import Mode, Verdict

ROOT = Path(__file__).resolve().parent.parent

ACT = [
    "click on add a walk-in", "click on the sign-in", "click log in", "click the sign in", "click on log-in",
    "click on the plus", "click on opt in", "click here", "click the second one", "tap the menu",
    "play", "pause", "resume", "volume 50", "volume up", "next video", "go back", "go back to YouTube",
    "play the borg video", "close chrome", "close the terminal", "open youtube", "scroll up", "scroll down",
    "skip ad", "mute", "unmute",
    "पॉज", "वॉल्यूम 30", "ओपन यूट्यूब", "स्क्रॉल अप",
]
NOT_ACT = ["and that is why the president said", "he said click on the link", "I was like click the thing"]


def decide(text):
    f = L.analyze(text)
    f.update({"asr.avg_logprob": -0.4, "asr.nwords": float(len(text.split())), "asr.dur": 1.5, "ctx.headset": 1.0})
    utt = T.make_utterance(1, secs=1.5, source="auto")
    ev = T.make_evidence(utt, text, mode=Mode.ACTIVE, feats=f)
    return Addressee(providers=(), cfg=C.Config()).decide(ev)


class SimpleCommandsPass(unittest.TestCase):
    def test_each_command_acts_once(self):
        bad = {t: (decide(t).verdict.value, round(decide(t).p, 2)) for t in ACT if decide(t).verdict != Verdict.ACT}
        self.assertEqual(bad, {})

    def test_chatter_still_ignored(self):
        for t in NOT_ACT:
            self.assertNotEqual(decide(t).verdict, Verdict.ACT, t)

    def test_click_target_ending_in_preposition_is_not_incomplete(self):
        for t in ("click on add a walk-in", "click log in", "click on the plus", "click on opt in"):
            self.assertLess(L.analyze(t)["lex.incomplete"], 0.5, t)

    def test_other_dangling_prepositions_still_incomplete(self):
        for t in ("open the", "go to the", "play the song in"):
            self.assertGreaterEqual(L.analyze(t)["lex.incomplete"], 0.6, t)

    def test_devanagari_numbers_and_loanwords(self):
        self.assertGreaterEqual(L.analyze("वॉल्यूम ३०")["lex.cmd"], 0.7)
        self.assertGreaterEqual(L.analyze("वॉल्यूम 30")["lex.cmd"], 0.7)
        self.assertLess(L.analyze("पॉज")["lex.incomplete"], 0.5)

    def test_gate_is_fast(self):
        decide("play")  # warm the lexicon cache
        t0 = time.perf_counter()
        for t in ACT:
            decide(t)
        per = (time.perf_counter() - t0) * 1000 / len(ACT)
        self.assertLess(per, 80.0, f"gate took {per:.1f} ms per phrase")


class ShellReplaceIsNotFailure(unittest.TestCase):
    """shell.qml cannot load offscreen (Quickshell); check the wiring in the source."""
    src = (ROOT / "shell" / "shell.qml").read_text(encoding="utf-8")

    def test_stop_marks_replace_when_a_request_is_queued(self):
        self.assertIn('cmd: "stop", replace: root.queued !== ""', self.src)

    def test_exit_of_replaced_run_is_a_stop_not_a_failure(self):
        self.assertIn('if (root.queued !== "" && (oc === "failed" || oc === "timeout")) oc = "stopped"', self.src)
        i = self.src.index('root.queued = d.request')
        self.assertLess(i, self.src.index('root.stop()', i), "queued must be set before stop()")


if __name__ == "__main__":
    unittest.main()
