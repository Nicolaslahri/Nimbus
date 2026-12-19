"""Style skill: reading a sequence scan, building and merging the profile, the plan, comparing, commands and tools."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402,F401
from editing import core, style  # noqa: E402
from editing.core import NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def make_seq(name="Vlog 12", seq_id="S1", n=20, shot=3.0, skip=0.6, transitions=5, with_music=True, captions=True,
             zoom_every=4, lumetri=True, media="a.mp4"):
    """A scan like nimbusStyleScan returns: n jump-cut clips on V1, a title and captions on V2, voice and music on audio."""
    v1, t = [], 0.0
    src = 0.0
    for i in range(n):
        c = {"n": f"A{i}", "s": round(t, 3), "e": round(t + shot, 3), "i": round(src, 3), "o": round(src + shot, 3), "sp": 1.0,
             "off": False, "m": media, "fx": [], "lum": lumetri, "sk": 0, "pk": 0, "ak": 0}
        if zoom_every and i % zoom_every == 0:
            c.update(sk=2, sv=[100.0, 112.0])
        elif zoom_every and i % zoom_every == 1:
            c["scale"] = 115.0
        if i % 5 == 0:
            c["fx"] = ["Gaussian Blur"]
        v1.append(c)
        t += shot
        src += shot + skip
    total = t
    tr = [{"n": "Cross Dissolve", "s": round(shot * (k + 1) - 0.25, 3), "e": round(shot * (k + 1) + 0.25, 3)} for k in range(transitions)]
    v2 = [{"n": "Lower Third Name", "s": 2.0, "e": 6.0, "i": 0, "o": 4, "sp": 1, "off": False, "m": "", "fx": [], "lum": False, "sk": 0, "pk": 0, "ak": 0}]
    v2 += [{"n": f"Caption {k}", "s": 10.0 + k * 2, "e": 11.5 + k * 2, "i": 0, "o": 1.5, "sp": 1, "off": False, "m": "", "fx": [], "lum": False,
            "sk": 0, "pk": 0, "ak": 0} for k in range(5)] if captions else []
    v2.append({"n": "End Card", "s": total - 8, "e": total, "i": 0, "o": 8, "sp": 1, "off": False, "m": "", "fx": [], "lum": False, "sk": 0, "pk": 0, "ak": 0})
    voice = [{"n": c["n"], "s": c["s"], "e": c["e"], "i": c["i"], "o": c["o"], "sp": 1, "off": False, "m": media, "db": -6.0, "keys": 0} for c in v1]
    audio = [{"index": 0, "name": "A1", "muted": False, "clips": voice, "tr": []}]
    if with_music:
        music = [{"n": "Chill Beat.mp3", "s": 0.0, "e": total, "i": 0, "o": total, "sp": 1, "off": False, "m": "/music/Chill Beat.mp3",
                  "db": -4.0, "keys": 12, "kmin": -22.0, "kmax": -10.0}]
        audio.append({"index": 1, "name": "Music", "muted": False, "clips": music,
                      "tr": [{"n": "Constant Power", "s": total - 3, "e": total}]})
    return {"name": name, "id": seq_id, "fps": 30.0, "width": 1920, "height": 1080, "seconds": total,
            "captions": {"tracks": 0, "clips": 0, "known": True}, "truncated": False,
            "tracks": {"video": [{"index": 0, "name": "V1", "muted": False, "clips": v1, "tr": tr},
                                 {"index": 1, "name": "V2", "muted": False, "clips": v2, "tr": []}], "audio": audio}}


class Scratch(unittest.TestCase):
    """Every test gets its own profile file."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "style-profile.json")
        os.environ["NIMBUS_STYLE_PROFILE"] = self.path

    def tearDown(self):
        os.environ.pop("NIMBUS_STYLE_PROFILE", None)
        self.dir.cleanup()

    def fake(self, *seqs, timeline=None):
        f = FakePremiere(timeline=timeline or make_timeline(video=[[("A", 0, 30)]]))
        scans = list(seqs)
        f.on("nimbusStyleScan", lambda a: {"sequences": scans, "skipped": []})
        return f


