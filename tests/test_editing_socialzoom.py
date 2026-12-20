"""Social zoom and hook: plan math (pieces, cover scale, ramp keys, emphasis, hook scoring), then every command against a fake Premiere."""
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402,F401
from editing import analysis, socialzoom as sz, zoom  # noqa: E402
from editing.core import SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def durations(pieces):
    return [round(b - a, 4) for a, b, _ in pieces]


def tiles(pieces, start, end):
    return abs(pieces[0][0] - start) < 1e-6 and abs(pieces[-1][1] - end) < 1e-6 and all(abs(a[1] - b[0]) < 1e-6 for a, b in zip(pieces, pieces[1:]))


class Plan(unittest.TestCase):
    def test_interval_alternates_levels(self):
        p = sz.interval_pieces(0, 20, 4, sz.DEFAULT_LEVELS, 30)
        self.assertEqual([lv for _, _, lv in p], [1.0, 1.12, 1.0, 1.2, 1.0])
        self.assertEqual([a for a, _, _ in p], [0, 4, 8, 12, 16])
        self.assertTrue(tiles(p, 0, 20))

    def test_interval_spacing_and_min_gap(self):
        p = sz.interval_pieces(0, 30, 2.5, sz.DEFAULT_LEVELS, 30, min_gap=1.0)
        self.assertTrue(all(d >= 1.0 - 1e-6 for d in durations(p)))
        p = sz.interval_pieces(0, 10, 1.0, sz.DEFAULT_LEVELS, 30, min_gap=2.0)       # asked closer than the minimum: the minimum wins
        self.assertTrue(all(d >= 2.0 - 1e-6 for d in durations(p)), durations(p))
        self.assertTrue(tiles(p, 0, 10))
        with self.assertRaises(SkillError):
            sz.interval_pieces(0, 10, 0.5)

    def test_interval_clip_edges(self):
        p = sz.interval_pieces(0, 8.5, 4, sz.DEFAULT_LEVELS, 30)                      # a 0.5 s tail joins the last stretch
        self.assertEqual([(a, b) for a, b, _ in p], [(0, 4), (4, 8.5)])
        p = sz.interval_pieces(10, 14, 4, sz.DEFAULT_LEVELS, 30)                      # exactly one interval: nothing to alternate
        self.assertEqual(len(p), 1)
        p = sz.interval_pieces(10.0, 37.4, 5, sz.DEFAULT_LEVELS, 29.97)               # not on zero, on a 29.97 frame grid
        self.assertTrue(all(abs(a * 29.97 - round(a * 29.97)) < 1e-6 for a, _, _ in p))
        self.assertTrue(tiles(p, round(10.0 * 29.97) / 29.97, round(37.4 * 29.97) / 29.97))

    def test_tidy_absorbs_short_stretches_and_joins_equals(self):
        p = sz.tidy([(0, 0.3, 1.2), (3, 5, 1.12), (5, 7, 1.12)], 0, 10, 30)
        self.assertEqual([(a, b, lv) for a, b, lv in p], [(0, 3, 1.0), (3, 7, 1.12), (7, 10, 1.0)])

    def test_punch_pieces_on_events(self):
        evs = [{"t0": 3.0, "t1": 3.4}, {"t0": 3.8, "t1": 4.2}, {"t0": 9.0, "t1": 9.5}, {"t0": 19.8, "t1": 20.0}]
        p = sz.punch_pieces(0, 20, evs, sz.PUNCH_LEVELS, 30)
        lv = [(round(a, 2), round(b, 2), x) for a, b, x in p]
        self.assertTrue(tiles(p, 0, 20))
        self.assertTrue(all(d >= 1.0 - 1e-6 for d in durations(p)))
        self.assertEqual(sorted({x for _, _, x in p}), [1.0, 1.12, 1.2])               # punch levels alternate, the rest is 100%
        self.assertEqual(lv[0][2], 1.0)
        self.assertAlmostEqual(lv[1][0], 2.94, 1)                                      # starts just before the word
        self.assertEqual(p[-1][2], 1.0)                                                # the word at the very end was too short to keep

    def test_sentence_pieces(self):
        p = sz.sentence_pieces(0, 20, [2, 6, 10, 14], sz.DEFAULT_LEVELS, 30)
        self.assertTrue(tiles(p, 0, 20))
        self.assertEqual([(a, b, lv) for a, b, lv in p], [(0, 6, 1.0), (6, 10, 1.12), (10, 14, 1.0), (14, 20, 1.2)])   # before and at the first sentence: 100%
        p = sz.sentence_pieces(0, 20, [2, 6, 6.4, 10, 14], sz.DEFAULT_LEVELS, 30)       # a sentence under the 1 s minimum is absorbed
        self.assertTrue(all(d >= 1.0 - 1e-6 for d in durations(p)), durations(p))
        self.assertEqual([a for a, _, _ in p], [0, 10, 14])

    def test_cover_scale_portrait_and_landscape(self):
        self.assertAlmostEqual(sz.cover_floor((1920, 1080), (1080, 1920)), 177.7778, 3)      # 16:9 footage in a 9:16 sequence
        self.assertAlmostEqual(sz.cover_floor((1920, 1080), (1920, 1080)), 100.0, 3)
        self.assertAlmostEqual(sz.cover_floor((1080, 1920), (1920, 1080)), 177.7778, 3)      # vertical footage in a 16:9 sequence
        self.assertIsNone(sz.cover_floor(None, (1080, 1920)))
        fl = sz.cover_floor((1920, 1080), (1080, 1920))
        self.assertEqual(sz.piece_scale(100.0, 1.12, fl), round(fl, 4))                      # letterboxed base: a punch-in still covers
        self.assertEqual(sz.piece_scale(100.0, 1.0, fl), 100.0)                              # 100% is left as the user had it
        self.assertEqual(sz.piece_scale(fl, 1.2, fl), round(fl * 1.2, 4))
        self.assertEqual(sz.piece_scale(100.0, 1.2, 100.0), 120.0)

    def test_levels_and_style_parsing(self):
        self.assertEqual(sz.parse_levels("100, 112, 100, 120"), (1.0, 1.12, 1.0, 1.2))
        self.assertEqual(sz.parse_levels([1.1, 1.3]), (1.1, 1.3))
        self.assertEqual(sz.parse_levels(None), sz.DEFAULT_LEVELS)
        with self.assertRaises(SkillError):
            sz.parse_levels("100, 900")
        self.assertEqual(sz.parse_style("smooth"), "smooth")
        self.assertEqual(sz.parse_style(None), "cut")
        self.assertEqual(sz.parse_style("instant"), "cut")
        with self.assertRaises(SkillError):
            sz.parse_style("wobbly")

    def test_ramp_keys(self):
        p = sz.interval_pieces(0, 12, 4, sz.DEFAULT_LEVELS, 30)
        keys, kept = sz.ramp_keys(p, 30, 8)
        self.assertEqual(keys[0], (0.0, 1.0))
        self.assertEqual(len(kept), 3)
        ts = [t for t, _ in keys]
        self.assertEqual(ts, sorted(ts))
        self.assertEqual(len(set(ts)), len(ts))
        self.assertIn((4.0, 1.0), keys)                                                 # holds 100% until the boundary
        self.assertAlmostEqual(keys[-1][0] - 8.0, 8 / 30, 5)                            # the last ramp lasts 8 frames and ends at 100%
        self.assertEqual(keys[-1][1], 1.0)
        top = [x for t, x in keys if 4 < t < 4 + 8 / 30 + 1e-6]
        self.assertEqual(top[-1], 1.12)
        self.assertTrue(all(a <= b for a, b in zip(top, top[1:])))                      # the eased ramp only rises
        self.assertTrue(len(keys) <= 1 + 3 * 4)
        for frames, want in ((3, 6), (20, 10), (8, 8)):
            k, _ = sz.ramp_keys(p, 30, frames)
            self.assertAlmostEqual(k[-1][0] - 8.0, want / 30, 4)

    def test_ramp_keys_budget(self):
        p = sz.interval_pieces(0, 400, 2, sz.DEFAULT_LEVELS, 30)
        keys, kept = sz.ramp_keys(p, 30, 8, max_keys=40)
        self.assertLessEqual(len(keys), 40)
        self.assertLess(len(kept), len(p))
        self.assertEqual(kept[-1][1], p[-1][1])


