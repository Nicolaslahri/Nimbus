"""Hinglish mode: transliteration table, prompt building, config, per-clip override, post-pass, whisper bootstrap, WER tool."""
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from editing import hinglish as H  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures", "hinglish")


def W(w, s=0.0, e=0.5):
    return {"w": w, "s": s, "e": e}


def words(*texts):
    return [W(t, i * 0.5, i * 0.5 + 0.4) for i, t in enumerate(texts)]


class Transliteration(unittest.TestCase):
    def test_lexicon_words(self):
        for dev, roman in [("है", "hai"), ("हैं", "hain"), ("नहीं", "nahi"), ("क्या", "kya"), ("तो", "toh"), ("यह", "yeh"),
                           ("आज", "aaj"), ("बिल्कुल", "bilkul"), ("देखेंगे", "dekhenge"), ("हम", "hum"), ("वो", "woh")]:
            self.assertEqual(H.to_roman(dev), roman, dev)

    def test_english_loanwords_come_back_as_english(self):
        for dev, eng in [("प्रोडक्ट", "product"), ("सिंपल", "simple"), ("ऑर्डर", "order"), ("डिस्काउंट", "discount"),
                         ("पेमेंट", "payment"), ("शॉपिफाई", "Shopify")]:
            self.assertEqual(H.to_roman(dev), eng, dev)

    def test_letter_by_letter_with_schwa_deletion(self):
        for dev, roman in [("कमल", "kamal"), ("समझ", "samajh"), ("बहुत", "bahut"), ("जल्दी", "jaldi"), ("समझना", "samajhna"),
                           ("सफलता", "saphalta"), ("किताब", "kitaab"), ("दुकान", "dukaan"), ("कंपनी", "kampni"), ("पानी", "paani")]:
            self.assertEqual(H.to_roman(dev), roman, dev)

    def test_nukta_and_conjuncts(self):
        self.assertEqual(H.to_roman("ज़रूरी"), "zaroori")
        self.assertEqual(H.to_roman("ज्ञान"), "gyaan")
        self.assertEqual(H.to_roman("क्षमा"), "kshama")

    def test_latin_digits_and_punctuation_pass_through(self):
        self.assertEqual(H.to_roman("use करना hai, 499!"), "use karna hai, 499!")
        self.assertEqual(H.to_roman("४९९"), "499")
        self.assertEqual(H.to_roman("है।"), "hai.")
        self.assertFalse(H.has_devanagari("Hello"))
        self.assertTrue(H.has_devanagari("hi है"))

    def test_precomposed_and_decomposed_nukta_agree(self):
        self.assertEqual(H.to_roman("\u095e\u094b\u0928"), H.to_roman("\u092b\u093c\u094b\u0928"))

    def test_nothing_devanagari_survives(self):
        text = "आज हम देखेंगे कि यह प्रोडक्ट कैसे इस्तेमाल करना है। खरीदना चाहते हैं तो लिंक पर क्लिक करें"
        self.assertFalse(H.has_devanagari(H.to_roman(text)))


