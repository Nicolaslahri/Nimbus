
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # run as a script too
import unittest

from voice.talkback.persona import Persona, TextShaper, looks_like_error, _EN, _HI
from voice.talkback.text import (detect_lang, first_sentence, int_to_words, int_to_words_indian, normalise,
                                 route_voice, strip_markup, to_devanagari)


class Numbers(unittest.TestCase):
    def test_words(self):
        self.assertEqual(int_to_words(0), "zero")
        self.assertEqual(int_to_words(21), "twenty-one")
        self.assertEqual(int_to_words(1234567), "one million two hundred thirty-four thousand five hundred sixty-seven")
        self.assertEqual(int_to_words_indian(150000), "one lakh fifty thousand")
        self.assertEqual(int_to_words_indian(25000000), "two crore fifty lakh")

    def test_plain(self):
        self.assertEqual(normalise("I found 11 files."), "I found eleven files.")
        self.assertEqual(normalise("It is 3.14 now"), "It is three point one four now")
        self.assertEqual(normalise("1,250 items"), "one thousand two hundred fifty items")
        self.assertEqual(normalise("the 3rd and 22nd"), "the third and twenty-second")
        self.assertEqual(normalise("in 2024"), "in twenty twenty-four")
        self.assertEqual(normalise("version v1.2.3"), "version version one point two point three")

    def test_times(self):
        self.assertEqual(normalise("at 3:30 pm"), "at three thirty p m")
        self.assertEqual(normalise("at 9:00"), "at nine o'clock")
        self.assertEqual(normalise("at 14:05"), "at fourteen oh five")
        self.assertEqual(normalise("7am"), "seven a m")

    def test_units(self):
        self.assertEqual(normalise("5 km away"), "five kilometres away")
        self.assertEqual(normalise("1 GB free"), "one gigabyte free")
        self.assertEqual(normalise("16 GB of RAM"), "sixteen gigabytes of RAM")
        self.assertEqual(normalise("72%"), "seventy-two percent")
        self.assertEqual(normalise("21°C"), "twenty-one degrees Celsius")
        self.assertEqual(normalise("250ms"), "two hundred fifty milliseconds")
        self.assertNotIn("metre", normalise("we met 5 m"))       # bare 'm' with a space is not a unit guess

    def test_inr(self):
        self.assertEqual(normalise("₹500"), "five hundred rupees")
        self.assertEqual(normalise("Rs. 1,50,000"), "one lakh fifty thousand rupees")
        self.assertEqual(normalise("₹10.50"), "ten rupees fifty paise")
        self.assertEqual(normalise("₹1"), "one rupee")
        self.assertEqual(normalise("₹2.5 lakh"), "two point five lakh rupees")
        self.assertEqual(normalise("INR 2cr"), "two crore rupees")
        self.assertEqual(normalise("₹5k"), "five thousand rupees")
        self.assertEqual(normalise("$20"), "twenty dollars")

    def test_phone_digits(self):
        self.assertEqual(normalise("call 9876543210"), "call nine eight seven six five four three two one zero")


class Markup(unittest.TestCase):
    def test_markdown(self):
        out = normalise("## Title\n**Bold** and _it_ with [a link](http://x.io/p) and a list:\n- one\n- two")
        self.assertNotIn("*", out)
        self.assertNotIn("#", out)
        self.assertNotIn("http", out)
        self.assertIn("a link", out)
        self.assertIn("Bold and it", out)

    def test_emoji(self):
        self.assertEqual(normalise("Done \U0001F389 ✅ nice \U0001F44D"), "Done nice")

    def test_code(self):
        self.assertEqual(normalise("Run this:\n```py\nprint(1)\n```\nthen wait."), "Run this: then wait.")
        self.assertEqual(normalise("open `config_file`"), "open config file")
        self.assertEqual(normalise("use `rm -rf /tmp/x && ls`"), "use a code snippet")

    def test_urls_paths_email(self):
        self.assertEqual(normalise("see https://www.github.com/a/b?x=1 today"), "see github dot com today")
        self.assertEqual(normalise("saved to /home/nicolas/Videos/clip.mp4."), "saved to clip dot mp4.")
        self.assertEqual(normalise("mail me at a.b@c.com"), "mail me at an email address")

    def test_symbols_and_acronyms(self):
        self.assertEqual(normalise("CPU & GPU"), "C P U and G P U")
        self.assertEqual(normalise("e.g. this"), "for example this")
        self.assertEqual(normalise("Dr. Rao called"), "Doctor Rao called")
        self.assertEqual(normalise("on 12 Jan 2025"), "on twelve January two thousand twenty-five")

    def test_empty(self):
        self.assertEqual(normalise(""), "")
        self.assertEqual(strip_markup("```\nx\n```").strip(), "")


