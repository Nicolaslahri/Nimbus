import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import time
import unittest
from pathlib import Path

from voice.listening import lexical as L
from voice.listening import testing as T
from voice.listening.core import ConvState, FeatureProvider, Mode, build

NAMES = L._Set(["priya", "rahul"])


def A(text, conv=None):
    return L.analyze(text, conv, names=NAMES)


class Lexicons(unittest.TestCase):
    def test_files_have_enough_entries_and_parse(self):
        for lang in ("en", "hi"):
            d = json.loads((L.DATA_DIR / f"lexicon_{lang}.json").read_text("utf-8"))
            self.assertGreaterEqual(sum(len(v) for v in d.values()), 150, lang)
            for k in L._CATS:
                self.assertIn(k, d, f"{lang}:{k}")

    def test_loaded_and_load_never_raises(self):
        self.assertTrue(L._default_lexicon().loaded)
        self.assertEqual(L.load_lexicon("xx", Path("/nonexistent/x.json")), {})
        lx = L.Lexicon({}, {})          # empty lexicon: degraded but usable
        self.assertFalse(lx.loaded)
        self.assertEqual(L.analyze("open chrome", lexicon=lx)["lex.cmd"], 0.0)

    def test_tokenize_devanagari_and_apostrophe(self):
        self.assertEqual(L.tokenize("What’s up, Bro?"), ["what's", "up", "bro"])
        self.assertEqual(L.tokenize("गाना चलाओ"), ["गाना", "चलाओ"])
        self.assertEqual(L.tokenize(""), [])


class Command(unittest.TestCase):
    HIGH = ["Can you open Chrome", "open chrome", "pause the music", "play despacito", "workspace 1",
            "liked songs", "next section", "chrome", "spotify", "stop", "turn it off",
            "set a timer for 5 minutes", "hey nimbus play music", "what's the weather",
            "go ahead", "volume up", "tell me a joke", "switch to workspace 3",
            "youtube kholo", "volume kam karo", "gaana laga do", "pause karo", "dobara chalao",
            "kya time hua", "aaj ka mausam kaisa hai", "mujhe gaana sunna hai", "ruko",
            "could you please close the window", "next", "show me my calendar"]
    LOW = ["Can you believe it", "Yeah, he does", "Read the room", "I think we should go",
           "that was crazy", "he said he would open the door", "what are you doing here",
           "I'm gonna go to the store", "we should play it again", "Thank you for watching",
           "she is a very nice person", "woh kal aaya tha", "usne kaha tha", "maine bola tha na",
           "it was a dark and stormy night", "let me see", "what do you think"]

    def test_positive(self):
        for t in self.HIGH:
            with self.subTest(t):
                self.assertGreaterEqual(A(t)["lex.cmd"], 0.6, A(t))

    def test_negative(self):
        for t in self.LOW:
            with self.subTest(t):
                self.assertLess(A(t)["lex.cmd"], 0.5, A(t))

    def test_entity_beats_bare_verb(self):
        self.assertGreater(A("can you open chrome")["lex.cmd"], A("can you open it up")["lex.cmd"] - 0.01)
        self.assertGreater(A("can you open chrome")["lex.cmd"], A("can you believe it")["lex.cmd"] + 0.5)
        self.assertGreater(A("go to workspace 2")["lex.cmd"], A("go to hell")["lex.cmd"])

    def test_long_text_penalised_not_hard_capped(self):
        long = "open chrome " + "and then something something " * 6
        self.assertGreater(len(L.tokenize(long)), L.SOFT_WORD_CAP)
        self.assertLess(A(long)["lex.cmd"], A("open chrome")["lex.cmd"])
        self.assertGreater(A(long)["lex.cmd"], 0.0)

    def test_assistant_name_boost(self):
        self.assertGreaterEqual(A("nimbus open chrome")["lex.cmd"], A("open chrome")["lex.cmd"])

    def test_devanagari(self):
        self.assertGreaterEqual(A("गाना चलाओ")["lex.cmd"], 0.5)
        self.assertGreaterEqual(A("रुको")["barge.word"], 0.9)


class Question(unittest.TestCase):
    def test_question(self):
        for t in ["what time is it?", "kya tum free ho", "how does that work", "is it raining?", "kaun hai"]:
            with self.subTest(t):
                self.assertGreaterEqual(A(t)["lex.question"], 0.5)
        for t in ["open chrome", "he went home", "play music"]:
            with self.subTest(t):
                self.assertLess(A(t)["lex.question"], 0.3)

    def test_question_mark_boosts(self):
        self.assertGreater(A("what time is it?")["lex.question"], A("what time is it")["lex.question"])


