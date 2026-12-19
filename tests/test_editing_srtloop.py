"""SRT fix loop: parse/format, edit operations and renumbering, round trip, apply (native, fallback, overlays), commands."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
import premiere  # noqa: E402
from editing import captions as C  # noqa: E402
from editing import srtloop as S  # noqa: E402
from editing.core import SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

SAMPLE = """1
00:00:00,500 --> 00:00:02,000
Haan toh aaj hum dekhenge

2
00:00:02,100 --> 00:00:04,000
ki yeh product kaise
use karna hai

3
00:00:04,500 --> 00:00:06,000
Price sirf ₹499 hai

4
00:00:06,200 --> 00:00:08,000
shopyfy par order karo
"""


def cues():
    return S.parse_srt(SAMPLE)


def say(f, text, **kw):
    """Run an instant command the way nimbusd does: matched on the normalized text, the user's own text in ctx.text."""
    cmd, slots = match(text)
    return run_command(cmd, slots, ctx=f.context(text=text, **kw))


def vclip(name, s, e, **kw):
    d = {"name": name, "start": float(s), "end": float(e), "inPoint": 0.0, "outPoint": float(e) - float(s)}
    d.update(kw)
    return d


class Parse(unittest.TestCase):
    def test_parse_sample(self):
        c = cues()
        self.assertEqual(len(c), 4)
        self.assertEqual((c[0].start, c[0].end, c[0].text), (0.5, 2.0, "Haan toh aaj hum dekhenge"))
        self.assertEqual(c[1].text, "ki yeh product kaise\nuse karna hai")

    def test_round_trip_is_stable(self):
        once = S.format_srt(cues())
        self.assertEqual(S.format_srt(S.parse_srt(once)), once)
        self.assertEqual(once.strip().splitlines()[0], "1")

    def test_tolerant_input(self):
        text = "\ufeff1\r\n00:00:01.5 --> 00:00:02.25\r\nHello\r\n\r\n\r\n7\r\n00:00:03,000 --> 00:00:04,000\r\nWorld\r\n"
        c = S.parse_srt(text)
        self.assertEqual([(x.n, x.start, x.end, x.text) for x in c], [(1, 1.5, 2.25, "Hello"), (2, 3.0, 4.0, "World")])

    def test_garbage_blocks_dropped_and_sorted(self):
        c = S.parse_srt("nonsense\n\n2\n00:00:05,000 --> 00:00:06,000\nB\n\n1\n00:00:01,000 --> 00:00:02,000\nA\n")
        self.assertEqual([x.text for x in c], ["A", "B"])
        self.assertEqual([x.n for x in c], [1, 2])

    def test_devanagari_text_round_trip(self):
        text = "1\n00:00:00,000 --> 00:00:01,000\nहाँ तो आज\n"
        self.assertEqual(S.parse_srt(text)[0].text, "हाँ तो आज")
        self.assertEqual(S.format_srt(S.parse_srt(text)), text)

    def test_time_format(self):
        self.assertEqual(S.fmt_time(3661.0075), "01:01:01,008")
        self.assertEqual(S.fmt_time(-1), "00:00:00,000")


