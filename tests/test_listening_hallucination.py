import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import tempfile
import unittest
from pathlib import Path

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening.core import ConvState, Segment, Transcript, Verdict, Word
from voice.listening.hallucination import (BAG_PATH, HallucinationFilter, find_loop, load_bag,
                                           norm, strip_hint_echo)


def ev(text, *, lp=-0.3, ns=0.02, comp=1.2, secs=1.5, wp=0.9, followup=False, feats=None,
       source="auto", vad_spans=None, hint=None):
    ctx = {}
    if vad_spans is not None:
        ctx["vad_spans"] = vad_spans
    if hint:
        ctx["hint"] = hint
    utt = T.make_utterance(secs=secs, source=source, ctx=ctx)
    e = T.make_evidence(utt, text, avg_logprob=lp, no_speech=ns, compression=comp,
                        word_p=wp, conv=ConvState(followup_open=followup),
                        feats=feats)
    return e


def new(**kw):
    f = HallucinationFilter(T.make_ctx(), **kw)
    return f


class Cases(unittest.TestCase):
    """Real log lines vs real commands."""

    HALL = [
        # text, kwargs
        ("Thank you.", dict(lp=-0.9, ns=0.5, secs=1.0)),
        ("Thank you very much.", dict(lp=-1.1, ns=0.65, secs=1.4)),
        ("Goodbye for Nibia.", dict(lp=-1.25, ns=0.7, secs=2.0, vad_spans=[(0.0, 0.5)])),
        ("Okay, uh...", dict(lp=-0.9, ns=0.4, secs=1.2)),
        ("Nimbus Claude ChatGP", dict(lp=-0.7, ns=0.3, secs=1.5)),
        ("Hmm.", dict(lp=-1.0, ns=0.5, secs=0.8)),
        ("Subtitles by the Amara.org community", dict(lp=-0.8, ns=0.5, secs=3.0)),
        ("you", dict(lp=-1.0, ns=0.4, secs=0.6)),
    ]
    REAL = [
        ("Workspace 1", dict(lp=-0.25, ns=0.02, secs=1.2)),
        ("Stop the song", dict(lp=-0.2, ns=0.01, secs=1.3)),
        ("Ask Claude what's next", dict(lp=-0.3, ns=0.02, secs=2.0)),
        ("Nimbus, open Spotify", dict(lp=-0.3, ns=0.02, secs=1.8)),
        ("Play some music", dict(lp=-0.35, ns=0.03, secs=1.6)),
        ("वॉल्यूम कम करो", dict(lp=-0.4, ns=0.05, secs=1.6)),
    ]

    def test_hallucinations_are_dropped(self):
        f = new()
        for text, kw in self.HALL:
            with self.subTest(text=text):
                fs = f.compute(ev(text, **kw))
                self.assertGreaterEqual(fs.values["hall.p"], 0.9, fs)
                self.assertEqual(fs.hard, (Verdict.IGNORE, "hallucination"))
                self.assertIn("hallucination", [r.code for r in fs.reasons])
                self.assertEqual(f.last_text, "")

    def test_real_commands_pass(self):
        f = new()
        for text, kw in self.REAL:
            with self.subTest(text=text):
                fs = f.compute(ev(text, **kw))
                self.assertLess(fs.values["hall.p"], 0.3, fs)
                self.assertIsNone(fs.hard)
                self.assertEqual(f.last_text, text)

    def test_hint_echo_reason_and_cleaned_text(self):
        f = new()
        fs = f.compute(ev("Nimbus Claude ChatGP", lp=-0.7, ns=0.3))
        self.assertIn("hint_echo", [r.code for r in fs.reasons])
        cleaned, n = strip_hint_echo("Nimbus Claude ChatGP", "Nimbus Claude ChatGPT Discord Spotify")
        self.assertEqual((cleaned, n), ("", 3))

    def test_single_hint_word_is_not_echo(self):
        for t in ("Nimbus", "Ask Claude what's next", "open Discord", "Nimbus open Spotify"):
            with self.subTest(t=t):
                self.assertEqual(strip_hint_echo(t, "Nimbus Claude ChatGPT Discord Spotify")[1], 0)

    def test_confident_two_word_hint_phrase_not_dropped(self):
        f = new()
        fs = f.compute(ev("Nimbus Spotify", lp=-0.15, ns=0.01))
        self.assertIsNone(fs.hard)