class Maths(unittest.TestCase):
    def test_percentile_and_median(self):
        self.assertEqual(style.percentile([1, 2, 3, 4], 50), 2.5)
        self.assertEqual(style.percentile([5], 90), 5.0)
        self.assertIsNone(style.percentile([], 50))
        self.assertEqual(style.median([3, None, 1]), 2)

    def test_sample_keeps_shape(self):
        xs = list(range(1000))
        s = style.sample(xs, 100)
        self.assertEqual(len(s), 100)
        self.assertEqual(s[0], 0)
        self.assertGreater(s[-1], 900)

    def test_labels(self):
        self.assertEqual(style.pacing_label(1.0), "very fast")
        self.assertEqual(style.pacing_label(2.5), "fast")
        self.assertEqual(style.pacing_label(5), "medium")
        self.assertEqual(style.pacing_label(20), "long takes")
        self.assertEqual(style.transition_label(0.0), "hard cuts")
        self.assertEqual(style.transition_label(0.5), "frequent transitions")

    def test_transition_rate(self):
        self.assertEqual(style.transition_rate(0, 0), 0.0)
        self.assertEqual(style.transition_rate(5, 20), 0.25)
        self.assertEqual(style.transition_rate(3, 2), 1.0)


class Reading(unittest.TestCase):
    def test_visual_shots_broll_splits_main_shot(self):
        shots, edits = style.visual_shots([(0, 10), (4, 6)], 30)
        self.assertEqual([(a / 30, b / 30) for a, b in shots], [(0, 4), (4, 6), (6, 10)])
        self.assertEqual(edits, 2)

    def test_visual_shots_gap_and_sliver(self):
        shots, edits = style.visual_shots([(0, 2), (3, 5), (5.02, 6)], 30)
        self.assertEqual(len(shots), 3)              # the 0.02 s sliver between 5 and 5.02 is dropped, the gap is not a shot
        self.assertEqual(edits, 0 + (1 if shots[1][1] == shots[2][0] else 0))
        self.assertEqual(style.visual_shots([], 30), ([], 0))

    def test_classify_audio(self):
        self.assertEqual(style.classify_audio({"name": "Music"}, {"n": "x", "s": 0, "e": 5}), "music")
        self.assertEqual(style.classify_audio({"name": "SFX 1"}, {"n": "x", "s": 0, "e": 5}), "sfx")
        self.assertEqual(style.classify_audio({"name": "A2"}, {"n": "song.mp3", "m": "/x/song.mp3", "s": 0, "e": 60}), "music")
        self.assertEqual(style.classify_audio({"name": "A2"}, {"n": "hit.wav", "m": "/x/hit.wav", "s": 0, "e": 1}), "sfx")
        self.assertEqual(style.classify_audio({"name": "A1"}, {"n": "cam.mp4", "m": "/x/cam.mp4", "s": 0, "e": 60}), "voice")

    def test_jump_cuts(self):
        track = {"clips": [
            {"s": 0, "e": 3, "i": 0, "o": 3, "m": "a", "sp": 1},
            {"s": 3, "e": 6, "i": 3.5, "o": 6.5, "m": "a", "sp": 1},       # 0.5 s skipped: a jump cut
            {"s": 6, "e": 9, "i": 6.5, "o": 9.5, "m": "a", "sp": 1},       # continuous: just a razor
            {"s": 9, "e": 12, "i": 0, "o": 3, "m": "b", "sp": 1},          # different source
            {"s": 20, "e": 23, "i": 3, "o": 6, "m": "b", "sp": 1}]}        # gap on the timeline, not a cut
        r = style.jump_cuts(track, 30)
        self.assertEqual(r["pairs"], 3)
        self.assertEqual(r["jumps"], 1)
        self.assertEqual(r["pauses"], [0.5])
        self.assertEqual(style._gaps(track, 30), [8.0])
        self.assertEqual(style.jump_cuts(None, 30)["pairs"], 0)

    def test_analyse_scan(self):
        m = style.analyse_scan(make_seq())
        self.assertEqual(m["name"], "Vlog 12")
        # graphics (title, captions, end card) are not shots, so the 20 footage clips are the 20 shots
        self.assertEqual(m["shots"], 20)
        self.assertEqual(m["graphics"], 7)
        self.assertEqual(m["caption_overlay"], 5)
        self.assertEqual(m["footage_clips"], 20)
        self.assertEqual(m["v_transitions"], 5)
        self.assertEqual(m["v_transition_names"], {"Cross Dissolve": 5})
        self.assertEqual(m["jump_cuts"], 19)
        self.assertEqual(set(m["jump_pauses"]), {0.6})
        self.assertEqual(m["zoom_animated"], 5)
        self.assertEqual(m["zoom_static"], 5)
        self.assertEqual(m["zoom_amounts"], [12.0] * 5)
        self.assertEqual(m["zoom_static_amounts"], [15.0] * 5)
        self.assertEqual(m["lumetri_clips"], 20)
        self.assertEqual(m["effects"], {"Gaussian Blur": 4})
        self.assertEqual(m["music_clips"], 1)
        self.assertEqual(m["music_ducked"], 1)
        self.assertEqual(m["duck_depths"], [12.0])
        self.assertEqual(m["music_fade_out"], 3.0)
        self.assertEqual(m["voice_db"], [-6.0] * 20)
        self.assertTrue(m["intro_title"])
        self.assertTrue(m["outro_card"])
        self.assertFalse(m["fade_in"])

    def test_analyse_without_music_or_captions(self):
        m = style.analyse_scan(make_seq(with_music=False, captions=False, transitions=0, zoom_every=0, lumetri=False))
        self.assertEqual(m["music_clips"], 0)
        self.assertEqual(m["caption_overlay"], 0)
        self.assertEqual(m["zoom_animated"], 0)
        self.assertIsNone(m["music_fade_out"])

    def test_disabled_and_muted_ignored(self):
        s = make_seq()
        for c in s["tracks"]["video"][0]["clips"][:10]:
            c["off"] = True
        m = style.analyse_scan(s)
        self.assertEqual(m["footage_clips"], 10)
        s["tracks"]["audio"][1]["muted"] = True
        self.assertEqual(style.analyse_scan(s)["music_clips"], 0)