def words_at(spec, step=0.5):
    """[(word, gap_before)] -> [{w, s, e}] with each word 0.3 s long."""
    out, t = [], 0.0
    for w, gap in spec:
        t += gap
        out.append({"w": w, "s": round(t, 3), "e": round(t + 0.3, 3)})
        t += 0.3 + step - 0.3
    return out


def envelope(words, base=-30.0, loud=None, total=60.0):
    db = [-80.0] * int(total / 0.05)
    for i, w in enumerate(words):
        for k in range(int(w["s"] / 0.05), int(w["e"] / 0.05) + 1):
            if k < len(db):
                db[k] = (loud or {}).get(i, base)
    return {"step": 0.05, "db": db}


class Emphasis(unittest.TestCase):
    def setUp(self):
        spec = [("the", 0), ("quick", 0), ("brown", 0), ("fox", 0), ("jumps", 0), ("over", 0), ("lazy", 0), ("dogs", 0), ("again", 0),
                ("and", 0), ("then", 0), ("rests", 0), ("quietly", 1.2), ("near", 0), ("a", 0), ("free", 0), ("river", 0), ("today", 0)]
        self.words = words_at(spec)
        self.env = envelope(self.words, loud={7: -12.0, 8: -13.0})

    def test_picks_loud_pause_and_keyword(self):
        picks = sz.pick_emphasis(self.words, self.env, spacing=0.5)
        by = {p["word"]: p for p in picks}
        self.assertIn("dogs", by)
        self.assertIn("loud", by["dogs"]["why"])
        self.assertIn("quietly", by)
        self.assertIn("after a pause", by["quietly"]["why"])
        self.assertIn("free", by)
        self.assertIn("keyword", by["free"]["why"])
        self.assertNotIn("quick", by)
        self.assertNotIn("brown", by)

    def test_spacing_keeps_the_best_of_close_words(self):
        picks = sz.pick_emphasis(self.words, self.env, spacing=2.0)
        t0 = [p["t0"] for p in picks]
        self.assertTrue(all(b - a >= 2.0 - 1e-9 for a, b in zip(t0, t0[1:])), t0)
        near = [p for p in picks if p["word"] in ("dogs", "again")]
        self.assertEqual(len(near), 1)                                                  # two loud words half a second apart: one punch-in
        self.assertEqual(near[0]["word"], "dogs")

    def test_custom_keywords_only(self):
        picks = sz.pick_emphasis(self.words, self.env, keywords=["River", "lazy!"], modes=("keyword",), spacing=0.1)
        self.assertEqual([p["word"] for p in picks], ["lazy", "river"])

    def test_without_an_envelope_pause_and_keyword_still_work(self):
        picks = sz.pick_emphasis(self.words, None, spacing=0.1)
        self.assertEqual({p["word"] for p in picks}, {"quietly", "free", "today"})

    def test_numbers_are_keywords(self):
        w = words_at([("it", 0), ("costs", 0), ("499", 0), ("rupees", 0)])
        self.assertEqual([p["word"] for p in sz.pick_emphasis(w, None)], ["499"])

    def test_sentences(self):
        w = words_at([("hello", 0), ("there.", 0), ("this", 0), ("is", 0), ("good", 0), ("really", 2.0), ("good?", 0), ("yes!", 0)])
        s = sz.split_sentences(w)
        self.assertEqual([x["text"] for x in s], ["hello there.", "this is good", "really good?", "yes!"])
        self.assertEqual(s[1]["t0"], w[2]["s"])


