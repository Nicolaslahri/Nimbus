"""Regression: always-listening must act on a clear command / presence check without the
wake word when the user is alone, using the pipeline exactly as listen.py builds it."""
import io
import contextlib
import unittest

from voice.listening import lexical as L
from voice.listening import pipeline as P
from voice.listening.addressee import fuse, sigmoid
from voice.listening.config import Config
from voice.listening.core import (ConvState, Evidence, Mode, Segment, Transcript,
                                  Utterance, Verdict)


def _built():
    pl = P.build(Config(), backends={"minimal": True})
    return pl, dict(pl.providers)["lexical"]


def _ev(pl, text, lp=-0.45, lang_p=0.95):
    utt = Utterance(1, 0.0, 1.5, b"", 0, "auto", {}, {})
    seg = Segment(0.0, 1.5, text, lp, 0.0, 1.0)
    tr = Transcript(text, "en", lang_p, (seg,), 100, 1.5)
    ev = Evidence(utt, tr, pl._conv(), Mode.ACTIVE if hasattr(Mode, "ACTIVE") else pl._mode(), {})
    for k, v in pl._asr_feats(utt, tr).items():
        ev.feats.setdefault(k, v)
    pl._run_providers(ev)               # exactly what _decide does before addressee.decide
    return ev


class AlonePipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pl, cls.lex = _built()

    def feats(self, text, **kw):
        ev = _ev(self.pl, text, **kw)
        fs = self.pl._run_providers(ev)
        self.assertEqual(self.lex.counters["errors"], 0)
        return ev, fs.values

    def test_lexical_features_in_built_pipeline(self):
        for t in ("open google dot com", "Open Google.com", "OpenGoogle.com", "open firefox"):
            self.assertGreater(self.feats(t)[1]["lex.cmd"], 0.5, t)
        self.assertGreater(self.feats("can you hear me")[1]["lex.question"], 0.5)
        self.assertLess(self.feats("Can you hear me?")[1]["lex.incomplete"], 0.3)

    def test_clear_command_acts_without_wake_word_even_with_middling_asr(self):
        for t in ("open google dot com", "OpenGoogle.com", "open firefox"):
            for lp, lang_p in ((-0.45, 0.95), (-1.0, 0.58)):
                ev = _ev(self.pl, t, lp=lp, lang_p=lang_p)
                d = self.pl.addressee.decide(ev)
                self.assertEqual(d.verdict, Verdict.ACT, (t, lp, d.p))

    def test_presence_check_gets_a_reply_when_alone(self):
        for t in ("can you hear me", "Can you hear me?", "are you there", "hello nimbus",
                  "Hello, how are you?"):
            d = self.pl.addressee.decide(_ev(self.pl, t))
            self.assertIn(d.verdict, (Verdict.ACT, Verdict.WAKE_ONLY), (t, d.verdict, d.p))

    def test_chatter_still_ignored(self):
        for t in ("I don't think anything is going on.", "It's a hard thing to say", "then he said no"):
            d = self.pl.addressee.decide(_ev(self.pl, t))
            self.assertEqual(d.verdict, Verdict.IGNORE, (t, d.p))

    def test_not_alone_no_boost(self):
        f = {"lex.cmd": 0.9, "ctx.media": 1.0, "ctx.headset": 0.0, "asr.avg_logprob": -1.0, "hall.p": 0.12}
        _, terms = fuse(f)
        self.assertNotIn("solo", [t for t, _, _ in terms])

    def test_reasons_only_list_terms_that_moved_the_score(self):
        d = self.pl.addressee.decide(_ev(self.pl, "open firefox"))
        self.assertTrue(d.reasons)
        for r in d.reasons:
            if r.stage == "fusion":
                self.assertGreaterEqual(abs(r.weight), 0.005, r)


class LexicalNeverSilent(unittest.TestCase):
    def test_first_exception_is_logged_once(self):
        lex = L.LexicalProvider()
        lex._assistant = 5                  # not iterable: analyze() raises inside compute()
        ev = Evidence(Utterance(1, 0, 1, b"", 0, "auto", {}, {}),
                      Transcript("open x", "en", 1.0, (), 1, 1.0), ConvState(), Mode.ACTIVE
                      if hasattr(Mode, "ACTIVE") else None, {})
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf), self.assertLogs("nimbus.listening", "WARNING"):
            lex.compute(ev)
            lex.compute(ev)
        self.assertEqual(lex.counters["errors"], 2)
        self.assertEqual(buf.getvalue().count("lexical provider failed"), 1)


if __name__ == "__main__":
    unittest.main()


class AloneCommandActs(unittest.TestCase):
    """Owner report 2026-12-20: clear commands said alone were asked back or dropped ("Open YouTube" p 0.57)."""

    def test_clear_command_alone_acts(self):
        from voice.listening.addressee import Addressee
        from voice.listening import core as C
        from voice.listening.core import Verdict, Mode
        from tests import test_listening_addressee as TA
        d, _ = TA.run("open youtube", {"lex.cmd": 0.5, "asr.avg_logprob": -0.4})
        self.assertEqual(d.verdict, Verdict.ACT)

    def test_command_with_media_still_asks(self):
        from voice.listening.core import Verdict
        from tests import test_listening_addressee as TA
        d, _ = TA.run("open youtube", {"lex.cmd": 0.5, "asr.avg_logprob": -0.4, "ctx.media": 1.0})
        self.assertNotEqual(d.verdict, Verdict.ACT)


class VoiceControlPhrases(unittest.TestCase):
    """Owner report 2026-12-20: "talk to me" was dropped three times as incomplete and too short."""

    def test_talk_to_me_is_a_complete_command(self):
        from voice.listening import lexical as L
        for t in ("talk to me", "Talk to me.", "stop talking", "Nimbus, speak faster"):
            f = L.analyze(t)
            self.assertGreaterEqual(f["lex.cmd"], 0.9, t)
            self.assertEqual(f["lex.incomplete"], 0.0, t)


class AgainStillActs(unittest.TestCase):
    def test_open_youtube_again_alone_acts(self):
        from voice.listening.core import Verdict
        from tests import test_listening_addressee as TA
        d, _ = TA.run("Open YouTube again", {"lex.cmd": 0.5, "lex.other_addressee": 0.35, "lex.continuation": 0.39,
                                              "asr.avg_logprob": -0.1, "hall.p": 0.12, "ctx.headset": 1.0})
        self.assertEqual(d.verdict, Verdict.ACT)