class Profile(Scratch):
    def test_aggregate_values(self):
        t = style.aggregate([style.analyse_scan(make_seq())])
        self.assertEqual(t["sequences"], 1)
        self.assertEqual(t["pacing"]["label"], "fast")
        self.assertAlmostEqual(t["pacing"]["median"], 3.0, places=1)
        self.assertEqual(t["transitions"]["top"][0], ("Cross Dissolve", 5))
        self.assertGreater(t["transitions"]["rate"], 0.1)
        self.assertEqual(t["silence"]["jump_cut_pct"], 1.0)
        self.assertEqual(t["silence"]["pause_median"], 0.6)
        self.assertEqual(t["zoom"]["animated_pct"], 0.25)
        self.assertEqual(t["zoom"]["amount_median"], 12.0)
        self.assertTrue(t["captions"]["present"])
        self.assertEqual(t["captions"]["kind"], "overlay")
        self.assertTrue(t["audio"]["ducks"])
        self.assertEqual(t["audio"]["duck_depth"], 12.0)
        self.assertEqual(t["audio"]["fade_out"], 3.0)
        self.assertEqual(t["colour"]["lumetri_pct"], 1.0)
        self.assertTrue(t["structure"]["intro_title"])
        self.assertEqual(style.aggregate([]), {})
        self.assertEqual(style.aggregate([{"shots": 1}]), {})

    def test_merge_replaces_same_sequence(self):
        a = style.analyse_scan(make_seq("Vlog", "S1", shot=3))
        b = style.analyse_scan(make_seq("Vlog", "S1", shot=1))
        c = style.analyse_scan(make_seq("Other", "S2"))
        merged = style.merge_sequences(style.merge_sequences([], [a, c]), [b])
        self.assertEqual([m["name"] for m in merged], ["Other", "Vlog"])
        self.assertAlmostEqual(median_of(merged[1]), 1.0, places=1)

    def test_merge_same_name_without_id(self):
        a = dict(style.analyse_scan(make_seq("Same", "")), id="")
        b = dict(style.analyse_scan(make_seq("same", "")), id="")
        self.assertEqual(len(style.merge_sequences([a], [b])), 1)

    def test_merge_caps_history(self):
        ms = [dict(style.analyse_scan(make_seq(f"S{i}", f"id{i}", n=4))) for i in range(40)]
        self.assertEqual(len(style.merge_sequences([], ms)), style.MAX_SEQUENCES)

    def test_save_load_roundtrip_and_corrupt_file(self):
        p = style.empty_profile()
        style.learn_into(p, [style.analyse_scan(make_seq())])
        style.save_profile(p)
        q = style.load_profile()
        self.assertEqual(q["traits"]["shots"], p["traits"]["shots"])
        self.assertIsNotNone(q["updated"])
        with open(self.path, "w") as f:
            f.write("{not json")
        self.assertEqual(style.load_profile()["sequences"], [])
        self.assertTrue(os.path.exists(self.path + ".bad"))

    def test_describe(self):
        p = style.empty_profile()
        self.assertIn("not learned", style.describe(p))
        style.learn_into(p, [style.analyse_scan(make_seq())])
        txt = style.describe(p)
        for want in ("Pacing", "Transitions", "Cross Dissolve", "Zoom", "Captions", "Music", "Colour", "Silence", "Structure"):
            self.assertIn(want, txt)


