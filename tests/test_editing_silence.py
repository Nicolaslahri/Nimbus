"""Silence skill: planning is pure Python; handlers run against FakePremiere (no Premiere, no ffmpeg)."""
import copy
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import silence as S  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

FPS = 30.0


def clip(name, s, e, media, inp=0.0, **kw):
    d = {"name": name, "start": float(s), "end": float(e), "inPoint": float(inp), "outPoint": float(inp + (e - s)), "mediaPath": media}
    d.update(kw)
    return d


class Planning(unittest.TestCase):
    def test_interval_helpers(self):
        self.assertEqual(S.merge([(3, 4), (0, 1), (0.5, 2), (2, 2.0000001)], eps=0.01), [(0, 2), (3, 4)])
        self.assertEqual(S.subtract([(0, 10)], [(2, 3), (5, 12)]), [(0, 2), (3, 5)])
        self.assertEqual(S.clamp([(-1, 2), (9, 20)], 0, 10), [(0, 2), (9, 10)])

    def test_presets_and_overrides(self):
        self.assertEqual(S.settings().min_pause, 0.6)
        self.assertEqual(S.settings("aggressive").name, "tight")
        self.assertEqual(S.settings("low").pad, 0.25)
        p = S.settings("normal", min_pause="two", pad=0.05, noise_db=-40)
        self.assertEqual((p.min_pause, p.pad, p.noise_db), (2.0, 0.05, -40.0))
        for bad in (dict(sensitivity="wild"), dict(min_pause=0.01), dict(pad=5), dict(noise_db=0), dict(min_pause="soon")):
            with self.assertRaises(SkillError):
                S.settings(**bad)

    def test_clip_silences_uses_in_point_and_speed(self):
        # timeline 10..20 shows source 100..120 (2x speed); source silence 104..108 -> timeline 12..14
        c = clip("A", 10, 20, "/m/a.mp4", inp=100)
        c["outPoint"] = 120.0
        cov, sil = S.clip_silences(c, [(0, 50), (104, 108), (118, 140)], 0, 100)
        self.assertEqual(cov, [(10, 20)])
        self.assertEqual([(round(a, 6), round(b, 6)) for a, b in sil], [(12.0, 14.0), (19.0, 20.0)])

    def test_clip_silences_limited_to_range(self):
        c = clip("A", 0, 30, "/m/a.mp4")
        cov, sil = S.clip_silences(c, [(5, 7)], 6, 20)
        self.assertEqual(cov, [(6, 20)])
        self.assertEqual(sil, [(6, 7)])

    def test_reversed_clip_counts_as_sound(self):
        c = clip("A", 0, 10, "/m/a.mp4")
        c["outPoint"] = 0.0
        cov, sil = S.clip_silences(c, [(0, 10)], 0, 10)
        self.assertEqual((cov, sil), ([(0, 10)], []))

    def test_combine_needs_every_track_quiet(self):
        host = ([(0, 20)], [(5, 8), (12, 15)])
        guest = ([(0, 20)], [(6, 9), (12, 15)])
        silent, cov = S.combine([host, guest], 0.01)
        self.assertEqual(silent, [(6, 8), (12, 15)])
        self.assertEqual(cov, [(0, 20)])

    def test_combine_unanalysed_clip_blocks(self):
        voice = ([(0, 20)], [(5, 10)])
        unknown = ([(0, 20)], [])
        self.assertEqual(S.combine([voice, unknown], 0.01)[0], [])

    def test_plan_cuts_pad_min_and_frame_rounding(self):
        cuts, pauses, longest = S.plan_cuts([(5, 7), (12, 12.5)], [(0, 30)], FPS, 0.6, 0.15)
        self.assertEqual(pauses, 1)
        self.assertEqual(cuts, [(155, 205)])           # 5.1667 .. 6.8333, rounded inward
        self.assertEqual(longest, 2)
        a, b = cuts[0]
        self.assertGreaterEqual(a / FPS, 5.15)
        self.assertLessEqual(b / FPS, 6.85)

    def test_plan_cuts_trims_to_audio_edges_without_pad(self):
        cuts, _, _ = S.plan_cuts([(0, 2), (28, 30)], [(0, 30)], FPS, 0.6, 0.15)
        self.assertEqual(cuts[0], (0, 55))             # 0 .. 1.85 (pad only on the speech side)
        self.assertEqual(cuts[1], (845, 900))          # 28.15 .. 30

    def test_plan_cuts_pad_larger_than_pause_cuts_nothing(self):
        cuts, pauses, _ = S.plan_cuts([(5, 5.7)], [(0, 30)], FPS, 0.6, 0.34)
        self.assertEqual((cuts, pauses), ([], 1))

    def test_plan_cuts_joins_touching_cuts(self):
        cuts, _, _ = S.plan_cuts([(5, 6), (6, 7.5)], [(0, 30)], FPS, 0.6, 0.0)
        self.assertEqual(len(cuts), 1)                 # touching/overlapping cuts merge into one

    def test_apply_cuts_matches_hand_math(self):
        tl = make_timeline(video=[[clip("A", 0, 30, "/m/a")]], audio=[[clip("A", 0, 30, "/m/a")]], fps=FPS)
        out = S.apply_cuts(tl, [(150, 210), (300, 330)])        # 5-7 and 10-11
        v = out["tracks"]["video"][0]["clips"]
        self.assertEqual([(round(c["start"], 3), round(c["end"], 3), round(c["inPoint"], 3)) for c in v],
                         [(0, 5, 0), (5, 8, 7), (8, 27, 11)])
        self.assertEqual(round(out["seconds"], 3), 27)
        self.assertEqual(S.compare(out, out, FPS), [])

    def test_compare_reports_drift(self):
        tl = make_timeline(video=[[clip("A", 0, 30, "/m/a")]], fps=FPS)
        good = S.apply_cuts(tl, [(150, 210)])
        bad = copy.deepcopy(good)
        bad["tracks"]["video"][0]["clips"][1]["start"] += 0.5
        self.assertTrue(S.compare(good, bad, FPS))

    def test_blocker_warning_for_music(self):
        by = {"A1": ([(0, 60)], [(5, 8), (20, 25)]), "A2": ([(0, 60)], [])}
        self.assertIn("A2", S.blocker_warnings(by, [])[0])
        self.assertEqual(S.blocker_warnings({"A1": ([(0, 60)], [(5, 8)])}, []), [])

    def test_scope_and_tracks(self):
        tl = make_timeline(video=[[clip("A", 0, 10, "/m/a"), clip("B", 10, 20, "/m/b", selected=True)]],
                           audio=[[clip("A", 0, 10, "/m/a"), clip("B", 10, 20, "/m/b")], [clip("M", 0, 20, "/m/m")]], fps=FPS)
        lo, hi, only, label = S.scope_range(tl, "auto")
        self.assertEqual((lo, hi, only), (10, 20, set()))
        self.assertEqual(S.scope_range(tl, "all")[:2], (0.0, 20))
        self.assertEqual(S.parse_tracks("A1 and a2"), {0, 1})
        self.assertIsNone(S.parse_tracks(None))
        with self.assertRaises(SkillError):
            S.parse_tracks("v1")
        srcs = S.pick_sources(tl, 0, 20, tracks={1})
        self.assertEqual([s.label for s in srcs], ["A2"])
        with self.assertRaises(SkillError):
            S.scope_range(make_timeline(video=[[clip("A", 0, 5, "/m/a")]]), "selection")

    def test_selected_audio_clips_only(self):
        tl = make_timeline(audio=[[clip("A", 0, 10, "/m/a", selected=True), clip("B", 10, 20, "/m/b")]], fps=FPS)
        lo, hi, only, _ = S.scope_range(tl, "auto")
        self.assertEqual((lo, hi, only), (0, 10, {(0, 0)}))
        self.assertEqual([s.clip["name"] for s in S.pick_sources(tl, lo, hi, only)], ["A"])

    def test_disabled_and_muted_audio_ignored(self):
        tl = make_timeline(audio=[[clip("A", 0, 10, "/m/a", enabled=False)], [clip("B", 0, 10, "/m/b")]], fps=FPS)
        tl["tracks"]["audio"][1]["muted"] = True
        self.assertEqual(S.pick_sources(tl, 0, 10), [])

    def test_blocked_tracks(self):
        tl = make_timeline(video=[[clip("A", 0, 10, "/m/a")], [clip("T", 0, 10, "/m/t")]], fps=FPS)
        tl["tracks"]["video"][1]["locked"] = True
        self.assertEqual(S.blocked_tracks(tl, 5), ["V2"])
        self.assertEqual(S.blocked_tracks(tl, 10.5), [])