class Hook(unittest.TestCase):
    def sentences(self):
        spec = [("so", 0), ("today", 0), ("i", 0), ("want", 0), ("to", 0), ("talk", 0), ("about", 0), ("my", 0), ("setup.", 0),
                ("why", 1.0), ("does", 0), ("nobody", 0), ("tell", 0), ("you", 0), ("this", 0), ("about", 0), ("pricing?", 0),
                ("it", 1.0), ("costs", 0), ("only", 0), ("499", 0), ("rupees", 0), ("a", 0), ("month.", 0),
                ("anyway", 1.0), ("thanks", 0), ("for", 0), ("watching", 0), ("everyone.", 0)]
        words = words_at(spec, step=0.6)
        return words, sz.split_sentences(words)

    def test_prefers_question_number_strong_word(self):
        words, sents = self.sentences()
        env = envelope(words, loud={i: -20.0 for i in range(9, 17)})
        hit = sz.pick_hook(sents, env)
        self.assertIn("pricing?", hit["text"])
        self.assertTrue(sz.HOOK_MIN <= hit["t1"] - hit["t0"] <= sz.HOOK_MAX)
        self.assertIn("a question", hit["why"])

    def test_named_topic(self):
        words, sents = self.sentences()
        hit = sz.pick_hook(sents, None, topic="setup")
        self.assertIn("setup.", hit["text"])
        self.assertIn("about setup", hit["why"])
        self.assertIsNone(sz.pick_hook(sents, None, topic="elephants"))

    def test_long_sentence_is_trimmed_to_eight_seconds(self):
        words = words_at([(f"w{i}", 0) for i in range(40)], step=0.5)
        hit = sz.pick_hook(sz.split_sentences(words), None)
        self.assertLessEqual(hit["t1"] - hit["t0"], sz.HOOK_MAX + 1e-9)
        self.assertGreaterEqual(hit["t1"] - hit["t0"], sz.HOOK_MIN)

    def test_nothing_to_pick(self):
        self.assertIsNone(sz.pick_hook([], None))


# ================================================================ against a fake Premiere