class Prompt(unittest.TestCase):
    def test_hinglish_prompt_is_roman_and_has_vocabulary_last(self):
        p = H.build_prompt(["Shopify", "NickFlix"])
        self.assertIn("Haan toh aaj hum dekhenge ki yeh product kaise use karna hai", p)
        self.assertTrue(p.endswith("Shopify, NickFlix."))
        self.assertFalse(H.has_devanagari(p))

    def test_devanagari_prompt(self):
        self.assertTrue(H.has_devanagari(H.build_prompt([], "devanagari")))

    def test_long_vocabulary_keeps_names_and_stays_short(self):
        vocab = [f"Brand{i:03d}" for i in range(200)]
        p = H.build_prompt(vocab)
        self.assertLessEqual(len(p), H.PROMPT_CHARS)
        self.assertIn("Brand000", p)
        self.assertNotIn("Brand199", p)

    def test_vocabulary_survives_trimming_the_sample(self):
        vocab = ["Shopify"] * 3 + ["X" * 60] * 10
        p = H.build_prompt(vocab, limit=200)
        self.assertLessEqual(len(p), 200)
        self.assertIn("Shopify", p)

    def test_whisper_options(self):
        self.assertEqual(H.whisper_options("hinglish", "roman", ["A"])["language"], "hi")
        self.assertIn("A", H.whisper_options("hi", "roman", ["A"])["initial_prompt"])
        self.assertEqual(H.whisper_options("en", "roman", ["Rayo"]), {"language": "en", "initial_prompt": "Vocabulary: Rayo."})
        self.assertEqual(H.whisper_options("", "roman", ["A"]), {"language": "", "initial_prompt": ""})
        with self.assertRaises(ValueError):
            H.whisper_options("klingon")

    def test_modes_and_scripts(self):
        self.assertEqual([H.mode_of(x) for x in ("", "auto", "English", "hindi", "Hinglish", "mixed")], ["", "", "en", "hi", "hinglish", "hinglish"])
        self.assertEqual(H.script_of("Devanagari", {"script": "roman"}), "devanagari")
        self.assertEqual(H.script_of("", {"script": "devanagari"}), "devanagari")
        with self.assertRaises(ValueError):
            H.script_of("cyrillic")
        self.assertTrue(H.uses_custom("hinglish"))
        self.assertTrue(H.uses_custom("hi"))
        self.assertFalse(H.uses_custom("en"))
        self.assertTrue(H.uses_custom("en", ["Rayo"]))
        self.assertFalse(H.uses_custom(""))