class Ops(unittest.TestCase):
    def test_set_text(self):
        e = S.op_set_text(cues(), 4, "Shopify par order karo")
        self.assertEqual(e.cues[3].text, "Shopify par order karo")
        self.assertEqual(e.changed, [4])
        self.assertEqual(e.span, (6.2, 8.0))
        self.assertEqual(cues()[3].text, "shopyfy par order karo", "input untouched")

    def test_set_text_errors(self):
        with self.assertRaises(SkillError):
            S.op_set_text(cues(), 9, "x")
        with self.assertRaises(SkillError):
            S.op_set_text(cues(), 1, "  ")
        with self.assertRaises(SkillError):
            S.op_set_text(cues(), "abc", "x")

    def test_replace_word_whole_word_case_insensitive(self):
        e = S.op_replace(cues(), "SHOPYFY", "Shopify")
        self.assertEqual(e.cues[3].text, "Shopify par order karo")
        self.assertEqual(e.changed, [4])
        e2 = S.op_replace(cues(), "hai", "he")
        self.assertEqual([c.n for c in e2.cues if "he" in c.text.split()], [2, 3])
        self.assertIn("Haan", e2.cues[0].text, "'hai' is not inside other words")
        self.assertEqual(e2.span, (2.1, 6.0))

    def test_replace_phrase_and_missing(self):
        e = S.op_replace(cues(), "aaj hum", "aaj humein")
        self.assertIn("aaj humein dekhenge", e.cues[0].text)
        with self.assertRaises(SkillError):
            S.op_replace(cues(), "nothing", "x")
        with self.assertRaises(SkillError):
            S.op_replace(cues(), "", "x")

    def test_replace_with_regex_chars_is_literal(self):
        c = [S.Cue(1, 0, 1, "price (499) here")]
        self.assertEqual(S.op_replace(c, "(499)", "[500]").cues[0].text, "price [500] here")

    def test_delete_renumbers(self):
        e = S.op_delete(cues(), 2)
        self.assertEqual([c.n for c in e.cues], [1, 2, 3])
        self.assertEqual(e.cues[1].text, "Price sirf ₹499 hai")
        self.assertEqual(e.span, (2.1, 4.0))

    def test_split_middle(self):
        e = S.op_split(cues(), 2)
        self.assertEqual(len(e.cues), 5)
        a, b = e.cues[1], e.cues[2]
        self.assertEqual(a.text + " " + b.text, "ki yeh product kaise use karna hai")
        self.assertEqual((a.start, b.end), (2.1, 4.0))
        self.assertEqual(a.end, b.start)
        self.assertTrue(2.1 < a.end < 4.0)
        self.assertEqual([c.n for c in e.cues], [1, 2, 3, 4, 5])
        self.assertEqual(e.changed, [2, 3])

    def test_split_after_word_and_at_seconds(self):
        e = S.op_split(cues(), 1, after_word="toh")
        self.assertEqual((e.cues[0].text, e.cues[1].text), ("Haan toh", "aaj hum dekhenge"))
        e2 = S.op_split(cues(), 1, at_seconds=1.25)
        self.assertEqual(e2.cues[0].end, 1.25)
        with self.assertRaises(SkillError):
            S.op_split(cues(), 1, at_seconds=5)
        with self.assertRaises(SkillError):
            S.op_split(cues(), 1, after_word="zzz")
        with self.assertRaises(SkillError):
            S.op_split([S.Cue(1, 0, 1, "one")], 1)

    def test_merge(self):
        e = S.op_merge(cues(), 3, 4)
        self.assertEqual(len(e.cues), 3)
        self.assertEqual(e.cues[2].text, "Price sirf ₹499 hai shopyfy par order karo")
        self.assertEqual((e.cues[2].start, e.cues[2].end), (4.5, 8.0))
        self.assertEqual(e.span, (4.5, 8.0))
        self.assertEqual(S.op_merge(cues(), 2, 1).cues[0].end, 4.0, "order of the numbers does not matter")

    def test_merge_only_neighbours(self):
        with self.assertRaises(SkillError):
            S.op_merge(cues(), 1, 3)

    def test_merge_joins_two_line_text(self):
        self.assertNotIn("\n", S.op_merge(cues(), 2, 3).cues[1].text)

    def test_shift_later_and_earlier(self):
        e = S.op_shift(cues(), 0.5)
        self.assertEqual((e.cues[0].start, e.cues[0].end), (1.0, 2.5))
        self.assertEqual(e.span, (0.5, 8.5))
        e = S.op_shift(cues(), -0.25)
        self.assertEqual(e.cues[0].start, 0.25)

    def test_shift_before_zero_clamps_and_drops(self):
        e = S.op_shift(cues(), -1.0)
        self.assertEqual(e.cues[0].start, 0.0)
        self.assertEqual(e.cues[0].end, 1.0)
        e = S.op_shift(cues(), -2.5)
        self.assertEqual(len(e.cues), 3)
        self.assertIn("dropped", e.said)
        self.assertEqual([c.n for c in e.cues], [1, 2, 3])
        with self.assertRaises(SkillError):
            S.op_shift(cues(), 0)

    def test_next_after(self):
        self.assertEqual(S.next_after(cues(), 0.0).n, 1)
        self.assertEqual(S.next_after(cues(), 0.5).n, 2)
        self.assertEqual(S.next_after(cues(), 5.0).n, 4)
        with self.assertRaises(SkillError):
            S.next_after(cues(), 6.2)

    def test_chain_then_text_stable(self):
        e = S.op_replace(cues(), "shopyfy", "Shopify")
        e = S.op_split(e.cues, 4, after_word="Shopify")
        e = S.op_merge(e.cues, 4, 5)
        self.assertEqual(S.format_srt(e.cues).count("-->"), 4)
        self.assertIn("Shopify par order karo", S.format_srt(e.cues))


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"NIMBUS_CAPTIONS_DIR": self.tmp})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_safe_name(self):
        self.assertEqual(S.safe_name('My: "Edit"/v2?'), "My- -Edit-v2")
        self.assertEqual(S.safe_name("  ..  "), "sequence")
        self.assertEqual(S.safe_name("कैप्शन टेस्ट"), "कैप्शन टेस्ट")

    def test_write_keeps_previous_and_is_utf8(self):
        p = S.srt_path("Edit")
        S.write_cues(p, cues())
        S.write_cues(p, S.op_delete(cues(), 1).cues)
        self.assertTrue(os.path.isfile(p + ".prev"))
        with open(p + ".prev", "rb") as f:
            self.assertIn("₹499".encode("utf-8"), f.read())
        self.assertEqual(len(S.read_cues(p)), 3)
        self.assertFalse(os.path.exists(p + ".tmp"))
        with open(p, "rb") as f:
            self.assertNotIn(b"\r\n", f.read())

    def test_devanagari_sequence_name_and_text(self):
        p = S.srt_path("कैप्शन टेस्ट")
        S.write_cues(p, [S.Cue(1, 0, 1, "हाँ तो आज")])
        self.assertEqual(S.read_cues(p)[0].text, "हाँ तो आज")
        self.assertTrue(p.endswith("कैप्शन टेस्ट.srt"))

    def test_applied_copy_changes_with_text(self):
        p = S.srt_path("Edit")
        a = S.applied_copy(p, cues())
        b = S.applied_copy(p, S.op_set_text(cues(), 1, "x").cues)
        self.assertNotEqual(a, b)
        self.assertTrue(os.path.basename(a).startswith(S.PREFIX))
        self.assertEqual(a, S.applied_copy(p, cues()))

    def test_applied_copy_is_ascii_named_and_bom_for_unicode(self):
        p = S.srt_path("कैप्शन टेस्ट")
        a = S.applied_copy(p, [S.Cue(1, 0, 1, "हाँ तो आज")])
        self.assertTrue(os.path.basename(a).isascii(), a)
        self.assertTrue(os.path.basename(a).startswith(S.PREFIX))
        with open(a, "rb") as f:
            self.assertTrue(f.read().startswith(b"\xef\xbb\xbf"))
        plain = S.applied_copy(S.srt_path("Edit"), [S.Cue(1, 0, 1, "hello")])
        with open(plain, "rb") as f:
            self.assertFalse(f.read().startswith(b"\xef\xbb\xbf"))
        self.assertEqual(S.read_cues(a)[0].text, "हाँ तो आज")

    def test_native_text_warns_when_old_track_stays(self):
        msg = S._native_text({"verified": True, "tracksBefore": 1, "tracksAfter": 2, "cues": 3, "replaced": 0, "staleLeft": 0}, 3)
        self.assertIn("still there", msg)
        self.assertNotIn("still there", S._native_text({"verified": True, "tracksBefore": 1, "tracksAfter": 2, "cues": 3,
                                                        "replaced": 1, "staleLeft": 0}, 3))

    def test_burn_style_uses_a_devanagari_font(self):
        import types
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.srt"), os.path.join(d, "b.srt")
            S.write_cues(a, [S.Cue(1, 0, 1, "हाँ तो")])
            S.write_cues(b, [S.Cue(1, 0, 1, "haan toh")])
            win = types.SimpleNamespace(WIN=True)
            self.assertIn("FontName=Nirmala UI", S._burn_style(a, win))
            self.assertEqual(S._burn_style(b, win), "")

    def test_sidecar(self):
        S.remember("Edit", "overlay", style="bold", mode=None)
        self.assertEqual(S.read_sidecar("Edit"), {"kind": "overlay", "style": "bold"})
        self.assertEqual(S.read_sidecar("Other"), {})