class WakeAndFollowup(unittest.TestCase):
    def test_wake_text_does_not_rescue_bare_prompt_echo(self):
        # the wake matcher sees "nimbus" inside the read-back; that is not a wake word
        f = new()
        fs = f.compute(ev("Nimbus Claude ChatGP", lp=-0.7, ns=0.3, feats={"wake.text": 1.0}))
        self.assertGreaterEqual(fs.values["hall.p"], 0.9)
        self.assertEqual(fs.hard, (Verdict.IGNORE, "hallucination"))

    def test_wake_text_blocks_hard_drop_and_keeps_text(self):
        f = new()
        fs = f.compute(ev("Nimbus open chrome", lp=-1.4, ns=0.7, feats={"wake.text": 1.0}))
        self.assertIsNone(fs.hard)
        self.assertEqual(f.last_text, "Nimbus open chrome")

    def test_repeated_stop_is_not_a_loop(self):
        f = new()
        fs = f.compute(ev("stop stop stop stop", lp=-0.3, ns=0.05))
        self.assertIsNone(fs.hard)
        self.assertNotIn("loop", [k for k, _ in f.last.layers])
        fs = f.compute(ev("you you you you", lp=-0.3, ns=0.05))
        self.assertIn("loop", [k for k, _ in f.last.layers])

    def test_ptt_and_barge_never_hard_dropped(self):
        f = new()
        for src in ("ptt", "barge"):
            fs = f.compute(ev("Thank you.", lp=-1.0, ns=0.6, secs=0.8, source=src))
            self.assertIsNone(fs.hard)

    def test_followup_thanks_passes(self):
        f = new()
        for t in ("Thanks", "Thank you", "okay", "yes", "no", "haan", "nahi", "theek hai", "ठीक है"):
            with self.subTest(t=t):
                fs = f.compute(ev(t, lp=-0.9, ns=0.45, secs=0.8, followup=True))
                self.assertIsNone(fs.hard)
                self.assertTrue(f.last_text)

    def test_followup_closed_thanks_confident_is_soft(self):
        f = new()
        fs = f.compute(ev("Thank you", lp=-0.2, ns=0.02, secs=2.0))
        self.assertIsNone(fs.hard)
        self.assertLess(fs.values["hall.p"], 0.9)

    def test_followup_open_does_not_save_real_hallucination(self):
        f = new()
        fs = f.compute(ev("Subtitles by the Amara.org community", lp=-1.0, ns=0.6, secs=3.0,
                          followup=True))
        self.assertEqual(fs.hard, (Verdict.IGNORE, "hallucination"))

    def test_followup_feature_flag_counts(self):
        f = new()
        fs = f.compute(ev("thanks", lp=-0.9, secs=0.7, feats={"conv.followup_open": 1.0}))
        self.assertIsNone(fs.hard)