class Language(unittest.TestCase):
    def test_detect(self):
        self.assertEqual(detect_lang("Opening your browser now."), "en")
        self.assertEqual(detect_lang("नमस्ते, मैं ठीक हूँ"), "hi")
        self.assertEqual(detect_lang("Mujhe kuch nahi mila, phir se karo"), "hinglish")
        self.assertEqual(detect_lang("The file is in the folder, bhai"), "en")      # one stray word
        self.assertEqual(detect_lang(""), "en")

    def test_devanagari(self):
        self.assertEqual(to_devanagari("kya hai"), "क्या है")
        self.assertEqual(to_devanagari("yeh file nahi mila."), "यह फ़ाइल नहीं मिला।")
        self.assertEqual(to_devanagari("Open Chrome"), "Open Chrome")   # unknown Latin words are kept

    def test_hinglish_normalise(self):
        out = normalise("Mujhe ₹500 nahi mile, kya karo", "hinglish")
        self.assertIn("मुझे", out)
        self.assertIn("500 रुपये", out)

    def test_routing(self):
        self.assertEqual(route_voice("Hello there", "atlas"), "atlas")
        self.assertEqual(route_voice("Mujhe kuch nahi mila", "atlas"), "arjun")
        self.assertEqual(route_voice("Mujhe kuch nahi mila", "isla"), "meera")
        self.assertEqual(route_voice("नमस्ते", "sterling"), "arjun")
        self.assertEqual(route_voice("नमस्ते", "meera"), "meera")
        self.assertEqual(route_voice("Hello", "meera"), "isla")
        self.assertEqual(route_voice("Hello", "arjun"), "atlas")
        self.assertEqual(route_voice("नमस्ते", "atlas", auto=False), "atlas")
        self.assertEqual(route_voice("x", "bogus"), "atlas")


class Persona_(unittest.TestCase):
    def test_deterministic_and_varied(self):
        a, b = Persona(seed=1), Persona(seed=1)
        self.assertEqual([a.phrase("ack") for _ in range(5)], [b.phrase("ack") for _ in range(5)])
        p = Persona(seed=3, wit=0)
        seq = [p.phrase("done") for _ in range(12)]
        self.assertTrue(all(x != y for x, y in zip(seq, seq[1:])))   # no immediate repeat

    def test_formality(self):
        for f in ("formal", "polished", "casual"):
            self.assertTrue(Persona(f, wit=0, seed=0).phrase("error"))
        self.assertIn("did not", Persona("formal").phrase("error"))
        self.assertEqual(Persona("nonsense").formality, "polished")

    def test_no_wit_on_errors_or_when_off(self):
        p = Persona(wit=2, seed=1)
        self.assertTrue(all(p.phrase("error") in _EN["error"]["polished"] for _ in range(20)))
        q = Persona(wit=0, seed=1)
        self.assertTrue(all(q.phrase("done") in _EN["done"]["polished"] for _ in range(40)))

    def test_address(self):
        self.assertTrue(Persona(wit=0, address="sir", seed=1).phrase("done").endswith(", sir."))
        self.assertNotIn("sir", Persona(wit=0, seed=1).phrase("done"))

    def test_polish(self):
        p = Persona()
        self.assertEqual(p.polish("Sure! Your battery is at 40!"), "Your battery is at 40.")
        self.assertEqual(Persona("formal").polish("It can't run."), "It cannot run.")
        self.assertEqual(p.polish("Sure!"), "Sure.")

    def test_original_wording(self):
        banned = ("jarvis", "stark", "iron man", "afraid i can't", "welcome home", "at your service",
                  "shall i", "i have a bad feeling")
        pools = [x for kinds in _EN.values() for pool in kinds.values() for x in pool] + \
                [x for pool in _HI.values() for x in pool]
        for line in pools:
            self.assertFalse(any(b in line.lower() for b in banned), line)
            self.assertLessEqual(len(line.split()), 12, line)