class Handlers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"NIMBUS_CAPTIONS_DIR": os.path.join(self.tmp, "caps"), "NIMBUS_GRAPHICS_DIR": self.tmp,
                                                "NIMBUS_CAPTIONS_CONFIG": os.path.join(self.tmp, "none.json")})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        S._CURSOR.clear()
        self.rendered = []

        def fake_render(ass, w, h, fps, dur, style, font="", progress=None, stopped=None):
            path = os.path.join(self.tmp, f"nimbus-captions-{style}-{len(self.rendered)}.mov")
            with open(path, "wb") as fh:
                fh.write(b"x" * 2000)
            self.rendered.append({"ass": ass, "dur": dur, "path": path})
            return path
        p = mock.patch.object(C, "render_overlay", fake_render)
        p.start()
        self.addCleanup(p.stop)

    def fake(self, tl=None, native=True, verified=True):
        f = FakePremiere(tl or make_timeline(video=[[vclip("A", 0, 10)]], name="Edit"))
        self.native_calls = []

        def apply(a):
            self.native_calls.append(a)
            if not native:
                raise premiere.PremiereError("This Premiere cannot create caption tracks from a script (createCaptionTrack is missing)")
            return {"verified": verified, "tracksBefore": 1, "tracksAfter": 2, "cues": 4, "replaced": 1, "staleLeft": 0, "undoSteps": 2}
        f.on("nimbusCaptionsApplySrt", apply)
        f.on("nimbusCaptionsRemove", lambda a: {"removed": len([c for t in f.timeline["tracks"]["video"] for c in t["clips"]
                                                                 if c["name"].startswith("nimbus-captions-")])})
        f.on("nimbusCaptionsPlace", lambda a: {"track": a["trackFrom"], "trackName": f"V{a['trackFrom'] + 1}", "verified": True,
                                               "verifiedCount": len(json.loads(a["itemsJson"])), "placed": [],
                                               "count": len(json.loads(a["itemsJson"]))})
        return f

    def seed(self, name="Edit"):
        S.write_cues(S.srt_path(name), cues())

    def test_no_captions_yet(self):
        with self.assertRaises(SkillError) as e:
            run_command(*match("show caption 1"), ctx=self.fake().context())
        self.assertIn("add captions", str(e.exception))

    def test_fix_caption_rewrites_file_and_reapplies_in_one_call(self):
        self.seed()
        f = self.fake()
        msg = say(f, "fix caption 4 to say Shopify par order karo")
        self.assertEqual(S.read_cues(S.srt_path("Edit"))[3].text, "Shopify par order karo")
        self.assertEqual(len(f.called("nimbusCaptionsApplySrt")), 1)
        a = f.called("nimbusCaptionsApplySrt")[0]
        self.assertTrue(a["replace"])
        with open(a["srtPath"], encoding="utf-8") as fh:
            self.assertIn("Shopify par order karo", fh.read())
        self.assertIn("Caption 4 now says", msg)
        self.assertIn("rebuilt from the file", msg)
        self.assertEqual(self.rendered, [], "native path never renders")

    def test_user_capitals_survive_the_matcher(self):
        self.seed()
        f = self.fake()
        say(f, "Fix caption 2 to say NickFlix on YouTube")
        self.assertEqual(S.read_cues(S.srt_path("Edit"))[1].text, "NickFlix on YouTube")

    def test_change_word_everywhere(self):
        self.seed()
        f = self.fake()
        msg = say(f, "change shopyfy to Shopify in the captions")
        self.assertIn("Shopify par", S.read_cues(S.srt_path("Edit"))[3].text)
        self.assertIn("1 time", msg)
        with self.assertRaises(SkillError):
            run_command(*match("change zzz to y in the captions"), ctx=f.context())

    def test_delete_split_merge_commands(self):
        self.seed()
        f = self.fake()
        run_command(*match("split caption 2"), ctx=f.context())
        self.assertEqual(len(S.read_cues(S.srt_path("Edit"))), 5)
        run_command(*match("merge caption 2 and 3"), ctx=f.context())
        self.assertEqual(len(S.read_cues(S.srt_path("Edit"))), 4)
        run_command(*match("delete caption 1"), ctx=f.context())
        self.assertEqual([c.n for c in S.read_cues(S.srt_path("Edit"))], [1, 2, 3])
        self.assertEqual(len(f.called("nimbusCaptionsApplySrt")), 3)

    def test_shift_phrases(self):
        for text, secs in [("shift captions by half a second", 0.5), ("move the captions earlier by 0.2 seconds", -0.2),
                           ("push all the captions by 250 ms", 0.25), ("nudge captions back by two seconds", -2.0),
                           ("shift the captions by 1 second later", 1.0), ("shift captions by a second", 1.0)]:
            self.seed()
            f = self.fake()
            run_command(*match(text), ctx=f.context())
            got = {c.text: c for c in S.read_cues(S.srt_path("Edit"))}
            self.assertAlmostEqual(got["Price sirf ₹499 hai"].start, max(0.0, 4.5 + secs), places=3, msg=text)

    def test_shift_frames(self):
        self.seed()
        f = self.fake()
        run_command(*match("shift captions by 12 frames"), ctx=f.context())
        self.assertAlmostEqual(S.read_cues(S.srt_path("Edit"))[0].start, 0.5 + 12 / 30.0, places=3)

    def test_show_and_next_move_the_playhead(self):
        self.seed()
        f = self.fake()
        msg = run_command(*match("show caption 3"), ctx=f.context())
        self.assertIn("Caption 3 of 4", msg)
        self.assertIn("Price sirf", msg)
        self.assertEqual(f.timeline["playhead"], 4.5)
        msg = run_command(*match("next caption"), ctx=f.context())
        self.assertIn("Caption 4 of 4", msg)
        self.assertEqual(f.timeline["playhead"], 6.2)
        with self.assertRaises(SkillError):
            run_command(*match("next caption"), ctx=f.context())
        self.assertFalse(f.called("nimbusCaptionsApplySrt"), "reading changes nothing")

    def test_reimport_after_hand_edit(self):
        self.seed()
        with open(S.srt_path("Edit"), "a", encoding="utf-8") as fh:
            fh.write("\n5\n00:00:08,500 --> 00:00:09,500\nbas itna hi\n")
        f = self.fake()
        msg = run_command(*match("reimport captions"), ctx=f.context())
        self.assertIn("Read 5 captions", msg)
        with open(f.called("nimbusCaptionsApplySrt")[0]["srtPath"], encoding="utf-8") as fh:
            self.assertIn("bas itna hi", fh.read())

    def test_unconfirmed_native_is_not_claimed(self):
        self.seed()
        f = self.fake(verified=False)
        msg = run_command(*match("delete caption 1"), ctx=f.context())
        self.assertIn("would not confirm", msg)
        self.assertNotIn("rebuilt", msg)

    def test_stale_old_track_is_reported(self):
        self.seed()
        f = self.fake()
        f.on("nimbusCaptionsApplySrt", {"verified": True, "tracksBefore": 1, "tracksAfter": 2, "cues": 3, "replaced": 0, "staleLeft": 1})
        self.assertIn("delete the old track", run_command(*match("delete caption 1"), ctx=f.context()))

    def test_native_missing_without_overlays_says_how_to_import(self):
        self.seed()
        f = self.fake(native=False)
        msg = run_command(*match("delete caption 1"), ctx=f.context())
        self.assertIn("import the file yourself", msg)
        self.assertEqual(len(S.read_cues(S.srt_path("Edit"))), 3, "the file is still edited")
        self.assertEqual(self.rendered, [])

    def test_capability_false_skips_the_native_call(self):
        self.seed()
        f = self.fake()
        with mock.patch.object(S, "_cap", lambda k: False):
            msg = run_command(*match("delete caption 1"), ctx=f.context())
        self.assertFalse(f.called("nimbusCaptionsApplySrt"))
        self.assertIn("import the file yourself", msg)

    def test_capability_is_told_what_happened(self):
        self.seed()
        seen = []
        with mock.patch.object(S, "_report", lambda k, r, ok: seen.append((k, r, ok))):
            run_command(*match("delete caption 1"), ctx=self.fake().context())
            run_command(*match("delete caption 1"), ctx=self.fake(native=False).context())
        self.assertEqual(seen, [("caption_track", "native", True), ("caption_track", "native", False)])

    def test_native_missing_with_overlays_redraws_only_the_touched_overlay(self):
        self.seed()
        tl = make_timeline(video=[[vclip("A", 0, 20)], [vclip("nimbus-captions-yellow-a.mov", 0.5, 4.0),
                                                       vclip("nimbus-captions-yellow-b.mov", 4.5, 8.0)]], name="Edit")
        f = self.fake(tl, native=False)
        S.remember("Edit", "overlay", style="yellow", mode="phrase")
        msg = say(f, "fix caption 4 to say Shopify par order karo")
        self.assertEqual(f.called("nimbusCaptionsApplySrt"), [], "overlay captions are redrawn, not rebuilt natively")
        rem = f.called("nimbusCaptionsRemove")[0]
        self.assertEqual((rem["fromSec"], rem["toSec"]), (4.5, 8.0), "only the overlay file touching caption 4")
        items = json.loads(f.called("nimbusCaptionsPlace")[0]["itemsJson"])
        self.assertEqual(len(items), len(self.rendered))
        self.assertTrue(all(i["start"] >= 4.5 - 1e-6 and i["end"] <= 8.0 + 1e-6 for i in items), items)
        text = " ".join(r["ass"] for r in self.rendered)
        self.assertIn("Shopify", text)
        self.assertNotIn("Haan", text, "other overlays are not redrawn")
        self.assertIn("redrew", msg)
        self.assertIn("the rest were left alone", msg)

    def test_overlay_kind_goes_straight_to_overlays(self):
        self.seed()
        tl = make_timeline(video=[[vclip("A", 0, 20)], [vclip("nimbus-captions-yellow-a.mov", 0.5, 8.0)]], name="Edit")
        f = self.fake(tl)
        S.remember("Edit", "overlay", style="bold")
        run_command(*match("delete caption 4"), ctx=f.context())
        self.assertFalse(f.called("nimbusCaptionsApplySrt"))
        self.assertTrue(f.called("nimbusCaptionsPlace"))

    def test_unknown_history_with_overlays_present_uses_overlays(self):
        self.seed()
        tl = make_timeline(video=[[vclip("A", 0, 20)], [vclip("nimbus-captions-yellow-a.mov", 0.5, 8.0)]], name="Edit")
        f = self.fake(tl)
        run_command(*match("delete caption 4"), ctx=f.context())
        self.assertFalse(f.called("nimbusCaptionsApplySrt"))

    def test_overlay_removal_shortfall_adds_nothing(self):
        self.seed()
        tl = make_timeline(video=[[vclip("A", 0, 20)], [vclip("nimbus-captions-yellow-a.mov", 0.5, 8.0)]], name="Edit")
        f = self.fake(tl)
        f.on("nimbusCaptionsRemove", {"removed": 0})
        S.remember("Edit", "overlay")
        with self.assertRaises(SkillError):
            run_command(*match("delete caption 4"), ctx=f.context())
        self.assertFalse(f.called("nimbusCaptionsPlace"))

    def test_cue_words_share_time_by_length(self):
        w = S.cue_words(S.Cue(1, 0.0, 2.0, "aa bbbb"))
        self.assertEqual([x["w"] for x in w], ["aa", "bbbb"])
        self.assertAlmostEqual(w[0]["e"], 2 / 3 * 1.0 * 1.0, places=2)
        self.assertEqual(w[-1]["e"], 2.0)
        self.assertEqual(S.cue_words(S.Cue(1, 0, 1, "  ")), [])

    def test_tool_actions(self):
        self.seed()
        f = self.fake()
        self.assertIn("Caption 2 of 4", run_tool("captions_srt_edit", {"action": "show", "n": 2}, f.context()))
        run_tool("captions_srt_edit", {"action": "fix", "n": 1, "text": "Namaste"}, f.context())
        run_tool("captions_srt_edit", {"action": "merge", "n": 1}, f.context())
        run_tool("captions_srt_edit", {"action": "shift", "seconds": -0.1}, f.context())
        self.assertEqual(len(S.read_cues(S.srt_path("Edit"))), 3)
        out = os.path.join(self.tmp, "out.srt")
        self.assertIn(out, run_tool("captions_srt_edit", {"action": "export", "path": out}, f.context()))
        with self.assertRaises(SkillError):
            run_tool("captions_srt_edit", {"action": "export", "path": out}, f.context())
        with self.assertRaises(SkillError):
            run_tool("captions_srt_edit", {"action": "dance"}, f.context())
        with self.assertRaises(SkillError):
            run_tool("captions_srt_edit", {"action": "shift"}, f.context())

    def test_edit_is_one_undo_group(self):
        from editing.core import HISTORY
        self.seed()
        before = len(HISTORY.items)
        run_command(*match("delete caption 1"), ctx=self.fake().context())
        self.assertEqual(len(HISTORY.items), before + 1)
        self.assertEqual(HISTORY.items[-1][0], "Delete caption 1")

    def test_commands_registered_and_not_shadowed(self):
        for text, name in [("fix caption 14 to say hello", "srtloop_fix"), ("change a to b in the captions", "srtloop_replace"),
                           ("show caption 14", "srtloop_show"), ("next caption", "srtloop_next"), ("delete caption 14", "srtloop_delete"),
                           ("split caption 14", "srtloop_split"), ("merge caption 14 and 15", "srtloop_merge"),
                           ("shift captions by half a second", "srtloop_shift"), ("reimport captions", "srtloop_reimport"),
                           ("export with burned captions", "srtloop_export_burned"), ("export captions", "captions_srt")]:
            m = match(text)
            self.assertIsNotNone(m, text)
            self.assertEqual(m[0].name, name, text)
        import premiere
        for text in ("fix caption 14 to say hello", "show caption 14", "next caption", "delete caption 14", "split caption 14",
                     "merge caption 14 and 15", "shift captions by half a second", "reimport captions", "export with burned captions"):
            self.assertIsNone(premiere.match_quick(text), text)