def median_of(m):
    return style.median(m["shot_lengths"])


class Plan(Scratch):
    def profile(self, **kw):
        p = style.empty_profile()
        style.learn_into(p, [style.analyse_scan(make_seq(**kw))])
        return p

    def test_params_from_traits(self):
        params = style.build_params(self.profile()["traits"])
        self.assertTrue(params["silence"]["remove_pauses"])
        self.assertEqual(params["silence"]["min_pause"], 0.8)       # p10 pause 0.6 + 0.2
        self.assertEqual(params["silence"]["sensitivity"], "normal")
        self.assertTrue(params["transitions"]["use"])
        self.assertEqual(params["transitions"]["name"], "Cross Dissolve")
        self.assertEqual(params["transitions"]["seconds"], 0.5)
        self.assertEqual(params["zoom"]["mode"], "motion")
        self.assertEqual(params["zoom"]["percent"], 12.0)
        self.assertTrue(params["captions"]["use"])
        self.assertEqual(params["captions"]["kind"], "styled")
        self.assertEqual(params["audio"]["duck_db"], 12.0)
        self.assertEqual(params["audio"]["fade_out_seconds"], 3.0)
        self.assertTrue(params["colour"]["lumetri"])

    def test_params_natural_editor(self):
        p = self.profile(skip=0.0, transitions=0, zoom_every=0, with_music=False, captions=False, lumetri=False)
        params = style.build_params(p["traits"])
        self.assertFalse(params["silence"]["remove_pauses"])
        self.assertFalse(params["transitions"]["use"])
        self.assertEqual(params["zoom"]["mode"], "none")
        self.assertFalse(params["captions"]["use"])
        self.assertFalse(params["audio"]["music"])
        self.assertFalse(params["colour"]["lumetri"])

    def test_overrides_win(self):
        p = self.profile()
        params = style.build_params(p["traits"], {"shot_seconds": 2, "transition": "none", "captions": False, "min_pause": 0.3,
                                                   "zoom_percent": 20, "duck_db": 9})
        self.assertEqual(params["pacing"]["target_shot_seconds"], 2.0)
        self.assertEqual(params["pacing"]["cuts_per_minute"], 30.0)
        self.assertFalse(params["transitions"]["use"])
        self.assertFalse(params["captions"]["use"])
        self.assertEqual(params["silence"]["min_pause"], 0.3)
        self.assertEqual(params["silence"]["sensitivity"], "tight")
        self.assertEqual(params["zoom"]["percent"], 20.0)
        self.assertEqual(params["audio"]["duck_db"], 9.0)

    def test_steps_order_and_availability(self):
        plan = style.build_plan(self.profile(), available=lambda n: n != "captions_add", seconds=120)
        tools = [s["tool"] for s in plan["steps"]]
        self.assertEqual(tools[0], "silence_remove")
        for t in ("zoom_motion", "transitions_apply", "captions_add", "ducking_apply", "fades_music_out"):
            self.assertIn(t, tools)
        cap = [s for s in plan["steps"] if s["tool"] == "captions_add"][0]
        self.assertFalse(cap["available"])
        self.assertEqual([s["order"] for s in plan["steps"]], list(range(1, len(plan["steps"]) + 1)))
        self.assertIn("about 40 shots", [s for s in plan["steps"] if s["area"] == "pacing"][0]["why"])
        self.assertTrue(plan["changes_nothing"])
        self.assertIn("not installed", style.plan_text(plan))
        json.dumps(plan)

    def test_plan_needs_a_profile(self):
        with self.assertRaises(SkillError):
            style.build_plan(style.empty_profile())

    def test_plan_with_only_stated_habits(self):
        p = style.empty_profile()
        p["overrides"] = {"shot_seconds": 2.0}
        plan = style.build_plan(p)
        self.assertEqual(plan["confidence"], "low")
        self.assertEqual(plan["params"]["pacing"]["target_shot_seconds"], 2.0)

    def test_confidence(self):
        self.assertEqual(style._confidence({"sequences": 1, "shots": 10}), "low")
        self.assertEqual(style._confidence({"sequences": 2, "shots": 10}), "medium")
        self.assertEqual(style._confidence({"sequences": 3, "shots": 100}), "high")

    def test_compare(self):
        t = self.profile()["traits"]
        same = style.compare(style.analyse_scan(make_seq("Again", "S9")), t)
        self.assertTrue(all(r["ok"] for r in same), [r for r in same if not r["ok"]])
        odd = style.analyse_scan(make_seq("Odd", "S8", shot=9, transitions=0, captions=False, zoom_every=0, lumetri=False, skip=0.0))
        rows = {r["area"]: r for r in style.compare(odd, t)}
        for area in ("pacing", "transitions", "zoom", "colour", "jump cuts"):
            self.assertFalse(rows[area]["ok"], area)
            self.assertTrue(rows[area]["advice"])
        self.assertIn("matches your style in", style.compare_text("Odd", list(rows.values())))