class Metadata(unittest.TestCase):
    def test_compression_loop(self):
        f = new()
        fs = f.compute(ev("so so so so so so so so so so", lp=-1.0, comp=3.1, ns=0.3, secs=4.0))
        self.assertGreaterEqual(fs.values["hall.p"], 0.9)
        self.assertTrue(f.last.has("compression") and f.last.has("loop"))

    def test_compression_alone_is_soft(self):
        f = new()
        a = f.analyze(ev("Workspace one two three", comp=2.6, lp=-0.3))
        self.assertTrue(a.has("compression"))
        self.assertLessEqual(a.p, 0.5)

    def test_low_vad_overlap_feature(self):
        f = new()
        a = f.analyze(ev("Goodbye for Nibia", lp=-1.1, ns=0.5, secs=2.0, feats={"asr.vad_overlap": 0.2}))
        self.assertTrue(a.has("vad_overlap"))
        b = f.analyze(ev("Goodbye for Nibia", lp=-1.1, ns=0.5, secs=2.0, feats={"asr.vad_overlap": 0.95}))
        self.assertFalse(b.has("vad_overlap"))
        self.assertGreater(a.p, b.p)

    def test_low_vad_overlap_spans(self):
        f = new()
        a = f.analyze(ev("Stop the song", secs=1.5, vad_spans=[(0.0, 0.3)]))
        self.assertTrue(a.has("vad_overlap"))
        b = f.analyze(ev("Stop the song", secs=1.5, vad_spans=[(0.0, 1.5)]))
        self.assertFalse(b.has("vad_overlap"))

    def test_official_rule(self):
        f = new()
        self.assertTrue(f.analyze(ev("blah blah", ns=0.7, lp=-1.1)).has("no_speech"))
        self.assertFalse(f.analyze(ev("blah blah", ns=0.7, lp=-0.5)).has("no_speech"))
        self.assertFalse(f.analyze(ev("blah blah", ns=0.5, lp=-1.2)).has("no_speech"))

    def test_lp_floor_and_cps(self):
        f = new()
        self.assertTrue(f.analyze(ev("some words here", lp=-1.6)).has("lp_floor"))
        self.assertTrue(f.analyze(ev("a" * 100, secs=1.5, lp=-0.3)).has("cps_high"))
        self.assertTrue(f.analyze(ev("no way", secs=4.0, lp=-0.8)).has("cps_low"))
        self.assertFalse(f.analyze(ev("stop", secs=3.0, lp=-0.2)).has("cps_low"))

    def test_tiny_segment_and_word_probs(self):
        f = new()
        t = Transcript("ah", "en", 0.9, (Segment(0.0, 0.3, "ah", -0.9, 0.1, 1.0),), 50, 0.3)
        e = T.make_evidence(T.make_utterance(secs=0.3), None)
        e.tr = t
        self.assertTrue(f.analyze(e).has("tiny"))
        self.assertTrue(f.analyze(ev("one two three four", wp=0.1)).has("word_p"))

    def test_p_bounded_and_monotone(self):
        f = new()
        p0 = f.analyze(ev("Workspace 1")).p
        p1 = f.analyze(ev("Workspace 1", lp=-1.7)).p
        p2 = f.analyze(ev("Workspace 1", lp=-1.7, ns=0.8, comp=3.0)).p
        self.assertTrue(0 <= p0 < p1 < p2 <= 1)


