"""Hinglish rewriter for After Effects: the phrase table, English no-op, Devanagari, number words, idempotence, timing."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import os
import time
import unittest

import ae  # noqa: F401  (loads every module, which registers the rewriter and all commands)
from ae import core, hinglish as H
from ae.core import match, run_command

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "ae_hinglish.tsv")


def rows():
    out = []
    with open(FIXTURE, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip() or line.startswith("#"):
                continue
            phrase, english, command = line.rstrip("\n").split("\t")
            out.append((phrase, english, command))
    return out


def registered() -> set:
    return {c.name for c in core.COMMANDS}


def route(text):
    m = match(text)
    return m[0].name if m else None


class Registration(unittest.TestCase):
    def test_one_rewriter_registered(self):
        self.assertEqual(sum(1 for r in core.REWRITERS if r is H.rewrite), 1)

    def test_only_command_is_hinglish_examples(self):
        names = [c.name for c in core.COMMANDS if c.module.endswith("hinglish")]
        self.assertEqual(names, ["hinglish_examples"])
        cmd, slots = match("hinglish examples")
        self.assertEqual(cmd.name, "hinglish_examples")
        out = run_command(cmd, slots)
        self.assertIn("Hinglish", out)
        self.assertIn("logo ko bada karo", out)


class Table(unittest.TestCase):
    def test_fixture_size(self):
        self.assertGreaterEqual(len(rows()), 150)

    def test_english_column(self):
        for phrase, english, _ in rows():
            with self.subTest(phrase=phrase):
                self.assertEqual(H.to_english(phrase), english)

    def test_routes_to_command(self):
        have, ran, skipped = registered(), 0, 0
        for phrase, english, command in rows():
            if command == "-":
                continue
            if command not in have:
                skipped += 1                                        # that module is not in the tree yet
                continue
            ran += 1
            with self.subTest(phrase=phrase, command=command):
                self.assertEqual(route(phrase), command)
        self.assertGreater(ran + skipped, 100)

    def test_spec_examples(self):
        for phrase, want in [
            ("logo ko bada karo", "make the logo bigger"),
            ("null se parent karo", "parent these to a null"),
            ("title ke neeche underline lagao", "draw an underline under the title"),
            ("2 second me", "over 2 seconds"),
            ("10 frame aage", "forward 10 frames"),
            ("premiere me bhej do", "send to premiere"),
            ("thoda aur", "a bit more"),
            ("thoda kam", "a bit less"),
            ("wapas", "undo"),
            ("pehle jaisa", "undo"),
            ("ek baar aur", "again"),
            ("dobara", "again"),
            ("phir se", "again"),
        ]:
            with self.subTest(phrase=phrase):
                self.assertEqual(H.to_english(phrase), want)

    def test_verb_mappings(self):
        for phrase, want in [
            ("isko chhota karo", "make it smaller"), ("isko dheere karo", "make it slower"), ("isko tez karo", "make it faster"),
            ("isko hata do", "delete this layer"), ("isko nikal do", "delete this layer"), ("isko delete karo", "delete this layer"),
            ("isme glow laga do", "add glow"), ("isme glow daal do", "add glow"), ("isme glow add karo", "add glow"),
            ("safe zones chhupa do", "hide safe zones"), ("safe zones dikhao", "show safe zones"),
            ("isko upar le jao", "move it up"), ("isko neeche le jao", "move it down"),
            ("isko left le jao", "move it left"), ("isko right le jao", "move it right"),
            ("isko 90 degree ghumao", "rotate it 90 degrees"), ("agla layer", "next layer"), ("pichla layer", "previous layer"),
            ("sab layers select karo", "select all layers"), ("render kar do", "render this comp"),
            ("ek null banao", "make a null"),
        ]:
            with self.subTest(phrase=phrase):
                self.assertEqual(H.to_english(phrase), want)

    def test_spelling_variants_fold(self):
        want = "make the logo bigger"
        for v in ["karo", "kar do", "kardo", "kr do", "kro", "kijiye", "karna", "kariye", "krdo", "kar dijiye"]:
            with self.subTest(variant=v):
                self.assertEqual(H.to_english(f"logo ko bada {v}"), want)
        for a, b in [("isko thoda chhota karo", "isko thora chota karo"), ("isko zyada bada karo", "isko jyada bada karo"),
                     ("isko hata do", "isko hatao"), ("isko hata do", "isko hata dijiye"), ("isko nikal do", "isko nikalo"),
                     ("isme glow laga do", "is me glow lagao"), ("isko chhota karo", "is ko chhota karo"),
                     ("isko chhota karo", "isse chhota karo"), ("isko chhota karo", "ise chhota karo")]:
            with self.subTest(a=a, b=b):
                self.assertEqual(H.to_english(a), H.to_english(b))

    def test_particles_dropped(self):
        for p in ["logo ko bada karo na", "yaar logo ko bada karo", "bhai logo ko zara bada karo please", "logo ko bada karo yaar"]:
            with self.subTest(p=p):
                self.assertEqual(H.to_english(p), "make the logo bigger")

    def test_postpositions(self):
        self.assertEqual(H.to_english("logo ko 2 second me chhota karo"), "make the logo smaller over 2 seconds")
        self.assertEqual(H.to_english("reels ke liye safe zones dikhao"), "show safe zones for reels")
        self.assertEqual(H.to_english("alpha ke saath render karo"), "render this comp with alpha")
        self.assertEqual(H.to_english("alpha ke bina premiere me bhej do"), "send to premiere without alpha")
        self.assertEqual(H.to_english("isko logo se parent karo"), "parent this to the logo")
        self.assertEqual(H.to_english("title ke neeche line banao"), "draw a line under the title")
        self.assertEqual(H.to_english("logo ke upar circle banao"), "draw a circle above the logo")
        self.assertEqual(H.to_english("0 se 1500 tak 3 second me count karo"), "count from 0 to 1500 in 3 seconds")


class NoOpOnEnglish(unittest.TestCase):
    def english_examples(self):
        out = []
        for c in core.COMMANDS:
            for e in c.examples:
                if not H.looks_hinglish(e):
                    out.append(e)
        return out

    def test_every_registered_english_example_unchanged(self):
        ex = self.english_examples()
        self.assertGreater(len(ex), 100)
        for e in ex:
            with self.subTest(e=e):
                self.assertEqual(H.rewrite(e), e)
                self.assertEqual(H.rewrite(core.normalize(e)), core.normalize(e))
                self.assertIs(H.rewrite(e), e)

    def test_extra_english(self):
        for e in ["make it do a thing", "give me two seconds", "do it again", "move it up", "a bit more", "what is selected",
                  "send this comp to premiere", "set blur to 40", "make the comp 15 seconds", "Make The Logo Bigger!", "",
                  "undo", "me", "ke", "go to 2 seconds"]:
            with self.subTest(e=e):
                if H.looks_hinglish(e):
                    continue
                self.assertEqual(H.rewrite(e), e)

    def test_routing_identical_with_and_without_rewriter(self):
        """No registered example, English or Hinglish, may route differently because the rewriter is present."""
        examples = [e for c in core.COMMANDS for e in c.examples]
        with_rw = [route(e) for e in examples]
        saved = list(core.REWRITERS)
        try:
            core.REWRITERS[:] = [r for r in saved if r is not H.rewrite]
            without = [route(e) for e in examples]
        finally:
            core.REWRITERS[:] = saved
        for e, a, b in zip(examples, with_rw, without):
            with self.subTest(e=e):
                self.assertEqual(a, b)


class Devanagari(unittest.TestCase):
    def test_phrases(self):
        for phrase, want in [
            ("लोगो को बड़ा करो", "make the logo bigger"),
            ("इसको थोड़ा छोटा करो", "make it a bit smaller"),
            ("वापस", "undo"),
            ("फिर से", "again"),
            ("एक बार और", "again"),
            ("दो सेकंड में", "over 2 seconds"),
            ("दस फ्रेम आगे", "forward 10 frames"),
            ("इसको ऊपर ले जाओ", "move it up"),
            ("इसको नब्बे डिग्री घुमाओ", "rotate it 90 degrees"),
            ("प्रीमियर में भेज दो", "send to premiere"),
            ("इसको लोगो बोलो", "call this the logo"),
            ("लेयर तीन सेलेक्ट करो", "select layer 3"),
            ("यह लेयर हटाओ", "delete this layer"),
            ("अगला लेयर", "next layer"),
        ]:
            with self.subTest(phrase=phrase):
                self.assertEqual(H.to_english(phrase), want)

    def test_devanagari_digits(self):
        self.assertEqual(H.to_english("इसको ९० डिग्री घुमाओ"), "rotate it 90 degrees")

    def test_unknown_word_transliterated(self):
        self.assertEqual(H.to_english("बटन को हटाओ"), "delete the batan")
        self.assertFalse(any("ऀ" <= ch <= "ॿ" for ch in H.to_english("बटन को हटाओ")))

    def test_routes(self):
        have = registered()
        for phrase, cmd in [("वापस", "ae_q_undo"), ("रेंडर कर दो", "ae_render"), ("दस फ्रेम आगे", "ae_step_time")]:
            if cmd in have:
                with self.subTest(phrase=phrase):
                    self.assertEqual(route(phrase), cmd)


class Numbers(unittest.TestCase):
    def test_number_words(self):
        for w, n in [("ek", 1), ("teen", 3), ("char", 4), ("paanch", 5), ("das", 10), ("bees", 20), ("pachas", 50), ("nabbe", 90)]:
            with self.subTest(w=w):
                self.assertEqual(H.to_english(f"isko {w} degree ghumao"), f"rotate it {n} degree" + ("" if n == 1 else "s"))
        self.assertEqual(H.to_english("do sau frame aage"), "forward 200 frames")
        self.assertEqual(H.to_english("ek sau bees frame aage"), "forward 120 frames")
        self.assertEqual(H.to_english("paanch sau pixel upar"), "move it up 500 pixels")
        self.assertEqual(H.to_english("sau frame aage"), "forward 100 frames")

    def test_fractions(self):
        self.assertEqual(H.to_english("aadha second me"), "over 0.5 seconds")
        self.assertEqual(H.to_english("aadhe second me"), "over 0.5 seconds")
        self.assertEqual(H.to_english("dedh second me"), "over 1.5 seconds")
        self.assertEqual(H.to_english("dhai second me"), "over 2.5 seconds")

    def test_do_is_two_only_before_a_unit(self):
        self.assertEqual(H.to_english("do second me"), "over 2 seconds")
        self.assertEqual(H.to_english("isko hata do"), "delete this layer")
        self.assertEqual(H.to_english("logo ko do second me bada karo"), "make the logo bigger over 2 seconds")
        self.assertEqual(H.to_english("isko do baar duplicate karo"), "duplicate this 2 times")

    def test_singular_unit(self):
        self.assertEqual(H.to_english("ek second me"), "over 1 second")
        self.assertEqual(H.to_english("ek frame aage"), "forward 1 frame")

    def test_ek_before_noun_is_a(self):
        self.assertEqual(H.to_english("ek naya null banao"), "make a new null")


class Idempotence(unittest.TestCase):
    def test_rewrite_twice_is_once(self):
        phrases = [p for p, _, _ in rows()] + [p for v in H.EXAMPLES.values() for p in v] + \
                  ["kuch bhi random hindi wala vakya", "isko xyz abc karo", "aur phir bhi kuch"]
        for p in phrases:
            with self.subTest(p=p):
                once = H.rewrite(core.normalize(p))
                self.assertEqual(H.rewrite(once), once)

    def test_to_english_output_has_no_marker_for_table_rows(self):
        for p, english, _ in rows():
            with self.subTest(p=p):
                self.assertFalse(H.looks_hinglish(english), english)


class Examples(unittest.TestCase):
    def test_examples_translate_cleanly(self):
        self.assertGreater(sum(len(v) for v in H.EXAMPLES.values()), 40)
        for key, phrases in H.EXAMPLES.items():
            for p in phrases:
                with self.subTest(key=key, p=p):
                    out = H.to_english(core.normalize(p))
                    self.assertFalse(H.looks_hinglish(out), out)

    def test_examples_route_to_their_command(self):
        have = registered()
        for key, phrases in H.EXAMPLES.items():
            if key not in have:
                continue
            for p in phrases:
                with self.subTest(key=key, p=p):
                    self.assertEqual(route(p), key)


class Speed(unittest.TestCase):
    def test_english_phrase_under_0_3_ms(self):
        ex = [e for c in core.COMMANDS for e in c.examples if not H.looks_hinglish(e)][:400]
        t0 = time.perf_counter()
        for _ in range(20):
            for e in ex:
                H.rewrite(e)
        per = (time.perf_counter() - t0) / (20 * len(ex))
        self.assertLess(per, 0.0003, f"{per * 1e6:.1f} us per English phrase")
        self.assertLess(per, 0.00005)                               # in practice a few microseconds

    def test_hinglish_phrase_is_fast_too(self):
        ps = [p for p, _, _ in rows()][:100]
        t0 = time.perf_counter()
        for p in ps:
            H.to_english(p)
        self.assertLess((time.perf_counter() - t0) / len(ps), 0.003)


if __name__ == "__main__":
    unittest.main()