# ---------------------------------------------------------------- handlers

class World:
    """Temp media files, a timeline whose audio has two pauses, and a FakePremiere that really applies the cuts."""

    def __init__(self, test, extra_audio=None, locked=None, silences=None):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        self.media = os.path.join(self.dir.name, "talk.mp4")
        open(self.media, "w").close()
        self.silences = silences if silences is not None else {self.media: [(5.0, 7.0), (12.0, 12.5), (20.0, 23.0)]}
        v = [clip("Talk", 0, 30, self.media)]
        a = [clip("Talk", 0, 30, self.media)]
        audio = [a] + ([extra_audio(self)] if extra_audio else [])
        self.tl = make_timeline(video=[v, [clip("Logo", 3, 28, os.path.join(self.dir.name, "logo.png"))]], audio=audio, fps=FPS)
        self.tl["tracks"]["video"][1]["locked"] = bool(locked)
        self.fake = FakePremiere(self.tl)
        self.original = copy.deepcopy(self.tl)
        self.dup = {"opened": True, "problems": []}
        self.cut_result = {"verified": True, "problems": []}
        self.shift_bug = 0.0
        self.pending = []
        self.fake.on("nimbusSilenceDuplicate", self._dup)
        self.fake.on("nimbusSilenceCut", self._cut)
        self.fake.on("nimbusSilenceShift", self._shift)
        self.fake.on("addSequenceMarker", lambda a: {"verified": True})
        self.patch = mock.patch.object(S, "_detect", side_effect=lambda p, db, mn, st=None: self.silences[p])

    def _dup(self, a):
        if self.dup.get("opened"):
            self.fake.timeline["name"] = a["newName"]
            self.fake.timeline["id"] = "seq-2"
        return {"id": "seq-2", "name": a["newName"], "opened": self.dup["opened"], "problems": self.dup["problems"],
                "verified": self.dup["opened"]}

    def _cut(self, a):
        n = len(json.loads(a["cutsJson"]))
        return dict(self.cut_result, razored=n * 2, removed=n)

    def _shift(self, a):
        cuts = [(round(x * FPS), round(y * FPS)) for x, y in json.loads(a["cutsJson"])]
        want = S.apply_cuts(self.original, cuts)["tracks"][a["type"]][a["index"]]
        row = self.fake.timeline["tracks"][a["type"]][a["index"]]
        row["clips"] = copy.deepcopy(want["clips"])
        for c in row["clips"]:
            c["start"] += self.shift_bug
            c["end"] += self.shift_bug
        return {"moved": len(row["clips"]), "problems": [], "verified": True}

    def ctx(self, approved=True, **kw):
        return self.fake.context(approved=approved, **kw)


