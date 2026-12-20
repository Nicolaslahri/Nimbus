import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from ae import core, platforms, text
from ae.core import Context, SkillError, match, run_command, run_tool

HERE = os.path.dirname(os.path.abspath(__file__))
COMP = {"id": 1, "name": "Main", "width": 1080, "height": 1920, "fps": 30, "frameRate": 30, "duration": 20, "time": 1.0}


def L(i, name, typ="text", sel=False, **kw):
    return dict({"index": i, "name": name, "type": typ, "selected": sel, "inPoint": 2.0, "outPoint": 6.0, "enabled": True}, **kw)


def snap(layers=None, comp=None):
    return {"project": {"name": "P.aep", "path": "C:\\P.aep", "dirty": False}, "activeKind": "comp", "comp": dict(COMP, **(comp or {})),
            "layers": layers if layers is not None else [L(1, "Title", sel=True), L(2, "BG", "solid")], "more": False,
            "selection": [], "selectedProperties": [], "renderQueue": 0}


class Fake:
    """Stands in for After Effects: answers aeSnapshot / aeTextRead, accepts aeBatch and keeps what it was sent."""

    def __init__(self, s=None, words="Hello brave new world"):
        self.s, self.words, self.calls, self.batches = s or snap(), words, [], []

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append((fn, args))
        if fn == "aeSnapshot":
            return self.s
        if fn == "aeTextRead":
            return {"layers": [{"layer": args["layer"], "name": "Title", "text": self.words, "font": "ArialMT", "fontSize": 80}]}
        if fn == "aeBatch":
            steps = json.loads(args["stepsJson"])
            self.batches.append((steps, args))
            return {"results": [{"ok": True, "data": {"name": st["args"].get("name"), "layer": 1, "text": st["args"].get("text"),
                                                      "font": "ArialMT", "warnings": [], "verified": True,
                                                      "info": {"text": st["args"].get("text"), "fontSize": 80}}} for st in steps],
                    "done": len(steps), "total": len(steps)}
        if fn == "aeTextSet":
            self.set_args = args
            return {"layers": [{"layer": 1, "name": "Title", "info": {"text": args.get("text", "Hello"), "fontSize": args.get("fontSize", 100)},
                                "font": "Arial-BoldMT", "warnings": [], "verified": True}], "verified": True}
        if fn == "aeTextFonts":
            return {"missing": ["Ghost-Bold"], "used": [], "method": "missingOrSubstitutedFonts"}
        if fn == "aeTextTree":
            return {"layers": []}
        raise AssertionError(fn)


def ask(phrase, fake=None, raw=None):
    f = fake or Fake()
    m = match(phrase)
    assert m, phrase
    return run_command(m[0], m[1], Context(call=f, text=raw or phrase)), f


def steps_of(f, i=-1):
    return f.batches[i][0]