class Fake:
    """Answers nimbusZoomRead and nimbusSocialZoomApply / nimbusSocialHookApply the way the host would; keeps what it was sent."""

    def __init__(self, video=None, scale=100.0, src=(1920, 1080), seq=(1080, 1920), selected=("A",), **kw):
        tl = make_timeline(video=video or [[("A", 0, 12)]], selected=selected, width=seq[0], height=seq[1], **kw)
        self.fake = FakePremiere(tl)
        self.src, self.scale, self.state = src, scale, {}
        self.plans, self.lie, self.pieces_off = [], False, 0
        for t in tl["tracks"]["video"]:
            for c in t["clips"]:
                self.state[(t["index"], c["index"])] = {"scale": scale, "position": [0.5, 0.5], "anchor": [0.5, 0.5], "scaleKeys": [], "positionKeys": []}
        self.fake.on("nimbusZoomRead", self.read)
        self.fake.on("nimbusSocialZoomApply", self.apply)
        self.fake.on("nimbusSocialHookApply", self.hook)
        self.hook_plans = []
        self.ctx = self.fake.context()

    def read(self, args):
        rows = []
        for r in json.loads(args["specJson"])["clips"]:
            m = self.state[(r["track"], r["clip"])]
            rows.append(dict(json.loads(json.dumps(m)), ok=True, track=r["track"], clip=r["clip"], uniform=True,
                             source={"w": self.src[0], "h": self.src[1]} if self.src else None))
        return {"clips": rows}

    def apply(self, args):
        plan = json.loads(args["planJson"])
        self.plans.append(plan)
        rows, splits = [], 0
        for it in plan["clips"]:
            row = {"track": it["track"], "start": it["start"], "ok": True, "verified": not self.lie}
            if plan["style"] == "cut":
                pcs = it["pieces"]
                splits += len(pcs) - 1
                shown = pcs[:len(pcs) - self.pieces_off] if self.pieces_off else pcs
                row["pieces"] = [{"start": p["t0"], "end": p["t1"], "scale": p["scale"], "position": p["position"]} for p in shown]
            elif plan["style"] == "smooth":
                row["scaleKeys"] = len(it["scaleKeys"]) - (1 if self.pieces_off else 0)
                m = self.state[(it["track"], 0)]
                m["scaleKeys"] = [dict(k) for k in it["scaleKeys"]]
            rows.append(row)
        return {"style": plan["style"], "clips": rows, "splits": splits, "undoSteps": splits + 2 * len(rows), "verified": not self.lie}

    def hook(self, args):
        plan = json.loads(args["planJson"])
        self.hook_plans.append(plan)
        return {"ok": True, "verified": True, "problems": [], "inserted": {"start": 0, "end": plan["seconds"]}, "marker": True, "undoSteps": 2}


def clip_words(lo=0.0, hi=12.0, step=0.5):
    n = int((hi - lo) / step)
    spec = [(f"word{i}" + ("." if i % 6 == 5 else ""), 0) for i in range(n)]
    ws = words_at(spec, step)
    return [{"w": w["w"], "s": w["s"] + lo, "e": w["e"] + lo} for w in ws]


def patch_analysis(words=None, levels=None):
    def get(path, kind, compute=True, progress=None, stopped=None, **params):
        return {"transcript": words, "levels": levels}.get(kind)
    return mock.patch.object(analysis, "get", side_effect=get)