class Special(unittest.TestCase):
    def test_empty_fast_path(self):
        f = new()
        for text in ("", "   "):
            fs = f.compute(ev(text))
            self.assertEqual(fs.hard, (Verdict.IGNORE, "empty"))
            self.assertEqual(fs.reasons[0].code, "empty")
        fs = f.compute(T.make_evidence(T.make_utterance(), None))
        self.assertIsNone(fs.hard)         # not decoded yet: no judgement

    def test_failed_decode_is_not_judged_empty(self):
        f = new()
        e = T.make_evidence(T.make_utterance(), "")
        e.tr = Transcript("", "en", 0.0, (), 0, 1.0, ok=False, err="timeout")
        self.assertIsNone(f.compute(e).hard)

    def test_lone_filler(self):
        f = new()
        for t in ("hmm", "um", "uh", "Uh..."):
            with self.subTest(t=t):
                self.assertTrue(f.analyze(ev(t, lp=-0.8, secs=0.7)).has("filler"))
        self.assertFalse(f.analyze(ev("okay")).has("filler"))
        self.assertFalse(f.analyze(ev("um open workspace two")).has("filler"))

    def test_music_tags(self):
        f = new()
        for t in ("[Music]", "(applause)", "♪♪", "♪ ♪ ♪"):
            with self.subTest(t=t):
                self.assertTrue(f.analyze(ev(t, lp=-0.9)).has("tag"))

    def test_repetition_detection(self):
        self.assertIsNone(find_loop("stop stop stop".split()))
        self.assertIsNone(find_loop("no no no".split()))
        self.assertIsNotNone(find_loop("you you you you".split()))
        self.assertIsNotNone(find_loop("see you see you see you".split()))
        self.assertIsNone(find_loop("open workspace one then workspace two".split()))

    def test_loop_text_collapsed(self):
        f = new()
        f.analyze(ev("play it you you you you you you", lp=-0.5))
        a = f.analyze(ev("play it you you you you you you", lp=-0.5))
        self.assertIn("loop", dict(a.layers))

    def test_trailing_hallucinated_segment_stripped(self):
        f = new()
        segs = (
            Segment(0.0, 1.2, "Workspace 1.", -0.2, 0.02, 1.1),
            Segment(1.2, 2.0, "Thank you.", -1.0, 0.7, 1.0),
        )
        t = Transcript("Workspace 1. Thank you.", "en", 0.9, segs, 100, 2.0)
        e = T.make_evidence(T.make_utterance(secs=2.0), None)
        e.tr = t
        a = f.analyze(e)
        self.assertEqual(a.text, "Workspace 1.")
        self.assertEqual(a.dropped_segments, 1)
        self.assertIsNone(a.hard)

    def test_bag_whole_utterance_only(self):
        f = new()
        self.assertFalse(f.analyze(ev("thank you but first open workspace two", lp=-0.9)).has("bag"))
        self.assertTrue(f.analyze(ev("thank you", lp=-0.9)).has("bag"))

    def test_learned_phrases(self):
        f = new()
        e = ev("goodnight moon", lp=-0.6, secs=1.2)
        self.assertFalse(f.analyze(e).has("bag"))
        self.assertTrue(f.add_phrase("Goodnight, moon!"))
        self.assertTrue(f.analyze(e).has("bag"))
        self.assertTrue(f.remove_phrase("goodnight moon"))
        self.assertFalse(f.analyze(e).has("bag"))

    def test_learned_file_reload(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ctx = T.make_ctx(dirs=C.Dirs.under(root))
            (root / "data").mkdir()
            (root / "data" / "halluc_learned.json").write_text(json.dumps(["my tv jingle"]), encoding="utf-8")
            f = HallucinationFilter(ctx)
            self.assertTrue(f.analyze(ev("My TV jingle", lp=-0.8)).has("bag"))

    def test_missing_ctx_and_bad_input_never_raise(self):
        f = HallucinationFilter(None)
        self.assertIsInstance(f.compute(ev("hello there")), C.FeatureSet)
        self.assertEqual(f.compute(None).values, {})      # garbage in -> no features, no raise
        self.assertEqual(f.counters["errors"], 1)


class Data(unittest.TestCase):
    def test_bag_file(self):
        d = json.loads(BAG_PATH.read_text(encoding="utf-8"))
        bag = load_bag()
        self.assertGreaterEqual(len(d["phrases"]), 60)
        for p in ("thank you", "thanks for watching", "subtitles by the amara.org community",
                  "please subscribe", "bye", "you", "धन्यवाद", "dhanyavad", "dekhne ke liye shukriya"):
            self.assertIn(norm(p), bag)
        self.assertEqual(bag, frozenset(norm(x) for x in d["phrases"]))

    def test_bag_fallback(self):
        self.assertIn("thank you", load_bag(Path("/nonexistent/bag.json")))

    def test_norm(self):
        self.assertEqual(norm("Don't  STOP!!"), "don t stop")
        self.assertEqual(norm("धन्यवाद!"), "धन्यवाद")

    def test_provider_contract(self):
        f = C.build("hallucination", T.make_ctx())
        self.assertIsInstance(f, C.FeatureProvider)
        f.start(T.make_ctx())
        fs = f.compute(ev("Stop the song"))
        for k in fs.values:
            self.assertIn(k, C.FEATURE_SET)
        self.assertTrue(f.health().ok)


if __name__ == "__main__":
    unittest.main()