class OtherAddressee(unittest.TestCase):
    HIGH = ["hey priya", "hey priya can you pass me that", "mom can you pass the salt", "bro open the door",
            "guys look at this", "you know what i mean", "he said he was coming", "she told me yesterday",
            "la la la la", "na na na na hey hey", "haha", "oh my god", "lol", "wow",
            "yeah yeah yeah yeah yeah yeah yeah", "are you ok", "arre yaar kya kar raha hai",
            "usne kaha tha ki woh aayega", "bhai chai pilo", "rahul come here", "didi khana kha lo",
            "go go go", "i love you", "tune kya kiya"]
    LOW = ["open chrome", "nimbus play music", "can you open chrome", "pause the music", "workspace 1",
           "volume kam karo", "hey nimbus what's the weather", "next song", "stop"]

    def test_positive(self):
        for t in self.HIGH:
            with self.subTest(t):
                self.assertGreaterEqual(A(t)["lex.other_addressee"], 0.5, A(t))

    def test_negative(self):
        for t in self.LOW:
            with self.subTest(t):
                self.assertLess(A(t)["lex.other_addressee"], 0.4, A(t))

    def test_names_file_and_assistant_exclusion(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "names.json"
            p.write_text(json.dumps({"names": ["Zubin", "Nimbus"]}), encoding="utf-8")
            prov = L.LexicalProvider(names_path=p)
            ev = T.make_evidence(text="hey zubin look at this")
            self.assertGreaterEqual(prov.compute(ev).values["lex.other_addressee"], 0.8)
            ev = T.make_evidence(text="hey nimbus look at this")
            self.assertLess(prov.compute(ev).values["lex.other_addressee"], 0.3)
            p.write_text("not json", encoding="utf-8")
            prov.reload()                                   # corrupt file must not raise
            self.assertEqual(prov.compute(T.make_evidence(text="open chrome")).values["lex.cmd"] >= 0.6, True)

    def test_command_to_assistant_damps_other(self):
        self.assertLess(A("stop")["lex.other_addressee"], 0.2)
        self.assertLess(A("play music bhai")["lex.other_addressee"], 0.45)

    def test_soft_exclaim_is_weak(self):
        self.assertLess(A("thank you")["lex.other_addressee"], 0.4)
        self.assertGreater(A("haha")["lex.other_addressee"], 0.8)


class Incomplete(unittest.TestCase):
    HIGH = ["open chrome and", "go to", "switch to the", "play the", "um", "and", "aur", "hmm so",
            "I think that we should", "open", "mujhe ek", "usne kaha ki", "play something...", "chrome ko"]
    LOW = ["open chrome", "stop", "next", "workspace 1", "pause the music", "gaana laga do",
           "volume kam karo", "turn it off", "turn it on", "play it", "yes please", "chrome", "go back"]

    def test_incomplete(self):
        for t in self.HIGH:
            with self.subTest(t):
                self.assertGreaterEqual(A(t)["lex.incomplete"], 0.55, A(t))

    def test_complete(self):
        for t in self.LOW:
            with self.subTest(t):
                self.assertLess(A(t)["lex.incomplete"], 0.5, A(t))

    def test_empty_is_incomplete(self):
        self.assertEqual(A("")["lex.incomplete"], 1.0)
        self.assertEqual(A("   ...")["lex.incomplete"], 1.0)

    def test_bare_wake_is_not_incomplete(self):
        self.assertLess(A("hey nimbus")["lex.incomplete"], 0.2)


class Continuation(unittest.TestCase):
    def conv(self, **kw):
        base = dict(followup_open=True, since_reply_s=3.0, last_text="play some jazz",
                    last_reply="Playing jazz on Spotify. Anything else?")
        base.update(kw)
        return ConvState(**base)

    def test_pronouns_and_adverbs(self):
        for t in ["louder", "turn it up", "again", "usko band karo", "also play blues", "one more",
                  "what about blues", "make it quieter", "wapas se chalao", "that one"]:
            with self.subTest(t):
                self.assertGreaterEqual(A(t, self.conv())["lex.continuation"], 0.5)

    def test_ordinal_list_reply(self):
        c = self.conv(last_reply="I found 3 songs: Blue, Green, Red. Which one?", pending_q=True)
        self.assertGreaterEqual(A("the second one", c)["lex.continuation"], 0.85)

    def test_pending_yes_no(self):
        c = self.conv(pending_q=True)
        self.assertGreaterEqual(A("yes", c)["lex.continuation"], 0.9)
        self.assertGreaterEqual(A("haan", c)["lex.continuation"], 0.9)
        self.assertEqual(A("yes", ConvState())["lex.continuation"], 0.0)

    def test_shared_entities(self):
        self.assertGreater(A("spotify volume", self.conv())["lex.continuation"], 0.5)
        self.assertEqual(A("random sentence about cats", self.conv())["lex.continuation"], 0.0)

    def test_no_context_no_continuation(self):
        for t in ["turn it up", "again", "louder", "usko band karo"]:
            self.assertEqual(A(t, ConvState())["lex.continuation"], 0.0, t)

    def test_open_window_scores_higher_and_decays(self):
        open_ = A("louder", self.conv())["lex.continuation"]
        closed = A("louder", self.conv(followup_open=False, since_reply_s=50))["lex.continuation"]
        late = A("louder", self.conv(since_reply_s=40))["lex.continuation"]
        self.assertGreater(open_, closed)
        self.assertGreater(open_, late)

    def test_unrelated_new_command_is_command_not_continuation(self):
        r = A("open chrome", self.conv())
        self.assertGreater(r["lex.cmd"], 0.8)
        self.assertEqual(r["lex.continuation"], 0.0)


class Barge(unittest.TestCase):
    def test_barge(self):
        for t in ["stop", "wait", "hold on", "ruko", "bas", "never mind", "stop talking", "wait wait",
                  "nimbus stop", "stop the music"]:
            with self.subTest(t):
                self.assertGreaterEqual(A(t)["barge.word"], 0.9)
        for t in ["open chrome", "he waited for hours", "what is the weather"]:
            with self.subTest(t):
                self.assertLess(A(t)["barge.word"], 0.5)

    def test_extra_words_from_config(self):
        self.assertEqual(L.analyze("abracadabra", extra_barge=("abracadabra",))["barge.word"], 1.0)


class Provider(unittest.TestCase):
    def test_registered_and_protocol(self):
        ctx = T.make_ctx()
        prov = build("lexical", ctx)
        self.assertIsInstance(prov, L.LexicalProvider)
        self.assertIsInstance(prov, FeatureProvider)
        prov.start(ctx)
        self.assertTrue(prov.health().ok)
        prov.reset()
        prov.stop()

    def test_compute_features_and_reasons(self):
        prov = L.LexicalProvider(names=["Priya"])
        fs = prov.compute(T.make_evidence(text="can you open chrome"))
        self.assertGreaterEqual(fs.values["lex.cmd"], 0.8)
        self.assertIsNone(fs.hard)
        self.assertIn("cmd_like", [r.code for r in fs.reasons])
        for k in fs.values:
            self.assertIn(k, __import__("voice.listening.core", fromlist=["x"]).FEATURE_SET)
            self.assertTrue(0.0 <= fs.values[k] <= 1.0)
        fs = prov.compute(T.make_evidence(text="hey priya look at this"))
        self.assertIn("other_addressee", [r.code for r in fs.reasons])
        fs = prov.compute(T.make_evidence(text="open chrome and"))
        self.assertIn("incomplete", [r.code for r in fs.reasons])
        fs = prov.compute(T.make_evidence(text="stop"))
        self.assertIn("barge_word", [r.code for r in fs.reasons])

    def test_no_transcript_or_empty_text(self):
        prov = L.LexicalProvider()
        fs = prov.compute(T.make_evidence())               # tr is None
        self.assertEqual(fs.values["lex.incomplete"], 1.0)
        self.assertIn("empty", [r.code for r in fs.reasons])

    def test_conv_state_flows_through_evidence(self):
        prov = L.LexicalProvider()
        conv = ConvState(followup_open=True, since_reply_s=2.0, last_text="play jazz", last_reply="ok playing")
        fs = prov.compute(T.make_evidence(text="louder", conv=conv))
        self.assertGreaterEqual(fs.values["lex.continuation"], 0.7)

    def test_never_raises(self):
        prov = L.LexicalProvider()
        fs = prov.compute(object())                          # garbage evidence
        self.assertEqual(fs.values, {})
        self.assertEqual(prov.counters["errors"], 1)

    def test_hindi_lang_transcript(self):
        prov = L.LexicalProvider()
        fs = prov.compute(T.make_evidence(text="youtube kholo", lang="hi"))
        self.assertGreaterEqual(fs.values["lex.cmd"], 0.8)

    def test_injected_barge_matcher(self):
        prov = L.LexicalProvider(barge_fn=lambda t: t == "zork")
        self.assertEqual(prov.compute(T.make_evidence(text="zork")).values["barge.word"], 1.0)
        bad = L.LexicalProvider(barge_fn=lambda t: 1 / 0)       # a broken matcher never raises
        self.assertEqual(bad.compute(T.make_evidence(text="open chrome")).values["barge.word"], 0.0)

    def test_config_barge_words_used(self):
        from voice.listening.core import Config
        cfg = Config()
        cfg.barge.words = ("zork",)
        ctx = T.make_ctx(cfg)
        prov = L.LexicalProvider(ctx)
        fs = prov.compute(T.make_evidence(text="zork"))
        self.assertEqual(fs.values["barge.word"], 1.0)


class Speed(unittest.TestCase):
    def test_under_5ms_p99(self):
        conv = ConvState(followup_open=True, last_text="play some jazz", last_reply="Playing jazz.")
        texts = ["can you open chrome and then play some music for me please", "he said he was coming over",
                 "volume kam karo", "la la la la la la", "x " * 60]
        times = []
        for _ in range(60):
            for t in texts:
                t0 = time.perf_counter()
                L.analyze(t, conv, names=NAMES)
                times.append(time.perf_counter() - t0)
        times.sort()
        self.assertLess(times[int(len(times) * 0.99)], 0.005)


if __name__ == "__main__":
    unittest.main()