class Ops(unittest.TestCase):
    def setUp(self):
        zoom._BASE.clear()
        self.no_face = mock.patch.object(sz, "face_anchor", return_value=None)
        self.no_face.start()
        self.addCleanup(self.no_face.stop)

    def run_cmd(self, f, text):
        m = match(text)
        self.assertIsNotNone(m, text)
        return run_command(*m, ctx=f.ctx)

    def test_cut_zoom_every_four_seconds_portrait(self):
        f = Fake(scale=177.7778)
        out = self.run_cmd(f, "zoom in every 4 seconds")
        plan = f.plans[0]
        self.assertEqual(plan["style"], "cut")
        pcs = plan["clips"][0]["pieces"]
        self.assertEqual([(p["t0"], p["t1"]) for p in pcs], [(0, 4), (4, 8), (8, 12)])
        self.assertEqual([p["scale"] for p in pcs], [177.7778, 199.1111, 177.7778])
        self.assertTrue(all(p["position"] == [0.5, 0.5] for p in pcs))
        self.assertTrue(plan["clips"][0]["clear"])
        self.assertIn("cut zoom every 4 s", out)
        self.assertIn("verified", out)
        self.assertIn("2 cut(s)", out)
        self.assertEqual(f.fake.called("nimbusSocialZoomApply").__len__(), 1)         # ONE call for the whole plan
        from editing.core import HISTORY
        label, steps, _ = HISTORY.items[-1][:3]
        self.assertEqual(label, "Social zoom every 4 s")
        self.assertEqual(steps, 2 + 2)                                                # the host's measured undoSteps win

    def test_letterboxed_base_never_goes_below_cover(self):
        f = Fake(scale=100.0)                                                          # 16:9 clip sitting at 100% in a 9:16 sequence
        self.run_cmd(f, "zoom in every 4 seconds")
        scales = [p["scale"] for p in f.plans[0]["clips"][0]["pieces"]]
        self.assertEqual(scales, [100.0, 177.7778, 100.0])

    def test_landscape_sequence(self):
        f = Fake(scale=100.0, seq=(1920, 1080))
        self.run_cmd(f, "zoom in every 4 seconds")
        self.assertEqual([p["scale"] for p in f.plans[0]["clips"][0]["pieces"]], [100.0, 112.0, 100.0])

    def test_smooth_zoom_writes_keys_only(self):
        f = Fake(scale=100.0, seq=(1920, 1080))
        out = self.run_cmd(f, "smooth zooms every 5 seconds")
        plan = f.plans[0]
        self.assertEqual(plan["style"], "smooth")
        it = plan["clips"][0]
        self.assertGreaterEqual(len(it["scaleKeys"]), 6)
        self.assertEqual(it["scaleKeys"][0], {"t": 0.0, "v": 100.0})
        self.assertEqual(max(k["v"] for k in it["scaleKeys"]), 112.0)
        self.assertNotIn("positionKeys", it)
        self.assertIn("smooth zoom every 5 s", out)
        self.assertNotIn("cut(s)", out)

    def test_hinglish_phrase(self):
        f = Fake(scale=100.0, seq=(1920, 1080))
        out = self.run_cmd(f, "har 4 second pe zoom karo")
        self.assertIn("every 4 s", out)
        self.assertEqual(f.plans[0]["style"], "cut")

    def test_face_anchor_moves_position(self):
        f = Fake(scale=100.0, seq=(1920, 1080))
        with mock.patch.object(sz, "face_anchor", return_value=(0.65, 0.4)):
            self.run_cmd(f, "smooth zooms every 5 seconds")
        it = f.plans[0]["clips"][0]
        self.assertEqual(len(it["positionKeys"]), len(it["scaleKeys"]))
        top = max(it["scaleKeys"], key=lambda k: k["v"])
        pos = it["positionKeys"][it["scaleKeys"].index(top)]["v"]
        self.assertLess(pos[0], 0.5)                                                  # the face drifts toward the centre as it grows

    def test_words_mode(self):
        f = Fake(scale=100.0, seq=(1920, 1080))
        ws = [{"w": "so", "s": 0.2, "e": 0.4}, {"w": "this", "s": 0.5, "e": 0.8}, {"w": "is", "s": 0.9, "e": 1.1}, {"w": "free", "s": 5.0, "e": 5.4},
              {"w": "right", "s": 5.5, "e": 5.8}, {"w": "now", "s": 9.0, "e": 9.4}]
        with patch_analysis(ws, None):
            out = self.run_cmd(f, "punch in on the important words")
        pcs = f.plans[0]["clips"][0]["pieces"]
        self.assertEqual(len(pcs), 5)
        self.assertEqual([p["scale"] for p in pcs], [100.0, 112.0, 100.0, 120.0, 100.0])
        self.assertAlmostEqual(pcs[1]["t0"], 4.93, 1)
        self.assertIn("on emphasised words", out)

    def test_words_mode_with_keywords_and_smooth(self):
        f = Fake(scale=100.0, seq=(1920, 1080))
        ws = clip_words()
        with patch_analysis(ws, None):
            out = self.run_cmd(f, "punch in on the words word3 and word9")
        self.assertEqual(f.plans[0]["style"], "cut")
        self.assertEqual(len(f.plans[0]["clips"][0]["pieces"]), 5)
        self.assertIn("emphasised", out)
        g = Fake(scale=100.0, seq=(1920, 1080))
        with patch_analysis(ws, None):
            self.run_cmd(g, "smooth zoom on the words word3, word9")
        self.assertEqual(g.plans[0]["style"], "smooth")
        self.assertIn("scaleKeys", g.plans[0]["clips"][0])
        self.assertEqual(len(g.fake.called("nimbusSocialZoomApply")), 1)

    def test_words_mode_no_transcript_or_no_hits(self):
        f = Fake()
        with patch_analysis(None, None):
            with self.assertRaises(SkillError):
                self.run_cmd(f, "punch in on the important words")
        with patch_analysis([{"w": "hmm", "s": 1.0, "e": 1.2}], None):
            with self.assertRaises(SkillError):
                self.run_cmd(f, "punch in on the important words")

    def test_sentence_mode(self):
        f = Fake(scale=100.0, seq=(1920, 1080))
        ws = clip_words()
        with patch_analysis(ws, None):
            out = self.run_cmd(f, "zoom on every sentence")
        pcs = f.plans[0]["clips"][0]["pieces"]
        self.assertEqual([round(p["t0"]) for p in pcs], [0, 3, 6, 9])                    # a sentence ends at every sixth word: 3 s
        self.assertEqual([p["scale"] for p in pcs], [100.0, 112.0, 100.0, 120.0])
        self.assertIn("on every sentence", out)
        starts = [p["t0"] for p in pcs]
        self.assertEqual(starts, sorted(starts))

    def test_every_selected_clip_in_one_call(self):
        f = Fake(video=[[("A", 0, 12), ("B", 12, 24)]], selected=("A", "B"), scale=100.0, seq=(1920, 1080))
        self.run_cmd(f, "zoom in every 4 seconds")
        self.assertEqual(len(f.fake.called("nimbusSocialZoomApply")), 1)
        self.assertEqual(len(f.plans[0]["clips"]), 2)
        by_start = {c["start"]: c for c in f.plans[0]["clips"]}
        self.assertEqual(list(by_start), [12.0, 0.0])                                  # later clips first: splits never shift an earlier index
        self.assertEqual([p["scale"] for p in by_start[12.0]["pieces"]], [p["scale"] for p in by_start[0.0]["pieces"]])   # the levels restart on every clip

    def test_failures_are_reported_not_claimed(self):
        f = Fake(scale=100.0, seq=(1920, 1080))
        f.pieces_off = 1
        with self.assertRaises(SkillError) as e:
            self.run_cmd(f, "zoom in every 4 seconds")
        self.assertIn("piece", str(e.exception))
        f = Fake(scale=100.0, seq=(1920, 1080))
        f.lie = True
        with self.assertRaises(SkillError):
            self.run_cmd(f, "smooth zooms every 5 seconds")
        f = Fake(scale=100.0, seq=(1920, 1080))
        f.pieces_off = 1
        with self.assertRaises(SkillError) as e:
            self.run_cmd(f, "smooth zooms every 5 seconds")
        self.assertIn("keyframes", str(e.exception))

    def test_refuses_unknown_animation_and_short_clips(self):
        f = Fake(scale=100.0, seq=(1920, 1080))
        f.state[(0, 0)]["scaleKeys"] = [{"t": 0, "v": 100}, {"t": 5, "v": 130}]
        with self.assertRaises(SkillError) as e:
            self.run_cmd(f, "zoom in every 4 seconds")
        self.assertIn("remove the zooms", str(e.exception))
        f = Fake(video=[[("A", 0, 1.5)]])
        with self.assertRaises(SkillError):
            self.run_cmd(f, "zoom in every 4 seconds")

    def test_no_clip_and_locked_track(self):
        f = Fake(selected=(), playhead=40.0)
        with self.assertRaises(SkillError):
            self.run_cmd(f, "zoom in every 4 seconds")
        f = Fake()
        f.fake.timeline["tracks"]["video"][0]["locked"] = True
        with self.assertRaises(SkillError):
            self.run_cmd(f, "zoom in every 4 seconds")

    def test_remove_zooms(self):
        f = Fake(scale=100.0, seq=(1920, 1080))
        self.run_cmd(f, "smooth zooms every 5 seconds")
        f.fake.timeline["tracks"]["video"][0]["clips"][0]["selected"] = True
        f.state[(0, 0)]["scale"] = 100.0
        out = self.run_cmd(f, "remove the zooms")
        plan = f.plans[-1]
        self.assertEqual(plan["style"], "remove")
        it = plan["clips"][0]
        self.assertEqual((it["scale"], it["position"], it["clear"]), (100.0, [0.5, 0.5], True))
        self.assertIn("Removed the zooms on 1 clip", out)

    def test_remove_finds_the_base_of_old_cut_pieces(self):
        f = Fake(video=[[("A", 0, 4), ("A", 4, 8), ("A", 8, 12)]], selected=(), scale=100.0, seq=(1920, 1080))
        f.fake.timeline["tracks"]["video"][0]["clips"][1]["mediaPath"] = f.fake.timeline["tracks"]["video"][0]["clips"][0]["mediaPath"]
        for c in f.fake.timeline["tracks"]["video"][0]["clips"]:
            c["mediaPath"] = "/media/A.mp4"
        f.state[(0, 1)]["scale"] = 112.0
        out = self.run_cmd(f, "remove the zooms")
        items = f.plans[-1]["clips"]
        self.assertEqual([(i["start"], i["scale"]) for i in items], [(4.0, 100.0)])
        with self.assertRaises(SkillError):
            self.run_cmd(Fake(), "remove the zooms")                                   # nothing was zoomed: say so
        self.assertIn("Removed", out)

    def test_tools_registered(self):
        for name in ("zoom_social", "zoom_social_remove", "zoom_hook", "zoom_first_seconds"):
            self.assertIn(name, editing.TOOLS)
        f = Fake(scale=100.0, seq=(1920, 1080))
        out = run_tool("zoom_social", {"how": "interval", "style": "smooth", "every": 5}, f.ctx)
        self.assertIn("smooth zoom every 5 s", out)