class SaveFromWords(unittest.TestCase):
    def test_save_words_makes_the_sequence_srt(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NIMBUS_CAPTIONS_DIR": d}):
            f = FakePremiere(make_timeline(name="My Edit: v2"))
            words = [{"w": "Hello", "s": 0.0, "e": 0.4}, {"w": "world.", "s": 0.5, "e": 0.9}, {"w": "Next", "s": 3.0, "e": 3.4}]
            path, cues_ = S.save_words(f.context(), words)
            self.assertEqual(os.path.basename(path), "My Edit- v2.srt")
            self.assertEqual([c.text for c in cues_], ["Hello world.", "Next"])
            self.assertEqual(S.read_cues(path)[0].text, "Hello world.")


class TrackCaptionsFlow(unittest.TestCase):
    """captions.track_captions now saves the sequence SRT and applies natively; burned captions save it too."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"NIMBUS_CAPTIONS_DIR": os.path.join(self.tmp, "caps"), "NIMBUS_GRAPHICS_DIR": self.tmp,
                                                "NIMBUS_CAPTIONS_CONFIG": os.path.join(self.tmp, "none.json")})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        speech = [{"w": "Hello", "s": 0.0, "e": 0.4}, {"w": "there", "s": 0.5, "e": 0.9}, {"w": "Rs.499", "s": 3.0, "e": 3.4}]
        p = mock.patch.object(C, "transcribe_media", lambda path, lang, ctx: [dict(w) for w in speech])
        p.start()
        self.addCleanup(p.stop)

    def test_add_captions_saves_srt_and_applies(self):
        f = FakePremiere(make_timeline(video=[[vclip("A", 0, 6)]], name="Edit"))
        f.on("nimbusCaptionsApplySrt", {"verified": True, "tracksBefore": 1, "tracksAfter": 2, "cues": 2, "replaced": 1, "staleLeft": 0})
        msg = run_command(*match("add captions"), ctx=f.context())
        self.assertTrue(os.path.isfile(S.srt_path("Edit")))
        self.assertIn("replaced the previous Nimbus caption track", msg)
        self.assertIn("fix caption 14", msg)
        self.assertEqual(S.read_sidecar("Edit")["kind"], "native")

    def test_native_unavailable_still_saves_the_file(self):
        f = FakePremiere(make_timeline(video=[[vclip("A", 0, 6)]], name="Edit"))
        f.on("nimbusCaptionsApplySrt", lambda a: (_ for _ in ()).throw(premiere.PremiereError("This Premiere cannot create caption tracks from a script")))
        msg = run_command(*match("add captions"), ctx=f.context())
        self.assertIn("import the file yourself", msg)
        self.assertTrue(os.path.isfile(S.srt_path("Edit")))

    def test_burned_captions_save_srt_and_remember_style(self):
        f = FakePremiere(make_timeline(video=[[vclip("A", 0, 6)]], name="Edit"))
        out = os.path.join(self.tmp, "nimbus-captions-bold-0.mov")
        with open(out, "wb") as fh:
            fh.write(b"x" * 2000)
        f.on("nimbusCaptionsPlace", lambda a: {"track": 1, "trackName": "V2", "verified": True, "verifiedCount": 1, "placed": [], "count": 1})
        with mock.patch.object(C, "render_overlay", lambda *a, **k: out):
            run_tool("captions_add", {"kind": "styled", "style": "bold"}, f.context())
        self.assertTrue(os.path.isfile(S.srt_path("Edit")))
        side = S.read_sidecar("Edit")
        self.assertEqual((side["kind"], side["style"]), ("overlay", "bold"))

    def test_export_captions_prefers_the_fixed_file(self):
        S.write_cues(S.srt_path("Edit"), [S.Cue(1, 0, 1, "fixed text")])
        f = FakePremiere(make_timeline(video=[[vclip("A", 0, 6)]], name="Edit"))
        msg = run_command(*match("export captions"), ctx=f.context())
        self.assertIn("1 caption", msg)
        self.assertIn("Edit.srt", msg)
        self.assertEqual(f.calls and [c for c in f.calls if c[0].startswith("nimbusCaptions")], [])


class BurnAtExport(unittest.TestCase):
    def test_filter_path_escaping_windows(self):
        p = S.ff_filter_path("C:\\Users\\नमस्ते\\Videos\\Nimbus\\Captions\\My Edit.srt")
        self.assertEqual(p, "C\\:/Users/नमस्ते/Videos/Nimbus/Captions/My Edit.srt")
        self.assertNotIn("\\U", p)

    def test_filter_path_escaping_special_chars(self):
        self.assertEqual(S.ff_filter_path("/a/it's [1], x;y.srt"), r"/a/it\'s \[1\]\, x\;y.srt")

    def test_burn_args(self):
        a = S.burn_args("in.mp4", "C:\\x\\a.srt", "out.mp4")
        vf = a[a.index("-vf") + 1]
        self.assertTrue(vf.startswith("subtitles=filename='C\\:/x/a.srt'"))
        self.assertEqual(a[-1], "out.mp4")
        self.assertIn("copy", a)

    def test_export_burned_exports_then_draws(self):
        import video
        from editing import export as E
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NIMBUS_CAPTIONS_DIR": os.path.join(d, "c")}):
            S.write_cues(S.srt_path("Edit"), [S.Cue(1, 0, 1, "hello")])
            exported = os.path.join(d, "Edit - YouTube 1080p.mp4")
            with open(exported, "wb") as fh:
                fh.write(b"v")
            ran = []

            def fake_export(ctx, preset, **kw):
                ran.append((preset, kw))
                E.JOBS.append({"path": exported, "mode": "direct", "state": "done"})
                return "Exported Edit.mp4."

            def fake_run(args, timeout=None, stopped=None):
                ran.append(args)
                with open(args[-1], "wb") as fh:
                    fh.write(b"burned")
                import subprocess
                return subprocess.CompletedProcess(args, 0, "", "")
            f = FakePremiere(make_timeline(name="Edit"))
            with mock.patch.object(E, "run_export", fake_export), mock.patch.object(video, "_run", fake_run), \
                    mock.patch.object(video, "ffmpeg_path", lambda: "ffmpeg"):
                msg = run_command(*match("export with burned captions"), ctx=f.context())
            self.assertEqual(ran[0][0], "youtube_1080")
            self.assertEqual(ran[0][1], {"mode": "direct", "wait": True})
            self.assertTrue(ran[1][-1].endswith("(burned captions).mp4"))
            self.assertIn("(burned captions).mp4", msg)

    def test_export_burned_needs_captions(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NIMBUS_CAPTIONS_DIR": d}):
            with self.assertRaises(SkillError):
                run_command(*match("export with burned captions"), ctx=FakePremiere(make_timeline(name="Edit")).context())


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class RealBurn(unittest.TestCase):
    def test_burn_draws_pixels(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "in.mp4")
            r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=320x180:d=2:r=10", "-f", "lavfi",
                                "-i", "anullsrc=r=16000:cl=mono", "-t", "2", "-shortest", "-c:v", "libx264", "-c:a", "aac", src], capture_output=True)
            if r.returncode != 0:
                self.skipTest("this ffmpeg cannot make a test video")
            srt = os.path.join(d, "it's [a] edit.srt")
            S.write_cues(srt, [S.Cue(1, 0, 2, "HELLO WORLD")])
            try:
                out = S.burn_into(src, srt)
            except SkillError as e:
                self.skipTest(f"this ffmpeg has no subtitles filter: {e}")
            self.assertTrue(out.endswith("(burned captions).mp4"))
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", out, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                                 capture_output=True).stdout
            self.assertTrue(any(b > 128 for b in raw), "white letters were drawn on the black frame")


class SmokeFile(unittest.TestCase):
    """tools/smoke_checks/pr_captions.py against recorded host answers (the real laptop run uses the live app)."""

    def load(self):
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "smoke_checks", "pr_captions.py")
        spec = importlib.util.spec_from_file_location("pr_captions_smoke", path)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_shape(self):
        m = self.load()
        self.assertEqual(m.APP, "premiere")
        for name, fn, opts in m.CHECKS:
            self.assertTrue(callable(fn))
            self.assertIn("mutates", opts)
        self.assertTrue(any("createCaptionTrack" in n for n, _, _ in m.CHECKS))

    def run_checks(self, answers):
        tmp = tempfile.mkdtemp()
        patch = mock.patch.object(tempfile, "gettempdir", lambda: tmp)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(shutil.rmtree, tmp, True)
        m = self.load()
        sent = []

        def call(fn, args=None, timeout=30):
            sent.append((fn, args))
            return answers[fn](args) if callable(answers[fn]) else answers[fn]
        return m, sent, {n: f for n, f, _ in m.CHECKS}, call

    GOOD = {"nimbusCaptionsProbe": {"hasSequence": True, "createCaptionTrack": "function", "captionTracks": "object", "importFiles": "function",
                                    "captionTrackCount": 0},
            "nimbusCaptionsApplySrt": {"readable": True, "verified": True, "tracksBefore": 0, "tracksAfter": 1, "cues": 3, "removedClips": 3,
                                       "replaced": 1, "staleLeft": 0}}

    def test_all_pass_on_a_good_premiere_and_write_real_files(self):
        m, sent, checks, call = self.run_checks(self.GOOD)
        for name, fn in checks.items():
            self.assertIsInstance(fn(call), str, name)
        for fn, args in sent:
            if fn == "nimbusCaptionsApplySrt":
                with open(args["srtPath"], encoding="utf-8") as fh:
                    self.assertIn("-->", fh.read())
        deva = [a["srtPath"] for f, a in sent if f == "nimbusCaptionsApplySrt"][-1]
        self.assertTrue(any("\u0900" <= ch <= "\u097f" for ch in deva), "the unicode-path check really uses a Devanagari path")

    def test_failures_say_why(self):
        m, sent, checks, call = self.run_checks(dict(self.GOOD, nimbusCaptionsProbe={"hasSequence": True, "createCaptionTrack": "undefined"}))
        with self.assertRaises(AssertionError) as e:
            checks["caption api typeof"](call)
        self.assertIn("redraw overlays", str(e.exception))
        m, sent, checks, call = self.run_checks(dict(self.GOOD, nimbusCaptionsApplySrt={"readable": True, "verified": True, "tracksBefore": 1,
                                                                                         "tracksAfter": 2, "removedClips": 0, "staleLeft": 1}))
        with self.assertRaises(AssertionError) as e:
            checks["srt replace previous nimbus caption track"](call)
        self.assertIn("could not be removed", str(e.exception))
        m, sent, checks, call = self.run_checks(dict(self.GOOD, nimbusCaptionsApplySrt={"readable": False, "verified": False}))
        with self.assertRaises(AssertionError):
            checks["srt import + createCaptionTrack readback"](call)


if __name__ == "__main__":
    unittest.main()
