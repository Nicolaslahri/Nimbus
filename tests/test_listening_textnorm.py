import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import random
import tempfile
import time
import unittest

from voice.listening import textnorm as tn


class NormTests(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(tn.norm("  Hello,   WORLD!! "), "hello world")
        self.assertEqual(tn.norm("don't stop"), "dont stop")
        self.assertEqual(tn.norm("Tel-Claude"), "tel claude")

    def test_emoji_and_notes(self):
        self.assertEqual(tn.norm("♪♪ Music \U0001F3B5 playing \U0001F600"), "music playing")
        self.assertEqual(tn.norm("♪"), "")
        self.assertEqual(tn.norm(""), "")

    def test_devanagari_danda_and_digits(self):
        self.assertEqual(tn.norm("ठहरो।"), "ठहरो")
        self.assertEqual(tn.norm("१२"), "12")

    def test_numbers(self):
        self.assertEqual(tn.norm("volume ten"), "volume 10")
        self.assertEqual(tn.norm("set timer twenty"), "set timer 20")
        self.assertEqual(tn.norm("ek minute ruko"), "1 minute ruko")
        self.assertEqual(tn.norm("एक मिनट"), "1 मिनट")
        self.assertEqual(tn.norm("तीन बार"), "3 बार")
        self.assertEqual(tn.norm("do it"), "do it")  # english 'do' untouched
        self.assertEqual(tn.norm("one", numbers=False), "one")
        self.assertEqual(tn.digits_to_words("set 5 and 12"), "set five and twelve")
        self.assertEqual(tn.digits_to_words("3", "hi"), "teen")
        self.assertEqual(tn.words_to_digits("do teen", ambiguous=True), "2 3")

    def test_nukta_equivalence(self):
        self.assertEqual(tn.norm("आवाज़"), tn.norm("आवाज"))

    def test_idempotent_property(self):
        rnd = random.Random(7)
        pool = list("abcXYZ \t\n.,!?'-_") + list("एकरुकोबस।ज़़्") + \
            ["♪", "\U0001F600", "́", "İ", "ß", "ﬁ", "①", "٣", "‍", "ek", " one ", "twenty"]
        for _ in range(3000):
            s = "".join(rnd.choice(pool) for _ in range(rnd.randint(0, 25)))
            for nums in (True, False):
                a = tn.norm(s, nums)
                self.assertEqual(tn.norm(a, nums), a, repr(s))

    def test_tokens(self):
        self.assertEqual(tn.tokens("Nimbus, open YouTube!"), ["nimbus", "open", "youtube"])
        self.assertEqual(tn.tokens("   "), [])


class ScriptTests(unittest.TestCase):
    def test_script(self):
        self.assertEqual(tn.script_of("open youtube"), "latin")
        self.assertEqual(tn.script_of("रुको"), "devanagari")
        self.assertEqual(tn.script_of("nimbus रुको"), "mixed")
        self.assertEqual(tn.script_of("123 !!"), "latin")
        self.assertEqual(tn.script_of(""), "latin")


class TranslitTests(unittest.TestCase):
    def test_command_words(self):
        for dev, rom in [("रुको", "ruko"), ("ठहरो", "ruko"), ("बस", "bas"), ("खोलो", "kholo"),
                         ("बंद", "band"), ("आवाज़", "awaaz"), ("कम", "kam"), ("एक मिनट", "ek minute"),
                         ("बंद करो", "band karo"), ("निम्बस", "nimbus")]:
            self.assertEqual(tn.translit_hi(dev), rom, dev)

    def test_mixed_passthrough(self):
        self.assertEqual(tn.translit_hi("Nimbus रुको please"), "nimbus ruko please")
        self.assertEqual(tn.translit_hi(""), "")

    def test_rule_fallback(self):
        self.assertEqual(tn.translit_hi("कमल"), "kamal")
        self.assertEqual(tn.translit_hi("गरम"), "garam")
        self.assertEqual(tn.translit_hi("कहाँ"), "kahaan")

    def test_rom_variants(self):
        self.assertTrue(tn.rom_variants("ruko") & tn.rom_variants("rukko"))
        self.assertTrue(tn.rom_variants("ruko") & tn.rom_variants("roko"))
        self.assertTrue(tn.rom_variants("awaaz") & tn.rom_variants("awaz"))
        self.assertTrue(tn.rom_variants("रुको") & tn.rom_variants("roko"))
        self.assertTrue(tn.rom_variants("bas") & tn.rom_variants("bass"))
        self.assertFalse(tn.rom_variants("ruko") & tn.rom_variants("kholo"))
        self.assertEqual(tn.rom_variants(""), set())


class FuzzyNameTests(unittest.TestCase):
    def test_mishears_match(self):
        for t in ["nimbus", "Nimbus!", "nimbas", "nimbos", "nembuz", "nim bus", "nimbuz", "निम्बस"]:
            self.assertGreaterEqual(tn.fuzzy_name(t), 0.78, t)
            self.assertTrue(tn.is_name(t), t)

    def test_unrelated_do_not(self):
        for t in ["hello", "bus", "number", "open", "youtube", "stop", "claude", ""]:
            self.assertLess(tn.fuzzy_name(t), 0.78, t)

    def test_common_words_near_name_do_not_wake(self):
        # TV/podcast words that Jaro-Winkler alone scored 0.85-0.92 against "nimbus"
        for t in ["numbers", "nimble", "nibbles", "newbies", "limbs", "nimbly", "minus", "nemesis", "numbness"]:
            self.assertFalse(tn.is_name(t), t)
        self.assertEqual(tn.fix_names("Nibia open youtube"), "Nimbus open youtube")  # table covers it

    def test_exact_is_one(self):
        self.assertEqual(tn.fuzzy_name("NIMBUS"), 1.0)

    def test_other_target(self):
        self.assertGreaterEqual(tn.fuzzy_name("claud", "claude"), 0.78)

    def test_jaro_winkler_sanity(self):
        self.assertAlmostEqual(tn.jaro_winkler("martha", "marhta"), 0.961, places=3)
        self.assertEqual(tn.jaro_winkler("", "a"), 0.0)


class OverlapTests(unittest.TestCase):
    def test_identical_and_disjoint(self):
        self.assertEqual(tn.overlap("open youtube", "Open YouTube!"), 1.0)
        self.assertLess(tn.overlap("open youtube", "what is the weather"), 0.4)
        self.assertEqual(tn.overlap("", "x"), 0.0)
        self.assertEqual(tn.overlap("", ""), 0.0)

    def test_partial_echo_of_tts(self):
        tts = "the weather today is sunny with a high of twenty degrees"
        self.assertGreaterEqual(tn.overlap("weather today is sunny", tts), 0.95)
        self.assertGreaterEqual(tn.overlap("the weather today is sunny with a high", tts), 0.9)

    def test_symmetric_ish(self):
        a, b = "the weather today is sunny", "weather today is sunny and warm"
        self.assertAlmostEqual(tn.overlap(a, b), tn.overlap(b, a), delta=0.15)
        self.assertAlmostEqual(tn.overlap(tn.norm(a), a), 1.0)

    def test_single_shared_token_downweighted(self):
        self.assertLess(tn.overlap("ok", "ok so what is the weather like today"), 0.6)

    def test_reordered(self):
        self.assertGreaterEqual(tn.overlap("youtube open", "open youtube"), 0.99)


class FixNamesTests(unittest.TestCase):
    def setUp(self):
        self.t = tn.load_names("/nonexistent/names.json")

    def f(self, s):
        return tn.fix_names(s, self.t)

    def test_nimbus(self):
        self.assertEqual(self.f("Nibia open youtube"), "Nimbus open youtube")
        self.assertEqual(self.f("hey nimbas stop"), "hey Nimbus stop")
        self.assertEqual(self.f("hey nim bus stop"), "hey Nimbus stop")
        self.assertEqual(self.f("निम्बस रुको"), "Nimbus रुको")

    def test_ask_claude(self):
        self.assertEqual(self.f("Tel-Claude to fix it"), "ask Claude to fix it")
        self.assertEqual(self.f("tell Claude to fix it"), "ask Claude to fix it")
        self.assertEqual(self.f("tell a claude hi"), "ask Claude hi")
        self.assertEqual(self.f("Teleglot summarize this"), "ask Claude summarize this")

    def test_lord_only_after_ask(self):
        self.assertEqual(self.f("ask Lord to help"), "ask Claude to help")
        self.assertEqual(self.f("lord of the rings"), "lord of the rings")
        self.assertEqual(self.f("praise the lord"), "praise the lord")

    def test_untouched(self):
        self.assertEqual(self.f("open the numbus file"), "open the Nimbus file")  # known mishear
        self.assertEqual(self.f("play some music"), "play some music")
        self.assertEqual(self.f(""), "")

    def test_user_file_extends(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "names.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump({"mishears": {"nimbuck": "Nimbus"}, "rules": [["\\bgpt four\\b", "GPT-4"], ["(bad", "x"]]}, fh)
            t = tn.load_names(p)
            self.assertEqual(tn.fix_names("nimbuck gpt four", t), "Nimbus GPT-4")
            self.assertEqual(tn.fix_names("nibia", t), "Nimbus")  # built-ins kept
            os.environ[tn.NAMES_ENV] = p
            try:
                self.assertEqual(tn.fix_names("nimbuck go"), "Nimbus go")
                time.sleep(0.01)
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write("{corrupt")
                os.utime(p, (time.time() + 5, time.time() + 5))
                self.assertEqual(tn.fix_names("nibia go"), "Nimbus go")  # corrupt -> built-ins
            finally:
                del os.environ[tn.NAMES_ENV]


class HintEchoTests(unittest.TestCase):
    def test_full_and_truncations(self):
        for s in ["Nimbus Claude ChatGPT Discord Spotify", "Nimbus Claude ChatGP", "Nimbus Claude ChatGPT Disc",
                  "nimbus claude", "Nimbus, Claude, ChatGPT.", "Nimbus Cla", "nimbus claude chatgpt discord spotify nimbus claude"]:
            self.assertEqual(tn.strip_hint_echo(s), ("", True), s)

    def test_not_echo(self):
        self.assertEqual(tn.strip_hint_echo("Nimbus"), ("Nimbus", False))
        self.assertEqual(tn.strip_hint_echo("Nimbus open Spotify"), ("Nimbus open Spotify", False))
        self.assertEqual(tn.strip_hint_echo("Nimbus Claude open"), ("Nimbus Claude open", False))
        self.assertEqual(tn.strip_hint_echo("claud nimbus"), ("claud nimbus", False))  # truncation only at end
        self.assertEqual(tn.strip_hint_echo(""), ("", False))
        self.assertEqual(tn.strip_hint_echo("Nimbus C"), ("Nimbus C", False))

    def test_custom_hints(self):
        self.assertTrue(tn.strip_hint_echo("alpha beta gam", hints=("alpha", "beta", "gamma"))[1])


class PerfTests(unittest.TestCase):
    def test_under_1ms_for_30_words(self):
        s = "nimbus please open youtube and play some relaxing music on spotify then tell claude to " \
            "summarize my unread email from the last two days and ruko बस बंद करो एक मिनट"
        cases = [lambda: tn.norm(s), lambda: tn.tokens(s), lambda: tn.script_of(s),
                 lambda: tn.translit_hi(s), lambda: tn.fix_names(s), lambda: tn.strip_hint_echo(s),
                 lambda: tn.fuzzy_name("nibia"), lambda: tn.overlap(s, s[::-1]),
                 lambda: tn.rom_variants("rukko")]
        for fn in cases:
            fn()
            best = min(self._time(fn) for _ in range(5))
            self.assertLess(best, 1.0, "%.3f ms" % best)

    @staticmethod
    def _time(fn, n=50):
        t = time.perf_counter()
        for _ in range(n):
            fn()
        return (time.perf_counter() - t) / n * 1000


if __name__ == "__main__":
    unittest.main()