class FaceAndBlack(unittest.TestCase):
    def test_face_anchor_from_reframe_cache(self):
        from editing import reframe
        zoom._BASE.clear()
        f = Fake(scale=100.0, seq=(1920, 1080), selected=("A",))
        st = zoom._read(f.ctx, [dict(f.fake.timeline["tracks"]["video"][0]["clips"][0], track=0)])[0]
        path = st.clip["mediaPath"]
        an = type("An", (), {"faces": [[(0.7, 0.4, 0.2, 0.3)], [(0.72, 0.42, 0.2, 0.3), (0.1, 0.1, 0.05, 0.05)], [(0.7, 0.4, 0.2, 0.3)], []]})()
        with mock.patch.dict(reframe._CACHE, {(path, 0.0, 12.0, 1.0, True): an}, clear=True):
            x, y = sz.face_anchor(st)
            self.assertAlmostEqual(x, 0.7, 2)
            self.assertAlmostEqual(y, 0.4, 2)
        with mock.patch.dict(reframe._CACHE, {("/other.mp4", 0.0, 12.0, 1.0, True): an}, clear=True):
            self.assertIsNone(sz.face_anchor(st))                                      # another file: centred
        with mock.patch.dict(reframe._CACHE, {}, clear=True):
            self.assertIsNone(sz.face_anchor(st))                                      # nothing cached: no detection is started here

    def test_black_detect_parses_ffmpeg(self):
        out = type("R", (), {"stderr": "[blackdetect @ 0x1] black_start:0 black_end:0.8 black_duration:0.8\n"})()
        import video
        with mock.patch.object(os.path, "isfile", return_value=True), mock.patch.object(video, "ffmpeg_path", return_value="ffmpeg"), \
                mock.patch.object(subprocess, "run", return_value=out):
            self.assertEqual(sz._black_ranges("/x.mp4", 0.0, 3.0), [(0.0, 0.8)])
        self.assertIsNone(sz._black_ranges("/definitely/not/here.mp4", 0.0, 3.0))


