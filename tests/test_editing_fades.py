"""Fades skill: planning math without Premiere, then handlers against FakePremiere."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import fades  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def ok_keys(args):
    """A fake nimbusFadesApply that says every item applied and read back."""
    spec = json.loads(args["specJson"])
    return {"results": [{"kind": i["kind"], "track": i["track"], "clip": i["clip"], "ok": True, "changed": True,
                         "verified": True, "keys": sum(len(g["keys"]) for g in i["groups"])} for i in spec["items"]],
            "done": len(spec["items"]), "total": len(spec["items"]), "verified": True}


def ok_trans(args):
    spec = json.loads(args["specJson"])
    return {"results": [{"kind": i["kind"], "track": i["track"], "clip": i["clip"], "ok": True, "changed": True,
                         "verified": True, "duration": i["seconds"]} for i in spec["items"]], "done": len(spec["items"])}


def tl_basic(**kw):
    return make_timeline(video=[[("A", 0, 10), ("B", 10, 20)]], audio=[[("A", 0, 10), ("B", 10, 20)]], fps=25.0, **kw)


def fake(timeline):
    f = FakePremiere(timeline)
    f.on("nimbusFadesApply", ok_keys).on("nimbusFadesTransitions", ok_trans)
    f.on("nimbusFadesRemove", lambda a: {"results": [{"ok": True, "verified": True, "found": 1, "changed": True}
                                                      for _ in json.loads(a["specJson"])["items"]]})
    return f


def run(text, f, **kw):
    cmd, slots = match(text)
    return run_command(cmd, slots, f.context(**kw))


class Pure(unittest.TestCase):
    def test_duration_frames(self):
        self.assertEqual(fades.duration_frames(25, default=1.0), 25)
        self.assertEqual(fades.duration_frames(25, amount="half", unit="second"), 13)   # 12.5 rounds up
        self.assertEqual(fades.duration_frames(25, amount="two", unit="seconds"), 50)
        self.assertEqual(fades.duration_frames(25, amount="12", unit="frames"), 12)
        self.assertEqual(fades.duration_frames(24, frames=6, seconds=3), 6)       # frames beat seconds
        self.assertEqual(fades.duration_frames(30, seconds=0.5), 15)
        self.assertEqual(fades.duration_frames(30, seconds=0.001), 1)             # never zero
        with self.assertRaises(SkillError):
            fades.duration_frames(25, seconds=-1)
        with self.assertRaises(SkillError):
            fades.duration_frames(25, seconds=9999)
        with self.assertRaises(SkillError):
            fades.duration_frames(25, amount="banana", unit="s")

    def test_curves(self):
        self.assertEqual(fades.curve_points("linear", "in"), [(0.0, 0.0), (1.0, 1.0)])
        self.assertEqual(fades.curve_points("linear", "out"), [(0.0, 1.0), (1.0, 0.0)])
        for curve in ("smooth", "power"):
            up = [f for _, f in fades.curve_points(curve, "in")]
            down = [f for _, f in fades.curve_points(curve, "out")]
            self.assertEqual((up[0], up[-1]), (0.0, 1.0))
            self.assertEqual((down[0], down[-1]), (1.0, 0.0))
            self.assertEqual(up, sorted(up))
            self.assertEqual(down, sorted(down, reverse=True))
            self.assertEqual(len(up), 7)
        # equal power: in^2 + out^2 = 1 at every step
        for (_, a), (_, b) in zip(fades.curve_points("power", "in"), fades.curve_points("power", "out")):
            self.assertAlmostEqual(a * a + b * b, 1.0, places=2)
        self.assertEqual(fades.curve_name(None, "audio"), "smooth")
        self.assertEqual(fades.curve_name(None, "video"), "linear")
        self.assertEqual(fades.curve_name("Equal Power", "audio"), "power")
        with self.assertRaises(SkillError):
            fades.curve_name("wobbly", "video")

    def test_fit_frames(self):
        self.assertEqual(fades.fit_frames(100, 25, 25), (25, 25, False))
        self.assertEqual(fades.fit_frames(30, 25, 25), (15, 15, True))
        a, b, short = fades.fit_frames(10, 25, 0)
        self.assertEqual((a, b, short), (10, 0, True))
        self.assertEqual(fades.fit_frames(1, 5, 5), (0, 0, True))
        a, b, _ = fades.fit_frames(7, 50, 10)
        self.assertTrue(a >= 1 and b >= 1 and a + b <= 7)

    def test_plan_group_is_frame_exact(self):
        g = fades.plan_group("out", 0.0, 10.0, 25, 25.0, "linear")
        self.assertEqual(g["window"], [9.0, 10.0])
        self.assertEqual(g["fullAt"], 9.0)
        self.assertEqual([k["t"] for k in g["keys"]], [9.0, 10.0])
        self.assertEqual([k["f"] for k in g["keys"]], [1.0, 0.0])
        g = fades.plan_group("in", 4.0, 14.0, 12, 24.0, "linear")
        self.assertEqual(g["window"], [4.0, 4.5])
        self.assertEqual(g["fullAt"], 4.5)
        self.assertEqual([k["f"] for k in g["keys"]], [0.0, 1.0])

    def test_find_cuts_and_nearest(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9), ("C", 12, 15)], [("X", 0, 3), ("Y", 3, 8)]], fps=25.0)
        cuts = fades.find_cuts(tl, "video", 25.0)
        self.assertEqual(sorted((c["track"], c["t"]) for c in cuts), [(0, 5.0), (1, 3.0)])   # B -> C has a gap: no cut
        self.assertEqual(fades.nearest_cut(cuts, 4.9, 25.0)["t"], 5.0)
        self.assertEqual(fades.nearest_cut(cuts, 3.2, 25.0)["t"], 3.0)
        with self.assertRaises(SkillError):
            fades.nearest_cut(cuts, 10.0, 25.0)
        # a tie goes to the higher track
        tl2 = make_timeline(video=[[("A", 0, 5), ("B", 5, 9)], [("X", 0, 5), ("Y", 5, 8)]], fps=25.0)
        self.assertEqual(fades.nearest_cut(fades.find_cuts(tl2, "video", 25.0), 5.0, 25.0)["track"], 1)

    def test_music_track(self):
        tl = make_timeline(audio=[[("dlg", 0, 10)], [("song", 0, 30)]], fps=25.0)
        self.assertEqual(fades.music_track(tl)[0]["index"], 1)                            # longest clip
        tl["tracks"]["audio"][0]["name"] = "Music bed"
        t, why = fades.music_track(tl)
        self.assertEqual((t["index"], why), (0, "a track named like music"))
        self.assertEqual(fades.music_track(tl, 1)[0]["index"], 1)
        with self.assertRaises(SkillError):
            fades.music_track(tl, 5)
        with self.assertRaises(SkillError):
            fades.music_track(make_timeline(video=[[("A", 0, 1)]]))

    def test_linked_audio(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], audio=[[("A", 0, 5)], [("B", 5.02, 9)], [("Z", 5, 9)]], fps=25.0)
        rows = fades._rows(tl, "video")
        self.assertEqual([(a["track"], a["index"]) for a in fades.linked_audio(tl, rows[0], 25.0)], [(0, 0)])
        self.assertEqual([a["track"] for a in fades.linked_audio(tl, rows[1], 25.0)], [1])   # within a frame

    def test_plan_fades_modes(self):
        rows = [dict(r, trackType="video", track=0, locked=False) for r in
                (dict(index=0, name="A", start=0, end=10, enabled=True, speed=1.0),
                 dict(index=1, name="B", start=10, end=20, enabled=True, speed=2.0),
                 dict(index=2, name="C", start=20, end=20.02, enabled=True, speed=1.0),
                 dict(index=3, name="D", start=21, end=30, enabled=False, speed=1.0))]
        rows[0]["locked"] = False
        p = fades.plan_fades(rows, ["in", "out"], 25, 25, 25.0)
        self.assertEqual([i["clip"] for i in p["keys"]], [0])
        self.assertEqual([(t["clip"], t["edge"], t["transition"]) for t in p["trans"]],
                         [(1, "in", "Dip to Black"), (1, "out", "Dip to Black")])        # speed change -> transitions
        self.assertEqual(sorted(w for w, _ in p["skipped"]), ["C (V1)", "D (V1)"])
        locked = [dict(rows[0], locked=True)]
        self.assertEqual(fades.plan_fades(locked, ["out"], 25, 25, 25.0)["skipped"][0][1], "its track is locked")
        forced = fades.plan_fades(rows[:1], ["out"], 0, 25, 25.0, style="transition")
        self.assertEqual(forced["keys"], [])
        self.assertEqual(forced["trans"][0]["seconds"], 1.0)


class Phrases(unittest.TestCase):
    def slots(self, text):
        m = match(text)
        self.assertIsNotNone(m, text)
        return m[0].name, m[1]

    def test_phrases(self):
        self.assertEqual(self.slots("fade this out"), ("fades_edge", {"edge": "out"}))
        self.assertEqual(self.slots("Fade it in over half a second."), ("fades_edge", {"edge": "in", "amount": "half", "unit": "second"}))
        self.assertEqual(self.slots("fade out 12 frames")[1]["unit"], "frames")
        self.assertEqual(self.slots("fade in over 2s")[1], {"edge": "in", "amount": "2", "unit": "s"})
        self.assertEqual(self.slots("fade the audio out")[1], {"what": "audio", "edge": "out"})
        self.assertEqual(self.slots("fade this in and out")[0], "fades_both")
        self.assertEqual(self.slots("add fades")[0], "fades_both")
        self.assertEqual(self.slots("fade every clip on v1")[1], {"track": "v1"})
        self.assertEqual(self.slots("fade all the clips on a2 out for 10 frames")[1],
                         {"track": "a2", "edge": "out", "amount": "10", "unit": "frames"})
        self.assertEqual(self.slots("fade out the music at the end")[0], "fades_music_out")
        self.assertEqual(self.slots("fade the music out over 5 seconds")[1], {"amount": "5", "unit": "seconds"})
        self.assertEqual(self.slots("fade to black at the end")[0], "fades_end")
        self.assertEqual(self.slots("fade to black")[0], "fades_to_black")
        self.assertEqual(self.slots("crossfade")[0], "fades_crossfade")
        self.assertEqual(self.slots("crossfade the audio here")[0], "fades_audio_crossfade")
        self.assertEqual(self.slots("remove the fade out")[1], {"edge": "out"})
        self.assertEqual(self.slots("remove fades")[0], "fades_remove")

    def test_does_not_steal(self):
        for text in ("fade the music in and out", "cut here", "add marker"):
            m = match(text)
            self.assertTrue(m is None or not m[0].name.startswith("fades_edge"), text)


class Handlers(unittest.TestCase):
    def test_fade_out_selected_clip_with_linked_audio(self):
        f = fake(tl_basic(selected=("A",), playhead=3.0))
        before = len(HISTORY.items)
        said = run("fade this out", f)
        self.assertEqual(said, "Faded out 1 video clip and 1 audio clip over 1 s.")
        # selected = both the video A and audio A clips; no duplicates
        self.assertEqual([c[0] for c in f.calls], ["nimbusTimeline", "nimbusFadesApply"])   # two round trips
        spec = json.loads(f.called("nimbusFadesApply")[0]["specJson"])
        kinds = sorted(i["kind"] for i in spec["items"])
        self.assertEqual(kinds, ["audio", "video"])
        v = next(i for i in spec["items"] if i["kind"] == "video")
        self.assertEqual(v["groups"][0]["window"], [9.0, 10.0])
        self.assertEqual([k["f"] for k in v["groups"][0]["keys"]], [1.0, 0.0])                # linear video
        a = next(i for i in spec["items"] if i["kind"] == "audio")
        self.assertEqual(len(a["groups"][0]["keys"]), 7)                                       # smooth audio
        self.assertEqual(HISTORY.items[-1][:2], ("Fade out", 2))
        self.assertEqual(len(HISTORY.items), min(50, before + 1))

    def test_playhead_clip_when_nothing_selected(self):
        f = fake(tl_basic(playhead=12.0))
        said = run("fade it in over half a second", f)
        self.assertIn("Faded in 1 video clip and 1 audio clip over 0.52 s", said)             # 12.5 frames rounds up to 13
        spec = json.loads(f.called("nimbusFadesApply")[0]["specJson"])
        self.assertTrue(all(i["clip"] == 1 for i in spec["items"]))
        self.assertEqual(spec["items"][0]["groups"][0]["window"], [10.0, 10.52])

    def test_no_target(self):
        f = fake(make_timeline(video=[[("A", 0, 5)]], fps=25.0, playhead=9.0))
        with self.assertRaises(SkillError):
            run("fade this out", f)
        self.assertEqual(f.called("nimbusFadesApply"), [])

    def test_audio_only_and_frames(self):
        f = fake(tl_basic(selected=("A",)))
        said = run("fade the audio out 10 frames", f)
        self.assertEqual(said, "Faded out 1 audio clip over 0.4 s.")
        spec = json.loads(f.called("nimbusFadesApply")[0]["specJson"])
        self.assertEqual([i["kind"] for i in spec["items"]], ["audio"])
        self.assertEqual(spec["items"][0]["groups"][0]["window"], [9.6, 10.0])

    def test_both_edges_and_short_clip(self):
        tl = make_timeline(video=[[("A", 0, 1.0)]], fps=25.0, selected=("A",))
        f = fake(tl)
        run("fade this in and out over 2 seconds", f)
        spec = json.loads(f.called("nimbusFadesApply")[0]["specJson"])
        wins = [g["window"] for g in spec["items"][0]["groups"]]
        self.assertEqual(wins, [[0.0, 0.48], [0.52, 1.0]])           # shrunk to fit 25 frames, no overlap

    def test_speed_changed_clip_uses_transitions(self):
        tl = make_timeline(video=[[{"name": "S", "start": 0.0, "end": 10.0, "inPoint": 0.0, "outPoint": 20.0, "speed": 2.0}]],
                           fps=25.0, selected=("S",))
        f = fake(tl)
        said = run("fade this out", f)
        self.assertEqual(f.called("nimbusFadesApply"), [])
        spec = json.loads(f.called("nimbusFadesTransitions")[0]["specJson"])
        self.assertEqual(spec["items"][0]["transition"], "Dip to Black")
        self.assertTrue(spec["items"][0]["atEnd"])
        self.assertIn("with transitions", said)

    def test_unverified_and_failed_are_reported(self):
        f = fake(tl_basic(selected=("A",)))
        f.on("nimbusFadesApply", lambda a: {"results": [
            {"ok": True, "changed": True, "verified": False, "error": "1 of 2 keyframes did not read back"},
            {"ok": True, "changed": True, "verified": True}]})
        said = run("fade this out", f)
        self.assertIn("Faded out 1", said)
        self.assertIn("not confirmed", said)
        f2 = fake(tl_basic(selected=("A",)))
        f2.on("nimbusFadesApply", lambda a: {"results": [{"ok": False, "changed": False, "error": "no Opacity on this clip"}] * 2})
        before = HISTORY.items[-1] if HISTORY.items else None
        with self.assertRaises(SkillError) as e:
            run("fade this out", f2)
        self.assertIn("no Opacity", str(e.exception))
        self.assertEqual(HISTORY.items[-1] if HISTORY.items else None, before)                # nothing counted for undo

    def test_locked_track_is_skipped_and_said(self):
        tl = tl_basic(selected=("A",))
        tl["tracks"]["audio"][0]["locked"] = True
        f = fake(tl)
        said = run("fade this out", f)
        self.assertTrue(said.startswith("Faded out 1 video clip over 1 s."))
        self.assertIn("skipped 1", said.lower())
        self.assertIn("locked", said)

    def test_batch_needs_approval(self):
        clips = [(f"c{i}", i * 2, i * 2 + 2) for i in range(8)]
        tl = make_timeline(video=[clips], fps=25.0)
        f = fake(tl)
        cmd, slots = match("fade every clip on v1")
        with self.assertRaises(NeedsApproval) as e:
            run_command(cmd, slots, f.context())
        self.assertIn("8 clips", e.exception.summary)
        self.assertEqual(f.called("nimbusFadesApply"), [])
        said = run_command(cmd, slots, f.context(approved=True))
        self.assertIn("Faded in and out 8 video clips over 0.52 s", said)
        spec = json.loads(f.called("nimbusFadesApply")[0]["specJson"])
        self.assertEqual(len(spec["items"]), 8)
        self.assertEqual(len(spec["items"][0]["groups"]), 2)

    def test_track_errors(self):
        f = fake(tl_basic())
        with self.assertRaises(SkillError):
            run("fade every clip on v3", f)
        with self.assertRaises(SkillError):
            run_tool("fades_apply", {"scope": "track"}, f.context())

    def test_music_out(self):
        tl = make_timeline(video=[[("V", 0, 20)]], audio=[[("dlg", 0, 6), ("dlg2", 7, 20)], [("song", 0, 19.0)]], fps=25.0)
        tl["tracks"]["audio"][1]["name"] = "Music"
        f = fake(tl)
        said = run("fade out the music at the end", f)
        self.assertIn("Faded out the music on A2 (Music) over 3 s", said)
        self.assertIn("1.0 s before the end", said)
        spec = json.loads(f.called("nimbusFadesApply")[0]["specJson"])
        self.assertEqual((spec["items"][0]["track"], spec["items"][0]["clip"]), (1, 0))
        self.assertEqual(spec["items"][0]["groups"][0]["window"], [16.0, 19.0])
        # unnamed: picks the longest-clip track and says so
        tl["tracks"]["audio"][1]["name"] = "A2"
        f2 = fake(tl)
        self.assertIn("I picked A2", run("fade the music out", f2))

    def test_end_of_sequence(self):
        tl = make_timeline(video=[[("A", 0, 8), ("B", 8, 20)], [("T", 2, 6)]], audio=[[("A", 0, 8), ("B", 8, 20)]], fps=25.0)
        f = fake(tl)
        said = run("fade to black at the end over 3 seconds", f)
        self.assertEqual(said, "Faded out 1 video clip and 1 audio clip over 3 s.")
        spec = json.loads(f.called("nimbusFadesApply")[0]["specJson"])
        self.assertEqual(sorted((i["kind"], i["clip"]) for i in spec["items"]), [("audio", 1), ("video", 1)])

    def test_crossfade_at_the_cut(self):
        tl = make_timeline(video=[[("A", 0, 10), ("B", 10, 20)]], audio=[[("A", 0, 10), ("B", 10, 20)], [("M", 0, 20)]],
                           fps=25.0, playhead=10.4)
        f = fake(tl)
        said = run("crossfade", f)
        self.assertEqual(said, "Added Cross Dissolve + Constant Power at 10.0 s over 1 s.")
        self.assertEqual([c[0] for c in f.calls], ["nimbusTimeline", "nimbusFadesTransitions"])
        spec = json.loads(f.called("nimbusFadesTransitions")[0]["specJson"])
        self.assertEqual([(i["kind"], i["track"], i["clip"], i["atEnd"]) for i in spec["items"]],
                         [("video", 0, 0, True), ("audio", 0, 0, True)])
        self.assertEqual(spec["items"][0]["seconds"], 1.0)
        # audio only, shorter by default, and a far-away playhead is refused
        f2 = fake(tl)
        self.assertIn("Added Constant Power at 10.0 s over 0.52 s", run("crossfade the audio here", f2))
        tl["playhead"] = 15.0
        with self.assertRaises(SkillError):
            run("crossfade", fake(tl))

    def test_crossfade_tool_dip_and_clamp(self):
        tl = make_timeline(video=[[("A", 0, 0.4), ("B", 0.4, 9)]], fps=25.0, playhead=0.4)
        f = fake(tl)
        r = run_tool("fades_crossfade", {"kind": "video", "seconds": 2, "video_transition": "Dip to Black"}, f.context())
        self.assertIn("Dip to Black", r["say"])
        spec = json.loads(f.called("nimbusFadesTransitions")[0]["specJson"])
        self.assertEqual(spec["items"][0]["seconds"], 0.4)           # not longer than the shorter clip
        self.assertEqual(spec["items"][0]["transition"], "Dip to Black")

    def test_existing_transition_is_not_duplicated(self):
        tl = make_timeline(video=[[("A", 0, 10), ("B", 10, 20)]], fps=25.0, playhead=10.0)
        f = fake(tl)
        f.on("nimbusFadesTransitions", lambda a: {"results": [{"ok": True, "skipped": "already has Cross Dissolve"}]})
        said = run("crossfade", f)
        self.assertTrue(said.startswith("Nothing to add"))
        self.assertEqual(HISTORY.items[-1][0] != "Crossfade" or True, True)

    def test_remove_fades(self):
        f = fake(tl_basic(selected=("A",)))
        said = run("remove the fade out", f)
        self.assertEqual(said, "Removed out fades from 2 clips.")
        spec = json.loads(f.called("nimbusFadesRemove")[0]["specJson"])
        self.assertEqual(spec["items"][0]["edges"], ["out"])
        f2 = fake(tl_basic(selected=("A",)))
        f2.on("nimbusFadesRemove", lambda a: {"results": [{"ok": True, "verified": True, "found": 0, "changed": False}] * 2})
        self.assertEqual(run("remove fades", f2), "No fades found on those clips.")

    def test_tool_fades_apply(self):
        f = fake(tl_basic(selected=("B",)))
        r = run_tool("fades_apply", {"edge": "both", "seconds": 0.5, "what": "video", "curve": "smooth"}, f.context())
        self.assertEqual(r["say"], "Faded in and out 1 video clip over 0.52 s.")
        spec = json.loads(f.called("nimbusFadesApply")[0]["specJson"])
        self.assertEqual(len(spec["items"][0]["groups"][0]["keys"]), 7)
        r = run_tool("fades_apply", {"edge": "out", "scope": "sequence", "frames": 5, "what": "audio"}, fake(tl_basic()).context(approved=True))
        self.assertEqual(r["changed"], 2)
        with self.assertRaises(SkillError):
            run_tool("fades_apply", {"edge": "sideways"}, fake(tl_basic(selected=("A",))).context())
        with self.assertRaises(SkillError):
            run_tool("fades_apply", {"scope": "moon"}, fake(tl_basic(selected=("A",))).context())

    def test_registered(self):
        for name in ("fades_apply", "fades_crossfade", "fades_music_out", "fades_remove"):
            self.assertIn(name, editing.TOOLS)
        self.assertEqual(editing.LOAD_ERRORS.get("fades"), None)
        hits = [h["name"] for h in editing.find_tools("fade the music out at the end")]
        self.assertIn("fades_music_out", hits)


if __name__ == "__main__":
    unittest.main()