class Handlers(Scratch):
    def test_learn_active_saves_and_reads_back(self):
        f = self.fake(make_seq())
        out = run_command(*match("learn my style"), ctx=f.context())
        self.assertIn("Learned from 'Vlog 12'", out)
        self.assertEqual(f.called("nimbusStyleScan"), [{"specJson": json.dumps({"mode": "active"})}])
        self.assertEqual(len(f.calls), 1)                             # one bridge round trip, read only
        self.assertEqual(len(style.load_profile()["sequences"]), 1)

    def test_learn_last_and_named(self):
        f = self.fake(make_seq("A", "1"), make_seq("B", "2"))
        out = run_command(*match("learn my style from the last three sequences"), ctx=f.context())
        self.assertEqual(json.loads(f.called("nimbusStyleScan")[0]["specJson"]), {"mode": "last", "last": 3})
        self.assertIn("'A', 'B'", out)
        self.assertIn("covers 2 sequences", out)
        run_command(*match("learn my style from the sequence called weekly vlog"), ctx=f.context())
        self.assertEqual(json.loads(f.called("nimbusStyleScan")[1]["specJson"]), {"mode": "names", "names": ["weekly vlog"]})

    def test_learn_twice_does_not_double_count(self):
        f = self.fake(make_seq())
        run_command(*match("learn my style"), ctx=f.context())
        run_command(*match("learn my editing style"), ctx=f.context())
        self.assertEqual(len(style.load_profile()["sequences"]), 1)

    def test_learn_too_short(self):
        f = self.fake(make_seq(n=1, transitions=0, zoom_every=0, captions=False, with_music=False))
        with self.assertRaises(SkillError) as e:
            run_command(*match("learn my style"), ctx=f.context())
        self.assertIn("too little", str(e.exception))
        self.assertFalse(os.path.exists(self.path))

    def test_learn_reports_scan_failure(self):
        f = FakePremiere()
        f.on("nimbusStyleScan", lambda a: {"sequences": [], "skipped": ["no sequence named 'x'"]})
        with self.assertRaises(SkillError) as e:
            run_command(*match("learn my style from the sequence named x"), ctx=f.context())
        self.assertIn("no sequence named", str(e.exception))

    def test_learn_tool_scopes(self):
        f = self.fake(make_seq())
        r = run_tool("style_learn", {"scope": "last", "last": 2}, f.context())
        self.assertEqual(json.loads(f.called("nimbusStyleScan")[0]["specJson"])["last"], 2)
        self.assertIn("traits", r)
        with self.assertRaises(SkillError):
            run_tool("style_learn", {"scope": "name"}, f.context())
        with self.assertRaises(SkillError):
            run_tool("style_learn", {"scope": "last", "last": 99}, f.context())

    def test_show_before_and_after(self):
        f = self.fake(make_seq())
        self.assertIn("not learned", run_command(*match("show my style"), ctx=f.context()))
        run_command(*match("learn my style"), ctx=f.context())
        self.assertIn("Pacing", run_command(*match("what's my editing style"), ctx=f.context()))
        r = run_tool("style_show", {}, f.context())
        self.assertEqual(r["sequences"], ["Vlog 12"])

    def test_plan_command_and_tool(self):
        f = self.fake(make_seq(), timeline=make_timeline(video=[[("A", 0, 90)]]))
        with self.assertRaises(SkillError):
            run_command(*match("edit this in my usual style"), ctx=f.context())
        run_command(*match("learn my style"), ctx=f.context())
        before = len(f.calls)
        out = run_command(*match("edit this in my usual style"), ctx=f.context())
        self.assertIn("silence_remove", out)
        self.assertIn("plan only", out)
        self.assertEqual([c[0] for c in f.calls[before:]], ["nimbusTimeline"])   # a read, never a change
        r = run_tool("style_plan", {}, f.context())
        self.assertTrue(r["plan"]["steps"])
        for s in r["plan"]["steps"]:
            if s["tool"]:
                self.assertEqual(s["available"], s["tool"] in core.TOOLS)

    def test_plan_works_without_premiere(self):
        f = self.fake(make_seq())
        run_command(*match("learn my style"), ctx=f.context())
        g = FakePremiere()
        g.handlers.pop("nimbusTimeline")
        self.assertIn("plan only", run_command(*match("edit this in my style"), ctx=g.context()))

    def test_params_tool(self):
        f = self.fake(make_seq())
        with self.assertRaises(SkillError):
            run_tool("style_params", {}, f.context())
        run_command(*match("learn my style"), ctx=f.context())
        self.assertEqual(run_tool("style_params", {"area": "transitions"}, f.context())["transitions"]["name"], "Cross Dissolve")
        self.assertIn("pacing", run_tool("style_params", {}, f.context()))
        with self.assertRaises(SkillError):
            run_tool("style_params", {"area": "bogus"}, f.context())

    def test_compare_command(self):
        f = self.fake(make_seq())
        with self.assertRaises(SkillError):
            run_command(*match("does this match my style"), ctx=f.context())
        run_command(*match("learn my style"), ctx=f.context())
        out = run_command(*match("does this match my style"), ctx=f.context())
        self.assertIn("matches your style in 8 of 8", out)

    def test_set_commands_and_tool(self):
        f = self.fake()
        self.assertIn("typical shot length in seconds = 2", run_command(*match("my shots are about 2 seconds"), ctx=f.context()).replace(".0", ""))
        run_command(*match("i never use transitions"), ctx=f.context())
        run_command(*match("i always use captions"), ctx=f.context())
        ov = style.load_profile()["overrides"]
        self.assertEqual(ov, {"shot_seconds": 2.0, "transition": "none", "captions": True})
        run_command(*match("i never add captions"), ctx=f.context())
        self.assertFalse(style.load_profile()["overrides"]["captions"])
        run_tool("style_set", {"key": "transition", "value": "Dip to Black"}, f.context())
        run_tool("style_set", {"key": "music_db", "value": 18}, f.context())
        ov = style.load_profile()["overrides"]
        self.assertEqual(ov["transition"], "Dip to Black")
        self.assertEqual(ov["music_db"], -18.0)
        for bad in ({"key": "nope", "value": 1}, {"key": "shot_seconds", "value": "fast"}, {"key": "shot_seconds", "value": 500},
                    {"key": "captions", "value": "maybe"}, {"key": "transition", "value": ""}):
            with self.assertRaises(SkillError, msg=str(bad)):
                run_tool("style_set", bad, f.context())
        self.assertEqual(f.calls, [])                                  # stated habits never touch Premiere

    def test_forget_asks_first(self):
        f = self.fake(make_seq())
        self.assertIn("no style profile", run_command(*match("forget my style"), ctx=f.context()))
        run_command(*match("learn my style"), ctx=f.context())
        with self.assertRaises(NeedsApproval) as e:
            run_command(*match("forget my editing style"), ctx=f.context())
        self.assertIn("cannot be undone", " ".join(e.exception.details))
        self.assertTrue(os.path.exists(self.path))
        self.assertEqual(run_command(*match("forget my editing style"), ctx=f.context(approved=True)), "Forgot your editing style.")
        self.assertFalse(os.path.exists(self.path))

    def test_registered_names(self):
        for t in ("style_learn", "style_show", "style_plan", "style_params", "style_compare", "style_set", "style_forget"):
            self.assertIn(t, core.TOOLS)
        names = {c.name for c in core.COMMANDS if c.module.endswith("style")}
        self.assertTrue({"style_learn", "style_show", "style_plan", "style_compare", "style_forget"} <= names)
        for c in core.COMMANDS:
            if c.module.endswith("style"):
                self.assertGreaterEqual(len(c.examples), 2, c.name)


if __name__ == "__main__":
    unittest.main()