class HookOps(unittest.TestCase):
    def setUp(self):
        zoom._BASE.clear()
        spec = [("so", 0), ("today", 0), ("i", 0), ("want", 0), ("to", 0), ("talk", 0), ("about", 0), ("my", 0), ("setup.", 0),
                ("why", 1.0), ("does", 0), ("nobody", 0), ("tell", 0), ("you", 0), ("this", 0), ("about", 0), ("pricing?", 0),
                ("it", 1.0), ("costs", 0), ("only", 0), ("499", 0), ("rupees", 0), ("a", 0), ("month.", 0)]
        self.words = [dict(w, s=round(w["s"] + 2.0, 3), e=round(w["e"] + 2.0, 3)) for w in words_at(spec, step=0.6)]
        self.black = mock.patch.object(sz, "_black_ranges", return_value=[])
        self.black.start()
        self.addCleanup(self.black.stop)

    def test_make_the_hook_first(self):
        f = Fake(video=[[("A", 0, 60), ("B", 60, 90)]], selected=())
        f.fake.timeline["tracks"]["audio"] = [{"index": 0, "name": "A1", "locked": False, "muted": False, "targeted": True,
                                              "clips": [dict(c) for c in f.fake.timeline["tracks"]["video"][0]["clips"]]}]
        with patch_analysis(self.words, None):
            out = run_command(*match("make the hook first"), ctx=f.ctx)
        p = f.hook_plans[0]
        self.assertEqual((p["track"], p["audioTrack"], p["at"], p["marker"], p["clipStart"]), (0, 0, 0.0, "Hook", 0.0))
        self.assertTrue(sz.HOOK_MIN <= p["seconds"] <= sz.HOOK_MAX)
        self.assertAlmostEqual(p["srcOut"] - p["srcIn"], p["seconds"], 2)
        self.assertIn("pricing?", p["text"])
        self.assertIn("marker 'Hook' added", out)
        self.assertIn("everything moved right and verified", out)
        from editing.core import HISTORY
        self.assertEqual(HISTORY.items[-1][0], "Make the hook first")

    def test_hook_about_a_topic(self):
        f = Fake(video=[[("A", 0, 60)]], selected=())
        with patch_analysis(self.words, None):
            run_command(*match("use the line about setup as the hook"), ctx=f.ctx)
        self.assertIn("setup.", f.hook_plans[0]["text"])
        with patch_analysis(self.words, None), self.assertRaises(SkillError):
            run_command(*match("use the line about elephants as the hook"), ctx=f.ctx)

    def test_hook_needs_speech_and_normal_speed(self):
        f = Fake(video=[[("A", 0, 60)]], selected=())
        with patch_analysis(None, None), self.assertRaises(SkillError):
            run_command(*match("make the hook first"), ctx=f.ctx)
        g = Fake(video=[[("A", 0, 60)]], selected=())
        g.fake.timeline["tracks"]["video"][0]["clips"][0]["speed"] = 2.0
        with patch_analysis(self.words, None), self.assertRaises(SkillError):
            run_command(*match("make the hook first"), ctx=g.ctx)

    def test_unverified_insert_is_said(self):
        f = Fake(video=[[("A", 0, 60)]], selected=())
        f.fake.on("nimbusSocialHookApply", lambda a: {"ok": True, "verified": False, "problems": ["audio track 1 did not ripple cleanly"], "marker": False, "undoSteps": 1})
        with patch_analysis(self.words, None):
            out = run_command(*match("make the hook first"), ctx=f.ctx)
        self.assertIn("unverified: audio track 1 did not ripple cleanly", out)
        self.assertIn("not added", out)

    def test_host_refusal_raises(self):
        f = Fake(video=[[("A", 0, 60)]], selected=())
        f.fake.on("nimbusSocialHookApply", lambda a: {"ok": False, "reason": "insertClip failed: nope"})
        with patch_analysis(self.words, None), self.assertRaises(SkillError):
            run_command(*match("make the hook first"), ctx=f.ctx)