class Brand(unittest.TestCase):
    def test_defaults_and_files(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(text.brand(os.path.join(d, "none.json"))["font"], "ArialMT")
            p = os.path.join(d, "brand.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"fonts": {"regular": "Poppins-Regular", "bold": "Poppins-Bold"}, "colors": {"accent": "#00FF88"}, "currency": "USD"}, f)
            b = text.brand(p)
            self.assertEqual((b["font"], b["bold_font"], b["accent"], b["currency"]), ("Poppins-Regular", "Poppins-Bold", "#00FF88", "USD"))
            self.assertEqual(b["text"], "#FFFFFF")                      # untouched keys keep defaults
            with open(p, "w") as f:
                f.write("{broken")
            self.assertEqual(text.brand(p)["font"], "ArialMT")

    def test_hex(self):
        self.assertEqual(text.hex_rgb("#FFD400"), [1.0, 0.8314, 0.0])
        self.assertEqual(text.hex_rgb("f00"), [1.0, 0.0, 0.0])
        self.assertEqual(text.hex_rgb("nonsense"), [1.0, 1.0, 1.0])
        self.assertEqual(text.hex_rgb([255, 0, 0]), [1.0, 0.0, 0.0])

    def test_font_chain(self):
        f = text._fonts(text.brand("/nonexistent.json"), True)
        self.assertEqual(f, {"font": "Arial-BoldMT", "fallbackFonts": ["ArialMT"]})


class Prices(unittest.TestCase):
    def test_format(self):
        self.assertEqual(text.fmt_price(499), "₹499")
        self.assertEqual(text.fmt_price("1,499"), "₹1,499")
        self.assertEqual(text.fmt_price(1299999), "₹12,99,999")
        self.assertEqual(text.fmt_price(99.5), "₹99.50")
        self.assertEqual(text.fmt_price(1299, "USD"), "$1,299")
        self.assertEqual(text.fmt_price(1299999, "USD"), "$1,299,999")
        self.assertEqual(text.fmt_price(499, symbol=False), "499")
        self.assertEqual(text.fmt_price(499)[0], "\u20b9")

    def test_rupee_travels_as_json_escape(self):
        self.assertIn("\\u20b9499", json.dumps({"text": text.fmt_price(499)}))

    def test_percent(self):
        self.assertEqual(text.pct_off(499, 699), 29)
        self.assertEqual(text.pct_off(700, 1000), 30)
        with self.assertRaises(SkillError):
            text.pct_off(699, 499)
        with self.assertRaises(SkillError):
            text.parse_amount("free")

    def test_currency_words(self):
        self.assertEqual(text.currency_from("rupees"), "INR")
        self.assertEqual(text.currency_from("rs"), "INR")
        self.assertEqual(text.currency_from("dollars"), "USD")
        self.assertEqual(text.currency_from("", "EUR"), "EUR")


class Presets(unittest.TestCase):
    def test_unit_counts(self):
        self.assertEqual(text.count_units("Hello world", "chars"), 11)
        self.assertEqual(text.count_units("Hello\rworld", "chars"), 10)
        self.assertEqual(text.count_units("a b  c", "words"), 3)
        self.assertEqual(text.count_units("one\rtwo\r\rthree", "lines"), 3)
        self.assertEqual(text.count_units("", "words"), 1)

    def test_every_preset_builds_in_and_out(self):
        for name in text.PRESETS:
            for d in ("in", "out"):
                s = text.preset_spec(name, "Free shipping on all orders\rToday only", d, 2.0)
                self.assertTrue(s["animators"], name)
                for a in s["animators"]:
                    for p in a["props"]:
                        self.assertTrue(p["match"].startswith("ADBE Text "), p)
                        self.assertTrue("value" in p or "keys" in p)

    def test_typewriter_timing(self):
        s = text.preset_spec("typewriter", "Hello world", "in", 2.0)
        self.assertEqual((s["unit"], s["units"], s["duration"]), ("chars", 11, 0.55))
        sel = s["animators"][0]["selector"]
        self.assertEqual(sel["startKeys"], [{"t": 2.0, "v": 0, "interp": "linear"}, {"t": 2.55, "v": 100, "interp": "linear"}])
        self.assertEqual((sel["end"], sel["basedOn"], sel["smoothness"], sel["shape"]), (100, "chars", 0, "square"))
        self.assertEqual(s["animators"][0]["props"], [{"match": "ADBE Text Opacity", "value": 0}])

    def test_out_version_moves_the_end_not_the_start(self):
        s = text.preset_spec("typewriter", "Hello world", "out", 5.0)
        sel = s["animators"][0]["selector"]
        self.assertNotIn("startKeys", sel)
        self.assertEqual(sel["start"], 0)
        self.assertEqual([k["v"] for k in sel["endKeys"]], [0, 100])
        self.assertEqual([k["t"] for k in sel["endKeys"]], [5.0, 5.55])

    def test_duration_is_clamped_or_given(self):
        long = "x" * 400
        self.assertEqual(text.preset_spec("typewriter", long, "in", 0)["duration"], 4.0)
        self.assertEqual(text.preset_spec("typewriter", "hi", "in", 0)["duration"], 0.4)
        self.assertEqual(text.preset_spec("typewriter", long, "in", 0, duration=1.5)["duration"], 1.5)
        self.assertEqual(text.preset_spec("fade_up_word", "a b c d e f g h", "in", 0)["duration"], 1.44)
        self.assertEqual(text.preset_spec("fade_up_word", "a b c d e f g h", "in", 0, per_unit=0.1)["duration"], 0.8)

    def test_parameter_table(self):
        T = {k: (v.get("unit"), v["kind"], [p[0] for p in v["props"]]) for k, v in text.PRESETS.items()}
        self.assertEqual(T["fade_up_word"], ("words", "sweep", ["ADBE Text Opacity", "ADBE Text Position 3D"]))
        self.assertEqual(T["fade_in_char"], ("chars", "sweep", ["ADBE Text Opacity"]))
        self.assertEqual(T["slide_up_line"], ("lines", "sweep", ["ADBE Text Opacity", "ADBE Text Position 3D"]))
        self.assertEqual(T["pop_word"], ("words", "sweep", ["ADBE Text Opacity", "ADBE Text Scale 3D"]))
        self.assertEqual(T["tracking_in"], (None, "whole", ["ADBE Text Tracking Amount", "ADBE Text Opacity"]))
        self.assertEqual(T["blur_in"], (None, "whole", ["ADBE Text Blur", "ADBE Text Opacity"]))
        self.assertEqual(T["wipe_line"][0], "lines")
        self.assertTrue(text.PRESETS["random_fade"]["randomize"])
        s = text.preset_spec("fade_up_word", "a b", "in", 0)["animators"][0]
        self.assertEqual(s["props"][1], {"match": "ADBE Text Position 3D", "value": [0, 40, 0]})
        self.assertEqual(s["selector"]["basedOn"], "words")
        r = text.preset_spec("random_fade", "abcdef", "in", 0)["animators"][0]["selector"]
        self.assertEqual((r["randomize"], r["seed"]), (True, 1))
        self.assertEqual(text.preset_spec("slide_up_line", "a\rb", "in", 0)["animators"][0]["selector"]["basedOn"], "lines")

    def test_pop_has_an_overshoot_pulse_riding_the_front(self):
        s = text.preset_spec("pop_word", "pop the words now", "in", 1.0)
        self.assertEqual(len(s["animators"]), 2)
        pulse = s["animators"][1]
        self.assertEqual(pulse["props"], [{"match": "ADBE Text Scale 3D", "value": [118, 118, 100]}])
        sel = pulse["selector"]
        self.assertEqual((sel["shape"], sel["end"]), ("triangle", 50.0))              # 4 words, window two words wide
        ks = sel["offsetKeys"]
        self.assertEqual(ks[0]["v"], -25.0)
        self.assertEqual(ks[1]["v"], 100)                                              # leaves the text, nothing stays enlarged
        reveal = s["animators"][0]["selector"]["startKeys"]
        self.assertEqual(reveal[0]["t"], ks[0]["t"])
        self.assertAlmostEqual(ks[1]["t"], 1.0 + 0.6 * 1.25, places=3)                 # 4 words * 0.15 = 0.6 s, window exits at 1 + W/200
        self.assertGreater(s["duration"], 0.6)
        self.assertEqual(len(text.preset_spec("pop_word", "pop the words now", "out", 1.0)["animators"]), 1)

    def test_pulse_keys_math(self):
        k = text.pulse_keys(10, 2, 0.0, 1.0)
        self.assertEqual(k["end"], 20.0)
        self.assertEqual([x["v"] for x in k["offsetKeys"]], [-10.0, 100])
        self.assertAlmostEqual(k["tEnd"], 1.1)

    def test_whole_text_presets_key_the_properties(self):
        s = text.preset_spec("tracking_in", "Anything", "in", 3.0)
        a = s["animators"][0]
        self.assertEqual(a["props"][0], {"match": "ADBE Text Tracking Amount", "keys": [{"t": 3.0, "v": 60, "interp": "easy"}, {"t": 4.0, "v": 0, "interp": "easy"}]})
        self.assertEqual(a["props"][1]["keys"][0]["v"], 0)
        self.assertEqual(a["props"][1]["keys"][1]["v"], 100)
        out = text.preset_spec("blur_in", "Anything", "out", 3.0)["animators"][0]["props"][0]["keys"]
        self.assertEqual([k["v"] for k in out], [[0, 0], [30, 30]])

    def test_names_and_aliases(self):
        for phrase, want in [("typewriter", "typewriter"), ("word by word", "fade_up_word"), ("letter by letter", "fade_in_char"),
                             ("line by line", "slide_up_line"), ("pop the words", "pop_word"), ("tracking in", "tracking_in"),
                             ("blur in", "blur_in"), ("random fade", "random_fade"), ("wipe", "wipe_line"), ("fade_up_word", "fade_up_word")]:
            self.assertEqual(text.preset_name(phrase), want, phrase)
        self.assertIsNone(text.preset_name("zzz"))
        with self.assertRaises(SkillError):
            text.preset_spec("zzz", "x", "in", 0)
        with self.assertRaises(SkillError):
            text.preset_spec("typewriter", "x", "sideways", 0)

    def test_highlight_word(self):
        s = text.highlight_spec("Get it for free today", "free", [1, 0.8, 0])
        sel = s["animators"][0]["selector"]
        self.assertEqual((sel["units"], sel["basedOn"], sel["start"], sel["end"]), ("index", "words", 3, 4))
        self.assertEqual(s["animators"][0]["props"][0], {"match": "ADBE Text Fill Color", "value": [1, 0.8, 0, 1]})
        s = text.highlight_spec("Free, free!", "free", [1, 0, 0], start=2.0, at=3.5, occurrence=2)
        self.assertEqual(s["index"], 1)
        self.assertEqual(s["animators"][0]["selector"]["endKeys"], [{"t": 2.0, "v": 1, "interp": "hold"}, {"t": 3.5, "v": 2, "interp": "hold"}])
        with self.assertRaises(SkillError):
            text.highlight_spec("nothing here", "free", [1, 0, 0])


class Kinetic(unittest.TestCase):
    WORDS = [{"word": "This", "start": 1.0, "end": 1.2}, {"word": "is", "start": 1.25, "end": 1.4}, {"word": "free", "start": 1.5, "end": 1.9},
             {"word": "shipping", "start": 1.95, "end": 2.4}, {"word": "today", "start": 2.45, "end": 2.9}, {"word": "only", "start": 5.0, "end": 5.3}]

    def test_grouping(self):
        lines = text.group_lines(self.WORDS, max_words=4)
        self.assertEqual([l["text"] for l in lines], ["This is free shipping", "today", "only"])
        self.assertEqual(lines[0]["start"], 1.0)
        self.assertLessEqual(lines[0]["end"], lines[1]["start"])                         # lines never overlap
        self.assertEqual(lines[1]["end"], 3.25)                                          # hold after the last word
        self.assertEqual([l["text"] for l in text.group_lines(self.WORDS, max_words=9, max_chars=12)][:2], ["This is free", "shipping"])
        self.assertEqual(text.group_lines([]), [])

    def test_pop_keys_switch_words_on_at_their_own_times(self):
        ln = text.group_lines(self.WORDS[:3])[0]
        an = text.kinetic_spec(ln, "pop", {"accent": [1, 0.8, 0]})
        reveal = an[0]["selector"]
        self.assertEqual([(k["t"], k["v"], k["interp"]) for k in reveal["startKeys"]], [(1.0, 1, "hold"), (1.25, 2, "hold"), (1.5, 3, "hold")])
        self.assertEqual((reveal["units"], reveal["end"]), ("index", 3))
        flash = an[1]["selector"]
        self.assertEqual(flash["startKeys"][0], {"t": 1.0, "v": 0, "interp": "hold"})
        self.assertEqual(flash["endKeys"][0], {"t": 1.0, "v": 1, "interp": "hold"})
        self.assertEqual(flash["startKeys"][1]["t"], 1.18)                               # the pulse is parked again 0.18 s later
        self.assertEqual(flash["startKeys"][1]["v"], 3)
        self.assertEqual(len(text.kinetic_spec(ln, "reveal", {"accent": [1, 0, 0]})), 1)

    def test_highlight_style(self):
        ln = text.group_lines(self.WORDS[:3])[0]
        an = text.kinetic_spec(ln, "highlight", {"accent": [1, 0.8, 0]})
        sel = an[0]["selector"]
        self.assertEqual([k["v"] for k in sel["startKeys"]], [0, 1, 2])
        self.assertEqual([k["v"] for k in sel["endKeys"]], [1, 2, 3])
        self.assertEqual(an[0]["props"][0]["match"], "ADBE Text Fill Color")

    def test_tool_builds_one_layer_per_line(self):
        f = Fake(snap(layers=[]))
        r = run_tool("ae_text", {"action": "kinetic", "words": self.WORDS, "style": "pop"}, Context(call=f))
        self.assertEqual(r["lines"], 3)
        steps = steps_of(f)
        self.assertEqual([s["fn"] for s in steps], ["aeTextAdd", "aeTextAnimate"] * 3)
        first = steps[0]["args"]
        self.assertEqual((first["start"], first["text"]), (1.0, "This is free shipping"))
        self.assertAlmostEqual(first["duration"], steps_of(f)[0]["args"]["duration"])
        self.assertEqual(steps[1]["args"]["layer"], first["name"])
        with self.assertRaises(SkillError):
            run_tool("ae_text", {"action": "kinetic", "words": []}, Context(call=f))


class Layout(unittest.TestCase):
    def comps(self):
        for key, p in platforms.PLATFORMS.items():
            yield key, {"width": p["width"], "height": p["height"]}

    def test_lower_third_inside_every_safe_zone(self):
        for key, c in self.comps():
            safe = text.safe_px(c, key)
            for name, role in [("Rahul Sharma", "Founder"), ("Dr. Priyanka Venkataraghavan-Subramaniam", "Chief Executive Officer and Co-Founder"), ("Al", "")]:
                lay = text.lower_third_layout(c["width"], c["height"], safe, name, role)
                l, t, r, b = lay["box"]
                self.assertGreaterEqual(l, safe["left"], (key, name))
                self.assertLessEqual(r, c["width"] - safe["right"] + 1, (key, name, lay))
                self.assertGreaterEqual(t, safe["top"], (key, name))
                self.assertAlmostEqual(b, c["height"] - safe["bottom"], delta=1)
                self.assertGreater(lay["namePos"][1], t)
                if role:
                    self.assertGreater(lay["rolePos"][1], lay["namePos"][1])
                self.assertEqual(lay["rolePos"] is None, not role)

    def test_long_names_shrink(self):
        c = {"width": 1080, "height": 1920}
        safe = text.safe_px(c, "reels")
        small = text.lower_third_layout(1080, 1920, safe, "Rahul", "Founder")
        big = text.lower_third_layout(1080, 1920, safe, "Dr. Priyanka Venkataraghavan-Subramaniam", "Founder")
        self.assertLess(big["nameSize"], small["nameSize"])

    def test_platform_detection(self):
        self.assertEqual(text.platform_key({"width": 1920, "height": 1080}), "youtube")
        self.assertEqual(text.platform_key({"width": 1080, "height": 1350}), "portrait45")
        self.assertEqual(text.platform_key({"width": 1080, "height": 1920}, "tiktok"), "tiktok")
        self.assertEqual(text.platform_key({"width": 1080, "height": 1920}, "insta reels"), "reels")
        self.assertEqual(text.safe_px({"width": 1080, "height": 1920}, "tiktok"), {"top": 250, "bottom": 480, "left": 65, "right": 173})

    def test_steps_carry_the_safe_zone(self):
        for key, c in self.comps():
            steps, info = text.lower_third_steps(c, "Rahul Sharma", "Founder", text.brand("/none"), set(), key)
            safe = text.safe_px(c, key)
            for fn, a in steps:
                if fn == "aeTextAdd":
                    self.assertEqual(a["place"]["safe"], safe, key)
            steps, _ = text.price_tag_steps(c, 499, text.brand("/none"), set(), 699, platform=key)
            self.assertEqual(steps[0][1]["place"]["safe"], safe)

    def test_names_stay_unique(self):
        taken = {"Nimbus LT Name", "Nimbus LT Role"}
        steps, info = text.lower_third_steps(COMP, "A", "B", text.brand("/none"), taken)
        self.assertEqual(steps[0][1]["name"], "Nimbus LT Name 2")
        self.assertEqual(steps[2][1]["targets"], ["Nimbus LT Name 2", "Nimbus LT Role 2"])


class Blocks(unittest.TestCase):
    def test_lower_third_command(self):
        out, f = ask("lower third with name rahul sharma, founder", Fake(snap([])), raw="Lower third with name Rahul Sharma, Founder")
        self.assertIn("Rahul Sharma", out)
        steps = steps_of(f)
        self.assertEqual([s["fn"] for s in steps], ["aeTextAdd", "aeTextAdd", "aeTextBox", "aeTextInOut"])
        self.assertEqual((steps[0]["args"]["text"], steps[1]["args"]["text"]), ("Rahul Sharma", "Founder"))
        self.assertEqual(steps[2]["args"]["targets"], [steps[0]["args"]["name"], steps[1]["args"]["name"]])
        self.assertEqual(f.batches[-1][1]["groupLabel"], "Nimbus lower third")             # one undo group

    def test_lower_third_without_role_and_lowercase_voice(self):
        out, f = ask("lower third with name rahul sharma", Fake(snap([])))
        self.assertEqual([s["fn"] for s in steps_of(f)], ["aeTextAdd", "aeTextBox", "aeTextInOut"])
        self.assertEqual(steps_of(f)[0]["args"]["text"], "Rahul Sharma")

    def test_price_tag(self):
        out, f = ask("price tag 499 rupees", Fake(snap([])))
        steps = steps_of(f)
        self.assertEqual(steps[0]["args"]["text"], "₹499")
        self.assertEqual([s["fn"] for s in steps], ["aeTextAdd", "aeTextBox", "aeTextInOut"])
        self.assertIn("₹499", out)

    def test_price_with_compare_strike_and_badge(self):
        out, f = ask("price 499 was 699", Fake(snap([])))
        steps = steps_of(f)
        texts = [s["args"]["text"] for s in steps if s["fn"] == "aeTextAdd"]
        self.assertEqual(texts, ["₹499", "₹699", "-29%"])
        kinds = [s["args"].get("kind", "box") for s in steps if s["fn"] == "aeTextBox"]
        self.assertEqual(sorted(kinds), ["box", "box", "strike"])
        was = steps[1]["args"]
        self.assertEqual(was["place"]["rel"]["side"], "right")
        self.assertIn("-29%", out)

    def test_price_no_badge_and_custom_label(self):
        steps, info = text.price_tag_steps(COMP, 499, text.brand("/none"), set(), 699, badge=False)
        self.assertNotIn("badge", info)
        steps, info = text.price_tag_steps(COMP, 499, text.brand("/none"), set(), None, badge="NEW")
        self.assertEqual(info["badge"], "NEW")
        steps, info = text.price_tag_steps(COMP, 1499, text.brand("/none"), set(), currency="USD")
        self.assertEqual(info["price"], "$1,499")

    def test_sale_badge(self):
        out, f = ask("add a sale badge 30 percent off", Fake(snap([])))
        steps = steps_of(f)
        self.assertEqual(steps[0]["args"]["text"], "30% OFF")
        self.assertEqual(steps[1]["args"]["roundness"], 200)
        f = Fake(snap([]))                                       # no percent: the tool still makes a plain SALE badge
        run_tool("ae_text", {"action": "sale_badge"}, Context(call=f))
        self.assertEqual(steps_of(f)[0]["args"]["text"], "SALE")

    def test_title_card_and_cta_through_the_tool(self):
        f = Fake(snap([]))
        run_tool("ae_text", {"action": "title_card", "text": "Big Sale", "subtitle": "This weekend"}, Context(call=f))
        fns = [s["fn"] for s in steps_of(f)]
        self.assertEqual(fns, ["aeTextAdd", "aeTextAdd", "aeTextInOut"])
        self.assertEqual(steps_of(f)[1]["args"]["place"]["rel"]["to"], steps_of(f)[0]["args"]["name"])
        run_tool("ae_text", {"action": "cta", "text": "Shop now"}, Context(call=f))
        self.assertEqual([s["fn"] for s in steps_of(f)], ["aeTextAdd", "aeTextBox", "aeTextInOut"])

    def test_add_text(self):
        out, f = ask("add text hello", Fake(snap([])), raw="Add text Hello")
        a = steps_of(f)[0]["args"]
        self.assertEqual(a["text"], "Hello")
        self.assertEqual((a["font"], a["fallbackFonts"]), ("Arial-BoldMT", ["ArialMT"]))
        self.assertEqual(a["place"]["safe"], text.safe_px(COMP, "shorts"))
        self.assertEqual(a["fill"], [1.0, 1.0, 1.0])
        self.assertIn("Hello", out)

    def test_needs_a_comp(self):
        f = Fake(dict(snap(), comp=None))
        with self.assertRaises(SkillError):
            ask("add text hello", f)


class Editing(unittest.TestCase):
    def test_change_text_keeps_the_users_capitals(self):
        out, f = ask("change the text to hello world", raw="Change the text to Hello World")
        self.assertEqual(f.set_args["text"], "Hello World")
        self.assertEqual(f.set_args["layers"], [1])

    def test_bigger_and_smaller(self):
        _, f = ask("make the text bigger")
        self.assertEqual(f.set_args["sizeFactor"], 1.25)
        _, f = ask("make the text a bit smaller")
        self.assertAlmostEqual(f.set_args["sizeFactor"], 1 / 1.12, places=3)

    def test_bold_yellow(self):
        _, f = ask("make it bold yellow")
        a = f.set_args
        self.assertEqual(a["fill"], text.hex_rgb("#FFD400"))
        self.assertEqual(a["font"], "Arial-BoldMT")
        self.assertTrue(a["fauxBoldOnFallback"])
        _, f = ask("make it all caps white")
        self.assertTrue(f.set_args["allCaps"])
        self.assertNotIn("fauxBoldOnFallback", f.set_args)

    def test_selected_text_layer_wins_else_the_top_one(self):
        f = Fake(snap([L(1, "A"), L(2, "B", sel=True), L(3, "Plate", "solid")]))
        ask("make the text bigger", f)
        self.assertEqual(f.set_args["layers"], [2])
        f = Fake(snap([L(1, "Plate", "solid"), L(2, "B"), L(3, "C")]))
        ask("make the text bigger", f)
        self.assertEqual(f.set_args["layers"], [2])
        with self.assertRaises(SkillError):
            ask("make the text bigger", Fake(snap([L(1, "Plate", "solid")])))

    def test_fonts(self):
        out, _ = ask("which fonts are missing")
        self.assertIn("Ghost-Bold", out)
        r = run_tool("ae_text", {"action": "fonts", "fonts": ["ArialMT"]}, Context(call=Fake()))
        self.assertEqual(r["method"], "missingOrSubstitutedFonts")

    def test_tool_edit_and_read(self):
        f = Fake()
        r = run_tool("ae_text", {"action": "edit", "size": 120, "color": "#ff0000"}, Context(call=f))
        self.assertEqual(f.set_args["fontSize"], 120.0)
        self.assertEqual(f.set_args["fill"], [1.0, 0.0, 0.0])
        self.assertTrue(r["verified"])
        with self.assertRaises(SkillError):
            run_tool("ae_text", {"action": "edit"}, Context(call=f))


class Animation(unittest.TestCase):
    def test_typewriter_command(self):
        out, f = ask("typewriter this")
        body = steps_of(f)[0]["args"]
        self.assertEqual(steps_of(f)[0]["fn"], "aeTextAnimate")
        sel = body["animators"][0]["selector"]
        self.assertEqual(sel["startKeys"][0]["t"], 2.0)                                  # the layer's in point
        self.assertEqual(sel["startKeys"][1]["t"], 2.0 + round(len("Hello brave new world") * 0.05, 4))
        self.assertIn("Typewriter in", out)

    def test_word_by_word_and_hinglish(self):
        for phrase, preset in [("fade in word by word", "fade_up_word"), ("text ko word by word lao", "fade_up_word"),
                               ("fade in letter by letter", "fade_in_char"), ("isko line by line lao", "slide_up_line"), ("pop the words in", "pop_word"),
                               ("tracking in", "tracking_in"), ("blur in", "blur_in"), ("wipe by line", "wipe_line"), ("random fade", "random_fade")]:
            out, f = ask(phrase)
            label = text.PRESETS[preset]["label"]
            self.assertIn(label, steps_of(f)[0]["args"]["animators"][0]["name"], phrase)

    def test_animate_out_uses_the_last_preset_and_the_layer_end(self):
        text._LAST.clear()
        ask("pop the words in")
        out, f = ask("animate the text out")
        body = steps_of(f)[0]["args"]
        sel = body["animators"][0]["selector"]
        self.assertEqual(len(body["animators"]), 1)
        self.assertIn("out", body["animators"][0]["name"])
        dur = sel["endKeys"][1]["t"] - sel["endKeys"][0]["t"]
        self.assertAlmostEqual(sel["endKeys"][1]["t"], 6.0, places=3)                    # ends at the layer's out point
        self.assertAlmostEqual(sel["endKeys"][0]["t"], 6.0 - dur, places=3)
        self.assertFalse(body["clear"])

    def test_highlight_command(self):
        out, f = ask("highlight the word brave")
        sel = steps_of(f)[0]["args"]["animators"][0]["selector"]
        self.assertEqual((sel["start"], sel["end"]), (1, 2))
        self.assertIn("brave", out)
        with self.assertRaises(SkillError):
            ask("highlight the word nothing")

    def test_one_group_per_change(self):
        f = Fake()
        ctx = Context(call=f, text="typewriter this")
        m = match("typewriter this")
        run_command(m[0], m[1], ctx)
        self.assertEqual(f.batches[-1][1]["groupLabel"], "Nimbus text typewriter in")
        self.assertTrue(f.batches[-1][1]["stopOnError"])

    def test_tools(self):
        f = Fake()
        r = run_tool("ae_text_preset", {"preset": "list"}, Context(call=f))
        self.assertIn("typewriter", r["presets"])
        r = run_tool("ae_text_preset", {"preset": "typewriter", "duration": 2}, Context(call=f))
        self.assertEqual(r["seconds"], 2)
        r = run_tool("ae_text_animate", {}, Context(call=f))                             # no animators: just reads the tree
        self.assertEqual(r, {"layers": []})
        run_tool("ae_text_animate", {"animators": [{"props": [{"match": "ADBE Text Opacity", "value": 0}], "selector": {"start": 0}}], "clear": True}, Context(call=f))
        self.assertTrue(steps_of(f)[0]["args"]["clear"])
        with self.assertRaises(SkillError):
            run_tool("ae_text_preset", {"preset": "highlight_word"}, Context(call=f))

    def test_failed_step_is_a_plain_error(self):
        class Bad(Fake):
            def __call__(self, fn, args=None, timeout=30.0):
                if fn == "aeBatch":
                    return {"results": [{"ok": False, "error": "this layer cannot take another text animator"}]}
                return super().__call__(fn, args, timeout)
        with self.assertRaises(SkillError) as cm:
            ask("typewriter this", Bad())
        self.assertIn("cannot take another text animator", str(cm.exception))


class Routing(unittest.TestCase):
    def test_every_example_routes_here(self):
        mine = [c for c in core.COMMANDS if c.module == "ae.text"]
        self.assertGreaterEqual(len(mine), 15)
        for c in mine:
            for ex in c.examples:
                self.assertEqual(match(ex)[0].name, c.name, ex)

    def test_the_spec_phrases(self):
        want = {"add text hello": "ae_text_add", "lower third with name rahul sharma, founder": "ae_text_lower_third",
                "price tag 499 rupees": "ae_text_price", "price 499 was 699": "ae_text_price", "add a sale badge 30 percent off": "ae_text_sale_badge",
                "change the text to hello": "ae_text_change", "make the text bigger": "ae_text_size", "make it bold yellow": "ae_text_style",
                "typewriter this": "ae_text_typewriter", "fade in word by word": "ae_text_word_by_word", "pop the words in": "ae_text_pop",
                "animate the text out": "ae_text_out", "tracking in": "ae_text_tracking", "highlight the word free": "ae_text_highlight",
                "which fonts are missing": "ae_text_fonts", "text ko word by word lao": "ae_text_word_by_word"}
        for p, n in want.items():
            self.assertEqual(match(p)[0].name, n, p)

    def test_tools_registered(self):
        for t in ("ae_text", "ae_text_animate", "ae_text_preset"):
            self.assertIn(t, core.TOOLS)
            self.assertEqual(core.TOOLS[t].module, "ae.text")
        self.assertTrue(core.find_tools("typewriter text animation"))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class AgainstTheHostFake(unittest.TestCase):
    """The steps Python builds, run through the real host code on the fake After Effects of tests/ae_text.cjs."""

    def run_steps(self, steps, comp=None):
        arg = json.dumps({"comp": comp or {"width": COMP["width"], "height": COMP["height"], "time": 1, "duration": 20}})
        p = subprocess.run(["node", os.path.join(HERE, "ae_text.cjs"), "--steps", arg], input=json.dumps([{"fn": f, "args": a} for f, a in steps]),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        for i, r in enumerate(out["result"]["results"]):
            self.assertTrue(r["ok"], (steps[i][0], r))
        self.assertEqual((out["begin"], out["end"], out["staleHits"]), (1, 1, 0))
        return out

    def test_every_block_on_every_platform(self):
        for key, p in platforms.PLATFORMS.items():
            c = {"width": p["width"], "height": p["height"], "time": 1, "duration": 20, "fps": 30}
            b = text.brand("/none")
            for fn in (lambda: text.lower_third_steps(c, "Rahul Sharma", "Founder", b, set(), key, 1.0),
                       lambda: text.price_tag_steps(c, 499, b, set(), 699, platform=key, start=1.0),
                       lambda: text.sale_badge_steps(c, "30% OFF", b, set(), key, 1.0),
                       lambda: text.title_card_steps(c, "Big Sale", "This weekend", b, set(), key, 1.0),
                       lambda: text.cta_steps(c, "Shop now", b, set(), key, 1.0)):
                steps, info = fn()
                out = self.run_steps(steps, comp=c)
                names = {l["name"] for l in out["layers"]}
                for n in info["layers"]:
                    self.assertIn(n, names, (key, n))

    def test_price_texts_reach_the_host_intact(self):
        steps, _ = text.price_tag_steps(COMP, 1299999, text.brand("/none"), set(), 1599999)
        out = self.run_steps(steps)
        self.assertIn("\u20b912,99,999", [l["text"] for l in out["layers"]])
        self.assertIn("-19%", [l["text"] for l in out["layers"]])

    def test_every_preset_on_the_fake(self):
        for name in text.PRESETS:
            for d in ("in", "out"):
                spec = text.preset_spec(name, "Free shipping on all orders", d, 2.0)
                steps = [("aeTextAdd", {"text": "Free shipping on all orders", "name": "T"}),
                         ("aeTextAnimate", {"layer": "T", "animators": spec["animators"]})]
                out = self.run_steps(steps)
                tree = next(l for l in out["layers"] if l["name"] == "T")["tree"]
                self.assertEqual(len(tree), len(spec["animators"]), name)
                for a, want in zip(tree, spec["animators"]):
                    self.assertEqual([p["match"] for p in a["props"]], [p["match"] for p in want["props"]], name)

    def test_kinetic_and_highlight_on_the_fake(self):
        f = Fake(snap([]))
        run_tool("ae_text", {"action": "kinetic", "words": Kinetic.WORDS, "style": "pop"}, Context(call=f))
        out = self.run_steps([(s["fn"], s["args"]) for s in steps_of(f)])
        self.assertEqual(len([l for l in out["layers"] if l["type"] == "TextLayer"]), 3)
        spec = text.highlight_spec("Get it for free", "free", [1, 0, 0])
        out = self.run_steps([("aeTextAdd", {"text": "Get it for free", "name": "T"}), ("aeTextAnimate", {"layer": "T", "animators": spec["animators"]})])
        sel = next(l for l in out["layers"] if l["name"] == "T")["tree"][0]["selectors"][0]
        adv = {a["match"]: a["value"] for a in sel["advanced"]}
        self.assertEqual((adv["ADBE Text Range Units"], adv["ADBE Text Range Type2"]), (2, 3))
        idx = {c["match"]: c["value"] for c in sel["children"]}
        self.assertEqual((idx["ADBE Text Index Start"], idx["ADBE Text Index End"]), (3, 4))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class HostSuite(unittest.TestCase):
    def test_node_suite(self):
        p = subprocess.run(["node", os.path.join(HERE, "ae_text.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout[-3000:] + p.stderr[-1000:])
        self.assertIn("passed", p.stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class SmokeFile(unittest.TestCase):
    """tools/smoke_checks/ae_text.py run against the fake host: catches typos in the checks before they meet the laptop."""

    def test_checks_pass_on_the_fake(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("smoke_ae_text", os.path.join(HERE, "..", "tools", "smoke_checks", "ae_text.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.APP, "ae")
        self.assertGreaterEqual(len(mod.CHECKS), 20)
        proc = subprocess.Popen(["node", os.path.join(HERE, "ae_text.cjs"), "--serve", json.dumps({"comp": {"width": 1080, "height": 1920, "time": 0, "duration": 20}})],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

        def call(fn, args=None, timeout=30):
            proc.stdin.write(json.dumps({"fn": fn, "args": args or {}}) + "\n")
            proc.stdin.flush()
            r = json.loads(proc.stdout.readline())
            if isinstance(r, dict) and "__error" in r:
                raise RuntimeError(f"{fn}: {r['__error']}")
            return r
        try:
            for name, fn, meta in mod.CHECKS:
                self.assertIn("mutates", meta)
                r = fn(call)
                self.assertTrue(isinstance(r, str) or (isinstance(r, tuple) and r[0] == "skip"), (name, r))
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