class Handlers(unittest.TestCase):
    def setUp(self):
        S._CACHE.clear()
        HISTORY.items = []

    def world(self, **kw):
        w = World(self, **kw)
        p = w.patch.start()
        self.addCleanup(w.patch.stop)
        w.detect = p
        return w

    def test_dry_run_changes_nothing(self):
        w = self.world()
        r = run_tool("silence_plan", {}, w.ctx())
        self.assertEqual(r["cuts"], 2)
        self.assertEqual(r["cut_ranges"][0], [5.167, 6.833])
        self.assertIn("Nothing was changed", r["message"])
        self.assertFalse([f for f, _ in w.fake.calls if f.startswith("nimbusSilence")])

    def test_remove_asks_first(self):
        w = self.world()
        with self.assertRaises(NeedsApproval) as cm:
            run_tool("silence_remove", {}, w.ctx(approved=False))
        self.assertIn("2 pauses", cm.exception.summary)
        self.assertTrue(any("copy" in d for d in cm.exception.details))
        self.assertFalse([f for f, _ in w.fake.calls if f.startswith("nimbusSilence")])

    def test_remove_on_duplicate_end_to_end(self):
        w = self.world()
        r = run_tool("silence_remove", {}, w.ctx())
        names = [f for f, _ in w.fake.calls if f.startswith("nimbusSilence")]
        self.assertEqual(names[0], "nimbusSilenceDuplicate")
        self.assertEqual(names.count("nimbusSilenceCut"), 1)
        self.assertEqual(names.count("nimbusSilenceShift"), 3)       # V1, V2, A1
        self.assertTrue(r["changed"] and r["verified"])
        self.assertIn("(no silence)", r["message"])
        self.assertIn("original is untouched", r["message"])
        self.assertEqual(HISTORY.items[-1][0], "Remove silences")
        self.assertGreater(HISTORY.items[-1][1], 3)
        # 5.15-6.85 and 20.15-22.85 are gone (rounded inward to frames)
        self.assertAlmostEqual(r["removed_seconds"], (205 - 155 + 685 - 605) / FPS, places=2)
        self.assertAlmostEqual(w.fake.timeline["tracks"]["audio"][0]["clips"][-1]["end"], 30 - r["removed_seconds"], places=2)

    def test_second_clip_track_is_kept_in_sync(self):
        w = self.world()
        run_tool("silence_remove", {}, w.ctx())
        v1 = w.fake.timeline["tracks"]["video"][0]["clips"]
        a1 = w.fake.timeline["tracks"]["audio"][0]["clips"]
        self.assertEqual([(round(c["start"], 3), round(c["end"], 3)) for c in v1], [(round(c["start"], 3), round(c["end"], 3)) for c in a1])
        logo = w.fake.timeline["tracks"]["video"][1]["clips"]
        self.assertEqual(len(logo), 3)                                # the title card is cut at the same times

    def test_chunks_for_many_cuts(self):
        w = self.world()
        w.silences[w.media] = [(i * 2.0 + 0.2, i * 2.0 + 1.5) for i in range(14)]
        r = run_tool("silence_remove", {"scope": "all"}, w.ctx())
        cuts = [c for c in w.fake.called("nimbusSilenceCut")]
        self.assertEqual(len(cuts), 2)
        self.assertLessEqual(len(json.loads(cuts[0]["cutsJson"])), S.CHUNK)
        self.assertEqual(r["cuts"], 14)

    def test_nothing_to_cut(self):
        w = self.world(silences={})
        w.silences = {w.media: [(5.0, 5.3)]}
        r = run_tool("silence_remove", {}, w.ctx(approved=False))
        self.assertFalse(r["changed"])
        self.assertIn("Nothing to cut", r["message"])

    def test_locked_track_blocks_before_asking(self):
        w = self.world(locked=True)
        with self.assertRaises(SkillError) as cm:
            run_tool("silence_remove", {}, w.ctx(approved=False))
        self.assertIn("V2", str(cm.exception))
        self.assertIn("locked", str(cm.exception))

    def test_copy_not_opened_means_no_cutting(self):
        w = self.world()
        w.dup = {"opened": False, "problems": ["could not open"]}
        with self.assertRaises(SkillError):
            run_tool("silence_remove", {}, w.ctx())
        self.assertEqual(w.fake.called("nimbusSilenceCut"), [])

    def test_copy_must_match_original(self):
        w = self.world()
        orig = w.fake.handlers["nimbusSilenceDuplicate"]

        def odd(a):
            r = orig(a)
            w.fake.timeline["tracks"]["video"][0]["clips"][0]["end"] = 29.0
            return r
        w.fake.on("nimbusSilenceDuplicate", odd)
        with self.assertRaises(SkillError) as cm:
            run_tool("silence_remove", {}, w.ctx())
        self.assertIn("does not match", str(cm.exception))
        self.assertEqual(w.fake.called("nimbusSilenceCut"), [])

    def test_unverified_cut_stops_and_says_so(self):
        w = self.world()
        w.cut_result = {"verified": False, "problems": ["V1: the cut at 5.1667 s could not be verified"]}
        with self.assertRaises(SkillError) as cm:
            run_tool("silence_remove", {}, w.ctx())
        self.assertIn("part-edited", str(cm.exception))
        self.assertEqual(w.fake.called("nimbusSilenceShift"), [])

    def test_drift_is_caught_by_the_final_check(self):
        w = self.world()
        w.shift_bug = 0.5
        with self.assertRaises(SkillError) as cm:
            run_tool("silence_remove", {}, w.ctx())
        self.assertIn("does not match", str(cm.exception))

    def test_in_place_skips_duplicate(self):
        w = self.world()
        with self.assertRaises(NeedsApproval) as cm:
            run_tool("silence_remove", {"in_place": True}, w.ctx(approved=False))
        self.assertIn("THIS sequence", cm.exception.details[0])
        r = run_tool("silence_remove", {"in_place": "true"}, w.ctx())
        self.assertEqual(w.fake.called("nimbusSilenceDuplicate"), [])
        self.assertTrue(r["verified"])

    def test_failed_file_is_treated_as_sound(self):
        w = self.world()
        w.patch.stop()
        with mock.patch.object(S, "_detect", side_effect=RuntimeError("ffmpeg exploded")):
            r = run_tool("silence_plan", {}, w.ctx())
        w.patch.start()
        self.assertEqual(r["cuts"], 0)
        self.assertTrue(any("treated as sound" in x for x in r["warnings"]))

    def test_offline_file_blocks_cutting_through_it(self):
        w = self.world()
        os.remove(w.media)
        r = run_tool("silence_plan", {}, w.ctx())
        self.assertEqual(r["cuts"], 0)
        self.assertTrue(any("offline" in x for x in r["warnings"]))

    def test_second_mic_keeps_pause_alive(self):
        def guest(w):
            g = os.path.join(w.dir.name, "guest.wav")
            open(g, "w").close()
            w.silences[g] = [(0.0, 6.0), (20.0, 23.0)]
            return [clip("Guest", 0, 30, g)]
        w = self.world(extra_audio=guest)
        r = run_tool("silence_plan", {}, w.ctx())
        # host quiet 5-7, guest quiet until 6: only 5-6 is quiet on both, plus 20-23
        self.assertEqual(r["cuts"], 2)
        self.assertLessEqual(r["cut_ranges"][0][1], 5.85)

    def test_cache_listens_once(self):
        w = self.world()
        run_tool("silence_plan", {}, w.ctx())
        run_tool("silence_plan", {}, w.ctx())
        self.assertEqual(w.detect.call_count, 1)
        run_tool("silence_plan", {"sensitivity": "tight"}, w.ctx())
        self.assertEqual(w.detect.call_count, 2)

    def test_mark_adds_markers_only(self):
        w = self.world()
        r = run_tool("silence_mark", {}, w.ctx(approved=False))
        self.assertEqual(r["markers"], 2)
        self.assertEqual(len(w.fake.called("addSequenceMarker")), 2)
        m = json.loads(w.fake.called("addSequenceMarker")[0]["paramsJson"])
        self.assertAlmostEqual(m["time"], 5.167, places=3)
        self.assertFalse([f for f, _ in w.fake.calls if f.startswith("nimbusSilence")])