class Config(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = os.path.join(self.d, "captions.json")

    def test_missing_file_is_defaults(self):
        c = H.load_config(os.path.join(self.d, "nope.json"))
        self.assertEqual((c["script"], c["vocabulary"], c["price_style"], c["clip_languages"]), ("roman", [], "symbol", {}))

    def test_broken_file_is_defaults(self):
        with open(self.p, "w") as f:
            f.write("{nope")
        self.assertEqual(H.load_config(self.p)["script"], "roman")

    def test_vocabulary_brands_products_merged_and_deduped(self):
        with open(self.p, "w", encoding="utf-8") as f:
            json.dump({"script": "devanagari", "vocabulary": ["Shopify", "NickFlix"], "brands": ["shopify", "Rayo"],
                       "products": ["Rayo Next"], "price_style": "words", "clip_languages": {"a.mp4": "en"}}, f)
        c = H.load_config(self.p)
        self.assertEqual(c["script"], "devanagari")
        self.assertEqual(c["vocabulary"], ["Shopify", "NickFlix", "Rayo", "Rayo Next"])
        self.assertEqual(c["price_style"], "words")

    def test_vocabulary_string(self):
        with open(self.p, "w") as f:
            json.dump({"vocabulary": "A, B;C"}, f)
        self.assertEqual(H.load_config(self.p)["vocabulary"], ["A", "B", "C"])

    def test_save_keeps_other_keys(self):
        with open(self.p, "w") as f:
            json.dump({"script": "roman", "vocabulary": ["A"]}, f)
        H.save_config({"clip_languages": {"x.mp4": "hi"}}, self.p)
        c = H.load_config(self.p)
        self.assertEqual((c["vocabulary"], c["clip_languages"]), (["A"], {"x.mp4": "hi"}))

    def test_clip_override_order(self):
        cfg = {"clip_languages": {"/m/b.mp4": "en", "c.mp4": "hi"}}
        self.assertEqual(H.clip_mode({"mediaPath": "/m/a.mp4", "language": "english"}, "hinglish", cfg), "en")
        self.assertEqual(H.clip_mode({"mediaPath": "/m/b.mp4"}, "hinglish", cfg), "en")
        self.assertEqual(H.clip_mode({"mediaPath": "C:\\media\\c.mp4"}, "hinglish", cfg), "hi")
        self.assertEqual(H.clip_mode({"mediaPath": "/m/z.mp4"}, "hinglish", cfg), "hinglish")
        self.assertEqual(H.clip_mode({"mediaPath": "/m/z.mp4", "language": "klingon"}, "hi", cfg), "hi")


class PostPass(unittest.TestCase):
    def texts(self, ws):
        return [w["w"] for w in ws]

    def test_fake_whisper_segments(self):
        with open(os.path.join(FIX, "segments.json"), encoding="utf-8") as f:
            raw = json.load(f)["words"]
        out = H.postprocess(raw, "roman", ["Shopify"])
        got = " ".join(self.texts(out))
        self.assertEqual(got, "haan toh aaj hum dekhenge yeh product kaise use karna hai. Price sirf ₹499 hai Shopify par order karo")
        self.assertFalse(H.has_devanagari(got))

    def test_english_words_kept_as_recognised(self):
        out = H.postprocess(words("use", "the", "link", "Shopify"), "roman")
        self.assertEqual(self.texts(out), ["use", "the", "link", "Shopify"])

    def test_devanagari_script_keeps_devanagari_but_fixes_digits(self):
        out = H.postprocess(words("हाँ", "४९९", "order"), "devanagari")
        self.assertEqual(self.texts(out), ["हाँ", "499", "order"])

    def test_times_survive(self):
        out = H.postprocess([W("आज", 1.0, 1.4)], "roman")
        self.assertEqual((out[0]["s"], out[0]["e"]), (1.0, 1.4))

    def test_empty_words_dropped(self):
        self.assertEqual(H.postprocess([W("  "), W("hi")], "roman")[0]["w"], "hi")


class Numbers(unittest.TestCase):
    def one(self, *texts, style="symbol"):
        return [w["w"] for w in H.normalize_numbers(words(*texts), style)]

    def test_rupees_word_after(self):
        self.assertEqual(self.one("sirf", "499", "rupees", "hai"), ["sirf", "₹499", "hai"])
        self.assertEqual(self.one("499", "rupaye."), ["₹499."])
        self.assertEqual(self.one("1,499", "rs"), ["₹1,499"])

    def test_prefix_forms(self):
        for forms in (["Rs.499"], ["Rs", "499"], ["₹", "499"], ["₹499"], ["rs499"], ["499/-"], ["INR", "499"]):
            self.assertEqual(self.one(*forms), ["₹499"], forms)

    def test_decimals_and_trailing_punctuation(self):
        self.assertEqual(self.one("Rs.499.50,"), ["₹499.50,"])

    def test_merged_word_spans_both_times(self):
        ws = [W("499", 1.0, 1.4), W("rupees", 1.4, 2.0)]
        out = H.normalize_numbers(ws)
        self.assertEqual((out[0]["s"], out[0]["e"]), (1.0, 2.0))

    def test_words_style(self):
        self.assertEqual(self.one("₹499", style="words"), ["499 rupees"])
        self.assertEqual(self.one("Rs.499", "only", style="words"), ["499 rupees", "only"])

    def test_plain_numbers_untouched(self):
        self.assertEqual(self.one("top", "5", "tips", "in", "2024"), ["top", "5", "tips", "in", "2024"])
        self.assertEqual(self.one("499", "customers"), ["499", "customers"])

    def test_words_style_splits_into_two_caption_words(self):
        out = H.postprocess(words("₹499"), "roman", price_style="words")
        self.assertEqual([w["w"] for w in out], ["499", "rupees"])


class Vocabulary(unittest.TestCase):
    def test_case_and_punctuation(self):
        out = H.apply_vocabulary(words("shopify,", "nickflix.", "(rayo)"), ["Shopify", "NickFlix", "Rayo"])
        self.assertEqual([w["w"] for w in out], ["Shopify,", "NickFlix.", "(Rayo)"])

    def test_small_misspelling_fixed_but_short_words_left(self):
        out = H.apply_vocabulary(words("shopyfy", "shop", "Nickflx"), ["Shopify", "NickFlix"])
        self.assertEqual([w["w"] for w in out], ["Shopify", "shop", "NickFlix"])

    def test_two_word_names(self):
        out = H.apply_vocabulary(words("rayo", "next", "theme"), ["Rayo Next"])
        self.assertEqual([w["w"] for w in out], ["Rayo", "Next", "theme"])

    def test_no_vocabulary_is_identity(self):
        ws = words("a", "b")
        self.assertEqual(H.apply_vocabulary(ws, []), ws)


class Transcribe(unittest.TestCase):
    def test_transcribe_uses_config_and_script(self):
        cfg = {"script": "roman", "vocabulary": ["Shopify"], "price_style": "symbol", "clip_languages": {}}
        seen = {}

        def raw(path, mode, script, vocab, progress, stopped):
            seen.update(path=path, mode=mode, script=script, vocab=vocab)
            return words("शॉपिफाई", "पर", "४९९", "रुपये")
        out = H.transcribe("/m/a.mp4", "hinglish", None, cfg=cfg, raw=raw)
        self.assertEqual([w["w"] for w in out], ["Shopify", "par", "₹499"])
        self.assertEqual((seen["mode"], seen["script"], seen["vocab"]), ("hinglish", "roman", ["Shopify"]))

    def test_script_override(self):
        cfg = {"script": "roman", "vocabulary": [], "price_style": "symbol", "clip_languages": {}}
        out = H.transcribe("/m/a.mp4", "hi", "devanagari", cfg=cfg, raw=lambda *a: words("हाँ"))
        self.assertEqual(out[0]["w"], "हाँ")

    def test_english_mode_only_applies_vocabulary_and_prices(self):
        cfg = {"script": "roman", "vocabulary": ["Rayo"], "price_style": "symbol", "clip_languages": {}}
        out = H.transcribe("/m/a.mp4", "en", None, cfg=cfg, raw=lambda *a: words("rayo", "499", "rupees"))
        self.assertEqual([w["w"] for w in out], ["Rayo", "₹499"])


class Bootstrap(unittest.TestCase):
    """The child process script adds initial_prompt to faster-whisper's transcribe and then runs video's own worker."""

    def run_boot(self, prompt, kwargs=None):
        calls = []

        class Model:
            def transcribe(self, audio, **k):
                calls.append(k)
                return iter(()), None
        fw = types.ModuleType("faster_whisper")
        fw.WhisperModel = Model
        vid = types.ModuleType("video")

        def worker(src, out, lang):
            Model().transcribe(None, word_timestamps=True, language=lang or None, **(kwargs or {}))
            calls.append({"worker": (src, out, lang)})
        vid._transcribe_worker = worker
        with tempfile.TemporaryDirectory() as d:
            pf = os.path.join(d, "p.txt")
            with open(pf, "w", encoding="utf-8") as f:
                f.write(prompt)
            with mock.patch.dict(sys.modules, {"faster_whisper": fw, "video": vid}), mock.patch.object(sys, "argv", ["boot", d, "in.mp4", "out.json", "hi", pf]), \
                    mock.patch.object(sys, "path", list(sys.path)):
                exec(compile(H._BOOT, "boot", "exec"), {"__name__": "boot"})
        return calls

    def test_prompt_is_injected(self):
        calls = self.run_boot("Haan toh Shopify.")
        self.assertEqual(calls[0]["initial_prompt"], "Haan toh Shopify.")
        self.assertEqual(calls[0]["language"], "hi")
        self.assertEqual(calls[1]["worker"], ("in.mp4", "out.json", "hi"))

    def test_empty_prompt_leaves_call_alone(self):
        self.assertNotIn("initial_prompt", self.run_boot("")[0])

    def test_devanagari_prompt_survives_the_file(self):
        self.assertEqual(self.run_boot("हाँ तो")[0]["initial_prompt"], "हाँ तो")

    def test_caller_prompt_is_not_overridden(self):
        self.assertEqual(self.run_boot("ours", {"initial_prompt": "theirs"})[0]["initial_prompt"], "theirs")


class RawTranscribe(unittest.TestCase):
    def test_child_command_cache_and_progress(self):
        import video
        d = tempfile.mkdtemp()
        media = os.path.join(d, "clip.mp4")
        with open(media, "wb") as f:
            f.write(b"x")
        cmds, prog = [], []

        def fake_child(cmd, stopped):
            import contextlib

            @contextlib.contextmanager
            def cm():
                out = cmd[4]
                with open(out, "w", encoding="utf-8") as f:
                    json.dump({"words": [{"w": "हाँ", "s": 0, "e": 1}]}, f, ensure_ascii=False)
                cmds.append(cmd)
                p = types.SimpleNamespace(stdout=iter(["progress 50\n"]), returncode=0, wait=lambda: 0)
                err = types.SimpleNamespace(seek=lambda n: None, read=lambda: "")
                yield p, err
            return cm()
        with mock.patch.object(video, "_cache_dir", lambda: d), mock.patch.object(video, "probe", lambda p: {"has_audio": True}), \
                mock.patch.object(video, "_child", fake_child), mock.patch.object(video, "venv_python", lambda: "py"):
            out = H.transcribe_raw(media, "hinglish", "roman", ["Shopify"], progress=prog.append)
            self.assertEqual(out[0]["w"], "हाँ")
            self.assertEqual(cmds[0][0], "py")
            self.assertEqual(cmds[0][5], "hi")
            self.assertIn("Listening to the recording… 50%", prog)
            again = H.transcribe_raw(media, "hinglish", "roman", ["Shopify"])
            self.assertEqual(again, out)
            self.assertEqual(len(cmds), 1, "second call is served from the cache")
            H.transcribe_raw(media, "hinglish", "roman", ["Other"])
            self.assertEqual(len(cmds), 2, "a different vocabulary is a different prompt")

    def test_no_sound(self):
        import video
        d = tempfile.mkdtemp()
        media = os.path.join(d, "c.mp4")
        open(media, "wb").close()
        with mock.patch.object(video, "_cache_dir", lambda: d), mock.patch.object(video, "probe", lambda p: {"has_audio": False}):
            with self.assertRaises(video.VideoError):
                H.transcribe_raw(media, "hinglish")


class WerTool(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("hinglish_wer", os.path.join(ROOT, "tools", "hinglish_wer.py"))
        self.T = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.T)

    def test_wer_and_cer(self):
        self.assertEqual(self.T.wer("a b c d", "a x c"), (2, 4))
        self.assertEqual(self.T.cer("abc", "abd"), (1, 3))
        self.assertEqual(self.T.wer("Hello, World!", "hello world"), (0, 2))

    def test_normalize_prices_and_digits(self):
        self.assertEqual(self.T.normalize("₹ 499, ४९९।"), "rs499 499")

    def test_table_from_cached_hypotheses(self):
        text, rows = self.T.run(FIX, ["auto", "hinglish"], do_run=False)
        by = {r["name"]: r for r in rows}
        self.assertGreater(by["demo"]["wer"]["auto"][0], by["demo"]["wer"]["hinglish"][0])
        self.assertIn("WER hinglish", text)
        self.assertIn("ALL", text)
        self.assertEqual(len([l for l in text.splitlines() if l.startswith(("demo", "short"))]), 2)

    def test_fair_mode_transliterates_auto(self):
        _, plain = self.T.run(FIX, ["auto"], do_run=False)
        _, fair = self.T.run(FIX, ["auto"], do_run=False, fair=True)
        p = {r["name"]: r for r in plain}["demo"]["wer"]["auto"][0]
        f = {r["name"]: r for r in fair}["demo"]["wer"]["auto"][0]
        self.assertLess(f, p)

    def test_find_clips_skips_hypothesis_files(self):
        self.assertEqual([c["name"] for c in self.T.find_clips(FIX)], ["demo", "short"])

    def test_main_prints_table(self):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(self.T.main([FIX, "--no-run"]), 0)
        self.assertIn("demo", buf.getvalue())

    def test_missing_hypothesis_without_media_exits(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "x.txt"), "w") as f:
            f.write("hello")
        with self.assertRaises(SystemExit):
            self.T.run(d, ["auto"], do_run=False)


class UnicodePaths(unittest.TestCase):
    """Devanagari in config and cache paths (what the Windows run under Wine checks)."""

    def test_config_and_cache_in_devanagari_folder(self):
        d = os.path.join(tempfile.mkdtemp(), "कैप्शन")
        os.makedirs(d)
        p = os.path.join(d, "captions.json")
        H.save_config({"vocabulary": ["शॉपिफाई", "NickFlix"], "script": "devanagari"}, p)
        c = H.load_config(p)
        self.assertEqual(c["vocabulary"], ["शॉपिफाई", "NickFlix"])
        self.assertEqual(c["script"], "devanagari")
        self.assertTrue(H.has_devanagari(H.build_prompt(c["vocabulary"], "devanagari")))
        media = os.path.join(d, "वीडियो.mp4")
        with open(media, "wb") as fh:
            fh.write(b"x")
        self.assertEqual(H.cache_key(media, "hinglish", "p"), H.cache_key(media, "hinglish", "p"))
        self.assertNotEqual(H.cache_key(media, "hinglish", "p"), H.cache_key(media, "hi", "p"))


if __name__ == "__main__":
    unittest.main()