class FirstSeconds(unittest.TestCase):
    def setUp(self):
        self.black = mock.patch.object(sz, "_black_ranges", return_value=[])
        self.black.start()
        self.addCleanup(self.black.stop)

    def fx(self, video=None, audio=None, **kw):
        f = Fake(video=video or [[("A", 0, 30)]], selected=(), **kw)
        f.fake.timeline["tracks"]["audio"] = [{"index": 0, "name": "A1", "locked": False, "muted": False, "targeted": True,
                                              "clips": [dict(c) for c in (f.fake.timeline["tracks"]["video"][0]["clips"] if audio is None else [])]}]
        return f

    def check(self, f, words, levels, secs="3"):
        with patch_analysis(words, levels):
            return run_command(*match(f"check the first {secs} seconds"), ctx=f.ctx)

    def loud(self, db=-20.0, n=1200):
        return {"step": 0.05, "db": [db] * n}

    def test_fine(self):
        out = self.check(self.fx(), [{"w": "hi", "s": 0.2, "e": 0.4}], self.loud())
        self.assertIn("are fine", out)
        self.assertIn("speech starts at 0.2 s", out)

    def test_late_speech(self):
        out = self.check(self.fx(), [{"w": "hi", "s": 1.4, "e": 1.6}], self.loud())
        self.assertIn("speech starts at 1.4 s, not within 0.5 s", out)

    def test_silent(self):
        out = self.check(self.fx(), None, self.loud(-70.0))
        self.assertIn("silent", out)

    def test_speech_from_levels_when_no_transcript(self):
        db = [-60.0] * 30 + [-20.0] * 1000                                            # sound begins at 1.5 s
        out = self.check(self.fx(), None, {"step": 0.05, "db": db})
        self.assertIn("speech starts at 1.5 s", out)

    def test_nothing_cached_says_unverified(self):
        out = self.check(self.fx(), None, None)
        self.assertIn("unverified", out)

    def test_black_at_the_start(self):
        f = self.fx(video=[[("A", 1.0, 30)]])
        out = self.check(f, [{"w": "hi", "s": 0.2, "e": 0.4}], self.loud())
        self.assertIn("black: no video at 0.0-1.0 s", out)

    def test_black_picture(self):
        with mock.patch.object(sz, "_black_ranges", return_value=[(0.0, 0.8)]):
            out = self.check(self.fx(), [{"w": "hi", "s": 0.2, "e": 0.4}], self.loud())
        self.assertIn("black picture at 0.0-0.8 s", out)

    def test_no_audio_clip(self):
        f = self.fx(audio=[])
        out = self.check(f, None, None)
        self.assertIn("silent: no audio clip", out)

    def test_other_length(self):
        out = self.check(self.fx(), [{"w": "hi", "s": 0.2, "e": 0.4}], self.loud(), secs="five")
        self.assertIn("first 5 seconds", out)


class Files(unittest.TestCase):
    def test_host_file_and_probe_marks(self):
        with open(os.path.join(ROOT, "integrations", "premiere", "panel", "src", "host", "nimbus", "socialzoom.jsx"), encoding="utf-8") as fh:
            text = fh.read()
        for needle in ("function nimbusSocialZoomApply", "function nimbusSocialHookApply", "_nimbusRazorAt", "typeof _nimbusRazorAt", "_nimbusCap(", "UNVERIFIED"):
            self.assertIn(needle, text)
        with open(os.path.join(ROOT, "editing", "socialzoom.py"), encoding="utf-8") as fh:
            self.assertIn("UNVERIFIED", fh.read())

    def test_smoke_file_loads(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("pr_socialzoom", os.path.join(ROOT, "tools", "smoke_checks", "pr_socialzoom.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.assertEqual(m.APP, "premiere")
        self.assertTrue(len(m.CHECKS) >= 4)
        for name, fn, meta in m.CHECKS:
            self.assertTrue(callable(fn) and isinstance(meta, dict) and "mutates" in meta, name)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_node_suite(self):
        r = subprocess.run(["node", os.path.join(ROOT, "tests", "editing_socialzoom.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