class Shaping(unittest.TestCase):
    def test_short_answer_passes(self):
        s = TextShaper(Persona(seed=1)).shape("You have **3** meetings, the first at 10:30 am.", voice="atlas")
        self.assertEqual(s.spoken, "You have three meetings, the first at ten thirty a m.")
        self.assertFalse(s.truncated)
        self.assertEqual(s.voice, "atlas")
        self.assertIn("**3**", s.shown)

    def test_long_answer_gets_short_version(self):
        long = "Your inbox has twelve new messages. " + "Another sentence follows here with many words. " * 12
        s = TextShaper(Persona(wit=0, seed=1), max_words=40).shape(long)
        self.assertTrue(s.truncated)
        self.assertEqual(s.reason, "long")
        self.assertTrue(s.spoken.startswith("Your inbox has twelve new messages."))
        self.assertLess(len(s.spoken.split()), 20)
        self.assertEqual(s.shown, long.strip())
        self.assertTrue(any(d in s.spoken for d in _EN["details"]["polished"]))

    def test_code_block_and_list_stay_on_screen(self):
        s = TextShaper(Persona(wit=0, seed=1)).shape("Here is the script:\n```py\nprint('x')\n```")
        self.assertEqual(s.reason, "block")
        self.assertNotIn("print", s.spoken)
        self.assertTrue(s.spoken.startswith("Here is the script."))
        items = "Files found:\n" + "\n".join(f"- item{i}.txt" for i in range(6))
        s2 = TextShaper(Persona(wit=0, seed=1)).shape(items)
        self.assertEqual(s2.reason, "block")
        self.assertNotIn("item1", s2.spoken)
        s3 = TextShaper(Persona(wit=0, seed=1)).shape("```\nonly code\n```")
        self.assertIn(s3.spoken, _EN["details"]["polished"])

    def test_errors_not_read(self):
        tb = 'Traceback (most recent call last):\n  File "/a/b.py", line 3, in <module>\nValueError: bad'
        self.assertTrue(looks_like_error(tb))
        s = TextShaper(Persona(seed=1)).shape(tb)
        self.assertEqual(s.reason, "error")
        self.assertNotIn("Traceback", s.spoken)
        self.assertIn("screen", s.spoken)
        self.assertFalse(looks_like_error("The error rate fell to two percent."))

    def test_status_is_brief_and_calm(self):
        s = TextShaper().shape("Searching your files!", kind="status")
        self.assertEqual(s.spoken, "Searching your files.")

    def test_hinglish_routes_and_converts(self):
        s = TextShaper(Persona(seed=1)).shape("Aapka kaam ho gaya, bahut accha", voice="isla")
        self.assertEqual(s.voice, "meera")
        self.assertEqual(s.lang, "hinglish")
        self.assertIn("आपका", s.spoken)
        self.assertNotRegex(s.spoken.replace("ho", ""), r"\bkaam\b")

    def test_hindi_long_uses_hindi_details(self):
        long = "नमस्ते। " + "यह एक लंबा वाक्य है जिसमें बहुत सारे शब्द हैं। " * 10
        s = TextShaper(Persona(wit=0, seed=1), max_words=20).shape(long, voice="atlas")
        self.assertEqual(s.voice, "arjun")
        self.assertTrue(s.spoken.endswith(_HI["details"][0]))

    def test_english_line_leaves_hindi_voice(self):
        self.assertEqual(TextShaper().shape("Opening the browser.", voice="meera").voice, "isla")

    def test_empty(self):
        s = TextShaper().shape("   ")
        self.assertEqual((s.spoken, s.truncated), ("", False))

    def test_prep_hook(self):
        self.assertEqual(TextShaper().prep("It is 5 km."), "It is five kilometres.")

    def test_first_sentence(self):
        self.assertEqual(first_sentence("One two three. Four five."), "One two three.")
        self.assertTrue(first_sentence("a b c, " * 30, 10).endswith("."))
        self.assertLessEqual(len(first_sentence("word " * 100, 10).split()), 10)

    def test_never_blocks_or_raises_on_junk(self):
        for junk in ("\x00\x01", "💥" * 50, "|||---|||", "`", "```", "http://", "₹", "1e999", "9" * 400, "-" * 200):
            TextShaper().shape(junk)


if __name__ == "__main__":
    unittest.main()