class Commands(unittest.TestCase):
    def test_every_example_routes_here(self):
        mine = [c for c in editing.COMMANDS if c.module.endswith("silence")]
        self.assertEqual({c.name for c in mine}, {"silence_cut", "silence_check", "silence_flag"})
        for c in mine:
            self.assertTrue(2 <= len(c.examples) <= 8, c.name)
            for ex in c.examples:
                got = match(ex)
                self.assertIsNotNone(got, ex)
                self.assertIs(got[0], c, ex)

    def test_slots(self):
        self.assertEqual(match("remove the silences tightly")[1], {"level": "tightly"})
        self.assertEqual(match("remove pauses longer than half a second"), None)
        self.assertEqual(match("remove pauses longer than two seconds")[1], {"secs": "two"})
        self.assertEqual(match("please remove the silences in the timeline")[0].name, "silence_cut")

    def test_command_runs_tool_with_level(self):
        S._CACHE.clear()
        w = World(self)
        with mock.patch.object(S, "_detect", side_effect=lambda p, db, mn, st=None: w.silences[p]) as d:
            cmd, slots = match("remove pauses longer than 2.5 seconds")
            with self.assertRaises(NeedsApproval) as cm:
                run_command(cmd, slots, w.ctx(approved=False))
            self.assertIn("1 pause", cm.exception.summary)
            self.assertEqual(d.call_args[0][2], 2.5)
            cmd, slots = match("how much dead air is there")
            msg = run_command(cmd, slots, w.ctx())
            self.assertIn("Would cut 2 pauses", msg)

    def test_registered_tools(self):
        for n in ("silence_plan", "silence_remove", "silence_mark"):
            self.assertIn(n, editing.TOOLS)
        names = [h["name"] for h in editing.find_tools("remove silence dead air from the timeline")]
        self.assertIn("silence_remove", names)


if __name__ == "__main__":
    unittest.main()
